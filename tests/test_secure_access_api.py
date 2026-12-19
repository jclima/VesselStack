import json
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_secure_access_api_panel", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)

PRIVATE_LAN = ".".join(("192", "168", "1", "20"))
CLIENT_LAN = ".".join(("192", "168", "1", "5"))


class SecureAccessApiTests(unittest.TestCase):
    def handler(self, *, origin=None, host=None, client=None):
        origin = f"http://{PRIVATE_LAN}:8780" if origin is None else origin
        host = f"{PRIVATE_LAN}:8780" if host is None else host
        client = CLIENT_LAN if client is None else client
        h = object.__new__(panel.ControlPanelHandler)
        h.headers = {"Origin": origin, "Host": host}
        h.client_address = (client, 1234)
        h.server = SimpleNamespace(server_address=(PRIVATE_LAN, 8780))
        h.send_json = mock.Mock()
        h.gateway_subject = mock.Mock(return_value="token-subject")
        h.gateway_valid = mock.Mock(return_value=True)
        return h

    def test_get_is_authenticated_and_adds_safe_fields(self):
        h = self.handler()
        h.path = "/api/secure-access"
        h.host_allowed = mock.Mock(return_value=True)
        h.require_auth = mock.Mock(return_value=False)
        panel.ControlPanelHandler.do_GET(h)
        h.require_auth.assert_called_once_with()

        h = self.handler()
        h.path = "/api/secure-access"
        h.host_allowed = mock.Mock(return_value=True)
        h.require_auth = mock.Mock(return_value=True)
        with mock.patch.object(panel, "inspect_access", return_value={"state": "off", "addresses": [], "bind": "", "mode": "existing", "clients": None, "blockers": [], "warnings": []}), \
             mock.patch.object(panel, "auth_store") as store:
            store.return_value.passphrase_set.return_value = True
            panel.ControlPanelHandler.do_GET(h)
        result = h.send_json.call_args.args[1]
        self.assertTrue(result["passphrase_set"])
        self.assertNotIn("secret", json.dumps(result).lower())

    def test_prepare_accepts_private_lan_and_uses_fixed_argv(self):
        h = self.handler()
        h._secure_access_local = mock.Mock(return_value=True)
        payload = {"bind": PRIVATE_LAN, "mode": "existing", "confirmed": True}
        state = {"state": "off", "addresses": [PRIVATE_LAN], "bind": PRIVATE_LAN, "mode": "existing", "blockers": []}
        with mock.patch.object(panel, "inspect_access", return_value=state), \
             mock.patch.object(panel, "install_in_progress", return_value=False), \
             mock.patch.object(panel, "auth_store") as store, \
             mock.patch.object(panel.OPERATIONS, "start", side_effect=lambda label, factory: {"label": label, "argv": factory()}):
            store.return_value.passphrase_set.return_value = True
            h.secure_access("prepare", payload)
        operation = h.send_json.call_args.args[1]["operation"]
        self.assertEqual(operation["label"], "secure access prepare")
        self.assertEqual(operation["argv"][:2], ["/usr/bin/python3", "-B"])
        self.assertEqual(operation["argv"][-4:], ["prepare", str(panel.ROOT), PRIVATE_LAN, "existing"])

    def test_prepare_rejects_missing_confirmation_and_passphrase_field(self):
        h = self.handler()
        h._secure_access_local = mock.Mock(return_value=True)
        with self.assertRaises(ValueError):
            h.secure_access("prepare", {"bind": PRIVATE_LAN, "mode": "existing", "confirmed": True, "passphrase": "secret"})

    def test_cancel_ignores_blockers_but_requires_ready_preview(self):
        h = self.handler()
        h._secure_access_local = mock.Mock(return_value=True)
        state = {"state": "ready", "addresses": [PRIVATE_LAN], "bind": PRIVATE_LAN, "mode": "existing", "blockers": ["a blocker"]}
        with mock.patch.object(panel, "inspect_access", return_value=state), \
             mock.patch.object(panel.OPERATIONS, "start", side_effect=lambda label, factory: {"label": label, "argv": factory()}):
            h.secure_access("cancel", {"bind": PRIVATE_LAN, "mode": "existing", "confirmed": True})
        self.assertEqual(h.send_json.call_args.args[1]["operation"]["label"], "secure access cancel")

    def test_enable_requires_preview_gateway_and_managed_ack(self):
        h = self.handler(origin="http://127.0.0.1:8780", host="127.0.0.1:8780", client="127.0.0.1")
        h._secure_access_local = mock.Mock(return_value=True)
        with mock.patch.object(panel, "preview_config", return_value={"secret": "s"}), \
             mock.patch.object(panel.gateway, "trusted", return_value=False):
            with self.assertRaises(ValueError):
                h.secure_access("enable", {"bind": PRIVATE_LAN, "mode": "docker", "confirmed": True, "passphrase": "x", "accept_signalk": True})

    def test_secure_output_never_returns_raw_installer_text(self):
        self.assertEqual(panel._secure_access_safe_output("secret=do-not-show"), "Preparing Secure App Access.")
        self.assertNotIn("do-not-show", panel._secure_access_safe_output("secret=do-not-show"))
        self.assertEqual(panel._secure_access_safe_output("ready"), "Preparing Secure App Access.")


if __name__ == "__main__":
    unittest.main()
