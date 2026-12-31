"""The HTTP front of the local MCP adapter: POST /mcp on 127.0.0.1, one request per connection.

The checks run in this order: path, Host, Origin, bearer token, method, size and type, rate.  Every answer
closes the connection, and the header block, the body and the answer each have one deadline however slowly
they move.  Behind `tailscale serve` every peer is 127.0.0.1, so nothing is decided by the peer address and
no forwarded header is read.  Only fixed text and exception type names are logged.  Stdlib only.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import re
import select
import socket
import threading
import time

import mcp_clients as store

LOG = logging.getLogger("vesselstack.agent_mcp")
BIND = "127.0.0.1"
PORT = 8791
PATH = "/mcp"
HEADER_CAP = 16 * 1024
HEADER_LINES = 64
BODY_CAP = 64 * 1024
SLOTS = 16                 # signed-in connections being handled
UNSIGNED_SLOTS = 8         # connections that have not signed in; the oldest makes way when they are full
THREADS = 28               # all of them, with those only being drained; the unit allows 32 tasks
EVICT_WAIT = 0.5
IN_FLIGHT = 4              # of the signed in, requests being answered
SLOT_WAIT = 4.0            # how long one waits for its turn
WIRE_CAP = BODY_CAP + 16 * 1024  # a chunked body with its framing
PER_MINUTE = 30            # per token
PER_DAY = 600
FAILURES_PER_MINUTE = 10   # refused tokens, together
HEADER_TIMEOUT = 3.0
BODY_TIMEOUT = 10.0
WRITE_TIMEOUT = 10.0
DRAIN = 1.0
DRAIN_CAP = 1024 * 1024
AUDIT_CAP = 1024 * 1024
AUDIT_NAME = "audit.jsonl"
COALESCE = 60.0
LAST_USED_EVERY = 300

NOT_ACCEPTED = ("That token is not accepted. It may have been removed or have expired. Make a new one in the "
                "Control Panel.")
TOO_MANY = "Too many requests. Try again in a minute."
TOO_MANY_A_DAY = "This app has used its %d requests in 24 hours. Try again later."
BUSY = "The boat is busy. Try again shortly."
REASONS = {100: "Continue", 200: "OK", 202: "Accepted", 400: "Bad Request", 401: "Unauthorized",
           403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 411: "Length Required",
           413: "Content Too Large", 415: "Unsupported Media Type", 429: "Too Many Requests",
           431: "Request Header Fields Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}
TOKEN_CHARS = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
HOST_ENTRY = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?")


class Audit:
    """One JSON line per event: time, client id, event, tool, ok, milliseconds and bytes.  Never
    arguments, results, addresses or tokens.  One earlier file is kept.  A failure to write is noted once
    and otherwise ignored."""

    def __init__(self, directory: str, cap: int = AUDIT_CAP, wall=time.time, monotonic=time.monotonic):
        self.path = os.path.join(directory, AUDIT_NAME)
        self.cap, self.wall, self.monotonic = cap, wall, monotonic
        self._lock = threading.Lock()
        self._last = {}        # (event, client) -> [time written, left out since]
        self._failed = False

    def record(self, event, client=None, tool=None, ok=True, ms=0, size=0, repeats=0):
        row = {"t": int(self.wall()), "client": client, "event": event, "tool": tool, "ok": bool(ok),
               "ms": int(ms), "bytes": int(size)}
        if repeats:
            row["repeats"] = repeats
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii")
        with self._lock:
            try:
                try:
                    if os.lstat(self.path).st_size + len(line) > self.cap:
                        os.replace(self.path, self.path + ".1")
                except FileNotFoundError:
                    pass
                handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(handle, line)
                finally:
                    os.close(handle)
            except OSError as error:
                if not self._failed:
                    self._failed = True
                    LOG.error("the audit file cannot be written (%s)", type(error).__name__)

    def refusal(self, event, client=None):
        """At most one row a minute for each kind, so that refusals cannot push the rest out of the file."""
        now = self.monotonic()
        with self._lock:
            entry = self._last.get((event, client))
            if entry and now - entry[0] < COALESCE:
                entry[1] += 1
                return
            self._last[(event, client)] = [now, 0]
        self.record(event, client, ok=False, repeats=entry[1] if entry else 0)


class LastUsed:
    """When each client last got in, written at most once in five minutes per client."""

    def __init__(self, directory: str, wall=time.time):
        self.path, self.wall = os.path.join(directory, store.LAST_USED_NAME), wall
        self._lock = threading.Lock()
        self._times = {}
        try:
            data = json.loads(store.read_safely(self.path, {os.geteuid()}, store.STORE_CAP))
            self._times = {k: v for k, v in data.items()
                           if store.CLIENT_ID.fullmatch(k) and type(v) is int}
        except (OSError, store.StoreError, ValueError, AttributeError, RecursionError):
            pass

    def seen(self, client: str) -> None:
        now = int(self.wall())
        with self._lock:
            if client in self._times and 0 <= now - self._times[client] < LAST_USED_EVERY:
                return
            self._times[client] = now
            while len(self._times) > store.MAX_RECORDS:
                del self._times[min(self._times, key=self._times.get)]
            try:
                store.write_atomically(self.path, json.dumps(self._times).encode(), 0o600)
            except OSError:
                pass


class Window:
    """Sliding limits by key.  `take` counts the event and returns 0, or the seconds to wait."""

    def __init__(self, limits, monotonic=time.monotonic):
        self.limits, self.monotonic = tuple(limits), monotonic  # ((count, seconds), ...)
        self._lock = threading.Lock()
        self._events = {}

    def take(self, key="") -> int:
        now = self.monotonic()
        longest = max(seconds for _, seconds in self.limits)
        with self._lock:
            for other in [k for k, v in self._events.items() if not v or now - v[-1] >= longest]:
                del self._events[other]
            events = self._events.setdefault(key, collections.deque())
            while events and now - events[0] >= longest:
                events.popleft()
            wait = self._blocked(events, now)[0]
            if not wait:
                events.append(now)
            return wait

    def blocked(self, key=""):
        """(seconds to wait, (count, seconds) of the limit that holds longest), or (0, None).  Counts nothing."""
        now = self.monotonic()
        with self._lock:
            return self._blocked(self._events.get(key, ()), now)

    def _blocked(self, events, now):
        longest, limit = 0, None
        for count, seconds in self.limits:
            recent = [moment for moment in events if now - moment < seconds]
            if len(recent) >= count:
                wait = max(1, int(recent[-count] + seconds - now) + 1)
                if wait > longest:
                    longest, limit = wait, (count, seconds)
        return longest, limit


class Refuse(Exception):
    def __init__(self, status, message, headers=None, audit=None, client=None):
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}
        self.audit, self.client = audit, client


class Gone(Exception):
    """Nobody to answer."""


def parse_head(head: bytes):
    """(method, target, {name: [values]}) or Refuse.  Chunked bodies are refused on HTTP/1.0."""
    lines = head.decode("latin-1").split("\r\n")
    bad = Refuse(400, "That request is not valid.")
    if len(lines) - 1 > HEADER_LINES:
        raise Refuse(431, "Too many headers.")
    if any("\r" in line or "\n" in line or "\0" in line for line in lines):
        raise bad
    first = lines[0].split(" ")
    if len(first) != 3 or not TOKEN_CHARS.fullmatch(first[0]) or first[2] not in ("HTTP/1.1", "HTTP/1.0"):
        raise bad
    headers = {}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if not colon or not TOKEN_CHARS.fullmatch(name):  # also refuses folded lines and "Name :"
            raise bad
        headers.setdefault(name.lower(), []).append(value.strip(" \t"))
    if first[2] == "HTTP/1.0" and "transfer-encoding" in headers:
        raise bad
    return first[0], first[1], headers


class Connection:
    def __init__(self, sock):
        self.sock, self.thread = sock, None
        self.stage = "unsigned"  # then "signed", and "draining" once it holds no slot
        self.heard = False       # the whole header block has arrived

    def has_headers(self):
        """Without taking anything from the connection's own thread."""
        if self.heard:
            return True
        try:
            # Not sock.dup(): that would change the blocking mode the two descriptors share.
            with socket.socket(fileno=os.dup(self.sock.fileno())) as view:
                return b"\r\n\r\n" in view.recv(HEADER_CAP + 4, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except OSError:
            return False


class Server:
    def __init__(self, reader, protocol, hosts_path, state_directory, host=BIND, port=PORT, hosts_uids=None,
                 audit=None, header_timeout=HEADER_TIMEOUT, body_timeout=BODY_TIMEOUT,
                 write_timeout=WRITE_TIMEOUT, monotonic=time.monotonic, listener=None):
        if host != BIND:
            raise ValueError("the adapter listens on 127.0.0.1 only")
        self.reader, self.protocol = reader, protocol
        self.hosts_path = str(hosts_path)
        self.hosts_uids = reader.owner_uids if hosts_uids is None else frozenset(hosts_uids)
        self.port = port
        self.audit = audit or Audit(state_directory, monotonic=monotonic)
        self.last_used = LastUsed(state_directory)
        self.rate = Window(((PER_MINUTE, 60), (PER_DAY, 86400)), monotonic)
        self.failures = Window(((FAILURES_PER_MINUTE, 60),), monotonic)
        self.header_timeout, self.body_timeout = header_timeout, body_timeout
        self.write_timeout = write_timeout
        self._listener, self._handed = None, listener
        self._lock = threading.Lock()
        self._connections = []  # oldest first
        self._flight = threading.BoundedSemaphore(IN_FLIGHT)

    def in_use(self):
        with self._lock:
            return len(self._connections)

    # -- listening ----------------------------------------------------------------
    def open(self):
        """Takes the listening socket that was handed over, or binds one.  The service is always handed one; it
        is never shut down here, because systemd goes on holding it."""
        listener = self._handed or socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if self._handed is None:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((BIND, self.port))
                listener.listen(32)
            listener.setblocking(False)
        except BaseException:
            listener.close()
            raise
        self.port = listener.getsockname()[1]
        self._listener = listener

    def close(self):
        if self._listener is not None:
            self._listener.close()
            self._listener = None

    def serve(self, stop):
        while not stop.is_set():
            try:
                if not select.select([self._listener], [], [], 0.2)[0]:
                    continue
                connection = self._listener.accept()[0]
            except OSError:
                time.sleep(0.1)
                continue
            try:
                self._admit(connection)
            except Exception as error:
                LOG.error("a connection was dropped (%s)", type(error).__name__)
                connection.close()

    def _victim(self):
        """The connection to close so that a new one can be heard, or None.  Call with the lock held."""
        unsigned = [c for c in self._connections if c.stage == "unsigned"]
        if len(self._connections) >= THREADS:
            draining = [c for c in self._connections if c.stage == "draining"]
            if draining:
                return draining[0]
        elif len(unsigned) < UNSIGNED_SLOTS:
            return None
        # One whose headers are here is about to be judged, so an idle one goes first.
        return next((c for c in unsigned if not c.has_headers()), unsigned[0] if unsigned else None)

    def _admit(self, sock):
        with self._lock:
            victim = self._victim()
            if victim is not None:
                victim.stage = "draining"
                try:
                    victim.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if victim is not None:
            victim.thread.join(EVICT_WAIT)
        entry = Connection(sock)
        entry.thread = threading.Thread(target=self._handle, args=(entry,), daemon=True)
        with self._lock:
            if len(self._connections) >= THREADS:
                sock.close()
                return
            self._connections.append(entry)
        try:
            entry.thread.start()
        except RuntimeError:
            self._forget(entry)
            raise

    def _forget(self, entry):
        with self._lock:
            if entry in self._connections:
                self._connections.remove(entry)

    def _promote(self, entry):
        with self._lock:
            if entry.stage != "unsigned":
                raise Gone()
            if sum(c.stage == "signed" for c in self._connections) >= SLOTS:
                raise Refuse(503, BUSY, {"Retry-After": "5"}, audit="busy")
            entry.stage = "signed"

    # -- one connection -----------------------------------------------------------
    @staticmethod
    def _receive(connection, deadline, limit=65536):
        left = deadline - time.monotonic()
        if left <= 0:
            raise Gone()
        connection.settimeout(left)
        piece = connection.recv(limit)
        if not piece:
            raise Gone()
        return piece

    def _read_head(self, connection):
        """(head without the blank line, what already came after it)."""
        data = bytearray()
        deadline = time.monotonic() + self.header_timeout
        while True:
            end = data.find(b"\r\n\r\n")
            if end >= 0 and end <= HEADER_CAP:
                return bytes(data[:end]), bytes(data[end + 4:])
            if end >= 0 or len(data) > HEADER_CAP:
                raise Refuse(431, "The headers are too large.")
            data += self._receive(connection, deadline, 4096)

    def _allowed_hosts(self):
        hosts = {"%s:%d" % (BIND, self.port), "localhost:%d" % self.port}
        try:
            text = store.read_safely(self.hosts_path, self.hosts_uids, 4096).decode("ascii")
        except (OSError, store.StoreError, UnicodeDecodeError):
            return hosts
        for line in text.lower().split("\n"):
            if HOST_ENTRY.fullmatch(line.strip()):
                name = line.strip()
                hosts.add(name if ":" in name else "%s:%d" % (name, self.port))
        return hosts

    def _check(self, method, target, headers, entry):
        """(client, body length or None when chunked), after every check that comes before reading the body."""
        if target != PATH:
            raise Refuse(404, "There is nothing here.")
        host = headers.get("host", [])
        if len(host) != 1:
            raise Refuse(400, "That request is not valid.")
        if host[0].lower() not in self._allowed_hosts():
            raise Refuse(403, "This address is not allowed.", audit="bad_host")
        if "origin" in headers:
            raise Refuse(403, "Web pages may not connect.", audit="bad_origin")
        client = self._sign_in(headers.get("authorization", []))
        self._promote(entry)
        ident = client["id"]
        if method != "POST":
            raise Refuse(405, "Only POST is accepted.", {"Allow": "POST"})
        lengths = headers.get("content-length", [])
        encodings = headers.get("transfer-encoding", [])
        length = None
        if encodings:  # exactly one plain "chunked", never beside a length
            if lengths or len(encodings) != 1 or encodings[0].lower() != "chunked":
                raise Refuse(400, "That request is not valid.")
        else:
            if not lengths:
                raise Refuse(411, "Send the body with a Content-Length.")
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
                raise Refuse(400, "That request is not valid.")
            length = int(lengths[0])
            if length > BODY_CAP:
                raise Refuse(413, "The request is too large.", audit="too_large", client=ident)
        kind = headers.get("content-type", [])
        if len(kind) != 1 or kind[0].split(";")[0].strip().lower() != "application/json":
            raise Refuse(415, "Send JSON.")
        if len(headers.get("mcp-protocol-version", [])) > 1:
            raise Refuse(400, "That request is not valid.")
        if self.rate.take(ident):
            wait, limit = self.rate.blocked(ident)
            wait, (count, seconds) = max(1, wait), limit or (0, 0)
            message = TOO_MANY_A_DAY % count if seconds >= store.DAY else TOO_MANY
            raise Refuse(429, message, {"Retry-After": str(wait)}, audit="rate_limited", client=ident)
        return client, length

    def _sign_in(self, values):
        if len(values) > 1:
            raise Refuse(400, "That request is not valid.")
        scheme, _, token = (values[0] if values else "").partition(" ")
        client = self.reader.verify(token.strip()) if scheme.lower() == "bearer" else None
        if client:
            return client  # an accepted token never meets the limit on refused ones
        wait = self.failures.take()
        if wait:
            raise Refuse(429, TOO_MANY, {"Retry-After": str(wait)}, audit="signin_failed")
        raise Refuse(401, NOT_ACCEPTED, {"WWW-Authenticate": "Bearer"}, audit="signin_failed")

    @staticmethod
    def _encode(status, headers, body):
        lines = ["HTTP/1.1 %d %s" % (status, REASONS.get(status, "Error"))]
        lines += ["%s: %s" % item for item in headers.items()]
        lines += ["Content-Length: %d" % len(body), "Cache-Control: no-store", "Connection: close", "", ""]
        return "\r\n".join(lines).encode("latin-1") + body

    def _send(self, connection, data):
        deadline = time.monotonic() + self.write_timeout
        view = memoryview(data)
        while view:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            connection.settimeout(left)
            view = view[connection.send(view):]

    def _drain(self, connection):
        """Closing with bytes unread would reset the connection and could lose the answer."""
        connection.shutdown(socket.SHUT_WR)
        deadline, taken = time.monotonic() + DRAIN, 0
        while taken < DRAIN_CAP:
            taken += len(self._receive(connection, deadline))

    def _read_chunked(self, connection, rest, deadline, client):
        """(body, whether something was left unread).  No extensions and no trailers."""
        data, body, at = bytearray(rest), bytearray(), 0
        bad = Refuse(400, "That request is not valid.")
        large = Refuse(413, "The request is too large.", audit="too_large", client=client)

        def more():
            if len(data) > WIRE_CAP:
                raise large
            data.extend(self._receive(connection, deadline))

        while True:
            while data.find(b"\r\n", at) < 0:
                if len(data) - at > 8:
                    raise bad
                more()
            end = data.find(b"\r\n", at)
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,5}", bytes(data[at:end])):
                raise bad
            size, at = int(data[at:end], 16), end + 2
            if len(body) + size > BODY_CAP:
                raise large
            while len(data) < at + size + 2:
                more()
            if data[at + size:at + size + 2] != b"\r\n":
                raise bad
            body += data[at:at + size]
            at += size + 2
            if not size:
                return bytes(body), len(data) > at

    def _answer(self, entry):
        """(bytes to send, whether something may be left unread)."""
        connection = entry.sock
        head, rest = self._read_head(connection)
        entry.heard = True
        method, target, headers = parse_head(head)
        client, length = self._check(method, target, headers, entry)
        if "100-continue" in [v.lower() for v in headers.get("expect", [])] and (length is None or len(rest) < length):
            self._send(connection, b"HTTP/1.1 100 Continue\r\n\r\n")
        deadline = time.monotonic() + self.body_timeout
        if length is None:
            body, unread = self._read_chunked(connection, rest, deadline, client["id"])
        else:
            body = bytearray(rest)
            while len(body) < length:
                body += self._receive(connection, deadline)
            body, unread = bytes(body[:length]), len(body) > length
        self.last_used.seen(client["id"])
        if not self._flight.acquire(timeout=SLOT_WAIT):
            raise Refuse(503, BUSY, {"Retry-After": "5"}, audit="busy", client=client["id"])
        started = time.monotonic()
        try:
            version = headers.get("mcp-protocol-version", [None])[0]
            response = self.protocol.handle(body, version, client)
        finally:
            self._flight.release()
        if response.event:
            self.audit.record(response.event, client["id"], response.tool, response.ok,
                              (time.monotonic() - started) * 1000, len(response.body))
        return self._encode(response.status, response.headers, response.body), unread

    def _handle(self, entry):
        connection = entry.sock
        try:
            connection.setblocking(True)
            try:
                data, unread = self._answer(entry)
            except Refuse as refused:
                if refused.audit:
                    self.audit.refusal(refused.audit, refused.client)
                headers = dict(refused.headers, **{"Content-Type": "text/plain; charset=utf-8"})
                data, unread = self._encode(refused.status, headers, (refused.message + "\n").encode()), True
            self._send(connection, data)
            if unread:
                with self._lock:
                    entry.stage = "draining"  # the slot is free while the rest is read away
                self._drain(connection)
        except (Gone, OSError):
            pass  # the client went away or was too slow
        except Exception as error:
            LOG.error("a request failed (%s)", type(error).__name__)
            try:
                self._send(connection, self._encode(500, {}, b""))
            except OSError:
                pass
        finally:
            self._forget(entry)
            connection.close()
