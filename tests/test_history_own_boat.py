"""Every Boat Chat query on a Signal K bucket keeps only your own boat.

The Signal K InfluxDB plugin tags own-vessel points self="true", except
navigation.attitude pitch, roll and yaw, which it never tags.  Queries on the
Home Assistant bucket must not carry the rule: nothing there has the tag.

No InfluxDB exists in these tests: the Flux text the code would send is
captured and inspected.  tests/test-service-integration.sh runs the rule on a
real InfluxDB.
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "tests"))
import app  # noqa: E402
from test_history_field_filters import FROM_RE, flux_segments  # noqa: E402

RULE = (
    'r.self == "true" or r._measurement == "navigation.attitude.pitch" '
    'or r._measurement == "navigation.attitude.roll" or r._measurement == "navigation.attitude.yaw"'
)
FILTER_LINE = f"|> filter(fn: (r) => {RULE})"
AGGREGATION = re.compile(r"\|>\s*(?:map|group|aggregateWindow|pivot|min|max)\(")
# The shared rule in source form.  app.py sites pass the bucket to the helper,
# which leaves out the Home Assistant bucket.
SHARED_CALL = re.compile(r"\{(?:app\.)?flux_own_boat_filter\([^{}]*\)\}")
SOURCES = [ROOT / "boat-chat/app.py", ROOT / "scripts/cruise-efficiency.py"]
MIN_SOURCE_QUERIES = 13
WINDOW = app.resolve_fuel_usage_window("fuel used yesterday")


def unguarded_queries(text: str):
    """(queries found, lines of those lacking the shared rule before aggregation)."""
    found, missing = 0, []
    for offset, _bucket, query in flux_segments(text):
        found += 1
        call = SHARED_CALL.search(query)
        first = AGGREGATION.search(query)
        if not call or (first and first.start() < call.start()):
            missing.append(text.count("\n", 0, offset) + 1)
    return found, missing


class Capture:
    def __init__(self):
        self.queries: list[str] = []

    def query(self, flux):
        self.queries.append(flux)
        return []

    def stream(self, flux):
        self.queries.append(flux)
        return iter(())


@contextlib.contextmanager
def captured():
    capture = Capture()
    with mock.patch.object(app, "query_influx", side_effect=capture.query), \
            mock.patch.object(app, "stream_influx", side_effect=capture.stream), \
            mock.patch.object(app.telemetry_cache, "get_summary", return_value=None), \
            mock.patch.object(app.telemetry_cache, "put_summary"):
        yield capture


class OwnBoatQueryTests(unittest.TestCase):
    def assert_guarded(self, queries, count):
        found = 0
        for flux in queries:
            starts = [match.start() for match in FROM_RE.finditer(flux)]
            for index, start in enumerate(starts):
                part = flux[start:starts[index + 1] if index + 1 < len(starts) else len(flux)]
                found += 1
                self.assertIn(FILTER_LINE, part)
                first = AGGREGATION.search(part)
                if first:
                    self.assertLess(part.index(FILTER_LINE), first.start(), part)
        self.assertEqual(found, count, queries)

    def test_attitude_is_the_only_exception(self):
        self.assertEqual(
            app.SELF_UNTAGGED_MEASUREMENTS,
            ("navigation.attitude.pitch", "navigation.attitude.roll", "navigation.attitude.yaw"),
        )
        self.assertEqual(app.FLUX_OWN_BOAT_RULE, RULE)

    def test_extrema_and_circular_builders(self):
        for bucket in (app.INFLUX_HISTORY_BUCKET, app.INFLUX_RAW_BUCKET):
            for stored in (False, True):
                with self.subTest(bucket=bucket, stored=stored):
                    extrema = app.build_extrema_flux(bucket, "true", "range(start: -1h)", stored_fields=stored)
                    self.assert_guarded([extrema], 1)
                    circular = app.build_circular_flux(bucket, "true", WINDOW, "1h", "signalk", stored_fields=stored)
                    self.assert_guarded([circular], 2 if stored else 1)

    def test_home_assistant_builders_have_no_rule(self):
        bucket = app.INFLUX_HOME_ASSISTANT_BUCKET
        for flux in (
            app.build_extrema_flux(bucket, "true", "range(start: -1h)"),
            app.build_circular_flux(bucket, "true", WINDOW, "1h", "ha"),
        ):
            self.assertNotIn("r.self", flux)

    def test_generic_history_filters_signalk_but_not_home_assistant(self):
        names = ["navigation.headingTrue"]
        listed = {app.INFLUX_HISTORY_BUCKET: names, app.INFLUX_HOME_ASSISTANT_BUCKET: ["wind_direction"]}
        ha = {"matched": [{"entity_id": "wind_direction", "unit": "°"}]}
        with captured() as capture, mock.patch.object(app, "influx_measurements", side_effect=listed.__getitem__), \
                mock.patch.object(app, "INFLUX_HISTORY_BUCKETS", list(listed)):
            app.generic_influx_history_summary("What was the heading and wind direction yesterday?", ha_telemetry=ha)
        history = [q for q in capture.queries if app.INFLUX_HISTORY_BUCKET in q]
        home = [q for q in capture.queries if app.INFLUX_HOME_ASSISTANT_BUCKET in q]
        self.assertTrue(history and home, capture.queries)
        for flux in history:
            self.assert_guarded([flux], len(FROM_RE.findall(flux)))
        for flux in home:
            self.assertNotIn("r.self", flux)

    def test_summaries(self):
        runtime = app.profile_runtime.current()
        self.assertTrue(runtime["profile"]["engines"])
        calls = {
            "battery": lambda: app.battery_voltage_summary(use_cache=False),
            "engine run": lambda: app.engine_run_history_summary(use_cache=False),
            "fuel usage": lambda: app.fuel_usage_summary(WINDOW, use_cache=False),
            "fuel economy": lambda: app.fuel_economy_summary(window=WINDOW, use_cache=False),
            "fuel balance": lambda: app.fuel_balance_summary(),
            "propulsion": lambda: app.propulsion_summary(),
        }
        for name, call in calls.items():
            with self.subTest(name), captured() as capture:
                call()
                self.assertTrue(capture.queries)
                # battery_voltage_summary may also ask for extrema.
                self.assert_guarded(capture.queries, len(capture.queries))

    def test_measurement_list(self):
        with captured() as capture:
            app.influx_measurements(app.INFLUX_HISTORY_BUCKET)
            app.influx_measurements(app.INFLUX_HOME_ASSISTANT_BUCKET)
        own, home = capture.queries
        self.assertIn(
            f'schema.tagValues(bucket: "{app.INFLUX_HISTORY_BUCKET}", tag: "_measurement", predicate: (r) => {RULE})',
            own,
        )
        self.assertIn(f'schema.measurements(bucket: "{app.INFLUX_HOME_ASSISTANT_BUCKET}")', home)
        self.assertNotIn("r.self", home)


class OwnBoatSourceGuardTests(unittest.TestCase):
    def test_every_query_in_source_uses_the_shared_rule(self):
        total, missing = 0, []
        for path in SOURCES:
            found, bad = unguarded_queries(path.read_text(encoding="utf-8"))
            total += found
            missing += [f"{path.relative_to(ROOT)}:{line}" for line in bad]
        self.assertEqual(missing, [], "Flux without flux_own_boat_filter before aggregation")
        self.assertGreaterEqual(total, MIN_SOURCE_QUERIES, "scanner found too few queries; check FROM_RE")

    def test_scanner_flags_missing_and_late_rules(self):
        head = "f'''\nfrom(bucket: \"{b}\")\n"
        rule = "  |> filter(fn: (r) => true){flux_own_boat_filter(b)}\n"
        window = "  |> aggregateWindow(every: 1m, fn: mean)\n"
        self.assertEqual(unguarded_queries(head + rule + window + "'''")[1], [])
        self.assertEqual(len(unguarded_queries(head + window + "'''")[1]), 1)
        self.assertEqual(len(unguarded_queries(head + window + rule + "'''")[1]), 1)


if __name__ == "__main__":
    unittest.main()
