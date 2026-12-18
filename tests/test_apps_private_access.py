from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_private_panel", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)
from common import private_access  # noqa: E402


BIND = str(ipaddress.IPv4Address(0xC0A80114))


class PrivateAccessTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"SECURE_APP_ACCESS": "false"}).start()
        mock.patch.object(panel, "ACCESS_ERROR", "").start()
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name) / "gateway"
        self.dir_patch = mock.patch.object(private_access.gateway, "DIRECTORY", self.directory)
        self.dir_patch.start()

    def tearDown(self):
        self.dir_patch.stop()
        self.temp.cleanup()

    def _run(self, code=0, output=""):
        return mock.Mock(return_value=(code, output))

    def _pending(self, **extra):
        data = {"generation": "gen-1", "expires_at": int(time.time()) + 100,
                "deadline": time.monotonic() + 100, "ready": True, "bind": BIND}
        data.update(extra)
        private_access.write_pending(data)
        return data

    def test_addresses_filters_non_private_and_virtual_links(self):
        output = json.dumps([
            {"ifname": "eth0", "addr_info": [{"local": BIND}, {"local": "8.8.8.8"}]},
            {"ifname": "docker0", "addr_info": [{"local": str(ipaddress.IPv4Address(0xC0A8011E))}]},
        ])
        self.assertEqual(private_access.addresses(self._run(0, output)), [BIND])

    def test_begin_validates_address_ports_and_keeps_environment(self):
        before = dict(os.environ)
        run = self._run(0, "[]")
        with mock.patch.object(private_access, "addresses", return_value=[BIND]), \
             mock.patch.object(private_access.socket, "socket") as sock:
            sock.return_value.__enter__.return_value.bind.return_value = None
            data = private_access.begin(BIND, run,
                                       {"CONTROL_PANEL_HOST": "127.0.0.1", "CONTROL_PANEL_PORT": "8780"},
                                       {"CONTROL_PANEL_PORT": "8780"})
        self.assertEqual(dict(os.environ), before)
        self.assertFalse(data["ready"])
        self.assertEqual(private_access.state()[0], "preparing")
        self.assertEqual(run.call_count, 0)
        private_access.marker("pending").unlink()
        with self.assertRaisesRegex(ValueError, "current private"):
            private_access.begin("192.0.2.8", run, {}, {})

    def test_prepare_failure_cleans_partial_setup_without_returning_command_output(self):
        data = self._pending(ready=False)
        run = mock.Mock(side_effect=[(1, "untrusted secret output"), (0, "")])
        with mock.patch.object(panel, "access_runner", return_value=run), mock.patch.object(panel, "release_lifecycle_slot"):
            panel.prepare_private_access(data, object())
        self.assertEqual([call.args[0][3] for call in run.call_args_list], ["prepare", "disable"])
        self.assertNotIn("secret", panel.ACCESS_ERROR)
        self.assertEqual(private_access.state()[0], "off")

    def test_expired_and_interrupted_trials_clean_up_but_keep_valid_trials(self):
        with mock.patch.object(panel, "take_lifecycle_slot", return_value=object()), \
             mock.patch.object(panel, "release_lifecycle_slot"), mock.patch.object(private_access, "provision") as call:
            self._pending()
            panel.expire_private_access()
            call.assert_not_called()
            for change in ({"ready": False}, {"expires_at": 1}, {"deadline": 1}):
                self._pending(**change)
                panel.expire_private_access()
                self.assertEqual(private_access.state()[0], "off")
                self.assertEqual(call.call_args.args[1], "disable")
            self.assertEqual(call.call_count, 3)

    def test_untrusted_interface_and_firewall_allowlist_are_rejected(self):
        run = self._run(0, json.dumps([{"ifname": "wlan0", "addr_info": [{"local": BIND}]}]))
        saved = {"VESSELSTACK_FIREWALL_ENABLE": "true"}
        self.assertEqual(private_access.addresses(run, saved), [])
        with self.assertRaisesRegex(ValueError, "current private"):
            private_access.begin(BIND, run, {}, saved)
        saved.update(VESSELSTACK_UNTRUSTED_INTERFACE="eth1", VESSELSTACK_FIREWALL_ALLOW_TCP="22,9443")
        with self.assertRaisesRegex(ValueError, "firewall"):
            private_access.begin(BIND, run, {}, saved)
        self.assertEqual(private_access.state()[0], "off")

    def test_sandbox_address_fallback_filters_untrusted_interfaces(self):
        with mock.patch.object(private_access, "interface_addresses", return_value=[
                {"ifname": "eth0", "addr_info": [{"local": BIND}]}]):
            self.assertEqual(private_access.addresses(self._run(1)), [BIND])
            self.assertEqual(private_access.addresses(self._run(1), {
                "VESSELSTACK_FIREWALL_ENABLE": "true", "VESSELSTACK_UNTRUSTED_INTERFACE": "eth0"}), [])

    def test_timeout_stops_delayed_descendant(self):
        result = Path(self.temp.name) / "late"
        code, _ = panel.access_runner(None)(["bash", "-c", '(sleep 0.35; touch "$1") & wait', "test", str(result)], timeout=0.1)
        self.assertNotEqual(code, 0)
        time.sleep(0.4)
        self.assertFalse(result.exists())

    def test_only_two_private_targets_and_no_full_mode_removal(self):
        self._pending()
        path = self.directory / "config.json"
        cfg = dict(private_only=True, apps={"dockge": 5001, "uptime-kuma": 3001},
                   panel=8780, bind=BIND, prefix="vs-test", secret="a"*40)
        path.write_text(json.dumps(cfg))
        self.assertTrue(panel.gateway.configuration()["pending"])
        cfg["apps"]["grafana"] = 43000
        path.write_text(json.dumps(cfg))
        self.assertIsNone(panel.gateway.configuration())
        with mock.patch.dict(os.environ, {"SECURE_APP_ACCESS": "true"}):
            with self.assertRaises(ValueError):
                private_access.remove(ROOT, self._run())

    def test_prepare_requires_verified_pending_gateway_and_refreshes_expiry(self):
        data = {"generation": "gen-1", "expires_at": int(time.time()) + 100,
                "deadline": time.monotonic() + 100, "ready": False, "bind": BIND}
        run = self._run()
        with mock.patch.object(private_access, "provision"), \
             mock.patch.object(private_access.gateway, "configuration", return_value={"pending": True, "bind": data["bind"]}), \
             mock.patch.object(private_access, "expired", return_value=False):
            private_access.prepare(ROOT, data, run)
        self.assertTrue(private_access.read("pending")["ready"])

    def test_confirm_rejects_wrong_generation_and_http_or_missing_passphrase_is_not_used(self):
        data = self._pending()
        cfg = {"pending": True, "bind": data["bind"]}
        with mock.patch.object(private_access.gateway, "configuration", return_value=cfg):
            with self.assertRaises(ValueError):
                private_access.confirm("wrong", cfg, self._run())
            with mock.patch.object(private_access, "expired", return_value=False):
                run = self._run()
                private_access.confirm(data["generation"], cfg, run)
        self.assertEqual(private_access.state()[0], "enabled")
        self.assertEqual(run.call_args.args[0][:3], ["systemctl", "enable", "--now"])

    def test_disable_only_removes_original_markers_and_rejects_unset(self):
        run = self._run()
        with self.assertRaises(ValueError):
            private_access.remove(ROOT, run)
        self._pending()
        with mock.patch.object(private_access, "provision"):
            private_access.remove(ROOT, run)
        self.assertFalse(private_access.marker("pending").exists())
        self.assertFalse(private_access.marker("enabled").exists())

    def test_describe_has_no_gateway_secret_or_command_output(self):
        self._pending()
        cfg = {"secret": "s" * 40, "prefix": "boat", "apps": {"dockge": 5001}, "private_only": True}
        with mock.patch.object(private_access.gateway, "configuration", return_value=cfg), \
             mock.patch.object(private_access.gateway, "trusted", return_value=True), \
             mock.patch.object(private_access.gateway, "describe", return_value={"enabled": True}):
            result = private_access.describe(object(), self._run(), True, "secret command output")
        self.assertNotIn("secret", json.dumps(result).lower())
        self.assertNotIn("command output", json.dumps(result))

    def _handler(self, payload, *, origin="http://127.0.0.1:8780"):
        handler = object.__new__(panel.ControlPanelHandler)
        handler.path = "/api/apps/apply"
        handler.command = "POST"
        handler.headers = {"Host": "127.0.0.1:8780", "Origin": origin} if origin else {"Host": "127.0.0.1:8780"}
        handler.host_allowed = mock.Mock(return_value=True)
        handler.require_auth = mock.Mock(return_value=True)
        handler.auth_context = mock.Mock(return_value={"kind": "token"})
        handler.read_payload = mock.Mock(return_value=payload)
        handler.send_json = mock.Mock()
        return handler

    def _apply(self, payload, cfg, *, trusted=True, passphrase=True):
        handler = self._handler(payload)
        start = mock.Mock(return_value={"id": 1, "state": "running"})
        command = None
        with mock.patch.object(panel.gateway, "configuration", return_value=cfg), \
             mock.patch.object(panel.gateway, "trusted", return_value=trusted), \
             mock.patch.object(panel.ControlPanelHandler, "require_app_passphrase", return_value=passphrase), \
             mock.patch.object(panel.OPERATIONS, "start", start):
            panel.ControlPanelHandler.do_POST(handler)
            if start.called and callable(start.call_args.args[1]):
                command = start.call_args.args[1]()
        return handler, start, command

    def test_api_dockge_requires_verified_gateway_consent_passphrase_and_pending_rejection(self):
        base = {"pending": False, "apps": {"dockge": 5001}, "secret": "x" * 40}
        payload = {"id": "dockge", "action": "add", "plan_id": "a" * 64,
                   "confirmed": True, "accept_host_access": True, "passphrase": "fresh"}
        for cfg, trusted, expected in ((base, False, 403), ({**base, "pending": True}, True, 403)):
            handler, _, _ = self._apply(payload, cfg, trusted=trusted)
            self.assertEqual(handler.send_json.call_args.args[0], expected)
        handler, start, _ = self._apply(payload, base, passphrase=False)
        start.assert_not_called()
        handler, start, _ = self._apply(dict(payload, accept_host_access=False), base)
        self.assertEqual(handler.send_json.call_args.args[0], 400)
        start.assert_not_called()

    def test_setup_confirm_requires_verified_https_and_disable_requires_original(self):
        data = self._pending()
        cfg = dict(pending=True, bind=BIND, secret="z"*40)
        handler = self._handler(dict(action="confirm", confirmed=True, generation=data["generation"]))
        handler.path = "/api/apps/access"
        handler.client_address = ("127.0.0.1", 8780)
        handler.access_status = mock.Mock(return_value={})
        handler.require_app_passphrase = mock.Mock(return_value=True)
        run = self._run()
        with mock.patch.object(panel.gateway, "configuration", return_value=cfg), \
             mock.patch.object(panel, "take_lifecycle_slot", return_value=object()), \
             mock.patch.object(panel, "release_lifecycle_slot"), mock.patch.object(panel,"access_runner",return_value=run):
            handler.do_POST()
            run.assert_not_called()
            handler.headers["X-VesselStack-Gateway"] = cfg["secret"]
            handler.client_address = ("192.0.2.1", 8780)
            handler.do_POST()
            run.assert_not_called()
            handler.client_address = ("127.0.0.1", 8780)
            handler.do_POST()
            self.assertEqual(private_access.state()[0], "enabled")
            handler.require_app_passphrase.assert_called_once()
            cfg["pending"] = False
            handler.read_payload.return_value["action"] = "disable"
            handler.do_POST()
            self.assertEqual(private_access.state()[0], "enabled")
            del handler.headers["X-VesselStack-Gateway"]
            handler.do_POST()
            self.assertEqual(private_access.state()[0], "off")

    def test_remote_token_cannot_reset_an_existing_passphrase(self):
        handler = self._handler({})
        handler.client_address = ("192.0.2.1", 8780)
        self.assertFalse(handler.local_token_recovery())
        handler.client_address = ("127.0.0.1", 8780)
        self.assertTrue(handler.local_token_recovery())
        handler.headers["X-VesselStack-Gateway"] = "a" * 40
        self.assertFalse(handler.local_token_recovery())

    def test_api_dockge_success_appends_exact_trailing_consent_flag(self):
        payload = {"id": "dockge", "action": "remove", "plan_id": "b" * 64,
                   "confirmed": True, "accept_host_access": True, "passphrase": "fresh"}
        cfg = {"pending": False, "apps": {"dockge": 5001}, "secret": "x" * 40}
        handler, start, command = self._apply(payload, cfg, trusted=True, passphrase=True)
        self.assertEqual(handler.send_json.call_args.args[0], 202)
        self.assertEqual(command[-1], "--accept-host-access")
        self.assertEqual(command[-3:], ["--plan-id", "b" * 64, "--accept-host-access"])


if __name__ == "__main__":
    unittest.main()
