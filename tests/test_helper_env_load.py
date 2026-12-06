"""Helper scripts read the settings file with scripts/lib/env-load.sh, never with `source`."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "scripts" / "lib" / "env-load.sh"
PARSER = ROOT / "common" / "env_file.py"
BASH = shutil.which("bash")
ENV = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
CONVERTED = {
    "configure-hardware.sh": "ENV_FILE",
    "install-signalk-native.sh": "ENV_FILE",
    "bootstrap-influx.sh": "ENV_FILE",
    "memory-index.sh": "ENV_FILE",
    "reconcile-lifecycle.sh": "ENV_FILE",
    "vesselstack-update": "CONFIG_FILE",
}

GOOD = (
    "# comment\n"
    "PLAIN=value\n"
    "SPACES='a b  c'\n"
    "HASH='x#y'\n"
    "DOLLAR='$HOME $(touch nope) `id`'\n"
    "export EXPORTED=yes\n"
)


def run_load(loader, env_file, *extra, probe="PLAIN SPACES HASH DOLLAR EXPORTED"):
    script = (
        'source "$1" || exit 90; shift; f=$1; shift\n'
        'vs_load_env "$f" "$@"; rc=$?\n'
        'for k in %s; do printf "%%s=[%%s]\\n" "$k" "${!k-UNSET}"; done\n'
        'printf "exported=[%%s]\\n" "$(env | grep "^EXPORTED=" || true)"\n'
        'printf "plain_exported=[%%s]\\n" "$(env | grep "^PLAIN=" || true)"\n'
        "exit $rc\n" % probe
    )
    return subprocess.run([BASH, "-c", script, "x", str(loader), str(env_file), *extra],
                          capture_output=True, text=True, env=ENV, cwd=str(env_file.parent))


class LoadEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vs-envload-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.marker = self.tmp / "MARKER"

    def write(self, text, name="vesselstack.env"):
        path = self.tmp / name
        path.write_text(text)
        return path

    def test_good_file_loads_values_exactly(self):
        res = run_load(LOADER, self.write(GOOD))
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertIn("PLAIN=[value]", out)
        self.assertIn("SPACES=[a b  c]", out)
        self.assertIn("HASH=[x#y]", out)
        self.assertIn("DOLLAR=[$HOME $(touch nope) `id`]", out)
        self.assertIn("EXPORTED=[yes]", out)
        self.assertIn("exported=[EXPORTED=yes]", out)       # only `export KEY=` exports
        self.assertIn("plain_exported=[]", out)
        self.assertFalse((self.tmp / "nope").exists())

    def test_command_substitution_and_bare_command_are_refused(self):
        for bad in ("PLAIN=ok\nX=$(touch %s)\n" % self.marker,
                    "PLAIN=ok\ntouch %s\n" % self.marker,
                    "PLAIN=ok\nY=`touch %s`\n" % self.marker):
            res = run_load(LOADER, self.write(bad))
            self.assertNotEqual(res.returncode, 0, bad)
            self.assertFalse(self.marker.exists(), bad)
            self.assertIn("PLAIN=[UNSET]", res.stdout, "nothing may be half loaded")
            self.assertNotIn(str(self.marker), res.stderr)  # the message names line and code, not the value

    def test_missing_file_fails(self):
        res = run_load(LOADER, self.tmp / "absent.env")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("PLAIN=[UNSET]", res.stdout)

    def test_parser_found_next_to_the_loader(self):
        # The repository layout: scripts/lib/env-load.sh -> ../../common/env_file.py.
        res = run_load(LOADER, self.write("PLAIN=a\n"))
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_parser_derived_from_the_file_path(self):
        # An installed helper keeps only env-load.sh; the tree root comes from <root>/config/<file>.
        tree = self.tmp / "tree"
        (tree / "installer" / "scripts" / "lib").mkdir(parents=True)
        (tree / "common").mkdir()
        (tree / "config").mkdir()
        loader = tree / "installer" / "scripts" / "lib" / "env-load.sh"
        shutil.copy(LOADER, loader)
        shutil.copy(PARSER, tree / "common" / "env_file.py")
        cfg = tree / "config" / "vesselstack.env"
        cfg.write_text("PLAIN=derived\n")
        res = run_load(loader, cfg)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("PLAIN=[derived]", res.stdout)

    def test_no_parser_fails_and_content_never_chooses_the_root(self):
        tree = self.tmp / "tree"
        (tree / "installer" / "scripts" / "lib").mkdir(parents=True)
        (tree / "config").mkdir()
        loader = tree / "installer" / "scripts" / "lib" / "env-load.sh"
        shutil.copy(LOADER, loader)
        decoy = self.tmp / "decoy"
        (decoy / "common").mkdir(parents=True)
        (decoy / "common" / "env_file.py").write_text("import pathlib; pathlib.Path(%r).touch()\n" % str(self.marker))
        cfg = tree / "config" / "vesselstack.env"
        cfg.write_text("VESSELSTACK_ROOT=%s\nPLAIN=x\n" % decoy)
        res = run_load(loader, cfg)
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(self.marker.exists(), "the parser was taken from the file content")
        self.assertIn("Cannot find the settings parser", res.stderr)

    def test_explicit_parser_argument(self):
        res = run_load(LOADER, self.write("PLAIN=p\n"), str(PARSER))
        self.assertEqual(res.returncode, 0, res.stderr)
        res = run_load(LOADER, self.write("PLAIN=p\n"), str(self.tmp / "missing.py"))
        self.assertNotEqual(res.returncode, 0)


class ConvertedScripts(unittest.TestCase):
    def code(self, name):
        text = (ROOT / "scripts" / name).read_text()
        return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    def test_scripts_use_the_loader_and_do_not_source_the_settings(self):
        for name, var in CONVERTED.items():
            code = self.code(name)
            self.assertIn("vs_load_env", code, name)
            self.assertIn("env-load.sh", code, name)
            self.assertNotRegex(code, r'(?m)^\s*(source|\.)\s+"?\$\{?%s\b' % var, name)
            self.assertNotRegex(code, r"(?m)^\s*(source|\.)\s+\S*\.env\b", name)

    def test_loader_is_packaged(self):
        self.assertIn("scripts/lib/env-load.sh", (ROOT / "build-package.sh").read_text())

    def test_loader_syntax(self):
        self.assertEqual(subprocess.run([BASH, "-n", str(LOADER)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
