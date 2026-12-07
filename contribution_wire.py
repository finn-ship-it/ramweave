"""Bounded framing and ciphertext layout shared by the invitation client and lender."""

import json
import struct
import time

MIB = 1024 * 1024
SLAB_BYTES = MIB
MAX_OFFER = 256 * MIB
MAX_HEADER = 8192
MAX_INVITE_SECONDS = 86400
MAX_LEASE_SECONDS = MAX_INVITE_SECONDS
VERSION = 1
SLAB_SESSION = "slab-session-v1"
MAX_SESSION_FRAMES = 1 + MAX_OFFER // SLAB_BYTES  # One reserve and at most one put per slab.
IO_TIMEOUT = 10
MAX_SESSION_SECONDS = 600


class LoanError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def bounded(value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise LoanError("INVALID")
    return value


def slab_sizes(plaintext_bytes):
    bounded(plaintext_bytes, 1, MAX_OFFER)
    return [min(SLAB_BYTES, plaintext_bytes - offset)
            for offset in range(0, plaintext_bytes, SLAB_BYTES)]


def sealed_size(size):
    # RWE1 header, IV, PKCS7-padded AES-CBC blocks and SHA-256 MAC.
    return 4 + 16 + (size // 16 + 1) * 16 + 32


def _limit_io(stream, deadline):
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("transfer deadline reached")
        if remaining < IO_TIMEOUT:
            stream.settimeout(remaining)


def read_exact(stream, size, deadline=None):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        _limit_io(stream, deadline)
        received = stream.recv_into(view)
        if not received:
            raise EOFError("connection closed")
        view = view[received:]
    return data


def read_header(stream, deadline=None):
    size, = struct.unpack("!I", read_exact(stream, 4, deadline))
    bounded(size, 1, MAX_HEADER)
    try:
        obj = json.loads(read_exact(stream, size, deadline))
    except (ValueError, RecursionError) as exc:
        raise LoanError("INVALID") from exc
    if not isinstance(obj, dict):
        raise LoanError("INVALID")
    return obj


def send_bytes(stream, data, deadline=None):
    if deadline is None:
        stream.sendall(data)
        return
    with memoryview(data) as view:
        offset = 0
        while offset < len(view):
            _limit_io(stream, deadline)
            sent = stream.send(view[offset:])
            if not sent:
                raise EOFError("connection closed")
            offset += sent


def send_header(stream, fields, deadline=None):
    data = json.dumps(fields, separators=(",", ":"), allow_nan=False).encode()
    bounded(len(data), 1, MAX_HEADER)
    send_bytes(stream, struct.pack("!I", len(data)) + data, deadline)
