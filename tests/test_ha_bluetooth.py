"""Opt-in Home Assistant Bluetooth: setting, compose override, installer preflight and doctor line."""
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
    def test_default_is_off(self):
        self.assertEqual(config_registry.DEFAULTS[KEY], "false")

    def test_boolean_validation(self):
        for value in ("true", "false"):
            self.assertEqual(config_registry.validate_value(KEY, value), value)
        for value in ("yes", "1", "TRUE", "maybe"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config_registry.validate_value(KEY, value, allow_blank=False)

    def test_known_to_example_wizard_and_installer(self):
        self.assertIn(f'{KEY}="false"', (ROOT / "vesselstack.example.env").read_text())
        self.assertIn(f'F("{KEY}"', (ROOT / "vesselstack-wizard.py").read_text())
        self.assertRegex(INSTALL.read_text(), rf"(?m)^{KEY}$")  # persisted to the installed vesselstack.env


class OverrideTests(unittest.TestCase):
    def test_override_only_adds_the_dbus_mount(self):
        text = OVERRIDE.read_text()
        self.assertEqual(re.findall(r"(?m)^  (\w+):$", text), ["homeassistant"])
        self.assertEqual(re.findall(r"(?m)^\s*-\s*(\S+)$", text), ["/run/dbus:/run/dbus:ro"])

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
    def test_compose_config_merges_the_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", tmp), "VESSELSTACK_ROOT": tmp,
                   "VESSELSTACK_DATA": tmp, "BOAT_TIMEZONE": "UTC"}
            (Path(tmp) / "config").mkdir()
            result = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "-f", str(OVERRIDE), "config",
                                     "--format", "json"], env=env, cwd=tmp, capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest("compose config needs more environment: " + result.stderr[-200:])
            import json
            volumes = json.loads(result.stdout)["services"]["homeassistant"]["volumes"]
            targets = {v["target"]: v for v in volumes}
            self.assertIn("/run/dbus", targets)
            self.assertTrue(targets["/run/dbus"]["read_only"])
            self.assertIn("/config", targets)


class PreflightTests(unittest.TestCase):
    def run_preflight(self, enabled, socket=True, active=True, disabled=""):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:  # short path: AF_UNIX limit
            base = Path(tmp)
            sysroot = base / "s"
            (sysroot / "run/dbus").mkdir(parents=True)
            if socket:
                import socket as sk
                s = sk.socket(sk.AF_UNIX)
                s.bind(str(sysroot / "run/dbus/system_bus_socket"))
            bindir = base / "bin"
            bindir.mkdir()
            make_fake(bindir, "systemctl", "exit 0\n" if active else "exit 3\n")
            code = block(INSTALL.read_text(), "ha-bluetooth-preflight", "ha-bluetooth-preflight")
            script = (f'SYSTEM_ROOT="{sysroot}"; HOMEASSISTANT_BLUETOOTH={enabled}; VESSELSTACK_DISABLED_COMPONENTS="{disabled}"\n'
                      'component_disabled() { case ",${VESSELSTACK_DISABLED_COMPONENTS}," in *,"$1",*) return 0 ;; *) return 1 ;; esac; }\n'
                      + code + "\nha_bluetooth_preflight; echo rc=$?\nha_bluetooth_wanted && echo wanted || echo not-wanted\n")
            return subprocess.run(["/bin/bash", "-c", script], env={"PATH": f"{bindir}:/usr/bin:/bin"},
                                  capture_output=True, text=True)

    def test_off_does_nothing(self):
        result = self.run_preflight("false", socket=False, active=False)
        self.assertIn("rc=0", result.stdout); self.assertIn("not-wanted", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_missing_socket_fails_clearly(self):
        result = self.run_preflight("true", socket=False)
        self.assertIn("rc=1", result.stdout)
        self.assertIn("install bluez/dbus or set HOMEASSISTANT_BLUETOOTH=false", result.stderr)

    def test_inactive_bluetooth_only_warns(self):
        result = self.run_preflight("true", active=False)
        self.assertIn("rc=0", result.stdout); self.assertIn("wanted", result.stdout)
        self.assertIn("WARN: bluetooth.service is not active", result.stderr)

    def test_all_good_is_quiet(self):
        result = self.run_preflight("true")
        self.assertIn("rc=0", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_disabled_homeassistant_skips_everything(self):
        result = self.run_preflight("true", socket=False, active=False, disabled="homeassistant")
        self.assertIn("rc=0", result.stdout); self.assertIn("not-wanted", result.stdout)
        self.assertEqual(result.stderr, "")


class DoctorTests(unittest.TestCase):
    def run_doctor_check(self, override=True, socket=True, active=True):
        text = CTL.read_text()
        match = re.search(r"^check_homeassistant_bluetooth\(\) \{.*?^\}$", text, re.S | re.M)
        self.assertTrue(match)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:  # short path: AF_UNIX limit
            base = Path(tmp)
            root = base / "root"; root.mkdir()
            if override:
                (root / "compose.homeassistant-bluetooth.yml").write_text("services: {}\n")
            sysroot = base / "s"; (sysroot / "run/dbus").mkdir(parents=True)
            if socket:
                import socket as sk
                s = sk.socket(sk.AF_UNIX); s.bind(str(sysroot / "run/dbus/system_bus_socket"))
            bindir = base / "bin"; bindir.mkdir()
            make_fake(bindir, "systemctl", "exit 0\n" if active else "exit 3\n")
            script = f'VESSELSTACK_ROOT="{root}"; VESSELSTACK_SYSTEM_ROOT="{sysroot}"\n' + match.group(0) + "\ncheck_homeassistant_bluetooth\n"
            return subprocess.run(["/bin/bash", "-c", script], env={"PATH": f"{bindir}:/usr/bin:/bin"},
                                  capture_output=True, text=True)

    def test_silent_without_override(self):
        result = self.run_doctor_check(override=False, socket=False, active=False)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_ok(self):
        result = self.run_doctor_check()
        self.assertTrue(result.stdout.startswith("OK   Home Assistant Bluetooth"), result.stdout)

    def test_warn_no_socket(self):
        result = self.run_doctor_check(socket=False)
        self.assertIn("WARN", result.stderr); self.assertIn("bluez", result.stderr)

    def test_warn_inactive(self):
        result = self.run_doctor_check(active=False)
        self.assertIn("WARN", result.stderr); self.assertIn("systemctl enable --now bluetooth", result.stderr)

    def test_doctor_calls_the_check(self):
        self.assertIn("    check_homeassistant_bluetooth\n", CTL.read_text())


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

    def test_wizard_asks_only_after_bluetooth_yes(self):
        text = (ROOT / "vesselstack-wizard.py").read_text()
        line = next(l for l in text.splitlines() if l.lstrip().startswith(f'F("{RECOVERY_KEY}"'))
        self.assertIn('when=lambda s:s.values.get("HOMEASSISTANT_BLUETOOTH")=="true"', line)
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
        self.assertIn("if ha_bluetooth_recovery_wanted; then", text)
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
