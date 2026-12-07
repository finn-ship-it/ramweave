"""One foreground owner's volatile invitation grants and anonymous ciphertext maps."""

import ctypes
import hashlib
import mmap
import os
import resource
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from contribution_wire import (LoanError, MAX_INVITE_SECONDS, MAX_LEASE_SECONDS, MAX_OFFER,
                               bounded, sealed_size, slab_sizes)


def mapping_size(size):
    return ((size + mmap.PAGESIZE - 1) // mmap.PAGESIZE) * mmap.PAGESIZE


def resident_payload(data):
    """Sample overlap of resident VM pages with valid ciphertext (not padding)."""
    size = len(data)
    page = mmap.PAGESIZE
    flags = (ctypes.c_ubyte * (mapping_size(size) // page))()
    addr = ctypes.addressof(ctypes.c_char.from_buffer(data))
    try:
        probe = ctypes.CDLL(None, use_errno=True).mincore
    except AttributeError:
        return None
    if probe(ctypes.c_void_p(addr), ctypes.c_size_t(size), ctypes.byref(flags)):
        return None
    return sum(min(page, size - i * page) for i, flag in enumerate(flags) if flag & 1)


def current_rss():
    try:
        kib = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(os.getpid())], text=True, timeout=2)
        return int(kib) * 1024
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


@dataclass
class Lease:
    identifier: str
    deadline: float
    sizes: list
    reserved: int
    records: dict = field(default_factory=dict)

    def wipe(self):
        amount = 0
        for data in self.records.values():
            ctypes.memset(ctypes.addressof(ctypes.c_char.from_buffer(data)), 0, len(data))
            amount += len(data)
            data.close()
        self.records.clear()
        return amount


@dataclass
class Invitation:
    allowance: int
    deadline: float
    lease: object = None
    last_id: str = ""
    last_reason: str = ""
    last_wiped: int = 0
    pickup_digest: bytes = b""
    pickup_lease: str = ""


class Lender:
    def __init__(self, capacity):
        self.capacity = bounded(capacity, 1, MAX_OFFER)
        self.invites = {}
        self.offering = True
        self.lock = threading.RLock()
        self.reserved = 0
        self.wiped_bytes = 0

    def invite(self, allowance, ttl):
        bounded(allowance, 1, self.capacity)
        bounded(ttl, 1, MAX_INVITE_SECONDS)
        self.sweep()
        if not self.offering:
            raise LoanError("WITHDRAWN")
        if len(self.invites) >= 64:
            raise LoanError("INVITATION_LIMIT")
        token = secrets.token_hex(32)
        self.invites[self.digest(token)] = Invitation(allowance, time.monotonic() + ttl)
        return {"token": token, "allowance_bytes": allowance, "valid_for_seconds": ttl}

    @staticmethod
    def digest(token):
        if not isinstance(token, str) or len(token) != 64 or not token.isascii():
            raise LoanError("FORBIDDEN")
        return hashlib.sha256(token.encode()).digest()

    def close_lease(self, invite, reason):
        lease = invite.lease
        amount = lease.wipe()
        self.wiped_bytes += amount
        self.reserved -= lease.reserved
        invite.last_id = lease.identifier
        invite.last_reason = reason
        invite.last_wiped = amount
        invite.lease = None
        return amount

    def sweep(self):
        now = time.monotonic()
        for digest, invite in list(self.invites.items()):
            if invite.lease and now >= invite.lease.deadline:
                self.close_lease(invite, "EXPIRED")
            if now >= invite.deadline:
                del self.invites[digest]

    def identify(self, token, operation=None, lease_id=None):
        self.sweep()
        if not self.offering:
            raise LoanError("WITHDRAWN")
        digest = self.digest(token)
        invite = self.invites.get(digest)
        if invite is not None:
            return invite
        # A forwarded pickup ticket can only read or release its original lease.
        # At most one lookup per live invite (limited to 64 per lender).
        if operation in ("get", "release"):
            for candidate in self.invites.values():
                if candidate.pickup_lease == lease_id and secrets.compare_digest(candidate.pickup_digest, digest):
                    return candidate
        raise LoanError("INVITATION_INVALID_OR_EXPIRED")

    def withdraw(self):
        just_wiped = 0
        for invite in self.invites.values():
            if invite.lease:
                just_wiped += self.close_lease(invite, "WITHDRAWN")
        self.offering = False
        self.invites.clear()
        return {"status": "withdrawn", "wiped_bytes": just_wiped, "reserved_bytes": self.reserved}

    def status(self):
        self.sweep()
        leases = [i.lease for i in self.invites.values() if i.lease]
        records = [m for lease in leases for m in lease.records.values()]
        resident = [resident_payload(m) for m in records]
        return {
            "status": "offering" if self.offering else "withdrawn",
            "owner_limit_bytes": self.capacity, "offered_bytes": self.capacity if self.offering else 0,
            "available_bytes": self.capacity - self.reserved if self.offering else 0,
            "reserved_bytes": self.reserved, "allocated_ciphertext_bytes": sum(map(len, records)),
            "mapped_bytes": sum(mapping_size(len(m)) for m in records),
            "resident_ciphertext_bytes": sum(resident) if None not in resident else None,
            "wiped_ciphertext_bytes_total": self.wiped_bytes,
            "active_leases": len(leases), "active_invites": len(self.invites), "pid": os.getpid(),
            "process_rss_bytes": current_rss(),
            "process_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                                     * (1 if sys.platform == "darwin" else 1024),
        }

    def reserve(self, invite, request):
        sizes = [sealed_size(n) for n in slab_sizes(request.get("plaintext_bytes"))]
        seconds = bounded(request.get("ttl_seconds"), 1, MAX_LEASE_SECONDS)
        reserved = sum(mapping_size(n) for n in sizes)
        if invite.lease:
            raise LoanError("INVITATION_BUSY")
        if reserved > min(self.capacity - self.reserved, invite.allowance):
            raise LoanError("FULL")
        scoped_pickup = request.get("pickup", False)
        if type(scoped_pickup) is not bool:
            raise LoanError("INVALID")
        pickup = secrets.token_hex(32) if scoped_pickup else None
        lease = Lease(secrets.token_hex(16), min(invite.deadline, time.monotonic() + seconds),
                      sizes, reserved)
        self.reserved += reserved
        invite.lease = lease
        invite.pickup_digest = self.digest(pickup) if pickup else b""
        invite.pickup_lease = lease.identifier if pickup else ""
        return {**({"pickup_token": pickup} if pickup else {}), "lease": lease.identifier, "reserved_bytes": reserved,
                "ciphertext_bytes": sum(sizes), "slabs": len(sizes),
                "remaining_seconds": max(0, lease.deadline - time.monotonic())}

    def lease_for(self, invite, request):
        identifier = request.get("lease")
        if not isinstance(identifier, str) or len(identifier) != 32:
            raise LoanError("INVALID")
        if invite.lease and invite.lease.identifier == identifier:
            return invite.lease
        if identifier == invite.last_id:
            raise LoanError(invite.last_reason)
        raise LoanError("UNKNOWN_LEASE")

    def prepare_put(self, request):
        invite = self.identify(request.get("token"))
        lease = self.lease_for(invite, request)
        index = bounded(request.get("index"), 0, len(lease.sizes) - 1)
        size = lease.sizes[index]
        if index in lease.records:
            raise LoanError("ALREADY_STORED")
        if type(request.get("length")) is not int or size != request["length"]:
            raise LoanError("INVALID")
        return lease, index, size

    def operate(self, request, payload=None):
        """Called under lock; never hold it during socket or TLS operations."""
        operation = request.get("op")
        invite = self.identify(request.get("token"), operation, request.get("lease"))
        if operation == "discover":
            return {"pickup_supported": True,
                    "available_bytes": min(self.capacity - self.reserved, invite.allowance)
                                       if not invite.lease else 0,
                    "allowance_bytes": invite.allowance, "page_size": mmap.PAGESIZE,
                    "lease_in_use": invite.lease is not None,
                    "remaining_seconds": max(0, invite.deadline - time.monotonic())}, None
        if operation == "reserve":
            return self.reserve(invite, request), None
        if operation not in ("put", "get", "release"):
            raise LoanError("FORBIDDEN")
        if (operation == "release" and request.get("lease") == invite.last_id
                and invite.last_reason == "RELEASED"):
            return {"status": "already_released", "wiped_bytes": invite.last_wiped}, None
        lease = self.lease_for(invite, request)
        if operation == "release":
            return {"status": "released", "wiped_bytes": self.close_lease(invite, "RELEASED")}, None
        index = bounded(request.get("index"), 0, len(lease.sizes) - 1)
        if operation == "get":
            if index not in lease.records:
                raise LoanError("MISSING_SLAB")
            return {}, lease.records[index][:]
        # Re-check auth, lease, expiry and length after the network read.
        lease, index, size = self.prepare_put(request)
        if payload is None or len(payload) != size:
            raise LoanError("INVALID")
        data = mmap.mmap(-1, size)
        try:
            data[:] = payload
        except BaseException:
            data.close()
            raise
        lease.records[index] = data
        return {"stored_bytes": size}, None
