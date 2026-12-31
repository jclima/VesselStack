"""The client token store of the local MCP adapter: format, safe reading, verification and the clock rule.

Stdlib only.  The store is written by mcp_admin.py (root) and only read by the adapter, so the adapter can
neither mint a token nor undo a removal.  It holds the SHA-256 of each secret, never a token.  Anything
wrong with the file (a link, a wrong owner, a writable mode, bad content) means no token is accepted.

The clock: a Pi has no battery clock, so "now" for expiry is never earlier than the latest time seen.  It
is the latest of the wall clock, the latest time this process has seen or saved, and the newest creation
time among the tokens that are not removed.  A token whose creation time is more than a day ahead of the
boat's clock is refused, so that a token made under a clock set in the future does not live longer than
asked.  Both rules can only refuse a token, never extend one.

The store has a random epoch, replaced when all clients are removed.  The saved latest time belongs to one
epoch: after a clock that was set far ahead, removing all clients discards it, which is safe because no
token of that epoch is left.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import threading
import time

# Not under /var/lib/vesselstack: where that folder was made by uutils install it is closed to the adapter.
STORE_DIR = "/var/lib/vesselstack-agent-mcp-clients"
STATE_DIR = "/var/lib/vesselstack-agent-mcp"
STORE_NAME = "clients.json"
HOSTS_NAME = "hosts"
CLOCK_NAME = "clock.json"
LAST_USED_NAME = "last-used.json"
REMOVE_MARKER = "apps-to-be-removed"   # as common/vesselstack_auth.py APPS_MARKER
CHANGE_LOCK = "change.lock"           # as common/vesselstack_auth.py APPS_LOCK: held while a change runs
# Made by a removal that could not rewrite the list.  Only a removal that does rewrite it takes it away; a
# passphrase change never does.  As common/vesselstack_auth.py APPS_BLOCKED.
BLOCK_MARKER = "apps-blocked"

TOKEN = re.compile(r"vsmcp_([0-9a-f]{8})_([A-Za-z0-9_-]{43})")
CLIENT_ID = re.compile(r"[0-9a-f]{8}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
EPOCH = re.compile(r"[0-9a-f]{16}")
DIGEST = re.compile(r"[0-9a-f]{64}")
STORE_CAP = 64 * 1024
MAX_RECORDS = 64          # active, expired and removed together
MAX_ACTIVE = 8
EXPIRY_DAYS = (30, 90, 365)
DEFAULT_DAYS = 90
DAY = 86400
CLOCK_SKEW = DAY          # how far ahead of the boat's clock a creation time may be
CLOCK_SAVE_EVERY = 300
_NO_DIGEST = "0" * 64     # compared against when there is no record, so that both paths do the same work


class StoreError(Exception):
    """The store cannot be trusted.  The text is fixed and holds nothing from the file."""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def read_safely(path: str, owner_uids, cap: int) -> bytes:
    """The bytes of a regular file of an expected owner that only its owner can write.  A link is not
    followed.  FileNotFoundError when there is no file; StoreError for everything else."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except OSError:
        raise StoreError("the file cannot be opened") from None
    try:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_uid not in owner_uids or found.st_mode & 0o022 \
                or found.st_nlink > 1:  # 0: replaced since it was opened
            raise StoreError("the file has the wrong type, owner or mode")
        data = bytearray()
        while len(data) <= cap:
            piece = os.read(handle, cap + 1 - len(data))
            if not piece:
                break
            data += piece
        if len(data) > cap:
            raise StoreError("the file is too large")
        return bytes(data)
    except OSError:
        raise StoreError("the file cannot be read") from None
    finally:
        os.close(handle)


def write_atomically(path: str, data: bytes, mode: int, uid: int = -1, gid: int = -1) -> None:
    """Replace `path` with a new file.  A link at `path` is replaced, never followed."""
    directory = os.path.dirname(path) or "."
    handle, temporary = tempfile.mkstemp(prefix=".new-", dir=directory)
    try:
        try:
            if uid != -1 or gid != -1:
                os.fchown(handle, uid, gid)
            os.fchmod(handle, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(handle, view):]
            os.fsync(handle)
        finally:
            os.close(handle)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    folder = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _time(value) -> bool:
    return type(value) is int and 0 <= value < 2 ** 40


def parse_store(data: bytes):
    """(epoch, records), or StoreError.  Every field of every record is checked: one bad record rejects all."""
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise StoreError("the store is not valid") from None
    if not isinstance(document, dict) or set(document) != {"version", "epoch", "clients"} \
            or document["version"] != 1 or not isinstance(document["epoch"], str) \
            or not EPOCH.fullmatch(document["epoch"]) or not isinstance(document["clients"], list) or len(document["clients"]) > MAX_RECORDS:
        raise StoreError("the store is not valid")
    seen = set()
    for record in document["clients"]:
        if not isinstance(record, dict) or set(record) != {"id", "name", "sha256", "created", "expires", "revoked"}:
            raise StoreError("the store is not valid")
        ident, name, sha, revoked = record["id"], record["name"], record["sha256"], record["revoked"]
        if not (isinstance(ident, str) and CLIENT_ID.fullmatch(ident) and ident not in seen
                and isinstance(name, str) and NAME.fullmatch(name)
                and isinstance(sha, str) and (DIGEST.fullmatch(sha) or (sha == "" and revoked is not None))
                and _time(record["created"]) and _time(record["expires"])
                and (revoked is None or _time(revoked))):
            raise StoreError("the store is not valid")
        seen.add(ident)
    return document["epoch"], document["clients"]


def newest_created(records) -> int:
    return max((r["created"] for r in records if r["revoked"] is None), default=0)


def read_mark(path: str, owner_uids):
    """(latest time seen, its epoch) from the adapter's clock file, or (0, "")."""
    try:
        data = json.loads(read_safely(path, owner_uids, 1024).decode("utf-8"))
        if _time(data["latest"]) and isinstance(data["epoch"], str):
            return data["latest"], data["epoch"]
    except (OSError, StoreError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return 0, ""


class Clock:
    """Time that does not go backwards within one epoch.  `path` is the adapter's own file; without one
    nothing is saved."""

    def __init__(self, path: str | None = None, wall=time.time, owner_uids=None):
        self.path, self.wall = path, wall
        self._lock = threading.Lock()
        self._latest, self._epoch = read_mark(path, {os.geteuid()} if owner_uids is None else owner_uids) \
            if path else (0, "")
        self._saved = self._latest

    def now(self, epoch: str) -> int:
        with self._lock:
            if epoch != self._epoch:
                self._epoch, self._latest, self._saved = epoch, 0, 0
            self._latest = max(self._latest, int(self.wall()))
            if self._latest - self._saved >= CLOCK_SAVE_EVERY:
                self._save()
            return self._latest

    def passed(self, moment: int, epoch: str) -> None:
        """Record at once that `moment` has passed, so that a restart cannot bring it back."""
        with self._lock:
            if epoch != self._epoch:
                return
            self._latest = max(self._latest, moment)
            if self._saved < moment:
                self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            write_atomically(self.path, json.dumps({"latest": self._latest, "epoch": self._epoch}).encode(), 0o600)
            self._saved = self._latest
        except OSError:
            pass  # expiry still holds in this process


def removal_pending(directory: str) -> bool:
    """A removal of every app is waiting.  Only "there is no marker" means it is not."""
    for marker in (REMOVE_MARKER, BLOCK_MARKER):
        try:
            os.lstat(os.path.join(directory, marker))
        except FileNotFoundError:
            continue
        except OSError:
            pass
        return True
    return False


class Reader:
    """The adapter's view of the store.  It is read again for every request, so that a removal or an expiry
    takes effect on the next one without a restart."""

    def __init__(self, path: str, owner_uids=frozenset({0}), clock: Clock | None = None):
        self.path, self.owner_uids = str(path), frozenset(owner_uids)
        self.clock = clock or Clock()

    def load(self):
        """(epoch, records); nothing to accept when the store cannot be trusted or is waiting to be emptied."""
        if removal_pending(os.path.dirname(self.path) or "."):
            return "", []
        try:
            return parse_store(read_safely(self.path, self.owner_uids, STORE_CAP))
        except (FileNotFoundError, StoreError):
            return "", []

    def verify(self, token: object) -> dict | None:
        """{"id", "name"} for an accepted token, else None.  An unknown id does the same work as a wrong
        secret."""
        match = TOKEN.fullmatch(token) if isinstance(token, str) else None
        ident, secret = match.groups() if match else ("", "")
        epoch, records = self.load()
        record = next((r for r in records if r["id"] == ident), None)
        stored = record["sha256"] if record and record["sha256"] else _NO_DIGEST
        same = hmac.compare_digest(digest(secret), stored)
        if not (match and record and same and record["revoked"] is None):
            return None
        now = self.clock.now(epoch)
        if record["created"] > now + CLOCK_SKEW:
            return None
        if max(now, newest_created(records)) >= record["expires"]:
            self.clock.passed(record["expires"], epoch)
            return None
        return {"id": record["id"], "name": record["name"]}
