"""Bind only localhost or this machine's currently assigned Tailscale IPv4 address."""
import argparse
import ipaddress
import json
import platform
import shutil
import socket
import subprocess


class TransportUnavailable(RuntimeError):
    pass


def _command(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise TransportUnavailable("Local Tailscale command unavailable or timed out.") from None
    if result.returncode:
        raise TransportUnavailable("Cannot read local Tailscale status. No listener opened.")
    return result.stdout


def _local_status():
    cli = shutil.which("tailscale")
    if not cli:
        raise TransportUnavailable("The Tailscale CLI is unavailable on this machine.")
    try:
        state = json.loads(_command([cli, "status", "--json", "--peers=false"]))
        if state.get("BackendState") != "Running" or not state.get("Self", {}).get("Online"):
            raise TransportUnavailable("This computer is offline on Tailscale. No listener opened.")
        addresses = [ipaddress.ip_address(raw) for raw in state.get("TailscaleIPs", [])]
    except (ValueError, TypeError, AttributeError):
        raise TransportUnavailable("Cannot identify a usable local Tailscale address.") from None
    for address in addresses:
        if address.version == 4 and address in ipaddress.ip_network("100.64.0.0/10"):
            return str(address), cli
    raise TransportUnavailable("No local Tailscale IPv4 address in the supported range.")


def bind_address(mode):
    if mode == "loopback":
        return "127.0.0.1"
    if mode == "tailscale":
        return _local_status()[0]
    raise ValueError("Choose 'tailscale' or 'loopback'.")


def borrower_source(peer):
    """Keep non-loopback borrower traffic on this Mac's active private network."""
    address = ipaddress.ip_address(peer)
    if address.is_loopback:
        return None
    local, _ = _local_status()
    if str(address) == local:
        return local, 0
    # Current lenders issue IPv4 invitations only. Match the peer's route to the
    # interface that actually owns our Tailscale IPv4, including with other VPNs up.
    if address.version != 4 or platform.system() != "Darwin":
        raise TransportUnavailable("Private borrowing here requires a Tailscale IPv4 invite on macOS.")
    route = _command(["/sbin/route", "-n", "get", peer])
    interface = next((line.split(":", 1)[1].strip() for line in route.splitlines()
                      if line.strip().startswith("interface:")), "")
    if not interface or not interface.isalnum():
        raise TransportUnavailable("No private interface for this contributor.")
    details = _command(["/sbin/ifconfig", interface])
    if not any(line.split()[:2] == ["inet", local] for line in details.splitlines()):
        raise TransportUnavailable("This contributor is outside the current Tailscale route.")
    return local, 0


def public_preflight():
    """Report only local configuration and a bind check. Do not list or dial peers."""
    address, cli = _local_status()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((address, 0))
    except OSError:
        raise TransportUnavailable("The local system cannot bind the assigned Tailscale IPv4 address.") from None
    result = {"tailscale_version": _command([cli, "version"]).splitlines()[0],
              "backend": "Running", "self_online": True, "self_ipv4_bind": True,
              "scope": "this machine only", "remote_peer_contacted": False}
    if platform.system() == "Darwin":
        route = subprocess.run(["/sbin/route", "-n", "get", address], capture_output=True, text=True, timeout=5)
        interface = next((line.split(":", 1)[1].strip() for line in route.stdout.splitlines()
                          if line.strip().startswith("interface:")), "")
        result["self_route_interface_type"] = ("utun" if interface.startswith("utun") else
                                                "loopback" if interface.startswith("lo") else "other/unknown")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(public_preflight(), indent=2))
    except TransportUnavailable as exc:
        parser.exit(1, str(exc) + "\n")
