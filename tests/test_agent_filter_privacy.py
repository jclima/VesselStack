#!/usr/bin/env python3
"""Written-out escapes, at the last filter before a hosted model.  All values are made up."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "boat-chat", ROOT / "tests"):
    sys.path.insert(0, str(folder))

import app  # noqa: E402
import test_agent_registration as registration  # noqa: E402

# A name and a position as JSON writes them, saved as ordinary text in a note or an old chat turn.
ACCENTED = "\u00c9toile Fictive"
ESCAPED = "The radio of \\u00c9toile Fictive is at 12\\u00b020.7' N, 45\\u00b040.7' W"
NESTED = ESCAPED.replace("\\u", "\\\\u")


def scrub(text):
    return app._agent_scrub(text, app._agent_seed(), False, [])


class FilterTests(registration.Registered):
    def test_written_out_escapes_are_read_before_filtering(self):
        with registration.sources(load_boat_facts=lambda: {"vessel": {"name": ACCENTED}}):
            for text in (ESCAPED, NESTED):
                clean = scrub(text)
                for secret in ("toile", "Fictive", "20.7", "40.7"):
                    self.assertNotIn(secret, clean)
            self.assertEqual("C:\\users and \\u0001", scrub("C:\\users and \\u0001"))


if __name__ == "__main__":
    unittest.main()
