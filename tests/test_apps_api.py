from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_apps_panel", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class AppsApiTests(unittest.TestCase):
    def _handler(self, path, payload, *, authenticated=True, device=False, origin="http://127.0.0.1:8780"):
        handler = object.__new__(panel.ControlPanelHandler)
        handler.path = path
        handler.command = "POST"
        handler.headers = {"Host": "127.0.0.1:8780"}
        if origin is not None: handler.headers["Origin"] = origin
        handler.host_allowed = mock.Mock(return_value=True)
        handler.require_auth = mock.Mock(return_value=authenticated)
        handler.auth_context = mock.Mock(return_value={"kind": "device" if device else "token"})
        handler.read_payload = mock.Mock(return_value=payload)
        handler.send_json = mock.Mock()
        if not authenticated:
            def deny_auth():
                handler.send_json(401, {"error": "authentication required"})
                return False
            handler.require_auth.side_effect = deny_auth
        return handler

    def test_apply_route_requires_auth_and_origin_for_device(self):
        handler = self._handler("/api/apps/apply", {}, authenticated=False)
        panel.ControlPanelHandler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 401)
        handler = self._handler("/api/apps/apply", {}, device=True, origin=None)
        panel.ControlPanelHandler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 403)

    def test_plan_route_rejects_unknown_action_before_cli(self):
        handler = self._handler("/api/apps/plan", {"id": "grafana", "action": "delete"})
        with mock.patch.object(panel, "command_output") as command:
            panel.ControlPanelHandler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 400)
        command.assert_not_called()

    def test_apply_rejects_unconfirmed_and_non_hex_plan(self):
        with self.assertRaises(ValueError):
            panel.app_apply_command("nodered", "add", "x" * 64, False)
        with self.assertRaises(ValueError):
            panel.app_apply_command("nodered", "add", "X" * 64, True)

    def test_apply_allowlist_and_exact_command(self):
        plan = "a" * 64
        self.assertEqual(panel.app_apply_command("uptime-kuma", "restart", plan, True)[-2:], ["--plan-id", plan])
        self.assertEqual(panel.app_apply_command("grafana", "add", plan, True)[1:4], ["apps", "apply", "grafana"])

    def test_details_classifies_logs_without_returning_raw_text(self):
        outputs = iter([
            (0, "abc123def456\n"),
            (0, "12.5% 32.0MiB / 128MiB"),
            (0, "2\t2026-12-16T00:00:00.000000000Z\trunning\tunhealthy"),

        ])
        with mock.patch.object(panel, "component_status", return_value=[{"id":"nodered","status":"running"}]), \
             mock.patch.object(panel, "recent_app_log", return_value="password=secret address already in use"), \
             mock.patch.object(panel, "addon_status", return_value={}), \
             mock.patch.object(panel, "command_output", side_effect=lambda *a, **k: next(outputs)):
            result = panel.app_details("nodered")
        self.assertEqual(result["cpu_percent"], 12.5)
        self.assertEqual(result["memory_mb"], 32.0)
        self.assertEqual(result["restarts"], 2)
        self.assertIn("Port conflict", result["events"])
        self.assertNotIn("secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
