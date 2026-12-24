"""SIGNALK_READ_TOKEN: the shared read-only Signal K device token for VesselStack's readers."""
from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "displays"))

import app  # noqa: E402
import telemetry_indexer  # noqa: E402
from common import config_registry  # noqa: E402
from tests import test_alerts  # noqa: E402

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJkZXZpY2UiOiJ2cyJ9.c2lnbmF0dXJlLXNlY3JldA"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class RegistryTests(unittest.TestCase):
    def test_default_empty_and_valid_values(self):
        self.assertEqual(config_registry.SETTINGS["SIGNALK_READ_TOKEN"].default, "")
        self.assertEqual(config_registry.validate_value("SIGNALK_READ_TOKEN", ""), "")
        self.assertEqual(config_registry.validate_value("SIGNALK_READ_TOKEN", TOKEN), TOKEN)

    def test_invalid_values_rejected(self):
        for bad in ("not-a-jwt", "a.b", "a.b.c d", "a.b.c$", "a." + "b" * 4096 + ".c"):
            with self.assertRaises(ValueError):
                config_registry.validate_value("SIGNALK_READ_TOKEN", bad)

    def test_example_env_lists_it_empty(self):
        text = (ROOT / "vesselstack.example.env").read_text()
        self.assertRegex(text, r'(?m)^SIGNALK_READ_TOKEN=""$')

    def test_not_a_boat_chat_setting(self):
        # Owner-managed via vesselstackctl, never editable on the Boat Chat settings page.
        self.assertTrue("SIGNALK_READ_TOKEN" not in app.SETTING_KEYS or "SIGNALK_READ_TOKEN" in app.SECRET_SETTING_KEYS)
        self.assertNotIn("SIGNALK_READ_TOKEN", app.SETTING_KEYS)


class BoatChatTests(unittest.TestCase):
    def setUp(self):
        self.seen = []

    def _ok(self, req, timeout=None):
        self.seen.append(dict(req.header_items()))
        return _Response(b'{"name": "x"}')

    def _unauthorized(self, req, timeout=None):
        self.seen.append(dict(req.header_items()))
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"bad auth token"))

    def test_bearer_header_sent_when_set(self):
        with mock.patch.dict(os.environ, {"SIGNALK_READ_TOKEN": TOKEN}), \
                mock.patch("urllib.request.urlopen", self._ok):
            app.get_signalk_self()
            app.get_signalk_vessels()
        self.assertEqual(len(self.seen), 2)
        for headers in self.seen:
            self.assertEqual(headers.get("Authorization"), f"Bearer {TOKEN}")

    def test_no_header_without_token(self):
        env = {k: v for k, v in os.environ.items() if k != "SIGNALK_READ_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", self._ok):
            app.get_signalk_self()
        self.assertNotIn("Authorization", self.seen[0])

    def test_401_is_auth_required_without_token_text(self):
        with mock.patch.dict(os.environ, {"SIGNALK_READ_TOKEN": TOKEN}), \
                mock.patch("urllib.request.urlopen", self._unauthorized):
            for result in (app.get_signalk_self(), app.get_signalk_vessels()):
                self.assertEqual(result["error_kind"], "signalk_auth_required")
                self.assertIn("sudo vesselstackctl signalk-token request", result["error"])
                text = json.dumps(result)
                self.assertNotIn(TOKEN, text)
                self.assertNotIn("bad auth token", text)


class TelemetryTests(unittest.TestCase):
    AUTH = {"current_telemetry": {"signalk_error": app.SIGNALK_AUTH_REQUIRED_ERROR, "signalk_error_kind": "signalk_auth_required"},
            "source_availability": {"signalk": "auth_required", "home_assistant": "available"}}

    def test_auth_required_is_its_own_class(self):
        self.assertEqual(telemetry_indexer._error_payload(self.AUTH), "signalk_auth_required")
        other = {"current_telemetry": {"signalk_error": "timed out"}}
        self.assertEqual(telemetry_indexer._error_payload(other), "signalk_error")
        with_ha = dict(self.AUTH, source_availability={"home_assistant": "error"})
        self.assertEqual(telemetry_indexer._error_payload(with_ha), "home_assistant_error")

    def test_sample_skip_exits_zero_and_logs(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(telemetry_indexer, "ModeLock", lambda _mode: contextlib.nullcontext()), \
                mock.patch.object(telemetry_indexer.owner_store, "startup"), \
                mock.patch.object(telemetry_indexer.profile_runtime, "scope", lambda *a, **k: contextlib.nullcontext()), \
                mock.patch.object(telemetry_indexer, "refresh_latest_context", return_value=self.AUTH), \
                mock.patch.object(sys, "argv", ["telemetry_indexer", "sample", "--quiet"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            telemetry_indexer.main()   # no SystemExit
        result = json.loads(out.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("error_class"), "signalk_auth_required")
        self.assertIn("signalk-token request", err.getvalue())


class InstallRenderingTests(unittest.TestCase):
    """Source-level checks; tests/test-clean-install.sh exercises the real render on Linux."""
    src = (ROOT / "install.sh").read_text()

    def test_default_and_key_list(self):
        self.assertIn(': "${SIGNALK_READ_TOKEN:=}"', self.src)
        self.assertIn("\nDISPLAYS_SIGNALK_TOKEN\nSIGNALK_READ_TOKEN\n", self.src)
        self.assertIn("for key in DISPLAYS_SIGNALK_TOKEN DISPLAYS_HA_TOKEN SIGNALK_READ_TOKEN; do", self.src)
        self.assertIn("SIGNALK_READ_TOKEN must be a Signal K device token", self.src)

    def test_boat_chat_env_deletes_then_writes_only_when_set(self):
        self.assertIn("    SIGNALK_URL SIGNALK_READ_TOKEN HOME_ASSISTANT_URL \\\n", self.src)
        self.assertIn('if [ -n "$SIGNALK_READ_TOKEN" ]; then env_line SIGNALK_READ_TOKEN "$SIGNALK_READ_TOKEN"; fi', self.src)

    def test_bridge_falls_back_to_read_token(self):
        self.assertIn('DISPLAYS_SIGNALK_TOKEN="${DISPLAYS_SIGNALK_TOKEN:-$SIGNALK_READ_TOKEN}"', self.src)

    def test_alerts_and_telemetry_units_read_boat_chat_env(self):
        for unit in ("vesselstack-alerts.service.in", "vesselstack-telemetry-sample.service.in", "vesselstack-chat.service.in"):
            text = (ROOT / "systemd" / unit).read_text()
            self.assertRegex(text, r"(?m)^EnvironmentFile=@VESSELSTACK_ROOT@/config/boat-chat\.env$", unit)


class AlertsTests(unittest.TestCase):
    def harness(self, **extra):
        h = test_alerts.Harness(self, ALERT_HEARTBEAT_URL="https://hc.example.org/ping", **extra)
        h.sk_status, h.sk_headers = 401, []
        inner = h.io.http

        def http(method, url, headers=None, body=None, timeout=10):
            if url.endswith("/signalk/v1/api/vessels/self"):
                h.io.requests.append((method, url))
                h.sk_headers.append(dict(headers or {}))
                return h.sk_status, b"bad auth token" if h.sk_status == 401 else b"{}"
            return inner(method, url, headers, body, timeout)
        h.io.http = http
        return h

    def auth_texts(self, h):
        return [t for t in h.texts() if "Signal K refuses" in t or "Signal K data reads work again" in t]

    def test_alerts_once_on_change_and_never_fails_heartbeat(self):
        h = self.harness()
        for _ in range(4):
            h.run(3700)   # past ALERT_REPEAT_MINUTES=60 each time
        self.assertEqual(len([t for t in self.auth_texts(h) if "refuses" in t]), 1)
        self.assertTrue(h.state().get("signalk_auth_required"))
        h.sk_status = 200
        for _ in range(3):
            h.run(3700)
        texts = self.auth_texts(h)
        self.assertEqual(len(texts), 2)
        self.assertIn("work again", texts[-1])
        self.assertNotIn("signalk_auth_required", h.state())
        heartbeats = [u for _, u in h.io.requests if u.startswith("https://hc.example.org")]
        self.assertTrue(heartbeats)
        self.assertFalse([u for u in heartbeats if u.endswith("/fail")], heartbeats)

    def test_unreachable_signalk_leaves_flag(self):
        h = self.harness()
        h.run()
        h.sk_status = 503
        h.run(3700)
        self.assertTrue(h.state().get("signalk_auth_required"))
        self.assertEqual(len(self.auth_texts(h)), 1)

    def test_token_sent_and_never_printed(self):
        h = self.harness(SIGNALK_READ_TOKEN=TOKEN)
        h.run()
        self.assertEqual(h.sk_headers[0].get("Authorization"), f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, h.err.getvalue() + h.out + json.dumps(h.state()))

    def test_no_header_without_token(self):
        h = self.harness()
        h.run()
        self.assertNotIn("Authorization", h.sk_headers[0])


class DisplaysTests(unittest.TestCase):
    def setUp(self):
        import bridge
        self.bridge = bridge
        self.cls = next(c for c in vars(bridge).values() if isinstance(c, type) and hasattr(c, "_warn_if_quiet"))

    def test_quiet_connection_warns_once(self):
        obj = self.cls.__new__(self.cls)
        now = [1000.0]
        obj.clock = lambda: now[0]
        obj._last_delta_at, obj._quiet_warned = 1000.0, False
        now[0] += self.bridge.NO_DELTA_WARN_S - 1
        with self.assertNoLogs(self.bridge.LOG, logging.WARNING):
            obj._warn_if_quiet()
        now[0] += 2
        with self.assertLogs(self.bridge.LOG, logging.WARNING) as logs:
            obj._warn_if_quiet()
            obj._warn_if_quiet()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("SIGNALK_READ_TOKEN", logs.output[0])

    def test_catalog_hint_names_read_token(self):
        text = (ROOT / "displays" / "catalog.py").read_text()
        self.assertIn("check SIGNALK_READ_TOKEN (sudo vesselstackctl signalk-token status) or DISPLAYS_SIGNALK_TOKEN", text)
        self.assertTrue(re.search(r"status_code\", None\) == 401", (ROOT / "displays" / "bridge.py").read_text()))


if __name__ == "__main__":
    unittest.main()
