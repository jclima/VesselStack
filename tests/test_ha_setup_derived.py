"""Focused tests for Home Assistant readings derived from more than one source."""
import datetime
import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ha-setup"), str(ROOT / "displays")]
import catalog  # noqa: E402
import hasetup_render as render  # noqa: E402
import inventory  # noqa: E402


NOW = datetime.datetime(2026, 1, 1, 12, 0, 30, tzinfo=datetime.timezone.utc)
URL = "http://127.0.0.1:3000"


class DerivedReadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import jinja2
        except ImportError:
            raise unittest.SkipTest("jinja2 is not installed")
        cls.jinja2 = jinja2

    def out(self, answers=None):
        tree = catalog.extract_leaves(json.loads((ROOT / "tests/fixtures/signalk-self-twin.json").read_text()), NOW)
        inv = inventory.build(inventory.load_readings(), answers, {"ok": True, "error": None, **tree}, None)
        return inv, render.render(inv, "us_customary", "Test Boat", URL, "", inv["pins"])

    def env(self, states):
        env = self.jinja2.Environment(loader=self.jinja2.DictLoader({
            render.TEMPLATE_IMPORT: (ROOT / "ha-setup/signalk.jinja").read_text()
        }))

        def is_number(value):
            try:
                return str(value).strip() != "" and math.isfinite(float(value))
            except (TypeError, ValueError):
                return False

        def state(entity):
            return str(states.get(entity, "unavailable"))

        env.filters["is_number"] = is_number
        env.globals.update(states=state, has_value=lambda entity: state(entity) not in {"", "unknown", "unavailable"})
        return env

    def render_row(self, row, states):
        return self.env(states).from_string(row).render().strip()

    @staticmethod
    def rows(out):
        return {row["name"]: row for group in out.build.templates for rows in group.values() for row in rows}

    def test_engine_running_requires_honest_rpm_coverage_and_recovers(self):
        _inv, out = self.out()
        row = next(row for group in out.build.templates for row in group.get("binary_sensor", [])
                   if row["name"] == "VesselStack engines running")
        rpms = list(out.build.ent["engine"].values())
        states = {rpms[0]["rpm"]: "0", rpms[1]["rpm"]: "0"}
        self.assertEqual(self.render_row(row["availability"], states), "True")
        self.assertEqual(self.render_row(row["state"], states), "False")
        states[rpms[0]["rpm"]] = "301"
        states[rpms[1]["rpm"]] = "unavailable"
        self.assertEqual(self.render_row(row["availability"], states), "True")
        self.assertEqual(self.render_row(row["state"], states), "True")
        states[rpms[0]["rpm"]] = "not-a-number"
        self.assertEqual(self.render_row(row["availability"], states), "False")
        states[rpms[0]["rpm"]] = "-1"
        states[rpms[1]["rpm"]] = "0"
        self.assertEqual(self.render_row(row["availability"], states), "False")
        states[rpms[0]["rpm"]] = "0"
        self.assertEqual(self.render_row(row["availability"], states), "True")

    def test_derived_fuel_values_need_all_valid_nonnegative_inputs(self):
        _inv, out = self.out()
        rows = self.rows(out)
        total = rows["VesselStack total fuel rate"]
        remaining = rows["VesselStack fuel remaining"]
        rates = [engine["fuel_rate"] for engine in out.build.ent["engine"].values()]
        volumes = [ents["volume"] for ents in out.build.ent["tank"].values() if "volume" in ents]
        states = {**{entity: "1" for entity in rates}, **{entity: "100" for entity in volumes}}
        self.assertEqual(self.render_row(total["availability"], states), "True")
        self.assertEqual(self.render_row(total["state"], states), "2.0")
        self.assertEqual(self.render_row(remaining["availability"], states), "True")
        for entity in (rates[0], volumes[0]):
            states[entity] = "unavailable"
            row = total if entity in rates else remaining
            self.assertEqual(self.render_row(row["availability"], states), "False")
            states[entity] = "-1"
            self.assertEqual(self.render_row(row["availability"], states), "False")
            states[entity] = "bad"
            self.assertEqual(self.render_row(row["availability"], states), "False")
            states[entity] = "1" if entity in rates else "100"
        self.assertEqual(self.render_row(total["availability"], states), "True")
        states[rates[0]] = "0"
        self.assertEqual(self.render_row(total["state"], states), "1.0")
        self.assertEqual(self.render_row(remaining["availability"], states), "True")

    def test_missing_engine_flow_capability_disables_fleet_derivatives(self):
        inv, _out = self.out()
        inv["engines"][1]["fuel_rate"] = False
        out = render.render(inv, "us_customary", "Test Boat", URL, "", inv["pins"])
        self.assertNotIn("fuel_rate_total", out.build.ent["tpl"])
        self.assertNotIn("fuel_endurance", out.build.ent["tpl"])
        self.assertNotIn("fuel_range", out.build.ent["tpl"])


if __name__ == "__main__":
    unittest.main()
