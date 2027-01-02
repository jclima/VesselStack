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



def bank_probe(*ids):
    """A probe result that reports a fictional voltage for each bank id."""
    tree = {"electrical": {"batteries": {i: {"voltage": {"value": 12.6, "timestamp": "2026-01-01T12:00:00.000Z"}}
                                         for i in ids}}}
    return {"ok": True, "error": None, **catalog.extract_leaves(tree, NOW)}


# Fictional boat profile: house bank "b", starter bank "a" ("a" sorts first).
BANK_PROFILE = {"engines": [], "tanks": [], "batteries": [{"id": "b", "label": "House", "role": "house"},
                                                          {"id": "a", "label": "Start", "role": "starter"}]}


def banks(inv):
    return [(r["id"], r["label"], r["role"], r["declared"], r["detected"]) for r in inv["batteries"]]


class BatteryRoleTests(unittest.TestCase):
    def test_probe_keeps_declared_labels_and_roles_in_probe_order(self):
        inv = build(None, bank_probe("a", "b"), BANK_PROFILE)
        self.assertEqual(banks(inv), [("a", "Start", "starter", True, True), ("b", "House", "house", True, True)])
        self.assertEqual(inv["sources"]["batteries"], "probe")
        self.assertEqual([r["slug"] for r in inv["batteries"]], ["a", "b"])

    def test_declared_bank_the_probe_does_not_see_is_kept(self):
        inv = build(None, bank_probe("a"), BANK_PROFILE)
        self.assertEqual(banks(inv), [("a", "Start", "starter", True, True), ("b", "House", "house", True, False)])
        self.assertNotIn("battery.b.voltage", inv["pins"])

    def test_probe_only_banks_have_no_assumed_role(self):
        inv = build(None, bank_probe("a", "x"), BANK_PROFILE)
        self.assertEqual(banks(inv), [("a", "Start", "starter", True, True), ("x", "X", "other", False, True),
                                      ("b", "House", "house", True, False)])
        self.assertEqual({r["role"] for r in build(probe=bank_probe("shunt", "start"))["batteries"]}, {"other"})

    def test_explicit_answers_still_win_over_probe_and_profile(self):
        answers = inventory.validate_answers({"batteries": [{"id": "a", "label": "Main", "role": "house"}]})
        inv = build(answers, bank_probe("a", "b"), BANK_PROFILE)
        self.assertEqual(banks(inv), [("a", "Main", "house", True, True)])
        self.assertEqual(inv["sources"]["batteries"], "answers")
        typed = inventory.parse_list("b=House, a=Start", "batteries")
        self.assertEqual([r["role"] for r in build({"batteries": typed}, bank_probe("a", "b"))["batteries"]],
                         ["house", "other"])

    def test_legacy_answers_without_a_role_are_still_read_as_house(self):
        self.assertEqual(inventory.validate_answers({"batteries": [{"id": "shunt"}]})["batteries"][0]["role"], "house")

    def test_roles_survive_the_saved_answers_round_trip(self):
        inv = build(None, bank_probe("a", "x"), BANK_PROFILE)
        saved = inventory.validate_answers(inventory.answers_of(inv))
        again = build(saved, bank_probe("a", "x"), None)
        self.assertEqual([(r["id"], r["label"], r["role"]) for r in again["batteries"]],
                         [("a", "Start", "starter"), ("x", "X", "other"), ("b", "House", "house")])

    def test_cap_keeps_declared_banks_first(self):
        ids = [f"p{n:02d}" for n in range(inventory.MAX_BATTERIES + 4)]
        profile = {"engines": [], "tanks": [], "batteries": [
            {"id": "p19", "label": "Start", "role": "starter"}, {"id": "zz", "label": "House", "role": "house"}]}
        inv = build(None, bank_probe(*ids), profile)
        kept = [r["id"] for r in inv["batteries"]]
        self.assertEqual(len(kept), inventory.MAX_BATTERIES)
        self.assertEqual(kept[-2:], ["p19", "zz"])        # declared ones kept, detected order then missing
        self.assertEqual(kept[:14], ids[:14])             # probe-only fill what is left, in probe order
        self.assertEqual(inv["capped"]["batteries"], (len(ids) + 1, inventory.MAX_BATTERIES))
        self.assertEqual([r["role"] for r in inv["batteries"]][-2:], ["starter", "house"])


REV3 = json.loads((ROOT / "tests/fixtures/ha-revision-3/saved-answers.json").read_text())["fixtures"]


def rev3_answers(name):
    return inventory.validate_answers(REV3[name]["answers"])


def roles(inv):
    return [(r["id"], r["role"], r["role_origin"]) for r in inv["batteries"]]


class ProvenanceTests(unittest.TestCase):
    """Revision 3 saved every probed bank as house and recorded no origin."""

    def test_revision_three_default_house_banks_are_unconfirmed_and_kept(self):
        for name, ids in (("signalk-self-twin", ["shunt", "start"]), ("signalk-self-single-docked", ["house"])):
            with self.subTest(name=name):
                saved = rev3_answers(name)
                origins = inventory.legacy_role_origins(saved["batteries"])
                self.assertEqual(origins, {i: "unconfirmed" for i in ids})
                inv = inventory.build(READINGS, saved, live(name), None, origins)
                self.assertEqual(roles(inv), [(i, "house", "unconfirmed") for i in ids])   # saved role is not rewritten
                self.assertEqual(inv["role_review"], ids)
                self.assertEqual(inventory.answers_of(inv)["batteries"], saved["batteries"])
                self.assertEqual(inventory.role_origins_of(inv), origins)

    def test_revision_three_prompt_order_is_unconfirmed(self):
        # Its prompt made the first bank typed house and the rest other, so that order says nothing about roles.
        name = "signalk-self-twin typed start first"
        saved = rev3_answers(name)
        self.assertEqual([(r["id"], r["role"]) for r in saved["batteries"]], [("start", "house"), ("shunt", "other")])
        origins = inventory.legacy_role_origins(saved["batteries"])
        self.assertEqual(origins, {"start": "unconfirmed", "shunt": "unconfirmed"})
        inv = inventory.build(READINGS, saved, live(REV3[name]["tree"]), None, origins)
        self.assertEqual(roles(inv), [("start", "house", "unconfirmed"), ("shunt", "other", "unconfirmed")])
        self.assertEqual(inv["role_review"], ["start", "shunt"])
        self.assertIsNone(inv["primary_battery"])
        self.assertEqual(inventory.answers_of(inv)["batteries"], saved["batteries"])   # kept exactly as saved
        for typed in ("a, b, c", "a=A, b=B"):
            self.assertEqual(set(inventory.legacy_role_origins(inventory.parse_list(typed, "batteries")).values()),
                             {"unconfirmed"})

    def test_revision_three_roles_its_prompt_could_not_make_are_the_owners(self):
        def rows(*pairs):
            return [{"id": i, "label": i.upper(), "role": r} for i, r in pairs]
        for banks in (rows(("a", "starter"), ("b", "house")), rows(("a", "other"), ("b", "house")),
                      rows(("a", "house"), ("b", "starter")), rows(("a", "house"), ("b", "other"), ("c", "starter")),
                      rows(("a", "house"), ("b", "house"), ("c", "other")), rows(("a", "other")), rows(("a", "starter"))):
            with self.subTest(banks=[r["role"] for r in banks]):
                self.assertEqual(set(inventory.legacy_role_origins(banks).values()), {"owner"})
        self.assertEqual(inventory.legacy_role_origins([]), {})

    def test_profile_settles_the_prompt_order_and_recorded_origins_are_kept(self):
        name = "signalk-self-twin typed start first"
        saved = rev3_answers(name)
        profile = {"engines": [], "tanks": [], "batteries": [{"id": "start", "label": "Engine", "role": "starter"},
                                                              {"id": "shunt", "label": "House", "role": "house"}]}
        inv = inventory.build(READINGS, saved, live(REV3[name]["tree"]), profile,
                              inventory.legacy_role_origins(saved["batteries"]))
        self.assertEqual(roles(inv), [("start", "starter", "profile"), ("shunt", "house", "profile")])
        self.assertEqual(inv["role_review"], [])
        # Origins recorded by this revision are used as recorded, whatever the order.
        inv = inventory.build(READINGS, saved, live(REV3[name]["tree"]), None, {"start": "owner", "shunt": "owner"})
        self.assertEqual(roles(inv), [("start", "house", "owner"), ("shunt", "other", "owner")])

    def test_profile_declaration_resolves_an_unconfirmed_role(self):
        saved = rev3_answers("signalk-self-twin")
        profile = {"engines": [], "tanks": [], "batteries": [{"id": "start", "label": "Engine", "role": "starter"}]}
        inv = inventory.build(READINGS, saved, live("signalk-self-twin"), profile,
                              inventory.legacy_role_origins(saved["batteries"]))
        self.assertEqual(roles(inv), [("shunt", "house", "unconfirmed"), ("start", "starter", "profile")])
        self.assertEqual(inv["batteries"][1]["label"], "Start")    # the saved label stays
        self.assertEqual(inv["role_review"], ["shunt"])

    def test_confirmed_owner_roles_are_not_overridden_by_the_profile(self):
        saved = rev3_answers("signalk-self-twin")
        profile = {"engines": [], "tanks": [], "batteries": [{"id": "shunt", "label": "Shunt", "role": "starter"}]}
        inv = inventory.build(READINGS, saved, live("signalk-self-twin"), profile, {"shunt": "owner", "start": "owner"})
        self.assertEqual(roles(inv), [("shunt", "house", "owner"), ("start", "house", "owner")])
        self.assertEqual(inv["role_review"], [])

    def test_answers_without_origins_are_the_owners(self):
        inv = build({"batteries": [{"id": "a", "label": "A", "role": "starter"}]}, None)
        self.assertEqual(roles(inv), [("a", "starter", "owner")])

    def test_typed_roles(self):
        rows = inventory.parse_list("house:shunt=House, starter:start=Start, aux", "batteries")
        self.assertEqual([(r["id"], r["label"], r["role"]) for r in rows],
                         [("shunt", "House", "house"), ("start", "Start", "starter"), ("aux", "Aux", "other")])
        with self.assertRaises(inventory.AnswerError):
            inventory.parse_list("boss:shunt", "batteries")


class PrimaryBankTests(unittest.TestCase):
    PROFILE = {"engines": [], "tanks": [], "primary_battery": "b",
               "batteries": [{"id": "a", "label": "Fwd", "role": "house"}, {"id": "b", "label": "Aft", "role": "house"},
                             {"id": "s", "label": "Start", "role": "starter"}]}

    def test_profile_primary_is_read_through_the_bank_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config/boat-profile.json").write_text(json.dumps({
                "schema_version": 1, "engines": [], "fuel_tanks": [], "primary_battery_bank": "aft-bank",
                "battery_banks": [{"id": "fwd-bank", "label": "Fwd", "path": "electrical.batteries.a", "role": "house"},
                                  {"id": "aft-bank", "label": "Aft", "path": "electrical.batteries.b", "role": "house"}]}))
            self.assertEqual(inventory.from_profile(tmp)["primary_battery"], "b")

    def test_primary_of_several_house_banks_is_kept(self):
        self.assertEqual(build(None, bank_probe("a", "b", "s"), self.PROFILE)["primary_battery"], "b")
        self.assertEqual(build(None, bank_probe("a"), self.PROFILE)["primary_battery"], "b")   # silent, still primary

    def test_owner_answers_that_conflict_drop_the_profile_primary(self):
        answers = {"batteries": [{"id": "a", "label": "A", "role": "house"}, {"id": "b", "label": "B", "role": "starter"}]}
        self.assertIsNone(build(answers, bank_probe("a", "b"), self.PROFILE)["primary_battery"])
        agree = {"batteries": [{"id": "a", "label": "A", "role": "house"}, {"id": "b", "label": "B", "role": "house"}]}
        self.assertEqual(build(agree, bank_probe("a", "b"), self.PROFILE)["primary_battery"], "b")
        self.assertIsNone(build({"batteries": [{"id": "a", "label": "A", "role": "house"}]}, None,
                                self.PROFILE)["primary_battery"])          # the owner left the bank out

    def test_unconfirmed_primary_is_not_used(self):
        answers = {"batteries": [{"id": "a", "label": "A", "role": "house"}, {"id": "b", "label": "B", "role": "house"}]}
        profile = dict(self.PROFILE, batteries=[])
        inv = inventory.build(READINGS, answers, bank_probe("a", "b"), profile, {"a": "unconfirmed", "b": "unconfirmed"})
        self.assertIsNone(inv["primary_battery"])


class WatchPinTests(unittest.TestCase):
    """The cabin, outside and AC readings of Check before leaving are found by the probe; later applies keep them from the saved pins."""

    TREE = {"environment": {"inside": {"temperature": {"value": 293.0, "timestamp": "2026-01-01T12:00:00.000Z"}}},
            "electrical": {"ac": {"shore": {"phase": {"A": {"lineNeutralVoltage": {
                "value": 230.0, "timestamp": "2026-01-01T12:00:00.000Z"}}}}}}}

    def _probe(self):
        return {"ok": True, "error": None, **catalog.extract_leaves(self.TREE, NOW)}

    def test_watch_readings_are_pinned_and_rebuilt_without_a_probe(self):
        first = build({"engines": [], "batteries": [], "tanks": []}, self._probe())
        watch = [(w["key"], w["id"], w["path"], w["slug"]) for w in first["watch"]]
        self.assertEqual(watch, [("cabin_temp", "cabin_temp", "environment.inside.temperature", "cabin_temp"),
                                 ("shore_voltage", "shore", "electrical.ac.shore.phase.A.lineNeutralVoltage", "shore")])
        self.assertEqual(first["pins"]["watch.cabin_temp.cabin_temp"], "environment.inside.temperature")
        for probe in ({"ok": False, "error": "down", "leaves": []},
                      {"ok": True, "error": None, **catalog.extract_leaves({}, NOW)}):
            with self.subTest(probe=probe["ok"]):
                again = inventory.build(READINGS, {"engines": [], "batteries": [], "tanks": []}, probe, None,
                                        saved_pins=first["pins"])
                self.assertEqual([(w["key"], w["id"], w["path"], w["slug"]) for w in again["watch"]], watch)
                self.assertEqual({k: v for k, v in again["pins"].items() if k.startswith("watch.")},
                                 {k: v for k, v in first["pins"].items() if k.startswith("watch.")})

    def test_saved_watch_pins_that_do_not_fit_the_catalog_are_ignored(self):
        bad = {"watch.cabin_temp.cabin_temp": "environment.outside.temperature",
               "watch.shore_voltage.x": "electrical.ac.x y.phase.A.lineNeutralVoltage",
               "watch.nonsense.a": "electrical.ac.a.phase.A.lineNeutralVoltage"}
        inv = inventory.build(READINGS, {"engines": [], "batteries": [], "tanks": []},
                              {"ok": False, "error": "down", "leaves": []}, None, saved_pins=bad)
        self.assertEqual(inv["watch"], [])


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
