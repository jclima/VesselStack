#!/usr/bin/env python3
"""The approval card and entity snapshot.  All data is fictional."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-write"))
import aw_canonical
import aw_card
import aw_template

NOW = 1_800_000_000.0
ORIGIN = {"label": "Boat Chat"}


def payload(**changes):
    value = {"name": "Cabin heater below 40", "sensor_entity": "sensor.cabin_temperature",
             "target_entity": "switch.cabin_heater", "on_below": 40, "off_above": 45, "unit": "F",
             "when_sensor_unavailable": "turn_off", "target_kind": "heater", "max_on_minutes": 120}
    value.update(changes)
    if value["target_kind"] == "other":
        value.pop("max_on_minutes", None)
    return aw_template.validate_payload(value)


def states(reading="50", target="off", sensor_name="Cabin temperature", target_name="Cabin heater",
           unit="°F", device_class="temperature"):
    return {"sensor.cabin_temperature": {"state": reading, "attributes": {
                "unit_of_measurement": unit, "friendly_name": sensor_name, "device_class": device_class}},
            "switch.cabin_heater": {"state": target, "attributes": {"friendly_name": target_name}}}


def build(p=None, s=None, **kwargs):
    return aw_card.build(p or payload(), s or states(), NOW, ORIGIN, **kwargs)


class CardTests(unittest.TestCase):
    def test_scenario_four_lines_and_attestation(self):
        card = build(other_automations=["Morning lights"])
        self.assertEqual(card["fixed"]["lines"], [
            "Name: Cabin heater below 40",
            "Sensor: Cabin temperature (sensor.cabin_temperature)",
            "Is this sensor in the same space as the heater?",
            "Turns on when the reading is below 40 °F (4.4 °C) for 5 minutes.",
            "Switch: Cabin heater (switch.cabin_heater)",
            "Turns off when the reading is above 45 °F (7.2 °C).",
            "If the sensor is unavailable or stops reporting, the switch is turned off.",
            "It can take up to 30 minutes to notice that a sensor stopped reporting.",
            "At most 120 minutes at a time. After 5 minutes off, the count starts again.",
            "If it runs that long at a time, it gets no permit until you reset it in the Control Panel.",
            "After it turns off, this automation does not turn it on again for at least 7 minutes.",
            "If you switch it off by hand it can come back on after 7 minutes. To keep it off, remove this "
            "automation or use the breaker.",
            "If you switch it on by hand, it counts toward the run time. VesselStack turns it off when the "
            "cabin is above 45 °F (7.2 °C), the sensor stops reporting, the run time is used up, or this "
            "automation is off.",
            "If VesselStack's service stops, the heater should turn off within about 4 minutes, if Home Assistant "
            "is running. Check that it has. Do not rely on it for frost protection.",
            "If Home Assistant or the Pi is down, nothing here can switch the heater off. It needs its own "
            "thermostat and cut-off.",
            "Other automations that use this switch: Morning lights",
            "Automations without an id are not checked.",
            "Automations that use a device, area, label, scene or script are not checked.",
            "Reported source (not checked): Boat Chat",
        ])
        self.assertEqual(card["fixed"]["attestation"],
                         "This switch powers only an electric heater. It has its own thermostat and "
                         "over-temperature cut-off. It is safe to lose power at any moment.")
        self.assertEqual(card["fixed"]["notice"],
                         "VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, "
                         "or life-safety equipment. Maintain independent marine instruments and alarms. Never "
                         "depend on this software as the sole source of safety data.")
        self.assertEqual(card["fixed"]["target_kind"], "heater")
        self.assertEqual(card["live"], {"reading": "50 °F", "read_at": "2027-01-15T08:00:00Z"})

    def test_no_other_automations(self):
        lines = build()["fixed"]["lines"]
        self.assertIn("Other automations that use this switch: None found by name.", lines)
        self.assertIn("Automations without an id are not checked.", lines)

    def test_rest_follows_for_minutes(self):
        lines = build(payload(for_minutes=30))["fixed"]["lines"]
        self.assertIn("After it turns off, this automation does not turn it on again for at least 30 minutes.", lines)

    def test_celsius_has_no_conversion(self):
        lines = build(payload(unit="C", on_below=4, off_above=7), states(unit="°C", reading="10"))["fixed"]["lines"]
        self.assertIn("Turns on when the reading is below 4 °C for 5 minutes.", lines)

    def test_other_card(self):
        for choice, line in (("turn_off", "If the sensor is unavailable or stops reporting, the switch is turned off."),
                             ("leave", "If the sensor is unavailable or stops reporting, the switch is left as it is."),
                             ("notify", "If the sensor is unavailable or stops reporting, Home Assistant shows a "
                                        "notification and the switch is left as it is.")):
            card = build(payload(target_kind="other", when_sensor_unavailable=choice),
                         states(target_name="Example load"))
            lines = card["fixed"]["lines"]
            self.assertIn(line, lines)
            self.assertIn("It switches on when the reading drops below 40 °F (4.4 °C). If the reading is already "
                          "below when you approve, it waits until the reading has risen and dropped again. After a "
                          "Home Assistant restart or a sensor dropout it can switch on once the reading has been "
                          "below for 5 minutes, without rising first.", lines)
            self.assertNotIn("Run time", " ".join(lines))
            self.assertEqual(card["fixed"]["attestation"],
                             "This is not a heater, pump, engine, navigation or safety load. It is safe on or "
                             "off, unattended.")

    def test_live_is_outside_the_hash(self):
        first = build(s=states("50"))
        second = aw_card.build(payload(), states("52"), NOW + 500, ORIGIN)
        self.assertNotEqual(first["live"], second["live"])
        self.assertEqual(aw_canonical.sha(first["fixed"]), aw_canonical.sha(second["fixed"]))

    def test_snapshot(self):
        self.assertEqual(aw_card.snapshot(payload(), states()), {
            "sensor": {"entity_id": "sensor.cabin_temperature", "name": "Cabin temperature", "unit": "°F",
                       "device_class": "temperature", "available": True, "side": "above"},
            "target": {"entity_id": "switch.cabin_heater", "name": "Cabin heater", "available": True,
                       "state": "off"}})
        self.assertEqual(build()["fixed"]["snapshot"], aw_card.snapshot(payload(), states()))

    def test_each_listed_change_alters_the_snapshot_and_the_hash(self):
        base = states("50")
        changes = (states("39"), states("42"), states("unavailable"), states("50", target="on"),
                   states("50", target="unavailable"), states("50", sensor_name="Renamed"),
                   states("50", target_name="Renamed"), states("50", unit="°C"),
                   states("50", device_class=None))
        for changed in changes:
            self.assertNotEqual(aw_card.snapshot(payload(), base), aw_card.snapshot(payload(), changed))
            self.assertNotEqual(aw_canonical.sha(build(s=base)["fixed"]),
                                aw_canonical.sha(build(s=changed)["fixed"]))
        self.assertEqual([aw_card.snapshot(payload(), states(r))["sensor"]["side"]
                          for r in ("39.9", "40", "45", "45.1", "unknown")],
                         ["below", "between", "between", "above", "unavailable"])

    def test_control_characters_stripped(self):
        nasty = "Cab\x00in\n\u202eheat\u200ber\u2028\x1b[31m" + "x" * 200
        card = aw_card.build(payload(), states(sensor_name=nasty, target_name=nasty), NOW, {"label": nasty},
                             other_automations=[nasty] * 30)
        text = "".join(card["fixed"]["lines"]) + json.dumps(card["fixed"]["snapshot"], ensure_ascii=False)
        for char in "\x00\n\u202e\u200b\u2028\x1b":
            self.assertNotIn(char, text)
        self.assertNotIn("x" * 81, text)
        self.assertLess(len(text), 4000)

    def test_missing_names_and_hostile_origin_shapes(self):
        current = states()
        del current["switch.cabin_heater"]["attributes"]["friendly_name"]
        for origin in (None, "a string", {"label": 5}, {}):
            card = aw_card.build(payload(), current, NOW, origin)
            self.assertIn("Switch: switch.cabin_heater", card["fixed"]["lines"])
            self.assertIn("Reported source (not checked): unknown", card["fixed"]["lines"])


if __name__ == "__main__":
    unittest.main()
