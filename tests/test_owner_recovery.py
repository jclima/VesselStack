#!/usr/bin/env python3
"""Owner data snapshots, status and recovery. Every database is built here, in a temporary folder."""
import contextlib
import datetime as dt
import http.client
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "tests"))
import owner_store
import session_store
import telemetry_indexer
from owner_fixtures import isolate

CONTROLLER = ROOT / "scripts/vesselstackctl"
NOW = 1_800_000_000  # fictional
HOUR = 3600
DAY = 86400


def quiet(function, *args, **kwargs):
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        return function(*args, **kwargs)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.owner = isolate(self, self.dir)
        self.folder = self.dir / "snapshots"
        owner_store._checked.clear()

    def add(self, *titles):
        for title in titles:
            session_store.save_maintenance({"title": title}, self.owner)

    def take(self, day=0, hours=0):
        return owner_store.take_snapshot(self.owner, now=NOW + day * DAY + hours * HOUR)["taken"]

    def names(self):
        return sorted(item.name for item in self.folder.glob("owner-*.sqlite"))

    def sequences(self):
        return [int(name.split("-")[1]) for name in self.names()]

    def titles(self, path):
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            return [row[0] for row in conn.execute("select title from maintenance_tasks order by id")]

    def damage(self, path=None):
        path = path or self.owner
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        path.write_bytes(b"this is not a database" * 100)
        owner_store._checked.clear()


class SnapshotTests(Base):
    def test_recurrence_and_engine_meter_data_are_snapshotted(self):
        session_store.save_maintenance({"title": "Oil", "engine": "port", "interval_days": 365,
                                        "due_hours": 1250}, self.owner)
        session_store.save_engine_meter({"engine": "port", "hours": 1200, "read_date": dt.date.today().isoformat()}, self.owner)
        name = self.take()
        with contextlib.closing(sqlite3.connect(self.folder / name)) as conn:
            self.assertEqual((365, "port", 1250), conn.execute(
                "select interval_days,engine,due_hours from maintenance_tasks").fetchone())
            self.assertEqual(("port", 1200.0), conn.execute(
                "select engine,hours from engine_meters").fetchone())

    def test_content_matches_while_another_connection_writes(self):
        self.add("before")
        with contextlib.closing(sqlite3.connect(self.owner)) as writer:
            writer.execute("insert into maintenance_tasks(title,updated_at) values('committed',1)")
            writer.commit()
            writer.execute("insert into maintenance_tasks(title,updated_at) values('not committed',1)")
            name = self.take()
            writer.rollback()
        self.assertEqual(["before", "committed"], self.titles(self.folder / name))
        self.assertEqual([name], self.names())
        self.assertFalse(list(self.folder.glob("*-wal")) + list(self.folder.glob("*-journal")))

    def test_every_table_is_copied(self):
        self.add("task")
        session_store.append_exchange("web:1", "question", "answer", {}, self.owner)
        session_store.record_request("r1", "web:1", "h", {}, {}, 1, "answered", self.owner)
        session_store.record_feedback("r1", "web:1", "helpful", "", self.owner)
        name = self.take()
        for table in owner_store.REQUIRED_TABLES:
            query = f"select * from {table} order by rowid"
            with contextlib.closing(sqlite3.connect(self.owner)) as a, \
                    contextlib.closing(sqlite3.connect(self.folder / name)) as b:
                self.assertEqual(a.execute(query).fetchall(), b.execute(query).fetchall(), table)

    def test_permissions(self):
        self.folder.mkdir(mode=0o755)
        name = self.take()
        self.assertEqual(0o700, stat.S_IMODE(self.folder.stat().st_mode))
        self.assertEqual(0o600, stat.S_IMODE((self.folder / name).stat().st_mode))

    def test_one_a_day_and_clock_jumps(self):
        self.assertIsNotNone(self.take())
        self.assertIsNone(self.take(hours=19))
        self.assertIsNone(self.take(hours=-19))
        self.assertIsNotNone(self.take(hours=20))
        self.assertIsNotNone(self.take(day=-400), "a clock that went back must not stop snapshots")
        self.assertIsNotNone(self.take(day=4000))
        self.assertIsNotNone(self.take(day=1))
        self.assertEqual([1, 2, 3, 4, 5], self.sequences())

    def test_keeps_the_newest_seven_by_sequence_not_time(self):
        for number in range(10):
            self.take(day=-number)  # each one dated earlier than the last
        self.assertEqual([4, 5, 6, 7, 8, 9, 10], self.sequences())

    def test_the_one_with_the_most_tasks_is_kept(self):
        self.add("a", "b", "c")
        self.take()
        with contextlib.closing(sqlite3.connect(self.owner)) as conn, conn:
            conn.execute("delete from maintenance_tasks")  # a loss
        for number in range(1, 12):
            self.take(day=number)
        self.assertEqual([1, 6, 7, 8, 9, 10, 11, 12], self.sequences())
        self.assertEqual(3, len(self.titles(self.folder / self.names()[0])))

    def test_an_unreadable_file_is_neither_counted_nor_removed(self):
        for number in range(7):
            self.take(day=number)
        broken = self.folder / self.names()[-1]
        broken.write_bytes(b"x" * 100)
        self.assertEqual("owner-000008", self.take(day=6, hours=1)[:12], "no usable copy that recent")
        self.assertEqual([1, 2, 3, 4, 5, 6, 7, 8], self.sequences())
        self.take(day=8)
        self.assertEqual([2, 3, 4, 5, 6, 7, 8, 9], self.sequences())

    def test_a_damaged_or_missing_source_changes_nothing(self):
        for number in range(8):
            self.take(day=number)
        before = self.names()
        self.damage()
        with self.assertRaises(owner_store.OwnerStoreDamaged):
            self.take(day=20)
        self.owner.unlink()
        with self.assertRaises(owner_store.OwnerStoreDamaged):
            self.take(day=20)
        self.assertEqual(before, self.names())

    def test_a_source_that_fails_quick_check_after_it_was_opened(self):
        self.take()
        owner_store.connect(self.owner).close()  # the per-process check is cached now
        with mock.patch.object(owner_store, "_validate", side_effect=owner_store.OwnerStoreDamaged("failed")):
            with self.assertRaises(owner_store.OwnerStoreDamaged):
                self.take(day=2)
        self.assertEqual(1, len(self.names()))

    def test_low_disk_space(self):
        self.take()
        usage = shutil.disk_usage(self.dir)._replace(free=10)
        with mock.patch.object(owner_store.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(owner_store.StoreError, "free space"):
                self.take(day=2)
        self.assertEqual([1], self.sequences())

    def test_a_failure_at_each_step_leaves_only_complete_snapshots(self):
        self.take()
        real_tasks = owner_store._snapshot_tasks

        def fail_on_temporary(path):
            return None if owner_store.SNAPSHOT_TEMPORARY in path.name else real_tasks(path)

        failures = [mock.patch.object(owner_store, "_snapshot_tasks", side_effect=fail_on_temporary),
                    mock.patch.object(owner_store, "_fsync", side_effect=OSError("fsync")),
                    mock.patch.object(owner_store.os, "rename", side_effect=OSError("rename")),
                    mock.patch.object(owner_store, "connection", side_effect=owner_store.StoreError("open"))]
        for failure in failures:
            with failure, self.assertRaises((OSError, sqlite3.Error)):
                self.take(day=2)
            self.assertEqual([1], self.sequences())
            self.assertFalse(list(self.folder.glob(".snapshot-tmp-*")))

    def test_leftover_temporaries_are_removed_and_other_files_are_not(self):
        self.take()
        (self.folder / ".snapshot-tmp-old").write_bytes(b"x")
        (self.folder / "note.txt").write_text("mine")
        self.take(day=2)
        self.assertFalse((self.folder / ".snapshot-tmp-old").exists())
        self.assertTrue((self.folder / "note.txt").exists())

    def test_the_indexer_records_a_failure_and_carries_on(self):
        results = []
        with mock.patch.object(owner_store, "take_snapshot", side_effect=owner_store.StoreError("no room")):
            telemetry_indexer.refresh_item("owner_data", "snapshot", owner_store.take_snapshot, results)
        telemetry_indexer.refresh_item("next", "item", lambda: {}, results)
        self.assertEqual([False, True], [item["ok"] for item in results])

    def test_refresh_all_takes_one_before_it_prunes(self):
        calls = []

        class Stop(Exception):
            pass

        def record(category, key, function, results):
            calls.append((category, key))
            if category == "session_store":
                raise Stop

        with mock.patch.object(telemetry_indexer, "refresh_item", side_effect=record), \
                mock.patch.object(telemetry_indexer.telemetry_cache, "connect"), self.assertRaises(Stop):
            telemetry_indexer.refresh_all()
        self.assertEqual([("memory_index", "documents"), ("owner_data", "snapshot"), ("session_store", "prune")], calls)


class StatusTests(Base):
    def test_states(self):
        self.assertEqual("ok", owner_store.inspect_state(self.owner))
        with mock.patch.object(owner_store, "SCHEMA_VERSION", 0):
            self.assertEqual("newer_release", owner_store.inspect_state(self.owner))
        with mock.patch.object(owner_store, "_validate", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual("locked", owner_store.inspect_state(self.owner))
        self.damage()
        self.assertEqual("damaged", owner_store.inspect_state(self.owner))
        self.owner.unlink()
        self.assertEqual("missing", owner_store.inspect_state(self.owner))
        self.assertEqual("not_imported", owner_store.inspect_state(self.dir / "never.sqlite"))

    def test_report_has_counts_and_no_record_contents(self):
        self.add("Secret impeller job")
        self.take()
        found = owner_store.report(self.owner)
        self.assertEqual(("ok", "fresh"), (found["state"], found["import_result"]))
        self.assertEqual([(1, True)], [(item["tasks"], item["usable"]) for item in found["snapshots"]])
        self.assertNotIn("impeller", json.dumps(found))

    def lines(self, hours=0):
        return "\n".join(owner_store.check_lines(self.owner, now=NOW + hours * HOUR))

    def test_doctor_lines(self):
        fresh = self.lines()
        self.assertIn("WARN no usable owner data snapshot", fresh)
        self.assertNotIn("FAIL", fresh)
        self.take()
        self.assertNotIn("WARN", self.lines())
        self.assertIn("WARN the newest owner data snapshot", self.lines(hours=49))
        self.assertIn("WARN the newest owner data snapshot", self.lines(hours=-49))
        for result in ("partial", "possible_earlier_loss"):
            with contextlib.closing(sqlite3.connect(self.owner)) as conn, conn:
                conn.execute("update owner_meta set value=? where key='import_result'", (json.dumps(result),))
            self.assertIn(f"WARN owner data import result is {result}", self.lines())
        never = "\n".join(owner_store.check_lines(self.dir / "new" / "owner.sqlite"))
        self.assertIn("WARN owner data file has not been created", never)
        self.damage()
        self.assertIn("FAIL owner data file is damaged", self.lines())
        self.assertIn("sudo vesselstackctl owner-data recover", self.lines())
        self.owner.unlink()
        self.assertIn("FAIL owner data file is missing", self.lines())


class RecoverTests(Base):
    def setUp(self):
        super().setUp()
        self.add("one")
        self.old = self.take()
        self.add("two")
        self.new = self.take(day=1)

    def files(self):
        return {str(item.relative_to(self.dir)): item.read_bytes() for item in sorted(self.dir.rglob("*"))
                # SQLite's own scratch files appear when a healthy database is merely read.
                if item.is_file() and not item.name.endswith((".lock", "-shm"))
                and not (item.name.endswith("-wal") and not item.stat().st_size)}

    def recover(self, name=None):
        return owner_store.recover(self.owner, name)

    def assert_recovered(self, expected=("one", "two")):
        self.assertEqual("ok", owner_store.inspect_state(self.owner))
        self.assertEqual(list(expected), [task["title"] for task in session_store.list_maintenance(self.owner)])
        self.assertTrue(owner_store.sidecar_path(self.owner).exists())
        self.assertEqual([self.old, self.new], self.names())
        self.assertFalse(list(self.dir.glob("*.recover-tmp*")))

    def kept(self):
        return sorted(self.dir.glob("damaged-*"))

    def test_pre_extension_snapshot_is_usable_and_migrates_on_restore(self):
        # Simulate a v1 snapshot: remove the extension marker and columns while
        # retaining the original owner tables and task data.
        with contextlib.closing(sqlite3.connect(self.folder / self.old)) as conn:
            conn.execute("delete from owner_meta where key='owner_extensions_v1'")
            conn.execute("create table old_tasks (id integer primary key autoincrement, title text not null, due_date text, notes text not null default '', completed integer not null default 0, updated_at integer not null)")
            conn.execute("insert into old_tasks select id,title,due_date,notes,completed,updated_at from maintenance_tasks")
            conn.execute("drop table maintenance_tasks")
            conn.execute("alter table old_tasks rename to maintenance_tasks")
            conn.execute("drop table engine_meters")
            conn.commit()
        self.damage()
        self.recover(self.old)
        restored = session_store.list_maintenance(self.owner)
        self.assertEqual(["one"], [task["title"] for task in restored])
        self.assertTrue({"interval_days", "engine", "due_hours"} <= restored[0].keys())

    def refused(self, pattern, name=None):
        before = self.files()
        for action in (owner_store.recovery_plan, owner_store.recover):
            with self.assertRaisesRegex(owner_store.RecoveryRefused, pattern):
                action(self.owner, name)
        self.assertEqual(before, self.files())

    def test_every_refusal(self):
        self.refused("passes its check")
        with mock.patch.object(owner_store, "SCHEMA_VERSION", 0):
            self.refused("newer release")
        with mock.patch.object(owner_store, "_validate", side_effect=sqlite3.OperationalError("database is locked")):
            self.refused("locked")
        with mock.patch.object(owner_store, "_validate", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.refused("cannot be read")
        with self.assertRaisesRegex(owner_store.RecoveryRefused, "ever created"):
            owner_store.recover(self.dir / "never.sqlite")
        self.assertFalse((self.dir / "never.sqlite").exists())

    def test_the_plan_changes_nothing(self):
        self.damage()
        before = self.files()
        plan = "\n".join(owner_store.recovery_plan(self.owner, now=NOW + 3 * DAY))
        self.assertIn(self.new, plan)
        self.assertIn("about 2 days old", plan)
        self.assertIn("will be missing", plan)
        self.assertNotIn("WARNING", plan)
        self.assertEqual(before, self.files())

    def test_the_plan_promises_a_damaged_folder_only_when_there_is_a_file_to_keep(self):
        def plan():
            return "\n".join(owner_store.recovery_plan(self.owner))
        self.damage()
        self.assertIn("The damaged file and its -wal and -shm files are kept in a damaged-* folder", plan())
        self.owner.unlink()
        for suffix in ("-wal", "-shm", "-journal"):
            Path(f"{self.owner}{suffix}").unlink(missing_ok=True)
        self.assertNotIn("damaged-*", plan())
        Path(f"{self.owner}-wal").write_bytes(b"wal")
        self.assertIn("The -wal and -shm files left behind are kept in a damaged-* folder", plan())

    def test_damaged_file(self):
        self.damage()
        Path(f"{self.owner}-wal").write_bytes(b"wal")
        Path(f"{self.owner}-shm").write_bytes(b"shm")
        damaged = self.owner.read_bytes()
        done = self.recover()
        self.assertEqual(self.new, done["snapshot"])
        folder = self.dir / done["kept"]
        self.assertEqual(damaged, (folder / self.owner.name).read_bytes())
        self.assertTrue((folder / f"{self.owner.name}-wal").exists())
        self.assertEqual(0o700, stat.S_IMODE(folder.stat().st_mode))
        self.assertEqual(0o600, stat.S_IMODE(self.owner.stat().st_mode))
        self.assert_recovered()

    def test_truncated_file(self):
        with contextlib.closing(sqlite3.connect(self.owner)) as conn:
            conn.execute("pragma wal_checkpoint(truncate)")
        data = self.owner.read_bytes()
        self.owner.write_bytes(data[:len(data) // 2])
        owner_store._checked.clear()
        self.recover()
        self.assert_recovered()

    def test_zero_length_and_missing(self):
        for make in (lambda: self.owner.write_bytes(b""), self.owner.unlink):
            make()
            owner_store._checked.clear()
            self.recover()
            self.assert_recovered()

    def test_a_stale_journal_is_moved_and_not_applied(self):
        self.owner.unlink()
        Path(f"{self.owner}-journal").write_bytes(b"journal")
        done = self.recover()
        self.assertFalse(Path(f"{self.owner}-journal").exists())
        self.assertTrue((self.dir / done["kept"] / f"{self.owner.name}-journal").exists())

    def test_a_damaged_newest_snapshot_is_skipped(self):
        (self.folder / self.new).write_bytes(b"x" * 200)
        self.damage()
        self.assertEqual(self.old, self.recover()["snapshot"])
        self.assertEqual(["one"], [task["title"] for task in session_store.list_maintenance(self.owner)])

    def test_a_named_snapshot_and_the_warning_about_more_tasks(self):
        self.damage()
        plan = "\n".join(owner_store.recovery_plan(self.owner, self.old))
        self.assertIn("WARNING: another snapshot holds more tasks (2)", plan)
        self.recover(self.old)
        self.assert_recovered(("one",))

    def test_bad_names_and_symlinks(self):
        self.damage()
        link = "owner-000009-20300101T000000Z.sqlite"
        (self.folder / link).symlink_to(self.folder / self.old)
        for name in ("../boat.sqlite", str(self.folder / self.old), f"snapshots/{self.old}", "", "x.sqlite"):
            self.refused("plain name", name)
        self.refused("does not exist or does not pass", link)
        self.refused("does not exist or does not pass", "owner-000042-20300101T000000Z.sqlite")
        self.assertNotIn(link, "\n".join(owner_store.recovery_plan(self.owner)))

    def test_a_symlinked_folder_or_owner_file_is_not_used(self):
        self.damage()
        elsewhere = self.dir / "elsewhere"
        self.folder.rename(elsewhere)
        self.folder.symlink_to(elsewhere)
        with self.assertRaisesRegex(owner_store.StoreError, "symbolic link"):
            self.recover()
        self.folder.unlink()
        elsewhere.rename(self.folder)
        target = self.dir / "real.sqlite"
        self.owner.rename(target)
        self.owner.symlink_to(target)
        self.refused("symbolic link")

    def test_no_usable_snapshot(self):
        self.damage()
        for name in self.names():
            (self.folder / name).write_bytes(b"x")
        self.refused("no usable snapshot.*backup")
        shutil.rmtree(self.folder)
        self.refused("no usable snapshot")

    def interrupted(self, patcher, sidecar=True):
        """Damage, fail part way, then run again. The damaged bytes must survive every time."""
        self.damage()
        Path(f"{self.owner}-wal").write_bytes(b"old wal")
        Path(f"{self.owner}-shm").write_bytes(b"old shm")
        damaged = self.owner.read_bytes()
        if not sidecar:
            owner_store.sidecar_path(self.owner).unlink()
        snapshots = {name: (self.folder / name).read_bytes() for name in self.names()}
        with patcher, self.assertRaises(BaseException):
            self.recover()
        survivors = [self.owner] + [folder / self.owner.name for folder in self.kept()]
        self.assertIn(damaged, [item.read_bytes() for item in survivors if item.exists()])
        self.assertEqual(snapshots, {name: (self.folder / name).read_bytes() for name in self.names()})
        state = owner_store.inspect_state(self.owner)
        self.assertNotEqual("not_imported", state)
        if state != "ok":
            self.recover()
        self.assert_recovered()
        whole = [folder for folder in self.kept()
                 if {f"{self.owner.name}{suffix}" for suffix in ("", "-wal", "-shm")} <=
                 {item.name for item in folder.iterdir()}]
        self.assertTrue(whole, "one folder holds the database with its -wal and -shm")
        for folder in self.kept():
            shutil.rmtree(folder)

    def fail_at(self, function_name, count, module=None):
        """Raise on call number ``count`` of a function, as a killed process would stop there."""
        module = module or owner_store.os
        real = getattr(module, function_name)
        seen = []

        def wrapper(*args, **kwargs):
            seen.append(1)
            if len(seen) == count:
                raise KeyboardInterrupt
            return real(*args, **kwargs)

        return mock.patch.object(module, function_name, side_effect=wrapper)

    def test_interrupted_copy_and_checks(self):
        self.interrupted(mock.patch.object(owner_store.shutil, "copyfileobj", side_effect=OSError("full")))
        self.interrupted(self.fail_at("_check_free_space", 1, owner_store))
        self.interrupted(self.fail_at("_write_sidecar", 1, owner_store), sidecar=False)

    def test_interrupted_while_setting_aside(self):
        for count in (1, 2, 3):
            self.interrupted(self.fail_at("link", count), sidecar=count != 1)
        real = Path.unlink
        for count in (1, 2, 3):
            removed = []

            def unlink(path, *args, **kwargs):
                if path.name.startswith(self.owner.name) and ".recover-tmp" not in path.name:
                    removed.append(1)
                    if len(removed) == count:
                        raise KeyboardInterrupt
                return real(path, *args, **kwargs)

            self.interrupted(mock.patch.object(Path, "unlink", unlink), sidecar=False)

    def test_interrupted_at_publish_and_after(self):
        self.interrupted(self.fail_at("rename", 1), sidecar=False)
        real = owner_store._validate

        def validate(path):
            if path == self.owner and path.read_bytes()[:15] == b"SQLite format 3":
                raise KeyboardInterrupt
            return real(path)

        self.interrupted(mock.patch.object(owner_store, "_validate", validate))

    def test_the_main_file_is_removed_first(self):
        self.damage()
        Path(f"{self.owner}-wal").write_bytes(b"w")
        with self.fail_at("_fsync", 4, owner_store), self.assertRaises(KeyboardInterrupt):
            self.recover()  # temporary-free: folder, parent, then the first removal
        self.assertFalse(self.owner.exists() and not Path(f"{self.owner}-wal").exists())

    def test_the_copy_is_verified_before_anything_moves(self):
        self.damage()
        real = owner_store._snapshot_tasks
        with mock.patch.object(owner_store, "_snapshot_tasks",
                               side_effect=lambda path: None if path.name.endswith(".recover-tmp") else real(path)):
            before = self.files()
            with self.assertRaisesRegex(owner_store.RecoveryRefused, "nothing was moved"):
                self.recover()
        self.assertEqual(before, self.files())

    def test_a_failure_after_the_files_moved_says_where_they_are(self):
        real = owner_store._set_aside

        def writer_returns(target):
            kept = real(target)
            Path(f"{target}-wal").write_bytes(b"late writer")
            return kept

        for patcher in (mock.patch.object(owner_store, "_set_aside", side_effect=writer_returns),
                        mock.patch.object(owner_store.os, "rename", side_effect=OSError(28, "No space left"))):
            self.damage()
            err = io.StringIO()
            with patcher, contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(1, owner_store.main(["recover"]))
            self.assertNotIn("Nothing was changed", err.getvalue())
            self.assertIn(self.kept()[-1].name, err.getvalue())
            self.recover()
            self.assert_recovered()

    def test_command_line(self):
        self.damage()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(0, owner_store.main(["status", "--json"]))
            self.assertEqual(0, owner_store.main(["plan"]))
            self.assertEqual(1, owner_store.main(["plan", "--snapshot=../x"]))
            self.assertEqual(0, owner_store.main(["recover"]))
            self.assertEqual(1, owner_store.main(["recover"]))
        self.assertIn('"state": "damaged"', out.getvalue())
        self.assertIn("Restored", out.getvalue())
        self.assertIn("Nothing was changed", err.getvalue())


def function(name):
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), CONTROLLER.read_text(), re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found")
    return match.group(0)


def array(name):
    return re.search(r"^%s=\(.*?\)\n" % name, CONTROLLER.read_text(), re.S | re.M).group(0)


class ControllerTests(unittest.TestCase):
    """The shell side of owner-data recover, run with stand-ins for systemctl and the helper."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.record = self.dir / "resume-pending"
        self.log = self.dir / "log"

    ACTIVE = "vesselstack-chat.service vesselstack-telemetry-indexer.timer"

    def run_recover(self, arguments, *, active="", helper_fails="", start_fails=False,
                    record=None):
        if record is not None:
            self.record.write_text(record)
        functions = "".join(function(name) for name in (
            "csv_union", "resume_record_write", "resume_record_save", "resume_record_begin", "resume_record_clear",
            "resume_record_read", "stop_unit_if_present", "owner_data_restart", "owner_data_adopt_record",
            "owner_data_cleanup", "owner_data_recover"))
        arrays = "".join(array(name) for name in ("RESUME_ALLOWED_UNITS", "OWNER_DATA_WRITERS", "OWNER_DATA_RESTART"))
        script = f"""set -euo pipefail
{arrays}
RESUME_FILE={shlex.quote(str(self.record))}
RR_PROBLEM='' RR_id='' RR_operation='' RR_mode='' RR_started='' RR_services='' RR_units='' RR_attempts=0 RR_last_error=''
{functions}
usage() {{ echo USAGE; }}
systemctl() {{
    case "$1" in
        show)
            if [ "$3" = LoadState ]; then echo loaded; return 0; fi
            case " {active} " in *" $5 "*) echo active ;; *) echo inactive ;; esac ;;
        stop) echo "stop $2" >> {shlex.quote(str(self.log))} ;;
        start) echo "start $2" >> {shlex.quote(str(self.log))}; {'return 1' if start_fails else 'return 0'} ;;
    esac
}}
owner_data_helper() {{
    echo "helper $*" >> {shlex.quote(str(self.log))}
    [ "$1" != "{helper_fails}" ]
}}
owner_data_recover {arguments}
"""
        self.log.write_text("")
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        return result, self.log.read_text().splitlines()

    def test_without_yes_only_the_plan_runs(self):
        result, log = self.run_recover("", active=self.ACTIVE)
        self.assertEqual((0, ["helper plan"]), (result.returncode, log), result.stderr)
        self.assertIn("Nothing was changed", result.stdout)

    def test_a_refusal_stops_nothing(self):
        result, log = self.run_recover("--yes", helper_fails="plan", active=self.ACTIVE)
        self.assertEqual((1, ["helper plan"]), (result.returncode, log))
        self.assertFalse(self.record.exists())

    def test_only_what_was_running_is_started_again(self):
        for failing in ("", "recover"):
            result, log = self.run_recover("--yes --snapshot NAME", active=self.ACTIVE, helper_fails=failing)
            self.assertEqual(1 if failing else 0, result.returncode, result.stderr)
            self.assertEqual("helper recover --snapshot=NAME", [line for line in log if "helper recover" in line][0])
            stopped = [line for line in log if line.startswith("stop ")]
            self.assertIn("stop vesselstack-chat.service", stopped)
            self.assertIn("stop vesselstack-telemetry-sample.timer", stopped)
            self.assertLess(log.index(stopped[-1]), log.index("helper recover --snapshot=NAME"))
            self.assertEqual(["start vesselstack-chat.service", "start vesselstack-telemetry-indexer.timer"],
                             [line for line in log if line.startswith("start ")])
            self.assertFalse(self.record.exists())

    def test_a_start_that_fails_keeps_the_record(self):
        result, _log = self.run_recover("--yes", active=self.ACTIVE, start_fails=True)
        self.assertEqual(1, result.returncode)
        self.assertIn("vesselstack-chat.service", self.record.read_text())
        self.assertIn("vesselstackctl resume", result.stderr)

    def record_text(self, services="", units="vesselstack-chat.service", mode="recorded"):
        return (f"format=1\nid=20300101T000000Z-1\noperation=restart\nmode={mode}\nstarted=2030-01-01T00:00:00Z\n"
                f"boot_id=\ncompose_services={services}\nunits={units}\nattempts=0\nlast_error=\n")

    def test_a_killed_run_is_finished_by_the_next_one(self):
        result, log = self.run_recover("--yes", active="", record=self.record_text())
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("start vesselstack-chat.service", log)
        self.assertFalse(self.record.exists())

    def test_another_operations_record_is_left_alone(self):
        for text in (self.record_text(services="grafana"), self.record_text(units="", mode="full")):
            result, _log = self.run_recover("--yes", active=self.ACTIVE, record=text)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(text, self.record.read_text())


class DoctorAndBackupTests(unittest.TestCase):
    def run_shell(self, call, output="", helper_status=0):
        script = ("set -euo pipefail\n" + function("check_owner_data") + function("owner_data_backup_warning") +
                  f"owner_data_helper() {{ printf '%s\\n' {shlex.quote(output)}; return {helper_status}; }}\n{call}\n")
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)

    def test_doctor_result(self):
        result = self.run_shell("check_owner_data", "OK   fine\nWARN old")
        self.assertEqual((0, "OK   fine\n", "WARN old\n"), (result.returncode, result.stdout, result.stderr))
        self.assertEqual(1, self.run_shell("check_owner_data", "FAIL damaged\n     Fix: x").returncode)
        result = self.run_shell("check_owner_data", helper_status=1)
        self.assertEqual(0, result.returncode)
        self.assertIn("could not be checked", result.stderr)
        self.assertIn("check_owner_data || failed=1", function("doctor_stack"))

    def test_backup_warns_and_never_fails(self):
        result = self.run_shell("owner_data_backup_warning; echo done", "FAIL damaged")
        self.assertEqual((0, "done\n"), (result.returncode, result.stdout))
        self.assertIn("WARNING: the owner data file is damaged or missing", result.stderr)
        for output, status in (("OK   fine", 0), ("", 1)):
            result = self.run_shell("owner_data_backup_warning", output, status)
            self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        backup = function("backup_stack")
        self.assertLess(backup.index("owner_data_backup_warning"), backup.index("stop_stack"))

    def test_status_needs_no_lock(self):
        script = function("command_needs_lifecycle_lock") + 'command_needs_lifecycle_lock "$@"\n'
        for arguments, expected in ((("owner-data", "status"), 1), (("owner-data", "recover"), 0)):
            self.assertEqual(expected, subprocess.run(["bash", "-c", script, "x", *arguments]).returncode, arguments)


class HelperScriptTests(Base):
    """scripts/owner-data.sh, with a throwaway installation owned by this user."""

    def setUp(self):
        super().setUp()
        root = self.dir / "root"
        for name in ("boat-chat/.venv/bin", "config"):
            (root / name).mkdir(parents=True)
        for name in ("memory_index.py", "owner_store.py"):
            shutil.copy(ROOT / "boat-chat" / name, root / "boat-chat" / name)
        python = root / "boat-chat/.venv/bin/python"
        python.write_text(f"#!/bin/sh\nLD_LIBRARY_PATH={shlex.quote(os.environ.get('LD_LIBRARY_PATH', ''))} "
                          f"exec {shlex.quote(sys.executable)} \"$@\"\n")
        python.chmod(0o755)
        (self.dir / "data/boat-chat").mkdir(parents=True)
        user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
        self.env_file = self.dir / "vesselstack.env"
        self.env_file.write_text(f"VESSELSTACK_ROOT={root}\nVESSELSTACK_DATA={self.dir / 'data'}\n"
                                 f"VESSELSTACK_USER={user}\n")
        self.env_file.chmod(0o600)
        self.chat_env = root / "config/boat-chat.env"

    def helper(self, *arguments):
        return subprocess.run(["bash", str(ROOT / "scripts/owner-data.sh"), str(self.env_file), *arguments],
                              capture_output=True, text=True, env={"PATH": os.environ["PATH"]}, timeout=60)

    def test_it_uses_the_configured_path_and_creates_nothing(self):
        result = self.helper("status", "--json")
        self.assertEqual("not_imported", json.loads(result.stdout)["state"], result.stderr)
        self.assertFalse((self.dir / "data/boat-chat/data").exists())
        self.chat_env.write_text(f"BOAT_CHAT_OWNER_DB={self.owner}\n")
        self.assertEqual("ok", json.loads(self.helper("status", "--json").stdout)["state"])
        self.take()
        self.damage()
        self.assertEqual(0, self.helper("recover").returncode)
        self.assertEqual("ok", owner_store.inspect_state(self.owner))

    def test_an_unusable_path_stops_it(self):
        self.chat_env.write_text("BOAT_CHAT_OWNER_DB='/tmp/with space/owner.sqlite'\n")
        result = self.helper("status")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("not a plain path", result.stderr)


class UndatedTaskTests(Base):
    """The task list sends a task back as it received it, with due_date null when it has none."""

    def post(self, body):
        import app
        server = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            connection.request("POST", "/api/maintenance", json.dumps(body), {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            server.shutdown()
            server.server_close()

    def test_toggle_and_edit_an_undated_task(self):
        import app
        self.add("Check anode")
        task = dict(session_store.list_maintenance(self.owner)[0], due_status="none")  # as /api/insights adds
        self.assertIsNone(task["due_date"])
        script = (ROOT / "boat-chat/static/app.js").read_text()
        self.assertIn("saveMaintenance({...task,completed:check.checked})", script)
        with mock.patch.object(app.BoatChatHandler, "sensitive_access_allowed", return_value=True), \
                mock.patch.object(app.BoatChatHandler, "log_message"):
            status, body = self.post({**task, "completed": True})
            self.assertEqual(200, status, body)
            self.assertEqual((True, None), (body["task"]["completed"], body["task"]["due_date"]))
            status, body = self.post({**body["task"], "notes": "done at the dock"})
            self.assertEqual(200, status, body)
            for bad in ("soon", "None", 20300101, False):
                self.assertEqual(400, self.post({**task, "due_date": bad})[0], bad)


if __name__ == "__main__":
    unittest.main()
