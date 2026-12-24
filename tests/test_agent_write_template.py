#!/usr/bin/env python3
"""threshold_switch validation, refused targets and the generated automation.  All entities are fictional."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-write"))
import aw_template as template

FIXTURES = ROOT / "tests" / "fixtures"
HEATER_ID = "vesselstack_agent_3f9a1c2e0b7d"
OTHER_ID = "vesselstack_agent_8d21f0a4c6b9"


def heater(**changes):
    value = {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
             "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45, "unit": "F",
             "when_sensor_unavailable": "turn_off", "target_kind": "heater", "max_on_minutes": 120}
    value.update(changes)
    return value


def other(**changes):
    value = heater(name="Example load below 40", target_entity="switch.example_load", target_kind="other")
    del value["max_on_minutes"]
    value.update(changes)
    return value


def states(target="switch.cabin_heater", target_name="Cabin heater", unit="°F", value="50", **target_attributes):
    attributes = {"friendly_name": target_name} if target_name is not None else {}
    attributes.update(target_attributes)
    return {"sensor.cabin_temperature": {"state": value, "attributes": {
                "unit_of_measurement": unit, "friendly_name": "Cabin temperature"}},
            target: {"state": "off", "attributes": attributes}}


class Refusal(unittest.TestCase):
    def refused(self, code, function, *args):
        with self.assertRaises(template.Refused) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)


class PayloadTests(Refusal):
    def test_normalised_heater(self):
        got = template.validate_payload(heater(on_below=40.0, off_above=45.5))
        self.assertEqual(got, {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
                               "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45.5,
                               "unit": "°F", "for_minutes": 5, "target_kind": "heater",
                               "when_sensor_unavailable": "turn_off", "max_on_minutes": 120})
        self.assertIs(type(got["on_below"]), int)
        self.assertEqual(template.validate_payload(got), got)

    def test_every_field_rule(self):
        bad = {
            "name": ["", " x", "x" * 61, "Heater {{ 1 }}", "a\nb", "Heater\n", "Radiateur é", "a%b", "a_b",
                     "a\"b", "a:b", 7, None],
            "sensor_entity": ["switch.x", "sensor.X", "sensor.x\n", "sensor.a-b", "sensor.", "sensor.x'] %}",
                              "sensor.a.b", "sensor.café", "sensor.vesselstack_agent_permit_3f9a1c2e0b7d", 1],
            "target_entity": ["light.cabin", "switch.x\n", "switch.X", "switch.x, switch.y", ["switch.x"],
                              "switch.x')}}{{ 1", "homeassistant.turn_off", "switch.٣"],
            "on_below": [True, "40", None, float("nan"), float("inf"), 1e9, -1e9, 10 ** 400, 40.12345, 45, 46],
            "off_above": [True, "45", None, float("nan"), float("-inf"), 1e16, 40, 39],
            "unit": ["", "°F {{ 1 }}", "x" * 17, 5, None],
            "for_minutes": [-1, 121, 1.5, True, "5", None],
            "target_kind": ["pump", "Heater", "", None],
            "when_sensor_unavailable": ["turn_on", "", None],
            "max_on_minutes": [0, 1441, 1.5, True, "120", None],
        }
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=str(value)[:40]):
                    self.refused("bad_request", template.validate_payload, heater(**{field: value}))

    def test_limits_accepted(self):
        for changes in ({"name": "A"}, {"name": "A" * 60}, {"name": "Cabin (fwd), heater's run-2."},
                        {"for_minutes": 0}, {"for_minutes": 120}, {"max_on_minutes": 1}, {"max_on_minutes": 1440},
                        {"on_below": 32, "off_above": 34.5}, {"sensor_entity": "sensor.2nd_cabin"}):
            template.validate_payload(heater(**changes))

    def test_missing_and_unknown_fields(self):
        for field in ("name", "sensor_entity", "target_entity", "on_below", "off_above", "unit",
                      "when_sensor_unavailable", "target_kind", "max_on_minutes"):
            value = heater()
            del value[field]
            self.refused("bad_request", template.validate_payload, value)
        self.refused("bad_request", template.validate_payload, heater(automation={"actions": []}))
        self.refused("bad_request", template.validate_payload, None)

    def test_heater_is_always_turn_off(self):
        for choice in ("leave", "notify"):
            self.refused("bad_request", template.validate_payload, heater(when_sensor_unavailable=choice))
            template.validate_payload(other(when_sensor_unavailable=choice))

    def test_other_takes_no_run_limit(self):
        self.refused("bad_request", template.validate_payload, other(max_on_minutes=60))


class EntityTests(Refusal):
    def check(self, payload=None, **kwargs):
        template.check_entities(template.validate_payload(payload or heater()), states(**kwargs))

    def bad(self, code, payload=None, **kwargs):
        return self.refused(code, self.check, payload) if not kwargs else self.refused(
            code, lambda: self.check(payload, **kwargs))

    def test_good(self):
        self.check()
        self.check(heater(unit="C", on_below=4, off_above=7), unit="°C", value="10")

    def test_unit_mismatch_names_sensor_unit(self):
        message = self.bad("bad_request", unit="°C", value="10")
        self.assertIn("°C", message)
        self.bad("bad_request", heater(unit="C", on_below=4, off_above=7), unit="°F")
        self.bad("bad_request", unit=None)

    def test_heater_needs_a_temperature_sensor(self):
        self.bad("bad_request", heater(unit="%"), unit="%")

    def test_sensor_must_exist_and_be_numeric(self):
        for value in ("unavailable", "unknown", "warm", "nan", "inf", ""):
            self.bad("precondition", value=value)
        current = states()
        del current["sensor.cabin_temperature"]
        self.refused("precondition", template.check_entities, template.validate_payload(heater()), current)

    def test_target_must_exist(self):
        current = states()
        del current["switch.cabin_heater"]
        self.refused("precondition", template.check_entities, template.validate_payload(heater()), current)

    def test_assumed_state_and_group_refused(self):
        self.bad("refused_target", assumed_state=True)
        self.bad("refused_target", entity_id=["switch.a", "switch.b"])
        self.bad("refused_target", entity_id=[])
        self.check(assumed_state=False)

    def test_name_is_taken_from_home_assistant_not_the_model(self):
        self.bad("refused_target", target_name="Bilge pump")


REFUSED = {
    "abbreviations": ["Batt Chgr", "Chgr", "Chrgr", "Inv", "A/P", "Port Lt", "Stbd Lt", "Depth", "Depth finder",
                      "Fish finder", "Winch", "Trim tabs", "Stabiliser", "Jumpstart", "Aircon", "Air Con",
                      "Air conditioning"],
    "pump": ["Bilge Pump", "bilge_pump_2", "bilgepump", "BilgePump", "Washdown Pumps", "Fresh water pump",
             "pump1", "Pumpout", "Sump", "Macerator", "Livewell", "Watermaker", "Bilge", "Fresh-water PUMP",
             "shower_sumppump", "Bilge pmp", "Toilet"],
    "engine cooling": ["Raw water", "Rawwater flow", "raw_water_cooling", "Engine cooling fan", "Coolant",
                       "Seacock", "Impeller"],
    "ignition and engine": ["Ignition", "IGN 1", "Port ign", "Starter", "Engine start", "Glow plug",
                            "glowplugs", "Engines", "Port engine", "EngineRoom fan", "Port eng", "Motor",
                            "Block heater", "Generator", "Genset", "Gen start"],
    "fuel and gas": ["Fuel", "Fuel pump", "Fuel solenoid", "Refuel", "Blower", "Bilge blowers", "Gas",
                     "LPG solenoid", "LPG", "gas_valve", "Propane", "Petrol"],
    "lights": ["Navigation lights", "Nav light", "nav_lights", "Navlights", "Anchor light", "anchorlight",
               "Steaming light", "Masthead", "masthead_light", "Mast light", "Running lights", "Sidelights",
               "Side light", "Sternlight", "Stern light", "Port light", "Starboard light", "Tricolour",
               "Tricolor", "All round light"],
    "steering": ["Steering", "Autopilot", "Auto pilot", "auto_pilot", "Windlass", "Anchor windlass",
                 "Wind lass", "Bow thruster", "Rudder"],
    "electronics": ["Radio", "VHF", "vhf_radio", "V.H.F.", "VHF2", "AIS", "A.I.S.", "Instruments",
                    "Instrument panel", "GPS", "GPS2", "Plotter", "Chartplotter", "Chart plotter", "Radar",
                    "MFD", "Depth sounder", "SSB"],
    "alarms and locks": ["Alarm", "Alarms", "Bilgealarm", "Smoke detector", "CO detectors", "Lock", "Locks",
                         "Door lock", "doorlock", "Padlock", "Siren", "Horn", "Foghorn"],
    "power": ["Battery charger", "Charger", "Chargers", "batterycharger", "Inverter", "inverter_1",
              "Shore power", "shorepower", "Shore"],
    "fuel heaters": ["Diesel heater", "dieselheater", "Paraffin heater", "Kerosene stove", "Propane heater",
                     "Webasto", "Eberspacher", "Eberspächer", "Espar heater", "Wallas", "Planar 2D",
                     "Autoterm", "Dickinson", "Refleks", "Truma", "Airtronic", "Hydronic"],
    "battery loads": ["Battery heater", "Battery blanket", "Battery pad", "Batteries fan", "Batt heater",
                      "batteryheater", "battpad", "House battery"],
    "oil heaters": ["Oil heater", "Oil radiator", "Oil-filled radiator", "oilheater", "Oil filled heater",
                    "Oil stove", "oil_furnace"],
    "bed warmers": ["Electric blanket", "Heated blanket", "electricblanket", "Mattress warmer", "Mattress pad",
                    "Bed warmer", "bedwarmer", "Bed heater", "Bunk warmer", "Berth heater"],
    "medical": ["CPAP", "cpap_machine", "BiPAP", "Oxygen", "Oxygen concentrator", "O2 machine", "Medical outlet",
                "Nebulizer", "Nebuliser", "Medicine fridge", "Medication cooler", "Meds fridge", "Insulin fridge",
                "medicinefridge", "Vaccine refrigerator"],
}

ALLOWED = ["Cabin light", "Starboard cabin light", "Port reading light", "Pumpkin lights", "Clock",
           "Cockpit clock", "Galley fan", "Cabin fan 2", "Courtesy lights", "Fridge", "Salon LED strip",
           "Gasket cupboard light", "Navy blue strip", "Genoa locker light", "Cooler", "Deck shower light",
           "Saloon speaker", "Outlet 3", "Relay_7", "USB outlets", "Aisle light", "Wheelhouse dimmer",
           "Forepeak light", "Bilge light", "Bedroom light", "Bed light", "Batten lights",
           "Boiling point lamp", "Media outlet", "Bilge Lts", "Port cabin lt", "AC outlet", "Thorn", "Block lights", "Theater lights"]

HEATERS = ["Cabin heater", "cabin_heater", "CabinHeater", "Heaters", "Heat", "Heating", "Fan heater 2",
           "heater1", "Furnace", "Radiators", "Boiler", "Towel warmer",
           "Towelwarmer", "Electric Heat", "Heated seat", "HTR", "Fireplace", "Heat mat", "preheat"]


class TargetNameTests(Refusal):
    def target(self, kind, object_id="switch.example_load", friendly="Example load", name="Cold rule"):
        payload = (heater if kind == "heater" else other)(name=name, target_entity=object_id)
        template.check_target(template.validate_payload(payload),
                              {"state": "off", "attributes": {"friendly_name": friendly}})

    def test_each_refused_class(self):
        for group, names in REFUSED.items():
            for name in names:
                for kind in ("heater", "other"):
                    with self.subTest(group=group, name=name, kind=kind):
                        self.refused("refused_target", self.target, kind, "switch.relay_1", name)

    def test_new_classes_on_the_entity_id_and_proposal_name(self):
        for object_id in ("switch.battery_heater", "switch.oil_heater", "switch.electric_blanket",
                          "switch.bed_warmer", "switch.cpap", "switch.medicine_fridge"):
            for kind in ("heater", "other"):
                with self.subTest(object_id=object_id, kind=kind):
                    self.refused("refused_target", self.target, kind, object_id, "Relay one")
        for name in ("Battery heater cold", "CPAP at night", "Medicine fridge cold"):
            for kind in ("heater", "other"):
                with self.subTest(name=name, kind=kind):
                    self.refused("refused_target", self.target, kind, "switch.relay_1", "Relay one", name)

    def test_refused_on_the_entity_id_alone(self):
        for object_id in ("switch.bilge_pump", "switch.nav_lights", "switch.vhf", "switch.shore_power",
                          "switch.diesel_heater", "switch.anchor_light_2", "switch.autopilot",
                          "switch.gas_solenoid", "switch.doorlock"):
            for friendly in ("Relay one", None):
                with self.subTest(object_id=object_id, friendly=friendly):
                    self.refused("refused_target", self.target, "other", object_id, friendly)

    def test_ordinary_names_are_not_refused(self):
        for name in ALLOWED:
            for kind in ("heater", "other"):
                with self.subTest(name=name, kind=kind):
                    self.target(kind, "switch.relay_1", name)

    def test_heater_like_name_refused_as_other(self):
        for name in HEATERS:
            with self.subTest(name=name):
                self.refused("refused_target", self.target, "other", "switch.relay_1", name)
                self.target("heater", "switch.relay_1", name)
        self.refused("refused_target", self.target, "other", "switch.cabin_heater", "Relay one")
        self.refused("refused_target", self.target, "other", "switch.relay_1", "Relay one", "Cabin heater cold")

    def test_run_together_heater_names_refused_as_other(self):
        for name in ("cockpitheater", "boatheater", "aftheater", "electricheat", "glassheat", "cabinheaterport",
                     "electricheatermat", "cabinhtr", "htrfwd"):
            with self.subTest(name=name):
                self.refused("refused_target", self.target, "other", "switch." + name, "Relay one")
                self.target("heater", "switch." + name, "Relay one")

    def test_run_together_refused_classes(self):
        for name in ("magneticlock", "electriclock", "runninglights", "steaminglight", "tricolourlight",
                     "tricolorlamp", "instrumentpanel", "rawwatervalve", "coolingfan", "aistransponder",
                     "gasbottle", "eberspaecher"):
            for kind in ("heater", "other"):
                with self.subTest(name=name, kind=kind):
                    self.refused("refused_target", self.target, kind, "switch." + name, "Relay one")

    def test_exempt_whole_words(self):
        for name in ("Wheat", "Theatre lights", "Theaters", "Cheat sheet lamp", "Clocks", "Blocks", "Flock"):
            self.target("other", "switch.relay_1", name)

    def test_wheat_is_not_heat(self):
        self.target("other", "switch.relay_1", "Wheat grinder light")


class GeneratorTests(Refusal):
    def golden(self, name):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    def build(self, payload, automation_id=HEATER_ID):
        return template.automation(template.validate_payload(payload), automation_id)

    def test_heater_equals_golden(self):
        got = self.build(heater())
        self.assertEqual(got, self.golden("agent_heater_automation.json"))
        self.assertEqual(json.dumps(got), json.dumps(self.golden("agent_heater_automation.json")))

    def test_other_equals_golden(self):
        got = self.build(other(), OTHER_ID)
        self.assertEqual(json.dumps(got), json.dumps(self.golden("agent_other_automation.json")))

    def test_times_follow_for_minutes(self):
        for minutes, rest in ((0, 420), (5, 420), (7, 420), (30, 1800), (120, 7200)):
            variables = self.build(heater(for_minutes=minutes))["actions"][0]["variables"]
            self.assertIn(">= %d }}" % (minutes * 60), variables["cold_long"])
            self.assertIn(">= %d }}" % rest, variables["rested"])
            config = self.build(other(for_minutes=minutes), OTHER_ID)
            self.assertEqual(config["triggers"][0]["for"], {"seconds": minutes * 60})
            # The lost-sensor delay is fixed at 5 minutes and does not follow for_minutes.
            lost = config["actions"][1]["choose"][0]["conditions"][0]["value_template"]
            self.assertIn("last_changed).total_seconds() >= 300)", lost)

    def test_states_index_form_for_digit_object_ids(self):
        for config in (self.build(heater(sensor_entity="sensor.2_cabin", target_entity="switch.2_cabin")),
                       self.build(other(sensor_entity="sensor.2_cabin", target_entity="switch.2_load"), OTHER_ID)):
            text = json.dumps(config)
            self.assertIn("states['sensor.2_cabin']", text)
            self.assertNotIn("states.sensor", text)
            self.assertNotIn("states.switch", text)

    def test_leave_and_notify(self):
        leave = self.build(other(when_sensor_unavailable="leave"), OTHER_ID)["actions"][1]["choose"]
        self.assertEqual(len(leave), 2)
        self.assertNotIn("not sensor_ok", json.dumps(leave))
        notify = self.build(other(when_sensor_unavailable="notify"), OTHER_ID)["actions"][1]["choose"]
        self.assertEqual(notify[0]["sequence"], [{"action": "persistent_notification.create", "data": {
            "notification_id": OTHER_ID, "title": "VesselStack",
            "message": "The sensor sensor.cabin_temperature is not reporting."}}])

    def test_actions_within_allowlist(self):
        def walk(node, found):
            if isinstance(node, dict):
                if isinstance(node.get("action"), str):
                    found.add(node["action"])
                self.assertFalse({"service", "service_template", "event", "device_id"} & set(node)
                                 - ({"event"} if node.get("trigger") == "homeassistant" else set()))
                for value in node.values():
                    walk(value, found)
            elif isinstance(node, list):
                for value in node:
                    walk(value, found)

        found = set()
        configs = [self.build(heater())] + [self.build(other(when_sensor_unavailable=c), OTHER_ID)
                                            for c in ("turn_off", "leave", "notify")]
        for config in configs:
            walk(config["actions"], found)
        self.assertEqual(found, {"switch.turn_on", "switch.turn_off", "persistent_notification.create"})

    def test_friendly_name_is_inert(self):
        hostile = "{{ states.light }}{% x %}\n$(reboot) homeassistant.restart"
        current = states(target_name="Relay " + hostile)
        current["sensor.cabin_temperature"]["attributes"]["friendly_name"] = hostile
        payload = template.validate_payload(heater())
        template.check_entities(payload, current)
        text = json.dumps(template.automation(payload, HEATER_ID))
        for piece in ("states.light", "reboot", "restart", "Relay"):
            self.assertNotIn(piece, text)

    def test_proposal_name_appears_only_in_the_alias(self):
        name = "Zebra (alias) rule"
        for payload, ident in ((heater(name=name), HEATER_ID), (other(name=name, when_sensor_unavailable="notify"), OTHER_ID)):
            config = self.build(payload, ident)
            self.assertEqual(config.pop("alias"), "VesselStack: " + name)
            self.assertNotIn("Zebra", json.dumps(config))

    def test_unvalidated_input_cannot_reach_the_generator(self):
        good = template.validate_payload(heater())
        for field, value in (("name", "{{ 1 }}"), ("sensor_entity", "sensor.a'] }}"),
                             ("target_entity", "switch.a') }}"), ("on_below", "40 }}{{ 1"),
                             ("unit", "{{ 1 }}")):
            self.refused("bad_request", template.automation, dict(good, **{field: value}), HEATER_ID)
        for ident in ("x", "vesselstack_agent_{{ 1 }}", HEATER_ID + "\n", None):
            self.refused("bad_request", template.automation, good, ident)


if __name__ == "__main__":
    unittest.main()
