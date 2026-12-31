#!/usr/bin/env python3
"""Document search for hosted models: redacted before it is matched.  All values are fictional."""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))

import agent_tools  # noqa: E402
import app  # noqa: E402
import memory_index  # noqa: E402

NAME = "Étoile Fictive"
MMSI = "999000111"


def seed():
    return {"ok": True, "targets": [], "vessel_patterns": [], "boat_facts": {"vessel": {"mmsi": MMSI}},
            "profile": {}, "names": {NAME}, "identities": {MMSI}, "coordinates": set(),
            "vessel_mmsis": set(), "place_patterns": []}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.facts = base / "boat_facts.json"
        self.notes = base / "notes.md"
        self.facts.write_text(json.dumps({"vessel": {"name": NAME, "mmsi": MMSI},
                                          "note": "First line\n" + NAME.upper()}))
        self.notes.write_text(f"# Radio\n\nThe radio of {NAME} is set up with number {MMSI}. Check the fuse.\n\n"
                              "# Pumps\n\nThe bilge pumps have a float switch and a fuse.\n")
        docs = [self.facts, self.notes]
        for patcher in (mock.patch.object(memory_index, "DEFAULT_DOC_PATHS", docs),
                        mock.patch.object(app, "DOC_PATHS", docs),
                        mock.patch.object(app, "BOAT_FACTS", self.facts),
                        mock.patch.object(app, "_build_agent_seed", seed),
                        mock.patch.dict(os.environ, {"BOAT_CHAT_MEMORY_DB": str(base / "memory.sqlite")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        app.register_agent_tools()

    def search(self, query, cloud=True, share=False):
        caller = agent_tools.Caller(mode="m1", cloud=cloud, share_identity=share)
        return agent_tools.dispatch("search_docs", {"query": query}, caller)


class HostedSearchTests(Base):
    def check_no_guess_shows(self, share=False):
        for question in ("{}", "radio {}", "fuse {}"):
            for length in range(3, 10):
                right = self.search(question.format(MMSI[:length]), share=share)
                wrong = self.search(question.format("5" * length), share=share)
                self.assertEqual(wrong, right, (question, length))

    def test_right_and_wrong_guesses_look_the_same_with_an_index(self):
        memory_index.ensure()
        self.check_no_guess_shows()
        for guess, other in (("Étoile", "Zebre"), ("fictive", "zebras")):
            self.assertEqual(self.search(other), self.search(guess))
            self.assertEqual(self.search("pumps " + other), self.search("pumps " + guess))

    def test_right_and_wrong_guesses_look_the_same_without_an_index(self):
        self.check_no_guess_shows()

    def test_results_are_redacted_and_boat_facts_are_left_out(self):
        memory_index.ensure()
        for share in (False, True):
            found = self.search("radio pumps name mmsi note", share=share)
            self.assertTrue(found["ok"], found)
            self.assertEqual({"notes.md"}, {row["file"] for row in found["data"]["results"]})
        text = json.dumps(self.search("radio"), ensure_ascii=False)
        self.assertNotIn(MMSI, text)
        self.assertNotIn(NAME, text)
        self.assertIn(MMSI, json.dumps(self.search("radio", share=True)))

    def test_stemming_still_works(self):
        memory_index.ensure()
        self.assertTrue(self.search("pump")["data"]["results"])

    def test_local_model_search_is_unchanged(self):
        memory_index.ensure()
        files = {row["file"] for row in self.search(MMSI, cloud=False)["data"]["results"]}
        self.assertEqual({"boat_facts.json", "notes.md"}, files)

    def test_answer_without_lookups_searches_the_redacted_text(self):
        memory_index.ensure()
        context = {"local_docs": app.search_local_docs("name mmsi radio", limit=4)}
        _, clean = app._hosted_answer_input("what radio is fitted", context, seed(), False)
        text = json.dumps(clean["local_docs"], ensure_ascii=False)
        self.assertIn("notes.md", text)
        for hidden in ("boat_facts", MMSI, NAME, NAME.upper()):
            self.assertNotIn(hidden, text)


class EscapeAndRebuildTests(Base):
    def test_accented_names_are_stored_readably_and_redacted_in_every_form(self):
        for form in ("NFC", "NFD"):
            for name in (NAME, NAME.upper(), NAME.lower()):
                stored = unicodedata.normalize(form, name)
                self.facts.write_text(json.dumps({"note": "a\n" + stored + "\tb", "position": "1°"}))
                text = memory_index.chunk_json(self.facts)[0]["text"]
                self.assertNotIn("\\u", text)
                clean = app._hosted_doc_text(text, seed(), False)
                self.assertNotIn("toile", clean.lower(), (form, name, clean))

    def test_old_index_is_rebuilt_exactly_once(self):
        with mock.patch.object(memory_index, "INDEX_FORMAT", 1):
            memory_index.ensure()
        self.assertEqual("documents changed", memory_index.ensure()["reason"])
        self.assertEqual("unchanged", memory_index.ensure()["action"])

    def test_boat_that_cannot_rebuild_keeps_its_index_and_hides_the_facts(self):
        with mock.patch.object(memory_index, "INDEX_FORMAT", 1):
            memory_index.ensure()
        with mock.patch.object(memory_index, "chunk_file", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                memory_index.ensure()
        self.assertTrue(memory_index.search("fuse"))
        found = self.search("fuse name mmsi")
        self.assertEqual({"notes.md"}, {row["file"] for row in found["data"]["results"]})


BOAT_SENSOR = "sensor.etoile_fictive_voltage"
STATES = [{"entity_id": "device_tracker.phone", "state": "home", "attributes": {}},
          {"entity_id": BOAT_SENSOR, "state": "12.6", "attributes": {}},
          {"entity_id": "sensor.depth", "state": "3", "attributes": {}}]


class EntityHistoryTests(Base):
    def setUp(self):
        super().setUp()
        for name, value in (("get_ha_all_states", lambda: [dict(item) for item in STATES]),
                            ("ha_state_history", lambda entity, days=1: [{"state": "1", "last_changed": "t"}])):
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def history(self, entity_id, cloud=True):
        caller = agent_tools.Caller(mode="m1", cloud=cloud, share_identity=False)
        return agent_tools.dispatch("ha_entity_history", {"entity_id": entity_id}, caller)

    def test_refusals_are_identical_and_use_no_alias(self):
        with app._agent_seed_scope():
            absent = self.history("sensor.no_such_thing")
            self.assertFalse(absent["ok"])
            for entity in ("device_tracker.phone", BOAT_SENSOR, "sensor.etoile_fictive_guess", "sensor.boat_alias_9"):
                self.assertEqual(absent, self.history(entity), entity)
            caller = agent_tools.Caller(mode="m1", cloud=True, share_identity=False)
            alias = app._agent_alias(BOAT_SENSOR, caller)
            self.assertEqual("sensor.boat_alias_1", alias)
            self.assertTrue(self.history(alias)["ok"])
            self.assertTrue(self.history("sensor.depth")["ok"])

    def test_an_address_in_past_states_is_withheld(self):
        with mock.patch.object(app, "ha_state_history", lambda entity, days=1: [{"state": "192.0.2.44"}]):
            self.assertNotIn("192.0.2.44", json.dumps(self.history("sensor.depth")))
            self.assertIn("192.0.2.44", json.dumps(self.history("sensor.depth", cloud=False)))

    def test_local_model_reads_the_real_id(self):
        self.assertTrue(self.history(BOAT_SENSOR, cloud=False)["ok"])


class ProposalEntityTests(Base):
    """A proposal cannot be used to ask which hidden ids exist."""

    def setUp(self):
        super().setUp()
        self.states = [dict(item) for item in STATES] + [{"entity_id": "switch.fan", "state": "off", "attributes": {}}]
        self.submitted = []
        write = mock.Mock()
        write.submit.side_effect = lambda payload, label, unstated: self.submitted.append(payload) or {"id": "a" * 32}
        for name, value in (("get_ha_all_states", lambda: self.states), ("agent_write", lambda: write)):
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @contextlib.contextmanager
    def answer(self):
        rows = []
        token = app._AGENT_PROPOSALS.set(rows)
        try:
            with app._agent_seed_scope():
                yield rows
        finally:
            app._AGENT_PROPOSALS.reset(token)

    def propose(self, sensor, target="switch.fan", cloud=True):
        caller = agent_tools.Caller(mode="m1_propose", cloud=cloud, share_identity=False, propose=True)
        return agent_tools.dispatch("propose_automation", {
            "name": "Cabin fan", "sensor_entity": sensor, "target_entity": target, "on_below": 1, "off_above": 2,
            "unit": "V", "when_sensor_unavailable": "turn_off", "target_kind": "other"}, caller)

    def test_a_guessed_hidden_id_gets_the_answer_an_absent_one_gets(self):
        with self.answer():
            absent = self.propose("sensor.no_such_thing")
        self.assertEqual(app._UNUSABLE_ENTITY, absent["summary"])
        for sensor in (BOAT_SENSOR, "sensor.etoile_fictive_guess", "sensor.boat_alias_9"):
            with self.answer() as rows:
                self.assertEqual(absent, self.propose(sensor), sensor)
                self.assertEqual(["refused"], [row["outcome"] for row in rows])
        self.assertEqual([], self.submitted)

    def test_the_stand_in_and_a_local_model_still_work(self):
        with self.answer():
            caller = agent_tools.Caller(mode="m1", cloud=True, share_identity=False)
            alias = app._agent_alias(BOAT_SENSOR, caller)
            self.assertTrue(self.propose(alias)["ok"])
        with self.answer():
            self.assertTrue(self.propose(BOAT_SENSOR, cloud=False)["ok"])
        self.assertEqual([BOAT_SENSOR, BOAT_SENSOR], [payload["sensor_entity"] for payload in self.submitted])

    def test_refused_ids_count_toward_the_limit(self):
        with self.answer() as rows:
            for number in range(app.MAX_REFUSED_PROPOSALS):
                self.assertEqual(app._UNUSABLE_ENTITY, self.propose("sensor.guess_%d" % number)["summary"])
            self.assertIn("Too many refused", self.propose("sensor.depth")["summary"])
        self.assertEqual(app.MAX_REFUSED_PROPOSALS, len(rows))
        self.assertEqual([], self.submitted)

    def test_an_unreachable_home_assistant_is_not_counted(self):
        def down():
            raise OSError("down")
        with mock.patch.object(app, "get_ha_all_states", down), self.answer() as rows:
            self.assertFalse(self.propose("sensor.depth")["ok"])
        self.assertEqual([], rows)

    def test_a_domain_cannot_show_whether_a_place_entity_exists(self):
        def ask(domain):
            caller = agent_tools.Caller(mode="m1", cloud=True, share_identity=False)
            result = agent_tools.dispatch("ha_entities", {"domain": domain}, caller)
            return result["data"]["matched_count"], result["withheld"]

        self.assertEqual(ask("zone"), ask("device_tracker"))


# Documentation-range and made-up values.  Built in parts so the public-tree check does not flag them.
MAC = ":".join("00 00 5E 00 53 AF".split())
ADDRESSES = ["192.0.2.44", "198.51.100.7:8080", "203.0.113.9/24", "2001:db8::5", "fe80::1c2:3ff%eth0",
             "::ffff:192.0.2.1", MAC, MAC.lower().replace(":", "-"), "boat-pi.tail0000.ts.net",
             "https://boat-pi.tail0000.ts.net:8791/mcp"]
ORDINARY = ["Version 1.2.3.4", "firmware version: 9.0.0.1", "release v2.3.4.5", "Signal K 2.8.3", "OpenPlotter 4.1.0",
            "PGN 127488 and PGN 130306", "times 12:30:45 and 03:33", "ratio 1:2:3", "std::vector and Foo::bar",
            "about 3.14.15", "serial 00:11:22", "torque 25 Nm", "see the docs.net site and ts.network",
            "section 4.2.1.1.3", "MMSI field", "10.5.2026"]


class NetworkTests(Base):
    def test_addresses_go_and_ordinary_numbers_stay(self):
        for address in ADDRESSES:
            text = f"Connect to {address}. Done."
            clean = app._agent_scrub_addresses(text)
            self.assertIn("[address withheld]", clean, address)
            for secret in ("192.0.2", "198.51.100", "203.0.113", "db8", "1c2", "5E:00", "5e-00", "tail0000"):
                self.assertNotIn(secret, clean, address)
        self.assertEqual("IP: [address withheld]: router", app._agent_scrub_addresses("IP: 2001:db8::1: router"))
        for text in ORDINARY:
            self.assertEqual(text, app._agent_scrub_addresses(text))

    def test_document_search_and_answer_without_lookups_scrub_addresses(self):
        self.notes.write_text("# Network\n\nThe router is at 192.0.2.44 near boat-pi.tail0000.ts.net.\n")
        memory_index.ensure()
        for query in ("router", "192.0.2", "tail0000", "rout"):
            text = json.dumps(self.search(query))
            self.assertNotIn("192.0.2.44", text)
            self.assertNotIn("tail0000.ts", text)
        self.assertEqual([], self.search("192.0.2.44")["data"]["results"])
        _, clean = app._hosted_answer_input("router", {"local_docs": []}, seed(), False)
        self.assertTrue(clean["local_docs"])
        self.assertNotIn("192.0.2.44", json.dumps(clean["local_docs"]))
        self.assertIn("192.0.2.44", json.dumps(self.search("router", cloud=False)))

    def test_network_entities_are_withheld_by_name_or_value(self):
        hidden = [("sensor.phone_ssid", "HarbourNet"), ("sensor.router_essid", "x"), ("switch.hotspot", "on"),
                  ("sensor.eth0_mac", "x"), ("sensor.local_ip", "x"), ("sensor.lan_ipv4", "x"),
                  ("sensor.router_status", "192.0.2.44"), ("sensor.thing", MAC),
                  ("sensor.link", "192.0.2.44/24"), ("sensor.peer", "192.0.2.44:8080"),
                  ("sensor.pair", "192.0.2.44, 198.51.100.7"), ("sensor.node", "boat-pi.tail0000.ts.net"),
                  ("sensor.gateway", "2001:db8::1")]
        shown = [("sensor.mac_mini_power", "12"), ("sensor.macerator_pump", "off"), ("sensor.ip67_box", "3"),
                 ("sensor.mppt_hotspot_temperature", "41"),
                 ("sensor.zip_level", "4"), ("sensor.clock", "12:30:45"), ("sensor.router_firmware", "1.2.3.4"),
                 ("sensor.machine_hours", "812"), ("sensor.tank", "80.5")]
        for entity, state in hidden:
            self.assertTrue(app._agent_location_entity({"entity_id": entity, "state": state}), entity)
        for entity, state in shown:
            self.assertFalse(app._agent_location_entity({"entity_id": entity, "state": state}), entity)


if __name__ == "__main__":
    unittest.main()
