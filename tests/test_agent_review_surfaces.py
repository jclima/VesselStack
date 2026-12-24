#!/usr/bin/env python3
"""Review regressions on the Test endpoint and the Control Panel.  Every value is fictional."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_agent_test_endpoint as endpoint
import test_panel_ai_connect as connect

app, panel = endpoint.app, connect.panel


class LanAddressTests(unittest.TestCase):
    """S2: BOAT_CHAT_HOST is a LAN address, so this computer arrives from that address."""

    def call(self, peer, own, headers=None, token="example-admin-code"):
        handler = app.BoatChatHandler.__new__(app.BoatChatHandler)
        handler.client_address = (peer, 1)
        handler.connection = mock.Mock(getsockname=lambda: (own, 8765))
        handler.headers = dict(headers or {})
        if token:
            handler.headers.setdefault("X-Boat-Chat-Token", token)
        handler.device_context = lambda: None
        handler.settings_read_allowed = lambda: True
        handler.read_json_body = lambda: {"provider": "anthropic"}
        sent = []
        handler.send_json = lambda status, body: sent.append((status, body))
        environment = {"BOAT_CHAT_SETTINGS_TOKEN": token, "BOAT_CHAT_HOST": own}
        with mock.patch.object(app, "setting_value", lambda key, default=None: environment.get(key, default)), \
                mock.patch.object(app, "agent_connection_test", return_value={"ok": True}):
            handler.post_agent_test()
        return sent[0]

    def test_s2_the_boats_own_lan_address_may_test(self):
        self.assertEqual(200, self.call("192.0.2.10", "192.0.2.10")[0])
        self.assertEqual(200, self.call("::ffff:192.0.2.10", "192.0.2.10")[0])
        self.assertEqual(403, self.call("192.0.2.11", "192.0.2.10")[0])
        self.assertEqual(403, self.call("192.0.2.10", "192.0.2.10", {"X-Forwarded-For": "192.0.2.77"})[0])
        self.assertEqual(403, self.call("192.0.2.10", "192.0.2.10", {"X-Boat-Chat-Token": "wrong"})[0])

    def test_s2_without_an_admin_code_the_message_says_so(self):
        status, body = self.call("192.0.2.10", "192.0.2.10", token="")
        self.assertEqual((403, "no_admin_code"), (status, body.get("code")))
        self.assertIn("admin code", body["error"])


class PanelTests(unittest.TestCase):
    setUp = connect.PanelAiConnectTests.setUp
    start = connect.PanelAiConnectTests.start
    write_chat = connect.PanelAiConnectTests.write_chat
    post = connect.PanelAiConnectTests.post

    def saved(self):
        return panel.parse_env(self.chat).get("BOAT_CHAT_AGENT_DESTINATION", "")

    def test_s1_the_panel_records_the_destination_when_it_turns_lookups_on(self):
        self.write_chat(BOAT_CHAT_PROVIDER="anthropic", BOAT_CHAT_MODEL="claude-sonnet-5-6")
        self.override.write_text("BOAT_CHAT_AGENT_DESTINATION=xai https://api.grok.com/v1\n")
        panel._update_configuration({"BOAT_CHAT_AGENT_TOOLS": "read"})
        self.assertEqual("anthropic https://api.anthropic.com/v1", self.saved())
        self.assertNotIn("DESTINATION", self.override.read_text())
        self.assertFalse(panel.ai_page_state()["paused"])
        panel._update_configuration({"BOAT_CHAT_PROVIDER": "openrouter", "BOAT_CHAT_MODEL": "example/model"})
        self.assertEqual("anthropic https://api.anthropic.com/v1", self.saved())
        self.assertTrue(panel.ai_page_state()["paused"])
        panel._update_configuration({"BOAT_CHAT_AGENT_DESTINATION": "confirm"})
        self.assertEqual("openrouter https://openrouter.ai/api/v1", self.saved())
        panel._update_configuration({"BOAT_CHAT_AGENT_DESTINATION": "xai https://api.grok.com/v1"})
        self.assertEqual("openrouter https://openrouter.ai/api/v1", self.saved())
        panel._update_configuration({"BOAT_CHAT_AGENT_TOOLS": "off"})
        self.assertEqual("", self.saved())

    def test_s2_the_panel_passes_on_the_no_admin_code_message(self):
        self.boat.reply = (403, {"Content-Type": "application/json"}, json.dumps({"error": "x", "code": "no_admin_code"}).encode())
        status, body = self.post({"gateway": "anthropic", "model": "claude-sonnet-5-6"})
        self.assertIn("Set a Boat Chat admin code", json.dumps(body))

    def test_s7_the_panel_refuses_one_step(self):
        with self.assertRaises(ValueError):
            panel._update_configuration({"BOAT_CHAT_AGENT_MAX_STEPS": "1"})


if __name__ == "__main__":
    unittest.main()
