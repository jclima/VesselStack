#!/usr/bin/env python3
"""Durable chat sessions, request audits, and answer feedback."""
from __future__ import annotations
import contextlib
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
import owner_store

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

def normalize_session_id(value: Any) -> str:
    session_id = str(value or "").strip()
    return session_id if SESSION_ID_RE.fullmatch(session_id) else ""

StoreError = owner_store.StoreError
OwnerStoreDamaged = owner_store.OwnerStoreDamaged
OwnerStoreUnavailable = owner_store.OwnerStoreUnavailable
LEGACY_CUTOFF_COLUMNS = (("chat_sessions", "updated_at"), ("chat_requests", "created_at"), ("chat_feedback", "created_at"))
MAINTENANCE_COLUMNS = ("interval_hours", "interval_days", "engine", "last_done_date", "last_done_hours", "due_hours")
_TASK_COLUMNS = "id,title,due_date,notes,completed,updated_at," + ",".join(MAINTENANCE_COLUMNS)
_ENGINE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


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


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the owner file (``path``).  It is never created or replaced here."""
    return owner_store.connect(path)


def _legacy_path(path: Path | None, legacy_path: Path | None) -> Path | None:
    # An explicit owner path without a legacy path must never reach the default legacy file.
    return legacy_path or (memory_index.db_path() if path is None else None)


def _delete_legacy(legacy: Path | None, statements: list[tuple[str, str, tuple]]) -> None:
    """Apply a clear or prune to the chat rows still in the older file.  Never creates it."""
    if legacy is None or not legacy.exists():
        return
    with contextlib.closing(sqlite3.connect(f"{legacy.resolve().as_uri()}?mode=rw", uri=True, timeout=10)) as conn, conn:
        present = {row[0] for row in conn.execute("select name from sqlite_master where type = 'table'")}
        for table, sql, parameters in statements:
            if table in present:
                conn.execute(sql, parameters)


def get_session(session_id: str, path: Path | None = None) -> dict[str, Any]:
    session_id = normalize_session_id(session_id)
    if not session_id: return {"turns": [], "query_plan": {}}
    with owner_store.connection(path) as conn:
        row = conn.execute("select turns, query_plan from chat_sessions where session_id=?", (session_id,)).fetchone()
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
    with owner_store.connection(path) as conn, conn:
        conn.execute("insert into chat_sessions(session_id,turns,query_plan,updated_at) values(?,?,?,?) on conflict(session_id) do update set turns=excluded.turns,query_plan=excluded.query_plan,updated_at=excluded.updated_at", (session_id,json.dumps(turns),json.dumps(query_plan,default=str),int(time.time())))

@_writes
def clear_session(session_id: str, path: Path | None = None, legacy_path: Path | None = None) -> None:
    session_id = normalize_session_id(session_id)
    if not session_id: return
    statement = ("chat_sessions", "delete from chat_sessions where session_id=?", (session_id,))
    failures = []
    # Both copies are attempted; a clear only succeeds when the chat is gone from both.
    try:
        with owner_store.connection(path) as conn, conn:
            conn.execute(statement[1], statement[2])
    except StoreError as exc:
        failures.append(exc)
    try:
        _delete_legacy(_legacy_path(path, legacy_path), [statement])
    except sqlite3.Error as exc:
        failures.append(StoreError(f"the older copy of this chat was not cleared: {exc}"))
    if failures:
        raise failures[0]

@_writes
def record_request(request_id: str, session_id: str, question_hash: str, query_plan: dict[str, Any], context_profile: dict[str, Any], elapsed_ms: int, outcome: str, path: Path | None = None) -> None:
    with owner_store.connection(path) as conn, conn:
        conn.execute("insert or replace into chat_requests values(?,?,?,?,?,?,?,?)",(request_id,normalize_session_id(session_id) or None,question_hash,json.dumps(query_plan,default=str),json.dumps(context_profile,default=str),elapsed_ms,outcome,int(time.time())))

@_writes
def record_feedback(request_id: str, session_id: str, rating: str, note: str = "", path: Path | None = None) -> None:
    if rating not in {"helpful","incomplete","wrong"}: raise ValueError("rating must be helpful, incomplete, or wrong")
    with owner_store.connection(path) as conn, conn:
        if not conn.execute("select 1 from chat_requests where request_id=?", (request_id[:64],)).fetchone():
            raise ValueError("unknown request_id")
        conn.execute("insert into chat_feedback(request_id,session_id,rating,note,created_at) values(?,?,?,?,?)",(request_id[:64],normalize_session_id(session_id) or None,rating,note[:1000],int(time.time())))

def status(path: Path | None = None) -> dict[str, int]:
    with owner_store.connection(path) as conn:
        return {name:int(conn.execute(f"select count(*) from {name}").fetchone()[0]) for name in ("chat_sessions","chat_requests","chat_feedback")}

def list_maintenance(path: Path | None = None) -> list[dict[str, Any]]:
    with owner_store.connection(path) as conn:
        rows = conn.execute(f"select {_TASK_COLUMNS} from maintenance_tasks order by completed,due_date is null,due_date,id").fetchall()
    return [{**dict(row), "completed": bool(row["completed"])} for row in rows]

def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()

def _number(value: Any, name: str, low: float, high: float) -> float | None:
    if _text(value) == "": return None
    try: number = float("nan") if isinstance(value, bool) else float(value)
    except (TypeError, ValueError, OverflowError): number = float("nan")
    if not (math.isfinite(number) and low <= number <= high): raise ValueError(f"{name} must be a number from {low:g} to {high:g}")
    return number

def _date(value: Any, name: str) -> str | None:
    text = _text(value)
    if not text: return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text): raise ValueError
        dt.date.fromisoformat(text)
    except ValueError: raise ValueError(f"{name} must use YYYY-MM-DD") from None
    return text

def _engine(value: Any) -> str:
    text = _text(value)
    if text and not _ENGINE_RE.fullmatch(text): raise ValueError("engine must be an engine id from the boat profile")
    return text

def _task_field(name: str, value: Any) -> Any:
    if name == "title": return _text(value)[:160]
    if name == "notes": return _text(value)[:1000]
    if name == "completed": return 1 if value is True else 0
    if name == "due_date":
        text = _text(value)[:10] or None
        if text and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text): raise ValueError("due_date must use YYYY-MM-DD")
        return text
    if name == "engine": return _engine(value)
    if name == "last_done_date": return _date(value, name)
    if name == "interval_days":
        number = _number(value, name, 1, 36500)
        if number is not None and number != int(number): raise ValueError("interval_days must be a whole number of days")
        return None if number is None else int(number)
    return _number(value, name, 0, 1_000_000)

@_writes
def save_maintenance(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Create or update a task.  On update a missing key keeps its stored value; null or "" clears it."""
    task_id = int(payload.get("id") or 0)
    names = [name for name in ("title", "due_date", "notes", "completed", *MAINTENANCE_COLUMNS) if not task_id or name in payload]
    values = {name: _task_field(name, payload.get(name)) for name in names}
    if "title" in values and not values["title"]:
        raise ValueError("maintenance title is required")
    values["updated_at"] = int(time.time())
    columns = list(values)
    with owner_store.connection(path) as conn:
        with conn:
            if task_id:
                result = conn.execute(f"update maintenance_tasks set {','.join(f'{name}=?' for name in columns)} where id=?", [*values.values(), task_id])
                if not result.rowcount:
                    raise ValueError("unknown maintenance task")
            else:
                task_id = int(conn.execute(f"insert into maintenance_tasks({','.join(columns)}) values({','.join('?' for _ in columns)})", list(values.values())).lastrowid)
        row = conn.execute(f"select {_TASK_COLUMNS} from maintenance_tasks where id=?", (task_id,)).fetchone()
    return {**dict(row), "completed": bool(row["completed"])}

def list_engine_meters(path: Path | None = None) -> dict[str, dict[str, Any]]:
    with owner_store.connection(path) as conn:
        rows = conn.execute("select engine,hours,read_date from engine_meters").fetchall()
    return {row["engine"]: {"hours": float(row["hours"]), "read_date": row["read_date"]} for row in rows}

@_writes
def save_engine_meter(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    engine = _engine(payload.get("engine"))
    hours = _number(payload.get("hours"), "hours", 0, 1_000_000)
    read_date = _date(payload.get("read_date"), "read_date")
    if not engine or hours is None or not read_date: raise ValueError("engine, hours and read_date are required")
    if dt.date.fromisoformat(read_date) > dt.date.today() + dt.timedelta(days=1): raise ValueError("read_date cannot be in the future")
    with owner_store.connection(path) as conn, conn:
        conn.execute("insert into engine_meters(engine,hours,read_date,updated_at) values(?,?,?,?) on conflict(engine) do update set hours=excluded.hours,read_date=excluded.read_date,updated_at=excluded.updated_at", (engine, hours, read_date, int(time.time())))
    return {"engine": engine, "hours": hours, "read_date": read_date}

@_writes
def prune(older_than_days: int = 180, path: Path | None = None, now: float | None = None,
          legacy_path: Path | None = None) -> dict[str, int]:
    """Delete chat sessions, request audits and feedback older than the cutoff.

    Maintenance tasks are owner data and are never pruned.  The same cutoff applies
    to the chat rows still in the older file.  Both are attempted; the counts are
    those of the owner file.
    """
    cutoff = int((time.time() if now is None else now) - max(1, int(older_than_days)) * 86400)
    statements = [(table, f"delete from {table} where {column} < ?", (cutoff,))
                  for table, column in LEGACY_CUTOFF_COLUMNS]
    removed: dict[str, int] = {}
    failures = []
    try:
        with owner_store.connection(path) as conn, conn:
            removed = {table: conn.execute(sql, parameters).rowcount for table, sql, parameters in statements}
    except StoreError as exc:
        failures.append(exc)
    try:
        _delete_legacy(_legacy_path(path, legacy_path), statements)
    except sqlite3.Error as exc:
        failures.append(StoreError(f"older chat rows were not pruned: {exc}"))
    if failures:
        raise failures[0]
    return removed
