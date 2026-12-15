#!/usr/bin/env python3

from pathlib import Path
import shlex
import re
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "boat-chat" / "static" / "index.html"
APP = ROOT / "boat-chat" / "static" / "app.js"
INSTALL = ROOT / "install.sh"
STATEMENT = (
    "VesselStack is not certified navigation, collision-avoidance, engine-control, "
    "alarm, or life-safety equipment. Maintain independent marine instruments and "
    "alarms. Never depend on this software as the sole source of safety data."
)


class BoatChatInstallBrandingTests(unittest.TestCase):
    def test_installer_rebrands_page_without_rebranding_about_safety(self) -> None:
        lines = INSTALL.read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith('sed -i "s/VesselStack/$BOAT_NAME/g"'))
        command_lines = [lines[start].rstrip().removesuffix("\\")]
        while lines[start + len(command_lines) - 1].rstrip().endswith("\\"):
            command_lines.append(lines[start + len(command_lines)].rstrip().removesuffix("\\"))
        args = shlex.split(" ".join(command_lines))
        self.assertEqual(args[:3], ["sed", "-i", "s/VesselStack/$BOAT_NAME/g"])
        self.assertEqual(
            args[3:],
            [
                "$VESSELSTACK_ROOT/boat-chat/static/index.html",
                "$VESSELSTACK_ROOT/boat-chat/BOAT_CHAT_AGENT.md",
                "$VESSELSTACK_ROOT/boat-chat/telegram_bot.py",
            ],
        )
        self.assertNotIn("$VESSELSTACK_ROOT/boat-chat/static/app.js", args[3:])

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            copied = {"index.html": INDEX.read_text(), "app.js": APP.read_text()}
            for name, content in copied.items():
                (temp / name).write_text(content)
            # Apply the parsed installer expression to the copied installer target.
            match = re.fullmatch(r"s/(.*)/(.*)/g", args[2])
            self.assertIsNotNone(match)
            rendered = (temp / "index.html").read_text().replace(
                match.group(1), match.group(2).replace("$BOAT_NAME", "Sea Glass")
            )
            (temp / "index.html").write_text(rendered)

            html = (temp / "index.html").read_text()
            app = (temp / "app.js").read_text()
            self.assertIn("<title>Sea Glass Boat Chat</title>", html)
            self.assertNotIn(STATEMENT, html)
            self.assertNotIn("is not certified navigation", html)
            self.assertNotIn("Sea Glass is not certified", html)
            self.assertEqual(app.count(STATEMENT), 1)
            self.assertIn('const SAFETY_STATEMENT = "' + STATEMENT + '";', app)
            self.assertIn('id="about-dialog" aria-labelledby="about-title"', html)
            self.assertIn('id="about-title"', html)
            self.assertIn('id="about-safety"', html)
            self.assertIn("aboutTitle.textContent = \"About VesselStack\"", app)
            self.assertIn("aboutSafety.textContent = SAFETY_STATEMENT", app)
            self.assertIn("addMessage(\n    \"assistant\",", app)
            self.assertIn("SAFETY_STATEMENT\n  );", app)


if __name__ == "__main__":
    unittest.main()
