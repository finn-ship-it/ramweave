"""Joined placement and transactional failure checks using controlled lender responses."""

import unittest
from unittest.mock import patch

from contribution_client import reservation_bytes
from contribution_wire import LoanError, SLAB_BYTES, sealed_size, slab_sizes
from joined_loan import JoinedLoan, _plaintext_capacity


class MemoryStore:
    def __init__(self, owner, available, page=4096):
        self.owner_fingerprint = owner
        self.available = available
        self.page = page
        self.data = None
        self.deny_write = False
        self.lose_read = False
        self.withdrawn = False
        self.clear_count = 0

    def discover(self):
        return {"available_bytes": self.available, "page_size": self.page}

    def write(self, source):
        self.data = bytes(source)
        if self.deny_write:
            raise LoanError("FULL")
        sizes = slab_sizes(len(source))
        reserved = reservation_bytes(len(source), self.page)
        if reserved > self.available:
            raise AssertionError("planner exceeded the grant")
        return {"plaintext_bytes": len(source), "ciphertext_bytes": sum(map(sealed_size, sizes)),
                "reserved_bytes": reserved, "slabs": len(sizes)}

    def read(self, out):
        if self.lose_read:
            out[:1] = b"?"
            raise LoanError("CHECKPOINT_INTEGRITY")
        out[:] = self.data

    def clear(self):
        self.clear_count += 1
        count = sum(map(sealed_size, slab_sizes(len(self.data)))) if self.data is not None else 0
        self.data = None
        if self.withdrawn:
            return {"status": "withdrawn", "wiped_bytes": None}
        return {"status": "released", "wiped_bytes": count}


def joined(*stores):
    with patch("joined_loan.LoanStore", side_effect=stores):
        return JoinedLoan(["test invitation"] * len(stores))


class JoinedLoanTests(unittest.TestCase):
    def test_rounding_boundaries(self):
        for page in (1, 4096, 16384, 65536):
            for size in (1, 15, 16, 17, SLAB_BYTES - 1, SLAB_BYTES, SLAB_BYTES + 1,
                         2 * SLAB_BYTES + 17):
                for delta in (-1, 0, 1):
                    available = reservation_bytes(size, page) + delta
                    fit = _plaintext_capacity(available, page)
                    if fit:
                        self.assertLessEqual(reservation_bytes(fit, page), available)
                    self.assertGreater(reservation_bytes(fit + 1, page), available)

    def test_duplicate_grants_and_choose_one_if_possible(self):
        small = MemoryStore("same", 4096)
        larger = MemoryStore("same", 8192)
        separate = MemoryStore("separate", 4096)
        loan = joined(small, larger, separate)
        self.assertEqual(loan.discover()["available_bytes"], 12288)
        receipt = loan.write(b"x" * 6000)
        self.assertEqual([part["owner"] for part in receipt["parts"]], [2])
        self.assertIsNone(small.data)
        self.assertIsNone(separate.data)
        self.assertEqual(loan.clear()["wiped_bytes"], receipt["ciphertext_bytes"])

    def test_duplicate_grants_cannot_make_an_unplaceable_checkpoint_fit(self):
        shared = joined(MemoryStore("same", 4096), MemoryStore("same", 4096))
        with self.assertRaisesRegex(LoanError, "FULL"):
            shared.write(bytes(4096))

    def test_real_layout_counters_and_contiguous_output_slice(self):
        loan = joined(MemoryStore("one", 4096), MemoryStore("two", 8192, 8192))
        payload = bytes(range(256)) * 40
        receipt = loan.write(payload)
        self.assertEqual(receipt["reserved_bytes"], 12288)
        self.assertEqual(receipt["slabs"], 2)
        self.assertEqual(receipt["plaintext_bytes"], len(payload))
        self.assertEqual(len({part["owner"] for part in receipt["parts"]}), 2)
        buffer = bytearray(b"!" * (len(payload) + 2))
        with memoryview(buffer)[1:-1] as dest:
            self.assertEqual(loan.read(dest), receipt)
        self.assertEqual(buffer, b"!" + payload + b"!")
        self.assertEqual(loan.clear()["status"], "released")

    def test_partial_write_rolls_back_and_can_be_retried(self):
        first = MemoryStore("one", 4096)
        second = MemoryStore("two", 4096)
        loan = joined(first, second)
        second.deny_write = True
        original = bytearray(b"a" * 7000)
        with self.assertRaisesRegex(LoanError, "FULL"):
            loan.write(original)
        self.assertEqual(original, b"a" * len(original))
        self.assertIsNone(first.data)
        self.assertIsNone(second.data)
        second.deny_write = False
        self.assertEqual(loan.write(original)["slabs"], 2)
        loan.clear()

    def test_later_read_failure_preserves_destination_and_withdrawal_does_not_block_release(self):
        first = MemoryStore("one", 4096)
        second = MemoryStore("two", 4096)
        loan = joined(first, second)
        loan.write(b"a" * 7000)
        second.lose_read = True
        dest = bytearray(b"b" * 7000)
        with self.assertRaisesRegex(LoanError, "CHECKPOINT_INTEGRITY"):
            loan.read(dest)
        self.assertEqual(dest, b"b" * len(dest))
        first.withdrawn = True
        receipt = loan.clear()
        self.assertIsNone(receipt["wiped_bytes"])
        self.assertEqual([part["status"] for part in receipt["parts"]], ["withdrawn", "released"])
        self.assertEqual([first.clear_count, second.clear_count], [1, 1])
        self.assertEqual(loan.clear()["status"], "no_checkpoint")


if __name__ == "__main__":
    unittest.main()
