"""Synthetic dashboard coverage for small, partial and twin boats."""
import copy
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ha-setup"))
sys.path.insert(0, str(ROOT / "displays"))
import catalog  # noqa: E402
import hasetup_render as render  # noqa: E402
import inventory  # noqa: E402

from test_ha_setup_render import NOW, tree_of  # noqa: E402


def _node(tree, path):
    node = tree
    for part in path.split("."):
        node = node[part]
    return copy.deepcopy(node)


def _small_tree():
    source = tree_of("signalk-self-single-docked")
    out = {}
    for path in ("electrical.batteries.house.voltage", "navigation.position"):
        node = out
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = _node(source, path)
    return out


def _inventory(tree=None):
    tree = _small_tree() if tree is None else tree
    live = {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}
    return inventory.build(inventory.load_readings(), None, live, None)


def _text(value):
    if isinstance(value, dict):
        return " ".join(_text(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return " ".join(_text(v) for v in value)
    return str(value)


def _is_number(value):
    try:
        float(value)
        return not isinstance(value, bool)
    except (TypeError, ValueError):
        return False


class DashboardTests(unittest.TestCase):
    @staticmethod
    def _render_markdown(template, states):
        try:
            import jinja2
        except ImportError:
            raise unittest.SkipTest("jinja2 is not installed")
        env = jinja2.Environment()
        env.filters["is_number"] = lambda value: str(value).strip() != "" and _is_number(value)
        env.globals.update(
            states=lambda entity: states.get(entity, "unavailable"),
            has_value=lambda entity: entity in states and states[entity] not in ("", "unknown", "unavailable"),
            state_attr=lambda entity, attr: "%" if attr == "unit_of_measurement" and entity.endswith("soc") else "V",
            is_state=lambda entity, state: states.get(entity) == state,
        )
        return env.from_string(template).render()

    def test_partial_probe_has_no_empty_views_and_keeps_voltage_fallback(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        dashboard = render.build_dashboard(out.build)
        self.assertEqual([v["title"] for v in dashboard["views"]], ["Boat", "Energy & comfort", "Away", "System"])
        self.assertTrue(all(view["sections"] and all(section["cards"] for section in view["sections"])
                            for view in dashboard["views"]))
        boat = dashboard["views"][0]
        boat_text = _text(boat)
        self.assertIn("has_value('sensor.vesselstack_battery_house_charge')", boat_text)
        self.assertIn("sensor.vesselstack_battery_house_voltage", boat_text)
        self.assertIn("sensor.vesselstack_position", boat_text)

    def test_native_views_and_history_are_scoped_to_reported_banks(self):
        for tree in ({}, _small_tree(), tree_of("signalk-self-single-docked"), tree_of("signalk-self-twin")):
            out = render.render(_inventory(tree), "metric", "Test Boat", "http://127.0.0.1:3000")
            views = render.build_dashboard(out.build)["views"]
            paths = [view["path"] for view in views]
            self.assertEqual(len(paths), len(set(paths)))
            self.assertLessEqual(len(paths), 5)
            # Include foreign IDs too. Comfort uses the bare prefix to filter its own sensors.
            ids = set(re.findall(r"\b(?:binary_)?sensor\.[a-z0-9_]+\b", _text(views)))
            self.assertFalse(ids - {"sensor.vesselstack_"} - set(out.entities))
            for view in views:
                self.assertRegex(view["path"], r"^[a-z][a-z-]+$")
                self.assertEqual(view["type"], "sections")
                for section in view["sections"]:
                    self.assertEqual(section["type"], "grid")
                    for card in section["cards"]:
                        self.assertIn(card["type"], {"heading", "markdown", "map", "history-graph", "gauge", "tile"})
                        self.assertFalse(set(card) & {"tap_action", "hold_action", "double_tap_action", "features"})
                        for condition in card.get("visibility", []):
                            self.assertIn(condition["entity"], out.entities)
                            self.assertEqual(condition["condition"], "state")
                            self.assertEqual(len(set(condition) & {"state", "state_not"}), 1)
            away = _text(views[paths.index("away")])
            for required in ("Captain’s Briefing", "Remote Watch", "Shore power · **unavailable**"):
                self.assertIn(required, away)
            for forbidden in ("states.sensor", "latitude", "longitude", "forecast", "switch.", "http"):
                self.assertNotIn(forbidden, away)
            self.assertIn("Sensor audit", _text(views[paths.index("system")]))
            energy = views[paths.index("energy-comfort")]["sections"]
            self.assertEqual(len(energy), len(out.build.ent["battery"]) + 1)
            for section, bank in zip(energy, out.build.ent["battery"].values()):
                self.assertIn("Battery Detective", _text(section))
                graphs = [c for c in section["cards"] if c["type"] == "history-graph"]
                self.assertTrue(all(c["hours_to_show"] == 24 for c in graphs))
                plotted = {item["entity"] for graph in graphs for item in graph["entities"]}
                self.assertTrue(plotted <= set(bank.values()))
                if tree == _small_tree():
                    self.assertEqual(plotted, {bank["voltage"]})
            if not tree:
                self.assertIn("No battery bank configured", away)
                self.assertNotIn("rest", out.build.package())

    def test_away_never_substitutes_zero_or_reuses_a_stale_value(self):
        b = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000").build
        bank = b.ent["battery"]["house"]
        states = {bank["voltage"]: "12.4", b.quality[bank["voltage"]]: "fresh",
                  bank["current"]: "unknown", b.quality[bank["current"]]: "fresh",
                  bank["soc"]: "93", b.quality[bank["soc"]]: "stale", b.ent["pos"]: "stale"}
        result = self._render_markdown(_text(render._away(b)), states)
        for expected in ("Position · **stale**", "Charge · **stale**", "Voltage · **12.4 V · fresh**",
                         "Net current · **unavailable**", "Cabin temperature · **unavailable**"):
            self.assertIn(expected, result)
        self.assertIn("House voltage · **12.4 V · fresh**", result)
        self.assertNotIn("93", result)
        self.assertNotIn("0 A", result)
        states.update({bank["soc"]: "0", b.quality[bank["soc"]]: "fresh"})
        recovered = self._render_markdown(_text(render._away(b)), states)
        self.assertIn("House charge · **0 ", recovered)
        self.assertNotIn("House voltage", recovered)

    def test_position_stale_and_recovery_map_visibility(self):
        inv = _inventory()
        out = render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000")
        where = next(s for s in render.build_dashboard(out.build)["views"][0]["sections"]
                     if any(c.get("type") == "heading" and c.get("heading") == "Location & tide" for c in s["cards"]))
        cards = where["cards"]
        stale = next(c for c in cards if c.get("type") == "markdown")
        map_card = next(c for c in cards if c.get("type") == "map")
        self.assertEqual(stale["visibility"][0]["state_not"], "fresh")
        self.assertEqual(map_card["visibility"][0]["state"], "fresh")

    def test_generated_markdown_handles_zero_soc_voltage_fallback_and_unknown_rpm(self):
        self.assertEqual(self._render_markdown(render._battery_value("sensor.soc", "sensor.voltage"),
                                               {"sensor.soc": "0", "sensor.voltage": "12.4"}).strip(), "0 %")
        self.assertEqual(self._render_markdown(render._battery_value("sensor.soc", "sensor.voltage"),
                                               {"sensor.voltage": "12.4"}).strip(), "12.4 V")
        self.assertEqual(self._render_markdown(render._engine_state("sensor.rpm"), {}).strip(), "unknown")

    def test_rendered_coverage_shows_gap_then_recovers(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        template = render._coverage(out.build, detail=True)
        stale = self._render_markdown(template, {"sensor.vesselstack_battery_house_voltage": "12.4",
                                                  "sensor.vesselstack_position": "stale"})
        self.assertIn("Coverage gaps", stale)
        self.assertIn("Position", stale)
        fresh = self._render_markdown(template, {"sensor.vesselstack_battery_house_voltage": "12.4",
                                                  "sensor.vesselstack_position": "fresh"})
        self.assertIn("Core readings are being monitored.", fresh)

    def test_boat_coverage_count_links_to_system_only_when_incomplete(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        template = render._coverage(out.build)
        partial = self._render_markdown(template, {"sensor.vesselstack_battery_house_voltage": "12.4"})
        self.assertIn("of", partial)
        self.assertIn("See **System** for missing readings.", partial)
        complete_states = {entity: "1" for entity in out.entities}
        complete_states["sensor.vesselstack_position"] = "fresh"
        complete = self._render_markdown(template, complete_states)
        self.assertNotIn("See **System** for missing readings.", complete)

    def test_boat_has_no_empty_comfort_upsell_or_duplicate_battery_tiles(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        dashboard = render.build_dashboard(out.build)
        boat_text = _text(dashboard["views"][0])
        self.assertNotIn("No temperature or humidity readings", boat_text)
        boat = next(view for view in dashboard["views"] if view["title"] == "Boat")
        aboard = [section for section in boat["sections"]
                  if any(card.get("heading") == "Aboard" for card in section["cards"])]
        self.assertFalse(aboard, "Aboard should not duplicate battery detail when it has no non-battery cards")
        comfort = next(view for view in dashboard["views"] if view["title"] == "Energy & comfort")
        self.assertIn("battery_house_charge", _text(comfort))

    def test_empty_probe_still_has_populated_system_and_unknown_rpm(self):
        inv = _inventory({})
        out = render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000")
        dashboard = render.build_dashboard(out.build)
        self.assertTrue(all(view["sections"] and all(section["cards"] for section in view["sections"])
                            for view in dashboard["views"]))
        system = next(view for view in dashboard["views"] if view["title"] == "System")
        self.assertIn("No core readings are configured", _text(system))
        rpm = render._engine_state("sensor.vesselstack_engine_port_rpm")
        self.assertIn("unknown", rpm)

    def test_system_detail_names_and_gap_count_are_generated(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        detail = _text(next(view for view in render.build_dashboard(out.build)["views"] if view["title"] == "System"))
        self.assertIn("Coverage gaps", detail)
        self.assertIn("Battery house voltage", detail)
        self.assertIn("Position", detail)
        self.assertEqual(detail.count("Battery house voltage"), 1)

    def test_twin_dashboard_has_no_fuel_range_or_endurance_without_complete_sources(self):
        tree = tree_of("signalk-self-twin")
        live = {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}
        inv = inventory.build(inventory.load_readings(), None, live, None)
        dashboard = render.build_dashboard(render.Build(inv, "metric", "Twin", "http://127.0.0.1:3000", False, inv["pins"]))
        text = _text(dashboard).lower()
        self.assertNotIn("fuel range", text)
        self.assertNotIn("fuel endurance", text)


if __name__ == "__main__":
    unittest.main()
