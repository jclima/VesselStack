import datetime as dt
import sys
import unittest
from unittest import mock
from pathlib import Path
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import status_model
import telemetry_cache
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_fixtures


class BoatChatOverviewTests(unittest.TestCase):
    def fresh(self, *, ha_states=None, values=None, profile=None, age=10):
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        values = values or {}
        return {
            "cache": {"age_seconds": age},
            "ha_states": ha_states if ha_states is not None else {},
            "current_telemetry": {
                "values": values,
                "timestamps": {key: now for key in values},
                "active_notifications": {},
            },
        }, profile or {"engines": [], "battery_banks": [], "fuel_tanks": [], "primary_battery_bank": None}

    def test_absent_entities_and_equipment_are_neutral_not_set_up(self):
        cached, profile = self.fresh()
        result = status_model.normalize(cached, profile)

        self.assertEqual("Not set up", result["cards"][1]["value"])
        self.assertEqual("neutral", result["cards"][1]["tone"])
        self.assertEqual("Not set up", result["cards"][2]["value"])
        self.assertEqual("neutral", result["cards"][2]["tone"])
        for card in result["cards"][3:]:
            self.assertEqual("Not set up", card["value"])
            self.assertEqual("neutral", card["tone"])
        self.assertFalse(result["attention"])
        self.assertEqual("Nothing is being checked yet", result["condition"])
        self.assertEqual(status_model.SETUP_GUIDANCE, result["setup_guidance"])

    def test_overview_setup_cards_are_identifiable_for_hidden_count(self):
        profile = {"engines": [], "battery_banks": [{"id": "house", "label": "House", "path": "electrical.batteries.house"}],
                   "fuel_tanks": [], "primary_battery_bank": "house"}
        cached, _ = self.fresh(profile=profile, values={
            "electrical.batteries.house.capacity.stateOfCharge": 82,
            "electrical.batteries.house.voltage": 12.8,
        }, ha_states={
            "sensor.boat_health_summary": {"state": "Not set up"},
            "sensor.boat_watch_summary": {"state": "Not set up"},
            "input_select.boat_watch_mode": {"state": "Not set up"},
            "binary_sensor.shore_power_connected": {"state": "Not set up"},
        })
        result = status_model.normalize(cached, profile)
        setup = [card for card in result["cards"] if card["value"] == "Not set up"]
        self.assertEqual(5, len(setup))
        self.assertEqual({"Boat", "Watch mode", "Charging", "Engine RPM", "Fuel tanks"}, {card["label"] for card in setup})
        self.assertEqual("Battery", next(card["label"] for card in result["cards"] if card["value"] != "Not set up"))

    def test_not_reporting_card_stays_visible_and_is_attention(self):
        profile = {"engines": [], "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
                   "fuel_tanks": [], "primary_battery_bank": "house"}
        cached, _ = self.fresh(profile=profile, values={"electrical.batteries.house.voltage": 12.8})
        cached["status_history_seen"] = {"battery:electrical.batteries.house.capacity.stateOfCharge": True}
        result = status_model.normalize(cached, profile)
        battery = next(card for card in result["cards"] if card["id"] == "battery")
        self.assertIn("Not reporting", battery["value"])
        self.assertNotEqual("Not set up", battery["value"])
        self.assertTrue(any(item["label"] == "Battery" for item in result["attention"]))

    def test_overview_reporting_card_has_no_attention_when_current(self):
        profile = {"engines": [], "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
                   "fuel_tanks": [], "primary_battery_bank": "house"}
        cached, _ = self.fresh(profile=profile, values={
            "electrical.batteries.house.capacity.stateOfCharge": 82,
            "electrical.batteries.house.voltage": 12.8,
        })
        result = status_model.normalize(cached, profile)
        self.assertEqual("current", result["freshness"])
        self.assertFalse(result["attention"])

    def test_legacy_bank_history_distinguishes_prior_reporting(self):
        cached, _ = self.fresh()
        runtime = {"legacy": True, "diagnostic": None, "fingerprint": "legacy",
                   "profile": {"engines": [], "battery_banks": [{"id": "shunt", "label": "Shunt", "path": "electrical.batteries.shunt"}],
                               "fuel_tanks": [], "primary_battery_bank": "shunt"}}
        with mock.patch.object(status_model.profile_runtime, "current", return_value=runtime):
            cached["power_history_seen"] = True
            seen = status_model.normalize(cached)
            battery = next(card for card in seen["cards"] if card["id"] == "battery")
            self.assertEqual("Not reporting", battery["value"])
            self.assertTrue(any(item["label"] == "Battery" for item in seen["attention"]))

            cached["power_history_seen"] = None
            unavailable = status_model.normalize(cached)
            battery = next(card for card in unavailable["cards"] if card["id"] == "battery")
            self.assertEqual("Not reporting", battery["value"])
            self.assertEqual("Finish your boat profile so Boat Chat knows which battery to check.", battery["note"])
            self.assertEqual("neutral", battery["tone"])
            self.assertEqual("Nothing is being checked yet", unavailable["condition"])

    def test_power_history_is_profile_matched_and_zero_is_real_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "power.sqlite"
            telemetry_cache.put_power_observation(
                shore_power_state="off", port_rpm=0, starboard_rpm=0,
                battery_power_w=0, battery_current_a=0, battery_voltage_v=0,
                battery_soc_pct=0, observed_at=100, profile_fingerprint="profile-a", path=path,
            )
            self.assertTrue(telemetry_cache.prior_power_observation(path, "profile-a"))
            self.assertFalse(telemetry_cache.prior_power_observation(path, "profile-b"))
        self.assertIsNone(telemetry_cache.prior_power_observation(Path(directory) / "missing.sqlite", "profile-a"))

    def test_generate_answer_health_setup_is_deterministic_for_missing_token_and_404s(self):
        import app
        cases = [
            {},
            {"sensor.boat_health_summary": {"error": "Home Assistant needs an API token"}},
            {"sensor.boat_health_summary": {"error": "HTTP Error 404: Not Found"},
             "sensor.boat_watch_summary": {"error": "HTTP Error 404: Not Found"}},
        ]
        for ha_states in cases:
            context = {"question_type": {"health": True}, "answer_mode": "explain",
                       "ha_states": ha_states,
                       "current_telemetry": {"values": {}, "timestamps": {}, "active_notifications": {}}}
            with self.subTest(ha_states=ha_states), \
                 mock.patch.object(app, "load_auth_headers", return_value={}), \
                 mock.patch.object(app.telemetry_cache, "prior_power_observation", return_value=None), \
                 mock.patch.object(app.telemetry_cache, "last_cached_status", return_value=None), \
                 mock.patch.object(app, "maintenance_state", return_value={"available": True, "overdue": 0}), \
                 mock.patch.object(app, "call_model", side_effect=AssertionError("model must not run")):
                answer = app.generate_answer("Is the boat OK?", context)
            self.assertIn("Nothing is being checked yet", answer)
            self.assertIn("Open Boat data in the Control Panel to get started.", answer)

    def test_live_health_uses_matching_cached_battery_path_but_not_mismatched_profile(self):
        import app
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            summary_db = root / "memory.sqlite"
            power_db = root / "power.sqlite"
            with mock.patch.object(app.memory_index, "db_path", return_value=summary_db), \
                 mock.patch.object(telemetry_cache, "power_db_path", return_value=power_db), \
                 mock.patch.object(app, "load_auth_headers", return_value={}):
                with app.profile_runtime.scope(root=root) as runtime:
                    cached = {"profile_fingerprint": runtime["fingerprint"],
                              "current_telemetry": {"values": {"electrical.batteries.shunt.voltage": 12.4}}}
                    telemetry_cache.put_summary("latest_context", "boat_status", cached, path=summary_db)
                    context = {"question_type": {"health": True}, "ha_states": {},
                               "current_telemetry": {"values": {}, "timestamps": {}}}
                    answer = app.generate_answer("Is the boat OK?", context)
                    self.assertIn("Battery", answer)
                    self.assertIn("Status incomplete", answer)

                    telemetry_cache.put_summary("latest_context", "boat_status",
                                                {**cached, "profile_fingerprint": "wrong-profile"}, path=summary_db)
                    answer = app.generate_answer("Is the boat OK?", context)
                    self.assertNotIn("Battery: This reading is missing or old", answer)

    def test_explicit_profile_with_fresh_missing_bank_values_needs_attention(self):
        profile = {"engines": [], "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
                   "fuel_tanks": [], "primary_battery_bank": "house"}
        cached, _ = self.fresh(profile=profile)
        result = status_model.normalize(cached, profile)
        battery = next(card for card in result["cards"] if card["id"] == "battery")
        self.assertEqual("unknown", battery["tone"])
        self.assertTrue(any(item["label"] == "Battery" for item in result["attention"]))

    def test_verified_never_seen_legacy_bank_stays_neutral_not_set_up(self):
        cached, _ = self.fresh()
        runtime = {"legacy": True, "diagnostic": None, "fingerprint": "legacy",
                   "profile": {"engines": [], "battery_banks": [{"id": "shunt", "label": "Shunt", "path": "electrical.batteries.shunt"}],
                               "fuel_tanks": [], "primary_battery_bank": "shunt"}}
        cached["power_history_seen"] = False
        with mock.patch.object(status_model.profile_runtime, "current", return_value=runtime):
            result = status_model.normalize(cached)
        battery = next(card for card in result["cards"] if card["id"] == "battery")
        self.assertEqual("Not set up", battery["value"])
        self.assertEqual("neutral", battery["tone"])
        self.assertFalse(result["attention"])

    def test_404_entities_remain_neutral_when_snapshot_is_old(self):
        cached, profile = self.fresh(age=1801)
        cached["ha_states"] = {
            "sensor.boat_health_summary": {"error": "HTTP Error 404: Not Found"},
            "sensor.boat_watch_summary": {"error": "HTTP Error 404: Not Found"},
            "input_select.boat_watch_mode": {"error": "HTTP Error 404: Not Found"},
            "binary_sensor.shore_power_connected": {"error": "HTTP Error 404: Not Found"},
        }
        result = status_model.normalize(cached, profile)
        self.assertEqual("neutral", result["alerts"][0]["severity"])
        self.assertEqual("neutral", result["alerts"][1]["severity"])
        self.assertFalse(result["attention"])

    def test_configured_stale_readings_need_attention(self):
        cached, profile = self.fresh(
            age=1801,
            ha_states={
                "sensor.boat_health_summary": {"state": "OK"},
                "sensor.boat_watch_summary": {"state": "Dock: clear"},
                "input_select.boat_watch_mode": {"state": "Dock"},
                "binary_sensor.shore_power_connected": {"state": "off"},
            },
            profile={
                "engines": [],
                "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
                "fuel_tanks": [],
                "primary_battery_bank": "house",
            },
        )
        result = status_model.normalize(cached, profile)
        battery = next(card for card in result["cards"] if card["id"] == "battery")
        self.assertEqual("unknown", battery["tone"])
        self.assertTrue(any(item["label"] == "Battery" for item in result["attention"]))

    def test_engine_off_does_not_warn_and_prompt_uses_profile(self):
        profile = {
            "engines": [{"id": "port", "label": "Port", "path": "propulsion.port"}],
            "battery_banks": [],
            "fuel_tanks": [],
            "primary_battery_bank": None,
        }
        cached, _ = self.fresh(
            age=1801,
            ha_states={
                "sensor.boat_health_summary": {"state": "OK"},
                "sensor.boat_watch_summary": {"state": "Dock: clear"},
                "input_select.boat_watch_mode": {"state": "Dock"},
                "binary_sensor.shore_power_connected": {"state": "off"},
            },
            values={"propulsion.port.revolutions": 0},
        )
        result = status_model.normalize(cached, profile)
        engines = next(card for card in result["cards"] if card["id"] == "engines")
        self.assertEqual("unknown", engines["tone"])
        self.assertFalse(any(item["label"] == engines["label"] for item in result["attention"]))
        self.assertIn("Port", engines["prompt"])

    def test_missing_gateway_at_dock_does_not_imply_zero_or_normal(self):
        cached, profile = self.fresh(ha_states={"input_select.boat_watch_mode": {"state": "Dock"}})
        profile["engines"] = [{"id": "main", "path": "propulsion.main"}]
        result = status_model.normalize(cached, profile)
        self.assertFalse(result["attention"])
        self.assertEqual("Not reporting", result["cards"][4]["value"])
        self.assertEqual("unknown", result["cards"][4]["tone"])

    def test_previously_reporting_engine_at_dock_is_distinct_from_zero(self):
        path = "propulsion.main.revolutions"
        cached, profile = self.fresh(ha_states={"input_select.boat_watch_mode": {"state": "Dock"}})
        profile["engines"] = [{"id": "main", "path": "propulsion.main"}]
        cached["status_history_seen"] = {"engines:" + path: True}
        result = status_model.normalize(cached, profile)
        self.assertEqual(1, result["unavailable_count"])
        self.assertEqual("Not reporting", result["attention"][0]["value"])
        cached["current_telemetry"] = {"values": {path: 0}, "timestamps": {path: dt.datetime.now(dt.timezone.utc).isoformat()},
                                       "active_notifications": {}}
        self.assertFalse(status_model.normalize(cached, profile)["attention"])

    def test_optional_home_assistant_and_legacy_defaults_are_not_equipment(self):
        cached, _ = self.fresh(ha_states={"sensor.boat_health_summary": {"error": "unauthorized"},
                                          "input_boolean.underway_mode": {"state": "off"}})
        cached["source_availability"] = {"home_assistant_configured": False}
        result = status_model.normalize(cached)
        self.assertFalse(result["attention"])
        self.assertTrue(all(c["tone"] == "neutral" for c in result["cards"]))
        cached["source_availability"]["home_assistant_configured"] = True
        self.assertEqual(1, status_model.normalize(cached)["unavailable_count"])

    def test_no_cache_keeps_unknown_incomplete_state(self):
        result = status_model.normalize({})
        self.assertEqual("Status incomplete", result["condition"])
        self.assertTrue(all(item["severity"] == "unknown" for item in result["alerts"]))

    def test_boat_ok_off_is_attention_even_when_health_summary_is_missing(self):
        cached, _ = self.fresh(ha_states={
            "binary_sensor.boat_ok": {"state": "off"},
            "sensor.boat_health_summary": {"error": "HTTP Error 404: Not Found"},
        })
        cached["source_availability"] = {"home_assistant_configured": True}
        result = status_model.normalize(cached)
        self.assertEqual("Needs attention", result["condition"])
        self.assertTrue(any(item["label"] == "Boat health" for item in result["attention"]))

    def test_configured_empty_home_assistant_is_incomplete_not_nothing_checked(self):
        cached, _ = self.fresh(ha_states={})
        cached["source_availability"] = {"home_assistant_configured": True}
        result = status_model.normalize(cached)
        self.assertEqual("Status incomplete", result["condition"])
        self.assertIn("Home Assistant is not answering", [item["reason"] for item in result["attention"]])

    def test_unreachable_boat_ok_is_not_ignored_with_a_missing_summary(self):
        cached, profile = self.fresh(ha_states={
            "binary_sensor.boat_ok": {"error": "timeout"},
            "sensor.boat_health_summary": {"error": "HTTP Error 404: Not Found"},
        })
        result = status_model.normalize(cached, profile)
        self.assertEqual("Status incomplete", result["condition"])
        self.assertEqual("unknown", result["cards"][0]["tone"])
        self.assertTrue(result["attention"])

    def test_prior_reporting_marks_stopped_equipment_without_inventing_values(self):
        profile = {
            "engines": [{"id": "main", "path": "propulsion.main"}],
            "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
            "fuel_tanks": [{"id": "fuel", "path": "tanks.fuel.0"}, {"id": "reserve", "path": "tanks.fuel.1"}],
            "primary_battery_bank": "house",
        }
        cached, _ = self.fresh(profile=profile, ha_states={
            "input_select.boat_watch_mode": {"state": "Away"},
            "input_boolean.underway_mode": {"state": "on"},
        })
        cached["status_history_seen"] = status_model.reported_equipment({"values": {
            "propulsion.main.revolutions": 900, "electrical.batteries.house.voltage": 12.4,
            "tanks.fuel.0.currentLevel": 0, "tanks.fuel.1.currentLevel": 54,
        }}, {"binary_sensor.shore_power_connected": {"state": "off"},
             "binary_sensor.bilge": {"state": "off"}}, profile, "binary_sensor.bilge")
        cached["bilge_entity"] = "binary_sensor.bilge"
        result = status_model.normalize(cached, profile)
        cards = {card["id"]: card for card in result["cards"]}
        self.assertEqual("Not reporting", cards["battery"]["value"])
        self.assertEqual("Not reporting", cards["engines"]["value"])
        self.assertEqual("Not reporting", cards["fuel"]["value"])
        self.assertTrue(any(item["label"] == "Bilge" for item in result["attention"]))

    def test_old_tank_value_is_not_current_and_a_removed_bilge_setting_stays_off(self):
        path = "tanks.fuel.0.currentLevel"
        cached, profile = self.fresh(values={path: 40})
        profile["fuel_tanks"] = [{"path": "tanks.fuel.0"}]
        cached["current_telemetry"]["timestamps"][path] = "2020-01-01T00:00:00Z"
        cached["status_history_seen"] = {"fuel:" + path: True, "bilge:binary_sensor.bilge": True}
        result = status_model.normalize(cached, profile)
        self.assertEqual(["Not reporting"], [item["value"] for item in result["attention"]])
        self.assertIn("Fuel", result["attention"][0]["label"])

    def test_upgrade_uses_previous_matching_snapshot_before_it_is_replaced(self):
        import app
        import telemetry_indexer
        runtime = {"fingerprint": "sample", "legacy": False, "profile": {
            "fuel_tanks": [{"path": "tanks.fuel.0"}],
        }}
        previous = {"profile_fingerprint": "sample", "current_telemetry": {
            "values": {"tanks.fuel.0.currentLevel": 0},
        }}
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(telemetry_cache.memory_index, "db_path", return_value=Path(directory) / "sample.sqlite"):
            owner_fixtures.isolate(self, directory)
            telemetry_cache.put_summary("latest_context", "boat_status", previous)
            live = app.status_snapshot({"question_type": {"health": True}}, runtime)
            self.assertTrue(live["status_history_seen"]["fuel:tanks.fuel.0.currentLevel"])
            self.assertEqual({}, telemetry_cache.status_history("sample"))
            telemetry_indexer._record_status_history(runtime, {"values": {}}, {})
            self.assertTrue(telemetry_cache.status_history("sample")["fuel:tanks.fuel.0.currentLevel"])

    def test_status_collection_includes_non_fuel_tank_levels(self):
        import app
        sample = {"tanks": {"freshWater": {"0": {"currentLevel": {"value": 0.5}}}}}
        with mock.patch.object(app, "get_signalk_self", return_value=sample):
            snapshot = app.current_telemetry_snapshot("Is the boat OK?", include_status=True)
        self.assertEqual(50, snapshot["values"]["tanks.freshWater.0.currentLevel"])

    def test_profile_scoped_history_survives_refresh_and_marks_individual_senders(self):
        import app
        import telemetry_indexer
        profile = {
            "engines": [{"id": "port", "path": "propulsion.port"}, {"id": "starboard", "path": "propulsion.starboard"}],
            "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
            "fuel_tanks": [{"id": "fuel", "path": "tanks.fuel.0"}, {"id": "reserve", "path": "tanks.fuel.1"}],
            "primary_battery_bank": "house",
        }
        runtime = {"legacy": True, "fingerprint": "profile-a", "diagnostic": None, "profile": profile}
        first = {"values": {
            "propulsion.port.revolutions": 0, "propulsion.starboard.revolutions": 900,
            "electrical.batteries.house.voltage": 12.4, "electrical.batteries.house.capacity.stateOfCharge": 0,
            "tanks.fuel.0.currentLevel": 55, "tanks.fuel.1.currentLevel": 0, "tanks.freshWater.0.currentLevel": 80,
        }}
        second = {"values": {
            "propulsion.starboard.revolutions": 0, "electrical.batteries.house.voltage": 12.3,
            "tanks.fuel.0.currentLevel": 54,
        }}
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "status.sqlite"
            owner_fixtures.isolate(self, directory)
            with mock.patch.object(telemetry_cache.memory_index, "db_path", return_value=db), \
                 mock.patch.object(telemetry_indexer.app, "setting_value", return_value="binary_sensor.bilge"), \
                 mock.patch.object(app.profile_runtime, "current", return_value=runtime):
                telemetry_indexer._record_status_history(runtime, first, {
                    "binary_sensor.shore_power_connected": {"state": "on"},
                    "binary_sensor.bilge": {"state": "off"},
                })
                telemetry_indexer._record_status_history(runtime, second, {
                    "binary_sensor.shore_power_connected": {"error": "timeout"},
                    "binary_sensor.bilge": {"error": "timeout"},
                })
                cached = {"profile_fingerprint": "profile-a", "cache": {"age_seconds": 10},
                          "current_telemetry": second, "ha_states": {"input_boolean.underway_mode": {"state": "on"}},
                          "source_availability": {"home_assistant_configured": True},
                          "bilge_entity": "binary_sensor.bilge"}
                snapshot = app.status_snapshot(cached, runtime)
                result = status_model.normalize(snapshot)
                cards = {card["id"]: card for card in result["cards"]}
                self.assertIn("Not reporting", cards["engines"]["value"])
                self.assertEqual("54 % / Not reporting", cards["fuel"]["value"])
                self.assertIn(cards["engines"]["label"], [item["label"] for item in result["attention"]])
                self.assertIn(cards["fuel"]["label"], [item["label"] for item in result["attention"]])
                self.assertTrue(any(item["label"] == "Fresh water tank 1" for item in result["attention"]))
                self.assertTrue(any(item["label"] == "Bilge" for item in result["attention"]))
                self.assertTrue(any(item["label"] == "Charging" for item in result["attention"]))
                other = {**runtime, "fingerprint": "profile-b"}
                self.assertEqual({}, telemetry_cache.status_history("profile-b"))
                self.assertNotIn("status_history_seen", app.status_snapshot(cached, other))

    def test_cards_use_owner_facing_single_equipment_labels_and_units(self):
        profile = {
            "engines": [{"id": "main", "label": "Main engine", "path": "propulsion.main"}],
            "battery_banks": [{"id": "house", "label": "House", "path": "electrical.batteries.house"}],
            "fuel_tanks": [{"id": "fuel", "label": "Fuel", "path": "tanks.fuel.0"}],
            "primary_battery_bank": "house",
        }
        profile["battery_banks"].append({"id": "start", "label": "Engine start", "path": "electrical.batteries.start"})
        cached, _ = self.fresh(profile=profile, values={
            "electrical.batteries.house.capacity.stateOfCharge": 82,
            "electrical.batteries.house.voltage": 12.8,
            "electrical.batteries.start.capacity.stateOfCharge": 95,
            "electrical.batteries.start.voltage": 12.6,
            "propulsion.main.revolutions": 0,
            "tanks.fuel.0.currentLevel": 64,
        })
        cards = {card["id"]: card for card in status_model.normalize(cached, profile)["cards"]}
        self.assertEqual("House 82 % · 12.80 V\nEngine start 95 % · 12.60 V", cards["battery"]["value"])
        self.assertEqual("Main engine", cards["engines"]["label"])
        self.assertEqual("0 rpm · stopped", cards["engines"]["value"])
        self.assertEqual("Fuel", cards["fuel"]["label"])
        self.assertEqual("64 %", cards["fuel"]["value"])

    def test_snapshot_normalizes_signal_k_ratios_before_cards_consume_them(self):
        import app
        sample = {
            "electrical": {"batteries": {"house": {
                "capacity": {"stateOfCharge": {"value": 0.82}},
                "voltage": {"value": 12.8},
            }}},
            "propulsion": {"main": {"revolutions": {"value": 30}}},
            "tanks": {"fuel": {"0": {"currentLevel": {"value": 0.64}}}},
        }
        runtime = {"profile": {
            "engines": [{"id": "main", "path": "propulsion.main"}],
            "battery_banks": [{"id": "house", "path": "electrical.batteries.house"}],
            "fuel_tanks": [{"id": "fuel", "path": "tanks.fuel.0"}],
            "primary_battery_bank": "house",
        }, "fingerprint": "test", "legacy": False}
        with mock.patch.object(app, "get_signalk_self", return_value=sample), \
             mock.patch.object(app.profile_runtime, "current", return_value=runtime):
            snapshot = app.current_telemetry_snapshot(include_status=True)
        self.assertEqual(82, snapshot["values"]["electrical.batteries.house.capacity.stateOfCharge"])
        self.assertEqual(64, snapshot["values"]["tanks.fuel.0.currentLevel"])
        self.assertEqual(1800, snapshot["values"]["propulsion.main.revolutions"])
        cached, profile = self.fresh(values=snapshot["values"], profile=runtime["profile"])
        cards = {card["id"]: card for card in status_model.normalize(cached, profile)["cards"]}
        self.assertEqual("64 %", cards["fuel"]["value"])
        self.assertEqual("1,800 rpm", cards["engines"]["value"])


if __name__ == "__main__":
    unittest.main()
