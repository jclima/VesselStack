import importlib.util
import socket
import sys
import unittest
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


if __name__ == "__main__":
    unittest.main()
