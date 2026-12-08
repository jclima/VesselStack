"""Deterministic coverage for equipment discovery, registry state, and Homepage tiles."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from common import equipment


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


panel_equipment = load_module("panel_equipment_for_tests", ROOT / "control-panel" / "equipment.py")
render_homepage = load_module("render_homepage_for_equipment_tests", ROOT / "scripts" / "render-homepage.py")


NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
STAMP = "2026-12-07T11:59:00Z"


def signal_k_tree(*readings: tuple[str, float, str]) -> dict:
    return {
        "electrical": {"batteries": {"house": {"voltage": {
            "$source": readings[0][0], "value": readings[0][1], "timestamp": readings[0][2],
            "values": {label: {"value": value, "timestamp": stamp} for label, value, stamp in readings[1:]},
        }}}}
    }


class DiscoveryTests(unittest.TestCase):
    def settings(self) -> dict[str, str]:
        return {
            "SIGNALK_URL": "http://127.0.0.1:3000/signalk",
            "SIGNALK_READ_TOKEN": "read-token",
            "HOME_ASSISTANT_URL": "http://127.0.0.1:8123",
            "HOME_ASSISTANT_TOKEN": "ha-token",
        }

    def test_signalk_multiple_sources_and_freshness_are_retained(self):
        stale = (NOW - timedelta(minutes=16)).isoformat().replace("+00:00", "Z")
        fresh = (NOW - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        tree = signal_k_tree(("can0", 12.4, fresh), ("gateway", 12.5, stale))

        ha = [{"entity_id": "sensor.house_voltage", "state": "12.6", "last_reported": fresh,
               "attributes": {"device_class": "voltage", "unit_of_measurement": "V"}}]
        with patch.object(panel_equipment, "read_feed", side_effect=[tree, ha]):
            result = panel_equipment.discover(self.settings(), "battery", now=NOW)

        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["feeds"], [
            {"source": "Signal K", "state": "ready"},
            {"source": "Home Assistant", "state": "ready"},
        ])
        signal = [item for item in result["candidates"] if item["source"] == "Signal K"]
        self.assertEqual(len(signal), 2)
        self.assertEqual({item["value"] for item in signal}, {12.4, 12.5})
        self.assertEqual({item["fresh"] for item in signal}, {True, False})
        self.assertTrue(all(item["unit"] == "V" for item in signal))

    def test_home_assistant_units_are_strict_and_converted(self):
        entities = [
            {"entity_id": "sensor.house_voltage", "state": "12340", "last_reported": STAMP, "attributes": {"device_class": "voltage", "unit_of_measurement": "mV"}},
            {"entity_id": "sensor.engine_hours", "state": "90", "last_reported": STAMP, "attributes": {"device_class": "duration", "unit_of_measurement": "min"}},
            {"entity_id": "sensor.bad_voltage", "state": "12.4", "last_reported": STAMP, "attributes": {"device_class": "voltage", "unit_of_measurement": "kV"}},
            {"entity_id": "sensor.bad_name", "state": "12.4", "last_reported": STAMP, "attributes": {"device_class": "temperature", "unit_of_measurement": "V"}},
        ]
        with patch.object(panel_equipment, "read_feed", side_effect=[{}, entities]):
            result = panel_equipment.discover(self.settings(), "battery", now=NOW)
        self.assertEqual(result["feeds"][0]["state"], "quiet")
        self.assertEqual(result["feeds"][1]["state"], "ready")
        self.assertEqual([(item["source_path"], item["value"], item["unit"]) for item in result["candidates"]],
                         [("sensor.house_voltage", 12.34, "V")])

        with patch.object(panel_equipment, "read_feed", side_effect=[{}, entities]):
            hours = panel_equipment.discover(self.settings(), "generator-hours", now=NOW)
        self.assertEqual([(item["source_path"], item["value"], item["unit"]) for item in hours["candidates"]],
                         [("sensor.engine_hours", 1.5, "h")])

    def test_candidate_identity_includes_endpoint_source_path_and_label(self):
        one = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "can0", 12.0, STAMP, "battery", NOW)
        other_endpoint = panel_equipment.observation(("http", "127.0.0.2", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "can0", 12.0, STAMP, "battery", NOW)
        other_label = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "gateway", 12.0, STAMP, "battery", NOW)
        self.assertIsNotNone(one)
        self.assertNotEqual(one["id"], other_endpoint["id"])
        self.assertNotEqual(one["id"], other_label["id"])

    def test_invalid_future_negative_and_malformed_observations_are_ignored(self):
        future = (NOW + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", -1, STAMP, "battery", NOW))
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", 12, future, "battery", NOW))
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", 12, "bad", "battery", NOW))


class RegistryTests(unittest.TestCase):
    def candidate(self, value: float = 12.4, stamp: str = STAMP, label: str = "can0") -> dict:
        result = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", label, value, stamp, "battery", NOW)
        assert result is not None
        return result

    def test_draft_pin_replay_and_restart_preserve_registry(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            document = {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}
            draft = equipment.draft(document, {"kind": "battery", "name": "House bank"})
            self.assertEqual(draft, {"kind": "battery", "name": "House bank"})
            chosen = self.candidate()
            signature, request_id, existing = equipment.selection(document, {"kind": "battery", "name": "House bank", "candidate_id": chosen["id"], "request_id": "request-000000000001"})
            self.assertIsNone(existing)
            record = equipment.pin(document, signature, request_id, chosen)
            equipment.write(config, document)
            self.assertEqual(equipment.load(config)["equipment"][0]["name"], "House bank")
            replay_sig, replay_id, replay = equipment.selection(equipment.load(config), {"kind": "battery", "name": "House bank", "candidate_id": chosen["id"], "request_id": request_id})
            self.assertEqual(replay_sig, signature)
            self.assertEqual(replay_id, request_id)
            self.assertEqual(replay["id"], record["id"])
            with self.assertRaisesRegex(ValueError, "Start a new save"):
                equipment.selection(equipment.load(config), {"kind": "battery", "name": "Changed", "candidate_id": chosen["id"], "request_id": request_id})

    def test_replacement_retains_old_record_but_removes_it_from_active_selection(self):
        document = {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}
        first = self.candidate(stamp="2026-12-07T11:50:00Z")
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "House bank", "candidate_id": first["id"], "request_id": "request-000000000001"})
        old = equipment.pin(document, signature, request_id, first)
        second = self.candidate(value=12.7, stamp=STAMP, label="gateway")
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "New house bank", "candidate_id": second["id"], "request_id": "request-000000000002", "replaces": old["id"]})
        replacement = equipment.pin(document, signature, request_id, second)
        self.assertEqual(len(document["equipment"]), 2)
        self.assertIn("replaced_at", old)
        self.assertEqual(replacement["replaces"], old["id"])
        self.assertEqual([row["name"] for row in document["equipment"] if "replaced_at" not in row], ["New house bank"])

    def test_corrupt_or_unsupported_registry_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            target = config / "equipment.json"
            target.write_text("not json")
            with self.assertRaisesRegex(ValueError, "could not be read"):
                equipment.load(config)
            target.write_text(json.dumps({"version": 2, "revision": 0, "equipment": [], "draft": None, "requests": {}}))
            with self.assertRaisesRegex(ValueError, "unsupported format"):
                equipment.load(config)


class HomepageEquipmentTests(unittest.TestCase):
    def record(self, record_id: str, name: str, unit: str, value: float, observed_at: str, *, pinned=True, replaced_at=None):
        row = {"id": record_id, "kind": "battery" if unit == "V" else "generator-hours", "name": name,
               "value": value, "unit": unit, "observed_at": observed_at, "added_at": STAMP,
               "pinned": pinned, "source": {"type": "Signal K", "source_path": "p", "label": "can0", "binding": "a" * 64}}
        if replaced_at:
            row["replaced_at"] = replaced_at
        return row

    def test_pinned_tiles_show_active_count_last_observed_and_layout(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            document = {"version": 1, "revision": 4, "draft": None, "requests": {}, "equipment": [
                self.record("1" * 32, "House bank", "V", 12.4, STAMP),
                self.record("2" * 32, "Generator", "h", 123.5, "2026-12-07T11:58:00Z"),
                self.record("3" * 32, "Old house bank", "V", 12.0, "2026-12-01T10:00:00Z", replaced_at=STAMP),
                self.record("4" * 32, "Not pinned", "V", 12.1, STAMP, pinned=False),
            ]}
            (config / "equipment.json").write_text(json.dumps(document))
            loopback = {"CONTROL_PANEL_HOST": "127.0.0.1", "CONTROL_PANEL_PORT": "8780"}
            tiles = render_homepage.pinned_tiles(config, loopback, "boat")
            self.assertEqual([tile.name for tile in tiles], ["House bank", "Generator"])
            self.assertEqual(tiles[0].description, "12.4 V · Last observed 07 Dec 2026, 11:59 UTC")
            self.assertIsNone(tiles[0].href)
            services = render_homepage.services_yaml(tiles)
            self.assertEqual(services.count('    - "'), 2)
            self.assertIn("House bank", services)
            self.assertNotIn("Old house bank", services)
            lan_tiles = render_homepage.pinned_tiles(config, {"CONTROL_PANEL_HOST": "0.0.0.0", "CONTROL_PANEL_PORT": "8780"}, "boat")
            self.assertEqual(lan_tiles[0].href, "http://boat.local:8780/?tab=equipment&equipment=" + "1" * 32)


if __name__ == "__main__":
    unittest.main()
