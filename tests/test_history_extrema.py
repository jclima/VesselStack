"""True min/max from stored points, wrap-safe direction averages, Flux escaping.

No InfluxDB exists in the tests: query_influx is mocked and the Flux text the
code would send is inspected, not executed.
"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app  # noqa: E402

OIL = "propulsion.port.oilTemperature"
HEADING = "navigation.headingTrue"
HA_NAME = "wind_direction"


def is_extrema(flux: str) -> bool:
    return 'set(key: "stat", value: "min")' in flux


def is_components(flux: str) -> bool:
    return 'import "math"' in flux


class Router:
    """Answers each kind of query from a table; a value that is an Exception is raised."""

    def __init__(self, windowed=None, extrema=None, components=None, bucket_rows=None):
        self.windowed, self.extrema, self.components = windowed or [], extrema, components
        self.queries: list[str] = []

    def __call__(self, flux: str):
        self.queries.append(flux)
        if is_extrema(flux):
            answer = self.extrema
        elif is_components(flux):
            answer = self.components
        else:
            answer = self.windowed
        if isinstance(answer, Exception):
            raise answer
        return [dict(row) for row in (answer or [])]


def summary_for(message, measurements, router, bucket=None, ha=None, history_measurements=None):
    bucket = bucket or app.INFLUX_HISTORY_BUCKET

    def listing(name):
        return list(measurements) if name == bucket else list(history_measurements or [])

    with mock.patch.object(app, "influx_measurements", side_effect=listing), \
            mock.patch.object(app, "query_influx", side_effect=router):
        history = app.generic_influx_history_summary(message, ha_telemetry=ha)
    return history["buckets"][bucket]


class TrueExtremaTests(unittest.TestCase):
    windowed = [
        {"_time": "2026-01-01T00:00:00Z", "_measurement": OIL, "_value": "350.0"},
        {"_time": "2026-01-01T00:01:00Z", "_measurement": OIL, "_value": "352.0"},
    ]
    extrema = [
        {"stat": "min", "_time": "2026-01-01T00:00:20Z", "_measurement": OIL, "_value": "300.0"},
        {"stat": "max", "_time": "2026-01-01T00:00:40Z", "_measurement": OIL, "_value": "400.0"},
    ]

    def test_min_max_come_from_extrema_and_differ_from_window_means(self):
        router = Router(self.windowed, self.extrema)
        bucket = summary_for("oil temperature history", [OIL], router)
        entry = bucket["numeric_summary"][OIL]
        self.assertAlmostEqual(entry["min"], round(app.convert_generic_value(OIL, 300.0), 4), places=3)
        self.assertAlmostEqual(entry["max"], round(app.convert_generic_value(OIL, 400.0), 4), places=3)
        self.assertNotAlmostEqual(entry["min"], app.convert_generic_value(OIL, 350.0), places=1)
        self.assertEqual(entry["min_time_utc"], "2026-01-01T00:00:20Z")
        self.assertEqual(entry["max_time_utc"], "2026-01-01T00:00:40Z")
        self.assertIsNotNone(entry["min_time_local"])
        # avg stays the mean of the windowed series
        self.assertAlmostEqual(entry["avg"], app.convert_generic_value(OIL, 351.0), places=2)
        self.assertEqual(bucket["resolution"], "one-minute averages")
        self.assertEqual(entry["min_max_basis"], "one-minute averages")
        self.assertTrue(any(is_extrema(q) for q in router.queries))

    def test_answer_text_names_one_minute_averages_not_raw_readings(self):
        bucket = summary_for("oil temperature history", [OIL], Router(self.windowed, self.extrema))
        context = {
            "question_type": {"generic_history": True},
            "influx_history": {"label": "last 1 days", "buckets": {app.INFLUX_HISTORY_BUCKET: bucket}},
            "match_tokens": [],
        }
        text = app.answer_from_generic_history(context)
        self.assertIn("min and max are from one-minute averages", text)
        self.assertNotIn("stored readings", text)
        # a measurement that fell back keeps the window phrase even when the bucket phrase says stored
        bucket["numeric_summary"][OIL]["min_max_basis"] = "5-minute averages"
        self.assertIn("min and max are from 5-minute averages", app.answer_from_generic_history(context))

    def test_extrema_failure_falls_back_to_window_means(self):
        router = Router(self.windowed, RuntimeError("influx down"))
        bucket = summary_for("oil temperature history", [OIL], router)
        entry = bucket["numeric_summary"][OIL]
        self.assertAlmostEqual(entry["min"], app.convert_generic_value(OIL, 350.0), places=2)
        self.assertAlmostEqual(entry["max"], app.convert_generic_value(OIL, 352.0), places=2)
        self.assertTrue(bucket["resolution"].endswith("averages"), bucket["resolution"])
        self.assertEqual(entry["min_max_basis"], bucket["resolution"])
        self.assertNotIn("error", str(bucket.get("summary_error", "")))

    def test_empty_extrema_falls_back(self):
        bucket = summary_for("oil temperature history", [OIL], Router(self.windowed, []))
        self.assertTrue(bucket["resolution"].endswith("averages"))

    def test_extrema_flux_text(self):
        flux = app.build_extrema_flux("b", app.flux_measurement_filter([OIL]), "range(start: -1d)")
        for needle in ("toFloat()", 'group(columns: ["_measurement"])', "min()", "max()", 'set(key: "stat", value: "min")', "union(tables:"):
            self.assertIn(needle, flux)

    def test_battery_voltage_true_extrema_and_fallback(self):
        runtime = app.profile_runtime.current()
        profile = runtime["profile"]
        bank = next(b for b in profile["battery_banks"] if b["id"] == profile["primary_battery_bank"])
        volt = f'{bank["path"]}.voltage'
        windowed = [
            {"_time": "2026-01-01T00:00:00Z", volt: "12.5"},
            {"_time": "2026-01-01T01:00:00Z", volt: "12.7"},
        ]
        extrema = [
            {"stat": "min", "_time": "2026-01-01T00:20:00Z", "_measurement": volt, "_value": "11.2"},
            {"stat": "max", "_time": "2026-01-01T00:40:00Z", "_measurement": volt, "_value": "14.4"},
        ]
        with mock.patch.object(app.telemetry_cache, "put_summary"):
            with mock.patch.object(app, "query_influx", side_effect=Router(windowed, extrema)):
                result = app.battery_voltage_summary(days=3, use_cache=False)
            self.assertEqual(result["voltage"]["min"], 11.2)
            self.assertEqual(result["voltage"]["max"], 14.4)
            self.assertEqual(result["voltage"]["min_time_utc"], "2026-01-01T00:20:00Z")
            self.assertEqual(result["resolution"], "one-minute averages")
            self.assertAlmostEqual(result["voltage"]["avg"], 12.6)
            with mock.patch.object(app, "query_influx", side_effect=Router(windowed, RuntimeError("down"))):
                fallback = app.battery_voltage_summary(days=3, use_cache=False)
        self.assertEqual(fallback["voltage"]["min"], 12.5)
        self.assertEqual(fallback["voltage"]["max"], 12.7)
        self.assertEqual(fallback["resolution"], "hourly averages")


class CircularWindowTests(unittest.TestCase):
    # One window holding 359.9 and 0.1 degrees: arithmetic mean 180, vector mean 0.
    arithmetic = [{"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "_value": str(math.pi)}]
    wrap = [
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "sin", "_value": "0.0"},
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "cos", "_value": str(math.cos(math.radians(0.1)))},
    ]

    def test_signalk_wrap_inside_one_window_averages_to_north(self):
        router = Router(self.arithmetic, [], self.wrap)
        bucket = summary_for("heading history", [HEADING], router)
        entry = bucket["numeric_summary"][HEADING]
        self.assertTrue(entry["avg"] < 1.0 or entry["avg"] > 359.0, entry)
        self.assertEqual(entry["circular"], "compass")
        self.assertGreater(entry["steadiness"], 0.99)
        self.assertNotIn("min", entry)
        self.assertTrue(entry["last"] < 1.0 or entry["last"] > 359.0)
        component_flux = next(q for q in router.queries if is_components(q))
        self.assertIn("math.sin(x: r._value * 1.0)", component_flux)
        self.assertIn("aggregateWindow", component_flux)
        self.assertFalse(any(is_extrema(q) for q in router.queries), "directions get no extrema query")

    def test_component_failure_keeps_old_behaviour(self):
        bucket = summary_for("heading history", [HEADING], Router(self.arithmetic, [], RuntimeError("down")))
        self.assertAlmostEqual(bucket["numeric_summary"][HEADING]["avg"], 180.0, places=1)

    def test_scattered_windows_report_no_steady_direction(self):
        rows = []
        for index, angle in enumerate((0, 90, 180, 270)):
            when = f"2026-01-01T00:0{index}:00Z"
            rows.append({"_time": when, "_measurement": HEADING, "component": "sin", "_value": str(math.sin(math.radians(angle)))})
            rows.append({"_time": when, "_measurement": HEADING, "component": "cos", "_value": str(math.cos(math.radians(angle)))})
        bucket = summary_for("heading history", [HEADING], Router(self.arithmetic, [], rows))
        entry = bucket["numeric_summary"][HEADING]
        self.assertIsNone(entry["avg"])
        self.assertEqual(entry["avg_note"], "no steady direction")

    def test_home_assistant_degrees_through_the_summary(self):
        ha = {"matched": [{"entity_id": HA_NAME, "unit": "°"}]}
        arithmetic = [{"_time": "2026-01-01T00:00:00Z", "_measurement": HA_NAME, "_value": "180.0"}]
        components = [
            {"_time": "2026-01-01T00:00:00Z", "_measurement": HA_NAME, "component": "sin", "_value": "0.0"},
            {"_time": "2026-01-01T00:00:00Z", "_measurement": HA_NAME, "component": "cos", "_value": "0.999998"},
        ]
        router = Router(arithmetic, [], components)
        bucket = summary_for("wind direction history", [HA_NAME], router, bucket=app.INFLUX_HOME_ASSISTANT_BUCKET, ha=ha)
        entry = bucket["numeric_summary"][HA_NAME]
        self.assertEqual(entry["circular"], "compass")
        self.assertTrue(entry["avg"] < 1.0 or entry["avg"] > 359.0, entry)
        component_flux = next(q for q in router.queries if is_components(q))
        self.assertIn("0.017453292519943295", component_flux)

    def test_plain_circular_mean_unchanged(self):
        mean, resultant = app.circular_mean([359.9, 0.1], "compass")
        self.assertAlmostEqual(resultant, 1.0, places=4)
        self.assertTrue(mean < 1.0 or mean > 359.0)
        self.assertEqual(app.circular_mean([], "compass"), (None, 0.0))


class FluxEscapingTests(unittest.TestCase):
    def test_flux_string_escapes(self):
        self.assertEqual(app.flux_string('a"b'), 'a\\"b')
        self.assertEqual(app.flux_string("a\\b"), "a\\\\b")
        self.assertEqual(app.flux_string("a${x}"), "a\\${x}")
        self.assertEqual(app.flux_string("plain.path"), "plain.path")

    def test_flux_string_rejects_control_characters(self):
        for bad in ("a\nb", "a\rb", "a\x00b", "a\tb"):
            with self.assertRaises(ValueError):
                app.flux_string(bad)

    def test_hostile_name_cannot_alter_the_filter(self):
        hostile = 'x") or true or (r._measurement == "y'
        clause = app.flux_measurement_filter([OIL, hostile, "bad\nname"])
        self.assertIn(f'r._measurement == "{OIL}"', clause)
        self.assertIn('x\\") or true or (r._measurement == \\"y', clause)
        self.assertNotIn("bad", clause)
        self.assertNotIn("\n", clause)
        # every quote that is not escaped belongs to a literal: 2 literals, 4 bare quotes
        self.assertEqual(len([m for m in __import__("re").finditer(r'(?<!\\)"', clause)]), 4)
        self.assertEqual(app.flux_measurement_filter(["bad\nname"]), "false")

    def test_only_hostile_names_are_not_queried(self):
        with mock.patch.object(app, "query_influx", side_effect=AssertionError("must not query")):
            self.assertEqual(app.fetch_true_extrema(app.INFLUX_HISTORY_BUCKET, ["a\nb"], "range(start: -1d)"), {})

    def test_hostile_measurement_in_summary_is_skipped(self):
        newline_name = "propulsion.port.oil\nTemperature"
        router = Router(TrueExtremaTests.windowed, TrueExtremaTests.extrema)
        summary_for("oil temperature history", [OIL, newline_name], router)
        self.assertTrue(router.queries)
        self.assertFalse(any("oil\nTemperature" in q for q in router.queries))


class DownsampleV3FieldTests(unittest.TestCase):
    """History bucket written by downsample task v3: min/max and sin/cos fields."""

    windowed = TrueExtremaTests.windowed
    arithmetic = [{"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "_value": str(math.pi)}]
    stored_extrema = [
        {"stat": "min", "_field": "min", "_time": "2026-01-01T00:00:20Z", "_measurement": OIL, "_value": "290.0"},
        {"stat": "max", "_field": "max", "_time": "2026-01-01T00:00:40Z", "_measurement": OIL, "_value": "410.0"},
    ]
    # Pre-v3 minute: the stored value is the wrapped scalar mean (south) ...
    wrapped = [
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "sin", "_value": "0.0"},
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "cos", "_value": "-1.0"},
    ]
    # ... while the v3 sin/cos fields of the same window point north.
    stored_north = [
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "stored_sin", "_value": "-0.001"},
        {"_time": "2026-01-01T00:00:00Z", "_measurement": HEADING, "component": "stored_cos", "_value": "0.99"},
    ]

    def test_history_extrema_flux_reads_min_max_fields(self):
        flux = app.build_extrema_flux("b", app.flux_measurement_filter([OIL]), "range(start: -1d)", stored_fields=True)
        for needle in ('r._field == "value" or r._field == "min" or r._field == "max"',
                       'r._field != "max"', 'r._field != "min"', "low |> min()", "high |> max()", '"_field"'):
            self.assertIn(needle, flux)

    def test_home_assistant_extrema_never_read_min_max_fields(self):
        router = Router([], [])
        with mock.patch.object(app, "query_influx", side_effect=router):
            app.fetch_true_extrema(app.INFLUX_HOME_ASSISTANT_BUCKET, [HA_NAME], "range(start: -1d)")
            app.fetch_true_extrema(app.INFLUX_HISTORY_BUCKET, [OIL], "range(start: -1d)")
        self.assertNotIn('r._field == "min"', router.queries[0])
        self.assertIn('r._field == "min"', router.queries[1])

    def test_stored_min_max_are_reported_as_raw_readings(self):
        router = Router(self.windowed, self.stored_extrema)
        bucket = summary_for("oil temperature history", [OIL], router)
        entry = bucket["numeric_summary"][OIL]
        self.assertAlmostEqual(entry["min"], app.convert_generic_value(OIL, 290.0), places=3)
        self.assertAlmostEqual(entry["max"], app.convert_generic_value(OIL, 410.0), places=3)
        self.assertEqual(entry["min_max_basis"], app.STORED_EXTREMA_PHRASE)
        self.assertEqual(bucket["resolution"], app.STORED_EXTREMA_PHRASE)

    def test_extreme_from_old_value_field_keeps_averages_wording(self):
        mixed = [dict(self.stored_extrema[0]), dict(self.stored_extrema[1], _field="value")]
        bucket = summary_for("oil temperature history", [OIL], Router(self.windowed, mixed))
        self.assertTrue(bucket["resolution"].endswith("averages"), bucket["resolution"])

    def test_stored_sin_cos_win_over_wrapped_value(self):
        router = Router(self.arithmetic, [], self.wrapped + self.stored_north)
        bucket = summary_for("heading history", [HEADING], router)
        entry = bucket["numeric_summary"][HEADING]
        self.assertTrue(entry["avg"] < 1.0 or entry["avg"] > 359.0, entry)
        self.assertNotIn("min", entry)
        self.assertNotIn("max", entry)
        component_flux = next(q for q in router.queries if is_components(q))
        self.assertIn('r._field == "sin" or r._field == "cos"', component_flux)
        self.assertIn('component: "stored_" + r._field', component_flux)

    def test_without_stored_components_old_behaviour(self):
        bucket = summary_for("heading history", [HEADING], Router(self.arithmetic, [], self.wrapped))
        self.assertAlmostEqual(bucket["numeric_summary"][HEADING]["avg"], 180.0, places=1)

    def test_signed_angle_vector_mean(self):
        rows = [
            {"_time": "t", "_measurement": "environment.wind.angleApparent", "component": "stored_sin",
             "_value": str(math.sin(math.radians(-170)))},
            {"_time": "t", "_measurement": "environment.wind.angleApparent", "component": "stored_cos",
             "_value": str(math.cos(math.radians(-170)))},
        ]
        out = app.circular_component_rows(rows, {"environment.wind.angleApparent": "signed"})
        self.assertAlmostEqual(float(out[0]["_value"]), -170.0, places=6)


if __name__ == "__main__":
    unittest.main()
