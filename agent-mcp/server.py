#!/usr/bin/env python3
"""The local MCP adapter process.  The work is in mcp_http.py and mcp_protocol.py.

Environment: AGENT_MCP_CHAT_UID (required: the account that owns Boat Chat's tools socket),
AGENT_MCP_TOOLS_SOCKET, AGENT_MCP_PORT, AGENT_MCP_DIR (the root-owned client list and host names) and
STATE_DIRECTORY (set by systemd).

The listening socket is not opened here: vesselstack-agent-mcp.socket holds 127.0.0.1:8791 and systemd hands it
over (LISTEN_PID, LISTEN_FDS), so that the port stays taken while this process is not running.  Exactly that one
socket is accepted.  AGENT_MCP_TEST_BIND=1 makes the process bind for itself; it is for tests only and the
service never sets it.
Exit codes: 0 stopped on request, 1 the system refused (worth another try), 2 the settings or the handed socket do
not allow a start.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcp_clients  # noqa: E402
import mcp_http  # noqa: E402
import mcp_protocol  # noqa: E402
import mcp_tools_client  # noqa: E402

LOG = logging.getLogger("vesselstack.agent_mcp")


class ConfigError(Exception):
    """A reason not to start.  The text is fixed and safe to log."""


def _number(env, name, default, low, high):
    text = env.get(name, default)
    if not (text.isascii() and text.isdigit() and low <= int(text) <= high):
        raise ConfigError("%s is not set to a usable number" % name)
    return int(text)


HANDED_FD = 3   # systemd's first handed descriptor


def inherited(env, port, fd=HANDED_FD):
    """The listening socket systemd handed to this process, or ConfigError."""
    if env.get("LISTEN_PID") != str(os.getpid()) or env.get("LISTEN_FDS") != "1":
        raise ConfigError("one listening socket must be handed over by vesselstack-agent-mcp.socket")
    try:
        listener = socket.socket(fileno=fd)
    except OSError:
        raise ConfigError("the handed descriptor is not a socket") from None
    try:
        right = (listener.family == socket.AF_INET and listener.type == socket.SOCK_STREAM
                 and listener.getsockname() == (mcp_http.BIND, port)
                 and listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 0)
    except OSError:
        right = False
    if not right:
        listener.detach()
        raise ConfigError("the handed socket is not listening on 127.0.0.1 port %d" % port)
    listener.set_inheritable(False)
    return listener


def build(env, owner_uids=frozenset({0})):
    """An opened server.  `owner_uids` is for tests; the service itself never passes it."""
    chat_uid = _number(env, "AGENT_MCP_CHAT_UID", "", 1, 2 ** 32 - 2)
    port = _number(env, "AGENT_MCP_PORT", str(mcp_http.PORT), 0, 65535)
    directory = env.get("AGENT_MCP_DIR") or mcp_clients.STORE_DIR
    state = (env.get("STATE_DIRECTORY") or mcp_clients.STATE_DIR).split(":")[0]
    clock = mcp_clients.Clock(os.path.join(state, mcp_clients.CLOCK_NAME))
    reader = mcp_clients.Reader(os.path.join(directory, mcp_clients.STORE_NAME), owner_uids, clock)
    boat = mcp_tools_client.Client(env.get("AGENT_MCP_TOOLS_SOCKET") or mcp_tools_client.DEFAULT_SOCKET,
                                   chat_uid)
    listener = None if env.get("AGENT_MCP_TEST_BIND") == "1" else inherited(env, port)
    server = mcp_http.Server(reader, mcp_protocol.Protocol(boat),
                             os.path.join(directory, mcp_clients.HOSTS_NAME), state, port=port, listener=listener)
    server.open()
    return server


def _quiet_hooks():
    """An uncaught exception is logged by its type only."""
    def note(kind):
        LOG.error("unexpected failure (%s)", kind.__name__)

    sys.excepthook = lambda kind, value, trace: note(kind)
    threading.excepthook = lambda args: note(args.exc_type)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    _quiet_hooks()
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    try:
        server = build(os.environ)
    except ConfigError as error:
        LOG.error("cannot start: %s", error)
        return 2
    except OSError as error:
        LOG.error("cannot start (%s)", type(error).__name__)
        return 1
    LOG.info("listening on 127.0.0.1 port %d", server.port)
    try:
        server.serve(stop)
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
