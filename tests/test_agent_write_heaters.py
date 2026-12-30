#!/usr/bin/env python3
"""The list of allowed heaters and the device lookup.  All data is fictional."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "agent-write", ROOT / "tests" / "fixtures"):
    sys.path.insert(0, str(_path))
import aw_ha
import aw_heaters
import aw_template
import fake_ha_rest as fake

HEATER = "switch.cabin_heater"
OTHER = "switch.saloon_heater"


def entry(**changes):
    value = {"entity_id": HEATER, "device_id": "device-one", "name": "Cabin heater", "allowed_at": 1.0,
             "changed": False}
    value.update(changes)
    return value


class ListFile(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "allowed-heaters.json"

    def load(self):
        return aw_heaters.AllowList(self.path)

    def assert_nothing(self, state):
        found = self.load()
        self.assertEqual((found.state, found.entries(), found.allows(HEATER)), (state, [], False))
        return found

    def test_missing_allows_nothing(self):
        self.assert_nothing("ok")
        self.assertFalse(self.path.exists())

    def test_no_path_allows_and_saves_nothing(self):
        found = aw_heaters.AllowList(None)
        with self.assertRaises(OSError):
            found.add(HEATER, None, "Cabin heater", 1.0)
        self.assertFalse(found.allows(HEATER))

    def test_saved_privately_and_read_again(self):
        self.load().add(HEATER, "device-one", "Cabin heater", 5.0)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertTrue(self.load().allows(HEATER))
        self.assertEqual(sorted(os.listdir(self.directory)), ["allowed-heaters.json"])

    def test_anything_wrong_allows_nothing_and_is_left_as_it_is(self):
        good = {"version": 1, "heaters": [entry()]}
        for text in ("{", "[]", "null", json.dumps(dict(good, version=2)), json.dumps(dict(good, version=True)),
                     json.dumps(dict(good, extra=1)), json.dumps({"version": 1, "heaters": {}}),
                     json.dumps({"version": 1, "heaters": [entry(), entry()]}),
                     json.dumps({"version": 1, "heaters": [entry(entity_id="switch.A")]}),
                     json.dumps({"version": 1, "heaters": [entry(entity_id="light.cabin")]}),
                     json.dumps({"version": 1, "heaters": [entry(changed=0)]}),
                     json.dumps({"version": 1, "heaters": [entry(device_id="")]}),
                     json.dumps({"version": 1, "heaters": [entry(allowed_at="1")]}),
                     json.dumps(good).replace('"allowed_at": 1.0', '"allowed_at": 1' + "0" * 400),
                     json.dumps({"version": 1, "heaters": [entry(name="\ud800")]}),
                     json.dumps({"version": 1, "heaters": [entry(name="x" * 81)]}),
                     json.dumps(dict(good, heaters=[entry()] + [entry(entity_id="switch.h%d" % n) for n in
                                                                range(aw_heaters.MAX_ALLOWED)])),
                     " " * (aw_heaters.MAX_BYTES + 1) + json.dumps(good)):
            with self.subTest(text=text[:80]):
                self.path.write_text(text)
                found = self.assert_nothing("error")
                self.assertFalse(found.remove(HEATER))  # not saved: the file is not ours to replace
                self.assertFalse(found.flush())
                self.assertEqual(self.path.read_text(), text)

    def test_a_link_a_folder_and_a_pipe_allow_nothing(self):
        target = self.directory / "elsewhere"
        target.write_text(json.dumps({"version": 1, "heaters": [entry()]}))
        self.path.symlink_to(target)
        self.assert_nothing("error")
        self.path.unlink()
        self.path.mkdir()
        found = self.assert_nothing("error")
        with self.assertRaises(OSError):
            found.add(HEATER, None, "Cabin heater", 1.0)
        self.assertFalse(found.allows(HEATER))
        self.path.rmdir()
        os.mkfifo(self.path)
        self.assert_nothing("error")

    def test_unreadable_allows_nothing(self):
        self.path.write_text(json.dumps({"version": 1, "heaters": [entry()]}))
        with mock.patch.object(aw_heaters.os, "open", side_effect=PermissionError):
            self.assert_nothing("error")

    def test_the_next_allow_rewrites_a_damaged_file(self):
        self.path.write_text("{")
        found = self.load()
        found.add(HEATER, None, "Cabin heater", 1.0)
        self.assertEqual(found.state, "ok")
        self.assertTrue(self.load().allows(HEATER))

    def test_a_failed_write_allows_nothing(self):
        found = self.load()
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            found.add(HEATER, None, "Cabin heater", 1.0)
        self.assertEqual((found.state, found.allows(HEATER), os.listdir(self.directory)), ("ok", False, []))

    def test_a_write_that_fails_after_the_file_was_replaced_is_put_back(self):
        found = self.load()
        found.add(OTHER, None, "Saloon heater", 1.0)
        real, calls = os.fsync, []

        def fsync(descriptor):
            calls.append(1)
            if len(calls) == 2:  # the folder, after the replace
                raise OSError("fictional")
            real(descriptor)

        with mock.patch.object(aw_heaters.os, "fsync", fsync), self.assertRaises(OSError):
            found.add(HEATER, None, "Cabin heater", 1.0)
        self.assertFalse(found.allows(HEATER))
        self.assertFalse(self.load().allows(HEATER))
        self.assertTrue(self.load().allows(OTHER))

    def test_a_failed_removal_stands_is_reported_and_is_tried_again(self):
        found = self.load()
        found.add(HEATER, None, "Cabin heater", 1.0)
        with mock.patch.object(aw_heaters.os, "replace", side_effect=OSError):
            self.assertFalse(found.remove(HEATER))
            self.assertEqual((found.allows(HEATER), found.state), (False, "unsaved"))
            self.assertFalse(found.remove(HEATER))
        self.assertTrue(self.load().allows(HEATER))  # what a restart would read, hence the warning
        self.assertTrue(found.flush())
        self.assertFalse(self.load().allows(HEATER))

    def test_an_older_list_is_never_written_over_a_newer_one(self):
        found = self.load()
        found.add(HEATER, None, "Cabin heater", 1.0)
        found.add(OTHER, None, "Saloon heater", 1.0)
        entered, release = threading.Event(), threading.Event()
        real = os.replace

        def replace(source, target):
            if not entered.is_set():
                entered.set()
                release.wait(10)
            real(source, target)

        with mock.patch.object(aw_heaters.os, "replace", replace):
            first = threading.Thread(target=found.remove, args=(HEATER,))
            first.start()
            self.assertTrue(entered.wait(5))
            second = threading.Thread(target=found.remove, args=(OTHER,))
            second.start()
            time.sleep(0.2)
            release.set()
            first.join(10)
            second.join(10)
        self.assertEqual((found.state, self.load().entries()), ("ok", []))

    def test_a_look_counts_only_for_the_entry_it_was_made_for(self):
        found = self.load()
        found.add(HEATER, "device-one", "Cabin heater", 1.0, seen=100.0)
        self.assertEqual((found.permits(HEATER, 100.0), found.permits(HEATER, 100.0 + aw_heaters.CONFIRMED_FOR),
                          found.permits(HEATER, 101.0 + aw_heaters.CONFIRMED_FOR)), (True, True, False))
        old = found.entry(HEATER)
        found.add(HEATER, "device-two", "Cabin heater", 2.0)
        self.assertEqual((found.allows(HEATER), found.permits(HEATER, 100.0)), (True, False))
        found.confirm(HEATER, old, 100.0)
        self.assertFalse(found.permits(HEATER, 100.0))
        self.assertFalse(self.load().permits(HEATER, 100.0))  # never written

    def test_changed_is_kept_and_a_hold_is_not(self):
        found = self.load()
        found.add(HEATER, "device-one", "Cabin heater", 1.0)
        found.add(OTHER, "device-two", "Saloon heater", 1.0)
        found.mark_changed(HEATER)
        found.hold(OTHER)
        self.assertEqual((found.allows(HEATER), found.listed(HEATER), found.allows(OTHER)), (False, True, False))
        self.assertEqual((self.load().allows(HEATER), self.load().allows(OTHER)), (False, True))
        found.release(OTHER)
        self.assertTrue(found.allows(OTHER))
        found.add(HEATER, "device-three", "Cabin heater", 2.0)
        self.assertTrue(found.allows(HEATER))

    def test_the_list_has_a_limit(self):
        found = self.load()
        for number in range(aw_heaters.MAX_ALLOWED):
            found.add("switch.h%d" % number, None, "Heater", 1.0)
        with self.assertRaises(ValueError):
            found.add(HEATER, None, "Cabin heater", 1.0)
        found.add("switch.h0", None, "Heater", 2.0)


class DeviceLookup(unittest.TestCase):
    def setUp(self):
        self.ha = fake.FakeHA().start()
        self.addCleanup(self.ha.stop)
        self.ha.set_state(HEATER, "off")
        self.ha.devices[HEATER] = "device-one"
        self.client = aw_ha.HA(self.ha.url, fake.ADMIN_TOKEN)

    def test_device_state_and_none(self):
        self.ha.set_state(OTHER, "on")
        self.assertEqual(self.client.device_ids([HEATER, OTHER, "switch.gone"]),
                         {HEATER: ("device-one", "off"), OTHER: (None, "on"), "switch.gone": (None, None)})

    def test_an_id_that_is_not_a_switch_never_reaches_a_template(self):
        for bad in ("switch.a') }}{{ states", "switch.A", "light.a", "switch.a\n", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.client.device_ids([HEATER, bad])
        self.assertEqual(self.ha.calls, [])

    def test_an_answer_that_is_not_understood_is_a_failure_and_not_none(self):
        for answer in ("", "[]", "{}", '{"%s": null}' % HEATER, '{"%s": [1, "on"]}' % HEATER, "None"):
            with self.subTest(answer=answer):
                client = aw_ha.HA(self.ha.url, fake.ADMIN_TOKEN, transport=lambda *a: (200, answer.encode()))
                with self.assertRaises(aw_ha.HAError):
                    client.device_ids([HEATER])
        self.ha.fail_next(path="/api/template")
        with self.assertRaises(aw_ha.HAError):
            self.client.device_ids([HEATER])


class Screening(unittest.TestCase):
    def test_refused_switches_cannot_be_allowed(self):
        for entity, name, attributes in (
                ("switch.diesel_heater", "Cabin heater", {}), ("switch.relay_1", "Diesel heater", {}),
                ("switch.relay_1", "Propane heater", {}), ("switch.relay_1", "Webasto", {}),
                ("switch.relay_1", "Gas heater", {}), ("switch.relay_1", "Oil-filled heater", {}),
                ("switch.relay_1", "Electric blanket", {}), ("switch.relay_1", "Bilge pump", {}),
                ("switch.relay_1", "Caf\u00e9 h\u0435ater", {}), ("switch.relay_1", "Heater", {"assumed_state": True}),
                ("switch.relay_1", "Heater", {"entity_id": ["switch.a"]})):
            with self.subTest(entity=entity, name=name), self.assertRaises(aw_template.Refused):
                aw_template.check_heater_switch(entity, {"state": "off", "attributes":
                                                         dict(attributes, friendly_name=name)})
        with self.assertRaises(aw_template.Refused):
            aw_template.check_heater_switch("switch.relay_1", None)
        aw_template.check_heater_switch("switch.relay_1", {"state": "off", "attributes": {"friendly_name": "Plug 1"}})


    def allowable(self, entity, name):
        try:
            aw_template.check_heater_switch(entity, {"state": "off", "attributes": {"friendly_name": name}})
        except aw_template.Refused:
            return False
        return True

    def test_a_fuel_word_is_refused_in_the_name_or_the_id(self):
        for word in ("Kero", "Kerosine", "Petroleum", "Ethanol", "Bioethanol", "Methanol", "Methylated", "Meths",
                     "Alcohol", "Naphtha", "Pellet", "Pellets", "Wood", "Woodburner", "Woodburning", "Logburner",
                     "Log burner", "Coal", "Charcoal", "White spirit", "Whitespirit"):
            with self.subTest(word=word):
                self.assertFalse(self.allowable("switch.relay_1", word + " heater"))
                self.assertFalse(self.allowable("switch.%s_heater" % word.lower().replace(" ", "_"), "Plug"))

    def test_fuel_run_together_with_the_heater_word_or_spaced_out_is_refused(self):
        for name in ("Keroheater", "Petroleumheater", "Ethanolheater", "Alcoholheater", "Naphthaheater",
                     "Pelletheater", "Woodheater", "Coalheater", "Charcoalburner", "D i e s e l", "K e r o heater",
                     "D i e s e l heater"):
            with self.subTest(name=name):
                self.assertFalse(self.allowable("switch.relay_1", name))
        self.assertFalse(self.allowable("switch.d_i_e_s_e_l", "Plug"))

    def test_spaced_letters_are_an_extra_reading_for_screening_only(self):
        self.assertFalse(self.allowable("switch.relay_1", "A P B"))  # the autopilot pair still counts
        self.assertFalse(aw_template.temperature_like("", "", "T e m p"))  # what finds misfiled rows

    def test_plainly_electric_names_can_still_be_allowed(self):
        for name in ("Cabin heater", "Electric heater", "Saloon fan heater", "Ceramic heater", "Aft cabin radiator",
                     "Convector heater", "Panel heater", "Towel warmer", "Redwood cabin heater",
                     "Woodward cabin heater", "Spirit of Example heater", "Saloon A C heater"):
            with self.subTest(name=name):
                self.assertTrue(self.allowable("switch.relay_1", name), name)

    def assert_refused_everywhere(self, name):
        self.assertFalse(self.allowable("switch.relay_1", name), name)
        self.assertFalse(self.allowable("switch." + "".join(c if c.isalnum() else "_" for c in name.lower()),
                                        "Plug"), name)

    def test_every_refused_fuel_run_together_is_refused(self):
        for fuel in ("Kero", "Kerosin", "Kerosine", "Kerosene", "Paraffin", "Petrol", "Petroleum", "Gas", "Gasoline",
                     "Gasolina", "Gasoil", "LPG", "CNG", "Propane", "Butane", "Diesel", "Fuel", "Biodiesel",
                     "Biofuel", "Biopropane", "Biogas", "Ethanol", "Bioethanol", "Methanol", "Meths", "Methylated",
                     "Methylatedspirit", "Whitespirit", "Alcohol", "Naphtha", "Naphta", "Pellet", "Pellets",
                     "Firewood", "Wood", "Coal", "Charcoal", "Anthracite", "Peat", "Biomass", "Gazole", "Gaz",
                     "Essence", "Benzin", "Benzina", "Nafta", "Combustible", "Combustivel", "Combustibile",
                     "Carburant", "Carburante", "Kraftstoff", "Brennstoff", "Treibstoff", "Oil"):
            for tail in ("heater", "htr", "burner", "stove", "furnace", "boiler", "warmer", "radiator", "fired",
                         "fired heater", "firedheater", " heater"):
                with self.subTest(name=fuel + tail):
                    self.assert_refused_everywhere(fuel + tail)

    def test_more_fuel_words_and_spellings_are_refused(self):
        for name in ("Kerosin heater", "Naphta heater", "Firewood heater", "Biogas heater", "Biomass heater",
                     "Anthracite heater", "Peat heater", "Methylatedspirits heater", "White spiritheater",
                     "Bio mass heater", "Woodfire heater", "Woodburningstove", "Logburnerstove", "Log burner",
                     "Oil burner", "Oil fired heater", "Oilfired", "Oilburner"):
            with self.subTest(name=name):
                self.assert_refused_everywhere(name)

    def test_fuel_heater_makes_and_joined_fuels_run_together_are_refused(self):
        for make in ("Webasto", "Eberspacher", "Espar", "Wallas", "Planar", "Autoterm", "Dickinson", "Refleks",
                     "Truma", "Airtronic", "Hydronic", "Thermotop", "Alde", "Kabola", "Mikuni"):
            for tail in ("heater", "boiler"):
                with self.subTest(name=make + tail):
                    self.assert_refused_everywhere(make + tail)
        for name in ("Woodpellet heater", "Woodpelletheater", "Woodgas heater", "Woodgasheater",
                     "Woodfuelled heater", "Coalfueled heater", "Woodfuelledheater"):
            with self.subTest(name=name):
                self.assert_refused_everywhere(name)

    def test_single_letters_joined_by_any_separator_are_refused(self):
        for name in ("D-i-e-s-e-l heater", "D.i.e.s.e.l heater", "D.i.e.s.e.l.heater", "d_i_e_s_e_l heater",
                     "d__i__e__s__e__l", "D  i  e  s  e  l", "D - i - e - s - e - l heater", "K-e-r-o heater",
                     "B.u.t.a.n.e heater", "W_o_o_d heater", "Cabin B - L P G heater", "Heater A - L P G",
                     "Cabin B - g a s heater", "B - w o o d heater"):
            with self.subTest(name=name):
                self.assertFalse(self.allowable("switch.relay_1", name), name)
        for entity in ("switch.d_i_e_s_e_l", "switch.d__i__e__s__e__l"):
            self.assertFalse(self.allowable(entity, "Plug"), entity)

    def test_a_spelled_out_fuel_beside_another_single_letter_is_refused(self):
        for name in ("Cabin B L P G heater", "Cabin B - L-P-G heater", "Cabin B L-P-G heater",
                     "Cabin B - g-a-s heater", "Cabin B - L  P  G heater", "L P G B heater", "Cabin B c.n.g",
                     "Saloon A - w_o_o_d heater",
                     "Cabin B O I L heater"):
            with self.subTest(name=name):
                self.assert_refused_everywhere(name)
        self.assertFalse(self.allowable("switch.cabin_b_l_p_g_heater", "Plug"))

    def test_single_letters_that_spell_no_fuel_can_be_allowed(self):
        for name in ("Cabin A C heater", "Saloon A.C. heater", "Heater A B C", "Cabin B heater"):
            with self.subTest(name=name):
                self.assertTrue(self.allowable("switch.relay_1", name), name)

    def test_long_names_of_single_letters_are_screened_quickly(self):
        start = time.monotonic()
        for name in ("a " * 10000, "a-._ " * 4000, "a" + " " * 20000, "a a " + "-" * 20000):
            self.allowable("switch.relay_1", name)
        self.assertLess(time.monotonic() - start, 5)

    def test_fuels_in_the_middle_of_a_word_are_refused(self):
        for name in ("Cabindieselheater", "Cabinpropaneheater", "Reddieselheater", "Heaterpropane",
                     "Heaterkerosene", "Naturalgasheater"):
            with self.subTest(name=name):
                self.assert_refused_everywhere(name)

    def test_electric_names_that_look_a_little_like_fuels_can_be_allowed(self):
        for name in ("Redwood cabin", "Redwoodheater", "Redwood heater", "Woodstock", "Woodstock heater",
                     "Woodward", "Woodward heater", "Woodburn cabin heater", "Coalport", "Coalport heater",
                     "Spirit of Example", "Cabin heater", "Electric fan heater", "Gazebo heater", "Coil heater",
                     "Foil heater", "Boiler room heater", "Log cabin heater", "Pete cabin heater",
                     "Cabin A-C heater", "Saloon A.C. heater", "Fireplace", "Electric fireplace", "Alder cabin heater",
                     "Alderheater"):
            with self.subTest(name=name):
                self.assertTrue(self.allowable("switch.relay_1", name), name)


class Leftovers(unittest.TestCase):
    def test_only_unfinished_copies_of_the_list_are_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "allowed-heaters.json"
            stale = folder / "allowed-heaters.json.new-0123456789abcdef"
            kept = [path, folder / "allowed-heaters.json.new-0123",
                    folder / "allowed-heaters.json.new-0123456789abcdeg",
                    folder / "other.json.new-0123456789abcdef",
                    folder / "allowed-heaters.json.new-0123456789abcdef.bak"]
            for item in [stale] + kept:
                item.write_text("x", encoding="utf-8")
            link = folder / ("allowed-heaters.json.new-" + "a" * 16)
            link.symlink_to(path)
            below = folder / ("allowed-heaters.json.new-" + "b" * 16)
            below.mkdir()
            aw_heaters.AllowList(str(path)).remove_leftovers()
            self.assertEqual(sorted(item.name for item in folder.iterdir()),
                             sorted(item.name for item in kept + [link, below]))
        aw_heaters.AllowList(None).remove_leftovers()

if __name__ == "__main__":
    unittest.main()
