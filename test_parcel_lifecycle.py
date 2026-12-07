"""Exercise private parcel tickets through independent CLI processes on one Mac."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import select
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
RAM = HERE / "ram"


@dataclass
class Lender:
    state: Path
    invite: Path
    process: subprocess.Popen


class ParcelLifecycleTests(unittest.TestCase):
    def setUp(self):
        work = HERE / ".work"
        work.mkdir(mode=0o700, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="parcel-test-", dir=work)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.ticket = self.folder / "private.ticket"

    def cli(self, *args, success=True, cwd=None):
        run = subprocess.run([RAM, *map(str, args)], cwd=cwd or self.folder, capture_output=True,
                             text=True, timeout=20)
        if success is True:
            self.assertEqual(run.returncode, 0, f"{args[0]} failed: {run.stderr.strip()}")
        elif success is False:
            self.assertNotEqual(run.returncode, 0, f"{args[0]} unexpectedly succeeded")
        return run

    @contextmanager
    def lender(self, name):
        state = self.folder / name
        invite = self.folder / f"{name}.invite"
        with subprocess.Popen([RAM, "offer", "--bind", "loopback", "--port", "0",
                               "--mib", "1", "--state-dir", state], cwd=self.folder,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 15)[0], "Lender timed out")
                ready = json.loads(process.stdout.readline())
                self.assertEqual((ready["status"], ready["bind"], ready["pid"]),
                                 ("ready", "loopback", process.pid))
                self.cli("invite", "--state-dir", state, "--mib", 1, "--ttl", 300, "--output", invite)
                yield Lender(state, invite, process)
            finally:
                if process.poll() is None:
                    try:
                        self.cli("stop", "--state-dir", state)
                        process.wait(timeout=5)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait(timeout=5)

    def image_fixture(self, width, height):
        # Identical noise images across comparison arms, with no private user data.
        path = self.folder / "Test picture.ppm"
        header = f"P6\n{width}  {height}\n255\n".encode("ascii")
        pixels = hashlib.shake_256(b"RamWeave fixture " + header).digest(width * height * 3)
        path.write_bytes(header + pixels)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def park(self, source, *invites, copies=1, success=True):
        args = ["park", source, "--ticket", self.ticket, "--copies", copies, "--ttl", 120]
        for invitation in invites:
            args.extend(["--invite", invitation])
        return self.cli(*args, success=success)

    def owner_state(self, lender):
        return json.loads(self.cli("inspect", "--state-dir", lender.state).stdout)

    def assert_empty(self, lender):
        state = self.owner_state(lender)
        for field in ("active_leases", "reserved_bytes", "allocated_ciphertext_bytes", "mapped_bytes"):
            self.assertEqual(state[field], 0, f"{lender.state.name} retained {field}")

    def remove_generated_source(self, source, digest):
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.assertLess(self.ticket.stat().st_size, source.stat().st_size // 4)
        self.assertEqual(self.ticket.stat().st_mode & 0o077, 0)
        source.unlink()  # After this, the fresh borrower has only a ticket and the lenders.

    def assert_restore(self, digest):
        output = self.ticket.parent / "Restored picture.ppm"
        self.cli("restore", self.ticket, "--output", output, cwd=self.ticket.parent)
        self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), digest)

    def test_two_lenders_hold_a_parcel_that_neither_can_hold_alone(self):
        source, digest = self.image_fixture(1000, 500)
        self.assertEqual(source.stat().st_size, 1_500_017)
        with ExitStack() as offers:
            lenders = []
            for name in ("first", "second"):
                lender = offers.enter_context(self.lender(name))
                lenders.append(lender)
                self.park(source, lender.invite, success=False)
                self.assertFalse(self.ticket.exists())
                self.assert_empty(lender)
            self.park(source, *(lender.invite for lender in lenders))
            for lender in lenders:
                state = self.owner_state(lender)
                self.assertEqual(state["active_leases"], 1)
                self.assertGreater(state["allocated_ciphertext_bytes"], 0)
            self.remove_generated_source(source, digest)
            recipient = self.folder / "fresh borrower"
            recipient.mkdir(mode=0o700)
            self.ticket = self.ticket.rename(recipient / "moved.ticket")
            for lender in lenders:
                lender.invite.unlink()
            self.assert_restore(digest)
            self.cli("release", self.ticket, cwd=recipient)
            for lender in lenders:
                self.assert_empty(lender)
            after_release = self.folder / "after-release.ppm"
            self.cli("restore", self.ticket, "--output", after_release, success=False)
            self.assertFalse(after_release.exists())

    def test_two_invitations_from_one_lender_cannot_supply_two_copies(self):
        source, _ = self.image_fixture(512, 256)
        with self.lender("only") as lender:
            another = self.folder / "another.invite"
            self.cli("invite", "--state-dir", lender.state, "--mib", 1, "--output", another)
            self.park(source, lender.invite, another, copies=2, success=False)
            self.assertFalse(self.ticket.exists())
            self.assert_empty(lender)

    def test_single_copy_is_unavailable_when_its_only_lender_disappears(self):
        source, digest = self.image_fixture(512, 256)
        with self.lender("only") as lender:
            self.park(source, lender.invite)
            self.remove_generated_source(source, digest)
            lender.process.kill()
            lender.process.wait(timeout=5)
            output = self.folder / "missing.ppm"
            self.cli("restore", self.ticket, "--output", output, success=False)
            self.assertFalse(output.exists())

    def check_replica_loss(self, *, withdraw):
        source, digest = self.image_fixture(512, 256)
        with self.lender("first") as first, self.lender("second") as second:
            self.park(source, first.invite, second.invite, copies=2)
            for lender in (first, second):
                self.assertGreaterEqual(self.owner_state(lender)["allocated_ciphertext_bytes"],
                                        source.stat().st_size)
            self.remove_generated_source(source, digest)
            if withdraw:
                self.cli("withdraw", "--state-dir", second.state)
                self.assert_empty(second)
                survivor = first
            else:
                first.process.kill()
                first.process.wait(timeout=5)
                survivor = second
            self.assert_restore(digest)
            released = self.cli("release", self.ticket, success=None)
            receipt = json.loads(released.stdout)
            if withdraw:
                self.assertIn(receipt["status"], ("released", "release_unconfirmed"))
            else:
                self.assertEqual(receipt["status"], "release_unconfirmed")
                self.assertIsNone(receipt["wiped_bytes"])
            self.assert_empty(survivor)

    def test_replica_survives_second_lenders_withdrawal(self):
        self.check_replica_loss(withdraw=True)

    def test_replica_survives_first_lenders_abrupt_exit(self):
        self.check_replica_loss(withdraw=False)

    def test_wrong_digest_publishes_no_output_and_existing_files_are_preserved(self):
        source, digest = self.image_fixture(512, 256)
        with self.lender("only") as lender:
            self.park(source, lender.invite)
            self.remove_generated_source(source, digest)
            copies = self.folder / "restores"
            copies.mkdir()
            existing = copies / "existing.ppm"
            existing.write_bytes(b"Keep the existing destination")
            self.cli("restore", self.ticket, "--output", existing, success=False)
            self.assertEqual(existing.read_bytes(), b"Keep the existing destination")

            description = json.loads(self.ticket.read_text())
            self.assertEqual(description["sha256"], digest)
            description["sha256"] = "0" * 64
            damaged = self.folder / "damaged.ticket"
            damaged.touch(mode=0o600, exist_ok=False)
            damaged.write_text(json.dumps(description))
            self.cli("restore", damaged, "--output", copies / "from-damaged.ppm", success=False)
            self.assertEqual(list(copies.iterdir()), [existing])
            self.assert_restore(digest)
            self.cli("release", self.ticket)
            self.assert_empty(lender)


if __name__ == "__main__":
    unittest.main()
