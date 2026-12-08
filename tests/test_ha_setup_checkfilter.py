"""`hasetup.py check-summary`: check_config output is reduced to masked error-header lines (synthetic values only)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "ha-setup/hasetup.py"
SECRET_A = "synthetic-alpha-secret-111"
SECRET_B = "synthetic-beta-secret-222"
SHORT = "abc"


class CheckSummaryTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.data = Path(td.name)
        cfg = self.data / "homeassistant"
        (cfg / "vesselstack").mkdir(parents=True)
        (cfg / "vesselstack/secrets.yaml").write_text(
            f'signalk_auth: "Bearer {SECRET_A}"\nshort_one: {SHORT}\n')
        (cfg / "secrets.yaml").write_text(f"other: {SECRET_B}  # note\n")

    def run_tool(self, text, *extra, baseline=""):
        env = dict(os.environ, HA_CHECK_BASELINE=baseline)
        r = subprocess.run([sys.executable, "-I", "-B", str(TOOL), "check-summary", "--root", str(ROOT),
                            "--data", str(self.data), *extra], input=text.encode(), capture_output=True, env=env)
        return r.returncode, r.stdout.decode(), r.stderr.decode()

    def test_secrets_are_masked_wherever_they_occur_and_only_headers_are_kept(self):
        text = (f"Testing configuration\nInvalid config for 'x': got {SECRET_A} and {SECRET_B}\n"
                f"  noise line with {SECRET_A}\nIncorrect config: password: hunter22-synthetic\n"
                f"Failed config\n  token: other-synthetic-token\nPlatform error sensor - api_key = zzzz-synthetic\n"
                f"Integration error: Authorization: Bearer free.form.bearer\nSecret my_key not defined\n")
        rc, out, err = self.run_tool(text, "--exit-code", "1")
        self.assertEqual(rc, 1)
        for leaked in (SECRET_A, SECRET_B, "hunter22", "other-synthetic", "zzzz", "free.form", "noise line"):
            self.assertNotIn(leaked, out + err)
        self.assertIn("Invalid config for 'x': got *** and ***", out)
        self.assertIn("Secret my_key not defined", out)
        self.assertIn("password: ***", out)
        self.assertLessEqual(len(out.splitlines()), 20)

    def test_short_values_are_not_masked(self):
        rc, out, _ = self.run_tool(f"Invalid config: value {SHORT} here\n", "--exit-code", "1")
        self.assertIn(f"value {SHORT} here", out)

    def test_control_characters_and_escapes_are_stripped(self):
        text = "Invalid config: \x1b[31mred\x1b[0m\x07\x00 text\x9b\r\x1b]0;title\x07Failed config tail\n"
        rc, out, _ = self.run_tool(text, "--exit-code", "1")
        self.assertEqual(rc, 1)
        self.assertNotRegex(out, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
        self.assertIn("red", out)
        self.assertIn("Failed config tail", out)

    def test_output_is_capped(self):
        text = "".join(f"Invalid config for 'item{i}'\n" for i in range(60))
        rc, out, _ = self.run_tool(text, "--exit-code", "1")
        self.assertEqual(len(out.splitlines()), 20)

    def test_clean_output_passes_and_partial_success_fails_even_with_exit_zero(self):
        self.assertEqual(self.run_tool("Testing configuration at /config\n", "--exit-code", "0")[0], 0)
        rc, out, _ = self.run_tool("Incorrect config: Setup of package 'p' failed\nSuccessful config (partial)\n",
                                   "--exit-code", "0")
        self.assertEqual(rc, 1)
        self.assertIn("Setup of package", out)

    def test_nonzero_exit_without_a_readable_line_fails_with_a_generic_message(self):
        rc, out, _ = self.run_tool("something odd\n", "--exit-code", "7")
        self.assertEqual(rc, 1)
        self.assertIn("exit 7", out)
        self.assertNotIn("something odd", out)

    def test_baseline_lines_are_normalised_and_compared(self):
        rc, base, _ = self.run_tool(f"Incorrect config: Invalid config for 'a' at configuration.yaml, line 3 {SECRET_A}\n",
                                    "--exit-code", "0", "--emit-baseline")
        self.assertEqual(rc, 0)
        self.assertNotIn(SECRET_A, base)
        self.assertIn("line N", base)
        same = "Incorrect config: Invalid config for 'a' at configuration.yaml, line 99 " + SECRET_A + "\n"
        args = ("--exit-code", "0", "--baseline-state", "ok", "--baseline-rc", "0")
        self.assertEqual(self.run_tool(same, *args, baseline=base.strip())[0], 3)
        rc, out, _ = self.run_tool(same + "Setup of package 'q' failed: dup\n", *args, baseline=base.strip())
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip(), "Setup of package 'q' failed: dup")

    def test_unusable_baseline_run_is_not_a_baseline(self):
        self.assertEqual(self.run_tool("no such container\n", "--exit-code", "125", "--emit-baseline")[0], 4)

    def test_unreadable_secrets_files_are_ignored(self):
        (self.data / "homeassistant/secrets.yaml").unlink()
        (self.data / "homeassistant/vesselstack/secrets.yaml").unlink()
        rc, out, _ = self.run_tool("Invalid config: x\n", "--exit-code", "1")
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
