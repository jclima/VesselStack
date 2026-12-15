"""Fictional coordinate redaction tests for Boat Chat."""
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app


class CoordinateRedactionTests(unittest.TestCase):
    def test_coordinate_formats_are_redacted(self):
        for text in ("N 12 20.741 W 034 34.073", "12,345678;-34,567891", "12.35N 34.57W",
                     "12 deg 20.7 min N", "12 deg 20.7 min", "N 12° 20′ 44″ W 034° 34′ 04″",
                     "12 20.741 N 034 34.073 W", "12 degrees 20 minutes 44 seconds",
                     "[-122.4, 37.8]", "12.35 -34.57", "12.35.", "12,35.", "12.345678912345."):
            with self.subTest(text=text):
                context = {"query_plan": {"signals": ["temperature"]},
                           "current_telemetry": {"values": {"navigation.position.latitude": 12.3456789123}},  # public-tree: allow fictional fixture
                           "ha_states": {"sensor.water_temperature": {"state": text,
                                         "attributes": {"unit_of_measurement": "°C"}}}}
                reply = app.bridge_experience("Temperature?", context, text, dt.datetime.now(dt.timezone.utc))
                self.assertNotRegex(reply["answer"], r"\d")
                self.assertIn("[location withheld]", reply["answer"])
                self.assertEqual([], reply["readings"])
                self.assertTrue(reply["readings_withheld"])

    def test_degrees_minutes_words_and_dms_are_redacted(self):
        text = "12 deg 20.7 min N and 12° 20' 44\" N"
        self.assertEqual("[location withheld] and [location withheld]", app.redact_coordinates(text))

    def test_decimal_pairs_work_in_either_order_and_before_punctuation(self):
        for text in ("12.35, -34.57.", "[-122.4, 37.8]."):
            self.assertNotIn("12.35", app.redact_coordinates(text))
            self.assertNotIn("37.8", app.redact_coordinates(text))

    def test_integer_pairs_and_ordinary_values_survive(self):
        text = "2026,12; 12.6 V; 34 %"
        self.assertEqual(text, app.redact_coordinates(text))

    def test_reading_sentences_and_unit_letters_survive(self):
        for text in ("Battery power is 120 W.", "Battery 2 12.6 V", "Engine 1 87.5 °C",
                     "Tank 2 62.5 %", "updated 5 s ago", "Battery 2 -12.6 A",
                     "Force 12 N", "Power 12.35 W", "5 S", "2 E", "12.34 34.56"):
            with self.subTest(text=text):
                self.assertEqual(text, app.redact_coordinates(text))

    def test_directed_positions_and_plus_codes(self):
        for text in ("12.3457N034.5679W", "12.3457°N034.5679°W", "34.57 west", "12.35 north",
                     "12.3°N", "12.35° 34.57°", "12.345 34.567", "12.345 N", "2C3Q4V5M+6H",
                     "4V5M+6H", "2C3Q4V5M+6H2V"):
            with self.subTest(text=text):
                self.assertEqual("[location withheld]", app.redact_coordinates(text))

    def test_known_unsigned_truncated_and_rounded_coordinates(self):
        known = {"12.345678", "-34.567891"}
        for text in ("12.3", "12.34", "12.35", "34.5", "34.6", "34.56", "34.57", "-34.56", "34,56"):
            with self.subTest(text=text):
                self.assertTrue(app.matches_known_coordinate(text, known))
                self.assertEqual("[location withheld]", app.redact_coordinates(text, known))
        self.assertFalse(app.matches_known_coordinate("35.56", known))
        self.assertFalse(app.matches_known_coordinate("12.6", known))

    def test_known_coordinate_numbers_match_to_two_decimals(self):
        known = {"12.345678", "-122.4"}
        self.assertTrue(app.matches_known_coordinate("12.35", known))
        self.assertTrue(app.matches_known_coordinate("12.346", known))
        self.assertTrue(app.matches_known_coordinate("-122.40", known))
        self.assertIn("[location withheld]", app.redact_coordinates("12.35 and -122.4.", known))

    def test_bridge_redacts_answer_and_readings_but_keeps_on_boat_evidence(self):
        context = {
            "query_plan": {"signals": ["battery"]},
            "current_telemetry": {"values": {
                "navigation.position.latitude": 12.345678,  # public-tree: allow fictional fixture
                "navigation.position.longitude": -34.567891,  # public-tree: allow fictional fixture
                "electrical.batteries.house.voltage": 12.6,
            }, "units": {"electrical.batteries.house.voltage": "V"}},
        }
        reply = app.bridge_experience(
            "Battery?", context,
            "Battery 12.6 V at 12.345678, -34.567891.",
            dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc),
        )
        rendered = str(reply)
        self.assertNotIn("12.345678", rendered)
        self.assertNotIn("-34.567891", rendered)
        self.assertIn("12.6 V", rendered)
        on_boat = str(app.answer_experience(context)["evidence"])
        self.assertIn("12.6", on_boat)


if __name__ == "__main__":
    unittest.main()
