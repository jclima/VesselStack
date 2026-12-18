"""Contract tests for the read-only Apps catalog and preflight planner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import apps_catalog, apps_plan  # noqa: E402


class AppsPlanTests(unittest.TestCase):
    def settings_file(self, directory: Path, **overrides: str) -> Path:
        values = {
            "VESSELSTACK_DATA": str(directory / "data"),
            "SIGNALK_MODE": "existing",
            "NODERED_BIND_ADDRESS": "127.0.0.1",
            "NODERED_PORT": "1880",
            "INFLUXDB_PORT": "8086",
        }
        values.update(overrides)
        Path(values["VESSELSTACK_DATA"]).mkdir(parents=True, exist_ok=True)
        path = directory / "settings.env"
        path.write_text("\n".join(f"{k}={v}" for k, v in values.items()) + "\n", encoding="utf-8")
        return path

    def test_catalog_has_addons_safe_access_and_no_arbitrary_links(self):
        rows = apps_catalog.catalog(
            [{"id": "uptime-kuma", "status": "running", "version": "2.5.13"},
             {"id": "dockge", "status": "disabled", "retained": True}],
            settings={"SIGNALK_MODE": "existing"},
        )
        by_id = {row["id"]: row for row in rows}
        self.assertIn("uptime-kuma", by_id)
        self.assertIn("dockge", by_id)
        self.assertIn("SSH tunnel", by_id["uptime-kuma"]["setup"])
        self.assertIn("administrator", by_id["dockge"]["setup"])
        self.assertNotIn("launch_port", by_id["uptime-kuma"])
        self.assertNotIn("http://", json.dumps(by_id["dockge"]))

    def test_catalog_distinguishes_existing_and_native_signalk(self):
        existing = {row["id"]: row for row in apps_catalog.catalog([], settings={"SIGNALK_MODE": "existing"})}
        native = {row["id"]: row for row in apps_catalog.catalog([], settings={"SIGNALK_MODE": "native"})}
        self.assertEqual(existing["signalk"]["status"], "external")
        self.assertEqual(native["signalk-native"]["id"], "signalk-native")
        self.assertNotIn("signalk", native)

    def test_catalog_dockge_actions_follow_exact_addon_state(self):
        for status, expected in (("disabled", ["add"]), ("stopped", ["start", "remove"]),
                                 ("running", ["remove"]), ("unknown", [])):
            rows = apps_catalog.catalog([{"id": "dockge", "status": status}], settings={})
            self.assertEqual(next(row for row in rows if row["id"] == "dockge")["actions"], expected)

    def test_review_dockge_warns_about_host_access_and_rejects_invalid_state_action(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = self.settings_file(Path(temp))
            image = "louislam/dockge:1.5.0@sha256:" + "c" * 64
            with mock.patch.object(apps_plan.socket, "socket", return_value=mock.MagicMock()), \
                 mock.patch.object(apps_plan.versions, "docker_image_present", return_value=True):
                result, selected = apps_plan.review(settings, "dockge", "add",
                                                    {"dockge": {"status": "disabled"}}, image)
            self.assertEqual(selected, image)
            self.assertTrue(any("whole boat computer" in item for item in result["items"]))
            self.assertTrue(any("custom Compose" in item for item in result["items"]))
            with mock.patch.object(apps_plan.socket, "socket", return_value=mock.MagicMock()):
                blocked, _ = apps_plan.review(settings, "dockge", "start",
                                              {"dockge": {"status": "disabled"}}, image)
            self.assertTrue(any("changed" in item for item in blocked["blockers"]))

    def test_review_add_monitor_is_read_only_and_describes_loopback_and_first_account(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = self.settings_file(Path(temp), SIGNALK_MODE="existing")
            class FreeSocket:
                def __enter__(self): return self
                def __exit__(self, *_): return False
                def bind(self, _address): return None
            with mock.patch.object(apps_plan.socket, "socket", return_value=FreeSocket()), \
                 mock.patch.object(apps_plan.versions, "docker_image_present", return_value=False) as present:
                result, image = apps_plan.review(
                    settings, "uptime-kuma", "add", {"uptime-kuma": {"status": "disabled"}},
                    "louislam/uptime-kuma:2.5.13@sha256:" + "a" * 64,
                )
            self.assertEqual(image, "louislam/uptime-kuma:2.5.13@sha256:" + "a" * 64)
            self.assertFalse(result["blockers"])
            self.assertTrue(any("SSH tunnel" in item for item in result["items"]))
            present.assert_called_once_with(image)
            self.assertNotIn("VESSELSTACK_DATA", json.dumps(result))
            self.assertNotIn("secret", json.dumps(result).lower())
            self.assertRegex(result["plan_id"], r"^[0-9a-f]{64}$")

    def test_review_reports_port_blocker_without_mutating_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = self.settings_file(Path(temp), NODERED_BIND_ADDRESS="127.0.0.1")
            class BusySocket:
                def __enter__(self): return self
                def __exit__(self, *_): return False
                def bind(self, _address): raise OSError("busy")
            before = settings.read_bytes()
            with mock.patch.object(apps_plan.socket, "socket", return_value=BusySocket()), \
                 mock.patch.object(apps_plan.versions, "docker_image_present", return_value=False):
                result, _ = apps_plan.review(settings, "nodered", "add", {}, "")
            self.assertTrue(any("Port 1880 is unavailable" in item for item in result["blockers"]))
            self.assertEqual(settings.read_bytes(), before)

    def test_malformed_and_forbidden_actions_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = self.settings_file(Path(temp))
            for app, action in (("dockge", "stop"), ("grafana", "start"), ("uptime-kuma", "delete")):
                with self.assertRaises(ValueError):
                    apps_plan.review(settings, app, action, {}, "")

    def test_stale_review_is_rejected_by_cli_without_secret_leak(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            settings = self.settings_file(directory, UPTIME_KUMA_PASSWORD="top-secret")
            addons = json.dumps({"uptime-kuma": {"status": "disabled"}})
            with mock.patch.object(apps_plan.versions, "docker_image_present", return_value=True):
                result, _ = apps_plan.review(settings, "uptime-kuma", "add", json.loads(addons), "image@sha256:" + "b" * 64)
            settings.write_text(settings.read_text(encoding="utf-8") + "# harmless review change\n", encoding="utf-8")
            fake_bin = directory / "bin"
            fake_bin.mkdir()
            docker = fake_bin / "docker"
            docker.write_text("#!/bin/sh\necho 'No such image' >&2\nexit 1\n", encoding="utf-8")
            docker.chmod(0o755)
            env = dict(os.environ, PYTHONPATH=str(ROOT), PATH=f"{fake_bin}:{os.environ['PATH']}")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "common/apps_plan.py"), str(settings), "uptime-kuma", "add",
                 "image@sha256:" + "b" * 64, result["plan_id"]],
                input=addons + "\n", text=True, capture_output=True, env=env,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Setup changed or is blocked", proc.stderr)
            self.assertNotIn("top-secret", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
