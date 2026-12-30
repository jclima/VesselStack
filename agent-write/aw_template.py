"""The threshold_switch payload, the refused targets and the generated automation (plan 3.2 and 3.5).

Pure: no files, network or clock.  The only model text that reaches the automation is the validated
name, in its alias.  Every template is built from checked entity ids and numbers.
"""
from __future__ import annotations

import math
import re
import unicodedata

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,'()-]{0,59}")
SENSOR = re.compile(r"sensor\.[a-z0-9_]+")
TARGET = re.compile(r"switch\.[a-z0-9_]+")
AUTOMATION_ID = re.compile(r"vesselstack_agent_[0-9a-f]{12}")
PERMIT_PREFIX = "sensor.vesselstack_agent_permit_"
REQUIRED = ("name", "sensor_entity", "target_entity", "on_below", "off_above", "unit",
            "when_sensor_unavailable", "target_kind")
OPTIONAL = ("for_minutes", "max_on_minutes")
UNITS = {"F": "°F", "C": "°C"}
TEMPERATURES = ("°F", "°C")
COLDEST = {"°F": 32, "°C": 0}    # the lowest on_below of a heater
HOTTEST = {"°F": 86, "°C": 30}   # the highest off_above of a heater
SMALLEST_GAP = {"°F": 2, "°C": 1}  # less would switch a heater on and off in quick turns
RUN_RESET_MINUTES = 5            # off this long and the run time counts from zero again (aw_guard.CLOSE)
LIMIT = 10000
STALE = 1800
PERMIT_WINDOW = 240
MIN_REST_MINUTES = 7
LOST_SECONDS = 300

# Refused targets.  Matched on whole words; the prefix and suffix lists catch names run together.
_EXACT = frozenset("""
    pump pmp sump macerator livewell watermaker washdown toilet
    rawwater cooling coolant impeller seacock
    ignition ign starter start starting glow glowplug engine eng motor generator genset gen blockheater
    fuel refuel blower gas gasoline gasvalve gassolenoid gasline gasstove gasheater gascooker lpg cng
    propane butane petrol diesel paraffin kerosene
    navigation nav navlight navlamp anchor steaming masthead running sidelight sternlight portlight
    starboardlight stbdlight mastlight sidelamp sternlamp portlamp starboardlamp mastlamp tricolour
    tricolor allround
    steering autopilot windlass capstan rudder thruster bowthruster
    radio vhf ais ssb epirb nmea instrument gps gnss plotter chartplotter radar mfd sounder transducer
    transponder
    alarm detector siren horn foghorn lock deadbolt
    charger charging batterycharger inverter shore shorepower
    webasto eberspacher espar wallas planar autoterm dickinson refleks truma airtronic hydronic thermotop
    alde kabola mikuni
    chgr chrgr inv depth fishfinder winch trimtab stabilizer stabiliser jumpstart aircon airconditioner
    airconditioning portlt starboardlt stbdlt sternlt sidelt mastlt
    batt meds o2 insulin vaccine vaccines
""".split())
PAIR_ONLY = frozenset(("ap",))  # "A/P", the autopilot
PREFIXES = tuple("""
    pump engine fuel diesel propane paraffin kerosene anchor masthead vhf gps radar radio autopilot
    windlass ignition starter inverter charger shorepower navlight navlamp navig steering alarm blower
    gasoline lpg webasto ebersp espar glowplug running steaming tricolo instrument rawwater cooling gas ais
""".split())
SUFFIXES = tuple("""
    pump chgr alarm detector charger inverter starter radio radar windlass autopilot blower engine fuel
    navlight sidelight sternlight ignition plotter thruster diesel
""".split())
HEATER_WORDS = ("heat", "heater", "heating", "furnace", "radiator", "boiler", "stove", "warmer")
# Found anywhere in a word.  The second line is Spanish, French, German, Portuguese and Italian.
HEATER_PARTS = HEATER_WORDS + ("htr", "fireplace") + (
    "calefac", "radiador", "estufa", "chauff", "radiateur", "heizung", "heizer", "heizl", "aquecedor",
    "riscald", "stufa", "termosifon", "scaldabagno")
# Refused whatever the kind: supply breakers, hydraulics, valves, cooking and ironing, and foreign words for
# pump, bilge, engine, fuel, gas and navigation lights.
MORE = frozenset("""
    breaker mainbreaker hydraulic valve seacock kettle oven stove hotplate iron dryer drier hairdryer
    bomba pompe pumpe pompa sentina cale porao moteur motore maschine
    combustible combustivel combustibile carburant carburante kraftstoff brennstoff treibstoff gasolina gasoil
    gazole essence benzin benzina nafta gaz
    fondeo mouillage ankerlicht positionslicht positionslaterne
    kero kerosine petroleum ethanol bioethanol methanol methylated meths alcohol naphtha pellet wood woodburner
    woodburning logburner coal charcoal whitespirit
    kerosin naphta firewood biogas biomass anthracite peat biopropane biolpg biobutane methylatedspirit
    oilburner oilburning oilfire oilfired
""".split())
MORE_PREFIXES = ("hydraulic", "naveg", "positionslicht", "positionslaterne", "kraftstoff")
MORE_SUFFIXES = ("breaker", "valve", "pumpe", "pompe", "kettle", "dryer", "hotplate")
# A heater sensor named for one of these is not in the room the heater warms.
ELSEWHERE = ("fridge", "refrig", "freezer", "icebox", "outdoor", "outside", "engine", "coolant", "exhaust",
             "water", "batter")
CONFUSABLE = ("CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC")
EXACT = _EXACT | MORE
# Battery loads, electric blankets, medical devices and medicine, wherever the text is in a word.
SENSITIVE_PARTS = ("battery", "batteries", "battheat", "batthtr", "battpad", "battblanket", "blanket",
                   "mattress", "cpap", "bipap", "oxygen", "nebul", "medic", "insulin", "vaccine")
BEDS = frozenset(("bed", "beds", "bunk", "bunks", "berth", "berths"))
# A fuel run together with what burns it, from the start of a word, so that "redwoodheater" stays.
# Fuels and makes of fuel-burning heater, one or several joined.  "fire" also covers "fired" and "fireplace".
FUEL_HEAT = re.compile(
    r"((bio)?(kero(sin|sine|sene)?|paraffin|petrol(eum)?|gasoline|gasolina|gasoil|gas|lpg|cng|propane|butane"
    r"|diesel|fuel"
    r"|ethanol|methanol|meths|methylated(spirits?)?|whitespirits?|alcohol|naphth?a|pellets?|firewood|wood"
    r"|logburn(er|ing)|coal|charcoal|anthracite|peat|biomass|gazole|gaz|essence|benzina?|nafta|combustible|combustivel"
    r"|combustibile|carburante?|kraftstoff|brennstoff|treibstoff"
    r"|webasto|eberspacher|espar|wallas|planar|autoterm|dickinson|refleks|truma|airtronic|hydronic|thermotop|alde"
    r"|kabola|mikuni))+"
    r"(fire|fuell?ed|heat|htr|burner|burning|stove|furnace|boiler|warmer|radiator)")
# Fuels refused wherever they are in a word, so that "cabindieselheater" is too.
FUEL_PARTS = ("diesel", "propane", "butane", "kerosene", "kerosine", "paraffin", "gasoline", "naturalgas")
# The refused words above that are fuels or makes of fuel-burning heater, for "B - L P G": three or more single
# letters are refused if what they spell contains one, whatever other letters run into them.  Oil is not in the
# lists as a word (OIL_HEAT and _sensitive refuse it), so it is added.
FUEL_WORDS = tuple(word for word in EXACT.union(FUEL_PARTS)
                   if len(word) >= 3 and FUEL_HEAT.match(word + "heat")) + ("oil",)
SPELLED = re.compile(r"(?<![A-Za-z0-9])[A-Za-z](?:[ _.-]+[A-Za-z](?![A-Za-z0-9])){2,}")
# An oil heater may burn oil or only be filled with it.  A bed heater warms bedding.  Both are refused.
OIL_HEAT = re.compile(r"oil(filled)?(fire|heat|htr|burner|burning|radiator|stove|furnace|boiler|warmer)"
                      r"|(heater|htr)oil")
BED_HEAT = re.compile(r"(bed|bunk|berth)(warmer|heat|htr|pad)")
# Whole words only, so that "cockpitheater" or "electriclock" is still refused.
NOT_HEAT = frozenset(("wheat", "wheats", "cheat", "cheats", "sheath", "sheaths", "theater", "theaters",
                      "theatre", "theatres"))
NOT_LOCK = frozenset(("clock", "clocks", "block", "blocks", "flock", "flocks"))
NOT_PREFIXED = ("pumpkin", "gasket", "aisle")


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _bad(message):
    return Refused("bad_request", message)


def clean(text, limit=80):
    """One line of plain text: no control, format or bidirectional characters."""
    text = "".join(c for c in str(text) if unicodedata.category(c)[0] != "C"
                   and unicodedata.category(c) not in ("Zl", "Zp"))
    return " ".join(text.split())[:limit]


def normalise_unit(unit):
    unit = unicodedata.normalize("NFKC", str(unit))  # one-character degree signs
    return UNITS.get(unit, unit)


def _class_and_unit(attributes):
    return (clean(attributes.get("device_class") or "", 40),
            normalise_unit(clean(attributes.get("unit_of_measurement") or "", 16)))


def same_measure(payload, snapshot, attributes):
    """Whether a sensor still reports what was approved.  If not, its number means nothing here."""
    device_class, unit = _class_and_unit(attributes)
    approved = ((snapshot or {}).get("sensor") or {}).get("device_class")
    return unit == payload["unit"] and (approved != "temperature" or device_class == "temperature")


_DEGREE = re.compile(r"^(°|degrees?|deg)")
_TEMPERATURE_SPELLINGS = frozenset(("c", "f", "k", "celsius", "celcius", "fahrenheit", "kelvin"))
_TEMPERATURE_PARTS = ("temperature", "thermometer", "thermostat")  # anywhere in a word


def temperature_like(unit, device_class, *names):
    """Whether a sensor reads a temperature, however its unit is spelled or whatever it is called.

    Only for refusing and for finding misfiled rows.  What a heater accepts is still a real °F or °C."""
    text = unicodedata.normalize("NFKC", str(unit or "").replace("º", "°"))  # NFKC would make "º" an "o"
    spelled = _DEGREE.sub("", re.sub(r"[\s._-]+", "", text).lower())
    return (spelled in _TEMPERATURE_SPELLINGS or device_class == "temperature"
            or any(word.endswith("temp") or any(part in word for part in _TEMPERATURE_PARTS)
                   for name in names if name for word in _words(name)[0]))


def parse_number(value):
    """A finite float from a Home Assistant state string, else None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad("%s must be a number." % field)
    if isinstance(value, float) and not math.isfinite(value):
        raise _bad("%s must be a finite number." % field)
    if not -LIMIT <= value <= LIMIT or round(value, 3) != value:
        raise _bad("%s is out of range or has more than three decimals." % field)
    return int(value) if value == int(value) else value


def _whole(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _bad("%s must be a whole number from %d to %d." % (field, low, high))
    return value


def _match(pattern, value, field):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _bad("%s is not allowed." % field)
    return value


def validate_payload(raw):
    """The normalised payload, or Refused.  Running it twice gives the same result."""
    if not isinstance(raw, dict):
        raise _bad("The proposal must be an object.")
    if set(raw) - set(REQUIRED) - set(OPTIONAL):
        raise _bad("The proposal has a field that is not allowed.")
    missing = [name for name in REQUIRED if name not in raw]
    if missing:
        raise _bad("Missing: %s." % ", ".join(missing))
    kind = raw["target_kind"]
    if kind not in ("heater", "other"):
        raise _bad("target_kind must be heater or other.")
    unavailable = raw["when_sensor_unavailable"]
    if unavailable not in ("turn_off", "leave", "notify"):
        raise _bad("when_sensor_unavailable must be turn_off, leave or notify.")
    if kind == "heater" and unavailable != "turn_off":
        raise _bad("A heater must turn off when the sensor is unavailable.")
    unit = raw["unit"]
    if not isinstance(unit, str) or not 0 < len(unit) <= 16 or clean(unit) != unit or set(unit) & set("{}<>'\"\\"):
        raise _bad("unit is not allowed.")
    payload = {
        "name": _match(NAME, raw["name"], "name"),
        "sensor_entity": _match(SENSOR, raw["sensor_entity"], "sensor_entity"),
        "target_entity": _match(TARGET, raw["target_entity"], "target_entity"),
        "on_below": _number(raw["on_below"], "on_below"),
        "off_above": _number(raw["off_above"], "off_above"),
        "unit": normalise_unit(unit),
        "for_minutes": _whole(raw.get("for_minutes", 5), "for_minutes", 0, 120),
        "target_kind": kind,
        "when_sensor_unavailable": unavailable,
    }
    if payload["sensor_entity"].startswith(PERMIT_PREFIX):
        raise _bad("sensor_entity is not allowed.")
    if payload["off_above"] <= payload["on_below"]:
        raise _bad("off_above must be higher than on_below.")
    if kind == "heater":
        _heater_limits(payload)
        if "max_on_minutes" not in raw:
            raise _bad("A heater needs max_on_minutes.")
        payload["max_on_minutes"] = _whole(raw["max_on_minutes"], "max_on_minutes", 1, 1440)
    elif "max_on_minutes" in raw:
        raise _bad("max_on_minutes is only for a heater.")
    return payload


def _heater_limits(payload):
    unit = payload["unit"]
    if unit not in TEMPERATURES:
        return  # check_entities refuses it
    low, high = payload["on_below"], payload["off_above"]
    if high > HOTTEST[unit]:
        raise _bad("A heater must turn off at %d %s or below." % (HOTTEST[unit], unit))
    if low < COLDEST[unit]:
        raise _bad("A heater cannot be set to turn on below %d %s." % (COLDEST[unit], unit))
    if high - low < SMALLEST_GAP[unit]:
        raise _bad("For a heater, off_above must be at least %d %s higher than on_below."
                   % (SMALLEST_GAP[unit], unit))


# -- names --------------------------------------------------------------------
def _forms(word):
    forms = [word]
    if word.endswith("s"):
        forms.append(word[:-1])
    if word.endswith("es"):
        forms.append(word[:-2])
    return forms


def _words(text):
    """(all words and word forms, adjacent pairs run together) of an entity id or a name."""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c) and unicodedata.category(c) != "Cf"
                   and c not in "'\u2019")
    text = re.sub(r"(?<![A-Za-z])(?:[A-Za-z]\.){2,}", lambda m: m.group().replace(".", "") + " ", text)
    split = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    split = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", split)
    found, pairs = set(), set()
    for variant in (text, split):
        tokens = []
        for chunk in re.split(r"[^a-z0-9]+", variant.lower()):
            found.update(_forms(chunk) if chunk else ())
            tokens.extend(re.findall(r"[a-z]+|[0-9]+", chunk))
        for token in tokens:
            found.update(_forms(token))
        for first, second in zip(tokens, tokens[1:]):
            pairs.update(first + form for form in _forms(second))
    return found, pairs


def _unspaced(text):
    """"D i e s e l" or "D-i-e-s-e-l" run together.  Screened beside the name as written, never in place of it.

    First with one separator throughout, so that "B - L P G" gives "B - LPG", then with any."""
    return [re.sub(r"(?<![A-Za-z0-9])[A-Za-z](?:%s[A-Za-z](?![A-Za-z0-9])){2,}" % between,
                   lambda m: re.sub(r"[ _.-]+", "", m.group()), str(text)) for between in ("[ _]", "[ _.-]+")]


def _refused_word(text):
    words, pairs = _words(text)
    if pairs & (EXACT | PAIR_ONLY):
        return True
    if any(FUEL_HEAT.match(word) or any(fuel in word for fuel in FUEL_PARTS) for word in words | pairs):
        return True
    for word in words:
        if word in EXACT:
            return True
        if word.startswith(PREFIXES + MORE_PREFIXES) and not word.startswith(NOT_PREFIXED):
            return True
        if word.endswith(SUFFIXES + MORE_SUFFIXES):
            return True
        if word.endswith(("lock", "locks")) and word not in NOT_LOCK:
            return True
    # A switch named for the bilge is taken to be its pump unless it says it is a light.
    return "bilge" in words and not words & {"light", "lamp", "lt"}


def _spelled_fuel(text):
    runs = (re.sub(r"[ _.-]+", "", run).lower() for run in SPELLED.findall(str(text)))
    return any(fuel in run for run in runs for fuel in FUEL_WORDS)


def _sensitive(text):
    words, pairs = _words(text)
    if any(part in word for word in words | pairs for part in SENSITIVE_PARTS):
        return True
    if any(OIL_HEAT.search(word) or BED_HEAT.search(word) for word in words):
        return True
    return bool(words & (BEDS | {"oil"})) and heater_like(text)


def heater_like(text):
    words, _ = _words(text)
    # _words also yields cut plural forms ("theatr" from "theatres"), so exempt those with their word.
    exempt = {form for word in words & NOT_HEAT for form in _forms(word)}
    return any(part in word for word in words - exempt for part in HEATER_PARTS)


def _mixed_alphabets(text):
    """Latin letters beside look-alikes from another alphabet would slip past every word list."""
    scripts = {unicodedata.name(c, "").split(" ")[0] for c in unicodedata.normalize("NFKD", str(text))
               if c.isalpha()}
    return "LATIN" in scripts and bool(scripts & set(CONFUSABLE))


def _refuse_mixed(names):
    if any(_mixed_alphabets(name) for name in names):
        raise Refused("refused_target", "A name mixes letters from two alphabets, so it cannot be checked. "
                                        "Rename it in Home Assistant.")


def _elsewhere(text):
    words, pairs = _words(text)
    return any(part in word for word in words | pairs for part in ELSEWHERE)


# -- live entities ------------------------------------------------------------
def check_target(payload, target_state):
    """Refuse a target by what Home Assistant says about it, and by its names."""
    if not isinstance(target_state, dict):
        raise Refused("precondition", "The switch does not exist in Home Assistant.")
    attributes = target_state.get("attributes") or {}
    if attributes.get("assumed_state"):
        raise Refused("refused_target", "That switch cannot report its real state.")
    if "entity_id" in attributes:
        raise Refused("refused_target", "That switch is a group.")
    names = [payload["target_entity"].split(".", 1)[1], str(attributes.get("friendly_name") or "")]
    _refuse_mixed(names)
    spelled = any(_spelled_fuel(name) for name in names)
    names += [form for name in names for form in _unspaced(name)]
    if spelled or any(_refused_word(name) for name in names) or any(_sensitive(n) for n in names + [payload["name"]]):
        raise Refused("refused_target", "VesselStack never automates that kind of load.")
    if payload["target_kind"] != "heater" and any(heater_like(name) for name in names + [payload["name"]]):
        raise Refused("refused_target", "That looks like a heater. Propose it again with target_kind heater.")


def check_heater_switch(entity_id, state):
    """The same screening for a switch the owner wants to allow as a heater."""
    check_target({"target_entity": entity_id, "target_kind": "heater", "name": ""}, state)


def check_entities(payload, states):
    """Checks that need live state.  `states` maps entity id to the Home Assistant state object."""
    sensor = states.get(payload["sensor_entity"])
    if not isinstance(sensor, dict):
        raise Refused("precondition", "The sensor does not exist in Home Assistant.")
    check_target(payload, states.get(payload["target_entity"]))
    if parse_number(sensor.get("state")) is None:
        raise Refused("precondition", "The sensor has no numeric reading now.")
    attributes = sensor.get("attributes") or {}
    unit = clean(attributes.get("unit_of_measurement") or "", 16)
    if normalise_unit(unit) != payload["unit"]:
        raise _bad("The unit does not match. The sensor reports %s; give the temperatures in that unit."
                   % (re.sub(r"[^A-Za-z0-9°%/ .]", "", unit) or "no unit"))
    # The whole unit: "degrees Fahrenheit" is longer than what is compared above.
    temperature = temperature_like(clean(attributes.get("unit_of_measurement") or ""), _class_and_unit(attributes)[0],
                                   payload["sensor_entity"].split(".", 1)[1],
                                   str(attributes.get("friendly_name") or ""))
    if temperature and payload["unit"] not in TEMPERATURES:
        raise _bad("A temperature rule is heating control and needs a sensor in °F or °C.")
    if payload["target_kind"] == "heater":
        if payload["unit"] not in TEMPERATURES:
            raise _bad("A heater needs a temperature sensor in °F or °C.")
        names = [payload["sensor_entity"].split(".", 1)[1], str(attributes.get("friendly_name") or "")]
        _refuse_mixed(names)
        if any(_elsewhere(name) for name in names):
            raise Refused("refused_target", "That sensor does not look like it is in the same space as the "
                                            "heater. Use a sensor in the room the heater warms.")
    elif temperature:
        raise Refused("refused_target", "A rule on a temperature sensor controls heating, whatever the switch "
                                        "is called. Propose it again with target_kind heater.")


# -- automation ---------------------------------------------------------------
def permit_entity(automation_id):
    return PERMIT_PREFIX + automation_id[len("vesselstack_agent_"):]


def _switch(service, target):
    return {"action": "switch." + service, "target": {"entity_id": target}}


def _condition(template):
    return {"condition": "template", "value_template": template}


def _branch(template, sequence):
    return {"conditions": [_condition(template)], "sequence": sequence}


def _sensor_ok(sensor):
    return ("{%% set s = states['%s'] %%}{{ s is not none and s.state | is_number and "
            "(now() - s.last_reported).total_seconds() <= %d }}" % (sensor, STALE))


def _heater(p, automation_id):
    sensor, target = p["sensor_entity"], p["target_entity"]
    permit = permit_entity(automation_id)
    rest = max(MIN_REST_MINUTES, p["for_minutes"]) * 60
    variables = {
        "permit_ok": "{%% set v = states('%s') %%}{{ v | is_number and now().timestamp() < v | float and "
                     "v | float <= now().timestamp() + %d }}" % (permit, PERMIT_WINDOW),
        "sensor_ok": _sensor_ok(sensor),
        "too_warm": "{{ states('%s') | is_number and states('%s') | float > %s }}" % (sensor, sensor, p["off_above"]),
        "cold_long": "{%% set c = state_attr('%s', 'cold_since') %%}{{ c is number and c > 0 and "
                     "now().timestamp() - c >= %d }}" % (permit, p["for_minutes"] * 60),
        "rested": "{%% set t = states['%s'] %%}{{ t is not none and t.state == 'off' and "
                  "(now() - t.last_changed).total_seconds() >= %d }}" % (target, rest),
    }
    return {
        "id": automation_id,
        "alias": "VesselStack: " + p["name"],
        "description": "Written by VesselStack. Do not edit. It needs the VesselStack write service to run.",
        "mode": "parallel", "max": 4, "max_exceeded": "silent",
        "triggers": [{"trigger": "time_pattern", "minutes": "/1"},
                     {"trigger": "homeassistant", "event": "start"},
                     {"trigger": "state", "entity_id": [sensor, target, permit]}],
        "conditions": [],
        "actions": [{"variables": variables}, {"choose": [
            _branch("{{ is_state('%s', 'on') and not permit_ok }}" % target, [_switch("turn_off", target)]),
            _branch("{{ is_state('%s', 'on') and (not sensor_ok or too_warm) }}" % target,
                    [_switch("turn_off", target)]),
            _branch("{{ permit_ok and this.state == 'on' and sensor_ok and states('%s') | float(999) < %s "
                    "and cold_long and rested }}" % (sensor, p["on_below"]), [_switch("turn_on", target)]),
        ]}],
    }


def _other(p, automation_id):
    sensor, target = p["sensor_entity"], p["target_entity"]
    lost = ("{{ not sensor_ok and (trigger.id | default('') in ['start','lost'] or (states['%s'] is not none "
            "and (now() - states['%s'].last_changed).total_seconds() >= %d) or (states['%s'] is not none and "
            "(now() - states['%s'].last_reported).total_seconds() > %d)) }}"
            % (sensor, sensor, LOST_SECONDS, sensor, sensor, STALE))
    choose = []
    if p["when_sensor_unavailable"] == "turn_off":
        choose.append(_branch(lost, [_switch("turn_off", target)]))
    elif p["when_sensor_unavailable"] == "notify":
        # Home Assistant renders action data as a template, so the message holds no proposal text.
        choose.append(_branch(lost, [{"action": "persistent_notification.create", "data": {
            "notification_id": automation_id, "title": "VesselStack",
            "message": "The sensor %s is not reporting." % sensor}}]))
    choose.append(_branch("{{ sensor_ok and states('%s') | float > %s and is_state('%s','on') }}"
                          % (sensor, p["off_above"], target), [_switch("turn_off", target)]))
    choose.append(_branch("{{ sensor_ok and states('%s') | float(999) < %s and is_state('%s','off') and "
                          "trigger.id | default('') == 'cold' }}" % (sensor, p["on_below"], target),
                          [_switch("turn_on", target)]))
    return {
        "id": automation_id,
        "alias": "VesselStack: " + p["name"],
        "description": "Written by VesselStack.",
        "mode": "single", "max_exceeded": "silent",
        "triggers": [
            {"trigger": "numeric_state", "entity_id": sensor, "below": p["on_below"],
             "for": {"seconds": p["for_minutes"] * 60}, "id": "cold"},
            {"trigger": "numeric_state", "entity_id": sensor, "above": p["off_above"], "id": "warm"},
            {"trigger": "homeassistant", "event": "start", "id": "start"},
            {"trigger": "state", "entity_id": sensor, "to": ["unavailable", "unknown"],
             "for": {"minutes": 5}, "id": "lost"},
            {"trigger": "time_pattern", "minutes": "/1", "id": "tick"},
        ],
        "conditions": [],
        "actions": [{"variables": {"sensor_ok": _sensor_ok(sensor)}}, {"choose": choose}],
    }


def automation(payload, automation_id):
    """The Home Assistant automation config.  The payload is validated again here."""
    payload = validate_payload(payload)
    _match(AUTOMATION_ID, automation_id, "automation_id")
    build = _heater if payload["target_kind"] == "heater" else _other
    return build(payload, automation_id)
