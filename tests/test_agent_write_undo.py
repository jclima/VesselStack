#!/usr/bin/env python3
"""Write service: undo, disable removal and resuming a removal.  All data is fictional."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
from agent_write_rig import Case

fake = rig.fake


def order(r, ident):
    """The turn_off and DELETE calls, in order."""
    return ["off" if "turn_off" in c["path"] else "delete" for c in r.ha.calls
            if c["path"].endswith("turn_off") or c["method"] == "DELETE"]


class UndoTests(Case):
    def test_scenario_four_submit_apply_undo(self):
        r = self.rig(sensor="39")
        row = r.submit()
        self.assertEqual(row["status"], "pending")
        ident = r.approve(row)["id"]
        self.assertEqual(r.row(ident)["status"], "applied")
        answer = r.service.undo(ident, peer_uid=0)
        self.assertEqual((answer["record"]["status"], answer["target_state"]), ("undone", "off"))
        self.assertEqual(r.ha.configs, {})
        self.assertIsNotNone(answer["record"]["undone_at"])

    def test_undo_while_on_turns_off_before_delete(self):
        r = self.rig()
        ident = r.apply()
        r.on()
        r.service.undo(ident)
        self.assertEqual(r.ha.state(rig.HEATER), "off")
        self.assertEqual(order(r, ident)[:2], ["off", "delete"])
        self.assertEqual(r.permit(ident), 0)

    def test_undo_stops_when_off_unconfirmed(self):
        r = self.rig()
        ident = r.apply()
        r.on()
        r.ha.stuck_on(rig.HEATER)
        started = r.clocks.mono
        self.assertIn("breaker", self.refused("off_unconfirmed", r.service.undo, ident))
        self.assertTrue(30 <= r.clocks.mono - started <= 32)
        row = r.row(ident)
        self.assertEqual((row["status"], row["off_failed"], row["result"]), ("applied", True, "off_unconfirmed"))
        self.assertEqual(r.calls("DELETE"), [])
        self.assertEqual(len(r.ha.configs), 1)
        r.ha.stuck_on(rig.HEATER, False)
        r.service.undo(ident)
        self.assertEqual(r.row(ident)["status"], "undone")

    def test_unavailable_heater_keeps_the_automation(self):
        r = self.rig()
        ident = r.apply()
        r.ha.set_state(rig.HEATER, "unavailable")
        self.refused("off_unconfirmed", r.service.undo, ident)
        self.assertEqual((r.row(ident)["status"], len(r.ha.configs)), ("applied", 1))

    def test_edited_automation_not_touched(self):
        for payload in (rig.heater_payload(), rig.other_payload()):
            r = self.rig()
            ident = r.apply(payload)
            aid = r.row(ident)["automation_id"]
            config = dict(r.client.get_config(aid), alias="Mine now")
            r.client.post_config(aid, config)
            r.ha.calls.clear()
            self.assertIn("Delete it in Home Assistant", self.refused("edited", r.service.undo, ident))
            self.assertEqual(r.row(ident)["status"], "applied")
            self.assertEqual([c for c in r.ha.calls if c["method"] != "GET"], [])
            r.client.delete_config(aid)
            r.service.undo(ident)
            self.assertEqual(r.row(ident)["status"], "undone")

    def test_delete_400_then_404_counts_as_removed(self):
        r = self.rig()
        ident = r.apply()
        original = r.client.delete_config

        def vanish_first(aid, timeout=None):
            r.ha.configs.pop(aid)
            original(aid, timeout)

        r.client.delete_config = vanish_first
        r.service.undo(ident)
        self.assertEqual(r.calls("DELETE")[-1]["status"], 400)
        self.assertEqual(r.row(ident)["status"], "undone")

    def test_delete_that_does_not_take_is_retried_then_given_back(self):
        r = self.rig()
        ident = r.apply()
        r.ha.fail_next(path=rig.CONFIG, method="DELETE", count=3)
        self.assertIn("keeps trying", self.refused("ha_unreachable", r.service.undo, ident))
        self.assertEqual(r.row(ident)["status"], "undoing")
        with self.assertRaises(Exception):
            r.client.delete_config(r.row(ident)["automation_id"])
        r.service.reconcile()  # the third failure
        r.clocks.advance(31)
        r.ha.fail_next(path=rig.CONFIG, method="DELETE")
        r.service.reconcile()
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "undone")

    def test_heater_on_after_delete_stays_undoing_until_off(self):
        r = self.rig()
        ident = r.apply()
        original = r.client.delete_config

        def delete_then_on(aid, timeout=None):
            original(aid, timeout)
            r.on()

        r.client.delete_config = delete_then_on
        self.refused("off_unconfirmed", r.service.undo, ident)
        self.assertEqual(r.row(ident)["status"], "undoing")  # never applied again: the config is gone
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "undoing")
        r.ha.set_state(rig.HEATER, "off")
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "undone")

    def test_undoing_resumes_after_a_restart(self):
        r = self.rig()
        ident = r.apply()
        r.store.transition(ident, "applied", "undoing")
        r.boot()
        r.service.reconcile()
        self.assertEqual((r.row(ident)["status"], r.ha.configs), ("undone", {}))

    def test_undoing_that_cannot_turn_off_returns_to_applied(self):
        r = self.rig()
        ident = r.apply()
        r.on()
        r.store.transition(ident, "applied", "undoing")
        r.service.reconcile()
        r.clocks.advance(31)
        r.service.reconcile()
        self.assertEqual((r.row(ident)["status"], r.row(ident)["off_failed"]), ("applied", True))
        self.assertEqual(r.calls("DELETE"), [])

    def test_other_kind(self):
        for turn_off, state in ((False, "on"), (True, "off")):
            r = self.rig()
            ident = r.apply(rig.other_payload())
            r.on(rig.LOAD)
            answer = r.service.undo(ident, turn_target_off=turn_off)
            self.assertEqual((answer["record"]["status"], answer["target_state"]), ("undone", state))
            if turn_off:
                self.assertEqual(order(r, ident), ["delete", "off"])

    def test_turn_target_off_refused_for_a_heater(self):
        r = self.rig()
        ident = r.apply()
        for value in (True, False):
            self.refused("bad_request", r.service.undo, ident, turn_target_off=value)

    def test_nothing_to_undo(self):
        r = self.rig()
        row = r.submit()
        self.refused("changed", r.service.undo, row["id"])


class RemovalTests(Case):
    """Disable and uninstall: rows that are not `applied` but whose config may exist."""

    def half(self, r, state, on=False):
        row = r.submit()
        stored = r.row(row["id"])
        r.store.transition(row["id"], "pending", "approved")
        r.client.post_config(stored["automation_id"], rig.aw_service.aw_template.automation(
            stored["payload"], stored["automation_id"]))
        if state == "cleaning":
            r.store.transition(row["id"], "approved", "cleaning", result="not_loaded")
        if on:
            r.on()
        return row["id"]

    def test_approved_and_cleaning_rows_are_removed_off_first(self):
        for state in ("approved", "cleaning"):
            r = self.rig()
            ident = self.half(r, state, on=True)
            self.assertEqual(r.service.remove_heaters(), [ident])
            self.assertEqual((r.row(ident)["status"], r.ha.configs, r.ha.state(rig.HEATER)),
                             ("cleaning", {}, "off"), state)
            r.settle()
            self.assertEqual((r.row(ident)["status"], r.ha.configs, r.ha.state(rig.HEATER)),
                             ("failed", {}, "off"), state)
            self.assertEqual(order(r, ident)[:2], ["off", "delete"])

    def test_removal_stops_and_keeps_a_stuck_heater(self):
        for state in ("approved", "cleaning"):
            r = self.rig()
            ident = self.half(r, state, on=True)
            r.ha.stuck_on(rig.HEATER)
            self.refused("off_unconfirmed", r.service.remove_heaters)
            self.assertEqual((r.row(ident)["status"], len(r.ha.configs)), ("cleaning", 1), state)

    def test_remove_heaters_stops_at_the_first_failure(self):
        r = self.rig()
        r.ha.set_state("switch.saloon_heater", "off", {"friendly_name": "Saloon heater"})
        r.allow("switch.saloon_heater")
        first = r.apply()
        r.clocks.advance(1)
        second = r.apply(rig.heater_payload(name="Saloon heater below 40", target_entity="switch.saloon_heater"))
        r.on()
        r.ha.stuck_on(rig.HEATER)
        self.refused("off_unconfirmed", r.service.remove_heaters)
        self.assertEqual((r.row(first)["status"], r.row(second)["status"]), ("applied", "applied"))
        r.ha.stuck_on(rig.HEATER, False)
        self.assertEqual(r.service.remove_heaters(), [first, second])

    def test_remove_heaters_leaves_other_loads(self):
        r = self.rig()
        ident = r.apply(rig.other_payload())
        self.assertEqual(r.service.remove_heaters(), [])
        self.assertEqual(r.row(ident)["status"], "applied")


if __name__ == "__main__":
    unittest.main()
