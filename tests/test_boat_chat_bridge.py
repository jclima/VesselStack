"""Fictional bridge and on-boat responses. No live service or port is used."""
import datetime as dt
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app
import telegram_bot


NOW = dt.datetime(2026, 12, 12, 14, 2, tzinfo=dt.timezone.utc)
NOTICE = "Some readings are shown only in Boat Chat on the boat."


def sample_context():
    return {
        "query_plan": {"signals": ["temperature", "shore_power", "position", "battery"]},
        "ha_telemetry": {"matched": [
            {"entity_id": "sensor.water_temperature", "friendly_name": "Example Marina water temperature",
             "state": "17.2", "unit": "°C", "last_updated": NOW.isoformat()},
            {"entity_id": "sensor.shore_power", "friendly_name": "Shore power pedestal",
             "state": "Example Marina slip 14"},
            {"entity_id": "binary_sensor.shore_power_connected", "friendly_name": "Shore power at Example Marina",
             "state": "on"},
        ]},
        "current_telemetry": {"values": {
            "navigation.position.latitude": 12.3456789123,  # public-tree: allow fictional fixture
            "navigation.position.longitude": -34.5678912345,  # public-tree: allow fictional fixture
            "electrical.batteries.2.voltage": 12.35,
        }, "units": {"electrical.batteries.2.voltage": "V"}},
    }


class BridgeTests(unittest.TestCase):
    def test_handler_keeps_full_evidence_only_on_boat(self):
        context = sample_context()
        handler = mock.Mock(path="/api/chat", headers={}, client_address=("192.0.2.1", 0))
        handler.needs_host_check.return_value = False
        handler.scoped_session_id.return_value = ""
        handler.read_json_body.return_value = {"message": "Check water temperature and shore power"}
        handler.safe_context.return_value = {}
        def post(bridge):
            handler.bridge_request.return_value = bridge
            app.BoatChatHandler.do_POST(handler)
            status, payload = handler.send_json.call_args.args
            self.assertEqual(200, status)
            return payload
        with mock.patch.object(app, "collect_context", return_value=context), \
             mock.patch.object(app, "generate_answer", return_value="Sample answer."), \
             mock.patch.object(app.session_store, "append_exchange"), \
             mock.patch.object(app.session_store, "record_request"):
            bridge, web = post(True), post(False)
        self.assertTrue(bridge["readings_withheld"])
        self.assertEqual(3, len(bridge["readings"]))
        self.assertIn("Water temperature: 17.2 °C, 2026-", bridge["readings"][0])
        self.assertIn("Shore power: on", bridge["readings"][1])
        self.assertNotRegex(json.dumps(bridge), r"Example Marina|slip 14|12\.345|34\.567|sensor\.")
        self.assertIn(NOTICE, telegram_bot.format_boat_response(bridge))
        evidence = str(web["experience"]["evidence"])
        for text in ("Example Marina water temperature: 62.96 F",
                     "Shore power pedestal: Example Marina slip 14",
                     "Shore power at Example Marina: on", "12.3456789123", "-34.5678912345", "12.35 V"):
            self.assertIn(text, evidence)

    def test_unsafe_only_does_not_claim_no_readings(self):
        context = {"query_plan": {"signals": ["shore_power"]},
                   "ha_states": {"binary_sensor.shore_power_connected": {"state": "Example Marina slip 14"}}}
        result = app.bridge_experience("Check shore power", context, "Check on board.", NOW)
        self.assertEqual([], result["readings"])
        self.assertTrue(result["readings_withheld"])
        rendered = telegram_bot.format_boat_response(result)
        self.assertIn(NOTICE, rendered)
        self.assertNotIn("No boat readings were used.", rendered)

    def test_question_gate_and_followups(self):
        questions = (
            "What are our coordinates?", "Which marina are we in?", "How far are we from the dock?",
            "Are we dragging?", "What port are we in?", "onde está o barco?", "Which vessel is closest?",
            "¿Dónde está el barco?", "Où est le bateau ?", "Wo ist das Boot?", "Dov’è la barca?",
            "Dove si trova la barca?", "Lat/long?", "My location?", "What is our position?",
            "Where is the boat?", "Harbor?", "Harbour?", "Which berth?", "Which slip?",
            "Mooring?", "At anchor?", "Drift?", "Distance?", "Nearest vessel?", "AIS?",
            "Which route?", "Next waypoint?", "Heading to Example Marina?", "How far to land?",
        )
        for message in questions:
            with self.subTest(message=message):
                self.assertTrue(app.question_needs_position(message, {}))
                result = app.bridge_experience(message, sample_context(), "Example Marina", NOW)
                self.assertEqual([], result["readings"])
                self.assertTrue(result["readings_withheld"])
                self.assertNotIn("Example Marina", str(result))
                self.assertIn("Boat location is available", result["answer"])
        context = {"query_plan": {"signals": ["ais"], "historical": True}}
        result = app.bridge_experience("Which vessel is closest?", context, "Example Marina", NOW)
        self.assertEqual([], result["experience"]["followups"])
        self.assertIsNone(telegram_bot.followup_keyboard(result))
        self.assertIn("Which vessel is closest?", app.answer_experience(context)["followups"])

    def test_effective_followup_inherits_location(self):
        history = [{"role": "user", "content": "Which marina are we in?"}]
        message = "And yesterday?"
        context = {"interpreted_question": app.effective_question(message, history)}
        self.assertTrue(app.question_needs_position(message, context))
        self.assertNotIn("Example Marina", str(app.bridge_experience(message, context, "Example Marina", NOW)))

    def test_health_and_briefing_keep_watch_details_on_the_boat(self):
        profile = {"battery_banks": [], "engines": [], "fuel_tanks": []}
        runtime = {"profile": profile, "legacy": False, "fingerprint": "sample", "diagnostic": None}
        for watch, safe in (("dock: clear, dock 12 ft", "Boat watch: clear."),
                            ("anchor: DRAGGING, drift 250 ft", "Boat watch needs attention. Details are in Boat Chat on the boat.")):
            for message in ("Is the boat OK?", "Give me a current boat status briefing"):
                with self.subTest(message=message, watch=watch), mock.patch.object(app.telemetry_cache, "status_history", return_value={}), \
                        mock.patch.object(app, "maintenance_state", return_value={"available": True, "overdue": 0}):
                    context = {"_profile_runtime": runtime, "question_type": app.classify_question(message),
                               "current_telemetry": {"values": {}, "active_notifications": {}}, "ha_states": {
                                   "sensor.boat_health_summary": {"state": "OK"},
                                   "sensor.boat_watch_summary": {"state": watch}}}
                    answer = app.generate_answer(message, context)
                    self.assertIn(watch, answer)
                    result = app.bridge_experience(message, context, answer, NOW)
                    self.assertIn(safe, result["answer"])
                    self.assertNotRegex(str(result).lower(), r"dock|anchor|dragging|drift|12 ft|250 ft")
                    self.assertTrue(result["readings_withheld"])

    def test_model_cannot_volunteer_watch_or_place_in_an_unrelated_answer(self):
        for text in ("You are at Example Marina slip 14.", "anchor: DRAGGING, drift 250 ft",
                     "Shore power at Example Marina: on", "dock: clear, dock 12 ft"):
            with self.subTest(text=text):
                reply = app.bridge_experience("How is the battery?", {}, text, NOW)
                self.assertNotRegex(str(reply), r"Marina|slip|dock|anchor|250 ft")

    def test_canonical_nonangle_rows_survive_numeric_coordinate_collisions(self):
        # A canonical 12.6 V reading is valid even when the boat's fictional
        # latitude is 12.64 N. Angles remain protected by the coordinate gate.
        context = sample_context()
        context["current_telemetry"]["values"]["navigation.position.latitude"] = 12.64
        context["current_telemetry"]["values"]["electrical.batteries.2.voltage"] = 12.6
        reply = app.bridge_experience("Battery at 12.6 V near 12.64 N?", context, "Check.", NOW)
        self.assertTrue(any("Battery 2 voltage: 12.6 V" in row for row in reply["readings"]))

        context["current_telemetry"]["values"]["environment.wind.angle"] = 12.64
        context["current_telemetry"]["values"]["navigation.position.latitude"] = 12.64
        context["current_telemetry"]["units"]["environment.wind.angle"] = "°"
        context["query_plan"] = {"signals": ["wind"]}
        reply = app.bridge_experience("Wind angle?", context, "Check.", NOW)
        self.assertEqual([], reply["readings"])
        self.assertTrue(reply["readings_withheld"])

        # Canonical non-angle values remain valid despite coordinate-shaped
        # numeric collisions, including after display conversion.
        for value in (12.35, 12.34567891234, -34.57, -34.5678912345):
            context = sample_context()
            context["query_plan"] = {"signals": ["battery"]}
            context["current_telemetry"]["values"]["electrical.batteries.2.voltage"] = value
            reply = app.bridge_experience("Battery?", context, "Check.", NOW)
            self.assertTrue(any("Battery 2 voltage" in row for row in reply["readings"]))
        context = {"query_plan": {"signals": ["temperature"]},
                   "current_telemetry": {"values": {"navigation.position.latitude": 12.345678,  # public-tree: allow fictional fixture
                                                   "environment.water.temperature": 12.35},
                                         "units": {"environment.water.temperature": "F"}}}
        with mock.patch.object(app.display_units, "preference", return_value="metric"):
            self.assertTrue(app.bridge_experience("Water temperature?", context, "Check.", NOW)["readings"])

    def test_no_signal_bridge_fallback_still_uses_allowlist(self):
        context = {"query_plan": {"signals": []}, "current_telemetry": {
            "values": {"electrical.batteries.house.voltage": 12.6,
                        "sensor.battery_house_voltage": "Dock is clear"},
            "units": {"electrical.batteries.house.voltage": "V",
                       "sensor.battery_house_voltage": "V"},
            "timestamps": {"electrical.batteries.house.voltage": NOW.isoformat()},
        }}
        result = app.build_bridge_context(context, {12.64})
        self.assertEqual(["Battery 1 voltage: 12.6 V, 2026-12-12 14:02 UTC"],
                         [row["reading"] for row in result[0]["readings"]])
        self.assertTrue(result[1])

    def test_free_prose_redacts_fictional_coordinate_from_prompt_and_answer(self):
        context = {"query_plan": {"signals": ["battery"]}, "current_telemetry": {
            "values": {"navigation.position.latitude": 12.64,
                        "electrical.batteries.house.voltage": 12.6},
            "units": {"electrical.batteries.house.voltage": "V"},
        }}
        result = app.bridge_experience(
            "What is the battery reading at 12.64 N?", context,
            "The battery is at 12.64 N.", NOW)
        self.assertNotIn("12.64 N", result["answer"])
        self.assertNotIn("12.6", result["answer"])
        self.assertIn("[location withheld]", result["answer"])
        self.assertTrue(any("Battery 1 voltage: 12.6 V" in row for row in result["readings"]))
