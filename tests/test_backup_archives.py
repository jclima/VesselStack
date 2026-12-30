from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("backup_archives", ROOT / "control-panel/backup_archives.py")
assert spec and spec.loader
archives = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archives)


def make_archive(folder: Path, name: str, payload: bytes = b"hello") -> Path:
    path = folder / name
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("settings.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    path.with_name(path.name + ".sha256").write_text(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n", encoding="ascii"
    )
    return path


class BackupArchiveTests(unittest.TestCase):
    def test_inventory_is_bounded_and_separates_scheduled_and_manual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            scheduled = make_archive(folder, "vesselstack-scheduled-20261218T120000Z-1.tar.gz")
            manual = make_archive(folder, "vesselstack-20261218T130000Z-2.tar.gz")
            os.utime(scheduled, (100, 100))
            os.utime(manual, (200, 200))
            result = archives.inventory(folder, folder, mounted=True)
            self.assertEqual([row["kind"] for row in result["archives"]], ["manual", "scheduled"])
            self.assertEqual(result["archives"][0]["filename"], manual.name)
            self.assertEqual(result["archives"][1]["filename"], scheduled.name)
            self.assertGreater(result["total_bytes"], 0)
            self.assertIsNotNone(result["free_bytes"])

    def test_inventory_lists_pre_update_copies_as_their_own_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = make_archive(folder, "vesselstack-pre-update-20261218T120000Z-1.tar.gz")
            rows = archives.inventory(folder, folder, mounted=True)["archives"]
            self.assertEqual([(row["kind"], row["filename"]) for row in rows], [("pre-update", path.name)])

    def test_open_archive_verifies_checksum_and_tar_members(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = make_archive(folder, "vesselstack-20261218T130000Z-2.tar.gz")
            row = archives.inventory(folder, folder, True)["archives"][0]
            with archives.open_archive(folder, folder, True, row["id"]) as archive:
                self.assertTrue(archive.verify())
                self.assertEqual(archive.file.tell(), 0)
                self.assertEqual(archive.path, path.resolve())

    def test_changed_checksum_fails_and_symlink_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = make_archive(folder, "vesselstack-20261218T130000Z-2.tar.gz")
            path.with_name(path.name + ".sha256").write_text("0" * 64, encoding="ascii")
            row = archives.inventory(folder, folder, True)["archives"][0]
            with archives.open_archive(folder, folder, True, row["id"]) as archive:
                self.assertFalse(archive.verify())
            link = folder / "vesselstack-20261218T140000Z.tar.gz"
            try:
                link.symlink_to(path)
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertEqual(len(archives.inventory(folder, folder, True)["archives"]), 1)

    def test_unmounted_drive_is_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "external"
            system = Path(tmp).resolve() / "system"
            folder.mkdir()
            system.mkdir()
            make_archive(system, "vesselstack-20261218T130000Z.tar.gz")
            result = archives.inventory(folder, system, mounted=False)
            self.assertEqual(len(result["archives"]), 1)
            self.assertEqual(result["archives"][0]["location"], "system")


if __name__ == "__main__":
    unittest.main()


class ArchiveIdentityTests(unittest.TestCase):
    def test_stale_selection_and_replacement_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = make_archive(folder, "vesselstack-20261218T130000Z-1.tar.gz")
            row = archives.inventory(folder, folder, True)["archives"][0]
            stamp = path.stat().st_mtime_ns
            os.utime(path, ns=(stamp, stamp + 1_000_000_000))
            with self.assertRaises(FileNotFoundError), archives.open_archive(folder, folder, True, row["id"]):
                self.fail("stale selection accepted")
            new = archives.inventory(folder, folder, True)["archives"][0]
            with archives.open_archive(folder, folder, True, new["id"]) as archive:
                path.rename(folder / "moved")
                path.symlink_to(folder / "moved")
                with self.assertRaises(OSError):
                    archive.delete()
                self.assertTrue(path.is_symlink())

    def test_only_literal_extensions_and_no_hardlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            make_archive(folder, "vesselstack-20261218T130000Z-1XtarYgz")
            path = make_archive(folder, "vesselstack-20261218T130000Z-1.tar.gz")
            os.link(path, folder / "another")
            self.assertEqual(archives.inventory(folder, folder, True)["archives"], [])


class LinuxRecoveryTests(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/self/fd").exists() and os.geteuid() == 0, "Linux controller requires root")
    def test_export_and_pinned_fd_use_real_controller_and_support_safe_links(self):
        import subprocess
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            folder = base / "copies"
            folder.mkdir(mode=0o700)
            env = base / "settings.env"
            env.write_text(f"VESSELSTACK_ROOT={base}/app\nVESSELSTACK_DATA={base}/data\n")
            path = folder / "vesselstack-20261218T130000Z-2.tar.gz"
            prefix = "vesselstack-backup" + str(base) + "/app/"
            with tarfile.open(path, "w:gz") as tar:
                tar.addfile(tarfile.TarInfo(prefix + "settings"))
                link = tarfile.TarInfo(prefix + "link")
                link.type = tarfile.SYMTYPE
                link.linkname = "settings"
                tar.addfile(link)
            Path(str(path) + ".sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name)
            row = archives.inventory(folder, folder, True)["archives"][0]
            archive_bytes = io.BytesIO()
            command = [str(ROOT / "scripts/vesselstackctl"), "verify-backup"]
            variables = dict(os.environ, VESSELSTACK_ROOT=str(base / "app"), VESSELSTACK_ENV=str(env),
                             VESSELSTACK_SYSTEM_ROOT=str(base / "system"))
            with archives.open_archive(folder, folder, True, row["id"]) as archive:
                self.assertTrue(archive.verify())
                subprocess.run(command + [f"/proc/self/fd/{archive.fd}/{path.name}"], env=variables,
                               pass_fds=(archive.fd,), check=True)
                archive.export(archive_bytes)
            with zipfile.ZipFile(archive_bytes) as bundle:
                self.assertEqual(set(bundle.namelist()), {path.name, path.name + ".sha256"})
                bundle.extractall(base / "export")
            subprocess.run(command + [str(base / "export" / path.name)], env=variables, check=True)

class RecoveryWorkerTests(unittest.TestCase):
    def test_launch_uses_a_private_unit_outside_lifecycle_quiesce(self):
        from unittest import mock
        spec = importlib.util.spec_from_file_location("backup_recovery", ROOT / "control-panel/backup_recovery.py")
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        self.assertEqual(recovery.UNIT, "run-vesselstack-panel-recovery.service")
        self.assertFalse(recovery.UNIT.startswith("vesselstack-"))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "panel-recovery-example" / "copy.tar.gz"
            target.parent.mkdir()
            target.write_bytes(b"fixture")
            with mock.patch.object(recovery.subprocess, "run") as run:
                recovery.launch(target, Path("/fixture/ctl"), Path("/fixture"), Path("/fixture/settings"))
            self.assertEqual(run.call_args.args[0], [
                "systemd-run", "--quiet", "--collect", "--service-type=exec",
                "--unit=run-vesselstack-panel-recovery.service", "--property=UMask=0077",
                "/usr/bin/python3", "-I", str(ROOT / "control-panel/backup_recovery.py"),
                str(target), "/fixture/ctl", "/fixture", "/fixture/settings",
            ])

    def test_running_state_requires_recovery_unit_to_stay_active(self):
        from unittest import mock
        spec = importlib.util.spec_from_file_location("backup_recovery", ROOT / "control-panel/backup_recovery.py")
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        with tempfile.TemporaryDirectory() as tmp:
            recovery.STATE = Path(tmp).resolve()
            (recovery.STATE / "panel-restore-result").write_text("running")
            with mock.patch.object(recovery.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(recovery.state(), "running")
                run.return_value.returncode = 1
                self.assertEqual(recovery.state(), "failed")
            self.assertEqual(run.call_args.args[0], [
                "systemctl", "is-active", "--quiet", "run-vesselstack-panel-recovery.service"
            ])

    def test_success_restarts_preexisting_homepage_and_reports_attention_if_it_stays_failed(self):
        from unittest import mock
        spec = importlib.util.spec_from_file_location("backup_recovery", ROOT / "control-panel/backup_recovery.py")
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        with tempfile.TemporaryDirectory() as tmp:
            recovery.STATE = Path(tmp).resolve()
            stage = recovery.STATE / "panel-recovery-example"
            stage.mkdir()
            target = stage / "copy.tar.gz"
            target.write_bytes(b"fixture")

            def command(args, **kwargs):
                result = mock.Mock(returncode=0)
                if args[:3] == ["systemctl", "show", "-p"]:
                    result.stdout = "loaded\n"
                return result

            with mock.patch.object(recovery.subprocess, "run", side_effect=command) as run:
                self.assertEqual(recovery.run(target, "/fixture/ctl", "/fixture", "/fixture/settings"), 0)
            self.assertEqual(recovery.state(), "succeeded")
            self.assertIn(["systemctl", "start", recovery.HOMEPAGE_UNIT],
                          [call.args[0] for call in run.call_args_list])

            stage.mkdir()
            target = stage / "copy.tar.gz"
            target.write_bytes(b"fixture")

            failed_active_checks = 0
            def failed_commands(args, **kwargs):
                nonlocal failed_active_checks
                result = mock.Mock(returncode=0)
                if args[:3] == ["systemctl", "show", "-p"]:
                    result.stdout = "loaded\n"
                elif args[:2] == ["systemctl", "is-active"]:
                    failed_active_checks += 1
                    result.returncode = 0 if failed_active_checks == 1 else 1
                elif args[:2] == ["systemctl", "start"]:
                    result.returncode = 1
                return result

            with mock.patch.object(recovery.subprocess, "run", side_effect=failed_commands):
                self.assertEqual(recovery.run(target, "/fixture/ctl", "/fixture", "/fixture/settings"), 0)
            self.assertEqual(recovery.state(), "attention")

    def test_worker_hands_off_checked_copy_and_cleans_up_on_success_and_failure(self):
        from unittest import mock
        spec = importlib.util.spec_from_file_location("backup_recovery", ROOT / "control-panel/backup_recovery.py")
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        with tempfile.TemporaryDirectory() as tmp:
            recovery.STATE = Path(tmp).resolve()
            for code, outcome in ((0, "succeeded"), (1, "failed")):
                stage = recovery.STATE / "panel-recovery-example"
                stage.mkdir()
                target = stage / "copy.tar.gz"
                target.write_bytes(b"fixture")
                with mock.patch.object(recovery.subprocess, "run") as run:
                    run.return_value.returncode = code
                    run.return_value.stdout = "loaded"
                    self.assertEqual(recovery.run(target, "/fixture/ctl", "/fixture", "/fixture/settings"), code)
                    restore_calls = [call for call in run.call_args_list if call.args[0][0] == "/fixture/ctl"]
                    self.assertEqual(restore_calls[-1].args[0], ["/fixture/ctl", "restore", str(target), "--yes"])
                    self.assertEqual(restore_calls[-1].kwargs["env"]["VESSELSTACK_ENV"], "/fixture/settings")
                    self.assertEqual(recovery.state(), outcome)
                    self.assertFalse(stage.exists())
            with self.assertRaises(ValueError):
                recovery.run(recovery.STATE / "copy.tar.gz", "/fixture/ctl", "/fixture", "/fixture/settings")
