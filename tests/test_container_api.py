"""The inventory is an authenticated, read-only sample of local containers."""
import importlib.util
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("containers_panel", ROOT / "control-panel/app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class InventoryRouteTests(unittest.TestCase):
    def request(self, authenticated=True):
        handler = object.__new__(panel.ControlPanelHandler)
        handler.path = "/api/containers?name=other&action=stop"
        handler.host_allowed = mock.Mock(return_value=True)
        handler.require_auth = mock.Mock(return_value=authenticated)
        handler.send_json = mock.Mock()
        handler.do_GET()
        handler.require_auth.assert_called_once_with()
        return handler.send_json

    @mock.patch.object(panel, "container_snapshot")
    def test_requires_login_before_sampling(self, sample):
        self.request(False).assert_not_called()
        sample.assert_not_called()

    @mock.patch.object(panel, "container_snapshot")
    def test_query_cannot_target_a_container(self, sample):
        sample.return_value = {"containers": []}
        self.request().assert_called_once_with(200, sample.return_value)
        sample.assert_called_once_with()

    def test_concurrent_sampling_is_bounded(self):
        with panel._CONTAINER_SAMPLE, mock.patch.object(panel, "component_status") as components:
            response = self.request()
            self.assertEqual(response.call_args.args[0], 503)
            components.assert_not_called()

    @mock.patch.object(panel, "parse_env", return_value={})
    @mock.patch.object(panel, "component_status", return_value=[])
    @mock.patch.object(panel, "install_in_progress", return_value=True)
    @mock.patch.object(panel.container_inventory, "snapshot")
    def test_errors_are_private_and_incomplete_install_disables_actions(self, sample, *_):
        sample.side_effect = [RuntimeError("private daemon details"),
                              {"containers": [{"actions": ["start"]}]}]
        error = self.request().call_args.args
        self.assertEqual(error[0], 503)
        self.assertNotIn("private", str(error[1]))
        self.request().assert_called_once_with(200, {"containers": [{"actions": []}]})

    def test_does_not_probe_external_signal_k(self):
        with mock.patch.object(panel, "parse_env", return_value={"SIGNALK_MODE": "existing"}), \
                mock.patch.object(panel, "compose_base", return_value=["docker", "compose"]), \
                mock.patch.object(panel, "command_output", return_value=(0, "[]")), \
                mock.patch.object(panel, "discover_signalk") as discover:
            rows = panel.component_status(containers_only=True)
            discover.assert_not_called()
            self.assertTrue(rows)
            self.assertTrue(all(row["kind"] == "container" for row in rows))
