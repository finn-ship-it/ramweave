"""Park a local file on invited RAM lenders and restore it using a private borrower ticket."""

import argparse
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from datetime import datetime, timezone
import hashlib
import hmac
import json
from math import gcd
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

from contribution_client import LoanStore
from contribution_wire import LoanError, MAX_LEASE_SECONDS, bounded
from joined_loan import discover_offers


FORMAT = "ramweave-file-ticket-v1"
MAX_TICKET_BYTES = 1024 * 1024
MAX_PLACEMENT_STATES = 50_000
DEFAULT_TTL = 3600
EMPTY_MARKER = b"\x00"  # Even an empty file needs a live, authenticated lease to restore.
CHANGED_OFFER = {"UNAVAILABLE", "WITHDRAWN", "EXPIRED", "INVITATION_INVALID_OR_EXPIRED",
                 "INVITATION_BUSY", "FULL", "LENDER_IDENTITY_MISMATCH"}


class ParcelError(LoanError):
    def __init__(self, code, **details):
        super().__init__(code)
        self.details = details


class ChangedOffer(LoanError):
    def __init__(self, offer, code):
        super().__init__(code)
        self.offer = offer


@contextmanager
def new_output(target, on_publish=None):
    """Publish a complete, private file by an atomic, no-replace link in the same directory."""
    if os.path.lexists(target):
        raise LoanError("OUTPUT_EXISTS")
    parent = Path(target).parent
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".ramweave-") as temp:
            os.fchmod(temp.fileno(), 0o600)
            yield temp
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, target)
            except FileExistsError as exc:
                raise LoanError("OUTPUT_EXISTS") from exc
            if on_publish is not None:
                on_publish()
            os.fsync(directory)
    finally:
        os.close(directory)


def two_groups(offers, size):
    """Find two disjoint sets with enough space, including uneven, tightly packed offers."""
    caps = [offer.capacity for offer in offers]
    total = sum(caps)
    if len(caps) < 2 or total < 2 * size:
        raise LoanError("INSUFFICIENT_INDEPENDENT_CAPACITY")
    upper = total - size
    # An ordinary set of equal offers, or a comfortably provisioned pool, needs only one pass.
    first, second = [], []
    held = 0
    for offer in offers:
        if held < size and held + offer.capacity <= upper:
            first.append(offer)
            held += offer.capacity
        else:
            second.append(offer)
    if held >= size:
        return [first, second]
    if caps[0] == caps[-1]:
        raise LoanError("INSUFFICIENT_INDEPENDENT_CAPACITY")
    # Either group can be labelled first, so always put the largest offer in the first one.
    # Its allowed sum is [size, total-size]. Discard branches which cannot reach that interval.
    suffix = [0] * (len(caps) + 1)
    unit = [0] * (len(caps) + 1)
    for i in range(len(caps) - 1, -1, -1):
        suffix[i] = suffix[i + 1] + caps[i]
        unit[i] = gcd(caps[i], unit[i + 1])
    seen = set()
    todo = [(1, caps[0], 1)]
    while todo:
        i, held, mask = todo.pop()
        if held > upper:
            continue
        if held >= size:
            first = [o for k, o in enumerate(offers) if mask & (1 << k)]
            second = [o for k, o in enumerate(offers) if not mask & (1 << k)]
            return [first, second]
        if held + suffix[i] < size or (i, held) in seen:
            continue
        # Every possible remaining sum is a multiple of unit[i].
        if (size - held + unit[i] - 1) // unit[i] > (upper - held) // unit[i]:
            continue
        if len(seen) >= MAX_PLACEMENT_STATES:
            raise LoanError("PLACEMENT_SEARCH_LIMIT")
        seen.add((i, held))
        todo.append((i + 1, held, mask))
        todo.append((i + 1, held + caps[i], mask | (1 << i)))
    raise LoanError("INSUFFICIENT_INDEPENDENT_CAPACITY")


def placement(offers, size, copies):
    usable = sorted((o for o in offers if o.capacity), key=lambda o: -o.capacity)
    if copies == 1:
        if sum(o.capacity for o in usable) < size:
            raise LoanError("FULL")
        groups = [usable]
    else:
        groups = two_groups(usable, size)
    plan = []
    for group in groups:
        remaining = size
        parts = []
        for offer in group:
            length = min(offer.capacity, remaining)
            parts.append((offer, length))
            remaining -= length
            if not remaining:
                break
        plan.append(parts)
    return plan


def release_quietly(store):
    # A failed or unacknowledged grant is also bounded by the owner's own expiry.
    with suppress(LoanError, OSError):
        store.clear()


def upload(source, file_size, groups, rollback):
    manifests = []
    expected_hash = None
    reserved = ciphertext = 0
    deadlines = []
    for group in groups:
        source.seek(0)
        digest = hashlib.sha256()

        def read_slab(size):
            if not file_size:
                return EMPTY_MARKER
            plain = source.read(size)
            digest.update(plain)
            return plain

        parts = []
        for offer, size in group:
            store = offer.store
            rollback.callback(release_quietly, store)
            try:
                receipt = store.write_from(size, read_slab)
            except LoanError as exc:
                if exc.code in CHANGED_OFFER:
                    raise ChangedOffer(offer, exc.code) from exc
                raise
            deadlines.append(store.expires_at)
            reserved += receipt["reserved_bytes"]
            ciphertext += receipt["ciphertext_bytes"]
            parts.append(store.ticket_part())
        if source.read(1):
            raise LoanError("SOURCE_CHANGED")
        if expected_hash is None:
            expected_hash = digest.hexdigest()
        elif not hmac.compare_digest(expected_hash, digest.hexdigest()):
            raise LoanError("SOURCE_CHANGED")
        manifests.append(parts)
    deadline = min(deadlines)
    if deadline <= time.time():
        raise LoanError("EXPIRED_DURING_PARK")
    expires_at = datetime.fromtimestamp(deadline, timezone.utc).isoformat(timespec="milliseconds")
    manifest = {"format": FORMAT, "plaintext_bytes": file_size, "sha256": expected_hash,
                "expires_at": expires_at, "copies": manifests}
    return manifest, {"reserved_bytes": reserved, "ciphertext_bytes": ciphertext}


def source_state(source):
    state = os.fstat(source.fileno())
    if not stat.S_ISREG(state.st_mode):
        raise LoanError("SOURCE_MUST_BE_REGULAR_FILE")
    return state.st_size, state.st_mtime_ns, state.st_ctime_ns


def available_offers(invites, ttl, skip):
    stores = []
    for ordinal, path in enumerate(invites, 1):
        try:
            store = LoanStore(path, ttl_seconds=ttl)
        except (OSError, LoanError) as exc:
            skip(ordinal, exc.code if isinstance(exc, LoanError) else type(exc).__name__)
            continue
        stores.append((ordinal, store))
    return discover_offers(stores, on_error=skip, require_pickup=True)


def park(file, invites, ticket, copies=1, ttl=DEFAULT_TTL):
    bounded(copies, 1, 2)
    bounded(ttl, 1, MAX_LEASE_SECONDS)
    skipped = []

    def skip(ordinal, error):
        skipped.append({"invite": ordinal, "error": error})

    source_fd = os.open(file, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(source_fd, "rb") as source, ExitStack() as rollback:
        before = source_state(source)
        file_size = before[0]
        with new_output(ticket, rollback.pop_all) as output:
            offers = available_offers(invites, ttl, skip)
            if not offers:
                obsolete = any(entry["error"] == "PICKUP_UNSUPPORTED" for entry in skipped)
                raise ParcelError("PICKUP_UNSUPPORTED" if obsolete else "NO_REACHABLE_OWNERS",
                                  skipped_invites=skipped)
            while True:
                try:
                    groups = placement(offers, max(1, file_size), copies)
                except LoanError as exc:
                    raise ParcelError(exc.code, skipped_invites=skipped) from exc
                try:
                    with ExitStack() as attempt:
                        manifest, counts = upload(source, file_size, groups, attempt)
                        rollback.enter_context(attempt.pop_all())
                    break
                except ChangedOffer as exc:
                    skip(exc.offer.owner, exc.code)
                    offers.remove(exc.offer)
            if source_state(source) != before:
                raise LoanError("SOURCE_CHANGED")
            data = (json.dumps(manifest, separators=(",", ":"), allow_nan=False) + "\n").encode()
            if len(data) > MAX_TICKET_BYTES:
                raise LoanError("TICKET_TOO_LARGE")
            output.write(data)
    owners = [len(group) for group in groups]
    return dict(counts, status="parked", plaintext_bytes=file_size, copies=copies, owners=sum(owners),
                owners_per_copy=owners, sha256=manifest["sha256"], expires_at=manifest["expires_at"],
                requested_ttl_seconds=ttl, skipped_invites=skipped)


def load_ticket(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise LoanError("TICKET_NEEDS_MODE_600")
        data = handle.read(MAX_TICKET_BYTES + 1)
    try:
        if len(data) > MAX_TICKET_BYTES:
            raise ValueError
        ticket = json.loads(data)
        size, digest, groups = ticket["plaintext_bytes"], ticket["sha256"], ticket["copies"]
        if (ticket["format"] != FORMAT or type(size) is not int or size < 0
                or type(digest) is not str or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest)
                or not isinstance(groups, list) or len(groups) not in (1, 2)):
            raise ValueError
        pins = set()
        copies = []
        for group in groups:
            if not isinstance(group, list) or not group:
                raise ValueError
            parts = [LoanStore.from_ticket_part(part) for part in group]
            if sum(store.size for store in parts) != max(1, size):
                raise ValueError
            for store in parts:
                if store.owner_fingerprint in pins:
                    raise ValueError
                pins.add(store.owner_fingerprint)
            copies.append(parts)
        return size, digest, copies
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise LoanError("INVALID_TICKET") from exc


def restore(ticket, output):
    size, expected, copies = load_ticket(ticket)
    failures = []
    with new_output(output) as temp:
        for number, parts in enumerate(copies, 1):
            temp.seek(0)
            temp.truncate()
            digest = hashlib.sha256()

            def write_slab(plain):
                if not size:
                    if plain != EMPTY_MARKER:
                        raise LoanError("CHECKPOINT_INTEGRITY")
                    return
                temp.write(plain)
                digest.update(plain)

            try:
                for store in parts:
                    store.read_to(write_slab)
                if temp.tell() != size or not hmac.compare_digest(digest.hexdigest(), expected):
                    raise LoanError("FILE_INTEGRITY")
            except LoanError as exc:
                failures.append({"copy": number, "error": exc.code})
                continue
            break
        else:
            raise ParcelError("NO_VALID_COPY", failed_copies=failures)
    return {"status": "restored", "plaintext_bytes": size, "sha256": expected, "copies": len(copies),
            "owners": sum(map(len, copies)), "copy_used": number, "failed_copies": failures}


def release(ticket):
    size, digest, copies = load_ticket(ticket)
    receipts = []
    for number, parts in enumerate(copies, 1):
        for store in parts:
            try:
                receipt = store.clear()
            except LoanError as exc:
                receipt = {"status": exc.code.lower(), "wiped_bytes": None}
            receipts.append(dict(receipt, copy=number, owner=len(receipts) + 1))
    amounts = [receipt["wiped_bytes"] for receipt in receipts]
    confirmed = None not in amounts
    return {"status": "released" if confirmed else "release_unconfirmed", "plaintext_bytes": size,
            "sha256": digest, "copies": len(copies), "owners": len(receipts), "parts": receipts,
            "wiped_bytes": sum(amounts) if confirmed else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="operation", required=True)
    add = subs.add_parser("park", aliases=["park-db"], help="store a file or SQLite snapshot in lent RAM")
    add.add_argument("file", type=Path)
    add.add_argument("--invite", type=Path, action="append", required=True)
    add.add_argument("--ticket", type=Path, required=True)
    add.add_argument("--copies", type=int, choices=(1, 2), default=1)
    add.add_argument("--ttl", type=int, default=DEFAULT_TTL, help="requested lease duration in seconds")
    get = subs.add_parser("restore", help="restore an authenticated file from the ticket")
    get.add_argument("ticket", type=Path)
    get.add_argument("--output", type=Path, required=True)
    drop = subs.add_parser("release", help="ask all owners to release the ticket's leases")
    drop.add_argument("ticket", type=Path)
    args = parser.parse_args()
    try:
        if args.operation in ("park", "park-db"):
            source = nullcontext(args.file)
            if args.operation == "park-db":
                from sqlite_snapshot import snapshot_database
                source = snapshot_database(args.file)
            with source as file:
                result = park(file, args.invite, args.ticket, args.copies, args.ttl)
            if args.operation == "park-db":
                result["source_kind"] = "sqlite_snapshot"
        elif args.operation == "restore":
            result = restore(args.ticket, args.output)
        else:
            result = release(args.ticket)
        print(json.dumps(result, allow_nan=False))
        return 0
    except (LoanError, OSError, ValueError) as exc:
        if isinstance(exc, LoanError):
            error = dict(error=exc.code, **getattr(exc, "details", {}))
            if exc.code == "PLACEMENT_SEARCH_LIMIT":
                error["detail"] = "Try fewer, larger offers for these two independent copies."
            if exc.code == "PICKUP_UNSUPPORTED":
                error["detail"] = "Update the contributing lender to a version supporting per-file pickup tickets."
        elif isinstance(exc, OSError):
            error = {"error": type(exc).__name__, "detail": exc.strerror}
        else:
            error = {"error": "INPUT_ERROR", "detail": str(exc)}
        print(json.dumps(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
