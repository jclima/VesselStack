#!/usr/bin/env python3
"""Durable chat sessions, request audits, and answer feedback."""
from __future__ import annotations
import datetime as dt
import functools
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any
import memory_index

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

def normalize_session_id(value: Any) -> str:
    session_id = str(value or "").strip()
    return session_id if SESSION_ID_RE.fullmatch(session_id) else ""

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
    create table if not exists engine_meters (
        engine text primary key, hours real not null, read_date text not null, updated_at integer not null
    );
"""

# Added after 0.19.1.  Older code ignores them.
MAINTENANCE_COLUMNS = {
    "interval_hours": "real",
    "interval_days": "integer",
    "engine": "text not null default ''",
    "last_done_date": "text",
    "last_done_hours": "real",
    "due_hours": "real",
}
_TASK_COLUMNS = "id,title,due_date,notes,completed,updated_at," + ",".join(MAINTENANCE_COLUMNS)
# The boat profile's engine id rule, so every configured engine can be chosen.
_ENGINE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


class StoreError(sqlite3.Error):
    """A session/maintenance write failed (locked, full, damaged).  Callers may catch
    this (or sqlite3.Error) and carry on; a finished answer should still be returned."""


def _writes(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except StoreError:
            raise
        except sqlite3.Error as exc:
            raise StoreError(f"{func.__name__} failed: {exc}") from exc
    return wrapper


def _migrate(conn: sqlite3.Connection) -> None:
    have = {row[1] for row in conn.execute("pragma table_info(maintenance_tasks)")}
    for name, declaration in MAINTENANCE_COLUMNS.items():
        if name in have:
            continue
        try:
            conn.execute(f"alter table maintenance_tasks add column {name} {declaration}")
        except sqlite3.OperationalError as exc:
            # Boat Chat and the Telegram worker may upgrade the file at the same time.
            if "duplicate column name" not in str(exc).lower():
                raise


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the store.  A damaged file is renamed to <name>.corrupt-<UTC time> and recreated."""
    target = path or memory_index.db_path()
    conn = memory_index.connect(target, timeout=10)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
        return conn
    except sqlite3.DatabaseError as exc:
        conn.close()
        if not memory_index.is_corruption(exc):
            raise
    memory_index.quarantine_corrupt(target)
    conn = memory_index.connect(target, timeout=10)
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn

def get_session(session_id: str, path: Path | None = None) -> dict[str, Any]:
    session_id = normalize_session_id(session_id)
    if not session_id: return {"turns": [], "query_plan": {}}
    conn = connect(path); row = conn.execute("select turns, query_plan from chat_sessions where session_id=?", (session_id,)).fetchone(); conn.close()
    if not row: return {"turns": [], "query_plan": {}}
    try: turns = json.loads(row["turns"])
    except Exception: turns = []
    try: plan = json.loads(row["query_plan"] or "{}")
    except Exception: plan = {}
    return {"turns": turns[-8:] if isinstance(turns, list) else [], "query_plan": plan if isinstance(plan, dict) else {}}

@_writes
def append_exchange(session_id: str, message: str, answer: str, query_plan: dict[str, Any], path: Path | None = None) -> None:
    session_id = normalize_session_id(session_id)
    if not session_id: return
    current = get_session(session_id, path)
    turns = (current["turns"] + [{"role":"user","content":message[:4000]}, {"role":"assistant","content":answer[:4000]}])[-8:]
    conn = connect(path)
    with conn:
        conn.execute("insert into chat_sessions(session_id,turns,query_plan,updated_at) values(?,?,?,?) on conflict(session_id) do update set turns=excluded.turns,query_plan=excluded.query_plan,updated_at=excluded.updated_at", (session_id,json.dumps(turns),json.dumps(query_plan,default=str),int(time.time())))
    conn.close()

@_writes
def clear_session(session_id: str, path: Path | None = None) -> None:
    session_id = normalize_session_id(session_id)
    if not session_id: return
    conn=connect(path)
    with conn: conn.execute("delete from chat_sessions where session_id=?",(session_id,))
    conn.close()

@_writes
def record_request(request_id: str, session_id: str, question_hash: str, query_plan: dict[str, Any], context_profile: dict[str, Any], elapsed_ms: int, outcome: str, path: Path | None = None) -> None:
    conn=connect(path)
    with conn: conn.execute("insert or replace into chat_requests values(?,?,?,?,?,?,?,?)",(request_id,normalize_session_id(session_id) or None,question_hash,json.dumps(query_plan,default=str),json.dumps(context_profile,default=str),elapsed_ms,outcome,int(time.time())))
    conn.close()

@_writes
def record_feedback(request_id: str, session_id: str, rating: str, note: str = "", path: Path | None = None) -> None:
    if rating not in {"helpful","incomplete","wrong"}: raise ValueError("rating must be helpful, incomplete, or wrong")
    conn=connect(path)
    if not conn.execute("select 1 from chat_requests where request_id=?", (request_id[:64],)).fetchone():
        conn.close(); raise ValueError("unknown request_id")
    with conn: conn.execute("insert into chat_feedback(request_id,session_id,rating,note,created_at) values(?,?,?,?,?)",(request_id[:64],normalize_session_id(session_id) or None,rating,note[:1000],int(time.time())))
    conn.close()

def status(path: Path | None = None) -> dict[str, int]:
    conn=connect(path)
    result={name:int(conn.execute(f"select count(*) from {name}").fetchone()[0]) for name in ("chat_sessions","chat_requests","chat_feedback")}
    conn.close(); return result

def list_maintenance(path: Path | None = None) -> list[dict[str, Any]]:
    conn = connect(path)
    rows = conn.execute(f"select {_TASK_COLUMNS} from maintenance_tasks order by completed,due_date is null,due_date,id").fetchall()
    conn.close()
    return [{**dict(row), "completed": bool(row["completed"])} for row in rows]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any, name: str, low: float, high: float) -> float | None:
    if _text(value) == "":
        return None
    try:
        number = float("nan") if isinstance(value, bool) else float(value)
    except (TypeError, ValueError, OverflowError):
        number = float("nan")
    if not (math.isfinite(number) and low <= number <= high):
        raise ValueError(f"{name} must be a number from {low:g} to {high:g}")
    return number


def _date(value: Any, name: str) -> str | None:
    text = _text(value)
    if not text:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise ValueError
        dt.date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{name} must use YYYY-MM-DD") from None
    return text


def _engine(value: Any) -> str:
    text = _text(value)
    if text and not _ENGINE_RE.fullmatch(text):
        raise ValueError("engine must be an engine id from the boat profile")
    return text


def _task_field(name: str, value: Any) -> Any:
    if name == "title":
        return _text(value)[:160]
    if name == "notes":
        return _text(value)[:1000]
    if name == "completed":
        return 1 if value is True else 0
    if name == "due_date":
        # The pre-0.20 rule, unchanged, so a saved task can always be saved again.
        text = _text(value)[:10] or None
        if text and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise ValueError("due_date must use YYYY-MM-DD")
        return text
    if name == "engine":
        return _engine(value)
    if name == "last_done_date":
        return _date(value, name)
    if name == "interval_days":
        number = _number(value, name, 1, 36500)
        if number is not None and number != int(number):
            raise ValueError("interval_days must be a whole number of days")
        return None if number is None else int(number)
    return _number(value, name, 0, 1_000_000)


_EDITABLE = ("title", "due_date", "notes", "completed", *MAINTENANCE_COLUMNS)


@_writes
def save_maintenance(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Create or update a task.  On update a missing key keeps its stored value; null or "" clears it."""
    task_id = int(payload.get("id") or 0)
    names = [name for name in _EDITABLE if not task_id or name in payload]
    values = {name: _task_field(name, payload.get(name)) for name in names}
    if "title" in values and not values["title"]:
        raise ValueError("maintenance title is required")
    values["updated_at"] = int(time.time())
    columns = list(values)
    conn = connect(path)
    try:
        with conn:
            if task_id:
                assignments = ",".join(f"{name}=?" for name in columns)
                result = conn.execute(f"update maintenance_tasks set {assignments} where id=?", [*values.values(), task_id])
                if not result.rowcount:
                    raise ValueError("unknown maintenance task")
            else:
                marks = ",".join("?" for _ in columns)
                task_id = int(conn.execute(f"insert into maintenance_tasks({','.join(columns)}) values({marks})", list(values.values())).lastrowid)
        row = conn.execute(f"select {_TASK_COLUMNS} from maintenance_tasks where id=?", (task_id,)).fetchone()
    finally:
        conn.close()
    return {**dict(row), "completed": bool(row["completed"])}


def list_engine_meters(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The owner's own hour-meter readings, one per engine."""
    conn = connect(path)
    rows = conn.execute("select engine,hours,read_date from engine_meters").fetchall()
    conn.close()
    return {row["engine"]: {"hours": float(row["hours"]), "read_date": row["read_date"]} for row in rows}


@_writes
def save_engine_meter(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    engine = _engine(payload.get("engine"))
    hours = _number(payload.get("hours"), "hours", 0, 1_000_000)
    read_date = _date(payload.get("read_date"), "read_date")
    if not engine or hours is None or not read_date:
        raise ValueError("engine, hours and read_date are required")
    # One day of slack for the boat's time zone being ahead of the host clock.
    if dt.date.fromisoformat(read_date) > dt.date.today() + dt.timedelta(days=1):
        raise ValueError("read_date cannot be in the future")
    conn = connect(path)
    try:
        with conn:
            conn.execute(
                "insert into engine_meters(engine,hours,read_date,updated_at) values(?,?,?,?) "
                "on conflict(engine) do update set hours=excluded.hours,read_date=excluded.read_date,updated_at=excluded.updated_at",
                (engine, hours, read_date, int(time.time())),
            )
    finally:
        conn.close()
    return {"engine": engine, "hours": hours, "read_date": read_date}

@_writes
def prune(older_than_days: int = 180, path: Path | None = None, now: float | None = None) -> dict[str, int]:
    """Delete chat sessions, request audits and feedback older than the cutoff.

    Maintenance tasks are owner data and are never pruned.
    """
    cutoff = int((time.time() if now is None else now) - max(1, int(older_than_days)) * 86400)
    conn = connect(path)
    try:
        with conn:
            removed = {
                "chat_sessions": conn.execute("delete from chat_sessions where updated_at < ?", (cutoff,)).rowcount,
                "chat_requests": conn.execute("delete from chat_requests where created_at < ?", (cutoff,)).rowcount,
                "chat_feedback": conn.execute("delete from chat_feedback where created_at < ?", (cutoff,)).rowcount,
            }
    finally:
        conn.close()
    return removed
