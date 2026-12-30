#!/usr/bin/env python3
"""Answers without lookups follow the same privacy rules as lookups.  Every name, place and reading is fictional."""
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "boat-chat", ROOT / "tests"):
    sys.path.insert(0, str(folder))
import app
import chat_budget
import test_agent_registration as registration

NAME, MMSI, CALL, LAT, LON = "Example Lantern", "999000123", "ZZ9XYZ", 12.345678, -45.678912  # public-tree: allow (fictional)
PORT_NAME, TOWN = "Example Haven", "Exampleburg"
VESSELS = [("FERRY ONE", 0.62, 71.3), ("HERON DUSK II", 3.47, 143.9)]
AIS = {"targets": [{"name": name, "mmsi": "99900099%d" % index, "distance_nm": distance, "bearing_deg": bearing,
                    "position_stale": False} for index, (name, distance, bearing) in enumerate(VESSELS)]}
FACTS = {"vessel": {"name": NAME, "mmsi": MMSI, "callsign": CALL, "home_port": PORT_NAME, "registration": "REG-EX-4471"},
         "notes": {"dock": f"{NAME} {MMSI} {CALL} winters at {PORT_NAME}, {LAT}, {LON}.",
                   "tow": "FERRY ONE passed 0.62 nm away, bearing 71.3.", "clock": "America/Toronto",
                   "light": "Sunrise 06:41:17 and sunset 18:12:09."}}
SIGNALK = {"name": NAME, "mmsi": MMSI, "communication": {"callsignVhf": CALL},
           "navigation": {"position": {"value": {"latitude": LAT, "longitude": LON}}}}
NOW = "2026-12-23T12:00:00Z"
STAMP = "2026-12-23T11:59:00Z"
FREE = (f"{NAME} {MMSI} {CALL} at {LAT}, {LON}. FERRY ONE is 0.62 nm away bearing 71.3. HERON DUSK II too. "
        f"Near {TOWN}, home port {PORT_NAME}.\nSunrise is 06:41:17. Clock America/Toronto.")


def ha(entity, value, unit="", name=""):
    row = {"entity_id": entity, "state": value, "unit": unit, "friendly_name": name, "last_updated_local": STAMP}
    return {key: item for key, item in row.items() if item}


HA = [ha("sensor.house_voltage", "12.4", "V", "House battery"), ha("sensor.fuel_tank_1_level", "63", "%", "Fuel tank 1"),
      ha("sensor.port_engine_hours", "812", "h", "Port engine hours"), ha("sensor.wind_speed", "9.7", "kn", "Wind speed"),
      ha("sensor.sun_next_rising", "2026-12-24T06:41:17+00:00"), ha("sun.sun", "below_horizon"),
      ha("weather.home", "cloudy", name=f"Weather {TOWN}"), ha("sensor.nearest_place", TOWN),
      ha("sensor.clock", "America/Toronto"), ha("zone.marina", "0", name=PORT_NAME),
      ha("sensor.ais_ferry_one_distance", "0.62", "nm", "AIS FERRY ONE distance")]
STATES = [{"entity_id": row["entity_id"], "state": row["state"],
           "attributes": {"friendly_name": row.get("friendly_name")}} for row in HA]

# What must never leave the boat in an answer request.
IDENTITY = [NAME, "Lantern", "example_lantern", MMSI, CALL]
NEVER = ["12.34", "45.67", "FERRY ONE", "HERON DUSK", "71.3", "143.9", "0.62", "3.47", "06:41", "18:12",
         TOWN, PORT_NAME, "America/Toronto", "999000990", "REG-EX-4471", "below_horizon", "cloudy"]
# Ordinary boat data that must still arrive.
KEPT = ["12.4", "63", "812", "9.7", "13.7795", "Change the impeller", "Torque the drain plug to 25 Nm", "12.6"]
ANSWER = {"output_text": "ok", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}],
          "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
          "candidates": [{"content": {"parts": [{"text": "ok"}]}}], "output": {"message": {"content": [{"text": "ok"}]}},
          "message": {"content": "ok"}}
HOSTED = {
    "openai": {}, "anthropic": {}, "vercel": {}, "openrouter": {}, "xai": {}, "openai_compatible": {"BOAT_CHAT_MODEL": "example-model"}, "google": {},
    "bedrock": {}, "codex_cli": {}, "claude_cli": {},
    "ollama remote": {"OLLAMA_HOST": "http://ollama.example.test:11434", "BOAT_CHAT_MODEL": "example-model"},
    "ollama cloud tag": {"OLLAMA_HOST": "http://127.0.0.1:11434", "BOAT_CHAT_MODEL": "example:120b-cloud"},
}


def context(**extra):
    built = {
        "question_type": {"concepts": [], "current_request": True}, "query_plan": {"signals": ["battery"]},
        "now_utc": NOW, "profile": app.profile_runtime.current()["profile"], "boat_facts": json.loads(json.dumps(FACTS)),
        "current_telemetry": {
            "values": {"environment.depth.belowTransducer": 4.2, "electrical.batteries.house.voltage": 12.6},
            "units": {"environment.depth.belowTransducer": "m", "electrical.batteries.house.voltage": "V"},
            "freshness": {"environment.depth.belowTransducer": "fresh", "electrical.batteries.house.voltage": "fresh"},
            "ais": json.loads(json.dumps(AIS)), "note": FREE, "extra": {"station": int(MMSI), "reference": LAT},
            "rows": [{"measurement": "sun_elevation", "value": "06:41:17"}, {"label": "Nearest place", "value": TOWN},
                     {"name": "AIS closest", "state": "0.62 nm"}]},
        "ha_states": {row["entity_id"]: dict(row) for row in HA},
        "local_docs": [{"path": "manual.md", "title": "Engine", "excerpt": "Torque the drain plug to 25 Nm.\n" + FREE}],
        "conversation": [{"role": "user", "content": "how is the engine?"}, {"role": "assistant", "content": FREE}],
        "computed_answer": "Due now: Change the impeller.\n" + FREE,
    }
    built.update(extra)
    return built


class Base(registration.Registered):
    provider_env = {"OPENAI_API_KEY": "example-key", "ANTHROPIC_API_KEY": "example-key", "XAI_API_KEY": "example-key",
                    "OPENROUTER_API_KEY": "example-key", "AI_GATEWAY_API_KEY": "example-key",
                    "BOAT_CHAT_BASE_URL": "https://model.example.test/v1", "BOAT_CHAT_API_KEY": "example-key",
                    "GOOGLE_API_KEY": "example-key", "AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "EXAMPLEKEY",
                    "AWS_SECRET_ACCESS_KEY": "example-secret", "BOAT_CHAT_SHARE_IDENTITY": "false",
                    "BOAT_CHAT_WEB_SEARCH": "false", "BOAT_CHAT_AGENT_TOOLS": "off",
                    "BOAT_CHAT_CONTEXT_CHARS": "40000"}

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, self.provider_env)
        environment.start()
        self.addCleanup(environment.stop)
        for key in ("BOAT_CHAT_MODEL", "BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER", "BOAT_CHAT_FALLBACK_MODEL",
                    "BOAT_CHAT_DAILY_TOKEN_BUDGET", "BOAT_CHAT_AGENT_DESTINATION", "OLLAMA_HOST"):
            os.environ.pop(key, None)
        self.sent = []

        def post(url, payload, **options):
            self.sent.append(json.dumps(payload, ensure_ascii=False) + " " + url)
            return json.loads(json.dumps(ANSWER))

        def urlopen(request, **options):  # Bedrock signs and opens its own request
            self.sent.append(request.data.decode() + " " + request.full_url)
            return contextlib.closing(io.BytesIO(json.dumps(ANSWER).encode()))

        def run(command, **options):
            self.sent.append(" ".join(command) + " " + str(options.get("input") or ""))
            if "--output-last-message" in command:
                Path(command[command.index("--output-last-message") + 1]).write_text("ok")
            return mock.Mock(returncode=0, stdout=json.dumps({"result": "ok", "is_error": False}), stderr="")

        for patcher in (mock.patch.object(app, "http_post_json", side_effect=post),
                        mock.patch.object(app.urllib.request, "urlopen", side_effect=urlopen),
                        mock.patch.object(app.subprocess, "run", side_effect=run)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.boat()

    def boat(self, **overrides):
        values = {
            "BOAT_NAME": NAME,
            "load_boat_facts": lambda: json.loads(json.dumps(FACTS)),
            "get_signalk_self": lambda: json.loads(json.dumps(SIGNALK)),
            "get_ha_all_states": lambda: json.loads(json.dumps(STATES)),
            "load_auth_headers": lambda name: {"Authorization": "Bearer example"},
            "current_ais_context": lambda limit=20: json.loads(json.dumps(AIS)),
        }
        values.update(overrides)
        for name, value in values.items():
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, provider, ctx=None, message="how is the boat?", env=None):
        self.sent.clear()
        ctx = context() if ctx is None else ctx
        docs = ctx.get("local_docs") or []  # what the hosted document search is taken to have found
        with mock.patch.dict(os.environ, {**HOSTED.get(provider, {}), **(env or {})}), \
                mock.patch.object(app, "search_hosted_docs", lambda query, limit, seed, share: list(docs)):
            name = provider.split(" ")[0]
            os.environ["BOAT_CHAT_PROVIDER"] = name
            if name == "bedrock":
                os.environ["BOAT_CHAT_MODEL"] = "example.model"
            self.answer = app.call_provider(name, message, ctx)
        self.assertEqual(1, len(self.sent), self.answer)
        return self.sent[0]

    def assert_private(self, text, leaks=IDENTITY + NEVER):
        folded = text.casefold()
        self.assertEqual([], [leak for leak in leaks if leak.casefold() in folded])


class HostedAnswerTests(Base):
    def test_every_hosted_provider_gets_the_filtered_request_and_keeps_ordinary_readings(self):
        question = f"is {NAME} near FERRY ONE at {LAT}, {LON}?"
        for provider in HOSTED:
            with self.subTest(provider):
                text = self.ask(provider, message=question)
                self.assert_private(text)
                for value in KEPT:
                    self.assertIn(value, text)

    def test_torque_figures_are_not_taken_for_distances(self):
        lines = ["Apply 25 Nm to the drain plug.", "Main bearing 2: torque to 68 Nm.",
                 f"On {NAME} torque the flange to 41 Nm.", "Idle speed bearing 3 wears at 12 Nm.",
                 "Replace bearing 6205 and torque bearing 150 Nm."]
        ctx = context(local_docs=[{"path": "manual.md", "title": "Engine", "excerpt": "\n".join(lines)}])
        text = self.ask("openai", ctx)
        for value in ("25 Nm", "68 Nm", "41 Nm", "12 Nm", "Main bearing 2", "bearing 3",
                      "bearing 6205", "150 Nm"):
            self.assertIn(value, text)
        for phrase in ("FERRY ONE is 0.62 nm away bearing 71.3.", "A tug 0.62 Nm away.", "Buoy 3.47 NM to the north, bearing 143°."):
            text = self.ask("openai", context(local_docs=[{"path": "manual.md", "excerpt": phrase}]))
            self.assert_private(text, ["0.62", "3.47", "71.3", "143"])

    def test_the_callers_context_is_left_whole(self):
        ctx = context()
        self.ask("openai", ctx)
        for key, value in context().items():
            self.assertEqual(value, ctx[key], key)

    def test_sharing_identity_covers_only_the_boats_own_name_mmsi_and_call_sign(self):
        text = self.ask("vercel", env={"BOAT_CHAT_SHARE_IDENTITY": "true"})
        self.assert_private(text, NEVER)
        self.assertIn(NAME, text)

    def test_openai_web_search_overrides_sharing(self):
        env = {"BOAT_CHAT_SHARE_IDENTITY": "true", "BOAT_CHAT_WEB_SEARCH": "true"}
        text = self.ask("openai", env=env)
        self.assertIn("web_search", text)
        self.assert_private(text)

    def test_lookups_paused_and_unagreed_backup(self):
        env = {"BOAT_CHAT_AGENT_TOOLS": "read", "BOAT_CHAT_AGENT_DESTINATION": "anthropic https://api.anthropic.com/v1"}
        ctx = context()
        self.assert_private(self.ask("openrouter", ctx, env=env))
        self.assertIn("_lookups_paused", ctx)
        os.environ["BOAT_CHAT_FALLBACK_PROVIDER"] = "xai"
        with mock.patch.dict(os.environ, env):
            self.sent.clear()
            app.call_provider("xai", "how is the boat?", context(), fallback=True, raise_on_error=True)
        self.assert_private(self.sent[0])

    def test_the_bridge_question_is_filtered_and_its_rules_stay(self):
        ctx = {"_bridge": True, "readings": [{"reading": "Battery 1 voltage 12.4 V, time not reported"}], "now_utc": NOW}
        text = self.ask("openai_compatible", ctx, message=f"is {NAME} near FERRY ONE at {TOWN}?")
        self.assert_private(text)
        self.assertIn("Battery 1 voltage 12.4 V", text)
        self.assertIn(app.BRIDGE_RULE.split(".")[0], text)

    def test_sources_show_the_vessels_here_and_only_what_was_sent(self):
        ctx = context(question_type={"concepts": ["ais", "battery"], "current_request": True},
                      computed_answer="FERRY ONE is 0.62 nm away.", query_plan={"signals": ["battery", "position"]})
        ctx["ha_states"]["sensor.sun_next_rising"]["friendly_name"] = "Sun position"
        self.assert_private(self.ask("openai", ctx, message="who is near me?"))
        experience = app.answer_experience(ctx)
        shown = json.dumps(experience)
        self.assertIn("FERRY ONE \\u00b7 0.62 NM \\u00b7 not sent to the AI service", shown)
        self.assertIn("2 vessels, 0 out of date", shown)
        self.assertIn("12.6", shown)
        self.assertNotIn("Sun position", shown)
        self.assertNotIn("06:41", shown)

    def test_without_home_assistant_little_is_sent_and_the_owner_is_told(self):
        def down():
            raise OSError("down")

        self.boat(get_ha_all_states=down)
        ctx = context()
        text = self.ask("openai", ctx, message=f"battery on {NAME}?")
        self.assert_private(text)
        self.assertIn("battery on", text)
        for value in ("12.4", "Change the impeller", "Torque"):
            self.assertNotIn(value, text)
        experience = app.answer_experience(ctx)
        self.assertIn({"label": "Boat data not sent", "detail": app.NOT_CHECKED_NOTE}, experience["evidence"])
        self.assertFalse([row for row in experience["evidence"] if row.get("reading")])

    def test_a_failed_attempt_leaves_no_hosted_sources_behind(self):
        ctx = context()
        with mock.patch.object(app, "http_post_json", side_effect=OSError("down")):
            with self.assertRaises(app.ModelCallError):
                app.call_provider("openai", "how is the boat?", ctx, raise_on_error=True)
        self.assertNotIn("_sent_context", ctx)

    def test_the_budget_estimate_counts_what_was_sent_with_one_privacy_read(self):
        reads = []
        self.boat(get_signalk_self=lambda: reads.append(1) or json.loads(json.dumps(SIGNALK)))
        counted = []
        with mock.patch.object(chat_budget, "estimate_tokens", side_effect=lambda *parts: counted.extend(parts) or 1), \
                mock.patch.object(chat_budget, "record"):
            self.ask("openai", env={"BOAT_CHAT_DAILY_TOKEN_BUDGET": "100000"})
        self.assert_private("\n".join(counted))
        self.assertEqual(1, len(reads))


class OnBoardTests(Base):
    def test_on_board_models_still_receive_everything_byte_for_byte(self):
        for env in ({"OLLAMA_HOST": "http://127.0.0.1:11434", "BOAT_CHAT_MODEL": "example-model"},):
            text = self.ask("ollama", env=env)
            for value in IDENTITY[:2] + [MMSI, CALL, "FERRY ONE", "12.345678", TOWN, "America/Toronto", "06:41:17"]:
                self.assertIn(value, text)
            with mock.patch.dict(os.environ, env):
                expected = app.build_prompt("how is the boat?", context(), max_chars=app.context_char_budget(context()))
            self.assertIn(json.dumps(expected, ensure_ascii=False), text)


if __name__ == "__main__":
    unittest.main()
