#!/usr/bin/env python3
"""NMEA 2000 delivery check: do the frames on the SocketCAN interface reach Signal K? (docs/REFERENCE.md "NMEA 2000 delivery check")

Signal K can keep answering its API while its CAN connection has gone silent: the web page is up, other sources
(a battery monitor, Home Assistant) keep writing, and no engine or tank value arrives. An HTTP health check cannot
see that. This check compares two things, for the owner's own vessel only:

  1. what the bus carries: a passive, receive-only CAN_RAW socket listens for a few seconds and notes the
     NMEA 2000 message type (PGN) and source address of each extended data frame;
  2. what Signal K did with it: vessels/self is read before and after that window, and each value that came
     through the Signal K connection for the interface (its source reference and PGN) is compared between the
     two reads.

Values that moved on mean delivery works. Frames from a source that Signal K has shown before, with none of its
values updated, mean it does not. A bus source Signal K has never shown is "not verified": no evidence either way.
Timestamps are only compared with each other, so a wrong system clock does not change the verdict. A quiet bus
(engines and instruments off), housekeeping traffic, another connection carrying the same devices, a stopped or
starting Signal K and a backup or restart in progress are each reported as what they are, never as a fault and
never as a pass.

Every mode is covered: Docker, native and an existing Signal K of the owner's (SIGNALK_MODE=existing). The Signal K
address must provably be this computer: localhost, a loopback address, or an address of one of its interfaces,
written as a literal IP. No host name is resolved, and the read token is sent to no other address. A Signal K on
another computer cannot be assumed to read this computer's CAN interface, so it is not judged.

This program only reads. It never transmits a CAN frame, never starts, stops or restarts anything and never
changes a setting. It reports message-type categories and counts: never source addresses, device names, the
vessel's identity or the Signal K token. It refuses to run as root; a raw CAN socket needs no privilege.

Usage (settings come from the environment):
  vesselstack-can-delivery.py check  [--json] [--window SECONDS] [--token-stdin]
  vesselstack-can-delivery.py verify [--json] [--window SECONDS] [--samples N] [--interval SECONDS] [--token-stdin]
verify is the bounded receipt for install and upgrade flows: PASS (exit 0), DEGRADED (4), NOT VERIFIED (3) or
NOT APPLICABLE (0). check exits 0 whatever it found. Both exit 2 for a usage error and 5 when run as root.
DEGRADED is not 1, which vesselstackctl uses for any failure (a pending restore, for one).
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Iterable, Mapping, NamedTuple

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_EFF_MASK = 0x1FFFFFFF
SOL_CAN_RAW = getattr(socket, "SOL_CAN_RAW", 101)
CAN_RAW_FILTER = getattr(socket, "CAN_RAW_FILTER", 1)
FRAME = struct.Struct("=IB3x8s")     # struct can_frame (classic CAN; NMEA 2000 never uses CAN FD)
IFF_UP = 0x1

DEFAULT_WINDOW_S = 2.5
MAX_WINDOW_S = 30.0
SETTLE_S = 0.5                       # lets Signal K finish the last frames of the window before the second read
MAX_FRAMES = 20000
MIN_FRAMES = 3                       # comparable frames needed before "not delivered" can be said
MIN_PARTIAL_FRAMES = 3               # a message type must be this frequent to count as "did not update"
STARTUP_GRACE_S = 120
CLOCK_SLACK_S = 60
MAX_TREE_BYTES = 8 << 20
MAX_SETTINGS_BYTES = 2 << 20
MAX_DEPTH = 24
MAX_NODES = 200_000
INTERFACE_RE = re.compile(r"v?can[0-9]{1,3}")   # the installer's SOCKETCAN_INTERFACE rule
RESUME_PENDING_FILE = "/var/lib/vesselstack/resume-pending"   # vesselstackctl writes it before it stops the stack
BACKUP_UNIT = "vesselstack-backup.service"
SIGNALK_UNIT = "vesselstack-signalk.service"
BACKUP_RUNNING_STATES = frozenset({"active", "activating", "deactivating", "reloading"})
DEFAULT_SIGNALK_URL = "http://127.0.0.1:3000"
LOCAL_ADDRESSES_ENV = "VESSELSTACK_LOCAL_ADDRESSES"   # vesselstackctl passes `ip -o addr` (as for ha-setup/hainflux.py)
MANAGED_MODES = ("docker", "native")
_NETLOC = re.compile(r"(?:\[(?P<v6>[^\[\]/]+)\]|(?P<plain>[^\[\]:/@]+))(?::(?P<port>[0-9]{1,5}))?")

# Message types that Signal K's NMEA 2000 conversion turns into values for the own vessel. Used only for
# message types Signal K has not shown yet (after a restart that never opened the CAN connection); for any
# other, Signal K's own tree says which message types it shows. Kept deliberately short.
KNOWN_SELF_PGNS = {
    127488: "engine", 127489: "engine",
    127505: "tank",
    127506: "electrical", 127508: "electrical",
    127245: "navigation", 127250: "navigation", 127251: "navigation", 127257: "navigation",
    128259: "navigation", 129025: "navigation", 129026: "navigation", 129029: "navigation",
    128267: "environment", 130306: "environment", 130310: "environment", 130311: "environment",
    130312: "environment", 130316: "environment",
}
# With source priorities set, Signal K drops updates from a lower-priority source: navigation and environment
# are where owners set them, so those are not used as fallback evidence then.
PRIORITY_PRONE = frozenset({"navigation", "environment"})
CATEGORY_ORDER = ("engine", "tank", "electrical", "navigation", "environment", "other")
# Network management, transport and other vessels (AIS): never values of the own vessel.
NOT_SELF_PGNS = frozenset({
    59392, 59904, 60160, 60416, 60928, 65240, 126208, 126464, 126993, 126996, 126998,
    129038, 129039, 129040, 129041, 129793, 129794, 129795, 129796, 129797, 129798, 129801, 129802,
    129803, 129804, 129805, 129806, 129807, 129809, 129810,
})

LEVEL = {
    "delivered": "ok", "partial": "ok",
    "not_delivered": "warn", "offline": "warn",
    "alternative": "info", "quiet": "info", "unknown": "info", "paused": "info", "stopped": "info",
    "starting": "info", "not_configured": "info", "not_applicable": "none",
}


class CaptureUnavailable(Exception):
    """The passive listener could not be opened (no AF_CAN, a sandbox, no such interface). Carries a class name only."""


class Leaf(NamedTuple):
    path: str
    label: str
    address: int | None
    pgn: int | None
    stamp: float


# ---------------------------------------------------------------- pure helpers

def decode(can_id: int) -> tuple[int, int] | None:
    """(PGN, source address) of an NMEA 2000 data frame; None for 11-bit, remote and error frames."""
    if not can_id & CAN_EFF_FLAG or can_id & (CAN_RTR_FLAG | CAN_ERR_FLAG):
        return None
    ident = can_id & CAN_EFF_MASK
    dp, pf, ps = (ident >> 24) & 1, (ident >> 16) & 0xFF, (ident >> 8) & 0xFF
    pgn = (dp << 16) | (pf << 8) | (ps if pf >= 240 else 0)   # PDU1: the low byte is a destination, not the PGN
    return pgn, ident & 0xFF


def split_source(ref: Any) -> tuple[str, int | None] | None:
    """A Signal K source reference "label.address" -> (label, address 0-253 or None); None when it is not one."""
    if not isinstance(ref, str) or not ref or ref.startswith("."):
        return None
    label, dot, suffix = ref.rpartition(".")
    if not dot:
        return ref, None
    if suffix.isdigit() and len(suffix) <= 3 and int(suffix) <= 253:
        return label, int(suffix)
    return label, None


_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})")


def parse_time(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    match = _TIME.fullmatch(value.strip())
    if not match:
        return None
    zone = "+00:00" if match[3] == "Z" else match[3]
    try:
        whole = dt.datetime.fromisoformat(match[1] + zone)
    except ValueError:
        return None
    return whole.timestamp() + (int(match[2][:6].ljust(6, "0")) / 1e6 if match[2] else 0.0)


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _pgn(value: Any) -> int | None:
    return value if type(value) is int and 0 < value < 1 << 18 else None


def leaves(tree: Any) -> list[Leaf]:
    """Every value of a vessels/self tree with a source reference and a readable timestamp, including each entry
    of a multi-source "values" map. Anything malformed, too deep or too large is skipped."""
    found: list[Leaf] = []
    if not isinstance(tree, dict):
        return found
    stack: list[tuple[str, dict, int]] = [("", tree, 0)]
    nodes = 0
    while stack:
        path, node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            break
        if "value" in node or "values" in node:
            source = split_source(node.get("$source"))
            when = parse_time(node.get("timestamp"))
            if source is not None and when is not None:
                found.append(Leaf(path, source[0], source[1], _pgn(node.get("pgn")), when))
            others = node.get("values")
            if isinstance(others, dict):
                for ref, entry in list(others.items())[:64]:
                    source = split_source(ref)
                    when = parse_time(entry.get("timestamp")) if isinstance(entry, dict) else None
                    if source is not None and when is not None:
                        found.append(Leaf(path, source[0], source[1], _pgn(entry.get("pgn")), when))
            continue
        if depth >= MAX_DEPTH:
            continue
        for key, child in node.items():
            if key == "meta" or not isinstance(child, dict) or not isinstance(key, str):
                continue
            stack.append((f"{path}.{key}" if path else key, child, depth + 1))
    return [item for item in found if len(item.path.split(".")) <= MAX_DEPTH]


def _reads_interface(provider: dict, interface: str) -> bool:
    """Like configure-signalk-datapath.py uses_interface(), except that an interface named in the connection's
    options wins over its id: a connection called vesselstack-n2k-can0 that was edited to read can1 reads can1."""
    named = set()
    elements = provider.get("pipeElements")
    for element in elements if isinstance(elements, list) else []:
        options = element.get("options") if isinstance(element, dict) else None
        if not isinstance(options, dict):
            continue
        sub = options.get("subOptions") if isinstance(options.get("subOptions"), dict) else {}
        named |= {value for value in (options.get("interface"), sub.get("interface")) if isinstance(value, str)}
    if named:
        return interface in named
    return provider.get("id") == f"vesselstack-n2k-{interface}"


def interface_labels(doc: Any, interface: str) -> set[str] | None:
    """Source labels of the enabled Signal K connections that read INTERFACE; None when settings.json is unusable."""
    if not isinstance(doc, dict):
        return None
    providers = doc.get("pipedProviders", [])
    if not isinstance(providers, list):
        return None
    labels = set()
    for provider in providers:
        if isinstance(provider, dict) and isinstance(provider.get("id"), str) and provider.get("enabled", True) is not False \
                and _reads_interface(provider, interface):
            labels.add(provider["id"])
    return labels


def inferred_labels(items: Iterable[Leaf], interface: str) -> set[str] | None:
    """The connection's labels as Signal K itself writes them: a connection named after the interface gives source
    references such as "can0.43" (any letter case), VesselStack's own gives "vesselstack-n2k-can0.43". None when
    no value carries either, so the caller falls back to matching PGN and source address only."""
    names = {interface.casefold(), f"vesselstack-n2k-{interface}".casefold()}
    found = {item.label for item in items if item.label.casefold() in names}
    return found or None


def _strict_ip(text: str) -> Any:
    """The address for exactly TEXT, or None: no zone, no prefix, no short or numeric IPv4 forms, no IPv4-mapped IPv6,
    so the address that was checked is the address that is connected to (ha-setup/hainflux.py uses the same rule)."""
    if "%" in text:     # a zone id names an interface, not an address of this computer
        return None
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if str(ip) != text or (ip.version == 6 and ip.ipv4_mapped is not None):
        return None
    return ip


def signalk_base(url: str, mode: str, local: set[Any] | Any) -> tuple[str | None, str]:
    """(base URL to read, "") when SIGNALK_URL is provably this computer; (None, reason) otherwise. LOCAL is this
    computer's interface addresses, or a callable that returns them (asked only for a non-loopback literal)."""
    if not url:
        if mode != "existing":
            url = DEFAULT_SIGNALK_URL
        else:
            return None, "endpoint_unverified"
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None, "endpoint_unverified"
    if parts.scheme not in ("http", "https") or parts.query or parts.fragment or "@" in parts.netloc:
        return None, "endpoint_unverified"
    match = _NETLOC.fullmatch(parts.netloc)
    if not match or (match["port"] and not 0 < int(match["port"]) < 65536):
        return None, "endpoint_unverified"
    host = match["v6"] or match["plain"]
    if host == "localhost":
        ip = ipaddress.ip_address("127.0.0.1")
    else:
        ip = _strict_ip(host)
        if ip is None or (match["plain"] and ip.version == 6) or (match["v6"] and ip.version == 4):
            return None, "endpoint_unverified"
    if not ip.is_loopback:
        if ip.is_unspecified or ip.is_multicast:
            return None, "endpoint_remote"
        addresses = local() if callable(local) else local
        if ip not in addresses:
            return None, "endpoint_remote"
    literal = f"[{ip}]" if ip.version == 6 else str(ip)
    port = f":{match['port']}" if match["port"] else ""
    return f"{parts.scheme}://{literal}{port}{parts.path.rstrip('/')}", ""


def priority_paths(doc: Any) -> set[str]:
    priorities = doc.get("sourcePriorities") if isinstance(doc, dict) else None
    return {key for key in priorities if isinstance(key, str)} if isinstance(priorities, dict) else set()


def human_age(seconds: float) -> str:
    seconds = int(seconds)
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= 2 * size:
            return f"{seconds // size} {unit}s"
    return f"{seconds} second" + ("" if seconds == 1 else "s")


def category_text(categories: Iterable[str]) -> str:
    names = [name for name in CATEGORY_ORDER if name in set(categories)]
    if len(names) <= 1:
        return "".join(names) or "data"
    return ", ".join(names[:-1]) + " and " + names[-1]


# ---------------------------------------------------------------- I/O boundary (faked in tests)

def _can_socket() -> socket.socket:
    if not hasattr(socket, "AF_CAN"):
        raise CaptureUnavailable("NoAfCan")
    return socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):   # the read token must not follow a redirect
        return None


class Io:
    def __init__(self, socket_factory=_can_socket, system_root: str = ""):
        self.socket_factory, self.system_root = socket_factory, system_root

    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def euid(self) -> int:
        return os.geteuid()

    def read_sysfs(self, interface: str, name: str) -> str | None:
        try:
            with open(f"{self.system_root}/sys/class/net/{interface}/{name}", encoding="ascii", errors="replace") as handle:
                return handle.read(64).strip()
        except OSError:
            return None

    def http_get(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        """(status, body). Connection problems raise OSError carrying a class name only, never the URL."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        try:
            with opener.open(urllib.request.Request(url, headers=dict(headers)), timeout=timeout) as answer:
                return answer.status, answer.read(MAX_TREE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, b""
        except urllib.error.URLError as exc:
            raise OSError(type(exc.reason).__name__) from None
        except (ValueError, OSError) as exc:
            raise OSError(type(exc).__name__) from None

    def capture(self, interface: str, seconds: float, limit: int) -> list[int]:
        """CAN identifiers of the extended data frames received during SECONDS. Receive-only: nothing is ever written."""
        try:
            sock = self.socket_factory()
        except CaptureUnavailable:
            raise
        except OSError as exc:
            raise CaptureUnavailable(type(exc).__name__) from None
        ids: list[int] = []
        try:
            # Only extended data frames (no remote or error frames) are queued for this socket at all.
            sock.setsockopt(SOL_CAN_RAW, CAN_RAW_FILTER, struct.pack("=II", CAN_EFF_FLAG, CAN_EFF_FLAG | CAN_RTR_FLAG))
            sock.bind((interface,))
            deadline = self.monotonic() + seconds
            while len(ids) < limit:
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                try:
                    data = sock.recv(FRAME.size)
                except (TimeoutError, socket.timeout):
                    break
                if len(data) >= FRAME.size:
                    ids.append(FRAME.unpack_from(data)[0])
        except OSError as exc:
            raise CaptureUnavailable(type(exc).__name__) from None
        finally:
            sock.close()
        return ids

    def signalk_settings(self, data_dir: str) -> Any:
        if not data_dir:
            return None
        try:
            fd = os.open(os.path.join(data_dir, "signalk", "settings.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(MAX_SETTINGS_BYTES + 1)
        except OSError:
            return None
        if len(raw) > MAX_SETTINGS_BYTES:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return None

    def _systemctl_show(self, unit: str, properties: Iterable[str]) -> dict[str, str] | None:
        try:   # read-only: "show" is the only systemctl verb this program uses
            done = subprocess.run(["systemctl", "show", unit, *(f"--property={name}" for name in properties)],
                                  capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0:
            return None
        return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)

    def unit_show(self, unit: str) -> tuple[str, int] | None:
        """(ActiveState, ActiveEnterTimestampMonotonic in microseconds); None when systemd gives no answer."""
        shown = self._systemctl_show(unit, ("ActiveState", "ActiveEnterTimestampMonotonic", "LoadState"))
        if not shown or shown.get("LoadState") in (None, "not-found"):
            return None
        try:
            entered = int(shown.get("ActiveEnterTimestampMonotonic") or 0)
        except ValueError:
            entered = 0
        return shown.get("ActiveState", ""), entered

    def backup_running(self) -> bool:
        shown = self._systemctl_show(BACKUP_UNIT, ("ActiveState",))
        return bool(shown) and shown.get("ActiveState", "").strip().lower() in BACKUP_RUNNING_STATES

    def resume_pending(self) -> bool:
        return os.path.lexists(self.system_root + RESUME_PENDING_FILE)

    def local_addresses(self, environ: Mapping[str, str]) -> set[Any]:
        """This computer's interface addresses. VESSELSTACK_LOCAL_ADDRESSES (from vesselstackctl) wins; otherwise
        /proc/net/fib_trie (IPv4 "host LOCAL" entries) and /proc/net/if_inet6. A bind test is not used: with
        net.ipv4.ip_nonlocal_bind=1 any address binds. Fails closed: anything unreadable or unparsable gives an
        empty set, and then only loopback counts as this computer."""
        if LOCAL_ADDRESSES_ENV in environ:
            found = set()
            for word in environ[LOCAL_ADDRESSES_ENV].replace(",", " ").split():
                ip = _strict_ip(word.split("/", 1)[0])
                if ip is None:
                    return set()
                found.add(ip)
            return found
        found = set()
        try:
            with open(f"{self.system_root}/proc/net/fib_trie", encoding="ascii", errors="replace") as handle:
                lines = handle.read(1 << 20).splitlines()
        except OSError:
            lines = []
        previous = ""
        for line in lines:
            text = line.strip()
            if text.startswith("/32 host LOCAL") and previous.startswith("|-- "):
                ip = _strict_ip(previous[4:].strip())
                if ip is None:
                    return set()
                found.add(ip)
            previous = text
        try:
            with open(f"{self.system_root}/proc/net/if_inet6", encoding="ascii", errors="replace") as handle:
                rows = handle.read(1 << 20).splitlines()
        except OSError:
            rows = []
        for row in rows:
            word = row.split()[0] if row.split() else ""
            if not re.fullmatch(r"[0-9a-fA-F]{32}", word):
                return set()
            found.add(ipaddress.ip_address(bytes.fromhex(word)))
        return found

    def install_pending(self, root: str) -> bool:
        """install.sh's unfinished-installation marker (an install or update is running, or stopped half way)."""
        return bool(root) and os.path.lexists(os.path.join(root, "config", "install-in-progress"))


# ---------------------------------------------------------------- the check

def _result(verdict: str, interface: str, window: float, reason: str = "", **facts: Any) -> dict[str, Any]:
    answer = {"verdict": verdict, "level": LEVEL[verdict], "reason": reason, "interface": interface, "window_s": window,
              "mode": facts.pop("mode", "managed"), "listener": facts.pop("listener", "not used"), "frames": 0,
              "message_types": 0, "comparable": 0, "updated": 0, "not_updated": 0, "categories": [],
              "newest_age_s": None, "clock_ahead": False}
    answer.update(facts)
    answer["summary"] = summary(answer)
    return answer


def _read_tree(io: Io, base: str, token: str) -> tuple[list[Leaf] | None, str]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        status, body = io.http_get(base + "/signalk/v1/api/vessels/self", headers, 8)
    except OSError:
        return None, "signalk_unreachable"
    if status in (401, 403):
        return None, "signalk_unauthorized"
    if status != 200:
        return None, "signalk_unreachable"
    if len(body) > MAX_TREE_BYTES:
        return None, "signalk_malformed"
    try:
        doc = json.loads(body.decode("utf-8"))
    except ValueError:
        return None, "signalk_malformed"
    if not isinstance(doc, dict):
        return None, "signalk_malformed"
    return leaves(doc), ""


def _counter(io: Io, interface: str) -> int | None:
    text = io.read_sysfs(interface, "statistics/rx_packets")
    return int(text) if text is not None and text.isdigit() else None


def check(settings: Mapping[str, str], io: Io | None = None, window: float = DEFAULT_WINDOW_S) -> dict[str, Any]:
    """One passive comparison. Never raises for anything the boat, the bus or Signal K can do."""
    io = io or Io()
    mode = settings.get("SIGNALK_MODE", "existing") or "existing"
    interface = (settings.get("SOCKETCAN_INTERFACE") or "can0").strip()
    off = {item.strip() for item in (settings.get("VESSELSTACK_DISABLED_COMPONENTS") or "").split(",")}
    if settings.get("SOCKETCAN_ENABLE") != "true" or mode not in (*MANAGED_MODES, "existing") or "signalk" in off:
        return _result("not_applicable", interface, window)
    kind = "existing" if mode == "existing" else "managed"

    def result(verdict: str, reason: str = "", **facts: Any) -> dict[str, Any]:
        return _result(verdict, interface, window, reason, mode=kind, **facts)

    if not INTERFACE_RE.fullmatch(interface):
        return _result("unknown", "the configured interface", window, "interface_invalid", mode=kind)
    # The read token goes only to this computer, and only a Signal K on this computer can be reading its CAN interface.
    base, problem = signalk_base(settings.get("SIGNALK_URL") or "", mode, lambda: io.local_addresses(settings))
    if base is None:
        return result("unknown", problem)

    # Planned stops first: nothing is read while the stack is down on purpose.
    if io.resume_pending() or io.backup_running():
        return result("paused", "maintenance")
    if io.install_pending(settings.get("VESSELSTACK_ROOT", "")):
        return result("paused", "install")
    started = parse_time(settings.get("VESSELSTACK_SIGNALK_STARTED_AT"))   # Docker: passed by vesselstackctl doctor
    if started is not None and 0 <= io.now() - started < STARTUP_GRACE_S:
        return result("starting", "signalk_starting")
    if mode == "native":
        unit = io.unit_show(SIGNALK_UNIT)
        if unit is not None:
            state, entered_us = unit
            if state == "activating" or state == "reloading":
                return result("starting", "signalk_starting")
            if state != "active":
                return result("stopped", "signalk_stopped")
            if entered_us > 0 and io.monotonic() - entered_us / 1e6 < STARTUP_GRACE_S:
                return result("starting", "signalk_starting")

    flags = io.read_sysfs(interface, "flags")
    if flags is None:
        return result("offline", "interface_missing")
    try:
        up = int(flags, 16) & IFF_UP
    except ValueError:
        up = 0
    if not up:
        return result("offline", "interface_down")

    labels: set[str] | None = None
    priorities: set[str] = set()
    if kind == "managed":
        # VesselStack wrote this settings.json. The owner's own server keeps its settings in a place VesselStack
        # neither knows nor reads, so in existing mode the connection is recognised from the values alone.
        doc = io.signalk_settings(settings.get("VESSELSTACK_DATA", ""))
        labels = interface_labels(doc, interface)
        if labels is not None and not labels:
            return result("not_configured", "no_connection")
        priorities = priority_paths(doc)

    token = (settings.get("SIGNALK_READ_TOKEN") or "").strip()
    before, problem = _read_tree(io, base, token)
    if before is None:
        return result("unknown", problem)
    rx_before = _counter(io, interface)
    listener = "passive"
    try:
        ids: list[int] | None = io.capture(interface, window, MAX_FRAMES)
    except CaptureUnavailable:
        ids, listener = None, "unavailable"
    io.sleep(SETTLE_S)
    after, problem = _read_tree(io, base, token)
    rx_after = _counter(io, interface)
    if after is None:
        return result("unknown", problem, listener=listener)
    now = io.now()
    return judge(interface, window, listener, ids, rx_before, rx_after, before, after, labels, priorities, now, kind)


def judge(interface: str, window: float, listener: str, ids: list[int] | None, rx_before: int | None, rx_after: int | None,
          before: list[Leaf], after: list[Leaf], labels: set[str] | None, priorities: set[str], now: float,
          mode: str = "managed") -> dict[str, Any]:
    seen = before + after
    if labels is None:
        labels = inferred_labels(seen, interface)

    def result(verdict: str, reason: str = "", **more: Any) -> dict[str, Any]:
        return _result(verdict, interface, window, reason, mode=mode, **more)

    def newest(items: Iterable[Leaf]) -> dict[Any, float]:
        best: dict[Any, float] = {}
        for item in items:
            key = (item.path, item.label, item.address, item.pgn)
            best[key] = max(best.get(key, float("-inf")), item.stamp)
        return best

    def freshness(items: list[Leaf]) -> dict[str, Any]:
        """Age of the newest of ITEMS; a stamp well ahead of the clock is reported as that, not as an age."""
        if not items:
            return {"newest_age_s": None, "clock_ahead": False}
        newest_stamp = max(item.stamp for item in items)
        if newest_stamp - now > CLOCK_SLACK_S:
            return {"newest_age_s": None, "clock_ahead": True}
        return {"newest_age_s": max(0, int(round(now - newest_stamp))), "clock_ahead": False}

    old, new = newest(before), newest(after)
    moved = [key for key, stamp in new.items() if stamp > old.get(key, float("-inf"))]   # (path, label, address, pgn)
    facts: dict[str, Any] = {"listener": listener,
                             **freshness([item for item in after if labels is not None and item.label in labels])}
    own_moved = [key for key in moved if labels is not None and key[1] in labels]

    if ids is None:   # no passive listener: only the kernel's receive counter says whether the bus is busy
        counted = rx_after - rx_before if rx_before is not None and rx_after is not None and rx_after >= rx_before else None
        facts["frames"] = counted or 0
        if own_moved:
            return result("delivered", "label_progress", **facts)
        if counted == 0:
            return result("quiet", "no_frames", **facts)
        return result("unknown", "listener_unavailable", **facts)

    frames = Counter(pair for pair in map(decode, ids) if pair is not None)
    facts.update(frames=sum(frames.values()), message_types=len(frames))
    if not frames:
        return result("quiet", "no_frames", **facts)

    # Without a connection label every value is a candidate, and only its PGN and source address together tie it to
    # a frame on the bus.
    own = (lambda label: label in labels) if labels is not None else (lambda label: True)
    has_pgn = any(item.pgn is not None for item in seen)
    learned: dict[tuple[int, int], set[str]] = {}    # bus key -> the paths Signal K shows it under
    for item in seen:
        if item.pgn is not None and own(item.label):
            for key in frames:
                if key[0] == item.pgn and item.address in (key[1], None):
                    learned.setdefault(key, set()).add(item.path)
    # Source addresses Signal K has shown through the connection: devices known to report through it.
    if labels is not None:
        own_addresses = {item.address for item in seen if item.label in labels and item.address is not None}
    else:
        own_addresses = {key[1] for key in learned}
        # No connection label: the values tied to the bus by PGN and source address are the connection's values.
        facts.update(freshness([item for item in after if item.pgn is not None and any(
            key[0] == item.pgn and item.address in (key[1], None) for key in learned)]))
    comparable: dict[tuple[int, int], str] = {}      # frames from a source that reported through the connection before
    unseen: dict[tuple[int, int], str] = {}          # frames of a vessel data type from a source it has never shown
    for key in frames:
        pgn = key[0]
        if pgn in NOT_SELF_PGNS:
            continue
        category = KNOWN_SELF_PGNS.get(pgn, "other")
        if key in learned:
            if learned[key] - priorities:
                comparable[key] = category
        elif category != "other" and not (priorities and category in PRIORITY_PRONE):
            (comparable if key[1] in own_addresses else unseen)[key] = category

    def matched(key: tuple[int, int], accept) -> bool:
        return any(m[3] == key[0] and m[2] in (key[1], None) and accept(m[1]) for m in moved)

    def categories(keys: Mapping[tuple[int, int], str]) -> list[str]:
        return sorted(set(keys.values()), key=CATEGORY_ORDER.index)

    updated = [key for key in comparable if matched(key, own)]
    facts.update(comparable=len(comparable), updated=len(updated), categories=categories(comparable or unseen))
    if updated or own_moved:
        stuck = [key for key in comparable if key in learned and key not in updated and frames[key] >= MIN_PARTIAL_FRAMES]
        facts["not_updated"] = len(stuck)
        return result("partial" if stuck else "delivered", "", **facts)
    if labels is None and not has_pgn:
        return result("unknown", "source_unknown", **facts)
    if labels is not None:
        # Another Signal K connection updated the same message types from the same devices. Only when the tree has
        # no PGNs at all is a matching source address enough (a plugin's "name.35" is not a bus address otherwise).
        wanted = {**unseen, **comparable}
        addresses = {key[1] for key in wanted}
        elsewhere = [m for m in moved if m[1] not in labels and (
            any(m[3] == key[0] and m[2] in (key[1], None) for key in wanted) if has_pgn else m[2] in addresses)]
        if elsewhere:
            return result("alternative", "other_connection", **facts)
    if not comparable:
        # Engine, tank ... frames from devices Signal K has never shown through the connection: a fresh start that
        # never opened it, or a connection this check cannot recognise. No evidence either way: not verified.
        if sum(frames[key] for key in unseen) >= MIN_FRAMES:
            return result("unknown", "no_source_evidence", **facts)
        return result("unknown", "no_comparable", **facts)
    if sum(frames[key] for key in comparable) < MIN_FRAMES:
        return result("unknown", "too_few_frames", **facts)
    facts["not_updated"] = len(comparable)
    return result("not_delivered", "", **facts)


# ---------------------------------------------------------------- wording

UNKNOWN_TEXT = {
    "signalk_unreachable": "Signal K did not answer. Check: vesselstackctl status",
    "signalk_unauthorized": "Signal K refused the data read. Run: sudo vesselstackctl signalk-token request",
    "signalk_malformed": "Signal K's answer could not be read",
    "interface_invalid": "SOCKETCAN_INTERFACE is not a CAN interface name such as can0",
    "no_comparable": "the frames seen carry no message type that Signal K shows for this boat",
    "too_few_frames": "too few data frames arrived during the check. Run doctor again",
    "source_unknown": "Signal K's settings could not be read, so it is not known which of its connections reads the interface",
    "endpoint_remote": ("SIGNALK_URL is not on this computer, and a Signal K on another computer is not reading this "
                        "computer's CAN interface"),
    "endpoint_unverified": ("SIGNALK_URL does not prove that Signal K runs on this computer. Set it to localhost, a "
                            "loopback address or an IP address of this computer, such as http://127.0.0.1:3000"),
}
EXISTING_TEXT = {   # SIGNALK_MODE=existing: the owner's own Signal K, which vesselstackctl does not run
    "signalk_unreachable": ("your Signal K at SIGNALK_URL did not answer. Check that it is running; VesselStack does "
                            "not start or stop it"),
    "source_unknown": ("no Signal K value carries a message type (PGN) or comes from a connection named after the "
                       "interface, so it is not known which of your Signal K's connections reads it"),
}


def summary(r: dict[str, Any]) -> str:
    verdict, reason, iface, window = r["verdict"], r["reason"], r["interface"], f"{r['window_s']:g}"
    existing = r.get("mode") == "existing"
    if verdict == "not_applicable":
        return ""
    if reason == "no_source_evidence":
        return (f"NMEA 2000 delivery on {iface} not verified: {r['frames']} frames in {window} s, including "
                f"{category_text(r['categories'])} messages, but Signal K shows no value that came from these devices "
                f"through its {iface} connection, so there is nothing to compare. Check Signal K > Data Browser for "
                f"values from {iface}")
    if verdict == "delivered":
        if r["comparable"]:
            return (f"NMEA 2000 data on {iface} reaches Signal K: {r['updated']} of {r['comparable']} message types "
                    f"were updated during a {window}-second check")
        return f"NMEA 2000 data on {iface} reaches Signal K: its values were updated during a {window}-second check"
    if verdict == "partial":
        return (f"NMEA 2000 data on {iface} reaches Signal K ({r['updated']} of {r['comparable']} message types updated); "
                f"{r['not_updated']} frequent message types did not update during the {window}-second check")
    if verdict == "not_delivered":
        text = (f"NMEA 2000 data on {iface} is not reaching Signal K: {r['frames']} frames in {window} s, including "
                f"{category_text(r['categories'])} messages, and Signal K updated none of them")
        if r["clock_ahead"]:
            return text + f"; its newest value from {iface} is stamped in the future (check the system clock)"
        if r["newest_age_s"] is not None:
            return text + f"; its newest value from {iface} is {human_age(r['newest_age_s'])} old"
        return text + f"; Signal K shows no value from {iface} at all"
    if verdict == "alternative":
        return (f"NMEA 2000 data on {iface} is not updating Signal K's {iface} connection, but the same devices reach "
                f"Signal K through another connection")
    if verdict == "quiet":
        return (f"no NMEA 2000 frames on {iface} during a {window}-second check: normal when engines and instruments are "
                f"off; otherwise check the backbone power, termination and the adapter")
    if verdict == "offline":
        state = "missing" if reason == "interface_missing" else "down"
        return f"SocketCAN interface {iface} is {state}, so no NMEA 2000 data can reach Signal K. Check the adapter and: vesselstackctl status"
    if verdict == "not_configured":
        return f"no enabled Signal K data connection reads {iface}, so NMEA 2000 delivery was not checked"
    if verdict == "paused" and reason == "install":
        return "NMEA 2000 delivery not checked: an installation or update has not finished (see the install line above)"
    if verdict == "paused":
        return "NMEA 2000 delivery not checked: VesselStack is stopped for a backup or restart"
    if verdict == "stopped":
        return "NMEA 2000 delivery not checked: Signal K is not running"
    if verdict == "starting":
        return f"NMEA 2000 delivery not checked: Signal K started less than {STARTUP_GRACE_S // 60} minutes ago"
    if reason == "listener_unavailable":
        return (f"NMEA 2000 delivery on {iface} could not be compared: the passive listener could not open the interface "
                f"({r['frames']} frames counted by the kernel, no Signal K value from {iface} updated)")
    text = (EXISTING_TEXT.get(reason) if existing else None) or UNKNOWN_TEXT.get(reason, "no usable answer")
    return f"NMEA 2000 delivery on {iface} could not be checked: {text}"


ADVICE = ("     Nothing was restarted. Check Signal K > Server > Data Connections and the Signal K log. When a short pause "
          "of Signal K data is safe (chartplotter apps and engine data stop for about a minute), run: sudo vesselstackctl restart")
EXISTING_ADVICE = ("     Nothing was restarted. This Signal K is your own (SIGNALK_MODE=existing), not managed by VesselStack: "
                   "restarting VesselStack does not restart it or its CAN connection. Check its Server > Data Connections "
                   "page and its log. Restart that Signal K yourself only when the boat is docked and a pause of its "
                   "data is safe, then run the check again.")


def advice(r: Mapping[str, Any]) -> str:
    return EXISTING_ADVICE if r.get("mode") == "existing" else ADVICE


def doctor_lines(r: dict[str, Any]) -> list[str]:
    level = r["level"]
    if level == "none":
        return []
    prefix = {"ok": "OK   ", "info": "INFO ", "warn": "WARN "}[level]
    lines = [prefix + r["summary"]]
    if r["verdict"] == "partial":
        lines.append("INFO some NMEA 2000 message types did not update in Signal K during the check; this is normal "
                     "for a device that sends \"not available\" values")
    if r["verdict"] == "not_delivered":
        lines.append(advice(r))
    return lines


# ---------------------------------------------------------------- install and upgrade receipt

RECEIPT_EXIT = {"pass": 0, "degraded": 4, "not_verified": 3, "not_applicable": 0}
RECEIPT_TITLE = {"pass": "PASS", "degraded": "DEGRADED", "not_verified": "NOT VERIFIED", "not_applicable": "NOT APPLICABLE"}
DEFAULT_SAMPLES = 3
MAX_SAMPLES = 5
DEFAULT_INTERVAL_S = 10.0
MAX_INTERVAL_S = 60.0
SETTLED = frozenset({"paused", "not_configured", "not_applicable", "offline"})   # another sample cannot change these
SETTLED_REASONS = frozenset({"endpoint_remote", "endpoint_unverified", "signalk_unauthorized", "interface_invalid"})


def verify(settings: Mapping[str, str], io: Io | None = None, samples: int = DEFAULT_SAMPLES,
           interval: float = DEFAULT_INTERVAL_S, window: float = DEFAULT_WINDOW_S) -> dict[str, Any]:
    """A bounded run of passive checks for install and upgrade flows, with a receipt that never passes on no data.

    pass:           at least one check saw Signal K update values from the interface (delivered or partial).
    degraded:       at least two checks found frames from known devices and no update, and none passed.
    not_verified:   anything else: a quiet bus, no source evidence, an unreachable or unauthorised Signal K, a
                    backup in progress ... The install or upgrade did not prove delivery.
    not_applicable: SocketCAN is off or Signal K is not used.
    At most SAMPLES checks of WINDOW seconds, INTERVAL seconds apart. Nothing is restarted, whatever the receipt."""
    io = io or Io()
    results: list[dict[str, Any]] = []
    for number in range(samples):
        if number:
            io.sleep(interval)
        answer = check(settings, io, window)
        results.append(answer)
        if answer["verdict"] in ("delivered", "partial") or answer["verdict"] in SETTLED or answer["reason"] in SETTLED_REASONS:
            break
    verdicts = [answer["verdict"] for answer in results]
    if any(verdict in ("delivered", "partial") for verdict in verdicts):
        receipt = "pass"
        chosen = next(answer for answer in results if answer["verdict"] in ("delivered", "partial"))
    elif verdicts[0] == "not_applicable":
        receipt, chosen = "not_applicable", results[0]
    elif verdicts.count("not_delivered") >= 2:
        receipt = "degraded"
        chosen = next(answer for answer in reversed(results) if answer["verdict"] == "not_delivered")
    else:
        receipt, chosen = "not_verified", results[-1]
    return {"receipt": receipt, "interface": chosen.get("interface", ""), "mode": chosen.get("mode", "managed"),
            "samples": len(results), "counts": dict(Counter(verdicts)), "verdict": chosen["verdict"],
            "reason": chosen.get("reason", ""), "summary": chosen.get("summary", "")}


def receipt_lines(receipt: Mapping[str, Any]) -> list[str]:
    kind = receipt["receipt"]
    if kind == "not_applicable":
        return [f"NMEA 2000 delivery receipt: {RECEIPT_TITLE[kind]} (SocketCAN is off or Signal K is not used)"]
    checks = f"{receipt['samples']} passive check" + ("s" if receipt["samples"] != 1 else "")
    lines = [f"NMEA 2000 delivery receipt: {RECEIPT_TITLE[kind]} ({checks})"]
    if receipt["summary"]:
        lines.append("     " + receipt["summary"])
    if kind == "degraded":
        lines.append(advice(receipt))
    elif kind == "not_verified":
        lines.append("     This is not proof that NMEA 2000 data reaches Signal K, and not proof of a fault. With engines "
                     "or instruments on, run again: sudo vesselstackctl nmea2000 verify")
    return lines


# ---------------------------------------------------------------- command line

def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None, io: Io | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vesselstack-can-delivery.py", description="Passive NMEA 2000 delivery check.")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("check", help="listen passively and compare with Signal K once")
    receipt = sub.add_parser("verify", help="a bounded run of checks with a PASS, DEGRADED or NOT VERIFIED receipt")
    for command in (run, receipt):
        command.add_argument("--json", action="store_true", help="print the result as JSON")
        command.add_argument("--window", default=str(DEFAULT_WINDOW_S), help="seconds to listen (0 < SECONDS <= 30)")
        command.add_argument("--token-stdin", action="store_true",
                             help="read the Signal K read token from standard input instead of SIGNALK_READ_TOKEN")
    receipt.add_argument("--samples", default=str(DEFAULT_SAMPLES), help=f"checks at most (1 to {MAX_SAMPLES})")
    receipt.add_argument("--interval", default=f"{DEFAULT_INTERVAL_S:g}",
                         help=f"seconds between checks (0 to {MAX_INTERVAL_S:g})")
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.command not in ("check", "verify"):
        parser.print_usage(sys.stderr)
        return 2
    try:
        window = float(args.window)
    except ValueError:
        window = -1.0
    if not 0 < window <= MAX_WINDOW_S:
        print(f"--window must be more than 0 and at most {MAX_WINDOW_S:g} seconds", file=sys.stderr)
        return 2
    samples, interval = DEFAULT_SAMPLES, DEFAULT_INTERVAL_S
    if args.command == "verify":
        samples = int(args.samples) if args.samples.isdigit() else 0
        try:
            interval = float(args.interval)
        except ValueError:
            interval = -1.0
        if not 1 <= samples <= MAX_SAMPLES or not 0 <= interval <= MAX_INTERVAL_S:
            print(f"--samples must be 1 to {MAX_SAMPLES} and --interval 0 to {MAX_INTERVAL_S:g} seconds", file=sys.stderr)
            return 2
    environ = dict(os.environ if environ is None else environ)
    if args.token_stdin:
        # vesselstackctl doctor hands the token over this way, so it is never in a process's arguments.
        token = sys.stdin.read(4097).strip()
        if len(token) > 4096 or not re.fullmatch(r"[A-Za-z0-9._~+/=-]*", token):
            print("--token-stdin: standard input does not hold one token", file=sys.stderr)
            return 2
        environ["SIGNALK_READ_TOKEN"] = token
    io = io or Io(system_root=environ.get("VESSELSTACK_SYSTEM_ROOT", ""))
    if io.euid() == 0:
        print("Refusing to run as root: run it as the VesselStack service user (vesselstackctl doctor does).", file=sys.stderr)
        return 5   # never a receipt code
    if args.command == "verify":
        answer = verify(environ, io, samples, interval, window)
        code = RECEIPT_EXIT[answer["receipt"]]
        if args.json:
            print(json.dumps(answer, sort_keys=True))
            return code
        for line in receipt_lines(answer):
            print(line, file=sys.stderr if answer["receipt"] == "degraded" else sys.stdout)
        return code
    result = check(environ, io, window)
    if args.json:
        print(json.dumps(result, sort_keys=True))
        return 0
    for line in doctor_lines(result):
        print(line, file=sys.stderr if result["level"] == "warn" else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
