"""submit, approve, reject, undo, reset_limit, reconcile and cleanup (plan 3.3, 3.4 and 3.7).

Every public method raises only ServiceError, with a protocol code and a sentence written here.  A row
lock keeps one row's approval, removal and guard step apart; it never covers another row.  A heater row
stops being guarded only when its switch reads off and Home Assistant answers 404 for its automation.
"""
from __future__ import annotations

import functools
import hmac
import logging
import re
import threading
import time
from contextlib import contextmanager

import aw_canonical
import aw_card
import aw_ha
import aw_store
import aw_template

LOG = logging.getLogger("vesselstack.agent_write")
APPLY_WAIT = 30      # Home Assistant must load the automation within this
APPLY_GRACE = 30     # an approved row nobody is applying is given this long to show up
OFF_WAIT = 30        # a heater must confirm off within this, or its automation stays
# Overall time for one request.  Every Home Assistant call, wait and sleep inside it is cut to what is left.
SUBMIT_BUDGET = 8
CHANGE_BUDGET = 40   # approve and undo
OTHER_BUDGET = 5
POST_RESERVE = 15    # approve posts only with this much left: the 10 s call and some polling
WRITE_MARGIN = 2     # with less than this left, approve stops polling and leaves the row approved
# A save whose answer was lost can still be completed by Home Assistant.  A cleaning row becomes failed only
# after 404 on every look for this long, and a look missing for QUIET_GAP starts the window again.
QUIET_FOR = 120
QUIET_GAP = 90
REMOVE_RESERVE = 5   # kept back from the wait for off, for the delete and its check
STORE_RESERVE = 1    # kept back from submit's scan, to save the proposal
RECONCILE_BUDGET = 15  # one reconcile pass
RECONCILE_ROW = 5      # and one row of it
STALE = aw_template.STALE
MIN_VERSION = (2024, 10)
MAX_OTHER_CONFIGS = 100
ON_OFF = ("on", "off")
MISFILED_EDITED = ("A VesselStack rule on a temperature sensor was not filed as a heater and was then changed. "
                   "VesselStack keeps switching it off. Delete the automation. Switch: %s")
AT_THE_BREAKER = "The heater did not confirm off. Switch it off at the breaker."
MISFILED_STUCK = ("A VesselStack rule on a temperature sensor is being removed, but its switch does not read off. "
                  "Switch it off at the breaker. Switch: %s")
REPEAT = 900  # an alarm that still holds is said again this often, under the same notification id
NOT_LOADED = "Home Assistant saved it but did not load it. Check that configuration.yaml includes automations.yaml."
EDITED = ("That automation was changed in Home Assistant, so VesselStack left it alone. Delete it in Home "
          "Assistant, then undo it here again.")
STILL_THERE = "Home Assistant has not confirmed the removal. VesselStack keeps trying."
NOT_READ_OFF = ("The run limit was not reset: the switch %s does not read off, or could not be read. Check the "
                "heater, or switch it off at the breaker. Try again when the switch reads off.")
TOO_SLOW = "Home Assistant is too slow just now. Nothing was changed. Check the status, then try again."


class ServiceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _guarded(function):
    """Turn every expected failure into ServiceError."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (aw_store.Refused, aw_template.Refused, aw_ha.HAError) as error:
            raise ServiceError(error.code, str(error)) from None
        except aw_store.StoreError:
            LOG.error("the proposal store cannot be used")
            raise ServiceError("precondition", "The proposal store cannot be used. Check heaters by hand.") from None
    return wrapper


def _budgeted(seconds):
    """Give one request an overall time, kept per thread and passed to the Home Assistant client."""
    def decorate(function):
        @functools.wraps(function)
        def wrapper(self, *args, **kwargs):
            end = self.monotonic() + seconds

            def left():
                return max(0.0, end - self.monotonic())

            previous = getattr(self._local, "left", None)
            self._local.left = left
            try:
                if self.ha is None:
                    return function(self, *args, **kwargs)
                with self.ha.limit(left):
                    return function(self, *args, **kwargs)
            finally:
                self._local.left = previous
        return wrapper
    return decorate


def _restored(row):
    return row["status"] == "applied" and row["result"] == "restored"


def public(row):
    """What the socket may return: no snapshot, peer UID or raw payload."""
    value = {name: row[name] for name in (
        "id", "status", "created_at", "expires_at", "revision", "result", "target_entity", "automation_id",
        "automation_entity_id", "applied_at", "undone_at", "card", "payload_sha256", "card_sha256")}
    value["name"] = row["payload"]["name"]
    value["target_kind"] = row["payload"]["target_kind"]
    value["source"] = row["origin"].get("label", "")
    seen = row["snapshot"] if isinstance(row["snapshot"], dict) else {}
    value["target_name"] = (seen.get("target") or {}).get("name", "")
    value["guard"] = {name: row[name] for name in ("latched_at", "on_seconds", "run_open", "off_failed",
                                                   "guard_note")}
    value["guard"]["restored"] = row["latched_at"] is not None and (row["restored_latch"]
                                                                   or row["guard_note"] == "restored")
    return value


def _version(text):
    found = re.match(r"(\d+)\.(\d+)", text)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def _by_id(states):
    return {state["entity_id"]: state for state in states}


def automation_state(states, automation_id):
    """The automation entity carrying this config id, or None.  Looked up every time: it can be renamed."""
    for state in states:
        if state["entity_id"].startswith("automation.") and state.get("attributes", {}).get("id") == automation_id:
            return state
    return None


def is_heater(row):
    return row["payload"].get("target_kind") == "heater"


def _removed_as_misfiled(row):
    """A temperature rule filed as "other" that is being removed for it. Its switch is held to the heater rule."""
    return row["status"] == "undoing" and row["result"] == "needs_heater"


class Service:
    def __init__(self, store, ha, limited_loads=False, clock=time.time, monotonic=time.monotonic,
                 sleep=time.sleep):
        self.store = store
        self.ha = ha
        self.limited_loads = limited_loads is True or limited_loads == "on"
        self.clock, self.monotonic, self.sleep = clock, monotonic, sleep
        self.stopping = threading.Event()
        self.guard = None  # set by aw_guard.Guard
        self._told_stuck = {}  # row id: when the owner was last told that its switch does not read off
        self._take_back = set()  # notification ids still to dismiss
        self._locks = {}
        self._locks_lock = threading.Lock()
        self._local = threading.local()
        self._approved_seen = {}
        self._undoing_seen = {}
        self._told_edited = set()
        self._quiet = {}       # cleaning row: (404 since, last look)
        self._answered = set()  # rows whose save Home Assistant answered, so none is still in flight

    def _left(self):
        """Seconds left of this thread's request, or infinity outside one."""
        left = getattr(self._local, "left", None)
        return left() if left else float("inf")

    # -- locks ------------------------------------------------------------------
    def row_lock(self, ident):
        with self._locks_lock:
            return self._locks.setdefault(ident, threading.Lock())

    @contextmanager
    def _row(self, ident):
        """The row, with its lock held."""
        if self.stopping.is_set():
            raise ServiceError("busy", "The write service is stopping.")
        lock = self.row_lock(str(ident))
        if not lock.acquire(timeout=max(0.0, min(10, self._left()))):
            raise ServiceError("busy", "That proposal is being worked on. Try again shortly.")
        try:
            row = self.store.get(str(ident))
            if row is None:
                raise ServiceError("not_found", "There is no such proposal.")
            yield row
        finally:
            lock.release()

    # -- reads ------------------------------------------------------------------
    @_guarded
    @_budgeted(OTHER_BUDGET)
    def get(self, ident):
        row = self.store.get(str(ident))
        if row is None:
            raise ServiceError("not_found", "There is no such proposal.")
        return public(row)

    @_guarded
    @_budgeted(OTHER_BUDGET)
    def list(self, status=None, limit=50):
        return [public(row) for row in self.store.list(status, limit)]

    @_budgeted(OTHER_BUDGET)
    def health(self):
        if not self.ha.rejected:
            try:
                self.ha.version(timeout=3)
            except aw_ha.HAError:
                pass
        value = {"token": "rejected" if self.ha.rejected else "ok",
                 "ha": "ok" if self.ha.reachable else "unreachable",
                 "limited_loads": "on" if self.limited_loads else "off"}
        if self.guard is not None:
            value["guard"] = self.guard.health()
        return value

    # -- submit -------------------------------------------------------------------
    def _other_automations(self, states, target):
        """(names of other automations whose config mentions the switch, whether some were not read)."""
        wanted = re.compile(r"(?<![a-z0-9_])%s(?![a-z0-9_])" % re.escape(target))
        found, read = [], 0
        end = self.monotonic() + max(0.0, self._left() - STORE_RESERVE)
        with self.ha.limit(lambda: max(0.0, end - self.monotonic())):
            for state in states:
                ident = state.get("attributes", {}).get("id")
                if not state["entity_id"].startswith("automation.") or not isinstance(ident, str) \
                        or not aw_ha.EXISTING_ID.fullmatch(ident):
                    continue
                if read >= MAX_OTHER_CONFIGS:
                    return found, True
                read += 1
                try:
                    config = self.ha.get_config(ident)
                except aw_ha.HAError as error:
                    if error.code == "token_rejected":
                        raise
                    return found, True
                if config is not None and wanted.search(aw_canonical.canonical(config).decode("utf-8")):
                    found.append(state["attributes"].get("friendly_name") or state["entity_id"])
        return found, False

    def _card(self, payload, states, origin):
        by_id = _by_id(states)
        others, unchecked = self._other_automations(states, payload["target_entity"])
        return (aw_card.build(payload, by_id, self.clock(), origin, others, unchecked),
                aw_card.snapshot(payload, by_id))

    @_guarded
    @_budgeted(SUBMIT_BUDGET)
    def submit(self, kind, payload, origin, submitter_uid):
        if kind != "threshold_switch":
            raise ServiceError("bad_request", "That kind of proposal is not supported.")
        payload = aw_template.validate_payload(payload)
        given = origin if isinstance(origin, dict) else {}
        label, unstated = given.get("label"), given.get("unstated")
        unstated = list(unstated) if isinstance(unstated, list) else []
        unstated += self.store.pending_unstated(aw_canonical.sha(payload))
        origin = {"label": aw_template.clean(label) if isinstance(label, str) else "",
                  "unstated": [name for name in aw_card.FIELDS if name in unstated]}
        states = self.ha.get_states()
        aw_template.check_entities(payload, _by_id(states))
        card, snapshot = self._card(payload, states, origin)
        row = self.store.add_pending(payload, card, snapshot, origin, submitter_uid)
        return {name: row[name] for name in ("id", "status", "expires_at", "card", "payload_sha256",
                                             "card_sha256")}

    # -- approve ------------------------------------------------------------------
    @staticmethod
    def _still_pending(row):
        if row["status"] == "expired":
            raise ServiceError("expired", "That proposal has expired. Ask for it again.")
        if row["status"] != "pending":
            raise ServiceError("changed", "That proposal is no longer waiting.")

    def _preconditions(self, row):
        """Step 4: the live checks.  Returns the states."""
        payload, automation_id = row["payload"], row["automation_id"]
        self.ha.require_admin()
        if _version(self.ha.version()) < MIN_VERSION:
            raise ServiceError("ha_too_old", "Home Assistant 2024.10 or newer is needed.")
        states = self.ha.get_states()
        by_id = _by_id(states)
        target = by_id.get(payload["target_entity"])
        if target is not None:
            aw_template.check_target(payload, target)
        if payload["sensor_entity"] not in by_id or target is None:
            raise ServiceError("precondition", "The sensor or the switch is gone from Home Assistant.")
        if self.ha.get_config(automation_id) is not None or automation_state(states, automation_id):
            raise ServiceError("precondition", "Home Assistant already has an automation with that id.")
        return states

    @_guarded
    @_budgeted(CHANGE_BUDGET)
    def approve(self, ident, payload_sha256, card_sha256, attested, peer_uid=None):
        with self._row(ident) as row:
            self._still_pending(row)
            for given, stored in ((payload_sha256, row["payload_sha256"]), (card_sha256, row["card_sha256"])):
                if not isinstance(given, str) or not hmac.compare_digest(given.encode("utf-8"), stored.encode()):
                    raise ServiceError("hash_mismatch", "That is not the proposal you were shown. Reload it.")
            if attested is not True:
                raise ServiceError("not_attested", "Tick the statement about this switch first.")
            payload = row["payload"]
            if is_heater(row) and not self.limited_loads:
                raise ServiceError("limited_loads_off", "Heater automations are not turned on yet on this boat.")
            if is_heater(row) and getattr(self.guard, "dead", False):
                raise ServiceError("precondition", "The heater guard has stopped. Restart the write service.")
            states = self._preconditions(row)
            by_id = _by_id(states)
            if aw_card.snapshot(payload, by_id) != row["snapshot"]:
                card, snapshot = self._card(payload, states, row["origin"])
                self.store.rerender(row["id"], row["revision"], card, snapshot)
                raise ServiceError("changed", "Something changed since this was proposed. Read it again.")
            aw_template.check_entities(payload, by_id)
            if by_id[payload["target_entity"]].get("state") not in ON_OFF:
                raise ServiceError("precondition", "The switch is not available now.")
            reading = self.ha.freshness(payload["sensor_entity"])
            if reading is None or aw_template.parse_number(reading[0]) is None or not reading[1] <= STALE:
                raise ServiceError("precondition", "The sensor has not reported in the last 30 minutes.")
            config = aw_template.automation(payload, row["automation_id"])
            expect = {name: row[name] for name in ("revision", "card_sha256", "payload_sha256")}
            if self.stopping.is_set():
                raise ServiceError("busy", "The write service is stopping.")
            if self._left() < POST_RESERVE:  # still pending, so asking again is safe
                raise ServiceError("ha_unreachable", TOO_SLOW)
            if not self.store.transition(row["id"], "pending", "approved", expect=expect, op="approve",
                                         peer_uid=peer_uid):
                self._still_pending(self.store.get(row["id"]))
                raise ServiceError("changed", "That proposal changed. Read it again.")
            self._write(row, config, expect)
            return public(self.store.get(row["id"]))

    def _loaded(self, automation_id):
        """(config sha, automation entity id) once Home Assistant has it loaded and on, else None."""
        config = self.ha.get_config(automation_id)
        if config is None:
            return None
        entity = automation_state(self.ha.get_states(), automation_id)
        if entity is None or entity.get("state") != "on":
            return None
        return aw_canonical.sha(config), entity["entity_id"]

    def _cut_short(self):
        return self.stopping.is_set() or self._left() < WRITE_MARGIN

    def _write(self, row, config, expect):
        """Steps 8 to 11.  A failure leaves the row in cleaning (or failed).  Running out of time, or
        stopping, leaves it approved: still guarded, and reconcile verifies or cleans it later."""
        automation_id = row["automation_id"]
        try:
            saved = self.ha.post_config(automation_id, config)
            self._answered.add(row["id"])
            if not saved:
                self._abandon(row, "rejected_by_ha", expect)
                raise ServiceError("precondition", "Home Assistant refused the automation.")
            end = self.monotonic() + APPLY_WAIT
            while True:
                loaded = self._loaded(automation_id)
                if loaded or self.monotonic() >= end:
                    break
                if self._cut_short():
                    return
                self.sleep(1)
        except aw_ha.HAError as error:
            if self._cut_short():
                return  # the outcome is unknown; deleting now could race the save
            self._abandon(row, "write_failed", expect)
            raise error
        if not loaded:
            self._abandon(row, "not_loaded", expect)
            raise ServiceError("not_loaded", NOT_LOADED)
        self.store.transition(row["id"], "approved", "applied", expect=expect, op="apply",
                              applied_config_sha256=loaded[0], automation_entity_id=loaded[1])

    def _abandon(self, row, result, expect):
        """approved to cleaning, then one cleanup step at once."""
        self.store.transition(row["id"], "approved", "cleaning", expect=expect, op="abandon", result=result)
        try:
            self._finish_removal(self.store.get(row["id"]), "failed")
        except aw_ha.HAError:
            pass  # reconcile keeps trying

    @_guarded
    @_budgeted(OTHER_BUDGET)
    def reject(self, ident, peer_uid=None):
        with self._row(ident) as row:
            if row["status"] != "pending" or not self.store.transition(
                    row["id"], "pending", "rejected", expect={"revision": row["revision"]}, op="reject",
                    peer_uid=peer_uid):
                raise ServiceError("changed", "That proposal is no longer waiting.")
            return public(self.store.get(row["id"]))

    # -- removal ------------------------------------------------------------------
    @staticmethod
    def _expect(row):
        return {name: row[name] for name in ("revision", "card_sha256", "payload_sha256")}

    def _finish_removal(self, row, final, peer_uid=None):
        """Delete and confirm, once.  Never switches anything.

        "done", or "waiting" (a late save could still arrive), "on" (the heater does not read off), "edited"
        or "present"; in all but "done" the row is not finished.
        """
        try:
            return self._finish(row, final, peer_uid)
        except aw_ha.HAError:
            self._quiet.pop(row["id"], None)  # a look that got no answer is not a 404
            raise

    def _settled(self, ident):
        """True once no save can still arrive: it was answered, or 404 has been seen for long enough."""
        if ident in self._answered:
            return True
        now = self.monotonic()
        since, last = self._quiet.get(ident, (now, now))
        if now - last > QUIET_GAP:
            since = now
        self._quiet[ident] = (since, now)
        return now - since >= QUIET_FOR

    def _finish(self, row, final, peer_uid):
        automation_id, target = row["automation_id"], row["target_entity"]
        must_read_off = is_heater(row) or _removed_as_misfiled(row)
        config = self.ha.get_config(automation_id)
        if config is not None:
            self._quiet.pop(row["id"], None)
            if row["status"] == "undoing" and aw_canonical.sha(config) != row["applied_config_sha256"]:
                return "edited"
            if must_read_off and self.ha.get_state(target) != "off":
                return "on"  # an automation is never deleted unless its heater reads off
            self.ha.delete_config(automation_id)
            if self.ha.get_config(automation_id) is not None:
                return "present"
        if must_read_off and self.ha.get_state(target) != "off":
            return "on"
        if final == "failed" and not self._settled(row["id"]):
            return "waiting"
        self._quiet.pop(row["id"], None)
        result = {"result": row["result"] or "removed"} if final == "failed" else {}
        self.store.transition(row["id"], row["status"], final, expect=self._expect(row), op="remove",
                              peer_uid=peer_uid, **result)
        return "done"

    def confirm_off(self, target, budget=OFF_WAIT):
        """Turn off and wait until the switch reads exactly off."""
        end = self.monotonic() + budget
        attempt = 0
        while True:
            try:
                if attempt % 5 == 0:
                    self.ha.turn_off(target, timeout=5)
                if self.ha.get_state(target, timeout=5) == "off":
                    return True
            except aw_ha.HAError:
                pass
            if self.monotonic() >= end or self.stopping.is_set():
                return False
            attempt += 1
            self.sleep(1)

    def _permit_zero(self, row):
        try:
            self.ha.post_permit(row["automation_id"], 0, 0, timeout=5)
        except aw_ha.HAError:
            pass  # the permit expires by itself

    def _keep_applied(self, row, result):
        """undoing back to applied: the automation is still there and stays guarded."""
        if result == "off_unconfirmed" and is_heater(row):
            self.store.guard_update(row["id"], off_failed=True, off_fails=3)
        self.store.transition(row["id"], "undoing", "applied", expect=self._expect(row), op="undo_stopped",
                              result=result)
        self._undoing_seen.pop(row["id"], None)

    def _record(self, ident, target_state):
        return {"record": public(self.store.get(ident)), "target_state": target_state}

    def _remove_heater(self, row, peer_uid):
        """Undo, disable and uninstall for a heater row whose config may exist."""
        automation_id, target = row["automation_id"], row["target_entity"]
        config = self.ha.get_config(automation_id)
        if row["status"] in ("applied", "undoing"):
            if config is not None and aw_canonical.sha(config) != row["applied_config_sha256"]:
                if row["status"] == "undoing":
                    self._keep_applied(row, "edited")
                raise ServiceError("edited", EDITED)
            if row["status"] == "applied":
                self.store.transition(row["id"], "applied", "undoing", expect=self._expect(row), op="undo",
                                      peer_uid=peer_uid, result="")
        elif row["status"] == "approved":
            self.store.transition(row["id"], "approved", "cleaning", expect=self._expect(row), op="undo",
                                  peer_uid=peer_uid, result="removed")
        row = self.store.get(row["id"])
        self._permit_zero(row)  # committed first, so the guard cannot post a permit again
        final = "undone" if row["status"] == "undoing" else "failed"
        outcome = "on"
        wait = max(0.0, min(OFF_WAIT, self._left() - REMOVE_RESERVE))
        if self.confirm_off(target, wait):
            try:
                outcome = self._finish_removal(row, final, peer_uid)
            except aw_ha.HAError:
                outcome = "present"
        # A wait cut short says nothing about the heater: the row stays undoing, so the guard keeps
        # turning it off and reconcile finishes.
        cut = outcome == "on" and (wait < OFF_WAIT or self._cut_short())
        if outcome in ("done", "waiting"):  # a waiting row stays cleaning until reconcile finishes it
            return self._record(row["id"], "off")
        try:
            still_there = self.ha.get_config(automation_id) is not None
        except aw_ha.HAError:
            still_there = True
        if row["status"] == "undoing" and still_there and outcome != "present" and not cut:  # else it retries
            self._keep_applied(row, "edited" if outcome == "edited" else "off_unconfirmed")
        if outcome == "edited":
            raise ServiceError("edited", EDITED)
        if outcome == "on":
            raise ServiceError("off_unconfirmed", AT_THE_BREAKER)
        raise ServiceError("ha_unreachable", STILL_THERE)

    def _remove_other(self, row, turn_target_off, peer_uid):
        automation_id, target = row["automation_id"], row["target_entity"]
        config = self.ha.get_config(automation_id)
        if row["status"] in ("applied", "undoing"):
            if config is not None and aw_canonical.sha(config) != row["applied_config_sha256"]:
                if row["status"] == "undoing":
                    self._keep_applied(row, "edited")
                raise ServiceError("edited", EDITED)
            if row["status"] == "applied":
                self.store.transition(row["id"], "applied", "undoing", expect=self._expect(row), op="undo",
                                      peer_uid=peer_uid, result="")
        elif row["status"] == "approved":
            self.store.transition(row["id"], "approved", "cleaning", expect=self._expect(row), op="undo",
                                  peer_uid=peer_uid, result="removed")
        row = self.store.get(row["id"])
        outcome = self._finish_removal(row, "undone" if row["status"] == "undoing" else "failed", peer_uid)
        if outcome == "edited":
            self._keep_applied(row, "edited")
            raise ServiceError("edited", EDITED)
        if outcome not in ("done", "waiting"):
            raise ServiceError("ha_unreachable", STILL_THERE)
        try:
            if turn_target_off:
                self.ha.turn_off(target)
            end = self.monotonic() + (5 if turn_target_off else 0)
            state = self.ha.get_state(target)
            while turn_target_off and state != "off" and self.monotonic() < end:
                self.sleep(1)
                state = self.ha.get_state(target)
        except aw_ha.HAError:
            state = None
        return self._record(row["id"], state if state in ON_OFF else "unknown")

    def _remove_misfiled(self, row):
        """Remove, pressed while the removal above is still waiting for the switch."""
        self.confirm_off(row["target_entity"], max(0.0, min(OFF_WAIT, self._left() - REMOVE_RESERVE)))
        self.reconcile_step(row)
        fresh = self.store.get(row["id"])
        if fresh["status"] not in aw_store.GUARDED:
            return self._record(row["id"], "off")
        if fresh["result"] == "needs_heater_edited":
            raise ServiceError("edited", EDITED)
        if fresh["off_failed"]:
            raise ServiceError("off_unconfirmed", AT_THE_BREAKER)
        raise ServiceError("ha_unreachable", STILL_THERE)

    @_guarded
    @_budgeted(CHANGE_BUDGET)
    def undo(self, ident, turn_target_off=None, peer_uid=None):
        with self._row(ident) as row:
            if row["status"] not in aw_store.GUARDED:
                raise ServiceError("changed", "There is nothing to undo for that proposal.")
            if is_heater(row):
                if turn_target_off is not None:
                    raise ServiceError("bad_request", "A heater is always turned off when it is removed.")
                return self._remove_heater(row, peer_uid)
            if _removed_as_misfiled(row):
                return self._remove_misfiled(row)
            return self._remove_other(row, turn_target_off is True, peer_uid)

    @_guarded
    def remove_heaters(self, peer_uid=None):
        """For disable and uninstall: every heater row whose config may exist.  Stops at the first failure."""
        removed = []
        for row in reversed(self.store.guarded_heaters()):
            self.undo(row["id"], peer_uid=peer_uid)
            removed.append(row["id"])
        return removed

    @_guarded
    @_budgeted(OTHER_BUDGET)
    def reset_limit(self, ident, peer_uid=None):
        with self._row(ident) as row:
            held = self.guard is not None and self.guard.latched_in_memory(row["id"])
            stored = row["latched_at"] is not None and row["status"] in aw_store.GUARDED
            if not (is_heater(row) and (held or stored)):
                raise ServiceError("precondition", "That heater has not reached its run limit.")
            self._require_off(row["target_entity"])  # before anything is written: a refusal changes nothing
            self.store.reset_limit(row["id"], peer_uid)
            if self.guard is not None:
                self.guard.forget_run(row["id"])
            return public(self.store.get(row["id"]))

    def _require_off(self, target):
        """A reset forgets the run, so the switch is read now.  Only exactly "off" will do."""
        try:
            state = self.ha.get_state(target, timeout=3)  # leaves time of the request for the write
        except aw_ha.HAError:
            state = None
        if state != "off":
            raise ServiceError("precondition", NOT_READ_OFF % target)

    # -- reconcile ------------------------------------------------------------------
    def _look_for_restored(self, row):
        """An applied row from a backup: keep it if Home Assistant has the automation, else close it."""
        ident = row["id"]
        try:
            found = self.ha.get_config(row["automation_id"]) is not None \
                or automation_state(self.ha.get_states(), row["automation_id"]) is not None
        except aw_ha.HAError:
            self._quiet.pop(ident, None)
            raise
        if found:
            self._quiet.pop(ident, None)
            self.store.clear_restored(ident)
        elif self._settled(ident):  # Home Assistant may still be starting
            self._quiet.pop(ident, None)
            self.store.transition(ident, "applied", "undoing", expect=self._expect(row), op="restored")

    def _misfiled(self, row):
        """An applied temperature rule filed as "other": removed, unless it was changed in Home Assistant.

        A changed automation is the owner's to delete.  Nothing guards it, so its switch is turned off on every
        look for as long as it exists, and the owner is told."""
        if row["result"] in ("edited", "needs_heater_edited"):
            config = self.ha.get_config(row["automation_id"])
            if config is not None and aw_canonical.sha(config) != row["applied_config_sha256"]:
                if row["result"] != "needs_heater_edited":
                    self.store.flag_result(row["id"], "needs_heater_edited")
                if self.ha.get_state(row["target_entity"]) != "off":
                    self.ha.turn_off(row["target_entity"])
                if row["id"] not in self._told_edited:
                    self.ha.notify(row["automation_id"], MISFILED_EDITED % row["target_entity"])
                    self._told_edited.add(row["id"])
                return
        self.store.transition(row["id"], "applied", "undoing", expect=self._expect(row), op="misfiled",
                              result="needs_heater")
        self._send_off(row["target_entity"])  # at once, so that a polled switch has settled by the next look

    def _send_off(self, target):
        try:
            self.ha.turn_off(target)
        except aw_ha.HAError:
            pass  # what the switch reads decides

    def _note_misfiled(self, row, outcome):
        """Keep on record whether the switch of a row being removed has read off, and alarm until it has.

        `last_off` is what holds the Control Panel and `aw_admin unconfirmed`; `off_failed` is what the page shows."""
        ident, automation_id = row["id"], row["automation_id"]
        off = outcome != "on"
        if (row["last_off"], row["off_failed"]) != (off, not off):
            self.store.guard_update(ident, last_off=off, off_failed=not off)  # nothing to write once it is closed
        if off:
            if self._told_stuck.pop(ident, None) is not None or row["off_failed"]:
                self._take_back.add(automation_id)
            return
        self._take_back.discard(automation_id)
        told = self._told_stuck.get(ident)
        if told is None or self.monotonic() - told >= REPEAT:
            self.ha.notify(automation_id, MISFILED_STUCK % row["target_entity"])
            self._told_stuck[ident] = self.monotonic()

    def _dismiss_pending(self):
        for automation_id in list(self._take_back):
            try:
                self.ha.dismiss(automation_id)
            except aw_ha.HAError:
                return  # the next reconcile tries again
            self._take_back.discard(automation_id)

    def reconcile_step(self, row):
        """One non-blocking step for an unfinished row.  The caller holds its lock.

        A heater that is on is the guard's to turn off.  The one switch turned off here is that of a row on a
        temperature sensor which was filed as "other", so no guard watches it.
        """
        ident, now = row["id"], self.monotonic()
        if row["status"] == "approved":
            loaded = self._loaded(row["automation_id"])
            if loaded:
                self.store.transition(ident, "approved", "applied", expect=self._expect(row), op="reconcile",
                                      applied_config_sha256=loaded[0], automation_entity_id=loaded[1])
                self._approved_seen.pop(ident, None)
            elif now - self._approved_seen.setdefault(ident, now) >= APPLY_GRACE:
                self._approved_seen.pop(ident, None)
                self._abandon(row, "not_loaded", self._expect(row))
        elif _restored(row):
            self._look_for_restored(row)
        elif row["status"] == "cleaning":
            self._finish_removal(row, "failed")
        elif row["status"] == "applied":
            self._misfiled(row)
        elif row["status"] == "undoing":
            since = self._undoing_seen.setdefault(ident, now)
            wrong_kind = _removed_as_misfiled(row)  # nothing guards it, so it is switched off here
            if wrong_kind:
                self._send_off(row["target_entity"])
            outcome = self._finish_removal(row, "undone")
            if wrong_kind and outcome == "done":
                self._send_off(row["target_entity"])
            if wrong_kind and outcome != "edited":
                self._note_misfiled(row, outcome)
            if outcome == "done":
                self._undoing_seen.pop(ident, None)
            elif outcome == "edited":
                self._keep_applied(row, "needs_heater_edited" if wrong_kind else "edited")
            elif not wrong_kind and now - since >= OFF_WAIT and self.ha.get_config(row["automation_id"]) is not None:
                self._keep_applied(row, "off_unconfirmed" if outcome == "on" else "")

    def reconcile(self):
        """At start and on every guard cycle, within RECONCILE_BUDGET, heaters first.  One row's failure
        or slowness does not stop the others."""
        try:
            misfiled = {row["id"]: row for row in self.store.misfiled()}
            found = {row["id"]: row for row in self.store.unfinished()}
            rows = sorted({**misfiled, **found}.values(), key=lambda row: not is_heater(row))
        except aw_store.StoreError:
            LOG.error("the proposal store cannot be used")
            return
        end = self.monotonic() + RECONCILE_BUDGET
        for row in rows:
            if self.monotonic() >= end:
                break
            lock = self.row_lock(row["id"])
            if not lock.acquire(blocking=False):
                continue
            row_end = min(end, self.monotonic() + RECONCILE_ROW)
            try:
                with self.ha.limit(lambda: max(0.0, row_end - self.monotonic())):
                    fresh = self.store.get(row["id"])
                    if fresh and (fresh["status"] in aw_store.UNFINISHED or _restored(fresh)
                                  or fresh["id"] in misfiled):
                        self.reconcile_step(fresh)
            except aw_ha.HAError:
                pass
            except Exception as error:  # the next row must still be handled
                LOG.error("reconcile failed (%s)", type(error).__name__)
            finally:
                lock.release()
        with self.ha.limit(lambda: max(0.0, end - self.monotonic())):
            self._dismiss_pending()
