"""Pure owner-facing status normalization; never turn absent measurements into zero."""
import datetime as dt
import math
import re
import data_age
try:
    import profile_runtime
except ImportError:  # direct module loading in older tests
    profile_runtime = None

FRESH_SECONDS = data_age.FRESH_SECONDS
NO_CHECKS = 'Nothing is being checked yet'
# Signal K notification states that need the owner; most urgent first.
ALARM_STATES = ('emergency', 'alarm', 'warn')
NOTICE_STATE = 'alert'  # Signal K's mildest attention state: worth a look, not a fault
MISSING_REASON = 'This reading is missing or old. Check the sensor.'
AHEAD_REASON = "These readings are dated ahead of the boat computer's clock, so their age is unknown."
# Attention order: a boat fault, then data that cannot be trusted, then maintenance.
SEVERITY_ORDER = {'warning': 0, 'unknown': 1, 'notice': 2}
SETUP_GUIDANCE = ('No status checks are set up, so Boat Chat cannot tell you whether anything needs attention. '
                  'Open Boat data in the Control Panel to get started.')
SOURCES = [
    ('Boat health', 'sensor.boat_health_summary', '/lovelace/health'),
    ('Boat watch', 'sensor.boat_watch_summary', '/lovelace/anchor'),
    ('Engine alarms', 'sensor.engine_alarm_status', '/lovelace/engines'),
    ('Weather risk', 'sensor.weather_risk_level', '/lovelace/environment'),
]

def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and not isinstance(value, bool) else None
    except (ValueError, TypeError):
        return None


def classify(label, value):
    text = str(value or '').strip().lower()
    if text in {'', 'unknown', 'unavailable', 'none'}:
        return 'unknown'
    normal = {'Boat health': {'ok'}, 'Engine alarms': {'all clear', 'normal', 'engine off', 'engines off'},
              'Weather risk': {'normal', 'low'}, 'Boat watch': {'clear'}}
    if text in normal.get(label, {'ok', 'healthy'}):
        return 'ok'
    if label == 'Boat watch' and re.fullmatch(r'(dock|away|anchor): clear(?:, (?:dock|drift) [\d.]+ ft)?', text):
        return 'ok'
    return 'warning'


def active_alarms(telemetry):
    """(state, text) for each alert, warn, alarm or emergency notification; None when they could not be read."""
    notifications = telemetry.get('active_notifications')
    if (not isinstance(notifications, dict) or telemetry.get('signalk_error')
            or telemetry.get('available_path_count') == 0):
        return None
    found = []
    for path, value in notifications.items():
        item = value if isinstance(value, dict) else {'state': value}
        state = str(item.get('state')).strip().lower()
        if state in ALARM_STATES or state == NOTICE_STATE:
            text = ' '.join(str(item.get('message') or '').split())
            found.append((state, (text or path.removeprefix('notifications.'))[:120]))
    return sorted(found, key=lambda alarm: (*ALARM_STATES, NOTICE_STATE).index(alarm[0]))


def reported_equipment(telemetry, ha, profile, bilge_entity):
    """Record only the kind and path of each sender that has supplied a reading."""
    values = {**(telemetry.get('stale_values') or {}), **(telemetry.get('values') or {})}
    seen = {}
    for kind, items, suffixes in (
        ('battery', 'battery_banks', ('capacity.stateOfCharge', 'voltage', 'current', 'power')),
        ('engines', 'engines', ('revolutions',)),
        ('fuel', 'fuel_tanks', ('currentLevel',)),
    ):
        for item in profile.get(items, []):
            for suffix in suffixes:
                path = f"{item['path']}.{suffix}"
                if number(values.get(path)) is not None:
                    seen[f'{kind}:{path}'] = True
    for path, value in values.items():
        if re.fullmatch(r'tanks\.(?!fuel\.)[^.]+\.[^.]+\.currentLevel', path) and number(value) is not None:
            seen[f'tank:{path}'] = True
    if (ha.get('binary_sensor.shore_power_connected') or {}).get('state') in ('on', 'off'):
        seen['shore_power'] = True
    if bilge_entity and (ha.get(bilge_entity) or {}).get('state') in ('on', 'off'):
        seen[f'bilge:{bilge_entity}'] = True
    return seen


def normalize(cached, profile=None):
    cache = cached.get('cache') or {}
    cached_age = number(cache.get('age_seconds'))
    # A snapshot dated ahead of this clock has no age anyone can vouch for.
    clock_behind = bool(cache.get('future_timestamp'))
    age = None if clock_behind else cached_age
    fresh = age is not None and age <= FRESH_SECONDS
    ha = cached.get('ha_states') or {}
    ha_known = 'ha_states' in cached or cached_age is not None
    ha_disabled = (cached.get('source_availability') or {}).get('home_assistant_configured') is False
    ha_configured = (cached.get('source_availability') or {}).get('home_assistant_configured') is True
    def entity_kind(key):
        item = ha.get(key)
        if not isinstance(item, dict):
            return 'unknown' if not ha_known else 'neutral'
        if 'state' in item:
            if str(item['state']).strip().lower() in {'not configured', 'not set up'}:
                return 'neutral'
            return 'configured'
        if ha_disabled:
            return 'neutral'
        error = str(item.get('error', ''))
        if re.search(r'(?:HTTP Error )?404\b', error, re.IGNORECASE):
            return 'neutral'
        return 'unknown'
    state = lambda key: str((ha.get(key) or {}).get('state', 'Unavailable'))
    values = (cached.get('current_telemetry') or {}).get('values') or {}
    alerts = []
    for label, entity, path in SOURCES:
        kind = entity_kind(entity)
        configured = kind == 'configured'
        value = state(entity) if configured else 'Not set up' if kind == 'neutral' else 'Unavailable'
        severity = classify(label, value) if fresh else 'unknown'
        reason = value if fresh else AHEAD_REASON if clock_behind else 'These readings are old or unavailable.'
        if kind == 'neutral':
            severity = 'neutral'
            reason = 'Not set up'
        alerts.append(dict(label=label, value=value, severity=severity, reason=reason,
                           source='Home Assistant', path=path))
    # A missing optional entity (404) is different from a source that never answered.
    answered = any(isinstance(item, dict) and ('state' in item or re.search(r'\b404\b', str(item.get('error', ''))))
                   for item in ha.values())
    if ha_configured and not answered:
        alerts[0].update(value='Home Assistant is not answering', severity='unknown', reason='Home Assistant is not answering')
    elif state('binary_sensor.boat_ok') == 'off' and alerts[0]['severity'] != 'warning':
        alerts[0].update(value='Not OK', severity='warning', reason='The boat OK check is off. Review your boat’s status.')
    elif (entity_kind('binary_sensor.boat_ok') != 'neutral' and state('binary_sensor.boat_ok') not in {'on', 'off'}
          and alerts[0]['severity'] in {'ok', 'neutral'}):
        alerts[0].update(value='Unavailable', severity='unknown', reason='Boat OK indicator is unavailable')
    cards = []
    def card(key, label, value, tone, prompt):
        if value == 'Not set up':
            tone, prompt = 'neutral', 'What readings are available?'
        elif not fresh:
            tone = 'unknown'
        cards.append(dict(id=key, label=label, value=value, tone=tone, prompt=prompt))
    status_history_seen = cached.get('status_history_seen') or {}
    seen_paths = {key.partition(':')[2] for key, seen in status_history_seen.items() if seen and ':' in key}
    def seen_before(prefix):
        return any(path.startswith(prefix + '.') for path in seen_paths)
    timestamps = (cached.get('current_telemetry') or {}).get('timestamps') or {}
    now = dt.datetime.now(dt.timezone.utc)
    def measured(key):
        value = number(values.get(key))
        if value is None or value < 0:
            return None
        # Signal K can retain a sender's final value after it stops updating.
        if key in seen_paths and data_age.classify(timestamps.get(key), now).state == 'stale':
            return None
        # An over-full reading (tank or battery above 100%) is kept: display() shows
        # 100% and the raw sensor value instead of hiding it as Unavailable.
        return value
    def display(value, unit, precision='g'):
        if value is None:
            return 'Unavailable'
        if unit == '%' and value > 100:
            return f'100 % (sensor reads {value:{precision}} %)'
        return f'{value:{precision}} {unit}'
    card('health', 'Boat', alerts[0]['value'], alerts[0]['severity'], 'Is the boat OK?')
    watch = state('input_select.boat_watch_mode')
    underway = state('input_boolean.underway_mode')
    runtime = profile_runtime.current() if profile is None and profile_runtime else {"profile": profile or {}, "diagnostic": None}
    equipment = runtime.get("profile", profile or {})
    engines = equipment.get("engines", [])
    banks = equipment.get("battery_banks", [])
    tanks = equipment.get("fuel_tanks", [])
    if runtime.get('legacy') and 'current_telemetry' in cached and not (cached.get('current_telemetry') or {}).get('signalk_error'):
        # The compatibility profile is not proof this boat has the default equipment.
        def present(items):
            return [item for item in items if any(path.startswith(item['path'] + '.') for path in values)
                    or seen_before(item['path'])]
        engines, banks, tanks = present(engines), present(banks), present(tanks)
    # The legacy profile has a single default bank. A missing history store
    # cannot establish either that it was installed or that it never reported.
    missing_legacy_bank = bool(runtime.get('legacy') and not banks and equipment.get('battery_banks'))
    history_seen = cached.get('power_history_seen')
    mode = 'Underway' if underway == 'on' else f'{watch} watch' if watch.lower() in {'dock','away','anchor'} else 'Unavailable'
    if entity_kind('input_select.boat_watch_mode') == 'neutral' and underway != 'on':
        mode = 'Not set up'
    card('mode', 'Watch mode', mode, 'normal' if mode != 'Unavailable' else 'unknown',
         'Give me a current boat status briefing')
    charging = state('binary_sensor.shore_power_connected')
    charging_missing = entity_kind('binary_sensor.shore_power_connected') == 'neutral' and not status_history_seen.get('shore_power')
    charging_value = {'on':'Charging detected','off':'No charging detected'}.get(charging, 'Unavailable')
    if charging_missing:
        charging_value = 'Not set up'
    elif charging not in {'on', 'off'} and status_history_seen.get('shore_power'):
        charging_value = 'Not reporting'
    card('shore', 'Charging', charging_value,
         'normal' if charging in {'on','off'} else 'unknown',
         'What is the current shore power status?')
    primary = next((b for b in banks if b.get('id') == equipment.get('primary_battery_bank')), None)
    battery_prefix = primary.get('path') if primary else None
    soc = measured(f'{battery_prefix}.capacity.stateOfCharge') if battery_prefix else None
    stale_values = (cached.get('current_telemetry') or {}).get('stale_values') or {}
    def path_state(path):
        """'fresh' by the path's own time, 'never' when no sender has ever supplied it, otherwise 'old'.

        A sender supplying something unusable (not a number, below zero) is 'old', not 'never'."""
        value = number(values.get(path))
        stamp = data_age.parse_timestamp(timestamps.get(path))
        if (value is not None and value >= 0 and stamp is not None
                and -data_age.FUTURE_TOLERANCE_SECONDS <= (now - stamp).total_seconds() <= FRESH_SECONDS):
            return 'fresh'
        if path not in seen_paths and values.get(path) is None and stale_values.get(path) is None:
            return 'never'
        return 'old'
    # Missing or old: seen before and not current now, or never seen on a bank with nothing current.
    battery_gaps, battery_paths = set(), []
    for bank in banks:
        states = {path: path_state(path) for path in (f"{bank['path']}.capacity.stateOfCharge", f"{bank['path']}.voltage")}
        has_fresh = 'fresh' in states.values()
        for path, state_name in states.items():
            if state_name == 'never' and has_fresh:
                continue
            battery_paths.append(path)
            if state_name != 'fresh':
                battery_gaps.add(path)
    charge_path = f'{battery_prefix}.capacity.stateOfCharge' if battery_prefix else None
    battery_low = fresh and soc is not None and soc < 20 and path_state(charge_path) == 'fresh'
    bank_values = []
    for bank in banks:
        prefix = bank['path']
        bank_soc = measured(f'{prefix}.capacity.stateOfCharge')
        bank_voltage = measured(f'{prefix}.voltage')
        label = bank.get('label', bank.get('id', 'Battery'))
        charge = 'Not reporting' if bank_soc is None and f'{prefix}.capacity.stateOfCharge' in seen_paths else display(bank_soc, '%')
        voltage = 'Not reporting' if bank_voltage is None and f'{prefix}.voltage' in seen_paths else display(bank_voltage, 'V', '.2f')
        if battery_low:  # the warning stands, so the text has to say what else is missing
            if f'{prefix}.capacity.stateOfCharge' in battery_gaps:
                charge = 'Not reporting'
            if f'{prefix}.voltage' in battery_gaps:
                voltage = 'Not reporting'
        both_gone = (bank_soc is None and bank_voltage is None and seen_before(prefix)) or (charge == voltage == 'Not reporting')
        bank_values.append(f"{label} Not reporting" if both_gone
                           else f"{label} {charge} · {voltage}")
    battery_value = '\n'.join(bank_values) if bank_values else 'Not set up'
    if battery_low:
        battery_tone = 'warning'
    elif battery_gaps:
        battery_tone = 'unknown'
    elif banks and (not primary or path_state(charge_path) == 'never'):
        battery_tone = 'neutral'  # no primary bank or charge sensor, and no rule judges a voltage
    else:
        battery_tone = 'normal'
    if missing_legacy_bank and history_seen is not False:
        battery_value = 'Not reporting'
        battery_tone = 'unknown' if history_seen else 'neutral'
    elif banks and all(measured(f"{b['path']}.capacity.stateOfCharge") is None and measured(f"{b['path']}.voltage") is None for b in banks) and any(seen_before(b['path']) for b in banks):
        battery_value, battery_tone = 'Not reporting', 'unknown'
    card('battery','Battery',battery_value, battery_tone, 'Tell me about the battery right now')
    if missing_legacy_bank and history_seen is None:
        cards[-1]['note'] = 'Finish your boat profile so Boat Chat knows which battery to check.'
        cards[-1]['tone'] = 'neutral'
        cards[-1]['prompt'] = 'How is the boat profile configured?'
    engine_values = [(e, measured(f"{e['path']}.revolutions")) for e in engines]
    def engine_reading(value, path):
        if value is None and path in seen_paths:
            return 'Not reporting'
        if value is None:
            return 'Unavailable'
        # current_telemetry_snapshot normalizes Signal K Hz to RPM upstream.
        reading = f'{value:,.0f} rpm'
        return reading + ' · stopped' if value == 0 else reading
    engine_text = ' / '.join(engine_reading(v, f"{e['path']}.revolutions") for e, v in engine_values) if engine_values else 'Not set up'
    engine_tone = 'unknown' if engine_values and any(v is None for _e, v in engine_values) else 'normal'
    if engines and all(v is None for _e, v in engine_values) and all(seen_before(e['path']) for e in engines):
        engine_text, engine_tone = 'Not reporting', 'unknown'
    engine_names = [str(e.get('label', e.get('id', 'Engine'))) for e in engines]
    engine_label = 'Engine RPM'
    if len(engines) == 1:
        engine_label = 'Main engine'
    elif engines:
        engine_label += ' (' + ', '.join(engine_names) + ')'
    if len(engines) == 1:
        name = engine_names[0]
        if not name.lower().endswith('engine'):
            name += ' engine'
        engine_prompt = f"What is the current RPM for the {name}?"
    elif engines:
        engine_prompt = f"Compare the current RPM for the {', '.join(engine_names)} engines."
    else:
        engine_prompt = 'What readings are available?'
    card('engines', engine_label, engine_text,
         engine_tone,
         engine_prompt)
    engines_off = underway != 'on' and bool(engine_values) and all(v in (None, 0) for _e, v in engine_values) and (
        all(v == 0 for _e, v in engine_values) or watch.lower() == 'dock'
    )
    fuel = [measured(f"{t['path']}.currentLevel") for t in tanks]
    fuel_label = 'Fuel tanks' if not tanks else 'Fuel'
    if len(tanks) > 1:
        fuel_label = 'Fuel tanks (' + ', '.join(str(t.get('label', t.get('id', 'Tank'))) for t in tanks) + ')'
    fuel_value = ' / '.join('Not reporting' if value is None and f"{tank['path']}.currentLevel" in seen_paths else display(value,'%')
                            for tank, value in zip(tanks, fuel)) if fuel else 'Not set up'
    fuel_tone = 'unknown' if fuel and None in fuel else 'normal'
    if tanks and all(value is None for value in fuel) and all(seen_before(t['path']) for t in tanks):
        fuel_value, fuel_tone = 'Not reporting', 'unknown'
    card('fuel',fuel_label, fuel_value,
         fuel_tone,
         'How much fuel is left?')
    measurements = {
        'battery': battery_paths,
        'engines': [f"{e['path']}.revolutions" for e in engines],
        'fuel': [f"{t['path']}.currentLevel" for t in tanks],
    }
    for c in cards:
        paths = measurements.get(c['id'], [])
        ages = []
        for path in paths:
            stamp = data_age.parse_timestamp(timestamps.get(path))
            ages.append((now - stamp).total_seconds() if stamp else None)
        if paths:
            c['source_age_seconds'] = max(ages) if all(x is not None for x in ages) else None
            # The battery tone was settled above, path by path.
            if c['id'] != 'battery' and any(x is None or x > FRESH_SECONDS or x < -data_age.FUTURE_TOLERANCE_SECONDS for x in ages):
                c['tone'] = 'unknown'
                if c['id'] == 'engines' and engines_off:
                    c['value'] = 'Not reporting' if all(v is None for _, v in engine_values) else 'Last reading: ' + c['value']
    # Signal K notifications and the bilge check are listed only when they are not clear,
    # so "nothing active" never counts as a reporting check.
    faults = []
    def fault(label, value, severity, reason, source, prompt):
        faults.append(dict(label=label, value=value, severity=severity, reason=reason,
                           source=source, path='', prompt=prompt))
    last_seen = '' if fresh else ' This was so at the last update, which is not current.'
    alarms = active_alarms(cached.get('current_telemetry') or {})
    if alarms is None:
        fault('Signal K alarms', 'Unavailable', 'unknown', 'Signal K notifications could not be read.',
              'Signal K', 'Show active warnings')
    else:
        for label, severity, found in (
                ('Signal K alarm', 'warning', [alarm for alarm in alarms if alarm[0] != NOTICE_STATE]),
                ('Signal K notice', 'notice', [alarm for alarm in alarms if alarm[0] == NOTICE_STATE])):
            if not found:
                continue
            more = f' and {len(found) - 1} more' if len(found) > 1 else ''
            texts = [f'{state_name.capitalize()}: {text}' for state_name, text in found]
            fault(label, f'{len(found)} active', severity, f'{texts[0]}{more}.{last_seen}', 'Signal K', 'Show active warnings')
            faults[-1]['alarms'] = texts  # browser alerts compare them one by one
    bilge_entity = cached.get('bilge_entity')
    if bilge_entity:
        item = ha.get(str(bilge_entity))
        bilge = str(item.get('state', '')).lower() if isinstance(item, dict) else ''
        if bilge == 'on':
            fault('Bilge', 'On', 'warning', f'The bilge check is on.{last_seen}', 'Home Assistant',
                  'Did the bilge pump run?')
        elif bilge != 'off':
            fault('Bilge', 'Not reporting', 'unknown', 'The configured bilge check is not reporting.',
                  'Home Assistant', 'Did the bilge pump run?')
    alerts.extend(faults)
    if any(item['severity'] == 'warning' for item in faults):
        cards[0].update(value='Needs attention', tone='warning')
    attention = [a for a in alerts if a['severity'] not in {'ok', 'neutral'}]
    gap_reason = AHEAD_REASON if clock_behind else MISSING_REASON
    if runtime.get('diagnostic'):
        attention.append(dict(label='Boat profile', value='Unavailable', severity='unknown', reason=runtime['diagnostic'], prompt='How is the boat profile configured?'))
    for c in cards[1:]:
        if c['id'] == 'engines' and engines_off:
            if not any(v is None and f"{e['path']}.revolutions" in seen_paths for e, v in engine_values):
                continue
        if c['tone'] == 'unknown':
            attention.append(dict(label=c['label'], value=c['value'], severity='unknown', reason=gap_reason, prompt=c['prompt']))
        elif c['tone'] == 'warning':
            reason = 'Battery charge is below 20 %' if c['id'] == 'battery' else 'Review this boat status'
            attention.append(dict(label=c['label'], value=c['value'], severity='warning', reason=reason, prompt=c['prompt']))
    for key, seen in status_history_seen.items():
        if not key.startswith('tank:') or not seen:
            continue
        path = key[5:]
        if measured(path) is None:
            kind, instance = path.split('.')[1:3]
            label = {'freshWater': 'Fresh water tank', 'blackWater': 'Black water tank',
                     'wasteWater': 'Waste water tank'}.get(kind, 'Tank')
            if re.fullmatch(r'[0-9]{1,3}', instance):
                label += f' {int(instance) + 1}'
            attention.append(dict(label=label, value='Not reporting', severity='unknown',
                                  reason=gap_reason, prompt='What tank readings are available?'))
    # Decided before maintenance is added: an overdue job does not mean the boat is being checked.
    no_checks = (not attention and all(a['severity'] == 'neutral' for a in alerts)
                 and all(c['tone'] == 'neutral' for c in cards))
    maintenance = cached.get('maintenance') or {}
    overdue = int(maintenance.get('overdue') or 0)
    if maintenance.get('available') is False:
        attention.append(dict(label='Maintenance', value='Unavailable', severity='unknown',
                              reason='The maintenance list could not be read.'))
    elif overdue:
        text = '1 job is overdue' if overdue == 1 else f'{overdue} jobs are overdue'
        # No prompt: the chat context does not hold the job list.
        attention.append(dict(label='Maintenance', value=text, severity='notice', reason=text))
    attention.sort(key=lambda item: SEVERITY_ORDER.get(item['severity'], 1))
    warnings = sum(a['severity']=='warning' for a in attention)
    unknown = sum(a['severity']=='unknown' for a in attention)
    notices = sum(a['severity']=='notice' for a in attention)
    # Checks that are actually reporting current data. The Boat card stands for the first alert,
    # which is counted here; watch mode is a setting the owner chooses, not a check.
    reporting_count = 0 if not fresh else (
        sum(a['severity'] in {'ok', 'warning'} for a in alerts)
        + sum(c['tone'] in {'ok', 'normal', 'warning'} for c in cards if c['id'] not in {'health', 'mode'}))
    all_clear = reporting_count > 0 and not attention
    condition = ('Needs attention' if warnings else 'Status incomplete' if unknown
                 else NO_CHECKS if no_checks else 'Needs attention' if notices
                 else 'No reported issues' if all_clear else 'Status incomplete')
    result = dict(cards=cards, alerts=alerts, attention=attention, warning_count=warnings, unavailable_count=unknown,
                notice_count=notices, reporting_count=reporting_count, all_clear=all_clear,
                condition=condition,
                watch_summary=alerts[1]['value'], age_seconds=age, observed_at=cache.get('updated_at'),
                freshness='current' if fresh else 'outdated' if age is not None else 'unavailable',
                source='Cached boat observations', system_status=state('sensor.audit_health_summary'))
    if no_checks:
        result['setup_guidance'] = SETUP_GUIDANCE
    return result
