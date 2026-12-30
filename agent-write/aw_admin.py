"""The root side of the write service, run by `vesselstackctl agent-write` (plan 3.11 and 5, Batch F).

The token arrives on standard input or is read from its root-only file; it is never an argument and is
never printed.  Exit codes are the contract of `vesselstackctl agent-write`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import select
import shlex
import signal
import socket
import sqlite3
import stat
import sys
import time
from pathlib import Path
from urllib.request import pathname2url

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python3 -I` leaves this out
import aw_ha
import aw_store

# token
NOT_ADMIN, TOKEN_UNREACHABLE, BAD_FORMAT = 3, 4, 5
# enable
NO_TOKEN, NOT_LOCAL, CHAT_IS_ADMIN, ROOT_GROUP, UNREACHABLE = 10, 11, 12, 13, 14
# disable
NOT_OFF, NOT_REACHED = 20, 21
# forget
NOT_STATED, NO_ROW, NOT_DAMAGED = 30, 31, 32
FORGET = "sudo vesselstackctl agent-write forget %s"
DAMAGED_STATEMENT = "I have switched off every heater VesselStack controlled at the breaker."
HEATER_DESCRIPTION = "It needs the VesselStack write service to run."

ROOT_GROUPS = ("docker", "lxd", "incus", "disk")
HA_KEY = re.compile(r"(HOME_?ASSISTANT|HASS|(^|_)HA)_.*TOKEN", re.I)
JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
REMOVE_DEADLINE = 300   # seconds: three heaters, and the quiet window of an unanswered save
PAUSE = 10
HISTORY = 51            # as many rows as the service's list reads
STAYS = "Stays in Home Assistant: the automation for %s"
DAMAGED_HINT = "If the proposal store is damaged, run: " + FORGET % "--damaged-store"
KEPT = ("Home Assistant keeps the automation %s, because %s. Without a permit from VesselStack it tells the "
        "switch to turn off whenever it reads on, while Home Assistant is running and the automation is enabled "
        "and unchanged. Delete it only after the heater is removed or confirmed off.")
OFF_TRIES = 5
UNRECOGNISED = ("The automation %s was kept: VesselStack does not recognise it as a heater automation. Check in "
                "Home Assistant what it switches.")
READ_TRIES = 3
READ_PAUSE = 1.0   # seconds between them
# Seconds. A locked store takes at most three 10 s busy waits and the pauses between them (32 s), and one more
# wait to record a `forget`. The Control Panel gives confirm-off, four reads, 300 s.
CHILD_TIMEOUT = 70
MAX_REPLY = 1 << 20
ROW_ID = re.compile(r"[0-9a-f]{32}")
KINDS = ("heater", "other")
ERROR_NAME = re.compile(r"[A-Za-z]{1,40}")


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def local(url):
    try:
        aw_ha.HA(url, "placeholder")
    except ValueError:
        return False
    return True


def read_token(path):
    try:
        text = Path(path).read_text("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if aw_ha.TOKEN.fullmatch(text) else None


def is_admin(url, token):
    """True or False.  HAError("ha_unreachable") when it cannot be told."""
    try:
        aw_ha.HA(url, token).require_admin(timeout=10)
    except aw_ha.HAError as error:
        if error.code == "token_rejected":
            return False
        raise
    return True


# -- token ----------------------------------------------------------------------------
def save_token(url, path, text):
    token = text.strip()
    if len(token) > 4096 or not aw_ha.TOKEN.fullmatch(token):
        raise Stop(BAD_FORMAT, "That is not a Home Assistant long-lived access token.")
    if not local(url):
        raise Stop(TOKEN_UNREACHABLE, "HOME_ASSISTANT_URL is not an address on this computer, so the token "
                                      "cannot be checked.")
    try:
        admin = is_admin(url, token)
    except aw_ha.HAError:
        raise Stop(TOKEN_UNREACHABLE, "Home Assistant did not answer. The token was not saved.") from None
    if not admin:
        raise Stop(NOT_ADMIN, "Home Assistant did not accept that as an administrator token.")
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(str(path.parent), 0o700)
    temporary = "%s.new-%s" % (path, secrets.token_hex(8))
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        os.write(descriptor, token.encode("ascii") + b"\n")
        os.fsync(descriptor)
        os.replace(temporary, str(path))
    finally:
        os.close(descriptor)
        if os.path.lexists(temporary):
            os.unlink(temporary)


# -- enable ---------------------------------------------------------------------------
def _env_values(path):
    """KEY, value pairs of a settings file.  Nothing in it is run."""
    try:
        lines = Path(path).read_text("utf-8", "replace").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        key, separator, value = line.strip().partition("=")
        if not separator or key.startswith("#"):
            continue
        try:
            value = "".join(shlex.split(value, comments=True))
        except ValueError:
            pass
        yield key.split()[-1], value


def _strings(value, key=""):
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from _strings(inner, str(name))
    elif isinstance(value, list):
        for inner in value:
            yield from _strings(inner, key)
    elif isinstance(value, str):
        yield key, value


def chat_credentials(env_files, mcp_files):
    """Every value Boat Chat holds that could be a Home Assistant credential."""
    pairs = [pair for path in env_files for pair in _env_values(path)]
    for path in mcp_files:
        try:
            pairs.extend(_strings(json.loads(Path(path).read_text("utf-8"))))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            raise Stop(CHAT_IS_ADMIN, "The MCP configuration of Boat Chat cannot be read, so it cannot be "
                                      "checked for an administrator token.") from None
    found = set()
    for key, value in pairs:
        candidates = JWT.findall(value)
        if HA_KEY.search(key):
            candidates.append(value.strip())
        found.update(item for item in candidates if aw_ha.TOKEN.fullmatch(item))
    return found


def check_enable(url, token_file, env_files, mcp_files, groups):
    """Returns the warnings, or raises the first refusal."""
    token = read_token(token_file)
    if token is None:
        raise Stop(NO_TOKEN, "There is no Home Assistant token yet. Enter an administrator token first.")
    if not local(url):
        raise Stop(NOT_LOCAL, "HOME_ASSISTANT_URL is not an address on this computer.")
    try:
        if not is_admin(url, token):
            raise Stop(NO_TOKEN, "Home Assistant no longer accepts the saved token. Enter it again.")
        for held in sorted(chat_credentials(env_files, mcp_files)):
            if is_admin(url, held):
                raise Stop(CHAT_IS_ADMIN, "Boat Chat holds a Home Assistant administrator token. Replace it "
                                          "with a token of a user who is not an administrator.")
    except aw_ha.HAError:
        raise Stop(UNREACHABLE, "Home Assistant did not answer.") from None
    bad = sorted(set(groups) & set(ROOT_GROUPS))
    if bad:
        raise Stop(ROOT_GROUP, "The Boat Chat user is in the %s group, which is root in practice." % ", ".join(bad))
    if "sudo" in groups:
        return ["The Boat Chat user is in the sudo group. Anyone who takes over that account and learns its "
                "password controls this computer."]
    return []


# -- the store ------------------------------------------------------------------------
# The service user owns the store's folder and can put anything there: a link, or a journal that makes SQLite
# delete a file it names. So root never works in it. A child that has become the folder's owner does, and what
# it answers is checked like any other input.
class Unknown(aw_store.StoreError):
    """The child gave no usable answer, so what it was asked cannot be told."""

    def __init__(self, kind="Unknown"):
        super().__init__(kind)
        self.kind = kind


def _owner(db):
    """(uid, gid) to work on the store as, or None to work as this process."""
    if os.geteuid() != 0:
        return None
    info = os.lstat(os.path.dirname(os.path.abspath(str(db))))
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid and not info.st_gid):
        raise Unknown("Folder")
    return (info.st_uid, info.st_gid) if info.st_uid else None


def _drop(uid, gid):
    """Become uid and gid for good."""
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    try:
        os.seteuid(0)
    except PermissionError:
        pass
    else:
        raise PermissionError("root can be taken back")
    if os.getresuid() != (uid,) * 3 or os.getresgid() != (gid,) * 3 or os.getgroups() not in ([], [gid]):
        raise PermissionError("the rights were not dropped")


def _child(owner, work, writing):
    """Never returns. Only the reply leaves it: a traceback could carry text from the store."""
    status = 1
    try:
        # It must not outlive a caller that is killed: the default action of SIGALRM ends it.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.alarm(CHILD_TIMEOUT)
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for descriptor in (0, 1, 2):
            os.dup2(null, descriptor)
        for name in os.listdir("/dev/fd"):
            if int(name) > 2 and int(name) != writing:
                try:
                    os.close(int(name))
                except OSError:
                    pass  # the one that listed them
        _drop(*owner)
        try:
            reply = {"value": work()}
        except Exception as error:
            reply = {"error": type(error).__name__}
        data = json.dumps(reply).encode()
        while data:
            data = data[os.write(writing, data):]
        status = 0
    finally:
        os._exit(status)


def _in_child(owner, work):
    reading, writing = os.pipe()
    pid = os.fork()
    if pid == 0:
        _child(owner, work, writing)
    os.close(writing)
    status, data, end = None, bytearray(), time.monotonic() + CHILD_TIMEOUT
    try:
        while True:
            if not select.select([reading], [], [], max(0.0, end - time.monotonic()))[0]:
                raise Unknown("Timeout")
            piece = os.read(reading, 65536)
            if not piece:
                break
            data += piece
            if len(data) > MAX_REPLY:
                raise Unknown("Reply")
        while status is None:
            done, found = os.waitpid(pid, os.WNOHANG)
            if done:
                status = found
            elif time.monotonic() >= end:
                raise Unknown("Timeout")
            else:
                time.sleep(0.01)
    finally:
        os.close(reading)
        if status is None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    if status:
        raise Unknown("Crashed")
    kind = "Reply"
    try:
        reply = json.loads(data.decode("utf-8"))
        if set(reply) == {"value"}:
            return reply["value"]
        if ERROR_NAME.fullmatch(reply["error"]):
            kind = reply["error"]
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise Unknown(kind)


def _on_store(db, work):
    """What work() returns, run with the rights of the owner of the store's folder."""
    try:
        owner = _owner(db)
    except OSError as error:
        raise Unknown(type(error).__name__) from None
    return work() if owner is None else _in_child(owner, work)


def _regular(db):
    """A link, or anything else but a file, is never opened as the store."""
    try:
        regular = stat.S_ISREG(os.lstat(str(db)).st_mode)
    except OSError:
        regular = False
    if not regular:
        raise aw_store.StoreError("the proposal store is not a file")


def _uri(db):
    return "file:%s?mode=rw" % pathname2url(os.path.abspath(str(db)))  # no resolve(): it would follow a link


def _retried(function, errors):
    """A busy file or one failed read is not damage: try again briefly before saying that it is."""
    for _ in range(READ_TRIES - 1):
        try:
            return function()
        except errors:
            time.sleep(READ_PAUSE)
    return function()


def recover(db):
    """Roll back the hot journal a killed writer left, so that the file alone holds the whole store."""
    def read():
        _regular(db)
        connection = sqlite3.connect(_uri(db), uri=True, timeout=10)
        try:
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            connection.close()

    _on_store(db, lambda: _retried(read, sqlite3.Error))


def rows(db):
    """(status, target kind, target) of every row whose automation may exist.  Never creates the file."""
    return [(status, kind, target) for status, kind, target, _, _, _ in _guarded_rows(db)]


def _not_off(kind, result, last_off):
    """A heater, or a temperature rule filed as "other" that is being removed, not last recorded as off."""
    return (kind == "heater" or result == "needs_heater") and not last_off


def unconfirmed(db):
    return [(ident, target) for _, kind, target, ident, last_off, result in _guarded_rows(db)
            if _not_off(kind, result, last_off)]


def heaters(db):
    return [(ident, target) for _, kind, target, ident, last_off, result in _guarded_rows(db)
            if kind == "heater" or _not_off(kind, result, last_off)]


def _read_rows(db):
    marks = ",".join("?" * len(aw_store.GUARDED))

    def read():
        # rw, never rwc: a hot journal can then be rolled back, which a read-only open cannot do.
        _regular(db)
        connection = sqlite3.connect(_uri(db), uri=True, timeout=10)
        try:
            return connection.execute("SELECT status, payload_json, target_entity, id, last_off, result, automation_id "
                                      "FROM proposals WHERE status IN (%s)" % marks, aw_store.GUARDED).fetchall()
        finally:
            connection.close()

    return [[status, json.loads(payload)["target_kind"], target, ident, bool(last_off), result, automation_id]
            for status, payload, target, ident, last_off, result, automation_id
            in _retried(read, (sqlite3.Error, OSError))]


def _row_values(status, kind, target, ident, last_off, result, automation_id):
    """The values of a guarded row, or ValueError. They reach a terminal, the shell and Home Assistant."""
    if not (status in aw_store.GUARDED and kind in KINDS and aw_ha.SWITCH.fullmatch(target)
            and ROW_ID.fullmatch(ident) and isinstance(last_off, bool) and aw_store.WORD.fullmatch(result)
            and aw_ha.AUTOMATION_ID.fullmatch(automation_id)):
        raise ValueError("a record holds a value VesselStack does not write")
    return status, kind, target, ident, last_off, result


def _guarded_rows(db):
    if not os.path.lexists(str(db)):
        return []
    try:
        return [_row_values(*row) for row in _on_store(db, lambda: _read_rows(db))]
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RecursionError, aw_store.StoreError):
        raise Stop(NOT_OFF, "The proposal store cannot be read, so it is not known whether a heater automation "
                            "is installed. Check Home Assistant and the heaters by hand. Then run: "
                            + FORGET % "--damaged-store") from None


# -- remove ---------------------------------------------------------------------------
def ask(path, op, args, timeout=50):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(path)
        client.sendall(json.dumps({"v": 1, "op": op, "args": args}).encode() + b"\n")
        data = bytearray()
        while not data.endswith(b"\n"):
            piece = client.recv(65536)
            if not piece:
                break
            data += piece
        return json.loads(data.decode("utf-8"))
    finally:
        client.close()


def remove_heaters(path, deadline=REMOVE_DEADLINE, clock=time.monotonic, sleep=time.sleep):
    """Ask the running service to remove every heater automation and to finish every unfinished save.

    Returns the targets of the other automations that stay."""
    end = clock() + deadline
    last = Stop(NOT_REACHED, "The write service did not answer.")
    while True:
        try:
            listed = ask(path, "list", {})
            if not listed["ok"]:
                raise Stop(NOT_REACHED, "%s %s" % (listed["message"], DAMAGED_HINT))
            live = [row for row in listed["result"] if row["status"] in aw_store.GUARDED]
            heaters = [row for row in live if row["target_kind"] == "heater"]
            waiting = [row for row in live if row["status"] in ("approved", "cleaning")]
            if not heaters and not waiting:
                return [row["target_entity"] for row in live]
            for row in heaters:
                answer = ask(path, "undo", {"id": row["id"]})
                if answer["ok"] or answer["code"] in ("changed", "busy"):
                    continue
                if answer["code"] in ("off_unconfirmed", "edited"):
                    raise Stop(NOT_OFF, "%s: %s If it cannot be removed, switch it off at the breaker and run: %s"
                               % (row["target_entity"], answer["message"], FORGET % row["id"]))
                raise Stop(NOT_REACHED, "%s If Home Assistant cannot be brought back, switch the heater off at "
                                        "the breaker and run: %s" % (answer["message"], FORGET % row["id"]))
            last = Stop(NOT_REACHED, "A change is still being checked with Home Assistant. Try again in a few "
                                     "minutes.")
        except (OSError, ValueError, KeyError, TypeError):
            last = Stop(NOT_REACHED, "The write service did not answer.")
        if clock() >= end:
            raise last
        sleep(PAUSE)


# -- forget ---------------------------------------------------------------------------
def statement(target):
    return "I have switched off what %s powers at the breaker." % target


def _stated(expected, given):
    """The exact sentence, typed at a terminal or passed with --statement.  Never read from a pipe."""
    if given is None:
        if not sys.stdin.isatty():
            raise Stop(NOT_STATED, 'Nothing was changed. Without a terminal, pass --statement "%s"' % expected)
        print("Switch it off at the breaker first. Then type this sentence exactly:\n\n  %s\n" % expected)
        try:
            given = input("> ")
        except (EOFError, KeyboardInterrupt):
            given = ""
    if given != expected:
        raise Stop(NOT_STATED, "Nothing was changed. The sentence has to be exactly: %s" % expected)


def _client(url, token_file):
    token = read_token(token_file)
    if token is None or not local(url):
        return None
    return aw_ha.HA(url, token, timeout=10)


def _delete(ha, automation_id):
    """True once Home Assistant says the automation is gone."""
    try:
        if ha is None:
            return False
        ha.delete_config(automation_id)
        return ha.get_config(automation_id) is None
    except (aw_ha.HAError, ValueError):
        return False


def _reads_off(ha, switch):
    """True only if the switch reads exactly "off" after being told to turn off."""
    if ha is None:
        return False
    try:
        ha.turn_off(switch)
    except (aw_ha.HAError, ValueError):
        pass  # what it reads decides
    for attempt in range(OFF_TRIES):
        try:
            state = ha.get_state(switch)
        except (aw_ha.HAError, ValueError):
            return False
        if state == "off":
            return True
        if state != "on":
            return False
        if attempt + 1 < OFF_TRIES:
            time.sleep(1)  # a polled switch lags
    return False


def _remove_heater_automation(ha, automation_id, switch):
    """Delete it only with its heater read as off.  Says what happened."""
    if switch is None:
        print(KEPT % (automation_id, "its switch is not known"))
    elif not _reads_off(ha, switch):
        print(KEPT % (automation_id, "%s did not read off" % switch))
    elif _delete(ha, automation_id):
        print("%s reads off. The automation %s was removed from Home Assistant." % (switch, automation_id))
    else:
        print("%s reads off, but Home Assistant did not remove the automation. Delete %s there."
              % (switch, automation_id))


def forget(db, url, token_file, ident, given=None):
    """Give up on one row after the owner has cut the power.  The write service must be stopped."""
    if not os.path.lexists(str(db)):
        raise Stop(NO_ROW, "There is no proposal store.")

    def opened():
        _regular(db)
        store = aw_store.Store(db)
        try:
            return store, store.get(ident)
        except aw_store.StoreError:
            store.close()
            raise

    def seen(row):
        if row is None or row["status"] not in aw_store.GUARDED:
            return None
        return [row["target_entity"], row["automation_id"], row["payload"]["target_kind"]]

    def find():
        store, row = _retried(opened, aw_store.StoreError)
        try:
            return seen(row)
        finally:
            store.close()

    def record(expected):  # opened again: the owner was asked in between
        store, row = _retried(opened, aw_store.StoreError)
        try:
            return seen(row) == expected and store.forget(ident)
        finally:
            store.close()

    missing = Stop(NO_ROW, "There is no installed automation with that id.")
    try:
        found = _on_store(db, find)  # not retried here: the owner is asked only once
        if found is None:
            raise missing
        target, automation_id, kind = found
        if not (aw_ha.SWITCH.fullmatch(target) and aw_ha.AUTOMATION_ID.fullmatch(automation_id) and kind in KINDS):
            raise ValueError("a record holds a value VesselStack does not write")
        _stated(statement(target), given)
        # Recorded first: without the service's permit a heater automation stays off.
        if _on_store(db, lambda: record(found)) is not True:
            raise missing
    except (aw_store.StoreError, ValueError, TypeError):
        raise Stop(NO_ROW, "The proposal store is damaged. Use: %s" % (FORGET % "--damaged-store")) from None
    heater = kind == "heater"
    print("Recorded: you switched it off at the breaker.")
    if heater:
        _remove_heater_automation(_client(url, token_file), automation_id, target)
    elif _delete(_client(url, token_file), automation_id):
        print("The automation was removed from Home Assistant.")
    else:
        print("Home Assistant did not remove the automation. Delete %s there." % automation_id)


def check_store(db):
    """Every read that `forget ID`, `installed`, `heaters` and `remove` depend on.  StoreError if one fails."""
    def read():
        _regular(db)
        store = aw_store.Store(db)
        try:
            store.check(HISTORY)
        finally:
            store.close()

    _on_store(db, lambda: _retried(read, aw_store.StoreError))
    try:
        _guarded_rows(db)
    except Stop:
        raise aw_store.StoreError("a record cannot be read") from None


def _aside(db):
    return "%s.damaged-%d" % (db, int(time.time()))


def _move_aside(db, aside):
    for suffix in ("-journal", "-wal", ""):
        if os.path.lexists(str(db) + suffix):
            os.rename(str(db) + suffix, aside + suffix)


def _switches(value):
    """Every entity a switch action in an automation names, and None for one that is not plain text."""
    if isinstance(value, dict):
        action = value.get("action", value.get("service"))
        if isinstance(action, str) and action.startswith("switch."):
            found = []
            for holder in (value, value.get("target"), value.get("data")):
                entity = holder.get("entity_id") if isinstance(holder, dict) else None
                if entity is not None:
                    found.extend(entity if isinstance(entity, list) else [entity])
            yield from (e if isinstance(e, str) else None for e in found or [None])
        for inner in value.values():
            yield from _switches(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _switches(inner)


def _only_switch(config):
    """The one switch a heater automation acts on, or None if that cannot be told."""
    found = set(_switches(config))
    if len(found) != 1:
        return None
    entity = found.pop()
    return entity if entity is not None and aw_ha.SWITCH.fullmatch(entity) else None


def forget_damaged(db, url, token_file, given=None):
    """A store that cannot be read is moved aside, never deleted."""
    if not os.path.lexists(str(db)):
        raise Stop(NOT_DAMAGED, "There is no proposal store.")
    try:
        check_store(db)
    except aw_store.StoreError:
        pass
    else:
        raise Stop(NOT_DAMAGED, "The proposal store can be read, so nothing was moved. Forget one id at a time.")
    _stated(DAMAGED_STATEMENT, given)
    aside = _aside(db)
    _on_store(db, lambda: _move_aside(db, aside))
    print("Recorded: the damaged store is kept at %s" % aside)
    ha = _client(url, token_file)
    try:
        states = ha.get_states() if ha else None
    except aw_ha.HAError:
        states = None
    if states is None:
        print("Home Assistant could not be asked. Any VesselStack heater automation there is kept. Without a "
              "permit from VesselStack it tells the switch to turn off whenever it reads on, while Home Assistant "
              "is running and the automation is enabled and unchanged. Delete it only after the heater is removed "
              "or confirmed off.")
        return
    found = False
    for state in states:
        automation_id = state.get("attributes", {}).get("id")
        if not state["entity_id"].startswith("automation.") or not isinstance(automation_id, str) \
                or not aw_ha.AUTOMATION_ID.fullmatch(automation_id):
            continue
        found = True  # any automation with a VesselStack id: it is reported, whatever it turns out to be
        try:
            config = ha.get_config(automation_id) or {}
        except aw_ha.HAError:
            print("The automation %s could not be read, so it was kept. Check it in Home Assistant." % automation_id)
            continue
        if HEATER_DESCRIPTION in str(config.get("description")):
            _remove_heater_automation(ha, automation_id, _only_switch(config))
        else:
            print(UNRECOGNISED % automation_id)
    if not found:
        print("No VesselStack heater automation was found in Home Assistant.")


# -- after a restore ------------------------------------------------------------------
def restore_prepare(db):
    """On the staged copy: nothing waiting can be approved, applied rows are looked up again, and every heater
    is latched off until an admin resets it, because the backup cannot know how long it has run."""
    if not os.path.isfile(str(db)) or os.path.islink(str(db)):
        return
    damaged = _on_store(db, lambda: _prepare(db))
    if not isinstance(damaged, bool):
        raise Unknown("Reply")
    if damaged:
        print("WARNING: the proposal store in this backup is damaged and was set aside. The restore goes on with "
              "an empty one. Heater automations found in Home Assistant get no permit. Check every "
              "heater.", file=sys.stderr)


def _objects(connection):
    return sorted(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(), key=repr)


def _staged(db):
    """The store of a backup, told not to trust what its own schema names (older SQLite ignores that)."""
    connection = sqlite3.connect(_uri(db), uri=True, timeout=10)
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def _check_objects(db):
    """StoreError unless the store holds exactly what SCHEMA makes: a trigger, for one, could undo a latch."""
    def read():
        _regular(db)
        reference = sqlite3.connect(":memory:")
        try:
            reference.executescript(aw_store.SCHEMA)
            expected = _objects(reference)
        finally:
            reference.close()
        connection = _staged(db)
        try:
            return _objects(connection) == expected
        finally:
            connection.close()

    try:
        expected = _retried(read, sqlite3.Error)
    except sqlite3.Error:
        expected = False
    if not expected:
        raise aw_store.StoreError("the proposal store does not hold what VesselStack makes")


def _set_aside(db):
    """Keep the damaged store and put an empty one in its place: no row, so no permit."""
    _move_aside(db, _aside(db))
    aw_store.Store(db).close()
    return True


def _prepare(db):
    """True if the store was damaged and an empty one took its place."""
    # A staged copy has no journal or log of its own. One found beside it is set aside unread.
    for suffix in ("-journal", "-wal", "-shm"):
        if os.path.lexists(str(db) + suffix):
            os.rename(str(db) + suffix, "%s.unused-%d%s" % (db, int(time.time()), suffix))
    try:
        _check_objects(db)  # before check_store: it writes, and anything added to the schema would run
        check_store(db)
    except aw_store.StoreError:
        return _set_aside(db)
    connection = _staged(db)
    heaters = []
    try:
        with connection:
            connection.execute("UPDATE proposals SET status='expired' WHERE status='pending'")
            connection.execute("UPDATE proposals SET result='restored' WHERE status='applied'")
            marks = ",".join("?" * len(aw_store.GUARDED))
            for ident, payload in connection.execute(
                    "SELECT id, payload_json FROM proposals WHERE status IN (%s)" % marks, aw_store.GUARDED).fetchall():
                if json.loads(payload).get("target_kind") == "heater":
                    heaters.append(ident)
                    connection.execute("UPDATE proposals SET latched_at=COALESCE(latched_at, ?), "
                                       "guard_note='restored' WHERE id=?", (time.time(), ident))
                    connection.execute("INSERT INTO events(at, proposal_id, op, peer_uid, outcome) "
                                       "VALUES(?,?,'latch',0,'restored')", (time.time(), ident))
        latched = {row[0] for row in connection.execute(
            "SELECT id FROM proposals WHERE latched_at IS NOT NULL AND status IN (%s)" % marks, aw_store.GUARDED)}
    finally:
        connection.close()
    return False if latched.issuperset(heaters) else _set_aside(db)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="aw_admin")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, flags in (("token", ("url", "token-file")),
                        ("check-enable", ("url", "token-file", "groups")),
                        ("installed", ("db",)), ("stays", ("db",)), ("remove", ("socket",)), ("restore-prepare", ("db",)),
                        ("unconfirmed", ("db",)), ("heaters", ("db",)),
                        ("recover", ("db",)), ("forget", ("db", "url", "token-file"))):
        command = commands.add_parser(name)
        for flag in flags:
            command.add_argument("--" + flag, required=True)
        if name == "check-enable":
            command.add_argument("--env-file", action="append", default=[])
            command.add_argument("--mcp", action="append", default=[])
        if name == "forget":
            which = command.add_mutually_exclusive_group(required=True)
            which.add_argument("--id")
            which.add_argument("--damaged-store", action="store_true")
            command.add_argument("--statement")
    args = parser.parse_args(argv)
    try:
        if args.command == "token":
            save_token(args.url, args.token_file, sys.stdin.readline(8192))
        elif args.command == "check-enable":
            for warning in check_enable(args.url, args.token_file, args.env_file, args.mcp, args.groups.split()):
                print("WARNING: " + warning, file=sys.stderr)
        elif args.command == "installed":
            found = rows(args.db)
            print("heaters=%d other=%d unfinished=%d" % (
                sum(k == "heater" for _, k, _ in found), sum(k != "heater" for _, k, _ in found),
                sum(status in ("approved", "cleaning") for status, _, _ in found)))
        elif args.command == "stays":
            for _, kind, target in rows(args.db):
                if kind != "heater":
                    print(STAYS % target)
        elif args.command == "remove":
            for target in remove_heaters(args.socket):
                print(STAYS % target)
        elif args.command in ("unconfirmed", "heaters"):
            for ident, target in (unconfirmed if args.command == "unconfirmed" else heaters)(args.db):
                print("%s %s" % (ident, target))
        elif args.command == "forget":
            if args.damaged_store:
                forget_damaged(args.db, args.url, args.token_file, args.statement)
            else:
                forget(args.db, args.url, args.token_file, args.id, args.statement)
        elif args.command == "recover":
            recover(args.db)
        else:
            restore_prepare(args.db)
    except Stop as error:
        print(str(error), file=sys.stderr)
        return error.code
    except (OSError, sqlite3.Error, aw_store.StoreError) as error:
        print("Failed (%s)." % getattr(error, "kind", type(error).__name__), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
