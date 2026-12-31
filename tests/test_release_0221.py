#!/usr/bin/env python3
"""Hyphenated pairs, emoji copies, wrapped values, NMEA halves, dates in file names and ordinary letters.

Each on every hosted path and through the real request builder with HTTP stubbed.  All data is made up.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_agent_filter_privacy import answer_only, app, registration

BOAT = "Example Aria"
MMSI = "999000111"
CALL = "ZZ9XYZ"
FACTS = {"vessel": {"name": BOAT, "mmsi": MMSI, "callsign": CALL}}
VERSION = ".".join("8" * 4)
LOCAL = "_".join(("192", "168", "1", "7"))
WORD = "with" "held"  # keeps the markers below short to write

# (text, what must not be left in it)
GONE = [
    ("38-30.5N, 75-12.5W", ("38-30", "75-12")),
    ("38-30.5N 75-12.5W", ("38-30", "75-12")),
    ("38-30-15N 75-12-30W", ("38-30", "75-12")),
    ("N38-30.5 W75-12.5", ("38-30", "75-12")),
    ("75-12.5W 38-30.5N", ("38-30", "75-12")),
    ("W75-12.5, N38-30.5", ("38-30", "75-12")),
    ("38-30N 5-12W", ("38-30", "5-12")),
    ("38-30.5 N / 175-12.5 W", ("38-30", "175-12")),
    ("fix 75-12.5W logged", ("75-12",)),
    ("fix 75-12-30 W logged", ("75-12",)),
    ("fix W75-12 logged", ("75-12",)),
    ("fix W 75-12.5 logged", ("75-12",)),
    ("38-30.5N, 75-12.5", ("38-30", "75-12")),
    ("75-12.5, 38-30.5N", ("38-30", "75-12")),
    ("3830.5N/7512.5W", ("3830", "7512")),
    ("7512.5W; 3830.5N", ("3830", "7512")),
    ("4807.407n", ("4807",)),
    ("12327.141e", ("12327",)),
    ("7527.141,w", ("7527",)),
    ("fix N4807.407 logged", ("4807",)),
    ("server 1\ufe0f\u20e3 " + LOCAL.replace("_", "."), (LOCAL.replace("_", "."),)),
    ("call ZZ9\ufe0f\u20e3XYZ now", ("XYZ",)),
    ("ask Example Ar\u2139\ufe0f\ufe0fa today", ("Example",)),
    ("cam-1234-" + "-".join(("10", "0", "0", "5")), ("-".join(("10", "0", "0", "5")),)),
    ("cam-2024-" + "-".join(("10", "0", "0", "5")), ("-".join(("10", "0", "0", "5")),)),
    ("cam_" + LOCAL, (LOCAL,)),
]
SAME = [
    "range 10-12 W", "10-12.5 W today", "wind W 10-15 kn", "N 12-15 kts by evening", "every 3-5 s, 10-15 W",
    "Solar 1234.56 W", "1025.50 s", "boat's 2 batteries",
    "backup-2024-10-12-13-45.log", "img_2025_10_31_23_59.jpg",
    "\u26a0\ufe0f Solar 1,200 W", "\u2600\ufe0f version " + VERSION, "\u2139\ufe0f Load is 1,200 W \U0001f468\u200d\U0001f527",
    "1\ufe0f\u20e3 Charge the battery. \u26f5\ufe0f Check the sails.",
    # German, French, Nordic and Spanish, with readings, versions and dates.
    "Die Stra\u00dfe am K\u00fchlwasser: Solar 1,200 W, Version " + VERSION + " vom 12.03.2025.",
    "Gro\u00dfe Wartung f\u00e4llig am 2025-03-12, Batterie 12,6 V, 3.500 Stunden.",
    "Le c\u0153ur du syst\u00e8me : version " + VERSION + ", \u00e9olienne 1,200 W le 12/03/2025.",
    "V\u00e6ret p\u00e5 sj\u00f8en: 12,5 m/s, solcelle 1,200 W, version " + VERSION + ", d. 12.03.2025.",
    "El ni\u00f1o revis\u00f3 la bater\u00eda: 12,6 V, 1,200 W, versi\u00f3n " + VERSION + ", el 12/03/2025.",
    "\ufb01ne: version " + VERSION,
    "\ufb02ow 1,200 W on 2025-03-12",
]
# Wrapped values beside a line that is withheld for its own sake: (instructions, lines that stay, what goes).
WRAPPED = [
    ("Keep.\nAlpha.\nMoor Example\nAria here ZZ9\u200bXYZ.\nOmega.\nLast.", ("Keep.", "Alpha.", "Omega.", "Last."),
     ("Aria", "XYZ")),
    ("Keep.\nAlpha.\nZZ9\u200bXYZ and Example\nAria here.\nOmega.\nLast.", ("Keep.", "Alpha.", "Omega.", "Last."),
     ("Aria", "XYZ")),
    ("Keep.\nAlpha.\nZZ9\u200bXYZ 48.12345,\n-123.45678\nOmega.\nLast.", ("Keep.", "Alpha.", "Omega.", "Last."),
     ("XYZ", "48.12", "123.45")),
    ("Keep.\nAlpha.\nZZ9\u200bXYZ and Ex\u200bample\nAr\u200bia here.\nOmega.\nLast.",
     ("Keep.", "Alpha.", "Omega.", "Last."), ("Aria", "XYZ")),
]


class ReleaseTests(answer_only.Base):
    def setUp(self):
        super().setUp()
        app._agent_seed_forget()
        self.addCleanup(app._agent_seed_forget)

    def seeded(self):
        self.boat(BOAT_NAME=BOAT, load_boat_facts=lambda: json.loads(json.dumps(FACTS)),
                  get_signalk_self=lambda: {"name": BOAT, "mmsi": MMSI},
                  current_ais_context=lambda limit=20: {"targets": []})
        return {**app._agent_seed(), "coordinates": set()}

    def paths(self, seed, text):
        scrubbed = {
            "text": app._agent_scrub_text(text, seed, False),
            "instructions": app._agent_scrub_text(text, seed, False, guard=app._agent_guard_lines),
            "document": app._hosted_doc_text(text, seed, False),
            "first filter": app.minimized_context("x", {"note": text})["note"],
            "tool result": app._agent_cloud_filter("x", {"data": {"note": text}}, False)["data"]["note"],
        }
        return scrubbed

    def request(self, text, provider="openai"):
        context = answer_only.context(conversation=[{"role": "user", "content": text}],
                                      local_docs=[{"path": "log.md", "title": "Log", "excerpt": text}])
        return self.ask(provider, json.loads(json.dumps(context)), message=text)

    def test_values_go_on_every_path(self):
        seed = self.seeded()
        for text, secrets in GONE:
            for path, clean in self.paths(seed, text).items():
                # The first filter takes positions only: no names and no network addresses.
                if path == "first filter" and text.startswith(("server", "cam", "call", "ask")):
                    continue
                with self.subTest(text=text, path=path):
                    for secret in secrets:
                        self.assertNotIn(secret, clean)

    def test_values_are_not_sent(self):
        self.seeded()
        for text, secrets in GONE:
            with self.subTest(text=text):
                sent = self.request(text)
                for secret in secrets:
                    if secret not in ("Example",):
                        self.assertNotIn(secret, sent)
                self.assertNotIn("Example Ar", sent)

    def test_ordinary_text_is_unchanged_and_sent(self):
        seed = self.seeded()
        for text in SAME:
            for path, clean in self.paths(seed, text).items():
                with self.subTest(text=text, path=path):
                    self.assertEqual(text, clean)
            with self.subTest(text=text, path="request"):
                self.assertIn(json.dumps(text, ensure_ascii=False)[1:-1], self.request(text))

    def test_names_in_the_spelt_out_copy_are_still_found(self):
        self.boat(BOAT_NAME="Strasse Kl\u00f6fifl", load_boat_facts=lambda: {"vessel": {"name": "Strasse Kl\u00f6fifl"}},
                  get_signalk_self=lambda: {}, current_ais_context=lambda limit=20: {"targets": []})
        seed = {**app._agent_seed(), "coordinates": set()}
        for text in ("Ask Stra\u00dfe Kl\u00f6\ufb01\ufb02 today, 1,200 W",):
            for path, clean in self.paths(seed, text).items():
                if path != "first filter":
                    with self.subTest(path=path):
                        self.assertNotIn("Kl\u00f6", clean)
            self.assertNotIn("Kl\u00f6", self.request(text))

    def test_emoji_leaves_short_names_and_messages_alone(self):
        self.boat(BOAT_NAME="Sol", load_boat_facts=lambda: {"vessel": {"name": "Sol"}},
                  get_signalk_self=lambda: {}, current_ais_context=lambda limit=20: {"targets": [
                      {"name": name, "mmsi": "999200001"} for name in ("ART", "ACE")]})  # public-tree: allow (made up)
        seed = {**app._agent_seed(), "coordinates": set()}
        for text in ("\u2600\ufe0f Solar is available, 1,200 W \u26f5\ufe0f",
                     "\U0001f468\u200d\U0001f527 Replace the start battery \u26a0\ufe0f"):
            self.assertEqual(text, app._agent_scrub_text(text, seed, False))
        for text in ("\u26f5\ufe0f Sol", "A\ufe0frt is near"):
            self.assertIn(WORD, app._agent_scrub_text(text, seed, False))

    def test_a_wrapped_value_beside_a_withheld_line(self):
        self.seeded()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        instructions = Path(folder.name) / "BOAT_CHAT_AGENT.md"
        patcher = mock.patch.object(app, "BOAT_CHAT_AGENT", instructions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(app._SYSTEM_PROMPT_CACHE.update, mtime=None, text="")
        for text, stay, secrets in WRAPPED:
            clean = app._agent_scrub_text(text, {**app._agent_seed(), "coordinates": set()}, False,
                                          guard=app._agent_guard_lines)
            instructions.write_text(text)
            app._SYSTEM_PROMPT_CACHE.update(mtime=None, text="")
            prompt = app.system_prompt({"_strict_system": True})
            for result in (clean, prompt):
                with self.subTest(text=text):
                    for line in stay:
                        self.assertIn(line, result)
                    for secret in secrets:
                        self.assertNotIn(secret, result)


if __name__ == "__main__":
    unittest.main()
