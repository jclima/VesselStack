"""Choices for Settings that can only be learned from this computer.

Every function is pure or takes the paths and the Home Assistant reader as arguments, so tests
use temporary directories and stubs. Each one degrades to "no options" (the field keeps its
ready-made presets and the Other entry, or its plain text box) when a path is missing,
unreadable or not Linux, and none of them raises into the request handler.

Nothing here changes what is stored. Every value offered also passes common/config_registry.py.
The Home Assistant token is used only by the reader passed in by the Control Panel (the same
local-network-restricted feed reader the equipment pages use) and is never returned.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
import unicodedata
import zoneinfo
from pathlib import Path
from typing import Any, Callable

NET_ROOT = Path("/sys/class/net")
SERIAL_ROOT = Path("/dev/serial/by-id")

MAX_OPTIONS = 64
MAX_ENTITIES = 300
HA_CACHE_SECONDS = 30.0    # a result (or a failure) is reused so repeated page loads cannot pile up requests
HA_INFLIGHT_SECONDS = 30.0  # a refresh that has not finished by now is abandoned and may be started again

# The registry's own rules for these names; an offered value must pass them.
INTERFACE_NAME = re.compile(r"(?!-)[A-Za-z0-9_.:-]{1,15}")
CAN_NAME = re.compile(r"v?can[0-9]{1,3}")
SERIAL_NAME = re.compile(r"[A-Za-z0-9_.:+-]{1,200}")
ENTITY_ID = re.compile(r"[a-z_]+\.[A-Za-z0-9_]+")
ENTITY_DOMAINS = ("binary_sensor", "sensor", "switch")
# Docker, container, bridge, tunnel and VPN interfaces are never the marina-facing connection.
VIRTUAL_PREFIXES = ("docker", "veth", "br-", "br0", "virbr", "tun", "tap", "tailscale", "wg", "zt", "dummy", "ifb", "bond", "macvlan", "vxlan")
_REFUSED = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def _option(value: str, label: str) -> dict[str, str]:
    return {"value": value, "label": label}


def _names(root: Path) -> list[str]:
    try:
        return sorted(item.name for item in Path(root).iterdir())[:512]
    except (OSError, ValueError):
        return []


_timezone_cache: list[list[dict[str, str]]] = []


def timezone_options() -> list[dict[str, str]]:
    """Region/City names from the system time zone database, plus UTC. Empty when there is no database.

    A non-empty answer is kept for the life of the process: scanning the zone database on every settings request is wasted
    work and the database does not change while the panel runs."""
    if _timezone_cache:
        return _timezone_cache[0]
    options = _scan_timezones()
    if options:
        _timezone_cache[:] = [options]
    return options


def _scan_timezones() -> list[dict[str, str]]:
    try:
        known = zoneinfo.available_timezones()
    except Exception:
        return []
    names = sorted(name for name in known if name == "UTC" or ("/" in name and not name.startswith(("Etc/", "posix/", "right/", "SystemV/"))))
    return [_option(name, name) for name in names]


def _is_virtual(root: Path, name: str) -> bool:
    if name == "lo" or name.startswith(VIRTUAL_PREFIXES) or CAN_NAME.fullmatch(name):
        return True
    try:
        return "/devices/virtual/" in str((Path(root) / name).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _interface_label(root: Path, name: str) -> str:
    base = Path(root) / name
    try:
        if (base / "wireless").is_dir() or (base / "phy80211").exists() or name.startswith(("wlan", "wlp", "wlx")):
            return f"Wi-Fi ({name})"
    except OSError:
        pass
    if name.startswith(("eth", "en")):
        return f"Ethernet ({name})"
    return name


def network_interface_options(root: Path = NET_ROOT) -> list[dict[str, str]]:
    """Wired and Wi-Fi connections. Loopback, CAN and obvious container, bridge or tunnel interfaces are left out."""
    options = []
    for name in _names(root):
        if not INTERFACE_NAME.fullmatch(name) or _is_virtual(root, name):
            continue
        options.append(_option(name, _interface_label(root, name)))
    return options[:MAX_OPTIONS]


def can_interface_options(root: Path = NET_ROOT) -> list[dict[str, str]]:
    options = []
    for name in _names(root):
        if CAN_NAME.fullmatch(name):
            options.append(_option(name, f"{'Virtual CAN' if name.startswith('v') else 'CAN adapter'} ({name})"))
    return options[:MAX_OPTIONS]


def serial_device_options(root: Path = SERIAL_ROOT) -> list[dict[str, str]]:
    """USB serial devices by their stable names. Only the form the registry accepts (/dev/serial/by-id/NAME) is offered."""
    options = []
    try:
        entries = sorted(Path(root).iterdir())[:512]
    except (OSError, ValueError):
        return []
    for item in entries:
        try:
            if not item.is_symlink() or not SERIAL_NAME.fullmatch(item.name):
                continue
        except OSError:
            continue
        options.append(_option(f"/dev/serial/by-id/{item.name}", f"USB device: {item.name[:60]}"))
    return options[:MAX_OPTIONS]


def _plain(text: Any) -> bool:
    return isinstance(text, str) and not any(unicodedata.category(char) in _REFUSED for char in text)


def entity_options(states: Any) -> list[dict[str, str]]:
    """Plausible alert sources from a Home Assistant states list, as "Friendly name (entity.id)"."""
    if not isinstance(states, list):
        return []
    found: dict[str, str] = {}
    for item in states:
        if not isinstance(item, dict):
            continue
        entity = item.get("entity_id")
        if not isinstance(entity, str) or not ENTITY_ID.fullmatch(entity) or entity.split(".", 1)[0] not in ENTITY_DOMAINS:
            continue
        attributes = item.get("attributes")
        name = attributes.get("friendly_name") if isinstance(attributes, dict) else None
        name = name.strip() if isinstance(name, str) else ""
        found[entity] = f"{name[:80]} ({entity})" if name and _plain(name) else entity
    return [_option(entity, label) for entity, label in sorted(found.items(), key=lambda pair: pair[1].lower())[:MAX_ENTITIES]]


_ha_cache: dict[str, tuple[float, tuple[str, list[dict[str, str]]]]] = {}
_ha_inflight: dict[str, float] = {}
_ha_lock = threading.Lock()


def clear_cache() -> None:
    with _ha_lock:
        _ha_cache.clear()
        _ha_inflight.clear()


def home_assistant_entities(settings: dict[str, str], fetch: Callable[[str, str], Any] | None,
                            wait: float = 0.0) -> tuple[str, list[dict[str, str]]]:
    """Return (state, options); state is "ready", "pending", "needs_token" or "unavailable".

    This never waits on Home Assistant (``wait`` is only for tests): it returns what is cached, or ("pending", []) when
    nothing is cached yet, and refreshes in a background thread. ``fetch(url, token)`` is the Control Panel's restricted
    Home Assistant reader. It is called only when both the address and a token are saved. At most one refresh per
    address and token runs at a time, and its outcome, including a failure, is kept for a short time, keyed by a hash so
    the token itself is never stored here."""
    url = str(settings.get("HOME_ASSISTANT_URL", "") or "").strip()
    token = str(settings.get("HOME_ASSISTANT_TOKEN", "") or "")
    if not url or not token or fetch is None:
        return "needs_token", []
    key = hashlib.sha256(f"{url}\0{token}".encode("utf-8", "replace")).hexdigest()
    now = time.monotonic()
    with _ha_lock:
        cached = _ha_cache.get(key)
        if cached and now - cached[0] < HA_CACHE_SECONDS:
            return cached[1]
        # Entities from an older good read stay useful while a refresh runs; anything else is "pending".
        shown: tuple[str, list[dict[str, str]]] = cached[1] if cached and cached[1][0] == "ready" else ("pending", [])
        if now - _ha_inflight.get(key, -HA_INFLIGHT_SECONDS) < HA_INFLIGHT_SECONDS:
            return shown
        _ha_inflight[key] = started = now

    def work() -> None:
        try:
            states = fetch(url, token)
            options = entity_options(states)
            result: tuple[str, list[dict[str, str]]] = ("ready", options) if options else ("unavailable", [])
        except BaseException:  # the reason is deliberately dropped: it must not reach the page, a log or an error
            result = ("unavailable", [])
        with _ha_lock:
            if _ha_inflight.get(key) == started:  # a cleared or superseded flight leaves the cache and the newer marker alone
                _ha_cache[key] = (time.monotonic(), result)
                _ha_inflight.pop(key, None)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    if wait > 0:
        worker.join(wait)
        with _ha_lock:
            cached = _ha_cache.get(key)
            if cached and time.monotonic() - cached[0] < HA_CACHE_SECONDS:
                return cached[1]
    return shown


HA_NOTE_NEEDS_TOKEN = "Connect Home Assistant to choose from a list."
HA_NOTE_PENDING = "Looking for your Home Assistant entities. This list fills in by itself in a moment. You can also type the entity name."
HA_NOTE_UNAVAILABLE = "The list of Home Assistant entities is not available right now, so type the entity name. If this stays, check the Home Assistant address and token in Advanced."


def discover_options(settings: dict[str, str], fetch_states: Callable[[str, str], Any] | None = None,
                     net_root: Path = NET_ROOT, serial_root: Path = SERIAL_ROOT) -> dict[str, dict[str, Any]]:
    """Map a setting key to what the machine can offer for it.

    Entries: ``options`` replaces the field's presets, ``append`` adds to them, ``control`` names a special control
    ("datalist" for a searchable box) and ``options_note`` is one plain sentence shown when there is no list. ``options_pending`` marks a list that is still being
    fetched in the background, so the page asks again shortly."""
    found: dict[str, dict[str, Any]] = {}

    def attempt(key: str, build: Callable[[], dict[str, Any]]) -> None:
        try:
            patch = build()
        except Exception:
            return
        if patch:
            found[key] = patch

    attempt("BOAT_TIMEZONE", lambda: (lambda options: {"options": options, "control": "datalist"} if options else {})(timezone_options()))
    attempt("VESSELSTACK_UNTRUSTED_INTERFACE", lambda: {"append": network_interface_options(net_root)})
    attempt("SOCKETCAN_INTERFACE", lambda: {"append": can_interface_options(net_root)})
    attempt("AIS_DEVICE", lambda: {"append": serial_device_options(serial_root)})

    answer: list[tuple[str, list[dict[str, str]]]] = []

    def entities() -> dict[str, Any]:
        if not answer:  # one lookup per request, so both alert fields show the same thing
            answer.append(home_assistant_entities(settings, fetch_states))
        state, options = answer[0]
        if options:
            return {"options": options}
        if state == "pending":
            return {"options_note": HA_NOTE_PENDING, "options_pending": True}
        return {"options_note": HA_NOTE_NEEDS_TOKEN if state == "needs_token" else HA_NOTE_UNAVAILABLE}

    for key in ("ALERT_BILGE_ENTITY", "ALERT_SHORE_POWER_ENTITY"):
        attempt(key, entities)
    return found
