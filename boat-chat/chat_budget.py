"""Opt-in daily token budget for hosted/answer-model provider calls.

BOAT_CHAT_DAILY_TOKEN_BUDGET (whole tokens) caps the tokens Boat Chat spends on
answer-model calls per boat-local day. 0 or empty turns the budget off. Boat Chat
has no per-model price table, so the budget counts tokens, not money: the
provider-reported usage when the response carries it, otherwise an estimate of
four characters per token over the prompt and the answer.

The day's total lives in $BOAT_CHAT_STATE_DIR/memory/chat-budget.json, written
atomically under a cross-process lock so it survives restarts. A damaged file is
quarantined (renamed *.corrupt-<UTC time>) and the day starts again from 0.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import threading
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import env_config
import memory_index

SETTING = "BOAT_CHAT_DAILY_TOKEN_BUDGET"
_LOCAL = threading.local()


def state_path() -> Path:
    return env_config.state_dir() / "memory" / "chat-budget.json"


def parse_budget(raw: Any) -> int:
    """Whole tokens; 0 (off) for empty, zero, negative or malformed values."""
    text = str(raw or "").strip()
    if not text:
        return 0
    if not (text.isascii() and text.isdigit()):
        print(f"Boat Chat: {SETTING} {text!r} is not a whole number; the daily budget is off.", file=sys.stderr)
        return 0
    return int(text)


def day_key(tz: Any = None, now: dt.datetime | None = None) -> str:
    zone = tz or ZoneInfo("UTC")
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(zone).date().isoformat()


def _read_unlocked(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeDecodeError):
        data = None
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("day"), str) or type(tokens) is not int or tokens < 0:
        try:
            moved = memory_index.quarantine_corrupt(path)
            print(f"Boat Chat: damaged {path.name} moved to {moved.name}; today's usage restarts at 0.", file=sys.stderr)
        except OSError:
            pass
        return {}
    return data


def used_today(tz: Any = None, now: dt.datetime | None = None, path: Path | None = None) -> int:
    target = path or state_path()
    with env_config.locked(target):
        data = _read_unlocked(target)
    return int(data["tokens"]) if data.get("day") == day_key(tz, now) else 0


def record(tokens: int, tz: Any = None, now: dt.datetime | None = None, path: Path | None = None) -> int:
    """Add tokens to today's total and return the new total."""
    target = path or state_path()
    today = day_key(tz, now)
    with env_config.locked(target):
        data = _read_unlocked(target)
        total = (int(data["tokens"]) if data.get("day") == today else 0) + max(0, int(tokens))
        env_config.atomic_write(target, json.dumps({"day": today, "tokens": total}) + "\n")
    return total


def exhausted(budget: int, tz: Any = None, now: dt.datetime | None = None, path: Path | None = None) -> bool:
    return budget > 0 and used_today(tz, now, path) >= budget


def estimate_tokens(*texts: Any) -> int:
    return max(1, sum(len(str(text or "")) for text in texts) // 4)


def usage_from_response(response: Any) -> int | None:
    """Total tokens from a provider JSON response, or None when it reports none."""
    if not isinstance(response, dict):
        return None

    def _int(value: Any) -> int | None:
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None

    usage = response.get("usage")
    if isinstance(usage, dict):
        for key in ("total_tokens", "totalTokens"):
            if _int(usage.get(key)) is not None:
                return _int(usage.get(key))
        for a, b in (("input_tokens", "output_tokens"), ("prompt_tokens", "completion_tokens"), ("inputTokens", "outputTokens")):
            if _int(usage.get(a)) is not None or _int(usage.get(b)) is not None:
                return (_int(usage.get(a)) or 0) + (_int(usage.get(b)) or 0)
    meta = response.get("usageMetadata")
    if isinstance(meta, dict) and _int(meta.get("totalTokenCount")) is not None:
        return _int(meta.get("totalTokenCount"))
    if _int(response.get("prompt_eval_count")) is not None or _int(response.get("eval_count")) is not None:
        return (_int(response.get("prompt_eval_count")) or 0) + (_int(response.get("eval_count")) or 0)
    return None


# Provider-reported usage is collected per thread while a provider call is in scope.
def begin_call() -> None:
    _LOCAL.reported = []


def note_response(response: Any) -> None:
    reported = getattr(_LOCAL, "reported", None)
    if reported is None:
        return
    tokens = usage_from_response(response)
    if tokens is not None:
        reported.append(tokens)


def metering() -> bool:
    """True between begin_call and end_call on this thread."""
    return getattr(_LOCAL, "reported", None) is not None


def in_flight() -> int:
    """Tokens reported so far by the metered call on this thread, not yet recorded."""
    return sum(getattr(_LOCAL, "reported", None) or [])


def note_estimate(tokens: int) -> None:
    """Add an estimate for one provider response that reported no usage."""
    if metering() and tokens > 0:
        _LOCAL.reported.append(int(tokens))


def end_call() -> int | None:
    reported = getattr(_LOCAL, "reported", None)
    _LOCAL.reported = None
    return sum(reported) if reported else None
