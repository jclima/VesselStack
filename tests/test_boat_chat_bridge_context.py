"""End-to-end proof that Boat Chat bridge prompts and replies keep boat context private."""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app


NOW = dt.datetime(2026, 12, 15, 18, 22, tzinfo=dt.timezone.utc)
POSITION = (12.345678, -34.56789)
POISON = "STORED-HISTORY-POISON-7f3b"


def rich_fictional_context(history=None):
    """A deliberately over-complete, fictional boat snapshot for the privacy proof."""
    return {
        "now_utc": NOW.isoformat().replace("+00:00", "Z"),
        "profile": {"name": "Fictional Cutter", "owner": "FICTIONAL OWNER", "profile_secret": "PROFILE-SECRET"},
        "boat_facts": {"vessel": {"name": "S.V. Fictional", "mmsi": "999000111", "callsign": "WDX1234",
                                  "registration": "EX-REG-012", "home_port": "Example Cove"}},
        "conversation": history or [],
        "interpreted_question": "Follow-up for Exampleton",
        "prior_query_plan": {"window": {"start_local": "Exampleton"}},
        "computed_answer": "You are lying about 12 ft off the fuel pontoon in Example Cove, roughly 12.3 north, 34.6 west.",
        "current_telemetry": {
            "values": {
                "navigation.position": {"latitude": POSITION[0], "longitude": POSITION[1]},
                "navigation.position.latitude": POSITION[0],
                "navigation.position.longitude": POSITION[1],
                "navigation.courseOverGroundTrue": 183.4,
                "electrical.batteries.1.voltage": 12.8,
            },
            "units": {"electrical.batteries.1.voltage": "V", "navigation.courseOverGroundTrue": "deg"},
            "timestamps": {"electrical.batteries.1.voltage": NOW.isoformat()},
            "active_notifications": {"notifications.dock": {"message": "Example Cove"}},
            "alarm_summary": "Exampleton",
            "waypoint": {"name": "FICTIONAL WAYPOINT", "distance_nm": 42.7, "eta": "2026-12-16T04:00:00Z"},
            "route": {"name": "FICTIONAL ROUTE", "distance_nm": 88.2, "eta": "2026-12-16T08:30:00Z"},
            "anchor_watch": {"status": "secure", "drift_m": 3.1},
            "ais": {"targets": [{"name": "FICTIONAL AIS TARGET", "mmsi": "999000222", "distance_nm": 1.4}]},  # public-tree: allow fictional fixture
        },
        "ha_states": {
            "device_tracker.fictional_boat": {"state": "home", "attributes": {"friendly_name": "FICTIONAL TRACKER", "latitude": POSITION[0], "longitude": POSITION[1]}},
            "zone.exampleton": {"state": "Example Cove"},
            "sensor.boat_watch_summary": {"state": "anchor: DRAGGING, drift 250 ft at Example Cove"},
            "sensor.battery_voltage": {"state": "12.9", "attributes": {
                "friendly_name": "Exampleton Yacht Club", "unit_of_measurement": "V"}, "last_updated": NOW.isoformat()},
            "sensor.fictional_timezone": {"state": "Exampleton Standard Time", "attributes": {"friendly_name": "Boat time zone"}},
        },
        "ha_telemetry": {"matched": [{"entity_id": "sensor.fictional_secret", "friendly_name": "FICTIONAL HA SECRET", "state": "HA-SECRET"}]},
        "alarm_summary": {"status": "clear", "secret": "ALARM-SECRET"},
        "weather": {"forecast": "FICTIONAL WEATHER", "tide": "FICTIONAL TIDE"},
        "local_docs": [{"path": "FICTIONAL-DOC.md", "line": 7, "title": "FICTIONAL DOC", "excerpt": "DOC-SECRET"}],
        "notes": ["NOTE-SECRET"],
        "local_timezone": "Exampleton Standard Time",
        "history": [{"measurement": "FICTIONAL HISTORY", "value": "HISTORY-SECRET"}],
        "plan": {"watch": "WATCH-SECRET", "device": "device_tracker.fictional_boat"},
        "outing_brief": {"destination": "Exampleton", "tide": "Example Cove"},
        "ha_event_history": {"entities": {"binary_sensor.shore_power_connected": {
            "friendly_name": "Exampleton pedestal", "current_state": "Example Cove", "transitions": []}}},
    }

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_fixtures  # noqa: E402


class BoatChatBridgeContextProof(unittest.TestCase):
    questions = (
        "Which country are we in?", "How long to get home?", "What time zone is the boat in?",
        "¿En qué ciudad está el barco?", "In welchem Hafen liegt das Boot?", "Where is the boat?",
        "How is the house battery doing and should I worry?", "What is the battery voltage?",
        "Are we on shore power?", "Is the anchor watch secure?", "Are we drifting?", "What is the weather?",
        "What is the tide doing?", "Which waypoint is next?", "How far is the route?", "What is our ETA?",
        "Which AIS vessel is closest?", "Show the watch plan.", "What happened yesterday?", "Give me a boat briefing.",
    )

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        owner_fixtures.isolate(self, temp.name)
        settings = {
            "BOAT_CHAT_STATE_DIR": temp.name, "BOAT_CHAT_ALLOW_OPEN": "false",
            "BOAT_CHAT_ACCESS_TOKEN": "fictional-token", "BOAT_CHAT_DAILY_TOKEN_BUDGET": "0",
            "OLLAMA_HOST": "http://127.0.0.1:11434", "OPENAI_API_KEY": "fictional-key",
            "BOAT_CHAT_SHARE_IDENTITY": "true", "BOAT_CHAT_WEB_SEARCH": "true",
        }
        for patch in (mock.patch.dict(os.environ, settings),
                      mock.patch.object(app, "ENV_CONFIG", Path(temp.name) / "missing.env"),
                      mock.patch.object(app, "LOCAL_TZ", dt.timezone(dt.timedelta(hours=3), "Exampleton")),
                      mock.patch.object(app.telemetry_cache, "status_history", return_value={"sample": True}),
                      mock.patch.object(app, "configured_fallback_provider", return_value="")):
            patch.start()
            self.addCleanup(patch.stop)
        # Run the actual access, session and response code without binding a socket.
        self.handler = object.__new__(app.BoatChatHandler)
        self.handler.path = "/api/chat"
        self.handler.headers = {"X-Boat-Chat-Token": "fictional-token", app.BRIDGE_HEADER: "telegram"}
        self.handler.client_address = ("127.0.0.1", 0)
        self.handler.rate_limit_allowed = mock.Mock(return_value=True)
        self.handler.log_message = mock.Mock()
        self.handler.send_json = mock.Mock()

    def request(self, message, history=None, status=200):
        self.handler.read_json_body = mock.Mock(return_value={
            "message": message, "history": history, "session_id": "telegram:fictional",
        })
        self.handler.send_json.reset_mock()
        self.handler.do_POST()
        code, body = self.handler.send_json.call_args.args
        self.assertEqual(status, code, self.handler.log_message.call_args)
        return body

    def assert_private(self, value):
        text = json.dumps(value, default=str, ensure_ascii=False)
        self.assertNotRegex(text, r"(?i)exampleton|example cove|999000(?:111|222)|WDX1234|EX-REG-012|"
                                  r"sensor\.|device_tracker\.|zone\.|friendly_name|fictional|secret|poison|"
                                  r"12[.,]3(?:4|5|\b)|34[.,](?:5|6)|12°|034°|250 ft|183\.4|42\.7|88\.2|"
                                  r"navigation\.|anchor_watch|fuel pontoon|04:00:00Z|08:30:00Z")

    def test_bridge_context_is_private_for_ollama_and_hosted_openai(self):
        captured = []
        stored = [{"role": "user", "content": POISON},
                  {"role": "assistant", "content": "Example Cove 12° 20′ N 034° 34′ W"}]
        caller = [{"role": "user", "content": "CALLER-HISTORY-POISON"},
                  {"role": "assistant", "content": "Exampleton 12.3457N034.5679W"}]

        def echo(url, payload, **kwargs):
            captured.append(payload)
            local = "messages" in payload
            messages = payload["messages" if local else "input"]
            text = "\n".join(item["content"] for item in messages)
            return {"message": {"content": text}} if local else {"output_text": text}

        def collect(message, history=None, prior_query_plan=None, **kwargs):
            context = rich_fictional_context(history)
            context["question_type"] = app.classify_question(message)
            context["query_plan"] = context["question_type"]["query_plan"]
            return context

        with mock.patch.object(app, "_collect_context", side_effect=collect), \
             mock.patch.object(app, "http_post_json", side_effect=echo), \
             mock.patch.object(app.session_store, "get_session", return_value={"turns": stored, "query_plan": {"stored": POISON}}), \
             mock.patch.object(app.session_store, "append_exchange"), \
             mock.patch.object(app.session_store, "record_request"):
            self.assertEqual(20, len(set(self.questions)))
            for provider in ("ollama", "openai"):
                with mock.patch.object(app, "configured_provider", return_value=provider):
                    for index, question in enumerate(self.questions):
                        with self.subTest(provider=provider, question=question):
                            captured.clear()
                            reply = self.request(question, caller if index % 2 else [])
                            self.assertEqual("telegram", reply["bridge"])
                            self.assert_private(reply)
                            if app.question_needs_position(question, {}) or "briefing" in question:
                                self.assertEqual([], captured)
                                if "briefing" not in question:
                                    self.assertEqual("Boat location is available in Boat Chat on the boat.", reply["answer"])
                                continue
                            self.assertEqual(1, len(captured))
                            self.assert_private(captured)
                            prompt = captured[0]
                            self.assertNotIn("tools", prompt)
                            self.assertIn("messages" if provider == "ollama" else "input", prompt)
                            self.assertIn("That is available in Boat Chat on the boat.", reply["answer"])
                            if "battery" in question:
                                for expected in ("Battery 1 voltage: 12.8 V", "12.9 V", "18:22 UTC",
                                                 '"watch_ok":false', '"active_notification_count":1'):
                                    self.assertIn(expected, reply["answer"])
            captured.clear()
            del self.handler.headers[app.BRIDGE_HEADER]
            with mock.patch.object(app, "configured_provider", return_value="ollama"):
                web = self.request("How is the house battery doing and should I worry?")
            self.assertNotIn("bridge", web)
            self.assertEqual(1, len(captured))
            for coordinate in POSITION:
                self.assertIn(str(coordinate), web["answer"])
                self.assertIn(str(coordinate), json.dumps(captured[0]))

    def test_proxy_and_lan_use_bridge_without_obtaining_private_session_access(self):
        with mock.patch.object(app, "collect_context", return_value={}), \
             mock.patch.object(app, "generate_answer") as generate:
            for address, forwarded in (("192.0.2.1", {}), ("127.0.0.1", {"X-Forwarded-For": "203.0.113.5"})):
                self.handler.client_address = (address, 0)
                self.handler.headers.update(forwarded)
                self.assertEqual("", self.handler.scoped_session_id("telegram:fictional"))
                reply = self.request("Where is the boat?")
                self.assertEqual("telegram", reply["bridge"])
                self.assertEqual(app.BRIDGE_LOCATION, reply["answer"])
                self.assertNotIn("context", reply)
            self.handler.headers["X-Boat-Chat-Token"] = "wrong"
            self.request("Where is the boat?", status=401)
            generate.assert_not_called()

    def test_only_relayed_answer_is_saved(self):
        local = rich_fictional_context()
        local["query_plan"] = {"signals": ["battery"]}
        with mock.patch.object(app, "collect_context", return_value=local), \
             mock.patch.object(app, "call_model", return_value="Power is 120 W. 12.3457N034.5679W"):
            reply = self.request("How is the battery?")
        self.assertEqual("Power is 120 W. [location withheld]", reply["answer"])
        saved = app.session_store.get_session("telegram:fictional")
        self.assertEqual({}, saved["query_plan"])
        self.assertEqual([{"role": "user", "content": "How is the battery?"},
                          {"role": "assistant", "content": reply["answer"]}], saved["turns"])

    def test_bridge_does_not_select_baseline_position_or_match_it_back_in(self):
        data = {"navigation": {"position": {"value": {"latitude": POSITION[0], "longitude": POSITION[1]}},
                               "courseOverGroundTrue": {"value": 1.2}}}
        coords = set()
        with mock.patch.object(app, "get_signalk_self", return_value=data):
            bridge = app.current_telemetry_snapshot("GPS position and course", bridge_coordinates=coords)
            web = app.current_telemetry_snapshot("Battery?")
        self.assertEqual({}, bridge["values"])
        self.assertEqual(set(map(str, POSITION)), coords)
        self.assertIn("navigation.position", web["values"])

    def test_deterministic_identity_freshness_and_events(self):
        local = rich_fictional_context()
        with mock.patch.object(app, "generate_answer") as generate:
            def answer(message):
                return app.bridge_experience(message, local, None, NOW)["answer"]
            self.assertEqual("The boat is S.V. Fictional. Other details are in Boat Chat on the boat.",
                             answer("What boat is this?"))
            local["question_type"] = {"concepts": ["freshness"]}
            local["ha_telemetry"]["unavailable"] = [
                {"entity_id": "sensor.battery_voltage", "friendly_name": "Exampleton gate sensor",
                 "state": "unavailable", "last_updated": NOW.isoformat()},
                {"entity_id": "sensor.exampleton_gate", "friendly_name": "Exampleton Quay", "state": "unknown"},
            ]
            freshness = answer("Which sensors are unavailable?")
            self.assertIn("Battery 1 voltage: unavailable, since 2026-12-15 18:22 UTC", freshness)
            self.assert_private(freshness)
            local["question_type"] = {}
            local["query_plan"] = {"operation": "transition", "signals": ["shore_power"]}
            event = local["ha_event_history"]["entities"]["binary_sensor.shore_power_connected"]
            event["transitions"] = [{"time_utc": NOW.isoformat(), "state": "on", "time_local": "Exampleton"}]
            transition = answer("When did shore power change?")
            self.assertIn("Shore power", transition)
            self.assertIn("18:22 UTC", transition)
            self.assert_private(transition)
            event["transitions"][0]["state"] = "Exampleton"
            self.assertEqual(app.BRIDGE_ON_BOARD, answer("When did shore power change?"))
            generate.assert_not_called()

    def test_reviewer_example_and_identity_are_withheld_before_storage(self):
        raw = rich_fictional_context()
        question = "How is the house battery doing and should I worry?"
        with mock.patch.object(app, "collect_context", return_value=raw), \
             mock.patch.object(app, "call_model", side_effect=[
                 raw["computed_answer"], "WDX1234 999000111 EX-REG-012 Example Cove",
             ]):
            self.assertEqual(app.BRIDGE_LOCATION, self.request(question)["answer"])
            self.assert_private(self.request(question))
        saved = app.session_store.get_session("telegram:fictional")
        self.assert_private(saved["turns"])
        self.assertEqual(app.BRIDGE_LOCATION, saved["turns"][1]["content"])
