#!/usr/bin/env python3
"""Local MCP adapter: the HTTP front, over real loopback sockets with a fake Boat Chat.  All data is
fictional."""
from __future__ import annotations

import http.client
import importlib.util
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "agent-mcp", ROOT / "tests" / "fixtures"):
    sys.path.insert(0, str(_path))
import mcp_admin
import mcp_clients
import mcp_http
import mcp_protocol
import mcp_tools_client
from agent_mcp_fake import ENVELOPE, FakeBoatChat

# not `import server`: agent-write has a module of that name in the same test process
_spec = importlib.util.spec_from_file_location("agent_mcp_server", str(ROOT / "agent-mcp" / "server.py"))
entry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entry)


class Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


class Case(unittest.TestCase):
    reply = None

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.state = os.path.join(self.dir, "state")
        os.mkdir(self.state)
        self.logs = Logs()
        mcp_http.LOG.addHandler(self.logs)
        self.addCleanup(mcp_http.LOG.removeHandler, self.logs)
        self.fake = FakeBoatChat(self.reply)
        self.addCleanup(self.fake.close)
        self.admin = mcp_admin.Admin(self.dir, self.state, uid=-1, state_uids={os.geteuid()})
        record, self.token = self.admin.add("laptop")
        self.ident = record["id"]
        self.now = 1000.0
        self.server = self.start()

    def start(self, **kwargs):
        reader = mcp_clients.Reader(os.path.join(self.dir, "clients.json"), {os.geteuid()},
                                    mcp_clients.Clock(os.path.join(self.state, "clock.json")))
        boat = mcp_tools_client.Client(self.fake.path, os.getuid(), timeout=5)
        kwargs.setdefault("monotonic", lambda: self.now)
        server = mcp_http.Server(reader, mcp_protocol.Protocol(boat), os.path.join(self.dir, "hosts"),
                                 self.state, port=0, **kwargs)
        server.open()
        stop = threading.Event()
        thread = threading.Thread(target=server.serve, args=(stop,), daemon=True)
        thread.start()

        def finish():
            stop.set()
            thread.join(2)
            server.close()
        self.addCleanup(finish)
        return server

    # -- helpers ----------------------------------------------------------------
    def headers(self, token=None, **extra):
        found = {"Host": "127.0.0.1:%d" % self.server.port, "Authorization": "Bearer " + (token or self.token),
                 "Content-Type": "application/json"}
        found.update({k.replace("_", "-"): v for k, v in extra.items()})
        return {k: v for k, v in found.items() if v is not None}

    def raw(self, data, finish=False, timeout=5):
        """Everything the server sends for these bytes."""
        with socket.create_connection(("127.0.0.1", self.server.port), timeout) as connection:
            connection.sendall(data)
            if finish:
                connection.shutdown(socket.SHUT_WR)
            received = bytearray()
            while True:
                try:
                    piece = connection.recv(65536)
                except ConnectionResetError:
                    break
                if not piece:
                    break
                received += piece
        return bytes(received)

    def request(self, body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', method="POST", target="/mcp",
                token=None, lines=None, **extra):
        headers = self.headers(token, **extra)
        headers.setdefault("Content-Length", str(len(body)))
        head = ["%s %s HTTP/1.1" % (method, target)] + ["%s: %s" % item for item in headers.items()]
        head += lines or []
        return self.parse(self.raw(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body))

    @staticmethod
    def parse(data):
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers = dict(line.split(": ", 1) for line in lines[1:])
        return int(lines[0].split(" ")[1]), headers, body

    def status(self, **kwargs):
        return self.request(**kwargs)[0]

    def audit(self):
        path = Path(self.state, "audit.jsonl")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def wait_idle(self):
        end = time.monotonic() + 5
        while self.server.in_use() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.server.in_use(), 0)


class CheckTests(Case):
    def test_listens_on_loopback_only(self):
        for host in ("0.0.0.0", "", "::", "localhost", "192.0.2.1"):
            with self.assertRaises(ValueError):
                mcp_http.Server(self.server.reader, None, "x", self.state, host=host)
        self.assertEqual(self.server._listener.getsockname()[0], "127.0.0.1")

    def test_path(self):
        for target in ("/", "/mcp/", "/mcp?x=1", "/mcp?token=a", "/.well-known/oauth-protected-resource",
                       "/.well-known/oauth-authorization-server", "http://127.0.0.1/mcp"):
            status, headers, _ = self.request(target=target, token="x")
            self.assertEqual(status, 404, target)
            self.assertNotIn("WWW-Authenticate", headers)

    def test_host(self):
        for host in ("evil.example", "127.0.0.1", "127.0.0.1:1", "boat.tail0.ts.net:8791", ""):
            self.assertEqual(self.status(Host=host), 403, host)
        self.assertEqual(self.status(Host=None), 400)
        self.assertEqual(self.status(lines=["Host: 127.0.0.1:%d" % self.server.port]), 400)
        self.assertEqual(self.status(Host="LOCALHOST:%d" % self.server.port), 200)
        path = os.path.join(self.dir, "hosts")
        Path(path).write_text("boat.example.ts.net:8791\nbad host\n")
        os.chmod(path, 0o640)
        self.assertEqual(self.status(Host="boat.example.ts.net:8791"), 200)
        os.chmod(path, 0o666)
        self.assertEqual(self.status(Host="boat.example.ts.net:8791"), 403)

    def test_origin(self):
        for origin in ("null", "http://127.0.0.1:8791", "https://evil.example", ""):
            self.assertEqual(self.status(Origin=origin), 403)

    def test_bearer(self):
        for value in (None, "", "Basic " + self.token, "Bearer", "Bearer nonsense", "Bearer " + self.token + "x"):
            status, headers, body = self.request(Authorization=value)
            self.assertEqual((status, headers["WWW-Authenticate"]), (401, "Bearer"), value and value[:12])
            self.assertIn(mcp_http.NOT_ACCEPTED.encode(), body)
        self.assertEqual(self.status(Authorization="bearer " + self.token), 200)
        self.assertEqual(self.status(lines=["Authorization: Bearer " + self.token]), 400)

    def test_forwarded_headers_change_nothing(self):
        self.assertEqual(self.status(token="x", X_Forwarded_For="127.0.0.1", Tailscale_User_Login="a@b"), 401)

    def test_removal_and_a_damaged_store_apply_to_the_next_request(self):
        self.assertEqual(self.status(), 200)
        self.admin.revoke("laptop")
        self.assertEqual(self.status(), 401)
        _, other = self.admin.add("tablet")
        self.assertEqual(self.status(token=other), 200)
        Path(self.dir, "clients.json").write_text("{")
        self.assertEqual(self.status(token=other), 401)

    def test_method_type_and_size(self):
        for method in ("GET", "DELETE", "PUT", "OPTIONS", "HEAD"):
            status, headers, _ = self.request(method=method, body=b"", Content_Type=None)
            self.assertEqual((status, headers["Allow"]), (405, "POST"))
        self.assertEqual(self.status(method="GET", token="x"), 401)
        self.assertEqual(self.status(Content_Type="text/plain"), 415)
        self.assertEqual(self.status(Content_Type="application/json; charset=utf-8"), 200)
        self.assertEqual(self.status(body=b"x" * 70 * 1024), 413)
        self.assertEqual(self.fake.requests, [])


class MalformedTests(Case):
    def head(self, *lines, start="POST /mcp HTTP/1.1"):
        base = [start, "Host: 127.0.0.1:%d" % self.server.port, "Authorization: Bearer " + self.token,
                "Content-Type: application/json"]
        return ("\r\n".join(base + list(lines)) + "\r\n\r\n").encode("latin-1")

    def code(self, data, **kwargs):
        answer = self.raw(data, **kwargs)
        return self.parse(answer)[0] if answer else None

    def test_content_length_and_transfer_encoding(self):
        self.assertEqual(self.code(self.head()), 411)
        for lines in (("Content-Length: 2", "Content-Length: 2"), ("Content-Length: 2", "Content-Length: 3"),
                      ("Content-Length: -1",), ("Content-Length: +2",), ("Content-Length: 2, 2",),
                      ("Content-Length: 0x2",), ("Content-Length: ",),
                      ("Content-Length: 2", "Transfer-Encoding: chunked"), ("Transfer-Encoding: chunked, gzip",),
                      ("Transfer-Encoding: chunked", "Transfer-Encoding: chunked"),
                      ("Transfer-Encoding: identity", "Content-Length: 2")):
            self.assertEqual(self.code(self.head(*lines) + b"{}"), 400, lines)
        self.assertEqual(self.code(self.head("Content-Length: 999999999999")), 413)
        self.assertEqual(self.fake.requests, [])

    def test_request_lines_and_header_syntax(self):
        for start in ("POST /mcp", "POST  /mcp HTTP/1.1", "POST /mcp HTTP/2.0", "PO ST /mcp HTTP/1.1", ""):
            self.assertEqual(self.code(self.head(start=start)), 400, start)
        for line in ("Content-Length : 2", " folded: x", "no-colon", "X: a\nContent-Length: 2", "X: \0"):
            self.assertEqual(self.code(self.head(line)), 400, repr(line))
        self.assertEqual(self.code(self.head(*["X-%d: a" % n for n in range(80)])), 431)
        self.assertEqual(self.code(self.head("X: " + "a" * 200000)), 431)
        self.assertEqual(self.code(b"A" * 20000), 431)
        self.assertEqual(self.code(self.head("Content-Length: 2", "MCP-Protocol-Version: 2025-06-18",
                                             "MCP-Protocol-Version: 2025-06-18") + b"{}"), 400)
        self.wait_idle()

    def test_half_sent_bodies_and_heads(self):
        self.assertIsNone(self.code(self.head("Content-Length: 50") + b"{", finish=True))
        self.assertIsNone(self.code(b"POST /mcp HT", finish=True))
        self.assertIsNone(self.code(b"", finish=True))
        self.wait_idle()
        self.assertEqual(self.fake.requests, [])

    def test_slow_clients_are_cut_off_at_one_deadline(self):
        self.server.header_timeout = self.server.body_timeout = 0.4
        for start, drip in ((b"POST /mcp HTTP/1.1\r\n", b"X-a: b\r\n"),
                            (self.head("Content-Length: 500"), b" ")):
            began = time.monotonic()
            with socket.create_connection(("127.0.0.1", self.server.port), 5) as connection:
                connection.sendall(start)
                connection.settimeout(0.1)
                while time.monotonic() - began < 4:
                    try:
                        if not connection.recv(10):
                            break
                    except socket.timeout:
                        try:
                            connection.sendall(drip)
                        except OSError:
                            break
                    except OSError:
                        break
            self.assertLess(time.monotonic() - began, 2)
        self.wait_idle()

    def test_one_request_per_connection_after_an_error_or_a_success(self):
        smuggled = self.head("Content-Length: 40") + b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        first = self.head("Content-Length: 2").replace(b"Bearer ", b"Bearer x") + b"{}"
        for data, expected in ((first + smuggled, 401), (smuggled + smuggled, 200)):
            answer = self.raw(data)
            self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
            status, headers, _ = self.parse(answer)
            self.assertEqual((status, headers["Connection"]), (expected, "close"))

    def test_expect_continue(self):
        body = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        with socket.create_connection(("127.0.0.1", self.server.port), 5) as connection:
            connection.sendall(self.head("Content-Length: %d" % len(body), "Expect: 100-continue"))
            self.assertTrue(connection.recv(100).startswith(b"HTTP/1.1 100 "))
            connection.sendall(body)
            self.assertIn(b" 200 ", connection.recv(1000))

    PING = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'

    def chunked(self, wire, *lines):
        return self.code(self.head("Transfer-Encoding: chunked", *lines) + wire, finish=True)

    def test_a_chunked_body(self):
        body = self.PING
        whole = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
        split = b"".join(b"1\r\n%c\r\n" % byte for byte in body) + b"0\r\n\r\n"
        for wire in (whole, split):
            self.assertEqual(self.chunked(wire), 200, wire[:40])

    def test_ambiguous_or_oversize_chunked_bodies(self):
        for wire in (b"2;a=b\r\n{}\r\n0\r\n\r\n", b"0x2\r\n{}\r\n0\r\n\r\n", b" 2\r\n{}\r\n0\r\n\r\n",
                     b"2\n{}\n0\n\n\n", b"2\r\n{}XX0\r\n\r\n", b"2\r\n{}\r\n0\r\nX-Trailer: a\r\n\r\n",
                     b"-1\r\n\r\n", b"\r\n", b"000000002\r\n{}\r\n0\r\n\r\n"):
            self.assertEqual(self.chunked(wire), 400, wire)
        self.assertEqual(self.chunked(b"10001\r\n"), 413)
        self.assertEqual(self.chunked(b"8000\r\n" + b"a" * 0x8000 + b"\r\n8001\r\n"), 413)
        self.assertEqual(self.chunked(b"1\r\na\r\n" * 15000), 413)
        self.assertIsNone(self.chunked(b"5\r\n{}"))
        self.assertEqual(self.chunked(b"0\r\n\r\n", "Content-Length: 0"), 400)
        self.wait_idle()
        self.assertEqual(self.fake.requests, [])

    def test_a_chunked_body_needs_http_1_1(self):
        wire = self.head("Transfer-Encoding: chunked", start="POST /mcp HTTP/1.0") + b"2\r\n{}\r\n0\r\n\r\n"
        self.assertEqual(self.code(wire), 400)
        self.assertEqual(self.fake.requests, [])

    def test_looking_at_a_connection_leaves_its_blocking_mode_alone(self):
        mine, theirs = socket.socketpair()
        with mine, theirs:
            entry = mcp_http.Connection(mine)
            self.assertFalse(entry.has_headers())
            self.assertTrue(os.get_blocking(mine.fileno()))
            theirs.sendall(b"a\r\n\r\n")
            self.assertTrue(entry.has_headers())
            self.assertEqual(mine.recv(10), b"a\r\n\r\n")

    def test_a_full_unsigned_pool_closes_the_oldest(self):
        held = [socket.create_connection(("127.0.0.1", self.server.port), 5) for _ in range(30)]
        try:
            time.sleep(0.5)
            self.assertLessEqual(self.server.in_use(), mcp_http.THREADS)
            held[0].settimeout(2)
            self.assertEqual(held[0].recv(100), b"")
            self.assertEqual(self.status(), 200)
        finally:
            for connection in held:
                connection.close()
        self.wait_idle()

    def test_signed_in_clients_succeed_beside_twelve_looping_bad_peers(self):
        stop, most = threading.Event(), [0]
        starts = [b"", b"POST /mcp HTTP/1.1\r\n", b"POST /nowhere HTTP/1.1\r\nHost: x\r\n\r\n"]

        def peer(start):
            while not stop.is_set():
                try:
                    with socket.create_connection(("127.0.0.1", self.server.port), 5) as connection:
                        connection.sendall(start)
                        connection.settimeout(0.2)
                        while not stop.is_set():
                            try:
                                if not connection.recv(1000):
                                    break
                            except socket.timeout:
                                pass
                except OSError:
                    pass

        peers = [threading.Thread(target=peer, args=(starts[n % 3],), daemon=True) for n in range(12)]
        for thread in peers:
            thread.start()
        try:
            time.sleep(0.3)
            for _ in range(20):
                self.assertEqual(self.status(), 200)
                most[0] = max(most[0], self.server.in_use())
        finally:
            stop.set()
            for thread in peers:
                thread.join(5)
        self.assertLessEqual(most[0], mcp_http.THREADS)
        self.assertLess(mcp_http.THREADS, 32)

    def test_five_simultaneous_requests_wait_for_their_turn(self):
        handle = self.server.protocol.handle

        def slow(*args):
            time.sleep(0.5)
            return handle(*args)

        self.server.protocol.handle = slow
        found = []
        threads = [threading.Thread(target=lambda: found.append(self.status())) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(found, [200] * 5)

    def test_only_four_requests_are_answered_at_once(self):
        for _ in range(mcp_http.IN_FLIGHT):
            self.server._flight.acquire()
        waits = mock.patch.object(mcp_http, "SLOT_WAIT", 0.2)
        waits.start()
        self.addCleanup(waits.stop)
        try:
            self.assertEqual(self.status(), 503)
        finally:
            for _ in range(mcp_http.IN_FLIGHT):
                self.server._flight.release()


class LimitTests(Case):
    def test_thirty_a_minute_and_six_hundred_a_day(self):
        for _ in range(30):
            self.assertEqual(self.status(), 200)
        status, headers, body = self.request()
        self.assertEqual((status, headers["Retry-After"]), (429, "61"))
        self.assertIn(mcp_http.TOO_MANY.encode(), body)
        _, other = self.admin.add("tablet")
        self.assertEqual(self.status(token=other), 200, "each token has its own count")
        self.now += 61
        self.assertEqual(self.status(), 200)
        window = mcp_http.Window(((30, 60), (600, 86400)), lambda: self.now)
        for _ in range(20):
            self.assertEqual(sum(window.take("a") == 0 for _ in range(30)), 30)
            self.now += 60
        self.assertGreater(window.take("a"), 80000)

    def test_the_daily_limit_says_so_and_when(self):
        self.server.rate = mcp_http.Window(((3, 60), (5, 86400)), lambda: self.now)
        for _ in range(3):
            self.assertEqual(self.status(), 200)
        self.now += 61
        for _ in range(2):
            self.assertEqual(self.status(), 200)
        # The day's requests are used up, and two more would fit in this minute.
        status, headers, body = self.request()
        self.assertEqual((status, headers["Retry-After"]), (429, str(86400 - 61 + 1)))
        self.assertIn(b"5 requests in 24 hours", body)
        self.assertNotIn(b"a minute", body)
        self.now += 86400 - 61 - 3  # nearly over: a short wait, and still the daily limit
        status, headers, body = self.request()
        self.assertEqual((status, headers["Retry-After"]), (429, "4"))
        self.assertIn(b"24 hours", body)
        self.now += 4
        self.assertEqual(self.status(), 200)
        both = mcp_http.Window(((2, 60), (2, 86400)), lambda: self.now)
        self.assertEqual((both.take("a"), both.take("a")), (0, 0))
        self.assertEqual(both.blocked("a"), (86401, (2, 86400)), "both are full: the longer wait is the true one")

    def test_a_flood_of_bad_tokens_does_not_lock_out_a_good_one(self):
        statuses = [self.status(token="bad") for _ in range(25)]
        self.assertEqual((statuses.count(401), statuses.count(429)), (10, 15))
        self.assertEqual(self.status(), 200)
        self.assertEqual([r["event"] for r in self.audit()], ["signin_failed"])
        self.now += 61
        self.assertEqual(self.status(token="bad"), 401)
        self.assertEqual(self.audit()[-1]["repeats"], 24)


class SessionTests(Case):
    """The two client handshakes, as mcp-facts.md describes them."""

    def post(self, document, version=None, **extra):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if version:
            headers["MCP-Protocol-Version"] = version
        headers.update(extra)
        connection.request("POST", "/mcp", json.dumps(document), headers)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status, response.getheader("Content-Type"), body

    def session(self, version):
        status, _, body = self.post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "example", "version": "1"}}})
        self.assertEqual((status, json.loads(body)["result"]["protocolVersion"]), (200, version))
        status, _, body = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, version)
        self.assertEqual((status, body), (202, b""))
        tools = json.loads(self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, version)[2])
        self.assertEqual(len(tools["result"]["tools"]), 2)
        status, _, body = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                     "params": {"name": "boat_overview", "arguments": {}}}, version)
        self.assertEqual(json.loads(json.loads(body)["result"]["content"][0]["text"]), ENVELOPE)
        self.assertEqual(self.fake.calls()[-1]["args"]["client"], {"id": self.ident, "name": "laptop"})

    def test_codex(self):
        self.session("2025-06-18")

    def test_claude_code_probes_then_falls_back(self):
        status, kind, body = self.post(
            {"jsonrpc": "2.0", "id": 0, "method": "server/discover", "params": {"_meta": {}}}, "2026-07-28",
            **{"Mcp-Method": "server/discover"})
        self.assertEqual(status, 400)
        self.assertTrue(kind.startswith("text/plain"))
        self.assertNotIn(b"jsonrpc", body)
        self.session("2025-11-25")

    def test_a_first_call_makes_one_exchange(self):
        status, _, _ = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "boat_overview"}}, "2025-06-18")
        self.assertEqual((status, [r["op"] for r in self.fake.requests]), (200, ["call"]))

    def test_an_id_less_call_reaches_nothing(self):
        self.assertEqual(self.post({"jsonrpc": "2.0", "method": "tools/call",
                                    "params": {"name": "propose_automation"}})[0], 202)
        self.assertEqual(self.fake.requests, [])


class UnconfirmedTests(Case):
    @staticmethod
    def reply(request):
        return None if request["op"] == "call" else FakeBoatChat.answer(request)

    def test_an_unconfirmed_proposal_is_sent_once_and_reported(self):
        status, _, body = self.request(body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                        "params": {"name": "propose_automation"}}).encode())
        result = json.loads(body)["result"]
        self.assertEqual((status, result["isError"], result["content"][0]["text"]),
                         (200, True, mcp_protocol.MAY_HAVE_SENT))
        self.assertEqual(len(self.fake.calls()), 1)


class AuditTests(Case):
    def test_no_token_argument_result_or_address_in_logs_or_files(self):
        secret = self.token.split("_", 2)[2]
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "boat_overview", "arguments": {"note": "private words"}}}
        self.assertEqual(self.status(body=json.dumps(call).encode()), 200)
        call["params"]["name"] = self.token
        self.status(body=json.dumps(call).encode())
        self.status(token=self.token + "x")
        self.status(target="/mcp?t=" + self.token)
        self.status(body=self.token.encode())
        with mock.patch.object(self.server.protocol, "handle", side_effect=RuntimeError(self.token)):
            self.assertEqual(self.status(), 500)
        self.wait_idle()
        everything = "".join(self.logs.lines) + "".join(
            p.read_text() for p in Path(self.dir).rglob("*") if p.is_file())
        for hidden in (secret, "private words", "12.8", "127.0.0.1"):
            self.assertNotIn(hidden, everything)
        rows = self.audit()
        self.assertEqual([(r["event"], r["tool"]) for r in rows[:2]],
                         [("call", "boat_overview"), ("call", "unknown")])
        self.assertEqual(set(rows[0]), {"t", "client", "event", "tool", "ok", "ms", "bytes"})
        self.assertEqual(rows[0]["client"], self.ident)

    def test_rotation_and_an_unwritable_audit_file(self):
        audit = mcp_http.Audit(self.state, cap=300)
        for _ in range(20):
            audit.record("list", "0a1b2c3d")
        sizes = [p.stat().st_size for p in Path(self.state).glob("audit.jsonl*")]
        self.assertEqual(len(sizes), 2)
        self.assertTrue(all(size <= 300 for size in sizes))
        self.server.audit.path = "/nonexistent/audit.jsonl"
        call = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
        self.assertEqual((self.status(body=call), self.status(body=call)), (200, 200))
        self.assertEqual(len([l for l in self.logs.lines if "audit" in l]), 1)

    def test_last_used_is_written_at_most_every_five_minutes(self):
        wall = [1800000000]
        used = mcp_http.LastUsed(self.state, lambda: wall[0])
        with mock.patch.object(mcp_clients, "write_atomically", wraps=mcp_clients.write_atomically) as write:
            for step in (0, 1, 298, 1, 0):
                wall[0] += step
                used.seen("0a1b2c3d")
        self.assertEqual(write.call_count, 2)
        self.status()
        self.wait_idle()
        self.assertIsNotNone(self.admin.list()[0]["last_used"])


class HandedSocketTests(unittest.TestCase):
    """The adapter takes the one socket systemd hands it and nothing else."""

    def listening(self, family=socket.AF_INET, kind=socket.SOCK_STREAM, listen=True, address="127.0.0.1"):
        made = socket.socket(family, kind)
        self.addCleanup(made.close)
        made.bind((address, 0))
        if listen:
            made.listen(1)
        return made

    def env(self, **changes):
        return dict({"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "1"}, **changes)

    def take(self, made, env=None, port=None):
        return entry.inherited(self.env() if env is None else env, made.getsockname()[1] if port is None else port,
                               fd=os.dup(made.fileno()))

    @unittest.skipUnless(sys.platform == "linux", "a handed socket is checked the Linux way")
    def test_the_right_socket_is_taken(self):
        made = self.listening()
        taken = self.take(made)
        self.addCleanup(taken.close)
        self.assertEqual(made.getsockname(), taken.getsockname())
        self.assertFalse(taken.get_inheritable())

    def test_anything_else_is_refused(self):
        made = self.listening()
        for env in ({}, self.env(LISTEN_PID="1"), self.env(LISTEN_FDS="2"), self.env(LISTEN_FDS="0")):
            with self.assertRaises(entry.ConfigError):
                self.take(made, env=env)
        wrong = [(made, made.getsockname()[1] + 1), (self.listening(listen=False), None),
                 (self.listening(address="0.0.0.0"), None), (self.listening(kind=socket.SOCK_DGRAM, listen=False), None)]
        for other, port in wrong:
            with self.subTest(other=other.getsockname()), self.assertRaises(entry.ConfigError):
                self.take(other, port=port)
        with tempfile.TemporaryFile() as handle, self.assertRaises(entry.ConfigError):
            entry.inherited(self.env(), 8791, fd=os.dup(handle.fileno()))

    def test_without_a_handed_socket_the_adapter_does_not_bind(self):
        with self.assertRaises(entry.ConfigError):
            entry.build({"AGENT_MCP_CHAT_UID": "1000", "AGENT_MCP_DIR": tempfile.gettempdir(),
                         "STATE_DIRECTORY": tempfile.gettempdir()})

    @unittest.skipUnless(sys.platform == "linux", "a handed socket is checked the Linux way")
    def test_a_closed_adapter_leaves_the_handed_socket_listening(self):
        """What keeps the port across a restart: closing the adapter's copy does not stop the listener."""
        made = self.listening()
        taken = self.take(made)
        server = mcp_http.Server(mock.Mock(owner_uids=frozenset()), mock.Mock(), "/nonexistent", tempfile.gettempdir(),
                                 port=made.getsockname()[1], listener=taken)
        server.open()
        server.close()
        socket.create_connection(made.getsockname(), timeout=2).close()


class ProcessTests(unittest.TestCase):
    def test_settings_that_do_not_allow_a_start(self):
        for env in ({}, {"AGENT_MCP_CHAT_UID": "x"}, {"AGENT_MCP_CHAT_UID": "0"},
                    {"AGENT_MCP_CHAT_UID": "1000", "AGENT_MCP_PORT": "70000"}):
            with self.assertRaises(entry.ConfigError):
                entry.build(env)

    def test_the_process_starts_stops_and_exits(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        env = {"PATH": os.environ["PATH"], "AGENT_MCP_CHAT_UID": "1000", "AGENT_MCP_PORT": "0", "AGENT_MCP_TEST_BIND": "1",
               "AGENT_MCP_DIR": directory, "STATE_DIRECTORY": directory, "PYTHONDONTWRITEBYTECODE": "1"}
        script = str(ROOT / "agent-mcp" / "server.py")
        process = subprocess.Popen([sys.executable, script], env=env, stderr=subprocess.PIPE, text=True)
        try:
            self.assertIn("listening on 127.0.0.1", process.stderr.readline())
            process.send_signal(signal.SIGTERM)
            self.assertEqual(process.wait(5), 0)
        finally:
            process.kill()
            process.stderr.close()
        del env["AGENT_MCP_CHAT_UID"]
        self.assertEqual(subprocess.run([sys.executable, script], env=env, stderr=subprocess.DEVNULL,
                                        timeout=10).returncode, 2)


if __name__ == "__main__":
    unittest.main()
