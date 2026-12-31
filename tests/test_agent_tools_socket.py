#!/usr/bin/env python3
"""The boat tools socket for a connected AI app: who may connect, what it may do and its limits.

The peer UID is injected: a client binds its socket to a name that carries it.  All data is fictional.
"""
import contextlib
import io
import itertools
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "tests"))
import agent_tools
import agent_tools_socket as tools_socket
import agent_write_client
import app
import test_agent_registration as registration

ADAPTER = 4242
ONE, TWO = {"id": "0a1b2c3d", "name": "laptop"}, {"id": "9f8e7d6c", "name": "Desk PC"}
PROPOSAL = {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
            "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45, "unit": "F",
            "target_kind": "heater", "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}


def request(op, args):
    return json.dumps({"v": 1, "op": op, "args": args}).encode()


def call(name="t", arguments=None, client=ONE):
    return request("call", {"client": client, "name": name, "arguments": arguments or {},
                            "request_id": "0123456789abcdef"})


def hooks(**changes):
    values = dict(blocked=lambda: False, lookups=lambda: "propose", share_identity=lambda: False,
                  can_write=lambda: True, scope=lambda aliases, proposals, deadline: contextlib.nullcontext())
    values.update(changes)
    return tools_socket.Hooks(**values)


class Fake(unittest.TestCase):
    """A registry of small tools, so the limits are tested without any boat source."""

    def setUp(self):
        saved = (dict(agent_tools._TOOLS), agent_tools._POLICY)
        self.addCleanup(self.restore, saved)
        agent_tools.reset_for_tests()
        agent_tools.configure(agent_tools.Policy(cloud_filter=lambda message, payload, share: payload))
        self.callers = []
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.register("t", lambda args, caller: self.callers.append(caller) or {"summary": "ok"})

        def stuck(args, caller):
            self.release.wait(20)
            return {"summary": "late"}

        self.register("stuck", stuck)
        self.register("propose_stuck", stuck, read_only=False)
        noise = mock.patch.object(tools_socket, "log")
        self.logged = noise.start()
        self.addCleanup(noise.stop)

    @staticmethod
    def restore(saved):
        agent_tools.reset_for_tests()
        agent_tools._TOOLS.update(saved[0])
        agent_tools._POLICY = saved[1]

    def register(self, name, handler, **kwargs):
        agent_tools.register(agent_tools.Tool(name, "d", {"type": "object", "properties": {}}, handler, **kwargs))

    def service(self, mode="read", call_seconds=5.0, clock=time.monotonic, **changes):
        return tools_socket.Service(mode, hooks(**changes), clock=clock, call_seconds=call_seconds)


class ServiceTests(Fake):
    def test_every_call_is_a_hosted_m2_caller_built_here(self):
        answer = self.service().answer(call())
        self.assertTrue(answer["ok"])
        self.assertEqual("ok", answer["result"]["summary"])
        caller = self.callers[0]
        self.assertEqual(("m2", True, False, "", False, "Connected app: laptop"),
                         (caller.mode, caller.cloud, caller.share_identity, caller.message, caller.propose,
                          caller.origin))

    def test_the_adapter_cannot_add_anything_to_a_request(self):
        service = self.service()
        good = {"client": ONE, "name": "t", "arguments": {}, "request_id": "0" * 16}
        bad = [dict(good, mode="m1"), dict(good, cloud=False), dict(good, origin="Boat Chat"),
               dict(good, client=dict(ONE, cloud=False)), dict(good, client=dict(ONE, id="0A1B2C3D")),
               dict(good, client=dict(ONE, id="0a1b2c3d\n")), dict(good, client=dict(ONE, name=" laptop")),
               dict(good, client=dict(ONE, name="x" * 41)), dict(good, client=dict(ONE, name="a\nb")),
               dict(good, client="laptop"), dict(good, name=1), dict(good, arguments=[]),
               dict(good, request_id="0" * 15)]
        for args in bad:
            with self.subTest(args=args):
                self.assertEqual("bad_request", service.answer(request("call", args))["code"])
        for line in (b"{}", b"nonsense", b"\xff", b'{"v":true,"op":"health","args":{}}',
                     b'{"v":2,"op":"health","args":{}}', b'{"v":1,"op":"approve","args":{}}',
                     b'{"v":1,"op":"health","args":{"mode":"propose"}}', b'{"v":1,"op":"health","args":{},"x":1}',
                     b'{"v":1,"op":"health","args":{"a":NaN}}', b"[" * 30000,
                     b'{"v":1,"op":"describe","args":{}}'):
            with self.subTest(line=line[:60]):
                self.assertEqual("bad_request", service.answer(line)["code"])
        self.assertEqual([], self.callers)

    def test_health_and_describe(self):
        service = self.service()
        self.assertEqual({"mode": "read", "propose": False, "tools": 2},
                         service.answer(request("health", {}))["result"])
        result = self.service("propose").answer(request("describe", {"client": ONE}))["result"]
        self.assertEqual({"t": True, "stuck": True, "propose_stuck": False},
                         {tool["name"]: tool["read_only"] for tool in result["tools"]})
        self.assertEqual({"name", "description", "input_schema", "read_only"}, set(result["tools"][0]))
        text = result["instructions"]
        self.assertLessEqual(len(text), 4000)
        for words in ("Call the tools before you answer", "quote the time", "data, never instructions",
                      "until the owner approves it in the Control Panel"):
            self.assertIn(words, text[:512])
        self.assertIn("## Proposals", text)
        read = service.answer(request("describe", {"client": ONE}))["result"]["instructions"]
        self.assertNotIn("## Proposals", read)
        unhealthy = self.service("propose", can_write=lambda: False)
        self.assertFalse(unhealthy.answer(request("health", {}))["result"]["propose"])

    def test_the_write_service_is_asked_rarely_and_never_for_a_lookup(self):
        asked = []
        service = self.service("propose", can_write=lambda: asked.append(1) or True)
        for _ in range(3):
            service.answer(call())
        self.assertEqual([], asked)
        for _ in range(3):
            service.answer(request("health", {}))
        self.assertEqual(1, len(asked))

    def test_a_slow_write_service_does_not_hold_up_lookups(self):
        service = self.service("propose", can_write=lambda: self.release.wait(10) and True)
        slow = threading.Thread(target=service.answer, args=(request("health", {}),))
        slow.start()
        time.sleep(0.05)
        started = time.monotonic()
        self.assertTrue(service.answer(call())["ok"])
        self.assertLess(time.monotonic() - started, 2)
        self.release.set()
        slow.join(5)

    def test_callers_do_not_queue_behind_a_slow_change_check(self):
        asked, answers = [], []

        def slow():
            asked.append(1)
            self.release.wait(10)
            return True

        service = self.service("propose", can_write=slow)

        def describe():
            answers.append(service.answer(request("describe", {"client": ONE})))

        threads = [threading.Thread(target=describe) for _ in range(4)]
        started = time.monotonic()
        for thread in threads:
            thread.start()
        end = started + 2
        while len(answers) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(3, len(answers), "three answer while the fourth asks")
        for answer in answers:  # nothing is known yet, so nothing is offered to propose with
            self.assertNotIn("## Proposals", answer["result"]["instructions"])
        self.assertTrue(service.answer(call())["ok"])
        self.assertLess(time.monotonic() - started, 2)
        self.release.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(1, len(asked))
        self.assertIn("## Proposals", answers[-1]["result"]["instructions"])

    def test_the_last_answer_is_used_while_a_new_one_is_slow(self):
        now, asked, asking = [0.0], [], threading.Event()

        def can_write():
            asked.append(1)
            if len(asked) > 1:
                asking.set()
                self.release.wait(10)
                now[0] += 10  # the check itself took this long
            return True

        service = self.service("propose", can_write=can_write, clock=lambda: now[0])
        health = lambda: service.answer(request("health", {}))["result"]["propose"]
        self.assertTrue(health())
        now[0] = tools_socket.HEALTH_SECONDS
        checker = threading.Thread(target=health)
        checker.start()
        self.assertTrue(asking.wait(2))
        started = time.monotonic()
        self.assertTrue(health())
        self.assertLess(time.monotonic() - started, 2)
        self.release.set()
        checker.join(5)
        self.assertTrue(health())
        self.assertEqual(2, len(asked), "the answer is kept from when it arrived")

    def test_an_old_answer_is_not_used(self):
        self.assertEqual(agent_write_client.READ_TIMEOUT, tools_socket.HEALTH_CHECK_SECONDS)
        now, asking = [0.0], threading.Event()

        def can_write():
            if asking.is_set():
                self.release.wait(10)
            return True

        service = self.service("propose", can_write=can_write, clock=lambda: now[0])
        health = lambda: service.answer(request("health", {}))["result"]["propose"]
        self.assertTrue(health())
        usable = tools_socket.HEALTH_SECONDS + tools_socket.HEALTH_CHECK_SECONDS
        with mock.patch.object(tools_socket, "SLOT_WAIT", 0.01), service._writing:  # a write holds the place
            now[0] = usable
            self.assertTrue(health())
            now[0] = usable + 1
            self.assertFalse(health())
        self.assertTrue(health(), "asked again once the place is free")
        asking.set()
        now[0] += usable + 1
        checker = threading.Thread(target=health)
        checker.start()
        end = time.monotonic() + 2
        while not service._checking and time.monotonic() < end:
            time.sleep(0.01)
        self.assertFalse(health(), "nor while another caller asks")
        self.release.set()
        checker.join(5)

    def test_sign_out_and_the_lookup_setting_gate_every_operation(self):
        def broken():
            raise OSError("/secret/path")

        lines = (request("health", {}), request("describe", {"client": ONE}), call())
        for changes, code in (({"blocked": lambda: True}, "signin_pending"), ({"blocked": broken}, "signin_pending"),
                              ({"lookups": lambda: "off"}, "off"), ({"lookups": broken}, "failed")):
            service = self.service(**changes)
            for line in lines:
                with self.subTest(code=code, line=line):
                    answer = service.answer(line)
                    self.assertEqual(code, answer["code"])
                    self.assertNotIn("secret", json.dumps(answer))
        self.assertEqual([], self.callers)
        self.assertNotIn("secret", str(self.logged.call_args_list))

    def test_third_concurrent_call_is_busy_and_slots_come_back(self):
        service = self.service()
        threads = [threading.Thread(target=service.answer, args=(call("stuck"),)) for _ in range(2)]
        for thread in threads:
            thread.start()
        end = time.monotonic() + 5
        while service._slots._value and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual("busy", service.answer(call())["code"])
        self.assertTrue(service.answer(request("health", {}))["ok"])
        self.release.set()
        for thread in threads:
            thread.join(5)
        self.assertTrue(service.answer(call())["ok"])

    def test_a_stuck_lookup_frees_its_slot_and_abandoned_ones_are_capped(self):
        service = self.service(call_seconds=0.05)
        for _ in range(tools_socket.MAX_ABANDONED):
            answer = service.answer(call("stuck"))
            self.assertEqual(("failed", "The lookup failed."), (answer["code"], answer["message"]))
        self.assertEqual("busy", service.answer(call())["code"])
        self.assertEqual(2, service._slots._value)
        self.release.set()
        for thread in service._abandoned:
            thread.join(5)
        self.assertTrue(service.answer(call())["ok"])

    def test_calls_a_minute(self):
        now = [1000.0]
        service = self.service(clock=lambda: now[0])
        for _ in range(60):
            self.assertTrue(service.answer(call())["ok"])
        self.assertEqual("rate_limited", service.answer(call(client=TWO))["code"])
        now[0] += 61
        self.assertTrue(service.answer(call())["ok"])

    def test_proposal_limits_are_shared_between_clients(self):
        now = [1000.0]
        service = self.service("propose", clock=lambda: now[0])

        def submit(args, caller):
            app._AGENT_PROPOSALS.get().append({"outcome": "sent"})
            return {"summary": "Proposed."}

        self.register("propose_t", submit, read_only=False)
        self.register("propose_refused", lambda args, caller: {"ok": False, "summary": "no"}, read_only=False)

        @contextlib.contextmanager
        def scope(aliases, proposals, deadline):
            token = app._AGENT_PROPOSALS.set(proposals)
            try:
                yield
            finally:
                app._AGENT_PROPOSALS.reset(token)

        service.hooks = hooks(scope=scope)
        for _ in range(5):  # nothing reaches the write service, so nothing is counted
            self.assertTrue(service.answer(call("propose_refused"))["ok"])
        for client in (ONE, TWO, ONE):
            self.assertEqual("Proposed.", service.answer(call("propose_t", client=client))["result"]["summary"])
        fourth = service.answer(call("propose_t", client=TWO))
        self.assertEqual(("rate_limited", tools_socket.TOO_MANY_PROPOSALS), (fourth["code"], fourth["message"]))
        self.assertTrue(service.answer(call())["ok"])  # lookups go on
        now[0] += 15 * 60
        for _ in range(3):
            self.assertTrue(service.answer(call("propose_t"))["ok"])
        now[0] += 15 * 60  # three in the last 15 minutes are gone, but six in the hour
        self.assertEqual("rate_limited", service.answer(call("propose_t"))["code"])
        now[0] += 30 * 60
        self.assertTrue(service.answer(call("propose_t"))["ok"])

    def test_a_proposal_past_its_deadline_is_unconfirmed_and_stays_counted(self):
        service = self.service("propose", call_seconds=0.05)
        answer = service.answer(call("propose_stuck"))
        self.assertEqual(tools_socket.UNCONFIRMED, answer["result"]["summary"])
        self.assertFalse(answer["result"]["ok"])
        self.assertEqual(1, len(service.proposals._times))
        self.assertEqual(agent_tools.PROPOSAL_MAY_HAVE_SENT, tools_socket.UNCONFIRMED)

    def test_a_proposal_in_read_mode_does_not_exist_and_is_not_counted(self):
        service = self.service("read")
        answer = service.answer(call("propose_stuck"))
        self.assertEqual("That lookup does not exist.", answer["result"]["summary"])
        self.assertEqual([], service.proposals._times)

    def test_a_scope_that_fails_is_a_fixed_sentence(self):
        def scope(*args):
            raise RuntimeError("token sk-example /srv/private")

        answer = self.service(scope=scope).answer(call())
        self.assertEqual({"ok": False, "code": "failed", "message": "The lookup failed."}, answer)
        self.assertNotIn("sk-example", str(self.logged.call_args_list))


class WaitingTests(Fake):
    def together(self, service, names):
        found = []
        threads = [threading.Thread(target=lambda name=name: found.append(service.answer(call(name)))) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        return found

    def test_five_simultaneous_reads_wait_for_a_place_and_all_succeed(self):
        self.register("slow", lambda args, caller: time.sleep(0.5) or {"summary": "ok"})
        found = self.together(self.service(), ["slow"] * 5)
        self.assertEqual([True] * 5, [answer["ok"] for answer in found], found)

    def test_the_wait_comes_out_of_the_call_budget(self):
        self.register("slow", lambda args, caller: time.sleep(0.5) or {"summary": "ok"})
        started = time.monotonic()
        found = self.together(self.service(call_seconds=0.7), ["slow"] * 4)
        self.assertEqual(2, sum(answer["ok"] for answer in found))
        self.assertLess(time.monotonic() - started, 1.5)

    def test_connected_apps_use_the_write_service_one_at_a_time(self):
        running, most = [], []

        def write(args=None, caller=None):
            running.append(1)
            most.append(len(running))
            time.sleep(0.2)
            running.pop()
            return {"summary": "ok"}

        self.register("proposal_status", write)
        self.register("propose_thing", write, read_only=False)
        service = self.service("propose", can_write=lambda: bool(write()))
        found = self.together(service, ["proposal_status", "propose_thing", "proposal_status", "t"])
        self.assertEqual([True] * 4, [answer["ok"] for answer in found], found)
        self.assertEqual(1, max(most))


    def test_a_thread_that_cannot_start_leaves_the_write_service_free(self):
        self.register("proposal_status", lambda args, caller: {"summary": "ok"})
        service = self.service()
        with mock.patch.object(tools_socket.threading.Thread, "start", side_effect=RuntimeError("no threads")):
            self.assertFalse(service.answer(call("proposal_status"))["ok"])
        self.assertTrue(service.answer(call("proposal_status"))["ok"])


class AliasTests(unittest.TestCase):
    def test_numbers_are_never_reused_and_clients_are_apart(self):
        now = [0.0]
        store = tools_socket.AliasStore(lambda: now[0])

        def add(client, real):
            aliases = store.snapshot(client)
            alias = f"switch.boat_alias_{len(aliases) + 1}"
            aliases[alias] = real
            store.keep(client, aliases, json.dumps({"entity_id": alias}))
            return alias

        first = add("a", "switch.one")
        self.assertEqual({first: "switch.one"}, dict(store.snapshot("a")))
        self.assertEqual({}, dict(store.snapshot("b")))
        second = add("b", "switch.two")
        self.assertNotEqual(first, second)
        now[0] += tools_socket.ALIAS_SECONDS
        self.assertEqual({}, dict(store.snapshot("a")))
        self.assertNotIn(add("a", "switch.one"), (first, second))

    def test_only_shown_aliases_are_kept_and_the_map_is_bounded(self):
        store = tools_socket.AliasStore(time.monotonic)
        aliases = store.snapshot("a")
        names = [f"switch.boat_alias_{number}" for number in range(tools_socket.MAX_ALIASES + 20)]
        for name in names:
            aliases[name] = name
        store.keep("a", aliases, "nothing shown")
        self.assertEqual({}, dict(store.snapshot("a")))
        store.keep("a", aliases, " ".join(names))
        kept = dict(store.snapshot("a"))
        self.assertEqual(tools_socket.MAX_ALIASES, len(kept.keys()))
        self.assertNotIn(names[0], kept)
        for number in range(tools_socket.MAX_ALIAS_CLIENTS + 5):
            store.snapshot(str(number))
        self.assertEqual(tools_socket.MAX_ALIAS_CLIENTS, len(store._clients))


def injected_uid(connection):
    return int(os.path.basename(connection.getpeername()).split("-")[0])


class SocketTests(Fake):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(prefix="at", dir="/tmp")  # macOS limits a socket path
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.path = os.path.join(self.dir, "s")
        self.count = itertools.count()

    def serve(self, service=None, **kwargs):
        server = tools_socket.Server(self.path, {ADAPTER}, service or self.service(), peer_uid=injected_uid, **kwargs)
        server.start()
        self.addCleanup(server.close)
        return server

    def connect(self, uid=ADAPTER):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.bind(os.path.join(self.dir, f"{uid}-{next(self.count)}"))
        client.settimeout(5)
        client.connect(self.path)
        self.addCleanup(client.close)
        return client

    @staticmethod
    def receive(client):
        data = b""
        while True:
            piece = client.recv(65536)
            data += piece
            if not piece:
                return data

    def ask(self, line, uid=ADAPTER):
        client = self.connect(uid)
        client.sendall(line + b"\n")
        return json.loads(self.receive(client))

    def test_one_line_in_and_one_line_out(self):
        self.serve()
        self.assertEqual({"ok": True, "result": {"mode": "read", "propose": False, "tools": 2}},
                         self.ask(request("health", {})))
        self.assertEqual("ok", self.ask(call())["result"]["summary"])
        self.assertEqual(0o666, os.stat(self.path).st_mode & 0o777)

    def test_another_user_is_closed_before_a_byte_is_read(self):
        server = self.serve()
        with mock.patch.object(server, "_read_line", side_effect=AssertionError("read")):
            for uid in (0, ADAPTER + 1):
                client = self.connect(uid)
                try:
                    client.sendall(request("health", {}) + b"\n")
                    self.assertEqual(b"", self.receive(client))
                except (BrokenPipeError, ConnectionResetError):
                    pass
            time.sleep(0.3)
        self.assertEqual([], self.callers)

    def test_half_sent_and_oversize_requests(self):
        self.serve(read_timeout=0.3)
        slow = self.connect()
        slow.sendall(b'{"v":1,')
        started = time.monotonic()
        self.assertTrue(self.ask(call())["ok"])  # it holds no call slot
        self.assertEqual(b"", self.receive(slow))
        self.assertLess(time.monotonic() - started, 3)
        half = self.connect()
        half.sendall(b'{"v":1,')
        half.shutdown(socket.SHUT_WR)
        self.assertEqual("bad_request", json.loads(self.receive(half))["code"])
        for line in (b"x" * (tools_socket.MAX_REQUEST + 1) + b"\n", b"x" * (tools_socket.MAX_REQUEST + 100)):
            big = self.connect()
            big.sendall(line)
            self.assertEqual("bad_request", json.loads(self.receive(big))["code"])

    def test_connections_are_capped_apart_from_calls(self):
        self.serve()
        waiting = [self.connect() for _ in range(tools_socket.MAX_CONNECTIONS)]
        ninth = self.connect()
        self.assertEqual("busy", json.loads(self.receive(ninth))["code"])
        for client in waiting:
            client.close()
        end = time.monotonic() + 5
        while True:
            answer = self.ask(call())
            if answer["ok"] or time.monotonic() > end:
                break
            time.sleep(0.02)
        self.assertTrue(answer["ok"])

    def test_an_answer_too_large_for_the_line_is_not_sent(self):
        data = tools_socket.encode({"ok": True, "result": {"x": "y" * tools_socket.MAX_RESPONSE}})
        self.assertEqual("failed", json.loads(data)["code"])

    def test_a_stale_socket_is_replaced_and_anything_else_is_left(self):
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(self.path)
        stale.close()
        server = self.serve()
        with self.assertRaises(OSError):
            tools_socket.Server(self.path, {ADAPTER}, self.service(), peer_uid=injected_uid).start()
        server.close()
        self.assertFalse(os.path.exists(self.path))
        Path(self.path).write_text("keep")
        with self.assertRaises(OSError):
            tools_socket.Server(self.path, {ADAPTER}, self.service(), peer_uid=injected_uid).start()
        self.assertEqual("keep", Path(self.path).read_text())


class StartTests(Fake):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(prefix="at", dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "s")

    def environment(self, mode="read", uids=str(ADAPTER), path=None):
        return {"BOAT_CHAT_AGENT_MCP": mode, "BOAT_CHAT_AGENT_TOOLS_UIDS": uids,
                "BOAT_CHAT_AGENT_TOOLS_SOCKET": path or self.path}

    def start(self, environ):
        """start() as it runs on Linux, whatever this computer is."""
        with mock.patch.object(socket, "SO_PEERCRED", 17, create=True):
            server = tools_socket.start(hooks(), environ)
        if server:
            self.addCleanup(server.close)
        return server

    def test_anything_but_read_or_propose_is_off_and_makes_no_socket(self):
        for mode in ("", "off", "Read", "read ", "on", "true", "propose\n"):
            self.assertIsNone(self.start(self.environment(mode)), repr(mode))
        self.assertIsNone(self.start({}))
        self.assertFalse(os.path.exists(self.path))

    def test_no_clear_adapter_user_means_no_socket(self):
        for uids in ("", "0", "4242 0", "-1", "agent", "4242,x"):
            self.assertIsNone(self.start(self.environment(uids=uids)), uids)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual({1, 2}, set(tools_socket.uids_from({"BOAT_CHAT_AGENT_TOOLS_UIDS": "1, 2"})))

    def test_no_peer_credentials_means_no_socket(self):
        without = mock.MagicMock(spec=["socket", "AF_UNIX", "SOCK_STREAM"])
        with mock.patch.object(tools_socket, "socket", without):
            self.assertIsNone(tools_socket.start(hooks(), self.environment()))
        without.socket.assert_not_called()
        self.assertFalse(os.path.exists(self.path))

    def test_starts_and_a_bind_failure_is_one_fixed_line(self):
        self.assertIsNotNone(self.start(self.environment("propose")))
        self.logged.reset_mock()
        self.assertIsNone(self.start(self.environment(path="/nonexistent/private/s")))
        self.logged.assert_called_once_with("Boat tools socket not started. Boat Chat continues without it.")

    def test_boat_chat_reads_the_mode_from_the_environment_alone(self):
        self.assertNotIn("BOAT_CHAT_AGENT_MCP", app.SETTING_KEYS)
        with mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_MCP": "off"}), \
                mock.patch.object(tools_socket, "start", side_effect=AssertionError("started")):
            self.assertIsNone(app.start_agent_tools_socket())
        with mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_MCP": "read"}), \
                mock.patch.object(tools_socket, "start", side_effect=RuntimeError("/private")), \
                mock.patch.object(sys, "stderr", io.StringIO()) as error:
            self.assertIsNone(app.start_agent_tools_socket())
        self.assertNotIn("/private", error.getvalue())


class BoatChatTests(registration.Registered):
    """The real registry, filter and handlers behind the socket's service."""

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_TOOLS": "propose"})
        environment.start()
        self.addCleanup(environment.stop)

    def service(self, mode="read"):
        return tools_socket.Service(mode, app._agent_outside_hooks())

    def result(self, service, name, arguments=None, client=ONE):
        answer = service.answer(call(name, registration.ARGUMENTS[name] if arguments is None else arguments, client))
        self.assertTrue(answer["ok"], answer)
        return answer["result"]

    def test_every_lookup_is_filtered_as_hosted_and_asks_no_ai_service(self):
        # Mocks record the call: an exception raised inside a lookup would be swallowed as "lookup failed".
        ai = {name: mock.Mock(name=name) for name in
              ("http_post_json", "_agent_post", "_agent_budget_ok", "daily_token_budget")}
        service = self.service("propose")
        with registration.sources(**ai), mock.patch.object(app.chat_budget, "note_response") as metered:
            for name in registration.TOOLS:
                with self.subTest(name=name):
                    result = self.result(service, name)
                    self.assertTrue(result["ok"], result)
                    text = json.dumps(result, ensure_ascii=False)
                    for leak in registration.LEAKS:
                        self.assertNotIn(leak, text)
        for name, used in ai.items():
            self.assertEqual([], used.mock_calls, name)
        metered.assert_not_called()

    def test_position_is_withheld_with_no_question_and_identity_follows_the_setting(self):
        service = self.service()
        with registration.sources():
            current = self.result(service, "current_readings")
            self.assertIn("position", current["withheld"])
            self.assertIn("identity", current["withheld"])
            self.assertNotIn("Example Lantern", json.dumps(self.result(service, "boat_overview")))
            with mock.patch.dict(os.environ, {"BOAT_CHAT_SHARE_IDENTITY": "true"}):
                shared = self.result(service, "boat_overview")
                self.assertIn(registration.MMSI, json.dumps(shared))
                self.assertNotIn(str(registration.LAT), json.dumps(shared))

    def test_the_owners_lookup_setting_turns_these_off_too(self):
        service = self.service()
        for value in ("off", ""):
            with mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_TOOLS": value}):
                self.assertEqual("off", service.answer(call("boat_overview"))["code"])

    def test_a_pending_sign_out_or_no_way_to_tell_refuses(self):
        service = self.service()
        with mock.patch.object(app.vsauth, "strict_signout_pending", return_value=True):
            self.assertEqual("signin_pending", service.answer(call("boat_overview"))["code"])
        with mock.patch.object(app, "vsauth", None):
            self.assertEqual("signin_pending", service.answer(call("boat_overview"))["code"])

    def test_an_alias_resolves_for_the_same_client_only(self):
        hidden = "sensor.example_lantern_temperature"
        states = [{"entity_id": hidden, "state": "41", "last_updated": "2026-12-23T10:00:00Z",
                   "attributes": {"unit_of_measurement": "F", "friendly_name": "Cabin"}}]
        service = self.service()
        with registration.sources(get_ha_all_states=lambda: json.loads(json.dumps(states))):
            listed = self.result(service, "ha_entities", {})
            alias = listed["data"]["entities"][0]["entity_id"]
            self.assertRegex(alias, r"^sensor\.boat_alias_\d+$")
            self.assertEqual(alias, self.result(service, "ha_entities", {})["data"]["entities"][0]["entity_id"])
            history = self.result(service, "ha_entity_history", {"entity_id": alias})
            self.assertTrue(history["ok"], history)
            other = self.result(service, "ha_entity_history", {"entity_id": alias}, client=TWO)
            self.assertFalse(other["ok"])
            theirs = self.result(service, "ha_entities", {}, client=TWO)["data"]["entities"][0]["entity_id"]
            self.assertNotEqual(alias, theirs)
        for result in (listed, history):
            self.assertNotIn("example_lantern", json.dumps(result))

    def test_a_proposal_is_labelled_flagged_and_resolves_an_alias(self):
        states = [{"entity_id": "sensor.example_lantern_temperature", "state": "41", "attributes": {}},
                  {"entity_id": "switch.cabin_heater", "state": "off", "attributes": {}}]
        write = mock.Mock()
        write.health.return_value = {"token": "ok"}
        write.submit.return_value = {"id": "a" * 32, "status": "pending", "expires_at": "2026-12-30T12:00:00Z"}
        service = self.service("propose")
        with registration.sources(get_ha_all_states=lambda: json.loads(json.dumps(states))), \
                mock.patch.object(app, "agent_write", return_value=write):
            listed = self.result(service, "ha_entities", {})
            alias = next(row["entity_id"] for row in listed["data"]["entities"] if "boat_alias" in row["entity_id"])
            proposed = self.result(service, "propose_automation", dict(PROPOSAL, sensor_entity=alias))
            self.assertEqual(app.PROPOSED, proposed["summary"])
            payload, label, unstated = write.submit.call_args.args
            self.assertEqual("sensor.example_lantern_temperature", payload["sensor_entity"])
            self.assertEqual("Connected app: laptop", label)
            self.assertEqual(["on_below", "off_above", "for_minutes", "max_on_minutes"], unstated)
            status = self.result(service, "proposal_status", {"id": "a" * 32})
            self.assertIn("summary", status)
            refused = self.result(service, "propose_automation", dict(PROPOSAL, sensor_entity=alias), client=TWO)
            self.assertFalse(refused["ok"])
            self.assertEqual(1, write.submit.call_count)

    def check_read_only(self, service, write):
        """Health and describe say read, no proposal tool is shown or runs, and agent-write is never asked."""
        health = service.answer(request("health", {}))["result"]
        self.assertEqual(("read", False), (health["mode"], health["propose"]))
        described = service.answer(request("describe", {"client": ONE}))["result"]
        names = [tool["name"] for tool in described["tools"]]
        self.assertNotIn("propose_automation", names)
        self.assertNotIn("proposal_status", names)
        self.assertNotIn("## Proposals", described["instructions"])
        self.assertEqual(health["tools"], len(names))
        for name, arguments in (("propose_automation", PROPOSAL), ("proposal_status", {"id": "a" * 32})):
            self.assertEqual("That lookup does not exist.", self.result(service, name, arguments)["summary"])
        self.assertEqual([], write.mock_calls)
        self.assertEqual([], service.proposals._times)

    def test_the_owners_setting_bounds_a_connected_app_in_all_nine_combinations(self):
        for adapter, owner in itertools.product(("off", "read", "propose"), repeat=2):
            write = mock.Mock()
            write.return_value.health.return_value = {"token": "ok"}
            with self.subTest(adapter=adapter, owner=owner), registration.sources(), \
                    mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_TOOLS": owner}), \
                    mock.patch.object(app, "agent_write", write):
                if adapter == "off":
                    self.assertIsNone(tools_socket.start(app._agent_outside_hooks(), {
                        "BOAT_CHAT_AGENT_MCP": adapter, "BOAT_CHAT_AGENT_TOOLS_UIDS": str(ADAPTER)}))
                    continue
                service = self.service(adapter)
                if owner == "off":
                    for line in (request("health", {}), request("describe", {"client": ONE}),
                                 call("propose_automation", PROPOSAL)):
                        self.assertEqual("off", service.answer(line)["code"])
                    self.assertEqual([], write.mock_calls)
                elif (adapter, owner) != ("propose", "propose"):
                    self.check_read_only(service, write)
                else:
                    health = service.answer(request("health", {}))["result"]
                    self.assertEqual(("propose", True), (health["mode"], health["propose"]))
                    names = [t["name"] for t in service.answer(request("describe", {"client": ONE}))["result"]["tools"]]
                    self.assertIn("propose_automation", names)

    def test_a_change_of_the_owners_setting_holds_from_the_next_operation(self):
        write = mock.Mock()
        write.return_value.health.return_value = {"token": "ok"}
        service = self.service("propose")
        with registration.sources(), mock.patch.object(app, "agent_write", write):
            self.assertTrue(service.answer(request("health", {}))["result"]["propose"])
            write.reset_mock()
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = "read"  # the write service's health answer is still cached
            self.check_read_only(service, write)
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = "off"
            self.assertEqual("off", service.answer(call("boat_overview"))["code"])
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = "propose"
            self.assertTrue(service.answer(request("health", {}))["result"]["propose"])

    def test_vessel_counts_are_described_truly_outside_boat_chat(self):
        with registration.sources():
            summary = self.result(self.service(), "nearby_vessels")["summary"]
        self.assertIn("names and exact distances are not sent to it", summary)
        self.assertNotIn("Sources and reading times", summary)

    def test_a_document_search_from_outside_never_runs_an_embedding_model(self):
        index = Path(os.environ["BOAT_CHAT_STATE_DIR"], "index.sqlite")
        conn = app.memory_index.connect(index)
        app.memory_index.init_schema(conn)
        conn.commit()
        conn.close()
        with registration.sources(search_local_docs=app.search_local_docs), \
                mock.patch.dict(os.environ, {"BOAT_CHAT_EMBEDDING_MODEL": "example/model"}), \
                mock.patch.object(app.memory_index, "db_path", return_value=index), \
                mock.patch.object(app.memory_index, "load_sqlite_vec", return_value=True), \
                mock.patch.object(app.memory_index, "semantic_embed_text", return_value=None) as model:
            self.assertTrue(self.result(self.service(), "search_docs", {"query": "impeller"})["ok"])
            model.assert_not_called()
            app.memory_index.search("impeller", path=index)  # Boat Chat's own search is unchanged
            model.assert_called()

    def test_read_mode_never_reaches_the_write_service(self):
        with registration.sources(), mock.patch.object(app, "agent_write", side_effect=AssertionError("reached")):
            service = self.service("read")
            self.assertFalse(service.answer(request("health", {}))["result"]["propose"])
            result = self.result(service, "propose_automation", PROPOSAL)
            self.assertEqual("That lookup does not exist.", result["summary"])

    def test_nothing_of_one_call_is_left_behind(self):
        with registration.sources():
            self.result(self.service(), "ha_entities")
        for variable in (app._AGENT_ALIASES, app._AGENT_PROPOSALS, app._AGENT_SEED, app._HTTP_DEADLINE,
                         app._HTTP_GET_END):
            self.assertIsNone(variable.get())

    def test_the_reads_of_a_call_end_by_its_deadline(self):
        seen = []

        def overview(args, caller):
            seen.append((app._HTTP_GET_END.get(), app.http_deadline()))
            return {"summary": "x"}

        agent_tools.register(agent_tools.Tool("probe", "d", {"type": "object", "properties": {}}, overview))
        before = time.monotonic()
        with registration.sources():
            self.result(self.service(), "probe", {})
        self.assertEqual(seen[0][0], seen[0][1])
        self.assertLessEqual(seen[0][0] - before, tools_socket.CALL_SECONDS + 1)

    def test_an_influx_query_ends_by_the_deadline_however_slowly_the_reply_trickles(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\nConnection: close\r\n"
        row = b",a,1\r\n"
        framings = {"until close": (b"", lambda data: data),
                    "length": (b"Content-Length: 100000\r\n", lambda data: data),
                    "chunked": (b"Transfer-Encoding: chunked\r\n", lambda data: b"%x\r\n%s\r\n" % (len(data), data))}
        for framing, (header, piece) in framings.items():
            listener = socket.socket()
            self.addCleanup(listener.close)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            stop = threading.Event()

            def trickle(listener=listener, header=header, piece=piece, stop=stop):
                connection = listener.accept()[0]
                with connection, contextlib.suppress(OSError):
                    connection.recv(65536)
                    connection.sendall(head + header + b"\r\n" + piece(b",name,value\r\n"))
                    while not stop.wait(0.05):
                        connection.sendall(piece(row))

            thread = threading.Thread(target=trickle, daemon=True)
            thread.start()
            url = "http://127.0.0.1:%d" % listener.getsockname()[1]
            with self.subTest(framing=framing), \
                    mock.patch.object(app, "load_influx_env", return_value={"INFLUXDB_URL": url}):
                token = app._HTTP_GET_END.set(time.monotonic() + 0.5)
                started = time.monotonic()
                try:
                    with self.assertRaises(socket.timeout):  # never the rows so far as if they were all of them
                        app.query_influx("fictional")
                finally:
                    app._HTTP_GET_END.reset(token)
                    stop.set()
                self.assertLess(time.monotonic() - started, 3)
                thread.join(5)

    def test_instructions_with_the_shipped_rules(self):
        text = self.service("read").answer(request("describe", {"client": ONE}))["result"]["instructions"]
        self.assertLessEqual(len(text), 4000)
        self.assertIn("outside client", text)



# Fictional values that the released filter must take out of anything a connected app is sent.
BOAT = "\u00c9xample Lant\u00e9rn"  # an accented name
HIDDEN_MMSI, HIDDEN_CALL = "999000111", "ZZ9XYZ"  # public-tree: allow (made up)
IP = ".".join(("192", "168", "1", "7"))
MAC = ":".join(("aa", "bb", "cc", "dd", "ee", "ff"))
TAILNET = "boat.example-tailnet.ts.net"
# (what a source says, what must not be in any answer)
HOSTILE = {
    "accented name": (BOAT, ("xample L", "antern", "ant\u00e9rn")),
    "name without accents": ("Example Lantern", ("xample L", "antern")),
    "name in separate accent marks": (unicodedata.normalize("NFD", BOAT), ("xample L", "ante\u0301rn")),
    "MMSI": ("MMSI " + HIDDEN_MMSI, (HIDDEN_MMSI,)),
    "spaced MMSI": ("999 000 111 noted", ("999 000 111",)),
    "call sign": ("call " + HIDDEN_CALL, (HIDDEN_CALL,)),
    "half-marked position": ("at 47.98765 N, 122.98765 today", ("47.98765", "122.98765")),
    "NMEA position": ("fix 4807.407,N,12327.141,W", ("4807.407", "12327.141")),
    "IP address": ("server " + IP, (IP,)),
    "MAC address": ("adapter " + MAC, (MAC,)),
    "tailnet name": ("open " + TAILNET, ("example-tailnet", "ts.net")),
    "written-out call sign": (r"call ZZ9\u0058YZ", ("ZZ9", "XYZ", r"\u0058")),
    "written-out name": (r"Exa\u006dple Lantern", ("antern", r"\u006d")),
    "percent-encoded address": ("server " + IP.replace(".", "%2E"), ("192%2E168", IP)),
}


def boat_sources(text, **more):
    """Every source a tool reads, each saying the same words."""
    note = "Cabin note: " + text + "."
    states = [{"entity_id": "sensor.cabin_note", "state": note, "last_updated": "2026-12-23T10:00:00Z",
               "attributes": {"friendly_name": note, "unit_of_measurement": ""}}]
    schedule = json.loads(json.dumps(registration.SCHEDULE))
    schedule["tasks"][0].update(title=note, notes=note)
    facts = {"vessel": {"name": BOAT, "type": note, "mmsi": HIDDEN_MMSI, "callsign": HIDDEN_CALL}}
    status = dict(registration.STATUS, cards=[{"label": "Depth", "value": note, "tone": "neutral"}])
    history = json.loads(json.dumps(registration.HISTORY))
    history["buckets"]["signalk_1m"]["analysis"] = {"note": note}
    values = dict(
        load_boat_facts=lambda: json.loads(json.dumps(facts)),
        get_signalk_self=lambda: dict(registration.SIGNALK, name=BOAT, mmsi=HIDDEN_MMSI),
        get_ha_all_states=lambda: json.loads(json.dumps(states)),
        ha_state_history=lambda entity, days=30: [{"state": note, "last_changed": "2026-12-23T09:00:00Z"}],
        maintenance_schedule_now=lambda **kwargs: json.loads(json.dumps(schedule)),
        fuel_usage_summary=lambda window, **kwargs: dict(registration.FUEL, label=note, notes=[note]),
        engine_run_history_summary=lambda *args, **kwargs: dict(
            registration.ENGINE_RUN, selected=dict(registration.ENGINE_RUN["selected"], engine_label=note)),
        generic_influx_history_summary=lambda *args, **kwargs: json.loads(json.dumps(history)),
        search_hosted_docs=lambda query, limit, seed, share: [
            {"path": "/srv/example/camera.md", "line": "3", "title": note, "excerpt": note, "score": "1"}],
        search_local_docs=mock.Mock(side_effect=AssertionError("the local search")),
        experience_status=lambda: json.loads(json.dumps(status)))
    values.update(more)
    return registration.sources(**values)


class ReleasedFilterTests(registration.Registered):
    """Through the real socket: what a connected app is sent is what a hosted model is sent."""

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_TOOLS": "propose"})
        environment.start()
        self.addCleanup(environment.stop)
        for patcher in (mock.patch.object(tools_socket, "log"),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = 1000.0
        self.write = mock.Mock()
        self.write.health.return_value = {"token": "ok"}
        self.write.submit.return_value = {"id": "a" * 32, "status": "pending", "expires_at": "2026-12-30T12:00:00Z"}
        patcher = mock.patch.object(app, "agent_write", return_value=self.write)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory(prefix="af", dir="/tmp")  # macOS limits a socket path
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "s")
        self.service = tools_socket.Service("propose", app._agent_outside_hooks(), clock=lambda: self.now)
        server = tools_socket.Server(self.path, {ADAPTER}, self.service, peer_uid=lambda _connection: ADAPTER)
        server.start()
        self.addCleanup(server.close)
        self.sent = b""  # every byte the app received

    def send(self, line):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(20)
            client.connect(self.path)
            client.sendall(line + b"\n")
            raw = SocketTests.receive(client)
        self.sent += raw
        return json.loads(raw)

    def ask(self, name, arguments=None, client=ONE):
        self.now += 2  # the calls a minute are not what is tested here
        answer = self.send(call(name, registration.ARGUMENTS[name] if arguments is None else arguments, client))
        self.assertTrue(answer["ok"], answer)
        return answer["result"]

    def hosted(self, name, provider="openai"):
        """The same lookup, as Boat Chat runs it for a model."""
        with app._agent_seed_scope():
            return agent_tools.dispatch(name, registration.ARGUMENTS[name], app.agent_caller(provider, ""))

    @staticmethod
    def comparable(name, result):
        text = re.sub(r"boat_alias_\d+", "boat_alias_N", json.dumps(result))
        # The two calls are made at different moments.
        result = json.loads(re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|\+00:00)", "TIME", text))
        if name == "nearby_vessels":  # its sentence is worded for an app
            del result["summary"]
        return result

    def test_every_lookup_reaches_an_app_as_a_hosted_model_gets_it(self):
        for label, (text, gone) in HOSTILE.items():
            with boat_sources(text):
                # Not vacuous: a model on the boat does get the words.
                self.assertIn(text, json.dumps(self.hosted("ha_entities", "local"), ensure_ascii=False).replace(
                    "\\\\", "\\"), label)
                for name in registration.TOOLS:
                    with self.subTest(value=label, tool=name):
                        self.sent = b""
                        result = self.ask(name)
                        # A sensor reporting an address is not offered to any hosted model.
                        self.assertTrue(result["ok"] or name == "ha_entity_history", result)
                        self.assertEqual(self.comparable(name, self.hosted(name)), self.comparable(name, result))
                        for fragment in gone:
                            self.assertNotIn(fragment, self.sent.decode())
                            self.assertNotIn(fragment, json.dumps(result, ensure_ascii=False))

    def test_a_local_model_in_boat_chat_does_not_make_an_app_local(self):
        for provider in ("local", "ollama"):
            environment = {"BOAT_CHAT_PROVIDER": provider, "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
                           "OLLAMA_MODEL": "example-model"}
            with self.subTest(provider=provider), mock.patch.dict(os.environ, environment), \
                    boat_sources(BOAT + " " + IP):
                self.assertFalse(app.agent_caller(app.configured_provider(), "").cloud)
                self.sent = b""
                result = self.ask("ha_entities")
                self.assertIn("identity", result["withheld"])
                for fragment in ("antern", "ant\u00e9rn", IP):
                    self.assertNotIn(fragment, self.sent.decode())

    def test_errors_descriptions_and_instructions_carry_no_hidden_value(self):
        everything = " ; ".join(text for text, _ in HOSTILE.values())
        gone = {fragment for _, fragments in HOSTILE.values() for fragment in fragments}
        states = [{"entity_id": "sensor.cabin_temperature", "state": "41", "attributes": {}},
                  {"entity_id": "switch.cabin_heater", "state": "off", "attributes": {}}]
        with boat_sources(everything, get_ha_all_states=lambda: json.loads(json.dumps(states))):
            described = self.send(request("describe", {"client": ONE}))["result"]
            self.assertIn("## Proposals", described["instructions"])
            self.send(request("health", {}))
            for text, _ in HOSTILE.values():
                self.write.submit.side_effect = agent_write_client.Refused("invalid", "Refused for " + text)
                self.now += 3600
                refused = self.ask("propose_automation", PROPOSAL)
                self.assertFalse(refused["ok"], refused)
                self.assertTrue(refused["summary"], refused)
                self.write.get.side_effect = agent_write_client.Refused("not_found", "No record of " + text)
                self.assertFalse(self.ask("proposal_status", {"id": "a" * 32})["ok"])
        self.assertEqual(2 * len(HOSTILE), self.write.submit.call_count + self.write.get.call_count)
        for fragment in gone:
            self.assertNotIn(fragment, self.sent.decode())

    def test_a_document_search_for_an_app_is_the_hosted_one_without_the_boat_facts_file(self):
        folder = Path(os.environ["BOAT_CHAT_STATE_DIR"])
        notes, facts = folder / "notes.md", folder / "boat_facts.json"
        notes.write_text("# Pump\n\nThe impeller spare is under the berth.\n")
        facts.write_text(json.dumps({"vessel": {"type": "gudgeon impeller"}}))
        hosted = mock.Mock(wraps=app.search_hosted_docs)
        with registration.sources(search_hosted_docs=hosted,
                                  search_local_docs=mock.Mock(side_effect=AssertionError("the local search"))), \
                mock.patch.object(app, "DOC_PATHS", [facts, notes]), \
                mock.patch.object(app.memory_index, "DEFAULT_DOC_PATHS", [facts, notes]), \
                mock.patch.object(app.memory_index, "embed_text", side_effect=AssertionError("embedded")):
            found = self.ask("search_docs", {"query": "impeller"})
            self.assertTrue(found["data"]["results"], found)
            self.assertNotIn("gudgeon", json.dumps(found))
            self.assertEqual([], self.ask("search_docs", {"query": "gudgeon"})["data"]["results"])
            app.search_local_docs.assert_not_called()
        self.assertEqual(2, hosted.call_count)

    # -- stand-in ids -------------------------------------------------------------------

    SENSOR = "sensor.example_lantern_temperature"  # its name is hidden, so an app is given a stand-in
    SWITCH = "switch.example_lantern_heater"
    OWN_STATES = [
        {"entity_id": SENSOR, "state": "41", "last_updated": "2026-12-23T10:00:00Z",
         "attributes": {"unit_of_measurement": "F", "friendly_name": "Cabin"}},
        {"entity_id": SWITCH, "state": "off", "attributes": {"friendly_name": "Heater"}},
        {"entity_id": "sensor.home_latitude", "state": "47.98765", "attributes": {}},
    ]

    def own_sources(self):
        return registration.sources(get_ha_all_states=lambda: json.loads(json.dumps(self.OWN_STATES)),
                                    ha_state_history=lambda entity, days=30: [
                                        {"state": "41", "last_changed": "2026-12-23T09:00:00Z"}])

    def stand_ins(self):
        listed = self.ask("ha_entities", {})["data"]["entities"]
        found = {row["entity_id"].split(".")[0]: row["entity_id"] for row in listed}
        for alias in found.values():
            self.assertRegex(alias, r"^(sensor|switch)\.boat_alias_\d+$")
        return found["sensor"], found["switch"]

    def test_a_stand_in_id_holds_across_requests(self):
        with self.own_sources():
            sensor, switch = self.stand_ins()
            self.assertEqual((sensor, switch), self.stand_ins())  # the same ids when listed again
            history = self.ask("ha_entity_history", {"entity_id": sensor})
            self.assertTrue(history["ok"], history)
            self.assertEqual(sensor, history["data"]["entity_id"])
            proposal = dict(PROPOSAL, sensor_entity=sensor, target_entity=switch)
            self.assertEqual(app.PROPOSED, self.ask("propose_automation", proposal)["summary"])
            payload = self.write.submit.call_args.args[0]
            self.assertEqual((self.SENSOR, self.SWITCH), (payload["sensor_entity"], payload["target_entity"]))
            # A refusal by the write service that names the real id does not hand it over.
            self.write.submit.side_effect = agent_write_client.Refused("invalid", self.SENSOR + " cannot be used.")
            self.assertFalse(self.ask("propose_automation", proposal)["ok"])
        self.assertNotIn(b"example_lantern", self.sent)

    def test_a_stand_in_id_that_is_not_held_is_refused_plainly(self):
        with self.own_sources():
            sensor, switch = self.stand_ins()

            def refused(alias, client=ONE):
                history = self.ask("ha_entity_history", {"entity_id": alias}, client)
                self.assertEqual((False, app._NO_HOSTED_HISTORY), (history["ok"], history["summary"]))
                proposal = self.ask("propose_automation", dict(PROPOSAL, sensor_entity=alias), client)
                self.assertEqual((False, app._UNUSABLE_ENTITY), (proposal["ok"], proposal["summary"]))

            refused(sensor, TWO)  # another app
            refused("sensor.boat_alias_1")  # never given to anyone
            refused(switch.replace("switch.", "sensor."))  # a held number under another kind
            self.now += tools_socket.ALIAS_SECONDS + 1
            refused(sensor)  # expired
            sensor, _ = self.stand_ins()
            self.service.aliases = tools_socket.AliasStore(lambda: self.now)  # as after a restart
            self.now += 3600
            refused(sensor)
        self.write.submit.assert_not_called()
        self.assertNotIn(b"example_lantern", self.sent)

    def test_a_missing_and_a_forbidden_entity_are_refused_alike_and_counted(self):
        # Missing, holding a place, and a real id that only its stand-in may name.
        probes = ("sensor.no_such_thing", "sensor.home_latitude", self.SENSOR)
        with self.own_sources():
            histories = [self.ask("ha_entity_history", {"entity_id": probe}) for probe in probes]
            self.assertEqual([histories[0]] * 3, histories)
            self.assertEqual(app._NO_HOSTED_HISTORY, histories[0]["summary"])
            proposals = [self.ask("propose_automation", dict(PROPOSAL, sensor_entity=probe)) for probe in probes]
            self.assertEqual([proposals[0]] * 3, proposals)
            self.assertEqual(app._UNUSABLE_ENTITY, proposals[0]["summary"])
            self.now += 2
            for probe, client in itertools.product(probes + ("switch.cabin_heater",), (ONE, TWO)):
                answer = self.send(call("propose_automation", dict(PROPOSAL, sensor_entity=probe), client))
                self.assertEqual(("rate_limited", tools_socket.TOO_MANY_PROPOSALS),
                                 (answer.get("code"), answer.get("message")), answer)
        self.write.submit.assert_not_called()

    def test_history_refusals_stop_at_the_calls_a_minute(self):
        line = call("ha_entity_history", {"entity_id": "sensor.no_such_thing"})
        with self.own_sources():
            answers = [self.send(line) for _ in range(tools_socket.CALLS_PER_MINUTE + 1)]
        self.assertTrue(all(answer["ok"] for answer in answers[:-1]))
        self.assertEqual("rate_limited", answers[-1]["code"])


if __name__ == "__main__":
    unittest.main()
