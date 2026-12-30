import contextlib
import io
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from common import port_plan


class PortPlanTests(unittest.TestCase):
    def test_default_plan_contains_core_and_fixed_services(self):
        by_service = {row["service"]: row for row in port_plan.endpoints({})}
        self.assertEqual(by_service["homeassistant"]["port"], 8123)
        self.assertEqual(by_service["control-panel"]["key"], "")
        self.assertEqual(by_service["boat-chat"]["port"], 8765)
        self.assertNotIn("ais-catcher", by_service)
        self.assertNotIn("signalk", by_service)

    def test_enabled_optional_services_and_tls(self):
        rows = port_plan.endpoints({"AIS_ENABLE": "true", "NODERED_ENABLE": "true", "MQTT_TLS_ENABLE": "true", "SIGNALK_MODE": "docker"})
        by_service = {row["service"]: row for row in rows}
        self.assertEqual([(r["key"], r["port"]) for r in rows if r["service"] == "ais-catcher"],
                         [("AIS_WEB_PORT", 8100), ("AIS_TCP_PORT", 5011)])
        self.assertEqual(by_service["nodered"]["port"], 1880)
        self.assertEqual({r["port"] for r in rows if r["service"] == "mosquitto"}, {1883, 8883})
        self.assertEqual(by_service["signalk"]["port"], 3000)

    def test_disabled_components_are_not_reserved(self):
        services = {row["service"] for row in port_plan.endpoints({"VESSELSTACK_DISABLED_COMPONENTS": "grafana,mosquitto", "MQTT_TLS_ENABLE": "true"})}
        self.assertNotIn("grafana", services)
        self.assertNotIn("mosquitto", services)
        self.assertNotIn("mosquitto-tls", services)

    def test_app_add_includes_requested_listener(self):
        self.assertTrue(any(row["service"] == "ais-catcher" for row in port_plan.endpoints({}, "ais-catcher")))

    def test_secure_bindings_and_legacy_homepage(self):
        rows = port_plan.endpoints({"SECURE_APP_ACCESS": "true", "SECURE_APP_BIND": "192.0.2.50",
                                    "AIS_ENABLE": "true", "HEIMDALL_PORT": "5000"})
        self.assertEqual([row["port"] for row in rows if row["service"] == "gateway"], [9442, 9443])
        self.assertEqual([row["port"] for row in rows if row["service"] == "homepage"], [5000])
        self.assertTrue(all(row["host"] == "127.0.0.1" for row in rows if row["service"] != "gateway"))

    def test_configured_collision_suggests_changing_only_requested_app(self):
        settings = {"HOMEPAGE_PORT": "1880", "NODERED_ENABLE": "false"}
        with mock.patch.object(port_plan.port_probe, "_lines", return_value=[]), \
             mock.patch.object(port_plan.port_probe, "_available", return_value=True):
            rows = port_plan.check(settings, Path("/tmp"), "nodered")
        self.assertEqual([(r["key"], r["kind"], r["suggested"]) for r in rows],
                         [("NODERED_PORT", "configured", 1881)])

    def test_check_filters_app_result(self):
        issues = [{"service": "ais-catcher", "port": 8100}, {"service": "homepage", "port": 80}]
        with mock.patch.object(port_plan.port_probe, "inspect_ports", return_value=issues):
            self.assertEqual(port_plan.check({}, Path("/tmp"), "ais-catcher"), issues[:1])

    def test_check_keeps_warnings_out_of_the_conflicts(self):
        issues = [{"service": "grafana", "port": 3001, "kind": "copy"}, {"service": "homepage", "port": 80, "kind": "busy"}]
        warnings = []
        with mock.patch.object(port_plan.port_probe, "inspect_ports", return_value=issues):
            self.assertEqual(port_plan.check({}, Path("/tmp")), issues[1:])
            self.assertEqual(port_plan.check({}, Path("/tmp"), warnings=warnings), issues[1:])
        self.assertEqual(warnings, issues[:1])

    def test_installer_repair_probes_the_port_a_broken_boat_chat_file_becomes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir()
            chat = root / "config" / "boat-chat.env"
            (root / "env").write_text("")
            for text, port in ((b"BOAT_CHAT_PORT=8799\r\nBOAT_CHAT_HOST=127.0.0.1\r\n", 8799),
                               (b"BOAT_CHAT_PORT=8799\nBOAT_CHAT_PORT =9000\n", 8765),
                               (b"BOAT_CHAT_PORT=8799\nexport BOAT_CHAT_HOST=boat.local\n", 8799),
                               (b'BOAT_CHAT_PORT="9000\n', 8765)):
                chat.write_bytes(text)
                with mock.patch.object(port_plan.port_probe, "inspect_ports", return_value=[]) as probe, \
                     mock.patch.object(port_plan.sys, "argv",
                                       ["port_plan.py", "--repairing", str(root), str(root / "env")]):
                    self.assertEqual(port_plan.main(), 0)
                self.assertEqual([row["port"] for row in probe.call_args.args[0] if row["service"] == "boat-chat"],
                                 [port], text)
            chat.write_bytes(b"BOAT_CHAT_PORT=8799\r\n")
            with self.assertRaises(ValueError): port_plan.check({}, root)

    def test_command_line_warns_and_succeeds_for_a_copy_on_another_port(self):
        issue = {"service": "grafana", "label": "Grafana", "port": 3001, "kind": "copy", "key": "", "suggested": None}
        errors = io.StringIO()
        with mock.patch.object(port_plan.port_probe, "inspect_ports", return_value=[issue]), \
             mock.patch.object(port_plan.env_file, "load", return_value=[]), \
             mock.patch.object(port_plan.sys, "argv", ["port_plan.py", "/tmp", "/tmp/env"]), \
             contextlib.redirect_stderr(errors):
            self.assertEqual(port_plan.main(), 0)
        self.assertIn("WARNING: Grafana", errors.getvalue())

    def test_command_line_gives_native_ais_recovery_without_claiming_both_ports(self):
        issues = [
            {"service": "ais-catcher", "label": "AIS-catcher", "port": 8100,
             "kind": "duplicate", "key": "AIS_WEB_PORT", "suggested": None},
            {"service": "ais-catcher", "label": "AIS-catcher data", "port": 5011,
             "kind": "duplicate", "key": "AIS_TCP_PORT", "suggested": None},
        ]
        errors = io.StringIO()
        with mock.patch.object(port_plan.port_probe, "inspect_ports", return_value=issues), \
             mock.patch.object(port_plan.env_file, "load", return_value=[]), \
             mock.patch.object(port_plan.sys, "argv", ["port_plan.py", "/tmp", "/tmp/env"]), \
             contextlib.redirect_stderr(errors):
            self.assertEqual(port_plan.main(), 1)
        output = errors.getvalue()
        self.assertIn("Settings", output)
        self.assertIn("Enable AIS-catcher", output)
        self.assertIn("AIS_ENABLE=false", output)
        self.assertIn("retry", output)
        self.assertNotIn("both ports", output)
        self.assertEqual(output.count("Another copy may already be installed"), 1)

    def test_recovery_metadata_covers_toggleable_apps_core_apps_and_unknown_listeners(self):
        ais = port_plan.recovery_metadata("ais-catcher", "duplicate")
        self.assertEqual((ais["action"], ais["field"], ais["section"]), ("settings", "AIS_ENABLE", "AIS receiver"))
        node_red = port_plan.recovery_metadata("nodered", "duplicate")
        self.assertEqual((node_red["action"], node_red["field"], node_red["section"]), ("settings", "NODERED_ENABLE", "Services & ports"))
        signalk = port_plan.recovery_metadata("signalk", "duplicate")
        self.assertEqual((signalk["action"], signalk["field"]), ("settings", "SIGNALK_MODE"))
        self.assertEqual(port_plan.recovery_metadata("grafana", "duplicate")["action"], "apps")
        self.assertEqual(port_plan.recovery_metadata("grafana", "unknown")["action"], "inspect")
        self.assertEqual(port_plan.recovery_metadata("mystery", "duplicate")["action"], "inspect")
        self.assertIn("sudo ss -ltnp", port_plan.recovery_metadata("mystery", "unknown")["guidance"])


if __name__ == "__main__":
    unittest.main()
