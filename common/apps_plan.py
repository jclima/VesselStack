"""Read-only Apps preflight. Repeated under the controller lock before any change."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import socket
import sys

if __name__ == "__main__":
    # Installed with the other root-owned controller helpers. Never import from cwd.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import component_versions as versions
    import env_file
    import apps_catalog
else:
    from . import component_versions as versions, env_file, apps_catalog

IMPACT = {
    "grafana": "You won’t see charts. Stored readings stay available.",
    "homepage": "The page with links to your apps will close. The Control Panel stays available.",
    "influxdb": "Recording will pause. Charts and history may have gaps.",
    "homeassistant": "Home Assistant dashboards and automations will stop.",
    "prometheus": "You’ll stop collecting system performance history.",
    "mosquitto": "Devices, displays and automations that use MQTT will lose their connection.",
    "nodered": "Your Node-RED automations and dashboards will stop.",
    "uptime-kuma": "Your service checks and notifications will stop.",
    "dockge": "Dockge will stop. Your custom Compose projects and Dockge data stay on this computer.",
}


def review(path, app, action, addons, monitor_image):
    monitor = app in apps_catalog.ADDONS
    apps_catalog.validate_action(app, action)
    raw = path.read_bytes()
    settings = {r.key: r.value for r in env_file.parse(raw)}
    items, blockers = [], []
    image = ""
    observed = None
    if monitor:
        observed = addons.get(app, {})
        state = observed.get("status", "unknown")
        if state not in {"running", "stopped", "disabled"}:
            blockers.append("Check Docker on the boat computer. We couldn’t check this app.")
        elif action not in ({"running": ("stop", "restart", "remove"), "stopped": ("start", "remove"),
                            "disabled": ("add",)}[state] if app == "uptime-kuma" else
                           {"running": ("remove",), "stopped": ("start", "remove"),
                            "disabled": ("add",)}[state]):
            blockers.append("The app changed. Refresh Apps and try again.")
    elif versions.is_enabled(app, settings) == (action == "add"):
        blockers.append("The app setting changed. Refresh Apps and try again.")
    if action in ("remove", "stop", "restart"):
        items.append(IMPACT[app] if action != "restart" else "Checks pause briefly while the app restarts.")
        items.append("Your saved data stays on this computer.")
    if action in ("add", "start"):
        port, host = apps_catalog.endpoint(app, settings)
        if not 1 <= port <= 65535:
            raise ValueError("Invalid port")
        local = host == "127.0.0.1"
        if host not in ("127.0.0.1", "0.0.0.0"):
            blockers.append("Review this app’s network address in Settings before continuing.")
        else:
            with socket.socket() as probe:
                try:
                    probe.bind((host, port))
                except OSError:
                    blockers.append(f"Port {port} is unavailable. Check Services & ports in Settings.")
            items.append(f"Only this computer can connect on port {port}." if local else
                         f"This app will listen on all networks on port {port}. Use a trusted network.")
        if app == "nodered" and not local:
            blockers.append("Keep the editor on this computer only. Check Node-RED in Settings.")
        if app == "uptime-kuma":
            items.append("Open Uptime Kuma from the secure Control Panel and create your first account."
                         if settings.get("SECURE_APP_ACCESS") == "true" else
                         "Use Secure app access in Settings or an SSH tunnel to port 3001 for the first account.")
        elif app == "dockge":
            items.extend(("Dockge can control the whole boat computer through Docker.",
                          "Review your custom Compose projects and backups separately.",
                          "Open Dockge through the secure Control Panel and create the first administrator account immediately."))
        if action == "add":
            image = monitor_image if monitor else versions.effective(app, settings.get(versions.BY_ID[app].setting, ""))
            present = versions.docker_image_present(image)
            items.append("The app image is on this computer." if present else
                         "This computer needs internet to download the app before setup.")
            data = Path(settings["VESSELSTACK_DATA"])
            if not data.is_dir() or shutil.disk_usage(data).free < 256 * 1024**2:
                blockers.append("Check the data drive. Leave at least 256 MB free for setup.")
            if app == "grafana" and not versions.is_enabled("influxdb", settings):
                items.append("InfluxDB is off. Enable it for charts that use your boat history.")
    if app == "nodered":
        items.extend(["The editor can run code. Only give access to people you trust.",
                      "A verified backup pauses all services. Setup then applies all saved settings and may restart services. Allow a few minutes and keep the internet connected."])
        if action == "add" and not versions.is_enabled("mosquitto", settings):
            items.append("Mosquitto is off. Flows using MQTT will need it.")
    # Tie confirmation to this installation, the reviewed effects and the selected image.
    result = dict(id=app, action=action, items=items, blockers=blockers)
    fingerprint = json.dumps([result, image, observed, path.stat().st_mtime_ns], sort_keys=True).encode()
    result["plan_id"] = hashlib.sha256(raw + fingerprint).hexdigest()
    return result, image


def main():
    path = Path(sys.argv[1])
    addons = json.load(sys.stdin)
    if sys.argv[2:] == ["list"]:
        settings = {r.key: r.value for r in env_file.load(path)}
        rows = []
        for service in ("boat-chat", "signalk-native"):
            if service == "signalk-native" and settings.get("SIGNALK_MODE") != "native":
                continue
            import subprocess
            try:
                observed = subprocess.run(["systemctl", "is-active", apps_catalog.registry.SYSTEMD_COMPONENTS[service]],
                                          capture_output=True, text=True, timeout=3).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                observed = ""
            rows.append(dict(id=service, status={"active": "running", "failed": "stopped",
                                                 "inactive": "stopped"}.get(observed, "unknown")))
        for app in versions.BY_ID:
            enabled = versions.is_enabled(app, settings)
            try:
                container = versions.docker_inspect(versions.container_name(app, settings)) if enabled else None
                state = "running" if container and container["running"] else "stopped"
            except versions.DockerUnavailable:
                state = "unknown"
            rows.append(dict(id=app, status=state if enabled else "disabled"))
        print(json.dumps({"apps": apps_catalog.catalog(rows, addons, settings)}))
        return
    app, action, monitor_image, *expected = sys.argv[2:]
    result, image = review(path, app, action, addons, monitor_image)
    if not expected:
        print(json.dumps(result))
        return
    if expected != [result["plan_id"]] or result["blockers"]:
        sys.exit("Error: Setup changed or is blocked. Review the app again before continuing.")
    print(image)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, env_file.EnvFileError, versions.DockerUnavailable):
        sys.exit("Error: Could not check the app. Check Docker, storage and saved settings.")
