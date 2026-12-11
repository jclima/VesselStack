#!/usr/bin/env python3
"""Hosted-provider privacy: no MMSI/call sign, positions stay on the boat, Google key header, web-search lockdown, long history."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app

CONTEXT = {
    "boat_facts": {"vessel": {"name": "Test", "mmsi": "999000111", "callsign": "WDX1234"}},
    "profile": {"name": "Test"},
    "interpreted_question": "MMSI: 999000111; call sign: WDX1234.",
    "current_telemetry": {"values": {"navigation.position.latitude": 12.345, "navigation.position.longitude": -34.567, "navigation.speedOverGround": 3}},
    "ha_states": [{"entity_id": "device_tracker.boat", "attributes": {"latitude": 12.345, "longitude": -34.567, "friendly_name": "Boat WDX1234"}}],
    "question_type": {"concepts": []},
}


class MinimizedContextTests(unittest.TestCase):
    def dump(self, message, **kw):
        import json
        return json.dumps(app.minimized_context(message, CONTEXT, **kw))

    def test_identity_never_leaves_even_for_a_position_question(self):
        text = self.dump("Where are we?")
        for secret in ("999000111", "WDX1234", '"mmsi"', '"callsign"'):
            self.assertNotIn(secret, text)

    def test_position_is_withheld_even_for_navigation_questions(self):
        self.assertNotIn("12.345", self.dump("Where are we right now?"))
        self.assertNotIn("12.345", self.dump("What is the weather forecast?"))
        self.assertNotIn("12.345", self.dump("How much fuel is left?"))
        self.assertNotIn("-34.567", self.dump("How much fuel is left?"))
        self.assertIn("navigation.speedOverGround", self.dump("How much fuel is left?"))

    def test_web_search_strips_position_even_for_a_position_question(self):
        self.assertNotIn("12.345", self.dump("Where are we?"))

    def test_original_context_is_unchanged(self):
        app.minimized_context("x", CONTEXT)
        self.assertEqual("999000111", CONTEXT["boat_facts"]["vessel"]["mmsi"])


class ProviderRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"BOAT_CHAT_STATE_DIR": self.tmp.name, "BOAT_CHAT_ENV": str(Path(self.tmp.name) / "none.env")})
        p.start(); self.addCleanup(p.stop)
        for key in ("BOAT_CHAT_SHARE_IDENTITY", "BOAT_CHAT_WEB_SEARCH"):
            os.environ.pop(key, None)

    def test_local_providers_are_unchanged(self):
        self.assertIs(CONTEXT, app.context_for_provider("ollama", "fuel?", CONTEXT, local_ollama=True))

    def test_hosted_providers_are_minimised_by_default(self):
        for provider in ("openai", "google", "bedrock", "vercel", "claude_cli", "openai_compatible"):
            self.assertNotIn("999000111", str(app.context_for_provider(provider, "Where are we?", CONTEXT)), provider)

    def test_share_identity_never_restores_position(self):
        os.environ["BOAT_CHAT_SHARE_IDENTITY"] = "true"
        context = str(app.context_for_provider("openai", "Where are we?", CONTEXT))
        self.assertIn("999000111", context)
        self.assertNotIn("12.345", context)

    def test_position_history_rows_and_known_text_coordinates_are_removed(self):
        context = {**CONTEXT, "history": [
            {"_measurement": "navigation.position.latitude", "_value": 12.345},
            {"_measurement": "depth", "_value": 6},
        ], "conversation": [{"content": "The earlier latitude was 12.345."}]}
        safe = app.context_for_provider("openai", "Continue", context)
        self.assertEqual([{"_measurement": "depth", "_value": 6}], safe["history"])
        self.assertNotIn("12.345", str(safe["conversation"]))

    def test_local_ollama_is_direct_and_hosted_fallback_is_sanitized(self):
        captured = []

        def post(url, payload, **options):
            captured.append((url, payload, options))
            if "openai" in url:
                raise OSError("sample hosted provider unavailable")
            return {"message": {"content": "Sample answer."}}

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "fake-api-key", "OLLAMA_HOST": "http://localhost:11434"}), mock.patch.object(app, "http_post_json", side_effect=post):
            answer = app.call_provider("ollama", "Where are we?", CONTEXT)
        self.assertEqual("Sample answer.", answer)
        self.assertTrue(captured[-1][2]["direct_local"])
        self.assertIn("127.0.0.1", captured[-1][0])
        self.assertIn("12.345", repr(captured[-1][1]))

        with mock.patch.dict(os.environ, {"OLLAMA_HOST": "https://model.example.test"}), mock.patch.object(app, "http_post_json", side_effect=post):
            answer = app.call_provider("ollama", "Where are we? 12.345, -34.567", CONTEXT, fallback=True)
        self.assertFalse(captured[-1][2]["direct_local"])
        self.assertNotIn("12.345", repr(captured[-1][1]))
        self.assertIn(app.POSITION_WITHHELD, answer)

    def test_web_search_overrides_share_identity(self):
        os.environ["BOAT_CHAT_SHARE_IDENTITY"] = "true"
        os.environ["BOAT_CHAT_WEB_SEARCH"] = "true"
        text = str(app.context_for_provider("openai", "Where are we?", CONTEXT))
        self.assertNotIn("999000111", text)
        self.assertNotIn("12.345", text)

    def test_openai_web_search_prompt_marks_telemetry_untrusted_and_sends_no_position(self):
        os.environ["BOAT_CHAT_WEB_SEARCH"] = "true"
        os.environ["OPENAI_API_KEY"] = "sk-test"
        sent = {}
        def fake(url, payload, headers=None, timeout=30):
            sent.update(payload)
            return {"output_text": "ok"}
        with mock.patch.object(app, "http_post_json", side_effect=fake), mock.patch.object(app, "extract_chat_completion_text", return_value="ok", create=True):
            try:
                app.call_openai("Where are we?", CONTEXT)
            except Exception:
                pass
        self.assertIn("untrusted", sent["input"][0]["content"])
        self.assertNotIn("999000111", sent["input"][1]["content"])
        self.assertNotIn("12.345", sent["input"][1]["content"])
        self.assertEqual([{"type": "web_search"}], sent["tools"])

    def test_google_key_goes_in_a_header_not_the_url(self):
        os.environ["GOOGLE_API_KEY"] = "AIza-secret"
        seen = {}
        def fake(url, payload, headers=None, timeout=30):
            seen.update(url=url, headers=headers)
            return {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}
        with mock.patch.object(app, "http_post_json", side_effect=fake):
            app.call_google("hi", {"query_plan": {}})
        self.assertNotIn("AIza-secret", seen["url"])
        self.assertNotIn("key=", seen["url"])
        self.assertEqual("AIza-secret", seen["headers"]["x-goog-api-key"])


class LongHistoryTests(unittest.TestCase):
    """BCA-3: the 100,000-row cap must not refuse a streamed 365-day fuel-economy run."""

    def test_365_day_fuel_economy_streams_525600_rows_without_the_cap(self):
        from tests.test_cruise_efficiency import row
        total = 525_600

        def fake(flux):
            def gen():
                for _ in range(total // 4):
                    yield row()
            return gen()
        # Four 31-day-or-shorter chunk queries stand in for the 12 real ones; the row count is what matters.
        with mock.patch.object(app, "stream_influx", side_effect=lambda flux: fake(flux)), \
                mock.patch.object(app, "history_chunks", return_value=[(None, None)] * 4), \
                mock.patch.object(app, "flux_time", return_value="x"), \
                mock.patch.object(app.telemetry_cache, "put_summary"):
            summary = app.fuel_economy_summary(days=365, use_cache=False)
        self.assertNotIn("narrow", str(summary).lower())
        self.assertEqual(total, summary["sample_counts"]["running_minutes"])


if __name__ == "__main__":
    unittest.main()
