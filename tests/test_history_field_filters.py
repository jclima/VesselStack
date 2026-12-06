"""Every Flux query that can read the history bucket must filter on _field.

Downsample task v3 writes extra fields (min, max, sin, cos) next to the mean
"value" field on the same measurements.  A history query without a _field
filter would silently mix them into means, last() picks and pivots.  This
scans the Flux readers in the repository and fails when one lacks a filter.
Queries whose bucket is explicitly the raw bucket are skipped: the raw bucket
is not touched by the downsample task.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PYTHON_FILES = sorted((ROOT / "boat-chat").glob("*.py")) + [
    ROOT / "scripts/cruise-efficiency.py",
    ROOT / "scripts/configure-nodered.py",
]
JSON_FILES = sorted((ROOT / "templates/node-red").glob("*.json")) + sorted(
    (ROOT / "templates/grafana/dashboards").glob("*.json")
)

FROM_RE = re.compile(r"from\(bucket:\s*(?P<bucket>[^)]*)\)")
FIELD_RE = re.compile(r"r\._field\s*==")
# The minimum number of history-capable queries the scanner must find, so a
# change in quoting style cannot make this test pass by finding nothing.
MIN_HISTORY_QUERIES = 10


def is_raw_bucket(expression: str) -> bool:
    return "RAW" in expression


def flux_segments(text: str):
    """Yield (offset, bucket expression, query text) for each from(bucket: ...).
    A query runs until the next from(bucket:, the end of a triple-quoted
    string, or the end of the text."""
    matches = list(FROM_RE.finditer(text))
    for index, match in enumerate(matches):
        end = len(text)
        if index + 1 < len(matches):
            end = matches[index + 1].start()
        closing = text.find("'''", match.end())
        if closing != -1:
            end = min(end, closing)
        yield match.start(), match.group("bucket"), text[match.start():end]


def json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)


def unfiltered_history_queries(text: str, label: str):
    found, missing = 0, []
    for offset, bucket, query in flux_segments(text):
        if is_raw_bucket(bucket):
            continue
        found += 1
        if not FIELD_RE.search(query):
            line = text.count("\n", 0, offset) + 1
            missing.append(f"{label}:{line}: from(bucket: {bucket.strip()})")
    return found, missing


class HistoryFieldFilterTests(unittest.TestCase):
    def test_every_history_query_filters_on_field(self):
        total, missing = 0, []
        for path in PYTHON_FILES:
            found, bad = unfiltered_history_queries(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))
            total += found
            missing += bad
        for path in JSON_FILES:
            label = str(path.relative_to(ROOT))
            for text in json_strings(json.loads(path.read_text(encoding="utf-8"))):
                found, bad = unfiltered_history_queries(text, label + " (string)")
                total += found
                missing += bad
        self.assertEqual(missing, [], "history-bucket Flux without a _field filter (v3 also stores min/max/sin/cos)")
        self.assertGreaterEqual(total, MIN_HISTORY_QUERIES, "scanner found too few history queries; check FROM_RE")

    def test_scanner_flags_a_query_without_field_filter(self):
        text = "flux = f'''\nfrom(bucket: \"{flux_string(INFLUX_HISTORY_BUCKET)}\")\n  |> range(start: -1h)\n  |> last()\n'''\n"
        found, missing = unfiltered_history_queries(text, "sample")
        self.assertEqual(found, 1)
        self.assertEqual(len(missing), 1)

    def test_scanner_accepts_filtered_and_skips_raw(self):
        text = (
            "a = f'''\nfrom(bucket: \"{bucket}\")\n  |> filter(fn: (r) => r._field == \"value\")\n'''\n"
            "b = f'''\nfrom(bucket: \"{INFLUX_RAW_BUCKET}\")\n  |> last()\n'''\n"
        )
        found, missing = unfiltered_history_queries(text, "sample")
        self.assertEqual((found, missing), (1, []))


if __name__ == "__main__":
    unittest.main()
