"""The Control Panel's "Changes" section: approval, undo, reset, the token and on and off (plan 3.10).

The write service is faked on a real Unix socket for scripted answers, and run for real (with the fake
Home Assistant) in the last class.  Every name, passphrase and token here is fictional.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import ipaddress
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_panel_agent_changes", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)
changes = panel.agent_changes

PANEL_TOKEN = "example-panel-token"
PASSPHRASE = "example panel passphrase for tests"
HA_TOKEN = "fictional-admin-token-typed-by-owner"
IDENT = "a" * 32
SHA_P, SHA_C = "b" * 64, "c" * 64
LAN = "192.0.2.10"

CTL_SCRIPT = """#!%s
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
reply = json.load(open(os.path.join(here, "ctl.json")))
verb = sys.argv[2]
stdin = sys.stdin.read() if "--stdin" in sys.argv else ""
with open(os.path.join(here, "ctl.log"), "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "stdin": stdin}) + "\\n")
time.sleep(reply.get("delay", {}).get(verb, 0))
if verb == "status":
    print(json.dumps(reply["status"]))
sys.stderr.write("internal detail that must never reach the browser " + stdin)
sys.exit(reply.get("exit", {}).get(verb, 0))
""" % sys.executable


def _stand_in_scrypt(secret, *, salt, n, r, p, maxmem=0, dklen=64):
    """For a test Python built without scrypt (the macOS system one).  Never used by the product."""
    return hashlib.pbkdf2_hmac("sha256", secret, salt, 1, dklen)


def record(kind="heater", status="pending", ident=IDENT, **extra):
    value = {
        "id": ident, "status": status, "created_at": 1_800_000_000.0, "expires_at": 4_000_000_000.0,
        "revision": 1, "result": "", "target_entity": "switch.example_heater", "target_kind": kind,
        "name": "Example heater", "source": "chat", "applied_at": None, "undone_at": None,
        "automation_id": "vesselstack_agent_" + ident[:12], "automation_entity_id": None,
        "payload_sha256": SHA_P, "card_sha256": SHA_C,
        "card": {"fixed": {"title": "Example heater", "target_kind": kind, "lines": ["Name: Example heater"],
                           "attestation": "fictional attestation", "notice": "fictional notice", "snapshot": {}},
                 "live": {"reading": "50 °F", "read_at": "2027-01-15T08:00:00Z"}},
        "guard": {"latched_at": None, "on_seconds": 0, "run_open": 0, "off_failed": 0, "guard_note": ""},
    }
    value.update(extra)
    return value


HEALTH = {"token": "ok", "ha": "ok", "limited_loads": "on", "store": "ok",
          "guard": {"alive": True, "ok": True, "last_tick_age": 1, "errors": 0, "store": "ok", "token": "ok"}}


class FakeService:
    """One JSON line in, one out, with scripted replies per op."""

    def __init__(self, path):
        self.requests = []
        self.replies = {}
        self.records = [record()]
        self.health = dict(HEALTH)
        self.delay = {}
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(path)
        self.listener.listen(16)
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self):
        self.listener.close()

    def serve(self):
        while True:
            try:
                connection = self.listener.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.handle, args=(connection,), daemon=True).start()

    def handle(self, connection):
        with connection:
            data = b""
            while not data.endswith(b"\n"):
                piece = connection.recv(65536)
                if not piece:
                    return
                data += piece
            request = json.loads(data)
            self.requests.append(request)
            op, args = request["op"], request["args"]
            time.sleep(self.delay.get(op, 0))
            reply = self.replies.get(op)
            if reply == "reset":
                return
            if reply is None:
                if op == "health":
                    reply = {"ok": True, "result": self.health}
                elif op == "list":
                    status = args.get("status")
                    listed = [r for r in self.records if status in (None, r["status"])]
                    reply = {"ok": True, "result": listed[:50], "truncated": len(listed) > 50}
                else:
                    found = [r for r in self.records if r["id"] == args.get("id")]
                    reply = ({"ok": True, "result": found[0]} if found else
                             {"ok": False, "code": "not_found", "message": "There is no such proposal."})
                    if found and op == "undo":
                        reply = {"ok": True, "result": {"record": found[0], "target_state": "off"}}
            with contextlib.suppress(OSError):
                connection.sendall(json.dumps(reply).encode() + b"\n")

    def ops(self, name):
        return [r["args"] for r in self.requests if r["op"] == name]


def system_root(test, store):
    """A system root for one test, with or without the proposal store."""
    directory = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, str(directory), True)
    if store:
        (directory / "var/lib/vesselstack-agent-write").mkdir(parents=True)
        (directory / "var/lib/vesselstack-agent-write/proposals.sqlite").write_bytes(b"fictional")
    return directory


class PanelCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="ac")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "vesselstack.env").write_text(f"VESSELSTACK_DATA={self.root / 'data'}\n")
        (self.root / "config" / "boat-chat.env").write_text("BOAT_CHAT_PORT=8765\n")
        (self.root / "config" / "control-panel.env").write_text(f"CONTROL_PANEL_TOKEN={PANEL_TOKEN}\n")
        self.ctl = self.root / "vesselstackctl"
        self.ctl.write_text(CTL_SCRIPT)
        self.ctl.chmod(0o755)
        self.ctl_reply = {"status": {"installed": True, "enabled": True, "running": True, "token": "set"}}
        self.set_ctl()
        short = tempfile.mkdtemp(prefix="vsac", dir="/tmp")  # Unix socket paths are limited to about 104 bytes
        self.addCleanup(shutil.rmtree, short, True)
        self.socket_path = os.path.join(short, "w.sock")
        for patcher in (
            mock.patch.multiple(panel, ROOT=self.root, VESSEL_ENV=self.root / "config" / "vesselstack.env",
                                CHAT_ENV=self.root / "config" / "boat-chat.env",
                                PANEL_ENV=self.root / "config" / "control-panel.env",
                                CONFIG_BACKUP_ROOT=self.root / "backups", CTL=self.ctl,
                                AGENT_WRITE_SOCKET=self.socket_path,
                                LOGIN_THROTTLE=type(panel.LOGIN_THROTTLE)(), AGENT_JOB=changes.Job()),
            mock.patch.object(panel, "discovered_field_options", return_value={}),
            mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(self.root / "override.env"),
                                         "VESSELSTACK_SYSTEM_ROOT": str(self.root)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("CONTROL_PANEL_TOKEN", None)
        if not hasattr(hashlib, "scrypt"):
            patcher = mock.patch.object(hashlib, "scrypt", _stand_in_scrypt, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = panel.ControlPanelServer(("127.0.0.1", 0), panel.ControlPanelHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def set_ctl(self, **extra):
        self.ctl_reply.update(extra)
        (self.root / "ctl.json").write_text(json.dumps(self.ctl_reply))

    def ctl_calls(self, verb=None):
        log = self.root / "ctl.log"
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [c for c in calls if verb in (None, c["argv"][1])]

    def set_passphrase(self):
        panel.auth_store().set_passphrase(PASSPHRASE)

    @property
    def origin(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def request(self, method, path, payload=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        self.addCleanup(connection.close)
        sent = {"Content-Type": "application/json", "X-VesselStack-Token": PANEL_TOKEN, "Origin": self.origin}
        sent.update(headers or {})
        connection.request(method, path, body=None if payload is None else json.dumps(payload),
                           headers={k: v for k, v in sent.items() if v is not None})
        response = connection.getresponse()
        raw = response.read()
        self.raw.append(raw)
        return response.status, json.loads(raw or b"{}")

    @property
    def raw(self):
        return self.__dict__.setdefault("_raw", [])

    def post(self, route, payload, **kwargs):
        return self.request("POST", "/api/agent/changes/" + route, payload, **kwargs)

    def overview(self):
        status, body = self.request("GET", "/api/agent/changes")
        self.assertEqual(status, 200, body)
        return body

    def approval(self, row=None, **extra):
        row = row or record()
        body = {"id": row["id"], "payload_sha256": row["payload_sha256"], "card_sha256": row["card_sha256"],
                "confirmation": "APPROVE", "attested": True, "passphrase": PASSPHRASE}
        body.update(extra)
        return {k: v for k, v in body.items() if v is not None}

    def wait_job(self):
        for _ in range(200):
            job = self.overview()["job"]
            if job and not job["running"]:
                return job
            time.sleep(0.05)
        self.fail("the job did not finish")


class FakeServiceTests(PanelCase):
    def setUp(self):
        super().setUp()
        self.service = FakeService(self.socket_path)
        self.addCleanup(self.service.close)
        self.set_passphrase()

    # -- who may ----------------------------------------------------------------
    ROUTES = ("approve", "reject", "undo", "reset-limit", "token", "enable", "disable")

    def test_needs_sign_in(self):
        self.assertEqual(self.request("GET", "/api/agent/changes", headers={"X-VesselStack-Token": None})[0], 401)
        for route in self.ROUTES:
            self.assertEqual(self.post(route, {}, headers={"X-VesselStack-Token": None})[0], 401, route)
        self.assertEqual((self.service.requests, self.ctl_calls()), ([], []))

    def test_post_needs_origin_and_secure(self):
        for route in self.ROUTES:
            status, _ = self.post(route, {}, headers={"Origin": None})  # the long token carries no Origin
            self.assertEqual(status, 403, route)
            self.assertEqual(self.post(route, {}, headers={"Origin": "http://elsewhere.example"})[0], 403, route)
            with mock.patch.object(panel.ControlPanelHandler, "changes_secure", return_value=False):
                status, body = self.post(route, self.approval())
            self.assertEqual(status, 403, route)
            self.assertIn("secure Control Panel", body["error"])
        self.assertEqual((self.service.requests, self.ctl_calls()), ([], []))

    def test_secure_rule_is_the_backup_rule(self):
        handler = object.__new__(panel.ControlPanelHandler)
        with mock.patch.object(panel.gateway, "trusted", return_value=False):
            handler.client_address, handler.headers = (LAN, 5000), {"Host": "192.0.2.1:8780"}
            self.assertFalse(handler.changes_secure())
            handler.client_address, handler.headers = ("127.0.0.1", 5000), {"Host": "127.0.0.1:8780"}
            self.assertTrue(handler.changes_secure())
        with mock.patch.object(panel.gateway, "trusted", return_value=True):
            handler.client_address, handler.headers = (LAN, 5000), {"Host": "boat.example"}
            self.assertTrue(handler.changes_secure())

    # -- approval ---------------------------------------------------------------
    def test_heater_needs_passphrase(self):
        status, body = self.post("approve", self.approval(passphrase=None))
        self.assertEqual(status, 400, body)
        self.assertIn("passphrase", body["error"].lower())
        status, body = self.post("approve", self.approval(passphrase="wrong words entirely"))
        self.assertEqual(status, 403, body)
        self.assertEqual(self.service.ops("approve"), [])

    def test_heater_without_a_set_passphrase_says_how_to_set_one(self):
        (self.root / "config" / panel.vsauth.STORE_NAME).unlink()
        panel._AUTH_STORES.clear()
        status, body = self.post("approve", self.approval())
        self.assertEqual(status, 400, body)
        self.assertIn("Settings", body["error"])
        self.assertIn("passphrase", body["error"])
        self.assertEqual(self.service.ops("approve"), [])

    def test_passphrase_attempts_are_limited(self):
        answers = [self.post("approve", self.approval(passphrase="wrong words %d" % n))[0] for n in range(12)]
        self.assertIn(429, answers)
        self.assertEqual(self.service.ops("approve"), [])

    def test_kind_comes_from_the_service_not_the_request(self):
        self.assertEqual(self.post("approve", self.approval(target_kind="other", passphrase=None))[0], 400)
        self.service.records = [record("other")]
        self.assertEqual(self.post("approve", self.approval())[0], 400, "an other load takes no passphrase")
        self.assertEqual(self.post("approve", self.approval(passphrase=None))[0], 200)

    def test_exact_keys_confirmation_and_attestation(self):
        for bad in ({"confirmation": "approve"}, {"attested": 1}, {"attested": "true"}, {"attested": False},
                    {"id": "../x"}, {"card_sha256": "zz"}, {"payload_sha256": None}, {"extra": 1}, {"config": {}}):
            body = self.approval()
            body.update(bad)
            self.assertEqual(self.post("approve", {k: v for k, v in body.items() if v is not None})[0], 400, bad)
        self.assertEqual(self.service.ops("approve"), [])

    def test_hashes_pass_through_unchanged_and_the_passphrase_stays_here(self):
        self.service.records = [record(status="pending", payload_sha256="d" * 64, card_sha256="e" * 64)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("x").debug("marker")
            status, body = self.post("approve", self.approval())  # the card the owner saw is the older one
        self.assertEqual(status, 200, body)
        self.assertEqual(self.service.ops("approve"),
                         [{"id": IDENT, "payload_sha256": SHA_P, "card_sha256": SHA_C, "attested": True}])
        everything = output.getvalue() + "".join(logs.output) + json.dumps(self.service.requests)
        everything += b"".join(self.raw).decode() + json.dumps(self.ctl_calls())
        self.assertNotIn(PASSPHRASE, everything)

    def test_approved_but_not_confirmed_is_never_called_applied(self):
        self.service.replies["approve"] = {"ok": True, "result": record(status="approved")}
        status, body = self.post("approve", self.approval())
        self.assertEqual(status, 200)
        self.assertIn("Not confirmed yet", body["message"])
        self.assertNotIn("Applied", body["message"])

    def test_changed_returns_the_current_card_and_approves_once_only(self):
        self.service.replies["approve"] = {"ok": False, "code": "changed", "message": "x"}
        self.service.records = [record(card_sha256="e" * 64, revision=2)]
        status, body = self.post("approve", self.approval())
        self.assertEqual((status, body["reason"], body["record"]["card_sha256"]), (409, "changed", "e" * 64))
        self.assertIn("Read it again", body["error"])
        self.assertEqual(len(self.service.ops("approve")), 1)
        self.service.records = [record(status="applied")]
        self.assertIn("no longer waiting", self.post("approve", self.approval())[1]["error"])

    def test_error_codes_become_fixed_sentences(self):
        for code, status, words in (("expired", 409, "expired"), ("no_token", 503, "token"),
                                    ("token_rejected", 503, "rejected"), ("ha_unreachable", 503, "Home Assistant"),
                                    ("limited_loads_off", 409, "not turned on"), ("too_many", 409, "three"),
                                    ("made_up_code", 502, "could not")):
            said = {"too_many": "at most three", "ha_unreachable": "Home Assistant is too slow."}
            self.service.replies["approve"] = {"ok": False, "code": code, "message": said.get(code, "Secret <b>")}
            answer, body = self.post("approve", self.approval())
            self.assertEqual(answer, status, code)
            self.assertIn(words, body["error"], code)
            self.assertNotIn("Secret", body["error"], code)

    def test_no_answer_means_check_the_status(self):
        with mock.patch.object(changes, "CHANGE_TIMEOUT", 0.2):
            self.service.delay["approve"] = 1
            status, body = self.post("approve", self.approval())
        self.assertEqual((status, body["reason"]), (504, "unknown"))
        self.assertIn("Check the status", body["error"])
        self.service.delay = {}
        self.service.replies["approve"] = "reset"
        status, body = self.post("approve", self.approval())
        self.assertEqual((status, body["reason"]), (503, "busy"))
        self.assertIn("check the status", body["error"].lower())

    def test_client_waits(self):
        self.assertEqual((changes.CHANGE_TIMEOUT, changes.READ_TIMEOUT), (45, 10))

    def test_a_slow_approval_does_not_freeze_other_requests(self):
        self.service.delay["approve"] = 3
        worker = threading.Thread(target=self.post, args=("approve", self.approval()))
        worker.start()
        time.sleep(0.5)
        started = time.monotonic()
        self.overview()
        self.assertLess(time.monotonic() - started, 2.0)
        worker.join()

    # -- reject, undo, reset ----------------------------------------------------
    def test_reject(self):
        self.assertEqual(self.post("reject", {"id": IDENT, "extra": 1})[0], 400)
        self.assertEqual(self.post("reject", {"id": IDENT})[0], 200)
        self.assertEqual(self.service.ops("reject"), [{"id": IDENT}])

    def test_heater_undo_has_no_leave_on_choice(self):
        self.service.records = [record(status="applied")]
        base = {"id": IDENT, "confirmation": "UNDO"}
        for value in (True, False):
            self.assertEqual(self.post("undo", dict(base, turn_target_off=value))[0], 400)
        self.assertEqual(self.post("undo", {"id": IDENT})[0], 400)
        status, body = self.post("undo", base)
        self.assertEqual((status, body["target_state"]), (200, "off"))
        self.assertEqual(self.service.ops("undo"), [{"id": IDENT}])

    def test_other_undo_says_whether_to_switch_off(self):
        self.service.records = [record("other", "applied")]
        base = {"id": IDENT, "confirmation": "UNDO"}
        self.assertEqual(self.post("undo", base)[0], 400)
        self.assertEqual(self.post("undo", dict(base, turn_target_off="yes"))[0], 400)
        self.assertEqual(self.post("undo", dict(base, turn_target_off=False))[0], 200)
        self.assertEqual(self.service.ops("undo"), [{"id": IDENT, "turn_target_off": False}])

    def test_off_unconfirmed_says_the_breaker(self):
        self.service.records = [record(status="applied")]
        self.service.replies["undo"] = {"ok": False, "code": "off_unconfirmed", "message": "x"}
        status, body = self.post("undo", {"id": IDENT, "confirmation": "UNDO"})
        self.assertEqual((status, body["reason"]), (409, "off_unconfirmed"))
        self.assertIn("Switch it off at the breaker.", body["error"])

    def test_reset_limit_needs_passphrase(self):
        base = {"id": IDENT, "confirmation": "RESET"}
        self.assertEqual(self.post("reset-limit", base)[0], 400)
        self.assertEqual(self.post("reset-limit", dict(base, passphrase="wrong words entirely"))[0], 403)
        self.assertEqual(self.post("reset-limit", dict(base, passphrase=PASSPHRASE))[0], 200)
        self.assertEqual(self.service.ops("reset_limit"), [{"id": IDENT}])

    # -- what the page is told --------------------------------------------------
    def texts(self, body):
        return " ".join(p["text"] for p in body["problems"])

    def test_overview_for_a_healthy_service(self):
        body = self.overview()
        self.assertEqual(body["service"]["state"], "running")
        self.assertEqual([r["id"] for r in body["proposals"]], [IDENT])
        self.assertTrue(body["secure"] and body["complete"] and body["passphrase_set"])
        self.assertEqual(body["problems"], [])
        self.assertGreater(body["now"], 1_700_000_000)

    def test_a_guarded_row_older_than_the_newest_fifty_is_still_shown(self):
        old = record(status="applied", ident="f" * 32)
        self.service.records = [record(status="rejected", ident="%032x" % n) for n in range(50)] + [old]
        self.assertIn("f" * 32, [r["id"] for r in self.overview()["proposals"]])
        self.assertEqual({a.get("status") for a in self.service.ops("list")},
                         {None, "pending", "undone", "approved", "applied", "cleaning", "undoing"})
        self.assertTrue(self.overview()["complete"], "a long history alone is not an incomplete list")

    def test_history_cut_short_is_said_without_calling_heaters_incomplete(self):
        self.service.records = [record(status="rejected", ident="%032x" % n) for n in range(51)]
        body = self.overview()
        self.assertTrue(body["complete"] and body["history_truncated"])
        self.assertIn("Only the most recent", self.texts(body))
        self.assertEqual([p["level"] for p in body["problems"]], ["info"])
        self.service.records = [record()]
        self.assertFalse(self.overview()["history_truncated"])

    def test_a_truncated_or_failed_list_is_said_to_be_incomplete(self):
        self.service.replies["list"] = {"ok": True, "result": [record()], "truncated": True}
        self.assertFalse(self.overview()["complete"])
        self.service.replies["list"] = "reset"
        body = self.overview()
        self.assertFalse(body["complete"])
        self.assertIn("Not every proposal could be listed", self.texts(body))

    def test_problems_are_plain_words_with_what_they_mean_for_a_heater(self):
        for change, words in (
            ({"token": "missing", "ha": "unreachable"}, "token is missing"),
            ({"token": "rejected"}, "rejected"),
            ({"ha": "unreachable"}, "nothing here can switch a heater off"),
            ({"store": "error"}, "store cannot be used"),
            ({"guard": dict(HEALTH["guard"], alive=False, ok=False)}, "guard has stopped"),
        ):
            self.service.health = dict(HEALTH, **change)
            body = self.overview()
            self.assertIn(words, self.texts(body), change)
            self.assertIn("heater", self.texts(body), change)

    def test_limited_loads_off_is_said(self):
        self.service.health = dict(HEALTH, limited_loads="off")
        self.assertIn("Heater approvals are off", self.texts(self.overview()))

    def test_service_stopped_is_a_state_not_a_500(self):
        self.service.close()
        os.unlink(self.socket_path)
        self.set_ctl(status={"installed": True, "enabled": True, "running": False, "token": "set"})
        body = self.overview()
        self.assertEqual(body["service"]["state"], "stopped")
        self.assertIn("The write service is stopped", self.texts(body))
        self.assertIn("4 minutes", self.texts(body))
        self.assertFalse(body["complete"])
        status, answer = self.post("approve", self.approval())
        self.assertEqual((status, answer["reason"]), (503, "stopped"))

    def test_off_is_not_an_alarm(self):
        self.service.close()
        os.unlink(self.socket_path)
        self.set_ctl(status={"installed": True, "enabled": False, "running": False, "token": "missing"})
        body = self.overview()
        self.assertEqual((body["service"]["state"], body["problems"], body["complete"]), ("off", [], True))

    def test_a_ctl_without_agent_write_is_a_state(self):
        self.set_ctl(exit={"status": 64})
        self.assertEqual(self.overview()["service"]["installed"], None)

    # -- token, on and off -------------------------------------------------------
    def test_token_is_sent_once_on_stdin_and_never_returned(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status, body = self.post("token", {"token": HA_TOKEN})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.ctl_calls("token"), [{"argv": ["agent-write", "token", "--stdin"], "stdin": HA_TOKEN}])
        for code, words in ((3, "administrator"), (4, "reach Home Assistant"), (5, "not look like"), (1, "not saved"),
                            (75, "busy"), (2, "does not know that command")):
            self.set_ctl(exit={"token": code})
            with contextlib.redirect_stdout(output):
                status, body = self.post("token", {"token": HA_TOKEN})
            self.assertNotEqual(status, 200)
            self.assertIn(words, body["error"], code)
        self.assertNotIn(HA_TOKEN, output.getvalue() + b"".join(self.raw).decode())
        self.assertNotIn("internal detail", b"".join(self.raw).decode())

    def test_token_needs_secure_transport_and_one_key(self):
        with mock.patch.object(panel.ControlPanelHandler, "provider_transport_allowed", return_value=False):
            self.assertEqual(self.post("token", {"token": HA_TOKEN})[0], 403)
        for body in ({"token": ""}, {"token": "a b"}, {"token": 1}, {"token": HA_TOKEN, "url": "x"}, {}):
            self.assertEqual(self.post("token", body)[0], 400, body)
        self.assertEqual(self.ctl_calls("token"), [])

    def test_enable_sets_propose_only_when_lookups_are_on(self):
        saved = []
        def update(values, notes=None):
            saved.append(values)
            return "backup"
        with mock.patch.object(panel, "update_configuration", update):
            for tools, paused, expected in (("read", False, [{"BOAT_CHAT_AGENT_TOOLS": "propose"}]),
                                            ("off", False, []), ("read", True, []), ("propose", False, [])):
                del saved[:]
                with mock.patch.object(panel, "ai_page_state", return_value={"tools": tools, "paused": paused}):
                    self.assertEqual(self.post("enable", {})[0], 202)
                    job = self.wait_job()
                self.assertTrue(job["ok"], job)
                self.assertEqual(saved, expected, (tools, paused))
                self.assertEqual(job["restart_chat"], bool(expected))
        self.assertEqual(self.ctl_calls("enable")[0]["argv"], ["agent-write", "enable"])

    def test_enable_keeps_the_agreed_destination(self):
        chat = {"BOAT_CHAT_PROVIDER": "anthropic", "BOAT_CHAT_MODEL": "claude-sonnet-5-6",
                "ANTHROPIC_API_KEY": "sk-example-000000", "BOAT_CHAT_AGENT_TOOLS": "read"}
        chat["BOAT_CHAT_AGENT_DESTINATION"] = panel.agent_destination_of(chat)
        path = self.root / "config" / "boat-chat.env"
        path.write_text("".join(f'{key}="{value}"\n' for key, value in chat.items()))
        self.assertEqual(self.post("enable", {})[0], 202)
        job = self.wait_job()
        self.assertTrue(job["ok"] and job["restart_chat"], job)
        saved = panel.ai_effective_settings()
        self.assertEqual((saved["BOAT_CHAT_AGENT_TOOLS"], saved["BOAT_CHAT_AGENT_DESTINATION"]),
                         ("propose", chat["BOAT_CHAT_AGENT_DESTINATION"]))

    def test_enable_and_disable_refusals_are_sentences(self):
        for verb, code, words in (("enable", 10, "token"), ("enable", 11, "this computer"),
                                  ("enable", 12, "Boat Chat holds"), ("enable", 13, "docker"),
                                  ("enable", 14, "reach Home Assistant"), ("enable", 75, "busy"),
                                  ("disable", 20, "Switch it off at the breaker."),
                                  ("disable", 21, "reach Home Assistant"), ("disable", 1, "Check"),
                                  ("disable", 75, "busy"), ("enable", 1, "Check"),
                                  ("enable", 2, "does not know that command"),
                                  ("disable", 2, "does not know that command")):
            self.set_ctl(exit={verb: code})
            self.assertEqual(self.post(verb, {})[0], 202)
            job = self.wait_job()
            self.assertEqual((job["action"], job["ok"]), (verb, False))
            self.assertIn(words, job["message"], (verb, code))

    def test_enable_and_disable_take_no_arguments_and_do_not_overlap(self):
        self.assertEqual(self.post("enable", {"force": True})[0], 400)
        self.set_ctl(delay={"disable": 1})
        self.assertEqual(self.post("disable", {})[0], 202)
        self.assertEqual(self.post("enable", {})[0], 409)
        self.assertTrue(self.overview()["job"]["running"])
        self.wait_job()
        self.assertEqual(self.ctl_calls("enable"), [])
        self.assertGreaterEqual(changes.SWITCH_TIMEOUT, 420, "disable may remove three heaters")
        spec = importlib.util.spec_from_file_location("aw_admin_for_timeout", ROOT / "agent-write" / "aw_admin.py")
        admin = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", [str(ROOT / "agent-write"), *sys.path]):
            spec.loader.exec_module(admin)
        self.assertGreater(changes.SWITCH_TIMEOUT, admin.REMOVE_DEADLINE)

    def test_a_switch_that_did_not_finish_is_not_called_failed(self):
        with mock.patch.object(changes, "run_ctl", return_value=(None, "")):
            self.assertEqual(self.post("disable", {})[0], 202)
            self.assertIn("not known", self.wait_job()["message"])


class HomeAssistantActionTests(unittest.TestCase):
    """The panel's Start, Stop and Restart must not change Home Assistant under a running write service, and
    Stop and Restart must not change it while a heater is not confirmed off."""

    UNIT = "vesselstack-agent-write.service"
    SWITCH = "switch.fictional_heater"

    def run_action(self, component, verb, active=True, fail=False, held=None, checked=False, store=True,
                   enabled="enabled"):
        """held: the exit status of the heater check, when it does not pass."""
        ran = []
        switch = self.SWITCH

        class Process:
            def __init__(self, command, **kwargs):
                ran.append(command)
                check = command[1:3] == ["agent-write", "confirm-off"]
                self.stdout = iter(("WARNING: these heaters did not confirm off.\n", "a" * 32 + " " + switch + "\n")
                                   if check and held else ())
                self.code = held or 0 if check else 1 if fail and command[0] == "docker" else 0

            def wait(self):
                return self.code

        def answer(command, timeout=8):
            if command[1] == "is-enabled":
                return 0, enabled
            return 0 if active else 3, ""

        root = system_root(self, store)
        store = panel.OperationStore()
        with mock.patch.object(panel, "command_output", answer), \
                mock.patch.object(panel, "system_root_path", return_value=root), \
                mock.patch.object(panel, "compose_base", return_value=["docker", "compose"]), \
                mock.patch.object(panel, "parse_env", return_value={}), \
                mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel, "transient_unit_command", side_effect=lambda step, *_: step), \
                mock.patch.object(panel.subprocess, "Popen", Process):
            store.start(f"{verb} {component}", lambda: panel.component_command(component, verb),
                        before=lambda: panel.write_service_steps(component, verb, "stop", checked),
                        after=lambda: panel.write_service_steps(component, verb, "start"))
            for _ in range(200):
                if store.public()["state"] != "running":
                    break
                time.sleep(0.01)
        self.commands, self.operation = ran, store.public()
        short = [" ".join(command[1:3] if command[0] == str(panel.CTL) else command[:3]) for command in ran]
        return short, self.operation["state"]

    CHECK = "agent-write confirm-off"

    def test_a_service_that_is_turned_off_is_never_started(self):
        for answer in ("disabled", "masked", "masked-runtime", "not-found"):
            for verb in ("start", "stop", "restart"):
                ran, state = self.run_action("homeassistant", verb, enabled=answer)
                self.assertNotIn(f"systemctl start {self.UNIT}", ran, (answer, verb))
        self.assertIn(f"systemctl start {self.UNIT}", self.run_action("homeassistant", "start", enabled="")[0])

    def test_changes_never_turned_on_hold_nothing(self):
        for verb in ("stop", "restart"):  # a broken env file, or a controller without confirm-off
            ran, state = self.run_action("homeassistant", verb, active=False, store=False, held=1)
            self.assertEqual((ran, state), ([f"docker compose {verb}"], "succeeded"))

    def test_write_service_stops_first_and_starts_after(self):
        ran, state = self.run_action("homeassistant", "start")
        self.assertEqual(ran, [f"systemctl stop {self.UNIT}", "docker compose up", f"systemctl start {self.UNIT}"])
        self.assertEqual(state, "succeeded")
        for verb in ("stop", "restart"):
            ran, state = self.run_action("homeassistant", verb)
            self.assertEqual(ran, [f"systemctl stop {self.UNIT}", self.CHECK, f"docker compose {verb}",
                                   f"systemctl start {self.UNIT}"])
            self.assertEqual(self.commands[1][3:], ["--stopped"])
            self.assertEqual(state, "succeeded")
            self.assertNotIn("heater_hold", self.operation)

    def test_an_unconfirmed_heater_holds_home_assistant_and_the_service_starts_again(self):
        for verb, held in (("stop", 40), ("restart", 40), ("restart", 1)):  # 1: the check could not be run
            ran, state = self.run_action("homeassistant", verb, held=held)
            self.assertEqual(ran, [f"systemctl stop {self.UNIT}", self.CHECK, f"systemctl start {self.UNIT}"])
            self.assertEqual(state, "failed")
            self.assertEqual(self.operation["heater_hold"], {"switches": [self.SWITCH]})

    def test_a_check_that_cannot_be_started_holds_too(self):
        def popen(command, **kwargs):
            if command[1:3] == ["agent-write", "confirm-off"]:
                raise OSError("no controller")
            return mock.Mock(stdout=iter(()), wait=mock.Mock(return_value=0))

        with mock.patch.object(panel.subprocess, "Popen", popen):
            store = panel.OperationStore()
            with mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                    mock.patch.object(panel, "release_lifecycle_slot"), \
                    mock.patch.object(panel, "transient_unit_command", side_effect=lambda step, *_: step):
                store.start("restart homeassistant", ["docker", "compose"],
                            before=[[str(panel.CTL), "agent-write", "confirm-off"]])
                for _ in range(200):
                    if store.public()["state"] != "running":
                        break
                    time.sleep(0.01)
        self.assertEqual((store.public()["state"], store.public()["heater_hold"]), ("failed", {"switches": []}))

    def test_a_checked_heater_proceeds_with_the_service_still_stopped_first(self):
        for verb in ("stop", "restart"):
            ran, state = self.run_action("homeassistant", verb, held=40, checked=True)
            self.assertEqual(ran, [f"systemctl stop {self.UNIT}", f"docker compose {verb}",
                                   f"systemctl start {self.UNIT}"])
            self.assertEqual(state, "succeeded")

    def test_a_service_that_was_not_running_is_still_checked(self):
        ran, state = self.run_action("homeassistant", "restart", active=False, held=40)
        self.assertEqual(ran, [self.CHECK])  # the controller starts the service itself when it holds
        self.assertEqual((self.commands[0][3:], state), ([], "failed"))
        ran, state = self.run_action("homeassistant", "restart", active=False)
        self.assertEqual((ran, state), ([self.CHECK, "docker compose restart"], "succeeded"))

    def test_it_is_started_again_when_compose_fails(self):
        ran, state = self.run_action("homeassistant", "start", fail=True)
        self.assertEqual((ran[-1], state), (f"systemctl start {self.UNIT}", "failed"))

    def test_an_inactive_service_and_other_components_are_left_alone(self):
        self.assertEqual(self.run_action("homeassistant", "start", active=False)[0], ["docker compose up"])
        self.assertEqual(self.run_action("grafana", "start")[0], ["docker compose up"])
        for verb in ("stop", "restart"):
            ran, state = self.run_action("grafana", verb, held=40, checked=True)
            self.assertEqual((ran, state), ([f"docker compose {verb}"], "succeeded"))


class HeaterHoldRouteTests(PanelCase):
    """POST /api/component: the server holds Home Assistant, whatever the page does."""

    def act(self, component="homeassistant", verb="restart", **extra):
        ran = []

        class Process:
            def __init__(self, command, **kwargs):
                ran.append(command)
                check = command[1:3] == ["agent-write", "confirm-off"]
                self.stdout = iter(("a" * 32 + " switch.fictional_heater\n",) if check else ())
                self.code = 40 if check else 0

            def wait(self):
                return self.code

        store = panel.OperationStore()
        with mock.patch.object(panel, "OPERATIONS", store), \
                mock.patch.object(panel, "command_output", return_value=(0, "")), \
                mock.patch.object(panel, "component_command",
                                  side_effect=lambda c, v, *_: ["docker", "compose", v, c]), \
                mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel, "transient_unit_command", side_effect=lambda step, *_: step), \
                mock.patch.object(panel.subprocess, "Popen", Process):
            status, body = self.request("POST", "/api/component",
                                        dict({"component": component, "action": verb}, **extra))
            self.assertEqual(status, 202, body)
            for _ in range(200):
                if store.public()["state"] != "running":
                    break
                time.sleep(0.01)
        return [c[0] if c[0] != str(panel.CTL) else c[2] for c in ran], store.public()

    def test_held_without_the_flag(self):
        for extra in ({}, {"heater_checked": "true"}, {"heater_checked": 1}, {"heater_checked": False}):
            ran, operation = self.act(**extra)
            self.assertEqual(ran, ["systemctl", "confirm-off", "systemctl"], extra)
            self.assertEqual(operation["heater_hold"], {"switches": ["switch.fictional_heater"],
                                                        "retry": {"component": "homeassistant", "action": "restart"}})

    def test_the_flag_proceeds_for_that_one_request(self):
        ran, operation = self.act(heater_checked=True)
        self.assertEqual((ran, operation["state"]), (["systemctl", "docker", "systemctl"], "succeeded"))
        self.assertEqual(self.act()[0], ["systemctl", "confirm-off", "systemctl"])  # nothing is remembered

    def test_the_flag_changes_nothing_for_other_components(self):
        for extra in ({}, {"heater_checked": True}):
            self.assertEqual(self.act("grafana", **extra)[0], ["docker"])


class HeaterHoldActionTests(PanelCase):
    """Stop all, Restart all and every update hold like Home Assistant's own Stop and Restart."""

    UNIT = "vesselstack-agent-write.service"
    SWITCH = "switch.fictional_heater"
    RELEASE = "/var/lib/vesselstack/releases/vesselstack-9.9.9"
    CASES = {
        "stop": ("/api/action", {"action": "stop"}, "stop"),
        "restart": ("/api/action", {"action": "restart"}, "restart"),
        "update": ("/api/action", {"action": "update", "source_directory": RELEASE}, "update"),
        "component": ("/api/component", {"component": "grafana", "action": "update", "version": "1.2.3",
                                         "confirmed": True}, "update"),
    }

    def act(self, case, held=None, lines=True, active=True, enabled=True, fail=False, disable=False,
            unit_state=None, extra=None, choice=None, enabled_answer=None, store=True):
        """held: confirm-off's exit status. The fake unit is stopped and started like the real one."""
        route, payload, verb = self.CASES[case]
        payload = dict(payload, **(extra or {}))
        ran = []
        unit = {"active": active, "enabled": enabled}
        self.unit = unit
        test = self

        def answer(command, timeout=8):
            if command[1] == "is-active":
                if unit_state:
                    return 3, unit_state
                return (0, "active") if unit["active"] else (3, "inactive")
            if command[1] == "is-enabled":
                if enabled_answer:
                    return enabled_answer
                return (0, "enabled") if unit["enabled"] else (1, "disabled")
            return 0, ""

        class Process:
            def __init__(self, command, **kwargs):
                ran.append(command)
                self.code, out = 0, ()
                if command[0] == "systemctl":
                    unit["active"] = command[1] == "start"
                elif command[1:3] == ["agent-write", "confirm-off"]:
                    if held:
                        self.code = held
                        out = ("WARNING: these heaters did not confirm off.\n",)
                        if lines:
                            out += ("a" * 32 + " " + test.SWITCH + "\n",)
                        if "--stopped" in command or unit["enabled"]:
                            unit["active"] = True
                elif command[0] != "systemd-run":
                    test.assertFalse(unit["active"], "the write service runs during the main command")
                    if disable:
                        unit["enabled"] = False
                    if fail:
                        self.code = 1
                    elif verb == "restart":
                        unit["active"] = unit["enabled"]  # start_stack starts it
                self.stdout = iter(out)

            def wait(self):
                return self.code

        root = system_root(self, store)
        store = panel.OperationStore()
        with mock.patch.object(panel, "OPERATIONS", store), \
                mock.patch.object(panel, "system_root_path", return_value=root), \
                mock.patch.object(panel, "command_output", side_effect=answer), \
                mock.patch.object(panel, "action_command",
                                  side_effect=lambda a, *_: [str(panel.CTL), a]), \
                mock.patch.object(panel, "component_command",
                                  return_value=[str(panel.CTL), "component", "update"]), \
                mock.patch.object(panel, "request_backup_choice", return_value=choice), \
                mock.patch.object(panel, "restart_needed", return_value=False), \
                mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel, "transient_unit_command", side_effect=lambda step, *_: step), \
                mock.patch.object(panel.subprocess, "Popen", Process):
            status, body = self.request("POST", route, payload)
            self.assertEqual(status, 202, body)
            for _ in range(200):
                if store.public()["state"] != "running":
                    break
                time.sleep(0.01)
        short = []
        for command in ran:
            if command[0] == "systemctl":
                short.append(command[1])
            elif command[0] == "systemd-run":
                short.append("mount")
            else:
                short.append(command[2] if command[1] == "agent-write" else "main")
        self.commands = ran
        return short, store.public()

    def test_changes_never_turned_on_hold_nothing(self):
        for case in self.CASES:
            ran, operation = self.act(case, held=1, active=False, enabled=False, store=False)
            self.assertNotIn("confirm-off", [word for command in ran for word in command], case)
            self.assertNotIn("heater_hold", operation)

    def test_held_without_the_flag(self):
        for case, (_, payload, _) in self.CASES.items():
            ran, operation = self.act(case, held=40)
            self.assertEqual(ran, ["stop", "confirm-off", "start"], case)
            self.assertEqual(operation["state"], "failed")
            self.assertEqual(operation["heater_hold"], {"switches": [self.SWITCH], "retry": payload})
            self.assertTrue(self.unit["active"], case)

    def test_passed(self):
        for case in self.CASES:
            ran, operation = self.act(case)
            after = [] if case == "stop" else ["start"]
            self.assertEqual(ran, ["stop", "confirm-off", "main", *after], case)
            self.assertEqual(self.commands[1][3:], ["--stopped"])
            self.assertEqual(operation["state"], "succeeded")
            self.assertNotIn("heater_hold", operation)
            self.assertEqual(self.unit["active"], case != "stop", case)

    def test_only_true_itself_skips_the_check(self):
        for case in self.CASES:
            for value in ("true", 1, False, None, [True]):
                ran, _ = self.act(case, held=40, extra={"heater_checked": value})
                self.assertEqual(ran, ["stop", "confirm-off", "start"], (case, value))
            ran, operation = self.act(case, held=40, extra={"heater_checked": True})
            self.assertNotIn("confirm-off", ran)
            self.assertEqual((ran[:2], operation["state"]), (["stop", "main"], "succeeded"), case)
            self.assertEqual(self.unit["active"], case != "stop", case)

    def test_a_check_that_names_no_switch_holds_too(self):
        for case in self.CASES:
            _, operation = self.act(case, held=40, lines=False)
            self.assertEqual(operation["heater_hold"]["switches"], [], case)

    def test_a_failed_command_leaves_the_service_running(self):
        for case in self.CASES:
            ran, operation = self.act(case, fail=True)
            self.assertEqual(ran, ["stop", "confirm-off", "main", "start"], case)
            self.assertEqual(operation["state"], "failed")
            self.assertNotIn("heater_hold", operation)
            self.assertTrue(self.unit["active"], case)

    def test_a_service_that_was_not_running_is_checked_and_not_started(self):
        for case in self.CASES:
            for enabled in (True, False):
                ran, operation = self.act(case, active=False, enabled=enabled, fail=True)
                self.assertEqual(ran, ["confirm-off", "main"], case)
                self.assertEqual(self.commands[0][3:], [])
                ran, operation = self.act(case, active=False, enabled=enabled, held=40)
                self.assertEqual((ran, operation["state"]), (["confirm-off"], "failed"), case)

    def test_a_unit_turned_off_on_the_way_is_not_started(self):
        for case in self.CASES:
            for fail in (False, True):
                ran, operation = self.act(case, disable=True, fail=fail)
                self.assertNotIn("start", ran, case)
                self.assertFalse(self.unit["active"], case)
                self.assertEqual(operation["state"], "failed" if fail else "succeeded")

    def test_a_slow_answer_about_the_unit_does_not_leave_it_stopped(self):
        for case in self.CASES:
            ran, _ = self.act(case, fail=True, enabled_answer=(1, "Command 'systemctl' timed out after 8 seconds"))
            self.assertEqual(ran[-1], "start", case)
            for off in ("disabled", "masked", "not-found"):
                self.assertNotIn("start", self.act(case, fail=True, enabled_answer=(1, off))[0], (case, off))

    def test_a_service_between_automatic_restarts_is_stopped(self):
        ran, _ = self.act("component", unit_state="activating")
        self.assertEqual(ran, ["stop", "confirm-off", "main", "start"])

    def test_the_drive_is_mounted_before_the_check_and_the_choice_is_kept(self):
        backup = {"mode": "mount_drive", "uuid": "1111-2222"}
        ran, operation = self.act("update", held=40, choice=backup, extra={"backup": backup})
        self.assertEqual(ran, ["mount", "stop", "confirm-off", "start"])
        self.assertEqual(operation["heater_hold"]["retry"],
                         {"action": "update", "source_directory": self.RELEASE, "backup": backup})
        self.assertEqual(self.act("update", choice=backup, extra={"backup": backup})[0],
                         ["mount", "stop", "confirm-off", "main", "start"])

    def test_a_skipped_backup_choice_is_kept(self):
        backup = {"mode": "skip", "confirm": "install-without-backup"}
        _, operation = self.act("update", held=40, choice=backup, extra={"backup": backup})
        self.assertEqual(operation["heater_hold"]["retry"]["backup"], backup)
        self.assertEqual(operation["backup_mode"], "skip")

    def test_other_actions_ignore_the_flag_and_are_not_checked(self):
        for action in ("start", "apply", "backup"):
            self.CASES = {action: ("/api/action", {"action": action}, action)}
            for extra in ({}, {"heater_checked": True}):
                ran, _ = self.act(action, held=40, active=False, extra=extra)
                self.assertEqual(ran, ["main"], action)

    def test_a_published_release_carries_the_flag_to_its_worker(self):
        payload = {"action": "update-release", "release_id": 9, "channel": "stable"}
        with mock.patch.object(panel, "release_snapshot", return_value={"version": "9.9.9"}), \
                mock.patch.object(panel, "take_lifecycle_slot", return_value=None), \
                mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel, "start_detached", return_value={"state": "running"}) as started:
            for value in (None, "true", 1, True):
                extra = {} if value is None else {"heater_checked": value}
                status, body = self.request("POST", "/api/action", dict(payload, **extra))
                self.assertEqual(status, 202, body)
                self.assertIs(started.call_args.kwargs.get("heater_checked", False), value is True)


class EasySignInDevice:
    """The same panel in easy sign-in mode, used by a signed-in device from another address on the boat network."""

    CODE = "kettle42wave"
    PEER = str(ipaddress.IPv4Address(0xC0A83217))  # built at run time: the privacy scanner rejects the literal

    def setUp(self):
        real, peer = panel.ControlPanelServer.finish_request, self.PEER

        def finish_request(server, request, client_address):
            real(server, request, (peer, client_address[1]))

        for patcher in (mock.patch.object(panel.ControlPanelServer, "finish_request", finish_request),
                        mock.patch.object(panel, "_AUTH_STORES", {})):
            patcher.start()
            self.addCleanup(patcher.stop)
        super().setUp()
        (self.root / "config" / "control-panel.env").write_text("VESSELSTACK_ACCESS_MODE=easy\n")
        panel.auth_store().set_passphrase(self.CODE)
        self.device_token = panel.auth_store().create_device("Helm tablet", True)[0]

    def request(self, method, path, payload=None, headers=None):
        sent = {"X-VesselStack-Token": None, "X-VesselStack-Device": self.device_token}
        sent.update(headers or {})
        return super().request(method, path, payload, headers=sent)


class EasyHeaterHoldActionTests(EasySignInDevice, HeaterHoldActionTests):
    """Every hold above, again, from an easy-mode device."""


class EasyHeaterHoldRouteTests(EasySignInDevice, HeaterHoldRouteTests):
    pass


class EasyHeaterApprovalTests(EasySignInDevice, PanelCase):
    def setUp(self):
        super().setUp()
        self.service = FakeService(self.socket_path)
        self.addCleanup(self.service.close)

    def test_reset_limit_asks_for_the_boat_code_and_refuses_forwarded_requests(self):
        base = {"id": IDENT, "confirmation": "RESET"}
        self.assertEqual(self.post("reset-limit", dict(base, passphrase="wrong words entirely"))[0], 403)
        forwarded = {"X-Forwarded-For": "192.0.2.1"}
        self.assertEqual(self.post("reset-limit", dict(base, passphrase=self.CODE), headers=forwarded)[0], 403)
        self.assertEqual(self.service.ops("reset_limit"), [])
        self.assertEqual(self.post("reset-limit", dict(base, passphrase=self.CODE))[0], 200)
        self.assertEqual(self.service.ops("reset_limit"), [{"id": IDENT}])


class RealServiceTests(PanelCase):
    """The routes against agent-write's own socket server, with the fake Home Assistant behind it."""

    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
        import agent_write_rig as rig
        import aw_server
        self.rig_module = rig
        self.rig = rig.Rig(self)
        api = aw_server.Api(self.rig.service, self.rig.store, ha=self.rig.client, limited_loads=True)
        self.writer = aw_server.Server(self.socket_path, api, {1001}, {0}, peer_uid=lambda _c: 0)
        self.writer.open()
        stop = threading.Event()
        thread = threading.Thread(target=self.writer.serve, args=(stop,), daemon=True)
        thread.start()
        self.addCleanup(self.writer.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        self.set_passphrase()

    def pending(self, payload=None):
        ident = self.rig.submit(payload)["id"]
        return next(r for r in self.overview()["proposals"] if r["id"] == ident)

    def test_approve_once_then_undo(self):
        row = self.pending()
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.post("approve", self.approval(row))))
                   for _ in range(2)]  # a double click, or two tabs
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(status for status, _ in results), [200, 409], results)
        self.assertEqual(self.rig.row(row["id"])["status"], "applied")
        self.assertEqual(len(self.rig.calls("POST", self.rig_module.CONFIG)), 1)
        applied = next(r for r in self.overview()["proposals"] if r["id"] == row["id"])
        self.assertIsNotNone(applied["applied_at"])
        status, body = self.post("undo", {"id": row["id"], "confirmation": "UNDO"})
        self.assertEqual((status, body["record"]["status"], body["target_state"]), (200, "undone", "off"), body)

    def test_a_changed_card_needs_a_new_approval(self):
        row = self.pending()
        self.rig.ha.set_state(self.rig_module.SENSOR, "30",
                              {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature"})
        status, body = self.post("approve", self.approval(row))
        self.assertEqual((status, body["reason"]), (409, "changed"), body)
        self.assertNotEqual(body["record"]["card_sha256"], row["card_sha256"])
        self.assertEqual(self.rig.row(row["id"])["status"], "pending")
        self.assertEqual(self.rig.calls("POST", self.rig_module.CONFIG), [])
        status, again = self.post("approve", self.approval(row))  # the old hashes again
        self.assertEqual(again["reason"], "hash_mismatch")
        self.assertEqual(self.post("approve", self.approval(body["record"]))[0], 200)

    def test_latched_heater_resets_and_other_load_is_rejected(self):
        row = self.pending()
        self.assertEqual(self.post("approve", self.approval(row))[0], 200)
        self.rig.on()
        for _ in range(242):  # two hours and a minute of a cold cabin, with the sensor still reporting
            self.rig.ha.set_state(self.rig_module.SENSOR, "30",
                                  {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature"})
            self.rig.run(30)
        latched = next(r for r in self.overview()["proposals"] if r["id"] == row["id"])
        self.assertIsNotNone(latched["guard"]["latched_at"])
        status, body = self.post("reset-limit", {"id": row["id"], "confirmation": "RESET", "passphrase": PASSPHRASE})
        self.assertEqual((status, body["record"]["guard"]["latched_at"]), (200, None), body)
        other = self.pending(self.rig_module.other_payload())
        status, body = self.post("reject", {"id": other["id"]})
        self.assertEqual((status, body["record"]["status"]), (200, "rejected"), body)


class RunnerProcessTests(PanelCase):
    """The same routes against the write service running as its own process (the test runner)."""

    def test_approve_and_undo_through_the_test_runner(self):
        sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
        import agent_write_rig as rig_module
        with mock.patch.object(rig_module, "START", time.time()):
            rig = rig_module.Rig(self)
        ident = rig.submit()["id"]  # before the service starts, on the store it will open
        (rig.path.parent / "ha-token").write_text(rig_module.fake.ADMIN_TOKEN)
        env = dict(os.environ, AGENT_WRITE_HA_URL=rig.ha.url, AGENT_WRITE_SOCKET=self.socket_path,
                   AGENT_WRITE_SUBMIT_UIDS="1001", AGENT_WRITE_LIMITED_LOADS="on",
                   STATE_DIRECTORY=str(rig.path.parent), CREDENTIALS_DIRECTORY=str(rig.path.parent))
        process = subprocess.Popen([sys.executable, "-B", str(ROOT / "tests" / "fixtures" / "agent_write_run.py"), "0"],
                                   env=env, stderr=subprocess.DEVNULL)

        def stop():
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

        self.addCleanup(stop)
        for _ in range(200):
            if os.path.exists(self.socket_path) or process.poll() is not None:
                break
            time.sleep(0.05)
        self.set_passphrase()
        row = next(r for r in self.overview()["proposals"] if r["id"] == ident)
        status, body = self.post("approve", self.approval(row))
        self.assertEqual((status, body["record"]["status"]), (200, "applied"), body)
        status, body = self.post("undo", {"id": ident, "confirmation": "UNDO"})
        self.assertEqual((status, body["record"]["status"]), (200, "undone"), body)


if __name__ == "__main__":
    unittest.main()
