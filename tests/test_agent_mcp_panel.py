"""The Control Panel side of "Your own AI app".  vesselstackctl is a fake that records what it was asked and
answers from a script.  Every name, passphrase, address and key here is fictional."""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import os
import logging
import subprocess
import sys
import time
from pathlib import Path
import unittest
from unittest import mock

import test_panel_agent_changes as base
from common import lifecycle_lock

panel = base.panel
mcp = panel.agent_mcp
ROOT = Path(__file__).resolve().parents[1]

IDENT = "a1b2c3d4"
KEY = "vsmcp_%s_%s" % (IDENT, "k" * 43)
ADDRESS = "https://boat.tailnet-example.ts.net:8791/mcp"
ROW = {"id": IDENT, "name": "laptop", "created": 1798000000, "expires": 1805776000, "revoked": None,
       "status": "active", "last_used": None}
STATUS = {"ok": True, "mode": "read", "lookups": "read", "effective": "read", "service": "active",
          "published": True, "local": False, "address": ADDRESS, "clients": [ROW], "problem": None}
STDERR = "internal detail that must never reach the browser"

CTL_SCRIPT = """#!%s
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
reply = json.load(open(os.path.join(here, "ctl.json")))
args = sys.argv[1:]
verb = args[1] if args[:2][0] == "agent-mcp" else args[2]
with open(os.path.join(here, "ctl.log"), "a") as log:
    log.write(json.dumps({"argv": args}) + "\\n")
time.sleep(reply.get("delay", {}).get(verb, 0))
out = reply.get(verb)
if out is not None:
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.stderr.write(%r)
sys.exit(reply.get("exit", {}).get(verb, 0))
""" % (sys.executable, STDERR)


# mcp_admin.py, which removal runs directly: it records what it was asked and answers from the same script.
ADMIN_SCRIPT = """import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
reply = json.load(open(os.path.join(here, "ctl.json")))
with open(os.path.join(here, "admin.log"), "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "store": os.environ.get("AGENT_MCP_DIR"),
                          "flags": [sys.flags.isolated, sys.flags.dont_write_bytecode]}) + "\\n")
out = reply.get("revoke")
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.exit(reply.get("exit", {}).get("revoke", 0))
"""


class McpCase(base.PanelCase):
    def setUp(self):
        super().setUp()
        self.ctl.write_text(CTL_SCRIPT)
        self.ctl_reply = {"status": STATUS, "add": {"ok": True, "client": ROW, "token": KEY},
                          "revoke": {"ok": True, "revoked": 1, "client": ROW}}
        self.set_ctl()
        patcher = mock.patch.object(panel, "AGENT_MCP_JOB", mcp.Job())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.set_passphrase()
        self.apps = self.root / "apps"
        self.apps.mkdir()
        (self.apps / "clients.json").write_text("{}")
        helper = self.root / "mcp_admin.py"
        helper.write_text(ADMIN_SCRIPT)
        for patcher in (mock.patch.dict(os.environ, {"AGENT_MCP_DIR": str(self.apps)}),
                        mock.patch.object(mcp, "ADMIN", helper, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def removals(self):
        log = self.root / "admin.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def ran(self):
        return [c["argv"] for c in (json.loads(line) for line in
                                    ((self.root / "ctl.log").read_text().splitlines()
                                     if (self.root / "ctl.log").exists() else []))]

    def state(self, **kwargs):
        return self.request("GET", "/api/agent/mcp", **kwargs)

    def send(self, route, payload, **kwargs):
        return self.request("POST", "/api/agent/mcp/" + route, payload, **kwargs)

    def adding(self, **extra):
        body = {"name": "laptop", "days": 90, "passphrase": base.PASSPHRASE}
        body.update(extra)
        return {k: v for k, v in body.items() if v is not None}

    def wait_switch(self):
        for _ in range(200):
            job = self.state()[1]["job"]
            if job and not job["running"]:
                return job
            time.sleep(0.05)
        self.fail("the job did not finish")


WRITES = (("add", {"name": "laptop", "days": 90, "passphrase": base.PASSPHRASE}),
          ("switch", {"mode": "read", "passphrase": base.PASSPHRASE}),
          ("switch", {"mode": "propose", "passphrase": base.PASSPHRASE}),
          ("switch", {"mode": "off"}), ("revoke", {"id": IDENT}), ("revoke", {"all": True}))
WIDENING = WRITES[:3]


class GateTests(McpCase):
    def test_everything_needs_sign_in(self):
        self.assertEqual(self.state(headers={"X-VesselStack-Token": None})[0], 401)
        for route, body in WRITES:
            self.assertEqual(self.send(route, body, headers={"X-VesselStack-Token": None})[0], 401, route)
        self.assertEqual(self.ran(), [])

    def test_missing_or_foreign_origin_is_refused(self):
        for route, body in WRITES:
            for origin in (None, "http://elsewhere.example", "null"):  # the long token carries no Origin
                self.assertEqual(self.send(route, body, headers={"Origin": origin})[0], 403, (route, origin))
        self.assertEqual(self.ran(), [])

    def test_boat_wifi_in_easy_mode_may_remove_but_not_add_or_widen(self):
        original = panel.ControlPanelHandler.setup

        def from_boat_wifi(handler):
            original(handler)
            handler.client_address = (base.LAN, 50000)

        with mock.patch.object(panel.ControlPanelHandler, "setup", from_boat_wifi), \
                mock.patch.object(panel.ControlPanelHandler, "peer_allowed", return_value=True), \
                mock.patch.object(panel.ControlPanelHandler, "boat_network_device", return_value=True), \
                mock.patch.object(panel, "easy_sign_in", return_value=True), \
                mock.patch.object(panel.gateway, "trusted", return_value=False):
            status, body = self.state()
            self.assertEqual((status, body["secure"], body["allow_secure"]), (200, True, False))
            for route, payload in WIDENING:
                status, body = self.send(route, payload)
                self.assertEqual((status, body["reason"]), (403, "not_secure"), route)
                self.assertIn("secure connection", body["error"])
            self.assertEqual([a for a in self.ran() if a[1] != "status"], [])
            self.assertEqual(self.send("revoke", {"id": IDENT})[0], 200)
            self.assertEqual(self.send("switch", {"mode": "off"})[0], 202)
            self.wait_switch()

    def test_removing_needs_a_connection_that_may_approve(self):
        with mock.patch.object(panel.ControlPanelHandler, "changes_secure", return_value=False):
            for route, body in (("revoke", {"all": True}), ("switch", {"mode": "off"})):
                self.assertEqual(self.send(route, body)[0], 403, route)
        self.assertEqual(self.ran(), [])

    def test_wrong_passphrase_is_refused_and_throttled(self):
        for route, body in WIDENING:
            status, answer = self.send(route, dict(body, passphrase="not the words at all"))
            self.assertIn(status, (403, 429), (route, answer))
        statuses = [self.send("add", self.adding(passphrase="still not the words"))[0] for _ in range(10)]
        self.assertEqual(statuses[-1], 429, statuses)
        self.assertEqual(self.send("add", self.adding())[0], 429)
        self.assertEqual(self.ran(), [])

    def test_no_passphrase_set_says_so_and_runs_nothing(self):
        (self.root / "config" / panel.vsauth.STORE_NAME).unlink()
        panel._AUTH_STORES.clear()
        status, body = self.send("add", self.adding())
        self.assertEqual(status, 400, body)
        self.assertIn("passphrase", body["error"])
        self.assertEqual(self.ran(), [])

    def test_everything_waits_for_a_pending_strict_sign_out(self):
        with mock.patch.object(panel.vsauth, "strict_signout_pending", return_value=True):
            self.assertEqual(self.state()[0], 503)
            for route, body in WRITES:
                self.assertEqual(self.send(route, body)[0], 503, route)
        self.assertEqual(self.ran(), [])

    def test_bodies_are_exact_and_names_and_days_are_checked(self):
        bad = [self.adding(name=name) for name in ("", " laptop", "laptop ", "-x", "--json", "deadbeef", "a" * 41,
                                                   "a\nb", "vsmcp_x", "$(id)", 7)]
        bad += [self.adding(days=days) for days in (0, 31, "90", True, 90.0, None)]
        bad += [self.adding(extra=1), self.adding(passphrase=None)]
        for body in bad:
            self.assertEqual(self.send("add", body)[0], 400, body)
        for body in ({}, {"id": "laptop"}, {"id": IDENT, "all": True}, {"all": "yes"}, {"id": "--all"}):
            self.assertEqual(self.send("revoke", body)[0], 400, body)
        for body in ({"mode": "on"}, {"mode": ["read"]}, {"mode": "off", "passphrase": base.PASSPHRASE},
                     {"mode": "read"}):
            self.assertEqual(self.send("switch", body)[0], 400, body)
        self.assertEqual(self.send("other", {})[0], 404)
        self.assertEqual(self.ran(), [])


class KeyTests(McpCase):
    def test_the_key_is_in_one_answer_and_nowhere_else(self):
        captured = self.capture_logs()
        status, body = self.send("add", self.adding(name="Saloon laptop", days=30))
        # The fake returns the name "laptop", which is not what was asked for: not trusted.
        self.assertEqual((status, body["reason"]), (502, "maybe_added"))
        self.set_ctl(add={"ok": True, "client": dict(ROW, name="Saloon laptop"), "token": KEY})
        status, body = self.send("add", self.adding(name="Saloon laptop", days=30))
        self.assertEqual((status, body["token"], body["client"]["name"]), (200, KEY, "Saloon laptop"))
        self.assertEqual(self.ran()[-1], ["agent", "client", "add", "Saloon laptop", "--days", "30", "--json"])
        for _ in range(2):
            self.state()
        self.assertEqual(sum(KEY.encode() in raw for raw in self.raw), 1)
        self.assertNotIn(KEY, captured())
        self.assertNotIn(KEY, (self.root / "ctl.log").read_text())
        self.assertIsNone(self.state()[1]["job"])

    def capture_logs(self):
        records = []

        class Keep(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Keep()
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        stream = io.StringIO()
        redirect = contextlib.redirect_stderr(stream)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        return lambda: "\n".join(records) + stream.getvalue()

    def test_the_answer_is_never_cached(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        self.addCleanup(connection.close)
        connection.request("POST", "/api/agent/mcp/add", body=json.dumps(self.adding()),
                           headers={"Content-Type": "application/json", "X-VesselStack-Token": base.PANEL_TOKEN,
                                    "Origin": self.origin})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        response.read()

    def test_output_that_cannot_be_read_says_a_key_may_exist(self):
        good = {"ok": True, "client": ROW, "token": KEY}
        for reply, code in (("not json " + KEY, 0), ("[1]", 0), ("", 0), ("", 1), ({"ok": True}, 0),
                            (dict(good, token="vsmcp_short"), 0), (dict(good, token="vsmcp_00000000_" + "k" * 43), 0),
                            (dict(good, client={"id": IDENT}), 0), (good, 1),
                            ({"ok": False, "code": "something_new", "message": STDERR}, 1)):
            self.set_ctl(add=reply, exit={"add": code})
            status, body = self.send("add", self.adding())
            self.assertEqual((status, body), (502, {"error": mcp.MAYBE_ADDED, "reason": "maybe_added"}), reply)

    def test_a_timeout_says_a_key_may_exist(self):
        self.set_ctl(delay={"add": 5})
        with mock.patch.object(mcp, "CLIENT_TIMEOUT", 0.5):
            status, body = self.send("add", self.adding())
        self.assertEqual((status, body["reason"]), (502, "maybe_added"))
        self.assertIn("Check the list", body["error"])

    def test_known_refusals_are_our_sentences(self):
        for code, exit_code in (("off", 1), ("duplicate", 1), ("limit", 1), ("clock", 1), ("damaged", 3)):
            self.set_ctl(add={"ok": False, "code": code, "message": "run mcp_admin.py " + STDERR},
                         exit={"add": exit_code})
            status, body = self.send("add", self.adding())
            self.assertEqual((status, body["error"]), mcp.REFUSED[code], code)
        for exit_code, sentence in ((2, mcp.OLD), (75, mcp.BUSY)):
            self.set_ctl(add="", exit={"add": exit_code})
            self.assertEqual(self.send("add", self.adding())[1]["error"], sentence)
        self.assertNotIn(STDERR.encode(), b"".join(self.raw))

    def test_remove_one_and_all(self):
        status, body = self.send("revoke", {"id": IDENT})
        self.assertEqual((status, body["message"]), (200, "Removed laptop. Its key no longer works."))
        self.set_ctl(revoke={"ok": True, "revoked": 2})
        self.assertEqual(self.send("revoke", {"all": True})[0], 200)
        self.assertEqual(self.ran(), [], "not through vesselstackctl, which may be holding its lock")
        self.assertEqual(self.removals(), [{"argv": argv, "store": str(self.apps), "flags": [1, 1]}
                                           for argv in (["revoke", IDENT, "--json"], ["revoke-all", "--json"])])
        self.set_ctl(revoke="?", exit={"revoke": 1})
        status, body = self.send("revoke", {"all": True})
        self.assertEqual((status, body["error"]), (502, mcp.MAYBE_REMOVED))


    def test_what_the_helper_could_not_do_is_said(self):
        for code, words in (("not_removed", "still works"), ("not_removed_blocked", "No app key works now"),
                            ("not_removed_all", "still work")):
            self.set_ctl(revoke={"ok": False, "code": code, "message": STDERR}, exit={"revoke": 3})
            status, body = self.send("revoke", {"all": True})
            self.assertEqual((status, body["reason"]), (503, "refused"), body)
            self.assertIn(words, body["error"])
            self.assertIn("Remove all apps", body["error"])
        self.set_ctl(revoke={"ok": True, "revoked": 0, "marked": True}, exit={"revoke": 0})
        status, body = self.send("revoke", {"all": True})
        self.assertEqual(status, 200)
        for words in ("No key works now", "Remove all apps again"):
            self.assertIn(words, body["message"])

    def test_a_linked_store_is_not_followed_and_one_never_made_needs_no_helper(self):
        (self.apps / "clients.json").unlink()
        self.assertEqual(self.send("revoke", {"all": True})[0], 200)
        self.assertEqual(self.send("revoke", {"id": IDENT})[0], 404)
        self.apps.rmdir()
        self.assertEqual(self.send("revoke", {"all": True})[0], 200)
        (self.root / "elsewhere").mkdir()
        self.apps.symlink_to(self.root / "elsewhere")
        status, body = self.send("revoke", {"all": True})
        self.assertEqual(status, 409, body)
        self.assertIn("symbolic link", body["error"])
        self.assertEqual(self.removals(), [])


class RealStore(McpCase):
    """The real store and the real helper, run as this user instead of root.  No app has been added yet."""

    def setUp(self):
        super().setUp()
        self.wrapper = self.root / "real_admin.py"
        self.wrapper.write_text("import os, sys\nsys.path.insert(0, %r)\nimport mcp_admin\n"
                                "d = os.environ['AGENT_MCP_DIR']\n"
                                "sys.exit(mcp_admin.main(admin=mcp_admin.Admin(d, d, uid=-1)))\n"
                                % str(ROOT / "agent-mcp"))
        sys.path.insert(0, str(ROOT / "agent-mcp"))
        self.addCleanup(sys.path.remove, str(ROOT / "agent-mcp"))
        import mcp_admin
        import mcp_clients
        (self.apps / "clients.json").unlink()
        self.admin = mcp_admin.Admin(str(self.apps), str(self.apps), uid=-1)
        self.reader = mcp_clients.Reader(self.admin.path, {os.geteuid()})
        patcher = mock.patch.object(mcp, "ADMIN", self.wrapper)
        patcher.start()
        self.addCleanup(patcher.stop)


class BlockedTests(RealStore):
    def test_remove_all_runs_the_helper_when_only_the_block_is_left(self):
        (self.apps / "apps-blocked").write_text("")
        status, body = self.send("revoke", {"all": True})
        self.assertEqual((status, body["message"]), (200, mcp.ALL_REMOVED), body)
        self.assertFalse((self.apps / "apps-blocked").exists())


class LockTests(RealStore):
    def test_removal_works_while_another_command_holds_the_lifecycle_lock(self):
        # As the controller: while its lock is held, every change is refused as busy.
        self.ctl.write_text("#!%s\nimport sys\nsys.exit(75)\n" % sys.executable)
        (one, first), (_, second) = self.admin.add("laptop"), self.admin.add("tablet")
        reader = self.reader
        with lifecycle_lock.LifecycleLock(self.root, self.root):
            status, body = self.send("revoke", {"id": one["id"]})
            self.assertEqual((status, body.get("message")), (200, "Removed laptop. Its key no longer works."), body)
            self.assertIsNone(reader.verify(first))
            self.assertTrue(reader.verify(second))
            self.assertEqual(self.send("revoke", {"all": True})[0], 200)
            self.assertIsNone(reader.verify(second))


class AddDuringPassphraseChangeTests(RealStore):
    """A key added with a passphrase that has since changed must not work, however the two overlap."""
    NEW = "a different fictional passphrase"

    def setUp(self):
        super().setUp()
        # As the controller's `agent client add`, over the same store.
        self.ctl.write_text("#!%s\nimport os, sys\nos.environ['AGENT_MCP_DIR'] = %r\n"
                            "a = sys.argv[1:]\nos.execv(sys.executable, [sys.executable, %r, 'add', a[3], '--days', "
                            "a[5], '--json'])\n" % (sys.executable, str(self.apps), str(self.wrapper)))

        def remove(directory):
            done = subprocess.run([sys.executable, str(self.wrapper), "revoke-all", "--json"], capture_output=True,
                                  env=dict(os.environ, AGENT_MCP_DIR=directory), check=False)
            return done.returncode == 0

        patcher = mock.patch.object(panel.vsauth, "_remove_apps", remove)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.changed = False

    def change(self):
        store = panel.auth_store()
        with panel.vsauth.panel_passphrase_change(store):
            store.set_passphrase(self.NEW)
        self.changed = True

    def around_add(self, before=None, after=None):
        original = mcp.add

        def add(*args):
            if before:
                before()
            answer = original(*args)
            self.added = answer[1].get("token")
            if after:
                after()
            return answer

        return mock.patch.object(mcp, "add", add)

    def refused(self, status, body):
        self.assertEqual((status, body["reason"]), (409, "passphrase_changed"), body)
        self.assertNotIn("token", body)
        for words in ("passphrase changed", "try again"):
            self.assertIn(words, body["error"].lower())
        self.assertIsNone(self.reader.verify(self.added))
        self.assertEqual([c for c in self.admin.list() if c["status"] == "active" and c["name"] == "laptop"], [])

    def points(self, check):
        """With an app already listed, then the first app ever."""
        for existing in (True, False):
            with self.subTest(existing=existing):
                for name in ("clients.json", "apps-to-be-removed"):
                    (self.apps / name).unlink(missing_ok=True)
                if existing:
                    self.admin.add("tablet")
                panel.auth_store().set_passphrase(base.PASSPHRASE)
                check()

    def test_without_a_change_the_key_is_returned(self):
        def check():
            status, body = self.send("add", self.adding())
            self.assertEqual(status, 200, body)
            self.assertTrue(self.reader.verify(body["token"]))

        self.points(check)

    def test_a_change_between_the_passphrase_check_and_the_add(self):
        def check():
            with self.around_add(before=self.change):
                self.refused(*self.send("add", self.adding()))

        self.points(check)

    def test_a_change_after_the_app_was_saved(self):
        def check():
            with self.around_add(after=self.change):
                self.refused(*self.send("add", self.adding()))

        self.points(check)

    def test_a_change_between_the_comparison_and_the_reply(self):
        original = panel.ControlPanelHandler.send_json

        def send_json(handler, status, payload, *rest):
            if "token" in payload:
                self.change()
            original(handler, status, payload, *rest)

        def check():
            self.changed = False
            with mock.patch.object(panel.ControlPanelHandler, "send_json", send_json):
                status, body = self.send("add", self.adding())
            self.assertEqual((status, self.changed), (200, True), body)
            self.assertIsNone(self.reader.verify(body["token"]))

        self.points(check)

    def test_a_change_that_started_before_the_add_and_finishes_after_it(self):
        def check():
            store = panel.auth_store()
            with panel.vsauth.panel_passphrase_change(store):
                status, body = self.send("add", self.adding())
                store.set_passphrase(self.NEW)
            # With a list the marker refuses the add; with none yet, the change finds the new list afterwards.
            if status == 200:
                self.assertIsNone(self.reader.verify(body["token"]))
            self.assertEqual([c for c in self.admin.list() if c["status"] == "active"], [])

        self.points(check)

    def test_a_waiting_removal_keeps_the_key_back(self):
        with self.around_add(after=lambda: (self.apps / "apps-to-be-removed").write_text("")):
            self.refused(*self.send("add", self.adding()))

    def test_a_key_made_while_every_app_is_blocked_is_not_returned(self):
        with self.around_add(after=lambda: (self.apps / "apps-blocked").write_text("")):
            status, body = self.send("add", self.adding())
        self.assertEqual((status, body["reason"]), (409, "pending"), body)
        self.assertNotIn("token", body)
        self.assertIn("Choose Remove all apps", body["error"])
        self.assertNotIn("passphrase", body["error"])
        self.assertIsNone(self.reader.verify(self.added))

    def test_a_key_that_cannot_be_removed_is_said(self):
        self.wrapper_fails = self.root / "fails.py"
        self.wrapper_fails.write_text("print('?')\nraise SystemExit(1)\n")
        with self.around_add(after=self.change), mock.patch.object(panel.vsauth, "_remove_apps", return_value=False), \
                mock.patch.object(mcp, "ADMIN", self.wrapper_fails):
            status, body = self.send("add", self.adding())
        self.assertEqual((status, body["reason"]), (503, "not_removed"), body)
        self.assertNotIn("token", body)
        self.assertIn("Remove all apps", body["error"])


class StateTests(McpCase):
    def test_state_keeps_only_the_fields_the_page_uses(self):
        self.set_ctl(status=dict(STATUS, secret="x", clients=[dict(ROW, sha256="d" * 64, token=KEY)]))
        status, body = self.state()
        self.assertEqual(status, 200)
        self.assertEqual((body["available"], body["mode"], body["address"]), (True, "read", ADDRESS))
        self.assertEqual(sorted(body["clients"][0]), ["created", "expires", "id", "last_used", "name", "status"])
        self.assertEqual((body["secure"], body["allow_secure"], body["passphrase_set"]), (True, True, True))
        self.assertNotIn(KEY.encode(), self.raw[-1])
        self.assertEqual(self.ran(), [["agent-mcp", "status", "--json"]])

    def test_an_address_of_another_shape_is_not_passed_on(self):
        for address in ("https://boat.example:8791/mcp; rm -rf x", "https://$(id):8791/mcp", "http://192.0.2.1:8791/mcp",
                        "https://boat.example:443/mcp", 5):
            self.set_ctl(status=dict(STATUS, address=address))
            self.assertIsNone(self.state()[1]["address"], address)
        self.set_ctl(status=dict(STATUS, address="http://127.0.0.1:8791/mcp", local=True, published=False))
        self.assertEqual(self.state()[1]["address"], "http://127.0.0.1:8791/mcp")

    def test_unreadable_state_is_a_sentence_not_a_500(self):
        for reply, code, sentence in (("junk", 0, mcp.UNREADABLE), ({"ok": False, "code": "x", "message": STDERR}, 1,
                                      mcp.UNREADABLE), (dict(STATUS, mode="on"), 0, mcp.UNREADABLE), ("", 2, mcp.OLD)):
            self.set_ctl(status=reply, exit={"status": code})
            status, body = self.state()
            self.assertEqual((status, body["available"], body["problem"]), (200, False, sentence))
        self.ctl.unlink()
        self.assertEqual(self.state()[1]["available"], False)

    def test_a_row_that_cannot_be_read_hides_the_list(self):
        self.set_ctl(status=dict(STATUS, clients=[ROW, {"id": "?"}]))
        self.assertIsNone(self.state()[1]["clients"])

    def test_switching_runs_the_right_command(self):
        for mode, body, argv in (("off", {"mode": "off"}, ["agent-mcp", "disable"]),
                                 ("read", None, ["agent-mcp", "enable"]),
                                 ("propose", None, ["agent-mcp", "enable", "--propose"])):
            status, answer = self.send("switch", body or {"mode": mode, "passphrase": base.PASSPHRASE})
            self.assertEqual(status, 202, answer)
            job = self.wait_switch()
            self.assertEqual((job["ok"], job["message"]), (True, mcp.SWITCH_DONE[mode]))
            self.assertIn(argv, self.ran())
        self.assertFalse(any(base.PASSPHRASE in part for argv in self.ran() for part in argv))

    def test_a_boat_computer_only_setup_is_not_published_by_changing_mode(self):
        self.set_ctl(status=dict(STATUS, local=True, published=False, address="http://127.0.0.1:8791/mcp"))
        self.send("switch", {"mode": "propose", "passphrase": base.PASSPHRASE})
        self.wait_switch()
        self.assertIn(["agent-mcp", "enable", "--propose", "--local"], self.ran())

    def test_nothing_is_turned_on_while_the_state_cannot_be_read(self):
        self.set_ctl(status="junk")
        self.send("switch", {"mode": "read", "passphrase": base.PASSPHRASE})
        self.assertFalse(self.wait_switch()["ok"])
        self.assertNotIn("enable", [a[1] for a in self.ran()])

    def test_failures_never_show_command_output(self):
        for code, expected in ((1, "sudo vesselstackctl agent-mcp disable"), (75, mcp.BUSY), (2, mcp.OLD)):
            self.set_ctl(disable="secret output", exit={"disable": code})
            self.send("switch", {"mode": "off"})
            job = self.wait_switch()
            self.assertFalse(job["ok"])
            self.assertIn(expected, job["message"])
        self.assertNotIn(b"secret output", b"".join(self.raw))
        self.assertNotIn(STDERR.encode(), b"".join(self.raw))

    def test_one_change_at_a_time_and_a_slow_one_is_not_called_failed(self):
        self.set_ctl(delay={"disable": 1})
        self.assertEqual(self.send("switch", {"mode": "off"})[0], 202)
        self.assertEqual(self.send("switch", {"mode": "off"})[0], 409)
        self.wait_switch()
        self.set_ctl(delay={"disable": 5})
        with mock.patch.object(mcp, "SWITCH_TIMEOUT", 0.5):
            self.send("switch", {"mode": "off"})
            self.assertEqual(self.wait_switch()["message"], mcp.SWITCH_UNFINISHED)


class PassphraseChangeTests(McpCase):
    """The route goes through common/vesselstack_auth.py; the helper it runs is replaced here."""
    NEW = "a different fictional passphrase"

    def change(self, works=True):
        with mock.patch.object(panel.vsauth, "_remove_apps", return_value=works) as remove:
            status, body = self.request("POST", "/api/auth/passphrase", {"new": self.NEW, "current": base.PASSPHRASE})
        self.assertEqual((status, body["ok"]), (200, True), body)
        self.assertTrue(panel.auth_store().check_passphrase(self.NEW))
        return body, remove.call_count

    def test_every_app_is_removed(self):
        body, calls = self.change()
        self.assertEqual((calls, "note" in body), (1, False))
        self.assertFalse((self.apps / "apps-to-be-removed").exists())

    def test_a_failed_removal_is_said_the_change_stands_and_the_marker_stays(self):
        body, _ = self.change(works=False)
        self.assertIn("Your passphrase changed.", body["note"])
        self.assertIn("sudo vesselstackctl agent client revoke --all", body["note"])
        self.assertTrue((self.apps / "apps-to-be-removed").exists())

    def test_a_blocked_list_is_said_as_no_working_key(self):
        (self.apps / "apps-blocked").write_text("")
        body, _ = self.change(works=False)
        self.assertIn("No app key works now", body["note"])
        self.assertIn("Remove all apps", body["note"])
        self.assertTrue((self.apps / "apps-blocked").exists())

    def test_never_installed_says_nothing_and_runs_nothing(self):
        (self.apps / "clients.json").unlink()
        body, calls = self.change(works=False)
        self.assertEqual((calls, "note" in body), (0, False))

    def test_a_wrong_current_passphrase_removes_nothing(self):
        token, _ = panel.auth_store().create_device("helm", True)  # the long token needs no current passphrase
        with mock.patch.object(panel.vsauth, "_remove_apps") as remove:
            status, _ = self.request("POST", "/api/auth/passphrase", {"new": self.NEW, "current": "wrong"},
                                     headers={"X-VesselStack-Token": None, "X-VesselStack-Device": token})
        self.assertEqual((status, remove.call_count), (401, 0))
        self.assertFalse((self.apps / "apps-to-be-removed").exists())


class LookupsTests(McpCase):
    def test_the_box_adds_the_option_only_when_ticked(self):
        for extra, expected in (({"with_lookups": True}, ["agent-mcp", "enable", "--with-lookups"]),
                                ({}, ["agent-mcp", "enable"])):
            self.assertEqual(self.send("switch", {"mode": "read", "passphrase": base.PASSPHRASE, **extra})[0], 202)
            self.wait_switch()
            self.assertEqual([a for a in self.ran() if a[1] == "enable"][-1], expected)

    def test_no_other_value_or_route_takes_it(self):
        for payload in ({"mode": "off", "with_lookups": True},
                        {"mode": "read", "passphrase": base.PASSPHRASE, "with_lookups": "yes"}):
            self.assertEqual(self.send("switch", payload)[0], 400, payload)


class ContractTests(unittest.TestCase):
    def test_names_keys_and_days_match_the_helper(self):
        spec = importlib.util.spec_from_file_location("vesselstack_mcp_clients_for_panel",
                                                      ROOT / "agent-mcp" / "mcp_clients.py")
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
        for ours, theirs in ((mcp.NAME, store.NAME), (mcp.TOKEN, store.TOKEN), (mcp.CLIENT_ID, store.CLIENT_ID)):
            self.assertEqual(ours.pattern, theirs.pattern)
        self.assertEqual(mcp.DAYS, store.EXPIRY_DAYS)


if __name__ == "__main__":
    unittest.main()
