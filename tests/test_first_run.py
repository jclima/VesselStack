#!/usr/bin/env python3
"""The Home "Finish setup" checklist: states, bounded checks, and the absence of secrets. All names are fictional."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vesselstack_first_run", ROOT / "control-panel/first_run.py")
assert SPEC and SPEC.loader
first_run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(first_run)

BACKED_UP = {"last_backup_at": 1760000000, "state": "ok", "message": ""}
NO_BACKUP = {"last_backup_at": None, "state": "none", "message": "No backup has been made yet."}


class AuthRefused(ValueError):
    pass


def checklist(passphrase=True, backup=BACKED_UP, claim=first_run.DONE, signalk="ok"):
    first_run.forget_cache()

    def value(item):
        def call():
            if isinstance(item, BaseException):
                raise item
            return item
        return call

    return first_run.build(passphrase_set=value(passphrase), backup=value(backup), claim=value(claim),
                           signalk=value(signalk), wait=5)


def states(result):
    return {step["id"]: step["state"] for step in result["steps"]}


class ChecklistStateTests(unittest.TestCase):
    def tearDown(self) -> None:
        first_run.forget_cache()

    def test_everything_done_is_complete_and_has_no_actions(self) -> None:
        result = checklist()
        self.assertTrue(result["complete"])
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(set(states(result).values()), {"done"})
        self.assertTrue(all(step["action"] is None for step in result["steps"]))

    def test_each_step_can_be_to_do_with_exactly_one_action(self) -> None:
        result = checklist(passphrase=False, backup=NO_BACKUP, claim=first_run.TODO, signalk="needs_token")
        self.assertEqual(states(result), {"passphrase": "todo", "accounts": "todo", "signalk": "todo", "backup": "todo", "reading": "unknown"})
        self.assertFalse(result["complete"])
        self.assertEqual(result["remaining"], 5)  # a step that could not be checked is not finished
        for step in result["steps"]:
            self.assertIn(step["action"]["kind"], {"link", "instruction"}, step["id"])
        links = {step["id"]: step["action"].get("tab") for step in result["steps"] if step["action"]["kind"] == "link"}
        self.assertEqual(links, {"passphrase": "settings", "accounts": "apps", "backup": "backups", "reading": "setup"})
        passphrase = next(step for step in result["steps"] if step["id"] == "passphrase")
        self.assertEqual(passphrase["action"]["anchor"], "signin-card", "the link lands on the sign-in card, not the top of Settings")

    def test_signalk_token_that_needs_a_terminal_says_so_and_shows_the_command(self) -> None:
        for word in ("needs_token", "rejected"):
            step = next(item for item in checklist(signalk=word)["steps"] if item["id"] == "signalk")
            self.assertEqual(step["state"], "todo")
            self.assertEqual(step["action"]["kind"], "instruction")
            self.assertEqual(step["action"]["command"], "sudo vesselstackctl signalk-token request")
            self.assertIn("terminal", step["action"]["text"])

    def test_pending_signalk_request_points_at_the_approval_screen_without_a_command(self) -> None:
        step = next(item for item in checklist(signalk="pending")["steps"] if item["id"] == "signalk")
        self.assertEqual(step["state"], "todo")
        self.assertNotIn("command", step["action"])
        self.assertIn("Access Requests", step["action"]["text"])
        self.assertIn("NEVER", step["action"]["text"])

    def test_a_check_that_cannot_run_is_could_not_check_never_a_guess(self) -> None:
        result = checklist(passphrase=RuntimeError("store unreadable"), backup=RuntimeError("disk"), claim=first_run.UNKNOWN,
                           signalk="unknown")
        self.assertEqual(set(states(result).values()), {"unknown"})
        self.assertFalse(result["complete"])
        self.assertTrue(all(step["action"] for step in result["steps"]))

    def test_unmounted_backup_drive_is_could_not_check(self) -> None:
        result = checklist(backup={"last_backup_at": None, "state": "unknown", "message": "The backup drive is not mounted, so backups cannot be saved or checked."})
        step = next(item for item in result["steps"] if item["id"] == "backup")
        self.assertEqual(step["state"], "unknown")
        self.assertIn("not mounted", step["detail"])

    def test_the_reading_step_comes_from_the_one_signalk_probe(self) -> None:
        self.assertEqual(states(checklist(signalk="ok"))["reading"], "done")
        self.assertEqual(states(checklist(signalk="ok_other"))["reading"], "done")
        for word in ("unknown", "needs_token", "rejected", "pending", "unconfigured"):
            self.assertEqual(states(checklist(signalk=word))["reading"], "unknown", word)
        self.assertEqual(states(checklist(signalk="ok_empty"))["signalk"], "done", "an answer with no battery data still proves the access works")
        self.assertNotIn("reading", states(checklist(signalk="ok_empty")), "no reading seen and none to wait for: the step is left out, like Nothing to claim")
        detail = next(step["detail"] for step in checklist(signalk="ok")["steps"] if step["id"] == "reading")
        self.assertIn("battery", detail, "the wording says what was actually checked")

    def test_a_service_nothing_to_claim_hides_the_accounts_step(self) -> None:
        result = checklist(claim=first_run.classify_claim(0, "Nothing to claim: no managed Signal K or Home Assistant owner account to check.\n"))
        self.assertNotIn("accounts", states(result))
        self.assertTrue(result["complete"])

    def test_the_done_wording_names_only_what_was_checked(self) -> None:
        both = first_run.classify_claim(0, "Signal K         claimed: an owner account exists (x)\nHome Assistant   claimed: an owner account exists (y)\n")
        one = first_run.classify_claim(0, "Home Assistant   claimed: an owner account exists (y)\n")
        both_detail = next(s["detail"] for s in checklist(claim=both)["steps"] if s["id"] == "accounts")
        one_detail = next(s["detail"] for s in checklist(claim=one)["steps"] if s["id"] == "accounts")
        self.assertEqual(both_detail, "Owner account found for Signal K and Home Assistant.")
        self.assertEqual(one_detail, "Owner account found for Home Assistant.")
        self.assertNotIn("Signal K", one_detail)
        self.assertNotIn("Both", one_detail)

    def test_unconfigured_signalk_links_to_settings(self) -> None:
        step = next(item for item in checklist(signalk="unconfigured")["steps"] if item["id"] == "signalk")
        self.assertEqual((step["state"], step["action"]), ("unknown", {"kind": "link", "tab": "settings", "label": "Choose the Signal K address in Settings"}))

    def test_response_never_carries_a_secret_or_raw_output(self) -> None:
        marker = "token-abc123-do-not-leak"
        first_run.forget_cache()
        result = first_run.build(passphrase_set=lambda: True, backup=lambda: dict(BACKED_UP, path="/media/" + marker),
                                 claim=lambda: first_run.classify_claim(1, "Signal K UNCLAIMED http://192.0.2.7:3000 " + marker),
                                 signalk=lambda: "needs_token", wait=5)
        self.assertNotIn(marker, json.dumps(result))
        self.assertNotIn("192.0.2.7", json.dumps(result))

    def test_slow_results_are_reused_briefly(self) -> None:
        calls = []
        first_run.forget_cache()

        def claim():
            calls.append(1)
            return first_run.DONE

        args = dict(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=claim, signalk=lambda: "ok", wait=5)
        first_run.build(**args)
        first_run.build(**args)
        self.assertEqual(len(calls), 1)

    def test_a_slow_check_is_cut_off_at_the_deadline(self) -> None:
        started = time.monotonic()
        result = first_run.slow_checks(lambda: time.sleep(3) or first_run.DONE, lambda: "ok", deadline=0.2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result, {"claim": {"state": first_run.UNKNOWN, "names": [], "skipped": []}, "signalk": "ok"})

    def test_fast_steps_return_at_once_and_slow_ones_say_checking_until_they_settle(self) -> None:
        import threading
        first_run.forget_cache()
        release = threading.Event()

        def slow_claim():
            release.wait(5)
            return first_run.DONE

        def build():
            return first_run.build(passphrase_set=lambda: True, backup=lambda: NO_BACKUP, claim=slow_claim,
                                   signalk=lambda: (release.wait(5), "ok")[1], wait=0)

        started = time.monotonic()
        first = build()
        self.assertLess(time.monotonic() - started, 1, "the response does not wait for the slow checks")
        self.assertTrue(first["checking"])
        self.assertFalse(first["complete"])
        self.assertEqual(states(first), {"passphrase": "done", "accounts": "checking", "signalk": "checking", "backup": "todo", "reading": "checking"})
        self.assertEqual(build()["checking"], True)
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and build()["checking"]:
            time.sleep(0.02)
        settled = build()
        self.assertFalse(settled["checking"])
        self.assertEqual(states(settled), {"passphrase": "done", "accounts": "done", "signalk": "done", "backup": "todo", "reading": "done"})

    def test_only_one_background_job_runs_at_a_time(self) -> None:
        import threading
        first_run.forget_cache()
        release, calls = threading.Event(), []

        def claim():
            calls.append(1)
            release.wait(5)
            return first_run.DONE

        for _ in range(4):
            first_run.build(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=claim, signalk=lambda: "ok", wait=0)
        time.sleep(0.1)
        self.assertEqual(len(calls), 1)
        release.set()


class ClaimClassificationTests(unittest.TestCase):
    def state(self, code, text):
        return first_run.classify_claim(code, text)["state"]

    def test_documented_exit_codes(self) -> None:
        self.assertEqual(first_run.classify_claim(0, "Signal K         claimed: an owner account exists (x)\n"), {"state": "done", "names": ["Signal K"], "skipped": []})
        self.assertEqual(self.state(1, "Home Assistant   UNCLAIMED: the first visitor becomes the owner.\n"), "todo")
        self.assertEqual(self.state(1, "Signal K         SECURITY OFF: anyone on the network can change settings.\n"), "todo")
        self.assertEqual(self.state(2, "Home Assistant   unknown: could not read the claim status\n"), "unknown")
        self.assertEqual(self.state(3, "claim could not read the VesselStack settings; run with sudo\n"), "unknown")
        self.assertEqual(self.state(124, ""), "unknown")
        self.assertEqual(self.state(127, ""), "unknown")

    def test_nothing_to_claim_is_not_done_and_not_a_guess(self) -> None:
        text = "Nothing to claim: no managed Signal K or Home Assistant owner account to check.\n"
        self.assertEqual(self.state(0, text), "na")
        self.assertEqual(self.state(0, ""), "unknown", "empty output is not a result")

    def test_existing_signalk_mode_names_only_home_assistant(self) -> None:
        # With an existing Signal K server the tool skips it, so only Home Assistant is named and checked.
        result = first_run.classify_claim(0, "Home Assistant   claimed: an owner account exists (http://127.0.0.1:8123)\n")
        self.assertEqual(result, {"state": "done", "names": ["Home Assistant"], "skipped": []})

    def test_a_service_the_tool_names_but_did_not_claim_is_never_done(self) -> None:
        self.assertEqual(self.state(0, "Signal K         claimed: ok\nHome Assistant   unknown: could not read\n"), "unknown")

    def test_exit_one_without_an_unclaimed_line_is_not_a_guess(self) -> None:
        self.assertEqual(self.state(1, "something else went wrong\n"), "unknown")

    NATIVE = "Signal K         not checked (native server): if it has no admin account yet, the first visitor becomes the owner\n"

    def test_the_retired_component_is_read_the_way_the_tool_reads_it(self) -> None:
        for raw in ("heimdall", "mosquitto,heimdall", "mosquitto, heimdall ", "hei mdall", " heimdall,", "heim\tdall"):
            self.assertTrue(first_run.lists_retired_component(raw), raw)
        for raw in ("", None, "homeassistant", "heimdall2", "mosquitto heimdall", "heimdall-x"):
            self.assertFalse(first_run.lists_retired_component(raw), raw)

    def test_native_signalk_is_outside_what_is_checked_and_never_reported_as_claimed(self) -> None:
        result = first_run.classify_claim(0, self.NATIVE + "Home Assistant   claimed: an owner account exists (x)\n")
        self.assertEqual(result, {"state": "done", "names": ["Home Assistant"], "skipped": ["Signal K"]})
        self.assertEqual(self.state(0, self.NATIVE), "na", "nothing was checked at all: the step is left out")
        self.assertEqual(self.state(1, self.NATIVE + "Home Assistant   UNCLAIMED: the first visitor becomes the owner.\n"), "todo")
        self.assertEqual(self.state(2, self.NATIVE + "Home Assistant   unknown: could not read\n"), "unknown")
        self.assertEqual(self.state(124, ""), "unknown")

    def test_native_signalk_with_home_assistant_claimed_completes_the_card_and_says_what_was_not_checked(self) -> None:
        claim = first_run.classify_claim(0, self.NATIVE + "Home Assistant   claimed: an owner account exists (x)\n")
        result = checklist(claim=claim)
        self.assertTrue(result["complete"])
        detail = next(s["detail"] for s in result["steps"] if s["id"] == "accounts")
        self.assertEqual(detail, "Owner account found for Home Assistant. Signal K is run separately, so its owner account was not checked.")
        self.assertNotIn("accounts", states(checklist(claim=first_run.classify_claim(0, self.NATIVE))))


class ClaimRunnerTests(unittest.TestCase):
    def script(self, body: str) -> Path:
        directory = Path(tempfile.mkdtemp(prefix="vesselstack-first-run-"))
        path = directory / "ctl"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def test_runs_claim_and_returns_code_and_text(self) -> None:
        ctl = self.script('[ "$1" = claim ] && [ $# -eq 1 ] || exit 9\necho "Signal K claimed: ok"\nexit 0\n')
        self.assertEqual(first_run.run_claim(ctl, dict(os.environ)), (0, "Signal K claimed: ok\n"))

    def test_timeout_kills_the_group_and_returns_quickly(self) -> None:
        ctl = self.script("sleep 30 &\nsleep 30\n")
        started = time.monotonic()
        self.assertEqual(first_run.run_claim(ctl, dict(os.environ), timeout=0.3), (124, ""))
        self.assertLess(time.monotonic() - started, 5)

    def test_missing_tool_is_could_not_check(self) -> None:
        self.assertEqual(first_run.run_claim(Path("/nonexistent/vesselstackctl"), dict(os.environ)), (127, ""))


class StaleAndReadingTests(unittest.TestCase):
    def tearDown(self) -> None:
        first_run.forget_cache()

    def test_an_expired_but_settled_result_keeps_a_finished_card_hidden_while_it_refreshes(self) -> None:
        import threading
        first_run.forget_cache()
        clock, release, calls = [0.0], threading.Event(), []

        def claim():
            calls.append(1)
            if len(calls) > 1:
                release.wait(5)
            return first_run.DONE

        def build():
            return first_run.build(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=claim, signalk=lambda: "ok",
                                   now=lambda: clock[0], wait=5 if not calls else 0)

        first = build()
        self.assertTrue(first["complete"])
        self.assertFalse(first["checking"])
        clock[0] = first_run.CACHE_SECONDS + 5  # expired
        again = build()
        self.assertTrue(again["complete"], "the old result still answers")
        self.assertTrue(again["checking"], "the page is told a refresh is running")
        self.assertNotIn("checking", set(states(again).values()))
        self.assertEqual(again["remaining"], 0)
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len(calls) < 2:
            time.sleep(0.02)
        self.assertEqual(len(calls), 2, "the refresh did start")

    def test_an_expired_result_that_turns_bad_reopens_the_card_after_the_refresh(self) -> None:
        first_run.forget_cache()
        clock = [0.0]
        outcomes = [first_run.DONE, first_run.TODO]

        def build():
            return first_run.build(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=lambda: outcomes[0], signalk=lambda: "ok",
                                   now=lambda: clock[0], wait=5)

        self.assertTrue(build()["complete"])
        outcomes.pop(0)
        clock[0] = 100.0
        build()  # starts the refresh and answers from the old result
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and build()["checking"]:
            time.sleep(0.02)
        self.assertFalse(build()["complete"])

    def test_a_first_ever_read_shows_checking_steps(self) -> None:
        import threading
        first_run.forget_cache()
        release = threading.Event()
        result = first_run.build(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=lambda: (release.wait(5), first_run.DONE)[1],
                                 signalk=lambda: "ok", wait=0)
        release.set()
        self.assertTrue(result["checking"])
        self.assertFalse(result["complete"])
        self.assertEqual(states(result), {"passphrase": "done", "accounts": "checking", "signalk": "checking", "backup": "done", "reading": "checking"})

    def test_forgetting_the_cache_makes_the_next_read_a_first_read(self) -> None:
        import threading
        self.assertTrue(checklist()["complete"])
        first_run.forget_cache()
        release = threading.Event()
        result = first_run.build(passphrase_set=lambda: True, backup=lambda: BACKED_UP, claim=lambda: (release.wait(5), first_run.DONE)[1],
                                 signalk=lambda: "ok", wait=0)
        release.set()
        self.assertIn("checking", set(states(result).values()))

    def test_ok_empty_with_another_reading_is_done(self) -> None:
        result = checklist(signalk="ok_other")
        self.assertTrue(result["complete"])
        detail = next(s["detail"] for s in result["steps"] if s["id"] == "reading")
        self.assertIn("at least one reading", detail)
        self.assertNotIn("battery", detail, "it claims only what was checked")

    def test_ok_empty_with_no_reading_omits_the_step_and_the_card_can_complete(self) -> None:
        result = checklist(signalk="ok_empty")
        self.assertNotIn("reading", states(result))
        self.assertTrue(result["complete"])
        detail = next(s["detail"] for s in result["steps"] if s["id"] == "signalk")
        self.assertIn("No readings were seen yet. Open Boat data to check.", detail)


class SignalKProbeTests(unittest.TestCase):
    def probe(self, settings, outcome, pending=False, outcome_body=None):
        seen = []
        outcome_body = {} if outcome_body is None else outcome_body

        def read_feed(endpoint, path, token, expected, limit, empty_when_missing=False):
            seen.append((endpoint, path, token, empty_when_missing))
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome_body

        result = first_run.probe_signalk(settings, read_feed, lambda url: ("http", "127.0.0.1", 3000, ""), "/battery", 1024, AuthRefused, lambda: pending)
        return result, seen

    def test_outcomes(self) -> None:
        url = {"SIGNALK_URL": "http://127.0.0.1:3000"}
        self.assertEqual(self.probe(url, None)[0], "ok_empty")
        self.assertEqual(self.probe(url, None, outcome_body={"0": {"voltage": {}}})[0], "ok")
        self.assertEqual(self.probe(url, AuthRefused())[0], "needs_token")
        self.assertEqual(self.probe(url, AuthRefused(), pending=True)[0], "pending")
        self.assertEqual(self.probe(dict(url, SIGNALK_READ_TOKEN="saved"), AuthRefused())[0], "rejected")
        self.assertEqual(self.probe(url, OSError("down"))[0], "unknown")
        self.assertEqual(self.probe({}, None)[0], "unconfigured")

    READINGS = (("/engine", False), ("/wind", True), ("/depth", True))

    def probe_readings(self, replies, budget=8.0, clock=None):
        """``replies`` maps a path to a body or an exception; the battery path is always empty."""
        seen = []

        def read_feed(endpoint, path, token, expected, limit, empty_when_missing=False):
            seen.append(path)
            reply = replies.get(path, {})
            if isinstance(reply, BaseException):
                raise reply
            return reply

        kwargs = {"clock": clock} if clock else {}
        word = first_run.probe_signalk({"SIGNALK_URL": "http://127.0.0.1:3000", "SIGNALK_READ_TOKEN": "saved"}, read_feed,
                                       lambda url: "endpoint", "/battery", 1024, AuthRefused, lambda: False,
                                       reading_paths=self.READINGS, budget=budget, **kwargs)
        return word, seen

    def test_an_empty_battery_answer_asks_the_narrow_reading_paths_in_turn_until_one_has_a_value(self) -> None:
        self.assertEqual(self.probe_readings({"/wind": {"value": 4.2}}), ("ok_other", ["/battery", "/engine", "/wind"]))
        self.assertEqual(self.probe_readings({"/engine": {"main": {}}})[0], "ok_other", "a non-empty engine subtree counts")
        self.assertEqual(self.probe_readings({}), ("ok_empty", ["/battery", "/engine", "/wind", "/depth"]))
        self.assertEqual(self.probe_readings({"/wind": {"value": None}, "/depth": {"meta": {}}})[0], "ok_empty", "a leaf with no value is no reading")
        self.assertEqual(self.probe_readings({"/battery": {"0": {}}})[1], ["/battery"], "battery data needs no further request")

    def test_a_failing_extra_request_is_no_reading_not_a_failed_check(self) -> None:
        self.assertEqual(self.probe_readings({"/engine": OSError("down")}), ("ok_empty", ["/battery", "/engine"]))
        self.assertEqual(self.probe_readings({"/engine": AuthRefused()})[0], "ok_empty")

    def test_the_extra_requests_stop_at_the_time_budget(self) -> None:
        ticks = iter([0.0, 0.0, 9.0, 9.0, 9.0, 9.0])
        word, seen = self.probe_readings({"/wind": {"value": 1}}, clock=lambda: next(ticks))
        self.assertEqual((word, seen), ("ok_empty", ["/battery", "/engine"]))

    def test_one_narrow_get_with_the_saved_token_and_nothing_else(self) -> None:
        result, seen = self.probe({"SIGNALK_URL": "http://127.0.0.1:3000", "SIGNALK_READ_TOKEN": "saved"}, None)
        self.assertEqual(seen, [(("http", "127.0.0.1", 3000, ""), "/battery", "saved", True)])

    def test_an_unset_system_root_means_the_real_root_never_the_working_directory(self) -> None:
        for unset in ("", None):
            path = first_run.pending_request_path(unset)
            self.assertTrue(path.is_absolute(), path)
            self.assertEqual(path, Path("/var/lib/vesselstack/signalk-token/pending.json"))
        with tempfile.TemporaryDirectory() as cwd:
            directory = Path(cwd) / "var/lib/vesselstack/signalk-token"
            directory.mkdir(parents=True)
            (directory / "pending.json").write_text("{}")
            previous = os.getcwd()
            os.chdir(cwd)
            try:
                self.assertFalse(first_run.pending_request_path("").is_relative_to(cwd))
            finally:
                os.chdir(previous)

    def test_pending_request_is_a_file_check_only(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(first_run.pending_request_exists(root))
            directory = Path(root) / "var/lib/vesselstack/signalk-token"
            directory.mkdir(parents=True)
            (directory / "pending.json").write_text("{}")
            self.assertTrue(first_run.pending_request_exists(root))


if __name__ == "__main__":
    unittest.main()
