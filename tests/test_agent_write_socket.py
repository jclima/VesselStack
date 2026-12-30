#!/usr/bin/env python3
"""Write service socket server: roles, slots, limits, fixed messages and process exit.  All data is fictional.

The peer UID is injected here: a client binds its socket to a name that carries it.  The real SO_PEERCRED
check is tests/test-agent-write-linux.sh.
"""
from __future__ import annotations

import io
import itertools
import json
import logging
import errno
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_server
import aw_service
import fake_ha_rest as fake

ADMIN, CHAT, STRANGER = 0, 1001, 4242
CHATS = (1001, 1003, 1004, 1005)
HEX = "0" * 32
ARGS = {"submit": {"kind": "threshold_switch", "payload": {}, "origin": {}}, "get": {"id": HEX}, "list": {},
        "health": {}, "approve": {"id": HEX, "payload_sha256": "0" * 64, "card_sha256": "0" * 64, "attested": True},
        "reject": {"id": HEX}, "undo": {"id": HEX}, "reset_limit": {"id": HEX}}
SUBMITTER = ("submit", "get", "health")
APPROVER = ("get", "list", "health", "approve", "reject", "undo", "reset_limit")


def injected_uid(connection):
    return int(os.path.basename(connection.getpeername()).split("-")[0])


class SocketCase(rig.Case):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="aw")
        self.addCleanup(temporary.cleanup)
        self.dir = temporary.name
        self.path = os.path.join(self.dir, "s")
        self.count = itertools.count()  # clients connect from several threads

    def serve(self, api=None, memory=True, **kwargs):
        if api is None:
            self.r = self.rig(memory=memory)
            api = aw_server.Api(self.r.service, self.r.store, ha=self.r.client)
        server = aw_server.Server(self.path, api, set(CHATS), {0}, peer_uid=injected_uid, **kwargs)
        server.open()
        stop = threading.Event()
        thread = threading.Thread(target=server.serve, args=(stop,), daemon=True)
        thread.start()

        def end():
            stop.set()
            thread.join(5)
            server.close()

        self.addCleanup(end)
        self.server = server
        return server

    def connect(self, uid):
        number = next(self.count)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.bind(os.path.join(self.dir, "%d-%d" % (uid, number)))
        client.settimeout(10)
        client.connect(self.path)
        self.addCleanup(client.close)
        return client

    @staticmethod
    def read(client):
        data = b""
        try:
            while True:
                piece = client.recv(65536)
                if not piece:
                    break
                data += piece
        except ConnectionResetError:
            pass
        return json.loads(data) if data else None

    def raw(self, uid, data):
        client = self.connect(uid)
        try:
            client.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return self.read(client)

    def call(self, uid, op, args=None, **extra):
        request = {"v": 1, "op": op, "args": ARGS[op] if args is None else args}
        request.update(extra)
        return self.raw(uid, json.dumps(request).encode() + b"\n")

    def ok(self, uid, op, args=None):
        answer = self.call(uid, op, args)
        self.assertTrue(answer and answer["ok"], answer)
        return answer["result"]

    def submit(self, payload=None):
        return self.ok(CHAT, "submit", {"kind": "threshold_switch", "payload": payload or rig.heater_payload(),
                                        "origin": {"label": "chat"}})

    def approval(self, row):
        return {"id": row["id"], "payload_sha256": row["payload_sha256"], "card_sha256": row["card_sha256"],
                "attested": True}


class RoleTests(SocketCase):
    def test_each_operation_allows_and_refuses_by_uid(self):
        self.serve()
        for op in ARGS:
            for uid, allowed in ((CHAT, SUBMITTER), (ADMIN, APPROVER)):
                with self.subTest(op=op, uid=uid):
                    answer = self.call(uid, op)
                    if op in allowed:
                        self.assertNotEqual(answer.get("code"), "forbidden", answer)
                    else:
                        self.assertEqual(answer["code"], "forbidden")

    def test_unknown_uid_is_closed_before_read(self):
        self.serve()
        client = self.connect(STRANGER)
        started = time.monotonic()
        self.assertEqual(client.recv(100), b"")  # nothing was sent, and it is already closed
        self.assertLess(time.monotonic() - started, 3)

    def test_root_keeps_two_slots(self):
        self.serve()
        held = [self.connect(uid) for uid in CHATS[:3] for _ in range(2)]
        self.assertEqual(self.read(self.connect(CHATS[3]))["code"], "busy")
        held += [self.connect(ADMIN)]
        self.assertTrue(self.call(ADMIN, "health")["ok"])
        held += [self.connect(ADMIN)]
        self.assertEqual(self.read(self.connect(ADMIN))["code"], "busy")
        for client in held:
            client.close()
        time.sleep(0.3)
        self.assertTrue(self.call(CHATS[3], "health")["ok"])

    def test_other_uid_holds_at_most_two(self):
        self.serve()
        held = [self.connect(CHAT), self.connect(CHAT)]
        self.assertEqual(self.read(self.connect(CHAT))["code"], "busy")
        self.assertTrue(self.call(CHATS[1], "health")["ok"])
        self.assertEqual(len(held), 2)

    def test_submitter_uid_comes_from_the_socket(self):
        self.serve()
        row = self.submit()
        self.assertEqual(self.r.row(row["id"])["submitter_uid"], CHAT)
        answer = self.call(CHAT, "submit", {"kind": "threshold_switch", "payload": rig.other_payload(),
                                            "submitter_uid": 0})
        self.assertEqual(answer["code"], "bad_request")

    def test_origin_is_capped(self):
        self.serve()
        row = self.ok(CHAT, "submit", {"kind": "threshold_switch", "payload": rig.heater_payload(),
                                       "origin": {"label": "x" * 5000}})
        self.assertLessEqual(len(self.r.row(row["id"])["origin"]["label"]), 80)


class RequestTests(SocketCase):
    def test_bad_requests(self):
        self.serve()
        deep = b'{"v":1,"op":"get","args":' + b"[" * 30000 + b"]" * 30000 + b"}\n"
        good = {"v": 1, "op": "health", "args": {}}
        cases = [b"not json\n", b"[]\n", b"\xff\xfe\n", deep,
                 b'{"v":1,"op":"get","args":{"id":NaN}}\n', b'{"v":1,"op":"get","args":{"id":"\\ud800"}}\n']
        for change in ({"v": 2}, {"v": True}, {"v": "1"}, {"op": "apply"}, {"op": 5}, {"args": []},
                       {"args": {"extra": 1}}, {"extra": 1}):
            cases.append(json.dumps(dict(good, **change)).encode() + b"\n")
        for case in cases:
            with self.subTest(case=case[:60]):
                self.assertEqual(self.raw(ADMIN, case)["code"], "bad_request")
        for op, args in (("get", {}), ("get", {"id": "../x"}), ("undo", {"id": HEX, "turn_target_off": "yes"}),
                         ("list", {"status": "everything"}),
                         ("approve", dict(ARGS["approve"], attested="true")),
                         ("approve", dict(ARGS["approve"], card_sha256=5))):
            with self.subTest(op=op, args=args):
                self.assertEqual(self.call(ADMIN, op, args)["code"], "bad_request")

    def test_oversize_request(self):
        self.serve()
        self.assertEqual(self.raw(ADMIN, b"x" * 70000 + b"\n")["code"], "bad_request")
        self.assertEqual(self.raw(ADMIN, b"x" * 70000)["code"], "bad_request")

    def test_half_open_clients(self):
        self.serve()
        client = self.connect(ADMIN)
        client.sendall(b'{"v":1,"op":"health","args":{}}\n')
        try:
            client.shutdown(socket.SHUT_WR)
        except OSError as exc:
            if exc.errno != errno.ENOTCONN:
                raise
        self.assertTrue(self.read(client)["ok"])
        client = self.connect(ADMIN)
        client.sendall(b'{"v":1,"op"')
        client.shutdown(socket.SHUT_WR)
        self.assertEqual(self.read(client)["code"], "bad_request")

    def test_slow_client_is_cut_off_at_one_deadline(self):
        self.serve(read_timeout=0.6)
        client = self.connect(CHAT)
        started = time.monotonic()
        try:
            while time.monotonic() - started < 3:
                client.sendall(b" ")
                time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.assertLess(time.monotonic() - started, 2)
        time.sleep(0.2)
        self.assertEqual(self.server.in_use(), 0)

    def test_client_that_does_not_read_frees_its_slot(self):
        r = self.rig(memory=True)
        api = aw_server.Api(r.service, r.store, ha=r.client)
        api.dispatch = lambda op, args, uid: {"ok": True, "result": "x" * 200000}
        self.serve(api, write_timeout=0.5)
        client = self.connect(ADMIN)
        client.sendall(b'{"v":1,"op":"health","args":{}}\n')
        time.sleep(1.5)
        self.assertEqual(self.server.in_use(), 0)

    def test_a_long_list_is_cut_to_the_response_limit(self):
        self.serve()
        rows = [{"id": "%032d" % n, "card": "x" * 20000} for n in range(50)]
        self.r.service.list = lambda status=None, limit=50: rows
        result = self.ok(ADMIN, "list", {})
        self.assertGreater(len(result), 5)
        self.assertEqual(result, rows[:len(result)])  # the newest are kept
        self.assertLessEqual(len(json.dumps(result)), aw_server.MAX_RESPONSE)


class ServiceThroughSocketTests(SocketCase):
    def test_submit_approve_undo(self):
        self.serve()
        row = self.submit()
        self.assertEqual(sorted(row), ["card", "card_sha256", "expires_at", "id", "payload_sha256", "status"])
        self.assertEqual(self.submit()["id"], row["id"])  # repeating is safe
        self.assertEqual(self.ok(ADMIN, "approve", self.approval(row))["status"], "applied")
        self.assertEqual(self.call(ADMIN, "approve", self.approval(row))["code"], "changed")
        self.assertEqual([x["id"] for x in self.ok(ADMIN, "list", {"status": "applied"})], [row["id"]])
        done = self.ok(ADMIN, "undo", {"id": row["id"]})
        self.assertEqual((done["record"]["status"], done["target_state"]), ("undone", "off"))
        self.assertEqual(self.call(ADMIN, "undo", {"id": row["id"]})["code"], "changed")

    def test_concurrent_approve_from_two_connections(self):
        self.serve()
        row = self.submit()
        real = self.r.client._transport

        def slow(method, path, *args):
            if path == "/api/template":
                time.sleep(0.3)
            return real(method, path, *args)

        self.r.client._transport = slow
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(self.call(ADMIN, "approve", self.approval(row))))
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(sorted(a.get("code", "ok") for a in answers), ["changed", "ok"])
        self.assertEqual(len(self.r.calls("POST", rig.CONFIG)), 1)

    def test_client_that_disconnects_mid_approve(self):
        self.serve()
        row = self.submit()
        real = self.r.client._transport

        def slow(method, path, *args):
            if path == "/api/template":
                time.sleep(0.5)
            return real(method, path, *args)

        self.r.client._transport = slow
        client = self.connect(ADMIN)
        client.sendall(json.dumps({"v": 1, "op": "approve", "args": self.approval(row)}).encode() + b"\n")
        time.sleep(0.2)  # accepted: macOS cannot name a peer that has already gone
        client.close()
        for _ in range(50):
            time.sleep(0.1)
            if self.r.row(row["id"])["status"] == "applied" and not self.server.in_use():
                break
        self.assertEqual((self.r.row(row["id"])["status"], self.server.in_use()), ("applied", 0))

    def test_handler_error_gives_a_fixed_message(self):
        self.serve()
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

        def boom(*_args):
            raise RuntimeError("secret detail " + fake.ADMIN_TOKEN)

        self.r.service.get = boom
        answer = self.call(ADMIN, "get")
        self.assertEqual((answer["ok"], answer["code"]), (False, "precondition"))
        self.assertNotIn("secret", json.dumps(answer) + log.getvalue())
        self.assertIn("RuntimeError", log.getvalue())

    def test_no_response_or_log_contains_the_token(self):
        self.serve(memory=False)
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        row = self.submit()
        said = []
        for break_it in (lambda: self.r.ha.fail_next(count=50), lambda: (self.r.ha._failures.clear(),
                                                                self.r.ha.revoke_token(fake.ADMIN_TOKEN))):
            break_it()
            for op, args in (("approve", self.approval(row)), ("health", {}), ("get", {"id": row["id"]}),
                             ("list", {})):
                said.append(json.dumps(self.call(ADMIN, op, args)))
        self.assertNotIn(fake.ADMIN_TOKEN, "".join(said) + log.getvalue())
        self.assertIn("token_rejected", "".join(said))


class DegradedTests(SocketCase):
    WRITES = ("submit", "approve", "reject", "undo", "reset_limit")

    def check(self, api, code, health):
        self.serve(api)
        for op in self.WRITES:
            uid = CHAT if op == "submit" else ADMIN
            self.assertEqual(self.call(uid, op)["code"], code, op)
        self.assertEqual(self.ok(CHAT, "health", {}), health)

    def test_without_a_token_nothing_is_written(self):
        store = self.rig(memory=True).store
        api = aw_server.Api(None, store, token="missing")
        self.check(api, "no_token", {"token": "missing", "ha": "unreachable", "limited_loads": "off",
                                     "heaters": {"list": "ok", "allowed": 0}, "store": "ok"})
        self.assertEqual(self.ok(ADMIN, "list", {}), [])

    def test_without_a_store_nothing_is_written(self):
        r = self.rig(memory=True)
        api = aw_server.Api(None, None, ha=r.client)
        self.check(api, "precondition", {"token": "ok", "ha": "ok", "limited_loads": "off",
                                         "heaters": {"list": "ok", "allowed": 0}, "store": "error"})
        self.assertEqual(self.call(ADMIN, "list", {})["code"], "precondition")
        self.assertEqual([c for c in r.ha.calls if c["method"] != "GET"], [])


class SocketFileTests(SocketCase):
    def open(self):
        server = aw_server.Server(self.path, None, set(CHATS), {0}, peer_uid=injected_uid)
        server.open()
        return server

    def test_mode_and_a_stale_socket_is_replaced(self):
        old = socket.socket(socket.AF_UNIX)
        old.bind(self.path)
        old.close()
        server = self.open()
        self.assertEqual(stat.S_IMODE(os.lstat(self.path).st_mode), 0o666)
        server.close()
        self.assertFalse(os.path.lexists(self.path))

    def test_a_socket_that_answers_is_left_alone(self):
        first = self.open()
        self.addCleanup(first.close)
        with self.assertRaises(aw_server.ConfigError):
            self.open()

    def test_a_symlink_is_never_followed(self):
        target = os.path.join(self.dir, "victim")
        other = socket.socket(socket.AF_UNIX)
        other.bind(target)
        other.close()
        for destination in (target, os.path.join(self.dir, "nowhere")):
            os.symlink(destination, self.path)
            with self.assertRaises(aw_server.ConfigError):
                self.open()
            os.unlink(self.path)
        self.assertTrue(os.path.lexists(target))
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "nowhere")))

    def test_a_plain_file_is_not_replaced(self):
        Path(self.path).write_text("keep")
        with self.assertRaises(aw_server.ConfigError):
            self.open()
        self.assertEqual(Path(self.path).read_text(), "keep")

    @unittest.skipIf(hasattr(socket, "SO_PEERCRED"), "this platform can check peers")
    def test_refuses_to_start_without_peer_credentials(self):
        with self.assertRaises(aw_server.ConfigError):
            aw_server.Server(self.path, None, {1001}, {0})
        env = {"AGENT_WRITE_SOCKET": self.path, "AGENT_WRITE_SUBMIT_UIDS": "1001", "STATE_DIRECTORY": self.dir}
        self.assertEqual(aw_server.run(env), 2)
        self.assertFalse(os.path.lexists(self.path))

    def test_bad_settings_are_refused(self):
        base = {"AGENT_WRITE_SOCKET": self.path, "AGENT_WRITE_SUBMIT_UIDS": "1001", "STATE_DIRECTORY": self.dir}
        for change in ({"AGENT_WRITE_SUBMIT_UIDS": "chat"}, {"AGENT_WRITE_SUBMIT_UIDS": "0"},
                       {"AGENT_WRITE_APPROVE_UIDS": "1001"}, {"AGENT_WRITE_APPROVE_UIDS": "0,1001"},
                       {"AGENT_WRITE_HA_URL": "http://192.0.2.1:8123"}):
            with self.subTest(change=change):
                self.assertEqual(aw_server.run(dict(base, **change), peer_uid=injected_uid), 2)
        self.assertFalse(os.path.lexists(self.path))


class ProcessTests(SocketCase):
    """The service as a process.  Every connection is taken to come from the UID on its command line."""

    def start(self, uid=ADMIN, token=fake.ADMIN_TOKEN, **env):
        self.ha = fake.FakeHA().start()
        self.addCleanup(self.ha.stop)
        self.ha.set_state(rig.SENSOR, "39", {"unit_of_measurement": "°F"})
        self.ha.set_state(rig.HEATER, "off", {"friendly_name": "Cabin heater"})
        if token is not None:
            Path(self.dir, "ha-token").write_text(token + "\n")
        full = dict(os.environ, AGENT_WRITE_SOCKET=self.path, AGENT_WRITE_HA_URL=self.ha.url,
                    AGENT_WRITE_SUBMIT_UIDS="1001", AGENT_WRITE_LIMITED_LOADS="on", STATE_DIRECTORY=self.dir,
                    CREDENTIALS_DIRECTORY=self.dir, **env)
        self.process = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "tests" / "fixtures" / "agent_write_run.py"), str(uid)],
            env=full, stderr=subprocess.PIPE)
        self.addCleanup(self.finish)
        for _ in range(100):
            if os.path.exists(self.path) or self.process.poll() is not None:
                break
            time.sleep(0.05)

    def finish(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(5)
        self.process.stderr.close()

    def ask(self, op, args):
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(20)
        client.connect(self.path)
        with client:
            client.sendall(json.dumps({"v": 1, "op": op, "args": args}).encode() + b"\n")
            return self.read(client)

    def end(self, code, timeout=25):
        self.assertEqual(self.process.wait(timeout), code, self.process.stderr.read().decode())

    def test_sigterm_turns_the_heater_off_and_exits_zero(self):
        # The same process answers as the submitter and then as root would need two UIDs, so seed the row.
        self.seed()
        self.start()
        self.ha.configs.update(self.configs)
        self.ha.set_state(rig.HEATER, "on")
        self.assertTrue(self.ask("health", {})["ok"])
        self.process.send_signal(signal.SIGTERM)
        self.end(0)
        self.assertEqual(self.ha.state(rig.HEATER), "off")
        self.assertFalse(os.path.lexists(self.path))

    def test_sigterm_is_bounded_when_ha_hangs(self):
        self.seed()
        self.start()
        self.ha.configs.update(self.configs)
        self.ha.set_state(rig.HEATER, "on")
        self.assertTrue(self.ask("health", {})["ok"])
        self.ha.delay("/api/", 60)
        time.sleep(1)
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        self.end(3, timeout=30)  # the heater could not be confirmed off
        self.assertLess(time.monotonic() - started, 27)

    def seed(self):
        """An applied heater row in the store the process will open."""
        import aw_store
        r = self.rig(memory=True)
        ident = r.apply()
        source = r.store
        with source._tx() as db:
            target = aw_store.sqlite3.connect(os.path.join(self.dir, "proposals.sqlite"))
            target.executescript("\n".join(db.iterdump()) + "\nPRAGMA user_version=1;")
            target.close()
        os.chmod(os.path.join(self.dir, "proposals.sqlite"), 0o600)
        self.configs, self.ident = r.ha.configs, ident

    def test_missing_or_bad_token_answers_health_and_posts_nothing(self):
        for token in (None, "not a token"):
            with self.subTest(token=token):
                self.path = os.path.join(self.dir, "s%d" % (token is None))
                self.start(token=token)
                self.assertEqual(self.ask("health", {})["result"]["token"], "missing")
                self.assertEqual(self.ask("reject", {"id": HEX})["code"], "no_token")
                time.sleep(1.5)
                self.assertIsNone(self.process.poll())
                self.process.send_signal(signal.SIGTERM)
                self.end(0)
                self.assertEqual(self.ha.calls, [])

    def test_unusable_store_answers_health_and_posts_nothing(self):
        Path(self.dir, "proposals.sqlite").write_text("not a database")
        self.start()
        self.assertEqual(self.ask("health", {})["result"]["store"], "error")
        self.assertEqual(self.ask("reject", {"id": HEX})["code"], "precondition")
        self.process.send_signal(signal.SIGINT)
        self.end(0)
        self.assertEqual([c for c in self.ha.calls if c["method"] != "GET"], [])

    def test_a_dead_guard_exits_non_zero(self):
        self.start(TEST_KILL_GUARD="1")
        self.end(1)


if __name__ == "__main__":
    unittest.main()
