#!/usr/bin/env python3
"""Maintenance routing, answers, evidence and endpoints.  All data is fictional."""
import datetime as dt
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import app
from owner_fixtures import isolate

QUESTION = "when is my next engine maintenance?"
TREE = {"propulsion": {"port": {"runTime": {"value": 4363200, "timestamp": "2026-12-23T14:10:00Z"}}}}


class Sources(unittest.TestCase):
    """A temporary store and no network: Signal K, InfluxDB and Home Assistant are stubbed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = isolate(self, folder.name)
        self.run_rows = [{"running": "1440", "total": "2000"}]
        self.tree = TREE
        for patcher in (
            mock.patch.object(app.memory_index, "db_path", lambda *a, **k: db),
            mock.patch.object(app, "setting_value", lambda key, default=None: "local" if key == "BOAT_CHAT_PROVIDER" else default),
            mock.patch.object(app, "get_signalk_self", lambda: self.tree),
            mock.patch.object(app, "query_influx", self.influx),
            mock.patch.object(app, "current_telemetry_snapshot", return_value={"values": {}, "timestamps": {}}),
            mock.patch.object(app, "get_ha_states", return_value={}),
            mock.patch.object(app, "ha_telemetry_context", return_value={}),
            mock.patch.object(app, "search_local_docs", return_value=[]),
            mock.patch.object(app, "last_trip_window", return_value=None),
            mock.patch.object(app, "current_ais_context", return_value={"targets": [], "target_count": 0}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def influx(self, flux):
        self.flux = flux
        if isinstance(self.run_rows, Exception):
            raise self.run_rows
        return self.run_rows

    def add(self, **fields):
        return app.session_store.save_maintenance({"title": "Port engine oil change", "engine": "port", "due_hours": 1250, **fields})

    def ask(self, message=QUESTION):
        context = app.collect_context(message)
        return context, app.generate_answer(message, context)


class MaintenanceAnswerTests(Sources):
    def test_next_engine_maintenance_routes_to_the_schedule(self):
        kind = app.classify_question(QUESTION)
        self.assertTrue(kind["maintenance_schedule"])
        self.assertNotIn("service", kind["concepts"])
        self.assertIsNone(app.answer_from_health_state(QUESTION, {"question_type": kind}))
        for message in ("is an oil change due?", "when is the next service due?", "how many hours until service?"):
            with self.subTest(message=message):
                self.assertTrue(app.classify_question(message)["maintenance_schedule"])

    def test_stack_service_questions_route_as_before(self):
        for message in ("are any stack services down?", "is the signalk service running", "is the Signal K service status ok",
                        "are any services down", "was there a service outage for maintenance"):
            with self.subTest(message=message):
                kind = app.classify_question(message)
                self.assertFalse(kind["maintenance_schedule"])
        self.assertIn("service", app.classify_question("are any stack services down?")["concepts"])
        self.assertNotIn("maintenance_schedule", app.collect_context("is the signalk service running"))

    def test_answer_names_task_hours_and_reading_time(self):
        self.add(notes="private note")
        context, answer = self.ask()
        for part in ("Port engine oil change", "1,250 h", "1,212 h", "38 h remain", "23 Dec 2026", "has run since"):
            self.assertIn(part, answer)
        self.assertNotIn("private note", json.dumps(context["maintenance_schedule"]))
        self.assertIn('r.self == "true"', self.flux)
        evidence = app.answer_experience(context)["evidence"]
        self.assertEqual(1, len(evidence))
        self.assertIn("1,212 h", evidence[0]["detail"])
        self.assertIn("Signal K", evidence[0]["detail"])
        self.assertIsNotNone(evidence[0]["observed_at"])

    def test_engine_off_uses_the_last_value_and_its_time(self):
        self.add()
        app.engine_hours_now()
        self.tree = {"error": "not reachable"}
        self.run_rows = [{"running": "0", "total": "50"}]
        hours = app.engine_hours_now()["port"]
        self.assertEqual(("signalk_cached", 1212, "2026-12-23T14:10:00Z", False),
                         (hours["source"], hours["hours"], hours["read_at"], hours["estimate"]))

    def test_meter_reading_day_is_not_counted_twice(self):
        today = dt.datetime.now(app.LOCAL_TZ).date().isoformat()
        self.flux = None
        self.assertEqual(0, app.engine_run_seconds_since("propulsion.port", today))
        self.assertIsNone(self.flux)
        app.engine_run_seconds_since("propulsion.port", "2026-12-01")
        self.assertRegex(self.flux, r'range\(start: time\(v: "2026-12-02T')

    def test_named_engine_and_job_pick_the_matching_task(self):
        self.add(title="Impeller", engine="port", due_hours=1220)
        self.add(title="Oil change", engine="port", due_hours=1260)
        self.add(title="Oil change", engine="starboard", due_hours=None, due_date="2027-05-01")
        for message, expected in (("when is my next oil change?", "Next: Oil change"),
                                  ("when is the next impeller change due?", "Next: Impeller"),
                                  ("when is starboard engine maintenance due?", "on 1 May 2027"),
                                  ("when is my next engine maintenance?", "Next: Impeller")):
            with self.subTest(message=message):
                self.assertIn(expected, self.ask(message)[1])
        _context, answer = self.ask("when is the starboard impeller due?")
        self.assertTrue(answer.startswith("No open task matches starboard engine impeller."))

    def test_excluded_questions_route_as_before(self):
        for message in ("when was the last maintenance?", "what impeller part number do I need?"):
            with self.subTest(message=message):
                kind = app.classify_question(message)
                self.assertFalse(kind["maintenance_schedule"])
        self.assertIn("service", app.classify_question("when was the last maintenance?")["concepts"])
        for message in ("is an oil change due?", "how many hours until the oil change?"):
            self.assertTrue(app.classify_question(message)["maintenance_schedule"], message)

    def test_weeks_are_not_projected_from_an_outrun_reading(self):
        self.add()
        self.assertNotIn("weeks", self.ask()[1])

    def test_run_time_starts_after_the_reading_minute(self):
        app.engine_run_seconds_since("propulsion.port", "2026-12-23T14:10:00Z")
        self.assertIn("2026-12-23T14:12:00Z", self.flux)

    def test_run_time_is_unknown_without_samples_or_influx(self):
        for rows in ([], RuntimeError("down")):
            with self.subTest(rows=rows):
                self.run_rows = rows
                self.assertIsNone(app.engine_run_seconds_since("propulsion.port", "2026-12-01"))
        self.run_rows = [{"running": "90", "total": "100"}]
        self.assertEqual(5400, app.engine_run_seconds_since("propulsion.port", "2026-12-02"))

    def test_answer_with_no_schedule(self):
        _context, answer = self.ask()
        self.assertEqual("You have no maintenance schedule yet. Add tasks in the Boat Hub.", answer)

    def test_answer_works_with_provider_local(self):
        self.add()
        with mock.patch.object(app, "call_model") as model:
            _context, answer = self.ask()
        model.assert_not_called()
        self.assertIn("38 h remain", answer)

    def test_fresh_reading_gets_a_weekly_projection(self):
        self.add()
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        self.tree = {"propulsion": {"port": {"runTime": {"value": 4363200, "timestamp": now}}}}
        answer = self.ask()[1]
        self.assertIn("about 6 weeks (estimate)", answer)
        self.assertNotIn("has run since", answer)

    def test_how_to_and_past_questions_are_not_answered_with_the_schedule(self):
        self.add()
        for message in ("how do I change the impeller?", "how to do an oil change", "when was my last oil change?"):
            with self.subTest(message=message):
                context = app.collect_context(message)
                self.assertNotIn("maintenance_schedule", context)
                self.assertIsNone(app.answer_from_maintenance(message, context))

    def test_bridge_requests_get_no_schedule(self):
        self.add()
        context = app.collect_context(QUESTION, bridge_coordinates=set())
        self.assertNotIn("maintenance_schedule", context)

    def test_insights_keep_due_status_and_add_hours(self):
        task = self.add(due_hours=1220)
        data = app.experience_insights()
        row = data["maintenance"][0]
        self.assertEqual((task["id"], "soon", 8, "port"), (row["id"], row["due_status"], row["hours_remaining"], row["engine"]))
        self.assertIn("23 Dec 2026", row["hours_read_label"])
        engines = {engine["id"]: engine for engine in data["engines"]}
        self.assertEqual("signalk", engines["port"]["source"])
        self.assertIsNone(engines["starboard"]["hours"])
        self.add(due_hours=1000)
        self.assertEqual(1, app.experience_insights()["maintenance_counts"]["overdue"])

    def test_insights_survive_a_schedule_failure(self):
        self.add()
        with mock.patch.object(app, "maintenance_schedule_now", side_effect=RuntimeError("boom")):
            data = app.experience_insights()
        self.assertEqual("none", data["maintenance"][0]["due_status"])
        self.assertEqual([], data["engines"])


class MeterEndpointTests(Sources):
    def setUp(self):
        super().setUp()
        for patcher in (
            mock.patch.object(app, "setting_value", lambda key, default=None:
                              "example-test-code" if key == "BOAT_CHAT_ACCESS_TOKEN" else default),
            mock.patch.object(app.BoatChatHandler, "log_message", lambda *args: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        app.RATE_LIMIT_REQUESTS.clear()
        self.server = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, body, token="example-test-code"):
        headers = {"Content-Type": "application/json", **({"X-Boat-Chat-Token": token} if token else {})}
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/maintenance/meter",
                                         data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def test_meter_endpoint_needs_the_access_code(self):
        body = {"engine": "port", "hours": 1200, "read_date": "2026-12-01"}
        self.assertEqual(401, self.post(body, token=None))
        self.assertEqual({}, app.session_store.list_engine_meters())
        self.assertEqual(200, self.post(body))
        self.assertEqual(1200, app.session_store.list_engine_meters()["port"]["hours"])
        self.assertEqual(400, self.post({**body, "engine": "bow"}))
        self.assertEqual(400, self.post(["not", "an", "object"]))


if __name__ == "__main__":
    unittest.main()
