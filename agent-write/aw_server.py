"""The write service's socket server and process (plan 3.7 and 3.11).

Who may ask what is decided by the peer UID the kernel reports (SO_PEERCRED), read at accept: a UID in
neither list is closed before one byte is read.  One connection carries one JSON line and gets one back.
Every answer is a code and a sentence written in this service; nothing logged or returned carries an
exception text, a Home Assistant answer or the token.
"""
from __future__ import annotations

import json
import logging
import os
import re
import select
import signal
import socket
import stat
import struct
import sys
import threading
import time

import aw_ha
import aw_heaters
import aw_service
import aw_store

LOG = logging.getLogger("vesselstack.agent_write")
SOCKET = "/run/vesselstack-agent-write/agent-write.sock"
STATE = "/var/lib/vesselstack-agent-write"
HA_URL = "http://127.0.0.1:8123"
MAX_REQUEST = 65536     # the line, without its newline
MAX_RESPONSE = 262144
SLOTS = 8
ROOT_SLOTS = 2          # of SLOTS, kept for UID 0
PER_UID = 2             # for every other UID
READ_TIMEOUT = 10       # for the whole line, however it trickles in
WRITE_TIMEOUT = 10      # for the whole answer
LIST_LIMIT = 50
DRAIN = 1               # spent taking in an oversize request, so that the refusal arrives
JOIN_TIMEOUT = 3        # for requests still running when the process stops
STOP_SAVE = 2           # for a list of allowed heaters still unsaved then; the unit allows TimeoutStopSec=30
EXIT_NOT_OFF = 3        # stopped on request, but a heater did not confirm off
STATUSES = ("pending", "approved", "rejected", "expired", "applied", "cleaning", "failed", "undoing", "undone")
IDENT = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{64}")

# op: (submit UIDs may, approve UIDs may, required args, optional args)
OPS = {
    "submit": (True, False, ("kind", "payload"), ("origin",)),
    "get": (True, True, ("id",), ()),
    "list": (False, True, (), ("status",)),
    "health": (True, True, (), ()),
    "approve": (False, True, ("id", "payload_sha256", "card_sha256", "attested"), ()),
    "reject": (False, True, ("id",), ()),
    "undo": (False, True, ("id",), ("turn_target_off",)),
    "reset_limit": (False, True, ("id",), ()),
    "heaters": (False, True, (), ("candidates",)),
    "allow_heater": (False, True, ("entity_id", "name", "statement_sha256", "attested"), ()),
    "disallow_heater": (False, True, ("entity_id",), ()),
}
LIST_ONLY = ("heaters", "disallow_heater")  # answered even without a token or a store
CHECKS = {
    "kind": lambda v: isinstance(v, str) and len(v) <= 40,
    "payload": lambda v: isinstance(v, dict),
    "origin": lambda v: isinstance(v, dict),
    "id": lambda v: isinstance(v, str) and IDENT.fullmatch(v) is not None,
    "status": lambda v: v is None or v in STATUSES,
    "payload_sha256": lambda v: isinstance(v, str) and SHA.fullmatch(v) is not None,
    "card_sha256": lambda v: isinstance(v, str) and SHA.fullmatch(v) is not None,
    "attested": lambda v: isinstance(v, bool),
    "turn_target_off": lambda v: v is None or isinstance(v, bool),
    "candidates": lambda v: isinstance(v, bool),
    "entity_id": aw_heaters.valid_switch,
    "name": lambda v: isinstance(v, str) and len(v) <= aw_heaters.MAX_NAME,
    "statement_sha256": lambda v: isinstance(v, str) and SHA.fullmatch(v) is not None,
}
FAILED = "The write service could not do that. Check the status before trying again."
NO_TOKEN = "The write service has no usable Home Assistant token. Enter one on this boat."
NO_STORE = "The proposal store cannot be used. Check heaters by hand."
BAD_REQUEST = "That request is not valid."
FORBIDDEN = "That account may not do this."
BUSY = "The write service is busy. Try again shortly."


class ConfigError(Exception):
    """A reason not to start.  The text is fixed and safe to log."""


def refusal(code, message):
    return {"ok": False, "code": code, "message": message}


def peer_credentials(connection):
    data = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    return struct.unpack("iII", data)[1]


def parse_request(line):
    """(op, args) from one line, or None."""
    def reject_constant(_):
        raise ValueError("not a number")

    try:
        request = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
        json.dumps(request, ensure_ascii=False).encode("utf-8")  # a lone surrogate cannot be stored
    except (ValueError, RecursionError):
        return None
    if not isinstance(request, dict) or set(request) != {"v", "op", "args"} or type(request["v"]) is not int \
            or request["v"] != 1 or not isinstance(request["op"], str) or request["op"] not in OPS \
            or not isinstance(request["args"], dict):
        return None
    return request["op"], request["args"]


class Api:
    """Run one authorised operation.  Without a service (no token, or no store) nothing is written."""

    def __init__(self, service, store, ha=None, heaters=None, token="ok"):
        self.store, self.token = store, token
        self.ha = ha
        self.service = service
        self.writable = service is not None and store is not None and token == "ok"
        if not self.writable:  # reads of the store still work; nothing reaches Home Assistant from them
            if heaters is None and service is not None:
                heaters = service.heaters
            self.service = aw_service.Service(store, None, heaters=heaters)

    def _health(self):
        if self.writable:
            value = self.service.health()
        else:
            reachable = False
            if self.ha is not None:  # a read; nothing is posted
                try:
                    self.ha.version(timeout=3)
                    reachable = True
                except aw_ha.HAError:
                    pass
            value = {"token": "rejected" if self.ha is not None and self.ha.rejected else self.token,
                     "ha": "ok" if reachable else "unreachable", **self.service.heaters_health()}
        value["store"] = "ok" if self.store is not None else "error"
        return value

    def _run(self, op, args, uid):
        service = self.service
        if op == "submit":
            return service.submit(args["kind"], args["payload"], args.get("origin", {}), uid)
        if op == "get":
            return service.get(args["id"])
        if op == "list":
            return service.list(args.get("status"), LIST_LIMIT + 1)
        if op == "heaters":
            return service.heaters_overview(args.get("candidates", False))
        if op == "allow_heater":
            return service.allow_heater(args["entity_id"], args["name"], args["statement_sha256"],
                                        args["attested"], peer_uid=uid)
        if op == "disallow_heater":
            return service.disallow_heater(args["entity_id"], peer_uid=uid)
        if op == "approve":
            return service.approve(args["id"], args["payload_sha256"], args["card_sha256"], args["attested"],
                                   peer_uid=uid)
        if op == "undo":
            return service.undo(args["id"], args.get("turn_target_off"), peer_uid=uid)
        return (service.reject if op == "reject" else service.reset_limit)(args["id"], peer_uid=uid)

    def dispatch(self, op, args, uid):
        """The answer for a parsed request whose op this UID may use."""
        required, optional = OPS[op][2], OPS[op][3]
        if not set(required) <= set(args) <= set(required + optional) \
                or not all(CHECKS[name](value) for name, value in args.items()):
            return refusal("bad_request", BAD_REQUEST)
        try:
            if op == "health":
                return {"ok": True, "result": self._health()}
            list_only = op in LIST_ONLY and not args.get("candidates")
            if self.store is None and not list_only:
                return refusal("precondition", NO_STORE)
            if not self.writable and op not in ("get", "list") and not list_only:
                return refusal("no_token", NO_TOKEN)
            result = self._run(op, args, uid)
            if op == "list":  # beside the list, not inside it, so that its shape stays the same
                return {"ok": True, "result": result[:LIST_LIMIT], "truncated": len(result) > LIST_LIMIT}
            return {"ok": True, "result": result}
        except aw_service.ServiceError as error:
            return refusal(error.code, str(error))
        except Exception as error:  # fixed words only
            LOG.error("%s failed (%s)", op, type(error).__name__)
            return refusal("precondition", FAILED)


def encode(answer):
    """The response line.  A list too long for it loses its oldest records."""
    while True:
        data = json.dumps(answer, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(data) <= MAX_RESPONSE:
            return data
        if answer.get("ok") and isinstance(answer.get("result"), list) and answer["result"]:
            answer = {"ok": True, "result": answer["result"][:-1], "truncated": True}
        else:
            answer = refusal("precondition", FAILED)


class Server:
    """`peer_uid` is for tests in this process only; the service itself never passes one."""

    def __init__(self, path, api, submit_uids, approve_uids, peer_uid=None, read_timeout=READ_TIMEOUT,
                 write_timeout=WRITE_TIMEOUT):
        if peer_uid is None:
            if not hasattr(socket, "SO_PEERCRED"):
                raise ConfigError("this system cannot say who is connecting; the service needs Linux")
            peer_uid = peer_credentials
        self.path, self.api = str(path), api
        self.submit_uids, self.approve_uids = frozenset(submit_uids), frozenset(approve_uids)
        self.peer_uid = peer_uid
        self.read_timeout, self.write_timeout = read_timeout, write_timeout
        self._listener = None
        self._inode = None
        self._lock = threading.Lock()
        self._slots = {}  # thread -> uid

    def in_use(self):
        with self._lock:
            return len(self._slots)

    # -- the socket file ----------------------------------------------------------
    def _remove_stale(self):
        """Only a socket of our own that nothing answers on is replaced.  A link is never followed."""
        try:
            found = os.lstat(self.path)
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(found.st_mode) or found.st_uid != os.geteuid():
            raise ConfigError("the socket path is taken by something that is not our socket")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(2)
        try:
            probe.connect(self.path)
        except ConnectionRefusedError:
            os.unlink(self.path)
            return
        finally:
            probe.close()
        raise ConfigError("another write service is already listening")

    def open(self):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._remove_stale()
            previous = os.umask(0o111)  # 0666 from the start, with no chmod that a swapped path could redirect
            try:
                listener.bind(self.path)
            finally:
                os.umask(previous)
            self._inode = os.lstat(self.path).st_ino
            listener.listen(16)
            listener.setblocking(False)
        except BaseException:
            listener.close()
            raise
        self._listener = listener

    def close(self):
        """Stop accepting and remove the socket file."""
        if self._listener is None:
            return
        self._listener.close()
        self._listener = None
        try:
            if os.lstat(self.path).st_ino == self._inode:
                os.unlink(self.path)
        except OSError:
            pass

    def join(self, timeout=JOIN_TIMEOUT):
        end = time.monotonic() + timeout
        with self._lock:
            threads = list(self._slots)
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))

    # -- connections ----------------------------------------------------------------
    def serve(self, stop, healthy=lambda: True):
        """Accept until `stop` is set (True) or `healthy` says no (False)."""
        while not stop.is_set():
            if not healthy():
                return False
            try:
                if not select.select([self._listener], [], [], 0.5)[0]:
                    continue
                connection = self._listener.accept()[0]
            except OSError:
                time.sleep(0.1)  # out of descriptors, or the client has gone
                continue
            try:
                self._admit(connection)
            except Exception as error:
                LOG.error("a connection was dropped (%s)", type(error).__name__)
                connection.close()
        return True

    def _admit(self, connection):
        connection.setblocking(True)
        uid = self.peer_uid(connection)
        if uid not in self.submit_uids and uid not in self.approve_uids:
            connection.close()  # not one byte is read
            return
        with self._lock:
            used = list(self._slots.values())
            full = len(used) >= SLOTS
            if uid != 0:
                full = full or sum(u != 0 for u in used) >= SLOTS - ROOT_SLOTS or used.count(uid) >= PER_UID
            if not full:
                thread = threading.Thread(target=self._handle, args=(connection, uid), daemon=True)
                self._slots[thread] = uid
        if full:
            connection.setblocking(False)
            try:
                connection.send(encode(refusal("busy", BUSY)))
            except OSError:
                pass
            connection.close()
            return
        try:
            thread.start()
        except RuntimeError:
            with self._lock:
                self._slots.pop(thread, None)
            raise

    def _read_line(self, connection):
        """(line, None), (None, refusal) or (None, None) when there is nobody to answer."""
        data = bytearray()
        end = time.monotonic() + self.read_timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None, None
            connection.settimeout(left)
            piece = connection.recv(4096)
            data += piece
            found = data.find(b"\n")
            if found > MAX_REQUEST or (found < 0 and len(data) > MAX_REQUEST):
                return None, refusal("bad_request", BAD_REQUEST)
            if found >= 0:
                return bytes(data[:found]), None
            if not piece:
                return None, refusal("bad_request", BAD_REQUEST) if data else None

    def _send(self, connection, data):
        end = time.monotonic() + self.write_timeout
        view = memoryview(data)
        while view:
            left = end - time.monotonic()
            if left <= 0:
                return
            connection.settimeout(left)
            view = view[connection.send(view):]

    def _answer(self, line, uid):
        request = parse_request(line)
        if request is None:
            return refusal("bad_request", BAD_REQUEST)
        op, args = request
        if not (OPS[op][0] and uid in self.submit_uids or OPS[op][1] and uid in self.approve_uids):
            return refusal("forbidden", FORBIDDEN)
        return self.api.dispatch(op, args, uid)

    @staticmethod
    def _drain(connection):
        """Closing with bytes unread would reset the connection and could lose the answer."""
        end = time.monotonic() + DRAIN
        connection.shutdown(socket.SHUT_WR)
        while time.monotonic() < end:
            connection.settimeout(max(0.01, end - time.monotonic()))
            if not connection.recv(65536):
                return

    def _handle(self, connection, uid):
        refused = None
        try:
            line, refused = self._read_line(connection)
            answer = refused if line is None else self._answer(line, uid)
            if answer is not None:
                self._send(connection, encode(answer))
            if refused is not None:
                self._drain(connection)
        except OSError:
            pass  # the client went away; an operation it asked for has finished all the same
        except Exception as error:
            LOG.error("a request failed (%s)", type(error).__name__)
        finally:
            with self._lock:  # before the close: a client that sees it may connect again at once
                self._slots.pop(threading.current_thread(), None)
            connection.close()


# -- the process ----------------------------------------------------------------------
def _uids(text):
    try:
        values = {int(part) for part in str(text).split(",") if part.strip()}
    except ValueError:
        raise ConfigError("a UID list is not a list of numbers") from None
    if any(value < 0 for value in values):
        raise ConfigError("a UID is negative")
    return values


def read_token(directory):
    """The token from the unit's credential, or None."""
    if not directory:
        return None
    try:
        with open(os.path.join(directory, "ha-token"), "rb") as handle:
            text = handle.read(8192).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if aw_ha.TOKEN.fullmatch(text) else None


def _quiet_hooks():
    """An uncaught exception is logged by its type only."""
    def note(kind):
        LOG.error("unexpected failure (%s)", kind.__name__)

    sys.excepthook = lambda kind, value, trace: note(kind)
    threading.excepthook = lambda args: note(args.exc_type)


def run(env, peer_uid=None):
    """0 after a requested stop, EXIT_NOT_OFF when a heater did not confirm off then, 1 when the guard died,
    2 when the settings do not allow a start."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stop = threading.Event()
    hooks = sys.excepthook, threading.excepthook
    handlers = {}
    server = guard = store = None
    _quiet_hooks()
    try:
        submit = _uids(env.get("AGENT_WRITE_SUBMIT_UIDS", ""))
        approve = _uids(env.get("AGENT_WRITE_APPROVE_UIDS", "0"))
        if approve != {0} or 0 in submit:
            raise ConfigError("only UID 0 may approve, and it does not submit")
        url = env.get("AGENT_WRITE_HA_URL", HA_URL)
        try:
            aw_ha.HA(url, "placeholder")
        except ValueError:
            raise ConfigError("AGENT_WRITE_HA_URL must be a plain http address on this computer") from None
        server = Server(env.get("AGENT_WRITE_SOCKET", SOCKET), None, submit, approve, peer_uid=peer_uid)

        token = read_token(env.get("CREDENTIALS_DIRECTORY"))
        ha = aw_ha.HA(url, token) if token else None
        directory = (env.get("STATE_DIRECTORY") or STATE).split(":")[0]
        try:
            store = aw_store.Store(os.path.join(directory, "proposals.sqlite"))
        except aw_store.StoreError:
            LOG.error("the proposal store cannot be used; nothing will be written")
        heaters = aw_heaters.AllowList(os.path.join(directory, "allowed-heaters.json"))
        service = None
        if ha is None:
            LOG.error("there is no usable token; nothing will be written")
        elif store is not None:
            service = aw_service.Service(store, ha, heaters=heaters)
        server.api = Api(service, store, ha=ha, heaters=heaters, token="ok" if ha else "missing")

        for number in (signal.SIGTERM, signal.SIGINT):
            handlers[number] = signal.signal(number, lambda *_: stop.set())
        server.open()
        heaters.remove_leftovers()  # after the socket is ours: no other process is writing the list
        if service is not None:
            import aw_guard
            guard = aw_guard.Guard(service)
            guard.start()  # its first cycle watches the heaters and then reconciles
        healthy = (lambda: not guard.dead and guard.thread.is_alive()) if guard else (lambda: True)
        requested = server.serve(stop, healthy)
        server.close()  # first: nothing new is accepted while the heaters are turned off
        off = guard.stop() if guard else True
        server.join()
        server.api.service._save_list(STOP_SAVE)  # after the heaters are off and the requests are done
        if not requested and not stop.is_set():
            LOG.error("the heater guard stopped; exiting so that the service is restarted")
            return 1
        return 0 if off else EXIT_NOT_OFF
    except ConfigError as error:
        LOG.error("cannot start: %s", error)
        return 2
    except OSError as error:
        LOG.error("cannot start (%s)", type(error).__name__)
        return 2
    finally:
        if server:
            server.close()
        if store:
            store.close()
        for number, handler in handlers.items():
            signal.signal(number, handler)
        sys.excepthook, threading.excepthook = hooks


def main():
    return run(os.environ)
