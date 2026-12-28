"""Phone-first local owner setup state and evidence helpers.

The setup flow is deliberately a guided inventory, not a shell or formatting
tool.  It records the owner's chosen route and exposes evidence with explicit
boundaries: a discovered adapter is not traffic, traffic is not a fresh
measurement, and a fresh measurement is not saved history.
"""
from __future__ import annotations

import csv
import http.client
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROUTES = [
    {"id": "nmea2000", "label": "NMEA 2000 adapter", "detail": "A supported CAN adapter and powered NMEA 2000 backbone.", "guide": "Check your adapter and SocketCAN settings. Check for a reading again so we can tell if your adapter is receiving data."},
    {"id": "nmea0183", "label": "NMEA 0183 serial or network", "detail": "A serial port or network feed from a gateway.", "guide": "Choose the gateway in its existing configuration; formatting and migration are never automatic."},
    {"id": "wifi_gateway", "label": "Wi-Fi gateway", "detail": "A supported gateway reachable on the boat network.", "guide": "Join the trusted boat network, then add the source through the existing Signal K settings."},
    {"id": "ethernet_gateway", "label": "Ethernet gateway", "detail": "A supported wired gateway reachable on the boat network.", "guide": "Connect the gateway, then add the source through the existing Signal K settings."},
    {"id": "bluetooth", "label": "Bluetooth sensor", "detail": "A supported Bluetooth sensor paired locally.", "guide": "Enable the existing Home Assistant Bluetooth integration only after the sensor is present."},
    {"id": "home_assistant", "label": "Home Assistant", "detail": "Read a sensor that Home Assistant already exposes locally.", "guide": "Use the existing Home Assistant connection and choose a sensor. VesselStack does not create entities or change Home Assistant permissions here."},
    {"id": "signalk", "label": "Existing Signal K", "detail": "Use an existing local Signal K server without changing its plugins.", "guide": "Open Settings → Signal K and use the existing read-only access request flow if required."},
    {"id": "mixed", "label": "More than one source", "detail": "Combine supported sources; add each source separately.", "guide": "Add each source separately, then confirm which feed owns a matching reading."},
    {"id": "dock_later", "label": "I will connect it at the dock", "detail": "You can connect your source later.", "guide": "Return to Boat data when your boat and gateway are powered on."},
]
ROUTE_IDS = {item["id"] for item in ROUTES}
# Shown inside the panel so the steps work with no internet; the link is the longer version. Drawn from
# docs/REFERENCE.md, "Bluetooth for Home Assistant" ("Find devices" and "Troubleshoot").
BLUETOOTH_GUIDE = "https://github.com/jclima/VesselStack/blob/main/docs/REFERENCE.md#bluetooth-for-home-assistant"
BLUETOOTH_HELP = [
    "Open Home Assistant, then Settings, Devices & services. Accept the Bluetooth adapter when it is offered, then add your nearby sensors.",
    "In Signal K, install a Bluetooth (BlueZ) plugin for your sensors and use its setup screen to find them.",
    "No sensor? Check that the adapter is powered and the sensor is in range. On the boat computer, run sudo vesselstackctl doctor, or bluetoothctl list to see the adapters.",
    "If the installer skipped Bluetooth, attach the adapter and run the installer again.",
    "Two apps cannot share one adapter. Use a second adapter or a Bluetooth proxy if they compete.",
]
_RX_LOCK = threading.Lock()
_RX_BASELINES: dict[str, int] = {}


def _path(root: Path) -> Path:
    return root / "config" / "owner-setup.json"


def _read(root: Path) -> dict[str, Any]:
    path = _path(root)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Owner setup state is invalid.")
            raw = stream.read(4097)
        value = json.loads(raw) if len(raw) <= 4096 else None
        if not isinstance(value, dict) or value.get("version") != 1:
            raise ValueError("Owner setup state is invalid.")
        draft = value.get("draft")
        if draft is not None and (not isinstance(draft, dict) or not isinstance(draft.get("route"), str)
                                  or draft["route"] not in ROUTE_IDS):
            raise ValueError("Owner setup has an invalid saved route.")
        return {"version": 1, "draft": {"route": draft["route"]} if draft else None}
    except FileNotFoundError:
        return {"version": 1, "draft": None}
    except (OSError, UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Owner setup state could not be read.") from exc


def _write(root: Path, value: dict[str, Any]) -> None:
    path = _path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".owner-setup.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _storage(data: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    path = Path(data).resolve()
    try:
        stats = os.statvfs(path)
        capacity = stats.f_blocks * stats.f_frsize
        free = stats.f_bavail * stats.f_frsize
    except OSError:
        capacity = free = None
    mount = ""
    try:
        result = subprocess.run(["findmnt", "-n", "-o", "TARGET,SOURCE,FSTYPE", "--target", str(path)], capture_output=True, text=True, timeout=2, check=False, env=env)
        mount = result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {"path": str(path), "capacity_bytes": capacity, "free_bytes": free, "mount": mount or "not verified"}


def _adapter_evidence(settings: dict[str, str]) -> dict[str, Any]:
    links = []
    for directory in (Path("/dev/serial/by-id"), Path("/dev/serial/by-path")):
        try:
            links.extend(str(item) for item in sorted(directory.iterdir()) if item.is_symlink())
        except OSError:
            pass
    can = []
    configured = settings.get("SOCKETCAN_INTERFACE", "can0").strip() or "can0"
    try:
        can = [item.name for item in Path("/sys/class/net").iterdir() if item.name == configured and not item.name.startswith("vcan") and (item / "type").read_text().strip() == "280"]
    except (OSError, ValueError):
        pass
    rx = {}
    for name in can:
        try:
            rx[name] = int((Path("/sys/class/net") / name / "statistics/rx_packets").read_text().strip())
        except (OSError, ValueError):
            pass
    return {"serial_links": links[:32], "can_interfaces": can[:16], "rx_packets": rx, "status": "discovered" if links or can else "not_found"}


def _saved_measurement(path, observed):
    if not re.fullmatch(r"(electrical\.batteries\.[A-Za-z0-9_-]+\.voltage|propulsion\.[A-Za-z0-9_-]+\.runTime)", path):
        return False
    try:
        measured = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        if measured.tzinfo is None:
            return False
        return -30 <= (datetime.now(timezone.utc) - measured).total_seconds() <= 660
    except (ValueError, OverflowError):
        return False


def _history(settings: dict[str, str], data_dir: str) -> dict[str, Any]:
    bucket = settings.get("INFLUXDB_RAW_BUCKET", "")
    result = {"destination": {"path": str(Path(data_dir) / "influxdb"), "bucket": bucket or "not configured"}, "status": "not verified", "reason": "No authenticated history query was completed."}
    disabled = {item.strip() for item in settings.get("VESSELSTACK_DISABLED_COMPONENTS", "").split(",") if item.strip()}
    if "influxdb" in disabled or settings.get("INFLUXDB_ENABLE", "true").lower() == "false":
        result.update(status="disabled", reason="InfluxDB history is disabled in the saved local configuration.")
        return result
    token, org = settings.get("INFLUXDB_READ_TOKEN", ""), settings.get("INFLUXDB_ORG", "")
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,128}", bucket) or not token or not org:
        return result
    # Fixed loopback endpoint: configured URL values cannot redirect a token.
    port = settings.get("INFLUXDB_PORT", "8086")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        return result
    query = (
        f'from(bucket: "{bucket}") |> range(start: -10m) '
        r'|> filter(fn: (r) => r.self == "true" and r._field == "value" and (r._measurement =~ /^electrical\.batteries\.[A-Za-z0-9_-]+\.voltage$/ or r._measurement =~ /^propulsion\.[A-Za-z0-9_-]+\.runTime$/)) '
        '|> keep(columns: ["_time", "_measurement"]) |> group() |> limit(n: 1)'
    )
    request = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/v2/query?org={urllib.parse.quote(org, safe='')}", data=json.dumps({"query": query, "type": "flux"}).encode(), headers={"Authorization": f"Token {token}", "Content-Type": "application/json", "Accept": "application/csv"}, method="POST")
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new):
            raise ValueError("history endpoint redirects are not allowed")
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open(request, timeout=3) as response:
            body = response.read(8193)
            if response.status == 200 and len(body) <= 8192:
                rows = list(csv.reader(body.decode("utf-8", "replace").splitlines()))
                header_index = next((index for index, row in enumerate(rows) if "_time" in row and "_measurement" in row), None)
                if header_index is not None:
                    header = rows[header_index]
                    time_index, measurement_index = header.index("_time"), header.index("_measurement")
                    valid = any(len(row) > max(time_index, measurement_index) and _saved_measurement(row[measurement_index], row[time_index]) for row in rows[header_index + 1:])
                else:
                    valid = False
                if valid:
                    result.update(status="verified", reason="Authenticated read-only Influx query returned a recent Signal K history record.")
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return result


def _features(settings: dict[str, str], state: dict[str, Any]) -> list[dict[str, Any]]:
    measurements = state["reading"]["sources"]
    return [
        {
            "id": "displays", "label": "Instrument displays",
            "status": "enabled" if settings.get("DISPLAYS_ENABLE") == "true" else
                      "available" if measurements else "check-source",
            "detail": "Use a supported display and a reporting source. Enable the bridge in Settings, then use Displays to select readings and check deployment.",
            "action": "Display settings", "field": "DISPLAYS_ENABLE",
        },
        {
            "id": "bluetooth", "label": "Bluetooth discovery",
            "status": "automatic" if settings.get("HOMEASSISTANT_BLUETOOTH", "auto") == "auto" else
                      "enabled" if settings.get("HOMEASSISTANT_BLUETOOTH") == "true" else "optional",
            "detail": "Use a supported host adapter to find nearby sensors in Home Assistant or a compatible Signal K plugin.",
            "action": "Bluetooth setup and recovery",
            "help": BLUETOOTH_HELP,
            "guide": BLUETOOTH_GUIDE,
        },
        {
            "id": "backup", "label": "Scheduled backups",
            "status": "enabled" if settings.get("VESSELSTACK_BACKUP_SCHEDULE") in ("daily", "weekly") else "optional",
            "detail": "Choose mounted backup media and a schedule. Use Backups to check the last run or retry a backup.",
            "action": "Backup settings", "tab": "backups",
        },
        {
            "id": "history", "label": "Local history",
            "status": "reporting" if state["history"]["status"] == "verified" else "check-source",
            "detail": "Requires running InfluxDB and a feed configured to store readings. Recheck the bucket and the Signal K data path if no rows appear.",
            "action": "Storage settings", "field": "INFLUXDB_RAW_BUCKET",
        },
    ]


def _equipment_evidence(settings, discover, pinned=None):
    if discover is None:
        return {"status": "not verified", "reason": "Check Equipment for available local readings.", "sources": [], "pinned": []}
    candidates = discover(settings)
    # Home retains the existing featured reading, and adds only exact matches for active pins.
    pinned = pinned or []
    bindings = {row["source"]["binding"]: row for row in pinned
                if isinstance(row, dict) and isinstance(row.get("source"), dict)
                and row.get("pinned") and not row.get("replaced_at")}
    pinned_readings = []
    for record in bindings.values():
        item = next((candidate for candidate in candidates if candidate.get("id") == record["source"]["binding"]), None)
        reading = dict(item) if item is not None else {
            "value": record.get("value"), "unit": record.get("unit", ""),
            "observed_at": record.get("observed_at"), "source": "Source unavailable",
            "source_path": record["source"].get("source_path"), "label": record["source"].get("label"),
            "fresh": False, "available": False,
        }
        reading["equipment_id"] = record["id"]
        reading["equipment_name"] = record["name"]
        reading["equipment_kind"] = record.get("kind", "battery")
        reading["binding"] = record["source"]["binding"]
        reading["available"] = item is not None
        pinned_readings.append(reading)
    fresh = [item for item in candidates if item["fresh"]]
    sample = max(fresh or candidates, key=lambda item: datetime.fromisoformat(
        item["observed_at"].replace("Z", "+00:00")), default=None)
    measurement = None
    if sample:
        measurement = {key: sample[key] for key in ("value", "unit", "observed_at", "source", "source_path", "label")}
        measurement.update(raw_value=sample.get("raw_value", sample["value"]), raw_unit=sample.get("raw_unit", sample["unit"]))
        measurement["binding"] = sample.get("id")
    # Do not expose an unbounded discovery list from the owner-setup endpoint.
    # `measurement` is the unchanged featured reading; `pinned` is the exact
    # active-pin projection above.
    if fresh:
        return {"status": "fresh", "reason": "This reading arrived in the last 15 minutes.",
                "sources": sorted({item["source"] for item in fresh}), "measurement": measurement,
                "pinned": pinned_readings}
    if candidates:
        return {"status": "last known", "reason": "This is the last reading received. Nothing newer has arrived.",
                "sources": [], "measurement": measurement, "pinned": pinned_readings}
    return {"status": "not verified", "reason": "No readings yet. Check that your source is connected and turned on.",
            "sources": [], "pinned": pinned_readings}


def read(root: Path, data_dir: str, settings: dict[str, str] | None = None, *, discover=None, env: dict[str, str] | None = None, pinned=None) -> dict[str, Any]:
    settings = settings or {}
    state = _read(root)
    state["routes"] = ROUTES
    state["storage"] = _storage(data_dir, env)
    state["adapter"] = _adapter_evidence(settings)
    current_rx = state["adapter"].get("rx_packets", {})
    with _RX_LOCK:
        changed = any(value > _RX_BASELINES.get(key, value) for key, value in current_rx.items())
        _RX_BASELINES.clear()
        _RX_BASELINES.update(current_rx)
    traffic = "verified" if changed else (
        "waiting for a change" if current_rx else "not verified")
    state["history"] = _history(settings, data_dir)
    state["reading"] = _equipment_evidence(settings, discover, pinned)
    if changed and state["reading"]["status"] == "not verified":
        state["reading"]["reason"] = "Data is arriving, but none of the readings shown here yet."
    state["features"] = _features(settings, state)
    if traffic != "verified" and state["reading"]["status"] == "fresh":
        traffic = "reporting through a configured feed"
    state["boundaries"] = {"traffic": traffic, "reading": state["reading"]["status"], "history": state["history"]["status"]}
    return state


def save_draft(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    route = str(payload.get("route", ""))
    if route not in ROUTE_IDS:
        raise ValueError("choose one of the supported data routes")
    state = _read(root)
    state["draft"] = {"route": route}
    _write(root, state)
    return state["draft"]


def clear_draft(root: Path) -> None:
    """Forget the saved route. The state file is replaced without being read first, so this also repairs a corrupt one."""
    _write(root, {"version": 1, "draft": None})
