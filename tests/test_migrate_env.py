"""scripts/migrate.sh reads the settings file with common/env_file.py, never with `source`."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "migrate.sh"
BASH = shutil.which("bash")
ENV = {k: v for k, v in os.environ.items() if k != "TMPDIR"}


class MigrateSource(unittest.TestCase):
    def test_no_source_of_settings_file(self):
        text = SCRIPT.read_text()
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertIsNone(re.search(r'(^|[;&|]\s*)(source|\.)\s+"?\$\{?ENV_FILE', code, re.M))
        self.assertIn("env_file.py", code)
        self.assertIn("python3 -I", code)


@unittest.skipUnless(BASH, "bash not available")
class MigrateRuns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "root"
        (self.root / "config").mkdir(parents=True)
        self.marker = self.dir / "MARKER"
        self.env = self.dir / "vesselstack.env"

    def run_migrate(self, *args):
        return subprocess.run([BASH, str(SCRIPT), *args], capture_output=True, text=True,
                              env=ENV, cwd=self.dir)

    def test_good_file_reads_root(self):
        self.env.write_text("VESSELSTACK_ROOT=%s\n" % self.root)
        (self.root / "config" / "installed-version").write_text("0.4.0\n")
        r = self.run_migrate("--check", str(self.env), "0.5.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0.4.0 -> 0.5.0", r.stdout)

    def test_root_really_comes_from_file(self):
        # A downgrade is refused only if the version marker under the file's root was read.
        self.env.write_text("export VESSELSTACK_ROOT='%s'\n" % self.root)
        (self.root / "config" / "installed-version").write_text("0.9.0\n")
        r = self.run_migrate("--check", str(self.env), "0.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Downgrade", r.stderr)

    def test_command_line_is_never_executed(self):
        self.env.write_text("VESSELSTACK_ROOT=%s\ntouch %s\n" % (self.root, self.marker))
        r = self.run_migrate("--check", str(self.env), "0.5.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertIn("line 2", r.stderr)
        self.assertIn("E_SYNTAX", r.stderr)

    def test_expansion_is_never_executed(self):
        self.env.write_text("VESSELSTACK_ROOT=%s\nX=$(touch %s)\n" % (self.root, self.marker))
        r = self.run_migrate("--check", str(self.env), "0.5.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertIn("line 2", r.stderr)
        self.assertNotIn(str(self.marker), r.stderr)

    def test_missing_root_fails(self):
        self.env.write_text("OTHER=1\n")
        r = self.run_migrate("--check", str(self.env), "0.5.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("VESSELSTACK_ROOT", r.stderr)

    def test_missing_file_fails(self):
        r = self.run_migrate("--check", str(self.dir / "absent.env"), "0.5.0")
        self.assertNotEqual(r.returncode, 0)

    def test_parser_found_next_to_scripts_in_a_copied_tree(self):
        tree = self.dir / "tree"
        (tree / "scripts").mkdir(parents=True)
        (tree / "common").mkdir()
        shutil.copy(SCRIPT, tree / "scripts" / "migrate.sh")
        shutil.copy(ROOT / "common" / "env_file.py", tree / "common" / "env_file.py")
        self.env.write_text("VESSELSTACK_ROOT=%s\n" % self.root)
        r = subprocess.run([BASH, str(tree / "scripts" / "migrate.sh"), "--check", str(self.env), "0.5.0"],
                           capture_output=True, text=True, env=ENV, cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
