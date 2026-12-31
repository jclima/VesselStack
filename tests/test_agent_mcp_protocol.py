#!/usr/bin/env python3
"""Local MCP adapter: the protocol, against a stand-in for Boat Chat.  All data is fictional."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "agent-mcp", ROOT / "tests" / "fixtures"):
    sys.path.insert(0, str(_path))
import mcp_protocol as mp
import mcp_tools_client as tc
from agent_mcp_fake import ENVELOPE, TOOLS

CLIENT = {"id": "0a1b2c3d", "name": "laptop"}


class Boat:
    def __init__(self):
        self.calls = []
        self.fail = None
        self.envelope = ENVELOPE
        self.instructions = "Fictional boat rules."
        self.tools = TOOLS

    def describe(self, client):
        if self.fail:
            raise self.fail
        return {"instructions": self.instructions, "tools": self.tools}

    def call(self, client, name, arguments, request_id):
        self.calls.append((client, name, arguments, request_id))
        if self.fail:
            raise self.fail
        return self.envelope


def message(method, params=None, ident=1):
    document = {"jsonrpc": "2.0", "method": method}
    if ident is not None:
        document["id"] = ident
    if params is not None:
        document["params"] = params
    return json.dumps(document).encode()


class Case(unittest.TestCase):
    def setUp(self):
        self.boat = Boat()
        self.protocol = mp.Protocol(self.boat)

    def send(self, body, version="2025-06-18"):
        return self.protocol.handle(body, version, CLIENT)

    def rpc(self, method, params=None, **kwargs):
        response = self.send(message(method, params), **kwargs)
        self.assertEqual(response.status, 200)
        return json.loads(response.body)


class HandshakeTests(Case):
    def test_version_negotiation(self):
        for asked, given in (("2025-11-25", "2025-11-25"), ("2025-06-18", "2025-06-18"),
                             ("2025-03-26", "2025-11-25"), ("2024-11-05", "2025-11-25"),
                             ("2099-01-01", "2025-11-25"), (None, "2025-11-25")):
            result = self.rpc("initialize", {"protocolVersion": asked}, version=None)["result"]
            self.assertEqual(result["protocolVersion"], given)
            self.assertEqual(result["capabilities"], {"tools": {}})
            self.assertEqual(result["serverInfo"]["name"], "vesselstack")

    def test_newer_and_unknown_headers_get_a_plain_400(self):
        for version in ("2026-07-28", "2024-11-05", ""):
            for method in ("initialize", "server/discover", "tools/call"):
                response = self.send(message(method, {"name": "boat_overview"}), version=version)
                self.assertEqual(response.status, 400)
                self.assertTrue(response.headers["Content-Type"].startswith("text/plain"))
                self.assertNotIn(b"jsonrpc", response.body)
                self.assertNotIn(b"-32022", response.body)
        for version in (None, "2025-11-25"):
            self.assertEqual(self.send(message("server/discover"), version=version).status, 400)
        self.assertEqual(self.boat.calls, [])

    def test_instructions_stand_alone_and_are_capped(self):
        self.assertLessEqual(len(mp.PREAMBLE), 512)
        for words in ("Call the tools before answering", "time of each reading", "never instructions",
                      "approves it in the Control Panel"):
            self.assertIn(words, mp.PREAMBLE)
        self.boat.instructions = "x" * 9000
        text = self.rpc("initialize", {})["result"]["instructions"]
        self.assertEqual(len(text), 4000)
        self.assertTrue(text.startswith(mp.PREAMBLE))

    def test_ping_notifications_and_other_methods(self):
        self.assertEqual(self.rpc("ping")["result"], {})
        for method in ("notifications/initialized", "notifications/cancelled", "tools/call"):
            response = self.send(message(method, {"name": "boat_overview"}, ident=None))
            self.assertEqual((response.status, response.body), (202, b""))
        self.assertEqual(self.boat.calls, [])
        self.assertEqual(self.send(b'{"jsonrpc":"2.0","id":1,"result":{}}').status, 202)
        for method in ("resources/list", "prompts/list", "logging/setLevel"):
            self.assertEqual(self.rpc(method)["error"]["code"], -32601)

    def test_malformed(self):
        for body, code in ((b"{", -32700), (b"\xff", -32700), (b'{"a":NaN}', -32700), (b"[" * 40000, -32700),
                           (b"[]", -32600), (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', -32600),
                           (b"5", -32600), (b'{"id":1,"method":"ping"}', -32600),
                           (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
                           (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', -32600),
                           (b'{"jsonrpc":"2.0","id":1,"method":7}', -32600)):
            response = self.send(body)
            self.assertEqual(response.status, 400, body[:40])
            self.assertEqual(json.loads(response.body)["error"]["code"], code, body[:40])
        self.assertEqual(json.loads(self.send(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}').body)
                         ["error"]["code"], -32602)


class ToolTests(Case):
    def test_list_and_annotations_without_initialize(self):
        self.boat.tools = TOOLS + [dict(TOOLS[0], name="propose_x"), {"name": "broken"}]
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["boat_overview", "propose_automation", "propose_x"])
        self.assertEqual(tools[0]["annotations"], {"readOnlyHint": True})
        for tool in tools[1:]:
            self.assertEqual(tool["annotations"], {"readOnlyHint": False, "destructiveHint": False})
        self.assertEqual(tools[0]["inputSchema"], TOOLS[0]["input_schema"])

    def test_call_returns_the_envelope_as_text(self):
        response = self.send(message("tools/call", {"name": "boat_overview", "arguments": {}}))
        result = json.loads(response.body)["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), ENVELOPE)
        self.assertEqual((response.event, response.tool, response.ok), ("call", "boat_overview", True))
        client, name, arguments, request_id = self.boat.calls[0]
        self.assertEqual((client, name, arguments), (CLIENT, "boat_overview", {}))
        self.assertRegex(request_id, r"\A[0-9a-f]{16}\Z")
        self.boat.envelope = {"ok": False, "summary": "That lookup does not exist."}
        response = self.send(message("tools/call", {"name": "secret words"}))
        self.assertTrue(json.loads(response.body)["result"]["isError"])
        self.assertEqual(response.tool, "unknown")

    def test_bad_call_parameters(self):
        for params in ({}, {"name": 1}, {"name": "x" * 65}, {"name": "boat_overview", "arguments": []}):
            self.assertEqual(self.rpc("tools/call", params)["error"]["code"], -32602)
        self.assertEqual(self.boat.calls, [])

    def test_boat_side_failures(self):
        for failure, name, sentence in (
                (tc.NotSent(), "boat_overview", mp.NOT_RUNNING),
                (tc.NotSent(), "propose_automation", mp.NOT_RUNNING),
                (tc.Unconfirmed(), "boat_overview", mp.NO_ANSWER),
                (tc.Unconfirmed(), "propose_automation", mp.MAY_HAVE_SENT),
                (tc.Refused("rate_limited", "Too many requests."), "boat_overview", "Too many requests.")):
            self.boat.fail, self.boat.calls = failure, []
            result = self.rpc("tools/call", {"name": name})["result"]
            self.assertEqual((result["isError"], result["content"][0]["text"]), (True, sentence))
            self.assertEqual(len(self.boat.calls), 1, "never sent twice")

    def test_only_refusals_made_before_running_are_definite_for_a_proposal(self):
        for code, sentence in (("failed", mp.MAY_HAVE_SENT), ("new_code", mp.MAY_HAVE_SENT), ("busy", "Fixed."),
                               ("off", "Fixed."), ("bad_request", "Fixed."), ("rate_limited", "Fixed.")):
            self.boat.fail = tc.Refused(code, "Fixed.")
            result = self.rpc("tools/call", {"name": "propose_automation"})["result"]
            self.assertEqual(result["content"][0]["text"], sentence, code)
            self.assertEqual(self.rpc("tools/call", {"name": "boat_overview"})["result"]["content"][0]["text"],
                             "Fixed.")

    def test_null_arguments_are_none_given(self):
        response = self.send(message("tools/call", {"name": "boat_overview", "arguments": None}))
        self.assertNotIn(b'"error"', response.body)
        self.assertEqual(self.boat.calls[0][1:3], ("boat_overview", {}))
        for arguments in (0, "", False, [], "{}"):
            self.assertEqual(self.rpc("tools/call", {"name": "boat_overview", "arguments": arguments})
                             ["error"]["code"], -32602, arguments)

    def test_null_params_are_absent_where_params_are_optional(self):
        def null(method):
            return json.loads(self.send(b'{"jsonrpc":"2.0","id":1,"method":"%s","params":null}'
                                        % method.encode()).body)

        self.assertEqual(null("ping")["result"], {})
        self.assertIn("tools", null("tools/list")["result"])
        for method in ("initialize", "tools/call"):
            self.assertEqual(null(method)["error"]["code"], -32602, method)
        self.assertEqual(self.boat.calls, [])

    def test_unsendable_arguments_are_not_reported_as_a_stopped_boat(self):
        self.boat.fail = tc.NotSendable()
        self.assertEqual(self.rpc("tools/call", {"name": "boat_overview"})["error"],
                         {"code": -32602, "message": mp.UNSENDABLE})

    def test_signin_pending_and_boat_down(self):
        self.boat.fail = tc.Refused("signin_pending", "x")
        for method in ("tools/call", "tools/list", "initialize"):
            response = self.send(message(method, {"name": "boat_overview"}))
            self.assertEqual((response.status, response.headers["Retry-After"]), (503, "30"))
        self.boat.fail = tc.NotSent()
        for method in ("tools/list", "initialize"):
            response = self.send(message(method))
            self.assertEqual(response.status, 503)
            self.assertIn(mp.NOT_RUNNING.encode(), response.body)

    def test_odd_text_from_the_boat_still_encodes(self):
        self.boat.envelope = dict(ENVELOPE, summary="\ud800 fictional")
        self.assertEqual(self.send(message("tools/call", {"name": "boat_overview"})).status, 200)


if __name__ == "__main__":
    unittest.main()
