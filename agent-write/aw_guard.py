"""The guard loop and permit posting for heater rows (plan 3.6).

It acts only on heater rows the service created: it posts their permit sensor, turns their switch off and
writes their guard columns.  Every rule about time can only shorten a run:

- run time grows by the larger of the monotonic and wall steps, so a paused or stepped clock still counts;
- "off for five minutes" grows by the smaller of the two, and only between two reads that both said off;
- after a restart an open run not last seen off is charged the wall gap, and at least CHARGE; a negative
  gap latches.

The permit posted never reaches further than PERMIT seconds past the moment the reads for it began.
"""
from __future__ import annotations

import logging
import threading
import time

import aw_canonical
import aw_ha
import aw_service
import aw_store
import aw_template

LOG = logging.getLogger("vesselstack.agent_write")
TICK = 30
PERMIT = 180
POST_EVERY = 60
CLOSE = 300
COMMIT = 300            # an accruing run is written this often: 12 writes an hour for each heating heater
CHARGE = COMMIT + TICK  # the least a restart costs an open run
READBACK = 5
CONFIRM_STOP = 10
STOP_BOUND = 20         # stop() returns within this; the unit allows TimeoutStopSec=30
CALL_LIMIT = 5
MAX_FAILS = 3
NOTIFY = "The heater %s did not switch off. Switch it off at the breaker."
LOST_AFTER = 180        # on when last read, then neither on nor off for this long: the heater is lost
LOST = "VesselStack cannot see this heater. It was last on. Check it now. Switch: %s"
REPEAT = aw_service.REPEAT
RETURN_GAP = 300        # said again because Home Assistant is back: at most this often
EDIT_CHECK = 300        # how often the stored automation is compared with what was approved


class _Row:
    """What the guard holds in memory for one heater row."""

    def __init__(self, row, mono, wall):
        self.ident = row["id"]
        self.automation_id = row["automation_id"]
        self.target = row["target_entity"]
        self.limit = row["payload"]["max_on_minutes"] * 60
        self.mono, self.wall = mono, wall
        self.run_open, self.on_seconds, self.last_off = row["run_open"], row["on_seconds"], row["last_off"]
        self.off_fails, self.off_failed = row["off_fails"], row["off_failed"]
        self.latched = row["latched_at"] is not None
        self.written_mono = mono
        self.stored_fails = (self.off_fails, self.off_failed)
        note = row["guard_note"]
        self.lost, self.edited = note == "lost", note == "edited"
        self.restored = note == "restored" or row["restored_latch"]
        self.dismiss = self.lost  # a "cannot see this heater" notification may be showing
        # The last reading that said on or off.  `last_off` is also False for a switch that cannot be read.
        self.known_on = self.run_open and not self.last_off
        self.unreadable, self.elapsed, self.edit_checked = None, 0.0, None
        self.told = None  # (message, Guard.returns, monotonic) of the alarm Home Assistant last took
        self.resent = None  # when it was last said again because Home Assistant had returned
        self.written = self.key()
        self.dirty = False
        self.off_held, self.seen_off, self.step, self.jumped = 0.0, False, 0.0, False
        self.unseen = 0.0  # time since the switch last read off: a run that opens may have had all of it
        self.cold_since = 0
        self.posted, self.posted_cold, self.posted_mono = None, 0, 0.0
        if self.run_open and not self.last_off:  # the process was away while the run was open
            gap = wall - row["last_wall"]
            if gap < 0:
                self.latched = True
            else:
                self.on_seconds += max(gap, CHARGE)
            self.dirty = True

    def note(self):
        """One word is stored.  The most urgent wins."""
        if self.lost:
            return "lost"
        if self.off_failed:
            return "off_failed"
        if self.latched:
            return "restored" if self.restored else "run_limit"
        return "edited" if self.edited else ""

    def key(self):
        return (self.run_open, self.last_off, self.off_fails, self.off_failed, self.note())

    def adopt(self, row):
        """Take in a latch or a failure written by the service (an undo that could not turn off)."""
        self.latched = self.latched or row["latched_at"] is not None
        if (row["off_fails"], row["off_failed"]) != self.stored_fails:
            self.off_fails, self.off_failed = self.stored_fails = row["off_fails"], row["off_failed"]

    def advance(self, mono, wall):
        by_mono, by_wall = mono - self.mono, wall - self.wall
        if self.run_open and not self.last_off:
            self.on_seconds += max(by_mono, by_wall, 0.0)
        self.unseen += max(by_mono, by_wall, 0.0)
        self.step = max(0.0, min(by_mono, by_wall, 2 * TICK))
        self.jumped = abs(by_wall - by_mono) > 5 or by_mono > 3 * TICK
        self.elapsed = max(by_mono, by_wall, 0.0)
        self.mono, self.wall = mono, wall

    def due(self):
        return self.latched or (self.run_open and self.on_seconds >= self.limit)


class Guard:
    def __init__(self, service, call_limit=CALL_LIMIT):
        self.service = service
        service.guard = self
        self.store, self.ha = service.store, service.ha
        self.call_limit = call_limit
        self.confirm_wait, self.stop_bound, self.retry_wait = CONFIRM_STOP, STOP_BOUND, TICK
        self.thread = None
        self.dead = False
        self.errors = 0
        self.unreachable = False
        self.returns = 0  # times Home Assistant has answered again after not answering
        self.store_ok = True
        self.last_tick = None
        self._rows = {}
        self._post_lock = threading.Lock()
        self._write_lock = threading.Lock()

    # -- small helpers ------------------------------------------------------------
    def _now(self):
        return self.service.monotonic(), self.service.clock()

    def _error(self, what, error):
        self.errors += 1
        LOG.error("guard: %s failed (%s)", what, type(error).__name__)

    def _try(self, function, *args, **kwargs):
        """(True, result) or (False, None) when Home Assistant did not answer."""
        try:
            return True, function(*args, timeout=self.call_limit, **kwargs)
        except aw_ha.HAError:
            return False, None

    def _post(self, mem, value):
        """Post the permit.  Nothing positive is ever posted once stopping, or for a switch that is not
        allowed, with its device lately seen, at that moment."""
        cold = mem.cold_since if value else 0
        if value:  # only positive posts queue, so that stop() can wait for one that is under way
            with self._post_lock:
                if self.dead or self.service.stopping.is_set():
                    return True
                if not self.service.heaters.permits(mem.target, self.service.monotonic()):
                    value, cold = 0, 0  # not skipped: an earlier permit may still be running
                sent = self._try(self.ha.post_permit, mem.automation_id, value, cold)[0]
        else:
            sent = self._try(self.ha.post_permit, mem.automation_id, 0, 0)[0]
        if sent:
            mem.posted, mem.posted_cold, mem.posted_mono = value, cold, mem.mono
        else:
            mem.posted = None
        return sent

    def revoke(self, target):
        """For a switch that is no longer allowed: permit 0 now, without waiting for the row or a cycle."""
        if self._post_lock.acquire(timeout=min(self.call_limit, self.service._left())):
            self._post_lock.release()  # a positive post already under way has finished; a later one checks
        try:
            row = self.store.active_for(target)
        except aw_store.StoreError:
            row = None  # the next cycle posts 0
        if row is not None and row["status"] in aw_store.GUARDED and aw_service.is_heater(row):
            self._try(self.ha.post_permit, row["automation_id"], 0, 0)
        for mem in list(self._rows.values()):
            if mem.target == target:
                mem.posted = None

    def turn_off_watched(self, target):
        """One turn-off from memory alone, for a caller about to wait on a lock.  It confirms nothing."""
        if any(mem.target == target for mem in list(self._rows.values())):
            self._try(self.ha.turn_off, target)

    def latched_in_memory(self, ident):
        mem = self._rows.get(ident)
        return bool(mem and mem.latched)

    def forget_run(self, ident):
        """After an admin reset.  The caller holds the row lock."""
        mem = self._rows.get(ident)
        if mem:
            mem.latched, mem.run_open, mem.on_seconds, mem.off_held = False, False, 0.0, 0.0
            mem.unseen = 0.0
            mem.restored = False
            mem.dirty = True

    def health(self):
        alive = bool(self.thread and self.thread.is_alive() and not self.dead)
        age = None if self.last_tick is None else self.service.monotonic() - self.last_tick
        return {"alive": alive, "ok": alive and self.store_ok and age is not None and age <= 3 * TICK,
                "last_tick_age": age, "errors": self.errors, "store": "ok" if self.store_ok else "error",
                "token": "rejected" if self.ha.rejected else "ok"}

    # -- one cycle ------------------------------------------------------------------
    def tick(self):
        """One guard cycle.  Returns the seconds until the next one."""
        if self.service.stopping.is_set():
            return TICK
        self.service.heaters.flush_soon(wait=0)  # a list still unsaved, whatever the store or Home Assistant do
        try:
            rows = self.store.guarded_heaters()
            self.store_ok = True
        except aw_store.StoreError:
            self.store_ok = False
            self._blind()
            return TICK
        ids = {row["id"] for row in rows}
        for ident in [i for i in self._rows if i not in ids]:
            del self._rows[ident]
        held, slow = [], True
        try:
            for row in rows:
                lock = self.service.row_lock(row["id"])
                if lock.acquire(blocking=False):  # a row being approved or removed is left to that
                    held.append((row["id"], lock))
            slow = self._cycle([ident for ident, _ in held])
        finally:
            for _, lock in held:
                lock.release()
        if not slow:  # a hanging Home Assistant must not stretch the next cycle further
            self.service.reconcile()
        self.last_tick = self.service.monotonic()
        delay = TICK
        for mem in self._rows.values():
            if mem.run_open and not mem.latched and not mem.last_off:
                spent = self.service.monotonic() - mem.mono  # the cycle itself
                delay = min(delay, max(1.0, mem.limit - mem.on_seconds - spent))
        return delay

    def _cycle(self, idents):
        mono, verified = self._now()
        work = []
        for ident in idents:
            try:
                row = self.store.get(ident)  # read again now that the lock is held
                if row is None or row["status"] not in aw_store.GUARDED:
                    continue
                mem = self._rows.get(ident)
                if mem is None:
                    mem = self._rows[ident] = _Row(row, mono, verified)
                mem.adopt(row)
                mem.advance(mono, verified)
                work.append((row, mem))
            except Exception as error:
                self._error("reading a row", error)
        # 1. What the clock alone already requires, before any read can hang.
        sent = set()
        for row, mem in work:
            if mem.due():
                self._latch(row, mem)
            if mem.lost or (mem.due() and not mem.last_off) \
                    or (mem.known_on and not self.service.heaters.allows(mem.target)):
                self._try(self.ha.turn_off, mem.target)
                sent.add(mem.ident)
        # 2. One read of everything.
        ok, states = self._try(self.ha.get_states)
        if ok and self.unreachable:
            self.returns += 1  # it may have restarted, and a restart forgets notifications
        self.unreachable = not ok
        by_id = {state["entity_id"]: state for state in states} if ok else None
        slow = not ok
        # 3. Turn off what states and rows alone already condemn, before any slower read.
        if ok:
            for row, mem in work:
                if mem.ident not in sent and self._on(by_id, mem) and self._condemned(row, mem, states, by_id):
                    self._try(self.ha.turn_off, mem.target)
                    sent.add(mem.ident)
            work.sort(key=lambda item: not self._on(by_id, item[1]))  # then the rows that are heating
        # 4. Each row on its own.
        decided, off = [], []
        for row, mem in work:
            try:
                turn_off, unsure, slow = self._observe(row, mem, states if ok else None, by_id, slow)
            except Exception as error:  # fail closed for this row only
                self._error("watching a row", error)
                turn_off, unsure = True, True
            turn_off = turn_off or mem.lost
            if turn_off or mem.ident in sent:
                off.append(mem)
                if mem.ident not in sent:
                    self._try(self.ha.turn_off, mem.target)
            decided.append((row, mem, unsure))
        # 5. One shared wait for every switch told to turn off.
        self._read_back(off)
        # 6. Write, then post: every 0 before any other permit.
        post_failed = False
        posts = []
        for row, mem, unsure in decided:
            if not self._write(row, mem):
                unsure = True
            value = 0
            if not (unsure or mem.latched or mem.off_failed):
                remaining = mem.limit - (mem.on_seconds if mem.run_open else 0)
                value = int(verified + min(PERMIT, remaining))
                if value <= self.service.clock():
                    value = 0
            posts.append((mem, value))
        for mem, value in sorted(posts, key=lambda item: bool(item[1])):
            due = (mem.posted is None or bool(value) != bool(mem.posted)
                   or mem.mono - mem.posted_mono >= POST_EVERY - 0.5
                   or (value and mem.cold_since != mem.posted_cold))
            if due and not (post_failed and value):
                post_failed = not self._post(mem, value) or post_failed
        # 7. Alarms, after every turn-off and permit.
        self._alarm([mem for _, mem, _ in decided])
        # 8. Seen again: take that message back.  Last, so that it never delays a turn-off or a permit,
        # and left for a later cycle when this one is slow.
        for row, mem, _ in decided:
            if mem.dismiss and not (mem.lost or mem.off_failed or mem.off_fails or slow or post_failed):
                mem.dismiss = not self._try(self.ha.dismiss, mem.automation_id)[0]
        return slow or post_failed

    def _alarm(self, rows):
        """Say an alarm while it holds: at once, again when Home Assistant is back (at most every RETURN_GAP
        seconds), and every REPEAT seconds.  One message for each row, tried also when the cycle is slow, and again until Home Assistant takes it."""
        failed = False
        for mem in rows:
            if mem.lost:
                mem.dismiss = True
                text = LOST % mem.target
            elif mem.off_failed:
                text = NOTIFY % mem.target
            else:
                mem.told = None
                continue
            returned = mem.told is not None and mem.told[1] != self.returns  # stays so until it is said
            due = (mem.told is None or mem.told[0] != text or mem.mono - mem.told[2] >= REPEAT
                   or (returned and (mem.resent is None or mem.mono - mem.resent >= RETURN_GAP)))
            if due and not failed:
                if self._try(self.ha.notify, mem.automation_id, text)[0]:
                    mem.told = (text, self.returns, mem.mono)
                    if returned:
                        mem.resent = mem.mono
                    if not mem.lost:  # it now says something that stays true after the heater reads off
                        mem.dismiss = False
                else:
                    failed = True

    @staticmethod
    def _on(by_id, mem):
        state = by_id.get(mem.target)
        return bool(state) and state.get("state") == "on"

    def _condemned(self, row, mem, states, by_id):
        """Staleness is not judged here: only the template sees repeated reports."""
        payload = row["payload"]
        found = aw_service.automation_state(states, mem.automation_id)
        sensor = by_id.get(payload["sensor_entity"])
        value = self._reading(row, sensor, sensor.get("state")) if sensor else None
        return (mem.latched or mem.off_failed or row["status"] in ("undoing", "cleaning")
                or not self.service.heaters.allows(mem.target)
                or not found or found.get("state") != "on" or value is None or value > payload["off_above"])

    @staticmethod
    def _measures(row, sensor):
        """The one place that says whether the sensor still reports what was approved."""
        return sensor is None or aw_template.same_measure(row["payload"], row["snapshot"],
                                                          sensor.get("attributes") or {})

    def _reading(self, row, sensor, state):
        """The number, or None: missing, not a number, or no longer the measurement that was approved."""
        return aw_template.parse_number(state) if self._measures(row, sensor) else None

    def _latch(self, row, mem):
        mem.latched = True
        if row["latched_at"] is None:
            try:
                self.store.latch(mem.ident)
            except aw_store.StoreError as error:  # held in memory; tried again next cycle
                self.store_ok = False
                self._error("latching", error)

    def _observe(self, row, mem, states, by_id, slow):
        """Take in what Home Assistant says.  Returns (turn off now, permit must be 0, slow)."""
        payload = row["payload"]
        if by_id is None:
            target, automation = "unreachable", None
        else:
            state = by_id.get(mem.target)
            target = state.get("state") if state else "404"
            found = aw_service.automation_state(states, mem.automation_id)
            automation = found.get("state") if found else None
        if target == "on" and not mem.run_open:
            mem.run_open, mem.on_seconds = True, mem.unseen
        if target == "off":
            self._seen_off(mem)
        else:
            mem.seen_off, mem.off_held, mem.last_off = False, 0.0, False
        self._sight(mem, target)
        sensor = by_id.get(payload["sensor_entity"]) if by_id is not None else None
        value = None
        if not slow:
            answered, reading = self._try(self.ha.freshness, payload["sensor_entity"])
            slow = not answered
            if reading and reading[1] <= aw_template.STALE:
                value = self._reading(row, sensor, reading[0])
        if value is not None and value < payload["on_below"]:
            if mem.jumped:
                mem.cold_since = 0
            mem.cold_since = mem.cold_since or int(mem.wall)
        else:
            mem.cold_since = 0
        if mem.due():  # a run that has only now been found too long
            self._latch(row, mem)
        allowed = self.service.heaters.allows(mem.target)
        unsure = (target not in ("on", "off") or automation != "on" or row["status"] != "applied"
                  or not self.service.heaters.permits(mem.target, self.service.monotonic())
                  or not self._measures(row, sensor))
        if not slow:
            self._look_for_edit(row, mem)
        turn_off = target == "on" and (
            not allowed or mem.latched or mem.off_failed or value is None or value > payload["off_above"]
            or automation != "on" or row["status"] in ("undoing", "cleaning"))
        return turn_off, unsure, slow

    @staticmethod
    def _sight(mem, target):
        """Lost: on when last read, the run still open, and neither on nor off for LOST_AFTER."""
        if target in ("on", "off"):
            mem.known_on, mem.unreadable, mem.lost = target == "on", None, False
            return
        mem.unreadable = 0.0 if mem.unreadable is None else mem.unreadable + mem.elapsed
        if mem.run_open and mem.known_on and mem.unreadable >= LOST_AFTER:
            mem.lost = True

    def _look_for_edit(self, row, mem):
        if row["status"] != "applied" or (mem.edit_checked is not None
                                          and mem.mono - mem.edit_checked < EDIT_CHECK):
            return
        answered, config = self._try(self.ha.get_config, mem.automation_id)
        if answered:
            mem.edit_checked = mem.mono
            mem.edited = config is not None and aw_canonical.sha(config) != row["applied_config_sha256"]

    def _seen_off(self, mem):
        mem.off_held = mem.off_held + mem.step if mem.seen_off else 0.0
        mem.seen_off, mem.last_off, mem.unseen = True, True, 0.0
        mem.off_fails, mem.off_failed = 0, False
        mem.known_on, mem.lost, mem.unreadable = False, False, None
        if mem.run_open and not mem.latched and mem.off_held >= CLOSE:
            mem.run_open, mem.on_seconds = False, 0.0

    def _read_back(self, rows):
        """An immediate read can still say on for a polled switch, so wait a little."""
        pending, last = list(rows), {}
        end = self.service.monotonic() + READBACK  # slow answers must not multiply the wait
        for attempt in range(READBACK + 1):
            for mem in list(pending):
                answered, state = self._try(self.ha.get_state, mem.target)
                if not answered:
                    pending.remove(mem)
                    last.pop(mem.ident, None)
                    continue
                last[mem.ident] = state
                if state == "off":
                    pending.remove(mem)
            if not pending or attempt == READBACK or self.service.monotonic() >= end:
                break
            self.service.sleep(1)
        for mem in rows:
            if mem.ident not in last:
                continue
            if last[mem.ident] == "off":
                self._seen_off(mem)
                continue
            if mem.lost:
                if last[mem.ident] != "on":
                    continue  # it has its own message, under the same notification id
                self._sight(mem, "on")  # it can be read after all
            mem.off_fails = min(MAX_FAILS, mem.off_fails + 1)
            if mem.off_fails >= MAX_FAILS:
                mem.off_failed = True  # said by _alarm, once the permits are posted

    def _write(self, row, mem):
        """Commit on a change, and every COMMIT seconds while time accrues.  False if it could not."""
        accruing = mem.run_open and not mem.last_off and mem.mono - mem.written_mono >= COMMIT
        if not (mem.dirty or accruing or mem.key() != mem.written):
            return True
        with self._write_lock:
            if self.service.stopping.is_set():
                return True  # stop() writes the last word
            return self._commit(mem)

    def _commit(self, mem):
        note = mem.note()
        try:
            self.store.guard_update(mem.ident, run_open=mem.run_open, on_seconds=mem.on_seconds,
                                    last_wall=max(0.0, mem.wall), last_off=mem.last_off, off_fails=mem.off_fails,
                                    off_failed=mem.off_failed, guard_note=note)
        except aw_store.StoreError as error:
            self.store_ok = False
            self._error("writing", error)
            return False
        mem.written, mem.written_mono, mem.dirty = mem.key(), mem.mono, False
        mem.stored_fails = (mem.off_fails, mem.off_failed)
        return True

    def _blind(self):
        """The store cannot be read: no permit, and turn off every heater this process knows of."""
        for mem in list(self._rows.values()):
            try:
                mem.advance(*self._now())
                self._try(self.ha.turn_off, mem.target)
                self._post(mem, 0)
            except Exception as error:
                self._error("turning off without a store", error)

    # -- the thread and stopping --------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._loop, name="aw-guard", daemon=True)
        self.thread.start()

    def _loop(self):
        ended = False
        try:
            while not self.service.stopping.is_set():
                try:
                    delay = self.tick()
                except Exception as error:
                    self._error("a cycle", error)
                    delay = self.retry_wait
                self.service.stopping.wait(delay)
            ended = True
        finally:
            if not ended:  # something no handler should catch: end the permits and say so
                self.dead = True
                LOG.error("guard: the thread stopped")
                for mem in list(self._rows.values()):
                    self._post(mem, 0)

    def stop(self):
        """For SIGTERM: permit 0, turn off what is on, confirm, commit.  Returns within stop_bound seconds.

        True only when every heater read off.  Otherwise the owner is told in the log and in Home Assistant."""
        self.service.stopping.set()
        deadline = time.monotonic() + self.stop_bound

        def left():
            return max(0.0, deadline - time.monotonic())

        if self._post_lock.acquire(timeout=min(left(), self.call_limit)):
            self._post_lock.release()  # any positive post already under way has finished
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(min(left(), 1.0))
        mono, wall = self._now()
        read = True
        try:
            for row in self.store.guarded_heaters():
                if row["id"] not in self._rows:
                    self._rows[row["id"]] = _Row(row, mono, wall)
        except aw_store.StoreError as error:
            self.store_ok = False
            self._error("reading while stopping", error)
            read = False
        confirmed, workers = {}, []
        for mem in list(self._rows.values()):
            worker = threading.Thread(target=self._stop_row, args=(mem, confirmed, deadline), daemon=True)
            worker.start()
            workers.append(worker)
        for worker in workers:
            worker.join(left())
        mono, wall = self._now()
        with self._write_lock:
            for mem in list(self._rows.values()):
                mem.advance(mono, wall)
                off = confirmed.get(mem.ident) is True
                if not off and confirmed.get(mem.ident) is False:
                    mem.run_open = True
                mem.last_off = off
                self._commit(mem)
        off = read and all(confirmed.get(mem.ident) is True for mem in list(self._rows.values()))
        if not off:
            LOG.error("guard: stopped without confirming that every heater is off; check the breaker")
        return off

    def _stop_row(self, mem, confirmed, deadline):
        try:
            self._post(mem, 0)
            answered, state = self._try(self.ha.get_state, mem.target)
            if state != "off":
                self._try(self.ha.turn_off, mem.target)
            tell_by = deadline - min(3.0, self.stop_bound / 4)  # time left to say that it did not work
            for _ in range(int(self.confirm_wait / 0.5) + 1):
                if state == "off" or time.monotonic() >= tell_by:
                    break
                self.service.sleep(0.5)
                answered, state = self._try(self.ha.get_state, mem.target)
            if state == "off":
                confirmed[mem.ident] = True
            elif answered and state == "on":
                confirmed[mem.ident] = False
            if state != "off":
                self._try(self.ha.notify, mem.automation_id, NOTIFY % mem.target)
        except Exception as error:
            self._error("stopping a row", error)
