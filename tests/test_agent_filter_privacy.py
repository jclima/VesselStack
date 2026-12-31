#!/usr/bin/env python3
"""Network addresses and written-out escapes, at the last filter before a hosted model.  All values are made up."""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "boat-chat", ROOT / "tests"):
    sys.path.insert(0, str(folder))

import agent_tools  # noqa: E402
import app  # noqa: E402
import test_agent_registration as registration  # noqa: E402
import test_answer_only_privacy as answer_only  # noqa: E402

HIDDEN = "[address withheld]"
# Joined here so that the public-tree check does not take them for a real network.
ip = lambda *parts: ".".join(str(part) for part in parts)  # noqa: E731
MAC = ":".join(["aa", "bb", "cc", "dd", "ee", "ff"])
LAN, TEN = ip(192, 168, 8, 1), ip(10, 0, 0, 5)
CGNAT, LINK = ip(100, 64, 1, 2), ip(169, 254, 3, 4)
ADDRESSES = [
    LAN + "/24", "http://" + TEN + ":8080", "wlan0: " + MAC, "wlan0:" + MAC, MAC.upper().replace(":", "-"),
    "v" + LAN, "ip" + LAN, LAN + "_x", ip(192, 168, "008", "001"), "0000.5e00.53af", "MAC 0000.1111.2222",
    "hardware address: aabb.ccdd.eeff", "version " + LAN, "version " + TEN, "v " + ip(172, 16, 4, 4),
    "version " + ip(127, 0, 0, 1), "version " + LINK, "version " + CGNAT, "version fe80::1", "ip6_fe80::1",
    "firmware 2.14.3.1", "rev 2.14.3.1", "version\n2.14.3.1", "version" + " " * 40 + "2.14.3.1", "2.14.3.1",
    LAN + ".8080", "IP " + LAN + ".22 > x", ip(203, 0, 113, 9) + ".8080", "line\\n" + MAC, "line\\\\t" + MAC,
    "boat-pi.tail0000.ts.net", "[withheld].tail0000.ts.net", "Router (" + TEN + ")", "gateway=" + LAN + ".",
]
SECRETS = ["192.168", TEN, "172.16", "127.0.0", "169.254", CGNAT, "fe80", "aa:bb", "AA-BB", "5e00", "1111.2222",
           "aabb.ccdd", "2.14.3.1", "tail0000.ts"]
KEPT = ["Firmware version 2.14.3.1", "v2.14.3.1", "Version: 0.22.0.1", "PGN 127488 and PGN 130306", "03:33 and 12:30:45",
        "2026-12-23T11:59:00Z", "engine hours 812.4 h", "gear ratio 2.04:1", "ratio 1:2:3", "12.4 V at 63 %",
        "sensor.house_voltage and sensor.boat_alias_1", "25.8 volts", "fuel 41.5 L, next service at 900 h",
        "part 2024.1234.5678", "section 4.2.1.1.3", "std::vector", "see docs.net"]
# A name and a position as JSON writes them, saved as ordinary text in a note or an old chat turn.
ACCENTED = "\u00c9toile Fictive"
ESCAPED = "The radio of \\u00c9toile Fictive is at 12\\u00b020.7' N, 45\\u00b040.7' W"
NESTED = ESCAPED.replace("\\u", "\\\\u")


def scrub(text):
    return app._agent_scrub(text, app._agent_seed(), False, [])


class FilterTests(registration.Registered):
    def test_addresses_go_in_mixed_text(self):
        with registration.sources():
            for text in ADDRESSES:
                clean = scrub(f"Seen {text} today")
                self.assertTrue(HIDDEN in clean or clean == "[withheld]", f"{text!r} -> {clean!r}")
                for secret in SECRETS:
                    self.assertNotIn(secret, clean, text)

    def test_ordinary_numbers_stay(self):
        with registration.sources():
            for text in KEPT:
                self.assertEqual(text, scrub(text))

    def test_written_out_escapes_are_read_before_filtering(self):
        with registration.sources(load_boat_facts=lambda: {"vessel": {"name": ACCENTED}}):
            for text in (ESCAPED, NESTED):
                clean = scrub(text)
                for secret in ("toile", "Fictive", "20.7", "40.7"):
                    self.assertNotIn(secret, clean)
            self.assertEqual("C:\\users and \\u0001", scrub("C:\\users and \\u0001"))

    def test_a_written_out_line_break_does_not_join_a_name_to_the_text(self):
        with registration.sources(load_boat_facts=lambda: {"vessel": {"name": ACCENTED}}):
            for lead in ("\\n", "\\r", "\\t", "\\\\n", "\\u000a"):
                clean = scrub("line" + lead + ACCENTED)
                self.assertNotIn("toile", clean, lead)
                self.assertNotIn("Fictive", clean, lead)

    def test_hostile_text_is_quick(self):
        texts = ["a." * 3000, "a:" * 3000, "1." * 3000, "ab12." * 1200, "].a." * 1500, (LAN + " ") * 500,
                 "version" + " " * 6000 + "x", "version " * 750, "\\" * 6000, "a" * 6000 + ".ts.ne",
                 "0000.0000.0000 " * 400]
        with registration.sources():
            seed = app._agent_seed()
            started = time.monotonic()
            for text in texts:
                app._agent_scrub(text[:6000], seed, False, [])
            self.assertLess(time.monotonic() - started, 1.0)
        rows = [{"entity_id": "sensor.n%d" % n, "state": LAN, "friendly_name": "Router " + MAC} for n in range(50)]
        with registration.sources():
            seed = app._agent_seed()
            started = time.monotonic()
            clean = app._agent_scrub({"data": rows, "note": ("PGN 127488 at " + TEN + ". ") * 200}, seed, False, [])
            self.assertLess(time.monotonic() - started, 3.0)
        self.assertNotIn("192.168", json.dumps(clean))

    def test_every_tool_result_is_filtered_and_local_ones_are_not(self):
        states = [{"entity_id": "sensor.depth", "state": "3",
                   "attributes": {"friendly_name": "Depth via " + TEN + " " + MAC}}]
        docs = [{"path": "manual.md", "line": "1", "title": "Router " + LAN,
                 "excerpt": "Open http://" + TEN + ":8080 " + NESTED}]
        with registration.sources(get_ha_all_states=lambda: states, search_hosted_docs=lambda *a: docs,
                                  search_local_docs=lambda query, limit=8: docs,
                                  load_boat_facts=lambda: {"vessel": {"name": ACCENTED}}):
            for name, arguments in (("ha_entities", {}), ("search_docs", {"query": "router"})):
                hosted = json.dumps(self.run_tool(name, arguments=arguments), ensure_ascii=False)
                self.assertIn(HIDDEN, hosted, name)
                for secret in (TEN, "192.168", "aa:bb", "toile", "20.7"):
                    self.assertNotIn(secret, hosted, name)
                local = self.run_tool(name, provider="ollama", arguments=arguments)
                self.assertIn(TEN, json.dumps(local), name)


class AnswerWithoutLookupsTests(answer_only.Base):
    def test_question_history_names_and_documents_are_filtered_for_every_hosted_provider(self):
        self.boat(load_boat_facts=lambda: {"vessel": {"name": ACCENTED, "callsign": answer_only.CALL}})
        ctx = answer_only.context(
            conversation=[{"role": "user", "content": "Router at " + LAN + "/24, " + MAC},
                          {"role": "assistant", "content": answer_only.CALL + ".tail0000.ts.net is up"},
                          {"role": "assistant", "content": ESCAPED}],
            local_docs=[{"path": "notes.md", "title": "Net", "excerpt": f"{answer_only.CALL}.tail0000.ts.net {NESTED}"}],
            ha_states={"sensor.depth": {"entity_id": "sensor.depth", "state": "3", "friendly_name": "Hub " + TEN}})
        for provider in answer_only.HOSTED:
            with self.subTest(provider):
                text = self.ask(provider, json.loads(json.dumps(ctx)), message=f"why is {TEN} down? firmware version 2.14.3.1")
                for secret in ("192.168", TEN, "aa:bb", "tail0000", "toile", "20.7", "40.7"):
                    self.assertNotIn(secret, text)
                self.assertIn("2.14.3.1", text)
                self.assertIn(HIDDEN, text)

    def test_a_model_on_the_boat_reads_addresses(self):
        text = self.ask("ollama", env={"OLLAMA_HOST": "http://127.0.0.1:11434", "BOAT_CHAT_MODEL": "example-model"},
                        message=f"why is {TEN} down?")
        self.assertIn(TEN, text)


if __name__ == "__main__":
    unittest.main()
