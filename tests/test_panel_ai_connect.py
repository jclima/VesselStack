"""The Control Panel side of "Connect your AI". Every name, key and address here is fictional."""
from __future__ import annotations

import http.client
import importlib.util
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_panel_ai_connect", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)

PANEL_TOKEN = "example-panel-token"
CANDIDATE = "sk-example-candidate-000000"
SAVED = "sk-example-saved-111111"


class FakeBoatChat(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.requests.append({"path": self.path, "headers": dict(self.headers), "body": json.loads(body)})
        status, headers, raw = self.server.reply
        time.sleep(self.server.delay)
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def passed(**extra) -> tuple:
    result = {"ok": True, "provider": "anthropic", "model": "claude-sonnet-5-6", "tools_worked": True,
              "answered": True, "price": None, "code": "", "message": "Connected."}
    result.update(extra)
    return (200, {"Content-Type": "application/json"}, json.dumps(result).encode())


class PanelAiConnectTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "config").mkdir()
        self.boat = ThreadingHTTPServer(("127.0.0.1", 0), FakeBoatChat)
        self.boat.requests, self.boat.reply, self.boat.delay = [], passed(), 0
        self.start(self.boat)
        self.vessel = self.root / "config" / "vesselstack.env"
        self.chat = self.root / "config" / "boat-chat.env"
        self.control = self.root / "config" / "control-panel.env"
        self.override = self.root / "override.env"
        self.vessel.write_text(f"VESSELSTACK_DATA={self.root / 'data'}\n")
        self.write_chat()
        self.control.write_text(f"CONTROL_PANEL_TOKEN={PANEL_TOKEN}\n")
        self.backups = self.root / "backups"
        for patcher in (
            mock.patch.multiple(panel, ROOT=self.root, VESSEL_ENV=self.vessel, CHAT_ENV=self.chat,
                                PANEL_ENV=self.control, CONFIG_BACKUP_ROOT=self.backups),
            mock.patch.object(panel, "discovered_field_options", return_value={}),
            mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(self.override), "VESSELSTACK_SYSTEM_ROOT": str(self.root)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("CONTROL_PANEL_TOKEN", None)
        panel.AI_TEST_TIMES.clear()
        self.server = panel.ControlPanelServer(("127.0.0.1", 0), panel.ControlPanelHandler)
        self.start(self.server)

    def start(self, server) -> None:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def write_chat(self, **extra: str) -> None:
        values = {"BOAT_CHAT_HOST": "0.0.0.0", "BOAT_CHAT_PORT": str(self.boat.server_address[1]),
                  "BOAT_CHAT_SETTINGS_TOKEN": "example-admin-code", "BOAT_CHAT_ACCESS_TOKEN": "example-access-code"}
        values.update(extra)
        self.chat.write_text("".join(f"{key}={value}\n" for key, value in values.items()))

    def post(self, payload, *, path="/api/ai/test", headers=None, raw=None) -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        self.addCleanup(connection.close)
        sent = {"Content-Type": "application/json", "X-VesselStack-Token": PANEL_TOKEN}
        sent.update(headers or {})
        connection.request("POST", path, body=raw if raw is not None else json.dumps(payload),
                           headers={key: value for key, value in sent.items() if value is not None})
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b"{}")

    def request(self, **extra) -> dict:
        body = {"gateway": "anthropic", "model": "claude-sonnet-5-6", "api_key": CANDIDATE}
        body.update(extra)
        return {key: value for key, value in body.items() if value is not None}

    def test_test_needs_sign_in_origin_and_trusted_transport(self) -> None:
        self.assertEqual(self.post(self.request(), headers={"X-VesselStack-Token": None})[0], 401)
        self.assertEqual(self.post(self.request(), headers={"Origin": "http://elsewhere.example"})[0], 403)
        with mock.patch.object(panel.ControlPanelHandler, "provider_transport_allowed", return_value=False):
            status, body = self.post(self.request())
        self.assertEqual(status, 403)
        self.assertIn("boat computer", body["error"])
        self.assertEqual(self.boat.requests, [])

    def test_transport_rule_is_loopback_or_trusted_gateway(self) -> None:
        handler = object.__new__(panel.ControlPanelHandler)
        with mock.patch.object(panel.gateway, "trusted", return_value=False):
            handler.client_address = ("192.0.2.10", 5000)
            self.assertFalse(handler.provider_transport_allowed())
            self.assertFalse(handler.provider_edit_allowed({"BOAT_CHAT_AGENT_TOOLS": "read"}))
            handler.client_address = ("127.0.0.1", 5000)
            self.assertTrue(handler.provider_transport_allowed())
        with mock.patch.object(panel.gateway, "trusted", return_value=True):
            handler.client_address = ("192.0.2.10", 5000)
            self.assertTrue(handler.provider_transport_allowed())

    def test_new_keys_need_trusted_transport_to_save(self) -> None:
        for key in ("BOAT_CHAT_AGENT_TOOLS", "BOAT_CHAT_AGENT_MAX_STEPS", "ANTHROPIC_API_KEY", "XAI_API_KEY",
                    "OPENROUTER_API_KEY"):
            self.assertIn(key, panel.PROVIDER_EDIT_KEYS)
            self.assertIn(key, panel.FIELD_BY_KEY)
        with mock.patch.object(panel.ControlPanelHandler, "provider_transport_allowed", return_value=False):
            status, _ = self.post({"settings": {"ANTHROPIC_API_KEY": CANDIDATE}}, path="/api/config")
        self.assertEqual(status, 403)
        self.assertNotIn(CANDIDATE, self.chat.read_text())

    def test_new_fields(self) -> None:
        fields = panel.FIELD_BY_KEY
        for key in ("ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"):
            self.assertEqual((fields[key]["kind"], fields[key]["source"]), ("secret", "chat"))
        for key in ("BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER"):
            self.assertEqual(fields[key]["choices"][-3:], ["anthropic", "xai", "openrouter"])
        self.assertEqual(fields["BOAT_CHAT_AGENT_TOOLS"]["choices"], ["off", "read", "propose"])
        self.assertEqual(fields["BOAT_CHAT_AGENT_MAX_STEPS"]["choices"], ["", "2", "3", "4", "5", "6"])
        for bad in ("0", "1", "7", "two"):
            with self.assertRaises(ValueError):
                panel.validate_value(fields["BOAT_CHAT_AGENT_MAX_STEPS"], bad)
        with self.assertRaises(ValueError):
            panel.validate_value(fields["BOAT_CHAT_AGENT_TOOLS"], "write")

    def test_blank_new_secret_keeps_the_saved_value(self) -> None:
        self.write_chat(ANTHROPIC_API_KEY=SAVED, XAI_API_KEY=SAVED, OPENROUTER_API_KEY=SAVED)
        panel.update_configuration({"ANTHROPIC_API_KEY": "", "XAI_API_KEY": "", "OPENROUTER_API_KEY": "",
                                    "BOAT_CHAT_AGENT_TOOLS": "read"})
        text = self.chat.read_text()
        for key in ("ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"):
            self.assertEqual(panel.parse_env(self.chat)[key], SAVED)
        self.assertIn("BOAT_CHAT_AGENT_TOOLS", text)

    def test_test_never_saves(self) -> None:
        before = {path: path.read_bytes() for path in (self.vessel, self.chat, self.control)}
        status, body = self.post(self.request())
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertFalse(self.backups.exists())
        self.assertFalse(self.override.exists())

    def test_forward_is_loopback_without_proxy_or_redirect(self) -> None:
        with mock.patch.dict(os.environ, {"http_proxy": "http://192.0.2.1:9", "HTTP_PROXY": "http://192.0.2.1:9"}):
            status, body = self.post(self.request())
        self.assertEqual((status, body["ok"]), (200, True))
        sent = self.boat.requests[0]
        self.assertEqual(sent["path"], "/api/agent/test")
        self.assertEqual(sent["body"], {"provider": "anthropic", "model": "claude-sonnet-5-6", "api_key": CANDIDATE})
        self.assertEqual(sent["headers"]["X-Boat-Chat-Token"], "example-admin-code")
        self.assertEqual(sent["headers"]["X-Boat-Chat-Access-Token"], "example-access-code")
        self.assertTrue(sent["headers"]["Host"].startswith("127.0.0.1:"))
        for name in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            self.assertNotIn(name, sent["headers"])
        self.boat.reply = (307, {"Location": f"http://127.0.0.1:{self.boat.server_address[1]}/elsewhere"}, b"")
        status, body = self.post(self.request())
        self.assertEqual((body["ok"], body["code"]), (False, "failed"))
        self.assertEqual([item["path"] for item in self.boat.requests], ["/api/agent/test"] * 2)

    def test_saved_key_is_tested_without_being_sent(self) -> None:
        status, body = self.post(self.request(api_key=None))
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertNotIn("api_key", self.boat.requests[0]["body"])

    def test_saved_key_is_never_sent_to_a_new_address(self) -> None:
        self.write_chat(BOAT_CHAT_BASE_URL="https://provider.example/v1", BOAT_CHAT_API_KEY=SAVED)
        compatible = {"gateway": "openai_compatible", "model": "example-model"}
        status, body = self.post(dict(compatible, base_url="https://other.example/v1"))
        self.assertEqual(status, 400)
        self.assertIn("key", body["error"])
        self.assertEqual(self.boat.requests, [])
        self.assertEqual(self.post(compatible)[0], 200)
        self.assertEqual(self.boat.requests[-1]["body"]["base_url"], "https://provider.example/v1")
        self.assertEqual(self.post(dict(compatible, base_url="https://other.example/v1", api_key=CANDIDATE))[0], 200)
        self.assertEqual(self.boat.requests[-1]["body"]["base_url"], "https://other.example/v1")

    def test_candidate_key_is_trimmed_and_validated(self) -> None:
        for pasted in (f"  {CANDIDATE}\n", f"Bearer {CANDIDATE}", f"bearer   {CANDIDATE}  "):
            panel.AI_TEST_TIMES.clear()
            self.assertEqual(self.post(self.request(api_key=pasted))[0], 200)
            self.assertEqual(self.boat.requests[-1]["body"]["api_key"], CANDIDATE)
        calls = len(self.boat.requests)
        for bad in ("sk-ex ample", "sk-ex\nample", "sk-\x00x", "sk-\x7f", "Bearer ", "sk-\u00e9", "k" * 513, 7, ["x"]):
            status, body = self.post(self.request(api_key=bad))
            self.assertEqual(status, 400, repr(bad))
            self.assertNotIn("sk-ex", json.dumps(body))
        self.assertEqual(len(self.boat.requests), calls)

    def test_other_inputs_are_validated(self) -> None:
        for extra in ({"gateway": "codex_cli"}, {"gateway": "local"}, {"gateway": None}, {"model": ""},
                      {"model": "bad model"}, {"model": "m" * 121}, {"model": "x\n"}, {"base_url": "https://provider.example/v1"}):
            self.assertEqual(self.post(self.request(**extra))[0], 400, extra)
        for url in ("http://192.0.2.5/v1", "file:///etc/passwd", "https://user:pw" "@provider.example/v1", 5):
            status, _ = self.post({"gateway": "openai_compatible", "model": "example-model", "api_key": CANDIDATE,
                                   "base_url": url})
            self.assertEqual(status, 400, url)
        self.assertEqual(self.boat.requests, [])
        self.assertEqual(self.post({"gateway": "ollama", "model": "llama3.2:3b"})[0], 200)

    def test_key_is_never_logged_or_echoed(self) -> None:
        self.write_chat(ANTHROPIC_API_KEY=SAVED)
        replies = (
            (500, {}, f"boom {CANDIDATE} {SAVED}".encode()),
            (200, {}, f"<html>{CANDIDATE}".encode()),
            (200, {}, b"[1, 2]"),
            (200, {}, json.dumps({"ok": False, "code": "auth", "message": f"bad key {CANDIDATE} {SAVED}",
                                  "debug": CANDIDATE, "model": CANDIDATE}).encode()),
            (200, {}, b"x" * (70 * 1024)),
        )
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger(__name__).debug("start")
            for reply in replies:
                panel.AI_TEST_TIMES.clear()
                self.boat.reply = reply
                status, body = self.post(self.request())
                self.assertEqual((status, body["ok"]), (200, False))
                text = json.dumps(body)
                self.assertNotIn(CANDIDATE, text)
                self.assertNotIn(SAVED, text)
                self.assertNotIn("debug", body)
            panel.AI_TEST_TIMES.clear()
            with mock.patch.object(panel, "ai_forward_test", side_effect=RuntimeError(CANDIDATE)):
                status, body = self.post(self.request())
            self.assertNotIn(CANDIDATE, json.dumps(body))
        self.assertNotIn(CANDIDATE, "\n".join(logs.output))

    def test_boat_chat_fixed_message_is_passed_through(self) -> None:
        self.boat.reply = passed(ok=False, tools_worked=False, code="auth", message="The service refused the key.")
        status, body = self.post(self.request())
        self.assertEqual((body["ok"], body["code"], body["message"]), (False, "auth", "The service refused the key."))
        price = {"input_price": 2, "output_price": 10, "price_verified": True, "price_note": "", "prices_as_of": "2026-12-23"}
        self.boat.reply = passed(price=price)
        self.assertEqual(self.post(self.request())[1]["price"], price)

    def test_boat_chat_unreachable_or_404_gives_plain_message(self) -> None:
        before = self.chat.read_bytes()
        for reply, code in (((404, {}, b"Not found"), "older"), ((429, {}, b"{}"), "busy"),
                            ((401, {}, b"{}"), "not_allowed"), ((403, {}, b"{}"), "not_allowed")):
            panel.AI_TEST_TIMES.clear()
            self.boat.reply = reply
            status, body = self.post(self.request())
            self.assertEqual((status, body["ok"], body["code"]), (200, False, code))
            self.assertTrue(body["message"])
        self.assertEqual(self.chat.read_bytes(), before)
        self.boat.reply, self.boat.delay = passed(), 0.5
        with mock.patch.object(panel, "AI_TEST_TIMEOUT", 0.1):
            self.assertEqual(self.post(self.request())[1]["code"], "timeout")
        with mock.patch.object(panel, "load_effective_chat_endpoint", return_value={"host": "127.0.0.1", "port": 1}):
            status, body = self.post(self.request())
        self.assertEqual((status, body["code"]), (200, "unreachable"))
        self.assertIn("Nothing was saved", body["message"])

    def test_specific_boat_chat_address_is_used(self) -> None:
        with mock.patch.object(panel, "load_effective_chat_endpoint", return_value={"host": "192.0.2.7", "port": 8765}):
            self.assertEqual(panel.ai_boat_chat_address(), ("192.0.2.7", 8765))
        with mock.patch.object(panel, "load_effective_chat_endpoint", return_value={"host": "0.0.0.0", "port": 8765}):
            self.assertEqual(panel.ai_boat_chat_address(), ("127.0.0.1", 8765))

    def test_rate_limit(self) -> None:
        for _ in range(6):
            self.assertEqual(self.post(self.request())[0], 200)
        status, body = self.post(self.request())
        self.assertEqual(status, 429)
        self.assertGreater(body["retry_after"], 0)
        self.assertEqual(len(self.boat.requests), 6)

    def test_one_test_at_a_time(self) -> None:
        self.assertTrue(panel.AI_TEST_LOCK.acquire(blocking=False))
        try:
            status, body = self.post(self.request())
        finally:
            panel.AI_TEST_LOCK.release()
        self.assertEqual(status, 429)
        self.assertIn("already running", body["error"])
        self.assertEqual(self.boat.requests, [])

    def test_config_carries_catalog_and_fails_closed(self) -> None:
        self.write_chat(ANTHROPIC_API_KEY=SAVED, BOAT_CHAT_PROVIDER="anthropic", BOAT_CHAT_MODEL="claude-sonnet-5-6")
        self.override.write_text(f"XAI_API_KEY={SAVED}\nBOAT_CHAT_AGENT_TOOLS=read\n")
        result = panel.public_configuration()
        ai = result["ai"]
        self.assertEqual(ai["tools"], "read")
        self.assertTrue(ai["keys_set"]["anthropic"])
        self.assertTrue(ai["keys_set"]["xai"], "a key saved on Boat Chat's Settings page counts")
        self.assertFalse(ai["keys_set"]["openai"])
        self.assertEqual((ai["provider"], ai["model"]), ("anthropic", "claude-sonnet-5-6"))
        self.assertEqual(ai["catalog"]["prices_as_of"], "2026-12-23")
        self.assertIn("anthropic", ai["catalog"]["gateways"])
        self.assertNotIn(SAVED, json.dumps(result))
        self.assertEqual([item.get("on_tab") for item in result["fields"] if item["key"] == "BOAT_CHAT_AGENT_TOOLS"], ["ai"])

        bad = self.root / "catalog.json"
        link = self.root / "link.json"
        link.symlink_to(ROOT / "boat-chat" / "model_catalog.json")
        for content in (None, "not json", "[]", json.dumps({"schema_version": 1, "gateways": {}, "models": [3]}),
                        json.dumps({"schema_version": 1, "gateways": {"x": 1}, "models": []}), " " * (600 * 1024)):
            if content is not None:
                bad.write_text(content)
            with mock.patch.object(panel, "AI_CATALOG", bad):
                self.assertEqual(panel.ai_catalog()["models"], [], repr(content)[:40])
        with mock.patch.object(panel, "AI_CATALOG", link):
            self.assertEqual(panel.ai_catalog()["gateways"], {})

    def test_config_says_when_the_saved_service_has_no_key(self) -> None:
        for provider, missing in (("anthropic", True), ("openai", True), ("xai", True), ("openrouter", True),
                                  ("vercel", True), ("ollama", False), ("openai_compatible", False), ("local", False)):
            self.write_chat(BOAT_CHAT_PROVIDER=provider)
            self.assertIs(missing, panel.ai_page_state()["key_missing"], provider)
        self.write_chat(BOAT_CHAT_PROVIDER="xai", XAI_API_KEY="example-key")
        self.assertIs(False, panel.ai_page_state()["key_missing"])
        self.write_chat(BOAT_CHAT_PROVIDER="vercel", VERCEL_OIDC_TOKEN="example-token")
        self.assertIs(False, panel.ai_page_state()["key_missing"])

    def test_unreadable_override_reports_nothing_saved(self) -> None:
        self.override.symlink_to(self.vessel)
        ai = panel.public_configuration()["ai"]
        self.assertEqual(ai["tools"], "off")


if __name__ == "__main__":
    unittest.main()
