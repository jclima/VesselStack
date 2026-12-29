#!/usr/bin/env python3
"""Completing a repeating task, and hours-until-service without a Boat Hub schedule.  Data is fictional."""
import copy
import datetime as dt
import unittest
from unittest import mock

from test_maintenance_answers import TREE, Sources, app


def today():
    return dt.datetime.now(app.LOCAL_TZ).date().isoformat()


class CompletionTests(Sources):
    def read_now(self):
        self.tree = copy.deepcopy(TREE)
        self.tree["propulsion"]["port"]["runTime"]["timestamp"] = dt.datetime.now(dt.timezone.utc).isoformat()

    def done(self, task, **extra):
        return app.save_maintenance_task({**task, "completed": True, **extra})

    def test_a_current_reading_is_recorded_and_the_task_stays_open(self):
        self.read_now()
        task = self.add(interval_hours=250, last_done_hours=1000, due_hours=1250, due_date="2027-01-01")
        status, body = self.done(task)
        self.assertEqual(200, status)
        saved = body["task"]
        self.assertEqual((False, today(), 1212.0, None, None), (saved["completed"], saved["last_done_date"],
                         saved["last_done_hours"], saved["due_hours"], saved["due_date"]))
        self.assertEqual({"date": today(), "hours": 1212}, body["recorded"])
        self.assertEqual(1462, app.maintenance_schedule_now()["next"]["due_at_hours"])

    def test_an_old_reading_with_no_running_since_is_still_a_fact(self):
        self.run_rows = [{"running": "0", "total": "50"}]
        status, body = self.done(self.add(interval_hours=250))
        self.assertEqual((200, 1212), (status, body["recorded"]["hours"]))

    def test_outrun_or_missing_hours_are_asked_for_not_stored(self):
        task = self.add(interval_hours=250)
        status, body = self.done(task)
        self.assertEqual(409, status)
        self.assertTrue(body["needs_hours"])
        stored = app.session_store.list_maintenance()[0]
        self.assertEqual((False, None, 1250.0), (stored["completed"], stored["last_done_hours"], stored["due_hours"]))
        status, body = self.done(task, completion_hours="1215.5")
        self.assertEqual((200, 1215.5), (status, body["task"]["last_done_hours"]))
        for bad in ("-1", "nan", "many"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.done(task, completion_hours=bad)

    def test_an_estimate_from_the_meter_is_not_stored(self):
        self.tree = {"error": "down"}
        app.session_store.save_engine_meter({"engine": "port", "hours": 900, "read_date": "2026-12-01"})
        self.assertTrue(app.engine_hours_now()["port"]["estimate"])
        self.assertEqual(409, self.done(self.add(interval_hours=250))[0])

    def test_day_interval_does_not_ask_for_hours_and_keeps_the_saved_value(self):
        status, body = self.done(self.add(interval_days=365, due_hours=None, last_done_hours=100))
        self.assertEqual((200, 100, False), (status, body["task"]["last_done_hours"], body["task"]["completed"]))
        self.assertEqual(today(), body["task"]["last_done_date"])

    def test_a_task_without_an_interval_completes_as_before(self):
        status, body = self.done(self.add())
        self.assertEqual(200, status)
        self.assertTrue(body["task"]["completed"])
        self.assertEqual(1250, body["task"]["due_hours"])
        self.assertNotIn("recorded", body)

    def test_the_owner_can_correct_the_record(self):
        self.read_now()
        saved = self.done(self.add(interval_hours=250))[1]["task"]
        status, body = app.save_maintenance_task({**saved, "last_done_hours": "1200"})
        self.assertEqual((200, 1200.0), (status, body["task"]["last_done_hours"]))


class HoursUntilServiceTests(Sources):
    QUESTION = "how many hours until service?"

    def test_without_a_schedule_the_sensor_route_is_used(self):
        sensors = {"matched": [{"entity_id": "sensor.port_hours_until_service", "state": "38", "unit": "h"}]}
        with mock.patch.object(app, "ha_telemetry_context", return_value=sensors) as asked:
            context = app.collect_context(self.QUESTION)
        asked.assert_called_once()
        self.assertFalse(context["question_type"]["maintenance_schedule"])
        self.assertIn("service", context["question_type"]["concepts"])
        self.assertNotIn("maintenance_schedule", context)
        self.assertNotIn("no maintenance schedule", app.generate_answer(self.QUESTION, context))

    def test_with_an_open_task_the_schedule_answers(self):
        self.add()
        self.assertTrue(app.collect_context(self.QUESTION)["question_type"]["maintenance_schedule"])

    def test_other_schedule_questions_still_say_there_is_none(self):
        _context, answer = self.ask("when is my next engine maintenance?")
        self.assertIn("You have no maintenance schedule yet.", answer)


if __name__ == "__main__":
    unittest.main()
