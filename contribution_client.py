"""Borrower-only encrypted checkpoint store. Invitations carry no plaintext-decryption key."""

import contextlib
import hashlib
import hmac
import ipaddress
import json
import mmap
import os
import socket
import ssl
import stat
import struct
import threading
import time

from private_transport import TransportUnavailable, borrower_source
import slab_crypto
from contribution_wire import (IO_TIMEOUT, LoanError, MAX_INVITE_SECONDS, MAX_LEASE_SECONDS,
                               MAX_OFFER, MAX_SESSION_SECONDS, SLAB_BYTES, SLAB_SESSION, VERSION,
                               bounded, read_exact, read_header, sealed_size, send_bytes,
                               send_header, slab_sizes)


WIRE_ERRORS = frozenset({
    "ALREADY_STORED", "EXPIRED", "FORBIDDEN", "FULL", "INVALID", "INVITATION_BUSY",
    "INVITATION_INVALID_OR_EXPIRED", "MISSING_SLAB", "RELEASED", "UNKNOWN_LEASE", "WITHDRAWN",
})


def response_count(reply, key, lower, upper):
    value = reply.get(key)
    if type(value) is not int or not lower <= value <= upper:
        raise LoanError("INVALID_RESPONSE")
    return value


def checked_header(link, deadline=None):
    reply = read_header(link, deadline)
    if "error" in reply:
        code = reply["error"]
        raise LoanError(code if type(code) is str and code in WIRE_ERRORS else "INVALID_RESPONSE")
    return reply


def reservation_bytes(plain_size, page_size=None):
    page = mmap.PAGESIZE if page_size is None else bounded(page_size, 1, 1024 * 1024)
    return sum(((sealed_size(size) + page - 1) // page) * page for size in slab_sizes(plain_size))


def validate_invitation(obj):
    """Validate endpoints and pins identically for a new grant and a saved borrower ticket."""
    try:
        address = ipaddress.ip_address(obj["address"])
        private = (ipaddress.ip_network("100.64.0.0/10") if address.version == 4
                   else ipaddress.ip_network("fd7a:115c:a1e0::/48"))
        if (not address.is_loopback and address not in private
                or type(obj["version"]) is not int or obj["version"] != VERSION):
            raise ValueError
        bounded(obj["port"], 1, 65535)
        for name in ("token", "cert_sha256"):
            raw = obj[name]
            if not isinstance(raw, str) or len(raw) != 64 or len(bytes.fromhex(raw)) != 32:
                raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, LoanError) as exc:
        raise LoanError("INVALID_INVITATION") from exc
    return dict(obj, address=str(address), cert_sha256=obj["cert_sha256"].lower())


def load_invitation(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise LoanError("INVITATION_NEEDS_MODE_600")
        try:
            data = handle.read(8193)
            if len(data) > 8192:
                raise ValueError
            return validate_invitation(json.loads(data))
        except (ValueError, RecursionError) as exc:
            raise LoanError("INVALID_INVITATION") from exc


class LoanStore:
    def __init__(self, invitation_path, ttl_seconds=60, *, transport="auto"):
        self.invite = (validate_invitation(invitation_path) if isinstance(invitation_path, dict)
                       else load_invitation(invitation_path))
        if transport not in ("auto", "one-shot"):
            raise LoanError("INVALID_TRANSPORT")
        self.transport = (SLAB_SESSION if transport == "auto" and
                          self.invite.get("transfer_protocol") == SLAB_SESSION else "one-shot")
        self.ttl = bounded(ttl_seconds, 1, MAX_LEASE_SECONDS)
        self.lease_id = self.key = self.expires_at = self.pickup_token = None
        self.size = 0
        self._lease_lock = threading.Lock()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        # The invitation pins the exact ephemeral certificate before the client sends a token.
        self.tls.check_hostname = False
        self.tls.verify_mode = ssl.CERT_NONE

    @property
    def owner_fingerprint(self):
        return self.invite["cert_sha256"]

    def ticket_part(self):
        """Save the minimum borrower-held material needed to reopen this lease."""
        with self._lease_lock:
            if self.key is None or self.pickup_token is None:
                raise LoanError("NO_CHECKPOINT")
            grant = {k: self.invite[k] for k in ("version", "address", "port", "cert_sha256")}
            # A recipient can fetch or release this lease only. The original invitation stays here.
            grant["token"] = self.pickup_token
            if self.transport == SLAB_SESSION:
                grant["transfer_protocol"] = SLAB_SESSION
            return {"invitation": grant, "lease": self.lease_id, "key": self.key.hex(),
                    "plaintext_bytes": self.size}

    @classmethod
    def from_ticket_part(cls, part):
        try:
            if not isinstance(part["invitation"], dict):
                raise ValueError
            store = cls(part["invitation"])
            store.size = bounded(part["plaintext_bytes"], 1, MAX_OFFER)
            identifier, key = part["lease"], part["key"]
            if (type(identifier) is not str or len(identifier) != 32
                    or any(ch not in "0123456789abcdef" for ch in identifier)
                    or type(key) is not str or len(key) != 2 * slab_crypto.KEY_BYTES):
                raise ValueError
            store.key = bytes.fromhex(key)
            if len(store.key) != slab_crypto.KEY_BYTES:
                raise ValueError
            store.lease_id = identifier
            return store
        except (ValueError, TypeError, KeyError, LoanError) as exc:
            raise LoanError("INVALID_TICKET") from exc

    @contextlib.contextmanager
    def _pinned_link(self, transfer=False):
        with contextlib.ExitStack() as cleanup:
            try:
                raw = cleanup.enter_context(socket.create_connection(
                    (self.invite["address"], self.invite["port"]), IO_TIMEOUT,
                    source_address=borrower_source(self.invite["address"])))
                if transfer:
                    raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                link = cleanup.enter_context(self.tls.wrap_socket(raw))
                supplied = hashlib.sha256(link.getpeercert(binary_form=True)).hexdigest()
            except (EOFError, OSError, TransportUnavailable) as exc:
                raise LoanError("UNAVAILABLE") from exc
            if not hmac.compare_digest(supplied, self.invite["cert_sha256"]):
                raise LoanError("LENDER_IDENTITY_MISMATCH")
            yield link

    def _exchange(self, link, operation, fields, payload, expect, deadline=None):
        try:
            send_header(link, dict(fields or {}, op=operation, token=self.invite["token"]), deadline)
            if payload is not None:
                # Authentication and quota checks precede reading an upload body.
                ready = checked_header(link, deadline)
                if ready != {"ready": True}:
                    raise LoanError("INVALID_RESPONSE")
                send_bytes(link, payload, deadline)
            reply = checked_header(link, deadline)
            length = reply.pop("payload_length", 0)
            if type(length) is not int or length != expect:
                raise LoanError("INVALID_RESPONSE")
            return reply, bytes(read_exact(link, expect, deadline)) if expect else None
        except (EOFError, OSError) as exc:
            raise LoanError("UNAVAILABLE") from exc

    def _call(self, operation, fields=None, payload=None, expect=0):
        with self._pinned_link() as link:
            return self._exchange(link, operation, fields, payload, expect)

    @contextlib.contextmanager
    def _transfer(self, frames):
        if self.transport == "one-shot" or frames == 1:
            yield self._call
            return
        with self._pinned_link(transfer=True) as link:
            first = True
            deadline = time.monotonic() + MAX_SESSION_SECONDS

            def call(operation, fields, payload=None, expect=0):
                nonlocal first
                if first:
                    fields = dict(fields, session_frames=frames)
                    first = False
                return self._exchange(link, operation, fields, payload, expect, deadline)

            yield call

    def discover(self):
        reply = self._call("discover")[0]
        allowance = response_count(reply, "allowance_bytes", 1, MAX_OFFER)
        available = response_count(reply, "available_bytes", 0, allowance)
        page = response_count(reply, "page_size", 1, 1024 * 1024)
        busy, remaining = reply.get("lease_in_use"), reply.get("remaining_seconds")
        pickup = reply.get("pickup_supported", False)
        if (type(pickup) is not bool or type(busy) is not bool or type(remaining) not in (int, float)
                or not 0 <= remaining <= MAX_INVITE_SECONDS):
            raise LoanError("INVALID_RESPONSE")
        return {"available_bytes": available, "allowance_bytes": allowance, "page_size": page,
                "lease_in_use": busy, "remaining_seconds": remaining, "pickup_supported": pickup}

    def _aad(self, index, slab_size):
        return b"RamWeave contribution v1\x00" + bytes.fromhex(self.lease_id) + struct.pack(
            "!III", self.size, index, slab_size)

    def write(self, data):
        with memoryview(data).cast("B") as source:
            return self._write(len(source), lambda start, size: bytes(source[start:start + size]))

    def write_from(self, size, read):
        """Take successive plaintext slabs from a file-like read callback."""
        return self._write(size, lambda start, length: read(length), pickup=True)

    def _write(self, size, get_slab, pickup=False):
        with self._lease_lock:
            if self.lease_id is not None:
                raise LoanError("CHECKPOINT_ALREADY_HELD")
            sizes = slab_sizes(size)
            try:
                with self._transfer(1 + len(sizes)) as call:
                    requested_at = time.time()
                    fields = {"plaintext_bytes": size, "ttl_seconds": self.ttl}
                    if pickup:
                        fields["pickup"] = True
                    grant = call("reserve", fields)[0]
                    identifier = grant.get("lease")
                    if (type(identifier) is not str or len(identifier) != 32
                            or any(ch not in "0123456789abcdef" for ch in identifier)):
                        raise LoanError("INVALID_RESPONSE")
                    self.lease_id = identifier
                    self.size = size
                    if pickup:
                        token = grant.get("pickup_token")
                        if token is None:
                            raise LoanError("PICKUP_UNSUPPORTED")
                        if (type(token) is not str or len(token) != 64
                                or any(ch not in "0123456789abcdef" for ch in token)
                                or hmac.compare_digest(token, self.invite["token"])):
                            raise LoanError("INVALID_RESPONSE")
                        self.pickup_token = token
                        remaining = grant.get("remaining_seconds")
                        if type(remaining) not in (int, float) or not 0 <= remaining <= self.ttl:
                            raise LoanError("INVALID_RESPONSE")
                        self.expires_at = requested_at + remaining
                    ciphertext = sum(map(sealed_size, sizes))
                    response_count(grant, "ciphertext_bytes", ciphertext, ciphertext)
                    response_count(grant, "slabs", len(sizes), len(sizes))
                    reserved = response_count(grant, "reserved_bytes", ciphertext, MAX_OFFER)
                    self.key = slab_crypto.new_key()
                    for index, slab_size in enumerate(sizes):
                        plain = get_slab(index * SLAB_BYTES, slab_size)
                        if len(plain) != slab_size:
                            raise LoanError("SOURCE_CHANGED")
                        blob = slab_crypto.encrypt(self.key, plain, self._aad(index, slab_size))
                        reply = call("put", {"lease": identifier, "index": index, "length": len(blob)},
                                     payload=blob)[0]
                        response_count(reply, "stored_bytes", len(blob), len(blob))
            except BaseException:
                if self.lease_id is not None:
                    try:
                        self._release_checkpoint()
                    except LoanError:
                        pass  # Preserve the initial error and leave this known lease eligible for release.
                raise
            return {"plaintext_bytes": self.size, "ciphertext_bytes": ciphertext,
                    "reserved_bytes": reserved, "slabs": len(sizes)}

    def read(self, out):
        """Fill borrower-owned scratch space. Use its contents only after this returns successfully."""
        with self._lease_lock, memoryview(out).cast("B") as dest:
            if self.lease_id is None:
                raise LoanError("NO_CHECKPOINT")
            if dest.readonly or len(dest) != self.size:
                raise LoanError("OUTPUT_BUFFER_SIZE_OR_ACCESS")

            def place(start, plain):
                dest[start:start + len(plain)] = plain

            return self._read_checkpoint(place)

    def read_to(self, write):
        """Deliver authenticated slabs to borrower scratch storage."""
        with self._lease_lock:
            if self.lease_id is None:
                raise LoanError("NO_CHECKPOINT")
            return self._read_checkpoint(lambda start, plain: write(plain))

    def _read_checkpoint(self, place):
        sizes = slab_sizes(self.size)
        with self._transfer(len(sizes)) as call:
            for index, size in enumerate(sizes):
                _, blob = call("get", {"lease": self.lease_id, "index": index},
                               expect=sealed_size(size))
                try:
                    plain = slab_crypto.decrypt(self.key, blob, self._aad(index, size))
                except slab_crypto.CryptoError as exc:
                    raise LoanError("CHECKPOINT_INTEGRITY") from exc
                if len(plain) != size:
                    raise LoanError("CHECKPOINT_INTEGRITY")
                place(index * SLAB_BYTES, plain)
        return {"plaintext_bytes": self.size, "ciphertext_bytes": sum(map(sealed_size, sizes)),
                "slabs": len(sizes)}

    def clear(self):
        with self._lease_lock:
            return self._release_checkpoint()

    def _release_checkpoint(self):
        if self.lease_id is None:
            return {"status": "no_checkpoint", "wiped_bytes": 0}
        try:
            reply = self._call("release", {"lease": self.lease_id})[0]
            status = reply.get("status")
            if status not in ("released", "already_released"):
                raise LoanError("INVALID_RESPONSE")
            maximum = sum(map(sealed_size, slab_sizes(self.size)))
            receipt = {"status": status, "wiped_bytes": response_count(reply, "wiped_bytes", 0, maximum)}
        except LoanError as exc:
            if exc.code not in ("WITHDRAWN", "EXPIRED", "INVITATION_INVALID_OR_EXPIRED",
                                "UNAVAILABLE", "UNKNOWN_LEASE"):
                raise
            # A lost acknowledgement cannot establish how many bytes the owner wiped.
            receipt = {"status": exc.code.lower(), "wiped_bytes": None}
        self.lease_id = self.key = self.expires_at = self.pickup_token = None
        self.size = 0
        return receipt
