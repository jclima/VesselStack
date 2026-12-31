#!/usr/bin/env python3
"""Authenticated local administration service for VesselStack."""

from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import hmac
import http.client
import ipaddress
import importlib.util
import io
import json
import logging
import os
import re
import shlex
import shutil
import signal
import secrets
import socket
import socketserver
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import traceback
import urllib.parse
import zlib
import zoneinfo
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.config_registry import (
    COMPOSE_COMPONENTS as REGISTRY_COMPOSE_COMPONENTS,
    CORE_COMPONENTS as REGISTRY_CORE_COMPONENTS,
    SYSTEMD_COMPONENTS as REGISTRY_SYSTEMD_COMPONENTS,
    SETTINGS as CONFIG_SETTINGS,
    effective_chat_port,
    load_effective_chat_endpoint,
    validate_value as registry_validate_value,
)
from common.lifecycle_lock import LifecycleLock, LifecycleLockError
from common import component_versions as _component_versions
from common.component_versions import scrub_environment  # noqa: F401  (kept importable; children use child_environment)
from common import equipment as equipment_registry
try:
    from common.setting_choices import FIELD_CHOICES
except ImportError:  # An older installed tree without the module still starts; settings fall back to plain text boxes.
    FIELD_CHOICES = {}
from common import apps_catalog as apps_catalog_module, container_inventory, gateway, port_plan, env_file

APP_GRANTS = gateway.Grants()

try:
    import agent_changes
except ImportError:
    _changes_spec = importlib.util.spec_from_file_location("vesselstack_agent_changes",
                                                           Path(__file__).with_name("agent_changes.py"))
    assert _changes_spec and _changes_spec.loader
    agent_changes = importlib.util.module_from_spec(_changes_spec)
    _changes_spec.loader.exec_module(agent_changes)

try:
    import agent_mcp
except ImportError:
    _mcp_spec = importlib.util.spec_from_file_location("vesselstack_agent_mcp",
                                                       Path(__file__).with_name("agent_mcp.py"))
    assert _mcp_spec and _mcp_spec.loader
    agent_mcp = importlib.util.module_from_spec(_mcp_spec)
    _mcp_spec.loader.exec_module(agent_mcp)

try:
    from equipment import discover as equipment_discover, setup_observations, display_reading, discover_signalk
    from equipment import read_feed as equipment_read_feed, configured_url as equipment_configured_url, HOME_ASSISTANT_BODY as EQUIPMENT_HA_BODY
    from equipment import FeedAuthorizationError as EQUIPMENT_AUTH_ERROR, SIGNALK_PATHS as EQUIPMENT_SIGNALK_PATHS, SIGNALK_BODY as EQUIPMENT_SIGNALK_BODY
    from equipment import SIGNALK_SELF as EQUIPMENT_SIGNALK_SELF, INSTRUMENTS as EQUIPMENT_INSTRUMENTS
except ImportError:
    import importlib.util as _importlib_util
    _equipment_spec = _importlib_util.spec_from_file_location("vesselstack_equipment", Path(__file__).with_name("equipment.py"))
    assert _equipment_spec and _equipment_spec.loader
    _equipment = _importlib_util.module_from_spec(_equipment_spec)
    _equipment_spec.loader.exec_module(_equipment)
    equipment_discover = _equipment.discover
    setup_observations = _equipment.setup_observations
    display_reading = _equipment.display_reading
    discover_signalk = _equipment.discover_signalk
    equipment_read_feed = _equipment.read_feed
    equipment_configured_url = _equipment.configured_url
    EQUIPMENT_HA_BODY = _equipment.HOME_ASSISTANT_BODY
    EQUIPMENT_AUTH_ERROR = _equipment.FeedAuthorizationError
    EQUIPMENT_SIGNALK_PATHS = _equipment.SIGNALK_PATHS
    EQUIPMENT_SIGNALK_BODY = _equipment.SIGNALK_BODY
    EQUIPMENT_SIGNALK_SELF = _equipment.SIGNALK_SELF
    EQUIPMENT_INSTRUMENTS = _equipment.INSTRUMENTS
try:
    import discovery as panel_discovery
except ImportError:
    import importlib.util as _discovery_importlib
    _discovery_spec = _discovery_importlib.spec_from_file_location("vesselstack_panel_discovery", Path(__file__).with_name("discovery.py"))
    assert _discovery_spec and _discovery_spec.loader
    panel_discovery = _discovery_importlib.module_from_spec(_discovery_spec)
    _discovery_spec.loader.exec_module(panel_discovery)
try:
    import first_run as panel_first_run
except ImportError:
    import importlib.util as _first_run_importlib
    _first_run_spec = _first_run_importlib.spec_from_file_location("vesselstack_panel_first_run", Path(__file__).with_name("first_run.py"))
    assert _first_run_spec and _first_run_spec.loader
    panel_first_run = _first_run_importlib.module_from_spec(_first_run_spec)
    _first_run_spec.loader.exec_module(panel_first_run)
try:
    from owner_setup import read as owner_setup_read, save_draft as owner_setup_save_draft, clear_draft as owner_setup_clear_draft
except ImportError:
    import importlib.util as _owner_setup_importlib
    _owner_setup_spec = _owner_setup_importlib.spec_from_file_location("vesselstack_owner_setup", Path(__file__).with_name("owner_setup.py"))
    assert _owner_setup_spec and _owner_setup_spec.loader
    _owner_setup_module = _owner_setup_importlib.module_from_spec(_owner_setup_spec)
    _owner_setup_spec.loader.exec_module(_owner_setup_module)
    owner_setup_read = _owner_setup_module.read
    owner_setup_save_draft = _owner_setup_module.save_draft
    owner_setup_clear_draft = _owner_setup_module.clear_draft

try:
    from secure_access import inspect_access, preview_config, PRIVATE_NETWORKS
except ImportError:
    _secure_access_spec = importlib.util.spec_from_file_location("vesselstack_secure_access", Path(__file__).with_name("secure_access.py"))
    assert _secure_access_spec and _secure_access_spec.loader
    _secure_access_module = importlib.util.module_from_spec(_secure_access_spec)
    _secure_access_spec.loader.exec_module(_secure_access_module)
    inspect_access = _secure_access_module.inspect_access
    preview_config = _secure_access_module.preview_config
    PRIVATE_NETWORKS = _secure_access_module.PRIVATE_NETWORKS

try:
    from browser_updates import installed_version, install_in_progress, release_catalog, read_operation, public_operation, release_snapshot, running_identity, acquire_slot, release_slot, start_detached
    from browser_updates import normalize_backup_choice, effective_backup_choice, backup_locked, ctl_supports
    from browser_updates import AGENT_UNIT, HEATER_LINE, is_heater_check, write_service_active, write_service_enabled, heater_check_steps, heater_hold_of
except ImportError:
    import importlib.util
    _spec = importlib.util.spec_from_file_location("browser_updates", Path(__file__).with_name("browser_updates.py"))
    assert _spec and _spec.loader
    _updates = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_updates)
    installed_version = _updates.installed_version; install_in_progress = _updates.install_in_progress; release_catalog = _updates.release_catalog
    read_operation = _updates.read_operation; public_operation = _updates.public_operation
    running_identity = _updates.running_identity
    acquire_slot = _updates.acquire_slot; release_slot = _updates.release_slot
    start_detached = _updates.start_detached
    release_snapshot = _updates.release_snapshot
    normalize_backup_choice = _updates.normalize_backup_choice; effective_backup_choice = _updates.effective_backup_choice
    backup_locked = _updates.backup_locked; ctl_supports = _updates.ctl_supports
    AGENT_UNIT = _updates.AGENT_UNIT; HEATER_LINE = _updates.HEATER_LINE; is_heater_check = _updates.is_heater_check
    write_service_active = _updates.write_service_active; write_service_enabled = _updates.write_service_enabled
    heater_check_steps = _updates.heater_check_steps; heater_hold_of = _updates.heater_hold_of


try:
    import boat_status
except ImportError:
    _boat_status_spec = importlib.util.spec_from_file_location("vesselstack_boat_status", Path(__file__).with_name("boat_status.py"))
    assert _boat_status_spec and _boat_status_spec.loader
    boat_status = importlib.util.module_from_spec(_boat_status_spec)
    _boat_status_spec.loader.exec_module(boat_status)


class SingleFlightCache:
    """One shared answer for ``ttl`` seconds. Callers that arrive while it is being worked out wait for it instead
    of repeating the work. A result worked out across an ``invalidate()`` is never kept. Never cache anything
    that depends on who is asking."""

    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._flight = threading.Lock()
        self._state = threading.Lock()
        self._generation = 0
        self._entry: tuple[int, float, Any] | None = None

    def get(self, compute: Any) -> Any:
        with self._flight:
            with self._state:
                generation = self._generation
                if self._entry and self._entry[0] == generation and time.monotonic() < self._entry[1]:
                    return self._entry[2]
            value = compute()
            with self._state:
                if generation == self._generation:
                    self._entry = (generation, time.monotonic() + self.ttl, value)
            return value

    def invalidate(self) -> None:
        with self._state:
            self._generation += 1
            self._entry = None


STATUS_CACHE = SingleFlightCache(2.5)  # /api/status: Compose, systemctl and backup-folder reads
BOAT_STATUS_CACHE = SingleFlightCache(5)


def invalidate_status_caches() -> None:
    STATUS_CACHE.invalidate()
    BOAT_STATUS_CACHE.invalidate()


ROOT = Path(os.environ.get("VESSELSTACK_ROOT", "/opt/vesselstack"))


def _load_shared_auth() -> Any:
    """Load common/vesselstack_auth.py from beside this app (like the common.* imports above), else VESSELSTACK_ROOT.

    Installed, app.py runs as <VESSELSTACK_ROOT>/control-panel/app.py, so both paths are the same file.
    In a checkout on a host that also has VesselStack installed, the module next to the code must win:
    loading the installed (possibly older) copy pairs this app with a mismatched sign-in API.
    """
    import importlib.util
    candidates = [Path(__file__).resolve().parent.parent / "common" / "vesselstack_auth.py", ROOT / "common" / "vesselstack_auth.py"]
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("vesselstack_auth", candidate)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("Missing shared sign-in module: " + str(candidates[0]))


vsauth = _load_shared_auth()
LOGIN_THROTTLE = vsauth.LoginThrottle()
_AUTH_STORES: dict[str, Any] = {}
_UNSET: Any = object()


def current_access_mode() -> str:
    """The recorded sign-in mode, read at each use so `vesselstackctl access` takes effect without a restart."""
    return vsauth.access_mode(parse_env(PANEL_ENV).get(vsauth.ACCESS_MODE_KEY, ""))


def easy_sign_in() -> bool:
    return current_access_mode() == vsauth.EASY_MODE


class SignInStoreUnreadable(Exception):
    """The sign-in store cannot be read, so whether a device is signed in is unknown (503, never 401)."""


def require_readable_store(store: Any) -> None:
    """Raise before saying "no" when the store cannot be read (see ``AuthStore.require_readable``)."""
    try:
        store.require_readable()
    except (vsauth.StoreError, OSError) as exc:
        raise SignInStoreUnreadable() from exc


STORE_UNREADABLE = "The boat computer cannot read its sign-in records right now. Your sign-in is kept. Try again shortly."
FORWARDING_HEADERS = frozenset({"forwarded", "x-real-ip", "via"})


def chat_passphrase_hash() -> str | None:
    """Boat Chat's passphrase hash (root can read the service user's file); None when unset or unreadable."""
    try:
        data_dir = parse_env(VESSEL_ENV).get("VESSELSTACK_DATA") or ""
        if not data_dir:
            return None
        return vsauth.AuthStore(Path(data_dir) / "boat-chat" / vsauth.CHAT_STORE_NAME,
                                access_mode=current_access_mode).snapshot()["passphrase_hash"]
    except (OSError, vsauth.StoreError, ValueError, TypeError, AttributeError, KeyError):
        return None  # an unreadable or corrupt store reads as "no passphrase" (fail closed), never as a 500


def effective_chat_token(key: str, vessel: dict[str, str] | None = None) -> str:
    """The Boat Chat code Boat Chat itself enforces: Settings-page override file first, then config/boat-chat.env."""
    return vsauth.effective_chat_setting(key, chat_override_path(vessel), CHAT_ENV)


def revoke_chat_devices(notes: list[str] | None = None) -> int:
    """Sign out every Boat Chat device and drop waiting pairing links (via the privilege-dropping helper). Returns the
    count; on failure the problem goes to ``notes`` (and 0 is returned) because the rotation itself already happened."""
    try:
        return chat_auth_store().revoke_all()
    except (vsauth.StoreError, OSError):
        if notes is not None:
            notes.append("The Boat Chat access code changed but its signed-in devices could not be signed out. "
                         "Run: sudo vesselstackctl devices revoke-all chat")
        return 0


def chat_auth_store() -> Any:
    """Boat Chat's store, written only through the privilege-dropping path (the panel runs as root)."""
    data_dir = parse_env(VESSEL_ENV).get("VESSELSTACK_DATA") or ""
    if not data_dir:
        raise vsauth.StoreError("VESSELSTACK_DATA is not configured")
    return vsauth.AuthStore(Path(data_dir) / "boat-chat" / vsauth.CHAT_STORE_NAME, min_passphrase=vsauth.CHAT_MIN_PASSPHRASE_LENGTH,
                            expose_role=True, inherit_owner=True, access_mode=current_access_mode)


def auth_store() -> Any:
    path = ROOT / "config" / vsauth.STORE_NAME
    key = str(path)
    if key not in _AUTH_STORES:
        _AUTH_STORES[key] = vsauth.AuthStore(path, differs_from=chat_passphrase_hash, access_mode=current_access_mode,
                                             differs_message="Choose a passphrase different from the Boat Chat one.")
    return _AUTH_STORES[key]


_HOST_ALLOWLISTS: dict[tuple[str, int], Any] = {}


def host_allowlist(address: Any) -> Any:
    """Host-header allowlist for the listener this request arrived on (see vsauth.HostAllowlist)."""
    host, port = str(address[0]), int(address[1])
    key = (host, port)
    if key not in _HOST_ALLOWLISTS:
        _HOST_ALLOWLISTS[key] = vsauth.HostAllowlist(host, port, extra=lambda: panel_settings().get("CONTROL_PANEL_ALLOWED_HOSTS", ""))
    return _HOST_ALLOWLISTS[key]


def _pairing_addresses(request_socket: socket.socket, bind_host: str) -> list[str]:
    """Use the local end of the request first, including on a LAN with no default route."""
    found: list[str] = []

    def add(value: str) -> None:
        try:
            address = ipaddress.ip_address(value.split("%", 1)[0])
        except ValueError:
            return
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if address.version == 6 and bind_host not in {"::", "[::]"}:
            return
        if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
            return
        rendered = f"[{address}]" if address.version == 6 else str(address)
        if rendered not in found:
            found.append(rendered)

    try:
        local = request_socket.getsockname()
        if isinstance(local, tuple) and local:
            add(local[0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # Ask the kernel which source address it would use. No datagram is sent.
            probe.connect(("192.0.2.1", 9))
            add(probe.getsockname()[0])
    except OSError:
        pass
    return found


STATIC_ROOT = Path(__file__).resolve().parent / "static"
VESSEL_ENV = Path(os.environ.get("VESSELSTACK_ENV", str(ROOT / "config/vesselstack.env")))
CHAT_ENV = ROOT / "config/boat-chat.env"
PANEL_ENV = ROOT / "config/control-panel.env"
INSTALLER = ROOT / "installer/install.sh"
CTL = Path(os.environ.get("VESSELSTACK_CTL", "/usr/local/sbin/vesselstackctl"))
REVIEWED_RELEASE_ROOT = Path(
    os.environ.get("VESSELSTACK_REVIEWED_RELEASES", "/var/lib/vesselstack/releases")
)
AGENT_WRITE_SOCKET = os.environ.get("AGENT_WRITE_SOCKET", agent_changes.SOCKET)
AGENT_JOB = agent_changes.Job()
AGENT_MCP_JOB = agent_mcp.Job()
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8780
RUNNING_IDENTITY = running_identity(ROOT)
CONFIG_BACKUP_ROOT = Path(
    os.environ.get("CONTROL_PANEL_CONFIG_BACKUPS", "/opt/vesselstack-data/control-panel/config-backups")
)


def field(
    key: str,
    label: str,
    section: str,
    source: str = "vessel",
    kind: str = "text",
    description: str = "",
    choices: list[str] | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "section": section,
        "source": source,
        "kind": kind,
        "description": description,
        "choices": choices or [],
        "read_only": read_only,
        "options": [],
        "allow_other": False,
    }


INIT_ONLY_NOTE = (
    "Read-only: {service} reads this only when its data is first created, so "
    "changing it here would put the settings out of step with the running service. "
    "Rotate it from the recovery shell (change it inside {service} first, then update "
    "the settings file and apply); see docs/REFERENCE.md, Rotating secrets."
)

SEC_VESSEL = "Vessel"
SEC_HOMEPAGE = "Homepage"
SEC_NETWORK = "Network & access"
SEC_CHAT = "Boat Chat"
SEC_AI = "AI provider"
SEC_SIGNALK = "Signal K & NMEA 2000"
SEC_DISPLAYS = "Displays"
SEC_STORAGE = "Storage & history"
SEC_SERVICES = "Services & ports"
SEC_AIS = "AIS receiver"
SEC_HA = "Home Assistant"
SEC_INSTALL = "Installation"

# Settings sections in display order. Advanced sections start collapsed in the UI.
SECTIONS = [
    {"name": SEC_VESSEL, "lead": "Who the boat is and how numbers are shown.", "advanced": False},
    {"name": SEC_HOMEPAGE, "lead": "Choose how Homepage looks. Choose Save and apply to update it.", "advanced": False},
    {"name": SEC_NETWORK, "lead": "Who can reach the boat computer and its web pages.", "advanced": False},
    {"name": SEC_CHAT, "lead": "The assistant you can ask about your boat, and Telegram alerts.", "advanced": False},
    {"name": SEC_AI, "lead": "Choose where Boat Chat gets answers. Keep keys private and use a secure provider address.", "advanced": False},
    {"name": SEC_SIGNALK, "lead": "How boat data gets in.", "advanced": False},
    {"name": SEC_DISPLAYS, "lead": "Instrument displays that show boat data.", "advanced": False},
    {"name": SEC_STORAGE, "lead": "How long data is kept, where backups go, and the database settings.", "advanced": True},
    {"name": SEC_SERVICES, "lead": "Ports and accounts for the individual services.", "advanced": True},
    {"name": SEC_AIS, "lead": "The AIS-catcher receiver that shows nearby ships.", "advanced": True},
    {"name": SEC_HA, "lead": "How VesselStack reaches Home Assistant.", "advanced": True},
    {"name": SEC_INSTALL, "lead": "Read-only here. Change these from a recovery shell with a reviewed migration.", "advanced": True},
]

FIELDS = [
    # Vessel
    field("BOAT_NAME", "Boat name", SEC_VESSEL, description="Shown in headers, alerts and Boat Chat."),
    field("BOAT_TYPE", "Boat type", SEC_VESSEL, description="For example Motor vessel, Sailing yacht or Catamaran. Shown to people and Boat Chat; it does not change how anything is installed."),
    field("BOAT_UNITS", "Display units", SEC_VESSEL, kind="select", choices=["us_customary", "metric"], description="US customary shows feet, degrees F, psi and US gallons; metric shows metres, degrees C, kPa and litres. Speeds stay in knots and distances in nautical miles either way."),
    field("BOAT_TIMEZONE", "Timezone", SEC_VESSEL, description="A region and city name, such as Europe/Lisbon or America/Los_Angeles. Used for timestamps and daily summaries."),
    field("BOAT_LOA_M", "Length overall (m)", SEC_VESSEL, kind="number", description="Shown to Boat Chat as part of your boat's details. A number above 0, up to 500."),
    field("BOAT_BEAM_M", "Beam (m)", SEC_VESSEL, kind="number", description="Width at the widest point of the hull. A number above 0, up to 100."),
    field("BOAT_MMSI", "MMSI", SEC_VESSEL, kind="secret", description="Optional. Your vessel's radio identity number. Kept private on this boat computer."),
    field("BOAT_CALLSIGN", "Call sign", SEC_VESSEL, kind="secret", description="Optional. Kept private on this boat computer."),
    field("HOMEPAGE_THEME", "Appearance", SEC_HOMEPAGE, kind="select",
          choices=list(CONFIG_SETTINGS["HOMEPAGE_THEME"].enum), description="The palette for Homepage on every device."),
    field("HOMEPAGE_HEADING", "Heading", SEC_HOMEPAGE, kind="select",
          choices=list(CONFIG_SETTINGS["HOMEPAGE_HEADING"].enum), description="Shown beside the logo and in the browser tab."),
    field("HOMEPAGE_COLUMNS", "Tiles per row on wide screens", SEC_HOMEPAGE, kind="select",
          choices=list(CONFIG_SETTINGS["HOMEPAGE_COLUMNS"].enum), description="Tiles wrap into fewer columns on narrower screens."),
    field("HOMEPAGE_CLOCK", "Clock", SEC_HOMEPAGE, kind="select",
          choices=list(CONFIG_SETTINGS["HOMEPAGE_CLOCK"].enum), description="Show the date and time in the header or hide the clock."),
    # Network & access
    field("VESSELSTACK_WEB_BIND_ADDRESS", "Web pages visible to", SEC_NETWORK, description="Who can open Grafana, Homepage and AIS-catcher. Choose this computer only (127.0.0.1), or every network connection (0.0.0.0) only if you trust those networks and your firewall is on."),
    field("VESSELSTACK_DATA_BIND_ADDRESS", "Data services visible to", SEC_NETWORK, description="Who can reach the data services (InfluxDB, Prometheus and MQTT). Keep this computer only (127.0.0.1) unless another device must connect over a network you trust."),
    field("HOMEASSISTANT_BIND_ADDRESS", "Home Assistant visible to", SEC_NETWORK, description="Use 127.0.0.1 for this computer only, or 0.0.0.0 for every device on the boat network. Choose Save and apply and VesselStack updates Home Assistant's own web settings for you, or run sudo vesselstackctl lan on the boat computer. Signal K has no such setting."),
    field("CONTROL_PANEL_HOST", "Control Panel address", SEC_NETWORK, description="Keep 127.0.0.1 to reach the panel through an SSH tunnel only. After changing this address, choose Save only, then open Repair and choose Restart Control Panel. To open it to a trusted network instead, run sudo vesselstackctl panel-access lan on the boat computer; that exposes unencrypted HTTP on every interface and a strict firewall may still block it. Undo it with sudo vesselstackctl panel-access local."),
    field("CONTROL_PANEL_PORT", "Control Panel port", SEC_NETWORK, kind="port", description="The port the panel listens on. Restart the Control Panel after changing it."),
    field("VESSELSTACK_FIREWALL_ENABLE", "Protect the boat network with a firewall", SEC_NETWORK, kind="boolean", description="Blocks incoming connections on the interface named below. Strict mode allows only the ports you list, so keep another way in."),
    field("VESSELSTACK_UNTRUSTED_INTERFACE", "Untrusted network interface", SEC_NETWORK, description="The interface facing the marina or shore Wi-Fi, for example wlan0."),
    field("VESSELSTACK_FIREWALL_STRICT", "Strict firewall (allow-list only)", SEC_NETWORK, kind="boolean", description="Drops everything on the untrusted interface except the allowed ports below; keep another way to reach the device."),
    field("VESSELSTACK_FIREWALL_ALLOW_TCP", "Allowed TCP ports (strict mode)", SEC_NETWORK, description="Comma-separated ports or LOW:HIGH ranges, for example 22,8000:8100. Default 22."),
    field("VESSELSTACK_FIREWALL_ALLOW_UDP", "Allowed UDP ports (strict mode)", SEC_NETWORK, description="Comma-separated ports or LOW:HIGH ranges. Default none."),
    # Boat Chat
    field("BOAT_CHAT_PROVIDER", "Primary provider", SEC_AI, source="chat", kind="select", choices=["local", "codex_cli", "claude_cli", "openai", "vercel", "bedrock", "google", "ollama", "openai_compatible", "anthropic", "xai", "openrouter"], description="Where answers come from. Local keeps everything on the boat."),
    field("BOAT_CHAT_MODEL", "Primary model", SEC_AI, source="chat", description="Pick a model from the list, or choose Custom to type one. Provider default lets the provider choose."),
    field("BOAT_CHAT_FALLBACK_PROVIDER", "Fallback provider", SEC_AI, source="chat", kind="select", choices=["", "local", "codex_cli", "claude_cli", "openai", "vercel", "bedrock", "google", "ollama", "openai_compatible", "anthropic", "xai", "openrouter"], description="Used when the primary provider cannot be reached, for example offshore. Optional."),
    field("BOAT_CHAT_FALLBACK_MODEL", "Fallback model", SEC_AI, source="chat", description="Pick a model from the list, or choose Custom to type one. Provider default lets the provider choose."),
    field("BOAT_CHAT_HOST", "Boat Chat address", SEC_CHAT, source="chat", description="Who can open Boat Chat. This computer only (127.0.0.1) keeps it off the boat network."),
    field("BOAT_CHAT_PORT", "Boat Chat port", SEC_CHAT, source="chat", kind="port", description="The port Boat Chat listens on."),
    field("BOAT_CHAT_ACCESS_TOKEN", "Boat Chat access token", SEC_CHAT, source="chat", kind="secret", description="Required by chat, status and data pages and the Telegram bridge. A new token needs at least 16 characters."),
    field("TELEMETRY_INDEXER_ENABLE", "Refresh telemetry memory", SEC_CHAT, kind="boolean", description="Keeps Boat Chat's memory of your boat data up to date so it can answer questions about past readings."),
    field("OLLAMA_HOST", "Ollama address", SEC_AI, source="chat", kind="url", description="Choose this boat computer, or another computer if Ollama runs elsewhere on your network. Used only when Ollama is a provider."),
    field("BOAT_CHAT_BASE_URL", "Compatible API base address", SEC_AI, source="chat", kind="url", description="Address of an OpenAI-compatible service. Use HTTPS, or HTTP only for a loopback address."),
    field("OPENAI_API_KEY", "OpenAI API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when OpenAI is a provider."),
    field("AI_GATEWAY_API_KEY", "Vercel AI Gateway key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when Vercel AI Gateway is a provider."),
    field("ANTHROPIC_API_KEY", "Claude (Anthropic) API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when Claude (Anthropic) or Claude CLI is a provider."),
    field("XAI_API_KEY", "Grok (xAI) API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when Grok (xAI) is a provider."),
    field("OPENROUTER_API_KEY", "OpenRouter API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when OpenRouter is a provider."),
    field("BOAT_CHAT_AGENT_TOOLS", "Boat lookups", SEC_AI, source="chat", kind="select", choices=["off", "read", "propose"], description="Off by default. Lets the AI service ask Boat Chat for readings while it answers. propose also lets it propose changes, which you approve. Change it on the Connect your AI page."),
    field("BOAT_CHAT_AGENT_MAX_STEPS", "Lookup steps per question", SEC_AI, source="chat", kind="select", choices=["", "2", "3", "4", "5", "6"], description="The most steps one question may take when boat lookups are on. More steps can cost more. The default is 6."),
    field("BOAT_CHAT_API_KEY", "Compatible API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only with an OpenAI-compatible service."),
    field("AWS_REGION", "AWS region", SEC_AI, source="chat", description="The Amazon region where your Bedrock models are enabled. Used only with Amazon Bedrock."),
    field("AWS_ACCESS_KEY_ID", "AWS access key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only with Amazon Bedrock."),
    field("AWS_SECRET_ACCESS_KEY", "AWS secret key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only with Amazon Bedrock."),
    field("GOOGLE_API_KEY", "Google API key", SEC_AI, source="chat", kind="secret", description="Write-only. Used only when Google is a provider."),
    field("GOOGLE_CLOUD_PROJECT", "Google Cloud project", SEC_AI, source="chat", description="The project name, if your Google setup needs one."),
    field("TELEGRAM_ENABLE", "Ask Boat Chat from Telegram", SEC_CHAT, kind="boolean", description="Runs the Telegram bot so allowed chats can ask Boat Chat questions. It needs the bot token below and allowed chat ids in Boat Chat Settings. This does not send boat alerts; use \"Boat alerts to Telegram\" for those."),
    field("REMOTE_ACCESS", "Remote access (Tailscale)", SEC_NETWORK, kind="select", choices=list(CONFIG_SETTINGS["REMOTE_ACCESS"].enum), description="Off by default. This only records the choice. Install and join Tailscale on the boat computer with sudo vesselstackctl remote enable (needs internet), then apply settings. Applying settings never installs it."),
    field("REMOTE_PANEL_SERVE", "Publish this panel on the tailnet", SEC_NETWORK, kind="boolean", description="With Tailscale remote access on, publish this panel to your private Tailscale network (your tailnet) only, over HTTPS on port 8780. The panel itself stays on this computer only (127.0.0.1)."),
    field("ALERTS_ENABLE", "Boat alerts to Telegram (opt-in)", SEC_CHAT, kind="boolean", description="Off by default. Sends Telegram messages for the alerts you configure below, using the bot token. A convenience, not a sole alarm system. Applies on the next apply."),
    field("ALERT_TELEGRAM_CHAT_IDS", "Alert chat ids", SEC_CHAT, kind="secret", description="Numeric Telegram chat ids, comma separated. Alerts go only to these chats. Kept private."),
    field("ALERT_BATTERY_LOW_V", "Low battery alert voltage", SEC_CHAT, description="Alerts after the battery bank stays below this voltage for 2 minutes. Choose the row for your bank, or Other for a different voltage (above 0 and up to 60). Off means no battery alert; no limit is assumed."),
    field("ALERT_BILGE_ENTITY", "Bilge alert entity", SEC_CHAT, description="Home Assistant entity id such as binary_sensor.bilge_pump; alerts when it is on. Needs the Home Assistant token. Blank = off."),
    field("ALERT_SHORE_POWER_ENTITY", "Shore power alert entity", SEC_CHAT, description="Home Assistant entity id; alerts when it is off or unavailable. Needs the Home Assistant token. Blank = off."),
    field("ALERT_HEARTBEAT_URL", "Alert heartbeat URL", SEC_CHAT, kind="secret", description="Optional https address (for example healthchecks.io) pinged every minute, and at /fail while a stack component is down. Kept private. Blank = off."),
    field("ALERT_REPEAT_MINUTES", "Repeat an active alert", SEC_CHAT, kind="number", description="How often a still-active alert is sent again. Other accepts 5 to 10080 minutes."),
    field("ALERT_STALE_DATA_MINUTES", "Alert when boat data goes quiet for", SEC_CHAT, kind="number", description="Alert when no Signal K data has been logged for this long. Other accepts 2 to 10080 minutes."),
    field("TELEGRAM_BOT_TOKEN", "Telegram bot token", SEC_CHAT, source="chat", kind="secret", description="From BotFather. Used by the Telegram chat bot and by boat alerts."),
    field("TELEGRAM_ALLOWED_CHAT_IDS", "Allowed Telegram chats", SEC_CHAT, source="chat", kind="secret", description="The Telegram chat IDs that may use the bot. Kept private."),
    # Signal K & NMEA 2000
    field("SIGNALK_MODE", "Signal K mode", SEC_SIGNALK, kind="select", choices=["existing", "docker", "native"], description="Docker: VesselStack runs Signal K for you (recommended). Existing: you already run a Signal K server and VesselStack only connects to it. Native: Signal K is installed directly on this Pi. Changing it takes effect when you choose Save and apply."),
    field("SIGNALK_VERSION", "Signal K version", SEC_SIGNALK, description="Follow the release (recommended): updates move Signal K forward with it. Keeping a specific version (for example v2.28.0) holds Signal K there across updates; it is not tested with this release and Signal K data may upgrade one way. Back up first. Takes effect when you choose Save and apply."),
    field("SIGNALK_URL", "Signal K address", SEC_SIGNALK, kind="url", description="Where VesselStack reaches Signal K. Needed when the mode is Existing."),
    field("SIGNALK_VESSELTWIN_PRELOAD", "Preload the VesselTwin plugin", SEC_SIGNALK, kind="boolean", description="Installs the pinned signalk-vesseltwin plugin before Signal K starts (Docker and Native modes). Existing mode is never modified; turning this off skips installation and never uninstalls."),
    field("SIGNALK_DATAPATH_AUTOCONFIG", "Configure the Signal K data path", SEC_SIGNALK, kind="boolean", description="Docker and Native modes: sets up Signal K to store readings in the history database and adds the NMEA 2000 connection, on the next install or update. Existing mode is never modified; turning this off skips the step and never uninstalls anything."),
    field("SIGNALK_MARINE_BUNDLE", "Marine essentials bundle", SEC_SIGNALK, kind="boolean", description="Docker and Native modes: NMEA 0183 on TCP port 10110 for chartplotter apps, an anchor alarm, an automatic logbook, and the KIP and Freeboard-SK web apps, applied on the next install or update (needs internet). Existing mode is never modified; turning this off never uninstalls anything."),
    field("SOCKETCAN_ENABLE", "Read the NMEA 2000 network (SocketCAN)", SEC_SIGNALK, kind="boolean", description="Turn on only after the CAN adapter is installed and tested."),
    field("SOCKETCAN_INTERFACE", "CAN interface", SEC_SIGNALK, description="Name of the CAN interface on this Pi: can0 to can999, or vcan0 for a virtual one. Usually can0."),
    field("SOCKETCAN_BITRATE", "CAN speed (bits per second)", SEC_SIGNALK, kind="number", description="NMEA 2000 always uses 250000 bits per second. Change it only for a non-marine CAN network (a whole number from 10000 to 1000000)."),
    # Displays
    field("DISPLAYS_ENABLE", "Enable instrument displays", SEC_DISPLAYS, kind="boolean", description="Lets the bridge publish boat data to each display, read-only. Adds the bridge and per-display accounts to the Mosquitto access list."),
    field("DISPLAYS_BRIDGE_MQTT_USERNAME", "Displays bridge MQTT username", SEC_DISPLAYS, description="Letters, numbers, dot, underscore and hyphen. Must differ from the main MQTT username."),
    field("DISPLAYS_SIGNALK_TOKEN", "Displays bridge Signal K token", SEC_DISPLAYS, kind="secret", description="Optional. Only needed if Signal K requires sign-in; leave blank otherwise."),
    field("DISPLAYS_HA_TOKEN", "Displays bridge Home Assistant token", SEC_DISPLAYS, kind="secret", description="Optional, only for Home Assistant items (ha) in displays.json; leave blank otherwise. A leaked token can operate every device in your Home Assistant; a non-admin user only prevents configuration changes. Keep it on the Pi (root-only), never reuse it, and revoke it in Home Assistant (Profile, Security) if it leaks."),
    # Advanced: Storage & history
    field("INFLUXDB_RAW_RETENTION", "Keep raw data for", SEC_STORAGE, description="How long raw readings are kept. Shortening it permanently deletes raw readings older than the new window the next time you apply settings. Keep as installed means 30 days on new installs and no change on existing ones. Other accepts a length such as 720h, 30d or 8w, or 0 to keep everything."),
    field("PROMETHEUS_RETENTION", "Keep health numbers for", SEC_STORAGE, description="How long Pi and service health history is kept. Older numbers are deleted. Other accepts a length such as 720h, 30d or 8w."),
    field("VESSELSTACK_BACKUP", "Backup folder", SEC_STORAGE, kind="path", description="Where backups are saved. Use a mounted external drive under /media or /mnt so a failed SD card does not take the backups with it."),
    field("VESSELSTACK_BACKUP_SCHEDULE", "Scheduled backups", SEC_STORAGE, kind="select", choices=list(CONFIG_SETTINGS["VESSELSTACK_BACKUP_SCHEDULE"].enum), description="Off, daily or every Sunday at your preferred time. Each backup stops the whole stack for several minutes, so the boat has no dashboards or logging meanwhile. Needs the backup drive mounted. Takes effect when you choose Save and apply."),
    field("VESSELSTACK_BACKUP_TIME", "Preferred backup time", SEC_STORAGE, description="Use the boat computer’s local time (HH:MM). Defaults to 03:30. Backups can start up to 15 minutes later."),
    field("VESSELSTACK_BACKUP_KEEP", "Backups to keep of each kind", SEC_STORAGE, kind="number", description="Keep 1–365 backups of each kind: scheduled, manual and before-update. The default is 2. After a verified backup, older ones of the same kind that this computer made in that folder are permanently deleted."),
    field("VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK", "Allow scheduled backups on the system disk", SEC_STORAGE, kind="boolean", description="Normally a scheduled backup is refused unless the backup folder is on a mounted external drive. Turn this on only if the folder is on this computer's own disk on purpose."),
    field("VESSELSTACK_WATCHDOG", "Hardware watchdog", SEC_STORAGE, kind="select", choices=list(CONFIG_SETTINGS["VESSELSTACK_WATCHDOG"].enum), description="Reboots the boat computer automatically if it hangs. Automatic turns it on only on a Raspberry Pi that has a watchdog device; On turns it on for any computer with one. Takes effect when you choose Save and apply."),
    field("VESSELSTACK_JOURNAL_MAX_USE", "System log size limit", SEC_STORAGE, description="Caps the disk space the system log may use. Off leaves the system log settings alone. Other accepts a size such as 300M or 2G. Takes effect when you choose Save and apply."),
    field("INFLUXDB_URL", "InfluxDB address", SEC_STORAGE, kind="url", description="Where VesselStack reaches InfluxDB."),
    field("INFLUXDB_ORG", "InfluxDB organization", SEC_STORAGE, description="The InfluxDB organization name."),
    field("INFLUXDB_USERNAME", "InfluxDB admin username", SEC_STORAGE, description="The InfluxDB administrator account name."),
    field("INFLUXDB_RAW_BUCKET", "Raw data bucket", SEC_STORAGE, description="The InfluxDB bucket that holds incoming readings."),
    field("INFLUXDB_HISTORY_BUCKET", "History bucket", SEC_STORAGE, description="The InfluxDB bucket that holds the one-minute history averages."),
    field("INFLUXDB_HOME_ASSISTANT_BUCKET", "Home Assistant bucket", SEC_STORAGE, description="The InfluxDB bucket that holds data sent from Home Assistant."),
    field("INFLUXDB_AIS_BUCKET", "AIS bucket", SEC_STORAGE, description="The InfluxDB bucket that holds AIS targets."),
    field("INFLUXDB_PASSWORD", "InfluxDB admin password", SEC_STORAGE, kind="secret", read_only=True, description=INIT_ONLY_NOTE.format(service="InfluxDB")),
    field("INFLUXDB_TOKEN", "InfluxDB admin token", SEC_STORAGE, kind="secret", read_only=True, description=INIT_ONLY_NOTE.format(service="InfluxDB") + " Boat Chat and Grafana also use this token."),
    field("GRAFANA_ADMIN_PASSWORD", "Grafana admin password", SEC_STORAGE, kind="secret", read_only=True, description=INIT_ONLY_NOTE.format(service="Grafana")),
    # Advanced: Services & ports
    field("INFLUXDB_PORT", "InfluxDB port", SEC_SERVICES, kind="port", description="The port InfluxDB is published on."),
    field("INFLUXDB_CONTAINER_NAME", "InfluxDB container name", SEC_SERVICES, description="The name the database service runs under. Change only if it clashes with another service."),
    field("GRAFANA_PORT", "Grafana port", SEC_SERVICES, kind="port", description="The port Grafana is published on."),
    field("HOMEPAGE_PORT", "Homepage port", SEC_SERVICES, kind="port", description="The port Homepage is published on."),
    field("PROMETHEUS_PORT", "Prometheus port", SEC_SERVICES, kind="port", description="The port Prometheus is published on."),
    field("MQTT_USERNAME", "MQTT username", SEC_SERVICES, description="The account name used for the Mosquitto message broker."),
    field("MQTT_PASSWORD", "MQTT password", SEC_SERVICES, kind="secret", description="Takes effect on the next apply or start; update Home Assistant's MQTT integration to match."),
    field("MQTT_PORT", "MQTT port", SEC_SERVICES, kind="port", description="The port Mosquitto is published on."),
    field("NODE_EXPORTER_ENABLE", "Report Pi health numbers (Node Exporter)", SEC_SERVICES, kind="boolean", description="Runs the optional hardened host metrics exporter so Prometheus can record Pi temperature and disk use."),
    field("NODERED_ENABLE", "Run Node-RED (flow editor)", SEC_SERVICES, kind="boolean", description="Optional. Adds a password-protected Node-RED editor wired to MQTT, InfluxDB (read-only) and Home Assistant. The editor can run code on the Pi: keep it on a trusted network. Save and apply installs it. Sign-in passphrases are generated for you: user admin for the editor (NODERED_ADMIN_PASSWORD) and user crew for the dashboard (NODERED_DASHBOARD_PASSWORD), kept in the settings file on the boat computer."),
    field("NODERED_PORT", "Node-RED port", SEC_SERVICES, kind="port", description="The port the Node-RED editor is published on."),
    field("NODERED_BIND_ADDRESS", "Node-RED visible to", SEC_SERVICES, description="This computer only (127.0.0.1) is recommended; reach it through Tailscale or a secure tunnel. Devices on the boat network (0.0.0.0) uses plain HTTP with a password only."),
    # Advanced: AIS receiver
    field("AIS_ENABLE", "Enable AIS-catcher", SEC_AIS, kind="boolean", description="Shows nearby ships from a USB AIS receiver. Turn on only when a receiver is plugged in."),
    field("AIS_IMAGE", "AIS-catcher image", SEC_AIS, description="Follow the release (recommended), or keep a specific AIS-catcher version across updates; it is not tested with this release. A kept version is written ghcr.io/jvde-github/ais-catcher:TAG, optionally with a digest, for example ghcr.io/jvde-github/ais-catcher:v0.71. To use a different image, edit the settings file by hand. Takes effect when you choose Save and apply."),
    field("AIS_DEVICE", "AIS receiver device", SEC_AIS, kind="path", description="Where the USB AIS receiver appears on this Pi. The default, /dev/bus/usb, works for most single receivers. Only /dev/bus/usb and paths under /dev/bus/usb/ or /dev/serial/by-id/ are accepted."),
    field("AIS_CATCHER_ARGS", "AIS-catcher options", SEC_AIS, description="Extra command-line options for AIS-catcher. Leave empty unless you know you need them."),
    field("AIS_WEB_PORT", "AIS web page port", SEC_AIS, kind="port", description="The port of the AIS-catcher web page."),
    field("AIS_TCP_PORT", "AIS data output port", SEC_AIS, kind="port", description="The TCP port AIS-catcher sends decoded messages on."),
    # Advanced: Home Assistant
    field("HOME_ASSISTANT_URL", "Home Assistant address", SEC_HA, kind="url", description="Where VesselStack reaches Home Assistant. Choose Home Assistant on this boat computer unless it runs on another device."),
    field("HOME_ASSISTANT_TOKEN", "Home Assistant token", SEC_HA, kind="secret", description="Write-only. Use a token from a non-admin user and revoke it in Home Assistant if it leaks."),
    # Advanced: Installation (read-only)
    field("VESSELSTACK_USER", "Service account", SEC_INSTALL, read_only=True, description="The account VesselStack services run as. Change it from the recovery shell with a reviewed migration."),
    field("VESSELSTACK_ROOT", "Application folder", SEC_INSTALL, kind="path", read_only=True, description="Where VesselStack is installed. Change it from the recovery shell with a reviewed migration."),
    field("VESSELSTACK_DATA", "Data folder", SEC_INSTALL, kind="path", read_only=True, description="Where your data lives. Move it only with services stopped and a verified backup."),
    field("VESSELSTACK_DISABLED_COMPONENTS", "Disabled components", SEC_INSTALL, read_only=True, description="A read-only list. Use Disable and Enable on the Home tab to change which core services run."),
]
for _spec in FIELDS:
    _spec.update(copy.deepcopy(FIELD_CHOICES.get(_spec["key"], {})))
FIELD_BY_KEY = {item["key"]: item for item in FIELDS}

COMPOSE_COMPONENTS = dict(REGISTRY_COMPOSE_COMPONENTS)
CORE_COMPONENTS = REGISTRY_CORE_COMPONENTS
# Display name, plain description and the Settings section that configures it.
COMPONENT_INFO = {
    "homeassistant": ("Home Assistant", "Dashboards and automations for the boat.", SEC_HA),
    "influxdb": ("InfluxDB", "Stores the boat's data history.", SEC_STORAGE),
    "grafana": ("Grafana", "Charts of your history: trips, batteries, temperatures.", SEC_SERVICES),
    "prometheus": ("Prometheus", "Collects Pi and service health numbers.", SEC_STORAGE),
    "mosquitto": ("Mosquitto", "Passes messages between devices (MQTT).", SEC_SERVICES),
    "homepage": ("Homepage", "Links to your boat’s web pages.", SEC_HOMEPAGE),
    "signalk": ("Signal K", "Reads boat data and shares it with everything else.", SEC_SIGNALK),
    "ais-catcher": ("AIS-catcher", "Shows nearby ships from your AIS receiver.", SEC_AIS),
    "node-exporter": ("Node Exporter", "Reports Pi health (temperature, disk) for Prometheus.", SEC_SERVICES),
    "nodered": ("Node-RED", "Optional flow editor wired to MQTT, InfluxDB and Home Assistant.", SEC_SERVICES),
    "boat-chat": ("Boat Chat", "Ask questions about your boat in plain language.", SEC_CHAT),
    "telegram": ("Telegram chat bot", "Lets allowed Telegram chats ask Boat Chat questions.", SEC_CHAT),
    "alerts": ("Alerts", "Sends configured boat alerts through Telegram.", SEC_CHAT),
    "telemetry-indexer": ("Telemetry memory", "Keeps Boat Chat's memory of your boat data up to date.", SEC_CHAT),
    "telemetry-sample": ("Telemetry sampler", "Records regular samples of your boat data for Boat Chat.", SEC_CHAT),
    "displays-bridge": ("Displays bridge", "Feeds data to the boat's instrument displays.", SEC_DISPLAYS),
    "signalk-native": ("Signal K (on this Pi)", "Signal K installed directly on this Pi instead of in a container.", SEC_SIGNALK),
    "signalk-existing": ("Signal K", "An existing Signal K server discovered at the address you configured. VesselStack only reads its discovery document.", SEC_SIGNALK),
    "socketcan": ("SocketCAN", "Connects to the NMEA 2000 network through a CAN adapter.", SEC_SIGNALK),
    "firewall": ("Network firewall", "Blocks unwanted connections on the marina-facing network.", SEC_NETWORK),
    "control-panel": ("Control Panel", "This page. Restart it from Repair.", ""),
}
RUNNING_STATES = {"running", "active", "activating", "reloading", "restarting"}
LIFECYCLE_LOCK = threading.Lock()


class LifecycleSlot:
    """The in-process reservation, browser lock, and shared lifecycle lock."""

    def __init__(self, browser_fd: int, shared: LifecycleLock):
        self.browser_fd = browser_fd
        self.shared = shared

    def child_env(self, env: dict[str, str] | None = None) -> dict[str, str]:
        return self.shared.child_env(env)

    def pass_fds(self) -> tuple[int, ...]:
        return self.shared.pass_fds()


def disabled_components(settings: dict[str, str] | None = None) -> set[str]:
    raw = (settings or parse_env(VESSEL_ENV)).get("VESSELSTACK_DISABLED_COMPONENTS", "")
    values = [item.strip() for item in raw.split(",") if item.strip()]
    if len(values) != len(set(values)) or any(item not in CORE_COMPONENTS for item in values):
        raise ValueError("Invalid disabled component configuration")
    return set(values)
SYSTEMD_COMPONENTS = dict(REGISTRY_SYSTEMD_COMPONENTS)


def parse_env(path: Path) -> dict[str, str]:
    try:
        text = path.read_text()
    except OSError:
        return {}
    return parse_env_text(text)


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    lines = text.splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw = stripped.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            continue
        try:
            parsed = shlex.split(raw, posix=True)
            values[key] = parsed[0] if parsed else ""
        except ValueError:
            values[key] = raw.strip().strip("'\"")
    return values


def write_env(path: Path, values: dict[str, str], preferred_order: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = [key for key in preferred_order if key in values]
    ordered.extend(sorted(key for key in values if key not in ordered))
    content = "".join(f"{key}={shlex.quote(str(values[key]))}\n" for key in ordered)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


# Allowed range for each plain-number setting: (minimum, maximum, whole number only).
# The minimum is exclusive for sizes (zero metres is not a boat) and inclusive otherwise.
NUMBER_RULES: dict[str, tuple[float, float, bool, bool]] = {
    "BOAT_LOA_M": (0, 500, False, True),
    "BOAT_BEAM_M": (0, 100, False, True),
    "SOCKETCAN_BITRATE": (10000, 1000000, True, False),
}
NUMBER_TEXT = re.compile(r"[0-9]+(\.[0-9]+)?")


def validate_number(spec: dict[str, Any], text: str) -> None:
    label = spec["label"]
    if not NUMBER_TEXT.fullmatch(text):
        raise ValueError(f"{label} must be a plain number such as 12.5 (no units, signs or exponents)")
    minimum, maximum, whole, exclusive = NUMBER_RULES.get(spec["key"], (0, 1e12, False, True))
    if whole and "." in text:
        raise ValueError(f"{label} must be a whole number")
    value = float(text)
    low_ok = value > minimum if exclusive else value >= minimum
    if not low_ok or value > maximum or value != value:
        shown_min = f"more than {minimum:g}" if exclusive else f"at least {minimum:g}"
        raise ValueError(f"{label} must be {shown_min} and at most {maximum:g}")


def timezone_exists(name: str) -> bool:
    try:
        known = zoneinfo.available_timezones()
    except Exception:
        return True
    # Without a timezone database nothing can be checked; do not block saving.
    return not known or name in known or name == "UTC"


class FieldErrors(ValueError):
    """Validation failed for one or more settings; ``fields`` maps key to message."""

    def __init__(self, fields: dict[str, str]) -> None:
        self.fields = dict(fields)
        first = next(iter(self.fields.values()))
        super().__init__(first if len(self.fields) == 1 else f"{len(self.fields)} settings need fixing. {first}")


MQTT_ACCOUNT_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
DEFAULT_BRIDGE_MQTT_USERNAME = "vesselstack-bridge"


def validate_value(spec: dict[str, Any], value: Any) -> str:
    text = str(value).strip()
    kind = spec["kind"]
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError(f"{spec['label']} contains unsupported characters")
    # The registry owns shared known-value rules. Chat-only fields remain
    # intentionally local because they are provider secrets/free-form names.
    if spec["key"] in CONFIG_SETTINGS:
        registry_validate_value(spec["key"], text)
    if spec["key"] == "AIS_IMAGE" and text:
        # The settings file may name any image; a panel session may not (it would run as a root-started container with the receiver device).
        repository = _component_versions.BY_SETTING["AIS_IMAGE"].repository
        if _component_versions._split_reference(_component_versions.BY_SETTING["AIS_IMAGE"], text)[0] != repository:
            raise ValueError(f"{spec['label']} saved here must use the release image {repository} (any tag, optional digest). To use a different image, edit vesselstack.env by hand")
    if kind == "boolean":
        if text.lower() not in {"true", "false"}:
            raise ValueError(f"{spec['label']} must be true or false")
        return text.lower()
    if kind == "select" and text not in spec["choices"]:
        raise ValueError(f"Invalid value for {spec['label']}")
    if spec["key"] == "VESSELSTACK_DISABLED_COMPONENTS":
        values = [item.strip() for item in text.split(",") if item.strip()]
        if len(values) != len(set(values)) or any(item not in CORE_COMPONENTS for item in values):
            raise ValueError("Disabled components must be unique allowed core component IDs")
        return ",".join(values)
    if kind == "port" and text:
        if not re.fullmatch(r"[0-9]+", text):
            raise ValueError(f"{spec['label']} must be numeric")
        if not 1 <= int(text) <= 65535:
            raise ValueError(f"{spec['label']} must be an integer from 1 to 65535")
    if kind == "number" and text:
        validate_number(spec, text)
    if spec["key"] == "BOAT_TIMEZONE" and text and not timezone_exists(text):
        raise ValueError("Timezone not recognised. Use a name like Europe/Lisbon")
    if spec["key"] in {"CONTROL_PANEL_HOST", "BOAT_CHAT_HOST", "VESSELSTACK_DATA_BIND_ADDRESS", "VESSELSTACK_WEB_BIND_ADDRESS", "HOMEASSISTANT_BIND_ADDRESS", "NODERED_BIND_ADDRESS"} and text:
        try:
            address = ipaddress.ip_address(text)
        except ValueError as exc:
            raise ValueError(f"{spec['label']} must be an IPv4 address") from exc
        if address.version != 4:
            raise ValueError(f"{spec['label']} must be an IPv4 address")
    # Mirrors the installer: account names go into the Mosquitto password and ACL
    # files, and the SignalK and Home Assistant tokens into a systemd EnvironmentFile line.
    if spec["key"] in {"MQTT_USERNAME", "DISPLAYS_BRIDGE_MQTT_USERNAME"} and text:
        if not MQTT_ACCOUNT_NAME.fullmatch(text):
            raise ValueError(f"{spec['label']} may contain 1-64 letters, numbers, dot, underscore, and hyphen")
    if spec["key"] in {"DISPLAYS_SIGNALK_TOKEN", "DISPLAYS_HA_TOKEN"} and any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError(f"{spec['label']} must not contain control characters")
    if spec["key"] in {"VESSELSTACK_FIREWALL_ALLOW_TCP", "VESSELSTACK_FIREWALL_ALLOW_UDP"} and text:
        if not re.fullmatch(r"[0-9]{1,5}(:[0-9]{1,5})?(,[0-9]{1,5}(:[0-9]{1,5})?)*", text):
            raise ValueError(f"{spec['label']} must be comma-separated ports or LOW:HIGH ranges")
    if spec["key"] == "PROMETHEUS_RETENTION" and text and not re.fullmatch(r"[1-9][0-9]{0,4}[hdw]", text):
        raise ValueError("Use a duration such as 720h, 30d or 8w.")
    if spec["key"] == "INFLUXDB_RAW_RETENTION" and text and not re.fullmatch(r"0|[1-9][0-9]{0,4}[hdw]", text):
        raise ValueError(f"{spec['label']} must be 0, or a duration such as 720h, 30d or 8w")
    if kind == "path" and text and not text.startswith("/"):
        raise ValueError(f"{spec['label']} must be an absolute path")
    if kind == "url" and text:
        parsed = urllib.parse.urlparse(text)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"{spec['label']} must be an HTTP(S) URL")
    return text


PROVIDER_DESTINATION_KEYS = {"BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER", "OLLAMA_HOST", "BOAT_CHAT_BASE_URL"}
PROVIDER_EDIT_KEYS = PROVIDER_DESTINATION_KEYS | {
    "BOAT_CHAT_MODEL", "BOAT_CHAT_FALLBACK_MODEL", "OPENAI_API_KEY", "AI_GATEWAY_API_KEY",
    "BOAT_CHAT_API_KEY", "AWS_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
    "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT",
    "ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY", "BOAT_CHAT_AGENT_TOOLS", "BOAT_CHAT_AGENT_MAX_STEPS",
    "BOAT_CHAT_AGENT_DESTINATION",
}
AGENT_DESTINATION_KEY = "BOAT_CHAT_AGENT_DESTINATION"
AGENT_DESTINATION_PATH = Path(__file__).resolve().parents[1] / "boat-chat/agent_destination.py"



def agent_destination_module() -> Any:
    """Boat Chat's own file, so the panel and Boat Chat name a destination the same way."""
    spec = importlib.util.spec_from_file_location("vesselstack_agent_destination", AGENT_DESTINATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def agent_destination_of(values: dict[str, str]) -> str:
    return agent_destination_module().destination(
        values.get("BOAT_CHAT_PROVIDER", ""), lambda key: values.get(key, ""), values.get("BOAT_CHAT_MODEL", ""))


def agent_lookups_on(values: dict[str, str]) -> bool:
    return values.get("BOAT_CHAT_AGENT_TOOLS", "").strip().lower() in ("read", "propose")
def _strict_provider_url(value: str, label: str) -> None:
    if any(character.isspace() or character == "\\" for character in value):
        raise ValueError(f"{label} must use HTTPS, or HTTP on this boat computer only, without a query or fragment")
    try:
        parsed = urllib.parse.urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port  # force malformed ports to fail here
    except (ValueError, UnicodeError):
        raise ValueError(f"{label} must use HTTPS, or HTTP on this boat computer only, without a query or fragment")
    valid_http = False
    if parsed.scheme == "http" and hostname:
        if hostname.lower() == "localhost":
            valid_http = True
        else:
            try:
                valid_http = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                valid_http = False
    if (not hostname or parsed.scheme not in {"http", "https"} or
            (parsed.scheme == "http" and not valid_http) or
            parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or
            (port is not None and not 1 <= port <= 65535) or parsed.netloc.endswith(":") or
            re.search(r":0(?:/|$)", parsed.netloc)):
        raise ValueError(f"{label} must use HTTPS, or HTTP on this boat computer only, without a query or fragment")


def _provider_effective(chat: dict[str, str], vessel: dict[str, str]) -> dict[str, str]:
    values = dict(chat)
    path = chat_override_path(vessel)
    if path:
        try:
            values.update(parse_env_text(_read_nofollow(path)[0]))
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ValueError("The Boat Chat provider settings could not be read safely.") from exc
    return values


def validate_provider_updates(updates: dict[str, Any], vessel: dict[str, str], chat: dict[str, str], problems: dict[str, str], effective_before: dict[str, str] | None = None) -> None:
    """Validate only provider-related edits; unrelated settings remain independent."""
    if not PROVIDER_EDIT_KEYS.intersection(updates):
        return
    old = effective_before if effective_before is not None else _provider_effective(chat, vessel)
    proposed = dict(old)
    for key, raw in updates.items():
        if key not in PROVIDER_EDIT_KEYS:
            continue
        if key in {"OPENAI_API_KEY", "AI_GATEWAY_API_KEY", "BOAT_CHAT_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GOOGLE_API_KEY",
                   "ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"} and raw == "":
            continue  # blank secret means keep the saved value
        proposed[key] = "" if raw is None else str(raw).strip()
    compatible_selected = any(proposed.get(key, "").strip().lower() == "openai_compatible"
                              for key in ("BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER"))
    if "BOAT_CHAT_BASE_URL" in updates and proposed.get("BOAT_CHAT_BASE_URL") and not compatible_selected:
        try:
            _strict_provider_url(proposed["BOAT_CHAT_BASE_URL"], "Compatible API base address")
        except ValueError as exc:
            problems["BOAT_CHAT_BASE_URL"] = str(exc)
    if ("BOAT_CHAT_BASE_URL" in updates and old.get("BOAT_CHAT_BASE_URL", "") != proposed.get("BOAT_CHAT_BASE_URL", "") and
            old.get("BOAT_CHAT_API_KEY", "").strip()):
        supplied = updates.get("BOAT_CHAT_API_KEY", "")
        if supplied is not None and (not isinstance(supplied, str) or not supplied.strip()):
            problems["BOAT_CHAT_API_KEY"] = "Enter a new credential when changing provider destination, or clear it explicitly."
    for role, provider_key, model_key in (("primary", "BOAT_CHAT_PROVIDER", "BOAT_CHAT_MODEL"), ("fallback", "BOAT_CHAT_FALLBACK_PROVIDER", "BOAT_CHAT_FALLBACK_MODEL")):
        provider = proposed.get(provider_key, "").strip().lower()
        if provider != "openai_compatible":
            continue
        relevant = {provider_key, model_key, "BOAT_CHAT_BASE_URL", "BOAT_CHAT_API_KEY"}
        if not PROVIDER_EDIT_KEYS.intersection(updates) & relevant:
            continue
        if not proposed.get(model_key, "").strip():
            problems[model_key] = f"Choose a model for the {role} provider."
        if not proposed.get("BOAT_CHAT_API_KEY", "").strip() and updates.get("BOAT_CHAT_API_KEY", "__missing__") is not None:
            problems["BOAT_CHAT_API_KEY"] = f"Enter the {role} provider credential."
        if not proposed.get("BOAT_CHAT_BASE_URL", "").strip():
            problems["BOAT_CHAT_BASE_URL"] = "Enter the compatible API address."
        else:
            try:
                _strict_provider_url(proposed["BOAT_CHAT_BASE_URL"], "Compatible API base address")
            except ValueError as exc:
                problems["BOAT_CHAT_BASE_URL"] = str(exc)


def chat_override_path(vessel: dict[str, str] | None = None) -> Path | None:
    """Boat Chat Settings-page override file (BOAT_CHAT_ENV), if locatable."""
    explicit = os.environ.get("BOAT_CHAT_ENV")
    if explicit:
        return Path(explicit)
    data = (vessel if vessel is not None else parse_env(VESSEL_ENV)).get("VESSELSTACK_DATA", "")
    return Path(data) / "boat-chat" / "boat-chat.env" if data else None


def chat_overrides(vessel: dict[str, str] | None = None) -> set[str]:
    path = chat_override_path(vessel)
    if not path:
        return set()
    try:
        return set(parse_env_text(_read_nofollow(path)[0]))
    except OSError:
        return set()


def _read_nofollow(path: Path) -> tuple[str, os.stat_result]:
    """Read a regular file without following a final symlink; return text and fstat."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)  # a FIFO here must not hang
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"{path} is not a regular file")
        with os.fdopen(fd, "r", closefd=False) as handle:
            return handle.read(), info
    finally:
        os.close(fd)


def replace_in_service_dir(path: Path, content: str) -> None:
    """Atomically replace a file in a directory the service user can write.

    The panel may run as root while the directory belongs to the service user, so
    nothing here may follow a path the service user could have swapped for a
    symlink: refuse symlinks, use an O_EXCL random temporary name, and apply
    mode/ownership through the open descriptor rather than by path.
    """
    if stat.S_ISLNK(os.lstat(path).st_mode):
        raise OSError(f"Refusing to rewrite symlink {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)  # a FIFO here must not hang
    try:
        info = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"{path} is not a regular file")
    temp_fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        try:
            with os.fdopen(temp_fd, "w", closefd=False) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(temp_fd)
            os.fchmod(temp_fd, stat.S_IMODE(info.st_mode))
            try:
                os.fchown(temp_fd, info.st_uid, info.st_gid)
            except OSError:
                pass  # not running as root; ownership already matches the caller
        finally:
            os.close(temp_fd)
        if stat.S_ISLNK(os.lstat(temporary).st_mode):
            raise OSError(f"Refusing symlinked temporary file {temporary}")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def clear_chat_overrides(keys: set[str], vessel: dict[str, str]) -> None:
    """Drop keys saved here from the Settings-page override file.

    The override file wins over config/boat-chat.env, so without this a value
    saved in the Control Panel would be silently shadowed by a stale UI value.
    The file lives in the service-user-writable state directory, so it is never
    read or written through a symlink.
    """
    path = chat_override_path(vessel)
    if not path:
        return
    try:
        text, _ = _read_nofollow(path)
    except OSError:
        return  # absent, a symlink, or not a regular file: leave it alone
    stale = {key for key in keys if key in parse_env_text(text)}
    if not stale:
        return
    kept = []
    for line in text.splitlines():
        name = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and name in stale:
            continue
        kept.append(line)
    replace_in_service_dir(path, "\n".join(kept) + "\n")


def read_home_assistant_states(url: str, token: str) -> Any:
    """The Home Assistant entity list, read the way the equipment pages read it.

    ``configured_url`` accepts only an IP address or localhost, and the feed reader connects only to loopback, link-local
    or private networks and sends the token only there, as the Authorization header of a GET to /api/states."""
    return equipment_read_feed(equipment_configured_url(url), "/api/states", token, list, EQUIPMENT_HA_BODY)


def discovered_field_options(vessel: dict[str, str]) -> dict[str, dict[str, Any]]:
    """What this computer can offer for settings that were blank text boxes. Never raises; empty means today's behaviour."""
    try:
        return panel_discovery.discover_options(vessel, read_home_assistant_states)
    except Exception:
        return {}


# These five are edited on the Backups tab. They stay in FIELDS (the Backups tab saves them through the same
# validated /api/config path and reads them from the same values); the Settings form leaves them out.
BACKUP_TAB_KEYS = frozenset({"VESSELSTACK_BACKUP", "VESSELSTACK_BACKUP_SCHEDULE", "VESSELSTACK_BACKUP_TIME", "VESSELSTACK_BACKUP_KEEP", "VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK"})


# The "Connect your AI" page. Boat Chat runs the Test itself, so the proof comes from the process that answers questions.
AI_CATALOG = Path(__file__).resolve().parents[1] / "boat-chat/model_catalog.json"
AI_CATALOG_MAX_BYTES = 512 * 1024
AI_KEY_SETTINGS = {
    "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "xai": "XAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY", "vercel": "AI_GATEWAY_API_KEY", "openai_compatible": "BOAT_CHAT_API_KEY",
}
AI_TAB_KEYS = frozenset({"BOAT_CHAT_AGENT_TOOLS"})
AI_TEST_TIMEOUT = 75  # Boat Chat gives its own test 60 seconds; wait longer so its answer is the one shown.
AI_TEST_MAX_RESPONSE = 64 * 1024
AI_TEST_PER_MINUTE = 6
AI_TEST_LOCK = threading.Lock()
AI_TEST_TIMES: list[float] = []
AI_PANEL_MESSAGES = {
    "unreachable": "The Control Panel could not reach Boat Chat. Check on Home that Boat Chat is running, then test again. Nothing was saved.",
    "timeout": "Boat Chat did not answer in time. Test again. Nothing was saved.",
    "older": "This Boat Chat is older than the Control Panel and cannot run the test. Update VesselStack, or restart Boat Chat after an update. Nothing was saved.",
    "busy": "Boat Chat is busy with other questions. Wait a moment, then test again.",
    "not_allowed": "Boat Chat did not accept the test from the Control Panel. Check the Boat Chat admin code in Settings, then restart Boat Chat. Nothing was saved.",
    "no_admin_code": "Set a Boat Chat admin code in Settings and restart Boat Chat: it listens on a network address, so without one it cannot accept a test. Nothing was saved.",
    "failed": "Boat Chat could not run the test. Check on Home that Boat Chat is running, then test again. Nothing was saved.",
}


def ai_catalog() -> dict[str, Any]:
    """The model list and prices, or an empty one when the file is a link, oversized or not the expected shape."""
    empty: dict[str, Any] = {"schema_version": 1, "prices_as_of": "", "gateways": {}, "models": []}
    try:
        fd = os.open(AI_CATALOG, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return empty
            raw = handle.read(AI_CATALOG_MAX_BYTES + 1)
        if len(raw) > AI_CATALOG_MAX_BYTES:
            return empty
        data = json.loads(raw.decode("utf-8"))
        valid = (data["schema_version"] == 1
                 and isinstance(data["gateways"], dict)
                 and all(isinstance(item, dict) for item in data["gateways"].values())
                 and isinstance(data["models"], list)
                 and all(isinstance(item, dict) and isinstance(item.get("gateway"), str)
                         and isinstance(item.get("id"), str) for item in data["models"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return empty
    return data if valid else empty


def ai_effective_settings() -> dict[str, str]:
    """What Boat Chat will use: its Settings page file wins over config/boat-chat.env."""
    chat = parse_env(CHAT_ENV)
    try:
        return _provider_effective(chat, parse_env(VESSEL_ENV))
    except ValueError:
        return chat


def ai_page_state() -> dict[str, Any]:
    values = ai_effective_settings()
    tools = values.get("BOAT_CHAT_AGENT_TOOLS", "").strip().lower()
    current = agent_destination_of(values)
    provider = values.get("BOAT_CHAT_PROVIDER", "")
    # Ollama needs no key and a compatible service may not. Vercel also accepts its own sign-in token.
    needed = [] if provider == "openai_compatible" else [AI_KEY_SETTINGS.get(provider, "")]
    if provider == "vercel":
        needed.append("VERCEL_OIDC_TOKEN")
    return {
        "paused": agent_lookups_on(values) and bool(current) and values.get(AGENT_DESTINATION_KEY, "").strip() != current,
        "catalog": ai_catalog(),
        "tools": tools if tools in {"read", "propose"} else "off",
        "keys_set": {gateway: bool(values.get(key, "").strip()) for gateway, key in AI_KEY_SETTINGS.items()},
        "provider": provider,
        "key_missing": any(needed) and not any(values.get(key, "").strip() for key in needed),
        "model": values.get("BOAT_CHAT_MODEL", ""),
        "base_url": values.get("BOAT_CHAT_BASE_URL", ""),
        "ollama_address": values.get("OLLAMA_HOST", ""),
    }


def agent_lookups(action: str) -> tuple[bool, str]:
    """After changes go on or off, let Boat Chat propose or only read.  Lookups that are off, or not agreed
    for the service now saved, are left alone: turning changes on must not agree to sending data."""
    state = ai_page_state()
    wanted = {"enable": ("read", "propose"), "disable": ("propose", "read")}[action]
    if state["tools"] != wanted[0] or state["paused"]:
        missing = action == "enable" and (state["paused"] or state["tools"] == "off")
        return False, "Boat Chat cannot propose changes until boat lookups are on." if missing else ""
    try:
        update_configuration({"BOAT_CHAT_AGENT_TOOLS": wanted[1]})
    except Exception as exc:
        logging.getLogger(__name__).error("Boat lookups were not updated: exception=%s", type(exc).__name__)
        return False, "Boat Chat's setting was not changed. Try again from this page."
    return True, ""


def ai_test_request(payload: dict[str, Any]) -> dict[str, str]:
    """The body for Boat Chat's test, or ValueError with a message that never repeats what was typed."""
    gateway_id = payload.get("gateway")
    if not isinstance(gateway_id, str) or gateway_id not in {*ai_catalog()["gateways"], "ollama", "openai_compatible"}:
        raise ValueError("Choose an AI service from the list.")
    model = payload.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", model):
        raise ValueError("Enter the model ID exactly as the service shows it, without spaces.")
    request = {"provider": gateway_id, "model": model}
    key = payload.get("api_key")
    if key is not None and key != "":
        if not isinstance(key, str):
            raise ValueError("Paste the API key as one line of text.")
        key = re.sub(r"^bearer(?:\s+|$)", "", key.strip(), flags=re.IGNORECASE)
        if not key or len(key) > 512 or any(not "!" <= character <= "~" for character in key):
            raise ValueError("That does not look like an API key. Paste the key alone, with no spaces or line breaks.")
        request["api_key"] = key
    base_url = payload.get("base_url")
    if base_url is None:
        base_url = ""
    if not isinstance(base_url, str):
        raise ValueError("Enter the service address as text.")
    base_url = base_url.strip()
    if gateway_id != "openai_compatible":
        if base_url:
            raise ValueError("A service address applies only to another compatible service.")
        return request
    saved = ai_effective_settings().get("BOAT_CHAT_BASE_URL", "").strip()
    target = base_url or saved
    if not target:
        raise ValueError("Enter the service address.")
    _strict_provider_url(target, "Service address")
    if target != saved and "api_key" not in request:
        raise ValueError("Enter the key again for a new service address. A saved key is only tested against its saved address.")
    request["base_url"] = target
    return request


def ai_boat_chat_address() -> tuple[str, int]:
    endpoint = load_effective_chat_endpoint(ROOT, data=parse_env(VESSEL_ENV).get("VESSELSTACK_DATA"), env=os.environ)
    host = str(endpoint["host"])
    return ("127.0.0.1" if host in {"", "0.0.0.0"} else host), int(endpoint["port"])


def ai_forward_test(request: dict[str, str]) -> dict[str, Any]:
    """Ask Boat Chat to run the test. http.client uses no proxy and follows no redirect. Only known fields come back."""
    def failure(code: str) -> dict[str, Any]:
        return {"ok": False, "provider": request["provider"], "model": request["model"], "tools_worked": False,
                "answered": False, "price": None, "code": code, "message": AI_PANEL_MESSAGES[code]}

    vessel = parse_env(VESSEL_ENV)
    headers = {"Content-Type": "application/json"}
    for name, setting in (("X-Boat-Chat-Token", "BOAT_CHAT_SETTINGS_TOKEN"), ("X-Boat-Chat-Access-Token", "BOAT_CHAT_ACCESS_TOKEN")):
        code = effective_chat_token(setting, vessel)
        if code:
            headers[name] = code
    try:
        host, port = ai_boat_chat_address()
        connection = http.client.HTTPConnection(host, port, timeout=AI_TEST_TIMEOUT)
        try:
            connection.request("POST", "/api/agent/test", body=json.dumps(request).encode("utf-8"), headers=headers)
            response = connection.getresponse()
            status = response.status
            raw = response.read(AI_TEST_MAX_RESPONSE + 1)
        finally:
            connection.close()
    except (TimeoutError, socket.timeout):  # two different classes before Python 3.10
        return failure("timeout")
    except (OSError, ValueError, http.client.HTTPException):
        return failure("unreachable")
    if status == 403 and b'"no_admin_code"' in raw:
        return failure("no_admin_code")
    if status != 200:
        return failure({404: "older", 429: "busy", 401: "not_allowed", 403: "not_allowed"}.get(status, "failed"))
    try:
        data = json.loads(raw.decode("utf-8")) if len(raw) <= AI_TEST_MAX_RESPONSE else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        return failure("failed")
    secrets_held = [item for item in (request.get("api_key"),
                                      ai_effective_settings().get(AI_KEY_SETTINGS.get(request["provider"], ""), "").strip()) if item]

    def text(value: Any, limit: int) -> str:
        if not isinstance(value, str) or any(secret in value for secret in secrets_held):
            return ""
        return value[:limit]

    code = text(data.get("code"), 32)
    price = data.get("price")
    result = {
        "ok": data["ok"], "provider": request["provider"], "model": request["model"],
        "tools_worked": data.get("tools_worked") is True, "answered": data.get("answered") is True,
        "price": ({str(key)[:40]: text(value, 200) if isinstance(value, str) else value
                   for key, value in list(price.items())[:12] if value is None or isinstance(value, (str, bool, int, float))}
                  if isinstance(price, dict) else None),
        "code": code if re.fullmatch(r"[a-z_]*", code) else "",
        "message": text(data.get("message"), 400),
    }
    if not result["message"]:
        result["message"] = "Boat Chat reported success." if result["ok"] else AI_PANEL_MESSAGES["failed"]
    return result


def public_configuration() -> dict[str, Any]:
    vessel = parse_env(VESSEL_ENV)
    chat = parse_env(CHAT_ENV)
    panel = parse_env(PANEL_ENV)
    result: dict[str, Any] = {}
    for spec in FIELDS:
        source = chat if spec["source"] == "chat" else vessel
        value = source.get(spec["key"], "")
        if spec["key"] == "VESSELSTACK_BACKUP_TIME" and not value:
            value = "03:30"
        if spec["key"] == "BOAT_UNITS" and value.strip().lower() == "nautical":
            value = "metric"  # legacy value from older setup wizards: show Metric, not an unknown choice
        if spec["section"] == SEC_HOMEPAGE and value not in spec["choices"]:
            value = CONFIG_SETTINGS[spec["key"]].default
        if spec["key"] in {"CONTROL_PANEL_HOST", "CONTROL_PANEL_PORT"}:
            value = panel.get(spec["key"], value)
        result[spec["key"]] = {"configured": bool(value)} if spec["kind"] == "secret" else value
    overridden = chat_overrides(vessel)
    ha_ui_http = _component_versions.homeassistant_uses_ui_http(vessel.get("HOMEASSISTANT_VERSION", ""))
    fields = []
    discovered = discovered_field_options(vessel)
    for spec in FIELDS:
        spec = dict(spec)
        if spec["key"] in BACKUP_TAB_KEYS:
            spec["on_tab"] = "backups"
        elif spec["key"] in AI_TAB_KEYS:
            spec["on_tab"] = "ai"
        patch = discovered.get(spec["key"])
        if patch:
            if "options" in patch:
                spec["options"] = list(patch["options"])
            have = {item["value"] for item in spec["options"]}
            spec["options"] = list(spec["options"]) + [item for item in patch.get("append", []) if item["value"] not in have]
            for extra in ("control", "options_note", "options_pending"):
                if patch.get(extra):
                    spec[extra] = patch[extra]
        if ha_ui_http and spec["key"] == "HOMEASSISTANT_BIND_ADDRESS":
            spec["read_only"] = True
            spec["description"] = "Home Assistant 2026.8+ manages its actual web listener. Change and verify the address in Home Assistant, not here."
        if spec["source"] == "chat" and spec["key"] in overridden:
            spec["description"] = (spec["description"] + " " if spec["description"] else "") + (
                "Overridden by the Boat Chat Settings page; the value shown here is not in effect. "
                "Saving this field replaces the override."
            )
        fields.append(spec)
    return {"sections": SECTIONS, "fields": fields, "values": result, "overridden": sorted(overridden & {s["key"] for s in FIELDS if s["source"] == "chat"}), "ai": ai_page_state()}


EQUIPMENT_SYNC_TIMEOUT = 12


def sync_equipment_dashboard(slot) -> bool:
    """Refresh the Homepage cache. The child inherits the lifecycle lock descriptor, so it runs in its own session and, past the
    deadline, its whole process group is killed: a grandchild that outlived the timeout would keep the lock held."""
    kwargs = {"env": slot.child_env(child_environment()), "pass_fds": slot.pass_fds()} if isinstance(slot, LifecycleSlot) else {"env": child_environment()}
    try:
        process = subprocess.Popen([str(CTL), "homepage", "sync", "--strict-cache"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True, **kwargs)
    except OSError:
        return False
    try:
        return process.wait(timeout=EQUIPMENT_SYNC_TIMEOUT) == 0
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        return False


def take_lifecycle_slot():
    if not LIFECYCLE_LOCK.acquire(blocking=False):
        raise ValueError("Another operation is already running")
    browser_fd = None
    shared = None
    try:
        browser_fd = acquire_slot(ROOT)
        shared = LifecycleLock(ROOT, os.environ.get("VESSELSTACK_SYSTEM_ROOT", ""))
        shared.acquire()
        return LifecycleSlot(browser_fd, shared)
    except Exception:
        if shared is not None:
            shared.release()
        if browser_fd is not None:
            release_slot(browser_fd)
        LIFECYCLE_LOCK.release()
        raise


def release_lifecycle_slot(slot_fd) -> None:
    try:
        if isinstance(slot_fd, LifecycleSlot):
            try:
                # Release the shared lock first.  Detached browser-update workers
                # wait on the browser fd and then immediately acquire this lock;
                # reversing the order avoids waking one before the parent has
                # actually released the shared lifecycle reservation.
                slot_fd.shared.release()
            finally:
                release_slot(slot_fd.browser_fd)
        else:
            release_slot(slot_fd)
    finally:
        LIFECYCLE_LOCK.release()


def status_system_facts() -> dict[str, Any]:
    """The part of /api/status that runs commands and reads folders; see STATUS_CACHE."""
    return {"components": component_status(), "backup": backup_status(parse_env(VESSEL_ENV))}


def read_boat_status() -> dict[str, Any]:
    """Ask Boat Chat, with the access token it enforces, and map the answer. Never raises."""
    try:
        vessel = parse_env(VESSEL_ENV)
        endpoint = load_effective_chat_endpoint(ROOT, data=vessel.get("VESSELSTACK_DATA"), env=os.environ)
        token = effective_chat_token("BOAT_CHAT_ACCESS_TOKEN", vessel)
        payload, failure = boat_status.fetch(endpoint["host"], endpoint["port"], token)
        if failure == "unreachable":
            _code, enabled = command_output(["systemctl", "is-enabled", SYSTEMD_COMPONENTS["boat-chat"]], timeout=2)
            if enabled in {"disabled", "masked"}:
                failure = "disabled"
        if failure:
            answer = boat_status.unavailable(failure)
        else:
            private = [token, panel_settings().get("CONTROL_PANEL_TOKEN", "")]
            private += [vessel.get(key, "") for key in ("BOAT_NAME", "BOAT_MMSI", "BOAT_CALLSIGN")]
            answer = boat_status.map_status(payload, private)
    except Exception as exc:  # the home screen needs an answer, and the detail may name private paths or values
        logging.getLogger(__name__).warning("Boat status check failed: %s", type(exc).__name__)
        answer = boat_status.unavailable("invalid")
    return {**answer, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def port_review(payload: dict[str, Any], resolve: bool) -> dict[str, Any]:
    """Only accept a specific, still-current recommendation under the settings lock."""
    app = payload.get("app", "")
    if not isinstance(app, str):
        raise ValueError("Choose an app to check.")
    if app and app not in _component_versions.BY_ID:
        apps_catalog_module.validate_action(app, "add")

    def conflicts():
        settings = {entry.key: entry.value for entry in env_file.load(VESSEL_ENV)}
        # Never send host addresses, process details or container metadata to the browser.
        fields = ("service", "label", "key", "port", "kind", "suggested")
        return [{**{k: item[k] for k in fields}, "recovery": port_plan.recovery_metadata(item["service"], item["kind"])}
                for item in port_plan.check(settings, ROOT, app)]

    if not resolve:
        return {"conflicts": conflicts()}
    key, port, suggested = (payload.get(k) for k in ("key", "port", "suggested"))
    if (not isinstance(key, str) or type(port) is not int or type(suggested) is not int
            or FIELD_BY_KEY.get(key, {}).get("kind") != "port"):
        raise ValueError("Choose a suggested port.")
    slot = take_lifecycle_slot()
    try:
        if not any(item["key"] == key and item["port"] == port and item["suggested"] == suggested
                   and item["kind"] in {"busy", "configured"} for item in conflicts()):
            raise ValueError("The port check changed. Check again before saving.")
        _update_configuration({key: str(suggested)})
        return {"conflicts": conflicts(), "configuration": public_configuration()}
    finally:
        release_lifecycle_slot(slot)


def lowers_backup_keep(updates: dict[str, Any]) -> bool:
    """A smaller number deletes more at the next backup. A missing or blank number means 2."""
    key = "VESSELSTACK_BACKUP_KEEP"
    if key not in updates:
        return False
    spec = FIELD_BY_KEY[key]
    try:
        new = validate_value(spec, updates[key])
    except ValueError:
        return False  # saving refuses it
    try:
        stored = validate_value(spec, parse_env(VESSEL_ENV).get(key) or "2")
    except ValueError:
        return True  # an invalid stored number deletes nothing, so replacing it can only delete more
    return int(new) < int(stored)


def raise_lookups(level: str) -> None:
    """For `vesselstackctl agent-mcp enable --with-lookups`, which holds the lifecycle lock: Boat lookups through
    the normal settings path, without agreeing to send data for any AI service."""
    if level not in ("read", "propose"):
        raise ValueError("level must be read or propose")
    _update_configuration({"BOAT_CHAT_AGENT_TOOLS": level}, agree=False)


def update_configuration(updates: dict[str, Any], notes: list[str] | None = None) -> str:
    slot_fd = take_lifecycle_slot()
    try:
        return _update_configuration(updates, notes)
    finally:
        invalidate_status_caches()
        release_lifecycle_slot(slot_fd)


MIN_CHAT_ACCESS_TOKEN = 16


def _update_configuration(updates: dict[str, Any], notes: list[str] | None = None, *, agree: bool = True) -> str:
    saved_chat_keys: set[str] = set()
    vessel = parse_env(VESSEL_ENV)
    previous_ha_bind = vessel.get("HOMEASSISTANT_BIND_ADDRESS", "0.0.0.0")
    chat = parse_env(CHAT_ENV)
    access_before = effective_chat_token("BOAT_CHAT_ACCESS_TOKEN", vessel)
    panel = parse_env(PANEL_ENV)
    problems: dict[str, str] = {}
    provider_before = _provider_effective(chat, vessel) if PROVIDER_EDIT_KEYS.intersection(updates) else None
    # The destination is worked out here. A client can only ask to agree to it, never say what it is.
    updates = dict(updates)
    agreed = updates.pop(AGENT_DESTINATION_KEY, None) == "confirm"
    for key, raw in updates.items():
        spec = FIELD_BY_KEY.get(key)
        if not spec:
            raise ValueError(f"Unsupported setting: {key}")
        if spec["read_only"] and spec["kind"] == "secret" and raw == "":
            continue  # a blank secret means "keep the stored value"
        if spec["read_only"]:
            raise ValueError(f"{spec['label']} is read-only in the Control Panel")
        if spec["kind"] == "secret" and str(raw or "") == "":
            if raw is not None:
                continue
            value = ""
        else:
            try:
                value = validate_value(spec, raw)
            except ValueError as exc:
                problems[key] = str(exc)
                continue
        # Only a new value is held to the minimum: an older, shorter token keeps working and saves unchanged.
        if (key == "BOAT_CHAT_ACCESS_TOKEN" and raw is not None and len(value) < MIN_CHAT_ACCESS_TOKEN
                and value != access_before):
            problems[key] = f"Use at least {MIN_CHAT_ACCESS_TOKEN} characters for a new Boat Chat access token."
            continue
        if vessel.get("SECURE_APP_ACCESS") == "true" and key in {
                "CONTROL_PANEL_HOST", "VESSELSTACK_WEB_BIND_ADDRESS", "HOMEASSISTANT_BIND_ADDRESS",
                "BOAT_CHAT_HOST", "NODERED_BIND_ADDRESS", "VESSELSTACK_DATA_BIND_ADDRESS"} and value != "127.0.0.1":
            problems[key] = "Secure app access keeps this address on the boat computer. Use 127.0.0.1."
            continue
        target = chat if spec["source"] == "chat" else vessel
        target[key] = value
        if spec["source"] == "chat":
            saved_chat_keys.add(key)
        if key in {"CONTROL_PANEL_HOST", "CONTROL_PANEL_PORT"}:
            panel[key] = value
    validate_provider_updates(updates, vessel, chat, problems, effective_before=provider_before)
    if agreed or "BOAT_CHAT_AGENT_TOOLS" in updates:
        before = provider_before if provider_before is not None else _provider_effective(parse_env(CHAT_ENV), vessel)
        after = {**before, **{key: chat[key] for key in saved_chat_keys}}
        if not agent_lookups_on(after):
            destination = ""
        elif agreed or not agent_lookups_on(before):
            destination = agent_destination_of(after) if agree else ""
        else:
            destination = None
        if destination is not None:
            chat[AGENT_DESTINATION_KEY] = destination
            saved_chat_keys.add(AGENT_DESTINATION_KEY)
    if ("HOMEASSISTANT_BIND_ADDRESS" in updates
            and vessel.get("HOMEASSISTANT_BIND_ADDRESS", "0.0.0.0") != previous_ha_bind
            and _component_versions.homeassistant_uses_ui_http(vessel.get("HOMEASSISTANT_VERSION", ""))):
        problems["HOMEASSISTANT_BIND_ADDRESS"] = "Change and verify the web listener in Home Assistant 2026.8 or later."
    if problems:
        raise FieldErrors(problems)
    if vessel.get("DISPLAYS_ENABLE", "false") == "true":
        bridge_user = vessel.get("DISPLAYS_BRIDGE_MQTT_USERNAME") or DEFAULT_BRIDGE_MQTT_USERNAME
        if bridge_user == vessel.get("MQTT_USERNAME", ""):
            raise FieldErrors({"DISPLAYS_BRIDGE_MQTT_USERNAME": "Displays bridge MQTT username must differ from the MQTT username"})
    paths = [VESSEL_ENV, CHAT_ENV, PANEL_ENV]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{time.time_ns() % 1_000_000_000:09d}"
    backup = CONFIG_BACKUP_ROOT / stamp
    backup.mkdir(parents=True, mode=0o700)
    originals: dict[Path, Path | None] = {}
    for path in paths:
        snapshot = backup / path.name
        if path.is_file():
            shutil.copy2(path, snapshot)
            os.chmod(snapshot, 0o600)
            originals[path] = snapshot
        else:
            originals[path] = None
    try:
        write_env(VESSEL_ENV, vessel, [item["key"] for item in FIELDS if item["source"] == "vessel"])
        write_env(CHAT_ENV, chat, [item["key"] for item in FIELDS if item["source"] == "chat"])
        uid = vessel.get("VESSELSTACK_UID", "")
        gid = vessel.get("VESSELSTACK_GID", "")
        if uid.isdigit() and gid.isdigit():
            os.chown(CHAT_ENV, int(uid), int(gid))
        if panel:
            write_env(PANEL_ENV, panel, ["CONTROL_PANEL_HOST", "CONTROL_PANEL_PORT", "CONTROL_PANEL_TOKEN"])
    except Exception:
        for path, snapshot in originals.items():
            if snapshot is None:
                path.unlink(missing_ok=True)
            else:
                shutil.copy2(snapshot, path)
        raise
    clear_chat_overrides(saved_chat_keys, vessel)
    panel_first_run.forget_cache()  # a changed Signal K address or token must not be answered from the old result
    if {"HOME_ASSISTANT_URL", "HOME_ASSISTANT_TOKEN"}.intersection(updates):
        panel_discovery.clear_cache()  # entities for the old address and token pair are not kept
    if "BOAT_CHAT_ACCESS_TOKEN" in saved_chat_keys and effective_chat_token("BOAT_CHAT_ACCESS_TOKEN", vessel) != access_before:
        # Rotating the access code signs out every Boat Chat device and drops waiting pairing links.
        revoked = revoke_chat_devices(notes)
        if notes is not None and revoked:
            notes.append(f"Boat Chat access code changed: {revoked} signed-in device(s) were signed out.")
    return str(backup)


def nodered_prepared(settings: dict[str, str] | None = None) -> bool:
    """Node-RED may start only when enabled AND the installer rendered nodered.env and the root-owned settings.js."""
    settings = parse_env(VESSEL_ENV) if settings is None else settings
    if settings.get("NODERED_ENABLE", "false") != "true":
        return False
    try:
        return (ROOT / "config" / "nodered.env").stat().st_size > 0 and (ROOT / "config" / "node-red" / "settings.js").is_file()
    except OSError:
        return False


def compose_base() -> list[str]:
    # The nodered profile is added only when prepared: its env_file is required, and an unprepared profile
    # would make every other compose command fail.
    profiles = ["--profile", "signalk", "--profile", "ais", "--profile", "metrics"]
    if nodered_prepared():
        profiles += ["--profile", "nodered"]
    files = ["-f", str(ROOT / "compose.yml")]
    # The installer keeps the MQTT TLS override only while TLS is enabled; without it a recreated
    # mosquitto would silently drop the TLS listener's published port.
    tls_override = ROOT / "compose.mqtt-tls.yml"
    if tls_override.is_file():
        files += ["-f", str(tls_override)]
    # Likewise the Home Assistant Bluetooth override: without it a recreated homeassistant loses /run/dbus.
    bluetooth_override = ROOT / "compose.homeassistant-bluetooth.yml"
    if bluetooth_override.is_file():
        files += ["-f", str(bluetooth_override)]
    # And the recovery override (NET_ADMIN/NET_RAW): without it a recreated homeassistant loses the capabilities.
    recovery_override = ROOT / "compose.homeassistant-bluetooth-recovery.yml"
    if recovery_override.is_file():
        files += ["-f", str(recovery_override)]
    signalk_override = ROOT / "compose.signalk-bluetooth.yml"
    if signalk_override.is_file():
        files += ["-f", str(signalk_override)]
    return ["docker", "compose", *profiles, "--env-file", str(VESSEL_ENV), *files]


def component_command(component: str, verb: str, version: Any = None, confirmed: Any = None) -> list[str]:
    if verb == "update":
        comp = _component_versions.BY_ID.get(component)
        if comp is None or component not in COMPOSE_COMPONENTS:
            raise ValueError("This system does not have a VesselStack-managed container update.")
        if confirmed is not True or not isinstance(version, str):
            raise ValueError("Confirm the exact version and the backup before applying this update.")
        settings = parse_env(VESSEL_ENV)
        _component_versions.update_target(component, settings.get(comp.setting, ""), version)
        # The controller rechecks the selection, backup, and running state under the lifecycle lock.
        return [str(CTL), "component", "update", component, version, "--yes"]
    if verb in {"add", "remove"}:
        if component not in CORE_COMPONENTS:
            raise ValueError("Unknown core component")
        return [str(CTL), "component", verb, component]
    if verb not in {"start", "stop", "restart"}:
        raise ValueError("Unsupported component action")
    if component in COMPOSE_COMPONENTS:
        settings = parse_env(VESSEL_ENV)
        if component in CORE_COMPONENTS and component in disabled_components(settings) and verb in {"start", "restart"}:
            raise ValueError("Component is disabled by configuration")
        if component == "signalk" and settings.get("SIGNALK_MODE", "existing") != "docker":
            raise ValueError("VesselStack is not set to run Signal K in Docker. Check Signal K mode in Settings.")
        if component == "ais-catcher" and settings.get("AIS_ENABLE", "false") != "true":
            raise ValueError("AIS-catcher is disabled by configuration")
        if component == "nodered" and settings.get("NODERED_ENABLE", "false") != "true" and verb in {"start", "restart"}:
            raise ValueError("Node-RED is disabled by configuration")
        if component == "nodered" and verb in {"start", "restart"} and not nodered_prepared(settings):
            raise ValueError("Node-RED is not prepared (missing config/nodered.env or config/node-red/settings.js); run Save and apply or rerun the installer")
        if component == "node-exporter" and settings.get("NODE_EXPORTER_ENABLE", "false") != "true" and verb in {"start", "restart"}:
            raise ValueError("node-exporter is disabled by configuration")
        service = COMPOSE_COMPONENTS[component]
        if verb == "start":
            return compose_base() + ["up", "-d", service]
        return compose_base() + [verb, service]
    if component in SYSTEMD_COMPONENTS:
        if component == "control-panel":
            raise ValueError("To restart the Control Panel, open Repair and choose Restart Control Panel.")
        settings = parse_env(VESSEL_ENV)
        enabled = {
            "telegram": settings.get("TELEGRAM_ENABLE", "false") == "true",
            "alerts": settings.get("ALERTS_ENABLE", "false") == "true",
            "telemetry-indexer": settings.get("TELEMETRY_INDEXER_ENABLE", "true") == "true",
            "telemetry-sample": settings.get("TELEMETRY_INDEXER_ENABLE", "true") == "true",
            "signalk-native": settings.get("SIGNALK_MODE") == "native",
            "socketcan": settings.get("SOCKETCAN_ENABLE", "false") == "true",
            "firewall": settings.get("VESSELSTACK_FIREWALL_ENABLE", "false") == "true",
            "displays-bridge": settings.get("DISPLAYS_ENABLE", "false") == "true",
        }
        if component in enabled and not enabled[component] and not (component == "alerts" and verb == "stop"):
            raise ValueError(f"{component} is disabled by configuration")
        return ["systemctl", verb, SYSTEMD_COMPONENTS[component]]
    raise ValueError("Unknown component")


def write_service_steps(component: str, verb: str, action: str, checked: bool = False) -> list[Any]:
    """Around Start, Stop and Restart of Home Assistant: the running write service is stopped first, which
    switches its heaters off while Home Assistant still answers, and started again afterwards.

    Stop and Restart also hold when a heater is not confirmed off (see browser_updates.heater_check_steps)."""
    if component != "homeassistant" or verb not in {"start", "stop", "restart"}:
        return []
    active = write_service_active(command_output)
    if action == "stop" and verb != "start":
        return heater_check_steps(str(CTL), active, checked, system_root_path())
    if not active:
        return []
    if action == "start":  # looked at when the action is over: a service that is turned off is never started
        return [lambda succeeded: ["systemctl", "start", AGENT_UNIT] if write_service_enabled(command_output) else None]
    return [["systemctl", action, AGENT_UNIT]]


def heater_hold_hooks(checked: bool, mounts: Any = None, stays_stopped: bool = False) -> dict[str, Any]:
    """The same hold for Stop all, Restart all and updates, as OperationStore.start's `before` and `after`.

    Afterwards the write service runs again if it ran before and is still turned on, except after a Stop all
    that succeeded. `mounts` are the steps that come first."""
    ran: list[bool] = []

    def before() -> list[list[str]]:
        ran.append(write_service_active(command_output))
        return [*(mounts() if mounts else []), *heater_check_steps(str(CTL), ran[0], checked, system_root_path())]

    def start_again(succeeded: bool) -> list[str] | None:
        if (succeeded and stays_stopped) or not write_service_enabled(command_output):
            return None
        return ["systemctl", "start", AGENT_UNIT]

    return {"before": before, "after": lambda: [start_again] if ran[0] else []}


def verify_release_path(path: Path) -> None:
    stat = path.lstat()
    if stat.st_uid not in {0, os.geteuid()} or stat.st_mode & 0o022:
        raise ValueError("Reviewed release paths must be root/panel-owner controlled and not group/world writable")


def verify_release_tree(release: Path) -> None:
    """Reject any symlink, foreign owner or group/world-writable entry in the release.

    install.sh runs as root and executes/copies scripts/, boat-chat/, templates/
    and systemd/, so the whole tree must be tamper-resistant, not just its top.
    """
    for directory, subdirectories, filenames in os.walk(release, followlinks=False):
        for name in [*subdirectories, *filenames]:
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError("Reviewed release must not contain symbolic links")
            verify_release_path(path)


def action_command(action: str, parameters: dict[str, Any], backup_choice: dict[str, str] | None = None) -> list[str]:
    if action in {"preflight", "apply", "install"}:
        if not INSTALLER.is_file():
            raise ValueError(f"Bundled installer not found at {INSTALLER}")
        command = [str(INSTALLER), "--config", str(VESSEL_ENV)]
        if action == "preflight":
            command.append("--dry-run")
        elif action in {"apply", "install"}:
            command.append("--start")
        return command
    # The backup made just before a restore prunes nothing: it could remove the copy about to be restored.
    keep_older = ["--no-prune"] if action == "backup" and parameters.get("keep_older") is True else []
    if action == "backup" and backup_choice:
        if backup_choice["mode"] == "system_disk_once":
            return [str(CTL), "backup", "--system-disk-once", *keep_older]
        if backup_choice["mode"] in {"mount_fstab", "mount_drive"}:
            return [str(CTL), "backup", "--require-mounted", *keep_older]
        raise ValueError("Choose a drive or cancel the backup.")
    if action in {"start", "stop", "restart", "backup"}:
        return [str(CTL), action, *keep_older]
    if action == "bootstrap-history":
        return [str(ROOT / "installer/scripts/bootstrap-influx.sh"), str(VESSEL_ENV)]
    if action == "update":
        source = Path(str(parameters.get("source_directory", ""))).expanduser()
        if not source.is_absolute():
            raise ValueError("Update source must be an absolute reviewed VesselStack release directory")
        try:
            reviewed_root = REVIEWED_RELEASE_ROOT.resolve(strict=True)
            resolved = source.resolve(strict=True)
            resolved.relative_to(reviewed_root)
        except (FileNotFoundError, ValueError) as exc:
            raise ValueError(f"Update source must be inside {REVIEWED_RELEASE_ROOT}") from exc
        if source.is_symlink() or not (resolved / "install.sh").is_file() or not (resolved / "VERSION").is_file():
            raise ValueError("Reviewed release must contain regular install.sh and VERSION files")
        for candidate in (reviewed_root, resolved):
            verify_release_path(candidate)
        verify_release_tree(resolved)
        command = [str(CTL), "update", str(resolved)]
        # backup_choice only ever comes from request_backup_choice(), never straight from the request body.
        if backup_choice and backup_choice.get("mode") in {"system_disk_once", "skip"}:
            # The reviewed folder comes first (older controllers read only the first argument).
            command.append("--backup-choice=" + backup_choice["mode"].replace("_", "-"))
        return command
    raise ValueError("Unsupported action")


_CHILD_ENV_KEEP = ("PATH", "HOME", "LANG", "TERM")
_CHILD_ENV_FROM_PANEL = ("VESSELSTACK_SYSTEM_ROOT",)
# Never VesselStack settings; children need them on proxied, non-default-Docker or custom-CA hosts.
_CHILD_ENV_HOST = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
                   "DOCKER_HOST", "DOCKER_CONFIG", "SSL_CERT_FILE", "SSL_CERT_DIR", "TZ")


def child_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for every lifecycle, compose and display child: a minimal allow-list, never os.environ.

    The panel holds every setting it was started with (EnvironmentFile=), and Docker Compose lets an exported
    variable win over --env-file, so an inherited stale value would override what the panel just saved. Children
    read vesselstack.env themselves; they get only PATH, HOME, LANG, LC_*, TERM, the proxy, Docker-host,
    CA-bundle and TZ variables (never settings), the panel's own root and settings-file paths, and the hand-off variables the caller names in ``extra``."""
    environment = {k: v for k, v in os.environ.items() if k in _CHILD_ENV_KEEP or k.startswith("LC_") or k in _CHILD_ENV_FROM_PANEL or k in _CHILD_ENV_HOST}
    environment["VESSELSTACK_ROOT"] = str(ROOT)
    environment["VESSELSTACK_ENV"] = str(VESSEL_ENV)
    environment.update(extra or {})
    return environment


def command_output(command: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False, env=child_environment())
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


COMPONENT_MANAGER_ERROR = "VesselStack could not check this system. Try again, or restart the boat computer if it keeps happening."
COMPONENT_MISSING_ERROR = "This system is not installed."
COMPONENT_PROBLEM_ERROR = "This system has a problem. Open Repair for the details."
_SAFE_COMPONENT_DETAILS = {"failed", COMPONENT_MANAGER_ERROR, COMPONENT_MISSING_ERROR, COMPONENT_PROBLEM_ERROR}
_SAFE_COMPONENT_STATES = RUNNING_STATES | {"paused", "exited", "inactive", "dead", "stopped", "failed", "unknown"}


def _systemd_result(code: int, output: str) -> tuple[str, str | None]:
    """Turn systemctl output into a safe state and allowlisted UI diagnostic."""
    raw = str(output or "").strip()
    lowered = raw.lower()
    if code == 127 or "failed to connect to bus" in lowered or "system has not been booted" in lowered or "timed out" in lowered or "no such file or directory" in lowered and "systemctl" in lowered:
        logging.getLogger(__name__).warning("systemctl unavailable: code=%s output=%r", code, raw)
        return "unknown", COMPONENT_MANAGER_ERROR
    if code == 4 or "not-found" in lowered or "could not be found" in lowered:
        logging.getLogger(__name__).warning("systemd unit missing: code=%s output=%r", code, raw)
        return "unknown", COMPONENT_MISSING_ERROR
    if code != 0 and raw and raw not in _SAFE_COMPONENT_STATES:
        logging.getLogger(__name__).warning("systemctl status error: code=%s output=%r", code, raw)
        return "unknown", COMPONENT_PROBLEM_ERROR
    return raw or ("active" if code == 0 else "inactive"), None


# --- Displays tab (read-only): the fixed `vesselstackctl display ... --json` calls -------------------

# Copy of displays/schema.py DISPLAY_ID (a test keeps them equal); only a validated id reaches argv.
DISPLAY_ID_RE = re.compile(r"^[a-z]([a-z0-9-]{0,22}[a-z0-9])?$")
DISPLAY_TOOL_TIMEOUT_S = 12
DISPLAY_CATALOG_TTL_S = 30
DISPLAY_ERROR_STATUS = {2: 400, 3: 409, 4: 409}   # CLI exit codes: invalid input, revision changed, busy
_DISPLAY_CACHE: dict[bool, tuple[float, dict[str, Any]]] = {}
_DISPLAY_CACHE_LOCK = threading.Lock()


class DisplayToolError(Exception):
    """A display tool call failed; ``status`` and ``message`` are safe to show the browser."""

    def __init__(self, status: int, message: str, errors: list[str] | None = None, code: int | None = None) -> None:
        super().__init__(message)
        self.status, self.message, self.errors, self.code = status, message, errors or [], code


def display_argv(*args: str) -> list[str]:
    return [str(CTL), "display", *args]


def valid_display_id(value: Any) -> str:
    if not isinstance(value, str) or not DISPLAY_ID_RE.fullmatch(value):
        raise ValueError("Unknown display id")
    return value


def run_display_tool(args: list[str], timeout: float = DISPLAY_TOOL_TIMEOUT_S,
                     input_text: str | None = None, slot: LifecycleSlot | None = None) -> dict[str, Any]:
    """Run one display command and return its JSON object.

    stdout is parsed and stderr is dropped, so nothing but the tool's own structured error message
    (a few short lines about the configuration, never a stack trace or secret) can reach the browser.
    """
    # A request body goes to the tool's standard input, never to its argument list.
    stdin = {"input": input_text} if input_text is not None else {"stdin": subprocess.DEVNULL}
    # Mutating CLI commands reuse the reservation already held by the panel.
    lock_args = {"env": slot.child_env(child_environment()), "pass_fds": slot.pass_fds()} if isinstance(slot, LifecycleSlot) else {"env": child_environment()}
    try:
        result = subprocess.run(display_argv(*args), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, check=False, **stdin, **lock_args)
    except subprocess.TimeoutExpired as exc:
        raise DisplayToolError(504, "The display tool took too long to answer. Try again in a moment.") from exc
    except OSError as exc:
        raise DisplayToolError(502, "The display tool is not available on this boat computer.") from exc
    try:
        payload = json.loads(result.stdout or "")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise DisplayToolError(502, "The display tool gave an answer the Control Panel could not read."
                               if result.returncode == 0 else "The display tool failed before returning a result.",
                               code=result.returncode or None)
    if result.returncode != 0 or payload.get("ok") is False:
        errors = [str(item)[:300] for item in payload.get("errors", []) if isinstance(item, str)][:5] if isinstance(payload.get("errors"), list) else []
        code = payload.get("code") if isinstance(payload.get("code"), int) else result.returncode
        raise DisplayToolError(DISPLAY_ERROR_STATUS.get(code, 502), errors[0] if errors else "The display tool failed.", errors, code)
    return payload


def invalidate_display_caches() -> None:
    """Forget cached catalog answers (call after anything that changes displays.json)."""
    with _DISPLAY_CACHE_LOCK:
        _DISPLAY_CACHE.clear()


def display_catalog(live: bool) -> dict[str, Any]:
    now = time.monotonic()
    with _DISPLAY_CACHE_LOCK:
        cached = _DISPLAY_CACHE.get(live)
        if cached and now - cached[0] < DISPLAY_CATALOG_TTL_S:
            return cached[1]
    payload = run_display_tool(["catalog", *(["--live"] if live else []), "--json"])
    with _DISPLAY_CACHE_LOCK:
        _DISPLAY_CACHE[live] = (time.monotonic(), payload)
    return payload


def display_details(only: str | None = None) -> dict[str, Any]:
    """Every display with its ``show --json`` output; one that fails is listed with an error instead."""
    listed = run_display_tool(["list", "--json"]).get("displays", [])
    entries = [item for item in listed if isinstance(item, dict) and isinstance(item.get("id"), str) and DISPLAY_ID_RE.fullmatch(item["id"])]
    if only is not None:
        entries = [item for item in entries if item["id"] == only]
        if not entries:
            raise DisplayToolError(404, "Unknown display id")

    def one(item: dict[str, Any]) -> dict[str, Any]:
        try:
            detail = run_display_tool(["show", item["id"], "--json"])
            readiness = detail.get("readiness")
            if isinstance(readiness, dict):
                readiness["settings_path"] = str(VESSEL_ENV)
            return detail
        except DisplayToolError as exc:
            return {"id": item["id"], "name": str(item.get("name", ""))[:80], "board": str(item.get("board", ""))[:80], "error": exc.message}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        details = list(pool.map(one, entries))
    return {"schema": 1, "displays": details}


# --- Displays tab: edit, save, apply (deploy), history, restore, rollback ------------------------------

DISPLAY_SAVE_TIMEOUT_S = 40
DISPLAY_SAVE_KEYS = {"pages", "theme", "new_instruments", "new_notifications", "instrument_edits"}
DISPLAY_REVISION_RE = re.compile(r"^[0-9a-f]{64}$")
DISPLAY_STAMP_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z(-[0-9]{1,3})?$")
DISPLAY_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
DISPLAY_RESERVED_HOSTS = {"bootsel", "mqtt", "mqttip", "ota", "serial"}
DISPLAY_BUSY_MESSAGE = ("Another operation (a backup, an update or a screen upload) is running. "
                        "Wait for it to finish, then try again.")


def valid_ota_host(value: Any) -> str:
    """An IP address or an RFC 1123 host name; never an option, URL, path or scope id.

    Mirrors ``firmware.validate_host`` (a test keeps them in step) and is a little stricter: no ``%``
    scope ids. The command validates again before anything is uploaded.
    """
    message = "Enter the display's IP address or host name (letters, digits, hyphens and dots)"
    if not isinstance(value, str) or not value or len(value) > 253 or value != value.strip() or "%" in value:
        raise ValueError(message)
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    labels = value.rstrip(".").split(".")
    if not all(DISPLAY_HOST_LABEL_RE.fullmatch(label) for label in labels) or labels[-1].isdigit():
        raise ValueError(message)
    if value.casefold() in DISPLAY_RESERVED_HOSTS or value.startswith("COM"):
        raise ValueError("That name is reserved by ESPHome; use the display's IP address")
    return value


def valid_serial_target(value: Any) -> str:
    """A path from the current ``serial-ports --json`` answer (either spelling it lists), nothing else."""
    if not isinstance(value, str) or not value:
        raise ValueError("Choose a USB port")
    ports = run_display_tool(["serial-ports", "--json"]).get("ports")
    allowed = set()
    for port in ports if isinstance(ports, list) else []:
        if isinstance(port, dict):
            allowed.update(item for item in (port.get("path"), port.get("device")) if isinstance(item, str))
    if value not in allowed:
        raise ValueError("That USB port is not connected any more. Plug the display in and refresh the list")
    return value


def display_busy_guard():
    """Hold the global operation slot for a short synchronous write, or answer 409."""
    try:
        return take_lifecycle_slot()
    except ValueError as exc:
        raise DisplayToolError(409, DISPLAY_BUSY_MESSAGE) from exc


def display_save(payload: dict[str, Any]) -> dict[str, Any]:
    display_id = valid_display_id(payload.get("id"))
    revision = payload.get("revision")
    if not isinstance(revision, str) or not DISPLAY_REVISION_RE.fullmatch(revision):
        raise ValueError("revision is required (reload the display)")
    extra = set(payload) - DISPLAY_SAVE_KEYS - {"id", "revision"}
    if extra:
        raise ValueError("Unsupported field: " + sorted(extra)[0][:40])
    if not isinstance(payload.get("pages"), list):
        raise ValueError("pages must be a list")
    body = {key: payload[key] for key in DISPLAY_SAVE_KEYS if key in payload}
    text = json.dumps(body)
    if len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError("Request is too large")
    slot = display_busy_guard()
    try:
        result = run_display_tool(["set-pages", display_id, "--if-revision", revision, "--stdin"],
                                  timeout=DISPLAY_SAVE_TIMEOUT_S, input_text=text, slot=slot)
    finally:
        release_lifecycle_slot(slot)
        invalidate_display_caches()
    return result


def display_restore(payload: dict[str, Any]) -> dict[str, Any]:
    stamp, revision = payload.get("stamp"), payload.get("revision")
    if not isinstance(stamp, str) or not DISPLAY_STAMP_RE.fullmatch(stamp):
        raise ValueError("Choose a backup from the list")
    if not isinstance(revision, str) or not DISPLAY_REVISION_RE.fullmatch(revision):
        raise ValueError("revision is required (reload the displays)")
    slot = display_busy_guard()
    try:
        result = run_display_tool(["restore-config", stamp, "--if-revision", revision],
                                  timeout=DISPLAY_SAVE_TIMEOUT_S, slot=slot)
    finally:
        release_lifecycle_slot(slot)
        invalidate_display_caches()
    return result


def confirm_new_ota_target(display_id: str, target: str, confirmed: Any) -> None:
    """The firmware image contains the boat's Wi-Fi password: a Wi-Fi target other than the one that
    last worked (or any target when none is recorded) needs ``confirm_new_target: true``."""
    if confirmed is not None and not isinstance(confirmed, bool):
        raise ValueError("confirm_new_target must be true or false")
    if confirmed:
        return
    detail = run_display_tool(["show", display_id, "--json"])
    last = ((detail.get("readiness") or {}).get("last_flash") or {}).get("ota_target")
    if not isinstance(last, str) or last.casefold() != target.casefold():
        raise ValueError("This address is not the one used for the last successful upload. The firmware "
                         "contains this boat's Wi-Fi password: confirm that you want to send it to "
                         f"{target} (confirm_new_target)")


def display_upload_command(kind: str, payload: dict[str, Any]) -> tuple[str, list[str]]:
    """The label and argv of a screen upload: ``deploy`` (build if needed + upload) or ``rollback``."""
    display_id = valid_display_id(payload.get("id"))
    method = payload.get("method")
    if method == "ota":
        flag, target = "--ota", valid_ota_host(payload.get("target"))
        confirm_new_ota_target(display_id, target, payload.get("confirm_new_target"))
    elif method == "serial":
        flag, target = "--serial", valid_serial_target(payload.get("target"))
    else:
        raise ValueError("method must be ota or serial")
    if kind == "deploy":
        return f"display deploy {display_id}", display_argv("deploy", display_id, flag, target, "--progress")
    return f"display rollback {display_id}", display_argv("flash", display_id, "--previous", flag, target, "--progress")


def start_display_upload(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    label, argv = display_upload_command(kind, payload)
    try:
        started = OPERATIONS.start(label, argv)
    except ValueError as exc:
        raise DisplayToolError(409, DISPLAY_BUSY_MESSAGE) from exc
    invalidate_display_caches()
    return started


def command_stdout(command: list[str], timeout: int = 20) -> tuple[int, str]:
    """Like command_output, but stderr is dropped so a warning cannot corrupt JSON."""
    try:
        result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False, env=child_environment())
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def describe_component(name: str, kind: str, enabled: bool, state: str) -> dict[str, Any]:
    """One component as the UI shows it: real name, plain status, no contradictions."""
    label, description, section = COMPONENT_INFO.get(name, (name.replace("-", " ").title(), "", ""))
    raw = str(state or "unknown").strip().lower()
    normalized = raw if raw in _SAFE_COMPONENT_STATES else "unknown"
    if raw not in _SAFE_COMPONENT_STATES:
        lowered = raw
        if "failed to connect to bus" in lowered or "system has not been booted" in lowered or "timed out" in lowered or ("no such file or directory" in lowered and "systemctl" in lowered):
            detail = COMPONENT_MANAGER_ERROR
        elif "not-found" in lowered or "could not be found" in lowered:
            detail = COMPONENT_MISSING_ERROR
        else:
            detail = COMPONENT_PROBLEM_ERROR
        logging.getLogger(__name__).warning("unexpected component state normalized: state=%r", raw)
    else:
        detail = None
    running = raw.split(" ")[0] in RUNNING_STATES
    if not enabled:
        status = "disabled"
    elif running:
        status = "running"
    elif raw == "unknown":
        status = "unknown"
    else:
        status = "stopped"
    item: dict[str, Any] = {
        "id": name, "label": label, "description": description, "section": section,
        "kind": kind, "enabled": enabled, "state": normalized, "status": status,
        "still_running": status == "disabled" and running,
        "manageable": name in CORE_COMPONENTS,
        "version_update": kind == "container" and name in _component_versions.BY_ID,
    }
    if detail:
        item["detail"] = detail
    elif status == "stopped" and raw in _SAFE_COMPONENT_DETAILS:
        item["detail"] = raw
    return item


def component_status(*, containers_only: bool = False) -> list[dict[str, Any]]:
    vessel = parse_env(VESSEL_ENV)
    disabled = disabled_components(vessel)
    compose_state: dict[str, str] = {}
    code, output = command_output(compose_base() + ["ps", "--all", "--format", "json"])
    compose_parse_failed = code != 0
    rows: list[Any] = []
    if code == 0:
        if not output:
            compose_parse_failed = False
        else:
            try:
                decoded = json.loads(output)
                rows = decoded if isinstance(decoded, list) else [decoded]
                compose_parse_failed = False
            except json.JSONDecodeError:
                compose_parse_failed = False
                for line in output.splitlines():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        compose_parse_failed = True
        for row in rows:
            if not isinstance(row, dict):
                compose_parse_failed = True
                continue
            service = str(row.get("Service") or row.get("service") or "")
            if not service:
                compose_parse_failed = True
                continue
            compose_state[service] = str(row.get("State") or row.get("state") or "unknown")
    components = []
    signalk_mode = vessel.get("SIGNALK_MODE", "existing")
    for name, service in COMPOSE_COMPONENTS.items():
        enabled = name not in disabled
        if name == "signalk":
            enabled = signalk_mode == "docker"
        elif name == "ais-catcher":
            enabled = vessel.get("AIS_ENABLE", "false") == "true"
        elif name == "node-exporter":
            enabled = vessel.get("NODE_EXPORTER_ENABLE", "false") == "true"
        elif name == "nodered":
            enabled = vessel.get("NODERED_ENABLE", "false") == "true"
        state = compose_state.get(service, "unknown" if compose_parse_failed else "stopped")
        # In Existing and Native modes the Docker alternative is not a useful
        # card. Keep it only when it is actually still running so the owner can
        # see and clean up a leftover managed service.
        if name == "signalk" and signalk_mode != "docker" and str(state).split(" ", 1)[0] not in RUNNING_STATES:
            continue
        item = describe_component(name, "container", enabled, state)
        if name == "signalk" and not enabled:
            item["label"] = "Signal K (Docker)"
        comp = _component_versions.BY_ID.get(name)
        if comp is not None:
            item["example"] = comp.example
            version = _component_versions.configured_update_version(name, vessel.get(comp.setting, ""))
            item["version_update"] = version is not None
            if version is not None:
                item["configured_version"] = version
        components.append(item)
    if containers_only:
        return components
    if signalk_mode == "existing":
        try:
            existing = discover_signalk(vessel)
        except Exception:
            # Discovery is informational and must never make the status endpoint
            # fail or expose an implementation/network error to the owner.
            existing = {"verified": False, "state": "unknown", "message": "The existing Signal K server is unavailable or returned invalid discovery data."}
        external = describe_component("signalk-existing", "external", True, existing.get("state", "unknown"))
        external["description"] = existing.get("message", "The existing Signal K server is unavailable or returned invalid discovery data.")
        external["manageable"] = False
        external["version_update"] = False
        components.append(external)
    for name, unit in SYSTEMD_COMPONENTS.items():
        code, output = command_output(["systemctl", "is-active", unit], timeout=3)
        enabled = True
        if name == "signalk-native":
            enabled = vessel.get("SIGNALK_MODE") == "native"
        elif name == "telegram":
            enabled = vessel.get("TELEGRAM_ENABLE", "false") == "true"
        elif name == "alerts":
            enabled = vessel.get("ALERTS_ENABLE", "false") == "true"
        elif name == "telemetry-indexer":
            enabled = vessel.get("TELEMETRY_INDEXER_ENABLE", "true") == "true"
        elif name == "telemetry-sample":
            enabled = vessel.get("TELEMETRY_INDEXER_ENABLE", "true") == "true"
        elif name == "socketcan":
            enabled = vessel.get("SOCKETCAN_ENABLE", "false") == "true"
        elif name == "firewall":
            enabled = vessel.get("VESSELSTACK_FIREWALL_ENABLE", "false") == "true"
        elif name == "displays-bridge":
            enabled = vessel.get("DISPLAYS_ENABLE", "false") == "true"
        state, detail = _systemd_result(code, output)
        if name == "signalk-native" and signalk_mode != "native" and state not in RUNNING_STATES:
            continue
        item = describe_component(name, "systemd", enabled, state)
        if name == "signalk-native" and not enabled:
            item["label"] = "Signal K (native service)"
        if detail in _SAFE_COMPONENT_DETAILS:
            item["detail"] = detail
        components.append(item)
    return components


def addon_status() -> dict[str, dict[str, Any]]:
    """Read optional app state through the CLI, with a safe empty fallback."""
    code, output = command_output([str(CTL), "apps", "status", "--json"], timeout=5)
    if code != 0 or not output:
        return {}
    try:
        data = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


# Docker stats samples for about a second. Never stack these up on a small Pi.
_CONTAINER_SAMPLE = threading.Lock()


def container_snapshot() -> dict[str, Any]:
    if not _CONTAINER_SAMPLE.acquire(blocking=False):
        raise RuntimeError("A sample is already in progress")
    try:
        settings = parse_env(VESSEL_ENV)
        components = component_status(containers_only=True)
        result = container_inventory.snapshot(settings, components, command_output)
        if install_in_progress(ROOT):
            for row in result["containers"]:
                row["actions"] = []
        return result
    finally:
        _CONTAINER_SAMPLE.release()


def apps_catalog() -> dict[str, Any]:
    components = component_status()
    return {"apps": apps_catalog_module.catalog(components, addon_status(), parse_env(VESSEL_ENV))}


def app_plan(app_id: str, action: str) -> dict[str, Any]:
    apps_catalog_module.validate_action(app_id, action)
    code, output = command_output([str(CTL), "apps", "plan", app_id, action, "--json"], timeout=15)
    if code != 0:
        if "require Docker Engine 28" in output:
            raise ValueError("Update Docker Engine to version 28 or later to keep this app private.")
        raise ValueError("Could not review the app. Check Docker and the saved settings on the boat computer.")
    try:
        result = json.loads(output)
    except json.JSONDecodeError as exc:
        raise ValueError("The app plan was not valid JSON.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("plan_id"), str):
        raise ValueError("The app plan was incomplete.")
    blockers = result.get("blockers", [])
    if install_in_progress(ROOT):
        blockers.append("Finish the interrupted installation in Updates first.")
    if app_id == "nodered" and backup_status().get("mount") == "not_mounted":
        blockers.append("Connect your backup drive before changing Node-RED.")
    return {"plan_id": result["plan_id"], "items": result.get("items", []), "blockers": blockers}


def app_apply_command(app_id: str, action: str, plan_id: str, confirmed: Any) -> list[str]:
    apps_catalog_module.validate_action(app_id, action)
    if confirmed is not True or not re.fullmatch(r"[0-9a-f]{64}", plan_id):
        raise ValueError("Confirm the app plan before applying it.")
    return [str(CTL), "apps", "apply", app_id, action, "--plan-id", plan_id]


def recent_app_log(container: str) -> str:
    """Cap the pipe before buffering. An individual Docker log entry may be very large."""
    import selectors
    try:
        with subprocess.Popen(["docker", "logs", "--tail", "80", "--since", "10m", container],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_environment()) as proc:
            output = bytearray()
            deadline = time.monotonic() + 3
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while len(output) < 65536 and time.monotonic() < deadline:
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        chunk = os.read(proc.stdout.fileno(), 65536 - len(output))
                        if not chunk:
                            break
                        output.extend(chunk)
            finally:
                if proc.poll() is None:
                    proc.kill()
            return output.decode("utf-8", "replace")
    except OSError:
        return ""


def app_details(app_id: str) -> dict[str, Any]:
    """Return bounded resource samples and allowlisted diagnostic events.

    Raw container logs are intentionally not exposed by this endpoint.
    """
    if app_id not in apps_catalog_module.allowed_ids():
        raise ValueError("Unknown app")
    result: dict[str, Any] = {"cpu_percent": None, "memory_mb": None, "uptime_seconds": None, "restarts": None, "events": [], "health": "Unavailable"}
    status = next((item for item in apps_catalog_module.catalog(component_status(), addon_status(), parse_env(VESSEL_ENV)) if item["id"] == app_id), None)
    if status:
        result["health"] = str(status.get("detail") or status.get("status") or "Unknown").replace("\n", " ")[:240]
        if status.get("status") == "running":
            result["health"] = "Running"
        elif status.get("status") == "healthy":
            result["health"] = "Healthy"
        if status.get("detail"):
            result["events"].append(str(status["detail"]).replace("\n", " ")[:240])
    # Only inspect containers for managed, enabled apps.
    if not status or status["status"] in ("disabled", "external") or app_id in ("signalk-native", "boat-chat"):
        return result
    if app_id in {"uptime-kuma", "dockge"}:
        name = f"vesselstack-addon-{app_id}"
        query = ["docker", "ps", "-aq", "--filter", f"name=^/{name}$",
                 "--filter", f"label=com.docker.compose.project={name}",
                 "--filter", f"label=com.vesselstack.addon={app_id}"]
    else:
        query = compose_base() + ["ps", "-aq", app_id]
    code, ids = command_output(query, timeout=5)
    container = ids if not code and re.fullmatch(r"[a-f0-9]{12,64}", ids.strip()) else ""
    container = container.strip()
    if container:
        _, stats = command_output(["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemUsage}}", container], timeout=3)
        cpu = re.search(r"([0-9]+(?:\.[0-9]+)?)%", stats)
        memory = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KiB|MiB|GiB)", stats, re.I)
        if cpu: result["cpu_percent"] = float(cpu.group(1))
        if memory:
            result["memory_mb"] = round(float(memory.group(1)) * {"b": 1/1048576, "kib": 1/1024, "mib": 1, "gib": 1024}[memory.group(2).lower()], 2)
        _, inspect = command_output(["docker", "inspect", "--format", "{{.RestartCount}}\t{{.State.StartedAt}}\t{{.State.Status}}\t{{if .State.Health}}{{.State.Health.Status}}{{end}}", container], timeout=3)
        bits = inspect.split("\t")
        if bits and bits[0].isdigit(): result["restarts"] = int(bits[0])
        running = len(bits) > 2 and bits[2] == "running"
        if running and len(bits) > 3 and bits[3] in {"healthy", "unhealthy", "starting"}:
            result["health"] = {"healthy": "Healthy", "unhealthy": "Unhealthy", "starting": "Starting"}[bits[3]]
        if running and len(bits) > 1:
            try:
                from datetime import datetime, timezone
                started = datetime.fromisoformat(bits[1].replace("Z", "+00:00"))
                result["uptime_seconds"] = max(0, int((datetime.now(timezone.utc) - started).total_seconds()))
            except (ValueError, TypeError):
                pass
        log_text = recent_app_log(container)
        classifiers = ((r"address already in use|port is already allocated", "Port conflict"), (r"no space left|disk quota", "Storage is full"), (r"permission denied|read-only file system", "Storage permission problem"), (r"health check failed", "Health check failed"), (r"restart loop|back-off restarting", "Restart loop detected"))
        for pattern, label in classifiers:
            if re.search(pattern, log_text, re.I): result["events"].append(label)
    return result


def _backup_module(name: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


backup_archives = _backup_module("backup_archives")
backup_recovery = _backup_module("backup_recovery")


def verify_for_recovery(archive) -> bool:
    # Use exactly the restore command's path and link containment checks.
    try:
        checked = subprocess.run(
            [str(CTL), "verify-backup", f"/proc/self/fd/{archive.fd}/{archive.path.name}"],
            pass_fds=(archive.fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=1800, env=child_environment(), check=False)
    except subprocess.TimeoutExpired:
        return False
    archive.check_identity()
    return checked.returncode == 0


def backup_sign_in_mode(archive) -> str | None:
    """"easy" or "strict" as the backup's vesselstack.env records it, "" if it records none, None if that cannot
    be read. Only this leaves the archive."""
    wanted = "vesselstack-backup/" + str(VESSEL_ENV).lstrip("/")
    tree = wanted.rsplit("/", 2)[0] + "/"
    inside = False
    try:
        archive.file.seek(0)
        with tarfile.open(fileobj=archive.file, mode="r|gz") as bundle:  # streamed: stops at the settings file
            for member in bundle:
                if member.name == wanted and member.isfile():
                    text = bundle.extractfile(member).read(1024 * 1024).decode("utf-8", "replace")
                    found = re.findall(r"^\s*(?:export\s+)?VESSELSTACK_ACCESS_MODE=['\"]?(easy|strict)", text, re.M)
                    return found[-1] if found else ""
                if member.name.startswith(tree):
                    inside = True
                elif inside:
                    break
    except (tarfile.TarError, OSError, EOFError, zlib.error):
        pass
    finally:
        archive.file.seek(0)
    return None


def predates_sign_in_mode(archive) -> bool:
    """Whether the backup records no sign-in mode."""
    return backup_sign_in_mode(archive) == ""


def restore_sign_in_warning(archive) -> dict[str, Any]:
    """What a verify reply adds when restoring this backup will or may change how the owner signs in."""
    recorded = backup_sign_in_mode(archive)
    if recorded == "":
        return {"predates_sign_in_mode": True}
    if recorded == current_access_mode():
        return {}
    return {"restore_sign_in_mode": recorded or "unknown"}


def backup_destinations() -> list[str]:
    """Offer only mounted drives in the locations the backup controller checks."""
    choices = []
    for parent in (Path("/media"), Path("/mnt")):
        try:
            for drive in parent.iterdir():
                if (re.fullmatch(r"[a-zA-Z0-9_.-]+", drive.name) and not drive.is_symlink()
                        and drive.is_dir() and drive.is_mount() and os.access(drive, os.W_OK)):
                    choices.append(str(drive / "backups"))
        except OSError:
            continue
    return sorted(choices)


def system_root_path() -> Path:
    """The filesystem root the installer wrote to: "/" on an installed system, a test root when VESSELSTACK_SYSTEM_ROOT is set.

    An unset or empty variable must mean "/", never the working directory (``Path("") / "var/..."`` is relative)."""
    return Path(os.environ.get("VESSELSTACK_SYSTEM_ROOT") or "/")


def backup_locations(status: dict[str, Any]) -> tuple[Path, Path, bool]:
    settings = parse_env(VESSEL_ENV)
    folder = Path(settings.get("VESSELSTACK_BACKUP") or os.environ.get("VESSELSTACK_BACKUP") or DEFAULT_BACKUP_DIR)
    available = status["mount"] in {"mounted", "system_disk"} and str(folder) == status["path"]
    return folder, Path(DEFAULT_BACKUP_DIR), available


DEFAULT_BACKUP_DIR = "/var/backups/vesselstack"
# Written by libexec/record-backup-result after every scheduled backup.
BACKUP_LAST_FILE = system_root_path() / "var/lib/vesselstack/backup-last.json"
BACKUP_ARCHIVE = re.compile(r"vesselstack-[0-9A-Za-z._-]+\.tar\.gz")


def scheduled_backup_status(settings: dict[str, str]) -> dict[str, Any]:
    """Read-only: the configured schedule, the last scheduled run and the timer's next run."""
    schedule = settings.get("VESSELSTACK_BACKUP_SCHEDULE") or "off"
    if schedule not in {"off", "daily", "weekly"}:
        schedule = "off"
    last: dict[str, Any] | None = None
    try:
        data = json.loads(BACKUP_LAST_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("result") in {"success", "failed", "skipped_busy"}:
            last = {"result": data["result"], "exit_status": data.get("exit_status"), "finished_at": str(data.get("finished_at") or "")[:32]}
            if isinstance(data.get("archive"), str) and BACKUP_ARCHIVE.fullmatch(data["archive"]):
                last["archive"] = data["archive"]
    except (OSError, ValueError):
        last = None
    next_run = None
    if schedule != "off":
        code, output = command_output(["systemctl", "show", "vesselstack-backup.timer", "-p", "NextElapseUSecRealtime", "--value"], timeout=3)
        if code == 0 and output and output != "n/a":
            next_run = output[:48]
    return {"schedule": schedule, "last_scheduled": last, "next_run": next_run}


REMOTE_SERVE_PORT = 8780  # fixed https port of `tailscale serve` (vesselstackctl REMOTE_SERVE_PORT)
REMOTE_CACHE_SECONDS = 30.0
_REMOTE_CACHE: dict[str, Any] = {"at": None, "data": None}


def remote_status() -> dict[str, Any] | None:
    """Cached (30 s) wrapper so /api/status polling never spawns tailscale more than twice a minute."""
    now = time.monotonic()
    cached_at = _REMOTE_CACHE["at"]
    if cached_at is not None and 0 <= now - cached_at < REMOTE_CACHE_SECONDS:
        return _REMOTE_CACHE["data"]
    data = remote_status_uncached()
    _REMOTE_CACHE.update(at=now, data=data)
    return data


def remote_status_uncached() -> dict[str, Any] | None:
    """Read-only Tailscale view for the Home tab: None when Tailscale is not installed or unreadable.

    ``tailscale status --json`` is the only call (2 second limit). Nothing is changed, no key is read or shown.
    """
    binary = shutil.which("tailscale")
    if not binary:
        return None
    try:
        done = subprocess.run([binary, "status", "--json"], capture_output=True, text=True, timeout=2, check=False)
        data = json.loads(done.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    name = str(me.get("DNSName") or "").rstrip(".")
    online = data.get("BackendState") == "Running" and bool(me.get("Online", True))
    serve = parse_env(VESSEL_ENV).get("REMOTE_PANEL_SERVE", "true") == "true"
    return {"enabled": data.get("BackendState") not in {None, "NoState", "Stopped"},
            "online": online, "name": name,
            "panel_url": f"https://{name}:{REMOTE_SERVE_PORT}" if name and online and serve else ""}


def step_up_key(subject: str, easy: bool) -> str:
    """Throttle key for typing the passphrase again while signed in. Easy mode shares one among all devices: pairing
    another device must not give a fresh set of guesses."""
    return "device:step-up" if easy else "device:" + subject


def is_crew_passphrase(code: str) -> bool:
    """Whether the code is also Boat Chat's crew passphrase. A Boat Chat problem never affects sign-in here."""
    try:
        return vsauth.verify_passphrase(code, chat_auth_store().current_hash())
    except (vsauth.StoreError, OSError):
        return False


def backup_status(vessel: dict[str, str] | None = None) -> dict[str, Any]:
    """Read-only view of the backup destination, derived the way vesselstackctl backup does.

    The destination is VESSELSTACK_BACKUP (or the default). A /media or /mnt destination must
    sit on a mounted filesystem, otherwise vesselstackctl refuses to back up. The newest archive
    that has its .sha256 manifest next to it is reported by modification time; nothing is hashed
    or written. Any problem reading the folder yields "unknown" and never an error.
    """
    result: dict[str, Any] = {"path": "", "mount": "unknown", "writable": None, "last_backup_at": None, "state": "unknown", "message": "",
                              "schedule": "off", "last_scheduled": None, "next_run": None}
    try:
        settings = vessel if vessel is not None else parse_env(VESSEL_ENV)
        result.update(scheduled_backup_status(settings))
        destination = os.path.realpath(settings.get("VESSELSTACK_BACKUP") or os.environ.get("VESSELSTACK_BACKUP") or DEFAULT_BACKUP_DIR)
        result["path"] = destination
        parts = Path(destination).parts
        removable = len(parts) >= 3 and parts[1] in {"media", "mnt"}
        if removable:
            mount_dir = os.path.join("/", parts[1], parts[2])
            result["mount"] = "mounted" if os.path.ismount(mount_dir) else "not_mounted"
        else:
            result["mount"] = "system_disk"
        if result["mount"] == "not_mounted":
            result["message"] = "The backup drive is not mounted, so backups cannot be saved or checked."
            return result
        if not os.path.isdir(destination):
            result["state"] = "none"
            result["message"] = "No backup has been made yet."
            return result
        result["writable"] = os.access(destination, os.W_OK | os.X_OK)
        newest = 0
        with os.scandir(destination) as entries:
            for entry in entries:
                if not BACKUP_ARCHIVE.fullmatch(entry.name) or not entry.is_file(follow_symlinks=False):
                    continue
                if not os.path.isfile(os.path.join(destination, entry.name + ".sha256")):
                    continue
                newest = max(newest, int(entry.stat(follow_symlinks=False).st_mtime))
        if newest:
            result["last_backup_at"] = newest
            result["state"] = "ok" if result["writable"] else "read_only"
        else:
            result["state"] = "none"
            result["message"] = "No backup has been made yet."
    except OSError:
        result.update({"state": "unknown", "last_backup_at": None, "message": "The backup folder could not be read."})
    except Exception:
        result.update({"state": "unknown", "last_backup_at": None, "message": "Backup status is not available."})
    return result


DRIVE_FIELDS = ("device", "label", "size", "fstype")


def _drive_rows(value: Any, extra: tuple[str, ...]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        row = {key: str(item.get(key) or "")[:120] for key in (*DRIVE_FIELDS, *extra)}
        if "uuid" in extra and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", row["uuid"]):
            continue
        rows.append(row)
    return rows[:20]


def backup_is_locked() -> bool:
    """Locked by vesselstack.env or by the panel's own process environment."""
    return bool(backup_locked(VESSEL_ENV) or os.environ.get("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED") == "false")


def backup_preflight() -> dict[str, Any]:
    """What the owner may choose before a browser upgrade or folder update. Read-only.

    default_ok means the normal path (a mounted backup folder) will work. The drive list comes from
    the installed vesselstackctl (root side); the browser can only pick an entry by its UUID, and the
    root side lists again before it mounts anything. Any problem there yields an empty drive list.
    """
    status = backup_status()
    mount = status.get("mount", "unknown")
    locked = backup_is_locked()
    listing: dict[str, Any] = {}
    if mount == "not_mounted":
        code, text = command_stdout([str(CTL), "backup-drive", "list", "--json"])
        if code == 0:
            try:
                parsed = json.loads(text)
                listing = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                listing = {}
    offered = (not locked) and mount in {"not_mounted", "system_disk"}
    if locked:
        reason = "Turned off: VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false is set in the configuration."
    elif not offered:
        reason = "The backup folder is on a mounted drive or could not be checked."
    else:
        reason = ""
    return {
        "path": status.get("path", ""),
        "mount": mount,
        "default_ok": mount == "mounted",
        "fstab_mount": bool(listing.get("fstab_mount")) and mount == "not_mounted",
        "drives": _drive_rows(listing.get("drives"), ("uuid",)),
        "refused": _drive_rows(listing.get("refused"), ("reason",)),
        "mounted_elsewhere": _drive_rows(listing.get("mounted_elsewhere"), ("mountpoint",)),
        "system_disk_once": {"offered": offered, "reason": reason, "target": DEFAULT_BACKUP_DIR if mount == "not_mounted" else status.get("path", "")},
        "skip": {"offered": not locked},
    }


def request_backup_choice(payload: dict[str, Any], folder: bool = False) -> dict[str, str] | None:
    """The validated one-shot backup choice of this request (None means the normal mounted backup).

    The release worker checks the installed controller itself; a folder update runs the installed
    controller directly, so it is checked here.
    """
    choice = normalize_backup_choice(payload.get("backup"), backup_is_locked())
    choice, _ = effective_backup_choice(choice, VESSEL_ENV)
    if folder and choice is not None and not ctl_supports("backup-drive", str(CTL)):
        raise ValueError("The installed vesselstackctl is older than this Control Panel and does not support that choice. Mount the drive by hand, or run the update from a terminal.")
    return choice


def folder_update_steps(choice: dict[str, str] | None) -> list[list[str]]:
    """Commands that run before `vesselstackctl update DIR`: the mount, outside the panel's sandbox.

    The panel runs with a private mount namespace, so a mount made here would not be visible to the
    rest of the system. A transient unit is started by systemd instead and runs as plain root.
    """
    if not choice or choice["mode"] not in {"mount_fstab", "mount_drive"}:
        return []
    unit = ["systemd-run", "--wait", "--pipe", "--collect", "--quiet", "--property=RuntimeMaxSec=300",
            f"--setenv=VESSELSTACK_ROOT={ROOT}", f"--setenv=VESSELSTACK_ENV={VESSEL_ENV}", "--setenv=VESSELSTACK_NONINTERACTIVE=true"]
    mount = [str(CTL), "backup-drive", "mount"] + (["--fstab"] if choice["mode"] == "mount_fstab" else ["--uuid", choice["uuid"]])
    return [unit + mount]


def transient_unit_command(step: list[str], environment: dict[str, str], operation_id: Any) -> list[str]:
    """``step`` wrapped in a transient systemd unit (AL-8), or unchanged when systemd-run is not installed.

    The unit runs outside the panel's own sandbox and cgroup, so a panel restart does not kill the operation. Its
    environment is exactly ``environment`` (the child_environment() allow-list plus the panel's hand-off variables),
    passed with --setenv because the unit does not inherit this process's environment. No RuntimeMaxSec: an update
    or restore may legitimately run for a long time. A step that already is a systemd-run command is left as is.

    Only for steps that do not hold the shared lifecycle lock: the lock is handed to children as an open
    descriptor, which a unit started by systemd cannot receive (see OperationStore._run)."""
    runner = shutil.which("systemd-run")
    if not runner or not step or os.path.basename(step[0]) == "systemd-run":
        return list(step)
    unit = re.sub(r"[^A-Za-z0-9_.-]", "-", f"vesselstack-panel-op-{operation_id}")
    command = [runner, "--wait", "--pipe", "--collect", "--quiet", "--unit", unit, "--property=UMask=0022"]
    command += [f"--setenv={key}={value}" for key, value in sorted(environment.items()) if "\n" not in key + value]
    return command + ["--", *step]


ERROR_LINE = re.compile(r"^(?:\[[^\]]*\]\s*)?(?:ERROR|Error|error|FATAL|Refusing[^:]*|Backup[^:]*failed)[:\s]+(.*)$")
LEGACY_RECOVERY_LABELS = {value[0]: key for key, value in apps_catalog_module.APPS.items()}
LEGACY_RECOVERY_LABELS.update({"AIS-catcher data": "ais-catcher", "MQTT over TLS": "mosquitto",
                               "Secure app access": "gateway", "Control Panel": "control-panel"})


FIX_PREFIX = "To fix:"


def summarize_operation(operation: dict[str, Any]) -> dict[str, Any]:
    """Plain facts about a finished operation, read from its output only."""
    lines = [str(line).strip() for line in operation.get("output") or [] if str(line).strip()]
    summary: dict[str, Any] = {}
    if operation.get("state") == "succeeded" and operation.get("label") == "backup":
        for line in reversed(lines):
            if line.startswith("/") and line.endswith(".tar.gz"):
                summary["saved_path"] = line
                break
    if operation.get("state") == "failed" and lines:
        if operation.get("label") in {"update", "update-release"}:
            for line in lines:
                match = re.fullmatch(
                    r"(.+?)(?: \(TCP \d+\))?: (another copy may already be installed\. Check which copy to keep before continuing\.|Check which service uses this port before continuing\.)",
                    line,
                    re.I,
                )
                if not match:
                    continue
                label = match[1]
                service = LEGACY_RECOVERY_LABELS.get(label)
                if not service:
                    continue
                kind = "duplicate" if match[2].lower().startswith("another copy") else "unknown"
                recovery = port_plan.recovery_metadata(service, kind)
                return {
                    "reason": f"VesselStack found a conflict for {label}",
                    "fix": recovery["guidance"],
                    "recovery": recovery,
                }

        reason = next((line for line in reversed(lines) if not line.startswith(FIX_PREFIX)), "")
        matched = None
        for index in range(len(lines) - 1, -1, -1):
            found = ERROR_LINE.match(lines[index])
            if found:
                reason = found.group(1).strip() or lines[index]
                matched = index
                break
        summary["reason"] = reason[:400]
        # The scripts print the exact remedy as "To fix: ..." right after a refusal; these lines never carry secrets.
        for line in lines[(matched + 1 if matched is not None else 0):]:
            if line.startswith(FIX_PREFIX):
                fix = line[len(FIX_PREFIX):].strip()
                if fix:
                    summary["fix"] = fix[:600]
                    break
    return summary


def with_summary(operation: dict[str, Any]) -> dict[str, Any]:
    if operation.get("state") in {"succeeded", "failed"}:
        return {**operation, "summary": summarize_operation(operation)}
    return operation


def restart_needed() -> bool:
    """True when a newer Control Panel is installed than the one now running."""
    try:
        if install_in_progress(ROOT) is not None:
            return False
        installed = installed_version(ROOT)
        running = str(RUNNING_IDENTITY.get("running_version") or "")
        return bool(running) and running != "unknown" and installed != running
    except Exception:
        return False


class OperationStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current: dict[str, Any] | None = None
        self.counter = 0

    def start(self, label: str, command_or_factory: list[str] | Any, before: Any = None, extra: dict[str, Any] | None = None, after: Any = None, retry: dict[str, Any] | None = None) -> dict[str, Any]:
        """`before` steps stop the operation when one fails; `after` steps always run, under the same lock. An
        `after` step may be a function of whether the operation succeeded so far, giving the step or None.
        `retry` is the request a held heater check offers to send again."""
        slot_fd = take_lifecycle_slot()
        operation = None
        try:
            command = command_or_factory() if callable(command_or_factory) else command_or_factory
            steps = (before() if callable(before) else before) or []
            closing = (after() if callable(after) else after) or []
            with self.lock:
                if self.current and self.current["state"] == "running":
                    raise ValueError("Another operation is already running")
                self.counter += 1
                operation = {
                    "id": self.counter, "label": label,
                    "command": command[0:1] + ["[arguments hidden]"],
                    "state": "running", "started_at": int(time.time()),
                    "finished_at": None, "exit_code": None, "output": deque(maxlen=400),
                    **(extra or {}),
                }
                self.current = operation
            invalidate_status_caches()
            threading.Thread(target=self._run, args=(operation, command, slot_fd, steps, closing, retry),
                             daemon=True).start()
            return self.public()
        except Exception:
            if operation is not None:
                with self.lock:
                    operation["state"] = "failed"
                    operation["exit_code"] = 1
                    operation["finished_at"] = int(time.time())
                    operation["output"].append("Operation failed")
            invalidate_status_caches()
            release_lifecycle_slot(slot_fd)
            raise

    def _run(self, operation: dict[str, Any], command: list[str], slot_fd, steps: list[list[str]] | None = None,
             closing: list[Any] | None = None, retry: dict[str, Any] | None = None) -> None:
        environment = slot_fd.child_env(child_environment()) if isinstance(slot_fd, LifecycleSlot) else child_environment()
        environment["VESSELSTACK_SKIP_PANEL_RESTART"] = "true"
        environment["VESSELSTACK_NONINTERACTIVE"] = "true"  # the panel cannot answer prompts; scripts print "To fix:" guidance instead
        exit_code = 1
        succeeded = False
        current: list[str] = []

        def heater_hold() -> None:
            # The page offers the owner's second step for this; the lines only name the switches.
            if is_heater_check(current):
                with self.lock:
                    operation["heater_hold"] = heater_hold_of(operation["output"], retry)

        try:
            # Steps (for example mounting the backup drive) run first; the first failure stops everything.
            exit_code = 0
            # AL-8 lock decision: a step that holds the shared lifecycle lock gets it as an inherited open descriptor
            # (pass_fds + VESSELSTACK_LIFECYCLE_LOCK_FD). systemd-run cannot pass a descriptor, and the child cannot
            # re-acquire by path while this process holds the flock (vesselstackctl would exit busy, 75); releasing it
            # first would open a window for another surface and split the steps of one operation. Those steps stay
            # on Popen; only a step without the shared lock runs in a transient unit.
            holds_lock = isinstance(slot_fd, LifecycleSlot)
            for index, step in enumerate([*(steps or []), command]):
                current = step
                if not holds_lock:
                    step = transient_unit_command(step, environment, f"{operation.get('id', 0)}-{index}")
                process = subprocess.Popen(step, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            env=environment,
                                            pass_fds=slot_fd.pass_fds() if holds_lock else ())
                assert process.stdout is not None
                for line in process.stdout:
                    with self.lock:
                        if operation.get("label") == "install dockge":
                            safe_line = _dockge_safe_output(line)
                            if safe_line and (not operation["output"] or operation["output"][-1] != safe_line):
                                operation["output"].append(safe_line)
                        elif str(operation.get("label", "")).startswith("secure access "):
                            safe_line = _secure_access_safe_output(line)
                            if safe_line and (not operation["output"] or operation["output"][-1] != safe_line):
                                operation["output"].append(safe_line)
                        else:
                            operation["output"].append(line.rstrip())
                exit_code = process.wait()
                if exit_code != 0:
                    heater_hold()
                    break
            succeeded = exit_code == 0
            with self.lock:
                if succeeded and operation["label"] in {"apply", "install", "update"} and restart_needed():
                    operation["output"].append("A newer Control Panel is installed than the one running. Open Repair and choose Restart Control Panel.")
        except Exception as exc:
            exit_code = exit_code or 1
            with self.lock:
                operation["output"].append("Operation failed")
            heater_hold()
        finally:
            for index, step in enumerate(closing or []):
                try:
                    if callable(step):
                        step = step(succeeded)
                        if step is None:
                            continue
                    if not isinstance(slot_fd, LifecycleSlot):
                        step = transient_unit_command(step, environment, f"{operation.get('id', 0)}-after{index}")
                    done = subprocess.Popen(step, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            env=environment)
                    lines = [line.rstrip() for line in done.stdout]
                    failed = done.wait() != 0
                except Exception:
                    lines, failed = [], True
                with self.lock:
                    operation["output"].extend(lines)
                    if failed:
                        succeeded, exit_code = False, exit_code or 1
                        operation["output"].append("Could not run: " + " ".join(["systemctl", "start", AGENT_UNIT] if callable(step) else step[-3:]))
            release_lifecycle_slot(slot_fd)
            invalidate_status_caches()  # before "finished" is visible, so whoever sees it gets fresh states
            with self.lock:
                operation["exit_code"] = exit_code
                operation["state"] = "succeeded" if succeeded else "failed"
                operation["finished_at"] = int(time.time())

    def public(self) -> dict[str, Any]:
        with self.lock:
            if not self.current:
                return {"state": "idle", "output": []}
            return {**self.current, "output": list(self.current["output"])}


OPERATIONS = OperationStore()

# The setup hand-off is deliberately process-local.  It is short lived, bound to
# the authenticated gateway subject and secret, and never written to an
# operation log or to disk.
DOCKGE_SETUP_LOCK = threading.Lock()
DOCKGE_SETUP: dict[str, Any] | None = None


def _dockge_setup_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clear_dockge_setup() -> None:
    global DOCKGE_SETUP
    with DOCKGE_SETUP_LOCK:
        DOCKGE_SETUP = None


def _dockge_safe_output(line: str) -> str | None:
    """Keep owner-friendly progress without exposing CLI access instructions."""
    text = str(line).replace("\r", "").strip()
    lower = text.lower()
    if not text or any(word in lower for word in ("ssh", "tunnel", "passphrase", "password", "token", "secret")):
        return None
    if any(word in lower for word in ("error", "failed", "unable", "cannot", "require")):
        return "Dockge installation needs attention."
    if any(word in lower for word in ("ready", "running", "enabled", "started")):
        return "Dockge is installed and starting."
    if "docker" in lower:
        return "Checking Docker for Dockge."
    return "Installing Dockge."


def _secure_access_safe_output(line: str) -> str | None:
    """Expose only fixed progress text from the access installer."""
    text = str(line).lower()
    if any(word in text for word in ("error", "failed", "unable", "cannot", "require")):
        return "Secure App Access needs attention."
    return "Preparing Secure App Access."


def panel_settings() -> dict[str, str]:
    settings = parse_env(PANEL_ENV)
    settings.update({key: value for key, value in os.environ.items() if key.startswith("CONTROL_PANEL_")})
    return settings


def normalize_token(text: str) -> str:
    """Accept a pasted ``CONTROL_PANEL_TOKEN=...`` line as well as the bare token."""
    value = text.strip()
    value = re.sub(r"^(export\s+)?CONTROL_PANEL_TOKEN\s*=\s*", "", value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value


# The update state is read only from a folder tree that only root can write to (browser_updates._require_trusted_path).
# When a parent folder is writable by others the read is refused; say so plainly instead of dropping the connection.
UPDATE_STATE_UNSAFE = {"error": "VesselStack cannot read its update status because the folder it is installed in can be changed by other users on this computer. Ask whoever set up the boat computer to make the VesselStack folder and the folders above it owned by the administrator (root) only. Then reload this page.", "code": "untrusted_state_path"}
UPDATE_STATE_UNREADABLE = {"error": "The Control Panel could not read its update status. Reload this page. If this stays, open Repair and choose Check setup.", "code": "update_state_unreadable"}


def update_state_error(exc: ValueError) -> dict[str, str]:
    if "untrusted state path" in str(exc):
        return UPDATE_STATE_UNSAFE
    # Only the exception type is logged: its message can name a folder on this computer.
    logging.getLogger(__name__).warning("update state unreadable: exception=%s", type(exc).__name__)
    return UPDATE_STATE_UNREADABLE


def plain_error(exc: BaseException) -> str:
    """The text a refused request shows: the update-state refusal in plain words, any other message unchanged."""
    return UPDATE_STATE_UNSAFE["error"] if "untrusted state path" in str(exc) else str(exc)


# The only Signal K paths the checklist asks after the battery branch, and only when that is empty: the engine (propulsion)
# subtree and three instrument leaves, the same narrow paths the Equipment page reads. Never a position, name or identity path.
FIRST_RUN_READING_PATHS = ((EQUIPMENT_SIGNALK_PATHS["generator-hours"], False),) + tuple(
    (EQUIPMENT_SIGNALK_SELF + "/" + path.replace(".", "/"), True) for path, _unit in EQUIPMENT_INSTRUMENTS)


def first_run_status() -> dict[str, Any]:
    """The Home "Finish setup" checklist. Status only: see control-panel/first_run.py for what each step reads.

    The panel itself sends Signal K requests with the saved read token, to the configured local address only: the battery
    branch and, only when that is empty, the paths in FIRST_RUN_READING_PATHS. ``vesselstackctl claim`` additionally asks
    each service's public sign-in status with no token (Signal K ``/skServer/loginStatus``, Home Assistant
    ``/api/onboarding``). The panel sends no Home Assistant request with a token. ``claim`` is skipped while the saved
    disabled-components list still names the retired ``heimdall``, because the tool would rewrite vesselstack.env while
    loading its settings."""
    vessel = parse_env(VESSEL_ENV)
    system_root = str(system_root_path())
    retired = panel_first_run.lists_retired_component(vessel.get("VESSELSTACK_DISABLED_COMPONENTS", ""))

    def claim() -> dict[str, Any]:
        if retired:
            return {"state": panel_first_run.UNKNOWN, "names": [], "skipped": []}
        return panel_first_run.classify_claim(*panel_first_run.run_claim(CTL, child_environment()))

    return panel_first_run.build(
        passphrase_set=lambda: bool(auth_store().passphrase_set()),
        easy=easy_sign_in(),
        backup=lambda: backup_status(vessel),
        claim=claim,
        signalk=lambda: panel_first_run.probe_signalk(
            vessel, equipment_read_feed, equipment_configured_url, EQUIPMENT_SIGNALK_PATHS["battery"],
            EQUIPMENT_SIGNALK_BODY, EQUIPMENT_AUTH_ERROR, lambda: panel_first_run.pending_request_exists(system_root),
            reading_paths=FIRST_RUN_READING_PATHS),
    )


class RequestTimeout(BaseException):
    """The client stopped sending mid-request. A BaseException so no ``except Exception`` or ``except OSError`` in a
    route can turn it into a reply; ``handle_one_request`` ends the connection quietly."""


class DeadlineSocketReader(io.RawIOBase):
    """Reads a request under one overall deadline: a sender that trickles bytes inside the per-read timeout is still
    cut off. Each read restores the handler's timeout, so responses and long downloads are not bounded by it."""

    def __init__(self, handler: "ControlPanelHandler") -> None:
        super().__init__()
        self.handler = handler

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        handler = self.handler
        remaining = handler.read_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request took too long to arrive")
        handler.connection.settimeout(min(handler.timeout, remaining))
        try:
            return handler.connection.recv_into(buffer)
        finally:
            handler.connection.settimeout(handler.timeout)


class ControlPanelHandler(BaseHTTPRequestHandler):
    request_deadline = 30  # seconds for a whole request (line, headers and body) to arrive
    read_deadline = 0.0
    timeout = 15  # seconds a client may stall on any socket read; frees the thread of the root service
    server_version = f"VesselStackControlPanel/{os.environ.get('VESSELSTACK_VERSION', 'development')}"

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(DeadlineSocketReader(self))

    def handle_one_request(self) -> None:
        self.read_deadline = time.monotonic() + self.request_deadline
        try:
            super().handle_one_request()
        except RequestTimeout:
            self.close_connection = True
            self.log_message("Request timed out")

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args), flush=True)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if str(code) == "500":
            path = urllib.parse.urlsplit(self.path).path
            self.log_message('"%s %s %s" %s %s', self.command, path, self.request_version, code, size)
            return
        super().log_request(code, size)

    def send_json(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    _auth_cached: Any = _UNSET

    def auth_context(self) -> dict[str, Any] | None:
        """{"kind": "token"} or {"kind": "device", "device": {...}}; None when unauthenticated.

        Evaluated once per request (the first call, normally ``require_auth``) and reused, so a device revoked or a
        token rotated while the request is being handled cannot turn an authenticated request into a crash or a
        different identity half way through."""
        if self._auth_cached is _UNSET:
            self._auth_cached = self._evaluate_auth()
        return self._auth_cached

    def _evaluate_auth(self) -> dict[str, Any] | None:
        context: dict[str, Any] | None = None
        expected = panel_settings().get("CONTROL_PANEL_TOKEN", "").strip()
        supplied = normalize_token(self.headers.get("X-VesselStack-Token") or "")
        if expected and hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8")):
            context = {"kind": "token"}
        else:
            device_token = (self.headers.get("X-VesselStack-Device") or "").strip()
            if device_token:
                store = auth_store()
                device = store.verify_device_token(device_token)
                if not device:
                    require_readable_store(store)
                    device = store.verify_device_token(device_token)
                if device:
                    context = {"kind": "device", "device": device}
        return context

    def authenticated(self) -> bool:
        return self._evaluate_auth() is not None

    def require_auth(self) -> bool:
        """Authenticate once and remember the answer for the rest of this request (see ``auth_context``)."""
        try:
            self._auth_cached = self._evaluate_auth()
        except SignInStoreUnreadable:
            self._auth_cached = None
            self.send_json(503, {"error": STORE_UNREADABLE})
            return False
        if self._auth_cached is not None:
            return True
        self.send_json(401, {"error": "Sign in with the passphrase, or send a valid X-VesselStack-Token header"})
        return False

    def host_allowed(self) -> bool:
        """DNS-rebinding guard: refuse any Host header that does not name this machine (static files included)."""
        if host_allowlist(self.server.server_address).allowed(self.headers.get("Host")):
            return True
        body = b"Misdirected request\n"
        self.send_response(421)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        return False

    def peer_allowed(self) -> bool:
        """Easy mode listens on the boat network only: refuse public peer addresses. This never grants anything."""
        if not easy_sign_in() or vsauth.peer_scope(self.client_address[0]) != "public":
            return True
        self.send_json(403, {"error": "This Control Panel only answers on the boat network."})
        return False

    def forwarded(self) -> bool:
        """A proxy or tunnel added forwarding headers. Only their presence is used, never their values."""
        return any(name.lower() in FORWARDING_HEADERS or name.lower().startswith("x-forwarded") for name in self.headers.keys())

    def boat_network_device(self) -> bool:
        """A signed-in device (not the long token) on this computer or a private network, with an allowed Host."""
        context = self.auth_context()
        return bool(context and context["kind"] == "device"
                    and vsauth.peer_scope(self.client_address[0]) != "public"
                    and host_allowlist(self.server.server_address).allowed(self.headers.get("Host")))

    def gateway_subject(self) -> str:
        return self.current_device_id() or self.gateway_token_id()

    @staticmethod
    def gateway_token_id() -> str:
        token = panel_settings().get("CONTROL_PANEL_TOKEN", "").strip()
        return "token-" + vsauth.token_digest(token) if token else ""

    def gateway_valid(self, subject: str) -> bool:
        if subject.startswith("token-"):
            return subject == self.gateway_token_id()
        return any(d["id"] == subject for d in auth_store().list_devices())

    def gateway_check(self) -> None:
        cfg = gateway.configuration()
        result = None
        if gateway.trusted(cfg, self, check=True) and not self.headers.get("Origin"):
            try:
                result = APP_GRANTS.check(cfg, self.read_payload(), self.gateway_valid)
            except ValueError:
                pass
        self.send_json(200 if result else 403, result or {"error": "Open this app from the Control Panel."})

    def gateway_open(self, payload: dict[str, Any]) -> None:
        cfg = gateway.configuration()
        app = payload.get("app")
        if not gateway.trusted(cfg, self) or not self.headers.get("Origin"):
            self.send_json(403, {"error": "Open the secure Control Panel on the boat’s Wi-Fi first."})
            return
        if not isinstance(app, str) or app not in cfg["apps"] or not any(
                row["id"] == app and row["status"] == "running" for row in apps_catalog()["apps"]):
            raise ValueError("This app isn’t running. Refresh Apps and check its status.")
        subject = self.gateway_subject()
        if not subject:
            raise ValueError("Sign in again.")
        if app == "dockge":
            if not self._check_dockge_passphrase(payload, subject):
                return
        self.send_json(200, APP_GRANTS.issue(cfg, app, subject))

    def _dockge_gateway(self) -> tuple[dict[str, Any], str]:
        cfg = gateway.configuration()
        if not cfg or not gateway.trusted(cfg, self):
            raise ValueError("Open this page through the secure Control Panel on the boat’s Wi-Fi first.")
        try:
            panel_port = int(cfg["panel"])
            configured_port = int(cfg["apps"].get("dockge"))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Secure Dockge access is not configured.") from exc
        if configured_port != 5001:
            raise ValueError("Secure Dockge access is not configured for port 5001.")
        # gateway/main.go rewrites the validated public HTTPS Origin to this
        # loopback Origin before forwarding to the panel.
        expected_origin = f"http://127.0.0.1:{panel_port}"
        if (self.headers.get("Origin") != expected_origin or
                self.headers.get("Host") != f"127.0.0.1:{panel_port}"):
            raise ValueError("Open Dockge from the secure Control Panel.")
        subject = self.gateway_subject()
        if not subject or not self.gateway_valid(subject):
            raise ValueError("Sign in again.")
        return cfg, subject

    def _check_dockge_passphrase(self, payload: dict[str, Any], subject: str) -> bool:
        return self._check_secure_access_passphrase(payload, subject, missing="Set a Control Panel passphrase in Settings before opening Dockge.")

    def _secure_access_local(self) -> bool:
        """Allow setup only from the boat computer or the authenticated gateway."""
        if not self.headers.get("Origin"):
            return False
        try:
            host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
            local = ipaddress.ip_address(str(self.client_address[0])).is_loopback
        except (ValueError, IndexError):
            local, host = False, None
        try:
            private_ip = ipaddress.ip_address(str(self.client_address[0]))
            private_client = any(private_ip in network for network in PRIVATE_NETWORKS)
        except (ValueError, IndexError):
            private_client = False
        return bool((local or private_client) and host and host_allowlist(self.server.server_address).allowed(self.headers.get("Host"))) or gateway.trusted(gateway.configuration(), self)

    def _secure_access_gateway(self) -> dict[str, Any]:
        """Validate the preview gateway's rewritten loopback request for enable."""
        cfg = preview_config(ROOT)
        if not cfg or not gateway.trusted(cfg, self):
            raise ValueError("Open Secure App Access from its secure Control Panel preview.")
        try:
            panel_port = int(cfg.get("panel", DEFAULT_PORT))
        except (TypeError, ValueError) as exc:
            raise ValueError("Secure App Access preview is unavailable.") from exc
        expected = f"127.0.0.1:{panel_port}"
        if self.headers.get("Host") != expected or self.headers.get("Origin") != f"http://{expected}":
            raise ValueError("Open Secure App Access from its secure Control Panel preview.")
        return cfg

    def _check_secure_access_passphrase(self, payload: dict[str, Any], subject: str, *, missing: str = "Set a Control Panel passphrase before enabling secure access.") -> bool:
        store = auth_store()
        easy = store.easy
        if not store.passphrase_set():
            raise ValueError("Set a boat code in Settings, under Sign-in, first." if easy else missing)
        allowed, wait, attempt = LOGIN_THROTTLE.begin(step_up_key(subject, easy), scope="device")
        if not allowed:
            self.send_json(429, {"error": "Too many attempts. Try again later.", "retry_after": wait}, {"Retry-After": str(wait)})
            return False
        if not isinstance(payload.get("passphrase"), str) or not store.check_passphrase(payload["passphrase"]):
            self.send_json(403, {"error": "Check your boat code and try again." if easy else "Check your Control Panel passphrase and try again."})
            return False
        LOGIN_THROTTLE.success(attempt)
        return True

    def secure_access(self, action: str, payload: dict[str, Any]) -> None:
        if action not in {"prepare", "cancel", "enable"}:
            self.send_json(404, {"error": "Not found"})
            return
        if not self._secure_access_local():
            self.send_json(403, {"error": "Open Secure App Access from the boat computer or its private Control Panel."})
            return
        required = {"bind", "mode", "confirmed"}
        if action == "enable":
            required |= {"passphrase"}
            if payload.get("mode") in {"docker", "native"}:
                required.add("accept_signalk")
        if set(payload) != required or payload.get("confirmed") is not True:
            raise ValueError("bind, mode and confirmed=true are required" + (", plus passphrase for enable" if action == "enable" else ""))
        bind, mode = payload.get("bind"), payload.get("mode")
        if not isinstance(bind, str) or not isinstance(mode, str) or not bind or not mode:
            raise ValueError("bind and mode are required")
        if action == "enable":
            self._secure_access_gateway()
            if mode in {"docker", "native"} and payload.get("accept_signalk") is not True:
                raise ValueError("accept_signalk=true is required for managed mode")
            subject = self.gateway_subject()
            if not subject or not self.gateway_valid(subject) or not self._check_secure_access_passphrase(payload, subject):
                return

        def command() -> list[str]:
            current = inspect_access(ROOT)
            if not isinstance(current, dict):
                raise ValueError("Secure App Access status is unavailable.")
            if action in {"prepare", "enable"} and install_in_progress(ROOT):
                raise ValueError("Finish the interrupted installation in Updates first.")
            state = current.get("state")
            if action == "cancel":
                if state != "ready" or current.get("bind") != bind or current.get("mode") != mode:
                    raise ValueError("Refresh the Secure App Access preview and try again.")
            else:
                if state in {"enabled", "unavailable"}:
                    raise ValueError("Secure App Access is already enabled or unavailable.")
                if current.get("blockers"):
                    raise ValueError("Resolve the Secure App Access checks before continuing.")
                addresses = current.get("addresses") or []
                if bind not in addresses:
                    raise ValueError("Choose a detected private boat-network address.")
                if action == "prepare" and (state != "off" or current.get("mode") != mode):
                    raise ValueError("Refresh the Secure App Access status and try again.")
                if action == "enable" and (state != "ready" or current.get("bind") != bind or current.get("mode") != mode):
                    raise ValueError("Refresh the Secure App Access preview and try again.")
                if action == "prepare" and not auth_store().passphrase_set():
                    raise ValueError("Set a Control Panel passphrase before preparing secure access.")
            return ["/usr/bin/python3", "-B", str(Path(__file__).with_name("secure_access.py")), action, str(ROOT), bind, mode]

        operation = OPERATIONS.start("secure access " + action, command)
        self.send_json(202, {"operation": operation})

    def dockge_install(self, payload: dict[str, Any]) -> None:
        global DOCKGE_SETUP
        cfg, subject = self._dockge_gateway()
        if set(payload) != {"passphrase", "accept_host_access"} or not isinstance(payload.get("passphrase"), str) or not payload["passphrase"] or payload.get("accept_host_access") is not True:
            raise ValueError("passphrase and accept_host_access=true are required")
        if not self._check_dockge_passphrase(payload, subject):
            return
        def command() -> list[str]:
            # OperationStore holds the shared lifecycle lock while evaluating
            # this factory, so the status check and fixed command are atomic
            # with respect to updates, backups, and component changes.
            if install_in_progress(ROOT):
                raise ValueError("Finish the interrupted installation in Updates first.")
            status = addon_status().get("dockge", {})
            state = status.get("status") if isinstance(status, dict) else None
            if state not in {"disabled", "missing", "stopped"}:
                raise ValueError("Dockge is already installed or another Dockge operation is running.")
            return [str(CTL), "apps", "dockge", "enable", "--accept-host-access"]

        with DOCKGE_SETUP_LOCK:
            # A failed operation leaves no pending key, so a later attempt can
            # retry. Hold this lock while start() and key assignment complete
            # so two requests cannot race into separate setup hand-offs.
            setup_key = secrets.token_urlsafe(32)
            operation = OPERATIONS.start("install dockge", command)
            DOCKGE_SETUP = {
                "digest": _dockge_setup_digest(setup_key),
                "subject": subject,
                "operation_id": operation["id"],
                "secret": _dockge_setup_digest(str(cfg["secret"])),
                "expires_at": time.monotonic() + 600,
            }
        self.send_json(202, {"operation": operation, "setup_key": setup_key})

    def dockge_setup(self, payload: dict[str, Any]) -> None:
        global DOCKGE_SETUP
        cfg, subject = self._dockge_gateway()
        if set(payload) != {"setup_key"} or not isinstance(payload.get("setup_key"), str) or not payload["setup_key"]:
            raise ValueError("setup_key is required")
        now = time.monotonic()
        with DOCKGE_SETUP_LOCK:
            pending = DOCKGE_SETUP
            if not pending or pending["expires_at"] <= now:
                DOCKGE_SETUP = None
                raise ValueError("Dockge setup has expired. Open Apps > Installed > Open and try again.")
            if (not hmac.compare_digest(pending["digest"], _dockge_setup_digest(payload["setup_key"])) or
                    pending["subject"] != subject or
                    not hmac.compare_digest(pending["secret"], _dockge_setup_digest(str(cfg["secret"])) )):
                raise ValueError("That Dockge setup link is not valid for this sign-in.")
            operation = OPERATIONS.public()
            if operation.get("id") != pending["operation_id"] or operation.get("label") != "install dockge":
                raise ValueError("Dockge installation is no longer available.")
            if operation.get("state") != "succeeded":
                raise ValueError("Wait for Dockge installation to finish, then try again.")
            status = addon_status().get("dockge", {})
            if not isinstance(status, dict) or status.get("status") != "running":
                raise ValueError("Dockge is not running yet. Wait a moment and try again.")
            # Consume before issuing the ticket: retries cannot mint another
            # session, even if the response is interrupted.
            DOCKGE_SETUP = None
        ticket = APP_GRANTS.issue(cfg, "dockge", subject)
        self.send_json(200, {"operation": operation, **ticket})

    def client_ip(self) -> str:
        """The key for the sign-in throttle. Never use it to decide what a client may do.

        Every secure-gateway connection arrives from 127.0.0.1, so the trusted gateway names the real client in
        X-VesselStack-Client. IPv6 clients are grouped by /64, which one device can rotate through at will."""
        peer = str(self.client_address[0])
        if not gateway.trusted(gateway.configuration(), self):
            return peer
        try:
            client = ipaddress.ip_address(str(self.headers.get("X-VesselStack-Client") or "").split("%", 1)[0])
        except ValueError:
            return peer
        if client.version == 6 and client.ipv4_mapped:
            client = client.ipv4_mapped
        return str(client) if client.version == 4 else str(ipaddress.ip_network((client, 64), strict=False))

    def current_device_id(self) -> str | None:
        context = self.auth_context()
        return context["device"]["id"] if context and context["kind"] == "device" else None

    def post_auth_login(self) -> None:
        store = auth_store()
        ip = self.client_ip()
        try:
            payload = self.read_payload()
            require_readable_store(store)
            if not store.passphrase_set():
                self.send_json(409, {"error": "No boat code is set yet. On the boat computer run: sudo vesselstackctl passphrase set boat"
                                     if store.easy else
                                     "Passphrase sign-in is off until a passphrase is set. Use the long token, then set one in Settings."})
                return
            passphrase, remember = payload.get("passphrase"), payload.get("remember", False)
            if not isinstance(passphrase, str) or not passphrase or not isinstance(remember, bool):
                raise ValueError("passphrase (text) and remember (true or false) are required")
            allowed, wait, attempt = LOGIN_THROTTLE.begin(ip)  # checks the limits and counts this attempt in one step
            if not allowed:
                self.send_json(429, {"error": "Too many attempts. Try again later.", "retry_after": wait}, {"Retry-After": str(wait)})
                return
            if not store.check_passphrase(passphrase):
                self.send_json(401, {"error": "That boat code was not accepted." if store.easy else "That passphrase was not accepted."})
                return
            LOGIN_THROTTLE.success(attempt)
            remember = remember or store.easy  # easy mode always remembers the device
            token, device = store.create_device(payload.get("label"), remember)
            result = {"device_token": token, "device_id": device["id"], "expires_at": device["expires"], "remember": remember}
            if store.easy and is_crew_passphrase(passphrase):
                result["note"] = ("Your boat code is also the Boat Chat crew passphrase, so anyone on the crew can open this "
                                  "Control Panel. Change the crew passphrase in Boat Chat, or on the boat computer run: "
                                  "sudo vesselstackctl passphrase set chat")
            self.send_json(200, result)
        except SignInStoreUnreadable:
            self.send_json(503, {"error": STORE_UNREADABLE})
        except vsauth.DeviceLimitError as exc:
            self.send_json(409, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except (vsauth.StoreError, OSError):
            self.send_json(500, {"error": "The sign-in store could not be used."})

    def post_auth_pair(self) -> None:
        """Redeem a pairing code for a remembered device. Same throttle, Origin and Host rules as login."""
        store = auth_store()
        ip = self.client_ip()
        try:
            payload = self.read_payload()
            code_text, label = payload.get("code"), payload.get("label")
            if not isinstance(code_text, str) or not code_text:
                raise ValueError("code (text) is required")
            # Easy mode: opening a link on a device that is already signed in uses nothing up and adds no device.
            if payload.get("from_link") is True and easy_sign_in() and self._evaluate_auth() is not None:
                self.send_json(200, {"already_signed_in": True})
                return
            allowed, wait, attempt = LOGIN_THROTTLE.begin(ip, scope="pairing")
            if not allowed:
                self.send_json(429, {"error": "Too many attempts. Try again later.", "retry_after": wait}, {"Retry-After": str(wait)})
                return
            require_readable_store(store)
            code = vsauth.normalize_pairing_code(code_text)
            result = store.redeem_pairing(code, label) if code else None
            if result is None:
                self.send_json(401, {"error": "That pairing code was not accepted or has expired."})
                return
            LOGIN_THROTTLE.success(attempt)
            token, device = result
            self.send_json(200, {"device_token": token, "device_id": device["id"], "expires_at": device["expires"], "remember": True})
        except SignInStoreUnreadable:
            self.send_json(503, {"error": STORE_UNREADABLE})
        except vsauth.DeviceLimitError as exc:
            self.send_json(409, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except (vsauth.StoreError, OSError):
            self.send_json(500, {"error": "The sign-in store could not be used."})

    def post_auth_pairing(self, payload: dict[str, Any]) -> None:
        """Create a pairing link for the panel or Boat Chat (authenticated)."""
        target, admin = payload.get("for", "panel"), payload.get("admin", False)
        if target not in {"panel", "chat"} or not isinstance(admin, bool) or (admin and target != "chat"):
            raise ValueError('for ("panel" or "chat") and admin (true only with chat) are required')
        label = payload.get("label")
        if label is not None and not isinstance(label, str):
            raise ValueError("label must be text")
        if target == "panel":
            store, bind, port = auth_store(), self.server.server_address[0], int(self.server.server_address[1])
        else:
            store = chat_auth_store()
            endpoint = load_effective_chat_endpoint(ROOT, data=parse_env(VESSEL_ENV).get("VESSELSTACK_DATA"), env=os.environ)
            bind, port = endpoint["host"], endpoint["port"]
        # "ask": a link made only to open Boat Chat; a newer one from the same sign-in replaces it.
        ask = (self.current_device_id() or "panel-token") if payload.get("ask") is True and target == "chat" and not admin else ""
        try:
            admin_code = effective_chat_token("BOAT_CHAT_SETTINGS_TOKEN") if admin else ""
            if admin and not admin_code:
                raise ValueError("Admin pairing needs an admin code: set BOAT_CHAT_SETTINGS_TOKEN in the Boat Chat settings first.")
            binding = store.admin_binding(admin_code, create=True) if admin else ""
            code, expires = store.create_pairing("admin" if admin else "access", label or "", binding, ask)
        except vsauth.HelperLaunchError:
            if target != "chat":
                raise
            command = "sudo vesselstackctl panel-link --for chat" + (" --admin" if admin else "")
            self.send_json(500, {"error": f"The Control Panel could not create a Boat Chat link. On the boat computer, run {command}"})
            return
        host = str(bind).strip().lower()
        addresses = _pairing_addresses(self.connection, host) if vsauth.is_wildcard(host) else []
        links = vsauth.pairing_urls(code, str(bind), port, addresses=addresses)
        cfg = gateway.configuration()
        if target == "panel" and gateway.trusted(cfg, self):
            links = {"urls": [f"https://{cfg['prefix']}.local:9443/#pair={code}"], "tunnel": False}
        self.send_json(200, {"url": links["urls"][0], "urls": links["urls"], "tunnel": links["tunnel"], "code": vsauth.format_pairing_code(code),
                             "expires_at": expires, "modules": vsauth.qr_matrix(links["urls"][0]), "for": target, "admin": admin})

    def post_auth(self, path: str, payload: dict[str, Any]) -> None:
        store = auth_store()
        context = self.auth_context() or {}
        current = self.current_device_id()
        try:
            if path == "/api/auth/logout":
                APP_GRANTS.revoke(self.gateway_subject())
                _clear_dockge_setup()
                if current:
                    store.revoke(current)
                self.send_json(200, {"ok": True, "revoked": bool(current)})
            elif path == "/api/auth/devices/revoke":
                target = payload.get("id")
                if target == "all":
                    count = store.revoke_all()
                    _clear_dockge_setup()
                    self.send_json(200, {"ok": True, "revoked": count, "revoked_current": current is not None})
                elif isinstance(target, str) and target:
                    found = store.revoke(target)
                    if not found:
                        self.send_json(404, {"error": "No such signed-in device"})
                        return
                    _clear_dockge_setup()
                    self.send_json(200, {"ok": True, "revoked": 1, "revoked_current": target == current})
                else:
                    raise ValueError('id (a device id or "all") is required')
            elif path == "/api/auth/pairing":
                self.post_auth_pairing(payload)
            elif path == "/api/auth/passphrase":
                new = payload.get("new")
                before = store.current_hash()  # authorization and the write both hinge on this one read (compare-and-set)
                if before is not None and context.get("kind") != "token":
                    # A signed-in device's wrong current passphrase backs off that device only (AUTH-M1); it never
                    # counts toward the global passphrase lockout that guards sign-in for everyone.
                    signed_in = context.get("device") if context.get("kind") == "device" else None
                    if signed_in and signed_in.get("id"):
                        allowed, wait, attempt = LOGIN_THROTTLE.begin(step_up_key(signed_in["id"], store.easy), scope="device")
                    else:
                        allowed, wait, attempt = LOGIN_THROTTLE.begin(self.client_ip())
                    if not allowed:
                        self.send_json(429, {"error": "Too many attempts. Try again later.", "retry_after": wait}, {"Retry-After": str(wait)})
                        return
                    if not store.check_passphrase(payload.get("current")):
                        self.send_json(401, {"error": "The current boat code was not accepted.", "reason": "current_passphrase"}
                                       if store.easy else {"error": "The current passphrase was not accepted."})
                        return
                    LOGIN_THROTTLE.success(attempt)
                try:
                    checked = vsauth.check_new_code(new) if store.easy else vsauth.check_new_passphrase(new)
                    # Connected AI apps are removed with the change itself; it stands either way.
                    with vsauth.panel_passphrase_change(store) as apps:
                        revoked = store.set_passphrase(checked, keep_device=current, expect_hash=before)
                except vsauth.PassphraseChanged:
                    self.send_json(409, {"error": "passphrase changed, try again"})
                    return
                APP_GRANTS.revoke()
                _clear_dockge_setup()
                result: dict[str, Any] = {"ok": True, "revoked_others": revoked}
                if store.easy:
                    try:
                        chat_auth_store().set_owner_hash(store.current_hash())
                    except (vsauth.AuthError, vsauth.StoreError, OSError):
                        result["note"] = ("The boat code changed here, but Boat Chat did not get it. On the boat computer run: "
                                          "sudo vesselstackctl passphrase sync boat")
                # The new passphrase stands whatever happens here; the owner is told if an app may still connect.
                left = ""
                if apps.left:
                    left = agent_mcp.PASSPHRASE_BLOCKED if apps.blocked else agent_mcp.PASSPHRASE_NOT_REVOKED
                if left:
                    changed = "Your boat code changed." if store.easy else "Your passphrase changed."
                    result["note"] = " ".join(part for part in (result.get("note"), changed, left) if part)
                self.send_json(200, result)
            else:
                self.send_json(404, {"error": "Not found"})
        except (vsauth.AuthError, ValueError) as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except (vsauth.StoreError, OSError):
            self.send_json(500, {"error": "The sign-in store could not be used."})

    def read_payload(self) -> dict[str, Any]:
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > 1024 * 1024:
            raise ValueError("Request is too large")
        try:
            raw = self.rfile.read(length).decode("utf-8")
        except TimeoutError as exc:  # socket.timeout is TimeoutError on this Python
            raise RequestTimeout() from exc
        except UnicodeDecodeError as exc:
            raise ValueError("request body must be valid UTF-8") from exc
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            raise ValueError("JSON object required")
        return payload

    def address_payload(self) -> dict[str, Any]:
        """The addresses to bookmark, and a QR code of the first. Address only: never a code or token."""
        cfg = gateway.configuration()
        if gateway.trusted(cfg, self):
            urls = [f"https://{cfg['prefix']}.local:9443/"]
        else:
            host, port = str(self.server.server_address[0]), int(self.server.server_address[1])
            bind = host.strip().lower()
            addresses = _pairing_addresses(self.connection, bind) if vsauth.is_wildcard(bind) else []
            links = vsauth.pairing_urls("x", host, port, addresses=addresses)
            # A listener on this computer only has no address another device could open.
            urls = [] if links["tunnel"] else [url.split("#", 1)[0] for url in links["urls"]
                                               if not url.startswith("http://127.")]
        return {"urls": urls, "modules": vsauth.qr_matrix(urls[0]) if urls else []}

    def configuration_payload(self) -> dict[str, Any]:
        result = public_configuration()
        if easy_sign_in():
            result.update(access_mode=vsauth.EASY_MODE, transport_allowed=self.provider_transport_allowed())
        return result

    def provider_edit_allowed(self, updates: dict[str, Any]) -> bool:
        if not PROVIDER_EDIT_KEYS.intersection(updates):
            return True
        return self.provider_transport_allowed()

    def provider_transport_allowed(self) -> bool:
        """AI keys travel only from the boat computer itself or through the trusted secure Control Panel."""
        try:
            loopback = ipaddress.ip_address(str(self.client_address[0])).is_loopback
        except (ValueError, IndexError):
            loopback = False
        if easy_sign_in():
            if gateway.trusted(gateway.configuration(), self):
                return True
            return not self.forwarded() and (loopback or self.boat_network_device())
        return loopback or gateway.trusted(gateway.configuration(), self)

    def static_target(self, path: str) -> Path | None:
        if path == "/":
            return STATIC_ROOT / "index.html"
        candidate = (STATIC_ROOT / urllib.parse.unquote(path.lstrip("/"))).resolve()
        try:
            candidate.relative_to(STATIC_ROOT.resolve())
        except ValueError:
            return None
        return candidate

    def send_static(self, target: Path | None) -> None:
        if target is None or not target.is_file():
            self.send_error(404)
            return
        content_type = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml"}.get(target.suffix, "application/octet-stream")
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin" if gateway.trusted(gateway.configuration(), self) else "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_displays(self, path: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            if path == "/api/displays":
                only = query.get("id", [None])[0]
                self.send_json(200, display_details(valid_display_id(only) if only is not None else None))
            elif path == "/api/displays/themes":
                self.send_json(200, run_display_tool(["themes", "--json"]))
            elif path == "/api/displays/catalog":
                live = query.get("live", [""])[0]
                if live not in {"", "0", "1"}:
                    raise ValueError("live must be 0 or 1")
                self.send_json(200, display_catalog(live == "1"))
            elif path == "/api/displays/serial-ports":
                self.send_json(200, run_display_tool(["serial-ports", "--json"]))
            elif path == "/api/displays/history":
                self.send_json(200, run_display_tool(["history", "--json"]))
            else:
                self.send_json(404, {"error": "Not found"})
        except ValueError as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except DisplayToolError as exc:
            self.send_json(exc.status, {"error": exc.message, "errors": exc.errors, "code": exc.code})
        except Exception:
            self.send_json(500, {"error": "The display tool failed unexpectedly."})

    def post_displays(self, path: str, payload: dict[str, Any]) -> None:
        """POST /api/displays/{save,deploy,restore,rollback}: fixed argv, validated input, nothing secret."""
        try:
            if path == "/api/displays/save":
                self.send_json(200, display_save(payload))
            elif path == "/api/displays/restore":
                self.send_json(200, display_restore(payload))
            elif path == "/api/displays/deploy":
                self.send_json(202, start_display_upload("deploy", payload))
            elif path == "/api/displays/rollback":
                self.send_json(202, start_display_upload("rollback", payload))
            else:
                self.send_json(404, {"error": "Not found"})
        except ValueError as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except DisplayToolError as exc:
            self.send_json(exc.status, {"error": exc.message, "errors": exc.errors, "code": exc.code})
        except Exception:
            self.send_json(500, {"error": "The display tool failed unexpectedly."})

    def ai_test(self, payload: dict[str, Any]) -> None:
        """POST /api/ai/test: check the request, then let Boat Chat try it. Saves nothing and logs nothing typed."""
        if not self.provider_transport_allowed():
            self.send_json(403, {"error": self.locked_message("AI keys may be tested only from the boat computer or its trusted secure Control Panel.")})
            return
        try:
            request = ai_test_request(payload)
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
            return
        if not AI_TEST_LOCK.acquire(blocking=False):
            self.send_json(429, {"error": "A test is already running. Wait for it to finish.", "retry_after": 5})
            return
        try:
            now = time.monotonic()
            AI_TEST_TIMES[:] = [moment for moment in AI_TEST_TIMES if now - moment < 60]
            if len(AI_TEST_TIMES) >= AI_TEST_PER_MINUTE:
                wait = max(1, int(60 - (now - AI_TEST_TIMES[0])) + 1)
                self.send_json(429, {"error": f"Too many tests. Try again in {wait} seconds.", "retry_after": wait})
                return
            AI_TEST_TIMES.append(now)
            try:
                result = ai_forward_test(request)
            except Exception as exc:  # never let a request that holds a key reach the generic error log
                logging.getLogger(__name__).error("AI connection test failed: exception=%s", type(exc).__name__)
                self.send_json(500, {"error": "The Control Panel could not run the test. Please try again."})
                return
            self.send_json(200, result)
        finally:
            AI_TEST_LOCK.release()

    def lifecycle_slot_or_busy(self):
        """The lifecycle slot, or None after answering 409 when VesselStack is busy."""
        try:
            return take_lifecycle_slot()
        except (ValueError, OSError, LifecycleLockError):
            self.send_json(409, {"error": "VesselStack is busy. Try saving again in a moment."})
            return None

    def post_equipment(self, path: str, payload: dict[str, Any]) -> None:
        config = ROOT / "config"
        readings = None
        try:
            if path.endswith("/pin"):
                # Network reads happen before the lifecycle slot is taken, so a slow feed never holds the slot.
                _, _, existing = equipment_registry.selection(equipment_registry.load(config), payload)
                if existing is None:
                    kind = payload.get("kind")
                    readings = equipment_discover(parse_env(VESSEL_ENV), kind)["candidates"]
        except ValueError as exc:
            self.send_json(400, {"error": plain_error(exc)})
            return
        except OSError:
            self.send_json(503, {"error": "The equipment registry could not be opened."})
            return
        slot = self.lifecycle_slot_or_busy()
        if slot is None:
            return
        try:
            document = equipment_registry.load(config)
            if path.endswith("/draft"):
                saved = equipment_registry.draft(document, payload)
                equipment_registry.write(config, document)
                response = {"ok": True, "draft": saved}
            elif path.endswith("/unpin"):
                record = equipment_registry.unpin(document, payload.get("id"))
                equipment_registry.write(config, document)
                response = {"ok": True, "equipment": record, "dashboard_pending": not sync_equipment_dashboard(slot)}
            else:
                signature, request_id, record = equipment_registry.selection(document, payload)
                if record is None:
                    selected = next((item for item in readings or [] if item["id"] == signature[2]), None)
                    record = equipment_registry.pin(document, signature, request_id, selected)
                    equipment_registry.write(config, document)
                response = {"ok": True, "equipment": record, "dashboard_pending": not sync_equipment_dashboard(slot)}
            self.send_json(200, response)
        except ValueError as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except OSError:
            self.send_json(503, {"error": "The equipment registry could not be saved."})
        finally:
            release_lifecycle_slot(slot)

    def post_owner_setup(self, path: str, payload: dict[str, Any]) -> None:
        slot = self.lifecycle_slot_or_busy()
        if slot is None:
            return
        try:
            if path.endswith("/draft"):
                self.send_json(200, {"ok": True, "draft": owner_setup_save_draft(ROOT, payload)})
            else:
                owner_setup_clear_draft(ROOT)
                self.send_json(200, {"ok": True})
        except ValueError as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except OSError:
            self.send_json(503, {"error": "The setup choice could not be saved."})
        finally:
            release_lifecycle_slot(slot)

    def do_GET(self) -> None:
        self._auth_cached = _UNSET
        if not self.host_allowed() or not self.peer_allowed():
            return
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/") and vsauth.strict_signout_pending(ROOT):
            self.send_json(503, {"error": "Sign-in is temporarily unavailable while the previous session is being cleared."})
            return
        if path == "/health":
            self.send_json(200, {"ok": True, "version": RUNNING_IDENTITY["running_version"], "boot_id": RUNNING_IDENTITY["boot_id"]})
            return
        if path == "/api/auth/status":
            # Strict replies keep their old shape: a missing access_mode means strict.
            mode = {"access_mode": vsauth.EASY_MODE} if easy_sign_in() else {}
            try:
                require_readable_store(auth_store())
            except SignInStoreUnreadable:
                self.send_json(503, {"error": STORE_UNREADABLE, **mode})
                return
            self.send_json(200, {"passphrase_set": auth_store().passphrase_set(), **mode})
            return
        if path.startswith("/api/"):
            if not self.require_auth():
                return
            if path == "/api/auth/devices":
                store = auth_store()
                self.send_json(200, {"devices": store.list_devices(self.current_device_id()), "max_devices": vsauth.MAX_DEVICES, "passphrase_set": store.passphrase_set(), "via": (self.auth_context() or {}).get("kind", "token")})
            elif path == "/api/secure-access":
                result = dict(inspect_access(ROOT))
                state = result.get("state")
                cfg = preview_config(ROOT) if state == "ready" else gateway.configuration() if state == "enabled" else None
                result["secure"] = bool(cfg and gateway.trusted(cfg, self))
                result["passphrase_set"] = bool(auth_store().passphrase_set())
                setup_url = result.get("setup_url")
                if isinstance(setup_url, str) and setup_url:
                    result["modules"] = vsauth.qr_matrix(setup_url)
                self.send_json(200, result)
            elif path == "/api/address":
                try:
                    self.send_json(200, self.address_payload())
                except (vsauth.StoreError, OSError, ValueError):
                    self.send_json(503, {"error": "The boat’s address could not be read."})
            elif path == "/api/agent/changes":
                self.get_agent_changes()
            elif path == "/api/agent/changes/heater-candidates":
                self.send_json(*agent_changes.heater_candidates(AGENT_WRITE_SOCKET))
            elif path == "/api/agent/mcp":
                self.get_agent_mcp()
            elif path == "/api/config":
                self.send_json(200, self.configuration_payload())
            elif path in {"/api/equipment", "/api/equipment/discover"}:
                try:
                    if path.endswith("/discover"):
                        kind = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("kind", ["battery"])[0]
                        settings = parse_env(VESSEL_ENV)
                        response = equipment_discover(settings, kind)
                        response["candidates"] = [display_reading(item, settings) for item in response.get("candidates", [])]
                    else:
                        response = equipment_registry.public(equipment_registry.load(ROOT / "config"))
                    self.send_json(200, response)
                except ValueError as exc:
                    self.send_json(400, {"error": plain_error(exc)})
                except OSError:
                    self.send_json(503, {"error": "The equipment registry could not be opened."})
            elif path == "/api/owner-setup":
                try:
                    settings = parse_env(VESSEL_ENV)
                    data_dir = settings.get("VESSELSTACK_DATA", "")
                    if not data_dir:
                        raise ValueError("The local data directory is not configured.")
                    try:
                        registry = equipment_registry.public(equipment_registry.load(ROOT / "config"))
                    except (OSError, ValueError):
                        # A damaged optional pin registry must not prevent the
                        # owner from opening setup and repairing the registry.
                        registry = {"equipment": []}
                    self.send_json(200, owner_setup_read(ROOT, data_dir, settings, discover=setup_observations,
                                                         env=child_environment(), pinned=registry.get("equipment", [])))
                except ValueError as exc:
                    self.send_json(409, {"error": str(exc), "code": "owner_setup_state"})
                except (OSError, http.client.HTTPException):
                    self.send_json(503, {"error": "The local setup checks could not be completed."})
                except Exception:
                    self.send_json(500, {"error": "The local setup checks failed unexpectedly."})
            elif path == "/api/first-run":
                try:
                    self.send_json(200, first_run_status())
                except Exception:
                    self.send_json(500, {"error": "The setup checklist could not be checked.", "code": "first_run_failed"})
            elif path == "/api/status":
                try:
                    persisted = public_operation(ROOT)
                    installed = installed_version(ROOT)
                    incomplete = install_in_progress(ROOT)
                except ValueError as exc:
                    self.send_json(503, update_state_error(exc))
                    return
                memory = OPERATIONS.public()
                operation = memory if memory.get("state") == "running" else max((persisted, memory), key=lambda item: int(item.get("finished_at") or item.get("started_at") or 0))
                vessel = parse_env(VESSEL_ENV)
                facts = STATUS_CACHE.get(status_system_facts)
                payload = {"components": facts["components"], "operation": with_summary(operation), "installed_version": installed, "boat_name": vessel.get("BOAT_NAME", ""), "backup": facts["backup"], "remote": remote_status(), "restart_needed": restart_needed(), "install_incomplete": incomplete, **RUNNING_IDENTITY}
                self.send_json(200, payload)
            elif path == "/api/boat-status":
                self.send_json(200, BOAT_STATUS_CACHE.get(read_boat_status))
            elif path == "/api/containers":
                try:
                    inventory = container_snapshot()
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    self.send_json(503, {"error": "Couldn’t check containers. Wait a moment and refresh."})
                    return
                self.send_json(200, inventory)
            elif path == "/api/apps":
                catalog = apps_catalog()
                cfg = gateway.configuration()
                trusted_gateway = gateway.trusted(cfg, self)
                dockge = next((row for row in catalog["apps"] if row.get("id") == "dockge"), None)
                if dockge is not None:
                    try:
                        configured = bool(cfg and trusted_gateway and int(cfg.get("apps", {}).get("dockge")) == 5001)
                    except (TypeError, ValueError):
                        configured = False
                    passphrase_set = bool(configured and auth_store().passphrase_set())
                    dockge["dockge_passphrase_set"] = passphrase_set
                    dockge["dockge_install"] = bool(passphrase_set and dockge.get("status") in {"disabled", "missing", "stopped"} and not install_in_progress(ROOT))
                catalog["gateway"] = gateway.describe(cfg, gateway.trusted(cfg, self), catalog["apps"])
                self.send_json(200, catalog)
            elif path.startswith("/api/apps/") and path.endswith("/details"):
                app_id = urllib.parse.unquote(path[len("/api/apps/"):-len("/details")].strip("/"))
                if app_id not in apps_catalog_module.allowed_ids():
                    self.send_json(404, {"error": "Unknown app"})
                    return
                self.send_json(200, app_details(app_id))
            elif path == "/api/backups":
                self.get_backups()
            elif path == "/api/backup-preflight":
                self.send_json(200, backup_preflight())
            elif path == "/api/operation":
                try:
                    persisted = public_operation(ROOT)
                except ValueError as exc:
                    self.send_json(503, update_state_error(exc))
                    return
                memory = OPERATIONS.public()
                self.send_json(200, with_summary(memory if memory.get("state") == "running" else max((persisted, memory), key=lambda item: int(item.get("finished_at") or item.get("started_at") or 0))))
            elif path == "/api/releases":
                channel = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("channel", ["stable"])[0]
                if channel not in {"stable", "lab"}:
                    self.send_json(400, {"error": "channel must be stable or lab"})
                    return
                try:
                    catalog = release_catalog(channel, ROOT, running_version=RUNNING_IDENTITY["running_version"])
                except Exception:
                    self.send_json(502, {"error": "Release catalog unavailable; please retry."})
                    return
                self.send_json(200, catalog)
            elif path.startswith("/api/displays"):
                self.send_displays(path)
            else:
                self.send_json(404, {"error": "Not found"})
            return
        self.send_static(self.static_target(path))

    def backup_secure(self) -> bool:
        # Forwarded headers are not evidence of TLS. Trust only our authenticated
        # gateway or a direct browser on loopback (including a local SSH tunnel).
        host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
        local = host in {"localhost", "127.0.0.1", "::1"} and self.client_address[0] in {"::1", "127.0.0.1"}
        if easy_sign_in():
            if gateway.trusted(gateway.configuration(), self):
                return True
            return not self.forwarded() and (local or self.boat_network_device())
        return local or gateway.trusted(gateway.configuration(), self)

    def changes_secure(self) -> bool:
        """Approvals and tokens travel only where backups may."""
        return self.backup_secure()

    def heater_allow_secure(self) -> bool:
        """Allowing a heater: the trusted secure Control Panel, or a browser on the boat computer itself.
        Narrower than changes_secure(): easy sign-in does not open it to the boat network."""
        if gateway.trusted(gateway.configuration(), self):
            return True
        if self.headers.get("X-VesselStack-Gateway") is not None:
            return False  # a preview or stale gateway reaches us over loopback: it is not the boat computer
        try:
            host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
        except ValueError:
            return False
        return (not self.forwarded() and host in {"localhost", "127.0.0.1", "::1"}
                and self.client_address[0] in {"::1", "127.0.0.1"})

    def locked_message(self, strict: str) -> str:
        if easy_sign_in():
            return "Sign in with your boat code on the boat network, or use the Control Panel on the boat computer itself."
        return strict

    def get_agent_changes(self) -> None:
        result = agent_changes.overview(AGENT_WRITE_SOCKET, CTL, child_environment())
        state = ai_page_state()
        result.update(secure=self.changes_secure(), token_allowed=self.provider_transport_allowed(),
                      allow_secure=self.heater_allow_secure(),
                      passphrase_set=bool(auth_store().passphrase_set()), job=AGENT_JOB.state(),
                      lookups={"tools": state["tools"], "paused": state["paused"]})
        self.send_json(200, result)

    def post_agent_changes(self, route: str, payload: dict[str, Any]) -> None:
        """POST /api/agent/changes/...: an Origin header and a secure page, then an exact body."""
        # Before the passphrase is read or anything is asked of the write service.
        if route == "allow-heater" and not (self.headers.get("Origin") and self.heater_allow_secure()):
            note = agent_changes.ALLOW_EASY_NOTE if easy_sign_in() else ""
            self.send_json(403, {"error": agent_changes.ALLOW_NOT_SECURE + note, "reason": "not_secure"})
            return
        if not self.headers.get("Origin") or not self.changes_secure():
            self.send_json(403, {"error": self.locked_message(agent_changes.NOT_SECURE)})
            return

        def confirm(missing: str) -> bool:
            subject = self.gateway_subject()
            if not subject:
                raise ValueError("Sign in again.")
            return self._check_secure_access_passphrase(payload, subject, missing=missing)

        if route == "approve":
            answer = agent_changes.approve(payload, AGENT_WRITE_SOCKET, confirm)
        elif route == "reject":
            answer = agent_changes.reject(payload, AGENT_WRITE_SOCKET)
        elif route == "undo":
            answer = agent_changes.undo(payload, AGENT_WRITE_SOCKET)
        elif route == "reset-limit":
            answer = agent_changes.reset_limit(payload, AGENT_WRITE_SOCKET, confirm)
        elif route == "allow-heater":
            answer = agent_changes.allow_heater(payload, AGENT_WRITE_SOCKET, confirm)
        elif route == "disallow-heater":
            answer = agent_changes.disallow_heater(payload, AGENT_WRITE_SOCKET)
        elif route == "token":
            if not self.provider_transport_allowed():
                answer = 403, {"error": self.locked_message("Enter the token only on the boat computer or its trusted secure Control Panel.")}
            else:
                answer = agent_changes.save_token(payload, CTL, child_environment())
        elif route in {"enable", "disable"}:
            answer = agent_changes.switch(route, payload, AGENT_JOB, CTL, child_environment(), agent_lookups)
        else:
            answer = 404, {"error": "Not found"}
        if answer is not None:
            if easy_sign_in() and "error" in answer[1]:
                answer = answer[0], {**answer[1], "error": answer[1]["error"].replace("Control Panel passphrase", "boat code")}
            self.send_json(*answer)

    def get_agent_mcp(self) -> None:
        result = agent_mcp.status(CTL, child_environment())
        result.update(secure=self.changes_secure(), allow_secure=self.heater_allow_secure(),
                      passphrase_set=bool(auth_store().passphrase_set()), job=AGENT_MCP_JOB.state())
        self.send_json(200, result)

    def post_agent_mcp(self, route: str, payload: dict[str, Any]) -> None:
        """POST /api/agent/mcp/...: an Origin header always.  Giving or widening access also needs the place a heater
        may be allowed from and the passphrase; removing it needs only where an approval may be made."""
        if route not in {"add", "revoke", "switch"}:
            self.send_json(404, {"error": "Not found"})
            return
        mode = payload.get("mode") if route == "switch" else None
        if route == "switch" and mode not in agent_mcp.MODES:
            raise ValueError("mode must be off, read or propose")
        widens = route == "add" or mode in {"read", "propose"}
        # Before the passphrase is read or anything is run.
        if widens and not (self.headers.get("Origin") and self.heater_allow_secure()):
            note = agent_changes.ALLOW_EASY_NOTE if easy_sign_in() else ""
            self.send_json(403, {"error": agent_mcp.NOT_SECURE + note, "reason": "not_secure"})
            return
        if not self.headers.get("Origin") or not self.changes_secure():
            self.send_json(403, {"error": self.locked_message(agent_changes.NOT_SECURE), "reason": "not_secure"})
            return
        if route == "revoke":
            self.send_json(*agent_mcp.revoke(payload, vsauth.apps_directory(), child_environment()))
            return
        expected = {"name", "days", "passphrase"} if route == "add" else {"mode", "passphrase"} if widens else {"mode"}
        with_lookups = payload.get("with_lookups", False) if route == "switch" and widens else False
        if with_lookups is not False:
            expected = expected | {"with_lookups"}
        if set(payload) != expected or type(with_lookups) is not bool:
            raise ValueError("That request was not accepted. Reload this page and try again.")
        wanted = agent_mcp.valid_add(payload) if route == "add" else None
        if route == "add" and wanted is None:
            status, message = agent_mcp.REFUSED["bad_name" if payload.get("days") in agent_mcp.DAYS else "bad_days"]
            self.send_json(status, {"error": message, "reason": "refused"})
            return
        if widens:
            subject = self.gateway_subject()
            if not subject:
                raise ValueError("Sign in again.")
            record = vsauth.panel_record(auth_store())  # before the check, to see a change made from here on
            if not self._check_secure_access_passphrase(payload, subject, missing="Set a Control Panel passphrase in Settings before connecting your own AI app."):
                return
        if route == "add":
            status, answer = agent_mcp.add(wanted[0], wanted[1], CTL, child_environment())
            # No lock is held across the slow add; the passphrase is looked at again instead. A change written
            # after this look finds the new app in the list and removes it (vsauth.panel_passphrase_change).
            directory = vsauth.apps_directory()
            changed = vsauth.panel_record(auth_store()) != record
            if status == 200 and (vsauth.apps_removal_pending(directory) or changed):
                status, answer = agent_mcp.withdraw(answer, "boat code" if easy_sign_in() else "passphrase",
                                                    directory, child_environment(),
                                                    not changed and vsauth.apps_blocked(directory))
            self.send_json(status, answer)
        else:
            self.send_json(*agent_mcp.switch(mode, AGENT_MCP_JOB, CTL, child_environment(), with_lookups))

    def get_backups(self) -> None:
        status = backup_status()
        # A saved change may still be awaiting Apply. Show the running timer
        # even when the saved plan says off.
        if status["schedule"] == "off":
            code, next_run = command_output(["systemctl", "show", "vesselstack-backup.timer",
                                             "-p", "NextElapseUSecRealtime", "--value"], timeout=3)
            if code == 0 and next_run and next_run != "n/a":
                status["next_run"] = next_run[:48]
        listing = backup_archives.inventory(*backup_locations(status))
        listing["destinations"] = backup_destinations()
        for item in listing["archives"]:
            item["restorable"] = bool(backup_recovery.receipt(item.pop("filename")))
            if status["mount"] == "system_disk":
                item["location"] = "system"
        self.send_json(200, dict(listing, status=status, secure=self.backup_secure(),
                                 restore_state=backup_recovery.state()))

    def post_backup(self, action: str, payload: dict[str, Any]) -> None:
        if action not in {"verify", "download", "delete", "restore"}:
            self.send_json(404, {"error": "Unknown backup action."})
            return
        if not self.headers.get("Origin") or not self.backup_secure():
            self.send_json(403, {"error": self.locked_message("Use the secure Control Panel on boat Wi-Fi or open it on the boat computer.")})
            return
        needs_code = action in {"download", "restore"} and easy_sign_in()
        allowed_keys = {"id", "confirmation"} | ({"passphrase"} if needs_code else set())
        if not isinstance(payload.get("id"), str) or set(payload) - allowed_keys:
            raise ValueError("Choose one backup from the list.")
        if action != "verify" and payload.get("confirmation") != action.upper():
            raise ValueError("Confirm this action before continuing.")
        if needs_code and not self._check_secure_access_passphrase(payload, self.gateway_subject()):
            return
        slot = take_lifecycle_slot()
        streaming = False
        sign_in_warning: dict[str, Any] = {}
        try:
            with backup_archives.open_archive(*backup_locations(backup_status()), payload["id"]) as archive:
                if action == "delete":
                    archive.delete()
                    message = "Backup deleted."
                elif not archive.verify() or not verify_for_recovery(archive):
                    raise ValueError("This backup failed verification. Keep your other copies and make a new backup.")
                elif action == "restore":
                    if install_in_progress(ROOT):
                        raise ValueError("Finish the interrupted installation or use recovery on the boat computer.")
                    target = backup_recovery.stage(archive)
                    # The detached restore takes the shared lifecycle lock itself.
                    release_lifecycle_slot(slot)
                    slot = None
                    backup_recovery.launch(target, CTL, ROOT, VESSEL_ENV)
                    self.send_json(202, {"ok": True, "message": "Recovery requested. Reconnect after services restart."})
                    return
                elif action == "download":
                    # The open descriptor pins this copy even if retention runs.
                    # A slow client must not prevent scheduled maintenance.
                    release_lifecycle_slot(slot)
                    slot = None
                    archive.file.seek(0)
                    streaming = True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="{archive.path.name[:-7]}.zip"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    self.end_headers()
                    archive.export(self.wfile)
                    return
                else:
                    message = "Checksum and archive contents checked."
                    sign_in_warning = restore_sign_in_warning(archive)
        except OSError as exc:
            if streaming:
                self.close_connection = True
                return
            raise ValueError("This copy is unavailable or has changed. Check the drive and refresh the list.") from exc
        finally:
            if slot is not None:
                release_lifecycle_slot(slot)
        invalidate_status_caches()  # a deleted backup changes the backup summary
        self.send_json(200, {"ok": True, "message": message, **sign_in_warning})

    def do_POST(self) -> None:
        self._auth_cached = _UNSET
        if not self.host_allowed() or not self.peer_allowed():
            return
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/") and vsauth.strict_signout_pending(ROOT):
            self.send_json(503, {"error": "Sign-in is temporarily unavailable while the previous session is being cleared."})
            return
        origin = self.headers.get("Origin")
        if path in {"/api/auth/login", "/api/auth/passphrase", "/api/auth/pair", "/api/auth/pairing"} and not origin:
            # Sign-in changes must come from a page that names its origin, whichever credential it carries.
            self.send_json(403, {"error": "request origin is not allowed"})
            return
        if origin:
            try:
                parsed = urllib.parse.urlsplit(origin)
                expected = urllib.parse.urlsplit(f"//{self.headers.get('Host', '')}")
                if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                    raise ValueError
                if parsed.hostname.lower() != (expected.hostname or "").lower() or parsed.port != expected.port:
                    raise ValueError
            except (ValueError, UnicodeError):
                self.send_json(403, {"error": "request origin is not allowed"})
                return
        if path == "/api/gateway/check":
            self.gateway_check()
            return
        if path == "/api/auth/login":
            self.post_auth_login()
            return
        if path == "/api/auth/pair":
            self.post_auth_pair()
            return
        if not self.require_auth():
            return
        if (self.auth_context() or {}).get("kind") == "device" and not origin:
            # Device tokens ride in a header a page could be tricked into sending; insist the browser names its origin.
            self.send_json(403, {"error": "request origin is not allowed"})
            return
        try:
            payload = self.read_payload()
            if path.startswith("/api/backups/"):
                self.post_backup(path[len("/api/backups/"):], payload)
                return
            if path == "/api/apps/dockge/install":
                self.dockge_install(payload)
                return
            if path.startswith("/api/secure-access/"):
                self.secure_access(path[len("/api/secure-access/"):], payload)
                return
            if path == "/api/apps/dockge/setup":
                self.dockge_setup(payload)
                return
            if path == "/api/apps/open":
                self.gateway_open(payload)
                return
            if path.startswith("/api/auth/"):
                self.post_auth(path, payload)
                return
            if path.startswith("/api/agent/mcp/"):
                self.post_agent_mcp(path[len("/api/agent/mcp/"):], payload)
                return
            if path.startswith("/api/agent/changes/"):
                self.post_agent_changes(path[len("/api/agent/changes/"):], payload)
                return
            if path.startswith("/api/displays/"):
                self.post_displays(path, payload)
                return
            if path in {"/api/equipment/draft", "/api/equipment/pin", "/api/equipment/unpin"}:
                self.post_equipment(path, payload)
                return
            if path in {"/api/ports/check", "/api/ports/resolve"}:
                self.send_json(200, port_review(payload, path == "/api/ports/resolve"))
                return
            if path == "/api/ai/test":
                self.ai_test(payload)
                return
            if path == "/api/config":
                updates = payload.get("settings", payload)
                if not isinstance(updates, dict):
                    raise ValueError("settings object required")
                if not self.provider_edit_allowed(updates):
                    self.send_json(403, {"error": self.locked_message("AI provider settings may be changed only from the boat computer or its trusted secure Control Panel.")})
                    return
                if not self.backup_secure() and lowers_backup_keep(updates):
                    self.send_json(403, {"error": self.locked_message("Lower the number of backups to keep only on the boat computer or its trusted secure Control Panel.")})
                    return
                notes: list[str] = []
                backup = update_configuration(updates, notes)
                self.send_json(200, {"ok": True, "backup": backup, "notes": notes, "configuration": self.configuration_payload(), "restart_note": "Choose Apply to put your saved settings into effect. To restart the Control Panel, open Repair and choose Restart Control Panel."})
                return
            if path in {"/api/owner-setup/draft", "/api/owner-setup/clear"}:
                self.post_owner_setup(path, payload)
                return
            if path == "/api/action":
                action = str(payload.get("action", ""))
                if payload.get("backup") is not None and action not in {"update", "update-release", "backup"}:
                    raise ValueError("backup choices apply only to backups and updates")
                if action == "restart-panel":
                    slot = take_lifecycle_slot()
                    try:
                        result = start_detached("restart-panel", ROOT, RUNNING_IDENTITY)
                        invalidate_status_caches()
                    finally:
                        release_lifecycle_slot(slot)
                    self.send_json(202, result); return
                if action == "update-release":
                    channel = str(payload.get("channel", "")); release_id = payload.get("release_id")
                    if channel not in {"stable", "lab"} or not isinstance(release_id, int) or isinstance(release_id, bool):
                        raise ValueError("release_id and channel are required")
                    if OPERATIONS.public().get("state") == "running":
                        raise ValueError("Another operation is already running")
                    choice = request_backup_choice(payload)
                    slot = take_lifecycle_slot()
                    try:
                        snapshot = release_snapshot(release_id, channel, ROOT)
                        extra_args = {"backup": choice} if choice else {}
                        if payload.get("heater_checked") is True:
                            extra_args["heater_checked"] = True
                        result = start_detached("update-release", ROOT, RUNNING_IDENTITY, release_id, channel, target_version=snapshot["version"], snapshot=snapshot, **extra_args)
                        invalidate_status_caches()
                    finally:
                        release_lifecycle_slot(slot)
                    self.send_json(202, result); return
                # Stop all, Restart all and updates hold for a heater. Only true itself counts.
                held = action in {"stop", "restart", "update"}
                checked = payload.get("heater_checked") is True
                retry = {key: payload[key] for key in ("action", "source_directory", "backup") if payload.get(key) is not None}
                # A connection that may not delete a copy may not delete one by backing up either.
                if action == "backup" and not self.backup_secure():
                    payload = {**payload, "keep_older": True}
                if action in {"backup", "update"} and payload.get("backup") is not None:
                    if action == "backup" and isinstance(payload["backup"], dict) and payload["backup"].get("mode") == "skip":
                        raise ValueError("A manual backup cannot be skipped.")
                    choice = request_backup_choice(payload, folder=True)
                    if choice is not None:
                        info: dict[str, Any] = {"backup_mode": choice["mode"]}
                        if choice["mode"] == "skip":
                            info["backup_skipped"] = True
                        mounts = lambda: folder_update_steps(choice)
                        hooks = heater_hold_hooks(checked, mounts) if held else {"before": mounts}
                        self.send_json(202, OPERATIONS.start(action, lambda: action_command(action, payload, choice), extra=info, retry=retry, **hooks))
                        return
                hooks = heater_hold_hooks(checked, stays_stopped=action == "stop") if held else {}
                self.send_json(202, OPERATIONS.start(action, lambda: action_command(action, payload), retry=retry, **hooks))
                return
            if path == "/api/restart-panel":
                slot = take_lifecycle_slot()
                try:
                    result = start_detached("restart-panel", ROOT, RUNNING_IDENTITY)
                    invalidate_status_caches()
                finally:
                    release_lifecycle_slot(slot)
                self.send_json(202, result)
                return
            if path == "/api/apps/plan":
                app_id, action = str(payload.get("id", "")), str(payload.get("action", ""))
                self.send_json(200, app_plan(app_id, action))
                return
            if path == "/api/apps/apply":
                app_id, action = str(payload.get("id", "")), str(payload.get("action", ""))
                plan_id = str(payload.get("plan_id", ""))
                command = app_apply_command(app_id, action, plan_id, payload.get("confirmed"))
                self.send_json(202, OPERATIONS.start(f"{action} {app_id}", command))
                return
            if path == "/api/component":
                component = str(payload.get("component", ""))
                verb = str(payload.get("action", ""))
                # Only true itself counts; only Home Assistant's Stop and Restart and every update read it. An
                # update's backup stops the whole stack, Home Assistant included.
                checked = payload.get("heater_checked") is True
                retry = {"component": component, "action": verb}
                if verb == "update":
                    retry.update(version=payload.get("version"), confirmed=True)
                    hooks = heater_hold_hooks(checked)
                else:
                    hooks = {"before": lambda: write_service_steps(component, verb, "stop", checked),
                             "after": lambda: write_service_steps(component, verb, "start")}
                self.send_json(202, OPERATIONS.start(
                    f"{verb} {component}",
                    lambda: component_command(component, verb, payload.get("version"), payload.get("confirmed")),
                    retry=retry, **hooks))
                return
            self.send_json(404, {"error": "Not found"})
        except FieldErrors as exc:
            self.send_json(400, {"error": str(exc), "fields": exc.fields})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": plain_error(exc)})
        except Exception as exc:
            frames = "".join(traceback.format_tb(exc.__traceback__))
            logging.getLogger(__name__).error(
                "Control Panel request failed: method=%s path=%s exception=%s traceback=%s",
                self.command,
                path,
                type(exc).__name__,
                frames,
            )
            self.send_json(500, {"error": "The Control Panel could not complete your request. Please try again."})

    def do_HEAD(self) -> None:
        self._auth_cached = _UNSET
        if not self.host_allowed() or not self.peer_allowed():
            return
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/") and vsauth.strict_signout_pending(ROOT):
            self.send_response(503)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_error(501, "Unsupported method ('HEAD')")


# The secure gateway alone may hold 64 upstream connections plus its app-session checks, and a refused check ends
# that app session, so the cap stays well above that.
MAX_CONNECTIONS = 128


class ControlPanelServer(ThreadingHTTPServer):
    """A hard cap on concurrent connections: extra ones get 503 and are closed, never queued."""

    daemon_threads = True

    def __init__(self, *args: Any, max_connections: int = MAX_CONNECTIONS, **kwargs: Any) -> None:
        self._connection_slots = threading.BoundedSemaphore(max_connections)
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._connection_slots.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 2\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def server_bind(self) -> None:
        # Skip HTTPServer's reverse DNS lookup, which can stall startup offline.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main() -> None:
    settings = panel_settings()
    host = settings.get("CONTROL_PANEL_HOST", DEFAULT_HOST)
    if os.environ.get("SECURE_APP_ACCESS") == "true" and host != "127.0.0.1":
        raise SystemExit("Secure app access requires a loopback Control Panel.")
    port = int(settings.get("CONTROL_PANEL_PORT", str(DEFAULT_PORT)))
    if not settings.get("CONTROL_PANEL_TOKEN"):
        raise SystemExit("CONTROL_PANEL_TOKEN is required")
    server = ControlPanelServer((host, port), ControlPanelHandler)
    if vsauth is not None:  # a removal of connected apps that was interrupted; never delays startup
        threading.Thread(target=vsauth.finish_apps_removal, daemon=True).start()
    print(f"VesselStack Control Panel listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
