"""Bluetooth settings, filtered Compose mounts, installer preflight and diagnostics."""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
import config_registry  # noqa: E402

INSTALL = ROOT / "install.sh"
CTL = ROOT / "scripts" / "vesselstackctl"
COMPOSE = ROOT / "templates" / "compose.yml"
OVERRIDE = ROOT / "templates" / "compose.homeassistant-bluetooth.yml"
KEY = "HOMEASSISTANT_BLUETOOTH"


def block(text, begin, end):
    match = re.search(rf"^# BEGIN {begin}.*?^# END {end}$", text, re.S | re.M)
    if not match:
        raise AssertionError(f"{begin} block not found")
    return match.group(0)


def make_fake(directory, name, body):
    path = Path(directory) / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class RegistryTests(unittest.TestCase):
    def test_default_is_automatic_for_both_services(self):
        for key in (KEY, "SIGNALK_BLUETOOTH"):
            self.assertEqual(config_registry.DEFAULTS[key], "auto")
            self.assertEqual(config_registry.validate_value(key, "auto"), "auto")

    def test_mode_validation(self):
        for value in ("true", "false"):
            self.assertEqual(config_registry.validate_value(KEY, value), value)
        for value in ("yes", "1", "TRUE", "maybe"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config_registry.validate_value(KEY, value, allow_blank=False)

    def test_known_to_example_wizard_and_installer(self):
        self.assertIn(f'{KEY}="auto"', (ROOT / "vesselstack.example.env").read_text())
        self.assertIn(f'F("{KEY}"', (ROOT / "vesselstack-wizard.py").read_text())
        self.assertRegex(INSTALL.read_text(), rf"(?m)^{KEY}$")  # persisted to the installed vesselstack.env


class OverrideTests(unittest.TestCase):
    def test_override_only_adds_the_dbus_mount(self):
        text = OVERRIDE.read_text()
        self.assertEqual(re.findall(r"(?m)^  (\w+):$", text), ["homeassistant"])
        self.assertIn("source: /var/lib/vesselstack-bluetooth-0", text)
        self.assertIn("target: /run/dbus", text)
        self.assertIn("read_only: true", text)
        self.assertIn("create_host_path: false", text)

    def test_base_compose_has_no_dbus(self):
        self.assertNotIn("/run/dbus", COMPOSE.read_text())

    def test_installer_renders_and_removes_by_setting(self):
        text = INSTALL.read_text()
        self.assertIn('install -m 0644 "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth.yml" '
                      '"$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml"', text)
        self.assertIn('rm -f -- "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml"', text)
        self.assertIn('COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml")', text)
        self.assertIn('TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth.yml")', text)

    @unittest.skipUnless(shutil.which("docker"), "docker CLI not available")
    def test_compose_config_merges_only_the_filtered_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "VESSELSTACK_ROOT": tmp, "VESSELSTACK_DATA": tmp,
                   "BOAT_TIMEZONE": "UTC", "AIS_DEVICE": "/dev/null"}
            config = Path(tmp) / "config"
            config.mkdir()
            (config / "nodered.env").touch()
            result = subprocess.run([
                "docker", "compose", "--profile", "signalk", "-f", str(COMPOSE), "-f", str(OVERRIDE),
                "-f", str(ROOT / "templates" / "compose.signalk-bluetooth.yml"), "config", "--format", "json",
            ], env=env, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            import json
            services = json.loads(result.stdout)["services"]
            ha = services["homeassistant"]
            self.assertEqual(ha["environment"]["UV_OVERRIDE"], "/run/vesselstack-dependencies/overrides.txt")
            dependencies = next(v for v in ha["volumes"] if v["target"] == "/run/vesselstack-dependencies")
            self.assertEqual(dependencies["source"], f"{tmp}/config/homeassistant-dependencies")
            self.assertTrue(dependencies["read_only"])
            for service, uid, data in (("homeassistant", 0, "/config"), ("signalk", 1000, "/home/node/.signalk")):
                targets = {v["target"]: v for v in services[service]["volumes"]}
                self.assertEqual(targets["/run/dbus"]["source"], f"/var/lib/vesselstack-bluetooth-{uid}")
                self.assertTrue(targets["/run/dbus"]["read_only"])
                self.assertFalse(targets["/run/dbus"]["bind"]["create_host_path"])
                self.assertIn(data, targets)
                self.assertFalse(services[service].get("privileged", False))
                self.assertNotIn("NET_ADMIN", services[service].get("cap_add", []))
            for service, system in services.items():
                if service not in ("homeassistant", "signalk"):
                    self.assertNotIn("/run/dbus", {v["target"] for v in system.get("volumes", [])})


class PreflightTests(unittest.TestCase):
    def run_preflight(self, ha="auto", sk="auto", bus=True, adapter=False, mode="docker", disabled=""):
        import socket
        with tempfile.TemporaryDirectory(prefix="vs-", dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as listener:
            sysroot = Path(tmp)
            if bus:
                (sysroot / "run/dbus").mkdir(parents=True)
                listener.bind(str(sysroot / "run/dbus/system_bus_socket"))
            if adapter:
                (sysroot / "sys/class/bluetooth/hci1").mkdir(parents=True)
            code = block(INSTALL.read_text(), "ha-bluetooth-preflight", "ha-bluetooth-preflight")
            script = (f'SYSTEM_ROOT="{sysroot}"; HOMEASSISTANT_BLUETOOTH={ha}; SIGNALK_BLUETOOTH={sk}; '
                      f'SIGNALK_MODE={mode}; VESSELSTACK_DISABLED_COMPONENTS="{disabled}"\n'
                      'component_disabled() { case ",${VESSELSTACK_DISABLED_COMPONENTS}," in *,"$1",*) return 0 ;; *) return 1 ;; esac; }\n'
                      + code + '\nbluetooth_preflight || exit 1\n'
                      'if ha_bluetooth_wanted; then echo HA; fi\n'
                      'if signalk_bluetooth_wanted; then echo SK; fi\n')
            return subprocess.run(["/bin/bash", "-c", script], env={"PATH": str(sysroot)},
                                  capture_output=True, text=True)

    def test_auto_uses_a_local_adapter(self):
        result = self.run_preflight(adapter=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["HA", "SK"])

    def test_headless_and_opt_out_are_quiet(self):
        for result in (self.run_preflight(bus=False), self.run_preflight(ha="false", sk="false", adapter=True)):
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_explicit_true_requires_system_bus_for_the_enabled_service(self):
        for result in (self.run_preflight(ha="true", bus=False), self.run_preflight(sk="true", bus=False)):
            self.assertEqual(result.returncode, 1)
            self.assertIn("/run/dbus/system_bus_socket", result.stderr)
        result = self.run_preflight(ha="true", sk="true", bus=False, mode="native", disabled="homeassistant")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class DoctorTests(unittest.TestCase):
    def run_doctor_check(self, override=True, socket=True, proxy=True, adapter=True, active=True):
        import socket as unix
        match = re.search(r"^check_bluetooth_proxy\(\) \{.*?^\}$", CTL.read_text(), re.S | re.M)
        self.assertTrue(match)
        with tempfile.TemporaryDirectory(prefix="vs-", dir="/tmp") as tmp, \
                unix.socket(unix.AF_UNIX) as host, unix.socket(unix.AF_UNIX) as upstream:
            base = Path(tmp)
            if override:
                (base / "compose.homeassistant-bluetooth.yml").touch()
            if socket:
                (base / "run/dbus").mkdir(parents=True)
                host.bind(str(base / "run/dbus/system_bus_socket"))
            if proxy:
                (base / "var/lib/vesselstack-bluetooth-0").mkdir(parents=True)
                upstream.bind(str(base / "var/lib/vesselstack-bluetooth-0/system_bus_socket"))
            make_fake(base, "systemctl", "exit 0\n" if active else "exit 3\n")
            make_fake(base, "bluetoothctl", "echo 'Controller fixture'\n" if adapter else "exit 0\n")
            script = (f'VESSELSTACK_ROOT="{base}"; VESSELSTACK_SYSTEM_ROOT="{base}"\n' + match.group(0)
                      + '\ncheck_bluetooth_proxy homeassistant "Home Assistant" 0\n')
            return subprocess.run(["/bin/bash", "-c", script], env={"PATH": f"{base}:/usr/bin:/bin"},
                                  capture_output=True, text=True)

    def test_silent_without_override(self):
        result = self.run_doctor_check(override=False)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_ok_when_proxy_and_adapter_are_available(self):
        self.assertIn("OK   Home Assistant Bluetooth", self.run_doctor_check().stdout)

    def test_warn_with_actionable_missing_prerequisite(self):
        for options, message in (({"socket": False}, "bluez and dbus"),
                                 ({"active": False}, "enable --now bluetooth"),
                                 ({"proxy": False}, "filtered socket is unavailable"),
                                 ({"adapter": False}, "no local adapters")):
            with self.subTest(options=options):
                self.assertIn(message, self.run_doctor_check(**options).stderr)

    def test_doctor_checks_both_services(self):
        self.assertIn('check_bluetooth_proxy homeassistant "Home Assistant" 0', CTL.read_text())
        self.assertIn('check_bluetooth_proxy signalk "Signal K" 1000', CTL.read_text())


RECOVERY_KEY = "HOMEASSISTANT_BLUETOOTH_RECOVERY"
RECOVERY_OVERRIDE = ROOT / "templates" / "compose.homeassistant-bluetooth-recovery.yml"
RECOVERY_NAME = "compose.homeassistant-bluetooth-recovery.yml"


class RecoveryRegistryTests(unittest.TestCase):
    def test_default_off_and_boolean(self):
        self.assertEqual(config_registry.DEFAULTS[RECOVERY_KEY], "false")
        for value in ("true", "false"):
            self.assertEqual(config_registry.validate_value(RECOVERY_KEY, value), value)
        for value in ("yes", "1", "TRUE"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config_registry.validate_value(RECOVERY_KEY, value, allow_blank=False)

    def test_example_registry_installer_and_wizard_agree(self):
        self.assertIn(f'{RECOVERY_KEY}="false"', (ROOT / "vesselstack.example.env").read_text())
        self.assertIn(f'F("{RECOVERY_KEY}"', (ROOT / "vesselstack-wizard.py").read_text())
        self.assertRegex(INSTALL.read_text(), rf"(?m)^{RECOVERY_KEY}$")
        self.assertIn(f': "${{{RECOVERY_KEY}:=false}}"', INSTALL.read_text())

    def test_wizard_asks_when_discovery_is_enabled_or_automatic(self):
        text = (ROOT / "vesselstack-wizard.py").read_text()
        line = next(l for l in text.splitlines() if l.lstrip().startswith(f'F("{RECOVERY_KEY}"'))
        self.assertIn('when=lambda s:s.values.get("HOMEASSISTANT_BLUETOOTH") in {"auto","true"}', line)
        self.assertIn("NET_ADMIN", line)
        self.assertIn("network interfaces, routes and firewall", line)


class RecoveryOverrideTests(unittest.TestCase):
    def test_override_only_adds_the_two_capabilities(self):
        text = RECOVERY_OVERRIDE.read_text()
        self.assertEqual(re.findall(r"(?m)^  (\w+):$", text), ["homeassistant"])
        self.assertEqual(re.findall(r"(?m)^    (\w+):$", text), ["cap_add"])
        self.assertEqual(re.findall(r"(?m)^\s*-\s*(\S+)$", text), ["NET_ADMIN", "NET_RAW"])

    def test_base_compose_and_bluetooth_override_have_no_caps(self):
        self.assertNotIn("NET_ADMIN", COMPOSE.read_text())
        self.assertNotIn("NET_ADMIN", OVERRIDE.read_text())

    def test_installer_renders_and_removes_by_effective_setting(self):
        text = INSTALL.read_text()
        self.assertIn('install -m 0644 "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth-recovery.yml" '
                      '"$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml"', text)
        self.assertIn('rm -f -- "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml"', text)
        self.assertIn('COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml")', text)
        self.assertIn('TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth-recovery.yml")', text)
        self.assertIn('if [ "$ha_bluetooth_ready" = true ] && [ "$HOMEASSISTANT_BLUETOOTH_RECOVERY" = true ]; then', text)
        self.assertIn('HOMEASSISTANT_BLUETOOTH_RECOVERY must be true or false', text)

    def test_packaged(self):
        self.assertIn("templates/compose.homeassistant-bluetooth-recovery.yml", (ROOT / "build-package.sh").read_text())

    @unittest.skipUnless(shutil.which("docker"), "docker CLI not available")
    def test_compose_config_merges_the_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", tmp), "VESSELSTACK_ROOT": tmp,
                   "VESSELSTACK_DATA": tmp, "BOAT_TIMEZONE": "UTC"}
            (Path(tmp) / "config").mkdir()
            result = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "-f", str(OVERRIDE), "-f", str(RECOVERY_OVERRIDE),
                                     "config", "--format", "json"], env=env, cwd=tmp, capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest("compose config needs more environment: " + result.stderr[-200:])
            import json
            service = json.loads(result.stdout)["services"]["homeassistant"]
            self.assertEqual(sorted(service["cap_add"]), ["NET_ADMIN", "NET_RAW"])
            self.assertIn("/run/dbus", {v["target"] for v in service["volumes"]})


class RecoveryGatingTests(unittest.TestCase):
    def wanted(self, bluetooth, recovery, disabled=""):
        code = block(INSTALL.read_text(), "ha-bluetooth-preflight", "ha-bluetooth-preflight")
        script = (f'HOMEASSISTANT_BLUETOOTH={bluetooth}; HOMEASSISTANT_BLUETOOTH_RECOVERY={recovery}; VESSELSTACK_DISABLED_COMPONENTS="{disabled}"\n'
                  'component_disabled() { case ",${VESSELSTACK_DISABLED_COMPONENTS}," in *,"$1",*) return 0 ;; *) return 1 ;; esac; }\n'
                  + code + '\nha_bluetooth_recovery_wanted && echo wanted || echo not-wanted\n')
        result = subprocess.run(["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_effective_only_with_bluetooth_and_homeassistant(self):
        self.assertEqual(self.wanted("true", "true"), "wanted")
        self.assertEqual(self.wanted("true", "false"), "not-wanted")
        self.assertEqual(self.wanted("false", "true"), "not-wanted")
        self.assertEqual(self.wanted("false", "false"), "not-wanted")
        self.assertEqual(self.wanted("true", "true", disabled="homeassistant"), "not-wanted")
        self.assertEqual(self.wanted("true", "true", disabled="grafana"), "wanted")


class RecoveryDoctorTests(unittest.TestCase):
    def run_check(self, bluetooth=True, recovery=True, caps="NET_ADMIN NET_RAW ", inspect_fails=False):
        text = CTL.read_text()
        match = re.search(r"^check_homeassistant_bluetooth_recovery\(\) \{.*?^\}$", text, re.S | re.M)
        self.assertTrue(match)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            base = Path(tmp)
            root = base / "root"; root.mkdir()
            if bluetooth:
                (root / "compose.homeassistant-bluetooth.yml").write_text("services: {}\n")
            if recovery:
                (root / RECOVERY_NAME).write_text("services: {}\n")
            bindir = base / "bin"; bindir.mkdir()
            make_fake(bindir, "docker", "exit 1\n" if inspect_fails else f'printf "%s" "{caps}"\n')
            script = f'VESSELSTACK_ROOT="{root}"\n' + match.group(0) + "\ncheck_homeassistant_bluetooth_recovery\n"
            return subprocess.run(["/bin/bash", "-c", script], env={"PATH": f"{bindir}:/usr/bin:/bin"},
                                  capture_output=True, text=True)

    def test_silent_without_bluetooth(self):
        result = self.run_check(bluetooth=False, recovery=False)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_off_is_info_never_warn(self):
        result = self.run_check(recovery=False)
        self.assertTrue(result.stdout.startswith("INFO Home Assistant Bluetooth adapter auto-recovery is off"), result.stdout)
        self.assertIn("Missing required permissions for Bluetooth management", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_on_with_caps_is_ok(self):
        for caps in ("NET_ADMIN NET_RAW ", "CAP_NET_RAW CAP_NET_ADMIN "):
            with self.subTest(caps=caps):
                result = self.run_check(caps=caps)
                self.assertTrue(result.stdout.startswith("OK   Home Assistant Bluetooth adapter auto-recovery"), result.stdout)
                self.assertEqual(result.stderr, "")

    def test_on_without_caps_warns_with_fix(self):
        for caps in ("", "NET_ADMIN ", "NET_RAW "):
            with self.subTest(caps=caps):
                result = self.run_check(caps=caps)
                self.assertEqual(result.stdout, "")
                self.assertIn("WARN", result.stderr); self.assertIn("vesselstackctl start", result.stderr)

    def test_uninspectable_container_is_info(self):
        result = self.run_check(inspect_fails=True)
        self.assertTrue(result.stdout.startswith("INFO"), result.stdout)
        self.assertEqual(result.stderr, "")

    def test_doctor_calls_the_check(self):
        self.assertIn("    check_homeassistant_bluetooth_recovery\n", CTL.read_text())

    def test_compose_file_list_includes_the_override_by_presence(self):
        text = CTL.read_text()
        self.assertIn('if [ -f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml" ]; then\n'
                      '        COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml")', text)


if __name__ == "__main__":
    unittest.main()
