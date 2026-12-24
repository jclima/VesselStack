import importlib.util
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_indexer():
    sys.path.insert(0, str(ROOT / "boat-chat"))
    spec = importlib.util.spec_from_file_location("telemetry_indexer_test", ROOT / "boat-chat/telemetry_indexer.py")
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def setUpModule():
    # main() imports owner data first: keep that, and every store path, out of the real state directory.
    state = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(state.cleanup)
    base = pathlib.Path(state.name)
    patcher = mock.patch.dict(os.environ, {"BOAT_CHAT_MEMORY_DB": str(base / "legacy.sqlite"),
                                           "BOAT_CHAT_OWNER_DB": str(base / "owner.sqlite"),
                                           "BOAT_CHAT_POWER_DB": str(base / "power.sqlite")})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class TelemetryIndexerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.indexer = load_indexer()

    def test_distance_units_are_explicit_and_unknown_is_not_guessed(self):
        u = self.indexer
        self.assertAlmostEqual(u.distance_ft_from_ha({"state": "1", "attributes": {"unit_of_measurement": "m"}}), 3.280839895)
        self.assertAlmostEqual(u.distance_ft_from_ha({"state": "1", "attributes": {"unit_of_measurement": "km"}}), 3280.839895)
        self.assertIsNone(u.distance_ft_from_ha({"state": "1", "attributes": {"unit_of_measurement": "yd"}}))
        self.assertIsNone(u.distance_ft_from_ha({"state": "nan", "attributes": {"unit_of_measurement": "ft"}}))

    def test_quiet_result_contains_no_payload(self):
        self.assertEqual(self.indexer._safe_result(False, 0, 1, "RuntimeError"),
                         {"ok": False, "count": 0, "failed": 1, "error_class": "RuntimeError"})

    def test_history_quiet_cli_hides_success_payload_and_uses_temp_lock(self):
        sensitive = "private telemetry payload"
        payload = {"ok": True, "items": [{"ok": True, "summary": {"secret": sensitive}}]}
        with tempfile.TemporaryDirectory() as state_dir, \
                mock.patch.object(self.indexer, "LOCK_DIR", pathlib.Path(state_dir)), \
                mock.patch.object(self.indexer, "refresh_all", return_value=payload), \
                mock.patch.object(sys, "argv", ["telemetry_indexer.py", "history", "--quiet"]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.indexer.main()
        output = stdout.getvalue()
        self.assertEqual(output, '{"ok":true,"count":1,"failed":0}\n')
        self.assertNotIn(sensitive, output)

    def test_history_quiet_cli_hides_failure_payload_and_reports_error_class(self):
        sensitive = "private failure payload"
        payload = {"ok": False, "items": [{"ok": False, "error": sensitive, "error_class": "TimeoutError"}]}
        with tempfile.TemporaryDirectory() as state_dir, \
                mock.patch.object(self.indexer, "LOCK_DIR", pathlib.Path(state_dir)), \
                mock.patch.object(self.indexer, "refresh_all", return_value=payload), \
                mock.patch.object(sys, "argv", ["telemetry_indexer.py", "history", "--quiet"]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            with self.assertRaises(SystemExit) as raised:
                self.indexer.main()
        output = stdout.getvalue()
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(output, '{"ok":false,"count":1,"failed":1,"error_class":"refresh_failed"}\n')
        self.assertNotIn(sensitive, output)

    def run_history(self, payload):
        with tempfile.TemporaryDirectory() as state_dir, \
                mock.patch.object(self.indexer, "LOCK_DIR", pathlib.Path(state_dir)), \
                mock.patch.object(self.indexer, "refresh_all", return_value=payload), \
                mock.patch.object(sys, "argv", ["telemetry_indexer.py", "history", "--quiet"]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = 0
            try:
                self.indexer.main()
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_history_only_signalk_auth_failures_is_a_logged_skip(self):
        auth = {"ok": False, "error": "x", "error_kind": "signalk_auth_required"}
        payload = {"items": [{"ok": True}, dict(auth), dict(auth)]}
        code, out, err = self.run_history(payload)
        self.assertEqual(code, 0)
        self.assertEqual(out, '{"ok":true,"count":3,"failed":0,"error_class":"signalk_auth_required","skipped":2}\n')
        self.assertIn("telemetry index skipped 2 items: Signal K needs a read token; "
                      "run: sudo vesselstackctl signalk-token request", err)
        # The per-item results stay honest.
        self.assertEqual([item["ok"] for item in payload["items"]], [True, False, False])

    def test_history_auth_plus_other_failure_still_exits_1(self):
        for other in ({"ok": False, "error": "timeout"},
                      {"ok": False, "error": "x", "error_kind": "ha_auth_required"}):
            payload = {"items": [{"ok": False, "error": "x", "error_kind": "signalk_auth_required"}, other]}
            code, out, err = self.run_history(payload)
            self.assertEqual(code, 1)
            self.assertIn('"failed":2,"error_class":"refresh_failed"', out)
            self.assertNotIn("skipped", err)

    def test_history_only_missing_ha_token_is_a_logged_skip(self):
        missing = {"ok": False, "error": "x", "error_kind": "ha_token_missing"}
        payload = {"items": [{"ok": True}, dict(missing), dict(missing), dict(missing)]}
        code, out, err = self.run_history(payload)
        self.assertEqual(code, 0)
        self.assertEqual(out, '{"ok":true,"count":4,"failed":0,"error_class":"ha_token_missing","skipped":3}\n')
        self.assertIn("telemetry index skipped 3 items: Home Assistant token not set", err)
        self.assertIn("docs/REFERENCE.md", err)

    def test_history_missing_ha_token_and_signalk_token_both_skip(self):
        payload = {"items": [{"ok": False, "error": "x", "error_kind": "ha_token_missing"},
                             {"ok": False, "error": "x", "error_kind": "signalk_auth_required"}]}
        code, out, err = self.run_history(payload)
        self.assertEqual(code, 0)
        self.assertIn('"skipped":2', out)
        self.assertIn("skipped 1 items: Home Assistant token not set", err)
        self.assertIn("skipped 1 items: Signal K needs a read token", err)

    def test_history_missing_ha_token_plus_other_failure_still_exits_1(self):
        payload = {"items": [{"ok": False, "error": "x", "error_kind": "ha_token_missing"},
                             {"ok": False, "error": "timeout"}]}
        code, out, err = self.run_history(payload)
        self.assertEqual(code, 1)
        self.assertNotIn("skipped", err)

    def test_home_assistant_401_without_a_token_is_token_missing(self):
        import urllib.error
        ix = self.indexer
        for headers in ({}, {"Content-Type": "x"}):
            with mock.patch.object(ix.app, "load_auth_headers", return_value=headers):
                err = urllib.error.HTTPError("http://ha.invalid/api/history", 401, "Unauthorized", {}, io.BytesIO(b"secret"))
                failure = ix._failure(err, source="home_assistant")
            self.assertEqual(failure["error_kind"], "ha_token_missing")
            self.assertNotIn("secret", failure["error"])
        # A token that is set but rejected is still a failure.
        with mock.patch.object(ix.app, "load_auth_headers", return_value={"Authorization": "Bearer t"}):
            err = urllib.error.HTTPError("http://ha.invalid/api/history", 401, "Unauthorized", {}, io.BytesIO(b""))
            self.assertEqual(ix._failure(err, source="home_assistant")["error_kind"], "ha_auth_required")

    def test_unreadable_ha_config_is_not_a_rejected_token(self):
        import urllib.error
        ix = self.indexer
        with mock.patch.object(ix.app, "load_auth_headers", side_effect=AttributeError("malformed")):
            err = urllib.error.HTTPError("http://ha.invalid/api/history", 401, "Unauthorized", {}, io.BytesIO(b"secret"))
            failure = ix._failure(err, source="home_assistant")
        self.assertEqual(failure["error_kind"], "ha_config_invalid")
        self.assertNotIn("secret", failure["error"])
        self.assertNotIn("ha_config_invalid", ix.SKIP_KINDS)   # persistent: a failed run, not a hidden skip
        payload = {"items": [{"ok": False, "error_kind": "ha_config_invalid"}]}
        code, _out, err_text = self.run_history(payload)
        self.assertEqual(code, 1)
        self.assertNotIn("skipped", err_text)

    def test_installer_stops_telemetry_before_the_long_venv_build(self):
        text = (pathlib.Path(__file__).resolve().parents[1] / "install.sh").read_text()
        quiesce = text.index("trap restore_telemetry_on_exit EXIT\nstop_telemetry_for_migration\n")
        self.assertLess(text.index('STAGING_DIR=$(mktemp -d'), quiesce)
        self.assertLess(quiesce, text.index("pip_args=(install"))
        self.assertLess(quiesce, text.index('mv -f -- "$boat_chat_temp"'))

    def test_failure_classification(self):
        import urllib.error
        ix = self.indexer

        def http(code):
            return urllib.error.HTTPError("http://ha.invalid/api/history", code, "Unauthorized", {}, io.BytesIO(b"secret body"))

        token = mock.patch.object(ix.app, "load_auth_headers", return_value={"Authorization": "Bearer t"})
        token.start()
        self.addCleanup(token.stop)
        for code in (401, 403):
            ha = ix._failure(http(code), source="home_assistant")
            self.assertEqual(ha["error_kind"], "ha_auth_required")
            self.assertIn(f"HTTP {code}", ha["error"])
            self.assertNotIn("secret", ha["error"])
            self.assertEqual(ix._failure(http(code), source="signalk")["error_kind"], "signalk_auth_required")
        self.assertNotIn("error_kind", ix._failure(http(500), source="home_assistant"))
        sk = ix._failure(ValueError("signalk_auth_required"))
        self.assertEqual(sk["error_kind"], "signalk_auth_required")
        self.assertEqual(sk["error"], ix.app.SIGNALK_AUTH_REQUIRED_ERROR)
        self.assertNotIn("error_kind", ix._failure(RuntimeError("boom")))

    def test_history_service_execstart_requests_quiet_output(self):
        service = (ROOT / "systemd/vesselstack-telemetry-indexer.service.in").read_text()
        self.assertIn("telemetry_indexer.py run --quiet", service)


class IndexerCacheLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.indexer = load_indexer()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = pathlib.Path(tmp.name) / "memory.sqlite"
        patcher = mock.patch.object(self.indexer.memory_index, "db_path", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_history_run_keeps_profile_suffixed_shore_power_entries(self):
        ix = self.indexer
        app = ix.app
        cache = ix.telemetry_cache
        stored = {}

        def shore(message, use_cache=True):
            lower = message.lower()
            state = "off" if "turn off" in lower else "on" if "turn on" in lower else None
            key = app.shore_power_cache_key(state, 30)
            cache.put_summary("shore_power_history", key, {"target_state": state})
            stored[key] = state
            return {"target_state": state, "lookback_days": 30}

        ok = lambda *a, **k: {"available": True}
        with mock.patch.object(app, "shore_power_history_summary", side_effect=shore), \
                mock.patch.object(app, "engine_run_history_summary", side_effect=ok), \
                mock.patch.object(app, "fuel_usage_summary", side_effect=ok), \
                mock.patch.object(app, "fuel_economy_summary", side_effect=ok), \
                mock.patch.object(app, "battery_voltage_summary", side_effect=ok), \
                mock.patch.object(ix.memory_index, "ensure", return_value={}), \
                mock.patch.object(ix, "refresh_latest_context", return_value={}):
            ix.refresh_all()
        self.assertEqual(len(stored), 3)
        for key in stored:
            self.assertTrue(key.split(":")[2].startswith("profile-"))
            self.assertIsNotNone(cache.get_summary("shore_power_history", key))

    def test_history_run_classifies_home_assistant_401_for_shore_power(self):
        import urllib.error
        ix = self.indexer
        app = ix.app

        def shore(message, use_cache=True):
            raise urllib.error.HTTPError("http://ha.invalid/api/history", 401, "Unauthorized", {}, io.BytesIO(b""))

        ok = lambda *a, **k: {"available": True}
        with mock.patch.object(app, "load_auth_headers", return_value={"Authorization": "Bearer t"}), \
                mock.patch.object(app, "shore_power_history_summary", side_effect=shore), \
                mock.patch.object(app, "engine_run_history_summary", side_effect=ok), \
                mock.patch.object(app, "fuel_usage_summary", side_effect=ok), \
                mock.patch.object(app, "fuel_economy_summary", side_effect=ok), \
                mock.patch.object(app, "battery_voltage_summary", side_effect=ok), \
                mock.patch.object(ix.memory_index, "ensure", return_value={}), \
                mock.patch.object(ix, "refresh_latest_context", return_value={}):
            payload = ix.refresh_all()
        shore_items = [i for i in payload["items"] if i["category"] == "shore_power_history"]
        self.assertEqual(len(shore_items), 3)
        for item in shore_items:
            self.assertFalse(item["ok"])
            self.assertEqual(item["error_kind"], "ha_auth_required")
            self.assertNotIn("HTTP Error 401", item["error"])

    def test_indexed_summaries_live_45_minutes_but_shore_power_15(self):
        ix = self.indexer
        app = ix.app
        cache = ix.telemetry_cache
        self.assertEqual(app.TELEMETRY_CACHE_INDEXED_SECONDS, 45 * 60)
        self.assertEqual(app.TELEMETRY_CACHE_FRESH_SECONDS, 15 * 60)
        runtime = app.profile_runtime.current()
        key = app.fuel_economy_cache_key(365, app.ENGINE_RUNNING_RPM, runtime)
        shore_key = app.shore_power_cache_key(None, 30, runtime)
        now = int(__import__("time").time())

        def economy():
            return app.fuel_economy_summary(days=365)

        profile_payload = {"profile_fingerprint": runtime["fingerprint"], "calculation_version": 3, "marker": "cached"}
        cache.put_summary("fuel_economy", key, profile_payload, updated_at=now - 40 * 60)
        hit = economy()
        self.assertEqual(hit.get("marker"), "cached")
        cache.put_summary("fuel_economy", key, profile_payload, updated_at=now - 50 * 60)
        with mock.patch.object(app, "stream_influx", side_effect=lambda flux: iter([])):
            miss = economy()
        self.assertNotEqual(miss.get("marker"), "cached")

        cache.put_summary("shore_power_history", shore_key, {"profile_fingerprint": runtime["fingerprint"], "marker": "cached"}, updated_at=now - 20 * 60)
        self.assertIsNone(cache.get_summary("shore_power_history", shore_key, max_age_seconds=app.TELEMETRY_CACHE_FRESH_SECONDS))


if __name__ == "__main__":
    unittest.main()
