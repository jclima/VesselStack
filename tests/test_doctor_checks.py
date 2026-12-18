"""doctor checks added in the review: Docker Engine version, partial alert delivery, InfluxDB read token.

Each check function is extracted from scripts/vesselstackctl and run on its own with a stub docker, so this
works on any bash (the full doctor needs Linux; tests/test-lifecycle.sh runs it there).
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"


def extract(name):
    text = CONTROLLER.read_text()
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in {CONTROLLER}")
    return match.group(0)


class DoctorCheckTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.fakebin = self.base / "bin"
        self.fakebin.mkdir()
        self.data = self.base / "data"
        (self.data / "alerts").mkdir(parents=True)

    def run_check(self, name, env=None, docker_version=None):
        docker = self.fakebin / "docker"
        if docker_version is None:
            docker.write_text("#!/bin/sh\nexit 1\n")
        else:
            docker.write_text(f"#!/bin/sh\necho '{docker_version}'\n")
        docker.chmod(0o755)
        script = extract(name) + f"\n{name}\n"
        full_env = dict(os.environ, PATH=f"{self.fakebin}:{os.environ['PATH']}",
                        VESSELSTACK_DATA=str(self.data), VESSELSTACK_ROOT=str(self.base / "root"),
                        ENV_FILE="/opt/vesselstack/config/vesselstack.env")
        full_env.pop("INFLUXDB_READ_TOKEN", None)
        full_env.pop("VESSELSTACK_DISABLED_COMPONENTS", None)
        full_env.update(env or {})
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full_env, timeout=30)

    # Docker Engine version
    def test_old_docker_warns(self):
        r = self.run_check("check_docker_engine_version", docker_version="27.5.1")
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN Docker Engine 27.5.1 is older than 28", r.stderr)

    def test_current_docker_is_ok(self):
        r = self.run_check("check_docker_engine_version", docker_version="28.0.4")
        self.assertNotIn("WARN", r.stderr)
        self.assertIn("OK   Docker Engine 28.0.4", r.stdout)

    def test_unknown_docker_version_says_nothing(self):
        for version in (None, "", "dev-build"):
            r = self.run_check("check_docker_engine_version", docker_version=version)
            self.assertEqual(r.returncode, 0)
            self.assertEqual((r.stdout, r.stderr), ("", ""), version)

    def run_secure_access(self, *, gateway_active=True, guard_active=True, secure=True, mode="docker"):
        sysroot = self.base / "secure-system"
        cert = sysroot / "etc/vesselstack-gateway/ca.crt"
        cert.parent.mkdir(parents=True, exist_ok=True)
        cert.write_text("fictional private CA\n")
        systemctl = self.fakebin / "systemctl"
        systemctl.write_text("#!/bin/sh\nif [ \"$1\" = is-active ]; then\n  case \"$3\" in\n    vesselstack-gateway.service) "
                             + ("exit 0" if gateway_active else "exit 1") + " ;;\n    vesselstack-secure-signalk.service) "
                             + ("exit 0" if guard_active else "exit 1") + " ;;\n  esac\nfi\nexit 1\n")
        systemctl.chmod(0o755)
        nft = self.fakebin / "nft"
        nft.write_text("#!/bin/sh\nprintf '%s\\n' 'table inet vesselstack_signalk { tcp dport 8123 drop; "
                       + ("tcp dport 3000 drop; " if guard_active else "") + "}'\n")
        nft.chmod(0o755)
        curl = self.fakebin / "curl"
        curl.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$CURL_LOG\"\nprintf '200'\n")
        curl.chmod(0o755)
        log = self.base / "curl.log"
        env = {"SYSTEM_ROOT": str(sysroot), "SECURE_APP_ACCESS": "true" if secure else "false",
               "SECURE_APP_BIND": "192.0.2.20", "SECURE_APP_PREFIX": "helm", "SIGNALK_MODE": mode,
               "CURL_LOG": str(log)}
        script = extract("check_secure_app_access") + "\ncheck_secure_app_access\n"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env=dict(os.environ, PATH=f"{self.fakebin}:{os.environ['PATH']}", **env), timeout=30), log

    def test_secure_access_off_is_quiet(self):
        result, log = self.run_secure_access(secure=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertFalse(log.exists())

    def test_secure_access_gateway_failure_fails_doctor(self):
        result, _ = self.run_secure_access(gateway_active=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gateway.service is not active", result.stderr)

    def test_secure_access_verifies_panel_and_favicon_with_sni_and_guard(self):
        result, log = self.run_secure_access()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK   Secure app access gateway is active", result.stdout)
        requests = log.read_text()
        self.assertIn("--cacert", requests)
        self.assertIn("--resolve helm.local:9443:192.0.2.20", requests)
        self.assertIn("https://helm.local:9443/favicon.svg", requests)

    def test_secure_access_guard_failure_fails_for_managed_signal_k(self):
        result, _ = self.run_secure_access(guard_active=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("owned Signal K port guard", result.stderr)

    # Alerts: partial delivery
    def write_state(self, last_send):
        (self.data / "alerts/state.json").write_text(json.dumps({"last_send": last_send}))

    def test_partial_delivery_warns(self):
        self.write_state({"ok": True, "chats": {"a": {"ok": True}, "b": {"ok": False}}})
        r = self.run_check("check_alerts_partial_delivery")
        self.assertIn("WARN the last alert reached only some Telegram chats: 1 of 2 chats failed", r.stderr)

    def test_full_delivery_and_total_failure_and_bad_state_are_quiet(self):
        for state in ({"ok": True, "chats": {"a": {"ok": True}}},
                      {"ok": False, "chats": {"a": {"ok": False}}}, None):
            if state is None:
                (self.data / "alerts/state.json").write_text("not json")
            else:
                self.write_state(state)
            r = self.run_check("check_alerts_partial_delivery")
            self.assertEqual((r.returncode, r.stderr), (0, ""), state)

    def test_missing_state_is_quiet(self):
        r = self.run_check("check_alerts_partial_delivery")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    # InfluxDB read token
    def test_missing_read_token_warns(self):
        r = self.run_check("check_influx_read_token")
        self.assertIn("has no INFLUXDB_READ_TOKEN: Grafana, Boat Chat and alerts cannot read InfluxDB", r.stderr)
        self.assertIn("re-run the installer or sudo vesselstackctl update once InfluxDB is healthy", r.stderr)

    def test_read_token_present_or_influx_disabled_is_quiet(self):
        for env in ({"INFLUXDB_READ_TOKEN": "x"}, {"VESSELSTACK_DISABLED_COMPONENTS": "grafana,influxdb"}):
            r = self.run_check("check_influx_read_token", env=env)
            self.assertEqual(r.stderr, "", env)

    def write_fallback_marker(self):
        marker = self.base / "root/config/.influx-read-token-fallback"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("read-only InfluxDB token could not be created; the admin token is in use\n")
        return marker

    def test_fallback_marker_warns_even_with_the_key_set(self):
        marker = self.write_fallback_marker()
        r = self.run_check("check_influx_read_token", env={"INFLUXDB_READ_TOKEN": "admin-token-copy"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN read-only InfluxDB token could not be created; the admin token is in use", r.stderr)
        self.assertIn(str(marker), r.stderr)
        self.assertIn("vesselstackctl update", r.stderr)
        self.assertNotIn("admin-token-copy", r.stderr + r.stdout)
        self.assertEqual(1, r.stderr.count("WARN"))

    def test_fallback_marker_is_quiet_when_influx_is_disabled(self):
        self.write_fallback_marker()
        r = self.run_check("check_influx_read_token", env={"VESSELSTACK_DISABLED_COMPONENTS": "influxdb"})
        self.assertEqual(r.stderr, "")

    def test_doctor_runs_the_checks(self):
        body = extract("doctor_stack")
        for name in ("check_docker_engine_version", "check_influx_read_token", "check_alerts",
                     "check_firstrun_accounts", "check_signalk_data doctor"):
            self.assertIn(name, body)
        self.assertIn("check_alerts_partial_delivery", extract("check_alerts"))

    # Hardware watchdog: a device whose reported maximum timeout the installer rejects.
    def watchdog_doctor(self, max_timeout):
        sysroot = self.base / "sysroot"
        (sysroot / "dev").mkdir(parents=True, exist_ok=True)
        (sysroot / "dev/watchdog").write_text("")
        (sysroot / "proc/device-tree").mkdir(parents=True, exist_ok=True)
        (sysroot / "proc/device-tree/model").write_text("Raspberry Pi 4 Model B Rev 1.5\0")
        wd = sysroot / "sys/class/watchdog/watchdog0"
        wd.mkdir(parents=True, exist_ok=True)
        if max_timeout is not None:
            (wd / "max_timeout").write_text(f"{max_timeout}\n")
        systemctl = self.fakebin / "systemctl"
        systemctl.write_text("#!/bin/sh\nexit 1\n")
        systemctl.chmod(0o755)
        return self.run_check("check_watchdog", env={"SYSTEM_ROOT": str(sysroot), "VESSELSTACK_WATCHDOG": "auto"})

    def test_watchdog_short_max_timeout_does_not_say_rerun_installer(self):
        for value in (1, 5):
            r = self.watchdog_doctor(value)
            self.assertEqual(r.returncode, 0)
            self.assertIn(f"WARN the hardware watchdog is not usable on this board/kernel: it reports a maximum "
                          f"timeout of {value}s", r.stderr)
            self.assertIn("bcm2835_wdt; ls /dev/watchdog*", r.stderr)
            self.assertNotIn("rerun the installer (VESSELSTACK_WATCHDOG", r.stderr)

    def test_watchdog_zero_max_timeout_is_unknown_not_unusable(self):
        r = self.watchdog_doctor(0)
        self.assertEqual(r.returncode, 0)
        self.assertIn("reported no positive maximum timeout", r.stderr)
        self.assertNotIn("not usable on this board/kernel", r.stderr)

    def test_active_watchdog_without_vesselstack_dropin_is_reported(self):
        sysroot = self.base / "active-system"
        (sysroot / "dev").mkdir(parents=True)
        (sysroot / "dev/watchdog").write_text("")
        wd = sysroot / "sys/class/watchdog/watchdog0"
        wd.mkdir(parents=True)
        (wd / "state").write_text("active\n")
        (wd / "max_timeout").write_text("0\n")
        systemctl = self.fakebin / "systemctl"
        systemctl.write_text("#!/bin/sh\nexit 1\n")
        systemctl.chmod(0o755)
        r = self.run_check("check_watchdog", env={"SYSTEM_ROOT": str(sysroot), "VESSELSTACK_WATCHDOG": "false"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("kernel reports hardware watchdog active", r.stdout)
        self.assertIn("ownership is not known", r.stdout)

    def test_active_watchdog_reports_only_positive_kernel_timeout(self):
        sysroot = self.base / "active-timeout-system"
        (sysroot / "dev").mkdir(parents=True)
        (sysroot / "dev/watchdog").write_text("")
        wd = sysroot / "sys/class/watchdog/watchdog0"
        wd.mkdir(parents=True)
        (wd / "state").write_text("active\n")
        (wd / "timeout").write_text("60\n")
        systemctl = self.fakebin / "systemctl"
        systemctl.write_text("#!/bin/sh\nexit 1\n")
        systemctl.chmod(0o755)
        r = self.run_check("check_watchdog", env={"SYSTEM_ROOT": str(sysroot), "VESSELSTACK_WATCHDOG": "false"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("kernel timeout 60s", r.stdout)

    def test_watchdog_usable_but_not_enabled_says_rerun_installer(self):
        for value in (15, None):
            r = self.watchdog_doctor(value)
            self.assertIn("WARN a hardware watchdog device exists but VesselStack has not enabled it", r.stderr)
            self.assertIn("Fix: rerun the installer (VESSELSTACK_WATCHDOG=auto)", r.stderr)


INSTALLER = ROOT / "install.sh"


def extract_from(path, name):
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), path.read_text(), re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in {path}")
    return match.group(0)


class ManualStopFlagTests(unittest.TestCase):
    """Docker's HasBeenManuallyStopped mark (set by any docker kill) blocks autostart at boot."""

    IDS = {"vesselstack-mosquitto": "a" * 64, "vesselstack-grafana": "b" * 64,
           "vesselstack-influxdb": "c" * 64, "vesselstack-homepage": "d" * 64, "other-app": "e" * 64}

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.droot = self.base / "docker"
        self.log = self.base / "docker.log"
        fakebin = self.base / "bin"
        fakebin.mkdir()
        inspect_cases = "".join(f"        {n}) echo /{n} {i} ;;\n" for n, i in self.IDS.items())
        docker = fakebin / "docker"
        docker.write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE_LOG"\n'
            'case "$1" in\n'
            '  info) echo "$FAKE_DROOT" ;;\n'
            '  ps) printf "%s\\n" ' + " ".join(self.IDS) + ' ;;\n'
            '  inspect) shift 3; for n in "$@"; do case "$n" in\n' + inspect_cases + '      esac; done ;;\n'
            '  restart) exit "${FAKE_RESTART_RC:-0}" ;;\n'
            'esac\n')
        docker.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}", FAKE_LOG=str(self.log),
                        FAKE_DROOT=str(self.droot))

    def config(self, name, content):
        d = self.droot / "containers" / self.IDS[name]
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.v2.json").write_text(content if isinstance(content, str) else json.dumps(content))

    def run_fn(self, call, *names, env=None):
        script = "".join(extract(n) for n in ("manual_stop_flagged_containers", *names)) + f"\n{call}\n"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env=dict(self.env, **(env or {})), timeout=30)

    def fixtures(self):
        self.config("vesselstack-mosquitto", {"HasBeenManuallyStopped": True, "State": {"Running": True}})
        self.config("vesselstack-grafana", {"HasBeenManuallyStopped": False})
        self.config("vesselstack-influxdb", "not json{")
        # vesselstack-homepage: no config.v2.json at all; other-app: flagged but not ours.
        self.config("other-app", {"HasBeenManuallyStopped": True})

    def test_reader_reports_only_flagged_vesselstack_containers(self):
        self.fixtures()
        r = self.run_fn("manual_stop_flagged_containers")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["vesselstack-mosquitto"])

    def test_reader_is_quiet_without_docker_root(self):
        r = self.run_fn("manual_stop_flagged_containers", env={"FAKE_DROOT": str(self.base / "missing")})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_repair_restarts_only_flagged_running_containers(self):
        self.fixtures()
        r = self.run_fn("repair_manual_stop_flags", "repair_manual_stop_flags")
        self.assertEqual(r.returncode, 0, r.stderr)
        restarts = [l for l in self.log.read_text().splitlines() if l.startswith("restart")]
        self.assertEqual(restarts, ["restart vesselstack-mosquitto"])
        self.assertIn("NOTE: Docker had marked vesselstack-mosquitto as manually stopped", r.stderr)

    def test_repair_does_nothing_when_no_flag(self):
        self.config("vesselstack-mosquitto", {"HasBeenManuallyStopped": False})
        r = self.run_fn("repair_manual_stop_flags", "repair_manual_stop_flags")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertNotIn("restart", self.log.read_text())

    def test_repair_failure_is_not_fatal(self):
        self.fixtures()
        r = self.run_fn("repair_manual_stop_flags", "repair_manual_stop_flags", env={"FAKE_RESTART_RC": "1"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN: could not restart vesselstack-mosquitto", r.stderr)

    def test_doctor_line(self):
        self.fixtures()
        r = self.run_fn("check_manual_stop_flags", "check_manual_stop_flags")
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN Docker marked vesselstack-mosquitto as manually stopped", r.stderr)
        self.assertIn("Fix: sudo vesselstackctl start", r.stderr)
        self.config("vesselstack-mosquitto", {"HasBeenManuallyStopped": False})
        r = self.run_fn("check_manual_stop_flags", "check_manual_stop_flags")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_wired_into_start_resume_doctor_and_installer(self):
        self.assertIn("check_manual_stop_flags", extract("doctor_stack"))
        self.assertIn("repair_manual_stop_flags", extract("start_stack"))
        self.assertIn("repair_manual_stop_flags", extract("start_recorded_stack"))
        self.assertIn("\n    repair_manual_stop_flags\n", INSTALLER.read_text())
        for name in ("manual_stop_flagged_containers", "repair_manual_stop_flags"):
            self.assertEqual(extract_from(INSTALLER, name), extract(name), f"{name} differs in install.sh")


if __name__ == "__main__":
    unittest.main()
