"""What equipment the boat has: saved answers, a live Signal K probe, the boat profile, or questions.

Pure functions apart from ``from_profile`` (reads the profile file). Nothing here touches Home Assistant.
Names that reach generated files are restricted to ASCII ``[A-Za-z0-9 ._-]`` (labels) and
``[A-Za-z0-9_-]`` (Signal K path segments), and are never interpolated into Jinja.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "displays"))
import catalog  # noqa: E402

READINGS_FILE = _HERE / "readings.json"
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
LABEL_CHARS = re.compile(r"[^A-Za-z0-9 ._-]+")
LABEL_MAX = 32
MAX_ENGINES = 8
MAX_BATTERIES = 16
MAX_TANKS = 16
ROLES = ("house", "starter", "other")


class AnswerError(ValueError):
    """Answers (saved, piped in or typed) that cannot be used."""


def load_readings() -> dict:
    return json.loads(READINGS_FILE.read_text(encoding="utf-8"))


def clean_label(text, fallback: str) -> str:
    """ASCII label of letters, digits, space, dot, underscore and hyphen; ``fallback`` when nothing is left."""
    cleaned = LABEL_CHARS.sub("", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")[:LABEL_MAX].strip()
    return cleaned or fallback


def to_slug(text: str) -> str:
    """Lower-case ASCII ``[a-z0-9_]`` word used inside entity ids."""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", str(text).lower())).strip("_") or "item"


def _natural(text: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def default_label(ident: str) -> str:
    return clean_label(ident[:1].upper() + ident[1:], "Item")


def assign_slugs(items: list, scope=lambda item: "") -> None:
    """Give every item a unique ``slug`` (``port-1`` and ``port_1`` would both become ``port_1``)."""
    used: set = set()
    for item in items:
        base = to_slug(item["id"])
        slug, n = base, 2
        while (scope(item), slug) in used:
            slug, n = f"{base}_{n}", n + 1
        used.add((scope(item), slug))
        item["slug"] = slug


# --- answers ---------------------------------------------------------------------------

def _segment(value, what: str) -> str:
    if not isinstance(value, str) or not SEGMENT.match(value):
        raise AnswerError(f"{what} {value!r} must be 1-32 letters, digits, '_' or '-'")
    return value


def validate_answers(doc) -> dict:
    """The cleaned answers document; raises AnswerError. Only the keys present are returned."""
    if not isinstance(doc, dict):
        raise AnswerError("answers must be a JSON object")
    unknown = set(doc) - {"engines", "batteries", "tanks"}
    if unknown:
        raise AnswerError("unknown answer keys: " + ", ".join(sorted(map(str, unknown))))
    kinds = load_readings()["tank_kinds"]
    out: dict = {}
    limits = {"engines": MAX_ENGINES, "batteries": MAX_BATTERIES, "tanks": MAX_TANKS}
    for key, rows in doc.items():
        if not isinstance(rows, list) or len(rows) > limits[key]:
            raise AnswerError(f"{key} must be a list of at most {limits[key]} entries")
        seen: set = set()
        cleaned = []
        for row in rows:
            if not isinstance(row, dict):
                raise AnswerError(f"each entry of {key} must be an object")
            allowed = {"engines": {"id", "label"}, "batteries": {"id", "label", "role"},
                       "tanks": {"id", "label", "kind"}}[key]
            if set(row) - allowed:
                raise AnswerError(f"unknown fields in {key}: " + ", ".join(sorted(map(str, set(row) - allowed))))
            ident = _segment(row.get("id"), f"{key} id")
            entry = {"id": ident, "label": clean_label(row.get("label"), default_label(ident))}
            if key == "batteries":
                role = row.get("role", "house")
                if role not in ROLES:
                    raise AnswerError(f"battery role must be one of {', '.join(ROLES)}")
                entry["role"] = role
            if key == "tanks":
                kind = row.get("kind", "fuel")
                if kind not in kinds:
                    raise AnswerError(f"tank kind must be one of {', '.join(kinds)}")
                entry["kind"] = kind
            ident_key = (entry.get("kind"), ident)
            if ident_key in seen:
                raise AnswerError(f"{key} id {ident!r} is listed twice")
            seen.add(ident_key)
            cleaned.append(entry)
        out[key] = cleaned
    return out


def parse_list(text: str, category: str) -> list:
    """Typed answer such as ``port=Port, starboard=Starboard`` (tanks: ``fuel:0=Fuel``) to answer rows.

    Battery banks may name their role the same way (``house:shunt=House, starter:start=Start``). Without any
    role the first bank is the house bank and the rest are other; once one role is typed, banks without one
    are other.
    """
    rows = []
    typed_roles = False
    for part in [p.strip() for p in str(text).split(",") if p.strip()]:
        head, _, label = part.partition("=")
        row: dict = {}
        if category in ("tanks", "batteries"):
            prefix, sep, ident = head.strip().rpartition(":")
            if category == "tanks":
                row["kind"] = prefix.strip() if sep else "fuel"
            elif sep:
                row["role"] = prefix.strip()
                typed_roles = True
            head = ident if sep else head
        row["id"] = head.strip()
        if label.strip():
            row["label"] = label.strip()
        rows.append(row)
    if category == "batteries":
        for index, row in enumerate(rows):
            row.setdefault("role", "other" if typed_roles or index else "house")
    return validate_answers({category: rows})[category]


# --- battery role origins ---------------------------------------------------------------------
# Where a saved battery role came from: "owner" (answered), "profile" (boat profile), "probe" (seen by Signal K
# only, role other) or "unconfirmed" (a revision 3 default saved without an origin, or a bank given on stdin
# without a role). An unconfirmed role is kept as saved but never treated as the house bank.
ROLE_ORIGINS = ("owner", "profile", "probe", "unconfirmed")


def legacy_role_origins(batteries: list) -> dict:
    """Origins for battery answers saved without them (revision 3 and earlier).

    Two patterns are that revision's own defaults, not choices: every bank house (the probe default, and a bank
    given on stdin without a role), and the first bank house with every other bank other (its prompt, whatever
    order the owner typed the banks in). Both are unconfirmed. Any other mix, such as a starter role, was chosen
    by the owner or the boat profile and is kept as the owner's.
    """
    found = [row.get("role", "house") for row in batteries]
    if found and (set(found) == {"house"} or (len(found) > 1 and found[0] == "house" and set(found[1:]) == {"other"})):
        return {row["id"]: "unconfirmed" for row in batteries}
    return {row["id"]: "owner" for row in batteries}


def role_origins_of(inv: dict) -> dict:
    """``{bank id: origin}`` saved next to the answers."""
    return {row["id"]: row["role_origin"] for row in inv["batteries"]}


# --- detection -------------------------------------------------------------------------

def _paths_of(live: dict) -> set:
    return {leaf["path"] for leaf in live.get("leaves", []) if isinstance(leaf, dict) and "path" in leaf}


def detect(paths: set, readings: dict) -> dict:
    """Equipment and singleton readings a set of Signal K paths shows.

    Returns engines/batteries as ``{id: set(paths)}``, tanks as ``{(kind, id): set(paths)}`` and the
    singleton paths seen for navigation and tide.
    """
    kinds = readings["tank_kinds"]
    engines: dict = {}
    batteries: dict = {}
    tanks: dict = {}
    for entry in readings["engine"]:
        for template in entry["paths"]:
            for path in paths:
                found = catalog.match_path(template.replace("{i}", "*"), path)
                if found and SEGMENT.match(found[0]):
                    engines.setdefault(found[0], set()).add(path)
    for entry in readings["battery"]:
        for template in entry["paths"]:
            for path in paths:
                found = catalog.match_path(template.replace("{i}", "*"), path)
                if found and SEGMENT.match(found[0]):
                    batteries.setdefault(found[0], set()).add(path)
    for entry in readings["tank"]:
        for template in entry["paths"]:
            for path in paths:
                found = catalog.match_path(template.replace("{k}", "*").replace("{i}", "*"), path)
                if found and found[0] in kinds and SEGMENT.match(found[1]):
                    tanks.setdefault((found[0], found[1]), set()).add(path)
    singles = {path for group in ("navigation", "tide") for entry in readings[group]
               for path in entry["paths"] if path in paths}
    return {"engines": engines, "batteries": batteries, "tanks": tanks, "singles": singles}


def from_profile(root) -> dict | None:
    """Equipment of ``config/boat-profile.json``, or None when it is absent, unreadable or the legacy default."""
    sys.path.insert(0, str(_HERE.parent / "common"))
    try:
        import boat_profile
        profile, used_legacy = boat_profile.load_profile(root)
        if used_legacy or profile == boat_profile.normalize_profile(boat_profile.legacy_default()):
            return None
    except Exception:  # noqa: BLE001 - an unusable profile is simply not a source
        return None
    out: dict = {"engines": [], "batteries": [], "tanks": [], "primary_battery": None}
    kinds = load_readings()["tank_kinds"]
    for engine in profile.get("engines", []):
        parts = str(engine.get("path", "")).split(".")
        if len(parts) == 2 and parts[0] == "propulsion" and SEGMENT.match(parts[1]):
            out["engines"].append({"id": parts[1], "label": clean_label(engine.get("label"), default_label(parts[1])),
                                   "fuel_rate": bool(engine.get("fuel_rate_supported", True))})
    for bank in profile.get("battery_banks", []):
        parts = str(bank.get("path", "")).split(".")
        if len(parts) == 3 and parts[:2] == ["electrical", "batteries"] and SEGMENT.match(parts[2]):
            role = bank.get("role") if bank.get("role") in ROLES else "other"
            out["batteries"].append({"id": parts[2], "label": clean_label(bank.get("label"), default_label(parts[2])),
                                     "role": role})
            # The profile names its primary bank by the profile id; the inventory uses the Signal K path segment.
            # boat_profile already refuses a primary that is not a house bank.
            if bank.get("id") == profile.get("primary_battery_bank") and role == "house":
                out["primary_battery"] = parts[2]
    for tank in profile.get("fuel_tanks", []):
        parts = str(tank.get("path", "")).split(".")
        if len(parts) == 3 and parts[0] == "tanks" and parts[1] in kinds and SEGMENT.match(parts[2]):
            out["tanks"].append({"kind": parts[1], "id": parts[2],
                                 "label": clean_label(tank.get("label"), default_label(parts[2]))})
    return out if any(out[k] for k in ("engines", "batteries", "tanks")) else None


# --- assembling ----------------------------------------------------------------------------

def build(readings: dict, answers: dict | None, live: dict | None, profile: dict | None,
          origins: dict | None = None, saved_pins: dict | None = None) -> dict:
    """The inventory. ``missing`` lists the categories nothing could answer (the caller asks or leaves them out).

    Precedence per category: answers, then what the probe detected, then the profile (when it differs
    from the legacy default), else missing. For battery banks the probe adds to the profile: a declared bank
    keeps its label and role whether or not the probe sees it, and a bank only the probe sees gets role other.
    ``origins`` (``{bank id: origin}``, see ROLE_ORIGINS) says where saved battery roles came from; answers
    without one are the owner's. ``saved_pins`` are the pins of earlier applies (the watch readings of Check before leaving).
    """
    answers = answers or {}
    probe = bool(live and live.get("ok"))
    found = detect(_paths_of(live), readings) if probe else {"engines": {}, "batteries": {}, "tanks": {}, "singles": set()}
    inv: dict = {"probe": probe, "sources": {}, "missing": [], "pins": {}, "found": found,
                 "has_position": bool(probe and live.get("has_position"))}

    def rows(category, answer_rows, detected, profile_rows, key_of, make, keep_declared=False):
        if category in answers:
            inv["sources"][category] = "answers"
            return [make(r, True, key_of(r) in detected) for r in answer_rows]
        if detected:
            inv["sources"][category] = "probe"
            keys = sorted(detected, key=lambda k: ((k[0], _natural(k[1])) if isinstance(k, tuple) else ("", _natural(k))))
            cap = {"engines": MAX_ENGINES, "batteries": MAX_BATTERIES, "tanks": MAX_TANKS}[category]
            # keep_declared: a profile row keeps its label and role when the probe sees it, a declared row the
            # probe does not see is still generated (after the detected ones, so existing entity ids keep their
            # slugs), and declared rows win the cap over probe-only ones.
            declared = {key_of(r): r for r in profile_rows} if keep_declared else {}
            missing = [k for k in declared if k not in detected][:cap]
            total = len(keys) + len(missing)
            if total > cap:
                inv.setdefault("capped", {})[category] = (total, cap)
                room = cap - len(missing) - sum(1 for k in keys if k in declared)
                extra = set([k for k in keys if k not in declared][:max(room, 0)])
                keys = [k for k in keys if k in declared or k in extra][:cap - len(missing)]
            out = []
            for k in keys:
                base = {"id": k[-1] if isinstance(k, tuple) else k, **({"kind": k[0]} if isinstance(k, tuple) else {})}
                out.append(make(declared[k], True, True) if k in declared else make(base, False, True))
            return out + [make(declared[k], True, False) for k in missing]
        if profile_rows:
            inv["sources"][category] = "profile"
            return [make(r, True, False) for r in profile_rows]
        inv["sources"][category] = "none"
        inv["missing"].append(category)
        return []

    def engine(row, declared, seen):
        return {"id": row["id"], "label": clean_label(row.get("label"), default_label(row["id"])),
                "declared": declared, "detected": seen, "fuel_rate": row.get("fuel_rate", True)}

    def battery(row, declared, seen):
        # Answers and the profile always carry a role. A bank only the probe saw has no known role: it is
        # "other", never assumed to be the house bank (a path name such as "start" is not evidence either).
        role = row.get("role") if row.get("role") in ROLES else "other"
        return {"id": row["id"], "label": clean_label(row.get("label"), default_label(row["id"])),
                "role": role, "declared": declared, "detected": seen}

    def tank(row, declared, seen):
        kind = row.get("kind", "fuel")
        return {"kind": kind, "id": row["id"],
                "label": clean_label(row.get("label"), clean_label(readings["tank_kinds"][kind] + " " + row["id"], "Tank")),
                "declared": declared, "detected": seen}

    pr = profile or {}
    inv["engines"] = rows("engines", answers.get("engines", []), found["engines"], pr.get("engines", []),
                          lambda r: r["id"], engine)
    inv["batteries"] = rows("batteries", answers.get("batteries", []), found["batteries"], pr.get("batteries", []),
                            lambda r: r["id"], battery, keep_declared=True)
    inv["tanks"] = rows("tanks", answers.get("tanks", []), found["tanks"], pr.get("tanks", []),
                        lambda r: (r.get("kind", "fuel"), r["id"]), tank)
    # a probe only enriches profile rows with what it saw
    for row in inv["engines"]:
        row["detected"] = row["detected"] or row["id"] in found["engines"]
    for row in inv["batteries"]:
        row["detected"] = row["detected"] or row["id"] in found["batteries"]
    for row in inv["tanks"]:
        row["detected"] = row["detected"] or (row["kind"], row["id"]) in found["tanks"]
    _battery_origins(inv, origins, pr)
    assign_slugs(inv["engines"])
    assign_slugs(inv["batteries"])
    assign_slugs(inv["tanks"], scope=lambda item: item["kind"])
    inv["watch"] = _watch(_paths_of(live) if probe else set(), saved_pins or {})
    inv["pins"] = pins_from(found, inv, readings)
    singles = found["singles"]
    # without a probe the core navigation readings are generated (they show "unavailable" until data arrives)
    inv["navigation"] = {e["key"]: (any(p in singles for p in e["paths"]) if probe else bool(e.get("core")))
                         for e in readings["navigation"]}
    inv["tide"] = bool(probe and any(p in singles for e in readings["tide"] for p in e["paths"]))
    return inv


def _battery_origins(inv: dict, origins, profile: dict) -> None:
    """Give every bank a ``role_origin``; settle unconfirmed roles the profile declares; pick the profile primary.

    Confirmed answers are never changed. An unconfirmed (revision 3 default) role is replaced only by the boat
    profile's own declaration for that bank, and keeps its saved label. The profile's primary house bank is used
    only when the final row for it is a confirmed house bank, so an owner answer to the contrary wins.
    """
    source = inv["sources"]["batteries"]
    declared = {row["id"]: row for row in profile.get("batteries", [])}
    for row in inv["batteries"]:
        if source == "answers":
            origin = (origins or {}).get(row["id"])
            row["role_origin"] = origin if origin in ROLE_ORIGINS else "owner"
        else:
            row["role_origin"] = "profile" if row["declared"] else "probe"
        if row["role_origin"] == "unconfirmed" and row["id"] in declared:
            row["role"], row["role_origin"] = declared[row["id"]]["role"], "profile"
    inv["role_review"] = [row["id"] for row in inv["batteries"] if row["role_origin"] == "unconfirmed"]
    primary = profile.get("primary_battery")
    inv["primary_battery"] = next((row["id"] for row in inv["batteries"] if row["id"] == primary and row["role"] == "house"
                                   and row["role_origin"] in ("owner", "profile")), None)


WATCH_KEYS = ("cabin_temp", "air_temp", "shore_voltage")


def _watch(paths: set, saved_pins: dict) -> list:
    """The cabin, outside and AC readings of Check before leaving: the paths the probe sees plus the ones an earlier apply pinned.

    Reuses the display catalog paths and time limits (an AC source may be an inverter). A saved pin is used only
    when its path still fits the catalog entry it is filed under, so an edited state file cannot add other paths.
    Sorting the union keeps the slugs, and so the entity ids, stable while the same readings exist.
    """
    out = []
    for entry in catalog.load_catalog()["entries"]:
        if entry["key"] not in WATCH_KEYS:
            continue
        prefix = f"watch.{entry['key']}."
        candidates = set(paths) | {v for k, v in saved_pins.items() if k.startswith(prefix) and isinstance(v, str)}
        matches = []
        for path in sorted(candidates):
            parts = catalog.match_path(entry["path"], path)
            if parts is not None and all(SEGMENT.fullmatch(part) for part in parts):
                matches.append({"id": parts[0] if parts else entry["key"], "path": path})
        assign_slugs(matches)
        out.extend(dict(row, key=entry["key"], quantity=entry["quantity"], max_age=entry["stale_after_s"])
                   for row in matches)
    return out


def pins_from(found: dict, inv: dict, readings: dict) -> dict:
    """``{"engine.port.coolant": "propulsion.port.coolantTemperature"}``: the candidate path the probe saw."""
    pins: dict = {}
    singles = found["singles"]
    for entry in readings["navigation"] + readings["tide"]:
        if len(entry["paths"]) > 1:
            seen = [p for p in entry["paths"] if p in singles]
            if seen:
                pins[f"single.{entry['key']}"] = seen[0]

    def per(group, rows, label_of, seen_of, pattern_fill):
        for row in rows:
            seen = seen_of(row)
            for entry in readings[group]:
                if len(entry["paths"]) < 2 and not entry.get("optional"):
                    continue
                for template in entry["paths"]:
                    path = pattern_fill(template, row)
                    if path in seen:
                        pins[f"{group}.{label_of(row)}.{entry['key']}"] = path
                        break

    per("engine", inv["engines"], lambda r: r["id"], lambda r: found["engines"].get(r["id"], set()),
        lambda t, r: t.replace("{i}", r["id"]))
    per("battery", inv["batteries"], lambda r: r["id"], lambda r: found["batteries"].get(r["id"], set()),
        lambda t, r: t.replace("{i}", r["id"]))
    per("tank", inv["tanks"], lambda r: f"{r['kind']}.{r['id']}",
        lambda r: found["tanks"].get((r["kind"], r["id"]), set()),
        lambda t, r: t.replace("{k}", r["kind"]).replace("{i}", r["id"]))
    for row in inv.get("watch", []):
        pins[f"watch.{row['key']}.{row['id']}"] = row["path"]
    return pins


def answers_of(inv: dict) -> dict:
    """The answers document that reproduces ``inv`` (what is saved in ha-setup.json)."""
    return {"engines": [{"id": e["id"], "label": e["label"]} for e in inv["engines"]],
            "batteries": [{"id": b["id"], "label": b["label"], "role": b["role"]} for b in inv["batteries"]],
            "tanks": [{"id": t["id"], "label": t["label"], "kind": t["kind"]} for t in inv["tanks"]]}
