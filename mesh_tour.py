"""A real, disposable handoff on one Mac, from contributor launch to recovered project."""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from local_offer import Owner, require

HERE = Path(__file__).resolve().parent


def run(*, bind, say):
    def parcel(*args):
        result = subprocess.run([sys.executable, "-B", str(HERE / "parcel.py"), *map(str, args)],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "The file transfer failed.")
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory(prefix=".mesh-tour-", dir=HERE) as scratch, ExitStack() as hosts:
        root = Path(scratch)
        hosts_pair = []
        for i in (1, 2):
            hosts_pair.append(hosts.enter_context(Owner(root, i).offering(bind, mib=2)))
        first, second = hosts_pair
        say("Two contributors joined on this Mac, each offering 2 MiB of RAM.")
        original, ticket, output = (root / f for f in ("studio.sqlite", "pickup.json", "restored.sqlite"))
        with closing(sqlite3.connect(original)) as studio:
            studio.execute("CREATE TABLE revisions(name TEXT PRIMARY KEY, description TEXT NOT NULL)")
            studio.execute("INSERT INTO revisions VALUES ('A', 'Initial drawing')")
            studio.commit()
            require(studio.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal",
                    "Could not start the live database example.")
            studio.execute("PRAGMA wal_autocheckpoint=0")
            studio.execute("INSERT INTO revisions VALUES ('B', 'Revised mounting position')")
            studio.commit()
            studio.execute("INSERT INTO revisions VALUES ('draft', 'Unfinished edit')")
            with closing(sqlite3.connect(original.as_uri() + "?immutable=1", uri=True)) as main_only:
                rows_in_main = main_only.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            require(rows_in_main == 1, "The example requires a committed revision in the live journal.")
            parked = parcel("park-db", original, "--ticket", ticket, "--copies", 2,
                            "--invite", first.invite, "--invite", second.invite, "--ttl", 180)
        require(parked["copies"] == 2 and parked["owners"] == 2, "Two copies were not confirmed.")
        held = [o.inspect()["allocated_ciphertext_bytes"] for o in hosts_pair]
        require(min(held) > 0, "Each contributor must actually hold encrypted data.")
        say("The sender parked a live database on both contributors, including its latest saved edit.")
        original.unlink()  # Only the disposable example created above.
        first.control("stop")
        first.process.wait(timeout=8)
        say("One contributor left. The example sender's copy is gone.")
        restored = parcel("restore", ticket, "--output", output)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        require(digest == parked["sha256"] == restored["sha256"], "Restored content differed.")
        with sqlite3.connect(output) as db:
            check = db.execute("PRAGMA integrity_check").fetchone()[0]
            rows = db.execute("SELECT name FROM revisions ORDER BY name").fetchall()
            require(check == "ok" and rows == [("A",), ("B",)], "Recovered project could not be opened.")
            db.execute("INSERT INTO revisions VALUES ('C', 'Continued after handoff')")
        db.close()
        with sqlite3.connect(output) as db:
            count = db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
        db.close()
        require(count == 3, "New edit did not survive reopening.")
        say("A fresh recipient restored exactly the original bytes and saved a third revision.")
        released = parcel("release", ticket)
        state = second.inspect()
        require(state["reserved_bytes"] == state["allocated_ciphertext_bytes"] == 0,
                "The surviving contributor still has a reservation.")
        require(released["status"] == "release_unconfirmed", "Missing owner must be reported.")
        say("The remaining contributor freed its RAM. The departed one could no longer acknowledge release.")
        return {"physical_macs": 1, "bind": bind, "contributor_processes": 2, "copies": 2,
                "initial_file_bytes": parked["plaintext_bytes"], "ciphertext_bytes_at_each_owner": held,
                "sender_exited_before_restore": True, "removed_example_original": True,
                "owners_stopped_before_restore": 1, "sha256_match": True, "sha256": digest,
                "committed_revisions_in_main_before_park": rows_in_main,
                "committed_revisions_recovered": len(rows), "uncommitted_draft_excluded": True,
                "sqlite_integrity": check, "revisions_after_edit": count,
                "survivor_reserved_bytes_after_release": state["reserved_bytes"],
                "release": released["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", choices=("loopback", "tailscale"), default="loopback",
                        help="Both endpoints remain on this Mac.")
    parser.add_argument("--json", action="store_true", help="Print the measured result as JSON.")
    args = parser.parse_args()
    try:
        result = run(bind=args.bind, say=(lambda msg: None) if args.json else
                     (lambda msg: print(msg, flush=True)))
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Tour could not finish: {exc}\n")
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("Handoff complete. Both temporary contributors have stopped.")


if __name__ == "__main__":
    main()
