"""Restore rebuilds and snapshots the files the installer writes outside the two folders."""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = (ROOT / "scripts/vesselstackctl").read_text()
INSTALL = (ROOT / "install.sh").read_text()
LOADERS = ("env-load.sh", "env_file.py", "restore_journal.py")


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", CTL, re.M | re.S).group()


def installed_helpers():
    """(source relative to installer/scripts, folder variable, name, mode) of every root helper install.sh writes."""
    found = set()
    for mode, source, folder, name in re.findall(
            r'^install -m (\d{4})[^\n]*? "\$SCRIPT_DIR/([^"]+)" "\$(LIBEXEC_DIR|SBIN_DIR)/([^"]+)"$', INSTALL, re.M):
        source = source[len("scripts/"):] if source.startswith("scripts/") else "../" + source
        found.add((source, folder, name, mode))
    return found


class RestoreHelperListTests(unittest.TestCase):
    def shell(self, body):
        script = ('set -euo pipefail\nSYSTEM_ROOT=/x\nSYSTEMD_DIR=/x/etc/systemd/system\nSBIN_DIR=SBIN_DIR\n'
                  'LIBEXEC_DIR=LIBEXEC_DIR\nAGENT_STORE=/x/var/lib/vesselstack-agent-write/proposals.sqlite\n' +
                  function("restore_known_units") + function("restore_helper_map")
                  + function("restore_external_candidates") + body)
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout

    def test_every_installed_helper_is_rebuilt_and_snapshotted(self):
        helpers = installed_helpers()
        # vesselstack-firewall travels inside the archive, so it is published and not rebuilt.
        rebuilt = {h for h in helpers if h[2] != "vesselstack-firewall"}
        self.assertGreaterEqual({h[2] for h in helpers}, set(LOADERS) | {"vesselstack-update", "remediate.sh"})
        mapped = set()
        for line in self.shell("restore_helper_map\n").splitlines():
            source, target, mode = line.split("\t")
            folder, name = target.split("/")
            mapped.add((source, folder, name, mode))
        self.assertEqual(mapped, rebuilt)
        candidates = set(self.shell("restore_external_candidates\n").splitlines())
        for _, folder, name, _ in helpers:
            self.assertIn(f"{folder}/{name}", candidates)
        self.assertIn("/x/var/lib/vesselstack-agent-write/proposals.sqlite", candidates)


class RestoreHelperSyncTests(unittest.TestCase):
    """restore_sync_system_files for the settings loader, its parser and the journal helper."""

    def run_sync(self, release, snapshot=LOADERS, names=LOADERS):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name).resolve()
        libexec, journal, root, stage = base / "libexec", base / "journal", base / "root", base / "stage"
        for folder in (libexec, journal, root / "installer/scripts/lib", root / "installer/common", stage,
                       base / "systemd", base / "sbin"):
            folder.mkdir(parents=True)
        for name in names:
            (libexec / name).write_text("installed " + name)
        where = {"env-load.sh": root / "installer/scripts/lib", "env_file.py": root / "installer/common",
                 "restore_journal.py": root / "installer/scripts/lib", "socketcan-link.py": root / "installer/scripts"}
        for name in release:
            (where[name] / name).write_text("release " + name)
        # The inventory also holds the helpers that 0.19.0 already snapshotted.
        older = [base / "sbin/vesselstack-update"] + [libexec / n for n in (
            "deploy-chat.py", "remediate.sh", "record-backup-result", "vesselstack-alerts.py")]
        (journal / "inventory").write_text("".join(f"{p}\n" for p in older + [libexec / n for n in snapshot]))
        script = (f'set -euo pipefail\nSYSTEM_ROOT="{base}"\nSYSTEMD_DIR="{base}/systemd"\nSBIN_DIR="{base}/sbin"\n'
                  f'LIBEXEC_DIR="{libexec}"\n'
                  'systemctl() { :; }\nrestore_sync_file() { :; }\nrestore_durable_rename() { mv -f -- "$2" "$3"; }\n'
                  'id() { echo 1000; }\n'
                  + "".join(function(n) for n in ("restore_known_units", "restore_helper_map", "restore_journal_has_path",
                                                  "restore_external_validate_path", "restore_sync_system_files"))
                  + f'restore_sync_system_files "{journal}" "{stage}" "{root}"\n')
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {n: (libexec / n).read_text().split()[0] if (libexec / n).exists() else None for n in names}

    def test_release_with_the_files_replaces_them(self):
        self.assertEqual(self.run_sync(LOADERS), dict.fromkeys(LOADERS, "release"))

    def test_release_without_the_files_keeps_the_installed_ones(self):
        self.assertEqual(self.run_sync(()), dict.fromkeys(LOADERS, "installed"))

    def test_loader_and_parser_are_only_replaced_together(self):
        result = self.run_sync(("env-load.sh", "restore_journal.py"))
        self.assertEqual(result, {"env-load.sh": "installed", "env_file.py": "installed", "restore_journal.py": "release"})

    def test_journal_from_0_19_0_does_not_touch_files_it_has_no_copy_of(self):
        self.assertEqual(self.run_sync(LOADERS, snapshot=()), dict.fromkeys(LOADERS, "installed"))

    def test_socketcan_link_helper_is_replaced_by_a_release_that_has_it_and_kept_otherwise(self):
        # The SocketCAN unit starts through it. An older release (0.22.1 or earlier) has none, and a unit file that
        # a restore leaves in place may still name it, so it is never removed by a restore.
        link = ("socketcan-link.py",)
        self.assertEqual(self.run_sync(link, snapshot=link, names=link), {"socketcan-link.py": "release"})
        self.assertEqual(self.run_sync((), snapshot=link, names=link), {"socketcan-link.py": "installed"})
        # A journal from 0.22.1 or older has no copy of it: it is left alone.
        self.assertEqual(self.run_sync(link, snapshot=(), names=link), {"socketcan-link.py": "installed"})


if __name__ == "__main__":
    unittest.main()
