#!/usr/bin/env python3
"""The real local MCP adapter against Boat Chat's real tools socket: HTTP with a real token on one side, the
registered boat tools on the other.  Only the boat's sources, the write service and the peer UID are stand-ins.
All data is fictional.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "boat-chat", ROOT / "tests", ROOT / "agent-mcp"):
    sys.path.insert(0, str(_path))
import agent_tools
import agent_tools_socket as tools_socket
import agent_write_client
import app
import mcp_admin
import mcp_protocol
import mcp_tools_client
import test_agent_registration as registration

# not `import server`: agent-write has a module of that name in the same test process
_spec = importlib.util.spec_from_file_location("agent_mcp_server_join", str(ROOT / "agent-mcp" / "server.py"))
entry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entry)

ADAPTER = 4242
PROPOSAL = {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
            "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45, "unit": "F",
            "target_kind": "heater", "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}
STATES = [{"entity_id": "sensor.cabin_temperature", "state": "41", "attributes": {}},
          {"entity_id": "switch.cabin_heater", "state": "off", "attributes": {}}]


HOSTED_SEARCH = app.search_hosted_docs  # before the stand-in sources replace it


@unittest.skipIf(os.getuid() == 0, "the adapter refuses root as Boat Chat's account")
class Join(registration.Registered):
    def setUp(self):
        saved = (dict(agent_tools._TOOLS), agent_tools._POLICY)
        self.addCleanup(self.restore_tools, saved)
        super().setUp()
        short = tempfile.mkdtemp(prefix="vsj", dir="/tmp")  # Unix socket paths are limited to about 104 bytes
        self.addCleanup(shutil.rmtree, short, True)
        path = os.path.join(short, "tools.sock")
        state = os.path.join(short, "state")
        os.mkdir(state)

        self.short = short
        self.write = mock.Mock()
        self.write.health.return_value = {"token": "ok"}
        self.write.submit.return_value = {"id": "a" * 32, "status": "pending", "expires_at": "2026-12-30T12:00:00Z"}
        stand_ins = (mock.patch.dict(os.environ, {"BOAT_CHAT_AGENT_TOOLS": "propose"}),
                     registration.sources(get_ha_all_states=lambda: json.loads(json.dumps(STATES))),
                     mock.patch.object(app, "agent_write", return_value=self.write),
                     mock.patch.object(tools_socket, "log"))
        for stand_in in stand_ins:
            stand_in.__enter__()
            self.addCleanup(stand_in.__exit__, None, None, None)

        self.service = tools_socket.Service("propose", app._agent_outside_hooks())
        self.socket_server = tools_socket.Server(path, {ADAPTER}, self.service, peer_uid=lambda _c: ADAPTER)
        self.socket_server.start()
        self.addCleanup(self.socket_server.close)

        self.admin = mcp_admin.Admin(short, state, uid=-1, state_uids={os.geteuid()})
        record, self.token = self.admin.add("laptop")
        self.ident = record["id"]
        server = entry.build({"AGENT_MCP_CHAT_UID": str(os.getuid()), "AGENT_MCP_PORT": "0", "AGENT_MCP_TEST_BIND": "1",
                              "AGENT_MCP_TOOLS_SOCKET": path, "AGENT_MCP_DIR": short, "STATE_DIRECTORY": state},
                             owner_uids={os.geteuid()})
        self.port = server.port
        stop = threading.Event()
        thread = threading.Thread(target=server.serve, args=(stop,), daemon=True)
        thread.start()

        def finish():
            stop.set()
            thread.join(5)
            server.close()

        self.addCleanup(finish)

    @staticmethod
    def restore_tools(saved):
        agent_tools.reset_for_tests()
        agent_tools._TOOLS.update(saved[0])
        agent_tools._POLICY = saved[1]

    def test_guessing_an_mmsi_shows_nothing_to_a_connected_app(self):
        real = "999000111"
        notes = Path(tempfile.mkdtemp(dir=self.short)) / "notes.md"
        notes.write_text(f"# Radio\n\nThe radio number is {real}. The radio fuse is by the helm.\n")
        facts = notes.with_name("boat_facts.json")
        facts.write_text(json.dumps({"vessel": {"mmsi": real}}))
        for patcher in (mock.patch.object(app, "search_hosted_docs", HOSTED_SEARCH),
                        mock.patch.object(app, "load_boat_facts", lambda: {"vessel": {"mmsi": real}}),
                        mock.patch.object(app.memory_index, "DEFAULT_DOC_PATHS", [facts, notes]),
                        mock.patch.object(app, "DOC_PATHS", [facts, notes]),
                        mock.patch.object(app.memory_index, "embed_text", side_effect=AssertionError("embedded")),
                        mock.patch.dict(os.environ, {"BOAT_CHAT_MEMORY_DB": str(notes.with_name("m.sqlite")),
                                                     "BOAT_CHAT_EMBEDDING_MODEL": "example-model"}),
                        mock.patch.object(self.service, "calls", tools_socket.Window(((60, 10_000),), time.monotonic))):
            patcher.start()
            self.addCleanup(patcher.stop)
        for indexed in (False, True):
            if indexed:
                with mock.patch.object(app.memory_index, "embed_text", return_value=[0.0] * 384):
                    app.memory_index.rebuild()
            for length in (3, 5, 7, 8, 9):
                for name, field, question in (("search_docs", "query", "{}"), ("search_docs", "query", "radio {}"),
                                              ("ha_entities", "search", "{}")):
                    right, wrong = (self.ask_boat(name, {field: question.format(value)})
                                    for value in (real[:length], "5" * length))
                    self.assertTrue(right["ok"], right)
                    self.assertEqual(wrong, right, (indexed, name, length))
        found = self.ask_boat("search_docs", {"query": "radio"})
        self.assertTrue(found.get("result", {}).get("data", {}).get("results"), found)

    def ask_boat(self, name, arguments):
        line = json.dumps({"v": 1, "op": "call", "args": {
            "client": {"id": self.ident, "name": "laptop"}, "name": name, "arguments": arguments,
            "request_id": "0" * 16}}).encode()
        return self.service.answer(line)

    def test_a_slow_read_for_a_connected_app_does_not_pause_boat_chat(self):
        app._agent_seed_forget()
        self.addCleanup(app._agent_seed_forget)

        def slow():
            raise TimeoutError("timed out")

        source = ("self", "http://example.invalid")
        with app._agent_outside_scope({}, None, time.monotonic() + 30):
            self.assertEqual({}, app._agent_seed_reads({source: slow}))
            self.assertEqual({}, app._agent_seed_reads({source: lambda: "up"}))  # paused for apps
        self.assertEqual({"self": "up"}, app._agent_seed_reads({source: lambda: "up"}))

    def test_five_simultaneous_reads_all_succeed(self):
        def slow(args, caller):
            time.sleep(1.5)
            return {"summary": "ok"}

        agent_tools.register(agent_tools.Tool("slow_read", "d", {"type": "object", "properties": {}}, slow))
        found = []
        threads = [threading.Thread(target=lambda: found.append(
            self.post("tools/call", {"name": "slow_read", "arguments": {}}))) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual([(200, False)] * 5, [(status, body["result"]["isError"]) for status, body in found], found)

    def post(self, method, params=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                                                       "params": params or {}}),
                           {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        response = connection.getresponse()
        body = response.read()
        try:
            return response.status, json.loads(body)
        except ValueError:
            return response.status, body.decode()

    def tool(self, name, arguments=None):
        """(isError, the text block) of one tools/call."""
        status, body = self.post("tools/call", {"name": name, "arguments": arguments or {}})
        self.assertEqual(200, status, body)
        content, = body["result"]["content"]
        return body["result"]["isError"], content["text"]

    def test_initialize_list_read_and_propose(self):
        status, body = self.post("initialize", {"protocolVersion": "2025-11-25"})
        self.assertEqual(200, status, body)
        text = body["result"]["instructions"]
        self.assertLessEqual(len(text), 4000)
        self.assertIn("outside client", text)
        status, body = self.post("tools/list")
        listed = {tool["name"]: tool["annotations"]["readOnlyHint"] for tool in body["result"]["tools"]}
        self.assertTrue(listed["boat_overview"])
        self.assertFalse(listed["propose_automation"])
        failed, text = self.tool("boat_overview")
        self.assertFalse(failed, text)
        self.assertTrue(json.loads(text)["ok"])
        failed, text = self.tool("propose_automation", PROPOSAL)
        self.assertFalse(failed, text)
        self.assertEqual(app.PROPOSED, json.loads(text)["summary"])
        self.assertEqual("Connected app: laptop", self.write.submit.call_args.args[1])

    def test_revoking_the_token_takes_effect_at_once(self):
        self.assertEqual(200, self.post("tools/list")[0])
        self.admin.revoke(self.ident)
        self.assertEqual(401, self.post("tools/list")[0])
        self.assertEqual(401, self.post("tools/call", {"name": "propose_automation", "arguments": PROPOSAL})[0])
        self.write.submit.assert_not_called()

    def test_both_sides_agree_on_every_refusal(self):
        self.assertEqual({"bad_request", "busy", "rate_limited", "signin_pending", "off", "failed"},
                         set(tools_socket.MESSAGES))
        self.assertEqual(set(tools_socket.MESSAGES) - {"failed"}, set(mcp_protocol.NOT_RUN))
        self.assertEqual(tools_socket.MESSAGES["signin_pending"], mcp_protocol.SIGNIN)
        self.assertEqual(tools_socket.UNCONFIRMED, mcp_protocol.MAY_HAVE_SENT)
        sentences = list(tools_socket.MESSAGES.values()) + [tools_socket.TOO_MANY_PROPOSALS]
        for sentence in sentences:  # none is cut or rewritten on the way through
            self.assertEqual(sentence, mcp_tools_client.one_line(sentence))
        for code, sentence in tools_socket.MESSAGES.items():
            answer = {"ok": False, "code": code, "message": sentence}
            with self.subTest(code=code), mock.patch.object(self.service, "answer", return_value=answer):
                status, body = self.post("tools/list")
                self.assertEqual((503, -32000, sentence), (status, body["error"]["code"], body["error"]["message"]))
                if code == "signin_pending":
                    status, body = self.post("tools/call", {"name": "boat_overview"})
                    self.assertEqual((503, sentence), (status, body["error"]["message"]))
                    continue
                self.assertEqual((True, sentence), self.tool("boat_overview"))
                # Only a failure may follow a proposal that was made.
                self.assertEqual((True, mcp_protocol.MAY_HAVE_SENT if code == "failed" else sentence),
                                 self.tool("propose_automation", PROPOSAL))

    def test_the_owners_setting_and_a_pending_sign_out_reach_the_app(self):
        os.environ["BOAT_CHAT_AGENT_TOOLS"] = "off"
        self.assertEqual((True, tools_socket.MESSAGES["off"]), self.tool("boat_overview"))
        with mock.patch.object(app.vsauth, "strict_signout_pending", return_value=True):
            status, body = self.post("tools/call", {"name": "boat_overview"})
            self.assertEqual((503, mcp_protocol.SIGNIN), (status, body["error"]["message"]))

    def check_may_have_sent(self):
        failed, text = self.tool("propose_automation", PROPOSAL)
        self.assertTrue(failed, text)
        self.assertIn("may have been sent", text)
        self.assertIn(mcp_protocol.MAY_HAVE_SENT, text)

    def test_a_proposal_past_boat_chats_deadline_may_have_been_sent(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.write.submit.side_effect = lambda *a: release.wait(20) and {}
        self.service.call_seconds = 0.5
        self.check_may_have_sent()

    def test_a_proposal_the_write_service_did_not_answer_may_have_been_sent(self):
        for error in (agent_write_client.Unconfirmed(), TimeoutError()):
            self.write.submit.side_effect = error
            with self.subTest(error=type(error).__name__):
                self.check_may_have_sent()

    def test_a_proposal_whose_answer_is_lost_may_have_been_sent(self):
        with mock.patch.object(self.socket_server, "_send", lambda connection, data: None):
            self.check_may_have_sent()
        self.assertEqual(1, self.write.submit.call_count)


if __name__ == "__main__":
    unittest.main()
