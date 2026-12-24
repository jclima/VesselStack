#!/usr/bin/env python3
"""Self-tests for the fake Home Assistant REST server (slice 2 plan section 8).  All data is fictional."""
import json
import subprocess
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(FIXTURES))
import fake_ha_rest as fake

AID = "vesselstack_agent_3f9a1c2e0b7d"
CONFIG_PATH = "/api/config/automation/config/" + AID
SENSOR = "sensor.cabin_temperature"
SWITCH = "switch.cabin_heater"
TEMPLATE = ("{% set s = states['sensor.cabin_temperature'] %}{% if s %}"
            "{{ s.state }}|{{ (now()-s.last_reported).total_seconds() }}{% endif %}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class FakeHATests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.ha = fake.FakeHA(clock=self.clock)
        self.ha.set_state(SENSOR, "50", {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature"})
        self.ha.set_state(SWITCH, "off", {"friendly_name": "Cabin heater"})
        self.ha.start()
        self.addCleanup(self.ha.stop)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def call(self, method, path, body=None, token=fake.ADMIN_TOKEN, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        request = urllib.request.Request(self.ha.url + path, data=data, method=method)
        if token:
            request.add_header("Authorization", "Bearer " + token)
        try:
            with self.opener.open(request, timeout=5) as response:
                status, text, headers = response.status, response.read().decode(), response.headers
        except urllib.error.HTTPError as error:
            status, text, headers = error.code, error.read().decode(), error.headers
            error.close()
        if headers.get("Content-Type", "").startswith("application/json"):
            return status, json.loads(text)
        return status, text

    def config(self, **changes):
        value = json.loads((FIXTURES / "agent_heater_automation.json").read_text(encoding="utf-8"))
        value.update(changes)
        return value

    def automations(self):
        _, states = self.call("GET", "/api/states")
        return [s for s in states if s["entity_id"].startswith("automation.")]

    def test_delay_hangs_only_the_matching_path(self):
        import time
        self.ha.delay("/api/config", 0.3)
        for path, slow in (("/api/states/" + SENSOR, False), ("/api/config", True)):
            started = time.monotonic()
            self.assertEqual(self.call("GET", path)[0], 200)
            self.assertEqual(time.monotonic() - started >= 0.3, slow, path)
        self.ha.delay("/api/config", 0)
        self.assertEqual(self.ha._delays, [])

    # -- endpoints -------------------------------------------------------
    def test_basic_endpoints(self):
        self.assertEqual(self.call("GET", "/api/"), (200, {"message": "API running."}))
        self.assertEqual(self.call("GET", "/api/config")[1]["version"], "2026.6.4")
        self.assertEqual(self.call("POST", "/api/config/core/check_config")[0], 200)
        self.assertEqual(self.call("GET", "/api/states/" + SENSOR)[1]["state"], "50")
        self.assertEqual(self.call("GET", "/api/states/sensor.none")[0], 404)
        self.assertEqual({s["entity_id"] for s in self.call("GET", "/api/states")[1]}, {SENSOR, SWITCH})

    def test_missing_or_bad_token_is_401(self):
        for token in (None, "wrong-token"):
            self.assertEqual(self.call("GET", "/api/states", token=token)[0], 401)

    def test_user_token_reads_and_calls_services_only(self):
        t = fake.USER_TOKEN
        self.assertEqual(self.call("GET", "/api/states/" + SENSOR, token=t)[0], 200)
        self.assertEqual(self.call("POST", "/api/services/switch/turn_on", {"entity_id": SWITCH}, token=t)[0], 200)
        self.assertEqual(self.call("POST", "/api/services/automation/turn_off", {"entity_id": "automation.x"}, token=t)[0], 200)
        for method, path, body in (("POST", "/api/config/core/check_config", None),
                                   ("GET", CONFIG_PATH, None), ("POST", CONFIG_PATH, self.config()),
                                   ("DELETE", CONFIG_PATH, None),
                                   ("POST", "/api/template", {"template": TEMPLATE}),
                                   ("POST", "/api/states/sensor.posted", {"state": "1"})):
            self.assertEqual(self.call(method, path, body, token=t)[0], 401, path)

    def test_read_only_token_cannot_call_services(self):
        t = fake.READONLY_TOKEN
        self.assertEqual(self.call("GET", "/api/states", token=t)[0], 200)
        self.assertEqual(self.call("POST", "/api/services/switch/turn_on", {"entity_id": SWITCH}, token=t)[0], 401)
        self.assertEqual(self.call("POST", "/api/states/sensor.posted", {"state": "1"}, token=t)[0], 401)
        self.assertEqual(self.ha.state(SWITCH), "off")

    # -- automation config -----------------------------------------------
    def test_post_stores_under_the_body_id(self):
        other = "vesselstack_agent_000000000000"
        self.assertEqual(self.call("POST", CONFIG_PATH, self.config(id=other))[0], 200)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 404)
        self.assertEqual(self.call("GET", "/api/config/automation/config/" + other)[0], 200)

    def test_get_returns_id_first(self):
        value = self.config()
        ident = value.pop("id")
        value["id"] = ident
        self.call("POST", CONFIG_PATH, value)
        status, got = self.call("GET", CONFIG_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(list(got)[0], "id")
        self.assertEqual(got, value)

    def test_invalid_config_is_400_message_malformed(self):
        for body in ({"alias": "x"}, {"triggers": [], "actions": "no"}, ["x"]):
            status, got = self.call("POST", CONFIG_PATH, body)
            self.assertEqual(status, 400)
            self.assertTrue(got["message"].startswith("Message malformed:"), got)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 404)

    def test_get_absent_404_delete_absent_400(self):
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 404)
        self.assertEqual(self.call("DELETE", CONFIG_PATH)[0], 400)
        self.call("POST", CONFIG_PATH, self.config())
        self.assertEqual(self.call("DELETE", CONFIG_PATH)[0], 200)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 404)
        self.assertEqual(self.automations(), [])

    def test_entity_id_from_first_alias_and_attributes_id(self):
        self.call("POST", CONFIG_PATH, self.config())
        [entity] = self.automations()
        self.assertEqual(entity["entity_id"], "automation.vesselstack_cabin_heater_below_40")
        self.assertEqual(entity["state"], "on")
        self.assertEqual(entity["attributes"]["id"], AID)
        self.call("POST", CONFIG_PATH, self.config(alias="Renamed"))
        [entity] = self.automations()
        self.assertEqual(entity["entity_id"], "automation.vesselstack_cabin_heater_below_40")
        self.assertEqual(entity["attributes"]["friendly_name"], "Renamed")

    # -- freshness and posted states --------------------------------------
    def test_rest_last_reported_frozen_template_value_advances(self):
        before = self.call("GET", "/api/states/" + SENSOR)[1]["last_reported"]
        self.clock.now += 100
        self.ha.set_state(SENSOR, "50")
        self.assertEqual(self.call("GET", "/api/states/" + SENSOR)[1]["last_reported"], before)
        self.clock.now += 7
        status, text = self.call("POST", "/api/template", {"template": TEMPLATE})
        self.assertEqual((status, text), (200, "50|7.0"))
        self.ha.set_state(SENSOR, "49")
        self.assertNotEqual(self.call("GET", "/api/states/" + SENSOR)[1]["last_reported"], before)

    def test_only_the_freshness_template_is_rendered(self):
        for template in ("{{ 1 + 1 }}", TEMPLATE + " ", TEMPLATE.replace("sensor.", "switch.")):
            self.assertEqual(self.call("POST", "/api/template", {"template": template})[0], 400, template)
        self.ha.remove_state(SENSOR)
        self.assertEqual(self.call("POST", "/api/template", {"template": TEMPLATE}), (200, ""))

    def test_posted_states_vanish_on_restart(self):
        permit = "sensor.vesselstack_agent_permit_3f9a1c2e0b7d"
        status, _ = self.call("POST", "/api/states/" + permit, {"state": "5", "attributes": {"cold_since": 0}})
        self.assertEqual(status, 201)
        self.assertEqual(self.call("POST", "/api/states/" + permit, {"state": "6"})[0], 200)
        self.call("POST", CONFIG_PATH, self.config())
        self.ha.restart(target_unavailable=False)
        self.assertEqual(self.call("GET", "/api/states/" + permit)[0], 404)
        self.assertEqual(self.ha.state(SWITCH), "off")
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 200)
        self.assertEqual(len(self.automations()), 1)

    def test_restart_leaves_target_unavailable(self):
        self.ha.restart(target_unavailable=True)
        self.assertEqual(self.ha.state(SWITCH), "unavailable")

    # -- services ----------------------------------------------------------
    def test_services_switch_and_notify(self):
        self.call("POST", "/api/services/switch/turn_on", {"entity_id": SWITCH})
        self.assertEqual(self.ha.state(SWITCH), "on")
        self.call("POST", "/api/services/switch/turn_off", {"entity_id": [SWITCH]})
        self.assertEqual(self.ha.state(SWITCH), "off")
        status, _ = self.call("POST", "/api/services/persistent_notification/create", {"message": "example"})
        self.assertEqual(status, 200)

    # -- knobs ---------------------------------------------------------------
    def test_reload_delay(self):
        self.ha.reload_delay = 10
        self.call("POST", CONFIG_PATH, self.config())
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 200)
        self.assertEqual(self.automations(), [])
        self.clock.now += 10
        self.assertEqual(len(self.automations()), 1)

    def test_include_automations_false(self):
        self.ha.include_automations = False
        self.assertEqual(self.call("POST", CONFIG_PATH, self.config())[0], 200)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 200)
        self.assertEqual(self.automations(), [])
        self.assertEqual(self.call("DELETE", CONFIG_PATH)[0], 200)

    def test_fail_next(self):
        self.ha.fail_next(path="/api/config/automation", status=503)
        self.assertEqual(self.call("GET", "/api/")[0], 200)
        self.assertEqual(self.call("POST", CONFIG_PATH, self.config())[0], 503)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 404)

    def test_drop_after_write(self):
        self.ha.drop_after_write = True
        with self.assertRaises(Exception):
            self.call("POST", CONFIG_PATH, self.config())
        self.assertFalse(self.ha.drop_after_write)
        self.assertEqual(self.call("GET", CONFIG_PATH)[0], 200)

    def test_redirect_next(self):
        self.ha.redirect_next = "http://192.0.2.1/elsewhere"  # public-tree: allow
        self.assertEqual(self.call("GET", "/api/")[0], 302)
        self.assertEqual(self.call("GET", "/api/")[0], 200)

    def test_revoke_token(self):
        self.ha.revoke_token(fake.ADMIN_TOKEN)
        self.assertEqual(self.call("GET", "/api/states")[0], 401)
        self.assertEqual(self.call("GET", "/api/states", token=fake.USER_TOKEN)[0], 200)

    def test_stuck_on(self):
        self.ha.set_state(SWITCH, "on")
        self.ha.stuck_on(SWITCH)
        self.assertEqual(self.call("POST", "/api/services/switch/turn_off", {"entity_id": SWITCH})[0], 200)
        self.assertEqual(self.ha.state(SWITCH), "on")

    def test_calls_log_is_ordered_and_holds_no_token(self):
        self.call("GET", "/api/states/" + SENSOR)
        self.call("POST", "/api/services/switch/turn_off", {"entity_id": SWITCH})
        self.call("DELETE", CONFIG_PATH)
        self.assertEqual([(c["method"], c["path"], c["status"]) for c in self.ha.calls],
                         [("GET", "/api/states/" + SENSOR, 200),
                          ("POST", "/api/services/switch/turn_off", 200), ("DELETE", CONFIG_PATH, 400)])
        self.assertEqual(self.ha.calls[1]["body"], {"entity_id": SWITCH})
        self.assertNotIn(fake.ADMIN_TOKEN, json.dumps(self.ha.calls))

    def test_runs_as_a_command(self):
        process = subprocess.Popen([sys.executable, "-B", str(FIXTURES / "fake_ha_rest.py"), "--port", "0"],
                                   stdout=subprocess.PIPE, text=True)
        try:
            url = process.stdout.readline().strip()
            self.assertTrue(url.startswith("http://127.0.0.1:"), url)
            self.ha.url, url = url, self.ha.url
            self.assertEqual(self.call("GET", "/api/")[0], 200)
            self.ha.url = url
        finally:
            process.kill()
            process.wait()
            process.stdout.close()


if __name__ == "__main__":
    unittest.main()
