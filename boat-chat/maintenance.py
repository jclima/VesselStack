#!/usr/bin/env python3
"""Due-date and engine-hour maths for the owner's maintenance tasks.  No I/O."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Callable

from query_planner import LOCAL_TZ

SOON_HOURS = 25
SOON_DAYS = 14
# A reading older than this may have been overtaken by later running.
RECENT_SECONDS = 15 * 60
NO_SCHEDULE = "You have no maintenance schedule yet. Add tasks in the Boat Hub."
_RANK = {"overdue": 0, "soon": 1, "scheduled": 2}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or ""))
    except ValueError:
        return None


def _stamp(value: Any) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed


def read_time_text(value: Any) -> str:
    """When a reading was taken, in boat time.  A meter reading has a date only."""
    day = _date(value)
    if day:
        return f"{day.day} {day:%b %Y}"
    stamp = _stamp(value)
    if not stamp:
        return "time not reported"
    local = stamp.astimezone(LOCAL_TZ)
    return f"{local.day} {local:%b %Y %H:%M %Z}"


def engine_name(label: Any) -> str:
    text = str(label or "").strip() or "The"
    return text if "engine" in text.lower() or "motor" in text.lower() else f"{text} engine"


def engine_hours(
    engines: list[dict], live: dict[str, dict], cached: dict[str, dict], meters: dict[str, dict],
    run_seconds_since: Callable[[str, str], float | None], now: dt.datetime | None = None,
) -> dict[str, dict]:
    """Best known hours per engine: live Signal K, then the last value seen, then the owner's meter.

    A meter dated after the last Signal K value wins over it.  run_seconds_since returns
    None when there is no recorded engine speed to judge by.
    """
    current = now or dt.datetime.now(dt.timezone.utc)
    out: dict[str, dict] = {}
    for engine in engines:
        ident = engine["id"]
        entry: dict[str, Any] = {"label": engine.get("label") or ident, "hours": None, "read_at": None,
                                 "source": None, "estimate": False, "ran_since": None}
        out[ident] = entry
        reading, source = live.get(ident), "signalk"
        meter = meters.get(ident)
        if not reading:
            reading, source = cached.get(ident), "signalk_cached"
        last = cached.get(ident) or {}
        dropped = last.get("dropped_to")
        # A meter read on or after the day of the drop settles it.
        settled = bool(dropped is not None and meter
                       and str(meter.get("read_date") or "") >= str(last.get("dropped_on") or ""))
        if dropped is not None and not settled:
            entry["dropped_to"] = dropped
        # Signal K can go on serving, or we can have cached, a value older than the owner's reading.
        seen = _stamp((reading or {}).get("read_at"))
        metered = _date((meter or {}).get("read_date"))
        if seen and metered and (current - seen).total_seconds() > RECENT_SECONDS and metered > seen.astimezone(LOCAL_TZ).date():
            reading = None
        if settled:
            reading = None
        if reading:
            entry.update(hours=reading["hours"], read_at=reading.get("read_at"), source=source)
            stamp = _stamp(entry["read_at"])
            if stamp and (current - stamp).total_seconds() > RECENT_SECONDS:
                seconds = run_seconds_since(ident, entry["read_at"])
                entry["ran_since"] = None if seconds is None else seconds > 0
        elif meter:
            seconds = run_seconds_since(ident, meter["read_date"])
            added = round((seconds or 0) / 3600.0, 1)
            entry.update(hours=meter["hours"] + added, read_at=meter["read_date"], source="meter",
                         estimate=added > 0, ran_since=None if seconds is None else added > 0,
                         meter_hours=meter["hours"], added_hours=added)
    return out


def _evaluate(task: dict, hours: dict[str, dict], today: dt.date, weekly_hours: dict[str, float | None]) -> dict:
    engine = str(task.get("engine") or "")
    if not engine and len(hours) == 1:
        engine = next(iter(hours))
    reading = hours.get(engine) or {}
    due_at = _number(task.get("due_hours"))
    if due_at is None:
        last, interval = _number(task.get("last_done_hours")), _number(task.get("interval_hours"))
        due_at = last + interval if last is not None and interval is not None else None
    due_on = _date(task.get("due_date"))
    if due_on is None:
        last_date, days = _date(task.get("last_done_date")), _number(task.get("interval_days"))
        if last_date and days:
            due_on = last_date + dt.timedelta(days=int(days))
    current = reading.get("hours")
    remaining = round(due_at - current, 1) if due_at is not None and current is not None else None
    days_left = (due_on - today).days if due_on else None
    weekly = weekly_hours.get(engine) or 0
    weeks = remaining / weekly if remaining is not None and weekly > 0 else None
    if (remaining is not None and remaining < 0) or (days_left is not None and days_left < 0):
        status = "overdue"
    elif (remaining is not None and remaining <= SOON_HOURS) or (days_left is not None and days_left <= SOON_DAYS):
        status = "soon"
    elif remaining is not None or days_left is not None:
        status = "scheduled"
    else:
        status = None
    estimates = [value for value in (days_left, None if weeks is None else weeks * 7) if value is not None]
    return {
        **task, "engine_id": engine, "engine_label": reading.get("label") or engine,
        "due_at_hours": due_at, "engine_hours": current, "hours_remaining": remaining,
        "hours_read_at": reading.get("read_at"), "hours_source": reading.get("source"),
        "hours_estimate": bool(reading.get("estimate")), "hours_ran_since": reading.get("ran_since"),
        "meter_hours": reading.get("meter_hours"), "added_hours": reading.get("added_hours"),
        "weekly_hours": weekly or None, "weeks_remaining": weeks,
        "due_on": due_on.isoformat() if due_on else None, "days_remaining": days_left,
        "due_status": status, "days_estimate": min(estimates) if estimates else None,
        "hours_dropped_to": reading.get("dropped_to"),
    }


def schedule(tasks: list[dict], hours: dict[str, dict], today: dt.date, weekly_hours: dict[str, float | None]) -> dict:
    """Open tasks ranked overdue, then due soon, then by estimated days; unrankable ones listed apart."""
    ranked: list[dict] = []
    unranked: list[dict] = []
    for task in tasks:
        if task.get("completed"):
            continue
        item = _evaluate(task, hours, today, weekly_hours)
        (ranked if item["due_status"] else unranked).append(item)
    infinity = float("inf")
    ranked.sort(key=lambda item: (
        _RANK[item["due_status"]],
        infinity if item["days_estimate"] is None else item["days_estimate"],
        infinity if item["hours_remaining"] is None else item["hours_remaining"],
        item.get("id") or 0,
    ))
    by_hours, by_date = _split_next(ranked)
    return {"has_schedule": bool(ranked or unranked), "next": ranked[0] if ranked else None,
            "next_by_hours": by_hours, "next_by_date": by_date, "tasks": ranked, "unranked": unranked}


def _split_next(ranked: list[dict]) -> tuple[dict | None, dict | None]:
    """The next task by hours and the next by date, when no running rate can put them in one order."""
    hourly = min((item for item in ranked if item["hours_remaining"] is not None),
                 key=lambda item: item["hours_remaining"], default=None)
    dated = min((item for item in ranked if item["days_remaining"] is not None),
                key=lambda item: item["days_remaining"], default=None)
    if not hourly or not dated or hourly is dated or hourly["weekly_hours"]:
        return None, None
    return hourly, dated


_JOBS = {"oil": "oil", "impeller": "impeller"}


def narrow(sched: dict, question: str) -> tuple[dict, str | None]:
    """Keep the tasks for the engine or job the question names.

    Returns the schedule and, when nothing matches, what was asked for (the schedule is then whole).
    """
    lower = f" {question.lower()} ".replace("stbd", "starboard")
    engines = sched.get("engines") or {}
    named = set()
    if len(engines) > 1:
        for ident, entry in engines.items():
            words = {str(ident).lower(), str(entry.get("label") or "").lower()} - {""}
            if any(re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", lower) for word in words if not word.isdigit()):
                named.add(ident)
    jobs = [word for word in _JOBS if re.search(rf"\b{word}\b", lower)]
    if not (named or jobs) or not sched.get("has_schedule"):
        return sched, None

    def wanted(item: dict) -> bool:
        title = str(item.get("title") or "").lower()
        engine_ok = not named or item.get("engine_id") in named or any(str(engines[ident].get("label") or ident).lower() in title for ident in named)
        return engine_ok and all(re.search(rf"\b{word}\b", title) for word in jobs)

    tasks = [item for item in sched["tasks"] if wanted(item)]
    unranked = [item for item in sched["unranked"] if wanted(item)]
    if not (tasks or unranked):
        asked = [str(engines[ident].get("label") or ident).lower() + " engine" for ident in sorted(named)] + jobs
        return sched, " ".join(asked)
    by_hours, by_date = _split_next(tasks)
    return {**sched, "tasks": tasks, "unranked": unranked, "next": tasks[0] if tasks else None,
            "next_by_hours": by_hours, "next_by_date": by_date}, None


def hours_text(value: float) -> str:
    return f"{value:,.0f} h" if value == round(value) else f"{value:,.1f} h"


def _hours_sentence(item: dict) -> str:
    sentence = _hours_position(item)
    if item.get("hours_dropped_to") is not None:
        sentence += (f" Signal K now reports {hours_text(item['hours_dropped_to'])}, which is lower, so I kept the last "
                     "good value. If the engine or hour meter was replaced, enter the meter reading in the Boat Hub.")
    return sentence


def _hours_position(item: dict) -> str:
    name = engine_name(item["engine_label"])
    current, remaining = item["engine_hours"], item["hours_remaining"]
    when = read_time_text(item["hours_read_at"])
    left = f"{hours_text(remaining)} remain" if remaining >= 0 else f"it is overdue by {hours_text(-remaining)}"
    if item["hours_estimate"]:
        left = f"about {left}" if remaining >= 0 else f"it is overdue by about {hours_text(-remaining)}"
        return (f"{name} is at about {hours_text(current)} (estimate: your meter read {hours_text(item['meter_hours'])} "
                f"on {when}, plus {hours_text(item['added_hours'])} of recorded running since), so {left}.")
    if item["hours_ran_since"]:
        return (f"{name} read {hours_text(current)} as of {when}. It has run since then, so it has more hours now. "
                f"As of that reading, {left}.")
    if item["hours_source"] == "meter":
        unchecked = " No run history is available to check for later running." if item["hours_ran_since"] is None else ""
        return f"{name} was at {hours_text(current)} (your meter reading on {when}), so {left} as of then.{unchecked}"
    if item["hours_source"] == "signalk_cached":
        return f"{name} was at {hours_text(current)} (last read {when}), so {left} as of then."
    return f"{name} is at {hours_text(current)} (read {when}), so {left}."


def _describe(item: dict, heading: str = "Next") -> str:
    due = []
    if item["due_at_hours"] is not None:
        due.append(f"at {hours_text(item['due_at_hours'])}")
    if item["due_on"]:
        day = dt.date.fromisoformat(item["due_on"])
        days = item["days_remaining"]
        offset = f"overdue by {-days} days" if days < 0 else "today" if days == 0 else f"in {days} days"
        due.append(f"on {day.day} {day:%b %Y} ({offset})")
    text = f"{heading}: {item['title']}, due {' or '.join(due)}."
    if item["hours_remaining"] is not None:
        text += " " + _hours_sentence(item)
        weeks = item["weeks_remaining"]
        outrun = item["hours_ran_since"] and not item["hours_estimate"]
        if weeks is not None and weeks > 0 and not outrun:
            span = "less than a week" if weeks < 1 else f"about {weeks:.0f} week{'s' if round(weeks) != 1 else ''}"
            text += f" At your recent {hours_text(round(item['weekly_hours'], 1))} a week that is {span} (estimate)."
    elif item["due_at_hours"] is not None:
        text += f" I have no engine-hour reading for {engine_name(item['engine_label'])}." if item["engine_id"] else \
            " Choose its engine in the Boat Hub so I can compare hours."
    return text


def _why_unranked(item: dict) -> str:
    if item["due_at_hours"] is None:
        return f"{item['title']} (no due date, due hours or last-done value)"
    if not item["engine_id"]:
        return f"{item['title']} (no engine chosen)"
    return f"{item['title']} (due at {hours_text(item['due_at_hours'])}; I have no engine-hour reading for {engine_name(item['engine_label'])})"


def describe_next(sched: dict, *, fictional: bool = False) -> str:
    if not sched.get("has_schedule"):
        return NO_SCHEDULE
    lines = ["Example data, fictional."] if fictional else []
    first = sched.get("next")
    if first:
        by_hours, by_date = sched.get("next_by_hours"), sched.get("next_by_date")
        if by_hours and by_date:
            lines.append("I have no recent running rate, so I cannot say which of these comes first.")
            shown = [by_hours, by_date]
            lines.append(_describe(by_hours, "Next by engine hours"))
            lines.append(_describe(by_date, "Next by date"))
        else:
            shown = [first]
            lines.append(_describe(first))
        overdue = sum(item["due_status"] == "overdue" for item in sched["tasks"] if item not in shown)
        if overdue:
            lines.append(f"{overdue} other task{'s are' if overdue != 1 else ' is'} overdue.")
    else:
        lines.append("I cannot work out which task is next. Add what is missing in the Boat Hub.")
    if sched.get("unranked"):
        lines.append("Not ranked: " + "; ".join(_why_unranked(item) for item in sched["unranked"][:5]) + ".")
    return "\n".join(lines)
