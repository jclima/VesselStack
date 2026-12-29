#!/usr/bin/env python3
"""Questions answered through the tool loop with a scripted model.  All data is fictional."""
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "tests"))
import agent_tools
import app
import chat_budget
import test_agent_registration as registration

TOKENS = 100


def reply(style, *, calls=(), text=""):
    """One provider response, in the shape the adapter for this provider reads."""
    if style == "anthropic":
        content = [{"type": "tool_use", "id": f"t{i}", "name": name, "input": arguments}
                   for i, (name, arguments) in enumerate(calls)] or [{"type": "text", "text": text}]
        return {"stop_reason": "tool_use" if calls else "end_turn", "content": content,
                "usage": {"input_tokens": TOKENS, "output_tokens": 0}}
    if style == "responses":
        output = [{"type": "function_call", "call_id": f"t{i}", "name": name, "arguments": json.dumps(arguments)}
                  for i, (name, arguments) in enumerate(calls)] or [
                      {"type": "message", "content": [{"type": "output_text", "text": text}]}]
        return {"status": "completed", "output": output, "usage": {"total_tokens": TOKENS}}
    message = {"content": text}
    if calls:
        message["tool_calls"] = [{"id": f"t{i}", "type": "function",
                                  "function": {"name": name, "arguments": json.dumps(arguments)}}
                                 for i, (name, arguments) in enumerate(calls)]
    return {"choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"total_tokens": TOKENS}}


def refused(status, body):
    return urllib.error.HTTPError("https://model.example.test", status, "no", {}, io.BytesIO(body.encode()))


class Scripted(registration.Registered):
    def setUp(self):
        super().setUp()
        keys = {"BOAT_CHAT_AGENT_TOOLS": "read", "ANTHROPIC_API_KEY": "example-key", "XAI_API_KEY": "example-key",
                "OPENAI_API_KEY": "example-key", "OPENROUTER_API_KEY": "example-key", "BOAT_CHAT_PROVIDER": "anthropic",
                "BOAT_CHAT_BASE_URL": "https://model.example.test/v1", "BOAT_CHAT_API_KEY": "example-key",
                "BOAT_CHAT_AGENT_DESTINATION": "anthropic https://api.anthropic.com/v1"}
        environment = mock.patch.dict(os.environ, keys)
        environment.start()
        self.addCleanup(environment.stop)
        for key in ("BOAT_CHAT_MODEL", "BOAT_CHAT_FALLBACK_PROVIDER", "BOAT_CHAT_FALLBACK_MODEL",
                    "BOAT_CHAT_DAILY_TOKEN_BUDGET", "BOAT_CHAT_MAX_TOKENS", "BOAT_CHAT_AGENT_MAX_STEPS"):
            os.environ.pop(key, None)
        self.sent = []

    def agree(self, provider):
        """Make provider the main service and the one the owner agreed lookups with."""
        os.environ["BOAT_CHAT_PROVIDER"] = provider
        os.environ["BOAT_CHAT_AGENT_DESTINATION"] = app.agent_destination.destination(
            provider, app.setting_value, app.attempt_model(provider, None))

    def model(self, *script):
        queue = list(script)

        def post(url, payload, **options):
            self.sent.append((url, json.loads(json.dumps(payload)), options))
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            chat_budget.note_response(item)
            return item

        return mock.patch.object(app, "http_post_json", side_effect=post)

    def context(self, **extra):
        context = {"question_type": {"concepts": []}, "query_plan": {}, "now_utc": "2026-12-23T12:00:00Z",
                   "profile": app.profile_runtime.current()["profile"], "boat_facts": json.loads(json.dumps(registration.FACTS))}
        context.update(extra)
        return context

    def tool_results(self):
        return json.dumps(self.sent[1:])


class AgentScenarioTests(Scripted):
    def test_scenario_fuel_economy_calls_fuel_report_last_30_days(self):
        asked = []
        summary = lambda **kwargs: asked.append(kwargs["window"]["label"]) or dict(registration.FUEL)
        context = self.context()
        with registration.sources(fuel_economy_summary=summary), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "economy", "window": "last_30_days"})]),
                reply("anthropic", text="You used 26.4 gallons.")):
            answer = app.call_model("show me fuel economy for this past month", context)
        self.assertEqual("You used 26.4 gallons.", answer)
        self.assertEqual(["last 30 days"], asked)
        url, payload, options = self.sent[0]
        self.assertEqual("https://api.anthropic.com/v1/messages", url)
        self.assertIn("## Boat tools", payload["system"])
        self.assertEqual(11, len(payload["tools"]))
        self.assertTrue(options["refuse_redirects"])
        self.assertEqual(4096, payload["max_tokens"])
        self.assertEqual({"steps": 2, "tools": ["fuel_report"]}, context["_agent"])

    def test_scenario_next_maintenance_calls_maintenance_schedule(self):
        with registration.sources(), self.model(
                reply("chat", calls=[("maintenance_schedule", {})]), reply("chat", text="Port is due at 500 h.")):
            self.agree("xai")
            context = self.context()
            answer = app.call_model("when is my next engine maintenance?", context)
        self.assertEqual("Port is due at 500 h.", answer)
        self.assertEqual("https://api.grok.com/v1/chat/completions", self.sent[0][0])
        self.assertEqual(["maintenance_schedule"], context["_agent"]["tools"])
        self.assertNotIn("SECRET-NOTE", self.tool_results())

    def test_scenario_camera_calls_ha_entities_and_search_docs(self):
        self.agree("openai")
        context = self.context()
        with registration.sources(), self.model(
                reply("responses", calls=[("ha_entities", {"search": "camera"}), ("search_docs", {"query": "garmin camera"})]),
                reply("responses", text="Add the camera in Home Assistant.")):
            answer = app.call_model("How do I add my garmin camera to my homassistant dashboard", context)
        self.assertEqual("Add the camera in Home Assistant.", answer)
        self.assertEqual("https://api.openai.com/v1/responses", self.sent[0][0])
        self.assertEqual(["ha_entities", "search_docs"], context["_agent"]["tools"])
        self.assertIn("camera.stern", self.tool_results())
        # Nothing from the planted identity or position leaves in any request, including the digest.
        outbound = json.dumps([payload for _, payload, _ in self.sent], ensure_ascii=False).casefold()
        for leak in registration.LEAKS:
            self.assertNotIn(leak.casefold(), outbound)

    def test_question_digest_and_history_are_filtered_for_a_hosted_model(self):
        planted = f"{registration.NAME} {registration.MMSI} at {registration.LAT}, {registration.LON}"
        context = self.context(computed_answer=planted, interpreted_question=planted,
                               conversation=[{"role": "user", "content": planted}])
        with registration.sources(), self.model(reply("anthropic", text="ok")):
            app.call_model(planted, context)
        outbound = json.dumps(self.sent[0][1]).casefold()
        for leak in registration.LEAKS:
            self.assertNotIn(leak.casefold(), outbound)
        self.assertIn("computed_answer", self.sent[0][1]["messages"][0]["content"])
        self.assertNotIn("Context digest", self.sent[0][1]["system"])

    def test_values_after_a_line_break_are_filtered_from_the_digest(self):
        only_signalk = "999000456"
        planted = f"Status:\n{registration.NAME}\n{registration.LAT}\t{only_signalk}\n{registration.CALLSIGN}"
        signalk = dict(registration.SIGNALK, mmsi=only_signalk)
        context = self.context(computed_answer=planted, conversation=[{"role": "assistant", "content": planted}])
        with registration.sources(get_signalk_self=lambda: dict(signalk)), self.model(reply("anthropic", text="ok")):
            app.call_model("hello", context)
        outbound = json.dumps(self.sent[0][1])
        for leak in (registration.NAME, "12.345", only_signalk, registration.CALLSIGN):
            self.assertNotIn(leak, outbound)

    def test_fallback_uses_its_own_model_not_the_primary_one(self):
        os.environ.update({"BOAT_CHAT_MODEL": "claude-sonnet-5-6", "BOAT_CHAT_FALLBACK_PROVIDER": "xai"})
        for mode in ("read", "off"):
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = mode
            self.sent.clear()
            with registration.sources(), self.model(refused(500, "boom"), reply("chat", text="ok")):
                app.call_model("fuel?", self.context())
            self.assertEqual("grok-4.7", self.sent[1][1]["model"], mode)
        os.environ.update({"BOAT_CHAT_PROVIDER": "xai", "BOAT_CHAT_MODEL": "grok-4.7",
                           "BOAT_CHAT_FALLBACK_PROVIDER": "anthropic"})
        self.sent.clear()
        with registration.sources(), self.model(refused(500, "boom"), reply("anthropic", text="ok")):
            app.call_model("fuel?", self.context())
        self.assertEqual("claude-sonnet-5-6", self.sent[1][1]["model"])

    def test_unreadable_seed_keeps_free_text_out_of_the_digest(self):
        context = self.context(computed_answer="private words", conversation=[{"role": "user", "content": "private words"}])
        with registration.sources(get_signalk_self=lambda: {"error": "down"}), self.model(reply("anthropic", text="ok")):
            app.call_model("hello", context)
        self.assertNotIn("private words", json.dumps(self.sent[0][1]))

    def test_sources_panel_lists_tool_readings_with_times(self):
        context = self.context()
        with registration.sources(), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "usage"})]), reply("anthropic", text="ok")):
            app.call_model("fuel?", context)
        rows = app.answer_experience(context)["evidence"]
        row = next(row for row in rows if row["label"] == "Boat lookup reading")
        self.assertEqual("InfluxDB", row["source"])
        self.assertIn("Fuel used, last 30 days: 26.42 gal", row["value"])
        self.assertIsNotNone(row["observed_at"])
        self.assertIn("Dec 20", row["detail"])
        context = self.context()
        with registration.sources(), self.model(
                reply("anthropic", calls=[("search_docs", {"query": "camera"})]), reply("anthropic", text="ok")):
            app.call_model("camera?", context)
        rows = app.answer_experience(context)["evidence"]
        self.assertEqual({"label": "Boat lookups used", "detail": "search_docs"}, rows[0])

    def test_untimed_reading_says_so_and_rows_stay_capped(self):
        context = self.context(_tool_evidence=[
            {"label": f"Reading {i}", "value": i, "unit": "V", "time": None, "source": "Signal K", "tool": "current_readings"}
            for i in range(20)])
        rows = app.answer_experience(context)["evidence"]
        self.assertEqual(8, len([row for row in rows if row.get("reading")]))
        self.assertIn("time not reported", rows[0]["detail"])

    def test_tool_evidence_is_not_in_safe_context(self):
        handler = app.BoatChatHandler.__new__(app.BoatChatHandler)
        handler.headers = {}
        shown = handler.safe_context({"_tool_evidence": [{"label": "x"}], "_agent": {"steps": 1}})
        self.assertEqual({"query_plan", "context_profile"}, set(shown))

    def test_telegram_bridge_request_sends_no_tools(self):
        with registration.sources(), self.model(reply("anthropic", text="ok")):
            app.call_model("fuel?", self.context(_bridge=True))
        self.assertNotIn("tools", self.sent[0][1])

    def test_tools_off_sends_no_tools(self):
        for value in ("off", ""):
            self.sent.clear()
            os.environ["BOAT_CHAT_AGENT_TOOLS"] = value
            with registration.sources(), self.model(reply("anthropic", text="ok")):
                self.assertEqual("ok", app.call_model("fuel?", self.context()))
            self.assertNotIn("tools", self.sent[0][1])
        os.environ["BOAT_CHAT_AGENT_TOOLS"] = "propose"
        self.assertEqual("propose", app.agent_tools_mode())

    def test_provider_error_mid_loop_returns_deterministic_and_counts_tokens(self):
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = "100000"
        context = self.context(answer_mode="explain")
        with registration.sources(), mock.patch.object(app, "answer_from_facts", return_value="Computed answer."), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "usage"})]), refused(500, "boom")):
            answer = app.generate_answer("explain the fuel", context)
        self.assertIn("Computed answer.", answer)
        self.assertEqual(TOKENS, chat_budget.used_today(app.LOCAL_TZ))
        self.assertNotIn("_tool_evidence", context)

    def test_budget_counts_every_step(self):
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = "100000"
        call = reply("anthropic", calls=[("fuel_report", {"kind": "usage"})])
        with registration.sources(), self.model(call, call, reply("anthropic", text="ok")):
            app.call_model("fuel?", self.context())
        self.assertEqual(3 * TOKENS, chat_budget.used_today(app.LOCAL_TZ))

    def test_budget_stops_the_loop(self):
        os.environ["BOAT_CHAT_DAILY_TOKEN_BUDGET"] = str(TOKENS)
        context = self.context()
        with registration.sources(), self.model(reply("anthropic", calls=[("fuel_report", {"kind": "usage"})])):
            answer = app.call_model("fuel?", context)
        self.assertEqual(app.budget_exhausted_message(TOKENS), answer)
        self.assertEqual(1, len(self.sent))
        self.assertNotIn("_tool_evidence", context)

    def test_max_steps_setting_limits_the_loop(self):
        os.environ["BOAT_CHAT_AGENT_MAX_STEPS"] = "2"
        with registration.sources(), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "usage"})]), reply("anthropic", text="ok")):
            app.call_model("fuel?", self.context())
        self.assertEqual({"type": "none"}, self.sent[1][1]["tool_choice"])

    def test_tools_unsupported_falls_back_to_answer_only(self):
        os.environ["BOAT_CHAT_MODEL"] = "example-model"
        self.agree("openai_compatible")
        context = self.context()
        with registration.sources(), self.model(refused(400, "this model does not support tools"),
                                                reply("chat", text="Plain answer.")):
            self.assertEqual("Plain answer.", app.call_model("fuel?", context))
        self.assertIn("tools", self.sent[0][1])
        self.assertNotIn("tools", self.sent[1][1])
        self.assertNotIn("_tool_evidence", context)

    def test_web_search_is_off_in_tool_mode(self):
        self.agree("openai")
        os.environ["BOAT_CHAT_WEB_SEARCH"] = "true"
        with registration.sources(), self.model(reply("responses", text="ok")):
            app.call_model("fuel?", self.context())
        self.assertNotIn("web_search", json.dumps(self.sent[0][1]))

    def test_evidence_of_a_failed_primary_is_not_shown_with_the_fallback_answer(self):
        os.environ["BOAT_CHAT_FALLBACK_PROVIDER"] = "xai"
        context = self.context()
        with registration.sources(), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "usage"})]), refused(500, "boom"),
                reply("chat", text="From the backup.")):
            answer = app.call_model("fuel?", context)
        self.assertIn("From the backup.", answer)
        # The backup was not agreed, so it looked nothing up and the failed service's sources are gone.
        self.assertNotIn("_agent", context)
        self.assertNotIn("_tool_evidence", context)

    def test_no_evidence_survives_when_every_provider_fails(self):
        os.environ["BOAT_CHAT_FALLBACK_PROVIDER"] = "local"
        context = self.context()
        with registration.sources(), self.model(
                reply("anthropic", calls=[("fuel_report", {"kind": "usage"})]), refused(500, "boom")):
            app.call_model("fuel?", context)
        self.assertNotIn("_tool_evidence", context)
        self.assertNotIn("_agent", context)

    def test_local_primary_data_never_reaches_a_hosted_fallback(self):
        os.environ.update({"OLLAMA_HOST": "http://127.0.0.1:11434", "BOAT_CHAT_FALLBACK_PROVIDER": "xai"})
        self.agree("ollama")
        context = self.context(boat_facts={})
        with registration.sources(), self.model(
                reply("chat", calls=[("nearby_vessels", {})]), refused(500, "boom"),
                reply("chat", text="From the backup.")):
            answer = app.call_model("who is near", context)
        self.assertIn("From the backup.", answer)
        self.assertIn(str(registration.LAT), json.dumps(self.sent[1][1]))  # the local model did see it
        hosted = json.dumps([payload for url, payload, _ in self.sent if "api.grok.com" in url], ensure_ascii=False)
        self.assertTrue(hosted)
        self.assertNotIn('"tools"', hosted)  # agreeing to the local model covers no other service
        for leak in registration.LEAKS:
            self.assertNotIn(leak.casefold(), hosted.casefold())
        self.assertNotIn("_tool_evidence", context)

    def test_no_registered_tool_can_write(self):
        for tool in agent_tools.tools():  # a proposal changes nothing and is not offered unless asked for
            self.assertTrue(tool.read_only or tool.name == "propose_automation", tool.name)
        writers = ("save_maintenance", "save_engine_meter", "update_settings", "clear_session")
        with registration.sources():
            patched = [mock.patch.object(app.session_store if hasattr(app.session_store, name) else app, name,
                                         side_effect=AssertionError(name)) for name in writers]
            for item in patched:
                item.start()
                self.addCleanup(item.stop)
            for name, arguments in registration.ARGUMENTS.items():
                self.assertTrue(agent_tools.dispatch(name, arguments, app.agent_caller("openai", "x"))["ok"], name)


if __name__ == "__main__":
    unittest.main()
