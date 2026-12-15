import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app


class AnswerEvidenceTests(unittest.TestCase):
    def test_evidence_discloses_current_source_and_exact_time(self):
        context = {
            "query_plan": {"signals": ["battery"]},
            "current_telemetry": {
                "values": {"electrical.batteries.house.voltage": 12.7},
                "units": {"electrical.batteries.house.voltage": "V"},
                "timestamps": {"electrical.batteries.house.voltage": "2026-12-10T20:30:00Z"},
            },
        }
        with mock.patch.object(app, "LOCAL_TZ", dt.timezone(dt.timedelta(hours=2), name="Test/Plus2")):
            evidence = app.answer_experience(context)["evidence"]
        reading = next(item for item in evidence if item["label"] == "House battery voltage")
        self.assertIn("12.7 V · Signal K · ", reading["detail"])
        self.assertTrue(reading["detail"].endswith("22:30"))
        self.assertEqual("electrical.batteries.house.voltage · 2026-12-10T20:30:00Z", reading["title"])

    def test_model_copy_preserves_fresh_and_stale_source_timestamps(self):
        snapshot = {
            "values": {"electrical.batteries.house.voltage": 12.7, "propulsion.port.revolutions": 0},
            "timestamps": {
                "electrical.batteries.house.voltage": "2026-12-10T20:30:00Z",
                "propulsion.port.revolutions": "2026-12-10T10:00:00Z",
            },
            "freshness": {"electrical.batteries.house.voltage": "fresh", "propulsion.port.revolutions": "stale"},
            "ages_seconds": {"propulsion.port.revolutions": 36000},
            "observed_at_utc": "2026-12-10T20:31:00Z",
        }
        shown = app.model_current_telemetry(snapshot)
        self.assertEqual("2026-12-10T20:30:00Z", shown["reading_times_utc"]["electrical.batteries.house.voltage"])
        self.assertEqual("2026-12-10T10:00:00Z", shown["reading_times_utc"]["propulsion.port.revolutions"])
        self.assertIn("propulsion.port.revolutions", shown["stale_values"])

    def test_prompt_forbids_using_request_time_as_reading_time(self):
        prompt = app.build_prompt("What is the battery voltage?", {"boat_facts": {}, "now_utc": "2026-12-10T20:31:00Z"})
        self.assertIn("never use request time as reading time", prompt)


if __name__ == "__main__":
    unittest.main()
