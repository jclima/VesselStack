"""Read-only Linux TCP inventory. Never stop or adopt the current listener."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

# Exact names only. For example, a Grafana image renderer is not Grafana.
ALIASES = {
    "ais-catcher": {"ais-catcher", "aiscatcher"},
    "signalk": {"signalk", "signalk-server"},
    "homeassistant": {"homeassistant", "home-assistant", "hass"},
    "mosquitto": {"mosquitto", "eclipse-mosquitto"},
    "nodered": {"node-red", "nodered"},
    "grafana": {"grafana", "grafana-server", "grafana-oss"},
    "influxdb": {"influxdb", "influxd"},
    "homepage": {"homepage"},
    "prometheus": {"prometheus"},
    "uptime-kuma": {"uptime-kuma"},
}
UNITS = {"boat-chat": "chat", "control-panel": "control-panel", "agent-mcp": "agent-mcp",
         "gateway": "gateway", "signalk": "signalk"}


def _lines(command):
    if not shutil.which(command[0]):
        return []
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=8, check=True)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError("Could not check running services. Check Docker and try again.") from None
    return result.stdout.splitlines()


def _docker_list():
    # Select fields individually: full labels and command lines can contain secrets.
    fields = [".ID", ".Names", ".Image", ".Ports", ".State"]
    fields += ['(.Label "com.docker.compose.' + name + '")'
               for name in ("project", "service", "project.working_dir")]
    template = "[" + ",".join("{{json " + f + "}}" for f in fields) + "]"
    rows = []
    for line in _lines(["docker", "ps", "-a", "--no-trunc", "--format", template]):
        try:
            ident, name, image, ports, state, project, service, directory = json.loads(line)
        except ValueError:
            raise ValueError("Could not identify the installed containers. Check Docker and try again.") from None
        bindings = []
        if state == "running":
            for item in ports.split(", "):
                match = re.fullmatch(r"([0-9.]+):(\d+)(?:-(\d+))?->[^/]+/tcp", item)
                if match:
                    host, start, end = match.groups()
                    bindings.append((host, range(int(start), int(end or start) + 1)))
        rows.append(dict(id=ident, name=name, image=image.split("@")[0].split("/")[-1].split(":")[0], state=state,
                         project=project, service=service, directory=directory, bindings=bindings))
    return rows


def _listeners():
    listeners = []
    for line in _lines(["ss", "-H", "-ltnp"]):
        fields = line.split(maxsplit=5)
        if len(fields) < 4:
            continue
        host, _, port = fields[3].rpartition(":")
        if not port.isdigit():
            continue
        # Check wildcard IPv6 listeners against the IPv4 bind probe below.
        if ":" in host and host != "[::]":
            continue
        owners = re.findall(r'\("([^"]+)",pid=(\d+)', line)
        for name, pid in owners or [("", "")]:
            try:
                group = (Path("/proc") / pid / "cgroup").read_text() if pid else ""
            except OSError:
                group = ""
            cwd = ""
            if "/vesselstack-" in group:
                try:
                    cwd = os.readlink(f"/proc/{pid}/cwd")
                except OSError:
                    pass
            listeners.append((host, int(port), name.lower(), group.strip(), cwd))
    return listeners


def _available(host, port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            # Linux can reuse TIME_WAIT sockets without masking an active
            # listener. BSD also allows wildcard/specific overlap with reuse.
            if sys.platform.startswith("linux"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, port))
            return True
    except OSError:
        return False


def _our_socket(port):
    """systemd holds the connected-apps port for our own .socket unit: `ss` then names systemd, which is ours only
    while that unit is active and listens exactly there."""
    try:
        shown = _lines(["systemctl", "show", "vesselstack-agent-mcp.socket", "--property=ActiveState",
                        "--property=Listen"])
    except ValueError:
        return False
    return "ActiveState=active" in shown and f"Listen=127.0.0.1:{port} (Stream)" in shown


def _identity(row, service, root):
    # A name alone never exempts an installation from the duplicate check.
    if (row["project"] == "vesselstack" and row["service"] == service
            and row["directory"] == str(root)):
        return "own"
    if service == "uptime-kuma" and row["project"] == row["name"] == "vesselstack-addon-uptime-kuma":
        return "own"
    aliases = ALIASES.get(service, set())
    if (row["name"] == "vesselstack-" + service or
            aliases.intersection((row["service"], row["image"].lower(), row["name"].lower()))):
        return "duplicate"
    return "busy"


def _overlap(host, address):
    return host == "0.0.0.0" or address in (host, "0.0.0.0", "*", "[::]")


def _ours(row, root):
    return ((row["project"] == "vesselstack" and row["directory"] == str(root))
            or row["project"] == "vesselstack-addon-uptime-kuma")


def _owners(endpoint, root, containers, listeners):
    host, port, service = endpoint["host"], endpoint["port"], endpoint["service"]
    # A container Compose created but never started (left by an interrupted
    # recreate) is not a second copy when it belongs to this installation.
    rows = [row for row in containers if not (row["state"] == "created" and _ours(row, root))]
    # A stopped container of ours still shows that the service is installed.
    installed = any(_identity(row, service, root) == "own" for row in rows)
    containers = [row for row in rows if row["state"] not in ("exited", "dead")]
    identities = {row["id"]: _identity(row, service, root) for row in containers}
    # With our own container in place, another copy elsewhere is only worth a
    # warning. One that holds our port is still refused below.
    elsewhere = "copy" if installed else "duplicate"
    if list(identities.values()).count("own") > 1:
        yield "duplicate"
    if "duplicate" in identities.values():
        yield elsewhere
    published = set()
    for row in containers:
        for address, ports in row["bindings"]:
            if port in ports and _overlap(host, address):
                published.add(address)
                yield identities[row["id"]]
    held = service == "agent-mcp" and any(number == port for _, number, _, _, _ in listeners) and _our_socket(port)
    for address, number, name, group, cwd in listeners:
        if held and address == "127.0.0.1" and number == port:
            yield "own"
            continue
        owner = next((kind for cid, kind in identities.items() if cid in group), None)
        if service in UNITS and group.endswith(f"/vesselstack-{UNITS[service]}.service"):
            # The gateway is a system-wide singleton. The other units have
            # installation-specific working directories.
            expected = root / "signalk-server" if service == "signalk" else root
            owner = "own" if service == "gateway" or cwd == str(expected) else "duplicate"
        clash = number == port and _overlap(host, address)
        other = owner == "duplicate" or (not owner and name in ALIASES.get(service, set()))
        if other:
            # The port check below may skip this listener, so decide here.
            yield "duplicate" if clash and not (address in ("*", "[::]") and _available(host, port)) else elsewhere
        if not clash:
            continue
        if address in ("*", "[::]") and _available(host, port):
            continue
        if name == "docker-proxy" and (address in published or (address in ("*", "[::]") and published)):
            continue
        if owner:
            yield owner
        elif name in ("", "docker-proxy", "node", "java", "ruby") or name.startswith("python"):
            yield "unknown"
        else:
            yield "busy"


def inspect_ports(endpoints: list[dict], root: Path) -> list[dict]:
    containers, listeners = _docker_list(), _listeners()
    reserved = {item["port"] for item in endpoints}
    reserved.update(number for _, number, _, _, _ in listeners)
    reserved.update(port for row in containers for _, ports in row["bindings"] for port in ports)
    conflicts = []
    seen = set()
    for endpoint in endpoints:
        host, port = endpoint["host"], endpoint["port"]
        owners = set(_owners(endpoint, root, containers, listeners))
        if owners <= {"copy"} and not _available(host, port):
            owners.add("unknown")
        # The installer requires distinct port numbers even on different addresses.
        if port in seen:
            owners.add("configured")
        seen.add(port)
        kind = next((k for k in ("duplicate", "unknown", "configured", "busy", "copy") if k in owners), None)
        if not kind:
            continue
        suggested = None
        if endpoint["key"] and kind in ("busy", "configured"):
            start = max(1024, port + 1)
            for offset in range(100):
                candidate = 1024 + (start - 1024 + offset) % (65536 - 1024)
                if candidate not in reserved and _available(host, candidate):
                    suggested = candidate
                    reserved.add(candidate)
                    break
        conflicts.append(dict(endpoint, kind=kind, suggested=suggested))
    return conflicts
