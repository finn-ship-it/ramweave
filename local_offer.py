"""Temporary owner lifecycle for the local tour and native model experiments."""
from contextlib import contextmanager
import json
from pathlib import Path
import select
import subprocess
import sys

HERE = Path(__file__).resolve().parent
OWNER_MIB = 2

STATUS_FIELDS = (
    "status", "owner_limit_bytes", "offered_bytes", "available_bytes", "reserved_bytes",
    "allocated_ciphertext_bytes", "mapped_bytes", "resident_ciphertext_bytes",
    "active_leases", "active_invites", "process_rss_bytes", "wiped_ciphertext_bytes_total",
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def snapshot(status):
    return {key: status[key] for key in STATUS_FIELDS}


class Owner:
    def __init__(self, work, ordinal):
        self.state = work / f"owner-{ordinal}"
        self.invite = work / f"invitation-{ordinal}.json"
        self.process = None

    def command(self, operation, *args):
        return [sys.executable, "-B", str(HERE / "owner.py"), operation,
                "--state-dir", str(self.state), *args]

    def control(self, operation, *args):
        result = subprocess.run(self.command(operation, *args), capture_output=True, text=True,
                                timeout=20, check=True)
        return json.loads(result.stdout)

    def inspect(self):
        return snapshot(self.control("inspect"))

    @contextmanager
    def offering(self, bind, *, mib=OWNER_MIB):
        with subprocess.Popen(self.command("offer", "--bind", bind, "--port", "0",
                                           "--mib", str(mib)), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            self.process = process
            try:
                readable, _, _ = select.select([process.stdout], [], [], 30)
                if not readable:
                    raise RuntimeError("Lender timed out while opening its private listener.")
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError("Lender could not open its private listener. Run ram preflight.")
                ready = json.loads(line)
                require(ready["status"] == "ready" and ready["pid"] == process.pid
                        and ready["bind"] == bind, "Lender did not confirm its requested binding.")
                self.control("invite", "--output", str(self.invite), "--mib", str(mib),
                             "--ttl", "600")
                yield self
            finally:
                if process.poll() is None:
                    try:
                        self.control("stop")
                        process.wait(5)
                    except (subprocess.SubprocessError, OSError, ValueError):
                        process.terminate()
                        try:
                            process.wait(5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
