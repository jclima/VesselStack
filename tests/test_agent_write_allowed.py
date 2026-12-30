#!/usr/bin/env python3
"""Only the heaters the owner allowed are proposed, approved, installed or given a permit.  All data is
fictional."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "agent-write", ROOT / "tests" / "fixtures"):
    sys.path.insert(0, str(_path))
import agent_write_rig as rig
import aw_guard
import aw_heaters
import aw_server
import aw_service
import aw_store

HEATER, LOAD = rig.HEATER, rig.LOAD
DEVICE = "device-cabin_heater"


def positive_permits(r, ident):
    name = "sensor.vesselstack_agent_permit_" + ident[:12]
    return [c for c in r.calls("POST", "/api/states/" + name) if int(c["body"]["state"]) > 0]


class Case(rig.Case):
    def running(self, **kwargs):
        """An applied heater row, switched on, with a live permit."""
        r = self.rig(sensor="38", **kwargs)
        ident = r.apply()
        r.run(30)
        r.on()
        r.run(30)
        self.assertGreater(r.permit(ident), 0)
        return r, ident

    def never_again(self, r, ident, seconds=600):
        before = len(positive_permits(r, ident))
        r.run(seconds)
        self.assertEqual((len(positive_permits(r, ident)), r.permit(ident)), (before, 0))


class Enforcement(Case):
    def test_nothing_is_allowed_without_a_list(self):
        r = self.rig(allowed=())
        message = self.refused("heater_not_allowed", r.submit)
        self.assertIn("Boat Chat cannot allow it.", message)
        self.assertLessEqual(len(message), 300)
        self.assertEqual(r.service.list(), [])
        self.assertEqual(r.row(r.apply(rig.other_payload()))["status"], "applied")

    def test_a_refused_name_is_refused_as_such_and_not_offered_for_allowing(self):
        r = self.rig(allowed=())
        r.ha.set_state("switch.diesel_heater", "off", {"friendly_name": "Diesel heater"})
        self.refused("refused_target", r.submit, rig.heater_payload(target_entity="switch.diesel_heater"))

    def test_removed_from_the_list_between_submit_and_approve(self):
        r = self.rig()
        row = r.submit()
        r.heaters.remove(HEATER)
        self.refused("heater_not_allowed", r.approve, row)
        self.assertEqual((r.row(row["id"])["status"], r.calls("POST", rig.CONFIG)), ("pending", []))

    def test_removed_between_the_check_and_the_transition(self):
        r = self.rig()
        row = r.submit()
        real = r.service._check_device

        def removed_meanwhile(*args, **kwargs):
            found = real(*args, **kwargs)
            r.heaters.remove(HEATER)
            return found

        r.service._check_device = removed_meanwhile
        self.refused("heater_not_allowed", r.approve, row)
        self.assertEqual((r.row(row["id"])["status"], r.calls("POST", rig.CONFIG)), ("pending", []))

    def test_removed_after_the_approval_is_not_installed(self):
        r = self.rig()
        row = r.submit()
        real = r.store.transition

        def transition(ident, source, target, **kwargs):
            done = real(ident, source, target, **kwargs)
            if target == "approved":
                r.heaters.remove(HEATER)
            return done

        r.store.transition = transition
        self.refused("heater_not_allowed", r.approve, row)
        self.assertEqual((r.row(row["id"])["status"], r.row(row["id"])["result"]), ("failed", "heater_not_allowed"))
        self.assertEqual(r.calls("POST", rig.CONFIG), [])

    def test_no_reset_for_a_heater_that_is_not_allowed(self):
        r, ident = self.running()
        r.store.latch(ident)
        r.ha.set_state(HEATER, "off")
        r.heaters.remove(HEATER)
        self.refused("heater_not_allowed", r.service.reset_limit, ident)
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_no_other_rule_on_a_listed_switch(self):
        r = self.rig(allowed=())
        r.ha.set_state(LOAD, "off", {"friendly_name": "Plug 1"})
        row = r.submit(rig.other_payload(name="Plug below 40"))
        r.heaters.add(LOAD, None, "Plug 1", 1.0)
        self.refused("refused_target", r.approve, row)
        self.refused("refused_target", r.submit, rig.other_payload(name="Another rule"))
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def test_rows_say_whether_the_heater_is_allowed(self):
        r = self.rig()
        heater, other = r.apply(), r.apply(rig.other_payload())
        self.assertEqual((r.service.get(heater)["heater_allowed"], r.service.get(other)["heater_allowed"]),
                         (True, None))
        r.heaters.remove(HEATER)
        self.assertIs(r.service.get(heater)["heater_allowed"], False)

    def test_health_follows_the_list_and_not_the_old_setting(self):
        r = self.rig()
        with mock.patch.dict(os.environ, {"AGENT_WRITE_LIMITED_LOADS": "off"}):
            health = r.service.health()
        self.assertEqual((health["limited_loads"], health["heaters"]), ("on", {"list": "ok", "allowed": 1}))
        r.disallow()
        health = r.service.health()
        self.assertEqual((health["limited_loads"], health["heaters"]), ("off", {"list": "ok", "allowed": 0}))


class Guarding(Case):
    def test_an_older_store_without_a_list_is_held_then_resumes(self):
        r, ident = self.running()
        os.unlink(r.list_path)
        r.boot()
        r.guard.tick()
        self.assertEqual(r.ha.state(HEATER), "off")
        self.never_again(r, ident)
        self.assertEqual(r.row(ident)["status"], "applied")
        r.allow()
        r.run(60)
        self.assertGreater(r.permit(ident), 0)

    def test_a_damaged_list_holds_every_heater(self):
        r, ident = self.running()
        r.list_path.write_text("{")
        r.boot()
        r.guard.tick()
        self.assertEqual(r.ha.state(HEATER), "off")
        self.never_again(r, ident)

    def test_the_list_changing_between_the_decision_and_the_post(self):
        r, ident = self.running()
        real = r.guard._post

        def post(mem, value):
            if value:
                r.heaters.remove(HEATER)
            return real(mem, value)

        r.guard._post = post
        r.clocks.advance(90)
        before = len(positive_permits(r, ident))
        r.guard.tick()
        self.assertEqual((len(positive_permits(r, ident)), r.permit(ident)), (before, 0))

    def test_stop_allowing_waits_for_a_post_under_way_and_ends_at_zero(self):
        r, ident = self.running()
        entered, release = threading.Event(), threading.Event()
        real = r.client.post_permit

        def slow(automation_id, value, cold, timeout=None):
            if value:
                entered.set()
                release.wait(5)
            real(automation_id, value, cold, timeout=timeout)

        r.client.post_permit = slow
        r.clocks.advance(90)
        cycle = threading.Thread(target=r.guard.tick)
        cycle.start()
        self.assertTrue(entered.wait(5))
        answers = []
        stopping = threading.Thread(target=lambda: answers.append(r.disallow()))
        stopping.start()
        release.set()
        cycle.join(20)
        stopping.join(30)
        self.assertEqual(r.permit(ident), 0)
        self.assertEqual(len(answers), 1)

    def test_told_off_even_when_the_states_cannot_be_read(self):
        r, ident = self.running()
        r.heaters.remove(HEATER)
        r.ha.fail_next(path="/api/states", method="GET", count=1)
        before = len(r.turn_offs())
        r.clocks.advance(30)
        r.guard.tick()
        self.assertGreater(len(r.turn_offs()), before)
        self.assertEqual((r.ha.state(HEATER), r.permit(ident)), ("off", 0))

    def test_a_revoke_does_not_need_the_row(self):
        r, ident = self.running()
        with r.service.row_lock(ident):
            r.heaters.remove(HEATER)
            r.guard.revoke(HEATER)
        self.assertEqual(r.permit(ident), 0)


class StopAllowing(Case):
    def test_heater_on(self):
        r, ident = self.running()
        answer = r.disallow()
        self.assertEqual((answer["outcome"], answer["saved"], answer["record"]["status"]), ("removed", True, "undone"))
        self.assertEqual((r.ha.state(HEATER), r.ha.configs, r.heaters.listed(HEATER)), ("off", {}, False))

    def test_stuck_switch_stays_without_a_permit_even_once_it_reads_off(self):
        r, ident = self.running()
        r.ha.stuck_on(HEATER)
        answer = r.disallow()
        self.assertEqual((answer["outcome"], r.row(ident)["status"]), ("off_unconfirmed", "applied"))
        self.never_again(r, ident)
        r.ha.stuck_on(HEATER, False)
        self.never_again(r, ident)
        self.assertEqual((r.ha.state(HEATER), r.row(ident)["off_failed"]), ("off", False))

    def test_home_assistant_down(self):
        r, ident = self.running()
        r.ha.fail_next(count=1000)
        answer = r.disallow()
        self.assertEqual((answer["outcome"], answer["saved"], r.heaters.listed(HEATER)), ("unreachable", True, False))
        r.ha._failures.clear()
        r.guard.tick()
        self.assertEqual(r.ha.state(HEATER), "off")
        self.never_again(r, ident)

    def test_edited_automation_is_left_and_held(self):
        r, ident = self.running()
        r.ha.configs[r.row(ident)["automation_id"]]["alias"] = "Changed by hand"
        self.assertEqual(r.disallow()["outcome"], "edited")
        self.assertEqual(r.row(ident)["status"], "applied")
        r.guard.tick()
        self.assertEqual(r.ha.state(HEATER), "off")
        self.never_again(r, ident)

    def test_pending_row_is_rejected(self):
        r = self.rig()
        ident = r.submit()["id"]
        answer = r.disallow()
        self.assertEqual((answer["outcome"], r.row(ident)["status"], answer["record"]["status"]),
                         ("none", "rejected", "rejected"))

    def test_unknown_id_and_a_switch_with_another_rule_are_not_touched(self):
        r = self.rig()
        other = r.apply(rig.other_payload())
        r.on(LOAD)
        r.ha.calls.clear()
        for target in ("switch.not_there", LOAD):
            answer = r.service.disallow_heater(target)
            self.assertEqual((answer["outcome"], answer["saved"], answer["record"]), ("none", True, None))
        self.assertEqual((r.ha.calls, r.row(other)["status"]), ([], "applied"))
        self.refused("bad_request", r.service.disallow_heater, "light.cabin")

    def test_a_row_being_worked_on(self):
        r, ident = self.running()
        real = r.service.row_lock

        class Busy:
            def acquire(self, *args, **kwargs):
                return False

        r.service.row_lock = lambda _: Busy()
        answer = r.disallow()
        r.service.row_lock = real
        self.assertEqual((answer["outcome"], r.heaters.listed(HEATER), r.permit(ident)), ("busy", False, 0))
        self.never_again(r, ident)

    def test_a_removal_still_waiting_for_a_late_save_is_not_called_removed(self):
        r = self.rig()
        ident = r.submit()["id"]
        r.store.transition(ident, "pending", "approved")
        answer = r.disallow()
        self.assertEqual((answer["outcome"], r.row(ident)["status"]), ("busy", "cleaning"))

    def test_the_list_that_cannot_be_saved_still_stops_the_heater(self):
        r, ident = self.running()
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError):
            answer = r.disallow()
        self.assertEqual((answer["saved"], answer["outcome"], r.ha.state(HEATER)), (False, "removed", "off"))
        self.assertEqual(r.heaters.state, "unsaved")
        r.service.reconcile()
        r.written()
        self.assertEqual(r.heaters.state, "ok")

    def test_a_broken_store_does_not_undo_the_list_change(self):
        r = self.rig()
        with mock.patch.object(r.store, "active_for", side_effect=aw_store.StoreError("fictional")):
            answer = r.disallow()
        self.assertEqual((answer["outcome"], r.heaters.listed(HEATER)), ("not_checked", False))

    def test_approve_and_stop_allowing_on_two_threads(self):
        for first in ("approve", "stop", None) * 3:
            r = self.rig()
            row = r.submit()
            barrier, approved, stopped = threading.Barrier(2), threading.Event(), threading.Event()
            real = r.store.transition

            def transition(ident, source, target, **kwargs):
                done = real(ident, source, target, **kwargs)
                if target == "approved":
                    approved.set()
                return done

            r.store.transition = transition

            def approve():
                barrier.wait(5)
                if first == "stop":
                    self.assertTrue(stopped.wait(10))
                try:
                    r.approve(row)
                except aw_service.ServiceError:
                    pass

            def stop():
                barrier.wait(5)
                if first == "approve":
                    self.assertTrue(approved.wait(10))
                r.disallow()
                stopped.set()

            threads = [threading.Thread(target=approve), threading.Thread(target=stop)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
                self.assertFalse(thread.is_alive())
            if first:
                self.assertIs(approved.is_set(), first == "approve")
            r.guard.tick()
            self.assertEqual(positive_permits(r, row["id"]), [])
            self.assertFalse(r.heaters.listed(HEATER))


class Allowing(Case):
    def plain(self):
        return self.rig(allowed=())

    def allow(self, r, entity=HEATER, name="Cabin heater", sha=aw_service.STATEMENT_SHA256, attested=True):
        return r.service.allow_heater(entity, name, sha, attested, peer_uid=0)

    def test_allowed_and_recorded(self):
        r = self.plain()
        r.ha.devices[HEATER] = DEVICE
        answer = self.allow(r)
        self.assertEqual((answer["allowed"], answer["device"], answer["name"]), (True, True, "Cabin heater"))
        self.assertEqual(r.heaters.entry(HEATER)["device_id"], DEVICE)
        self.assertEqual(r.store.events(1)[0]["op"], "allow_heater")
        self.assertEqual(r.submit()["status"], "pending")

    def test_refusals_allow_nothing(self):
        r = self.plain()
        for value in (False, None, 1, "true"):
            self.refused("not_attested", self.allow, r, attested=value)
        self.refused("hash_mismatch", self.allow, r, sha="0" * 64)
        self.refused("changed", self.allow, r, name="Old name")
        self.refused("precondition", self.allow, r, entity="switch.not_there", name="x")
        for state in ("unavailable", "unknown"):
            r.ha.set_state(HEATER, state)
            self.refused("precondition", self.allow, r)
        r.ha.set_state(HEATER, "off", {"friendly_name": "Diesel heater"})
        self.refused("refused_target", self.allow, r, name="Diesel heater")
        r.ha.set_state(HEATER, "off", {"friendly_name": "Cabin heater"})
        r.apply(rig.other_payload())
        self.refused("target_busy", self.allow, r, entity=LOAD, name="Example load")
        r.ha.fail_next(path="/api/template")
        self.refused("ha_unreachable", self.allow, r)
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError):
            self.refused("precondition", self.allow, r)
        self.assertEqual(r.heaters.entries(), [])

    def test_the_limit(self):
        r = self.plain()
        for number in range(aw_heaters.MAX_ALLOWED):
            r.heaters.add("switch.h%d" % number, None, "Heater", 1.0)
        self.refused("too_many", self.allow, r)

    def test_overview_without_candidates_asks_home_assistant_nothing(self):
        r = self.rig()
        r.ha.calls.clear()
        value = r.service.heaters_overview()
        self.assertEqual(r.ha.calls, [])
        self.assertEqual((value["list"], value["max"], value["statement_sha256"]),
                         ("ok", aw_heaters.MAX_ALLOWED, aw_service.STATEMENT_SHA256))
        self.assertNotIn("candidates", value)
        self.assertIsNone(value["allowed"][0]["found"])

    def test_candidates_are_screened(self):
        r = self.rig()
        ident = r.apply()
        r.apply(rig.other_payload())
        r.ha.set_state("switch.diesel_heater", "off", {"friendly_name": "Diesel heater"})
        value = r.service.heaters_overview(True)
        self.assertEqual([c["entity_id"] for c in value["candidates"]], [HEATER])
        self.assertEqual(value["candidates"][0]["automation"]["id"], ident)
        self.assertFalse(value["candidates_truncated"])
        self.assertTrue(value["allowed"][0]["found"])


class Devices(Case):
    def test_a_different_device_marks_the_entry_and_it_stays_marked(self):
        r, ident = self.running()
        r.ha.devices[HEATER] = "device-new"
        r.run(aw_service.DEVICE_CHECK + 30)
        self.assertTrue(r.heaters.entry(HEATER)["changed"])
        self.assertEqual((r.ha.state(HEATER), r.permit(ident)), ("off", 0))
        r.boot()
        self.assertFalse(r.heaters.allows(HEATER))
        r.allow()
        self.assertTrue(r.heaters.allows(HEATER))

    def test_reset_refuses_a_different_device(self):
        r, ident = self.running()
        r.store.latch(ident)
        r.ha.set_state(HEATER, "off")
        r.ha.devices[HEATER] = "device-new"
        self.refused("heater_not_allowed", r.service.reset_limit, ident)
        self.assertEqual((r.heaters.entry(HEATER)["changed"], r.permit(ident)), (True, 0))
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_approve_refuses_a_different_device(self):
        r = self.rig()
        row = r.submit()
        r.ha.devices[HEATER] = "device-new"
        self.assertIn("different device", self.refused("heater_not_allowed", r.approve, row))
        self.assertTrue(r.heaters.entry(HEATER)["changed"])
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def test_no_device_now_or_no_answer_refuses_without_recording_anything(self):
        r, ident = self.running()
        r.ha.set_state(HEATER, "off")
        r.store.latch(ident)
        del r.ha.devices[HEATER]
        self.refused("precondition", r.service.reset_limit, ident)
        r.ha.devices[HEATER] = DEVICE
        r.ha.fail_next(path="/api/template")
        self.refused("ha_unreachable", r.service.reset_limit, ident)
        self.assertEqual((r.heaters.allows(HEATER), r.heaters.entry(HEATER)["changed"]), (True, False))
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_approve_refuses_when_the_device_cannot_be_read(self):
        r = self.rig()
        row = r.submit()
        del r.ha.devices[HEATER]
        self.refused("precondition", r.approve, row)
        self.assertTrue(r.heaters.allows(HEATER))
        r.ha.devices[HEATER] = DEVICE
        real = r.client.device_ids

        def fails(*args, **kwargs):
            raise rig.aw_ha.HAError()

        r.client.device_ids = fails
        self.refused("ha_unreachable", r.approve, row)
        r.client.device_ids = real
        self.assertEqual(r.approve(row)["status"], "applied")

    def test_no_device_holds_only_while_it_lasts(self):
        r, ident = self.running()
        del r.ha.devices[HEATER]
        r.run(aw_service.DEVICE_CHECK + 30)
        self.assertEqual((r.heaters.held(HEATER), r.ha.state(HEATER), r.permit(ident)), (True, "off", 0))
        r.store.latch(ident)
        self.assertIn("reports no device", self.refused("precondition", r.service.reset_limit, ident))
        r.store.reset_limit(ident)
        r.guard.forget_run(ident)
        self.assertNotIn('"changed": true', r.list_path.read_text())
        r.ha.devices[HEATER] = DEVICE
        with mock.patch.object(r.client, "device_ids", side_effect=rig.aw_ha.HAError()):
            r.run(aw_service.DEVICE_CHECK + 30)
        self.assertTrue(r.heaters.held(HEATER))  # no answer clears nothing
        r.run(60)
        self.assertEqual((r.heaters.allows(HEATER), r.permit(ident) > 0), (True, True))

    def test_a_switch_that_cannot_be_read_is_not_marked_but_held(self):
        r = self.rig()
        r.ha.set_state(HEATER, "unavailable")
        r.ha.devices[HEATER] = "device-new"
        r.service.reconcile()
        self.assertEqual((r.heaters.entry(HEATER)["changed"], r.heaters.held(HEATER), r.heaters.allows(HEATER)),
                         (False, True, False))

    def test_recorded_without_a_device_and_later_given_one(self):
        r = self.rig(allowed=())
        answer = r.allow(device=None)
        self.assertFalse(answer["device"])
        r.service.reconcile()
        self.assertTrue(r.heaters.allows(HEATER))
        self.assertEqual(r.approve(r.submit())["status"], "applied")
        r.ha.devices[HEATER] = "device-new"
        r.clocks.advance(aw_service.DEVICE_CHECK)
        r.service.reconcile()
        self.assertTrue(r.heaters.entry(HEATER)["changed"])

    def test_the_look_is_every_five_minutes(self):
        r = self.rig()

        def looks():
            return len([c for c in r.calls("POST", "/api/template") if "device_id" in c["body"]["template"]])

        r.run(aw_service.DEVICE_CHECK)
        self.assertEqual(looks(), 1)
        r.run(30)
        self.assertEqual(looks(), 2)


def wait_for(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    return condition()


@contextmanager
def stuck_disk():
    """The first fsync of the list hangs until `release` is set.  Gives (entered, release)."""
    entered, release = threading.Event(), threading.Event()
    real = os.fsync

    def fsync(descriptor):
        if not entered.is_set():
            entered.set()
            release.wait(20)
        real(descriptor)

    with mock.patch.object(aw_heaters.os, "fsync", fsync):
        try:
            yield entered, release
        finally:
            release.set()


class Background:
    """One call on another thread: `value` or `error` once it has finished."""

    def __init__(self, function, *args):
        self.value = self.error = None

        def run():
            try:
                self.value = function(*args)
            except Exception as error:
                self.error = error

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def finished(self, timeout=10):
        self.thread.join(timeout)
        return not self.thread.is_alive()


OTHER_HEATER = "switch.saloon_heater"


class Races(Case):
    def with_other(self, r):
        r.ha.set_state(OTHER_HEATER, "off", {"friendly_name": "Saloon heater"})

    def assert_excluded(self, r, entity):
        self.assertEqual((r.heaters.listed(entity), aw_heaters.AllowList(r.list_path).listed(entity)),
                         (False, False))

    def test_an_allow_begun_before_stop_allowing_adds_nothing(self):
        r, ident = self.running()
        r.ha.stuck_on(HEATER)
        inside, go = threading.Event(), threading.Event()
        real = r.client.device_ids

        def slow(*args, **kwargs):
            found = real(*args, **kwargs)
            inside.set()
            go.wait(20)
            return found

        r.client.device_ids = slow
        late = Background(r.allow)
        self.assertTrue(inside.wait(5))
        r.disallow()
        go.set()
        self.assertTrue(late.finished())
        self.assertEqual(getattr(late.error, "code", None), "changed")
        self.assert_excluded(r, HEATER)
        r.client.device_ids = real
        r.ha.stuck_on(HEATER, False)
        self.never_again(r, ident, 300)

    def during_the_write(self, r, meanwhile, entity=OTHER_HEATER, name=None):
        """Allow another switch, and do `meanwhile` while its list write hangs."""
        if entity == OTHER_HEATER:
            self.with_other(r)
        with stuck_disk() as (entered, release):
            allowing = Background(r.allow, entity, "", name)
            self.assertTrue(entered.wait(5))
            done = meanwhile()
            release.set()
            self.assertTrue(allowing.finished())
        return allowing, done

    def test_stop_allowing_the_same_heater_during_the_write(self):
        r = self.rig(allowed=())

        def meanwhile():
            before = r.heaters.removals
            stop = Background(r.disallow, OTHER_HEATER)
            wait_for(lambda: r.heaters.removals != before)  # memory does not wait for the disk
            self.assertNotEqual(r.heaters.removals, before)
            return stop

        allowing, stop = self.during_the_write(r, meanwhile)
        self.assertTrue(stop.finished())
        self.assertEqual(getattr(allowing.error, "code", None), "changed")
        self.assertIs(stop.value["saved"], True)
        self.assert_excluded(r, OTHER_HEATER)

    def test_stop_allowing_another_heater_during_the_write(self):
        r = self.rig()

        def meanwhile():
            stop = Background(r.disallow)
            end = time.monotonic() + 5
            while r.heaters.listed(HEATER) and time.monotonic() < end:
                time.sleep(0.01)
            self.assertFalse(r.heaters.listed(HEATER))  # memory does not wait for the disk
            return stop

        allowing, stop = self.during_the_write(r, meanwhile)
        self.assertTrue(stop.finished())
        self.assertEqual(getattr(allowing.error, "code", None), "changed")
        self.assertIs(stop.value["saved"], True)
        self.assert_excluded(r, HEATER)
        self.assert_excluded(r, OTHER_HEATER)

    def test_a_mark_made_during_the_write_is_not_lost(self):
        r = self.rig()
        allowing, _ = self.during_the_write(r, lambda: r.heaters.change(HEATER))
        self.assertIsNone(allowing.error)
        after = aw_heaters.AllowList(r.list_path)
        self.assertEqual((after.listed(OTHER_HEATER), after.entry(HEATER)["changed"]), (True, True))

    def test_another_rule_submitted_during_the_write(self):
        r = self.rig(allowed=())
        payload = rig.other_payload(name="Plug below 40", target_entity=LOAD)
        r.ha.set_state(LOAD, "off", {"friendly_name": "Plug 1"})
        allowing, row = self.during_the_write(r, lambda: r.submit(payload), LOAD, "Plug 1")
        self.assertEqual(getattr(allowing.error, "code", None), "target_busy")
        self.assertEqual(r.row(row["id"])["status"], "pending")
        self.assert_excluded(r, LOAD)

    def test_stopping_during_the_write_allows_nothing(self):
        r = self.rig(allowed=())
        allowing, _ = self.during_the_write(r, r.service.stopping.set)
        self.assertEqual(getattr(allowing.error, "code", None), "busy")
        self.assert_excluded(r, OTHER_HEATER)

    def test_nothing_is_allowed_while_stopping(self):
        r = self.rig(allowed=())
        r.service.stopping.set()
        self.refused("busy", r.allow)
        self.assertFalse(r.list_path.exists() and r.heaters.listed(HEATER))

    def test_an_allow_is_not_in_effect_before_it_is_saved(self):
        r = self.rig(allowed=())
        _, seen = self.during_the_write(r, lambda: (r.heaters.listed(OTHER_HEATER),))
        self.assertEqual(seen, (False,))

    def test_a_slow_disk_holds_up_neither_the_guard_nor_stop_allowing(self):
        r, ident = self.running()

        def meanwhile():
            r.clocks.advance(30)
            self.assertTrue(Background(r.guard.tick).finished(5), "the guard waited for the disk")
            before = len(r.turn_offs())
            stop = Background(r.disallow)
            self.assertTrue(stop.finished(5), "stop allowing waited for the disk")
            self.assertGreater(len(r.turn_offs()), before)
            self.assertEqual((stop.value["saved"], stop.value["outcome"], r.permit(ident)), (False, "removed", 0))

        with mock.patch.object(aw_service, "DISALLOW_TOTAL", 1, create=True):
            self.during_the_write(r, meanwhile)
        r.written()
        self.assert_excluded(r, HEATER)

    def test_the_guard_leaves_its_own_list_writes_to_another_thread(self):
        r, ident = self.running()
        r.ha.devices[HEATER] = "device-new"
        r.clocks.advance(aw_service.DEVICE_CHECK)
        with stuck_disk() as (entered, release):
            cycle = Background(r.guard.tick)
            self.assertTrue(cycle.finished(5), "the guard waited for the disk")
            self.assertTrue(entered.wait(5))
            self.assertEqual((r.heaters.allows(HEATER), r.permit(ident)), (False, 0))
        r.written()
        self.assertTrue(aw_heaters.AllowList(r.list_path).entry(HEATER)["changed"])

    def test_the_heater_is_off_before_the_list_is_written(self):
        r, ident = self.running()
        before = len(r.turn_offs())
        with stuck_disk() as (entered, release):
            stop = Background(r.disallow)
            self.assertTrue(entered.wait(5))
            self.assertGreater(len(r.turn_offs()), before)
            self.assertEqual((r.ha.state(HEATER), r.permit(ident)), ("off", 0))
        self.assertTrue(stop.finished())
        self.assertIs(stop.value["saved"], True)

    def test_stop_allowing_while_a_heater_proposal_is_being_made(self):
        r = self.rig()
        real = r.service._card

        def card(*args):
            value = real(*args)
            r.disallow()
            return value

        r.service._card = card
        self.refused("heater_not_allowed", r.submit)
        self.assertEqual(r.service.list(), [])

    def test_allowed_while_another_proposal_is_being_made(self):
        r = self.rig(allowed=())
        real = r.service._card

        def card(*args):
            value = real(*args)
            r.allow(LOAD)
            return value

        r.service._card = card
        self.refused("refused_target", r.submit, rig.other_payload(name="Plug below 40"))
        self.assertEqual(r.service.list(), [])

    def test_a_heater_not_allowed_is_refused_before_other_automations_are_read(self):
        r = self.rig()
        r.apply(rig.other_payload())
        r.heaters.remove(HEATER)
        r.ha.calls.clear()
        self.refused("heater_not_allowed", r.submit)
        self.assertEqual(r.calls("GET", rig.CONFIG), [])


class Unsaved(Case):
    def fail(self, r, replaces, syncs):
        """Allow with os.replace failing from call `replaces`, and the directory sync of the first save."""
        real_replace, real_sync, calls = os.replace, os.fsync, {"replace": 0, "sync": 0}

        def replace(source, target):
            calls["replace"] += 1
            if calls["replace"] >= replaces:
                raise OSError
            real_replace(source, target)

        def fsync(descriptor):
            calls["sync"] += 1
            if calls["sync"] in syncs:
                raise OSError
            real_sync(descriptor)

        with mock.patch.object(aw_heaters.os, "replace", replace), \
                mock.patch.object(aw_heaters.os, "fsync", fsync):
            return self.refused("precondition", r.allow)

    def test_when_it_cannot_be_put_back_nothing_is_promised(self):
        r = self.rig(allowed=())
        message = self.fail(r, replaces=2, syncs=(2,))
        self.assertEqual(message, aw_service.MAYBE_SAVED)
        self.assertIn("may be allowed after a restart", message)
        self.assertNotIn("nothing was allowed", message)
        self.assertEqual((r.heaters.state, r.heaters.allows(HEATER)), ("unsaved", False))
        self.assertIs(r.disallow()["saved"], True)
        self.assertFalse(aw_heaters.AllowList(r.list_path).listed(HEATER))

    def test_when_it_can_be_put_back_nothing_was_allowed(self):
        r = self.rig(allowed=())
        self.assertEqual(self.fail(r, replaces=99, syncs=(2,)), aw_service.NOT_SAVED)
        self.assertFalse(aw_heaters.AllowList(r.list_path).listed(HEATER))


class Confirmation(Case):
    def looks(self, r):
        return len([c for c in r.calls("POST", "/api/template") if "device_id" in c["body"]["template"]])

    def waiting(self, r):
        return r.service.heaters_overview()["allowed"][0]["waiting"]

    def lookup_fails(self, r):
        r.client.device_ids = mock.Mock(side_effect=rig.aw_ha.HAError())

    def no_permit_for(self, r, ident, seconds):
        before = len(positive_permits(r, ident))
        r.run(seconds)
        self.assertEqual(len(positive_permits(r, ident)), before)

    def test_no_permit_at_a_start_before_the_device_is_seen(self):
        r, ident = self.running()
        r.ha.devices[HEATER] = "device-new"
        r.boot()
        self.no_permit_for(r, ident, 600)
        self.assertTrue(r.heaters.entry(HEATER)["changed"])

    def test_no_permit_while_the_lookup_fails_and_nothing_else_changes(self):
        r, ident = self.running()
        r.boot()
        self.lookup_fails(r)
        offs = len(r.turn_offs())
        self.assertIs(self.waiting(r), True)
        self.no_permit_for(r, ident, 900)  # within the 30 minutes the sensor reading lasts
        self.assertEqual((r.permit(ident), r.heaters.allows(HEATER), len(r.turn_offs())), (0, True, offs))
        self.assertIs(r.service.get(ident)["heater_allowed"], True)
        r.ha.set_state(HEATER, "off")
        self.assertIs(r.disallow()["saved"], True)

    def test_waiting_ends_with_the_first_good_look(self):
        r, ident = self.running()
        self.assertIs(self.waiting(r), False)
        r.boot()
        self.assertIs(self.waiting(r), True)
        r.run(60)
        self.assertIs(self.waiting(r), False)
        self.assertGreater(r.permit(ident), 0)

    def test_an_allow_is_a_confirmation(self):
        r = self.rig(allowed=())
        r.allow()
        self.assertIs(self.waiting(r), False)

    def test_a_confirmation_lasts_fifteen_minutes(self):
        r, ident = self.running()
        r.run(aw_service.DEVICE_CHECK)
        r.service.reconcile()
        self.lookup_fails(r)
        before = len(positive_permits(r, ident))
        r.run(540)
        self.assertGreater(len(positive_permits(r, ident)), before)
        r.run(390)
        self.no_permit_for(r, ident, 600)
        self.assertEqual(r.permit(ident), 0)

    def test_a_slow_cycle_cannot_stretch_a_confirmation(self):
        r, ident = self.running()
        real = r.guard._post
        decided = []

        def post(mem, value):
            if value:
                decided.append(value)
                r.clocks.advance(aw_heaters.CONFIRMED_FOR + 1)
            return real(mem, value)

        r.guard._post = post
        r.clocks.advance(90)
        before = len(positive_permits(r, ident))
        r.guard.tick()
        self.assertTrue(decided)
        self.assertEqual((len(positive_permits(r, ident)), r.permit(ident)), (before, 0))

    def decided(self, r):
        """The permit values the cycle decides on, before the post looks again."""
        values, real = [], r.guard._post

        def post(mem, value):
            values.append(value)
            return real(mem, value)

        r.guard._post = post
        r.run(120)
        return values

    def test_the_decision_itself_needs_a_confirmation(self):
        r, ident = self.running()
        r.boot()
        r.ha.set_state(HEATER, "off")
        self.lookup_fails(r)
        values = self.decided(r)
        self.assertEqual((bool(values), any(values)), (True, False))

    def test_the_decision_itself_needs_an_allowed_heater(self):
        r, ident = self.running()
        r.ha.set_state(HEATER, "off")
        r.heaters.remove(HEATER)
        values = self.decided(r)
        self.assertEqual((bool(values), any(values)), (True, False))

    def test_a_failed_look_is_soon_tried_again_but_not_at_once(self):
        r, ident = self.running()
        r.boot()
        self.lookup_fails(r)
        for _ in range(90):
            r.clocks.advance(1)
            r.service.reconcile()
        self.assertEqual(r.client.device_ids.call_count, 3)

    def test_a_busy_reconcile_does_not_starve_the_device_check(self):
        r = self.rig()
        r.service._reconcile_rows = lambda end: r.clocks.advance(aw_service.RECONCILE_BUDGET + 1)
        r.service.reconcile()
        self.assertEqual((self.looks(r), self.waiting(r)), (1, False))

    def test_a_mismatch_seen_while_unavailable_is_held(self):
        r, ident = self.running()
        r.run(aw_service.DEVICE_CHECK)
        r.ha.set_state(HEATER, "unavailable")
        r.ha.devices[HEATER] = "device-new"
        r.run(aw_service.DEVICE_CHECK)
        self.assertEqual((r.heaters.held(HEATER), r.heaters.entry(HEATER)["changed"], r.permit(ident)),
                         (True, False, 0))
        r.ha.set_state(HEATER, "off")
        self.no_permit_for(r, ident, aw_service.DEVICE_CHECK * 2)
        self.assertTrue(r.heaters.entry(HEATER)["changed"])

    def test_the_owner_is_told_that_the_held_device_is_different(self):
        r, ident = self.running()
        r.ha.set_state(HEATER, "off")
        r.store.latch(ident)
        r.ha.devices[HEATER] = "device-new"
        real = r.client.device_ids

        def goes_away(*args, **kwargs):
            r.ha.set_state(HEATER, "unavailable")
            return real(*args, **kwargs)

        r.client.device_ids = goes_away
        self.refused("precondition", r.service.reset_limit, ident)
        self.assertEqual((r.heaters.held(HEATER), r.heaters.entry(HEATER)["changed"]), (True, False))
        r.ha.set_state(HEATER, "off")
        r.client.device_ids = real
        self.assertEqual(self.refused("precondition", r.service.reset_limit, ident), aw_service.OTHER_DEVICE_HELD)


class Identity(Case):
    """The same switch allowed again is a new entry: what was seen for the old one does not count."""

    def again(self, r, device=DEVICE):
        r.heaters.add(HEATER, device, "Cabin heater", 9.0)

    def meanwhile(self, r, name, action):
        real = getattr(r.service, name)

        def wrapped(*args, **kwargs):
            found = real(*args, **kwargs)
            action()
            return found

        setattr(r.service, name, wrapped)

    def test_approve(self):
        r = self.rig()
        row = r.submit()
        self.meanwhile(r, "_check_device", lambda: self.again(r))
        self.refused("changed", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def latched(self):
        r, ident = self.running()
        r.store.latch(ident)
        r.ha.set_state(HEATER, "off")
        return r, ident

    def test_reset(self):
        r, ident = self.latched()
        self.meanwhile(r, "_check_device", lambda: self.again(r))
        self.refused("changed", r.service.reset_limit, ident)
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_reset_looks_again_at_the_list(self):
        r, ident = self.latched()
        self.meanwhile(r, "_check_device", lambda: r.heaters.hold(HEATER))
        self.refused("precondition", r.service.reset_limit, ident)
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_approve_looks_again_at_the_list_for_another_rule(self):
        r = self.rig(allowed=())
        row = r.submit(rig.other_payload())
        self.meanwhile(r, "_preconditions", lambda: r.heaters.add(LOAD, None, "Example load", 1.0))
        self.refused("refused_target", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def test_the_periodic_check(self):
        r = self.rig()
        r.ha.devices[HEATER] = "device-new"
        real = r.client.device_ids

        def stale(*args, **kwargs):
            found = real(*args, **kwargs)
            self.again(r, "device-new")
            return found

        r.client.device_ids = stale
        r.service.reconcile()
        r.written()
        self.assertEqual((r.heaters.allows(HEATER), r.heaters.entry(HEATER)["changed"]), (True, False))


class OlderConfirmations(Case):
    def test_a_confirmation_for_a_replaced_entry_leaves_the_current_one(self):
        r = self.rig()
        old = r.heaters.entry(HEATER)
        r.heaters.add(HEATER, DEVICE, "Cabin heater", 9.0, seen=r.clocks.monotonic())
        r.heaters.confirm(HEATER, old, r.clocks.monotonic())
        self.assertTrue(r.heaters.permits(HEATER, r.clocks.monotonic()))


class Lookups(Case):
    """What one look at a device may change, and from when it counts."""

    def around(self, r, before=lambda: None, after=lambda: None):
        real = r.client.device_ids

        def device_ids(*args, **kwargs):
            before()
            found = real(*args, **kwargs)
            after()
            return found

        r.client.device_ids = device_ids

    def test_a_mismatch_does_not_touch_an_entry_allowed_meanwhile(self):
        for state in ("off", "unavailable"):
            r = self.rig()
            r.ha.devices[HEATER] = "device-new"
            r.ha.set_state(HEATER, state)
            self.around(r, after=lambda: r.heaters.add(HEATER, "device-new", "Cabin heater", 9.0))
            with self.assertRaises(aw_service.ServiceError):
                r.service._check_device(HEATER)
            r.written()
            self.assertEqual((r.heaters.entry(HEATER)["changed"], r.heaters.held(HEATER)), (False, False), state)

    def test_a_look_counts_from_when_it_began(self):
        def reconcile(r):
            r.service.reconcile()

        def check(r):
            r.service._check_device(HEATER)

        for look, allowed in ((reconcile, (HEATER,)), (check, (HEATER,)), (lambda r: r.allow(), ())):
            r = self.rig(allowed=allowed)
            began = r.clocks.monotonic()
            self.around(r, after=lambda: r.clocks.advance(2))
            look(r)
            last = began + aw_heaters.CONFIRMED_FOR
            self.assertEqual((r.heaters.permits(HEATER, last), r.heaters.permits(HEATER, last + 1)), (True, False))


class GuardListChecks(Case):
    """Each place where the guard reads the list, on its own."""

    def seen(self, allowed):
        r, ident = self.running()
        if not allowed:
            r.heaters.remove(HEATER)
        row, mem = r.row(ident), r.guard._rows[ident]
        states = r.client.get_states()
        return r, row, mem, states, {state["entity_id"]: state for state in states}

    def test_observe(self):
        for allowed in (True, False):
            r, row, mem, states, by_id = self.seen(allowed)
            turn_off, unsure, _ = r.guard._observe(row, mem, states, by_id, False)
            self.assertEqual((turn_off, unsure), (not allowed, not allowed))

    def test_condemned(self):
        for allowed in (True, False):
            r, row, mem, states, by_id = self.seen(allowed)
            self.assertIs(bool(r.guard._condemned(row, mem, states, by_id)), not allowed)


class Spying:
    """A lock that says when a thread is about to wait for it."""

    def __init__(self, lock):
        self.lock, self.wanted = lock, threading.Event()

    def acquire(self, *args, **kwargs):
        if self.lock.locked():
            self.wanted.set()
        return self.lock.acquire(*args, **kwargs)

    def release(self):
        self.lock.release()

    def __enter__(self):
        self.acquire()

    def __exit__(self, *args):
        self.release()


class Revoking(Case):
    def test_stop_allowing_waits_for_the_post_under_way(self):
        r, ident = self.running()
        entered, release = threading.Event(), threading.Event()
        real = r.client.post_permit

        def slow(automation_id, value, cold, timeout=None):
            if value:
                entered.set()
                release.wait(20)
            real(automation_id, value, cold, timeout=timeout)

        r.client.post_permit = slow
        lock = r.guard._post_lock = Spying(r.guard._post_lock)
        r.clocks.advance(90)
        cycle = Background(r.guard.tick)
        self.assertTrue(entered.wait(5))
        stop = Background(r.disallow)
        self.assertTrue(lock.wanted.wait(3), "stop allowing did not wait for the post")
        self.assertTrue(stop.thread.is_alive())
        release.set()
        self.assertTrue(cycle.finished(20))
        self.assertTrue(stop.finished(20))
        self.assertEqual(r.permit(ident), 0)


    def test_the_wait_for_a_post_comes_out_of_the_request(self):
        r = self.rig()
        r.service._local.left = lambda: 0.0
        with r.guard._post_lock:
            started = time.monotonic()
            r.guard.revoke(HEATER)
            self.assertLess(time.monotonic() - started, 2)


class StopAllowingAtOnce(Case):
    def one_off(self, prepare):
        r, ident = self.running()
        prepare(r, ident)
        r.service.undo = mock.Mock(side_effect=aw_service.ServiceError("busy", "Fictional."))
        before, start = len(r.turn_offs()), len(r.ha.calls)
        r.disallow()
        self.assertEqual((len(r.turn_offs()) - before, r.ha.state(HEATER), r.permit(ident)), (2, "off", 0))
        paths = [call["path"] for call in r.ha.calls[start:]]
        revoked = next(i for i, path in enumerate(paths) if "vesselstack_agent_permit_" in path)
        self.assertIn("/api/services/switch/turn_off", paths[revoked:])  # the automation may have turned it on

    def test_one_turn_off_right_after_the_revoke(self):
        self.one_off(lambda r, ident: None)

    def test_also_for_an_edited_automation(self):
        r, ident = self.running()
        r.ha.configs[r.row(ident)["automation_id"]]["alias"] = "Changed by hand"
        self.assertEqual(r.disallow()["outcome"], "edited")
        self.assertEqual((r.ha.state(HEATER), r.row(ident)["status"]), ("off", "applied"))

    def test_also_when_the_config_cannot_be_read(self):
        r, ident = self.running()
        r.ha.fail_next(path=rig.CONFIG, count=1000)
        r.disallow()
        self.assertEqual(r.ha.state(HEATER), "off")

    def test_it_is_not_a_confirmation(self):
        r, ident = self.running()
        r.ha.stuck_on(HEATER)
        self.assertEqual(r.disallow()["outcome"], "off_unconfirmed")

    def test_the_whole_request_has_one_time_limit(self):
        for prepare in (lambda r: None, lambda r: r.ha.stuck_on(HEATER)):
            r = self.rig(sensor="38", memory=True)
            r.apply()
            r.on()
            prepare(r)

            def hangs(method, path, data, token, timeout, real=r.client._transport):
                r.clocks.advance(timeout)
                raise OSError("timed out")

            r.client._transport = hangs
            started = r.clocks.monotonic()
            answer = r.disallow()
            self.assertLessEqual(r.clocks.monotonic() - started, 39)
            self.assertIn(answer["outcome"], ("unreachable", "busy", "off_unconfirmed", "not_checked"))

    def test_time_spent_before_the_removal_comes_out_of_it(self):
        r, ident = self.running()
        r.ha.stuck_on(HEATER)
        real = r.guard.revoke

        def slow(target):
            r.clocks.advance(30)
            real(target)

        r.guard.revoke = slow
        started = r.clocks.monotonic()
        r.disallow()
        self.assertLessEqual(r.clocks.monotonic() - started, 39)

    def test_a_name_cut_at_a_space_can_be_allowed(self):
        r = self.rig(allowed=())
        r.ha.set_state(HEATER, "off", {"friendly_name": "a" * 79 + " bcd"})
        offered = r.service.heaters_overview(True)["candidates"]
        name = next(c["name"] for c in offered if c["entity_id"] == HEATER)
        self.assertEqual(name, "a" * 79)
        self.assertEqual(r.allow(name=name)["name"], "a" * 79)

    def test_the_log_names_the_switch(self):
        r = self.rig(allowed=())
        r.allow()
        r.disallow()
        self.assertEqual([(e["op"], e["proposal_id"]) for e in reversed(r.store.events(2))],
                         [("allow_heater", HEATER), ("disallow_heater", HEATER)])

    def test_a_list_that_is_not_a_regular_file_is_not_read(self):
        r = self.rig()
        data = r.list_path.read_bytes()
        os.unlink(r.list_path)
        os.mkfifo(r.list_path)
        descriptor = os.open(r.list_path, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, descriptor)
        os.write(descriptor, data)
        found = aw_heaters.AllowList(r.list_path)
        self.assertEqual((found.state, found.allows(HEATER)), ("error", False))


def around_lookup(r, before=lambda: None, after=lambda: None, once=True):
    """Run something inside the next device lookup."""
    real, done = r.client.device_ids, []

    def device_ids(*args, **kwargs):
        if once and done:
            return real(*args, **kwargs)
        done.append(True)
        before()
        found = real(*args, **kwargs)
        after()
        return found

    r.client.device_ids = device_ids


def periodic_look(r):
    r.service._device_checked = r.service._device_failed = None
    r.service._check_devices()


class NewerFindings(Case):
    """A device found to differ is not undone by a look that began before the finding."""

    def find(self, r, how):
        r.ha.devices[HEATER] = "device-new"
        if how != "mark":
            r.ha.set_state(HEATER, "unavailable")
        if how == "asked":
            with self.assertRaises(aw_service.ServiceError):
                r.service._check_device(HEATER)
        else:
            periodic_look(r)

    def assert_safe(self, r, ident, how):
        now = r.clocks.monotonic()
        self.assertEqual((r.heaters.permits(HEATER, now), r.heaters.allows(HEATER)), (False, False), how)
        on_disk = aw_heaters.AllowList(r.list_path).entry(HEATER)
        self.assertEqual(on_disk, r.heaters.entry(HEATER), how)
        self.assertIs(on_disk["changed"], how == "mark", how)
        r.ha.set_state(HEATER, "off")
        before = len(positive_permits(r, ident))
        r.run(600)
        self.assertEqual(len(positive_permits(r, ident)), before, how)

    def test_found_while_an_allow_is_writing(self):
        for how in ("mark", "held", "asked"):
            r, ident = self.running()
            with stuck_disk() as (entered, release):
                allowing = Background(r.allow)
                self.assertTrue(entered.wait(5))
                self.find(r, how)
                release.set()
                self.assertTrue(allowing.finished())
            r.written()
            self.assertEqual(getattr(allowing.error, "code", None), "changed", how)
            self.assert_safe(r, ident, how)

    def test_found_while_an_allow_is_looking(self):
        for how in ("mark", "held"):
            r, ident = self.running()
            around_lookup(r, after=lambda: self.find(r, how))
            self.refused("changed", r.allow)
            r.written()
            self.assert_safe(r, ident, how)

    def test_a_periodic_match_does_not_release_a_newer_finding(self):
        r, ident = self.running()
        around_lookup(r, after=lambda: self.find(r, "asked"))
        periodic_look(r)
        self.assertEqual((r.heaters.held(HEATER), r.heaters.permits(HEATER, r.clocks.monotonic())), (True, False))
        r.ha.set_state(HEATER, "off")
        before = len(positive_permits(r, ident))
        r.run(270)
        self.assertEqual(len(positive_permits(r, ident)), before)

    def test_a_look_with_a_finding_during_it_does_not_confirm(self):
        def periodic(r):
            periodic_look(r)

        def asked(r):
            r.service._check_device(HEATER)

        for look in (periodic, asked):
            r = self.rig()
            r.boot()
            around_lookup(r, after=lambda: (r.heaters.hold(HEATER), r.heaters.release(HEATER)))
            look(r)
            self.assertEqual((r.heaters.allows(HEATER), r.heaters.permits(HEATER, r.clocks.monotonic())),
                             (True, False), look.__name__)

    def looks_again(self, meanwhile):
        r = self.rig()
        around_lookup(r, after=lambda: meanwhile(r))
        r.service._check_devices()
        real = r.client.device_ids
        r.client.device_ids = mock.Mock(side_effect=real)
        for _ in range(29):
            r.clocks.advance(1)
            r.service._check_devices()
        self.assertEqual(r.client.device_ids.call_count, 0)
        r.clocks.advance(1)
        r.service._check_devices()
        r.service._check_devices()
        self.assertEqual(r.client.device_ids.call_count, 1)
        r.clocks.advance(30)
        r.service._check_devices()
        self.assertEqual(r.client.device_ids.call_count, 1)

    def test_a_look_that_could_not_be_used_is_soon_repeated(self):
        self.looks_again(lambda r: (r.heaters.hold(HEATER), r.heaters.release(HEATER)))
        self.looks_again(lambda r: r.heaters.add(HEATER, DEVICE, "Cabin heater", 9.0,
                                                 seen=r.clocks.monotonic()))


class WallClock(Case):
    def jumped(self, seconds):
        r, ident = self.running()
        r.run(300)
        r.ha.set_state(HEATER, "off")
        r.clocks.wall += seconds
        r.ha.set_state(rig.SENSOR, "38.2", {"unit_of_measurement": "\u00b0F", "friendly_name": "Cabin temperature"})
        return r, ident

    def test_a_step_either_way_ends_a_confirmation(self):
        for seconds in (7200, -3600):
            r, ident = self.jumped(seconds)
            r.client.device_ids = mock.Mock(side_effect=rig.aw_ha.HAError())
            before = len(positive_permits(r, ident))
            r.run(300)
            self.assertEqual((len(positive_permits(r, ident)), r.permit(ident)), (before, 0), seconds)
            self.assertIs(r.service.heaters_overview()["allowed"][0]["waiting"], True)

    def test_a_stale_confirmation_is_looked_at_again_at_once_but_not_every_second(self):
        r, ident = self.jumped(7200)
        r.service._device_checked = r.clocks.monotonic() - aw_service.DEVICE_RETRY
        r.service._check_devices()
        self.assertTrue(r.heaters.permits(HEATER, r.clocks.monotonic()))
        r.clocks.wall += 7200
        r.client.device_ids = mock.Mock(side_effect=rig.aw_ha.HAError())
        for _ in range(90):
            r.clocks.advance(1)
            r.service._check_devices()
        self.assertEqual(r.client.device_ids.call_count, 3)

    def test_a_clock_that_keeps_stepping_does_not_cause_a_look_every_second(self):
        r = self.rig()

        def step():
            r.clocks.wall += 7200

        around_lookup(r, after=step, once=False)
        real = r.client.device_ids
        r.client.device_ids = mock.Mock(side_effect=real)
        for _ in range(90):
            r.clocks.advance(1)
            r.service._check_devices()
        self.assertEqual(r.client.device_ids.call_count, 3)

    def test_every_look_is_dated(self):
        def periodic(r):
            periodic_look(r)

        def asked(r):
            r.service._check_device(HEATER)

        def allowing(r):
            r.allow()

        for look, allowed in ((periodic, (HEATER,)), (asked, (HEATER,)), (allowing, ())):
            r = self.rig(allowed=allowed)
            began = r.clocks.wall
            around_lookup(r, after=lambda: r.clocks.advance(2))
            look(r)
            now = r.clocks.monotonic()
            for wall, expected in ((began, True), (began - 1, False), (began + 900, True), (began + 901, False)):
                r.clocks.wall = wall
                self.assertEqual(r.heaters.permits(HEATER, now), expected, (look.__name__, wall - began))


class CrashDuringStopAllowing(Case):
    """The process dies part way through: the next one must not allow the heater."""

    class Crash(BaseException):
        pass

    def crash(self, *args, **kwargs):
        raise self.Crash()

    def dies(self, prepare):
        r, ident = self.running()
        prepare(r, ident)
        with self.assertRaises(self.Crash):
            r.disallow()
        r.service.guard = None
        r.boot()
        r.ha.stuck_on(HEATER, False)
        self.assertEqual((r.heaters.listed(HEATER), r.heaters.allows(HEATER)), (False, False))
        self.never_again(r, ident)

    def test_before_undoing(self):
        self.dies(lambda r, i: setattr(r.client, "get_config", self.crash))

    def test_during_the_wait(self):
        self.dies(lambda r, i: setattr(r.service, "confirm_off", self.crash))

    def test_edited(self):
        def prepare(r, ident):
            r.ha.configs[r.row(ident)["automation_id"]]["alias"] = "Changed by hand"
            r.service._save_list = self.crash

        self.dies(prepare)

    def test_off_not_confirmed(self):
        def prepare(r, ident):
            r.ha.stuck_on(HEATER)
            r.service._save_list = self.crash

        self.dies(prepare)

    def test_busy(self):
        def prepare(r, ident):
            r.service.undo = mock.Mock(side_effect=aw_service.ServiceError("busy", "Fictional."))
            r.service._save_list = self.crash

        self.dies(prepare)


class SavedLater(Case):
    def unsaved(self):
        r, ident = self.running()
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError):
            self.assertIs(r.disallow()["saved"], False)
            r.written()
        self.assertEqual(r.heaters.state, "unsaved")
        return r, ident

    def assert_saved(self, r):
        r.written()
        self.assertEqual((r.heaters.state, aw_heaters.AllowList(r.list_path).listed(HEATER)), ("ok", False))

    def test_while_home_assistant_is_down(self):
        r, _ = self.unsaved()
        r.ha.fail_next(count=100000)
        r.run(30)
        self.assert_saved(r)

    def test_while_the_store_is_broken(self):
        r, _ = self.unsaved()
        with mock.patch.object(r.store, "guarded_heaters", side_effect=aw_store.StoreError("fictional")):
            r.run(30)
            self.assert_saved(r)

    def test_the_guard_does_not_wait_for_the_list_lock(self):
        r, _ = self.unsaved()
        taken, go = threading.Event(), threading.Event()

        def hold():
            with r.heaters.lock:
                taken.set()
                go.wait(20)

        holder = Background(hold)
        self.assertTrue(taken.wait(5))
        try:
            with mock.patch.object(r.store, "guarded_heaters", side_effect=aw_store.StoreError("fictional")):
                before = len(r.turn_offs())
                self.assertTrue(Background(r.guard.tick).finished(5), "the guard waited")
                self.assertGreater(len(r.turn_offs()), before)
        finally:
            go.set()
            holder.finished()

    def test_a_change_as_the_writer_finishes_is_written(self):
        r = self.rig(allowed=(HEATER, LOAD))
        real, done = r.heaters.flush, []

        def flush():
            written = real()
            if not done:
                done.append(True)
                r.heaters.drop(HEATER)
                r.heaters.flush_soon()  # the writer is still registered
            return written

        r.heaters.flush = flush
        r.heaters.drop(LOAD)
        r.heaters.flush_soon()
        r.written()
        self.assertEqual((r.heaters.state, aw_heaters.AllowList(r.list_path).entries(), r.heaters.writer),
                         ("ok", [], None))

    def test_a_failing_disk_does_not_spin_the_writer(self):
        r = self.rig()
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError) as replace:
            r.heaters.drop(HEATER)
            r.heaters.flush_soon()
            r.written()
        self.assertEqual((replace.call_count, r.heaters.writer), (1, None))

    def stopping_service(self, hang):
        """aw_server.run with a removal that is not yet on disk when the process is asked to stop."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = os.path.join(temporary.name, "allowed-heaters.json")
        aw_heaters.AllowList(path).add(HEATER, None, "Cabin heater", 1.0)

        stuck, release = threading.Event(), threading.Event()

        def serve(server, stop, healthy=None):
            server.api.service.heaters.drop(HEATER)
            if hang:
                stuck.set()  # from here on: the proposal store syncs as it is made
            return True

        env = {"STATE_DIRECTORY": temporary.name, "AGENT_WRITE_SOCKET": os.path.join(temporary.name, "s")}
        real = os.fsync

        def fsync(descriptor):
            if stuck.is_set():
                release.wait(20)
            real(descriptor)

        with mock.patch.object(aw_server.Server, "serve", serve), \
                mock.patch.object(aw_server.Server, "open", lambda self: None), \
                mock.patch.object(aw_heaters.os, "fsync", fsync):
            started = time.monotonic()
            code = aw_server.run(env, peer_uid=lambda _: 0)
            took = time.monotonic() - started
            release.set()
            self.assertTrue(wait_for(lambda: not aw_heaters.AllowList(path).listed(HEATER)))
        return code, took, path

    def test_stopping_writes_what_is_waiting(self):
        code, _, path = self.stopping_service(False)
        self.assertEqual((code, aw_heaters.AllowList(path).listed(HEATER)), (0, False))

    def test_stopping_saves_only_after_the_heaters_and_the_requests(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        with open(os.path.join(temporary.name, "ha-token"), "w") as handle:
            handle.write("fictional-admin-token")
        env = {"STATE_DIRECTORY": temporary.name, "CREDENTIALS_DIRECTORY": temporary.name,
               "AGENT_WRITE_SOCKET": os.path.join(temporary.name, "s")}
        order = []

        def stop(guard):
            order.append("heaters off")
            return True

        with mock.patch.object(aw_server.Server, "serve", lambda *args: True), \
                mock.patch.object(aw_server.Server, "open", lambda self: None), \
                mock.patch.object(aw_server.Server, "join", lambda self: order.append("requests done")), \
                mock.patch.object(aw_guard.Guard, "start", lambda self: None), \
                mock.patch.object(aw_guard.Guard, "stop", stop), \
                mock.patch.object(aw_service.Service, "_save_list", lambda self, wait: order.append("saved")):
            self.assertEqual(aw_server.run(env, peer_uid=lambda _: 0), 0)
        self.assertEqual(order, ["heaters off", "requests done", "saved"])

    def test_stopping_does_not_wait_long_for_a_disk(self):
        code, took, _ = self.stopping_service(True)
        self.assertEqual(code, 0)
        self.assertLess(took, aw_server.STOP_SAVE + 3)
        self.assertLessEqual(aw_guard.STOP_BOUND + aw_server.JOIN_TIMEOUT + aw_server.STOP_SAVE, 27)


class HonestAnswers(Case):
    def forgotten(self, prepare):
        r, ident = self.running()
        prepare(r)
        real = r.service.confirm_off

        def forget_then(*args, **kwargs):
            found = real(*args, **kwargs)
            r.store.forget(ident)
            return found

        r.service.confirm_off = forget_then
        answer = r.disallow()
        self.assertEqual(answer["record"]["result"], "forgotten")
        return answer["outcome"]

    def test_a_forgotten_row_is_never_called_removed(self):
        self.assertEqual(self.forgotten(lambda r: r.ha.stuck_on(HEATER)), "off_unconfirmed")
        self.assertEqual(self.forgotten(lambda r: None), "not_checked")

    def test_not_saved_does_not_claim_the_heater_is_not_allowed(self):
        r = self.rig()
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError):
            message = self.refused("precondition", r.allow)
        self.assertEqual(message, "The list of allowed heaters could not be saved, so nothing was changed. "
                                  "Check the boat computer's disk.")
        self.assertTrue(r.heaters.allows(HEATER))

    def test_the_held_sentence_is_true_once_the_switch_is_back(self):
        self.assertEqual(aw_service.OTHER_DEVICE_HELD,
                         "Home Assistant reported a different device for this switch, so VesselStack will not let "
                         "it run. Nothing was changed. Check what it powers, then try again.")

    def test_the_list_is_answered_while_the_store_is_broken(self):
        r = self.rig()
        r.apply()
        with mock.patch.object(r.store, "active_for", side_effect=aw_store.StoreError("fictional")):
            view = r.service.heaters_overview()["allowed"][0]
            self.assertEqual((view["entity_id"], view["allowed"], view["automation"]), (HEATER, True, None))
            self.refused("precondition", r.service.heaters_overview, True)


class TurnedOffByTheCheck(Case):
    def test_stop_allowing_with_a_hung_store_commit_still_turns_off(self):
        r, ident = self.running()
        r.allow(LOAD, "device-x", "Example load")
        inside, go = threading.Event(), threading.Event()
        real = r.store.add_pending

        def slow(*args, **kwargs):
            with r.store._lock:
                inside.set()
                go.wait(20)
                return real(*args, **kwargs)

        r.store.add_pending = slow
        submitting = Background(r.submit, rig.heater_payload(target_entity=LOAD, name="Plug heater"))
        self.assertTrue(inside.wait(5), submitting.error)
        before = len(r.turn_offs())
        stopping = Background(r.disallow)
        try:
            self.assertTrue(wait_for(lambda: len(r.turn_offs()) > before), "no turn-off")
        finally:
            go.set()
            self.assertTrue(stopping.finished(20))
            submitting.finished(20)

    def test_an_early_turn_off_that_blows_up_still_stops_allowing(self):
        r, _ = self.running()
        r.client.turn_off = mock.Mock(side_effect=RuntimeError("can't start new thread"))
        answer = r.disallow()
        r.written()
        self.assertEqual((answer["outcome"], answer["saved"], r.heaters.listed(HEATER)),
                         ("not_checked", True, False))
        self.assertFalse(aw_heaters.AllowList(r.list_path).listed(HEATER))

    def found(self, change):
        r, ident = self.running()
        r.run(aw_service.DEVICE_CHECK - 30)
        r.ha.configs.clear()  # nothing but the service switches it off
        change(r)
        r.service._device_checked = None
        before = len(r.turn_offs())
        r.service._check_devices()
        self.assertEqual((len(r.turn_offs()) - before, r.permit(ident), r.heaters.allows(HEATER)), (1, 0, False))

    def test_a_periodic_look_that_withdraws(self):
        def marked(r):
            r.ha.devices[HEATER] = "device-new"

        def held(r):
            r.ha.devices[HEATER] = "device-new"
            r.ha.set_state(HEATER, "unavailable")

        def none(r):
            r.ha.devices[HEATER] = None

        for change in (marked, held, none):
            self.found(change)

    def test_an_asked_look_that_withdraws(self):
        for state in ("on", "unavailable"):
            r, ident = self.running()
            r.ha.devices[HEATER] = "device-new"
            r.ha.set_state(HEATER, state)
            before = len(r.turn_offs())
            with self.assertRaises(aw_service.ServiceError):
                r.service._check_device(HEATER)
            self.assertEqual((len(r.turn_offs()) - before, r.permit(ident)), (1, 0), state)
            r.written()

    def test_posts_that_hang_stay_within_the_check(self):
        r = self.rig(memory=True, sensor="38", allowed=(HEATER, LOAD))
        r.ha.set_state(LOAD, "off", {"friendly_name": "Example load"})
        ident = r.apply()
        second = r.apply(rig.heater_payload(name="Second heater", target_entity=LOAD))
        r.run(30)
        for target in (HEATER, LOAD):
            r.ha.devices[target] = "device-new"
        real = r.client._transport

        def transport(method, path, data, token, timeout):
            if "/api/states/sensor." in path or path.endswith("turn_off"):
                r.clocks.advance(timeout)
                raise OSError("timed out")
            return real(method, path, data, token, timeout)

        r.client._transport = transport
        r.service._device_checked = None
        started = r.clocks.monotonic()
        r.service._check_devices()
        self.assertLessEqual(r.clocks.monotonic() - started, aw_service.DEVICE_BUDGET)
        self.assertEqual((r.heaters.allows(HEATER), r.heaters.allows(LOAD)), (False, False))
        r.client._transport = real
        r.clocks.advance(30)
        r.guard.tick()
        self.assertEqual((r.permit(ident), r.permit(second)), (0, 0))
        r.written()


class Sockets(Case):
    ADMIN, CHAT = 0, 1001

    def serve(self, api):
        directory = tempfile.mkdtemp(dir="/tmp", prefix="vsh")
        self.addCleanup(shutil.rmtree, directory)
        self.who = self.ADMIN
        server = aw_server.Server(os.path.join(directory, "s"), api, {1001}, {0}, peer_uid=lambda _: self.who)
        return server

    def ask(self, server, uid, op, args):
        line = json.dumps({"v": 1, "op": op, "args": args}).encode()
        return server._answer(line, uid)

    def test_only_root_and_only_well_formed(self):
        r = self.rig()
        server = self.serve(aw_server.Api(r.service, r.store, ha=r.client, heaters=r.heaters))
        allow = {"entity_id": HEATER, "name": "Cabin heater", "statement_sha256": aw_service.STATEMENT_SHA256,
                 "attested": True}
        for op, args in (("heaters", {}), ("allow_heater", allow), ("disallow_heater", {"entity_id": HEATER})):
            self.assertEqual(self.ask(server, self.CHAT, op, args)["code"], "forbidden", op)
        self.assertTrue(r.heaters.allows(HEATER))
        for op, args in (("heaters", {"candidates": 1}), ("heaters", {"extra": 1}),
                         ("allow_heater", dict(allow, attested=1)), ("allow_heater", dict(allow, attested="true")),
                         ("allow_heater", dict(allow, attested=None)), ("allow_heater", dict(allow, name=None)),
                         ("allow_heater", dict(allow, entity_id="switch.a')")),
                         ("allow_heater", {k: v for k, v in allow.items() if k != "name"}),
                         ("disallow_heater", {"entity_id": "switch." + "a" * 300}), ("disallow_heater", {})):
            self.assertEqual(self.ask(server, self.ADMIN, op, args)["code"], "bad_request", (op, args))
        self.assertEqual(self.ask(server, self.ADMIN, "allow_heater", dict(allow, attested=False))["code"],
                         "not_attested")
        for op, args in (("heaters", {"candidates": True}), ("allow_heater", allow),
                         ("disallow_heater", {"entity_id": HEATER})):
            self.assertTrue(self.ask(server, self.ADMIN, op, args)["ok"], op)

    def test_five_hundred_switches_fit_in_an_answer(self):
        r = self.rig(memory=True)
        for number in range(500):
            r.ha.set_state("switch.plug_%03d_%s" % (number, "x" * 230), "off", {"friendly_name": "\u00e9" * 80})
        answer = aw_server.Api(r.service, r.store, ha=r.client).dispatch("heaters", {"candidates": True}, 0)
        self.assertEqual((len(answer["result"]["candidates"]), answer["result"]["candidates_truncated"]),
                         (aw_service.MAX_CANDIDATES, True))
        self.assertLessEqual(len(aw_server.encode(answer)), aw_server.MAX_RESPONSE)
        self.assertTrue(json.loads(aw_server.encode(answer))["ok"])

    def test_without_a_token_or_a_store_stopping_still_works(self):
        for store_there in (True, False):
            r = self.rig(memory=True)
            ident = r.apply() if store_there else None
            api = aw_server.Api(None, r.store if store_there else None, heaters=r.heaters, token="missing")
            listed = api.dispatch("heaters", {}, 0)
            self.assertEqual(listed["result"]["allowed"][0]["entity_id"], HEATER)
            self.assertIn(api.dispatch("heaters", {"candidates": True}, 0)["code"], ("no_token", "precondition"))
            answer = api.dispatch("disallow_heater", {"entity_id": HEATER}, 0)["result"]
            self.assertEqual((answer["outcome"], answer["saved"], r.heaters.listed(HEATER)),
                             ("not_checked", True, False))
            if ident:
                self.assertIs(api.dispatch("get", {"id": ident}, 0)["result"]["heater_allowed"], False)


if __name__ == "__main__":
    unittest.main()
