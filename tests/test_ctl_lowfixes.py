"""Focused checks for low-severity vesselstackctl fixes: uninstall (LC-7), backup retention order (LC-9),
backup destination checks (LC-10), backup link checks (RS-L2), durable publish of restored system files
(RS-L3), the unit list a restore stops and starts again (RS-M3), the Compose file list (MQTT TLS override)
and the display tool's MQTT TLS environment.

Functions are extracted from scripts/vesselstackctl and run on their own under the bash on PATH (bash 3.2
on macOS is enough). GNU-only commands (stat -c, mountpoint) are replaced by shell functions. Uninstall
as a whole needs Linux with systemd and is checked at source level here.
"""
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"
JOURNAL_HELPER = ROOT / "scripts/lib/restore_journal.py"
GNU_TAR = "GNU tar" in subprocess.run(["tar", "--version"], capture_output=True, text=True).stdout


def extract(*names):
    text = CONTROLLER.read_text()
    out = []
    for name in names:
        match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
        if not match:
            raise AssertionError(f"{name} not found in {CONTROLLER}")
        out.append(match.group(0))
    return "\n".join(out)

# The write service's helpers have their own tests (test_agent_write_install.py).
AGENT_STUBS = 'agent_write_pause() { :; }; agent_write_resume() { :; }; agent_write_resnapshot() { :; }; agent_write_restore_ownership() { :; }; agent_write_release_check() { :; }; agent_write_restore_prepare() { :; }; agent_write_component_check() { :; }; agent_write_remove() { :; }; agent_write_revoke_note() { :; }; agent_write_warn_unconfirmed() { :; }\n'



class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        self.fakebin = self.base / "bin"
        self.fakebin.mkdir()

    def bash(self, script, env=None):
        full_env = dict(os.environ, PATH=f"{self.fakebin}:{os.environ['PATH']}")
        full_env.update(env or {})
        return subprocess.run(["bash", "-c", "set -u\n" + AGENT_STUBS + script], capture_output=True, text=True, env=full_env, timeout=60)


class PruneOrderTests(Base):
    """LC-9: retention keeps the newest by modification time, not by the clock-stamped name."""

    STAT = "stat() { python3 -c 'import os,sys; print(int(os.stat(sys.argv[-1]).st_mtime))' \"$@\"; }\n"

    def make(self, name, mtime):
        archive = self.base / "backups" / name
        archive.parent.mkdir(exist_ok=True)
        archive.write_text("x")
        (archive.parent / (name + ".sha256")).write_text("y")
        receipt_dir = self.base / "var/lib/vesselstack/backup-receipts"
        receipt_dir.mkdir(parents=True, exist_ok=True)
        (receipt_dir / name).write_text("receipt")
        os.utime(archive, (mtime, mtime))
        return archive

    def test_the_oldest_by_mtime_go_even_when_their_names_sort_last(self):
        now = int(time.time())
        # Names stamped by a clock that was wrong: the newest names are the oldest files.
        a = self.make("vesselstack-scheduled-20300101T000000Z-1.tar.gz", now - 4000)
        b = self.make("vesselstack-scheduled-20290101T000000Z-1.tar.gz", now - 3000)
        c = self.make("vesselstack-scheduled-19700101T000100Z-1.tar.gz", now - 2000)
        d = self.make("vesselstack-scheduled-19700101T000000Z-1.tar.gz", now - 1000)
        manual = self.make("vesselstack-19600101T000000Z-1.tar.gz", now - 9000)
        script = self.STAT + extract("prune_scheduled_backups") + f'\nprune_scheduled_backups "{a.parent}" 2 "{d}"\n'
        result = self.bash(script, env={"SYSTEM_ROOT": str(self.base)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(a.exists()); self.assertFalse(b.exists())
        self.assertFalse(Path(str(a) + ".sha256").exists())
        self.assertFalse((self.base / "var/lib/vesselstack/backup-receipts" / a.name).exists())
        self.assertFalse((self.base / "var/lib/vesselstack/backup-receipts" / b.name).exists())
        self.assertTrue(c.exists()); self.assertTrue(d.exists()); self.assertTrue(manual.exists())
        for kept in (c, d, manual):
            self.assertTrue((self.base / "var/lib/vesselstack/backup-receipts" / kept.name).exists())

    def test_equal_mtimes_fall_back_to_name_order_and_the_current_archive_is_kept(self):
        now = int(time.time()) - 100
        a = self.make("vesselstack-scheduled-20200101T000000Z-1.tar.gz", now)
        b = self.make("vesselstack-scheduled-20200102T000000Z-1.tar.gz", now)
        c = self.make("vesselstack-scheduled-20200103T000000Z-1.tar.gz", now)
        script = self.STAT + extract("prune_scheduled_backups") + f'\nprune_scheduled_backups "{a.parent}" 2 "{a}"\n'
        result = self.bash(script, env={"SYSTEM_ROOT": str(self.base)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(a.exists())  # just written: never removed
        self.assertFalse(b.exists())
        self.assertTrue(c.exists())  # one removal was due (3 - 2); the oldest by name is the current one, so the next goes
        self.assertTrue((self.base / "var/lib/vesselstack/backup-receipts" / a.name).exists())
        self.assertFalse((self.base / "var/lib/vesselstack/backup-receipts" / b.name).exists())
        self.assertTrue((self.base / "var/lib/vesselstack/backup-receipts" / c.name).exists())


class PurgeGuardTests(Base):
    """LC-7: purge refuses a symbolic link or a mount point before anything is removed."""

    def run_guard(self, *paths, mountpoint_rc=None, stat_devs=None):
        prefix = ""
        if mountpoint_rc is not None:
            prefix += f"mountpoint() {{ return {mountpoint_rc}; }}\n"
        if stat_devs is not None:
            prefix += "stat() { case \"${@: -1}\" in " + " ".join(f"'{p}') echo {d} ;;" for p, d in stat_devs.items()) + " *) return 1 ;; esac; }\n"
        quoted = " ".join(f"'{p}'" for p in paths)
        return self.bash(prefix + extract("uninstall_purge_guard") + f"\nuninstall_purge_guard {quoted}\n")

    def test_a_symbolic_link_is_refused(self):
        target = self.base / "elsewhere"; target.mkdir()
        link = self.base / "data"; link.symlink_to(target)
        result = self.run_guard(str(link), mountpoint_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn("is a symbolic link. Nothing was removed", result.stderr)

    def test_a_mount_point_is_refused_and_a_plain_or_missing_folder_passes(self):
        plain = self.base / "data"; plain.mkdir()
        refused = self.run_guard(str(plain), mountpoint_rc=0)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("is a mount point", refused.stderr)
        ok = self.run_guard(str(plain), str(self.base / "missing"), mountpoint_rc=1)
        self.assertEqual(ok.returncode, 0, ok.stderr)

    @unittest.skipIf(shutil.which("mountpoint"), "the stat fallback is used only without mountpoint")
    def test_without_mountpoint_a_different_device_than_the_parent_is_refused(self):
        plain = self.base / "data"; plain.mkdir()
        same = self.run_guard(str(plain), stat_devs={str(plain): 5, str(self.base): 5})
        self.assertEqual(same.returncode, 0, same.stderr)
        other = self.run_guard(str(plain), stat_devs={str(plain): 6, str(self.base): 5})
        self.assertEqual(other.returncode, 1)
        self.assertIn("is a mount point or could not be checked", other.stderr)


class UninstallSourceTests(unittest.TestCase):
    """LC-7 at source level: the full uninstall needs Linux with systemd and Docker."""

    def setUp(self):
        self.body = extract("uninstall_stack")

    def test_stopping_is_best_effort(self):
        self.assertIn('stop_stack || echo "WARNING:', self.body)
        self.assertNotRegex(self.body, r"\n    stop_stack\n")

    def test_the_guard_runs_before_anything_is_changed(self):
        guard = self.body.index("uninstall_purge_guard /opt/vesselstack /opt/vesselstack-data \"$SYSTEM_ROOT/var/lib/vesselstack\" || exit 1")
        self.assertLess(guard, self.body.index("remote_disable"))
        self.assertLess(guard, self.body.index("stop_stack"))

    def test_installer_output_and_state_are_removed(self):
        for path in ('"$SYSTEM_ROOT/etc/vesselstack/update.env"',
                     '"$SYSTEM_ROOT/etc/systemd/system.conf.d/60-vesselstack-watchdog.conf"',
                     '"$SYSTEM_ROOT/etc/systemd/journald.conf.d/60-vesselstack.conf"'):
            self.assertIn(path, self.body)
        self.assertIn('rm -rf -- /opt/vesselstack /opt/vesselstack-data "$SYSTEM_ROOT/var/lib/vesselstack"', self.body)
        installer = (ROOT / "install.sh").read_text()
        self.assertIn('"$SYSTEM_ROOT/etc/systemd/system.conf.d/60-vesselstack-watchdog.conf"', installer)
        self.assertIn('"$SYSTEM_ROOT/etc/systemd/journald.conf.d/60-vesselstack.conf"', installer)

    def test_what_is_kept_is_reported(self):
        self.assertIn("Kept: the Docker images", self.body)
        self.assertIn('"$VESSELSTACK_DATA".pre-restore-*', self.body)
        self.assertIn('"$VESSELSTACK_ROOT".failed-restore-*', self.body)


class BackupDestinationTests(Base):
    """LC-10: every /media or /mnt destination that is mounted is checked; an existing folder keeps its mode."""

    def test_an_already_mounted_destination_is_verified(self):
        script = ("mountpoint() { return 0; }\nexisting_ancestor() { echo /; }\n"
                  "verify_mounted_destination() { echo \"verify $1 $2\"; return 1; }\n"
                  + extract("check_backup_destination") + "\ncheck_backup_destination /mnt/usb/backups 0; echo rc=$?\n")
        result = self.bash(script, env={"VESSELSTACK_DATA": str(self.base)})
        self.assertIn("verify /mnt/usb/backups /mnt/usb", result.stdout)
        self.assertIn("rc=1", result.stdout)

    def test_an_existing_backup_folder_is_not_re_moded(self):
        self.assertIn('[ -d "$destination" ] || install -d -m 0700 -- "$destination"', extract("backup_stack"))
        self.assertNotIn('\n    install -d -m 0700 "$destination"\n', extract("backup_stack"))


class VerifyBackupLinkTests(Base):
    """RS-L2: a link whose target walks through another link member is resolved through it (checked in the
    listing, before extraction) and refused only when the resolved path leaves the tree, or the chain loops or is
    more than 40 links deep. A hard link is named from the archive root."""

    def checker(self):
        body = extract("verify_backup")
        return body.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]

    def run_check(self, members):
        archive = self.base / "b.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for name, kind, link in members:
                info = tarfile.TarInfo(name)
                if kind == "dir":
                    info.type = tarfile.DIRTYPE; info.mode = 0o755
                    bundle.addfile(info)
                elif kind == "file":
                    info.size = 0; info.mode = 0o644
                    bundle.addfile(info, fileobj=None)
                else:
                    info.type = tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE
                    info.linkname = link
                    bundle.addfile(info)
        script = self.base / "check.py"
        script.write_text(self.checker())
        return subprocess.run(["python3", "-I", str(script), str(archive), "/opt/vesselstack", "/opt/vesselstack-data",
                               "/etc/systemd/system", "/usr/local/sbin", "/etc/vesselstack/update.env",
                               "/var/lib/vesselstack-agent-write/proposals.sqlite"],
                              capture_output=True, text=True, timeout=30)

    R = "vesselstack-backup/opt/vesselstack"

    def refused(self, members, message="Unsafe link target", name=None):
        result = self.run_check([(self.R, "dir", None)] + members)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        # The member under test (the last one unless named) must be the one refused, not an earlier member.
        self.assertIn(message, result.stderr)
        self.assertIn(f": {name or members[-1][0]}", result.stderr)

    def test_a_link_through_another_link_that_stays_inside_passes(self):
        # node_modules after npm link or workspaces: .bin/x -> ../pkg/bin/x, and pkg is itself a link.
        nm = f"{self.R}/node-red/node_modules"
        result = self.run_check([(self.R, "dir", None), (f"{self.R}/node-red", "dir", None), (nm, "dir", None),
                                 (f"{nm}/real-pkg", "dir", None), (f"{nm}/real-pkg/bin", "dir", None),
                                 (f"{nm}/real-pkg/bin/x", "file", None),
                                 (f"{nm}/pkg", "sym", "real-pkg"), (f"{nm}/.bin", "dir", None),
                                 (f"{nm}/.bin/x", "sym", "../pkg/bin/x"),
                                 (f"{nm}/.bin/y", "sym", "../pkg/../pkg/bin/../bin/x")])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_link_through_another_link_that_escapes_is_refused(self):
        R = self.R
        # l1 alone resolves to the tree's top; walking two levels up through it leaves the tree.
        self.refused([(f"{R}/a", "dir", None), (f"{R}/a/b", "dir", None), (f"{R}/a/b/l1", "sym", "../.."),
                      (f"{R}/l2", "sym", "a/b/l1/../..")])
        self.refused([(f"{R}/a", "dir", None), (f"{R}/a/b", "dir", None), (f"{R}/a/b/c", "dir", None),
                      (f"{R}/a/b/c/l", "sym", "../../.."), (f"{R}/m", "sym", "a/b/c/l/../../etc")])
        # Each "up" stays inside on its own; chained they climb out to vesselstack-backup/etc.
        self.refused([(f"{R}/a", "dir", None), (f"{R}/a/b", "dir", None), (f"{R}/a/up", "sym", ".."),
                      (f"{R}/a/b/up", "sym", ".."), (f"{R}/a/b/x", "sym", "up/up/../../etc")])
        # A link to a link that points out.
        self.refused([(f"{R}/d", "dir", None), (f"{R}/d/a", "sym", ".."), (f"{R}/b", "sym", "d/a/../etc")])
        # Above the archive root.
        self.refused([(f"{R}/deep", "sym", "../../../../../vesselstack-backup/opt/vesselstack")])

    def test_a_loop_is_refused(self):
        self.refused([(f"{self.R}/l1", "sym", "l2"), (f"{self.R}/l2", "sym", "l1")], "a loop", f"{self.R}/l1")
        self.refused([(f"{self.R}/self", "sym", "self/x")], "a loop")

    def test_a_hard_link_to_a_symbolic_link_is_refused(self):
        # s stays inside from its own folder; the same text read from R (where h sits) would not.
        R = self.R
        self.refused([(f"{R}/a", "dir", None), (f"{R}/a/b", "dir", None), (f"{R}/a/b/c", "dir", None),
                      (f"{R}/a/b/c/s", "sym", "../../x"), (f"{R}/h", "hard", f"{R}/a/b/c/s")],
                     "Unsafe hard link to a symbolic link")

    def test_a_link_to_another_link_and_a_root_relative_hard_link_pass(self):
        result = self.run_check([(self.R, "dir", None), (f"{self.R}/a", "dir", None), (f"{self.R}/a/file", "file", None),
                                 (f"{self.R}/a/l1", "sym", "file"), (f"{self.R}/l2", "sym", "a/l1"),
                                 (f"{self.R}/hard", "hard", f"{self.R}/a/file")])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_hard_link_out_of_the_tree_is_refused(self):
        result = self.run_check([(self.R, "dir", None), (f"{self.R}/hard", "hard", "etc/shadow")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe link target", result.stderr)

    # Backups made by 0.9.1 and earlier: GNU tar's default transform scope also prefixed every symbolic
    # link target with "vesselstack-backup/". The verifier strips exactly that one prefix (as the restore's
    # extract transform does) and then applies every rule to what is left.
    L = "vesselstack-backup/"

    def node_modules(self, bin_link, pkg_link="js-yaml"):
        nm = f"{self.R}/node_modules"
        return [(self.R, "dir", None), (nm, "dir", None), (f"{nm}/js-yaml", "dir", None),
                (f"{nm}/js-yaml/bin", "dir", None), (f"{nm}/js-yaml/bin/js-yaml.js", "file", None),
                (f"{nm}/alias", "sym", pkg_link), (f"{nm}/.bin", "dir", None), (f"{nm}/.bin/js-yaml", "sym", bin_link)]

    def test_a_new_format_relative_bin_link_passes(self):
        result = self.run_check(self.node_modules("../js-yaml/bin/js-yaml.js"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_legacy_bin_link_passes(self):
        result = self.run_check(self.node_modules(self.L + "../js-yaml/bin/js-yaml.js", self.L + "js-yaml"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_legacy_link_through_another_legacy_link_passes(self):
        # .bin/js-yaml walks through alias, itself a legacy link: the hop must use the stripped target too.
        result = self.run_check(self.node_modules(self.L + "../alias/bin/js-yaml.js", self.L + "js-yaml"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_legacy_target_that_escapes_after_stripping_is_refused(self):
        self.refused([(f"{self.R}/out", "sym", self.L + "../../../etc")])
        self.refused([(f"{self.R}/d", "dir", None), (f"{self.R}/d/up", "sym", self.L + ".."),
                      (f"{self.R}/x", "sym", self.L + "d/up/../etc")])

    def test_a_legacy_absolute_target_is_refused(self):
        # Old archives stored /etc/shadow as "vesselstack-backup//etc/shadow"; stripped it is absolute again.
        self.refused([(f"{self.R}/abs", "sym", self.L + "/etc/shadow")], "Unsafe absolute link")
        self.refused([(f"{self.R}/abs", "sym", "/etc/shadow")], "Unsafe absolute link")

    def test_a_legacy_loop_is_refused(self):
        self.refused([(f"{self.R}/l1", "sym", self.L + "l2"), (f"{self.R}/l2", "sym", self.L + "l1")], "a loop", f"{self.R}/l1")

    def test_a_real_relative_loop_is_still_refused(self):
        self.refused([(f"{self.R}/a", "dir", None), (f"{self.R}/a/l", "sym", "../b"), (f"{self.R}/b", "sym", "a/l")],
                     "a loop", f"{self.R}/a/l")

    def test_only_one_prefix_is_stripped(self):
        # After one strip "vesselstack-backup/x" is read from R, which has no vesselstack-backup folder: it stays
        # inside the tree only as a dangling name, so it passes; the restore writes the same text.
        result = self.run_check([(self.R, "dir", None), (f"{self.R}/twice", "sym", self.L + self.L + "x")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.refused([(f"{self.R}/twice", "sym", self.L + self.L + "../../../../etc")])


class BackupTransformTests(Base):
    """The backup prefixes member names and hard link targets but never symbolic link targets; the restore strips
    the legacy prefix from symbolic link targets only. The restore side is run here when GNU tar is available;
    the backup side is checked with GNU tar in tests/test-lifecycle.sh."""

    def test_create_leaves_symbolic_link_targets_alone(self):
        body = extract("backup_stack")
        self.assertIn("--transform 's,^,vesselstack-backup/,S'", body)
        self.assertNotIn("--transform 's,^,vesselstack-backup/,'", body)

    def test_restore_extraction_asks_tar_for_the_symbolic_link_only_transform(self):
        body = extract("restore_extract")
        self.assertIn('"--preserve-permissions", "--transform", "s,^vesselstack-backup/,,RHs"]', body)

    @unittest.skipUnless(shutil.which("gtar") or GNU_TAR, "needs GNU tar")
    def test_restore_strips_the_legacy_prefix_from_symbolic_link_targets_only(self):
        if not GNU_TAR:
            (self.fakebin / "tar").symlink_to(shutil.which("gtar"))
        prefix = "vesselstack-backup/"
        archive = self.base / "backup.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name, kind, target in (("file", tarfile.REGTYPE, ""),
                                       ("legacy", tarfile.SYMTYPE, prefix + "file"),
                                       ("plain", tarfile.SYMTYPE, "other/file"),
                                       ("hard", tarfile.LNKTYPE, prefix + "file")):
                info = tarfile.TarInfo(prefix + name)
                info.type, info.linkname = kind, target
                # restore_extract passes --same-owner, so a normal user can only unpack its own files.
                info.uid, info.gid = os.geteuid(), os.getegid()
                tar.addfile(info)
        stage = self.base / "stage"
        stage.mkdir()
        result = self.bash(extract("restore_extract") + f'\nrestore_extract "{archive}" "{stage}"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, hashlib.sha256(archive.read_bytes()).hexdigest() + "\n")
        out = stage / "vesselstack-backup"
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["file", "hard", "legacy", "plain"])
        self.assertEqual(os.readlink(out / "legacy"), "file")
        self.assertEqual(os.readlink(out / "plain"), "other/file")
        self.assertTrue((out / "hard").samefile(out / "file"))


class DurableRenameTests(Base):
    """RS-L3: restored system files are flushed before and after the rename into place."""

    def setUp(self):
        super().setUp()
        self.journal = self.base / "journal"; self.journal.mkdir()
        shutil.copy(JOURNAL_HELPER, self.journal / "restore_journal.py")
        self.target_dir = self.base / "etc"; self.target_dir.mkdir()

    def test_a_file_and_a_link_are_renamed_into_place(self):
        tmp = self.target_dir / ".restore-publish.1"; tmp.write_text("new")
        link_tmp = self.target_dir / ".restore-publish.2"; link_tmp.symlink_to("/nonexistent/unit")
        script = extract("restore_durable_rename") + (
            f'\nrestore_durable_rename "{self.journal}" "{tmp}" "{self.target_dir}/unit.service" && '
            f'restore_durable_rename "{self.journal}" "{link_tmp}" "{self.target_dir}/link.service" && echo done\n')
        result = self.bash(script)
        self.assertEqual(result.stdout.strip(), "done", result.stderr)
        self.assertEqual((self.target_dir / "unit.service").read_text(), "new")
        self.assertTrue((self.target_dir / "link.service").is_symlink())
        self.assertFalse(tmp.exists()); self.assertFalse(link_tmp.is_symlink())

    def test_every_publish_site_uses_it(self):
        text = CONTROLLER.read_text()
        self.assertEqual(text.count('restore_durable_rename "$journal" "$tmp"'), 4)
        for name in ("restore_publish_externals", "restore_restore_externals", "restore_sync_system_files", "restore_install_controller"):
            body = extract(name)
            self.assertIn('restore_durable_rename "$journal" "$tmp"', body)
            self.assertNotIn('mv -f -- "$tmp"', body)


class WriterUnitsTests(Base):
    """RS-M3: the units a restore stops include loaded vesselstack-* units that are not in the known list."""

    FUNCS = ("restore_known_units", "restore_not_a_writer", "restore_writer_candidate_units", "restore_writer_units",
             "restore_load_writer_units", "restore_load_writer_units_checked")

    def fake_systemctl(self, body):
        path = self.fakebin / "systemctl"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def load(self):
        script = extract(*self.FUNCS) + '\nrestore_load_writer_units && printf "%s\\n" "${restore_writer_list[@]}"\n'
        return self.bash(script)

    def test_loaded_units_are_added_once_and_the_firewall_and_socketcan_never(self):
        self.fake_systemctl("cat <<'EOF'\nvesselstack-owner-logger.service loaded active running Owner logger\n"
                            "vesselstack-chat.service loaded active running Chat\n"
                            "vesselstack-firewall.service loaded active exited Firewall\n"
                            "vesselstack-socketcan.service loaded active exited CAN\n"
                            "vesselstack-bluetooth@0.service loaded active running Bluetooth root\n"
                            "vesselstack-bluetooth@1000.service loaded active running Bluetooth Signal K\n"
                            "vesselstack-x.mount loaded active mounted odd\n"
                            "not-ours.service loaded active running x\nEOF\n")
        result = self.load()
        self.assertEqual(result.returncode, 0, result.stderr)
        units = result.stdout.split()
        self.assertEqual(len(units), 17, units)
        self.assertEqual(units.count("vesselstack-owner-logger.service"), 1)
        self.assertEqual(units.count("vesselstack-chat.service"), 1)
        for absent in ("vesselstack-firewall.service", "vesselstack-socketcan.service", "vesselstack-bluetooth@0.service",
                       "vesselstack-bluetooth@1000.service", "vesselstack-x.mount", "not-ours.service"):
            self.assertNotIn(absent, units)

    def test_a_failing_systemctl_leaves_the_known_list(self):
        self.fake_systemctl("echo 'vesselstack-owner.service loaded active running x'\nexit 1\n")
        result = self.load()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.split()), 16)
        self.assertNotIn("vesselstack-owner.service", result.stdout)

    def test_known_units_include_managed_proxies_and_exclude_owner_units(self):
        self.fake_systemctl("echo 'vesselstack-owner.service loaded active running x'\n")
        result = self.bash(extract("restore_known_units") + "\nrestore_known_units\n")
        self.assertNotIn("vesselstack-owner.service", result.stdout)
        self.assertEqual(len(result.stdout.split()), 21)
        self.assertIn("vesselstack-bluetooth@0.service", result.stdout)
        self.assertIn("vesselstack-bluetooth@1000.service", result.stdout)


class QuiescedRestartTests(Base):
    """RS-M3 follow-through: the units started again after a restore are exactly the ones recorded as stopped
    (journal quiesced-units), so a loaded owner unit that was running comes back and one that was inactive
    stays stopped."""

    FUNCS = WriterUnitsTests.FUNCS + ("restore_systemd_running", "restore_unit_idle", "restore_record_quiesced",
                                      "restore_stop_writers", "restore_unit_start", "restore_start_quiesced",
                                      "restore_resume_quiesced")

    def setUp(self):
        super().setUp()
        self.state = self.base / "state"; self.state.mkdir()
        self.log = self.base / "log"
        (self.base / "run/systemd/system").mkdir(parents=True)
        self.systemd = self.base / "etc/systemd/system"; self.systemd.mkdir(parents=True)
        self.journal = self.base / "journal"; self.journal.mkdir()
        for unit, active in (("vesselstack-owner-logger.service", True), ("vesselstack-owner-idle.service", False),
                             ("vesselstack-chat.service", True), ("vesselstack-control-panel.service", False),
                             ("vesselstack-x@1.service", True)):
            (self.state / unit).write_text("active" if active else "inactive")
            # A template instance has no file of its own in SYSTEMD_DIR (only vesselstack-x@.service).
            if "@" not in unit:
                (self.systemd / unit).write_text("[Unit]\n")
        path = self.fakebin / "systemctl"
        path.write_text(f"""#!/bin/sh
S={self.state}; L={self.log}
case "$1" in
list-units) for f in "$S"/*; do printf '%s loaded %s running x\\n' "${{f##*/}}" "$(cat "$f")"; done ;;
show) unit=$5; cat "$S/$unit" 2>/dev/null || echo inactive ;;
is-active) [ "$(cat "$S/$3" 2>/dev/null)" = active ] ;;
stop) echo "stop $2" >> "$L"; [ ! -f "$S/$2" ] || echo inactive > "$S/$2" ;;
start|restart) echo "$1 $2" >> "$L"; echo active > "$S/$2" ;;
*) exit 0 ;;
esac
""")
        path.chmod(0o755)

    def run_restore(self, restart):
        script = extract(*self.FUNCS) + f"""
restore_sync_file() {{ :; }}
restore_writer_list_error() {{ echo "list error" >&2; }}
SYSTEM_ROOT="{self.base}"; SYSTEMD_DIR="{self.systemd}"; journal="{self.journal}"
restore_quiesced='' restore_stopped_units=''
: > "$journal/quiesced-units"
restore_stop_writers "$journal" 1 || exit 3
: > "{self.log}"
{restart}
"""
        result = self.bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.log.read_text().split("\n") if self.log.exists() else []

    def assert_restarted_only_what_ran(self, lines):
        started = {line.split()[1] for line in lines if line.startswith(("start ", "restart "))}
        running = {"vesselstack-owner-logger.service", "vesselstack-chat.service", "vesselstack-x@1.service"}
        self.assertEqual(started, running, lines)
        self.assertEqual(sorted((self.journal / "quiesced-units").read_text().split()), sorted(running))

    def test_the_rollback_starts_the_recorded_units_only(self):
        self.assert_restarted_only_what_ran(self.run_restore(
            'restore_quiesced=$(cat "$journal/quiesced-units"); restore_start_quiesced'))

    def test_the_commit_starts_the_recorded_units_only(self):
        self.assert_restarted_only_what_ran(self.run_restore("restore_resume_quiesced"))


class ComposeFilesTests(Base):
    """The MQTT TLS override is passed to Compose exactly when the installer left it in place."""

    def snippet(self):
        body = extract("load_config")
        return body[body.index("    # File presence is the switch"):body.index("\n}\n")]

    def run_snippet(self, with_tls):
        root = self.base / ("root-tls" if with_tls else "root"); root.mkdir()
        (root / "compose.yml").write_text("services: {}\n")
        if with_tls:
            (root / "compose.mqtt-tls.yml").write_text("services: {}\n")
        script = (f'VESSELSTACK_ROOT="{root}"; ENV_FILE=/x.env; COMPOSE=(docker compose)\n' + self.snippet() +
                  '\nprintf "%s\\n" "${COMPOSE[@]}"; echo --; printf "%s\\n" "${COMPOSE_FILES[@]}"\n')
        result = self.bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        compose, files = result.stdout.split("--\n")
        return compose.split(), files.split(), root

    def test_the_override_follows_the_file(self):
        compose, files, root = self.run_snippet(False)
        self.assertEqual(files, ["-f", f"{root}/compose.yml"])
        self.assertEqual(compose[-2:], ["-f", f"{root}/compose.yml"])
        compose, files, root = self.run_snippet(True)
        self.assertEqual(files, ["-f", f"{root}/compose.yml", "-f", f"{root}/compose.mqtt-tls.yml"])
        self.assertEqual(compose[-4:], files)

    def test_the_bluetooth_override_follows_its_file(self):
        root = self.base / "root-bt"; root.mkdir()
        (root / "compose.yml").write_text("services: {}\n")
        (root / "compose.homeassistant-bluetooth.yml").write_text("services: {}\n")
        script = (f'VESSELSTACK_ROOT="{root}"; ENV_FILE=/x.env; COMPOSE=(docker compose)\n' + self.snippet() +
                  '\nprintf "%s\\n" "${COMPOSE_FILES[@]}"\n')
        result = self.bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["-f", f"{root}/compose.yml", "-f", f"{root}/compose.homeassistant-bluetooth.yml"])

    def test_the_recovery_override_follows_its_file(self):
        root = self.base / "root-btr"; root.mkdir()
        (root / "compose.yml").write_text("services: {}\n")
        (root / "compose.homeassistant-bluetooth.yml").write_text("services: {}\n")
        (root / "compose.homeassistant-bluetooth-recovery.yml").write_text("services: {}\n")
        script = (f'VESSELSTACK_ROOT="{root}"; ENV_FILE=/x.env; COMPOSE=(docker compose)\n' + self.snippet() +
                  '\nprintf "%s\\n" "${COMPOSE_FILES[@]}"\n')
        result = self.bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["-f", f"{root}/compose.yml", "-f", f"{root}/compose.homeassistant-bluetooth.yml",
                                                 "-f", f"{root}/compose.homeassistant-bluetooth-recovery.yml"])

    def test_no_compose_call_names_compose_yml_alone(self):
        text = CONTROLLER.read_text()
        self.assertEqual(text.count('"$VESSELSTACK_ROOT/compose.yml"'), 1)
        self.assertNotIn("docker compose --env-file \"$ENV_FILE\" -f", text)
        self.assertIn('"${COMPOSE_FILES[@]}" rm --stop --force node-exporter', text)


class DisplayEnvTests(unittest.TestCase):
    def test_the_display_tool_gets_the_mqtt_tls_settings(self):
        body = extract("display_command")
        for key in ('MQTT_TLS_ENABLE="${MQTT_TLS_ENABLE:-false}"', 'MQTT_TLS_PORT="${MQTT_TLS_PORT:-8883}"',
                    'VESSELSTACK_ROOT="$VESSELSTACK_ROOT"'):
            self.assertIn(key, body)


if __name__ == "__main__":
    unittest.main()
