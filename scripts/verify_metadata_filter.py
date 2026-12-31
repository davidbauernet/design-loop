"""Prove the systemd service filters traffic without contacting cloud metadata."""

import socket
import subprocess
import sys
from ipaddress import ip_network

CANARY = "127.0.0.2"
REQUIRED = {ip_network(host) for host in ("169.254.169.254", "fd00:ec2::254", CANARY)}


def reachable(address):
    # Bind before attempting the connection. A missing listener or an unrelated
    # socket error must never count as a blocked connection.
    with socket.create_server((address, 0)) as server, socket.socket() as client:
        client.settimeout(1)
        try:
            client.connect(server.getsockname())
        except (PermissionError, TimeoutError):
            return False
        return True


def read_policy(unit):
    output = subprocess.check_output(
        [
            "systemctl",
            "show",
            "--all",
            "--property=IPAddressDeny,IPAddressAllow,Slice",
            "--",  # The root slice is named -.slice.
            unit,
        ],
        text=True,
        timeout=5,
    )
    return dict(line.split("=", 1) for line in output.splitlines())


def verify(unit):
    policy = read_policy(unit)
    denied = {ip_network(item) for item in policy["IPAddressDeny"].split()}
    if not REQUIRED <= denied or policy["IPAddressAllow"].strip():
        raise RuntimeError("Unexpected service metadata policy")

    # systemd combines the service and ancestor lists. An allow at any level
    # takes priority over a deny, even if the loopback canary is still blocked.
    parent = policy["Slice"]
    seen = set()
    while True:
        if not parent.endswith(".slice") or parent in seen:
            raise RuntimeError("Incomplete systemd slice hierarchy")
        seen.add(parent)
        inherited = read_policy(parent)
        for item in inherited["IPAddressAllow"].split():
            network = ip_network(item)
            if any(network.overlaps(host) for host in REQUIRED):
                raise RuntimeError(f"{parent} allows protected traffic via {network}")
        if parent == "-.slice":
            break
        parent = inherited["Slice"]

    # systemd can accept IPAddressDeny without attaching an eBPF program.
    # Require a working control and denial of a live listener by the same rule.
    if not reachable("127.0.0.1") or reachable(CANARY):
        raise RuntimeError("Service IPAddressDeny enforcement was not demonstrated")
    print(
        f"Service IPAddressDeny verified: {policy['IPAddressDeny']} (loopback control passed)"
    )


if __name__ == "__main__":
    verify(sys.argv[1])
