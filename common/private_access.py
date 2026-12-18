"""Additive HTTPS access. Never change an existing listener to bootstrap a new one."""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import tempfile
import time

from . import config_registry, gateway

WINDOW = 15 * 60
UNITS = ["vesselstack-gateway.service", "vesselstack-gateway-renew.timer"]


def interface_addresses():
    """Linux panel sandbox excludes AF_NETLINK, so use read-only IPv4 ioctls."""
    links = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            for path in Path("/sys/class/net").iterdir():
                try:
                    name = struct.pack("256s", os.fsencode(path.name))
                    flags = fcntl.ioctl(sock, 0x8913, name)  # SIOCGIFFLAGS
                    if not struct.unpack_from("H", flags, 16)[0] & 1:
                        continue
                    result = fcntl.ioctl(sock, 0x8915, name)  # SIOCGIFADDR
                    address = socket.inet_ntoa(result[20:24])
                    links.append({"ifname": path.name, "addr_info": [{"local": address}]})
                except OSError:
                    continue
    except OSError:
        return []
    return links


def addresses(run, saved=None):
    saved = saved or {}
    blocked = (saved.get("VESSELSTACK_UNTRUSTED_INTERFACE") or "wlan0") if saved.get("VESSELSTACK_FIREWALL_ENABLE") == "true" else None
    code, output = run(["ip", "-j", "-4", "addr", "show", "up", "scope", "global"])
    try:
        links = interface_addresses() if code else json.loads(output)
        return sorted({str(ipaddress.IPv4Address(row["local"]))
                       for link in links
                       if link["ifname"] != blocked and not link["ifname"].startswith(("docker", "br-", "veth", "tailscale", "tun", "wg", "virbr"))
                       for row in link["addr_info"]
                       if any(ipaddress.IPv4Address(row["local"]) in net for net in config_registry.PRIVATE_LAN)})
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def marker(name):
    return gateway.DIRECTORY / ("private." + name)


def read(name):
    try:
        data = json.loads(marker(name).read_text())
        if isinstance(data, dict) and isinstance(data.get("generation"), str) and isinstance(data.get("expires_at"), int):
            return data
    except (OSError, ValueError):
        pass
    return {}


def write_pending(data):
    gateway.DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=gateway.DIRECTORY, delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, marker("pending"))


def state():
    if os.environ.get("SECURE_APP_ACCESS") == "true":
        return "full", {}
    if marker("enabled").exists():
        return "enabled", read("enabled")
    if marker("pending").exists():
        data = read("pending")
        return ("pending" if data.get("ready") else "preparing"), data
    return "off", {}


def expired(data):
    # A missing/malformed record or a clock jump must never extend access.
    remaining = data.get("expires_at", 0) - time.time()
    deadline = data.get("deadline")
    return (not isinstance(deadline, (float, int)) or not 0 < remaining <= WINDOW
            or not 0 < deadline - time.monotonic() <= WINDOW)


def describe(handler, run, passphrase_set, error, saved=None):
    mode, data = state()
    result = dict(state=mode, secure=False, passphrase_set=passphrase_set,
                  addresses=[], generation=data.get("generation", ""), expires_at=data.get("expires_at"))
    if mode == "off":
        result["addresses"] = addresses(run, saved)
        try:
            current = handler.connection.getsockname()[0]
            if current in result["addresses"]:
                result["addresses"].remove(current)
                result["addresses"].insert(0, current)
        except (AttributeError, OSError):
            pass
        if error:
            result.update(state="error", error=error)
    elif mode != "preparing":
        cfg = gateway.configuration()
        info = gateway.describe(cfg, gateway.trusted(cfg, handler), [])
        if cfg and not info.get("unavailable"):
            result.update(info)
        else:
            result["error"] = "Secure access needs attention. Keep using your original Control Panel."
    return result


def begin(bind, run, panel, saved):
    if state()[0] != "off" or saved.get("SECURE_APP_ACCESS") == "true":
        raise ValueError("Refresh Secure app access before trying again.")
    if (gateway.DIRECTORY / "config.json").exists():
        raise ValueError("A gateway already exists. Check the current setup before enabling access.")
    if bind not in addresses(run, saved):
        raise ValueError("Choose a current private boat network address.")
    if (panel.get("CONTROL_PANEL_HOST", "127.0.0.1") not in ("127.0.0.1", "0.0.0.0")
            or panel.get("CONTROL_PANEL_PORT", "8780") != saved.get("CONTROL_PANEL_PORT", "8780")
            or int(panel.get("CONTROL_PANEL_PORT", "8780")) in (9442, 9443, 3001, 5001)):
        raise ValueError("Check the Control Panel address and port in Settings before continuing.")
    if saved.get("VESSELSTACK_FIREWALL_ENABLE") == "true":
        allowed = set(saved.get("VESSELSTACK_FIREWALL_ALLOW_TCP", "").split(","))
        if allowed & {"9442", "9443"} or run(["systemctl", "is-active", "--quiet", "vesselstack-firewall.service"])[0]:
            raise ValueError("Check firewall protection for ports 9442 and 9443 before continuing.")
    for port in (9442, 9443):
        try:
            with socket.socket() as sock:
                sock.bind((bind, port))
        except OSError as exc:
            raise ValueError(f"Port {port} is unavailable on this address. Choose another boat network.") from exc
    data = dict(generation=secrets.token_hex(16), expires_at=int(time.time()) + WINDOW,
                deadline=time.monotonic() + WINDOW, ready=False, bind=bind)
    write_pending(data)
    return data


def provision(root: Path, action, run, bind=None):
    args = ["bash", str(root / "installer/scripts/private-app-access.sh"), str(root), action]
    if bind:
        args.append(bind)
    code, output = run(args, timeout=600 if action == "prepare" else 60)
    if code:
        # No raw system command output is returned to the browser.
        if action == "disable":
            raise ValueError("Could not close the gateway. Retry from the original Control Panel.")
        if "Docker Engine 28" in output:
            raise ValueError("Private apps need Docker Engine 28 or later.")
        raise ValueError("Setup failed. Check the boat network, internet connection and available disk space. Original access is unchanged.")


def prepare(root, data, run):
    provision(root, "prepare", run, data["bind"])
    cfg = gateway.configuration()
    if not cfg or not cfg.get("pending") or cfg["bind"] != data["bind"] or expired(data):
        raise ValueError("The secure connection could not be verified. Your original panel is unchanged.")
    write_pending(dict(data, ready=True, expires_at=int(time.time()) + WINDOW, deadline=time.monotonic() + WINDOW))


def confirm(generation, cfg, run):
    mode, data = state()
    if (mode != "pending" or not cfg or not cfg.get("pending") or not generation
            or generation != data.get("generation") or cfg != gateway.configuration()
            or expired(data) or cfg["bind"] != data["bind"]):
        raise ValueError("This setup expired or changed. Reopen Settings on the original panel.")
    code, _ = run(["systemctl", "enable", "--now", *UNITS], timeout=40)
    if code or expired(data):
        raise ValueError("Could not keep secure access enabled. Cancel setup from the original panel and try again.")
    marker("pending").replace(marker("enabled"))


def remove(root, run):
    mode, _ = state()
    if mode not in ("pending", "preparing", "enabled"):
        raise ValueError("Only private app access set up here can be removed.")
    provision(root, "disable", run)
    marker("pending").unlink(missing_ok=True)
    marker("enabled").unlink(missing_ok=True)
