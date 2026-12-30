"""The "Finish setup" checklist on the Control Panel Home tab. Status only: it reports, it does not set anything up.

Each step reports ``done``, ``todo``, ``unknown`` (could not be checked) or ``checking`` (a slow check is still running)
and, unless it is done, exactly one action: a link to the panel tab that handles it, or a short instruction (with a
copyable command where the terminal is still the only way). Nothing here creates an account, approves a request or
starts a service, and the response carries only fixed words, never a token, passphrase, address or raw command output.
``vesselstackctl claim`` reports and creates nothing, but it is not strictly read-only: when the saved
VESSELSTACK_DISABLED_COMPONENTS still lists the retired ``heimdall`` it tidies that line in vesselstack.env while loading
its settings. The panel therefore does not run it in that case and reports the step as "Couldn't check".

Every check is injected, so tests use stubs. Every check is wrapped: one that raises, hangs or is missing
yields ``unknown`` for its step and never an error for the request. The two slow checks (the owner-account probe and
the Signal K probe) run together in one background job under a short deadline. A request returns at once with the fast
steps (passphrase, backup) and shows the slow ones as ``checking`` until that job settles; the page asks again. The job's
result is reused for a few seconds and only one job runs at a time, so repeated Home visits cannot pile up processes.

Only a real To do or a transient failure may keep the card open. A step that cannot be checked by design (Signal K run
separately, no readings yet) is worded as such or left out, and an expired result is answered from the old result while a
refresh runs, so a boat that is fully set up does not see the card come back on every visit.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

DONE, TODO, UNKNOWN, CHECKING, NOT_APPLICABLE = "done", "todo", "unknown", "checking", "na"
CLAIM_TIMEOUT = 15.0       # seconds one `vesselstackctl claim` may run (it asks each service once, 5 s at most per request)
SLOW_DEADLINE = 16.0       # seconds the background job waits for the slow checks
GRACE_SECONDS = 0.8        # a request waits this long for the job before answering "checking"
CACHE_SECONDS = 20.0       # a slow result is reused this long
CLAIM_COMMAND = ["claim"]  # reports only, never creates an account; takes no lifecycle lock (see the note above about heimdall)
TOKEN_REQUEST_COMMAND = "sudo vesselstackctl signalk-token request"

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "value": None, "running": False, "generation": 0, "done": threading.Event()}


def _link(tab: str, label: str, anchor: str = "") -> dict[str, str]:
    return {"kind": "link", "tab": tab, "label": label, **({"anchor": anchor} if anchor else {})}


def _instruction(text: str, command: str = "") -> dict[str, str]:
    return {"kind": "instruction", "text": text, **({"command": command} if command else {})}


def _step(step_id: str, label: str, state: str, detail: str, action: dict[str, str] | None) -> dict[str, Any]:
    return {"id": step_id, "label": label, "state": state, "detail": detail, "action": None if state == DONE else action}


def run_claim(ctl: Path, env: dict[str, str], timeout: float = CLAIM_TIMEOUT) -> tuple[int, str]:
    """Run ``vesselstackctl claim`` (it reports and creates nothing) and return (exit code, its text). Never raises.

    Output goes to a temporary file, not a pipe, so a ``curl`` the script left behind cannot keep this call waiting; the
    whole process group is killed at the deadline. Exit 124 is a timeout, 127 a command that could not be started."""
    try:
        with tempfile.TemporaryFile() as sink:
            process = subprocess.Popen([str(ctl), *CLAIM_COMMAND], stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                                       env=env, start_new_session=True)
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                return 124, ""
            sink.seek(0)
            return code, sink.read(8192).decode("utf-8", "replace")
    except (OSError, ValueError):
        return 127, ""


_SERVICE_LINE = re.compile(r"^(Signal K|Home Assistant)\s+(claimed:|UNCLAIMED:|SECURITY OFF:|unknown:|not checked)", re.MULTILINE)


def classify_claim(code: int, output: str) -> dict[str, Any]:
    """Map ``vesselstackctl claim`` to ``{"state": ..., "names": [...], "skipped": [...]}``.

    ``names`` are the services it found claimed and ``skipped`` those it printed as "not checked" (a native Signal K server
    is run separately from VesselStack, so its owner account is outside what VesselStack manages). Done when the tool
    checked at least one service and printed ``claimed:`` for every service it checked, with exit code 0. A skipped service
    never holds the card open; when nothing at all was checked ("Nothing to claim", or only a skipped service) the answer is
    ``na`` and the step is left out. UNCLAIMED or SECURITY OFF is To do; a timeout, a missing tool or output nobody
    recognises is unknown."""
    text = str(output or "")
    found = _SERVICE_LINE.findall(text)
    skipped = [name for name, word in found if word == "not checked"]
    checked = [(name, word) for name, word in found if word != "not checked"]
    claimed = [name for name, word in checked if word == "claimed:"]
    if code == 1 and ("UNCLAIMED" in text or "SECURITY OFF" in text):
        return {"state": TODO, "names": claimed, "skipped": skipped}
    if code == 0 and not found and "Nothing to claim" in text:
        return {"state": NOT_APPLICABLE, "names": [], "skipped": []}
    if code == 0 and found and not checked:
        return {"state": NOT_APPLICABLE, "names": [], "skipped": skipped}
    if code == 0 and checked and len(claimed) == len(checked):
        return {"state": DONE, "names": claimed, "skipped": skipped}
    return {"state": UNKNOWN, "names": claimed, "skipped": skipped}


PROBE_BUDGET = 8.0  # seconds after which no further optional Signal K request is started (each one is bounded by the reader's own deadline)


def probe_signalk(settings: dict[str, str], read_feed: Callable[..., Any], configured_url: Callable[[str], Any],
                  battery_path: str, body_limit: int, auth_error: type, pending: Callable[[], bool],
                  reading_paths: tuple[tuple[str, bool], ...] = (), clock: Callable[[], float] = time.monotonic,
                  budget: float = PROBE_BUDGET) -> str:
    """Local-only, read-only Signal K requests with no position and no vessel identity.

    The first is the battery branch. Only when Signal K answers it with nothing, the ``(path, is_leaf)`` pairs in ``reading_paths``
    (narrow engine, wind, depth and boat-speed paths the Equipment page already reads) are asked in turn, within ``budget``
    seconds, until one has a value. Returns ok (battery data), ok_other (no battery data, another reading), ok_empty (it
    answered, no reading seen), needs_token, rejected, pending, unconfigured or unknown. The saved token is sent only to
    the configured local Signal K address, exactly as the Equipment page does, and never leaves this function."""
    url = settings.get("SIGNALK_URL", "")
    if not url:
        return "unconfigured"
    token = settings.get("SIGNALK_READ_TOKEN", "")
    started = clock()
    try:
        endpoint = configured_url(url)
        document = read_feed(endpoint, battery_path, token, dict, body_limit, empty_when_missing=True)
        if document:
            return "ok"
        for path, is_leaf in reading_paths:
            if clock() - started >= budget:
                break
            try:
                node = read_feed(endpoint, path, token, dict, body_limit, empty_when_missing=True)
            except Exception:  # Signal K answered the battery request, so this is "no reading seen", not a failed check
                break
            if isinstance(node, dict) and (node.get("value") is not None if is_leaf else bool(node)):
                return "ok_other"
        return "ok_empty"
    except auth_error:
        if token:
            return "rejected"
        return "pending" if pending() else "needs_token"
    except Exception:
        return "unknown"


def slow_checks(claim: Callable[[], Any], signalk: Callable[[], str], deadline: float = SLOW_DEADLINE) -> dict[str, Any]:
    """Run the two slow checks together; a check that fails or misses the deadline is unknown."""
    result: dict[str, Any] = {"claim": {"state": UNKNOWN, "names": [], "skipped": []}, "signalk": "unknown"}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="first-run")
    try:
        futures = {"claim": pool.submit(claim), "signalk": pool.submit(signalk)}
        concurrent.futures.wait(list(futures.values()), timeout=deadline)
        for name, future in futures.items():
            if future.done() and not future.cancelled() and future.exception() is None:
                result[name] = future.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return result


def _claim_result(value: Any) -> dict[str, Any]:
    services = {"Signal K", "Home Assistant"}
    if isinstance(value, dict) and value.get("state") in {DONE, TODO, UNKNOWN, NOT_APPLICABLE}:
        return {"state": value["state"], "names": [name for name in value.get("names", []) if name in services],
                "skipped": [name for name in value.get("skipped", []) if name in services]}
    if value in {DONE, TODO, UNKNOWN, NOT_APPLICABLE}:
        return {"state": value, "names": [], "skipped": []}
    return {"state": UNKNOWN, "names": [], "skipped": []}


def _start_job(claim: Callable[[], Any], signalk: Callable[[], str], now: Callable[[], float]) -> None:
    """Start the one background job (the caller holds the lock and has checked that none is running)."""
    generation = _cache["generation"]
    done = threading.Event()
    _cache.update(running=True, done=done)

    def work() -> None:
        try:
            value = slow_checks(claim, signalk)
        except BaseException:
            value = {"claim": {"state": UNKNOWN, "names": [], "skipped": []}, "signalk": "unknown"}
        with _cache_lock:
            if _cache["generation"] == generation:
                _cache.update(at=now(), value=value, running=False)
            done.set()

    threading.Thread(target=work, name="first-run-job", daemon=True).start()


def _slow_result(claim: Callable[[], Any], signalk: Callable[[], str], now: Callable[[], float], wait: float) -> tuple[dict[str, Any] | None, bool]:
    """(result, refreshing). A fresh result is returned as it is. A settled but expired one starts the refresh and is
    returned at once, marked as refreshing, so a finished setup stays finished. Only a first-ever read (nothing settled
    yet) waits up to ``wait`` seconds and, if the job is still running, returns (None, True)."""
    with _cache_lock:
        value = _cache["value"]
        if value is not None and now() - _cache["at"] < CACHE_SECONDS:
            return value, False
        if not _cache["running"]:
            _start_job(claim, signalk, now)
        done = _cache["done"]
        if value is not None:
            return value, True
    done.wait(wait)
    with _cache_lock:
        if _cache["value"] is not None and now() - _cache["at"] < CACHE_SECONDS:
            return _cache["value"], False
    return None, True


def lists_retired_component(raw: str) -> bool:
    """Whether VESSELSTACK_DISABLED_COMPONENTS still names ``heimdall``, parsed as ``vesselstackctl`` does: split on commas
    only, and spaces inside an item are removed (so "hei mdall" is the same entry)."""
    return any(re.sub(r"\s+", "", item) == "heimdall" for item in str(raw or "").split(","))


def forget_cache() -> None:
    with _cache_lock:
        _cache.update(at=0.0, value=None, running=False, generation=_cache["generation"] + 1, done=threading.Event())


def pending_request_path(system_root: str | None) -> Path:
    """Where Signal K access requests wait. An unset or empty system root is "/", never the working directory."""
    return Path(system_root or "/") / "var/lib/vesselstack/signalk-token/pending.json"


def pending_request_exists(system_root: str | None) -> bool:
    try:
        return pending_request_path(system_root).is_file()
    except OSError:
        return False


def build(*, passphrase_set: Callable[[], bool], backup: Callable[[], dict[str, Any]], claim: Callable[[], Any],
          signalk: Callable[[], str], now: Callable[[], float] = time.monotonic, wait: float = GRACE_SECONDS,
          easy: bool = False) -> dict[str, Any]:
    """The checklist. ``claim`` returns a claim result (see ``classify_claim``) and ``signalk`` a probe word.

    The fast steps are checked in this request. The slow ones come from the background job and are ``checking`` until
    it has settled; ``checking`` in the response says whether the page should ask again."""
    def guarded(check: Callable[[], Any], fallback: Any) -> Any:
        try:
            return check()
        except Exception:
            return fallback

    slow, refreshing = _slow_result(claim, signalk, now, wait)
    first_read = slow is None
    steps = []

    phrase = guarded(lambda: bool(passphrase_set()), None)
    title, done, todo, link = (
        ("Set a boat code", "Your boat code is set.",
         "Right now you sign in with a long token. A boat code is short and easy to type.", "Set a boat code in Settings") if easy else
        ("Set a Control Panel passphrase", "Your passphrase is set.",
         "Right now you sign in with a long token. A passphrase is easier to type and can be changed any time.", "Set a passphrase in Settings"))
    steps.append(_step(
        "passphrase", title,
        UNKNOWN if phrase is None else DONE if phrase else TODO,
        "Could not check the sign-in settings." if phrase is None else done if phrase else todo,
        _link("settings", link, "signin-card")))

    if first_read:
        steps.append(_step("accounts", "Create your Signal K and Home Assistant owner accounts", CHECKING, "Checking…", None))
    else:
        outcome = _claim_result(slow["claim"])
        accounts = outcome["state"]
        separate = (f" {' and '.join(outcome['skipped'])} {'is' if len(outcome['skipped']) == 1 else 'are'} run separately, so "
                    f"{'its' if len(outcome['skipped']) == 1 else 'their'} owner account was not checked.") if outcome["skipped"] else ""
        if accounts != NOT_APPLICABLE:  # nothing to check here (no managed Signal K or Home Assistant): the step is left out
            steps.append(_step(
                "accounts", "Create your Signal K and Home Assistant owner accounts", accounts,
                (f"Owner account found for {' and '.join(outcome['names'])}." if accounts == DONE and outcome["names"]
                 else "At least one has no owner account yet. The first person to open it becomes the owner, so do this from a device you trust." if accounts == TODO
                 else "Could not check. Open Signal K and Home Assistant once to confirm each has an owner account.") + separate,
                _link("apps", "Open Apps, then Signal K and Home Assistant")))

    sk = "checking" if first_read else slow["signalk"]
    if sk == "checking":
        token_state, token_detail, token_action = CHECKING, "Checking…", None
    elif sk in {"ok", "ok_other", "ok_empty"}:
        token_state, token_detail, token_action = DONE, "Signal K lets VesselStack read your boat data.", None
        if sk == "ok_empty":
            token_detail += " No readings were seen yet. Open Boat data to check. This is not an installation failure: if you have no instruments yet, return when a source is ready; otherwise check the source."
    elif sk == "pending":
        token_state, token_detail = TODO, "VesselStack asked for read access and is waiting for you to approve it."
        token_action = _instruction("In Signal K, open Security, then Access Requests. Approve \"VesselStack read access\", choose Read Only and set the expiry to NEVER. A request lasts one hour.")
    elif sk in {"needs_token", "rejected"}:
        token_state = TODO
        token_detail = "Signal K does not accept the saved access any more." if sk == "rejected" else "Signal K needs your approval before VesselStack can read your boat data."
        token_action = _instruction("This step still needs a terminal on the boat computer. Run this to ask Signal K for read access, then approve it in Signal K under Security, Access Requests.", TOKEN_REQUEST_COMMAND)
    elif sk == "unconfigured":
        token_state, token_detail = UNKNOWN, "No Signal K address is set, so VesselStack cannot check this."
        token_action = _link("settings", "Choose the Signal K address in Settings")
    else:
        token_state, token_detail = UNKNOWN, "Could not reach Signal K to check. It may still be starting."
        token_action = _instruction("Wait a minute and reload. If this stays, open Repair and choose Check setup.")
    steps.append(_step("signalk", "Approve VesselStack's read access in Signal K", token_state, token_detail, token_action))

    status = guarded(backup, None)
    if not isinstance(status, dict):
        status = {}
    if status.get("last_backup_at"):
        backup_state, backup_detail = DONE, "You have a backup."
    elif status.get("state") == "none":
        backup_state, backup_detail = TODO, "No backup has been made yet. A backup lets you recover after a failed update or a damaged card."
    else:
        backup_state = UNKNOWN
        backup_detail = str(status.get("message") or "Could not check the backup folder.")[:200]
    steps.append(_step("backup", "Make your first backup", backup_state, backup_detail, _link("backups", "Open Backup & recovery")))

    # Decided from the narrow Signal K requests above (no position, no identity): the step claims only what was checked.
    if sk == "checking":
        steps.append(_step("reading", "Receive your first genuine boat reading", CHECKING, "Installation status is separate from live data. Checking for a source reading…", _link("setup", "Open Boat data")))
    elif sk == "ok":
        steps.append(_step("reading", "Receive your first genuine boat reading", DONE, "Signal K is sharing battery data with VesselStack. Compare its value, source and time with your instrument.", None))
    elif sk == "ok_other":
        steps.append(_step("reading", "Receive your first genuine boat reading", DONE,
                           "Signal K is sharing at least one reading (engine, wind, depth or boat speed) with VesselStack. Compare its value, source and time with your instrument.", None))
    elif sk != "ok_empty":  # ok_empty: nothing to claim yet, and no way to tell if there is anything to wait for, so no step
        steps.append(_step("reading", "Receive your first genuine boat reading", UNKNOWN,
                           "No live reading was verified. If you have no instruments yet, this is expected; return to Boat data when a source is powered. Otherwise finish the steps above and look again.", _link("setup", "Open Boat data")))

    return {"steps": steps, "remaining": sum(1 for item in steps if item["state"] != DONE), "checking": refreshing,
            "complete": all(item["state"] == DONE for item in steps)}
