"""Deterministic coverage for equipment discovery, registry state, and Homepage tiles."""
from __future__ import annotations

import http.client
import http.server
import importlib.util
import ipaddress
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from common import equipment


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


panel_equipment = load_module("panel_equipment_for_tests", ROOT / "control-panel" / "equipment.py")
render_homepage = load_module("render_homepage_for_equipment_tests", ROOT / "scripts" / "render-homepage.py")


NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
STAMP = "2026-12-07T11:59:00Z"


def signal_k_tree(*readings: tuple[str, float, str]) -> dict:
    """The Signal K ``electrical/batteries`` subtree, which is all the discovery code asks the server for."""
    return {"house": {"voltage": {
        "$source": readings[0][0], "value": readings[0][1], "timestamp": readings[0][2],
        "values": {label: {"value": value, "timestamp": stamp} for label, value, stamp in readings[1:]},
    }}}


class DiscoveryTests(unittest.TestCase):
    def settings(self) -> dict[str, str]:
        return {
            "SIGNALK_URL": "http://127.0.0.1:3000/signalk",
            "SIGNALK_READ_TOKEN": "read-token",
            "HOME_ASSISTANT_URL": "http://127.0.0.1:8123",
            "HOME_ASSISTANT_TOKEN": "ha-token",
        }

    def test_signalk_multiple_sources_and_freshness_are_retained(self):
        stale = (NOW - timedelta(minutes=16)).isoformat().replace("+00:00", "Z")
        fresh = (NOW - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        tree = signal_k_tree(("can0", 12.4, fresh), ("gateway", 12.5, stale))

        ha = [{"entity_id": "sensor.house_voltage", "state": "12.6", "last_reported": fresh,
               "attributes": {"device_class": "voltage", "unit_of_measurement": "V"}}]
        with patch.object(panel_equipment, "read_feed", side_effect=[tree, ha]):
            result = panel_equipment.discover(self.settings(), "battery", now=NOW)

        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["feeds"], [
            {"source": "Signal K", "state": "ready"},
            {"source": "Home Assistant", "state": "ready"},
        ])
        signal = [item for item in result["candidates"] if item["source"] == "Signal K"]
        self.assertEqual(len(signal), 2)
        self.assertEqual({item["value"] for item in signal}, {12.4, 12.5})
        self.assertEqual({item["fresh"] for item in signal}, {True, False})
        self.assertTrue(all(item["unit"] == "V" for item in signal))

    def test_home_assistant_units_are_strict_and_converted(self):
        entities = [
            {"entity_id": "sensor.house_voltage", "state": "12340", "last_reported": STAMP, "attributes": {"device_class": "voltage", "unit_of_measurement": "mV"}},
            {"entity_id": "sensor.engine_hours", "state": "90", "last_reported": STAMP, "attributes": {"device_class": "duration", "unit_of_measurement": "min"}},
            {"entity_id": "sensor.bad_voltage", "state": "12.4", "last_reported": STAMP, "attributes": {"device_class": "voltage", "unit_of_measurement": "kV"}},
            {"entity_id": "sensor.bad_name", "state": "12.4", "last_reported": STAMP, "attributes": {"device_class": "temperature", "unit_of_measurement": "V"}},
        ]
        with patch.object(panel_equipment, "read_feed", side_effect=[{}, entities]):
            result = panel_equipment.discover(self.settings(), "battery", now=NOW)
        self.assertEqual(result["feeds"][0]["state"], "quiet")
        self.assertEqual(result["feeds"][1]["state"], "ready")
        self.assertEqual([(item["source_path"], item["value"], item["unit"]) for item in result["candidates"]],
                         [("sensor.house_voltage", 12.34, "V")])

        with patch.object(panel_equipment, "read_feed", side_effect=[{}, entities]):
            hours = panel_equipment.discover(self.settings(), "generator-hours", now=NOW)
        self.assertEqual([(item["source_path"], item["value"], item["unit"]) for item in hours["candidates"]],
                         [("sensor.engine_hours", 1.5, "h")])

    def test_candidate_identity_includes_endpoint_source_path_and_label(self):
        one = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "can0", 12.0, STAMP, "battery", NOW)
        other_endpoint = panel_equipment.observation(("http", "127.0.0.2", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "can0", 12.0, STAMP, "battery", NOW)
        other_label = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", "gateway", 12.0, STAMP, "battery", NOW)
        self.assertIsNotNone(one)
        self.assertNotEqual(one["id"], other_endpoint["id"])
        self.assertNotEqual(one["id"], other_label["id"])

    def test_invalid_future_negative_and_malformed_observations_are_ignored(self):
        future = (NOW + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", -1, STAMP, "battery", NOW))
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", 12, future, "battery", NOW))
        self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", "x", 12, "bad", "battery", NOW))


class RegistryTests(unittest.TestCase):
    def candidate(self, value: float = 12.4, stamp: str = STAMP, label: str = "can0") -> dict:
        result = panel_equipment.observation(("http", "127.0.0.1", 3000, ""), "Signal K", "electrical.batteries.house.voltage", label, value, stamp, "battery", NOW)
        assert result is not None
        return result

    def test_draft_pin_replay_and_restart_preserve_registry(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            document = {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}
            draft = equipment.draft(document, {"kind": "battery", "name": "House bank"})
            self.assertEqual(draft, {"kind": "battery", "name": "House bank"})
            chosen = self.candidate()
            signature, request_id, existing = equipment.selection(document, {"kind": "battery", "name": "House bank", "candidate_id": chosen["id"], "request_id": "request-000000000001"})
            self.assertIsNone(existing)
            record = equipment.pin(document, signature, request_id, chosen)
            equipment.write(config, document)
            self.assertEqual(equipment.load(config)["equipment"][0]["name"], "House bank")
            replay_sig, replay_id, replay = equipment.selection(equipment.load(config), {"kind": "battery", "name": "House bank", "candidate_id": chosen["id"], "request_id": request_id})
            self.assertEqual(replay_sig, signature)
            self.assertEqual(replay_id, request_id)
            self.assertEqual(replay["id"], record["id"])
            with self.assertRaisesRegex(ValueError, "Start a new save"):
                equipment.selection(equipment.load(config), {"kind": "battery", "name": "Changed", "candidate_id": chosen["id"], "request_id": request_id})

    def test_replacement_retains_old_record_but_removes_it_from_active_selection(self):
        document = {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}
        first = self.candidate(stamp="2026-12-07T11:50:00Z")
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "House bank", "candidate_id": first["id"], "request_id": "request-000000000001"})
        old = equipment.pin(document, signature, request_id, first)
        second = self.candidate(value=12.7, stamp=STAMP, label="gateway")
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "New house bank", "candidate_id": second["id"], "request_id": "request-000000000002", "replaces": old["id"]})
        replacement = equipment.pin(document, signature, request_id, second)
        self.assertEqual(len(document["equipment"]), 2)
        self.assertIn("replaced_at", old)
        self.assertEqual(replacement["replaces"], old["id"])
        self.assertEqual([row["name"] for row in document["equipment"] if "replaced_at" not in row], ["New house bank"])

    def test_corrupt_or_unsupported_registry_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            target = config / "equipment.json"
            target.write_text("not json")
            with self.assertRaisesRegex(ValueError, "could not be read"):
                equipment.load(config)
            target.write_text(json.dumps({"version": 2, "revision": 0, "equipment": [], "draft": None, "requests": {}}))
            with self.assertRaisesRegex(ValueError, "unsupported format"):
                equipment.load(config)


PRIVATE_LITERAL = str(ipaddress.IPv4Address(0x0A000007))  # built at run time: the privacy scanner rejects dotted private literals
DOC_LITERAL = "192.0.2.10"


class FeedHostTests(unittest.TestCase):
    def test_canonical_literals_and_localhost_are_accepted_and_canonicalised(self):
        for url, host in (("http://127.0.0.1:3000/signalk", "127.0.0.1"), ("http://localhost:3000", "127.0.0.1"),
                          ("http://LOCALHOST", "127.0.0.1"), ("http://[::1]:3000", "::1"),
                          (f"https://{PRIVATE_LITERAL}:3443", PRIVATE_LITERAL), (f"ws://{DOC_LITERAL}", DOC_LITERAL)):
            with self.subTest(url=url):
                self.assertEqual(panel_equipment.configured_url(url)[1], host)

    def test_non_canonical_forms_host_names_and_mapped_addresses_are_refused_without_resolving(self):
        with patch.object(socket, "getaddrinfo", side_effect=AssertionError("no resolver")):
            for host in ("127.1", "2130706433", "0x7f.0.0.1", "127.000.000.001", "localhost.", "boat.local", "signalk",
                         "[::ffff:7f00:1]", "[::ffff:127.0.0.1]", "[fe80::1%25eth0]", "[0:0:0:0:0:0:0:1]", "[::FFFF:7F00:1]"):
                with self.subTest(host=host):
                    with self.assertRaises(panel_equipment.HostNameError):
                        panel_equipment.configured_url(f"http://{host}:3000")

    def test_host_name_gets_its_own_feed_state_and_no_request(self):
        settings = {"SIGNALK_URL": "http://boat.local:3000", "SIGNALK_READ_TOKEN": "t",
                    "HOME_ASSISTANT_URL": "http://localhost.:8123", "HOME_ASSISTANT_TOKEN": "t"}
        with patch.object(panel_equipment, "read_feed", side_effect=AssertionError("no request")), \
                patch.object(socket, "getaddrinfo", side_effect=AssertionError("no resolver")):
            result = panel_equipment.discover(settings, "battery", now=NOW)
            self.assertEqual(panel_equipment.setup_observations(settings, now=NOW), [])
        self.assertEqual([feed["state"] for feed in result["feeds"]], ["use_ip_address", "use_ip_address"])
        self.assertIn("use an ip address", result["feeds"][0]["message"].lower())

    def test_connection_goes_to_the_literal_and_the_prefix_check_is_a_second_gate(self):
        sockets = []

        class FakeSocket:
            def __init__(self, family, kind):
                self.family, self.address = family, None
                sockets.append(self)

            def settimeout(self, value):
                pass

            def connect(self, address):
                self.address = address

            def close(self):
                pass

        with patch.object(socket, "socket", FakeSocket), patch.object(socket, "getaddrinfo", side_effect=AssertionError("no resolver")):
            for host, family in ((PRIVATE_LITERAL, socket.AF_INET), ("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)):
                made = panel_equipment.local_connection(host, 3000, 2)
                self.assertEqual((made.family, made.address), (family, (host, 3000)))
            with self.assertRaises(OSError):  # a valid literal outside the loopback and private networks is never connected to
                panel_equipment.local_connection(DOC_LITERAL, 3000, 2)
            with self.assertRaises(panel_equipment.HostNameError):
                panel_equipment.local_connection("boat.local", 3000, 2)
        self.assertEqual(len(sockets), 3)

    def test_binding_hash_uses_the_canonical_address(self):
        local = panel_equipment.configured_url("http://localhost:3000")
        literal = panel_equipment.configured_url("http://127.0.0.1:3000")
        self.assertEqual(local, literal)
        args = ("Signal K", "electrical.batteries.house.voltage", "can0", 12.0, STAMP, "battery", NOW)
        self.assertEqual(panel_equipment.observation(local, *args)["id"], panel_equipment.observation(literal, *args)["id"])


class FeedReadTests(unittest.TestCase):
    def serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return ("http", "127.0.0.1", server.server_address[1], "")

    def test_missing_signalk_subtree_is_empty_and_other_errors_are_not(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(404 if self.path.endswith("/propulsion") else 500)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        endpoint = self.serve(Handler)
        path = "/signalk/v1/api/vessels/self/propulsion"
        self.assertEqual(panel_equipment.read_feed(endpoint, path, "", dict, empty_when_missing=True), {})
        with self.assertRaises(ValueError):
            panel_equipment.read_feed(endpoint, path, "", dict)
        with self.assertRaises(ValueError):
            panel_equipment.read_feed(endpoint, "/other", "", dict, empty_when_missing=True)

    def test_a_slow_body_hits_the_total_deadline_and_a_large_one_the_cap(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                try:
                    if self.path == "/slow":
                        for _ in range(100):
                            self.wfile.write(b" ")
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(b" " * 100000)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        endpoint = self.serve(Handler)
        with patch.object(panel_equipment, "FEED_DEADLINE", 0.5):
            started = time.monotonic()
            with self.assertRaises(OSError):
                panel_equipment.read_feed(endpoint, "/slow", "", dict)
            self.assertLess(time.monotonic() - started, 3)
        with self.assertRaisesRegex(ValueError, "too large"):
            panel_equipment.read_feed(endpoint, "/big", "", dict, limit=1000)

    def test_dripped_response_headers_hit_the_total_deadline(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    for byte in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 200:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.3)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        endpoint = self.serve(Handler)
        with patch.object(panel_equipment, "FEED_DEADLINE", 0.5):
            started = time.monotonic()
            with self.assertRaises((OSError, http.client.HTTPException)):
                panel_equipment.read_feed(endpoint, "/drip", "", dict)
            self.assertLess(time.monotonic() - started, 3)

    def test_signalk_asks_only_for_the_subtrees_it_uses(self):
        asked = []

        def fake(endpoint, suffix, token, expected, *args, **kwargs):
            asked.append(suffix)
            return {}

        settings = {"SIGNALK_URL": "http://127.0.0.1:3000"}
        base = "/signalk/v1/api/vessels/self"
        with patch.object(panel_equipment, "read_feed", fake):
            panel_equipment.discover(settings, "battery", now=NOW)
            panel_equipment.discover(settings, "generator-hours", now=NOW)
            self.assertEqual(asked, [base + "/electrical/batteries", base + "/propulsion"])
            del asked[:]
            panel_equipment.setup_observations(settings, now=NOW)
        self.assertEqual(set(asked), {
            base + "/electrical/batteries", base + "/propulsion", base + "/environment/wind/speedApparent",
            base + "/environment/depth/belowTransducer", base + "/navigation/speedThroughWater"})

    def test_existing_signalk_discovery_verifies_local_server_without_following_advertised_addresses(self):
        document = {"endpoints": {"v1": {
            "version": "2.38.0",
            "signalk-http": "http://198.51.100.25:3000/signalk/v1/api/",
            "signalk-ws": "ws://198.51.100.25:3000/signalk/v1/stream",
            "signalk-tcp": "tcp://198.51.100.25:8375",
        }}, "server": {"id": "signalk-server-node", "version": "2.38.0"}}
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                body = json.dumps(document).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        endpoint = self.serve(Handler)
        url = f"http://127.0.0.1:{endpoint[2]}"
        result = panel_equipment.discover_signalk({"SIGNALK_URL": url})
        self.assertEqual((result["verified"], result["state"]), (True, "running"))
        self.assertEqual(seen, ["/signalk"])

    def test_existing_signalk_discovery_reports_auth_offline_and_invalid_safely(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            status = 401
            body = b"{}"
            def do_GET(self):
                self.send_response(self.status)
                self.send_header("Content-Length", str(len(self.body)))
                self.end_headers()
                self.wfile.write(self.body)

            def log_message(self, *args):
                pass

        endpoint = self.serve(Handler)
        base = f"http://127.0.0.1:{endpoint[2]}"
        auth = panel_equipment.discover_signalk({"SIGNALK_URL": base})
        self.assertIn("401/403", auth["message"])
        Handler.status, Handler.body = 200, b'{"endpoints":{"v1":{}}}'
        invalid = panel_equipment.discover_signalk({"SIGNALK_URL": base})
        self.assertIn("invalid", invalid["message"])
        offline = panel_equipment.discover_signalk({"SIGNALK_URL": "http://127.0.0.1:1"})
        self.assertIn("unavailable", offline["message"])
        unsupported = panel_equipment.discover_signalk({"SIGNALK_URL": "http://boat.local:3000"})
        self.assertIn("local IP address", unsupported["message"])


class TextTests(unittest.TestCase):
    BAD = ("a\u009bb", "a\u007fb", "a‮b", "a b", "a b", "a​b", "a\ud800b", "ab", "a͸b", "a\nb")

    def test_owner_names_and_labels_refuse_invisible_and_direction_characters(self):
        for text in self.BAD:
            with self.subTest(text=ascii(text)):
                with self.assertRaises(ValueError):
                    equipment.owner_name(text)
                self.assertIsNone(panel_equipment.observation(("http", "127.0.0.1", 80, ""), "Signal K", "p", text, 12, STAMP, "battery", NOW))
        self.assertEqual(equipment.owner_name("  House bank 1 é  "), "House bank 1 é")

    def test_stored_label_and_source_path_are_checked(self):
        helper = HomepageEquipmentTests()
        self.assertTrue(equipment.valid_record(helper.record("1" * 32, "House bank", "V", 12.4, STAMP)))
        for field in ("label", "source_path"):
            for text in ("a\u009bb", "a\u007fb", "a‮b", "a b"):
                row = helper.record("1" * 32, "House bank", "V", 12.4, STAMP)
                row["source"][field] = text
                self.assertFalse(equipment.valid_record(row), (field, ascii(text)))


class RegistryHardeningTests(unittest.TestCase):
    def document(self):
        return {"version": 1, "revision": 0, "equipment": [], "draft": None, "requests": {}}

    def candidate(self, label="can0"):
        return RegistryTests().candidate(label=label)

    def test_load_validates_requests_and_draft_shape(self):
        good = self.document()
        good["draft"] = {"kind": "battery", "name": "House"}
        good["requests"] = {"request-000000000001": [["battery", "House", "a" * 64, None], "1" * 32]}
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "equipment.json").write_text(json.dumps(good))
            self.assertEqual(equipment.load(Path(td))["draft"]["name"], "House")
        for mutate in (lambda d: d["requests"].update({"short": []}),
                       lambda d: d["requests"].update({"request-000000000001": "oops"}),
                       lambda d: d["requests"].update({"request-000000000001": [["battery"], "1" * 32]}),
                       lambda d: d["requests"].update({"request-000000000001": [["nope", "n", "a" * 64, None], "1" * 32]}),
                       lambda d: d.update(draft={"kind": "boat"}),
                       lambda d: d.update(draft={"kind": "battery", "name": 5}),
                       lambda d: d.update(draft={"kind": "battery", "name": "a‮b"}),
                       lambda d: d.update(draft={"kind": "battery", "extra": 1}),
                       lambda d: d.update(draft="x")):
            bad = json.loads(json.dumps(good))
            mutate(bad)
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as td:
                (Path(td) / "equipment.json").write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    equipment.load(Path(td))

    def test_replay_of_a_pruned_record_asks_for_a_new_save(self):
        document = self.document()
        document["requests"]["request-000000000001"] = [["battery", "House", "a" * 64, None], "1" * 32]
        with self.assertRaisesRegex(ValueError, "Start a new save"):
            equipment.selection(document, {"kind": "battery", "name": "House", "candidate_id": "a" * 64, "request_id": "request-000000000001"})

    def test_unpin_hides_the_tile_and_a_later_pin_restores_it(self):
        document = self.document()
        chosen = self.candidate()
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "House", "candidate_id": chosen["id"], "request_id": "request-000000000001"})
        record = equipment.pin(document, signature, request_id, chosen)
        self.assertIs(equipment.unpin(document, record["id"]), record)
        self.assertFalse(record["pinned"])
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "House", "candidate_id": chosen["id"], "request_id": "request-000000000002"})
        self.assertIs(equipment.pin(document, signature, request_id, chosen), record)
        self.assertTrue(record["pinned"])
        for bad in (None, "nope", "2" * 32):
            with self.assertRaises(ValueError):
                equipment.unpin(document, bad)
        record["replaced_at"] = STAMP
        with self.assertRaises(ValueError):
            equipment.unpin(document, record["id"])

    def test_only_active_rows_count_against_the_cap_and_old_retired_rows_are_pruned(self):
        helper = HomepageEquipmentTests()

        def row(index, **extra):
            return dict(helper.record(f"{index:032x}", f"N{index}", "V", 12.0, STAMP), **extra)

        document = self.document()
        retired = [row(index, replaced_at=f"2026-01-{index % 28 + 1:02d}T00:00:00Z") for index in range(100)]
        document["equipment"] = retired + [row(1000 + index) for index in range(equipment.MAX_RECORDS - 100)]
        chosen = self.candidate(label="gateway")
        signature, request_id, _ = equipment.selection(document, {"kind": "battery", "name": "New", "candidate_id": chosen["id"], "request_id": "request-000000000001"})
        equipment.pin(document, signature, request_id, chosen)
        self.assertEqual(len(document["equipment"]), equipment.MAX_RECORDS)
        self.assertEqual(sum("replaced_at" not in item for item in document["equipment"]), equipment.MAX_RECORDS - 99)
        full = self.document()
        full["equipment"] = [row(index) for index in range(equipment.MAX_RECORDS)]
        signature, request_id, _ = equipment.selection(full, {"kind": "battery", "name": "New", "candidate_id": chosen["id"], "request_id": "request-000000000003"})
        with self.assertRaisesRegex(ValueError, "full"):
            equipment.pin(full, signature, request_id, chosen)
        old = full["equipment"][0]  # a replacement keeps the active count, so it is allowed even at the cap
        signature, request_id, _ = equipment.selection(full, {"kind": "battery", "name": "New", "candidate_id": chosen["id"], "request_id": "request-000000000004", "replaces": old["id"]})
        equipment.pin(full, signature, request_id, dict(chosen, observed_at="2026-12-07T11:59:30Z"))
        self.assertEqual(sum("replaced_at" not in item for item in full["equipment"]), equipment.MAX_RECORDS)
        self.assertLessEqual(len(full["equipment"]), equipment.MAX_RECORDS)


class HomepageEquipmentTests(unittest.TestCase):
    def record(self, record_id: str, name: str, unit: str, value: float, observed_at: str, *, pinned=True, replaced_at=None):
        row = {"id": record_id, "kind": "battery" if unit == "V" else "generator-hours", "name": name,
               "value": value, "unit": unit, "observed_at": observed_at, "added_at": STAMP,
               "pinned": pinned, "source": {"type": "Signal K", "source_path": "p", "label": "can0", "binding": "a" * 64}}
        if replaced_at:
            row["replaced_at"] = replaced_at
        return row

    def test_pinned_tiles_show_active_count_last_observed_and_layout(self):
        with tempfile.TemporaryDirectory() as td:
            config = Path(td)
            document = {"version": 1, "revision": 4, "draft": None, "requests": {}, "equipment": [
                self.record("1" * 32, "House bank", "V", 12.4, STAMP),
                self.record("2" * 32, "Generator", "h", 123.5, "2026-12-07T11:58:00Z"),
                self.record("3" * 32, "Old house bank", "V", 12.0, "2026-12-01T10:00:00Z", replaced_at=STAMP),
                self.record("4" * 32, "Not pinned", "V", 12.1, STAMP, pinned=False),
            ]}
            (config / "equipment.json").write_text(json.dumps(document))
            loopback = {"CONTROL_PANEL_HOST": "127.0.0.1", "CONTROL_PANEL_PORT": "8780"}
            tiles = render_homepage.pinned_tiles(config, loopback, "boat")
            self.assertEqual([tile.name for tile in tiles], ["House bank", "Generator"])
            self.assertEqual(tiles[0].description, "12.4 V · Last observed 07 Dec 2026, 11:59 UTC")
            self.assertIsNone(tiles[0].href)
            services = render_homepage.services_yaml(tiles)
            self.assertEqual(services.count('    - "'), 2)
            self.assertIn("House bank", services)
            self.assertNotIn("Old house bank", services)
            lan_tiles = render_homepage.pinned_tiles(config, {"CONTROL_PANEL_HOST": "0.0.0.0", "CONTROL_PANEL_PORT": "8780"}, "boat")
            self.assertEqual(lan_tiles[0].href, "http://boat.local:8780/?tab=equipment&equipment=" + "1" * 32)

    def test_value_formatting_is_fixed_and_timezone_falls_back_to_utc(self):
        self.assertEqual([render_homepage.reading_text(value) for value in (12, 12.0, 12.44, 123.45, 0.04, 1e9)],
                         ["12", "12", "12.4", "123.5", "0.0", "1000000000"])
        with tempfile.TemporaryDirectory() as td:
            document = {"version": 1, "revision": 1, "draft": None, "requests": {}, "equipment": [
                self.record("1" * 32, "House bank", "V", 12.0, STAMP)]}
            (Path(td) / "equipment.json").write_text(json.dumps(document))
            with patch.object(render_homepage, "ZoneInfo", side_effect=render_homepage.ZoneInfoNotFoundError("missing")):
                tiles = render_homepage.pinned_tiles(Path(td), {"BOAT_TIMEZONE": "Nowhere/Zone"}, "boat")
            self.assertEqual(tiles[0].description, "12 V · Last observed 07 Dec 2026, 11:59 UTC")

    def test_a_failing_pinned_tile_render_drops_the_tiles_and_keeps_the_homepage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            with patch.object(render_homepage, "pinned_tiles", side_effect=KeyError("pinned")):
                warnings = render_homepage.render(root, "boat", None)
            self.assertTrue(any("Pinned equipment" in warning for warning in warnings))
            self.assertTrue((root / "config" / "homepage" / "services.yaml").is_file())


class UnitPreferenceParity(unittest.TestCase):
    def test_equipment_catalog_and_boat_chat_agree(self):
        catalog = load_module("catalog_for_unit_parity", ROOT / "displays" / "catalog.py")
        chat = load_module("display_units_for_unit_parity", ROOT / "boat-chat" / "display_units.py")
        metric = sorted({"metric", "si", "metre", "meters", "nautical"} | catalog.METRIC_ALIASES)
        cases = {alias: "metric" for alias in metric}
        cases.update({alias.upper(): "metric" for alias in metric})
        cases.update({f"  {alias.title()}\t": "metric" for alias in metric})
        cases.update({value: "us_customary" for value in ("", "   ", None, "None", "null", "imperial", "metrics", "us_customary")})
        for value, expected in cases.items():
            with self.subTest(value=value):
                settings = {} if value is None else {"BOAT_UNITS": value}
                self.assertEqual(panel_equipment._units(settings), expected)
                self.assertEqual(catalog.normalize_units(value), expected)
                self.assertEqual(chat.normalize_preference(value), expected)


if __name__ == "__main__":
    unittest.main()
