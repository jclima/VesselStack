#!/usr/bin/env python3
"""Safety review rules for heater automations: kinds, limits, names, the card and lost heaters.

All data is fictional.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_admin
import aw_card
import aw_guard
import aw_service
import aw_store
import aw_template
import test_agent_write_guard as guard_tests
from agent_write_rig import Case, HEATER, SENSOR

SECOND = "switch.aft_heater"


def check(kind="heater", target="switch.cabin_heater", friendly="Cabin heater", sensor="sensor.cabin_temperature",
          sensor_name="Cabin temperature", unit="°F", device_class="temperature", low=40, high=45,
          name="Cabin comfort"):
    payload = {"name": name, "sensor_entity": sensor, "target_entity": target, "on_below": low,
               "off_above": high, "unit": unit, "target_kind": kind,
               "when_sensor_unavailable": "turn_off" if kind == "heater" else "leave"}
    if kind == "heater":
        payload["max_on_minutes"] = 60
    payload = aw_template.validate_payload(payload)
    attributes = {"unit_of_measurement": unit, "friendly_name": sensor_name}
    if device_class:
        attributes["device_class"] = device_class
    states = {sensor: {"entity_id": sensor, "state": "42", "attributes": attributes},
              target: {"entity_id": target, "state": "off", "attributes": {"friendly_name": friendly}}}
    aw_template.check_entities(payload, states)
    return payload, states


class KindAndLimitTests(unittest.TestCase):
    def refused(self, contains="", **kwargs):
        with self.assertRaises(aw_template.Refused) as caught:
            check(**kwargs)
        self.assertIn(contains, str(caught.exception))

    def test_temperature_sensor_is_always_a_heater(self):
        for unit, device_class in (("°F", ""), ("°C", ""), ("℃", ""), ("C", "")):
            self.refused("target_kind heater", kind="other", target="switch.plug_1", friendly="Smart plug",
                         unit=unit, device_class=device_class, low=10 if "C" in unit or unit == "℃" else 40,
                         high=20 if "C" in unit or unit == "℃" else 45, name="Plug")
        self.refused("°F or °C", kind="other", target="switch.plug_1", friendly="Smart plug", unit="K",
                     low=280, high=285, name="Plug", device_class="")
        self.refused("°F or °C", kind="other", target="switch.plug_1", friendly="Smart plug",
                     unit="deg", name="Plug")  # device_class alone
        check(kind="other", target="switch.plug_1", friendly="Smart plug", unit="%", device_class="humidity",
              sensor="sensor.cabin_humidity", sensor_name="Cabin humidity", name="Plug")

    def test_heater_thresholds(self):
        check(low=32, high=86)
        check(low=0, high=30, unit="°C")
        for low, high, unit in ((40, 87, "°F"), (10, 31, "°C"), (31, 45, "°F"), (-1, 10, "°C"),
                                (44, 45, "°F"), (10, 10.5, "°C"), (200, 300, "°F")):
            self.refused(low=low, high=high, unit=unit)

    def test_heater_sensor_must_not_name_another_space(self):
        for sensor, name in (("sensor.fridge_temperature", "Fridge"), ("sensor.t1", "Freezer"),
                             ("sensor.t1", "Outdoor air"), ("sensor.outside_temperature", "Air"),
                             ("sensor.t1", "Engine room"), ("sensor.coolant", "Loop"), ("sensor.t1", "Exhaust"),
                             ("sensor.t1", "Seawater"), ("sensor.battery_temperature", "Bank"),
                             ("sensor.t1", "Refrigerator")):
            self.refused("same space", sensor=sensor, sensor_name=name)

    def test_wider_refused_names(self):
        for name in ("Main breaker", "DC breakers", "Hydraulic pack", "Gas valve", "Seacock", "Galley kettle",
                     "Oven", "Stove", "Hot plate", "Iron", "Dryer", "Hairdryer", "Bomba de achique",
                     "Pompe de cale", "Lenzpumpe", "Pompa", "Sentina", "Porão", "Moteur", "Motore", "Carburant",
                     "Combustible", "Kraftstoff", "Combustível", "Gazole", "Benzina", "Gaz", "Luces de navegación",
                     "Luz de navegação", "Luci di navigazione", "Positionslicht", "Feu de mouillage"):
            for kind in ("heater", "other"):
                self.refused("never automates", kind=kind, target="switch.a1", friendly=name, name="Cabin",
                             unit="°F" if kind == "heater" else "%", device_class="")

    def test_foreign_heater_words_must_be_heaters(self):
        for name in ("Calefactor", "Calefacción", "Radiateur", "Chauffage", "Heizung", "Heizlüfter",
                     "Aquecedor", "Riscaldamento", "Stufa", "Estufa", "Termosifone"):
            self.refused("heater", kind="other", target="switch.a1", friendly=name, unit="%", device_class="",
                         name="Cabin")
            check(target="switch.a1", friendly=name)

    def test_names_mixing_alphabets_are_refused(self):
        for name in ("H\u0435ater", "He\u0430t", "Pum\u03c1"):
            self.refused("alphabet", target="switch.a1", friendly=name)
        check(target="switch.a1", friendly="Cabin heater")


class CardTests(unittest.TestCase):
    def card(self, origin=None, **kwargs):
        payload, states = check(**kwargs)
        return aw_card.build(payload, states, 0, origin or {})["fixed"]["lines"]

    def test_heater_lines(self):
        lines = self.card()
        for line in ("At most 60 minutes at a time. After 5 minutes off, the count starts again.",
                     "If you switch it off by hand it can come back on after 7 minutes. To keep it off, remove "
                     "this automation or use the breaker.",
                     "Is this sensor in the same space as the heater?",
                     "Other automations that use this switch: None found by name.",
                     "Automations that use a device, area, label, scene or script are not checked."):
            self.assertIn(line, lines)
        self.assertEqual(aw_guard.CLOSE, aw_template.RUN_RESET_MINUTES * 60)

    def test_hand_off_minutes_follow_the_wait(self):
        payload, states = check()
        payload["for_minutes"] = 20
        lines = aw_card.build(payload, states, 0, {})["fixed"]["lines"]
        self.assertIn("can come back on after 20 minutes", " ".join(lines))

    def test_unstated_fields_are_in_the_hashed_part(self):
        lines = self.card({"unstated": ["off_above", "max_on_minutes", "evil<script>"]})
        self.assertIn("Boat Chat reports that you did not give: the turn-off value, the longest run. Check it "
                      "before you approve.", lines)
        self.assertNotIn("evil", " ".join(lines))
        self.assertNotIn("did not give", " ".join(self.card()))


class ServiceRuleTests(Case):
    def test_origin_keeps_only_known_field_names(self):
        r = self.rig(sensor="42")
        row = r.service.submit("threshold_switch", rig.heater_payload(),
                               {"label": "x", "unstated": ["off_above", "nonsense", 7]}, 1000)
        self.assertIn("did not give: the turn-off value.", " ".join(row["card"]["fixed"]["lines"]))
        self.assertEqual(r.row(row["id"])["origin"]["unstated"], ["off_above"])

    def test_origin_can_only_add_a_warning(self):
        r = self.rig(sensor="42")

        def submit(unstated):
            return r.service.submit("threshold_switch", rig.heater_payload(), {"unstated": unstated}, 1000)

        first = submit(["off_above"])
        again = submit([])
        self.assertEqual((again["id"], again["card_sha256"]), (first["id"], first["card_sha256"]))
        more = submit(["on_below"])
        self.assertEqual(more["id"], first["id"])
        self.assertNotEqual(more["card_sha256"], first["card_sha256"])
        self.assertIn("the turn-on value, the turn-off value", " ".join(more["card"]["fixed"]["lines"]))

    def test_stored_other_row_on_a_temperature_sensor_is_removed_and_switched_off(self):
        r = self.rig(sensor="42")
        payload = rig.other_payload(sensor_entity=SENSOR, unit="°F")
        check_entities, aw_template.check_entities = aw_template.check_entities, lambda *a: None
        try:
            ident = r.apply(payload)  # as stored before the rule existed
        finally:
            aw_template.check_entities = check_entities
        r.on(rig.LOAD)
        r.service.reconcile()
        r.service.reconcile()
        row = r.row(ident)
        self.assertEqual((row["status"], row["result"], r.ha.state(rig.LOAD)), ("undone", "needs_heater", "off"))
        self.assertIsNone(r.client.get_config(row["automation_id"]))


class LostTests(Case):
    TEXT = "VesselStack cannot see this heater. It was last on. Check it now."

    def running(self, **kwargs):
        r = self.rig(sensor="42", **kwargs)
        ident = r.apply()
        r.guard.tick()
        r.on()
        r.run(60)
        return r, ident

    def lose(self, r, how):
        if how == "unavailable":
            r.ha.set_state(HEATER, "unavailable")
        elif how == "gone":
            r.ha.remove_state(HEATER)
        else:  # /api/states hangs or fails, and so does the single reading
            def broken(timeout=None):
                raise aw_service.aw_ha.HAError()
            r.client.get_states = broken
            r.client.get_state = lambda *args, **kwargs: broken()

    def lost_messages(self, r):
        return [m for m in r.ha.notifications if self.TEXT in json.dumps(m)]

    def test_lost_after_three_minutes(self):
        for how in ("unavailable", "gone", "states"):
            r, ident = self.running()
            self.lose(r, how)
            r.run(150)
            self.assertNotEqual(r.row(ident)["guard_note"], "lost", how)
            r.run(90)
            self.assertEqual(r.row(ident)["guard_note"], "lost", how)
            before = len(r.turn_offs())
            r.run(300)
            self.assertGreaterEqual(len(r.turn_offs()) - before, 9, how)
            self.assertEqual(len(self.lost_messages(r)), 1, how)

    def test_lost_is_durable_and_clears_on_a_reading(self):
        r, ident = self.running()
        self.lose(r, "unavailable")
        r.run(300)
        r.boot()
        r.guard.tick()
        self.assertEqual(r.row(ident)["guard_note"], "lost")
        r.run(600)
        self.assertEqual(r.row(ident)["guard_note"], "lost")  # never replaced by the run limit
        r.ha.set_state(HEATER, "off")
        r.run(60)
        self.assertNotEqual(r.row(ident)["guard_note"], "lost")

    def test_last_known_off_is_not_lost(self):
        r, ident = self.running()
        r.ha.set_state(HEATER, "off")
        r.run(60)
        self.lose(r, "unavailable")
        r.run(900)
        self.assertNotEqual(r.row(ident)["guard_note"], "lost")


class MeasureTests(Case):
    def running(self):
        r = self.rig(sensor="42")
        r.ha.set_state(SENSOR, "42", {"unit_of_measurement": "°F", "device_class": "temperature",
                                      "friendly_name": "Cabin temperature"})
        ident = r.apply()
        r.guard.tick()
        r.on()
        r.run(60)
        return r, ident

    def test_changed_unit_or_class_turns_off_and_holds_the_permit(self):
        for attributes in ({"unit_of_measurement": "°C", "device_class": "temperature"},
                           {"unit_of_measurement": "°F", "device_class": "humidity"}):
            r, ident = self.running()
            r.ha.set_state(SENSOR, "42", dict(attributes, friendly_name="Cabin temperature"))
            r.run(30)
            self.assertEqual((r.ha.state(HEATER), r.permit(ident), r.cold_since(ident)), ("off", 0, 0))
            r.ha.set_state(SENSOR, "20")
            r.run(600)
            self.assertEqual(r.permit(ident), 0)


class OffTests(Case):
    def test_store_write_failure_gives_no_permit(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        r.guard.tick()

        def fail(*args, **kwargs):
            raise aw_store.StoreError("fictional")

        r.store.guard_update = fail
        r.on()
        r.run(30)
        self.assertEqual(r.permit(ident), 0)

    def test_due_turn_off_happens_when_states_hang(self):
        r = self.rig(sensor="42")
        ident = r.apply(rig.heater_payload(max_on_minutes=2))
        r.guard.tick()
        r.on()
        r.run(30)

        def hang(timeout=None):
            raise aw_service.aw_ha.HAError()

        r.client.get_states = hang
        r.client.get_state = lambda *a, **k: hang()
        r.ha.calls.clear()
        r.run(150)
        self.assertTrue(r.turn_offs())
        self.assertEqual(r.ha.state(HEATER), "off")

    def test_owner_edit_is_noted(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        r.guard.tick()
        row = r.row(ident)
        config = r.client.get_config(row["automation_id"])
        config["description"] = "changed by the owner"
        r.client.post_config(row["automation_id"], config)
        r.run(360)
        self.assertEqual(r.row(ident)["guard_note"], "edited")

    def test_stop_says_whether_every_heater_is_off(self):
        r = self.rig(sensor="42")
        r.apply()
        r.on()
        r.guard.tick()
        self.assertIs(r.guard.stop(), True)
        r = self.rig(sensor="42")
        r.apply()
        r.on()
        r.guard.tick()
        r.ha.stuck_on(HEATER)
        r.guard.stop_bound, r.guard.confirm_wait = 4, 1
        self.assertIs(r.guard.stop(), False)
        self.assertIn("breaker", json.dumps(r.ha.notifications))


class RestoreAndForgetTests(Case):
    def test_restored_heaters_are_latched(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        r.guard.tick()
        r.store.close()
        aw_admin.restore_prepare(str(r.path))
        r.boot()
        r.on()
        r.run(60)
        row = r.row(ident)
        self.assertEqual((r.ha.state(HEATER), r.permit(ident), row["guard_note"]), ("off", 0, "restored"))
        self.assertIsNotNone(row["latched_at"])
        r.service.reset_limit(ident, peer_uid=0)
        r.run(30)
        self.assertEqual(r.row(ident)["guard_note"], "")
        self.assertGreater(r.permit(ident), 0)

    def token(self, r):
        path = Path(str(r.path) + ".token")
        path.write_text(rig.fake.ADMIN_TOKEN + "\n", "ascii")
        return str(path)

    def forget(self, r, ident, statement, url=None):
        r.store.close()
        return aw_admin.main(["forget", "--db", str(r.path), "--url", url or r.ha.url, "--token-file",
                              self.token(r), "--id", ident, "--statement", statement])

    def test_forget_needs_the_exact_statement(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        self.assertEqual(self.forget(r, ident, "yes"), aw_admin.NOT_STATED)
        self.assertEqual(aw_store.Store(r.path).get(ident)["status"], "applied")
        stdin, sys.stdin = sys.stdin, open("/dev/null")
        try:
            code = aw_admin.main(["forget", "--db", str(r.path), "--url", r.ha.url, "--token-file",
                                  self.token(r), "--id", ident])
        finally:
            sys.stdin.close()
            sys.stdin = stdin
        self.assertEqual(code, aw_admin.NOT_STATED)

    def test_forget_records_but_keeps_the_automation_when_the_switch_is_gone(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        automation_id = r.row(ident)["automation_id"]
        r.ha.remove_state(HEATER)
        self.assertEqual(self.forget(r, ident, aw_admin.statement(HEATER)), 0)
        store = aw_store.Store(r.path)
        self.assertEqual((store.get(ident)["status"], store.get(ident)["result"]), ("undone", "forgotten"))
        self.assertEqual(store.events(1)[0]["op"], "forget")
        self.assertIsNotNone(r.client.get_config(automation_id))  # without a permit it keeps sending off
        self.assertEqual(aw_admin.rows(str(r.path)), [])

    def test_forget_with_home_assistant_dead(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        url = r.ha.url
        r.ha.stop()
        self.assertEqual(self.forget(r, ident, aw_admin.statement(HEATER), url=url), 0)
        self.assertEqual(aw_admin.rows(str(r.path)), [])

    def test_forget_a_damaged_store(self):
        r = self.rig(sensor="42")
        ident = r.apply()
        automation_id = r.row(ident)["automation_id"]
        r.store.close()
        args = ["forget", "--db", str(r.path), "--url", r.ha.url, "--token-file", self.token(r),
                "--damaged-store", "--statement", aw_admin.DAMAGED_STATEMENT]
        self.assertEqual(aw_admin.main(args), aw_admin.NOT_DAMAGED)
        r.path.write_bytes(b"not a database, fictional")
        self.assertEqual(aw_admin.main(args), 0)
        self.assertFalse(r.path.exists())
        self.assertTrue(list(r.path.parent.glob("*.damaged-*")))
        self.assertIsNone(r.client.get_config(automation_id))

    def test_the_socket_has_no_forget(self):
        import aw_server
        self.assertNotIn("forget", aw_server.OPS)
        self.assertNotIn("forget", (Path(__file__).resolve().parents[1] / "control-panel/agent_changes.py")
                         .read_text("utf-8").split("CTL_", 1)[0])


class PanelTimeoutTests(unittest.TestCase):
    @staticmethod
    def load(name, path):
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, str(Path(__file__).resolve().parents[1] / path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_cut_off_token_command_says_the_result_is_not_known(self):
        panel = self.load("aw_panel_changes", "control-panel/agent_changes.py")
        panel.run_ctl = lambda *args, **kwargs: (None, "")
        status, body = panel.save_token({"token": "fictional-token"}, "ctl", {})
        self.assertEqual(status, 504)
        self.assertIn("not known", body["error"])

    def test_an_is_active_timeout_does_not_skip_the_pause(self):
        panel = self.load("aw_panel_app", "control-panel/app.py")
        import tempfile
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, str(root), True)
        (root / "var/lib/vesselstack-agent-write").mkdir(parents=True)
        (root / "var/lib/vesselstack-agent-write/proposals.sqlite").write_bytes(b"fictional")
        panel.system_root_path = lambda: root
        for code, stops in ((1, True), (3, False), (4, False), (0, True)):
            panel.command_output = lambda *args, code=code, **kwargs: (code, "")
            steps = panel.write_service_steps("homeassistant", "stop", "stop")
            self.assertEqual(steps[0][:2] == ["systemctl", "stop"], stops, code)
            self.assertEqual(steps[-1][1:3], ["agent-write", "confirm-off"], code)


class TemplateEvaluationTests(unittest.TestCase):
    """The real heater templates in Jinja, with a small stand-in for Home Assistant's functions.

    Skipped without jinja2.  It does not replace the proof run on a real Home Assistant."""

    def decide(self, permit, reading, relay, cold_for=600, off_for=600):
        try:
            import jinja2
        except ImportError:
            self.skipTest("jinja2 is not installed")
        import datetime as dt
        now = dt.datetime(2027, 1, 15, 8, tzinfo=dt.timezone.utc)
        automation_id = "vesselstack_agent_" + "a" * 12
        config = aw_template.automation(rig.heater_payload(), automation_id)

        class State:
            def __init__(self, state, age, attributes=None):
                self.state, self.attributes = state, attributes or {}
                self.last_reported = self.last_changed = now - dt.timedelta(seconds=age)

        table = {SENSOR: State(reading, 10), HEATER: State(relay, off_for)}
        if permit is not None:
            table[aw_template.permit_entity(automation_id)] = State(
                str(int(now.timestamp() + permit)), 0, {"cold_since": now.timestamp() - cold_for})

        class States(dict):
            def __call__(self, name):
                return self[name].state if name in self else "unknown"

        def is_number(value):
            try:
                float(value)
                return True
            except (TypeError, ValueError):
                return False

        env = jinja2.Environment()
        env.tests["number"] = lambda v: isinstance(v, (int, float))
        env.tests["is_number"] = env.filters["is_number"] = is_number
        env.tests["is_number"] = is_number
        context = {"states": States(table), "now": lambda: now, "this": State("on", 0),
                   "is_state": lambda n, v: n in table and table[n].state == v,
                   "state_attr": lambda n, k: table[n].attributes.get(k) if n in table else None}
        context["states"].get = lambda name, default=None: dict.get(context["states"], name, default)
        render = lambda text: env.from_string(text).render(**context).strip()
        for name, template in config["actions"][0]["variables"].items():
            context[name] = render(template) == "True"
        for branch in config["actions"][1]["choose"]:
            if render(branch["conditions"][0]["value_template"]) == "True":
                return branch["sequence"][0]["action"]
        return None

    def test_heater_rules(self):
        self.assertEqual(self.decide(180, "38", "off"), "switch.turn_on")
        self.assertEqual(self.decide(None, "38", "on"), "switch.turn_off")   # no permit
        self.assertEqual(self.decide(-1, "38", "on"), "switch.turn_off")     # expired
        self.assertEqual(self.decide(900, "38", "on"), "switch.turn_off")    # reaches too far
        self.assertEqual(self.decide(180, "46", "on"), "switch.turn_off")    # too warm
        self.assertEqual(self.decide(180, "unavailable", "on"), "switch.turn_off")
        self.assertIsNone(self.decide(180, "38", "off", off_for=60))         # not rested
        self.assertIsNone(self.decide(180, "38", "off", cold_for=60))        # not cold for long enough
        self.assertIsNone(self.decide(None, "38", "off"))


class HarshWorld(guard_tests.World):
    """The random walk with the troubles the review added, and a second heater that is only switched by hand.

    `self.sensor` stays the true room temperature in °F.  The sensor may report it in °C."""

    def __init__(self, test, seed):
        self.celsius = self.renamed = self.disabled = self.broken = self.second_on = self.second_warm = 0
        self.gone_for = 0.0
        super().__init__(test, seed)
        self.fake.set_state(SECOND, "off", {"friendly_name": "Aft heater"})
        self.r.allow(SECOND)
        self.second = self.r.apply(rig.heater_payload(target_entity=SECOND, max_on_minutes=10, name="Aft"))
        for name in ("unit", "rename", "disabled", "store", "second_on", "lost"):
            self.counts[name] = 0

    def of_heater(self, states):
        if not self.ident:
            return None, None
        return (states.get("sensor.vesselstack_agent_permit_" + self.ident[:12]),
                self.fake._automations.get("vesselstack_agent_" + self.ident[:12]))

    def set_relay(self, value):
        if self.renamed:
            self.relay = value  # the relay moves, but nothing answers to the old name
        else:
            super().set_relay(value)

    def recover(self):
        super().recover()
        if self.renamed and not self.unavailable:
            self.fake.remove_state(HEATER)

    def harsh(self):
        roll, r = self.random.random(), self.r
        if roll < .006 and not self.celsius:
            self.celsius = self.random.randint(5, 60)
            self.counts["unit"] += 1
        elif roll < .05 and self.relay == "on" and not self.renamed and not self.unavailable and not self.ha_down \
                and self.random.random() < .5:
            self.renamed, self.disturbed = self.random.randint(30, 90), True
            self.counts["rename"] += 1
            self.fake.remove_state(HEATER)
        elif roll < .018 and not self.disabled and self.ident and not self.ha_down:
            self.disabled = self.random.randint(5, 60)
            self.counts["disabled"] += 1
        elif roll < .024 and not self.broken and not self.service_down:
            self.broken = self.random.randint(1, 20)
            self.counts["store"] += 1
        elif roll < .08 and not self.ha_down:
            self.fake.set_state(SECOND, "on")
            self.counts["second_on"] += 1

    def step(self):
        self.harsh()
        r = self.r
        if self.celsius:
            self.celsius -= 1
        if self.renamed:
            self.renamed -= 1
            if not self.renamed:
                self.fake.set_state(HEATER, self.relay, {"friendly_name": "Cabin heater"})
        if self.disabled:
            self.disabled -= 1
        entity = self.of_heater(self.fake._states)[1]
        if entity and not self.ha_down:
            entity["state"] = "off" if self.disabled else "on"
        attributes = self.fake._states[SENSOR]["attributes"]
        attributes["unit_of_measurement"] = "°C" if self.celsius else "°F"
        store = r.store
        if self.broken:
            self.broken -= 1

            def fail(*args, **kwargs):
                raise aw_store.StoreError("fictional")

            store.guarded_heaters = fail
        else:
            store.__dict__.pop("guarded_heaters", None)
        true_sensor = self.sensor
        if self.celsius and true_sensor != "unavailable":
            self.sensor = "%.1f" % ((float(true_sensor) - 32) * 5 / 9)
        try:
            super().step()
        finally:
            self.sensor = true_sensor
        self.check_new_rules()

    def account(self, seconds, ha_running=True):
        if not self.ident or "vesselstack_agent_" + self.ident[:12] not in self.fake.configs:
            self.run_on = self.off_for = self.over = self.warm_on = self.held_on = 0.0
            return  # this heater has no automation (only the other one has)
        true = self.sensor
        if self.celsius and true != "unavailable" and float(true) < 25:  # the reported value, mid step
            self.sensor = "%.1f" % (float(true) * 9 / 5 + 32)
        kept, self.unavailable = self.unavailable, self.unavailable or self.renamed
        try:
            super().account(seconds, ha_running)
        finally:
            self.sensor, self.unavailable = true, kept

    def check_new_rules(self):
        quiet = not (self.service_down or self.ha_down or self.broken or self.disabled)
        # A heater that was on when last read and cannot be read any more is reported as lost.
        row = self.r.store.__class__.get(self.r.store, self.ident) if self.ident and quiet else None
        mem = self.r.guard._rows.get(self.ident) if row else None
        self.gone_for = self.gone_for + self.STEP if (self.renamed and mem and mem.run_open and mem.known_on) else 0.0
        if self.gone_for > 300 and row["status"] == "applied":
            if row["guard_note"] != "lost":
                self.problems.append("a heater out of sight for %d s is not reported" % self.gone_for)
            else:
                self.counts["lost"] += 1
        warm = self.sensor == "unavailable" or float(self.sensor) > 45
        second = self.fake.state(SECOND)
        watched = not (self.service_down or self.ha_down or self.broken) \
            and self.r.store.__class__.get(self.r.store, self.second)["status"] == "applied"
        self.second_warm = self.second_warm + self.STEP if second == "on" and warm and watched else 0
        if self.second_warm > 90:
            self.problems.append("the second heater stayed on while too warm")
        self.second_on = self.second_on + self.STEP if second == "on" and watched else 0
        if self.second_on > 600 + 90:
            self.problems.append("the second heater passed its limit")


class HarshPropertyTests(unittest.TestCase):
    def test_random_walk_with_more_trouble(self):
        totals = {}
        for seed in (1, 2, 3, 4):
            world = HarshWorld(self, seed)
            for number in range(2500):
                try:
                    world.step()
                except Exception as error:
                    raise AssertionError("seed %d step %d: %r" % (seed, number, error)) from error
                self.assertEqual(world.problems, [], "seed %d step %d" % (seed, number))
            for name, count in world.counts.items():
                totals[name] = totals.get(name, 0) + count
        for name in ("unit", "rename", "disabled", "store", "second_on", "lost", "auto_on", "latch"):
            self.assertTrue(totals[name], (name, totals))


if __name__ == "__main__":
    unittest.main()
