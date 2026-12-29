"""Run the write service on a computer without SO_PEERCRED: every peer is taken to be the given UID.

For tests only.  The service's own entry point, server.py, has no such option.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent-write"))
import aw_guard  # noqa: E402
import aw_server  # noqa: E402

if os.environ.get("TEST_KILL_GUARD"):
    def _die(self):
        raise SystemExit("a fictional failure nothing handles")
    aw_guard.Guard.tick = _die

sys.exit(aw_server.run(os.environ, peer_uid=lambda _connection: int(sys.argv[1])))
