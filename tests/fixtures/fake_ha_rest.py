#!/usr/bin/env python3
"""Fake Home Assistant REST server for the write-service tests (slice 2 plan section 8).

It copies what a disposable Home Assistant 2026.6.4 did.  It does not run automations.  All tokens and
entities are fictional.  In process: FakeHA().start().  As a command: fake_ha_rest.py --port 0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ADMIN_TOKEN = "fictional-admin-token"
USER_TOKEN = "fictional-user-token"
READONLY_TOKEN = "fictional-read-only-token"
CONFIG_PREFIX = "/api/config/automation/config/"
DEVICE_PART = re.compile(r"'(switch\.[a-z0-9_]+)': \[device_id\('\1'\), states\['\1'\]\.state if states\['\1'\] "
                         r"else none\]")
FRESHNESS = re.compile(
    r"\{% set s = states\['(sensor\.[a-z0-9_]+)'\] %\}\{% if s %\}"
    r"\{\{ s\.state \}\}\|\{\{ \(now\(\)-s\.last_reported\)\.total_seconds\(\) \}\}\{% endif %\}")


class FakeHA:
    def __init__(self, clock=time.time, port=0):
        self.clock = clock
        self.port = port
        self.url = ""
        self.tokens = {ADMIN_TOKEN: "admin", USER_TOKEN: "user", READONLY_TOKEN: "read_only"}
        self.version = "2026.6.4"
        self.calls = []
        self.configs = {}
        self.devices = {}  # entity id: device id.  An entity not named here has no device.
        self.notifications = []
        self.reload_delay = 0
        self.include_automations = True
        self.drop_after_write = False
        self.redirect_next = None
        self._states = {}
        self._automations = {}  # config id -> {entity_id, ready_at, state}
        self._stuck = set()
        self._failures = []
        self._delays = []
        self._lock = threading.RLock()
        self._server = None

    # -- control ------------------------------------------------------------
    def start(self):
        owner = self

        class Handler(_Handler):
            ha = owner

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def set_state(self, entity_id, state, attributes=None, posted=False):
        with self._lock:
            now = self.clock()
            old = self._states.get(entity_id)
            attributes = dict(attributes) if attributes is not None else dict(old["attributes"] if old else {})
            entry = {"state": str(state), "attributes": attributes, "posted": posted,
                     "live_reported": now, "last_changed": now, "last_updated": now, "last_reported": now}
            if old:
                if old["state"] == entry["state"]:
                    entry["last_changed"] = old["last_changed"]
                    if old["attributes"] == attributes:
                        # What REST showed: the cached copy does not advance on a repeated value.
                        entry["last_updated"] = old["last_updated"]
                        entry["last_reported"] = old["last_reported"]
            self._states[entity_id] = entry

    def remove_state(self, entity_id):
        with self._lock:
            self._states.pop(entity_id, None)

    def state(self, entity_id):
        with self._lock:
            entry = self._states.get(entity_id)
            return entry["state"] if entry else None

    def set_automation_state(self, config_id, state):
        with self._lock:
            self._automations[config_id]["state"] = state

    def stuck_on(self, entity_id, stuck=True):
        with self._lock:
            (self._stuck.add if stuck else self._stuck.discard)(entity_id)

    def fail_next(self, path="/api/", status=500, method=None, count=1):
        with self._lock:
            self._failures.extend([(method, path, status)] * count)

    def delay(self, path, seconds):
        """Hang every request whose path contains `path`, without holding up the others.  0 removes it."""
        self._delays = [d for d in self._delays if d[0] != path] + ([(path, seconds)] if seconds else [])

    def revoke_token(self, token):
        with self._lock:
            self.tokens.pop(token, None)

    def restart(self, target_unavailable=True):
        with self._lock:
            for entity_id in [e for e, v in self._states.items() if v["posted"]]:
                del self._states[entity_id]
            if target_unavailable:
                for entity_id in [e for e in self._states if e.startswith("switch.")]:
                    self.set_state(entity_id, "unavailable")

    # -- views --------------------------------------------------------------
    @staticmethod
    def _stamp(value):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()

    def _view(self, entity_id):
        entry = self._states[entity_id]
        return {"entity_id": entity_id, "state": entry["state"], "attributes": entry["attributes"],
                "last_changed": self._stamp(entry["last_changed"]),
                "last_updated": self._stamp(entry["last_updated"]),
                "last_reported": self._stamp(entry["last_reported"])}

    def _automation_views(self):
        now = self.clock()
        views = []
        for config_id, entity in self._automations.items():
            if not entity.get("ready") and now < entity["ready_at"]:
                continue
            entity["ready"] = True  # a later clock step does not unload it
            stamp = self._stamp(entity["ready_at"])
            views.append({"entity_id": entity["entity_id"], "state": entity["state"],
                          "attributes": {"id": config_id, "friendly_name": entity["alias"]},
                          "last_changed": stamp, "last_updated": stamp, "last_reported": stamp})
        return views

    def _all_views(self):
        return [self._view(e) for e in self._states] + self._automation_views()

    def _one_view(self, entity_id):
        for view in self._all_views():
            if view["entity_id"] == entity_id:
                return view
        return None

    # -- automation config ----------------------------------------------------
    def _write_config(self, url_id, body):
        if not isinstance(body, dict):
            return 400, {"message": "Message malformed: expected a dictionary"}
        for plural, singular in (("triggers", "trigger"), ("actions", "action")):
            if not isinstance(body.get(plural, body.get(singular)), (list, dict)):
                return 400, {"message": "Message malformed: required key not provided @ data['%s']" % plural}
        stored = {"id": url_id}
        stored.update(body)  # the body id wins, as in Home Assistant
        config_id = str(stored["id"])
        self.configs[config_id] = stored
        if self.include_automations:
            alias = str(stored.get("alias") or config_id)
            existing = self._automations.get(config_id)
            if existing:
                existing["alias"] = alias
            else:
                base = "automation." + (re.sub(r"[^a-z0-9]+", "_", alias.lower()).strip("_") or "unnamed")
                taken = {a["entity_id"] for a in self._automations.values()}
                entity_id, number = base, 1
                while entity_id in taken:
                    number += 1
                    entity_id = "%s_%d" % (base, number)
                self._automations[config_id] = {"entity_id": entity_id, "alias": alias, "state": "on",
                                                "ready_at": self.clock() + self.reload_delay}
        return 200, {"result": "ok"}

    # -- services ---------------------------------------------------------------
    def _service(self, domain, service, body):
        targets = body.get("entity_id") or []
        targets = [targets] if isinstance(targets, str) else list(targets)
        if domain == "persistent_notification":
            if service == "dismiss":
                self.notifications = [n for n in self.notifications
                                      if n.get("notification_id") != body.get("notification_id")]
            else:
                self.notifications.append(body)
            return 200, []
        changed = []
        if domain == "switch" and service in ("turn_on", "turn_off", "toggle"):
            for entity_id in targets:
                current = self.state(entity_id)
                if current in (None, "unavailable"):
                    continue
                new = {"turn_on": "on", "turn_off": "off"}.get(service, "off" if current == "on" else "on")
                if new == "off" and entity_id in self._stuck:
                    continue
                if new != current:
                    self.set_state(entity_id, new)
                    changed.append(self._view(entity_id))
            return 200, changed
        if domain == "automation" and service in ("turn_on", "turn_off", "trigger"):
            for automation in self._automations.values():
                if automation["entity_id"] in targets and service != "trigger":
                    automation["state"] = "on" if service == "turn_on" else "off"
            return 200, changed
        return 400, {"message": "Service not found"}

    # -- routing ------------------------------------------------------------------
    def handle(self, method, path, role, body):
        """Return (status, payload).  A str payload is sent as text."""
        unauthorized = (401, "401: Unauthorized")
        if role is None:
            return unauthorized
        admin = role == "admin"
        if method == "GET" and path == "/api/":
            return 200, {"message": "API running."}
        if method == "GET" and path == "/api/config":
            return 200, {"version": self.version, "state": "RUNNING"}
        if method == "GET" and path == "/api/states":
            return 200, self._all_views()
        if path.startswith("/api/states/"):
            entity_id = path[len("/api/states/"):]
            if method == "GET":
                view = self._one_view(entity_id)
                return (200, view) if view else (404, {"message": "Entity not found."})
            if method == "POST":
                if not admin:
                    return unauthorized
                if not isinstance(body, dict) or "state" not in body:
                    return 400, {"message": "No state specified."}
                existed = entity_id in self._states
                posted = self._states[entity_id]["posted"] if existed else True
                self.set_state(entity_id, body["state"], body.get("attributes") or {}, posted=posted)
                return (200 if existed else 201), self._view(entity_id)
        if method == "POST" and path.startswith("/api/services/"):
            if role == "read_only":
                return unauthorized
            parts = path[len("/api/services/"):].split("/")
            if len(parts) == 2 and isinstance(body or {}, dict):
                return self._service(parts[0], parts[1], body or {})
        if method == "POST" and path == "/api/config/core/check_config":
            return (200, {"result": "valid", "errors": None}) if admin else unauthorized
        if method == "POST" and path == "/api/template":
            if not admin:
                return unauthorized
            template = str(body.get("template")) if isinstance(body, dict) else ""
            parts = list(DEVICE_PART.finditer(template))
            if parts and template == "{{ {%s} | to_json }}" % ", ".join(part.group(0) for part in parts):
                asked = [(part.group(1), self.state(part.group(1))) for part in parts]
                return 200, json.dumps({name: [None if state is None else self.devices.get(name), state]
                                        for name, state in asked})
            match = FRESHNESS.fullmatch(template)
            if not match:
                return 400, {"message": "Error rendering template: not supported by the fake"}
            entry = self._states.get(match.group(1))
            if not entry:
                return 200, ""
            return 200, "%s|%s" % (entry["state"], float(self.clock() - entry["live_reported"]))
        if path.startswith(CONFIG_PREFIX):
            if not admin:
                return unauthorized
            config_id = path[len(CONFIG_PREFIX):]
            if method == "GET":
                stored = self.configs.get(config_id)
                return (200, stored) if stored else (404, {"message": "Resource not found"})
            if method == "POST":
                return self._write_config(config_id, body)
            if method == "DELETE":
                if config_id not in self.configs:
                    return 400, {"message": "Resource not found"}
                del self.configs[config_id]
                self._automations.pop(config_id, None)
                return 200, {"result": "ok"}
        return 404, {"message": "Not found"}


class _Handler(BaseHTTPRequestHandler):
    ha = None

    def log_message(self, *args):
        pass

    def _send(self, status, payload, headers=()):
        text = isinstance(payload, str)
        data = (payload if text else json.dumps(payload)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8" if text else "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        try:
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True  # the client gave up on a delayed answer

    def _dispatch(self):
        ha = self.ha
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        for part, seconds in list(ha._delays):
            if part in self.path:
                time.sleep(seconds)
        with ha._lock:
            header = self.headers.get("Authorization", "")
            role = ha.tokens.get(header[7:]) if header.startswith("Bearer ") else None
            call = {"method": self.command, "path": self.path, "role": role, "status": None, "body": body}
            ha.calls.append(call)
            headers = ()
            failure = next((f for f in ha._failures
                            if f[1] in self.path and f[0] in (None, self.command)), None)
            if ha.redirect_next:
                status, payload, headers = 302, "", (("Location", ha.redirect_next),)
                ha.redirect_next = None
            elif failure:
                ha._failures.remove(failure)
                status, payload = failure[2], {"message": "Fictional failure"}
            else:
                status, payload = ha.handle(self.command, self.path, role, body)
            call["status"] = status
            if ha.drop_after_write and self.command in ("POST", "DELETE") and self.path.startswith(CONFIG_PREFIX):
                ha.drop_after_write = False
                self.close_connection = True
                return
            self._send(status, payload, headers)

    do_GET = do_POST = do_DELETE = _dispatch


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    ha = FakeHA(port=args.port)
    ha.set_state("sensor.cabin_temperature", "50",
                 {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature (fictional)"})
    ha.set_state("switch.cabin_heater", "off", {"friendly_name": "Cabin heater (fictional)"})
    ha.start()
    print(ha.url, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        ha.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
