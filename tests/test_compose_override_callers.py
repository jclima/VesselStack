"""Compose callers outside install.sh add the MQTT TLS override exactly when the file exists.

The installer installs ROOT/compose.mqtt-tls.yml while MQTT_TLS_ENABLE=true and deletes it
when TLS is off, so file presence is the only switch: a caller that recreates mosquitto
with compose.yml alone would silently drop the TLS listener's published port.
"""
from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vesselstack_control_panel_compose", REPO / "control-panel/app.py")
assert SPEC and SPEC.loader
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)

OVERRIDE = "compose.mqtt-tls.yml"
BT_OVERRIDE = "compose.homeassistant-bluetooth.yml"
BT_RECOVERY_OVERRIDE = "compose.homeassistant-bluetooth-recovery.yml"
SK_BT_OVERRIDE = "compose.signalk-bluetooth.yml"


def file_args(command: list[str]) -> list[str]:
    return [command[i + 1] for i, arg in enumerate(command) if arg == "-f"]


class ControlPanelComposeFilesTests(unittest.TestCase):
    def test_override_added_only_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with mock.patch.object(panel, "ROOT", root), mock.patch.object(panel, "VESSEL_ENV", root / "vessel.env"):
                self.assertEqual(file_args(panel.compose_base()), [str(root / "compose.yml")])
                (root / OVERRIDE).write_text("services: {}\n")
                base = panel.compose_base()
                self.assertEqual(file_args(base), [str(root / "compose.yml"), str(root / OVERRIDE)])
                self.assertIsInstance(base, list)
                self.assertTrue(all(isinstance(arg, str) for arg in base))
                # Component lifecycle commands inherit the same file list.
                self.assertEqual(file_args(panel.component_command("grafana", "restart")), file_args(base))
                (root / BT_OVERRIDE).write_text("services: {}\n")
                self.assertEqual(file_args(panel.compose_base()),
                                 [str(root / "compose.yml"), str(root / OVERRIDE), str(root / BT_OVERRIDE)])
                (root / OVERRIDE).unlink()
                self.assertEqual(file_args(panel.compose_base()), [str(root / "compose.yml"), str(root / BT_OVERRIDE)])
                (root / BT_RECOVERY_OVERRIDE).write_text("services: {}\n")
                self.assertEqual(file_args(panel.compose_base()),
                                 [str(root / "compose.yml"), str(root / BT_OVERRIDE), str(root / BT_RECOVERY_OVERRIDE)])
                (root / BT_RECOVERY_OVERRIDE).unlink()
                (root / BT_OVERRIDE).unlink()
                (root / SK_BT_OVERRIDE).write_text("services: {}\n")
                self.assertEqual(file_args(panel.compose_base()), [str(root / "compose.yml"), str(root / SK_BT_OVERRIDE)])
                (root / SK_BT_OVERRIDE).unlink()
                self.assertEqual(file_args(panel.compose_base()), [str(root / "compose.yml")])


class ReconcileLifecycleComposeFilesTests(unittest.TestCase):
    def run_reconcile(self, with_override: bool, with_bluetooth: bool = False, with_recovery: bool = False,
                      with_signalk_bluetooth: bool = False) -> list[list[str]]:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            (root / "config").mkdir(parents=True)
            (root / "compose.yml").write_text("services: {}\n")
            if with_override:
                (root / OVERRIDE).write_text("services: {}\n")
            if with_bluetooth:
                (root / BT_OVERRIDE).write_text("services: {}\n")
            if with_recovery:
                (root / BT_RECOVERY_OVERRIDE).write_text("services: {}\n")
            if with_signalk_bluetooth:
                (root / SK_BT_OVERRIDE).write_text("services: {}\n")
            env_file = root / "config" / "vesselstack.env"
            env_file.write_text(
                f"VESSELSTACK_ROOT={root}\nSIGNALK_MODE=native\nAIS_ENABLE=true\nSOCKETCAN_ENABLE=true\n"
            )
            bin_dir = base / "bin"
            bin_dir.mkdir()
            log = base / "docker.log"
            docker = bin_dir / "docker"
            docker.write_text(
                "#!/bin/bash\n"
                f"printf '%s\\x1f' \"$@\" >> '{log}'\n"
                f"printf '\\n' >> '{log}'\n"
                "case \" $* \" in *' ps -q '*) echo container-id ;; esac\n"
                "exit 0\n"
            )
            docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
            env = {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOME": str(base),
                "VESSELSTACK_SYSTEM_ROOT": str(base / "system"),
            }
            result = subprocess.run(
                ["bash", str(REPO / "scripts/reconcile-lifecycle.sh"), str(env_file), "apply"],
                env=env, capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [line.split("\x1f")[:-1] for line in log.read_text().splitlines() if line]
            self.assertTrue(calls, "reconcile never invoked docker compose")
            expected = ([str(root / "compose.yml")] + ([str(root / OVERRIDE)] if with_override else [])
                        + ([str(root / BT_OVERRIDE)] if with_bluetooth else [])
                        + ([str(root / BT_RECOVERY_OVERRIDE)] if with_recovery else [])
                        + ([str(root / SK_BT_OVERRIDE)] if with_signalk_bluetooth else []))
            for call in calls:
                self.assertEqual(file_args(call), expected, call)
            return calls

    def test_without_override(self) -> None:
        calls = self.run_reconcile(with_override=False)
        self.assertIn("stop", calls[-1])

    def test_with_override(self) -> None:
        calls = self.run_reconcile(with_override=True)
        self.assertIn("stop", calls[-1])


    def test_with_bluetooth_override(self) -> None:
        calls = self.run_reconcile(with_override=False, with_bluetooth=True)
        self.assertIn("stop", calls[-1])

    def test_with_bluetooth_recovery_override(self) -> None:
        calls = self.run_reconcile(with_override=False, with_bluetooth=True, with_recovery=True)
        self.assertIn("stop", calls[-1])

    def test_with_signalk_bluetooth_override(self) -> None:
        calls = self.run_reconcile(with_override=False, with_signalk_bluetooth=True)
        self.assertIn("stop", calls[-1])


class PackageRequiresOverrideTemplateTests(unittest.TestCase):
    def test_build_package_requires_template(self) -> None:
        self.assertIn("templates/compose.mqtt-tls.yml", (REPO / "build-package.sh").read_text())
        self.assertIn("templates/compose.homeassistant-bluetooth.yml", (REPO / "build-package.sh").read_text())
        self.assertIn("templates/compose.homeassistant-bluetooth-recovery.yml", (REPO / "build-package.sh").read_text())
        self.assertIn("templates/compose.signalk-bluetooth.yml", (REPO / "build-package.sh").read_text())


if __name__ == "__main__":
    unittest.main()
