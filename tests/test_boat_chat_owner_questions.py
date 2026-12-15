"""Fictional owner-question routing regressions for Boat Chat."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app
import query_planner


class OwnerQuestionRoutingTests(unittest.TestCase):
    def test_port_engine_questions_are_not_location_questions(self):
        for message in (
            "What is the port engine temperature?",
            "How is the port engine?",
            "Compare port and starboard engine RPM",
            "How much fuel is left?",
            "What is the fuel level?",
            "How much water is in the tank?",
            "How is the boat watch?",
            "How is dock power?",
            "How are the dock lines?",
        ):
            with self.subTest(message=message):
                kind = app.classify_question(message)
                context = {"question_type": kind, "query_plan": kind["query_plan"]}
                self.assertFalse(app.question_needs_position(message, context))
                with mock.patch.object(app, "generate_answer", return_value=f"Reading answer for {message}."):
                    result = app.bridge_experience(message, context, None)
                self.assertIn("Reading answer", result["answer"])

    def test_real_location_phrases_still_withhold(self):
        for message in ("Which port are we in?", "Where is the boat?", "Which marina are we in?"):
            with self.subTest(message=message):
                kind = app.classify_question(message)
                self.assertTrue(app.question_needs_position(message, {"question_type": kind, "query_plan": kind["query_plan"]}))

    def test_planner_owner_phrases(self):
        expected = {
            "How much fuel is left?": "fuel_level",
            "What is the fuel level?": "fuel_level",
            "How much water is in the tank?": "tank",
            "Fresh water?": "tank",
            "How is the starter bank?": "battery",
            "Check the bilges": "bilge",
            "Is the outboard running?": "engine",
            "Are we plugged in?": "shore_power",
            "How is dock power?": "shore_power",
        }
        for message, signal in expected.items():
            with self.subTest(message=message):
                self.assertIn(signal, query_planner.detect_signals(message))

    def test_fuel_and_water_questions_capture_real_signal_k_readings(self):
        captured = []

        def answer(_message, safe):
            captured.append(safe["readings"])
            return "The requested reading is available."

        values = {
            "tanks.fuel.0.currentLevel": 63,
            "tanks.freshWater.0.currentLevel": 71,
        }
        context_base = {
            "current_telemetry": {"values": values, "units": {
                "tanks.fuel.0.currentLevel": "%",
                "tanks.freshWater.0.currentLevel": "%",
            }},
        }
        for message, expected in (
            ("How much fuel is left?", "Fuel tank 1"),
            ("What is the fuel level?", "Fuel tank 1"),
            ("How much water is in the tank?", "Fresh water tank 1"),
        ):
            with self.subTest(message=message):
                kind = app.classify_question(message)
                context = {**context_base, "question_type": kind, "query_plan": kind["query_plan"]}
                with mock.patch.object(app, "generate_answer", side_effect=answer):
                    app.bridge_experience(message, context, None)
                self.assertTrue(any(expected in row["reading"] for row in captured[-1]), captured[-1])

    def test_bridge_watch_attention_uses_false_ha_watch_status(self):
        message = "Check the battery"
        kind = app.classify_question(message)
        runtime = {"profile": {"battery_banks": [], "engines": [], "fuel_tanks": []},
                   "legacy": False, "fingerprint": "fictional-test", "diagnostic": None}
        context = {
            "question_type": kind,
            "query_plan": kind["query_plan"],
            "_profile_runtime": runtime,
            "current_telemetry": {"values": {}},
            "ha_states": {"sensor.boat_watch_summary": {"state": "DRAGGING"}},
        }
        with mock.patch.object(app, "generate_answer", return_value="The boat watch needs attention.") as generated:
            result = app.bridge_experience(message, context, None)
        self.assertFalse(generated.call_args.args[1]["watch_ok"])
        self.assertEqual("The boat watch needs attention.", result["answer"])

    def test_trip_summary_is_deterministic_and_does_not_intercept_readings(self):
        for message in (
            "Show the last trip",
            "What happened during the last trip?",
            "summarize my last trip",
            "trip summary",
            "Give me a detailed report for the last trip",
            "Review my last trip",
            "Give me a summary of our last trip",
            "Summarize the last trip",
            "Last trip summary",
        ):
            with self.subTest(message=message), mock.patch.object(app, "generate_answer", side_effect=AssertionError("model must not run")):
                kind = app.classify_question(message)
                self.assertEqual(
                    "Trip summaries are available in Boat Chat on the boat.",
                    app.bridge_experience(message, {"question_type": kind, "query_plan": kind["query_plan"]}, None)["answer"],
                )
        with mock.patch.object(app, "call_provider", return_value="Reading answer"):
            self.assertEqual("Reading answer", app.call_model("What was fuel during the last trip?", {}))

    def test_fallback_success_uses_short_backup_note(self):
        with mock.patch.object(app, "configured_provider", return_value="primary"), \
             mock.patch.object(app, "configured_fallback_provider", return_value="backup"), \
             mock.patch.object(app, "call_provider", side_effect=[app.ModelCallError("primary failed"), "Backup answer"]), \
             mock.patch.object(app, "daily_budget_exhausted", return_value=0):
            result = app.call_model("How is the battery?", {"_bridge": True})
        self.assertEqual("Backup answer\n\nA backup answer service was used.", result)


if __name__ == "__main__":
    unittest.main()
