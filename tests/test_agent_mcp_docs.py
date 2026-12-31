"""The connected-apps pages say what the product does, and what has and has not been tried."""
from __future__ import annotations

import re
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-mcp"))
import mcp_http  # noqa: E402
sys.path.remove(str(ROOT / "agent-mcp"))


def page(name):
    """One line of text: quote marks of a note and line breaks removed."""
    return " ".join(re.sub(r"(?m)^> ?", "", (ROOT / name).read_text(encoding="utf-8")).split())


def section():
    text = (ROOT / "docs/BOAT_CHAT.md").read_text(encoding="utf-8")
    start = text.index("\n## Connect your own AI app")
    return " ".join(re.sub(r"(?m)^> ?", "", text[start:text.index("\n## ", start + 4)]).split())


class GuideTests(unittest.TestCase):
    def test_the_problem_table(self):
        guide = section()
        for words in (mcp_http.TOO_MANY, mcp_http.TOO_MANY_A_DAY % 600,
                      "Environment variable VESSELSTACK_MCP_TOKEN ... is not set",
                      "The boat's clock looks wrong.", "Choose **Remove all apps**, then add each app again"):
            self.assertIn(words, guide)

    def test_finishing_a_turn_off_and_moving_the_boat(self):
        guide = section()
        part = guide[guide.index("**If the address cannot be confirmed gone,**"):]
        self.assertLess(part.index("sudo tailscale up"), part.index("sudo tailscale serve --https=8791 off"))
        for words in ("fails offline", "sudo apt-get purge tailscale", "another Tailscale account"):
            self.assertIn(words, guide)

    def test_the_key_and_the_commands_an_app_runs(self):
        self.assertIn("Commands the AI app runs can probably read the key", section())

    def test_what_has_been_tried_is_said_the_same_way(self):
        for name in ("docs/BOAT_CHAT.md", "docs/MCP-FIELD-CHECK.md", "CHANGELOG.md", "README.md",
                     "docs/superpowers/specs/2026-12-23-boat-chat-ai-agents-design.md"):
            with self.subTest(name=name):
                text = page(name)
                for words in ("Claude Code 2.1.358 and Codex CLI 0.172.0 connected", "on a development Mac",
                              "with a stand-in for Boat Chat and made-up data", "listed the tools",
                              "Neither has asked for a reading", "real Pi", "real tailnet", "real heater"):
                    self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
