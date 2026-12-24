#!/usr/bin/env python3
"""The two proposal tools, the socket client and what guards them.  All data is fictional."""
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "tests"))
import agent_tools
import agent_write_client as client_module
import app
import test_agent_registration as registration

PROPOSALS = ["propose_automation", "proposal_status"]
ARGUMENTS = {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
             "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45, "unit": "F",
             "target_kind": "heater", "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}


def names(propose):
    return [item["name"] for item in agent_tools.tool_schemas("anthropic", propose=propose)]


def caller(propose=True, cloud=False):
    return agent_tools.Caller("m1", cloud, False, "add an automation", propose=propose)


class GateTests(registration.Registered):
    def test_proposal_tools_are_listed_only_for_a_caller_that_may_propose(self):
        self.assertEqual(registration.TOOLS, names(False))
        self.assertEqual(registration.TOOLS + PROPOSALS, names(True))
        openai = [item["function"]["name"] for item in agent_tools.tool_schemas("openai")]
        self.assertEqual(registration.TOOLS, openai)

    def test_dispatch_refuses_before_the_handler_runs(self):
        with mock.patch.object(app, "agent_write", side_effect=AssertionError("reached")):
            for name, arguments in (("propose_automation", ARGUMENTS), ("proposal_status", {"id": "a" * 32})):
                result = agent_tools.dispatch(name, arguments, caller(propose=False))
                self.assertEqual("That lookup does not exist.", result["summary"])

    def test_no_tool_named_approve_apply_undo_reset(self):
        for name in names(True):
            self.assertIsNone(re.search("approve|apply|reject|undo|reset|enable|disable", name), name)
        self.assertEqual(["propose_automation"], [t.name for t in agent_tools.tools() if not t.read_only])
        for op in ("approve", "reject", "undo", "reset_limit", "list"):
            self.assertFalse(hasattr(client_module.Client, op), op)

    def test_only_a_propose_name_may_change_anything(self):
        with self.assertRaises(ValueError):
            agent_tools.register(agent_tools.Tool("set_switch", "d", {"type": "object"}, lambda a, c: {},
                                                  read_only=False))

    def test_schema_is_the_payload_and_tells_the_model_not_to_invent_limits(self):
        schema = agent_tools.tool_schemas("anthropic", propose=True)[-2]
        self.assertEqual("propose_automation", schema["name"])
        properties = schema["input_schema"]["properties"]
        self.assertEqual({"name", "sensor_entity", "target_entity", "on_below", "off_above", "unit", "for_minutes",
                          "target_kind", "when_sensor_unavailable", "max_on_minutes"}, set(properties))
        self.assertEqual(["name", "sensor_entity", "target_entity", "on_below", "off_above", "unit",
                          "when_sensor_unavailable", "target_kind"], schema["input_schema"]["required"])
        self.assertFalse(schema["input_schema"]["additionalProperties"])
        for text in (schema["description"], properties["off_above"]["description"],
                     properties["max_on_minutes"]["description"]):
            self.assertIn("never invent", text.lower())
        self.assertIn("unit", properties["unit"]["description"].lower())

    def test_number_accepts_int_and_float_only(self):
        tool = agent_tools.Tool("n", "d", {"properties": {"v": {"type": "number", "minimum": -1, "maximum": 50}}},
                                lambda a, c: {})
        for good in (40, 40.5):
            self.assertEqual({"v": good}, agent_tools.validate_arguments(tool, {"v": good}))
        for bad in (True, "40", float("nan"), float("inf"), 51, -2, None):
            with self.assertRaises(ValueError):
                agent_tools.validate_arguments(tool, {"v": bad})

    def test_missing_fields_are_named_and_nothing_is_sent(self):
        partial = {key: value for key, value in ARGUMENTS.items() if key not in ("off_above", "max_on_minutes")}
        with mock.patch.object(app, "agent_write", side_effect=AssertionError("sent")):
            result = agent_tools.dispatch("propose_automation", partial, caller())
        self.assertFalse(result["ok"])
        for word in ("off_above", "max_on_minutes", "Ask"):
            self.assertIn(word, result["summary"])

    def test_read_mode_instructions_do_not_change(self):
        for mode in ("m1", "m2", "m3"):
            text = agent_tools.instructions(mode, base="BASE", suffix="")
            self.assertNotIn("## Proposals", text)
            self.assertNotIn("run time", text)
        text = agent_tools.instructions("m1_propose", base="BASE", suffix="")
        self.assertIn("Ask for the off temperature and the maximum run time if they were not given", text)
        self.assertIn("A proposal is not applied until the owner approves it in the Control Panel", text)
        self.assertIn("propose a change", text)
        rules = agent_tools.RULES_PATH.read_text(encoding="utf-8").strip()
        self.assertEqual(agent_tools.DEFAULT_TOOL_RULES.strip(), rules)


class OneShotServer:
    """A Unix socket that records each request line and answers as told."""

    def __init__(self, test, answer):
        folder = tempfile.TemporaryDirectory(dir="/tmp")  # macOS limits a socket path to about 100 bytes
        test.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "s")
        self.requests, self.connections, self.answer = [], 0, answer
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(self.path)
        self.listener.listen(4)
        self.done = threading.Event()
        test.addCleanup(self.close)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            data = b""
            while not data.endswith(b"\n"):
                part = connection.recv(65536)
                if not part:
                    break
                data += part
            self.requests.append(data)
            if self.answer is None:  # silent: the client must time out
                self.done.wait(5)
            else:
                try:
                    connection.sendall(self.answer)
                except OSError:
                    pass
            connection.close()

    def close(self):
        self.done.set()
        self.listener.close()

    def client(self):
        return client_module.Client(self.path, owner_uids={os.getuid()})


class ClientTests(unittest.TestCase):
    def test_submit_sends_one_line_in_protocol_form(self):
        server = OneShotServer(self, b'{"ok":true,"result":{"id":"x"}}\n')
        self.assertEqual({"id": "x"}, server.client().submit({"name": "n"}, "Boat Chat"))
        self.assertEqual({"v": 1, "op": "submit", "args": {"kind": "threshold_switch", "payload": {"name": "n"},
                                                          "origin": {"label": "Boat Chat", "unstated": []}}},
                         json.loads(server.requests[0]))

    def test_refusal_carries_code_and_clean_message(self):
        server = OneShotServer(self, json.dumps({"ok": False, "code": "target_busy",
                                                 "message": "Busy\n\u202esecond " + "x" * 900}).encode() + b"\n")
        with self.assertRaises(client_module.Refused) as caught:
            server.client().health()
        self.assertEqual("target_busy", caught.exception.code)
        self.assertLessEqual(len(str(caught.exception)), 300)
        self.assertNotIn("\n", str(caught.exception))
        self.assertNotIn("\u202e", str(caught.exception))

    def test_timeout_is_unconfirmed_and_not_retried(self):
        server = OneShotServer(self, None)
        with mock.patch.object(client_module, "SUBMIT_TIMEOUT", 0.3):
            started = time.monotonic()
            with self.assertRaises(client_module.Unconfirmed):
                server.client().submit({}, "")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(1, server.connections)

    def test_bad_reply_and_oversize_reply_are_unconfirmed(self):
        for answer in (b"", b"not json\n", b'{"ok":"yes"}\n', b"x" * (client_module.RESPONSE_CAP + 10)):
            server = OneShotServer(self, answer)
            with self.assertRaises(client_module.Unconfirmed):
                server.client().submit({}, "")

    def test_oversize_request_is_never_sent(self):
        server = OneShotServer(self, b"")
        with self.assertRaises(client_module.NotSent):
            server.client().submit({"name": "n" * client_module.REQUEST_CAP}, "")
        self.assertEqual(0, server.connections)

    def test_missing_wrong_owner_link_or_plain_file_is_not_sent(self):
        server = OneShotServer(self, b"")
        folder = os.path.dirname(server.path)
        link, plain = os.path.join(folder, "l"), os.path.join(folder, "f")
        os.symlink(server.path, link)
        Path(plain).write_text("x")
        for path, owners in ((server.path + "x", {os.getuid()}), (link, {os.getuid()}), (plain, {os.getuid()}),
                             (server.path, {os.getuid() + 1})):
            with self.assertRaises(client_module.NotSent):
                client_module.Client(path, owner_uids=owners).submit({}, "")
        self.assertEqual(0, server.connections)

    def test_default_path_and_owners(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BOAT_CHAT_AGENT_WRITE_SOCKET", None)
            self.assertEqual("/run/vesselstack-agent-write/agent-write.sock", client_module.Client().path)
        with mock.patch.object(client_module.pwd, "getpwnam", side_effect=KeyError("none")):
            self.assertEqual({0}, client_module.Client().owner_uids)
        with mock.patch.object(client_module.pwd, "getpwnam", return_value=mock.Mock(pw_uid=991)):
            self.assertEqual({0, 991}, client_module.Client().owner_uids)


if __name__ == "__main__":
    unittest.main()
