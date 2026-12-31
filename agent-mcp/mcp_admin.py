#!/usr/bin/env python3
"""The root helper that creates, lists and removes client tokens for the local MCP adapter.

    mcp_admin.py add NAME [--days 30|90|365] [--json]
    mcp_admin.py list [--json]
    mcp_admin.py revoke ID|NAME [--json]
    mcp_admin.py revoke-all [--json]
    mcp_admin.py prune [--json]

The token is made here and written once to standard output by `add`.  It is never an argument, never stored
and never logged; no message repeats what was typed.  Exit codes: 0 done, 1 refused, 2 usage,
3 the store is damaged or cannot be written, 4 not root or the service group is missing.

Stdlib only.  Turning MCP on or off is not this helper's business: the caller refuses `add` while it is off.
"""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import sys
import time
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcp_clients as store  # noqa: E402

GROUP = "vesselstack-agent"
SERVICE_USER = "vesselstack-agent"
EARLIEST = 1767225600          # 2026-01-01: a clock before this has not been set
KEEP_REMOVED = 30 * store.DAY
USAGE = ("Usage: mcp_admin.py add NAME [--days 30|90|365] | list | revoke ID|NAME | revoke-all | prune"
         "  (each takes --json)")


class Stop(Exception):
    def __init__(self, code: str, message: str, status: int = 1):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


DAMAGED = ("damaged", "The list of connected apps cannot be used. Remove all connected apps to replace it: "
           "mcp_admin.py revoke-all. Nothing was changed.", 3)
UNWRITABLE = ("unwritable", "The list of connected apps could not be written. Nothing was changed.", 3)
NOT_REMOVED = ("not_removed", "The list of connected apps could not be written, so that app's key still works. "
               "Remove all connected apps: mcp_admin.py revoke-all", 3)
NOT_REMOVED_BLOCKED = ("not_removed_blocked", "The list of connected apps could not be written, so it still has to be "
                       "cleaned up. No key works now. Free some disk space, then remove all connected apps: "
                       "mcp_admin.py revoke-all", 3)
NOT_REMOVED_ALL = ("not_removed_all", "The connected apps could not be removed, so their keys still work. Turn "
                   "connected apps off, free some disk space, then remove all connected apps again.", 3)
# What revoke-all says when the list could not be rewritten.
MARKED = ("The list could not be rewritten, so every app is marked to be removed. No token is accepted now. Free "
          "some disk space, then remove all connected apps again before you add one.")
DELETED = "Removed every connected app by deleting the list, which could not be rewritten. No token is accepted now."


class Admin:
    """`uid` and `gid` own what is written; -1 leaves them alone (tests)."""

    def __init__(self, directory: str = store.STORE_DIR, state_directory: str = store.STATE_DIR,
                 uid: int = 0, gid: int = -1, state_uids=None, wall=time.time):
        self.path = os.path.join(directory, store.STORE_NAME)
        self.lock_path = os.path.join(directory, "lock")
        self.last_used_path = os.path.join(state_directory, store.LAST_USED_NAME)
        self.clock_path = os.path.join(state_directory, store.CLOCK_NAME)
        self.uid, self.gid, self.wall = uid, gid, wall
        self.owner_uids = {os.geteuid() if uid == -1 else uid}
        self.state_uids = set(state_uids or ())

    # -- the file ---------------------------------------------------------------
    @contextmanager
    def _locked(self):
        try:
            handle = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError:
            raise Stop(*UNWRITABLE) from None
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            os.close(handle)

    @staticmethod
    def _new_epoch() -> str:
        return secrets.token_hex(8)

    def _load(self):
        """(epoch, records)."""
        try:
            return store.parse_store(store.read_safely(self.path, self.owner_uids, store.STORE_CAP))
        except FileNotFoundError:
            return self._new_epoch(), []
        except store.StoreError:
            raise Stop(*DAMAGED) from None

    def _save(self, epoch: str, records: list) -> None:
        data = json.dumps({"version": 1, "epoch": epoch, "clients": records}, separators=(",", ":")).encode()
        try:
            store.write_atomically(self.path, data, 0o640, self.uid, self.gid)
        except OSError:
            raise Stop(*UNWRITABLE) from None

    def _current(self, records: list, now: int) -> list:
        """Without the entries removed or expired more than 30 days ago."""
        return [r for r in records
                if now - (r["revoked"] if r["revoked"] is not None else r["expires"]) < KEEP_REMOVED]

    def _now(self, records: list) -> int:
        return max(int(self.wall()), store.newest_created(records))

    def _seen(self, epoch: str) -> int:
        """The latest time the adapter has seen in this epoch.  Its file is untrusted: it can only make
        `add` refuse or `list` say expired."""
        latest, its_epoch = store.read_mark(self.clock_path, self.state_uids)
        return latest if its_epoch == epoch else 0

    def _last_used(self) -> dict:
        """The adapter's file, read as untrusted data."""
        try:
            data = json.loads(store.read_safely(self.last_used_path, self.state_uids, store.STORE_CAP))
            return {key: value for key, value in data.items() if type(value) is int and 0 <= value < 2 ** 40}
        except (OSError, store.StoreError, ValueError, AttributeError, RecursionError):
            return {}

    @staticmethod
    def _public(record: dict, now: int, last_used: dict) -> dict:
        status = "revoked" if record["revoked"] is not None else "expired" if now >= record["expires"] else "active"
        return {"id": record["id"], "name": record["name"], "created": record["created"],
                "expires": record["expires"], "revoked": record["revoked"], "status": status,
                "last_used": last_used.get(record["id"])}

    # -- commands ---------------------------------------------------------------
    def add(self, name: str, days: int = store.DEFAULT_DAYS):
        """(public record, token).  The token exists nowhere else afterwards."""
        if not (isinstance(name, str) and store.NAME.fullmatch(name)) or name != name.strip() \
                or store.CLIENT_ID.fullmatch(name) or "vsmcp_" in name:
            raise Stop("bad_name", "Use a name of 1 to 40 letters, digits, spaces, dots, dashes or underscores, "
                       "starting with a letter or digit, and not eight hexadecimal digits. Nothing was changed.")
        if days not in store.EXPIRY_DAYS:
            raise Stop("bad_days", "Choose 30, 90 or 365 days. Nothing was changed.")
        with self._locked():
            if store.removal_pending(os.path.dirname(self.path)):
                raise Stop("pending", "Every connected app still has to be removed, because an earlier removal did "
                           "not finish. Remove all connected apps first. Nothing was changed.")
            epoch, records = self._load()
            wall = int(self.wall())
            latest = max(store.newest_created(records), self._seen(epoch))
            if wall < EARLIEST or wall + store.CLOCK_SKEW < latest:
                raise Stop("clock", "The boat's clock looks wrong. Set the time, or remove all connected apps, "
                           "then try again. Nothing was changed.")
            now = self._now(records)
            records = self._current(records, now)
            active = [r for r in records if r["revoked"] is None and now < r["expires"]]
            if any(r["name"].lower() == name.lower() for r in active):
                raise Stop("duplicate", "An app with that name is already connected. Nothing was changed.")
            if len(active) >= store.MAX_ACTIVE:
                raise Stop("limit", "Eight apps are already connected. Remove one first. Nothing was changed.")
            while len(records) >= store.MAX_RECORDS:  # only removed and expired ones can be this many
                records.remove(next(r for r in records if r not in active))
            used = {r["id"] for r in records}
            ident = secrets.token_hex(4)
            while ident in used:
                ident = secrets.token_hex(4)
            secret = secrets.token_urlsafe(32)
            record = {"id": ident, "name": name, "sha256": store.digest(secret), "created": wall,
                      "expires": wall + days * store.DAY, "revoked": None}
            self._save(epoch, records + [record])
        return self._public(record, now, {}), "vsmcp_%s_%s" % (ident, secret)

    def list(self) -> list:
        epoch, records = self._load()
        now, last_used = self._now(records), self._last_used()
        judged = max(now, self._seen(epoch))
        rows = [self._public(r, judged, last_used) for r in self._current(records, now)]
        if store.removal_pending(os.path.dirname(self.path)):  # no key is accepted, so none is called active
            rows = [dict(r, status="blocked") if r["status"] == "active" else r for r in rows]
        return rows

    def revoke(self, reference: str) -> dict:
        """By id, or by the name of an app that is not removed yet."""
        try:
            with self._locked():
                epoch, records = self._load()
                now = self._now(records)
                found = [r for r in records if r["id"] == reference and r["revoked"] is None] or \
                        [r for r in records if r["name"].lower() == reference.lower() and r["revoked"] is None]
                if not found:
                    raise Stop("not_found", "No connected app has that name or id. Nothing was changed.")
                for record in found:  # an expired and a new app may share a name
                    record["revoked"], record["sha256"] = now, ""
                self._save(epoch, records)
        except Stop as stop:
            if stop.code != UNWRITABLE[0]:
                raise
            blocked = store.removal_pending(os.path.dirname(self.path))
            raise Stop(*(NOT_REMOVED_BLOCKED if blocked else NOT_REMOVED)) from None
        return self._public(found[-1], now, {})

    def revoke_all(self) -> int:
        """Leaves a store that accepts nothing, replacing a damaged one, under a new epoch.  When that cannot
        be written, `outcome` says what stops the keys instead: "marked" or "deleted"."""
        self.outcome, count = "removed", 0
        try:
            with self._locked():
                try:
                    count = self._replace_all()
                except Stop:
                    self.outcome = self._block_all()
        except Stop:  # not even the lock file could be opened
            self.outcome = self._block_all()
        if self.outcome is None:
            raise Stop(*NOT_REMOVED_ALL)
        return count

    def _replace_all(self) -> int:
        try:
            records = self._load()[1]
        except Stop:
            records = []
        now = self._now(records)
        live = [r for r in records if r["revoked"] is None]
        for record in live:
            record["revoked"], record["sha256"] = now, ""
        self._save(self._new_epoch(), records)
        self._removed_all()
        return len(live)

    def _block_all(self) -> str | None:
        """Without space for a new list: the marker the adapter honours, else no list.  Both are made inside the
        opened folder, so that neither goes through a link."""
        try:
            folder = os.open(os.path.dirname(self.path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            try:
                os.close(os.open(store.BLOCK_MARKER, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o600, dir_fd=folder))
                os.fsync(folder)
                return "marked"
            except OSError:
                pass
            try:
                os.unlink(store.STORE_NAME, dir_fd=folder)
                os.fsync(folder)
            except FileNotFoundError:
                pass
            except OSError:
                return None
            return "deleted"
        finally:
            os.close(folder)

    def _removed_all(self) -> None:
        """After the new list is on disk.  The marker of a passphrase change goes only when no change is running:
        a running one holds CHANGE_LOCK and clears its own marker.  It is never waited for.  The block goes
        last."""
        folder = os.path.dirname(self.path)
        handle = None
        try:
            try:
                handle = os.open(os.path.join(folder, store.CHANGE_LOCK),
                                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                markers = (store.REMOVE_MARKER, store.BLOCK_MARKER)
            except OSError:
                markers = (store.BLOCK_MARKER,)
            for marker in markers:
                try:
                    os.unlink(os.path.join(folder, marker))
                except FileNotFoundError:
                    pass
                except OSError:
                    return
        finally:
            if handle is not None:
                os.close(handle)

    def prune(self) -> int:
        with self._locked():
            epoch, records = self._load()
            kept = self._current(records, self._now(records))
            if len(kept) != len(records):
                self._save(epoch, kept)
        return len(records) - len(kept)


def system_admin() -> Admin:
    import grp
    import pwd
    if os.geteuid() != 0:
        raise Stop("not_root", "Run this as root (sudo).", 4)
    try:
        gid = grp.getgrnam(GROUP).gr_gid
        uid = pwd.getpwnam(SERVICE_USER).pw_uid
    except KeyError:
        raise Stop("no_service_user", "The MCP service account is missing on this computer.", 4) from None
    return Admin(os.environ.get("AGENT_MCP_DIR") or store.STORE_DIR, uid=0, gid=gid, state_uids={uid})


def _parse(argv: list):
    """(command, value, days, as_json).  Hand-written so that no error repeats an argument."""
    args = list(argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    days = None
    if "--days" in args:
        at = args.index("--days")
        if args[at + 1:at + 2] and args[at + 1] in [str(d) for d in store.EXPIRY_DAYS]:
            days = int(args[at + 1])
            del args[at:at + 2]
        else:
            raise Stop("usage", USAGE, 2)
    command = args[0] if args else ""
    wanted = {"add": 2, "list": 1, "revoke": 2, "revoke-all": 1, "prune": 1}.get(command)
    if len(args) != wanted or (days is not None and command != "add"):
        raise Stop("usage", USAGE, 2)
    return command, args[1] if wanted == 2 else None, days or store.DEFAULT_DAYS, as_json


def _day(moment: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(moment))


def main(argv=None, admin: Admin | None = None, out=None, err=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    out, err = out or sys.stdout, err or sys.stderr
    as_json = "--json" in argv
    try:
        command, value, days, as_json = _parse(argv)
        admin = admin or system_admin()
        if command == "add":
            record, token = admin.add(value, days)
            answer = {"client": record, "token": token}
            text = ("Token for %s (expires %s). It is shown only this once:\n%s"
                    % (record["name"], _day(record["expires"]), token))
        elif command == "list":
            clients = admin.list()
            answer = {"clients": clients}
            text = "\n".join("%s  %-8s expires %s  last used %s  %s" % (
                c["id"], c["status"], _day(c["expires"]),
                _day(c["last_used"]) if c["last_used"] else "never", c["name"])
                for c in clients) or "No apps are connected."
        elif command == "revoke":
            record = admin.revoke(value)
            answer = {"revoked": 1, "client": record}
            text = "Removed %s. Its token is no longer accepted." % record["name"]
        elif command == "revoke-all":
            count = admin.revoke_all()
            answer = {"revoked": count}
            text = "Removed %d connected apps. No token is accepted now." % count
            if admin.outcome == "marked":
                answer, text = dict(answer, marked=True), MARKED
            elif admin.outcome == "deleted":
                answer, text = dict(answer, deleted=True), DELETED
        else:
            count = admin.prune()
            answer = {"removed": count}
            text = "Cleared %d old entries." % count
    except Stop as stop:
        if as_json:
            print(json.dumps({"ok": False, "code": stop.code, "message": stop.message}), file=out)
        else:
            print(stop.message, file=err)
        return stop.status
    except OSError:
        print(json.dumps({"ok": False, "code": UNWRITABLE[0], "message": UNWRITABLE[1]}) if as_json
              else UNWRITABLE[1], file=out if as_json else err)
        return 3
    print(json.dumps(dict({"ok": True}, **answer)) if as_json else text, file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
