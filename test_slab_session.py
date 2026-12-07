"""Exercise the advertised checkpoint transfer extension against a real loopback lender."""

from contextlib import ExitStack
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import contribution_client
from contribution_client import LoanStore
from contribution_wire import (LoanError, MAX_HEADER, MAX_SESSION_FRAMES, MIB, SLAB_SESSION,
                               read_exact, read_header, sealed_size, send_bytes, send_header, slab_sizes)
from joined_loan import JoinedLoan
from local_offer import Owner


class SlabSessionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        work = Path(__file__).resolve().parent / ".work"
        work.mkdir(mode=0o700, exist_ok=True)
        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=work)))
        self.owner = stack.enter_context(Owner(self.directory, 1).offering("loopback", mib=4))
        self.store = LoanStore(self.owner.invite)
        self.assertEqual(self.store.transport, SLAB_SESSION)

    def reserve_on(self, conn, nbytes=16, ttl=40):
        send_header(conn, {"op": "reserve", "token": self.store.invite["token"],
                           "session_frames": 1 + len(slab_sizes(nbytes)),
                           "plaintext_bytes": nbytes, "ttl_seconds": ttl})
        return read_header(conn)["lease"]

    def put_fields(self, lease, size=16):
        return {"op": "put", "token": self.store.invite["token"], "lease": lease,
                "index": 0, "length": sealed_size(size)}

    def check_rejection(self, conn, code):
        self.assertEqual(read_header(conn), {"error": code})
        self.assertEqual(conn.recv(1), b"")

    def assert_empty(self):
        state = self.owner.inspect()
        for field in ("active_leases", "reserved_bytes", "mapped_bytes", "allocated_ciphertext_bytes"):
            self.assertEqual(state[field], 0, field)

    def wait_for_expiry(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.owner.inspect()["active_leases"] == 0:
                self.assert_empty()
                return
            time.sleep(0.1)
        self.fail("Lease remained active after expiry")

    def test_legacy_invitation_and_one_request_wire(self):
        path = self.directory / "v1.json"
        legacy = dict(self.store.invite)
        del legacy["transfer_protocol"]
        path.write_text(json.dumps(legacy))
        path.chmod(0o600)
        old = LoanStore(path)
        self.assertEqual(old.transport, "one-shot")
        with old._pinned_link() as conn:
            send_header(conn, {"op": "discover", "token": old.invite["token"]})
            self.assertEqual(read_header(conn)["available_bytes"], 4 * MIB)
            self.assertEqual(conn.recv(1), b"")
        data = b"original invitation" * 71_000
        with patch.object(socket, "create_connection", wraps=socket.create_connection) as connections:
            old.write(data)
            restored = bytearray(len(data))
            old.read(restored)
            self.assertEqual(restored, data)
            self.assertEqual(old.clear()["status"], "released")
            self.assertEqual(connections.call_count, 6)  # Reserve, two puts, two gets, release.
        self.assert_empty()

    def test_session_requires_same_grant_lease_operation_and_next_index(self):
        other_path = self.directory / "another-grant"
        self.owner.control("invite", "--output", str(other_path), "--mib", "4")
        other = LoanStore(other_path)
        cases = (({"token": other.invite["token"]}, "FORBIDDEN"), ({"token": None}, "FORBIDDEN"),
                 ({"lease": "0" * 32}, "FORBIDDEN"), ({"op": "release"}, "FORBIDDEN"),
                 ({"index": 1}, "INVALID"), ({"session_frames": 2}, "INVALID"),
                 ({"length": sealed_size(16) + MIB}, "INVALID"),
                 ({"length": float(sealed_size(16))}, "INVALID"))
        for changes, reason in cases:
            with self.subTest(fields=tuple(changes)):
                with self.store._pinned_link(transfer=True) as conn:
                    lease = self.reserve_on(conn)
                    send_header(conn, dict(self.put_fields(lease), **changes))
                    self.check_rejection(conn, reason)
                # No rejected frame reached an owner mapping.
                self.assertEqual(self.store._call("release", {"lease": lease})[0]["wiped_bytes"], 0)
        self.assert_empty()

    def test_invalid_first_and_continuation_frames_close_the_socket(self):
        for frames in (-1, True, 1, MAX_SESSION_FRAMES + 1, 3):
            with self.subTest(frames=frames), self.store._pinned_link(transfer=True) as conn:
                send_header(conn, {"op": "reserve", "token": self.store.invite["token"],
                                   "session_frames": frames, "plaintext_bytes": 16, "ttl_seconds": 60})
                self.check_rejection(conn, "INVALID")
        for wire in (struct.pack("!I", MAX_HEADER + 1), struct.pack("!I", 0),
                     struct.pack("!I", 2) + b"[]", struct.pack("!I", 1) + b"{"):
            with self.subTest(wire_size=len(wire)), self.store._pinned_link(transfer=True) as conn:
                lease = self.reserve_on(conn)
                conn.sendall(wire)
                self.check_rejection(conn, "INVALID")
            self.store._call("release", {"lease": lease})
        self.assert_empty()

    def test_expiry_between_ready_and_last_byte(self):
        for short_invite in (False, True):
            if short_invite:
                path = self.directory / "short-invitation"
                self.owner.control("invite", "--output", str(path), "--mib", "4", "--ttl", "1")
                self.store = LoanStore(path)
            with self.subTest(invitation_expires=short_invite), self.store._pinned_link(transfer=True) as conn:
                lease = self.reserve_on(conn, ttl=40 if short_invite else 1)
                fields = self.put_fields(lease)
                send_header(conn, fields)
                self.assertEqual(read_header(conn), {"ready": True})
                conn.sendall(b"x")
                self.wait_for_expiry()
                conn.sendall(bytes(fields["length"] - 1))
                self.check_rejection(conn, "INVITATION_INVALID_OR_EXPIRED" if short_invite else "EXPIRED")
            self.assert_empty()

    def test_owner_withdrawal_closes_session_mid_read_and_wipes_lease(self):
        written = self.store.write(bytes(MIB + 17))
        with self.store._pinned_link(transfer=True) as conn:
            send_header(conn, {"op": "get", "token": self.store.invite["token"], "lease": self.store.lease_id,
                               "index": 0, "session_frames": 2})
            size = read_header(conn)["payload_length"]
            self.assertEqual(read_exact(conn, size)[:4], b"RWE1")
            self.assertEqual(self.owner.control("withdraw")["wiped_bytes"], written["ciphertext_bytes"])
            self.assertEqual(conn.recv(1), b"")
        with self.assertRaisesRegex(LoanError, "WITHDRAWN"):
            self.store.read(bytearray(MIB + 17))
        self.assertIsNone(self.store.clear()["wiped_bytes"])
        self.assert_empty()

    def test_stop_during_upload_discards_partial_frame_and_exits(self):
        with self.store._pinned_link(transfer=True) as conn:
            lease = self.reserve_on(conn)
            send_header(conn, self.put_fields(lease))
            self.assertEqual(read_header(conn), {"ready": True})
            conn.sendall(b"x")
            stopped = self.owner.control("stop")
            self.assertEqual(stopped["wiped_bytes"], 0)
            self.assertEqual(stopped["active_leases"], 0)
            self.assertEqual(conn.recv(1), b"")
        self.assertEqual(self.owner.process.wait(4), 0)
        self.assertFalse((self.owner.state / "owner.sock").exists())

    def test_a_lost_put_receipt_does_not_repeat_the_put_or_reservation(self):
        checked = contribution_client.checked_header
        grants = []
        stored = []

        def lose_receipt(conn, deadline=None):
            reply = checked(conn, deadline)
            if "lease" in reply:
                grants.append(reply["lease"])
            if "stored_bytes" in reply:
                stored.append(reply["stored_bytes"])
                conn.close()
                raise EOFError("lost receipt")
            return reply

        with patch("contribution_client.checked_header", lose_receipt), self.assertRaisesRegex(LoanError, "UNAVAILABLE"):
            self.store.write(bytes(MIB + 17))
        self.assertEqual(len(grants), 1)
        self.assertEqual(stored, [sealed_size(MIB)])
        self.assertEqual(self.owner.inspect()["wiped_ciphertext_bytes_total"], sealed_size(MIB))
        self.assert_empty()

    def test_unacknowledged_reservation_expires_without_a_second_reserve(self):
        self.store = LoanStore(self.owner.invite, ttl_seconds=1)
        checked = contribution_client.checked_header
        grants = []

        def lose_grant(conn, deadline=None):
            reply = checked(conn, deadline)
            if "lease" in reply:
                grants.append(reply["lease"])
                conn.close()
                raise EOFError("lost grant")
            return reply

        with patch("contribution_client.checked_header", lose_grant), self.assertRaisesRegex(LoanError, "UNAVAILABLE"):
            self.store.write(b"checkpoint")
        self.assertEqual(len(grants), 1)
        self.assertEqual(self.store.clear()["status"], "no_checkpoint")
        self.assertTrue(self.store.discover()["lease_in_use"])
        self.wait_for_expiry()
        self.assert_empty()

    def test_declined_concurrent_reservation_keeps_the_acknowledged_lease(self):
        start = threading.Barrier(2)
        accepted = []
        failures = []

        def write_candidate(data):
            start.wait(4)
            try:
                self.store.write(data)
                accepted.append(data)
            except LoanError as exc:
                failures.append(exc.code)

        candidates = [threading.Thread(target=write_candidate, args=(data,))
                      for data in (b"first checkpoint", b"second checkpoint")]
        for thread in candidates:
            thread.start()
        for thread in candidates:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(accepted), 1)
        self.assertEqual(failures, ["CHECKPOINT_ALREADY_HELD"])
        restored = bytearray(len(accepted[0]))
        self.store.read(restored)
        self.assertEqual(restored, accepted[0])
        self.assertEqual(self.store.clear()["status"], "released")
        self.assert_empty()

    def test_pin_and_integrity_rejected_on_reused_link(self):
        self.store.invite["cert_sha256"] = "0" * 64
        with self.assertRaisesRegex(LoanError, "LENDER_IDENTITY_MISMATCH"):
            self.store.write(b"checkpoint")
        self.assert_empty()
        loan = JoinedLoan([self.owner.invite])
        source = b"x" * (MIB + 17)
        loan.write(source)
        exchange = loan._stores[0]._exchange

        def changed_second_tag(link, operation, fields, payload, expect, deadline=None):
            reply, body = exchange(link, operation, fields, payload, expect, deadline)
            if operation == "get" and fields["index"] == 1:
                body = body[:-1] + bytes([body[-1] ^ 1])
            return reply, body

        untouched = bytearray(b"!" * len(source))
        try:
            with patch.object(loan._stores[0], "_exchange", changed_second_tag), \
                    self.assertRaisesRegex(LoanError, "CHECKPOINT_INTEGRITY"):
                loan.read(untouched)
            self.assertEqual(untouched, b"!" * len(source))
        finally:
            self.assertEqual(loan.clear()["status"], "released")
        self.assert_empty()


class TransferDeadlineTests(unittest.TestCase):
    def test_partial_send_and_receive_cannot_restart_deadline(self):
        class PartialStream:
            def settimeout(self, seconds):
                self.timeout = seconds

            def recv_into(self, view):
                view[0] = 0
                return 1

            def send(self, view):
                return 1

        for method, argument in ((read_exact, 2), (send_bytes, b"ab")):
            stream = PartialStream()
            with self.subTest(method=method.__name__), \
                    patch("contribution_wire.time.monotonic", side_effect=[100.0, 101.1]), \
                    self.assertRaises(TimeoutError):
                method(stream, argument, deadline=101.0)
            self.assertEqual(stream.timeout, 1.0)


if __name__ == "__main__":
    unittest.main()
