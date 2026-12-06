import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_public_tree", ROOT / "scripts" / "check-public-tree.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


# The fixtures are assembled at run time so this file itself passes the checker it tests.
NINE = "2350" + "12345"
NINE_B = "2350" + "12346"
LAT = "43." + "12345"
LON = "-5." + "67890"
LAT4 = "43." + "1234"
LON4 = "5." + "6789"


def scan(name, text):
    """Write the text to a temporary file and run the checker's own function on its bytes."""
    text = text.format(NINE=NINE, NINE_B=NINE_B, LAT=LAT, LON=LON, LAT4=LAT4, LON4=LON4)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / Path(name).name
        path.write_text(text)
        return checker.findings(name, path.read_bytes())


class VesselIdentifierTests(unittest.TestCase):
    def test_mmsi_in_context_is_flagged_in_each_quoting(self):
        for text in ('"mmsi": "{NINE}"', "mmsi: {NINE}", "BOAT_MMSI={NINE}", "vessel MMSI is '{NINE}'",
                     "urn:mrn:imo:mmsi:{NINE}"):
            with self.subTest(text=text):
                self.assertIn("vessel MMSI", scan("docs/x.md", text))

    def test_mmsi_placeholders_and_other_numbers_pass(self):
        for text in ('"mmsi": "000000000"', '"mmsi": "000000001"', "BOAT_MMSI=123456789", "mmsi: 999999999",
                     "BOAT_MMSI=999000111", "mmsi: {NINE}6", "serial {NINE}", "order {NINE} mmsi"):
            with self.subTest(text=text):
                self.assertEqual(scan("docs/x.md", text), [])

    def test_position_pairs_are_flagged(self):
        for text in ('"latitude": {LAT}, "longitude": {LON}', "lat={LAT4}", "position: [{LAT4}, {LON4}]",
                     "'lon': '-{LON4}'"):
            with self.subTest(text=text):
                self.assertIn("vessel position", scan("data.txt", text))

    def test_position_negatives_pass(self):
        for text in ('"latitude": 0.0', '"longitude": 0.00000', "lat=43.1", "latitude: 43", "platform: {LAT}",
                     "version = 1.23456"):
            with self.subTest(text=text):
                self.assertEqual(scan("data.txt", text), [])

    def test_allow_marker_exempts_only_its_line(self):
        self.assertEqual(scan("x.txt", "mmsi: {NINE}  # public-tree: allow"), [])
        self.assertEqual(scan("x.txt", "latitude: {LAT4} # public-tree: allow"), [])
        self.assertIn("vessel MMSI", scan("x.txt", "mmsi: {NINE} # public-tree: allow\nmmsi: {NINE_B}"))

    def test_allowed_coordinate_list_is_honoured(self):
        checker.ALLOWED_COORDINATES.add(LAT4)
        self.addCleanup(checker.ALLOWED_COORDINATES.discard, LAT4)
        self.assertEqual(scan("x.txt", "lat={LAT4}"), [])


class RuntimeArtifactNameTests(unittest.TestCase):
    def test_sqlite_sidecars_and_settings_backups_are_blocked(self):
        for name in ("x.db-wal", "x.db-shm", "telemetry/x.sqlite-wal", "x.sqlite-shm", "x.sqlite3-wal",
                     "vesselstack.env.bak", "config/vesselstack.env.orig", "vesselstack.env~",
                     "vesselstack.env.20260101", "boat.env.bak"):
            with self.subTest(name=name):
                self.assertEqual(scan(name, "x"), ["runtime/private artifact"])

    def test_example_settings_and_ordinary_files_pass(self):
        for name in ("vesselstack.example.env", "docs/db-wal.md", "x.db.md", "environment.txt"):
            with self.subTest(name=name):
                self.assertEqual(scan(name, "x"), [])


class NetworkTests(unittest.TestCase):
    def test_shared_address_space_is_flagged(self):
        for address in ("100.64" + ".0.2", "100.100" + ".100.100", "100.127" + ".255.254", "10." + "1.2.3", "192.168" + ".1.5", "172.16" + ".0.9"):
            with self.subTest(address=address):
                self.assertEqual(scan("x.txt", "host " + address), ["private network literal"])

    def test_addresses_outside_the_ranges_and_the_allow_list_pass(self):
        for address in ("100.63" + ".255.255", "100.128" + ".0.1", "8.8.8.8", "127.0.0.1", "100.64.0.1"):
            with self.subTest(address=address):
                self.assertEqual(scan("x.txt", "host " + address), [])


if __name__ == "__main__":
    unittest.main()
