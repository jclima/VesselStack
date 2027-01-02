"""Generated Home Assistant YAML for `vesselstackctl ha-setup`: valid, consistent, private-name free."""
import datetime
import json
import os
import math
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ha-setup"))
sys.path.insert(0, str(ROOT / "displays"))
import catalog  # noqa: E402
import conversions  # noqa: E402
import hasetup_render as render  # noqa: E402
import inventory  # noqa: E402
import yamlout  # noqa: E402

NOW = datetime.datetime(2026, 1, 1, 12, 0, 30, tzinfo=datetime.timezone.utc)
READINGS = inventory.load_readings()
FIXTURES = ("signalk-self-twin", "signalk-self-single-docked")
UNITS = ("us_customary", "metric", "nautical", "")
TOKEN = "test-token-0123456789"
URL = "http://127.0.0.1:3000"


def tree_of(name):
    return json.loads((ROOT / "tests/fixtures" / f"{name}.json").read_text())


def inventory_of(name, answers=None):
    live = {"ok": True, "error": None, **catalog.extract_leaves(tree_of(name), NOW)}
    return inventory.build(READINGS, answers, live, None)


def rendered(name, units="us_customary", token=TOKEN, answers=None, boat="Test Boat"):
    inv = inventory_of(name, answers)
    return inv, render.render(inv, units, boat, URL, token, inv["pins"])


try:
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_constructor("!secret", lambda loader, node: ("secret", loader.construct_scalar(node)))
    _Loader.add_constructor("!include_dir_named", lambda loader, node: ("include_dir_named", loader.construct_scalar(node)))

    def load_yaml(text):
        return yaml.load(text, _Loader)
except ImportError:  # the host has no PyYAML: the round-trip tests skip (CI installs it and must not skip)
    if os.environ.get("CI"):
        raise
    yaml = None


def need_yaml(test):
    return unittest.skipUnless(yaml, "PyYAML is not installed")(test)


class EmitterTests(unittest.TestCase):
    def test_scalars_and_structure(self):
        doc = {"a": [1, 2.5, True, None, "x: y # z\n\"q\" {{ 1 }}"], "on": {"k-1": []}, "b c": {}, "t": yamlout.Tag("secret", "name")}
        text = yamlout.dump(doc, "# header")
        self.assertTrue(text.startswith("# header\n"))
        self.assertIn("!secret name", text)
        self.assertIn('"on":', text)
        self.assertIn('"b c": {}', text)
        if yaml:
            back = load_yaml(text)
            self.assertEqual(back["a"], [1, 2.5, True, None, "x: y # z\n\"q\" {{ 1 }}"])
            self.assertEqual(back["on"], {"k-1": []})
            self.assertEqual(back["t"], ("secret", "name"))

    def test_unsafe_input_is_refused(self):
        for tag in (("secret", "a b"), ("Secret", "x"), ("secret", "x\ny")):
            with self.assertRaises(ValueError):
                yamlout.Tag(*tag)
        with self.assertRaises(ValueError):
            yamlout.quote("\U0001f600")
        with self.assertRaises(ValueError):
            yamlout.dump({}, "not a comment")
        with self.assertRaises(TypeError):
            yamlout.dump({1: 2})

    @need_yaml
    def test_nested_sequences_round_trip(self):
        doc = {"x": [[1, 2], [{"a": 1, "b": [3]}], {"c": {"d": "e"}}], "y": [{}]}
        self.assertEqual(load_yaml(yamlout.dump(doc)), doc)


class RenderTests(unittest.TestCase):
    def test_every_fixture_and_unit_renders_valid_yaml(self):
        for name in FIXTURES:
            for units in UNITS:
                for token in (TOKEN, ""):
                    with self.subTest(fixture=name, units=units, token=bool(token)):
                        _, out = rendered(name, units, token)
                        self.assertEqual(set(out.files), {render.TEMPLATE_FILE, render.PACKAGE_FILE, render.DASHBOARD_FILE}
                                         | ({render.SECRETS_FILE} if token else set()))
                        if yaml:
                            package = load_yaml(out.files[render.PACKAGE_FILE][0].decode())
                            dashboard = load_yaml(out.files[render.DASHBOARD_FILE][0].decode())
                            self.assertEqual({"rest", "template", "command_line", "lovelace"} - set(package), set())
                            self.assertEqual([v["title"] for v in dashboard["views"]], ["Boat", "Underway", "Energy & comfort", "Check before leaving", "System"])
                            resource = package["rest"][0]
                            self.assertEqual("headers" in resource, bool(token))
                            if token:
                                self.assertEqual(resource["headers"]["Authorization"], ("secret", render.SECRET_NAME))
                                self.assertEqual(load_yaml(out.files[render.SECRETS_FILE][0].decode()),
                                                 {render.SECRET_NAME: "Bearer " + TOKEN})

    def test_file_modes_headers_and_no_token_leak(self):
        _, out = rendered(FIXTURES[0])
        self.assertEqual(out.files[render.SECRETS_FILE][1], 0o600)
        for rel in (render.PACKAGE_FILE, render.DASHBOARD_FILE, render.TEMPLATE_FILE):
            data, mode = out.files[rel]
            self.assertEqual(mode, 0o644)
            self.assertIn(b"vesselstackctl ha-setup", data.splitlines()[0] if rel != render.TEMPLATE_FILE else data[:200])
            self.assertNotIn(TOKEN.encode(), data)
        self.assertIn(b"do not edit", out.files[render.SECRETS_FILE][0].splitlines()[0])

    def test_token_with_unsafe_characters_is_refused(self):
        for bad in ('abc"def12345', "short", "a b c d e f g h", "x\ny" * 4):
            with self.subTest(token=bad), self.assertRaises(ValueError):
                rendered(FIXTURES[0], token=bad)

    def test_units_are_fixed_at_render(self):
        _, us = rendered(FIXTURES[0], "us_customary")
        _, si = rendered(FIXTURES[0], "metric")
        us_text, si_text = (o.files[render.PACKAGE_FILE][0].decode() for o in (us, si))
        for text, depth, temp, pressure, cpu in ((us_text, '"ft"', '"°F"', '"psi"', '"°F"'), (si_text, '"m"', '"°C"', '"bar"', '"°C"')):
            for unit in (depth, temp, pressure, cpu):
                self.assertIn("unit_of_measurement: " + unit, text)
            self.assertIn('unit_of_measurement: "kn"', text)
        self.assertIn('unit_of_measurement: "gal/h"', us_text)
        self.assertIn('unit_of_measurement: "L/h"', si_text)
        self.assertNotIn("gal/h", si_text)
        self.assertEqual(render.render(*self._args("nautical")).files[render.PACKAGE_FILE],
                         render.render(*self._args("metric")).files[render.PACKAGE_FILE])

    @staticmethod
    def _args(units):
        inv = inventory_of(FIXTURES[0])
        return inv, units, "Test Boat", URL, TOKEN, inv["pins"]

    def test_entity_ids_referenced_exist(self):
        """Every entity id in the dashboard and in template sensors is one boat.yaml creates, by HA's own slug rule."""
        for name in FIXTURES:
            for units in ("us_customary", "metric"):
                with self.subTest(fixture=name, units=units):
                    inv, out = rendered(name, units)
                    build = out.build
                    created = set()
                    for sensor in build.rest_sensors:
                        created.add("sensor." + render.slugify(sensor["name"]))
                        self.assertEqual(sensor["unique_id"], render.slugify(sensor["name"]))
                    for block in build.templates:
                        for domain, items in block.items():
                            for item in items:
                                created.add(domain + "." + render.slugify(item["name"]))
                    created.add("sensor." + render.slugify(build.command_line[0]["sensor"]["name"]))
                    self.assertEqual(created, set(out.entities))
                    self.assertEqual(len(created), len(build.rest_sensors) + sum(len(i) for b in build.templates for i in b.values()) + 1)
                    used = render.referenced_entities(render.build_dashboard(build)) | render.referenced_entities(build.templates)
                    self.assertTrue(used)
                    self.assertEqual(used - created, set(), "dashboard or templates mention entities nothing creates")
                    self.assertTrue(all(re.fullmatch(r"(?:binary_)?sensor\.vesselstack_[a-z0-9_]+", e) for e in created))

    def test_no_user_text_inside_jinja(self):
        answers = {"engines": [{"id": "p", "label": "ZZLABEL1"}], "batteries": [{"id": "b", "label": "ZZLABEL2"}],
                   "tanks": [{"id": "0", "label": "ZZLABEL3", "kind": "fuel"}]}
        _, out = rendered(FIXTURES[0], answers=answers, boat="ZZBOAT")
        package = out.files[render.PACKAGE_FILE][0].decode()
        dashboard = out.files[render.DASHBOARD_FILE][0].decode()
        for text in ("ZZLABEL1", "ZZLABEL2", "ZZLABEL3", "ZZBOAT"):
            self.assertNotIn(text, package.replace('title: "ZZBOAT"', ""))
        for line in (package + dashboard).splitlines():
            if "{%" in line or "{{" in line:
                for text in ("ZZLABEL1", "ZZLABEL2", "ZZLABEL3", "ZZBOAT"):
                    self.assertNotIn(text, line)
        self.assertIn("ZZLABEL1", dashboard)

    def test_boat_name_is_sanitised(self):
        _, out = rendered(FIXTURES[0], boat="My \"Boat\" {{ 7*7 }}\n- evil: 1")
        dashboard = out.files[render.DASHBOARD_FILE][0].decode()
        self.assertTrue(dashboard.splitlines()[2].startswith('title: "My Boat 77 - evil 1"'))
        _, out = rendered(FIXTURES[0], boat="☃")
        self.assertIn('title: "Boat"', out.files[render.DASHBOARD_FILE][0].decode())

    def test_slug_collisions_give_distinct_entities(self):
        answers = {"engines": [{"id": "port-1"}, {"id": "port_1"}], "batteries": [], "tanks": []}
        _, out = rendered(FIXTURES[0], answers=answers)
        self.assertEqual(len(out.entities), len(set(out.entities)))
        self.assertIn("sensor.vesselstack_engine_port_1_rpm", out.entities)
        self.assertIn("sensor.vesselstack_engine_port_1_2_rpm", out.entities)

    def test_declared_but_absent_engine_is_generated_and_hidden_when_unavailable(self):
        answers = {"engines": [{"id": "aft", "label": "Aft"}], "batteries": [], "tanks": []}
        inv, out = rendered(FIXTURES[1], answers=answers)
        self.assertIn("sensor.vesselstack_engine_aft_rpm", out.entities)
        board = render.build_dashboard(out.build)
        cards = [c for s in board["views"][1]["sections"] for c in s["cards"]]
        gauge = next(c for c in cards if c.get("type") == "gauge" and c["entity"] == "sensor.vesselstack_engine_aft_rpm")
        self.assertEqual(gauge["visibility"], [{"condition": "state", "entity": "sensor.vesselstack_engine_aft_rpm",
                                                "state_not": ["unavailable", "unknown"]}])
        hint = next(c for c in cards if c.get("type") == "markdown" and "No RPM reading for this engine." in c["content"])
        self.assertEqual(hint["visibility"][0]["state"], ["unavailable", "unknown"])

    def test_adaptive_dashboard_sparse_profile_and_protected_paths(self):
        _, out = rendered(FIXTURES[1], answers={"engines": [], "batteries": [], "tanks": []})
        out.build.ent["nav"] = {}
        board = render.build_dashboard(out.build)
        self.assertNotIn("underway", [v["path"] for v in board["views"]])
        self.assertTrue(any(v["path"] == "boat" for v in board["views"]))
        text = out.files[render.DASHBOARD_FILE][0].decode()
        self.assertNotIn("Range at this speed", text)
        self.assertNotIn("Endurance", text)

    def test_position_map_requires_fresh_state(self):
        _, out = rendered(FIXTURES[1])
        board = render.build_dashboard(out.build)
        maps = [c for s in board["views"][0]["sections"] for c in s["cards"] if c.get("type") == "map"]
        self.assertEqual(len(maps), 1)
        self.assertEqual(maps[0]["visibility"][0]["state"], "fresh")

    def test_battery_summary_uses_live_soc_then_voltage_fallback(self):
        answers = {"batteries": [{"id": "shunt", "label": "House", "role": "house"},
                                 {"id": "start", "label": "Start", "role": "starter"}]}
        _, out = rendered(FIXTURES[0], answers=answers)
        board = render.build_dashboard(out.build)
        content = board["views"][0]["sections"][0]["cards"][1]["content"]
        self.assertIn("{% if is_state('sensor.vesselstack_battery_shunt_charge_source_status', 'fresh') and "
                      "states('sensor.vesselstack_battery_shunt_charge') | is_number %}", content)
        self.assertIn("sensor.vesselstack_battery_shunt_voltage", content)
        self.assertNotIn("battery_start", content)

    def test_battery_summary_does_not_guess_among_probe_only_banks(self):
        _, out = rendered(FIXTURES[0])   # Signal K reports "shunt" and "start"; neither has a known role
        content = render.build_dashboard(out.build)["views"][0]["sections"][0]["cards"][1]["content"]
        self.assertIn("House bank: **not identified**", content)
        self.assertNotIn("sensor.vesselstack_battery_", content)

    def test_undeclared_and_undetected_equipment_is_omitted(self):
        _, out = rendered(FIXTURES[1])
        self.assertNotIn("sensor.vesselstack_engine_port_rpm", out.entities)
        self.assertFalse([e for e in out.entities if "tide" in e])
        self.assertIn("binary_sensor.vesselstack_engines_running", out.entities)   # one declared engine, nothing else

    def test_variant_paths(self):
        inv = inventory_of(FIXTURES[0])
        unpinned = render.render(inv, "us_customary", "Boat", URL, "", {})
        text = unpinned.files[render.PACKAGE_FILE][0].decode()
        self.assertIn("sk_any(value_json, ['propulsion.port.temperature', 'propulsion.port.coolantTemperature']", text)
        pinned = render.render(inv, "us_customary", "Boat", URL, "", inv["pins"]).files[render.PACKAGE_FILE][0].decode()
        self.assertIn("sk(value_json, 'propulsion.starboard.coolantTemperature', 120)", pinned)
        self.assertNotIn("propulsion.starboard.temperature", pinned)

    def test_derived_fuel_sensors_need_volumes_from_signal_k(self):
        _, twin = rendered(FIXTURES[0])
        for key in ("fuel_remaining", "fuel_endurance", "fuel_range", "fuel_rate_total"):
            self.assertIn(key, twin.build.ent["tpl"])
        _, docked = rendered(FIXTURES[1])
        self.assertEqual({k for k in docked.build.ent["tpl"]}, {"engines_running", "charging_house"})

    def test_position_sensor_only_with_a_position(self):
        _, twin = rendered(FIXTURES[0])
        self.assertNotIn("sensor.vesselstack_position", twin.entities)
        _, docked = rendered(FIXTURES[1])
        self.assertIn("sensor.vesselstack_position", docked.entities)
        text = docked.files[render.PACKAGE_FILE][0].decode()
        self.assertIn('json_attributes_path: "$.navigation.position.value"', text)

    def test_dashboard_registration_modes(self):
        _, out = rendered(FIXTURES[0], boat="Test Boat")
        self.assertIn("lovelace:", out.files[render.PACKAGE_FILE][0].decode())
        self.assertEqual(render.conflict_keys(), ["homeassistant"])
        self.assertNotIn("lovelace", render.managed_block_body())
        old = render.DASHBOARD_REGISTRATION
        render.DASHBOARD_REGISTRATION = "config"
        try:
            _, out = rendered(FIXTURES[0])
            self.assertNotIn("lovelace", out.files[render.PACKAGE_FILE][0].decode())
            self.assertEqual(render.conflict_keys(), ["homeassistant", "lovelace"])
            self.assertIn("vesselstack-boat", render.managed_block_body())
            self.assertIn("filename: \"vesselstack/dashboard.yaml\"", render.managed_block_body())
        finally:
            render.DASHBOARD_REGISTRATION = old
        self.assertTrue(render.managed_block_body().startswith("homeassistant:\n  packages: !include_dir_named vesselstack/packages\n"))

    @need_yaml
    def test_package_structure(self):
        _, out = rendered(FIXTURES[0])
        package = load_yaml(out.files[render.PACKAGE_FILE][0].decode())
        self.assertEqual(package["rest"][0]["resource"], URL + "/signalk/v1/api/vessels/self")
        self.assertEqual(package["lovelace"]["dashboards"]["vesselstack-boat"]["filename"], "vesselstack/dashboard.yaml")
        cpu = package["command_line"][0]["sensor"]
        self.assertEqual(cpu["command"], "cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || true")
        self.assertEqual(cpu["availability"], "{{ value | is_number }}")
        self.assertIn("float(0)", cpu["value_template"])

    def test_ids_are_generic_and_no_coordinates_leak(self):
        for name in FIXTURES:
            _, out = rendered(name)
            for sensor in out.build.rest_sensors:
                self.assertTrue(sensor["unique_id"].startswith("vesselstack_"), sensor["unique_id"])
            for rel, (data, _) in out.files.items():
                text = data.decode()
                for value in ("10.5", "20.5"):   # the fixture position
                    self.assertNotIn(value, text, rel)


class JinjaTests(unittest.TestCase):
    """Render the sensor templates with real Jinja against the fixtures (skipped without jinja2)."""

    @classmethod
    def setUpClass(cls):
        try:
            import jinja2
        except ImportError:
            if os.environ.get("CI"):
                raise
            raise unittest.SkipTest("jinja2 is not installed")
        cls.jinja2 = jinja2

    def env(self):
        j = self.jinja2

        def is_number(value):
            try:
                float(str(value))
                return str(value).strip() != ""
            except ValueError:
                return False

        def as_datetime(value, default=None):
            try:
                if not isinstance(value, str):
                    return default
                return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return default

        def as_timestamp(value):
            return value.timestamp()

        env = j.Environment(loader=j.DictLoader({render.TEMPLATE_IMPORT: (ROOT / "ha-setup/signalk.jinja").read_text()}))
        env.filters["is_number"] = is_number
        env.globals.update(now=lambda: NOW, as_datetime=as_datetime, as_timestamp=as_timestamp, pi=math.pi)
        return env

    def sensors(self, name, units="us_customary"):
        inv, out = rendered(name, units)
        return {s["name"]: s for s in out.build.rest_sensors}, tree_of(name)

    def run_template(self, text, tree):
        return self.env().from_string(text).render(value_json=tree).strip()

    def test_values_match_the_display_conversions(self):
        for units in ("us_customary", "metric"):
            sensors, tree = self.sensors(FIXTURES[0], units)
            expect = {
                "VesselStack speed over ground": ("speed", 5.14),
                "VesselStack heading": ("heading", 6.2),
                "VesselStack engine port RPM": ("rpm", 25),
                "VesselStack engine port coolant": ("temperature", 350.15),
                "VesselStack engine starboard coolant": ("temperature", 351.15),
                "VesselStack battery shunt charge": ("ratio", 0.82),
                "VesselStack battery shunt voltage": ("voltage", 13.1),
                "VesselStack depth": ("depth", 4.5),
                "VesselStack engine port oil pressure": ("pressure", 310000),
                "VesselStack engine port fuel rate": ("flow", 0.000005),
            }
            for name, (quantity, raw) in expect.items():
                convert, unit = catalog.resolve_quantity(quantity, units)
                precision = catalog._precision_for(convert, unit)
                with self.subTest(units=units, sensor=name):
                    state = self.run_template(sensors[name]["value_template"], tree)
                    self.assertEqual(self.run_template(sensors[name]["availability"], tree), "True")
                    self.assertAlmostEqual(float(state), conversions.convert_and_round(convert, raw, precision), places=6)

    def test_watch_source_quality_and_bank_values_end_to_end(self):
        tree = {"electrical": {"batteries": {"aux": {}}}}
        bank = tree["electrical"]["batteries"]["aux"]
        now = NOW.isoformat()
        bank.update(voltage={"value": 12.6, "timestamp": now},
                    temperature={"value": 293.15, "timestamp": now},
                    capacity={"stateOfCharge": {"value": 0, "timestamp": now}})
        inv = inventory.build(READINGS, None, {"ok": True, **catalog.extract_leaves(tree, NOW)}, None)
        b = render.render(inv, "metric", "Test Boat", URL).build
        env = self.env()
        templates = {"sensor." + r["unique_id"]: (env.from_string(r["value_template"]),
                     env.from_string(r["availability"]) if "availability" in r else None,
                     r.get("unit_of_measurement")) for r in b.rest_sensors}
        env.globals["state_attr"] = lambda eid, key: templates[eid][2]
        card = env.from_string(render._bank_lines(b, b.ent["battery"]["aux"], detail=True))
        for current, expected in (
            ({}, "missing"), ({"value": 0}, "invalid"),
            ({"value": -2, "timestamp": "2026-01-01T11:58:29Z"}, "stale"),
            ({"value": -2, "timestamp": "2026-01-01T11:58:30Z"}, "-2.0 A · fresh"),
            ({"value": "unknown", "timestamp": now}, "invalid"),
            ({"value": 0, "timestamp": now}, "0.0 A · fresh"),
            ({"value": 3.5, "timestamp": now}, "+3.5 A · fresh"),
        ):
            bank["current"] = current
            states = {eid: value.render(value_json=tree).strip() for eid, (value, avail, _) in templates.items()
                      if avail is None or avail.render(value_json=tree).strip() == "True"}
            result = card.render(states=lambda eid: states.get(eid, "unavailable"))
            self.assertIn("Net current · **" + expected + "**", result)
            self.assertIn("Charge · **0 % · fresh**", result)
            self.assertIn("Voltage · **12.6 V · fresh**", result)
            self.assertIn("Net power · **missing**", result)
            self.assertIn("Battery temperature · **20.0 °C · fresh**", result)
            if expected in ("missing", "invalid", "stale"):
                raw = templates[b.ent["battery"]["aux"]["current"]][0]
                self.assertEqual(raw.render(value_json=tree), "None")
        bank["capacity"]["stateOfCharge"]["value"] = 1.2
        self.assertEqual(templates[b.ent["battery"]["aux"]["soc"]][1].render(value_json=tree), "False")

        self.assertEqual(templates[b.quality[b.ent["battery"]["aux"]["soc"]]][0].render(value_json=tree), "invalid")

    def test_numeric_bounds_and_candidate_order_match_source_status(self):
        b = rendered(FIXTURES[0], "metric")[1].build
        now = NOW.isoformat()
        old = "2026-01-01T10:00:00Z"
        for key, rejected, accepted in (
            ("soc", [-0.1, 1.2], [0, 1]), ("voltage", [-1], [0]),
            ("rpm", [-1], [0]), ("time_left", [-1, 864000, 864001], [0, 863999]),
        ):
            entry = next(e for e in READINGS["battery"] + READINGS["engine"] if e["key"] == key)
            b._reading(entry, "Test " + key, ["first", "second"])
            value, status = b.rest_sensors[-2:]
            env = self.env()
            available = env.from_string(value["availability"])
            quality = env.from_string(status["value_template"])
            fallback = {"value": 0, "timestamp": now}
            cases = [(x, now, {}, "fresh") for x in accepted]
            cases += [(x, now, fallback, "invalid") for x in rejected]
            cases += [(rejected[0], old, {}, "invalid"), (0, old, {}, "stale"),
                      (0, old, fallback, "fresh"), (0, "bad", fallback, "fresh")]
            for raw, stamp, second, expected in cases:
                with self.subTest(key=key, raw=raw, stamp=stamp, expected=expected):
                    tree = {"first": {"value": raw, "timestamp": stamp}, "second": second}
                    self.assertEqual(available.render(value_json=tree), str(expected == "fresh"))
                    self.assertEqual(quality.render(value_json=tree), expected)

    def test_remote_watch_ac_recovery(self):
        now = NOW.isoformat()
        phase = {"lineNeutralVoltage": {"value": 120, "timestamp": now}}
        tree = {"electrical": {"ac": {"feed": {"phase": {"A": phase}}}}}
        inv = inventory.build(READINGS, None, {"ok": True, **catalog.extract_leaves(tree, NOW)}, None)
        b = render.render(inv, "metric", "Test Boat", URL).build
        eid = b.watch["AC voltage feed"]
        sensors = {"sensor." + r["unique_id"]: r for r in b.rest_sensors}
        row = sensors[eid]
        card = self.env().from_string(render._away(b)["sections"][1]["cards"][1]["content"])
        for sample, expected in (
            ({"value": -12, "timestamp": now}, "invalid"),
            ({"value": 0, "timestamp": now}, "0.0 V · fresh"),
            ({}, "missing"), ({"value": "bad", "timestamp": now}, "invalid"),
            ({"value": 120, "timestamp": "2026-01-01T11:59:59Z"}, "stale"),
            ({"value": 120, "timestamp": now}, "120.0 V · fresh"),
        ):
            phase["lineNeutralVoltage"] = sample
            states = {b.quality[eid]: self.run_template(sensors[b.quality[eid]]["value_template"], tree)}
            if self.run_template(row["availability"], tree) == "True":
                states[eid] = self.run_template(row["value_template"], tree)
            self.assertEqual(eid in states, expected.endswith("fresh"))
            result = card.render(states=lambda e: states.get(e, "unavailable"),
                                 state_attr=lambda e, k: sensors[e][k])
            self.assertIn("AC voltage feed · **" + expected + "**", result)

    def test_discovered_ac_and_temperature_use_catalog_freshness_and_units(self):
        sample = {"timestamp": NOW.isoformat(), "value": 293.15}
        tree = {"environment": {"inside": {"temperature": sample}},
                "electrical": {"ac": {"feed": {"phase": {"A": {"lineNeutralVoltage": sample}}}}}}
        inv = inventory.build(READINGS, None, {"ok": True, **catalog.extract_leaves(tree, NOW)}, None)
        for units, unit in (("us_customary", "°F"), ("metric", "°C")):
            b = render.render(inv, units, "Test Boat", URL).build
            sensors = {r["name"]: r for r in b.rest_sensors}
            self.assertEqual(sensors["VesselStack Cabin temperature"]["unit_of_measurement"], unit)
            self.assertEqual(sensors["VesselStack AC voltage feed"]["unit_of_measurement"], "V")
            self.assertNotIn("underway", [v["path"] for v in render.build_dashboard(b)["views"]])
            self.assertIn("Shore power · **unconfirmed**", str(render._away(b)))
            sample["timestamp"] = "2026-01-01T11:59:59Z"
            for name, expected in (("Cabin temperature", "fresh"), ("AC voltage feed", "stale")):
                row = sensors["VesselStack " + name + " source status"]
                self.assertEqual(self.run_template(row["value_template"], tree), expected)

    def test_missing_and_stale_readings_are_unavailable(self):
        sensors, tree = self.sensors(FIXTURES[1])
        for name in ("VesselStack engine main RPM", "VesselStack engine main coolant", "VesselStack heading"):
            if name in sensors:
                with self.subTest(sensor=name):
                    self.assertEqual(self.run_template(sensors[name]["availability"], tree), "False")
        self.assertEqual(self.run_template(sensors["VesselStack engine main RPM"]["availability"], tree), "False")
        self.assertEqual(self.run_template(sensors["VesselStack battery house charge"]["availability"], tree), "True")

    def test_age_gated_readings_reject_bad_timestamps_but_zero_age_does_not_gate(self):
        sensors, tree = self.sensors(FIXTURES[0])
        row = sensors["VesselStack speed over ground"]
        for timestamp in (None, "not-a-timestamp", "2026-01-01T12:00:00"):
            with self.subTest(timestamp=timestamp):
                item = tree["navigation"]["speedOverGround"]
                item["timestamp"] = timestamp
                self.assertEqual(self.run_template(row["availability"], tree), "False")
        tree["navigation"]["speedOverGround"]["timestamp"] = "2026-01-01T12:00:31Z"
        self.assertEqual(self.run_template(row["availability"], tree), "False")
        tree["navigation"]["speedOverGround"].pop("timestamp")
        zero_age = self.env().from_string("{% from '" + render.TEMPLATE_IMPORT + "' import sk %}{{ sk(value_json, 'navigation.speedOverGround', 0) }}")
        self.assertEqual(zero_age.render(value_json=tree), "5.14")
        tree["navigation"]["speedOverGround"]["timestamp"] = 123
        self.assertEqual(self.run_template(row["availability"], tree), "False")

    def test_position_requires_bounded_numbers_and_aware_nonfuture_timestamp(self):
        sensors, tree = self.sensors(FIXTURES[1])
        row = sensors["VesselStack position"]
        def available(position):
            tree["navigation"]["position"] = position
            return self.run_template(row["availability"], tree)
        base = tree["navigation"]["position"]
        self.assertEqual(available(base), "True")
        self.assertEqual(self.run_template(row["value_template"], tree), "fresh")
        good_value = dict(base["value"])
        for position in (
            {"value": {**good_value, "latitude": 91}, "timestamp": base["timestamp"]},
            {"value": {**good_value, "latitude": True}, "timestamp": base["timestamp"]},
            {"value": good_value, "timestamp": "bad"},
            {"value": good_value, "timestamp": "2026-01-01T12:00:00"},
            {"value": good_value, "timestamp": "2026-01-01T12:00:31Z"},
        ):
            with self.subTest(position=position):
                self.assertEqual(available(position), "False")
        old = {"value": good_value, "timestamp": "2026-01-01T11:57:00Z"}
        self.assertEqual(available(old), "True")
        self.assertEqual(self.run_template(row["value_template"], tree), "stale")
        tree["navigation"] = None
        self.assertEqual(self.run_template(row["availability"], tree), "False")

    def test_time_left_above_ten_days_is_unavailable(self):
        sensors, tree = self.sensors(FIXTURES[0])
        sensor = sensors["VesselStack battery shunt time left"]
        self.assertEqual(self.run_template(sensor["availability"], tree), "True")
        tree["electrical"]["batteries"]["shunt"]["capacity"]["timeRemaining"]["value"] = 900000
        self.assertEqual(self.run_template(sensor["availability"], tree), "False")

    def test_candidate_paths_pick_the_first_with_a_value(self):
        inv = inventory_of(FIXTURES[0])
        out = render.render(inv, "us_customary", "Boat", URL, "", {})
        sensor = {s["name"]: s for s in out.build.rest_sensors}["VesselStack engine starboard coolant"]
        self.assertEqual(self.run_template(sensor["availability"], tree_of(FIXTURES[0])), "True")
        self.assertEqual(self.run_template(sensor["value_template"], tree_of(FIXTURES[0])), "172.4")

    def test_text_sensors(self):
        sensors, tree = self.sensors(FIXTURES[0])
        self.assertEqual(self.run_template(sensors["VesselStack tide"]["value_template"], tree), "rising")
        self.assertEqual(self.run_template(sensors["VesselStack next high tide"]["availability"], tree), "False")

    def test_comfort_card_template_renders(self):
        class S:
            def __init__(self, eid, state, **attrs):
                self.entity_id, self.state, self.attributes = eid, state, attrs

        states = type("St", (), {"sensor": [S("sensor.vesselstack_x", "1", device_class="temperature"),
                                            S("sensor.room_t", "20.5", device_class="temperature", unit_of_measurement="C"),
                                            S("sensor.room_b", "12", device_class="battery"),
                                            S("sensor.gone", "unavailable", device_class="humidity")]})
        text = self.env().from_string(render.COMFORT_TEMPLATE).render(states=states)
        self.assertIn("| sensor.room_t | 20.5 C |", text)
        self.assertIn("- sensor.room_b: 12 %", text)
        self.assertNotIn("sensor.vesselstack_x", text)
        self.assertIn("| sensor.gone | unavailable", text)

    def test_comfort_summary_is_numeric_allowlisted_and_entity_based(self):
        class S:
            def __init__(self, eid, state, **attrs):
                self.entity_id, self.state, self.attributes = eid, state, attrs

        states = type("St", (), {"sensor": [S("sensor.room_t", "20.5", device_class="temperature", unit_of_measurement="C"),
                                           S("sensor.room_text", "warm", device_class="temperature", unit_of_measurement="text"),
                                           S("sensor.room_h", "unavailable", device_class="humidity", unit_of_measurement="%")]})
        text = self.env().from_string(render.COMFORT_SUMMARY_TEMPLATE).render(states=states)
        self.assertIn("room t", text)
        self.assertNotIn("sensor.room_t", text)
        self.assertNotIn("sensor.room_text", text)
        self.assertNotIn("sensor.room_h", text)

    def test_comfort_summary_is_empty_when_no_numeric_readings(self):
        class S:
            def __init__(self, eid, state, **attrs):
                self.entity_id, self.state, self.attributes = eid, state, attrs

        states = type("St", (), {"sensor": [S("sensor.room_t", "warm", device_class="temperature", unit_of_measurement="text")]})
        text = self.env().from_string(render.COMFORT_SUMMARY_TEMPLATE).render(states=states)
        self.assertEqual(text.strip(), "")



class HaUnitSystemTests(unittest.TestCase):
    """Sensors whose unit Home Assistant would re-convert lose their device class; the unit and state class stay."""

    @staticmethod
    def sensors(out):
        package = load_yaml(out.files[render.PACKAGE_FILE][0].decode())
        rows = list(package["rest"][0]["sensor"]) + [c["sensor"] for c in package["command_line"]]
        for group in package.get("template", []):
            rows += group.get("sensor", [])
        return {row["name"]: row for row in rows}

    def classes(self, units, ha_units):
        inv = inventory_of(FIXTURES[0])
        out = render.render(inv, units, "Boat", URL, "", inv["pins"], ha_units)
        by_unit = {}
        for row in self.sensors(out).values():
            if row.get("unit_of_measurement"):
                by_unit.setdefault(row["unit_of_measurement"], set()).add(row.get("device_class"))
        return out, by_unit

    @need_yaml
    def test_metric_home_assistant_with_us_customary_boat(self):
        out, by_unit = self.classes("us_customary", "metric")
        self.assertEqual(by_unit["ft"], {None})
        self.assertEqual(by_unit["psi"], {None})
        self.assertEqual(by_unit["°F"], {None})
        self.assertEqual(by_unit["kn"], {"speed"})    # Home Assistant leaves knots alone
        self.assertEqual(by_unit["V"], {"voltage"})
        self.assertGreater(out.build.dc_omitted, 0)
        for row in self.sensors(out).values():
            if row.get("unit_of_measurement") in ("ft", "psi", "°F"):
                self.assertEqual(row["state_class"], "measurement")

    @need_yaml
    def test_us_customary_home_assistant_with_us_customary_boat_keeps_device_classes(self):
        out, by_unit = self.classes("us_customary", "us_customary")
        self.assertEqual(out.build.dc_omitted, 0)
        self.assertIn("distance", by_unit["ft"])   # some ft sensors (tank sounding style) never had a class
        self.assertIn("pressure", by_unit["psi"])
        self.assertIn("temperature", by_unit["°F"])
        inv = inventory_of(FIXTURES[0])
        self.assertEqual(out.files[render.PACKAGE_FILE], render.render(inv, "us_customary", "Boat", URL, "", inv["pins"]).files[render.PACKAGE_FILE])

    @need_yaml
    def test_metric_matches_and_the_other_way_round(self):
        out, by_unit = self.classes("metric", "metric")
        self.assertEqual(out.build.dc_omitted, 0)
        self.assertTrue("distance" in by_unit["m"] and "pressure" in by_unit["bar"] and "temperature" in by_unit["°C"])
        out, by_unit = self.classes("metric", "us_customary")
        self.assertEqual((by_unit["m"], by_unit["bar"], by_unit["°C"]), ({None}, {None}, {None}))
        self.assertEqual(by_unit["kn"], {"speed"})

    @need_yaml
    def test_no_ha_unit_system_changes_nothing(self):
        inv = inventory_of(FIXTURES[0])
        plain = render.render(inv, "us_customary", "Boat", URL, "", inv["pins"])
        self.assertEqual(plain.build.dc_omitted, 0)

    def test_table_matches_home_assistant_2026_6_4_examples(self):
        for ha, dc, unit, converted in (("metric", "distance", "ft", True), ("metric", "distance", "m", False),
                                        ("metric", "distance", "nmi", True), ("metric", "pressure", "psi", True),
                                        ("metric", "pressure", "bar", False), ("metric", "atmospheric_pressure", "hPa", False),
                                        ("us_customary", "distance", "m", True), ("us_customary", "distance", "nmi", False),
                                        ("us_customary", "pressure", "bar", True), ("us_customary", "speed", "kn", False),
                                        ("us_customary", "atmospheric_pressure", "hPa", True),
                                        ("metric", "voltage", "V", False), ("metric", "duration", "h", False)):
            with self.subTest(ha=ha, dc=dc, unit=unit):
                self.assertEqual(render.ha_converts(ha, dc, unit), converted)


class EmitterEdgeTests(unittest.TestCase):
    def test_small_floats_keep_a_dot_so_yaml_reads_them_as_numbers(self):
        for value in (1e-05, 1e16, 2.5e-10):
            text = yamlout.dump({"v": value})
            self.assertIn(".", text.split(": ")[1].split("e")[0], text)
            if yaml:
                self.assertEqual(yaml.safe_load(text), {"v": value})

    def test_control_and_non_character_code_points_are_escaped(self):
        for char in ("\x7f", "\x80", "\x9f", "\ufffe", "\uffff", "\u0085"):
            out = yamlout.quote("a" + char + "b")
            self.assertNotIn(char, out)
            self.assertIn("\\u", out)
            if yaml:
                self.assertEqual(yaml.safe_load(out), "a" + char + "b")

    def test_fuel_endurance_divisor_is_floored(self):
        inv, out = rendered("signalk-self-twin")
        text = "".join(data.decode() for data, _mode in out.files.values())
        if "fuel endurance" in text:
            self.assertIn("| max", text)


if __name__ == "__main__":
    unittest.main()
