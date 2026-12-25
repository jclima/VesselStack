#!/usr/bin/env python3
"""Durable chat sessions, request audits, and answer feedback."""
from __future__ import annotations
import contextlib
import functools
import json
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
        rows = conn.execute("select id,title,due_date,notes,completed,updated_at from maintenance_tasks order by completed,due_date is null,due_date,id").fetchall()
    return [{**dict(row), "completed": bool(row["completed"])} for row in rows]

@_writes
def save_maintenance(payload: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    title = str(payload.get("title", "")).strip()[:160]
    if not title:
        raise ValueError("maintenance title is required")
    given = payload.get("due_date")  # null is no date: the task list sends it back as it got it
    due_date = str("" if given is None else given).strip()[:10] or None
    if due_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_date):
        raise ValueError("due_date must use YYYY-MM-DD")
    notes = str(payload.get("notes", "")).strip()[:1000]
    completed = 1 if payload.get("completed") is True else 0
    task_id = int(payload.get("id") or 0)
    now = int(time.time())
    with owner_store.connection(path) as conn:
        with conn:
            if task_id:
                result = conn.execute("update maintenance_tasks set title=?,due_date=?,notes=?,completed=?,updated_at=? where id=?", (title,due_date,notes,completed,now,task_id))
                if not result.rowcount:
                    raise ValueError("unknown maintenance task")
            else:
                task_id = int(conn.execute("insert into maintenance_tasks(title,due_date,notes,completed,updated_at) values(?,?,?,?,?)", (title,due_date,notes,completed,now)).lastrowid)
        row = conn.execute("select id,title,due_date,notes,completed,updated_at from maintenance_tasks where id=?", (task_id,)).fetchone()
    return {**dict(row), "completed": bool(row["completed"])}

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
