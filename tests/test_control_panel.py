#!/usr/bin/env python3

from __future__ import annotations

import stat
import signal
import http.client
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vesselstack_control_panel", ROOT / "control-panel/app.py")
assert SPEC and SPEC.loader
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)
# Keep the durable lifecycle lock inside the test fixture rather than the
# privileged production default. Individual tests still patch their env files.
panel.ROOT = Path(tempfile.mkdtemp(prefix="vesselstack-panel-test-"))
panel_system_root = Path(tempfile.mkdtemp(prefix="vesselstack-panel-system-"))
os.environ["VESSELSTACK_SYSTEM_ROOT"] = str(panel_system_root)


sys.path[:0] = [str(ROOT / "displays"), str(ROOT / "tests"), str(ROOT / "tests" / "fixtures")]


class OwnerExperienceTests(unittest.TestCase):
    # The panel can import owner_setup directly or load it from the worktree.
    owner_setup = sys.modules[panel.owner_setup_read.__module__] if panel.owner_setup_read.__module__ in sys.modules else panel._owner_setup_module

    def test_settings_help_explains_private_network_and_on_page_actions(self) -> None:
        fields = {item["key"]: item for item in panel.FIELDS}
        self.assertEqual(fields["REMOTE_PANEL_SERVE"]["kind"], "boolean")
        self.assertEqual(fields["REMOTE_ACCESS"]["kind"], "select")
        tailnet = fields["REMOTE_PANEL_SERVE"]["description"]
        self.assertIn("private Tailscale network (your tailnet)", tailnet)
        self.assertIn("this computer only (127.0.0.1)", tailnet)
        home_assistant = fields["HOMEASSISTANT_BIND_ADDRESS"]["description"]
        self.assertLess(home_assistant.index("Choose Save and apply"), home_assistant.index("sudo vesselstackctl lan"))
        self.assertNotIn("configuration.yaml", home_assistant)
        self.assertNotIn("http block", home_assistant)
        self.assertIn("Home Assistant's own web settings", home_assistant)
        panel_host = fields["CONTROL_PANEL_HOST"]["description"]
        self.assertLess(panel_host.index("choose Save only"), panel_host.index("sudo vesselstackctl panel-access lan"))
        self.assertIn("127.0.0.1", panel_host)

    def test_equipment_display_reading_converts_units_without_changing_raw_identity(self) -> None:
        reading = {"id": "a" * 64, "value": 1.2345, "unit": "m", "raw_value": 1.2345, "raw_unit": "m"}
        customary = panel.display_reading(reading, {"BOAT_UNITS": "us_customary"})
        metric = panel.display_reading(reading, {"BOAT_UNITS": "nautical"})
        self.assertEqual((customary["value"], customary["unit"]), (4.1, "ft"))
        self.assertEqual((metric["value"], metric["unit"]), (1.2, "m"))
        self.assertEqual((customary["raw_value"], customary["raw_unit"], customary["id"]), (1.2345, "m", "a" * 64))

    def test_equipment_display_reading_rounds_voltage_to_two_decimals(self) -> None:
        reading = {"value": 12.3456, "unit": "V", "raw_value": 12.3456, "raw_unit": "V"}
        shown = panel.display_reading(reading, {})
        self.assertEqual((shown["value"], shown["unit"]), (12.35, "V"))

    def test_equipment_display_reading_keeps_speeds_in_knots(self) -> None:
        reading = {"value": 1.2345, "unit": "m/s", "raw_value": 1.2345, "raw_unit": "m/s"}
        for units in ("us_customary", "metric", "nautical", ""):
            with self.subTest(units=units):
                shown = panel.display_reading(reading, {"BOAT_UNITS": units})
                self.assertEqual((shown["value"], shown["unit"]), (2.4, "kn"))

    def test_owner_setup_evidence_preserves_raw_reading_fields(self) -> None:
        candidate = {"value": 4.1, "unit": "ft", "raw_value": 1.25, "raw_unit": "m",
                     "observed_at": "2026-12-07T11:59:00Z", "source": "Signal K",
                     "source_path": "environment.depth.belowTransducer", "label": "depth", "fresh": True}
        evidence = self.owner_setup._equipment_evidence({}, lambda settings: [candidate])
        self.assertEqual(evidence["measurement"]["raw_value"], 1.25)
        self.assertEqual(evidence["measurement"]["raw_unit"], "m")

    def test_owner_setup_fresh_and_stale_evidence_use_owner_facing_reasons(self) -> None:
        base = {"value": 4.1, "unit": "V", "raw_value": 4.1, "raw_unit": "V",
                "observed_at": "2026-12-07T11:59:00Z", "source": "Signal K",
                "source_path": "electrical.batteries.house.voltage", "label": "House battery"}
        fresh = self.owner_setup._equipment_evidence({}, lambda settings: [{**base, "fresh": True}])
        stale = self.owner_setup._equipment_evidence({}, lambda settings: [{**base, "fresh": False}])
        self.assertEqual(fresh["reason"], "This reading arrived in the last 15 minutes.")
        self.assertEqual(stale["reason"], "This is the last reading received. Nothing newer has arrived.")

    def test_owner_setup_empty_reading_has_plain_recovery_message(self) -> None:
        evidence = self.owner_setup._equipment_evidence({}, lambda settings: [])
        self.assertEqual(evidence["reason"], "No readings yet. Check that your source is connected and turned on.")

    def test_owner_setup_verified_traffic_with_no_supported_reading_uses_plain_message(self) -> None:
        module = self.owner_setup
        with mock.patch.object(module, "_RX_BASELINES", {"can0": 0}), \
             mock.patch.object(module, "_read", return_value={"draft": None}), \
             mock.patch.object(module, "_storage", return_value={}), \
             mock.patch.object(module, "_adapter_evidence", return_value={"rx_packets": {"can0": 2}}), \
             mock.patch.object(module, "_history", return_value={"status": "none"}), \
             mock.patch.object(module, "_features", return_value=[]):
            state = module.read(Path("/tmp"), "/tmp", {}, discover=lambda settings: [])
        self.assertEqual(state["boundaries"]["traffic"], "verified")
        self.assertEqual(state["reading"]["reason"], "Data is arriving, but none of the readings shown here yet.")

    def test_unexpected_post_failure_is_private(self) -> None:
        handler = mock.Mock(path="/api/config?secret=query-value", headers={}, command="POST")
        handler.auth_context.return_value = {"kind": "token"}
        handler.read_payload.return_value = {"settings": {}}
        with mock.patch.object(panel, "update_configuration", side_effect=RuntimeError("private detail")), \
             self.assertLogs(panel.__name__, level="ERROR") as logged:
            panel.ControlPanelHandler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 500)
        self.assertNotIn("private detail", str(handler.send_json.call_args))
        self.assertNotIn("private detail", str(logged.output))
        self.assertNotIn("secret=query-value", str(logged.output))
        self.assertIn("method=POST", str(logged.output))
        self.assertIn("path=/api/config", str(logged.output))
        self.assertIn("exception=RuntimeError", str(logged.output))
        self.assertIn("traceback=", str(logged.output))
        self.assertIn("do_POST", str(logged.output))

    def test_chat_pairing_helper_launch_failure_has_owner_fallback(self) -> None:
        handler = mock.Mock(
            path="/api/auth/pairing",
            headers={"Origin": "http://127.0.0.1:8780", "Host": "127.0.0.1:8780"},
            command="POST",
            request_version="HTTP/1.1",
        )
        handler.require_auth.return_value = True
        handler.auth_context.return_value = {"kind": "token"}
        handler.post_auth = panel.ControlPanelHandler.post_auth.__get__(handler, panel.ControlPanelHandler)
        handler.post_auth_pairing = panel.ControlPanelHandler.post_auth_pairing.__get__(handler, panel.ControlPanelHandler)
        for admin, command in ((False, "sudo vesselstackctl panel-link --for chat"),
                               (True, "sudo vesselstackctl panel-link --for chat --admin")):
            with self.subTest(admin=admin), tempfile.TemporaryDirectory() as directory:
                def blocked_runner(*args: object, **kwargs: object) -> object:
                    raise PermissionError(1, "secret helper detail code=ABCDE-FGHJK")

                store = panel.vsauth.AuthStore(Path(directory) / "auth.json", inherit_owner=True, runner=blocked_runner)
                handler.read_payload.return_value = {"for": "chat", "admin": admin}
                with mock.patch.object(store, "_euid", return_value=0), \
                     mock.patch.object(store, "_parent_owner", return_value=(1001, 1001)), \
                     mock.patch.object(panel, "chat_auth_store", return_value=store), \
                     mock.patch.object(panel, "effective_chat_token", return_value="admin-secret"), \
                     mock.patch.object(panel, "load_effective_chat_endpoint", return_value={"host": "127.0.0.1", "port": 8765}), \
                     self.assertLogs(panel.vsauth.__name__, level="ERROR") as logged:
                    panel.ControlPanelHandler.do_POST(handler)
                self.assertEqual(handler.send_json.call_args.args[0], 500)
                response = handler.send_json.call_args.args[1]["error"]
                self.assertTrue(response.endswith(command), response)
                captured = "\n".join(logged.output) + response
                self.assertNotIn("ABCDE-FGHJK", captured)
                self.assertNotIn("admin-secret", captured)
                self.assertTrue(logged.records[0].getMessage().startswith("<3>"))
                self.assertIn("vesselstack_authctl.py", logged.records[0].getMessage())
                self.assertIn("PermissionError", logged.records[0].getMessage())
                self.assertIn("errno=1", logged.records[0].getMessage())

    def test_500_access_log_uses_query_free_path(self) -> None:
        handler = mock.Mock(path="/api/config?secret=query-value", command="POST", request_version="HTTP/1.1")
        panel.ControlPanelHandler.log_request(handler, 500, 123)
        handler.log_message.assert_called_once_with('"%s %s %s" %s %s', "POST", "/api/config", "HTTP/1.1", 500, 123)
        self.assertNotIn("query-value", str(handler.log_message.call_args))

    def test_display_readiness_includes_custom_settings_path_and_preserves_hints(self) -> None:
        custom_env = Path("/fictional/config/custom.env")
        responses = {
            ("list", "--json"): {"schema": 1, "displays": [{"id": "helm", "name": "Helm", "board": "b"}]},
            ("show", "helm", "--json"): {
                "schema": 1,
                "display": {"id": "helm"},
                "readiness": {"data_bind_hint": "keep this", "last_flash": None},
            },
        }

        def fake_display_tool(args: list[str], **_: object) -> dict:
            return responses[tuple(args)]

        with mock.patch.object(panel, "VESSEL_ENV", custom_env), \
             mock.patch.object(panel, "run_display_tool", side_effect=fake_display_tool):
            result = panel.display_details()
        readiness = result["displays"][0]["readiness"]
        self.assertEqual(readiness["settings_path"], str(custom_env))
        self.assertEqual(readiness["data_bind_hint"], "keep this")
        self.assertIsNone(readiness["last_flash"])

    def test_discovery_rounds_only_the_ui_copy(self) -> None:
        handler = mock.Mock(path="/api/equipment/discover?kind=battery", headers={})
        original = {"id": "sample", "value": 12.3456, "unit": "V"}
        with mock.patch.object(panel, "parse_env", return_value={}), \
             mock.patch.object(panel, "equipment_discover", return_value={"candidates": [original]}):
            panel.ControlPanelHandler.do_GET(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 200)
        sample = handler.send_json.call_args.args[1]["candidates"][0]
        self.assertEqual((sample["value"], sample["raw_value"], sample["raw_unit"]), (12.35, 12.3456, "V"))
        self.assertEqual(original["value"], 12.3456)


class EnvironmentFileTests(unittest.TestCase):

    def test_round_trip_supports_spaces_and_empty_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.env"
            panel.write_env(path, {"BOAT_NAME": "Test Boat", "EMPTY": "", "ENABLED": "true"}, ["BOAT_NAME", "EMPTY"])
            self.assertEqual(
                panel.parse_env(path),
                {"BOAT_NAME": "Test Boat", "EMPTY": "", "ENABLED": "true"},
            )
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_legacy_nautical_units_display_as_metric_without_rewriting_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            vessel.write_text("BOAT_NAME=Old Boat\nBOAT_UNITS=nautical\n")
            before = vessel.read_bytes()
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=root / "chat.env", PANEL_ENV=root / "control.env"):
                values = panel.public_configuration()["values"]
            self.assertEqual(values["BOAT_UNITS"], "metric")
            self.assertEqual(vessel.read_bytes(), before)
            self.assertIn(values["BOAT_UNITS"], panel.FIELD_BY_KEY["BOAT_UNITS"]["choices"])
        with self.assertRaises(ValueError):
            panel.validate_value(panel.FIELD_BY_KEY["BOAT_UNITS"], "imperial")

    def test_public_configuration_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            chat = root / "chat.env"
            control = root / "control.env"
            panel.write_env(vessel, {"BOAT_NAME": "Test Boat", "INFLUXDB_TOKEN": "secret"}, [])
            panel.write_env(chat, {"OPENAI_API_KEY": "also-secret"}, [])
            panel.write_env(control, {"CONTROL_PANEL_HOST": "127.0.0.1"}, [])
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control):
                result = panel.public_configuration()["values"]
            self.assertEqual(result["BOAT_NAME"], "Test Boat")
            self.assertEqual(result["INFLUXDB_TOKEN"], {"configured": True})
            self.assertEqual(result["OPENAI_API_KEY"], {"configured": True})
            self.assertNotIn("secret", str(result))

    def test_homepage_settings_have_defaults_and_persist_valid_choices(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            panel.write_env(vessel, {"BOAT_NAME": "Test Boat"}, [])
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=root / "chat.env",
                                     PANEL_ENV=root / "control.env", CONFIG_BACKUP_ROOT=root / "backups"):
                defaults = panel.public_configuration()["values"]
                self.assertEqual(defaults["HOMEPAGE_THEME"], "dark")
                self.assertEqual(defaults["HOMEPAGE_CLOCK"], "24h")
                choices = {"HOMEPAGE_THEME": "light", "HOMEPAGE_HEADING": "brand",
                           "HOMEPAGE_COLUMNS": "wide", "HOMEPAGE_CLOCK": "hidden"}
                panel.update_configuration(choices)
                values = panel.parse_env(vessel)
                self.assertEqual({key: values[key] for key in choices}, choices)
                with self.assertRaises(ValueError):
                    panel.update_configuration({"HOMEPAGE_THEME": "custom"})
                self.assertEqual(panel.parse_env(vessel), values)

    def test_blank_secret_update_preserves_existing_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            chat = root / "chat.env"
            control = root / "control.env"
            panel.write_env(vessel, {"BOAT_NAME": "Old", "INFLUXDB_TOKEN": "keep-me"}, [])
            panel.write_env(chat, {}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "panel-token"}, [])
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control, CONFIG_BACKUP_ROOT=root / "backups"):
                backup = panel.update_configuration({"BOAT_NAME": "New Boat", "INFLUXDB_TOKEN": ""})
            values = panel.parse_env(vessel)
            self.assertEqual(values["BOAT_NAME"], "New Boat")
            self.assertEqual(values["INFLUXDB_TOKEN"], "keep-me")
            self.assertEqual((Path(backup) / "vessel.env").stat().st_mode & 0o777, 0o600)

    def test_null_secret_update_clears_existing_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            chat = root / "chat.env"
            control = root / "control.env"
            panel.write_env(vessel, {"MQTT_PASSWORD": "remove-me"}, [])
            panel.write_env(chat, {}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "panel-token"}, [])
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control, CONFIG_BACKUP_ROOT=root / "backups"):
                panel.update_configuration({"MQTT_PASSWORD": None})
            self.assertEqual(panel.parse_env(vessel)["MQTT_PASSWORD"], "")

    def test_partial_write_failure_restores_all_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel = root / "vessel.env"
            chat = root / "chat.env"
            control = root / "control.env"
            panel.write_env(vessel, {"BOAT_NAME": "Original"}, [])
            panel.write_env(chat, {"BOAT_CHAT_MODEL": "original-model"}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "panel-token"}, [])
            original_write = panel.write_env
            calls = 0

            def fail_second_write(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("simulated write failure")
                return original_write(*args, **kwargs)

            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control, CONFIG_BACKUP_ROOT=root / "backups"), mock.patch.object(panel, "write_env", side_effect=fail_second_write):
                with self.assertRaisesRegex(OSError, "simulated"):
                    panel.update_configuration({"BOAT_NAME": "Changed", "BOAT_CHAT_MODEL": "changed-model"})
            self.assertEqual(panel.parse_env(vessel)["BOAT_NAME"], "Original")
            self.assertEqual(panel.parse_env(chat)["BOAT_CHAT_MODEL"], "original-model")


class OverrideFileSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.override = self.root / "boat-chat.env"
        patcher = mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(self.override)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_clears_only_stale_keys_and_preserves_mode(self) -> None:
        self.override.write_text("KEEP=1\nDROP=2\n")
        os.chmod(self.override, 0o640)
        panel.clear_chat_overrides({"DROP", "ABSENT"}, {})
        self.assertEqual(self.override.read_text(), "KEEP=1\n")
        self.assertEqual(self.override.stat().st_mode & 0o777, 0o640)
        self.assertEqual([p.name for p in self.root.iterdir()], ["boat-chat.env"])

    def test_symlinked_override_is_neither_read_nor_replaced(self) -> None:
        target = self.root / "victim"
        target.write_text("DROP=secret\n")
        self.override.symlink_to(target)
        panel.clear_chat_overrides({"DROP"}, {})
        self.assertTrue(self.override.is_symlink())
        self.assertEqual(target.read_text(), "DROP=secret\n")
        self.assertEqual(panel.chat_overrides({}), set())

    def test_replace_refuses_symlink_and_cleans_temp_on_failure(self) -> None:
        target = self.root / "victim"
        target.write_text("x")
        self.override.symlink_to(target)
        with self.assertRaises(OSError):
            panel.replace_in_service_dir(self.override, "y\n")
        self.assertEqual(target.read_text(), "x")
        self.override.unlink()
        self.override.write_text("a=1\n")
        with mock.patch.object(panel.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                panel.replace_in_service_dir(self.override, "b=2\n")
        self.assertEqual(self.override.read_text(), "a=1\n")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["boat-chat.env", "victim"])

    @contextlib.contextmanager
    def not_hanging(self):
        def stuck(*_):
            raise AssertionError("open() waited for the other end of a FIFO")
        previous = signal.signal(signal.SIGALRM, stuck)
        signal.alarm(5)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_fifo_and_device_are_refused_without_waiting(self) -> None:
        os.mkfifo(self.override)
        with self.not_hanging():
            for call in (lambda: panel._read_nofollow(self.override),
                         lambda: panel.replace_in_service_dir(self.override, "y\n"),
                         lambda: panel._read_nofollow(Path("/dev/null"))):
                with self.assertRaisesRegex(OSError, "not a regular file"):
                    call()
            self.assertEqual(panel.chat_overrides({}), set())
            panel.clear_chat_overrides({"DROP"}, {})
        self.assertTrue(stat.S_ISFIFO(os.lstat(self.override).st_mode))

    def test_a_hard_linked_override_is_neither_read_nor_replaced(self) -> None:
        other = self.root / "other"
        other.write_text("DROP=1\nKEEP=1\n")
        os.link(other, self.override)
        self.assertEqual(panel.chat_overrides({}), set())
        panel.clear_chat_overrides({"DROP"}, {})
        with self.assertRaisesRegex(OSError, "one name"):
            panel.replace_in_service_dir(self.override, "KEEP=1\n")
        self.assertEqual(os.stat(self.override).st_ino, os.stat(other).st_ino)
        self.assertEqual(other.read_text(), "DROP=1\nKEEP=1\n")

    def test_predictable_tmp_symlink_is_not_followed(self) -> None:
        victim = self.root / "victim"
        victim.write_text("keep")
        (self.root / "boat-chat.env.tmp").symlink_to(victim)
        self.override.write_text("DROP=1\nKEEP=1\n")
        panel.clear_chat_overrides({"DROP"}, {})
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(self.override.read_text(), "KEEP=1\n")


class RootReachableSettingTests(unittest.TestCase):
    def test_hostile_values_are_refused(self) -> None:
        cases = {
            "SOCKETCAN_INTERFACE": ["vcan0 ; /bin/sh -c id ;", "can0 up", "--help"],
            "VESSELSTACK_UNTRUSTED_INTERFACE": ["wlan0; $(id)", "--help"],
            "AIS_DEVICE": ["/dev/mmcblk0", "/dev/bus/usb/../../mmcblk0"],
            "AIS_IMAGE": ["evil.example.com:5000/attacker/img:latest", "ghcr.io/other/ais-catcher:v1", "ghcr.io/jvde-github/ais-catcher:v0.70@"],
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    panel.validate_value(panel.FIELD_BY_KEY[key], value)

    def test_ais_image_message_points_to_manual_edit(self) -> None:
        with self.assertRaisesRegex(ValueError, "edit vesselstack.env by hand"):
            panel.validate_value(panel.FIELD_BY_KEY["AIS_IMAGE"], "evil.example.com:5000/attacker/img:latest")

    def test_normal_values_are_accepted(self) -> None:
        for key, value in [("SOCKETCAN_INTERFACE", "can0"), ("SOCKETCAN_INTERFACE", "vcan0"), ("VESSELSTACK_UNTRUSTED_INTERFACE", "wlan0"),
                           ("AIS_DEVICE", "/dev/bus/usb"), ("AIS_IMAGE", ""), ("AIS_IMAGE", "ghcr.io/jvde-github/ais-catcher:v0.71"),
                           ("AIS_IMAGE", "ghcr.io/jvde-github/ais-catcher:v0.70@sha256:" + "a" * 64)]:
            with self.subTest(key=key, value=value):
                self.assertEqual(panel.validate_value(panel.FIELD_BY_KEY[key], value), value)


class CommandAllowlistTests(unittest.TestCase):
    def test_component_membership_commands_are_allowlisted(self) -> None:
        self.assertEqual(panel.component_command("grafana", "remove")[-3:], ["component", "remove", "grafana"])
        with self.assertRaises(ValueError):
            panel.component_command("arbitrary", "remove")

    def test_disabled_component_value_is_canonical_and_validated(self) -> None:
        spec = panel.FIELD_BY_KEY["VESSELSTACK_DISABLED_COMPONENTS"]
        self.assertEqual(panel.validate_value(spec, "grafana, influxdb"), "grafana,influxdb")
        with self.assertRaises(ValueError):
            panel.validate_value(spec, "grafana,grafana")
        with self.assertRaises(ValueError):
            panel.validate_value(spec, "unknown")

    def test_excluded_component_cannot_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {"VESSELSTACK_DISABLED_COMPONENTS": "grafana"}, [])
            with mock.patch.object(panel, "VESSEL_ENV", env):
                with self.assertRaises(ValueError):
                    panel.component_command("grafana", "start")

    def test_web_bind_change_on_ui_managed_home_assistant_is_refused(self):
        with mock.patch.object(panel, "parse_env", side_effect=[
                {"HOMEASSISTANT_VERSION": "2026.8.0", "HOMEASSISTANT_BIND_ADDRESS": "0.0.0.0"}, {}, {},
        ]), mock.patch.object(panel, "effective_chat_token", return_value=""):
            with self.assertRaises(panel.FieldErrors) as context:
                panel._update_configuration({"HOMEASSISTANT_BIND_ADDRESS": "127.0.0.1"})
            self.assertIn("HOMEASSISTANT_BIND_ADDRESS", context.exception.fields)

    def test_component_update_requires_confirmation_and_fixed_upstream_version(self) -> None:
        with mock.patch.object(panel, "parse_env", return_value={"HOMEASSISTANT_VERSION": "2026.6.4"}):
            self.assertEqual(panel.component_command("homeassistant", "update", "2026.6.5", True)[1:],
                             ["component", "update", "homeassistant", "2026.6.5", "--yes"])
            for component, version, confirm in [
                ("homeassistant", "2026.6.5", False),
                ("homeassistant", "2026.6.5", "true"),
                ("homeassistant", "latest", True),
                ("homeassistant", "2026.6.3", True),
                ("homeassistant", "--yes", True),
                ("telegram", "2026.6.5", True),
            ]:
                with self.subTest(component=component, version=version, confirm=confirm), self.assertRaises(ValueError):
                    panel.component_command(component, "update", version, confirm)

    def test_component_commands_are_argument_arrays(self) -> None:
        command = panel.component_command("grafana", "start")
        self.assertEqual(command[-3:], ["up", "-d", "grafana"])
        self.assertNotIn("sh", command[:1])

    def test_unknown_component_and_action_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            panel.component_command("arbitrary-service", "start")
        with self.assertRaises(ValueError):
            panel.component_command("grafana", "delete")

    def test_disabled_optional_workers_cannot_be_started(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vessel = Path(directory) / "vessel.env"
            panel.write_env(vessel, {"TELEGRAM_ENABLE": "false", "ALERTS_ENABLE": "false", "TELEMETRY_INDEXER_ENABLE": "false"}, [])
            with mock.patch.object(panel, "VESSEL_ENV", vessel):
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("telegram", "start")
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("alerts", "start")
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("alerts", "restart")
                self.assertEqual(panel.component_command("alerts", "stop"), ["systemctl", "stop", "vesselstack-alerts.timer"])
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("telemetry-indexer", "restart")

    def test_enabled_optional_workers_use_fixed_units(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vessel = Path(directory) / "vessel.env"
            panel.write_env(vessel, {"TELEGRAM_ENABLE": "true", "ALERTS_ENABLE": "true", "TELEMETRY_INDEXER_ENABLE": "true"}, [])
            with mock.patch.object(panel, "VESSEL_ENV", vessel):
                self.assertEqual(panel.component_command("telegram", "start"), ["systemctl", "start", "vesselstack-chat-telegram.service"])
                self.assertEqual(panel.component_command("alerts", "start"), ["systemctl", "start", "vesselstack-alerts.timer"])
                self.assertEqual(panel.component_command("telemetry-indexer", "restart"), ["systemctl", "restart", "vesselstack-telemetry-indexer.timer"])

    def test_metrics_and_sample_workers_follow_enable_flags(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            env.write_text("NODE_EXPORTER_ENABLE=false\nTELEMETRY_INDEXER_ENABLE=false\n")
            with mock.patch.object(panel, "VESSEL_ENV", env):
                for component in ("node-exporter", "telemetry-sample"):
                    with self.assertRaises(ValueError):
                        panel.component_command(component, "start")
                env.write_text("NODE_EXPORTER_ENABLE=true\nTELEMETRY_INDEXER_ENABLE=true\n")
                self.assertIn("node-exporter", panel.component_command("node-exporter", "start"))
                self.assertEqual(panel.component_command("telemetry-sample", "restart"), ["systemctl", "restart", "vesselstack-telemetry-sample.timer"])

    def test_nodered_starts_only_when_enabled_and_prepared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = root / "vessel.env"
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "ROOT", root):
                env.write_text("NODERED_ENABLE=false\n")
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("nodered", "start")
                env.write_text("NODERED_ENABLE=true\n")
                for verb in ("start", "restart"):
                    with self.assertRaisesRegex(ValueError, "not prepared"):
                        panel.component_command("nodered", verb)
                self.assertNotIn("nodered", panel.compose_base())  # an unprepared profile would break every compose call
                (root / "config" / "node-red").mkdir(parents=True)
                (root / "config" / "nodered.env").write_text("")
                (root / "config" / "node-red" / "settings.js").write_text("module.exports={}\n")
                with self.assertRaisesRegex(ValueError, "not prepared"):  # empty nodered.env
                    panel.component_command("nodered", "start")
                (root / "config" / "nodered.env").write_text("A='1'\n")
                self.assertIn("nodered", panel.component_command("nodered", "start"))
                self.assertIn("nodered", panel.compose_base())
                (root / "config" / "node-red" / "settings.js").unlink()
                with self.assertRaisesRegex(ValueError, "not prepared"):
                    panel.component_command("nodered", "restart")
                self.assertEqual(panel.component_command("nodered", "stop")[-2:], ["stop", "nodered"])

    def test_displays_bridge_is_opt_in_and_token_is_secret(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vessel = Path(directory) / "vessel.env"
            with mock.patch.object(panel, "VESSEL_ENV", vessel):
                panel.write_env(vessel, {"DISPLAYS_ENABLE": "false"}, [])
                with self.assertRaisesRegex(ValueError, "disabled"):
                    panel.component_command("displays-bridge", "start")
                panel.write_env(vessel, {"DISPLAYS_ENABLE": "true"}, [])
                self.assertEqual(panel.component_command("displays-bridge", "restart"),
                                 ["systemctl", "restart", "vesselstack-displays-bridge.service"])
        self.assertEqual(panel.FIELD_BY_KEY["DISPLAYS_SIGNALK_TOKEN"]["kind"], "secret")
        self.assertEqual(panel.FIELD_BY_KEY["DISPLAYS_HA_TOKEN"]["kind"], "secret")
        self.assertEqual(panel.FIELD_BY_KEY["DISPLAYS_HA_TOKEN"]["section"], "Displays")

    def test_signal_k_naming_units_choices_and_help_text(self) -> None:
        sections = {item["section"] for item in panel.FIELDS}
        self.assertIn("Signal K & NMEA 2000", sections)
        self.assertNotIn("SignalK", sections)
        for item in panel.FIELDS:
            self.assertNotIn("SignalK", item["label"], item["key"])
            self.assertNotIn("SignalK", item["description"], item["key"])
        self.assertEqual(panel.FIELD_BY_KEY["BOAT_UNITS"]["choices"], ["us_customary", "metric"])
        self.assertEqual(panel.FIELD_BY_KEY["SIGNALK_MODE"]["choices"], ["existing", "docker", "native"])
        for key in ("SIGNALK_MODE", "SOCKETCAN_BITRATE", "AIS_DEVICE", "BOAT_TYPE", "BOAT_TIMEZONE"):
            self.assertTrue(panel.FIELD_BY_KEY[key]["description"], key)
        self.assertEqual(panel.FIELD_BY_KEY["BOAT_TIMEZONE"]["label"], "Timezone")

    def test_displays_values_mirror_the_installer_checks(self) -> None:
        user = panel.FIELD_BY_KEY["DISPLAYS_BRIDGE_MQTT_USERNAME"]
        for good in ("vesselstack-bridge", "a", "A_b.c-9", "x" * 64):
            self.assertEqual(panel.validate_value(user, good), good)
        for bad in ("bad name", "x" * 65, "bad:name", "bad/name", "b\u00e9", "bad;", "a b"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                panel.validate_value(user, bad)
        # Surrounding whitespace is stripped by validate_value; the pattern itself never accepts a newline.
        self.assertFalse(panel.MQTT_ACCOUNT_NAME.fullmatch("bridge\n"))
        with self.assertRaises(ValueError):
            panel.validate_value(panel.FIELD_BY_KEY["MQTT_USERNAME"], "bad name")
        token = panel.FIELD_BY_KEY["DISPLAYS_SIGNALK_TOKEN"]
        self.assertEqual(panel.validate_value(token, 'a$b`c"d\\e\'f#g;h%i j'), 'a$b`c"d\\e\'f#g;h%i j')
        for bad in ("a\tb", "a\x01b", "a\x7fb", "a\x00b", "a\nb", "a\rb", "a\x1bb"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                panel.validate_value(token, bad)

    def test_ha_token_rejects_control_characters_and_is_never_echoed(self) -> None:
        token = panel.FIELD_BY_KEY["DISPLAYS_HA_TOKEN"]
        self.assertEqual(panel.validate_value(token, "eyJ.abc_-d"), "eyJ.abc_-d")
        self.assertEqual(panel.validate_value(token, ""), "")
        for bad in ("a\tb", "a\nb", "a\x7fb", "a\x00b", "a\rb"):
            with self.assertRaises(ValueError, msg=repr(bad)) as caught:
                panel.validate_value(token, bad)
            self.assertTrue(str(caught.exception).startswith("Displays bridge Home Assistant token "))
            self.assertNotIn(bad, str(caught.exception))

    def test_bridge_username_must_differ_from_the_mqtt_username(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel, chat, control = root / "vessel.env", root / "chat.env", root / "control.env"
            panel.write_env(vessel, {"MQTT_USERNAME": "homeassistant", "DISPLAYS_ENABLE": "false"}, [])
            panel.write_env(chat, {}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "t"}, [])
            before = vessel.read_text()
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control,
                                     CONFIG_BACKUP_ROOT=root / "backups"):
                # Not enabled: the shared name is harmless until displays are switched on.
                panel.update_configuration({"DISPLAYS_BRIDGE_MQTT_USERNAME": "homeassistant"})
                with self.assertRaisesRegex(ValueError, "must differ"):
                    panel.update_configuration({"DISPLAYS_ENABLE": "true"})
                with self.assertRaisesRegex(ValueError, "must differ"):
                    panel.update_configuration({"DISPLAYS_ENABLE": "true",
                                                "DISPLAYS_BRIDGE_MQTT_USERNAME": "homeassistant"})
                self.assertEqual(panel.parse_env(vessel)["DISPLAYS_ENABLE"], "false")
                # The default bridge name collides with a MQTT user of the same name.
                panel.update_configuration({"MQTT_USERNAME": "vesselstack-bridge",
                                            "DISPLAYS_BRIDGE_MQTT_USERNAME": "vesselstack-bridge"})
                with self.assertRaisesRegex(ValueError, "must differ"):
                    panel.update_configuration({"DISPLAYS_ENABLE": "true"})
                panel.update_configuration({"DISPLAYS_ENABLE": "true", "MQTT_USERNAME": "homeassistant"})
                self.assertEqual(panel.parse_env(vessel)["DISPLAYS_ENABLE"], "true")
            self.assertNotEqual(before, vessel.read_text())

    def test_the_backup_before_a_restore_prunes_nothing(self) -> None:
        self.assertEqual(panel.action_command("backup", {"keep_older": True})[1:], ["backup", "--no-prune"])
        for mode, option in (("system_disk_once", "--system-disk-once"), ("mount_fstab", "--require-mounted")):
            command = panel.action_command("backup", {"keep_older": True}, {"mode": mode})
            self.assertEqual(command[1:], ["backup", option, "--no-prune"])
        for parameters in ({}, {"keep_older": "true"}):
            self.assertEqual(panel.action_command("backup", parameters)[1:], ["backup"])
        self.assertEqual(panel.action_command("restart", {"keep_older": True})[1:], ["restart"])

    def test_update_requires_reviewed_release_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "vesselstack-test"
            release.mkdir()
            with self.assertRaises(ValueError):
                panel.action_command("update", {"source_directory": release})
            (release / "install.sh").write_text("#!/bin/bash\n")
            (release / "VERSION").write_text("0.0.2\n")
            with mock.patch.object(panel, "REVIEWED_RELEASE_ROOT", root):
                command = panel.action_command("update", {"source_directory": release})
            self.assertEqual(command[-2:], ["update", str(release.resolve())])
            (release / "install.sh").chmod(0o777)
            with mock.patch.object(panel, "REVIEWED_RELEASE_ROOT", root), self.assertRaises(ValueError):
                panel.action_command("update", {"source_directory": release})

    def test_update_rejects_unsafe_entries_anywhere_in_release_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "vesselstack-test"
            for name in ("scripts", "boat-chat", "templates", "systemd"):
                (release / name).mkdir(parents=True)
            (release / "install.sh").write_text("#!/bin/bash\n")
            (release / "VERSION").write_text("0.0.2\n")
            (release / "systemd/unit.in").write_text("x\n")
            with mock.patch.object(panel, "REVIEWED_RELEASE_ROOT", root):
                panel.action_command("update", {"source_directory": release})
                (release / "systemd/unit.in").chmod(0o666)
                with self.assertRaises(ValueError):
                    panel.action_command("update", {"source_directory": release})
                (release / "systemd/unit.in").chmod(0o644)
                (release / "scripts").chmod(0o775)
                with self.assertRaises(ValueError):
                    panel.action_command("update", {"source_directory": release})
                (release / "scripts").chmod(0o755)
                (release / "templates/link").symlink_to("/etc/passwd")
                with self.assertRaises(ValueError):
                    panel.action_command("update", {"source_directory": release})
                (release / "templates/link").unlink()
                panel.action_command("update", {"source_directory": release})

    @unittest.skipIf(os.getuid() == 0, "root-owned files are always accepted")
    def test_update_rejects_foreign_owner_in_release_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "vesselstack-test"
            (release / "scripts").mkdir(parents=True)
            (release / "install.sh").write_text("#!/bin/bash\n")
            (release / "VERSION").write_text("0.0.2\n")
            with mock.patch.object(panel, "REVIEWED_RELEASE_ROOT", root), mock.patch.object(panel.os, "geteuid", return_value=os.getuid() + 12345):
                with self.assertRaises(ValueError):
                    panel.action_command("update", {"source_directory": release})


panel_which = panel.shutil.which


class ComponentVersionEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        # These tests drive OperationStore._run with a plain slot and a fake Popen: keep the AL-8 transient-unit
        # wrapper out of the way on hosts that have systemd-run (Linux CI), so the commands are seen unwrapped.
        patcher = mock.patch.object(panel.shutil, "which", side_effect=lambda name, *a, **k: None if name == "systemd-run" else panel_which(name, *a, **k))
        patcher.start()
        self.addCleanup(patcher.stop)

    """Docker Compose lets the process environment win over --env-file, and the panel holds the values it
    started with: no child of the panel may carry a component version setting."""

    def test_children_never_inherit_the_version_settings(self) -> None:
        names = ("GRAFANA_VERSION", "SIGNALK_VERSION", "AIS_IMAGE", "HOMEPAGE_VERSION")
        seen: list = []

        def fake_run(command, **kwargs):
            seen.append(kwargs.get("env"))
            return mock.Mock(returncode=0, stdout="")

        class FakeProcess:
            stdout = iter(["done\n"])

            def wait(self) -> int:
                return 0

        def fake_popen(command, **kwargs):
            seen.append(kwargs["env"])
            return FakeProcess()

        with mock.patch.dict(os.environ, {"GRAFANA_VERSION": "13.9.9", "SIGNALK_VERSION": "v2.99.0", "AIS_IMAGE": "x:1", "HOMEPAGE_VERSION": "v9.9.9", "KEEP_ME": "1"}):
            with mock.patch.object(panel.subprocess, "run", side_effect=fake_run), mock.patch.object(panel.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(panel, "release_lifecycle_slot"):
                panel.command_output(panel.compose_base() + ["ps"])
                panel.command_stdout(panel.compose_base() + ["ps", "--format", "json"])
                panel.OperationStore()._run({"label": "x", "state": "running", "output": panel.deque(maxlen=10), "exit_code": None, "finished_at": None},
                                            panel.compose_base() + ["up", "-d", "grafana"], None)
        self.assertEqual(len(seen), 3)
        for env in seen:
            self.assertIsNotNone(env)
            for name in names:
                self.assertNotIn(name, env)
            self.assertNotIn("KEEP_ME", env, "the child environment is an allow-list, not a copy")

    def test_stale_ordinary_settings_never_reach_compose_or_installer_children(self) -> None:
        seen: list = []

        def fake_run(command, **kwargs):
            seen.append(kwargs.get("env"))
            return mock.Mock(returncode=0, stdout="")

        class FakeProcess:
            stdout = iter([])

            def wait(self) -> int:
                return 0

        def fake_popen(command, **kwargs):
            seen.append(kwargs["env"])
            return FakeProcess()

        stale = {"GRAFANA_PORT": "9999", "VESSELSTACK_DATA": "/stale", "CONTROL_PANEL_TOKEN": "t", "BOAT_CHAT_SETTINGS_TOKEN": "s",
                 "PATH": "/usr/bin", "HOME": "/root", "LANG": "C.UTF-8", "LC_ALL": "C", "TERM": "dumb"}
        host = {"HTTP_PROXY": "http://p:3128", "https_proxy": "http://p:3128", "NO_PROXY": "localhost", "ALL_PROXY": "socks5://p:1080",
                "DOCKER_HOST": "unix:///run/user/1000/docker.sock", "DOCKER_CONFIG": "/home/x/.docker", "SSL_CERT_FILE": "/ca.pem",
                "SSL_CERT_DIR": "/certs", "TZ": "Europe/Lisbon"}
        with mock.patch.dict(os.environ, {**stale, **host}):
            with mock.patch.object(panel.subprocess, "run", side_effect=fake_run), mock.patch.object(panel.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(panel, "release_lifecycle_slot"):
                panel.command_output(panel.compose_base() + ["ps"])
                panel.OperationStore()._run({"label": "x", "state": "running", "output": panel.deque(maxlen=10), "exit_code": None, "finished_at": None},
                                            [str(panel.CTL), "install"], None)
        self.assertEqual(len(seen), 2)
        for env in seen:
            for name in ("GRAFANA_PORT", "VESSELSTACK_DATA", "CONTROL_PANEL_TOKEN", "BOAT_CHAT_SETTINGS_TOKEN"):
                self.assertNotIn(name, env)
            for name in ("PATH", "HOME", "LANG", "LC_ALL", "TERM"):
                self.assertEqual(env[name], stale[name])
            for name, value in host.items():
                self.assertEqual(env[name], value)
        self.assertEqual(seen[1]["VESSELSTACK_NONINTERACTIVE"], "true")
        self.assertEqual(seen[1]["VESSELSTACK_SKIP_PANEL_RESTART"], "true")

    def test_the_settings_file_is_the_only_source_in_the_compose_command(self) -> None:
        command = panel.compose_base()
        self.assertIn("--env-file", command)
        self.assertEqual(command[command.index("--env-file") + 1], str(panel.VESSEL_ENV))


class LifecycleStateTests(unittest.TestCase):
    def test_status_has_verified_external_signal_k_only_in_existing_mode_and_hides_alternatives(self) -> None:
        for mode in ("existing", "docker", "native"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                env = Path(directory) / "vessel.env"
                panel.write_env(env, {"SIGNALK_MODE": mode, "SIGNALK_URL": "http://127.0.0.1:3000"}, [])

                def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                    if command[:2] == ["docker", "compose"]:
                        rows = [{"Service": "signalk", "State": "running"}] if mode == "docker" else []
                        return 0, json.dumps(rows)
                    if command[:3] == ["systemctl", "is-active", "vesselstack-signalk.service"]:
                        return (0, "active") if mode == "native" else (3, "inactive")
                    return 3, "inactive"

                with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output), \
                        mock.patch.object(panel, "discover_signalk", return_value={"verified": True, "state": "running", "message": "Existing Signal K server discovered."}):
                    statuses = panel.component_status()
                by_id = {item["id"]: item for item in statuses}
                if mode == "existing":
                    self.assertEqual(by_id["signalk-existing"]["status"], "running")
                    self.assertNotIn("signalk", by_id)
                    self.assertNotIn("signalk-native", by_id)
                elif mode == "docker":
                    self.assertNotIn("signalk-existing", by_id)
                    self.assertEqual(by_id["signalk"]["status"], "running")
                    self.assertNotIn("signalk-native", by_id)
                else:
                    self.assertNotIn("signalk-existing", by_id)
                    self.assertNotIn("signalk", by_id)
                    self.assertEqual(by_id["signalk-native"]["status"], "running")

    def test_systemd_manager_failure_is_safe_for_every_systemd_component(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {}, [])
            def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                if command[:2] == ["docker", "compose"]:
                    return (0, "[]")
                return (1, "[Errno 2] No such file or directory: 'systemctl'")
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output), \
                    self.assertLogs(panel.__name__, level="WARNING") as logged:
                statuses = panel.component_status()
            systemd = [item for item in statuses if item["kind"] == "systemd"]
            self.assertTrue(systemd)
            self.assertTrue(all(item["detail"] == panel.COMPONENT_MANAGER_ERROR for item in systemd))
            serialized = json.dumps(statuses)
            self.assertNotIn("No such file or directory", serialized)
            self.assertNotIn("systemctl", serialized)
            self.assertIn("systemctl unavailable", "\n".join(logged.output))

    def test_status_reports_unknown_for_malformed_docker_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {"VESSELSTACK_DISABLED_COMPONENTS": "grafana"}, [])
            def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                if command[:2] == ["docker", "compose"]:
                    return (0, "not-json")
                return (3, "inactive")
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output):
                statuses = panel.component_status()
            self.assertEqual(statuses[0]["state"], "unknown")
            self.assertEqual(statuses[2]["state"], "unknown")
            self.assertEqual(statuses[-1]["state"], "inactive")

    def test_status_reports_stopped_for_valid_empty_docker_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {}, [])
            def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                return (0, "[]") if command[:2] == ["docker", "compose"] else (3, "inactive")
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output):
                statuses = panel.component_status()
            self.assertEqual(statuses[0]["state"], "stopped")

    def test_alerts_status_is_independent_of_telegram_and_preserves_leftover_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            cases = (
                ("", False, "disabled", False),
                ("false", False, "disabled", False),
                ("true", False, "stopped", False),
                ("true", True, "running", False),
                ("", True, "disabled", True),
            )
            for setting, active, expected, leftover in cases:
                with self.subTest(setting=setting, active=active):
                    env.write_text(f"TELEGRAM_ENABLE=true\nALERTS_ENABLE={setting}\n" if setting else "TELEGRAM_ENABLE=true\n")

                    def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                        if command[:2] == ["docker", "compose"]:
                            return (0, "[]")
                        if command[:3] == ["systemctl", "is-active", "vesselstack-alerts.timer"]:
                            return (0, "active") if active else (3, "inactive")
                        return (3, "inactive")

                    with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output):
                        statuses = {item["id"]: item for item in panel.component_status()}
                    self.assertEqual(statuses["telegram"]["status"], "stopped")
                    self.assertEqual(statuses["alerts"]["status"], expected)
                    self.assertEqual(statuses["alerts"]["still_running"], leftover)
                    self.assertEqual(statuses["alerts"]["label"], "Alerts")

    def test_status_reports_stopped_for_valid_rows_missing_a_service(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {}, [])
            def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                return (0, '[{"Service":"grafana","State":"running"}]') if command[:2] == ["docker", "compose"] else (3, "inactive")
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output):
                statuses = panel.component_status()
            self.assertEqual(statuses[0]["state"], "stopped")
            self.assertEqual(statuses[2]["state"], "running")

    def test_status_reports_unknown_for_invalid_compose_json_shape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {}, [])
            def output(command: list[str], timeout: int = 8) -> tuple[int, str]:
                return (0, "null") if command[:2] == ["docker", "compose"] else (3, "inactive")
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", side_effect=output):
                statuses = panel.component_status()
            self.assertEqual(statuses[0]["state"], "unknown")

    def test_operation_lock_rejects_busy_configuration_and_releases_after_failure(self) -> None:
        self.assertTrue(panel.LIFECYCLE_LOCK.acquire(blocking=False))
        try:
            with self.assertRaises(ValueError):
                panel.update_configuration({})
        finally:
            panel.LIFECYCLE_LOCK.release()

        # Poll only this short-lived local operation through its store.
        local_store = panel.OperationStore()
        local_store.start("test", ["/path/that/does/not/exist"])
        for _ in range(50):
            if local_store.public()["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(local_store.public()["state"], "failed")
        local_store.start("test", ["/usr/bin/true"])
        for _ in range(50):
            if local_store.public()["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(local_store.public()["state"], "succeeded")

    def test_operation_start_failure_releases_admission_lock(self) -> None:
        local_store = panel.OperationStore()
        with mock.patch.object(panel.subprocess, "Popen", side_effect=OSError("spawn failed")):
            local_store.start("test", ["mock-command"])
        for _ in range(50):
            if local_store.public()["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(local_store.public()["state"], "failed")
        self.assertTrue(panel.LIFECYCLE_LOCK.acquire(blocking=False))
        panel.LIFECYCLE_LOCK.release()


class ValidationTests(unittest.TestCase):
    def test_paths_must_be_absolute(self) -> None:
        spec = panel.FIELD_BY_KEY["VESSELSTACK_DATA"]
        with self.assertRaises(ValueError):
            panel.validate_value(spec, "relative/path")

    def test_urls_must_be_http_or_https(self) -> None:
        spec = panel.FIELD_BY_KEY["SIGNALK_URL"]
        with self.assertRaises(ValueError):
            panel.validate_value(spec, "file:///etc/passwd")

    def test_listener_port_and_host_are_bounded(self) -> None:
        with self.assertRaises(ValueError):
            panel.validate_value(panel.FIELD_BY_KEY["CONTROL_PANEL_PORT"], "70000")
        with self.assertRaises(ValueError):
            panel.validate_value(panel.FIELD_BY_KEY["CONTROL_PANEL_HOST"], "public.example")
        self.assertEqual(panel.validate_value(panel.FIELD_BY_KEY["CONTROL_PANEL_HOST"], "127.0.0.1"), "127.0.0.1")
        with self.assertRaises(ValueError):
            panel.validate_value(panel.FIELD_BY_KEY["INFLUXDB_PORT"], "0")
        self.assertEqual(panel.validate_value(panel.FIELD_BY_KEY["INFLUXDB_PORT"], "8086"), "8086")


class InitOnlySecretTests(unittest.TestCase):
    KEYS = ["INFLUXDB_PASSWORD", "INFLUXDB_TOKEN", "GRAFANA_ADMIN_PASSWORD"]

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.vessel, self.chat, self.control = root / "vessel.env", root / "chat.env", root / "control.env"
        panel.write_env(self.vessel, {key: "original" for key in self.KEYS}, [])
        panel.write_env(self.chat, {}, [])
        panel.write_env(self.control, {"CONTROL_PANEL_TOKEN": "t"}, [])
        patcher = mock.patch.multiple(panel, VESSEL_ENV=self.vessel, CHAT_ENV=self.chat, PANEL_ENV=self.control, CONFIG_BACKUP_ROOT=root / "backups")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.directory.cleanup)

    def test_init_only_secrets_are_read_only_with_a_clear_message(self) -> None:
        for key in self.KEYS:
            spec = panel.FIELD_BY_KEY[key]
            self.assertTrue(spec["read_only"])
            self.assertIn("Read-only", spec["description"])
            self.assertIn("first created", spec["description"])
        self.assertFalse(panel.FIELD_BY_KEY["MQTT_PASSWORD"]["read_only"])

    def test_changing_or_clearing_them_is_rejected_and_nothing_is_written(self) -> None:
        for key in self.KEYS:
            for value in ("new-secret", None):
                with self.assertRaisesRegex(ValueError, "read-only"):
                    panel.update_configuration({key: value})
        self.assertEqual({key: panel.parse_env(self.vessel)[key] for key in self.KEYS}, {key: "original" for key in self.KEYS})

    def test_blank_value_is_a_no_op_not_an_error(self) -> None:
        panel.update_configuration({"INFLUXDB_TOKEN": "", "BOAT_NAME": "Renamed"})
        self.assertEqual(panel.parse_env(self.vessel)["INFLUXDB_TOKEN"], "original")
        self.assertEqual(panel.parse_env(self.vessel)["BOAT_NAME"], "Renamed")


class RetentionSettingTests(unittest.TestCase):
    def test_valid_and_invalid_raw_retention(self) -> None:
        spec = panel.FIELD_BY_KEY["INFLUXDB_RAW_RETENTION"]
        for good in ("", "0", "720h", "30d", "8w"):
            self.assertEqual(panel.validate_value(spec, good), good)
        for bad in ("30", "-1d", "30 days", "0d", "1y", "30d;rm", "100000d"):
            with self.assertRaises(ValueError):
                panel.validate_value(spec, bad)

    def test_description_warns_about_deletion(self) -> None:
        self.assertIn("deletes", panel.FIELD_BY_KEY["INFLUXDB_RAW_RETENTION"]["description"])


class HttpApiTests(unittest.TestCase):
    def test_handler_authentication_requires_exact_token(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            control = root / "control.env"
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "test-panel-token"}, [])
            handler = object.__new__(panel.ControlPanelHandler)
            with mock.patch.object(panel, "PANEL_ENV", control), mock.patch.dict(panel.os.environ, {}, clear=True):
                handler.headers = {"X-VesselStack-Token": "wrong"}
                self.assertFalse(handler.authenticated())
                handler.headers = {"X-VesselStack-Token": "test-panel-token"}
                self.assertTrue(handler.authenticated())
                # A non-ASCII header value is a plain mismatch, not a TypeError.
                handler.headers = {"X-VesselStack-Token": "t\u00f6ken"}
                self.assertFalse(handler.authenticated())
                # A pasted CONTROL_PANEL_TOKEN=... line, with or without quotes, is the same token.
                for accepted in ("CONTROL_PANEL_TOKEN=test-panel-token", "  CONTROL_PANEL_TOKEN = test-panel-token \n",
                                 "CONTROL_PANEL_TOKEN='test-panel-token'", "export CONTROL_PANEL_TOKEN=\"test-panel-token\"", " test-panel-token "):
                    handler.headers = {"X-VesselStack-Token": accepted}
                    self.assertTrue(handler.authenticated(), accepted)
                for refused in ("CONTROL_PANEL_TOKEN=", "CONTROL_PANEL_TOKEN=wrong", "CONTROL_PANEL_TOKEN=test-panel-token-x", ""):
                    handler.headers = {"X-VesselStack-Token": refused}
                    self.assertFalse(handler.authenticated(), refused)

    def test_normalize_token_strips_prefix_whitespace_and_quotes(self) -> None:
        self.assertEqual(panel.normalize_token("CONTROL_PANEL_TOKEN=abc"), "abc")
        self.assertEqual(panel.normalize_token("  abc  "), "abc")
        self.assertEqual(panel.normalize_token("CONTROL_PANEL_TOKEN='a b'"), "a b")
        self.assertEqual(panel.normalize_token("abc=def"), "abc=def")


class TokenRotationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.vessel, self.chat, self.control = root / "vessel.env", root / "chat.env", root / "control.env"
        panel.write_env(self.vessel, {"BOAT_NAME": "Test"}, [])
        panel.write_env(self.chat, {"BOAT_CHAT_ACCESS_TOKEN": "old-access-code-long"}, [])
        panel.write_env(self.control, {"CONTROL_PANEL_TOKEN": "panel-token"}, [])
        patch = mock.patch.multiple(panel, VESSEL_ENV=self.vessel, CHAT_ENV=self.chat, PANEL_ENV=self.control, CONFIG_BACKUP_ROOT=root / "backups")
        patch.start()
        self.addCleanup(patch.stop)
        self.store = mock.Mock()
        self.store.revoke_all.return_value = 3
        chat_store = mock.patch.object(panel, "chat_auth_store", return_value=self.store)
        chat_store.start()
        self.addCleanup(chat_store.stop)

    def test_new_access_code_signs_out_all_boat_chat_devices_through_the_helper_store(self) -> None:
        notes: list[str] = []
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "new-access-code-long", "BOAT_NAME": "Renamed"}, notes)
        self.store.revoke_all.assert_called_once_with()
        self.assertEqual(panel.parse_env(self.chat)["BOAT_CHAT_ACCESS_TOKEN"], "new-access-code-long")
        self.assertTrue(any("3 signed-in device" in note for note in notes), notes)

    def test_unchanged_blank_or_unrelated_saves_keep_devices(self) -> None:
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "old-access-code-long"})
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": ""})
        panel.update_configuration({"BOAT_NAME": "Other"})
        self.store.revoke_all.assert_not_called()

    def test_override_file_shadowing_counts_as_the_effective_old_value(self) -> None:
        data = Path(self._tmp.name) / "data"
        (data / "boat-chat").mkdir(parents=True)
        panel.write_env(self.vessel, {"BOAT_NAME": "Test", "VESSELSTACK_DATA": str(data)}, [])
        (data / "boat-chat" / "boat-chat.env").write_text("BOAT_CHAT_ACCESS_TOKEN=page-code\n")
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "old-access-code-long"})  # equals the file value, but not what was in force
        self.store.revoke_all.assert_called_once_with()

    def test_failed_revocation_is_reported_not_hidden(self) -> None:
        self.store.revoke_all.side_effect = panel.vsauth.StoreError("boom")
        notes: list[str] = []
        panel.update_configuration({"BOAT_CHAT_ACCESS_TOKEN": "another-access-code"}, notes)
        self.assertEqual(panel.parse_env(self.chat)["BOAT_CHAT_ACCESS_TOKEN"], "another-access-code")
        self.assertTrue(any("revoke-all chat" in note for note in notes), notes)

    def test_panel_never_writes_the_chat_store_in_process_as_root(self) -> None:
        source = (Path(panel.__file__)).read_text()
        self.assertIn("inherit_owner=True", source[source.index("def chat_auth_store"):source.index("def auth_store")])


class SettingsValidationTests(unittest.TestCase):
    def check(self, key: str, value: str) -> str:
        return panel.validate_value(panel.FIELD_BY_KEY[key], value)

    def test_timezone_must_exist(self) -> None:
        for good in ("Europe/Lisbon", "America/Los_Angeles", "UTC"):
            self.assertEqual(self.check("BOAT_TIMEZONE", good), good)
        for bad in ("Mars/Olympus", "europe/lisbon", "Europe/Lisbn", "../etc/passwd", "Lisbon"):
            with self.assertRaisesRegex(ValueError, "Timezone not recognised"):
                self.check("BOAT_TIMEZONE", bad)

    def test_timezone_is_not_blocked_without_a_timezone_database(self) -> None:
        with mock.patch.object(panel.zoneinfo, "available_timezones", return_value=set()):
            self.assertEqual(self.check("BOAT_TIMEZONE", "Mars/Olympus"), "Mars/Olympus")

    def test_boat_size_ranges(self) -> None:
        for key, good, bad in (
            ("BOAT_LOA_M", ("13.2", "0.5", "500", ""), ("0", "-5", "500.1", "abc", "nan", "inf", "1e3", "1_0", "12 m", "13,2")),
            ("BOAT_BEAM_M", ("4.1", "100", ""), ("0", "-1", "100.5", "1e400", "-0")),
        ):
            for value in good:
                self.assertEqual(self.check(key, value), value)
            for value in bad:
                with self.assertRaises(ValueError, msg=f"{key}={value}"):
                    self.check(key, value)

    def test_can_bitrate_is_a_sensible_whole_number(self) -> None:
        for good in ("250000", "10000", "1000000"):
            self.assertEqual(self.check("SOCKETCAN_BITRATE", good), good)
        for bad in ("0", "9999", "1000001", "250000.5", "-250000", "fast"):
            with self.assertRaises(ValueError):
                self.check("SOCKETCAN_BITRATE", bad)

    def test_errors_are_reported_per_field_and_nothing_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vessel, chat, control = root / "vessel.env", root / "chat.env", root / "control.env"
            panel.write_env(vessel, {"BOAT_NAME": "Old", "BOAT_TIMEZONE": "Mars/Olympus"}, [])
            panel.write_env(chat, {}, [])
            panel.write_env(control, {"CONTROL_PANEL_TOKEN": "t"}, [])
            before = vessel.read_text()
            with mock.patch.multiple(panel, VESSEL_ENV=vessel, CHAT_ENV=chat, PANEL_ENV=control, CONFIG_BACKUP_ROOT=root / "backups"):
                with self.assertRaises(panel.FieldErrors) as caught:
                    panel._update_configuration({"BOAT_NAME": "New", "BOAT_TIMEZONE": "Mars/Phobos", "BOAT_LOA_M": "-5"})
                self.assertEqual(set(caught.exception.fields), {"BOAT_TIMEZONE", "BOAT_LOA_M"})
                self.assertEqual(vessel.read_text(), before)
                # A stale invalid stored value never blocks saving an unrelated setting.
                panel._update_configuration({"BOAT_NAME": "New"})
                self.assertEqual(panel.parse_env(vessel)["BOAT_NAME"], "New")

    def test_every_setting_has_plain_help_and_no_markdown(self) -> None:
        for item in panel.FIELDS:
            self.assertTrue(item["description"], item["key"])
            self.assertNotIn("`", item["description"], item["key"])
            self.assertNotIn("`", item["label"], item["key"])
        names = {section["name"] for section in panel.SECTIONS}
        self.assertEqual({item["section"] for item in panel.FIELDS}, names)


class StatusFieldTests(unittest.TestCase):
    def setUp(self) -> None:
        # These tests drive OperationStore._run with a plain slot and a fake Popen: keep the AL-8 transient-unit
        # wrapper out of the way on hosts that have systemd-run (Linux CI), so the commands are seen unwrapped.
        patcher = mock.patch.object(panel.shutil, "which", side_effect=lambda name, *a, **k: None if name == "systemd-run" else panel_which(name, *a, **k))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_components_use_real_names_and_one_plain_status(self) -> None:
        expected = {"signalk": "Signal K", "ais-catcher": "AIS-catcher", "socketcan": "SocketCAN", "node-exporter": "Node Exporter",
                    "homeassistant": "Home Assistant", "influxdb": "InfluxDB", "mosquitto": "Mosquitto", "boat-chat": "Boat Chat",
                    "telegram": "Telegram chat bot", "prometheus": "Prometheus", "homepage": "Homepage", "displays-bridge": "Displays bridge"}
        for name, label in expected.items():
            self.assertEqual(panel.describe_component(name, "container", True, "running")["label"], label)
        self.assertEqual(panel.describe_component("grafana", "container", True, "running")["status"], "running")
        self.assertEqual(panel.describe_component("grafana", "container", True, "exited")["status"], "stopped")
        self.assertEqual(panel.describe_component("grafana", "container", True, "unknown")["status"], "unknown")
        failed = panel.describe_component("boat-chat", "systemd", True, "failed")
        self.assertEqual((failed["status"], failed["detail"]), ("stopped", "failed"))
        # Turned off in settings but still running: Disabled, never "Active and Available".
        leftover = panel.describe_component("telegram", "systemd", False, "active")
        self.assertEqual((leftover["status"], leftover["still_running"]), ("disabled", True))
        self.assertEqual(panel.describe_component("telegram", "systemd", False, "inactive")["status"], "disabled")
        for name in list(panel.COMPOSE_COMPONENTS) + list(panel.SYSTEMD_COMPONENTS):
            info = panel.describe_component(name, "container", True, "running")
            self.assertTrue(info["label"] and info["label"] == info["label"].strip(), name)
            self.assertNotIn(info["label"], {"Signalk", "Ais Catcher", "Socketcan", "Node Exporter ", "Boat Chat ", "Displays Bridge"}, name)

    def test_component_status_includes_component_examples_for_update_dialog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vessel.env"
            panel.write_env(env, {}, [])
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "command_output", return_value=(0, "[]")):
                statuses = {item["id"]: item for item in panel.component_status()}
        self.assertEqual(statuses["homeassistant"]["example"], "2026.7.0")
        self.assertEqual(statuses["ais-catcher"]["example"], "ghcr.io/jvde-github/ais-catcher:v0.71")
        self.assertNotIn("example", statuses["socketcan"])

    def test_systemd_errors_are_allowlisted_and_raw_diagnostics_are_logged(self) -> None:
        self.assertEqual(panel._systemd_result(4, "unknown"), ("unknown", "This system is not installed."))
        self.assertEqual(panel._systemd_result(3, "Unit vesselstack.service could not be found."), ("unknown", "This system is not installed."))
        self.assertEqual(panel._systemd_result(1, "Command '['systemctl']' timed out after 3 seconds"), ("unknown", panel.COMPONENT_MANAGER_ERROR))
        for state in panel.RUNNING_STATES:
            self.assertEqual(panel._systemd_result(3, state), (state, None))
            self.assertEqual(panel.describe_component("grafana", "systemd", True, state)["state"], state)
        with self.assertLogs(panel.__name__, level="WARNING") as logs:
            state, detail = panel._systemd_result(1, "Failed to connect to bus: permission denied; secret-token")
        self.assertEqual((state, detail), ("unknown", "VesselStack could not check this system. Try again, or restart the boat computer if it keeps happening."))
        self.assertIn("secret-token", logs.output[0])
        self.assertNotIn("secret-token", json.dumps(panel.describe_component("grafana", "systemd", True, "unexpected secret-token")))

    def test_backup_status_reads_newest_checksummed_archive_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory) / "backups"
            backup.mkdir()
            old, new, orphan = backup / "vesselstack-20260101T000000Z.tar.gz", backup / "vesselstack-20260201T000000Z.tar.gz", backup / "vesselstack-20260301T000000Z.tar.gz"
            for archive, when in ((old, 1_700_000_000), (new, 1_750_000_000), (orphan, 1_790_000_000)):
                archive.write_bytes(b"x")
                os.utime(archive, (when, when))
            (backup / (old.name + ".sha256")).write_text("x")
            (backup / (new.name + ".sha256")).write_text("x")
            status = panel.backup_status({"VESSELSTACK_BACKUP": str(backup)})
            self.assertEqual(status["last_backup_at"], 1_750_000_000)
            self.assertEqual(status["mount"], "system_disk")
            self.assertEqual(status["state"], "ok")
            self.assertEqual({path.name for path in backup.iterdir()}, {old.name, new.name, orphan.name, old.name + ".sha256", new.name + ".sha256"})

    def test_backup_status_reports_schedule_and_last_scheduled_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory) / "backups"
            backup.mkdir()
            record = Path(directory) / "backup-last.json"
            settings = {"VESSELSTACK_BACKUP": str(backup), "VESSELSTACK_BACKUP_SCHEDULE": "weekly"}
            with mock.patch.object(panel, "BACKUP_LAST_FILE", record), \
                 mock.patch.object(panel, "command_output", return_value=(0, "Sun 2026-11-15 03:34:12 UTC")) as shown:
                missing = panel.backup_status(settings)
                self.assertEqual((missing["schedule"], missing["last_scheduled"], missing["next_run"]), ("weekly", None, "Sun 2026-11-15 03:34:12 UTC"))
                self.assertEqual(shown.call_args.args[0], ["systemctl", "show", "vesselstack-backup.timer", "-p", "NextElapseUSecRealtime", "--value"])
                record.write_text(json.dumps({"result": "success", "exit_status": 0, "finished_at": "2026-11-08T03:41:09Z", "archive": "vesselstack-20261108T033000Z-1.tar.gz"}))
                present = panel.backup_status(settings)
                self.assertEqual(present["last_scheduled"], {"result": "success", "exit_status": 0, "finished_at": "2026-11-08T03:41:09Z", "archive": "vesselstack-20261108T033000Z-1.tar.gz"})
                record.write_text(json.dumps({"result": "failed", "exit_status": 1, "finished_at": "2026-11-09T03:41:09Z", "archive": "../../etc/passwd"}))
                self.assertEqual(panel.backup_status(settings)["last_scheduled"], {"result": "failed", "exit_status": 1, "finished_at": "2026-11-09T03:41:09Z"})
                record.write_text("not json")
                self.assertIsNone(panel.backup_status(settings)["last_scheduled"])
            with mock.patch.object(panel, "BACKUP_LAST_FILE", record), mock.patch.object(panel, "command_output") as shown:
                off = panel.backup_status({"VESSELSTACK_BACKUP": str(backup)})
                self.assertEqual((off["schedule"], off["next_run"]), ("off", None))
                shown.assert_not_called()

    def test_the_system_root_is_the_real_root_when_the_variable_is_unset_or_empty(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VESSELSTACK_SYSTEM_ROOT", None)
            self.assertEqual(panel.system_root_path(), Path("/"))
            os.environ["VESSELSTACK_SYSTEM_ROOT"] = ""
            self.assertEqual(panel.system_root_path(), Path("/"))
            os.environ["VESSELSTACK_SYSTEM_ROOT"] = "/srv/test-root"
            self.assertEqual(panel.system_root_path(), Path("/srv/test-root"))
        self.assertTrue(panel.BACKUP_LAST_FILE.is_absolute(), "never relative to the working directory")

    def test_backup_status_lists_scheduled_archives(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory) / "backups"
            backup.mkdir()
            scheduled = backup / "vesselstack-scheduled-20261108T033000123456789Z-4242.tar.gz"
            scheduled.write_bytes(b"x")
            (backup / (scheduled.name + ".sha256")).write_text("sum\n")
            status = panel.backup_status({"VESSELSTACK_BACKUP": str(backup)})
            self.assertEqual(status["state"], "ok")
            self.assertEqual(status["last_backup_at"], int(scheduled.stat().st_mtime))

    def test_backup_status_unknown_or_missing_cases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(panel.backup_status({"VESSELSTACK_BACKUP": str(Path(directory) / "none")})["state"], "none")
            empty = Path(directory) / "empty"
            empty.mkdir()
            self.assertIsNone(panel.backup_status({"VESSELSTACK_BACKUP": str(empty)})["last_backup_at"])
        with mock.patch.object(panel.os.path, "ismount", return_value=False):
            unmounted = panel.backup_status({"VESSELSTACK_BACKUP": "/media/backup-drive/vesselstack"})
        self.assertEqual((unmounted["mount"], unmounted["state"], unmounted["last_backup_at"]), ("not_mounted", "unknown", None))
        self.assertIn("not mounted", unmounted["message"])
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(panel.os, "scandir", side_effect=PermissionError("denied")):
                denied = panel.backup_status({"VESSELSTACK_BACKUP": directory})
        self.assertEqual((denied["state"], denied["last_backup_at"]), ("unknown", None))

    def test_operation_summary_names_the_saved_file_or_the_reason(self) -> None:
        ok = panel.summarize_operation({"label": "backup", "state": "succeeded", "output": ["copying", "/var/backups/vesselstack/vesselstack-20260101T000000Z.tar.gz"]})
        self.assertEqual(ok["saved_path"], "/var/backups/vesselstack/vesselstack-20260101T000000Z.tar.gz")
        pruned = panel.summarize_operation({"label": "backup", "state": "succeeded", "output": [
            "Removed old pre-update backup vesselstack-pre-update-20250101T000000Z-1.tar.gz",
            "/var/backups/vesselstack/vesselstack-pre-update-20260101T000000Z-1.tar.gz"]})
        self.assertEqual(pruned["saved_path"], "/var/backups/vesselstack/vesselstack-pre-update-20260101T000000Z-1.tar.gz")
        bad = panel.summarize_operation({"label": "backup", "state": "failed", "output": ["ctl: running backup", "ERROR: backup mount /media/backup is not mounted"]})
        self.assertEqual(bad["reason"], "backup mount /media/backup is not mounted")
        self.assertEqual(panel.with_summary({"state": "running"}), {"state": "running"})

    def test_operations_run_non_interactively(self) -> None:
        seen: dict = {}

        class FakeProcess:
            stdout = iter(["done\n"])

            def wait(self) -> int:
                return 0

        def fake_popen(command, **kwargs):
            seen.update(kwargs["env"])
            return FakeProcess()

        local_store = panel.OperationStore()
        operation = {"label": "backup", "state": "running", "output": panel.deque(maxlen=10), "exit_code": None, "finished_at": None}
        with mock.patch.object(panel.subprocess, "Popen", side_effect=fake_popen), mock.patch.object(panel, "release_lifecycle_slot"):
            local_store._run(operation, ["true"], None)
        self.assertEqual(seen.get("VESSELSTACK_NONINTERACTIVE"), "true")

    def test_operation_summary_carries_the_to_fix_line(self) -> None:
        def failed(*lines: str) -> dict:
            return panel.summarize_operation({"label": "update", "state": "failed", "output": list(lines)})

        update = failed(
            "Refusing to back up: /media/backup is not mounted, so the archive would land on the system disk (SD card). Nothing was changed.",
            "To fix: mount the backup drive at /media/backup and run again, or back up to the system disk this once: sudo env VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update /opt/vesselstack-0.6.1",
        )
        self.assertTrue(update["reason"].startswith("/media/backup is not mounted"))
        self.assertTrue(update["fix"].startswith("mount the backup drive at /media/backup and run again, or back up to the system disk this once: sudo env "))
        backup = failed(
            "Refusing to back up: /media/backup is not mounted, so the archive would land on the system disk (SD card). Nothing was changed.",
            "To fix: mount the backup drive at /media/backup and run again, or pass --allow-unmounted.",
        )
        self.assertEqual(backup["fix"], "mount the backup drive at /media/backup and run again, or pass --allow-unmounted.")
        units = failed(
            "Refusing to continue: BOAT_UNITS=imperial in /etc/vesselstack/vesselstack.env is not supported.",
            "To fix: set it to us_customary or metric, for example: sudo sed -i 's/^BOAT_UNITS=.*/BOAT_UNITS=metric/' /etc/vesselstack/vesselstack.env",
        )
        self.assertEqual(units["reason"], "BOAT_UNITS=imperial in /etc/vesselstack/vesselstack.env is not supported.")
        self.assertTrue(units["fix"].startswith("set it to us_customary or metric, for example: sudo sed -i "))
        home_assistant = failed(
            "Home Assistant is running the requested image but has not answered yet. Check its logs, wait a few minutes, then open Home Assistant before restoring.",
            "To fix: sudo vesselstackctl restore /var/backups/vesselstack-pre-update.tar.gz --yes",
        )
        self.assertEqual(home_assistant["reason"], "Home Assistant is running the requested image but has not answered yet. Check its logs, wait a few minutes, then open Home Assistant before restoring.")
        self.assertEqual(home_assistant["fix"], "sudo vesselstackctl restore /var/backups/vesselstack-pre-update.tar.gz --yes")
        restarted = failed(
            "The updated container stopped, restarted, or could not be verified. Check its logs. Do not downgrade over current data.",
            "To fix: sudo vesselstackctl restore /var/backups/vesselstack-pre-update.tar.gz --yes",
        )
        self.assertEqual(restarted["reason"], "The updated container stopped, restarted, or could not be verified. Check its logs. Do not downgrade over current data.")
        self.assertEqual(restarted["fix"], "sudo vesselstackctl restore /var/backups/vesselstack-pre-update.tar.gz --yes")
        unsafe = failed(
            "  MQTT_PASSWORD: a multi-line value",
            "Refusing to continue: the settings above cannot be written safely to the environment files.",
            "To fix: edit them in /etc/vesselstack/vesselstack.env (values cannot span lines), then run again. Nothing was changed.",
        )
        self.assertEqual(unsafe["reason"], "the settings above cannot be written safely to the environment files.")
        self.assertTrue(unsafe["fix"].startswith("edit them in /etc/vesselstack/vesselstack.env"))
        self.assertNotIn("fix", failed("ERROR: boom"))
        # A To fix line printed before the refusal belongs to something else.
        self.assertNotIn("fix", failed("To fix: earlier", "ERROR: boom"))

    def test_operation_summary_offers_settings_for_native_ais_update_conflict(self) -> None:
        summary = panel.summarize_operation({
            "label": "update", "state": "failed", "output": [
                "AIS-catcher: another copy may already be installed. Check which copy to keep before continuing.",
                "To fix: To keep a native AIS receiver, open Settings → AIS receiver, turn off Enable AIS-catcher, save and retry. From a terminal, set AIS_ENABLE=false in the VesselStack settings file, then retry the same update. VesselStack changes nothing automatically.",
                "Command '['/opt/vesselstack/install.sh', '--start']' returned non-zero exit status 1",
            ],
        })
        self.assertEqual(summary["recovery"]["section"], "AIS receiver")
        self.assertIn("AIS_ENABLE=false", summary["fix"])
        self.assertEqual(summary["reason"], "VesselStack found a conflict for AIS-catcher")

    def test_operation_summary_keeps_warning_only_ais_copy_out_of_recovery_action(self) -> None:
        summary = panel.summarize_operation({
            "label": "update", "state": "failed", "output": [
                "WARNING: AIS-catcher: another copy seems to be installed on a different port. VesselStack keeps using its own; check which one you need.",
                "Command '['/opt/vesselstack/install.sh', '--start']' returned non-zero exit status 1",
            ],
        })
        self.assertNotIn("recovery", summary)
        self.assertEqual(summary["reason"], "Command '['/opt/vesselstack/install.sh', '--start']' returned non-zero exit status 1")

    def test_operation_summary_uses_allowlisted_generic_recovery_metadata(self) -> None:
        cases = {
            "nodered": "inspect",
            "signalk": "inspect",
            "grafana": "inspect",
            "mystery": None,
        }
        for service, action in cases.items():
            label = {"nodered": "Node-RED", "signalk": "Signal K", "grafana": "Grafana", "mystery": "Mystery"}[service]
            summary = panel.summarize_operation({
                "label": "update", "state": "failed", "output": [
                    f"{label} (TCP 3000): Check which service uses this port before continuing.",
                    "ERROR: port conflict",
                ],
            })
            if action:
                self.assertEqual(summary["recovery"]["action"], action)
            else:
                self.assertNotIn("recovery", summary)

    def test_port_plan_cli_output_round_trips_to_generic_update_recovery(self) -> None:
        issue = {"service": "nodered", "label": "Node-RED", "port": 1880, "kind": "duplicate",
                 "key": "NODERED_PORT", "suggested": None}
        output = io.StringIO()
        with mock.patch.object(panel.port_plan.port_probe, "inspect_ports", return_value=[issue]), \
             mock.patch.object(panel.port_plan.env_file, "load", return_value=[]), \
             mock.patch.object(panel.port_plan.sys, "argv", ["port_plan.py", "/tmp", "/tmp/env"]), \
             contextlib.redirect_stderr(output):
            self.assertEqual(panel.port_plan.main(), 1)
        summary = panel.summarize_operation({"label": "update", "state": "failed", "output": output.getvalue().splitlines()})
        self.assertEqual(summary["reason"], "VesselStack found a conflict for Node-RED")
        self.assertEqual(summary["recovery"]["field"], "NODERED_ENABLE")
        self.assertIn("NODERED_ENABLE=false", summary["fix"])

    def test_mixed_port_conflicts_keep_signal_k_inspect_and_do_not_use_ais_advice(self) -> None:
        issues = [
            {"service": "signalk", "label": "Signal K", "port": 3000, "kind": "unknown", "key": "", "suggested": None},
            {"service": "ais-catcher", "label": "AIS-catcher", "port": 8100, "kind": "duplicate", "key": "", "suggested": None},
        ]
        output = io.StringIO()
        with mock.patch.object(panel.port_plan.port_probe, "inspect_ports", return_value=issues), \
             mock.patch.object(panel.port_plan.env_file, "load", return_value=[]), \
             mock.patch.object(panel.port_plan.sys, "argv", ["port_plan.py", "/tmp", "/tmp/env"]), \
             contextlib.redirect_stderr(output):
            self.assertEqual(panel.port_plan.main(), 1)
        summary = panel.summarize_operation({"label": "update", "state": "failed", "output": output.getvalue().splitlines()})
        self.assertEqual(summary["reason"], "VesselStack found a conflict for Signal K")
        self.assertEqual(summary["recovery"]["action"], "inspect")
        self.assertIn("sudo ss -ltnp", summary["fix"])
        self.assertNotIn("AIS receiver", summary["fix"])

    def test_component_update_backup_refusal_summary_preserves_each_reason_ending(self) -> None:
        fix = "mount the backup drive at /media/backup-drive and run again, or change the backup folder in Settings."
        for ending in ("Nothing was changed.", "The running stack and settings were not changed."):
            with self.subTest(ending=ending):
                reason = f"/media/backup-drive is not mounted, so the archive would land on the system disk (SD card). {ending}"
                summary = panel.summarize_operation({
                    "label": "update homeassistant",
                    "state": "failed",
                    "output": [
                        f"Refusing to back up: /media/backup-drive is not mounted, so the archive would land on the system disk (SD card). {ending}",
                        f"To fix: {fix}",
                    ],
                })
                self.assertEqual(summary["reason"], reason)
                self.assertEqual(summary["fix"], fix)

    def test_restart_note_only_when_a_newer_panel_is_installed(self) -> None:
        with mock.patch.object(panel, "installed_version", return_value="0.6.1"), mock.patch.object(panel, "RUNNING_IDENTITY", {"running_version": "0.6.0"}):
            self.assertTrue(panel.restart_needed())
        with mock.patch.object(panel, "installed_version", return_value="0.6.0"), mock.patch.object(panel, "RUNNING_IDENTITY", {"running_version": "0.6.0"}):
            self.assertFalse(panel.restart_needed())

    def test_unfinished_installation_hides_the_restart_note_and_shows_in_status(self) -> None:
        marker = {"version": "0.6.1", "from": "0.6.0", "started": "2026-01-02T03:04:05Z", "backup": ""}
        with mock.patch.object(panel, "installed_version", return_value="0.6.1"), mock.patch.object(panel, "RUNNING_IDENTITY", {"running_version": "0.6.0"}):
            with mock.patch.object(panel, "install_in_progress", return_value=marker):
                self.assertFalse(panel.restart_needed())
            with mock.patch.object(panel, "install_in_progress", return_value=None):
                self.assertTrue(panel.restart_needed())

    # ---- backup preflight and one-shot backup choices

    def _preflight(self, mount, listing=None, env_text="", code=0):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vesselstack.env"
            env.write_text(env_text)
            status = {"path": "/media/backup-drive/backups", "mount": mount}
            output = (listing if isinstance(listing, str) else json.dumps(listing)) if listing is not None else ""
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "backup_status", return_value=status), \
                    mock.patch.object(panel, "command_stdout", return_value=(code, output)) as listed:
                return panel.backup_preflight(), listed

    def test_preflight_mounted_backup_is_the_default_and_lists_nothing(self) -> None:
        result, listed = self._preflight("mounted")
        self.assertTrue(result["default_ok"])
        self.assertEqual((result["drives"], result["refused"], result["mounted_elsewhere"]), ([], [], []))
        self.assertFalse(result["system_disk_once"]["offered"])
        listed.assert_not_called()

    def test_preflight_unmounted_backup_lists_root_side_drives(self) -> None:
        listing = {"fstab_mount": True,
                   "drives": [{"uuid": "AB12-CD34", "label": "BACKUP", "size": "58G", "fstype": "ext4", "device": "/dev/sda1"},
                              {"uuid": "../bad", "label": "X", "size": "1G", "fstype": "ext4", "device": "/dev/sdz1"}],
                   "refused": [{"device": "/dev/sdb1", "label": "CAMERA", "size": "29G", "fstype": "vfat", "reason": "vfat is not supported for backups"}],
                   "mounted_elsewhere": [{"device": "/dev/sde1", "label": "", "size": "16G", "fstype": "ext4", "mountpoint": "/media/pi/USBSTICK"}]}
        result, listed = self._preflight("not_mounted", listing)
        self.assertEqual(listed.call_args.args[0][1:], ["backup-drive", "list", "--json"])
        self.assertFalse(result["default_ok"])
        self.assertTrue(result["fstab_mount"])
        self.assertEqual([d["uuid"] for d in result["drives"]], ["AB12-CD34"])
        self.assertEqual(set(result["drives"][0]), {"uuid", "device", "label", "size", "fstype"})
        self.assertIn("not supported", result["refused"][0]["reason"])
        self.assertEqual(result["mounted_elsewhere"][0]["mountpoint"], "/media/pi/USBSTICK")
        self.assertEqual(result["system_disk_once"], {"offered": True, "reason": "", "target": panel.DEFAULT_BACKUP_DIR})
        self.assertEqual(result["skip"], {"offered": True})
        self.assertEqual(set(result), {"path", "mount", "default_ok", "fstab_mount", "drives", "refused", "mounted_elsewhere", "system_disk_once", "skip"})

    def test_preflight_degrades_to_no_drives_when_listing_fails(self) -> None:
        for kwargs in ({"code": 1, "listing": ""}, {"listing": "not json"}, {"listing": "[1, 2]"}):
            with self.subTest(kwargs=kwargs):
                result, _ = self._preflight("not_mounted", **kwargs)
                self.assertEqual((result["drives"], result["refused"], result["fstab_mount"]), ([], [], False))
                self.assertTrue(result["system_disk_once"]["offered"])

    def test_preflight_lock_turns_off_system_disk_and_skip(self) -> None:
        result, _ = self._preflight("not_mounted", {"drives": []}, env_text="VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false\n")
        self.assertFalse(result["system_disk_once"]["offered"])
        self.assertIn("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false", result["system_disk_once"]["reason"])
        self.assertEqual(result["skip"], {"offered": False})

    def test_command_stdout_drops_stderr(self) -> None:
        with mock.patch.object(panel.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=" {} \n")) as run:
            self.assertEqual(panel.command_stdout(["ctl"]), (0, "{}"))
        self.assertEqual(run.call_args.kwargs["stderr"], panel.subprocess.DEVNULL)

    def _folder_fixture(self, directory):
        reviewed = Path(directory) / "releases"
        release = reviewed / "vesselstack-0.9.0"
        release.mkdir(parents=True)
        (release / "install.sh").write_text("#!/bin/sh\n"); (release / "VERSION").write_text("0.9.0\n")
        return reviewed, release

    def test_update_from_folder_default_argv_is_unchanged_and_choices_append_after_the_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reviewed, release = self._folder_fixture(directory)
            with mock.patch.object(panel, "REVIEWED_RELEASE_ROOT", reviewed), mock.patch.object(panel, "verify_release_path"), mock.patch.object(panel, "verify_release_tree"):
                default = panel.action_command("update", {"source_directory": str(release)})
                self.assertEqual(default, [str(panel.CTL), "update", str(release.resolve())])
                for mode, flag in (("system_disk_once", "--backup-choice=system-disk-once"), ("skip", "--backup-choice=skip")):
                    command = panel.action_command("update", {"source_directory": str(release)}, {"mode": mode})
                    self.assertEqual(command, [str(panel.CTL), "update", str(release.resolve()), flag])
                # Mount choices change nothing in the update command; the mount is a separate step.
                self.assertEqual(panel.action_command("update", {"source_directory": str(release)}, {"mode": "mount_fstab"}), default)
                # A browser-supplied field can never select a choice.
                forged = panel.action_command("update", {"source_directory": str(release), "_backup_choice": {"mode": "skip"}, "backup_choice": {"mode": "skip"}})
                self.assertEqual(forged, default)

    def test_folder_update_mounts_in_a_transient_unit_outside_the_panel_sandbox(self) -> None:
        self.assertEqual(panel.folder_update_steps(None), [])
        self.assertEqual(panel.folder_update_steps({"mode": "skip", "confirm": "install-without-backup"}), [])
        fstab = panel.folder_update_steps({"mode": "mount_fstab"})[0]
        self.assertEqual(fstab[:5], ["systemd-run", "--wait", "--pipe", "--collect", "--quiet"])
        self.assertIn("--property=RuntimeMaxSec=300", fstab)
        self.assertEqual(fstab[-4:], [str(panel.CTL), "backup-drive", "mount", "--fstab"])
        drive = panel.folder_update_steps({"mode": "mount_drive", "uuid": "AB12-CD34"})[0]
        self.assertEqual(drive[-5:], [str(panel.CTL), "backup-drive", "mount", "--uuid", "AB12-CD34"])

    def test_process_environment_lock_applies_to_choice_and_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vesselstack.env"
            env.write_text("")
            skip = {"backup": {"mode": "skip", "confirm": "install-without-backup"}}
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.dict(os.environ, {"VESSELSTACK_BACKUP_ALLOW_UNMOUNTED": "false"}):
                with self.assertRaisesRegex(ValueError, "turned off"):
                    panel.request_backup_choice(skip)
                result, _ = self._preflight("not_mounted", {"drives": []})
                self.assertFalse(result["skip"]["offered"])
                self.assertFalse(result["system_disk_once"]["offered"])

    def test_request_backup_choice_validates_locks_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vesselstack.env"
            env.write_text("")
            skip = {"backup": {"mode": "skip", "confirm": "install-without-backup"}}
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "effective_backup_choice", side_effect=lambda c, _: (c, "")):
                self.assertIsNone(panel.request_backup_choice({}))
                self.assertIsNone(panel.request_backup_choice({"backup": {"mode": "require_mounted"}}))
                self.assertEqual(panel.request_backup_choice(skip)["mode"], "skip")
                with self.assertRaises(ValueError):
                    panel.request_backup_choice({"backup": {"mode": "skip"}})
                with self.assertRaises(ValueError):
                    panel.request_backup_choice({"backup": {"mode": "mount_drive", "uuid": "/dev/sda1"}})
                env.write_text("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false\n")
                with self.assertRaisesRegex(ValueError, "turned off"):
                    panel.request_backup_choice(skip)
                env.write_text("")
                with mock.patch.object(panel, "ctl_supports", return_value=False):
                    with self.assertRaisesRegex(ValueError, "older than this Control Panel"):
                        panel.request_backup_choice({"backup": {"mode": "mount_fstab"}}, folder=True)
                    self.assertEqual(panel.request_backup_choice(skip)["mode"], "skip")  # the release worker checks for itself
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel.os.path, "ismount", return_value=True):
                env.write_text("VESSELSTACK_BACKUP=/media/backup-drive/backups\n")
                self.assertIsNone(panel.request_backup_choice({"backup": {"mode": "mount_fstab"}}))

    def test_operation_store_runs_steps_first_and_stops_on_failure(self) -> None:
        ran: list = []

        class FakeProcess:
            def __init__(self, code):
                self.stdout = iter(["line\n"]); self.code = code
            def wait(self):
                return self.code

        def popen(command, **kwargs):
            ran.append(command)
            return FakeProcess(1 if command[0] == "mount-step" else 0)

        for failing, expected in ((False, [["ok-step"], ["main"]]), (True, [["mount-step"]])):
            ran.clear()
            store = panel.OperationStore()
            operation = {"label": "update", "state": "running", "output": panel.deque(maxlen=10), "exit_code": None, "finished_at": None}
            with mock.patch.object(panel.subprocess, "Popen", side_effect=popen), mock.patch.object(panel, "release_lifecycle_slot"):
                store._run(operation, ["main"], None, [["mount-step"] if failing else ["ok-step"]])
            self.assertEqual(ran, expected)
            self.assertEqual(operation["state"], "failed" if failing else "succeeded")


class DisplaysApiBase(unittest.TestCase):
    """Shared server and subprocess fakes for the Displays API tests (subprocess is mocked)."""

    TOKEN = "panel-token-for-displays-tests"
    CTL = "/usr/local/sbin/vesselstackctl"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        control = Path(self._tmp.name) / "control.env"
        panel.write_env(control, {"CONTROL_PANEL_TOKEN": self.TOKEN}, [])
        patches = [mock.patch.object(panel, "PANEL_ENV", control), mock.patch.object(panel, "CTL", Path(self.CTL)),
                   mock.patch.dict(panel.os.environ, {}, clear=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        quiet = mock.patch.object(panel.ControlPanelHandler, "log_message", lambda *a, **k: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        panel.invalidate_display_caches()
        self.addCleanup(panel.invalidate_display_caches)
        panel.invalidate_status_caches()
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.responses: dict[tuple, subprocess.CompletedProcess] = {}
        run = mock.patch.object(panel.subprocess, "run", side_effect=self.fake_run)
        run.start()
        self.addCleanup(run.stop)
        self.server = panel.ControlPanelServer(("127.0.0.1", 0), panel.ControlPanelHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def fake_run(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        self.assertEqual(kwargs.get("stderr"), subprocess.PIPE, "stderr must never be merged into the JSON")
        self.assertIn("timeout", kwargs)
        answer = self.responses.get(tuple(argv[1:]))
        if isinstance(answer, BaseException):
            raise answer
        return answer or subprocess.CompletedProcess(argv, 1, "", "unexpected call")

    def answer(self, args, payload, code=0, stderr="") -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.responses[tuple(args)] = subprocess.CompletedProcess([], code, text, stderr)

    def get(self, path, token="default"):
        headers = {} if token is None else {"X-VesselStack-Token": self.TOKEN if token == "default" else token}
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_address[1]}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def post(self, path, body=None, token="default", headers=None, raw=None, content_type="application/json"):
        data = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
        all_headers = {"Content-Type": content_type} if content_type else {}
        if token is not None:
            all_headers["X-VesselStack-Token"] = self.TOKEN if token == "default" else token
        all_headers.update(headers or {})
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_address[1]}{path}", data=data, headers=all_headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()


class PortReviewTests(DisplaysApiBase):
    def setUp(self):
        super().setUp()
        root = Path(self._tmp.name)
        os.environ["VESSELSTACK_SYSTEM_ROOT"] = str(root)
        self.vessel = root / "vesselstack.env"
        self.vessel.write_text("AIS_ENABLE=true\nAIS_WEB_PORT=8100\nAIS_TCP_PORT=5011\nMQTT_PASSWORD=private-secret\n")
        self.original = self.vessel.read_bytes()
        paths = mock.patch.multiple(panel, VESSEL_ENV=self.vessel, CHAT_ENV=root / "chat.env",
                                    CONFIG_BACKUP_ROOT=root / "saved")
        paths.start()
        self.addCleanup(paths.stop)
        self.choice = {"key": "AIS_WEB_PORT", "port": 8100, "suggested": 8101}
        self.issue = dict(self.choice, label="AIS-catcher web", service="ais-catcher",
                          kind="busy", host="0.0.0.0", process="private-process")

    def test_authenticated_check_and_explicit_resolution(self):
        with mock.patch.object(panel.port_plan, "check", side_effect=[[self.issue], [self.issue], []]):
            self.assertIn(self.post("/api/ports/check", token=None)[0], (401, 403))
            status, data = self.post("/api/ports/check")
            self.assertEqual(status, 200, data)
            self.assertNotIn("private-", data)
            self.assertEqual(json.loads(data)["conflicts"][0]["suggested"], 8101)
            self.assertEqual(self.vessel.read_bytes(), self.original)
            status, data = self.post("/api/ports/resolve", self.choice)
            self.assertEqual(status, 200, data)
            self.assertNotIn("private-secret", data)
            self.assertEqual(json.loads(data)["conflicts"], [])
            self.assertEqual(panel.parse_env(self.vessel), dict(panel.parse_env_text(self.original.decode()),
                                                               AIS_WEB_PORT="8101"))
            self.assertEqual(next(panel.CONFIG_BACKUP_ROOT.glob("*/vesselstack.env")).read_bytes(), self.original)

    def test_reject_stale_duplicate_and_arbitrary_edits(self):
        for issue in (dict(self.issue, suggested=8102), dict(self.issue, kind="duplicate"),
                      dict(self.issue, kind="unknown")):
            with mock.patch.object(panel.port_plan, "check", return_value=[issue]):
                self.assertEqual(self.post("/api/ports/resolve", self.choice)[0], 400)
        self.assertEqual(self.post("/api/ports/resolve", dict(self.choice, key="AIS_ENABLE"))[0], 400)
        self.assertEqual(self.post("/api/ports/check", {"app": "anything"})[0], 400)
        self.assertEqual(self.vessel.read_bytes(), self.original)
        self.assertFalse(panel.CONFIG_BACKUP_ROOT.exists())


class InstallIncompleteStatusTests(DisplaysApiBase):
    def test_status_carries_the_unfinished_installation_or_null(self) -> None:
        marker = {"version": "0.6.1", "from": "0.6.0", "started": "2026-01-02T03:04:05Z", "backup": "/var/backups/x.tar.gz"}
        with mock.patch.object(panel, "component_status", return_value=[]), mock.patch.object(panel, "backup_status", return_value={}), mock.patch.object(panel, "remote_status", return_value={}):
            for value in (marker, None):
                with mock.patch.object(panel, "install_in_progress", return_value=value):
                    status, body = self.get("/api/status")
                    self.assertEqual(status, 200, body)
                    self.assertEqual(json.loads(body)["install_incomplete"], value)


class FirstRunApiTests(DisplaysApiBase):
    """GET /api/first-run: authenticated, read-only, never carries a secret, never raises into the handler."""

    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self._tmp.name) / "root"
        (self.root / "config").mkdir(parents=True)
        self.env = self.root / "config" / "vesselstack.env"
        self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\nSIGNALK_READ_TOKEN=secret-token-value\n")
        for patch in (mock.patch.object(panel, "ROOT", self.root), mock.patch.object(panel, "VESSEL_ENV", self.env),
                      mock.patch.object(panel.panel_first_run, "run_claim", return_value=(0, "Signal K   claimed: ok\n")),
                      mock.patch.object(panel, "setup_observations", return_value=[{"fresh": True}]),
                      mock.patch.object(panel, "equipment_read_feed", return_value={"0": {"voltage": {"value": 12.6}}}),
                      mock.patch.object(panel, "backup_status", return_value={"last_backup_at": 1760000000, "state": "ok", "message": ""})):
            patch.start()
            self.addCleanup(patch.stop)
        panel.panel_first_run.forget_cache()
        self.addCleanup(panel.panel_first_run.forget_cache)

    def test_home_load_makes_no_home_assistant_request_and_no_second_observation_pass(self) -> None:
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            self.get("/api/first-run")
        panel.setup_observations.assert_not_called()
        self.assertEqual(panel.equipment_read_feed.call_count, 1, "one narrow Signal K request and nothing else")
        self.assertEqual(panel.equipment_read_feed.call_args.args[1], panel.EQUIPMENT_SIGNALK_PATHS["battery"])

    def test_an_empty_battery_answer_asks_only_the_narrow_reading_paths_never_a_position_or_identity(self) -> None:
        asked = []

        def feed(endpoint, path, token, expected, limit, empty_when_missing=False):
            asked.append(path)
            return {}

        with mock.patch.object(panel, "equipment_read_feed", side_effect=feed), mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            data = json.loads(self.get("/api/first-run")[1])
        self_root = "/signalk/v1/api/vessels/self"
        self.assertEqual(asked, [panel.EQUIPMENT_SIGNALK_PATHS["battery"], self_root + "/propulsion", self_root + "/environment/wind/speedApparent",
                                 self_root + "/environment/depth/belowTransducer", self_root + "/navigation/speedThroughWater"])
        self.assertNotIn("reading", {step["id"]: step["state"] for step in data["steps"]})
        self.assertTrue(data["complete"], "no readings yet does not hold the card open")

    def test_no_probed_path_is_a_position_or_identity_path(self) -> None:
        paths = [path for path, _leaf in panel.FIRST_RUN_READING_PATHS] + [panel.EQUIPMENT_SIGNALK_PATHS["battery"]]
        self.assertEqual(len(paths), 5)
        allowed = set(panel.EQUIPMENT_SIGNALK_PATHS.values()) | {
            panel.EQUIPMENT_SIGNALK_SELF + "/" + name.replace(".", "/") for name, _unit in panel.EQUIPMENT_INSTRUMENTS}
        self.assertLessEqual(set(paths), allowed, "only paths the Equipment page already reads")
        for path in paths:
            self.assertTrue(path.startswith(panel.EQUIPMENT_SIGNALK_SELF + "/"), path)
            for forbidden in ("position", "mmsi", "name", "uuid", "url", "registrations", "communication", "design", "sensors", "notifications"):
                self.assertNotIn(forbidden, path.lower(), path)
            self.assertNotEqual(path, panel.EQUIPMENT_SIGNALK_SELF)

    def test_claim_is_not_run_while_the_retired_heimdall_is_still_listed(self) -> None:
        self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\nVESSELSTACK_DISABLED_COMPONENTS=homeassistant,heimdall\n")
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            data = json.loads(self.get("/api/first-run")[1])
        panel.panel_first_run.run_claim.assert_not_called()
        self.assertEqual(next(step["state"] for step in data["steps"] if step["id"] == "accounts"), "unknown")
        panel.panel_first_run.forget_cache()
        self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\nVESSELSTACK_DISABLED_COMPONENTS=homeassistant\n")
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            self.get("/api/first-run")
        panel.panel_first_run.run_claim.assert_called_once()

    def test_a_waiting_request_is_found_under_the_real_root_when_no_test_root_is_set(self) -> None:
        seen = []
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(panel.panel_first_run, "pending_request_exists", side_effect=lambda root: seen.append(root) or False), \
                mock.patch.object(panel, "equipment_read_feed", side_effect=panel.EQUIPMENT_AUTH_ERROR()), \
                mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            os.environ.pop("VESSELSTACK_SYSTEM_ROOT", None)
            self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\n")
            self.get("/api/first-run")
        self.assertEqual(seen, ["/"], "an unset VESSELSTACK_SYSTEM_ROOT is the real root, not the working directory")

    def test_a_waiting_request_shows_up_under_a_configured_system_root(self) -> None:
        pending = Path(self._tmp.name) / "sysroot" / "var/lib/vesselstack/signalk-token"
        pending.mkdir(parents=True)
        (pending / "pending.json").write_text("{}")
        self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\n")
        with mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(Path(self._tmp.name) / "sysroot")}), \
                mock.patch.object(panel, "equipment_read_feed", side_effect=panel.EQUIPMENT_AUTH_ERROR()), \
                mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            data = json.loads(self.get("/api/first-run")[1])
        step = next(item for item in data["steps"] if item["id"] == "signalk")
        self.assertIn("waiting for you to approve", step["detail"])

    def test_requires_authentication(self) -> None:
        self.assertEqual(self.get("/api/first-run", token=None)[0], 401)
        self.assertEqual(self.get("/api/first-run", token="wrong")[0], 401)

    def test_reports_each_step_and_no_secret(self) -> None:
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=False):
            status, body = self.get("/api/first-run")
        self.assertEqual(status, 200, body)
        data = json.loads(body)
        self.assertEqual([step["id"] for step in data["steps"]], ["passphrase", "accounts", "signalk", "backup", "reading"])
        self.assertEqual({step["id"]: step["state"] for step in data["steps"]},
                         {"passphrase": "todo", "accounts": "done", "signalk": "done", "backup": "done", "reading": "done"})
        self.assertFalse(data["complete"])
        for secret in ("secret-token-value", self.TOKEN, "127.0.0.1:3000"):
            self.assertNotIn(secret, body)

    def test_card_is_complete_when_everything_is_done(self) -> None:
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            data = json.loads(self.get("/api/first-run")[1])
        self.assertTrue(data["complete"])
        self.assertEqual(data["remaining"], 0)

    def test_a_failing_check_is_could_not_check_not_an_error(self) -> None:
        with mock.patch.object(panel.auth_store(), "passphrase_set", side_effect=OSError("unreadable")), \
                mock.patch.object(panel.panel_first_run, "run_claim", side_effect=RuntimeError("boom")), \
                mock.patch.object(panel, "backup_status", side_effect=RuntimeError("boom")):
            status, body = self.get("/api/first-run")
        self.assertEqual(status, 200, body)
        states = {step["id"]: step["state"] for step in json.loads(body)["steps"]}
        self.assertEqual((states["passphrase"], states["accounts"], states["backup"]), ("unknown", "unknown", "unknown"))

    def test_signalk_refusal_with_no_saved_token_asks_for_one(self) -> None:
        self.env.write_text("SIGNALK_URL=http://127.0.0.1:3000\n")
        with mock.patch.object(panel, "equipment_read_feed", side_effect=panel.EQUIPMENT_AUTH_ERROR()), \
                mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            data = json.loads(self.get("/api/first-run")[1])
        step = next(item for item in data["steps"] if item["id"] == "signalk")
        self.assertEqual((step["state"], step["action"]["command"]), ("todo", "sudo vesselstackctl signalk-token request"))

    def test_the_route_runs_nothing_that_changes_state(self) -> None:
        with mock.patch.object(panel.auth_store(), "passphrase_set", return_value=True):
            self.get("/api/first-run")
        self.assertEqual(self.calls, [], "no subprocess.run, no lifecycle command")
        panel.panel_first_run.run_claim.assert_called_once()
        self.assertEqual(panel.panel_first_run.run_claim.call_args.args[0], Path(self.CTL))
        self.assertEqual(panel.panel_first_run.CLAIM_COMMAND, ["claim"])


class UpdateStateErrorTests(DisplaysApiBase):
    """An unsafe install folder makes the update state unreadable; the routes answer with JSON, not a dropped connection."""

    def test_status_and_operation_answer_in_plain_json(self) -> None:
        with mock.patch.object(panel, "public_operation", side_effect=ValueError("untrusted state path")):
            for path in ("/api/status", "/api/operation"):
                status, body = self.get(path)
                self.assertEqual(status, 503, path)
                data = json.loads(body)
                self.assertEqual(data["code"], "untrusted_state_path")
                self.assertIn("can be changed by other users", data["error"])
                self.assertNotIn("untrusted state path", data["error"])

    def test_only_value_errors_from_the_update_state_reads_are_caught_by_status_and_operation(self) -> None:
        routes = (("/api/status", ("public_operation", "installed_version", "install_in_progress")), ("/api/operation", ("public_operation",)))
        for path, names in routes:
            for name in names:
                benign = {"public_operation": {}, "installed_version": "0.0.0", "install_in_progress": None}
                benign[name] = RuntimeError("not a state problem")
                patches = [mock.patch.object(panel, key, side_effect=value) if isinstance(value, BaseException) else mock.patch.object(panel, key, return_value=value)
                           for key, value in benign.items()]
                patches += [mock.patch.object(panel, "component_status", return_value=[]), mock.patch.object(panel, "backup_status", return_value={}),
                            mock.patch.object(panel, "remote_status", return_value={}), mock.patch.object(self.server, "handle_error")]
                for patch in patches:
                    patch.start()
                try:
                    try:
                        status, body = self.get(path)
                    except (urllib.error.URLError, http.client.HTTPException, OSError):
                        status, body = None, ""
                finally:
                    for patch in reversed(patches):
                        patch.stop()
                self.assertNotEqual(status, 503, f"{path} {name}")
                self.assertNotIn("update_state_unreadable", body, f"{path} {name}")

    def test_other_unreadable_state_gets_a_generic_message(self) -> None:
        with mock.patch.object(panel, "public_operation", side_effect=ValueError("private state file is invalid")):
            status, body = self.get("/api/operation")
        self.assertEqual((status, json.loads(body)["code"]), (503, "update_state_unreadable"))

    def test_only_the_update_state_reads_are_treated_as_update_state_failures(self) -> None:
        with mock.patch.object(panel, "component_status", side_effect=ValueError("private state file is invalid")), \
                mock.patch.object(self.server, "handle_error"):
            try:
                status, body = self.get("/api/status")
            except (urllib.error.URLError, http.client.HTTPException, OSError):
                status, body = None, ""
        self.assertNotEqual(status, 503, "an unrelated failure is not reported as an unreadable update state")
        self.assertNotIn("update_state_unreadable", body)
        for name in ("installed_version", "install_in_progress"):
            with mock.patch.object(panel, name, side_effect=ValueError("untrusted state path")), \
                    mock.patch.object(panel, "component_status", return_value=[]), mock.patch.object(panel, "backup_status", return_value={}), \
                    mock.patch.object(panel, "remote_status", return_value={}):
                status, body = self.get("/api/status")
            self.assertEqual((status, json.loads(body)["code"]), (503, "untrusted_state_path"), name)

    def test_the_generic_branch_logs_the_exception_type_and_not_its_message(self) -> None:
        with self.assertLogs(panel.__name__, level="WARNING") as logged, \
                mock.patch.object(panel, "public_operation", side_effect=ValueError("/home/someone/private-folder is odd")):
            self.get("/api/operation")
        text = "\n".join(logged.output)
        self.assertIn("ValueError", text)
        self.assertNotIn("private-folder", text)

    def test_a_refused_change_shows_the_same_plain_words_not_the_raw_string(self) -> None:
        self.assertEqual(panel.plain_error(ValueError("untrusted state path")), panel.UPDATE_STATE_UNSAFE["error"])
        self.assertEqual(panel.plain_error(ValueError("Something else")), "Something else")
        with mock.patch.object(panel, "component_command", side_effect=ValueError("untrusted state path")), \
                mock.patch.object(panel, "take_lifecycle_slot", return_value=99), mock.patch.object(panel, "release_lifecycle_slot"):
            status, body = self.post("/api/component", {"component": "grafana", "action": "restart"})
        self.assertEqual(status, 400, body)
        self.assertNotIn("untrusted state path", body)
        self.assertIn("can be changed by other users", body)

    def test_the_message_says_what_to_do_next(self) -> None:
        text = panel.UPDATE_STATE_UNSAFE["error"]
        self.assertIn("Ask whoever set up the boat computer", text)
        self.assertIn("reload this page", text)

    def test_the_trust_check_itself_is_unchanged(self) -> None:
        spec = importlib.util.spec_from_file_location("browser_updates_strict", ROOT / "control-panel/browser_updates.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as directory:
            os.chmod(directory, 0o777)
            with self.assertRaisesRegex(ValueError, "untrusted state path"):
                module._require_trusted_path(Path(directory) / "state.json")


class BackupSettingsHomeTests(DisplaysApiBase):
    """The five backup settings are edited on the Backups tab; Settings leaves them out but they stay saved and validated."""

    KEYS = ("VESSELSTACK_BACKUP", "VESSELSTACK_BACKUP_SCHEDULE", "VESSELSTACK_BACKUP_TIME", "VESSELSTACK_BACKUP_KEEP", "VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK")

    def setUp(self) -> None:
        super().setUp()
        root = Path(self._tmp.name) / "cfg"
        root.mkdir()
        self.vessel, self.chat = root / "vessel.env", root / "chat.env"
        panel.write_env(self.vessel, {"VESSELSTACK_BACKUP": "/media/boat-backups", "VESSELSTACK_BACKUP_SCHEDULE": "weekly",
                                      "VESSELSTACK_BACKUP_TIME": "02:15", "VESSELSTACK_BACKUP_KEEP": "5",
                                      "VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK": "true"}, [])
        panel.write_env(self.chat, {}, [])
        for patch in (mock.patch.object(panel, "VESSEL_ENV", self.vessel), mock.patch.object(panel, "CHAT_ENV", self.chat),
                      mock.patch.object(panel, "CONFIG_BACKUP_ROOT", root / "backups"),
                      mock.patch.object(panel, "take_lifecycle_slot", return_value=99),
                      mock.patch.object(panel, "release_lifecycle_slot")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_settings_marks_the_five_fields_for_the_backups_tab_and_keeps_their_values(self) -> None:
        config = panel.public_configuration()
        marked = {item["key"] for item in config["fields"] if item.get("on_tab") == "backups"}
        self.assertEqual(marked, set(self.KEYS))
        self.assertEqual([config["values"][key] for key in self.KEYS], ["/media/boat-backups", "weekly", "02:15", "5", "true"])
        self.assertTrue(all(key in panel.FIELD_BY_KEY for key in self.KEYS))

    def test_backups_tab_save_still_persists_and_validates(self) -> None:
        status, body = self.post("/api/config", {"settings": {"VESSELSTACK_BACKUP_SCHEDULE": "daily", "VESSELSTACK_BACKUP_TIME": "04:00",
                                                              "VESSELSTACK_BACKUP_KEEP": "7", "VESSELSTACK_BACKUP": "/media/other-drive/backups",
                                                              "VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK": "false"}})
        self.assertEqual(status, 200, body)
        stored = panel.parse_env(self.vessel)
        self.assertEqual([stored[key] for key in self.KEYS], ["/media/other-drive/backups", "daily", "04:00", "7", "false"])
        status, body = self.post("/api/config", {"settings": {"VESSELSTACK_BACKUP_KEEP": "9000"}})
        self.assertEqual(status, 400, body)
        self.assertEqual(panel.parse_env(self.vessel)["VESSELSTACK_BACKUP_KEEP"], "7")

    def test_an_unsecured_connection_cannot_lower_the_number_of_backups_kept(self) -> None:
        def save(value):
            with mock.patch.object(panel.ControlPanelHandler, "backup_secure", return_value=False):
                return self.post("/api/config", {"settings": {"VESSELSTACK_BACKUP_KEEP": value,
                                                              "VESSELSTACK_BACKUP_SCHEDULE": "daily"}})[0]

        def stored():
            return panel.parse_env(self.vessel)["VESSELSTACK_BACKUP_KEEP"]

        self.assertEqual(save(""), 400)
        for lower in ("4", 1, " 1"):
            self.assertEqual(save(lower), 403, lower)
        self.assertEqual(stored(), "5")
        self.assertEqual(save("9000"), 400)
        self.assertEqual(save("5"), 200)  # the Backups tab always posts the number with the plan
        self.assertEqual(save("7"), 200)
        self.assertEqual(stored(), "7")
        for broken, value in (("08", "8"), ("400", "365")):
            panel.write_env(self.vessel, {"VESSELSTACK_BACKUP_KEEP": broken}, [])
            self.assertEqual(save(value), 403, broken)
            self.assertEqual(stored(), broken)
        for unset in ("", "VESSELSTACK_BACKUP_KEEP=''\n"):  # a missing or blank number means 2
            self.vessel.write_text(unset)
            self.assertEqual(save("1"), 403, unset)
            self.assertEqual(save("2"), 200, unset)
            self.vessel.write_text(unset)
            self.assertEqual(save("3"), 200, unset)
        status, body = self.post("/api/config", {"settings": {"VESSELSTACK_BACKUP_KEEP": "1"}})
        self.assertEqual(status, 200, body)

    def test_a_settings_save_without_those_fields_leaves_them_alone(self) -> None:
        status, body = self.post("/api/config", {"settings": {"BOAT_NAME": "Example Boat"}})
        self.assertEqual(status, 200, body)
        stored = panel.parse_env(self.vessel)
        self.assertEqual([stored[key] for key in self.KEYS], ["/media/boat-backups", "weekly", "02:15", "5", "true"])


class DisplaysApiTests(DisplaysApiBase):
    """GET /api/displays*: fixed argv, auth, cache, error mapping and no secrets (subprocess is mocked)."""

    def test_every_endpoint_needs_the_token(self) -> None:
        for path in ("/api/displays", "/api/displays?id=helm", "/api/displays/themes", "/api/displays/catalog",
                     "/api/displays/catalog?live=1", "/api/displays/serial-ports", "/api/displays/history"):
            self.assertEqual(self.get(path, None)[0], 401, path)
            self.assertEqual(self.get(path, "wrong")[0], 401, path)
        self.assertEqual(self.calls, [], "nothing runs before authentication")

    def test_display_id_regex_matches_the_cli(self) -> None:
        import schema
        self.assertEqual(panel.DISPLAY_ID_RE.pattern, schema.DISPLAY_ID.pattern)

    def test_themes_and_serial_ports_argv(self) -> None:
        self.answer(["display", "themes", "--json"], {"schema": 1, "themes": {"classic": {}}})
        self.answer(["display", "serial-ports", "--json"], {"schema": 1, "ports": []})
        self.assertEqual(self.get("/api/displays/themes")[0], 200)
        self.assertEqual(self.get("/api/displays/serial-ports")[0], 200)
        self.assertEqual(self.calls, [[self.CTL, "display", "themes", "--json"], [self.CTL, "display", "serial-ports", "--json"]])

    def test_displays_lists_then_shows_each_display_with_fixed_argv(self) -> None:
        self.answer(["display", "list", "--json"], {"schema": 1, "displays": [{"id": "helm", "name": "Helm", "board": "b", "pages": 1}, {"id": "aux", "name": "Aux", "board": "b", "pages": 1}]})
        self.answer(["display", "show", "helm", "--json"], {"schema": 1, "display": {"id": "helm"}})
        self.answer(["display", "show", "aux", "--json"], {"ok": False, "code": 2, "errors": ["boom in aux"]}, code=2)
        status, body = self.get("/api/displays")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["displays"][0], {"schema": 1, "display": {"id": "helm"}})
        self.assertEqual(data["displays"][1], {"id": "aux", "name": "Aux", "board": "b", "error": "boom in aux"}, "one failing display does not fail the rest")
        self.assertEqual(sorted(self.calls), sorted([[self.CTL, "display", "list", "--json"], [self.CTL, "display", "show", "helm", "--json"], [self.CTL, "display", "show", "aux", "--json"]]))

    def test_single_display_and_invalid_ids(self) -> None:
        self.answer(["display", "list", "--json"], {"schema": 1, "displays": [{"id": "helm", "name": "Helm", "board": "b", "pages": 1}]})
        self.answer(["display", "show", "helm", "--json"], {"schema": 1, "display": {"id": "helm"}})
        self.assertEqual(len(json.loads(self.get("/api/displays?id=helm")[1])["displays"]), 1)
        self.assertEqual(self.get("/api/displays?id=other")[0], 404)
        self.calls.clear()
        for bad in ("Helm", "-x", "a b", "a;rm", "../x", "x" * 40, "a%00b"):
            self.assertEqual(self.get("/api/displays?id=" + urllib.request.quote(bad))[0], 400, bad)
        self.assertEqual(self.calls, [], "an invalid id never reaches a command line")
        for bad in ("Helm", "--live", "a b", None, 5):
            with self.assertRaises(ValueError):
                panel.valid_display_id(bad)
        self.assertEqual(panel.valid_display_id("helm-2"), "helm-2")

    def test_listed_ids_are_validated_too(self) -> None:
        self.answer(["display", "list", "--json"], {"schema": 1, "displays": [{"id": "--evil", "name": "x", "board": "b"}, {"id": "ok", "name": "Ok", "board": "b"}]})
        self.answer(["display", "show", "ok", "--json"], {"schema": 1, "display": {"id": "ok"}})
        self.assertEqual(self.get("/api/displays")[0], 200)
        self.assertNotIn([self.CTL, "display", "show", "--evil", "--json"], self.calls)

    def test_catalog_argv_live_flag_and_validation(self) -> None:
        self.answer(["display", "catalog", "--json"], {"schema": 1, "rows": [], "live": {"requested": False}})
        self.answer(["display", "catalog", "--live", "--json"], {"schema": 1, "rows": [], "live": {"requested": True}})
        self.assertEqual(self.get("/api/displays/catalog")[0], 200)
        self.assertEqual(self.get("/api/displays/catalog?live=0")[0], 200)
        self.assertEqual(self.get("/api/displays/catalog?live=1")[0], 200)
        self.assertEqual(self.calls, [[self.CTL, "display", "catalog", "--json"], [self.CTL, "display", "catalog", "--live", "--json"]])
        self.calls.clear()
        for bad in ("yes", "true", "1;x", "--json", "2"):
            self.assertEqual(self.get("/api/displays/catalog?live=" + urllib.request.quote(bad))[0], 400, bad)
        self.assertEqual(self.calls, [])

    def test_catalog_cache_keyed_by_live_expires_and_skips_errors(self) -> None:
        self.answer(["display", "catalog", "--json"], {"schema": 1, "rows": []})
        self.answer(["display", "catalog", "--live", "--json"], {"schema": 1, "rows": []})
        clock = [1000.0]
        with mock.patch.object(panel.time, "monotonic", side_effect=lambda: clock[0]):
            self.get("/api/displays/catalog"); self.get("/api/displays/catalog")
            self.assertEqual(len(self.calls), 1, "second call within 30 s is served from memory")
            self.get("/api/displays/catalog?live=1")
            self.assertEqual(len(self.calls), 2, "the live flag is part of the cache key")
            clock[0] += 29
            self.get("/api/displays/catalog"); self.assertEqual(len(self.calls), 2)
            clock[0] += 2
            self.get("/api/displays/catalog"); self.assertEqual(len(self.calls), 3, "expires after 30 s")
            panel.invalidate_display_caches()
            self.get("/api/displays/catalog"); self.assertEqual(len(self.calls), 4, "invalidate_display_caches forgets it")
            # A failure is not cached.
            panel.invalidate_display_caches(); self.calls.clear()
            self.answer(["display", "catalog", "--json"], {"ok": False, "code": 1, "errors": ["x"]}, code=1)
            self.assertEqual(self.get("/api/displays/catalog")[0], 502)
            self.answer(["display", "catalog", "--json"], {"schema": 1, "rows": []})
            self.assertEqual(self.get("/api/displays/catalog")[0], 200)
            self.assertEqual(len(self.calls), 2)

    def test_catalog_uses_a_short_timeout(self) -> None:
        self.answer(["display", "catalog", "--live", "--json"], {"schema": 1, "rows": []})
        seen = {}
        original = self.fake_run
        def spy(argv, **kwargs):
            seen.update(kwargs)
            return original(argv, **kwargs)
        with mock.patch.object(panel.subprocess, "run", side_effect=spy):
            self.get("/api/displays/catalog?live=1")
        self.assertEqual(seen["timeout"], 12)

    def test_cli_failures_become_structured_errors_without_leaking(self) -> None:
        trace = "Traceback (most recent call last):\n  File \"/opt/vesselstack/displays/x.py\", line 1\nSECRET-IN-STDERR"
        cases = [
            (subprocess.CompletedProcess([], 2, json.dumps({"ok": False, "code": 2, "errors": ["displays.json is invalid"]}), trace), 400, "displays.json is invalid"),
            (subprocess.CompletedProcess([], 3, json.dumps({"ok": False, "code": 3, "errors": ["changed"]}), trace), 409, "changed"),
            (subprocess.CompletedProcess([], 1, json.dumps({"ok": False, "code": 1, "errors": ["cannot read"]}), trace), 502, "cannot read"),
            (subprocess.CompletedProcess([], 1, "", trace), 502, "The display tool failed"),
            (subprocess.CompletedProcess([], 0, "not json", ""), 502, "could not read"),
            (subprocess.CompletedProcess([], 0, "[1, 2]", ""), 502, "could not read"),
            (subprocess.TimeoutExpired(["x"], 12), 504, "too long"),
            (FileNotFoundError("/usr/local/sbin/vesselstackctl"), 502, "not available"),
        ]
        for answer, status, text in cases:
            self.responses[("display", "serial-ports", "--json")] = answer
            code, body = self.get("/api/displays/serial-ports")
            self.assertEqual(code, status, body)
            data = json.loads(body)
            self.assertIn(text, data["error"])
            self.assertNotIn("Traceback", body); self.assertNotIn("SECRET-IN-STDERR", body); self.assertNotIn("/usr/local/sbin", body)

    def test_responses_from_real_cli_output_carry_no_secret(self) -> None:
        import test_displays_cli as cli
        from contextlib import redirect_stdout
        import editor
        case = type("Fixture", (cli.EditorTests,), {"runTest": lambda self: None})()
        case.setUp()
        self.addCleanup(case.doCleanups)
        ctx = case.ctx()
        ctx.env["DISPLAYS_SIGNALK_TOKEN"] = cli.SK_TOKEN
        case.write_config(case.cfg()["instruments"], case.cfg()["displays"])
        secrets = [cli.ADMIN_PASSWORD, cli.WIFI_PASSWORD, cli.SK_TOKEN, "boat-net-ssid", case.sec()["displays"]["helm"]["mqtt_password"], case.sec()["bridge"]["mqtt_password"], self.TOKEN]
        self.answer(["display", "list", "--json"], editor.list_displays(ctx))
        self.answer(["display", "show", "helm", "--json"], editor.show(ctx, "helm"))
        self.answer(["display", "catalog", "--json"], editor.catalog(ctx))
        self.answer(["display", "serial-ports", "--json"], editor.serial_ports(ctx))
        for path in ("/api/displays", "/api/displays/catalog", "/api/displays/serial-ports"):
            status, body = self.get(path)
            self.assertEqual(status, 200, body)
            for value in secrets:
                self.assertNotIn(value, body, path)
        self.assertEqual(json.loads(self.get("/api/displays")[1])["displays"][0]["display"]["id"], "helm")



REV = "a" * 64


class DisplaysLifecycleTests(unittest.TestCase):
    def test_save_and_restore_pass_the_shared_lock_to_the_cli(self) -> None:
        # Use the same lock entry point as vesselstackctl, with a stub only
        # for the command that would write to the display configuration.
        command = [
            sys.executable, "-I", str(ROOT / "common/lifecycle_lock.py"), "run",
            "--root", str(panel.ROOT), "--system-root", os.environ["VESSELSTACK_SYSTEM_ROOT"], "--",  # whichever test module imported last set it
            sys.executable, "-c", 'print(\'{"ok": true}\')',
        ]
        with mock.patch.object(panel, "display_argv", return_value=command):
            self.assertEqual(panel.display_save({"id": "helm", "revision": REV, "pages": []}), {"ok": True})
            self.assertEqual(panel.display_restore({"stamp": "20260101T120000Z", "revision": REV}), {"ok": True})


class DisplaysWriteApiTests(DisplaysApiBase):
    """POST /api/displays/{save,restore,deploy,rollback} and GET history: auth, origin, validation, exact argv."""

    def setUp(self) -> None:
        super().setUp()
        self.slot_calls: list[str] = []
        self.busy = False

        def take():
            if self.busy:
                raise ValueError("Another operation is already running")
            self.slot_calls.append("take")
            return 99

        def release(fd):
            self.slot_calls.append("release")
        for patch in (mock.patch.object(panel, "take_lifecycle_slot", side_effect=take),
                      mock.patch.object(panel, "release_lifecycle_slot", side_effect=release)):
            patch.start()
            self.addCleanup(patch.stop)
        self.operations = mock.Mock()
        self.operations.start.return_value = {"state": "running", "id": 7}
        patch = mock.patch.object(panel, "OPERATIONS", self.operations)
        patch.start()
        self.addCleanup(patch.stop)

    SAVE = {"id": "helm", "revision": REV, "pages": [{"title": "Nav", "layout": "grid-2x2", "items": ["sog"]}], "theme": "ocean"}
    ENDPOINTS = {"/api/displays/save": SAVE, "/api/displays/restore": {"stamp": "20260101T120000Z", "revision": REV},
                 "/api/displays/deploy": {"id": "helm", "method": "ota", "target": "192.0.2.50"},
                 "/api/displays/rollback": {"id": "helm", "method": "ota", "target": "192.0.2.50"}}

    def test_history_is_a_fixed_get(self) -> None:
        self.answer(["display", "history", "--json"], {"schema": 1, "backups": []})
        self.assertEqual(self.get("/api/displays/history")[0], 200)
        self.assertEqual(self.calls, [[self.CTL, "display", "history", "--json"]])

    def test_every_post_needs_the_token_and_a_matching_origin(self) -> None:
        for path, body in self.ENDPOINTS.items():
            self.assertEqual(self.post(path, body, token=None)[0], 401, path)
            self.assertEqual(self.post(path, body, token="wrong")[0], 401, path)
            self.assertEqual(self.post(path, body, headers={"Origin": "http://evil.example"})[0], 403, path)
            self.assertEqual(self.post(path, body, headers={"Origin": "http://127.0.0.1:1"})[0], 403, path)
        self.assertEqual(self.calls, [])
        self.operations.start.assert_not_called()

    def test_content_type_size_and_shape(self) -> None:
        for path in self.ENDPOINTS:
            self.assertEqual(self.post(path, raw=b"{}", content_type="text/plain")[0], 400, path)
            self.assertEqual(self.post(path, raw=b"{}", content_type=None)[0], 400, path)
            self.assertEqual(self.post(path, raw=b"[1]")[0], 400, path)
            self.assertEqual(self.post(path, raw=b"not json")[0], 400, path)
            import http.client
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
            connection.putrequest("POST", path)  # declare a body over 1 MiB; the server refuses before reading it
            for name, value in (("Content-Type", "application/json"), ("X-VesselStack-Token", self.TOKEN), ("Content-Length", str(1024 * 1024 + 1))):
                connection.putheader(name, value)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 400, path)
            connection.close()
        self.assertEqual(self.post("/api/displays/unknown", {})[0], 404)
        self.assertEqual(self.calls, [])

    def test_save_runs_set_pages_with_the_body_on_stdin_only(self) -> None:
        reply = {"ok": True, "changed": True, "revision": "b" * 64, "rebuild_needed": ["helm"]}
        self.answer(["display", "set-pages", "helm", "--if-revision", REV, "--stdin"], reply)
        status, body = self.post("/api/displays/save", {**self.SAVE, "new_instruments": {"x": {"path": "a.b"}}})
        self.assertEqual((status, json.loads(body)), (200, reply))
        self.assertEqual(self.calls, [[self.CTL, "display", "set-pages", "helm", "--if-revision", REV, "--stdin"]])
        sent = json.loads(self.kwargs[0]["input"])
        self.assertEqual(set(sent), {"pages", "theme", "new_instruments"}, "id and revision are not part of the request body")
        self.assertEqual(sent["pages"], self.SAVE["pages"])
        self.assertEqual(self.kwargs[0]["timeout"], 40)
        self.assertNotIn("sog", " ".join(self.calls[0]), "page content never reaches the argument list")
        self.assertEqual(self.slot_calls, ["take", "release"], "the global operation slot is held while saving")

    def test_save_rejects_bad_input_before_running_anything(self) -> None:
        bad = [{**self.SAVE, "id": "--evil"}, {**self.SAVE, "id": "A"}, {**self.SAVE, "id": 7}, {k: v for k, v in self.SAVE.items() if k != "id"},
               {**self.SAVE, "revision": "abc"}, {k: v for k, v in self.SAVE.items() if k != "revision"}, {**self.SAVE, "revision": REV + "0"},
               {**self.SAVE, "pages": "x"}, {k: v for k, v in self.SAVE.items() if k != "pages"}, {**self.SAVE, "argv": ["--force"]}]
        for body in bad:
            self.assertEqual(self.post("/api/displays/save", body)[0], 400, body)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.slot_calls, [])

    def test_save_is_409_while_an_operation_runs(self) -> None:
        self.busy = True
        status, body = self.post("/api/displays/save", self.SAVE)
        self.assertEqual(status, 409)
        self.assertIn("running", json.loads(body)["error"])
        self.assertEqual(self.calls, [])

    def test_save_error_mapping_and_cache_invalidation(self) -> None:
        args = ["display", "set-pages", "helm", "--if-revision", REV, "--stdin"]
        self.answer(["display", "catalog", "--json"], {"schema": 1, "rows": []})
        self.get("/api/displays/catalog")
        self.get("/api/displays/catalog")
        self.assertEqual(len(self.calls), 1)
        cases = [(2, 400, ["page 1: too many items", "second problem"]), (3, 409, ["the configuration changed since it was read"]),
                 (4, 409, ["a build or flash for helm is running"]), (1, 502, ["cannot read"])]
        for code, status, errors in cases:
            self.answer(args, {"ok": False, "code": code, "errors": errors}, code=code)
            got, body = self.post("/api/displays/save", self.SAVE)
            self.assertEqual(got, status, code)
            data = json.loads(body)
            self.assertEqual(data["errors"], errors)
            self.assertEqual(data["error"], errors[0])
        self.assertEqual(self.slot_calls, ["take", "release"] * 4, "the slot is released after a failure too")
        self.calls.clear()
        self.get("/api/displays/catalog")
        self.assertEqual(len(self.calls), 1, "a save forgets the cached catalog")

    def test_restore_argv_and_validation(self) -> None:
        self.answer(["display", "restore-config", "20260101T120000Z", "--if-revision", REV], {"ok": True, "revision": "c" * 64})
        status, body = self.post("/api/displays/restore", {"stamp": "20260101T120000Z", "revision": REV})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.calls, [[self.CTL, "display", "restore-config", "20260101T120000Z", "--if-revision", REV]])
        self.calls.clear()
        self.answer(["display", "catalog", "--json"], {"schema": 1, "rows": []})
        self.get("/api/displays/catalog")
        self.get("/api/displays/catalog")
        self.assertEqual(len(self.calls), 1)
        self.post("/api/displays/restore", {"stamp": "20260101T120000Z", "revision": REV})
        self.calls.clear()
        self.get("/api/displays/catalog")
        self.assertEqual(len(self.calls), 1, "a restore forgets the cached catalog")
        self.calls.clear()
        for body in ({"stamp": "--help", "revision": REV}, {"stamp": "20260101T120000Z"}, {"stamp": "../x", "revision": REV},
                     {"stamp": "20260101T120000Z", "revision": "nope"}, {"stamp": 5, "revision": REV}):
            self.assertEqual(self.post("/api/displays/restore", body)[0], 400, body)
        self.assertEqual(self.calls, [])
        self.busy = True
        self.assertEqual(self.post("/api/displays/restore", {"stamp": "20260101T120000Z", "revision": REV})[0], 409)

    def test_deploy_ota_and_serial_argv(self) -> None:
        status, body = self.post("/api/displays/deploy", {"id": "helm", "method": "ota", "target": "192.0.2.50", "confirm_new_target": True})
        self.assertEqual((status, json.loads(body)["state"]), (202, "running"))
        self.operations.start.assert_called_with("display deploy helm", [self.CTL, "display", "deploy", "helm", "--ota", "192.0.2.50", "--progress"])
        self.assertEqual(self.calls, [], "no serial-ports lookup for Wi-Fi")
        self.answer(["display", "serial-ports", "--json"], {"schema": 1, "ports": [{"path": "/dev/serial/by-id/usb-X-if00", "device": "/dev/ttyACM0"}]})
        for target in ("/dev/serial/by-id/usb-X-if00", "/dev/ttyACM0"):
            self.assertEqual(self.post("/api/displays/deploy", {"id": "helm", "method": "serial", "target": target})[0], 202, target)
            self.operations.start.assert_called_with("display deploy helm", [self.CTL, "display", "deploy", "helm", "--serial", target, "--progress"])

    def test_deploy_target_validation(self) -> None:
        self.answer(["display", "serial-ports", "--json"], {"schema": 1, "ports": [{"path": "/dev/serial/by-id/usb-X-if00", "device": "/dev/ttyACM0"}]})
        for target in ("-x", "--force", "a b", " 192.0.2.50", "192.0.2.50 ", "http://192.0.2.50", "192.0.2.50:80", "a/b", "../x", "..", "x..y", "a_b",
                       "fe80::1%eth0", "", None, 5, ["a"], "bootsel", "MQTT", "OTA", "Serial", "fe80::1%a\nb", "fe80::1%$(id)", "COM3", "a" * 300, "host\nname", "-host.local", "12345"):
            self.assertEqual(self.post("/api/displays/deploy", {"id": "helm", "method": "ota", "target": target, "confirm_new_target": True})[0], 400, repr(target))
        for target in ("/dev/ttyUSB0", "/dev/serial/by-id/../../sda", "/dev/serial/by-id/usb-X-if00/", "-x", "", None, "/dev/ttyACM0 --force"):
            self.assertEqual(self.post("/api/displays/deploy", {"id": "helm", "method": "serial", "target": target})[0], 400, repr(target))
        for body in ({"id": "--evil", "method": "ota", "target": "192.0.2.50", "confirm_new_target": True}, {"id": "helm", "method": "telnet", "target": "x"},
                     {"id": "helm", "target": "192.0.2.50"}, {"method": "ota", "target": "192.0.2.50", "confirm_new_target": True}):
            self.assertEqual(self.post("/api/displays/deploy", body)[0], 400, body)
        self.operations.start.assert_not_called()
        for target in ("192.0.2.50", "2001:db8::1", "helm.local", "boat-helm", "helm.boat.example."):
            self.assertEqual(self.post("/api/displays/deploy", {"id": "helm", "method": "ota", "target": target, "confirm_new_target": True})[0], 202, target)

    def test_host_rules_match_the_command_line_tool(self) -> None:
        import firmware
        import render
        for text in ("192.0.2.50", "helm.local", "-x", "a b", "http://x", "..", "x..y", "bootsel", "ota", "SERIAL", "fe80::1%eth0", "COM3", "12345", "a_b", "2001:db8::1",
                     "", "a" * 300, "host-", "-host", "ok-host.example.com", "1.2.3.4.5", "[::1]", "a.b.9"):
            try:
                firmware.validate_host(text)
                cli = True
            except render.RenderError:
                cli = False
            try:
                panel.valid_ota_host(text)
                web = True
            except ValueError:
                web = False
            self.assertLessEqual(web, cli, f"the panel must never accept what the tool refuses: {text!r}")
            if cli:
                self.assertTrue(web, text)

    def test_deploy_is_409_while_an_operation_runs(self) -> None:
        self.operations.start.side_effect = ValueError("Another operation is already running")
        status, body = self.post("/api/displays/deploy", {"id": "helm", "method": "ota", "target": "192.0.2.50", "confirm_new_target": True})
        self.assertEqual(status, 409)
        self.assertIn("running", json.loads(body)["error"])

    def test_rollback_runs_flash_previous_without_force(self) -> None:
        status, _ = self.post("/api/displays/rollback", {"id": "helm", "method": "ota", "target": "helm.local", "confirm_new_target": True})
        self.assertEqual(status, 202)
        label, argv = self.operations.start.call_args[0]
        self.assertEqual(label, "display rollback helm")
        self.assertEqual(argv, [self.CTL, "display", "flash", "helm", "--previous", "--ota", "helm.local", "--progress"])
        self.assertNotIn("--force", argv)
        self.assertEqual(self.post("/api/displays/rollback", {"id": "helm", "method": "ota", "target": "-x", "confirm_new_target": True})[0], 400)

    def test_ota_target_needs_confirmation_unless_it_is_the_last_successful_one(self) -> None:
        show = ["display", "show", "helm", "--json"]
        for route in ("deploy", "rollback"):
            path = f"/api/displays/{route}"
            self.operations.start.reset_mock()
            self.answer(show, {"readiness": {"last_flash": {"ota_target": "192.0.2.50"}}})
            self.assertEqual(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.50"})[0], 202, route)
            self.assertEqual(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.77"})[0], 400, route)
            self.assertIn("confirm", json.loads(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.77"})[1])["error"])
            self.assertEqual(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.77", "confirm_new_target": "yes"})[0], 400)
            self.assertEqual(self.operations.start.call_count, 1, "only the matching target started")
            self.assertEqual(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.77", "confirm_new_target": True})[0], 202, route)
            self.answer(show, {"readiness": {"last_flash": None}})  # nothing recorded: every Wi-Fi target is new
            self.assertEqual(self.post(path, {"id": "helm", "method": "ota", "target": "192.0.2.50"})[0], 400, route)

    def test_rollback_is_409_while_an_operation_runs(self) -> None:
        self.operations.start.side_effect = ValueError("Another operation is already running")
        status, body = self.post("/api/displays/rollback", {"id": "helm", "method": "ota", "target": "192.0.2.50", "confirm_new_target": True})
        self.assertEqual(status, 409)
        self.assertIn("running", json.loads(body)["error"])

    def test_operation_output_cannot_leak_the_command_arguments(self) -> None:
        store = panel.OperationStore()
        with mock.patch.object(panel, "take_lifecycle_slot", return_value=1), mock.patch.object(panel, "release_lifecycle_slot"), \
                mock.patch.object(panel.threading, "Thread"):
            started = store.start("display deploy helm", [self.CTL, "display", "deploy", "helm", "--ota", "192.0.2.50"])
        self.assertEqual(started["command"], [self.CTL, "[arguments hidden]"])

    def test_deploy_failure_summary_extracts_the_remedy(self) -> None:
        operation = {"state": "failed", "label": "display deploy helm", "output": [
            "STAGE: render", "STAGE: upload", "ERROR Timed out", "error: the upload failed (exit status 1).",
            "To fix: Check that the display is powered on."]}
        summary = panel.summarize_operation(operation)
        self.assertIn("upload failed", summary["reason"])
        self.assertEqual(summary["fix"], "Check that the display is powered on.")


class DisplaysPreviewFixtureTests(unittest.TestCase):
    """tests/fixtures/displays/panel_show.json feeds the JS preview tests; it must be real `show` output."""

    FIXTURE = ROOT / "tests" / "fixtures" / "displays" / "panel_show.json"
    KEYS = ("display", "theme", "themes", "board", "layouts", "preview", "instruments", "notifications", "ha")

    def current(self) -> dict:
        import test_displays_cli as cli
        import editor
        case = type("Fixture", (cli.EditorTests,), {"runTest": lambda self: None})()
        case.setUp()
        self.addCleanup(case.doCleanups)
        config = json.loads((ROOT / "displays" / "displays.dashboard.example.json").read_text())
        config["displays"]["helm"]["board"] = cli.BOARD
        case.config.write_text(json.dumps(config))
        shown = editor.show(case.ctx(), "helm")
        return {key: shown[key] for key in self.KEYS}

    def test_fixture_matches_the_renderer(self) -> None:
        current = self.current()
        if os.environ.get("UPDATE_PANEL_FIXTURE") == "1":
            self.FIXTURE.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
        self.assertEqual(json.loads(self.FIXTURE.read_text()), json.loads(json.dumps(current, sort_keys=True)),
                         "regenerate with UPDATE_PANEL_FIXTURE=1 python3 -B -m unittest tests/test_control_panel.py")

class SignInApiTests(DisplaysApiBase):
    PASSPHRASE = "correct horse battery"

    def setUp(self) -> None:
        super().setUp()
        root = tempfile.mkdtemp(prefix="vesselstack-signin-")
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        for patch in (mock.patch.object(panel, "ROOT", Path(root)), mock.patch.object(panel, "LOGIN_THROTTLE", panel.vsauth.LoginThrottle())):
            patch.start()
            self.addCleanup(patch.stop)
        self.root = Path(root)

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        all_headers = {"Content-Type": "application/json"} if data is not None else {}
        if path in {"/api/auth/login", "/api/auth/passphrase"} and method == "POST":
            all_headers.update(self.origin)  # these two endpoints require an Origin; pass {"Origin": None} to omit it
        all_headers.update(headers or {})
        all_headers = {k: v for k, v in all_headers.items() if v is not None}
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_address[1]}{path}", data=data, headers=all_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode() or "{}"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}"), dict(exc.headers)
            finally:
                exc.close()

    @property
    def origin(self):
        return {"Origin": f"http://127.0.0.1:{self.server.server_address[1]}"}

    def tokenh(self):
        return {"X-VesselStack-Token": self.TOKEN}

    def set_passphrase(self):
        status, payload, _ = self.call("POST", "/api/auth/passphrase", {"new": self.PASSPHRASE}, self.tokenh())
        self.assertEqual(status, 200, payload)

    def login(self, remember=True, passphrase=None, label="Safari on Mac"):
        return self.call("POST", "/api/auth/login", {"passphrase": passphrase or self.PASSPHRASE, "remember": remember, "label": label})

    def device(self, token):
        return {"X-VesselStack-Device": token, **self.origin}

    # -- pairing links ------------------------------------------------------
    def make_pairing(self, target="panel", admin=False, headers=None):
        body = {"for": target, "admin": admin}
        return self.call("POST", "/api/auth/pairing", body, headers or {**self.tokenh(), **self.origin})

    def redeem(self, code, **extra):
        return self.call("POST", "/api/auth/pair", {"code": code, **extra}, self.origin)

    def test_pairing_matrix_requires_auth_and_origin(self) -> None:
        self.assertEqual(self.call("POST", "/api/auth/pairing", {"for": "panel"}, self.origin)[0], 401)
        self.assertEqual(self.call("POST", "/api/auth/pairing", {"for": "panel"}, self.tokenh())[0], 403, "Origin is mandatory")
        self.assertEqual(self.call("POST", "/api/auth/pair", {"code": "ABCDE-FGHJK"})[0], 403, "redeeming needs an Origin too")
        self.assertEqual(self.call("POST", "/api/auth/pair", {"code": "ABCDE-FGHJK"}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.make_pairing("nope")[0], 400)
        self.assertEqual(self.make_pairing("panel", admin=True)[0], 400, "admin pairing is Boat Chat only")

    def test_panel_pairing_round_trip_is_single_use(self) -> None:
        status, link, _ = self.make_pairing()
        self.assertEqual(status, 200, link)
        self.assertRegex(link["code"], r"^[0-9A-Z]{5}-[0-9A-Z]{5}$")
        self.assertTrue(link["tunnel"])
        self.assertIn("#pair=" + link["code"].replace("-", ""), link["url"])
        size = len(link["modules"])
        self.assertTrue(all(len(row) == size for row in link["modules"]))
        self.assertNotIn(link["code"].replace("-", ""), (self.root / "config" / "control-panel-auth.json").read_text())
        status, paired, headers = self.redeem(link["code"].lower(), label="Pixel", remember=False)
        self.assertEqual(status, 200, paired)
        self.assertEqual(set(paired), {"device_token", "device_id", "expires_at", "remember"})
        self.assertTrue(paired["remember"], "remember is ignored; pair links always remember")
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(paired["device_token"]))[0], 200)
        self.assertEqual(self.redeem(link["code"])[0], 401, "single use")

    def test_pairing_uses_its_own_throttle_budget(self) -> None:
        for index in range(21):
            panel.LOGIN_THROTTLE.failure(f"192.0.2.{index + 10}")
        self.assertGreater(panel.LOGIN_THROTTLE.retry_after("127.0.0.1"), 0, "passphrase sign-in is globally locked out")
        status, link, _ = self.make_pairing()
        self.assertEqual(status, 200)
        status, paired, _ = self.redeem(link["code"], label="Pixel")
        self.assertEqual(status, 200, paired)

    def test_handler_has_a_socket_timeout_and_a_stalled_body_ends_quietly(self) -> None:
        import socket
        self.assertGreater(panel.ControlPanelHandler.timeout, 0)
        logged: list[str] = []
        with mock.patch.object(panel.ControlPanelHandler, "timeout", 0.5), \
                mock.patch.object(panel.ControlPanelHandler, "log_message", lambda self, fmt, *a: logged.append(fmt % a)), \
                mock.patch.object(panel.ControlPanelServer, "handle_error", side_effect=AssertionError("unhandled exception")):
            port = self.server.server_address[1]
            for path in ("/api/config", "/api/auth/login", "/api/auth/pair"):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    head = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                            f"X-VesselStack-Token: {self.TOKEN}\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n")
                    sock.sendall(head.encode())
                    sock.settimeout(5)
                    chunks = b""
                    while True:  # the server must close the connection on its own
                        data = sock.recv(4096)
                        if not data:
                            break
                        chunks += data
                self.assertNotIn(b"HTTP/1.", chunks, f"{path}: no reply is sent for a body that never arrives")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:  # connects and sends nothing
                sock.settimeout(5)
                self.assertEqual(sock.recv(4096), b"")
        self.assertTrue(any("timed out" in line.lower() for line in logged), logged)

    def test_bad_pairing_codes_are_throttled(self) -> None:
        results = [self.redeem("ZZZZZ-ZZZZZ")[0] for _ in range(8)]
        self.assertEqual(results.count(401), panel.vsauth.LoginThrottle.IP_FREE_FAILURES)
        self.assertEqual(results.count(429), 8 - panel.vsauth.LoginThrottle.IP_FREE_FAILURES)

    def test_chat_pairing_is_written_to_the_chat_store_with_role(self) -> None:
        data, env, chat_env = self.chat_dirs()
        chat_env.write_text('BOAT_CHAT_HOST="198.51.100.9"\nBOAT_CHAT_PORT="8765"\n')
        with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "CHAT_ENV", chat_env), mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(chat_env)}):
            self.assertEqual(self.make_pairing("chat", admin=True)[0], 400, "admin pairing needs BOAT_CHAT_SETTINGS_TOKEN")
        self.assertFalse((data / "boat-chat" / "auth.json").exists())
        chat_env.write_text('BOAT_CHAT_HOST="198.51.100.9"\nBOAT_CHAT_PORT="8765"\nBOAT_CHAT_SETTINGS_TOKEN="admin-code"\n')
        with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "CHAT_ENV", chat_env), mock.patch.dict(os.environ, {"BOAT_CHAT_ENV": str(chat_env)}):
            status, link, _ = self.make_pairing("chat", admin=True)
        self.assertEqual(status, 200, link)
        self.assertTrue(link["url"].startswith("http://198.51.100.9:8765/#pair="))
        self.assertFalse(link["tunnel"])
        stored = json.loads((data / "boat-chat" / "auth.json").read_text())
        self.assertEqual([p["role"] for p in stored["pairings"]], ["admin"])
        self.assertNotIn(link["code"].replace("-", ""), json.dumps(stored))
        for _ in range(2):
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "CHAT_ENV", chat_env):
                status, followup, _ = self.make_pairing("chat")
            self.assertEqual(status, 200)
            self.assertTrue(followup["url"].startswith("http://198.51.100.9:8765/#pair="))
        with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "CHAT_ENV", chat_env):
            status, body, _ = self.make_pairing("chat")
        self.assertEqual(status, 400, "at most three outstanding")
        self.assertIn("already waiting", body["error"])

    def chat_dirs(self):
        data = self.root / "data"
        (data / "boat-chat").mkdir(parents=True, exist_ok=True)
        env = self.root / "vesselstack.env"
        env.write_text(f'VESSELSTACK_DATA="{data}"\n')
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        chat_env = self.root / "config" / "boat-chat.env"
        return data, env, chat_env

    def test_admin_pairing_binds_to_the_effective_settings_token(self) -> None:
        data, env, chat_env = self.chat_dirs()
        chat_env.write_text('BOAT_CHAT_HOST="198.51.100.9"\nBOAT_CHAT_SETTINGS_TOKEN="env-code"\n')
        override = data / "boat-chat" / "boat-chat.env"
        bindings = []
        for text in ("", "BOAT_CHAT_SETTINGS_TOKEN='page-code'\n"):
            override.write_text(text)
            with mock.patch.object(panel, "VESSEL_ENV", env), mock.patch.object(panel, "CHAT_ENV", chat_env):
                status, link, _ = self.make_pairing("chat", admin=True)
            self.assertEqual(status, 200)
            self.assertTrue(link["url"].startswith("http://198.51.100.9:8765/#pair="))
            stored = json.loads((data / "boat-chat" / "auth.json").read_text())
            bindings.append((stored["pairings"][-1]["binding"], stored["binding_key"]))
        self.assertEqual(bindings[0][0], panel.vsauth.admin_binding(bindings[0][1], "env-code"), "base file when no override")
        self.assertEqual(bindings[1][0], panel.vsauth.admin_binding(bindings[1][1], "page-code"), "Settings-page override wins, as in Boat Chat")
        self.assertEqual(bindings[0][1], bindings[1][1], "one key per store")

    def test_auth_context_is_evaluated_once_per_request(self) -> None:
        self.set_passphrase()
        token = self.login()[1]["device_token"]
        store = panel.auth_store()
        handler = object.__new__(panel.ControlPanelHandler)
        handler.headers = {"X-VesselStack-Device": token}
        handler.send_json = lambda *a, **k: self.fail("unexpected rejection")
        self.assertTrue(handler.require_auth())
        device_id = handler.current_device_id()
        self.assertTrue(store.revoke(device_id), "revoked while the request is still being handled")
        self.assertEqual(handler.auth_context()["kind"], "device")
        self.assertEqual(handler.current_device_id(), device_id, "the same identity for the whole request")
        self.assertFalse(handler.authenticated(), "a fresh evaluation does see the revocation")
        fresh = object.__new__(panel.ControlPanelHandler)
        fresh.headers = {"X-VesselStack-Device": token}
        sent = []
        fresh.send_json = lambda status, payload, headers=None: sent.append(status)
        self.assertFalse(fresh.require_auth())
        self.assertEqual(sent, [401])

    def test_device_revoked_mid_request_never_crashes_the_handler(self) -> None:
        self.set_passphrase()
        token = self.login()[1]["device_token"]
        real = panel.vsauth.AuthStore.list_devices

        def revoking(store, current_id=None):
            store.revoke_all()
            return real(store, current_id)
        with mock.patch.object(panel.vsauth.AuthStore, "list_devices", revoking):
            status, body, _ = self.call("GET", "/api/auth/devices", {}, self.device(token))
        self.assertEqual((status, body["via"]), (200, "device"))
        self.assertEqual(self.call("GET", "/api/auth/devices", {}, self.device(token))[0], 401, "the next request is refused")
        # same on POST: the Origin gate and the handler both use the context fixed at authentication
        token = self.login()[1]["device_token"]
        original = panel.ControlPanelHandler.read_payload

        def revoking_payload(handler):
            panel.auth_store().revoke_all()
            return original(handler)
        with mock.patch.object(panel.ControlPanelHandler, "read_payload", revoking_payload):
            status, body, _ = self.call("POST", "/api/auth/devices/revoke", {"id": "all"}, self.device(token))
        self.assertEqual(status, 200, body)

    def test_corrupt_chat_store_degrades_in_the_panel(self) -> None:
        data, env, _ = self.chat_dirs()
        (data / "boat-chat" / "auth.json").write_text(json.dumps({"schema": 1, "devices": 5, "pairings": [{"created": []}]}))
        with mock.patch.object(panel, "VESSEL_ENV", env):
            self.assertIsNone(panel.chat_passphrase_hash())
            self.set_passphrase()  # the "must differ from Boat Chat" rule just does not apply
            self.assertEqual(self.login()[0], 200)
            self.assertEqual(self.make_pairing("chat")[0], 500, "reported, not crashed, and the unreadable store is left alone")
        self.assertEqual(json.loads((data / "boat-chat" / "auth.json").read_text())["devices"], 5)

    def test_success_does_not_wipe_address_backoff_over_http(self) -> None:
        self.set_passphrase()
        for _ in range(3):
            self.assertEqual(self.login(passphrase="wrong passphrase!")[0], 401)
        self.assertEqual(self.login()[0], 200)
        self.assertEqual(panel.LOGIN_THROTTLE._ips["127.0.0.1"]["count"], 3, "the earlier failures still count after a success")
        self.assertEqual(self.login(passphrase="wrong passphrase!")[0], 401)
        self.assertEqual(self.login(passphrase="wrong passphrase!")[0], 401)
        self.assertEqual(self.login()[0], 429, "5 failures in a row still trip the backoff even with a success between")

    def test_status_leaks_only_whether_a_passphrase_is_set(self) -> None:
        status, payload, _ = self.call("GET", "/api/auth/status")
        self.assertEqual((status, payload), (200, {"passphrase_set": False}))
        self.set_passphrase()
        self.assertEqual(self.call("GET", "/api/auth/status")[1], {"passphrase_set": True})

    def test_login_is_off_until_a_passphrase_is_set(self) -> None:
        status, payload, _ = self.login()
        self.assertEqual(status, 409)
        self.assertIn("off until a passphrase is set", payload["error"])

    def test_login_returns_a_device_token_that_works_for_existing_apis(self) -> None:
        self.set_passphrase()
        status, payload, headers = self.login(remember=True)
        self.assertEqual(status, 200)
        self.assertEqual(set(payload), {"device_token", "device_id", "expires_at", "remember"})
        self.assertNotIn("Set-Cookie", headers)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        token = payload["device_token"]
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(token))[0], 200)
        self.assertEqual(self.call("GET", "/api/config")[0], 401)
        self.assertEqual(self.call("GET", "/api/config", headers={"X-VesselStack-Device": "nope" * 10})[0], 401)
        self.assertEqual(self.call("GET", "/api/config", headers=self.tokenh())[0], 200, "long token unchanged")
        raw = (self.root / "config/control-panel-auth.json").read_text()
        self.assertNotIn(token, raw)

    def test_non_remembered_login_lasts_twelve_hours(self) -> None:
        self.set_passphrase()
        _, short, _ = self.login(remember=False)
        _, long, _ = self.login(remember=True)
        now = time.time()
        self.assertAlmostEqual(short["expires_at"] - now, 12 * 3600, delta=60)
        self.assertAlmostEqual(long["expires_at"] - now, 30 * 86400, delta=60)

    def test_wrong_passphrase_is_a_generic_401_and_bad_payloads_are_400(self) -> None:
        self.set_passphrase()
        status, payload, _ = self.login(passphrase="not the passphrase")
        self.assertEqual(status, 401)
        self.assertEqual(self.call("POST", "/api/auth/login", {"passphrase": "x"})[0], 401)
        self.assertEqual(self.call("POST", "/api/auth/login", {"passphrase": 5, "remember": True})[0], 400)
        self.assertEqual(self.call("POST", "/api/auth/login", {"passphrase": self.PASSPHRASE, "remember": "yes"})[0], 400)

    def test_lockout_returns_429_but_the_token_still_works(self) -> None:
        self.set_passphrase()
        for _ in range(5):
            self.assertEqual(self.login(passphrase="wrong wrong wrong")[0], 401)
        status, payload, headers = self.login()
        self.assertEqual(status, 429)
        self.assertGreater(payload["retry_after"], 0)
        self.assertEqual(headers["Retry-After"], str(payload["retry_after"]))
        self.assertEqual(self.call("GET", "/api/config", headers=self.tokenh())[0], 200)

    def test_login_and_passphrase_require_an_origin_whatever_the_credential(self) -> None:
        self.set_passphrase()
        none = {"Origin": None}
        self.assertEqual(self.call("POST", "/api/auth/login", {"passphrase": self.PASSPHRASE, "remember": True}, none)[0], 403)
        self.assertEqual(self.call("POST", "/api/auth/passphrase", {"new": "another long passphrase"}, {**self.tokenh(), **none})[0], 403)
        self.assertEqual(self.call("POST", "/api/auth/passphrase", {"new": "another long passphrase"}, self.tokenh())[0], 200)

    def test_concurrent_wrong_attempts_are_limited_before_any_is_evaluated(self) -> None:
        self.set_passphrase()
        evaluated = []
        real = panel.vsauth.AuthStore.check_passphrase

        def counting(store, passphrase):
            evaluated.append(passphrase)
            time.sleep(0.05)
            return real(store, passphrase)
        results = []
        with mock.patch.object(panel.vsauth.AuthStore, "check_passphrase", counting):
            threads = [threading.Thread(target=lambda: results.append(self.login(passphrase="wrong wrong wrong")[0])) for _ in range(12)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(results).count(401), panel.vsauth.LoginThrottle.IP_FREE_FAILURES)
        self.assertEqual(sorted(results).count(429), 12 - panel.vsauth.LoginThrottle.IP_FREE_FAILURES)
        self.assertEqual(len(evaluated), panel.vsauth.LoginThrottle.IP_FREE_FAILURES)

    def test_global_lockout_applies_to_other_addresses(self) -> None:
        self.set_passphrase()
        throttle = panel.LOGIN_THROTTLE
        for index in range(21):
            throttle.failure(f"192.0.2.{index + 10}")
        self.assertEqual(self.login()[0], 429)

    def test_device_posts_need_a_matching_origin_but_token_posts_do_not(self) -> None:
        self.set_passphrase()
        token = self.login()[1]["device_token"]
        body = {"id": "all"}
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", body, {"X-VesselStack-Device": token})[0], 403)
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", body, {"X-VesselStack-Device": token, "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", body, self.tokenh())[0], 200)
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(token))[0], 401, "revoked")

    def test_devices_list_marks_current_and_hides_hashes(self) -> None:
        self.set_passphrase()
        first = self.login(label="Phone")[1]
        second = self.login(label="Laptop")[1]
        status, payload, _ = self.call("GET", "/api/auth/devices", headers=self.device(first["device_token"]))
        self.assertEqual(status, 200)
        self.assertEqual({d["label"]: d["current"] for d in payload["devices"]}, {"Phone": True, "Laptop": False})
        for entry in payload["devices"]:
            self.assertEqual(set(entry), {"id", "label", "created", "last_seen", "expires", "current"})
        self.assertEqual(self.call("GET", "/api/auth/devices")[0], 401)
        self.assertNotIn("token_sha256", json.dumps(payload))
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", {"id": second["device_id"]}, self.device(first["device_token"]))[0], 200)
        self.assertEqual(len(self.call("GET", "/api/auth/devices", headers=self.tokenh())[1]["devices"]), 1)
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", {"id": "missing"}, self.tokenh())[0], 404)
        self.assertEqual(self.call("POST", "/api/auth/devices/revoke", {}, self.tokenh())[0], 400)

    def test_logout_revokes_only_the_current_device(self) -> None:
        self.set_passphrase()
        mine = self.login()[1]["device_token"]
        other = self.login()[1]["device_token"]
        self.assertEqual(self.call("POST", "/api/auth/logout", {}, self.device(mine))[0], 200)
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(mine))[0], 401)
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(other))[0], 200)
        self.assertEqual(self.call("POST", "/api/auth/logout", {}, self.tokenh())[1]["revoked"], False)
        self.assertEqual(self.call("POST", "/api/auth/logout", {})[0], 401)

    def test_changing_the_passphrase(self) -> None:
        self.set_passphrase()
        mine = self.login()[1]["device_token"]
        other = self.login()[1]["device_token"]
        new = "a different long phrase"
        self.assertEqual(self.call("POST", "/api/auth/passphrase", {"new": new}, self.device(mine))[0], 401, "needs current")
        self.assertEqual(self.call("POST", "/api/auth/passphrase", {"current": "wrong wrong wrong", "new": new}, self.device(mine))[0], 401)
        self.assertEqual(self.call("POST", "/api/auth/passphrase", {"current": self.PASSPHRASE, "new": "short"}, self.device(mine))[0], 400)
        status, payload, _ = self.call("POST", "/api/auth/passphrase", {"current": self.PASSPHRASE, "new": new}, self.device(mine))
        self.assertEqual((status, payload["revoked_others"]), (200, 1))
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(mine))[0], 200)
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(other))[0], 401)
        self.assertEqual(self.login(passphrase=self.PASSPHRASE)[0], 401)
        self.assertEqual(self.login(passphrase=new)[0], 200)

    def test_passphrase_change_loses_to_a_concurrent_change_with_409(self) -> None:
        self.set_passphrase()
        mine = self.login()[1]["device_token"]
        real = panel.vsauth.AuthStore.check_passphrase
        fired = []

        def racing(store, *args):
            value = real(store, *args)
            if not fired:
                fired.append(1)
                panel.vsauth.AuthStore(self.root / "config" / panel.vsauth.STORE_NAME).set_passphrase("rival long passphrase")
            return value
        with mock.patch.object(panel.vsauth.AuthStore, "check_passphrase", racing):
            status, payload, _ = self.call("POST", "/api/auth/passphrase", {"current": self.PASSPHRASE, "new": "a different long phrase"}, self.device(mine))
        self.assertEqual((status, payload["error"]), (409, "passphrase changed, try again"))
        self.assertEqual(self.login(passphrase="rival long passphrase")[0], 200)

    def test_long_token_may_change_the_passphrase_without_the_current_one(self) -> None:
        self.set_passphrase()
        device = self.login()[1]["device_token"]
        status, payload, _ = self.call("POST", "/api/auth/passphrase", {"new": "brand new long phrase"}, self.tokenh())
        self.assertEqual((status, payload["revoked_others"]), (200, 1))
        self.assertEqual(self.call("GET", "/api/config", headers=self.device(device))[0], 401)

    def test_password_endpoints_require_authentication(self) -> None:
        for path in ("/api/auth/logout", "/api/auth/devices/revoke", "/api/auth/passphrase"):
            self.assertEqual(self.call("POST", path, {"new": self.PASSPHRASE})[0], 401, path)


# Production runs under umask 022. The lock and state trust checks rightly reject the group-writable
# directories a umask of 002 (the Debian default for users) would give these fixtures.
_SAVED_UMASK = None


def setUpModule():
    global _SAVED_UMASK
    _SAVED_UMASK = os.umask(0o022)


def tearDownModule():
    if _SAVED_UMASK is not None:
        os.umask(_SAVED_UMASK)


if __name__ == "__main__":
    unittest.main()

class HostAllowlistApiTests(SignInApiTests):
    """DNS-rebinding guard: every request needs a Host naming this machine."""

    def raw(self, method, path, host, headers=None, body=None):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            connection.putrequest(method, path, skip_host=True)
            if host is not None:
                connection.putheader("Host", host)
            for name, value in (headers or {}).items():
                connection.putheader(name, value)
            data = json.dumps(body).encode() if body is not None else None
            if data is not None:
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(len(data)))
            connection.endheaders(data)
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    def test_wrong_host_is_refused_for_static_files_and_api(self) -> None:
        port = self.server.server_address[1]
        self.set_passphrase()
        for host in ("evil.example", f"evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1", "", None, f"127.0.0.1:{port}.evil.example"):
            for method, path in (("GET", "/"), ("GET", "/health"), ("GET", "/api/auth/status"), ("GET", "/api/config")):
                status, text = self.raw(method, path, host, self.tokenh())
                self.assertIn(status, (400, 421), (host, path))
                self.assertNotIn("passphrase", text.lower())
            status, _ = self.raw("POST", "/api/auth/login", host, {"Origin": f"http://{host}"} if host else {}, {"passphrase": self.PASSPHRASE, "remember": True})
            self.assertIn(status, (400, 421), host)
        self.assertEqual(self.call("GET", "/api/auth/status")[1], {"passphrase_set": True}, "no attempt was counted")
        self.assertEqual(panel.LOGIN_THROTTLE.retry_after("127.0.0.1"), 0)

    def test_allowed_host_forms_are_accepted(self) -> None:
        port = self.server.server_address[1]
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LocalHost:{port}", f"[::1]:{port}"):
            self.assertEqual(self.raw("GET", "/api/config", host, self.tokenh())[0], 200, host)
            self.assertEqual(self.raw("GET", "/", host)[0], 200, host)

    def test_extra_hosts_come_from_the_environment(self) -> None:
        port = self.server.server_address[1]
        self.assertEqual(self.raw("GET", "/health", f"boat.example:{port}")[0], 421)
        panel._HOST_ALLOWLISTS.clear()
        with mock.patch.dict(panel.os.environ, {"CONTROL_PANEL_ALLOWED_HOSTS": "boat.example, other.example:9"}):
            panel._HOST_ALLOWLISTS.clear()
            allowlist = panel.host_allowlist(self.server.server_address)
            allowlist._expires = float("-inf")
            self.assertEqual(self.raw("GET", "/health", f"boat.example:{port}")[0], 200)
            self.assertEqual(self.raw("GET", "/health", "boat.example")[0], 421, "port is required unless it is 80")
            self.assertEqual(self.raw("GET", "/health", "other.example:9")[0], 200)
        panel._HOST_ALLOWLISTS.clear()


class TailnetHostApiTests(HostAllowlistApiTests):
    """Host and Origin acceptance for https://<tailnet name>:8780 published by tailscale serve."""

    NAME = "boat.example-tailnet.ts.net"

    def login_status(self, host, origin, extra=None):
        headers = {"Origin": origin, **(extra or {})}
        return self.raw("POST", "/api/auth/login", host, headers, {"passphrase": "wrong passphrase", "remember": False})[0]

    def with_allowed(self, value):
        panel._HOST_ALLOWLISTS.clear()
        return mock.patch.dict(panel.os.environ, {"CONTROL_PANEL_ALLOWED_HOSTS": value})

    def test_host_preserved_by_serve_is_accepted_and_others_are_not(self) -> None:
        with self.with_allowed(f"{self.NAME}:8780"):
            self.assertEqual(self.raw("GET", "/health", f"{self.NAME}:8780")[0], 200)
            self.assertEqual(self.raw("GET", "/health", f"{self.NAME.upper()}:8780")[0], 200)
            self.assertEqual(self.raw("GET", "/health", self.NAME)[0], 421, "no port, not 80")
            self.assertEqual(self.raw("GET", "/health", f"other.example-tailnet.ts.net:8780")[0], 421)
            self.assertEqual(self.raw("GET", "/health", f"{self.NAME}:8781")[0], 421)
        panel._HOST_ALLOWLISTS.clear()

    def test_origin_matches_when_serve_preserves_the_host(self) -> None:
        self.set_passphrase()
        with self.with_allowed(f"{self.NAME}:8780"):
            host = f"{self.NAME}:8780"
            self.assertNotEqual(self.login_status(host, f"https://{self.NAME}:8780"), 403)
            self.assertEqual(self.login_status(host, "https://evil.example:8780"), 403)
            self.assertEqual(self.login_status(host, f"https://{self.NAME}:9999"), 403)
        panel._HOST_ALLOWLISTS.clear()

    def test_forwarded_host_header_never_relaxes_the_origin_check(self) -> None:
        self.set_passphrase()
        port = self.server.server_address[1]
        loopback = f"127.0.0.1:{port}"
        with self.with_allowed(f"{self.NAME}:8780"):
            origin = f"https://{self.NAME}:8780"
            # a rewritten Host (loopback) is not rescued by X-Forwarded-Host: fail safe with 403
            self.assertEqual(self.login_status(loopback, origin, {"X-Forwarded-Host": f"{self.NAME}:8780"}), 403)
            self.assertEqual(self.login_status(loopback, origin), 403)
            self.assertEqual(self.login_status(f"{self.NAME}:8780", "https://evil.example:8780", {"X-Forwarded-Host": f"{self.NAME}:8780"}), 403)
        panel._HOST_ALLOWLISTS.clear()


class RemoteStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        panel._REMOTE_CACHE.update(at=None, data=None)

    def fake_tailscale(self, payload, directory):
        script = Path(directory) / "tailscale"
        script.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(payload) + "\nEOF\n")
        script.chmod(0o755)
        return mock.patch.object(panel.shutil, "which", lambda name: str(script) if name == "tailscale" else None)

    def clear_cache(self):
        panel._REMOTE_CACHE.update(at=None, data=None)

    def test_remote_is_none_when_tailscale_is_absent(self) -> None:
        with mock.patch.object(panel.shutil, "which", lambda name: None):
            self.assertIsNone(panel.remote_status())

    def test_remote_reports_name_and_panel_url_without_secrets(self) -> None:
        running = {"BackendState": "Running", "AuthURL": "", "Self": {"DNSName": "boat.example-tailnet.ts.net.", "Online": True}}
        with tempfile.TemporaryDirectory() as directory:
            with self.fake_tailscale(running, directory), mock.patch.object(panel, "parse_env", return_value={"CONTROL_PANEL_PORT": "9999"}):
                remote = panel.remote_status()
            self.assertEqual(remote, {"enabled": True, "online": True, "name": "boat.example-tailnet.ts.net", "panel_url": "https://boat.example-tailnet.ts.net:8780"})
            self.clear_cache()
            login = {"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/secret", "Self": {}}
            with self.fake_tailscale(login, directory), mock.patch.object(panel, "parse_env", return_value={}):
                remote = panel.remote_status()
            self.assertEqual((remote["enabled"], remote["online"], remote["panel_url"]), (True, False, ""))
            self.assertNotIn("secret", json.dumps(remote))

    def test_remote_status_is_cached_for_thirty_seconds(self) -> None:
        running = {"BackendState": "Running", "Self": {"DNSName": "boat.example-tailnet.ts.net.", "Online": True}}
        with tempfile.TemporaryDirectory() as directory, self.fake_tailscale(running, directory):
            with mock.patch.object(panel.subprocess, "run", wraps=panel.subprocess.run) as run:
                panel.remote_status()
                panel.remote_status()
                self.assertEqual(run.call_count, 1)
                panel._REMOTE_CACHE["at"] -= 31
                panel.remote_status()
                self.assertEqual(run.call_count, 2)

    def test_remote_survives_a_failing_or_garbled_tailscale(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "tailscale"
            script.write_text("#!/bin/sh\necho not json\n")
            script.chmod(0o755)
            with mock.patch.object(panel.shutil, "which", lambda name: str(script)):
                self.assertIsNone(panel.remote_status())


class HostAllowlistUnitTests(unittest.TestCase):
    def test_lan_mode_adds_machine_names_and_refreshes(self) -> None:
        clock = [0.0]
        names = [{"boat", "boat.local", "203.0.113.20"}]
        allow = panel.vsauth.HostAllowlist("0.0.0.0", 8780, clock=lambda: clock[0], discover=lambda: names[0])
        self.assertTrue(allow.allowed("boat.local:8780"))
        self.assertTrue(allow.allowed("203.0.113.20:8780"))
        self.assertFalse(allow.allowed("203.0.113.20"), "port required")
        self.assertFalse(allow.allowed("203.0.113.21:8780"))
        names[0] = {"boat", "boat.local", "203.0.113.21"}
        self.assertFalse(allow.allowed("203.0.113.21:8780"), "cached until the refresh interval")
        clock[0] = 61
        self.assertTrue(allow.allowed("203.0.113.21:8780"))
        self.assertFalse(allow.allowed("203.0.113.20:8780"))
        self.assertFalse(allow.allowed("attacker.example:8780"))

    def test_loopback_mode_does_not_trust_machine_names(self) -> None:
        allow = panel.vsauth.HostAllowlist("127.0.0.1", 8780, discover=lambda: {"boat.local"})
        self.assertFalse(allow.allowed("boat.local:8780"))
        self.assertTrue(allow.allowed("localhost:8780"))

    def test_port_80_may_omit_the_port(self) -> None:
        allow = panel.vsauth.HostAllowlist("127.0.0.1", 80)
        self.assertTrue(allow.allowed("localhost"))
        self.assertTrue(allow.allowed("localhost:80"))


class EquipmentApiTests(DisplaysApiBase):
    """Equipment and Set up boat data endpoints: lifecycle slot scope, unpin, busy and error mapping."""

    def setUp(self) -> None:
        super().setUp()
        self.root = Path(self._tmp.name) / "root"
        (self.root / "config").mkdir(parents=True)
        (self.root / "config" / "vesselstack.env").write_text("")
        self.events: list[str] = []
        self.busy = False

        def take():
            if self.busy:
                raise ValueError("Another operation is already running")
            self.events.append("take")
            return 99

        def release(slot):
            self.events.append("release")

        def sync(slot):
            self.events.append("sync")
            return True

        for patch in (mock.patch.object(panel, "ROOT", self.root), mock.patch.object(panel, "VESSEL_ENV", self.root / "config" / "vesselstack.env"),
                      mock.patch.object(panel, "take_lifecycle_slot", side_effect=take),
                      mock.patch.object(panel, "release_lifecycle_slot", side_effect=release),
                      mock.patch.object(panel, "sync_equipment_dashboard", side_effect=sync)):
            patch.start()
            self.addCleanup(patch.stop)

    def reading(self) -> dict:
        return {"id": "a" * 64, "source": "Signal K", "source_path": "electrical.batteries.house.voltage", "label": "can0",
                "value": 12.4, "unit": "V", "observed_at": "2026-12-07T11:59:00Z", "fresh": True}

    def pin(self, request_id="request-000000000001"):
        return self.post("/api/equipment/pin", {"kind": "battery", "name": "House", "candidate_id": "a" * 64, "request_id": request_id})

    def test_discovery_runs_before_the_lifecycle_slot_is_taken(self) -> None:
        def discover(settings, kind):
            self.events.append("discover")
            return {"candidates": [self.reading()]}

        with mock.patch.object(panel, "equipment_discover", side_effect=discover):
            status, body = self.pin()
        self.assertEqual(status, 200, body)
        self.assertEqual(self.events, ["discover", "take", "sync", "release"])
        self.assertTrue(json.loads(body)["equipment"]["pinned"])
        with mock.patch.object(panel, "equipment_discover", side_effect=AssertionError("replay must not read the feed")):
            self.events.clear()
            self.assertEqual(self.pin()[0], 200)
        self.assertNotIn("discover", self.events)

    def test_busy_lifecycle_gives_409_and_the_slot_is_always_released(self) -> None:
        self.busy = True
        with mock.patch.object(panel, "equipment_discover", return_value={"candidates": [self.reading()]}):
            self.assertEqual(self.pin()[0], 409)
        for path, body in (("/api/equipment/draft", {"kind": "battery", "name": "x"}), ("/api/equipment/unpin", {"id": "1" * 32}),
                           ("/api/owner-setup/draft", {"route": "bluetooth"}), ("/api/owner-setup/clear", {})):
            self.assertEqual(self.post(path, body)[0], 409, path)
        self.busy = False
        self.assertEqual(self.post("/api/equipment/unpin", {"id": "1" * 32})[0], 400)
        self.assertEqual(self.events.count("take"), self.events.count("release"))

    def test_unpin_needs_the_token_and_keeps_the_record(self) -> None:
        with mock.patch.object(panel, "equipment_discover", return_value={"candidates": [self.reading()]}):
            record = json.loads(self.pin()[1])["equipment"]
        self.assertEqual(self.post("/api/equipment/unpin", {"id": record["id"]}, token=None)[0], 401)
        status, body = self.post("/api/equipment/unpin", {"id": record["id"]})
        self.assertEqual(status, 200, body)
        self.assertIs(json.loads(body)["dashboard_pending"], False)
        rows = json.loads(self.get("/api/equipment")[1])["equipment"]
        self.assertEqual([(row["id"], row["pinned"]) for row in rows], [(record["id"], False)])
        self.assertEqual(self.post("/api/equipment/unpin", {"id": "f" * 32})[0], 400)

    def test_owner_setup_clear_repairs_a_corrupt_state_file_and_errors_do_not_leak_text(self) -> None:
        import http.client

        state = self.root / "config" / "owner-setup.json"
        state.write_text("{not json")
        self.assertEqual(self.post("/api/owner-setup/clear", {})[0], 200)
        self.assertEqual(json.loads(state.read_text()), {"version": 1, "draft": None})
        (self.root / "config" / "vesselstack.env").write_text(f"VESSELSTACK_DATA={self.root}\n")
        with mock.patch.object(panel, "owner_setup_read", side_effect=OSError("secret path /x")):
            status, body = self.get("/api/owner-setup")
        self.assertEqual(status, 503)
        self.assertNotIn("secret", body)
        with mock.patch.object(panel, "owner_setup_read", side_effect=http.client.BadStatusLine("x")):
            self.assertEqual(self.get("/api/owner-setup")[0], 503)
        with mock.patch.object(panel, "owner_setup_read", side_effect=KeyError("secret detail")):
            status, body = self.get("/api/owner-setup")
        self.assertEqual(status, 500)
        self.assertNotIn("secret", body)

    def test_owner_setup_script_is_served_with_the_static_headers(self) -> None:
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_address[1]}/owner-setup.js")
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.headers["Content-Type"], "application/javascript; charset=utf-8")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])


class EquipmentSyncTests(unittest.TestCase):
    def test_a_timed_out_homepage_sync_is_killed_with_its_children(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pidfile = Path(directory) / "child.pid"
            script = Path(directory) / "ctl"
            script.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > '{pidfile}'\nwait\n")
            script.chmod(0o755)
            with mock.patch.object(panel, "CTL", script), mock.patch.object(panel, "EQUIPMENT_SYNC_TIMEOUT", 1):
                started = time.monotonic()
                self.assertFalse(panel.sync_equipment_dashboard(object()))
                self.assertLess(time.monotonic() - started, 8)
            child = int(pidfile.read_text())
            for _ in range(50):
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(child, 9)
                self.fail("the sync child outlived the timeout")

    def test_a_successful_and_a_failing_sync_report_their_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for code, expected in ((0, True), (3, False)):
                script = Path(directory) / f"ctl{code}"
                script.write_text(f"#!/bin/sh\nexit {code}\n")
                script.chmod(0o755)
                with mock.patch.object(panel, "CTL", script):
                    self.assertIs(panel.sync_equipment_dashboard(object()), expected)


class BackupBrowserTests(DisplaysApiBase):
    def setUp(self):
        super().setUp()
        import hashlib
        self.base = Path(self._tmp.name).resolve()
        self.folder = self.base / "backups"
        self.folder.mkdir(mode=0o700)
        self.archive = self.folder / "vesselstack-20261218T102030Z-1.tar.gz"
        self.archive.write_bytes(b"example private data")
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        Path(str(self.archive) + ".sha256").write_text(self.digest + "  " + self.archive.name)
        env = self.base / "settings"
        env.write_text(f"VESSELSTACK_BACKUP={self.folder}\n")
        for patch in (mock.patch.multiple(panel, VESSEL_ENV=env, DEFAULT_BACKUP_DIR=str(self.folder)),
                      mock.patch.object(panel, "command_output", return_value=(0, "Sun 03:30")),
                      mock.patch.object(panel.backup_recovery, "STATE", self.base),
                      mock.patch.object(panel, "take_lifecycle_slot", return_value=12),
                      mock.patch.object(panel, "release_lifecycle_slot"),
                      mock.patch.object(panel, "verify_for_recovery", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.headers = {"Origin": self.origin}
        self.api = "/api/backups"
        status, body = self.get(self.api)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"]["next_run"], "Sun 03:30")
        item = json.loads(body)["archives"][0]
        self.assertNotIn("filename", item)
        self.assertFalse(item["restorable"])
        self.selection = {"id": item["id"]}

    def test_manual_backup_never_skips_or_accepts_an_arbitrary_path(self):
        self.assertEqual(panel.action_command("backup", {"path": "/etc"}, {"mode": "system_disk_once"}),
                         [self.CTL, "backup", "--system-disk-once"])
        self.assertEqual(panel.action_command("backup", {}, {"mode": "mount_fstab"}),
                         [self.CTL, "backup", "--require-mounted"])
        with self.assertRaises(ValueError):
            panel.action_command("backup", {}, {"mode": "skip"})
        request = {"action": "backup", "backup": {"mode": "skip", "confirm": "install-without-backup"}}
        self.assertEqual(self.post("/api/action", request, headers=self.headers)[0], 400)

    def test_the_restore_backup_request_reaches_the_controller_without_pruning(self):
        with mock.patch.object(panel.OPERATIONS, "start", return_value={"state": "running"}) as start:
            status, body = self.post("/api/action", {"action": "backup", "keep_older": True}, headers=self.headers)
            self.assertEqual(status, 202, body)
            self.assertEqual(start.call_args.args[1]()[1:], ["backup", "--no-prune"])
            self.assertEqual(self.post("/api/action", {"action": "backup"}, headers=self.headers)[0], 202)
            self.assertEqual(start.call_args.args[1]()[1:], ["backup"])

    def test_an_unsecured_connection_backs_up_without_pruning(self):
        with mock.patch.object(panel.OPERATIONS, "start", return_value={"state": "running"}) as start, \
                mock.patch.object(panel.ControlPanelHandler, "backup_secure", return_value=False):
            self.assertEqual(self.post("/api/action", {"action": "backup"}, headers=self.headers)[0], 202)
            self.assertEqual(start.call_args.args[1]()[1:], ["backup", "--no-prune"])
            once = {"mode": "system_disk_once", "confirm": "system-disk-once"}
            request = {"action": "backup", "keep_older": False, "backup": once}
            with mock.patch.object(panel, "request_backup_choice", return_value=once):
                status, body = self.post("/api/action", request, headers=self.headers)
            self.assertEqual(status, 202, body)
            self.assertEqual(start.call_args.args[1]()[1:], ["backup", "--system-disk-once", "--no-prune"])

    def test_access_confirmation_and_deletion(self):
        self.assertEqual(self.get(self.api, token=None)[0], 401)
        action = self.api + "/delete"
        self.assertEqual(self.post(action, self.selection)[0], 403)
        self.assertEqual(self.post(action, self.selection, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.post(action, self.selection, headers=self.headers)[0], 400)
        data = dict(self.selection, confirmation="DELETE")
        with mock.patch.object(panel.ControlPanelHandler, "backup_secure", return_value=False):
            self.assertEqual(self.post(action, data, headers=self.headers)[0], 403)
        self.assertEqual(self.post(action, dict(data, path="/etc"), headers=self.headers)[0], 400)
        self.assertTrue(self.archive.exists())
        self.assertEqual(self.post(action, data, headers=self.headers)[0], 200)
        self.assertFalse(self.archive.exists())
        self.assertFalse(Path(str(self.archive) + ".sha256").exists())
        self.assertEqual(self.post(action, data, headers=self.headers)[0], 400)

    def test_archive_export_has_portable_checksum(self):
        import io
        import zipfile
        data = json.dumps(dict(self.selection, confirmation="DOWNLOAD")).encode()
        request = urllib.request.Request(self.origin + self.api + "/download", data=data,
            headers={**self.headers, "X-VesselStack-Token": self.TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            with zipfile.ZipFile(io.BytesIO(response.read())) as exported:
                self.assertEqual(exported.read(self.archive.name), self.archive.read_bytes())
                self.assertEqual(exported.read(self.archive.name + ".sha256").decode(),
                                 f"{self.digest}  {self.archive.name}\n")

    def test_recovery_needs_original_local_record_and_private_copy(self):
        action = self.api + "/restore"
        data = dict(self.selection, confirmation="RESTORE")
        receipts = self.base / "backup-receipts"
        receipts.mkdir(mode=0o700)
        record = receipts / self.archive.name
        with mock.patch.object(panel.backup_recovery, "launch") as launch:
            self.assertEqual(self.post(action, data, headers=self.headers)[0], 400)
            record.write_text("0" * 64 + "\n")
            self.assertEqual(self.post(action, data, headers=self.headers)[0], 400)
            launch.assert_not_called()
            record.write_text(self.digest + "\n")
            self.assertEqual(self.post(action, data, headers=self.headers)[0], 202)
            target = launch.call_args.args[0]
            self.assertNotEqual(target, self.archive)
            self.assertEqual(target.read_bytes(), self.archive.read_bytes())
            self.assertEqual(target.parent.stat().st_mode & 0o777, 0o700)
            self.assertTrue(Path(str(target) + ".sha256").is_file())

    def test_verifier_failure_blocks_download_and_restore(self):
        panel.verify_for_recovery.return_value = False
        for verb in ("verify", "download", "restore"):
            result = self.post(self.api + "/" + verb, dict(self.selection, confirmation=verb.upper()), headers=self.headers)
            self.assertEqual(result[0], 400)
        self.assertTrue(self.archive.exists())


class SettingChoiceTests(unittest.TestCase):
    """Ready-made answers for settings that used to be blank text boxes (fictional values only)."""

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location("setting_choices_for_tests", ROOT / "common/setting_choices.py")
        assert spec and spec.loader
        cls.choices = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.choices)

    def test_every_entry_targets_a_real_field_and_reaches_the_api(self) -> None:
        for key in self.choices.FIELD_CHOICES:
            self.assertIn(key, panel.FIELD_BY_KEY, key)
        with mock.patch.object(panel, "parse_env", return_value={}), mock.patch.object(panel, "chat_overrides", return_value=set()):
            fields = {item["key"]: item for item in panel.public_configuration()["fields"]}
        # The panel's own address is never a one-tap choice: it stays the plain text field with its original help.
        self.assertNotIn("CONTROL_PANEL_HOST", self.choices.FIELD_CHOICES)
        self.assertNotIn("control", fields["CONTROL_PANEL_HOST"])
        self.assertEqual(fields["CONTROL_PANEL_HOST"]["options"], [])
        self.assertIn("sudo vesselstackctl panel-access lan", fields["CONTROL_PANEL_HOST"]["description"])
        for key in ("SIGNALK_URL", "HOME_ASSISTANT_URL"):
            self.assertNotIn("blank_means", fields[key], "a blank address means not configured, so no address is shown as chosen")
        self.assertTrue(fields["BOAT_TYPE"]["allow_other"])
        self.assertEqual(fields["INFLUXDB_RAW_RETENTION"]["options"][-1], {"value": "0", "label": "Forever"})
        self.assertEqual(fields["BOAT_NAME"]["options"], [])
        self.assertFalse(fields["BOAT_NAME"]["allow_other"])

    def test_every_offered_value_is_accepted_by_the_existing_validation(self) -> None:
        for key, entry in self.choices.FIELD_CHOICES.items():
            spec = panel.FIELD_BY_KEY[key]
            offered = [item["value"] for item in entry.get("options", [])]
            for provider_options in entry.get("options_by", {}).values():
                offered += [item["value"] for item in provider_options]
            for value in offered:
                with self.subTest(key=key, value=value):
                    self.assertEqual(panel.validate_value(spec, value), value)

    def test_retention_presets_match_the_installers_duration_rule(self) -> None:
        import re
        pattern = re.compile(r"^(0|[1-9][0-9]{0,4}[hdw])$")
        for item in self.choices.FIELD_CHOICES["INFLUXDB_RAW_RETENTION"]["options"]:
            self.assertTrue(item["value"] == "" or pattern.match(item["value"]), item)
        prometheus = [item["value"] for item in self.choices.FIELD_CHOICES["PROMETHEUS_RETENTION"]["options"]]
        self.assertNotIn("0", prometheus)
        self.assertNotIn("", prometheus)
        for value in prometheus:
            self.assertTrue(re.fullmatch(r"[1-9][0-9]{0,4}[hdw]", value), value)

    def test_bind_choices_keep_the_registry_defaults(self) -> None:
        for key, entry in self.choices.FIELD_CHOICES.items():
            if entry.get("control") == "bind":
                self.assertEqual(entry["blank_means"], panel.CONFIG_SETTINGS[key].default, key)

    def test_model_list_equals_the_one_boat_chat_uses(self) -> None:
        import ast
        tree = ast.parse((ROOT / "boat-chat/app.py").read_text())
        names: dict[str, str] = {}
        suggestions = None
        for node in tree.body:
            target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
            if not isinstance(target, ast.Name) or getattr(node, "value", None) is None:
                continue
            if target.id.startswith("DEFAULT_") and target.id.endswith("_MODEL") and isinstance(node.value, ast.Constant):
                names[target.id] = node.value.value
            if target.id == "STATIC_MODEL_SUGGESTIONS":
                suggestions = node.value
        self.assertIsNotNone(suggestions)
        resolved = {}
        for key, items in zip(suggestions.keys, suggestions.values):
            resolved[key.value] = [names[item.id] if isinstance(item, ast.Name) else item.value for item in items.elts]
        self.assertEqual(self.choices.MODEL_SUGGESTIONS, resolved)

    def test_no_stale_reinstall_wording_in_setting_help(self) -> None:
        for item in panel.FIELDS:
            self.assertNotIn("when you reinstall", item["description"], item["key"])
            self.assertNotIn("rerun the installer", item["description"], item["key"])
