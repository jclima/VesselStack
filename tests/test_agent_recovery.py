#!/usr/bin/env python3
"""Lost alerts, forget, damaged stores, restored rows and temperature sensors.  All names are fictional."""
import io
import json
import shutil
import sqlite3
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
import agent_write_rig as rig
import aw_admin
import aw_card
import aw_guard
import aw_service
import aw_store
import aw_template
from agent_write_rig import Case, HEATER, SENSOR

fake = rig.fake


class Recovery(Case):
    def applied(self, payload=None):
        r = self.rig(sensor="42")
        ident = r.apply(payload)
        r.guard.tick()
        return r, ident

    def admin(self, r, *args, url=None):
        token = Path(str(r.path) + ".token")
        token.write_text(fake.ADMIN_TOKEN + "\n", "ascii")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = aw_admin.main(list(args) + ([] if args[0] != "forget" else
                                               ["--url", url or r.ha.url, "--token-file", str(token)]))
        return code, out.getvalue() + err.getvalue()

    def forget(self, r, ident, target=HEATER, **kwargs):
        r.store.close()
        return self.admin(r, "forget", "--db", str(r.path), "--id", ident, "--statement",
                          aw_admin.statement(target), **kwargs)

    def forget_damaged(self, r, **kwargs):
        r.store.close()
        return self.admin(r, "forget", "--db", str(r.path), "--damaged-store", "--statement",
                          aw_admin.DAMAGED_STATEMENT, **kwargs)

    def alter(self, r, sql, *args):
        connection = sqlite3.connect(str(r.path))
        with connection:
            connection.execute(sql, args)
        connection.close()


class LostAlertTests(Recovery):
    def lose(self):
        r, ident = self.applied()
        r.on()
        r.run(60)
        r.ha.set_state(HEATER, "unavailable")
        r.run(240)
        self.assertEqual(r.row(ident)["guard_note"], "lost")
        automation_id = r.row(ident)["automation_id"]
        self.assertIn(automation_id, [n["notification_id"] for n in r.ha.notifications])
        return r, ident, automation_id

    def ids(self, r):
        return [n["notification_id"] for n in r.ha.notifications]

    def test_seen_again_takes_the_notification_back(self):
        r, ident, automation_id = self.lose()
        r.ha.set_state(HEATER, "off")
        r.run(60)
        self.assertEqual(r.row(ident)["guard_note"], "")
        self.assertNotIn(automation_id, self.ids(r))

    def test_a_failed_dismiss_is_tried_again_and_holds_nothing_up(self):
        r, ident, automation_id = self.lose()
        r.ha.set_state(HEATER, "off")
        r.ha.fail_next("/api/services/persistent_notification/dismiss", count=1)
        r.ha.calls.clear()
        r.run(30)
        self.assertGreater(r.permit(ident), 0)
        self.assertIn(automation_id, self.ids(r))
        r.run(30)
        self.assertNotIn(automation_id, self.ids(r))

    def test_after_a_restart_it_is_still_taken_back(self):
        r, ident, automation_id = self.lose()
        r.boot()
        r.ha.set_state(HEATER, "off")
        r.run(60)
        self.assertNotIn(automation_id, self.ids(r))

    def test_a_heater_that_will_not_turn_off_keeps_its_message(self):
        r, ident, automation_id = self.lose()
        r.ha.set_state(SENSOR, "50")  # too warm, so it is told to turn off
        r.ha.set_state(HEATER, "on")
        r.ha.stuck_on(HEATER)
        r.run(150)
        self.assertTrue(r.row(ident)["off_failed"])
        self.assertIn(automation_id, self.ids(r))
        self.assertIn("did not switch off", r.ha.notifications[-1]["message"])


class ForgetTests(Recovery):
    def check(self, state, kept, stuck=False):
        r, ident = self.applied()
        automation_id = r.row(ident)["automation_id"]
        r.ha.set_state(HEATER, state)
        if stuck:
            r.ha.stuck_on(HEATER)
        r.ha.calls.clear()
        with mock.patch("time.sleep"):
            code, said = self.forget(r, ident)
        self.assertEqual(code, 0, said)
        self.assertTrue(r.turn_offs())
        self.assertEqual(automation_id in r.ha.configs, kept, said)
        self.assertNotIn("before you restore power", said)
        if kept:
            self.assertIn("tells the switch to turn off whenever it reads on", said)
        self.assertEqual(aw_admin.rows(str(r.path)), [])  # released either way

    def test_a_switch_that_stays_on_keeps_the_automation(self):
        self.check("on", True, stuck=True)

    def test_a_switch_that_reads_off_loses_it(self):
        self.check("on", False)
        self.check("off", False)

    def test_unavailable_and_unknown_keep_it(self):
        self.check("unavailable", True)
        self.check("unknown", True, stuck=True)

    def test_damaged_store_uses_the_switch_in_the_automation(self):
        for state, kept in (("off", False), ("unavailable", True)):
            r, ident = self.applied()
            automation_id = r.row(ident)["automation_id"]
            r.ha.set_state(HEATER, state)
            r.path.write_bytes(b"not a database, fictional")
            r.store.close = lambda: None
            code, said = self.forget_damaged(r)
            self.assertEqual(code, 0, said)
            self.assertEqual(automation_id in r.ha.configs, kept, said)

    def test_damaged_store_keeps_an_automation_whose_switch_cannot_be_told(self):
        r, ident = self.applied()
        automation_id = r.row(ident)["automation_id"]
        r.ha.configs[automation_id]["actions"].append(
            {"action": "switch.turn_on", "target": {"entity_id": "switch.example_load"}})
        r.path.write_bytes(b"not a database, fictional")
        r.store.close = lambda: None
        code, said = self.forget_damaged(r)
        self.assertEqual(code, 0, said)
        self.assertIn(automation_id, r.ha.configs)

    def test_one_altered_row_does_not_wedge(self):
        for sql in ("UPDATE proposals SET payload_sha256='0'", "UPDATE proposals SET payload_json='{'",
                    "UPDATE proposals SET rendered_card_json='[]'"):
            r, ident = self.applied()
            r.store.close()
            self.alter(r, sql)
            code, said = self.forget(r, ident)
            self.assertEqual(code, aw_admin.NO_ROW, said)
            self.assertIn("--damaged-store", said)
            code, said = self.forget_damaged(r)
            self.assertEqual(code, 0, said)
            self.assertFalse(r.path.exists())

    def test_an_unreadable_store_names_the_command(self):
        r, ident = self.applied()
        r.store.close()
        self.alter(r, "UPDATE proposals SET payload_json='{'")
        code, said = self.admin(r, "installed", "--db", str(r.path))
        self.assertEqual(code, aw_admin.NOT_OFF)
        self.assertIn("sudo vesselstackctl agent-write forget --damaged-store", said)


class RestoreTests(Recovery):
    def prepare(self, r):
        r.store.close()
        return self.admin(r, "restore-prepare", "--db", str(r.path))

    def test_a_damaged_store_in_a_backup_is_set_aside(self):
        for damage in ("bytes", "row"):
            r, ident = self.applied()
            r.store.close()
            if damage == "bytes":
                r.path.write_bytes(b"not a database, fictional")
                Path(str(r.path) + "-wal").write_bytes(b"fictional")
            else:
                self.alter(r, "UPDATE proposals SET payload_sha256='0'")
            code, said = self.prepare(r)
            self.assertEqual(code, 0, said)
            self.assertIn("get no permit. Check every heater.", said)
            self.assertEqual(aw_admin.rows(str(r.path)), [])  # an empty store takes the live one's place
            self.assertTrue(list(r.path.parent.glob("*.damaged-*")))
            self.assertFalse(Path(str(r.path) + "-wal").exists())

    def test_a_rename_that_fails_aborts(self):
        r, ident = self.applied()
        r.store.close()
        r.path.write_bytes(b"not a database, fictional")
        with mock.patch("os.rename", side_effect=OSError("disk")):
            code, said = self.prepare(r)
        self.assertEqual(code, 1, said)
        self.assertEqual(r.path.read_bytes(), b"not a database, fictional")

    def test_the_restore_reason_outlives_the_one_word_note(self):
        r, ident = self.applied()
        self.assertEqual(self.prepare(r)[0], 0)
        r.boot()
        r.on()
        r.ha.stuck_on(HEATER)
        r.run(150)
        self.assertEqual(r.row(ident)["guard_note"], "off_failed")
        self.assertTrue(r.service.list()[0]["guard"]["restored"])
        r.ha.stuck_on(HEATER, False)
        r.boot()
        r.run(90)
        self.assertEqual(r.row(ident)["guard_note"], "restored")
        r.service.reset_limit(ident, peer_uid=0)
        self.assertFalse(r.service.list()[0]["guard"]["restored"])

    def test_a_run_limit_is_not_called_a_restore(self):
        r, ident = self.applied()
        r.on()
        r.ha.stuck_on(HEATER)
        r.run(7500)
        self.assertIsNotNone(r.row(ident)["latched_at"])
        self.assertFalse(r.service.list()[0]["guard"]["restored"])


class TemperatureTests(Recovery):
    def test_spellings_and_names(self):
        for unit in ("degF", "deg F", "deg C", "° F", "°F", "ºC", "℃", "Celsius", "fahrenheit", "F", "c", "K",
                     "Kelvin"):
            self.assertTrue(aw_template.temperature_like(unit, ""), unit)
        self.assertTrue(aw_template.temperature_like("%", "temperature"))
        for name in ("cabin_temp", "Temps", "salon_temperature", "cabinTemp", "temp2"):
            self.assertTrue(aw_template.temperature_like("", "", name), name)
        for unit, name in (("%", "template_count"), ("V", "attempt"), ("%", "cabin_humidity"), ("deg", "heading")):
            self.assertFalse(aw_template.temperature_like(unit, "", name), (unit, name))

    def test_never_other_and_no_wider_heater(self):
        for attributes in ({"unit_of_measurement": "degF"}, {"unit_of_measurement": "degrees Fahrenheit"},
                           {"unit_of_measurement": "%", "friendly_name": "Cabin temp"},
                           {"unit_of_measurement": "%", "device_class": "temperature"}):
            r = self.rig(sensor="42")
            r.ha.set_state("sensor.t1", "42", attributes)
            unit = attributes["unit_of_measurement"][:16]
            for kind in ("other", "heater"):
                payload = (rig.other_payload(sensor_entity="sensor.t1", unit=unit) if kind == "other"
                           else rig.heater_payload(sensor_entity="sensor.t1", unit=unit))
                with self.assertRaises(aw_service.ServiceError, msg=(kind, attributes)) as caught:
                    r.submit(payload)
                self.assertRegex(str(caught.exception), "°F or °C")

    def misfiled(self, edit):
        r = self.rig(sensor="40")
        with mock.patch.object(aw_template, "temperature_like", return_value=False):
            r.ha.set_state(SENSOR, "40", {"unit_of_measurement": "degF", "friendly_name": "Cabin"})
            ident = r.apply(rig.other_payload(sensor_entity=SENSOR, unit="degF"))
        automation_id = r.row(ident)["automation_id"]
        if edit:
            r.ha.configs[automation_id]["alias"] = "changed by hand"
        r.on(rig.LOAD)
        for _ in range(4):
            r.clocks.advance(30)
            r.service.reconcile()
        return r, ident, automation_id

    def test_a_misfiled_row_is_removed(self):
        r, ident, automation_id = self.misfiled(False)
        self.assertNotIn(automation_id, r.ha.configs)
        self.assertEqual(r.ha.state(rig.LOAD), "off")

    def test_an_edited_misfiled_row_is_switched_off_and_flagged(self):
        r, ident, automation_id = self.misfiled(True)
        self.assertIn(automation_id, r.ha.configs)
        self.assertEqual(r.ha.state(rig.LOAD), "off")
        self.assertEqual((r.row(ident)["status"], r.row(ident)["result"]), ("applied", "needs_heater_edited"))
        self.assertEqual([n["notification_id"] for n in r.ha.notifications], [automation_id])
        r.on(rig.LOAD)
        r.service.reconcile()
        self.assertEqual(r.ha.state(rig.LOAD), "off")
        del r.ha.configs[automation_id]  # the owner deletes it
        for _ in range(8):
            r.clocks.advance(30)
            r.service.reconcile()
        self.assertEqual(r.row(ident)["status"], "undone")


class CardTests(unittest.TestCase):
    def test_times_come_from_the_constants(self):
        self.assertLessEqual(aw_guard.PERMIT + 60, 4 * 60)
        self.assertEqual(aw_card.STALE, 1800)


if __name__ == "__main__":
    unittest.main()
