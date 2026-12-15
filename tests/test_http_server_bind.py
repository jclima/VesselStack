import importlib.util
import socket
import sys
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path, import_path: Path | None = None):
    previous = sys.path[:]
    if import_path is not None:
        sys.path.insert(0, str(import_path))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = previous


panel = load_module("http_bind_control_panel", ROOT / "control-panel/app.py")
chat = load_module("http_bind_boat_chat", ROOT / "boat-chat/app.py", ROOT / "boat-chat")
wizard = load_module("http_bind_wizard", ROOT / "vesselstack-wizard.py")


class ServerBindTests(unittest.TestCase):
    def test_production_servers_bind_without_reverse_dns(self):
        classes = (
            (panel.ControlPanelServer, panel.ControlPanelHandler),
            (chat.BoundedThreadingHTTPServer, chat.BoatChatHandler),
            (wizard.WizardServer, wizard.Handler),
        )
        for server_class, handler_class in classes:
            with self.subTest(server=server_class.__name__):
                with mock.patch.object(socket, "socket") as factory, \
                        mock.patch.object(socket, "getfqdn", side_effect=AssertionError("reverse DNS")):
                    fake = factory.return_value
                    fake.getsockname.return_value = ("127.0.0.1", 43123)
                    with server_class(("127.0.0.1", 0), handler_class) as server:
                        fake.bind.assert_called_once_with(("127.0.0.1", 0))
                        fake.listen.assert_called_once()
                        self.assertEqual(server.server_address, ("127.0.0.1", 43123))
                        self.assertEqual(server.server_name, "127.0.0.1")
                        self.assertEqual(server.server_port, 43123)

    def _network_free_socket(self):
        probe = mock.MagicMock()
        probe.__enter__.return_value = probe
        probe.getsockname.return_value = ("198.51.100.9", 43123)
        return probe

    @contextmanager
    def _dns_guards(self):
        names = ("getaddrinfo", "getfqdn", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo")
        with ExitStack() as stack:
            blocked = {
                name: stack.enter_context(mock.patch.object(socket, name, side_effect=AssertionError(f"DNS lookup: {name}")))
                for name in names
            }
            yield
            for name, lookup in blocked.items():
                self.assertFalse(lookup.called, name)

    def test_lan_host_allowlist_refresh_uses_no_dns(self):
        probe = self._network_free_socket()
        probe.connect.side_effect = OSError("no UDP route")

        def bind_only_expected(address):
            if address[0] != "198.51.100.9":
                raise OSError("not assigned")

        probe.bind.side_effect = bind_only_expected
        with mock.patch.dict(panel._HOST_ALLOWLISTS, {}, clear=True), \
                mock.patch.dict(chat._HOST_ALLOWLISTS, {}, clear=True), \
                mock.patch.object(socket, "socket", return_value=probe), \
                mock.patch.object(socket, "gethostname", return_value="vesselstack"), \
                mock.patch.object(panel, "panel_settings", return_value={}), \
                mock.patch.object(chat, "setting_value", return_value=""), \
                self._dns_guards():
            for factory, bind in ((panel.host_allowlist, "0.0.0.0"),
                                  (chat.chat_host_allowlist, "0.0.0.0")):
                with self.subTest(factory=factory.__name__, bind=bind):
                    allow = factory((bind, 8780))
                    self.assertTrue(allow.allowed("vesselstack.local:8780"))
                    self.assertTrue(allow.allowed("198.51.100.9:8780"))
                    self.assertFalse(allow.allowed("attacker.example:8780"))
                    self.assertFalse(allow.allowed("203.0.113.44:8780"))
                    self.assertFalse(allow.allowed("vesselstack.local:8781"))

    def _pairing(self, bind, *, target="chat", local="198.51.100.9", hostname="vesselstack", route=True):
        probe = self._network_free_socket()
        if not route:
            probe.connect.side_effect = OSError("no route")
        store = mock.Mock()
        store.create_pairing.return_value = ("ABCDEFGHJK", 1234567890)
        handler = object.__new__(panel.ControlPanelHandler)
        handler.server = mock.Mock(server_address=(bind if target == "panel" else "0.0.0.0", 8780))
        handler.connection = mock.Mock()
        handler.connection.getsockname.return_value = (local, 8780)
        handler.connection.getpeername.return_value = ("203.0.113.44", 45678)
        handler.headers = {"Host": "attacker.example:8780"}
        handler.send_json = mock.Mock()
        endpoint = {"host": bind, "port": 8765}
        with self._dns_guards(), \
                mock.patch.object(socket, "socket", return_value=probe) as sockets, \
                mock.patch.object(socket, "gethostname", return_value=hostname) as gethostname, \
                mock.patch.object(panel, "chat_auth_store", return_value=store), \
                mock.patch.object(panel, "load_effective_chat_endpoint", return_value=endpoint), \
                mock.patch.object(panel, "auth_store", return_value=store), \
                mock.patch.object(panel, "parse_env", return_value={}):
            if hostname is None:
                gethostname.side_effect = OSError("no hostname")
            handler.post_auth_pairing({"for": target})
        if bind != "0.0.0.0":
            sockets.assert_not_called()
        handler.send_json.assert_called_once()
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(payload["url"], payload["urls"][0])
        self.assertEqual(payload["modules"], panel.vsauth.qr_matrix(payload["url"]))
        return payload

    def test_wildcard_pairing_uses_local_addresses_without_dns(self):
        self.assertEqual(self._pairing("0.0.0.0")["urls"], [
            "http://vesselstack.local:8765/#pair=ABCDEFGHJK",
            "http://198.51.100.9:8765/#pair=ABCDEFGHJK",
        ])
        # A panel opened through a tunnel can still offer the outgoing interface.
        link = self._pairing("0.0.0.0", local="127.0.0.1", hostname=None)
        self.assertEqual(link["urls"], ["http://198.51.100.9:8765/#pair=ABCDEFGHJK"])
        # Without a default route, use the request's local address, never the peer or Host.
        link = self._pairing("0.0.0.0", local="192.0.2.8", hostname=None, route=False)
        self.assertEqual(link["urls"], ["http://192.0.2.8:8765/#pair=ABCDEFGHJK"])

    def test_pairing_request_before_route(self):
        link = self._pairing("0.0.0.0", local="192.0.2.8")["urls"]
        self.assertEqual(link, [
            "http://vesselstack.local:8765/#pair=ABCDEFGHJK",
            "http://192.0.2.8:8765/#pair=ABCDEFGHJK",
            "http://198.51.100.9:8765/#pair=ABCDEFGHJK",
        ])

    def test_pairing_loopback_without_route(self):
        link = self._pairing("0.0.0.0", local="127.0.0.1", route=False)["urls"]
        self.assertEqual(link, ["http://vesselstack.local:8765/#pair=ABCDEFGHJK"])

    def test_explicit_and_tunnel_pairing_skip_address_discovery(self):
        link = self._pairing("198.51.100.9", local="192.0.2.8")
        self.assertEqual(link["urls"], ["http://198.51.100.9:8765/#pair=ABCDEFGHJK"])
        tunnel = self._pairing("127.0.0.1", target="panel")
        self.assertEqual(tunnel["urls"], ["http://127.0.0.1:8780/#pair=ABCDEFGHJK"])
        self.assertTrue(tunnel["tunnel"])

    def test_pairing_urls_cli_uses_name_then_route(self):
        probe = self._network_free_socket()
        with mock.patch.object(socket, "socket", return_value=probe), \
                mock.patch.object(socket, "gethostname", return_value="vesselstack"), \
                self._dns_guards():
            link = panel.vsauth.pairing_urls("ABCDEFGHJK", "0.0.0.0", 8765)
        probe.connect.assert_called_once_with(("192.0.2.1", 9))
        self.assertEqual(link["urls"], [
            "http://vesselstack.local:8765/#pair=ABCDEFGHJK",
            "http://198.51.100.9:8765/#pair=ABCDEFGHJK",
        ])

    def test_local_address_socket_construction_failure_fails_closed(self):
        allow = panel.vsauth.HostAllowlist("0.0.0.0", 8780, discover=set)
        with mock.patch.object(socket, "socket", side_effect=OSError("denied")) as factory:
            self.assertFalse(allow.allowed("198.51.100.9:8780"))
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)

    def test_pairing_address_ipv6_values_drop_on_ipv4(self):
        request = mock.Mock()
        with self._dns_guards(), mock.patch.object(socket, "socket", side_effect=OSError("no route")):
            request.getsockname.return_value = ("::ffff:198.51.100.9", 8780, 0, 0)
            self.assertEqual(panel._pairing_addresses(request, "0.0.0.0"), ["198.51.100.9"])
            request.getsockname.return_value = ("fe80::1%wlan0", 8780, 0, 3)
            self.assertEqual(panel._pairing_addresses(request, "0.0.0.0"), [])
            request.getsockname.return_value = ("fd00::1", 8780, 0, 0)
            self.assertEqual(panel._pairing_addresses(request, "0.0.0.0"), [])

    def test_pairing_address_ipv6_filtering_and_brackets_helper_only(self):
        # Both servers are IPv4-only. Only the helper can exercise the IPv6 branch.
        request = mock.Mock()
        with self._dns_guards(), mock.patch.object(socket, "socket", side_effect=OSError("no route")):
            request.getsockname.return_value = ("fe80::1%wlan0", 8780, 0, 3)
            self.assertEqual(panel._pairing_addresses(request, "::"), [])
            request.getsockname.return_value = ("fd00::1", 8780, 0, 0)
            self.assertEqual(panel._pairing_addresses(request, "::"), ["[fd00::1]"])


if __name__ == "__main__":
    unittest.main()
