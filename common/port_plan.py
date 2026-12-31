"""Effective host TCP listeners shared by installer, Apps and Control Panel."""
from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path
import sys

if not __package__:  # Installed controller invokes this helper with python3 -I.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import apps_catalog, component_versions, config_registry, env_file, port_probe


_TOGGLE_RECOVERY = {
    "ais-catcher": {"action": "settings", "section": "AIS receiver", "field": "AIS_ENABLE",
                    "guidance": "If you already run another AIS receiver, turn off Enable AIS-catcher in Settings, save, and retry. You can also set AIS_ENABLE=false and retry."},
    "nodered": {"action": "settings", "section": "Services & ports", "field": "NODERED_ENABLE",
                "guidance": "If you already run Node-RED separately, turn it off in Settings, save, and retry. You can also set NODERED_ENABLE=false and retry."},
    "signalk": {"action": "settings", "section": "Signal K & NMEA 2000", "field": "SIGNALK_MODE",
                "guidance": "If you already run Signal K separately, choose an existing Signal K server in Settings, save, and retry. You can also set SIGNALK_MODE=existing and configure its URL."},
}


def recovery_metadata(service: str, kind: str) -> dict[str, str]:
    """Stable, allowlisted recovery metadata for a service conflict."""
    if kind == "duplicate" and service in _TOGGLE_RECOVERY:
        return dict(_TOGGLE_RECOVERY[service])
    if kind == "duplicate" and (service in config_registry.CORE_COMPONENTS or service == "uptime-kuma"):
        return {"action": "apps", "guidance": "Review the service in Apps before continuing."}
    return {"action": "inspect", "guidance": "Inspect the listener safely with sudo ss -ltnp, then resolve it before retrying."}


def endpoints(settings: dict[str, str], app: str = "") -> list[dict]:
    cfg = {k: v for k, v in settings.items() if v}
    if "HEIMDALL_PORT" in cfg:
        cfg.setdefault("HOMEPAGE_PORT", cfg["HEIMDALL_PORT"])
    cfg.setdefault("MQTT_BIND_ADDRESS", cfg.get("VESSELSTACK_DATA_BIND_ADDRESS", "127.0.0.1"))
    if cfg.get("SECURE_APP_ACCESS") == "true":
        for key in ("VESSELSTACK_WEB_BIND_ADDRESS", "VESSELSTACK_DATA_BIND_ADDRESS",
                    "HOMEASSISTANT_BIND_ADDRESS", "NODERED_BIND_ADDRESS", "BOAT_CHAT_HOST"):
            cfg[key] = "127.0.0.1"
    result = []

    def add(service, label, host, port, key=""):
        # Do not resolve hostnames supplied in settings or send them to Docker.
        try:
            address = str(ipaddress.IPv4Address(host))
            number = int(port)
            if not 1 <= number <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError(f"Check the address and port for {label} in Settings.") from None
        result.append(dict(service=service, label=label, host=address, port=number, key=key))

    add("control-panel", "Control Panel", cfg.get("CONTROL_PANEL_HOST", "127.0.0.1"),
        cfg.get("CONTROL_PANEL_PORT", 8780))
    add("boat-chat", "Boat Chat", cfg.get("BOAT_CHAT_HOST", "0.0.0.0"), config_registry.effective_chat_port(cfg))
    if cfg.get("AGENT_MCP_MODE") in ("read", "propose"):
        add("agent-mcp", "Connected AI apps", "127.0.0.1", 8791)
    if cfg.get("SIGNALK_MODE") in ("docker", "native"):
        add("signalk", "Signal K", "0.0.0.0", 3000)
    if cfg.get("SECURE_APP_ACCESS") == "true":
        for port in (9442, 9443):
            add("gateway", "Secure app access", cfg.get("SECURE_APP_BIND", "0.0.0.0"), port)

    for service in (*config_registry.CORE_COMPONENTS, "nodered", "ais-catcher", "uptime-kuma"):
        if service != app and (service == "uptime-kuma" or not component_versions.is_enabled(service, cfg)):
            continue
        key, default, bind, address = apps_catalog.PORTS[service]
        host = cfg.get(bind, address)
        # InfluxDB has a separately configured client URL. Do not break it with a one-field edit.
        editable = "" if service == "influxdb" else key or ""
        add(service, apps_catalog.APPS[service][0], host, cfg.get(key, default), editable)
        if service == "ais-catcher":
            add(service, "AIS-catcher data", host, cfg.get("AIS_TCP_PORT", 5011), "AIS_TCP_PORT")
        if service == "mosquitto" and cfg.get("MQTT_TLS_ENABLE") == "true":
            add(service, "MQTT over TLS", cfg.get("MQTT_TLS_BIND_ADDRESS", host), cfg.get("MQTT_TLS_PORT", 8883))
    # Keep fixed listeners first, so a configurable neighbor can move. An app
    # being added should never offer to change another app's settings.
    return sorted(result, key=lambda row: (row["service"] == app, bool(row["key"])))


def check(settings: dict[str, str], root: Path, app: str = "", warnings: list | None = None,
          repairing: bool = False) -> list[dict]:
    """The conflicts that must stop the work. Those that only deserve a warning
    (another copy on another port) are added to ``warnings`` when it is given.
    ``repairing``: the installer is about to rewrite config/boat-chat.env (see load_effective_chat_endpoint)."""
    cfg = settings.copy()
    if repairing:  # the installer keeps the installed connected-apps mode, whatever its input says
        try:
            installed = {row.key: row.value for row in env_file.load(root / "config" / "vesselstack.env")}
        except (OSError, env_file.EnvFileError):
            installed = {}
        cfg["AGENT_MCP_MODE"] = installed.get("AGENT_MCP_MODE", "")
    chat = config_registry.load_effective_chat_endpoint(root, data=settings.get("VESSELSTACK_DATA"),
                                                        repairing=repairing)
    cfg.setdefault("BOAT_CHAT_PORT", str(chat["port"]))
    cfg.setdefault("BOAT_CHAT_HOST", chat["host"])
    rows = port_probe.inspect_ports(endpoints(cfg, app), root)
    rows = [row for row in rows if not app or row["service"] == app]
    if warnings is not None:
        warnings.extend(row for row in rows if row.get("kind") == "copy")
    return [row for row in rows if row.get("kind") != "copy"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("env_file", type=Path)
    parser.add_argument("app", nargs="?", default="")
    parser.add_argument("--repairing", action="store_true", help="the installer is about to rewrite boat-chat.env")
    args = parser.parse_args()
    try:
        settings = {row.key: row.value for row in env_file.load(args.env_file)}
        warnings = []
        conflicts = check(settings, args.root, args.app, warnings, args.repairing)
    except (OSError, env_file.EnvFileError):
        parser.error("Could not read the settings to check ports.")
    except ValueError as exc:
        parser.error(str(exc))
    for row in warnings:
        print(f"WARNING: {row['label']}: another copy seems to be installed on a different port. "
              "VesselStack keeps using its own; check which one you need.", file=sys.stderr)
    seen_duplicates: set[str] = set()
    for row in conflicts:
        if row["kind"] == "duplicate" and row["service"] in seen_duplicates:
            continue
        if row["kind"] == "duplicate":
            seen_duplicates.add(row["service"])
            message = "Another copy may already be installed. Check which copy to keep before continuing."
        elif row["suggested"]:
            message = f"Try {row['key']}={row['suggested']} in Settings, then retry."
        else:
            message = "Check which service uses this port before continuing."
        print(f"{row['label']} (TCP {row['port']}): {message}", file=sys.stderr)
        if row["kind"] == "duplicate" or not row["suggested"]:
            recovery = recovery_metadata(row["service"], row["kind"])
            print(f"To fix: {recovery['guidance']} VesselStack changes nothing automatically.", file=sys.stderr)
    return int(bool(conflicts))


if __name__ == "__main__":
    raise SystemExit(main())
