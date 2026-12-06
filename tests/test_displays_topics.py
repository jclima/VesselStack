#!/usr/bin/env python3

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "displays"))

import topics  # noqa: E402

CONFIG = {
    "heartbeat_s": 5,
    "instruments": {
        "sog": {"path": "navigation.speedOverGround", "convert": "m/s->kn", "unit": "kn",
                "precision": 1, "stale_after_s": 10, "min_interval_ms": 500},
        "depth": {"path": "environment.depth.belowTransducer", "convert": "m->ft", "unit": "ft",
                  "precision": 1, "stale_after_s": 10},
    },
}
SOG = "navigation.speedOverGround"
TS = "2026-01-01T00:00:00.000Z"
KN = 1852 / 3600  # 1 knot in m/s


_TS_COUNTER = iter(range(1, 10 ** 6))


def nts():
    """A fresh SignalK timestamp each call: an instrument reading repeated with the same one is ignored."""
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=next(_TS_COUNTER))).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")


def decode(msgs):
    return [(t, json.loads(p), r) for t, p, r in msgs]


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = topics.Engine(CONFIG)

    def test_constants(self) -> None:
        self.assertEqual(topics.instrument_topic("sog"), "vesselstack/v1/instruments/sog")
        self.assertEqual(topics.BRIDGE_STATUS_TOPIC, "vesselstack/v1/bridge/status")
        self.assertEqual(topics.BRIDGE_SIGNALK_TOPIC, "vesselstack/v1/bridge/signalk")
        self.assertEqual(topics.display_status_topic("vsdisp-helm"), "vesselstack/v1/displays/vsdisp-helm/status")

    def test_first_publish_and_payload_shape(self) -> None:
        msgs = self.engine.update(SOG, 6.4 * KN, TS, 100.0)
        self.assertEqual(len(msgs), 1)
        topic, payload, retain = msgs[0]
        self.assertEqual(topic, "vesselstack/v1/instruments/sog")
        self.assertTrue(retain)
        self.assertEqual(payload, '{"v":6.4,"u":"kn","st":"ok","ts":"%s","age":0.0,"cu":"%s"}'
                         % (TS, topics.unit_tag("m/s->kn", "kn", 1)))

    def test_unchanged_value_not_republished(self) -> None:
        self.engine.update(SOG, 6.4 * KN, nts(), 100.0)
        self.assertEqual(self.engine.update(SOG, 6.4 * KN, nts(), 101.0), [])
        self.assertEqual(self.engine.update(SOG, 6.4004 * KN, nts(), 102.0), [])  # rounds the same

    def test_min_interval_rate_limit_then_flush_on_tick(self) -> None:
        self.engine.update(SOG, 6.0 * KN, nts(), 100.0)
        self.assertEqual(self.engine.update(SOG, 7.0 * KN, nts(), 100.2), [])
        sog = lambda msgs: [m for m in decode(msgs) if m[0].endswith("/sog")]  # noqa: E731
        self.assertEqual(sog(self.engine.tick(100.3)), [])
        flushed = sog(self.engine.tick(100.6))
        self.assertEqual(flushed[0][1]["v"], 7.0)
        self.assertEqual(decode(self.engine.update(SOG, 8.0 * KN, nts(), 101.2))[0][1]["v"], 8.0)

    def test_heartbeat_republish_with_age(self) -> None:
        self.engine.update(SOG, 6.0 * KN, nts(), 100.0)
        self.assertEqual([m for m in self.engine.tick(103.0) if m[0].endswith("/sog")], [])
        beat = [m for m in decode(self.engine.tick(105.0)) if m[0].endswith("/sog")]
        self.assertEqual(beat[0][1]["st"], "ok")
        self.assertEqual(beat[0][1]["age"], 5.0)

    def test_ok_stale_ok(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        sog = lambda msgs: [m for m in decode(msgs) if m[0].endswith("/sog")]  # noqa: E731
        self.assertEqual(sog(self.engine.tick(110.0))[0][1]["st"], "ok")  # heartbeat, exactly at limit
        stale = sog(self.engine.tick(110.5))
        self.assertEqual(stale[0][1]["st"], "stale")
        self.assertIsNone(stale[0][1]["v"])
        self.assertEqual(stale[0][1]["ts"], TS)
        self.assertEqual(stale[0][1]["age"], 10.5)
        again = sog(self.engine.update(SOG, 6.0 * KN, nts(), 111.0))
        self.assertEqual(again[0][1]["st"], "ok")
        self.assertEqual(again[0][1]["v"], 6.0)

    def test_missing_when_never_received(self) -> None:
        msgs = decode(self.engine.tick(0.0))
        self.assertEqual(len(msgs), 2)
        for _, payload, retain in msgs:
            self.assertTrue(retain)
            self.assertEqual((payload["st"], payload["v"], payload["ts"], payload["age"]), ("missing", None, None, None))
        self.assertEqual(self.engine.tick(1.0), [])
        self.assertEqual(len(self.engine.tick(5.0)), 2)  # heartbeat
        self.assertEqual(decode(self.engine.update(SOG, KN, nts(), 6.0))[0][1]["st"], "ok")

    def test_invalid_values_make_the_instrument_missing_once(self) -> None:
        for bad in (None, True, False, "6.4", float("nan"), float("inf"), {"a": 1}, [1]):
            engine = topics.Engine(CONFIG)
            msgs = decode(engine.update(SOG, bad, nts(), 1.0))
            self.assertEqual([(t, p["st"], p["v"]) for t, p, _ in msgs],
                             [("vesselstack/v1/instruments/sog", "missing", None)], repr(bad))
            self.assertEqual(engine.update(SOG, bad, nts(), 1.1), [], repr(bad))   # a repeated null is not re-emitted
        self.assertEqual(self.engine.update("unknown.path", 1.0, nts(), 1.0), [])
        self.assertEqual(decode(self.engine.tick(2.0))[0][1]["st"], "missing")

    def test_invalid_value_replaces_a_fresh_reading_at_once(self) -> None:
        for bad in (None, float("nan"), float("inf"), float("-inf"), "6.4", {"a": 1}):
            engine = topics.Engine(CONFIG)
            self.assertEqual(decode(engine.update(SOG, 6.4 * KN, nts(), 1.0))[0][1]["st"], "ok")
            msgs = decode(engine.update(SOG, bad, nts(), 1.1))        # inside min_interval: still immediate
            self.assertEqual([(p["st"], p["v"]) for _, p, _ in msgs], [("missing", None)], repr(bad))
            self.assertEqual(engine.update(SOG, bad, nts(), 1.2), [])
            again = decode(engine.update(SOG, 6.4 * KN, nts(), 3.0))   # a later valid value recovers normally
            self.assertEqual([(p["st"], p["v"]) for _, p, _ in again], [("ok", 6.4)])

    def test_invalid_value_only_affects_the_matching_path(self) -> None:
        depth = "environment.depth.belowTransducer"
        self.engine.update(SOG, 6.4 * KN, nts(), 1.0)
        self.engine.update(depth, 3.0, nts(), 1.0)
        msgs = decode(self.engine.update(SOG, None, nts(), 2.0))
        self.assertEqual([t for t, _, _ in msgs], ["vesselstack/v1/instruments/sog"])
        self.assertEqual(self.engine.tick(2.5), [])                # depth is untouched and still ok

    def test_invalid_value_clears_severity_and_hysteresis_memory(self) -> None:
        engine = topics.Engine(SEV_CONFIG)
        engine.update(HOUSE, 10.9, nts(), 100.0)                      # alarm
        msg = decode(engine.update(HOUSE, float("nan"), nts(), 100.1))[0][1]
        self.assertEqual((msg["st"], msg["v"], msg["sev"]), ("missing", None, "unknown"))
        self.assertEqual(engine.summary_items()[0], ("house", "lost"))     # the alarm is latched, not cleared
        # 11.3 sits inside the alarm hold zone, but there is no memory left: warn, not alarm.
        self.assertEqual(decode(engine.update(HOUSE, 11.3, nts(), 101.0))[0][1]["sev"], "warn")

    def test_source_state_disconnect_makes_ok_instruments_stale_once(self) -> None:
        self.engine.update(SOG, 6.4 * KN, nts(), 1.0)
        self.engine.update("environment.depth.belowTransducer", 3.0, nts(), 1.0)
        msgs = decode(self.engine.source_state(False, 2.0))
        self.assertEqual(sorted((t, p["st"], p["v"]) for t, p, _ in msgs),
                         [("vesselstack/v1/instruments/depth", "stale", None),
                          ("vesselstack/v1/instruments/sog", "stale", None)])
        self.assertEqual([p["age"] for _, p, _ in msgs], [1.0, 1.0])
        self.assertEqual(self.engine.source_state(False, 3.0), [])          # already stale: nothing again
        self.assertEqual(self.engine.tick(3.5), [])

    def test_source_state_skips_stale_and_missing_instruments(self) -> None:
        self.engine.update(SOG, None, nts(), 1.0)                              # sog missing
        self.engine.update("environment.depth.belowTransducer", 3.0, nts(), 1.0)
        self.engine.tick(20.0)                                              # depth stale
        self.assertEqual(self.engine.source_state(False, 21.0), [])

    def test_source_state_connect_emits_nothing_and_data_recovers(self) -> None:
        self.engine.update(SOG, 6.4 * KN, nts(), 1.0)
        self.engine.source_state(False, 2.0)
        self.assertEqual(self.engine.source_state(True, 3.0), [])
        msgs = decode(self.engine.update(SOG, 6.4 * KN, nts(), 4.0))
        self.assertEqual([(p["st"], p["v"]) for _, p, _ in msgs], [("ok", 6.4)])

    def test_source_state_disconnect_clears_severity_and_hysteresis_memory(self) -> None:
        engine = topics.Engine(SEV_CONFIG)
        engine.update(HOUSE, 10.9, nts(), 100.0)                               # alarm
        msg = decode(engine.source_state(False, 101.0))[0][1]
        self.assertEqual((msg["st"], msg["sev"]), ("stale", "unknown"))
        self.assertEqual(engine.summary_items()[0], ("house", "lost"))     # the alarm is latched, not cleared
        engine.source_state(True, 102.0)
        self.assertEqual(decode(engine.update(HOUSE, 11.3, nts(), 103.0))[0][1]["sev"], "warn")

    def test_out_of_range_values_are_missing(self) -> None:
        # 1e30 exceeds the magnitude limit; 1e308 only overflows after m/s->kn.
        for bad in (1e30, -1e30, 1e308):
            engine = topics.Engine(CONFIG)
            msgs = decode(engine.update(SOG, bad, nts(), 1.0))
            self.assertEqual([p["st"] for _, p, _ in msgs], ["missing"], repr(bad))
            self.assertEqual(engine.update(SOG, bad, nts(), 1.1), [], repr(bad))
        self.assertEqual(decode(self.engine.update(SOG, 1e30, nts(), 1.0))[0][1]["st"], "missing")
        self.assertEqual(decode(self.engine.tick(2.0))[0][1]["st"], "missing")
        msgs = decode(self.engine.update(SOG, KN * 6.4, nts(), 3.0))
        self.assertEqual(msgs[0][1]["v"], 6.4)
        self.assertEqual(msgs[0][1]["st"], "ok")
        self.assertEqual(decode(self.engine.update(SOG, 1e30, nts(), 4.0))[0][1]["st"], "missing")

    def test_signed_conversion_rounding_in_payload(self) -> None:
        engine = topics.Engine({"instruments": {"awa": {"path": "environment.wind.angleApparent",
                                "convert": "rad->deg_signed", "unit": "deg", "precision": 0, "stale_after_s": 10}}})
        out = decode(engine.update("environment.wind.angleApparent", -3.0, None, 0.0))
        self.assertEqual(out[0][1]["v"], -172)
        self.assertIsNone(out[0][1]["ts"])


    def test_signed_angle_never_shows_minus_180(self) -> None:
        engine = topics.Engine({"instruments": {"awa": {"path": "environment.wind.angleApparent",
                                "convert": "rad->deg_signed", "unit": "deg", "precision": 0, "stale_after_s": 10}}})
        out = decode(engine.update("environment.wind.angleApparent", -3.14159265 + 0.001, None, 0.0))
        self.assertEqual(out[0][1]["v"], 180)

    def test_negate_flips_a_reversed_shunt_and_severity_follows_the_flipped_value(self) -> None:
        path = "electrical.batteries.house.current"
        base = {"path": path, "convert": "none", "unit": "A", "precision": 1, "stale_after_s": 30}
        plain = topics.Engine({"instruments": {"a": dict(base)}})
        flipped = topics.Engine({"instruments": {"a": dict(base, convert="negate", thresholds={"warn_below": -20})}})
        self.assertEqual(decode(plain.update(path, 12.34, nts(), 0.0))[0][1]["v"], 12.3)
        out = decode(flipped.update(path, 25.04, nts(), 0.0))[0][1]                      # reversed: +25 A is a discharge
        self.assertEqual((out["v"], out["sev"]), (-25.0, "warn"))
        raw = flipped.update(path, 0.0, nts(), 1.0)[0][1]                                 # never "-0.0"
        self.assertIn('"v":0.0,', raw)


class SignalKHelperTests(unittest.TestCase):
    def test_subscribe_frame(self) -> None:
        frame = topics.subscribe_frame(CONFIG)
        self.assertEqual(frame["context"], "vessels.self")
        self.assertEqual(frame["subscribe"][0], {"path": SOG, "period": 500, "minPeriod": 500})
        self.assertEqual(frame["subscribe"][1]["period"], 1000)
        self.assertEqual(len(frame["subscribe"]), 2)

    def test_url_mapping(self) -> None:
        self.assertEqual(topics.signalk_stream_url("http://signalk.local:3000"),
                         "ws://signalk.local:3000/signalk/v1/stream?subscribe=none")
        self.assertEqual(topics.signalk_stream_url("https://signalk.local/"),
                         "wss://signalk.local/signalk/v1/stream?subscribe=none")
        self.assertEqual(topics.signalk_stream_url("http://h:3000/prefix/"),
                         "ws://h:3000/prefix/signalk/v1/stream?subscribe=none")
        with self.assertRaises(ValueError):
            topics.signalk_stream_url("ftp://h")

    def test_parse_delta(self) -> None:
        msg = {"context": "vessels.self", "updates": [{"timestamp": TS, "values": [
            {"path": SOG, "value": 3.2}, {"path": "x.y", "value": None}, {"nopath": 1}]}]}
        self.assertEqual(topics.parse_delta(msg), [(SOG, 3.2, TS), ("x.y", None, TS)])
        self.assertEqual(topics.parse_delta(json.dumps(msg)), topics.parse_delta(msg))
        no_ctx = {"updates": msg["updates"]}
        self.assertEqual(len(topics.parse_delta(no_ctx)), 2)

    def test_parse_delta_context_filtering(self) -> None:
        updates = [{"timestamp": TS, "values": [{"path": SOG, "value": 1}]}]
        other = {"context": "vessels.urn:mrn:imo:mmsi:000000000", "updates": updates}
        self.assertEqual(topics.parse_delta(other), [])
        self.assertEqual(len(topics.parse_delta(other, self_urn="urn:mrn:imo:mmsi:000000000")), 1)
        self.assertEqual(len(topics.parse_delta({"context": "urn:x", "updates": updates}, self_urn="urn:x")), 1)
        self.assertEqual(topics.parse_delta({"context": "vessels.self"}), [])
        self.assertEqual(topics.parse_delta("not json"), [])
        self.assertEqual(topics.parse_delta({"name": "hello", "version": "1"}), [])


SEV_CONFIG = {
    "heartbeat_s": 5,
    "instruments": {
        "house": {"path": "electrical.batteries.house.voltage", "convert": "none", "unit": "V", "precision": 1,
                  "stale_after_s": 10, "min_interval_ms": 1000,
                  "thresholds": {"alarm_below": 11.0, "warn_below": 12.0, "hysteresis": 0.5}},
        "plain": {"path": "x.y", "convert": "none", "unit": "V", "precision": 1, "stale_after_s": 10},
    },
}
HOUSE = "electrical.batteries.house.voltage"


class SeverityPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = topics.Engine(SEV_CONFIG)

    def test_build_payload_field_order(self) -> None:
        self.assertEqual(topics.build_payload(1.5, "V", "ok", TS, 0.0),
                         '{"v":1.5,"u":"V","st":"ok","ts":"%s","age":0.0}' % TS)
        self.assertEqual(topics.build_payload(1.5, "V", "ok", TS, 0.0, "warn"),
                         '{"v":1.5,"u":"V","st":"ok","sev":"warn","ts":"%s","age":0.0}' % TS)

    def test_sev_only_for_instruments_with_thresholds(self) -> None:
        msgs = decode(self.engine.update(HOUSE, 13.0, nts(), 100.0) + self.engine.update("x.y", 13.0, nts(), 100.0))
        self.assertEqual(msgs[0][1]["sev"], "ok")
        self.assertNotIn("sev", msgs[1][1])
        self.assertEqual(list(msgs[0][1]), ["v", "u", "st", "sev", "ts", "age", "cu"])

    def test_sev_uses_the_unrounded_value(self) -> None:
        # 11.96 is below warn_below 12.0 although it displays as 12.0 (precision 1): warn.
        msgs = decode(self.engine.update(HOUSE, 11.96, nts(), 100.0))
        self.assertEqual((msgs[0][1]["v"], msgs[0][1]["sev"]), (12.0, "warn"))

    def test_sev_boundaries_on_unrounded_values(self) -> None:
        def run(thresholds, value, precision, convert="none"):
            engine = topics.Engine({"instruments": {"d": {"path": "p", "convert": convert, "unit": "",
                                    "precision": precision, "stale_after_s": 10, "thresholds": thresholds}}})
            body = decode(engine.update("p", value, nts(), 1.0))[0][1]
            return body["v"], body["sev"]
        self.assertEqual(run({"alarm_below": 3}, 2.5, 0), (3, "alarm"))     # displays 3, true 2.5
        self.assertEqual(run({"alarm_below": 3}, 3.0, 0), (3, "ok"))        # strict comparison
        self.assertEqual(run({"alarm_below": 3}, 2.9999999, 0), (3, "ok"))  # float noise (6 places) is removed
        self.assertEqual(run({"warn_above": 14.8}, 14.84, 1), (14.8, "warn"))
        self.assertEqual(run({"warn_above": 14.8}, 14.8, 1), (14.8, "ok"))
        self.assertEqual(run({"alarm_below": 3}, 2.4, 0), (2, "alarm"))

    def test_hysteresis_uses_unrounded_values(self) -> None:
        engine = topics.Engine({"instruments": {"d": {"path": "p", "convert": "none", "unit": "", "precision": 0,
                                "stale_after_s": 10, "min_interval_ms": 0,
                                "thresholds": {"alarm_below": 3, "hysteresis": 0.5}}}})
        def sev(value, now):
            engine.update("p", value, nts(), now)    # the published value stays 3 throughout, so read the summary view
            return engine.summary_items()[0][1]
        self.assertEqual(sev(2.5, 1.0), "alarm")
        self.assertEqual(sev(3.4, 2.0), "alarm")   # inside the hold zone (needs > 3.5)
        self.assertEqual(sev(3.6, 3.0), "ok")

    def test_heading_wrap_stays_in_display_rounding(self) -> None:
        engine = topics.Engine({"instruments": {"h": {"path": "p", "convert": "rad->deg_360", "unit": "deg",
                                "precision": 0, "stale_after_s": 10,
                                "thresholds": {"warn_above": 359.5}}}})
        body = decode(engine.update("p", 359.6 * 3.141592653589793 / 180, nts(), 1.0))[0][1]
        self.assertEqual((body["v"], body["sev"]), (0, "warn"))

    def test_sev_change_publishes_immediately_but_values_stay_rate_limited(self) -> None:
        self.engine.update(HOUSE, 12.0, nts(), 100.0)               # ok, 12.0
        self.engine.update(HOUSE, 11.9, nts(), 101.0)               # warn
        self.assertEqual(self.engine.update(HOUSE, 11.4, nts(), 102.0)[0][1].count('"warn"'), 1)  # still warn
        msgs = decode(self.engine.update(HOUSE, 10.9, nts(), 103.0))
        self.assertEqual(msgs[0][1]["sev"], "alarm")
        # A severity change inside min_interval is published at once (the tile must not lag the banner).
        out = decode(self.engine.update(HOUSE, 12.9, nts(), 103.2))
        self.assertEqual((out[0][1]["v"], out[0][1]["sev"]), (12.9, "ok"))
        # A value-only change inside min_interval is still deferred to tick.
        self.assertEqual(self.engine.update(HOUSE, 13.0, nts(), 103.3), [])
        house = lambda msgs: [m for m in decode(msgs) if m[0].endswith("/house")]  # noqa: E731
        self.assertEqual(house(self.engine.tick(103.5)), [])
        out = house(self.engine.tick(104.3))
        self.assertEqual(out[0][1]["v"], 13.0)

    def test_hysteresis_applies_across_updates(self) -> None:
        self.engine.update(HOUSE, 10.9, nts(), 100.0)               # alarm
        msgs = decode(self.engine.update(HOUSE, 11.3, nts(), 101.5))  # inside hold zone (< 11.5)
        self.assertEqual(msgs[0][1]["sev"], "alarm")
        msgs = decode(self.engine.update(HOUSE, 11.6, nts(), 103.0))
        self.assertEqual(msgs[0][1]["sev"], "warn")

    def test_stale_and_missing_are_unknown(self) -> None:
        first = decode(self.engine.tick(100.0))
        self.assertEqual(first[0][1]["st"], "missing")
        self.assertEqual(first[0][1]["sev"], "unknown")
        self.assertNotIn("sev", first[1][1])
        self.engine.update(HOUSE, 13.0, nts(), 101.0)
        stale = decode(self.engine.tick(120.0))
        house = [m for m in stale if m[0].endswith("/house")][0][1]
        self.assertEqual((house["st"], house["v"], house["sev"]), ("stale", None, "unknown"))

    def test_recovery_after_stale_has_no_hysteresis_memory(self) -> None:
        self.engine.update(HOUSE, 10.9, nts(), 100.0)               # alarm
        self.engine.tick(120.0)                                  # stale
        msgs = decode(self.engine.update(HOUSE, 11.3, nts(), 121.0))
        self.assertEqual(msgs[0][1]["sev"], "warn")

    def test_existing_payloads_are_unchanged_without_thresholds(self) -> None:
        engine = topics.Engine(CONFIG)
        topic, payload, _ = engine.update(SOG, 6.4 * KN, nts(), 100.0)[0]
        self.assertNotIn("sev", payload)



class AlarmSummaryTests(unittest.TestCase):
    def summary(self, items):
        payload = topics.alarm_summary(items, "T")
        return None if payload is None else json.loads(payload)

    def test_nothing_counted_publishes_nothing(self) -> None:
        self.assertIsNone(topics.alarm_summary([], "T"))

    def test_max_ranks_alarm_warn_unknown_ok(self) -> None:
        self.assertEqual(self.summary([("a", "ok"), ("b", "ok")])["max"], "ok")
        self.assertEqual(self.summary([("a", "ok"), ("b", "unknown")])["max"], "unknown")
        self.assertEqual(self.summary([("a", "unknown"), ("b", "warn")])["max"], "warn")
        self.assertEqual(self.summary([("a", "warn"), ("b", "alarm"), ("c", "unknown")])["max"], "alarm")

    def test_counts_and_id_order(self) -> None:
        got = self.summary([("w1", "warn"), ("a1", "alarm"), ("u", "unknown"), ("ok", "ok"),
                            ("a2", "alarm"), ("w2", "warn")])
        self.assertEqual(got, {"max": "alarm", "na": 2, "nw": 2, "nu": 1, "nl": 0,
                               "ids": ["a1", "a2", "w1", "w2"], "lost": [], "ts": "T"})

    def test_unrecognised_severity_is_unknown_and_ids_are_capped(self) -> None:
        self.assertEqual(self.summary([("a", None)])["nu"], 1)
        got = self.summary([(f"a{i}", "alarm") for i in range(20)] + [("w", "warn")])
        self.assertEqual(got["na"], 20)
        self.assertEqual(got["ids"], [f"a{i}" for i in range(16)])

    def test_payload_is_compact_and_id_only(self) -> None:
        payload = topics.alarm_summary([("a", "alarm")], "2026-01-01T00:00:00Z")
        self.assertEqual(payload, '{"max":"alarm","na":1,"nw":0,"nu":0,"nl":0,"ids":["a"],"lost":[],'
                                  '"ts":"2026-01-01T00:00:00Z"}')
        with_seq = topics.alarm_summary([("a", "alarm")], "2026-01-01T00:00:00Z", 7)
        self.assertEqual(with_seq, '{"max":"alarm","na":1,"nw":0,"nu":0,"nl":0,"ids":["a"],"lost":[],'
                                   '"seq":7,"ts":"2026-01-01T00:00:00Z"}')

    def test_instrument_items_follow_alarm_flag_and_freshness(self) -> None:
        cfg = {"heartbeat_s": 5, "instruments": {
            "depth": {"path": "d", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10,
                      "thresholds": {"alarm_below": 4}},
            "muted": {"path": "m", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10,
                      "thresholds": {"alarm_below": 4}, "alarm": False},
            "plain": {"path": "p", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10},
            "forced": {"path": "f", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10,
                       "alarm": True}}}
        engine = topics.Engine(cfg)
        self.assertEqual(engine.summary_items(), [("depth", "unknown"), ("forced", "unknown")])
        for path in "dmpf":
            engine.update(path, 2.0, nts(), 0.0)
        self.assertEqual(engine.summary_items(), [("depth", "alarm"), ("forced", "ok")])
        engine.tick(11.0)
        # depth was in alarm when its data stopped: lost (still an alarm); forced was ok: unknown
        self.assertEqual(engine.summary_items(), [("depth", "lost"), ("forced", "unknown")])

    def test_notification_items_default_to_counted(self) -> None:
        cfg = {"notifications": {"a": {"path": "notifications.a", "label": "A"},
                                 "b": {"path": "notifications.b", "label": "B", "alarm": False}}}
        events = topics.EventEngine(cfg)
        self.assertEqual(events.summary_items(0.0), [("a", "unknown")])
        events.source_state("signalk", True, 0.0)
        events.set("a", {"state": "alarm"}, TS, 0.5)
        self.assertEqual(events.summary_items(0.5), [("a", "alarm")])

HA_CONFIG = {
    "heartbeat_s": 5,
    "instruments": {},
    "ha": {
        "bilge": {"entity_id": "binary_sensor.bilge", "label": "Bilge", "kind": "binary",
                  "states": [{"match": "on", "sev": "warn", "text": "RUNNING"},
                             {"match": "off", "sev": "ok", "text": "OFF"}]},
        "shore": {"entity_id": "binary_sensor.shore", "label": "Shore", "kind": "binary", "alarm": False,
                  "states": [{"match": "on", "sev": "ok", "text": "ON"}]},
        "temp": {"entity_id": "sensor.temp", "label": "Temp", "kind": "numeric", "unit": "C", "precision": 1,
                 "thresholds": {"warn_above": 30, "alarm_above": 40, "hysteresis": 2}},
    },
}


class HaEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = topics.HaEngine(HA_CONFIG)

    def payloads(self, msgs):
        return {t.rsplit("/", 1)[1]: json.loads(p) for t, p, _ in msgs}

    def connect(self, now=0.0):
        return self.payloads(self.engine.source_state(True, now))

    def test_topics_and_entities(self) -> None:
        self.assertEqual(topics.ha_topic("bilge"), "vesselstack/v1/ha/bilge")
        self.assertEqual(topics.BRIDGE_HA_TOPIC, "vesselstack/v1/bridge/homeassistant")
        self.assertEqual(sorted(self.engine.entity_ids()),
                         ["binary_sensor.bilge", "binary_sensor.shore", "sensor.temp"])

    def test_missing_until_connected_and_every_item_is_retained(self) -> None:
        msgs = self.engine.tick(0.0)
        self.assertEqual(len(msgs), 3)
        self.assertTrue(all(r is True for _, _, r in msgs))
        for body in self.payloads(msgs).values():
            self.assertEqual((body["st"], body["sev"], body["v"], body["k"]), ("missing", "unknown", None, None))

    def test_payload_has_index_not_text_and_a_number_for_numeric(self) -> None:
        self.connect()
        out = self.payloads(self.engine.set_state("binary_sensor.bilge", "ON", "2026-01-01T00:00:00Z", 1.0))
        self.assertEqual(out["bilge"], {"v": None, "k": 0, "u": "", "st": "ok", "sev": "warn",
                                         "ts": "2026-01-01T00:00:00Z", "age": 0.0})
        out = self.payloads(self.engine.set_state("sensor.temp", "31.26", "t", 1.0))
        self.assertEqual((out["temp"]["v"], out["temp"]["k"], out["temp"]["u"], out["temp"]["sev"]),
                         (31.3, None, "C", "warn"))
        self.assertNotIn("RUNNING", json.dumps(out))
        body = self.payloads(self.engine.set_state("binary_sensor.bilge", "weird text", "t", 5.0))["bilge"]
        self.assertEqual((body["k"], body["sev"], body["st"]), (-1, "warn", "ok"))
        self.assertNotIn("weird", json.dumps(body))

    def test_connected_but_unreported_or_no_value_is_missing_never_ok(self) -> None:
        out = self.connect()
        self.assertEqual({b["st"] for b in out.values()}, {"missing"})
        self.engine.set_state("binary_sensor.bilge", "off", "t", 1.0)
        body = self.payloads(self.engine.set_state("binary_sensor.bilge", "unavailable", "t", 5.0))["bilge"]
        self.assertEqual((body["st"], body["sev"], body["k"]), ("missing", "unknown", None))
        self.assertEqual(self.engine.set_state("binary_sensor.bilge", None, "t", 9.0), [])   # still the same view

    def test_disconnect_makes_everything_stale_and_forgets_values(self) -> None:
        self.connect()
        self.engine.set_state("binary_sensor.bilge", "on", "t", 1.0)
        out = self.payloads(self.engine.source_state(False, 10.0))
        self.assertEqual({(b["st"], b["sev"], b["v"], b["k"]) for b in out.values()},
                         {("stale", "unknown", None, None)})
        self.assertEqual(self.engine.source_state(False, 11.0), [])
        out = self.connect(20.0)                     # reconnected: nothing remembered, nothing ok
        self.assertEqual({b["st"] for b in out.values()}, {"missing"})

    def test_rate_limit_and_flush_on_tick(self) -> None:
        self.connect(0.0)
        self.assertEqual(len(self.engine.set_state("sensor.temp", "20", "t", 0.2)), 1)
        self.assertEqual(self.engine.set_state("sensor.temp", "21", "t", 0.5), [])          # only the number changed
        self.assertEqual(self.engine.tick(0.6), [])
        flushed = self.payloads(self.engine.tick(1.3))
        self.assertEqual(flushed["temp"]["v"], 21.0)
        # a change of severity (or of the matched state) is never held back
        self.assertEqual(len(self.engine.set_state("sensor.temp", "45", "t", 1.4)), 1)
        self.engine.set_state("binary_sensor.bilge", "off", "t", 1.5)
        self.assertEqual(len(self.engine.set_state("binary_sensor.bilge", "on", "t", 1.6)), 1)

    def test_unchanged_view_publishes_nothing_until_the_heartbeat(self) -> None:
        self.connect(0.0)
        self.engine.set_state("binary_sensor.bilge", "off", "t", 0.0)
        self.assertEqual(self.engine.set_state("binary_sensor.bilge", "OFF", "t", 3.0), [])
        self.assertEqual(self.engine.tick(3.0), [])
        beat = self.payloads(self.engine.tick(5.0))
        self.assertIn("bilge", beat)
        self.assertEqual(beat["bilge"]["age"], 2.0)

    def test_numeric_hysteresis_uses_the_previous_severity(self) -> None:
        self.connect()
        self.engine.set_state("sensor.temp", "31", "t", 0.0)
        out = self.payloads(self.engine.set_state("sensor.temp", "29", "t", 2.0))
        self.assertEqual(out["temp"]["sev"], "warn")            # 29 > 30 - 2
        out = self.payloads(self.engine.set_state("sensor.temp", "27", "t", 4.0))
        self.assertEqual(out["temp"]["sev"], "ok")

    def test_summary_counts_alarm_items_and_unknown_when_not_ok(self) -> None:
        self.assertEqual(self.engine.summary_items(), [("bilge", "unknown"), ("temp", "unknown")])
        self.connect()
        self.engine.set_state("binary_sensor.bilge", "on", "t", 0.0)
        self.engine.set_state("sensor.temp", "41", "t", 0.0)
        self.assertEqual(self.engine.summary_items(), [("bilge", "warn"), ("temp", "alarm")])
        self.engine.source_state(False, 1.0)
        # temp was in alarm when the connection dropped: lost; bilge was only warn: unknown
        self.assertEqual(self.engine.summary_items(), [("bilge", "unknown"), ("temp", "lost")])
        summary = json.loads(topics.alarm_summary(self.engine.summary_items(), "t"))
        self.assertEqual((summary["max"], summary["nl"], summary["nu"]), ("alarm", 1, 1))   # never all clear

    def test_websocket_url(self) -> None:
        self.assertEqual(topics.ha_websocket_url("http://127.0.0.1:8123"), "ws://127.0.0.1:8123/api/websocket")
        self.assertEqual(topics.ha_websocket_url("https://ha.example.org/"), "wss://ha.example.org/api/websocket")
        self.assertEqual(topics.ha_websocket_url("http://ha.local:8123/prefix/"),
                         "ws://ha.local:8123/prefix/api/websocket")
        for bad in ("ftp://x", "ha.local:8123", "http://", "", "http://u" + ":p@h:8123", "http://tok@h"):
            with self.assertRaises(ValueError):
                topics.ha_websocket_url(bad)
        with self.assertRaises(ValueError) as caught:
            topics.ha_websocket_url("http://user" + ":secretpw@h")
        self.assertNotIn("secretpw", str(caught.exception))

    def test_no_ha_config_is_an_empty_engine(self) -> None:
        engine = topics.HaEngine(CONFIG)
        self.assertEqual((engine.tick(0.0), engine.summary_items(), engine.entity_ids()), ([], [], []))


BILGE = "notifications.bilge"
HARDENING_CONFIG = {
    "heartbeat_s": 5,
    "instruments": {"depth": {"path": "d", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10,
                              "thresholds": {"alarm_below": 4, "warn_below": 6}}},
    "notifications": {"bilge": {"path": BILGE, "label": "Bilge"}, "fire": {"path": "notifications.fire", "label": "Fire"}},
}


class MalformedNotificationTests(unittest.TestCase):
    """A malformed or unrecognised value never clears a live alarm; only a proper normal does."""

    def alarmed(self):
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update(BILGE, {"state": "alarm"}, TS, 1.0)
        return events

    def summary(self, events, now=2.0):
        return json.loads(topics.alarm_summary(events.summary_items(now), "T"))

    def test_other_case_and_padding_still_match(self) -> None:
        for state in ("ALARM", " Alarm "):
            events = self.alarmed()
            events.update(BILGE, {"state": state}, TS, 2.0)
            self.assertEqual(dict(events.summary_items(2.0))["bilge"], "alarm", state)
        self.assertEqual(topics.severity.notification_sev({"state": " NORMAL"}), "ok")

    def test_malformed_values_latch_the_alarm_as_lost_and_normal_clears_it(self) -> None:
        for bad in ("alarm", {"message": "x"}, {"state": 3}, {"state": "bogus"}, 5, []):
            events = self.alarmed()
            out = events.update(BILGE, bad, TS, 2.0)
            got = self.summary(events)
            self.assertEqual((got["max"], got["na"], got["nl"], got["ids"]), ("alarm", 1, 1, ["bilge"]), repr(bad))
            self.assertEqual(json.loads(out[0][1])["sev"], "unknown", repr(bad))     # published vocabulary unchanged
            events.update(BILGE, bad, TS, 3.0)                                       # repeated: still lost
            self.assertEqual(self.summary(events)["nl"], 1, repr(bad))
            events.update(BILGE, {"state": "normal"}, TS, 4.0)
            got = self.summary(events, 4.0)
            self.assertEqual((got["na"], got["nl"], got["ids"]), (0, 0, []), repr(bad))

    def test_malformed_without_a_previous_alarm_is_plain_unknown_and_null_clears(self) -> None:
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update(BILGE, {"state": "warn"}, TS, 1.0)
        events.update(BILGE, "alarm", TS, 2.0)
        self.assertEqual(dict(events.summary_items(2.0))["bilge"], "unknown")
        events = self.alarmed()
        events.update(BILGE, None, TS, 2.0)                                           # null keeps its meaning
        self.assertEqual(dict(events.summary_items(2.0))["bilge"], "ok")             # a clear follows ``absent`` (ok)


class NeverHeardNotificationTests(unittest.TestCase):
    def test_silent_connection_stays_unknown_until_any_delta_then_settle_applies(self) -> None:
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        for now in (topics.EVENT_SETTLE_S + 1, 60.0):
            self.assertEqual(dict(events.summary_items(now)), {"bilge": "unknown", "fire": "unknown"})
        events.update("environment.depth", 5.0, TS, 60.0)              # a delta for a path nobody maps
        self.assertEqual(dict(events.summary_items(60.0)), {"bilge": "ok", "fire": "ok"})

    def test_the_flag_resets_on_every_reconnect(self) -> None:
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update("x", 1, TS, 10.0)
        events.source_state("signalk", False, 20.0)
        events.source_state("signalk", True, 30.0)
        self.assertEqual(dict(events.summary_items(100.0))["fire"], "unknown")
        events.update("x", 1, TS, 100.0)
        self.assertEqual(dict(events.summary_items(100.0))["fire"], "ok")


class EmergencyTests(unittest.TestCase):
    def test_emergency_is_published_as_alarm_but_listed_first(self) -> None:
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        out = events.update(BILGE, {"state": "alarm"}, TS, 1.0)
        out += events.update("notifications.fire", {"state": "EMERGENCY"}, TS, 2.0)
        self.assertEqual([json.loads(p)["sev"] for _, p, _ in out], ["alarm", "alarm"])
        self.assertEqual(events.emergency_ids(), ["fire"])
        items = events.summary_items(3.0)
        for onset in ({"bilge": 1.0, "fire": 2.0}, {"bilge": 2.0, "fire": 1.0}):   # fire first either way
            got = json.loads(topics.alarm_summary(items, "T", 5, events.emergency_ids(), onset))
            self.assertEqual((got["ids"], got["max"], got["na"]), (["fire", "bilge"], "alarm", 2))
        got = json.loads(topics.alarm_summary(items, "T", 5, (), {"bilge": 1.0, "fire": 2.0}))
        self.assertEqual(got["ids"], ["fire", "bilge"])                 # most recent onset first
        got = json.loads(topics.alarm_summary(items, "T", 5, (), {"bilge": 2.0, "fire": 1.0}))
        self.assertEqual(got["ids"], ["bilge", "fire"])
        self.assertEqual(list(got), ["max", "na", "nw", "nu", "nl", "ids", "lost", "seq", "ts"])

    def test_emergency_downgrade_and_lost_flag(self) -> None:
        events = topics.EventEngine(HARDENING_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update("notifications.fire", {"state": "emergency"}, TS, 1.0)
        events.source_state("signalk", False, 2.0)                      # lost alarm stays an emergency
        self.assertEqual(events.emergency_ids(), ["fire"])
        events.source_state("signalk", True, 3.0)
        events.update("notifications.fire", {"state": "alarm"}, TS, 4.0)
        self.assertEqual(events.emergency_ids(), [])


class RepeatedValueTests(unittest.TestCase):
    def test_same_timestamp_with_changing_values_is_not_a_repeat(self) -> None:
        engine = topics.Engine(HARDENING_CONFIG)
        for value in (8.4, 5.0, 1.5):
            engine.update("d", value, TS, 1.0)
        self.assertEqual(engine._state["depth"].value, 1.5)
        self.assertEqual(engine.summary_items(), [("depth", "alarm")])
        self.assertEqual(engine.update("d", 1.5, TS, 2.0), [])         # same timestamp and value: a repeat


class NotificationSubscriptionTests(unittest.TestCase):
    def test_notification_paths_are_instant_and_instruments_unchanged(self) -> None:
        entries = {e["path"]: e for e in topics.subscribe_frame(HARDENING_CONFIG)["subscribe"]}
        self.assertEqual(entries[BILGE], {"path": BILGE, "policy": "instant"})
        self.assertEqual(entries["d"], {"path": "d", "period": 1000, "minPeriod": 1000})


if __name__ == "__main__":
    unittest.main()


NOTE_CONFIG = {
    "heartbeat_s": 5,
    "instruments": CONFIG["instruments"],
    "notifications": {
        "anchor": {"path": "notifications.navigation.anchor", "label": "Anchor"},
        "bilge": {"path": "notifications.bilge", "label": "Bilge", "absent": "unknown"},
    },
}
ANCHOR = "notifications.navigation.anchor"
ANCHOR_TOPIC = "vesselstack/v1/notifications/anchor"
BILGE_TOPIC = "vesselstack/v1/notifications/bilge"


def by_topic(msgs):
    out = {}
    for topic, body, retain in decode(msgs):
        assert retain is True
        out.setdefault(topic, []).append(body)
    return out


class EventEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.events = topics.EventEngine(NOTE_CONFIG)

    def connect(self, now=0.0):
        self.events.source_state("signalk", True, now)
        return now

    def test_topic_and_payload_shape(self) -> None:
        self.assertEqual(topics.notification_topic("anchor"), ANCHOR_TOPIC)
        self.assertEqual(self.events.paths(), [ANCHOR, "notifications.bilge"])
        raw = self.events.tick(0.0)
        self.assertEqual(raw[0][0], ANCHOR_TOPIC)
        self.assertEqual(raw[0][1], '{"v":null,"u":"","st":"missing","sev":"unknown","ts":null,"age":null}')
        self.assertTrue(all(retain for _, _, retain in raw))

    def test_never_connected_is_missing_then_absent_mapping_once_connected(self) -> None:
        self.assertEqual({b["st"] for bodies in by_topic(self.events.tick(0.0)).values() for b in bodies},
                         {"missing"})
        sent = by_topic(self.events.source_state("signalk", True, 1.0))
        self.assertEqual(sent[ANCHOR_TOPIC][0]["st"], "ok")
        # settling: nothing is claimed healthy until SignalK had a chance to resend active alarms
        self.assertEqual(sent[ANCHOR_TOPIC][0]["sev"], "unknown")
        # a connected but silent source (no delta of any kind) stays unknown past the settle time
        self.assertEqual(self.events.tick(1.0 + topics.EVENT_SETTLE_S), [])
        self.events.update("navigation.speedOverGround", 1.0, TS, 1.0 + topics.EVENT_SETTLE_S)   # any delta counts
        later = by_topic(self.events.tick(1.0 + topics.EVENT_SETTLE_S))
        self.assertEqual(later[ANCHOR_TOPIC][0]["sev"], "ok")          # absent defaults to ok
        self.assertNotIn(BILGE_TOPIC, later)                            # unchanged: still ("ok", "unknown")
        beat = by_topic(self.events.tick(1.0 + 5.0))
        self.assertEqual((beat[BILGE_TOPIC][0]["st"], beat[BILGE_TOPIC][0]["sev"]), ("ok", "unknown"))  # absent: unknown

    def test_raise_publishes_immediately_and_never_reads_the_message(self) -> None:
        self.connect()
        out = by_topic(self.events.update(ANCHOR, {"state": "alarm", "message": "SECRET-TEXT", "method": ["sound"]},
                                          TS, 2.0))
        self.assertEqual(list(out), [ANCHOR_TOPIC])
        body = out[ANCHOR_TOPIC][0]
        self.assertEqual((body["st"], body["sev"], body["ts"], body["v"], body["u"]), ("ok", "alarm", TS, None, ""))
        self.assertNotIn("SECRET", json.dumps(out))
        self.assertEqual(list(body), ["v", "u", "st", "sev", "ts", "age"])
        # the same state again is not republished before the heartbeat
        self.assertEqual(self.events.update(ANCHOR, {"state": "alarm"}, TS, 2.5), [])

    def test_state_changes_map_through_severity(self) -> None:
        self.connect()
        seen = []
        for t, state in enumerate(("warn", "emergency", "normal", "alert", "bogus"), start=1):
            out = by_topic(self.events.set("anchor", {"state": state}, TS, float(t)))
            seen.append(out[ANCHOR_TOPIC][0]["sev"])
        self.assertEqual(seen, ["warn", "alarm", "ok", "warn", "unknown"])

    def test_clear_follows_absent_mapping(self) -> None:
        self.connect()
        self.events.set("anchor", {"state": "alarm"}, TS, 1.0)
        self.events.set("bilge", {"state": "alarm"}, TS, 1.0)
        cleared = by_topic(self.events.update(ANCHOR, None, TS, 2.0) + self.events.update("notifications.bilge", None, TS, 2.0))
        self.assertEqual(cleared[ANCHOR_TOPIC][0]["sev"], "ok")
        self.assertEqual(cleared[BILGE_TOPIC][0]["sev"], "unknown")
        self.assertEqual(cleared[ANCHOR_TOPIC][0]["st"], "ok")

    def test_disconnect_makes_everything_stale_and_forgets_alarms(self) -> None:
        self.connect()
        self.events.set("anchor", {"state": "alarm"}, TS, 1.0)
        out = by_topic(self.events.source_state("signalk", False, 5.0))
        for topic in (ANCHOR_TOPIC, BILGE_TOPIC):
            self.assertEqual((out[topic][0]["st"], out[topic][0]["sev"]), ("stale", "unknown"))
            self.assertIsNone(out[topic][0]["age"])
        # a repeat of the same state changes nothing
        self.assertEqual(self.events.source_state("signalk", False, 6.0), [])
        # reconnect: the alarm raised before the outage is not assumed; SignalK re-sends it
        back = by_topic(self.events.source_state("signalk", True, 20.0))
        self.assertEqual((back[ANCHOR_TOPIC][0]["st"], back[ANCHOR_TOPIC][0]["sev"]), ("ok", "unknown"))
        resent = by_topic(self.events.update(ANCHOR, {"state": "alarm"}, TS, 20.5))
        self.assertEqual(resent[ANCHOR_TOPIC][0]["sev"], "alarm")

    def test_stale_message_while_disconnected_never_shows_ok(self) -> None:
        out = by_topic(self.events.set("anchor", {"state": "normal"}, TS, 1.0))
        self.assertEqual(out[ANCHOR_TOPIC][0]["st"], "missing")
        self.assertEqual(out[ANCHOR_TOPIC][0]["sev"], "unknown")

    def test_heartbeat_republishes_every_heartbeat_s(self) -> None:
        self.connect()
        self.events.set("anchor", {"state": "alarm"}, TS, 1.0)
        self.assertEqual(self.events.tick(1.0), [])
        self.assertEqual(self.events.tick(4.9), [])
        self.assertEqual(list(by_topic(self.events.tick(5.0))), [BILGE_TOPIC])  # published at connect, t=0
        beat = by_topic(self.events.tick(6.0))                                # anchor: published at t=1
        self.assertEqual(beat[ANCHOR_TOPIC][0]["sev"], "alarm")
        self.assertEqual(beat[ANCHOR_TOPIC][0]["age"], 5.0)
        self.assertEqual(self.events.tick(6.5), [])
        self.assertEqual(len(self.events.tick(11.0)), 2)

    def test_unknown_ids_and_other_sources_are_ignored(self) -> None:
        self.assertEqual(self.events.set("nope", {"state": "alarm"}, TS, 0.0), [])
        self.assertEqual(self.events.update("notifications.other", {"state": "alarm"}, TS, 0.0), [])
        self.assertEqual(self.events.source_state("ha", True, 0.0), [])
        self.assertFalse(self.events.connected)

    def test_no_notifications_means_no_output(self) -> None:
        engine = topics.EventEngine(CONFIG)
        self.assertEqual(engine.paths(), [])
        self.assertEqual(engine.source_state("signalk", True, 0.0), [])
        self.assertEqual(engine.tick(100.0), [])

    def test_subscribe_frame_includes_notification_paths(self) -> None:
        frame = topics.subscribe_frame(NOTE_CONFIG)
        entries = {e["path"]: e for e in frame["subscribe"]}
        for path in (ANCHOR, "notifications.bilge"):        # events are never debounced
            self.assertEqual(entries[path], {"path": path, "policy": "instant"})
            self.assertNotIn("minPeriod", entries[path])
        self.assertEqual(entries["navigation.speedOverGround"]["period"], 500)
        self.assertEqual(topics.subscribe_frame(CONFIG)["subscribe"],
                         [e for e in frame["subscribe"] if not e["path"].startswith("notifications.")])

    def test_instrument_engine_marks_non_numeric_values_missing(self) -> None:
        engine = topics.Engine({"instruments": {"n": {"path": ANCHOR, "convert": "none", "unit": "",
                                                       "precision": 0, "stale_after_s": 10}}})
        msgs = decode(engine.update(ANCHOR, {"state": "alarm"}, nts(), 0.0))
        self.assertEqual([p["st"] for _, p, _ in msgs], ["missing"])
        self.assertEqual(engine.update(ANCHOR, {"state": "alarm"}, nts(), 0.1), [])


class ClockTests(unittest.TestCase):
    SCHEDULE = {"start": "21:30", "end": "06:15"}   # crosses midnight

    @staticmethod
    def minute(text):
        return topics.hhmm_minutes(text)

    def test_hhmm_parsing(self) -> None:
        self.assertEqual(topics.hhmm_minutes("00:00"), 0)
        self.assertEqual(topics.hhmm_minutes("23:59"), 1439)
        for bad in ("24:00", "12:60", "1:00", "12:0", "12-00", "ab:cd", "", None, 1200, "12:00\n", "١٢:٠٠"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                topics.hhmm_minutes(bad)

    def test_window_crossing_midnight(self) -> None:
        night = lambda hm: topics.in_night_window(self.minute(hm), self.SCHEDULE)  # noqa: E731
        self.assertTrue(night("21:30"))      # start is inclusive
        self.assertTrue(night("23:59"))
        self.assertTrue(night("00:00"))
        self.assertTrue(night("06:14"))
        self.assertFalse(night("06:15"))     # end is exclusive
        self.assertFalse(night("12:00"))
        self.assertFalse(night("21:29"))

    def test_window_inside_one_day(self) -> None:
        schedule = {"start": "13:00", "end": "14:30"}
        night = lambda hm: topics.in_night_window(self.minute(hm), schedule)  # noqa: E731
        self.assertEqual([night(t) for t in ("12:59", "13:00", "14:29", "14:30", "23:00", "00:00")],
                         [False, True, True, False, False, False])

    def test_no_schedule_is_never_night(self) -> None:
        for schedule in (None, {}):
            self.assertFalse(topics.in_night_window(0, schedule))
            self.assertFalse(topics.in_night_window(720, schedule))

    def test_wall_clock_only_so_dst_changes_cannot_shift_the_window(self) -> None:
        # The flag depends on the local hour and minute alone; a clock that jumps (spring
        # forward 01:59 -> 03:00) or repeats (fall back 02:59 -> 02:00) moves with the window.
        from datetime import datetime
        schedule = {"start": "02:30", "end": "03:30"}
        for hm, expected in (("01:59", False), ("03:00", True), ("02:59", True), ("02:00", False)):
            hour, minute = map(int, hm.split(":"))
            state = topics.clock_state(datetime(2026, 3, 29, hour, minute), schedule)
            self.assertEqual(state, (hm, expected), hm)

    def test_clock_state_and_payload_shape(self) -> None:
        from datetime import datetime, timedelta, timezone
        local = datetime(2026, 10, 25, 14, 5, 59, tzinfo=timezone(timedelta(hours=-7)))
        self.assertEqual(topics.clock_state(local, self.SCHEDULE), ("14:05", False))
        payload = topics.clock_payload(("14:05", False), "2026-10-25T21:05:59Z")
        self.assertEqual(payload, '{"hm":"14:05","night":false,"ts":"2026-10-25T21:05:59Z"}')
        self.assertEqual(json.loads(topics.clock_payload(("23:00", True), "t"))["night"], True)

    def test_clock_is_only_wanted_for_header_or_schedule_displays(self) -> None:
        def cfg(**ui):
            return {"displays": {"helm": {"ui": ui}}}
        self.assertFalse(topics.clock_wanted({"displays": {}}))
        self.assertFalse(topics.clock_wanted(cfg()))
        self.assertFalse(topics.clock_wanted(cfg(night="manual", swipe=True, header=False)))
        self.assertTrue(topics.clock_wanted(cfg(header=True)))
        self.assertTrue(topics.clock_wanted(cfg(night="schedule")))
        self.assertTrue(topics.clock_wanted({"displays": {"a": {}, "b": {"ui": {"header": True}}}}))





SEQ_ENGINE_CONFIG = {
    "heartbeat_s": 5,
    "instruments": {
        "depth": {"path": "d", "convert": "none", "unit": "m", "precision": 1, "stale_after_s": 10,
                  "thresholds": {"alarm_below": 4, "warn_below": 6}},
    },
    "notifications": {"anchor": {"path": ANCHOR, "label": "Anchor"}},
}


class LostAlarmTests(unittest.TestCase):
    """An alarm never clears because data stopped: it is "lost" until positive evidence says otherwise."""

    def instruments(self):
        return topics.Engine(SEQ_ENGINE_CONFIG)

    def summary(self, *engines_items):
        items = [i for group in engines_items for i in group]
        return json.loads(topics.alarm_summary(items, "T"))

    def test_alarm_then_stale_is_lost(self) -> None:
        engine = self.instruments()
        engine.update("d", 2.0, nts(), 0.0)
        engine.tick(11.0)
        got = self.summary(engine.summary_items())
        self.assertEqual((got["max"], got["na"], got["nu"], got["nl"], got["ids"], got["lost"]),
                         ("alarm", 1, 0, 1, ["depth"], ["depth"]))
        payload = decode(engine.tick(17.0))[0][1]                  # the heartbeat republishes the item topic
        self.assertEqual((payload["st"], payload["sev"]), ("stale", "unknown"))   # ... unchanged by the latch

    def test_alarm_then_null_or_invalid_is_lost(self) -> None:
        for bad in (None, float("nan"), "x"):
            engine = self.instruments()
            engine.update("d", 2.0, nts(), 0.0)
            engine.update("d", bad, nts(), 1.0)
            self.assertEqual(engine.summary_items(), [("depth", "lost")], repr(bad))
            engine.update("d", bad, nts(), 2.0)                      # repeated: still lost
            self.assertEqual(engine.summary_items(), [("depth", "lost")], repr(bad))

    def test_alarm_then_signalk_disconnect_is_lost_for_instruments_and_notifications(self) -> None:
        engine, events = self.instruments(), topics.EventEngine(SEQ_ENGINE_CONFIG)
        events.source_state("signalk", True, 0.0)
        engine.update("d", 2.0, nts(), 0.0)
        events.update(ANCHOR, {"state": "alarm"}, TS, 0.0)
        engine.source_state(False, 1.0)
        events.source_state("signalk", False, 1.0)
        self.assertEqual(engine.summary_items(), [("depth", "lost")])
        self.assertEqual(events.summary_items(1.0), [("anchor", "lost")])
        got = self.summary(engine.summary_items(), events.summary_items(1.0))
        self.assertEqual((got["max"], got["na"], got["nu"], got["nl"], got["lost"]), ("alarm", 2, 0, 2, ["depth", "anchor"]))
        payload = json.loads(events.tick(6.0)[0][1])
        self.assertEqual((payload["st"], payload["sev"]), ("stale", "unknown"))

    def test_only_an_alarm_is_latched(self) -> None:
        for value in (5.0, 8.0):                                  # warn, ok
            engine = self.instruments()
            engine.update("d", value, nts(), 0.0)
            engine.tick(11.0)
            self.assertEqual(engine.summary_items(), [("depth", "unknown")])
        events = topics.EventEngine(SEQ_ENGINE_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update(ANCHOR, {"state": "warn"}, TS, 0.0)
        events.source_state("signalk", False, 1.0)
        self.assertEqual(events.summary_items(1.0), [("anchor", "unknown")])

    def test_fresh_reading_clears_the_latch(self) -> None:
        for value, want in ((8.0, "ok"), (5.0, "warn"), (2.0, "alarm")):
            engine = self.instruments()
            engine.update("d", 2.0, nts(), 0.0)
            engine.source_state(False, 1.0)
            self.assertEqual(engine.summary_items(), [("depth", "lost")])
            engine.source_state(True, 2.0)
            self.assertEqual(engine.summary_items(), [("depth", "lost")])    # connecting alone proves nothing
            engine.update("d", value, nts(), 3.0)
            self.assertEqual(engine.summary_items(), [("depth", want)])
            engine.tick(20.0)                                                # a later loss of a non-alarm is unknown
            expected = "lost" if want == "alarm" else "unknown"
            self.assertEqual(engine.summary_items(), [("depth", expected)])
        got = self.summary([("depth", "ok")])
        self.assertEqual((got["max"], got["nl"]), ("ok", 0))

    def test_lost_notification_ignores_the_settle_timeout_and_reconnect(self) -> None:
        events = topics.EventEngine(SEQ_ENGINE_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update(ANCHOR, {"state": "alarm"}, TS, 0.0)
        events.source_state("signalk", False, 1.0)
        events.source_state("signalk", True, 2.0)
        for now in (2.5, 2.0 + topics.EVENT_SETTLE_S + 1, 100.0):
            events.tick(now)
            self.assertEqual(events.summary_items(now), [("anchor", "lost")], now)
        payload = json.loads(events.tick(100.0 + 5.0)[0][1])
        self.assertEqual((payload["st"], payload["sev"]), ("ok", "unknown"))   # never a green "absent" while lost

    def test_explicit_delta_clears_a_lost_notification(self) -> None:
        for raw, want in ((None, "ok"), ({"state": "normal"}, "ok"), ({"state": "warn"}, "warn"),
                          ({"state": "alarm"}, "alarm")):
            events = topics.EventEngine(SEQ_ENGINE_CONFIG)
            events.source_state("signalk", True, 0.0)
            events.update(ANCHOR, {"state": "alarm"}, TS, 0.0)
            events.source_state("signalk", False, 1.0)
            events.source_state("signalk", True, 2.0)
            events.update(ANCHOR, raw, TS, 3.0)
            self.assertEqual(events.summary_items(3.0), [("anchor", want)], repr(raw))
        events.source_state("signalk", False, 4.0)                # an alarm again after a live alarm: lost again
        self.assertEqual(events.summary_items(4.0), [("anchor", "lost")])

    def test_unrecognised_notification_state_does_not_clear_the_latch(self) -> None:
        events = topics.EventEngine(SEQ_ENGINE_CONFIG)
        events.source_state("signalk", True, 0.0)
        events.update(ANCHOR, {"state": "alarm"}, TS, 0.0)
        events.source_state("signalk", False, 1.0)
        events.source_state("signalk", True, 2.0)
        events.update(ANCHOR, {"state": "bogus"}, TS, 3.0)
        self.assertEqual(events.summary_items(3.0), [("anchor", "lost")])

    def test_ids_order_is_live_then_lost_then_warn_and_capped(self) -> None:
        got = self.summary([("w", "warn"), ("l1", "lost"), ("a", "alarm"), ("u", "unknown"), ("l2", "lost")])
        self.assertEqual((got["max"], got["na"], got["nw"], got["nu"], got["nl"]), ("alarm", 3, 1, 1, 2))
        self.assertEqual(got["ids"], ["a", "l1", "l2", "w"])
        self.assertEqual(got["lost"], ["l1", "l2"])
        only_lost = self.summary([("w", "warn"), ("l1", "lost"), ("ok", "ok")])
        self.assertEqual((only_lost["max"], only_lost["ids"]), ("alarm", ["l1", "w"]))
        many = self.summary([(f"a{i}", "alarm") for i in range(10)] + [(f"l{i}", "lost") for i in range(20)])
        self.assertEqual(many["na"], 30)
        self.assertEqual(many["nl"], 20)
        self.assertEqual(many["ids"], [f"a{i}" for i in range(10)] + [f"l{i}" for i in range(6)])
        self.assertEqual(many["lost"], [f"l{i}" for i in range(16)])

    def test_ha_alarm_then_disconnect_or_unavailable_is_lost_until_a_usable_state(self) -> None:
        engine = topics.HaEngine(HA_CONFIG)
        engine.source_state(True, 0.0)
        engine.set_state("sensor.temp", "41", "t", 0.0)
        engine.source_state(False, 1.0)
        self.assertEqual(dict(engine.summary_items())["temp"], "lost")
        engine.source_state(True, 2.0)
        self.assertEqual(dict(engine.summary_items())["temp"], "lost")
        engine.set_state("sensor.temp", "25", "t", 3.0)
        self.assertEqual(dict(engine.summary_items())["temp"], "ok")
        for bad in ("unavailable", "unknown", "nan", None):
            engine.set_state("sensor.temp", "41", "t", 4.0)
            engine.set_state("sensor.temp", bad, "t", 5.0)
            self.assertEqual(dict(engine.summary_items())["temp"], "lost", repr(bad))
            engine.set_state("sensor.temp", "unavailable", "t", 6.0)           # stays lost
            self.assertEqual(dict(engine.summary_items())["temp"], "lost", repr(bad))
            engine.set_state("sensor.temp", "41", "t", 7.0)                    # alarm again: live, latch cleared
            self.assertEqual(dict(engine.summary_items())["temp"], "alarm", repr(bad))
            engine.set_state("sensor.temp", "25", "t", 8.0)

    def test_ha_item_that_was_only_warn_is_not_latched(self) -> None:
        engine = topics.HaEngine(HA_CONFIG)
        engine.source_state(True, 0.0)
        engine.set_state("binary_sensor.bilge", "on", "t", 0.0)
        engine.source_state(False, 1.0)
        self.assertEqual(dict(engine.summary_items())["bilge"], "unknown")

    def test_an_item_removed_from_the_configuration_is_gone(self) -> None:
        engine = self.instruments()
        engine.update("d", 2.0, nts(), 0.0)
        engine.source_state(False, 1.0)
        self.assertEqual(engine.summary_items(), [("depth", "lost")])
        rebuilt = topics.Engine(dict(SEQ_ENGINE_CONFIG, instruments={}))      # the bridge rebuilds engines from the config
        self.assertEqual(rebuilt.summary_items(), [])
        self.assertIsNone(topics.alarm_summary(rebuilt.summary_items(), "T"))


class RepeatedTimestampTests(unittest.TestCase):
    """Slice S5: a delta with the same timestamp as the last accepted one is a re-sent old value."""

    def setUp(self) -> None:
        self.engine = topics.Engine(CONFIG)

    def sog(self, msgs):
        return [json.loads(p) for t, p, _ in msgs if t.endswith("/sog")]

    def test_a_repeated_timestamp_does_not_refresh_and_the_instrument_goes_stale_on_schedule(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        for now in (104.0, 108.0, 110.0):
            self.assertEqual(self.engine.update(SOG, 6.0 * KN, TS, now), [])       # re-sent: ignored
        stale = self.sog(self.engine.tick(110.5))
        self.assertEqual((stale[0]["st"], stale[0]["v"], stale[0]["age"]), ("stale", None, 10.5))

    def test_a_stale_instrument_stays_stale_when_the_old_value_is_re_sent(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        self.engine.tick(111.0)
        self.assertEqual(self.engine.update(SOG, 6.0 * KN, TS, 112.0), [])
        self.assertEqual(dict(self.engine.summary_items()), {})
        self.assertEqual(self.engine._state["sog"].state, "stale")
        self.assertEqual(self.sog(self.engine.tick(116.5))[0]["st"], "stale")     # heartbeat: still stale

    def test_a_stale_instrument_stays_stale_after_a_reconnect_re_sends_the_cached_value(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        self.engine.source_state(False, 101.0)
        self.engine.source_state(True, 102.0)
        self.assertEqual(self.engine.update(SOG, 6.0 * KN, TS, 102.1), [])
        self.assertEqual(self.engine._state["sog"].state, "stale")

    def test_a_different_timestamp_is_fresh_again_newer_or_older(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        self.engine.tick(111.0)
        back = self.sog(self.engine.update(SOG, 6.0 * KN, "2026-01-01T00:00:01.000Z", 112.0))
        self.assertEqual((back[0]["st"], back[0]["v"]), ("ok", 6.0))
        older = self.sog(self.engine.update(SOG, 7.0 * KN, "2025-12-31T23:59:59.000Z", 113.0))
        self.assertEqual((older[0]["st"], older[0]["v"]), ("ok", 7.0))

    def test_the_comparison_is_per_instrument_and_per_path(self) -> None:
        self.engine.update(SOG, 6.0 * KN, TS, 100.0)
        depth = self.engine.update("environment.depth.belowTransducer", 3.0, TS, 100.0)
        self.assertEqual(len(depth), 1)       # another instrument with the same timestamp is not a repeat

    def test_without_a_timestamp_the_behaviour_is_unchanged(self) -> None:
        self.engine.update(SOG, 6.0 * KN, None, 100.0)
        self.engine.tick(105.0)
        self.assertEqual(self.engine._state["sog"].received, 100.0)
        self.engine.update(SOG, 6.0 * KN, None, 109.0)
        self.assertEqual(self.engine._state["sog"].received, 109.0)
        self.engine.update(SOG, 6.0 * KN, 12345, 112.0)                    # a non-string timestamp is "none"
        self.assertEqual(self.engine._state["sog"].received, 112.0)

    def test_a_missing_timestamp_is_logged_once_per_instrument(self) -> None:
        with self.assertLogs(topics.LOG, level="INFO") as logs:
            for now in (1.0, 2.0, 3.0):
                self.engine.update(SOG, 6.0 * KN, None, now)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("sog", logs.output[0])

    def test_a_repeated_null_is_ignored_too(self) -> None:
        self.assertEqual(len(self.engine.update(SOG, None, TS, 1.0)), 1)
        self.assertEqual(self.engine.update(SOG, None, TS, 2.0), [])


class UnitTagTests(unittest.TestCase):
    """Slice S6: ``cu`` identifies the conversion, unit and precision a number was produced with."""

    def test_the_tag_is_eight_hex_characters_and_stable(self) -> None:
        tag = topics.unit_tag("m/s->kn", "kn", 1)
        self.assertRegex(tag, r"^[0-9a-f]{8}$")
        self.assertEqual(tag, topics.unit_tag("m/s->kn", "kn", 1))
        import hashlib
        self.assertEqual(tag, hashlib.sha256(b"m/s->kn|kn|1").hexdigest()[:8])

    def test_the_tag_changes_with_each_input(self) -> None:
        base = topics.unit_tag("m/s->kn", "kn", 1)
        self.assertNotEqual(base, topics.unit_tag("m/s->kmh", "kn", 1))
        self.assertNotEqual(base, topics.unit_tag("m/s->kn", "km/h", 1))
        self.assertNotEqual(base, topics.unit_tag("m/s->kn", "kn", 2))

    def test_numeric_instruments_carry_cu_last_and_notifications_do_not(self) -> None:
        engine = topics.Engine(CONFIG)
        for _, body, _ in decode(engine.tick(0.0)):          # missing payloads carry it too
            self.assertRegex(body["cu"], r"^[0-9a-f]{8}$")
        body = decode(engine.update(SOG, 6.0 * KN, TS, 1.0))[0][1]
        self.assertEqual(body["cu"], topics.unit_tag("m/s->kn", "kn", 1))
        self.assertEqual(list(body)[-1], "cu")
        events = topics.EventEngine(NOTE_CONFIG)
        events.source_state("signalk", True, 0.0)
        for _, note, _ in decode(events.tick(10.0)):
            self.assertNotIn("cu", note)

    def test_ha_numeric_items_carry_cu_and_other_kinds_do_not(self) -> None:
        engine = topics.HaEngine(HA_CONFIG)
        engine.source_state(True, 0.0)
        out = {t.rsplit("/", 1)[1]: json.loads(p) for t, p, _ in engine.tick(10.0)}
        self.assertEqual(out["temp"]["cu"], topics.unit_tag("ha", "C", 1))
        self.assertNotIn("cu", out["bilge"])
        self.assertNotIn("cu", out["shore"])
