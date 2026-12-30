"""The electric heaters the owner allows automations to run: allowed-heaters.json.

The write service is the only reader and writer.  No list, or one that cannot be read, allows nothing and
is never deleted.  Readers take no lock: every change swaps in a new mapping.

`lock` guards memory and is held briefly; `_disk` is held while the file is written.  The disk lock comes
first: a thread holding `lock`, a row lock or Guard._post_lock never waits for it, and the guard never does.
Otherwise a row lock comes first, then at most one of `lock` and Guard._post_lock.  The proposal store's own
lock may be taken inside `lock`.

Whether a device was lately seen to be the recorded one is kept in memory only, for each entry: without it a
heater is allowed but gets no permit.  Each finding against a switch's device is counted, so that a look which
began before one can neither confirm nor release it.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import stat
import threading
import time

import aw_ha
import aw_template

LOG = logging.getLogger("vesselstack.agent_write")
MAX_ALLOWED = 12
MAX_BYTES = 65536
MAX_ID = 255
MAX_NAME = 80
CONFIRMED_FOR = 900  # a look at the device counts towards permits for this long
KEYS = {"entity_id", "device_id", "name", "allowed_at", "changed"}


def valid_switch(value):
    return isinstance(value, str) and len(value) <= MAX_ID and aw_ha.SWITCH.fullmatch(value) is not None


def _valid(entry):
    if not isinstance(entry, dict) or set(entry) != KEYS:
        return False
    device, allowed_at = entry["device_id"], entry["allowed_at"]
    return (valid_switch(entry["entity_id"])
            and (device is None or isinstance(device, str) and 0 < len(device) <= MAX_ID)
            and isinstance(entry["name"], str) and aw_template.clean(entry["name"]) == entry["name"]
            and type(allowed_at) in (int, float) and math.isfinite(allowed_at)
            and type(entry["changed"]) is bool)


class NotSaved(OSError):
    def __init__(self, replaced, kept=False):
        super().__init__("the list of allowed heaters was not saved")
        self.replaced = replaced  # the new file may be what the next start reads
        self.kept = kept          # and it could not be put back


class AllowList:
    """`path` None is a list that is always empty and cannot be written."""

    def __init__(self, path, clock=time.time):
        self.clock = clock  # the wall clock, which dates a confirmation beside the monotonic one
        self.path = None if path is None else str(path)
        self.lock = threading.RLock()
        self._disk = threading.Lock()
        self._entries = {}  # entity id: entry.  Never changed in place, like the two below.
        self._held = {}  # in memory only: entity id: True when another device was reported, False when none
        self._confirmed = {}  # in memory only: entity id: (entry, monotonic and wall time its device was seen)
        self._doubts = {}  # in memory only: entity id: findings against its device.  Never reset
        self._damaged = False
        self._version = self._saved = 0  # of the list in memory, and of the one the file is known to hold
        self.removals = 0  # calls to drop(): an allow that began before one must not add anything
        self.writer = None  # the thread writing behind the caller's back
        self._wanted = False  # it has been asked for and not yet begun
        if self.path is not None:
            self._load()

    def _load(self):
        try:
            found = os.lstat(self.path)
        except FileNotFoundError:
            return
        except OSError:
            return self._bad()
        try:
            if not stat.S_ISREG(found.st_mode) or found.st_size > MAX_BYTES:
                return self._bad()
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as handle:
                data = handle.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                return self._bad()
            value = json.loads(data.decode("utf-8"))
            if not (isinstance(value, dict) and set(value) == {"version", "heaters"}
                    and type(value["version"]) is int and value["version"] == 1
                    and isinstance(value["heaters"], list) and len(value["heaters"]) <= MAX_ALLOWED
                    and all(_valid(entry) for entry in value["heaters"])):
                return self._bad()
            entries = {entry["entity_id"]: entry for entry in value["heaters"]}
            if len(entries) != len(value["heaters"]):
                return self._bad()
        except Exception:  # whatever is wrong with it, the service starts and the guard runs
            return self._bad()
        self._entries = entries

    def _bad(self):
        self._damaged = True
        LOG.error("the list of allowed heaters cannot be read; no heater is allowed")

    # -- reads, without a lock --------------------------------------------------
    @property
    def state(self):
        return "error" if self._damaged else "unsaved" if self._saved != self._version else "ok"

    def entry(self, entity_id):
        """The stored entry, or None.  A later change replaces it, so `is` tells whether it still holds."""
        return self._entries.get(entity_id)

    def entries(self):
        return [entry for _, entry in sorted(self._entries.items())]

    def listed(self, entity_id):
        return entity_id in self._entries

    def held(self, entity_id):
        return entity_id in self._held

    def held_for_another_device(self, entity_id):
        return self._held.get(entity_id, False)

    def allows(self, entity_id):
        entry = self._entries.get(entity_id)
        return entry is not None and not entry["changed"] and entity_id not in self._held

    def permits(self, entity_id, now):
        """Allowed, and its device seen lately enough, by both clocks, for a positive permit.  The monotonic
        clock stops while the computer is suspended; the wall clock can be set."""
        entry, seen = self._entries.get(entity_id), self._confirmed.get(entity_id)
        return (self.allows(entity_id) and seen is not None and seen[0] is entry
                and now - seen[1] <= CONFIRMED_FOR and 0 <= self.clock() - seen[2] <= CONFIRMED_FOR)

    def doubts(self, entity_id):
        """A look reads this before it asks, and confirms or releases only if it has not moved."""
        return self._doubts.get(entity_id, 0)

    # -- memory only ------------------------------------------------------------
    def confirm(self, entity_id, entry, seen, wall=None):
        """`seen` and `wall`: the two clocks when the look that matched the entry began."""
        with self.lock:
            if entry is not None and self._entries.get(entity_id) is entry:
                wall = self.clock() if wall is None else wall
                self._confirmed = dict(self._confirmed, **{entity_id: (entry, seen, wall)})

    def hold(self, entity_id, other=False, entry=None):
        """With `entry`, only while that is still the one listed."""
        with self.lock:
            if entry is None or self._entries.get(entity_id) is entry:
                self._doubts[entity_id] = self.doubts(entity_id) + 1
                self._held = dict(self._held, **{entity_id: other})

    def release(self, entity_id):
        with self.lock:
            self._held = {name: other for name, other in self._held.items() if name != entity_id}

    def drop(self, entity_id):
        """Stop allowing, in memory.  flush() writes it."""
        with self.lock:
            self.removals += 1
            if entity_id in self._entries:
                self._entries = {name: entry for name, entry in self._entries.items() if name != entity_id}
                self.release(entity_id)
                self._version += 1

    def change(self, entity_id, entry=None):
        """Mark the entry changed, in memory.  With `entry`, only while that is still the one listed."""
        with self.lock:
            found = self._entries.get(entity_id)
            if found is not None and (entry is None or found is entry):
                self._doubts[entity_id] = self.doubts(entity_id) + 1
                if not found["changed"]:
                    self._entries = dict(self._entries, **{entity_id: dict(found, changed=True)})
                    self._version += 1

    def remove_leftovers(self):
        """At start: copies of the list that a write which never finished left beside it."""
        if self.path is None:
            return
        folder, name = os.path.split(os.path.abspath(self.path))
        unfinished = re.compile(re.escape(name) + r"\.new-[0-9a-f]{16}")
        try:
            with os.scandir(folder) as found:
                for item in found:
                    if unfinished.fullmatch(item.name) and item.is_file(follow_symlinks=False):
                        os.unlink(item.path)
        except OSError:
            LOG.error("an unfinished copy of the list of allowed heaters could not be removed")

    # -- changes that are written -------------------------------------------------
    def _write(self, entries):
        if self.path is None:
            raise NotSaved(False)
        data = json.dumps({"version": 1, "heaters": [entries[name] for name in sorted(entries)]},
                          allow_nan=False).encode("utf-8")
        temporary = "%s.new-%s" % (self.path, secrets.token_hex(8))
        replaced = False
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            replaced = True
            directory = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            raise NotSaved(replaced) from None
        finally:
            if not replaced:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def add(self, entity_id, device_id, name, now, seen=None, check=None, wall=None):
        """Saved first, then in memory: OSError means nothing is allowed by this process.

        `check`, run under `lock` before the write and again before the entry takes effect, raises to refuse.
        NotSaved.kept: the file may hold the new entry all the same, so a restart may allow it."""
        entry = {"entity_id": entity_id, "device_id": device_id, "name": name, "allowed_at": now, "changed": False}
        if not _valid(entry):
            raise ValueError("not an allowed heater entry")
        with self._disk:
            with self.lock:
                if check:
                    check()
                before, entries = self._version, dict(self._entries, **{entity_id: entry})
                if len(entries) > MAX_ALLOWED:
                    raise ValueError("too many allowed heaters")
            try:
                self._write(entries)
            except NotSaved as error:
                if error.replaced:
                    self._put_back()
                raise
            try:
                with self.lock:
                    if check:
                        check()
                    moved = self._version != before
                    # Only this entry: others may have been dropped or marked while the file was written.
                    self._entries = dict(self._entries, **{entity_id: entry})
                    self.release(entity_id)
                    if seen is not None:
                        self.confirm(entity_id, entry, seen, wall)
                    self._damaged = False
                    self._version += 1
                    if not moved:
                        self._saved = self._version
            except BaseException:
                self._put_back()
                raise
            self._flush()
        return entry

    def _put_back(self):
        """The file may hold an entry that memory does not: write memory again.  The caller holds `_disk`."""
        with self.lock:
            self._damaged = False
            self._version += 1
        if not self._flush():
            raise NotSaved(True, kept=True)

    def _flush(self):
        """Write memory until the file agrees.  The caller holds `_disk`, so an older list never lands on a
        newer one.  A damaged file is left as it is."""
        while True:
            with self.lock:
                if self._damaged or self._saved == self._version:
                    return not self._damaged
                version, entries = self._version, self._entries
            try:
                self._write(entries)
            except OSError:
                LOG.error("the list of allowed heaters could not be saved")
                return False
            with self.lock:
                self._saved = version

    def flush(self):
        """Write what is waiting, after any write under way.  True when the file agrees."""
        with self._disk:
            return self._flush()

    def flush_soon(self, wait=-1):
        """The same on another thread, for callers that must not wait for a disk.  `wait` bounds the wait for
        `lock`; 0 does not wait at all, and what is left unasked is asked for again by a later call."""
        if self._damaged or self._saved == self._version or not self.lock.acquire(timeout=wait):
            return
        try:
            self._wanted = True
            if self.writer is not None:
                return  # it looks at `_wanted` again before it ends
            writer = threading.Thread(target=self._write_behind, name="aw-heaters", daemon=True)
            try:
                writer.start()
            except RuntimeError:
                LOG.error("the list of allowed heaters could not be saved")
                return
            self.writer = writer  # it cannot clear this before we leave `lock`
        finally:
            self.lock.release()

    def _write_behind(self):
        ended = False
        try:
            while not ended:
                with self.lock:
                    ended, self._wanted = not self._wanted, False
                    if ended:
                        self.writer = None
                if not ended:
                    self.flush()  # once for each request, so a disk that fails is not tried in a loop
        finally:
            if not ended:
                with self.lock:
                    self.writer = None

    def remove(self, entity_id):
        """drop() and flush().  True when the file agrees; otherwise a later flush tries again."""
        self.drop(entity_id)
        return self.flush()

    def mark_changed(self, entity_id):
        self.change(entity_id)
        return self.flush()
