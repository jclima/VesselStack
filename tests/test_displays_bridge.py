#!/usr/bin/env python3
"""Bridge loop tests with fakes: no network, no paho-mqtt, no websockets."""

from __future__ import annotations

import json
import logging
import os
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "displays"))

import bridge  # noqa: E402
import displayctl  # noqa: E402
import topics  # noqa: E402

bridge.LOG.addHandler(logging.NullHandler())  # keep expected warnings off stderr

KN = 1852 / 3600
SOG = "navigation.speedOverGround"
CONFIG = {
    "heartbeat_s": 5,
    "instruments": {
        "sog": {"path": SOG, "convert": "m/s->kn", "unit": "kn",
                "precision": 1, "stale_after_s": 10, "min_interval_ms": 500},
    },
}
SOG_TOPIC = "vesselstack/v1/instruments/sog"
STATUS = topics.BRIDGE_STATUS_TOPIC
SIGNALK = topics.BRIDGE_SIGNALK_TOPIC
SERVICE = topics.BRIDGE_SERVICE_TOPIC


def delta(value, urn=None, ts="2026-01-01T00:00:00.000Z"):
    msg = {"updates": [{"timestamp": ts, "values": [{"path": SOG, "value": value}]}]}
    if urn:
        msg["context"] = f"vessels.{urn}"
    return json.dumps(msg)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakePublisher:
    def __init__(self):
        self.sent = []
        self.started = False
        self.stopped = False
        self.connected = True       # like MqttPublisher.connected; tests set False for an outage
        self.on_connect = None

    def start(self, on_connect):
        self.started = True
        self.on_connect = on_connect
        on_connect()

    def publish(self, topic, payload, retain, qos=0):
        self.sent.append((topic, payload, retain, qos))

    def stop(self):
        self.stopped = True

    def on(self, topic):
        return [(p, r) for t, p, r, _ in self.sent if t == topic]

    def states(self, topic):
        return [json.loads(p)["st"] for p, _ in self.on(topic)]


class FakeSource:
    """script items: ("msg", text) | ("idle",) | ("close",) | ("call", fn)"""

    def __init__(self, clock, script):
        self.clock, self.script, self.sent, self.closed = clock, list(script), [], False

    def send(self, text):
        self.sent.append(text)

    def recv(self, timeout):
        item = self.script.pop(0) if self.script else ("close",)
        if item[0] == "msg":
            return item[1]
        if item[0] == "idle":
            self.clock.now += timeout
            return None
        if item[0] == "call":
            item[1]()
            return None
        raise bridge.SourceClosed("closed by fake")

    def close(self):
        self.closed = True


class Harness:
    """Runs a Bridge against scripted connection attempts; stops when they run out."""

    def __init__(self, attempts, config=CONFIG, ha=None):
        self.clock = FakeClock()
        self.publisher = FakePublisher()
        self.stop = threading.Event()
        self.waits = []
        self.attempts = list(attempts)
        self.sources = []
        self.attempt_times = []

        def connect():
            self.attempt_times.append(self.clock.now)
            if not self.attempts:
                self.stop.set()
                raise ConnectionError("no more attempts")
            attempt = self.attempts.pop(0)
            if isinstance(attempt, Exception):
                raise attempt
            source = FakeSource(self.clock, attempt)
            self.sources.append(source)
            return source

        def wait(seconds, stop):
            self.waits.append(seconds)
            self.clock.now += seconds
            return stop.is_set()

        self.bridge = bridge.Bridge(config, self.publisher, connect, clock=self.clock,
                                    wait=wait, rng=lambda: 0.5, ha=ha)

    def run(self):
        self.bridge.run(self.stop)
        return self.publisher


NOTE_PATH = "notifications.navigation.anchor"
NOTE_TOPIC = "vesselstack/v1/notifications/anchor"
NOTE_CONFIG = dict(CONFIG, notifications={"anchor": {"path": NOTE_PATH, "label": "Anchor"}})


def note_delta(value, ts="2026-01-01T00:00:00.000Z"):
    return json.dumps({"updates": [{"timestamp": ts, "values": [{"path": NOTE_PATH, "value": value}]}]})


class NotificationBridgeTests(unittest.TestCase):
    def sevs(self, pub):
        return [(json.loads(p)["st"], json.loads(p)["sev"]) for p, _ in pub.on(NOTE_TOPIC)]

    def test_subscribe_frame_and_missing_before_signalk(self):
        h = Harness([[("idle",), ("close",)]], NOTE_CONFIG)
        pub = h.run()
        frame = json.loads(h.sources[0].sent[0])
        entries = {e["path"]: e for e in frame["subscribe"]}
        self.assertEqual(entries[SOG], {"path": SOG, "period": 500, "minPeriod": 500})
        self.assertEqual(entries[NOTE_PATH], {"path": NOTE_PATH, "policy": "instant"})
        self.assertEqual(self.sevs(Harness([], NOTE_CONFIG).run())[0], ("missing", "unknown"))

    def test_raise_then_clear_then_disconnect(self):
        script = [("idle",)] * 4 + [("msg", note_delta({"state": "alarm", "message": "Anchor drag"})),
                                    ("idle",), ("msg", note_delta(None)), ("idle",), ("close",)]
        pub = Harness([script], NOTE_CONFIG).run()
        seen = []
        for item in self.sevs(pub):
            if not seen or seen[-1] != item:
                seen.append(item)
        self.assertEqual(seen, [("ok", "unknown"), ("ok", "alarm"),
                                ("ok", "ok"), ("stale", "unknown")])
        self.assertNotIn("Anchor drag", json.dumps(pub.sent))

    def test_instrument_engine_ignores_notification_objects_and_vice_versa(self):
        script = [("msg", note_delta({"state": "warn"})), ("msg", delta(10 * KN)), ("idle",)]
        pub = Harness([script], NOTE_CONFIG).run()
        self.assertIn(("ok", "warn"), self.sevs(pub))
        self.assertEqual(len([p for p, _ in pub.on(SOG_TOPIC) if json.loads(p)["st"] == "ok"]), 1)

    def test_notifications_only_config_is_loadable(self):
        cfg = json.loads((ROOT / "displays" / "displays.example.json").read_text())
        cfg["instruments"], cfg["displays"] = {}, {}
        cfg["notifications"] = {"anchor": {"path": NOTE_PATH, "label": "Anchor"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "displays.json"
            path.write_text(json.dumps(cfg))
            self.assertIn("anchor", bridge.load_config(str(path))["notifications"])


SUMMARY = topics.ALARM_SUMMARY_TOPIC


class AlarmSummaryBridgeTests(unittest.TestCase):
    def summaries(self, pub):
        return [(json.loads(p), r, q) for t, p, r, q in pub.sent if t == SUMMARY]

    def test_alarm_raise_clear_and_disconnect(self):
        script = [("idle",)] * 4 + [("msg", note_delta({"state": "alarm", "message": "secret text"})),
                                    ("idle",), ("msg", note_delta(None)), ("idle",), ("close",)]
        pub = Harness([script], NOTE_CONFIG).run()
        seen = []
        for body, retain, _ in self.summaries(pub):
            self.assertTrue(retain)
            key = (body["max"], body["na"], body["nu"], tuple(body["ids"]))
            if not seen or seen[-1] != key:
                seen.append(key)
        # no "ok" before the first delta: a silent connected source stays unknown
        self.assertEqual(seen, [("unknown", 0, 1, ()), ("alarm", 1, 0, ("anchor",)),
                                ("ok", 0, 0, ()), ("unknown", 0, 1, ())])
        self.assertNotIn("secret text", json.dumps(pub.sent))

    def test_signalk_disconnect_stales_an_alarming_instrument_and_recomputes_the_summary(self):
        cfg = {"heartbeat_s": 5, "instruments": {"sog": dict(CONFIG["instruments"]["sog"],
                                                             thresholds={"alarm_below": 5.0})}}
        pub = Harness([[("msg", delta(1 * KN)), ("close",)]], cfg).run()
        tiles = [json.loads(p) for p, _ in pub.on(SOG_TOPIC)]
        self.assertEqual([(t["st"], t["sev"]) for t in tiles],
                         [("missing", "unknown"), ("ok", "alarm"), ("stale", "unknown")])   # no "alarm" on a stale tile
        self.assertIsNone(tiles[-1]["v"])
        seen = []
        for body, _, _ in self.summaries(pub):
            key = (body["max"], body["na"], body["nu"], body["nl"], tuple(body["ids"]))
            if not seen or seen[-1] != key:
                seen.append(key)
        # Instruments are published before the summary is recomputed; the stale instrument was in alarm,
        # so the summary keeps the alarm (lost) instead of dropping to "unknown".
        self.assertEqual(seen, [("unknown", 0, 1, 0, ()), ("alarm", 1, 0, 0, ("sog",)), ("alarm", 1, 0, 1, ("sog",))])
        order = [(t, json.loads(p).get("st", json.loads(p).get("max"))) for t, p, _, _ in pub.sent
                 if t in (SOG_TOPIC, SUMMARY)]
        i = order.index((SOG_TOPIC, "stale"))
        self.assertEqual(order[i - 2:i + 2], [(SOG_TOPIC, "ok"), (SUMMARY, "alarm"),
                                              (SOG_TOPIC, "stale"), (SUMMARY, "alarm")])
        self.assertEqual(self.summaries(pub)[-1][0]["lost"], ["sog"])

    def test_instrument_without_thresholds_is_not_counted_and_nothing_published(self):
        pub = Harness([[("msg", delta(10 * KN)), ("idle",), ("close",)]]).run()
        self.assertEqual(self.summaries(pub), [])

    def test_republished_each_heartbeat_but_not_on_every_tick(self):
        pub = Harness([[("idle",)] * 14 + [("close",)]], NOTE_CONFIG).run()
        times = [body["ts"] for body, _, _ in self.summaries(pub)]
        self.assertGreaterEqual(len(times), 3)
        self.assertLess(len(times), 8)

    def test_clean_shutdown_keeps_an_alarm_as_lost(self):
        script = [("idle",)] * 4 + [("msg", note_delta({"state": "alarm"})), ("idle",)]
        h = Harness([script], NOTE_CONFIG)
        pub = h.run()
        self.assertTrue(any(b["max"] == "alarm" for b, _, _ in self.summaries(pub)))
        last, retain, qos = self.summaries(pub)[-1]
        self.assertEqual((last["max"], last["na"], last["nu"], last["nl"], last["ids"], last["lost"]),
                         ("alarm", 1, 0, 1, ["anchor"], ["anchor"]))
        self.assertTrue(retain)
        self.assertEqual(qos, 1)
        self.assertEqual(pub.sent[-1][0], STATUS)
        self.assertEqual(pub.sent[-1][1], "offline")

    def test_clean_shutdown_without_alarms_publishes_unknown_last(self):
        script = [("idle",)] * 4 + [("msg", note_delta({"state": "warn"})), ("idle",)]
        h = Harness([script], NOTE_CONFIG)
        pub = h.run()
        last, retain, qos = self.summaries(pub)[-1]
        self.assertEqual((last["max"], last["na"], last["nu"], last["nl"], last["ids"], last["lost"]),
                         ("unknown", 0, 1, 0, [], []))
        self.assertTrue(retain)
        self.assertEqual(qos, 1)
        self.assertEqual(pub.sent[-1][0], STATUS)
        self.assertEqual(pub.sent[-1][1], "offline")

    def test_timestamp_is_utc_iso(self):
        pub = Harness([[("idle",), ("close",)]], NOTE_CONFIG).run()
        self.assertRegex(self.summaries(pub)[0][0]["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


SEQ_PATHS = {"a": "notifications.a", "b": "notifications.b"}
SEQ_CONFIG = {"heartbeat_s": 5, "instruments": {},
              "notifications": {"a": {"path": SEQ_PATHS["a"], "label": "A"},
                                "b": {"path": SEQ_PATHS["b"], "label": "B"}}}


def multi_delta(**values):
    return json.dumps({"updates": [{"timestamp": "2026-01-01T00:00:00.000Z",
                                    "values": [{"path": SEQ_PATHS[k], "value": v} for k, v in values.items()]}]})


ALARM = {"state": "alarm"}


class AlarmSeqTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness([], SEQ_CONFIG)
        self.b, self.pub = self.h.bridge, self.h.publisher
        self.b._set_signalk(bridge.SIGNALK_CONNECTED)
        self.h.clock.now += 10          # past the notification settle time

    def last(self):
        return json.loads([p for t, p, _, _ in self.pub.sent if t == SUMMARY][-1])

    def test_seq_starts_as_a_31_bit_int_and_is_in_every_summary(self):
        seeds = {bridge.Bridge(SEQ_CONFIG, FakePublisher(), None)._alarm_seq for _ in range(20)}
        self.assertTrue(all(isinstance(x, int) and 0 <= x < 2 ** 31 for x in seeds))
        self.assertGreater(len(seeds), 1)
        self.b.handle_message(multi_delta(a=ALARM))
        self.b._tick()
        bodies = [json.loads(p) for t, p, _, _ in self.pub.sent if t == SUMMARY]
        self.assertGreaterEqual(len(bodies), 2)
        self.assertTrue(all(isinstance(x["seq"], int) and 0 <= x["seq"] < 2 ** 32 for x in bodies))

    def test_a_new_alarm_increments_once_and_staying_in_alarm_does_not(self):
        s0 = self.b._alarm_seq
        self.b.handle_message(multi_delta(a=ALARM))
        self.assertEqual(self.last()["seq"], (s0 + 1) % 2 ** 32)
        self.b.handle_message(multi_delta(a=ALARM))
        self.h.clock.now += 6
        self.b._tick()
        self.assertEqual(self.last()["seq"], (s0 + 1) % 2 ** 32)

    def test_alarm_to_lost_and_back_to_alarm_do_not_increment(self):
        self.b.handle_message(multi_delta(a=ALARM))
        s1 = self.b._alarm_seq
        self.b._set_signalk(bridge.SIGNALK_DISCONNECTED)
        self.assertEqual((self.last()["max"], self.last()["nl"], self.last()["seq"]), ("alarm", 1, s1))
        self.b._set_signalk(bridge.SIGNALK_CONNECTED)
        self.assertEqual(self.last()["seq"], s1)
        self.b.handle_message(multi_delta(a=ALARM))      # lost -> alarm
        self.assertEqual((self.last()["nl"], self.last()["na"], self.last()["seq"]), (0, 1, s1))

    def test_a_clearing_and_b_raising_in_one_delta_increments_although_na_is_unchanged(self):
        self.b.handle_message(multi_delta(a=ALARM))
        before = self.last()
        self.b.handle_message(multi_delta(a=None, b=ALARM))
        after = self.last()
        self.assertEqual((before["na"], after["na"], after["ids"]), (1, 1, ["b"]))
        self.assertEqual(after["seq"], (before["seq"] + 1) % 2 ** 32)

    def test_two_new_alarms_in_one_delta_increment_by_two(self):
        s0 = self.b._alarm_seq
        self.b.handle_message(multi_delta(a=ALARM, b=ALARM))
        self.assertEqual(self.last()["seq"], (s0 + 2) % 2 ** 32)

    def test_an_alarm_that_cleared_and_returns_is_new_again(self):
        self.b.handle_message(multi_delta(a=ALARM))
        s1 = self.b._alarm_seq
        self.b.handle_message(multi_delta(a=None))
        self.b.handle_message(multi_delta(a=ALARM))
        self.assertEqual(self.last()["seq"], (s1 + 1) % 2 ** 32)

    def test_seq_wraps_at_2_pow_32(self):
        self.b._alarm_seq = 2 ** 32 - 1
        self.b.handle_message(multi_delta(a=ALARM, b=ALARM))
        self.assertEqual(self.last()["seq"], 1)

    def test_shutdown_keeps_the_seq_and_the_lost_alarm(self):
        self.b.handle_message(multi_delta(a=ALARM))
        s1 = self.b._alarm_seq
        self.b.shutdown()
        last = self.last()
        self.assertEqual((last["max"], last["lost"], last["seq"]), ("alarm", ["a"], s1))


PERSIST_CONFIG = {
    "heartbeat_s": 5,
    "instruments": {"sog": dict(CONFIG["instruments"]["sog"], thresholds={"alarm_below": 5.0})},
    "notifications": {"anchor": {"path": NOTE_PATH, "label": "Anchor"}},
    "ha": {"high": {"entity_id": "binary_sensor.high_water", "label": "High water", "kind": "binary",
                    "states": [{"match": "high", "sev": "alarm", "text": "HIGH"}]}},
}


class StatePersistenceTests(unittest.TestCase):
    """Slice S3: the lost-alarm latch and the alarm counter survive a bridge restart."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.file = os.path.join(self.dir, "state.json")
        self.n = 0

    def make(self, config=PERSIST_CONFIG, state_dir="default"):
        clock = FakeClock()
        pub = FakePublisher()
        b = bridge.Bridge(config, pub, None, clock=clock, state_dir=self.dir if state_dir == "default" else state_dir)
        return b, pub

    def ts(self):
        self.n += 1
        return f"2026-01-01T00:00:{self.n:02d}.000Z"

    def sog(self, value):
        return json.dumps({"updates": [{"timestamp": self.ts(), "values": [{"path": SOG, "value": value}]}]})

    def last(self, pub):
        return json.loads([p for t, p, _, _ in pub.sent if t == SUMMARY][-1])

    def state(self):
        with open(self.file, encoding="utf-8") as handle:
            return json.load(handle)

    def alarm_everything(self, b):
        """SignalK and Home Assistant up; the instrument, the notification and the HA item in alarm; then both drop."""
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.has.source_state(True, b.clock())
        b.clock.now += 10
        b.handle_message(self.sog(1 * KN))
        b.handle_message(note_delta({"state": "alarm"}))
        b.has.set_state("binary_sensor.high_water", "HIGH", "t", b.clock())
        b._publish_summary(b.clock())
        self.assertEqual(self.last(b.publisher)["na"], 3)
        b._set_signalk(bridge.SIGNALK_DISCONNECTED)
        b.has.source_state(False, b.clock())
        b.clock.now += bridge.STATE_MIN_WRITE_INTERVAL_S      # live -> lost adds no id: the write waits the interval
        b._publish_summary(b.clock())
        self.assertEqual(self.last(b.publisher)["nl"], 3)

    def test_latch_and_seq_survive_a_restart(self):
        first, _ = self.make()
        self.alarm_everything(first)
        seq = first._alarm_seq
        self.assertEqual(self.state(), {"format": 1, "seq": seq, "latched": {
            "instruments": ["sog"], "notifications": ["anchor"], "ha": ["high"]},
            "live": {"instruments": [], "notifications": [], "ha": []}})
        second, pub = self.make()
        self.assertEqual(second._alarm_seq, seq)
        second._publish_summary(second.clock())
        body = self.last(pub)
        self.assertEqual((body["max"], body["na"], body["nl"], body["nu"], body["seq"]), ("alarm", 3, 3, 0, seq))
        self.assertEqual(sorted(body["lost"]), ["anchor", "high", "sog"])

    def test_a_clean_shutdown_keeps_the_latch_and_the_next_start_continues(self):
        first, _ = self.make()
        first._set_signalk(bridge.SIGNALK_CONNECTED)
        first.clock.now += 10
        first.handle_message(self.sog(1 * KN))
        seq = first._alarm_seq
        first.shutdown()
        self.assertEqual(self.state()["latched"]["instruments"], ["sog"])
        second, _ = self.make()
        self.assertEqual(second._alarm_seq, seq)

    def test_restored_lost_items_are_known_so_a_restart_is_not_a_new_alarm(self):
        first, _ = self.make()
        self.alarm_everything(first)
        seq = first._alarm_seq
        second, pub = self.make()
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(self.sog(1 * KN))                 # the same alarm is live again: lost -> alarm
        self.assertEqual((self.last(pub)["seq"], self.last(pub)["nl"]), (seq, 2))
        second.handle_message(note_delta({"state": "alarm"}))
        self.assertEqual((self.last(pub)["seq"], self.last(pub)["nl"], self.last(pub)["na"]), (seq, 1, 3))

    def test_a_fresh_ok_clears_the_latch_and_the_file_is_rewritten_without_it(self):
        first, _ = self.make()
        self.alarm_everything(first)
        second, pub = self.make()
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(self.sog(10 * KN))
        self.assertNotIn("sog", self.last(pub)["lost"])
        self.assertEqual(self.state()["latched"], {"instruments": [], "notifications": ["anchor"], "ha": ["high"]})
        second.clock.now += bridge.STATE_MIN_WRITE_INTERVAL_S    # a second removal waits for the interval
        second.handle_message(note_delta(None))
        self.assertEqual(self.state()["latched"], {"instruments": [], "notifications": [], "ha": ["high"]})

    # -- a crash while an alarm is live: it comes back as lost, not as nothing and not as a new alarm ----
    def live_alarm(self):
        """A bridge with the instrument in live alarm (SignalK up), as it was just before a crash."""
        first, pub = self.make()
        first._set_signalk(bridge.SIGNALK_CONNECTED)
        first.clock.now += 10
        first.handle_message(self.sog(1 * KN))
        body = self.last(pub)
        self.assertEqual((body["max"], body["na"], body["nl"], body["ids"]), ("alarm", 1, 0, ["sog"]))
        return first, body["seq"]

    def restart_after_crash(self):
        first, seq = self.live_alarm()                    # no shutdown(): kill -9
        second, pub = self.make()
        second._publish_summary(second.clock())
        return second, pub, seq

    def test_a_live_alarm_is_written_with_the_counter_while_it_is_live(self):
        first, seq = self.live_alarm()
        self.assertEqual(self.state(), {"format": 1, "seq": seq,
                                        "latched": {"instruments": [], "notifications": [], "ha": []},
                                        "live": {"instruments": ["sog"], "notifications": [], "ha": []}})

    def test_a_crash_with_a_live_alarm_restarts_it_as_lost_with_the_same_seq(self):          # case a
        second, pub, seq = self.restart_after_crash()
        body = self.last(pub)
        self.assertEqual((body["max"], body["na"], body["nl"], body["lost"], body["seq"]),
                         ("alarm", 1, 1, ["sog"], seq))
        self.assertEqual(second._alarm_seq, seq)

    def test_the_restored_alarm_is_live_again_without_a_new_seq_when_its_data_returns_in_alarm(self):   # case b
        second, pub, seq = self.restart_after_crash()
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(self.sog(1 * KN))
        body = self.last(pub)
        self.assertEqual((body["max"], body["na"], body["nl"], body["ids"], body["seq"]), ("alarm", 1, 0, ["sog"], seq))
        self.assertEqual(self.state()["live"]["instruments"], ["sog"])
        self.assertEqual(self.state()["latched"]["instruments"], [])

    def test_the_restored_alarm_clears_when_its_data_returns_without_an_alarm(self):          # case c
        second, pub, seq = self.restart_after_crash()
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(self.sog(10 * KN))
        body = self.last(pub)
        self.assertEqual((body["na"], body["nl"], body["seq"]), (0, 0, seq))
        self.assertNotEqual(body["max"], "alarm")
        self.assertEqual(self.state()["live"], {"instruments": [], "notifications": [], "ha": []})
        self.assertEqual(self.state()["latched"], {"instruments": [], "notifications": [], "ha": []})

    def test_a_new_alarm_after_the_restart_moves_the_seq_by_one(self):                          # case d
        second, pub, seq = self.restart_after_crash()
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(note_delta({"state": "alarm"}))                    # B: not the restored A
        self.assertEqual(self.last(pub)["seq"], (seq + 1) % 2 ** 32)
        second.handle_message(self.sog(1 * KN))                                  # A returns: still not new
        body = self.last(pub)
        self.assertEqual((body["seq"], body["na"], body["nl"]), ((seq + 1) % 2 ** 32, 2, 0))

    def test_a_second_crash_before_the_data_returns_still_remembers_the_alarm(self):
        second, pub, seq = self.restart_after_crash()
        self.assertEqual(self.state()["latched"]["instruments"], ["sog"])
        third, pub3 = self.make()
        third._publish_summary(third.clock())
        self.assertEqual((self.last(pub3)["lost"], self.last(pub3)["seq"]), (["sog"], seq))

    def test_a_clean_stop_with_a_live_alarm_keeps_it_lost_and_the_seq(self):                   # case e
        first, seq = self.live_alarm()
        first.shutdown()
        self.assertEqual(self.state()["latched"]["instruments"], ["sog"])
        self.assertEqual(self.state()["live"]["instruments"], [])
        second, pub = self.make()
        second._publish_summary(second.clock())
        body = self.last(pub)
        self.assertEqual((body["na"], body["nl"], body["seq"]), (1, 1, seq))

    def test_the_state_is_written_when_the_live_set_changes_and_not_on_every_tick(self):
        b, _ = self.make()
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.clock.now += 10
        b.handle_message(self.sog(10 * KN))
        with mock.patch.object(bridge.StateStore, "_write", wraps=b._store._write) as write:
            for _ in range(5):
                b._tick()
                b.clock.now += 1
            self.assertEqual(write.call_count, 0)
            b.handle_message(self.sog(1 * KN))                  # live set changes (seq moves too): one write
            self.assertEqual(write.call_count, 1)
            for _ in range(5):
                b._tick()
                b.handle_message(self.sog(1 * KN))
            self.assertEqual(write.call_count, 1)
            b.handle_message(self.sog(10 * KN))                 # live set changes back: a removal, held back
            self.assertEqual(write.call_count, 1)
            b.clock.now += bridge.STATE_MIN_WRITE_INTERVAL_S
            b._tick()                                           # ... and written once the interval has passed
            self.assertEqual(write.call_count, 2)

    def test_a_file_without_the_live_key_loads_as_before(self):                                 # case f
        old = {"format": 1, "seq": 77, "latched": {"instruments": ["sog"], "notifications": [], "ha": []}}
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump(old, handle)
        b, pub = self.make()
        b._publish_summary(b.clock())
        body = self.last(pub)
        self.assertEqual((body["seq"], body["lost"], body["nl"]), (77, ["sog"], 1))
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.clock.now += 10
        b.handle_message(self.sog(1 * KN))                       # the next change writes the new layout
        self.assertEqual(self.state()["live"], {"instruments": ["sog"], "notifications": [], "ha": []})

    def test_unknown_keys_are_ignored_and_a_malformed_live_key_is_treated_as_corrupt(self):
        newer = {"format": 1, "seq": 9, "latched": {}, "live": {"instruments": ["sog"]}, "future": {"x": 1}}
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump(newer, handle)
        b, pub = self.make()
        b._publish_summary(b.clock())
        self.assertEqual((self.last(pub)["seq"], self.last(pub)["lost"]), (9, ["sog"]))
        for live in ([], {"ha": [1]}, {"ha": "x"}, "x"):
            self.assert_ignored_and_overwritten(json.dumps({"format": 1, "seq": 1, "latched": {}, "live": live}))

    def test_an_older_bridge_reads_the_new_file(self):
        """The previous parser looked only at format, seq and latched: extra keys cannot break it."""
        first, seq = self.live_alarm()
        data = self.state()
        self.assertEqual((data["format"], data["seq"], sorted(data["latched"])),
                         (1, seq, ["ha", "instruments", "notifications"]))

    def test_ids_no_longer_configured_or_no_longer_counted_are_dropped_on_load(self):
        first, _ = self.make()
        self.alarm_everything(first)
        smaller = dict(PERSIST_CONFIG, ha={}, notifications={"anchor": dict(PERSIST_CONFIG["notifications"]["anchor"],
                                                                         alarm=False)})
        second, pub = self.make(smaller)
        second._publish_summary(second.clock())
        self.assertEqual(self.last(pub)["lost"], ["sog"])
        self.assertEqual(self.state()["latched"], {"instruments": ["sog"], "notifications": [], "ha": []})

    def test_a_missing_file_means_nothing_latched_and_a_random_seq_which_is_then_written(self):
        b, pub = self.make()
        self.assertFalse(os.path.exists(self.file))
        b._publish_summary(b.clock())
        self.assertEqual(self.last(pub)["nl"], 0)
        self.assertEqual(self.state(), {"format": 1, "seq": b._alarm_seq,
                                        "latched": {"instruments": [], "notifications": [], "ha": []},
                                        "live": {"instruments": [], "notifications": [], "ha": []}})

    def assert_ignored_and_overwritten(self, content):
        with open(self.file, "w", encoding="utf-8") as handle:
            handle.write(content)
        with self.assertLogs(bridge.LOG, "WARNING") as logs:
            b, pub = self.make()
        self.assertIn("state.json", logs.output[0])
        b._publish_summary(b.clock())
        self.assertEqual(self.last(pub)["nl"], 0)
        self.assertEqual(self.state()["seq"], b._alarm_seq)       # overwritten at the next evaluation
        self.assertEqual(self.state()["format"], 1)

    def test_a_corrupt_file_is_ignored_with_a_warning_and_overwritten(self):
        self.assert_ignored_and_overwritten("{not json")

    def test_an_unknown_format_or_invalid_content_is_ignored(self):
        for content in ('{"format":2,"seq":5,"latched":{}}', '[]', '{"format":1,"seq":-1,"latched":{}}',
                        '{"format":1,"seq":true,"latched":{}}', '{"format":1,"seq":1,"latched":{"ha":[1]}}',
                        '{"format":1,"seq":1}', '\xff'):
            self.assert_ignored_and_overwritten(content)

    def test_without_a_state_dir_one_warning_and_nothing_is_written(self):
        for state_dir in (None, ""):
            with self.assertLogs(bridge.LOG, "WARNING") as logs:
                b, pub = self.make(state_dir=state_dir)
            self.assertEqual(len(logs.output), 1)
            self.assertIn(bridge.STATE_DIR_ENV, logs.output[0])
            b._set_signalk(bridge.SIGNALK_CONNECTED)
            b._publish_summary(b.clock())
        self.assertEqual(os.listdir(self.dir), [])

    def test_an_unusable_directory_warns_once_and_runs_without_persistence(self):
        missing = os.path.join(self.dir, "nope")
        with self.assertLogs(bridge.LOG, "WARNING") as logs:
            b, pub = self.make(state_dir=missing)
        self.assertEqual(len(logs.output), 1)
        self.assertIn(bridge.STATE_DIR_ENV, logs.output[0])
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b._publish_summary(b.clock())
        self.assertFalse(os.path.exists(missing))
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            os.chmod(self.dir, 0o500)
            self.addCleanup(os.chmod, self.dir, 0o700)
            with self.assertLogs(bridge.LOG, "WARNING"):
                self.make()

    def test_a_write_failure_warns_once_and_does_not_raise(self):
        b, pub = self.make()
        with mock.patch.object(bridge.StateStore, "_write", side_effect=OSError("disk full")) as write:
            with self.assertLogs(bridge.LOG, "WARNING") as logs:
                b._publish_summary(b.clock())
                b._publish_summary(b.clock())
                b._alarm_seq += 1
                b._publish_summary(b.clock())
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(write.call_count, 2)       # retried only when the content changed

    def test_no_write_when_nothing_changed_and_one_write_when_it_did(self):
        b, pub = self.make()
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.clock.now += 10
        b._publish_summary(b.clock())
        with mock.patch.object(bridge.StateStore, "_write", wraps=b._store._write) as write:
            for _ in range(5):
                b._publish_summary(b.clock())
                b._tick()
            self.assertEqual(write.call_count, 0)
            b.handle_message(note_delta({"state": "alarm"}))         # seq moves: exactly one write
            self.assertEqual(write.call_count, 1)
            b.handle_message(note_delta({"state": "alarm"}))
            self.assertEqual(write.call_count, 1)

    # -- write-rate bound: only removals are coalesced -----------------------------
    def coalescing_bridge(self):
        """A bridge whose file already holds the live instrument alarm; returns it with the write spy's patcher."""
        b, _ = self.make()
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.clock.now += 10
        b.handle_message(self.sog(1 * KN))
        self.assertEqual(self.state()["live"]["instruments"], ["sog"])
        return b

    def test_a_removal_is_not_written_before_the_interval_and_is_written_after_it(self):
        b = self.coalescing_bridge()
        seq = b._alarm_seq
        with mock.patch.object(bridge.StateStore, "_write", wraps=b._store._write) as write:
            b.handle_message(self.sog(10 * KN))                 # the alarm clears: removal only
            self.assertEqual(write.call_count, 0)
            self.assertEqual(self.state()["live"]["instruments"], ["sog"])
            b.clock.now += bridge.STATE_MIN_WRITE_INTERVAL_S - 1
            b._tick()
            self.assertEqual(write.call_count, 0)
            b.clock.now += 2
            b._tick()
            self.assertEqual(write.call_count, 1)
            b._tick()
            b.clock.now += 1
            b._tick()
            self.assertEqual(write.call_count, 1)
        self.assertEqual(self.state()["live"]["instruments"], [])
        self.assertEqual(self.state()["seq"], seq)

    def test_a_new_id_during_a_pending_removal_writes_at_once_and_the_file_equals_the_state(self):
        b = self.coalescing_bridge()
        b.has.source_state(True, b.clock())
        b.handle_message(self.sog(10 * KN))                     # pending removal of sog
        self.assertEqual(self.state()["live"]["instruments"], ["sog"])
        b.has.set_state("binary_sensor.high_water", "HIGH", "t", b.clock())     # a new id
        b._publish_summary(b.clock())
        data = self.state()
        self.assertEqual(data["live"], {"instruments": [], "notifications": [], "ha": ["high"]})
        self.assertEqual(data["seq"], b._alarm_seq)

    def test_a_seq_increase_writes_at_once(self):
        b = self.coalescing_bridge()
        b.handle_message(self.sog(10 * KN))                     # pending removal
        before = self.state()["seq"]
        b.handle_message(self.sog(1 * KN))                      # the same id re-appears: seq moves
        self.assertNotEqual(b._alarm_seq, before)
        self.assertEqual(self.state()["seq"], b._alarm_seq)

    def test_shutdown_flushes_a_pending_removal(self):
        b = self.coalescing_bridge()
        b.handle_message(self.sog(10 * KN))
        self.assertEqual(self.state()["live"]["instruments"], ["sog"])
        b.shutdown()
        self.assertEqual(self.state()["live"]["instruments"], [])

    def test_ten_oscillations_in_one_interval_write_the_ten_rising_crossings_and_one_removal(self):
        b, _ = self.make()
        b._set_signalk(bridge.SIGNALK_CONNECTED)
        b.clock.now += 10
        b.handle_message(self.sog(10 * KN))                     # the initial file
        with mock.patch.object(bridge.StateStore, "_write", wraps=b._store._write) as write:
            for _ in range(10):
                b.handle_message(self.sog(1 * KN))              # rising: seq moves, written at once
                b.handle_message(self.sog(10 * KN))             # falling: coalesced
            self.assertEqual(write.call_count, 10)
            b.clock.now += bridge.STATE_MIN_WRITE_INTERVAL_S + 1
            b._tick()
            self.assertEqual(write.call_count, 11)
        self.assertEqual(self.state()["live"]["instruments"], [])

    def test_a_crash_with_a_pending_removal_restores_the_cleared_alarm_as_lost_and_the_next_reading_clears_it(self):
        b = self.coalescing_bridge()
        seq = b._alarm_seq
        b.handle_message(self.sog(10 * KN))                     # cleared in memory, still in the file; then kill -9
        second, pub = self.make()
        second._publish_summary(second.clock())
        body = self.last(pub)
        self.assertEqual((body["max"], body["nl"], body["lost"], body["seq"]), ("alarm", 1, ["sog"], seq))
        second._set_signalk(bridge.SIGNALK_CONNECTED)
        second.clock.now += 10
        second.handle_message(self.sog(10 * KN))                # the first non-alarm reading
        self.assertEqual(self.last(pub).get("seq"), seq)
        self.assertEqual(self.last(pub).get("nl", 0), 0)
        self.assertEqual(second._alarm_seq, seq)

    def test_the_file_is_private_and_no_temporary_file_is_left(self):
        b, _ = self.make()
        b._publish_summary(b.clock())
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ["state.json"])
        b._alarm_seq += 1
        b._publish_summary(b.clock())
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ["state.json"])

    def test_main_reads_the_state_dir_from_the_environment(self):
        captured = {}

        class Capture:
            def __init__(self, *args, **kwargs):
                captured.update(kwargs)

            def run(self, stop):
                pass

        env = dict(SettingsAndConfigTests.ENV, **{bridge.STATE_DIR_ENV: self.dir})
        with mock.patch.object(bridge, "Bridge", Capture), mock.patch.object(bridge, "MqttPublisher"), \
                mock.patch.object(bridge, "load_config", return_value=PERSIST_CONFIG), \
                mock.patch.object(bridge, "websocket_connector"), mock.patch.object(bridge, "make_ha_client"), \
                mock.patch.dict(sys.modules, {"paho": mock.MagicMock(), "paho.mqtt": mock.MagicMock(),
                                              "paho.mqtt.client": mock.MagicMock()}), \
                mock.patch.object(bridge.signal, "signal"):
            self.assertEqual(bridge.main(env), 0)
        self.assertEqual(captured["state_dir"], self.dir)


class BridgeLoopTests(unittest.TestCase):
    def test_startup_publishes_status_and_missing_instruments(self):
        pub = Harness([]).run()
        self.assertTrue(pub.started)
        self.assertEqual(pub.on(STATUS)[:2], [("", True), ("online", False)])
        self.assertEqual(pub.on(SIGNALK)[0], ("disconnected", True))
        self.assertEqual(pub.states(SOG_TOPIC)[0], "missing")
        self.assertTrue(all(retain for t, _, retain, _ in pub.sent if t != STATUS))

    def test_signalk_transitions_and_subscribe_frame(self):
        h = Harness([[("idle",), ("close",)]])
        pub = h.run()
        seen = []
        for payload, _ in pub.on(SIGNALK):  # collapse repeats into transitions
            if not seen or seen[-1] != payload:
                seen.append(payload)
        self.assertEqual(seen, ["disconnected", "connected", "disconnected"])
        frame = json.loads(h.sources[0].sent[0])
        self.assertEqual(frame["context"], "vessels.self")
        self.assertEqual(frame["subscribe"][0]["path"], SOG)
        self.assertTrue(h.sources[0].closed)

    def test_delta_publishes_converted_value(self):
        hello = json.dumps({"name": "signalk-server", "self": "vessels.urn:mrn:test:1"})
        h = Harness([[("msg", hello), ("msg", delta(10 * KN, "urn:mrn:test:1")), ("idle",)]])
        pub = h.run()
        ok = [json.loads(p) for p, _ in pub.on(SOG_TOPIC) if json.loads(p)["st"] == "ok"]
        self.assertEqual(len(ok), 1)
        self.assertEqual((ok[0]["v"], ok[0]["u"]), (10.0, "kn"))
        self.assertEqual(h.bridge.self_urn, "vessels.urn:mrn:test:1")

    def test_foreign_vessel_and_garbage_are_ignored(self):
        other = delta(5, "urn:mrn:other")
        h = Harness([[("msg", "not json"), ("msg", "[]"), ("msg", other), ("idle",)]])
        h.bridge.self_urn = "urn:mrn:mine"
        pub = h.run()
        self.assertNotIn("ok", pub.states(SOG_TOPIC))

    def test_heartbeat_republishes_unchanged_value(self):
        script = [("msg", delta(10 * KN))] + [("idle",)] * 14
        pub = Harness([script]).run()
        oks = [p for p, _ in pub.on(SOG_TOPIC) if json.loads(p)["st"] == "ok"]
        self.assertGreaterEqual(len(oks), 2)

    def test_disconnect_makes_instrument_stale_at_once(self):
        # Value arrives, SignalK drops: the instrument is stale immediately, not after
        # stale_after_s (10 s), and stays stale while reconnects keep failing.
        h = Harness([[("msg", delta(10 * KN)), ("close",)]] + [ConnectionError("down")] * 30)
        pub = h.run()
        self.assertIn("stale", pub.states(SOG_TOPIC))
        stale = [json.loads(p) for p, _ in pub.on(SOG_TOPIC) if json.loads(p)["st"] == "stale"][0]
        self.assertIsNone(stale["v"])
        self.assertLess(stale["age"], 2)   # published at the disconnect, not at the staleness threshold
        self.assertEqual(pub.states(SOG_TOPIC)[:2], ["missing", "ok"])
        self.assertEqual(set(pub.states(SOG_TOPIC)[2:]), {"stale"})
        payloads = [p for p, _ in pub.on(SIGNALK)]
        self.assertEqual(payloads[payloads.index("connected") + 1], "disconnected")

    def test_backoff_doubles_with_cap(self):
        h = Harness([ConnectionError("down")] * 8)
        h.run()
        # rng=0.5 gives a jitter factor of exactly 1.0.
        gaps = [round(b - a) for a, b in zip(h.attempt_times, h.attempt_times[1:])]
        self.assertEqual(gaps[:7], [1, 2, 4, 8, 16, 30, 30])
        self.assertLessEqual(max(h.waits), 1.0)  # ticks keep running while backing off

    def test_backoff_resets_after_stable_connection(self):
        long_session = [("idle",)] * 12 + [("close",)]
        h = Harness([ConnectionError("a"), ConnectionError("b"), long_session,
                     ConnectionError("c")])
        h.run()
        gaps = [round(b - a) for a, b in zip(h.attempt_times, h.attempt_times[1:])]
        self.assertEqual((gaps[0], gaps[1]), (1, 2))
        self.assertEqual(gaps[3], 1)  # after the stable session the delay restarts at 1 s

    def test_one_bad_message_does_not_drop_the_connection(self):
        h = Harness([[("msg", delta(5 * KN)), ("msg", delta(6 * KN, ts="2026-01-01T00:00:01.000Z")),
                      ("msg", delta(7 * KN, ts="2026-01-01T00:00:02.000Z")), ("idle",)]])
        calls = []
        real = h.bridge.handle_message

        def flaky(message):
            calls.append(message)
            if len(calls) == 2:
                raise RuntimeError("boom")
            return real(message)
        h.bridge.handle_message = flaky
        with self.assertLogs(bridge.LOG, "WARNING") as logs:
            pub = h.run()
        self.assertEqual(len(h.sources), 1)  # no reconnect
        self.assertEqual(len(calls), 3)  # the message after the failing one was still processed
        self.assertEqual(sum("dropped an unprocessable" in line for line in logs.output), 1)
        self.assertNotIn("stream error", " ".join(logs.output))
        oks = [json.loads(p)["v"] for p, _ in pub.on(SOG_TOPIC) if json.loads(p)["st"] == "ok"]
        self.assertIn(7.0, oks)

    def test_bad_message_logging_is_rate_limited_with_a_suppressed_count(self):
        h = Harness([])
        h.bridge.handle_message = mock.Mock(side_effect=ValueError("bad"))
        with self.assertLogs(bridge.LOG, "WARNING") as logs:
            for _ in range(5):
                h.bridge._handle_safely("x")
            self.assertEqual(len(logs.output), 1)
            h.clock.now += bridge.MESSAGE_ERROR_LOG_INTERVAL_S
            h.bridge._handle_safely("x")
        self.assertEqual(len(logs.output), 2)
        self.assertIn("4 similar error(s) suppressed", logs.output[1])

    def test_mqtt_client_queue_is_bounded(self):
        created = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                created.append(self)
                self.calls = []

            def __getattr__(self, name):
                def record(*args, **kwargs):
                    self.calls.append((name, args, kwargs))
                return record

        fake_mqtt = mock.Mock()
        fake_mqtt.Client = FakeClient
        fake_pkg = mock.Mock(client=fake_mqtt)
        settings = bridge.load_settings({
            "SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_CONFIG": "/x",
            "DISPLAYS_BRIDGE_MQTT_USERNAME": "u", "DISPLAYS_BRIDGE_MQTT_PASSWORD": "p"})
        with mock.patch.dict(sys.modules, {"paho": mock.Mock(mqtt=fake_pkg),
                                           "paho.mqtt": fake_pkg,
                                           "paho.mqtt.client": fake_mqtt}):
            bridge.MqttPublisher(settings).start(lambda: None)
        names = [name for name, _, _ in created[0].calls]
        self.assertIn("max_queued_messages_set", names)
        call = next(c for c in created[0].calls if c[0] == "max_queued_messages_set")
        self.assertEqual(call[1], (bridge.MQTT_MAX_QUEUED_MESSAGES,))
        self.assertEqual(bridge.MQTT_MAX_QUEUED_MESSAGES, 1000)

    def test_mqtt_retained_publish_after_connect_is_drained_by_owner_worker(self):
        settings = bridge.load_settings({
            "SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_CONFIG": "/x",
            "DISPLAYS_BRIDGE_MQTT_USERNAME": "u", "DISPLAYS_BRIDGE_MQTT_PASSWORD": "p"})
        publisher = bridge.MqttPublisher(settings)
        published = []
        ready = threading.Event()

        class Info:
            def __init__(self, mid): self.mid = mid

        class Client:
            def publish(self, topic, payload, qos, retain):
                published.append((topic, payload, qos, retain))
                return Info(len(published))
            def disconnect(self): pass
            def loop_stop(self): pass
            def disconnect(self): pass
            def loop_stop(self): pass

        publisher._client = Client()
        publisher._worker = threading.Thread(target=publisher._run, daemon=True)
        publisher._worker.start()
        publisher._event("connect", ready.set)
        self.assertTrue(ready.wait(1))
        publisher.publish("status", "online", True, qos=0)
        for _ in range(100):
            if published:
                break
            time.sleep(0.01)
        publisher.stop()
        self.assertEqual(published, [("status", "online", 0, True)])

    def test_mqtt_retained_updates_coalesce_while_qos1_is_outstanding(self):
        settings = bridge.load_settings({
            "SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_CONFIG": "/x",
            "DISPLAYS_BRIDGE_MQTT_USERNAME": "u", "DISPLAYS_BRIDGE_MQTT_PASSWORD": "p"})
        publisher = bridge.MqttPublisher(settings)
        published = []
        class Info:
            def __init__(self, mid): self.mid = mid
        class Client:
            def publish(self, topic, payload, qos, retain):
                published.append((topic, payload, qos, retain))
                return Info(len(published))
            def disconnect(self): pass
            def loop_stop(self): pass
        publisher._client = Client()
        publisher._connected = True
        publisher._worker = threading.Thread(target=publisher._run, daemon=True)
        publisher._worker.start()
        publisher.publish("status", "one", True, qos=1)
        for _ in range(100):
            if published:
                break
            time.sleep(0.01)
        publisher.publish("status", "two", True, qos=1)
        publisher.publish("status", "three", True, qos=1)
        self.assertEqual(published, [("status", "one", 1, True)])
        publisher._event("ack", 1)
        for _ in range(100):
            if len(published) == 2:
                break
            time.sleep(0.01)
        publisher.stop()
        self.assertEqual(published[-1], ("status", "three", 1, True))

    def test_mqtt_reconnect_republishes_online_and_signalk_state(self):
        h = Harness([])
        h.bridge.signalk_state = "connected"
        h.bridge.on_mqtt_connected()
        tail = [m[:3] for m in h.publisher.sent[-4:]]
        self.assertEqual(tail[0], (STATUS, "", True))
        self.assertEqual(tail[1], (STATUS, "online", False))
        self.assertEqual(tail[2][0:1] + tail[2][2:], (SERVICE, True))
        self.assertEqual(json.loads(tail[2][1])["state"], "online")
        self.assertEqual(tail[3], (SIGNALK, "connected", True))

    def test_status_is_a_non_retained_heartbeat_never_a_retained_online(self):
        h = Harness([[("idle",)] * 30])
        pub = h.run()
        for topic, payload, retain, qos in pub.sent:
            if topic == STATUS and retain:
                self.assertEqual(payload, "")         # only the legacy delete is retained
            if topic == STATUS and payload in ("online", "offline"):
                self.assertEqual((retain, qos), (False, 0))
        onlines = [i for i, (t, p, *_r) in enumerate(pub.sent) if t == STATUS and p == "online"]
        self.assertGreaterEqual(len(onlines), 3)         # on connect, then every heartbeat_s
        self.assertEqual(pub.sent[onlines[0] - 1][:3], (STATUS, "", True))   # the delete comes first
        self.assertEqual(sum(1 for t, p, *_r in pub.sent if t == STATUS and p == ""), 1)

    def test_online_repeats_every_heartbeat_only_while_connected(self):
        h = Harness([[]])
        h.run()
        pub, clock = h.publisher, h.clock
        pub.sent.clear()
        h.bridge._alive_sent = clock.now
        for _ in range(3):
            clock.now += CONFIG["heartbeat_s"]
            h.bridge._next_tick = 0
            h.bridge._tick()
        self.assertEqual(len(pub.on(STATUS)), 3)
        clock.now += CONFIG["heartbeat_s"] - 1                    # not due yet
        h.bridge._next_tick = 0
        h.bridge._tick()
        self.assertEqual(len(pub.on(STATUS)), 3)
        pub.connected = False                                     # broker down: nothing is published
        pub.sent.clear()
        clock.now += 10 * CONFIG["heartbeat_s"]
        h.bridge._next_tick = 0
        h.bridge._tick()
        self.assertEqual(pub.on(STATUS), [])
        self.assertEqual(pub.on(SERVICE), [])
        pub.connected = True                                      # reconnect: at once, delete first
        pub.on_connect()
        self.assertEqual(pub.on(STATUS), [("", True), ("online", False)])

    def test_service_record_is_retained_online_with_a_timestamp_then_offline(self):
        h = Harness([[("idle",), ("call", lambda: h.stop.set()), ("idle",)]])
        pub = h.run()
        records = [(json.loads(p), r) for p, r in pub.on(SERVICE)]
        self.assertTrue(all(r for _, r in records))
        self.assertEqual(records[0][0]["state"], "online")
        self.assertRegex(records[0][0]["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(records[-1][0]["state"], "offline")
        self.assertEqual({q for t, _, _, q in pub.sent if t == SERVICE}, {1})
        # the offline pair is the last thing published, in this order
        self.assertEqual([m[0] for m in pub.sent[-2:]], [SERVICE, STATUS])

    def test_mqtt_will_is_a_non_retained_offline_on_the_status_topic(self):
        created = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                created.append(self)
                self.calls = []

            def __getattr__(self, name):
                def record(*args, **kwargs):
                    self.calls.append((name, args, kwargs))
                return record

        fake_mqtt = mock.Mock()
        fake_mqtt.Client = FakeClient
        fake_pkg = mock.Mock(client=fake_mqtt)
        settings = bridge.load_settings({
            "SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_CONFIG": "/x",
            "DISPLAYS_BRIDGE_MQTT_USERNAME": "u", "DISPLAYS_BRIDGE_MQTT_PASSWORD": "p"})
        with mock.patch.dict(sys.modules, {"paho": mock.Mock(mqtt=fake_pkg),
                                           "paho.mqtt": fake_pkg,
                                           "paho.mqtt.client": fake_mqtt}):
            bridge.MqttPublisher(settings).start(lambda: None)
        will = next(c for c in created[0].calls if c[0] == "will_set")
        self.assertEqual(will[1], (STATUS, "offline"))
        self.assertEqual((will[2]["qos"], will[2]["retain"]), (0, False))

    def test_publisher_delete_precedes_online_and_is_never_cached_or_replayed(self):
        settings = bridge.load_settings({
            "SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_CONFIG": "/x",
            "DISPLAYS_BRIDGE_MQTT_USERNAME": "u", "DISPLAYS_BRIDGE_MQTT_PASSWORD": "p"})
        publisher = bridge.MqttPublisher(settings)
        published = []

        class Info:
            rc = 0

            def __init__(self, mid): self.mid = mid

        class Client:
            def publish(self, topic, payload, qos, retain):
                published.append((topic, payload, qos, retain))
                return Info(len(published))
            def disconnect(self): pass
            def loop_stop(self): pass

        publisher._client = Client()
        publisher._worker = threading.Thread(target=publisher._run, daemon=True)
        publisher._worker.start()
        b = bridge.Bridge(CONFIG, publisher, lambda: None)

        def connect():
            ready = threading.Event()
            publisher._event("connect", lambda: (b.on_mqtt_connected(), ready.set()))
            self.assertTrue(ready.wait(1))
            for _ in range(100):
                if any(m[0] == SERVICE for m in published) and len(published) >= 4:
                    break
                time.sleep(0.01)

        connect()
        publisher._event("disconnect", None)
        # a heartbeat queued behind the outage must not be replayed later as a fresh "online"
        publisher.publish(STATUS, "online", False, qos=0)
        time.sleep(0.1)
        published.append(("--reconnect--", "", 0, False))
        connect()
        publisher.stop()
        first, second = published[:published.index(("--reconnect--", "", 0, False))], \
            published[published.index(("--reconnect--", "", 0, False)) + 1:]
        for wire in (first, second):
            status = [m for m in wire if m[0] == STATUS]
            self.assertEqual(status[0], (STATUS, "", 1, True))
            self.assertEqual(status[1], (STATUS, "online", 0, False))
            self.assertEqual(len(status), 2)
            self.assertFalse([m for m in status if m[3] and m[1]])        # never a retained non-empty value
        self.assertNotIn(STATUS, publisher._retained)
        self.assertNotIn(STATUS, publisher._retained_mailbox)

    def test_sigterm_path_publishes_offline_and_stops_publisher(self):
        h = Harness([[("idle",), ("call", lambda: h.stop.set()), ("idle",)]])
        pub = h.run()
        self.assertEqual(pub.on(STATUS)[-1], ("offline", False))
        self.assertEqual(pub.on(SIGNALK)[-1], ("disconnected", True))
        self.assertTrue(pub.stopped)
        self.assertTrue(h.sources[0].closed)

    def test_stop_during_backoff_is_prompt(self):
        h = Harness([ConnectionError("down")])
        h.stop.set()
        pub = h.run()
        self.assertEqual(pub.on(STATUS)[-1], ("offline", False))
        self.assertTrue(pub.stopped)


class SettingsAndConfigTests(unittest.TestCase):
    ENV = {"DISPLAYS_CONFIG": "/x/displays.json", "SIGNALK_URL": "http://127.0.0.1:3000",
           "DISPLAYS_BRIDGE_MQTT_USERNAME": "vesselstack-bridge",
           "DISPLAYS_BRIDGE_MQTT_PASSWORD": "pw-secret-value"}

    def test_defaults_and_validation(self):
        s = bridge.load_settings(self.ENV)
        self.assertEqual((s.mqtt_host, s.mqtt_port, s.signalk_token), ("127.0.0.1", 1883, ""))
        for key in ("DISPLAYS_CONFIG", "SIGNALK_URL", "DISPLAYS_BRIDGE_MQTT_PASSWORD"):
            with self.assertRaises(bridge.SettingsError):
                bridge.load_settings({k: v for k, v in self.ENV.items() if k != key})
        with self.assertRaises(bridge.SettingsError):
            bridge.load_settings({**self.ENV, "MQTT_PORT": "99999"})
        with self.assertRaises(bridge.SettingsError):
            bridge.load_settings({**self.ENV, "SIGNALK_URL": "http://user" + ":pw@host:3000"})

    def test_token_header_only_when_configured(self):
        self.assertEqual(bridge.signalk_headers(""), {})
        self.assertEqual(bridge.signalk_headers("tok-123"), {"Authorization": "Bearer tok-123"})
        s = bridge.load_settings({**self.ENV, "DISPLAYS_SIGNALK_TOKEN": "  tok-123 "})
        self.assertEqual(s.signalk_token, "tok-123")

    def test_load_config_accepts_example_and_rejects_bad_files(self):
        config = bridge.load_config(str(ROOT / "displays" / "displays.example.json"))
        self.assertIn("sog", config["instruments"])
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "displays.json"
            bad.write_text('{"schema": 1}')
            with self.assertRaisesRegex(ValueError, "invalid"):
                bridge.load_config(str(bad))
            bad.write_text("{not json")
            with self.assertRaisesRegex(ValueError, "cannot read"):
                bridge.load_config(str(bad))
            with self.assertRaisesRegex(ValueError, "cannot read"):
                bridge.load_config(str(Path(directory) / "missing.json"))
            seeded = json.loads((ROOT / "displays" / "displays.example.json").read_text())
            seeded["instruments"], seeded["displays"] = {}, {}
            bad.write_text(json.dumps(seeded))
            with self.assertRaisesRegex(ValueError, "no instruments"):
                bridge.load_config(str(bad))

    def test_seeded_instruments_only_config_is_valid(self):
        seeded = json.loads((ROOT / "displays" / "displays.example.json").read_text())
        seeded["displays"] = {}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "displays.json"
            path.write_text(json.dumps(seeded))
            self.assertEqual(len(bridge.load_config(str(path))["instruments"]), 4)

    def test_main_invalid_config_exits_nonzero_with_clear_log_and_no_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "displays.json"
            path.write_text('{"schema": 1}')
            env = {**self.ENV, "DISPLAYS_CONFIG": str(path),
                   "DISPLAYS_SIGNALK_TOKEN": "tok-very-secret"}
            with self.assertLogs("vesselstack.displays.bridge", level="INFO") as logs:
                code = bridge.main(env)
        self.assertEqual(code, bridge.EXIT_CONFIG)
        text = "\n".join(logs.output)
        self.assertIn("invalid displays configuration", text)
        for secret in ("pw-secret-value", "tok-very-secret"):
            self.assertNotIn(secret, text)

    def test_main_invalid_settings_exits_nonzero(self):
        with self.assertLogs("vesselstack.displays.bridge", level="ERROR") as logs:
            self.assertEqual(bridge.main({}), bridge.EXIT_CONFIG)
        self.assertIn("SIGNALK_URL is required", "\n".join(logs.output))

    def test_script_exits_2_on_invalid_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "displays.json"
            path.write_text("{}")
            env = {**self.ENV, "DISPLAYS_CONFIG": str(path), "PATH": os.environ.get("PATH", "")}
            result = subprocess.run([sys.executable, "-I", str(ROOT / "displays" / "bridge.py")],
                                    env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid displays configuration", result.stderr)
        self.assertNotIn("pw-secret-value", result.stderr + result.stdout)

    def test_redacting_filter_masks_secrets(self):
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(bridge.RedactingFilter(["tok-abc", ""]))
        log = logging.getLogger("vesselstack.test.redact")
        log.addHandler(handler)
        log.propagate = False
        log.warning("failed with %s in header", "Bearer tok-abc")
        log.removeHandler(handler)
        self.assertNotIn("tok-abc", stream.getvalue())
        self.assertIn("Bearer ***", stream.getvalue())

    def test_loop_logs_never_contain_secrets(self):
        secret = "tok-in-error"
        h = Harness([ConnectionError(f"rejected Bearer {secret}")])
        handler_stream = StringIO()
        handler = logging.StreamHandler(handler_stream)
        handler.addFilter(bridge.RedactingFilter([secret]))
        bridge.LOG.addHandler(handler)
        bridge.LOG.setLevel(logging.INFO)
        try:
            h.run()
        finally:
            bridge.LOG.removeHandler(handler)
        self.assertIn("SignalK connection failed", handler_stream.getvalue())
        self.assertNotIn(secret, handler_stream.getvalue())


class BridgeEnvTests(unittest.TestCase):
    def test_env_line_escaping(self):
        self.assertEqual(displayctl.systemd_env_line("K", 'a"b\\c$d%e'), 'K="a\\"b\\\\c$d%e"\n')
        with self.assertRaises(ValueError):
            displayctl.systemd_env_line("K", "a\nb")

    @staticmethod
    def systemd_unquote(line):
        """systemd.exec(5) double-quoted EnvironmentFile value: backslash escapes the
        next character (\\ and \" are the only ones the renderer emits); no $ or %
        expansion; a bare quote ends the value."""
        key, raw = line.split("=", 1)
        assert raw.startswith('"') and raw.endswith('"') and len(raw) >= 2, raw
        body, out, i = raw[1:-1], [], 0
        while i < len(body):
            ch = body[i]
            if ch == "\\":
                out.append(body[i + 1])
                i += 2
                continue
            assert ch != '"', f"unescaped quote in {raw!r}"
            out.append(ch)
            i += 1
        return key, "".join(out)

    def test_env_line_survives_a_systemd_style_parse(self):
        tokens = ['a$b`c"d\\e\'f#g;h%i j  k', " lead and trail ", "$HOME ${PATH} %h %n \\n \\x41 \\$",
                  "\\", '"', "'", "#start", 'x\\"y', "\\\\", "trail\\"]
        for token in tokens:
            key, value = self.systemd_unquote(displayctl.systemd_env_line("T", token).rstrip("\n"))
            self.assertEqual((key, value), ("T", token))
        for bad in ("a\tb", "a\x7fb", "a\0b"):
            with self.assertRaises(ValueError):
                displayctl.systemd_env_line("T", bad)

    def run_cmd(self, root, output, env):
        args = displayctl.build_parser().parse_args(
            ["bridge-env", "--root", str(root), "--output", str(output)])
        out, err = StringIO(), StringIO()
        with mock.patch.dict(os.environ, env, clear=False), \
                redirect_stdout(out), redirect_stderr(err):
            code = args.func(args)
        return code, out.getvalue(), err.getvalue()

    def test_bridge_env_file_content_and_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config" / "displays.secrets.json").write_text(json.dumps(
                {"schema": 1, "bridge": {"mqtt_password": 'pa"ss'}, "displays": {}}))
            output = root / "config" / "displays-bridge.env"
            code, out, err = self.run_cmd(root, output, {
                "SIGNALK_URL": "http://127.0.0.1:3000", "MQTT_PORT": "1884",
                "DISPLAYS_BRIDGE_MQTT_USERNAME": "vesselstack-bridge",
                "DISPLAYS_SIGNALK_TOKEN": "tok"})
            self.assertEqual(code, 0, err)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            text = output.read_text()
            self.assertIn(f'DISPLAYS_CONFIG="{root}/config/displays.json"\n', text)
            self.assertIn('MQTT_HOST="127.0.0.1"\n', text)
            self.assertIn('MQTT_PORT="1884"\n', text)
            self.assertIn('DISPLAYS_BRIDGE_MQTT_PASSWORD="pa\\"ss"\n', text)
            self.assertIn('DISPLAYS_SIGNALK_TOKEN="tok"\n', text)
            self.assertNotIn("pa\"ss", out + err)
            # The file round-trips through the bridge's own settings loader.
            values = {}
            for line in text.splitlines():
                key, raw = line.split("=", 1)
                values[key] = json.loads(raw)
            self.assertEqual(bridge.load_settings(values).mqtt_password, 'pa"ss')

    def test_bridge_env_carries_boat_timezone_only_when_set(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config" / "displays.secrets.json").write_text(json.dumps(
                {"schema": 1, "bridge": {"mqtt_password": "pw"}, "displays": {}}))
            output = root / "config" / "displays-bridge.env"
            env = {"SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_BRIDGE_MQTT_USERNAME": "vesselstack-bridge"}
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BOAT_TIMEZONE", None)
                code, _, err = self.run_cmd(root, output, env)
                self.assertEqual(code, 0, err)
                self.assertNotIn("BOAT_TIMEZONE", output.read_text())
                code, _, err = self.run_cmd(root, output, {**env, "BOAT_TIMEZONE": "Europe/Oslo"})
            self.assertEqual(code, 0, err)
            self.assertIn('BOAT_TIMEZONE="Europe/Oslo"\n', output.read_text())

    def test_bridge_env_carries_the_ha_token_and_url_only_when_a_token_is_set(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config" / "displays.secrets.json").write_text(json.dumps(
                {"schema": 1, "bridge": {"mqtt_password": "pw"}, "displays": {}}))
            output = root / "config" / "displays-bridge.env"
            env = {"SIGNALK_URL": "http://127.0.0.1:3000", "DISPLAYS_BRIDGE_MQTT_USERNAME": "vesselstack-bridge"}
            code, out, err = self.run_cmd(root, output, env)
            self.assertEqual(code, 0, err)
            self.assertNotIn("HOME_ASSISTANT", output.read_text())
            self.assertNotIn("DISPLAYS_HA_TOKEN", output.read_text())
            code, out, err = self.run_cmd(root, output, {**env, "DISPLAYS_HA_TOKEN": 'ha"tok\\x',
                                                         "HOME_ASSISTANT_URL": "http://ha.local:8123"})
            self.assertEqual(code, 0, err)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            text = output.read_text()
            self.assertIn('DISPLAYS_HA_TOKEN="ha\\"tok\\\\x"\n', text)
            self.assertIn('HOME_ASSISTANT_URL="http://ha.local:8123"\n', text)
            self.assertNotIn("ha\"tok", out + err)
            values = {}
            for line in text.splitlines():
                key, raw = line.split("=", 1)
                values[key] = json.loads(raw)
            settings = bridge.load_settings(values)
            self.assertEqual((settings.ha_token, settings.ha_url), ('ha"tok\\x', "http://ha.local:8123"))
            # no URL given: the stack default, same as everywhere else
            code, _, err = self.run_cmd(root, output, {**env, "DISPLAYS_HA_TOKEN": "tok"})
            self.assertEqual(code, 0, err)
            self.assertIn('HOME_ASSISTANT_URL="http://127.0.0.1:8123"\n', output.read_text())
            # control characters in the token are refused and the old file is kept
            before = output.read_text()
            code, _, err = self.run_cmd(root, output, {**env, "DISPLAYS_HA_TOKEN": "bad\ntoken"})
            self.assertEqual(code, 1)
            self.assertIn("control characters", err)
            self.assertNotIn("bad", err.replace("bridge-env failed", ""))
            self.assertEqual(output.read_text(), before)

    def test_bridge_env_requires_a_generated_password(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            output = root / "config" / "displays-bridge.env"
            code, _, err = self.run_cmd(root, output, {})
            self.assertEqual(code, 1)
            self.assertIn("bridge-env failed", err)
            self.assertFalse(output.exists())


CLOCK_TOPIC = topics.BRIDGE_CLOCK_TOPIC
HEADER_CONFIG = dict(CONFIG, displays={"helm": {"ui": {"header": True}}})
SCHEDULE_CONFIG = dict(CONFIG, displays={"helm": {"ui": {"night": "schedule"}}},
                       night_schedule={"start": "21:30", "end": "06:15"})


class FakeLocal:
    """A local wall clock the test can move; naive datetimes are fine for strftime."""

    def __init__(self, hour, minute):
        self.value = datetime(2026, 10, 25, hour, minute, 30)

    def __call__(self):
        return self.value


class ClockBridgeTests(unittest.TestCase):
    def run_bridge(self, config, local, script):
        h = Harness([script], config)
        h.bridge._local = local
        h.bridge._wall = lambda: datetime(2026, 10, 25, 21, 5, 30, tzinfo=timezone.utc)
        return h.run()

    def clocks(self, pub):
        return [(json.loads(p), r) for t, p, r, _ in pub.sent if t == CLOCK_TOPIC]

    def test_nothing_is_published_when_no_display_needs_it(self):
        pub = self.run_bridge(CONFIG, FakeLocal(14, 5), [("idle",)] * 8 + [("close",)])
        self.assertEqual(self.clocks(pub), [])
        pub = self.run_bridge(dict(CONFIG, displays={"helm": {"ui": {"night": "manual", "swipe": True}}}),
                              FakeLocal(14, 5), [("idle",)] * 3 + [("close",)])
        self.assertEqual(self.clocks(pub), [])

    def test_payload_shape_retained_and_exact_keys(self):
        pub = self.run_bridge(HEADER_CONFIG, FakeLocal(14, 5), [("idle",)] * 2 + [("close",)])
        body, retain = self.clocks(pub)[0]
        self.assertTrue(retain)
        self.assertEqual(list(body), ["hm", "night", "ts"])
        self.assertEqual(body, {"hm": "14:05", "night": False, "ts": "2026-10-25T21:05:30Z"})
        qos = [q for t, _, _, q in pub.sent if t == CLOCK_TOPIC]
        self.assertTrue(all(q == 1 for q in qos))

    def test_published_on_connect_and_republished_each_heartbeat_not_each_tick(self):
        pub = self.run_bridge(HEADER_CONFIG, FakeLocal(14, 5), [("idle",)] * 14 + [("close",)])
        count = len(self.clocks(pub))
        self.assertGreaterEqual(count, 3)   # connect, then about every 5 s
        self.assertLess(count, 8)

    def test_minute_change_publishes_at_once(self):
        local = FakeLocal(14, 5)
        steps = [("idle",), ("call", lambda: setattr(local, "value", datetime(2026, 10, 25, 14, 6, 0))),
                 ("idle",), ("close",)]
        pub = self.run_bridge(HEADER_CONFIG, local, steps)
        self.assertEqual([b["hm"] for b, _ in self.clocks(pub)][0], "14:05")
        self.assertIn("14:06", [b["hm"] for b, _ in self.clocks(pub)])
        self.assertLess(len(self.clocks(pub)), 6)

    def test_night_flag_follows_the_schedule_across_midnight(self):
        for hour, minute, expected in ((22, 0, True), (3, 0, True), (6, 14, True), (6, 15, False),
                                       (12, 0, False), (21, 29, False), (21, 30, True)):
            pub = self.run_bridge(SCHEDULE_CONFIG, FakeLocal(hour, minute), [("idle",), ("close",)])
            self.assertEqual(self.clocks(pub)[0][0]["night"], expected, (hour, minute))

    def test_night_is_false_without_a_schedule(self):
        pub = self.run_bridge(HEADER_CONFIG, FakeLocal(2, 0), [("idle",), ("close",)])
        self.assertFalse(self.clocks(pub)[0][0]["night"])


class LocalTimeSourceTests(unittest.TestCase):
    def test_boat_timezone_is_used_when_known(self):
        try:
            import zoneinfo
            zoneinfo.ZoneInfo("Europe/Oslo")
        except Exception:
            self.skipTest("no tz database on this machine")
        now = bridge.local_time_source("Europe/Oslo")()
        self.assertEqual(now.tzinfo.key, "Europe/Oslo")

    def test_unknown_zone_falls_back_to_the_system_zone_with_a_warning(self):
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING") as logs:
            now = bridge.local_time_source("Mars/Olympus")()
        self.assertIsNotNone(now.tzinfo)
        self.assertIn("unusable", "\n".join(logs.output))

    def test_system_zone_when_unset(self):
        self.assertIsNotNone(bridge.local_time_source("")().tzinfo)

    def test_settings_carry_boat_timezone(self):
        env = SettingsAndConfigTests.ENV
        self.assertEqual(bridge.load_settings(env).timezone, "")
        self.assertEqual(bridge.load_settings({**env, "BOAT_TIMEZONE": " Europe/Oslo "}).timezone, "Europe/Oslo")


HA_TOPIC = "vesselstack/v1/ha/bilge"
HA_STATUS = topics.BRIDGE_HA_TOPIC
HA_CONFIG = dict(CONFIG, ha={
    "bilge": {"entity_id": "binary_sensor.bilge", "label": "Bilge", "kind": "binary",
              "states": [{"match": "on", "sev": "warn", "text": "RUNNING"},
                         {"match": "off", "sev": "ok", "text": "OFF"}]},
    "high": {"entity_id": "binary_sensor.high_water", "label": "High water", "kind": "binary",
             "states": [{"match": "high", "sev": "alarm", "text": "HIGH"}, {"match": "dry", "sev": "ok", "text": "DRY"}]},
})


class FakeHa:
    """Stands in for ha_client.HaThread: a queue the main loop drains, start/stop recorded."""

    def __init__(self):
        self.queue = queue.Queue()
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def put(self, *item):
        return ("call", lambda: self.queue.put(item))


class HomeAssistantBridgeTests(unittest.TestCase):
    def body(self, pub, topic=HA_TOPIC):
        return [json.loads(p) for p, _ in pub.on(topic)]

    def test_without_a_client_items_are_missing_status_is_disabled_and_signalk_keeps_working(self):
        pub = Harness([[("msg", delta(10 * KN)), ("idle",), ("idle",), ("close",)]], HA_CONFIG).run()
        self.assertEqual({p for p, _ in pub.on(HA_STATUS)}, {"disabled"})
        self.assertTrue(all(r for _, r in pub.on(HA_STATUS)))
        self.assertEqual({(b["st"], b["sev"]) for b in self.body(pub)}, {("missing", "unknown")})
        self.assertIn("ok", pub.states(SOG_TOPIC))
        qos = {q for t, _, _, q in pub.sent if t == HA_STATUS}
        self.assertEqual(qos, {1})

    def test_no_homeassistant_output_without_ha_items(self):
        pub = Harness([[("idle",), ("close",)]]).run()
        self.assertEqual([t for t, *_ in pub.sent if "/ha/" in t or t == HA_STATUS], [])

    def test_connected_updates_publish_index_severity_and_feed_the_summary(self):
        ha = FakeHa()
        script = [ha.put("connected"), ("idle",), ha.put("update", "binary_sensor.bilge", "on"),
                  ha.put("update", "binary_sensor.high_water", "dry"), ("idle",), ("idle",),
                  ha.put("update", "binary_sensor.high_water", "HIGH"), ("idle",), ("idle",), ("close",)]
        h = Harness([script], HA_CONFIG, ha=ha)
        pub = h.run()
        self.assertTrue(ha.started and ha.stopped)
        self.assertEqual([p for p, _ in pub.on(HA_STATUS)][:2], ["disconnected", "connected"])
        bilge = [(b["st"], b["sev"], b["k"], b["v"]) for b in self.body(pub)]
        self.assertIn(("ok", "warn", 0, None), bilge)
        high = [(b["st"], b["sev"], b["k"]) for b in self.body(pub, "vesselstack/v1/ha/high")]
        self.assertIn(("ok", "ok", 1), high)
        self.assertIn(("ok", "alarm", 0), high)
        summaries = [json.loads(p) for p, _ in pub.on(SUMMARY)]
        self.assertTrue(any(x["max"] == "alarm" and x["ids"] == ["high", "bilge"] for x in summaries), summaries)
        self.assertNotIn("RUNNING", json.dumps(pub.sent))
        self.assertNotIn("binary_sensor", json.dumps([m for m in pub.sent if m[0].startswith("vesselstack/v1/ha/")]))

    def test_ha_disconnect_goes_stale_while_signalk_items_stay_ok(self):
        ha = FakeHa()
        script = [ha.put("connected"), ha.put("update", "binary_sensor.bilge", "off"), ("msg", delta(10 * KN)),
                  ("idle",), ("idle",), ha.put("disconnected"), ("msg", delta(10 * KN)), ("idle",), ("idle",),
                  ("msg", delta(10 * KN)), ("idle",), ("close",)]
        pub = Harness([script], HA_CONFIG, ha=ha).run()
        seq = []
        for b in self.body(pub):
            if not seq or seq[-1] != (b["st"], b["sev"]):
                seq.append((b["st"], b["sev"]))
        self.assertEqual(seq[:3], [("missing", "unknown"), ("ok", "ok"), ("stale", "unknown")])
        # The numeric item stays ok through the Home Assistant outage; it only goes stale when the
        # script's final close drops SignalK.
        self.assertEqual(pub.states(SOG_TOPIC), ["missing", "ok", "stale"])
        sk = [json.loads(p) for p, _ in pub.on(SUMMARY)]
        self.assertTrue(any(x["max"] == "unknown" for x in sk))

    def test_disabled_event_publishes_disabled_and_blanks_items(self):
        ha = FakeHa()
        script = [ha.put("connected"), ha.put("update", "binary_sensor.bilge", "on"), ("idle",),
                  ha.put("disabled"), ("idle",), ("idle",), ("close",)]
        pub = Harness([script], HA_CONFIG, ha=ha).run()
        self.assertEqual([p for p, _ in pub.on(HA_STATUS)], ["disconnected", "connected", "disabled"])
        self.assertEqual(self.body(pub)[-1]["sev"], "unknown")

    def test_a_flood_of_states_is_coalesced_per_drain_and_summarised_once(self):
        import ha_client
        ha = FakeHa()
        ha.queue = ha_client.HaMailbox()
        for i in range(200_000):
            ha.queue.put(("update", "binary_sensor.bilge", "on" if i % 2 else "off"))
            ha.queue.put(("update", "binary_sensor.high_water", "HIGH" if i % 2 else "dry"))
        script = [ha.put("connected"), ("idle",), ("idle",), ("close",)]
        h = Harness([script], HA_CONFIG, ha=ha)
        with mock.patch.object(h.bridge, "_publish_summary") as summary:
            pub = h.run()
        bilge = [b for b in self.body(pub) if b["st"] == "ok"]
        self.assertLessEqual(len(bilge), 2)
        self.assertEqual(ha.queue.qsize(), 0)
        self.assertLess(summary.call_count, 20)

    def test_a_malformed_update_does_not_stop_the_others_in_the_same_drain(self):
        ha = FakeHa()
        script = [ha.put("connected"), ha.put("update", ["unhashable"], "on"), ha.put("update", "binary_sensor.bilge"),
                  ha.put("update", "binary_sensor.bilge", "on"), ("idle",), ("idle",), ("close",)]
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING"):
            pub = Harness([script], HA_CONFIG, ha=ha).run()
        self.assertIn(("ok", "warn"), {(b["st"], b["sev"]) for b in self.body(pub)})

    def test_updates_are_applied_while_signalk_is_down(self):
        ha = FakeHa()
        h = Harness([ConnectionError("down"), [("close",)]], HA_CONFIG, ha=ha)
        ha.queue.put(("connected",))
        ha.queue.put(("update", "binary_sensor.bilge", "on"))
        pub = h.run()
        self.assertIn(("ok", "warn"), {(b["st"], b["sev"]) for b in self.body(pub)})

    def test_unprocessable_queue_items_are_dropped_and_logged_without_content(self):
        ha = FakeHa()
        script = [ha.put("connected"), ha.put("update", "binary_sensor.bilge", object()), ha.put("bogus"), ha.put(),
                  ha.put("update", "binary_sensor.bilge", "on"), ("idle",), ("idle",), ("close",)]
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING") as logs:
            pub = Harness([script], HA_CONFIG, ha=ha).run()
        self.assertIn(("ok", "warn"), {(b["st"], b["sev"]) for b in self.body(pub)})
        self.assertNotIn("binary_sensor", "\n".join(logs.output))

    def test_a_failing_stop_still_publishes_offline(self):
        ha = FakeHa()
        ha.stop = lambda: (_ for _ in ()).throw(RuntimeError("stuck"))
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING"):
            pub = Harness([[("close",)]], HA_CONFIG, ha=ha).run()
        self.assertEqual(pub.on(STATUS)[-1], ("offline", False))

    def test_clean_stop_keeps_an_ha_alarm_as_lost_and_the_rest_unknown(self):
        ha = FakeHa()
        script = [ha.put("connected"), ha.put("update", "binary_sensor.high_water", "high"), ("idle",), ("idle",),
                  ("close",)]
        pub = Harness([script], HA_CONFIG, ha=ha).run()
        last = json.loads(pub.on(SUMMARY)[-1][0])
        self.assertEqual((last["max"], last["na"], last["nu"], last["nl"], last["ids"], last["lost"]),
                         ("alarm", 1, 1, 1, ["high"], ["high"]))      # bilge never reported: unknown

    def test_ha_only_config_is_loadable(self):
        cfg = json.loads((ROOT / "displays" / "displays.example.json").read_text())
        cfg["instruments"], cfg["displays"] = {}, {}
        cfg["ha"] = HA_CONFIG["ha"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "displays.json"
            path.write_text(json.dumps(cfg))
            self.assertIn("bilge", bridge.load_config(str(path))["ha"])


class HomeAssistantSettingsTests(unittest.TestCase):
    ENV = SettingsAndConfigTests.ENV

    def test_settings_read_url_and_token_and_redact_the_token(self):
        s = bridge.load_settings({**self.ENV, "HOME_ASSISTANT_URL": " http://ha:8123 ", "DISPLAYS_HA_TOKEN": " ha-tok "})
        self.assertEqual((s.ha_url, s.ha_token), ("http://ha:8123", "ha-tok"))
        self.assertIn("ha-tok", s.secrets())
        self.assertEqual(bridge.load_settings(self.ENV).ha_token, "")

    def test_make_ha_client_variants(self):
        settings = lambda **kw: bridge.load_settings({**self.ENV, **kw})  # noqa: E731
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING") as logs:
            self.assertIsNone(bridge.make_ha_client(settings(), HA_CONFIG))
        self.assertIn("DISPLAYS_HA_TOKEN is empty", "\n".join(logs.output))
        self.assertIsNone(bridge.make_ha_client(settings(DISPLAYS_HA_TOKEN="t"), CONFIG))     # no ha items: silent
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING") as logs:
            self.assertIsNone(bridge.make_ha_client(settings(DISPLAYS_HA_TOKEN="secret-ha-tok",
                                                             HOME_ASSISTANT_URL="ftp://nope"), HA_CONFIG))
        self.assertNotIn("secret-ha-tok", "\n".join(logs.output))
        with self.assertLogs("vesselstack.displays.bridge", level="WARNING") as logs:
            self.assertIsNone(bridge.make_ha_client(settings(DISPLAYS_HA_TOKEN="t",
                                                             HOME_ASSISTANT_URL="http://u" + ":pw-secret@h:8123"), HA_CONFIG))
        self.assertNotIn("pw-secret", "\n".join(logs.output))
        with mock.patch.object(bridge, "ha_connector", return_value=lambda: None) as connector:
            client = bridge.make_ha_client(settings(DISPLAYS_HA_TOKEN="t"), HA_CONFIG)
        connector.assert_called_once_with("http://127.0.0.1:8123")
        self.assertEqual(sorted(client.runner._entities), ["binary_sensor.bilge", "binary_sensor.high_water"])

    def test_bridge_env_passthrough_is_not_in_this_module(self):
        self.assertNotIn("DISPLAYS_HA_TOKEN", bridge.Settings.__dataclass_fields__)   # the field is ha_token


class WebsocketAdapterTests(unittest.TestCase):
    """The real adapters with websockets replaced by fakes (the package is not needed to run the tests)."""

    def fake_websockets(self):
        calls = []

        class Connecter:
            def __init__(self):
                self.followed = []

            def process_redirect(self, exc):
                self.followed.append(exc)
                return "ws://elsewhere/"

            def connect(self):
                # what websockets does on a 3xx: ask process_redirect and raise unless it returns an exception
                exc = RuntimeError("HTTP 302")
                self.outcome = self.process_redirect(exc)
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return mock.Mock(pending_legacy_warning=True)

        def connect(url, **options):
            calls.append((url, options))
            return Connecter()

        sync_client = mock.Mock(connect=connect)
        exceptions = mock.Mock(ConnectionClosed=type("ConnectionClosed", (Exception,), {}))
        modules = {"websockets": mock.Mock(), "websockets.sync": mock.Mock(), "websockets.sync.client": sync_client,
                   "websockets.exceptions": exceptions}
        return calls, modules

    def test_home_assistant_connection_is_capped_at_2_mib_and_never_follows_redirects(self):
        calls, modules = self.fake_websockets()
        self.assertEqual(bridge.HA_MAX_MESSAGE_BYTES, 2 * 1024 * 1024)
        with mock.patch.dict(sys.modules, modules):
            opener = bridge.ha_connector("https://ha.example:8123")
            with self.assertRaises(RuntimeError):         # the redirect surfaced as the original error
                opener()
        url, options = calls[0]
        self.assertEqual(url, "wss://ha.example:8123/api/websocket")
        self.assertEqual(options["max_size"], 2 * 1024 * 1024)
        self.assertIs(options["legacy"], False)
        self.assertIsNone(options["proxy"])
        self.assertNotIn("additional_headers", options)

    def test_signalk_connection_does_not_follow_redirects_either(self):
        calls, modules = self.fake_websockets()
        with mock.patch.dict(sys.modules, modules):
            with self.assertRaises(RuntimeError):
                bridge.websocket_connector("http://127.0.0.1:3000", "")()
        self.assertEqual(len(calls), 1)

    def test_an_unknown_websockets_api_fails_closed(self):
        with self.assertRaises(RuntimeError):
            bridge.open_without_redirects(lambda url, **kw: object(), "ws://x/")

    def test_close_text_has_the_code_but_never_the_peer_reason(self):
        exc = Exception("bye\nFAKE LOG LINE tok")
        exc.rcvd = mock.Mock(code=1008, reason="line1\nline2 SECRET")
        self.assertEqual(bridge.closed_text(exc), "connection closed (code 1008)")
        self.assertEqual(bridge.closed_text(Exception("x\ny")), "connection closed")


class EmergencyBridgeTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness([], SEQ_CONFIG)
        self.b, self.pub = self.h.bridge, self.h.publisher
        self.b._set_signalk(bridge.SIGNALK_CONNECTED)
        self.h.clock.now += 10

    def last(self):
        return json.loads([p for t, p, _, _ in self.pub.sent if t == SUMMARY][-1])

    def test_escalation_from_alarm_to_emergency_bumps_seq_and_lists_it_first(self):
        self.b.handle_message(multi_delta(a=ALARM))
        self.h.clock.now += 1
        self.b.handle_message(multi_delta(b=ALARM))
        s = self.last()["seq"]
        self.assertEqual(self.last()["ids"], ["b", "a"])               # most recent onset first
        self.h.clock.now += 1
        self.b.handle_message(multi_delta(a={"state": "emergency"}))
        self.assertEqual((self.last()["ids"], self.last()["seq"]), (["a", "b"], (s + 1) % 2 ** 32))
        self.b.handle_message(multi_delta(a={"state": "emergency"}))
        self.assertEqual(self.last()["seq"], (s + 1) % 2 ** 32)        # staying an emergency does not bump again


class ClientIdTests(unittest.TestCase):
    def test_client_id_keeps_the_old_name_and_differs_per_start(self):
        a, b = bridge.MqttPublisher(None), bridge.MqttPublisher(None)
        self.assertTrue(a.client_id.startswith("vesselstack-displays-bridge-"))
        self.assertTrue(b.client_id.startswith("vesselstack-displays-bridge-"))
        self.assertNotEqual(a.client_id, b.client_id)


if __name__ == "__main__":
    unittest.main()
