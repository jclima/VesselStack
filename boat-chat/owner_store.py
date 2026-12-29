#!/usr/bin/env python3
"""The owner data file: chats, feedback, maintenance tasks and status history.

This is the only module that opens it.  The file is never silently replaced:
only the import below publishes it, and a normal open never creates, renames,
truncates or recreates it.  The older ``boat_memory.sqlite`` ("legacy") holds
rebuildable caches and, until a later release, a copy of the earlier owner rows.

It also takes the daily snapshots beside that file and, only when the owner asks
through ``vesselstackctl owner-data recover``, puts one back.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

import memory_index

SCHEMA_VERSION = 1
BUSY_TIMEOUT_SECONDS = 10
IMPORT_LOCK_WAIT_SECONDS = 60
SNAPSHOT_KEEP = 7
SNAPSHOT_INTERVAL_SECONDS = 20 * 3600
SNAPSHOT_STALE_SECONDS = 48 * 3600
# Sequence number first: a boat computer's clock can be wrong, so order never depends on the time.
SNAPSHOT_NAME = re.compile(r"owner-([0-9]{6,18})-([0-9]{8}T[0-9]{6}Z)\.sqlite")
SNAPSHOT_TEMPORARY = ".snapshot-tmp-"
# SQLite applies any of these to the database beside them, so they travel with it.
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
RECOVER_STEPS = "docs/BOAT_CHAT.md, Recover a damaged owner data file"

SCHEMA = """
    create table if not exists chat_sessions (
        session_id text primary key, turns text not null, query_plan text, updated_at integer not null
    );
    create table if not exists chat_requests (
        request_id text primary key, session_id text, question_hash text not null,
        query_plan text, context_profile text, elapsed_ms integer, outcome text not null, created_at integer not null
    );
    create table if not exists chat_feedback (
        id integer primary key autoincrement, request_id text not null, session_id text,
        rating text not null, note text, created_at integer not null
    );
    create table if not exists maintenance_tasks (
        id integer primary key autoincrement,
        title text not null,
        due_date text,
        notes text not null default '',
        completed integer not null default 0,
        updated_at integer not null
    );
    create index if not exists chat_feedback_request on chat_feedback(request_id);
    create table if not exists status_history (
        profile_fingerprint text primary key, seen text not null, updated_at integer not null
    );
    create table if not exists owner_meta (key text primary key, value text not null);
    create table if not exists legacy_map (
        generation text not null, legacy_id integer not null, task_id integer not null,
        content_hash text not null, primary key (generation, legacy_id)
    );
"""

COLUMNS = {
    "chat_sessions": ("session_id", "turns", "query_plan", "updated_at"),
    "chat_requests": ("request_id", "session_id", "question_hash", "query_plan", "context_profile",
                      "elapsed_ms", "outcome", "created_at"),
    "chat_feedback": ("id", "request_id", "session_id", "rating", "note", "created_at"),
    "maintenance_tasks": ("id", "title", "due_date", "notes", "completed", "updated_at"),
}
REQUIRED_TABLES = (*COLUMNS, "status_history", "owner_meta", "legacy_map")
MARKER_TABLE = "owner_store_marker"
# At the END of the notes, so the 1,000 character limit of the next save cuts the label, not the owner's text.
CONFLICT_LABEL = " [Copy from an older release: check it against the other task.]"


class StoreError(sqlite3.Error):
    """An owner data read or write failed (locked, full, damaged).  Callers may
    catch this (or sqlite3.Error) and carry on; a finished answer should still be
    returned."""


class OwnerStoreDamaged(StoreError):
    """The owner file is damaged or went missing.  It is left exactly as found."""


class OwnerStoreUnavailable(StoreError):
    """The owner file cannot be used now: not created yet, locked or unreadable."""


class OwnerStoreNotImported(OwnerStoreUnavailable):
    """The owner file was never created; the import has not finished."""


def owner_path(path: Path | None = None) -> Path:
    return Path(path or os.environ.get("BOAT_CHAT_OWNER_DB") or memory_index.STATE_DIR / "data" / "boat_owner.sqlite")


def sidecar_path(path: Path | None = None) -> Path:
    """Records that an owner file was published, to tell "went missing" from "never created"."""
    target = owner_path(path)
    return target.with_name(target.stem + ".created")


def lock_path(path: Path | None = None) -> Path:
    target = owner_path(path)
    return target.with_name(target.stem + ".import.lock")


def _side(target: Path, suffix: str) -> Path:
    return target.with_name(target.name + suffix)


def _uri(target: Path, mode: str) -> str:
    return f"{target.resolve().as_uri()}?mode={mode}"


def is_damage(exc: BaseException) -> bool:
    """A damaged file.  Locks, permissions, full disks and constraint errors are not."""
    if not isinstance(exc, sqlite3.DatabaseError) or isinstance(exc, sqlite3.IntegrityError):
        return False
    message = str(exc).lower()
    if "could not decode to utf-8" in message or "unsupported file format" in message:
        return True
    code = getattr(exc, "sqlite_errorcode", None)  # Python 3.11+
    if code is not None:
        return (code & 0xFF) in (11, 26)  # SQLITE_CORRUPT, SQLITE_NOTADB
    return "malformed" in message or "not a database" in message


def _translate(exc: BaseException) -> StoreError:
    if isinstance(exc, StoreError):
        return exc
    if is_damage(exc):
        return OwnerStoreDamaged(f"owner data file is damaged: {exc}")
    if isinstance(exc, sqlite3.IntegrityError):
        return StoreError(f"owner data was not saved: {exc}")
    return OwnerStoreUnavailable(f"owner data file is unavailable: {exc}")


# --- normal opens -----------------------------------------------------------

_checked: set[tuple[str, int, int]] = set()
_check_lock = threading.Lock()


def _stat(target: Path) -> os.stat_result:
    try:
        found = target.stat()
    except FileNotFoundError:
        if _side(target, "-wal").exists() or _side(target, "-shm").exists():
            raise OwnerStoreDamaged("owner data file is missing but its -wal or -shm file remains") from None
        if sidecar_path(target).exists():
            raise OwnerStoreDamaged("owner data file went missing") from None
        raise OwnerStoreNotImported("owner data file has not been created yet") from None
    if found.st_size == 0:  # SQLite would treat this as a new empty database and write to it
        raise OwnerStoreDamaged("owner data file is empty (0 bytes)")
    return found


def _validate(target: Path) -> None:
    with contextlib.closing(sqlite3.connect(_uri(target, "ro"), uri=True, timeout=BUSY_TIMEOUT_SECONDS)) as conn:
        version = conn.execute("pragma user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise OwnerStoreUnavailable("owner data file was written by a newer release")
        if version != SCHEMA_VERSION:
            raise OwnerStoreDamaged("owner data file has no VesselStack schema version")
        if [row[0] for row in conn.execute("pragma quick_check")] != ["ok"]:
            raise OwnerStoreDamaged("owner data file failed quick_check")
        tables = {row[0] for row in conn.execute("select name from sqlite_master where type = 'table'")}
        if not set(REQUIRED_TABLES) <= tables:
            raise OwnerStoreDamaged("owner data file has lost a table")


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the published owner file.  Never creates, repairs or replaces it."""
    target = owner_path(path)
    conn = None
    try:
        found = _stat(target)
        key = (str(target), found.st_dev, found.st_ino)
        with _check_lock:  # one full check per process and file; failures are checked again
            if key not in _checked:
                _validate(target)
                with contextlib.suppress(OSError):
                    os.chmod(target, 0o600)
                _checked.add(key)
        conn = sqlite3.connect(_uri(target, "rw"), uri=True, timeout=BUSY_TIMEOUT_SECONDS)
        conn.row_factory = sqlite3.Row
        _migrate_schema(conn)
        conn.execute("pragma journal_mode=wal")
        conn.execute("pragma synchronous=full")
        return conn
    except (sqlite3.Error, OSError) as exc:
        if conn is not None:
            conn.close()
        error = _translate(exc)
        if error is exc:
            raise
        raise error from exc


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Add owner-owned recurrence fields exactly once, transactionally."""
    expected = {"interval_hours", "interval_days", "engine", "last_done_date", "last_done_hours", "due_hours"}
    marker = conn.execute("select value from owner_meta where key = 'owner_extensions_v1'").fetchone()
    columns = {row[1] for row in conn.execute("pragma table_info(maintenance_tasks)")}
    has_meters = conn.execute("select 1 from sqlite_master where type='table' and name='engine_meters'").fetchone()
    if marker and (not expected <= columns or not has_meters):
        raise OwnerStoreDamaged("owner extension data is missing after migration")
    if marker:
        return
    conn.execute("begin immediate")
    # Another starter may have completed the migration while this connection
    # was opening; the transaction makes the check and first DDL atomic.
    if conn.execute("select 1 from owner_meta where key = 'owner_extensions_v1'").fetchone():
        conn.commit()
        return
    additions = (
        ("interval_hours", "real"), ("interval_days", "integer"),
        ("engine", "text not null default ''"), ("last_done_date", "text"),
        ("last_done_hours", "real"), ("due_hours", "real"),
    )
    for name, declaration in additions:
        if name not in columns:
            conn.execute(f"alter table maintenance_tasks add column {name} {declaration}")
    conn.execute("create table if not exists engine_meters (engine text primary key, hours real not null, read_date text not null, updated_at integer not null)")
    conn.execute("insert or ignore into owner_meta(key,value) values('owner_extensions_v1', ?)",
                 (json.dumps({"columns": sorted(expected), "engine_meters": True}),))
    conn.commit()


@contextlib.contextmanager
def connection(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
    except StoreError:
        raise
    except sqlite3.Error as exc:
        if is_damage(exc):
            _checked.clear()  # check the file again before the next use
        raise _translate(exc) from exc
    finally:
        conn.close()


def state(path: Path | None = None) -> str:
    """ok, not_imported, damaged, missing or unavailable (no paths or contents)."""
    try:
        with connection(path) as conn:
            conn.execute("select 1 from owner_meta limit 1").fetchone()
        return "ok"
    except OwnerStoreNotImported:
        return "not_imported"
    except OwnerStoreDamaged:
        return "damaged" if owner_path(path).exists() else "missing"
    except StoreError:
        return "unavailable"


def import_report(path: Path | None = None) -> dict[str, Any]:
    """What the import recorded: its result, tables it could not read, earlier quarantines."""
    with connection(path) as conn:
        rows = dict(conn.execute("select key, value from owner_meta where key in "
                                 "('import_result', 'failed_tables', 'legacy_quarantined', 'legacy_check')").fetchall())
    return {key: json.loads(value) for key, value in rows.items()}


# --- import and carry forward ----------------------------------------------

def _log(message: str) -> None:
    print(f"owner store: {message}", file=sys.stderr, flush=True)


def startup() -> None:
    """Import before anything opens legacy.  A failure is logged and retried at the next start."""
    try:
        ensure_imported()
    except OwnerStoreDamaged as exc:
        _log(f"{exc}. It was left as found; see docs/BOAT_CHAT.md to recover it")
    except Exception as exc:
        _log(f"import did not finish ({type(exc).__name__}: {exc}); it is retried at the next start")


@contextlib.contextmanager
def _import_lock(target: Path) -> Iterator[None]:
    fd = os.open(lock_path(target), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + IMPORT_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OwnerStoreUnavailable("another process is still importing") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def ensure_imported(path: Path | None = None, legacy: Path | None = None) -> str:
    """Publish the owner file if it was never created; otherwise bring forward what an
    older release wrote to legacy.  Returns imported, synced or blocked."""
    target = owner_path(path)
    source = Path(legacy or memory_index.db_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    with _import_lock(target):
        if target.exists():
            if not sidecar_path(target).exists():  # a crash between publishing and writing it
                _write_sidecar(target)
            _carry_forward(target, source)
            return "synced"
        if sidecar_path(target).exists() or _side(target, "-wal").exists() or _side(target, "-shm").exists():
            _log("the owner data file is missing; nothing was created. See docs/BOAT_CHAT.md to recover it")
            return "blocked"
        _first_import(target, source)
        return "imported"


def _fsync(target: Path) -> None:
    fd = os.open(target, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_sidecar(target: Path) -> None:
    fd = os.open(sidecar_path(target), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.write(fd, b"An owner data file was created here. Keep this file.\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync(target.parent)


def _check_free_space(target: Path, source: Path) -> None:
    size = sum(item.stat().st_size for item in (source, _side(source, "-wal")) if item.exists())
    if shutil.disk_usage(target.parent).free < 2 * size:
        raise OwnerStoreUnavailable(f"not enough free space ({2 * size} bytes needed)")


def _true_flags(payload: str) -> dict[str, bool]:
    try:
        seen = json.loads(payload).get("seen") or {}
        return {str(name): True for name, value in seen.items() if value}
    except (ValueError, TypeError, AttributeError):
        return {}


def _read_legacy(source: Path, names: tuple[str, ...]) -> dict[str, Any] | None:
    """Read the named owner tables in one read transaction, without ever quarantining legacy.

    A table is returned whole or listed in ``failed``.  Only damage does that; any
    other error (locked, unreadable, I/O) is raised so nothing is published.
    """
    wal = _side(source, "-wal")
    exists = source.exists()
    if not exists or source.stat().st_size == 0:
        if not exists and not wal.exists():
            return None
        # Emptied, or only a -wal is left.  Opening it could delete the -wal, which may hold the only rows.
        return {"tables": {}, "failed": list(names), "marker": None, "inode": None, "check": "damaged"}
    conn = sqlite3.connect(_uri(source, "ro"), uri=True, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    try:
        result: dict[str, Any] = {"tables": {}, "failed": [], "marker": None, "inode": os.stat(source).st_ino,
                                  "check": "ok"}
        conn.execute("begin")
        try:
            present = {row[0] for row in conn.execute("select name from sqlite_master where type = 'table'")}
        except sqlite3.Error as exc:
            if not is_damage(exc):
                raise
            result.update(failed=list(names), check="damaged")
            return result
        for name in names:
            table = "telemetry_summaries" if name == "status_history" else name
            if table not in present:
                result["tables"][name] = []
                continue
            if name == "status_history":
                query = ("select key, payload, updated_at from telemetry_summaries "
                         "where category = 'status_history' order by rowid")
            else:
                query = f"select {', '.join(COLUMNS[name])} from {name} order by rowid"
            try:
                rows = [tuple(row) for row in conn.execute(query).fetchall()]
            except sqlite3.Error as exc:
                if not is_damage(exc):
                    raise
                result["failed"].append(name)
                continue
            if name == "status_history":
                rows = [(key, json.dumps(_true_flags(payload), sort_keys=True), updated) for key, payload, updated in rows]
            result["tables"][name] = rows
        try:
            if MARKER_TABLE in present:
                row = conn.execute(f"select value from {MARKER_TABLE} where key = 'generation'").fetchone()
                result["marker"] = row[0] if row else None
            if [row[0] for row in conn.execute("pragma quick_check")] != ["ok"]:
                result["check"] = "damaged"
        except sqlite3.Error as exc:
            if not is_damage(exc):
                raise
            result["check"] = "damaged"
        return result
    finally:
        conn.close()


def _content_hash(title: Any, due_date: Any, notes: Any, completed: Any) -> str:
    content = json.dumps([title, due_date or None, notes or "", 1 if completed else 0])
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _digest(rows: list[tuple]) -> tuple[int, str]:
    return len(rows), hashlib.sha256(repr(rows).encode("utf-8", "surrogatepass")).hexdigest()


def _build(temporary: Path, tables: dict[str, list[tuple]], meta: dict[str, Any], generation: str) -> None:
    """Write the new store into a temporary file and verify it against what was read."""
    os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    conn = sqlite3.connect(temporary, timeout=BUSY_TIMEOUT_SECONDS)
    try:
        conn.execute("pragma journal_mode=wal")
        conn.execute("pragma synchronous=full")
        conn.executescript(SCHEMA)
        conn.execute(f"pragma user_version={SCHEMA_VERSION}")
        columns = {**COLUMNS, "status_history": ("profile_fingerprint", "seen", "updated_at")}
        with conn:
            for name, rows in tables.items():
                marks = ",".join("?" for _ in columns[name])
                conn.executemany(f"insert into {name}({','.join(columns[name])}) values({marks})", rows)
            conn.executemany(
                "insert into legacy_map values(?,?,?,?)",
                [(generation, row[0], row[0], _content_hash(*row[1:5])) for row in tables.get("maintenance_tasks", [])],
            )
            conn.executemany("insert into owner_meta values(?,?)",
                             [(key, json.dumps(value)) for key, value in meta.items()])
        _verify(conn, tables, columns)
        conn.execute("pragma wal_checkpoint(truncate)")
    finally:
        conn.close()
    if _side(temporary, "-wal").exists() and _side(temporary, "-wal").stat().st_size:
        raise OwnerStoreUnavailable("the new owner data file could not be checkpointed")


def _verify(conn: sqlite3.Connection, tables: dict[str, list[tuple]], columns: dict[str, tuple[str, ...]]) -> None:
    for name, rows in tables.items():
        copied = [tuple(row) for row in conn.execute(f"select {', '.join(columns[name])} from {name} order by rowid")]
        if _digest(copied) != _digest(rows):
            raise OwnerStoreUnavailable(f"the copy of {name} does not match")
    if [row[0] for row in conn.execute("pragma integrity_check")] != ["ok"]:
        raise OwnerStoreUnavailable("the new owner data file failed integrity_check")


def _publish(temporary: Path, target: Path) -> None:
    _fsync(temporary)
    if target.exists():
        raise OwnerStoreUnavailable("an owner data file appeared during the import")
    os.rename(temporary, target)
    _fsync(target.parent)


def _first_import(target: Path, source: Path) -> None:
    temporary = target.with_name(target.name + ".import-tmp")
    for leftover in (temporary, _side(temporary, "-wal"), _side(temporary, "-shm")):
        leftover.unlink(missing_ok=True)  # an import that did not finish; we hold the lock
    _check_free_space(target, source)
    quarantined = sorted(item.name for item in source.parent.glob(source.name + ".corrupt-*")
                         if not item.name.endswith(("-wal", "-shm")))
    found = _read_legacy(source, (*COLUMNS, "status_history"))
    tables = found["tables"] if found else {}
    failed = found["failed"] if found else []
    if failed:
        result = "partial"
    elif quarantined and not any(tables.values()):
        result = "possible_earlier_loss"
    else:
        result = "imported" if found else "fresh"
    generation = uuid.uuid4().hex
    meta = {"import_result": result, "failed_tables": failed, "legacy_quarantined": quarantined,
            "legacy_check": found["check"] if found else "absent", "imported_at": int(time.time()),
            f"generation:{generation}": int(time.time())}
    _build(temporary, tables, meta, generation)
    _publish(temporary, target)
    _write_sidecar(target)
    if found and found["check"] == "ok":
        _write_marker(source, generation, found["inode"])
    counts = ", ".join(f"{name} {len(rows)}" for name, rows in tables.items())
    _log(f"created ({result}){': ' + counts if counts else ''}")
    if failed:
        _log(f"could not read these tables from the damaged older file: {', '.join(failed)}. Keep that file")
    if quarantined:
        _log(f"{len(quarantined)} quarantined .corrupt- file(s) exist beside the older file and were not imported"
             + ("; earlier owner data may have been lost" if result == "possible_earlier_loss" else ""))


def _write_marker(source: Path, generation: str, inode: int) -> None:
    """Tag the legacy file that was just read.  The only write made to legacy here."""
    try:
        with contextlib.closing(sqlite3.connect(_uri(source, "rw"), uri=True, timeout=BUSY_TIMEOUT_SECONDS,
                                                isolation_level=None)) as conn:
            if os.stat(source).st_ino != inode:
                return  # replaced since it was read: its ids mean other tasks
            conn.execute("begin immediate")
            conn.execute(f"create table if not exists {MARKER_TABLE} (key text primary key, value text not null)")
            conn.execute(f"insert or replace into {MARKER_TABLE} values('generation', ?)", (generation,))
            conn.execute("commit")
    except (sqlite3.Error, OSError) as exc:
        _log(f"could not mark the older file ({type(exc).__name__}); its tasks are compared again next time")


def _insert_task(conn: sqlite3.Connection, row: tuple, label: str = "") -> int:
    legacy_id, title, due_date, notes, completed, updated_at = row
    taken = conn.execute("select 1 from maintenance_tasks where id = ?", (legacy_id,)).fetchone()
    cursor = conn.execute(
        "insert into maintenance_tasks(id,title,due_date,notes,completed,updated_at) values(?,?,?,?,?,?)",
        (None if taken else legacy_id, title, due_date, (notes or "") + label, completed, updated_at),
    )
    return int(cursor.lastrowid)


def _map(conn: sqlite3.Connection, generation: str, legacy_id: int, task_id: int, digest: str) -> None:
    conn.execute("insert or replace into legacy_map values(?,?,?,?)", (generation, legacy_id, task_id, digest))


def _merge_known(conn: sqlite3.Connection, generation: str, rows: list[tuple]) -> int:
    """The same legacy file as before: its ids still mean the same tasks."""
    changes = 0
    for row in rows:
        legacy_id, title, due_date, notes, completed, updated_at = row
        digest = _content_hash(title, due_date, notes, completed)
        mapped = conn.execute("select task_id, content_hash from legacy_map where generation = ? and legacy_id = ?",
                              (generation, legacy_id)).fetchone()
        if mapped and mapped[1] == digest:
            continue
        current = conn.execute("select title,due_date,notes,completed,updated_at from maintenance_tasks where id = ?",
                               (mapped[0],)).fetchone() if mapped else None
        changes += 1
        if current is None:
            _map(conn, generation, legacy_id, _insert_task(conn, row), digest)
            continue
        task_id = mapped[0]
        current_notes = current[2] or ""
        labelled = current_notes.endswith(CONFLICT_LABEL)
        if labelled:
            current_notes = current_notes[:-len(CONFLICT_LABEL)]
        current_digest = _content_hash(current[0], current[1], current_notes, current[3])
        if current_digest == digest:  # the owner already made the same change
            pass
        elif current_digest == mapped[1] and updated_at >= current[4]:
            conn.execute("update maintenance_tasks set title=?,due_date=?,notes=?,completed=?,updated_at=? where id=?",
                         (title, due_date, (notes or "") + (CONFLICT_LABEL if labelled else ""), completed,
                          updated_at, task_id))
        else:  # changed in both places, or an older copy: keep the owner row
            task_id = _insert_task(conn, row, CONFLICT_LABEL)
        _map(conn, generation, legacy_id, task_id, digest)
    return changes


def _merge_unknown(conn: sqlite3.Connection, generation: str, rows: list[tuple]) -> int:
    """A recreated, restored or unmarked legacy file: ids mean nothing, so never update."""
    recorded: dict[str, set[int]] = {}
    for digest, task_id in conn.execute("select content_hash, task_id from legacy_map "
                                        "where task_id in (select id from maintenance_tasks)"):
        recorded.setdefault(digest, set()).add(task_id)
    used: set[int] = set()
    changes = 0
    for row in rows:
        legacy_id = row[0]
        digest = _content_hash(*row[1:5])
        free = recorded.get(digest, set()) - used  # one owner task per legacy row
        if free:
            task_id = legacy_id if legacy_id in free else min(free)
        else:
            task_id = _insert_task(conn, row)
            changes += 1
        used.add(task_id)
        _map(conn, generation, legacy_id, task_id, digest)
    return changes


def _merge_status(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    for fingerprint, seen, updated_at in rows:
        row = conn.execute("select seen from status_history where profile_fingerprint = ?", (fingerprint,)).fetchone()
        previous = json.loads(row[0]) if row else {}
        merged = {**previous, **json.loads(seen)}
        if not row or merged != previous:
            conn.execute("insert or replace into status_history values(?,?,?)",
                         (fingerprint, json.dumps(merged, sort_keys=True), updated_at))


def _carry_forward(target: Path, source: Path) -> None:
    """Bring forward maintenance tasks and status history an older release wrote to legacy."""
    found = _read_legacy(source, ("maintenance_tasks", "status_history"))
    if found is None or "maintenance_tasks" in found["failed"]:
        return
    marker = found["marker"]
    with connection(target) as conn:
        conn.isolation_level = None
        conn.execute("begin immediate")
        known = bool(marker) and conn.execute("select 1 from owner_meta where key = ?",
                                              (f"generation:{marker}",)).fetchone() is not None
        rows = found["tables"].get("maintenance_tasks", [])
        # A damaged file is never marked, so name its generation after its rows: repeats then add nothing.
        mark = not known and found["check"] == "ok"
        generation = marker if known else uuid.uuid4().hex if mark else "damaged-" + _digest(rows)[1]
        changes = (_merge_known if known else _merge_unknown)(conn, generation, rows)
        _merge_status(conn, found["tables"].get("status_history", []))
        if known or mark:
            conn.execute("insert or ignore into owner_meta values(?,?)",
                         (f"generation:{generation}", json.dumps(int(time.time()))))
        conn.execute("commit")
    if mark:  # after the owner side is committed; a crash here only repeats the matching
        _write_marker(source, generation, found["inode"])
    if changes:
        _log(f"brought forward {changes} maintenance change(s) from the older file")


# --- snapshots --------------------------------------------------------------

def snapshot_dir(path: Path | None = None) -> Path:
    return owner_path(path).parent / "snapshots"


def _snapshot_files(folder: Path) -> list[tuple[int, float, Path]]:
    """Every file with a snapshot name, newest sequence number first."""
    if folder.is_symlink():
        raise OwnerStoreUnavailable("the snapshots folder is a symbolic link; it is not used")
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        match = SNAPSHOT_NAME.fullmatch(name)
        if match:
            try:
                taken = calendar.timegm(time.strptime(match[2], "%Y%m%dT%H%M%SZ"))
            except ValueError:
                continue
            found.append((int(match[1]), float(taken), folder / name))
    return sorted(found, reverse=True)


def _snapshot_tasks(snapshot: Path) -> int | None:
    """The number of maintenance tasks in a snapshot that passes every check, else None."""
    try:
        if not stat.S_ISREG(os.lstat(snapshot).st_mode) or snapshot.stat().st_size == 0:
            return None
        with contextlib.closing(sqlite3.connect(_uri(snapshot, "ro") + "&immutable=1", uri=True)) as conn:
            if conn.execute("pragma user_version").fetchone()[0] != SCHEMA_VERSION:
                return None
            if [row[0] for row in conn.execute("pragma integrity_check")] != ["ok"]:
                return None
            tables = {row[0] for row in conn.execute("select name from sqlite_master where type = 'table'")}
            if not set(REQUIRED_TABLES) <= tables:
                return None
            marker = conn.execute("select 1 from owner_meta where key = 'owner_extensions_v1'").fetchone()
            if marker:
                columns = {row[1] for row in conn.execute("pragma table_info(maintenance_tasks)")}
                if not {"interval_hours", "interval_days", "engine", "last_done_date", "last_done_hours", "due_hours"} <= columns:
                    return None
                if "engine_meters" not in tables:
                    return None
            return int(conn.execute("select count(*) from maintenance_tasks").fetchone()[0])
    except (sqlite3.Error, OSError):
        return None


def _newest_usable(files: list[tuple[int, float, Path]]) -> tuple[int, float, Path] | None:
    return next((item for item in files if _snapshot_tasks(item[2]) is not None), None)


def _discard(temporary: Path) -> None:
    for leftover in (temporary, *(_side(temporary, suffix) for suffix in SIDE_SUFFIXES)):
        leftover.unlink(missing_ok=True)


def _prune_snapshots(folder: Path) -> None:
    """Keep the newest ones and the one with the most tasks.  A file that fails a
    check (damaged, or written by another release) is never removed or counted."""
    usable = []
    for sequence, _taken, snapshot in _snapshot_files(folder):
        tasks = _snapshot_tasks(snapshot)
        if tasks is not None:
            usable.append((sequence, tasks, snapshot))
    if len(usable) <= SNAPSHOT_KEEP:
        return
    most = max(usable, key=lambda item: (item[1], item[0]))  # tasks are never deleted: a drop means loss
    for item in usable[SNAPSHOT_KEEP:]:
        if item != most:
            item[2].unlink()
    _fsync(folder)


def take_snapshot(path: Path | None = None, now: float | None = None) -> dict[str, Any]:
    """Copy the owner file into ``snapshots/`` when a copy is due.  A source that
    fails its check is neither copied nor a reason to remove anything."""
    target = owner_path(path)
    folder = snapshot_dir(target)
    now = time.time() if now is None else now
    _stat(target)  # before the lock: a damaged or missing store creates nothing here
    with _import_lock(target):
        files = _snapshot_files(folder)
        newest = _newest_usable(files)
        if newest and abs(now - newest[1]) < SNAPSHOT_INTERVAL_SECONDS:
            return {"taken": None}
        try:
            _stat(target)
            _validate(target)
        except (sqlite3.Error, OSError) as exc:
            raise _translate(exc) from exc
        folder.mkdir(mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)
        _fsync(folder.parent)
        for leftover in folder.glob(SNAPSHOT_TEMPORARY + "*"):
            leftover.unlink()  # a snapshot that did not finish; we hold the lock
        _check_free_space(folder / "snapshot", target)
        temporary = folder / (SNAPSHOT_TEMPORARY + uuid.uuid4().hex)
        try:
            os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            with connection(target) as source, contextlib.closing(sqlite3.connect(temporary)) as copy:
                source.backup(copy)
                # One file with no -wal beside it, so it can be copied and renamed on its own.
                if copy.execute("pragma journal_mode=delete").fetchone()[0] != "delete":
                    raise OwnerStoreUnavailable("the snapshot could not be made a single file")
            tasks = _snapshot_tasks(temporary)
            if tasks is None:
                raise OwnerStoreUnavailable("the snapshot failed its check")
            _fsync(temporary)
            sequence = files[0][0] + 1 if files else 1
            name = f"owner-{sequence:06d}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))}.sqlite"
            os.rename(temporary, folder / name)
            _fsync(folder)
        finally:
            _discard(temporary)
        _prune_snapshots(folder)
    return {"taken": name, "tasks": tasks}


# --- status and recovery, for vesselstackctl --------------------------------

def inspect_state(path: Path | None = None) -> str:
    """ok, not_imported, damaged, missing, locked, newer_release or unavailable."""
    target = owner_path(path)
    try:
        _stat(target)
        _validate(target)
    except OwnerStoreNotImported:
        return "not_imported"
    except OwnerStoreDamaged:
        return "damaged" if target.exists() else "missing"
    except OwnerStoreUnavailable:
        return "newer_release"  # the only reason _validate gives for this
    except sqlite3.Error as exc:
        if is_damage(exc):
            return "damaged"
        return "locked" if "locked" in str(exc) or "busy" in str(exc) else "unavailable"
    except OSError:
        return "unavailable"
    return "ok"


def _iso(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def report(path: Path | None = None) -> dict[str, Any]:
    """State, import result and snapshots.  Counts only, never record contents."""
    state_now = inspect_state(path)
    import_result = None
    if state_now == "ok":
        with contextlib.suppress(StoreError, ValueError):
            import_result = import_report(path).get("import_result")
    snapshots = []
    try:
        for _sequence, taken, snapshot in _snapshot_files(snapshot_dir(path)):
            tasks = _snapshot_tasks(snapshot)
            snapshots.append({"name": snapshot.name, "taken_at": _iso(taken), "tasks": tasks,
                              "usable": tasks is not None})
    except (StoreError, OSError):
        snapshots = None
    return {"state": state_now, "import_result": import_result, "snapshots": snapshots}


def check_lines(path: Path | None = None, now: float | None = None) -> list[str]:
    """Lines for doctor.  FAIL only for a damaged or missing owner file."""
    found = report(path)
    state_now = found["state"]
    if state_now in ("damaged", "missing"):
        return [f"FAIL owner data file is {state_now}: tasks and chats cannot be read or saved.",
                "     Fix: sudo vesselstackctl owner-data recover"]
    if state_now != "ok":
        reason = {"not_imported": "has not been created yet (see the Boat Chat log)",
                  "locked": "is locked, so it was not checked",
                  "newer_release": "was written by a newer release, so it was not checked",
                  "unavailable": "cannot be read, so it was not checked"}[state_now]
        return [f"WARN owner data file {reason}"]
    lines = ["OK   owner data file passes its check"]
    if found["import_result"] in ("partial", "possible_earlier_loss"):
        lines.append(f"WARN owner data import result is {found['import_result']}: earlier records may be missing. "
                     "Keep the older files")
    hint = "The history indexer takes one a day; none is taken while TELEMETRY_INDEXER_ENABLE=false"
    try:
        newest = _newest_usable(_snapshot_files(snapshot_dir(path)))
    except (StoreError, OSError):
        newest = None
    if newest is None:
        lines.append(f"WARN no usable owner data snapshot yet. {hint}")
    elif abs((time.time() if now is None else now) - newest[1]) > SNAPSHOT_STALE_SECONDS:
        lines.append(f"WARN the newest owner data snapshot is dated {_iso(newest[1])}. {hint}")
    else:
        lines.append(f"OK   newest owner data snapshot: {_iso(newest[1])}")
    return lines


class RecoveryRefused(StoreError):
    """Recovery did not run.  Nothing was changed."""


def _choose_snapshot(target: Path, name: str | None) -> tuple[float, Path, int, int]:
    """The snapshot to put back: (taken, path, tasks, most tasks in any usable one)."""
    state_now = inspect_state(target)
    if state_now not in ("damaged", "missing"):
        raise RecoveryRefused({
            "ok": "the owner data file passes its check; there is nothing to recover",
            "not_imported": "no owner data file was ever created here; see the Boat Chat log",
            "locked": "the owner data file is locked; try again shortly",
            "newer_release": "the owner data file was written by a newer release; update VesselStack instead",
        }.get(state_now, "the owner data file cannot be read, and it is not known to be damaged"))
    if target.is_symlink() or any(_side(target, suffix).is_symlink() for suffix in SIDE_SUFFIXES):
        raise RecoveryRefused(f"the owner data file is a symbolic link; recover it by hand ({RECOVER_STEPS})")
    folder = snapshot_dir(target)
    files = _snapshot_files(folder)
    usable = []
    for _sequence, taken, snapshot in files:
        tasks = _snapshot_tasks(snapshot)
        if tasks is not None:
            usable.append((taken, snapshot, tasks))
    if name is not None:
        if not SNAPSHOT_NAME.fullmatch(name):
            raise RecoveryRefused("give the plain name of a snapshot, as owner-data status lists it")
        chosen = next((item for item in usable if item[1].name == name), None)
        if chosen is None:
            raise RecoveryRefused("that snapshot does not exist or does not pass its check")
    elif usable:
        chosen = usable[0]
    else:
        raise RecoveryRefused(f"there is no usable snapshot. Restore from a backup instead: {RECOVER_STEPS}")
    return (*chosen, max(item[2] for item in usable))


def recovery_plan(path: Path | None = None, name: str | None = None, now: float | None = None) -> list[str]:
    """What recover would do.  Changes nothing."""
    target = owner_path(path)
    taken, snapshot, tasks, most = _choose_snapshot(target, name)
    hours = ((time.time() if now is None else now) - taken) / 3600
    age = (f"about {hours / 24:.0f} days old" if hours >= 48 else f"about {hours:.0f} hours old" if hours >= 0
           else "dated later than this computer's clock")
    lines = [f"The owner data file is {inspect_state(target)}.",
             f"Snapshot: {snapshot.name}",
             f"Taken: {_iso(taken)}, {age}. Maintenance tasks in it: {tasks}.",
             "Everything added or changed after that time will be missing, and chats cleared since then return."]
    present = _present(target)
    if target in present:
        lines.append("The damaged file and its -wal and -shm files are kept in a damaged-* folder beside it.")
    elif present:
        lines.append("The -wal and -shm files left behind are kept in a damaged-* folder beside it.")
    if most > tasks:
        lines.append(f"WARNING: another snapshot holds more tasks ({most}). "
                     "List them with: sudo vesselstackctl owner-data status")
    return lines


def _present(target: Path) -> list[Path]:
    """The owner file and its side files that exist: what recover keeps."""
    return [item for item in (target, *(_side(target, suffix) for suffix in SIDE_SUFFIXES)) if item.exists()]


def _set_aside(target: Path) -> Path | None:
    """Move the damaged file and its side files into a new folder that is kept.

    All are linked into the folder before any is removed, so the folder holds the
    whole set.  The main file goes first: alone, it could pass as a healthy file
    with its newest rows missing."""
    present = _present(target)
    if not present:
        return None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    number = 1
    while True:
        folder = target.parent / (f"damaged-{stamp}" + ("" if number == 1 else f"-{number}"))
        try:
            folder.mkdir(mode=0o700)
            break
        except FileExistsError:
            number += 1
    for item in present:
        os.link(item, folder / item.name)
    _fsync(folder)
    _fsync(target.parent)
    for item in present:
        item.unlink()
        _fsync(target.parent)
    return folder


def recover(path: Path | None = None, name: str | None = None) -> dict[str, Any]:
    """Put a snapshot in place of a damaged or missing owner file.  The caller has
    stopped every writer.  Safe to run again after an interruption."""
    target = owner_path(path)
    temporary = target.with_name(target.name + ".recover-tmp")
    with _import_lock(target):
        _taken, snapshot, _tasks, _most = _choose_snapshot(target, name)
        _discard(temporary)  # an attempt that did not finish; we hold the lock
        try:
            _check_free_space(temporary, snapshot)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out, open(snapshot, "rb") as source:
                shutil.copyfileobj(source, out)
                out.flush()
                os.fsync(out.fileno())
            tasks = _snapshot_tasks(temporary)
            if tasks is None:
                raise RecoveryRefused("the copy of the snapshot failed its check; nothing was moved")
            # First, so an interruption reads as "went missing" and never as "not imported yet".
            if not sidecar_path(target).exists():
                _write_sidecar(target)
            kept = _set_aside(target)
            # Files may have moved now, so a failure here must not read as "nothing was changed".
            moved = f"The damaged files are kept in {kept.name}. " if kept else ""
            if any(_side(target, suffix).exists() for suffix in ("", *SIDE_SUFFIXES)):
                raise OwnerStoreUnavailable("a file appeared beside the owner data file, so the snapshot was not "
                                            f"put in place. {moved}Check that nothing is writing, then run recover again")
            try:
                os.rename(temporary, target)
                _fsync(target.parent)
            except OSError as exc:
                raise OwnerStoreUnavailable(f"the snapshot could not be put in place ({exc.strerror}). "
                                            f"{moved}Run recover again") from exc
        finally:
            _discard(temporary)
        _checked.clear()
        _validate(target)
    return {"snapshot": snapshot.name, "tasks": tasks, "kept": kept.name if kept else None}


def main(argv: list[str] | None = None) -> int:
    """Run by scripts/owner-data.sh, as the service user."""
    parser = argparse.ArgumentParser(description="Owner data status and recovery")
    parser.add_argument("action", choices=("status", "check", "plan", "recover"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--snapshot")
    args = parser.parse_args(argv)
    try:
        if args.action == "check":
            print("\n".join(check_lines()))
        elif args.action == "plan":
            print("\n".join(recovery_plan(name=args.snapshot)))
        elif args.action == "recover":
            done = recover(name=args.snapshot)
            print(f"Restored {done['snapshot']} ({done['tasks']} maintenance tasks).")
            if done["kept"]:
                print(f"The damaged files are kept in {done['kept']}.")
        else:
            found = report()
            if args.json:
                print(json.dumps(found, indent=2, sort_keys=True))
                return 0
            print(f"State: {found['state']}")
            print(f"Import result: {found['import_result'] or 'not available'}")
            if found["snapshots"] is None:
                print("Snapshots: cannot be listed")
            elif not found["snapshots"]:
                print("Snapshots: none")
            else:
                print("Snapshots, newest first:")
                for item in found["snapshots"]:
                    detail = f"{item['tasks']} tasks" if item["usable"] else "not usable"
                    print(f"  {item['name']}  {item['taken_at']}  {detail}")
    except RecoveryRefused as exc:
        print(f"Not recovered: {exc}. Nothing was changed.", file=sys.stderr)
        return 1
    except StoreError as exc:
        print(f"owner data: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError) as exc:  # the type only: a message can quote a record
        print(f"owner data: {args.action} failed ({type(exc).__name__}"
              + (f": {exc.strerror}" if isinstance(exc, OSError) else "") + ")", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
