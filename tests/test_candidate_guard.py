import hashlib
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "candidate_guard", ROOT / "scripts/candidate_guard.py"
)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


class CandidateFixture:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="candidate-guard-")
        self.root = Path(self.tmp.name) / "vesselstack"
        self.installer = self.root / "installer"
        self.active_ctl = Path(self.tmp.name) / "sbin/vesselstackctl"
        for rel, text in {
            "control-panel/app.py": "panel before\n",
            "common/lifecycle_lock.py": "lock before\n",
            "common/env_file.py": "# trusted parser\n",
            "scripts/vesselstackctl": "#!/bin/sh\necho controller\n",
        }.items():
            path = self.installer / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.active_ctl.parent.mkdir(parents=True)
        self.active_ctl.write_bytes(
            (self.installer / "scripts/vesselstackctl").read_bytes()
        )
        self.active_ctl.chmod(0o755)
        (self.root / "control-panel").mkdir(parents=True)
        (self.root / "common").mkdir(parents=True)
        for rel in (
            "control-panel/app.py",
            "common/lifecycle_lock.py",
            "common/env_file.py",
        ):
            target = self.root / rel
            target.write_bytes((self.installer / rel).read_bytes())
        (self.root / "config").mkdir()
        (self.root / "config/vesselstack.env").write_text(
            'VESSELSTACK_BACKUP="/media/backup/backups"\n'
        )

    def manifests(self):
        before = {}
        for path in (
            self.installer / "control-panel/app.py",
            self.installer / "common/lifecycle_lock.py",
            self.installer / "common/env_file.py",
            self.installer / "scripts/vesselstackctl",
        ):
            before[str(path.relative_to(self.installer))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
        after = dict(before)
        after["new-file.txt"] = hashlib.sha256(b"new\n").hexdigest()
        return before, after

    def close(self):
        self.tmp.cleanup()


class CandidateGuardTests(unittest.TestCase):
    def setUp(self):
        self.f = CandidateFixture()
        self.before, self.after = self.f.manifests()
        self.real_check_backup = guard._check_backup
        self.real_version = guard._version
        self.patches = [
            mock.patch.object(guard, "ROOT", self.f.root),
            mock.patch.object(guard, "ACTIVE_CTL", self.f.active_ctl),
            mock.patch.object(guard, "_version"),
            mock.patch.object(guard, "_check_backup"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.f.close()

    def test_check_accepts_matching_before_and_clean_target_only_paths(self):
        self.assertTrue(guard.check(self.before, self.after))

    def test_check_rejects_noop_wrong_source_and_symlink_substitution(self):
        with self.assertRaises(guard.GuardError):
            guard.check(self.before, self.before)
        (self.f.installer / "control-panel/app.py").write_text("wrong\n")
        with self.assertRaises(guard.GuardError):
            guard.check(self.before, self.after)
        (self.f.installer / "control-panel/app.py").unlink()
        (self.f.installer / "control-panel/app.py").symlink_to(self.f.root / "outside")
        with self.assertRaises(guard.GuardError):
            guard.check(self.before, self.after)

    def test_check_rejects_existing_target_only_file(self):
        (self.f.installer / "new-file.txt").write_text("stale\n")
        with self.assertRaisesRegex(guard.GuardError, "target-only"):
            guard.check(self.before, self.after)

    def test_check_rejects_stale_example_env_target_only_file(self):
        example = self.f.installer / "vesselstack.example.env"
        example.write_text("stale\n")
        after = dict(self.after)
        after["vesselstack.example.env"] = hashlib.sha256(b"new\n").hexdigest()
        with self.assertRaisesRegex(guard.GuardError, "target-only"):
            guard.check(self.before, after)

    def test_active_controller_may_be_the_known_watchdog_variant(self):
        self.f.active_ctl.write_text("watchdog variant\n")
        original = guard.WATCHDOG_CTL_SHA256
        with mock.patch.object(
            guard,
            "WATCHDOG_CTL_SHA256",
            hashlib.sha256(b"watchdog variant\n").hexdigest(),
        ):
            self.assertTrue(guard.check(self.before, self.after))
        self.assertEqual(original, guard.WATCHDOG_CTL_SHA256)

    def test_post_check_accepts_updated_installer_and_active_files(self):
        after = dict(self.after)
        new = self.f.installer / "new-file.txt"
        new.write_text("new\n")
        after["new-file.txt"] = hashlib.sha256(new.read_bytes()).hexdigest()
        for rel, text in (
            ("control-panel/app.py", "panel after\n"),
            ("common/lifecycle_lock.py", "lock after\n"),
            ("common/env_file.py", "env after\n"),
            ("scripts/vesselstackctl", "ctl after\n"),
        ):
            source = self.f.installer / rel
            source.write_text(text)
            after[rel] = hashlib.sha256(source.read_bytes()).hexdigest()
            target = (
                self.f.active_ctl
                if rel == "scripts/vesselstackctl"
                else self.f.root / rel
            )
            target.write_bytes(source.read_bytes())
        guard._check_after(after)

    def test_version_requires_anchored_installed_and_source_lines(self):
        good = b"VesselStack installed: 0.15.0\nvesselstackctl source: 0.15.0\n"
        with mock.patch.object(
            guard.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout=good, stderr=b""),
        ):
            self.real_version()
        for output in (
            b"VesselStack installed: 0.15.0\n",
            b"VesselStack installed: 0.15.0\nvesselstackctl source: 0.14.0\n",
            b"VesselStack installed: 0.15.0 (installation did not finish)\nvesselstackctl source: 0.15.0\n",
        ):
            with (
                self.subTest(output=output),
                mock.patch.object(
                    guard.subprocess,
                    "run",
                    return_value=mock.Mock(returncode=0, stdout=output, stderr=b""),
                ),
                self.assertRaises(guard.GuardError),
            ):
                self.real_version()

    def test_apply_requires_inherited_lock_and_delegates_update_without_shell(self):
        release = Path(self.f.tmp.name) / "release"
        release.mkdir()
        with tempfile.TemporaryFile() as lock:
            lock_fd = lock.fileno()
            with (
                mock.patch.dict(
                    os.environ, {"VESSELSTACK_LIFECYCLE_LOCK_FD": str(lock.fileno())}
                ),
                mock.patch.object(guard, "check"),
                mock.patch.object(guard, "_check_after"),
                mock.patch.object(
                    guard.subprocess, "run", return_value=mock.Mock(returncode=0)
                ) as run,
            ):
                self.assertTrue(guard.apply(self.before, self.after, release))
        args, kwargs = run.call_args
        self.assertEqual(args[0], [str(self.f.active_ctl), "update", str(release)])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["pass_fds"], (lock_fd,))
        self.assertNotIn("shell", kwargs)

    def test_apply_refuses_without_lock_or_release_directory(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VESSELSTACK_LIFECYCLE_LOCK_FD", None)
            with self.assertRaisesRegex(guard.GuardError, "lock"):
                guard.apply(self.before, self.after, self.f.root)

    def test_backup_policy_rejects_unmounted_fallback_and_system_paths(self):
        with (
            mock.patch.object(
                guard, "_load_backup", return_value=(Path("/media/backup/backups"), "")
            ),
            mock.patch.dict(os.environ, {"VESSELSTACK_BACKUP_ALLOW_UNMOUNTED": "true"}),
            self.assertRaisesRegex(guard.GuardError, "ALLOW_UNMOUNTED"),
        ):
            self.real_check_backup()
        with (
            mock.patch.object(
                guard,
                "_load_backup",
                return_value=(Path("/media/backup/backups"), "false"),
            ),
            self.assertRaisesRegex(guard.GuardError, "not mounted"),
        ):
            self.real_check_backup()
        with (
            mock.patch.object(
                guard,
                "_load_backup",
                return_value=(Path("/var/backups/vesselstack"), ""),
            ),
            self.assertRaises(guard.GuardError),
        ):
            self.real_check_backup()


if __name__ == "__main__":
    unittest.main()
