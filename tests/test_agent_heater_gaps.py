#!/usr/bin/env python3
"""Reset against the live switch, repeated alarms, damaged stores and temperature names.  All data is fictional."""
import io
import sqlite3
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
import agent_write_rig as rig
import aw_admin
import aw_ha
import aw_service
import aw_store
import aw_template
from agent_write_rig import Case, HEATER, SENSOR

fake = rig.fake
CREATE = "/api/services/persistent_notification/create"
FORGOTTEN = "No VesselStack heater automation was found"


class Gaps(Case):
    def applied(self, **kwargs):
        r = self.rig(sensor="42", **kwargs)
        ident = r.apply()
        r.guard.tick()
        return r, ident

    def latched(self, **kwargs):
        r, ident = self.applied(**kwargs)
        r.store.latch(ident)
        r.run(60)
        return r, ident

    def admin(self, r, *args):
        token = Path(str(r.path) + ".token")
        token.write_text(fake.ADMIN_TOKEN + "\n", "ascii")
        if args[0] == "forget":
            args += ("--url", r.ha.url, "--token-file", str(token))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("time.sleep"):
            code = aw_admin.main(list(args))
        return code, out.getvalue() + err.getvalue()


class ResetTests(Gaps):
    def assert_refused(self, r, ident):
        before, events = r.row(ident), r.store.events()
        with self.assertRaises(aw_service.ServiceError) as caught:
            r.service.reset_limit(ident, peer_uid=0)
        self.assertEqual(caught.exception.code, "precondition")
        self.assertIn("does not read off", str(caught.exception))
        self.assertIn("breaker", str(caught.exception))
        self.assertEqual((r.row(ident), r.store.events()), (before, events))
        self.assertTrue(r.guard.latched_in_memory(ident))

    def test_only_a_switch_that_reads_off_allows_a_reset(self):
        r, ident = self.latched()
        for state in ("on", "unavailable", "unknown"):
            r.ha.set_state(HEATER, state)
            self.assert_refused(r, ident)
        r.ha.remove_state(HEATER)
        self.assert_refused(r, ident)
        r.ha.set_state(HEATER, "off")
        for code in ("ha_unreachable", "token_rejected"):
            with mock.patch.object(r.client, "get_state", side_effect=aw_ha.HAError(code)):
                self.assert_refused(r, ident)
        r.service.reset_limit(ident, peer_uid=0)
        self.assertIsNone(r.row(ident)["latched_at"])

    def test_a_silent_heater_keeps_its_alarm(self):
        r, ident = self.applied()
        r.on()
        r.run(60)
        r.store.latch(ident)
        r.ha.set_state(HEATER, "unavailable")
        r.run(240)
        self.assertEqual(r.row(ident)["guard_note"], "lost")
        self.assert_refused(r, ident)
        self.assertEqual(r.row(ident)["guard_note"], "lost")
        r.run(30)
        self.assertEqual(r.row(ident)["guard_note"], "lost")

    def test_a_reset_leaves_the_alarm_words_to_the_guard(self):
        for note, failed in (("off_failed", True), ("lost", False)):
            r, ident = self.latched()
            r.store.guard_update(ident, off_failed=failed, off_fails=3 if failed else 0, guard_note=note)
            r.service.reset_limit(ident, peer_uid=0)
            row = r.row(ident)
            self.assertEqual((row["latched_at"], row["guard_note"], row["off_failed"]), (None, note, failed))

    def test_a_restored_row_is_held_the_same_way(self):
        r, ident = self.applied()
        r.store.close()
        self.assertEqual(self.admin(r, "restore-prepare", "--db", str(r.path))[0], 0)
        r.boot()
        r.run(60)
        r.ha.set_state(HEATER, "unavailable")
        self.assert_refused(r, ident)
        r.ha.set_state(HEATER, "off")
        r.service.reset_limit(ident, peer_uid=0)
        self.assertIsNone(r.row(ident)["latched_at"])


class MisfiledSwitchTests(Gaps):
    """A temperature rule filed as "other" keeps its automation until its switch reads off (review finding)."""
    SAID = "switch it off at the breaker"

    def stored(self, fail=None):
        r = self.rig(sensor="42", memory=True)
        with mock.patch.object(aw_template, "check_entities"):  # as stored before the rule existed
            ident = r.apply(rig.other_payload(sensor_entity=SENSOR, unit="°F"))
        r.on(rig.LOAD)
        if fail == "stuck":
            r.ha.stuck_on(rig.LOAD)
        elif fail:
            r.ha.set_state(rig.LOAD, fail)
        r.ha.calls.clear()
        return r, ident, r.row(ident)["automation_id"]

    def look(self, r, seconds):
        for _ in range(int(seconds // 30)):
            r.clocks.advance(30)
            r.service.reconcile()

    def said(self, r):
        return [c for c in r.calls("POST", CREATE) if self.SAID in c["body"]["message"].lower()]

    def held(self, r):
        return (aw_admin.heaters(r.path), aw_admin.unconfirmed(r.path))

    def test_it_is_neither_deleted_nor_closed_until_the_switch_reads_off(self):
        for fail in ("stuck", "unavailable"):
            r, ident, automation_id = self.stored(fail)
            self.look(r, 600)
            row = r.row(ident)
            self.assertEqual((row["status"], row["result"], row["off_failed"]), ("undoing", "needs_heater", True), fail)
            self.assertIn(automation_id, r.ha.configs)
            self.assertGreater(len(r.turn_offs(rig.LOAD)), 15)
            self.assertEqual(len(self.said(r)), 1)
            self.assertIn(rig.LOAD, self.said(r)[0]["body"]["message"])
            self.assertEqual(self.held(r), ([(ident, rig.LOAD)], [(ident, rig.LOAD)]))
            self.look(r, 420)
            self.assertEqual(len(self.said(r)), 2)
            r.boot()  # a restart: the notification is still taken back
            r.ha.stuck_on(rig.LOAD, False)
            r.ha.set_state(rig.LOAD, "off")
            self.look(r, 30)
            self.assertEqual(r.row(ident)["status"], "undone", fail)
            self.assertNotIn(automation_id, r.ha.configs)
            self.assertEqual(r.ha.notifications, [])
            self.assertEqual(self.held(r), ([], []))

    def test_a_refused_turn_off_still_alarms(self):
        r, ident, automation_id = self.stored("stuck")
        with mock.patch.object(r.client, "turn_off", side_effect=aw_ha.HAError("ha_unreachable")):
            self.look(r, 90)
        self.assertEqual(len(self.said(r)), 1)
        self.assertIn(automation_id, r.ha.configs)

    def test_removing_it_by_hand_says_the_breaker_and_keeps_it(self):
        r, ident, automation_id = self.stored("stuck")
        self.look(r, 60)
        with self.assertRaises(aw_service.ServiceError) as caught:
            r.service.undo(ident)
        self.assertEqual(caught.exception.code, "off_unconfirmed")
        self.assertIn(automation_id, r.ha.configs)
        r.ha.stuck_on(rig.LOAD, False)
        self.assertEqual(r.service.undo(ident)["record"]["status"], "undone")

    def test_a_row_the_owner_removes_on_purpose_is_removed_as_before(self):
        r = self.rig(sensor="42", memory=True)
        ident = r.apply(rig.other_payload())
        r.on(rig.LOAD)
        r.ha.stuck_on(rig.LOAD)
        self.assertEqual(r.service.undo(ident)["record"]["status"], "undone")
        self.assertEqual(self.held(r), ([], []))

    def test_forget_releases_it(self):
        r, ident, automation_id = self.stored("unavailable")
        self.look(r, 60)
        r.store.close()
        token = Path(str(r.path) + ".token")
        token.write_text(fake.ADMIN_TOKEN + "\n", "ascii")
        with mock.patch.object(aw_admin, "_client", return_value=r.client), redirect_stdout(io.StringIO()):
            aw_admin.forget(r.path, "", str(token), ident, aw_admin.statement(rig.LOAD))
        self.assertEqual(self.held(r), ([], []))
        self.assertNotIn(automation_id, r.ha.configs)


class RepeatedAlarmTests(Gaps):
    def lost(self):
        r, ident = self.applied(memory=True)
        r.on()
        r.run(60)
        r.ha.set_state(HEATER, "unavailable")
        r.ha.calls.clear()
        r.run(240)
        return r, ident

    def stuck(self):
        r, ident = self.applied(memory=True)
        r.on()
        r.ha.stuck_on(HEATER)
        r.ha.set_state(SENSOR, "50")
        r.ha.calls.clear()
        r.run(150)
        self.assertTrue(r.row(ident)["off_failed"])
        return r, ident

    def sent(self, r, text):
        return [c for c in r.calls("POST", CREATE) if text in c["body"]["message"] and c["status"] == 200]

    def check(self, make, text):
        r, ident = make()
        self.assertEqual(len(self.sent(r, text)), 1)
        r.run(600)
        self.assertEqual(len(self.sent(r, text)), 1)
        r.run(420)  # fifteen minutes after the first
        self.assertEqual(len(self.sent(r, text)), 2)
        r.ha.notifications.clear()  # Home Assistant restarted and forgot them
        r.down = True
        r.run(60)
        r.down = False
        r.run(30)
        self.assertEqual(len(self.sent(r, text)), 3)
        self.assertEqual({c["body"]["notification_id"] for c in self.sent(r, text)}, {r.row(ident)["automation_id"]})
        r.run(60)
        self.assertEqual(len(self.sent(r, text)), 3)
        r.ha.stuck_on(HEATER, False)
        r.ha.set_state(HEATER, "off")
        r.run(1900)
        self.assertEqual(len(self.sent(r, text)), 3)

    def test_cannot_see_is_said_again(self):
        self.check(self.lost, "cannot see this heater")

    def test_did_not_switch_off_is_said_again(self):
        self.check(self.stuck, "did not switch off")

    def test_a_flapping_home_assistant_does_not_flood(self):
        for make, text in ((self.lost, "cannot see this heater"), (self.stuck, "did not switch off")):
            r, ident = make()
            r.ha.calls.clear()
            for _ in range(20):  # twenty returns in twenty minutes
                r.down = True
                r.run(30)
                r.down = False
                r.run(30)
            self.assertGreaterEqual(len(self.sent(r, text)), 3, text)
            self.assertLessEqual(len(self.sent(r, text)), 6, text)

    def test_off_failed_then_lost_then_off_takes_the_message_back(self):
        r, ident = self.stuck()
        r.ha.set_state(HEATER, "unavailable")
        r.run(300)
        self.assertEqual(r.row(ident)["guard_note"], "lost")
        r.ha.stuck_on(HEATER, False)
        r.ha.set_state(HEATER, "off")
        r.run(60)
        self.assertEqual(r.ha.notifications, [])

    def test_a_refused_message_is_tried_again_and_follows_the_turn_off_and_the_permit(self):
        r, ident = self.applied()  # over sockets: a request can be made to fail
        r.on()
        r.ha.stuck_on(HEATER)
        r.ha.set_state(SENSOR, "50")
        r.ha.fail_next(CREATE, count=1)
        r.ha.calls.clear()
        r.run(150)
        said = self.sent(r, "did not switch off")
        self.assertEqual(len(said), 1)
        self.assertEqual(len(r.calls("POST", CREATE)), 2)
        calls = r.ha.calls
        first = calls.index(r.calls("POST", CREATE)[0])
        cycle = [c["path"] for c in calls[:first]]
        self.assertIn("/api/services/switch/turn_off", cycle)
        self.assertTrue(any(p.startswith("/api/states/sensor.vesselstack_agent_permit_") for p in cycle))


class StoreTests(Gaps):
    def hot(self, path):
        subprocess.run([sys.executable, str(ROOT / "tests/fixtures/hot_journal.py"), str(path),
                        "UPDATE proposals SET result='half'"], check=False)
        self.assertTrue(Path(str(path) + "-journal").exists())

    def test_a_hot_journal_is_not_damage(self):
        for command in ("installed", "heaters", "unconfirmed"):
            r, ident = self.applied()
            r.store.close()
            self.hot(r.path)
            code, said = self.admin(r, command, "--db", str(r.path))
            self.assertEqual(code, 0, said)
            r.store = aw_store.Store(r.path)
            self.assertEqual(r.row(ident)["result"], "")

    def test_one_read_or_lock_error_is_not_damage(self):
        real_connect, real_store = sqlite3.connect, aw_store.Store

        def once(real, error):
            state = []

            def call(*args, **kwargs):
                if not state:
                    state.append(1)
                    raise error
                return real(*args, **kwargs)
            return call

        r, ident = self.applied()
        r.store.close()
        with mock.patch.object(sqlite3, "connect", once(real_connect, sqlite3.OperationalError("locked"))):
            code, said = self.admin(r, "installed", "--db", str(r.path))
        self.assertEqual((code, said.split()[0]), (0, "heaters=1"), said)
        with mock.patch.object(aw_store, "Store", once(real_store, aw_store.StoreError("busy"))):
            code, said = self.admin(r, "forget", "--db", str(r.path), "--id", "0" * 32, "--statement", "x")
        self.assertEqual(code, aw_admin.NO_ROW, said)
        self.assertNotIn("damaged", said)
        with mock.patch.object(aw_store, "Store", once(real_store, aw_store.StoreError("busy"))):
            code, said = self.admin(r, "forget", "--db", str(r.path), "--damaged-store", "--statement",
                                    aw_admin.DAMAGED_STATEMENT)
        self.assertEqual(code, aw_admin.NOT_DAMAGED, said)
        with mock.patch.object(aw_store, "Store", once(real_store, aw_store.StoreError("busy"))):
            code, said = self.admin(r, "restore-prepare", "--db", str(r.path))
        self.assertEqual(code, 0, said)
        self.assertFalse(list(r.path.parent.glob("*.damaged-*")))

    def test_a_file_that_is_not_a_store_is_still_damage(self):
        r, ident = self.applied()
        r.store.close()
        r.path.write_bytes(b"not a database, fictional" * 100)
        self.assertEqual(self.admin(r, "installed", "--db", str(r.path))[0], aw_admin.NOT_OFF)


class UnrecognisedTests(Gaps):
    def damaged(self, change, state="on"):
        r, ident = self.applied()
        automation_id = r.row(ident)["automation_id"]
        change(r, automation_id)
        r.ha.set_state(HEATER, state)
        r.store.close()
        r.path.write_bytes(b"not a database, fictional")
        r.ha.calls.clear()
        code, said = self.admin(r, "forget", "--db", str(r.path), "--damaged-store", "--statement",
                                aw_admin.DAMAGED_STATEMENT)
        self.assertEqual(code, 0, said)
        self.assertNotIn(FORGOTTEN, said)
        self.assertIn(automation_id, said)
        return r, automation_id, said

    def test_a_reworded_description_is_listed_and_kept(self):
        for state in ("on", "off"):
            r, automation_id, said = self.damaged(
                lambda r, i: r.ha.configs[i].update(description="Fictional note by the owner"), state)
            self.assertIn("does not recognise", said)
            self.assertIn(automation_id, r.ha.configs)
            self.assertEqual(r.turn_offs(), [])

    def test_one_without_a_stored_configuration_is_listed(self):
        def lose(r, automation_id):  # an entity with no stored configuration: the read answers 404
            del r.ha.configs[automation_id]
            r.ha.set_state("automation.fictional_leftover", "on", {"id": automation_id})

        said = self.damaged(lose)[2]
        self.assertIn("does not recognise", said)


class TemperatureNameTests(Gaps):
    def test_names_and_spellings(self):
        for name in ("cabintemp", "cabintemp2", "SalonTemps", "waterTemperaturesensor", "cabinthermometer",
                     "saloonthermostat1", "Engine room temperatures"):
            self.assertTrue(aw_template.temperature_like("", "", name), name)
        for unit in ("Celcius", "degrees celcius", "° celcius"):
            self.assertTrue(aw_template.temperature_like(unit, ""), unit)
        for unit, name in (("%", "attempt"), ("%", "attempts"), ("%", "template_count"), ("%", "temple_door"),
                           ("V", "tempest_battery")):
            self.assertFalse(aw_template.temperature_like(unit, "", name), name)

    def test_a_heater_accepts_nothing_new(self):
        for unit in ("celcius", "degrees"):
            r = self.rig(sensor="42")
            r.ha.set_state("sensor.cabintemp", "42", {"unit_of_measurement": unit})
            with self.assertRaises(aw_service.ServiceError):
                r.submit(rig.heater_payload(sensor_entity="sensor.cabintemp", unit=unit))
            with self.assertRaises(aw_service.ServiceError):
                r.submit(rig.other_payload(sensor_entity="sensor.cabintemp", unit=unit))


if __name__ == "__main__":
    unittest.main()
