#!/usr/bin/env python3
"""Maintenance store migration and due-date / engine-hour maths.  All data is fictional."""
import datetime as dt
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import maintenance
import session_store
import owner_store

TODAY = dt.date(2026, 12, 23)
NOW = dt.datetime(2026, 12, 23, 14, 15, tzinfo=dt.timezone.utc)
ENGINES = [{"id": "port", "label": "Port", "path": "propulsion.port"},
           {"id": "starboard", "label": "Starboard", "path": "propulsion.starboard"}]
NEW = ("interval_hours", "interval_days", "engine", "last_done_date", "last_done_hours", "due_hours")


def reading(hours, read_at="2026-12-23T14:10:00Z"):
    return {"hours": hours, "read_at": read_at}


def hours_for(live=None, cached=None, meters=None, run=None):
    return maintenance.engine_hours(ENGINES, live or {}, cached or {}, meters or {}, lambda engine, since: run, now=NOW)


def task(ident, title, **fields):
    return {"id": ident, "title": title, "completed": False, "due_date": None, "engine": "", **fields}


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"
        self._publish_owner()

    def _publish_owner(self):
        """Create an isolated published owner file, as the main store does."""
        conn = sqlite3.connect(self.path)
        conn.executescript(owner_store.SCHEMA.replace(
            "        interval_hours real,\n        interval_days integer,\n        engine text not null default '',\n        last_done_date text,\n        last_done_hours real,\n        due_hours real\n", ""))
        conn.execute("pragma user_version = 1")
        conn.commit(); conn.close()
        owner_store._write_sidecar(self.path)
        owner_store._checked.clear()

    def old_table(self):
        conn = sqlite3.connect(self.path)
        conn.execute("pragma journal_mode=wal")  # as every released version created it
        conn.execute("insert into maintenance_tasks(title,updated_at) values('Old task',1)")
        conn.commit()
        conn.close()

    def test_migration_is_idempotent_and_survives_a_race(self):
        self.old_table()
        errors = []

        def open_store():
            try:
                session_store.connect(self.path).close()
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=open_store) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        session_store.connect(self.path).close()
        self.assertEqual([], errors)
        row = session_store.list_maintenance(self.path)[0]
        self.assertEqual("Old task", row["title"])
        self.assertTrue(set(NEW).issubset(row))
        self.assertEqual("", row["engine"])

    def test_marked_extension_loss_is_not_silently_recreated(self):
        session_store.connect(self.path).close()
        conn = sqlite3.connect(self.path)
        conn.execute("drop table engine_meters")
        conn.commit(); conn.close()
        owner_store._checked.clear()
        with self.assertRaises(owner_store.OwnerStoreDamaged):
            session_store.connect(self.path)

    def test_a_listed_row_with_nulls_saves_again(self):
        """The Boat Hub posts the whole row back to tick it off; JSON null must not become the text None."""
        session_store.save_maintenance({"title": "Impeller", "engine": "port", "interval_hours": 200, "last_done_hours": 1100}, self.path)
        row = session_store.list_maintenance(self.path)[0]
        saved = session_store.save_maintenance({**row, "completed": True, "due_status": "soon"}, self.path)
        self.assertTrue(saved["completed"])
        self.assertIsNone(saved["due_date"])
        self.assertEqual(200, saved["interval_hours"])

    def test_old_payload_keeps_new_fields(self):
        saved = session_store.save_maintenance(
            {"title": "Oil", "engine": "port", "due_hours": 1250, "interval_days": 365, "notes": "keep me"}, self.path)
        again = session_store.save_maintenance({"id": saved["id"], "title": "Oil change", "due_date": ""}, self.path)
        self.assertEqual(("port", 1250, 365, "keep me"), (again["engine"], again["due_hours"], again["interval_days"], again["notes"]))
        cleared = session_store.save_maintenance({"id": saved["id"], "due_hours": "", "interval_days": None, "engine": ""}, self.path)
        self.assertEqual((None, None, "", "Oil change"), (cleared["due_hours"], cleared["interval_days"], cleared["engine"], cleared["title"]))

    def test_round_trip_and_validation_of_new_fields(self):
        saved = session_store.save_maintenance(
            {"title": "Oil", "engine": "port", "interval_hours": "100", "interval_days": "365",
             "last_done_date": "2026-06-01", "last_done_hours": "1150.5", "due_hours": 1250}, self.path)
        self.assertEqual((100, 365, "2026-06-01", 1150.5, 1250), tuple(saved[key] for key in
                         ("interval_hours", "interval_days", "last_done_date", "last_done_hours", "due_hours")))
        for bad in ({"interval_hours": -1}, {"due_hours": 1000001}, {"due_hours": "nan"}, {"last_done_hours": True},
                    {"interval_days": 0}, {"interval_days": 36501}, {"interval_days": 1.5}, {"engine": "../x"},
                    {"engine": "e" * 33}, {"last_done_date": "2026-02-30"}, {"due_date": "soon"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                session_store.save_maintenance({"title": "x", **bad}, self.path)

    def test_engine_meter_round_trip(self):
        self.assertEqual({}, session_store.list_engine_meters(self.path))
        session_store.save_engine_meter({"engine": "port", "hours": "1200", "read_date": "2026-12-01"}, self.path)
        session_store.save_engine_meter({"engine": "port", "hours": 1210, "read_date": "2026-12-10"}, self.path)
        self.assertEqual({"port": {"hours": 1210.0, "read_date": "2026-12-10"}}, session_store.list_engine_meters(self.path))
        for bad in ({"engine": "", "hours": 1, "read_date": "2026-12-01"}, {"engine": "port", "hours": "", "read_date": "2026-12-01"},
                    {"engine": "port", "hours": 1, "read_date": ""}, {"engine": "port", "hours": 1, "read_date": "2999-01-01"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                session_store.save_engine_meter(bad, self.path)

    def test_engine_hours_source_order(self):
        meters = {"port": {"hours": 1000.0, "read_date": "2026-12-01"}}
        live = hours_for(live={"port": reading(4363200 / 3600)}, cached={"port": reading(1.0)}, meters=meters)["port"]
        self.assertEqual((1212, "signalk", False), (live["hours"], live["source"], live["estimate"]))
        cached = hours_for(cached={"port": reading(1212.0, "2026-12-20T10:00:00Z")}, meters=meters, run=3600.0)["port"]
        self.assertEqual(("signalk_cached", "2026-12-20T10:00:00Z", True, False),
                         (cached["source"], cached["read_at"], cached["ran_since"], cached["estimate"]))
        metered = hours_for(meters=meters, run=12 * 3600.0)["port"]
        self.assertEqual((1012, "meter", True, "2026-12-01"), (metered["hours"], metered["source"], metered["estimate"], metered["read_at"]))
        for unknown in (None, 0.0):
            with self.subTest(run=unknown):
                as_read = hours_for(meters=meters, run=unknown)["port"]
                self.assertEqual((1000, False), (as_read["hours"], as_read["estimate"]))
        none = hours_for()["starboard"]
        self.assertEqual((None, None, None), (none["hours"], none["source"], none["read_at"]))

    def test_newer_meter_beats_an_older_cached_reading(self):
        result = hours_for(cached={"port": reading(1212.0, "2026-11-01T10:00:00Z")},
                           meters={"port": {"hours": 1230.0, "read_date": "2026-12-01"}})["port"]
        self.assertEqual(("meter", 1230), (result["source"], result["hours"]))

    def test_newer_meter_beats_an_old_live_value_but_not_a_fresh_one(self):
        meters = {"port": {"hours": 1230.0, "read_date": "2026-12-20"}}
        old = hours_for(live={"port": reading(1212.0, "2026-11-01T10:00:00Z")}, meters=meters)["port"]
        self.assertEqual(("meter", 1230), (old["source"], old["hours"]))
        fresh = hours_for(live={"port": reading(1240.0, NOW.isoformat())}, meters=meters)["port"]
        self.assertEqual("signalk", fresh["source"])

    def test_due_at_hours_and_remaining(self):
        tasks = [task(1, "Port engine oil change", engine="port", due_hours=1250)]
        sched = maintenance.schedule(tasks, hours_for(live={"port": reading(1212.0)}), TODAY, {"port": 6.0})
        first = sched["next"]
        self.assertEqual((1250, 38, "scheduled"), (first["due_at_hours"], first["hours_remaining"], first["due_status"]))
        text = maintenance.describe_next(sched)
        for part in ("Port engine oil change", "1,250 h", "1,212 h", "38 h remain", "about 6 weeks (estimate)", "23 Dec 2026"):
            self.assertIn(part, text)
        interval = maintenance.schedule([task(2, "Oil", engine="port", last_done_hours=1150, interval_hours=100)],
                                        hours_for(live={"port": reading(1212.0)}), TODAY, {})
        self.assertEqual(1250, interval["next"]["due_at_hours"])

    def test_date_and_hours_tasks_rank_together(self):
        hours = hours_for(live={"port": reading(1212.0), "starboard": reading(1200.0)})
        tasks = [task(1, "Far date", due_date="2027-10-01"), task(2, "Two hours left", engine="port", due_hours=1214),
                 task(3, "Overdue", last_done_date="2025-01-01", interval_days=365),
                 task(4, "Later hours", engine="starboard", due_hours=2000),
                 task(5, "Done", due_date="2000-01-01", completed=True)]
        ranked = maintenance.schedule(tasks, hours, TODAY, {})["tasks"]
        self.assertEqual(["Overdue", "Two hours left", "Far date", "Later hours"], [item["title"] for item in ranked])
        both = maintenance.schedule([task(6, "Both", engine="port", due_hours=1312, due_date="2027-10-01"),
                                     task(7, "Date", due_date="2027-03-01")], hours, TODAY, {"port": 100.0})
        self.assertEqual("Both", both["next"]["title"])

    def test_task_without_starting_point_is_listed_not_ranked(self):
        tasks = [task(1, "Interval only", engine="port", interval_hours=100), task(2, "Which engine", due_hours=1300),
                 task(3, "No reading", engine="starboard", due_hours=1300)]
        sched = maintenance.schedule(tasks, hours_for(live={"port": reading(1212.0)}), TODAY, {})
        self.assertIsNone(sched["next"])
        self.assertTrue(sched["has_schedule"])
        self.assertEqual(3, len(sched["unranked"]))
        text = maintenance.describe_next(sched)
        self.assertIn("Interval only", text)
        self.assertIn("no engine-hour reading for Starboard engine", text)

    def test_old_reading_and_estimate_are_labelled(self):
        tasks = [task(1, "Oil", engine="port", due_hours=1250)]
        ran = maintenance.describe_next(maintenance.schedule(
            tasks, hours_for(cached={"port": reading(1212.0, "2026-12-01T10:00:00Z")}, run=3600.0), TODAY, {}))
        self.assertIn("run since", ran)
        self.assertIn("1 Dec 2026", ran)
        estimate = maintenance.describe_next(maintenance.schedule(
            tasks, hours_for(meters={"port": {"hours": 1200.0, "read_date": "2026-12-01"}}, run=12 * 3600.0), TODAY, {}))
        self.assertIn("estimate", estimate)
        self.assertIn("1,200 h", estimate)
        untimed = maintenance.describe_next(maintenance.schedule(tasks, hours_for(live={"port": reading(1212.0, None)}), TODAY, {}))
        self.assertIn("time not reported", untimed)

    def test_no_schedule_sentence(self):
        sched = maintenance.schedule([task(1, "Done", completed=True)], hours_for(), TODAY, {})
        self.assertFalse(sched["has_schedule"])
        self.assertEqual("You have no maintenance schedule yet. Add tasks in the Boat Hub.", maintenance.describe_next(sched))
        self.assertTrue(maintenance.describe_next(sched, fictional=True).startswith("You have no"))


if __name__ == "__main__":
    unittest.main()
