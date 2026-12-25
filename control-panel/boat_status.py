"""The Control Panel's short view of Boat Chat's status: one loopback read, then one strict mapping.

Nothing from Boat Chat is passed through except short labels and reasons, and those are replaced when they
could hold a position, a vessel identity, a token or a raw error. Anything missing, malformed or old is
never reported as clear."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import re
import socket
import threading
import time
from typing import Any, Iterable

TIMEOUT_SECONDS = 3.0
MAX_BYTES = 256 * 1024
MAX_AGE_SECONDS = 600  # boat-chat/data_age.py FRESH_SECONDS; a test keeps them equal
MAX_ITEMS = 10
SEVERITY_ORDER = {"warning": 0, "unknown": 1, "notice": 2}  # boat-chat/status_model.py order
CLEAR_CONDITION = "No reported issues"           # boat-chat/status_model.py condition strings;
ATTENTION_CONDITION = "Needs attention"          # a test keeps them equal
NO_CHECKS_CONDITION = "Nothing is being checked yet"
GENERIC_LABEL = "Boat check"
GENERIC_REASON = "Open Boat Chat for details."
PROFILE_LABEL = "Boat profile"
PROFILE_REASON = "Finish or review your boat profile."
# Deliberately broad: a false match only swaps a sentence for GENERIC_REASON.
PRIVATE_TEXT = re.compile(
    r"-?\d{1,3}\.\d{4,}"                                   # decimal degrees
    r"|-?\d{1,3}\.\d+\s*[,;/ ]\s*-?\d{1,3}\.\d+"            # a shorter latitude, longitude pair
    r"|(?i:\b(?:lat|lon|lng)\b)"
    r"|\d\s*[°º]\s*(?:\d|[NSEW]\b)"                        # degrees and minutes
    r"|\b[NSEW]\s?\d{1,3}[°º ]\s?\d{1,2}\.\d+"             # N 12 34.5
    r"|\b\d{1,3}(?:\.\d+)?\s?['′]?\s?[NSEW]\b"             # 12.5 N
    r"|(?<!\d)\d{3}[ -]?\d{3}[ -]?\d{3}(?!\d)"                # MMSI, also grouped
    r"|(?i:mmsi|call\s?sign|latitude|longitude|position|urn:|vessels\.|traceback|errno|exception|error:|://|/[\w.-]+/)"
)


def clean_text(value: Any, limit: int, fallback: str, private: Iterable[str]) -> str:
    if not isinstance(value, str):
        return fallback
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    folded = text.casefold()
    if not text or PRIVATE_TEXT.search(text) or any(term.casefold() in folded for term in private if len(term) >= 3):
        return fallback
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def result(state: str, reason: str | None = None, items: list[dict[str, str]] | None = None,
           reporting_count: int | None = None, age_seconds: int | None = None) -> dict[str, Any]:
    return {"state": state, "items": items or [], "reporting_count": reporting_count,
            "age_seconds": age_seconds, "unavailable_reason": reason}


def unavailable(reason: str) -> dict[str, Any]:
    return result("unavailable", reason)


def map_status(payload: Any, private: Iterable[str] = ()) -> dict[str, Any]:
    """Boat Chat's /api/status answer as the panel's state. The only place that knows Boat Chat's shape."""
    if not isinstance(payload, dict):
        return unavailable("invalid")
    attention, condition = payload.get("attention"), payload.get("condition")
    if not isinstance(attention, list) or not isinstance(condition, str):
        return unavailable("invalid")
    private = list(private)
    items = []
    for entry in attention:
        entry = entry if isinstance(entry, dict) else {}
        severity = entry.get("severity")
        label = clean_text(entry.get("label"), 60, GENERIC_LABEL, private)
        reason = (PROFILE_REASON if label == PROFILE_LABEL
                  else clean_text(entry.get("reason"), 160, GENERIC_REASON, private))
        # Any other string that reached the attention list is something to look at.
        if not isinstance(severity, str):
            severity = "unknown"
        elif severity not in SEVERITY_ORDER:
            severity = "warning"
        items.append({"label": label, "reason": reason, "severity": severity})
    items.sort(key=lambda item: SEVERITY_ORDER[item["severity"]])  # before the cut, so no warning is dropped

    age = payload.get("age_seconds")
    if isinstance(age, bool) or not isinstance(age, (int, float)) or not math.isfinite(age) or age < 0:
        age = None
    reporting = payload.get("reporting_count")
    if isinstance(reporting, bool) or not isinstance(reporting, int) or reporting < 0:
        reporting = None

    if condition == ATTENTION_CONDITION or any(item["severity"] == "warning" for item in items):
        state = "attention"
    elif condition == NO_CHECKS_CONDITION and not items:
        state = "not_set_up"
    elif (condition == CLEAR_CONDITION and not items
          and all(type(payload.get(key)) is int and payload[key] == 0 for key in ("warning_count", "unavailable_count"))
          and payload.get("freshness") == "current" and age is not None and age <= MAX_AGE_SECONDS
          and reporting is not None and reporting > 0):
        state = "clear"
    else:
        state = "incomplete"
    return result(state, items=items[:MAX_ITEMS], reporting_count=reporting,
                  age_seconds=None if age is None else int(age))


def loopback_address(host: str) -> str | None:
    """Where to reach a Boat Chat bound to ``host`` without leaving this computer; None when loopback cannot."""
    if host == "0.0.0.0":
        return "127.0.0.1"
    try:
        return host if ipaddress.ip_address(host).is_loopback else None
    except ValueError:
        return None


def fetch(host: str, port: int, token: str, timeout: float = TIMEOUT_SECONDS) -> tuple[Any, str | None]:
    """GET /api/status from Boat Chat: (payload, None) or (None, short code). http.client follows no
    redirects and uses no proxy. ``timeout`` bounds the whole exchange, not each read."""
    address = loopback_address(host)
    if address is None:
        return None, "unreachable"  # never send the token to anything but this computer's loopback
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection(address, port, timeout=timeout)
    watchdog = None
    try:
        try:
            connection.connect()
        except TimeoutError:
            return None, "timeout"
        except OSError:
            return None, "unreachable"
        sock = connection.sock  # getresponse() drops connection.sock for a closing reply

        def cut() -> None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        watchdog = threading.Timer(max(0.0, deadline - time.monotonic()), cut)
        watchdog.daemon = True
        watchdog.start()
        try:
            connection.request("GET", "/api/status", headers={"X-Boat-Chat-Token": token} if token else {})
            response = connection.getresponse()
            status = response.status
            body = response.read(MAX_BYTES + 1) if status == 200 else b""
        except (OSError, http.client.HTTPException, ValueError) as exc:
            expired = isinstance(exc, TimeoutError) or time.monotonic() >= deadline
            return None, "timeout" if expired else "invalid"
        if time.monotonic() >= deadline:
            return None, "timeout"  # a body cut short by the watchdog can still read as complete
        if status in (401, 403):
            return None, "refused"
        if status == 503:
            return None, "unreachable"  # Boat Chat is at its connection limit
        if status != 200 or len(body) > MAX_BYTES:
            return None, "invalid"
        try:
            return json.loads(body.decode("utf-8")), None
        except (ValueError, RecursionError):
            return None, "invalid"
    finally:
        if watchdog is not None:
            watchdog.cancel()
        connection.close()
