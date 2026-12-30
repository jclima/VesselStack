"""The adapter's side of Boat Chat's tools socket: health, describe and call.

One connection carries one JSON line each way.  Stdlib only.  Nothing is ever sent twice.  NotSent means
nothing reached Boat Chat; Unconfirmed means the request left and no usable answer came back.
"""
from __future__ import annotations

import json
import os
import socket
import stat
import time
import unicodedata

DEFAULT_SOCKET = "/run/vesselstack-agent-tools/tools.sock"
TIMEOUT = 45.0            # for the whole exchange
REQUEST_CAP = 64 * 1024   # each cap is for the line without its newline
RESPONSE_CAP = 256 * 1024
MESSAGE_CAP = 300


class NotSent(Exception):
    """Nothing reached Boat Chat."""


class NotSendable(NotSent):
    """The arguments cannot be put into a request: too large, or not valid text or numbers."""


class Unconfirmed(Exception):
    """The request left, and no usable answer came back.  It may or may not have been acted on."""


class Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def one_line(text: object, limit: int = MESSAGE_CAP) -> str:
    return "".join(" " if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in str(text))[:limit]


class Client:
    """`owner_uid` is the Boat Chat account that must own the socket.  Without one nothing is sent."""

    def __init__(self, path: str = DEFAULT_SOCKET, owner_uid: int | None = None, timeout: float = TIMEOUT):
        self.path, self.owner_uid, self.timeout = str(path), owner_uid, timeout

    def health(self) -> dict:
        return self._call("health", {})

    def describe(self, client: dict) -> dict:
        return self._call("describe", {"client": client})

    def call(self, client: dict, name: str, arguments: dict, request_id: str) -> dict:
        return self._call("call", {"client": client, "name": name, "arguments": arguments,
                                   "request_id": request_id})

    def _call(self, op: str, args: dict) -> dict:
        try:
            line = json.dumps({"v": 1, "op": op, "args": args}, ensure_ascii=False, separators=(",", ":"),
                              allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise NotSendable() from None
        if len(line) > REQUEST_CAP:
            raise NotSendable()
        deadline = time.monotonic() + self.timeout
        try:
            found = os.lstat(self.path)  # lstat: a link to someone else's socket is not the socket
            if self.owner_uid is None or not stat.S_ISSOCK(found.st_mode) or found.st_uid != self.owner_uid:
                raise NotSent()
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError:
            raise NotSent() from None
        with connection:
            try:
                connection.settimeout(self.timeout)
                connection.connect(self.path)
            except OSError:
                raise NotSent() from None
            try:
                connection.settimeout(max(0.001, deadline - time.monotonic()))
                connection.sendall(line + b"\n")
            except OSError:
                pass  # part may have arrived, and a refusal may be waiting: read before deciding
            reply = self._receive(connection, deadline)
        if isinstance(reply, dict) and reply.get("ok") is True and isinstance(reply.get("result"), dict):
            return reply["result"]
        if isinstance(reply, dict) and reply.get("ok") is False and isinstance(reply.get("code"), str):
            raise Refused(one_line(reply["code"], 40), one_line(reply.get("message") or "The request was refused."))
        raise Unconfirmed()

    @staticmethod
    def _receive(connection, deadline: float):
        received = bytearray()
        try:
            while b"\n" not in received:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(received) > RESPONSE_CAP:
                    raise Unconfirmed()
                connection.settimeout(remaining)
                part = connection.recv(65536)
                if not part:
                    raise Unconfirmed()
                received += part
            end = received.index(b"\n")
            if end > RESPONSE_CAP:
                raise Unconfirmed()
            return json.loads(bytes(received[:end]).decode("utf-8"))
        except (OSError, ValueError, RecursionError):  # socket.timeout is an OSError
            raise Unconfirmed() from None
