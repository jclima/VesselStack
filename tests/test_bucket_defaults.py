"""The legacy InfluxDB bucket fallbacks must stay equal to LEGACY_DEFAULTS.

Old installs have no bucket keys in vesselstack.env and their data lives in vesselstack_raw and
vesselstack_1m. The registry default for new installs is different, so changing a fallback would
orphan that data. Do not "fix" the fallbacks to match the registry default.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common.config_registry import LEGACY_DEFAULTS  # noqa: E402

KEYS = ("INFLUXDB_RAW_BUCKET", "INFLUXDB_HISTORY_BUCKET")


class BucketFallbacks(unittest.TestCase):
    def test_install_sh_fallbacks(self):
        text = (ROOT / "install.sh").read_text()
        for key in KEYS:
            match = re.search(r'^: "\$\{%s:=([^}]*)\}"' % key, text, re.M)
            self.assertIsNotNone(match, key)
            self.assertEqual(match.group(1), LEGACY_DEFAULTS[key], key)

    def test_boat_chat_fallbacks(self):
        text = (ROOT / "boat-chat" / "app.py").read_text()
        for key in KEYS:
            match = re.search(r'os\.environ\.get\("%s", "([^"]*)"\)' % key, text)
            self.assertIsNotNone(match, key)
            self.assertEqual(match.group(1), LEGACY_DEFAULTS[key], key)

    def test_alerts_fallback(self):
        text = (ROOT / "scripts" / "vesselstack-alerts.py").read_text()
        key = "INFLUXDB_RAW_BUCKET"
        match = re.search(r'settings\.get\("%s"\) or "([^"]*)"' % key, text)
        self.assertIsNotNone(match, key)
        self.assertEqual(match.group(1), LEGACY_DEFAULTS[key], key)


if __name__ == "__main__":
    unittest.main()
