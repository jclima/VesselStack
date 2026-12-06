"""Display configuration and board-registry validation (stdlib only, no I/O except load helpers)."""
from __future__ import annotations

import ipaddress
import json
import math
import re
from pathlib import Path

import conversions

MODULE_DIR = Path(__file__).resolve().parent
DEFAULT_REGISTRY = MODULE_DIR / "boards" / "registry.json"
DEFAULT_THEMES = MODULE_DIR / "themes.json"
ICONS_FILE = MODULE_DIR / "esphome" / "fonts" / "icons.json"   # bundled icon font: name -> hex codepoint

INSTRUMENT_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
DISPLAY_ID = re.compile(r"^[a-z]([a-z0-9-]{0,22}[a-z0-9])?$")
ESPHOME_PACKAGE = re.compile(r"^boards/[a-z0-9][a-z0-9.-]{0,63}\.yaml$")
BOARD_ID = re.compile(r"^[a-z][a-z0-9.-]{0,63}$")
LAYOUT_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
SK_PATH = re.compile(r"^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z0-9_-]+)+$")
HOST_LABEL = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")

TOP_KEYS = {"schema", "mqtt_host", "heartbeat_s", "instruments", "notifications", "ha", "displays",
            "night_schedule"}
NIGHT_SCHEDULE_KEYS = {"start", "end"}
HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
NOTIFICATION_KEYS = {"path", "label", "absent", "alarm", "icon"}
NOTIFICATION_REQUIRED = {"path", "label"}
NOTIFICATION_PREFIX = "notifications."
ABSENT_MODES = ("ok", "unknown")
ITEM_TYPES = ("instrument", "notification", "ha")
# Home Assistant items: a numeric sensor, or a binary / multi-valued state mapped to a severity and a fixed text.
HA_ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]{1,64}$")
HA_KEYS = {"entity_id", "label", "kind", "unit", "precision", "thresholds", "min", "max", "states", "default",
           "alarm", "icon"}
HA_REQUIRED = {"entity_id", "label", "kind"}
HA_KINDS = ("binary", "state", "numeric")
HA_NUMERIC_ONLY = {"unit", "precision", "thresholds", "min", "max"}
HA_STATE_KINDS = ("binary", "state")
HA_SEVERITIES = ("ok", "warn", "alarm")
HA_STATE_KEYS = {"match", "prefix", "sev", "text"}
HA_DEFAULT_KEYS = {"sev", "text"}
HA_MAX_STATES = 8
HA_TEXT_MAX = 10
HA_PATTERN_MAX = 64
# A binary item without an explicit ``default`` reads "?" as a warning: never green by accident.
# Home Assistant states that mean "no value" (kept in step with severity.HA_NO_VALUE).
HA_NO_VALUE = frozenset({"", "unknown", "unavailable", "none"})
HA_BINARY_DEFAULT = {"sev": "warn", "text": "?"}
SHAPES = ("round", "rect")
LAYOUT_KEYS = {"capacity", "min_items", "shapes", "types", "slots"}
# Positional slots (layout "electrical"): item N of a page fills slot N of the layout.
SLOT_KEYS = {"role", "types", "needs", "optional"}
SLOT_NEEDS = ("numeric", "min_max")
SLOT_ROLE = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
# Layouts that scale a reading into a bar or an arc: every instrument on them needs a min and a max.
RANGE_LAYOUTS = ("tank-bars", "gauge-arc")
# Layouts the firmware generator (render.py) can draw. The registry may define more layouts, but a
# board can only offer these; adding a layout means teaching render.py and adding it here.
SUPPORTED_LAYOUTS = frozenset({"single", "grid-2x2", "status-grid", "tank-bars", "gauge-arc", "electrical"})
LAYOUT_HINTS = {"gauge-arc": "gauge-arc needs a round board; use single",
                "electrical": "electrical needs a round board; use grid-2x2"}
INSTRUMENT_KEYS = {"path", "label", "convert", "unit", "precision", "stale_after_s", "min_interval_ms",
                   "thresholds", "min", "max", "alarm", "icon"}
# Bounds in severity order; "low" bounds are checked with <, "high" bounds with >.
THRESHOLD_BOUNDS = (("alarm_below", "low"), ("warn_below", "low"), ("warn_above", "high"), ("alarm_above", "high"))
THRESHOLD_KEYS = {name for name, _ in THRESHOLD_BOUNDS} | {"hysteresis"}
INSTRUMENT_REQUIRED = {"path", "label", "convert", "unit", "precision", "stale_after_s"}
# mqtt_tls (default false): the firmware connects to the broker over TLS (render.mqtt_tls checks the
# stack side: MQTT_TLS_ENABLE, the per-install CA and an esp-idf board).
DISPLAY_KEYS = {"name", "board", "home_assistant_api", "mqtt_tls", "pages", "ui"}
UI_KEYS = {"alarm_takeover", "alarm_page", "swipe", "header", "night", "day_brightness",
           "night_brightness", "dim_after_s", "theme"}
UI_BOOLEANS = ("alarm_takeover", "swipe", "header")
NIGHT_MODES = ("off", "manual", "schedule")
DEFAULT_DAY_BRIGHTNESS = 100
DEFAULT_NIGHT_BRIGHTNESS = 20
DIM_BRIGHTNESS = 10          # used by dim_after_s when night_brightness is not set
DISPLAY_REQUIRED = {"name", "board", "pages"}
PAGE_KEYS = {"title", "layout", "items"}
BOARD_REQUIRED = {"name", "width", "height", "shape", "safe_inset", "content_width", "content_height", "layouts",
                  "esphome_package"}
BOARD_KEYS = BOARD_REQUIRED | {"ring"}
RING_KEYS = {"header_y", "header_h", "footer_y"}
RING_MIN_HEADER_H = 50

DEFAULT_HEARTBEAT_S = 5
DEFAULT_MIN_INTERVAL_MS = 1000


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value, lo: int, hi: int) -> bool:
    return isinstance(value, str) and lo <= len(value) <= hi and value.isprintable()


def valid_host(value) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        pass
    if len(value) > 253 or value.endswith("."):
        return False
    labels = value.split(".")
    if not all(HOST_LABEL.fullmatch(label) for label in labels):
        return False
    return not labels[-1].isdigit()  # numeric last label means a malformed IPv4 literal


_ICONS: dict = {}


def icon_map() -> dict:
    """Name -> codepoint (int) of every bundled icon (the committed icons.json)."""
    if not _ICONS:
        _ICONS.update({name: int(code, 16) for name, code in json.loads(ICONS_FILE.read_text()).items()})
    return _ICONS


def validate_icon(obj: dict, where: str, errors: list) -> None:
    """Optional ``icon``: the name of a bundled Material Symbols icon."""
    if "icon" not in obj:
        return
    icons = icon_map()
    if not (isinstance(obj["icon"], str) and obj["icon"] in icons):
        errors.append(f"{where}.icon: unknown icon (some valid names: {', '.join(sorted(icons)[:6])}, ...; "
                      f"see displays/esphome/fonts/icons.json)")


def finite_number(value) -> bool:
    """True for int/float (not bool) that is finite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_thresholds(th, where: str, errors: list) -> None:
    if not isinstance(th, dict):
        errors.append(f"{where}: must be an object")
        return
    _unknown(th, THRESHOLD_KEYS, where, errors)
    bounds = []
    for name, side in THRESHOLD_BOUNDS:
        if name not in th:
            continue
        if not finite_number(th[name]):
            errors.append(f"{where}.{name}: must be a finite number")
        else:
            bounds.append((name, side, th[name]))
    if not any(name in th for name, _ in THRESHOLD_BOUNDS):
        errors.append(f"{where}: needs at least one of alarm_below, warn_below, warn_above, alarm_above")
    if len(bounds) != sum(1 for name, _ in THRESHOLD_BOUNDS if name in th):
        return  # a bound is not a number: ordering cannot be checked
    gaps = []
    for (n1, s1, v1), (n2, s2, v2) in zip(bounds, bounds[1:]):
        if s1 == s2:
            if v1 > v2:
                errors.append(f"{where}: {n1} must not be greater than {n2}")
        elif v1 >= v2:
            errors.append(f"{where}: {n1} must be less than {n2}")
        gaps.append(v2 - v1)
    if "hysteresis" in th:
        h = th["hysteresis"]
        if not finite_number(h) or h < 0:
            errors.append(f"{where}.hysteresis: must be a finite number >= 0")
        elif gaps and h >= min(gaps):
            errors.append(f"{where}.hysteresis: must be less than the smallest gap between bounds ({min(gaps)})")


def ha_default(item: dict) -> dict:
    """The severity and text of a state no ``states`` entry matched (binary items have a built-in default)."""
    return item.get("default") or HA_BINARY_DEFAULT


def _validate_ha_states(item: dict, where: str, errors: list) -> None:
    kind = item.get("kind")
    states = item.get("states")
    if "states" not in item:
        errors.append(f"{where}.states: required for kind {kind!r}")
    elif not isinstance(states, list) or not 1 <= len(states) <= HA_MAX_STATES:
        errors.append(f"{where}.states: must be a list of 1..{HA_MAX_STATES} entries")
    else:
        for i, entry in enumerate(states):
            w = f"{where}.states[{i}]"
            if not isinstance(entry, dict):
                errors.append(f"{w}: must be an object")
                continue
            _unknown(entry, HA_STATE_KEYS, w, errors)
            keys = [k for k in ("match", "prefix") if k in entry]
            if len(keys) != 1:
                errors.append(f"{w}: needs exactly one of match or prefix")
            for key in keys:
                value = entry[key]
                if not (isinstance(value, str) and value.strip() and len(value) <= HA_PATTERN_MAX
                        and value.isprintable()):
                    errors.append(f"{w}.{key}: must be 1..{HA_PATTERN_MAX} printable characters "
                                  "(not only spaces)")
                elif value.strip().casefold() in HA_NO_VALUE:
                    errors.append(f"{w}.{key}: {value!r} is never matched: unknown, unavailable, none and "
                                  "empty states always read as no value")
            _validate_ha_outcome(entry, w, errors)
    default = item.get("default")
    if "default" not in item:
        if kind == "state":
            errors.append(f"{where}.default: required for kind 'state' (what an unmatched state shows)")
    elif not isinstance(default, dict):
        errors.append(f"{where}.default: must be an object with sev and text")
    else:
        _unknown(default, HA_DEFAULT_KEYS, f"{where}.default", errors)
        _validate_ha_outcome(default, f"{where}.default", errors)


def _validate_ha_outcome(entry: dict, where: str, errors: list) -> None:
    if "sev" not in entry:
        errors.append(f"{where}.sev: required")
    elif not (isinstance(entry["sev"], str) and entry["sev"] in HA_SEVERITIES):
        errors.append(f"{where}.sev: must be one of {', '.join(HA_SEVERITIES)}")
    if "text" not in entry:
        errors.append(f"{where}.text: required")
    elif not _text(entry["text"], 1, HA_TEXT_MAX):
        errors.append(f"{where}.text: must be 1..{HA_TEXT_MAX} printable characters")


def validate_ha_item(item, where: str, heartbeat: int, errors: list) -> None:
    """One ``ha`` entry: a numeric sensor (like an instrument) or a binary / state mapping."""
    if not isinstance(item, dict):
        errors.append(f"{where}: must be an object")
        return
    _unknown(item, HA_KEYS, where, errors)
    _missing(item, HA_REQUIRED, where, errors)
    if "entity_id" in item and not (isinstance(item["entity_id"], str) and HA_ENTITY_ID.fullmatch(item["entity_id"])):
        errors.append(f"{where}.entity_id: must look like domain.object_id (lower case letters, digits, underscores)")
    if "label" in item and not _text(item["label"], 1, 16):
        errors.append(f"{where}.label: must be 1..16 printable characters")
    if "alarm" in item and not isinstance(item["alarm"], bool):
        errors.append(f"{where}.alarm: must be true or false")
    validate_icon(item, where, errors)
    kind = item.get("kind")
    if "kind" in item and not (isinstance(kind, str) and kind in HA_KINDS):
        errors.append(f"{where}.kind: must be one of {', '.join(HA_KINDS)}")
        return
    if kind == "numeric":
        for key in ("states", "default"):
            if key in item:
                errors.append(f"{where}.{key}: not allowed for kind 'numeric'")
        for key in ("unit", "precision"):
            if key not in item:
                errors.append(f"{where}.{key}: required for kind 'numeric'")
        if "unit" in item and not (isinstance(item["unit"], str) and len(item["unit"]) <= 8
                                   and item["unit"].isprintable()):
            errors.append(f"{where}.unit: must be a printable string of at most 8 characters")
        if "precision" in item:
            _int_range(item, "precision", 0, 3, where, errors)
        if "thresholds" in item:
            validate_thresholds(item["thresholds"], f"{where}.thresholds", errors)
        for key in ("min", "max"):
            if key in item and not finite_number(item[key]):
                errors.append(f"{where}.{key}: must be a finite number")
        if (finite_number(item.get("min")) and finite_number(item.get("max"))
                and item["min"] >= item["max"]):
            errors.append(f"{where}.min: must be less than max")
    elif kind in HA_STATE_KINDS:
        for key in sorted(HA_NUMERIC_ONLY & set(item)):
            errors.append(f"{where}.{key}: only allowed for kind 'numeric'")
        _validate_ha_states(item, where, errors)


def ha_numeric(item) -> bool:
    return isinstance(item, dict) and item.get("kind") == "numeric"


def counts_for_alarm_summary(cfg: dict) -> bool:
    """True when at least one item would be counted in the bridge's alarm summary."""
    instruments = cfg.get("instruments")
    notifications = cfg.get("notifications")
    ha = cfg.get("ha")
    return any(isinstance(i, dict) and i.get("alarm", "thresholds" in i) is True
               for i in (instruments.values() if isinstance(instruments, dict) else ())) \
        or any(isinstance(n, dict) and n.get("alarm", True) is True
               for n in (notifications.values() if isinstance(notifications, dict) else ())) \
        or any(isinstance(h, dict) and h.get("alarm", True) is True
               for h in (ha.values() if isinstance(ha, dict) else ()))


SILENT_UNTIL_TRIGGERED_PATHS = ("notifications.fire", "notifications.flooding")


def config_warnings(cfg) -> list[str]:
    """Advisory findings on a valid config; never errors (they do not stop a build or the bridge).

    A fire or flooding notification set to read "ok" when nothing was reported shows a green tile on a
    boat with no such sensor, or with a dead one that is silent until triggered.
    """
    notifications = cfg.get("notifications") if isinstance(cfg, dict) else None
    out = []
    for nid, note in (notifications.items() if isinstance(notifications, dict) else ()):
        if (isinstance(note, dict) and note.get("path") in SILENT_UNTIL_TRIGGERED_PATHS
                and note.get("absent", "ok") == "ok"):
            out.append(f"$.notifications.{nid}.absent: \"ok\" shows a green OK tile when no {note['path'].rsplit('.', 1)[1]} "
                       "source reports (or its sensor is dead and silent until triggered); "
                       "\"unknown\" shows -- until a source reports through Signal K")
    return out


def validate_night_schedule(value, where: str, errors: list) -> bool:
    """``{"start": "HH:MM", "end": "HH:MM"}`` in 24 h local time; the window may cross midnight."""
    if not isinstance(value, dict):
        errors.append(f"{where}: must be an object with start and end (HH:MM)")
        return False
    start = len(errors)
    _unknown(value, NIGHT_SCHEDULE_KEYS, where, errors)
    _missing(value, NIGHT_SCHEDULE_KEYS, where, errors)
    for key in sorted(NIGHT_SCHEDULE_KEYS & set(value)):
        if not (isinstance(value[key], str) and HHMM.fullmatch(value[key])):
            errors.append(f"{where}.{key}: must be a 24-hour time such as 21:30")
    if len(errors) == start and value["start"] == value["end"]:
        errors.append(f"{where}: start and end must differ")
    return len(errors) == start


def ui_header_enabled(ui) -> bool:
    return isinstance(ui, dict) and ui.get("header") is True


def validate_ui(ui, where: str, pages, instruments, notifications, errors: list, board=None,
                night_schedule=None, ha=None) -> None:
    """Per-display ``ui`` options (see UI_KEYS); absent keys keep the firmware exactly as it was."""
    if not isinstance(ui, dict):
        errors.append(f"{where}: must be an object")
        return
    _unknown(ui, UI_KEYS, where, errors)
    for key in UI_BOOLEANS:
        if key in ui and not isinstance(ui[key], bool):
            errors.append(f"{where}.{key}: must be true or false")
    if "alarm_page" in ui:
        count = len(pages) if isinstance(pages, list) else None
        if not is_int(ui["alarm_page"]) or ui["alarm_page"] < 0:
            errors.append(f"{where}.alarm_page: must be a page index (an integer >= 0)")
        elif count is not None and ui["alarm_page"] >= count:
            errors.append(f"{where}.alarm_page: page index {ui['alarm_page']} is out of range "
                          f"(the display has {count} page(s))")
    if ui.get("alarm_takeover") is True and not counts_for_alarm_summary(
            {"instruments": instruments, "notifications": notifications, "ha": ha}):
        errors.append(f"{where}.alarm_takeover: nothing counts towards the alarm summary; add an "
                      "instrument with thresholds (or alarm: true), a notification or a Home Assistant item")
    if ui.get("header") is True and isinstance(board, dict) and "ring" not in board:
        errors.append(f"{where}.header: the board has no header band (its registry entry has no "
                      "'ring' geometry)")
    night = ui.get("night", "off")
    if "night" in ui and not (isinstance(night, str) and night in NIGHT_MODES):
        errors.append(f"{where}.night: must be one of {', '.join(NIGHT_MODES)}")
    elif night == "schedule" and night_schedule is None:
        errors.append(f"{where}.night: 'schedule' needs a top-level night_schedule "
                      '({"start": "HH:MM", "end": "HH:MM"})')
    for key in ("day_brightness", "night_brightness"):
        if key in ui and not (is_int(ui[key]) and 5 <= ui[key] <= 100):
            errors.append(f"{where}.{key}: must be an integer 5..100 (percent)")
    if "theme" in ui:
        _validate_ui_theme(ui["theme"], f"{where}.theme", errors)
    if "dim_after_s" in ui and not (is_int(ui["dim_after_s"]) and 0 <= ui["dim_after_s"] <= 3600):
        errors.append(f"{where}.dim_after_s: must be an integer 0..3600 (0 = never dim)")
    day = ui.get("day_brightness", DEFAULT_DAY_BRIGHTNESS)
    dark = ui.get("night_brightness", DEFAULT_NIGHT_BRIGHTNESS)
    if (is_int(day) and is_int(dark) and 5 <= day <= 100 and 5 <= dark <= 100
            and "night_brightness" in ui and dark > day):
        errors.append(f"{where}.night_brightness: must not exceed day_brightness ({day})")


def _validate_ui_theme(value, where: str, errors: list) -> None:
    try:
        ids = theme_ids()
    except (OSError, ValueError) as exc:
        errors.append(f"{where}: cannot check the theme, themes.json is unusable ({exc})")
        return
    if not (isinstance(value, str) and value in ids):
        errors.append(f"{where}: must be one of the themes {', '.join(ids)}")


def _layout_hint(layout, board: dict, specs: dict) -> str:
    """The fix for a layout the board cannot show, when the layout knows one (rect board, gauge-arc)."""
    hint = LAYOUT_HINTS.get(layout)
    if hint and board.get("shape") not in specs[layout]["shapes"]:
        return f"; {hint}"
    return ""


def _unknown(obj: dict, allowed: set, where: str, errors: list) -> None:
    for key in sorted(obj, key=str):
        if key not in allowed:
            errors.append(f"{where}.{key}: unknown key")


def _missing(obj: dict, required: set, where: str, errors: list) -> None:
    for key in sorted(required - set(obj)):
        errors.append(f"{where}.{key}: required")


def _int_range(obj: dict, key: str, lo: int, hi: int, where: str, errors: list) -> bool:
    value = obj.get(key)
    if not is_int(value) or not lo <= value <= hi:
        errors.append(f"{where}.{key}: must be an integer {lo}..{hi}")
        return False
    return True


def _validate_layout(name, spec, version, errors: list):
    """Validate one registry layout entry; return it normalised, or None when invalid."""
    where = f"$.layouts.{name}"
    if is_int(spec) and version != 2:  # schema 1: a bare capacity
        if not 1 <= spec <= 64:
            errors.append(f"{where}: capacity must be an integer 1..64")
            return None
        return normalise_layout(spec)
    if not isinstance(spec, dict) or version == 1:
        errors.append(f"{where}: " + ("must be an integer capacity in schema 1"
                                      if version == 1 else "must be an object"))
        return None
    start = len(errors)
    _unknown(spec, LAYOUT_KEYS, where, errors)
    _missing(spec, {"capacity", "min_items", "shapes", "types"}, where, errors)
    if "capacity" in spec and not (is_int(spec["capacity"]) and 1 <= spec["capacity"] <= 64):
        errors.append(f"{where}: capacity must be an integer 1..64")
    if "min_items" in spec and not (is_int(spec["min_items"]) and 1 <= spec["min_items"] <= 64):
        errors.append(f"{where}.min_items: must be an integer 1..64")
    if (is_int(spec.get("capacity")) and is_int(spec.get("min_items"))
            and spec["min_items"] > spec["capacity"]):
        errors.append(f"{where}.min_items: must not exceed capacity")
    for key, allowed in (("shapes", SHAPES), ("types", ITEM_TYPES)):
        if key in spec:
            value = spec[key]
            if not (isinstance(value, list) and value and len(set(map(str, value))) == len(value)
                    and all(isinstance(v, str) and v in allowed for v in value)):
                errors.append(f"{where}.{key}: must be a non-empty list of unique values from "
                              f"{', '.join(allowed)}")
    if "slots" in spec:
        _validate_slots(spec, where, errors)
    return normalise_layout(spec) if len(errors) == start else None


def _validate_slots(spec: dict, where: str, errors: list) -> None:
    """``slots``: one entry per position of a page's items, with role, types, needs and optional."""
    slots, sw = spec["slots"], f"{where}.slots"
    if not isinstance(slots, list) or not slots:
        errors.append(f"{sw}: must be a non-empty list")
        return
    roles: set = set()
    seen_optional = False
    required = 0
    layout_types = spec.get("types") if isinstance(spec.get("types"), list) else []
    for i, slot in enumerate(slots):
        w = f"{sw}[{i}]"
        if not isinstance(slot, dict):
            errors.append(f"{w}: must be an object")
            continue
        _unknown(slot, SLOT_KEYS, w, errors)
        _missing(slot, {"role", "types"}, w, errors)
        role = slot.get("role")
        if "role" in slot:
            if not (isinstance(role, str) and SLOT_ROLE.fullmatch(role)):
                errors.append(f"{w}.role: must match ^[a-z][a-z0-9_]{{0,15}}$")
            elif role in roles:
                errors.append(f"{w}.role: duplicate role {role!r}")
            else:
                roles.add(role)
        if "types" in slot:
            types = slot["types"]
            if not (isinstance(types, list) and types and len(set(map(str, types))) == len(types)
                    and all(isinstance(t, str) and t in ITEM_TYPES for t in types)):
                errors.append(f"{w}.types: must be a non-empty list of unique values from "
                              f"{', '.join(ITEM_TYPES)}")
            elif not set(types) <= set(layout_types):
                errors.append(f"{w}.types: must be a subset of the layout types ({', '.join(layout_types)})")
        if "needs" in slot:
            needs = slot["needs"]
            if not (isinstance(needs, list) and len(set(map(str, needs))) == len(needs)
                    and all(isinstance(n, str) and n in SLOT_NEEDS for n in needs)):
                errors.append(f"{w}.needs: must be a list of unique values from {', '.join(SLOT_NEEDS)}")
        if "optional" in slot and not isinstance(slot["optional"], bool):
            errors.append(f"{w}.optional: must be true or false")
        if slot.get("optional") is True:
            seen_optional = True
        else:
            required += 1
            if seen_optional:
                errors.append(f"{w}: a required slot cannot follow an optional one (optional slots are trailing)")
    if is_int(spec.get("capacity")) and len(slots) != spec["capacity"]:
        errors.append(f"{sw}: must have one slot per item (capacity {spec['capacity']})")
    if is_int(spec.get("min_items")) and required != spec["min_items"]:
        errors.append(f"{where}.min_items: must equal the number of required slots ({required})")


def normalise_layout(spec) -> dict:
    """The v2 form of a layout entry; a schema 1 integer is the capacity of an instrument layout."""
    if isinstance(spec, dict):
        out = {"capacity": spec["capacity"], "min_items": spec["min_items"],
               "shapes": list(spec["shapes"]), "types": list(spec["types"])}
        if "slots" in spec:
            out["slots"] = [{**slot, **{k: list(slot[k]) for k in ("types", "needs") if k in slot}}
                            for slot in spec["slots"]]
        return out
    return {"capacity": spec, "min_items": 1, "shapes": list(SHAPES), "types": ["instrument"]}


def layout_specs(registry: dict) -> dict:
    """Every layout of a (validated) registry in the normalised v2 form, whatever its schema."""
    return {name: normalise_layout(spec) for name, spec in registry.get("layouts", {}).items()}


def _validate_ring(board: dict, where: str, dims_ok: bool, errors: list) -> None:
    """Optional header/footer bands, in pixels: they must lie outside the content box."""
    ring = board["ring"]
    rw = f"{where}.ring"
    if not isinstance(ring, dict):
        errors.append(f"{rw}: must be an object")
        return
    _unknown(ring, RING_KEYS, rw, errors)
    _missing(ring, RING_KEYS, rw, errors)
    good = all(_int_range(ring, key, 0, 4096, rw, errors) for key in sorted(RING_KEYS & set(ring)))
    if not good or set(ring) != RING_KEYS:
        return
    if ring["header_h"] < RING_MIN_HEADER_H:
        errors.append(f"{rw}.header_h: must be at least {RING_MIN_HEADER_H} pixels (two text rows)")
    if not (dims_ok and is_int(board.get("content_height")) and is_int(board.get("height"))):
        return
    top = (board["height"] - board["content_height"]) // 2
    if ring["header_y"] + ring["header_h"] > top:
        errors.append(f"{rw}: the header band (y {ring['header_y']}..{ring['header_y'] + ring['header_h']}) "
                      f"overlaps the content box that starts at y {top}")
    if ring["footer_y"] < top + board["content_height"] or ring["footer_y"] + 10 > board["height"]:
        errors.append(f"{rw}.footer_y: the page indicator (10 px high) must lie between the content "
                      f"box (ends at y {top + board['content_height']}) and the bottom edge")


def validate_registry(reg) -> list[str]:
    errors: list[str] = []
    if not isinstance(reg, dict):
        return ["$: registry must be an object"]
    _unknown(reg, {"schema", "layouts", "boards"}, "$", errors)
    _missing(reg, {"schema", "layouts", "boards"}, "$", errors)
    version = reg.get("schema")
    if "schema" in reg and (not is_int(version) or version not in (1, 2)):
        errors.append("$.schema: must be 1 or 2")
        version = None
    layouts = reg.get("layouts")
    known: dict = {}
    if "layouts" in reg:
        if not isinstance(layouts, dict) or not layouts:
            errors.append("$.layouts: must be a non-empty object")
        else:
            for name, spec in layouts.items():
                if not LAYOUT_ID.fullmatch(str(name)):
                    errors.append(f"$.layouts.{name}: invalid layout id")
                normalised = _validate_layout(name, spec, version, errors)
                known[name] = normalised
    boards = reg.get("boards")
    if "boards" in reg:
        if not isinstance(boards, dict) or not boards:
            errors.append("$.boards: must be a non-empty object")
        else:
            for bid, board in boards.items():
                where = f"$.boards.{bid}"
                if not BOARD_ID.fullmatch(str(bid)):
                    errors.append(f"{where}: invalid board id")
                if not isinstance(board, dict):
                    errors.append(f"{where}: must be an object")
                    continue
                _unknown(board, BOARD_KEYS, where, errors)
                _missing(board, BOARD_REQUIRED, where, errors)
                if "name" in board and not _text(board["name"], 1, 64):
                    errors.append(f"{where}.name: must be 1..64 printable characters")
                dims_ok = True
                for key in ("width", "height"):
                    if key in board:
                        dims_ok &= _int_range(board, key, 1, 4096, where, errors)
                if "esphome_package" in board and not (
                        isinstance(board["esphome_package"], str)
                        and ESPHOME_PACKAGE.fullmatch(board["esphome_package"])
                        and ".." not in board["esphome_package"]):
                    errors.append(f"{where}.esphome_package: must look like boards/NAME.yaml")
                if "shape" in board and board["shape"] not in ("round", "rect"):
                    errors.append(f"{where}.shape: must be 'round' or 'rect'")
                if "safe_inset" in board:
                    _int_range(board, "safe_inset", 0, 2048, where, errors)
                for key, dim in (("content_width", "width"), ("content_height", "height")):
                    if key in board and _int_range(board, key, 1, 4096, where, errors):
                        if dims_ok and board[key] > board[dim]:
                            errors.append(f"{where}.{key}: must not exceed {dim}")
                if "ring" in board:
                    _validate_ring(board, where, dims_ok, errors)
                bl = board.get("layouts")
                if "layouts" in board:
                    if not isinstance(bl, list) or not bl:
                        errors.append(f"{where}.layouts: must be a non-empty list")
                    else:
                        for i, name in enumerate(bl):
                            if not isinstance(name, str) or name not in known:
                                errors.append(f"{where}.layouts[{i}]: unknown layout {name!r}")
                            elif name not in SUPPORTED_LAYOUTS:
                                errors.append(f"{where}.layouts[{i}]: layout {name!r} is defined in the registry "
                                              f"but the firmware generator cannot render it yet "
                                              f"(supported: {', '.join(sorted(SUPPORTED_LAYOUTS))})")
                            elif (known[name] is not None and board.get("shape") in SHAPES
                                  and board["shape"] not in known[name]["shapes"]):
                                errors.append(f"{where}.layouts[{i}]: layout {name!r} does not support "
                                              f"the {board['shape']} shape of this board")
    return errors


def validate_config(cfg, registry) -> list[str]:
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["$: config must be an object"]
    _unknown(cfg, TOP_KEYS, "$", errors)
    _missing(cfg, {"schema", "mqtt_host", "instruments", "displays"}, "$", errors)
    if "schema" in cfg and (not is_int(cfg["schema"]) or cfg["schema"] != 1):
        errors.append("$.schema: must be 1")
    if "mqtt_host" in cfg and not valid_host(cfg["mqtt_host"]):
        errors.append("$.mqtt_host: must be an RFC 1123 hostname or an IP address")
    heartbeat = DEFAULT_HEARTBEAT_S
    if "heartbeat_s" in cfg:
        if _int_range(cfg, "heartbeat_s", 1, 60, "$", errors):
            heartbeat = cfg["heartbeat_s"]

    instruments = cfg.get("instruments")
    valid_ids: set = set()
    if "instruments" in cfg:
        if not isinstance(instruments, dict):
            errors.append("$.instruments: must be an object")
        else:
            for iid, inst in instruments.items():
                where = f"$.instruments.{iid}"
                if not INSTRUMENT_ID.fullmatch(str(iid)):
                    errors.append(f"{where}: instrument id must match ^[a-z][a-z0-9_]{{0,31}}$")
                if not isinstance(inst, dict):
                    errors.append(f"{where}: must be an object")
                    continue
                valid_ids.add(iid)
                _unknown(inst, INSTRUMENT_KEYS, where, errors)
                _missing(inst, INSTRUMENT_REQUIRED, where, errors)
                if "path" in inst and not (isinstance(inst["path"], str) and SK_PATH.fullmatch(inst["path"])):
                    errors.append(f"{where}.path: must be a dotted SignalK path")
                if "label" in inst and not _text(inst["label"], 1, 16):
                    errors.append(f"{where}.label: must be 1..16 printable characters")
                if "convert" in inst and not (isinstance(inst["convert"], str) and inst["convert"] in conversions.CONVERSIONS):
                    errors.append(f"{where}.convert: unknown conversion (one of {', '.join(conversions.CONVERSIONS)})")
                if "unit" in inst and not (isinstance(inst["unit"], str) and len(inst["unit"]) <= 8 and inst["unit"].isprintable()):
                    errors.append(f"{where}.unit: must be a printable string of at most 8 characters")
                if "precision" in inst:
                    _int_range(inst, "precision", 0, 3, where, errors)
                if "stale_after_s" in inst and _int_range(inst, "stale_after_s", 1, 3600, where, errors):
                    if inst["stale_after_s"] < 2 * heartbeat:
                        errors.append(f"{where}.stale_after_s: must be at least 2 x heartbeat_s ({2 * heartbeat})")
                if "min_interval_ms" in inst:
                    _int_range(inst, "min_interval_ms", 100, 60000, where, errors)
                if "thresholds" in inst:
                    validate_thresholds(inst["thresholds"], f"{where}.thresholds", errors)
                for key in ("min", "max"):
                    if key in inst and not finite_number(inst[key]):
                        errors.append(f"{where}.{key}: must be a finite number")
                if (finite_number(inst.get("min")) and finite_number(inst.get("max"))
                        and inst["min"] >= inst["max"]):
                    errors.append(f"{where}.min: must be less than max")
                if "alarm" in inst and not isinstance(inst["alarm"], bool):
                    errors.append(f"{where}.alarm: must be true or false")
                validate_icon(inst, where, errors)

    notifications = cfg.get("notifications")
    notification_ids: set = set()
    if "notifications" in cfg:
        if not isinstance(notifications, dict):
            errors.append("$.notifications: must be an object")
        else:
            for nid, note in notifications.items():
                where = f"$.notifications.{nid}"
                if not INSTRUMENT_ID.fullmatch(str(nid)):
                    errors.append(f"{where}: notification id must match ^[a-z][a-z0-9_]{{0,31}}$")
                if nid in valid_ids:
                    errors.append(f"{where}: id is already used by an instrument; ids must be unique")
                if not isinstance(note, dict):
                    errors.append(f"{where}: must be an object")
                    continue
                notification_ids.add(nid)
                _unknown(note, NOTIFICATION_KEYS, where, errors)
                _missing(note, NOTIFICATION_REQUIRED, where, errors)
                if "path" in note and not (isinstance(note["path"], str) and SK_PATH.fullmatch(note["path"])
                                           and note["path"].startswith(NOTIFICATION_PREFIX)):
                    errors.append(f"{where}.path: must be a dotted SignalK path starting with "
                                  f"{NOTIFICATION_PREFIX!r}")
                if "label" in note and not _text(note["label"], 1, 16):
                    errors.append(f"{where}.label: must be 1..16 printable characters")
                if "absent" in note and not (isinstance(note["absent"], str) and note["absent"] in ABSENT_MODES):
                    errors.append(f"{where}.absent: must be one of {', '.join(ABSENT_MODES)}")
                if "alarm" in note and not isinstance(note["alarm"], bool):
                    errors.append(f"{where}.alarm: must be true or false")
                validate_icon(note, where, errors)

    ha = cfg.get("ha")
    ha_ids: set = set()
    if "ha" in cfg:
        if not isinstance(ha, dict):
            errors.append("$.ha: must be an object")
        else:
            for hid, item in ha.items():
                where = f"$.ha.{hid}"
                if not INSTRUMENT_ID.fullmatch(str(hid)):
                    errors.append(f"{where}: Home Assistant item id must match ^[a-z][a-z0-9_]{{0,31}}$")
                if hid in valid_ids:
                    errors.append(f"{where}: id is already used by an instrument; ids must be unique")
                if hid in notification_ids:
                    errors.append(f"{where}: id is already used by a notification; ids must be unique")
                if isinstance(item, dict):
                    ha_ids.add(hid)
                validate_ha_item(item, where, heartbeat, errors)

    night_ok = None
    if "night_schedule" in cfg and validate_night_schedule(cfg["night_schedule"], "$.night_schedule", errors):
        night_ok = cfg["night_schedule"]

    displays = cfg.get("displays")
    if "displays" in cfg:
        if not isinstance(displays, dict):
            errors.append("$.displays: must be an object")
        else:
            boards = registry.get("boards", {})
            specs = layout_specs(registry)
            for did, disp in displays.items():
                where = f"$.displays.{did}"
                if not DISPLAY_ID.fullmatch(str(did)):
                    errors.append(f"{where}: display id must match ^[a-z]([a-z0-9-]{{0,22}}[a-z0-9])?$")
                if not isinstance(disp, dict):
                    errors.append(f"{where}: must be an object")
                    continue
                _unknown(disp, DISPLAY_KEYS, where, errors)
                _missing(disp, DISPLAY_REQUIRED, where, errors)
                if "name" in disp and not _text(disp["name"], 1, 32):
                    errors.append(f"{where}.name: must be 1..32 printable characters")
                if "home_assistant_api" in disp and not isinstance(disp["home_assistant_api"], bool):
                    errors.append(f"{where}.home_assistant_api: must be true or false")
                if "mqtt_tls" in disp and not isinstance(disp["mqtt_tls"], bool):
                    errors.append(f"{where}.mqtt_tls: must be true or false")
                board = boards.get(disp.get("board")) if isinstance(disp.get("board"), str) else None
                if "board" in disp and board is None:
                    errors.append(f"{where}.board: unknown board {disp['board']!r}")
                pages = disp.get("pages")
                if "ui" in disp:
                    validate_ui(disp["ui"], f"{where}.ui", pages, instruments, notifications, errors,
                                board=board, night_schedule=night_ok, ha=ha)
                if "pages" not in disp:
                    continue
                if not isinstance(pages, list) or not 1 <= len(pages) <= 8:
                    errors.append(f"{where}.pages: must be a list of 1..8 pages")
                    continue
                for pi, page in enumerate(pages):
                    pw = f"{where}.pages[{pi}]"
                    if not isinstance(page, dict):
                        errors.append(f"{pw}: must be an object")
                        continue
                    _unknown(page, PAGE_KEYS, pw, errors)
                    _missing(page, PAGE_KEYS, pw, errors)
                    if "title" in page and not _text(page["title"], 1, 16):
                        errors.append(f"{pw}.title: must be 1..16 printable characters")
                    layout = page.get("layout")
                    spec = None
                    if "layout" in page:
                        if not isinstance(layout, str) or layout not in specs:
                            errors.append(f"{pw}.layout: unknown layout {layout!r}")
                        elif board is not None and layout not in board.get("layouts", []):
                            errors.append(f"{pw}.layout: {layout!r} is not supported by board {disp['board']!r}"
                                          + _layout_hint(layout, board, specs))
                        elif board is not None and board.get("shape") not in specs[layout]["shapes"]:
                            errors.append(f"{pw}.layout: {layout!r} does not support the "
                                          f"{board.get('shape')} shape of board {disp['board']!r}"
                                          + _layout_hint(layout, board, specs))
                        else:
                            spec = specs[layout]
                    items = page.get("items")
                    if "items" in page:
                        if not isinstance(items, list) or not items:
                            errors.append(f"{pw}.items: must be a non-empty list")
                            continue
                        if spec is not None and len(items) > spec["capacity"]:
                            errors.append(f"{pw}.items: {len(items)} items exceed layout capacity "
                                          f"{spec['capacity']}")
                        if spec is not None and len(items) < spec["min_items"]:
                            errors.append(f"{pw}.items: layout {layout!r} needs at least "
                                          f"{spec['min_items']} item(s)")
                        seen: set = set()
                        slots = spec.get("slots") if spec is not None else None
                        for ii, item in enumerate(items):
                            if not isinstance(item, str) or (item not in valid_ids and item not in notification_ids
                                                             and item not in ha_ids):
                                if ha_ids:
                                    what = "instrument, notification or Home Assistant item"
                                elif notification_ids:
                                    what = "instrument or notification"
                                else:
                                    what = "instrument"
                                errors.append(f"{pw}.items[{ii}]: unknown {what} {item!r}")
                            elif item in seen:
                                errors.append(f"{pw}.items[{ii}]: duplicate item {item!r}")
                            else:
                                seen.add(item)
                                kind = ("instrument" if item in valid_ids else
                                        "notification" if item in notification_ids else "ha")
                                slot = slots[ii] if slots and ii < len(slots) else None
                                if slot is not None:
                                    problem = _slot_problem(slot, kind, item, layout, instruments, ha)
                                    if problem:
                                        errors.append(f"{pw}.items[{ii}] ({slot['role']}): {problem}")
                                    continue
                                if spec is not None and kind not in spec["types"]:
                                    errors.append(f"{pw}.items[{ii}]: layout {layout!r} does not accept "
                                                  f"{'Home Assistant' if kind == 'ha' else kind} items ({item!r})")
                                elif kind == "ha" and spec is not None:
                                    problem = _ha_layout_problem(ha[item], item, layout)
                                    if problem:
                                        errors.append(f"{pw}.items[{ii}]: {problem}")
                                elif (layout in RANGE_LAYOUTS and kind == "instrument"
                                      and isinstance(instruments.get(item), dict)
                                      and not all(finite_number(instruments[item].get(k)) for k in ("min", "max"))):
                                    errors.append(f"{pw}.items[{ii}]: instrument {item!r} needs min and max "
                                                  f"on layout {layout!r}")
    return errors


STATUS_LAYOUT = "status-grid"


def _ha_layout_problem(entry, item: str, layout: str) -> str | None:
    """Why a Home Assistant item cannot be shown on a layout that accepts the type, or None.

    Numeric items behave like instruments (a bar or an arc also needs min and max); a binary or
    state item is a word, which only the status-grid can show.
    """
    if not isinstance(entry, dict):
        return None
    if entry.get("kind") in HA_STATE_KINDS:
        if layout != STATUS_LAYOUT:
            return (f"Home Assistant item {item!r} is a {entry['kind']} item; layout {layout!r} shows "
                    f"numbers, only {STATUS_LAYOUT} can show it")
        return None
    if layout in RANGE_LAYOUTS and not all(finite_number(entry.get(k)) for k in ("min", "max")):
        return f"Home Assistant item {item!r} needs min and max on layout {layout!r}"
    return None


def _slot_problem(slot: dict, kind: str, item: str, layout: str, instruments, ha=None) -> str | None:
    """Why ``item`` cannot fill ``slot`` of ``layout``, or None."""
    if kind not in slot["types"]:
        return (f"layout {layout!r} does not accept {kind} items here ({item!r}); "
                f"this slot takes {' or '.join(slot['types'])}")
    if kind == "ha":
        entry = ha.get(item) if isinstance(ha, dict) else None
        if isinstance(entry, dict) and entry.get("kind") != "binary":
            return f"Home Assistant item {item!r} must be a binary item to fill this slot"
        return None
    needs = slot.get("needs", [])
    if "numeric" in needs and kind != "instrument":
        return f"{kind} {item!r} is not numeric; this slot needs an instrument"
    inst = instruments.get(item) if kind == "instrument" and isinstance(instruments, dict) else None
    if ("min_max" in needs and isinstance(inst, dict)
            and not all(finite_number(inst.get(k)) for k in ("min", "max"))):
        return f"instrument {item!r} needs min and max on layout {layout!r}"
    return None


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle, object_pairs_hook=_no_duplicate_keys)


def load_registry(path=DEFAULT_REGISTRY):
    return load_json(path)


# --- display themes (displays/themes.json) ---------------------------------------------

HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
THEME_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
THEME_TOP_KEYS = {"schema", "themes"}
THEME_KEYS = {"description", "day", "night", "sev", "gauge", "shape"}
THEME_ROLES = ("page_bg", "tile", "label", "value", "clock", "title", "dot_ok", "dot_bad",
               "dot_unknown", "page_hi", "page_lo", "track")
SEV_NAMES = ("unknown", "ok", "warn", "alarm")
GAUGE_NAMES = SEV_NAMES + ("neutral",)
SHAPE_KEYS = {"tile_radius", "tile_pad", "tile_border_width", "tile_border"}
THEME_MODES = ("day", "night")

# Validator thresholds. Hue is in degrees; 0xRRGGBB values are compared after parsing.
NOT_GREEN_SATURATION = 0.15         # a colour this grey may sit in the green band
GREEN_HUES = (75.0, 165.0)
AMBER_HUES = (25.0, 65.0)
RED_HUE_MAX = 15.0                  # red is [345, 360) or [0, 15]
NIGHT_HUE_MAX = 50.0                # night colours: red to amber, red the strongest channel
NIGHT_NEAR_BLACK = 0x30             # every channel at or below this counts as near-black
CONTRAST_VALUE = 4.5
CONTRAST_LABEL = 3.0
CONTRAST_SEV = 4.5
CONTRAST_SEV_UNKNOWN = 3.0          # the stale/unknown pair is deliberately muted
CONTRAST_LABEL_ON_SEV = 3.0         # the theme label colour is drawn on the severity tile too
# `classic` keeps its severity tiles (changing them would change every existing display's firmware) and
# fails the label-on-severity floor: label/ok 2.13, label/warn 1.25, label/alarm 2.25. It is the only
# exemption; every other theme must pass.
LABEL_ON_SEV_EXEMPT = frozenset({"classic"})


def theme_rgb(text: str) -> int:
    return int(text[1:], 16)


def _hsv(rgb: int) -> tuple:
    r, g, b = ((rgb >> 16) & 255) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255
    high, low = max(r, g, b), min(r, g, b)
    span = high - low
    if span == 0:
        hue = 0.0
    elif high == r:
        hue = (60 * ((g - b) / span)) % 360
    elif high == g:
        hue = 60 * ((b - r) / span) + 120
    else:
        hue = 60 * ((r - g) / span) + 240
    return hue, (0.0 if high == 0 else span / high), high


def relative_luminance(rgb: int) -> float:
    def lin(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin((rgb >> 16) & 255) + 0.7152 * lin((rgb >> 8) & 255) + 0.0722 * lin(rgb & 255)


def contrast_ratio(a: int, b: int) -> float:
    hi, lo = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _in_green(rgb: int) -> bool:
    hue, sat, _ = _hsv(rgb)
    return sat >= NOT_GREEN_SATURATION and GREEN_HUES[0] <= hue <= GREEN_HUES[1]


def _is_red(rgb: int) -> bool:
    hue, sat, _ = _hsv(rgb)
    return sat >= NOT_GREEN_SATURATION and (hue <= RED_HUE_MAX or hue >= 360 - RED_HUE_MAX)


def _is_amber(rgb: int) -> bool:
    hue, sat, _ = _hsv(rgb)
    return sat >= NOT_GREEN_SATURATION and AMBER_HUES[0] <= hue <= AMBER_HUES[1]


def _night_ok(rgb: int) -> bool:
    channels = ((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255)
    if max(channels) <= NIGHT_NEAR_BLACK:
        return True
    hue, _, _ = _hsv(rgb)
    return channels[0] == max(channels) and 0 <= hue <= NIGHT_HUE_MAX


def _theme_colour(value, where: str, errors: list) -> int | None:
    if not isinstance(value, str) or not HEX_COLOR.match(value):
        errors.append(f"{where}: must be a colour string like \"#RRGGBB\"")
        return None
    return theme_rgb(value)


def _theme_block(block, where: str, keys, errors: list) -> dict:
    """Validate an object whose values are all colours and whose keys are exactly ``keys``."""
    if not isinstance(block, dict):
        errors.append(f"{where}: must be an object")
        return {}
    for key in block:
        if key not in keys:
            errors.append(f"{where}.{key}: unknown key")
    out = {}
    for key in keys:
        if key not in block:
            errors.append(f"{where}.{key}: required")
        else:
            colour = _theme_colour(block[key], f"{where}.{key}", errors)
            if colour is not None:
                out[key] = colour
    return out


def _theme_pair_block(block, where: str, errors: list) -> dict:
    if not isinstance(block, dict):
        errors.append(f"{where}: must be an object")
        return {}
    for key in block:
        if key not in SEV_NAMES:
            errors.append(f"{where}.{key}: unknown key")
    out = {}
    for key in SEV_NAMES:
        pair = block.get(key)
        if key not in block:
            errors.append(f"{where}.{key}: required")
        elif not isinstance(pair, list) or len(pair) != 2:
            errors.append(f"{where}.{key}: must be a [background, text] pair of colours")
        else:
            bg = _theme_colour(pair[0], f"{where}.{key}[0]", errors)
            fg = _theme_colour(pair[1], f"{where}.{key}[1]", errors)
            if bg is not None and fg is not None:
                out[key] = (bg, fg)
    return out


def _validate_theme(name: str, theme, errors: list) -> None:
    where = f"$.themes.{name}"
    if not isinstance(theme, dict):
        errors.append(f"{where}: must be an object")
        return
    for key in theme:
        if key not in THEME_KEYS:
            errors.append(f"{where}.{key}: unknown key")
    for key in sorted(THEME_KEYS - set(theme)):
        errors.append(f"{where}.{key}: required")
    description = theme.get("description")
    if "description" in theme and not (isinstance(description, str) and 1 <= len(description) <= 100
                                       and description.isprintable()):
        errors.append(f"{where}.description: must be a printable text of 1 to 100 characters")
    modes = {m: _theme_block(theme[m], f"{where}.{m}", THEME_ROLES, errors) for m in THEME_MODES if m in theme}
    sev, gauge = {}, {}
    for kind, store in (("sev", sev), ("gauge", gauge)):
        section = theme.get(kind)
        if kind in theme and not isinstance(section, dict):
            errors.append(f"{where}.{kind}: must be an object")
            continue
        for extra in (section or {}):
            if extra not in THEME_MODES:
                errors.append(f"{where}.{kind}.{extra}: unknown key")
        for mode in THEME_MODES:
            if section is None:
                break
            if mode not in section:
                errors.append(f"{where}.{kind}.{mode}: required")
            elif kind == "sev":
                store[mode] = _theme_pair_block(section[mode], f"{where}.sev.{mode}", errors)
            else:
                store[mode] = _theme_block(section[mode], f"{where}.gauge.{mode}", GAUGE_NAMES, errors)
    shape = theme.get("shape")
    if "shape" in theme:
        _validate_shape(shape, f"{where}.shape", errors)
    complete = (len(modes) == 2 and all(len(m) == len(THEME_ROLES) for m in modes.values())
                and all(set(sev.get(m, {})) == set(SEV_NAMES) and set(gauge.get(m, {})) == set(GAUGE_NAMES)
                        for m in THEME_MODES))
    if complete:   # the rules need every colour; structural errors were reported above
        _validate_theme_rules(where, modes, sev, gauge, errors, name)


def _validate_shape(shape, where: str, errors: list) -> None:
    if not isinstance(shape, dict):
        errors.append(f"{where}: must be an object")
        return
    for key in shape:
        if key not in SHAPE_KEYS:
            errors.append(f"{where}.{key}: unknown key")
    for key in ("tile_radius", "tile_pad", "tile_border_width"):
        value = shape.get(key)
        if key not in shape:
            errors.append(f"{where}.{key}: required")
        elif isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 64:
            errors.append(f"{where}.{key}: must be an integer from 0 to 64")
    if "tile_border" not in shape:
        errors.append(f"{where}.tile_border: required (a colour, or null for no border colour)")
    elif shape["tile_border"] is not None:
        _theme_colour(shape["tile_border"], f"{where}.tile_border", errors)
    elif shape.get("tile_border_width") not in (0, None):
        errors.append(f"{where}.tile_border: a border width above 0 needs a colour")


def _validate_theme_rules(where: str, modes: dict, sev: dict, gauge: dict, errors: list,
                          name: str = "") -> None:
    day, night = modes["day"], modes["night"]
    # Stale/unknown colours are never green.
    unknown = {"day.dot_unknown": day["dot_unknown"], "night.dot_unknown": night["dot_unknown"]}
    for mode in THEME_MODES:
        unknown[f"sev.{mode}.unknown[0]"], unknown[f"sev.{mode}.unknown[1]"] = sev[mode]["unknown"]
        unknown[f"gauge.{mode}.unknown"] = gauge[mode]["unknown"]
    for label, rgb in unknown.items():
        if _in_green(rgb):
            errors.append(f"{where}.{label}: a stale/unknown colour must not be green "
                          f"(hue {GREEN_HUES[0]:.0f}-{GREEN_HUES[1]:.0f} degrees)")
    # Night keeps to red/amber (or near-black) so night vision survives.
    night_colours = {f"night.{k}": v for k, v in night.items()}
    for kind, section in (("sev", sev["night"]), ("gauge", gauge["night"])):
        for key, value in section.items():
            for i, rgb in enumerate(value if isinstance(value, tuple) else (value,)):
                night_colours[f"{kind}.night.{key}" + (f"[{i}]" if isinstance(value, tuple) else "")] = rgb
    for label, rgb in night_colours.items():
        if not _night_ok(rgb):
            errors.append(f"{where}.{label}: a night colour must be red to amber (hue 0-{NIGHT_HUE_MAX:.0f} "
                          "degrees, red the strongest channel) or near-black")
    # Day severity colours sit in their hue bands.
    bands = (("ok", _in_green, "green"), ("warn", _is_amber, "amber"), ("alarm", _is_red, "red"))
    for key, check, band in bands:
        if not check(sev["day"][key][0]):
            errors.append(f"{where}.sev.day.{key}[0]: must be {band}")
        if not check(gauge["day"][key]):
            errors.append(f"{where}.gauge.day.{key}: must be {band}")
    # Contrast (WCAG). Day only: the night palette is deliberately dim, so its contrast is not
    # held to these floors (classic night value/tile is about 3.1:1 and label/tile about 1.7:1).
    if contrast_ratio(day["value"], day["tile"]) < CONTRAST_VALUE:
        errors.append(f"{where}.day.value: contrast against day.tile must be at least {CONTRAST_VALUE}:1")
    if contrast_ratio(day["label"], day["tile"]) < CONTRAST_LABEL:
        errors.append(f"{where}.day.label: contrast against day.tile must be at least {CONTRAST_LABEL}:1")
    # Severity pairs, day. The unknown pair is deliberately muted (classic is about 3.85:1).
    for key, (bg, fg) in sev["day"].items():
        floor = CONTRAST_SEV_UNKNOWN if key == "unknown" else CONTRAST_SEV
        if contrast_ratio(bg, fg) < floor:
            errors.append(f"{where}.sev.day.{key}: text/background contrast must be at least {floor}:1")
        # The label is not recoloured by severity, so it must also be legible on the severity tile.
        if name not in LABEL_ON_SEV_EXEMPT and contrast_ratio(day["label"], bg) < CONTRAST_LABEL_ON_SEV:
            errors.append(f"{where}.sev.day.{key}: day.label on the tile background must be at least "
                          f"{CONTRAST_LABEL_ON_SEV}:1")


def validate_themes(data) -> list[str]:
    """Validate a parsed themes.json; return the list of problems (empty when valid)."""
    if not isinstance(data, dict):
        return ["$: themes file must be an object"]
    errors: list = []
    for key in data:
        if key not in THEME_TOP_KEYS:
            errors.append(f"$.{key}: unknown key")
    if data.get("schema") != 1:
        errors.append("$.schema: must be 1")
    themes = data.get("themes")
    if not isinstance(themes, dict) or not themes:
        errors.append("$.themes: must be a non-empty object")
        return errors
    if "classic" not in themes:
        errors.append("$.themes.classic: required (the built-in theme)")
    for name, theme in themes.items():
        if not THEME_ID.match(name):
            errors.append(f"$.themes.{name}: theme id must be lowercase letters, digits and hyphens")
        _validate_theme(name, theme, errors)
    return errors


def load_themes(path=None):
    """Load and validate themes.json; raise ValueError listing every problem."""
    data = load_json(path or DEFAULT_THEMES)
    problems = validate_themes(data)
    if problems:
        raise ValueError("invalid themes file:\n  " + "\n  ".join(problems))
    return data


def theme_ids(path=None) -> list:
    """The theme ids of themes.json (validated), the built-in classic first, the rest sorted."""
    names = list(load_themes(path)["themes"])
    return ["classic"] + sorted(name for name in names if name != "classic")
