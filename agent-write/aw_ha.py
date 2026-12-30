"""The write service's Home Assistant client: loopback only, no proxy, no redirects, bounded.

This is the only module that knows Home Assistant's URLs.  Errors carry a fixed code and sentence and
never the token, the answer or an exception text.  http.client follows no redirect and reads no proxy
setting.  Every call has one overall deadline, not only a per-read timeout: connecting spends from it
too (each address of "localhost" may take the full time to refuse; loopback answers at once).
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

MAX_BYTES = 4 * 1024 * 1024
LOOPBACK = ("127.0.0.1", "::1", "localhost")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{1,4096}")
SENSOR = re.compile(r"sensor\.[a-z0-9_]+")
ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+")
SWITCH = re.compile(r"switch\.[a-z0-9_]+")
AUTOMATION_ID = re.compile(r"vesselstack_agent_[0-9a-f]{12}")
EXISTING_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
PERMIT_PREFIX = "sensor.vesselstack_agent_permit_"
CONFIG = "/api/config/automation/config/"
FRESHNESS = ("{%% set s = states['%s'] %%}{%% if s %%}{{ s.state }}|{{ (now()-s.last_reported).total_seconds() }}"
             "{%% endif %%}")
# One switch's part of the device lookup: [device id, state], null for what Home Assistant does not have.
DEVICE = "'%s': [device_id('%s'), states['%s'].state if states['%s'] else none]"
MESSAGES = {
    "ha_unreachable": "Home Assistant did not answer as expected.",
    "token_rejected": "Home Assistant rejected the token, or it is not an administrator's. Enter a new one.",
}


class HAError(Exception):
    def __init__(self, code="ha_unreachable"):
        super().__init__(MESSAGES[code])
        self.code = code


class HA:
    def __init__(self, url, token, timeout=10, transport=None):
        parts = urlsplit(str(url))
        try:
            port = parts.port
        except ValueError:
            port = None
        if (parts.scheme != "http" or parts.hostname not in LOOPBACK or "@" in parts.netloc
                or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise ValueError("Home Assistant must be a plain http address on this computer.")
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ValueError("The Home Assistant token has characters that are not allowed.")
        self.host, self.port = parts.hostname, port or 80
        self.timeout = timeout
        self.rejected = False  # after one 401 nothing more is sent: Home Assistant bans repeat offenders
        self.reachable = True
        self._token = token
        self._limits = threading.local()  # per thread: the guard and each request share this client
        self._transport = transport or self._http

    @contextmanager
    def limit(self, left):
        """Bound this thread's calls by `left()`, the seconds remaining.  Nested limits take the least."""
        outer = getattr(self._limits, "active", ())
        self._limits.active = outer + (left,)
        try:
            yield
        finally:
            self._limits.active = outer

    def __repr__(self):
        return "<HA %s:%s>" % (self.host, self.port)

    def _http(self, method, path, data, token, timeout):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        timer = None
        deadline = time.monotonic() + timeout
        try:
            connection.connect()
            sock = connection.sock
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout()
            sock.settimeout(left)

            def expire():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(left, expire)
            timer.daemon = True
            timer.start()
            headers = {"Authorization": "Bearer " + token, "Connection": "close"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            return response.status, response.read(MAX_BYTES + 1)
        finally:
            if timer:
                timer.cancel()
            connection.close()

    def _call(self, method, path, body=None, timeout=None, ok=(200,)):
        """(status, raw bytes) for a status in `ok`, else HAError."""
        if self.rejected:
            raise HAError("token_rejected")
        timeout = timeout or self.timeout
        for left in getattr(self._limits, "active", ()):
            timeout = min(timeout, left())
        if timeout <= 0:
            raise HAError()  # out of time: nothing is sent
        data = None if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
        try:
            status, raw = self._transport(method, path, data, self._token, timeout)
        except (OSError, http.client.HTTPException, ValueError):
            self.reachable = False
            raise HAError() from None
        self.reachable = True
        if status == 401:
            self.rejected = True
            raise HAError("token_rejected")
        if status not in ok or len(raw) > MAX_BYTES:
            raise HAError()
        return status, raw

    def _json(self, raw, kind):
        try:
            value = json.loads(raw.decode("utf-8"), parse_constant=lambda _: None)  # no NaN from outside
        except (ValueError, RecursionError):
            raise HAError() from None
        if not isinstance(value, kind):
            raise HAError()
        return value

    @staticmethod
    def _check(pattern, value):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("not an allowed identifier")
        return value

    # -- reads ----------------------------------------------------------------
    def version(self, timeout=None):
        return str(self._json(self._call("GET", "/api/config", timeout=timeout)[1], dict).get("version"))

    def require_admin(self, timeout=None):
        """A non-administrator gets 401 here, which counts as a rejected token."""
        self._call("POST", "/api/config/core/check_config", timeout=timeout)

    def get_states(self, timeout=None):
        values = self._json(self._call("GET", "/api/states", timeout=timeout)[1], list)
        return [v for v in values if isinstance(v, dict) and isinstance(v.get("entity_id"), str)
                and isinstance(v.get("attributes", {}), dict)]

    def get_state(self, entity_id, timeout=None):
        """The state string, or None when the entity does not exist."""
        self._check(ENTITY, entity_id)
        status, raw = self._call("GET", "/api/states/" + entity_id, timeout=timeout, ok=(200, 404))
        return None if status == 404 else str(self._json(raw, dict).get("state"))

    def freshness(self, sensor, timeout=None):
        """(state, seconds since last reported), or None.  Only the template sees repeated reports."""
        self._check(SENSOR, sensor)
        raw = self._call("POST", "/api/template", {"template": FRESHNESS % sensor}, timeout=timeout)[1]
        state, separator, age = raw.decode("utf-8", "replace").strip().rpartition("|")
        try:
            return (state, float(age)) if separator else None
        except ValueError:
            return None

    def device_ids(self, switches, timeout=None):
        """{switch: (device id or None, state or None)}.  HAError: the lookup failed, which is not "none"."""
        for switch in switches:
            self._check(SWITCH, switch)
        template = "{{ {%s} | to_json }}" % ", ".join(DEVICE % ((switch,) * 4) for switch in switches)
        values = self._json(self._call("POST", "/api/template", {"template": template}, timeout=timeout)[1], dict)
        found = {}
        for switch in switches:
            pair = values.get(switch)
            if not (isinstance(pair, list) and len(pair) == 2
                    and all(value is None or isinstance(value, str) for value in pair)
                    and len(pair[0] or "") <= 255):
                raise HAError()
            found[switch] = (pair[0] or None, pair[1])
        return found

    def get_config(self, automation_id, timeout=None):
        """The stored automation config, or None when Home Assistant answers 404."""
        self._check(EXISTING_ID, automation_id)
        status, raw = self._call("GET", CONFIG + automation_id, timeout=timeout, ok=(200, 404))
        return None if status == 404 else self._json(raw, dict)

    # -- writes -----------------------------------------------------------------
    def post_config(self, automation_id, config, timeout=None):
        """True when saved, False when Home Assistant refused it.  HAError: the outcome is unknown."""
        self._check(AUTOMATION_ID, automation_id)
        if config.get("id") != automation_id:  # Home Assistant would store it under the body's id
            raise ValueError("the body id differs from the URL id")
        return self._call("POST", CONFIG + automation_id, config, timeout=timeout, ok=(200, 400))[0] == 200

    def delete_config(self, automation_id, timeout=None):
        """Ask for removal.  400 is the answer for an absent id; the caller confirms with get_config."""
        self._check(AUTOMATION_ID, automation_id)
        self._call("DELETE", CONFIG + automation_id, timeout=timeout, ok=(200, 400))

    def turn_off(self, switch, timeout=None):
        """The only switching call there is."""
        self._check(SWITCH, switch)
        self._call("POST", "/api/services/switch/turn_off", {"entity_id": switch}, timeout=timeout)

    def post_permit(self, automation_id, value, cold_since, timeout=None):
        self._check(AUTOMATION_ID, automation_id)
        entity = PERMIT_PREFIX + automation_id[len("vesselstack_agent_"):]
        body = {"state": str(int(value)), "attributes": {"cold_since": int(cold_since)}}
        self._call("POST", "/api/states/" + entity, body, timeout=timeout, ok=(200, 201))

    def dismiss(self, automation_id, timeout=None):
        """Take back the notification this service created for one automation."""
        self._check(AUTOMATION_ID, automation_id)
        self._call("POST", "/api/services/persistent_notification/dismiss", {"notification_id": automation_id},
                   timeout=timeout)

    def notify(self, automation_id, message, timeout=None):
        self._check(AUTOMATION_ID, automation_id)
        self._call("POST", "/api/services/persistent_notification/create",
                   {"notification_id": automation_id, "title": "VesselStack", "message": message}, timeout=timeout)
