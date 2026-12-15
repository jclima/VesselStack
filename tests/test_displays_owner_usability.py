"""Owner-facing catalogue names and recovery steps."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "displays"))
import catalog
import displayctl
import editor
import schema


class OwnerUsabilityTests(unittest.TestCase):
    def test_catalogue_has_both_engine_temperature_paths(self):
        paths = {entry["path"] for entry in catalog.load_catalog()["entries"]}
        self.assertIn("propulsion.*.temperature", paths)
        self.assertIn("propulsion.*.coolantTemperature", paths)

    def test_plain_names_keep_short_firmware_labels(self):
        config = {"instruments": {}, "displays": {}}
        rows = catalog.merged_catalog(catalog.load_catalog(), None, "metric", config, schema.load_registry())
        rows = {row["catalog_key"]: row for row in rows}
        for key, label in (("sog", "Speed over ground"), ("awa", "Wind angle"), ("depth", "Depth")):
            self.assertEqual(rows[key]["label"], label)
            self.assertLessEqual(len(rows[key]["definition"]["label"]), 16)
        self.assertTrue(rows["batt_soc"]["label"].startswith("Battery charge"))
        self.assertEqual(rows["sog"]["definition"]["label"], "SOG")

    def test_errors_give_a_next_step_without_widening_network_access(self):
        for code in (1, 2, 3, 4):
            error = editor.EditError("A setting needs attention.", code)
            self.assertIn("Next step:", error.errors[0])
            self.assertNotIn("lan all", str(error))
        self.assertIn("Next step:", displayctl.error_text("Cannot open your file."))

    def test_owner_speed_presets_keep_knots_and_pressure_keeps_existing_conversion(self):
        for units in catalog.UNIT_SYSTEMS:
            self.assertEqual(catalog.resolve_quantity("speed", units), ("m/s->kn", "kn"))
        self.assertEqual(catalog.resolve_quantity("pressure", "metric"), ("Pa->bar", "bar"))
