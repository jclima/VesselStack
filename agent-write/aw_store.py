"""proposals.sqlite: proposals, their state transitions, expiry, submit limits and guard state.

Every change is one BEGIN IMMEDIATE transaction in a rollback journal with synchronous=EXTRA (FULL where
SQLite has no EXTRA).  No WAL: a damaged log there can be dropped silently, and with it a latch.  A file that cannot be read, or
that is not this store, raises StoreError and is never recreated or replaced: a lost store would lose
heater run-limit latches.
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import pathname2url

import aw_canonical
import aw_template

TTL = 900
MAX_PENDING = 5
MAX_PER_HOUR = 20
MAX_HEATERS = 3  # heater rows guarded at once: it bounds the guard cycle
AUTOMATION_PREFIX = "vesselstack_agent_"
ACTIVE = ("pending", "approved", "applied", "cleaning", "undoing")  # one row per target
GUARDED = ("approved", "applied", "cleaning", "undoing")            # config may exist in HA
UNFINISHED = ("approved", "cleaning", "undoing")                    # reconcile must finish these
EDGES = {
    "pending": ("approved", "rejected", "expired"),
    "approved": ("applied", "cleaning"),
    "applied": ("undoing",),
    "undoing": ("undone", "applied"),  # back to applied when off is not confirmed
    "cleaning": ("failed",),
}
TRANSITION_FIELDS = ("result", "automation_entity_id", "applied_config_sha256")
EXPECT_FIELDS = ("revision", "card_sha256", "payload_sha256")
GUARD_FIELDS = ("run_open", "on_seconds", "last_wall", "last_off", "off_fails", "off_failed", "guard_note")
BOOLEANS = ("run_open", "last_off", "off_failed")
WORD = re.compile(r"[a-z_]{0,40}")

# A change here must still accept the stores of earlier versions, also in aw_admin._check_objects.
SCHEMA = """
CREATE TABLE proposals(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
  target_entity TEXT NOT NULL, rendered_card_json TEXT NOT NULL, card_sha256 TEXT NOT NULL,
  snapshot_json TEXT NOT NULL, origin_json TEXT NOT NULL, submitter_uid INTEGER NOT NULL,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL,
  automation_id TEXT NOT NULL UNIQUE, automation_entity_id TEXT, applied_config_sha256 TEXT,
  applied_at REAL, undone_at REAL, result TEXT NOT NULL DEFAULT '',
  run_open INTEGER NOT NULL DEFAULT 0, on_seconds REAL NOT NULL DEFAULT 0, last_wall REAL NOT NULL DEFAULT 0,
  last_off INTEGER NOT NULL DEFAULT 0, off_fails INTEGER NOT NULL DEFAULT 0,
  off_failed INTEGER NOT NULL DEFAULT 0, latched_at REAL, guard_note TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX one_row_per_target ON proposals(target_entity)
  WHERE status IN ('pending','approved','applied','cleaning','undoing');
CREATE TABLE events(id INTEGER PRIMARY KEY, at REAL NOT NULL, proposal_id TEXT, op TEXT NOT NULL,
  peer_uid INTEGER, outcome TEXT NOT NULL);
PRAGMA user_version=1;
"""


class StoreError(Exception):
    """The store cannot be trusted.  Callers post no permit and refuse every write."""


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Store:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.RLock()
        self._db = None
        try:
            if not os.path.lexists(str(self.path)):
                self._create()
            self._open()
        except StoreError:
            self.close()
            raise
        except (sqlite3.Error, OSError, ValueError) as error:
            self.close()
            raise self._broken(type(error).__name__) from None

    def _broken(self, why):
        return StoreError("The proposal store cannot be used (%s). Move %s aside only after checking "
                          "heaters by hand." % (why, self.path))

    def _create(self):
        """Build the file complete, then link it into place, so a half-made store is never seen."""
        if any(os.path.lexists(str(self.path) + suffix) for suffix in ("-wal", "-journal")):
            raise self._broken("a log exists without its database")
        temporary = "%s.new-%s" % (self.path, secrets.token_hex(8))
        os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            os.chmod(temporary, 0o600)
            connection = sqlite3.connect(temporary, isolation_level=None)
            try:
                connection.execute("PRAGMA synchronous=FULL")
                connection.executescript("BEGIN;" + SCHEMA + "COMMIT;")
            finally:
                connection.close()
            self._fsync(temporary)
            try:
                os.link(temporary, str(self.path))
            except FileExistsError:
                pass  # another process made it first
            self._fsync(str(self.path.parent))
        finally:
            os.unlink(temporary)

    @staticmethod
    def _fsync(path):
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _open(self):
        if not self.path.is_file() or self.path.stat().st_size == 0:
            raise self._broken("empty or not a file")
        mode = self.path.stat().st_mode & 0o7777
        if mode & ~0o600:
            os.chmod(str(self.path), mode & 0o600)  # only ever tighten
        uri = "file:%s?mode=rw" % pathname2url(str(self.path.resolve()))
        self._db = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        if self._db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise self._broken("not a version 1 store")
        if [r[0] for r in self._db.execute("PRAGMA quick_check")] != ["ok"]:
            raise self._broken("damaged")
        names = {r[0] for r in self._db.execute("SELECT name FROM sqlite_master")}
        if not {"proposals", "events", "one_row_per_target"} <= names:
            raise self._broken("tables are missing")
        if self._db.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise self._broken("the journal mode cannot be set")
        self._db.execute("PRAGMA synchronous=EXTRA")
        if self._db.execute("PRAGMA synchronous").fetchone()[0] != 3:
            self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA foreign_keys=ON")

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def pragma(self, name):
        if name not in ("journal_mode", "synchronous", "foreign_keys"):
            raise ValueError(name)
        with self._lock:
            return self._db.execute("PRAGMA " + name).fetchone()[0]

    @contextmanager
    def _tx(self):
        with self._lock:
            if self._db is None:
                raise self._broken("closed")
            try:
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    yield self._db
                    self._db.execute("COMMIT")
                except BaseException:
                    if self._db.in_transaction:
                        self._db.execute("ROLLBACK")
                    raise
            except sqlite3.Error as error:
                raise self._broken(type(error).__name__) from None

    def _log(self, db, op, outcome, proposal_id=None, peer_uid=None):
        db.execute("INSERT INTO events(at, proposal_id, op, peer_uid, outcome) VALUES(?,?,?,?,?)",
                   (self.clock(), proposal_id, str(op)[:40], peer_uid, str(outcome)[:40]))

    def _expire(self, db):
        now = self.clock()
        for row in db.execute("SELECT id FROM proposals WHERE status='pending' AND expires_at<=?",
                              (now,)).fetchall():
            db.execute("UPDATE proposals SET status='expired' WHERE id=?", (row[0],))
            self._log(db, "expire", "expired", row[0])

    def _row(self, row):
        try:
            value = dict(row)
            value["payload"] = json.loads(value.pop("payload_json"))
            value["card"] = json.loads(value.pop("rendered_card_json"))
            value["snapshot"] = json.loads(value.pop("snapshot_json"))
            value["origin"] = json.loads(value.pop("origin_json"))
            intact = (aw_canonical.sha(value["payload"]) == value["payload_sha256"]
                      and aw_canonical.sha(value["card"]["fixed"]) == value["card_sha256"]
                      and value["payload"]["target_entity"] == value["target_entity"])
        except (ValueError, KeyError, TypeError):
            intact = False
        if not intact:
            raise self._broken("a stored record was altered")
        for name in BOOLEANS:
            value[name] = bool(value[name])
        value["restored_latch"] = False
        return value

    def _select(self, where="", args=(), limit=None, first=""):
        sql = "SELECT * FROM proposals %s ORDER BY %screated_at DESC, rowid DESC" % (where, first)
        if limit is not None:
            sql += " LIMIT %d" % int(limit)
        with self._tx() as db:
            self._expire(db)
            rows = [self._row(row) for row in db.execute(sql, args).fetchall()]
            for row in rows:
                if row["latched_at"] is not None:
                    row["restored_latch"] = self._latched_by_restore(db, row["id"])
            return rows

    @staticmethod
    def _latched_by_restore(db, ident):
        """Why it is off, from the events: it outlives guard_note, which holds one word."""
        last = db.execute("SELECT outcome FROM events WHERE proposal_id=? AND op IN ('latch','reset_limit') "
                          "ORDER BY id DESC LIMIT 1", (ident,)).fetchone()
        return bool(last) and last[0] == "restored"

    # -- reads ----------------------------------------------------------------
    def get(self, ident):
        rows = self._select("WHERE id=?", (ident,))
        return rows[0] if rows else None

    def active_for(self, target):
        """The one row that uses this switch, or None."""
        rows = self._select("WHERE target_entity=? AND status IN (%s)" % ",".join("?" * len(ACTIVE)),
                            (target,) + ACTIVE)
        return rows[0] if rows else None

    def list(self, status=None, limit=50):
        """Newest first, but guarded rows (applied among them) come before the rest, so a limit drops
        history and not an automation that exists."""
        if status is None:
            live = ",".join("'%s'" % name for name in GUARDED)  # fixed words from this file
            return self._select(limit=limit, first="status NOT IN (%s), " % live)
        return self._select("WHERE status=?", (status,), limit)

    def unfinished(self):
        return self._select("WHERE status IN (%s) OR (status='applied' AND result='restored')"
                            % ",".join("?" * len(UNFINISHED)), UNFINISHED)

    def clear_restored(self, ident):
        """An applied row from a restored store was found in Home Assistant."""
        with self._tx() as db:
            db.execute("UPDATE proposals SET result='' WHERE id=? AND status='applied' AND result='restored'",
                       (ident,))

    def misfiled(self):
        """Applied rows filed as "other" though they act on a temperature: stored before that was refused."""
        def wrong(row):
            payload = row["payload"]
            sensor = (row["snapshot"].get("sensor") or {}) if isinstance(row["snapshot"], dict) else {}
            return (payload.get("target_kind") != "heater" and aw_template.temperature_like(
                payload.get("unit"), sensor.get("device_class"),
                str(payload.get("sensor_entity") or "").split(".", 1)[-1], sensor.get("name")))

        return [row for row in self._select("WHERE status='applied'") if wrong(row)]

    def flag_result(self, ident, result):
        """Note something about an applied row that stays applied."""
        if not WORD.fullmatch(result):
            raise ValueError("result must be a fixed word")
        with self._tx() as db:
            db.execute("UPDATE proposals SET result=? WHERE id=? AND status='applied'", (result, ident))

    def check(self, history):
        """Read what the service and `vesselstackctl agent-write` read: the newest `history` rows and every
        guarded one.  StoreError if any of them was altered or cannot be read."""
        self.list(limit=history)
        self._select("WHERE status IN (%s)" % ",".join("?" * len(GUARDED)), GUARDED)

    def pending_unstated(self, payload_sha256):
        """What an identical pending proposal was already reported as not given."""
        rows = self._select("WHERE status='pending' AND payload_sha256=?", (payload_sha256,))
        return list(rows[0]["origin"].get("unstated") or []) if rows else []

    def forget(self, ident):
        """The owner switched the load off at the breaker and gives up on the row.  False if there is none.

        Only `vesselstackctl agent-write forget` calls this; no socket operation does."""
        with self._tx() as db:
            marks = ",".join("?" * len(GUARDED))
            found = db.execute("SELECT status FROM proposals WHERE id=? AND status IN (%s)" % marks,
                               [ident] + list(GUARDED)).fetchone()
            if not found:
                return False
            status = "failed" if found[0] in ("approved", "cleaning") else "undone"
            db.execute("UPDATE proposals SET status=?, result='forgotten', undone_at=? WHERE id=?",
                       (status, self.clock(), ident))
            self._log(db, "forget", "forgotten", ident, 0)
            return True

    def guarded_heaters(self):
        rows = self._select("WHERE status IN (%s)" % ",".join("?" * len(GUARDED)), GUARDED)
        return [row for row in rows if row["payload"].get("target_kind") == "heater"]

    def events(self, limit=100):
        with self._tx() as db:
            return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))]

    def log_event(self, op, outcome, proposal_id=None, peer_uid=None):
        with self._tx() as db:
            self._log(db, op, outcome, proposal_id, peer_uid)

    # -- proposals ------------------------------------------------------------
    def add_pending(self, payload, card, snapshot, origin, submitter_uid, kind="threshold_switch"):
        """Insert a pending row, or return the identical pending one.  The payload is already validated."""
        payload_sha = aw_canonical.sha(payload)
        values = {"kind": kind, "payload_json": aw_canonical.canonical(payload).decode("utf-8"),
                  "payload_sha256": payload_sha, "target_entity": payload["target_entity"],
                  "rendered_card_json": aw_canonical.canonical(card).decode("utf-8"),
                  "card_sha256": aw_canonical.sha(card["fixed"]),
                  "snapshot_json": aw_canonical.canonical(snapshot).decode("utf-8"),
                  "origin_json": aw_canonical.canonical(origin).decode("utf-8"),
                  "submitter_uid": int(submitter_uid)}
        with self._tx() as db:
            self._expire(db)
            same = db.execute("SELECT * FROM proposals WHERE status='pending' AND payload_sha256=?",
                              (payload_sha,)).fetchone()
            if same:
                old = self._row(same)
                if set(origin.get("unstated") or ()) <= set(old["origin"].get("unstated") or ()):
                    return old
                # A warning can be added to a waiting proposal, never taken away.
                db.execute("UPDATE proposals SET rendered_card_json=?, card_sha256=?, origin_json=?, "
                           "revision=revision+1 WHERE id=?",
                           (values["rendered_card_json"], values["card_sha256"], values["origin_json"], old["id"]))
                self._log(db, "rerender", "pending", old["id"])
                return self._row(db.execute("SELECT * FROM proposals WHERE id=?", (old["id"],)).fetchone())
            now = self.clock()
            pending = db.execute("SELECT COUNT(*) FROM proposals WHERE status='pending'").fetchone()[0]
            recent = db.execute("SELECT COUNT(*) FROM proposals WHERE created_at>?", (now - 3600,)).fetchone()[0]
            if pending >= MAX_PENDING:
                raise Refused("too_many", "Too many proposals are waiting. Approve or reject one first.")
            if recent >= MAX_PER_HOUR:
                raise Refused("too_many", "Too many proposals in the last hour. Try again later.")
            ident = secrets.token_hex(16)
            values.update(id=ident, created_at=now, expires_at=now + TTL, revision=1, status="pending",
                          automation_id=AUTOMATION_PREFIX + ident[:12])
            try:
                db.execute("INSERT INTO proposals(%s) VALUES(%s)"
                           % (",".join(values), ",".join("?" * len(values))), tuple(values.values()))
            except sqlite3.IntegrityError:
                raise Refused("target_busy", "Another proposal or automation already uses that switch.") from None
            self._log(db, "submit", "pending", ident, int(submitter_uid))
            return self._row(db.execute("SELECT * FROM proposals WHERE id=?", (ident,)).fetchone())

    def transition(self, ident, source, target, *, expect=None, op="transition", peer_uid=None, **fields):
        """Move one row along an allowed edge.  False when it is not (or no longer) as the caller saw it."""
        if target not in EDGES.get(source, ()):
            raise ValueError("no such transition: %s to %s" % (source, target))
        expect = dict(expect or {})
        if set(fields) - set(TRANSITION_FIELDS) or set(expect) - set(EXPECT_FIELDS):
            raise ValueError("field not allowed in a transition")
        if not WORD.fullmatch(fields.get("result", "")):
            raise ValueError("result must be a fixed word")
        fields["status"] = target
        sets = ["%s=?" % name for name in fields]
        args = list(fields.values())
        if target == "applied":
            sets.append("applied_at=COALESCE(applied_at, ?)")
            args.append(self.clock())
        if target == "undone":
            sets.append("undone_at=?")
            args.append(self.clock())
        where = ["id=?", "status=?"] + ["%s=?" % name for name in expect]
        args += [ident, source] + list(expect.values())
        with self._tx() as db:
            self._expire(db)
            if source == "pending" and target == "approved":
                self._heater_cap(db, ident)
            moved = db.execute("UPDATE proposals SET %s WHERE %s" % (", ".join(sets), " AND ".join(where)),
                               args).rowcount == 1
            if moved:
                self._log(db, op, target, ident, peer_uid)
            return moved

    def _heater_cap(self, db, ident):
        """Inside the approving transaction, so that two approvals cannot both take the last place."""
        def heater(text):
            try:
                return json.loads(text).get("target_kind") == "heater"
            except (ValueError, AttributeError):
                raise self._broken("a stored record was altered") from None

        row = db.execute("SELECT payload_json FROM proposals WHERE id=? AND status='pending'", (ident,)).fetchone()
        if row is None or not heater(row[0]):
            return
        guarded = db.execute("SELECT payload_json FROM proposals WHERE status IN (%s)"
                             % ",".join("?" * len(GUARDED)), GUARDED).fetchall()
        if sum(heater(other[0]) for other in guarded) >= MAX_HEATERS:
            raise Refused("too_many", "VesselStack watches at most three heaters. Remove one first.")

    def rerender(self, ident, revision, card, snapshot):
        """Replace the card of a still pending row and bump its revision.  The expiry does not move."""
        with self._tx() as db:
            self._expire(db)
            done = db.execute(
                "UPDATE proposals SET rendered_card_json=?, card_sha256=?, snapshot_json=?, revision=revision+1 "
                "WHERE id=? AND status='pending' AND revision=?",
                (aw_canonical.canonical(card).decode("utf-8"), aw_canonical.sha(card["fixed"]),
                 aw_canonical.canonical(snapshot).decode("utf-8"), ident, revision)).rowcount == 1
            if done:
                self._log(db, "rerender", "pending", ident)
            return done

    # -- guard state --------------------------------------------------------
    def _guarded_update(self, db, ident, assignment, args, extra=""):
        marks = ",".join("?" * len(GUARDED))
        return db.execute("UPDATE proposals SET %s WHERE id=? AND status IN (%s) %s" % (assignment, marks, extra),
                          list(args) + [ident] + list(GUARDED)).rowcount == 1

    def guard_update(self, ident, **fields):
        """Commit one guard observation.  It cannot set or clear the latch."""
        if not fields or set(fields) - set(GUARD_FIELDS):
            raise ValueError("not a guard field")
        for name in ("on_seconds", "last_wall", "off_fails"):
            if name in fields and not (math.isfinite(fields[name]) and fields[name] >= 0):
                raise ValueError("%s must be a finite number, zero or more" % name)
        if not WORD.fullmatch(fields.get("guard_note", "")):
            raise ValueError("guard_note must be a fixed word")
        with self._tx() as db:
            return self._guarded_update(db, ident, ", ".join("%s=?" % n for n in fields), fields.values())

    def latch(self, ident):
        """Latch off at the run limit.  The first latch time is kept."""
        with self._tx() as db:
            done = self._guarded_update(db, ident, "latched_at=COALESCE(latched_at, ?)", [self.clock()])
            if done:
                self._log(db, "latch", "latched", ident)
            return done

    def reset_limit(self, ident, peer_uid=None):
        with self._tx() as db:
            done = self._guarded_update(db, ident, "latched_at=NULL, run_open=0, on_seconds=0, guard_note="
                                        "CASE WHEN guard_note IN ('lost','off_failed') THEN guard_note ELSE '' END", [],
                                        "AND latched_at IS NOT NULL")
            if done:
                self._log(db, "reset_limit", "reset", ident, peer_uid)
            return done
