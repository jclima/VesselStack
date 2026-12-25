import hashlib
import importlib.util
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "deliver_remote", ROOT / "scripts" / "deliver_remote.py"
)
deliver_remote = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deliver_remote)


class RemoteShellTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "opt"
        self.root.mkdir()
        bindir = base / "bin"
        bindir.mkdir()
        self.state = base / "state"
        self.state.write_text("0.9.0\n")
        self.args_log = base / "args.log"
        ctl = bindir / "vesselstackctl"
        ctl.write_text(
            '#!/bin/sh\ncase "$1" in\n'
            'version) v=$(cat "$STATE"); echo "VesselStack installed: $v"; '
            "if [ \"${INTERRUPTED:-0}\" = 1 ]; then echo 'Installation INCOMPLETE'; fi; : ;;\n"
            'update) printf \'update:%s\\n\' "$2" >> "$ARGS_LOG"; '
            'if [ "${UPDATE_FAIL:-0}" = 1 ]; then exit 9; fi; '
            'printf \'%s\\n\' "${POST_VERSION:-$TARGET_VERSION}" > "$STATE" ;;\n'
            'doctor) printf \'doctor:%s:%s\\n\' "$2" "$3" >> "$ARGS_LOG"; '
            'if [ "${DOCTOR_FAIL:-0}" = 1 ]; then exit 8; fi; : ;;\n'
            "*) exit 2 ;; esac\n"
        )
        ctl.chmod(0o755)
        self.env = dict(
            os.environ,
            PATH=f"{bindir}:{os.environ['PATH']}",
            STATE=str(self.state),
            ARGS_LOG=str(self.args_log),
            TARGET_VERSION="0.10.0",
        )
        self.payload = self._payload("0.10.0")

    def tearDown(self):
        self.tmp.cleanup()

    def _payload(self, version):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tf:
            body = b"trusted release\n"
            info = tarfile.TarInfo(f"vesselstack-{version}/README")
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))
        return out.getvalue()

    def _run(self, payload=None, **env):
        script = deliver_remote._remote_script(
            "0.10.0", hashlib.sha256(self.payload).hexdigest(), str(self.root)
        )
        return subprocess.run(
            ["bash", "-c", script],
            check=False,
            input=self.payload if payload is None else payload,
            env=dict(self.env, **env),
            capture_output=True,
        )

    def test_success_cleans_staging(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(list(self.root.iterdir()), [])
        args = self.args_log.read_text().splitlines()
        self.assertTrue(args[0].startswith("update:"))
        self.assertEqual(args[1], "doctor:--wait:180")
        self.assertIn("vesselstack-0.10.0", args[0])

    def test_same_version_is_refused_and_cleans(self):
        self.state.write_text("0.10.0\n")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_post_version_cleans(self):
        result = self._run(POST_VERSION="0.10.1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn(b"installed version other than 0.10.0", result.stderr)

    def test_interrupted_installation_is_refused_and_cleans(self):
        result = self._run(INTERRUPTED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn(b"interrupted installation", result.stderr)

    def test_doctor_failure_cleans(self):
        result = self._run(DOCTOR_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_stream_cleans(self):
        result = self._run(payload=b"corrupt")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_update_failure_preserves_staging_and_prints_retry(self):
        result = self._run(UPDATE_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(list(self.root.iterdir())), 1)
        self.assertIn(b"Retry with:", result.stderr)


class ApplyUpdateTests(unittest.TestCase):
    def test_one_ssh_call_and_safe_arguments(self):
        with mock.patch.object(deliver_remote.subprocess, "run") as run:
            deliver_remote.apply_update("owner@boat-alias", "1.2.3", b"payload")
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["ssh", "-T"])
        self.assertIn("BatchMode=yes", command)
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("ConnectTimeout=15", command)
        pos = command.index("owner@boat-alias")
        self.assertEqual(command[pos + 1 : pos + 4], ["sudo", "-n", "bash"])
        self.assertEqual(run.call_args.kwargs["input"], b"payload")
        self.assertTrue(run.call_args.kwargs["check"])


class CandidateReplacementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "opt" / "vesselstack"
        (self.root / "common").mkdir(parents=True)
        self.bin = base / "bin"
        self.bin.mkdir()
        lock = self.root / "common" / "lifecycle_lock.py"
        lock.write_text(
            "import subprocess, sys\n"
            "assert sys.argv[1] == 'run'\n"
            "subprocess.run(sys.argv[sys.argv.index('--') + 1:], check=True)\n"
        )
        self.guard = (
            "import pathlib, sys\n"
            "action = sys.argv[3]\n"
            "if action == 'apply':\n"
            "    pathlib.Path(sys.argv[4] + '/guard-ran').write_text('ok')\n"
            "    if pathlib.Path('/tmp/candidate-guard-fail').exists(): "
            "raise SystemExit(7)\n"
        )
        doctor = self.bin / "vesselstackctl"
        doctor.write_text(
            '#!/bin/sh\n[ "$1" = doctor ] && [ "$2" = --wait ] && [ "$3" = 180 ]\n'
        )
        doctor.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        self.before = {
            "common/lifecycle_lock.py": hashlib.sha256(lock.read_bytes()).hexdigest()
        }
        self.after = dict(self.before)
        self.payload = self._payload("0.15.0")

    def tearDown(self):
        self.tmp.cleanup()

    def _payload(self, version):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tf:
            info = tarfile.TarInfo(f"vesselstack-{version}/VERSION")
            body = version.encode() + b"\n"
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))
        return out.getvalue()

    def _run(self, apply=True):
        script = deliver_remote._candidate_remote_script(
            "0.15.0",
            hashlib.sha256(self.payload).hexdigest(),
            self.before,
            self.after,
            self.guard,
            payload=apply,
            root=str(self.root),
        )
        return subprocess.run(
            ["bash", "-c", script],
            input=self.payload if apply else None,
            env=self.env,
            capture_output=True,
            check=False,
        )

    def test_check_has_no_staging_or_archive(self):
        result = self._run(apply=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(list(self.root.parent.glob(".vesselstack-candidate.*")), [])

    def test_apply_runs_guard_under_lock_and_doctor_afterward(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(list(self.root.parent.glob(".vesselstack-candidate.*")), [])

    def test_guard_failure_preserves_stage_without_retry(self):
        marker = Path("/tmp/candidate-guard-fail")
        marker.write_text("fail")
        try:
            result = self._run()
        finally:
            marker.unlink()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"do not retry blindly", result.stderr)
        self.assertEqual(
            len(list(self.root.parent.glob(".vesselstack-candidate.*"))), 1
        )

    def test_replace_candidate_check_is_one_ssh_call_without_input(self):
        with (
            mock.patch.object(
                deliver_remote.Path, "read_text", return_value=self.guard
            ),
            mock.patch.object(deliver_remote.subprocess, "run") as run,
        ):
            deliver_remote.replace_candidate(
                "owner@boat-alias", self.before, self.after
            )
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertIn("UpdateHostKeys=no", command)
        self.assertNotIn("input", run.call_args.kwargs)
        self.assertIn(" check", command[-1])

    def test_replace_candidate_check_failure_has_no_replacement_message(self):
        failure = subprocess.CalledProcessError(1, ["ssh", "...large command omitted"])
        with (
            mock.patch.object(
                deliver_remote.Path, "read_text", return_value=self.guard
            ),
            mock.patch.object(deliver_remote.subprocess, "run", side_effect=failure),
            self.assertRaisesRegex(
                ValueError, "host readiness check failed; no replacement attempted"
            ),
        ):
            deliver_remote.replace_candidate("boat-alias", self.before, self.after)


if __name__ == "__main__":
    unittest.main()
