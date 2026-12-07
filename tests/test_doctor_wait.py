"""`vesselstackctl doctor --wait [SECONDS]`: retry only the readiness part, then run doctor once.

doctor_command is extracted from scripts/vesselstackctl and run with stub status_stack and doctor_stack
functions (the real ones need Docker and Linux), so this works on any bash.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"
BASH = shutil.which("bash")


def extract(name):
    text = CONTROLLER.read_text()
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in {CONTROLLER}")
    return match.group(0)


@unittest.skipUnless(BASH, "bash not available")
class DoctorWaitTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def run_doctor(self, args, healthy_after, doctor_rc=0):
        """healthy_after: status_stack succeeds from that probe on (0 = never)."""
        counts = self.dir / "counts"
        counts.write_text("")
        script = f"""
status_stack() {{ echo probe >> "{counts}"; echo 'noisy status line'; echo 'noisy err' >&2
    n=$(wc -l < "{counts}"); [ {healthy_after} -gt 0 ] && [ "$n" -ge {healthy_after} ]; }}
doctor_stack() {{ echo DOCTOR-RAN; return {doctor_rc}; }}
{extract("doctor_command")}
doctor_command {args}
"""
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "VESSELSTACK_DOCTOR_INTERVAL": "1"}
        r = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env, timeout=60)
        probes = len(counts.read_text().splitlines())
        return r, probes

    def test_default_is_unchanged(self):
        r, probes = self.run_doctor("", healthy_after=0, doctor_rc=1)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "DOCTOR-RAN\n")
        self.assertEqual(probes, 0)  # no readiness probing without --wait

    def test_wait_is_quiet_when_already_healthy(self):
        r, probes = self.run_doctor("--wait 30", healthy_after=1)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "DOCTOR-RAN\n")
        self.assertEqual(probes, 1)

    def test_becomes_healthy_within_the_wait(self):
        r, probes = self.run_doctor("--wait 30", healthy_after=3)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(probes, 3)
        self.assertEqual(r.stdout.count("Waiting up to 30 s"), 1)
        self.assertEqual(r.stdout.count("DOCTOR-RAN"), 1)
        self.assertNotIn("noisy", r.stdout + r.stderr)

    def test_bare_wait_defaults_to_180(self):
        r, _ = self.run_doctor("--wait", healthy_after=2)
        self.assertEqual(r.returncode, 0)
        self.assertIn("Waiting up to 180 s", r.stdout)

    def test_equals_form(self):
        r, _ = self.run_doctor("--wait=20", healthy_after=2)
        self.assertEqual(r.returncode, 0)
        self.assertIn("Waiting up to 20 s", r.stdout)

    def test_stays_unhealthy_returns_doctor_failure_after_deadline(self):
        r, probes = self.run_doctor("--wait 2", healthy_after=0, doctor_rc=1)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.count("DOCTOR-RAN"), 1)
        self.assertEqual(r.stdout.count("Waiting up to 2 s"), 1)
        self.assertGreaterEqual(probes, 2)
        self.assertLessEqual(probes, 4)

    def test_bad_arguments_are_a_usage_error(self):
        for args in ("--wait 0", "--wait=0", "--wait 3601", "--wait=abc", "--wait=", "--bogus", "--wait 5 extra"):
            with self.subTest(args=args):
                r, probes = self.run_doctor(args, healthy_after=1)
                self.assertEqual(r.returncode, 2)
                self.assertIn("Usage: vesselstackctl doctor [--wait [SECONDS]]", r.stderr)
                self.assertNotIn("DOCTOR-RAN", r.stdout)
                self.assertEqual(probes, 0)

    def test_bounds_are_accepted(self):
        for args in ("--wait 1", "--wait 3600"):
            with self.subTest(args=args):
                r, _ = self.run_doctor(args, healthy_after=1)
                self.assertEqual(r.returncode, 0)

    def test_dispatch_and_usage_mention_wait(self):
        text = CONTROLLER.read_text()
        self.assertIn('doctor) doctor_command "$@" ;;', text)
        self.assertIn("doctor [--wait [SECONDS]]", text)


if __name__ == "__main__":
    unittest.main()
