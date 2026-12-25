#!/usr/bin/env python3
"""Daily token budget (BOAT_CHAT_DAILY_TOKEN_BUDGET) plus BCA-9/10 leftovers (SoC metadata, maintenance errors, embedding flips)."""
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(ROOT / "tests"))
import owner_fixtures
import app
import chat_budget
import config_registry
import memory_index
import session_store
import signalk_units


class BudgetCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"BOAT_CHAT_STATE_DIR": self.tmp.name, "BOAT_CHAT_PROVIDER": "openai"})
        env.start()
        self.addCleanup(env.stop)
        for key in ("BOAT_CHAT_DAILY_TOKEN_BUDGET", "BOAT_CHAT_FALLBACK_PROVIDER"):
            os.environ.pop(key, None)
        self.original_env_config = app.ENV_CONFIG
        app.ENV_CONFIG = Path(self.tmp.name) / "missing.env"
        self.addCleanup(setattr, app, "ENV_CONFIG", self.original_env_config)
        self.path = chat_budget.state_path()

    def set_budget(self, value):
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = value


class BudgetStoreTests(BudgetCase):
    def test_parse_budget_off_values(self):
        for raw in ("", None, "0", "  ", "abc", "-5", "1.5"):
            self.assertEqual(0, chat_budget.parse_budget(raw), raw)
        self.assertEqual(5000, chat_budget.parse_budget(" 5000 "))

    def test_usage_persists_across_restart(self):
        chat_budget.record(300)
        chat_budget.record(200)
        self.assertEqual(500, json.loads(self.path.read_text())["tokens"])
        # A restarted process reads the same file.
        self.assertEqual(500, chat_budget.used_today())
        self.assertTrue(chat_budget.exhausted(500))
        self.assertFalse(chat_budget.exhausted(501))
        self.assertFalse(chat_budget.exhausted(0))

    def test_day_rolls_over_at_boat_local_midnight(self):
        tz = ZoneInfo("America/New_York")
        # 23:30 local on the 1st is 03:30 UTC on the 2nd: usage belongs to the local 1st.
        before = dt.datetime(2026, 7, 2, 3, 30, tzinfo=dt.timezone.utc)
        chat_budget.record(1000, tz, before)
        self.assertEqual("2026-07-01", json.loads(self.path.read_text())["day"])
        self.assertEqual(1000, chat_budget.used_today(tz, before + dt.timedelta(minutes=20)))
        self.assertEqual(0, chat_budget.used_today(tz, before + dt.timedelta(minutes=31)))
        self.assertEqual("2026-07-02", chat_budget.day_key(None, before), "no time zone falls back to the UTC date")

    def test_corrupt_file_is_quarantined_and_counts_as_zero(self):
        for content in ("{not json", json.dumps({"day": "x", "tokens": -1}), json.dumps([1, 2])):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(content)
            self.assertEqual(0, chat_budget.used_today())
            self.assertFalse(self.path.exists())
        self.assertEqual(3, len(list(self.path.parent.glob("chat-budget.json.corrupt-*"))))
        self.assertEqual(7, chat_budget.record(7))

    def test_usage_from_provider_responses(self):
        u = chat_budget.usage_from_response
        self.assertEqual(30, u({"usage": {"input_tokens": 10, "output_tokens": 20}}))
        self.assertEqual(9, u({"usage": {"prompt_tokens": 4, "completion_tokens": 5, "total_tokens": 9}}))
        self.assertEqual(12, u({"usageMetadata": {"totalTokenCount": 12}}))
        self.assertEqual(8, u({"prompt_eval_count": 5, "eval_count": 3}))
        self.assertEqual(6, u({"usage": {"inputTokens": 2, "outputTokens": 4}}))
        self.assertIsNone(u({"choices": []}))
        self.assertIsNone(u("text"))


class BudgetGateTests(BudgetCase):
    def test_off_by_default_calls_provider_and_writes_nothing(self):
        with mock.patch.object(app, "call_openai", return_value="model answer") as provider:
            self.assertEqual("model answer", app.call_model("why is the battery low?", {}))
        provider.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_reported_usage_is_recorded_then_provider_is_blocked(self):
        self.set_budget("100")

        def fake_openai(message, context, **kwargs):
            chat_budget.note_response({"usage": {"input_tokens": 70, "output_tokens": 40}})
            return "model answer"

        with mock.patch.object(app, "call_openai", side_effect=fake_openai) as provider:
            self.assertEqual("model answer", app.call_model("why?", {}))
            self.assertEqual(110, chat_budget.used_today(app.LOCAL_TZ))
            answer = app.call_model("why again?", {})
        self.assertEqual(1, provider.call_count, "no provider call once the day's budget is spent")
        self.assertIn("budget", answer)
        self.assertTrue(answer.startswith("I gathered the available boat data, but"))

    def test_estimate_is_used_when_provider_reports_nothing(self):
        self.set_budget("1000000")
        with mock.patch.object(app, "call_claude_cli", return_value="x" * 400):
            app.call_provider("claude_cli", "why?", {})
        self.assertGreaterEqual(chat_budget.used_today(app.LOCAL_TZ), 100)

    def test_fallback_provider_is_not_called_when_budget_spent(self):
        self.set_budget("10")
        os.environ["BOAT_CHAT_FALLBACK_PROVIDER"] = "ollama"
        chat_budget.record(10, app.LOCAL_TZ)
        with mock.patch.object(app, "call_openai") as primary, mock.patch.object(app, "call_ollama") as fallback:
            self.assertIn("budget", app.call_model("why?", {}))
        primary.assert_not_called()
        fallback.assert_not_called()

    def test_direct_call_provider_raises_when_spent(self):
        self.set_budget("10")
        chat_budget.record(10, app.LOCAL_TZ)
        with mock.patch.object(app, "call_openai") as provider:
            with self.assertRaises(app.ModelCallError):
                app.call_provider("openai", "why?", {}, raise_on_error=True)
            self.assertIn("budget", app.call_provider("openai", "why?", {}))
        provider.assert_not_called()

    def test_deterministic_answer_survives_spent_budget(self):
        self.set_budget("10")
        chat_budget.record(50, app.LOCAL_TZ)
        context = {"question_type": {}, "answer_mode": "detailed"}
        with mock.patch.object(app, "answer_from_battery_voltage", return_value="House bank: 12.8 V."), \
             mock.patch.object(app, "call_openai") as provider:
            self.assertEqual("House bank: 12.8 V.", app._generate_answer("explain the battery voltage", context))
        provider.assert_not_called()

    def test_registry_and_settings_validation(self):
        self.assertEqual("boat-chat", config_registry.SETTINGS["BOAT_CHAT_DAILY_TOKEN_BUDGET"].component)
        self.assertEqual("", config_registry.validate_value("BOAT_CHAT_DAILY_TOKEN_BUDGET", "", allow_blank=True))
        self.assertEqual("5000", config_registry.validate_value("BOAT_CHAT_DAILY_TOKEN_BUDGET", "5000"))
        for bad in ("1.5", "abc", "-1"):
            with self.assertRaises(ValueError):
                config_registry.validate_value("BOAT_CHAT_DAILY_TOKEN_BUDGET", bad)
        self.assertIn("BOAT_CHAT_DAILY_TOKEN_BUDGET", app.SETTING_KEYS)
        app.validate_settings_update({"BOAT_CHAT_DAILY_TOKEN_BUDGET": "0"})
        with self.assertRaises(ValueError):
            app.validate_settings_update({"BOAT_CHAT_DAILY_TOKEN_BUDGET": "lots"})


class StateOfChargeMetadataTests(unittest.TestCase):
    SOC = "electrical.batteries.house.capacity.stateOfCharge"

    def test_spec_ratio_metadata_is_not_guessed(self):
        self.assertEqual((150.0, "%"), signalk_units.canonical(self.SOC, 1.5, "ratio"))
        self.assertEqual((100.0, "%"), signalk_units.canonical(self.SOC, 1.0, "ratio"))

    def test_without_metadata_documented_percent_heuristic_is_kept(self):
        self.assertEqual((85, "%"), signalk_units.canonical(self.SOC, 85))
        self.assertEqual((85.0, "%"), signalk_units.canonical(self.SOC, 0.85))


class MaintenanceErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        owner_fixtures.isolate(self, self.tmp.name)
        env = mock.patch.dict(os.environ, {"BOAT_CHAT_PROVIDER": "local", "BOAT_CHAT_ACCESS_TOKEN": "tok"})
        env.start()
        self.addCleanup(env.stop)
        original = app.ENV_CONFIG
        app.ENV_CONFIG = Path(self.tmp.name) / "missing.env"
        self.addCleanup(setattr, app, "ENV_CONFIG", original)
        app.RATE_LIMIT_REQUESTS.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.BoatChatHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, payload):
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/maintenance", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json", "X-Boat-Chat-Token": "tok"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_bad_input_is_400(self):
        for payload in (["a"], {"title": "x", "id": [1]}):
            status, body = self.post(payload)
            self.assertEqual(400, status, payload)
            self.assertIn("error", body)

    def test_store_failure_is_503_json(self):
        with mock.patch.object(session_store.owner_store, "connect", side_effect=sqlite3.OperationalError("disk I/O error")):
            status, body = self.post({"title": "Inspect belts"})
        self.assertEqual(503, status)
        self.assertIn("could not be saved", body["error"])


class EmbeddingBackendFlipTests(unittest.TestCase):
    def test_vectors_from_another_backend_are_not_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "doc.md"
            doc.write_text("# Battery\nThe house battery bank is charged by solar.\n")
            db = Path(tmp) / "m.sqlite"
            memory_index.rebuild([doc], db)
            conn = sqlite3.connect(db)
            conn.execute("update index_meta set value = ? where key = 'last_rebuild'",
                         (json.dumps({"embedding_backend": "sentence-transformers:other"}),))
            conn.commit(); conn.close()
            with mock.patch.object(memory_index, "load_sqlite_vec", return_value=True), \
                 mock.patch.object(memory_index, "embed_text", return_value=[0.0] * 8):
                results = memory_index.search("battery solar", path=db)
            self.assertTrue(all(r["retrieval"] == "fts" for r in results))


if __name__ == "__main__":
    unittest.main()
