"""The approval card and entity snapshot (plan 3.1, 3.4 step 5 and 3.9).  Pure.

card["fixed"] is what the approval hashes; card["live"] is the reading shown beside it.  Names from
Home Assistant and the origin label are untrusted and are cut to one plain line.
"""
from __future__ import annotations

import datetime as dt

from aw_template import (MIN_REST_MINUTES, OPTIONAL, REQUIRED, RUN_RESET_MINUTES, STALE, clean,
                         normalise_unit, parse_number)

FIELDS = REQUIRED + OPTIONAL  # the only names an origin may report as not given by the owner
FIELD_WORDS = {"on_below": "the turn-on value", "off_above": "the turn-off value",
               "for_minutes": "the wait before it turns on", "max_on_minutes": "the longest run",
               "sensor_entity": "the sensor", "target_entity": "the switch"}

ATTESTATION = {
    "heater": "This switch powers only an electric heater. It has its own thermostat and over-temperature "
              "cut-off. It is safe to lose power at any moment.",
    "other": "This is not a heater, pump, engine, navigation or safety load. It is safe on or off, unattended.",
}
NOTICE = ("VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or "
          "life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this "
          "software as the sole source of safety data.")
UNAVAILABLE = {
    "turn_off": "the switch is turned off.",
    "leave": "the switch is left as it is.",
    "notify": "Home Assistant shows a notification and the switch is left as it is.",
}
MAX_OTHERS = 10


def _entity(states, entity_id):
    state = states.get(entity_id) or {}
    return state.get("state"), state.get("attributes") or {}


def snapshot(payload, states):
    """What approval compares again: names, unit, class, availability, on or off and threshold side."""
    sensor_state, sensor = _entity(states, payload["sensor_entity"])
    target_state, target = _entity(states, payload["target_entity"])
    value = parse_number(sensor_state)
    if value is None:
        side = "unavailable"
    elif value < payload["on_below"]:
        side = "below"
    else:
        side = "above" if value > payload["off_above"] else "between"
    return {
        "sensor": {"entity_id": payload["sensor_entity"], "name": clean(sensor.get("friendly_name") or ""),
                   "unit": normalise_unit(clean(sensor.get("unit_of_measurement") or "", 16)),
                   "device_class": clean(sensor.get("device_class") or "", 40),
                   "available": value is not None, "side": side},
        "target": {"entity_id": payload["target_entity"], "name": clean(target.get("friendly_name") or ""),
                   "available": target_state in ("on", "off"),
                   "state": target_state if target_state in ("on", "off") else "unavailable"},
    }


def _named(entity):
    return "%s (%s)" % (entity["name"], entity["entity_id"]) if entity["name"] else entity["entity_id"]


def _temperature(value, unit):
    text = "%s %s" % (value, unit)
    if unit == "°F":
        text += " (%s °C)" % round((value - 32) * 5 / 9, 1)
    return text


def build(payload, states, now, origin, other_automations=(), unchecked=False):
    """`other_automations` are the names of other automations that mention the target.  `unchecked`
    means some were not read, so the card must not say that there are none."""
    seen = snapshot(payload, states)
    unit = payload["unit"]
    below = _temperature(payload["on_below"], unit)
    above = _temperature(payload["off_above"], unit)
    heater = payload["target_kind"] == "heater"
    lines = [
        "Name: %s" % payload["name"],
        "Sensor: %s" % _named(seen["sensor"]),
    ] + (["Is this sensor in the same space as the heater?"] if heater else []) + [
        "Turns on when the reading is below %s for %d minutes." % (below, payload["for_minutes"]),
        "Switch: %s" % _named(seen["target"]),
        "Turns off when the reading is above %s." % above,
        "If the sensor is unavailable or stops reporting, %s" % UNAVAILABLE[payload["when_sensor_unavailable"]],
        "It can take up to %d minutes to notice that a sensor stopped reporting." % (STALE // 60),
    ]
    if heater:
        rest = max(MIN_REST_MINUTES, payload["for_minutes"])
        lines += [
            "At most %d minutes at a time. After %d minutes off, the count starts again."
            % (payload["max_on_minutes"], RUN_RESET_MINUTES),
            "If it runs that long at a time, it gets no permit until you reset it in the Control Panel.",
            "After it turns off, this automation does not turn it on again for at least %d minutes." % rest,
            "If you switch it off by hand it can come back on after %d minutes. To keep it off, remove this "
            "automation or use the breaker." % rest,
            "If you switch it on by hand, it counts toward the run time. VesselStack turns it off when the "
            "cabin is above %s, the sensor stops reporting, the run time is used up, or this automation is off."
            % above,
            "If VesselStack's service stops, the heater should turn off within about 4 minutes, if Home Assistant "
            "is running. Check that it has. Do not rely on it for frost protection.",
            "If Home Assistant or the Pi is down, nothing here can switch the heater off. It needs its own "
            "thermostat and cut-off.",
        ]
    else:
        wait = payload["for_minutes"]
        again = "once the reading has been below for %d minutes" % wait if wait else "as soon as it is below"
        lines.append("It switches on when the reading drops below %s. If the reading is already below when you "
                     "approve, it waits until the reading has risen and dropped again. After a Home Assistant "
                     "restart or a sensor dropout it can switch on %s, without rising first." % (below, again))
    names = [name for name in (clean(n) for n in other_automations) if name]
    listed = ", ".join(names[:MAX_OTHERS])
    if len(names) > MAX_OTHERS:
        listed += " and %d more" % (len(names) - MAX_OTHERS)
    if unchecked:
        listed += "; others could not be checked." if listed else "could not be checked."
    listed = listed or "None found by name."
    label = origin.get("label") if isinstance(origin, dict) else None
    lines += [
        "Other automations that use this switch: %s" % listed,
        "Automations without an id are not checked.",
        "Automations that use a device, area, label, scene or script are not checked.",
        "Reported source (not checked): %s" % ((clean(label) if isinstance(label, str) else "") or "unknown"),
    ]
    unstated = [FIELD_WORDS.get(name, name) for name in FIELDS
                if isinstance(origin, dict) and name in (origin.get("unstated") or ())]
    if unstated:
        lines.append("Boat Chat reports that you did not give: %s. Check it before you approve."
                     % ", ".join(unstated))
    reading = clean(_entity(states, payload["sensor_entity"])[0] or "unavailable", 20)
    return {
        "fixed": {"title": payload["name"], "target_kind": payload["target_kind"], "lines": lines,
                  "attestation": ATTESTATION[payload["target_kind"]], "notice": NOTICE, "snapshot": seen},
        "live": {"reading": "%s %s" % (reading, unit) if seen["sensor"]["available"] else reading,
                 "read_at": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
    }
