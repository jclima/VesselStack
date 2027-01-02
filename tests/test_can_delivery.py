"""NMEA 2000 delivery check (scripts/vesselstack-can-delivery.py): SocketCAN frames against Signal K.

Everything here is synthetic: fictional frames, fictional Signal K trees and a fake socket. Nothing opens a real
CAN socket, reads this computer's interfaces or reaches a network.
"""
import contextlib
import importlib.util
import io
import json
import struct
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vesselstack-can-delivery.py"
spec = importlib.util.spec_from_file_location("vesselstack_can_delivery", SCRIPT)
cd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cd)

LABEL = "vesselstack-n2k-can0"       # the provider id configure-signalk-datapath.py writes
OTHER = "fictional-wifi-gateway"     # a second, fictional Signal K connection carrying the same bus
TOKEN = "fictional-signalk-read-token-0123456789"
NOW = 1_800_000_000.0                # 2027-01-15, fictional
OLD = NOW - 48 * 3600                # two days before


def can_id(pgn, source, priority=2, destination=255):
    """A 29-bit NMEA 2000 identifier with the extended-frame flag, as the kernel hands it to a raw socket."""
    dp, pf, ps = (pgn >> 16) & 1, (pgn >> 8) & 0xFF, pgn & 0xFF
    if pf < 240:
        ps = destination
    return cd.CAN_EFF_FLAG | (priority << 26) | (dp << 24) | (pf << 16) | (ps << 8) | source


def stamp(epoch):
    return cd.iso(epoch)


def leaf(value, source, when, pgn=None, values=None):
    node = {"value": value, "$source": source, "timestamp": stamp(when)}
    if pgn is not None:
        node["pgn"] = pgn
    if values is not None:
        node["values"] = values
    return node


def tree(when, engine=True, tanks=True, battery_source="fictional-shunt.1", battery_when=None, label=LABEL, pgn_fields=True):
    """A fictional vessels/self tree: engine and tank values from the CAN connection, battery from another source."""
    p = (lambda n: n) if pgn_fields else (lambda n: None)
    doc = {"name": "FICTIONAL TEST BOAT", "mmsi": "000000000",
           "electrical": {"batteries": {"house": {"voltage": leaf(12.9, battery_source, battery_when or NOW)}}}}
    if engine:
        doc["propulsion"] = {"port": {"revolutions": leaf(25.0, f"{label}.35", when, p(127488),
                                                          {f"{label}.35": {"value": 25.0, "timestamp": stamp(when), "pgn": p(127488)}}),
                                      "temperature": leaf(350.0, f"{label}.35", when, p(127489))}}
    if tanks:
        doc["tanks"] = {"fuel": {"0": {"currentLevel": leaf(0.5, f"{label}.36", when, p(127505),),
                                       "meta": {"timestamp": "not a leaf"}}}}
    return doc


def provider(pid=LABEL, interface="can0", enabled=True, nested=True):
    options = {"logging": False, "type": "NMEA2000"}
    if nested:
        options["subOptions"] = {"type": "canbus-canboatjs", "interface": interface}
    else:
        options["interface"] = interface
    return {"id": pid, "enabled": enabled, "pipeElements": [{"type": "providers/simple", "options": options}]}


ENGINE = [can_id(127488, 35)] * 25 + [can_id(127489, 35)] * 5
TANKS = [can_id(127505, 36)] * 2
HOUSEKEEPING = [can_id(60928, 35), can_id(59904, 40), can_id(126993, 35)]


class FakeSocket:
    def __init__(self, frames, fail_bind=False):
        self.frames, self.fail_bind = list(frames), fail_bind
        self.options, self.bound, self.closed, self.timeouts = [], None, False, []

    def setsockopt(self, level, name, value):
        self.options.append((level, name, value))

    def bind(self, address):
        if self.fail_bind:
            raise OSError(19, "No such device")
        self.bound = address

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def recv(self, size):
        if not self.frames:
            raise TimeoutError
        frame = self.frames.pop(0)
        return frame if isinstance(frame, bytes) else struct.pack("=IB3x8s", frame, 8, b"\x00" * 8)

    def close(self):
        self.closed = True

    def __getattr__(self, name):   # send, sendto, sendmsg, write ... must never be used
        raise AssertionError(f"the delivery check used socket.{name}")


class FakeIo(cd.Io):
    def __init__(self):
        self.clock, self.mono = NOW, 5000.0
        self.sysfs = {("can0", "flags"): "0x1", ("can0", "statistics/rx_packets"): ["1000", "1100"]}
        self.trees = [tree(OLD), tree(OLD)]      # read before and after the listening window
        self.status = 200
        self.raw = None
        self.frames = ENGINE + TANKS + HOUSEKEEPING
        self.capture_error = None
        self.captures = 0
        self.requests = []
        self.settings_doc = {"pipedProviders": [provider()]}
        self.units = {}
        self.backup = False
        self.resume = False
        self.installing = False
        self.addresses = set()       # this computer's interface addresses (besides loopback)
        self.settings_reads = 0

    def now(self):
        return self.clock

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.mono += seconds
        self.clock += seconds

    def read_sysfs(self, interface, name):
        value = self.sysfs.get((interface, name))
        if isinstance(value, list):
            return value.pop(0) if len(value) > 1 else value[0]
        return value

    def http_get(self, url, headers, timeout):
        self.requests.append((url, dict(headers)))
        if self.status is None:
            raise OSError("ConnectionRefusedError")
        if self.raw is not None:
            return self.status, self.raw
        body = self.trees.pop(0) if len(self.trees) > 1 else self.trees[0]
        return self.status, json.dumps(body).encode()

    def capture(self, interface, seconds, limit):
        self.captures += 1
        self.sleep(seconds)
        if self.capture_error:
            raise cd.CaptureUnavailable(self.capture_error)
        return list(self.frames)

    def signalk_settings(self, data_dir):
        self.settings_reads += 1
        return self.settings_doc

    def local_addresses(self, environ):
        return set(self.addresses)

    def unit_show(self, unit):
        return self.units.get(unit)

    def backup_running(self):
        return self.backup

    def resume_pending(self):
        return self.resume

    def install_pending(self, root):
        return self.installing


SETTINGS = {"SOCKETCAN_ENABLE": "true", "SOCKETCAN_INTERFACE": "can0", "SIGNALK_MODE": "docker",
            "SIGNALK_URL": "http://127.0.0.1:3000", "SIGNALK_READ_TOKEN": TOKEN, "VESSELSTACK_DATA": "/fictional/data"}


def run(io=None, **changes):
    io = io or FakeIo()
    settings = dict(SETTINGS, **changes)
    return cd.check(settings, io), io


class DecodeTests(unittest.TestCase):
    def test_pdu2_identifier_keeps_the_group_extension(self):
        self.assertEqual(cd.decode(can_id(127488, 35)), (127488, 35))
        self.assertEqual(cd.decode(can_id(130306, 7, priority=3)), (130306, 7))

    def test_pdu1_identifier_drops_the_destination(self):
        self.assertEqual(cd.decode(can_id(59904, 40, destination=35)), (59904, 40))
        self.assertEqual(cd.decode(can_id(126208, 12, destination=200)), (126208, 12))

    def test_data_page_bit(self):
        self.assertEqual(cd.decode(can_id(0x1F801, 3)), (0x1F801, 3))   # 129025

    def test_source_references(self):
        self.assertEqual(cd.split_source(f"{LABEL}.35"), (LABEL, 35))
        self.assertEqual(cd.split_source(f"{LABEL}.c0788c00e7e04312"), (LABEL, None))   # Signal K's "use CAN name"
        self.assertEqual(cd.split_source("owner.label.with.dots.12"), ("owner.label.with.dots", 12))
        self.assertEqual(cd.split_source(f"{LABEL}.254"), (LABEL, None))    # 254/255 are not device addresses
        self.assertEqual(cd.split_source("plain"), ("plain", None))
        for bad in (None, 35, "", ".35", ["x"]):
            self.assertIsNone(cd.split_source(bad), bad)

    def test_timestamps(self):
        self.assertEqual(cd.parse_time("2027-01-15T08:00:00.000Z"), cd.parse_time("2027-01-15T08:00:00Z"))
        self.assertAlmostEqual(cd.parse_time("2027-01-15T08:00:00.5Z") - cd.parse_time("2027-01-15T08:00:00Z"), 0.5)
        self.assertEqual(cd.parse_time("2027-01-15T10:00:00+02:00"), cd.parse_time("2027-01-15T08:00:00Z"))
        self.assertAlmostEqual(cd.parse_time("2027-01-15T08:00:00.123456789Z") % 1, 0.123456, places=5)
        for bad in (None, 1800000000, True, "", "yesterday", "2027-13-40T99:00:00Z", "2027-01-15 08:00:00", "2027-01-15T08:00:00"):
            self.assertIsNone(cd.parse_time(bad), bad)

    def test_leaves_read_every_source_and_skip_meta(self):
        leaves = cd.leaves(tree(OLD))
        refs = {(item.path, item.label, item.address, item.pgn) for item in leaves}
        self.assertIn(("propulsion.port.revolutions", LABEL, 35, 127488), refs)
        self.assertIn(("tanks.fuel.0.currentLevel", LABEL, 36, 127505), refs)
        self.assertIn(("electrical.batteries.house.voltage", "fictional-shunt", 1, None), refs)
        self.assertFalse(any(item.path.endswith("meta") for item in leaves))
        self.assertEqual(len([item for item in leaves if item.path == "propulsion.port.revolutions"]), 2)   # leaf + values entry

    def test_malformed_trees_give_no_leaves(self):
        for doc in (None, [], "text", {"a": {"value": 1, "$source": 7, "timestamp": "x"}},
                    {"a": {"value": 1, "$source": "x.1", "timestamp": "bad"}}, {"a": {"values": "nope"}}):
            self.assertEqual(cd.leaves(doc), [], doc)
        deep = current = {}
        for _ in range(200):
            current["n"] = {}
            current = current["n"]
        current["leaf"] = leaf(1, "x.1", NOW)
        self.assertEqual(cd.leaves(deep), [])   # too deep: ignored, never a crash

    def test_interface_labels(self):
        self.assertEqual(cd.interface_labels({"pipedProviders": [provider()]}, "can0"), {LABEL})
        self.assertEqual(cd.interface_labels({"pipedProviders": [provider("own-n2k", nested=False)]}, "can0"), {"own-n2k"})
        self.assertEqual(cd.interface_labels({"pipedProviders": [provider(interface="can1")]}, "can0"), set())
        self.assertEqual(cd.interface_labels({"pipedProviders": [provider(enabled=False)]}, "can0"), set())
        self.assertEqual(cd.interface_labels({}, "can0"), set())
        self.assertEqual(cd.interface_labels({"pipedProviders": [{"id": 5, "pipeElements": "x"}, "x", provider()]}, "can0"), {LABEL})
        for doc in (None, [], "text", {"pipedProviders": "x"}):
            self.assertIsNone(cd.interface_labels(doc, "can0"), doc)


class VerdictTests(unittest.TestCase):
    def test_the_outage_silent_can_with_a_healthy_api(self):
        """The reported failure: engine frames on the bus, Signal K answers, its CAN values are two days old."""
        result, io = run()
        self.assertEqual(result["verdict"], "not_delivered")
        self.assertEqual(result["level"], "warn")
        self.assertEqual(result["frames"], 32 + 3)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["categories"], ["engine", "tank"])
        self.assertEqual(result["newest_age_s"], 48 * 3600 + 3)
        text = result["summary"]
        self.assertIn("including engine and tank messages", text)
        self.assertIn("can0", text)
        self.assertIn("engine", text)
        self.assertIn("2 days", text)
        self.assertIn("Nothing was restarted", cd.doctor_lines(result)[-1] + " ".join(cd.doctor_lines(result)))

    def test_delivered_when_a_matching_value_moves_on(self):
        io = FakeIo()
        io.trees = [tree(NOW - 1), tree(NOW + 2.5)]
        result, _ = run(io)
        self.assertEqual(result["verdict"], "delivered")
        self.assertEqual(result["level"], "ok")
        self.assertEqual(result["updated"], 3)

    def test_a_value_that_first_appears_counts_as_delivered(self):
        io = FakeIo()
        io.trees = [tree(OLD, engine=False, tanks=False), tree(NOW + 2.5)]
        self.assertEqual(run(io)[0]["verdict"], "delivered")

    def test_fresh_signalk_with_no_can_values_at_all_is_not_verified(self):
        """After a Signal K restart that never opened the CAN connection, nothing from it is in the tree: without a
        source that reported before, that is "not verified", never a pass and never a degraded verdict."""
        io = FakeIo()
        io.trees = [tree(OLD, engine=False, tanks=False)]
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"], result["level"]), ("unknown", "no_source_evidence", "info"))
        self.assertIn("not verified", result["summary"])
        self.assertIn("engine and tank", result["summary"])
        self.assertIsNone(result["newest_age_s"])

    def test_quiet_bus_is_never_a_fault(self):
        io = FakeIo()
        io.frames = []
        io.sysfs[("can0", "statistics/rx_packets")] = ["1000", "1000"]
        result, _ = run(io)
        self.assertEqual(result["verdict"], "quiet")
        self.assertEqual(result["level"], "info")
        self.assertIn("engines and instruments are off", result["summary"])

    def test_only_housekeeping_frames_cannot_be_compared(self):
        io = FakeIo()
        io.frames = HOUSEKEEPING * 5 + [can_id(129038, 50)] * 4 + [can_id(65280, 35)] * 3   # claims, AIS, proprietary
        result, _ = run(io)
        self.assertEqual(result["verdict"], "unknown")
        self.assertEqual(result["reason"], "no_comparable")

    def test_one_stray_frame_is_too_little(self):
        io = FakeIo()
        io.frames = [can_id(127488, 35)] + HOUSEKEEPING
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "too_few_frames"))

    def test_partial_delivery_is_reported_but_not_a_fault(self):
        io = FakeIo()
        before, after = tree(OLD), tree(OLD)
        after["propulsion"]["port"]["revolutions"] = leaf(25.0, f"{LABEL}.35", NOW + 2.5, 127488)
        io.trees = [before, after]
        result, _ = run(io)
        self.assertEqual(result["verdict"], "partial")
        self.assertEqual(result["level"], "ok")
        self.assertGreaterEqual(result["not_updated"], 1)
        self.assertIn("did not update", " ".join(cd.doctor_lines(result)))

    def test_alternative_connection_carries_the_same_devices(self):
        io = FakeIo()
        io.settings_doc = {"pipedProviders": [provider(), provider(OTHER, interface="unused-gateway")]}
        io.trees = [tree(OLD, label=OTHER), tree(NOW + 2.5, label=OTHER)]
        result, _ = run(io)
        self.assertEqual(result["verdict"], "alternative")
        self.assertEqual(result["level"], "info")

    def test_an_unrelated_source_with_the_same_number_is_not_an_alternative(self):
        """With PGNs in the tree, a moving non-NMEA 2000 value whose reference ends in .35 proves nothing."""
        io = FakeIo()
        before, after = tree(OLD, battery_source="fictional-plugin.35"), tree(OLD, battery_source="fictional-plugin.35", battery_when=NOW + 2.5)
        io.trees = [before, after]
        self.assertEqual(run(io)[0]["verdict"], "not_delivered")

    def test_alternative_is_found_without_pgn_fields_too(self):
        io = FakeIo()
        io.trees = [tree(OLD, label=OTHER, pgn_fields=False), tree(NOW + 2.5, label=OTHER, pgn_fields=False)]
        self.assertEqual(run(io)[0]["verdict"], "alternative")

    def test_without_pgn_fields_the_connection_label_still_decides(self):
        io = FakeIo()
        io.trees = [tree(OLD, pgn_fields=False)]
        self.assertEqual(run(io)[0]["verdict"], "not_delivered")
        io = FakeIo()
        io.trees = [tree(OLD, pgn_fields=False), tree(NOW + 2.5, pgn_fields=False)]
        self.assertEqual(run(io)[0]["verdict"], "delivered")

    def test_unreadable_signalk_settings_needs_pgn_evidence(self):
        io = FakeIo()
        io.settings_doc = None
        self.assertEqual(run(io)[0]["verdict"], "not_delivered")       # matching source address and PGN, two days old
        io = FakeIo()
        io.settings_doc = None
        io.trees = [tree(OLD, pgn_fields=False, label="owner-named-n2k")]   # a label that names no interface
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "source_unknown"))
        io = FakeIo()   # ... but Signal K's own "can0.35" style label identifies the connection without settings.json
        io.settings_doc = None
        io.trees = [tree(OLD, pgn_fields=False, label="can0")]
        self.assertEqual(run(io)[0]["verdict"], "not_delivered")

    def test_no_connection_reads_the_interface(self):
        io = FakeIo()
        io.settings_doc = {"pipedProviders": [provider(enabled=False)]}
        result, _ = run(io)
        self.assertEqual(result["verdict"], "not_configured")
        self.assertEqual(io.captures, 0)

    def test_paths_with_source_priorities_are_left_out(self):
        io = FakeIo()
        io.settings_doc = {"pipedProviders": [provider()],
                           "sourcePriorities": {"propulsion.port.revolutions": [{"sourceRef": "x.1"}],
                                                "propulsion.port.temperature": [], "tanks.fuel.0.currentLevel": []}}
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "no_comparable"))

    def test_navigation_fallback_is_skipped_when_priorities_exist(self):
        """A GPS at address 3 reported its heading before; now it sends position types Signal K has not shown."""
        def gps_tree():
            doc = tree(OLD, engine=False, tanks=False)
            doc["navigation"] = {"headingMagnetic": leaf(1.0, f"{LABEL}.3", OLD, 127250)}
            return doc
        io = FakeIo()
        io.trees = [gps_tree()]
        io.frames = [can_id(129025, 3)] * 10 + [can_id(129026, 3)] * 4
        io.settings_doc = {"pipedProviders": [provider()], "sourcePriorities": {"navigation.position": []}}
        self.assertEqual(run(io)[0]["reason"], "no_comparable")
        io = FakeIo()
        io.trees = [gps_tree()]
        io.frames = [can_id(129025, 3)] * 10 + [can_id(129026, 3)] * 4
        self.assertEqual(run(io)[0]["verdict"], "not_delivered")

    def test_clock_in_the_past_does_not_change_the_verdict(self):
        io = FakeIo()
        io.trees = [tree(NOW + 7200), tree(NOW + 7200)]   # values stamped two hours "ahead": the clock was set back
        result, _ = run(io)
        self.assertEqual(result["verdict"], "not_delivered")
        self.assertIsNone(result["newest_age_s"])
        self.assertIn("clock", result["summary"])
        io = FakeIo()
        io.trees = [tree(NOW + 7200), tree(NOW + 7201)]
        self.assertEqual(run(io)[0]["verdict"], "delivered")

    def test_listener_unavailable_falls_back_to_the_counter(self):
        io = FakeIo()
        io.capture_error = "PermissionError"
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "listener_unavailable"))
        self.assertEqual(result["listener"], "unavailable")
        self.assertEqual(result["frames"], 100)
        io = FakeIo()
        io.capture_error = "PermissionError"
        io.trees = [tree(OLD), tree(NOW + 2.5)]
        self.assertEqual(run(io)[0]["verdict"], "delivered")
        io = FakeIo()
        io.capture_error = "PermissionError"
        io.sysfs[("can0", "statistics/rx_packets")] = ["1000", "1000"]
        self.assertEqual(run(io)[0]["verdict"], "quiet")
        io = FakeIo()
        io.capture_error = "PermissionError"
        io.sysfs[("can0", "statistics/rx_packets")] = ["junk", "1000"]
        self.assertEqual(run(io)[0]["reason"], "listener_unavailable")

    def test_signalk_answers(self):
        for status, raw, reason in ((None, None, "signalk_unreachable"), (503, None, "signalk_unreachable"),
                                    (401, None, "signalk_unauthorized"), (403, None, "signalk_unauthorized"),
                                    (200, b"{not json", "signalk_malformed"), (200, b"[1, 2]", "signalk_malformed")):
            io = FakeIo()
            io.status, io.raw = status, raw
            result, _ = run(io)
            self.assertEqual((result["verdict"], result["reason"]), ("unknown", reason), status)
            self.assertEqual(result["level"], "info")
            self.assertEqual(io.captures, 0, reason)
        io = FakeIo()
        io.status = 401
        self.assertIn("signalk-token", " ".join(cd.doctor_lines(run(io)[0])))

    def test_signalk_going_away_during_the_window(self):
        io = FakeIo()

        def second_read_fails(url, headers, timeout, first=[True]):
            if first[0]:
                first[0] = False
                return 200, json.dumps(tree(OLD)).encode()
            raise OSError("ConnectionRefusedError")
        io.http_get = second_read_fails
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "signalk_unreachable"))

    def test_the_read_token_is_sent_and_never_shown(self):
        result, io = run()
        self.assertTrue(io.requests[0][0].endswith("/signalk/v1/api/vessels/self"))
        self.assertEqual(io.requests[0][1].get("Authorization"), f"Bearer {TOKEN}")
        dumped = json.dumps(result) + "\n".join(cd.doctor_lines(result))
        for private in (TOKEN, "000000000", "FICTIONAL TEST BOAT", LABEL, ".35", "address 35", "127488"):
            self.assertNotIn(private, dumped, private)
        result, io = run(SIGNALK_READ_TOKEN="")
        self.assertNotIn("Authorization", io.requests[0][1])

    def test_maintenance_and_stops_pause_the_check(self):
        cases = []
        io = FakeIo(); io.resume = True; cases.append((io, {}, "paused"))
        io = FakeIo(); io.backup = True; cases.append((io, {}, "paused"))
        io = FakeIo(); io.units["vesselstack-signalk.service"] = ("inactive", 0); cases.append((io, {"SIGNALK_MODE": "native"}, "stopped"))
        io = FakeIo(); io.units["vesselstack-signalk.service"] = ("activating", 0); cases.append((io, {"SIGNALK_MODE": "native"}, "starting"))
        io = FakeIo(); io.units["vesselstack-signalk.service"] = ("active", int((io.mono - 30) * 1e6)); cases.append((io, {"SIGNALK_MODE": "native"}, "starting"))
        for io, changes, verdict in cases:
            result, _ = run(io, **changes)
            self.assertEqual(result["verdict"], verdict, changes)
            self.assertEqual(result["level"], "info")
            self.assertEqual(io.captures, 0)
            self.assertEqual(io.requests, [])
        io = FakeIo(); io.installing = True
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("paused", "install"))
        self.assertIn("installation or update", result["summary"])
        io = FakeIo()   # Docker: vesselstackctl doctor passes the container's start time
        result, _ = run(io, VESSELSTACK_SIGNALK_STARTED_AT=cd.iso(NOW - 30)[:-1] + "123456Z")
        self.assertEqual((result["verdict"], io.captures), ("starting", 0))
        for started in (cd.iso(NOW - 600), "", "garbage", cd.iso(NOW + 3600)):   # old, missing, unreadable, clock set back
            io = FakeIo()
            self.assertEqual(run(io, VESSELSTACK_SIGNALK_STARTED_AT=started)[0]["verdict"], "not_delivered", started)
        io = FakeIo()
        io.units["vesselstack-signalk.service"] = ("active", int((io.mono - 600) * 1e6))
        self.assertEqual(run(io, SIGNALK_MODE="native")[0]["verdict"], "not_delivered")
        io = FakeIo()   # native, but systemctl gives no answer: judged as usual
        self.assertEqual(run(io, SIGNALK_MODE="native")[0]["verdict"], "not_delivered")

    def test_interface_missing_or_down(self):
        io = FakeIo()
        io.sysfs = {}
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("offline", "interface_missing"))
        self.assertEqual(result["level"], "warn")
        io = FakeIo()
        io.sysfs[("can0", "flags")] = "0x1002"
        result, _ = run(io)
        self.assertEqual((result["verdict"], result["reason"]), ("offline", "interface_down"))
        self.assertEqual(io.captures, 0)

    def test_not_applicable(self):
        for changes in ({"SOCKETCAN_ENABLE": "false"}, {"SIGNALK_MODE": "something-else"},
                        {"VESSELSTACK_DISABLED_COMPONENTS": "influxdb,signalk"}):
            result, io = run(**changes)
            self.assertEqual(result["verdict"], "not_applicable", changes)
            self.assertEqual(cd.doctor_lines(result), [])
            self.assertEqual((io.captures, io.requests), (0, []))

    def test_interface_name_is_validated_before_use(self):
        for name in ("../../etc", "can0/../x", "eth0", "can0;reboot", "c" * 40):
            io = FakeIo()
            result, _ = run(io, SOCKETCAN_INTERFACE=name)
            self.assertEqual((result["verdict"], result["reason"]), ("unknown", "interface_invalid"), name)
            self.assertEqual(io.captures, 0)
        self.assertEqual(run(SOCKETCAN_INTERFACE="")[0]["interface"], "can0")
        io = FakeIo()
        io.sysfs = {("vcan0", "flags"): "0x41", ("vcan0", "statistics/rx_packets"): "5"}
        io.settings_doc = {"pipedProviders": [provider("vesselstack-n2k-vcan0", interface="vcan0")]}
        io.trees = [tree(OLD, label="vesselstack-n2k-vcan0")]
        self.assertEqual(run(io, SOCKETCAN_INTERFACE="vcan0")[0]["verdict"], "not_delivered")

    def test_large_or_odd_frames(self):
        io = FakeIo()
        io.frames = ENGINE + [0x123, cd.CAN_EFF_FLAG | cd.CAN_RTR_FLAG | 0x1234, cd.CAN_ERR_FLAG | 0x4]   # 11-bit, remote, error
        self.assertEqual(run(io)[0]["frames"], 30)


EXISTING = {"SIGNALK_MODE": "existing"}


def existing_io(label="can0", **trees):
    """An owner's own Signal K on this computer: its connection is called can0, so values carry "can0.<address>"."""
    io = FakeIo()
    io.settings_doc = {"pipedProviders": []}     # VesselStack's managed settings.json: not the owner's server
    io.trees = [tree(OLD, label=label)]
    io.units["vesselstack-signalk.service"] = ("inactive", 0)   # no managed Signal K in existing mode
    return io


class ExistingModeTests(unittest.TestCase):
    """SIGNALK_MODE=existing: the owner's own Signal K, judged only when it provably runs on this computer."""

    def test_the_reported_incident_existing_signalk_on_this_computer(self):
        for url in ("http://127.0.0.1:3000", "http://localhost:3000", "http://[::1]:3000", "https://127.0.0.1:3443/"):
            io = existing_io()
            result, _ = run(io, SIGNALK_URL=url, **EXISTING)
            self.assertEqual(result["verdict"], "not_delivered", url)
            self.assertEqual(result["mode"], "existing")
            self.assertEqual(io.settings_reads, 0)      # the managed settings.json says nothing about the owner's server
            self.assertEqual(io.requests[0][1]["Authorization"], f"Bearer {TOKEN}")
        self.assertTrue(run(existing_io(), SIGNALK_URL="http://localhost:3000", **EXISTING)[1].requests[0][0]
                        .startswith("http://127.0.0.1:3000/"))   # the literal address is used, never a lookup

    def test_existing_mode_advice_does_not_promise_a_restart(self):
        result, _ = run(existing_io(), **EXISTING)
        advice = " ".join(cd.doctor_lines(result))
        self.assertNotIn("vesselstackctl restart", advice)
        self.assertIn("not managed by VesselStack", advice)
        self.assertIn("docked", advice)
        self.assertIn("Nothing was restarted", advice)
        managed = " ".join(cd.doctor_lines(run()[0]))
        self.assertIn("sudo vesselstackctl restart", managed)

    def test_upper_case_and_untagged_labels(self):
        io = existing_io(label="CAN0")
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "not_delivered")
        io = existing_io(label="n2k-fictional")          # untagged: matched by PGN and address alone
        result, _ = run(io, **EXISTING)
        self.assertEqual((result["verdict"], result["newest_age_s"]), ("not_delivered", 48 * 3600 + 3))
        self.assertIn("2 days old", result["summary"])
        io = existing_io(label="n2k-fictional")
        io.trees = [tree(OLD, label="n2k-fictional"), tree(NOW + 2.5, label="n2k-fictional")]
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "delivered")
        io = existing_io()
        io.trees = [tree(OLD), tree(NOW + 2.5)]
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "delivered")

    def test_another_source_is_told_apart_from_can0(self):
        io = existing_io()
        before, after = tree(OLD), tree(OLD)
        for doc, when in ((before, OLD), (after, NOW + 2.5)):
            doc["propulsion"]["port"]["revolutions"]["values"][f"{OTHER}.35"] = {"value": 24.0, "timestamp": stamp(when), "pgn": 127488}
        io.trees = [before, after]
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "alternative")

    def test_a_computer_address_is_local_only_when_listed(self):
        io = existing_io()
        io.addresses = {cd.ipaddress.ip_address("192.0.2.10"), cd.ipaddress.ip_address("2001:db8::10")}
        for url in ("http://192.0.2.10:3000", "http://[2001:db8::10]:3000"):
            io.trees = [tree(OLD)]
            self.assertEqual(run(io, SIGNALK_URL=url, **EXISTING)[0]["verdict"], "not_delivered", url)

    def test_another_computer_is_never_assumed_to_read_this_can0(self):
        for url, reason in (("http://198.51.100.7:3000", "endpoint_remote"), ("http://[2001:db8::99]:3000", "endpoint_remote"),
                            ("http://boat.local:3000", "endpoint_unverified"), ("http://raspberrypi:3000", "endpoint_unverified"),
                            ("http://127.1:3000", "endpoint_unverified"), ("http://2130706433:3000", "endpoint_unverified"),
                            ("http://[::ffff:127.0.0.1]:3000", "endpoint_unverified"), ("http://[fe80::1%eth0]:3000", "endpoint_unverified"),
                            ("http://fictional-user@127.0.0.1:3000", "endpoint_unverified"), ("ftp://127.0.0.1", "endpoint_unverified"),
                            ("http://127.0.0.1:3000?x=1", "endpoint_unverified"), ("", "endpoint_unverified"), ("http://0.0.0.0:3000", "endpoint_remote")):
            io = existing_io()
            result, _ = run(io, SIGNALK_URL=url, **EXISTING)
            self.assertEqual((result["verdict"], result["reason"], result["level"]), ("unknown", reason, "info"), url)
            self.assertEqual((io.requests, io.captures), ([], 0), url)      # the token goes nowhere
            self.assertNotIn(TOKEN, json.dumps(result))
        self.assertIn("not on this computer", run(existing_io(), SIGNALK_URL="http://198.51.100.7:3000", **EXISTING)[0]["summary"])
        self.assertIn("IP address", run(existing_io(), SIGNALK_URL="http://boat.local:3000", **EXISTING)[0]["summary"])

    def test_managed_modes_check_the_address_too(self):
        io = FakeIo()
        result, _ = run(io, SIGNALK_URL="http://198.51.100.7:3000")
        self.assertEqual((result["reason"], io.requests), ("endpoint_remote", []))

    def test_no_token_and_a_secured_server(self):
        io = existing_io()
        io.status = 401
        result, _ = run(io, SIGNALK_READ_TOKEN="", **EXISTING)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "signalk_unauthorized"))
        self.assertEqual(io.captures, 0)
        self.assertIn("signalk-token request", " ".join(cd.doctor_lines(result)))
        io = existing_io()   # an open server needs no token
        self.assertEqual(run(io, SIGNALK_READ_TOKEN="", **EXISTING)[0]["verdict"], "not_delivered")

    def test_quiet_bus_stopped_server_and_maintenance(self):
        io = existing_io()
        io.frames = []
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "quiet")
        io = existing_io()
        io.status = None            # the owner stopped their Signal K
        self.assertEqual(run(io, **EXISTING)[0]["reason"], "signalk_unreachable")
        io = existing_io()
        io.backup = True
        self.assertEqual(run(io, **EXISTING)[0]["verdict"], "paused")
        io = existing_io()          # the managed unit's state is irrelevant for the owner's server
        self.assertNotEqual(run(io, **EXISTING)[0]["verdict"], "stopped")

    def test_clock_and_own_context_only(self):
        io = existing_io()
        io.trees = [tree(NOW + 7200, label="can0")]
        result, _ = run(io, **EXISTING)
        self.assertEqual(result["verdict"], "not_delivered")
        self.assertTrue(result["clock_ahead"])
        self.assertTrue(io.requests[0][0].endswith("/signalk/v1/api/vessels/self"))

    def test_nothing_private_leaves(self):
        result, _ = run(existing_io(), **EXISTING)
        dumped = json.dumps(result) + "\n".join(cd.doctor_lines(result))
        for private in (TOKEN, "000000000", "FICTIONAL TEST BOAT", "can0.35", ".35", "127488", "127.0.0.1"):
            self.assertNotIn(private, dumped, private)


class LocalAddressTests(unittest.TestCase):
    FIB = """Main:
  +-- 0.0.0.0/0 3 0 5
     |-- 0.0.0.0
        /0 universe UNICAST
Local:
  +-- 0.0.0.0/0 3 0 5
     +-- 127.0.0.0/8 2 0 2
        |-- 127.0.0.1
           /32 host LOCAL
     |-- 192.0.2.10
        /32 host LOCAL
     |-- 192.0.2.255
        /32 link BROADCAST
"""
    INET6 = ("00000000000000000000000000000001 01 80 10 80       lo\n"
             "20010db8000000000000000000000010 02 40 00 80     eth0\n")

    def io(self, fib=FIB, inet6=INET6):
        import tempfile
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        net = Path(work.name) / "proc/net"
        net.mkdir(parents=True)
        if fib is not None:
            (net / "fib_trie").write_text(fib)
        if inet6 is not None:
            (net / "if_inet6").write_text(inet6)
        return cd.Io(system_root=work.name)

    def test_read_from_proc(self):
        found = self.io().local_addresses({})
        self.assertEqual(found, {cd.ipaddress.ip_address(a) for a in ("127.0.0.1", "192.0.2.10", "::1", "2001:db8::10")})

    def test_the_environment_list_wins_and_fails_closed(self):
        io = self.io()
        self.assertEqual(io.local_addresses({"VESSELSTACK_LOCAL_ADDRESSES": "198.51.100.4 2001:db8::4"}),
                         {cd.ipaddress.ip_address("198.51.100.4"), cd.ipaddress.ip_address("2001:db8::4")})
        self.assertEqual(io.local_addresses({"VESSELSTACK_LOCAL_ADDRESSES": "198.51.100.4 junk"}), set())

    def test_unreadable_proc_means_loopback_only(self):
        self.assertEqual(self.io(fib=None, inet6=None).local_addresses({}), set())
        self.assertEqual(self.io(fib="garbage\n", inet6="zz\n").local_addresses({}), set())


class VerifyTests(unittest.TestCase):
    """The bounded receipt for install and upgrade flows: pass, degraded or not verified, never silent."""

    def verify(self, results, **kw):
        calls = []

        def fake_check(settings, io=None, window=cd.DEFAULT_WINDOW_S):
            calls.append(window)
            item = results.pop(0) if len(results) > 1 else results[0]
            return dict({"interface": "can0", "summary": item.get("verdict"), "reason": "", "mode": "managed",
                         "level": cd.LEVEL[item["verdict"]]}, **item)
        io = FakeIo()
        original = cd.check
        cd.check = fake_check
        try:
            receipt = cd.verify(dict(SETTINGS), io, **kw)
        finally:
            cd.check = original
        return receipt, calls, io

    def test_pass_stops_at_the_first_delivery(self):
        receipt, calls, io = self.verify([{"verdict": "quiet"}, {"verdict": "delivered"}, {"verdict": "not_delivered"}])
        self.assertEqual((receipt["receipt"], cd.RECEIPT_EXIT[receipt["receipt"]], len(calls)), ("pass", 0, 2))

    def test_degraded_needs_two_bad_checks_and_no_good_one(self):
        receipt, calls, _ = self.verify([{"verdict": "not_delivered"}])
        self.assertEqual((receipt["receipt"], cd.RECEIPT_EXIT["degraded"], len(calls)), ("degraded", 4, 3))
        receipt, _, _ = self.verify([{"verdict": "not_delivered"}, {"verdict": "quiet"}, {"verdict": "quiet"}])
        self.assertEqual(receipt["receipt"], "not_verified")
        receipt, _, _ = self.verify([{"verdict": "not_delivered"}, {"verdict": "not_delivered"}, {"verdict": "partial"}])
        self.assertEqual(receipt["receipt"], "pass")

    def test_no_data_is_never_a_pass(self):
        for verdict in ("quiet", "unknown", "alternative", "starting", "stopped", "offline"):
            receipt, _, _ = self.verify([{"verdict": verdict}])
            self.assertEqual(receipt["receipt"], "not_verified", verdict)
            self.assertEqual(cd.RECEIPT_EXIT["not_verified"], 3)

    def test_settled_answers_stop_early(self):
        for item in ({"verdict": "paused"}, {"verdict": "not_configured"}, {"verdict": "unknown", "reason": "endpoint_remote"},
                     {"verdict": "unknown", "reason": "signalk_unauthorized"}, {"verdict": "offline", "reason": "interface_missing"}):
            receipt, calls, _ = self.verify([item])
            self.assertEqual((receipt["receipt"], len(calls)), ("not_verified", 1), item)
        receipt, calls, _ = self.verify([{"verdict": "not_applicable"}])
        self.assertEqual((receipt["receipt"], len(calls), cd.RECEIPT_EXIT["not_applicable"]), ("not_applicable", 1, 0))

    def test_bounded_and_waits_between_checks(self):
        receipt, calls, io = self.verify([{"verdict": "quiet"}], samples=4, interval=7, window=3)
        self.assertEqual(calls, [3, 3, 3, 3])
        self.assertAlmostEqual(io.clock - NOW, 21)      # three waits of 7 s, none after the last check
        self.assertEqual(receipt["counts"], {"quiet": 4})

    def test_receipt_lines(self):
        receipt, _, _ = self.verify([{"verdict": "not_delivered", "summary": "NMEA 2000 data on can0 is not reaching Signal K"}])
        lines = cd.receipt_lines(receipt)
        self.assertTrue(lines[0].startswith("NMEA 2000 delivery receipt: DEGRADED"), lines)
        self.assertIn("Nothing was restarted", " ".join(lines))
        receipt, _, _ = self.verify([{"verdict": "quiet", "summary": "no NMEA 2000 frames on can0"}])
        lines = cd.receipt_lines(receipt)
        self.assertTrue(lines[0].startswith("NMEA 2000 delivery receipt: NOT VERIFIED"), lines)
        self.assertIn("not proof", " ".join(lines))


class CaptureTests(unittest.TestCase):
    def test_listens_passively_with_an_extended_frame_filter(self):
        sock = FakeSocket([can_id(127488, 35), b"runt", can_id(127505, 36)])
        io = cd.Io(socket_factory=lambda: sock)
        frames = io.capture("can0", 0.05, 100)
        self.assertEqual(frames, [can_id(127488, 35), can_id(127505, 36)])
        self.assertEqual(sock.bound, ("can0",))
        self.assertTrue(sock.closed)
        self.assertIn((cd.SOL_CAN_RAW, cd.CAN_RAW_FILTER, struct.pack("=II", cd.CAN_EFF_FLAG, cd.CAN_EFF_FLAG | cd.CAN_RTR_FLAG)), sock.options)
        self.assertTrue(all(0 < t <= 0.05 for t in sock.timeouts))

    def test_stops_at_the_frame_limit(self):
        sock = FakeSocket([can_id(127488, 35)] * 50)
        self.assertEqual(len(cd.Io(socket_factory=lambda: sock).capture("can0", 5, 10)), 10)
        self.assertTrue(sock.closed)

    def test_socket_problems_become_capture_unavailable(self):
        def refuse():
            raise PermissionError(1, "Operation not permitted")
        with self.assertRaises(cd.CaptureUnavailable):
            cd.Io(socket_factory=refuse).capture("can0", 0.01, 10)
        sock = FakeSocket([], fail_bind=True)
        with self.assertRaises(cd.CaptureUnavailable):
            cd.Io(socket_factory=lambda: sock).capture("can0", 0.01, 10)
        self.assertTrue(sock.closed)

    def test_the_script_never_writes_to_the_bus_or_controls_services(self):
        source = SCRIPT.read_text()
        for forbidden in (".send(", ".sendto(", ".sendmsg(", ".sendall(", "os.write(", "CAN_BCM", "os.kill", "os.system",
                          '"restart"', '"stop"', '"start"', '"kill"', '["docker"', "shell=True"):
            self.assertNotIn(forbidden, source, forbidden)
        import re
        commands = re.findall(r"subprocess\.run\(\s*\[([^\]]*)\]", source)
        self.assertEqual(len(commands), 1)
        self.assertTrue(commands[0].startswith('"systemctl", "show"'), commands)


class RealIoTests(unittest.TestCase):
    """The real Io against a loopback fake Signal K, a temporary sysfs and settings.json, and a fake socket."""

    def setUp(self):
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        net = self.root / "system/sys/class/net/can0/statistics"
        net.mkdir(parents=True)
        (net.parent / "flags").write_text("0x40041\n")
        (net / "rx_packets").write_text("500\n")
        (self.root / "data/signalk").mkdir(parents=True)
        (self.root / "data/signalk/settings.json").write_text(json.dumps({"pipedProviders": [provider()]}))
        self.seen, self.reads = [], [0]
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.seen.append((self.path, self.headers.get("Authorization")))
                if self.path.startswith("/elsewhere"):
                    self.send_response(200)
                    self.end_headers()
                    return
                if owner.redirect:
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/elsewhere")
                    self.end_headers()
                    return
                owner.reads[0] += 1
                body = json.dumps(tree(time_now() - 5 + owner.reads[0])).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.redirect = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.settings = dict(SETTINGS, SIGNALK_URL=f"http://127.0.0.1:{self.server.server_address[1]}",
                             VESSELSTACK_DATA=str(self.root / "data"), VESSELSTACK_ROOT=str(self.root / "install"))

    def io(self, frames):
        io = cd.Io(socket_factory=lambda: FakeSocket(frames), system_root=str(self.root / "system"))
        io.backup_running = lambda: False   # never ask this computer's systemd
        return io

    def test_delivered_through_the_real_reader(self):
        with unittest.mock.patch.dict(cd.os.environ, {"HTTP_PROXY": "http://192.0.2.1:9", "http_proxy": "http://192.0.2.1:9"}):
            result = cd.check(self.settings, self.io(ENGINE + TANKS), window=0.1)
        self.assertEqual(result["verdict"], "delivered", result)
        self.assertEqual(self.seen[0], ("/signalk/v1/api/vessels/self", f"Bearer {TOKEN}"))
        self.assertEqual(len(self.seen), 2)

    def test_a_redirect_is_not_followed_with_the_token(self):
        self.redirect = True
        result = cd.check(self.settings, self.io(ENGINE), window=0.1)
        self.assertEqual((result["verdict"], result["reason"]), ("unknown", "signalk_unreachable"))
        self.assertFalse(any(path.startswith("/elsewhere") for path, _ in self.seen))

    def test_settings_json_link_is_not_followed(self):
        target = self.root / "data/signalk/settings.json"
        real = self.root / "elsewhere.json"
        target.rename(real)
        target.symlink_to(real)
        result = cd.check(self.settings, self.io(ENGINE), window=0.1)
        self.assertNotEqual(result["verdict"], "not_configured")
        self.assertIsNone(cd.Io().signalk_settings(str(self.root / "data")))


def time_now():
    import time
    return time.time()


class CliTests(unittest.TestCase):
    def run_main(self, argv, io=None, environ=None):
        out, err = io_mod.StringIO(), io_mod.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cd.main(argv, environ=dict(SETTINGS, **(environ or {})), io=io or FakeIo())
        return code, out.getvalue(), err.getvalue()

    def test_json_output(self):
        code, out, _ = self.run_main(["check", "--json"])
        self.assertEqual(code, 0)
        answer = json.loads(out)
        self.assertEqual(answer["verdict"], "not_delivered")
        self.assertNotIn(TOKEN, out)

    def test_doctor_output_goes_to_the_right_stream(self):
        code, out, err = self.run_main(["check"])
        self.assertEqual(code, 0)
        self.assertTrue(err.startswith("WARN "), err)
        io = FakeIo()
        io.trees = [tree(OLD), tree(NOW + 2.5)]
        code, out, err = self.run_main(["check"], io)
        self.assertTrue(out.startswith("OK   "), out)
        self.assertEqual(err, "")

    def test_window_bounds_and_usage(self):
        io = FakeIo()
        self.run_main(["check", "--window", "4"], io)
        self.assertEqual(io.captures, 1)
        for argv in (["check", "--window", "0"], ["check", "--window", "31"], ["check", "--window", "x"], ["nope"], []):
            code, _, _ = self.run_main(argv)
            self.assertEqual(code, 2, argv)

    def test_token_from_stdin(self):
        io = FakeIo()
        stdin = io_mod.StringIO("  stdin-fictional-token-42\n")
        with unittest.mock.patch.object(cd.sys, "stdin", stdin):
            self.run_main(["check", "--token-stdin"], io, {"SIGNALK_READ_TOKEN": ""})
        self.assertEqual(io.requests[0][1]["Authorization"], "Bearer stdin-fictional-token-42")
        io = FakeIo()
        with unittest.mock.patch.object(cd.sys, "stdin", io_mod.StringIO("")):
            self.run_main(["check", "--token-stdin"], io)
        self.assertNotIn("Authorization", io.requests[0][1])   # empty stdin: no token, not the environment's
        for bad in ("two words", "x" * 5000, "tok\x00en"):
            io = FakeIo()
            with unittest.mock.patch.object(cd.sys, "stdin", io_mod.StringIO(bad)):
                code, _, err = self.run_main(["check", "--token-stdin"], io)
            self.assertEqual(code, 2, bad)
            self.assertNotIn(bad[:20], err)

    def test_verify_command(self):
        io = FakeIo()
        io.trees = [tree(OLD)]
        code, out, err = self.run_main(["verify", "--samples", "2", "--interval", "1"], io)
        self.assertEqual(code, 4)       # not 1: vesselstackctl exits 1 for a command that did not run at all
        self.assertTrue(err.startswith("NMEA 2000 delivery receipt: DEGRADED"), err)
        io = FakeIo()
        io.trees = [tree(OLD), tree(NOW + 2.5)]
        code, out, err = self.run_main(["verify", "--json"], io)
        self.assertEqual((code, json.loads(out)["receipt"]), (0, "pass"))
        io = FakeIo()
        io.frames = []
        code, out, _ = self.run_main(["verify", "--samples", "1"], io)
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("NMEA 2000 delivery receipt: NOT VERIFIED"), out)
        code, out, _ = self.run_main(["verify"], environ={"SOCKETCAN_ENABLE": "false"})
        self.assertEqual(code, 0)
        self.assertIn("NOT APPLICABLE", out)
        for argv in (["verify", "--samples", "0"], ["verify", "--samples", "6"], ["verify", "--interval", "61"],
                     ["verify", "--interval", "-1"], ["verify", "--window", "40"]):
            self.assertEqual(self.run_main(argv)[0], 2, argv)
        code, out, err = self.run_main(["verify", "--json", "--samples", "1"], environ={"SIGNALK_URL": "http://198.51.100.7:3000"})
        self.assertEqual((code, json.loads(out)["receipt"]), (3, "not_verified"))
        self.assertNotIn(TOKEN, out + err)

    def test_refuses_root(self):
        io = FakeIo()
        io.euid = lambda: 0
        for command in ("check", "verify"):
            code, _, err = self.run_main([command], io)
            self.assertNotIn(code, set(cd.RECEIPT_EXIT.values()) | {2}, command)
            self.assertEqual(code, 5, command)
            self.assertIn("root", err)
        self.assertEqual(io.captures, 0)


io_mod = io

if __name__ == "__main__":
    unittest.main()
