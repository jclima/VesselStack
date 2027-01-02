"""Synthetic dashboard coverage for small, partial and twin boats."""
import copy
import json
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


class _FakeState:
    def __init__(self, state, reported):
        self.state, self.last_reported = state, reported


class _States:
    """Home Assistant's template ``states``: callable (``states('sensor.x')``) and by attribute
    (``states.sensor.x``, None when the entity does not exist). ``reported`` gives ``last_reported`` times."""

    def __init__(self, values, reported=None):
        self._values, self._reported = values, reported or {}

    def __call__(self, entity):
        return self._values.get(entity, "unavailable")

    def __getattr__(self, domain):
        outer = self

        class _Domain:
            def __iter__(self):   # the comfort cards loop over states.sensor; no foreign sensors here
                return iter(())

            def __getattr__(self, object_id):
                entity = f"{domain}.{object_id}"
                if entity not in outer._values:
                    return None
                return _FakeState(outer._values[entity], outer._reported.get(entity))
        return _Domain()


_NOW_CALLS: list = []


class DashboardTests(unittest.TestCase):
    @staticmethod
    def _render_markdown(template, states, reported=None):
        try:
            import jinja2
        except ImportError:
            raise unittest.SkipTest("jinja2 is not installed")
        env = jinja2.Environment()
        env.filters["is_number"] = lambda value: str(value).strip() != "" and _is_number(value)
        env.globals.update(
            states=_States(states, reported),
            has_value=lambda entity: entity in states and states[entity] not in ("", "unknown", "unavailable"),
            state_attr=lambda entity, attr: "%" if attr == "unit_of_measurement" and entity.endswith("soc") else "V",
            is_state=lambda entity, state: states.get(entity) == state,
            as_local=lambda moment: moment,
            now=lambda: _NOW_CALLS.append(1) or 'now',
        )
        return env.from_string(template).render()

    def test_partial_probe_has_no_empty_views_and_keeps_voltage_fallback(self):
        out = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000")
        dashboard = render.build_dashboard(out.build)
        self.assertEqual([v["title"] for v in dashboard["views"]], ["Boat", "Energy & comfort", "Check before leaving", "System"])
        self.assertTrue(all(view["sections"] and all(section["cards"] for section in view["sections"])
                            for view in dashboard["views"]))
        boat = dashboard["views"][0]
        boat_text = _text(boat)
        self.assertIn("is_state('sensor.vesselstack_battery_house_charge_source_status', 'fresh')", boat_text)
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
            for required in ("Latest readings", "Power and batteries", "Shore power · **unavailable**"):
                self.assertIn(required, away)
            for forbidden in ("in states.sensor", "latitude", "longitude", "forecast", "switch.", "http"):
                self.assertNotIn(forbidden, away)
            self.assertIn("Sensor audit", _text(views[paths.index("system")]))
            energy = views[paths.index("energy-comfort")]["sections"]
            self.assertEqual(len(energy), len(out.build.ent["battery"]) + 1)
            for section, bank in zip(energy, out.build.ent["battery"].values()):
                self.assertIn("Battery banks · ", _text(section))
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
        # The only bank, seen by the probe alone: named by its id, not called the house bank.
        self.assertIn("Battery house (role other or not set) voltage · **12.4 V · fresh**", result)
        self.assertNotRegex(result, NAMED_HOUSE)
        self.assertIn("Role · **other or not set**", result)
        self.assertNotIn("93", result)
        self.assertNotIn("0 A", result)
        states.update({bank["soc"]: "0", b.quality[bank["soc"]]: "fresh"})
        recovered = self._render_markdown(_text(render._away(b)), states)
        self.assertIn("Battery house (role other or not set) charge · **0 ", recovered)
        self.assertNotIn("(role other or not set) voltage", recovered)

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
        b = render.render(_inventory(), "metric", "Test Boat", "http://127.0.0.1:3000").build
        bank = b.ent["battery"]["house"]
        cond, charge, voltage = render._bank_state_text(b, bank)
        line = "{% if " + cond + " %}" + charge + "{% else %}" + voltage + "{% endif %}"
        fresh = {b.quality[bank["soc"]]: "fresh", b.quality[bank["voltage"]]: "fresh"}
        zero = self._render_markdown(line, {**fresh, bank["soc"]: "0", bank["voltage"]: "12.4"}).strip()
        self.assertRegex(zero, r"^0 \S* · fresh$")          # a fresh 0 % charge, not the voltage
        self.assertEqual(self._render_markdown(line, {**fresh, bank["voltage"]: "12.4"}).strip(), "12.4 V · fresh")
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
        gaps = render._coverage(out.build, detail=True)      # the gap list names each reading once
        self.assertEqual(gaps.count("Battery house voltage") + gaps.count("battery house voltage"), 1)

    def test_twin_dashboard_has_no_fuel_range_or_endurance_without_complete_sources(self):
        tree = tree_of("signalk-self-twin")
        live = {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}
        inv = inventory.build(inventory.load_readings(), None, live, None)
        dashboard = render.build_dashboard(render.Build(inv, "metric", "Twin", "http://127.0.0.1:3000", False, inv["pins"]))
        text = _text(dashboard).lower()
        self.assertNotIn("fuel range", text)
        self.assertNotIn("fuel endurance", text)


def _banks_tree(*ids):
    """Fictional Signal K document with the docked fixture's house readings copied to each bank id."""
    bank = _node(tree_of("signalk-self-single-docked"), "electrical.batteries.house")
    return {"electrical": {"batteries": {ident: copy.deepcopy(bank) for ident in ids}}}


def _role_build(tree, answers=None, profile=None):
    live = {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}
    inv = inventory.build(inventory.load_readings(), answers, live, profile)
    return render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000").build


# Declared in a (fictional) boat profile: house bank "b", starter bank "a". "a" sorts first.
PROFILE = {"engines": [], "tanks": [], "batteries": [{"id": "b", "label": "House", "role": "house"},
                                                     {"id": "a", "label": "Start", "role": "starter"}]}


class BatteryRoleTests(unittest.TestCase):
    render_markdown = staticmethod(DashboardTests._render_markdown)

    @staticmethod
    def _fresh(b, slug, soc="80", voltage="12.9"):
        bank = b.ent["battery"][slug]
        return {bank["soc"]: soc, b.quality[bank["soc"]]: "fresh",
                bank["voltage"]: voltage, b.quality[bank["voltage"]]: "fresh"}

    def _briefing(self, b, states):
        return self.render_markdown(_text(render._away(b)["sections"][0]), states)

    def _boat_summary(self, b):
        return render.build_dashboard(b)["views"][0]["sections"][0]["cards"][1]["content"]

    def test_declared_house_bank_is_the_headline_when_the_starter_sorts_first(self):
        b = _role_build(_banks_tree("a", "b"), profile=PROFILE)
        self.assertEqual([(r["id"], r["role"], r["label"]) for r in b.inv["batteries"]],
                         [("a", "starter", "Start"), ("b", "house", "House")])
        states = {**self._fresh(b, "a", "99", "13.1"), **self._fresh(b, "b", "42", "12.2")}
        briefing = self._briefing(b, states)
        self.assertIn("House bank charge · **42 ", briefing)
        self.assertNotIn("99", briefing)
        self.assertNotIn("13.1", briefing)
        summary = self._boat_summary(b)
        self.assertIn("sensor.vesselstack_battery_b_charge", summary)
        self.assertNotIn("battery_a_", summary)
        # Power and batteries still shows each bank under its own label and role.
        watch = self.render_markdown(_text(render._away(b)["sections"][1]), states)
        self.assertIn("Start battery", watch)
        self.assertIn("House battery", watch)
        self.assertIn("Role · **starter**", watch)
        self.assertIn("Role · **house**", watch)

    def test_missing_house_bank_is_kept_and_reported_not_replaced_by_the_starter(self):
        b = _role_build(_banks_tree("a"), profile=PROFILE)
        self.assertEqual([(r["id"], r["role"], r["detected"]) for r in b.inv["batteries"]],
                         [("a", "starter", True), ("b", "house", False)])
        house = b.ent["battery"]["b"]
        states = {**self._fresh(b, "a", "99", "13.1"),
                  b.quality[house["soc"]]: "missing", b.quality[house["voltage"]]: "missing"}
        briefing = self._briefing(b, states)
        self.assertIn("House bank voltage · **missing**", briefing)
        self.assertNotIn("13.1", briefing)
        self.assertNotIn("99", briefing)
        self.assertIn("battery_b_", self._boat_summary(b))
        self.assertNotIn("battery_a_", self._boat_summary(b))
        # With no state at all (Home Assistant not polled yet) the headline says unavailable.
        self.assertIn("House bank voltage · **unavailable**", self._briefing(b, self._fresh(b, "a")))

    def test_several_banks_of_unknown_role_are_not_guessed(self):
        b = _role_build(_banks_tree("shunt", "start"))
        self.assertEqual({r["role"] for r in b.inv["batteries"]}, {"other"})
        briefing = self._briefing(b, {**self._fresh(b, "shunt"), **self._fresh(b, "start")})
        self.assertIn("House bank · **not identified**. Power and batteries lists each bank.", briefing)
        self.assertNotIn("12.9", briefing)
        summary = self._boat_summary(b)
        self.assertIn("House bank: **not identified**", summary)
        self.assertNotIn("sensor.vesselstack_battery_", summary)
        # Every bank still has its own Power and batteries card, Battery banks section and audit card.
        view = render.build_dashboard(b)
        away = _text(view["views"][[v["path"] for v in view["views"]].index("away")])
        self.assertEqual(away.count("Role · **other or not set**"), 2)
        energy = _text(view["views"][[v["path"] for v in view["views"]].index("energy-comfort")])
        self.assertIn("Battery banks · Shunt", energy)
        self.assertIn("Battery banks · Start", energy)
        audit = _text(view["views"][-1])
        self.assertIn("Battery shunt voltage", audit)
        self.assertIn("Battery start voltage", audit)

    def test_a_starter_alone_is_never_the_headline(self):
        b = _role_build(_banks_tree("a"), answers={"batteries": [{"id": "a", "label": "Start", "role": "starter"}]})
        briefing = self._briefing(b, self._fresh(b, "a"))
        self.assertIn("House bank · **not identified**", briefing)
        self.assertNotIn("12.9", briefing)
        self.assertIn("House bank: **not identified**", self._boat_summary(b))

    def test_legacy_saved_answers_with_every_bank_as_house_are_kept_but_not_guessed(self):
        # Earlier generators saved every probed bank as role house. The answers still win; no bank is picked.
        saved = inventory.validate_answers({"batteries": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]})
        b = _role_build(_banks_tree("a", "b"), answers=saved, profile=PROFILE)
        self.assertEqual([(r["id"], r["role"], r["label"]) for r in b.inv["batteries"]],
                         [("a", "house", "A"), ("b", "house", "B")])
        self.assertIn("House bank · **not identified**", self._briefing(b, {**self._fresh(b, "a"), **self._fresh(b, "b")}))
        self.assertEqual(set(b.ent["battery"]), {"a", "b"})   # same entity ids as before

    def test_entity_ids_do_not_move_when_the_profile_adds_roles(self):
        plain = _role_build(_banks_tree("a", "b"))
        declared = _role_build(_banks_tree("a", "b"), profile=PROFILE)
        self.assertEqual(plain.ent["battery"], declared.ent["battery"])
        self.assertEqual(set(plain.reg.ids), set(declared.reg.ids))


REV3 = json.loads((ROOT / "tests/fixtures/ha-revision-3/saved-answers.json").read_text())["fixtures"]


def _rev3_build(name, origins=None, profile=None, tree=None):
    """Reapply over a revision 3 installation: its saved answers and pins, with or without role origins."""
    saved = inventory.validate_answers(REV3[name]["answers"])
    if origins is None:
        origins = inventory.legacy_role_origins(saved["batteries"])
    live = {"ok": True, "error": None, **catalog.extract_leaves(tree_of(name) if tree is None else tree, NOW)}
    inv = inventory.build(inventory.load_readings(), saved, live, profile, origins, saved_pins=REV3[name]["pins"])
    return render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000", pins=inv["pins"]).build


class RevisionThreeRoleTests(unittest.TestCase):
    render_markdown = staticmethod(DashboardTests._render_markdown)

    def _away(self, b, states=None):
        return self.render_markdown(_text(render._away(b)), states or {})

    def _summary(self, b):
        return render.build_dashboard(b)["views"][0]["sections"][0]["cards"][1]["content"]

    def test_several_default_house_banks_are_not_identified(self):
        b = _rev3_build("signalk-self-twin")
        away = self._away(b, BatteryRoleTests._fresh(b, "shunt") | BatteryRoleTests._fresh(b, "start"))
        self.assertIn("House bank · **not identified**", away)
        self.assertNotIn("House bank charge", away)
        self.assertNotIn("House bank voltage", away)
        self.assertEqual(away.count("Role · **not confirmed**"), 2)
        self.assertIn("House bank: **not identified**", self._summary(b))
        self.assertEqual(set(b.ent["battery"]), {"shunt", "start"})       # no entity is dropped or renamed

    def test_prompt_order_starter_first_is_not_the_house_bank(self):
        # Revision 3's prompt made the first bank typed (here the starter) house and the rest other.
        name = "signalk-self-twin typed start first"
        b = _rev3_build(name, tree=tree_of(REV3[name]["tree"]))
        self.assertEqual([(r["id"], r["role"], r["role_origin"]) for r in b.inv["batteries"]],
                         [("start", "house", "unconfirmed"), ("shunt", "other", "unconfirmed")])
        states = BatteryRoleTests._fresh(b, "start", "99", "13.1") | BatteryRoleTests._fresh(b, "shunt", "80", "12.6")
        away = self._away(b, states)
        self.assertIn("House bank · **not identified**", away)
        self.assertNotIn("House bank charge", away)
        self.assertNotIn("House bank voltage", away)
        self.assertNotIn("13.1", away.split("Power and batteries")[0])
        self.assertEqual(away.count("Role · **not confirmed**"), 2)
        summary = self._summary(b)
        self.assertIn("House bank: **not identified**", summary)
        self.assertNotIn("sensor.vesselstack_battery_", summary)

    def test_a_single_default_house_bank_is_not_called_the_house_bank(self):
        b = _rev3_build("signalk-self-single-docked")
        away = self._away(b, BatteryRoleTests._fresh(b, "house"))
        self.assertNotRegex(away, NAMED_HOUSE)
        self.assertIn("Battery house (role not confirmed) charge · **80 ", away)   # its id and role, not "house"
        self.assertIn("Role · **not confirmed**", away)

    def test_confirmed_roles_are_trusted(self):
        b = _rev3_build("signalk-self-twin", origins={"shunt": "owner", "start": "owner"})
        self.assertIn("House bank · **not identified**", self._away(b))   # the owner confirmed two house banks
        answers_b = inventory.build(inventory.load_readings(),
                                    {"batteries": [{"id": "shunt", "label": "Shunt", "role": "house"},
                                                   {"id": "start", "label": "Start", "role": "starter"}]},
                                    {"ok": False, "error": "down", "leaves": []}, None, {"shunt": "owner", "start": "owner"})
        b = render.render(answers_b, "metric", "Test Boat", "http://127.0.0.1:3000").build
        away = self._away(b, BatteryRoleTests._fresh(b, "start", "99", "13.1"))
        self.assertIn("House bank voltage · **unavailable**", away)
        self.assertNotIn("13.1", away.split("Power and batteries")[0])

    def test_profile_resolves_a_default_house_starter(self):
        profile = {"engines": [], "tanks": [], "batteries": [{"id": "start", "label": "Start", "role": "starter"}]}
        b = _rev3_build("signalk-self-twin", profile=profile)
        self.assertEqual([(r["id"], r["role"], r["role_origin"]) for r in b.inv["batteries"]],
                         [("shunt", "house", "unconfirmed"), ("start", "starter", "profile")])
        away = self._away(b, BatteryRoleTests._fresh(b, "shunt") | BatteryRoleTests._fresh(b, "start", "99", "13.1"))
        self.assertIn("House bank · **not identified**", away)         # shunt is still unconfirmed
        self.assertIn("Role · **starter**", away)


class PrimaryBankRenderTests(unittest.TestCase):
    render_markdown = staticmethod(DashboardTests._render_markdown)
    PROFILE = {"engines": [], "tanks": [], "primary_battery": "b",
               "batteries": [{"id": "a", "label": "Fwd", "role": "house"}, {"id": "b", "label": "Aft", "role": "house"},
                             {"id": "s", "label": "Start", "role": "starter"}]}

    def test_profile_primary_is_the_headline_among_several_house_banks(self):
        b = _role_build(_banks_tree("a", "b", "s"), profile=self.PROFILE)
        states = (BatteryRoleTests._fresh(b, "a", "11", "12.0") | BatteryRoleTests._fresh(b, "b", "42", "12.2")
                  | BatteryRoleTests._fresh(b, "s", "99", "13.1"))
        briefing = self.render_markdown(_text(render._away(b)["sections"][0]), states)
        self.assertIn("House bank charge · **42 ", briefing)
        for other in ("11", "99", "13.1"):
            self.assertNotIn(other, briefing)

    def test_silent_primary_is_unavailable_never_another_bank(self):
        b = _role_build(_banks_tree("a", "s"), profile=self.PROFILE)
        states = BatteryRoleTests._fresh(b, "a", "11", "12.0") | BatteryRoleTests._fresh(b, "s", "99", "13.1")
        briefing = self.render_markdown(_text(render._away(b)["sections"][0]), states)
        self.assertIn("House bank voltage · **unavailable**", briefing)
        for other in ("11", "12.0", "99", "13.1"):
            self.assertNotIn(other, briefing)

    def test_without_a_primary_several_house_banks_are_not_identified(self):
        b = _role_build(_banks_tree("a", "b"), profile=dict(self.PROFILE, primary_battery=None))
        self.assertIn("House bank · **not identified**",
                      self.render_markdown(_text(render._away(b)["sections"][0]), {}))


class HeadlinePresentationTests(unittest.TestCase):
    """Boat and the briefing name the bank they show the same way, and only a confirmed house bank as the house."""
    render_markdown = staticmethod(DashboardTests._render_markdown)

    def _both(self, b, states):
        boat = self.render_markdown(render.build_dashboard(b)["views"][0]["sections"][0]["cards"][1]["content"], states)
        briefing = self.render_markdown(_text(render._away(b)["sections"][0]), states)
        return boat, briefing

    def test_revision_three_single_bank_that_is_really_a_starter(self):
        # Revision 3 saved the docked boat's only bank as house; the owner's profile says it is the starter.
        profile = {"engines": [], "tanks": [], "batteries": [{"id": "house", "label": "Start", "role": "starter"}]}
        for name, profile_ in (("unconfirmed", None), ("profile says starter", profile)):
            with self.subTest(name):
                b = _rev3_build("signalk-self-single-docked", profile=profile_)
                boat, briefing = self._both(b, BatteryRoleTests._fresh(b, "house", "80", "12.9"))
                for text in (boat, briefing):
                    self.assertNotIn("House bank:", text.replace("House bank: **not identified**", ""))
                    self.assertNotIn("House bank charge", text)
                    self.assertNotIn("House bank voltage", text)
                    self.assertNotRegex(text, r"(?m)^Battery: ")
                if profile_ is None:
                    self.assertIn("Battery house (role not confirmed): **80 ", boat)
                    self.assertIn("Battery house (role not confirmed) charge · **80 ", briefing)
                else:
                    self.assertIn("House bank: **not identified**", boat)
                    self.assertIn("House bank · **not identified**", briefing)
                    self.assertNotIn("80", briefing)
                    self.assertNotIn("80", boat.split("Engines")[0])

    def test_confirmed_starter_alone_is_not_identified_on_boat_and_briefing(self):
        b = _role_build(_banks_tree("a"), answers={"batteries": [{"id": "a", "label": "Start", "role": "starter"}]})
        boat, briefing = self._both(b, BatteryRoleTests._fresh(b, "a", "99", "13.1"))
        self.assertIn("House bank: **not identified**", boat)
        self.assertIn("House bank · **not identified**", briefing)
        for text in (boat, briefing):
            self.assertNotIn("99", text)
            self.assertNotIn("13.1", text)

    def test_known_house_bank_is_named_the_house_bank_with_fresh_or_unavailable_state(self):
        b = _role_build(_banks_tree("shunt"), answers={"batteries": [{"id": "shunt", "label": "Main", "role": "house"}]})
        boat, briefing = self._both(b, BatteryRoleTests._fresh(b, "shunt", "80", "12.9"))
        self.assertIn("House bank: **80 ", boat)
        self.assertIn("House bank charge · **80 V · fresh**", briefing)
        boat, briefing = self._both(b, {})
        self.assertIn("House bank: **unavailable**", boat)
        self.assertIn("House bank voltage · **unavailable**", briefing)

    def test_single_probe_only_bank_is_named_by_id_and_role(self):
        b = _role_build(_banks_tree("shunt"))
        boat, briefing = self._both(b, BatteryRoleTests._fresh(b, "shunt", "80", "12.9"))
        self.assertIn("Battery shunt (role other or not set): **80 ", boat)
        self.assertIn("Battery shunt (role other or not set) charge · **80 V · fresh**", briefing)
        self.assertNotRegex(boat + briefing, NAMED_HOUSE)   # only the guidance says the house bank is not identified

    def test_several_banks_are_not_identified_on_boat_and_briefing(self):
        b = _role_build(_banks_tree("shunt", "start"))
        boat, briefing = self._both(b, BatteryRoleTests._fresh(b, "shunt") | BatteryRoleTests._fresh(b, "start"))
        self.assertIn("House bank: **not identified**", boat)
        self.assertIn("House bank · **not identified**", briefing)


LOCAL_LINE = "This dashboard is local. It does not enable remote access or send alerts."


# "House bank" anywhere but the guidance that says it is not identified.
NAMED_HOUSE = r"House bank(?! not identified\.\*\*)"


def _view(board, path):
    return next(v for v in board["views"] if v["path"] == path)


class LocalCopyTests(unittest.TestCase):
    """The dashboard says what it is: local readings, no remote access, no alerts, no diagnosis."""

    def test_away_view_is_check_before_leaving_at_the_same_path(self):
        for tree in ({}, _small_tree(), tree_of("signalk-self-twin")):
            with self.subTest(banks=len(_inventory(tree)["batteries"])):
                board = render.build_dashboard(render.render(_inventory(tree), "metric", "Test Boat",
                                                             "http://127.0.0.1:3000").build)
                away = _view(board, "away")                        # bookmarks to /vesselstack-boat/away keep working
                self.assertEqual(away["title"], "Check before leaving")
                headings = [c["heading"] for s in away["sections"] for c in s["cards"] if c["type"] == "heading"]
                self.assertEqual(headings[:2], ["Latest readings", "Power and batteries"])
                text = _text(away)
                self.assertIn(LOCAL_LINE, text)
                self.assertIn("sudo vesselstackctl alerts status", text)
                whole = _text(board)
                for gone in ("Away", "Captain", "Briefing", "Remote Watch", "Detective", "Watch"):
                    self.assertNotIn(gone, whole)
                energy = _view(board, "energy-comfort")
                for bank in _inventory(tree)["batteries"]:
                    self.assertIn(f"Battery banks · {bank['label']}", _text(energy))


class ConsistentStateTests(unittest.TestCase):
    """Boat, the latest readings and the System audit show the same state for the same reading."""
    render_markdown = staticmethod(DashboardTests._render_markdown)

    def _views(self, b, states, reported=None):
        board = render.build_dashboard(b)
        boat = self.render_markdown(_text(_view(board, "boat")["sections"][0]), states, reported)
        away = self.render_markdown(_text(_view(board, "away")["sections"][0]), states, reported)
        system = self.render_markdown(_text(_view(board, "system")), states, reported)
        return boat, away, system

    def test_speed_state_matches_in_every_view(self):
        b = render.render(_inventory(tree_of("signalk-self-single-docked")), "metric", "Test Boat",
                          "http://127.0.0.1:3000").build
        speed = b.ent["nav"]["speed_over_ground"]
        cases = (({speed: "5.2", b.quality[speed]: "stale"}, "stale", "5.2"),
                 ({b.quality[speed]: "missing"}, "missing", None),
                 ({speed: "5.2", b.quality[speed]: "invalid"}, "invalid", "5.2"),
                 ({speed: "0", b.quality[speed]: "fresh"}, "0 V · fresh", None),     # zero is a reading
                 ({}, "unavailable", None))
        for states, want, hidden in cases:
            with self.subTest(want=want):
                for name, text in zip(("boat", "away", "system"), self._views(b, states)):
                    line = next(l for l in text.splitlines() if "Speed over ground" in l and "**" in l)
                    self.assertIn("**" + want + "**", line, name)
                    if hidden:
                        self.assertNotIn(hidden, line, name)
                    self.assertNotIn("no data", line, name)

    def test_boat_battery_line_uses_source_status_not_no_data(self):
        b = _role_build(_banks_tree("shunt"), answers={"batteries": [{"id": "shunt", "label": "Main", "role": "house"}]})
        bank = b.ent["battery"]["shunt"]
        states = {bank["voltage"]: "12.9", b.quality[bank["voltage"]]: "stale", b.quality[bank["soc"]]: "missing"}
        boat, away, _ = self._views(b, states)
        self.assertIn("House bank: **stale**", boat)
        self.assertIn("House bank voltage · **stale**", away)
        self.assertNotIn("12.9", boat + away)
        boat, away, _ = self._views(b, BatteryRoleTests._fresh(b, "shunt", "0", "12.9"))
        self.assertIn("House bank: **0 V · fresh**", boat)           # a fresh 0 % charge is shown, not hidden
        self.assertIn("House bank charge · **0 V · fresh**", away)

    def test_recorded_time_is_home_assistants_and_says_so(self):
        import datetime as dt
        b = render.render(_inventory(tree_of("signalk-self-single-docked")), "metric", "Test Boat",
                          "http://127.0.0.1:3000").build
        anchor = render._recorded_anchor(b)
        self.assertIn(anchor, b.quality.values())
        when = dt.datetime(2026, 1, 1, 12, 34, 56)
        for text in self._views(b, {anchor: "fresh"}, {anchor: when}):
            self.assertIn("Status last recorded by Home Assistant at 2026-01-01 12:34:56 (updated each minute). "
                          "This is not the time of the Signal K reading.", text)
        for text in self._views(b, {}):
            self.assertIn("Status not recorded by Home Assistant yet.", text)
            self.assertNotIn("recorded by Home Assistant at", text)

    def test_recorded_time_is_read_again_each_minute(self):
        # Home Assistant re-renders a template that calls now() at the start of every minute. A steady reading
        # changes no state, so without it the time shown would stay at the last state change.
        b = render.render(_inventory(tree_of("signalk-self-single-docked")), "metric", "Test Boat",
                          "http://127.0.0.1:3000").build
        line = render._recorded_line(b)
        self.assertIn("now()", line)
        del _NOW_CALLS[:]
        self.render_markdown(line, {})
        self.assertTrue(_NOW_CALLS, "now() must be evaluated, not only written in the text")

    def test_headlines_never_take_the_time_from_a_bank_they_do_not_show(self):
        b = _role_build(_banks_tree("shunt", "start"))             # batteries only, house bank not identified
        self.assertIsNone(render._recorded_anchor(b))
        self.assertIn(render._recorded_anchor(b, any_bank=True), b.quality.values())
        board = render.build_dashboard(b)
        self.assertNotIn("recorded by Home Assistant", _text(_view(board, "boat")["sections"][0]))
        self.assertNotIn("recorded by Home Assistant", _text(_view(board, "away")["sections"][0]))
        self.assertIn("recorded by Home Assistant", _text(_view(board, "system")))

    def test_headlines_fall_back_to_an_engine_reading_not_an_unshown_bank(self):
        tree = _banks_tree("shunt", "start")
        tree["propulsion"] = tree_of("signalk-self-single-docked")["propulsion"]
        b = _role_build(tree)                                       # no navigation, house bank not identified
        anchor = render._recorded_anchor(b)
        engine = {e for eng in b.ent["engine"].values() for e in eng.values()}
        self.assertIn(anchor, {b.quality[e] for e in engine if e in b.quality})
        self.assertNotIn("battery", anchor)

    def test_no_recorded_line_without_time_limited_readings(self):
        b = render.render(_inventory({}), "metric", "Test Boat", "http://127.0.0.1:3000").build
        b.quality.clear()
        self.assertIsNone(render._recorded_anchor(b))
        self.assertNotIn("recorded by Home Assistant", _text(render.build_dashboard(b)))


class HouseBankGuidanceTests(unittest.TestCase):
    """When the house bank is not identified, say how the owner can name it. Nothing is changed for them."""

    def test_guidance_when_not_identified_or_unconfirmed(self):
        for b in (_role_build(_banks_tree("shunt", "start")), _rev3_build("signalk-self-single-docked"),
                  _role_build(_banks_tree("a"), answers={"batteries": [{"id": "a", "label": "Start", "role": "starter"}]})):
            with self.subTest(banks=list(b.ent["battery"])):
                away = _text(_view(render.build_dashboard(b), "away"))
                self.assertIn("sudo vesselstackctl ha-setup apply", away)
                self.assertIn("house:BANK_ID=House", away)
                self.assertIn("Nothing changes until you answer.", away)
                self.assertNotIn("sensor.vesselstack_battery_a_", _text(render._away(b)["sections"][0]).split(
                    "Position")[0])

    def test_no_guidance_for_a_confirmed_house_bank(self):
        b = _role_build(_banks_tree("shunt"), answers={"batteries": [{"id": "shunt", "label": "Main", "role": "house"}]})
        self.assertNotIn("house:BANK_ID", _text(render.build_dashboard(b)))

    def test_boat_points_to_the_guidance(self):
        b = _role_build(_banks_tree("shunt", "start"))
        boat = _text(_view(render.build_dashboard(b), "boat")["sections"][0])
        self.assertIn("House bank: **not identified**. See **Check before leaving** to name it.", boat)


class PinnedCapabilityTests(unittest.TestCase):
    """Optional readings found once are kept when a later probe fails or does not report them."""

    def _tree(self):
        tree = _banks_tree("house")
        bank = tree["electrical"]["batteries"]["house"]
        bank["temperature"] = {"value": 298.15, "timestamp": "2026-01-01T12:00:00.000Z"}
        tree["environment"] = {"inside": {"temperature": {"value": 293.0, "timestamp": "2026-01-01T12:00:00.000Z"}}}
        return tree

    def test_battery_temperature_and_cabin_temperature_survive_a_failed_or_partial_probe(self):
        answers = {"engines": [], "batteries": [{"id": "house", "label": "House", "role": "house"}], "tanks": []}
        first_inv = inventory.build(inventory.load_readings(), answers,
                                    {"ok": True, "error": None, **catalog.extract_leaves(self._tree(), NOW)}, None)
        first = render.render(first_inv, "metric", "Test Boat", "http://127.0.0.1:3000", pins=first_inv["pins"]).build
        wanted = {"sensor.vesselstack_battery_house_temperature",
                  "sensor.vesselstack_battery_house_temperature_source_status",
                  "sensor.vesselstack_cabin_temperature", "sensor.vesselstack_cabin_temperature_source_status"}
        self.assertLessEqual(wanted, set(first.reg.ids))
        for probe in ({"ok": False, "error": "down", "leaves": []},
                      {"ok": True, "error": None, **catalog.extract_leaves(_banks_tree("house"), NOW)}):
            with self.subTest(probe=probe["ok"]):
                inv = inventory.build(inventory.load_readings(), answers, probe, None, saved_pins=first_inv["pins"])
                pins = dict(first_inv["pins"], **inv["pins"])     # what gather() passes to render
                b = render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000", pins=pins).build
                self.assertLessEqual(wanted, set(b.reg.ids))
                # Without a probe the core navigation sensors are generated as before; battery and watch ids match.
                ours = lambda ids: {e for e in ids if "_battery_" in e or "_cabin_" in e}  # noqa: E731
                self.assertEqual(ours(b.reg.ids), ours(first.reg.ids))
                self.assertIn("Cabin temperature · **{%", _text(render._away(b)))

    def test_a_never_seen_temperature_is_still_left_out(self):
        answers = {"engines": [], "batteries": [{"id": "house", "label": "House", "role": "house"}], "tanks": []}
        inv = inventory.build(inventory.load_readings(), answers, {"ok": False, "error": "down", "leaves": []}, None)
        b = render.render(inv, "metric", "Test Boat", "http://127.0.0.1:3000").build
        self.assertNotIn("sensor.vesselstack_battery_house_temperature", b.reg.ids)


if __name__ == "__main__":
    unittest.main()
