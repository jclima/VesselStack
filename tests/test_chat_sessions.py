#!/usr/bin/env python3
"""Boat Chat session binding, Telegram bridge reservation, debug view, connection cap, and write-failure tolerance."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app
import session_store
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_fixtures

MANAGED = ("BOAT_CHAT_ACCESS_TOKEN", "BOAT_CHAT_ALLOW_OPEN", "BOAT_CHAT_SETTINGS_TOKEN", "BOAT_CHAT_ENV", "BOAT_CHAT_STATE_DIR")
CONTEXT = {"query_plan": {"signals": []}, "context_profile": {}, "secret_detail": "full"}


class SessionCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": self.tmp.name})
        environment.start()
        self.addCleanup(environment.stop)
        for key in MANAGED:
            os.environ.pop(key, None)
        os.environ["BOAT_CHAT_STATE_DIR"] = self.tmp.name
        owner_fixtures.isolate(self, self.tmp.name)
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "crew-code"
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "admin-code"
        patcher = mock.patch.object(app, "ENV_CONFIG", Path(self.tmp.name) / "boat-chat.env")
        patcher.start()
        self.addCleanup(patcher.stop)
        for target, value in (("collect_context", CONTEXT), ("generate_answer", "ok")):
            p = mock.patch.object(app, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        app.RATE_LIMIT_REQUESTS.clear()
        self.server = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), self.thread.join(timeout=2)))

    def post(self, path, payload, headers=None):
        merged = {"Content-Type": "application/json", "X-Boat-Chat-Token": "crew-code", **(headers or {})}
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=json.dumps(payload).encode(), headers=merged, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def stored_ids(self):
        conn = session_store.connect()
        try:
            return sorted(r[0] for r in conn.execute("select session_id from chat_sessions"))
        finally:
            conn.close()


class SessionBindingTests(SessionCase):
    def test_web_session_ids_are_prefixed_with_the_caller(self):
        self.assertEqual(200, self.post("/api/chat", {"message": "hi", "session_id": "abc"})[0])
        ids = self.stored_ids()
        self.assertEqual(1, len(ids))
        self.assertTrue(ids[0].startswith("w") and ids[0].endswith(":abc") and ids[0] != "abc")

    def test_another_principal_cannot_read_or_clear_a_session(self):
        handler = mock.Mock()
        handler.device_context.side_effect = [{"id": "dev-a"}, {"id": "dev-b"}, {"id": "dev-a"}]
        a = app.BoatChatHandler.scoped_session_id(handler, "shared")
        b = app.BoatChatHandler.scoped_session_id(handler, "shared")
        again = app.BoatChatHandler.scoped_session_id(handler, "shared")
        self.assertNotEqual(a, b)
        self.assertEqual(a, again)
        handler.device_context.side_effect = None
        handler.device_context.return_value = None
        self.assertNotIn(app.BoatChatHandler.scoped_session_id(handler, "shared"), {a, b})

    def test_telegram_ids_are_refused_from_the_web(self):
        self.post("/api/chat", {"message": "hi", "session_id": "telegram:123"})
        self.assertEqual([], self.stored_ids())
        session_store.append_exchange("telegram:123", "q", "a", {})
        self.post("/api/session/clear", {"session_id": "telegram:123"})
        self.assertEqual(["telegram:123"], self.stored_ids())

    def test_telegram_bridge_header_from_loopback_with_the_code_is_accepted(self):
        self.post("/api/chat", {"message": "hi", "session_id": "telegram:123"}, {"X-Boat-Chat-Bridge": "telegram"})
        self.assertEqual(["telegram:123"], self.stored_ids())
        self.post("/api/session/clear", {"session_id": "telegram:123"}, {"X-Boat-Chat-Bridge": "telegram"})
        self.assertEqual([], self.stored_ids())

    def test_telegram_location_answer_stays_on_the_boat(self):
        payload = {"message": "Where are we?"}
        sample_answer = "The sample position is 12.345, -34.567."
        with mock.patch.object(app, "generate_answer", return_value=sample_answer):
            _, browser = self.post("/api/chat", payload)
            _, bridge = self.post("/api/chat", payload, {"X-Boat-Chat-Bridge": "telegram"})
        self.assertEqual(sample_answer, browser["answer"])
        self.assertIn("on the boat", bridge["answer"])
        self.assertNotIn("12.345", json.dumps(bridge))
        self.assertNotIn("context", bridge)

    def test_bridge_header_with_a_wrong_code_or_a_proxy_is_refused(self):
        self.assertEqual(401, self.post("/api/chat", {"message": "hi", "session_id": "telegram:1"}, {"X-Boat-Chat-Bridge": "telegram", "X-Boat-Chat-Token": "wrong"})[0])
        self.post("/api/chat", {"message": "hi", "session_id": "telegram:1"}, {"X-Boat-Chat-Bridge": "telegram", "X-Forwarded-For": "203.0.113.5"})
        self.assertEqual([], self.stored_ids())

    def test_over_long_web_session_id_gets_no_stored_session(self):
        self.post("/api/chat", {"message": "hi", "session_id": "x" * 120})
        self.assertEqual([], self.stored_ids())

    def test_telegram_bot_sets_the_bridge_header(self):
        import telegram_bot
        seen = {}
        def fake(url, payload=None, timeout=30, headers=None):
            seen.update(headers or {})
            return {"answer": "x"}
        with mock.patch.object(telegram_bot, "http_json", side_effect=fake):
            telegram_bot.chat_with_boat({"BOAT_CHAT_ACCESS_TOKEN": "t", "_SESSION_ID": "telegram:1"}, "hi")
        self.assertEqual("telegram", seen.get("X-Boat-Chat-Bridge"))
        self.assertEqual("t", seen.get("X-Boat-Chat-Token"))


class DebugContextTests(SessionCase):
    def debug(self, headers):
        return self.post("/api/chat", {"message": "hi"}, {"X-Boat-Chat-Debug": "true", **headers})[1]["context"]

    def test_access_code_alone_does_not_get_the_full_context(self):
        self.assertNotIn("secret_detail", self.debug({}))

    def test_admin_code_gets_the_full_context(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "admin-code"  # one code that is both access and admin
        self.assertIn("secret_detail", self.debug({"X-Boat-Chat-Token": "admin-code"}))


class WriteFailureTests(SessionCase):
    def test_a_failed_session_or_request_write_keeps_the_answer(self):
        with mock.patch.object(session_store, "append_exchange", side_effect=RuntimeError("locked")), \
                mock.patch.object(session_store, "record_request", side_effect=RuntimeError("locked")), \
                mock.patch.object(session_store, "get_session", side_effect=RuntimeError("locked")):
            status, body = self.post("/api/chat", {"message": "hi", "session_id": "abc"})
        self.assertEqual(200, status)
        self.assertEqual("ok", body["answer"])


class ConnectionCapTests(unittest.TestCase):
    def test_excess_connections_get_503_and_slots_are_released(self):
        gate = threading.Event()

        class Slow(app.BoatChatHandler):
            def do_GET(self):
                gate.wait(5)
                self.send_json(200, {})

        server = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), Slow, max_connections=2)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        held = []
        try:
            for _ in range(2):
                c = socket.create_connection(("127.0.0.1", server.server_port), timeout=3)
                c.sendall(b"GET / HTTP/1.0\r\n\r\n")
                held.append(c)
            import time; time.sleep(0.3)
            extra = socket.create_connection(("127.0.0.1", server.server_port), timeout=3)
            self.assertTrue(extra.recv(200).startswith(b"HTTP/1.1 503"))
            extra.close()
            gate.set()
            for c in held:
                self.assertIn(b"200", c.recv(200)); c.close()
            time.sleep(0.3)
            again = socket.create_connection(("127.0.0.1", server.server_port), timeout=3)
            again.sendall(b"GET / HTTP/1.0\r\n\r\n")
            self.assertIn(b"200", again.recv(200)); again.close()
        finally:
            gate.set(); server.shutdown(); server.server_close(); thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
