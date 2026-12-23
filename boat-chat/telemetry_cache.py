#!/usr/bin/env python3
"""Materialized telemetry summaries for Boat Chat.

This is a compact cache of derived facts, not a raw telemetry mirror. InfluxDB
and Home Assistant remain the sources of truth.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import memory_index
from data_age import FUTURE_TOLERANCE_SECONDS
try:
    import profile_runtime
except ImportError:
    profile_runtime = None


DEFAULT_POWER_DB_PATH = memory_index.STATE_DIR / "data" / "power_tracking.sqlite"


def _configured_timezone() -> dt.tzinfo:
    name = os.environ.get("BOAT_TIMEZONE", "UTC")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


LOCAL_TZ = _configured_timezone()
POWER_MAX_GAP_SECONDS = 15 * 60


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or memory_index.db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma journal_mode=wal")
    conn.execute("pragma synchronous=normal")
    init_schema(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        create table if not exists telemetry_summaries (
            category text not null,
            key text not null,
            payload text not null,
            source text not null,
            updated_at integer not null,
            primary key (category, key)
        );
        create index if not exists telemetry_summaries_category_updated
            on telemetry_summaries(category, updated_at);
        """
    )
    conn.commit()


def power_db_path() -> Path:
    return Path(os.environ.get("BOAT_CHAT_POWER_DB", str(DEFAULT_POWER_DB_PATH)))


def connect_power(path: Path | None = None) -> sqlite3.Connection:
    target = path or power_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma journal_mode=wal")
    conn.execute("pragma synchronous=normal")
    conn.executescript(
        """
        create table if not exists power_observations (
            observed_at integer primary key,
            shore_power_state text,
            underway_state text,
            distance_from_dock_ft real,
            dock_radius_ft real,
            port_rpm real,
            starboard_rpm real,
            battery_power_w real,
            battery_current_a real,
            battery_voltage_v real,
            battery_soc_pct real,
            source_observed_at integer,
            source_timestamp_quality text not null default 'legacy_unverified'
            ,profile_fingerprint text
            ,engine_rpm_state_json text
        );
        create index if not exists power_observations_time
            on power_observations(observed_at);
        """
    )
    existing_columns = {
        str(row["name"])
        for row in conn.execute("pragma table_info(power_observations)").fetchall()
    }
    for column, declaration in {
        "underway_state": "text",
        "distance_from_dock_ft": "real",
        "dock_radius_ft": "real",
        "source_observed_at": "integer",
        "source_timestamp_quality": "text not null default 'legacy_unverified'",
        "profile_fingerprint": "text",
        "engine_rpm_state_json": "text",
    }.items():
        if column not in existing_columns:
            conn.execute(f"alter table power_observations add column {column} {declaration}")
    conn.commit()
    return conn


def _optional_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        if value in ("", None, "unknown", "unavailable"):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def put_power_observation(
    *,
    shore_power_state: str | None,
    underway_state: str | None = None,
    distance_from_dock_ft: Any = None,
    dock_radius_ft: Any = None,
    port_rpm: Any,
    starboard_rpm: Any,
    battery_power_w: Any,
    battery_current_a: Any,
    battery_voltage_v: Any,
    battery_soc_pct: Any,
    observed_at: int | None = None,
    source_observed_at: int | None = None,
    source_timestamp_quality: str | None = None,
    profile_fingerprint: str | None = None,
    engine_rpms: dict[str, Any] | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    timestamp = int(observed_at or time.time())
    source_timestamp = int(source_observed_at) if source_observed_at is not None else timestamp
    quality = str(source_timestamp_quality or ("verified" if source_observed_at is not None else "legacy_unverified"))
    if source_observed_at is None:
        quality = "legacy_unverified"
    if quality not in {"verified", "legacy_unverified"}:
        quality = "legacy_unverified"
    normalized_state = str(shore_power_state or "unknown").strip().lower()
    if normalized_state not in {"on", "off"}:
        normalized_state = "unknown"
    normalized_underway = str(underway_state or "unknown").strip().lower()
    if normalized_underway not in {"on", "off"}:
        normalized_underway = "unknown"
    observation = {
        "observed_at": timestamp,
        "shore_power_state": normalized_state,
        "underway_state": normalized_underway,
        "distance_from_dock_ft": _optional_float(distance_from_dock_ft),
        "dock_radius_ft": _optional_float(dock_radius_ft),
        "port_rpm": _optional_float(port_rpm),
        "starboard_rpm": _optional_float(starboard_rpm),
        "battery_power_w": _optional_float(battery_power_w),
        "battery_current_a": _optional_float(battery_current_a),
        "battery_voltage_v": _optional_float(battery_voltage_v),
        "battery_soc_pct": _optional_float(battery_soc_pct),
        "source_observed_at": source_timestamp,
        "source_timestamp_quality": quality,
        "profile_fingerprint": profile_fingerprint or (profile_runtime.current()["fingerprint"] if profile_runtime else None),
        "engine_rpm_state_json": (json.dumps({str(k): _optional_float(v) for k, v in engine_rpms.items()}, sort_keys=True) if engine_rpms is not None else None),
        "engine_rpms": {str(k): _optional_float(v) for k, v in (engine_rpms or {}).items()},
        "engine_state_explicit": engine_rpms is not None,
    }
    conn = connect_power(path)
    with conn:
        conn.execute(
            """
            insert into power_observations (
                observed_at, shore_power_state, underway_state, distance_from_dock_ft, dock_radius_ft,
                port_rpm, starboard_rpm,
                battery_power_w, battery_current_a, battery_voltage_v, battery_soc_pct,
                source_observed_at, source_timestamp_quality, profile_fingerprint, engine_rpm_state_json
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            on conflict(observed_at) do update set
                shore_power_state = excluded.shore_power_state,
                underway_state = excluded.underway_state,
                distance_from_dock_ft = excluded.distance_from_dock_ft,
                dock_radius_ft = excluded.dock_radius_ft,
                port_rpm = excluded.port_rpm,
                starboard_rpm = excluded.starboard_rpm,
                battery_power_w = excluded.battery_power_w,
                battery_current_a = excluded.battery_current_a,
                battery_voltage_v = excluded.battery_voltage_v,
                battery_soc_pct = excluded.battery_soc_pct,
                source_observed_at = excluded.source_observed_at,
                source_timestamp_quality = excluded.source_timestamp_quality
                ,profile_fingerprint = excluded.profile_fingerprint,
                engine_rpm_state_json = excluded.engine_rpm_state_json
            """,
            tuple(observation[key] for key in (
                "observed_at", "shore_power_state", "underway_state", "distance_from_dock_ft", "dock_radius_ft",
                "port_rpm", "starboard_rpm", "battery_power_w", "battery_current_a", "battery_voltage_v", "battery_soc_pct",
                "source_observed_at", "source_timestamp_quality", "profile_fingerprint", "engine_rpm_state_json",
            )),
        )
    conn.close()
    observation["observed_at_local"] = dt.datetime.fromtimestamp(timestamp, LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")
    observation["classification"] = classify_power_observation(observation)
    return observation


def classify_power_observation(observation: dict[str, Any], engine_rpm: float = 200.0) -> str:
    distance = _optional_float(observation.get("distance_from_dock_ft"))
    dock_radius = _optional_float(observation.get("dock_radius_ft"))
    beyond_dock_radius = (
        distance is not None
        and dock_radius is not None
        and dock_radius > 0
        and distance > dock_radius
    )
    underway = observation.get("underway_state") == "on"
    charge_proxy_off = observation.get("shore_power_state") == "off"
    if not (beyond_dock_radius or underway or charge_proxy_off):
        if observation.get("shore_power_state") == "on":
            return "charging_proxy_on_near_dock"
        return "shore_connection_unknown"
    dynamic = observation.get("engine_rpms")
    if isinstance(dynamic, dict) and observation.get("engine_state_explicit"):
        rpms = [_optional_float(value) for value in dynamic.values()]
        if any(value is None or value < 0 for value in rpms):
            return "engine_state_unknown"
        if any(value >= engine_rpm for value in rpms):
            return "engine_running"
        if _optional_float(observation.get("battery_power_w")) is None:
            return "battery_power_unknown"
        return "off_shore_engines_off"
    port_rpm = _optional_float(observation.get("port_rpm"))
    starboard_rpm = _optional_float(observation.get("starboard_rpm"))
    if port_rpm is None or starboard_rpm is None or port_rpm < 0 or starboard_rpm < 0:
        return "engine_state_unknown"
    if port_rpm >= engine_rpm or starboard_rpm >= engine_rpm:
        return "engine_running"
    if _optional_float(observation.get("battery_power_w")) is None:
        return "battery_power_unknown"
    return "off_shore_engines_off"


def prune_power_observations(
    *,
    keep_days: int = 400,
    now: int | None = None,
    path: Path | None = None,
) -> int:
    cutoff = int(now or time.time()) - max(1, int(keep_days)) * 86400
    conn = connect_power(path)
    with conn:
        cursor = conn.execute("delete from power_observations where observed_at < ?", (cutoff,))
    conn.close()
    return int(cursor.rowcount)


def power_tracking_summary(
    days: int = 30,
    *,
    now: int | None = None,
    path: Path | None = None,
    max_gap_seconds: int = POWER_MAX_GAP_SECONDS,
    profile_fingerprint: str | None = None,
) -> dict[str, Any]:
    end = int(now or time.time())
    start = end - max(1, int(days)) * 86400
    conn = connect_power(path)
    rows = [
        dict(row)
        for row in conn.execute(
            """
            select observed_at, source_observed_at, source_timestamp_quality, profile_fingerprint, shore_power_state, underway_state, distance_from_dock_ft, dock_radius_ft,
                   port_rpm, starboard_rpm, engine_rpm_state_json,
                   battery_power_w, battery_current_a, battery_voltage_v, battery_soc_pct
            from power_observations
            where observed_at >= ? and observed_at <= ?
            order by observed_at
            """,
            (start - max_gap_seconds, end),
        ).fetchall()
    ]
    total_count = int(conn.execute("select count(*) from power_observations").fetchone()[0])
    first_row = conn.execute("select min(observed_at) from power_observations").fetchone()
    conn.close()

    runtime = profile_runtime.current() if profile_runtime else {"fingerprint": None, "legacy": True}
    active_fp = profile_fingerprint or runtime["fingerprint"]
    allow_unfingerprinted = bool(runtime.get("legacy") and profile_fingerprint is None)
    visible_rows = [
        row for row in rows
        if int(row["observed_at"]) >= start
        and (row.get("profile_fingerprint") == active_fp or (allow_unfingerprinted and not row.get("profile_fingerprint")))
    ]
    for row in rows:
        try:
            row["engine_state_explicit"] = bool(row.get("engine_rpm_state_json"))
            row["engine_rpms"] = json.loads(row.get("engine_rpm_state_json") or "{}")
        except (TypeError, json.JSONDecodeError): row["engine_rpms"] = {}
    qualifying = [
        row for row in visible_rows
        if row.get("source_timestamp_quality") == "verified"
        and classify_power_observation(row) == "off_shore_engines_off"
    ]
    positive_wh = 0.0
    negative_wh = 0.0
    net_wh = 0.0
    covered_seconds = 0.0
    valid_intervals = 0
    skipped_gaps = 0
    source_barrier = False
    source_highwater: int | None = None
    for previous, current in zip(rows, rows[1:]):
        previous_ok = previous.get("profile_fingerprint") == active_fp or (allow_unfingerprinted and not previous.get("profile_fingerprint"))
        current_ok = current.get("profile_fingerprint") == active_fp or (allow_unfingerprinted and not current.get("profile_fingerprint"))
        if not (previous_ok and current_ok):
            # Retain mismatched rows as barriers: removing them would
            # accidentally integrate an interval across a profile switch.
            continue
        if previous.get("source_timestamp_quality") != "verified" or current.get("source_timestamp_quality") != "verified":
            continue
        previous_time = int(previous.get("source_observed_at") or previous["observed_at"])
        current_time = int(current.get("source_observed_at") or current["observed_at"])
        if current_time <= previous_time:
            # Repeated/stale source timestamps are retained as observations but
            # cannot represent elapsed time or add energy.
            source_barrier = True
            source_highwater = max(source_highwater or previous_time, previous_time, current_time)
            continue
        if source_highwater is not None and previous_time < source_highwater:
            source_barrier = True
            source_highwater = max(source_highwater, current_time)
            continue
        if source_barrier:
            if previous_time == source_highwater:
                source_barrier = False
            else:
                source_highwater = max(source_highwater or current_time, current_time)
                continue
        interval_start = max(previous_time, start)
        interval_end = min(current_time, end)
        seconds = interval_end - interval_start
        if seconds <= 0:
            continue
        if current_time - previous_time > max_gap_seconds:
            skipped_gaps += 1
            continue
        if (
            classify_power_observation(previous) != "off_shore_engines_off"
            or classify_power_observation(current) != "off_shore_engines_off"
        ):
            continue
        previous_power = float(previous["battery_power_w"])
        current_power = float(current["battery_power_w"])
        hours = seconds / 3600.0
        if previous_power * current_power < 0:
            # The sign flips inside the interval: with linear interpolation each
            # side is a triangle that ends at the zero crossing, not a trapezoid.
            span = abs(previous_power) + abs(current_power)
            positive_peak, negative_peak = max(previous_power, current_power), max(-previous_power, -current_power)
            positive_wh += 0.5 * positive_peak * (positive_peak / span) * hours
            negative_wh += 0.5 * negative_peak * (negative_peak / span) * hours
        else:
            positive_wh += (max(previous_power, 0.0) + max(current_power, 0.0)) * 0.5 * hours
            negative_wh += (max(-previous_power, 0.0) + max(-current_power, 0.0)) * 0.5 * hours
        net_wh += (previous_power + current_power) * 0.5 * hours
        covered_seconds += seconds
        valid_intervals += 1
        source_highwater = current_time

    first_timestamp = int(first_row[0]) if first_row and first_row[0] is not None else None
    latest = visible_rows[-1] if visible_rows else (rows[-1] if rows else None)
    if latest:
        latest = dict(latest)
        latest["classification"] = classify_power_observation(latest)
        latest["observed_at_local"] = dt.datetime.fromtimestamp(int(latest["observed_at"]), LOCAL_TZ).strftime(
            "%Y-%m-%d %H:%M %Z"
        )
    covered_hours = covered_seconds / 3600.0
    confidence = "none" if valid_intervals == 0 else "low" if covered_hours < 6 else "medium"
    return {
        "calculation_version": 2,
        "label": f"last {max(1, int(days))} days",
        "lookback_days": max(1, int(days)),
        "tracking_started_local": (
            dt.datetime.fromtimestamp(first_timestamp, LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")
            if first_timestamp is not None
            else None
        ),
        "observation_count": len(visible_rows),
        "verified_observation_count": sum(1 for row in visible_rows if row.get("source_timestamp_quality") == "verified"),
        "unverified_legacy_observation_count": sum(1 for row in visible_rows if row.get("source_timestamp_quality") != "verified"),
        "total_observation_count": total_count,
        "qualifying_sample_count": len(qualifying),
        "valid_interval_count": valid_intervals,
        "skipped_gap_count": skipped_gaps,
        "qualifying_coverage_hours": round(covered_hours, 3),
        "inferred_net_charge_wh": round(positive_wh, 3),
        "observed_net_discharge_wh": round(negative_wh, 3),
        "net_battery_energy_wh": round(net_wh, 3),
        "peak_inferred_charge_w": (
            round(max(max(float(row["battery_power_w"]), 0.0) for row in qualifying), 3) if qualifying else None
        ),
        "peak_observed_discharge_w": (
            round(max(max(-float(row["battery_power_w"]), 0.0) for row in qualifying), 3) if qualifying else None
        ),
        "latest_observation": latest,
        "confidence": confidence,
        "attribution": "inferred net solar or another uninstrumented charging source",
        "limitations": [
            "No dedicated solar-controller signal is present.",
            "The Home Assistant shore-power entity is a battery-charging proxy, not a physical AC-input sensor.",
            "Positive configured-battery power is counted only when underway, beyond the configured dock radius, or the charging proxy is off, with configured engines below 200 RPM.",
            "This is net battery charging after onboard loads, not gross panel production.",
            "Intervals longer than 15 minutes are excluded instead of interpolated.",
            "Legacy observations without verified source timestamps are retained for visibility but excluded from energy integration.",
        ],
    }


def power_tracking_status(path: Path | None = None) -> dict[str, Any]:
    target = path or power_db_path()
    if not target.exists():
        return {"path": str(target), "exists": False, "observations": 0}
    conn = connect_power(target)
    row = conn.execute(
        "select count(*) as count, min(observed_at) as first_at, max(observed_at) as last_at from power_observations"
    ).fetchone()
    conn.close()
    return {
        "path": str(target),
        "exists": True,
        "observations": int(row["count"] or 0),
        "first_observation_local": (
            dt.datetime.fromtimestamp(int(row["first_at"]), LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")
            if row["first_at"] is not None
            else None
        ),
        "last_observation_local": (
            dt.datetime.fromtimestamp(int(row["last_at"]), LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")
            if row["last_at"] is not None
            else None
        ),
    }


def last_cached_status() -> dict[str, Any] | None:
    """Read the last status without creating or migrating a cache on a live question."""
    try:
        uri = memory_index.db_path().resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute("select payload from telemetry_summaries where category = ? and key = ?",
                               ("latest_context", "boat_status")).fetchone()
            payload = json.loads(row[0]) if row else None
            return payload if isinstance(payload, dict) else None
    except (OSError, sqlite3.Error, ValueError):
        return None


def prior_power_observation(path: Path | None = None, profile_fingerprint: str | None = None,
                            legacy: bool = False) -> bool | None:
    """Return whether retained battery history proves prior reporting.

    This is deliberately read-only and does not initialize or migrate the
    power database. ``None`` means the history could not be inspected; it is
    different from an inspected database with no qualifying observation.
    Zero is a valid reading and therefore qualifies as reported data.
    """
    target = path or power_db_path()
    if not target.exists():
        return None
    try:
        uri = target.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute(
                """select 1 from power_observations
                   where (profile_fingerprint is ? or (? and profile_fingerprint is null))
                     and (battery_power_w is not null or battery_current_a is not null
                          or battery_voltage_v is not null or battery_soc_pct is not null)
                   limit 1""",
                (profile_fingerprint, legacy),
            ).fetchone()
            return bool(row)
    except (OSError, sqlite3.Error):
        return None


def record_status_history(
    profile_fingerprint: str,
    seen: dict[str, bool],
    *,
    path: Path | None = None,
) -> dict[str, bool]:
    """Keep prior reporting evidence when the sample and full index jobs overlap."""
    with contextlib.closing(connect(path)) as conn, conn:
        conn.execute("begin immediate")
        row = conn.execute("select payload from telemetry_summaries where category = ? and key = ?",
                           ("status_history", profile_fingerprint)).fetchone()
        previous = json.loads(row[0]).get("seen", {}) if row else {}
        merged = {**previous, **{key: True for key, value in seen.items() if value}}
        if merged != previous:
            conn.execute(
                """insert or replace into telemetry_summaries (category, key, payload, source, updated_at)
                   values (?, ?, ?, ?, ?)""",
                ("status_history", profile_fingerprint, json.dumps({"seen": merged}), "telemetry_indexer", int(time.time())),
            )
    return merged


def status_history(profile_fingerprint: str, *, path: Path | None = None) -> dict[str, bool]:
    """Return retained reporting evidence for one equipment profile."""
    target = path or memory_index.db_path()
    if not target.exists():
        return {}
    try:
        uri = target.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute("select payload from telemetry_summaries where category = ? and key = ?",
                               ("status_history", str(profile_fingerprint))).fetchone()
            payload = json.loads(row[0]) if row else {}
            return {str(name): bool(value) for name, value in (payload.get("seen") or {}).items()}
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {}


def put_summary(
    category: str,
    key: str,
    payload: dict[str, Any],
    *,
    source: str = "boat-chat",
    updated_at: int | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    now = int(updated_at or time.time())
    stored = dict(payload)
    stored.setdefault("cache", {})
    stored["cache"].update({"category": category, "key": key, "updated_at": now, "source": source})
    conn = connect(path)
    with conn:
        conn.execute(
            """
            insert into telemetry_summaries (category, key, payload, source, updated_at)
            values (?, ?, ?, ?, ?)
            on conflict(category, key) do update set
                payload = excluded.payload,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (category, key, json.dumps(stored, sort_keys=True), source, now),
        )
    conn.close()
    return stored


def get_summary(
    category: str,
    key: str,
    *,
    max_age_seconds: int | None = None,
    path: Path | None = None,
) -> dict[str, Any] | None:
    target = path or memory_index.db_path()
    if not target.exists():
        return None
    conn = connect(target)
    row = conn.execute(
        """
        select payload, updated_at
        from telemetry_summaries
        where category = ? and key = ?
        """,
        (category, key),
    ).fetchone()
    conn.close()
    if not row:
        return None
    updated_at = int(row["updated_at"])
    now = int(time.time())
    # A stamp from the future (clock stepped back, no RTC) is not evidence of freshness.
    future = updated_at - now > FUTURE_TOLERANCE_SECONDS
    if max_age_seconds is not None and (now - updated_at > max_age_seconds or future):
        return None
    try:
        payload = json.loads(row["payload"])
    except json.JSONDecodeError:
        return None
    payload.setdefault("cache", {})
    payload["cache"].update(
        {
            "hit": True,
            "category": category,
            "key": key,
            "updated_at": updated_at,
            "age_seconds": max(0, now - updated_at),
            **({"future_timestamp": True} if future else {}),
        }
    )
    return payload


def list_summaries(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or memory_index.db_path()
    if not target.exists():
        return []
    conn = connect(target)
    rows = conn.execute(
        """
        select category, key, source, updated_at
        from telemetry_summaries
        order by category, key
        """
    ).fetchall()
    conn.close()
    now = int(time.time())
    return [
        {
            "category": row["category"],
            "key": row["key"],
            "source": row["source"],
            "updated_at": row["updated_at"],
            "age_seconds": max(0, now - int(row["updated_at"])),
        }
        for row in rows
    ]


def prune_category(category: str, keep_keys: set[str], path: Path | None = None) -> int:
    conn = connect(path)
    if not keep_keys:
        with conn:
            cursor = conn.execute("delete from telemetry_summaries where category = ?", (category,))
        conn.close()
        return int(cursor.rowcount)

    placeholders = ",".join("?" for _ in keep_keys)
    params = [category, *sorted(keep_keys)]
    with conn:
        cursor = conn.execute(
            f"delete from telemetry_summaries where category = ? and key not in ({placeholders})",
            params,
        )
    conn.close()
    return int(cursor.rowcount)


def status(path: Path | None = None) -> dict[str, Any]:
    target = path or memory_index.db_path()
    summaries = list_summaries(target)
    return {
        "path": str(target),
        "exists": target.exists(),
        "summaries": len(summaries),
        "categories": sorted({item["category"] for item in summaries}),
        "items": summaries,
        "power_tracking": power_tracking_status(),
    }
