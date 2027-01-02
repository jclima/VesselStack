#!/usr/bin/env python3
"""Home Assistant starter setup for VesselStack: Signal K sensors and a dashboard, generated for the boat.

Run through ``sudo vesselstackctl ha-setup plan|apply|status|remove``. This tool only prepares and
records the generated files under the Home Assistant configuration directory; the shell orchestrates the
parts that touch ``configuration.yaml``, ``check_config`` and the Home Assistant restart, in this order::

    apply:   stage (prompts, writes files, keeps rollback copies)  ->  [shell: managed block, check_config,
             restart]  ->  commit (records hashes and answers)  or  rollback (restores the previous files)
    remove:  [shell: removes the managed block]  ->  remove-files (deletes unedited generated files)

The tool never calls back into vesselstackctl and never stores the Signal K token (only a flag that the
generated files carry one). Standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _dir in (_HERE, _HERE.parent / "displays", _HERE.parent / "common"):   # python3 -I does not add the script directory
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
import catalog  # noqa: E402
import hasetup_render as render  # noqa: E402
import inventory  # noqa: E402

STATE_SCHEMA = 1
STATE_REL = Path("config") / "ha-setup.json"
MAX_FILE = 1 << 20
STORAGE_PREFIX = ".storage/"
STORAGE_RETRIES = 5   # extra attempts at a transient refusal while reading Home Assistant's .storage
STORAGE_RETRY_SLEEP = 1.0
SECRETS_REL = render.SECRETS_FILE
HA_DIR = "homeassistant"
SECRET_CHANGED = 20   # sync-secret exit status: the secrets file was rewritten (Home Assistant must restart to read it)


class Unsafe(Exception):
    """The Home Assistant configuration tree is not something this tool may write into."""


class Transient(Unsafe):
    """A refusal that may clear by itself: Home Assistant's atomic save of a .storage file briefly gives it a second link or swaps
    its inode. Read retries these a few times; every other refusal (symlink, not a regular file, too large) is final at once."""


class Fail(Exception):
    """A user-facing failure (exit 1)."""


# --- safe file access under <data>/homeassistant ------------------------------------------

class Tree:
    """Directory-fd based access to the Home Assistant configuration directory.

    Every component is opened with O_NOFOLLOW; directories writable by group or others are refused;
    files must be plain single-link regular files; writes go through a temporary file and rename(2) in the
    same directory descriptor. Home Assistant's container runs as root and can write this tree, so a
    symlink planted there must never redirect a root write.
    """

    def __init__(self, data_root):
        self.data_root = str(data_root)

    def _open_dir(self, parts, create=False, created=None, prefix=()):
        try:
            fd = os.open(self.data_root, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            raise Fail(f"data directory {self.data_root} does not exist")
        walked: list = []
        try:
            for index, part in enumerate([HA_DIR] + list(parts)):
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                try:
                    nfd = os.open(part, flags, dir_fd=fd)
                except FileNotFoundError:
                    if not create or index == 0:
                        raise Fail("Home Assistant configuration directory not found" if index == 0 else f"{part} is missing")
                    os.mkdir(part, 0o755, dir_fd=fd)
                    nfd = os.open(part, flags, dir_fd=fd)
                    os.fchmod(nfd, 0o755)
                    if created is not None:
                        created.append("/".join(walked + [part]))
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise Unsafe(f"{part} is a symlink or not a directory")
                    raise
                os.close(fd)
                fd = nfd
                if index > 0:
                    walked.append(part)
                if os.fstat(fd).st_mode & 0o022:
                    raise Unsafe(f"{part} is writable by group or others")
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _split(rel):
        parts = rel.split("/")
        return parts[:-1], parts[-1]

    def read(self, rel, limit=MAX_FILE):
        """The file's bytes, or None when it does not exist."""
        dirs, name = self._split(rel)
        try:
            dfd = self._open_dir(dirs)
        except Fail:
            return None
        try:
            if not rel.startswith(STORAGE_PREFIX):
                return self._read_in(dfd, name, limit)
            return self._read_storage(dfd, name, limit)
        finally:
            os.close(dfd)

    @classmethod
    def _read_storage(cls, dfd, name, limit):
        """Read a file Home Assistant saves atomically (.storage). The refusals that its write can cause for a moment (a link count
        other than 1, the inode swapped while reading, the name briefly gone) are retried; the size cap and the symlink and
        not-regular-file refusals stay immediate."""
        seen = False
        for attempt in range(STORAGE_RETRIES + 1):
            try:
                data = cls._read_in(dfd, name, limit, check_swap=True)
            except Transient as exc:
                seen = True
                if attempt == STORAGE_RETRIES:
                    raise Unsafe(f"{exc} (retried {STORAGE_RETRIES} times, {STORAGE_RETRY_SLEEP:g} s apart)")
            else:
                if data is not None or not seen or attempt == STORAGE_RETRIES:
                    return data
            time.sleep(STORAGE_RETRY_SLEEP)

    @staticmethod
    def _read_in(dfd, name, limit=MAX_FILE, check_swap=False):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                raise Unsafe(f"{name} is a symlink")
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise Unsafe(f"{name} is not a plain single-link regular file of sane size")
            if info.st_nlink != 1:
                raise Transient(f"{name} is not a plain single-link regular file of sane size")
            chunks = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise Unsafe(f"{name} grew beyond the size this tool will read")
                chunks.append(chunk)
            if check_swap:   # the name must still be the file that was read
                try:
                    now = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                except FileNotFoundError:
                    raise Transient(f"{name} is not a plain single-link regular file of sane size")
                if (now.st_ino, now.st_dev) != (info.st_ino, info.st_dev):
                    raise Transient(f"{name} is not a plain single-link regular file of sane size")
            return b"".join(chunks)
        finally:
            os.close(fd)

    def write(self, rel, data, mode, created=None):
        dirs, name = self._split(rel)
        dfd = self._open_dir(dirs, create=True, created=created)
        try:
            self._read_in(dfd, name)   # refuse a symlink or odd file at the destination before replacing it
            tmp = f".{name}.{secrets.token_hex(8)}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fchmod(fd, mode)
                os.fsync(fd)
                os.close(fd)
                fd = None
                os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                if fd is not None:
                    os.close(fd)
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
                raise
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def remove(self, rel):
        dirs, name = self._split(rel)
        try:
            dfd = self._open_dir(dirs)
        except Fail:
            return
        try:
            try:
                os.unlink(name, dir_fd=dfd)
            except FileNotFoundError:
                pass
        finally:
            os.close(dfd)

    def rmdir_if_empty(self, rel_dir):
        parts = rel_dir.split("/")
        try:
            dfd = self._open_dir(parts[:-1])
        except Fail:
            return
        try:
            try:
                os.rmdir(parts[-1], dir_fd=dfd)
            except (FileNotFoundError, OSError):
                pass
        finally:
            os.close(dfd)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- state and rollback journal ---------------------------------------------------------------

def _read_plain(path: Path, limit=1 << 20):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Fail(f"cannot read {path}: {exc.strerror}")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise Fail(f"{path} is not a plain regular file of sane size")
        return os.read(fd, limit + 1)
    finally:
        os.close(fd)


def _write_plain(path: Path, data: bytes, mode: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fchmod(fd, mode)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def load_state(root):
    raw = _read_plain(Path(root) / STATE_REL)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Fail(f"{Path(root) / STATE_REL} is not valid JSON; fix or remove it")
    if not isinstance(doc, dict) or doc.get("schema") != STATE_SCHEMA:
        raise Fail(f"{Path(root) / STATE_REL} has an unsupported schema")
    return doc


def load_starter(root):
    """The starter's own state; None when only another tool's section (the "influx" key, see hainflux.py) lives in
    the file."""
    state = load_state(root)
    if state is not None and "generated_at" not in state and "generator" not in state:
        return None
    return state


def _carry_influx(root, nxt):
    """Keep the InfluxDB section (hainflux.py) when this tool rewrites the state file."""
    doc = load_state(root)
    if doc and isinstance(doc.get("influx"), dict):
        nxt["influx"] = doc["influx"]
    return nxt


def save_state(root, doc):
    _write_plain(Path(root) / STATE_REL, (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode(), 0o644)


def open_backup(path) -> Path:
    """The root-only backup directory (mode 0700, owned by the current user), created when missing."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
    finally:
        os.close(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Fail(f"{path} must be owned by the current user with mode 0700")
    return path


# --- configuration ------------------------------------------------------------------------

def settings(env=None) -> dict:
    env = os.environ if env is None else env
    return {"units": catalog.normalize_units(env.get("BOAT_UNITS", "")),
            "boat_name": render.clean_boat_name(env.get("BOAT_NAME", "")),
            "url": (env.get("SIGNALK_URL") or "http://127.0.0.1:3000").strip(),
            "token": env.get("SIGNALK_READ_TOKEN", "")}


def gather(args, cfg, state, answers_doc=None, interactive=False, roleless=()):
    """Discover the equipment: (inventory, live probe result, answers used).

    ``roleless`` are battery ids given on stdin without a role: kept as house, as before, but not confirmed.
    """
    saved = (state or {}).get("answers") or {}
    try:
        saved = inventory.validate_answers(saved)
    except inventory.AnswerError as exc:
        raise Fail(f"the saved answers in {Path(args.root) / STATE_REL} are not valid ({exc}); fix or remove that file")
    answers = dict(saved)
    origins = saved_role_origins(state, saved)
    if answers_doc is not None:
        answers.update(answers_doc)
        if "batteries" in answers_doc:   # answers given now are the owner's, unless the role was left out
            origins = {row["id"]: "unconfirmed" if row["id"] in roleless else "owner" for row in answers_doc["batteries"]}
            for ident in roleless:
                print(f'Note: battery {ident} has no "role" in the answers. It is kept as house but not confirmed; '
                      'add "role": "house", "starter" or "other" to confirm it.', file=sys.stderr)
    live = catalog.fetch_live(cfg["url"], cfg["token"])
    # The profile is read every time: it fills categories nothing answered, settles battery roles an earlier
    # revision saved without an origin, and names the primary house bank. It never overrides confirmed answers.
    profile = inventory.from_profile(args.root)
    readings = inventory.load_readings()
    saved_pins = dict((state or {}).get("pins") or {})
    inv = inventory.build(readings, answers, live, profile, origins, saved_pins)
    if interactive:
        inv = ask_equipment(readings, inv, answers, live, profile, saved_pins)
    pins = saved_pins
    pins.update(inv["pins"])
    inv["pins"] = pins
    return inv, live


def saved_role_origins(state, saved) -> dict:
    """Where the saved battery roles came from. State written before origins were recorded (revision 3) gets the
    legacy rule; recorded origins that are missing or not understood fall back to it too."""
    banks = saved.get("batteries", [])
    origins = inventory.legacy_role_origins(banks)
    recorded = (state or {}).get("role_origins")
    if isinstance(recorded, dict):
        for row in banks:
            if recorded.get(row["id"]) in inventory.ROLE_ORIGINS:
                origins[row["id"]] = recorded[row["id"]]
    return origins


# --- prompts ----------------------------------------------------------------------------------

def _role_text(row) -> str:
    return row["role"] + (", not confirmed" if row.get("role_origin") == "unconfirmed" else "")


def _show(rows, category):
    if not rows:
        return "none"
    if category == "tanks":
        return ", ".join(f"{r['kind']}:{r['id']}={r['label']}" for r in rows)
    if category == "batteries":
        return ", ".join(f"{r['id']}={r['label']} ({_role_text(r)})" for r in rows)
    return ", ".join(f"{r['id']}={r['label']}" for r in rows)


HELP = {
    "engines": ("Engines, as Signal K names them under propulsion (for example port, starboard or 0)", "port=Port, starboard=Starboard"),
    "batteries": ("Battery banks, as Signal K names them under electrical.batteries (for example shunt), each with its "
                  "role house, starter or other before a colon. Without roles the first bank is the house bank. "
                  "Enter keeps the roles as they are, confirmed or not", "house:shunt=House, starter:start=Start"),
    "tanks": ("Tanks as kind:id (kinds: fuel, freshWater, wasteWater, blackWater)", "fuel:0=Fuel, freshWater:0=Water"),
}


def ask_equipment(readings, inv, answers, live, profile, saved_pins=None):
    """Confirm or edit the three equipment lists. Blank keeps, '-' means none, otherwise a typed list."""
    if not live.get("ok"):
        print(f"Signal K was not reachable ({live.get('error')}); equipment comes from saved answers, the boat profile or your answers.")
    out: dict = {}
    typed: set = set()
    for category in ("engines", "batteries", "tanks"):
        rows = inv[category]
        source = inv["sources"].get(category, "none")
        label = {"answers": "your saved answers", "probe": "live Signal K data", "profile": "the boat profile", "none": "nothing found"}[source]
        description, example = HELP[category]
        print(f"\n{description}.\n  Currently ({label}): {_show(rows, category)}")
        for _ in range(3):
            reply = input(f"  {category.capitalize()} [Enter keeps; '-' for none; e.g. {example}]: ").strip()
            if not reply:
                out[category] = [_row(category, r) for r in rows]
                break
            if reply in ("-", "none"):
                out[category] = []
                typed.add(category)
                break
            try:
                out[category] = inventory.parse_list(reply, category)
                typed.add(category)
                break
            except inventory.AnswerError as exc:
                print(f"  {exc}")
        else:
            raise Fail("no usable answer; nothing was changed")
    merged = dict(answers)
    merged.update(out)
    # Enter keeps each bank's origin (an unconfirmed role stays unconfirmed); a typed list is the owner's answer.
    kept = {r["id"]: r["role_origin"] for r in inv["batteries"]}
    new_origins = {r["id"]: ("owner" if "batteries" in typed else kept.get(r["id"], "owner")) for r in out["batteries"]}
    return inventory.build(readings, merged, live, profile, new_origins, saved_pins)


def _row(category, r):
    row = {"id": r["id"], "label": r["label"]}
    if category == "batteries":
        row["role"] = r["role"]
    if category == "tanks":
        row["kind"] = r["kind"]
    return row


# --- planning the files -------------------------------------------------------------------

def plan_files(tree, rendered, state, force):
    """[{rel, action, mode, data, current}] where action is create|update|unchanged|keep|force."""
    recorded = (state or {}).get("files") or {}
    rows = []
    for rel, (data, mode) in rendered.files.items():
        current = tree.read(rel)
        if current is None:
            action = "create"
        elif current == data:
            action = "unchanged"
        elif rel in recorded and sha(current) == recorded[rel]:
            action = "update"
        else:
            action = "force" if force else "keep"
        rows.append({"rel": rel, "action": action, "mode": mode, "data": data, "current": current})
    if state and state.get("generator") != render.GENERATOR_REVISION:
        dependencies = {render.PACKAGE_FILE, render.TEMPLATE_FILE, render.DASHBOARD_FILE}
        edited = [r["rel"] for r in rows if r["rel"] in dependencies and r["action"] in ("keep", "force")]
        if edited:
            raise Fail("Cannot upgrade the Home Assistant package, template and dashboard together. "
                       "Save your edits separately, restore the original generated files, then run "
                       "sudo vesselstackctl ha-setup apply. Edited files: " + ", ".join(edited))
    if not rendered.files.get(SECRETS_REL) and recorded.get(SECRETS_REL):
        current = tree.read(SECRETS_REL)
        if current is not None and sha(current) == recorded[SECRETS_REL]:
            rows.append({"rel": SECRETS_REL, "action": "delete", "mode": 0o600, "data": None, "current": current})
    return rows


CORE_CONFIG_REL = ".storage/core.config"
HA_SYSTEMS = ("metric", "us_customary")


def ha_unit_system(tree) -> dict:
    """Home Assistant's unit system, read-only from ``.storage/core.config`` (same no-symlink, size-capped read).

    Returns ``{"system", "source", "note"}``; ``source`` is ``core.config`` or ``assumed`` (metric, the onboarding
    default outside the US) when the file is missing, unreadable or malformed.
    """
    assumed = {"system": "metric", "source": "assumed", "note": ""}
    try:
        raw = tree.read(CORE_CONFIG_REL)
    except (Unsafe, Fail, OSError) as exc:
        return {**assumed, "note": f"could not read {CORE_CONFIG_REL} ({exc}); assuming Home Assistant uses metric"}
    if raw is None:
        return {**assumed, "note": "Home Assistant has no saved unit system yet (not onboarded?); assuming it will use metric"}
    try:
        value = json.loads(raw.decode("utf-8"))["data"]["unit_system_v2"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        value = None
    if value not in HA_SYSTEMS:
        return {**assumed, "note": f"{CORE_CONFIG_REL} has no readable unit system; assuming Home Assistant uses metric"}
    return {"system": value, "source": "core.config", "note": ""}


REGISTRY_REL = ".storage/core.entity_registry"
REGISTRY_LIMIT = 32 << 20


_PLATFORM_RE = re.compile(r"[a-z0-9_]{1,64}")
_ENTITY_ID_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


def _safe_platform(value):
    """A registry platform name only when it is plain (the registry is written by any integration: untrusted)."""
    return value if isinstance(value, str) and _PLATFORM_RE.fullmatch(value) else None


def registry_check(tree, planned) -> dict:
    """Warn-only look at Home Assistant's entity registry (read-only, ``.storage/core.entity_registry``).

    An entity id that is already registered to another platform or unique id would make Home Assistant create the
    new entity as ``<id>_2``, and the generated dashboard would point at the old entity. Returns
    ``{"checked": bool, "note": str, "collisions": [{entity_id, platform, would_become, reason}]}``; nothing here fails.
    """
    out = {"checked": False, "note": "", "collisions": []}
    try:
        raw = tree.read(REGISTRY_REL, REGISTRY_LIMIT)
    except (Unsafe, Fail, OSError) as exc:
        out["note"] = f"could not read {REGISTRY_REL} ({exc}); entity id collisions were not checked"
        return out
    if raw is None:
        return out
    try:
        entries = json.loads(raw.decode("utf-8"))["data"]["entities"]
        if not isinstance(entries, list):
            raise TypeError("entities is not a list")
        taken = {e["entity_id"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("entity_id"), str)
                 and _ENTITY_ID_RE.fullmatch(e["entity_id"])}
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        out["note"] = f"{REGISTRY_REL} is not in the expected format; entity id collisions were not checked"
        return out
    out["checked"] = True
    for row in planned:
        if not _ENTITY_ID_RE.fullmatch(row["entity_id"]):
            continue   # never echo an id Home Assistant could not have registered
        have = taken.get(row["entity_id"])
        if have is None:
            continue
        same_platform = have.get("platform") == row["platform"]
        if same_platform and have.get("unique_id") == row["unique_id"]:
            continue   # our own entity from an earlier apply
        n = 2
        while f"{row['entity_id']}_{n}" in taken:
            n += 1
        platform = _safe_platform(have.get("platform"))
        reason = ((f"already registered by the {platform} platform" if platform else "already registered by another platform")
                  if not same_platform else "already registered with a different unique id")
        out["collisions"].append({"entity_id": row["entity_id"], "platform": platform,
                                  "would_become": f"{row['entity_id']}_{n}", "reason": reason})
    return out


def unit_note(boat_units: str, ha: dict, omitted: int) -> str:
    """The sentence shown when Home Assistant's unit system differs from BOAT_UNITS (empty when it matches)."""
    if ha["system"] == boat_units:
        return ""
    names = {"metric": "metric", "us_customary": "US customary"}
    return (f"Home Assistant is set to {names[ha['system']]}; the boat uses {names[boat_units]}. Sensors keep VesselStack's units "
            f"(device class omitted for {omitted} sensors). To change, set Settings -> System -> General -> Unit system, "
            "then rerun ha-setup.")


def describe(cfg, inv, live, rows, block_plan, rendered, ha=None, registry=None):
    kinds = {}
    for entity in rendered.entities:
        kinds[entity.split(".")[0]] = kinds.get(entity.split(".")[0], 0) + 1
    return {
        "units": cfg["units"], "boat_name": cfg["boat_name"], "signalk_url": cfg["url"],
        "token": bool(cfg["token"]), "probe": {"ok": bool(live.get("ok")), "error": live.get("error")},
        "sources": inv["sources"], "missing": inv["missing"],
        "capped": {k: {"found": v[0], "kept": v[1]} for k, v in (inv.get("capped") or {}).items()},
        "engines": [{"id": e["id"], "label": e["label"], "detected": e["detected"]} for e in inv["engines"]],
        "batteries": [{"id": b["id"], "label": b["label"], "role": b["role"], "role_origin": b["role_origin"],
                       "role_confirmed": b["role_origin"] != "unconfirmed", "detected": b["detected"]}
                      for b in inv["batteries"]],
        "primary_battery": inv.get("primary_battery"), "role_review": inv.get("role_review", []),
        "tanks": [{"kind": t["kind"], "id": t["id"], "label": t["label"], "detected": t["detected"]} for t in inv["tanks"]],
        "navigation": sorted(k for k, v in inv["navigation"].items() if v), "tide": inv["tide"],
        "position": bool(rendered.build.ent["pos"]), "entities": kinds,
        "files": [{"path": r["rel"], "action": r["action"]} for r in rows],
        "configuration_yaml": block_plan,
        "ha_units": {"system": ha["system"], "source": ha["source"], "note": ha["note"],
                     "device_class_omitted": rendered.build.dc_omitted,
                     "differs": unit_note(cfg["units"], ha, rendered.build.dc_omitted)} if ha else None,
        "registry": registry or {"checked": False, "note": "", "collisions": []},
        "dashboard": {"path": render.DASHBOARD_FILE, "key": render.DASHBOARD_KEY,
                      "registration": render.DASHBOARD_REGISTRATION,
                      "views": [view["title"] for view in render.build_dashboard(rendered.build)["views"]]},
    }


BLOCK_TEXT = {
    "add": "add the managed packages block", "create": "create configuration.yaml with the managed packages block",
    "noop": "already includes the packages (no change)", "none": "add the managed packages block",
    "missing": "create configuration.yaml with the managed packages block", "manual": "you added the packages line yourself (no change)",
    "managed": "already includes the packages (no change)",
    "replace": "update the managed packages block",
    "conflict": "has its own top-level section VesselStack must not change: add the line shown by apply yourself",
    "unsafe": "cannot be changed safely", "broken": "has damaged VesselStack markers",
}


def print_plan(info, written=False):
    out = print
    out("Home Assistant starter setup" + ("" if written else " - plan (nothing is written)"))
    out(f"  Units: {info['units']}   Dashboard title: {info['boat_name']}")
    hu = info.get("ha_units")
    if hu:
        out(f"  Home Assistant unit system: {hu['system']}" + ("" if hu["source"] == "core.config" else " (assumed)"))
        if hu["note"]:
            out(f"  Note: {hu['note']}.")
        if hu["differs"]:
            out(f"  Note: {hu['differs']}")
    probe = info["probe"]
    out(f"  Signal K: {info['signalk_url']}  ({'live data read' if probe['ok'] else 'not reachable: ' + str(probe['error'])};"
        f" read token {'set' if info['token'] else 'not set'})")
    for category, rows in (("Engines", info["engines"]), ("Battery banks", info["batteries"]), ("Tanks", info["tanks"])):
        key = {"Engines": "engines", "Battery banks": "batteries", "Tanks": "tanks"}[category]
        text = ", ".join((f"{r['kind']}:" if "kind" in r else "") + f"{r['id']} \"{r['label']}\""
                         + (f" role {r['role']}" if "role" in r else "")
                         + (" (not confirmed)" if r.get("role_confirmed") is False else "")
                         + ("" if r["detected"] else " (declared, no data yet)")
                         for r in rows) or "none (left out)"
        out(f"  {category} [{info['sources'].get(key, 'none')}]: {text}")
    if info.get("primary_battery"):
        out(f"  Primary house bank: {info['primary_battery']} (boat profile)")
    if info.get("role_review"):
        out(f"  Note: battery roles saved by an earlier setup are not confirmed ({', '.join(info['role_review'])}). "
            "The dashboard does not treat them as the house bank. To confirm, run sudo vesselstackctl ha-setup apply "
            "and answer the battery question with roles, for example house:shunt=House, starter:start=Start.")
    for key, cut in sorted((info.get("capped") or {}).items()):
        out(f"  Note: {cut['found']} {key} were detected or declared; only {cut['kept']} are generated, declared ones first "
            "(declare the ones you want with your own answers).")
    out(f"  Navigation: {', '.join(info['navigation']) or 'none'}   Tide: {'yes' if info['tide'] else 'no'}   Position map: {'yes' if info['position'] else 'no'}")
    out("  Dashboard views: " + ", ".join(info["dashboard"]["views"]))
    out("  Entities: " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(info["entities"].items())))
    out("  Files under the Home Assistant configuration directory:")
    for row in info["files"]:
        note = {"keep": " (edited since generation: kept; use --force to replace after a backup)",
                "force": " (edited: replaced after a backup)", "delete": " (no longer needed)"}.get(row["action"], "")
        out(f"    {row['action']:<9} {row['path']}{note}")
    out(f"  configuration.yaml: {BLOCK_TEXT.get(info['configuration_yaml'], info['configuration_yaml'])}")
    reg = info.get("registry") or {}
    if reg.get("note"):
        out(f"  Note: {reg['note']}.")
    for hit in reg.get("collisions") or []:
        out(f"  WARNING: {hit['entity_id']} is {hit['reason']} in Home Assistant's entity registry, so the new entity would be "
            f"created as {hit['would_become']} and the generated dashboard would show the old one. Delete or rename the old entity "
            "(Settings, Devices & services, Entities), then rerun.")


# --- commands -------------------------------------------------------------------------------

def _write_result(path, values):
    if not path:
        return
    lines = []
    for key, value in values.items():
        text = str(value).replace("\n", " ").replace("\r", " ")
        lines.append(f"{key}={text}")
    _write_plain(Path(path), ("\n".join(lines) + "\n").encode(), 0o600)


def cmd_plan(args):
    cfg = settings()
    state = load_starter(args.root)
    answers_doc, roleless = _stdin_answers() if args.answers_stdin else (None, ())
    inv, live = gather(args, cfg, state, answers_doc, roleless=roleless)
    token = cfg["token"] if render.TOKEN_RE.match(cfg["token"] or "") else ""
    ha = ha_unit_system(Tree(args.data))
    rendered = render.render(inv, cfg["units"], cfg["boat_name"], cfg["url"], token, inv["pins"], ha["system"])
    rows = plan_files(Tree(args.data), rendered, state, args.force)
    info = describe(cfg, inv, live, rows, args.block_plan, rendered, ha, registry_check(Tree(args.data), rendered.planned))
    if cfg["token"] and not token:
        info["token_problem"] = "the configured read token cannot be written safely; fix SIGNALK_READ_TOKEN"
    if args.json:
        print(json.dumps(info, indent=2, sort_keys=True))
    else:
        print_plan(info)
        if info.get("token_problem"):
            print("  WARNING: " + info["token_problem"])
        print("\nNext: sudo vesselstackctl ha-setup apply")
    return 0


def _stdin_answers():
    """Validated answers from stdin, and the battery ids given without a role (in order)."""
    raw = sys.stdin.buffer.read(65537)
    if len(raw) > 65536:
        raise Fail("answers are too large")
    try:
        doc = json.loads(raw.decode("utf-8"))
        answers = inventory.validate_answers(doc)
    except (UnicodeDecodeError, ValueError) as exc:
        raise Fail(f"answers are not valid: {exc}")
    roleless = tuple(row["id"] for row, given in zip(answers.get("batteries", []), doc.get("batteries", []))
                     if "role" not in given)
    return answers, roleless


def cmd_stage(args):
    cfg = settings()
    tree = Tree(args.data)
    pending = Path(args.backup) / "pending"
    if pending.exists():
        _restored, edited = _rollback(args)
        print("An earlier apply did not finish; its files were rolled back first.")
        _print_kept(edited)
    state = load_starter(args.root)
    answers_doc, roleless = _stdin_answers() if args.answers_stdin else (None, ())
    interactive = not (args.yes or args.answers_stdin)
    if interactive and not sys.stdin.isatty():
        raise Fail("apply needs a terminal to ask questions; use --yes (saved answers and live data) or --answers-stdin")
    inv, live = gather(args, cfg, state, answers_doc, interactive, roleless)
    token = cfg["token"]
    if token and not render.TOKEN_RE.match(token):
        raise Fail("SIGNALK_READ_TOKEN has characters or a length that cannot be written safely; nothing was changed")
    ha = ha_unit_system(tree)
    rendered = render.render(inv, cfg["units"], cfg["boat_name"], cfg["url"], token, inv["pins"], ha["system"])
    rows = plan_files(tree, rendered, state, args.force)
    info = describe(cfg, inv, live, rows, args.block_plan, rendered, ha, registry_check(tree, rendered.planned))
    print_plan(info, written=True)
    for category in inv["missing"]:
        print(f"  Note: no {category} found or answered; none are generated.")
    if interactive:
        reply = input("\nWrite these files? [Y/n]: ").strip().lower()
        if reply not in ("", "y", "yes"):
            raise Fail("cancelled; nothing was changed")
    backup = open_backup(args.backup)
    created: list = []
    journal = {"files": [], "created_dirs": created}
    todo = [r for r in rows if r["action"] in ("create", "update", "force", "delete")]
    if todo:
        (pending / "files").mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(pending, 0o700)
        os.chmod(pending / "files", 0o700)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _prune_edited(backup, extra=1 if any(r["action"] == "force" for r in todo) else 0)
        for n, row in enumerate(todo):
            entry = {"rel": row["rel"], "existed": row["current"] is not None, "mode": row["mode"], "copy": f"{n}.orig",
                     "wrote": sha(row["data"]) if row["data"] is not None else None}
            if row["current"] is not None:
                _write_plain(pending / "files" / entry["copy"], row["current"], 0o600)
                info_mode = _mode_of(tree, row["rel"])
                entry["mode"] = info_mode if info_mode is not None else row["mode"]
                if row["action"] == "force":
                    _keep_copy(backup, stamp, row["rel"], row["current"])
            journal["files"].append(entry)
        _write_plain(pending / "journal.json", json.dumps(journal).encode(), 0o600)
    try:
        for row in todo:
            if row["action"] == "delete":
                tree.remove(row["rel"])
            else:
                tree.write(row["rel"], row["data"], row["mode"], created)
    except BaseException:
        _write_plain(pending / "journal.json", json.dumps(journal).encode(), 0o600) if todo else None
        _rollback(args, quiet=True)
        raise
    files_state = dict((state or {}).get("files") or {})
    for row in rows:
        if row["action"] in ("create", "update", "force", "unchanged"):
            files_state[row["rel"]] = sha(row["data"])
        elif row["action"] == "delete":
            files_state.pop(row["rel"], None)
    nxt = {"schema": STATE_SCHEMA, "generator": render.GENERATOR_REVISION, "units": cfg["units"],
           "boat_name": cfg["boat_name"], "signalk_url": cfg["url"], "token": bool(token),
           "ha_units": ha["system"],
           "dashboard_registration": render.DASHBOARD_REGISTRATION,
           "answers": inventory.answers_of(inv), "role_origins": inventory.role_origins_of(inv),
           "pins": inv["pins"], "files": files_state,
           "created_dirs": sorted(set(((state or {}).get("created_dirs") or []) + created)),
           "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    _carry_influx(args.root, nxt)
    if todo:
        journal["next_state"] = nxt
    else:
        pending.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(pending, 0o700)
        journal["next_state"] = nxt
    _write_plain(pending / "journal.json", json.dumps(journal).encode(), 0o600)
    kept = [r["rel"] for r in rows if r["action"] == "keep"]
    changed = [r for r in rows if r["action"] in ("create", "update", "force", "delete")]
    for rel in kept:
        print(f"  Kept your edited {rel}; it was not overwritten (use --force to replace it after a backup).")
    _write_result(args.result, {"RESULT": "ok", "CHANGED": len(changed), "CHECK": 1 if changed else 0, "KEPT": len(kept),
                                "TITLE": cfg["boat_name"]})
    return 0


def _mode_of(tree, rel):
    dirs, name = tree._split(rel)
    try:
        dfd = tree._open_dir(dirs)
    except Fail:
        return None
    try:
        return stat.S_IMODE(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode) & 0o777
    except OSError:
        return None
    finally:
        os.close(dfd)


def cmd_commit(args):
    pending = Path(args.backup) / "pending"
    raw = _read_plain(pending / "journal.json")
    if raw is None:
        raise Fail("nothing to commit")
    journal = json.loads(raw)
    nxt = journal["next_state"]
    nxt.pop("influx", None)   # the stage-time copy is stale if ha-influx changed its section since; take the current one
    _carry_influx(args.root, nxt)
    save_state(args.root, nxt)
    _drop(pending)
    return 0


def _drop(pending: Path):
    for sub in ("files",):
        folder = pending / sub
        if folder.is_dir():
            for item in folder.iterdir():
                item.unlink()
            folder.rmdir()
    for item in pending.iterdir() if pending.is_dir() else []:
        item.unlink()
    if pending.is_dir():
        pending.rmdir()


def _stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _keep_copy(backup: Path, stamp: str, rel: str, data: bytes) -> Path:
    """A root-only copy of a user-edited file under <backup>/edited-<stamp>/."""
    kept = backup / f"edited-{stamp}"
    kept.mkdir(mode=0o700, exist_ok=True)
    _write_plain(kept / rel.replace("/", "__"), data, 0o600)
    return kept


def _prune_edited(backup: Path, keep=5, extra=0):
    """Keep only the newest ``keep`` (less ``extra`` about to be created) edited-* copy directories."""
    try:
        dirs = sorted(p for p in backup.glob("edited-*") if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    limit = max(keep - extra, 0)
    for old in (dirs[:-limit] if limit else dirs):
        shutil.rmtree(old, ignore_errors=True)


def _print_kept(edited):
    for rel, where in edited:
        print(f"  Kept {rel}: it changed after the interrupted apply wrote it, so it was NOT touched. Copy: {where}.")


def pending_exists(backup) -> bool:
    try:
        return (Path(backup) / "pending").exists()
    except OSError:
        return False


def _rollback(args, quiet=False):
    """Undo an unfinished apply. A file is only touched when it still has the bytes this tool wrote (the journal
    records their sha256); anything else was edited since and is kept, with a copy in <backup>/edited-<stamp>/.

    Returns (rolled_back, [(rel, copy directory)] of the files that were kept)."""
    pending = Path(args.backup) / "pending"
    raw = _read_plain(pending / "journal.json")
    if raw is None:
        if pending.is_dir():
            _drop(pending)
        return False, []
    journal = json.loads(raw)
    tree = Tree(args.data)
    edited: list = []
    stamp = _stamp()
    for entry in reversed(journal.get("files", [])):
        rel = entry["rel"]
        try:
            current = tree.read(rel)
        except (Unsafe, Fail):
            continue   # nothing this tool wrote can sit behind a symlink or an odd file
        orig = _read_plain(pending / "files" / entry["copy"]) if entry["existed"] else None
        if entry["existed"] and orig is None:
            continue
        cur_sha = sha(current) if current is not None else None
        if cur_sha == (sha(orig) if orig is not None else None):
            continue   # already as it was before the apply
        if cur_sha != entry.get("wrote"):
            if current is None:   # the user deleted it after the apply wrote it: their choice, nothing to copy
                edited.append((rel, "nowhere (you deleted it; it stays deleted)"))
                continue
            where = _keep_copy(open_backup(args.backup), stamp, rel, current)
            edited.append((rel, str(where)))
            continue
        if entry["existed"]:
            tree.write(rel, orig, entry["mode"] & 0o777)
        else:
            tree.remove(rel)
    for rel in reversed(journal.get("created_dirs", [])):
        tree.rmdir_if_empty(rel)
    _drop(pending)
    if edited:
        _prune_edited(Path(args.backup))
    return True, edited


def cmd_rollback(args):
    restored, edited = _rollback(args)
    _print_kept(edited)
    if not args.quiet:
        print("Restored the previous Home Assistant files." if restored else "Nothing to roll back.")
    return 0


def cmd_remove_files(args):
    state = load_starter(args.root)
    if state is None:
        print("No generated Home Assistant files are recorded; nothing to remove.")
        _write_result(args.result, {"RESULT": "ok", "REMOVED": 0, "KEPT": 0})
        return 0
    tree = Tree(args.data)
    removed, kept = [], []
    files = dict(state.get("files") or {})
    for rel, digest in sorted(files.items()):
        current = tree.read(rel)
        if current is None:
            files.pop(rel)
        elif sha(current) == digest:
            tree.remove(rel)
            removed.append(rel)
            files.pop(rel)
        else:
            kept.append(rel)
    for rel in sorted(state.get("created_dirs") or [], key=lambda d: -d.count("/")):
        tree.rmdir_if_empty(rel)
    for rel in removed:
        print(f"  Removed {rel}")
    for rel in kept:
        print(f"  Kept {rel}: you edited it. Delete it yourself when you no longer need it.")
    if kept or not args.purge:
        state["files"] = files
        state["removed"] = True
        save_state(args.root, state)   # keeps the saved labels (answers) for the next apply
    else:
        influx = (load_state(args.root) or {}).get("influx")
        if isinstance(influx, dict):
            save_state(args.root, {"schema": STATE_SCHEMA, "influx": influx})   # the purge forgets the labels, not the InfluxDB record
        else:
            try:
                os.unlink(Path(args.root) / STATE_REL)
            except FileNotFoundError:
                pass
    _write_result(args.result, {"RESULT": "ok", "REMOVED": len(removed), "KEPT": len(kept)})
    return 0


def cmd_sync_secret(args):
    """Rewrite the generated secrets file when the Signal K read token changes (token only via the environment)."""
    state = load_starter(args.root)
    if not state or state.get("removed") or not state.get("token"):
        if state and not state.get("removed") and os.environ.get("HASETUP_TOKEN"):
            print("Home Assistant sensors were generated without a Signal K token; to use the new one run: sudo vesselstackctl ha-setup apply")
        return 0
    tree = Tree(args.data)
    token = os.environ.get("HASETUP_TOKEN", "")
    current = tree.read(SECRETS_REL)
    recorded = (state.get("files") or {}).get(SECRETS_REL)
    if current is None or recorded is None or sha(current) != recorded:
        print("The Home Assistant secrets file was edited or is missing; run: sudo vesselstackctl ha-setup apply --force")
        return 0
    if token and not render.TOKEN_RE.match(token):
        print("The new Signal K read token cannot be written safely to the Home Assistant secrets file.", file=sys.stderr)
        return 1
    data = render.secrets_text(token).encode()
    if data == current:
        return 0
    tree.write(SECRETS_REL, data, 0o600)
    state["files"][SECRETS_REL] = sha(data)
    state["secret_empty"] = not token
    save_state(args.root, state)
    print("Updated the Signal K token in the Home Assistant secrets file.")
    return SECRET_CHANGED


def _pending_warning(args):
    if pending_exists(args.backup):
        return ["an earlier ha-setup apply did not finish (its files are not committed). Fix: sudo vesselstackctl ha-setup apply "
                "(rolls the unfinished files back first, keeping anything you edited since) or: sudo vesselstackctl ha-setup remove"]
    return []


def _warnings(args, cfg, state):
    warn = _pending_warning(args)
    if not state or state.get("removed"):
        return warn
    fix = "sudo vesselstackctl ha-setup apply"
    if state.get("units") != cfg["units"]:
        warn.append(f"BOAT_UNITS is {cfg['units']} but the Home Assistant sensors were generated for {state.get('units')}. Fix: {fix}")
    if state.get("ha_units"):
        now = ha_unit_system(Tree(args.data))
        if now["source"] == "core.config" and now["system"] != state["ha_units"]:
            warn.append(f"Home Assistant's unit system changed from {state['ha_units']} to {now['system']} since the sensors were "
                        f"generated (device classes were chosen for the old one, and Home Assistant keeps a sensor's unit from when "
                        f"it was first created). Fix: {fix}")
    if state.get("boat_name") != cfg["boat_name"]:
        warn.append(f"BOAT_NAME changed since the Home Assistant dashboard was generated. Fix: {fix}")
    if state.get("signalk_url") != cfg["url"]:
        warn.append(f"SIGNALK_URL changed since the Home Assistant sensors were generated. Fix: {fix}")
    if state.get("generator") != render.GENERATOR_REVISION:
        warn.append(f"the Home Assistant setup was generated by an older tool revision. Fix: {fix}")
    if state.get("token"):
        if cfg["token"]:
            try:
                current = Tree(args.data).read(SECRETS_REL)
            except (Unsafe, Fail):
                current = None
            if current is None:
                if os.geteuid() == 0:
                    warn.append(f"the Home Assistant secrets file is missing. Fix: {fix}")
                else:
                    warn.append("cannot check the Home Assistant secrets file without root; rerun with sudo")
            elif current != render.secrets_text(cfg["token"]).encode():
                warn.append(f"the Signal K read token differs from the one in the Home Assistant secrets file. Fix: {fix}")
        elif not state.get("secret_empty"):
            warn.append(f"the Signal K read token was removed since the Home Assistant sensors were generated. Fix: {fix}")
    elif cfg["token"]:
        warn.append(f"a Signal K read token was added since the Home Assistant sensors were generated. Fix: {fix}")
    for rel in sorted((state.get("files") or {})):
        try:
            current = Tree(args.data).read(rel)
        except (Unsafe, Fail):
            current = None
        if current is None:
            warn.append(f"generated file {rel} is missing. Fix: {fix}")
    block = getattr(args, "block_state", "")
    if block == "conflict+managed" and state.get("files"):
        warn.append("Home Assistant's configuration.yaml has your own homeassistant: section AND the VesselStack managed block: a "
                    "duplicate key only logs a warning and the last one silently wins. Remove the block (sudo vesselstackctl ha-setup remove) "
                    "and wire the packages into your own section (sudo vesselstackctl ha-setup apply prints the lines for your form)")
    elif (block in ("none", "missing") or block.startswith("conflict")) and state.get("files"):
        warn.append("Home Assistant's configuration.yaml no longer includes the VesselStack packages"
                    + (" (it has its own homeassistant: section: sudo vesselstackctl ha-setup apply prints the lines to add to it)"
                       if block.startswith("conflict") else f". Fix: {fix}"))
    return warn


def cmd_status(args):
    cfg = settings()
    state = load_starter(args.root)
    if not state or (state.get("removed") and not state.get("files")):
        print("Home Assistant starter setup: not generated. See what it would create: sudo vesselstackctl ha-setup plan")
        for line in _pending_warning(args):
            print(f"WARN {line}")
        return 0
    print(f"Home Assistant starter setup: generated {state.get('generated_at', '?')} (units {state.get('units')}, dashboard '{state.get('boat_name')}')")
    if state.get("removed"):
        print("  The managed block was removed; the files listed below were kept because you edited them.")
    tree = Tree(args.data)
    for rel, digest in sorted((state.get("files") or {}).items()):
        try:
            current = tree.read(rel)
        except (Unsafe, Fail):
            current = None
        status = "missing" if current is None else ("as generated" if sha(current) == digest else "edited by you (kept on remove)")
        print(f"  {rel}: {status}")
    print(f"  configuration.yaml: {getattr(args, 'block_state', '') or 'unknown'}")
    for line in _warnings(args, cfg, state):
        print(f"WARN {line}")
    return 0


def cmd_check(args):
    cfg = settings()
    state = load_starter(args.root)
    if not state or state.get("removed"):
        for line in _pending_warning(args):
            print(f"WARN Home Assistant starter setup: {line}", file=sys.stderr)
        return 0
    warns = _warnings(args, cfg, state)
    for line in warns:
        print(f"WARN Home Assistant starter setup: {line}", file=sys.stderr)
    if not warns:
        print("OK   Home Assistant starter setup matches BOAT_UNITS, BOAT_NAME and the Signal K token")
    return 0


# --- check_config output: summarised, secrets masked ------------------------------------------
# `check_config` echoes resolved !secret values in its error text, so its raw output is never printed or stored.

CHECK_HEADERS = re.compile(
    r"Incorrect config|Setup of package|Invalid config|Integration error|Platform error|"
    r"Secret\b.*\bnot defined|Failed config|Successful config \(partial\)", re.I)
CHECK_FAILURE_MARKS = re.compile(r"Incorrect config|Successful config \(partial\)|Setup of package", re.I)
CHECK_KEYED = re.compile(r"(?i)\b(\w*token|\w*password|api_key|authorization)(\s*[:=]\s*).*")
CHECK_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
CHECK_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")
CHECK_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
CHECK_MAX_LINES = 20
CHECK_MAX_WIDTH = 300
CHECK_INPUT_LIMIT = 4 << 20
CHECK_SECRET_FILES = ("vesselstack/secrets.yaml", "secrets.yaml")


def _secret_values(config_dir: Path):
    """Every value longer than 3 characters in the two secrets files, longest first. Held in memory only."""
    found = set()
    for rel in CHECK_SECRET_FILES:
        try:
            raw = _read_plain(config_dir / rel)
        except (Fail, OSError):
            continue
        if not raw:
            continue
        for line in raw[:1 << 20].decode("utf-8", "replace").splitlines():
            m = re.match(r"\s*[^\s#:][^:]*:\s*(.+?)\s*$", line)
            if not m:
                continue
            value = m.group(1)
            if value[:1] in "\"'" and value[-1:] == value[:1] and len(value) > 1:
                value = value[1:-1]
            elif " #" in value:
                value = value.split(" #", 1)[0].strip()
            candidates = {value}
            bearer = CHECK_BEARER.search(value)
            if bearer:
                candidates.add(bearer.group(0).split(None, 1)[1])
            found.update(v for v in candidates if len(v) > 3)
    return sorted(found, key=len, reverse=True)


def mask_check_line(line: str, values) -> str:
    """One output line with terminal escapes and control characters removed and every secret replaced by ***."""
    line = CHECK_CONTROL.sub(" ", CHECK_ANSI.sub("", line)).strip()
    for value in values:
        line = line.replace(value, "***")
    line = CHECK_BEARER.sub("Bearer ***", line)
    line = CHECK_KEYED.sub(lambda m: f"{m.group(1)}{m.group(2)}***", line)
    return line[:CHECK_MAX_WIDTH]


def check_error_lines(text: str, values):
    """The masked error-header lines of check_config output, in order."""
    out = []
    for raw in text.replace("\r", "\n").split("\n"):
        line = mask_check_line(raw, values)
        if line and CHECK_HEADERS.search(line):
            out.append(line)
    return out


def normalise_check_line(line: str) -> str:
    line = re.sub(r"(?i)\b(line|column)\s+\d+", r"\1 N", line)
    line = re.sub(r"(?<=[\w)]):\d+(?::\d+)?", ":N", line)
    return re.sub(r"\s+", " ", line)


def cmd_check_summary(args):
    """stdin: check_config output. Exit 0 fine, 3 only problems that already existed, 1 rejected (summary on stdout)."""
    values = _secret_values(Path(args.data) / "homeassistant")
    text = sys.stdin.buffer.read(CHECK_INPUT_LIMIT).decode("utf-8", "replace")
    lines = check_error_lines(text, values)
    marked = bool(CHECK_FAILURE_MARKS.search(CHECK_CONTROL.sub(" ", CHECK_ANSI.sub("", text))))
    norm = sorted({normalise_check_line(x) for x in lines})
    if args.emit_baseline:
        if args.exit_code != 0 and not lines:
            return 4          # HA could not report (container not usable): there is no baseline
        print("\n".join(norm))
        return 0
    base_known = args.baseline_state == "ok"
    baseline = set(filter(None, os.environ.get("HA_CHECK_BASELINE", "").split("\n")))
    failed = args.exit_code != 0 or marked or bool(lines)
    if not failed:
        return 0
    if base_known:
        new = [x for x in norm if x not in baseline]
        unexplained = args.exit_code != 0 and not lines and args.baseline_rc == 0
        if not new and not unexplained:
            return 3
        shown = [x for x in lines if normalise_check_line(x) not in baseline] or lines
    else:
        shown = lines
    for line in shown[:CHECK_MAX_LINES]:
        print(line)
    if not shown:
        print(f"check_config failed (exit {args.exit_code}) without a readable error line")
    return 1


def cmd_block(args):
    sys.stdout.write(render.managed_block_body())
    return 0


def cmd_conflict_keys(args):
    print(" ".join(render.conflict_keys()))
    return 0


def parser():
    p = argparse.ArgumentParser(prog="hasetup.py", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--root", required=True, help="VesselStack install root")
        sp.add_argument("--data", required=True, help="VesselStack data root (contains homeassistant/)")
        sp.add_argument("--backup", default="", help="root-only backup directory")
        sp.add_argument("--result", default="", help="write KEY=value results here")
        sp.add_argument("--block-plan", default="unknown")
        sp.add_argument("--block-state", default="")
        sp.add_argument("--force", action="store_true")

    for name, fn in (("plan", cmd_plan), ("stage", cmd_stage), ("commit", cmd_commit), ("rollback", cmd_rollback),
                     ("remove-files", cmd_remove_files), ("sync-secret", cmd_sync_secret), ("status", cmd_status),
                     ("check", cmd_check), ("block", cmd_block), ("conflict-keys", cmd_conflict_keys),
                     ("check-summary", cmd_check_summary)):
        sp = sub.add_parser(name)
        common(sp)
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--yes", action="store_true")
        sp.add_argument("--answers-stdin", action="store_true")
        sp.add_argument("--quiet", action="store_true")
        sp.add_argument("--purge", action="store_true")
        sp.set_defaults(func=fn)
        if name == "check-summary":
            sp.add_argument("--exit-code", type=int, default=0)
            sp.add_argument("--emit-baseline", action="store_true")
            sp.add_argument("--baseline-state", default="none")
            sp.add_argument("--baseline-rc", type=int, default=0)
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except Unsafe as exc:
        print(f"refused: {exc}", file=sys.stderr)
        _write_result(getattr(args, "result", ""), {"RESULT": "error", "MESSAGE": f"refused: {exc}"})
        return 11
    except (Fail, inventory.AnswerError, ValueError, OSError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        _write_result(getattr(args, "result", ""), {"RESULT": "error", "MESSAGE": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
