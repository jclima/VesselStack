"""Lifecycle commands keep a CAN interface that an external Signal K server reads undisturbed.

With SIGNALK_MODE=existing the Signal K server that reads SOCKETCAN_INTERFACE is not VesselStack's. Stopping
vesselstack-socketcan.service runs its ExecStop (ip link set ... down on releases up to 0.22.1), and a server that
loses the interface under it may never read it again. So stop_stack (used by stop, restart, backup, the backup of an
update, restore and uninstall) must not stop the unit in that mode, and uninstall only disables it. The managed modes
stop their own Signal K first and keep stopping the unit. The functions run from scripts/vesselstackctl against a
logging systemctl stub; nothing real is started or stopped.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = (ROOT / "scripts/vesselstackctl").read_text()
UNIT = "vesselstack-socketcan.service"


def function(name):
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", CTL, re.M | re.S)
    # A missing function is left undefined, so a test that calls it fails with "command not found".
    return found.group() if found else ""


class CanLifecycleTests(unittest.TestCase):
    def run_shell(self, body, *, mode, socketcan="true", unit_file=True):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        systemd = base / "etc/systemd/system"
        systemd.mkdir(parents=True)
        if unit_file:
            (systemd / UNIT).write_text("[Unit]\n")
        log = base / "calls.log"
        script = (
            "set -euo pipefail\n"
            f'LOG="{log}"\nSYSTEMD_DIR="{systemd}"\nVESSELSTACK_DATA="{base}/no-data"\n'
            f"SIGNALK_MODE={mode}\nSOCKETCAN_ENABLE={socketcan}\nSOCKETCAN_INTERFACE=can0\n"
            "AGENT_UNIT=vesselstack-agent-write.service\n"
            'systemctl() { printf "systemctl %s\\n" "$*" >> "$LOG"; case "$1" in show) echo loaded ;; esac; return 0; }\n'
            'fake_compose() { printf "compose %s\\n" "$*" >> "$LOG"; }\nCOMPOSE=(fake_compose)\n'
            "agent_write_warn_unconfirmed() { :; }\nvs_addon_group() { :; }\n"
            + "".join(function(n) for n in ("stop_unit_if_present", "stop_telemetry", "stop_stack",
                                            "socketcan_left_up_note", "uninstall_disable", "uninstall_socketcan"))
            + body
        )
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def socketcan_calls(self, calls):
        return [c for c in calls if UNIT in c and not c.startswith("systemctl show ")]

    def test_stop_stack_leaves_the_can_interface_of_an_external_signal_k_alone(self):
        # The regression: stop, restart and every backup (nightly ones and the one an update takes) took the
        # interface down under an external Signal K server, whose NMEA 2000 data then stayed gone for days.
        result, calls = self.run_shell("stop_stack\n", mode="existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.socketcan_calls(calls), [])
        self.assertIn("compose down", calls)  # the rest of the stack still stops

    def test_stop_stack_in_managed_modes_still_stops_socketcan_after_signal_k(self):
        for mode in ("docker", "native"):
            result, calls = self.run_shell("stop_stack\n", mode=mode)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"systemctl stop {UNIT}", calls, mode)
            self.assertGreater(calls.index(f"systemctl stop {UNIT}"), calls.index("compose down"), mode)
            if mode == "native":
                self.assertLess(calls.index("systemctl stop vesselstack-signalk.service"),
                                calls.index(f"systemctl stop {UNIT}"))

    def test_stop_stack_with_socketcan_off_touches_nothing(self):
        for mode in ("existing", "docker"):
            result, calls = self.run_shell("stop_stack\n", mode=mode, socketcan="false")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.socketcan_calls(calls), [], mode)

    def test_explicit_stop_says_the_interface_was_left_up(self):
        result, _ = self.run_shell("stop_stack\nsocketcan_left_up_note\n", mode="existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("can0", result.stderr)
        self.assertIn("left up", result.stderr)
        self.assertIn("sudo systemctl stop vesselstack-socketcan.service", result.stderr)
        for mode, socketcan in (("docker", "true"), ("existing", "false")):
            result, _ = self.run_shell("socketcan_left_up_note\n", mode=mode, socketcan=socketcan)
            self.assertEqual(result.stderr, "", (mode, socketcan))

    def test_uninstall_in_existing_mode_disables_without_stopping(self):
        result, calls = self.run_shell("uninstall_socketcan\n", mode="existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.socketcan_calls(calls), [f"systemctl disable {UNIT}"])
        self.assertIn("left up", result.stderr)
        self.assertIn("sudo ip link set can0 down", result.stderr)

    def test_uninstall_in_managed_modes_still_stops_the_unit(self):
        result, calls = self.run_shell("uninstall_socketcan\n", mode="docker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.socketcan_calls(calls), [f"systemctl disable --now {UNIT}"])

    def test_uninstall_without_the_unit_is_silent(self):
        for mode in ("existing", "native"):
            result, calls = self.run_shell("uninstall_socketcan\n", mode=mode, unit_file=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.socketcan_calls(calls), [], mode)
            self.assertEqual(result.stderr, "", mode)

    def test_every_stop_path_goes_through_stop_stack(self):
        # stop, restart, backup and uninstall all stop the stack through stop_stack (restore runs `stop` through a
        # controller), so the guard above covers them; uninstall then goes through uninstall_socketcan. No other code
        # names the SocketCAN unit in a stop (the restore removal of a unit the restored release does not have
        # stops it by variable, and with the unit of this release that never takes an existing-mode link down).
        stops = [line.strip() for line in CTL.splitlines()
                 if re.search(r"(systemctl (stop|restart|disable --now)|stop_unit_if_present|uninstall_disable --now)"
                              r"[^\n]*vesselstack-socketcan", line) and not line.lstrip().startswith(("#", "echo"))]
        self.assertEqual(stops, ["stop_unit_if_present vesselstack-socketcan.service || return 1"])
        self.assertIn("    uninstall_socketcan\n", function("uninstall_stack"))
        self.assertIn("stop_stack; socketcan_left_up_note ;;", CTL)


if __name__ == "__main__":
    unittest.main()
