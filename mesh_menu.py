"""Local terminal entry point for offering RAM and picking up parked files on macOS."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import signal
import stat
import subprocess
import sys
import tempfile

from contribution_client import load_invitation
from contribution_wire import (LoanError, MAX_INVITE_SECONDS, MAX_LEASE_SECONDS,
                               MAX_OFFER, MIB, SLAB_SESSION)
from joined_loan import JoinedLoan


HERE = Path(__file__).resolve().parent
MENU = """
  1  Try a handoff on this Mac
  2  Contribute RAM
  3  Create a private invitation
  4  Join with invitations and check available space
  5  Park a file
  6  Restore a file with a pickup ticket
  7  Release a parked file
  8  Inspect, revoke or stop my offer
  9  Show my private files in Finder
  0  Quit"""

MESSAGES = {
    "CHECKPOINT_INTEGRITY": "The recovered data failed its integrity check.",
    "EXPIRED_DURING_PARK": "The invitation or loan expired during upload. Use a fresh invitation and retry.",
    "EXPIRED": "The loan has expired.",
    "FileExistsError": "That name is already in use. Choose a new file name.",
    "FileNotFoundError": "The file or folder could not be found.",
    "FULL": "There is too little free space for this file. Add another invitation or choose a smaller file.",
    "INSUFFICIENT_INDEPENDENT_CAPACITY": "Two separate copies do not fit across these offers. Add more space or choose one copy.",
    "INVALID_INVITATION": "This file is not a valid RamWeave invitation.",
    "INVALID_TICKET": "This file could not be read as a RamWeave pickup ticket.",
    "INVITATION_BUSY": "This invitation already holds a file. Use another invitation or release that file.",
    "INVITATION_LIMIT": "This offer has reached its invitation limit.",
    "INVITATION_INVALID_OR_EXPIRED": "The invitation has expired or been revoked. Ask for a fresh one.",
    "INVITATION_NEEDS_MODE_600": "The invitation must be a private regular file. In Finder’s Get Info, allow only your account to read it.",
    "LENDER_IDENTITY_MISMATCH": "The contributor’s identity has changed. Ask the contributor for a new invitation.",
    "NO_VALID_COPY": "No complete, verified copy could be recovered. Check the contributors are online and the loan is still active.",
    "NO_REACHABLE_OWNERS": "No contributor could be reached. Check the private network and the saved invitations in option 4.",
    "OUTPUT_EXISTS": "That name is already in use. Choose a new file name.",
    "OWNER_ALREADY_RUNNING": "An offer is already using this folder. Inspect it with option 8.",
    "PermissionError": "Your account does not have permission to use that file or folder.",
    "PICKUP_UNSUPPORTED": "This contributor uses an older version. Ask them to run the current kit and issue a fresh invitation.",
    "PLACEMENT_SEARCH_LIMIT": "RamWeave could not find room for two separate copies within its search limit. Try larger offers or one copy.",
    "RELEASED": "The RAM for this file has already been released.",
    "SOURCE_CHANGED": "The source changed during upload. Pause edits, or use a live snapshot for a SQLite database.",
    "STATE_DIR_MUST_BE_PRIVATE": "The offer folder must be owned by your account and private to it.",
    "TICKET_NEEDS_MODE_600": "The pickup ticket must be a private regular file. In Finder’s Get Info, allow only your account to read it.",
    "UNAVAILABLE": "The contributor is unreachable. Check that both Macs are awake and connected to their private network.",
    "WITHDRAWN": "The contributor has revoked this offer.",
}


class Problem(Exception):
    """A local, user-readable failure."""


class CommandError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(explanation(code))


class Back(Exception):
    """Return to the main menu from a prompt."""


def explanation(code):
    if code in MESSAGES:
        return MESSAGES[code]
    if re.fullmatch(r"[A-Z][A-Z_0-9]{1,79}", code):
        return code.replace("_", " ").capitalize() + "."
    if "Tailscale" in code and code.endswith("."):
        return code
    return "The operation could not finish. Check the selected files and the contributor’s connection."


def command_code(output):
    try:
        code = json.loads(output)["error"]
        if isinstance(code, str):
            return code
    except (KeyError, TypeError, ValueError):
        pass
    return "COMMAND_FAILED"


def ram_args(*args):
    return [str(HERE / "ram"), *map(str, args)]


def ram_env():
    return dict(os.environ, RAMWEAVE_PYTHON=sys.executable)


def ram(*args):
    result = subprocess.run(ram_args(*args), env=ram_env(), capture_output=True, text=True)
    if result.returncode:
        raise CommandError(command_code(result.stderr))
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise Problem("The local RamWeave command returned an unreadable receipt.") from None


def private_folder(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Problem(f"RamWeave needs a folder owned by you and private to you at {path}")
    return path


def readable_size(size):
    if size < 1024:
        return f"{size:,} bytes"
    if size < MIB:
        return f"{size / 1024:,.1f} KiB"
    return f"{size / MIB:,.1f} MiB"


def number(label, minimum, maximum, default):
    while True:
        reply = input(f"{label} ({minimum}–{maximum}) [{default}]: ").strip()
        if reply.lower() == "b":
            raise Back
        if not reply:
            return default
        if reply.isascii() and reply.isdigit() and len(reply) <= 9 and minimum <= int(reply) <= maximum:
            return int(reply)
        print("Enter a whole number in that range, or B to go back.")


def confirm(prompt):
    return input(prompt + " [y/N]: ").strip().lower() in ("y", "yes")


def typed_path(value):
    value = value.strip()
    # Finder may shell-quote a dragged path. A pasted plain path may itself contain spaces.
    try:
        literal = Path(value).expanduser()
        if not os.path.lexists(literal):
            pieces = shlex.split(value)
            if len(pieces) == 1:
                literal = Path(pieces[0]).expanduser()
    except ValueError:
        pass  # An apostrophe in an ordinary file name need not form a shell quote.
    except RuntimeError:
        raise Problem("That home folder could not be found. Use a full path or choose the file in Finder.") from None
    return literal.absolute()


def choose_path(label, *, new=False):
    print(label + ". Drag a file path here, type it, or press Return for Finder.")
    raw = input("Path (B to go back): ").strip()
    if raw.lower() == "b":
        raise Back
    if raw:
        path = typed_path(raw)
    else:
        if not sys.stdin.isatty():
            raise Back
        script = ('POSIX path of (choose file name with prompt "Save the recovered file under a new name")'
                  if new else 'POSIX path of (choose file with prompt "Select a file for RamWeave")')
        result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True)
        if result.returncode:
            if "(-128)" in result.stderr:
                raise Back
            raise Problem("Finder could not open the file chooser. Type or drag the path instead.")
        path = Path(result.stdout.rstrip("\n"))
    if new:
        if os.path.lexists(path):
            raise Problem("That name already exists. Choose a new name for the restored file.")
        if not path.parent.is_dir():
            raise Problem("The destination folder does not exist.")
    elif not path.is_file() or path.is_symlink():
        raise Problem("Choose the original regular file. Check the path or use Finder.")
    return path


def unique_path(folder, label, suffix):
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return folder / f"{label}-{timestamp}-{secrets.token_hex(3)}{suffix}"


def short_name(value):
    # Values may come from someone else's file. Keep terminal control characters out.
    return "".join(c for c in str(value) if c.isprintable()).strip()[:70] or "Invitation"


def filename_part(value, fallback):
    return re.sub(r"[^\w.-]+", "-", value, flags=re.UNICODE).strip("-.")[:45] or fallback


def reveal(path):
    args = ["/usr/bin/open", str(path)] if path.is_dir() else ["/usr/bin/open", "-R", str(path)]
    if subprocess.run(args, capture_output=True).returncode:
        raise Problem(f"Finder could not show the file. Its path is {path}")


@dataclass
class Peer:
    path: Path
    name: str
    owner: str = ""
    capacity: int = 0
    error: str = ""


def read_peers(folder):
    peers = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.name):
        peer = Peer(path, "Saved invitation")
        try:
            grant = load_invitation(path)
            peer.name = short_name(grant.get("local_name", "Invitation"))
            peer.owner = grant["cert_sha256"]
            peer.capacity = JoinedLoan([grant]).discover()["plaintext_capacity_bytes"]
        except (LoanError, OSError) as exc:
            peer.error = explanation(exc.code if isinstance(exc, LoanError) else type(exc).__name__)
        peers.append(peer)
    return peers


def usable_peers(peers):
    best = {}
    for peer in peers:
        if peer.error or not peer.capacity:
            continue
        if peer.owner not in best or peer.capacity > best[peer.owner].capacity:
            best[peer.owner] = peer
    return list(best.values())


def add_invitation(source, joined):
    grant = load_invitation(source)
    # A second copy or a renamed original is still the same grant.
    identity = hashlib.sha256(bytes.fromhex(grant["cert_sha256"] + grant["token"])).hexdigest()
    target = joined / (identity + ".json")
    saved = {key: grant[key] for key in ("version", "address", "port", "cert_sha256", "token")}
    if grant.get("transfer_protocol") == SLAB_SESSION:
        saved["transfer_protocol"] = SLAB_SESSION
    saved["local_name"] = short_name(source.stem)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=joined, prefix=".import-") as work:
        json.dump(saved, work)
        work.flush()
        try:
            os.link(work.name, target)
        except FileExistsError:
            return False
    return True


class MeshMenu:
    def __init__(self):
        self.private = private_folder(HERE / ".ramweave")
        self.owner = private_folder(self.private / "owner")
        self.outbox = private_folder(self.private / "invitations")
        self.joined = private_folder(self.private / "joined")
        self.tickets = private_folder(self.private / "tickets")
        self.process = None

    def control(self, operation, *args):
        return ram(operation, "--state-dir", self.owner, *args)

    def status(self):
        if not os.path.lexists(self.owner / "owner.sock"):
            return None
        try:
            return self.control("inspect")
        except CommandError as error:
            if error.code in ("FileNotFoundError", "ConnectionRefusedError"):
                return None
            raise

    def close_my_process(self):
        proc = self.process
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()
        self.process = None

    def offer(self):
        if self.status() is not None:
            raise Problem("This folder already has a contributor running. Option 8 shows its status.")
        self.close_my_process()
        print("Choose how much RAM people may use for encrypted storage. RamWeave also uses some memory to run.")
        limit = number("Storage limit in MiB", 1, MAX_OFFER // MIB, 16)
        print("1  My private Tailscale network, for people on connected devices")
        print("2  This Mac only, for practice")
        mode = "tailscale" if number("Where to offer", 1, 2, 1) == 1 else "loopback"
        print("Keep this window open. Quitting will stop this offer and discard the data it holds.")
        if not confirm("Start the offer now?"):
            return
        print("Opening the private listener…", flush=True)
        proc = subprocess.Popen(ram_args("offer", "--state-dir", self.owner, "--mib", limit,
                                        "--bind", mode, "--port", 0),
                                env=ram_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.process = proc
        ready = False
        try:
            if not select.select([proc.stdout], [], [], 40)[0]:
                raise Problem("The contributor took too long to start. Check the local Tailscale connection.")
            line = proc.stdout.readline()
            try:
                receipt = json.loads(line)
            except ValueError:
                raise Problem("The contributor could not start. Check this folder’s permissions and Python installation.") from None
            if "error" in receipt:
                raise CommandError(command_code(line))
            ready = (receipt.get("status") == "ready" and receipt.get("bind") == mode
                     and receipt.get("pid") == proc.pid)
            if not ready:
                raise Problem("The contributor did not confirm its private listener.")
        finally:
            if not ready:
                self.close_my_process()
        where = "your private Tailscale network" if mode == "tailscale" else "this Mac"
        print(f"Offering up to {limit} MiB on {where}. Choose 3 to invite someone.")

    def invite(self):
        state = self.status()
        if not state or state["status"] != "offering":
            raise Problem("Start an offer with option 2. If you revoked an old offer, close it with option 8 first.")
        limit = state["owner_limit_bytes"] // MIB
        allowance = number("Invitation allowance in MiB", 1, limit, limit)
        lifetime = number("Valid for how many minutes", 1, MAX_INVITE_SECONDS // 60,
                          min(60, MAX_INVITE_SECONDS // 60))
        label = input("Name for this invitation [guest]: ").strip()
        stem = filename_part(label, "guest")
        output = unique_path(self.outbox, stem + "-invite", ".json")
        self.control("invite", "--mib", allowance, "--ttl", lifetime * 60, "--output", output)
        print(f"Private invitation created for {allowance} MiB, valid for {lifetime} minutes.\n{output}")
        print("Give this file privately to the intended borrower. Anyone holding it can use its allowance.")
        if sys.stdin.isatty() and confirm("Show the invitation in Finder?"):
            reveal(output)

    def join(self):
        while True:
            if any(self.joined.glob("*.json")):
                print("Checking the contributors on your saved invitations…", flush=True)
            peers = read_peers(self.joined)
            usable = usable_peers(peers)
            print()
            for index, peer in enumerate(peers, 1):
                if peer.error:
                    detail = peer.error
                elif not peer.capacity:
                    detail = "In use or no space available."
                elif peer not in usable:
                    detail = "Another invitation on this list already covers this contributor."
                else:
                    detail = f"{peer.capacity:,} file bytes available ({readable_size(peer.capacity)})."
                print(f"  {index}  {peer.name} — {detail}")
            if not peers:
                print("No invitations saved. Add a private invitation from a contributor.")
            else:
                print(f"Space for one copy across {len(usable)} available offers: "
                      f"{readable_size(sum(peer.capacity for peer in usable))}.")
            action = input("A add an invitation · F forget one · R refresh · Return for main menu: ").strip().lower()
            if action in ("", "b"):
                return
            if action == "a":
                path = choose_path("Select the contributor’s private invitation file")
                if add_invitation(path, self.joined):
                    print("Invitation saved on this Mac. Checking the contributor’s current space…", flush=True)
                else:
                    print("This invitation is already saved.")
            elif action == "f" and peers:
                index = number("Invitation number to forget", 1, len(peers), 1)
                peer = peers[index - 1]
                if confirm(f"Forget the saved copy of {peer.name}?"):
                    peer.path.unlink(missing_ok=True)
                    print("Invitation removed from this Mac’s list.")
            elif action != "r":
                print("Choose A, F, R, or press Return.")

    def park(self):
        print("Checking your invited contributors…", flush=True)
        peers = read_peers(self.joined)
        usable = usable_peers(peers)
        if not usable:
            raise Problem("No usable invitation has free space. Open option 4 to add an invitation or check its status.")
        total = sum(peer.capacity for peer in usable)
        print(f"Available offers: {len(usable)}. Space for one copy: {total:,} bytes ({readable_size(total)}).")
        source = choose_path("Select the original file to park")
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Problem("Choose a regular file.")
            sqlite = handle.read(16) == b"SQLite format 3\x00"
        operation = "park"
        if sqlite:
            print("This is a SQLite database. A live snapshot includes committed changes while the database is open.")
            print("1  Take a consistent database snapshot (recommended)\n2  Read the ordinary file bytes")
            if number("How to park this database", 1, 2, 1) == 1:
                operation = "park-db"
        print("1  Pool available space. Restoring needs every contributor holding part of this copy.")
        print("2  Keep two copies on separate offers. Use different Macs to protect against a Mac going offline.")
        copies = number("Copies", 1, 2, 1)
        if copies > len(usable):
            raise Problem("Two copies need at least two different contributor offers. Add another invitation in option 4.")
        maximum = MAX_LEASE_SECONDS // 60
        minutes = number("Keep for up to how many minutes", 1, maximum, min(60, maximum))
        print("An invitation can expire sooner. Keep the original file in case contributors leave.")
        ticket = unique_path(self.tickets, "pickup", "-" + filename_part(source.name, "file") + ".json")
        args = [operation, source, "--ticket", ticket, "--copies", copies, "--ttl", minutes * 60]
        for peer in peers:
            if not peer.error and peer.capacity:
                args.extend(["--invite", peer.path])
        print("Parking the file…", flush=True)
        result = ram(*args)
        copies_text = "one copy" if result["copies"] == 1 else "two copies"
        print(f"Parked {result['plaintext_bytes']:,} bytes in {copies_text} across {result['owners']} contributor offer(s).")
        deadline = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00")).astimezone()
        print(f"Expires by {deadline:%d %b %Y at %H:%M:%S %Z}.\nPrivate pickup ticket: {ticket}")
        print("The ticket holds the recovery keys. Keep it private or give it directly to the intended recipient.")
        if sys.stdin.isatty() and confirm("Show the pickup ticket in Finder?"):
            reveal(ticket)

    def choose_ticket(self):
        files = sorted(self.tickets.glob("*.json"), reverse=True)
        if not files:
            return choose_path("Select your private pickup ticket")
        for index, path in enumerate(files, 1):
            print(f"  {index}  {short_name(path.stem)}")
        answer = input("Ticket number [1], F for another file, or B to go back: ").strip().lower()
        if answer == "b":
            raise Back
        if answer == "f":
            return choose_path("Select your private pickup ticket")
        if not answer:
            return files[0]
        if answer.isascii() and answer.isdigit() and len(answer) <= 9 and 1 <= int(answer) <= len(files):
            return files[int(answer) - 1]
        raise Problem("Choose a ticket number from the list or F to select another file.")

    def restore(self):
        ticket = self.choose_ticket()
        output = choose_path("Choose a new destination for the restored file", new=True)
        print("Recovering and verifying the file…", flush=True)
        result = ram("restore", ticket, "--output", output)
        print(f"Restored {result['plaintext_bytes']:,} verified bytes to {output}")
        if result["copies"] > 1:
            print(f"Recovered from copy {result['copy_used']} of {result['copies']}.")
        print(f"SHA-256  {result['sha256']}")

    def release(self):
        ticket = self.choose_ticket()
        print("Releasing asks every contributor holding this file to free its RAM. Restore any copy you need first.")
        if not confirm("Release the file on this ticket?"):
            return
        result = ram("release", ticket)
        if result["status"] == "released":
            print(f"Every holder acknowledged release. Encrypted bytes wiped: {result['wiped_bytes']:,}.")
        else:
            confirmed = sum(part["wiped_bytes"] is not None for part in result["parts"])
            print(f"Release confirmed by {confirmed} of {len(result['parts'])} holders. "
                  "Keep the ticket to retry until the loan expires.")

    def manage(self):
        state = self.status()
        if not state:
            raise Problem("No contributor is running from this RamWeave folder. Choose 2 to start one.")
        print(f"Offer {state['status']}. Limit {readable_size(state['owner_limit_bytes'])}, "
              f"available {readable_size(state['available_bytes'])}, reserved {readable_size(state['reserved_bytes'])}.")
        print(f"{state['active_invites']} active invitation(s), {state['active_leases']} active loan(s), "
              f"{readable_size(state['allocated_ciphertext_bytes'])} of encrypted data held.")
        action = input("R revoke all invitations and data · S stop this offer · Return for main menu: ").strip().lower()
        if action in ("", "b"):
            return
        if action not in ("r", "s"):
            raise Problem("Choose R to revoke or S to stop.")
        print("Borrowers will lose any data held here. Other contributors may still hold a copy.")
        if not confirm("Revoke all invitations and stop lending from this offer?"):
            return
        operation = "withdraw" if action == "r" else "stop"
        result = self.control(operation)
        if action == "s":
            if self.process is not None:
                self.process.wait(timeout=10)
                self.close_my_process()
            print("The contributor stopped.")
        else:
            print("All invitations revoked. Choose S in option 8 to close the listener.")
        print(f"Encrypted bytes wiped in this operation: {result['wiped_bytes']:,}.")

    def run(self):
        print("RamWeave\nPark a file temporarily in RAM shared by people you choose.")
        print("New here? Option 1 works on this Mac with no accounts or invitations.")
        while True:
            print(MENU)
            choice = input("Choose an option: ").strip().lower()
            if choice in ("0", "q", "quit"):
                if self.process and self.process.poll() is None:
                    if not confirm("Quit and stop the offer running in this window?"):
                        continue
                return
            try:
                actions = {"2": self.offer, "3": self.invite, "4": self.join, "5": self.park,
                           "6": self.restore, "7": self.release, "8": self.manage}
                if choice == "1":
                    subprocess.run(ram_args("tour"), env=ram_env(), check=True)
                elif choice == "9":
                    reveal(self.private)
                elif choice in actions:
                    actions[choice]()
                else:
                    print("Choose one of the numbers above.")
            except Back:
                pass
            except (CommandError, Problem) as error:
                print(error)
            except (LoanError, OSError) as error:
                print(explanation(error.code if isinstance(error, LoanError) else type(error).__name__))
            except subprocess.SubprocessError:
                print("The local command did not finish successfully.")


def main():
    os.umask(0o077)
    menu = None

    def closed(*_):
        raise SystemExit

    try:
        signal.signal(signal.SIGHUP, closed)
        signal.signal(signal.SIGTERM, closed)
        menu = MeshMenu()
        menu.run()
    except (KeyboardInterrupt, EOFError):
        print()
    except (OSError, Problem) as error:
        print(f"RamWeave could not open its private folder. {error}", file=sys.stderr)
        return 1
    finally:
        if menu:
            try:
                if menu.process and menu.process.poll() is None:
                    print("Stopping the offer started in this window.", flush=True)
            finally:
                menu.close_my_process()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
