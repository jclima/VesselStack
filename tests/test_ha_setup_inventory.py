"""`vesselstackctl ha-setup` equipment discovery: saved answers, live probe, boat profile, questions."""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ha-setup"))
sys.path.insert(0, str(ROOT / "displays"))
import catalog  # noqa: E402
import inventory  # noqa: E402

NOW = datetime.datetime(2026, 1, 1, 12, 0, 30, tzinfo=datetime.timezone.utc)
READINGS = inventory.load_readings()


def live(name):
    tree = json.loads((ROOT / "tests/fixtures" / f"{name}.json").read_text())
    return {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}


def build(answers=None, probe=None, profile=None):
    return inventory.build(READINGS, answers, probe, profile)


class ProbeTests(unittest.TestCase):
    def test_twin_boat(self):
        inv = build(probe=live("signalk-self-twin"))
        self.assertEqual([e["id"] for e in inv["engines"]], ["port", "starboard"])
        self.assertEqual([b["id"] for b in inv["batteries"]], ["shunt", "start"])
        self.assertEqual([(t["kind"], t["id"]) for t in inv["tanks"]],
                         [("freshWater", "0"), ("fuel", "0"), ("fuel", "1")])
        self.assertEqual(inv["sources"], {"engines": "probe", "batteries": "probe", "tanks": "probe"})
        self.assertEqual(inv["missing"], [])
        self.assertTrue(inv["tide"])
        self.assertFalse(inv["has_position"])
        self.assertTrue(all(e["detected"] and not e["declared"] for e in inv["engines"]))

    def test_variant_paths_are_pinned_to_the_one_seen(self):
        pins = build(probe=live("signalk-self-twin"))["pins"]
        self.assertEqual(pins["engine.port.coolant"], "propulsion.port.temperature")
        self.assertEqual(pins["engine.starboard.coolant"], "propulsion.starboard.coolantTemperature")
        self.assertEqual(pins["tank.fuel.0.volume"], "tanks.fuel.0.currentVolume")
        self.assertNotIn("tank.freshWater.0.volume", pins)

    def test_single_engine_docked_boat_keeps_the_stale_engine(self):
        inv = build(probe=live("signalk-self-single-docked"))
        self.assertEqual([e["id"] for e in inv["engines"]], ["main"])
        self.assertTrue(inv["has_position"])
        self.assertFalse(inv["tide"])
        self.assertEqual(inv["navigation"], {"speed_over_ground": True, "course_over_ground": False,
                                             "heading": False, "depth": True})
        self.assertEqual(inv["pins"]["single.depth"], "environment.depth.belowKeel")

    def test_position_is_a_flag_only(self):
        inv = build(probe=live("signalk-self-single-docked"))
        self.assertNotIn("10.5", json.dumps({k: v for k, v in inv.items() if k != "found"}, default=sorted))

    def test_without_a_probe_core_navigation_is_kept(self):
        inv = build(answers={"engines": [], "batteries": [], "tanks": []}, probe=None)
        self.assertEqual({k for k, v in inv["navigation"].items() if v},
                         {"speed_over_ground", "course_over_ground", "heading", "depth"})
        self.assertFalse(inv["tide"])
        self.assertEqual(inv["missing"], [])

    def test_unreachable_probe_and_no_answers_asks_for_everything(self):
        inv = build(probe={"ok": False, "error": "x", "leaves": []})
        self.assertEqual(inv["missing"], ["engines", "batteries", "tanks"])
        self.assertEqual(inv["engines"], [])


class PrecedenceTests(unittest.TestCase):
    def test_saved_answers_beat_the_probe_and_declared_equipment_stays(self):
        answers = {"engines": [{"id": "stbd", "label": "Starboard"}], "batteries": [], "tanks": []}
        inv = build(answers, live("signalk-self-twin"))
        self.assertEqual([e["id"] for e in inv["engines"]], ["stbd"])
        self.assertTrue(inv["engines"][0]["declared"])
        self.assertFalse(inv["engines"][0]["detected"])   # declared but absent: still generated, shown unavailable
        self.assertEqual(inv["batteries"], [])             # an explicit empty answer is honoured
        self.assertEqual(inv["sources"]["engines"], "answers")

    def test_a_partial_answer_leaves_other_categories_to_the_probe(self):
        inv = build({"engines": []}, live("signalk-self-twin"))
        self.assertEqual(inv["engines"], [])
        self.assertEqual(inv["sources"]["batteries"], "probe")

    def test_profile_is_used_only_when_it_is_not_the_legacy_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(inventory.from_profile(tmp))
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config/boat-profile.json").write_text(json.dumps({
                "schema_version": 1,
                "engines": [{"id": "main", "label": "Main", "path": "propulsion.main", "kind": "combustion",
                             "fuel_rate_supported": False}],
                "battery_banks": [{"id": "house", "label": "House", "path": "electrical.batteries.house", "role": "house"}],
                "fuel_tanks": [{"id": "0", "label": "Fuel", "path": "tanks.fuel.0"}],
                "primary_battery_bank": "house"}))
            profile = inventory.from_profile(tmp)
            self.assertEqual(profile["engines"][0]["id"], "main")
            self.assertFalse(profile["engines"][0]["fuel_rate"])
            inv = build(None, {"ok": False, "error": "down", "leaves": []}, profile)
            self.assertEqual(inv["sources"], {"engines": "profile", "batteries": "profile", "tanks": "profile"})
            self.assertFalse(inv["engines"][0]["fuel_rate"])
            self.assertTrue(inv["engines"][0]["declared"])

    def test_legacy_default_profile_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            sys.path.insert(0, str(ROOT / "common"))
            import boat_profile
            (Path(tmp) / "config/boat-profile.json").write_text(json.dumps(boat_profile.legacy_default()))
            self.assertIsNone(inventory.from_profile(tmp))

    def test_probe_beats_profile(self):
        inv = build(None, live("signalk-self-twin"), {"engines": [{"id": "main", "label": "Main"}], "batteries": [], "tanks": []})
        self.assertEqual([e["id"] for e in inv["engines"]], ["port", "starboard"])


class ValidationTests(unittest.TestCase):
    def test_bad_segments_are_refused(self):
        for bad in ("a.b", "../x", "a b", "port'; drop", "{{x}}", "", "x" * 40, "-lead", None, 5):
            with self.subTest(bad=bad), self.assertRaises(inventory.AnswerError):
                inventory.validate_answers({"engines": [{"id": bad}]})

    def test_unknown_keys_roles_kinds_and_duplicates_are_refused(self):
        for doc in ({"x": []}, {"batteries": [{"id": "a", "role": "boss"}]}, {"tanks": [{"id": "0", "kind": "gas"}]},
                    {"engines": [{"id": "a"}, {"id": "a"}]}, {"engines": [{"id": "a", "path": "x"}]}, [], {"engines": {}}):
            with self.subTest(doc=doc), self.assertRaises(inventory.AnswerError):
                inventory.validate_answers(doc)

    def test_labels_are_reduced_to_a_safe_charset(self):
        self.assertEqual(inventory.clean_label("Port {{ x }} <b>\"Eng\"</b>\n%", "Fallback"), "Port x bEngb")
        self.assertEqual(inventory.clean_label("éè ☃", "Boat"), "Boat")
        self.assertEqual(inventory.clean_label("", "Boat"), "Boat")
        self.assertLessEqual(len(inventory.clean_label("a" * 200, "x")), inventory.LABEL_MAX)
        out = inventory.validate_answers({"engines": [{"id": "p", "label": "Port; rm -rf /"}]})
        self.assertEqual(out["engines"][0]["label"], "Port rm -rf")

    def test_slugs_that_collide_are_made_unique(self):
        rows = [{"id": "port-1"}, {"id": "port_1"}, {"id": "Port 1".replace(" ", "")}, {"id": "port"}]
        inventory.assign_slugs(rows)
        self.assertEqual(len({r["slug"] for r in rows}), 4)
        self.assertEqual(rows[0]["slug"], "port_1")
        self.assertEqual(rows[1]["slug"], "port_1_2")

    def test_parse_list(self):
        self.assertEqual(inventory.parse_list("port=Port, starboard", "engines"),
                         [{"id": "port", "label": "Port"}, {"id": "starboard", "label": "Starboard"}])
        self.assertEqual(inventory.parse_list("fuel:0=Main, 1", "tanks"),
                         [{"id": "0", "label": "Main", "kind": "fuel"}, {"id": "1", "label": "1", "kind": "fuel"}])
        banks = inventory.parse_list("a, b", "batteries")
        self.assertEqual([b["role"] for b in banks], ["house", "other"])
        with self.assertRaises(inventory.AnswerError):
            inventory.parse_list("bad id", "engines")

    def test_answers_round_trip(self):
        inv = build(probe=live("signalk-self-twin"))
        again = build(inventory.answers_of(inv), None)
        self.assertEqual(inventory.answers_of(again), inventory.answers_of(inv))



class CapTests(unittest.TestCase):
    def test_probe_rows_are_capped_like_answers(self):
        from unittest import mock
        found = {"engines": {f"e{n:02d}": {} for n in range(inventory.MAX_ENGINES + 3)},
                 "batteries": {}, "tanks": {}, "singles": set()}
        with mock.patch.object(inventory, "detect", return_value=found):
            inv = build(probe={"ok": True, "error": None, "paths": set(), "has_position": False})
        self.assertEqual(len(inv["engines"]), inventory.MAX_ENGINES)
        self.assertEqual([e["id"] for e in inv["engines"]][0], "e00")
        self.assertEqual(inv["capped"]["engines"], (inventory.MAX_ENGINES + 3, inventory.MAX_ENGINES))


if __name__ == "__main__":
    unittest.main()
