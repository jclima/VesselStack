#!/usr/bin/env python3
"""VesselStack opt-in alert dispatcher (README "Alerts").

Run by vesselstack-alerts.timer once a minute (oneshot) as the VesselStack service
user.  It only SENDS Telegram messages (sendMessage) - it never calls getUpdates, so
it cannot collide with the Boat Chat bot that already polls the same bot token.

Subcommands: run (default), test, status, doctor.  Standard library only.
Secrets (bot token, heartbeat URL, chat ids) are never written to stdout/stderr.
Exit status of `run` is 0 for any network, Telegram or internal failure so the timer keeps
going (an internal failure is recorded in the state file and shown by `doctor`).  The script
refuses to run as root.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import errno
import fcntl
import http.client
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DISCLAIMER = "VesselStack alerts are a convenience, not a sole alarm system."
BATTERY_HOLD_S = 120
BILGE_HOLD_S = 0          # a bilge-on reading is announced on the first poll (cycles can be shorter than a minute)
SHORE_HOLD_S = 60
CLEAR_HOLD_S = 300             # bilge "off again" / shore "is back" only after this long without a break
CYCLING_CLEAR_HOLD_S = 1800    # ... and this long when the alarm returned within half an hour of the last all-clear
# For these two an all-clear must not stay the owner's last message: it waits (above), and a renewed alarm is not
# held back by MIN_REANNOUNCE_S.
STEADY_CLEAR = frozenset({"bilge", "shore"})
BATTERY_SILENT_MIN = 30             # a bank's readings have "stopped" after max(ALERT_STALE_DATA_MINUTES, this)
BATTERY_BACK_HOLD_S = 900           # "reporting again" after this long: longer than one stray point stays in the 10-minute query
BATTERY_SILENT_GROUP_S = 300        # banks this close to being due share the message
BATTERY_FORGET_S = 30 * 86400
BATTERY_BANKS_MAX = 16
NOT_REPORTING_HOLD_S = 300
HA_UNREADABLE_HOLD_S = 1800   # state reads failing while Home Assistant's front page answers: long enough for a slow start or update
BATTERY_NEVER_HOLD_S = 900    # no battery reading ever: long enough for Signal K and its sources to start
DISK_HOLD_S = 300
DISK_LOW_BYTES = 1 << 30      # the same 1 GiB at which `vesselstackctl doctor` fails; a fixed size suits small cards and large disks
DISK_OK_BYTES = 3 << 29       # 1.5 GiB: clear only with some room to spare
DOWN_HOLD_S = 180
RUN_DEADLINE_S = 90
STALE_RANGE_CAP_MIN = 60
ENTITY_RE = re.compile(r"[a-z_]+\.[A-Za-z0-9_]+")
HA_UNAUTHORIZED = object()   # ha_state(): token missing or rejected (401/403); an object, so it can never equal a real HA state string
# Where the state goes while the data disk cannot be written: the unit's RuntimeDirectory, kept in memory until a reboot.
RUNTIME_DIR = "/run/vesselstack-alerts"
FALLBACK_NAME = "state.json"
BATTERY_NEVER_TEXT = ("Battery not reporting: a low-battery alert is set, but no battery voltage has ever been received, "
                      "so it cannot warn you. Check the battery monitor and Signal K.")
BATTERY_OFF_TEXT = "Battery not reporting: a low-battery alert is set, but InfluxDB is turned off, so it cannot warn you."
BATTERY_QUIET_TEXT = ("Battery not reporting: a low-battery alert is set, but no battery voltage is being received, "
                      "so it cannot warn you. Check the battery monitor and Signal K.")
STORAGE_OK_HOLD_S = 300   # saves must work for this long before "storage is working again"
BLIND_SLOT_S, BLIND_WINDOW_S = 900, 90   # with nowhere to remember what was sent: one run in each quarter hour
STORAGE_TEXT = ("Alert storage is failing: VesselStack cannot save its alert records on the data disk. Alerts are still "
                "checked. Run: sudo vesselstackctl doctor")
STORAGE_BLIND_TEXT = ("Alert storage is failing: VesselStack cannot save its alert records anywhere, so alerts may be late "
                      "or repeated. Run: sudo vesselstackctl doctor")
STORAGE_OK_TEXT = "Alert storage is working again."
MIN_REANNOUNCE_S = 1800   # a fresh alert with the same key is not announced again within 30 minutes of the last announcement
# NMEA 2000 delivery (vesselstack-can-delivery.py, docs/REFERENCE.md "NMEA 2000 delivery check"): raised only after this many
# consecutive runs found frames on the bus that Signal K did not take in, and then held this long. One good run
# resets the count; a quiet bus, a stopped Signal K or "cannot tell" neither counts nor clears.
N2K_STRIKES = 3
N2K_HOLD_S = 300
N2K_HELPER = "vesselstack-can-delivery.py"   # installed beside this script
N2K_OK_TEXT = "NMEA 2000 data is reaching Signal K again."
N2K_GOOD = frozenset({"delivered", "partial", "alternative"})
BACKUP_LAST_FILE = "/var/lib/vesselstack/backup-last.json"
RESUME_PENDING_FILE = "/var/lib/vesselstack/resume-pending"   # written by vesselstackctl before it stops the stack; main() prefixes $SYSTEM_ROOT
RESUME_PENDING_AFTER_S = 15 * 60
RESUME_PENDING_TEXT = ("VesselStack was stopped by an interrupted backup or restart and has not been started again. "
                       "Run: sudo vesselstackctl resume")
# The backup unit is Type=oneshot without RemainAfterExit: it is "activating" while it runs, so `is-active` (non-zero) cannot be used.
BACKUP_RUNNING_STATES = frozenset({"active", "activating", "deactivating", "reloading"})
OVERRIDE_KEYS = {
    "TELEGRAM_BOT_TOKEN", "HOME_ASSISTANT_TOKEN", "HOME_ASSISTANT_URL", "INFLUXDB_URL",
    "INFLUXDB_TOKEN", "INFLUXDB_ORG", "SIGNALK_URL",
}
SECRET_KEYS = ("TELEGRAM_BOT_TOKEN", "ALERT_HEARTBEAT_URL", "HOME_ASSISTANT_TOKEN", "INFLUXDB_TOKEN", "INFLUXDB_READ_TOKEN", "SIGNALK_READ_TOKEN")


# ---------------------------------------------------------------- settings

def parse_env_file(path: str | Path, keys: set[str] | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = Path(path).read_text(errors="ignore").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if keys is not None and key not in keys:
            continue
        try:
            parts = shlex.split(value, comments=False, posix=True)
            values[key] = " ".join(parts) if parts else ""
        except ValueError:
            values[key] = value.strip().strip("'\"")
    return values


def load_settings(environ: dict[str, str], env_files: list[str]) -> dict[str, str]:
    """Environment, then --env-file files, then the Boat Chat settings-page override
    (which wins for the keys it owns, exactly like Boat Chat itself)."""
    settings = dict(environ)
    for path in env_files:
        settings.update(parse_env_file(path))
    override = environ.get("BOAT_CHAT_ENV") or ""
    if override:
        settings.update(parse_env_file(override, OVERRIDE_KEYS))
    return settings


def chat_ids(settings: dict[str, str]) -> list[str]:
    return [item for item in re.split(r"[\s,;]+", settings.get("ALERT_TELEGRAM_CHAT_IDS", "")) if item]


def decimal(value: str) -> float | None:
    try:
        return float(value.strip()) if value and value.strip() else None
    except ValueError:
        return None


def positive_int(value: str, default: int) -> int:
    try:
        number = int(str(value).strip())
        return number if number > 0 else default
    except ValueError:
        return default


class Scrubber:
    """Removes secret values from any text before it can be printed."""

    def __init__(self, settings: dict[str, str]):
        values = [settings.get(key, "") for key in SECRET_KEYS] + chat_ids(settings)
        self.values = sorted({v for v in values if v and len(v) >= 3}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for value in self.values:
            text = text.replace(value, "***")
        text = re.sub(r"/bot[0-9]+:[A-Za-z0-9_-]+", "/bot***", text)
        return re.sub(r"https?://\S+", "<url>", text)


def backup_state_is_running(active_state: str) -> bool:
    """Maps `systemctl show -p ActiveState --value` output to "a backup is running"."""
    return active_state.strip().lower() in BACKUP_RUNNING_STATES


# ---------------------------------------------------------------- I/O boundary (faked in tests)

class Io:
    resume_file = RESUME_PENDING_FILE
    runtime_dir: str | None = RUNTIME_DIR
    n2k_helper = str(Path(__file__).resolve().with_name(N2K_HELPER))
    _n2k_module: Any = None

    def n2k_delivery(self, settings: dict[str, str]) -> dict[str, Any] | None:
        """One passive NMEA 2000 delivery check (it only listens and reads); None when the helper is not installed."""
        if self._n2k_module is None:
            import importlib.util
            try:
                spec = importlib.util.spec_from_file_location("vesselstack_can_delivery", self.n2k_helper)
                if spec is None or spec.loader is None:
                    return None
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except OSError:
                return None
            self._n2k_module = module
        return self._n2k_module.check(settings, self._n2k_module.Io())

    def now(self) -> float:
        return time.time()

    def http(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None, timeout: float = 10) -> tuple[int, bytes]:
        """Returns (status, body). HTTP error statuses are returned; connection problems (including a malformed URL or a
        truncated answer) raise OSError carrying only an exception class name, never the URL."""
        try:
            request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read(1 << 20)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read(1 << 16)
            except (OSError, http.client.HTTPException):
                return exc.code, b""
        except urllib.error.URLError as exc:
            raise OSError(type(exc.reason).__name__ if not isinstance(exc.reason, str) else "url error") from None
        except (ValueError, http.client.HTTPException) as exc:   # no scheme, bad port (InvalidURL), truncated answer
            raise OSError(type(exc).__name__) from None

    def monotonic(self) -> float:
        return time.monotonic()

    def uptime(self) -> float:
        """Seconds since boot, including suspend. Unlike now(), it does not jump when the clock is set."""
        try:
            return time.clock_gettime(time.CLOCK_BOOTTIME)
        except (AttributeError, OSError):
            return time.monotonic()

    def euid(self) -> int:
        return os.geteuid()

    def unit_active(self, unit: str) -> bool:
        try:
            return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=10, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return True  # cannot tell: do not raise a false alarm

    def unit_failed(self, unit: str) -> bool:
        """True only when systemd reports the unit as `failed` (a oneshot with RemainAfterExit whose apply failed). Cannot tell: False."""
        try:
            return subprocess.run(["systemctl", "is-failed", "--quiet", unit], timeout=10, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def backup_running(self) -> bool:
        try:
            result = subprocess.run(["systemctl", "show", "-p", "ActiveState", "--value", "vesselstack-backup.service"],
                                    capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and backup_state_is_running(result.stdout)

    def resume_pending_age(self, now: float) -> float | None:
        """Seconds since the stack was stopped for a backup or restart that has not been resumed; None when there is no record.
        Age comes from the record's `started=` UTC timestamp, else from the file's mtime. An unreadable record still counts."""
        path = self.resume_file
        if not os.path.lexists(path):
            return None
        started = None
        try:
            with open(path, "rb") as handle:
                for raw in handle.read(8192).decode("utf-8", "replace").splitlines():
                    if raw.startswith("started="):
                        started = parse_iso(raw[len("started="):].strip())
                        break
        except OSError:
            pass
        if started is None:
            try:
                started = os.lstat(path).st_mtime
            except OSError:
                return float(RESUME_PENDING_AFTER_S)
        return max(0.0, now - started)

    def disk_free(self, path: str) -> int | None:
        """Bytes an unprivileged process can still write on the filesystem holding `path`; None when that cannot be told."""
        try:
            info = os.statvfs(path)
        except OSError:
            return None
        return info.f_bavail * info.f_frsize

    def boot_id(self) -> str:
        try:
            return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            return ""

    def previous_shutdown(self) -> str:
        """'clean', 'unclean' or 'unknown' from the previous boot's journal tail."""
        try:
            out = subprocess.run(["journalctl", "-b", "-1", "-q", "--no-pager", "-n", "60", "-o", "cat"],
                                 capture_output=True, text=True, timeout=20, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        if not out.strip():
            return "unknown"
        if re.search(r"Journal stopped|Reached target.*(Shutdown|Reboot|Power-Off|Halt)|systemd-shutdown", out, re.I):
            return "clean"
        return "unclean"

    def read_json(self, path: str) -> Any:
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None


# ---------------------------------------------------------------- state

def empty_state() -> dict[str, Any]:
    return {"version": 1, "alerts": {}, "events": {}, "boot_id": "", "last_send": {}, "queued": {}, "announced": {}}


def read_text_nofollow(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        return handle.read(8 << 20)


def parse_state(data: Any) -> dict[str, Any] | None:
    if not (isinstance(data, dict) and isinstance(data.get("alerts"), dict)):
        return None
    base = empty_state()
    base.update(data)
    for name in ("events", "queued", "announced"):
        if not isinstance(base.get(name), dict):
            base[name] = {}
    # A malformed alert entry is treated as absent (and is therefore dropped on the next save).
    base["alerts"] = {key: entry for key, entry in base["alerts"].items() if isinstance(entry, dict)}
    return base


def open_runtime_dir(runtime: str | None) -> int | None:
    """A descriptor for the fallback directory, only when it is a real directory that this user alone can write.
    It is never created here: systemd makes it."""
    if not runtime:
        return None
    try:
        fd = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        os.close(fd)
        return None
    return fd


def file_identity(path: Path) -> list[int] | None:
    """Changes whenever the file is replaced; compared for equality only, so the clock does not matter."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return [info.st_ino, info.st_mtime_ns, info.st_size]


def load_fallback(runtime: str | None) -> tuple[dict[str, Any], Any] | None:
    """(state, identity of the primary file it was written over), or None."""
    dir_fd = open_runtime_dir(runtime)
    if dir_fd is None:
        return None
    try:
        fd = os.open(FALLBACK_NAME, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            data = json.loads(handle.read(8 << 20))
        state = parse_state(data.get("state")) if isinstance(data, dict) else None
        return None if state is None else (state, data.get("primary"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(dir_fd)


def load_state(path: Path, repair: bool = True, runtime: str | None = None) -> dict[str, Any]:
    """repair=False is read-only (status/doctor, which do not hold the lock): a corrupt file is ignored, not renamed.
    The fallback copy is newer exactly when the primary file has not been replaced since the copy was written over it
    (or cannot be read at all)."""
    primary = None
    try:
        primary = parse_state(json.loads(read_text_nofollow(path)))
    except (OSError, ValueError):
        pass
    fallback = load_fallback(runtime)
    if primary is None and repair and os.path.lexists(path):
        try:
            os.replace(path, path.with_name(path.name + ".corrupt"))
        except OSError:
            pass
    if fallback is not None and (primary is None or fallback[1] == file_identity(path)):
        return fallback[0]
    return primary if primary is not None else empty_state()


def open_lock(state_path: Path, runtime: str | None = None):
    """Opens (creating) state.lock inside the alerts directory without following symlinks.  A full or read-only disk
    must not stop the alerts, so it then locks the existing file read-only or one in the runtime directory, and as a
    last resort returns None (the timer does not overlap its own runs).  A symlink is still refused."""
    directory = state_path.parent
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open("state.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
        return os.fdopen(fd, "w")
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise
    try:
        return os.fdopen(os.open(directory / "state.lock", os.O_RDONLY | os.O_NOFOLLOW), "r")
    except OSError:
        pass
    dir_fd = open_runtime_dir(runtime)
    if dir_fd is None:
        return None
    try:
        return os.fdopen(os.open("state.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd), "w")
    except OSError:
        return None
    finally:
        os.close(dir_fd)


@contextlib.contextmanager
def locked(state_path: Path, runtime: str | None):
    lock = open_lock(state_path, runtime)
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        if lock is not None:
            lock.close()


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, sort_keys=True, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)     # give the space back
        except OSError:
            pass
        raise
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def save_fallback(path: Path, state: dict[str, Any], runtime: str | None) -> bool:
    dir_fd = open_runtime_dir(runtime)
    if dir_fd is None:
        return False
    tmp = FALLBACK_NAME + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"primary": file_identity(path), "state": state}, handle, sort_keys=True)
        os.replace(tmp, FALLBACK_NAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return True
    except OSError:
        return False
    finally:
        os.close(dir_fd)


def store_state(path: Path, state: dict[str, Any], runtime: str | None) -> str:
    """Saves without ever raising for a storage fault: "primary", "fallback" or "none" says where the state went."""
    try:
        save_state(path, state)
    except OSError:
        return "fallback" if save_fallback(path, state, runtime) else "none"
    dir_fd = open_runtime_dir(runtime)
    if dir_fd is not None:
        try:
            os.unlink(FALLBACK_NAME, dir_fd=dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)
    return "primary"


def clamp_state(state: dict[str, Any], now: float) -> None:
    """A stored timestamp in the future (the clock went backwards) would silence alerts: pull it back to now."""
    def fix(container: dict[str, Any], key: str) -> None:
        stamp = parse_iso(container.get(key))
        if stamp is not None and stamp > now:
            container[key] = iso(now)
    for entry in state["alerts"].values():
        if isinstance(entry, dict):
            for key in ("first_seen", "last_sent", "missing_since", "attempted_at"):
                fix(entry, key)
    for key in ("last_run_at", "last_data_at", "schedule_first_seen"):
        fix(state, key)
    if isinstance(state.get("last_send"), dict):
        fix(state["last_send"], "at")
    for key in list(state["events"]):
        fix(state["events"], key)
    for key in list(state["announced"]):
        fix(state["announced"], key)
    if isinstance(state.get("battery_banks"), dict):
        for record in state["battery_banks"].values():
            if isinstance(record, dict):
                fix(record, "seen")


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    except ValueError:
        return None


class Clock:
    """Boot-relative stamps kept beside the wall-clock strings in the state. A hold or repeat timed with them cannot
    be shortened by the clock stepping, and a stamp made in another boot is ignored."""

    def __init__(self, io: Io):
        self.boot, self.up = io.boot_id(), io.uptime()

    def mark(self, holder: dict[str, Any], name: str) -> None:
        holder[name] = [self.boot, self.up]

    def age(self, holder: dict[str, Any], name: str) -> float | None:
        """Seconds since mark(); None when there is no usable stamp from this boot."""
        stamp = holder.get(name)
        if isinstance(stamp, list) and len(stamp) == 2 and stamp[0] == self.boot and isinstance(stamp[1], (int, float)) and stamp[1] <= self.up:
            return self.up - stamp[1]
        return None


def announced_to_owner(entry: dict[str, Any]) -> bool:
    """The owner has received this alert. `delivered` outlives the reboot that blanks `last_sent`."""
    return bool(entry.get("last_sent") or entry.get("delivered"))


# ---------------------------------------------------------------- Telegram

class Telegram:
    def __init__(self, io: Io, settings: dict[str, str], scrub: Scrubber, log):
        self.io, self.token, self.ids, self.scrub, self.log = io, settings.get("TELEGRAM_BOT_TOKEN", "").strip(), chat_ids(settings), scrub, log
        self.chats: dict[str, dict[str, Any]] = {}   # per-chat outcome of the latest send: {chat_id: {"ok": bool, "error": str}}

    def ready(self) -> str:
        if not self.token:
            return "no Telegram bot token (set it in Boat Chat Settings)"
        if not self.ids:
            return "no chat ids (ALERT_TELEGRAM_CHAT_IDS)"
        return ""

    def send(self, text: str) -> tuple[bool, str]:
        """Sends to every chat id. True when at least one chat received it."""
        problem = self.ready()
        if problem:
            return False, problem
        delivered, errors = 0, []
        self.chats = {}
        message = f"{text}\n\n{DISCLAIMER}"
        for chat_id in self.ids:
            payload = json.dumps({"chat_id": chat_id, "text": message, "disable_web_page_preview": True}).encode()
            try:
                status, body = self.io.http("POST", f"https://api.telegram.org/bot{self.token}/sendMessage",
                                            {"Content-Type": "application/json"}, payload, 15)
            except OSError as exc:
                errors.append(self.scrub(f"network error ({exc})"))
                self.chats[chat_id] = {"ok": False, "error": errors[-1][:120]}
                continue
            if status == 200:
                delivered += 1
                self.chats[chat_id] = {"ok": True, "error": ""}
            else:
                detail = ""
                try:
                    answer = json.loads(body.decode("utf-8", "ignore"))
                    if isinstance(answer, dict):
                        detail = str(answer.get("description", ""))[:120]
                except ValueError:
                    pass
                errors.append(self.scrub(f"Telegram HTTP {status} {detail}".strip()))
                self.chats[chat_id] = {"ok": False, "error": errors[-1][:120]}
        return (delivered > 0), "; ".join(errors[:3])


# ---------------------------------------------------------------- probes

def flux_rows(text: str) -> list[dict[str, str]]:
    rows, header = [], None
    for record in csv.reader(io.StringIO(text)):
        if not record or record[0].startswith("#"):
            continue
        if "_value" in record and "_time" in record:
            header = record
            continue
        if header and len(record) == len(header):
            rows.append(dict(zip(header, record)))
    return rows


def flux_time(text: str) -> float:
    """RFC 3339 to epoch seconds, with any number of fraction digits; an unreadable time sorts oldest."""
    match = re.fullmatch(r"(.+?)(\.\d+)?(Z|[+-]\d\d:\d\d)", text or "")
    try:
        whole = dt.datetime.fromisoformat(match[1] + ("+00:00" if match[3] == "Z" else match[3]))
        return whole.timestamp() + float(match[2] or 0)
    except (TypeError, ValueError):
        return float("-inf")


class Probes:
    def __init__(self, io: Io, settings: dict[str, str], deadline: float | None = None):
        self.io, self.s, self.deadline, self.skipped = io, settings, deadline, 0
        self.influx_auth: bool | None = None   # True: InfluxDB answered 401/403; False: answered 200; None: not tried or no usable answer
        self.influx_ok = False                 # a query was answered 200 this run
        self.influx_fail = ""                  # "HTTP nnn" or "timeout" when a query got an unusable answer (not 401/403)
        self.faults: list[tuple[str, str]] = []   # (check label, exception class name) of checks that raised unexpectedly
        self.influx_url = (settings.get("INFLUXDB_URL") or "http://127.0.0.1:8086").rstrip("/")
        self.bucket = settings.get("INFLUXDB_RAW_BUCKET") or "vesselstack_raw"

    def expired(self) -> bool:
        """True once the per-run deadline has passed; the caller then skips that probe (and it is counted)."""
        if self.deadline is not None and self.io.monotonic() > self.deadline:
            self.skipped += 1
            return True
        return False

    def guard(self, label: str) -> "Guard":
        """`with probes.guard("battery"):` keeps an unexpected exception in one check from stopping the others."""
        return Guard(self.faults, label)

    def flux(self, query: str) -> list[dict[str, str]] | None:
        org = urllib.parse.quote(self.s.get("INFLUXDB_ORG") or "vesselstack")
        # The installer's read-only token when there is one; the admin token otherwise (older installs).
        token = self.s.get("INFLUXDB_READ_TOKEN") or self.s.get("INFLUXDB_TOKEN", "")
        headers = {"Authorization": f"Token {token}", "Accept": "text/csv", "Content-Type": "application/json"}
        try:
            status, body = self.io.http("POST", f"{self.influx_url}/api/v2/query?org={org}", headers,
                                        json.dumps({"query": query, "type": "flux"}).encode(), 25)
        except OSError as exc:
            if isinstance(exc, TimeoutError) or str(exc) in ("TimeoutError", "timeout", "timed out"):
                self.influx_fail = self.influx_fail or "timeout"
            return None    # other connection errors: the component-down check covers InfluxDB being unreachable
        if status in (401, 403):
            self.influx_auth = True
        elif status == 200:
            self.influx_ok = True
            if self.influx_auth is None:
                self.influx_auth = False
        else:
            self.influx_fail = self.influx_fail or f"HTTP {status}"
        return flux_rows(body.decode("utf-8", "ignore")) if status == 200 else None

    def battery_voltages(self) -> dict[str, float] | None:
        """Newest self voltage per electrical.batteries.*.voltage in the last 10 minutes."""
        query = (f'from(bucket: "{self.bucket}") |> range(start: -10m) '
                 '|> filter(fn: (r) => r._measurement =~ /^electrical\\.batteries\\..*\\.voltage$/ and r._field == "value" and r.self == "true") '
                 '|> last()')
        rows = self.flux(query)
        if rows is None:
            return None
        newest: dict[str, tuple[float, float]] = {}   # one row per source: keep the latest of them
        for row in rows:
            try:
                key, value = row["_measurement"], float(row["_value"])
            except (KeyError, ValueError):
                continue
            stamp = flux_time(row.get("_time", ""))
            if key not in newest or stamp >= newest[key][0]:
                newest[key] = (stamp, value)
        return {key: value for key, (_, value) in newest.items()}

    def newest_self_point(self, window_minutes: int) -> tuple[bool, float | None]:
        """(known, newest epoch or None when the window holds no point). Newest of the per-series last() rows."""
        query = (f'from(bucket: "{self.bucket}") |> range(start: -{window_minutes}m) '
                 '|> filter(fn: (r) => r._field == "value" and r.self == "true") |> last()')
        rows = self.flux(query)
        if rows is None:
            return False, None
        newest = None
        for row in rows:
            try:
                stamp = dt.datetime.fromisoformat(row["_time"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                continue
            newest = stamp if newest is None else max(newest, stamp)
        return True, newest

    def ha_state(self, entity: str) -> Any:
        """Lower-case state; 'missing' for HTTP 404; HA_UNAUTHORIZED when there is no token or HA answers 401/403;
        None when it cannot be read for any other reason (HA down, 5xx, bad entity id, unparseable answer)."""
        token = self.s.get("HOME_ASSISTANT_TOKEN", "")
        if not ENTITY_RE.fullmatch(entity):
            return None
        if not token:
            return HA_UNAUTHORIZED
        base = (self.s.get("HOME_ASSISTANT_URL") or "http://127.0.0.1:8123").rstrip("/")
        try:
            status, body = self.io.http("GET", f"{base}/api/states/{urllib.parse.quote(entity, safe='')}", {"Authorization": f"Bearer {token}"}, None, 10)
        except OSError:
            return None
        if status == 404:
            return "missing"
        if status in (401, 403):
            return HA_UNAUTHORIZED
        if status != 200:
            return None
        try:
            answer = json.loads(body.decode())
        except ValueError:
            return None
        if not isinstance(answer, dict):
            return None
        return str(answer.get("state", "")).strip().lower()

    def signalk_refused(self, base: str) -> bool | None:
        """True: Signal K answered 401 to a data read; False: answered 200; None: cannot tell (down, 5xx, timeout)."""
        token = (self.s.get("SIGNALK_READ_TOKEN") or "").strip()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            status, _ = self.io.http("GET", base + "/signalk/v1/api/vessels/self", headers, None, 8)
        except OSError:
            return None
        return True if status == 401 else False if status == 200 else None

    def http_up(self, url: str) -> bool:
        try:
            status, _ = self.io.http("GET", url, {}, None, 8)
        except OSError:
            return False
        return status < 500  # 401/403 still prove the service answers


def disabled(settings: dict[str, str]) -> set[str]:
    return {item.strip() for item in settings.get("VESSELSTACK_DISABLED_COMPONENTS", "").split(",") if item.strip()}


def component_plan(io: Io, settings: dict[str, str], probes: Probes) -> list[tuple[str, Any]]:
    """[(component name, probe callable returning is-it-up)]. Names are fixed labels, never URLs."""
    off, plan = disabled(settings), []
    if "influxdb" not in off:
        plan.append(("InfluxDB", lambda: probes.http_up(f"{probes.influx_url}/health")))
    if "homeassistant" not in off:
        plan.append(("Home Assistant", lambda: probes.http_up((settings.get("HOME_ASSISTANT_URL") or "http://127.0.0.1:8123").rstrip("/") + "/")))
    if settings.get("SIGNALK_MODE", "existing") in {"docker", "native"}:
        plan.append(("Signal K", lambda: probes.http_up((settings.get("SIGNALK_URL") or "http://127.0.0.1:3000").rstrip("/") + "/signalk")))
    units = ["vesselstack-chat.service", "vesselstack-control-panel.service"]
    flag = lambda key, default="false": settings.get(key, default) == "true"  # noqa: E731
    if flag("TELEGRAM_ENABLE"):
        units.append("vesselstack-chat-telegram.service")
    if flag("TELEMETRY_INDEXER_ENABLE", "true"):
        units += ["vesselstack-telemetry-sample.timer", "vesselstack-telemetry-indexer.timer"]
    if flag("DISPLAYS_ENABLE"):
        units.append("vesselstack-displays-bridge.service")
    if flag("AGENT_WRITE_ENABLE"):
        units.append("vesselstack-agent-write.service")
    if settings.get("SIGNALK_MODE") == "native":
        units.append("vesselstack-signalk.service")
    if flag("SOCKETCAN_ENABLE"):
        units.append("vesselstack-socketcan.service")
    if settings.get("VESSELSTACK_BACKUP_SCHEDULE", "off") in {"daily", "weekly"}:
        units.append("vesselstack-backup.timer")
    for unit in units:
        plan.append((unit, lambda unit=unit: io.unit_active(unit)))
    if flag("VESSELSTACK_FIREWALL_ENABLE"):
        # Type=oneshot + RemainAfterExit=yes, no ExecStop: it is active after a good apply, `failed` after a bad one, and
        # never "inactive" in normal operation. Alert on failed only (not on the separate vesselstack-firewall-early.service).
        plan.append(("vesselstack-firewall.service", lambda: not io.unit_failed("vesselstack-firewall.service")))
    return plan


# ---------------------------------------------------------------- the run

class Guard:
    """Context manager that records (label, exception class name) and swallows an unexpected Exception."""
    __slots__ = ("faults", "label")

    def __init__(self, faults: list[tuple[str, str]], label: str):
        self.faults, self.label = faults, label

    def __enter__(self) -> "Guard":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None and issubclass(exc_type, Exception):
            self.faults.append((self.label, exc_type.__name__))
            return True
        return False


class Cond:
    """keep=True means "cannot tell": an existing entry is left unchanged (and still repeats), never cleared."""
    __slots__ = ("active", "text", "clear", "hold", "keep", "clear_hold")

    def __init__(self, active: bool, text: str, clear: str, hold: int = 0, keep: bool = False, clear_hold: int = 0):
        self.active, self.text, self.clear, self.hold, self.keep, self.clear_hold = active, text, clear, hold, keep, clear_hold


def battery_short(key: str) -> str:
    return key.removeprefix("electrical.batteries.").removesuffix(".voltage")


def silent_battery_text(keys: list[str], every: bool, minutes: int) -> str:
    names = ", ".join(f"'{battery_short(key)}'" for key in keys)
    if len(keys) == 1:
        what = f"Battery {names} readings have stopped (none for over {minutes} minutes), so its low-battery alert cannot warn you."
    else:
        subject = "all batteries" if every else "batteries"
        what = f"Readings from {subject} ({names}) have stopped (none for over {minutes} minutes), so their low-battery alerts cannot warn you."
    return what + " If you switched a monitor off on purpose, you can ignore this; it is not repeated."


def watch_battery_banks(state: dict[str, Any], volts: dict[str, float] | None, unsure: bool, minutes: int, now: float, clock: Clock) -> None:
    """One queued note when a bank that used to report falls silent, and one when it reports steadily again.
    unsure (backup, InfluxDB not answering, general stale-data alert) restarts every timer.
    state["battery_banks"][key] = {"seen": last reading, "up": silence timer, "told": key of the "stopped" note,
    "back": return timer}."""
    stored = state.get("battery_banks")
    banks = {key: record for key, record in (stored if isinstance(stored, dict) else {}).items()
             if isinstance(record, dict) and now - (parse_iso(record.get("seen")) or 0) < BATTERY_FORGET_S}
    queued, present, returned = state["queued"], set(volts or {}), {}
    for key in sorted(present):
        record = banks.setdefault(key, {})
        record["seen"] = iso(now)
        note = record.get("told")
        if note in queued:
            # Never delivered: take this bank out of the note instead of announcing a return nobody needs.
            del record["told"]
            others = sorted(other for other, item in banks.items() if item.get("told") == note)
            if others:
                queued[note] = silent_battery_text(others, False, minutes)
            else:
                del queued[note]
    for key, record in banks.items():
        if unsure or key not in present or not record.get("told"):
            record.pop("back", None)
            continue
        steady_for = clock.age(record, "back")
        if steady_for is None:
            clock.mark(record, "back")
            steady_for = 0.0
        returned[key] = steady_for
    if any(steady_for >= BATTERY_BACK_HOLD_S for steady_for in returned.values()):
        back = sorted(key for key, steady_for in returned.items() if steady_for >= BATTERY_BACK_HOLD_S - BATTERY_SILENT_GROUP_S)
        for key in back:
            del banks[key]["told"], banks[key]["back"]
        names = ", ".join(f"'{battery_short(key)}'" for key in back)
        queued[f"battery-back:{iso(now)}"] = (f"Battery {names} is reporting again, so its low-battery alert is working."
                                              if len(back) == 1 else
                                              f"Batteries {names} are reporting again, so their low-battery alerts are working.")
    quiet: dict[str, float] = {}
    for key, record in banks.items():
        silent_for = clock.age(record, "up")
        if unsure or key in present or silent_for is None:   # None: first sight, or a new boot
            clock.mark(record, "up")
        elif not (record.get("told") or f"battery:{key}" in state["alerts"] or f"battery-missing:{key}" in state["alerts"]):
            quiet[key] = silent_for                          # a low alert has its own "data is missing" message
    hold = minutes * 60
    if any(silent_for >= hold for silent_for in quiet.values()):
        due = sorted(key for key, silent_for in quiet.items() if silent_for >= hold - BATTERY_SILENT_GROUP_S)
        note = f"battery-silent:{iso(now)}"
        queued[note] = silent_battery_text(due, len(due) == len(banks), minutes)
        for key in due:
            banks[key]["told"] = note
    # Bounded: the banks reporting now come first, then the most recently seen.
    keep_order = sorted(banks, key=lambda k: (k in present, parse_iso(banks[k].get("seen")) or 0), reverse=True)
    state["battery_banks"] = {key: banks[key] for key in keep_order[:BATTERY_BANKS_MAX]}


def evaluate(io: Io, settings: dict[str, str], probes: Probes, state: dict[str, Any], now: float, data_dir: str):
    """Returns (conditions, events, configured key families, known component names or None while paused).
    Each check runs inside probes.guard(): an unexpected exception is recorded in probes.faults and the other checks still run."""
    conds: dict[str, Cond] = {}
    events: list[tuple[str, str]] = []  # (dedupe key, text)
    families: set[str] = set()
    known_down: set[str] | None = None
    clock = Clock(io)
    # Only the component-down and stale-data checks pause during a backup (the stack is stopped on purpose).
    paused = io.backup_running()
    alerts_state = state["alerts"]

    def keep(key: str) -> None:
        if key in alerts_state:
            conds[key] = Cond(True, "", "", 0, keep=True)

    def lasted(holder: dict[str, Any]) -> float:
        """Seconds since this was first called on the holder in this boot.  Used to hold a condition outside
        state["alerts"], so nothing is listed as active before there is something to say."""
        seconds = clock.age(holder, "up")
        if seconds is None:
            clock.mark(holder, "up")
            return 0.0
        return seconds

    def restart_hold(key: str) -> None:
        """For a planned stop: an alert still being held starts its hold again afterwards."""
        entry = alerts_state.get(key)
        if entry is not None and not (announced_to_owner(entry) or entry.get("attempted_at")):
            entry.pop("first_up", None)

    if not paused:
        with probes.guard("component plan"):
            plan = component_plan(io, settings, probes)
            known_down = {name for name, _ in plan}
            for name, probe in plan:
                if probes.expired():
                    continue
                with probes.guard("component probe"):
                    up = probe()
                    conds[f"down:{name}"] = Cond(not up, f"{name} is down.", f"{name} is back up.", DOWN_HOLD_S)

    # Signal K data reads (Boat Chat, telemetry, displays) need SIGNALK_READ_TOKEN once Signal K security is on.
    # Separate from the up/down probe; one message when 401 starts and one when it ends (no repeat, never a heartbeat /fail).
    # The flag lives in the state file; an unreachable or erroring Signal K leaves it unchanged.
    if not paused and "signalk" not in disabled(settings):
        with probes.guard("signalk auth"):
            if not probes.expired():
                refused = probes.signalk_refused((settings.get("SIGNALK_URL") or "http://127.0.0.1:3000").rstrip("/"))
                if refused is True and not state.get("signalk_auth_required"):
                    state["signalk_auth_required"] = iso(now)
                    events.append((f"signalk-auth:{iso(now)}", "Signal K refuses VesselStack's data reads (HTTP 401), so Boat Chat, telemetry and "
                                                               "displays cannot read it. Owner: sudo vesselstackctl signalk-token request"))
                elif refused is False and state.get("signalk_auth_required"):
                    state.pop("signalk_auth_required", None)
                    events.append((f"signalk-auth-ok:{iso(now)}", "Signal K data reads work again: the read token is accepted."))

    # Signal K can answer (and other sources keep the stale-data check happy) while its CAN connection is silent.
    # The owner's existing Signal K too, when SIGNALK_URL is on this computer (the helper checks that first).
    if settings.get("SOCKETCAN_ENABLE") == "true" and (settings.get("SIGNALK_MODE") or "existing") in {"docker", "native", "existing"} \
            and "signalk" not in disabled(settings):
        families.add("n2k")
        with probes.guard("nmea 2000 delivery"):
            holder = state.get("n2k") if isinstance(state.get("n2k"), dict) else {}
            state["n2k"] = holder
            strikes = holder.get("strikes")
            strikes = strikes if type(strikes) is int and 0 <= strikes <= 10000 else 0
            result = None if paused or probes.expired() else io.n2k_delivery(settings)
            verdict = result.get("verdict") if isinstance(result, dict) else None
            if verdict in N2K_GOOD:
                strikes = 0
                conds["n2k"] = Cond(False, "", N2K_OK_TEXT)
            elif verdict == "not_delivered":
                strikes = min(strikes + 1, 10000)
                if strikes >= N2K_STRIKES:
                    conds["n2k"] = Cond(True, f"{str(result.get('summary') or 'NMEA 2000 data is not reaching Signal K')[:600]}. "
                                              "Nothing was restarted. Run: sudo vesselstackctl doctor", N2K_OK_TEXT, N2K_HOLD_S)
                else:
                    keep("n2k")
            else:
                keep("n2k")   # a quiet bus, a stopped or starting Signal K, a backup, or "cannot tell"
            holder["strikes"] = strikes
    else:
        state.pop("n2k", None)

    stale_min = positive_int(settings.get("ALERT_STALE_DATA_MINUTES", "15"), 15)
    low = decimal(settings.get("ALERT_BATTERY_LOW_V", ""))
    volts = None
    if low is not None:
        families |= {"battery", "battery-missing", "battery-nr"}
        with probes.guard("battery"):
            volts = None if probes.expired() else probes.battery_voltages()
            if volts:
                state["battery_seen"] = True
            never_seen = not state.get("battery_seen") and not any(k.startswith("battery:") for k in alerts_state)
            arriving = "Battery voltage readings are arriving, so the low-battery alert is working."
            if paused:
                state.pop("battery_never", None)
                keep("battery-nr")
            elif volts:
                state.pop("battery_never", None)
                conds["battery-nr"] = Cond(False, "", arriving)
            elif (off := volts is None and "influxdb" in disabled(settings)) or (never_seen and volts is not None):
                since = state.get("battery_never")
                if not isinstance(since, dict):
                    since = state["battery_never"] = {}
                if lasted(since) >= BATTERY_NEVER_HOLD_S:
                    conds["battery-nr"] = Cond(True, BATTERY_OFF_TEXT if off else BATTERY_NEVER_TEXT, arriving)
                else:
                    keep("battery-nr")
            else:
                if not never_seen:
                    state.pop("battery_never", None)
                entry = alerts_state.get("battery-nr")
                if entry is not None and entry.get("message") == BATTERY_OFF_TEXT and "influxdb" not in disabled(settings):
                    entry["message"] = BATTERY_QUIET_TEXT    # InfluxDB is on again: the repeat must stay true
                keep("battery-nr")
            if volts is not None:
                for key, value in volts.items():
                    short = battery_short(key)
                    conds[f"battery:{key}"] = Cond(value < low, f"Battery '{short}' is low: {value:.2f} V (alert threshold {low:g} V).",
                                                   f"Battery '{short}' voltage recovered: {value:.2f} V.", BATTERY_HOLD_S)
                for akey in list(alerts_state):
                    if not akey.startswith("battery:"):
                        continue
                    entry = alerts_state[akey]
                    short = battery_short(akey.split(":", 1)[1])
                    if akey.split(":", 1)[1] in volts:
                        entry.pop("missing_since", None)
                        entry.pop("missing_up", None)
                        continue
                    keep(akey)  # no reading: the low-battery alert stays as it is, and keeps repeating
                    missing_for = clock.age(entry, "missing_up")
                    if parse_iso(entry.get("missing_since")) is None or missing_for is None:
                        entry.setdefault("missing_since", iso(now))
                        clock.mark(entry, "missing_up")
                        missing_for = 0.0
                    missing_key = f"battery-missing:{akey.split(':', 1)[1]}"
                    if missing_for >= stale_min * 60 or missing_key in alerts_state:
                        conds[missing_key] = Cond(
                            True, f"Battery '{short}' data is missing: no voltage reading for over {stale_min} minutes, so the low-battery alert cannot be updated.",
                            f"Battery '{short}' voltage readings are back.")
                for akey in list(alerts_state):
                    if akey.startswith("battery-missing:") and akey not in conds:
                        conds[akey] = Cond(False, "", f"Battery '{battery_short(akey.split(':', 1)[1])}' voltage readings are back.")

    if low is None:
        state.pop("battery_never", None)
        state.pop("battery_banks", None)
        for qkey in [k for k in state["queued"] if k.startswith(("battery-silent:", "battery-back:"))]:
            del state["queued"][qkey]

    datapath = settings.get("SIGNALK_MODE", "existing") != "existing" and settings.get("SIGNALK_DATAPATH_AUTOCONFIG", "true") == "true" \
        and "influxdb" not in disabled(settings)
    if datapath:
        families.add("stale")
        with probes.guard("stale data"):
            if not paused and not probes.expired():
                window = min(max(stale_min * 2, 30), STALE_RANGE_CAP_MIN)
                known, newest = probes.newest_self_point(window)
                if known:
                    seen = parse_iso(state.get("last_data_at"))
                    if newest is not None:
                        if seen is not None and int(newest) > seen:
                            clock.mark(state, "data_up")
                        seen = max(newest, seen or 0)
                        state["last_data_at"] = iso(seen)
                    age = now - seen if seen is not None else float(window * 60)
                    # A clock set forward makes old points look older than they are: a new alert also needs the boat
                    # computer to have been up, and the data to have been stuck, for that long.
                    seen_for = clock.age(state, "data_up")
                    proven = min(age, clock.up, age if seen_for is None else seen_for)
                    if age <= stale_min * 60 or proven > stale_min * 60 or "stale" in alerts_state:
                        conds["stale"] = Cond(age > stale_min * 60, f"No Signal K data has been logged for over {stale_min} minutes.", "Signal K data is flowing again.")

    if low is not None:
        with probes.guard("battery silence"):
            stale = conds.get("stale")
            outage = datapath and (stale.active if stale is not None else "stale" in alerts_state)
            watch_battery_banks(state, volts, paused or volts is None or outage, max(stale_min, BATTERY_SILENT_MIN), now, clock)

    entity_404 = state.get("entity_404")
    if not isinstance(entity_404, dict):
        entity_404 = state["entity_404"] = {}
    ha_unreadable = state.get("ha_unreadable")
    if not isinstance(ha_unreadable, dict):
        ha_unreadable = state["ha_unreadable"] = {}

    remote_ha = "homeassistant" in disabled(settings)   # runs on another computer: no "is down" message for it
    remote_page: list[bool] = []   # one probe a run, shared by the bilge and shore checks

    def front_page_up() -> bool | None:
        """None: cannot tell (not probed this run)."""
        probed = conds.get("down:Home Assistant")
        if probed is not None:
            return not probed.active
        if not remote_ha:
            return None
        if not remote_page:
            if probes.expired():
                return None
            remote_page.append(probes.http_up((settings.get("HOME_ASSISTANT_URL") or "http://127.0.0.1:8123").rstrip("/") + "/"))
        return remote_page[0]

    for key, setting, bad, good, bad_hold, bad_text, bad_clear in (
        ("bilge", "ALERT_BILGE_ENTITY", "on", "off", BILGE_HOLD_S, "Bilge alarm: {e} is on.", "Bilge sensor {e} is off again."),
        ("shore", "ALERT_SHORE_POWER_ENTITY", "off", "on", SHORE_HOLD_S, "Shore power lost: {e} is off.", "Shore power is back: {e} is on."),
    ):
        entity = settings.get(setting, "").strip()
        if not entity:
            ha_unreadable.pop(key, None)
            continue
        nr, auth = f"{key}-nr", f"{key}-auth"
        families |= {key, nr, auth}
        label = "Bilge" if key == "bilge" else "Shore power"
        if not ENTITY_RE.fullmatch(entity):
            conds[nr] = Cond(True, f"{label} sensor not reporting: {setting} is not a valid Home Assistant entity id, so the alert "
                                   "cannot work. Correct it in Control Panel settings.",
                             f"{label} sensor setting is valid again.", NOT_REPORTING_HOLD_S)
            continue
        with probes.guard(key):
            if probes.expired():
                keep(key), keep(nr), keep(auth)
                continue
            current = probes.ha_state(entity)
            if current is not None:
                ha_unreadable.pop(key, None)
            if current is HA_UNAUTHORIZED:     # no token, or HA rejected it: this alert cannot work, so say so (active alert untouched)
                keep(key)
                conds[auth] = Cond(True, f"{label} alert is not working: Home Assistant token is missing or was rejected, so {entity} cannot be checked. "
                                         "Set a new long-lived access token in Control Panel settings.",
                                   f"{label} alert is working again: {entity} can be read.", NOT_REPORTING_HOLD_S)
                continue
            nr_text = f"{label} sensor not reporting: {entity} is {current if current not in (None, 'missing') else 'not found in Home Assistant'}."
            if current is None:
                keep(key), keep(auth)   # Home Assistant unreachable or unreadable answer: cannot tell
                # Home Assistant answering while the state stays unreadable means this alert cannot work.
                page = None if paused else front_page_up()
                if remote_ha and not paused and page is None:
                    keep(nr)   # not probed this run: the timer goes on
                    continue
                if paused or not (page or remote_ha):
                    ha_unreadable.pop(key, None)
                    keep(nr)
                    continue
                since = ha_unreadable.get(key)
                if not isinstance(since, dict):
                    since = ha_unreadable[key] = {}
                if lasted(since) >= HA_UNREADABLE_HOLD_S:
                    text = (f"{label} sensor not reporting: {entity} cannot be read although Home Assistant is answering." if page else
                            f"{label} sensor not reporting: Home Assistant cannot be reached, so {entity} cannot be checked "
                            "and this alert cannot warn you.")
                    if announced_to_owner(alerts_state.get(nr, {})):
                        alerts_state[nr]["message"] = text   # no new message; the repeat says what is true now
                        keep(nr)
                    else:
                        conds[nr] = Cond(True, text, f"{label} sensor {entity} is reporting again.")
                else:
                    keep(nr)
                continue
            conds[auth] = Cond(False, "", f"{label} alert is working again: {entity} can be read.")
            entity_404[key] = current == "missing"
            if current == bad:
                conds[key] = Cond(True, bad_text.format(e=entity), bad_clear.format(e=entity), bad_hold)
                conds[nr] = Cond(False, "", f"{label} sensor {entity} is reporting again.")
            elif current == good:
                clear_hold = CYCLING_CLEAR_HOLD_S if alerts_state.get(key, {}).get("cycling") else CLEAR_HOLD_S
                conds[key] = Cond(False, "", bad_clear.format(e=entity), clear_hold=clear_hold)
                conds[nr] = Cond(False, "", f"{label} sensor {entity} is reporting again.")
            else:                              # unavailable, unknown, empty, missing: this is NOT an all-clear
                keep(key)
                conds[nr] = Cond(True, nr_text, f"{label} sensor {entity} is reporting again.", NOT_REPORTING_HOLD_S)

    if low is not None or datapath:      # the battery and stale-data checks share one InfluxDB read token
        families |= {"influx-auth", "influx-query"}
        with probes.guard("influx"):
            if probes.influx_auth is True:
                conds["influx-auth"] = Cond(True, "Battery and stale-data alerts are not working: InfluxDB rejected the read token.",
                                            "Battery and stale-data alerts are working again: InfluxDB accepted the read token.", NOT_REPORTING_HOLD_S)
            elif probes.influx_auth is False:
                conds["influx-auth"] = Cond(False, "", "Battery and stale-data alerts are working again: InfluxDB accepted the read token.")
            else:
                keep("influx-auth")
            # A query that fails for any other reason (wrong bucket 404, 5xx, timeout) disables the same checks silently, so say so too.
            # The entry's first_seen is the "unusable since" time; the alert is raised after the same hold as the auth alert.
            if probes.influx_fail:
                conds["influx-query"] = Cond(True, f"Battery and stale-data alerts are not working: InfluxDB query failed ({probes.influx_fail}).",
                                             "Battery and stale-data alerts are working again: InfluxDB queries succeed.", NOT_REPORTING_HOLD_S)
            elif probes.influx_ok:
                conds["influx-query"] = Cond(False, "", "Battery and stale-data alerts are working again: InfluxDB queries succeed.")
            else:
                keep("influx-query")

    # Room on the filesystem holding the data: a full disk stops the logging and the alert records.
    families.add("disk")
    with probes.guard("disk space"):
        free = None if paused else io.disk_free(data_dir)
        if free is None:
            if paused:
                restart_hold("disk")
            keep("disk")
        else:
            entry = alerts_state.get("disk", {})
            raised = announced_to_owner(entry) or bool(entry.get("attempted_at"))
            conds["disk"] = Cond(free < (DISK_OK_BYTES if raised else DISK_LOW_BYTES),
                                 f"Disk space is low: {free / (1 << 30):.1f} GiB free where VesselStack keeps its data. "
                                 "Run: sudo vesselstackctl doctor",
                                 f"Disk space is OK again: {free / (1 << 30):.1f} GiB free.", DISK_HOLD_S)

    # A stack stopped for a backup or restart that was never started again (power cut, killed backup).
    families.add("resume-pending")
    with probes.guard("resume-pending"):
        if paused:
            keep("resume-pending")
        else:
            age = io.resume_pending_age(now)
            if age is not None and "resume-pending" not in alerts_state:
                age = min(age, clock.up)   # a clock set forward must not age the record past the limit
            conds["resume-pending"] = Cond(age is not None and age >= RESUME_PENDING_AFTER_S, RESUME_PENDING_TEXT,
                                           "VesselStack was started again after the interrupted backup or restart.")

    # Boot change
    with probes.guard("boot"):
        boot = io.boot_id()
        if boot:
            if state.get("boot_id") and state["boot_id"] != boot:
                shutdown = io.previous_shutdown()
                note = {"unclean": "The previous shutdown was not clean.", "clean": "The previous shutdown was clean."}.get(shutdown, "Whether the previous shutdown was clean is unknown.")
                events.append((f"boot:{boot}", f"The boat computer restarted. {note}"))
            elif not state.get("boot_id"):
                state["boot_id"] = boot

    # Backups
    with probes.guard("backup"):
        record = io.read_json(BACKUP_LAST_FILE)
        interval = {"daily": 86400, "weekly": 604800}.get(settings.get("VESSELSTACK_BACKUP_SCHEDULE", "off"))
        if interval:
            families.add("backup-stale")
        success_seen = isinstance(record, dict) and parse_iso(record.get("last_success_at")) is not None
        if interval and not success_seen:
            # A schedule with no recorded success (never ran, or every run failed): count from when we first saw the schedule.
            first_seen = parse_iso(state.get("schedule_first_seen"))
            if first_seen is None:
                first_seen = now
                state["schedule_first_seen"] = iso(now)
            conds["backup-stale"] = Cond(now - first_seen > 2 * interval,
                                         f"Scheduled backups are set but none has succeeded since {iso(first_seen)[:10]}.",
                                         "Scheduled backups are succeeding again.")
        else:
            state.pop("schedule_first_seen", None)
        if isinstance(record, dict):
            if record.get("result") == "failed" and record.get("finished_at"):
                status = re.sub(r"[^0-9A-Za-z_-]", "", str(record.get("exit_status", "")))
                events.append((f"backup-failed:{record['finished_at']}", f"The scheduled backup failed (exit status {status or 'unknown'}). Run: sudo vesselstackctl doctor"))
            success = parse_iso(record.get("last_success_at"))
            if interval and success is not None:
                conds["backup-stale"] = Cond(now - success > 2 * interval, f"No successful scheduled backup since {record['last_success_at']}.", "Scheduled backups are succeeding again.")
    return conds, events, families, known_down


def prune_orphans(state: dict[str, Any], families: set[str], known_down: set[str] | None) -> None:
    """Drop entries whose setting no longer exists (e.g. a threshold was blanked), so they cannot stick forever."""
    for key in list(state["alerts"]):
        family, _, rest = key.partition(":")
        if family == "down":
            if known_down is not None and rest not in known_down:
                del state["alerts"][key]
        elif family not in families:
            del state["alerts"][key]


def run(settings: dict[str, str], io: Io, state_path: Path, log, out) -> int:
    scrub = Scrubber(settings)
    if settings.get("ALERTS_ENABLE", "false") != "true":
        return 0
    state = load_state(state_path, runtime=io.runtime_dir)
    now = io.now()
    clamp_state(state, now)
    clock = Clock(io)
    if not isinstance(state.get("announced_up"), dict):
        state["announced_up"] = {}
    deadline = io.monotonic() + RUN_DEADLINE_S
    probes, telegram = Probes(io, settings, deadline), Telegram(io, settings, scrub, log)
    repeat = positive_int(settings.get("ALERT_REPEAT_MINUTES", "60"), 60) * 60
    conds, events, families, known_down = evaluate(io, settings, probes, state, now, str(state_path.parent))
    for label, error_class in probes.faults:
        log(f"check '{label}' failed unexpectedly ({error_class}); the other checks still ran")
    prune_orphans(state, families, known_down)
    sends = failures = skipped_sends = 0
    first_errors: list[str] = []
    held_down = held_auth = False
    stored, saved = "primary", ""

    def persist() -> None:
        nonlocal stored, saved
        stored = store_state(state_path, state, io.runtime_dir)
        saved = json.dumps(state, sort_keys=True)

    # Save before anything is sent: it shows whether this run can remember what it sends.
    state.update({"last_run_at": iso(now), "last_run_ok": not probes.faults,
                  "last_error_class": probes.faults[0][1] if probes.faults else "", "last_run_skipped": probes.skipped})
    persist()
    blind = stored == "none"   # holds cannot be timed and sent messages are forgotten

    def deliver(text: str, urgent: bool = False) -> bool:
        nonlocal sends, failures, skipped_sends
        if blind and not urgent and clock.up % BLIND_SLOT_S >= BLIND_WINDOW_S:
            return False
        if io.monotonic() > deadline:
            skipped_sends += 1       # not a failure: it stays pending and goes out next run
            return False
        ok, error = telegram.send(text)
        sends += 1
        state["last_send"] = {"ok": ok, "at": iso(now), "error": "" if ok else error, "chats": dict(telegram.chats)}
        if not ok:
            failures += 1
            first_errors.append(error)
        return ok

    def flush_queued() -> None:
        """One-shot notes about alerts that came and went while nothing could be delivered; retried until sent."""
        for qkey in sorted(state["queued"]):
            if blind and qkey.startswith(("battery-silent:", "battery-back:")):
                continue   # sent "once": not possible while nothing can be remembered
            if qkey in done:
                del state["queued"][qkey]
            elif deliver(state["queued"][qkey]):
                done[qkey] = iso(now)
                del state["queued"][qkey]
                persist()

    # Events first: a reboot clears last_sent so that still-active alerts are announced again.
    done = state["events"]
    for key, text in events:
        if key in done:
            continue
        if deliver(text):
            done[key] = iso(now)
            if key.startswith("boot:"):
                state["boot_id"] = key.split(":", 1)[1]
                for entry in state["alerts"].values():
                    if entry.get("last_sent"):
                        entry["delivered"] = True
                    entry["last_sent"] = ""
                state["announced"] = {}     # a reboot re-announces active alerts at once
            persist()

    # One message while the data disk cannot be written, one when it can again.
    storage = state.get("storage_alert")
    if stored != "primary":
        if not isinstance(storage, dict):
            storage = state["storage_alert"] = {"sent": False}
        storage.pop("ok_up", None)
        if not storage.get("sent") and deliver(STORAGE_BLIND_TEXT if blind else STORAGE_TEXT):
            storage["sent"] = True
            persist()
    elif isinstance(storage, dict):
        ok_for = clock.age(storage, "ok_up")
        if ok_for is None:
            clock.mark(storage, "ok_up")
        elif ok_for >= STORAGE_OK_HOLD_S and (not storage.get("sent") or deliver(STORAGE_OK_TEXT)):
            del state["storage_alert"]
            persist()
    flush_queued()

    for key, cond in sorted(conds.items()):
        entry = state["alerts"].get(key)
        if entry is not None and (cond.keep or cond.active):
            entry.pop("off_up", None)   # not read as off: the off hold starts again
        if cond.keep:
            if entry is None:
                continue
            if not (announced_to_owner(entry) or entry.get("attempted_at")):
                continue   # still being held: only a reading can raise it, never "cannot tell"
            cond = Cond(True, entry.get("message", key), "", 0)
        elif cond.active:
            if entry is None:
                entry = state["alerts"][key] = {"first_seen": iso(now), "last_sent": "", "message": cond.text}
                if key in STEADY_CLEAR:
                    cleared_for = clock.age(state, f"{key}_cleared_up")
                    entry["cycling"] = cleared_for is not None and cleared_for < CYCLING_CLEAR_HOLD_S
            elif entry.pop("clearing", False):   # re-activated after a failed clear: start over
                entry["first_seen"], entry["last_sent"] = iso(now), ""
                for name in ("delivered", "attempted_at", "first_up", "last_up"):
                    entry.pop(name, None)
            entry["message"] = cond.text
        if cond.active:
            held_for = clock.age(entry, "first_up")
            if held_for is None:
                clock.mark(entry, "first_up")
                held_for = 0.0
            ready = blind or announced_to_owner(entry) or bool(entry.get("attempted_at")) or held_for >= cond.hold
            if not ready:
                continue
            if key.startswith("down:"):
                held_down = True
            if key.endswith("-auth") or key in ("influx-query", "resume-pending"):
                held_auth = True     # a held "cannot read the sensor / InfluxDB" alert (credentials or unusable query)
            last = parse_iso(entry.get("last_sent"))
            if last is not None:
                since_sent = clock.age(entry, "last_up")
                if (now - last if since_sent is None else since_sent) < repeat:
                    continue
            else:
                prior = parse_iso(state["announced"].get(key))
                if prior is not None and key not in STEADY_CLEAR:
                    since_announced = clock.age(state["announced_up"], key)
                    if (now - prior if since_announced is None else since_announced) < MIN_REANNOUNCE_S:
                        continue     # a cycling condition: announced moments ago, wait before announcing it again
            entry["attempted_at"] = entry.get("attempted_at") or iso(now)
            if deliver(cond.text, urgent=key == "bilge"):
                entry["last_sent"], entry["delivered"] = iso(now), True
                clock.mark(entry, "last_up")
                if last is None:
                    state["announced"][key] = iso(now)
                    clock.mark(state["announced_up"], key)
                persist()
        elif entry is not None:
            if announced_to_owner(entry):
                if cond.clear_hold:
                    off_for = clock.age(entry, "off_up")
                    if off_for is None:
                        clock.mark(entry, "off_up")
                        continue
                    if off_for < cond.clear_hold:
                        continue
                entry["clearing"] = True
                if deliver(cond.clear):
                    if key in STEADY_CLEAR:
                        clock.mark(state, f"{key}_cleared_up")
                    del state["alerts"][key]
                    persist()
            else:
                if entry.get("attempted_at"):
                    # Held long enough to be announced, but never delivered (offline): say so once instead of discarding it.
                    started = str(entry.get("first_seen", ""))[:16].replace("T", " ")
                    label = str(entry.get("message") or key)[:120]
                    note = f"Earlier alert ({label}) was active from {started} to {iso(now)[:16].replace('T', ' ')} UTC and could not be delivered at the time."
                    if len(state["queued"]) < 20:
                        state["queued"][f"missed:{key}:{entry.get('first_seen', '')}"] = note
                del state["alerts"][key]
    flush_queued()

    now_cut = now - 86400
    for key in list(state["announced"]):
        if (parse_iso(state["announced"][key]) or 0) < now_cut:
            del state["announced"][key]
    for key in list(state["announced_up"]):
        if key not in state["announced"]:
            del state["announced_up"][key]

    protected = {key for key, _ in events}
    for key in sorted(done, key=lambda k: parse_iso(done[k]) or 0, reverse=True)[50:]:
        if key not in protected:
            del done[key]
    boot = io.boot_id()
    if boot and not any(k.startswith("boot:") for k, _ in events):
        state["boot_id"] = state.get("boot_id") or boot

    skipped = probes.skipped + skipped_sends
    state["last_run_skipped"] = skipped
    if json.dumps(state, sort_keys=True) != saved:
        persist()

    url = settings.get("ALERT_HEARTBEAT_URL", "").strip()
    if url.startswith("https://"):
        # /fail only for a real problem: a held component-down, credentials-rejected or InfluxDB-query-unusable alert, a check that
        # raised unexpectedly, a failed Telegram delivery this run, alerts switched on with nowhere to send them, or a
        # data disk that cannot be written.  A running backup is not a problem.
        problem = stored != "primary" or held_down or held_auth or failures > 0 or bool(telegram.ready()) or bool(probes.faults)
        parts = urllib.parse.urlsplit(url)
        path = parts.path.rstrip("/") + ("/fail" if problem else "")
        target = urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))
        try:
            io.http("GET", target, {}, None, 10)
        except OSError as exc:
            log(scrub(f"heartbeat request failed ({exc})"))
    if failures:
        log(f"{failures} of {sends} alert message(s) could not be sent; will retry ({first_errors[0] or 'no reason given'})")
    if stored != "primary":
        log("the alert state could not be saved on the data disk; "
            + ("using the temporary copy" if stored == "fallback" else "no temporary copy either"))
    if skipped:
        log(f"run deadline reached: {skipped} check(s) or message(s) skipped until the next run")
    return 0


def record_failure(state_path: Path, io: Io, exc: Exception) -> None:
    """Best effort, called while holding the lock: lets `doctor` see that the dispatcher itself is failing."""
    try:
        state = load_state(state_path, runtime=io.runtime_dir)
        state.update({"last_run_at": iso(io.now()), "last_run_ok": False, "last_error_class": type(exc).__name__})
        store_state(state_path, state, io.runtime_dir)
    except Exception:  # noqa: BLE001
        pass


def cmd_test(settings: dict[str, str], io: Io, state_path: Path, log, out) -> int:
    scrub = Scrubber(settings)
    ok, error = Telegram(io, settings, scrub, log).send("VesselStack test alert: Telegram alerts are working.")
    with locked(state_path, io.runtime_dir):
        state = load_state(state_path, runtime=io.runtime_dir)
        state["last_send"] = {"ok": ok, "at": iso(io.now()), "error": "" if ok else error, "test": True}
        store_state(state_path, state, io.runtime_dir)
    out("Test alert sent." if ok else f"Test alert FAILED: {error}")
    return 0 if ok else 1


def cmd_status(settings: dict[str, str], io: Io, state_path: Path, out) -> int:
    state = load_state(state_path, repair=False, runtime=io.runtime_dir)
    enabled = settings.get("ALERTS_ENABLE", "false") == "true"
    out(f"Alerts: {'enabled' if enabled else 'disabled (ALERTS_ENABLE=false)'}")
    out(f"Telegram chats configured: {len(chat_ids(settings))}")
    out("Alerts on: " + ", ".join(name for name, key in (
        ("battery", "ALERT_BATTERY_LOW_V"), ("bilge", "ALERT_BILGE_ENTITY"), ("shore power", "ALERT_SHORE_POWER_ENTITY"),
        ("heartbeat", "ALERT_HEARTBEAT_URL")) if settings.get(key, "").strip()) or "stack components, restarts, stale data, backups only")
    active = state["alerts"]
    if not active:
        out("Active alerts: none")
    for key, entry in sorted(active.items()):
        out(f"Active: {entry.get('message', key)} (since {entry.get('first_seen')}, last sent {entry.get('last_sent') or 'never'})")
    last = state.get("last_send") or {}
    if last:
        out(f"Last send: {'ok' if last.get('ok') else 'FAILED'} at {last.get('at')}" + ("" if last.get("ok") else f" - {last.get('error')}"))
    else:
        out("Last send: none yet")
    if state.get("last_run_at"):
        out(f"Last run: {'ok' if state.get('last_run_ok') else 'FAILED (' + str(state.get('last_error_class') or 'unknown') + ')'} at {state.get('last_run_at')}")
    return 0


def cmd_doctor(settings: dict[str, str], io: Io, state_path: Path, out) -> int:
    """Read-only. Prints WARN lines only; never fails."""
    if settings.get("ALERTS_ENABLE", "false") != "true":
        return 0
    if not chat_ids(settings):
        out("WARN alerts are enabled but ALERT_TELEGRAM_CHAT_IDS is empty. Fix: set it in the Control Panel settings or vesselstack.env and rerun the installer")
    if not settings.get("TELEGRAM_BOT_TOKEN", "").strip():
        out("WARN alerts are enabled but no Telegram bot token is set. Fix: add it in Boat Chat Settings")
    for key in ("ALERT_BILGE_ENTITY", "ALERT_SHORE_POWER_ENTITY"):
        entity = settings.get(key, "").strip()
        if entity and not ENTITY_RE.fullmatch(entity):
            out(f"WARN {key} is not a valid Home Assistant entity id and is ignored")
        elif entity and not settings.get("HOME_ASSISTANT_TOKEN", "").strip():
            out(f"WARN {key} is set but HOME_ASSISTANT_TOKEN is empty, so that sensor is never checked. Fix: add the Home Assistant token in Boat Chat Settings")
    state = load_state(state_path, repair=False, runtime=io.runtime_dir)
    if state.get("storage_alert"):
        out("WARN alert storage is failing: the alerts cannot save their records on the data disk. Check free space and "
            "that the disk is not read-only: df -h and journalctl -u vesselstack-alerts.service")
    for key, missing in sorted((state.get("entity_404") or {}).items()):
        if missing:
            out(f"WARN the {key} entity was not found in Home Assistant (entity not found). Fix: check ALERT_{'BILGE' if key == 'bilge' else 'SHORE_POWER'}_ENTITY")
    last = state.get("last_send") or {}
    if last and not last.get("ok"):
        out(f"WARN the last alert message could not be sent ({last.get('error') or 'unknown error'}) at {last.get('at')}. Try: sudo vesselstackctl alerts test")
    ran = parse_iso(state.get("last_run_at"))
    if ran is None:
        out("WARN the alerts dispatcher has not run yet. Check: systemctl status vesselstack-alerts.timer")
    elif io.now() - ran > 300:
        out(f"WARN the alerts dispatcher last ran at {state.get('last_run_at')}, more than 5 minutes ago. Check: systemctl status vesselstack-alerts.timer vesselstack-alerts.service")
    if ran is not None and state.get("last_run_ok") is False:
        out(f"WARN the last alerts run failed ({state.get('last_error_class') or 'unknown error'}). Check: journalctl -u vesselstack-alerts.service")
    return 0


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None, io: Io | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="run", choices=["run", "test", "status", "doctor"])
    parser.add_argument("--env-file", action="append", default=[])
    parser.add_argument("--data", default=None, help="VesselStack data directory (default $VESSELSTACK_DATA)")
    args = parser.parse_args(argv)
    environ = dict(os.environ if environ is None else environ)
    settings = load_settings(environ, args.env_file)
    data = args.data or settings.get("VESSELSTACK_DATA") or "/opt/vesselstack-data"
    state_path = Path(data) / "alerts" / "state.json"
    io = io or Io()
    system_root = environ.get("SYSTEM_ROOT", "").rstrip("/")
    if system_root and isinstance(io, Io):
        io.resume_file = system_root + RESUME_PENDING_FILE
    # systemd names the unit's RuntimeDirectory; `vesselstackctl alerts` runs outside the unit and uses the same path.
    if environ.get("RUNTIME_DIRECTORY"):
        io.runtime_dir = environ["RUNTIME_DIRECTORY"].split(":")[0]
    elif system_root:
        io.runtime_dir = system_root + RUNTIME_DIR
    scrub = Scrubber(settings)

    def log(message: str) -> None:
        sys.stderr.write(scrub(f"vesselstack-alerts: {message}") + "\n")

    def out(message: str) -> None:
        sys.stdout.write(scrub(message) + "\n")

    if io.euid() == 0:
        log("refusing to run as root; run it as the VesselStack service user (vesselstackctl alerts does this)")
        return 1
    strict = args.command in {"test", "status"}   # these report failure; run/doctor never break the timer or doctor
    try:
        if args.command == "status":
            return cmd_status(settings, io, state_path, out)
        if args.command == "doctor":
            return cmd_doctor(settings, io, state_path, out)
        if args.command == "test":
            return cmd_test(settings, io, state_path, log, out)
        with locked(state_path, io.runtime_dir):
            try:
                return run(settings, io, state_path, log, out)
            except Exception as exc:  # never crash-loop the timer, but make the failure visible to doctor
                log(f"unexpected {type(exc).__name__}; will retry next run")
                record_failure(state_path, io, exc)
                return 0
    except Exception as exc:
        log(f"unexpected {type(exc).__name__}" + ("" if strict else "; will retry next run"))
        return 1 if strict else 0


if __name__ == "__main__":
    sys.exit(main())
