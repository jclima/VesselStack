#!/usr/bin/env python3
"""Final review regressions for the privacy filter and its reads.  Every name, place and reading is fictional."""
import contextlib
import json
import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_answer_only_privacy as answers

app, agent_tools = answers.app, answers.app.agent_tools
NAME, CALL, MMSI = answers.NAME, answers.CALL, answers.MMSI
OTHER_MMSI = "999000990"  # public-tree: allow (fictional)
ha, context = answers.ha, answers.context


def ha_state(entity, value, name="", unit=""):
    attributes = {key: item for key, item in (("friendly_name", name), ("unit_of_measurement", unit)) if item}
    return {"entity_id": entity, "state": value, "attributes": attributes, "last_updated": "2026-12-23T10:00:00Z"}


class Both(answers.Base):
    """What a hosted model receives for the same text, with lookups and without."""

    def patch(self, **values):  # one source at a time: boat() would put the others back
        for name, value in values.items():
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def lookup(self, name, arguments=None):
        return agent_tools.to_json(self.run_tool(name, arguments=arguments or {}))

    def found(self, text):
        self.patch(search_hosted_docs=lambda query, limit, seed, share: [
            {"path": "manual.md", "line": "1", "title": "Notes", "excerpt": text}])

    def documents(self, text):
        self.found(text)
        return self.lookup("search_docs", {"query": "notes"})

    def answer_only(self, text="", states=(), **extra):
        self.found(text)
        built = context(local_docs=[{"path": "manual.md", "title": "Notes", "excerpt": text}],
                        ha_states={row["entity_id"]: dict(row) for row in states},
                        boat_facts={"vessel": {}}, **{"conversation": [], "computed_answer": "", **extra})
        built["current_telemetry"] = {"values": {}, "units": {}, "freshness": {}}
        return self.ask("openai", built)

    def both(self, text):
        return {"lookups": self.documents(text), "answer only": self.answer_only(text)}

    def entities(self, *states):
        self.patch(get_ha_all_states=lambda: [ha_state(*row) for row in states])
        return {"lookups": self.lookup("ha_entities"),
                "answer only": self.answer_only(states=[ha(row[0], row[1], name=row[2] if len(row) > 2 else "")
                                                        for row in states])}

    def check(self, sent, gone=(), kept=()):
        for path, text in sent.items():
            with self.subTest(path=path):
                self.assertEqual([], [value for value in gone if value.casefold() in text.casefold()], text[-1500:])
                self.assertEqual([], [value for value in kept if value not in text], text[-1500:])


class StrictTextTests(Both):
    TEXT = ("OLD TRAWLER is 1.27 nm away bearing 088.\nSunset 18:12:09, moon rise 03:33.\nClock America/Toronto.\n"
            f"Torque the drain plug on {NAME} to 25 Nm.")
    GONE = ["1.27", "088", "18:12", "03:33", "America/Toronto"]

    def test_h1_lookup_text_loses_distances_bearings_sun_times_and_zone_names(self):
        self.check(self.both(self.TEXT), self.GONE, ["25 Nm"])

    def test_h1_home_assistant_text_states_and_task_titles(self):
        self.check(self.entities(("sensor.logbook", self.TEXT)), self.GONE, ["25 Nm"])
        self.patch(maintenance_schedule_now=lambda **kwargs: {
            "has_schedule": True, "next": None, "unranked": [], "engines": {},
            "tasks": [{"id": 1, "title": "Haul out before sunset 18:12, 1.27 nm away", "due_status": "soon"}]})
        title = "Haul out before sunset 18:12, 1.27 nm away"
        self.check({"lookups": self.lookup("maintenance_schedule"),
                    # Without lookups a task title travels in the answer Boat Chat worked out itself.
                    "answer only": self.answer_only(computed_answer="Due next: " + title)},
                   ["18:12", "1.27"], ["Haul out"])

    def test_h1_a_torque_reading_survives(self):
        self.patch(get_ha_all_states=lambda: [ha_state("sensor.winch_torque", "25", "Winch torque", "Nm")])
        self.assertIn('"state":"25","unit":"Nm"', self.lookup("ha_entities").replace(" ", ""))


class PlaceTests(Both):
    def test_h2_each_part_of_the_home_port_is_hidden(self):
        facts = {"vessel": {"name": NAME, "home_port": "Exampletown, FL (North Basin)"}}
        self.patch(load_boat_facts=lambda: json.loads(json.dumps(facts)))
        self.check(self.both("Wintered at Exampletown, near North Basin. Head north to the fuel dock."),
                   ["Exampletown", "North Basin"], ["Head north to the fuel dock"])

    def test_h2_a_street_address_still_gives_up_its_town(self):
        states = [ha_state("sensor.phone_geocoded_location", "12 Quay Road, Quayville, 00000"),
                  ha_state("zone.berth", "0", "Heron Quay / Dock B")]
        self.patch(get_ha_all_states=lambda: [dict(row) for row in states])
        self.check(self.both("Parts wait in Quayville, on Quay Road, by Heron Quay."),
                   ["Quayville", "Quay Road", "Heron Quay"])

    def test_h2_an_address_over_several_lines(self):
        self.patch(get_ha_all_states=lambda: [ha_state("sensor.phone_geocoded_location",
                                                       "12 Quay Road\nQuayville FL 00000\nExampleland")])
        self.check(self.both("Parts wait in Quayville, on Quay Road."), ["Quayville", "Quay Road"])

    def test_h3_network_entities_are_places(self):
        rows = [("sensor.phone_ssid", "Quayville Marina Guest"), ("sensor.phone_bssid", ":".join(["02", "00", "5e", "10", "00", "01"])),
                ("sensor.pixel_wifi_connection", "Quayville WiFi"), ("sensor.router_external_ip", "192.0.2.44"),
                ("sensor.gateway_wan_ipv4", "192.0.2.45"), ("sensor.public_ip", "192.0.2.46"),
                ("sensor.myip", "192.0.2.47"), ("sensor.hotspot", "Heron Berth", "Hotspot network name"),
                ("sensor.phone_name", "Heron Lounge", "Phone Wi-Fi connection"),
                ("sensor.pixel_ip_v6_addresses", "2001:db8::44")]
        kept = [("sensor.phone_wifi_signal_strength", "-61"), ("sensor.phone_connection_type", "Wi-Fi"),
                ("binary_sensor.shore_power_connected", "on")]
        self.check(self.entities(*rows, *kept), [row[1] for row in rows], ["-61"])

    def test_h4_degrees_and_minutes_without_a_degree_mark(self):
        for spot in ("12 20.7 N 45 40.7 W", "12 20.7N, 045 40.7W", "N 12 20.741 W 045 40.735", "12 20 N / 45 40 W"):
            with self.subTest(spot):
                self.check(self.both(f"Slip at {spot} today."), [spot, "20.7", "40.7", "12 20", "45 40"], ["today"])
        for ordinary in ("25 Nm, 12 V 20 A", "8 10 N 12 14 Nm", "10 15 W oil"):
            with self.subTest(ordinary):
                self.assertEqual(ordinary, app.redact_coordinates(ordinary))

    def test_a_moon_time_value_on_both_paths(self):
        lookups = self.entities(("sensor.example_moon_rise", "2026-12-24T03:33:33Z"))["lookups"]
        built = context(local_docs=[], conversation=[], computed_answer="", ha_states={})
        built["current_telemetry"] = {"values": {"environment.moon.times.rise": "2026-12-24T03:33:33Z"},
                                      "units": {}, "freshness": {}}
        self.check({"lookups": lookups, "answer only": self.ask("openai", built)}, ["03:33:33"])

    def test_the_moon_times_are_places(self):
        for path in ("environment.moon.times.rise", "environment.moon.times.set", "sensor.moon_rise", "moonTimes"):
            self.assertTrue(app._agent_place_label(path), path)
        self.assertFalse(app._agent_place_label("environment.moon.phase"))


class IdentityTests(Both):
    def test_other_vessels_mmsi_goes_even_when_identity_is_shared(self):
        os.environ["BOAT_CHAT_SHARE_IDENTITY"] = "true"
        self.addCleanup(os.environ.__setitem__, "BOAT_CHAT_SHARE_IDENTITY", "false")
        sent = self.both(f"Raft with {OTHER_MMSI}, also 999 000 991. Ours is {MMSI}.")
        self.check(sent, [OTHER_MMSI, "999 000 991"], [MMSI])
        self.patch(get_ha_all_states=lambda: [ha_state("sensor.last_call", int(OTHER_MMSI))])
        built = context(local_docs=[], conversation=[], computed_answer="", ha_states={}, station=int(OTHER_MMSI))
        self.check({"lookups": self.lookup("ha_entities"), "answer only": self.ask("openai", built)}, [OTHER_MMSI])

    def test_a_junk_mmsi_from_ais_hides_nothing(self):
        junk = [{"name": "A", "mmsi": value} for value in (0, "1", "000000000")]
        self.patch(current_ais_context=lambda limit=20: {"targets": junk})
        self.assertEqual(set(), app._build_agent_seed()["vessel_mmsis"])

    def test_a_joined_form_of_a_two_word_name(self):
        self.check(self.both("Join ExampleLantern5G or example_lanterns_ap aboard."),
                   ["ExampleLantern", "example_lantern"], ["aboard"])

    def test_a_short_or_single_word_name_is_not_hunted_inside_words(self):
        for boat_name, text in (("Second Wind", "Check the second window seal."), ("Discovery", "Rediscovery log.")):
            facts = {"vessel": {"name": boat_name}}
            self.patch(BOAT_NAME=boat_name, load_boat_facts=lambda: json.loads(json.dumps(facts)),
                      get_signalk_self=lambda: {"name": boat_name})
            self.assertIn(text, self.documents(text))

    def test_entity_search_cannot_confirm_a_hidden_name(self):
        states = [ha_state("sensor.example_lantern_bilge", "0.2", f"{NAME} bilge"),
                  ha_state("sensor.example_haven_tide", "3", "Gauge"), ha_state("sensor.depth", "4")]
        self.patch(get_ha_all_states=lambda: [dict(row) for row in states])
        found = {term: self.run_tool("ha_entities", arguments={"search": term} if term else {})
                 for term in ("lantern", "zebra", "haven", "bilge", "")}
        self.assertEqual(0, found["lantern"]["data"]["matched_count"])
        self.assertEqual(1, found["bilge"]["data"]["matched_count"])
        self.assertEqual({"position" in result["withheld"] for result in found.values()}, {True})


class ClaudeSetupNoteTests(Both):
    def test_a_backup_answer_names_what_claude_cli_is_missing(self):
        os.environ["BOAT_CHAT_PROVIDER"] = "claude_cli"
        os.environ["BOAT_CHAT_FALLBACK_PROVIDER"] = "openai"
        for mode in ("off", "read"):
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = mode
            with mock.patch.object(app, "claude_cli_setup", lambda: None):
                answer = app.call_model("how is the boat?", context())
            self.assertIn("Provider note: primary claude_cli failed", answer)
            self.assertIn(app.CLAUDE_CLI_SETUP_MESSAGE.rstrip("."), answer)


class NotCheckedTests(Both):
    def test_m2_the_note_names_the_signal_k_fix_on_both_paths(self):
        self.patch(get_signalk_self=app.signalk_auth_required)
        fix = "sudo vesselstackctl signalk-token request"
        ctx = context()
        self.ask("openai", ctx)
        self.assertIn(fix, json.dumps(app.answer_experience(ctx)["evidence"]))
        result = self.run_tool("ha_entities", arguments={})
        self.assertIn(fix, agent_tools.to_json(result))
        final = {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
        environment = {"BOAT_CHAT_AGENT_TOOLS": "read",
                       "BOAT_CHAT_AGENT_DESTINATION": "openai_compatible https://model.example.test/v1",
                       "BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "example-model"}
        ctx = context()
        with mock.patch.dict(os.environ, environment), mock.patch.object(app, "_agent_post", lambda *a, **k: final):
            self.sent.clear()
            answer = app.call_provider("openai_compatible", "how is the boat?", ctx)
        self.assertIn("_agent", ctx, answer)
        self.assertIn(fix, json.dumps(app.answer_experience(ctx)["evidence"]))


class SeedReadTests(answers.Base):
    """The privacy read takes one bounded wait for all its sources."""
    LIMIT = 0.4

    def setUp(self):
        super().setUp()
        self.addCleanup(mock.patch.stopall)
        self.release = threading.Event()
        self.calls = []
        limit = mock.patch.object(app, "AGENT_SEED_SECONDS", self.LIMIT)
        limit.start()
        self.addCleanup(limit.stop)
        app._agent_seed_forget()
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        for thread in threading.enumerate():
            if thread.name.startswith("privacy-read"):
                thread.join(5)
        app._agent_seed_forget()

    def reading(self, name, value, hang=False, delay=0.0):
        def read(*args, **kwargs):
            self.calls.append(name)
            if hang:
                self.release.wait(10)
            time.sleep(delay)
            return json.loads(json.dumps(value))
        return read

    def sources(self, **options):
        self.boat(get_signalk_self=self.reading("self", answers.SIGNALK, **options),
                  current_ais_context=self.reading("vessels", answers.AIS, **options),
                  get_ha_all_states=self.reading("ha", answers.STATES, **options))

    def timed(self):
        started = time.monotonic()
        seed = app._build_agent_seed()
        return seed, time.monotonic() - started

    def readers(self):
        return [thread for thread in threading.enumerate() if thread.name.startswith("privacy-read")]

    def test_healthy_sources_are_read_at_once_every_time(self):
        self.sources(delay=0.15)
        for _ in range(2):
            seed, took = self.timed()
            self.assertTrue(seed["ok"])
            self.assertLess(took, 0.35)
        self.assertEqual(6, len(self.calls))
        self.assertIn("FERRY ONE", [target["name"] for target in seed["targets"]])

    def test_hanging_sources_share_one_limit_and_are_then_left_alone(self):
        self.sources(hang=True)
        seed, took = self.timed()
        self.assertFalse(seed["ok"])
        self.assertLess(took, self.LIMIT + 0.3)
        for _ in range(5):
            again, took = self.timed()
            self.assertFalse(again["ok"])
            self.assertLess(took, 0.2)
        self.assertEqual(3, len(self.calls))
        self.assertEqual(3, len(self.readers()))
        before = (seed["ok"], set(seed["names"]), list(seed["targets"]), set(seed["coordinates"]))
        self.release.set()
        for thread in self.readers():
            thread.join(5)
        self.assertEqual(before, (seed["ok"], seed["names"], seed["targets"], seed["coordinates"]))

    def test_a_timeout_is_forgotten_after_the_pause_and_nothing_old_is_reused(self):
        self.sources(hang=True)
        self.timed()
        self.release.set()
        for thread in self.readers():
            thread.join(5)
        self.sources()
        self.assertFalse(self.timed()[0]["ok"])  # still within the pause
        with mock.patch.object(app, "AGENT_SEED_PAUSE_SECONDS", 0):
            self.assertTrue(self.timed()[0]["ok"])
        mock.patch.object(app, "current_ais_context", lambda limit=20: {"error": "down", "targets": []}).start()
        seed = self.timed()[0]
        self.assertEqual((False, []), (seed["ok"], seed["targets"]))

    def test_a_refused_read_is_not_remembered_but_a_reported_timeout_is(self):
        for error, expected in (("HTTP Error 401", 2), ("<urlopen error timed out>", 1)):
            app._agent_seed_forget()
            self.calls.clear()
            self.sources()
            mock.patch.object(app, "get_signalk_self", self.reading("self", {"error": error})).start()
            self.timed()
            self.timed()
            self.assertEqual(expected, self.calls.count("self"), error)

    def test_a_slow_failure_that_is_not_a_timeout_is_not_remembered(self):
        self.sources()
        mock.patch.object(app, "get_signalk_self",
                          self.reading("self", {"error": "HTTP Error 500"}, delay=self.LIMIT * 0.75)).start()
        self.timed()
        self.timed()
        self.assertEqual(2, self.calls.count("self"))

    def test_two_questions_at_once_both_read(self):
        self.sources(delay=0.1)
        seeds = []
        threads = [threading.Thread(target=lambda: seeds.append(app._build_agent_seed())) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual([True, True], [seed["ok"] for seed in seeds])

    def test_the_shared_deadline_shortens_the_wait(self):
        self.sources(hang=True)
        with mock.patch.object(app, "AGENT_SEED_SECONDS", 8):
            token = app._HTTP_DEADLINE.set(time.monotonic() - 5)
            try:
                seed, took = self.timed()
            finally:
                app._HTTP_DEADLINE.reset(token)
        self.assertFalse(seed["ok"])
        self.assertLess(took, 1.5)
        self.assertEqual({}, app._AGENT_SEED_TIMED_OUT)  # one second is too short to call a source slow

    def test_trickling_sources_are_cut_off(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(16)
        self.addCleanup(server.close)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip(connection):
            with contextlib.suppress(OSError), connection:
                connection.recv(4096)
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 600\r\n\r\n")
                while not stop.wait(0.1):
                    connection.sendall(b" ")

        def accept():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=drip, args=(server.accept()[0],), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        self.boat(get_signalk_self=REAL["self"], current_ais_context=REAL["ais"], get_ha_all_states=REAL["ha"])
        with mock.patch.dict(os.environ, {"SIGNALK_URL": address, "HOME_ASSISTANT_URL": address}):
            seed, took = self.timed()
            self.assertFalse(seed["ok"])
            self.assertLess(took, self.LIMIT + 0.3)
            for thread in self.readers():
                thread.join(2)
            self.assertEqual([], self.readers())

    def test_a_caller_on_board_reads_nothing(self):
        with mock.patch.object(app, "_build_agent_seed", side_effect=AssertionError("privacy read")):
            os.environ["OLLAMA_HOST"] = "http://127.0.0.1:11434"
            mock.patch.object(app, "search_local_docs", lambda query, limit=8: []).start()
            for provider in ("local", "ollama"):
                self.run_tool("ha_entities", provider=provider, arguments={"search": "fuel"})
                self.run_tool("search_docs", provider=provider, arguments={"query": "x"})
            self.ask("ollama", env={"BOAT_CHAT_MODEL": "example-model"})


REAL = {"self": app.get_signalk_self, "ais": app.current_ais_context, "ha": app.get_ha_all_states}


if __name__ == "__main__":
    unittest.main()
