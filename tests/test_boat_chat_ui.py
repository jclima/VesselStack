#!/usr/bin/env python3
"""Run the Boat Chat page checks in tests/test_boat_chat_ui.cjs."""

from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is unavailable")
class BoatChatPageTests(unittest.TestCase):
    def test_page_behaviour(self) -> None:
        script = Path(__file__).with_name("test_boat_chat_ui.cjs")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=120)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
