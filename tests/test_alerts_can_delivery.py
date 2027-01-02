"""Opt-in alerts: "NMEA 2000 data is not reaching Signal K" (the passive delivery check, sustained).

Uses the fake I/O and harness of tests/test_alerts.py. The delivery check itself is replaced by scripted
results here; tests/test_can_delivery.py covers how it reaches them. Every value is fictional.
"""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("test_alerts_shared_for_can", ROOT / "tests" / "test_alerts.py")
shared = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shared)
alerts = shared.alerts

BAD = {"verdict": "not_delivered", "summary": "NMEA 2000 data on can0 is not reaching Signal K: 310 frames in 2.5 s, "
       "including engine and tank messages, and Signal K updated none of them; its newest value from can0 is 2 days old"}
GOOD = {"verdict": "delivered", "summary": "NMEA 2000 data on can0 reaches Signal K"}
QUIET = {"verdict": "quiet", "summary": "no NMEA 2000 frames on can0"}
UNKNOWN = {"verdict": "unknown", "summary": "could not be checked"}
ON = {"SOCKETCAN_ENABLE": "true", "SOCKETCAN_INTERFACE": "can0", "SIGNALK_MODE": "native"}


class Harness(shared.Harness):
    def __init__(self, test, **extra):
        super().__init__(test, **{**ON, **extra})
        self.results, self.calls = [], 0
        self.io.n2k_delivery = self.next_result

    def next_result(self, settings):
        self.calls += 1
        self.seen_settings = dict(settings)
        result = self.results.pop(0) if len(self.results) > 1 else (self.results[0] if self.results else None)
        if isinstance(result, Exception):
            raise result
        return dict(result) if result else result

    def sample(self, *results, advance=60):
        for result in results:
            self.results = [result]
            self.run(advance)

    def n2k_texts(self):
        return [text for text in self.texts() if "NMEA 2000" in text]


class AlertTests(unittest.TestCase):
    def test_off_unless_socketcan_and_a_signalk(self):
        for extra in ({"SOCKETCAN_ENABLE": "false"}, {"SIGNALK_MODE": "something-else"},
                      {"VESSELSTACK_DISABLED_COMPONENTS": "signalk"}):
            h = Harness(self, **extra)
            h.sample(BAD, BAD, BAD, BAD)
            self.assertEqual(h.calls, 0, extra)
            self.assertNotIn("n2k", h.state())

    def test_alerts_stay_off_unless_the_owner_turned_them_on(self):
        h = Harness(self, SIGNALK_MODE="existing", ALERTS_ENABLE="false")
        h.sample(BAD, BAD, BAD, BAD, BAD)
        self.assertEqual((h.calls, h.n2k_texts()), (0, []))

    def test_the_owners_existing_signalk_is_watched_too(self):
        """The reported incident: SIGNALK_MODE=existing. The helper itself refuses a Signal K on another computer."""
        for mode in ("existing", ""):
            h = Harness(self, SIGNALK_MODE=mode)
            h.sample(BAD, BAD, BAD, BAD, BAD, BAD, BAD, BAD)
            self.assertEqual(len(h.n2k_texts()), 1, mode)
            self.assertIn("Nothing was restarted", h.n2k_texts()[0])
            self.assertEqual(h.seen_settings.get("SIGNALK_MODE"), mode)

    def test_sustained_absence_is_announced_once_after_strikes_and_hold(self):
        h = Harness(self)
        h.sample(BAD, BAD, BAD)                 # three strikes: now held
        self.assertEqual(h.n2k_texts(), [])
        h.sample(BAD, BAD, BAD, BAD)            # still inside the five-minute hold
        self.assertEqual(h.n2k_texts(), [])
        h.sample(BAD)
        texts = h.n2k_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("is not reaching Signal K", texts[0])
        self.assertIn("2 days old", texts[0])
        self.assertIn("Nothing was restarted", texts[0])
        self.assertIn("sudo vesselstackctl doctor", texts[0])
        h.sample(BAD, BAD)
        self.assertEqual(len(h.n2k_texts()), 1)   # repeats follow ALERT_REPEAT_MINUTES, not every run
        self.assertEqual(h.seen_settings.get("SOCKETCAN_INTERFACE"), "can0")

    def test_one_good_sample_resets_the_strikes(self):
        h = Harness(self)
        h.sample(BAD, BAD, GOOD, BAD, BAD, GOOD, BAD, BAD)
        h.sample(*([GOOD] * 10))
        self.assertEqual(h.n2k_texts(), [])
        self.assertEqual(h.state()["n2k"]["strikes"], 0)

    def test_alternative_and_partial_reset_too(self):
        for verdict in ("alternative", "partial"):
            h = Harness(self)
            h.sample(BAD, BAD, {"verdict": verdict, "summary": "x"}, BAD, BAD)
            self.assertEqual(h.state()["n2k"]["strikes"], 2, verdict)

    def test_quiet_unknown_and_missing_helper_neither_count_nor_clear(self):
        h = Harness(self)
        h.sample(BAD, QUIET, UNKNOWN, None, BAD)
        self.assertEqual(h.state()["n2k"]["strikes"], 2)
        h.sample(BAD, *([BAD] * 6))
        self.assertEqual(len(h.n2k_texts()), 1)
        h.sample(QUIET, UNKNOWN, None, {"verdict": "offline", "summary": "x"})
        self.assertEqual(len(h.n2k_texts()), 1)   # "cannot tell" never clears it
        self.assertIn("n2k", h.state()["alerts"])
        h.sample(GOOD)
        self.assertTrue(h.n2k_texts()[-1].startswith(alerts.N2K_OK_TEXT), h.n2k_texts()[-1])
        self.assertNotIn("n2k", h.state()["alerts"])

    def test_a_held_alert_that_recovers_sends_nothing(self):
        h = Harness(self)
        h.sample(BAD, BAD, BAD, BAD, GOOD)
        self.assertEqual(h.n2k_texts(), [])

    def test_not_checked_during_a_backup(self):
        h = Harness(self)
        h.sample(BAD, BAD)
        h.io.down.add("vesselstack-backup.service")     # FakeIo: a running backup
        calls = h.calls
        h.sample(BAD, BAD, BAD, BAD, BAD, BAD, BAD, BAD)
        self.assertEqual(h.calls, calls)
        self.assertEqual(h.n2k_texts(), [])
        self.assertEqual(h.state()["n2k"]["strikes"], 2)

    def test_a_failing_check_is_recorded_and_the_rest_still_runs(self):
        h = Harness(self)
        h.sample(RuntimeError("boom"))
        self.assertIn("check 'nmea 2000 delivery' failed unexpectedly (RuntimeError)", h.err.getvalue())
        self.assertFalse(h.state()["last_run_ok"])

    def test_turning_socketcan_off_forgets_it(self):
        h = Harness(self)
        h.sample(*([BAD] * 8))
        self.assertIn("n2k", h.state()["alerts"])
        h.run(60, SOCKETCAN_ENABLE="false")
        self.assertNotIn("n2k", h.state()["alerts"])
        self.assertNotIn("n2k", h.state())

    def test_unexpected_answers_are_cannot_tell(self):
        h = Harness(self)
        h.sample(BAD, {"verdict": 7}, "text", {"summary": "no verdict"}, BAD)
        self.assertEqual(h.state()["n2k"]["strikes"], 2)
        h.state_path.write_text(h.state_path.read_text().replace('"strikes": 2', '"strikes": "junk"'))
        h.sample(BAD)
        self.assertEqual(h.state()["n2k"]["strikes"], 1)


class RealLoaderTests(unittest.TestCase):
    def test_the_installed_sibling_is_loaded(self):
        result = alerts.Io().n2k_delivery({"SOCKETCAN_ENABLE": "false"})
        self.assertEqual(result["verdict"], "not_applicable")

    def test_a_missing_sibling_gives_none(self):
        io = alerts.Io()
        io.n2k_helper = str(ROOT / "scripts" / "no-such-helper.py")
        self.assertIsNone(io.n2k_delivery({"SOCKETCAN_ENABLE": "true"}))


class PackagingTests(unittest.TestCase):
    def test_the_alerts_sandbox_allows_a_can_socket_only(self):
        unit = (ROOT / "systemd/vesselstack-alerts.service.in").read_text()
        families = re.search(r"^RestrictAddressFamilies=(.*)$", unit, re.M).group(1).split()
        self.assertEqual(sorted(families), ["AF_CAN", "AF_INET", "AF_INET6", "AF_UNIX"])
        self.assertIn("CapabilityBoundingSet=\n", unit)         # still no capability at all
        self.assertIn("ProtectKernelModules=true", unit)         # and it cannot load the CAN modules itself
        self.assertIn("Environment=VESSELSTACK_ROOT=@VESSELSTACK_ROOT@", unit)

    def test_boat_chat_env_carries_the_interface(self):
        self.assertIn('env_line SOCKETCAN_INTERFACE "$SOCKETCAN_INTERFACE"', (ROOT / "install.sh").read_text())


if __name__ == "__main__":
    unittest.main()
