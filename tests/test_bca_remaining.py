import datetime as dt
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import display_units
import memory_index
import query_planner
import session_store
sys.path.insert(0, str(ROOT / "tests"))
import owner_fixtures
import status_model
import telemetry_cache
import telemetry_indexer


class PlannerWindowTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(query_planner, "LOCAL_TZ", ZoneInfo("America/New_York"))
        patcher.start(); self.addCleanup(patcher.stop)

    def hours(self, window):
        utc = dt.timezone.utc
        return (window["stop"].astimezone(utc) - window["start"].astimezone(utc)).total_seconds() / 3600

    def test_morning_ends_at_noon_once_it_is_afternoon(self):
        now = dt.datetime(2026, 6, 10, 15, 0, tzinfo=ZoneInfo("America/New_York"))
        self.assertEqual(12, query_planner.resolve_time_window("how hot this morning", now)["stop"].hour)
        early = dt.datetime(2026, 6, 10, 9, 0, tzinfo=ZoneInfo("America/New_York"))
        self.assertEqual(early, query_planner.resolve_time_window("how hot this morning", early)["stop"])

    def test_hour_offsets_are_elapsed_hours_across_dst(self):
        now = dt.datetime(2026, 3, 8, 12, 0, tzinfo=ZoneInfo("America/New_York"))  # after spring-forward
        window = query_planner.resolve_time_window("last 24 hours", now)
        self.assertEqual("2026-03-07T16:00:00Z", window["start_utc"])
        self.assertEqual(24, self.hours(window))

    def test_short_and_long_days_are_23_and_25_hours(self):
        spring = query_planner.resolve_time_window("yesterday", dt.datetime(2026, 3, 9, 10, 0, tzinfo=ZoneInfo("America/New_York")))
        fall = query_planner.resolve_time_window("yesterday", dt.datetime(2026, 11, 2, 10, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertEqual((23, 25), (self.hours(spring), self.hours(fall)))

    def test_huge_amounts_are_clamped(self):
        now = dt.datetime(2026, 6, 10, 15, 0, tzinfo=ZoneInfo("America/New_York"))
        for text in ("last 99999999999999999999 days", "past 99999999 hours", "last 999999 years"):
            self.assertIsNotNone(query_planner.resolve_time_window(text, now))

    def test_two_period_question_is_windowed_per_period(self):
        now = dt.datetime(2026, 6, 10, 15, 0, tzinfo=ZoneInfo("America/New_York"))
        plan = query_planner.build_query_plan("fuel burn today vs yesterday", now)
        self.assertEqual(["today", "yesterday"], [w["label"] for w in plan["windows"]])
        self.assertEqual(dt.date(2026, 6, 9), plan["window"]["start"].date())  # spans both
        self.assertEqual([], query_planner.build_query_plan("fuel burn yesterday", now)["windows"])

    def test_invalid_timezone_falls_back_to_utc(self):
        spec = importlib.util.spec_from_file_location("qp_bad_tz", ROOT / "boat-chat/query_planner.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {"BOAT_TIMEZONE": "Not/AZone"}), mock.patch("sys.stderr"):
            spec.loader.exec_module(module)
        self.assertEqual("UTC", module.LOCAL_TZ.key)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = owner_fixtures.publish(Path(self.tmp.name) / "chat.sqlite")

    def test_damaged_cache_is_quarantined_and_recreated(self):
        cache = Path(self.tmp.name) / "cache.sqlite"
        cache.write_bytes(b"this is not a sqlite database" * 100)
        memory_index.connect(cache).close()
        self.assertEqual(1, len(list(Path(self.tmp.name).glob("cache.sqlite.corrupt-*"))))

    def test_damaged_owner_file_is_refused_and_left_alone(self):
        damaged = b"this is not a sqlite database" * 100
        self.path.write_bytes(damaged)
        with self.assertRaises(session_store.OwnerStoreDamaged):
            session_store.append_exchange("web:a", "q", "a", {}, self.path)
        self.assertEqual(damaged, self.path.read_bytes())
        self.assertEqual([], list(Path(self.tmp.name).glob("*.corrupt-*")))

    def test_locked_database_is_not_quarantined(self):
        session_store.status(self.path)
        with mock.patch.object(memory_index, "_open", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                memory_index.connect(self.path)
        self.assertEqual([], list(Path(self.tmp.name).glob("*.corrupt-*")))

    def test_write_failure_raises_store_error_which_is_a_sqlite_error(self):
        with mock.patch.object(session_store.owner_store, "connect", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(session_store.StoreError) as ctx:
                session_store.record_request("r", "web:a", "h", {}, {}, 1, "ok", self.path)
        self.assertIsInstance(ctx.exception, sqlite3.Error)

    def test_unknown_maintenance_task_is_value_error(self):
        with self.assertRaises(ValueError):
            session_store.save_maintenance({"id": 99, "title": "x"}, self.path)

    def test_prune_removes_old_chat_rows_but_not_maintenance(self):
        session_store.append_exchange("web:a", "q", "a", {}, self.path)
        session_store.record_request("r1", "web:a", "h", {}, {}, 1, "ok", self.path)
        session_store.record_feedback("r1", "web:a", "helpful", "", self.path)
        session_store.save_maintenance({"title": "oil"}, self.path)
        self.assertEqual({"chat_sessions": 0, "chat_requests": 0, "chat_feedback": 0}, session_store.prune(180, self.path))
        removed = session_store.prune(180, self.path, now=time.time() + 181 * 86400)
        self.assertEqual({"chat_sessions": 1, "chat_requests": 1, "chat_feedback": 1}, removed)
        self.assertEqual(1, len(session_store.list_maintenance(self.path)))

    def test_search_runs_no_ddl(self):
        cache = Path(self.tmp.name) / "cache.sqlite"
        sqlite3.connect(cache).close()
        self.assertEqual([], memory_index.search("battery", path=cache))
        conn = sqlite3.connect(cache)
        self.assertEqual([], conn.execute("select name from sqlite_master").fetchall())
        conn.close()

    def test_source_hash_does_not_flip_when_the_embedding_model_fails(self):
        with mock.patch.dict(os.environ, {"BOAT_CHAT_EMBEDDING_MODEL": "some-model"}):
            before = memory_index.source_hash([])
            with mock.patch.dict(memory_index._SEMANTIC_MODEL, {"failed": True}):
                self.assertEqual(before, memory_index.source_hash([]))

    def test_future_cache_stamp_is_not_fresh(self):
        db = Path(self.tmp.name) / "cache.sqlite"
        with mock.patch.object(telemetry_cache.time, "time", return_value=time.time() + 3600):
            telemetry_cache.put_summary("c", "k", {"v": 1}, source="t", path=db)
        self.assertIsNone(telemetry_cache.get_summary("c", "k", max_age_seconds=600, path=db))
        self.assertTrue(telemetry_cache.get_summary("c", "k", path=db)["cache"]["future_timestamp"])


class DockRadiusTests(unittest.TestCase):
    def test_stale_dock_radius_helper_is_still_used(self):
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
        new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ha = {"binary_sensor.shore_power_connected": {"state": "off", "last_reported": new},
              "sensor.distance_from_dock": {"state": "500", "last_reported": new, "attributes": {"unit_of_measurement": "ft"}},
              "input_number.dock_radius": {"state": "100", "last_reported": old, "attributes": {"unit_of_measurement": "ft"}}}
        runtime = {"profile": {"engines": [], "battery_banks": [{"id": "h", "path": "electrical.batteries.h", "role": "house"}], "fuel_tanks": [], "primary_battery_bank": "h"}, "fingerprint": "A" * 16, "legacy": False}
        with mock.patch.object(telemetry_cache, "put_power_observation") as put, mock.patch.object(telemetry_cache, "prune_power_observations"), mock.patch.object(telemetry_cache, "put_summary"), mock.patch.object(telemetry_cache, "prune_category"), mock.patch.object(telemetry_cache, "power_tracking_summary", return_value={}):
            telemetry_indexer.refresh_solar_inference({"values": {}, "timestamps": {}}, ha, runtime=runtime)
        self.assertEqual(100.0, put.call_args.kwargs["dock_radius_ft"])
        self.assertEqual(500.0, put.call_args.kwargs["distance_from_dock_ft"])


class UnitTests(unittest.TestCase):
    def test_convert_rejects_unknown_pairs(self):
        with self.assertRaises(ValueError):
            display_units.convert(1.0, "furlong", "psi")
        self.assertAlmostEqual(display_units.convert(1.0, "bar", "psi"), 14.5038, places=3)
        self.assertEqual(5.0, display_units.convert(5.0, "psi", "psi"))

    def test_unknown_source_unit_pair_is_left_unconverted(self):
        self.assertAlmostEqual(display_units.display_value("environment.outside.pressure", 1.0, "metric", "bar"), 1000.0)

    def test_fallback_labels_do_not_misreport(self):
        self.assertEqual("psi", display_units.unit_for_measurement("propulsion.port.coolantPressure", "us_customary"))
        self.assertAlmostEqual(10.0, display_units.display_value("propulsion.port.coolantPressure", 10.0, "us_customary"))
        self.assertNotEqual("%", display_units.unit_for_measurement("tanks.fuel.0.capacity", "us_customary"))
        self.assertNotIn(display_units.unit_for_measurement("navigation.courseGreatCircle.nextPoint.distance", "us_customary"), {"ft", "m"})
        self.assertNotEqual("A", display_units.unit_for_measurement("environment.current.drift", "us_customary"))

    def test_slightly_over_full_tank_is_not_unavailable(self):
        profile = {"engines": [], "battery_banks": [], "fuel_tanks": [{"id": "f", "path": "tanks.fuel.0", "label": "Fuel"}]}
        for level, expect in ((102.0, "100 % (sensor reads 102 %)"), (150.0, "100 % (sensor reads 150 %)"), (80.0, "80 %")):
            cached = {"cache": {"age_seconds": 1}, "current_telemetry": {"values": {"tanks.fuel.0.currentLevel": level}}}
            card = next(c for c in status_model.normalize(cached, profile)["cards"] if c["id"] == "fuel")
            self.assertIn(expect, card["value"])


if __name__ == "__main__":
    unittest.main()
