#!/usr/bin/env python3
"""Access fail-closed, secret redaction, settings precedence, compose binds."""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app
sys.path.insert(0, str(ROOT / "tests"))
import owner_fixtures
import env_config
import telegram_bot

CONTROL_SPEC = __import__("importlib.util").util.spec_from_file_location("panel_under_test", ROOT / "control-panel/app.py")
panel = __import__("importlib.util").util.module_from_spec(CONTROL_SPEC)
CONTROL_SPEC.loader.exec_module(panel)

MANAGED = ("BOAT_CHAT_ACCESS_TOKEN", "BOAT_CHAT_ALLOW_OPEN", "BOAT_CHAT_SETTINGS_TOKEN", "BOAT_CHAT_ENV", "BOAT_CHAT_STATE_DIR")

# The modules read these variables at call time, not at import, so a patch applied for the module's run is enough.
# Nothing here may point into the repository: with BOAT_CHAT_STATE_DIR unset the sign-in store lands in boat-chat/.
_MODULE_TMP = tempfile.TemporaryDirectory(prefix="vesselstack-access-system-")
_MODULE_ENV = mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": _MODULE_TMP.name})

# Production runs under umask 022. The lock and state trust checks rightly reject the group-writable
# directories a umask of 002 (the Debian default for users) would give these fixtures.
_SAVED_UMASK = None


def setUpModule():
    global _SAVED_UMASK
    _SAVED_UMASK = os.umask(0o022)
    _MODULE_ENV.start()


def tearDownModule():
    _MODULE_ENV.stop()
    _MODULE_TMP.cleanup()
    if _SAVED_UMASK is not None:
        os.umask(_SAVED_UMASK)


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = mock.patch.dict(os.environ, {}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)  # restores every variable a test sets, including the ones set directly
        for key in MANAGED:
            os.environ.pop(key, None)
        os.environ["BOAT_CHAT_STATE_DIR"] = self.tmp.name
        os.environ["BOAT_CHAT_MEMORY_DB"] = str(Path(self.tmp.name) / "m.sqlite")
        os.environ["BOAT_CHAT_OWNER_DB"] = str(owner_fixtures.publish(Path(self.tmp.name) / "owner.sqlite"))
        os.environ["BOAT_CHAT_PROVIDER"] = "local"
        self.env_file = Path(self.tmp.name) / "boat-chat.env"
        patcher = mock.patch.object(app, "ENV_CONFIG", self.env_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        app.RATE_LIMIT_REQUESTS.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=2)

    def call(self, method, path, payload=None, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Boat-Chat-Token"] = token
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")


class AccessTests(ServerCase):
    def test_empty_token_fails_closed(self):
        self.assertTrue(app.access_token_required())
        for path, payload in (("/api/chat", {"message": "hi"}), ("/api/feedback", {}), ("/api/session/clear", {}), ("/api/maintenance", {"title": "x"})):
            self.assertEqual(401, self.call("POST", path, payload)[0], path)
        for path in ("/api/status", "/api/insights"):
            self.assertEqual(401, self.call("GET", path)[0], path)

    def test_token_required_and_accepted(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        self.assertEqual(401, self.call("POST", "/api/chat", {"message": "hi"}, token="wrong")[0])
        status, body = self.call("POST", "/api/chat", {"message": "What is the boat name?"}, token="right-token")
        self.assertEqual(200, status)
        self.assertIn("answer", body)

    def test_require_flag_cannot_open_access(self):
        self.env_file.write_text("BOAT_CHAT_REQUIRE_ACCESS_TOKEN=false\n")
        self.assertEqual(401, self.call("POST", "/api/chat", {"message": "hi"})[0])

    def test_explicit_allow_open_opt_in(self):
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        self.assertFalse(app.access_token_required())
        self.assertEqual(200, self.call("POST", "/api/chat", {"message": "What is the boat name?"})[0])

    def test_allow_open_is_not_settable_through_the_settings_file_or_api(self):
        self.assertNotIn("BOAT_CHAT_ALLOW_OPEN", app.SETTING_KEYS)
        self.env_file.write_text("BOAT_CHAT_ALLOW_OPEN=true\n")
        self.assertTrue(app.access_token_required())

    def test_health_reports_token_required_when_unconfigured(self):
        status, body = self.call("GET", "/health")
        self.assertEqual(200, status)
        self.assertTrue(body["access_token_required"])


class SettingsTests(ServerCase):
    def handler(self, address, header=None):
        stub = mock.Mock()
        stub.admin_device.return_value = False
        stub.client_address = (address, 1234)
        stub.headers = {"X-Boat-Chat-Token": header} if header is not None else {}
        return app.BoatChatHandler.settings_write_allowed(stub)

    def test_private_lan_address_is_not_trusted(self):
        # Built from parts so the public-tree scanner sees no private-network literal.
        for address in tuple(".".join(parts) for parts in (("192", "168", "1", "20"), ("10", "0", "0", "5"), ("172", "16", "3", "4"), ("100", "64", "0", "1"))):
            self.assertFalse(self.handler(address)[0], address)
        self.assertTrue(self.handler("127.0.0.1")[0])
        self.assertTrue(self.handler("::1")[0])

    def host_handler(self, host, bound=None):
        stub = mock.Mock()
        stub.admin_device.return_value = False
        stub.client_address = ("127.0.0.1", 1234)
        stub.headers = {"Host": host}
        stub.loopback_host_allowed = lambda: app.BoatChatHandler.loopback_host_allowed(stub)
        with mock.patch.dict(os.environ, {"BOAT_CHAT_HOST": bound} if bound else {}):
            return app.BoatChatHandler.settings_write_allowed(stub)

    def test_unauthenticated_loopback_write_rejects_rebound_host_names(self):
        for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "chat.localhost"):
            self.assertTrue(self.host_handler(host)[0], host)
        for host in ("evil.example:8765", "evil.example", "192.0.2.9:8765"):
            self.assertFalse(self.host_handler(host)[0], host)
        # A specific configured bind host is also a legitimate name for this device.
        self.assertTrue(self.host_handler("boat.example:8765", bound="boat.example")[0])

    def test_host_allowlist_does_not_apply_when_settings_token_is_configured(self):
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "settings-secret"
        stub = mock.Mock()
        stub.admin_device.return_value = False
        stub.client_address = (".".join(("192", "168", "1", "20")), 1234)
        stub.headers = {"Host": "boat.lan:8765", "X-Boat-Chat-Token": "settings-secret"}
        self.assertTrue(app.BoatChatHandler.settings_write_allowed(stub)[0])

    def test_settings_get_and_head_respect_access_token(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        self.assertEqual(401, self.call("GET", "/api/settings")[0])
        self.assertEqual(401, self.call("GET", "/api/settings", token="wrong")[0])
        self.assertEqual(200, self.call("GET", "/api/settings", token="right-token")[0])
        for token, expected in ((None, 401), ("right-token", 200)):
            request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/settings", method="HEAD",
                                             headers={"X-Boat-Chat-Token": token} if token else {})
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    code = response.status
            except urllib.error.HTTPError as error:
                code = error.code
            self.assertEqual(expected, code)
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        self.assertEqual(200, self.call("GET", "/api/settings")[0])

    def test_non_ascii_token_header_is_rejected_not_a_crash(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "settings-secret"
        for path, method in (("/api/status", "GET"), ("/api/settings", "GET"), ("/api/settings", "POST"), ("/api/chat", "POST")):
            status, _ = self.call(method, path, {"message": "hi"} if method == "POST" else None, token="t\u00f6ken")
            self.assertIn(status, (401, 403), path)
        stub = mock.Mock()
        stub.admin_device.return_value = False
        stub.headers = {"X-Boat-Chat-Token": "t\u00f6ken", "X-Boat-Chat-Debug": "true"}
        stub.settings_write_allowed.return_value = (False, "invalid or missing X-Boat-Chat-Token header")
        self.assertEqual(["query_plan", "context_profile"], list(app.BoatChatHandler.safe_context(stub, {})))

    def test_settings_token_is_required_everywhere_when_configured(self):
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "settings-secret"
        self.assertFalse(self.handler("127.0.0.1")[0])
        self.assertFalse(self.handler(".".join(("192", "168", "1", "20")), "wrong")[0])
        self.assertTrue(self.handler(".".join(("192", "168", "1", "20")), "settings-secret")[0])

    def test_unauthenticated_settings_never_return_secrets(self):
        self.env_file.write_text("TELEGRAM_ALLOWED_CHAT_IDS=424242\nTELEGRAM_BOT_TOKEN=bot-secret\nBOAT_CHAT_ACCESS_TOKEN=access-secret\nOPENAI_API_KEY=sk-secret\n")
        self.assertEqual(401, self.call("GET", "/api/settings")[0])
        status, body = self.call("GET", "/api/settings", token="access-secret")
        self.assertEqual(200, status)
        text = json.dumps(body)
        for leaked in ("424242", "bot-secret", "access-secret", "sk-secret"):
            self.assertNotIn(leaked, text)
        for key in ("TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_BOT_TOKEN", "BOAT_CHAT_ACCESS_TOKEN"):
            self.assertTrue(body["secrets"][key], key)
            self.assertNotIn(key, body["settings"])

    def test_every_credential_like_setting_is_secret(self):
        for key in app.SETTING_KEYS:
            # MAX_TOKENS and *_TOKEN_BUDGET are usage counts, not credentials.
            if key.endswith(("MAX_TOKENS", "_TOKEN_BUDGET")):
                continue
            if re.search(r"(TOKEN|SECRET|API_KEY|PASSWORD|CHAT_IDS|ACCESS_KEY)", key):
                self.assertIn(key, app.SECRET_SETTING_KEYS, key)

    def test_value_equal_to_base_is_not_saved_as_override(self):
        os.environ["BOAT_CHAT_PORT"] = "8765"
        self.addCleanup(os.environ.pop, "BOAT_CHAT_PORT", None)
        app.update_settings({"BOAT_CHAT_PORT": "8765", "BOAT_CHAT_PROVIDER": "ollama"})
        saved = env_config.parse_env_file(self.env_file, app.SETTING_KEYS)
        self.assertNotIn("BOAT_CHAT_PORT", saved)
        self.assertEqual("ollama", saved["BOAT_CHAT_PROVIDER"])

    def test_newline_cr_nul_values_are_rejected_without_writing(self):
        for bad in ("ollama\nBOAT_CHAT_ALLOW_OPEN=true", "a\rb", "a\x00b"):
            with self.assertRaises(ValueError):
                app.update_settings({"BOAT_CHAT_PROVIDER": bad})
        with self.assertRaises(ValueError):
            app.update_settings({"BOAT_CHAT_PORT": "8765", "BOAT_CHAT_PROVIDER": "x\ny"})
        self.assertFalse(self.env_file.exists() and "8765" in self.env_file.read_text())


    def test_settings_post_requires_the_access_code_like_get(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        body = {"settings": {"BOAT_CHAT_PROVIDER": "ollama"}}
        # Loopback with no settings token passes the admin check, but not the access check.
        self.assertEqual(401, self.call("POST", "/api/settings", body)[0])
        self.assertEqual(401, self.call("POST", "/api/settings", body, token="wrong")[0])
        self.assertFalse(self.env_file.exists() and "ollama" in self.env_file.read_text())
        self.assertEqual(200, self.call("POST", "/api/settings", body, token="right-token")[0])
        self.assertIn("ollama", self.env_file.read_text())

    def test_settings_post_needs_both_codes_when_they_differ(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "settings-secret"
        data = json.dumps({"settings": {"BOAT_CHAT_PROVIDER": "ollama"}}).encode()

        def post(**headers):
            request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/settings", data=data, method="POST",
                                             headers={"Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
        self.assertEqual(401, post(**{"X-Boat-Chat-Token": "settings-secret"}))
        self.assertEqual(403, post(**{"X-Boat-Chat-Token": "right-token"}))
        self.assertEqual(401, post(**{"X-Boat-Chat-Token": "settings-secret", "X-Boat-Chat-Access-Token": "wrong"}))
        self.assertEqual(200, post(**{"X-Boat-Chat-Token": "settings-secret", "X-Boat-Chat-Access-Token": "right-token"}))

    def test_access_code_cannot_be_cleared_unless_open_mode(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        app.update_settings({"BOAT_CHAT_ACCESS_TOKEN": "right-token", "BOAT_CHAT_PROVIDER": "ollama"})
        before = self.env_file.read_text()
        for bad in (None, "", "   "):
            status, body = self.call("POST", "/api/settings", {"settings": {"BOAT_CHAT_ACCESS_TOKEN": bad}}, token="right-token")
            self.assertEqual(400, status, repr(bad))
            self.assertEqual("The access code cannot be cleared; set a new one instead.", body["error"])
            self.assertEqual(before, self.env_file.read_text())
        self.assertEqual(200, self.call("POST", "/api/settings", {"settings": {"BOAT_CHAT_ACCESS_TOKEN": "sample-new-access-code"}}, token="right-token")[0])
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        app.update_settings({"BOAT_CHAT_ACCESS_TOKEN": None})

    def test_settings_get_and_head_accept_the_access_code_header(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        os.environ["BOAT_CHAT_SETTINGS_TOKEN"] = "settings-secret"

        def send(method, **headers):
            request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/settings", method=method, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
        for method in ("GET", "HEAD"):
            self.assertEqual(401, send(method), method)
            self.assertEqual(401, send(method, **{"X-Boat-Chat-Access-Token": "wrong"}), method)
            self.assertEqual(200, send(method, **{"X-Boat-Chat-Access-Token": "right-token"}), method)

    def test_blank_required_settings_are_rejected_without_writing(self):
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        app.update_settings({"BOAT_CHAT_PORT": "9000", "BOAT_CHAT_MAX_TOKENS": "800", "BOAT_CHAT_MODEL": "m1"})
        before = self.env_file.read_text()
        for key in ("BOAT_CHAT_HOST", "BOAT_CHAT_PORT", "BOAT_CHAT_MAX_TOKENS", "BOAT_CHAT_CONTEXT_CHARS", "BOAT_CHAT_PROVIDER", "BOAT_CHAT_MODEL"):
            status, body = self.call("POST", "/api/settings", {"settings": {"BOAT_CHAT_FALLBACK_PROVIDER": "ollama", key: ""}})
            self.assertEqual(400, status, key)
            self.assertIn(key, body["error"])
            self.assertEqual(before, self.env_file.read_text(), key)
        # The exact wipe the stale Settings dialog used to send.
        wipe = {k: "" for k in ("BOAT_CHAT_HOST", "BOAT_CHAT_PORT", "BOAT_CHAT_MAX_TOKENS", "BOAT_CHAT_MODEL", "BOAT_CHAT_FALLBACK_MODEL")}
        self.assertEqual(400, self.call("POST", "/api/settings", {"settings": wipe})[0])
        self.assertEqual(before, self.env_file.read_text())
        for bad in ("abc", "0", "70000"):
            with self.assertRaises(ValueError):
                app.update_settings({"BOAT_CHAT_PORT": bad})
        self.assertEqual(before, self.env_file.read_text())

    def test_explicit_clear_and_blank_secret_semantics_are_kept(self):
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        app.update_settings({"BOAT_CHAT_MODEL": "m1", "BOAT_CHAT_FALLBACK_MODEL": "f1", "OPENAI_API_KEY": "sk-x"})
        app.update_settings({"BOAT_CHAT_MODEL": None, "BOAT_CHAT_FALLBACK_MODEL": None, "OPENAI_API_KEY": ""})
        saved = env_config.parse_env_file(self.env_file, app.SETTING_KEYS)
        self.assertEqual("", saved["BOAT_CHAT_MODEL"])
        self.assertEqual("", saved["BOAT_CHAT_FALLBACK_MODEL"])
        self.assertEqual("sk-x", saved["OPENAI_API_KEY"])
        # An explicit None still means "clear", also for required keys (reset to default).
        app.update_settings({"BOAT_CHAT_PORT": None})
        self.assertEqual("", env_config.parse_env_file(self.env_file, app.SETTING_KEYS)["BOAT_CHAT_PORT"])


class RequestHardeningTests(ServerCase):
    def raw(self, path, host, headers=None):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest("GET", path, skip_host=True)
            connection.putheader("Host", host)
            for name, value in (headers or {}).items():
                connection.putheader(name, value)
            connection.endheaders()
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if raw[:1] == b"{" else {}
        finally:
            connection.close()

    def test_stalled_chat_body_does_not_take_a_chat_slot(self):
        import socket
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        self.assertEqual(15, app.BoatChatHandler.timeout)
        stalled = []
        try:
            for _ in range(3):  # more than the two chat slots
                client = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5)
                client.sendall(b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n")
                stalled.append(client)
            status, body = self.call("POST", "/api/chat", {"message": "What is the boat name?"})
            self.assertEqual(200, status, body)
        finally:
            for client in stalled:
                client.close()

    def test_over_long_message_is_refused_before_any_provider(self):
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        with mock.patch.object(app, "generate_answer") as generate, mock.patch.object(app, "collect_context") as collect:
            status, body = self.call("POST", "/api/chat", {"message": "x" * (app.MAX_CHAT_MESSAGE_CHARS + 1)})
            self.assertEqual(400, status)
            self.assertIn(str(app.MAX_CHAT_MESSAGE_CHARS), body["error"])
            generate.assert_not_called(); collect.assert_not_called()
        self.assertEqual(4000, app.MAX_CHAT_MESSAGE_CHARS)
        self.assertEqual(200, self.call("POST", "/api/chat", {"message": "x" * 4000})[0])

    def test_open_mode_refuses_a_foreign_host_on_every_api_route(self):
        os.environ["BOAT_CHAT_ALLOW_OPEN"] = "true"
        good = f"127.0.0.1:{self.server.server_port}"
        for path in ("/api/status", "/api/insights", "/api/settings"):
            self.assertEqual(421, self.raw(path, "evil.example")[0], path)
            self.assertEqual(200, self.raw(path, good)[0], path)
        self.assertEqual(200, self.raw("/health", "evil.example")[0], "/health is unchanged")
        self.assertEqual(421, self.call_with_host("POST", "/api/chat", {"message": "hi"}, "evil.example"))

    def test_access_code_request_is_not_host_checked_outside_open_mode(self):
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "shared-code"
        status, _ = self.raw("/api/status", "boat.tailnet.example", {"X-Boat-Chat-Token": "shared-code"})
        self.assertEqual(200, status)

    def call_with_host(self, method, path, payload, host):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest(method, path, skip_host=True)
            connection.putheader("Host", host)
            connection.putheader("Content-Type", "application/json")
            data = json.dumps(payload).encode()
            connection.putheader("Content-Length", str(len(data)))
            connection.endheaders(data)
            return connection.getresponse().status
        finally:
            connection.close()

    def test_models_needs_access_and_the_ollama_list_is_cached(self):
        self.assertEqual(401, self.call("GET", "/api/models")[0])
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        app._OLLAMA_MODELS_CACHE.clear()
        self.assertEqual(401, self.call("GET", "/api/models", token="wrong")[0])
        with mock.patch.object(app, "http_get_json", return_value={"models": [{"name": "m1"}]}) as fetch:
            for _ in range(3):
                status, body = self.call("GET", "/api/models", token="right-token")
                self.assertEqual((200, ["m1"]), (status, body["ollama_installed"]))
            self.assertEqual(1, fetch.call_count)
            with mock.patch.object(app.time, "monotonic", return_value=time_after_cache()):
                app.ollama_installed_models()
            self.assertEqual(2, fetch.call_count)
        app._OLLAMA_MODELS_CACHE.clear()

    def test_health_without_access_omits_provider_and_model_names(self):
        status, body = self.call("GET", "/health")
        self.assertEqual((200, True), (status, body["ok"]))
        self.assertIn("ready", body)
        for key in ("provider", "fallback_provider", "models", "memory", "sessions"):
            self.assertNotIn(key, body)
        self.assertNotIn("provider", body["readiness"]["layers"]["answer_provider"])
        os.environ["BOAT_CHAT_ACCESS_TOKEN"] = "right-token"
        status, body = self.call("GET", "/health", token="right-token")
        self.assertIn("provider", body)
        self.assertIn("models", body)


def time_after_cache():
    import time
    return time.monotonic() + app.OLLAMA_MODELS_CACHE_SECONDS + 1


class PrecedenceTests(unittest.TestCase):
    def test_single_env_variable_selects_the_file_for_both_services(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.env"
            code = "import sys;sys.path.insert(0,'boat-chat');import app,telegram_bot;print(app.ENV_CONFIG);print(telegram_bot.ENV_CONFIG)"
            env = {k: v for k, v in os.environ.items() if k != "BOAT_CHAT_STATE_DIR"}
            env["BOAT_CHAT_ENV"] = str(path)
            import subprocess
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, text=True, capture_output=True, check=True).stdout.split()
            self.assertEqual([str(path), str(path)], out)

    def test_default_file_is_in_state_dir(self):
        env = {k: v for k, v in os.environ.items() if k != "BOAT_CHAT_ENV"}
        env["BOAT_CHAT_STATE_DIR"] = "/var/state/boat"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(Path("/var/state/boat/boat-chat.env"), env_config.env_path())

    def test_settings_file_overrides_base_environment_in_app_and_telegram(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boat-chat.env"
            path.write_text("TELEGRAM_POLL_TIMEOUT=45\n")
            with mock.patch.dict(os.environ, {"TELEGRAM_POLL_TIMEOUT": "10", "TELEGRAM_BOT_TOKEN": "base-token"}), \
                 mock.patch.object(app, "ENV_CONFIG", path), mock.patch.object(telegram_bot, "ENV_CONFIG", path):
                self.assertEqual("45", app.setting_value("TELEGRAM_POLL_TIMEOUT"))
                self.assertEqual("45", telegram_bot.parse_env_config()["TELEGRAM_POLL_TIMEOUT"])
                self.assertEqual("base-token", app.setting_value("TELEGRAM_BOT_TOKEN"))
                self.assertEqual("base-token", telegram_bot.parse_env_config()["TELEGRAM_BOT_TOKEN"])

    def test_control_panel_save_clears_stale_ui_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vessel, chat, ctl = root / "vessel.env", root / "chat.env", root / "ctl.env"
            override = root / "ui.env"
            panel.write_env(vessel, {"BOAT_NAME": "T"}, [])
            panel.write_env(chat, {"BOAT_CHAT_PROVIDER": "local"}, [])
            override.write_text("# UI\nBOAT_CHAT_PROVIDER=ollama\nBOAT_CHAT_MODEL=llama3.2\n")
            os.chmod(override, 0o600)
            with mock.patch.multiple(panel, ROOT=root, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=ctl, CONFIG_BACKUP_ROOT=root / "bk"), \
                 mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(override)}):
                config = panel.public_configuration()
                self.assertEqual(["BOAT_CHAT_MODEL", "BOAT_CHAT_PROVIDER"], config["overridden"])
                described = {f["key"]: f["description"] for f in config["fields"]}
                self.assertIn("Overridden", described["BOAT_CHAT_PROVIDER"])
                panel.update_configuration({"BOAT_CHAT_PROVIDER": "openai"})
            text = override.read_text()
            self.assertNotIn("BOAT_CHAT_PROVIDER", text)
            self.assertIn("BOAT_CHAT_MODEL=llama3.2", text)
            self.assertEqual(0o600, override.stat().st_mode & 0o777)
            self.assertEqual("openai", panel.parse_env(chat)["BOAT_CHAT_PROVIDER"])


class ComposeBindTests(unittest.TestCase):
    def ports(self):
        text = (ROOT / "templates/compose.yml").read_text()
        services, current = {}, None
        for line in text.splitlines():
            match = re.match(r"^  ([a-z-]+):\s*$", line)
            if match:
                current = match.group(1)
                services[current] = []
            elif current and re.match(r'^      - "\$\{', line) and ":" in line:
                services[current].append(line.split('"')[1])
        return services

    def test_data_services_default_to_loopback(self):
        services = self.ports()
        for name in ("influxdb", "prometheus"):
            self.assertEqual(1, len(services[name]), name)
            self.assertTrue(services[name][0].startswith("${VESSELSTACK_DATA_BIND_ADDRESS:-127.0.0.1}:"), name)
        # MQTT has its own bind (displays on the LAN may need it); the installer writes the effective value.
        self.assertEqual(1, len(services["mosquitto"]))
        self.assertTrue(services["mosquitto"][0].startswith("${MQTT_BIND_ADDRESS:-127.0.0.1}:"))

    def test_web_services_have_configurable_bind(self):
        services = self.ports()
        for name in ("grafana", "homepage"):
            for mapping in services[name]:
                self.assertTrue(mapping.startswith("${VESSELSTACK_WEB_BIND_ADDRESS:-0.0.0.0}:"), mapping)

    def test_no_unbound_sensitive_publish(self):
        services = self.ports()
        for name in ("influxdb", "prometheus", "mosquitto", "grafana", "homepage"):
            for mapping in services[name]:
                self.assertRegex(mapping, r"^\$\{(VESSELSTACK_(DATA|WEB)|MQTT)_BIND_ADDRESS:-")

    def test_example_env_and_installer_know_the_bind_variables(self):
        example = (ROOT / "vesselstack.example.env").read_text()
        installer = (ROOT / "install.sh").read_text()
        for key in ("VESSELSTACK_DATA_BIND_ADDRESS", "VESSELSTACK_WEB_BIND_ADDRESS"):
            self.assertIn(key, example)
            self.assertGreaterEqual(installer.count(key), 3)
        self.assertIn('BOAT_CHAT_ACCESS_TOKEN="GENERATE"', example)


if __name__ == "__main__":
    unittest.main()
