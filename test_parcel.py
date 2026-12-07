"""Placement, transaction and credential regressions for durable borrower tickets."""

from contextlib import ExitStack
from datetime import datetime
import hashlib
from itertools import combinations_with_replacement
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import contribution_client
from contribution_client import LoanStore
from contribution_wire import LoanError
from local_offer import Owner
from parcel import load_ticket, park, placement, release, restore


def offers(capacities):
    return [SimpleNamespace(owner=i, capacity=n) for i, n in enumerate(capacities)]


class PlacementTests(unittest.TestCase):
    def test_two_independent_groups_against_exhaustive_solutions(self):
        for capacities in combinations_with_replacement(range(1, 5), 5):
            total = sum(capacities)
            reachable = {0}
            for amount in capacities:
                reachable |= {x + amount for x in reachable}
            for size in range(1, total + 1):
                with self.subTest(capacities=capacities, size=size):
                    if not any(size <= x <= total - size for x in reachable):
                        with self.assertRaisesRegex(LoanError, "INSUFFICIENT_INDEPENDENT_CAPACITY"):
                            placement(offers(capacities), size, 2)
                        continue
                    groups = placement(offers(capacities), size, 2)
                    owners = []
                    for group in groups:
                        self.assertEqual(sum(length for _, length in group), size)
                        owners.extend(offer.owner for offer, _ in group)
                    self.assertEqual(len(set(owners)), len(owners))

    def test_uniform_quick_path_and_bounded_fragmented_search(self):
        with patch("parcel.MAX_PLACEMENT_STATES", 0):
            groups = placement(offers([1] * 1000), 500, 2)
            self.assertEqual([len(group) for group in groups], [500, 500])
            with self.assertRaisesRegex(LoanError, "PLACEMENT_SEARCH_LIMIT"):
                placement(offers([3, 3, 2, 2, 2, 2]), 7, 2)
        groups = placement(offers([3, 3, 2, 2, 2, 2]), 7, 2)
        self.assertEqual([len(group) for group in groups], [3, 3])


class ParcelTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        work = Path(__file__).resolve().parent / ".work"
        work.mkdir(mode=0o700, exist_ok=True)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=work)))
        self.source = self.folder / "source.bin"
        self.ticket = self.folder / "pickup.json"
        self.output = self.folder / "restored.bin"
        self.data = b"distinct source payload" * 9001
        self.source.write_bytes(self.data)

    def host(self, ordinal):
        return self.stack.enter_context(Owner(self.folder, ordinal).offering("loopback", mib=1))

    def test_skip_bad_grants_and_save_only_scoped_pickup_material(self):
        host = self.host(1)
        invite = json.loads(host.invite.read_text())
        bad = self.folder / "expired.json"
        bad.touch(mode=0o600)
        bad.write_text(json.dumps(dict(invite, token="0" * 64)))
        malformed = self.folder / "invalid.json"
        malformed.touch(mode=0o600)
        malformed.write_text("unfinished")
        receipt = park(self.source, [self.folder / "missing", bad, malformed, host.invite], self.ticket)
        skipped = {x["invite"]: x["error"] for x in receipt["skipped_invites"]}
        self.assertEqual(skipped, {1: "FileNotFoundError", 2: "INVITATION_INVALID_OR_EXPIRED",
                                   3: "INVALID_INVITATION"})
        self.assertEqual(receipt["owners"], 1)
        self.assertAlmostEqual(datetime.fromisoformat(receipt["expires_at"]).timestamp() - time.time(),
                               600, delta=10)
        text = self.ticket.read_text()
        self.assertNotIn(invite["token"], text)
        self.assertNotIn("distinct source payload", text)
        self.assertNotIn(self.source.name, text)
        self.assertEqual(self.ticket.stat().st_mode & 0o777, 0o600)
        self.assertEqual(release(self.ticket)["wiped_bytes"], receipt["ciphertext_bytes"])
        self.assertEqual(release(self.ticket)["parts"][0]["status"], "already_released")

    def test_replan_if_an_owner_fails_after_discovery(self):
        first, spare = self.host(1), self.host(2)
        write = LoanStore.write_from
        first_pin = json.loads(first.invite.read_text())["cert_sha256"]

        def lost_reply(store, size, read):
            result = write(store, size, read)
            if store.owner_fingerprint == first_pin:
                raise LoanError("UNAVAILABLE")
            return result

        with patch.object(LoanStore, "write_from", lost_reply):
            receipt = park(self.source, [first.invite, spare.invite], self.ticket)
        self.assertEqual(receipt["skipped_invites"], [{"invite": 1, "error": "UNAVAILABLE"}])
        self.assertEqual(first.inspect()["active_leases"], 0)
        self.assertEqual(spare.inspect()["active_leases"], 1)
        self.assertEqual(restore(self.ticket, self.output)["sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(release(self.ticket)["status"], "released")

    def test_late_ticket_collision_rolls_back_every_lease(self):
        hosts = [self.host(1), self.host(2)]
        link = os.link

        def occupied(src, dst):
            Path(dst).write_bytes(b"somebody else's file")
            link(src, dst)

        with patch("parcel.os.link", occupied), self.assertRaisesRegex(LoanError, "OUTPUT_EXISTS"):
            park(self.source, [h.invite for h in hosts], self.ticket, copies=2)
        self.assertEqual(self.ticket.read_bytes(), b"somebody else's file")
        self.assertEqual([h.inspect()["reserved_bytes"] for h in hosts], [0, 0])
        self.assertFalse(list(self.folder.glob(".ramweave-*")))

    def test_empty_file_still_requires_a_live_lease(self):
        host = self.host(1)
        self.source.write_bytes(b"")
        self.assertEqual(park(self.source, [host.invite], self.ticket, ttl=1)["plaintext_bytes"], 0)
        self.assertEqual(restore(self.ticket, self.output)["sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(self.output.read_bytes(), b"")
        deadline = time.monotonic() + 5
        while host.inspect()["active_leases"] and time.monotonic() < deadline:
            time.sleep(0.05)
        other = self.folder / "after-expiry"
        with self.assertRaisesRegex(LoanError, "NO_VALID_COPY") as stopped:
            restore(self.ticket, other)
        self.assertEqual(stopped.exception.details["failed_copies"], [{"copy": 1, "error": "EXPIRED"}])
        self.assertFalse(other.exists())
        self.assertEqual(host.inspect()["reserved_bytes"], 0)

    def test_lease_without_the_scoped_token_releases_before_any_upload(self):
        host = self.host(1)
        real = contribution_client.checked_header

        def old_reserve_response(*args):
            reply = real(*args)
            reply.pop("pickup_token", None)
            return reply

        with patch("contribution_client.checked_header", old_reserve_response), \
                self.assertRaisesRegex(LoanError, "PICKUP_UNSUPPORTED"):
            park(self.source, [host.invite], self.ticket)
        self.assertFalse(self.ticket.exists())
        status = host.inspect()
        self.assertEqual(status["active_leases"], 0)
        self.assertEqual(status["wiped_ciphertext_bytes_total"], 0)

    def test_private_ticket_validation_and_fallback_after_authentication_failure(self):
        hosts = [self.host(1), self.host(2)]
        park(self.source, [h.invite for h in hosts], self.ticket, copies=2)
        self.ticket.chmod(0o644)
        with self.assertRaisesRegex(LoanError, "TICKET_NEEDS_MODE_600"):
            load_ticket(self.ticket)
        self.ticket.chmod(0o600)
        manifest = json.loads(self.ticket.read_text())
        overlap = dict(manifest, copies=[manifest["copies"][0], manifest["copies"][0]])
        self.ticket.write_text(json.dumps(overlap))
        with self.assertRaisesRegex(LoanError, "INVALID_TICKET"):
            load_ticket(self.ticket)
        manifest["copies"][0][0]["key"] = "00" * 64
        self.ticket.write_text(json.dumps(manifest))
        self.source.unlink()
        restored = restore(self.ticket, self.output)
        self.assertEqual(restored["copy_used"], 2)
        self.assertEqual(restored["failed_copies"], [{"copy": 1, "error": "CHECKPOINT_INTEGRITY"}])
        self.assertEqual(self.output.read_bytes(), self.data)
        self.assertEqual(release(self.ticket)["status"], "released")


if __name__ == "__main__":
    unittest.main()
