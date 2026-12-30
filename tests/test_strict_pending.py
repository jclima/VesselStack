from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


auth = load("strict_pending_auth", ROOT / "common" / "vesselstack_auth.py")
panel = load("strict_pending_panel", ROOT / "control-panel" / "app.py")
sys.path.insert(0, str(ROOT / "boat-chat"))
chat = load("strict_pending_chat", ROOT / "boat-chat" / "app.py")


class StrictPendingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="vesselstack-strict-pending-")
        self.root = Path(self.directory.name)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def marker(self) -> Path:
        config = self.root / "config"
        config.mkdir(exist_ok=True)
        return config / auth.STRICT_SIGNOUT_PENDING_MARKER

    def route(self, handler_class, method: str, path: str, root: Path, module=None):
        handler = object.__new__(handler_class)
        handler.path = path
        handler.headers = {}
        handler._auth_cached = None
        handler.host_allowed = lambda: True
        handler.peer_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_static = mock.Mock()
        if module is panel:
            previous = panel.ROOT
            panel.ROOT = root
        else:
            previous = module.REPO_ROOT
            module.REPO_ROOT = root
        try:
            getattr(handler_class, method)(handler)
        finally:
            if module is panel:
                panel.ROOT = previous
            else:
                module.REPO_ROOT = previous
        return handler

    def test_control_panel_api_returns_503_while_pending_and_static_stays_available(self) -> None:
        self.marker().touch()
        blocked = self.route(panel.ControlPanelHandler, "do_GET", "/api/auth/login", self.root, panel)
        blocked.send_json.assert_called_once()
        self.assertEqual(blocked.send_json.call_args.args[0], 503)
        self.assertEqual(blocked.send_json.call_args.args[1]["error"].startswith("Sign-in"), True)

        cleared = self.route(panel.ControlPanelHandler, "do_GET", "/", self.root, panel)
        cleared.send_static.assert_called_once()

    def test_boat_chat_api_returns_503_while_pending_and_health_stays_available(self) -> None:
        self.marker().touch()
        blocked = self.route(chat.BoatChatHandler, "do_POST", "/api/auth/login", self.root, chat)
        blocked.send_json.assert_called_once()
        self.assertEqual(blocked.send_json.call_args.args[0], 503)

        cleared = self.route(chat.BoatChatHandler, "do_GET", "/", self.root, chat)
        cleared.send_static.assert_called_once()

    def test_health_answers_anonymously_while_pending(self) -> None:
        with mock.patch.object(chat.BoatChatHandler, "access_allowed", return_value=True):
            normal = self.route(chat.BoatChatHandler, "do_GET", "/health", self.root, chat)
            self.marker().touch()
            pending = self.route(chat.BoatChatHandler, "do_GET", "/health", self.root, chat)
        self.assertIn("provider", normal.send_json.call_args.args[1])
        status, body = pending.send_json.call_args.args
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual(set(body), {"ok", "ready", "readiness", "owner_store", "access_token_required"})
        self.assertEqual(set(body["owner_store"]), {"state"})
        self.assertFalse(any("provider" in layer for layer in body["readiness"]["layers"].values()))

    def test_marker_is_dynamic_and_symlink_or_io_failure_fails_closed(self) -> None:
        self.assertFalse(auth.strict_signout_pending(self.root))
        marker = self.marker()
        marker.touch()
        self.assertTrue(auth.strict_signout_pending(self.root))
        marker.unlink()
        self.assertFalse(auth.strict_signout_pending(self.root))
        marker.symlink_to(self.root / "elsewhere")
        self.assertTrue(auth.strict_signout_pending(self.root))
        with mock.patch.object(Path, "lstat", side_effect=PermissionError("blocked")):
            self.assertTrue(auth.strict_signout_pending(self.root))


if __name__ == "__main__":
    unittest.main()
