#!/usr/bin/env python3
"""POST /api/agent/test.  Keys and addresses are fictional."""
import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
import app
import chat_budget

KEY = "example-candidate-key-0000"
USED = {"stop_reason": "tool_use", "usage": {"input_tokens": 10, "output_tokens": 5},
        "content": [{"type": "tool_use", "id": "t1", "name": "boat_overview", "input": {}}]}
SAID = {"stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5},
        "content": [{"type": "text", "text": "Example Boat."}]}


class AgentTestEndpointTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env_file = Path(folder.name) / "boat-chat.env"
        self.env_file.write_text('BOAT_CHAT_PROVIDER="local"\n')
        environment = mock.patch.dict(os.environ, {"BOAT_CHAT_STATE_DIR": folder.name})
        environment.start()
        self.addCleanup(environment.stop)
        for key in app.SETTING_KEYS:
            os.environ.pop(key, None)
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"  # the access code is tested by test_access_security
        saved = mock.patch.object(app, "ENV_CONFIG", self.env_file)
        saved.start()
        self.addCleanup(saved.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.log = io.StringIO()

    def post(self, body, headers=None, replies=(USED, SAID)):
        queue = list(replies)
        self.sent = []

        def model(url, payload, **options):
            self.sent.append((url, payload, options))
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            chat_budget.note_response(item)
            return item

        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        with mock.patch.object(app, "http_post_json", side_effect=model), contextlib.redirect_stderr(self.log):
            connection.request("POST", "/api/agent/test", json.dumps(body),
                               dict({"Content-Type": "application/json"}, **(headers or {})))
            response = connection.getresponse()
            text = response.read().decode()
        return response.status, json.loads(text)

    def test_requires_admin_and_loopback(self):
        body = {"provider": "anthropic", "api_key": KEY}
        for name in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            status, _ = self.post(body, {name: "192.0.2.5"})
            self.assertEqual(403, status, name)
            self.assertEqual([], self.sent)
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "example-admin-code"
        self.assertIn(self.post(body)[0], (401, 403))
        self.assertIn(self.post(body, {"X-Boat-Chat-Token": "wrong"})[0], (401, 403))
        self.assertEqual(200, self.post(body, {"X-Boat-Chat-Token": "example-admin-code"})[0])
        self.assertEqual(403, self.post(body, {"Origin": "http://evil.example.test",
                                               "X-Boat-Chat-Token": "example-admin-code"})[0])

    def test_a_remote_client_is_refused(self):
        handler = app.BoatChatHandler.__new__(app.BoatChatHandler)
        handler.client_address, handler.headers = ("192.0.2.5", 1), {}
        sent = []
        handler.send_json = lambda status, body: sent.append(status)
        handler.settings_read_allowed = lambda: True
        handler.settings_write_allowed = lambda: (True, "")
        handler.post_agent_test()
        self.assertEqual([403], sent)

    def test_success_reports_tools_price_and_counts_tokens(self):
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = "100000"
        status, body = self.post({"provider": "anthropic", "model": "claude-sonnet-5-6", "api_key": KEY})
        self.assertEqual(200, status)
        self.assertEqual(["ok", "provider", "model", "tools_worked", "answered", "price", "code", "message"], list(body))
        self.assertEqual((True, True, True, ""), (body["ok"], body["tools_worked"], body["answered"], body["code"]))
        self.assertEqual({"input_price", "output_price", "price_verified", "price_note", "prices_as_of"}, set(body["price"]))
        self.assertEqual(30, chat_budget.used_today(app.LOCAL_TZ))
        self.assertEqual("boat_overview", self.sent[0][1]["tools"][0]["name"])

    def test_saved_model_is_used_only_for_the_configured_provider(self):
        os.environ.update({"BOAT_CHAT_PROVIDER": "openai", "BOAT_CHAT_MODEL": "gpt-6.2-sol"})
        _, body = self.post({"provider": "anthropic", "api_key": KEY})
        self.assertEqual("claude-sonnet-5-6", body["model"])

    def test_candidate_key_is_used_and_never_saved(self):
        before = self.env_file.read_bytes()
        self.post({"provider": "xai", "api_key": f"Bearer {KEY}"}, replies=(urllib.error.URLError("down"),))
        self.assertEqual("https://api.grok.com/v1/chat/completions", self.sent[0][0])
        self.assertEqual(before, self.env_file.read_bytes())
        self.post({"provider": "anthropic", "api_key": KEY})
        self.assertEqual(KEY, self.sent[0][2]["headers"]["x-api-key"])
        self.assertEqual(before, self.env_file.read_bytes())
        self.assertNotIn(KEY, "".join(os.environ.values()))

    def test_response_and_log_never_contain_the_key(self):
        error = urllib.error.HTTPError("u", 401, KEY, {}, io.BytesIO(f"bad key {KEY} provider-words".encode()))
        status, body = self.post({"provider": "anthropic", "api_key": KEY}, replies=(error,))
        self.assertEqual((200, "auth"), (status, body["code"]))
        status, crashed = self.post({"provider": "anthropic", "api_key": KEY}, replies=(RuntimeError(f"{KEY} provider-words"),))
        for text in (json.dumps(body), json.dumps(crashed), self.log.getvalue()):
            self.assertNotIn(KEY, text)
            self.assertNotIn("provider-words", text)

    def test_fixed_message_per_code(self):
        def error(status):
            return urllib.error.HTTPError("u", status, "x", {}, io.BytesIO(b""))

        for code, reply in (("auth", error(401)), ("model", error(404)), ("rate_limit", error(429)),
                            ("server", error(500)), ("network", urllib.error.URLError("down"))):
            with self.subTest(code=code):
                _, body = self.post({"provider": "anthropic", "api_key": KEY}, replies=(reply,))
                self.assertEqual((False, code, app.AGENT_TEST_MESSAGES[code]), (body["ok"], body["code"], body["message"]))
        _, body = self.post({"provider": "anthropic", "api_key": KEY}, replies=(SAID, SAID))
        self.assertEqual(("no_tool_call", False), (body["code"], body["tools_worked"]))
        _, body = self.post({"provider": "anthropic"})
        self.assertEqual("not_configured", body["code"])
        self.assertEqual([], self.sent)
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = "1"
        chat_budget.record(5, app.LOCAL_TZ)
        _, body = self.post({"provider": "anthropic", "api_key": KEY})
        self.assertEqual("budget", body["code"])
        self.assertEqual([], self.sent)

    def test_saved_key_is_never_sent_to_a_new_address(self):
        os.environ.update({"BOAT_CHAT_API_KEY": "example-saved-key", "BOAT_CHAT_BASE_URL": "https://model.example.test/v1"})
        status, _ = self.post({"provider": "openai_compatible", "model": "m", "base_url": "https://other.example.test/v1"})
        self.assertEqual(400, status)
        self.assertEqual([], self.sent)

    def test_bad_requests_are_refused(self):
        for body in ({"provider": "local"}, {"provider": "codex_cli"}, {"provider": "anthropic", "model": "a b"},
                     {"provider": "anthropic", "api_key": "two\nlines"}, {"provider": "anthropic", "base_url": "https://x.example.test"},
                     {"provider": "openai_compatible", "base_url": "http://model.example.test", "api_key": KEY}):
            with self.subTest(body=body):
                self.assertEqual(400, self.post(body)[0])
                self.assertEqual([], self.sent)

    def test_busy_returns_429(self):
        busy = mock.Mock()
        busy.acquire.return_value = False
        with mock.patch.object(app, "CHAT_SEMAPHORE", busy):
            status, _ = self.post({"provider": "anthropic", "api_key": KEY})
        self.assertEqual(429, status)
        busy.acquire.assert_called_once_with(blocking=False)
        busy.release.assert_not_called()


if __name__ == "__main__":
    unittest.main()
