"""Place a checkpoint across explicitly invited, certificate-pinned lender processes."""

import argparse
from dataclasses import dataclass
import json
import mmap
import threading

from contribution_client import LoanStore, reservation_bytes
from contribution_wire import LoanError, MAX_OFFER, bounded


_COUNTERS = ("plaintext_bytes", "ciphertext_bytes", "reserved_bytes", "slabs")


def _plaintext_capacity(available, page):
    """Largest plaintext whose independently page-rounded encrypted slabs fit."""
    low, high = 0, available
    while low < high:
        trial = (low + high + 1) // 2
        if reservation_bytes(trial, page) <= available:
            low = trial
        else:
            high = trial - 1
    return low


@dataclass
class _Offer:
    owner: int
    store: LoanStore
    available: int
    page: int
    capacity: int


@dataclass
class _Part:
    offer: _Offer
    size: int
    receipt: dict


def discover_offers(numbered_stores, on_error=None, *, require_pickup=False):
    """Return one live, page-adjusted offer for each pinned lender identity."""
    owners = {}
    for ordinal, store in numbered_stores:
        try:
            info = store.discover()
            if require_pickup and not info.get("pickup_supported"):
                raise LoanError("PICKUP_UNSUPPORTED")
        except LoanError as exc:
            if on_error is None:
                raise
            on_error(ordinal, exc.code)
            continue
        available = bounded(info.get("available_bytes"), 0, MAX_OFFER)
        page = bounded(info.get("page_size"), 1, 1024 * 1024)
        offer = _Offer(ordinal, store, available, page, _plaintext_capacity(available, page))
        # Multiple tokens on one process share its physical offer. Use its best grant once.
        pin = store.owner_fingerprint
        if pin not in owners or offer.available > owners[pin].available:
            owners[pin] = offer
    return sorted(owners.values(), key=lambda offer: offer.owner)


class JoinedLoan:
    """Borrower-local part order and keys live only for the lifetime of this store."""

    def __init__(self, invitation_paths, ttl_seconds=60, *, transport="auto"):
        self._stores = [LoanStore(path, ttl_seconds=ttl_seconds, transport=transport)
                        for path in invitation_paths]
        if not self._stores:
            raise LoanError("NO_INVITATIONS")
        self._parts = []
        self._size = 0
        self._lock = threading.Lock()

    def _offers(self):
        return discover_offers(enumerate(self._stores, start=1))

    def discover(self):
        offers = self._offers()
        return {
            "owners": len(offers),
            "available_bytes": sum(offer.available for offer in offers),
            "plaintext_capacity_bytes": sum(offer.capacity for offer in offers),
            "parts": [{"owner": offer.owner, "available_bytes": offer.available,
                       "page_size": offer.page, "plaintext_capacity_bytes": offer.capacity}
                      for offer in offers],
        }

    def _receipt(self):
        receipt = {key: sum(part.receipt[key] for part in self._parts) for key in _COUNTERS}
        receipt["parts"] = [dict(part.receipt, owner=part.offer.owner) for part in self._parts]
        return receipt

    def write(self, data):
        with self._lock, memoryview(data).cast("B") as source:
            if self._parts:
                raise LoanError("CHECKPOINT_ALREADY_HELD")
            if not source:
                raise LoanError("INVALID")
            offers = sorted(self._offers(), key=lambda offer: offer.capacity, reverse=True)
            if sum(offer.capacity for offer in offers) < len(source):
                raise LoanError("FULL")
            offset = 0
            try:
                for offer in offers:
                    size = min(len(source) - offset, offer.capacity)
                    part = _Part(offer, size, {})
                    self._parts.append(part)  # Include even a partially acknowledged write in rollback.
                    with source[offset:offset + size] as piece:
                        receipt = offer.store.write(piece)
                    part.receipt = {key: receipt[key] for key in _COUNTERS}
                    offset += size
                    if offset == len(source):
                        break
                result = self._receipt()
                self._size = len(source)
                return result
            except BaseException:
                try:
                    self._release()
                except Exception:
                    pass  # The caller gets the original error and can retry unacknowledged releases.
                raise

    def read(self, out):
        with self._lock:
            if not self._size:
                raise LoanError("NO_CHECKPOINT")
            try:
                dest = memoryview(out).cast("B")
            except (TypeError, ValueError) as exc:
                raise LoanError("OUTPUT_BUFFER_SIZE_OR_ACCESS") from exc
            with dest:
                if dest.readonly or len(dest) != self._size:
                    raise LoanError("OUTPUT_BUFFER_SIZE_OR_ACCESS")
                # Publish no prefix to the application if authentication or access fails later.
                with mmap.mmap(-1, self._size) as staging, memoryview(staging) as view:
                    offset = 0
                    for part in self._parts:
                        with view[offset:offset + part.size] as piece:
                            part.offer.store.read(piece)
                        offset += part.size
                    dest[:] = view
            return self._receipt()

    def _release(self):
        self._size = 0
        if not self._parts:
            return {"status": "no_checkpoint", "wiped_bytes": 0, "parts": []}
        pending = []
        receipts = []
        first_error = None
        for part in self._parts:
            try:
                receipt = part.offer.store.clear()
                receipts.append({"owner": part.offer.owner, "status": receipt["status"],
                                 "wiped_bytes": receipt["wiped_bytes"]})
            except Exception as exc:
                pending.append(part)
                if first_error is None:
                    first_error = exc
        self._parts = pending
        if first_error is not None:
            raise first_error
        counts = [receipt["wiped_bytes"] for receipt in receipts]
        confirmed = all(count is not None for count in counts)
        return {"status": "released" if confirmed else "release_unconfirmed",
                "wiped_bytes": sum(counts) if confirmed else None, "parts": receipts}

    def clear(self):
        with self._lock:
            return self._release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Inspect available capacity on invited lenders.")
    parser.add_argument("--invite", action="append", required=True, help="private invitation file (repeatable)")
    args = parser.parse_args()
    try:
        print(json.dumps(JoinedLoan(args.invite).discover(), indent=2))
    except (LoanError, OSError) as error:
        parser.exit(1, str(error) + "\n")
