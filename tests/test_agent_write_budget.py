#!/usr/bin/env python3
"""Write service time budgets, the three-heater cap and guard cycle order.  All data is fictional."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_service

UNCHECKED = "could not be checked"


def expire_at(r, index, after):
    """The index-th Home Assistant call outlives every budget, before or after it takes effect."""
    real = r.transport
    seen = {"count": 0, "hit": None}

    def transport(method, path, data, token, timeout):
        number, seen["count"] = seen["count"], seen["count"] + 1
        if number != index:
            return real(method, path, data, token, timeout)
        seen["hit"] = (method, path)
        r.clocks.advance(100)
        if after:
            real(method, path, data, token, timeout)
        raise OSError("timed out")

    r.client._transport = transport
    return seen


def watch_deletes(r):
    """Record a DELETE made while the heater does not read off."""
    bad, real = [], r.ha.handle

    def handle(method, path, role, body):
        if method == "DELETE" and r.ha.state(rig.HEATER) != "off":
            bad.append(path)
        return real(method, path, role, body)

    r.ha.handle = handle
    return bad


def posts(r):
    return [c for c in r.calls("POST", rig.CONFIG) if c["status"] == 200]


class SweepTests(rig.Case):
    def settle(self, r, ident):
        r.client._transport = r.transport
        r.run(180)
        return r.row(ident)

    def sweep(self, prepare, act, check):
        for after in (False, True):
            for index in range(60):
                with self.subTest(index=index, after=after):
                    r = self.rig(memory=True)
                    bad = watch_deletes(r)
                    ident = prepare(r)
                    seen = expire_at(r, index, after)
                    try:
                        act(r, ident)
                        code = "ok"
                    except aw_service.ServiceError as error:
                        code = error.code
                    if seen["hit"] is None:
                        break
                    check(r, ident, code, seen["hit"])
                    self.assertEqual(bad, [])
            else:
                self.fail("the sweep did not reach the end")

    def test_approve_expiring_at_each_call(self):
        def act(r, ident):
            r.approve(r.row(ident))

        def check(r, ident, code, hit):
            row = r.row(ident)
            if row["status"] == "pending":
                self.assertEqual(posts(r), [], hit)
                r.client._transport = r.transport
                self.assertEqual(r.approve(row)["status"], "applied")
                return
            self.assertIn(row["status"], ("approved", "applied", "cleaning", "failed"), hit)
            if posts(r):
                self.assertNotEqual(row["status"], "failed", hit)
            row = self.settle(r, ident)
            self.assertIn(row["status"], ("applied", "failed"), hit)
            self.assertEqual(bool(r.ha.configs), row["status"] == "applied", hit)
            self.refused("changed", act, r, ident)
            self.assertLessEqual(len(posts(r)), 1)

        self.sweep(lambda r: r.submit()["id"], act, check)

    def test_approve_expiring_after_the_post_stays_guarded(self):
        def act(r, ident):
            r.approve(r.row(ident))

        def check(r, ident, code, hit):
            if posts(r) and hit[0] == "GET":
                self.assertIn(r.row(ident)["status"], ("approved", "applied"), hit)

        self.sweep(lambda r: r.submit()["id"], act, check)

    def test_undo_expiring_at_each_call(self):
        def prepare(r):
            ident = r.apply()
            r.on()
            return ident

        def check(r, ident, code, hit):
            row = r.row(ident)
            if r.ha.configs:
                self.assertIn(row["status"], ("applied", "undoing"), hit)
            self.assertFalse(row["off_failed"], hit)  # a cut-short wait is not a heater that stayed on
            row = self.settle(r, ident)
            if row["status"] == "applied":
                r.service.undo(ident)
            self.assertEqual((r.row(ident)["status"], r.ha.state(rig.HEATER), r.ha.configs),
                             ("undone", "off", {}), hit)

        self.sweep(prepare, lambda r, ident: r.service.undo(ident), check)


class BudgetTests(rig.Case):
    def card(self, r):
        return "\n".join(r.submit()["card"]["fixed"]["lines"])

    def other(self, r, number):
        ident = "owner%d" % number
        r.ha.handle("POST", rig.CONFIG + ident, "admin",
                    {"alias": "Owner %d" % number, "triggers": [], "actions": [{"entity_id": rig.HEATER}]})

    def test_complete_scan_is_worded_as_before(self):
        r = self.rig(memory=True)
        self.assertIn("Other automations that use this switch: None found by name.\n", self.card(r))

    def test_incomplete_scan_is_said_plainly(self):
        r = self.rig(memory=True)
        self.other(r, 1)
        self.other(r, 2)
        real = r.transport

        def transport(method, path, data, token, timeout):
            if path.endswith("owner2"):
                r.clocks.advance(20)
                raise OSError("timed out")
            return real(method, path, data, token, timeout)

        r.client._transport = transport
        text = self.card(r)
        self.assertIn("Owner 1; others %s." % UNCHECKED, text)
        self.assertNotIn("none found", text)

    def test_failed_scan_is_not_none_found(self):
        r = self.rig()
        self.other(r, 1)
        r.ha.fail_next(path=rig.CONFIG + "owner1")
        self.assertIn("Other automations that use this switch: %s." % UNCHECKED, self.card(r))

    def test_hanging_ha_submit_returns_within_its_budget(self):
        r = self.rig()
        self.other(r, 1)
        r.ha.delay(rig.CONFIG, 30)
        r.service.monotonic = time.monotonic
        started = time.monotonic()
        self.assertIn(UNCHECKED, self.card(r))
        self.assertLess(time.monotonic() - started, aw_service.SUBMIT_BUDGET + 0.5)

    def test_slow_checks_leave_the_row_pending(self):
        r = self.rig(memory=True)
        row = r.submit()
        real = r.transport

        def transport(method, path, data, token, timeout):
            if path == "/api/template":
                r.clocks.advance(30)
            return real(method, path, data, token, timeout)

        r.client._transport = transport
        self.refused("ha_unreachable", r.approve, row)
        self.assertEqual((r.row(row["id"])["status"], posts(r)), ("pending", []))

    def test_slow_load_returns_approved_and_reconcile_finishes(self):
        r = self.rig(memory=True)
        row = r.submit()
        r.ha.reload_delay = 40
        real = r.transport

        def transport(method, path, data, token, timeout):
            if path == "/api/template" and b"last_reported" in data:  # the reading, not the device look
                r.clocks.advance(15)
            return real(method, path, data, token, timeout)

        r.client._transport = transport
        self.assertEqual(r.approve(row)["status"], "approved")
        r.run(60)
        self.assertEqual(r.row(row["id"])["status"], "applied")

    def test_reconcile_has_a_budget_per_cycle(self):
        r = self.rig(memory=True)
        ids = []
        for number in range(4):
            r.ha.set_state("switch.load_%d" % number, "off", {"friendly_name": "Load %d" % number})
            ident = r.submit(rig.other_payload(name="Load %d" % number, target_entity="switch.load_%d" % number))["id"]
            r.store.transition(ident, "pending", "approved")
            r.store.transition(ident, "approved", "cleaning")
        real, spent = r.transport, []

        def transport(method, path, data, token, timeout):
            spent.append((path, timeout))
            r.clocks.advance(timeout)
            raise OSError("timed out")

        r.client._transport = transport
        r.service.reconcile()
        rows = [timeout for path, timeout in spent if path != "/api/template"]
        self.assertLessEqual(sum(rows), aw_service.RECONCILE_BUDGET)
        looks = [timeout for path, timeout in spent if path == "/api/template"]  # the device look
        self.assertEqual(looks, [aw_service.DEVICE_BUDGET])
        self.assertGreater(len(spent), 1)  # one row cannot use it all
        self.assertIsNotNone(real)


class CapTests(rig.Case):
    def heater(self, r, number):
        name = "switch.heater_%d" % number
        r.ha.set_state(name, "off", {"friendly_name": "Heater %d" % number})
        r.allow(name)
        return r.submit(rig.heater_payload(name="Heater %d" % number, target_entity=name))

    def test_fourth_guarded_heater_is_refused(self):
        r = self.rig(memory=True)
        rows = [self.heater(r, n) for n in range(4)]
        for row in rows[:3]:
            r.approve(row)
        message = self.refused("too_many", r.approve, rows[3])
        self.assertIn("three heater", message)
        self.assertEqual(r.row(rows[3]["id"])["status"], "pending")
        self.assertEqual(len(posts(r)), 3)
        r.apply(rig.other_payload())  # other loads are not counted
        r.service.undo(rows[0]["id"])
        r.approve(rows[3])

    def test_two_heaters_competing_for_the_third_place(self):
        r = self.rig()
        rows = [self.heater(r, n) for n in range(4)]
        for row in rows[:2]:
            r.approve(row)
        r.ha.delay("/api/template", 0.3)
        results = []

        def approve(row):
            try:
                results.append(r.approve(row)["status"])
            except aw_service.ServiceError as error:
                results.append(error.code)

        threads = [threading.Thread(target=approve, args=(row,)) for row in rows[2:]]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(results), ["applied", "too_many"])


class OrderTests(rig.Case):
    def test_rows_that_must_turn_off_go_first(self):
        r = self.rig(sensor="42", memory=True)
        ids = []
        for number in range(3):
            name = "switch.heater_%d" % number
            r.ha.set_state(name, "off", {"friendly_name": "Heater %d" % number})
            r.allow(name)
            ids.append(r.apply(rig.heater_payload(name="Heater %d" % number, target_entity=name)))
            r.clocks.advance(1)
            r.on(name)
        r.guard.tick()
        for number, ident in enumerate(ids):  # each in turn, wherever it falls in the order
            r.ha.set_automation_state(r.row(ident)["automation_id"], "off")
            r.ha.calls.clear()
            r.clocks.advance(30)
            r.guard.tick()
            paths = [c["path"] for c in r.ha.calls]
            self.assertLess(paths.index("/api/services/switch/turn_off"), paths.index("/api/template"), number)
            permits = [c for c in r.calls("POST", "/api/states/sensor.vesselstack_agent_permit_")]
            self.assertEqual(permits[0]["body"]["state"], "0")
            r.ha.set_automation_state(r.row(ident)["automation_id"], "on")
            r.on("switch.heater_%d" % number)

    def test_a_row_its_own_sensor_condemns_goes_first(self):
        r = self.rig(memory=True)
        sensors = ["sensor.cabin_%d" % n for n in range(3)]
        for number, sensor in enumerate(sensors):
            r.ha.set_state(sensor, "42", {"unit_of_measurement": "°F"})
            name = "switch.heater_%d" % number
            r.ha.set_state(name, "off", {"friendly_name": "Heater %d" % number})
            r.allow(name)
            r.apply(rig.heater_payload(name="Heater %d" % number, target_entity=name, sensor_entity=sensor))
            r.clocks.advance(1)
            r.on(name)
        r.guard.tick()
        for bad in ("50", "unavailable"):
            for number, sensor in enumerate(sensors):  # each in turn, wherever it falls in the order
                with self.subTest(bad=bad, number=number):
                    r.ha.set_state(sensor, bad)
                    r.ha.calls.clear()
                    r.clocks.advance(30)
                    r.guard.tick()
                    paths = [c["path"] for c in r.ha.calls]
                    self.assertLess(paths.index("/api/services/switch/turn_off"), paths.index("/api/template"))
                    self.assertEqual(r.ha.state("switch.heater_%d" % number), "off")
                    r.ha.set_state(sensor, "42")
                    r.on("switch.heater_%d" % number)


if __name__ == "__main__":
    unittest.main()
