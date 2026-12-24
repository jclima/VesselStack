#!/usr/bin/env python3
"""A save that Home Assistant completes late must not leave an unmanaged automation.  All data is fictional."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_ha
import aw_server
import aw_store
from agent_write_rig import Case


class LateSaveTests(Case):
    def cleaning_row(self, r):
        """An "other" load whose POST never answered: nothing is stored yet, so the row is cleaning."""
        row = r.submit(rig.other_payload())
        real = r.client.post_config

        def lost(automation_id, config, timeout=None):
            self.late = (automation_id, config)
            raise aw_ha.HAError()
        r.client.post_config = lost
        self.refused("ha_unreachable", r.approve, row)
        r.client.post_config = real
        return row["id"]

    def complete_late(self, r):
        r.client.post_config(*self.late)

    def test_failed_needs_a_quiet_window(self):
        r = self.rig()
        ident = self.cleaning_row(r)
        for _ in range(3):
            r.clocks.advance(30)
            r.service.reconcile()
            self.assertEqual(r.row(ident)["status"], "cleaning")
        for _ in range(3):
            r.clocks.advance(30)
            r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "failed")

    def test_late_save_is_deleted_and_the_window_starts_again(self):
        r = self.rig()
        ident = self.cleaning_row(r)
        for _ in range(3):
            r.clocks.advance(30)
            r.service.reconcile()
        self.complete_late(r)
        r.clocks.advance(30)
        r.service.reconcile()
        self.assertIsNone(r.client.get_config(r.row(ident)["automation_id"]))
        self.assertEqual(r.row(ident)["status"], "cleaning")
        r.clocks.advance(90)
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "cleaning")
        for _ in range(3):
            r.clocks.advance(30)
            r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "failed")

    def test_an_unanswered_cycle_or_a_long_gap_restarts_the_window(self):
        r = self.rig(memory=True)
        ident = self.cleaning_row(r)
        for step in (30, 30, 30):
            r.clocks.advance(step)
            r.service.reconcile()
        r.down = True
        r.clocks.advance(30)
        r.service.reconcile()
        r.down = False
        r.clocks.advance(30)
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "cleaning")
        r.clocks.advance(600)  # nobody looked for ten minutes
        r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "cleaning")

    def test_undo_of_a_waiting_row_answers_with_the_row(self):
        r = self.rig()
        ident = self.cleaning_row(r)
        answer = r.service.undo(ident, peer_uid=0)
        self.assertEqual(answer["record"]["status"], "cleaning")

    def test_a_refused_save_fails_at_once(self):
        r = self.rig()
        row = r.submit(rig.other_payload())
        r.client.post_config = lambda *a, **k: False
        self.refused("precondition", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "failed")


class ListTests(Case):
    def test_guarded_and_applied_rows_come_first_and_truncation_is_flagged(self):
        r = self.rig()
        kept = r.apply(rig.other_payload())
        r.clocks.advance(10)
        for number in range(60):
            r.ha.set_state("switch.spare_%d" % number, "off", {"friendly_name": "Spare %d" % number})
            r.clocks.advance(200)
            row = r.submit(rig.other_payload(target_entity="switch.spare_%d" % number,
                                             name="Spare %d" % number))
            r.service.reject(row["id"], peer_uid=0)
        api = aw_server.Api(r.service, r.store, ha=r.client)
        answer = api.dispatch("list", {}, 0)
        self.assertEqual(len(answer["result"]), 50)
        self.assertEqual(answer["result"][0]["id"], kept)
        self.assertIs(answer["truncated"], True)
        self.assertEqual(json.loads(aw_server.encode(answer))["truncated"], True)
        one = api.dispatch("list", {"status": "applied"}, 0)
        self.assertIs(one["truncated"], False)

    def test_an_answer_too_long_is_flagged(self):
        answer = {"ok": True, "result": [{"x": "y" * 100000} for _ in range(4)], "truncated": False}
        sent = json.loads(aw_server.encode(answer))
        self.assertTrue(sent["truncated"])
        self.assertEqual(len(sent["result"]), 2)


if __name__ == "__main__":
    unittest.main()
