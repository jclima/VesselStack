"""Fictional Boat Chat readings. No boat, model, or listening socket is needed."""
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import app
import telegram_bot


class AnswerTests(unittest.TestCase):
    def setUp(self):
        zone = mock.patch.object(app, "LOCAL_TZ", dt.timezone.utc)
        zone.start()
        self.addCleanup(zone.stop)

    def test_readings_keep_zero_and_missing_time_without_counting_metadata(self):
        context = {
            "current_telemetry": {
                "values": {"propulsion.main.revolutions": 0, "house.voltage": 12},
                "timestamps": {"house.voltage": "2026-12-12T14:02:00Z"},
                "units": {"house.voltage": "V", "propulsion.main.revolutions": "RPM"},
            },
            "ha_telemetry": {"matched": [{"friendly_name": "Pump", "state": "off"}]},
            "query_plan": {"signals": ["battery", "voltage", "rpm", "pump"], "filters": {"underway": True}},
        }
        evidence = app.answer_experience(context)["evidence"]
        readings = [row["reading"] for row in evidence if "reading" in row]
        self.assertEqual(3, len(readings))
        self.assertIn("Pump: off, time not reported", readings)
        self.assertIn("Main engine speed: 0 RPM, time not reported", readings)
        self.assertIn("House voltage: 12 V, Dec 12, 14:02", readings)
        self.assertNotIn("T14:02", str(readings))

    def test_web_sources_use_equipment_and_boat_local_day(self):
        base = "electrical.batteries.aux"
        charge, volts = base + ".capacity.stateOfCharge", base + ".voltage"
        zone = app.ZoneInfo("America/Los_Angeles")
        now = dt.datetime.now(zone).replace(hour=8, minute=45, second=23, microsecond=0)
        earlier = (now - dt.timedelta(days=1)).replace(hour=21, minute=10)
        iso = now.astimezone(dt.timezone.utc).isoformat()
        context = {
            "profile": {"battery_banks": [{"path": base, "label": "House"}]},
            "query_plan": {"signals": ["battery"]},
            "current_telemetry": {"values": {charge: 82.0, volts: 12.80},
                "units": {charge: "%", volts: "V"},
                "timestamps": {charge: iso, volts: earlier.astimezone(dt.timezone.utc).isoformat()}},
        }
        with mock.patch.object(app, "LOCAL_TZ", zone):
            result = app.answer_experience(context)
        self.assertEqual(zone.key, result["time_zone"])
        first, second = result["evidence"]
        self.assertEqual("House battery charge", first["label"])
        self.assertEqual("82 % · Signal K · today 08:45", first["detail"])
        self.assertEqual(f"{charge} · {iso}", first["title"])
        self.assertEqual("House battery voltage", second["label"])
        self.assertEqual(f"12.8 V · Signal K · {earlier:%b} {earlier.day}, 21:10", second["detail"])

    def test_web_reading_names_keep_kind_and_history(self):
        profile = {"engines": [{"path": "propulsion.0", "label": "Port engine"}],
                   "fuel_tanks": [{"path": "tanks.fuel.0", "label": "Reserve"}]}
        for path, name in (("propulsion.0.oilPressure", "Port engine oil pressure"),
                           ("tanks.fuel.0.currentLevel", "Reserve fuel tank level"),
                           ("environment.water.temperature", "Water temperature"),
                           ("custom.somePath", "Custom some Path")):
            self.assertEqual(name, app._web_reading_label(path, profile))
        context = {"profile": profile, "query_plan": {"signals": ["rpm"]},
                   "influx_history": {"buckets": {"sample": {"numeric_summary": {
                       "propulsion.0.revolutions": {"min": 0}}}}},
                   "current_telemetry": {"values": {"propulsion.0.revolutions": 1000},
                       "freshness": {"propulsion.0.revolutions": "stale"}}}
        self.assertEqual(["Port engine speed minimum", "Last known reading: Port engine speed"],
                         [row["label"] for row in app.answer_experience(context)["evidence"]])

    def test_empty_signal_plan_does_not_emit_readings(self):
        context = {"current_telemetry": {"values": {"house.voltage": 12}}, "ha_telemetry": {"matched": [{"friendly_name": "Pump", "state": "on"}]}}
        self.assertEqual([], [row for row in app.answer_experience(context)["evidence"] if "reading" in row])

    def test_position_bridge_withholds_mixed_readings_on_success_and_failure(self):
        context = {
            "query_plan": {"signals": ["battery", "position"]},
            "current_telemetry": {"values": {
                "electrical.batteries.house.voltage": 0,
                "navigation.headingTrue": 180,
                "navigation.dock.watch": 1,
            }},
        }
        for answer in ("Location is available on the boat.", app.ModelUnavailable("The model is unavailable.")):
            reply = app.bridge_experience("Where is the boat?", context, answer, dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc))
            self.assertEqual([], reply["readings"])
            rendered = telegram_bot.format_boat_response(reply, failed=isinstance(answer, app.ModelUnavailable))
            self.assertTrue(rendered.endswith("Some readings are shown only in Boat Chat on the boat."), rendered)
        on_boat = app.answer_experience(context)["evidence"]
        shown = " ".join(row.get("reading", "") for row in on_boat)
        self.assertIn("0", shown)
        self.assertIn("heading", shown.lower())
        self.assertIn("watch", shown.lower())

    def test_non_position_bridge_allows_only_safe_voltage_and_rejects_unsafe_alias_rows(self):
        context = {
            "query_plan": {"signals": ["position", "speed", "battery", "ais"]},
            "current_telemetry": {"values": {
                "electrical.batteries.house.voltage": 12.4,
                "navigation.speedOverGround": 4,
                "navigation.distanceToDock": 0.2,
                "navigation.watch": 1,
                "navigation.courseGreatCircle.nextPoint.distance": 240,
                "navigation.anchor.maxRadius": 25,
                "navigation.bearingToWaypointTrue": 90,
                "ais.targets.distance": 2,
                "propulsion.main.fuelRate": 3,
                "electrical.batteries.house.watch": 7,
            }, "units": {"electrical.batteries.house.voltage": "V"}},
            "ha_states": {
                "sensor.battery_summary": {"state": "Dock: clear, dock 152 ft"},
                "sensor.battery_alias": {"state": "152", "attributes": {"friendly_name": "GPS position"}},
                "sensor.battery_geofence": {"state": "away", "attributes": {"friendly_name": "Battery"}},
                "sensor.distance_from_marina": {"state": "152", "attributes": {"friendly_name": "Battery"}},
                "sensor.boat_watch_summary": {"state": "Dock: clear, dock 152 ft"},
                "sensor.battery_waypoint_bearing": {"state": "90", "attributes": {"friendly_name": "Battery"}},
            },
            "ha_telemetry": {"matched": [
                {"entity_id": "sensor.dock_anchor_watch", "friendly_name": "Dock watch", "state": "on"},
                {"entity_id": "sensor.battery_house_voltage", "friendly_name": "House battery voltage", "state": "12.4", "unit": "V"},
            ]},
        }
        reply = app.bridge_experience("How is the battery?", context, "Battery is available.", dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc))
        self.assertEqual(2, len(reply["readings"]), reply["readings"])
        self.assertTrue(all("voltage" in row.lower() for row in reply["readings"]), reply["readings"])
        self.assertFalse(any(term in " ".join(reply["readings"]).lower() for term in ("distance", "watch", "anchor", "speed", "ais", "fuel")))

    def test_minimized_context_drops_position_named_dicts_and_keeps_adjacent_rows(self):
        for word in ("GPS", "Location", "Position"):
            with self.subTest(word=word):
                context = {
                    "query_plan": {"signals": ["battery"]},
                    "ha_event_history": {"entities": {
                        "sensor.sample": {"friendly_name": f"Battery {word}", "transitions": [{"state": "private"}]},
                        "sensor.battery": {"friendly_name": "Battery", "transitions": [{"state": "on"}]},
                    }},
                    "influx_history": {"buckets": {"history": {"units": {"sensor.battery_voltage": "V"}, "numeric_summary": {
                        "sensor.first": {"friendly_name": word, "latest": 7},
                        "sensor.battery_voltage": {"latest": 12.4},
                    }}}},
                }
                minimized = app.minimized_context("Battery?", context)
                self.assertIsNone(minimized["ha_event_history"]["entities"]["sensor.sample"])
                self.assertIsNone(minimized["influx_history"]["buckets"]["history"]["numeric_summary"]["sensor.first"])
                result = app.answer_experience(minimized)
                self.assertEqual([12.4], [metric["latest"] for metric in result["metrics"]])
                reply = app.bridge_experience("Battery?", context, "Check", dt.datetime.now(dt.timezone.utc))
                self.assertEqual(1, len(reply["readings"]))
                self.assertIn("voltage: 12.4 V", reply["readings"][0])
                self.assertTrue(reply["readings_withheld"])
                self.assertNotIn("private", str(reply))

    def test_planner_battery_plan_excludes_unrelated_current_rows(self):
        plan = app.query_planner.build_query_plan("What is the battery voltage?")
        context = {"query_plan": plan, "ha_states": {
            "sensor.battery_voltage": {"state": "12.3"},
            "sensor.cabin_temperature": {"state": "19"},
            "sensor.boat_health_summary": {"state": "Check battery"},
            "sensor.shore_power": {"state": "off"},
        }, "current_telemetry": {"values": {
            "electrical.batteries.house.voltage": 12.4,
            "propulsion.main.revolutions": 1500,
            "engine.coolant.temperature": 82,
        }, "units": {"electrical.batteries.house.voltage": "V"}}}
        rows = [row["reading"] for row in app.answer_experience(context)["evidence"] if "reading" in row]
        self.assertEqual(2, len(rows))
        self.assertTrue(all("voltage" in row.lower() for row in rows))
        self.assertFalse(any(term in " ".join(rows).lower() for term in ("revolutions", "temperature")))

    def test_metric_and_history_times_are_source_times(self):
        context = {
            "query_plan": {"signals": ["battery", "speed"]},
            "battery_voltage": {"voltage": {"latest": 12.7, "min": 11.9}, "last_sample_utc": "2026-12-12T14:02:00Z"},
            "influx_history": {"buckets": {"history": {"numeric_summary": {"speed": {
                "min": 0, "avg": 3, "first_time_local": "2026-12-12 09:00 UTC",
                "last_time_local": "2026-12-12 10:00 UTC",
            }}}}},
        }
        result = app.answer_experience(context)
        self.assertEqual("2026-12-12 14:02 UTC", result["metrics"][0]["time"])
        self.assertEqual("2026-12-12 09:00 UTC to 2026-12-12 10:00 UTC", result["metrics"][1]["time"])
        self.assertIn("time not reported", result["evidence"][1]["reading"])

    def test_bridge_only_returns_redacted_lines_and_time(self):
        # Fictional sentinel values exercise both structured and free-text removal.
        values = {"navigation.position.latitude": 12.345, "navigation.position.longitude": -34.567,
                  "note": "Sample 12.345, -34.567", "house.voltage.sample0": "12.345, -34.567",
                  **{f"electrical.batteries.{i}.voltage": i for i in range(1, 10)}}
        context = {"current_telemetry": {"values": values, "units": {k: "V" for k in values if k.endswith("voltage")}},
                   "query_plan": {"signals": ["voltage"]}, "private": "never shown"}
        self.assertEqual(8, len(app.answer_experience(context)["evidence"]))
        reply = app.bridge_experience("Summary", context, "Sample 12.345", dt.datetime.now(dt.timezone.utc))
        self.assertEqual(5, len(reply["readings"]))
        self.assertEqual({"answer", "answered_at", "readings", "readings_withheld", "experience"}, set(reply))
        self.assertIn("UTC", reply["answered_at"])
        self.assertEqual({"followups"}, set(reply["experience"]))
        self.assertNotRegex(json.dumps(reply), r"12\.345|34\.567|never shown")
        self.assertIn("[location withheld]", reply["answer"])
        self.assertTrue(all("voltage:" in row for row in reply["readings"]))
        self.assertEqual([], app.bridge_experience("Hello", {}, "Hello", dt.datetime.now(dt.timezone.utc))["readings"])

    def test_examples_follow_equipment(self):
        self.assertNotRegex(str(app.capabilities_payload()["groups"]).lower(), "fuel|shore power|engine|battery")
        for count in (0, 1, 2):
            context = {"query_plan": {"signals": ["rpm"]}, "profile": {"engines": [{}] * count}}
            self.assertEqual(count > 1, "Compare the engines" in str(app.answer_experience(context)["followups"]))
            self.assertEqual(count > 1, "Compare the engines" in str(app.capabilities_payload(context["profile"])))

    def test_model_outage_returns_readings_without_saving_a_turn(self):
        handler = mock.Mock(path="/api/chat", headers={}, client_address=("127.0.0.1", 0))
        handler.needs_host_check.return_value = False
        handler.scoped_session_id.return_value = ""
        handler.read_json_body.return_value = {"message": "Explain this"}
        handler.safe_context.return_value = {}
        path = "electrical.batteries.house.voltage"
        context = {"current_telemetry": {"values": {path: 12}, "units": {path: "V"}}, "query_plan": {"signals": ["voltage"]}}
        with mock.patch.object(app, "collect_context", return_value=context), \
             mock.patch.object(app, "configured_provider", return_value="openai"), \
             mock.patch.object(app, "configured_fallback_provider", return_value=""), \
             mock.patch.object(app, "daily_budget_exhausted", return_value=0), \
             mock.patch.object(app, "call_provider", side_effect=app.ModelCallError("private failure")), \
             mock.patch.object(app.session_store, "append_exchange") as write, \
             mock.patch.object(app.session_store, "record_request") as record:
            for bridge in (False, True):
                handler.bridge_request.return_value = bridge
                app.BoatChatHandler.do_POST(handler)
                status, reply = handler.send_json.call_args.args
                self.assertEqual(200 if bridge else 503, status)
                self.assertIn("temporarily unavailable", reply["error"])
                self.assertNotIn("private failure", str(reply))
                self.assertTrue(reply["readings"] if bridge else reply["experience"]["evidence"])
                self.assertIn("answered_at", reply)
                self.assertEqual("error", record.call_args.args[-1])
                write.assert_not_called()


@unittest.skipUnless(shutil.which("node"), "Node is unavailable")
class WebAnswerTests(unittest.TestCase):
    def test_summary_ages_provider_disclosures_and_inline_errors(self):
        source = (ROOT / "boat-chat/static/app.js").read_text()
        def block(start, stop):
            return source[source.index(start):source.index(stop, source.index(start))]
        script = "\n".join([
            'const assert = require("node:assert/strict"); const routeStatus = {hidden:true};',
            block("const providerLabels", "const secretKeys"),
            block("function readingAge", "function decorateAnswer"),
            block("function providerName", "function setBusy"),
            block("function describeHttpError", "async function fetchJson"),
            """
            Date.now = () => Date.parse("2026-12-15T22:02:00Z");
            const summary = {dataset: {answeredAt:"2026-12-15T22:02:00Z", timeZone:"America/Los_Angeles",
                count:"3", oldest:String(Date.now()/1000 - 7200)}};
            updateReadingSummary(summary);
            assert.equal(summary.textContent, "Answered 14:02. 3 readings, oldest 2 h ago.");
            summary.dataset.count = "0";
            updateReadingSummary(summary);
            assert.equal(summary.textContent, "Answered 14:02. No boat readings were used.");
            summary.dataset.answeredAt = "2026-12-15T05:10:00Z";
            updateReadingSummary(summary);
            assert.equal(summary.textContent, "Answered Dec 14, 21:10. No boat readings were used.");
            const element = () => ({dataset:{}, children:[], appendChild(child){ this.children.push(child); }});
            const document = {createElement:element, createTextNode:text => ({textContent:text})};
            const item = element();
            const row = {label:"House battery charge", reading:"House battery charge: 82 %",
                value:"82 %", source:"Signal K", title:"raw.path · 2026-12-15T22:01:59Z",
                observed_at:Date.now()/1000 - 1};
            addAnswerEvidence(item, {time_zone:"America/Los_Angeles", evidence:[row,row,row]}, "2026-12-15T22:02:00Z");
            assert.equal(item.children[0].textContent, "Answered 14:02. 3 readings, oldest under 1 min ago.");
            const li = item.children[1].children[1].children[0];
            assert.equal(li.title, row.title);
            assert.equal(li.children.map(n => n.textContent).join(""), "House battery charge: 82 % · Signal K · today 14:01");
            assert.equal(readingAge(259200), "3 days ago");
            assert.equal(readingAge(null), "time not reported");
            assert.equal(describeHttpError(503, {error:"Model unavailable."}), "Model unavailable.");
            setRoute("ollama", "", true);
            assert.equal(routeStatus.hidden, false);
            assert.equal(routeStatus.textContent, "Answers are written on the boat.");
            setRoute("local", "openai", false);
            assert.match(routeStatus.textContent, /OpenAI.*leave the boat/);
            setRoute("ollama", "", false);
            assert.match(routeStatus.textContent, /Ollama.*Readings leave the boat. Position is withheld./);
            clearRoute();
            assert.equal(routeStatus.hidden, true);
            """,
        ])
        subprocess.run(["node", "-e", script], check=True)


if __name__ == "__main__":
    unittest.main()
