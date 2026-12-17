import importlib.util
import pathlib
import sys
import unittest
import os
from unittest import mock


ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
spec = importlib.util.spec_from_file_location("history_units_app", ROOT / "boat-chat" / "app.py")
APP = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(APP)


class HistoryUnitComparisonTests(unittest.TestCase):
    def test_explicit_temperature_threshold_converts_mixed_celsius_and_fahrenheit(self):
        rows = [
            {"_time": "a", "_measurement": "sensor.celsius", "_value": "20"},
            {"_time": "b", "_measurement": "sensor.celsius", "_value": "30"},
        ]
        analysis = APP.analyze_history_rows(
            "temperature above 68 Fahrenheit", rows, ["sensor.celsius"], 1, {"sensor.celsius": "°C"}
        )
        self.assertEqual(analysis["threshold_analysis"][0]["matching_samples"], 1)
        self.assertEqual(analysis["threshold_analysis"][0]["threshold_unit"], "°F")

    def test_explicit_aliases_and_unsupported_units(self):
        rows = [{"_time": "a", "_measurement": "sensor.depth", "_value": "10"}]
        metres = APP.analyze_history_rows(
            "depth above 2 metres", rows, ["sensor.depth"], 1, {"sensor.depth": "ft"}
        )
        self.assertEqual(metres["threshold_analysis"][0]["threshold_unit"], "m")
        unsupported = APP.analyze_history_rows(
            "temperature above 273 kelvin", rows, ["sensor.depth"], 1, {"sensor.depth": "ft"}
        )
        self.assertEqual(unsupported["threshold_analysis"], [])
        for message in ("depth above 3.5in", "depth above 3.5 fathoms", "depth above 3 km", "depth above 3 m/s"):
            self.assertEqual(
                APP.analyze_history_rows(message, rows, ["sensor.depth"], 1, {"sensor.depth": "ft"})["threshold_analysis"],
                [],
                message,
            )

    def test_inches_are_not_confused_with_time_context_and_spaced_degree_units_work(self):
        rows = [{"_time": "a", "_measurement": "sensor.depth", "_value": "10"}]
        self.assertEqual(
            APP.analyze_history_rows("depth above 3.5 in", rows, ["sensor.depth"], 1, {"sensor.depth": "ft"})["threshold_analysis"],
            [],
        )
        temperature_rows = [{"_time": "a", "_measurement": "sensor.temperature", "_value": "30"}]
        for unit in ("° C", "° F", "degree Celsius", "degree Fahrenheit"):
            result = APP.analyze_history_rows(
                f"temperature above 25 {unit}", temperature_rows, ["sensor.temperature"], 1, {"sensor.temperature": "°C"}
            )
            self.assertEqual(len(result["threshold_analysis"]), 1, unit)
        with mock.patch.dict(os.environ, {"BOAT_UNITS": "us_customary"}, clear=False):
            followup = APP.analyze_history_rows(
                "depth above 3.5 in the last week", rows, ["sensor.depth"], 1, {"sensor.depth": "ft"}
            )
        self.assertEqual(followup["threshold_analysis"][0]["threshold_unit"], "ft")

    def test_natural_language_after_threshold_keeps_implicit_preference(self):
        rows = [{"_time": "a", "_measurement": "sensor.temperature", "_value": "30"}]
        with mock.patch.dict(os.environ, {"BOAT_UNITS": "us_customary"}, clear=False):
            analysis = APP.analyze_history_rows(
                "temperature above 25 yesterday", rows, ["sensor.temperature"], 1, {"sensor.temperature": "°C"}
            )
        self.assertEqual(analysis["threshold_analysis"][0]["threshold_unit"], "F")

    def test_side_comparison_converts_starboard_to_port_unit_and_hides_temperature_percent(self):
        rows = [
            {"_time": "a", "_measurement": "propulsion.port.coolantTemperature", "_value": "20"},
            {"_time": "a", "_measurement": "propulsion.starboard.coolantTemperature", "_value": "86"},
        ]
        analysis = APP.analyze_history_rows(
            "compare coolant temperature",
            rows,
            ["propulsion.port.coolantTemperature", "propulsion.starboard.coolantTemperature"],
            1,
            {"propulsion.port.coolantTemperature": "°C", "propulsion.starboard.coolantTemperature": "°F"},
        )
        comparison = analysis["side_comparisons"][0]
        self.assertEqual(comparison["comparison_unit"], "°C")
        self.assertEqual(comparison["all_aligned_samples"]["starboard_avg"], 30.0)
        self.assertIsNone(comparison["all_aligned_samples"]["starboard_percent_vs_port"])

    def test_side_comparison_mixed_temperature_units_can_be_exactly_equal(self):
        rows = [
            {"_time": "a", "_measurement": "propulsion.port.coolantTemperature", "_value": "20"},
            {"_time": "a", "_measurement": "propulsion.starboard.coolantTemperature", "_value": "68"},
        ]
        result = APP.analyze_history_rows(
            "compare coolant temperature", rows,
            ["propulsion.port.coolantTemperature", "propulsion.starboard.coolantTemperature"], 1,
            {"propulsion.port.coolantTemperature": "°C", "propulsion.starboard.coolantTemperature": "°F"},
        )["side_comparisons"][0]["all_aligned_samples"]
        self.assertEqual(result["starboard_minus_port"], 0.0)
        self.assertEqual(result["starboard_percent_vs_port"], 0.0)


if __name__ == "__main__":
    unittest.main()
