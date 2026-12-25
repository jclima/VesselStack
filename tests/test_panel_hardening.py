#!/usr/bin/env python3
"""Control Panel hardening: gateway client addresses, access codes, connection limits, caches and boat status."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vesselstack_control_panel_hardening", ROOT / "control-panel/app.py")
assert SPEC and SPEC.loader
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)

TOKEN = "test-panel-token"
SECRET = "g" * 40


class PanelCase(unittest.TestCase):
    """A panel on a free loopback port with every path inside a temporary folder."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="vesselstack-hardening-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        self.data = self.root / "data"
        (self.data / "boat-chat").mkdir(parents=True)
        self.vessel = self.root / "config" / "vesselstack.env"
        self.vessel.write_text(f"VESSELSTACK_DATA={self.data}\n")
        self.chat = self.root / "config" / "boat-chat.env"
        self.chat.write_text("")
        self.panel_env = self.root / "config" / "control-panel.env"
        self.panel_env.write_text(f"CONTROL_PANEL_TOKEN={TOKEN}\n")
        for name, value in (("ROOT", self.root), ("VESSEL_ENV", self.vessel), ("CHAT_ENV", self.chat),
                            ("PANEL_ENV", self.panel_env), ("CONFIG_BACKUP_ROOT", self.root / "backups"),
                            ("LOGIN_THROTTLE", panel.vsauth.LoginThrottle())):
            self.patch(panel, name, value)
        environment = mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("SECURE_APP_ACCESS", None)
        os.environ.pop("BOAT_CHAT_ENV", None)
        quiet = mock.patch.object(panel.ControlPanelHandler, "log_message", lambda *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def serve(self, **kwargs):
        server = panel.ControlPanelServer(("127.0.0.1", 0), panel.ControlPanelHandler, **kwargs)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        return server

    def call(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        data = None
        if method == "POST":
            data = json.dumps(body or {}).encode()
            headers.setdefault("Content-Type", "application/json")
            headers.setdefault("Origin", f"http://127.0.0.1:{self.port}")
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


class GatewayClientTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.patch(panel.gateway, "configuration", lambda: {"secret": SECRET})
        panel.auth_store().set_passphrase("correct horse battery staple")
        self.serve()

    def login(self, client=None, secret=SECRET, passphrase="wrong passphrase here"):
        headers = {}
        if secret:
            headers["X-VesselStack-Gateway"] = secret
        if client:
            headers["X-VesselStack-Client"] = client
        return self.call("POST", "/api/auth/login", {"passphrase": passphrase}, headers)[0]

    def lock_out(self, client, **kwargs):
        for _ in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(self.login(client, **kwargs), 401)
        self.assertEqual(self.login(client, **kwargs), 429)

    def test_two_gateway_clients_do_not_share_a_wait(self) -> None:
        self.lock_out("192.0.2.10")
        self.assertEqual(self.login("192.0.2.11", passphrase="correct horse battery staple"), 200)

    def test_a_header_without_the_gateway_secret_is_ignored(self) -> None:
        self.lock_out("192.0.2.10", secret=None)
        self.assertEqual(self.login("192.0.2.11", secret=None), 429)
        self.assertEqual(self.login("192.0.2.12", secret="x" * 40), 429)

    def test_a_missing_or_unreadable_address_falls_back_to_the_socket(self) -> None:
        # An old gateway sends no client header at all.
        self.lock_out(None)
        for value in ("not-an-address", "192.0.2.1, 192.0.2.2", "192.0.2.1:80", ""):
            self.assertEqual(self.login(value), 429, value)

    def test_ipv6_addresses_in_one_64_share_a_wait(self) -> None:
        for index in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(self.login(f"2001:db8:0:1::{index + 1}"), 401)
        self.assertEqual(self.login("2001:db8:0:1:ffff::9"), 429)
        self.assertEqual(self.login("2001:db8:0:2::1"), 401)

    def test_ipv4_mapped_addresses_count_as_ipv4(self) -> None:
        self.lock_out("::ffff:192.0.2.20")
        self.assertEqual(self.login("192.0.2.20"), 429)
        self.assertEqual(self.login("::ffff:192.0.2.21"), 401)

    def test_pairing_is_keyed_by_the_gateway_client(self) -> None:
        def pair(client):
            return self.call("POST", "/api/auth/pair", {"code": "00000-00000"},
                             {"X-VesselStack-Gateway": SECRET, "X-VesselStack-Client": client})[0]
        for _ in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(pair("192.0.2.10"), 401)
        self.assertEqual(pair("192.0.2.10"), 429)
        self.assertEqual(pair("192.0.2.11"), 401)

    def test_the_header_never_authorises_anything(self) -> None:
        handler = panel.ControlPanelHandler.__new__(panel.ControlPanelHandler)
        handler.client_address = ("192.0.2.50", 1)
        handler.headers = {"X-VesselStack-Client": "127.0.0.1", "Host": "127.0.0.1:8780"}
        self.assertEqual(handler.client_ip(), "192.0.2.50")
        self.assertFalse(handler.provider_edit_allowed({"BOAT_CHAT_PROVIDER": "openai"}))
        self.assertFalse(handler.backup_secure())


class ChatAccessTokenTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        panel.write_env(self.chat, {"BOAT_CHAT_ACCESS_TOKEN": "short-code"}, [])
        self.patch(panel, "clear_chat_overrides", lambda *args: None)
        self.patch(panel, "revoke_chat_devices", lambda notes=None: 0)

    def token(self):
        return panel.parse_env(self.chat)["BOAT_CHAT_ACCESS_TOKEN"]

    def test_a_new_short_token_is_refused_and_nothing_is_saved(self) -> None:
        for value in ("x" * 15, "  " + "x" * 15 + "  ", "   "):
            with self.assertRaises(panel.FieldErrors) as caught:
                panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": value, "BOAT_NAME": "Example"})
            self.assertIn("at least 16", caught.exception.fields["BOAT_CHAT_ACCESS_TOKEN"])
            self.assertEqual(self.token(), "short-code")
            self.assertNotIn("Example", self.vessel.read_text())

    def test_sixteen_characters_are_accepted(self) -> None:
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "y" * 16})
        self.assertEqual(self.token(), "y" * 16)

    def test_an_existing_short_token_does_not_block_other_settings(self) -> None:
        for extra in ({}, {"BOAT_CHAT_ACCESS_TOKEN": ""}, {"BOAT_CHAT_ACCESS_TOKEN": "short-code"}):
            panel.update_configuration({"BOAT_NAME": "Example", **extra})
            self.assertEqual(self.token(), "short-code")


if __name__ == "__main__":
    unittest.main()
