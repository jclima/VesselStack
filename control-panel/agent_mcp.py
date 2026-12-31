"""The Control Panel side of "Your own AI app" (the local MCP adapter).

`vesselstackctl` does the work, except removing an app: that runs agent-mcp/mcp_admin.py directly, so that it
works while another command holds the lifecycle lock.  This module only runs them with an argument list, keeps
the fields the page uses and turns codes into sentences.  Nothing here logs or returns a command's error output, and the one
access key `add` returns is never logged, stored or put in a job.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

LOG = logging.getLogger(__name__)
ADMIN = Path(__file__).resolve().parents[1] / "agent-mcp" / "mcp_admin.py"
STATUS_TIMEOUT = 15
CLIENT_TIMEOUT = 30    # add and remove
SWITCH_TIMEOUT = 600   # killing a half-done publish would be worse than waiting
MAX_OUTPUT = 131072
BUSY_EXIT = 75
USAGE_EXIT = 2         # vesselstackctl's usage error: the installed command is older than this page

# As agent-mcp/mcp_clients.py; a test holds them together.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
CLIENT_ID = re.compile(r"[0-9a-f]{8}")
TOKEN = re.compile(r"vsmcp_([0-9a-f]{8})_([A-Za-z0-9_-]{43})")
DAYS = (30, 90, 365)
# The address is copied into a shell command, so only these two shapes are passed on.
ADDRESS = re.compile(r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?:8791/mcp|http://127\.0\.0\.1:8791/mcp")
MODES = ("off", "read", "propose")
SERVICES = ("active", "inactive", "failed", "missing")

NOT_SECURE = ("Adding an app, or turning this on, needs a secure connection. Use Secure app access, or the Control "
              "Panel on the boat computer itself.")
OLD = "The installed vesselstackctl does not know this yet. Update VesselStack, then try again."
BUSY = "VesselStack is busy. Try again in a moment."
UNREADABLE = "The state of Your own AI app could not be checked. Reload this page to try again."
MAYBE_ADDED = ("It is not known whether the app was added. A key may exist that you have not seen. Check the list "
               "below and remove any app you do not recognise, then add it again.")
MAYBE_REMOVED = "It is not known whether the app was removed. Check the list below, then try again."
# code: (HTTP status, sentence).  A code here means nothing was changed.
REFUSED = {
    "off": (409, "Turn Your own AI app on first. Nothing was changed."),
    "bad_name": (400, "Use a name of 1 to 40 letters, digits, spaces, dots, dashes or underscores, starting with a "
                      "letter or digit, and not eight hexadecimal digits. Nothing was changed."),
    "bad_days": (400, "Choose 30, 90 or 365 days. Nothing was changed."),
    "duplicate": (409, "An app with that name is already connected. Nothing was changed."),
    "limit": (409, "Eight apps are already connected. Remove one first. Nothing was changed."),
    "clock": (409, "The boat's clock looks wrong. Set the time, or remove all apps, then try again. Nothing was "
                   "changed."),
    "damaged": (409, "The list of connected apps cannot be used. Choose Remove all apps to replace it. Nothing was "
                     "changed."),
    "unwritable": (503, "The list of connected apps could not be written. Nothing was changed."),
    "pending": (409, "Every app still has to be removed, because an earlier removal did not finish. Choose Remove all "
                     "apps first. Nothing was changed."),
    "not_found": (404, "That app is not in the list any more. Nothing was changed."),
    "no_service_user": (503, "This installation does not have the service for your own AI app yet. Update "
                             "VesselStack."),
    "not_root": (503, "The Control Panel is not allowed to do this. Nothing was changed."),
    "usage": (503, OLD),
    "not_removed": (503, "The list of connected apps could not be written, so that app's key still works. Choose "
                         "Remove all apps."),
    "not_removed_blocked": (503, "No app key works now, but the list of connected apps could not be written. Free "
                                 "some space on the boat computer, then choose Remove all apps."),
    "not_removed_all": (503, "The apps could not be removed, so their keys still work. Choose Turn off, free some "
                             "space on the boat computer, then choose Remove all apps again."),
}
ALL_REMOVED = "All apps were removed. No key works now."
ALL_MARKED = ("No key works now, but the list of connected apps could not be rewritten. Free some space on the boat "
              "computer, then choose Remove all apps again before you add one.")
LINKED = "The list of connected apps is behind a symbolic link; it was not followed. Nothing was changed."
SWITCH_DONE = {"off": "Your own AI app is off. No app can connect.",
               "read": "Your own AI app is on, read only.",
               "propose": "Your own AI app is on and may propose changes."}
SWITCH_FAILED = ("VesselStack did not make that change. On the boat computer run this to see why: "
                 "sudo vesselstackctl %s")
SWITCH_UNFINISHED = "VesselStack did not finish in time, so the result is not known. Check the state below."
PASSPHRASE_NOT_REVOKED = ("Apps connected under Your own AI app may still be connected. Open Connect your AI and "
                          "choose Remove all apps, or on the boat computer run: "
                          "sudo vesselstackctl agent client revoke --all")
PASSPHRASE_BLOCKED = ("No app key works now, but the list of connected apps still has to be cleaned up. Free some space "
                      "on the boat computer, then open Connect your AI and choose Remove all apps.")


def _run(command, env, timeout):
    """(exit code, stdout, started).  The code is None when the command did not run to an end.  stderr is dropped."""
    try:
        done = subprocess.run([str(part) for part in command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, errors="replace", timeout=timeout, check=False,
                              env=env)
    except subprocess.TimeoutExpired:
        return None, "", True
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, "", False
    return done.returncode, done.stdout or "", True


def _json(output):
    if len(output) > MAX_OUTPUT:
        return None
    try:
        value = json.loads(output)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _moment(value):
    return type(value) is int and 0 <= value < 2 ** 40


def client(value):
    """One app with only the fields the page uses, or None when it is not the helper's shape."""
    if not isinstance(value, dict):
        return None
    ident, name, status = value.get("id"), value.get("name"), value.get("status")
    if not (isinstance(ident, str) and CLIENT_ID.fullmatch(ident) and isinstance(name, str) and NAME.fullmatch(name)
            and status in ("active", "expired", "revoked") and _moment(value.get("created"))
            and _moment(value.get("expires"))):
        return None
    last = value.get("last_used")
    return {"id": ident, "name": name, "status": status, "created": value["created"], "expires": value["expires"],
            "last_used": last if _moment(last) else None}


def _sentence(value):
    if not isinstance(value, str):
        return None
    return "".join(ch for ch in value if ch.isprintable())[:300].strip() or None


def _unavailable(problem):
    return {"available": False, "problem": problem, "mode": None, "lookups": None, "effective": None,
            "service": None, "published": False, "local": False, "address": None, "clients": None}


def status(ctl, env):
    code, output, _ = _run([ctl, "agent-mcp", "status", "--json"], env, STATUS_TIMEOUT)
    if code == USAGE_EXIT:
        return _unavailable(OLD)
    value = _json(output)
    if (code != 0 or value is None or value.get("ok") is not True
            or any(value.get(key) not in MODES for key in ("mode", "lookups", "effective"))
            or value.get("service") not in SERVICES
            or not all(isinstance(value.get(key), bool) for key in ("published", "local"))):
        return _unavailable(UNREADABLE)
    address = value.get("address")
    rows = value.get("clients")
    clients = [client(row) for row in rows] if isinstance(rows, list) else [None]
    return {"available": True, "problem": _sentence(value.get("problem")),
            **{key: value[key] for key in ("mode", "lookups", "effective", "service", "published", "local")},
            "address": address if isinstance(address, str) and ADDRESS.fullmatch(address) else None,
            # One row that cannot be read hides the list: a partial list could leave out an app that has access.
            "clients": None if None in clients else clients}


def _refused(status_code, message, reason="refused"):
    return status_code, {"error": message, "reason": reason}


def valid_add(payload):
    """(name, days) or None."""
    name, days = payload.get("name"), payload.get("days")
    if not (isinstance(name, str) and NAME.fullmatch(name) and name == name.strip()
            and not CLIENT_ID.fullmatch(name) and "vsmcp_" not in name):
        return None
    return (name, days) if type(days) is int and days in DAYS else None


def _known_refusal(code, output):
    """The answer for a command that says it changed nothing, else None."""
    value = _json(output)
    if value is not None and value.get("ok") is False and code not in (0, None):
        reason = value.get("code")
        return _refused(*REFUSED[reason]) if isinstance(reason, str) and reason in REFUSED else None
    if value is None and code == USAGE_EXIT:
        return _refused(503, OLD)
    if value is None and code == BUSY_EXIT:
        return _refused(503, BUSY)
    return None


def add(name, days, ctl, env):
    """The only answer that holds a key.  Nothing about it is logged."""
    code, output, started = _run([ctl, "agent", "client", "add", name, "--days", str(days), "--json"], env,
                                 CLIENT_TIMEOUT)
    if not started:
        return _refused(503, UNREADABLE)
    refusal = _known_refusal(code, output)
    if refusal:
        return refusal
    value = _json(output)
    if code == 0 and value is not None and value.get("ok") is True:
        row, token = client(value.get("client")), value.get("token")
        match = TOKEN.fullmatch(token) if isinstance(token, str) else None
        if row and match and match.group(1) == row["id"] and row["name"] == name:
            return 200, {"ok": True, "client": row, "token": token}
    return _refused(502, MAYBE_ADDED, "maybe_added")


CHANGED = "Your %s changed while the app was being added, so the app was removed. Try again."
CHANGED_LEFT = ("Your %s changed while the app was being added, and the app could not be removed. Choose Remove all "
                "apps, then try again.")


BLOCKED_ADD = ("All connected apps were being removed while this one was added, so its key was not kept. Choose Remove "
               "all apps, then add it again.")


def withdraw(answer, word, directory, env, blocked=False):
    """For a key made while `word` (the passphrase or boat code) was changing, or while a removal of every app
    could not finish (`blocked`): removed, and never returned."""
    removed = revoke({"id": answer["client"]["id"]}, directory, env)[0]
    if blocked:
        return _refused(409, BLOCKED_ADD, "pending")
    if removed in (200, 404):  # 404: the change has removed it already
        return _refused(409, CHANGED % word, "passphrase_changed")
    return _refused(503, CHANGED_LEFT % word, "not_removed")


def _absent(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def revoke(payload, directory, env):
    """`{"id": 8 hex}` or `{"all": true}`.  `directory` is the store of connected apps."""
    everything = set(payload) == {"all"} and payload["all"] is True
    ident = payload.get("id")
    if not everything and not (set(payload) == {"id"} and isinstance(ident, str) and CLIENT_ID.fullmatch(ident)):
        return _refused(400, "That request was not accepted. Reload this page and try again.")
    if os.path.islink(directory):
        return _refused(409, LINKED)
    # Nothing was ever added: the answer is known, and the helper needs the store folder.
    if _absent(os.path.join(directory, "clients.json")):
        if not everything:
            return _refused(*REFUSED["not_found"])
        if all(_absent(os.path.join(directory, name)) for name in ("apps-to-be-removed", "apps-blocked")):
            return 200, {"ok": True, "message": ALL_REMOVED}
    # As common/vesselstack_auth.py _remove_apps.  The helper has its own file lock and atomic writes.
    command = [sys.executable, "-I", "-B", ADMIN] + (["revoke-all"] if everything else ["revoke", ident]) + ["--json"]
    code, output, started = _run(command, {**env, "AGENT_MCP_DIR": directory}, CLIENT_TIMEOUT)
    if not started:
        return _refused(503, UNREADABLE)
    refusal = _known_refusal(code, output)
    if refusal:
        return refusal
    value = _json(output)
    if code == 0 and value is not None and value.get("ok") is True:
        row = client(value.get("client"))
        if everything:
            return 200, {"ok": True, "message": ALL_MARKED if value.get("marked") else ALL_REMOVED}
        return 200, {"ok": True, "message": "Removed %s. Its key no longer works." % (row["name"] if row else "that app")}
    return _refused(502, MAYBE_REMOVED, "maybe_removed")


class Job:
    """One turn-on or turn-off at a time; its state holds fixed words only."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = None
        self._number = 0

    def state(self):
        with self._lock:
            return dict(self._state) if self._state else None

    def start(self, mode, work):
        """`work()` returns (ok, message).  None when a change is already running."""
        with self._lock:
            if self._state and self._state["running"]:
                return None
            self._number += 1
            number = self._number
            self._state = {"number": number, "mode": mode, "running": True, "ok": None, "message": ""}
        threading.Thread(target=self._finish, args=(number, mode, work), daemon=True).start()
        return number

    def _finish(self, number, mode, work):
        try:
            ok, message = work()
        except Exception as error:  # fixed words only
            LOG.error("agent-mcp switch failed: exception=%s", type(error).__name__)
            ok, message = False, SWITCH_UNFINISHED
        with self._lock:
            self._state = {"number": number, "mode": mode, "running": False, "ok": ok, "message": message}


def switch(mode, job, ctl, env, with_lookups=False):
    def work():
        args = ["agent-mcp", "disable"]
        if mode != "off":
            args = ["agent-mcp", "enable"] + (["--propose"] if mode == "propose" else [])
            if with_lookups:
                args.append("--with-lookups")
            now = status(ctl, env)
            if not now["available"]:
                return False, now["problem"]
            # Changing what an on, boat-computer-only setup may do must not publish it on the tailnet.
            if now["local"] and now["mode"] != "off":
                args.append("--local")
        code, _, started = _run([ctl, *args], env, SWITCH_TIMEOUT)
        if code == 0:
            return True, SWITCH_DONE[mode]
        if code == BUSY_EXIT:
            return False, BUSY
        if code == USAGE_EXIT:
            return False, OLD
        if code is None and started:
            return False, SWITCH_UNFINISHED
        return False, SWITCH_FAILED % " ".join(args)

    number = job.start(mode, work)
    if number is None:
        return _refused(409, "A change to Your own AI app is already running. Wait for it to finish.")
    return 202, {"ok": True, "job": number, "message": "Changing Your own AI app."}
