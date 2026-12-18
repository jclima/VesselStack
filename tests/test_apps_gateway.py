from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
from common import gateway  # noqa: E402

spec = importlib.util.spec_from_file_location("vesselstack_apps_panel_gateway", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class GatewayTests(unittest.TestCase):
    def cfg(self, secret="s" * 40):
        return {"prefix": "boat", "bind": "192.0.2.10", "secret": secret, "apps": {"grafana": {}, "dockge": {}}}

    def test_grants_expire_replay_and_reject_cross_app_or_rotated_secret(self):
        grants = gateway.Grants()
        cfg = self.cfg()
        ticket = grants.issue(cfg, "grafana", "device-1")["ticket"]
        self.assertEqual(grants.check(cfg, {"ticket": ticket, "app": "grafana"}, lambda subject: subject == "device-1")["ttl"], 3600)
        self.assertIsNone(grants.check(cfg, {"ticket": ticket, "app": "grafana"}, lambda _subject: True))
        other = grants.issue(cfg, "grafana", "device-1")["ticket"]
        self.assertIsNone(grants.check(cfg, {"ticket": other, "app": "dockge"}, lambda _subject: True))
        rotated = dict(cfg, secret="r" * 40)
        self.assertIsNone(grants.check(rotated, {"ticket": other, "app": "grafana"}, lambda _subject: True))
        expiring = gateway.Grants()
        with mock.patch.object(gateway.time, "monotonic", side_effect=[10, 41]):
            key = expiring.issue(cfg, "grafana", "device-1")["ticket"]
            self.assertIsNone(expiring.check(cfg, {"ticket": key, "app": "grafana"}, lambda _subject: True))

    def test_revoked_device_and_token_rotation_invalidate_sessions(self):
        grants = gateway.Grants()
        cfg = self.cfg()
        key = grants.issue(cfg, "dockge", "device-1")["ticket"]
        session = grants.check(cfg, {"ticket": key, "app": "dockge"}, lambda _subject: True)["session"]
        self.assertIsNone(grants.check(cfg, {"session": session, "app": "dockge"}, lambda _subject: False))
        key = grants.issue(cfg, "grafana", "token-old")["ticket"]
        self.assertIsNone(grants.check(cfg, {"ticket": key, "app": "grafana"}, lambda _subject: False))

    def test_dockge_sessions_are_shorter_than_other_apps(self):
        grants = gateway.Grants()
        cfg = self.cfg()
        dockge = grants.issue(cfg, "dockge", "device-1")["ticket"]
        charts = grants.issue(cfg, "grafana", "device-1")["ticket"]
        self.assertEqual(grants.check(cfg, {"ticket": dockge, "app": "dockge"}, lambda _subject: True)["ttl"], 600)
        self.assertEqual(grants.check(cfg, {"ticket": charts, "app": "grafana"}, lambda _subject: True)["ttl"], 3600)

    def test_targets_include_web_apps_and_exclude_non_web_or_conflicts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.env"
            path.write_text("SIGNALK_MODE=native\nCONTROL_PANEL_PORT=8780\nGRAFANA_PORT=43000\n", encoding="utf-8")
            with mock.patch.object(gateway.config_registry, "load_effective_chat_endpoint", return_value={"port": 8765}):
                result = gateway.targets(path)
            self.assertEqual(result["grafana"], 43000)
            self.assertEqual(result["signalk-native"], 3000)
            self.assertEqual(result["boat-chat"], 8765)
            self.assertNotIn("mosquitto", result)
            self.assertNotIn("node-exporter", result)
            path.write_text("SIGNALK_MODE=existing\nGRAFANA_PORT=9443\n", encoding="utf-8")
            with mock.patch.object(gateway.config_registry, "load_effective_chat_endpoint", return_value={"port": 8765}), self.assertRaises(ValueError):
                gateway.targets(path)

    def test_describe_removes_direct_ports_and_marks_only_running_secure(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "ca.crt").write_text("CERT", encoding="utf-8")
            cfg = self.cfg()
            rows = [{"id": "grafana", "status": "running", "launch_port": 43000, "installed": True}, {"id": "dockge", "status": "stopped", "launch_port": 5001, "installed": True}]
            with mock.patch.object(gateway, "DIRECTORY", directory), mock.patch.object(gateway.ssl, "PEM_cert_to_DER_cert", return_value=b"ca"):
                result = gateway.describe(cfg, True, rows)
            self.assertTrue(rows[0]["secure_launch"])
            self.assertNotIn("launch_port", rows[0])
            self.assertNotIn("secure_launch", rows[1])
            self.assertNotIn("launch_port", rows[1])
            self.assertEqual(result["url"], "https://boat.local:9443/")
            self.assertEqual(result["setup_url"], "http://192.0.2.10:9442/")

    def handler(self, payload, *, trusted=True, origin="http://127.0.0.1:8780"):
        handler = object.__new__(panel.ControlPanelHandler)
        handler.headers = {"Origin": origin} if origin is not None else {}
        handler.client_address = ("127.0.0.1", 1)
        handler.send_json = mock.Mock()
        handler.read_payload = mock.Mock(return_value=payload)
        handler.gateway_subject = mock.Mock(return_value="device-1")
        return handler, trusted

    def test_direct_access_and_spoofed_callback_are_blocked(self):
        cfg = self.cfg()
        handler, _ = self.handler({"app": "grafana"}, trusted=False)
        with mock.patch.object(gateway, "configuration", return_value=cfg), mock.patch.object(gateway, "trusted", return_value=False):
            panel.ControlPanelHandler.gateway_open(handler, {"app": "grafana"})
        self.assertEqual(handler.send_json.call_args.args[0], 403)
        callback, _ = self.handler({"ticket": "fake", "app": "grafana"}, origin="https://evil.example")
        with mock.patch.object(gateway, "configuration", return_value=cfg), mock.patch.object(gateway, "trusted", return_value=False):
            panel.ControlPanelHandler.gateway_check(callback)
        self.assertEqual(callback.send_json.call_args.args[0], 403)

    def test_dockge_requires_fresh_passphrase_and_throttles_failures(self):
        cfg = self.cfg()
        handler, _ = self.handler({"app": "dockge", "passphrase": "wrong"})
        store = mock.Mock(passphrase_set=mock.Mock(return_value=True), check_passphrase=mock.Mock(return_value=False))
        with mock.patch.object(gateway, "configuration", return_value=cfg), mock.patch.object(gateway, "trusted", return_value=True), mock.patch.object(panel, "apps_catalog", return_value={"apps": [{"id": "dockge", "status": "running"}]}), mock.patch.object(panel, "auth_store", return_value=store), mock.patch.object(panel, "APP_GRANTS") as grants, mock.patch.object(panel, "LOGIN_THROTTLE") as throttle:
            throttle.begin.return_value = (True, 0, "attempt")
            panel.ControlPanelHandler.gateway_open(handler, {"app": "dockge", "passphrase": "wrong"})
            self.assertEqual(handler.send_json.call_args.args[0], 403)
            handler.send_json.reset_mock()
            throttle.begin.return_value = (False, 12, None)
            panel.ControlPanelHandler.gateway_open(handler, {"app": "dockge", "passphrase": "fresh"})
            self.assertEqual(handler.send_json.call_args.args[0], 429)
            handler.send_json.reset_mock()
            throttle.begin.return_value = (True, 0, "attempt-2")
            store.check_passphrase.return_value = True
            grants.issue.return_value = {"url": "https://boat-dockge.local:9443/__vs/open", "ticket": "one-time"}
            panel.ControlPanelHandler.gateway_open(handler, {"app": "dockge", "passphrase": "fresh"})
        self.assertEqual(handler.send_json.call_args.args[0], 200)
        self.assertEqual(store.check_passphrase.call_args_list, [mock.call("wrong"), mock.call("fresh")])
        grants.issue.assert_called_once_with(cfg, "dockge", "device-1")


if __name__ == "__main__":
    unittest.main()
