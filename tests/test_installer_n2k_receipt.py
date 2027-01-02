"""The installer's NMEA 2000 delivery receipt after the stack has started (install.sh "n2k-receipt").

Two layers:
  * the installer step on its own, with a scripted vesselstackctl: every exit status it can meet, the restore and
    unfinished-install cases, the one-time note after an update from 0.22.1, and its time limit;
  * the integrated path: the installer step -> vesselstackctl nmea2000_command / can_delivery_run (extracted from
    scripts/vesselstackctl) -> the real helper -> a synthetic Signal K on 127.0.0.1.

Nothing here opens a real CAN interface: the integrated cases use an interface name that this computer does not
have, so the passive listener cannot bind and the helper falls back to the kernel counter in a synthetic sysfs.
Every value is fictional. Nothing is restarted, no service or device is touched.
"""
import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = (ROOT / "install.sh").read_text()
CONTROLLER = (ROOT / "scripts/vesselstackctl").read_text()
HELPER = ROOT / "scripts/vesselstack-can-delivery.py"
STEP = INSTALLER[INSTALLER.index("# BEGIN n2k-receipt"):INSTALLER.index("# END n2k-receipt")]
TOKEN = "fictional-receipt-token-0123456789"
IFACE = "vcan977"      # no such interface on a test computer (checked in setUp): nothing can be captured


def function(source, name):
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), source, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found")
    return match.group(0)


COMPONENT_DISABLED = next(line for line in INSTALLER.splitlines() if line.startswith("component_disabled() {")) + "\n"

# Records how it was called, prints a receipt line and exits with the status in ./code.
FAKE_CTL = """#!/bin/bash
here=$(dirname "$0")
fd=${VESSELSTACK_LIFECYCLE_LOCK_FD:-}
held=no; [ -n "$fd" ] && [ -e "/proc/$$/fd/$fd" ] && held=yes
stdin=$(cat)
printf '%s\\n' "$*|$VESSELSTACK_ROOT|$VESSELSTACK_ENV|$held|$stdin" >> "$here/calls"
code=$(cat "$here/code")
case "$code" in
    0) echo "NMEA 2000 delivery receipt: PASS (1 passive check)" ;;
    3) echo "NMEA 2000 delivery receipt: NOT VERIFIED (3 passive checks)" ;;
    4) echo "NMEA 2000 delivery receipt: DEGRADED (3 passive checks)" >&2 ;;
    sleep) sleep 30; code=0 ;;
esac
exit "$code"
"""


class StepCase(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        self.ctl = self.dir / "ctl"
        self.ctl.write_text(FAKE_CTL)
        self.ctl.chmod(0o700)
        (self.dir / "code").write_text("0\n")
        (self.dir / "lock").write_text("")

    def run_step(self, code="0", frm="0.23.0", backup="", finished=1, ctl=None, **env):
        (self.dir / "code").write_text(f"{code}\n")
        settings = {"SOCKETCAN_ENABLE": "true", "SIGNALK_MODE": "existing", "VESSELSTACK_DISABLED_COMPONENTS": ""}
        settings.update({k: v for k, v in env.items() if k in settings})
        full = {"PATH": os.environ["PATH"], "VESSELSTACK_CTL": str(ctl or self.ctl),
                "VESSELSTACK_ROOT": str(self.dir / "app"), "SYSTEM_ROOT": str(self.dir / "system")}
        full.update({k: v for k, v in env.items() if k not in settings})
        assigns = "".join(f"{key}={json.dumps(value)}\n" for key, value in settings.items())
        script = ("set -euo pipefail\n" + assigns + COMPONENT_DISABLED + STEP
                  + f'exec 9>"{self.dir / "lock"}"\nexport VESSELSTACK_LIFECYCLE_LOCK_FD=9\n'
                  + f'n2k_receipt_step {json.dumps(frm)} {json.dumps(backup)} {finished}\necho step-rc=$?\n')
        started = time.monotonic()
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full, timeout=90,
                                stdin=subprocess.DEVNULL)
        self.elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("step-rc=0", result.stdout)       # never fails the installation, whatever happened
        calls = self.dir / "calls"
        self.calls = calls.read_text().splitlines() if calls.exists() else []
        calls.unlink(missing_ok=True)
        return result.stdout, result.stderr


class ReceiptStepTests(StepCase):
    def test_pass_is_vesselstackctl_nmea2000_verify_under_the_held_lock(self):
        out, err = self.run_step("0")
        self.assertEqual(len(self.calls), 1)
        args, root, envfile, held, stdin = self.calls[0].split("|")
        self.assertEqual(args, "nmea2000 verify")
        self.assertEqual((root, envfile), (str(self.dir / "app"), str(self.dir / "app/config/vesselstack.env")))
        self.assertEqual(held, "yes")        # the installer's lock descriptor reaches vesselstackctl, so it never waits
        self.assertEqual(stdin, "")          # never the installer's terminal or prompt answers
        self.assertIn("NMEA 2000 delivery receipt: PASS", out)
        self.assertNotIn("NOT VERIFIED", out + err)
        self.assertNotIn("WARNING", err)

    def test_not_applicable_is_said_and_nothing_is_run(self):
        for env in ({"SOCKETCAN_ENABLE": "false"}, {"SIGNALK_MODE": "none"},
                    {"VESSELSTACK_DISABLED_COMPONENTS": "influxdb,signalk"}):
            out, err = self.run_step("0", **env)
            self.assertEqual(out, "NMEA 2000 delivery receipt: NOT APPLICABLE (SocketCAN is off or Signal K is not used)\nstep-rc=0\n", env)
            self.assertEqual((err, self.calls), ("", []), env)

    def test_not_verified_is_never_a_pass_and_keeps_the_installation(self):
        out, err = self.run_step("3")
        self.assertIn("NOT VERIFIED", out)
        self.assertIn("The installation finished and is kept", out)
        self.assertNotIn("PASS", out + err)

    def test_degraded_warns_without_any_rollback_or_restart(self):
        out, err = self.run_step("4", SIGNALK_MODE="existing")
        self.assertIn("DEGRADED", err)
        self.assertIn("WARNING: NMEA 2000 data is not reaching Signal K", err)
        self.assertIn("The installation finished and is kept. Do not restore or roll back for this", err)
        self.assertIn("Nothing was restarted", err)
        self.assertNotIn("vesselstackctl restart", out + err)
        self.assertNotIn("vesselstackctl restore", out + err)

    def test_a_check_that_did_not_run_is_not_verified_with_its_reason(self):
        for code, reason in (("1", "the check did not run (exit 1)"), ("2", "the check did not run (exit 2)"),
                             ("5", "the check did not run (exit 5)"),
                             ("75", "another VesselStack operation held the lifecycle lock"),
                             ("124", "it did not finish within 180 s")):
            out, err = self.run_step(code)
            self.assertIn(f"NMEA 2000 delivery receipt: NOT VERIFIED ({reason}; nothing was restarted)", out, code)
            self.assertIn("The installation finished and is kept", out, code)
            self.assertNotIn("PASS", out + err, code)

    def test_no_vesselstackctl_is_not_verified(self):
        out, _ = self.run_step("0", ctl=self.dir / "missing-ctl")
        self.assertIn("NOT VERIFIED (vesselstackctl could not be run; nothing was restarted)", out)

    def test_time_limit_ends_a_hung_check_as_not_verified(self):
        out, _ = self.run_step("sleep", VESSELSTACK_N2K_RECEIPT_TIMEOUT="1")
        self.assertIn("NOT VERIFIED (it did not finish within 1 s", out)
        self.assertLess(self.elapsed, 20)
        for bad in ("0", "-5", "abc", "601", "1e3"):     # only 1 to 600 s; anything else keeps the default
            self.assertIn("within 180 s", self.run_step("124", VESSELSTACK_N2K_RECEIPT_TIMEOUT=bad)[0], bad)

    def test_not_run_during_a_restore_or_after_an_unfinished_installation(self):
        out, _ = self.run_step("0", VESSELSTACK_RESTORE_ID="fictional-restore")
        self.assertIn("NOT VERIFIED (not checked during a restore)", out)
        self.assertEqual(self.calls, [])
        out, _ = self.run_step("0", finished=0)
        self.assertIn("NOT VERIFIED (the installation has not finished, so nothing was checked)", out)
        self.assertEqual(self.calls, [])


class UpdateFromOldReleaseTests(StepCase):
    """0.22.1 and older took the CAN interface down and up for the backup before the update: said once, honestly."""
    BACKUP = "/var/backups/vesselstack/vesselstack-pre-update-fictional.tar.gz"

    def test_note_after_an_update_from_an_old_release_with_a_backup(self):
        for old in ("0.22.1", "0.20.0", "0.9.12"):
            out, _ = self.run_step("0", frm=old, backup=self.BACKUP)
            self.assertIn(f"NOTE: VesselStack {old} took the backup before this update", out, old)
            self.assertIn("took the CAN interface down and up once", out)
            self.assertNotIn("Recovery", out)      # PASS: nothing to recover

    def test_recovery_only_when_not_pass_and_only_when_docked(self):
        for code in ("3", "4", "75"):
            out, err = self.run_step(code, frm="0.22.1", backup=self.BACKUP)
            text = out + err
            self.assertIn("Recovery:", text, code)
            self.assertIn("restart your own Signal K server yourself, and only when the boat is docked", text)
            self.assertIn("VesselStack does not restart it", text)
            self.assertNotIn("vesselstackctl restart", text)

    def test_no_note_when_it_does_not_apply(self):
        for frm, backup, mode in (("0.22.2", self.BACKUP, "existing"), ("0.23.0", self.BACKUP, "existing"),
                                  ("none", self.BACKUP, "existing"), ("0.22.1", "", "existing"),
                                  ("0.22.1", self.BACKUP, "docker"), ("0.22.1", self.BACKUP, "native"),
                                  ("garbage", self.BACKUP, "existing")):
            out, err = self.run_step("3", frm=frm, backup=backup, SIGNALK_MODE=mode)
            self.assertNotIn("NOTE: VesselStack", out, (frm, backup, mode))
            self.assertNotIn("Recovery:", out + err, (frm, backup, mode))


class InstallerWiringTests(unittest.TestCase):
    def test_the_receipt_runs_after_the_services_started_and_the_marker_is_gone(self):
        finish = INSTALLER.index("\n    install_marker_finish\n")
        call = INSTALLER.index('n2k_receipt_step "$install_from" "$install_backup"')
        started = INSTALLER.index("restore-boot-resolve")        # the last step of the start phase
        self.assertLess(started, finish)
        self.assertLess(finish, call)
        self.assertLess(INSTALLER.index('signalk_token_kickoff "$SIGNALK_MODE"'), call)   # a new token is used
        # Before the final InfluxDB failure exit, and inside the START block: a render-only run never checks.
        self.assertLess(call, INSTALLER.index("socketcan_install_warning\nif [ \"$influx_failed\" -ne 0 ]"))
        block = INSTALLER[INSTALLER.rindex('if [ "$START" -eq 1 ]; then', 0, call):call]
        self.assertNotIn("\nfi\n", block)
        self.assertIn("|| true", INSTALLER[call:INSTALLER.index("\n", call)])

    def test_marker_path_matches_the_helpers_install_check(self):
        """The helper reports 'an installation has not finished' while this marker exists: the reason for the order."""
        self.assertIn('INSTALL_MARKER="$VESSELSTACK_ROOT/config/install-in-progress"', INSTALLER)
        self.assertIn('os.path.join(root, "config", "install-in-progress")', HELPER.read_text())

    def test_from_and_backup_are_read_from_the_marker_before_it_is_removed(self):
        read = INSTALLER.index("install_from=none install_backup=")
        self.assertLess(INSTALLER.index("\ninstall_marker_begin\n"), read)
        self.assertLess(read, INSTALLER.index("\n    install_marker_finish\n"))
        end = INSTALLER.index("unset marker_key marker_value\n", read)
        snippet = INSTALLER[read:end] + 'printf "%s|%s\\n" "$install_from" "$install_backup"\n'
        with tempfile.TemporaryDirectory() as work:
            marker = Path(work) / "install-in-progress"
            for text, expected in (
                    ("version=0.23.0\nfrom=0.22.1\nstarted=2027-01-01T00:00:00Z\nstart=1\nsource=/fictional\n"
                     "backup=/var/backups/vesselstack/vesselstack-pre-update-fictional.tar.gz",   # no final newline
                     "0.22.1|/var/backups/vesselstack/vesselstack-pre-update-fictional.tar.gz"),
                    ("version=0.23.0\nfrom=none\nstart=1\nbackup=\n", "none|")):
                marker.write_text(text)
                result = subprocess.run(["bash", "-c", f'set -euo pipefail\nINSTALL_MARKER="{marker}"\n' + snippet],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual((result.returncode, result.stdout), (0, expected + "\n"), result.stderr)


# ------------------------------------------------------------------------------------------- integrated path

def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SignalK(BaseHTTPRequestHandler):
    """A fictional Signal K: vessels/self with one engine value from the IFACE connection."""

    def do_GET(self):
        owner = self.server.owner
        owner.requests.append((self.path, self.headers.get("Authorization")))
        if owner.status != 200:
            self.send_response(owner.status)
            self.end_headers()
            return
        stamp = time.time() if owner.fresh else owner.stale_stamp     # stale: the same old value on every read
        tree = {"propulsion": {"port": {"revolutions": {
            "value": 12.5, "$source": f"{IFACE}.35", "pgn": 127488, "timestamp": iso(stamp)}}},
            "electrical": {"batteries": {"house": {"voltage": {
                "value": 12.9, "$source": "fictional-monitor.1", "timestamp": iso(time.time())}}}}}
        body = json.dumps(tree).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class IntegratedReceiptTests(StepCase):
    def setUp(self):
        super().setUp()
        if os.path.exists(f"/sys/class/net/{IFACE}"):
            self.skipTest(f"this computer has an interface called {IFACE}")
        if os.geteuid() == 0:
            self.skipTest("runs as an unprivileged user: as root the controller would switch to the service user")
        self.requests, self.status, self.fresh, self.stale_stamp = [], 200, True, time.time() - 3 * 3600
        server = ThreadingHTTPServer(("127.0.0.1", 0), SignalK)
        server.owner = self
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        # A synthetic sysfs: the interface is up and its kernel receive counter does not move (a quiet bus).
        self.system = self.dir / "system"
        net = self.system / f"sys/class/net/{IFACE}"
        (net / "statistics").mkdir(parents=True)
        (net / "flags").write_text("0x40041\n")
        (net / "statistics/rx_packets").write_text("7\n")
        self.libexec = self.dir / "libexec"
        self.libexec.mkdir()
        (self.libexec / "vesselstack-can-delivery.py").write_text(HELPER.read_text())
        fakebin = self.dir / "bin"
        fakebin.mkdir()
        (fakebin / "ip").write_text("#!/bin/sh\necho '1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever'\n")
        (fakebin / "docker").write_text("#!/bin/sh\ndate -u +%Y-%m-%dT%H:%M:%S.000000000Z\n")   # just started
        for name in ("ip", "docker"):
            (fakebin / name).chmod(0o755)
        self.path = f"{fakebin}:{os.environ['PATH']}"
        self.wrapper = self.dir / "vesselstackctl"

    def write_controller(self, mode="existing", url=None):
        """The real nmea2000_command and can_delivery_run with fictional settings (load_config is not run here).
        --interval 0 only shortens the wait between the receipt's checks."""
        url = url or f"http://127.0.0.1:{self.port}"
        functions = "".join(function(CONTROLLER, name) for name in
                            ("ha_influx_local_addresses", "can_delivery_applies", "can_delivery_run", "nmea2000_command"))
        self.wrapper.write_text(
            "#!/bin/bash\nset -u\n"
            f'LIBEXEC_DIR="{self.libexec}" SYSTEM_ROOT="{self.system}" VESSELSTACK_DATA="{self.dir / "data"}"\n'
            f'SOCKETCAN_ENABLE=true SOCKETCAN_INTERFACE={IFACE} SIGNALK_MODE={mode} SIGNALK_URL="{url}"\n'
            f'SIGNALK_READ_TOKEN={TOKEN} VESSELSTACK_DISABLED_COMPONENTS=\n'
            + functions +
            # As the dispatcher: `nmea2000) nmea2000_command "$@"` after the command word.
            '[ "${1:-}" = nmea2000 ] || exit 64\nshift\n'
            'rc=0; nmea2000_command "$@" --interval 0 || rc=$?\n'
            # The controller keeps the installer's lock for as long as it runs.
            'fd=${VESSELSTACK_LIFECYCLE_LOCK_FD:-}; [ -n "$fd" ] && [ -e "/proc/$$/fd/$fd" ] && echo "controller holds the lock"\n'
            'exit "$rc"\n')
        self.wrapper.chmod(0o700)

    def receipt(self, mode="existing", url=None, **env):
        self.write_controller(mode, url)
        return self.run_step("unused", ctl=self.wrapper, SIGNALK_MODE=mode, PATH=self.path, **env)

    def assert_private(self, out, err):
        self.assertNotIn(TOKEN, out + err)
        self.assertNotIn("fictional-monitor", out + err)
        self.assertNotIn("127488", out + err)        # categories and counts only, never a PGN or source address
        self.assertNotIn(".35", out + err)

    def test_fresh_own_vessel_data_is_pass(self):
        out, err = self.receipt()
        self.assertIn("NMEA 2000 delivery receipt: PASS (1 passive check)", out, err)
        self.assertIn(f"NMEA 2000 data on {IFACE} reaches Signal K", out)
        self.assertNotIn("NOT VERIFIED", out + err)
        self.assertIn("controller holds the lock", out)
        self.assertEqual({request for request in self.requests},
                         {("/signalk/v1/api/vessels/self", f"Bearer {TOKEN}")})
        self.assert_private(out, err)

    def test_stale_values_on_a_quiet_bus_are_not_verified_never_pass_or_degraded(self):
        """Engines and instruments off: no frames, and stale values prove nothing either way."""
        self.fresh = False
        out, err = self.receipt()
        self.assertIn("NMEA 2000 delivery receipt: NOT VERIFIED (3 passive checks)", out)
        self.assertIn("no NMEA 2000 frames", out)
        self.assertIn("The installation finished and is kept", out)
        self.assertNotIn("PASS", out + err)
        self.assertNotIn("DEGRADED", out + err)
        self.assert_private(out, err)

    def test_a_refused_read_is_not_verified_after_one_check(self):
        self.status = 401
        out, err = self.receipt()
        self.assertIn("NOT VERIFIED (1 passive check)", out)
        self.assertIn("signalk-token request", out)
        self.assertEqual(len(self.requests), 1)
        self.assert_private(out, err)

    def test_an_unavailable_signalk_is_not_verified(self):
        self.status = 503
        out, err = self.receipt()
        self.assertIn("NOT VERIFIED (3 passive checks)", out)
        self.assertIn("did not answer", out)
        self.assertNotIn("PASS", out + err)

    def test_another_computer_is_not_verified_and_nothing_is_sent(self):
        for url in ("http://198.51.100.7:3000", "http://boat.local:3000"):
            out, err = self.receipt(url=url)
            self.assertIn("NOT VERIFIED (1 passive check)", out, url)
            self.assert_private(out, err)
        self.assertEqual(self.requests, [])

    def test_a_managed_signalk_that_just_started_is_not_verified(self):
        out, err = self.receipt(mode="docker")
        self.assertIn("NOT VERIFIED (3 passive checks)", out)
        self.assertIn("Signal K started less than 2 minutes ago", out)
        self.assertEqual(self.requests, [])       # nothing is read during the start-up grace
        self.assertNotIn("PASS", out + err)

    def test_the_helper_never_holds_the_lifecycle_lock(self):
        """The helper runs as the service user: the installer's root-held lock descriptor is closed for it only."""
        probe = ("#!/usr/bin/env python3\nimport os, sys\nfd = os.environ.get('PROBE_FD', '9')\n"
                 "print('helper holds the lock' if os.path.exists(f'/proc/self/fd/{fd}') else 'helper has no lock')\n"
                 "print('NMEA 2000 delivery receipt: NOT VERIFIED (1 passive check)')\nsys.exit(3)\n")
        (self.libexec / "vesselstack-can-delivery.py").write_text(probe)
        out, _ = self.receipt()
        self.assertIn("helper has no lock", out)
        self.assertIn("controller holds the lock", out)


if __name__ == "__main__":
    unittest.main()
