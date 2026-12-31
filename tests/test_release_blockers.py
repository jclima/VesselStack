#!/usr/bin/env python3
"""Short boat names, joined address forms and padded lines, through the hosted request builders.

All names, positions and addresses are made up.
"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_agent_filter_privacy import answer_only, app, registration

import agent_tools  # noqa: E402  (on the path once app is)
import memory_index  # noqa: E402

SHORT = ("ELLA JOY MIA ACE ION ART ANNA STAR ARIA ZEN SKY IRIS EDEN LUNA RIO OAK FOX PIP TERN AURA ECHO VEGA NOVA IDA "
         "EVA TIDE GALE REEF SOLO ONDA TOI ISLA ROSE LILY RUBY OPAL JADE FERN WREN ALTO").split()
ORDINARY = "Solar output is low, replace the filter when available. Start the generator to charge the battery."
LINES = {
    "plain": ORDINARY,
    "emoji": "\u26a0\ufe0f " + ORDINARY,
    "emoji joined": "\U0001f468\u200d\U0001f527 " + ORDINARY,
    "no-break space": ORDINARY.replace(" is", "\u00a0is", 1),
    "written break": "Line one\\n" + ORDINARY,
    "percent": "See%20this. " + ORDINARY,
    "entity": "Oil &amp; filter. " + ORDINARY,
}


def sent_strings(sent: str) -> list[str]:
    found: list[str] = []

    def walk(node):
        if isinstance(node, str):
            found.append(node)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.JSONDecoder().raw_decode(sent)[0])
    return found


class ShortNameTests(answer_only.Base):
    def instructions(self, boat: str) -> str:
        bundled = (answer_only.ROOT / "boat-chat" / "BOAT_CHAT_AGENT.md").read_text()
        return bundled + "\n" + "\n".join(LINES.values()) + f"\nThe boat {boat} is here.\n"

    def named(self, boat: str, targets: list[str]) -> str:
        """Set the boat up and return its instructions."""
        facts = {"vessel": {"name": boat}}
        ais = {"targets": [{"name": name, "mmsi": str(999200000 + at)} for at, name in enumerate(targets)]}  # public-tree: allow (made up)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "BOAT_CHAT_AGENT.md"
        text = self.instructions(boat)
        path.write_text(text)
        app._agent_seed_forget()
        app._SYSTEM_PROMPT_CACHE.update(mtime=None, text="")
        self.addCleanup(app._SYSTEM_PROMPT_CACHE.update, mtime=None, text="")
        self.boat(BOAT_NAME=boat, BOAT_CHAT_AGENT=path, load_boat_facts=lambda: facts,
                  get_signalk_self=lambda: {"name": boat},
                  current_ais_context=lambda limit=20: json.loads(json.dumps(ais)))
        return text

    def check(self, provider: str, boat: str, targets: list[str], label: str, line: str):
        instructions = self.named(boat, targets)
        context = {"question_type": {"concepts": [], "current_request": True}, "now_utc": answer_only.NOW,
                   "profile": {}, "conversation": [{"role": "user", "content": line},
                                                   {"role": "assistant", "content": "Noted."}],
                   "local_docs": [{"path": "manual.md", "title": "Engine", "excerpt": line}]}
        strings = sent_strings(self.ask(provider, context, message=line))
        everything = "\n".join(strings)
        self.assertNotIn("[withheld]", everything.replace(f"The boat [withheld] is here.", ""), label)
        for row in instructions.splitlines():
            if not row.startswith("The boat "):
                self.assertIn(row, everything, label)
        escaped = json.dumps(line)[1:-1]  # as the context JSON inside the prompt writes it
        self.assertIn(f'"content":"{escaped}"', everything, label)  # the earlier turn
        self.assertIn(f'"excerpt":"{escaped}"', everything, label)  # the document
        self.assertTrue(any(line in text for text in strings if text.rstrip().endswith(line)), label)  # the question
        self.assertNotIn(f"The boat {boat} is here.", everything, label)

    def test_ordinary_text_arrives_unchanged_and_the_boats_name_does_not(self):
        for boat in ("Ava", "Sol", "Ace", "Example Lantern"):
            for label, line in LINES.items():
                with self.subTest(boat=boat, label=label):
                    self.check("openai", boat, ["ART"], label, line)

    def test_forty_short_ais_names_and_every_hosted_provider(self):
        for label, line in LINES.items():
            with self.subTest(label=label):
                self.check("openai", "Example Lantern", SHORT, label, line)
        for provider in answer_only.HOSTED:
            if provider in ("codex_cli", "claude_cli"):  # their request is a command line, not JSON
                continue
            with self.subTest(provider=provider):
                self.check(provider, "Sol", SHORT, "emoji", LINES["emoji"])

    def test_a_name_beside_a_hidden_character_is_still_withheld(self):
        self.named("Ava", ["ART"])
        seed = app._agent_seed()
        for text in ("Ask Ava today", "on\\nAva now", "the\u200bAva\u200bnow", "A\u200bva", "x\u200bA\u200bva y",
                     "Ava\\nStart", "call%20Ava", "see&#32;ART", "\u26a0\ufe0f Ava", "A\ufe0fva", "Art\u00a0"):
            self.assertIn("[withheld]", app._agent_scrub_text(text, seed, False), repr(text))
        for text in ("\u26a0\ufe0f Solar 1,200 W", "Line one\\nAvailable", "Start\u00a0available", "see%20available"):
            self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))

    def test_one_line_of_the_instructions_does_not_blank_the_rest(self):
        self.named("Ava", [])
        seed = app._agent_seed()
        scrub = lambda text: app._agent_scrub_text(text, seed, False, guard=app._agent_guard_lines)  # noqa: E731
        self.assertEqual("Keep this.\n[withheld]\nAnd this.", scrub("Keep this.\nAsk A\\u200bva.\nAnd this."))
        self.assertEqual("Keep this.\n47 [location withheld]", scrub("Keep this.\n47 lat 48.12345"))
        wrapped = scrub("Keep.\nOne.\nThe boat Example\\n is A\u200bv\u200ba.\nTwo.")
        self.assertIn("Keep.\nOne.\n[withheld]\nTwo.", wrapped)

    def test_a_wrapped_value_survives_a_line_that_step_one_cuts_through(self):
        wrapped = ("Boat Example\u00a0Lantern.\nMoor Example\nLantern here.\n48.12345,\n-123.45678")
        self.named("Example Lantern", [])
        app.BOAT_CHAT_AGENT.write_text("Keep this.\n" + wrapped + "\nAnd this.")
        app._SYSTEM_PROMPT_CACHE.update(mtime=None, text="")
        prompt = app.system_prompt({"_strict_system": True})
        self.assertIn("Keep this.", prompt)
        self.assertIn("And this.", prompt)
        for secret in ("Lantern", "48.12345", "123.45678"):
            self.assertNotIn(secret, prompt)

    def test_emoji_cost_nothing_and_a_selector_elsewhere_still_counts(self):
        self.named("Ava", [])
        seed = app._agent_seed()
        for emoji in ("\u26a0\ufe0f", "\u2139\ufe0f", "1\ufe0f\u20e3", "\u2194\ufe0f", "\u203c\ufe0f", "#\ufe0f\u20e3"):
            text = emoji + " Load 1,200 W"
            self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))
        for text in ("48.\ufe0f12345 N", "cp=\u200b48.12345~-123.45678"):
            self.assertNotIn("12345", app._agent_scrub_text(text, seed, False), repr(text))

    def test_a_selector_after_a_degree_sign_or_in_a_number_still_counts(self):
        self.named("Ava", [])
        seed = {**app._agent_seed(), "coordinates": set()}
        texts = ["48.12345\u00b0\ufe0f N, 123.45678\u00b0\ufe0f W", "48\u00b0\u200d07.407' N, 123\u00b0\u200d27.141' W",
                 "48.12345\u02da\ufe0f N, 123.45678\u02da\ufe0f W", "48\u02da\u200d07.407' N, 123\u02da\u200d27.141' W",
                 "4\ufe0f\u20e38.12345 N", "48.1\ufe0f\u20e32345 N",
                 "".join(digit + "\ufe0f\u20e3" for digit in "48") + ".12345 N"]
        for text in texts:
            for clean in (app._agent_scrub_text(text, seed, False), app.redact_coordinates(text)):
                self.assertNotIn("12345", clean.replace("\ufe0f\u20e3", ""), repr(text))
                self.assertNotIn("07.407", clean, repr(text))
        for text in ("\U0001f44d\U0001f3fd\u200d Load 1,200 W", "\u00a9\ufe0f Load 1,200 W", "Step 1\ufe0f\u20e3 Load 1,200 W"):
            self.assertEqual(text, app._agent_scrub_text(text, seed, False), repr(text))

    def test_document_errors_give_no_documents(self):
        self.named("Ava", [])
        seed = app._agent_seed()
        for name in ("_hosted_doc_rows", None):
            target, attribute = (app, name) if name else (memory_index, "rank_chunks")
            with mock.patch.object(target, attribute, side_effect=RuntimeError("boom")):
                self.assertEqual([], app.search_hosted_docs("oil filter", 4, seed, False))


JOINED = ["a8032abe54dc", "shellyplus1pm-a8032abe54dc", "A8032ABE54DC", "MAC: 001122334455", "aa_bb_cc_dd_ee_ff",
          "192_168_7_9", "192-168-7-9", "10_1_2_3", "169-254-10-20", "cam-1234-192-168-7-9", "shelly_192_168_7_9_2", "a80\\u200b32abe54dc"]
KEPT = ["001122334455", "550e8400-e29b-41d4-a716-446655440000", "0xa8032abe54dc", "8_8_8_8", "1-2-3-4",
        "backup-2026-10-12-10-30", "deadbeefcafe"]


class JoinedAddressTests(registration.Registered):
    def test_addresses_written_into_names(self):
        with registration.sources():
            seed = app._agent_seed()
            for text in JOINED:
                for clean in (app._agent_scrub_text(text, seed, False), app._hosted_doc_text(text, seed, False),
                              app._agent_cloud_filter("x", {"summary": text}, False)["summary"]):
                    self.assertTrue("[address withheld]" in clean or "[withheld]" == clean, f"{text!r}: {clean!r}")
            for text in KEPT:
                self.assertEqual(text, app._agent_scrub_text(text, seed, False))

    def test_entity_ids_holding_an_address_get_stand_ins_that_resolve(self):
        ids = ["sensor.192_168_7_9", "switch.shellyplus1pm_a8032abe54dc_switch_0",
               "switch.shellyplus1pm_a8032abe54dd_switch_0"]
        states = [{"entity_id": entity, "state": "1", "attributes": {}} for entity in ids]
        caller = agent_tools.Caller(mode="m2", cloud=True, share_identity=False, message="x")
        history = lambda entity, days: [{"state": "1", "last_changed": answer_only.NOW}]  # noqa: E731
        with registration.sources(get_ha_all_states=lambda: states, ha_state_history=history):
            token = app._AGENT_ALIASES.set({})
            self.addCleanup(app._AGENT_ALIASES.reset, token)
            listed = app._tool_ha_entities({}, caller)
            shown = [row["entity_id"] for row in listed["data"]["entities"]]
            self.assertEqual(3, len(set(shown)), shown)
            for alias in shown:
                self.assertIn(".boat_alias_", alias)
                self.assertEqual(alias, app._tool_ha_entity_history({"entity_id": alias}, caller)["data"]["entity_id"])
                payload = {"sensor_entity": alias, "target_entity": alias}
                self.assertTrue(app._proposal_entities(payload, caller))
                self.assertIn(payload["sensor_entity"], ids)
            for entity in ids:  # the real id is refused, as one that does not exist would be
                self.assertFalse(app._tool_ha_entity_history({"entity_id": entity}, caller).get("ok", True))
            self.assertNotIn("a8032", json.dumps(listed))

    def test_two_readings_whose_ids_redact_alike_are_both_kept(self):
        with registration.sources():
            seed = app._agent_seed()
            node = {"switch.a8032abe54dc": 1, "switch.a8032abe54dd": 2}
            self.assertEqual([1, 2], list(app._agent_scrub(node, seed, False, []).values()))


class PaddedLineTests(registration.Registered):
    def test_long_padded_lines_stay_quick(self):
        size = 100_000
        with registration.sources():
            seed = app._agent_seed()
            for head, unit in (("1234.56", " "), ("48\u00b0 7", " "), ("latitude", " "), ("N", " "), ("1234.56", "\u00a0"),
                               ("1234.56", "\\n"), ("", "1 "), ("", "a1_"), ("", "192_"), ("", "48-07")):
                text = head + unit * (size // len(unit)) + "x"
                started = time.monotonic()
                app._agent_strict_text(app._agent_scrub_text(text, seed, False))
                self.assertLess(time.monotonic() - started, 20, repr(head + unit))  # quadratic time takes minutes
            started = time.monotonic()
            app._agent_scrub_text("1234.56" + " " * 32_000 + "x", seed, False)
            self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
