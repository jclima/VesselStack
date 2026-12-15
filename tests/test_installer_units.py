"""Exercise the installer's real unit substitutions without root or running services."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text()


class InstallerUnitsTests(unittest.TestCase):
    def test_urls_keeps_data_services_local_by_default_and_points_to_network_docs(self):
        start = (ROOT / "scripts/vesselstackctl").read_text().index("show_urls() {")
        script_text = (ROOT / "scripts/vesselstackctl").read_text()
        end = script_text.index("\n}\n\nshow_version()", start) + 2
        function = script_text[start:end]
        harness = """\
set -eu
show_service() { printf '%s|%s\n' "$1" "$*"; }
effective_chat_host() { printf '127.0.0.1\n'; }
env_file_value() { :; }
bind_kind() { printf 'loopback\n'; }
url_host_port() { printf '127.0.0.1 8123\n'; }
collect_listeners() { :; }
collect_reachable() { :; }
ha_http_state() { printf 'running\n'; }
effective_chat_port() { printf '1234\n'; }
REACH_HOSTS=(); REACH_NOTES=(); LISTENERS_KNOWN=1; ROOT=.
SIGNALK_MODE=existing; SIGNALK_URL=http://127.0.0.1:3000; HOME_ASSISTANT_URL=http://127.0.0.1:8123
""" + function + "\nshow_urls\n"
        result = subprocess.run(["bash", "-c", harness], check=True, capture_output=True, text=True)
        self.assertIn("stays on this boat computer by default", result.stdout)
        self.assertGreaterEqual(result.stdout.count("docs/NETWORK.md"), 2)
        self.assertNotIn("to change: sudo vesselstackctl lan all", result.stdout)
        self.assertNotIn("lan [local|dashboards|all]", result.stdout)
        for service in ("InfluxDB", "Prometheus"):
            line = next(line for line in result.stdout.splitlines() if line.startswith(service + "|"))
            self.assertNotIn("to change:", line)

    def render_dashboard(self, units):
        start = INSTALL.index("render_boat_overview() {")
        end = INSTALL.index("\n}", start) + 2
        script = ('set -eu\nSCRIPT_DIR=$1\nBOAT_UNITS=$2\nINFLUXDB_RAW_BUCKET=boat_raw-1.2\n'
                  + INSTALL[start:end] + "\nrender_boat_overview\n")
        result = subprocess.run(["bash", "-c", script, "_", str(ROOT), units],
                                check=True, capture_output=True, text=True)
        self.assertNotRegex(result.stdout, r"__[A-Z_]+__")
        panels = {}
        for row in json.loads(result.stdout)["panels"]:
            for panel in row["panels"]:
                for target in panel["targets"]:
                    self.assertIn('from(bucket: "boat_raw-1.2")', target["query"])
                panels[panel["title"]] = panel
        return panels

    def check_units(self, units, expected):
        panels = self.render_dashboard(units)
        for name, (unit, expression) in expected.items():
            with self.subTest(panel=name):
                panel = panels[name]
                self.assertEqual(panel["fieldConfig"]["defaults"]["unit"], unit)
                for target in panel["targets"]:
                    self.assertIn("_value: " + expression, target["query"])
        for name in ("Speed over ground", "Apparent wind speed"):
            self.assertEqual(panels[name]["fieldConfig"]["defaults"]["unit"], "velocityknot")
            self.assertIn("* 1.943844", panels[name]["targets"][0]["query"])

    def test_metric_dashboard(self):
        temperature = ("celsius", "float(v: r._value) - 273.15")
        self.check_units("metric", {
            "Engine and coolant temperature": temperature,
            "Outside temperature": temperature,
            "Oil pressure": ("suffix: kPa", "float(v: r._value) / 1000.0"),
            "Barometric pressure": ("suffix: hPa", "float(v: r._value) / 100.0"),
            "Depth below transducer": ("suffix: m", "float(v: r._value)"),
        })

    def test_us_dashboard(self):
        temperature = ("fahrenheit", "(float(v: r._value) - 273.15) * 1.8 + 32.0")
        self.check_units("us_customary", {
            "Engine and coolant temperature": temperature,
            "Outside temperature": temperature,
            "Oil pressure": ("suffix: psi", "float(v: r._value) / 6894.757293168"),
            "Barometric pressure": ("suffix: inHg", "float(v: r._value) / 3386.389"),
            "Depth below transducer": ("suffix: ft", "float(v: r._value) / 0.3048"),
        })

    @unittest.skipUnless(shutil.which("jq"), "installer needs jq")
    def test_seed_uses_boat_units_only_for_new_displays_files(self):
        start = INSTALL.index("DISPLAYS_JSON=")
        end = INSTALL.index("\nfi\n", start) + 4
        script = "set -eu\nVESSELSTACK_ROOT=$1\nBOAT_UNITS=$2\nDISPLAYS_ENABLE=true\n" + INSTALL[start:end]
        for units, conversion, label in (("metric", "none", "m"), ("us_customary", "m->ft", "ft")):
            with self.subTest(units=units), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "config").mkdir()
                (root / "displays").symlink_to(ROOT / "displays", target_is_directory=True)
                command = ["bash", "-c", script, "_", tmp]
                subprocess.run([*command, units], check=True, capture_output=True)
                config = root / "config/displays.json"
                seed = json.loads(config.read_text())
                self.assertEqual(seed["displays"], {})
                depth = seed["instruments"]["depth"]
                self.assertEqual((depth["convert"], depth["unit"]), (conversion, label))
                self.assertEqual(seed["instruments"]["sog"]["unit"], "kn")
                saved = config.read_bytes()
                other = "metric" if units == "us_customary" else "us_customary"
                subprocess.run([*command, other], check=True, capture_output=True)
                self.assertEqual(config.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
