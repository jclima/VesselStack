"""Boat Chat's side of the write service's Unix socket (plan 3.7): submit, get and health only.

Stdlib only.  Imports nothing from app.py and reads no token.  Nothing is ever sent twice.
"""
from __future__ import annotations

import json
import os
import pwd
import socket
import stat
import time
import unicodedata

DEFAULT_SOCKET = "/run/vesselstack-agent-write/agent-write.sock"
SERVICE_USER = "vesselstack-write"
SUBMIT_TIMEOUT = 15.0  # the protocol's floor (plan 3.7): the service may use 10 s to read and 10 s to answer
READ_TIMEOUT = 10.0
REQUEST_CAP = 64 * 1024
RESPONSE_CAP = 256 * 1024
MESSAGE_CAP = 300


class NotSent(Exception):
    """Nothing reached the service."""


class Unconfirmed(Exception):
    """The request left, and no usable answer came back.  It may or may not have been acted on."""


class Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def one_line(text: object, limit: int = MESSAGE_CAP) -> str:
    return "".join(" " if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in str(text))[:limit]


def _owners() -> set[int]:
    try:
        return {0, pwd.getpwnam(SERVICE_USER).pw_uid}
    except KeyError:  # no service user on this computer: only root can be checked
        return {0}


class Client:
    def __init__(self, path: str | None = None, owner_uids: set[int] | None = None):
        self.path = path or os.environ.get("BOAT_CHAT_AGENT_WRITE_SOCKET") or DEFAULT_SOCKET
        self.owner_uids = _owners() if owner_uids is None else owner_uids

    def submit(self, payload: dict, label: str, unstated: list[str] | None = None) -> dict:
        """`unstated` names the fields the owner did not state.  The service only ever adds a warning for it."""
        origin = {"label": label, "unstated": list(unstated or [])}
        return self._call("submit", {"kind": "threshold_switch", "payload": payload, "origin": origin},
                          SUBMIT_TIMEOUT)

    def get(self, ident: str) -> dict:
        return self._call("get", {"id": ident}, READ_TIMEOUT)

    def health(self) -> dict:
        return self._call("health", {}, READ_TIMEOUT)

    def _call(self, op: str, args: dict, timeout: float) -> dict:
        line = json.dumps({"v": 1, "op": op, "args": args}, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(line) > REQUEST_CAP:
            raise NotSent()
        deadline = time.monotonic() + timeout  # one limit for the whole exchange, not one per read
        try:
            found = os.lstat(self.path)  # lstat: a link to someone else's socket is not the socket
            if not stat.S_ISSOCK(found.st_mode) or found.st_uid not in self.owner_uids:
                raise NotSent()
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError:
            raise NotSent() from None
        with connection:
            try:
                connection.settimeout(timeout)
                connection.connect(self.path)
            except OSError:
                raise NotSent() from None
            try:
                connection.settimeout(max(0.001, deadline - time.monotonic()))
                connection.sendall(line)
                received = bytearray()
                while b"\n" not in received:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or len(received) > RESPONSE_CAP:
                        raise Unconfirmed()
                    connection.settimeout(remaining)
                    part = connection.recv(65536)
                    if not part:
                        raise Unconfirmed()
                    received += part
                if received.index(b"\n") > RESPONSE_CAP:
                    raise Unconfirmed()
                reply = json.loads(bytes(received[:received.index(b"\n")]).decode("utf-8"))
            except (OSError, ValueError, RecursionError):  # socket.timeout is an OSError
                raise Unconfirmed() from None
        if isinstance(reply, dict) and reply.get("ok") is True and isinstance(reply.get("result"), dict):
            return reply["result"]
        if isinstance(reply, dict) and reply.get("ok") is False and isinstance(reply.get("code"), str):
            raise Refused(one_line(reply["code"], 40), one_line(reply.get("message") or "The request was refused."))
        raise Unconfirmed()
