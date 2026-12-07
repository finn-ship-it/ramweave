"""Offer encrypted RAM on a private interface and manage it from the owner's account."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import selectors
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time

from contribution_wire import (IO_TIMEOUT, LoanError, MAX_INVITE_SECONDS, MAX_OFFER,
                               MAX_SESSION_FRAMES, MAX_SESSION_SECONDS, MIB, SLAB_SESSION, VERSION,
                               bounded, read_exact, read_header, send_bytes, send_header, slab_sizes)
from lender_state import Lender
from private_transport import TransportUnavailable, bind_address

CONTROL = 'owner.sock'


@contextlib.contextmanager
def state_directory(path, create=False):
    """Use a short relative Unix-socket name even when the state path is long."""
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    original = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    try:
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise LoanError('STATE_DIR_MUST_BE_PRIVATE')
            if create:
                try:
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise LoanError('OWNER_ALREADY_RUNNING') from None
            os.fchdir(directory)
            yield
        finally:
            os.fchdir(original)
            os.close(directory)
    finally:
        os.close(original)


def ephemeral_tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        cert, key = (Path(tmp) / name for name in ('cert.pem', 'key.pem'))
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256',
                        '-nodes', '-days', '1', '-subj', '/CN=RamWeave ephemeral owner',
                        '-keyout', str(key), '-out', str(cert)], check=True, timeout=20,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context.load_cert_chain(cert, key)
        der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding='ascii'))
    return context, hashlib.sha256(der).hexdigest()


class OwnerServer:
    def __init__(self, capacity, mode, port):
        self.state = Lender(capacity)
        self.address = bind_address(mode)
        self.port = bounded(port, 0, 65535)
        self.mode = mode
        self.tls, self.pin = ephemeral_tls()
        self.stopping = threading.Event()
        self.session_lock = threading.Lock()
        self.sessions = {}
        self.limits = {True: threading.BoundedSemaphore(2), False: threading.BoundedSemaphore(8)}

    def admin(self, request):
        operation = request.get('op')
        with self.state.lock:
            if operation == 'invite':
                grant = self.state.invite(request.get('allowance_bytes'), request.get('ttl'))
                return dict(grant, version=VERSION, address=self.address, port=self.port,
                            cert_sha256=self.pin, transfer_protocol=SLAB_SESSION)
            if operation in ('withdraw', 'stop'):
                receipt = self.state.withdraw()
                state = self.state.status()
                if operation == 'stop':
                    state['status'] = 'stopping'
                state['wiped_bytes'] = receipt['wiped_bytes']
                return state
            if operation == 'inspect':
                return self.state.status()
            raise LoanError('FORBIDDEN')

    def borrower(self, conn, request, deadline=None):
        body = None
        if request.get('op') == 'put':
            with self.state.lock:
                _, _, size = self.state.prepare_put(request)
            send_header(conn, {'ready': True}, deadline)
            body = read_exact(conn, size, deadline)
        with self.state.lock:
            reply, payload = self.state.operate(request, body)
        if payload is not None:
            reply['payload_length'] = len(payload)
        send_header(conn, reply, deadline)
        if payload is not None:
            send_bytes(conn, payload, deadline)
        return reply

    def transfer(self, conn, first, deadline):
        frames = bounded(first['session_frames'], 2, MAX_SESSION_FRAMES)
        operation = first.get('op')
        if operation == 'reserve':
            if frames != 1 + len(slab_sizes(first.get('plaintext_bytes'))):
                raise LoanError('INVALID')
            next_op, first_index = 'put', 0
        elif operation == 'get' and first.get('index') == 0 and frames < MAX_SESSION_FRAMES:
            next_op, first_index = 'get', 1
        else:
            raise LoanError('INVALID')
        # Consecutive small TLS records (a get header and body) must not wait for a delayed ACK.
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        reply = self.borrower(conn, first, deadline)
        lease = reply['lease'] if operation == 'reserve' else first['lease']
        for index in range(first_index, first_index + frames - 1):
            request = read_header(conn, deadline)
            if (request.get('token') != first['token'] or request.get('lease') != lease
                    or request.get('op') != next_op):
                raise LoanError('FORBIDDEN')
            if 'session_frames' in request or request.get('index') != index:
                raise LoanError('INVALID')
            self.borrower(conn, request, deadline)

    def handle(self, conn, admin):
        thread = threading.current_thread()
        stop = False
        try:
            deadline = None
            if not admin:
                deadline = time.monotonic() + MAX_SESSION_SECONDS
                with self.session_lock:
                    conn = self.tls.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
                    self.sessions[thread] = (conn, admin)
                conn.do_handshake()
            request = read_header(conn, deadline)
            if admin:
                reply = self.admin(request)
                stop = request.get('op') == 'stop'
                if request.get('op') in ('withdraw', 'stop'):
                    # Discard incomplete uploads and end in-flight sends before acknowledging withdrawal.
                    self.close_sessions(borrowers_only=True)
                send_header(conn, reply)
            else:
                if 'session_frames' in request:
                    self.transfer(conn, request, deadline)
                else:
                    self.borrower(conn, request)
        except LoanError as exc:
            with contextlib.suppress(OSError):
                send_header(conn, {'error': exc.code})
        except (EOFError, OSError):
            pass  # A disconnected borrower retains a lease only until release or expiry.
        finally:
            conn.close()
            with self.session_lock:
                self.sessions.pop(thread, None)
            self.limits[admin].release()
            if stop:
                self.stopping.set()

    def accept(self, listener, admin):
        conn, _ = listener.accept()
        if not self.limits[admin].acquire(blocking=False):
            conn.close()
            return
        conn.settimeout(IO_TIMEOUT)
        thread = threading.Thread(target=self.handle, args=(conn, admin))
        with self.session_lock:
            self.sessions[thread] = (conn, admin)
            thread.start()

    def close_sessions(self, borrowers_only=False):
        with self.session_lock:
            workers = []
            for worker, (conn, admin) in self.sessions.items():
                if borrowers_only and admin:
                    continue
                workers.append(worker)
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
        for worker in workers:
            worker.join()

    def run(self):
        # This directory is owner-only and its exclusive lock is held by the caller.
        if os.path.lexists(CONTROL):
            if not stat.S_ISSOCK(os.lstat(CONTROL).st_mode):
                raise LoanError('CONTROL_PATH_OCCUPIED')
            os.unlink(CONTROL)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as network, \
                socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local, \
                selectors.DefaultSelector() as selector:
            network.bind((self.address, self.port))
            self.port = network.getsockname()[1]
            local.bind(CONTROL)
            try:
                os.chmod(CONTROL, 0o600)
                for sock, admin in ((network, False), (local, True)):
                    sock.listen(12)
                    selector.register(sock, selectors.EVENT_READ, admin)
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, lambda *_: self.stopping.set())
                print(json.dumps(dict(self.state.status(), status='ready', bind=self.mode,
                                      port=self.port)), flush=True)
                while not self.stopping.is_set():
                    for key, _ in selector.select(0.2):
                        self.accept(key.fileobj, key.data)
                    with self.state.lock:
                        self.state.sweep()
            finally:
                self.close_sessions()
                with self.state.lock:
                    self.state.withdraw()
                os.unlink(CONTROL)


def control(args):
    fields = {'op': args.operation}
    if args.operation == 'invite':
        fields.update(allowance_bytes=bounded(args.mib, 1, MAX_OFFER // MIB) * MIB,
                      ttl=bounded(args.ttl, 1, MAX_INVITE_SECONDS))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(15)
        conn.connect(CONTROL)
        send_header(conn, fields)
        reply = read_header(conn)
    if 'error' in reply:
        raise LoanError(reply['error'])
    return reply


def issue_to_file(args):
    # Exclusive creation avoids damaging an existing invitation or following a file symlink.
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            invitation = control(args)
            json.dump(invitation, handle)
            handle.write('\n')
    except BaseException:
        os.unlink(args.output)
        raise
    return {'status': 'invited', 'allowance_bytes': invitation['allowance_bytes'],
            'valid_for_seconds': invitation['valid_for_seconds']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='operation', required=True)
    for op in ('offer', 'invite', 'inspect', 'withdraw', 'stop'):
        p = subs.add_parser(op)
        p.add_argument('--state-dir', type=Path, required=True)
        if op in ('offer', 'invite'):
            p.add_argument('--mib', type=int, required=True, help='limit including page-rounded encrypted storage')
        if op == 'offer':
            p.add_argument('--port', type=int, default=0)
            p.add_argument('--bind', choices=('tailscale', 'loopback'), required=True)
        if op == 'invite':
            p.add_argument('--ttl', type=int, default=300)
            p.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.operation == 'invite':
        args.output = args.output.absolute()
    os.umask(0o077)
    try:
        with state_directory(args.state_dir, create=args.operation == 'offer'):
            if args.operation == 'offer':
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                OwnerServer(bounded(args.mib, 1, MAX_OFFER // MIB) * MIB, args.bind, args.port).run()
                return 0
            result = issue_to_file(args) if args.operation == 'invite' else control(args)
            print(json.dumps(result), flush=True)
            return 0
    except (OSError, EOFError, LoanError, TransportUnavailable, subprocess.SubprocessError) as exc:
        code = exc.code if isinstance(exc, LoanError) else (
            str(exc) if isinstance(exc, TransportUnavailable) else type(exc).__name__)
        print(json.dumps({'error': code}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
