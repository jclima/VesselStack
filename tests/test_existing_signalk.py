import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = (ROOT / "install.sh").read_text(encoding="utf-8")
START = 'if [ "$SIGNALK_MODE" = existing ]; then'
END = "\nfi\n\n# Check the pinned plugin"
BLOCK = INSTALLER[INSTALLER.index(START) : INSTALLER.index(END, INSTALLER.index(START)) + 3]


class ExistingSignalkPreflightTests(unittest.TestCase):
    def run_block(self, url, curl_mode="ok"):
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "curl"
            log = Path(directory) / "curl.log"
            fake.write_text(
                "#!/bin/bash\n"
                f"printf '%s\\n' \"$*\" > {str(log)!r}\n"
                "case ${FAKE_CURL_MODE:-ok} in\n"
                "  auth) printf '401'; exit 22 ;;\n"
                "  not_found) printf '404'; exit 22 ;;\n"
                "  fail) exit 7 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            command = f'SIGNALK_MODE=existing; SIGNALK_URL={url!r}; {BLOCK}; printf "\\nURL=%s" "$SIGNALK_URL"'
            result = subprocess.run(
                ["bash", "-c", command],
                env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "FAKE_CURL_MODE": curl_mode},
                text=True,
                capture_output=True,
            )
            return result, log.read_text(encoding="utf-8") if log.exists() else ""

    def test_normalizes_root_and_preserves_proxy_prefix(self):
        result, target = self.run_block("http://host:3000/signalk///")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(target.split()[-1], "http://host:3000/signalk")
        self.assertEqual(result.stdout.strip(), "URL=http://host:3000")

        result, target = self.run_block("https://host/marine//")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(target.split()[-1], "https://host/marine/signalk")
        self.assertEqual(result.stdout.strip(), "URL=https://host/marine")

    def test_network_and_auth_failures_are_actionable_without_url(self):
        result, _ = self.run_block("http://example.invalid/private-fixture/signalk", "fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not be reached", result.stderr)
        self.assertNotIn("private-fixture", result.stderr)
        self.assertNotIn("example.invalid", result.stderr)

        result, _ = self.run_block("http://host/signalk", "auth")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP 401", result.stderr)

        result, _ = self.run_block("http://host/signalk", "not_found")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP 404", result.stderr)
        self.assertIn("base address", result.stderr)


if __name__ == "__main__":
    unittest.main()
