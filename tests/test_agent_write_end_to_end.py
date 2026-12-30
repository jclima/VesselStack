#!/usr/bin/env python3
"""A heater change from Boat Chat's tool to the Control Panel's approval and removal, with the write service
as its own process and the fake Home Assistant behind it.  All data is fictional.

The service takes the caller's UID from a file here, because macOS has no SO_PEERCRED: 1001 is Boat Chat,
0 is the Control Panel.  tests/test-agent-write-linux.sh checks the real peer UIDs.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "control-panel", ROOT / "boat-chat", ROOT / "tests", ROOT / "tests" / "fixtures",
              ROOT / "agent-write"):
    sys.path.insert(0, str(_path))
import agent_changes
import agent_tools
import agent_write_client
import agent_write_rig as rig_module
import app

RUNNER = """import sys
sys.path.insert(0, sys.argv[2])
import aw_server
sys.exit(aw_server.run(__import__("os").environ, peer_uid=lambda _c: int(open(sys.argv[1]).read())))
"""


class EndToEnd(unittest.TestCase):
    def setUp(self):
        # Another test loads a second copy of app.py, which takes over the registry: register this copy's tools.
        saved = (dict(agent_tools._TOOLS), agent_tools._POLICY)
        self.addCleanup(self.restore_tools, saved)
        agent_tools.reset_for_tests()
        app.register_agent_tools()
        short = tempfile.mkdtemp(prefix="vse2", dir="/tmp")  # Unix socket paths are limited to about 104 bytes
        self.addCleanup(shutil.rmtree, short, True)
        self.socket_path = os.path.join(short, "w.sock")
        self.who = Path(short, "peer")
        with mock.patch.object(rig_module, "START", time.time()):
            self.rig = rig_module.Rig(self, sensor="38")
        state = self.rig.path.parent
        (state / "ha-token").write_text(rig_module.fake.ADMIN_TOKEN)
        env = dict(os.environ, AGENT_WRITE_HA_URL=self.rig.ha.url, AGENT_WRITE_SOCKET=self.socket_path,
                   AGENT_WRITE_SUBMIT_UIDS="1001", AGENT_WRITE_LIMITED_LOADS="on",
                   STATE_DIRECTORY=str(state), CREDENTIALS_DIRECTORY=str(state))
        self.who.write_text("1001")
        process = subprocess.Popen([sys.executable, "-B", "-c", RUNNER, str(self.who), str(ROOT / "agent-write")],
                                   env=env, stderr=subprocess.DEVNULL)

        def stop():
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

        self.addCleanup(stop)
        for _ in range(400):
            if os.path.exists(self.socket_path) or process.poll() is not None:
                break
            time.sleep(0.05)
        self.assertIsNone(process.poll(), "the write service did not start")

    @staticmethod
    def restore_tools(saved):
        agent_tools.reset_for_tests()
        agent_tools._TOOLS.update(saved[0])
        agent_tools._POLICY = saved[1]

    def propose(self):
        client = agent_write_client.Client(self.socket_path, owner_uids={os.getuid()})
        caller = agent_tools.Caller(mode="m1", cloud=False, share_identity=False, propose=True,
                                    message="turn on my heater below 40F")
        rows = []
        token = app._AGENT_PROPOSALS.set(rows)
        try:
            with mock.patch.object(app, "agent_write", lambda: client):
                result = agent_tools.dispatch("propose_automation", {
                    "name": "Cabin heater below 40", "sensor_entity": rig_module.SENSOR,
                    "target_entity": rig_module.HEATER, "on_below": 40, "off_above": 45, "unit": "F",
                    "target_kind": "heater", "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}, caller)
        finally:
            app._AGENT_PROPOSALS.reset(token)
        self.assertEqual(["sent"], [row["outcome"] for row in rows], result)
        return rows[0]

    def panel(self):
        self.who.write_text("0")
        answer = agent_changes.call(self.socket_path, "list", {"status": "pending"}, 30)
        row, = answer["result"]
        return row

    def test_propose_approve_and_undo(self):
        card = self.propose()
        self.assertEqual(self.rig.calls("POST", rig_module.CONFIG), [], "a proposal writes nothing")
        row = self.panel()
        self.assertEqual(card["id"], row["id"])
        status, body = agent_changes.approve(
            {"id": row["id"], "payload_sha256": row["payload_sha256"], "card_sha256": row["card_sha256"],
             "confirmation": "APPROVE", "attested": True, "passphrase": "fictional"},
            self.socket_path, lambda _missing: True)
        self.assertEqual((status, body["record"]["status"]), (200, "applied"), body)
        self.rig.on()
        status, body = agent_changes.undo({"id": row["id"], "confirmation": "UNDO"}, self.socket_path)
        self.assertEqual((status, body["record"]["status"], body["target_state"]), (200, "undone", "off"), body)

        self.assertEqual(len(self.rig.calls("POST", rig_module.CONFIG)), 1)
        deleted, = self.rig.calls("DELETE", rig_module.CONFIG)
        everything = self.rig.ha.calls
        offs = [index for index, call in enumerate(everything) if call in self.rig.turn_offs()]
        removal = next(index for index, call in enumerate(everything) if call is deleted)
        self.assertTrue(offs and offs[0] < removal, "the heater is switched off before its automation goes")


if __name__ == "__main__":
    unittest.main()
