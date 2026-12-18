"""Fixed web destinations and process-local, revocable app grants."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common import apps_catalog, config_registry, env_file

DIRECTORY = Path("/etc/vesselstack-gateway")
WEB = set(apps_catalog.allowed_ids()) - {"mosquitto", "node-exporter"}


def targets(path):
    settings = {row.key: row.value for row in env_file.parse(path.read_bytes())}
    mode = settings.get("SIGNALK_MODE", "existing")
    ports = {app: apps_catalog.endpoint(app, settings)[0] for app in WEB if not app.startswith("signalk")}
    if mode in ("native", "docker"):
        ports["signalk-native" if mode == "native" else "signalk"] = 3000
    ports["boat-chat"] = config_registry.load_effective_chat_endpoint(path.parent.parent)["port"]
    used = {int(settings.get("CONTROL_PANEL_PORT", "8780")), 9442, 9443}
    for port in ports.values():
        if not 1 <= port <= 65535 or port in used:
            raise ValueError("Secure app access needs a separate port for each web app and the Control Panel.")
        used.add(port)
    return ports


def configuration():
    full = os.environ.get("SECURE_APP_ACCESS") == "true"
    pending = (DIRECTORY / "private.pending").is_file()
    if not full and not pending and not (DIRECTORY / "private.enabled").is_file():
        return None
    try:
        cfg = json.loads((DIRECTORY / "config.json").read_text())
        if not isinstance(cfg, dict):
            return None
        address = ipaddress.IPv4Address(cfg["bind"])
        if not full:
            if (cfg.get("private_only") is not True or cfg.get("apps") != {"dockge": 5001, "uptime-kuma": 3001}
                    or not any(address in net for net in config_registry.PRIVATE_LAN)
                    or cfg.get("panel") in (5001, 3001, 9442, 9443)):
                return None
            cfg["pending"] = pending
        elif cfg.get("private_only"):
            return None
        if (not address.is_private or address.is_loopback or
                not re.fullmatch("[a-z0-9][a-z0-9-]{2,40}", cfg["prefix"]) or
                not isinstance(cfg["secret"], str) or len(cfg["secret"]) < 32 or
                not isinstance(cfg["apps"], dict) or not WEB.issuperset(cfg["apps"])):
            return None
        return cfg
    except (OSError, KeyError, ValueError, TypeError):
        return None


def trusted(cfg, handler, check=False):
    header = "X-VesselStack-Check" if check else "X-VesselStack-Gateway"
    return bool(cfg and handler.client_address[0] == "127.0.0.1" and
                hmac.compare_digest(handler.headers.get(header, "").encode(), cfg["secret"].encode()))


def describe(cfg, secure, items):
    if not cfg:
        if os.environ.get("SECURE_APP_ACCESS") == "true":
            for item in items:
                item.pop("launch_port", None)
            return {"enabled": True, "secure": False, "unavailable": True}
        return {"enabled": False, "secure": False}
    for item in items:
        app = item["id"]
        if not cfg.get("private_only") or app in cfg["apps"] or secure:
            item.pop("launch_port", None)
        if cfg.get("pending"):
            continue
        if app not in cfg["apps"] or item["status"] == "external":
            continue
        if item["status"] == "running":
            item["secure_launch"] = secure
            item["access"] = "Open securely from Apps on the boat’s Wi-Fi."
        if app == "uptime-kuma":
            item["setup"] = "For a new setup, choose SQLite to store checks on this computer. Then create an administrator account with a unique password."
        if app == "dockge" and item["installed"]:
            item["setup"] = "Dockge controls the whole boat computer. Confirm your Control Panel passphrase, then use Dockge’s own administrator account."
    try:
        cert = ssl.PEM_cert_to_DER_cert((DIRECTORY / "ca.crt").read_text())
    except (OSError, ValueError):
        return {"enabled": True, "secure": False, "unavailable": True}
    return {"enabled": True, "secure": secure, "private_only": bool(cfg.get("private_only")),
            "pending": bool(cfg.get("pending")), "url": f"https://{cfg['prefix']}.local:9443/",
            "setup_url": f"http://{cfg['bind']}:9442/", "fingerprint": hashlib.sha256(cert).hexdigest().upper()}


class Grants:
    """No panel credentials are retained. Restarting the panel closes all grants."""
    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def revoke(self, subject=None):
        with self.lock:
            self.entries = {k: v for k, v in self.entries.items() if subject and v[2] != subject}

    def issue(self, cfg, app, subject):
        ticket = secrets.token_urlsafe(32)
        with self.lock:
            now = time.monotonic()
            self.entries = {k: v for k, v in self.entries.items() if v[0] > now}
            if len(self.entries) >= 512:
                raise ValueError("Too many apps open. Close unused sessions by signing out.")
            self.entries[ticket] = (now + 30, app, subject, "ticket", cfg["secret"])
        return {"url": f"https://{cfg['prefix']}-{app}.local:9443/__vs/open", "ticket": ticket}

    def check(self, cfg, payload, valid):
        kind = "ticket" if "ticket" in payload else "session"
        key, app = payload.get(kind), payload.get("app")
        if not isinstance(key, str) or not isinstance(app, str) or app not in cfg["apps"]:
            return None
        with self.lock:
            entry = self.entries.get(key)
            if not entry:
                return None
            deadline, target, subject, purpose, secret = entry
            if target != app or purpose != kind or secret != cfg["secret"]:
                return None
            if time.monotonic() >= deadline or not valid(subject):
                del self.entries[key]
                return None
            if kind == "session":
                return {"ok": True}
            del self.entries[key]
            session = secrets.token_urlsafe(32)
            ttl = 600 if app == "dockge" else 3600
            self.entries[session] = (time.monotonic() + ttl, app, subject, "session", secret)
            return {"session": session, "ttl": ttl}


if __name__ == "__main__":
    print(json.dumps(targets(Path(sys.argv[1])), sort_keys=True))
