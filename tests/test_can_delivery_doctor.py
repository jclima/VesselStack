"""vesselstackctl doctor's NMEA 2000 delivery line (check_can_delivery).

The function is extracted from scripts/vesselstackctl and run on its own, like tests/test_doctor_checks.py.
Nothing here opens a CAN socket: the real helper is only run on paths that end before it would listen
(a missing interface, a Signal K that refuses the read). Every value is fictional.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"
HELPER = ROOT / "scripts/vesselstack-can-delivery.py"
TOKEN = "fictional-doctor-token-0123456789"


def extract(name):
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), CONTROLLER.read_text(), re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in {CONTROLLER}")
    return match.group(0)


STUB = """#!/usr/bin/env python3
import json, os, sys
record = {"argv": sys.argv[1:], "env": dict(os.environ), "stdin": sys.stdin.read()}
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "record.json"), "w") as handle:
    json.dump(record, handle)
print("OK   stub")
"""


class ShellCase(unittest.TestCase):
    """A temporary LIBEXEC_DIR, system root and data folder, with fictional docker and ip commands."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.fakebin = self.base / "bin"
        self.fakebin.mkdir()
        self.libexec = self.base / "libexec"
        self.libexec.mkdir()
        self.system = self.base / "system"
        self.system.mkdir()
        (self.base / "data/signalk").mkdir(parents=True)
        docker = self.fakebin / "docker"
        docker.write_text("#!/bin/sh\necho 2027-01-01T00:00:00.123456789Z\n")
        docker.chmod(0o755)
        self.ip = self.fakebin / "ip"      # this computer's interfaces are never read: a fictional `ip -o addr show`
        self.ip.write_text("#!/bin/sh\ncat <<'EOF'\n"
                           "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
                           "2: eth0    inet 192.0.2.10/24 brd 192.0.2.255 scope global eth0\\       valid_lft forever\n"
                           "2: eth0    inet6 2001:db8::10/64 scope global \\       valid_lft forever\n"
                           "EOF\n")
        self.ip.chmod(0o755)

    FUNCTIONS = ("ha_influx_local_addresses", "can_delivery_applies", "can_delivery_run", "check_can_delivery",
                 "nmea2000_command")

    def run_shell(self, call, **env):
        full = dict(os.environ, PATH=f"{self.fakebin}:{os.environ['PATH']}", LIBEXEC_DIR=str(self.libexec),
                    SYSTEM_ROOT=str(self.system), VESSELSTACK_DATA=str(self.base / "data"),
                    VESSELSTACK_ROOT=str(self.base / "root"), SOCKETCAN_ENABLE="true", SOCKETCAN_INTERFACE="can0",
                    SIGNALK_MODE="docker", SIGNALK_URL="http://127.0.0.1:9", SIGNALK_READ_TOKEN=TOKEN,
                    INFLUXDB_TOKEN="fictional-influx-admin-token")
        full.pop("VESSELSTACK_LOCAL_ADDRESSES", None)
        full.update(env)
        script = "set -u\n" + "".join(extract(name) for name in self.FUNCTIONS) + call + "\necho rc=$?\n"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full, timeout=60)

    def run_check(self, **env):
        return self.run_shell("check_can_delivery", **env)

    def stub(self):
        path = self.libexec / "vesselstack-can-delivery.py"
        path.write_text(STUB)
        path.chmod(0o755)
        return self.libexec / "record.json"


class CanDeliveryDoctorTests(ShellCase):
    def test_only_for_socketcan_with_a_signalk(self):
        record = self.stub()
        for env in ({"SOCKETCAN_ENABLE": "false"}, {"SIGNALK_MODE": "something-else"},
                    {"VESSELSTACK_DISABLED_COMPONENTS": "influxdb,signalk"}):
            result = self.run_check(**env)
            self.assertEqual((result.stdout, result.stderr), ("rc=0\n", ""), env)
            self.assertFalse(record.exists())

    def test_existing_mode_is_checked_with_this_computers_addresses(self):
        """The reported incident ran SIGNALK_MODE=existing: the owner's own Signal K on this computer."""
        record = self.stub()
        for mode in ("existing", ""):       # an unset mode means existing, as in load_config
            result = self.run_check(SIGNALK_MODE=mode, SIGNALK_URL="http://192.0.2.10:3000")
            self.assertIn("OK   stub", result.stdout)
            seen = json.loads(record.read_text())
            self.assertEqual(seen["env"]["SIGNALK_MODE"], "existing")
            self.assertEqual(seen["env"]["VESSELSTACK_LOCAL_ADDRESSES"].split(), ["127.0.0.1", "192.0.2.10", "2001:db8::10"])
            self.assertEqual(seen["env"]["VESSELSTACK_SIGNALK_STARTED_AT"], "")
            self.assertEqual(seen["stdin"], TOKEN)
            record.unlink()

    def test_no_ip_command_leaves_the_helper_to_read_proc(self):
        record = self.stub()
        self.ip.write_text("#!/bin/sh\nexit 1\n")
        self.run_check(SIGNALK_MODE="existing")
        self.assertNotIn("VESSELSTACK_LOCAL_ADDRESSES", json.loads(record.read_text())["env"])

    def test_missing_helper_warns(self):
        result = self.run_check()
        self.assertIn("WARN the NMEA 2000 delivery check is missing", result.stderr)
        self.assertIn("rc=0", result.stdout)

    def test_token_goes_on_stdin_and_the_environment_is_clean(self):
        record = self.stub()
        result = self.run_check()
        self.assertIn("OK   stub", result.stdout)
        seen = json.loads(record.read_text())
        self.assertEqual(seen["stdin"], TOKEN)
        self.assertEqual(seen["argv"], ["check", "--window", "5", "--token-stdin"])
        self.assertNotIn(TOKEN, json.dumps(seen["argv"]) + json.dumps(seen["env"]))
        self.assertNotIn("INFLUXDB_TOKEN", seen["env"])
        self.assertNotIn("SIGNALK_READ_TOKEN", seen["env"])
        self.assertEqual(seen["env"]["VESSELSTACK_SIGNALK_STARTED_AT"], "2027-01-01T00:00:00.123456789Z")
        self.assertEqual(seen["env"]["VESSELSTACK_SYSTEM_ROOT"], str(self.system))
        self.assertEqual(seen["env"]["SOCKETCAN_INTERFACE"], "can0")

    def test_the_helper_never_inherits_the_lifecycle_lock_descriptor(self):
        """nmea2000 runs under the lock; the helper runs as the service user and must not hold root's descriptor."""
        lock = self.base / "lock"
        lock.write_text("")
        probe = ("import json, os, sys\nsys.stdin.read()\n"
                 "print(json.dumps({'nine': os.path.exists('/proc/self/fd/9')}))\n")
        (self.libexec / "vesselstack-can-delivery.py").write_text(probe)
        result = self.run_shell(f'exec 9>"{lock}"\nexport VESSELSTACK_LIFECYCLE_LOCK_FD=9\ncheck_can_delivery\n'
                                '[ -e "/proc/$$/fd/9" ] && echo "caller still holds it"')
        self.assertIn('{"nine": false}', result.stdout)
        self.assertIn("caller still holds it", result.stdout)
        # A variable naming a descriptor that is not open (or no number at all) changes nothing.
        for value in ("57", "not-a-number", "2"):
            record = self.stub()
            result = self.run_shell("check_can_delivery", VESSELSTACK_LIFECYCLE_LOCK_FD=value)
            self.assertIn("OK   stub", result.stdout, value)
            self.assertTrue(record.exists(), value)
            record.unlink()

    def test_native_mode_does_not_ask_docker(self):
        record = self.stub()
        (self.fakebin / "docker").write_text("#!/bin/sh\necho called >> \"$0.log\"\nexit 1\n")
        self.run_check(SIGNALK_MODE="native")
        self.assertEqual(json.loads(record.read_text())["env"]["VESSELSTACK_SIGNALK_STARTED_AT"], "")
        self.assertFalse((self.fakebin / "docker.log").exists())

    def test_a_helper_that_fails_is_reported_not_fatal(self):
        path = self.libexec / "vesselstack-can-delivery.py"
        path.write_text("import sys\nsys.exit(3)\n")
        result = self.run_check()
        self.assertIn("INFO NMEA 2000 delivery could not be checked", result.stdout)
        self.assertIn("rc=0", result.stdout)

    def install_real_helper(self):
        shutil.copy(HELPER, self.libexec / "vesselstack-can-delivery.py")

    def test_real_helper_missing_interface(self):
        self.install_real_helper()
        result = self.run_check()
        self.assertIn("WARN SocketCAN interface can0 is missing", result.stderr)
        self.assertIn("rc=0", result.stdout)

    def test_real_helper_sends_the_stdin_token_to_signalk(self):
        self.install_real_helper()
        net = self.system / "sys/class/net/can0/statistics"
        net.mkdir(parents=True)
        (net.parent / "flags").write_text("0x40041\n")
        (net / "rx_packets").write_text("7\n")
        (self.base / "data/signalk/settings.json").write_text(json.dumps({"pipedProviders": [{
            "id": "vesselstack-n2k-can0", "enabled": True, "pipeElements": [{"type": "providers/simple", "options": {
                "type": "NMEA2000", "subOptions": {"type": "canbus-canboatjs", "interface": "can0"}}}]}]}))
        seen = []

        class Refuse(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(401)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        result = self.run_check(SIGNALK_URL=f"http://127.0.0.1:{server.server_address[1]}",
                                VESSELSTACK_SIGNALK_STARTED_AT="ignored-by-doctor")
        self.assertIn("INFO NMEA 2000 delivery on can0 could not be checked: Signal K refused the data read", result.stdout)
        self.assertEqual(seen, [("/signalk/v1/api/vessels/self", f"Bearer {TOKEN}")])
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        seen.clear()    # the same for the owner's existing Signal K at one of this computer's addresses
        result = self.run_shell("nmea2000_command verify --samples 1", SIGNALK_MODE="existing",
                                SIGNALK_URL=f"http://127.0.0.1:{server.server_address[1]}")
        self.assertIn("NMEA 2000 delivery receipt: NOT VERIFIED", result.stdout)
        self.assertIn("signalk-token request", result.stdout)
        self.assertIn("rc=3", result.stdout)
        self.assertEqual(seen, [("/signalk/v1/api/vessels/self", f"Bearer {TOKEN}")])
        self.assertNotIn(TOKEN, result.stdout + result.stderr)

    def test_real_helper_never_sends_the_token_to_another_computer(self):
        self.install_real_helper()
        net = self.system / "sys/class/net/can0/statistics"
        net.mkdir(parents=True)
        (net.parent / "flags").write_text("0x40041\n")
        for url in ("http://198.51.100.7:3000", "http://boat.local:3000"):
            result = self.run_shell("nmea2000_command verify --json", SIGNALK_MODE="existing", SIGNALK_URL=url)
            answer = json.loads(result.stdout.splitlines()[0])
            self.assertEqual((answer["receipt"], answer["samples"]), ("not_verified", 1), url)
            self.assertIn("rc=3", result.stdout)
            self.assertNotIn(TOKEN, result.stdout + result.stderr)


class Nmea2000CommandTests(ShellCase):
    """vesselstackctl nmea2000 check | verify: the documented entry point for install, upgrade and restore flows."""

    def test_receipt_exit_codes_pass_through(self):
        for code in (0, 3, 4):
            (self.libexec / "vesselstack-can-delivery.py").write_text(f"import sys\nprint('receipt')\nsys.exit({code})\n")
            result = self.run_shell("nmea2000_command verify")
            self.assertIn(f"rc={code}", result.stdout)

    def test_no_helper_or_an_unfinished_check_is_never_a_pass(self):
        result = self.run_shell("nmea2000_command verify")
        self.assertIn("NMEA 2000 delivery receipt: NOT VERIFIED", result.stderr)
        self.assertIn("rc=3", result.stdout)
        for body in ("import sys\nsys.exit(1)\n", "import sys\nsys.exit(5)\n", "import sys\nsys.exit(124)\n",
                     "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"):
            (self.libexec / "vesselstack-can-delivery.py").write_text(body)
            result = self.run_shell("nmea2000_command verify")
            self.assertIn("NOT VERIFIED", result.stderr, body)
            self.assertIn("nothing was restarted", result.stderr)
            self.assertIn("rc=3", result.stdout, body)

    def test_not_applicable_and_usage(self):
        record = self.stub()
        result = self.run_shell("nmea2000_command verify", SOCKETCAN_ENABLE="false")
        self.assertEqual(result.stdout, "NMEA 2000 delivery receipt: NOT APPLICABLE (SocketCAN is off or Signal K is not used)\nrc=0\n")
        self.assertFalse(record.exists())
        for call in ("nmea2000_command", "nmea2000_command restart", "nmea2000_command verify --token fictional",
                     "nmea2000_command verify --token-stdin", "nmea2000_command check --samples 2"):
            self.assertIn("rc=2", self.run_shell(call).stdout, call)
        self.assertFalse(record.exists())

    def test_options_are_passed_and_the_token_stays_on_stdin(self):
        record = self.stub()
        self.run_shell("nmea2000_command verify --json --samples 2 --interval 0 --window 1")
        seen = json.loads(record.read_text())
        self.assertEqual(seen["argv"], ["verify", "--json", "--samples", "2", "--interval", "0", "--window", "1", "--token-stdin"])
        self.assertEqual(seen["stdin"], TOKEN)
        self.assertNotIn(TOKEN, json.dumps(seen["argv"]) + json.dumps(seen["env"]))
        self.run_shell("nmea2000_command check --json")
        self.assertEqual(json.loads(record.read_text())["argv"], ["check", "--window", "5", "--json", "--token-stdin"])


class DoctorWiringTests(unittest.TestCase):
    def test_doctor_runs_the_check_after_the_data_path(self):
        body = extract("doctor_stack")
        self.assertLess(body.index("check_signalk_datapath"), body.index("check_can_delivery"))

    def test_restore_publishes_the_helper_only_when_its_journal_has_a_copy(self):
        """A restore journal from 0.22.1 or older has no snapshot of the helper: it is left alone, never a failure."""
        for snapshotted in (True, False):
            with tempfile.TemporaryDirectory() as work:
                base = Path(work).resolve()
                libexec, journal, root, stage = base / "libexec", base / "journal", base / "root", base / "stage"
                for folder in (libexec, journal, root / "installer/scripts", stage, base / "systemd", base / "sbin"):
                    folder.mkdir(parents=True)
                (libexec / "vesselstack-can-delivery.py").write_text("installed")
                (root / "installer/scripts/vesselstack-can-delivery.py").write_text("release")
                (journal / "inventory").write_text(f"{libexec / 'vesselstack-can-delivery.py'}\n" if snapshotted else "")
                script = (f'set -euo pipefail\nSYSTEM_ROOT="{base}"\nSYSTEMD_DIR="{base}/systemd"\nSBIN_DIR="{base}/sbin"\n'
                          f'LIBEXEC_DIR="{libexec}"\n'
                          'systemctl() { :; }\nrestore_sync_file() { :; }\nrestore_durable_rename() { mv -f -- "$2" "$3"; }\n'
                          'id() { echo 1000; }\n'
                          # Only this helper: the map is narrowed so the other helpers' own rules stay out of the test.
                          f'restore_helper_map() {{ printf \'%s\\t%s\\t%s\\n\' vesselstack-can-delivery.py "{libexec}/vesselstack-can-delivery.py" 0755; }}\n'
                          + "".join(extract(n) for n in ("restore_known_units", "restore_journal_has_path",
                                                         "restore_external_validate_path", "restore_sync_system_files"))
                          + f'restore_sync_system_files "{journal}" "{stage}" "{root}"\n')
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((libexec / "vesselstack-can-delivery.py").read_text(),
                                 "release" if snapshotted else "installed", snapshotted)

    def test_nmea2000_is_a_command_under_the_lifecycle_lock(self):
        ctl = CONTROLLER.read_text()
        self.assertIn('    nmea2000) nmea2000_command "$@"; exit $? ;;\n', ctl)
        self.assertIn("  nmea2000 check [--json] | verify", extract("usage"))
        lock = extract("command_needs_lifecycle_lock") + 'command_needs_lifecycle_lock "$@"'
        for args in (["nmea2000", "verify"], ["nmea2000", "check"]):
            # Held: a backup, restart or restore cannot begin in the middle of the check. An installer that holds
            # the lock already passes VESSELSTACK_LIFECYCLE_LOCK_FD, so calling it from there does not wait.
            self.assertEqual(subprocess.run(["bash", "-c", lock, "x", *args]).returncode, 0, args)

    def test_the_helper_is_installed_restored_and_removed(self):
        installer = (ROOT / "install.sh").read_text()
        self.assertIn('install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/vesselstack-can-delivery.py" '
                      '"$LIBEXEC_DIR/vesselstack-can-delivery.py"', installer)
        ctl = CONTROLLER.read_text()
        self.assertIn('vesselstack-can-delivery.py "$LIBEXEC_DIR/vesselstack-can-delivery.py" 0755', extract("restore_helper_map"))
        self.assertIn('"$LIBEXEC_DIR/vesselstack-can-delivery.py"', extract("restore_external_candidates"))
        self.assertIn('"$LIBEXEC_DIR/vesselstack-can-delivery.py"', extract("uninstall_stack") if "uninstall_stack() {" in ctl
                      else ctl.split("rmdir -- \"$LIBEXEC_DIR\"")[0][-600:])
        self.assertIn("scripts/vesselstack-can-delivery.py", (ROOT / "build-package.sh").read_text())


if __name__ == "__main__":
    unittest.main()
