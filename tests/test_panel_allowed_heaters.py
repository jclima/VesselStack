"""The Control Panel side of the allowed heaters: who may allow one, the bodies, the outcome sentences and
what the Changes page is told.

Most of it runs against the scripted write service of test_panel_agent_changes, and the last class against
the real one with the fake Home Assistant.  Every name, passphrase and address here is fictional.
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_panel_agent_changes as base  # noqa: E402

ROOT = base.ROOT
sys.path.insert(0, str(ROOT / "agent-write"))
import aw_service  # noqa: E402

panel, changes = base.panel, base.changes
SWITCH = "switch.example_heater"
NAME = "Example heater"
SHA = "d" * 64
SECRET = "a gateway secret that is only ever used here"
FORWARDING = ("X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "Forwarded", "X-Real-IP", "Via")


def view(**extra):
    value = {"entity_id": SWITCH, "name": NAME, "allowed_at": 1_800_000_000.0, "allowed": True, "changed": False,
             "held": False, "device": True, "waiting": False, "found": True, "automation": None}
    value.update(extra)
    return value


def listing(state="ok", allowed=(), **extra):
    value = {"list": state, "max": 12, "statements": list(aw_service.STATEMENTS), "statement_sha256": SHA,
             "notice": "fictional notice", "allowed": list(allowed)}
    value.update(extra)
    return value


def ok(result):
    return {"ok": True, "result": result}


# Only a switch that was read off may be said to be off, or to be kept off.
KEPT_OFF = ("keeps it off", "keeps the heater off", "keeps every heater off", "stays off", "held off")


# No sentence may state that a heater is, stays or will certainly be off.  The pattern leaves "keeps trying to
# switch it off" and "keeps sending off" alone: those say what VesselStack does, not what the heater does.
CLAIMS_OFF = re.compile(
    r"\b(keeps?|keeping|kept|holds?|holding|held) (it |them |the heater |a heater |every heater |each heater |"
    r"heaters |the switch )?off\b|\bstays? off\b|(?<!should )\bturns? off within\b"
    # "heater is off" only as a statement: not "whether a heater is off".
    r"|(?<!whether a )(?<!whether every )(?<!never says the )\bheater is off\b", re.IGNORECASE)
# Every exception, whole.  Each must still be there.
ALLOWED_CLAIMS = (
    # A rule the automation follows.
    "If it runs that long at a time, it stays off until you reset it in the Control Panel.",
    "After it turns off, it stays off at least %d minutes.",
    "To keep it off, remove this automation or use the breaker.",
    # Outcome "removed": the switch was read off.
    "%s is no longer allowed. The heater is off and its automation was removed.",
    # A disabled service, not a heater.
    "will stop now and stay off, including after a restart or Start all.",
    "Disabling keeps it off and preserves its data.",
    "off and keeps it off, including after a restart or Start all.",
)
SENTENCE_FILES = ("control-panel/agent_changes.py", "control-panel/static/app.js", "control-panel/static/index.html",
                  "agent-write/aw_service.py", "agent-write/aw_card.py", "scripts/vesselstackctl")


def sentences(name, text):
    """What a file can say, without comments.  Python: whole literals, so a sentence split over lines is one."""
    if name.endswith(".py"):
        return [node.value for node in ast.walk(ast.parse(text))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    mark = {".js": "//", ".html": "<!--"}.get(Path(name).suffix, "#")
    return [" ".join(line.strip() for line in text.splitlines() if not line.lstrip().startswith(mark))]


def claims(found):
    for said in found:
        for allowed in ALLOWED_CLAIMS:
            said = said.replace(allowed, " ")
        for match in CLAIMS_OFF.finditer(said):
            yield said[max(0, match.start() - 80):match.end() + 40]


class Principle(unittest.TestCase):
    def test_no_file_states_that_a_heater_is_or_stays_off(self):
        everything = []
        for name in SENTENCE_FILES:
            found = sentences(name, (ROOT / name).read_text(encoding="utf-8"))
            everything += found
            with self.subTest(file=name):
                self.assertEqual(list(claims(found)), [])
        for allowed in ALLOWED_CLAIMS:
            self.assertTrue(any(allowed in said for said in everything), allowed)

    def test_the_search_finds_a_split_sentence_and_each_family(self):
        self.assertTrue(list(claims(sentences("x.py", 'a = ("a running heater turns "\n     "off within 4")'))))
        for said in ("VesselStack keeps it off.", "The heater is held off.", "Heaters stay off.", "It stays off."):
            self.assertTrue(list(claims([said])), said)
        for said in ("It should turn off within 4 minutes.", "It keeps trying to switch it off.", "keeps sending off"):
            self.assertEqual(list(claims([said])), [], said)


def stopped(outcome="none", saved=True, record=None):
    return ok({"entity_id": SWITCH, "saved": saved, "outcome": outcome, "record": record})


class Heaters:
    """Mixed into a PanelCase: the scripted write service and a passphrase."""

    CODE = base.PASSPHRASE

    def setUp(self):
        super().setUp()
        changes._NAMES.clear()
        self.service = base.FakeService(self.socket_path)
        self.addCleanup(self.service.close)
        self.service.replies["heaters"] = ok(listing())
        self.service.replies["allow_heater"] = ok(view())
        self.service.replies["disallow_heater"] = stopped()

    def allow_body(self, **extra):
        body = {"entity_id": SWITCH, "name": NAME, "statement_sha256": SHA, "attested": True,
                "confirmation": "ALLOW", "passphrase": self.CODE}
        body.update(extra)
        return {key: value for key, value in body.items() if value is not None}

    def allow(self, headers=None, **extra):
        return self.post("allow-heater", self.allow_body(**extra), headers=headers)

    def stop(self, headers=None, **extra):
        body = dict({"entity_id": SWITCH, "confirmation": "STOP"}, **extra)
        return self.post("disallow-heater", body, headers=headers)

    def watch_passphrase(self):
        """Fails the test if the passphrase or boat code is so much as counted or checked."""
        for target, name in ((panel.LOGIN_THROTTLE, "begin"), (panel.vsauth.AuthStore, "check_passphrase")):
            patcher = mock.patch.object(target, name, side_effect=AssertionError("the passphrase was looked at"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused_unasked(self, headers):
        status, body = self.allow(headers=headers)
        self.assertEqual((status, body.get("reason")), (403, "not_secure"), (headers, body))
        self.assertTrue(body["error"].startswith("Allowing a heater needs a secure connection. Use Secure app "
                                                 "access, or the Control Panel on the boat computer itself."))
        self.assertEqual(self.service.requests, [], headers)
        return body["error"]

    def gateway(self):
        patcher = mock.patch.object(panel.gateway, "configuration", return_value={"secret": SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)


class AllowConnectionTests(Heaters, base.PanelCase):
    def setUp(self):
        super().setUp()
        self.set_passphrase()
        with (self.root / "config" / "control-panel.env").open("a") as settings:
            settings.write("CONTROL_PANEL_ALLOWED_HOSTS=boat.local\n")

    def as_host(self, name):
        port = self.server.server_address[1]
        return {"Host": "%s:%d" % (name, port), "Origin": "http://%s:%d" % (name, port)}

    def test_a_browser_on_the_boat_computer_may(self):
        self.assertTrue(self.overview()["allow_secure"])
        status, body = self.allow()
        self.assertEqual((status, body["message"]),
                         (200, "Example heater is allowed. You still approve each automation for it."), body)
        self.assertEqual(self.allow(headers=self.as_host("localhost"))[0], 200)

    def test_loopback_under_another_host_name_or_forwarded_may_not(self):
        self.watch_passphrase()
        for headers in [self.as_host("boat.local")] + [{name: "192.0.2.1"} for name in FORWARDING]:
            self.refused_unasked(headers)
        overview = self.request("GET", "/api/agent/changes", headers=self.as_host("boat.local"))[1]
        self.assertFalse(overview["allow_secure"])

    def test_the_trusted_gateway_may_and_a_wrong_secret_may_not(self):
        self.gateway()
        through = dict(self.as_host("boat.local"), **{"X-Forwarded-For": "192.0.2.9"})
        self.refused_unasked(dict(through, **{"X-VesselStack-Gateway": "not " + SECRET}))
        trusted = dict(through, **{"X-VesselStack-Gateway": SECRET})
        self.assertEqual(self.allow(headers=trusted)[0], 200)
        self.assertTrue(self.request("GET", "/api/agent/changes", headers=trusted)[1]["allow_secure"])

    def test_a_gateway_header_that_is_not_trusted_is_not_the_boat_computer(self):
        """A preview or stale gateway reaches the panel over loopback, under a loopback name."""
        self.watch_passphrase()
        for configured in (None, {"secret": SECRET}):
            with mock.patch.object(panel.gateway, "configuration", return_value=configured):
                for value in ("not " + SECRET, ""):
                    self.service.requests.clear()
                    self.refused_unasked({"X-VesselStack-Gateway": value})
                self.assertFalse(self.request("GET", "/api/agent/changes",
                                              headers={"X-VesselStack-Gateway": "stale"})[1]["allow_secure"])

    def test_no_origin_no_allow(self):
        self.watch_passphrase()
        status, _ = self.allow(headers={"Origin": None})
        self.assertEqual((status, self.service.requests), (403, []))

    def test_the_strict_sentence_has_no_easy_note(self):
        self.assertNotIn("strict sign-in", self.refused_unasked({"X-Forwarded-For": "192.0.2.1"}))


class EasyAllowTests(base.EasySignInDevice, Heaters, base.PanelCase):
    """Easy sign-in, from a signed-in device elsewhere on the boat network, with the right boat code."""

    CODE = base.EasySignInDevice.CODE

    def test_the_boat_network_may_not_whatever_the_host_says(self):
        overview = self.overview()
        self.assertEqual((overview["secure"], overview["allow_secure"]), (True, False))  # other changes may
        self.service.requests.clear()
        self.watch_passphrase()
        port = self.server.server_address[1]
        for headers in ({}, {"Host": "127.0.0.1:%d" % port}, {"Host": "localhost:%d" % port,
                        "Origin": "http://localhost:%d" % port}, {"X-Forwarded-For": "127.0.0.1"},
                        {"X-VesselStack-Gateway": SECRET}):
            said = self.refused_unasked(headers)
            self.assertIn("Turning on Secure app access switches this boat to strict sign-in.", said)

    def test_a_gateway_secret_from_the_boat_network_is_not_the_gateway(self):
        self.gateway()
        self.watch_passphrase()
        self.refused_unasked({"X-VesselStack-Gateway": SECRET})

    def test_stopping_works_from_the_boat_network_with_no_code(self):
        status, body = self.stop()
        self.assertEqual((status, body["message"]), (200, "switch.example_heater is no longer allowed."), body)
        self.assertEqual(self.service.ops("disallow_heater"), [{"entity_id": SWITCH}])

    def test_stopping_is_no_harder_than_other_changes(self):
        status, _ = self.stop(headers={"X-Forwarded-For": "192.0.2.1"})
        self.assertEqual((status, self.service.requests), (403, []))


class EasyOnTheBoatComputerTests(Heaters, base.PanelCase):
    """Easy sign-in, in a browser on the boat computer itself."""

    CODE = base.EasySignInDevice.CODE

    def setUp(self):
        patcher = mock.patch.object(panel, "_AUTH_STORES", {})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        with (self.root / "config" / "control-panel.env").open("a") as settings:
            settings.write("VESSELSTACK_ACCESS_MODE=easy\n")

    def test_the_boat_code_allows_and_is_named_in_every_refusal(self):
        status, body = self.allow()
        self.assertEqual((status, self.service.requests), (400, []), body)
        self.assertIn("Set a boat code", body["error"])
        panel.auth_store().set_passphrase(self.CODE)
        status, body = self.allow(passphrase="wrong words entirely")
        self.assertEqual((status, body["error"]), (403, "Check your boat code and try again."))
        self.assertEqual(self.service.requests, [])
        self.assertEqual(self.allow()[0], 200)


class AllowBodyTests(Heaters, base.PanelCase):
    def setUp(self):
        super().setUp()
        self.set_passphrase()

    def test_only_the_exact_body_reaches_the_service(self):
        for change in ({"extra": 1}, {"entity_id": None}, {"name": None}, {"name": ""}, {"name": "x" * 81},
                       {"name": 5}, {"entity_id": "light.example"}, {"entity_id": "switch.Ex"},
                       {"statement_sha256": "d" * 63}, {"confirmation": "YES"}, {"attested": False},
                       {"attested": 1}, {"attested": "true"}, {"attested": None}, {"passphrase": None}):
            status, body = self.allow(**change)
            self.assertEqual(status, 400, (change, body))
        self.assertEqual(self.service.requests, [])

    def test_a_wrong_or_unset_passphrase_asks_nothing(self):
        for _ in range(2):
            status, body = self.allow(passphrase="wrong words entirely")
            self.assertEqual(status, 403, body)
            self.assertIn("Control Panel passphrase", body["error"])
        for _ in range(12):
            status, body = self.allow(passphrase="wrong words entirely")
        self.assertEqual(status, 429, body)
        self.assertEqual(self.allow()[0], 429)  # the right one waits too
        self.assertEqual(self.service.requests, [])

    def test_no_passphrase_set(self):
        (self.root / "config" / panel.vsauth.STORE_NAME).unlink()
        with mock.patch.object(panel, "_AUTH_STORES", {}):
            status, body = self.allow()
        self.assertEqual((status, self.service.requests), (400, []), body)
        self.assertIn("before allowing a heater", body["error"])

    def test_the_passphrase_goes_no_further(self):
        with self.assertLogs(level=logging.DEBUG) as captured:
            logging.getLogger("marker").debug("marker")
            status, body = self.allow()
        self.assertEqual(status, 200, body)
        self.assertEqual(self.service.ops("allow_heater"), [{"entity_id": SWITCH, "name": NAME,
                                                             "statement_sha256": SHA, "attested": True}])
        self.assertNotIn(base.PASSPHRASE, str(self.service.requests) + str(body) + "".join(captured.output))

    def test_refusals_say_what_the_service_says(self):
        for code, status in (("precondition", 409), ("changed", 409), ("hash_mismatch", 409), ("too_many", 409),
                             ("target_busy", 409), ("refused_target", 409), ("busy", 503),
                             ("ha_unreachable", 503), ("not_attested", 400), ("bad_request", 400)):
            self.service.replies["allow_heater"] = {"ok": False, "code": code, "message": "Sentence " + code}
            answer, body = self.allow()
            self.assertEqual((answer, body["error"], body["reason"]), (status, "Sentence " + code, code))
            self.assertNotIn("maybe_allowed", body)
        self.service.replies["allow_heater"] = {"ok": False, "code": "forbidden", "message": "Secret"}
        self.assertNotIn("Secret", self.allow()[1]["error"])

    def test_a_list_that_may_have_kept_the_heater_says_so(self):
        self.assertEqual(changes.MAYBE_SAVED, aw_service.MAYBE_SAVED)
        for sentence, maybe in ((aw_service.MAYBE_SAVED, True), (aw_service.NOT_SAVED, False)):
            self.service.replies["allow_heater"] = {"ok": False, "code": "precondition", "message": sentence}
            status, body = self.allow()
            self.assertEqual((status, body["error"], body.get("maybe_allowed", False)), (409, sentence, maybe))

    def test_waits_long_enough_and_then_says_the_result_is_not_known(self):
        self.service.delay["allow_heater"] = 0.5
        with mock.patch.object(changes, "READ_TIMEOUT", 0.2):
            self.assertEqual(self.allow()[0], 200)
        with mock.patch.object(changes, "CHANGE_TIMEOUT", 0.2):
            status, body = self.allow()
        self.assertEqual((status, body["reason"], body["error"], body["maybe_allowed"]),
                         (504, "unknown", changes.ALLOW_UNKNOWN, True))
        self.service.delay = {}
        for reply in ("reset", {"not": "an answer"}, ok(None)):
            self.service.replies["allow_heater"] = reply
            status, body = self.allow()
            self.assertEqual((status, body["reason"], body["maybe_allowed"]), (502, "unknown", True), reply)
        self.service.close()
        Path(self.socket_path).unlink()
        status, body = self.allow()
        self.assertEqual((status, body["reason"]), (503, "stopped"))
        self.assertNotIn("maybe_allowed", body)


class StopTests(Heaters, base.PanelCase):
    def test_takes_a_confirmation_and_no_passphrase(self):
        self.watch_passphrase()
        for body in ({}, {"entity_id": SWITCH}, {"entity_id": SWITCH, "confirmation": "ALLOW"},
                     {"entity_id": SWITCH, "confirmation": "STOP", "passphrase": "x"},
                     {"entity_id": "light.example", "confirmation": "STOP"}):
            self.assertEqual(self.post("disallow-heater", body)[0], 400, body)
        self.assertEqual(self.service.requests, [])
        self.assertEqual(self.stop()[0], 200)
        self.assertEqual(self.service.ops("disallow_heater"), [{"entity_id": SWITCH}])
        self.assertEqual([r["op"] for r in self.service.requests], ["disallow_heater"])  # nothing before it
        self.assertEqual(self.stop(headers={"Origin": None})[0], 403)

    def test_every_outcome_with_the_list_saved_or_not(self):
        self.assertEqual(set(changes.STOPPED), {"none", "removed", "off_unconfirmed", "edited", "unreachable",
                                                "busy", "not_checked"})
        self.assertEqual(set(changes.STOPPED), {"none", "removed", "not_checked", *aw_service.OUTCOMES.values()})
        for outcome, sentence in changes.STOPPED.items():
            said = sentence % SWITCH
            self.service.replies["disallow_heater"] = stopped(outcome)
            status, body = self.stop()
            self.assertEqual((status, body["message"], body["saved"], body["outcome"], body["list"]),
                             (200, said, True, outcome, None), outcome)
            self.service.replies["disallow_heater"] = stopped(outcome, saved=False)
            warning = changes.NOT_SAVED % SWITCH
            expected = warning if outcome == "none" else said + " " + warning
            for state, reply in (("ok", ok(listing("ok"))), ("unsaved", ok(listing("unsaved"))),
                                 (None, "reset"), ("error", ok(listing("error")))):
                self.service.replies["heaters"] = reply
                body = self.stop()[1]
                self.assertEqual((body["message"], body["saved"], body["list"]),
                                 (said if state == "error" else expected, False, state), (outcome, state))

    def assertNothingKeptOff(self, said, note=None):
        for phrase in KEPT_OFF:
            self.assertNotIn(phrase, said.lower(), note)

    def test_no_outcome_says_the_heater_is_off_unless_it_was_read_off(self):
        for outcome, sentence in changes.STOPPED.items():
            self.assertEqual("The heater is off" in sentence, outcome == "removed", outcome)
            if outcome != "removed":
                self.assertNothingKeptOff(sentence, outcome)
        self.assertIn("breaker", changes.STOPPED["off_unconfirmed"])
        for words in ("Check the heater", "Delete the automation in Home Assistant", "remove it here"):
            self.assertIn(words, changes.STOPPED["edited"])

    def test_the_name_is_the_one_last_shown_then_the_records_then_the_switch(self):
        row = dict(base.record(status="applied"), target_name="From the record")
        self.service.replies["disallow_heater"] = stopped("removed", record=row)
        body = self.stop()[1]
        self.assertTrue(body["message"].startswith("From the record is no longer allowed."), body)
        self.assertEqual(body["record"]["status"], "applied")
        self.assertNotIn("snapshot", body["record"])
        self.service.replies["heaters"] = ok(listing(allowed=[view(name="Aft cabin heater")]))
        self.overview()
        self.assertTrue(self.stop()[1]["message"].startswith("Aft cabin heater is no longer allowed."))

    def test_waits_45_seconds_and_anything_short_of_an_answer_is_unknown(self):
        self.service.delay["disallow_heater"] = 0.5
        with mock.patch.object(changes, "READ_TIMEOUT", 0.2):
            self.assertEqual(self.stop()[0], 200)
        with mock.patch.object(changes, "CHANGE_TIMEOUT", 0.2):
            status, body = self.stop()
        self.assertEqual((status, body["reason"], body["error"]), (504, "unknown", changes.STOP_UNKNOWN))
        self.service.delay = {}
        for reply in ("reset", {"not": "an answer"}, ok(None), stopped("made_up")):
            self.service.replies["disallow_heater"] = reply
            status, body = self.stop()
            self.assertEqual((status, body["reason"]), (502, "unknown"), reply)
        self.service.close()
        Path(self.socket_path).unlink()
        status, body = self.stop()
        self.assertEqual((status, body["reason"]), (503, "stopped"))


class OverviewTests(Heaters, base.PanelCase):
    def texts(self, body):
        return " ".join(problem["text"] for problem in body["problems"])

    def test_carries_the_list_and_says_when_automations_cannot_be_known(self):
        entry = view(automation={"id": base.IDENT, "name": "Cabin", "status": "applied", "extra": "no"}, raw="no")
        self.service.replies["heaters"] = ok(listing(allowed=[entry]))
        heaters = self.overview()["heaters"]
        self.assertEqual(heaters["allowed"], [view(automation={"id": base.IDENT, "name": "Cabin",
                                                              "status": "applied"})])
        self.assertEqual((heaters["list"], heaters["automations_known"], heaters["statement_sha256"]),
                         ("ok", True, SHA))
        self.assertEqual(self.service.ops("heaters"), [{}])
        for health in (dict(base.HEALTH, store="error"),
                       dict(base.HEALTH, guard=dict(base.HEALTH["guard"], store="error"))):
            self.service.health = health
            self.assertFalse(self.overview()["heaters"]["automations_known"], health)

    def test_a_failed_heaters_call_hides_nothing_else(self):
        for reply in ("reset", {"ok": False, "code": "precondition", "message": "x"}, ok([]), ok({"list": "?"})):
            self.service.replies["heaters"] = reply
            body = self.overview()
            self.assertIsNone(body["heaters"], reply)
            self.assertEqual((body["service"]["state"], body["complete"], len(body["proposals"])),
                             ("running", True, 1), reply)

    def test_problem_lines(self):
        self.assertEqual(self.overview()["problems"], [])
        for state, words in (("error", changes.LIST_UNREADABLE), ("unsaved", changes.LIST_UNSAVED)):
            self.service.health = dict(base.HEALTH, heaters={"list": state, "allowed": 0})
            self.assertIn(words, self.texts(self.overview()), state)
        self.service.health = dict(base.HEALTH)
        self.service.records = [base.record(status="applied", heater_allowed=False)]
        body = self.overview()
        self.assertIs(body["proposals"][0]["heater_allowed"], False)
        self.assertIn("An automation exists for a heater that is not allowed: switch.example_heater. VesselStack "
                      "gives it no permit and, while its write service can reach Home Assistant, tries to switch it "
                      "off. Check the heater. Allow the heater, or remove the automation.", self.texts(body))
        for row in (base.record(status="pending", heater_allowed=False),
                    base.record(status="applied", heater_allowed=True),
                    base.record("other", "applied", heater_allowed=None)):
            self.service.records = [row]
            self.assertNotIn("not allowed", self.texts(self.overview()), row["status"])

    def test_problem_lines_do_not_call_an_unconfirmed_or_edited_heater_off(self):
        guard = base.record()["guard"]
        for extra, words in (({"result": "edited"}, "Delete it in Home Assistant, then remove it here."),
                             ({"guard": dict(guard, off_failed=1)}, "Check the heater now."),
                             ({"guard": dict(guard, guard_note="lost")}, "Check the heater now.")):
            self.service.records = [base.record(status="applied", heater_allowed=False, **extra)]
            said = self.texts(self.overview())
            self.assertIn("not allowed: switch.example_heater.", said)
            self.assertIn(words, said, extra)
            self.assertNothingKeptOff(said, extra)

    def assertNothingKeptOff(self, said, note=None):
        for phrase in KEPT_OFF:
            self.assertNotIn(phrase, said.lower(), note)

    def test_no_sentence_or_problem_line_says_a_heater_is_kept_off(self):
        for name, value in vars(changes).items():
            values = value.values() if isinstance(value, dict) else [value]
            for said in values:
                if name.isupper() and isinstance(said, str):
                    self.assertNothingKeptOff(said, name)
        guard = {"alive": False, "ok": False, "store": "error"}
        for health in ({"token": "rejected", "ha": "unreachable", "store": "error", "guard": guard,
                        "heaters": {"list": "error"}}, {"heaters": {"list": "unsaved"}}, {}):
            for state in ("running", "stopped", "unknown", "no_token"):
                for line in changes._problems(state, {"token": "set"}, health, False):
                    self.assertNothingKeptOff(line["text"], (state, health))
        self.assertEqual(changes.LIST_UNREADABLE,
                         "The list of allowed heaters could not be read, so no heater is allowed and VesselStack "
                         "permits no automation to run one. Check every heater now. Allow each heater again.")
        self.assertEqual(changes.STOPPED["busy"],
                         "%s is no longer allowed. Its automation is being worked on and was not removed. "
                         "VesselStack gives it no permit and keeps trying to switch it off. Check the heater now. "
                         "Remove the automation below.")

    def test_nothing_about_the_old_setting(self):
        self.service.health = dict(base.HEALTH, limited_loads="off")
        self.assertNotIn("LIMITED_LOADS", self.texts(self.overview()))

    def test_candidates(self):
        offered = {"entity_id": SWITCH, "name": "<b>x</b>", "state": "off", "allowed": False, "automation": None,
                   "device_id": "no"}
        self.service.replies["heaters"] = ok(listing(candidates=[offered], candidates_truncated=True))
        status, body = self.request("GET", "/api/agent/changes/heater-candidates")
        self.assertEqual((status, body["truncated"], body["statement_sha256"]), (200, True, SHA), body)
        self.assertEqual(body["candidates"], [{"entity_id": SWITCH, "name": "<b>x</b>", "state": "off",
                                               "allowed": False, "automation": None}])
        self.assertEqual(self.service.ops("heaters"), [{"candidates": True}])
        self.service.replies["heaters"] = {"ok": False, "code": "ha_unreachable", "message": "Slow."}
        self.assertEqual(self.request("GET", "/api/agent/changes/heater-candidates"),
                         (503, {"error": "Slow.", "reason": "ha_unreachable"}))
        status, _ = self.request("GET", "/api/agent/changes/heater-candidates",
                                 headers={"X-VesselStack-Token": None})
        self.assertEqual(status, 401)


class RealServiceTests(base.PanelCase):
    """The routes against agent-write's own socket server, with the fake Home Assistant behind it."""

    def setUp(self):
        super().setUp()
        changes._NAMES.clear()
        sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
        import agent_write_rig as rig
        import aw_server
        self.rig_module, self.rig = rig, rig.Rig(self)
        api = aw_server.Api(self.rig.service, self.rig.store, ha=self.rig.client)
        writer = aw_server.Server(self.socket_path, api, {1001}, {0}, peer_uid=lambda _c: 0)
        writer.open()
        stop = threading.Event()
        thread = threading.Thread(target=writer.serve, args=(stop,), daemon=True)
        thread.start()
        self.addCleanup(writer.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        self.set_passphrase()

    def test_stop_allowing_then_allow_again(self):
        rig = self.rig_module
        ident = self.rig.submit()["id"]
        row = next(r for r in self.overview()["proposals"] if r["id"] == ident)
        self.assertEqual(self.post("approve", self.approval(row))[0], 200)
        entry, = self.overview()["heaters"]["allowed"]
        self.assertEqual((entry["entity_id"], entry["automation"]["status"]), (rig.HEATER, "applied"))
        self.rig.on()
        status, body = self.post("disallow-heater", {"entity_id": rig.HEATER, "confirmation": "STOP"})
        self.assertEqual((status, body["outcome"], body["saved"], body["record"]["status"]),
                         (200, "removed", True, "undone"), body)
        self.assertEqual(body["message"],
                         "Cabin heater is no longer allowed. The heater is off and its automation was removed.")
        self.assertEqual(self.overview()["heaters"]["allowed"], [])
        found = self.request("GET", "/api/agent/changes/heater-candidates")[1]
        choice = next(c for c in found["candidates"] if c["entity_id"] == rig.HEATER)
        status, body = self.post("allow-heater", {
            "entity_id": rig.HEATER, "name": choice["name"], "statement_sha256": found["statement_sha256"],
            "attested": True, "confirmation": "ALLOW", "passphrase": base.PASSPHRASE})
        self.assertEqual((status, body["heater"]["allowed"], body["heater"]["waiting"]), (200, True, False), body)
        self.assertEqual([e["entity_id"] for e in self.overview()["heaters"]["allowed"]], [rig.HEATER])


if __name__ == "__main__":
    unittest.main()
