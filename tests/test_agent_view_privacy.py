#!/usr/bin/env python3
"""Private values hidden by written-out escapes or invisible characters.  All values are made up."""
from __future__ import annotations

import json
import random
import re
import time
import unicodedata
import unittest
from unittest import mock

from test_agent_filter_privacy import ACCENTED, LAN, MAC, TEN, ip, registration, app, scrub

CALL, MMSI = "ZZ9XYZ", "999000111"
POSITION = "12\u00b020.7' N, 45\u00b040.7' W"
# Written out, as JSON saved inside a note has them, and the real characters.
HIDERS = ["\\n", "\\r", "\\t", "\\b", "\\f", "\\u000a", "\\u200b", "\\\\n", "\\\\\\\\t", "\\u005cn", "\\udb40\\udc01",
          "\\u005cu200b", "\u200b", "\u00ad", "\u2060", "\ufeff", "\U000e0001", "\x00", "\\u00a0", "\\u2028",
          "\u034f", "\ufe00", "\ufe0f", "\U000e0100", "\U000e01ef", "\u180b", "\u180f", "\u17b4", "\u17b5", "\u115f", "\u3164",
          "\uffa0", "\u2028", "\\x0a", "\\x00", "&#8203;", "&#x200B;", "&shy;", "%E2%80%8B", "%0A"]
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
                # An escape or an unseen character takes the whole string; an accent that composes does not.
                hidden = "\\" in name or "\u200b" in name
                self.assertEqual("[withheld]" if hidden else "radio of [withheld] is on", clean, name)

    def test_length_changing_folds_map_back_to_the_right_span(self):
        for name, written in (("Stra\u00dfe Zwei", "STRASSE ZWEI"), ("Strasse Zwei", "Stra\u00dfe Zwei"),
                              ("Fig Finch", "\ufb01g \ufb01nch"), ("Iris Island", "\u0130ris \u0130sland"),
                              ("Nordic Tern", "Nor\u00addic Tern")):
            with registration.sources(load_boat_facts=lambda: {"vessel": {"name": name}}):
                # A ligature, a sharp s the name does not have, or a hidden character takes the whole string.
                whole = any(char in written for char in ("\u00ad", "\ufb01")) or "\u00df" in written
                expected = "[withheld]" if whole else "\u00df \ufb01 [withheld] \u0130 \ufb01"
                self.assertEqual(expected, scrub(f"\u00df \ufb01 {written} \u0130 \ufb01"))

    def test_a_path_that_reads_like_an_escape(self):
        for name in ("Nordic", "Rowan", "Tern", "Bramble", "Fictive", "Umber"):
            with registration.sources(load_boat_facts=lambda: {"vessel": {"name": name}}):
                for letter_kept in ("C:\\" + name.lower() + "\\x", "a\\\\" + name):
                    self.assertNotIn(name.lower(), scrub(letter_kept).lower(), letter_kept)

    def test_a_hidden_value_withholds_the_whole_string(self):
        with boat():
            self.assertEqual("[withheld]", scrub("a\nC:\\new\\temp Eto\u200bile Fictive \\d+\nC:\\new"))
            self.assertEqual("[withheld]", scrub("mmsi 999\\u200b000111 in C:\\new\r\nb"))
            # An address step 1 can see whole is replaced where it stands.
            self.assertNotIn("192.168", scrub('{"a":"\\n' + LAN + '\\n"}'))
            # Half a value may not be left beside what step 1 replaced.
            for text in ("48.12345, -123.4\u200b5678", "at 48.12345, -123.4\\u200b5678 now"):
                self.assertEqual("[withheld]", scrub(text), repr(text))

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
                clean = app._agent_strict_text(app._agent_scrub_text(text, seed, False))
                # A power reading or a version number is let through only where nothing is hidden.
                allowed = [text]
                if "1,250 W" in text:  # where something is hidden, only the reading goes
                    # A text that loses a span is also returned in composed (NFC) form.
                    allowed.append(unicodedata.normalize("NFC", text.replace("1,250 W", "[location withheld]")))
                # After a written-out break the number is glued to a letter until decoded, so the whole text goes.
                if "\\n1,250 W" in text or "\\t1,250 W" in text or "version 2.14.3.1" in text:
                    allowed.append("[withheld]")
                self.assertIn(clean, allowed, repr(text))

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
                lead = rng.choice(["", "x " + rng.choice(HIDERS), "word" + rng.choice(HIDERS), '{"k":"\\n',
                                   "end." + rng.choice(HIDERS), "key_" + rng.choice(HIDERS), "at:" + rng.choice(HIDERS)])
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
                started = time.monotonic()
                app._agent_strict_text(app._agent_scrub_text(text[:6000], seed, False))
                self.assertLess(time.monotonic() - started, 2.0, repr(text[:20]))

    def test_very_long_hostile_text_is_bounded(self):
        with boat():
            seed = app._agent_seed()
            for unit in ("\\", "a.", "1", "a\u200b", "1\u200b", "Eto\u200b", "\\n1", "12\\n.5 ", "&#1", "%C3", "48.1,"):
                text = (unit * 100000)[:100000]
                started = time.monotonic()
                app._agent_strict_text(app._agent_scrub_text(text, seed, False))
                self.assertLess(time.monotonic() - started, 30, repr(unit))

    def test_owner_instructions_with_a_hidden_value_leave_the_fixed_rules(self):
        context = {"_strict_system": True, "_share_identity": False}
        with boat():
            app._SYSTEM_PROMPT_CACHE.update(mtime=None, text="")
            with mock.patch.object(app, "load_system_prompt", lambda: "Call the boat Eto\u200bile Fictive."):
                text = app.system_prompt(context)
            app._SYSTEM_PROMPT_CACHE.update(mtime=None, text="")
        self.assertTrue(text.startswith("[withheld]"), text[:80])
        self.assertIn("Presentation defaults", text)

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
                self.assertEqual("[withheld]", scrub("9 987\u200b654321 9"))

class HiddenLineTests(registration.Registered):
    """Decisions 33 and 34: a line that hides something is withheld whole when either reading shows a value."""

    def test_a_hidden_character_never_makes_a_known_longitude_read_as_power(self):
        note = {"latitude": 37.5, "longitude": -12.345}
        with boat(get_signalk_self=lambda: {"navigation": {"position": {"value": note}}}):
            seed = app._agent_seed()
            self.assertTrue(app.matches_known_coordinate("12,345", seed["coordinates"]), seed["coordinates"])
            for text in ("7\u00a012,345 W", "7\\u000a12,345 W", "7\u202812,345 W"):
                self.assertNotIn("345", app._agent_scrub_text(text, seed, False), repr(text))
            for text in ("7 9,345 W", "1,200 W"):
                self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))
            # 0.22.0 kept power with an ordinary space only.  The reading joined to a withheld one goes with it.
            self.assertEqual("wind [location withheld] and [location withheld] of solar",
                             app._agent_scrub_text("wind 1,200 W and 1,150\u202fW of solar", seed, False))

    def test_other_ways_of_writing_a_character(self):
        with boat():
            for text in ("Fictive is \\xc9toile Fictive", "&Eacute;toile Fictive", "&#201;toile&#32;Fictive",
                         "&amp;#xC9;toile Fictive", "%C3%89toile%20Fictive", "\\xc3\\x89toile Fictive",
                         "12&deg;20.7' N, 45&deg;40.7' W", "12%C2%B020.7' N%2C 45%C2%B040.7' W",
                         "geo:48.12345%2C-123.45678", "10%2E0%2E0%2E5"):
                clean = scrub("see " + text + " now")
                self.assertIn(clean, ("[withheld]", "[location withheld]", "[address withheld]"), text)

    def test_patterns_cross_a_real_line_break_and_short_columns_stay(self):
        with boat():
            for text in ("48.12345,\n-123.45678", "lat\n48.12345", "12\u00b0\n20.7' N, 45\u00b040.7' W"):
                clean = scrub("first\n" + text + "\nlast")
                for secret in ("123.456", "48.123", "20.7"):
                    self.assertNotIn(secret, clean, repr(text))
                self.assertTrue(clean.startswith("first\n") and clean.endswith("\nlast"), repr(clean))
            column = "1.1\n1.2\n1.3\n1.4\n1.5"
            self.assertEqual(column, scrub(column))

    def test_a_known_value_split_by_one_line_break_or_tab_is_withheld(self):
        note = {"latitude": 48.12345, "longitude": -123.45678}  # public-tree: allow (made up)
        targets = {"targets": [{"name": "Nordic Tern", "mmsi": "999000222"}]}  # public-tree: allow (fictional)
        with boat(get_signalk_self=lambda: {"mmsi": MMSI, "navigation": {"position": {"value": note}}},
                  current_ais_context=lambda limit=20: targets):
            app._agent_seed_forget()
            seed = app._agent_seed()
            for text, secret in (("Eto\nile Fictive", "ile Fic"), ("\u00c9toile Fic\ttive", "toile"),
                                 ("Nor\r\ndic Tern", "dic Tern"), ("Nordic Te\nrn", "Nordic"),
                                 ("999000\t111", "999000"), ("999000 \n111", "999000"), ("999000\n222", "999000"),
                                 ("ZZ9\nXYZ", "XYZ"), ("48.12\n345, -123.45678", "123.456"),
                                 ("48.12\n345", "345"), ("-123.45\t678", "678"), ("-12\n3.45678", "3.45678"),
                                 ("48.\n12", "12")):
                clean = app._agent_scrub_text("first\n" + text + "\nlast", seed, False)
                self.assertNotIn(secret, clean, repr(text))
                self.assertTrue(clean.startswith("first\n") and clean.endswith("\nlast"), repr(clean))
            for text in ("1\n2\n3\n4\n5", "12.5\n13.0\n13.6", "48\n12\n345", "47.1\n2.5\n99",
                         "999\n888\n777", "99.1\t46.678\t912"):
                self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))
                self.assertEqual(text, app.redact_coordinates(text, seed["coordinates"]), repr(text))
            for text, secret in (("call 999000\n111 now", "999000"), ("ZZ9\tXYZ", "XYZ"), ("48.12\n345", "345")):
                context = {"note": text, "position": note,
                           "boat_facts": {"vessel": {"mmsi": MMSI, "callsign": CALL}}}
                self.assertNotIn(secret, app.minimized_context("x", context)["note"], repr(text))

    def test_an_address_split_after_a_separator_is_withheld_and_columns_stay(self):
        a, b, c, d = TEN.split(".")
        mac = MAC.split(":")
        with boat():
            for text in (f"{a}.{b}.\n{c}.{d}", f"{a}.\r\n{b}.{c}.{d}", f"{a}.{b}.{c}\t.{d}", f"{a}.{b}.{c}.\t{d}",
                         ":".join(mac[:3]) + ":\n" + ":".join(mac[3:]), "-".join(mac[:5]) + "-\r\n" + mac[5],
                         "aabb.\ncc11.eeff", f"step 3.\n{TEN}", f"step 3.\n{a}.{b}.\n{c}.{d}"):
                clean = scrub("first\n" + text + "\nlast")
                self.assertIn("[address withheld]", clean, repr(text))
                for secret in (f"{c}.{d}", mac[5], "eeff"):
                    self.assertNotIn(secret, clean, repr(text))
                self.assertTrue(clean.startswith("first\n") and clean.endswith("\nlast"), repr(clean))
            for text in ("1.\n2.\n3.\n4.", "1\n2\n3\n4", "1.5\n2.5\n3.5\n4.5", "aa:\nbb"):
                self.assertEqual(text, scrub(text), repr(text))

    def test_no_exemption_applies_to_a_copy(self):
        public = ".".join(["8"] * 4)
        with boat():
            for text in ("version " + public, "1,200 W"):
                self.assertEqual(text, scrub(text), repr(text))
            self.assertEqual("[withheld]", scrub("version " + public + " caf\u00e9\u200b"))
            # Beside a hidden character a reading is read again as a position: it goes, the rest stays.
            self.assertEqual("[location withheld] caf\u00e9\u200b", scrub("1,200 W caf\u00e9\u200b"))
            # Without the hidden character the word before would read "env", and only "version" may exempt.
            self.assertEqual("[withheld]", scrub("en\u200bv " + public))
            # A removed character can glue a word to the end of a tailnet name.
            for text in ("host.example-net.ts.net\u200bnow", "host.example-net.ts\u200b.netnow"):
                self.assertNotIn("example-net", scrub(text), repr(text))

    def test_folded_spellings_of_every_seeded_name(self):
        targets = {"targets": [{"name": "Gro\u00dfe Fl\u00fcgge", "mmsi": "999000222"}]}  # public-tree: allow (fictional)
        states = [{"entity_id": "zone.home", "state": "0",
                   "attributes": {"friendly_name": "Wei\u00dfhafen"}}]
        facts = {"vessel": {"name": "Stra\u00dfe \ufb01nch", "home_port": "Gie\u00dfport"}}
        with registration.sources(load_boat_facts=lambda: facts, current_ais_context=lambda limit=20: targets,
                                  get_ha_all_states=lambda: states):
            app._agent_seed_forget()
            seed = app._agent_seed()
            for text in ("STRASSE FINCH", "Grosse Flugge", "GROSSE FL\u00dcGGE", "Weisshafen", "Giessport"):
                self.assertEqual("at [withheld] now", app._agent_scrub_text(f"at {text} now", seed, False), text)

    def test_ordinary_files_keep_every_byte(self):
        with boat():
            seed = app._agent_seed()
            for text in ("C:\\new", "C:\\new\\temp\\x41", r"^(\d{1,3}\.){3}\d{1,3}$\s*[\x00-\x1f]+",
                         '{"a":"x\\ny","url":"https://example.test/a%20b","n":[1, 2, 3],"u":"\\u00b0C &amp; &deg;"}',
                         "50% of 100%AA &nosuchthing; R&D", "1\u202f200\u00a0W", "5\u00a0\u00b0C\u2009kn"):
                self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))

    def test_a_known_mmsi_is_found_inside_an_overlapping_run_of_digits(self):
        with boat():
            seed = app._agent_seed()
            for text in ("999 000 999 000 111", "9 999000111", "999000111 000111"):
                self.assertNotIn("999000111", plain(app._agent_scrub_text(text, seed, False)), text)

    def test_no_limit_lets_a_value_through(self):
        with boat():
            for value, secret in ((ACCENTED, "toile"), (TEN, TEN), ("48.12345, -123.45678", "123.456")):
                for text in ("\u200b" * 5000 + " " + value, "a\u200b" * 5000 + " " + value[:4] + "\u200b" + value[4:],
                             "\\u005c" + "u005c" * 40 + " " + value):
                    started = time.monotonic()
                    clean = scrub(text)
                    self.assertNotIn(secret, plain(clean), repr(value))
                    self.assertLess(time.monotonic() - started, 5.0)

    def test_long_hostile_text_is_quick(self):
        with boat():
            seed = app._agent_seed()
            for text in ("a\u200b" * 10000, "1.\u200b" * 7000, "12\\n" * 5000, "0\n" * 10000, "&#1" * 7000,
                         "%C3" * 7000, "\\x" * 10000, "48.1," * 4000 + "\u200b", "1\t" * 10000):
                started = time.monotonic()
                app._agent_strict_text(app._agent_scrub_text(text, seed, False))
                self.assertLess(time.monotonic() - started, 5.0, repr(text[:12]))


class WattsTests(registration.Registered):
    def test_power_stays_power_and_a_hidden_character_does_not_make_a_longitude_one(self):
        with boat():
            seed = app._agent_seed()
            # Power stays power in ordinary text.  In text that hides a character no exemption applies.
            self.assertEqual("a\n1,250 W and \ue0000\ue001", app._agent_scrub_text("a\n1,250 W and \ue0000\ue001", seed, False))
            self.assertEqual("[withheld]", app._agent_scrub_text("Solar\\n1,250 W", seed, False))
            self.assertEqual("Solar\u200b[location withheld]", app._agent_scrub_text("Solar\u200b1,250 W", seed, False))
            # A longitude split by a hidden character is not passed off as power.
            clean = app._agent_scrub_text("at 37,123 N 12\u200b2,345 W", seed, False)
            self.assertNotIn("345", clean)
        data = app._agent_cloud_filter("x", {"data": {"note": "Solar\n1,250 W"}}, False)["data"]
        self.assertEqual("Solar\n1,250 W", data["note"])


class LargeWattsTests(registration.Registered):
    """Three comma decimals after two or three digits are a longitude, as 0.22.0 read them in free text."""

    def check(self, seed, context):
        paths = {"tool result": lambda text: app._agent_scrub_text(text, seed, False),
                 "coordinates": lambda text: app.redact_coordinates(text, seed["coordinates"]),
                 "first filter": lambda text: app.minimized_context("x", {**context, "note": text})["note"]}
        for name, path in paths.items():
            for text, secret in (("we lie at 37,123 W", "37,123"), ("berth 122,345 W", "122,345"),
                                 ("load 12,345 W", "12,345")):
                self.assertNotIn(secret, path(text), name)
            # 0.22.0 kept "1,200 W" in tool results, and took it for a position in the other two.
            kept = "Solar 1,200 W" if name == "tool result" else "Solar [location withheld]"
            self.assertEqual(kept, path("Solar 1,200 W"), name)
            self.assertEqual("load 9,999.5 W", path("load 9,999.5 W"), name)

    def test_position_known_and_unknown_on_each_path(self):
        position = {"latitude": 12.345678, "longitude": -45.678912}  # public-tree: allow (made up)
        with boat():
            seed = app._agent_seed()
            self.check(seed, {"position": position})
            self.check({**seed, "coordinates": set()}, {})
            self.assertNotIn("5,678", app.redact_coordinates("at 45,679 W", seed["coordinates"]))

    def test_structured_readings_of_any_size_stay(self):
        with boat():
            rows = [{"value": value, "unit": "W"} for value in (1200, 12345, 122345, 12345.5, "12,345", "122,345")]
            for data in (rows, {"solar": rows[1]}):
                self.assertEqual(data, app._agent_cloud_filter("x", {"data": data}, False)["data"])
                self.assertEqual(data, app.minimized_context("x", {"data": data})["data"])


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
