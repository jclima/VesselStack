"""vesselstackctl status: a timer component whose service keeps failing is not reported healthy.

status_unit() and timer_service_failed() are extracted from scripts/vesselstackctl and run under the
bash on PATH (bash 3.2 on macOS is enough) with a fake systemctl that records every call, so the
check is also shown to stay read-only (only is-active and show).
"""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"

FAKE_SYSTEMCTL = r'''#!/bin/bash
echo "$*" >> "$CALLS"
case $1 in
    is-active) [ "${ACTIVE:-yes}" = yes ] ;;
    show) printf 'Result=%s\nActiveState=%s\n' "${RESULT:-success}" "${STATE:-inactive}" ;;
    *) exit 3 ;;
esac
'''


def extract(*names):
    text = CONTROLLER.read_text()
    out = []
    for name in names:
        match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
        if not match:
            raise AssertionError(f"{name} not found in vesselstackctl")
        out.append(match.group(0))
    return "\n".join(out)


class StatusTimerUnitTest(unittest.TestCase):
    def run_status(self, unit, **env):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "systemctl"
            fake.write_text(FAKE_SYSTEMCTL)
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            calls = Path(tmp) / "calls"
            script = extract("status_unit", "timer_service_failed") + f'\nstatus_unit Label {unit}\n'
            full_env = {"PATH": f"{tmp}:/usr/bin:/bin", "CALLS": str(calls), **env}
            result = subprocess.run(["bash", "-c", script], env=full_env, capture_output=True, text=True, timeout=30)
            recorded = calls.read_text().splitlines() if calls.exists() else []
        for call in recorded:
            self.assertRegex(call, r"^(is-active|show) ", "status must stay read-only")
        return result, recorded

    def test_timer_with_successful_service_is_healthy(self):
        result, calls = self.run_status("vesselstack-telemetry-indexer.timer")
        self.assertEqual(result.returncode, 0)
        self.assertIn("healthy", result.stdout)
        self.assertIn("show -p Result -p ActiveState -- vesselstack-telemetry-indexer.service", calls)

    def test_timer_with_failed_result_needs_attention(self):
        result, _ = self.run_status("vesselstack-telemetry-sample.timer", RESULT="exit-code", STATE="inactive")
        self.assertEqual(result.returncode, 0)
        self.assertIn("attention", result.stdout)
        self.assertNotIn("healthy", result.stdout)
        self.assertIn("WARN", result.stderr)
        self.assertIn("vesselstack-telemetry-sample.service", result.stderr)
        self.assertIn("exit-code", result.stderr)

    def test_timer_with_failed_active_state_needs_attention(self):
        result, _ = self.run_status("vesselstack-alerts.timer", RESULT="success", STATE="failed")
        self.assertIn("attention", result.stdout)

    def test_service_waiting_to_retry_is_not_reported_as_failed(self):
        # Restart=on-failure keeps the failed attempt's Result while the unit waits as activating (auto-restart).
        result, _ = self.run_status("vesselstack-telemetry-sample.timer", RESULT="exit-code", STATE="activating")
        self.assertEqual(result.returncode, 0)
        self.assertIn("healthy", result.stdout)
        self.assertNotIn("attention", result.stdout)
        self.assertNotIn("WARN", result.stderr)

    def test_service_that_gave_up_retrying_needs_attention(self):
        # When an automatic restart hits StartLimitBurst, systemd leaves Result=exit-code (the last attempt's
        # result), not start-limit-hit, with ActiveState=failed; only a manual start reports start-limit-hit.
        for result_value in ("exit-code", "start-limit-hit"):
            result, _ = self.run_status("vesselstack-telemetry-sample.timer", RESULT=result_value, STATE="failed")
            self.assertIn("attention", result.stdout, result_value)

    def test_plain_service_is_not_checked_as_a_timer(self):
        result, calls = self.run_status("vesselstack-chat.service", RESULT="exit-code", STATE="failed")
        self.assertIn("healthy", result.stdout)
        self.assertFalse([c for c in calls if c.startswith("show ")])

    def test_inactive_timer_is_unhealthy(self):
        result, _ = self.run_status("vesselstack-telemetry-indexer.timer", ACTIVE="no")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unhealthy", result.stdout)


def unit_directives(text, section):
    block = re.search(r"^\[%s\]\n(.*?)(?=^\[|\Z)" % section, text, re.S | re.M).group(1)
    return dict(line.split("=", 1) for line in block.splitlines() if line and not line.startswith("#"))


class TelemetrySampleUnitTest(unittest.TestCase):
    def test_sample_retries_then_gives_up_within_the_timer_cadence(self):
        text = (ROOT / "systemd/vesselstack-telemetry-sample.service.in").read_text()
        unit = unit_directives(text, "Unit")
        service = unit_directives(text, "Service")
        timer = unit_directives((ROOT / "systemd/vesselstack-telemetry-sample.timer.in").read_text(), "Timer")
        self.assertEqual(service["Type"], "oneshot")
        self.assertEqual(service["Restart"], "on-failure")
        self.assertEqual(service["RestartSec"], "30s")
        self.assertEqual(unit["StartLimitIntervalSec"], "300")
        self.assertEqual(unit["StartLimitBurst"], "4")
        # The retries (burst - 1, RestartSec apart) end well inside the start-limit window, and the window is no
        # longer than the timer's interval, so the next timer run can start the unit again.
        self.assertLess((int(unit["StartLimitBurst"]) - 1) * 30, int(unit["StartLimitIntervalSec"]))
        self.assertEqual(timer["OnUnitInactiveSec"], "5min")
        self.assertLessEqual(int(unit["StartLimitIntervalSec"]), 5 * 60)
        self.assertNotIn("RemainAfterExit", service)  # a lingering active unit would stop the timer


class ControlPanelUnitTest(unittest.TestCase):
    def test_panel_keeps_systemd_root_defaults_and_hardening(self):
        text = (ROOT / "systemd/vesselstack-control-panel.service.in").read_text().replace(
            "@VESSELSTACK_ROOT@", "/opt/vesselstack"
        )
        service = unit_directives(text, "Service")
        self.assertIn("Environment=HOME=%h LOGNAME=%u SHELL=%s USER=%u\n", text)
        self.assertNotIn("User", service)  # implicit root preserves CAP_SETUID for the Boat Chat helper
        self.assertEqual(service["Group"], "root")
        self.assertNotIn("CapabilityBoundingSet", service)
        self.assertNotIn("AmbientCapabilities", service)
        for key, value in {
            "NoNewPrivileges": "true",
            "PrivateTmp": "true",
            "ProtectHome": "read-only",
            "ProtectKernelModules": "true",
            "ProtectKernelTunables": "true",
            "ProtectControlGroups": "true",
            "RestrictSUIDSGID": "true",
            "LockPersonality": "true",
            "RestrictAddressFamilies": "AF_UNIX AF_INET AF_INET6 AF_NETLINK",
            "UMask": "0077",
        }.items():
            self.assertEqual(service[key], value)


if __name__ == "__main__":
    unittest.main()
