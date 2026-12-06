"""prepare-offline-bundle.sh: the finished bundle survives the script's EXIT trap.

The build section (from FINAL_OUTPUT= to the end of the script) runs on its own under the bash on
PATH (bash 3.2 on macOS is enough) with pip, docker and the hash/lock helpers replaced by shell
functions. A regression here once let the EXIT trap, which expanded $OUTPUT at exit after OUTPUT had
been set to the final directory, delete the bundle it had just written.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/prepare-offline-bundle.sh"

STUBS = r'''
set -euo pipefail
python3() { :; }
docker() { :; }
require_lock() { :; }
check_wheels_against_lock() { :; }
sha256_only() { echo 0000; }
sha256_of() { printf '0000  %s\n' "$1"; }
check_manifest() { [ "${FAIL_MANIFEST:-0}" -eq 0 ]; }
FORCE=0 NATIVE=1 VERSION=0.0.0-test IMAGE_PLATFORM=linux/arm64 IMAGES=
PLATFORMS=()
'''


def build_section():
    text = SCRIPT.read_text()
    start = text.index("FINAL_OUTPUT=${OUTPUT%/}")
    return text[start:]


class OfflineBundleOutputTest(unittest.TestCase):
    def run_build(self, base, fail_manifest=False):
        output = base / "bundle"
        script = STUBS + f'ROOT={str(ROOT)!r}\nLOCK={str(ROOT / "boat-chat/requirements.lock")!r}\n' \
            + f'OUTPUT={str(output)!r}\n' + build_section()
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "FAIL_MANIFEST": "1" if fail_manifest else "0"}
        result = subprocess.run(["bash", "-c", script], cwd=base, env=env,
                                capture_output=True, text=True, timeout=60)
        return output, result

    def leftovers(self, base):
        return sorted(p.name for p in base.iterdir() if ".tmp." in p.name or ".old." in p.name)

    def test_finished_bundle_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            output, result = self.run_build(base)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((output / "BUNDLE_INFO").is_file(), result.stdout + result.stderr)
            self.assertIn("lock_sha256=", (output / "BUNDLE_INFO").read_text())
            self.assertTrue((output / "MANIFEST.sha256").is_file())
            self.assertEqual(self.leftovers(base), [])

    def test_rebuild_replaces_earlier_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            output, first = self.run_build(base)
            self.assertEqual(first.returncode, 0, first.stderr)
            output, second = self.run_build(base)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertTrue((output / "BUNDLE_INFO").is_file())
            self.assertEqual(self.leftovers(base), [])

    def test_failed_build_cleans_up_and_keeps_earlier_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            output, first = self.run_build(base)
            self.assertEqual(first.returncode, 0, first.stderr)
            before = (output / "BUNDLE_INFO").read_text()
            output, failed = self.run_build(base, fail_manifest=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((output / "BUNDLE_INFO").read_text(), before)
            self.assertEqual(self.leftovers(base), [])

    def test_exit_trap_never_names_the_final_output(self):
        section = build_section()
        traps = [line for line in section.splitlines() if line.lstrip().startswith("trap ")]
        self.assertTrue(traps)
        for line in traps:
            self.assertNotIn("$OUTPUT", line)
            self.assertNotIn("$FINAL_OUTPUT", line)
        self.assertIn("trap - EXIT", section)


if __name__ == "__main__":
    unittest.main()
