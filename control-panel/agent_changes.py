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
SWITCH = re.compile(r"switch\.[a-z0-9_]{1,248}")
MAX_NAME = 80  # as the write service keeps it
SHA = re.compile(r"[0-9a-f]{64}")
TOKEN = re.compile(r"[!-~]{1,4096}")

BREAKER = "Switch it off at the breaker."
NOT_SECURE = "Use the secure Control Panel on boat Wi-Fi or open it on the boat computer."
ALLOW_NOT_SECURE = ("Allowing a heater needs a secure connection. Use Secure app access, or the Control Panel on "
                    "the boat computer itself.")
ALLOW_EASY_NOTE = " Turning on Secure app access switches this boat to strict sign-in."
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
    "heater_not_allowed": (409, "This heater is not allowed. Allow it under Allowed heaters first."),
}
SAYS_ITSELF = ("precondition", "refused_target", "target_busy", "too_many", "ha_unreachable",
               "heater_not_allowed")
# For allowing and stopping, these codes mean something other than a proposal, and the service's sentence says what.
HEATER_SAYS_ITSELF = SAYS_ITSELF + ("bad_request", "busy", "changed", "hash_mismatch", "not_attested")
RECORD_KEYS = ("id", "status", "created_at", "expires_at", "revision", "result", "target_entity", "target_kind",
               "name", "target_name", "source", "applied_at", "undone_at", "automation_id", "automation_entity_id",
               "payload_sha256", "card_sha256", "card", "guard", "heater_allowed")
ALLOWED_KEYS = ("entity_id", "name", "allowed_at", "allowed", "changed", "held", "device", "waiting", "found")
CANDIDATE_KEYS = ("entity_id", "name", "state", "allowed")

# -- allowed heaters: what the owner is told --------------------------------------
# aw_service.MAYBE_SAVED: the one refusal after which the switch may be allowed all the same.  A test holds them
# together.
MAYBE_SAVED = ("The list of allowed heaters could not be confirmed saved. This heater may be allowed after a "
               "restart. Stop allowing it again, and check the boat computer's disk.")
ALLOWED_NOW = "%s is allowed. You still approve each automation for it."
ALLOW_UNKNOWN = ("The write service did not answer, so it is not known whether the heater is allowed. Check the "
                 "list below. If you do not want it allowed, stop allowing it.")
STOP_UNKNOWN = ("The write service did not answer, so it is not known whether the heater is still allowed. Check "
                "the list below, then try again. Check the heater now.")
STOPPED = {
    "none": "%s is no longer allowed.",
    "removed": "%s is no longer allowed. The heater is off and its automation was removed.",
    "off_unconfirmed": "%s is no longer allowed, but the heater did not confirm off. Switch it off at the breaker. "
                       "While its write service can reach Home Assistant, VesselStack tries to switch it off, and it "
                       "keeps the automation until you remove it.",
    "edited": "%s is no longer allowed. Its automation was changed in Home Assistant, so VesselStack left it there "
              "and gives it no permit. Check the heater now. Delete the automation in Home Assistant, then remove "
              "it here.",
    "unreachable": "%s is no longer allowed. Home Assistant did not answer, so the automation may still be there. "
                   "VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to "
                   "switch the heater off. Check the heater now.",
    "busy": "%s is no longer allowed. Its automation is being worked on and was not removed. VesselStack gives it "
            "no permit and, while its write service can reach Home Assistant, tries to switch it off. Check the "
            "heater now. Remove the automation below.",
    "not_checked": "%s is no longer allowed, but VesselStack could not check its automation. Check the heater now.",
}
NOT_SAVED = ("%s is no longer allowed for now, but that could not be saved on the boat computer. If the write "
             "service restarts, it may be allowed again. Check the disk, then stop allowing it again.")
LIST_UNREADABLE = ("The list of allowed heaters could not be read, so no heater is allowed and VesselStack permits "
                   "no automation to run one. Check every heater now. Allow each heater again.")
LIST_UNSAVED = ("A change to the allowed heaters could not be saved on the boat computer. If the write service "
                "restarts, the list may be different. Check the disk.")
NOT_ALLOWED_RUNS = ("An automation exists for a heater that is not allowed: %s. VesselStack gives it no permit and, "
                    "while its write service can reach Home Assistant, tries to switch it off. Check the heater. Allow "
                    "the heater, or remove the automation.")
NOT_ALLOWED_CHECK = ("An automation exists for a heater that is not allowed: %s. Check the heater now. Allow the "
                     "heater, or remove the automation.")
NOT_ALLOWED_EDITED = ("An automation exists for a heater that is not allowed: %s. It was changed in Home Assistant. "
                      "Check the heater now. Delete it in Home Assistant, then remove it here.")
_NAMES = {}  # switch: the name last shown, so that stopping never waits to look one up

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


EXPIRING = ("A heater it was running should turn off within about 4 minutes, if Home Assistant is running. Check "
            "that it has.")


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
        add("danger", "The proposal store cannot be used. No heater gets a new permit. " + EXPIRING)
    if guard and not guard.get("alive"):
        add("danger", "The heater guard has stopped. " + EXPIRING + " Restart the write service.")
    elif guard and not guard.get("ok") and guard.get("store") != "error":
        add("warning", "The heater guard is running late. A heater may turn off until it catches up.")
    listed = health.get("heaters") if isinstance(health.get("heaters"), dict) else {}
    if listed.get("list") == "error":
        add("danger", LIST_UNREADABLE)
    elif listed.get("list") == "unsaved":
        add("warning", LIST_UNSAVED)
    if not complete:
        add("warning", "Not every proposal could be listed. Do not take this list as every heater.")
    elif shortened:
        add("info", "Only the most recent proposals are listed. Older history is not shown.")
    return found


def _automation(value):
    return {key: value.get(key) for key in ("id", "name", "status")} if isinstance(value, dict) else None


def _switch_row(value, keys):
    if not isinstance(value, dict) or not isinstance(value.get("entity_id"), str):
        return None
    row = {key: value.get(key) for key in keys}
    row["automation"] = _automation(value.get("automation"))
    _NAMES[row["entity_id"]] = row["name"]
    return row


def _heater_list(result):
    """The service's list, cut to what the page uses, or None when it is not one."""
    if not isinstance(result, dict) or result.get("list") not in ("ok", "error", "unsaved") \
            or not isinstance(result.get("allowed"), list):
        return None
    value = {key: result.get(key) for key in ("list", "max", "statements", "statement_sha256", "notice")}
    value["allowed"] = [row for row in (_switch_row(item, ALLOWED_KEYS) for item in result["allowed"]) if row]
    return value


def _heaters(path):
    """Asked for on its own, so that its failure hides nothing else."""
    try:
        answer = call(path, "heaters", {}, READ_TIMEOUT)
    except Unreachable:
        return None
    return _heater_list(answer.get("result")) if answer["ok"] else None


def _automations_known(health):
    """False while a heater with no automation listed may have one all the same."""
    if not isinstance(health, dict) or health.get("store") != "ok":
        return False
    guard = health.get("guard")
    return not (isinstance(guard, dict) and guard.get("store") == "error")


def _not_allowed_line(row):
    """It never says the heater is off, and asks for a check at once where something suggests it is not."""
    guard = row.get("guard") if isinstance(row.get("guard"), dict) else {}
    if row.get("result") == "edited":
        return NOT_ALLOWED_EDITED % row["target_entity"]
    unsure = guard.get("off_failed") or guard.get("guard_note") == "lost"
    return (NOT_ALLOWED_CHECK if unsure else NOT_ALLOWED_RUNS) % row["target_entity"]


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
    heaters = _heaters(path) if state == "running" else None
    if heaters is not None:
        heaters["automations_known"] = _automations_known(health)
    problems = _problems(state, status, health, complete, shortened) + listed
    if state == "running":
        problems += [{"level": "warning", "text": _not_allowed_line(row)} for row in proposals
                     if row.get("target_kind") == "heater" and row.get("status") in GUARDED
                     and row.get("heater_allowed") is False]
    return {"service": dict(status, state=state, health=health), "proposals": proposals, "complete": complete,
            "history_truncated": shortened, "heaters": heaters, "problems": problems, "now": time.time()}


# -- requests from the page ------------------------------------------------------------
def _refused(status, message, reason=None, **extra):
    body = dict(extra, error=message)
    if reason:
        body["reason"] = reason
    return status, body


def _ask(path, op, args, timeout, says_itself=SAYS_ITSELF):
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
    if code in says_itself and isinstance(said, str) and 0 < len(said) <= 300:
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


def heater_candidates(path):
    result, refusal = _ask(path, "heaters", {"candidates": True}, READ_TIMEOUT, HEATER_SAYS_ITSELF)
    if refusal:
        return refusal
    value = _heater_list(result)
    offered = result.get("candidates") if isinstance(result, dict) else None
    if value is None or not isinstance(offered, list):
        return _refused(*SOCKET_ERRORS["bad"])
    rows = [row for row in (_switch_row(item, CANDIDATE_KEYS) for item in offered) if row]
    return 200, dict({key: value[key] for key in ("statements", "statement_sha256", "notice", "list")},
                     ok=True, candidates=rows, truncated=result.get("candidates_truncated") is True)


def _change_heaters(path, op, args, unknown):
    """_ask, except that anything short of an answer, once the request may have gone, leaves the result unknown."""
    try:
        answer = call(path, op, args, CHANGE_TIMEOUT)
    except Unreachable as error:
        if error.kind == "stopped":  # it never left
            status, message = SOCKET_ERRORS["stopped"]
            return None, _refused(status, message, "stopped")
        return None, _refused(504 if error.kind == "timeout" else 502, unknown, "unknown")
    if answer["ok"]:
        return answer.get("result"), None
    code = answer.get("code")
    status, message = ERRORS.get(code, (502, "The write service could not do that. Check the status below."))
    said = answer.get("message")
    if code in HEATER_SAYS_ITSELF and isinstance(said, str) and 0 < len(said) <= 300:
        message = said
    return None, _refused(status, message, code if code in ERRORS else "failed")


def allow_heater(payload, path, confirm_passphrase):
    """The caller has checked that this connection may allow.  The passphrase goes no further than here."""
    keys = ("entity_id", "name", "statement_sha256", "attested", "confirmation", "passphrase")
    if not _keys(payload, keys) or not isinstance(payload["entity_id"], str) \
            or not SWITCH.fullmatch(payload["entity_id"]) or not isinstance(payload["name"], str) \
            or not 0 < len(payload["name"]) <= MAX_NAME or not isinstance(payload["statement_sha256"], str) \
            or not SHA.fullmatch(payload["statement_sha256"]) or payload["confirmation"] != "ALLOW":
        return _refused(400, "That was not complete. " + RELOAD)
    if payload["attested"] is not True:
        return _refused(400, "Tick all three statements first.")
    if not confirm_passphrase("Set a Control Panel passphrase in Settings, under Signed-in devices, before "
                              "allowing a heater."):
        return None
    args = {key: payload[key] for key in ("entity_id", "name", "statement_sha256", "attested")}
    result, refusal = _change_heaters(path, "allow_heater", args, ALLOW_UNKNOWN)
    if refusal:
        status, body = refusal
        if body["error"] == MAYBE_SAVED or body.get("reason") == "unknown":
            body["maybe_allowed"] = True
        return status, body
    row = _switch_row(result, ALLOWED_KEYS)
    if row is None:
        return _refused(502, ALLOW_UNKNOWN, "unknown", maybe_allowed=True)
    return 200, {"ok": True, "heater": row, "message": ALLOWED_NOW % row["name"]}


def disallow_heater(payload, path):
    """No passphrase: stopping is the safe direction."""
    if not _keys(payload, ("entity_id", "confirmation")) or not isinstance(payload["entity_id"], str) \
            or not SWITCH.fullmatch(payload["entity_id"]) or payload["confirmation"] != "STOP":
        return _refused(400, "Confirm that you want to stop allowing that heater.")
    entity_id = payload["entity_id"]
    result, refusal = _change_heaters(path, "disallow_heater", {"entity_id": entity_id}, STOP_UNKNOWN)
    if refusal:
        return refusal
    if not isinstance(result, dict) or result.get("outcome") not in STOPPED:
        return _refused(502, STOP_UNKNOWN, "unknown")
    outcome, saved, row = result["outcome"], result.get("saved") is True, record(result.get("record"))
    name = _NAMES.get(entity_id) or (row or {}).get("target_name") or entity_id
    message, state = STOPPED[outcome] % name, None
    if not saved:  # read after the change, never before it
        state = (_heaters(path) or {}).get("list")
        if state != "error":  # an unreadable list allows nothing, after a restart too
            message = NOT_SAVED % name if outcome == "none" else message + " " + NOT_SAVED % name
    return 200, {"ok": True, "entity_id": entity_id, "name": name, "outcome": outcome, "saved": saved,
                 "list": state, "record": row, "message": message}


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
