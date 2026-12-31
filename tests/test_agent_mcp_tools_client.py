#!/usr/bin/env python3
"""Local MCP adapter: its side of Boat Chat's tools socket.  All data is fictional."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "agent-mcp", ROOT / "tests" / "fixtures"):
    sys.path.insert(0, str(_path))
import mcp_tools_client as tc
from agent_mcp_fake import FakeBoatChat, slow

CLIENT = {"id": "0a1b2c3d", "name": "laptop"}


class Case(unittest.TestCase):
    def fake(self, reply=None):
        fake = FakeBoatChat(reply)
        self.addCleanup(fake.close)
        return fake

    def client(self, fake, **kwargs):
        kwargs.setdefault("owner_uid", os.getuid())
        return tc.Client(fake.path, **kwargs)

    def test_the_three_operations_and_their_exact_shape(self):
        fake = self.fake()
        client = self.client(fake)
        self.assertEqual(client.health()["mode"], "propose")
        self.assertEqual(len(client.describe(CLIENT)["tools"]), 2)
        self.assertTrue(client.call(CLIENT, "boat_overview", {}, "0123456789abcdef")["ok"])
        self.assertEqual(fake.requests, [
            {"v": 1, "op": "health", "args": {}},
            {"v": 1, "op": "describe", "args": {"client": CLIENT}},
            {"v": 1, "op": "call", "args": {"client": CLIENT, "name": "boat_overview", "arguments": {},
                                            "request_id": "0123456789abcdef"}}])

    def test_refused(self):
        fake = self.fake(lambda r: b'{"ok":false,"code":"busy","message":"The boat\\nis busy."}\n')
        with self.assertRaises(tc.Refused) as raised:
            self.client(fake).health()
        self.assertEqual((raised.exception.code, str(raised.exception)), ("busy", "The boat is busy."))

    def test_not_sent(self):
        fake = self.fake()
        plain = os.path.join(fake.dir, "plain")
        Path(plain).write_text("x")
        link = os.path.join(fake.dir, "link")
        os.symlink(fake.path, link)
        uid = os.getuid()
        for client in (tc.Client(os.path.join(fake.dir, "missing"), uid), tc.Client(plain, uid),
                       tc.Client(link, uid), tc.Client(fake.path, uid + 1), tc.Client(fake.path, None)):
            with self.assertRaises(tc.NotSent):
                client.health()
        deep = {}
        for _ in range(100000):
            deep = {"a": deep}
        for arguments in ({"x": "a" * tc.REQUEST_CAP}, {"x": float("inf")}, {"x": "\ud800"}, deep):
            with self.assertRaises(tc.NotSendable):
                self.client(fake).call(CLIENT, "boat_overview", arguments, "0123456789abcdef")
        self.assertEqual(fake.requests, [])

    def test_unconfirmed_is_sent_once(self):
        big = json.dumps({"ok": True, "result": {"x": "a" * tc.RESPONSE_CAP}}).encode() + b"\n"
        for reply in (lambda r: None, lambda r: b"nonsense\n", lambda r: b'{"ok":true}\n', lambda r: b"[1]\n",
                      lambda r: big, lambda r: b'{"ok":true,"result":{}}', slow(0.6)):
            fake = self.fake(reply)
            with self.assertRaises(tc.Unconfirmed):
                self.client(fake, timeout=0.3).call(CLIENT, "propose_automation", {}, "0123456789abcdef")
            self.assertEqual(len(fake.requests), 1)


if __name__ == "__main__":
    unittest.main()
