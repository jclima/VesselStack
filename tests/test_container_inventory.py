import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from common import container_inventory


class ContainerInventoryTests(unittest.TestCase):
    def setUp(self):
        self.ids = {
            "grafana": "a" * 64,
            "dockge": "b" * 64,
            "custom": "c" * 64,
            "bad": "d" * 64,
        }

    def _run(self, rows, stats=""):
        calls = []

        def run(argv, timeout):
            calls.append((argv, timeout))
            if argv[1] == "ps":
                return 0, "\n".join(self.ids[key] for key in rows)
            if argv[1] == "inspect":
                return 0, "\n".join(json.dumps(rows[key]) for key in rows)
            if argv[1] == "stats":
                return 0, stats
            raise AssertionError(argv)

        return run, calls

    def _row(self, key, name, image, state="running", health="healthy", project="vesselstack", service="grafana", addon=None, restarts=2):
        return [self.ids[key], "/" + name, image, state, health, "2026-12-19T10:00:00Z", restarts, project, service, addon]

    def test_pi_memory_without_kernel_accounting(self):
        cid = self.ids["grafana"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope = root / "sys/fs/cgroup/system.slice" / f"docker-{cid}.scope"
            scope.mkdir(parents=True)
            (scope / "cgroup.procs").write_text("12\n14\n")
            for pid in ("12", "14"):
                proc = root / "proc" / pid
                proc.mkdir(parents=True)
                (proc / "status").write_text("VmRSS:\t  2048 kB\n")
            self.assertEqual(4, container_inventory._resident_mb(cid, root))
            (proc / "status").unlink()
            self.assertIsNone(container_inventory._resident_mb(cid, root))
            self.assertIsNone(container_inventory._resident_mb("../bad", root))

    def test_stopped_service_and_missing_stats(self):
        rows = {"grafana": self._row("grafana", "vesselstack-grafana", "grafana/grafana:13.0.1",
                                    state="exited", health=None)}
        components = [{"id": "grafana", "kind": "container", "label": "Grafana",
                       "enabled": True, "status": "stopped"}]
        run, calls = self._run(rows)
        row = container_inventory.snapshot({}, components, run)["containers"][0]
        self.assertEqual(row["actions"], ["start"])
        self.assertEqual(len(calls), 2)
        rows["grafana"][3] = "running"
        run, _ = self._run(rows, f"{self.ids['grafana']}\tNaN\t0B / 0B")
        with mock.patch.object(container_inventory, "_resident_mb", return_value=17.5):
            row = container_inventory.snapshot({}, components, run)["containers"][0]
        self.assertIsNone(row["cpu_percent"])
        self.assertTrue(row["memory_estimated"])
        self.assertEqual(row["memory_mb"], 17.5)
        self.assertEqual(row["actions"], [])

    def test_strict_project_and_addon_ownership(self):
        rows = {
            "grafana": self._row("grafana", "vesselstack-grafana", "grafana/grafana:13.0.1"),
            "dockge": self._row("dockge", "vesselstack-addon-dockge", "louislam/dockge:1.5.0", service="dockge", addon="dockge", project="vesselstack-addon-dockge"),
            "custom": self._row("custom", "vesselstack-grafana-copy", "grafana/grafana:13.0.1", project="vesselstack", service="grafana"),
            "bad": self._row("bad", "my-project-web", "example/web:latest", state="exited", health="", project="my-project", service="web", addon="dockge"),
        }
        run, calls = self._run(rows, f"{self.ids['grafana']}\t1.25%\t100MiB / 1GiB\n")
        components = [{"id": "grafana", "kind": "container", "label": "Grafana", "description": "Charts", "manageable": True, "enabled": True, "status": "running", "version_update": False}]
        result = container_inventory.snapshot({}, components, run)["containers"]
        by_name = {row["name"]: row for row in result}
        self.assertEqual("grafana", by_name["vesselstack-grafana"]["id"])
        self.assertEqual(["restart", "stop"], by_name["vesselstack-grafana"]["actions"])
        self.assertEqual(("addon", "dockge", []), (by_name["vesselstack-addon-dockge"]["group"], by_name["vesselstack-addon-dockge"]["id"], by_name["vesselstack-addon-dockge"]["actions"]))
        self.assertEqual(("other", None), (by_name["vesselstack-grafana-copy"]["group"], by_name["vesselstack-grafana-copy"]["id"]))
        self.assertEqual(("other", None), (by_name["my-project-web"]["group"], by_name["my-project-web"]["id"]))
        self.assertEqual(3, len(calls))
        self.assertEqual(1.25, by_name["vesselstack-grafana"]["cpu_percent"])
        self.assertEqual(100, by_name["vesselstack-grafana"]["memory_mb"])
        self.assertFalse(by_name["vesselstack-grafana"]["memory_estimated"])
        self.assertNotIn("{{json .}}", str(calls))
        self.assertNotIn(".Config.Env", str(calls))

    def test_stopped_disabled_and_nonfinite_stats_are_safe(self):
        rows = {"grafana": self._row("grafana", "vesselstack-grafana", "grafana/grafana:13.0.1", state="exited", health="", restarts=7)}
        run, _ = self._run(rows, f"{self.ids['grafana']}\tNaN\tInfinityGiB / 1GiB\n")
        components = [{"id": "grafana", "kind": "container", "label": "Grafana", "manageable": True, "enabled": False, "status": "stopped", "version_update": True}]
        row = container_inventory.snapshot({}, components, run)["containers"][0]
        self.assertEqual([], row["actions"])
        self.assertIsNone(row["cpu_percent"])
        self.assertIsNone(row["memory_mb"])
        self.assertIsNone(row["uptime_seconds"])
        self.assertEqual(7, row["restarts"])
        self.assertTrue(row["disabled"])

    def test_settings_override_and_release_comparison(self):
        rows = {"grafana": self._row("grafana", "custom-influx", "influxdb:2.9.0", service="influxdb")}
        run, _ = self._run(rows)
        components = [{"id": "influxdb", "kind": "container", "label": "InfluxDB", "manageable": True, "enabled": True, "status": "running", "version_update": False}]
        row = container_inventory.snapshot({"INFLUXDB_CONTAINER_NAME": "custom-influx"}, components, run)["containers"][0]
        self.assertEqual("influxdb", row["id"])
        self.assertEqual("2.9.1", row["release_version"])
        self.assertTrue(row["update_available"])

    def test_inspect_failure_is_explicit_and_raw_secrets_never_enter_output(self):
        def run(argv, timeout):
            if argv[1] == "ps":
                return 0, self.ids["grafana"]
            if argv[1] == "inspect":
                self.assertNotIn("Env", " ".join(argv))
                return 0, "not-json"
            return 0, ""
        with self.assertRaises((RuntimeError, ValueError)):
            container_inventory.snapshot({}, [], run)


if __name__ == "__main__":
    unittest.main()
