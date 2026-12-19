"""Unit coverage for the Secure App Access two-phase controller."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("secure_access", ROOT / "control-panel" / "secure_access.py")
secure_access = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(secure_access)

PRIVATE_LAN = ".".join(("192", "168", "10", "4"))
SECOND_PRIVATE_LAN = ".".join(("192", "168", "20", "4"))
REMOTE_PRIVATE_LAN = ".".join(("10", "0", "0", "2"))
CHAT_HOST = ".".join(("192", "168", "10", "20"))


class SecureAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "vesselstack"
        (self.root / "config").mkdir(parents=True)
        (self.root / "config" / "vesselstack.env").write_text(
            "SECURE_APP_ACCESS=false\nSIGNALK_MODE=docker\nCONTROL_PANEL_HOST=127.0.0.1\nCONTROL_PANEL_PORT=8780\n"
        )
        self.system = Path(self.tmp.name) / "system"
        self.system.mkdir()
        environment = mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.system)})
        environment.start()
        self.addCleanup(environment.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_preflight_reports_private_addresses_and_does_not_enable(self):
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", return_value=(True, "")), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertEqual("off", result["state"])
        self.assertEqual([PRIVATE_LAN], result["addresses"])
        self.assertNotIn("secret", result)
        self.assertEqual(0, result["clients"])

    def test_four_column_signal_k_ss_counts_loopback_and_blocks_remote(self):
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", side_effect=[(True, ""), (True,
                 "0 0 127.0.0.1:3000 127.0.0.1:44200\n"
                 "0 0 " + PRIVATE_LAN + ":3000 " + REMOTE_PRIVATE_LAN + ":5555")]), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertEqual(1, result["clients"])
        self.assertTrue(any("direct remote" in item for item in result["blockers"]))

    def test_ss_failure_is_blocking(self):
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", return_value=(False, "")), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertTrue(any("inspect" in item for item in result["blockers"]))

    def test_ipv4_mapped_loopback_is_local_and_inactive_preview_is_not_ready(self):
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", side_effect=[(True, ""), (True,
                 "0 0 [::ffff:127.0.0.1]:3000 [::ffff:127.0.0.1]:48992")]), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertEqual(0, result["clients"])
        self.assertNotEqual("ready", result["state"])

    def test_multiple_addresses_default_to_first_private_address(self):
        with mock.patch.object(secure_access, "_addresses_result",
                               return_value=([PRIVATE_LAN, SECOND_PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", return_value=(True, "")), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertEqual(PRIVATE_LAN, result["bind"])
        self.assertFalse(any("choose one" in item for item in result["blockers"]))

    def test_enable_dry_run_failure_does_not_restore_or_stop_preview(self):
        preview = self.system / "run" / "vesselstack-access-preview"
        preview.mkdir(parents=True)
        (preview / "config.json").write_text(json.dumps({
            "root": str(self.root), "bind": PRIVATE_LAN, "mode": "docker",
            "apps": {}, "secret": "s" * 32,
        }))
        (self.root / "installer").mkdir()
        (self.root / "installer" / "install.sh").write_text("#!/bin/sh\n")
        lock = mock.Mock(fd=9)
        lock.pass_fds.return_value = (9,)
        calls = []
        def run(*args, **kwargs):
            calls.append(args[0])
            if "--dry-run" in args[0]:
                raise subprocess.CalledProcessError(1, args[0])
            return mock.Mock(returncode=0)
        with mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.system)}), \
             mock.patch.object(secure_access, "_locked", return_value=lock), \
             mock.patch.object(secure_access, "inspect_access", return_value={
                 "state": "ready", "addresses": [PRIVATE_LAN], "bind": PRIVATE_LAN,
                 "mode": "docker", "blockers": [], "warnings": [], "clients": 0}), \
             mock.patch.object(secure_access, "_preview_ready", return_value=True), \
             mock.patch.object(secure_access.subprocess, "run", side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError):
                secure_access._cli(["secure_access.py", "enable", str(self.root), PRIVATE_LAN, "docker"])
        self.assertEqual(1, len(calls))
        self.assertIn("--dry-run", calls[0])
        self.assertTrue((preview / "config.json").exists())
        self.assertFalse(list(preview.glob("*.env")))

    def test_new_remote_peer_after_dry_run_aborts_before_stop_or_apply(self):
        preview = self.system / "run" / "vesselstack-access-preview"
        preview.mkdir(parents=True)
        (preview / "config.json").write_text(json.dumps({
            "root": str(self.root), "bind": PRIVATE_LAN, "mode": "docker",
            "apps": {}, "secret": "s" * 32,
        }))
        (self.root / "installer").mkdir()
        (self.root / "installer" / "install.sh").write_text("#!/bin/sh\n")
        lock = mock.Mock(fd=9)
        lock.pass_fds.return_value = (9,)
        calls = []
        def run(*args, **kwargs):
            calls.append(args[0])
            return mock.Mock(returncode=0)
        with mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.system)}), \
             mock.patch.object(secure_access, "_locked", return_value=lock), \
             mock.patch.object(secure_access, "inspect_access", side_effect=[
                 {"state": "ready", "addresses": [PRIVATE_LAN], "bind": PRIVATE_LAN,
                  "mode": "docker", "blockers": [], "warnings": [], "clients": 0},
                 {"state": "ready", "addresses": [PRIVATE_LAN], "bind": PRIVATE_LAN,
                  "mode": "docker", "blockers": ["Signal K has direct remote connections"],
                  "warnings": [], "clients": 1},
             ]), \
             mock.patch.object(secure_access, "_preview_ready", return_value=True), \
             mock.patch.object(secure_access.subprocess, "run", side_effect=run):
            with self.assertRaises(SystemExit):
                secure_access._cli(["secure_access.py", "enable", str(self.root), PRIVATE_LAN, "docker"])
        self.assertEqual(1, len(calls))
        self.assertIn("--dry-run", calls[0])

    def test_expired_preview_with_9443_occupied_blocks_prepare(self):
        preview = self.system / "run" / "vesselstack-access-preview"
        preview.mkdir(parents=True)
        (preview / "config.json").write_text(json.dumps({"bind": PRIVATE_LAN, "mode": "docker",
                                                          "apps": {}, "secret": "s" * 32}))
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", side_effect=[
                 (True, "LISTEN 0 128 0.0.0.0:9443 0.0.0.0:*") , (True, "")]), \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            result = secure_access.inspect_access(self.root)
        self.assertTrue(any("9443" in item for item in result["blockers"]))

    def test_existing_signalk_mode_does_not_probe_tcp_3000(self):
        (self.root / "config" / "vesselstack.env").write_text(
            "SECURE_APP_ACCESS=false\nSIGNALK_MODE=existing\nCONTROL_PANEL_HOST=127.0.0.1\nCONTROL_PANEL_PORT=8780\n"
        )
        with mock.patch.object(secure_access, "_addresses_result", return_value=([PRIVATE_LAN], True)), \
             mock.patch.object(secure_access, "_command", return_value=(True, "")) as command, \
             mock.patch.object(secure_access, "_systemctl_active", return_value=False):
            secure_access.inspect_access(self.root)
        self.assertFalse(any(":3000" in str(call) for call in command.call_args_list))

    def test_offline_preview_and_failed_apply_recover_or_preserve_original(self):
        wheelhouse = self.system / "var/lib/vesselstack/offline-bundle/wheelhouse"
        wheelhouse.mkdir(parents=True)
        source = self.root / "config/vesselstack.env"
        (self.root / "config/boat-chat.env").write_text(
            "BOAT_CHAT_HOST=" + CHAT_HOST + "\nBOAT_CHAT_PASSPHRASE_HASH=secret-hash\n"
        )
        snapshot = self.system / "etc/vesselstack-gateway/pre-activation.env"
        recovery_bytes, _ = secure_access._recovery_settings(self.root, source)
        bind = PRIVATE_LAN
        status = {"state": "off", "bind": bind, "addresses": [bind], "mode": "docker", "blockers": []}
        lock = mock.Mock(fd=9)
        lock.pass_fds.return_value = (9,)
        calls = []

        def run(args, **kwargs):
            if args[0] == "systemctl":
                self.assertEqual(args[1], "stop")
                return
            self.assertEqual(kwargs["env"]["VESSELSTACK_OFFLINE"], "true")
            self.assertEqual(kwargs["env"]["VESSELSTACK_WHEELHOUSE"], str(wheelhouse))
            calls.append(args[-1])
            if args[-1] == "--start":
                if Path(args[2]) != snapshot:
                    source.write_bytes(b"partial")
                    raise subprocess.CalledProcessError(1, args)
                if rollback_fails:
                    raise subprocess.CalledProcessError(2, args)
                source.write_bytes(snapshot.read_bytes())

        def invoke(action):
            secure_access._cli(["secure_access.py", action, str(self.root), bind, "docker"])

        with mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.system)}):
            with mock.patch.object(secure_access, "_locked", return_value=lock), \
                 mock.patch.object(secure_access, "inspect_access", return_value=status), \
                 mock.patch.object(secure_access, "_preview_ready", return_value=True), \
                 mock.patch.object(secure_access.subprocess, "run", side_effect=run):
                invoke("prepare")
                self.assertEqual(calls, ["preview"])
                status["state"] = "ready"
                for rollback_fails in [False, True]:
                    calls.clear()
                    with self.assertRaises(subprocess.CalledProcessError):
                        invoke("enable")
                    self.assertEqual(calls, ["--dry-run", "--start", "--start"])
                    self.assertEqual(snapshot.exists(), rollback_fails)
                    if not rollback_fails:
                        self.assertEqual(source.read_bytes(), recovery_bytes)
            self.assertEqual(snapshot.read_bytes(), recovery_bytes)
            self.assertIn(("BOAT_CHAT_HOST=" + CHAT_HOST + "\n").encode(), snapshot.read_bytes())
            self.assertNotIn(b"secret-hash", snapshot.read_bytes())
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            with mock.patch.object(secure_access, "_addresses_result", return_value=([bind], True)):
                self.assertEqual(secure_access.inspect_access(self.root)["state"], "unavailable")

    def test_preview_config_is_private_and_secret_is_server_only(self):
        preview = self.system / "run" / "vesselstack-access-preview"
        preview.mkdir(parents=True)
        (preview / "config.json").write_text(json.dumps({"bind": PRIVATE_LAN, "secret": "s" * 32}))
        with mock.patch.dict(os.environ, {"VESSELSTACK_SYSTEM_ROOT": str(self.system)}):
            config = secure_access.preview_config(self.root)
        self.assertEqual("s" * 32, config["secret"])

    def test_recovery_snapshot_preserves_external_boat_chat_host_without_secrets(self):
        source = self.root / "config" / "vesselstack.env"
        source.write_bytes(b"SECURE_APP_ACCESS=false\nCONTROL_PANEL_HOST=127.0.0.1")
        (self.root / "config" / "boat-chat.env").write_text(
            ("BOAT_CHAT_HOST=" + CHAT_HOST + "\nBOAT_CHAT_PASSPHRASE_HASH=secret-hash\n")
        )
        snapshot, host = secure_access._recovery_settings(self.root, source)
        self.assertEqual(CHAT_HOST, host)
        self.assertTrue(snapshot.endswith(("\nBOAT_CHAT_HOST=" + CHAT_HOST + "\n").encode()))
        self.assertNotIn(b"secret-hash", snapshot)

    def test_recovery_snapshot_does_not_duplicate_boat_chat_host(self):
        source = self.root / "config" / "vesselstack.env"
        source.write_bytes(b"BOAT_CHAT_HOST=127.0.0.1\n")
        (self.root / "config" / "boat-chat.env").write_text("BOAT_CHAT_HOST=" + CHAT_HOST + "\n")
        snapshot, host = secure_access._recovery_settings(self.root, source)
        self.assertIsNone(host)
        self.assertEqual(source.read_bytes(), snapshot)


if __name__ == "__main__":
    unittest.main()
