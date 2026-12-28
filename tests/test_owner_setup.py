import importlib.util
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("owner_setup", Path(__file__).parents[1] / "control-panel" / "owner_setup.py")
assert SPEC and SPEC.loader
owner_setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(owner_setup)


class OwnerSetupTests(unittest.TestCase):
    def test_route_is_fixed_and_draft_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            draft = owner_setup.save_draft(root, {"route": "bluetooth", "choices": {"adapter": "sensor", "unsafe": "drop"}})
            self.assertEqual(draft["route"], "bluetooth")
            self.assertEqual(draft, {"route": "bluetooth"})
            self.assertEqual(owner_setup.read(root, directory)["draft"]["route"], "bluetooth")
            with self.assertRaises(ValueError):
                owner_setup.save_draft(root, {"route": "run-command"})

    def test_evidence_distinguishes_adapter_from_traffic_and_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            result = owner_setup.read(root, directory)
            self.assertIn(result["boundaries"]["traffic"], {"verified", "not verified"})
            self.assertEqual(result["boundaries"]["reading"], "not verified")
            self.assertEqual(result["history"].get("status"), "not verified")
            self.assertTrue(result["storage"]["path"])
            self.assertEqual({item["id"] for item in result["features"]}, {"displays", "bluetooth", "backup", "history"})

    def test_bluetooth_help_is_offline_and_the_docs_link_points_at_a_real_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "config").mkdir()
            features = {item["id"]: item for item in owner_setup.read(root, directory)["features"]}
        bluetooth = features["bluetooth"]
        self.assertGreaterEqual(len(bluetooth["help"]), 3)
        self.assertTrue(any("Devices & services" in line for line in bluetooth["help"]))
        self.assertTrue(any("bluetoothctl list" in line for line in bluetooth["help"]))
        self.assertTrue(bluetooth["guide"].endswith("/docs/REFERENCE.md#bluetooth-for-home-assistant"))
        self.assertEqual(features["backup"]["tab"], "backups")
        self.assertNotIn("field", features["backup"])
        reference = (Path(__file__).resolve().parents[1] / "docs" / "REFERENCE.md").read_text()
        self.assertIn("\n#### Bluetooth for Home Assistant\n", reference)

    def test_first_can_observation_is_only_a_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "config").mkdir()
            owner_setup._RX_BASELINES.clear()
            with mock.patch.object(owner_setup, "_adapter_evidence", side_effect=[{"serial_links": [], "can_interfaces": ["can0"], "rx_packets": {"can0": 10}, "status": "discovered"}, {"serial_links": [], "can_interfaces": ["can0"], "rx_packets": {"can0": 11}, "status": "discovered"}]):
                first = owner_setup.read(root, directory, {})
                second = owner_setup.read(root, directory, {})
            self.assertEqual(first["boundaries"]["traffic"], "waiting for a change")
            self.assertEqual(second["boundaries"]["traffic"], "verified")

    def test_last_known_is_not_fresh_and_generator_reading_counts(self):
        observed = {"observed_at": "2026-12-07T10:00:00Z", "value": 100.5, "unit": "h", "source": "Signal K",
                    "source_path": "propulsion.generator.runTime", "label": "simulator"}
        stale = lambda settings: [dict(observed, fresh=False)]
        generator = lambda settings: [dict(observed, fresh=True)]
        self.assertEqual(owner_setup._equipment_evidence({}, stale)["status"], "last known")
        self.assertEqual(owner_setup._equipment_evidence({}, generator)["status"], "fresh")

    def test_pinned_readings_match_source_binding_exactly_and_keep_featured_reading(self):
        candidates = [
            {"id": "a", "observed_at": "2026-12-27T10:00:00Z", "value": 12.4, "unit": "V", "source": "Signal K", "source_path": "electrical.batteries.house.voltage", "label": "house", "fresh": True},
            {"id": "b", "observed_at": "2026-12-27T09:59:00Z", "value": 13.1, "unit": "V", "source": "Signal K", "source_path": "electrical.batteries.start.voltage", "label": "start", "fresh": True},
        ]
        pinned = [{"id": "1" * 32, "name": "House bank", "pinned": True,
                   "source": {"binding": "a"}},
                  {"id": "2" * 32, "name": "Retired", "pinned": True,
                   "replaced_at": "2026-12-27T10:01:00Z", "source": {"binding": "b"}}]
        result = owner_setup._equipment_evidence({}, lambda _settings: candidates, pinned)
        self.assertEqual([item["equipment_name"] for item in result["pinned"]], ["House bank"])
        self.assertEqual(result["measurement"]["value"], 12.4)

    def test_display_recommendation_follows_observed_source(self):
        state = {"reading": {"sources": []}, "history": {"status": "not verified"}}
        self.assertEqual(owner_setup._features({}, state)[0]["status"], "check-source")
        state["reading"]["sources"] = ["Signal K"]
        self.assertEqual(owner_setup._features({}, state)[0]["status"], "available")
        self.assertEqual(owner_setup._features({"DISPLAYS_ENABLE": "true"}, state)[0]["status"], "enabled")

    def test_history_requires_a_timestamped_equipment_row(self):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        self.assertTrue(owner_setup._saved_measurement("electrical.batteries.house.voltage", now))
        self.assertFalse(owner_setup._saved_measurement("navigation.position", now))
        self.assertFalse(owner_setup._saved_measurement("propulsion.generator.runTime", "not a timestamp"))

    def test_history_never_uses_admin_token_as_read_evidence(self):
        result = owner_setup._history({"INFLUXDB_RAW_BUCKET": "raw", "INFLUXDB_ORG": "boat", "INFLUXDB_TOKEN": "admin"}, "/tmp/boat-data")
        self.assertEqual(result["status"], "not verified")


    def test_clear_replaces_a_corrupt_state_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            state = root / "config" / "owner-setup.json"
            state.write_text("{not json")
            with self.assertRaises(ValueError):
                owner_setup.read(root, directory)
            owner_setup.clear_draft(root)
            self.assertEqual(owner_setup.read(root, directory)["draft"], None)
            owner_setup.save_draft(root, {"route": "signalk"})
            owner_setup.clear_draft(root)
            self.assertIsNone(owner_setup.read(root, directory)["draft"])

    def test_state_directory_is_created_private(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "install"
            root.mkdir()
            owner_setup.save_draft(root, {"route": "signalk"})
            self.assertEqual((root / "config").stat().st_mode & 0o777, 0o700)

    def test_history_survives_http_protocol_errors(self):
        import http.client

        settings = {"INFLUXDB_RAW_BUCKET": "raw", "INFLUXDB_ORG": "boat", "INFLUXDB_READ_TOKEN": "read"}
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=http.client.BadStatusLine("x")):
            self.assertEqual(owner_setup._history(settings, "/tmp/boat-data")["status"], "not verified")

    def test_findmnt_runs_with_the_given_environment(self):
        seen = {}

        def run(argv, **kwargs):
            seen.update(kwargs)
            return mock.Mock(stdout="/ /dev/x ext4\n")

        with mock.patch.object(owner_setup.subprocess, "run", side_effect=run):
            result = owner_setup._storage("/tmp", {"PATH": "/usr/bin"})
        self.assertEqual(seen["env"], {"PATH": "/usr/bin"})
        self.assertEqual(result["mount"], "/ /dev/x ext4")


if __name__ == "__main__":
    unittest.main()
