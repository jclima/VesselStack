#!/usr/bin/env python3
"""Boat Hub says plainly that a source is unreachable, and the Settings pages offer the Claude CLI key.

All data is fictional.
"""
import io
import json
import re
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app

PLAIN = "Boat Chat could not read Signal K."
REFUSED = "<urlopen error [Errno 61] Connection refused>"


class InsightsErrorTests(unittest.TestCase):
    def setUp(self):
        self.cached = {"current_telemetry": {"values": {}, "signalk_error": REFUSED},
                       "ha_states": {"input_select.boat_watch_mode": {"error": REFUSED}}}
        self.log = io.StringIO()
        for patcher in (
            mock.patch.object(app.telemetry_cache, "get_summary", lambda *a, **k: self.cached),
            mock.patch.object(app, "last_trip_window", return_value=None),
            mock.patch.object(app.session_store, "list_maintenance", return_value=[]),
            mock.patch.object(app, "maintenance_schedule_now",
                              return_value={"tasks": [], "unranked": [], "engines": {}}),
            mock.patch.object(app, "_LOGGED_SOURCE_ERRORS", {}, create=True),
            mock.patch.object(sys, "stderr", self.log),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_plain(self, payload):
        self.assertEqual(PLAIN, payload["ais"]["error"])
        text = json.dumps(payload)
        self.assertNotIn("urlopen", text)
        self.assertNotIn("Errno", text)

    def test_a_cached_ais_error_is_plain_and_logged_once(self):
        self.cached["ais"] = {"error": REFUSED, "targets": []}
        self.assert_plain(app.experience_insights())
        app.experience_insights()  # browser alerts ask every minute
        self.assertEqual(1, self.log.getvalue().count("Connection refused"))

    def test_a_live_ais_error_is_plain(self):
        with mock.patch.object(app, "http_get_json",
                               side_effect=urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))):
            self.assert_plain(app.experience_insights())
        self.assertIn("Connection refused", self.log.getvalue())

    def test_the_log_holds_no_credentials(self):
        detail = "URL can't contain control characters. 'http://owner" ":hunter2@boat.example:3000/x?token=abc123' tok-example"
        self.cached["ais"] = {"error": detail + "\nsecond line", "targets": []}
        with mock.patch.dict("os.environ", {"SIGNALK_READ_TOKEN": "tok-example"}):
            self.assert_plain(app.experience_insights())
        logged = self.log.getvalue()
        self.assertIn("control characters", logged)
        for secret in ("hunter2", "abc123", "tok-example"):
            self.assertNotIn(secret, logged)
        self.assertEqual(1, logged.count("\n"))

    def test_the_read_token_instruction_is_kept(self):
        self.cached["ais"] = {"error": app.SIGNALK_AUTH_REQUIRED_ERROR, "targets": []}
        self.assertEqual(app.SIGNALK_AUTH_REQUIRED_ERROR, app.experience_insights()["ais"]["error"])

    def test_no_error_stays_empty(self):
        self.cached["ais"] = {"targets": [], "target_count": 0}
        self.assertIsNone(app.experience_insights()["ais"]["error"])
        self.assertEqual("", self.log.getvalue())


class SettingsPageTests(unittest.TestCase):
    def test_the_anthropic_key_shows_for_claude_cli(self):
        page = (ROOT / "boat-chat/static/index.html").read_text(encoding="utf-8")
        section = re.search(r'data-provider-config="([^"]+)">\s*<legend>Anthropic</legend>', page)
        self.assertEqual({"anthropic", "claude_cli"}, set(section.group(1).split()))


if __name__ == "__main__":
    unittest.main()
