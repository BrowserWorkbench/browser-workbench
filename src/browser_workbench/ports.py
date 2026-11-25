"""Plan loopback TCP mappings from the selected Docker daemon's full inventory."""

import json
import re
import sys

from .config import WorkbenchError
from .executor import executor

FIRST_PORT = 32772
# Count existing names too, so the naming change does not reset port allocation.
NAME_PATTERN = re.compile(r"workbench_[0-9]{6}_[0-9]{4}_(?:vnc)?([0-9]{1,5})")
PROBE = """import errno,json,socket,sys
busy=[]
for port in json.loads(sys.argv[1]):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
        # Match Docker's listener semantics: released TIME_WAIT connections
        # are reusable, but a live listener still prevents binding.
        probe.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        try:
            probe.bind(('127.0.0.1',port))
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE,errno.EACCES):
                raise
            busy.append(port)
print(json.dumps(busy))
"""


def plan(containers, minimum=1, unavailable=()):
    named_ports = []
    reserved = set(unavailable)
    for container in containers:
        match = NAME_PATTERN.fullmatch(container["Name"].removeprefix("/"))
        if match and 1 <= int(match[1]) <= 65535:
            named_ports.append(int(match[1]))
        # HostConfig retains explicit mappings even when a container is stopped/created.
        # NetworkSettings also covers running legacy containers with dynamic mappings.
        for mappings in [
            container.get("HostConfig", {}).get("PortBindings"),
            container.get("NetworkSettings", {}).get("Ports"),
        ]:
            for key, bindings in (mappings or {}).items():
                if not key.endswith("/tcp"):
                    continue
                for binding in bindings or []:
                    value = binding.get("HostPort", "")
                    if value.isdecimal() and 1 <= int(value) <= 65535:
                        reserved.add(int(value))
    start = max(max(named_ports, default=FIRST_PORT - 1) + 1, minimum)
    for port in range(start, 65536):
        if port not in reserved:
            return {"gateway": port}
    raise WorkbenchError("no TCP port remains above the existing Workbench ports (maximum 65535)")


def allocate(ex, minimum=1):
    # Restart the inventory if containers disappear while another session cleans up.
    for attempt in range(3):
        ids = ex.docker("ps", "-a", "--no-trunc", "--format", "{{.ID}}").stdout.decode().split()
        containers = []
        try:
            for offset in range(0, len(ids), 64):
                containers.extend(
                    json.loads(ex.docker("inspect", *ids[offset : offset + 64]).stdout)
                )
        except WorkbenchError as exc:
            if attempt < 2 and re.search(r"no such (object|container):", str(exc), re.I):
                continue
            raise
        busy = set()
        for probe_attempt in range(64):
            ports = plan(containers, minimum, busy)
            blocked = unavailable_ports(ex, ports)
            if not blocked and ex.target["transport"] == "ssh":
                blocked = local_unavailable_ports(ports)
            if not blocked:
                return ports
            busy.update(blocked)
        raise WorkbenchError("candidate ports remained occupied after 64 probes")


def unavailable_ports(ex, ports):
    """Probe the physical runtime host; a VM's successful bind is insufficient."""
    python = sys.executable if ex.target["transport"] == "local" else "python3"
    result = ex.run([python, "-c", PROBE, json.dumps(list(ports.values()))])
    blocked = json.loads(result.stdout)
    if not isinstance(blocked, list) or any(
        type(p) is not int or p not in ports.values() for p in blocked
    ):
        raise WorkbenchError("target port probe returned invalid results")
    return blocked


def local_unavailable_ports(ports):
    """Probe the control machine where browserctl and the SSH client run."""
    return unavailable_ports(executor({"transport": "local"}), ports)
