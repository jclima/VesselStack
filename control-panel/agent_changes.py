"""The Control Panel side of Boat Chat's proposed changes (slice 2 plan 3.7 and 3.10).

The write service decides and writes; this module only asks it, checks what the browser sent and turns its
codes into sentences.  Nothing here logs or returns a passphrase, a token or a command's error output.
"""
from __future__ import annotations

import json
import logging
import re
import socket
import subprocess
import threading
import time

LOG = logging.getLogger(__name__)
SOCKET = "/run/vesselstack-agent-write/agent-write.sock"
MAX_RESPONSE = 262144
CHANGE_TIMEOUT = 45    # approve and undo
READ_TIMEOUT = 10      # everything else on the socket
STATUS_TIMEOUT = 10    # vesselstackctl agent-write status
TOKEN_TIMEOUT = 60
SWITCH_TIMEOUT = 600   # disable removes up to three heaters; killing it part way would be worse than waiting
GUARDED = ("approved", "applied", "cleaning", "undoing")
IDENT = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{64}")
TOKEN = re.compile(r"[!-~]{1,4096}")

BREAKER = "Switch it off at the breaker."
NOT_SECURE = "Use the secure Control Panel on boat Wi-Fi or open it on the boat computer."
RELOAD = "Refresh the page and try again."
UNKNOWN = ("The write service did not answer in time. The change may still happen. Check the status below "
           "before trying again.")
SOCKET_ERRORS = {
    "stopped": (503, "The write service is not running, so nothing was changed."),
    "busy": (503, "The write service is busy. Check the status below, then try again."),
    "timeout": (504, UNKNOWN),
    "bad": (502, "The write service sent an answer this page could not read. Check the status below."),
}
# code: (HTTP status, sentence).  The codes in SAYS_ITSELF show the service's own fixed sentence instead.
ERRORS = {
    "forbidden": (403, "The write service did not accept the Control Panel."),
    "bad_request": (400, "The write service did not accept that request. " + RELOAD),
    "not_found": (404, "There is no such proposal."),
    "changed": (409, "That proposal changed or is no longer waiting. Read it again."),
    "hash_mismatch": (409, "That is not the proposal you were shown. Read it again."),
    "expired": (409, "That proposal has expired. Ask Boat Chat for it again."),
    "precondition": (409, "Something that is needed is missing. Check the status below."),
    "not_attested": (400, "Tick the statement about this switch first."),
    "refused_target": (409, "VesselStack does not automate that switch."),
    "target_busy": (409, "Another proposal or automation already uses that switch."),
    "ha_unreachable": (503, "Home Assistant did not answer. Check the status below before trying again."),
    "no_token": (503, "The write service has no usable Home Assistant token. Enter one below."),
    "token_rejected": (503, "Home Assistant rejected the token. Enter a new administrator token below."),
    "ha_too_old": (409, "Home Assistant 2024.10 or newer is needed."),
    "not_loaded": (409, "Home Assistant saved it but did not load it. Check that configuration.yaml includes "
                        "automations.yaml."),
    "edited": (409, "That automation was changed in Home Assistant, so VesselStack left it alone. Delete it in "
                    "Home Assistant, then remove it here again."),
    "off_unconfirmed": (409, "The heater did not confirm off. " + BREAKER),
    "busy": (503, "The write service is busy. Check the status below, then try again."),
    "too_many": (409, "VesselStack watches at most three heaters. Remove one first."),
    "limited_loads_off": (409, "Heater automations are not turned on yet on this boat."),
}
SAYS_ITSELF = ("precondition", "refused_target", "target_busy", "too_many", "ha_unreachable")
RECORD_KEYS = ("id", "status", "created_at", "expires_at", "revision", "result", "target_entity", "target_kind",
               "name", "target_name", "source", "applied_at", "undone_at", "automation_id", "automation_entity_id",
               "payload_sha256", "card_sha256", "card", "guard")

CTL_TOKEN = {
    3: (400, "That is not an administrator token. Create one for a Home Assistant administrator account."),
    4: (503, "VesselStack could not reach Home Assistant, so the token was not saved."),
    5: (400, "That does not look like a Home Assistant token. Paste the token alone."),
}
CTL_SWITCH = {
    "enable": {
        10: "Enter a Home Assistant administrator token first.",
        11: "Changes need Home Assistant on this computer. Set the Home Assistant address in Settings to this "
            "computer.",
        12: "Boat Chat holds an administrator token. Give Boat Chat a token from an account that is not an "
            "administrator, then try again.",
        13: "The Boat Chat user is in the docker, lxd, incus or disk group, which amounts to full control of this "
            "computer. Remove it from that group first.",
        14: "VesselStack could not reach Home Assistant. Check that it is running, then try again.",
    },
    "disable": {
        20: "A heater did not confirm off, so changes are still on. " + BREAKER,
        21: "VesselStack could not reach Home Assistant, so changes are still on. If a heater is on, switch it off "
            "at the breaker.",
    },
}
BUSY_EXIT = 75
USAGE_EXIT = 2  # vesselstackctl's usage error: the installed command is older than this page
CTL_OLD = "The installed vesselstackctl does not know that command. Update VesselStack, then try again."
CTL_UNFINISHED = ("VesselStack did not finish in time, so the result is not known. Check the status below and any "
                  "heater.")
CTL_BUSY = "VesselStack is busy. Try again in a moment."
SWITCH_DONE = {"enable": "Changes are on.", "disable": "Changes are off."}
SWITCH_FAILED = {
    "enable": "Changes could not be turned on. Check the status below.",
    "disable": "Changes could not be turned off. Check the status below and any running heater.",
}


class Unreachable(Exception):
    """kind: "stopped", "busy", "timeout" or "bad"."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def call(path, op, args, timeout):
    """One request, one answer, within `timeout` seconds in all."""
    end = time.monotonic() + timeout
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    def wait():
        left = end - time.monotonic()
        if left <= 0:
            raise Unreachable("timeout")
        connection.settimeout(left)

    try:
        wait()
        try:
            connection.connect(path)
        except (FileNotFoundError, ConnectionRefusedError, PermissionError):
            raise Unreachable("stopped") from None
        wait()
        connection.sendall(json.dumps({"v": 1, "op": op, "args": args}).encode("utf-8") + b"\n")
        data = bytearray()
        while not data.endswith(b"\n"):
            wait()
            piece = connection.recv(65536)
            if not piece:
                raise Unreachable("busy")
            data += piece
            if len(data) > MAX_RESPONSE:
                raise Unreachable("bad")
    except socket.timeout:
        raise Unreachable("timeout") from None
    except OSError:
        raise Unreachable("busy") from None  # reset or broken pipe: the service is over its limit
    finally:
        connection.close()
    try:
        answer = json.loads(data.decode("utf-8"))
        if not isinstance(answer["ok"], bool):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Unreachable("bad") from None
    return answer


def run_ctl(ctl, args, env, timeout, input_text=None):
    """(exit code, stdout); the code is None when it did not run to an end.  stderr is dropped."""
    stdin = {"input": input_text} if input_text is not None else {"stdin": subprocess.DEVNULL}
    try:
        done = subprocess.run([str(ctl), "agent-write", *args], text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout, check=False, env=env, **stdin)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return done.returncode, done.stdout or ""


def ctl_status(ctl, env):
    unknown = {"installed": None, "enabled": None, "running": None, "token": "unknown"}
    code, output = run_ctl(ctl, ["status", "--json"], env, STATUS_TIMEOUT)
    try:
        value = json.loads(output)
        if code != 0 or not all(isinstance(value[key], bool) for key in ("installed", "enabled", "running")):
            return unknown
        token = value["token"] if value["token"] in ("set", "missing") else "unknown"
    except (ValueError, KeyError, TypeError):
        return unknown
    return {"installed": value["installed"], "enabled": value["enabled"], "running": value["running"],
            "token": token}


def record(value):
    """Only the fields the page uses."""
    return {key: value.get(key) for key in RECORD_KEYS} if isinstance(value, dict) else None


# -- what the page is told ------------------------------------------------------------
def _proposals(path, end):
    """(records, whether that is everything that matters, whether older history was left out).  A guarded row is asked for by its status too, so
    that newer history can never push a running heater off the list."""
    found, complete, shortened = {}, True, False
    # The unfiltered query is history and is expected to be cut short; "undone" keeps removals in it.
    for status in (None, "pending", "undone") + GUARDED:
        try:
            left = end - time.monotonic()
            if left <= 0:
                raise Unreachable("timeout")
            answer = call(path, "list", {} if status is None else {"status": status}, left)
            if not answer["ok"]:
                raise Unreachable("bad")
        except Unreachable:
            complete = complete and status == "undone"
            continue
        result = answer.get("result")
        if not isinstance(result, list):
            complete = complete and status == "undone"
            continue
        if status in ("pending",) + GUARDED and answer.get("truncated") is True:
            complete = False
        elif answer.get("truncated") is True:
            shortened = True
        for row in result:
            row = record(row)
            if row and isinstance(row.get("id"), str):
                found[row["id"]] = row
    return sorted(found.values(), key=lambda row: row.get("created_at") or 0, reverse=True), complete, shortened


EXPIRING = ("A heater it was running turns off within about 4 minutes, if Home Assistant is running, and stays "
            "off.")


def _problems(state, status, health, complete, shortened=False):
    """Plain words, each with what it means for a running heater."""
    found = []

    def add(level, text):
        found.append({"level": level, "text": text})

    if state in ("off", "not_installed"):
        return found
    if state == "stopped":
        add("danger", "The write service is stopped. " + EXPIRING + " Nothing can be approved or removed until "
                      "it runs again. Check any heater now.")
        return found
    if state == "unanswered":
        add("danger", "The write service did not answer. If this lasts, check any heater by hand.")
        return found
    if state == "unknown":
        add("warning", "VesselStack could not check the write service. Update VesselStack, then check again.")
        return found
    health = health or {}
    guard = health.get("guard") if isinstance(health.get("guard"), dict) else {}
    token = "missing" if status["token"] == "missing" else health.get("token")
    if token == "missing":
        add("danger", "The Home Assistant token is missing. Nothing can be approved or removed. " + EXPIRING)
    elif token == "rejected" or guard.get("token") == "rejected":
        add("danger", "Home Assistant rejected the token. Nothing can be approved or removed. " + EXPIRING
            + " Enter a new administrator token.")
    elif health.get("ha") == "unreachable":
        add("danger", "Home Assistant is not answering. While it is down, nothing here can switch a heater off. "
                      "Check any heater now. It needs its own thermostat and cut-off.")
    if health.get("store") == "error" or guard.get("store") == "error":
        add("danger", "The proposal store cannot be used. No heater gets a new permit, so a running heater turns "
                      "off within about 4 minutes. Check heaters by hand.")
    if guard and not guard.get("alive"):
        add("danger", "The heater guard has stopped. " + EXPIRING + " Restart the write service.")
    elif guard and not guard.get("ok") and guard.get("store") != "error":
        add("warning", "The heater guard is running late. A heater may turn off until it catches up.")
    if health.get("limited_loads") == "off":
        add("info", "Heater approvals are off until they are checked on this boat's Home Assistant "
                    "(AGENT_WRITE_LIMITED_LOADS is off).")
    if not complete:
        add("warning", "Not every proposal could be listed. Do not take this list as every heater.")
    elif shortened:
        add("info", "Only the most recent proposals are listed. Older history is not shown.")
    return found


def overview(path, ctl, env):
    status = ctl_status(ctl, env)
    health, proposals, complete, shortened, reach = None, [], False, False, None
    end = time.monotonic() + READ_TIMEOUT
    try:
        answer = call(path, "health", {}, READ_TIMEOUT)
        health = answer.get("result") if answer["ok"] else None
        proposals, complete, shortened = _proposals(path, end)
    except Unreachable as error:
        reach = error.kind
    if status["installed"] is False:
        state = "not_installed"
    elif status["enabled"] is False:
        state = "off"
    elif reach == "stopped":
        state = "stopped" if status["installed"] is not None else "unknown"
    elif reach is not None:
        state = "unanswered"
    else:
        state = "running"
    if state in ("off", "not_installed") and reach == "stopped":
        complete = True  # turning changes off removes every automation first
    if state not in ("off", "not_installed", "running") and not complete:
        listed = [{"level": "warning", "text": "Proposals could not be listed, so heaters made here may still "
                                               "exist in Home Assistant."}]
    else:
        listed = []
    return {"service": dict(status, state=state, health=health), "proposals": proposals, "complete": complete,
            "history_truncated": shortened,
            "problems": _problems(state, status, health, complete, shortened) + listed, "now": time.time()}


# -- requests from the page ------------------------------------------------------------
def _refused(status, message, reason=None, **extra):
    body = dict(extra, error=message)
    if reason:
        body["reason"] = reason
    return status, body


def _ask(path, op, args, timeout):
    """(result, None) or (None, (status, body))."""
    try:
        answer = call(path, op, args, timeout)
    except Unreachable as error:
        status, message = SOCKET_ERRORS[error.kind]
        return None, _refused(status, message, "unknown" if error.kind == "timeout" else error.kind)
    if answer["ok"]:
        return answer.get("result"), None
    code = answer.get("code")
    status, message = ERRORS.get(code, (502, "The write service could not do that. Check the status below."))
    said = answer.get("message")
    if code in SAYS_ITSELF and isinstance(said, str) and 0 < len(said) <= 300:
        message = said
    return None, _refused(status, message, code if code in ERRORS else "failed")


def _keys(payload, required, optional=()):
    return set(required) <= set(payload) <= set(required) | set(optional)


def _identified(payload):
    return isinstance(payload.get("id"), str) and IDENT.fullmatch(payload["id"]) is not None


def _again(path, ident, refusal):
    """A changed card: send back what is there now, and say which of the two things happened."""
    status, body = refusal
    if body.get("reason") not in ("changed", "hash_mismatch"):
        return refusal
    row, _ = _ask(path, "get", {"id": ident}, READ_TIMEOUT)
    row = record(row)
    if row and row["status"] == "pending":
        message = ("This proposal changed since you read it. Read it again, tick the statement again, then "
                   "approve.")
    else:
        message = "That proposal is no longer waiting."
    return _refused(409, message, body["reason"], record=row)


def approve(payload, path, confirm_passphrase):
    """`confirm_passphrase(missing)` checks payload["passphrase"]; False means it has already answered."""
    base = ("id", "payload_sha256", "card_sha256", "confirmation", "attested")
    if not _keys(payload, base, ("passphrase",)) or not _identified(payload) \
            or not all(isinstance(payload[key], str) and SHA.fullmatch(payload[key])
                       for key in ("payload_sha256", "card_sha256")) or payload["confirmation"] != "APPROVE":
        return _refused(400, "That approval was not complete. " + RELOAD)
    if payload["attested"] is not True:
        return _refused(400, ERRORS["not_attested"][1])
    row, refusal = _ask(path, "get", {"id": payload["id"]}, READ_TIMEOUT)
    if refusal:
        return refusal
    if row.get("target_kind") == "heater":
        if "passphrase" not in payload:
            return _refused(400, "Enter your Control Panel passphrase to approve a heater.")
        if not confirm_passphrase("Set a Control Panel passphrase in Settings, under Signed-in devices, before "
                                  "approving a heater."):
            return None
    elif "passphrase" in payload:
        return _refused(400, "That approval was not complete. " + RELOAD)
    # The hashes are the ones on the card the owner is looking at, never ones read just now.
    args = {key: payload[key] for key in ("id", "payload_sha256", "card_sha256", "attested")}
    result, refusal = _ask(path, "approve", args, CHANGE_TIMEOUT)
    if refusal:
        return _again(path, payload["id"], refusal)
    row = record(result)
    if row["status"] == "applied":
        message = "Applied. Home Assistant is running the automation."
    else:
        message = "Not confirmed yet. Home Assistant has not reported the automation as running. Still checking."
    return 200, {"ok": True, "record": row, "message": message}


def reject(payload, path):
    if not _keys(payload, ("id",)) or not _identified(payload):
        return _refused(400, "Choose one proposal.")
    result, refusal = _ask(path, "reject", {"id": payload["id"]}, READ_TIMEOUT)
    if refusal:
        return _again(path, payload["id"], refusal)
    return 200, {"ok": True, "record": record(result), "message": "Rejected. Nothing was changed."}


def undo(payload, path):
    if not _keys(payload, ("id", "confirmation"), ("turn_target_off",)) or not _identified(payload) \
            or payload["confirmation"] != "UNDO":
        return _refused(400, "Confirm the removal first.")
    row, refusal = _ask(path, "get", {"id": payload["id"]}, READ_TIMEOUT)
    if refusal:
        return refusal
    args = {"id": payload["id"]}
    if row.get("target_kind") == "heater":
        if "turn_target_off" in payload:
            return _refused(400, "A heater is always switched off when its automation is removed.")
    else:
        if not isinstance(payload.get("turn_target_off"), bool):
            return _refused(400, "Choose whether to switch it off.")
        args["turn_target_off"] = payload["turn_target_off"]
    result, refusal = _ask(path, "undo", args, CHANGE_TIMEOUT)
    if refusal:
        status, body = refusal
        if body.get("reason") == "changed":
            body["error"] = "There is nothing to remove for that proposal."
        return status, body
    state = result.get("target_state") if result.get("target_state") in ("on", "off") else "unknown"
    words = {"on": "The switch is on.", "off": "The switch is off.", "unknown": "The switch state is not known."}
    return 200, {"ok": True, "record": record(result.get("record")), "target_state": state,
                 "message": "Automation removed. " + words[state]}


def reset_limit(payload, path, confirm_passphrase):
    if not _keys(payload, ("id", "confirmation", "passphrase")) or not _identified(payload) \
            or payload["confirmation"] != "RESET":
        return _refused(400, "Enter your Control Panel passphrase to reset the run limit.")
    if not confirm_passphrase("Set a Control Panel passphrase in Settings, under Signed-in devices, before "
                              "resetting a run limit."):
        return None
    result, refusal = _ask(path, "reset_limit", {"id": payload["id"]}, READ_TIMEOUT)
    if refusal:
        return refusal
    return 200, {"ok": True, "record": record(result), "message": "Run limit reset."}


def save_token(payload, ctl, env):
    token = payload.get("token")
    if set(payload) != {"token"} or not isinstance(token, str) or not TOKEN.fullmatch(token):
        return _refused(400, CTL_TOKEN[5][1])
    code, _ = run_ctl(ctl, ["token", "--stdin"], env, TOKEN_TIMEOUT, input_text=token)
    if code == 0:
        return 200, {"ok": True, "message": "Token saved."}
    if code is None:  # it was cut off, so it may or may not have been written
        return _refused(504, "VesselStack did not finish in time, so it is not known whether the token was saved. "
                             "Check the status below before trying again.", "unknown")
    if code == BUSY_EXIT:
        return _refused(409, CTL_BUSY)
    if code == USAGE_EXIT:
        return _refused(409, CTL_OLD)
    return _refused(*CTL_TOKEN.get(code, (502, "The token was not saved. Check the status below.")))


class Job:
    """Turning changes on or off, one at a time, off the request so that no browser or proxy gives up on it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = None
        self._number = 0

    def state(self):
        with self._lock:
            return dict(self._state) if self._state else None

    def start(self, action, work):
        """`work()` returns (ok, message, restart_chat)."""
        with self._lock:
            if self._state and self._state["running"]:
                return None
            self._number += 1
            number = self._number
            self._state = {"number": number, "action": action, "running": True, "ok": None, "message": "",
                           "restart_chat": False}
        threading.Thread(target=self._run, args=(number, action, work), daemon=True).start()
        return number

    def _run(self, number, action, work):
        try:
            ok, message, restart = work()
        except Exception as error:  # fixed words only
            LOG.error("agent-write %s failed: exception=%s", action, type(error).__name__)
            ok, message, restart = False, SWITCH_FAILED[action], False
        with self._lock:
            self._state = {"number": number, "action": action, "running": False, "ok": ok, "message": message,
                           "restart_chat": restart}


def switch(action, payload, job, ctl, env, lookups):
    """`lookups(action)` moves Boat Chat between reading and proposing: (restart_chat, a sentence or "")."""
    if payload:
        return _refused(400, "Turning changes on or off takes no settings.")

    def work():
        code, _ = run_ctl(ctl, [action], env, SWITCH_TIMEOUT)
        if code == 0:
            restart, note = lookups(action)
            return True, " ".join(part for part in (SWITCH_DONE[action], note) if part), restart
        if code == BUSY_EXIT:
            return False, CTL_BUSY, False
        if code == USAGE_EXIT:
            return False, CTL_OLD, False
        if code is None:
            return False, CTL_UNFINISHED, False
        return False, CTL_SWITCH[action].get(code, SWITCH_FAILED[action]), False

    number = job.start(action, work)
    if number is None:
        return _refused(409, "Changes are already being turned on or off. Wait for that to finish.")
    return 202, {"ok": True, "job": number, "message": "Turning changes %s." % ("on" if action == "enable"
                                                                               else "off")}
