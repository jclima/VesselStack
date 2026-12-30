"""submit, approve, reject, undo, reset_limit, reconcile and cleanup (plan 3.3, 3.4 and 3.7).

A heater automation is proposed, approved, installed or reset only for a switch the owner has allowed
(aw_heaters).  No state of that list stops anything from being switched off or removed.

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
import aw_heaters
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
DEVICE_CHECK = 300   # how often each allowed heater's device is compared with the one recorded
DEVICE_BUDGET = 5    # its own, apart from the reconcile pass
DEVICE_RETRY = 30    # a look that failed is tried again this soon, and no sooner
# Stop allowing: under the 45 s the Control Panel waits.  Home Assistant and the row lock get the first figure,
# the list write what is left of the second and at least SAVE_WAIT.  The proposal store is not timed.
DISALLOW_BUDGET = 38
DISALLOW_TOTAL = 39
SAVE_WAIT = 1
MAX_CANDIDATES = 200
STATEMENTS = (
    "This switch powers only an electric heater. Nothing on it burns diesel, propane, gas, paraffin or any "
    "other fuel.",
    "The heater has its own thermostat and its own over-temperature cut-off. Both work without VesselStack.",
    "The heater is safe to lose power at any moment, and the relay's power-on state is set to off.",
)
STATEMENT_SHA256 = aw_canonical.sha(list(STATEMENTS))
NOT_PROPOSED = ("That heater is not allowed on this boat, so nothing was proposed. The owner can allow it in the "
                "Control Panel, under Connect your AI, Changes, Allowed heaters. Boat Chat cannot allow it.")
NOT_ALLOWED = "This heater is not allowed. Allow it under Allowed heaters first."
LISTED_HEATER = ("That switch is allowed as a heater, so it cannot have another kind of rule. Propose it again "
                 "with target_kind heater.")
DEVICE_CHANGED = ("Home Assistant now reports a different device for this switch. It is no longer allowed and "
                  "VesselStack keeps it off. Check what it powers, then allow it again.")
NO_DEVICE_NOW = ("Home Assistant reports no device for this switch just now, so it cannot be checked. Nothing was "
                 "changed. Check the switch, then try again.")
OTHER_DEVICE_HELD = ("Home Assistant reported a different device for this switch, so VesselStack will not let it "
                     "run. Nothing was changed. Check what it powers, then try again.")
NOT_SAVED = "The list of allowed heaters could not be saved, so nothing was changed. Check the boat computer's disk."
MAYBE_SAVED = ("The list of allowed heaters could not be confirmed saved. This heater may be allowed after a "
               "restart. Stop allowing it again, and check the boat computer's disk.")
# What removing an automation ran into, as disallow_heater reports it.
OUTCOMES = {"off_unconfirmed": "off_unconfirmed", "edited": "edited", "ha_unreachable": "unreachable",
            "busy": "busy"}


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
            previous = getattr(self._local, "left", None)

            def left():  # a request inside a request never gets more than the outer one has
                return min(max(0.0, end - self.monotonic()), previous() if previous else float("inf"))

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


def public(row, heaters):
    """What the socket may return: no snapshot, peer UID or raw payload."""
    value = {name: row[name] for name in (
        "id", "status", "created_at", "expires_at", "revision", "result", "target_entity", "automation_id",
        "automation_entity_id", "applied_at", "undone_at", "card", "payload_sha256", "card_sha256")}
    value["name"] = row["payload"]["name"]
    value["target_kind"] = row["payload"]["target_kind"]
    value["source"] = row["origin"].get("label", "")
    value["heater_allowed"] = heaters.allows(row["target_entity"]) if is_heater(row) else None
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


def _display_name(entity_id, state):
    attributes = (state or {}).get("attributes") or {}
    name = aw_template.clean(attributes.get("friendly_name") or "").rstrip()  # a cut can end at a space
    return name or entity_id[:aw_heaters.MAX_NAME]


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
    def __init__(self, store, ha, heaters=None, clock=time.time, monotonic=time.monotonic, sleep=time.sleep):
        self.store = store
        self.ha = ha
        self.heaters = heaters if heaters is not None else aw_heaters.AllowList(None)  # None allows nothing
        self.heaters.clock = clock
        self._found = {}  # allowed switch: whether Home Assistant had it at the last look
        self._device_checked = self._device_failed = None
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

    # -- allowed heaters ----------------------------------------------------------
    def _public(self, row):
        return public(row, self.heaters)

    def _require_kind(self, row):
        """A heater rule only for an allowed switch, and no other rule for a listed one."""
        target = row["target_entity"]
        if is_heater(row):
            if not self.heaters.allows(target):
                entry = self.heaters.entry(target)
                if entry and not entry["changed"]:  # listed, and held for what Home Assistant reports
                    raise ServiceError("precondition", OTHER_DEVICE_HELD
                                       if self.heaters.held_for_another_device(target) else NO_DEVICE_NOW)
                raise ServiceError("heater_not_allowed",
                                   DEVICE_CHANGED if entry and entry["changed"] else NOT_ALLOWED)
        elif self.heaters.listed(target):
            raise ServiceError("refused_target", LISTED_HEATER)

    def _may_install(self, row):
        try:
            self._require_kind(row)
        except ServiceError:
            return False
        return True

    def _revoke(self, target):
        if self.guard is not None:
            self.guard.revoke(target)

    def _check_device(self, target, timeout=None):
        """The entry, when Home Assistant still reports the device recorded for this switch.

        The caller checks again, under the list lock, that the entry is still the same one."""
        entry = self.heaters.entry(target)
        if entry is None:
            raise ServiceError("heater_not_allowed", NOT_ALLOWED)
        doubts, looked, wall = self.heaters.doubts(target), self.monotonic(), self.clock()
        device, state = self.ha.device_ids([target], timeout=timeout)[target]
        if device == entry["device_id"]:
            with self.heaters.lock:
                if self.heaters.doubts(target) == doubts:  # nothing has been found against it since
                    self.heaters.confirm(target, entry, looked, wall)
            return entry
        if device is None:  # nothing to conclude, and nothing to go on
            raise ServiceError("precondition", NO_DEVICE_NOW)
        if state not in ON_OFF:  # a switch that cannot be read is not marked, only held
            self.heaters.hold(target, other=True, entry=entry)
            self._withdraw(target)
            raise ServiceError("precondition", "The switch is not available now.")
        self.heaters.change(target, entry)
        self.heaters.flush_soon()
        self._withdraw(target)
        raise ServiceError("heater_not_allowed", DEVICE_CHANGED)

    def _withdraw(self, target):
        """After a device check: permit 0, and one turn-off if the switch is no longer allowed."""
        self._revoke(target)
        if not self.heaters.allows(target):
            self._turn_off_guarded(target)

    def _check_devices(self):
        """Every DEVICE_CHECK seconds, and sooner while an allowed heater has no usable confirmation.  A look
        that fails changes nothing; it, and one overtaken by another change, is tried again soon."""
        now = self.monotonic()
        if self._device_failed is not None and now - self._device_failed < DEVICE_RETRY:
            return
        entries = {entry["entity_id"]: entry for entry in self.heaters.entries()}
        if not entries:
            return
        since = None if self._device_checked is None else now - self._device_checked
        if since is not None and since < DEVICE_CHECK and (since < DEVICE_RETRY or not any(
                self.heaters.allows(target) and not self.heaters.permits(target, now) for target in entries)):
            return
        wall = self.clock()
        doubts = {target: self.heaters.doubts(target) for target in entries}
        end = now + DEVICE_BUDGET
        try:
            with self.ha.limit(lambda: max(0.0, end - self.monotonic())):
                found = self.ha.device_ids(list(entries))
        except aw_ha.HAError:
            self._device_failed = now
            return
        withdrawn, overtaken = [], False
        for target, entry in entries.items():
            device, state = found[target]
            self._found[target] = state is not None
            with self.heaters.lock:
                current = self.heaters.entry(target)
                if current is not entry or entry["changed"]:  # allowed again or removed since the look
                    overtaken = overtaken or (current is not None and not current["changed"])
                    continue
                before = self.heaters.allows(target)
                if device == entry["device_id"]:
                    if self.heaters.doubts(target) != doubts[target]:  # found otherwise since this began
                        overtaken = True
                        continue
                    self.heaters.release(target)
                    self.heaters.confirm(target, entry, now, wall)
                elif device is None:
                    self.heaters.hold(target)
                elif state in ON_OFF:
                    self.heaters.change(target)
                else:  # another device behind a switch that cannot be read: not marked, but held
                    self.heaters.hold(target, other=True)
                if before and not self.heaters.allows(target):
                    withdrawn.append(target)
        if overtaken:
            self._device_checked, self._device_failed = None, now
        else:
            self._device_checked, self._device_failed = now, None
        self.heaters.flush_soon()
        # What is left of this check's time.  A post or turn-off that does not fit is the guard's next cycle's.
        with self.ha.limit(lambda: max(0.0, end - self.monotonic())):
            for target in withdrawn:
                self._withdraw(target)

    def heaters_health(self):
        allowed = sum(self.heaters.allows(entry["entity_id"]) for entry in self.heaters.entries())
        # `limited_loads` is what Boat Chat and the Control Panel read until they use `heaters`.
        return {"limited_loads": "on" if allowed else "off",
                "heaters": {"list": self.heaters.state, "allowed": allowed}}

    def _automation_for(self, target):
        """The heater automation that may exist for this switch, for the owner to read."""
        try:
            row = self.store.active_for(target) if self.store is not None else None
        except aw_store.StoreError:  # unknown; the list is still answered
            LOG.error("the proposal store cannot be used")
            return None
        if row is None or not is_heater(row) or row["status"] not in aw_store.GUARDED:
            return None
        return {"id": row["id"], "name": row["payload"]["name"], "status": row["status"]}

    def _allowed_view(self, entry):
        target = entry["entity_id"]
        return {"entity_id": target, "name": entry["name"], "allowed_at": entry["allowed_at"],
                "allowed": self.heaters.allows(target), "changed": entry["changed"],
                "held": self.heaters.held(target), "device": entry["device_id"] is not None,
                "waiting": self.heaters.allows(target) and not self.heaters.permits(target, self.monotonic()),
                "found": self._found.get(target), "automation": self._automation_for(target)}

    @_guarded
    @_budgeted(SUBMIT_BUDGET)
    def heaters_overview(self, candidates=False):
        """The list and its statements.  Home Assistant is asked only for the candidates."""
        states = _by_id(self.ha.get_states()) if candidates else None
        if states is not None:
            for entry in self.heaters.entries():
                self._found[entry["entity_id"]] = entry["entity_id"] in states
        value = {"list": self.heaters.state, "max": aw_heaters.MAX_ALLOWED, "statements": list(STATEMENTS),
                 "statement_sha256": STATEMENT_SHA256, "notice": aw_card.NOTICE,
                 "allowed": [self._allowed_view(entry) for entry in self.heaters.entries()]}
        if states is None:
            return value
        offered = []
        for target in sorted(states):
            if not aw_heaters.valid_switch(target):
                continue
            try:
                aw_template.check_heater_switch(target, states[target])
            except aw_template.Refused:
                continue
            row = self.store.active_for(target)
            if row is not None and not is_heater(row):
                continue
            offered.append({"entity_id": target, "name": _display_name(target, states[target]),
                            "state": str(states[target].get("state"))[:40], "allowed": self.heaters.allows(target),
                            "automation": self._automation_for(target)})
            if len(offered) > MAX_CANDIDATES:
                break
        value["candidates"] = offered[:MAX_CANDIDATES]
        value["candidates_truncated"] = len(offered) > MAX_CANDIDATES
        return value

    def _log_heater(self, op, entity_id, outcome, peer_uid):
        try:
            if self.store is not None:  # the id column of an event about a switch holds the switch
                self.store.log_event(op, outcome, proposal_id=entity_id, peer_uid=peer_uid)
        except aw_store.StoreError:  # the record is not what decides
            LOG.error("the change to the allowed heaters was not recorded")

    @_guarded
    @_budgeted(SUBMIT_BUDGET)
    def allow_heater(self, entity_id, name, statement_sha256, attested, peer_uid=None):
        if attested is not True:
            raise ServiceError("not_attested", "Tick all three statements first.")
        if not isinstance(statement_sha256, str) or not hmac.compare_digest(statement_sha256.encode("utf-8"),
                                                                            STATEMENT_SHA256.encode()):
            raise ServiceError("hash_mismatch", "Those are not the statements you were shown. Reload them.")
        if not aw_heaters.valid_switch(entity_id):
            raise ServiceError("bad_request", "That is not a switch.")
        removals, doubts = self.heaters.removals, self.heaters.doubts(entity_id)  # before anything that takes time
        state = _by_id(self.ha.get_states()).get(entity_id)
        aw_template.check_heater_switch(entity_id, state)
        if state.get("state") not in ON_OFF:
            raise ServiceError("precondition", "The switch is not available now.")
        if name != _display_name(entity_id, state):
            raise ServiceError("changed", "The name of that switch changed. Reload the list and check it again.")
        looked, wall = self.monotonic(), self.clock()
        device = self.ha.device_ids([entity_id])[entity_id][0]

        def check():  # under the list lock
            if self.stopping.is_set():
                raise ServiceError("busy", "The write service is stopping.")
            if self.heaters.removals != removals or self.heaters.doubts(entity_id) != doubts:
                raise ServiceError("changed", "The allowed heaters changed. Try again.")
            row = self.store.active_for(entity_id)
            if row is not None and not is_heater(row):
                raise ServiceError("target_busy", "Another proposal or automation already uses that switch.")
            if not self.heaters.listed(entity_id) and len(self.heaters.entries()) >= aw_heaters.MAX_ALLOWED:
                raise ServiceError("too_many", "No more heaters can be allowed. Stop allowing one first.")

        try:
            entry = self.heaters.add(entity_id, device, name, self.clock(), seen=looked, wall=wall, check=check)
        except aw_heaters.NotSaved as error:
            raise ServiceError("precondition", MAYBE_SAVED if error.kept else NOT_SAVED) from None
        self._found[entity_id] = True
        self._log_heater("allow_heater", entity_id, "allowed", peer_uid)
        return self._allowed_view(entry)

    @_budgeted(DISALLOW_BUDGET)
    def disallow_heater(self, entity_id, peer_uid=None):
        """A turn-off for a heater the guard watches, before anything takes a lock.  Then the list in memory,
        which always stands, the permit and the switch.  The file is written from then on, and waited for only
        after the automation."""
        if not aw_heaters.valid_switch(entity_id):
            raise ServiceError("bad_request", "That is not a switch.")
        end = self.monotonic() + DISALLOW_TOTAL
        if self.guard is not None:  # a store commit that hangs can hold the list lock
            try:
                self.guard.turn_off_watched(entity_id)
            except Exception as error:  # the list still changes
                LOG.error("an early turn-off failed (%s)", type(error).__name__)
        self.heaters.drop(entity_id)
        self._found.pop(entity_id, None)
        try:
            self._revoke(entity_id)
            self._turn_off_guarded(entity_id)
            self.heaters.flush_soon()  # a restart during the removal must not find it still allowed
            outcome, record = self._stop_automation(entity_id, peer_uid)
        except Exception as error:  # the list has changed, so say that and not that nothing happened
            LOG.error("stopping a heater automation failed (%s)", type(error).__name__)
            outcome, record = "not_checked", None
        saved = self._save_list(max(SAVE_WAIT, end - self.monotonic()))
        self._log_heater("disallow_heater", entity_id, outcome, peer_uid)
        return {"entity_id": entity_id, "saved": saved, "outcome": outcome, "record": record}

    def _turn_off_guarded(self, target):
        """One turn-off at once, whatever becomes of the automation.  It confirms nothing."""
        if self.ha is None or self.store is None:
            return
        try:
            row = self.store.active_for(target)
            if row is not None and is_heater(row) and row["status"] in aw_store.GUARDED:
                self.ha.turn_off(target, timeout=5)
        except (aw_ha.HAError, aw_store.StoreError):
            pass  # the removal that follows, and the guard, keep at it

    def _save_list(self, wait):
        """True once the file agrees with memory.  A disk that hangs is left to finish on its own."""
        done = []
        worker = threading.Thread(target=lambda: done.append(self.heaters.flush()), name="aw-heaters",
                                  daemon=True)
        try:
            worker.start()
        except RuntimeError:
            return False
        worker.join(wait)
        return bool(done and done[0])

    def _stop_automation(self, target, peer_uid):
        """(outcome, record or None).  "removed" only when the row is finished."""
        if self.store is None:
            return "not_checked", None
        row = self.store.active_for(target)
        if row is not None and is_heater(row) and row["status"] == "pending":
            try:
                return "none", self.reject(row["id"], peer_uid=peer_uid)
            except ServiceError:  # busy or moved on: read it again
                row = self.store.active_for(target)
        if row is None or not is_heater(row):
            return "none", None
        if row["status"] == "pending":  # it cannot be approved now
            return "none", self._public(row)
        if self.ha is None:
            return "not_checked", self._public(row)
        code = None
        try:
            self.undo(row["id"], peer_uid=peer_uid)
        except ServiceError as error:
            code = error.code
        fresh = self.store.get(row["id"])
        record = self._public(fresh)
        if fresh["status"] not in aw_store.GUARDED:
            if fresh["result"] != "forgotten":
                return "removed", record
            if code is None:  # given up on by hand while this ran: nothing here confirmed it
                return "not_checked", record
        return OUTCOMES.get(code, "busy" if code is None else "not_checked"), record

    # -- reads ------------------------------------------------------------------
    @_guarded
    @_budgeted(OTHER_BUDGET)
    def get(self, ident):
        row = self.store.get(str(ident))
        if row is None:
            raise ServiceError("not_found", "There is no such proposal.")
        return self._public(row)

    @_guarded
    @_budgeted(OTHER_BUDGET)
    def list(self, status=None, limit=50):
        return [self._public(row) for row in self.store.list(status, limit)]

    @_budgeted(OTHER_BUDGET)
    def health(self):
        if not self.ha.rejected:
            try:
                self.ha.version(timeout=3)
            except aw_ha.HAError:
                pass
        value = {"token": "rejected" if self.ha.rejected else "ok",
                 "ha": "ok" if self.ha.reachable else "unreachable", **self.heaters_health()}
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
        self._require_proposable(payload)  # after the refused names, so that fuel is never offered for allowing
        card, snapshot = self._card(payload, states, origin)
        with self.heaters.lock:  # the list may have changed while the card was made
            self._require_proposable(payload)
            row = self.store.add_pending(payload, card, snapshot, origin, submitter_uid)
        return {name: row[name] for name in ("id", "status", "expires_at", "card", "payload_sha256",
                                             "card_sha256")}

    def _require_proposable(self, payload):
        target = payload["target_entity"]
        if payload["target_kind"] == "heater":
            if not self.heaters.allows(target):
                raise ServiceError("heater_not_allowed", NOT_PROPOSED)
        elif self.heaters.listed(target):
            raise ServiceError("refused_target", LISTED_HEATER)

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
            self._require_kind(row)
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
            entry = self._check_device(payload["target_entity"]) if is_heater(row) else None
            config = aw_template.automation(payload, row["automation_id"])
            expect = {name: row[name] for name in ("revision", "card_sha256", "payload_sha256")}
            if self.stopping.is_set():
                raise ServiceError("busy", "The write service is stopping.")
            if self._left() < POST_RESERVE:  # still pending, so asking again is safe
                raise ServiceError("ha_unreachable", TOO_SLOW)
            with self.heaters.lock:  # no change to the list between this check and the approval
                self._require_kind(row)
                if entry is not None and self.heaters.entry(payload["target_entity"]) is not entry:
                    raise ServiceError("changed", "The allowed heaters changed. Read it again.")
                moved = self.store.transition(row["id"], "pending", "approved", expect=expect, op="approve",
                                              peer_uid=peer_uid)
            if not moved:
                self._still_pending(self.store.get(row["id"]))
                raise ServiceError("changed", "That proposal changed. Read it again.")
            self._write(row, config, expect)
            return self._public(self.store.get(row["id"]))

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
        if not self._may_install(row):
            self._answered.add(row["id"])  # nothing was sent, so no save can still arrive
            self._abandon(row, "heater_not_allowed", expect)
            self._require_kind(row)
            raise ServiceError("changed", "The allowed heaters changed. Ask for it again.")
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
            return self._public(self.store.get(row["id"]))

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
        return {"record": self._public(self.store.get(ident)), "target_state": target_state}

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
            self._require_kind(row)
            self._require_off(row["target_entity"])  # before anything is written: a refusal changes nothing
            entry = self._check_device(row["target_entity"], timeout=1)
            with self.heaters.lock:
                self._require_kind(row)
                if self.heaters.entry(row["target_entity"]) is not entry:
                    raise ServiceError("changed", "The allowed heaters changed. Try again.")
                self.store.reset_limit(row["id"], peer_uid)
                if self.guard is not None:
                    self.guard.forget_run(row["id"])
            return self._public(self.store.get(row["id"]))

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
        """At start and on every guard cycle: a list that could not be saved, the unfinished rows, then,
        when it is due, the devices of the allowed heaters."""
        self.heaters.flush_soon()
        self._reconcile_rows(self.monotonic() + RECONCILE_BUDGET)
        self._check_devices()

    def _reconcile_rows(self, end):
        """Heaters first.  One row's failure or slowness does not stop the others."""
        try:
            misfiled = {row["id"]: row for row in self.store.misfiled()}
            found = {row["id"]: row for row in self.store.unfinished()}
            rows = sorted({**misfiled, **found}.values(), key=lambda row: not is_heater(row))
        except aw_store.StoreError:
            LOG.error("the proposal store cannot be used")
            return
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
