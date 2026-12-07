"""`vesselstackctl ha-setup`: the shell half (managed packages block, check_config gate, rollback), run on macOS and Linux.

The bash functions are cut out of scripts/vesselstackctl; docker is a stub whose check_config result is chosen per test."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "scripts/vesselstackctl").read_text()
SECTION = TEXT[TEXT.index("HA_BLOCK_BEGIN='"):TEXT.index("\nlan_firewall_report() {")]
BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")
DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in
  *"ps --status running"*) echo homeassistant ;;
  *check_config*) if [ -n "$CHECK_FAIL" ]; then echo "Invalid config: stubbed rejection"; exit 1; fi ;;
esac
exit 0
"""
STOCK = "default_config:\n\nfrontend:\n  themes: !include_dir_merge_named themes\n"
USER_HA = "homeassistant:\n  name: Home\n  unit_system: metric\n"
HTTP_BLOCK = ("# BEGIN VESSELSTACK MANAGED http bind - do not edit; remove with: sudo vesselstackctl lan dashboards\n"
              "http:\n  server_host: 127.0.0.1\n# END VESSELSTACK MANAGED http bind\n")


@unittest.skipUnless(BASH, "bash not available")
class HaSetupShellTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.root = self.base / "root"
        self.data = self.base / "data"
        self.sysroot = self.base / "sys"
        (self.root / "config").mkdir(parents=True)
        (self.data / "homeassistant").mkdir(parents=True)
        self.sysroot.mkdir()
        for name in ("ha-setup", "displays", "common"):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__", ".venv"))
        for p in (self.base, self.root, self.data, self.data / "homeassistant", self.root / "config"):
            p.chmod(0o755)
        self.cfg = self.data / "homeassistant/configuration.yaml"
        bindir = self.base / "bin"
        bindir.mkdir()
        (bindir / "docker").write_text(DOCKER)
        (bindir / "docker").chmod(0o755)
        self.calls = self.base / "calls"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SIGNALK", "VESSELSTACK", "BOAT", "TMPDIR"))}
        self.env.update(PATH=f"{bindir}:/usr/bin:/bin:/usr/sbin", CALLS=str(self.calls), CHECK_FAIL="",
                        BOAT_UNITS="us_customary", BOAT_NAME="Test Boat", SIGNALK_URL="http://127.0.0.1:9",
                        SIGNALK_READ_TOKEN="")

    def run_sh(self, call, stdin="", **env):
        prelude = ("set -uo pipefail\numask 022\n"
                   f'SYSTEM_ROOT="{self.sysroot}"\nVESSELSTACK_ROOT="{self.root}"\nVESSELSTACK_DATA="{self.data}"\n'
                   "COMPOSE=(docker compose)\n")
        script = prelude + SECTION + "\n" + call + "\n"
        r = subprocess.run([BASH, "-c", script], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, **env), timeout=120)
        return r.returncode, r.stdout, r.stderr

    def state(self, name="packages"):
        return self.run_sh(f"ha_block_state {name}")[1]

    def apply(self, *flags, **env):
        stdin = '{"engines": [{"id": "aft", "label": "Aft"}], "batteries": [], "tanks": []}'
        return self.run_sh(f"ha_setup_apply --yes --answers-stdin {' '.join(flags)}", stdin=stdin, **env)

    def calls_log(self):
        return self.calls.read_text() if self.calls.exists() else ""

    def test_state_and_write_unwrite_round_trip(self):
        self.cfg.write_text(STOCK)
        self.assertEqual(self.state(), "none")
        rc, out, err = self.run_sh("ha_pkg_write add </dev/null")
        self.assertEqual(rc, 0, err)
        text = self.cfg.read_text()
        self.assertTrue(text.startswith(STOCK))
        self.assertIn("packages: !include_dir_named vesselstack/packages", text)
        self.assertEqual(self.state(), "managed:")
        self.assertEqual(self.run_sh("ha_pkg_plan")[1], "noop")
        rc, out, err = self.run_sh("ha_pkg_unwrite </dev/null")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.cfg.read_text(), STOCK)

    def test_missing_file_is_created_with_the_stock_text(self):
        self.assertEqual(self.state(), "missing")
        self.assertEqual(self.run_sh("ha_pkg_plan")[1], "create")
        self.assertEqual(self.run_sh("ha_pkg_write create </dev/null")[0], 0)
        self.assertTrue(self.cfg.read_text().startswith("# Loads default set of integrations"))
        self.assertTrue((self.data / "homeassistant/automations.yaml").exists())

    def test_users_own_homeassistant_key_is_a_conflict_and_nothing_changes(self):
        self.cfg.write_text(USER_HA)
        self.assertEqual(self.state(), "conflict")
        rc, out, err = self.run_sh("ha_setup_apply_run 1 0 no 1 /dev/null")
        self.assertEqual(rc, 3)
        self.assertIn("packages: !include_dir_named vesselstack/packages", err)
        self.assertEqual(self.cfg.read_text(), USER_HA)
        self.assertFalse((self.data / "homeassistant/vesselstack").exists())

    def test_the_users_own_package_line_counts_as_manual(self):
        self.cfg.write_text("homeassistant:\n  packages: !include_dir_named vesselstack/packages\n")
        self.assertEqual(self.state(), "manual")
        self.assertEqual(self.run_sh("ha_pkg_plan")[1], "noop")

    def test_symlinked_configuration_is_unsafe_and_refused(self):
        real = self.base / "real.yaml"
        real.write_text(STOCK)
        self.cfg.symlink_to(real)
        self.assertEqual(self.state(), "unsafe")
        rc, out, err = self.run_sh("ha_setup_apply_run 1 0 no 1 /dev/null")
        self.assertEqual(rc, 3)
        self.assertEqual(real.read_text(), STOCK)

    def test_damaged_markers_are_broken(self):
        self.cfg.write_text(STOCK + "# BEGIN VESSELSTACK MANAGED packages - do not edit; remove with: sudo vesselstackctl ha-setup remove\n")
        self.assertEqual(self.state(), "broken")
        self.assertEqual(self.run_sh("ha_pkg_plan")[1], "broken")

    def test_http_block_is_left_alone_next_to_the_packages_block(self):
        self.cfg.write_text(STOCK + HTTP_BLOCK)
        self.assertEqual(self.state("packages"), "none")
        self.assertEqual(self.state("http"), "managed:127.0.0.1")
        self.assertEqual(self.run_sh("ha_pkg_write add </dev/null")[0], 0)
        self.assertEqual(self.state("http"), "managed:127.0.0.1")
        self.assertEqual(self.state("packages"), "managed:")
        self.assertIn(HTTP_BLOCK, self.cfg.read_text())
        self.assertEqual(self.run_sh("ha_pkg_unwrite </dev/null")[0], 0)
        self.assertEqual(self.cfg.read_text(), STOCK + HTTP_BLOCK)
        self.assertEqual(self.state("packages"), "none")

    def test_apply_success_commits_and_remove_restores_the_original_bytes(self):
        self.cfg.write_text(STOCK)
        rc, out, err = self.apply()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("/vesselstack-boat", out)
        self.assertIn("packages: !include_dir_named", self.cfg.read_text())
        self.assertTrue((self.root / "config/ha-setup.json").exists())
        log = self.calls_log()
        self.assertIn("check_config", log)
        self.assertIn("restart homeassistant", log)
        rc, out, err = self.run_sh("ha_setup_remove --yes")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.cfg.read_text(), STOCK)

    def test_check_config_rejection_restores_configuration_and_rolls_back_files(self):
        self.cfg.write_text(STOCK)
        rc, out, err = self.apply(CHECK_FAIL="1")
        self.assertNotEqual(rc, 0)
        self.assertIn("rejected", err)
        self.assertEqual(self.cfg.read_text(), STOCK)
        self.assertFalse((self.root / "config/ha-setup.json").exists())
        gen = self.data / "homeassistant/vesselstack"
        self.assertFalse(gen.exists() and any(p.is_file() for p in gen.rglob("*")))
        self.assertNotIn("restart homeassistant", self.calls_log())

    def test_no_restart_skips_the_restart(self):
        self.cfg.write_text(STOCK)
        rc, out, err = self.apply("--no-restart")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("restart homeassistant", self.calls_log())
        self.assertIn("was not restarted", out)


if __name__ == "__main__":
    unittest.main()
