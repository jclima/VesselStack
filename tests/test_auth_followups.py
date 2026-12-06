"""AUTH-M1/L3/L6, AL-8 and Boat Chat follow-ups: NFKC passphrases, per-device throttling, no-write failed
redemption, the transient-unit wrapper for panel operations, and the BOAT_TIMEZONE fallback."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import os
import secrets
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))

from common import vesselstack_auth as auth  # noqa: E402
from tests.test_control_panel import panel  # noqa: E402  (reuses that module's import setup)
import app as chat_app  # noqa: E402

DECOMPOSED = "café au lait ﬁne"  # combining accent and the "fi" ligature: NFKC changes both
COMPOSED = unicodedata.normalize("NFKC", DECOMPOSED)


def legacy_hash(passphrase: str) -> str:
    """A hash made the way releases before NFKC did: scrypt over the raw UTF-8 bytes."""
    salt = secrets.token_bytes(auth.SALT_BYTES)
    digest = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=2 ** auth.SCRYPT_LOG2_N, r=auth.SCRYPT_R,
                            p=auth.SCRYPT_P, maxmem=auth.SCRYPT_MAXMEM, dklen=auth.HASH_BYTES)
    b64 = lambda data: base64.b64encode(data).decode("ascii")  # noqa: E731
    return f"scrypt:{auth.SCRYPT_LOG2_N}:{auth.SCRYPT_R}:{auth.SCRYPT_P}:{b64(salt)}:{b64(digest)}"


class NfkcTests(unittest.TestCase):
    def test_new_hash_matches_either_form(self) -> None:
        self.assertNotEqual(DECOMPOSED, COMPOSED)
        stored = auth.hash_passphrase(DECOMPOSED)
        self.assertTrue(auth.verify_passphrase(DECOMPOSED, stored))
        self.assertTrue(auth.verify_passphrase(COMPOSED, stored))
        self.assertFalse(auth.verify_passphrase(COMPOSED + "x", stored))

    def test_hash_made_before_normalisation_still_verifies(self) -> None:
        stored = legacy_hash(DECOMPOSED)
        self.assertTrue(auth.valid_hash(stored))
        self.assertTrue(auth.verify_passphrase(DECOMPOSED, stored), "the raw form is still accepted")
        self.assertTrue(auth.verify_passphrase("plain ascii", legacy_hash("plain ascii")))


class RedeemTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = auth.AuthStore(Path(self.tmp.name) / "auth.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_failed_redemption_does_not_write_the_store(self) -> None:
        code, _ = self.store.create_pairing()
        before = self.store.path.stat()
        with mock.patch.object(auth.AuthStore, "_write_at", side_effect=AssertionError("store written")), \
                mock.patch.object(auth.AuthStore, "transaction", side_effect=AssertionError("transaction taken")):
            self.assertIsNone(self.store.redeem_pairing("0000000000", "x"))
        after = self.store.path.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertIsNotNone(self.store.redeem_pairing(code, "phone"), "the real code still works")


class StoreShapeTests(unittest.TestCase):
    def test_far_future_pairing_is_dropped(self) -> None:
        now = 1_000_000
        good = {"id": "p1", "code_sha256": "a" * 64, "label": "", "created": now, "expires": now + 600, "role": "access", "binding": ""}
        data = auth._normalize({**auth._empty(), "pairings": [good, {**good, "id": "p2", "expires": now + 86400}]}, now)
        self.assertEqual([p["id"] for p in data["pairings"]], ["p1"])


class DeviceThrottleTests(unittest.TestCase):
    def test_device_failures_back_off_that_device_only(self) -> None:
        now = [1000.0]
        throttle = auth.LoginThrottle(clock=lambda: now[0])
        for _ in range(auth.LoginThrottle.GLOBAL_LIMIT + 5):
            allowed, _, attempt = throttle.begin("device:a", scope="device")
            if not allowed:
                break
            throttle.failure(attempt)
        self.assertFalse(throttle.begin("device:a", scope="device")[0], "that device is backed off")
        self.assertTrue(throttle.begin("device:b", scope="device")[0], "another device is not")
        self.assertTrue(throttle.begin("192.0.2.1")[0], "passphrase sign-in is not globally locked")
        self.assertEqual(0, throttle.retry_after("198.51.100.7"))


class TransientUnitTests(unittest.TestCase):
    def test_wraps_with_setenv_and_no_runtime_cap(self) -> None:
        env = {"PATH": "/usr/bin", "VESSELSTACK_ROOT": "/opt/vesselstack", "BAD": "a\nb"}
        with mock.patch.object(panel.shutil, "which", return_value="/usr/bin/systemd-run"):
            argv = panel.transient_unit_command(["/opt/vesselstack/scripts/vesselstackctl", "update"], env, "7-0")
        self.assertEqual(argv[:9], ["/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet", "--unit",
                                    "vesselstack-panel-op-7-0", "--property=UMask=0022", "--setenv=PATH=/usr/bin"])
        self.assertIn("--setenv=VESSELSTACK_ROOT=/opt/vesselstack", argv)
        self.assertFalse([a for a in argv if "BAD" in a or "RuntimeMaxSec" in a])
        self.assertEqual(argv[-3:], ["--", "/opt/vesselstack/scripts/vesselstackctl", "update"])

    def test_plain_when_systemd_run_is_missing_or_already_used(self) -> None:
        with mock.patch.object(panel.shutil, "which", return_value=None):
            self.assertEqual(panel.transient_unit_command(["x", "y"], {}, 1), ["x", "y"])
        with mock.patch.object(panel.shutil, "which", return_value="/usr/bin/systemd-run"):
            self.assertEqual(panel.transient_unit_command(["systemd-run", "--wait", "x"], {}, 1), ["systemd-run", "--wait", "x"])


class TimezoneTests(unittest.TestCase):
    def test_unknown_or_malformed_zone_falls_back_to_utc(self) -> None:
        for name in ("Not/AZone", "../etc/passwd", "Europe/Lisbon\x00"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                zone = chat_app._local_timezone(name)
            self.assertIs(zone, chat_app.dt.timezone.utc, name)
            self.assertIn("using UTC", err.getvalue())

    def test_valid_zone_is_used(self) -> None:
        self.assertEqual(str(chat_app._local_timezone("UTC")), "UTC")


# Production runs under umask 022. The lock and state trust checks rightly reject the group-writable
# directories a umask of 002 (the Debian default for users) would give these fixtures.
_SAVED_UMASK = None


def setUpModule():
    global _SAVED_UMASK
    _SAVED_UMASK = os.umask(0o022)


def tearDownModule():
    if _SAVED_UMASK is not None:
        os.umask(_SAVED_UMASK)


if __name__ == "__main__":
    unittest.main()
