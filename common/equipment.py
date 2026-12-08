"""Durable owner mappings and the local Homepage projection."""
from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

KINDS = {"battery": "V", "generator-hours": "h"}
MAX_BYTES = 512 * 1024
MAX_RECORDS = 256
ID = re.compile(r"[0-9a-f]{32}")
CANDIDATE_ID = re.compile(r"[0-9a-f]{64}")
REQUEST_ID = re.compile(r"[A-Za-z0-9-]{16,64}")
# Control, format, surrogate, private-use, unassigned, line and paragraph separators: invisible or direction-changing
# characters must not reach the Homepage or the Control Panel from a feed label or an owner's name.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40 or "T" not in value:
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.astimezone(timezone.utc) if date.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def finite(value):
    return type(value) in (int, float) and abs(value) <= 1e12 and math.isfinite(value)


def plain_text(value):
    """True for a string with no control, format, surrogate, private-use, unassigned or line/paragraph separator character."""
    return isinstance(value, str) and not any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in value)


def owner_name(value, required=True):
    if not plain_text(value) or len(value.strip()) > 80:
        raise ValueError("Use a name up to 80 characters.")
    result = value.strip()
    if required and not result:
        raise ValueError("Give this equipment a name.")
    return result


def load(config):
    path = config / "equipment.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Equipment records could not be read.")
        raw = stream.read(MAX_BYTES + 1)
    try:
        document = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (ValueError, RecursionError) as exc:
        raise ValueError("Equipment records could not be read.") from exc
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("Equipment records use an unsupported format.")
    equipment = document.get("equipment")
    if (not isinstance(equipment, list) or len(equipment) > MAX_RECORDS
            or type(document.get("revision")) is not int
            or not valid_requests(document.get("requests"))
            or not valid_draft(document.get("draft"))
            or any(not valid_record(record) for record in equipment)):
        raise ValueError("Equipment records could not be read.")
    return document


def valid_requests(requests):
    if not isinstance(requests, dict) or len(requests) > MAX_RECORDS:
        return False
    for key, value in requests.items():
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key) or not isinstance(value, list) or len(value) != 2:
            return False
        signature, record_id = value
        if not isinstance(record_id, str) or not ID.fullmatch(record_id):
            return False
        if not isinstance(signature, list) or len(signature) != 4:
            return False
        kind, name, chosen, replaces = signature
        if (not isinstance(kind, str) or kind not in KINDS or not isinstance(name, str) or not plain_text(name)
                or not isinstance(chosen, str) or not CANDIDATE_ID.fullmatch(chosen)
                or replaces is not None and (not isinstance(replaces, str) or not ID.fullmatch(replaces))):
            return False
    return True


def valid_draft(draft):
    if draft is None:
        return True
    if not isinstance(draft, dict) or set(draft) - {"kind", "name", "replaces"}:
        return False
    name = draft.get("name", "")
    return (isinstance(draft.get("kind"), str) and draft["kind"] in KINDS
            and isinstance(name, str) and plain_text(name) and len(name.strip()) <= 80
            and (draft.get("replaces") is None or isinstance(draft["replaces"], str) and bool(ID.fullmatch(draft["replaces"]))))


def valid_record(record):
    if not isinstance(record, dict):
        return False
    kind, source = record.get("kind"), record.get("source")
    return (isinstance(kind, str) and KINDS.get(kind) == record.get("unit") and kind in KINDS
            and isinstance(record.get("id"), str) and ID.fullmatch(record["id"])
            and isinstance(record.get("name"), str) and plain_text(record["name"]) and 0 < len(record["name"].strip()) <= 80
            and finite(record.get("value")) and timestamp(record.get("observed_at")) is not None
            and isinstance(source, dict) and source.get("type") in ("Signal K", "Home Assistant")
            and isinstance(source.get("source_path"), str) and plain_text(source["source_path"]) and len(source["source_path"]) <= 240
            and isinstance(source.get("label"), str) and plain_text(source["label"]) and len(source["label"]) <= 240
            and isinstance(source.get("binding"), str) and CANDIDATE_ID.fullmatch(source["binding"])
            and type(record.get("pinned")) is bool
            and ("replaced_at" not in record or timestamp(record["replaced_at"]) is not None))


def write(config, document):
    document["revision"] += 1
    raw = (json.dumps(document, allow_nan=False, ensure_ascii=True, indent=2) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("The equipment registry is full.")
    fd, temporary = tempfile.mkstemp(prefix=".equipment-", dir=config)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, config / "equipment.json")
        directory_fd = os.open(config, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def public(document):
    return {key: document[key] for key in ("version", "revision", "equipment", "draft")}


def draft(document, payload):
    kind, replaces = payload.get("kind"), payload.get("replaces")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("Choose battery bank or generator hours.")
    result = {"kind": kind, "name": owner_name(payload.get("name", ""), required=False)}
    if replaces is not None:
        if not any(row["id"] == replaces and "replaced_at" not in row and row["kind"] == kind
                   for row in document["equipment"]):
            raise ValueError("Choose current equipment to replace.")
        result["replaces"] = replaces
    document["draft"] = result
    return result


def selection(document, payload):
    kind, name = payload.get("kind"), owner_name(payload.get("name"))
    chosen, request_id, replaces = payload.get("candidate_id"), payload.get("request_id"), payload.get("replaces")
    if not isinstance(kind, str) or kind not in KINDS or not isinstance(chosen, str) or not CANDIDATE_ID.fullmatch(chosen):
        raise ValueError("Choose a reading from a configured feed.")
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise ValueError("The save request is missing its ID. Reload Equipment.")
    if replaces is not None and (not isinstance(replaces, str) or not ID.fullmatch(replaces)):
        raise ValueError("Choose current equipment to replace.")
    signature = [kind, name, chosen, replaces]
    previous = document["requests"].get(request_id)
    if previous is not None:
        if previous[0] != signature:
            raise ValueError("Start a new save for that selection.")
        record = next((row for row in document["equipment"] if row["id"] == previous[1]), None)
        if record is None:
            raise ValueError("Start a new save for that selection.")
        return signature, request_id, record
    return signature, request_id, None


def prune(rows):
    """Keep at most MAX_RECORDS rows. Only active rows count against the cap, so the oldest retired rows go first."""
    while len(rows) > MAX_RECORDS:
        retired = [row for row in rows if "replaced_at" in row]
        if not retired:
            return
        rows.remove(min(retired, key=lambda row: timestamp(row["replaced_at"])))


def unpin(document, record_id):
    if not isinstance(record_id, str) or not ID.fullmatch(record_id):
        raise ValueError("Choose pinned equipment.")
    record = next((row for row in document["equipment"] if row["id"] == record_id and "replaced_at" not in row), None)
    if record is None:
        raise ValueError("That equipment is not active. Refresh Equipment.")
    record["pinned"] = False
    return record


def pin(document, signature, request_id, current):
    kind, name, chosen, replaces = signature
    if not current or not current["fresh"]:
        raise ValueError("That feed changed or has gone quiet. Check for a fresh reading again.")
    observed = current["observed_at"]
    rows = document["equipment"]
    active = [row for row in rows if "replaced_at" not in row]
    same = next((row for row in active if row["source"]["binding"] == chosen), None)
    old = next((row for row in active if row["id"] == replaces and row["kind"] == kind), None)
    if replaces and not old:
        raise ValueError("This equipment was already replaced. Refresh Equipment.")
    if old and same and old is not same:
        raise ValueError("This reading is already pinned for another piece of equipment.")
    if old and timestamp(observed) <= timestamp(old["observed_at"]):
        raise ValueError("Wait for a reading observed after the previous equipment’s last reading.")
    record = same if same is not None and old is None else None
    if record is None:
        if len(active) - (1 if old else 0) >= MAX_RECORDS:
            raise ValueError("The equipment registry is full.")
        record = {"id": uuid.uuid4().hex, "kind": kind, "pinned": True, "added_at": datetime.now(timezone.utc).isoformat(),
                  "source": {"type": current["source"], "source_path": current["source_path"],
                             "label": current["label"], "binding": chosen}}
        rows.append(record)
        if old:
            old["replaced_at"] = observed
            record["replaces"] = old["id"]
        prune(rows)
    record["pinned"] = True
    record["name"] = name
    if "observed_at" not in record or timestamp(observed) >= timestamp(record["observed_at"]):
        record.update(value=current["value"], unit=current["unit"], observed_at=observed)
    document["draft"] = None
    requests = document["requests"]
    requests[request_id] = [signature, record["id"]]
    if len(requests) > MAX_RECORDS:
        del requests[next(iter(requests))]
    return record
