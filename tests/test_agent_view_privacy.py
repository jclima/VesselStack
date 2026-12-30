#!/usr/bin/env python3
"""Private values hidden by written-out escapes or invisible characters.  All values are made up."""
from __future__ import annotations

import json
import random
import re
import time
import unicodedata
import unittest

from test_agent_filter_privacy import ACCENTED, LAN, MAC, TEN, ip, registration, app, scrub

CALL, MMSI = "ZZ9XYZ", "999000111"
POSITION = "12\u00b020.7' N, 45\u00b040.7' W"
# Written out, as JSON saved inside a note has them, and the real characters.
HIDERS = ["\\n", "\\r", "\\t", "\\b", "\\f", "\\u000a", "\\u200b", "\\\\n", "\\\\\\\\t", "\\u005cn", "\\udb40\\udc01",
          "\\u005cu200b", "\u200b", "\u00ad", "\u2060", "\ufeff", "\U000e0001", "\x00", "\\u00a0", "\\u2028"]
VALUES = {"name": ACCENTED, "call sign": CALL, "MMSI": MMSI, "position": POSITION, "MAC": MAC, "IP": LAN}
# What must not be readable afterwards, however it was dressed.
SECRETS = {"name": ["etoile", "fictive"], "call sign": ["zz9xyz"], "MMSI": [MMSI],
           "position": ["20.7", "40.7"], "MAC": [MAC.replace(":", "")], "IP": [ip(192, 168)]}
BOAT = {"vessel": {"name": ACCENTED, "callsign": CALL, "mmsi": MMSI}}
# Names that start like a written-out break or escape, and decimal positions written both ways.
OTHERS = ["Nimbus Quill", "Tamarind Vex", "Bristle Oak", "Fathom Reed", "Umbra Skiff"]
for name in OTHERS:
    VALUES[name], SECRETS[name] = name, [name.replace(" ", "").casefold()]
for kind, value in (("dot position", "48.12345, -123.45678"), ("comma position", "48,12345 / -123,45678")):
    VALUES[kind], SECRETS[kind] = value, [value[3:8], value[-5:]]
TARGETS = {"targets": [{"name": name, "mmsi": "987654321"} for name in OTHERS]}


def boat(**overrides):
    overrides.setdefault("current_ais_context", lambda limit=20: json.loads(json.dumps(TARGETS)))
    return registration.sources(load_boat_facts=lambda: json.loads(json.dumps(BOAT)), **overrides)


def plain(text: str) -> str:
    """What a reader makes of a text: every escape decoded, hidden characters and spaces gone, no accents."""
    for _ in range(6):
        text = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)
    text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    text = re.sub(r"\\+[nrtbf]", "", text)
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if unicodedata.category(c)[0] not in "MCZ").casefold()


class ViewTests(registration.Registered):
    def assert_gone(self, kind, hidden, clean):
        seen = plain(clean)
        seen = seen.replace(":", "") if kind == "MAC" else seen
        for secret in SECRETS[kind]:
            # Not even most of it: no five characters in a row.
            for part in [secret] + [secret[i:i + 5] for i in range(len(secret) - 4)]:
                self.assertNotIn(part, seen, f"{kind}: {hidden!r} -> {clean!r}")

    def test_hidden_before_inside_and_both(self):
        with boat():
            for kind, value in VALUES.items():
                for hider in HIDERS:
                    middle = 3 if kind in ("name", *OTHERS) else len(value) // 2
                    split = value[:middle] + hider + value[middle:]
                    for text in ("line" + hider + value, "see " + split, "line" + hider + split,
                                 "line" + hider + split + hider + "x"):
                        self.assert_gone(kind, text, scrub(text))

    def test_escaped_letters_nfd_and_folds(self):
        with boat():
            for name in ("\\u00c9toile Fictive", "\\\\u00c9toile Fictive", "\\u005cu00c9toile Fictive",
                         "\\u005c\\u0075\\u0030\\u0030\\u0063\\u0039toile Fictive", "E\\u0301toile Fictive",
                         unicodedata.normalize("NFD", ACCENTED), "E\u200b\u0301toile Fictive", ACCENTED.upper()):
                clean = scrub("radio of " + name + " is on")
                self.assert_gone("name", name, clean)
                self.assertTrue(clean.startswith("radio of ") and clean.endswith(" is on"), clean)

    def test_length_changing_folds_map_back_to_the_right_span(self):
        for name, written in (("Stra\u00dfe Zwei", "STRASSE ZWEI"), ("Strasse Zwei", "Stra\u00dfe Zwei"),
                              ("Fig Finch", "\ufb01g \ufb01nch"), ("Iris Island", "\u0130ris \u0130sland"),
                              ("Nordic Tern", "Nor\u00addic Tern")):
            with registration.sources(load_boat_facts=lambda: {"vessel": {"name": name}}):
                self.assertEqual("\u00df \ufb01 [withheld] \u0130 \ufb01", scrub(f"\u00df \ufb01 {written} \u0130 \ufb01"))

    def test_a_path_that_reads_like_an_escape(self):
        for name in ("Nordic", "Rowan", "Tern", "Bramble", "Fictive", "Umber"):
            with registration.sources(load_boat_facts=lambda: {"vessel": {"name": name}}):
                for letter_kept in ("C:\\" + name.lower() + "\\x", "a\\\\" + name):
                    self.assertNotIn(name.lower(), scrub(letter_kept).lower(), letter_kept)

    def test_only_the_private_part_is_replaced(self):
        with boat():
            self.assertEqual("C:\\new\\temp [withheld] \\d+\\n", scrub("C:\\new\\temp Eto\u200bile Fictive \\d+\\n"))
            self.assertEqual("mmsi [withheld] in C:\\new", scrub("mmsi 999\\u200b000111 in C:\\new"))
            self.assertEqual('{"a":"\\n[address withheld]\\n"}', scrub('{"a":"\\n' + LAN + '\\n"}'))

    def test_text_without_private_content_keeps_every_byte(self):
        pieces = ["C:\\new\\temp\\release", "\\\\server\\share\\notes.txt", '{"a":"x\\ny","b":[1,2]}', "\\d+\\s*\\w{3}\\b",
                  "printf(\"%d\\n\", n);", "caf\u00e9", "e\u0301 decomposed", "\u212b and \ufb01ne \u00bd \u00b2 \u2033",
                  "\U0001f468\u200d\U0001f469\u200d\U0001f467", "so\u00adft", "\u200e(rtl)\u200f", "\\u00e9\\u200b\\ud83d\\ude00",
                  "PGN 127488", "2026-12-23T11:59:00Z", "25.8 V", "1,250 W", "engine hours 812.4", "line one\nline two",
                  "col\tcol", "crlf\r\n", "\u00a0spaced\u202f", "version 2.14.3.1", "lone \\ud800 half", "\x01\x02",
                  "\ue0000\ue001", "\x1b[31mred\x1b[0m", "\\", "\\\\", "\\u12", "boat name", "\u0130stanbul", "STRASSE"]
        rng = random.Random(30)
        with boat():
            seed = app._agent_seed()
            for text in pieces:
                self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))
            for _ in range(1500):
                text = rng.choice([" ", "; ", " | ", "\\n", "\\t", "\r\n", "\n"]).join(rng.choice(pieces) for _ in range(rng.randint(1, 5)))
                self.assertEqual(text, app._agent_strict_text(app._agent_scrub_text(text, seed, False)), repr(text))

    def test_random_wrappings_never_survive(self):
        def written(char):
            units = char.encode("utf-16-be")
            return "".join("\\" * rng.choice((1, 2, 4)) + "u%04x" % int.from_bytes(units[i:i + 2], "big")
                           for i in range(0, len(units), 2))

        rng = random.Random(8791)
        dressed = {kind: VALUES[kind] for kind in VALUES}
        with boat():
            seed = app._agent_seed()
            started = time.monotonic()
            for turn in range(3000):
                kind = rng.choice(list(dressed))
                chars = [written(c) if rng.random() < 0.15 else c for c in dressed[kind]]
                if kind == "name" and rng.random() < 0.3:  # decomposed accents
                    chars = list(unicodedata.normalize("NFD", dressed[kind]))
                for _ in range(rng.randint(0, 3)):
                    chars.insert(rng.randrange(1, len(chars)), rng.choice(HIDERS))
                lead = rng.choice(["", "x " + rng.choice(HIDERS), "word" + rng.choice(HIDERS), '{"k":"\\n'])
                tail = rng.choice(["", rng.choice(HIDERS) + "tail", ' and C:\\new', '\\n"}'])
                text = lead + "".join(chars) + tail
                self.assert_gone(kind, text, app._agent_scrub_text(text, seed, False))
            self.assertLess(time.monotonic() - started, 30)

    def test_hostile_text_stays_bounded(self):
        texts = ["\\" * 6000, "\\u005c" * 1000, "\\u005cu005c" * 600, "a\u200b" * 3000, "1\u200b" * 3000,
                 "\\n1" * 2000, "x\\n" * 2000, "e\u0301" * 3000, "\u0301" * 6000, "\u200b" * 6000, "\\t" * 3000,
                 "ab\\u200b12." * 600, "\\ud83d" * 1000, "12\\n.5 " * 850, "Eto\u200b" * 1500, "ZZ9\u00ad" * 1500,
                 "a:\u200b" * 2000, "version\u200b" * 750]
        with boat():
            seed = app._agent_seed()
            for text in texts:
                app._views.cache_clear()
                started = time.monotonic()
                app._agent_strict_text(app._agent_scrub_text(text[:6000], seed, False))
                self.assertLess(time.monotonic() - started, 2.0, repr(text[:20]))

    def test_every_tool_result_and_the_local_model(self):
        states = [{"entity_id": "sensor.depth", "state": "3", "attributes": {
            "friendly_name": "Depth of Eto\u200bile Fic\\ntive via 10.0\\u200b.0.5 MMSI 999\\t000111"}}]
        with boat(get_ha_all_states=lambda: states):
            hosted = json.dumps(self.run_tool("ha_entities"), ensure_ascii=False)
            for secret in ("etoile", "fictive", MMSI, TEN):
                self.assertNotIn(secret, plain(hosted))
            local = json.dumps(self.run_tool("ha_entities", provider="ollama"), ensure_ascii=False)
            self.assertIn("ile Fic\\\\ntive", local)

    def test_a_vessel_hidden_in_one_turn_takes_the_paired_turn(self):
        targets = {"targets": [{"name": "Example Heron", "mmsi": "987654321"}]}
        for hidden in ("Exam\\u200bple Heron", "seen\\nExample\\tHeron", "Ex\u00adample He\u200bron", "ves\\u200bsel"):
            with registration.sources(current_ais_context=lambda limit=20: targets):
                seed = app._agent_seed()
                self.assertTrue(app._agent_talks_of_vessels("Where is " + hidden + "?", seed), hidden)
                turns = [{"role": "user", "content": "Where is " + hidden + "?"},
                         {"role": "assistant", "content": "It is the blue one, heading for the inlet."},
                         {"role": "user", "content": "And the battery?"}]
                out = app._agent_hide_vessels({"conversation": turns}, seed)["conversation"]
                self.assertEqual([app._AGENT_VESSEL_PLACEHOLDER] * 2, [turn["content"] for turn in out[:2]])
                self.assertEqual("And the battery?", out[2]["content"])
                self.assertEqual("9 [withheld] 9", scrub("9 987\u200b654321 9"))


class WattsTests(registration.Registered):
    def test_power_stays_power_and_a_hidden_character_does_not_make_a_longitude_one(self):
        with boat():
            seed = app._agent_seed()
            for text in ("Solar\\n1,250 W", "Solar\u200b1,250 W", "a\\t1,2\u200b50 W and \ue0000\ue001"):
                self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))
            # "12<hidden>2,345 W" is read as 122,345 W, as without the character, not as 12 and then 2,345 W.
            text = "at 37,123 N 12\u200b2,345 W"
            clean = app._agent_scrub_text(text, seed, False)
            self.assertEqual(app._agent_scrub_text(plain_text(text), seed, False), plain_text(clean))
            held: list[str] = []
            app._agent_shield_watts(text, seed, held)
            self.assertEqual(["12\u200b2,345 W"], held)
        data = app._agent_cloud_filter("x", {"data": {"note": "Solar\\n1,250 W"}}, False)["data"]
        self.assertEqual("Solar\\n1,250 W", data["note"])


def plain_text(text: str) -> str:
    return text.replace("\u200b", "")


class MinimizedTests(unittest.TestCase):
    def test_the_first_hosted_filter_reads_the_same_way(self):
        for text in ("12\\u00b020.7' N, 45\\u00b040.7' W", "12\u200b.3456, -45.6789", "lat\\n12.3456"):
            clean = app.minimized_context("x", {"note": "at " + text})["note"]
            self.assertNotIn("3456", clean)
            self.assertNotIn("20.7", clean)


if __name__ == "__main__":
    unittest.main()
