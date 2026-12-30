#!/usr/bin/env python3
"""Write service guard: permits, run limit, latch, clocks, stopping and failures.  All data is fictional.

The last test is a seeded random walk; set AGENT_WRITE_SEED to replay one.
"""
import os
import random
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_service
from agent_write_rig import Case

try:
    import aw_guard
except ImportError:
    aw_guard = None

fake = rig.fake


class GuardCase(Case):
    def applied(self, payload=None, sensor="42", **kwargs):
        r = self.rig(sensor=sensor, **kwargs)
        ident = r.apply(payload)
        r.guard.tick()
        r.ha.calls.clear()
        return r, ident


class PermitTests(GuardCase):
    def test_permit_values(self):
        r, ident = self.applied()
        r.run(60)
        self.assertEqual(r.permit(ident), int(r.clocks.wall + 180))
        r.ha.calls.clear()
        r.run(120)
        self.assertEqual(len(r.calls("POST", "/api/states/sensor.vesselstack_agent_permit_")), 2)

    def test_permit_never_passes_the_run_limit(self):
        r, ident = self.applied(rig.heater_payload(max_on_minutes=1))
        self.assertEqual(r.row(ident)["payload"]["max_on_minutes"], 1)
        r.ha.calls.clear()
        r.run(60)
        self.assertEqual(r.permit(ident), int(r.clocks.wall + 60))

    def zero(self, make_unsure, restore=None):
        r, ident = self.applied()
        make_unsure(r, ident)
        r.run(30)
        self.assertEqual(r.permit(ident), 0)  # at once, not at the next interval
        return r, ident

    def test_target_not_on_or_off(self):
        self.zero(lambda r, i: r.ha.set_state(rig.HEATER, "unavailable"))
        self.zero(lambda r, i: r.ha.remove_state(rig.HEATER))

    def test_automation_not_on(self):
        self.zero(lambda r, i: r.ha.set_automation_state(r.row(i)["automation_id"], "off"))

    def test_latched_and_off_failed(self):
        self.zero(lambda r, i: r.store.latch(i))
        self.zero(lambda r, i: r.store.guard_update(i, off_failed=True) and r.ha.set_state(rig.HEATER, "unavailable"))

    def test_undoing_and_cleaning(self):
        def undoing(r, ident):
            r.store.transition(ident, "applied", "undoing")
            r.on()
            r.ha.stuck_on(rig.HEATER)

        self.zero(undoing)

    def test_token_rejected_posts_nothing_more(self):
        r, ident = self.applied()
        r.ha.revoke_token(fake.ADMIN_TOKEN)
        r.run(300)
        self.assertEqual(len(r.ha.calls), 1)
        self.assertEqual(r.guard.health()["token"], "rejected")

    def test_store_error_posts_zero_and_turns_off(self):
        r, ident = self.applied()
        r.on()
        r.run(30)
        r.store.close()
        r.run(30)
        self.assertEqual((r.permit(ident), r.ha.state(rig.HEATER)), (0, "off"))
        self.assertEqual(r.guard.health()["store"], "error")

    def test_cold_since(self):
        r, ident = self.applied()
        self.assertEqual(r.cold_since(ident) if r.calls("POST", "permit") else 0, 0)
        r.ha.set_state(rig.SENSOR, "39")
        r.run(30)
        since = int(r.clocks.wall)
        self.assertEqual(r.cold_since(ident), since)
        r.run(300)
        self.assertEqual(r.cold_since(ident), since)
        r.clocks.wall += 3600  # a clock step must not make it look cold for longer
        r.ha.set_state(rig.SENSOR, "39.5")
        r.run(30)
        r.run(30)
        self.assertGreaterEqual(r.cold_since(ident), int(r.clocks.wall - 30))
        r.clocks.advance(600)  # nobody watched: it was not seen cold
        r.ha.set_state(rig.SENSOR, "39")
        r.guard.tick()
        self.assertEqual(r.cold_since(ident), int(r.clocks.wall))
        r.ha.set_state(rig.SENSOR, "41")
        r.run(30)
        self.assertEqual(r.cold_since(ident), 0)


class LimitTests(GuardCase):
    def run_to_limit(self, minutes=10):
        r, ident = self.applied(rig.heater_payload(max_on_minutes=minutes))
        r.on()
        r.guard.tick()
        return r, ident

    def test_hand_switch_on_latches_at_the_limit(self):
        r, ident = self.run_to_limit()
        r.run(570)
        self.assertIsNone(r.row(ident)["latched_at"])
        r.run(30)
        self.assertIsNotNone(r.row(ident)["latched_at"])
        self.assertEqual((r.ha.state(rig.HEATER), r.permit(ident)), ("off", 0))
        r.on()
        r.run(30)
        self.assertEqual(r.ha.state(rig.HEATER), "off")

    def test_tick_wakes_at_the_limit(self):
        r, ident = self.run_to_limit(1)
        r.clocks.advance(45)
        self.assertAlmostEqual(r.guard.tick(), 15, delta=1)

    def test_limit_survives_service_and_ha_restart(self):
        r, ident = self.run_to_limit()
        r.run(600)
        r.boot()
        r.ha.restart()
        r.ha.set_state(rig.HEATER, "on")
        r.guard.tick()
        self.assertIsNotNone(r.row(ident)["latched_at"])
        self.assertEqual((r.ha.state(rig.HEATER), r.permit(ident)), ("off", 0))

    def test_reset(self):
        r, ident = self.run_to_limit()
        self.refused("precondition", r.service.reset_limit, ident)
        r.run(600)
        record = r.service.reset_limit(ident, peer_uid=0)
        self.assertEqual((record["guard"]["latched_at"], record["guard"]["on_seconds"]), (None, 0))
        r.run(30)
        r.on()
        r.run(300)
        self.assertEqual(r.ha.state(rig.HEATER), "on")
        self.assertIsNone(r.row(ident)["latched_at"])

    def test_unavailable_and_404_keep_the_run_open_and_count(self):
        r, ident = self.run_to_limit()
        r.ha.set_state(rig.HEATER, "unavailable")
        r.run(300)
        r.ha.remove_state(rig.HEATER)
        r.run(300)
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_unreachable_counts(self):
        r, ident = self.run_to_limit()
        r.ha.stop()
        r.run(600)
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_a_run_that_starts_unseen_is_not_given_a_new_limit(self):
        for lose in (lambda r: r.ha.stop(), lambda r: r.ha.set_state(rig.HEATER, "unavailable")):
            r, ident = self.applied(rig.heater_payload(max_on_minutes=10))
            lose(r)
            if r.ha._server:
                r.run(900)  # unreadable for longer than the limit, the last good read said off
                r.on()
            else:
                r.on()
                r.run(900)
                r.ha.start()
                r.client.port = int(r.ha.url.rsplit(":", 1)[1])
            r.guard.tick()
            self.assertIsNotNone(r.row(ident)["latched_at"])
            self.assertEqual(r.ha.state(rig.HEATER), "off")

    def test_the_next_tick_allows_for_a_slow_cycle(self):
        r, ident = self.run_to_limit(1)
        original = r.client.get_states

        def slow(timeout=None):
            r.clocks.advance(12)
            return original(timeout)

        r.client.get_states = slow
        r.clocks.advance(30)
        self.assertAlmostEqual(r.guard.tick(), 18, delta=1)

    def test_disk_writes_per_hour(self):
        r, ident = self.applied(rig.heater_payload(max_on_minutes=1440))

        def changes():  # SQLite's file change counter: one step for each transaction that wrote
            return int.from_bytes(r.path.read_bytes()[24:28], "big")

        def hour():
            start = changes()
            for _ in range(120):
                r.ha.set_state(rig.SENSOR, "42")
                r.run(30)
            return changes() - start

        self.assertEqual(hour(), 0)
        r.on()
        r.run(30)
        self.assertEqual(hour(), 12)

    def test_five_minute_close(self):
        for off_for, closed in ((270, False), (330, True)):
            r, ident = self.run_to_limit()
            r.run(300)
            r.ha.set_state(rig.HEATER, "off")
            r.run(off_for)
            self.assertEqual(r.row(ident)["run_open"], not closed, off_for)
            r.on()
            r.run(330)
            self.assertEqual(r.row(ident)["latched_at"] is None, closed, off_for)

    def test_negative_gap_latches(self):
        r, ident = self.run_to_limit()
        r.run(300)
        r.clocks.wall -= 3600
        r.boot()
        r.guard.tick()
        self.assertIsNotNone(r.row(ident)["latched_at"])
        self.assertEqual(r.ha.state(rig.HEATER), "off")
        r.boot()  # latched with little run time: only the stored latch holds it
        r.on()
        r.guard.tick()
        self.assertEqual((r.ha.state(rig.HEATER), r.permit(ident)), ("off", 0))

    def test_restart_gap_counts_and_is_never_less_than_one_commit_interval(self):
        for gap, expected in ((1000, 1000), (10, aw_guard.CHARGE if aw_guard else 0)):
            r, ident = self.run_to_limit(120)
            before = r.row(ident)["on_seconds"]
            r.clocks.advance(gap)
            r.boot()
            r.guard.tick()
            self.assertEqual(r.row(ident)["on_seconds"] - before, expected, gap)

    def test_restart_after_off_adds_nothing(self):
        r, ident = self.run_to_limit()
        r.ha.set_state(rig.HEATER, "off")
        r.run(30)
        before = r.row(ident)["on_seconds"]
        r.clocks.advance(3600)
        r.boot()
        r.guard.tick()
        self.assertEqual(r.row(ident)["on_seconds"], before)

    def test_wall_jumps_and_a_paused_monotonic_clock_only_shorten(self):
        r, ident = self.run_to_limit()
        r.clocks.wall -= 86400  # backwards: the monotonic clock still counts
        r.run(600)
        self.assertIsNotNone(r.row(ident)["latched_at"])
        r, ident = self.run_to_limit()
        r.clocks.wall += 86400  # forwards: counts as run time
        r.run(30)
        self.assertIsNotNone(r.row(ident)["latched_at"])
        r, ident = self.run_to_limit()
        r.clocks.true += 600  # asleep: the monotonic clock stood still
        r.clocks.wall += 600
        r.guard.tick()
        self.assertIsNotNone(r.row(ident)["latched_at"])

    def test_a_clock_jump_does_not_close_a_run(self):
        r, ident = self.run_to_limit()
        r.ha.set_state(rig.HEATER, "off")
        r.guard.tick()
        r.clocks.wall += 3600
        r.run(30)
        self.assertTrue(r.row(ident)["run_open"])
        r.clocks.mono += 3600  # and the other way round
        r.run(30)
        self.assertTrue(r.row(ident)["run_open"])

    def test_a_failed_latch_write_still_turns_off(self):
        r, ident = self.run_to_limit()

        def fail(ident):
            raise rig.aw_store.StoreError("fictional disk failure")

        r.store.latch = fail
        r.run(600)
        self.assertEqual((r.ha.state(rig.HEATER), r.permit(ident)), ("off", 0))
        r.on()
        r.run(30)
        self.assertEqual(r.ha.state(rig.HEATER), "off")

    def test_writes_per_hour(self):
        r, ident = self.applied(rig.heater_payload(max_on_minutes=1440))
        count = []
        original = r.store.guard_update
        r.store.guard_update = lambda *a, **k: count.append(1) or original(*a, **k)
        def hour():
            for _ in range(120):
                r.ha.set_state(rig.SENSOR, "42")
                r.run(30)

        hour()
        self.assertEqual(len(count), 0)  # idle
        r.on()
        r.run(30)
        count.clear()
        hour()
        self.assertEqual(len(count), 12)


class TurnOffTests(GuardCase):
    def heating(self, payload=None):
        r, ident = self.applied(payload)
        r.on()
        r.guard.tick()
        return r, ident

    def off_after(self, change):
        r, ident = self.heating()
        r.run(60)
        self.assertEqual(r.ha.state(rig.HEATER), "on")
        change(r, ident)
        r.run(30)
        self.assertEqual(r.ha.state(rig.HEATER), "off")
        return r, ident

    def test_disabled_automation_turns_heater_off(self):
        self.off_after(lambda r, i: r.ha.set_automation_state(r.row(i)["automation_id"], "off"))

    def test_missing_automation_turns_heater_off(self):
        self.off_after(lambda r, i: r.ha._automations.clear())

    def test_sensor_bad_or_too_warm(self):
        for value in ("unavailable", "nan", "text", "46"):
            self.off_after(lambda r, i: r.ha.set_state(rig.SENSOR, value))
        self.off_after(lambda r, i: r.ha.remove_state(rig.SENSOR))

    def test_stale_sensor_read_through_the_template(self):
        r, ident = self.heating()
        r.run(1500)
        r.ha.set_state(rig.SENSOR, "50")  # reported again, so fresh
        r.ha.set_state(rig.SENSOR, "42")
        r.run(1500)
        self.assertEqual(r.ha.state(rig.HEATER), "on")
        r.run(330)
        self.assertEqual(r.ha.state(rig.HEATER), "off")

    def test_off_failed_after_three(self):
        r, ident = self.heating()
        r.ha.stuck_on(rig.HEATER)
        r.ha.set_state(rig.SENSOR, "46")
        r.run(60)
        self.assertFalse(r.row(ident)["off_failed"])
        r.run(30)
        self.assertTrue(r.row(ident)["off_failed"])
        r.run(300)
        self.assertEqual((r.row(ident)["off_fails"], len(r.ha.notifications), r.permit(ident)), (3, 1, 0))
        self.assertIn("breaker", r.ha.notifications[0]["message"])
        self.assertGreater(len(r.turn_offs()), 5)  # it keeps trying
        r.ha.stuck_on(rig.HEATER, False)
        r.run(60)
        row = r.row(ident)
        self.assertEqual((row["off_fails"], row["off_failed"], r.ha.state(rig.HEATER)), (0, False, "off"))

    def test_target_unavailable_after_ha_restart(self):
        r, ident = self.heating()
        r.ha.restart(target_unavailable=True)
        r.run(60)
        self.assertEqual((r.permit(ident), r.row(ident)["run_open"]), (0, True))
        r.ha.set_state(rig.HEATER, "on")
        r.run(30)
        self.assertGreater(r.permit(ident), r.clocks.wall)

    def test_one_401_stops_polling(self):
        r, ident = self.heating()
        r.ha.revoke_token(fake.ADMIN_TOKEN)
        r.run(600)
        self.assertEqual(len(r.ha.calls), len(r.calls()))
        self.assertLessEqual(len([c for c in r.ha.calls if c["status"] == 401]), 1)

    def test_leave_and_notify_rows_are_never_touched(self):
        for choice in ("leave", "notify"):
            r = self.rig(allowed=())
            ident = r.apply(rig.other_payload(when_sensor_unavailable=choice))
            r.on(rig.LOAD)
            r.ha.set_state(rig.SENSOR, "unavailable")
            r.ha.calls.clear()
            r.run(300)
            self.assertEqual([c for c in r.ha.calls if c["method"] != "GET"], [], choice)

    def test_guard_touches_only_its_own_heater_rows(self):
        r = self.rig()
        r.ha.set_state("switch.saloon_heater", "on", {"friendly_name": "Saloon heater"})
        r.apply(rig.other_payload())
        ident = r.apply(rig.heater_payload(max_on_minutes=1))
        aid = r.row(ident)["automation_id"]
        r.client.post_config("vesselstack_agent_" + "c" * 12, {
            "id": "vesselstack_agent_" + "c" * 12, "alias": "Not ours", "triggers": [], "actions": []})
        r.on()
        r.on(rig.LOAD)
        r.ha.calls.clear()
        r.run(900)
        for call in r.ha.calls:
            if call["method"] == "GET" or call["path"] == "/api/template":
                continue
            if call["path"] == "/api/services/switch/turn_off":
                self.assertEqual(call["body"], {"entity_id": rig.HEATER})
            else:
                self.assertEqual(call["path"], "/api/states/sensor.vesselstack_agent_permit_" + aid[-12:])
        self.assertEqual((r.ha.state("switch.saloon_heater"), r.ha.state(rig.LOAD), len(r.ha.configs)),
                         ("on", "on", 3))

    def test_one_rows_error_does_not_stop_the_others(self):
        r = self.rig()
        r.ha.set_state("switch.saloon_heater", "off", {"friendly_name": "Saloon heater"})
        r.allow("switch.saloon_heater")
        r.apply()
        r.clocks.advance(1)
        r.apply(rig.heater_payload(name="Saloon heater below 40", target_entity="switch.saloon_heater"))
        r.on()
        r.on("switch.saloon_heater")
        r.ha.set_state(rig.SENSOR, "46")
        original = r.guard._observe

        def explode(row, *args):
            if row["target_entity"] == "switch.saloon_heater":
                raise RuntimeError("fictional")
            return original(row, *args)

        r.guard._observe = explode
        r.guard.tick()
        self.assertEqual(r.ha.state(rig.HEATER), "off")
        self.assertGreater(r.guard.health()["errors"], 0)


class ThreadTests(GuardCase):
    """Real time: the loop thread, stop() and a hanging Home Assistant."""

    def test_stop_turns_off_confirms_and_commits(self):
        r, ident = self.applied()
        r.on()
        r.guard.tick()
        r.clocks.advance(20)
        r.guard.stop()
        row = r.row(ident)
        self.assertEqual((r.ha.state(rig.HEATER), r.permit(ident)), ("off", 0))
        self.assertEqual((row["last_off"], row["run_open"], row["last_wall"]), (True, True, r.clocks.wall))
        r.ha.calls.clear()
        r.guard.tick()
        self.assertEqual(r.ha.calls, [])
        before = row["on_seconds"]
        r.clocks.advance(7200)  # a long shutdown is not run time
        r.boot()
        r.guard.tick()
        self.assertEqual(r.row(ident)["on_seconds"], before)

    def test_stop_commits_on_when_off_is_not_confirmed(self):
        r, ident = self.applied()
        r.on()
        r.guard.tick()
        r.ha.stuck_on(rig.HEATER)
        r.guard.confirm_wait = 0.3
        r.guard.stop()
        self.assertFalse(r.row(ident)["last_off"])

    def test_stop_is_bounded_when_ha_hangs(self):
        r, ident = self.applied()
        r.on()
        r.guard.tick()
        r.ha.delay("/api/", 30)
        r.guard.stop_bound, r.guard.call_limit = 1.0, 0.3
        started = time.monotonic()
        r.guard.stop()
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertFalse(r.row(ident)["last_off"])
        self.assertLessEqual(aw_guard.STOP_BOUND, 25)

    def test_stop_reaches_every_heater_when_permit_posts_hang(self):
        r = self.rig(sensor="42")
        names = ["switch.cabin_heater"] + ["switch.heater_%d" % n for n in range(2)]
        for number, name in enumerate(names):
            r.ha.set_state(name, "off", {"friendly_name": "Heater %d" % number})
            r.allow(name)
            r.apply(rig.heater_payload(name="Heater %d" % number, target_entity=name))
            r.clocks.advance(1)
        for name in names:
            r.on(name)
        r.guard.tick()
        r.ha.delay("/api/states/sensor", 30)
        r.guard.stop_bound, r.guard.call_limit = 2.0, 0.3
        started = time.monotonic()
        r.guard.stop()
        self.assertLess(time.monotonic() - started, 3.5)
        for name in names:
            self.assertTrue(r.turn_offs(name), name)
            self.assertEqual(r.ha.state(name), "off", name)

    def test_zero_posts_do_not_queue_behind_each_other(self):
        r, ident = self.applied()
        with r.guard._post_lock:  # a positive post is stuck
            worker = threading.Thread(target=r.guard._post, args=(r.guard._rows[ident], 0), daemon=True)
            worker.start()
            worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_a_hanging_ha_does_not_delay_a_due_turn_off(self):
        r, ident = self.applied(rig.heater_payload(max_on_minutes=1))
        r.on()
        r.guard.tick()
        r.client.timeout = r.guard.call_limit = 0.3
        r.ha.delay("/api/states/sensor", 30)
        r.ha.delay("/api/template", 30)
        r.clocks.advance(60)
        started = time.monotonic()
        r.guard.tick()
        self.assertEqual(r.ha.state(rig.HEATER), "off")
        self.assertLess(time.monotonic() - started, 2.5)

    def test_thread_death_is_visible_and_ends_permits(self):
        r, ident = self.applied()

        def die():
            raise SystemExit

        r.guard.tick = die
        r.guard.start()
        r.guard.thread.join(5)
        health = r.guard.health()
        self.assertEqual((health["alive"], health["ok"]), (False, False))
        self.assertEqual(r.permit(ident), 0)

    def test_an_error_in_a_tick_does_not_end_the_thread(self):
        r, ident = self.applied()
        calls = []
        seen = threading.Event()

        def broken():
            calls.append(1)
            if len(calls) > 2:
                seen.set()
            raise RuntimeError("fictional")

        r.guard.tick = broken
        r.guard.retry_wait = 0.01
        r.guard.start()
        self.assertTrue(seen.wait(5))
        self.assertTrue(r.guard.health()["alive"])
        r.guard.stop()


class World:
    """True relay state, a Home Assistant that follows the golden rules, and random trouble.

    The automation runs each minute and on any change of sensor, switch or permit (plan 3.5).
    """
    LIMIT = 600          # max_on_minutes=10
    MARGIN_STEADY = 60   # service and Home Assistant undisturbed for the whole run
    MARGIN = 360         # anything else while Home Assistant is up and the switch obeys
    STEP = 10

    def __init__(self, test, seed):
        self.test, self.seed, self.random = test, seed, random.Random(seed)
        self.r = rig.Rig(test, memory=True, sensor="30")
        self.r.sleep = self.sleep
        self.fake = self.r.ha
        self.problems = []
        handle = self.fake.handle

        def checked(method, path, role, body):
            if method == "DELETE" and path.startswith(rig.CONFIG) and \
                    (self.relay != "off" or self.fake.state(rig.HEATER) != "off"):
                self.problems.append("a config was deleted while the heater was on")
            if method == "POST" and "vesselstack_agent_permit" in path and \
                    int(body["state"]) > self.r.clocks.wall + 180:
                self.problems.append("a permit outlived what was verified")
            answer = handle(method, path, role, body)
            if path == "/api/services/switch/turn_off" and self.fake.state(rig.HEATER) == "off":
                self.relay = "off"
            return answer

        self.fake.handle = checked
        self.relay, self.sensor = "off", "30"
        self.ident = None
        self.service_down = self.ha_down = self.unavailable = self.stuck = 0
        self.run_on = self.off_for = self.over = self.held_on = self.warm_on = 0.0
        self.disturbed = False
        self.next_tick = self.next_auto = 0.0
        self.seen = None
        self.latched = set()
        self.r.boot()  # so the service waits through self.sleep
        self.counts = dict.fromkeys(("latch", "reset", "undone", "applied", "auto_on", "crash", "stop", "off_failed"), 0)
        self.propose()

    def sleep(self, seconds):
        self.r.clocks.advance(seconds)
        self.account(seconds)

    def propose(self):
        try:
            row = self.r.submit(rig.heater_payload(max_on_minutes=10, for_minutes=1))
            self.r.approve(row)
            self.ident = row["id"]
            self.counts["applied"] += 1
        except aw_service.ServiceError:
            row = next((x for x in self.r.store.list() if x["target_entity"] == rig.HEATER), None)
            if row and row["status"] in ("approved", "applied", "cleaning", "undoing"):
                self.ident = row["id"]

    def set_relay(self, value):
        self.relay = value
        if not self.unavailable:
            self.fake.set_state(rig.HEATER, value)

    def automation(self):
        clocks, states = self.r.clocks, self.fake._states
        permit, entity = self.of_heater(states)
        if entity is None or self.fake.state(rig.HEATER) is None:
            return
        now = clocks.wall
        value = float(permit["state"]) if permit else 0
        permit_ok = now < value <= now + 240
        sensor = states[rig.SENSOR]
        number = None if sensor["state"] == "unavailable" else float(sensor["state"])
        sensor_ok = number is not None and now - sensor["live_reported"] <= 1800
        target = states[rig.HEATER]
        on = target["state"] == "on"
        cold = permit["attributes"].get("cold_since", 0) if permit else 0
        if entity["state"] != "on":
            return  # a disabled automation does nothing at all
        if on and (not permit_ok or not sensor_ok or number > 45):
            self.fake._service("switch", "turn_off", {"entity_id": rig.HEATER})
            if self.fake.state(rig.HEATER) == "off":
                self.relay = "off"
        elif (permit_ok and sensor_ok and number < 40 and cold and now - cold >= 60
              and target["state"] == "off" and now - target["last_changed"] >= 420):
            self.set_relay("on")
            self.counts["auto_on"] += 1

    def of_heater(self, states):
        permit = next((v for k, v in states.items() if k.startswith("sensor.vesselstack_agent_permit_")), None)
        return permit, next(iter(self.fake._automations.values()), None)

    def trouble(self):
        roll, choose, r = self.random.random(), self.random.choice, self.r
        if roll < .04:
            self.sensor = choose(("30", "30", "30", "42", "50", "unavailable"))
        elif roll < .09:
            if not self.ha_down and not self.unavailable:
                self.set_relay(choose(("on", "on", "off")))
        elif roll < .097 and not self.ha_down:
            self.disturbed = True
            self.unavailable = self.random.randint(1, 30)
            self.fake.restart(target_unavailable=True)
        elif roll < .104 and not self.ha_down:
            self.ha_down = self.random.randint(1, 60)
            r.down, self.disturbed = True, True
        elif roll < .112 and not self.service_down:
            self.disturbed = True
            if self.random.random() < .5:
                r.guard.stop()
                self.counts["stop"] += 1
            else:
                self.counts["crash"] += 1
            r.store.close()
            self.service_down = choose((1, 1, 2, self.random.randint(3, 90)))
        elif roll < .117:
            r.clocks.wall += choose((-1, 1)) * self.random.randint(30, 7200)
            self.disturbed = True
        elif roll < .12:
            seconds = self.random.randint(30, 900)  # asleep: the relay holds, nothing runs
            r.clocks.true += seconds
            r.clocks.wall += seconds
            self.disturbed = True
            self.account(seconds, ha_running=False)
        elif roll < .126:
            self.stuck = self.random.randint(1, 40)
            self.disturbed = True
            self.fake.stuck_on(rig.HEATER)
        elif roll < .14 and not self.service_down and self.ident in self.latched and self.random.random() < .4:
            try:
                r.service.reset_limit(self.ident)
                self.latched.discard(self.ident)
                self.run_on = self.over = 0.0
                self.counts["reset"] += 1
            except aw_service.ServiceError:
                pass
        elif roll < .143 and not self.service_down and self.ident:
            try:
                r.service.undo(self.ident)
            except aw_service.ServiceError:
                pass

    def recover(self):
        if self.ha_down:
            self.ha_down -= 1
            self.r.down = bool(self.ha_down)
        if self.unavailable:
            self.unavailable -= 1
            if not self.unavailable:
                self.fake.set_state(rig.HEATER, self.relay)
        if self.stuck:
            self.stuck -= 1
            if not self.stuck:
                self.fake.stuck_on(rig.HEATER, False)
        if self.service_down:
            self.service_down -= 1
            if not self.service_down:
                self.r.boot()
                self.next_tick = self.r.clocks.true

    def account(self, seconds, ha_running=True):
        if not self.fake.configs:  # no automation: a heater switched by hand is the owner's business
            self.run_on = self.off_for = self.over = 0.0
            return
        if self.relay == "on":
            self.run_on += seconds
            self.off_for = 0.0
        else:
            self.off_for += seconds
            if self.off_for >= 300:
                self.run_on = 0.0
                self.disturbed = bool(self.service_down or self.ha_down or self.unavailable or self.stuck)
        obeys = ha_running and not (self.ha_down or self.unavailable or self.stuck)
        self.held_on = self.held_on + seconds if self.relay == "on" and obeys and self.ident in self.latched else 0.0
        if self.held_on > self.MARGIN:
            self.problems.append("a latched heater stayed on for %.0f s" % self.held_on)
        # Never heating a room that is already too warm, whatever the sensor's unit claims.
        warm = self.sensor != "unavailable" and float(self.sensor) > 45
        self.warm_on = self.warm_on + seconds if self.relay == "on" and obeys and warm else 0.0
        if self.warm_on > self.MARGIN:
            self.problems.append("on %.0f s while too warm" % self.warm_on)
        over = self.relay == "on" and obeys and self.run_on > self.LIMIT
        self.over = self.over + seconds if over else 0.0
        allowed = self.MARGIN if self.disturbed else self.MARGIN_STEADY
        if self.over > allowed:
            self.problems.append("on %.0f s past the limit (allowed %d), run %.0f s" % (self.over, allowed,
                                                                                       self.run_on))

    def check_rows(self):
        if self.service_down:
            return
        row = self.r.store.get(self.ident) if self.ident else None
        if row is None or row["status"] in ("undone", "failed"):
            if row is not None:
                self.counts["undone"] += 1
                self.latched.discard(self.ident)
                self.ident = None
            if not self.ha_down and not self.unavailable and self.relay == "off":
                self.propose()
            return
        if row["latched_at"] is not None and self.ident not in self.latched:
            self.latched.add(self.ident)
            self.counts["latch"] += 1
        if self.ident in self.latched and row["latched_at"] is None:
            self.problems.append("a latch was lost without a reset")
        if row["off_failed"]:
            self.counts["off_failed"] += 1

    def step(self):
        r = self.r
        self.recover()
        self.trouble()
        if not self.ha_down and self.fake.state(rig.SENSOR) is not None:
            self.fake.set_state(rig.SENSOR, self.sensor)
        self.sleep(self.STEP)
        if not self.service_down and r.clocks.true >= self.next_tick:
            self.next_tick = r.clocks.true + r.guard.tick()
        permits = tuple(v["state"] for k, v in self.fake._states.items() if "permit" in k)
        now = (self.sensor, self.fake.state(rig.HEATER), permits)
        if not self.ha_down and (now != self.seen or r.clocks.true >= self.next_auto):
            self.automation()
            self.seen, self.next_auto = now, r.clocks.true + 60
        self.check_rows()


class PropertyTests(unittest.TestCase):
    def test_random_walk(self):
        chosen = os.environ.get("AGENT_WRITE_SEED")
        seeds = [int(chosen)] if chosen else [1, 2, 3]
        totals = {}
        for seed in seeds:
            world = World(self, seed)
            for number in range(3000):
                try:
                    world.step()
                except Exception as error:
                    raise AssertionError("seed %d step %d: %r" % (seed, number, error)) from error
                self.assertEqual(world.problems, [], "seed %d step %d" % (seed, number))
            self.assertEqual([c for c in world.fake.calls if c["path"].startswith("/api/services/automation")
                              or c["path"].endswith("turn_on")], [], "seed %d" % seed)
            for name, count in world.counts.items():
                totals[name] = totals.get(name, 0) + count
        if not chosen:  # the walk must reach the cases it claims to check
            self.assertTrue(all(totals.values()), totals)


if __name__ == "__main__":
    unittest.main()
