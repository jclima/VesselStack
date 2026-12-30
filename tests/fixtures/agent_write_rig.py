"""A write service wired to the fake Home Assistant with injected clocks.  All data is fictional."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "agent-write", ROOT / "tests" / "fixtures"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import aw_ha
import aw_heaters
import aw_service
import aw_store
import fake_ha_rest as fake

SENSOR = "sensor.cabin_temperature"
HUMIDITY = "sensor.cabin_humidity"  # not a temperature, so a rule on it may be "other"
HEATER = "switch.cabin_heater"
LOAD = "switch.example_load"
START = 1_800_000_000.0
CONFIG = "/api/config/automation/config/"


def heater_payload(**changes):
    value = {"name": "Cabin heater below 40", "sensor_entity": SENSOR, "target_entity": HEATER, "on_below": 40,
             "off_above": 45, "unit": "F", "for_minutes": 5, "target_kind": "heater",
             "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}
    value.update(changes)
    return value


def other_payload(**changes):
    value = heater_payload(name="Example load below 40", target_entity=LOAD, target_kind="other",
                           sensor_entity=HUMIDITY, unit="%")
    del value["max_on_minutes"]
    value.update(changes)
    return value


class Clocks:
    """True time, the wall clock (may jump) and a monotonic clock (may pause)."""

    def __init__(self):
        self.true, self.wall, self.mono = 0.0, START, 1000.0

    def advance(self, seconds):
        self.true += seconds
        self.wall += seconds
        self.mono += seconds

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono


class Case(unittest.TestCase):
    def rig(self, **kwargs):
        return Rig(self, **kwargs)

    def refused(self, code, function, *args, **kwargs):
        with self.assertRaises(aw_service.ServiceError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)


class Rig:
    def __init__(self, test, allowed=(HEATER,), memory=False, sensor="50"):
        temporary = tempfile.TemporaryDirectory()
        test.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "proposals.sqlite"
        self.clocks = Clocks()
        self.list_path = self.path.parent / "allowed-heaters.json"
        self.memory = memory
        self.down = False
        self.ha = fake.FakeHA(clock=self.clocks.time)
        self.ha.set_state(SENSOR, sensor, {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature"})
        self.ha.set_state(HUMIDITY, sensor, {"unit_of_measurement": "%", "friendly_name": "Cabin humidity"})
        self.ha.set_state(HEATER, "off", {"friendly_name": "Cabin heater"})
        self.ha.set_state(LOAD, "off", {"friendly_name": "Example load"})
        if not memory:
            self.ha.start()
            test.addCleanup(self.ha.stop)
        for entity in allowed:
            self.ha.devices[entity] = "device-" + entity.split(".", 1)[1]
        writer = aw_heaters.AllowList(self.list_path)
        for entity in allowed:
            writer.add(entity, self.ha.devices[entity], "Cabin heater", START)
        self.stores = []
        test.addCleanup(lambda: [s.close() for s in self.stores])
        self.boot()

    def boot(self):
        """A fresh service process over the same store file."""
        if hasattr(self, "heaters"):
            self.written()
        self.client = aw_ha.HA(self.ha.url if not self.memory else "http://127.0.0.1:1", fake.ADMIN_TOKEN,
                               transport=self.transport if self.memory else None)
        self.store = aw_store.Store(self.path, clock=self.clocks.time)
        self.stores.append(self.store)
        self.heaters = aw_heaters.AllowList(self.list_path)
        self.service = aw_service.Service(self.store, self.client, heaters=self.heaters,
                                          clock=self.clocks.time, monotonic=self.clocks.monotonic, sleep=self.sleep)
        try:
            import aw_guard
        except ImportError:
            self.guard = None
        else:
            self.guard = aw_guard.Guard(self.service)

    def written(self):
        """Wait for the list write that the service leaves to another thread."""
        writer = getattr(self.heaters, "writer", None)
        if writer:
            writer.join(10)

    def sleep(self, seconds):
        self.clocks.advance(seconds)

    def transport(self, method, path, data, token, timeout):
        """The fake without sockets, for long random runs."""
        if self.down:
            raise OSError("down")
        body = json.loads(data) if data else None
        with self.ha._lock:
            role = self.ha.tokens.get(token)
            call = {"method": method, "path": path, "role": role, "status": None, "body": body}
            self.ha.calls.append(call)
            status, payload = self.ha.handle(method, path, role, body)
            call["status"] = status
            text = payload if isinstance(payload, str) else json.dumps(payload)
        return status, text.encode("utf-8")

    # -- helpers ------------------------------------------------------------
    def allow(self, entity=HEATER, device="", name=None):
        """Allow through the service, as the owner does."""
        if device != "":
            self.ha.devices[entity] = device
        if name is None:
            name = self.ha._states[entity]["attributes"]["friendly_name"]
        return self.service.allow_heater(entity, name, aw_service.STATEMENT_SHA256, True, peer_uid=0)

    def disallow(self, entity=HEATER):
        return self.service.disallow_heater(entity, peer_uid=0)

    def submit(self, payload=None):
        return self.service.submit("threshold_switch", payload or heater_payload(), {"label": "chat"}, 1001)

    def approve(self, row, **changes):
        args = {"payload_sha256": row["payload_sha256"], "card_sha256": row["card_sha256"], "attested": True}
        args.update(changes)
        return self.service.approve(row["id"], peer_uid=0, **args)

    def apply(self, payload=None):
        return self.approve(self.submit(payload))["id"]

    def row(self, ident):
        return self.store.get(ident)

    def run(self, seconds, step=30):
        """Advance time, ticking the guard every `step` seconds."""
        for _ in range(int(seconds // step)):
            self.clocks.advance(step)
            self.guard.tick()

    def settle(self):
        """Look every 30 s until a late save can no longer arrive."""
        for _ in range(5):
            self.clocks.advance(30)
            self.service.reconcile()

    def on(self, entity=HEATER):
        self.ha.set_state(entity, "on")

    def calls(self, method=None, part=""):
        return [c for c in self.ha.calls if (method is None or c["method"] == method) and part in c["path"]]

    def turn_offs(self, entity=HEATER):
        return [c for c in self.calls("POST", "/api/services/switch/turn_off") if c["body"]["entity_id"] == entity]

    def permit(self, ident):
        """The last permit value posted for a row, or None."""
        name = "sensor.vesselstack_agent_permit_" + ident[:12]
        posted = [c for c in self.calls("POST", "/api/states/" + name) if c["status"] in (200, 201)]
        return int(posted[-1]["body"]["state"]) if posted else None

    def cold_since(self, ident):
        name = "sensor.vesselstack_agent_permit_" + ident[:12]
        return self.calls("POST", "/api/states/" + name)[-1]["body"]["attributes"]["cold_since"]
