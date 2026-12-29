"""Boat Chat never reports more than it read; the history indexer keeps what it finished. Fictional data."""
import datetime as dt
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import app
import status_model
import telemetry_cache
import telemetry_indexer

PROFILE = {"engines": [], "battery_banks": [], "fuel_tanks": [], "primary_battery_bank": None}
RUNTIME = {"profile": PROFILE, "fingerprint": "f" * 64, "diagnostic": None, "legacy": False}
BILGE = "binary_sensor.sample_bilge"
HA = {"sensor.boat_health_summary": {"state": "ok"}, "sensor.boat_watch_summary": {"state": "clear"},
      "sensor.engine_alarm_status": {"state": "all clear"}, "sensor.weather_risk_level": {"state": "low"},
      "binary_sensor.boat_ok": {"state": "on"}, "binary_sensor.shore_power_connected": {"state": "on"},
      "input_select.boat_watch_mode": {"state": "dock"}, "input_boolean.underway_mode": {"state": "off"}}
NO_JOBS = {"available": True, "overdue": 0}


def snapshot(notifications=None, bilge="off", age=5, **extra):
    telemetry = {"values": {}, "timestamps": {},
                 "active_notifications": {} if notifications is None else notifications}
    return {"cache": {"age_seconds": age}, "ha_states": {**HA, BILGE: {"state": bilge}}, "bilge_entity": BILGE,
            "current_telemetry": telemetry, **extra}


def alarm(state):
    return {"notifications.propulsion.port.oilPressure": {"state": state, "message": "Sample low oil pressure"}}


class StatusTruthTests(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(app.profile_runtime, "current", return_value=RUNTIME),
                        mock.patch.object(app, "maintenance_state", return_value=NO_JOBS, create=True),
                        mock.patch.object(app, "setting_value", side_effect=lambda key, default="": default),
                        mock.patch.object(app.telemetry_cache, "status_history", return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def context(self, message, **kwargs):
        return {**snapshot(**kwargs), "question_type": app.classify_question(message),
                "now_utc": dt.datetime.now(dt.timezone.utc).isoformat()}

    def test_all_quiet_is_clear_and_counts_what_reports(self):
        result = status_model.normalize(snapshot(), PROFILE)
        self.assertEqual("No reported issues", result["condition"])
        self.assertTrue(result["all_clear"])
        self.assertEqual(5, result["reporting_count"])  # 4 Home Assistant checks and charging; not watch mode

    def test_watch_mode_is_not_a_check_and_stale_data_reports_nothing(self):
        mode_only = {"cache": {"age_seconds": 5}, "ha_states": {"input_select.boat_watch_mode": {"state": "dock"}},
                     "current_telemetry": {"values": {}, "active_notifications": {}}}
        result = status_model.normalize(mode_only, PROFILE)
        self.assertEqual(0, result["reporting_count"])
        self.assertFalse(result["all_clear"])
        stale = status_model.normalize(snapshot(age=3600, notifications=alarm("alarm")), PROFILE)
        self.assertEqual(0, stale["reporting_count"])
        self.assertEqual("Needs attention", stale["condition"])
        self.assertIn("at the last update", stale["attention"][0]["reason"])

    def test_alarm_notifications_and_bilge_need_attention_everywhere(self):
        cases = [{"notifications": alarm(state)} for state in ("alert", "warn", "alarm", "emergency")] + [{"bilge": "on"}]
        for case in cases:
            with self.subTest(case=case):
                result = status_model.normalize(snapshot(**case), PROFILE)
                self.assertEqual("Needs attention", result["condition"])
                self.assertFalse(result["all_clear"])
                severity = "notice" if case.get("notifications") == alarm("alert") else "warning"
                self.assertEqual(severity == "warning", result["cards"][0]["tone"] == "warning")
                self.assertIn(severity, [a["severity"] for a in result["alerts"]])  # Trips & jobs rows
                answer = app.answer_from_health_state("Is the boat OK?", self.context("Is the boat OK?", **case))
                self.assertTrue(answer.startswith("Needs attention."), answer)
                briefing = app.answer_from_briefing("Give me a briefing", self.context("Give me a briefing", **case))
                self.assertTrue(briefing.startswith("Boat briefing: Needs attention."), briefing)
                bridge = app._bridge_status(self.context("Is the boat OK?", **case))
                self.assertTrue(bridge.startswith("Needs attention."), bridge)
                self.assertNotRegex(bridge, r"(?i)oil|signal k alarm|bilge")

    def test_boat_hub_and_status_endpoint_show_the_alarm(self):
        cached = snapshot(notifications=alarm("emergency"), profile_fingerprint=RUNTIME["fingerprint"])
        with mock.patch.object(app.telemetry_cache, "get_summary", return_value=cached), \
                mock.patch.object(app, "last_trip_window", return_value=None), \
                mock.patch.object(app.session_store, "list_maintenance", return_value=[]), \
                mock.patch.object(app, "home_assistant_status", return_value=None):
            hub = app.experience_insights()
            status = app.experience_status()
        self.assertEqual(1, hub["alert_count"])
        self.assertEqual("Signal K alarm", status["attention"][0]["label"])
        self.assertEqual("warning", status["attention"][0]["severity"])

    def test_unread_sources_are_unknown_never_clear(self):
        unread = snapshot()
        unread["current_telemetry"] = {"values": {}, "signalk_error": "timed out", "active_notifications": {}}
        missing = snapshot()
        del missing["current_telemetry"]
        for name, cached in (("error", unread), ("missing", missing), ("bilge", snapshot(bilge="unavailable"))):
            with self.subTest(name=name):
                result = status_model.normalize(cached, PROFILE)
                self.assertEqual("Status incomplete", result["condition"])
                self.assertFalse(result["all_clear"])

    def test_stale_data_and_zero_checks_are_never_clear(self):
        self.assertFalse(status_model.normalize(snapshot(age=3600), PROFILE)["all_clear"])
        nothing = {"cache": {"age_seconds": 5}, "ha_states": {},
                   "current_telemetry": {"values": {}, "active_notifications": {}},
                   "source_availability": {"home_assistant_configured": False}}
        result = status_model.normalize(nothing, PROFILE)
        self.assertEqual(0, result["reporting_count"])
        self.assertFalse(result["all_clear"])
        self.assertNotEqual("No reported issues", result["condition"])

    def test_overdue_job_is_a_lower_severity_item_and_store_failure_is_unknown(self):
        result = status_model.normalize(snapshot(maintenance={"available": True, "overdue": 1},
                                                 notifications=alarm("alarm")), PROFILE)
        self.assertEqual(["warning", "notice"], [a["severity"] for a in result["attention"]])
        self.assertEqual("1 job is overdue", result["attention"][1]["reason"])
        only = status_model.normalize(snapshot(maintenance={"available": True, "overdue": 2}), PROFILE)
        self.assertEqual(("Needs attention", 0, 1, False),
                         (only["condition"], only["warning_count"], only["notice_count"], only["all_clear"]))
        broken = status_model.normalize(snapshot(maintenance={"available": False}), PROFILE)
        self.assertEqual("Status incomplete", broken["condition"])

    def test_maintenance_state_reports_an_unavailable_owner_store(self):
        mock.patch.stopall()
        with mock.patch.object(app.session_store, "list_maintenance",
                               side_effect=app.session_store.StoreError("sample")):
            self.assertEqual({"available": False}, app.maintenance_state())
        tasks = [{"due_date": "2000-01-01", "completed": False}, {"due_date": "2000-01-01", "completed": True}]
        with mock.patch.object(app.session_store, "list_maintenance", return_value=tasks):
            self.assertEqual({"available": True, "overdue": 1}, app.maintenance_state())

    def test_ais_ages_include_the_age_of_the_snapshot(self):
        target = {"id": "sample", "distance_nm": 0.4, "position_age_minutes": 0.5, "position_stale": False}
        cached = snapshot(age=6 * 3600, profile_fingerprint=RUNTIME["fingerprint"],
                          ais={"targets": [target], "target_count": 1})
        with mock.patch.object(app.telemetry_cache, "get_summary", return_value=cached), \
                mock.patch.object(app, "last_trip_window", return_value=None), \
                mock.patch.object(app.session_store, "list_maintenance", return_value=[]):
            shown = app.experience_insights()["ais"]["targets"][0]
        self.assertEqual(360.5, shown["position_age_minutes"])
        self.assertTrue(shown["position_stale"])
        self.assertEqual(0.5, target["position_age_minutes"])  # the cached snapshot is not changed

    def test_ais_from_a_snapshot_dated_ahead_has_no_age_and_is_old(self):
        target = {"id": "sample", "distance_nm": 0.4, "position_age_minutes": 0.5, "position_stale": False}
        cached = snapshot(age=0, profile_fingerprint=RUNTIME["fingerprint"],
                          ais={"targets": [target], "target_count": 1})
        cached["cache"]["future_timestamp"] = True
        shown = self.insights(cached)["ais"]["targets"][0]
        self.assertNotIn("position_age_minutes", shown)
        self.assertTrue(shown["position_stale"])

    def insights(self, cached):
        with mock.patch.object(app.telemetry_cache, "get_summary", return_value=cached), \
                mock.patch.object(app, "last_trip_window", return_value=None), \
                mock.patch.object(app.session_store, "list_maintenance", return_value=[]):
            return app.experience_insights()

    def positioned(self, latitude_age, longitude_age):
        now = dt.datetime.now(dt.timezone.utc)
        cached = snapshot(profile_fingerprint=RUNTIME["fingerprint"], ais={"targets": []})
        for axis, age in (("latitude", latitude_age), ("longitude", longitude_age)):
            path = f"navigation.position.{axis}"
            cached["current_telemetry"]["values"][path] = 1.5
            if age is not None:
                stamp = age if isinstance(age, str) else (now - dt.timedelta(seconds=age)).isoformat()
                cached["current_telemetry"]["timestamps"][path] = stamp
        return cached

    def test_own_position_age_is_the_older_fix_and_unknown_is_old(self):
        cases = {"fresh": ((30, 190), 190, False), "old": ((2400, 30), 2400, True),
                 "no latitude time": ((None, 30), None, True), "no longitude time": ((30, None), None, True),
                 "unreadable": ((30, "soon"), None, True), "slightly ahead": ((-20, -20), 0, False),
                 "future": ((-3600, 30), None, True)}
        for name, (ages, expected, stale) in cases.items():
            with self.subTest(name=name):
                position = self.insights(self.positioned(*ages))["position"]
                self.assertEqual(stale, position["stale"])
                if expected is None:
                    self.assertIsNone(position["age_seconds"])
                else:
                    self.assertAlmostEqual(expected, position["age_seconds"], delta=5)

    def test_a_cached_snapshot_does_not_make_the_position_newer(self):
        cached = self.positioned(2400, 2400)  # saved 5 s ago, holding an older fix
        cached["current_telemetry"]["observed_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        before = repr(cached)
        position = self.insights(cached)["position"]
        self.assertAlmostEqual(2400, position["age_seconds"], delta=5)
        self.assertTrue(position["stale"])
        self.assertEqual(before, repr(cached))

    def test_a_signal_k_position_object_is_shown_with_its_age(self):
        stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=190)).isoformat()
        signalk = {"navigation": {"position": {"value": {"latitude": 1.5, "longitude": 2.5}, "timestamp": stamp}}}
        with mock.patch.object(app, "get_signalk_self", return_value=signalk):
            telemetry = app.current_telemetry_snapshot("position latitude longitude")
        self.assertNotIn("age_seconds", telemetry["values"]["navigation.position"])
        cached = snapshot(profile_fingerprint=RUNTIME["fingerprint"], ais={"targets": []})
        cached["current_telemetry"] = telemetry
        position = self.insights(cached)["position"]
        self.assertEqual("1.50000, 2.50000", position["label"])
        self.assertAlmostEqual(190, position["age_seconds"], delta=5)
        self.assertFalse(position["stale"])


def rows(*states):
    return [{"state": state, "last_changed": f"2026-03-{day:02d}T10:00:00+00:00"}
            for day, state in enumerate(states, 1)]


class ShorePowerTests(unittest.TestCase):
    def ask(self, question, history):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(app.memory_index, "db_path", return_value=Path(directory) / "memory.sqlite"), \
                mock.patch.object(app, "get_ha_states", return_value={
                    "binary_sensor.shore_power_connected": {"state": "on", "last_changed": "2026-03-09T10:00:00+00:00"}}), \
                mock.patch.object(app, "ha_state_history", return_value=history):
            summary = app.shore_power_history_summary(question, use_cache=False)
            answer = app.answer_from_shore_power_history(
                {"question_type": {"shore_power_history": True}, "shore_power_history": summary})
        return summary, answer

    def test_whole_words_choose_the_direction(self):
        for question, target in (("When did shore power disconnect?", "off"),
                                 ("How often does shore power disconnects happen", "off"),
                                 ("When was shore power lost?", "off"),
                                 ("When did shore power reconnect?", "on"),
                                 ("When did shore power turn on?", "on"),
                                 ("What is the shore power condition?", None)):
            with self.subTest(question=question):
                self.assertEqual(target, self.ask(question, rows("on"))[0]["target_state"])

    def test_only_real_changes_are_reported(self):
        history = rows("off", "on", "unavailable", "on", "unknown", "on")
        self.assertIn("2026-03-02", self.ask("When did shore power turn on?", history)[0]
                      ["latest_matching_change"]["last_changed_utc"])
        for quiet in (rows("on"), rows("on", "unavailable", "on")):
            for question in ("When did shore power turn on?", "What is shore power status?"):
                summary, answer = self.ask(question, quiet)
                self.assertIsNone(summary["latest_matching_change"])
                self.assertIn("I did not find a recorded", answer)
                self.assertNotIn("2026-03-09", answer)  # a restart time is not a change

    def test_older_cached_summaries_are_not_reused(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(app.memory_index, "db_path", return_value=Path(directory) / "memory.sqlite"):
            runtime = app.profile_runtime.current()
            telemetry_cache.put_summary("shore_power_history", app.shore_power_cache_key("on", 30, runtime),
                                        {"profile_fingerprint": runtime["fingerprint"], "marker": "old"})
            with mock.patch.object(app, "get_ha_states", return_value={}), \
                    mock.patch.object(app, "ha_state_history", return_value=[]):
                self.assertNotIn("marker", app.shore_power_history_summary("When did shore power turn on?"))


class FuelPeriodTests(unittest.TestCase):
    NOW = dt.datetime(2026, 6, 30, 12, 0, tzinfo=dt.timezone.utc)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(app.memory_index, "db_path", return_value=Path(tmp.name) / "memory.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)

    def summaries(self, first, rpm=20.0):
        row = {"_time": first.isoformat(), "navigation.speedOverGround": 5.0}
        for side in ("port", "starboard"):
            if rpm is not None:
                row[f"propulsion.{side}.revolutions"] = rpm
            row[f"propulsion.{side}.fuel.rate"] = 0.00001
        window = app.resolve_fuel_usage_window("fuel used in the last 30 days", now=self.NOW)
        with mock.patch.object(app, "stream_history_chunks", side_effect=lambda *a: iter([row])), \
                mock.patch.object(app, "query_influx") as extra_query:
            built = (app.fuel_usage_summary(window, use_cache=False),
                     app.fuel_economy_summary(window=window, use_cache=False))
        extra_query.assert_not_called()
        return built

    def answers(self, usage, economy):
        return (app.answer_from_fuel_usage({"question_type": {"fuel_usage": True}, "fuel_usage": usage}),
                app.answer_from_fuel_economy({"question_type": {"fuel_economy": True}, "fuel_economy": economy}))

    def test_late_first_engine_data_is_dated_without_a_claim_about_what_came_before(self):
        note = ("The first engine data in this period is from 2026-06-20. "
                "Before that the engines may have been off or not recorded; do not claim either.")
        usage, economy = self.summaries(self.NOW - dt.timedelta(days=10))
        for summary, answer in zip((usage, economy), self.answers(usage, economy)):
            self.assertEqual("2026-06-20", summary["first_engine_data"])
            self.assertTrue(summary["label"].endswith(" (first engine data in this period: 2026-06-20)"))
            self.assertIn(note, summary["notes"])
            self.assertIn(summary["label"], answer)
            for claim in ("whole period", "complete", "recorded from"):
                self.assertNotIn(claim, answer)

    def test_first_engine_data_within_a_day_of_the_start_is_not_mentioned(self):
        for summary in self.summaries(self.NOW - dt.timedelta(days=30) + dt.timedelta(hours=20)):
            self.assertIsNone(summary["first_engine_data"])
            self.assertNotIn("first engine data", summary["label"])
            self.assertFalse([note for note in summary["notes"] if "first engine data" in note])

    def test_no_running_time_is_limited_to_the_recorded_minutes(self):
        usage = self.answers(*self.summaries(self.NOW - dt.timedelta(days=10), rpm=0.0))[0]
        self.assertIn("Engines were not running in any of the 1 minutes of engine data recorded for", usage)
        self.assertIn("(first engine data in this period: 2026-06-20) from 2026-05-31", usage)
        self.assertNotIn(") (", usage)
        usage = self.answers(*self.summaries(self.NOW - dt.timedelta(days=10), rpm=None))[0]
        self.assertIn("No engine RPM was recorded for", usage)
        self.assertNotIn("No engine or fuel data", usage)
        self.assertNotIn(") (", usage)

    def test_a_period_cut_to_365_days_says_so(self):
        for question in ("last 2 years", "last 500 days", "last 60 weeks", "last 13 months", "last 9000 hours"):
            window = app.resolve_fuel_usage_window(question, now=self.NOW)
            self.assertIn("last 365 days", window["label"], question)
            self.assertIn(":cut:", window["cache_key"])
        for question in ("last 1 year", "last 365 days", "last 12 months"):
            self.assertNotIn(":cut:", app.resolve_fuel_usage_window(question, now=self.NOW)["cache_key"])

    def test_last_n_hours_are_elapsed_hours_across_clock_changes(self):
        zone = ZoneInfo("America/New_York")
        for now in (dt.datetime(2027, 3, 14, 12, 0, tzinfo=zone), dt.datetime(2027, 11, 7, 12, 0, tzinfo=zone)):
            for question in ("fuel used in the last 24 hours", "fuel used past 24h"):
                window = app.resolve_fuel_usage_window(question, now=now)
                elapsed = window["stop"].astimezone(dt.timezone.utc) - window["start"].astimezone(dt.timezone.utc)
                self.assertEqual(dt.timedelta(hours=24), elapsed, (now, question))


class Killed(BaseException):
    """Stands for systemd stopping the unit: not an Exception, so no item handler catches it."""


class IndexerOrderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(app.memory_index, "db_path", return_value=Path(tmp.name) / "memory.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)

    def patched(self, economy):
        def stored(category):
            def write(*args, **kwargs):
                telemetry_cache.put_summary(category, f"sample-{time.monotonic_ns()}", {})
                return {}
            return write

        return [mock.patch.object(app, "battery_voltage_summary", side_effect=stored("battery_voltage")),
                mock.patch.object(app, "fuel_usage_summary", side_effect=stored("fuel_usage")),
                mock.patch.object(app, "engine_run_history_summary", return_value={}),
                mock.patch.object(app, "fuel_economy_summary", side_effect=economy),
                mock.patch.object(app, "shore_power_history_summary", return_value={}),
                mock.patch.object(telemetry_indexer, "refresh_latest_context", return_value={}),
                mock.patch.object(telemetry_indexer.memory_index, "ensure", return_value={}),
                mock.patch.object(telemetry_indexer.owner_store, "take_snapshot", return_value={}),
                mock.patch.object(telemetry_indexer.session_store, "prune", return_value={})]

    def test_interrupted_run_keeps_cheap_results_and_leaves_last_run_alone(self):
        def slow(*args, **kwargs):
            if kwargs.get("days") == 365:
                raise Killed
            return {}

        telemetry_cache.put_summary("indexer", "last_run", {"marker": "previous"})
        for patcher in self.patched(slow):
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.assertRaises(Killed):
            telemetry_indexer.refresh_all()
        self.assertEqual("previous", telemetry_cache.get_summary("indexer", "last_run")["marker"])
        categories = {item["category"] for item in telemetry_cache.list_summaries()}
        self.assertLessEqual({"battery_voltage", "fuel_usage"}, categories)
        done = [item["category"] for item in telemetry_cache.get_summary("indexer", "progress")["items"]]
        self.assertEqual(["memory_index", "owner_data", "session_store", "battery_voltage"], done[:4])
        self.assertLess(done.index("latest_context"), done.index("fuel_usage"))
        self.assertIn("engine_run_history", done)

    def test_shore_power_is_read_from_home_assistant_once_per_run(self):
        patchers = [p for p in self.patched(lambda *a, **k: {}) if p.attribute != "shore_power_history_summary"]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        with mock.patch.object(app, "get_ha_states", return_value={}), \
                mock.patch.object(app, "ha_state_history", return_value=[]) as history:
            telemetry_indexer.refresh_all()
        self.assertEqual(1, history.call_count)

    def test_unit_allows_ten_minutes(self):
        unit = (ROOT / "systemd/vesselstack-telemetry-indexer.service.in").read_text()
        self.assertIn("TimeoutStartSec=600s", unit)


class LimitTests(unittest.TestCase):
    def test_new_codes_need_16_characters_and_saved_short_ones_stay(self):
        saved = {"BOAT_CHAT_ACCESS_TOKEN": "short-one", "BOAT_CHAT_SETTINGS_TOKEN": "admin-one"}
        with mock.patch.object(app, "setting_value", side_effect=lambda key, default="": saved.get(key, default)):
            for key in saved:
                with self.assertRaisesRegex(ValueError, "at least 16 characters"):
                    app.validate_settings_update({key: "x" * 15})
                app.validate_settings_update({key: "x" * 16})
                app.validate_settings_update({key: saved[key]})
                app.validate_settings_update({"BOAT_CHAT_SETTINGS_TOKEN": "", "BOAT_CHAT_MODEL": "sample-model"})
            app.validate_settings_update({"BOAT_CHAT_MODEL": "sample-model"})

    def test_oversized_responses_are_refused_without_the_path(self):
        class Response(io.BytesIO):
            def __exit__(self, *args):
                return False

        with mock.patch.object(app, "MAX_JSON_RESPONSE_BYTES", 8), \
                mock.patch.object(app.urllib.request, "urlopen", side_effect=lambda *a, **k: Response(b'"123456789"')):
            with self.assertRaisesRegex(ValueError, "boat.invalid:8123 is larger than") as caught:
                app.http_get_json("http://boat.invalid:8123/api/states/sensor.sample")
        self.assertNotIn("sensor.sample", str(caught.exception))
        with mock.patch.object(app.urllib.request, "urlopen", return_value=Response(b'{"ok": true}')):
            self.assertEqual({"ok": True}, app.http_get_json("http://boat.invalid/x"))
        # The privacy readers set a deadline; the message there names the server too.
        opener = mock.Mock(open=lambda *a, **k: Response(b'"123456789"'))
        deadline = app._HTTP_GET_END.set(app.time.monotonic() + 30)
        self.addCleanup(app._HTTP_GET_END.reset, deadline)
        with mock.patch.object(app, "MAX_JSON_RESPONSE_BYTES", 8), \
                mock.patch.object(app.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "boat.invalid:8123 is larger than") as caught:
                app.http_get_json("http://boat.invalid:8123/api/states/sensor.sample")
        self.assertNotIn("sensor.sample", str(caught.exception))


class BatteryCardTests(unittest.TestCase):
    """A low charge is never hidden, and a reading that never existed is not a missing one."""

    BANKS = {"engines": [], "fuel_tanks": [], "primary_battery_bank": "house", "battery_banks": [
        {"id": "house", "path": "electrical.batteries.house", "label": "House"},
        {"id": "start", "path": "electrical.batteries.start", "label": "Start"}]}
    SOC, VOLTS = "capacity.stateOfCharge", "voltage"

    def status(self, banks, readings, seen=(), primary="house"):
        """readings: {(bank, suffix): (value, age in seconds)}; seen: (bank, suffix) reported before."""
        now = dt.datetime.now(dt.timezone.utc)
        values, stamps = {}, {}
        for (bank, suffix), (value, age) in readings.items():
            path = f"electrical.batteries.{bank}.{suffix}"
            values[path], stamps[path] = value, (now - dt.timedelta(seconds=age)).isoformat()
        cached = {"cache": {"age_seconds": 5}, "ha_states": {}, "source_availability": {"home_assistant_configured": False},
                  "current_telemetry": {"values": values, "timestamps": stamps, "active_notifications": {}},
                  "status_history_seen": {f"battery:electrical.batteries.{b}.{s}": True for b, s in seen}}
        profile = {**self.BANKS, "battery_banks": self.BANKS["battery_banks"][:banks], "primary_battery_bank": primary}
        result = status_model.normalize(cached, profile)
        return result, next(c for c in result["cards"] if c["id"] == "battery")

    def test_battery_table(self):
        charges = ("low", "normal", "stale", "stale_seen", "missing", "never")
        for banks in (1, 2):
            for charge in charges:
                for voltage in ("fresh", "stale", "stale_seen", "never"):
                    with self.subTest(banks=banks, charge=charge, voltage=voltage):
                        readings, seen = {}, []
                        for suffix, kind, value in ((self.SOC, charge, 9 if charge == "low" else 80),
                                                    (self.VOLTS, voltage, 12.4)):
                            if kind in ("low", "normal", "fresh"):
                                readings["house", suffix] = (value, 5)
                            elif kind.startswith("stale"):
                                readings["house", suffix] = (9 if suffix == self.SOC else value, 3600)
                            if kind in ("stale_seen", "missing"):
                                seen.append(("house", suffix))
                        if banks == 2:   # a second bank that has a voltage sensor only
                            readings["start", self.VOLTS] = (12.7, 5)
                        result, card = self.status(banks, readings, seen)
                        has_fresh = charge in ("low", "normal") or voltage == "fresh"
                        gap = any(kind.startswith("stale") or kind == "missing" or (kind == "never" and not has_fresh)
                                  for kind in (charge, voltage))
                        tone = ("warning" if charge == "low" else "unknown" if gap
                                else "neutral" if charge == "never" else "normal")
                        self.assertEqual(tone, card["tone"])
                        self.assertEqual(int(tone in ("warning", "normal")), result["reporting_count"])
                        reasons = [a["reason"] for a in result["attention"]]
                        self.assertEqual({"warning": ["Battery charge is below 20 %"],
                                          "unknown": ["This reading is missing or old. Check the sensor."]}.get(tone, []), reasons)
                        self.assertEqual(tone == "normal", result["all_clear"])
                        self.assertNotIn("Start Not reporting", card["value"])

    def test_low_house_bank_stays_a_warning_beside_a_voltage_only_start_bank(self):
        result, card = self.status(2, {("house", self.SOC): (9, 5), ("house", self.VOLTS): (11.6, 5),
                                       ("start", self.VOLTS): (12.7, 5)})
        self.assertEqual(("warning", "Needs attention"), (card["tone"], result["condition"]))
        self.assertLess(card["source_age_seconds"], 60)   # the sensor that never existed is not in the age

    def test_a_warning_still_says_what_is_not_reporting(self):
        for name, readings, seen in (
                ("bank never seen", {}, []),
                ("seen then gone", {}, [("start", self.VOLTS)]),
                ("old", {("start", self.VOLTS): (12.7, 3600)}, [])):
            with self.subTest(name):
                result, card = self.status(2, {("house", self.SOC): (9, 5), ("house", self.VOLTS): (11.6, 5), **readings}, seen)
                self.assertEqual("warning", card["tone"])
                self.assertIn("9 %", card["value"])
                self.assertIn("Start Not reporting", card["value"])

    def test_primary_without_a_charge_sensor_shows_its_voltage_without_judging_it(self):
        result, card = self.status(1, {("house", self.VOLTS): (11.0, 5)})
        self.assertEqual(("neutral", 0, []), (card["tone"], result["reporting_count"], result["attention"]))
        self.assertIn("11.00 V", card["value"])
        self.assertNotEqual("No reported issues", result["condition"])

    def test_without_a_primary_bank_no_charge_is_judged(self):
        for charge in (80, 9):
            with self.subTest(charge=charge):
                result, card = self.status(1, {("house", self.SOC): (charge, 5), ("house", self.VOLTS): (12.4, 5)},
                                           primary=None)
                self.assertEqual(("neutral", 0, []), (card["tone"], result["reporting_count"], result["attention"]))
                self.assertFalse(result["all_clear"])
                self.assertIn(f"{charge} %", card["value"])

    def test_without_a_primary_bank_a_gap_is_still_unconfirmed(self):
        for name, readings, seen in (
                ("old", {("house", self.SOC): (80, 3600), ("house", self.VOLTS): (12.4, 5)}, []),
                ("seen then gone", {("house", self.VOLTS): (12.4, 5)}, [("house", self.SOC)])):
            with self.subTest(name):
                result, card = self.status(1, readings, seen, primary=None)
                self.assertEqual(("unknown", 0), (card["tone"], result["reporting_count"]))


class ClockBehindTests(unittest.TestCase):
    def test_a_snapshot_from_the_future_is_not_current(self):
        cached = snapshot(age=0)
        cached["cache"]["future_timestamp"] = True
        result = status_model.normalize(cached, PROFILE)
        self.assertIsNone(result["age_seconds"])
        self.assertEqual((False, 0, "Status incomplete", "unavailable"),
                         (result["all_clear"], result["reporting_count"], result["condition"], result["freshness"]))
        reasons = {a["reason"] for a in result["attention"]}
        self.assertEqual({"These readings are dated ahead of the boat computer's clock, so their age is unknown."}, reasons)


class NotificationTests(unittest.TestCase):
    def test_alert_state_is_a_notice_and_never_clear(self):
        result = status_model.normalize(snapshot(notifications=alarm("alert")), PROFILE)
        self.assertEqual(("Needs attention", False, 0, 1),
                         (result["condition"], result["all_clear"], result["warning_count"], result["notice_count"]))
        self.assertEqual("Alert: Sample low oil pressure.", result["attention"][0]["reason"])
        self.assertNotEqual("warning", result["cards"][0]["tone"])

    def test_alert_notice_follows_warnings_and_unknowns(self):
        both = {**alarm("alert"), "notifications.sample": {"state": "alarm", "message": "Sample fire"}}
        result = status_model.normalize(snapshot(notifications=both, bilge="unavailable"), PROFILE)
        self.assertEqual(["warning", "unknown", "notice"], [a["severity"] for a in result["attention"]])
        self.assertEqual(["Alarm: Sample fire"], result["attention"][0]["alarms"])

    def test_a_parent_notification_does_not_hide_its_children(self):
        node = {"notifications": {"mob": {
            "value": None, "timestamp": "t", "$source": "s", "pgn": 1, "sentence": "x", "meta": {"value": 1},
            "values": {"a": {"value": {"state": "alarm"}}},
            "beacon": {"value": {"state": "emergency", "message": "Sample"}}}},
            "tanks": {"value": 1, "child": {"value": 2}}}
        self.assertEqual({"notifications.mob": None, "tanks": 1,
                          "notifications.mob.beacon": {"state": "emergency", "message": "Sample"}},
                         app.flatten_signalk(node))


if __name__ == "__main__":
    unittest.main()
