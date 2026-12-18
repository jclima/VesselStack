"""Offline Apps catalog. Settings own enablement, runtime observations own status."""
from __future__ import annotations

from urllib.parse import urlsplit

if __package__:
    from . import component_versions as versions, config_registry as registry
else:
    import component_versions as versions
    import config_registry as registry

# Each owner-facing app can span several services. Keep low-level workers and
# network controls in Home and Maintenance, not in the installable catalog.
APPS = {
    "boat-chat": ("Boat Chat", "Ask about your boat’s readings and see when they were taken.", "Boat data"),
    "grafana": ("Grafana", "See how battery levels and temperatures change over time.", "Charts"),
    "homeassistant": ("Home Assistant", "Build dashboards and automate routines aboard.", "Automation"),
    "signalk": ("Signal K", "Share instrument readings with your boat’s apps.", "Boat data"),
    "homepage": ("Homepage", "Open your boat’s dashboards and tools from one page.", "Shortcuts"),
    "nodered": ("Node-RED", "Connect devices and build automations by linking steps.", "Automation"),
    "uptime-kuma": ("Uptime Kuma", "Check whether your services respond and see when they went offline.", "Monitoring"),
    "ais-catcher": ("AIS-catcher", "See transmissions from nearby vessels with a USB AIS receiver.", "Boat data"),
    "influxdb": ("InfluxDB", "Keep a history of readings for dashboards and charts.", "Storage"),
    "prometheus": ("Prometheus", "Track the performance of your boat computer.", "Monitoring"),
    "mosquitto": ("Mosquitto", "Pass messages between devices and apps using MQTT.", "Messaging"),
    "node-exporter": ("Node Exporter", "Send temperature and disk use to Prometheus.", "Monitoring"),
    "dockge": ("Dockge", "Run your own Docker Compose projects. For administrators only.", "Advanced"),
}
# Only a port is sent to the browser. The panel must never turn a saved URL
# or a wildcard bind address into a link to an arbitrary site.
PORTS = {
    "grafana": ("GRAFANA_PORT", 43000, "VESSELSTACK_WEB_BIND_ADDRESS", "0.0.0.0"),
    "homepage": ("HOMEPAGE_PORT", 80, "VESSELSTACK_WEB_BIND_ADDRESS", "0.0.0.0"),
    "homeassistant": (None, 8123, "HOMEASSISTANT_BIND_ADDRESS", "0.0.0.0"),
    "influxdb": ("INFLUXDB_PORT", 8086, "VESSELSTACK_DATA_BIND_ADDRESS", "127.0.0.1"),
    "mosquitto": ("MQTT_PORT", 1883, "MQTT_BIND_ADDRESS", "127.0.0.1"),
    "prometheus": ("PROMETHEUS_PORT", 9090, "VESSELSTACK_DATA_BIND_ADDRESS", "127.0.0.1"),
    "nodered": ("NODERED_PORT", 1880, "NODERED_BIND_ADDRESS", "127.0.0.1"),
    "uptime-kuma": (None, 3001, None, "127.0.0.1"),
    "dockge": (None, 5001, None, "127.0.0.1"),
    "ais-catcher": ("AIS_WEB_PORT", 8100, "VESSELSTACK_WEB_BIND_ADDRESS", "0.0.0.0"),
}
MANAGED = (*registry.CORE_COMPONENTS, "nodered", "uptime-kuma", "dockge")
ADDONS = ("uptime-kuma", "dockge")


def allowed_ids():
    return (*APPS, "signalk-native")


def validate_action(app_id, action):
    # Only these actions go through apps plan/apply. Existing runtime actions
    # use the controller's component checks. Dockge remains administrator-only.
    verbs = (("add", "remove", "start", "stop", "restart") if app_id == "uptime-kuma" else
             ("add", "start", "remove") if app_id == "dockge" else ("add", "remove"))
    if app_id not in MANAGED or action not in verbs:
        raise ValueError("Unsupported app action")


def endpoint(app, settings):
    if app == "boat-chat":
        return registry.effective_chat_port(settings), settings.get("BOAT_CHAT_HOST", "0.0.0.0")
    if app in ("signalk", "signalk-native"):
        return urlsplit(settings.get("SIGNALK_URL", "")).port or 3000, "0.0.0.0"
    key, default, bind, address = PORTS[app]
    return int(settings.get(key) or default), settings.get(bind) or address


def catalog(component_items, addon_status=None, settings=None):
    settings = settings or {}
    rows = {row["id"]: row for row in component_items}
    rows.update(addon_status or {})
    result = []
    for key, (label, purpose, category) in APPS.items():
        mode = settings.get("SIGNALK_MODE", "existing")
        app = "signalk-native" if key == "signalk" and mode == "native" else key
        external = app == "signalk" and mode == "existing"
        row = rows.get(app, {})
        status = row.get("status", "unknown")
        if row.get("state") in ("restarting", "activating"):
            status = "starting"
        if external:
            status = "external"
        installed = status != "disabled" or bool(row.get("still_running"))
        actions = []
        if not external and app != "dockge":
            if status == "running":
                actions.extend(("restart", "stop"))
                if row.get("version_update"):
                    actions.append("update")
            elif status == "stopped":
                actions.append("start")
            if app in MANAGED and status in ("running", "stopped", "disabled"):
                actions.append("remove" if installed else "add")
        elif app == "dockge":
            if status == "running":
                actions.append("remove")
            elif status == "stopped":
                actions.extend(("start", "remove"))
            elif status == "disabled":
                actions.append("add")
        item = dict(id=app, label=label, category=category, description=purpose, installed=installed,
                    status=status, actions=actions, access="Works in the background.", retained=bool(row.get("retained")),
                    backup="VesselStack backs up its managed settings and data.", version=row.get("version", ""))
        for field in ("section", "detail", "state", "still_running"):
            if field in row:
                item[field] = row[field]
        if app in versions.BY_ID and not external:
            comp = versions.BY_ID[app]
            version = versions.configured_update_version(app, settings.get(comp.setting, ""))
            item["version"] = (version or "").split("@")[0]
        if external:
            item.update(access="Managed outside VesselStack. Check the connection in Settings.",
                        backup="Back up this Signal K server separately.")
        elif app != "node-exporter":
            try:
                port, bind = endpoint(app, settings)
                if not 1 <= port <= 65535:
                    raise ValueError
                if bind == "0.0.0.0":
                    item["access"] = f"Listens on all networks on port {port}. Use a trusted network."
                    if status == "running" and app != "mosquitto":
                        item["launch_port"] = port
                elif bind == "127.0.0.1":
                    item["access"] = f"Only on the boat computer, port {port}."
                else:
                    item["access"] = "Check network access in Settings."
            except ValueError:
                item["access"] = "Check the address and port in Settings."
        if app == "ais-catcher" and not installed:
            item["setup"] = "Connect your USB AIS receiver. Open Settings and choose the receiver before you turn it on."
        if app == "node-exporter" and not installed:
            item["setup"] = "In Settings, turn on Node Exporter and choose Save and apply. Use Prometheus to see the readings."
        if app == "dockge":
            item.update(backup="Back up your custom projects separately. VesselStack only backs up Dockge’s own settings.",
                        setup="Dockge can control the entire boat computer. An administrator must confirm access in the secure Control Panel.")
        if app == "uptime-kuma":
            item["setup"] = ("Choose Secure app access in Settings to open Uptime Kuma here. Alternatively use an SSH tunnel to port 3001 "
                             "and create the first account. Ask the person who set up your boat computer for help.")
        if app == "nodered":
            item["setup"] = "The editor can run code. Keep access private. Sign in as admin with the editor password from your boat computer."
        if row.get("still_running"):
            item["detail"] = "This app is still running even though it is turned off. Try disabling it again."
        result.append(item)
    return result
