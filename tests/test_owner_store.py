#!/usr/bin/env python3
"""The owner data file: import from the older database, carry forward and damage."""
import contextlib
import http.client
import io
import json
import os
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
import app
import memory_index
import owner_store
import session_store
import telemetry_cache
import telemetry_indexer

LEGACY_SCHEMA = """
create table chat_sessions (session_id text primary key, turns text not null, query_plan text, updated_at integer not null);
create table chat_requests (request_id text primary key, session_id text, question_hash text not null,
    query_plan text, context_profile text, elapsed_ms integer, outcome text not null, created_at integer not null);
create table chat_feedback (id integer primary key autoincrement, request_id text not null, session_id text,
    rating text not null, note text, created_at integer not null);
create table maintenance_tasks (id integer primary key autoincrement, title text not null, due_date text,
    notes text not null default '', completed integer not null default 0, updated_at integer not null);
create table telemetry_summaries (category text not null, key text not null, payload text not null,
    source text not null, updated_at integer not null, primary key (category, key));
"""
OWNER_TABLES = ("chat_sessions", "chat_requests", "chat_feedback", "maintenance_tasks")


def sql(path, statement, parameters=()):
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        return conn.execute(statement, parameters).fetchall()


def make_legacy(path, tasks=("Change impeller", "Check anode"), sessions=2, filler=0):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("pragma journal_mode=wal")
        conn.executescript(LEGACY_SCHEMA)
        with conn:
            for n in range(sessions):
                conn.execute("insert into chat_sessions values(?,?,?,?)", (f"web:{n}", "[]", "{}", 4_000_000_000 + n))
                conn.execute("insert into chat_requests values(?,?,?,?,?,?,?,?)",
                             (f"r{n}", f"web:{n}", "h", "{}", "{}", 1, "answered", 4_000_000_000))
            conn.execute("insert into chat_feedback(id,request_id,session_id,rating,note,created_at) "
                         "values(7,'r0','web:0','helpful','',4000000000)")
            for title in tasks:
                conn.execute("insert into maintenance_tasks(title,due_date,notes,completed,updated_at) "
                             "values(?,null,'',0,1000)", (title,))
            conn.execute("insert into telemetry_summaries values('status_history','fp',?,'x',5)",
                         (json.dumps({"seen": {"gps": True}}),))
            for n in range(filler):
                conn.execute("insert into telemetry_summaries values('cache',?,?,'x',1)", (str(n), "z" * 2000))


def owner_rows(path, table):
    return sql(path, f"select * from {table} order by rowid")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.legacy = self.dir / "boat_memory.sqlite"
        self.owner = self.dir / "boat_owner.sqlite"
        environment = mock.patch.dict(os.environ, {
            "BOAT_CHAT_MEMORY_DB": str(self.legacy), "BOAT_CHAT_OWNER_DB": str(self.owner),
            "BOAT_CHAT_POWER_DB": str(self.dir / "power.sqlite"), "BOAT_CHAT_STATE_DIR": str(self.dir)})
        environment.start()
        self.addCleanup(environment.stop)
        self.log = io.StringIO()
        quiet = contextlib.redirect_stderr(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def run_import(self):
        return owner_store.ensure_imported()

    def tasks(self):
        return [(t["id"], t["title"], t["notes"], t["completed"]) for t in
                sorted(session_store.list_maintenance(), key=lambda t: t["id"])]

    def legacy_task(self, task_id, **changes):
        for column, value in changes.items():
            sql(self.legacy, f"update maintenance_tasks set {column}=? where id=?", (value, task_id))

    def add_legacy_task(self, title, stamp=2000):
        sql(self.legacy, "insert into maintenance_tasks(title,due_date,notes,completed,updated_at) "
                         "values(?,null,'',0,?)", (title, stamp))

    def meta(self):
        return owner_store.import_report()

    def marker(self):
        return sql(self.legacy, "select value from owner_store_marker")[0][0]


class ImportTests(Base):
    def test_import_equals_the_fixture_and_leaves_legacy_rows_alone(self):
        make_legacy(self.legacy)
        before = {table: owner_rows(self.legacy, table) for table in (*OWNER_TABLES, "telemetry_summaries")}
        self.assertEqual("imported", self.run_import())
        for table in OWNER_TABLES:
            self.assertEqual(before[table], owner_rows(self.owner, table), table)
        self.assertEqual([("fp", '{"gps": true}', 5)], owner_rows(self.owner, "status_history"))
        for table, rows in before.items():
            self.assertEqual(rows, owner_rows(self.legacy, table), table)
        self.assertEqual("imported", self.meta()["import_result"])
        self.assertTrue(self.marker())
        self.assertTrue(owner_store.sidecar_path().exists())
        self.assertEqual(1, sql(self.owner, "pragma user_version")[0][0])
        self.assertEqual("wal", sql(self.owner, "pragma journal_mode")[0][0])

    def test_files_are_private(self):
        make_legacy(self.legacy)
        self.run_import()
        with contextlib.closing(owner_store.connect()) as conn:
            conn.execute("begin immediate")
            conn.execute("insert into owner_meta values('x','1')")
            self.assertEqual(2, conn.execute("pragma synchronous").fetchone()[0])
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(self.owner) + suffix)
                self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode), suffix)
            conn.rollback()
        self.assertEqual(0o600, stat.S_IMODE(owner_store.sidecar_path().stat().st_mode))

    def test_a_failure_at_any_step_converges_on_the_next_run(self):
        for step in ("_check_free_space", "_read_legacy", "_build", "_verify", "_publish",
                     "_write_sidecar", "_write_marker"):
            with self.subTest(step=step):
                for item in self.dir.iterdir():
                    item.unlink()
                make_legacy(self.legacy)
                with mock.patch.object(owner_store, step, side_effect=OSError("injected")):
                    with self.assertRaises(OSError):
                        self.run_import()
                self.assertEqual(step in ("_write_sidecar", "_write_marker"), self.owner.exists())
                self.run_import()
                self.run_import()
                self.assertEqual("ok", owner_store.state())
                self.assertEqual([1, 2], [row[0] for row in self.tasks()])
                self.assertEqual(2, session_store.status()["chat_sessions"])
                self.assertTrue(owner_store.sidecar_path().exists())
                self.assertTrue(self.marker())
                self.assertEqual([], list(self.dir.glob("*.import-tmp*")))

    def test_a_crash_after_partly_building_leaves_no_owner_file(self):
        make_legacy(self.legacy)
        with mock.patch.object(owner_store, "_verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_import()
        self.assertFalse(self.owner.exists())
        self.run_import()
        self.assertEqual(2, len(self.tasks()))

    def test_two_processes_racing_publish_once(self):
        make_legacy(self.legacy, filler=200)
        code = "import sys; sys.path.insert(0, sys.argv[1]); import owner_store; print(owner_store.ensure_imported())"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        runs = [subprocess.Popen([sys.executable, "-c", code, str(ROOT / "boat-chat")], env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        results = sorted(run.communicate(timeout=60)[0].strip() for run in runs)
        self.assertEqual(["imported", "synced", "synced", "synced"], results)
        self.assertEqual([1, 2], [row[0] for row in self.tasks()])

    def test_low_disk_publishes_nothing(self):
        make_legacy(self.legacy)
        usage = shutil.disk_usage(self.dir)._replace(free=self.legacy.stat().st_size)
        with mock.patch.object(owner_store.shutil, "disk_usage", return_value=usage):
            owner_store.startup()
        self.assertFalse(self.owner.exists())
        self.assertFalse(owner_store.sidecar_path().exists())
        self.assertIn("free space", self.log.getvalue())
        self.run_import()
        self.assertEqual(2, len(self.tasks()))

    def test_a_locked_legacy_file_publishes_nothing(self):
        make_legacy(self.legacy)
        real = owner_store.is_damage
        self.assertFalse(real(sqlite3.OperationalError("database is locked")))
        self.assertFalse(real(sqlite3.IntegrityError("NOT NULL constraint failed")))
        holder = sqlite3.connect(self.legacy)
        self.addCleanup(holder.close)
        holder.execute("pragma locking_mode=exclusive")
        holder.execute("begin exclusive")
        holder.execute("delete from chat_feedback")
        with mock.patch.object(owner_store, "BUSY_TIMEOUT_SECONDS", 0.05):
            owner_store.startup()
        self.assertFalse(self.owner.exists())

    def damage_legacy(self, kind):
        make_legacy(self.legacy, tasks=[f"task {n} " + "x" * 150 for n in range(120)], sessions=40, filler=50)
        data = bytearray(self.legacy.read_bytes())
        page = int.from_bytes(data[16:18], "big")
        if kind == "header":
            data[:100] = b"\0" * 100
        elif kind == "truncated":
            data = data[: page * 3 + 100]
        else:
            root = sql(self.legacy, "select rootpage from sqlite_master where name='maintenance_tasks'")[0][0]
            data[(root - 1) * page: root * page] = b"\xff" * page
        self.legacy.write_bytes(bytes(data))

    def test_damaged_legacy_imports_what_can_be_read_and_records_the_rest(self):
        for kind in ("header", "truncated", "midpage"):
            with self.subTest(kind=kind):
                for item in self.dir.iterdir():
                    item.unlink()
                self.damage_legacy(kind)
                self.run_import()
                report = self.meta()
                self.assertEqual("partial", report["import_result"])
                self.assertIn("maintenance_tasks", report["failed_tables"])
                self.assertEqual([], session_store.list_maintenance(), "never a partial table")
                if kind == "midpage":
                    self.assertEqual(40, session_store.status()["chat_sessions"])
                self.assertTrue(self.legacy.exists())
                self.assertEqual([], list(self.dir.glob("*.corrupt-*")), "the import never quarantines")

    def test_quarantined_before_the_import_is_reported_as_possible_loss(self):
        make_legacy(self.legacy)
        memory_index.quarantine_corrupt(self.legacy)
        sql(self.legacy, "create table chunks (id integer)")
        self.run_import()
        report = self.meta()
        self.assertEqual("possible_earlier_loss", report["import_result"])
        self.assertEqual(1, len(report["legacy_quarantined"]))
        self.assertIn("may have been lost", self.log.getvalue())

    def test_quarantined_with_no_replacement_file_is_not_a_fresh_install(self):
        make_legacy(self.legacy)
        memory_index.quarantine_corrupt(self.legacy)
        self.run_import()
        self.assertEqual("possible_earlier_loss", self.meta()["import_result"])
        self.assertFalse(self.legacy.exists())

    def test_an_emptied_or_missing_legacy_file_with_a_wal_is_damage(self):
        for kind in ("zero-length", "zero-length with wal", "only a wal"):
            with self.subTest(kind=kind):
                for item in self.dir.iterdir():
                    item.unlink()
                wal = Path(str(self.legacy) + "-wal")
                if kind != "only a wal":
                    self.legacy.write_bytes(b"")
                if kind != "zero-length":
                    wal.write_bytes(b"rows" * 1000)
                self.run_import()
                self.run_import()
                self.assertEqual("partial", self.meta()["import_result"])
                if kind != "only a wal":
                    self.assertEqual(0, self.legacy.stat().st_size, "not marked")
                else:
                    self.assertFalse(self.legacy.exists())
                if kind != "zero-length":
                    self.assertEqual(b"rows" * 1000, wal.read_bytes())

    def test_a_readable_but_damaged_legacy_file_is_never_marked_or_duplicated(self):
        make_legacy(self.legacy, filler=50)
        data = bytearray(self.legacy.read_bytes())
        page = int.from_bytes(data[16:18], "big")
        root = sql(self.legacy, "select rootpage from sqlite_master where name='sqlite_autoindex_telemetry_summaries_1'")[0][0]
        data[(root - 1) * page: root * page] = b"\xff" * page
        self.legacy.write_bytes(bytes(data))
        self.run_import()
        self.assertEqual("damaged", self.meta()["legacy_check"])
        self.add_legacy_task_readable()
        self.run_import()
        rows = owner_rows(self.owner, "legacy_map")
        self.run_import()
        self.run_import()
        self.assertEqual(rows, owner_rows(self.owner, "legacy_map"))
        self.assertEqual(3, len(self.tasks()))
        self.assertEqual([], sql(self.legacy, "select name from sqlite_master where name='owner_store_marker'"))

    def add_legacy_task_readable(self):
        sql(self.legacy, "insert into maintenance_tasks(title,due_date,notes,completed,updated_at) "
                         "values('later',null,'',0,2000)")

    def test_fresh_install_creates_an_empty_store_and_no_legacy_file(self):
        self.run_import()
        self.assertEqual("fresh", self.meta()["import_result"])
        self.assertEqual([], session_store.list_maintenance())
        self.assertFalse(self.legacy.exists())


class EntryPointTests(Base):
    def order(self, run):
        """Events in order: the import, then any open of the legacy database."""
        events = []
        real = sqlite3.connect

        def connect(target, *args, **kwargs):
            if self.legacy.name in str(target):
                events.append("legacy")
            return real(target, *args, **kwargs)

        def startup():
            events.append("import")
            self.assertEqual(1, events.count("import"))

        with mock.patch.object(sqlite3, "connect", side_effect=connect), \
                mock.patch.object(owner_store, "startup", side_effect=startup), \
                contextlib.redirect_stdout(io.StringIO()):
            run(events)
        return events

    def test_memory_index_cli(self):
        for command in ("ensure", "status", "search", "rebuild"):
            with self.subTest(command=command), mock.patch.object(sys, "argv", ["memory_index.py", command, "q"]):
                make_legacy(self.legacy) if not self.legacy.exists() else None
                events = self.order(lambda events: memory_index.main())
                self.assertEqual("import", events[0])
                self.assertIn("legacy", events)

    def test_telemetry_indexer_modes(self):
        sample = lambda: (telemetry_cache.connect().close(), {})[1]
        history = lambda: (telemetry_cache.connect().close(), {"items": []})[1]
        for command in ("sample", "run", "history", "status"):
            with self.subTest(command=command), \
                    mock.patch.object(sys, "argv", ["telemetry_indexer.py", command, "--quiet"]), \
                    mock.patch.object(telemetry_indexer, "LOCK_DIR", self.dir), \
                    mock.patch.object(telemetry_indexer, "refresh_latest_context", side_effect=sample), \
                    mock.patch.object(telemetry_indexer, "refresh_all", side_effect=history):
                events = self.order(lambda events: telemetry_indexer.main())
                self.assertEqual(["import", "legacy"], events[:2])

    def test_chat_service(self):
        server = mock.Mock()
        with mock.patch.object(app, "BoundedThreadingHTTPServer", return_value=server):
            events = []
            server.serve_forever.side_effect = lambda: events.append("serve")
            with mock.patch.object(owner_store, "startup", side_effect=lambda: events.append("import")), \
                    contextlib.redirect_stdout(io.StringIO()):
                app.main()
        self.assertEqual(["import", "serve"], events)

    def test_an_import_failure_does_not_stop_the_cli(self):
        with mock.patch.object(owner_store, "ensure_imported", side_effect=OSError("disk")), \
                mock.patch.object(sys, "argv", ["memory_index.py", "status"]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            memory_index.main()
        self.assertFalse(json.loads(stdout.getvalue())["exists"])
        self.assertIn("retried at the next start", self.log.getvalue())

    def test_a_running_service_picks_up_the_published_file(self):
        self.assertEqual("not_imported", owner_store.state())
        with self.assertRaises(session_store.OwnerStoreUnavailable):
            session_store.list_maintenance()
        self.assertFalse(self.owner.exists())
        subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "import owner_store; owner_store.startup()", str(ROOT / "boat-chat")],
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), check=True, capture_output=True)
        self.assertEqual("ok", owner_store.state())


class DamagedOwnerTests(Base):
    def setUp(self):
        super().setUp()
        make_legacy(self.legacy, tasks=[f"task {n} " + "x" * 150 for n in range(120)])
        self.run_import()

    def snapshot(self):
        return {item.name: item.read_bytes() for item in self.dir.iterdir()
                if item.name.startswith("boat_owner") and not item.name.endswith((".lock", "-shm", "-wal"))}

    def assert_refused_and_untouched(self):
        owner_store._checked.clear()
        before = self.snapshot()
        owner_store.startup()
        for call in (session_store.list_maintenance, session_store.status,
                     lambda: session_store.get_session("web:0"),
                     lambda: session_store.save_maintenance({"title": "x"}),
                     lambda: session_store.append_exchange("web:0", "q", "a", {}),
                     lambda: telemetry_cache.record_status_history("fp", {"gps": True})):
            with self.assertRaises(session_store.OwnerStoreDamaged):
                call()
        self.assertEqual("damaged" if self.owner.exists() else "missing", owner_store.state())
        self.assertEqual(before, self.snapshot())
        self.assertEqual([], list(self.dir.glob("boat_owner*.corrupt-*")))

    def overwrite(self, change):
        data = bytearray(self.owner.read_bytes())
        self.owner.write_bytes(bytes(change(data, int.from_bytes(data[16:18], "big"))))

    def test_header(self):
        self.overwrite(lambda data, page: b"not a database " * 7 + data[105:])
        self.assert_refused_and_untouched()

    def test_truncated(self):
        self.overwrite(lambda data, page: data[: page * 3 + 100])
        self.assert_refused_and_untouched()

    def test_mid_page(self):
        root = sql(self.owner, "select rootpage from sqlite_master where name='maintenance_tasks'")[0][0]
        self.overwrite(lambda data, page: data[: (root - 1) * page] + b"\xff" * page + data[root * page:])
        self.assert_refused_and_untouched()

    def test_zero_length_with_a_wal_leaves_both_alone(self):
        self.owner.write_bytes(b"")
        wal = Path(str(self.owner) + "-wal")
        wal.write_bytes(b"committed rows may be in here" * 100)
        before = wal.read_bytes()
        self.assert_refused_and_untouched()
        self.assertEqual(before, wal.read_bytes())

    def test_zero_length(self):
        self.owner.write_bytes(b"")
        self.assert_refused_and_untouched()
        self.assertEqual(0, self.owner.stat().st_size)

    def test_missing(self):
        self.owner.unlink()
        self.assert_refused_and_untouched()
        self.assertFalse(self.owner.exists(), "no empty file")

    def test_leftover_wal_without_a_sidecar_is_not_a_fresh_start(self):
        for suffix in ("-wal", "-shm"):
            with self.subTest(suffix=suffix):
                self.owner.unlink(missing_ok=True)
                owner_store.sidecar_path().unlink(missing_ok=True)
                side = Path(str(self.owner) + suffix)
                side.write_bytes(b"leftover")
                self.assert_refused_and_untouched()
                self.assertFalse(self.owner.exists())
                side.unlink()

    def test_another_database_or_a_newer_one_is_refused(self):
        self.owner.unlink()
        sql(self.owner, "create table other (x)")
        self.assert_refused_and_untouched()
        sql(self.owner, "pragma user_version=2")
        owner_store._checked.clear()
        self.assertEqual("unavailable", owner_store.state())

    def test_moving_the_file_aside_and_restoring_a_backup_recovers(self):
        session_store.save_maintenance({"title": "kept"})
        backup = self.dir / "backup.sqlite"
        with contextlib.closing(sqlite3.connect(self.owner)) as source, \
                contextlib.closing(sqlite3.connect(backup)) as target:
            source.backup(target)
        self.owner.write_bytes(b"broken" * 100)
        aside = self.dir / "aside"
        aside.mkdir()
        for item in (self.owner, Path(str(self.owner) + "-wal"), Path(str(self.owner) + "-shm")):
            if item.exists():
                item.rename(aside / item.name)
        owner_store.startup()
        self.assertEqual("missing", owner_store.state(), "the sidecar stops a stale re-import")
        self.assertFalse(self.owner.exists())
        shutil.copy(backup, self.owner)
        owner_store.startup()
        self.assertEqual("ok", owner_store.state())
        self.assertIn("kept", [row[1] for row in self.tasks()])

    def test_removing_the_sidecar_too_imports_the_older_copy_again(self):
        self.owner.unlink()
        owner_store.sidecar_path().unlink()
        self.run_import()
        self.assertEqual(120, len(self.tasks()))

    def test_damaging_the_cache_leaves_owner_data_intact(self):
        session_store.save_maintenance({"title": "kept"})
        self.legacy.write_bytes(b"garbage" * 1000)
        for suffix in ("-wal", "-shm"):
            Path(str(self.legacy) + suffix).unlink(missing_ok=True)
        memory_index.connect().close()
        self.assertEqual(1, len(list(self.dir.glob("boat_memory.sqlite.corrupt-*"))))
        owner_store.startup()
        self.assertEqual(121, len(self.tasks()))


class CarryForwardTests(Base):
    """Rows an older release wrote while a code-only rollback was in place."""

    def setUp(self):
        super().setUp()
        make_legacy(self.legacy)
        self.run_import()

    def sync(self, times=3):
        self.assertEqual("synced", self.run_import())
        first = self.tasks()
        for _ in range(times - 1):
            self.run_import()
        self.assertEqual(first, self.tasks(), "a second and third run change nothing")
        return first

    def edit(self, task_id, **changes):
        task = next(t for t in session_store.list_maintenance() if t["id"] == task_id)
        session_store.save_maintenance({**task, "due_date": task["due_date"] or "", **changes})

    def test_new_and_changed_tasks_come_forward(self):
        self.add_legacy_task("Bleed fuel filter")
        self.legacy_task(1, completed=1, updated_at=2000)
        self.assertEqual([(1, "Change impeller", "", True), (2, "Check anode", "", False),
                          (3, "Bleed fuel filter", "", False)], self.sync())

    def test_a_new_task_whose_id_is_taken_gets_another(self):
        session_store.save_maintenance({"title": "Added in this release"})
        self.add_legacy_task("Added in the older release")
        self.assertEqual(["Change impeller", "Check anode", "Added in this release", "Added in the older release"],
                         [row[1] for row in self.sync()])
        self.legacy_task(3, notes="more", updated_at=3000)
        tasks = self.sync()
        self.assertEqual((3, "Added in this release", "", False), tasks[2])
        self.assertEqual((4, "Added in the older release", "more", False), tasks[3])

    def test_changed_in_both_places_keeps_both(self):
        self.edit(1, notes="owner note " + "x" * 980)
        self.legacy_task(1, notes="older release note", updated_at=4_000_000_000)
        tasks = self.sync()
        self.assertTrue(tasks[0][2].startswith("owner note "))
        self.assertEqual((3, "Change impeller", "older release note" + owner_store.CONFLICT_LABEL, False), tasks[2])
        # A later edit of the same older task updates that copy, not a third one.
        self.legacy_task(1, notes="older release note two", updated_at=4_000_000_001)
        tasks = self.sync()
        self.assertEqual(3, len(tasks))
        self.assertEqual("older release note two" + owner_store.CONFLICT_LABEL, tasks[2][2])

    def test_the_label_is_what_the_next_save_cuts(self):
        self.edit(1, notes="mine")
        long = "y" * 1000
        self.legacy_task(1, notes=long, updated_at=4_000_000_000)
        self.sync()
        self.edit(3, completed=True)
        self.assertEqual(long, self.tasks()[2][2])

    def test_an_older_timestamp_never_overwrites(self):
        self.legacy_task(1, title="Older words", updated_at=1)
        tasks = self.sync()
        self.assertEqual("Change impeller", tasks[0][1])
        self.assertEqual("Older words", tasks[2][1])

    def test_recreated_legacy_with_a_reused_id_one_keeps_the_original(self):
        memory_index.quarantine_corrupt(self.legacy)
        make_legacy(self.legacy, tasks=("Unrelated job",), sessions=0)
        self.legacy_task(1, updated_at=4_000_000_000)
        tasks = self.sync()
        self.assertEqual((1, "Change impeller", "", False), tasks[0])
        self.assertEqual((3, "Unrelated job", "", False), tasks[2])
        self.assertEqual(3, len(tasks))

    def test_a_restored_older_copy_never_overwrites(self):
        older = self.dir / "older.sqlite"
        with contextlib.closing(sqlite3.connect(self.legacy)) as source, \
                contextlib.closing(sqlite3.connect(older)) as target:
            source.backup(target)
        self.legacy_task(1, notes="newer", updated_at=4_000_000_000)
        self.sync()
        for suffix in ("-wal", "-shm"):
            Path(str(self.legacy) + suffix).unlink(missing_ok=True)
        os.replace(older, self.legacy)
        tasks = self.sync()
        self.assertEqual("newer", tasks[0][2])
        self.assertEqual(3, len(tasks), "the older words are kept as a copy")
        self.assertEqual("" + owner_store.CONFLICT_LABEL, tasks[2][2])

    def test_a_restored_copy_without_a_marker_maps_matching_rows(self):
        sql(self.legacy, "drop table owner_store_marker")
        self.assertEqual(2, len(self.sync()))

    def test_a_crash_before_the_marker_creates_no_duplicates(self):
        for item in self.dir.iterdir():
            item.unlink()
        make_legacy(self.legacy)
        with mock.patch.object(owner_store, "_write_marker", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.run_import()
        self.assertEqual(2, len(self.sync()))
        sql(self.legacy, "drop table owner_store_marker")
        self.add_legacy_task("new one")
        with mock.patch.object(owner_store, "_write_marker", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.run_import()
        self.assertEqual(3, len(self.sync()))

    def test_two_identical_tasks_are_matched_one_for_one(self):
        sql(self.legacy, "drop table owner_store_marker")
        self.add_legacy_task("Check anode")
        self.assertEqual(["Change impeller", "Check anode", "Check anode"], [row[1] for row in self.sync()])

    def test_a_replaced_legacy_file_is_not_marked(self):
        found = owner_store._read_legacy(self.legacy, ("maintenance_tasks",))
        memory_index.quarantine_corrupt(self.legacy)
        make_legacy(self.legacy, tasks=("Unrelated",))
        owner_store._write_marker(self.legacy, "g", found["inode"])
        self.assertEqual([], sql(self.legacy, "select name from sqlite_master where name='owner_store_marker'"))

    def test_an_unreadable_older_file_changes_nothing(self):
        before = owner_rows(self.owner, "owner_meta")
        self.legacy.write_bytes(b"garbage" * 1000)
        for suffix in ("-wal", "-shm"):
            Path(str(self.legacy) + suffix).unlink(missing_ok=True)
        self.assertEqual("synced", self.run_import())
        self.assertEqual(before, owner_rows(self.owner, "owner_meta"))
        self.assertEqual(2, len(self.tasks()))

    def test_status_history_is_a_union_and_chats_are_not_carried(self):
        telemetry_cache.record_status_history("fp", {"ais": True})
        sql(self.legacy, "update telemetry_summaries set payload=? where category='status_history'",
            (json.dumps({"seen": {"depth": True, "gps": False}}),))
        sql(self.legacy, "insert into chat_sessions values('web:late','[]','{}',4000000000)")
        self.sync()
        self.assertEqual({"ais": True, "depth": True, "gps": True}, telemetry_cache.status_history("fp"))
        self.assertEqual(2, session_store.status()["chat_sessions"])


class ClearAndPruneTests(Base):
    def setUp(self):
        super().setUp()
        make_legacy(self.legacy)
        self.run_import()

    def ids(self, path):
        return [row[0] for row in sql(path, "select session_id from chat_sessions order by 1")]

    def test_clear_reaches_both_files(self):
        session_store.clear_session("web:0")
        self.assertEqual(["web:1"], self.ids(self.owner))
        self.assertEqual(["web:1"], self.ids(self.legacy))

    def test_prune_reaches_both_files_and_never_maintenance(self):
        removed = session_store.prune(180, now=5_000_000_000)
        self.assertEqual({"chat_sessions": 2, "chat_requests": 2, "chat_feedback": 1}, removed)
        for path in (self.owner, self.legacy):
            for table in ("chat_sessions", "chat_requests", "chat_feedback"):
                self.assertEqual([], owner_rows(path, table), (path.name, table))
            self.assertEqual(2, len(owner_rows(path, "maintenance_tasks")))

    def test_a_failed_older_half_is_not_success(self):
        with mock.patch.object(session_store, "_delete_legacy", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaises(session_store.StoreError):
                session_store.clear_session("web:0")
            with self.assertRaises(session_store.StoreError):
                session_store.prune(180, now=5_000_000_000)
        self.assertEqual([], self.ids(self.owner))

    def test_the_older_half_is_cleared_when_the_owner_file_is_damaged(self):
        self.owner.write_bytes(b"x" * 4096)
        owner_store._checked.clear()
        with self.assertRaises(session_store.StoreError):
            session_store.clear_session("web:0")
        self.assertEqual(["web:1"], self.ids(self.legacy))

    def test_an_explicit_owner_path_never_reaches_the_default_legacy_file(self):
        session_store.clear_session("web:0", self.owner)
        session_store.prune(180, self.owner, now=5_000_000_000)
        self.assertEqual(["web:0", "web:1"], self.ids(self.legacy))


class DegradedServiceTests(Base):
    def setUp(self):
        super().setUp()
        self.run_import()
        self.owner.write_bytes(b"damaged owner file " * 300)
        owner_store._checked.clear()
        environment = mock.patch.dict(os.environ, {"BOAT_CHAT_ACCESS_TOKEN": "crew-code",
                                                   "BOAT_CHAT_SETTINGS_TOKEN": "admin-code"})
        environment.start()
        self.addCleanup(environment.stop)
        for target, value in (("ENV_CONFIG", self.dir / "boat-chat.env"),):
            patcher = mock.patch.object(app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, value in (("collect_context", {"query_plan": {}, "context_profile": {}}),
                              ("generate_answer", "still answered")):
            patcher = mock.patch.object(app, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        app.RATE_LIMIT_REQUESTS.clear()
        server = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=2)))
        self.port = server.server_port

    def call(self, method, path, payload=None, token="crew-code"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Boat-Chat-Token"] = token
        connection.request(method, path, json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = response.read().decode()
        connection.close()
        return response.status, json.loads(body)

    def test_chat_answers_with_empty_history(self):
        status, body = self.call("POST", "/api/chat", {"message": "hi", "session_id": "a"})
        self.assertEqual((200, "still answered"), (status, body["answer"]))
        self.assertEqual([], app.collect_context.call_args.kwargs["history"])

    def test_writes_return_clear_errors(self):
        status, body = self.call("POST", "/api/maintenance", {"title": "x"})
        self.assertEqual(503, status)
        self.assertEqual("Your maintenance records cannot be read, so nothing was changed. "
                         "On the boat computer, run: sudo vesselstackctl owner-data status", body["error"])
        with mock.patch.object(session_store, "save_maintenance", side_effect=owner_store.OwnerStoreUnavailable("locked")):
            status, body = self.call("POST", "/api/maintenance", {"title": "x"})
        self.assertEqual((503, "The maintenance task could not be saved; nothing was changed. Try again shortly."),
                         (status, body["error"]))
        for path, payload in (("/api/feedback", {"request_id": "r", "rating": "wrong"}),
                              ("/api/session/clear", {"session_id": "a"})):
            status, body = self.call("POST", path, payload)
            self.assertEqual(503, status, path)
            self.assertNotIn(str(self.dir), body["error"])

    def test_insights_load_and_say_maintenance_is_unavailable(self):
        status, body = self.call("GET", "/api/insights")
        self.assertEqual(200, status)
        self.assertEqual((False, [], {"open": 0, "overdue": 0}),
                         (body["maintenance_available"], body["maintenance"], body["maintenance_counts"]))
        self.assertIn("data.maintenance_available === false", (ROOT / "boat-chat/static/app.js").read_text())
        self.assertEqual(app.RECORDS_UNREADABLE, body["maintenance_message"])
        with mock.patch.object(session_store, "list_maintenance", side_effect=owner_store.OwnerStoreUnavailable("locked")):
            self.assertNotIn("maintenance_message", self.call("GET", "/api/insights")[1])

    def test_health_answers_without_paths_and_stays_healthy(self):
        status, body = self.call("GET", "/health", token=None)
        self.assertEqual((200, True, {"state": "damaged"}), (status, body["ok"], body["owner_store"]))
        status, body = self.call("GET", "/health")
        self.assertEqual((200, True, {"available": False}), (status, body["ok"], body["sessions"]))
        self.assertEqual({"state": "damaged"}, body["owner_store"])
        self.assertNotIn("owner_store", body["readiness"]["layers"])

    def test_health_says_missing_when_the_file_is_gone(self):
        self.owner.unlink()
        for suffix in ("-wal", "-shm"):
            Path(str(self.owner) + suffix).unlink(missing_ok=True)
        owner_store._checked.clear()
        for kwargs in ({"token": None}, {}):
            body = self.call("GET", "/health", **kwargs)[1]
            self.assertEqual({"state": "missing"}, body["owner_store"])

    def test_health_shows_the_import_report_only_with_access(self):
        self.owner.unlink()
        owner_store.sidecar_path().unlink()
        for suffix in ("-wal", "-shm"):
            Path(str(self.owner) + suffix).unlink(missing_ok=True)
        owner_store._checked.clear()
        self.run_import()
        self.assertEqual({"state": "ok"}, self.call("GET", "/health", token=None)[1]["owner_store"])
        self.assertEqual("fresh", self.call("GET", "/health")[1]["owner_store"]["import_result"])


class SnapshotTests(Base):
    """Boat status keeps refreshing and never writes seeded history it could not read."""

    def refresh(self):
        runtime = app.profile_runtime.current()
        with mock.patch.object(app, "previous_equipment", return_value={"seeded": True}), \
                mock.patch.object(app.status_model, "reported_equipment", return_value={"now": True}):
            return telemetry_indexer._record_status_history(runtime, {}, {})

    def test_unavailable_history_is_not_persisted_after_recovery(self):
        self.run_import()
        good = self.owner.read_bytes()
        self.owner.write_bytes(b"x" * 8192)
        owner_store._checked.clear()
        fingerprint = app.profile_runtime.current()["fingerprint"]
        self.assertIsNone(telemetry_cache.status_history(fingerprint))
        self.assertEqual({"now": True}, self.refresh(), "nothing is seeded from an unreadable history")
        self.owner.write_bytes(good)
        owner_store._checked.clear()
        self.assertEqual({}, telemetry_cache.status_history(fingerprint))

    def test_latest_context_still_refreshes(self):
        with mock.patch.object(app, "current_telemetry_snapshot", return_value={}), \
                mock.patch.object(app, "get_ha_states", return_value={}), \
                mock.patch.object(app, "current_ais_context", return_value={}), \
                mock.patch.object(telemetry_indexer, "refresh_solar_inference", return_value={}):
            payload = telemetry_indexer.refresh_latest_context()
        self.assertIsNotNone(telemetry_cache.last_cached_status())
        self.assertEqual("not_imported", owner_store.state())
        self.assertEqual({}, payload["status_history_seen"])
        self.assertFalse(self.owner.exists())


class MemoryIndexScriptTests(Base):
    """scripts/memory-index.sh, with a throwaway installation owned by this user."""

    def setUp(self):
        super().setUp()
        root = self.dir / "root"
        for name in ("boat-chat/.venv/bin", "config"):
            (root / name).mkdir(parents=True)
        for name in ("memory_index.py", "owner_store.py"):
            shutil.copy(ROOT / "boat-chat" / name, root / "boat-chat" / name)
        python = root / "boat-chat/.venv/bin/python"
        # The script runs it with an empty environment; keep what a relocated interpreter needs to start.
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

    def status(self):
        return subprocess.run(["bash", str(ROOT / "scripts/memory-index.sh"), str(self.env_file), "status"],
                              capture_output=True, text=True, env={"PATH": os.environ["PATH"]})

    def test_stderr_is_not_parsed_and_the_owner_path_is_passed_through(self):
        custom = self.dir / "custom_owner.sqlite"
        self.chat_env.write_text(f"BOAT_CHAT_OWNER_DB={custom}\n")
        result = self.status()
        self.assertEqual((0, "0\n"), (result.returncode, result.stdout), result.stderr)
        self.assertIn("owner store: created (fresh)", result.stderr)
        self.assertTrue(custom.exists())
        self.assertFalse((self.dir / "data/boat-chat/data/boat_owner.sqlite").exists())

    def test_an_owner_path_it_cannot_pass_on_stops_it(self):
        self.chat_env.write_text("BOAT_CHAT_OWNER_DB='/tmp/with space/owner.sqlite'\n")
        result = self.status()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("not a plain path", result.stderr)
        self.assertFalse((self.dir / "data/boat-chat/data").exists())

    def test_a_failure_still_shows_the_error(self):
        (self.dir / "root/boat-chat/memory_index.py").write_text("raise SystemExit('broken helper')\n")
        result = self.status()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("broken helper", result.stderr)


class GuardTests(unittest.TestCase):
    def test_only_owner_store_names_the_owner_file(self):
        for path in (ROOT / "boat-chat").glob("*.py"):
            if path.name == "owner_store.py":
                continue
            text = path.read_text()
            for needle in ("boat_owner", "BOAT_CHAT_OWNER_DB", "owner_path(", "owner_store.SCHEMA"):
                self.assertNotIn(needle, text, f"{path.name} must go through owner_store")

    def test_the_new_module_is_packaged(self):
        self.assertIn("boat-chat/owner_store.py", (ROOT / "build-package.sh").read_text())


if __name__ == "__main__":
    unittest.main()
