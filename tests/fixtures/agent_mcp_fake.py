"""A fake Boat Chat tools socket for the local MCP tests.  All data is fictional."""
from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import threading
import time

TOOLS = [
    {"name": "boat_overview", "description": "Fictional readings from the boat.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}, "read_only": True},
    {"name": "propose_automation", "description": "Propose one automation for the owner to approve.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}}, "read_only": False},
]
ENVELOPE = {"ok": True, "summary": "Fictional house battery 12.8 V.", "data": {"volts": 12.8},
            "readings": [{"label": "House battery", "value": 12.8, "time": "2026-01-01T12:00:00Z"}],
            "withheld": [], "untrusted": []}


class FakeBoatChat:
    """Answers like Boat Chat's socket.  `reply(request) -> bytes | None` overrides; None closes silently."""

    def __init__(self, reply=None):
        self.dir = tempfile.mkdtemp(prefix="mcpf", dir="/tmp")  # AF_UNIX paths are limited to about 104 bytes
        self.path = os.path.join(self.dir, "tools.sock")
        self.requests = []
        self.reply = reply or self.answer
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.path)
        self.listener.listen(32)
        self.listener.settimeout(0.05)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @staticmethod
    def answer(request):
        result = {"health": {"mode": "propose", "propose": True, "tools": len(TOOLS)},
                  "describe": {"instructions": "Fictional boat rules.", "tools": TOOLS},
                  "call": ENVELOPE}[request["op"]]
        if request["op"] == "call" and request["args"]["name"] not in [t["name"] for t in TOOLS]:
            result = {"ok": False, "summary": "That lookup does not exist."}
        return json.dumps({"ok": True, "result": result}).encode() + b"\n"

    def calls(self, op="call"):
        return [r for r in self.requests if r["op"] == op]

    def _serve(self):
        while not self.stopped.is_set():
            try:
                connection = self.listener.accept()[0]
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def _handle(self, connection):
        with connection:
            connection.settimeout(5)
            data = bytearray()
            try:
                while b"\n" not in data:
                    piece = connection.recv(65536)
                    if not piece:
                        return
                    data += piece
                request = json.loads(data[:data.index(b"\n")])
                self.requests.append(request)
                answer = self.reply(request)
                if answer is not None:
                    connection.sendall(answer)
            except OSError:
                return

    def close(self):
        self.stopped.set()
        self.listener.close()
        self.thread.join(2)
        shutil.rmtree(self.dir, ignore_errors=True)


def slow(seconds):
    def reply(request):
        time.sleep(seconds)
        return None
    return reply
