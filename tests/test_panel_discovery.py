"""Settings choices discovered from the boat computer (fictional names throughout)."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_control_panel import panel

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("panel_discovery_for_tests", ROOT / "control-panel/discovery.py")
assert SPEC and SPEC.loader
discovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(discovery)

TOKEN = "fictional-ha-token-0123456789"
STATES = [
    {"entity_id": "binary_sensor.bilge_pump", "state": "off", "attributes": {"friendly_name": "Bilge pump"}},
    {"entity_id": "sensor.shore_voltage", "state": "230", "attributes": {"friendly_name": "Shore voltage"}},
    {"entity_id": "switch.anchor_light", "state": "on", "attributes": {}},
    {"entity_id": "light.saloon", "state": "on", "attributes": {"friendly_name": "Saloon"}},
    {"entity_id": "sensor.Bad Name", "state": "1", "attributes": {}},
    {"entity_id": 7, "state": "1"},
    "junk",
]


def make_net(root: Path, names: dict[str, set[str]]) -> Path:
    for name, parts in names.items():
        (root / name).mkdir(parents=True)
        for part in parts:
            (root / name / part).mkdir()
    return root


class OptionBuilders(unittest.TestCase):
    def test_timezones_are_region_names_that_the_panel_accepts(self) -> None:
        options = discovery.timezone_options()
        values = [item["value"] for item in options]
        self.assertIn("Europe/Lisbon", values)
        self.assertIn("UTC", values)
        self.assertFalse([value for value in values if value.startswith(("posix/", "right/", "Etc/"))])
        spec = panel.FIELD_BY_KEY["BOAT_TIMEZONE"]
        for value in values:
            self.assertEqual(panel.validate_value(spec, value), value)

    def test_timezones_are_scanned_once_per_process(self) -> None:
        discovery._timezone_cache.clear()
        with mock.patch.object(discovery.zoneinfo, "available_timezones", return_value={"Europe/Lisbon", "UTC"}) as scan:
            first = discovery.timezone_options()
            second = discovery.timezone_options()
        self.assertEqual(scan.call_count, 1, "the zone database is not rescanned on every settings request")
        self.assertEqual(first, second)
        discovery._timezone_cache.clear()

    def test_timezones_without_a_database_offer_nothing(self) -> None:
        discovery._timezone_cache.clear()
        with mock.patch.object(discovery.zoneinfo, "available_timezones", side_effect=OSError("no tzdata")):
            self.assertEqual(discovery.timezone_options(), [])
            self.assertNotIn("BOAT_TIMEZONE", discovery.discover_options({}))

    def test_network_interfaces_skip_loopback_can_and_container_links(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = make_net(Path(raw), {name: set() for name in ("lo", "can0", "vcan0", "docker0", "veth12ab", "br-1f2e3d", "virbr0", "tailscale0", "eth0", "end0", "enp3s0", "usb0")})
            make_net(root, {"wlan0": {"wireless"}, "wlx00aabb": set()})
            options = discovery.network_interface_options(root)
        self.assertEqual({item["value"]: item["label"] for item in options},
                         {"end0": "Ethernet (end0)", "enp3s0": "Ethernet (enp3s0)", "eth0": "Ethernet (eth0)", "usb0": "usb0",
                          "wlan0": "Wi-Fi (wlan0)", "wlx00aabb": "Wi-Fi (wlx00aabb)"})
        spec = panel.FIELD_BY_KEY["VESSELSTACK_UNTRUSTED_INTERFACE"]
        for item in options:
            self.assertEqual(panel.validate_value(spec, item["value"]), item["value"])

    def test_interface_names_the_registry_would_refuse_are_not_offered(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = make_net(Path(raw), {"-bad": set(), "averyveryverylongname0": set(), "eth0": set()})
            self.assertEqual([item["value"] for item in discovery.network_interface_options(root)], ["eth0"])

    def test_can_interfaces(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = make_net(Path(raw), {name: set() for name in ("lo", "can0", "can1", "vcan0", "canx", "eth0")})
            options = discovery.can_interface_options(root)
        self.assertEqual([item["value"] for item in options], ["can0", "can1", "vcan0"])
        self.assertEqual(options[2]["label"], "Virtual CAN (vcan0)")
        spec = panel.FIELD_BY_KEY["SOCKETCAN_INTERFACE"]
        for item in options:
            self.assertEqual(panel.validate_value(spec, item["value"]), item["value"])

    def test_serial_devices_are_only_symlinks_with_safe_names(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "target").write_text("")
            (root / "usb-FictionalAIS_Receiver-if00-port0").symlink_to(root / "target")
            (root / "plain-file").write_text("")
            (root / "bad name").symlink_to(root / "target")
            options = discovery.serial_device_options(root)
        self.assertEqual([item["value"] for item in options], ["/dev/serial/by-id/usb-FictionalAIS_Receiver-if00-port0"])
        spec = panel.FIELD_BY_KEY["AIS_DEVICE"]
        self.assertEqual(panel.validate_value(spec, options[0]["value"]), options[0]["value"])

    def test_missing_or_unreadable_paths_give_no_options(self) -> None:
        missing = Path("/nonexistent-vesselstack-test/net")
        self.assertEqual(discovery.network_interface_options(missing), [])
        self.assertEqual(discovery.can_interface_options(missing), [])
        self.assertEqual(discovery.serial_device_options(missing), [])
        with tempfile.NamedTemporaryFile() as handle:
            self.assertEqual(discovery.can_interface_options(Path(handle.name)), [])

    def test_entities_are_filtered_labelled_and_valid(self) -> None:
        options = discovery.entity_options(STATES)
        self.assertEqual(options, [
            {"value": "binary_sensor.bilge_pump", "label": "Bilge pump (binary_sensor.bilge_pump)"},
            {"value": "sensor.shore_voltage", "label": "Shore voltage (sensor.shore_voltage)"},
            {"value": "switch.anchor_light", "label": "switch.anchor_light"},
        ])
        for key in ("ALERT_BILGE_ENTITY", "ALERT_SHORE_POWER_ENTITY"):
            for item in options:
                self.assertEqual(panel.validate_value(panel.FIELD_BY_KEY[key], item["value"]), item["value"])
        self.assertEqual(discovery.entity_options({"not": "a list"}), [])


class HomeAssistantRead(unittest.TestCase):
    def setUp(self) -> None:
        discovery.clear_cache()
        self.settings = {"HOME_ASSISTANT_URL": "http://127.0.0.1:8123", "HOME_ASSISTANT_TOKEN": TOKEN}

    def test_success_lists_entities_and_passes_the_saved_address_and_token_only_to_the_reader(self) -> None:
        calls = []
        state, options = discovery.home_assistant_entities(self.settings, lambda url, token: calls.append((url, token)) or STATES, wait=2)
        self.assertEqual((state, len(options)), ("ready", 3))
        self.assertEqual(calls, [("http://127.0.0.1:8123", TOKEN)])
        self.assertNotIn(TOKEN, json.dumps(options))

    def test_no_token_or_address_never_calls_the_reader(self) -> None:
        for settings in ({"HOME_ASSISTANT_URL": "http://127.0.0.1:8123"}, {"HOME_ASSISTANT_TOKEN": TOKEN}, {}):
            reader = mock.Mock()
            self.assertEqual(discovery.home_assistant_entities(settings, reader), ("needs_token", []))
            reader.assert_not_called()

    def test_error_gives_no_options_and_the_reason_is_not_kept(self) -> None:
        def fail(url, token):
            raise OSError(f"refused with {token}")
        state, options = discovery.home_assistant_entities(self.settings, fail, wait=2)
        self.assertEqual((state, options), ("unavailable", []))

    def settle(self) -> None:
        deadline = time.monotonic() + 3
        while discovery._ha_inflight and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_a_slow_reader_never_holds_the_request_and_refreshes_in_the_background(self) -> None:
        calls = []
        def slow(url, token):
            calls.append(1)
            time.sleep(0.4)
            return STATES
        started = time.monotonic()
        self.assertEqual(discovery.home_assistant_entities(self.settings, slow), ("pending", []))
        self.assertLess(time.monotonic() - started, 0.2, "the first call returns at once")
        self.assertEqual(discovery.home_assistant_entities(self.settings, slow), ("pending", []))
        self.assertEqual(len(calls), 1, "one refresh at a time")
        self.settle()
        state, options = discovery.home_assistant_entities(self.settings, slow)
        self.assertEqual((state, len(options)), ("ready", 3))
        self.assertEqual(len(calls), 1, "the finished result is reused for the cache window")

    def test_a_failed_read_is_reused_and_old_entities_stay_while_refreshing(self) -> None:
        def fail(url, token):
            raise OSError("refused")
        discovery.home_assistant_entities(self.settings, fail)
        self.settle()
        self.assertEqual(discovery.home_assistant_entities(self.settings, fail), ("unavailable", []))
        discovery.clear_cache()
        discovery.home_assistant_entities(self.settings, lambda url, token: STATES, wait=2)
        key = next(iter(discovery._ha_cache))
        discovery._ha_cache[key] = (time.monotonic() - discovery.HA_CACHE_SECONDS - 1, discovery._ha_cache[key][1])
        gate = []
        def later(url, token):
            time.sleep(0.2)
            gate.append(1)
            return STATES
        state, options = discovery.home_assistant_entities(self.settings, later)
        self.assertEqual((state, len(options)), ("ready", 3), "the older good list is shown while the refresh runs")
        self.settle()

    def test_a_different_token_is_read_afresh(self) -> None:
        reader = mock.Mock(return_value=STATES)
        discovery.home_assistant_entities(self.settings, reader, wait=2)
        discovery.home_assistant_entities({**self.settings, "HOME_ASSISTANT_TOKEN": TOKEN + "x"}, reader, wait=2)
        self.assertEqual(reader.call_count, 2)

    def test_a_late_worker_neither_clears_a_newer_flights_marker_nor_writes_after_a_clear(self) -> None:
        import threading
        release_old, release_new = threading.Event(), threading.Event()
        discovery.home_assistant_entities(self.settings, lambda url, token: release_old.wait(5) and STATES)
        discovery.clear_cache()  # the saved address or token changed
        time.sleep(0.02)
        discovery.home_assistant_entities(self.settings, lambda url, token: release_new.wait(5) and STATES)
        key = next(iter(discovery._ha_inflight))
        newer = discovery._ha_inflight[key]
        release_old.set()
        time.sleep(0.2)
        self.assertEqual(discovery._ha_inflight.get(key), newer, "the old worker left the newer flight's marker alone")
        self.assertNotIn(key, discovery._ha_cache, "and wrote nothing")
        release_new.set()
        self.settle()
        self.assertIn(key, discovery._ha_cache)

    def test_discover_options_never_raises(self) -> None:
        with mock.patch.object(discovery, "can_interface_options", side_effect=RuntimeError("boom")):
            found = discovery.discover_options({}, None, Path("/nonexistent-vesselstack-test"), Path("/nonexistent-vesselstack-test"))
        self.assertNotIn("SOCKETCAN_INTERFACE", found)
        self.assertEqual(found["ALERT_BILGE_ENTITY"], {"options_note": discovery.HA_NOTE_NEEDS_TOKEN})


class ApiConfig(unittest.TestCase):
    def setUp(self) -> None:
        discovery.clear_cache()
        panel.panel_discovery.clear_cache()

    def settle(self) -> None:
        deadline = time.monotonic() + 3
        while panel.panel_discovery._ha_inflight and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_config_never_waits_for_a_slow_home_assistant(self) -> None:
        vessel = {"HOME_ASSISTANT_URL": "http://127.0.0.1:8123", "HOME_ASSISTANT_TOKEN": TOKEN}
        def slow(url, token):
            time.sleep(1.0)
            return STATES
        started = time.monotonic()
        fields, _ = self.fields(vessel, slow)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertIs(fields["ALERT_BILGE_ENTITY"]["options_pending"], True)
        self.settle()

    def fields(self, vessel: dict[str, str], reader=None) -> tuple[dict, dict]:
        patches = [mock.patch.object(panel, "parse_env", return_value=vessel), mock.patch.object(panel, "chat_overrides", return_value=set())]
        if reader is not None:
            patches.append(mock.patch.object(panel, "read_home_assistant_states", reader))
        with patches[0], patches[1], (patches[2] if reader is not None else mock.MagicMock()):
            result = panel.public_configuration()
        return {item["key"]: item for item in result["fields"]}, result

    def test_discovered_lists_merge_into_the_presets_without_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            net = make_net(Path(raw) / "net", {"wlan0": {"wireless"}, "eth0": set(), "can0": set()})
            real = panel.panel_discovery.discover_options
            with mock.patch.object(panel.panel_discovery, "discover_options", lambda settings, fetch: real(settings, fetch, net, Path(raw) / "none")):
                fields, _ = self.fields({})
        self.assertEqual([item["value"] for item in fields["VESSELSTACK_UNTRUSTED_INTERFACE"]["options"]], ["wlan0", "eth0"])
        self.assertEqual([item["value"] for item in fields["SOCKETCAN_INTERFACE"]["options"]], ["can0"])
        self.assertEqual([item["value"] for item in fields["AIS_DEVICE"]["options"]], ["/dev/bus/usb"])
        self.assertEqual(fields["BOAT_TIMEZONE"]["control"], "datalist")
        self.assertIn("Europe/Lisbon", [item["value"] for item in fields["BOAT_TIMEZONE"]["options"]])

    def test_home_assistant_entities_appear_only_with_a_token_and_a_good_read(self) -> None:
        fields, _ = self.fields({"HOME_ASSISTANT_URL": "http://127.0.0.1:8123"})
        self.assertEqual(fields["ALERT_BILGE_ENTITY"]["options"], [])
        self.assertEqual(fields["ALERT_BILGE_ENTITY"]["options_note"], "Connect Home Assistant to choose from a list.")
        discovery.clear_cache(); panel.panel_discovery.clear_cache()
        vessel = {"HOME_ASSISTANT_URL": "http://127.0.0.1:8123", "HOME_ASSISTANT_TOKEN": TOKEN}
        reader = lambda url, token: STATES
        fields, _ = self.fields(vessel, reader)
        self.assertEqual(fields["ALERT_SHORE_POWER_ENTITY"]["options"], [], "the first load never waits for Home Assistant")
        self.assertIs(fields["ALERT_SHORE_POWER_ENTITY"]["options_pending"], True)
        self.assertIs(fields["ALERT_BILGE_ENTITY"]["options_pending"], True)
        self.settle()
        fields, result = self.fields(vessel, reader)
        self.assertEqual(len(fields["ALERT_SHORE_POWER_ENTITY"]["options"]), 3)
        self.assertNotIn("options_pending", fields["ALERT_SHORE_POWER_ENTITY"])
        self.assertNotIn("options_note", fields["ALERT_BILGE_ENTITY"])
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_failed_read_falls_back_to_the_text_box_and_never_leaks_the_token(self) -> None:
        vessel = {"HOME_ASSISTANT_URL": "http://127.0.0.1:8123", "HOME_ASSISTANT_TOKEN": TOKEN}
        def fail(url, token):
            raise TimeoutError(f"slow {token}")
        self.fields(vessel, fail)
        self.settle()
        fields, result = self.fields(vessel, fail)
        self.assertEqual(fields["ALERT_BILGE_ENTITY"]["options"], [])
        self.assertIn("not available right now", fields["ALERT_BILGE_ENTITY"]["options_note"])
        self.assertNotIn("did not answer", fields["ALERT_BILGE_ENTITY"]["options_note"])
        self.assertNotIn("options_pending", fields["ALERT_BILGE_ENTITY"])
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual(result["values"]["HOME_ASSISTANT_TOKEN"], {"configured": True})

    def test_saving_the_home_assistant_address_or_token_drops_the_cached_entities_and_any_save_forgets_the_checklist(self) -> None:
        import tempfile as _tempfile
        with _tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel, chat, control = root / "vessel.env", root / "chat.env", root / "control.env"
            panel.write_env(vessel, {"BOAT_NAME": "Old"}, [])
            panel.write_env(chat, {}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "t"}, [])
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control, CONFIG_BACKUP_ROOT=root / "backups"), \
                    mock.patch.object(panel.panel_discovery, "clear_cache") as cleared, \
                    mock.patch.object(panel.panel_first_run, "forget_cache") as forgotten:
                panel._update_configuration({"BOAT_NAME": "New"})
                self.assertEqual((cleared.call_count, forgotten.call_count), (0, 1), "an unrelated save keeps the entity list")
                panel._update_configuration({"HOME_ASSISTANT_URL": "http://127.0.0.1:8123"})
                self.assertEqual((cleared.call_count, forgotten.call_count), (1, 2))
                panel._update_configuration({"HOME_ASSISTANT_TOKEN": "fictional-token-value-0123456789"})
                self.assertEqual((cleared.call_count, forgotten.call_count), (2, 3))

    def test_the_reader_uses_the_equipment_feed_restrictions(self) -> None:
        with mock.patch.object(panel, "equipment_read_feed", return_value=[]) as feed:
            panel.read_home_assistant_states("http://127.0.0.1:8123", TOKEN)
        endpoint, suffix, token, expected = feed.call_args.args[:4]
        self.assertEqual((endpoint, suffix, token, expected), (("http", "127.0.0.1", 8123, ""), "/api/states", TOKEN, list))
        with mock.patch.object(panel, "equipment_read_feed") as feed:
            with self.assertRaises(ValueError):
                panel.read_home_assistant_states("http://homeassistant.example.test:8123", TOKEN)
            feed.assert_not_called()
        # The real reader refuses an address outside the boat's own networks before it opens a socket.
        with mock.patch("socket.socket") as opened:
            with self.assertRaises(OSError):
                panel.read_home_assistant_states("http://203.0.113.9:8123", TOKEN)
            opened.assert_not_called()

    def test_a_hook_failure_leaves_the_plain_fields(self) -> None:
        with mock.patch.object(panel.panel_discovery, "discover_options", side_effect=RuntimeError("boom")):
            fields, _ = self.fields({})
        self.assertEqual(fields["BOAT_TIMEZONE"]["options"], [])
        self.assertEqual(fields["AIS_DEVICE"]["options"][0]["value"], "/dev/bus/usb")


class StaticChoices(unittest.TestCase):
    def test_blank_means_matches_the_registry_default_for_every_field(self) -> None:
        for key, entry in panel.FIELD_BY_KEY.items():
            if "blank_means" not in entry:
                continue
            with self.subTest(key=key):
                self.assertEqual(entry["blank_means"], panel.CONFIG_SETTINGS[key].default)
                self.assertIn(entry["blank_means"], [item["value"] for item in entry["options"]], "the default must be one of the offered values")

    def test_pinned_defaults(self) -> None:
        expected = {"ALERT_REPEAT_MINUTES": "60", "ALERT_STALE_DATA_MINUTES": "15", "VESSELSTACK_JOURNAL_MAX_USE": "200M",
                    "PROMETHEUS_RETENTION": "30d", "AIS_DEVICE": "/dev/bus/usb",
                    "SOCKETCAN_INTERFACE": "can0", "VESSELSTACK_UNTRUSTED_INTERFACE": "wlan0"}
        for key, value in expected.items():
            self.assertEqual(panel.FIELD_BY_KEY[key]["blank_means"], value, key)
        for key in ("HOME_ASSISTANT_URL", "SIGNALK_URL"):  # blank means "not configured" to the panel's own readers
            self.assertNotIn("blank_means", panel.FIELD_BY_KEY[key], key)
        install = (ROOT / "install.sh").read_text()
        for line in ('${ALERT_REPEAT_MINUTES:=60}', '${ALERT_STALE_DATA_MINUTES:=15}', '${VESSELSTACK_JOURNAL_MAX_USE:=200M}',
                     '${PROMETHEUS_RETENTION:=30d}', '${HOME_ASSISTANT_URL:=http://127.0.0.1:8123}'):
            self.assertIn(line, install)


if __name__ == "__main__":
    unittest.main()
