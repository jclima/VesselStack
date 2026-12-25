#!/usr/bin/env python3
"""Control Panel hardening: gateway client addresses, access codes, connection limits, caches and boat status."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vesselstack_control_panel_hardening", ROOT / "control-panel/app.py")
assert SPEC and SPEC.loader
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)

TOKEN = "test-panel-token"
SECRET = "g" * 40


class PanelCase(unittest.TestCase):
    """A panel on a free loopback port with every path inside a temporary folder."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="vesselstack-hardening-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        self.data = self.root / "data"
        (self.data / "boat-chat").mkdir(parents=True)
        self.vessel = self.root / "config" / "vesselstack.env"
        self.vessel.write_text(f"VESSELSTACK_DATA={self.data}\n")
        self.chat = self.root / "config" / "boat-chat.env"
        self.chat.write_text("")
        self.panel_env = self.root / "config" / "control-panel.env"
        self.panel_env.write_text(f"CONTROL_PANEL_TOKEN={TOKEN}\n")
        for name, value in (("ROOT", self.root), ("VESSEL_ENV", self.vessel), ("CHAT_ENV", self.chat),
                            ("PANEL_ENV", self.panel_env), ("CONFIG_BACKUP_ROOT", self.root / "backups"),
                            ("LOGIN_THROTTLE", panel.vsauth.LoginThrottle())):
            self.patch(panel, name, value)
        environment = mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("SECURE_APP_ACCESS", None)
        os.environ.pop("BOAT_CHAT_ENV", None)
        quiet = mock.patch.object(panel.ControlPanelHandler, "log_message", lambda *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def serve(self, **kwargs):
        server = panel.ControlPanelServer(("127.0.0.1", 0), panel.ControlPanelHandler, **kwargs)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        return server

    def call(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        data = None
        if method == "POST":
            data = json.dumps(body or {}).encode()
            headers.setdefault("Content-Type", "application/json")
            headers.setdefault("Origin", f"http://127.0.0.1:{self.port}")
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


class GatewayClientTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.patch(panel.gateway, "configuration", lambda: {"secret": SECRET})
        panel.auth_store().set_passphrase("correct horse battery staple")
        self.serve()

    def login(self, client=None, secret=SECRET, passphrase="wrong passphrase here"):
        headers = {}
        if secret:
            headers["X-VesselStack-Gateway"] = secret
        if client:
            headers["X-VesselStack-Client"] = client
        return self.call("POST", "/api/auth/login", {"passphrase": passphrase}, headers)[0]

    def lock_out(self, client, **kwargs):
        for _ in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(self.login(client, **kwargs), 401)
        self.assertEqual(self.login(client, **kwargs), 429)

    def test_two_gateway_clients_do_not_share_a_wait(self) -> None:
        self.lock_out("192.0.2.10")
        self.assertEqual(self.login("192.0.2.11", passphrase="correct horse battery staple"), 200)

    def test_a_header_without_the_gateway_secret_is_ignored(self) -> None:
        self.lock_out("192.0.2.10", secret=None)
        self.assertEqual(self.login("192.0.2.11", secret=None), 429)
        self.assertEqual(self.login("192.0.2.12", secret="x" * 40), 429)

    def test_a_missing_or_unreadable_address_falls_back_to_the_socket(self) -> None:
        # An old gateway sends no client header at all.
        self.lock_out(None)
        for value in ("not-an-address", "192.0.2.1, 192.0.2.2", "192.0.2.1:80", ""):
            self.assertEqual(self.login(value), 429, value)

    def test_ipv6_addresses_in_one_64_share_a_wait(self) -> None:
        for index in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(self.login(f"2001:db8:0:1::{index + 1}"), 401)
        self.assertEqual(self.login("2001:db8:0:1:ffff::9"), 429)
        self.assertEqual(self.login("2001:db8:0:2::1"), 401)

    def test_ipv4_mapped_addresses_count_as_ipv4(self) -> None:
        self.lock_out("::ffff:192.0.2.20")
        self.assertEqual(self.login("192.0.2.20"), 429)
        self.assertEqual(self.login("::ffff:192.0.2.21"), 401)

    def test_pairing_is_keyed_by_the_gateway_client(self) -> None:
        def pair(client):
            return self.call("POST", "/api/auth/pair", {"code": "00000-00000"},
                             {"X-VesselStack-Gateway": SECRET, "X-VesselStack-Client": client})[0]
        for _ in range(panel.LOGIN_THROTTLE.IP_FREE_FAILURES):
            self.assertEqual(pair("192.0.2.10"), 401)
        self.assertEqual(pair("192.0.2.10"), 429)
        self.assertEqual(pair("192.0.2.11"), 401)

    def test_the_header_never_authorises_anything(self) -> None:
        handler = panel.ControlPanelHandler.__new__(panel.ControlPanelHandler)
        handler.client_address = ("192.0.2.50", 1)
        handler.headers = {"X-VesselStack-Client": "127.0.0.1", "Host": "127.0.0.1:8780"}
        self.assertEqual(handler.client_ip(), "192.0.2.50")
        self.assertFalse(handler.provider_edit_allowed({"BOAT_CHAT_PROVIDER": "openai"}))
        self.assertFalse(handler.backup_secure())


class ChatAccessTokenTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        panel.write_env(self.chat, {"BOAT_CHAT_ACCESS_TOKEN": "short-code"}, [])
        self.patch(panel, "clear_chat_overrides", lambda *args: None)
        self.patch(panel, "revoke_chat_devices", lambda notes=None: 0)

    def token(self):
        return panel.parse_env(self.chat)["BOAT_CHAT_ACCESS_TOKEN"]

    def test_a_new_short_token_is_refused_and_nothing_is_saved(self) -> None:
        for value in ("x" * 15, "  " + "x" * 15 + "  ", "   "):
            with self.assertRaises(panel.FieldErrors) as caught:
                panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": value, "BOAT_NAME": "Example"})
            self.assertIn("at least 16", caught.exception.fields["BOAT_CHAT_ACCESS_TOKEN"])
            self.assertEqual(self.token(), "short-code")
            self.assertNotIn("Example", self.vessel.read_text())

    def test_sixteen_characters_are_accepted(self) -> None:
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "y" * 16})
        self.assertEqual(self.token(), "y" * 16)

    def test_an_existing_short_token_does_not_block_other_settings(self) -> None:
        for extra in ({}, {"BOAT_CHAT_ACCESS_TOKEN": ""}, {"BOAT_CHAT_ACCESS_TOKEN": "short-code"}):
            panel.update_configuration({"BOAT_NAME": "Example", **extra})
            self.assertEqual(self.token(), "short-code")


class ConnectionLimitTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        self.patch(panel.ControlPanelHandler, "timeout", 1.0)
        self.patch(panel.ControlPanelHandler, "request_deadline", 2.0)
        # Closing a half-sent request at the end of a test can log a broken pipe.
        self.patch(panel.ControlPanelServer, "handle_error", lambda *args: None)

    def drip(self, opening: bytes):
        """A sender that stays inside the per-read timeout but never finishes its request."""
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(opening)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def send() -> None:
            while not stop.wait(0.2):
                try:
                    sock.sendall(b"a")
                except OSError:
                    return

        threading.Thread(target=send, daemon=True).start()
        return sock

    def health(self):
        try:
            return self.call("GET", "/health")[0]
        except (urllib.error.URLError, ConnectionError):
            return None

    def test_connections_beyond_the_cap_are_refused(self) -> None:
        self.serve(max_connections=2)
        for _ in range(2):
            self.drip(b"GET /health HTTP/1.1\r\nX-Slow: ")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            self.assertTrue(sock.recv(100).startswith(b"HTTP/1.1 503"))

    def test_slow_senders_cannot_hold_every_slot(self) -> None:
        self.serve(max_connections=3)
        head = f"POST /api/auth/login HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: http://127.0.0.1:{self.port}\r\n"
        openings = [b"GET /health HTTP/1.1\r\nX-Slow: ", b"GET /",
                    (head + "Content-Type: application/json\r\nContent-Length: 500\r\n\r\n").encode()]
        sockets = [self.drip(opening) for opening in openings]
        deadline = time.monotonic() + 6
        for sock in sockets:  # the server ends each one, although none ever stopped sending
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                while sock.recv(4096):
                    pass
            except ConnectionError:
                pass
        self.assertEqual(self.health(), 200)

    def test_a_slow_upload_inside_the_deadline_is_accepted(self) -> None:
        self.serve()
        body = json.dumps({"passphrase": "nothing is set here"}).encode()
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall((f"POST /api/auth/login HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: http://127.0.0.1:{self.port}"
                          f"\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode())
            for part in (body[:5], body[5:12], body[12:]):
                time.sleep(0.4)
                sock.sendall(part)
            self.assertIn(b" 409 ", sock.recv(200))

    def test_a_download_that_outlasts_the_read_deadline_completes(self) -> None:
        static = self.root / "static"
        static.mkdir()
        size = 8 * 1024 * 1024
        (static / "large.bin").write_bytes(b"x" * size)
        self.patch(panel, "STATIC_ROOT", static)
        self.patch(panel.ControlPanelHandler, "request_deadline", 0.3)
        self.patch(panel.ControlPanelHandler, "timeout", 5.0)
        self.serve()
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024)
            sock.settimeout(10)
            sock.connect(("127.0.0.1", self.port))
            sock.sendall(f"GET /large.bin HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode())
            time.sleep(1.0)
            received = bytearray()
            while chunk := sock.recv(65536):
                received += chunk
        self.assertEqual(len(received.partition(b"\r\n\r\n")[2]), size)


class StatusCacheTests(PanelCase):
    def setUp(self) -> None:
        super().setUp()
        panel.invalidate_status_caches()
        self.addCleanup(panel.invalidate_status_caches)
        self.calls = 0

        def components():
            self.calls += 1
            time.sleep(0.3)
            return [{"id": "grafana", "state": str(self.calls)}]

        self.patch(panel, "component_status", components)
        self.patch(panel, "backup_status", lambda vessel=None: {"state": "none"})
        self.patch(panel, "remote_status", lambda: None)
        self.serve()

    def status(self):
        status, body = self.call("GET", "/api/status", headers={"X-VesselStack-Token": TOKEN})
        self.assertEqual(status, 200, body)
        return body["components"][0]["state"]

    def test_concurrent_requests_share_one_computation_and_it_expires(self) -> None:
        seen: list[str] = []
        threads = [threading.Thread(target=lambda: seen.append(self.status())) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((seen, self.calls), (["1"] * 6, 1))
        with mock.patch.object(panel.STATUS_CACHE, "_entry", (panel.STATUS_CACHE._generation, 0.0, {})):
            self.assertEqual(self.status(), "2")
        self.assertTrue(2 <= panel.STATUS_CACHE.ttl <= 3)

    def test_the_cache_never_answers_an_unauthenticated_caller(self) -> None:
        self.status()
        self.assertEqual(self.call("GET", "/api/status")[0], 401)

    def test_operation_start_and_end_invalidate(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        store = panel.OperationStore()

        class Process:
            def __init__(self, *args, **kwargs):
                self.stdout = iter(())

            def wait(self):
                release.wait(5)
                return 0

        self.assertEqual(self.status(), "1")
        with mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel, "transient_unit_command", lambda step, *a: step), \
                mock.patch.object(panel.subprocess, "Popen", Process):
            store.start("test", ["true"])
            self.assertEqual(self.status(), "2")
            self.assertEqual(self.status(), "2")
            release.set()
            for _ in range(100):
                if store.public()["state"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(self.status(), "3")

    def test_a_result_worked_out_across_an_invalidation_is_not_kept(self) -> None:
        cache = panel.SingleFlightCache(60)

        def stale():
            cache.invalidate()
            return "before"

        self.assertEqual(cache.get(stale), "before")
        self.assertEqual(cache.get(lambda: "after"), "after")

    def test_a_failure_is_not_cached(self) -> None:
        cache = panel.SingleFlightCache(60)
        with self.assertRaises(ValueError):
            cache.get(mock.Mock(side_effect=ValueError("x")))
        self.assertEqual(cache.get(lambda: 1), 1)


def chat_payload(**changes):
    """A fictional clear answer from Boat Chat's /api/status."""
    payload = {"condition": "No reported issues", "attention": [], "warning_count": 0, "unavailable_count": 0,
               "freshness": "current", "age_seconds": 42.7, "reporting_count": 6,
               "cards": [{"value": "secret-card-value"}], "position": {"latitude": 1.5}}
    payload.update(changes)
    return {key: value for key, value in payload.items() if value is not ...}


def item(severity="warning", label="Bilge", reason="The bilge pump has been running."):
    return {"label": label, "value": "On", "severity": severity, "reason": reason, "prompt": "Why?"}


class BoatStatusMappingTests(unittest.TestCase):
    def state(self, **changes):
        return panel.boat_status.map_status(chat_payload(**changes))["state"]

    def test_each_state(self) -> None:
        self.assertEqual(self.state(), "clear")
        self.assertEqual(self.state(condition="Needs attention", attention=[item()]), "attention")
        self.assertEqual(self.state(attention=[item()]), "attention")
        self.assertEqual(self.state(condition="Status incomplete", attention=[item("unknown")]), "incomplete")
        self.assertEqual(self.state(condition="Nothing is being checked yet", reporting_count=0), "not_set_up")
        for payload in (None, [], "ok", {}, {"condition": "No reported issues"}, {"attention": []}):
            answer = panel.boat_status.map_status(payload)
            self.assertEqual((answer["state"], answer["unavailable_reason"]), ("unavailable", "invalid"), payload)

    def test_anything_missing_malformed_or_old_is_not_clear(self) -> None:
        for changes in (
                {"reporting_count": ...}, {"reporting_count": 0}, {"reporting_count": True}, {"reporting_count": "6"},
                {"reporting_count": -1}, {"age_seconds": ...}, {"age_seconds": None}, {"age_seconds": -5},
                {"age_seconds": 601}, {"age_seconds": float("nan")}, {"age_seconds": True}, {"freshness": "outdated"},
                {"freshness": ...}, {"warning_count": ...}, {"warning_count": 1}, {"warning_count": False},
                {"unavailable_count": 2}, {"condition": "All good"}, {"attention": [item("unknown")]},
                {"attention": [None]}, {"attention": [{}]}):
            self.assertNotIn(self.state(**changes), ("clear", "not_set_up"), changes)

    def test_items_are_limited_and_warnings_survive_the_cut(self) -> None:
        entries = [item("unknown", f"Tank {n}") for n in range(12)] + [item("alarm", "Smoke")]
        answer = panel.boat_status.map_status(chat_payload(attention=entries))
        self.assertEqual(len(answer["items"]), 10)
        self.assertEqual(answer["items"][0], {"label": "Smoke", "reason": "The bilge pump has been running.", "severity": "warning"})
        self.assertEqual(answer["state"], "attention")
        self.assertEqual(set(answer), {"state", "items", "reporting_count", "age_seconds", "unavailable_reason"})

    def test_notices_pass_through_and_sort_last_before_the_cut(self) -> None:
        entries = ([item("notice", "Maintenance")] + [item("unknown", f"Tank {n}") for n in range(9)]
                   + [item("warning", "Bilge")])
        answer = panel.boat_status.map_status(chat_payload(attention=entries))
        self.assertEqual([entry["severity"] for entry in answer["items"]], ["warning"] + ["unknown"] * 9)
        answer = panel.boat_status.map_status(chat_payload(attention=entries[:2] + entries[-1:]))
        self.assertEqual([entry["severity"] for entry in answer["items"]], ["warning", "unknown", "notice"])
        for severity, expected in ((None, "unknown"), (["notice"], "unknown"), ("alarm", "warning")):
            answer = panel.boat_status.map_status(chat_payload(attention=[item(severity)]))
            self.assertEqual(answer["items"][0]["severity"], expected, severity)
        answer = panel.boat_status.map_status(chat_payload(condition="Needs attention", attention=[item("notice")]))
        self.assertEqual(answer["state"], "attention")
        self.assertNotEqual(self.state(attention=[item("notice")]), "clear")

    def test_real_boat_chat_status_maps_to_each_panel_state(self) -> None:
        sys.path.insert(0, str(ROOT / "boat-chat"))
        self.addCleanup(sys.path.remove, str(ROOT / "boat-chat"))
        import status_model
        profile = {"engines": [], "battery_banks": [], "fuel_tanks": [], "primary_battery_bank": None}
        bilge = "binary_sensor.sample_bilge"
        states = {"sensor.boat_health_summary": "ok", "sensor.boat_watch_summary": "clear",
                  "sensor.engine_alarm_status": "all clear", "sensor.weather_risk_level": "low",
                  "binary_sensor.boat_ok": "on", "binary_sensor.shore_power_connected": "on"}

        def snapshot(age=5, bilge_state="off", overdue=0):
            ha = {key: {"state": value} for key, value in {**states, bilge: bilge_state}.items()}
            return {"cache": {"age_seconds": age}, "ha_states": ha, "bilge_entity": bilge,
                    "current_telemetry": {"values": {}, "timestamps": {}, "active_notifications": {}},
                    "maintenance": {"available": True, "overdue": overdue}}

        nothing = {"cache": {"age_seconds": 5}, "ha_states": {},
                   "source_availability": {"home_assistant_configured": False},
                   "current_telemetry": {"values": {}, "active_notifications": {}}}
        cases = (
            ("clear", snapshot(), "clear", []),
            ("warning", snapshot(bilge_state="on"), "attention", ["warning"]),
            ("overdue job only", snapshot(overdue=2), "attention", ["notice"]),
            ("unknown source", snapshot(bilge_state="unavailable"), "incomplete", ["unknown"]),
            ("nothing set up", nothing, "not_set_up", []),
        )
        for name, cached, state, severities in cases:
            with self.subTest(name):
                # A JSON round trip, as between the two services.
                payload = json.loads(json.dumps(status_model.normalize(cached, profile)))
                answer = panel.boat_status.map_status(payload)
                self.assertEqual((answer["state"], [entry["severity"] for entry in answer["items"]]), (state, severities))
        payload = json.loads(json.dumps(status_model.normalize(snapshot(age=3600, overdue=1), profile)))
        answer = panel.boat_status.map_status(payload)
        severities = [entry["severity"] for entry in answer["items"]]
        self.assertEqual((answer["state"], severities[-1], set(severities[:-1])), ("incomplete", "notice", {"unknown"}))

    def test_private_text_is_replaced(self) -> None:
        private = ["example-access-token-123", "Example Vessel", "XX0000"]
        for text in ("At 12.345678, -45.678901", "At 12° 34.5' N", "N 12 34.567", "heading 12.5 W", "MMSI 000000000",
                     "Target 000000000 is close", "vessels.urn:mrn:imo:mmsi:x", "Traceback (most recent call last)",
                     "[Errno 111] refused", "see http://192.0.2.1/x", "/opt/vesselstack/config", "Call sign ABC",
                     "38.71, -9.14", "12.345 -45.678", "lat 38.7 lon -9.1", "000 000 000", "000-000-000",
                     "Token example-access-token-123", "example vessel is dragging", "xx0000 calling", "", 7, None):
            for field in ("label", "reason"):
                answer = panel.boat_status.map_status(chat_payload(attention=[{**item(), field: text}]), private)
                expected = panel.boat_status.GENERIC_LABEL if field == "label" else panel.boat_status.GENERIC_REASON
                self.assertEqual(answer["items"][0][field], expected, (field, text))
        answer = panel.boat_status.map_status(chat_payload(attention=[
            item(label="Boat profile", reason="profile.json line 3 is wrong"),
            item(label="Fuel\n\x1b[31m", reason="Oil change overdue by 12.5 hours. " + "long " * 60)]))
        self.assertEqual(answer["items"][0]["reason"], "Finish or review your boat profile.")
        self.assertEqual(answer["items"][1]["label"], "Fuel [31m")
        self.assertTrue(answer["items"][1]["reason"].startswith("Oil change overdue by 12.5 hours."))
        self.assertEqual(len(answer["items"][1]["reason"]), 160)

    def test_the_mapping_matches_boat_chats_own_status_model(self) -> None:
        sys.path.insert(0, str(ROOT / "boat-chat"))
        self.addCleanup(sys.path.remove, str(ROOT / "boat-chat"))
        import data_age
        import status_model
        self.assertEqual(panel.boat_status.MAX_AGE_SECONDS, data_age.FRESH_SECONDS)
        self.assertEqual(panel.boat_status.NO_CHECKS_CONDITION, status_model.NO_CHECKS)
        source = (ROOT / "boat-chat" / "status_model.py").read_text()
        for condition in (panel.boat_status.CLEAR_CONDITION, panel.boat_status.ATTENTION_CONDITION):
            self.assertIn(f"'{condition}'", source)
        answer = panel.boat_status.map_status(status_model.normalize({}))
        self.assertIn(answer["state"], ("incomplete", "attention"))
        self.assertTrue(answer["items"])


class BoatStatusApiTests(PanelCase):
    CHAT_TOKEN = "example-boat-chat-token"

    def setUp(self) -> None:
        super().setUp()
        panel.invalidate_status_caches()
        self.addCleanup(panel.invalidate_status_caches)
        test = self
        self.requests: list[tuple[str, str | None]] = []
        self.reply = lambda handler: test.send(handler, 200, chat_payload())

        class Chat(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                test.requests.append((self.path, self.headers.get("X-Boat-Chat-Token")))
                try:
                    test.reply(self)
                except OSError:
                    pass

            def log_message(self, *args) -> None:
                pass

        self.chat_server = ThreadingHTTPServer(("127.0.0.1", 0), Chat)
        threading.Thread(target=self.chat_server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.chat_server.server_close)
        self.addCleanup(self.chat_server.shutdown)
        self.configure(self.chat_server.server_port)
        self.enabled = "enabled"
        self.patch(panel, "command_output", lambda command, timeout=8: (0, self.enabled))
        self.serve()

    def configure(self, port, host="0.0.0.0", token=CHAT_TOKEN):
        self.chat.write_text(f"BOAT_CHAT_HOST={host}\nBOAT_CHAT_PORT={port}\nBOAT_CHAT_ACCESS_TOKEN={token}\n")

    @staticmethod
    def send(handler, code, body, headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        handler.send_response(code)
        for name, value in headers:
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def fetch(self):
        panel.invalidate_status_caches()
        status, body = self.call("GET", "/api/boat-status", headers={"X-VesselStack-Token": TOKEN})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"state", "items", "reporting_count", "age_seconds", "checked_at", "unavailable_reason"})
        self.assertRegex(body["checked_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertNotIn(self.CHAT_TOKEN, json.dumps(body))
        return body

    def assert_unavailable(self, reason):
        body = self.fetch()
        self.assertEqual((body["state"], body["unavailable_reason"], body["items"]), ("unavailable", reason, []))

    def test_states_through_the_endpoint(self) -> None:
        body = self.fetch()
        self.assertEqual((body["state"], body["reporting_count"], body["age_seconds"], body["unavailable_reason"]),
                         ("clear", 6, 42, None))
        self.assertEqual(self.requests[-1], ("/api/status", self.CHAT_TOKEN))
        self.assertNotIn("secret-card-value", json.dumps(body))
        for payload, state in ((chat_payload(attention=[item()]), "attention"),
                               (chat_payload(reporting_count=...), "incomplete"),
                               (chat_payload(condition="Nothing is being checked yet"), "not_set_up")):
            self.reply = lambda handler, payload=payload: self.send(handler, 200, payload)
            self.assertEqual(self.fetch()["state"], state)

    def test_configured_identity_never_leaves(self) -> None:
        self.vessel.write_text(f"VESSELSTACK_DATA={self.data}\nBOAT_NAME=Example Vessel\nBOAT_CALLSIGN=XX0000\n")
        self.reply = lambda handler: self.send(handler, 200, chat_payload(attention=[
            item(label="Example Vessel", reason=f"XX0000 {TOKEN} {self.CHAT_TOKEN}")]))
        self.assertEqual(self.fetch()["items"],
                         [{"label": "Boat check", "reason": "Open Boat Chat for details.", "severity": "warning"}])

    def test_the_settings_page_token_wins_and_open_mode_sends_none(self) -> None:
        (self.data / "boat-chat" / "boat-chat.env").write_text("BOAT_CHAT_ACCESS_TOKEN=page-code\n")
        self.fetch()
        self.assertEqual(self.requests[-1][1], "page-code")
        (self.data / "boat-chat" / "boat-chat.env").write_text("BOAT_CHAT_ACCESS_TOKEN=\n")
        self.fetch()
        self.assertIsNone(self.requests[-1][1])

    def test_refused(self) -> None:
        for code in (401, 403):
            self.reply = lambda handler, code=code: self.send(handler, code, {"error": "secret detail"})
            self.assert_unavailable("refused")

    def test_invalid(self) -> None:
        for code, body in ((500, {"error": "secret detail"}), (200, b"not json"), (200, [1]), (200, b"\xff"),
                           (200, b"[" * 100000), (200, b" " * (panel.boat_status.MAX_BYTES + 1))):
            self.reply = lambda handler, code=code, body=body: self.send(handler, code, body)
            self.assert_unavailable("invalid")
        self.configure(self.chat_server.server_port, token="t\u20acken-that-cannot-be-sent")
        self.assert_unavailable("invalid")

    def test_redirects_are_not_followed(self) -> None:
        self.reply = lambda handler: self.send(handler, 302, b"", [("Location", "/elsewhere")])
        self.assert_unavailable("invalid")
        self.assertEqual([path for path, _ in self.requests], ["/api/status"])

    def test_unreachable_and_disabled(self) -> None:
        self.reply = lambda handler: self.send(handler, 503, b"")
        self.assert_unavailable("unreachable")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.configure(port)
        self.assert_unavailable("unreachable")
        for self.enabled in ("disabled", "masked"):
            self.assert_unavailable("disabled")

    def test_a_lan_only_boat_chat_is_never_contacted(self) -> None:
        self.configure(self.chat_server.server_port, host="192.0.2.5")
        self.assert_unavailable("unreachable")
        self.assertEqual(self.requests, [])

    def test_timeout_bounds_the_whole_exchange(self) -> None:
        self.assertEqual(panel.boat_status.TIMEOUT_SECONDS, 3.0)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip(handler, head):
            handler.wfile.write(head)
            while not stop.wait(0.1):
                handler.wfile.write(b"a")

        real = panel.boat_status.fetch
        self.patch(panel.boat_status, "fetch", lambda host, port, token: real(host, port, token, timeout=0.6))
        for head in (b"", b"HTTP/1.0 200 OK\r\nX-Slow: ", b"HTTP/1.0 200 OK\r\n\r\n{"):
            self.reply = (lambda handler: stop.wait(5)) if not head else (lambda handler, head=head: drip(handler, head))
            started = time.monotonic()
            self.assert_unavailable("timeout")
            self.assertLess(time.monotonic() - started, 3)

    def test_same_checks_as_other_authenticated_reads(self) -> None:
        self.assertEqual(self.call("GET", "/api/boat-status")[0], 401)
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(f"GET /api/boat-status HTTP/1.1\r\nHost: evil.example\r\nX-VesselStack-Token: {TOKEN}\r\n\r\n".encode())
            reply = b""
            while chunk := sock.recv(4096):
                reply += chunk
            self.assertIn(b" 421 ", reply)
        self.assertEqual(self.requests, [])

    def test_answers_are_cached_briefly_and_status_does_not_call_boat_chat(self) -> None:
        for _ in range(3):
            self.call("GET", "/api/boat-status", headers={"X-VesselStack-Token": TOKEN})
        self.assertEqual(len(self.requests), 1)
        with mock.patch.object(panel, "component_status", return_value=[]), \
                mock.patch.object(panel, "backup_status", return_value={}), mock.patch.object(panel, "remote_status", return_value=None):
            self.assertEqual(self.call("GET", "/api/status", headers={"X-VesselStack-Token": TOKEN})[0], 200)
        self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
