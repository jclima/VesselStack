"""`vesselstackctl ha-setup`: the Python tool (plan, stage, commit, rollback, remove-files, sync-secret, status)."""
import contextlib
import datetime
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ha-setup"))
sys.path.insert(0, str(ROOT / "displays"))
import hasetup  # noqa: E402
import hasetup_render as render  # noqa: E402

TOKEN = "test-token-0123456789"
TWIN = (ROOT / "tests/fixtures/signalk-self-twin.json").read_bytes()
DOCKED = (ROOT / "tests/fixtures/signalk-self-single-docked.json").read_bytes()

# The write service's helpers have their own tests (test_agent_write_install.py).
AGENT_STUBS = 'agent_write_pause() { :; }; agent_write_resume() { :; }; agent_write_resnapshot() { :; }; agent_write_restore_ownership() { :; }; agent_write_release_check() { :; }; agent_write_restore_prepare() { :; }; agent_write_component_check() { :; }; agent_write_remove() { :; }; agent_write_revoke_note() { :; }; agent_write_warn_unconfirmed() { :; }\n'



class FakeSignalK:
    """Serves one vessels/self document; remembers the Authorization header it saw."""

    def __init__(self, body=TWIN, token=None):
        self.body, self.token, self.seen = body, token, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.seen.append(self.headers.get("Authorization"))
                if outer.token and self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self.send_response(401)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def snapshot(base: Path) -> dict:
    out = {}
    for path in sorted(base.rglob("*")):
        rel = str(path.relative_to(base))
        if path.is_symlink():
            out[rel] = ("link", os.readlink(path))
        elif path.is_dir():
            out[rel] = ("dir", stat.S_IMODE(path.stat().st_mode))
        else:
            out[rel] = ("file", stat.S_IMODE(path.stat().st_mode), path.read_bytes())
    return out


def world(base: Path) -> dict:
    """Everything the user owns (configuration, state), not the backup tree or the shell's result files."""
    return {k: v for k, v in snapshot(base).items() if not k.startswith("sys") and "result" not in k}


class Base(unittest.TestCase):
    token = ""
    body = TWIN

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "root"
        self.data = self.base / "data"
        self.backup = self.base / "sys/var/lib/vesselstack/ha-setup-backup"
        (self.root / "config").mkdir(parents=True)
        (self.data / "homeassistant").mkdir(parents=True)
        for path in (self.base, self.root, self.data, self.data / "homeassistant", self.root / "config"):
            path.chmod(0o755)
        (self.data / "homeassistant/configuration.yaml").write_text("default_config:\n")
        self.ha = self.data / "homeassistant"
        self.signalk = FakeSignalK(self.body, self.token or None)
        self.addCleanup(self.signalk.close)
        self.env = {"BOAT_UNITS": "us_customary", "BOAT_NAME": "Test Boat", "SIGNALK_URL": self.signalk.url,
                    "SIGNALK_READ_TOKEN": self.token}

    def run_tool(self, *argv, env=None, stdin=None, result=None):
        base = ["--root", str(self.root), "--data", str(self.data), "--backup", str(self.backup)]
        if result:
            base += ["--result", str(result)]
        out, err = io.StringIO(), io.StringIO()
        stdin_obj = None
        if stdin is not None:
            stdin_obj = io.TextIOWrapper(io.BytesIO(stdin.encode()))
        patches = [mock.patch.dict(os.environ, {**self.env, **(env or {})})]
        if stdin_obj is not None:
            patches.append(mock.patch.object(sys, "stdin", stdin_obj))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = hasetup.main([argv[0]] + base + list(argv[1:]))
        return code, out.getvalue(), err.getvalue()

    def stage(self, *extra, **kw):
        result = self.base / "result"
        code, out, err = self.run_tool("stage", "--yes", *extra, result=result, **kw)
        values = dict(line.split("=", 1) for line in result.read_text().splitlines()) if result.exists() else {}
        return code, out, err, values

    def apply(self, *extra, **kw):
        code, out, err, values = self.stage(*extra, **kw)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.run_tool("commit")[0], 0)
        return values

    def generated(self):
        return [render.PACKAGE_FILE, render.DASHBOARD_FILE, render.TEMPLATE_FILE]


class PlanTests(Base):
    def test_plan_writes_nothing_anywhere(self):
        before = snapshot(self.base)   # whole tree, backup directory included
        for extra in ((), ("--json",)):
            code, out, err = self.run_tool("plan", "--block-plan", "add", *extra)
            self.assertEqual(code, 0, err)
        self.assertEqual(snapshot(self.base), before)
        self.assertFalse(self.backup.exists())
        self.assertFalse((self.root / "config/ha-setup.json").exists())

    def test_plan_json_describes_the_boat_without_private_data(self):
        code, out, _ = self.run_tool("plan", "--json", "--block-plan", "add")
        info = json.loads(out)
        self.assertEqual([e["id"] for e in info["engines"]], ["port", "starboard"])
        self.assertEqual(info["units"], "us_customary")
        self.assertEqual(info["configuration_yaml"], "add")
        self.assertEqual({f["action"] for f in info["files"]}, {"create"})
        self.assertNotIn("10.5", out)

    def write_core_config(self, text):
        d = self.ha / ".storage"
        d.mkdir(mode=0o700, exist_ok=True)
        (d / "core.config").write_text(text)

    def test_plan_reads_home_assistant_unit_system_and_explains_a_mismatch(self):
        self.write_core_config(json.dumps({"version": 1, "data": {"unit_system_v2": "metric"}}))
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual((info["ha_units"]["system"], info["ha_units"]["source"]), ("metric", "core.config"))
        self.assertGreater(info["ha_units"]["device_class_omitted"], 0)
        _, out, _ = self.run_tool("plan", "--block-plan", "add")
        self.assertIn("Home Assistant is set to metric; the boat uses US customary. Sensors keep VesselStack's units (device class omitted for", out)
        self.assertIn("Settings -> System -> General -> Unit system, then rerun ha-setup.", out)

    def test_matching_home_assistant_unit_system_has_no_note(self):
        self.write_core_config(json.dumps({"data": {"unit_system_v2": "us_customary"}}))
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual((info["ha_units"]["device_class_omitted"], info["ha_units"]["differs"]), (0, ""))
        self.assertNotIn("Home Assistant is set to", self.run_tool("plan", "--block-plan", "add")[1])

    def test_missing_or_malformed_core_config_assumes_metric_and_says_so(self):
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual((info["ha_units"]["system"], info["ha_units"]["source"]), ("metric", "assumed"))
        self.assertIn("not onboarded", info["ha_units"]["note"])
        for text in ("{not json", json.dumps({"data": {}}), json.dumps({"data": {"unit_system_v2": "imperial"}}), "[]"):
            self.write_core_config(text)
            code, out, err = self.run_tool("plan", "--block-plan", "add")
            self.assertEqual(code, 0, err)
            self.assertIn("Home Assistant unit system: metric (assumed)", out)
            self.assertIn("no readable unit system", out)

    def test_apply_records_the_unit_system_and_status_warns_when_it_changes(self):
        self.write_core_config(json.dumps({"data": {"unit_system_v2": "metric"}}))
        self.apply()
        self.assertEqual(json.loads((self.root / "config/ha-setup.json").read_text())["ha_units"], "metric")
        self.assertNotIn("unit system changed", self.run_tool("status")[1])
        self.write_core_config(json.dumps({"data": {"unit_system_v2": "us_customary"}}))
        self.assertIn("WARN Home Assistant's unit system changed from metric to us_customary", self.run_tool("status")[1])

    def test_plan_text_mentions_next_step(self):
        _, out, _ = self.run_tool("plan", "--block-plan", "conflict")
        self.assertIn("Engines [probe]: port \"Port\"", out)
        self.assertIn("sudo vesselstackctl ha-setup apply", out)
        self.assertIn("add the line shown by apply yourself", out)

    def test_plan_describes_dashboard_views(self):
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual(info["dashboard"]["views"], ["Boat", "Underway", "Energy & comfort", "Check before leaving", "System"])
        _, out, _ = self.run_tool("plan", "--block-plan", "add")
        self.assertIn("Dashboard views: Boat, Underway, Energy & comfort, Check before leaving, System", out)



class RegistryCollisionTests(Base):
    """`plan` and `apply` read .storage/core.entity_registry (never write it) and only warn about id collisions."""

    def planned(self):
        seen = []
        real = hasetup.registry_check

        def spy(tree, planned):
            seen.extend(planned)
            return real(tree, planned)

        with mock.patch.object(hasetup, "registry_check", spy):
            self.run_tool("plan", "--block-plan", "add")
        return seen

    def write_registry(self, entities, raw=None):
        d = self.ha / ".storage"
        d.mkdir(mode=0o700, exist_ok=True)
        text = raw if raw is not None else json.dumps({"version": 1, "minor_version": 17, "key": "core.entity_registry",
                                                       "data": {"entities": entities, "deleted_entities": []}})
        (d / "core.entity_registry").write_text(text)
        return d / "core.entity_registry"

    def test_planned_entities_carry_platform_and_unique_id(self):
        planned = self.planned()
        self.assertTrue(planned)
        self.assertEqual({r["platform"] for r in planned} - {"rest", "template", "command_line"}, set())
        self.assertIn("command_line", {r["platform"] for r in planned})
        for row in planned:
            self.assertTrue(row["entity_id"].startswith(("sensor.vesselstack_", "binary_sensor.vesselstack_")), row)
            self.assertTrue(row["unique_id"].startswith("vesselstack_"), row)

    def test_no_registry_means_no_warning(self):
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertNotIn("entity registry", out)
        self.assertEqual(json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"],
                         {"checked": False, "note": "", "collisions": []})

    def test_an_id_owned_by_another_platform_or_unique_id_is_warned_about(self):
        planned = self.planned()
        rest = next(r for r in planned if r["platform"] == "rest")
        other = next(r for r in planned if r["platform"] == "template")
        self.write_registry([
            {"entity_id": rest["entity_id"], "platform": "mqtt", "unique_id": "synthetic-0001"},
            {"entity_id": other["entity_id"], "platform": "template", "unique_id": "somebody_elses_template"},
            {"entity_id": "sensor.unrelated", "platform": "mqtt", "unique_id": "synthetic-0002"},
        ])
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertIn(f"WARNING: {rest['entity_id']} is already registered by the mqtt platform", out)
        self.assertIn(f"created as {rest['entity_id']}_2", out)
        self.assertIn(f"WARNING: {other['entity_id']} is already registered with a different unique id", out)
        self.assertNotIn("sensor.unrelated", out)
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"]
        self.assertTrue(info["checked"])
        self.assertEqual(sorted(h["entity_id"] for h in info["collisions"]), sorted([rest["entity_id"], other["entity_id"]]))
        self.assertNotIn("synthetic-0001", json.dumps(info))   # other integrations' unique ids are never echoed

    def test_an_untrusted_platform_name_is_never_echoed(self):
        rest = next(r for r in self.planned() if r["platform"] == "rest")
        self.write_registry([{"entity_id": rest["entity_id"], "platform": "\x1b[2Jevil", "unique_id": "u1"}])
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertNotIn("\x1b", out + err)
        self.assertIn(f"{rest['entity_id']} is already registered by another platform", out)
        raw = self.run_tool("plan", "--json", "--block-plan", "add")[1]
        self.assertNotIn("evil", raw)
        self.assertIsNone(json.loads(raw)["registry"]["collisions"][0]["platform"])

    def test_a_plain_platform_name_is_kept_and_a_non_string_one_is_not(self):
        rest, other = [next(r for r in self.planned() if r["platform"] == p) for p in ("rest", "template")]
        self.write_registry([{"entity_id": rest["entity_id"], "platform": "my_integration2", "unique_id": "u1"},
                             {"entity_id": other["entity_id"], "platform": ["x"], "unique_id": "u2"}])
        hits = {h["entity_id"]: h for h in json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"]["collisions"]}
        self.assertEqual(hits[rest["entity_id"]]["platform"], "my_integration2")
        self.assertIsNone(hits[other["entity_id"]]["platform"])

    def test_a_malformed_registry_entity_id_is_ignored_and_never_echoed(self):
        rest = next(r for r in self.planned() if r["platform"] == "rest")
        bad = f"{rest['entity_id']}_2\x1b[2J"
        self.write_registry([{"entity_id": bad, "platform": "mqtt", "unique_id": "u1"},
                             {"entity_id": rest["entity_id"], "platform": "mqtt", "unique_id": "u2"},
                             {"entity_id": "Sensor.UPPER", "platform": "mqtt", "unique_id": "u3"}])
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertNotIn("\x1b", out + err)
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"]
        self.assertEqual([h["would_become"] for h in info["collisions"]], [f"{rest['entity_id']}_2"])
        self.assertNotIn("\\u001b", json.dumps(info))

    def test_the_suffix_skips_ids_that_are_taken_too(self):
        row = self.planned()[0]
        self.write_registry([{"entity_id": row["entity_id"], "platform": "mqtt", "unique_id": "a"},
                             {"entity_id": row["entity_id"] + "_2", "platform": "mqtt", "unique_id": "b"}])
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"]
        self.assertEqual(info["collisions"][0]["would_become"], row["entity_id"] + "_3")

    def test_our_own_entities_from_an_earlier_apply_are_not_a_collision(self):
        planned = self.planned()
        self.write_registry([{"entity_id": r["entity_id"], "platform": r["platform"], "unique_id": r["unique_id"]} for r in planned])
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertNotIn("WARNING", out)
        self.assertTrue(json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])["registry"]["checked"])

    def test_apply_prints_the_warning_but_still_applies_and_never_touches_the_registry(self):
        row = self.planned()[0]
        path = self.write_registry([{"entity_id": row["entity_id"], "platform": "mqtt", "unique_id": "synthetic-0001"}])
        before = path.read_bytes()
        code, out, err, values = self.stage()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["RESULT"], "ok")
        self.assertIn(f"WARNING: {row['entity_id']} is already registered", out)
        self.assertEqual(path.read_bytes(), before)

    def test_an_unreadable_registry_is_a_note_not_a_failure(self):
        for raw in ("{not json", "[]", json.dumps({"data": {}}), json.dumps({"data": {"entities": "x"}})):
            self.write_registry([], raw=raw)
            code, out, err = self.run_tool("plan", "--block-plan", "add")
            self.assertEqual(code, 0, err)
            self.assertIn("entity id collisions were not checked", out)
            self.assertNotIn("WARNING", out)

    def test_a_symlinked_registry_is_skipped_with_a_note(self):
        real = self.base / "elsewhere.json"
        real.write_text(json.dumps({"data": {"entities": []}}))
        (self.ha / ".storage").mkdir(mode=0o700)
        (self.ha / ".storage/core.entity_registry").symlink_to(real)
        code, out, err = self.run_tool("plan", "--block-plan", "add")
        self.assertEqual(code, 0, err)
        self.assertIn("entity id collisions were not checked", out)

    def test_a_registry_larger_than_one_mebibyte_is_still_read(self):
        row = self.planned()[0]
        filler = [{"entity_id": f"sensor.synthetic_{i}", "platform": "mqtt", "unique_id": f"synthetic-{i}-" + "x" * 40}
                  for i in range(15000)]
        path = self.write_registry(filler + [{"entity_id": row["entity_id"], "platform": "mqtt", "unique_id": "synthetic-z"}])
        self.assertGreater(path.stat().st_size, 1 << 20)
        self.assertIn(f"WARNING: {row['entity_id']}", self.run_tool("plan", "--block-plan", "add")[1])


class StageTests(Base):
    token = TOKEN

    def test_apply_writes_files_with_modes_and_records_state_without_the_token(self):
        values = self.apply()
        self.assertEqual(values["RESULT"], "ok")
        self.assertEqual(values["CHECK"], "1")
        for rel in self.generated():
            self.assertEqual(stat.S_IMODE((self.ha / rel).stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((self.ha / render.SECRETS_FILE).stat().st_mode), 0o600)
        self.assertIn(TOKEN, (self.ha / render.SECRETS_FILE).read_text())
        self.assertEqual(self.signalk.seen[0], f"Bearer {TOKEN}")
        state_text = (self.root / "config/ha-setup.json").read_text()
        state = json.loads(state_text)
        self.assertNotIn(TOKEN, state_text)
        self.assertNotIn("Bearer", state_text)
        self.assertTrue(state["token"])
        self.assertEqual(set(state["files"]), set(self.generated()) | {render.SECRETS_FILE})
        self.assertEqual([e["id"] for e in state["answers"]["engines"]], ["port", "starboard"])
        self.assertEqual(state["created_dirs"], ["custom_templates", "vesselstack", "vesselstack/packages"])
        self.assertFalse((self.backup / "pending").exists())
        for path in self.base.rglob("*"):
            if path.is_file() and path != self.ha / render.SECRETS_FILE and "result" not in path.name:
                self.assertNotIn(TOKEN.encode(), path.read_bytes(), str(path))

    def test_a_second_apply_changes_nothing(self):
        self.apply()
        before = world(self.base)
        code, out, err, values = self.stage()
        self.assertEqual((code, values["CHANGED"], values["CHECK"]), (0, "0", "0"))
        self.run_tool("commit")
        after = world(self.base)
        # Commit records the state anew, so its "generated_at" moves when the clock crosses a second between
        # the applies. It must still be a time; every other byte and mode must match.
        for snap in (before, after):
            kind, mode, data = snap["root/config/ha-setup.json"]
            stamp = json.loads(data)["generated_at"]
            datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
            snap["root/config/ha-setup.json"] = (kind, mode, data.replace(f'"{stamp}"'.encode(), b'"<time>"'))
        self.assertEqual(after, before)

    def test_rollback_restores_every_file_and_directory(self):
        before = world(self.base)
        code, out, err, values = self.stage()
        self.assertEqual(code, 0, err)
        self.assertTrue((self.ha / render.PACKAGE_FILE).exists())
        self.assertEqual(self.run_tool("rollback")[0], 0)
        self.assertEqual(world(self.base), before)
        self.assertFalse((self.root / "config/ha-setup.json").exists())
        self.assertFalse((self.backup / "pending").exists())

    def test_rollback_after_an_update_restores_previous_bytes_and_mode(self):
        self.apply()
        package = self.ha / render.PACKAGE_FILE
        original = package.read_bytes()
        self.env["BOAT_UNITS"] = "metric"
        code, *_ = self.stage()
        self.assertNotEqual(package.read_bytes(), original)
        self.run_tool("rollback")
        self.assertEqual(package.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(package.stat().st_mode), 0o644)
        self.assertEqual(json.loads((self.root / "config/ha-setup.json").read_text())["units"], "us_customary")

    def test_an_unfinished_apply_is_rolled_back_by_the_next_one(self):
        self.stage()
        self.assertTrue((self.backup / "pending").is_dir())
        code, out, err, values = self.stage()
        self.assertEqual(code, 0, err)
        self.assertIn("rolled back first", out)

    def test_edited_files_are_kept_unless_forced_and_forced_copies_are_backed_up(self):
        self.apply()
        dashboard = self.ha / render.DASHBOARD_FILE
        dashboard.write_text("# my own dashboard\n")
        self.env["BOAT_UNITS"] = "metric"
        code, out, err, values = self.stage()
        self.assertEqual(values["KEPT"], "1")
        self.assertEqual(dashboard.read_text(), "# my own dashboard\n")
        self.assertIn("Kept your edited vesselstack/dashboard.yaml", out)
        self.run_tool("commit")
        self.assertIn('"°C"', (self.ha / render.PACKAGE_FILE).read_text())
        code, out, err, values = self.stage("--force")
        self.assertEqual(code, 0, err)
        self.assertNotEqual(dashboard.read_text(), "# my own dashboard\n")
        copies = list(self.backup.glob("edited-*/*dashboard.yaml"))
        self.assertEqual([c.read_text() for c in copies], ["# my own dashboard\n"])
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(copies[0].stat().st_mode), 0o600)

    def test_a_file_that_already_exists_but_was_never_generated_is_kept(self):
        (self.ha / "vesselstack/packages").mkdir(parents=True)
        (self.ha / render.PACKAGE_FILE).write_text("mine: true\n")
        code, out, err, values = self.stage()
        self.assertEqual((code, values["KEPT"]), (0, "1"))
        self.assertEqual((self.ha / render.PACKAGE_FILE).read_text(), "mine: true\n")

    def test_symlinks_are_refused_and_nothing_is_written_through_them(self):
        outside = self.base / "outside"
        outside.mkdir()
        (self.ha / "vesselstack").symlink_to(outside)
        code, out, err, values = self.stage()
        self.assertEqual(code, 11)
        self.assertIn("refused", err)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(values["RESULT"], "error")
        self.assertFalse((self.backup / "pending").exists())
        self.assertFalse((self.ha / "custom_templates").exists())   # earlier files were rolled back

    def test_a_symlinked_destination_file_is_refused(self):
        (self.ha / "custom_templates").mkdir()
        (self.ha / "custom_templates").chmod(0o755)
        target = self.base / "target.txt"
        target.write_text("keep")
        (self.ha / render.TEMPLATE_FILE).symlink_to(target)
        code, *_ = self.stage()
        self.assertEqual(code, 11)
        self.assertEqual(target.read_text(), "keep")

    def test_group_writable_directories_are_refused(self):
        (self.ha / "vesselstack").mkdir()
        (self.ha / "vesselstack").chmod(0o775)
        code, out, err, _ = self.stage()
        self.assertEqual(code, 11)
        self.assertIn("writable by group or others", err)

    def test_a_token_that_cannot_be_written_safely_changes_nothing(self):
        before = snapshot(self.base)
        code, out, err, values = self.stage(env={"SIGNALK_READ_TOKEN": 'bad"token\nx: y'})
        self.assertEqual(code, 1)
        self.assertEqual({k: v for k, v in snapshot(self.base).items() if "result" not in k}, {k: v for k, v in before.items() if "result" not in k})

    def test_answers_from_stdin_are_validated_and_saved(self):
        doc = json.dumps({"engines": [{"id": "aft", "label": "Aft"}], "batteries": [], "tanks": []})
        code, out, err, values = self.stage("--answers-stdin", stdin=doc)
        self.assertEqual(code, 0, err)
        self.run_tool("commit")
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual(state["answers"]["engines"], [{"id": "aft", "label": "Aft"}])
        self.assertIn('name: "VesselStack engine aft RPM"', (self.ha / render.PACKAGE_FILE).read_text())
        # and the saved answers are what --yes uses next time, even though the probe shows two other engines
        code, out, err, values = self.stage()
        self.assertIn("Engines [answers]: aft", out)

    def test_stdin_bank_without_a_role_is_kept_as_house_but_not_confirmed(self):
        doc = json.dumps({"batteries": [{"id": "shunt", "label": "House"},
                                        {"id": "start", "label": "Start", "role": "starter"}]})
        info_code, info_out, info_err = self.run_tool("plan", "--json", "--block-plan", "add", "--answers-stdin", stdin=doc)
        self.assertEqual(info_code, 0, info_err)
        info = json.loads(info_out)                                   # the note goes to stderr; stdout stays JSON
        self.assertEqual([(r["id"], r["role"], r["role_confirmed"]) for r in info["batteries"]],
                         [("shunt", "house", False), ("start", "starter", True)])
        self.assertEqual(info["role_review"], ["shunt"])
        self.assertIn('battery shunt has no "role"', info_err)
        code, out, err, _ = self.stage("--answers-stdin", stdin=doc)
        self.assertEqual(code, 0, err)
        self.assertIn('battery shunt has no "role"', err)
        self.assertIn('add "role": "house", "starter" or "other" to confirm it', err)
        self.run_tool("commit")
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual(state["answers"]["batteries"][0], {"id": "shunt", "label": "House", "role": "house"})
        self.assertEqual(state["role_origins"], {"shunt": "unconfirmed", "start": "owner"})
        dashboard = (self.ha / render.DASHBOARD_FILE).read_text()
        self.assertNotIn("House bank charge", dashboard)
        self.assertIn("House bank · **not identified**", dashboard)

    def test_stdin_banks_with_roles_are_confirmed(self):
        doc = json.dumps({"batteries": [{"id": "shunt", "label": "House", "role": "house"},
                                        {"id": "start", "label": "Start", "role": "starter"}]})
        code, out, err, _ = self.stage("--answers-stdin", stdin=doc)
        self.assertEqual(code, 0, err)
        self.assertNotIn('has no "role"', err)
        self.run_tool("commit")
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual(state["role_origins"], {"shunt": "owner", "start": "owner"})
        self.assertIn("House bank charge", (self.ha / render.DASHBOARD_FILE).read_text())

    def test_profile_battery_roles_reach_plan_state_and_away(self):
        # Fictional profile: Signal K (twin fixture) reports "shunt" and "start"; the house bank "aux" is silent.
        (self.root / "config/boat-profile.json").write_text(json.dumps({
            "schema_version": 1, "engines": [], "fuel_tanks": [], "primary_battery_bank": "aux",
            "battery_banks": [{"id": "start", "label": "Start", "path": "electrical.batteries.start", "role": "starter"},
                              {"id": "aux", "label": "House", "path": "electrical.batteries.aux", "role": "house"}]}))
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual([(r["id"], r["label"], r["role"], r["detected"]) for r in info["batteries"]],
                         [("shunt", "Shunt", "other", True), ("start", "Start", "starter", True),
                          ("aux", "House", "house", False)])
        _, text, _ = self.run_tool("plan", "--block-plan", "add")
        self.assertIn('start "Start" role starter, aux "House" role house (declared, no data yet)', text)
        self.apply()
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual([(r["id"], r["role"]) for r in state["answers"]["batteries"]],
                         [("shunt", "other"), ("start", "starter"), ("aux", "house")])
        dashboard = (self.ha / render.DASHBOARD_FILE).read_text()
        briefing = next(line for line in dashboard.splitlines() if "From the local Signal K poll." in line)
        self.assertIn("House bank charge", briefing)
        self.assertIn("sensor.vesselstack_battery_aux_charge", briefing)
        self.assertNotIn("battery_start_", briefing)
        self.assertNotIn("battery_shunt_", briefing)
        # The next apply reads the saved answers and keeps the same roles and entity ids.
        code, out, err, _ = self.stage()
        self.assertEqual(code, 0, err)
        self.assertIn('Battery banks [answers]: shunt "Shunt" role other, start "Start" role starter', out)

    def test_bad_answers_change_nothing(self):
        before = snapshot(self.base)
        for doc in ('{"engines": [{"id": "a b"}]}', "not json", '{"bogus": []}'):
            code, out, err, values = self.stage("--answers-stdin", stdin=doc)
            self.assertEqual(code, 1)
        self.assertEqual({k: v for k, v in snapshot(self.base).items() if "result" not in k},
                         {k: v for k, v in before.items() if "result" not in k})

    def test_interactive_questions(self):
        answers = iter(["", "-", "fuel:0=Main, freshWater:0=Water", "y"])

        class Tty(io.StringIO):
            def isatty(self):
                return True

        with mock.patch("builtins.input", side_effect=lambda prompt="": next(answers)), \
                mock.patch.object(sys, "stdin", Tty()):
            code, out, err = self.run_tool("stage")
        self.assertEqual(code, 0, err)
        self.run_tool("commit")
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual([e["id"] for e in state["answers"]["engines"]], ["port", "starboard"])   # Enter kept them
        self.assertEqual(state["answers"]["batteries"], [])
        self.assertEqual([(t["kind"], t["label"]) for t in state["answers"]["tanks"]], [("fuel", "Main"), ("freshWater", "Water")])

    def test_non_interactive_apply_without_yes_refuses(self):
        code, out, err = self.run_tool("stage")
        self.assertEqual(code, 1)
        self.assertIn("needs a terminal", err)


class UnreachableTests(Base):
    def test_declared_equipment_without_a_signal_k_server(self):
        self.env["SIGNALK_URL"] = "http://127.0.0.1:9"
        doc = json.dumps({"engines": [{"id": "main"}], "batteries": [{"id": "house"}], "tanks": []})
        code, out, err, values = self.stage("--answers-stdin", stdin=doc)
        self.assertEqual(code, 0, err)
        self.assertIn("not reachable", out)
        self.assertIn('name: "VesselStack engine main RPM"', (self.ha / render.PACKAGE_FILE).read_text())

    def test_nothing_known_generates_only_navigation(self):
        self.env["SIGNALK_URL"] = "http://127.0.0.1:9"
        code, out, err, values = self.stage()
        self.assertEqual(code, 0, err)
        self.assertIn("no engines found or answered", out)


class RemoveTests(Base):
    token = TOKEN

    def test_remove_returns_to_the_previous_state(self):
        before = world(self.base)
        self.apply()
        result = self.base / "rm-result"
        code, out, err = self.run_tool("remove-files", "--purge", result=result)
        self.assertEqual(code, 0, err)
        self.assertEqual(world(self.base), before)
        self.assertIn("REMOVED=4", result.read_text())

    def test_remove_keeps_the_saved_labels_unless_purged(self):
        self.apply()
        self.assertEqual(self.run_tool("remove-files")[0], 0)
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertTrue(state["removed"])
        self.assertEqual(state["files"], {})
        self.assertTrue(state["answers"]["engines"])
        code, out, err = self.run_tool("status")
        self.assertIn("not generated", out)
        self.assertEqual(self.run_tool("remove-files", "--purge")[0], 0)
        self.assertFalse((self.root / "config/ha-setup.json").exists())

    def test_edited_files_are_kept_and_listed(self):
        self.apply()
        (self.ha / render.DASHBOARD_FILE).write_text("# edited\n")
        code, out, err = self.run_tool("remove-files")
        self.assertEqual(code, 0, err)
        self.assertIn("Kept vesselstack/dashboard.yaml: you edited it", out)
        self.assertEqual((self.ha / render.DASHBOARD_FILE).read_text(), "# edited\n")
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual(list(state["files"]), [render.DASHBOARD_FILE])
        self.assertTrue(state["removed"])
        self.assertTrue((self.ha / "vesselstack").is_dir())   # not empty, so kept
        self.assertFalse((self.ha / "custom_templates").exists())

    def test_user_files_in_generated_directories_are_never_removed(self):
        self.apply()
        (self.ha / "vesselstack/notes.txt").write_text("mine")
        self.run_tool("remove-files")
        self.assertEqual((self.ha / "vesselstack/notes.txt").read_text(), "mine")

    def test_remove_without_a_setup(self):
        code, out, err = self.run_tool("remove-files")
        self.assertEqual(code, 0)
        self.assertIn("nothing to remove", out)


class SyncSecretTests(Base):
    token = TOKEN

    def sync(self, token):
        return self.run_tool("sync-secret", env={"HASETUP_TOKEN": token})

    def test_rotating_the_token_updates_the_secrets_file_and_state_hash(self):
        self.apply()
        code, out, err = self.sync("new-token-abcdefghij")
        self.assertEqual(code, hasetup.SECRET_CHANGED, err)
        secrets = self.ha / render.SECRETS_FILE
        self.assertIn("new-token-abcdefghij", secrets.read_text())
        self.assertNotIn(TOKEN, secrets.read_text())
        self.assertIn("Updated the Signal K token", out)
        again = self.sync("new-token-abcdefghij")
        self.assertEqual((again[0], again[1]), (0, ""))   # nothing changed: no exit signal, no "Updated"
        state = json.loads((self.root / "config/ha-setup.json").read_text())
        self.assertEqual(state["files"][render.SECRETS_FILE], hasetup.sha(secrets.read_bytes()))
        self.assertNotIn("new-token-abcdefghij", json.dumps(state))
        self.assertEqual(stat.S_IMODE(secrets.stat().st_mode), 0o600)

    def test_clearing_the_token_empties_the_secret_and_status_stays_quiet(self):
        self.apply()
        self.sync("")
        self.assertIn('vesselstack_signalk_authorization: ""', (self.ha / render.SECRETS_FILE).read_text())
        code, out, err = self.run_tool("check", env={"SIGNALK_READ_TOKEN": ""})
        self.assertEqual(err, "")
        self.assertIn("OK", out)

    def test_nothing_happens_without_a_setup_or_after_a_hand_edit(self):
        before = snapshot(self.base)
        self.assertEqual(self.sync("x" * 12)[0], 0)
        self.assertEqual(snapshot(self.base), before)
        self.apply()
        (self.ha / render.SECRETS_FILE).write_text("edited: 1\n")
        code, out, err = self.sync("another-token-123")
        self.assertEqual((self.ha / render.SECRETS_FILE).read_text(), "edited: 1\n")
        self.assertIn("edited or is missing", out)

    def test_an_unsafe_new_token_is_refused_and_leaves_the_file(self):
        self.apply()
        original = (self.ha / render.SECRETS_FILE).read_bytes()
        code, out, err = self.sync('bad"token')
        self.assertEqual(code, 1)
        self.assertEqual((self.ha / render.SECRETS_FILE).read_bytes(), original)

    def test_setup_without_a_token_points_at_apply(self):
        self.token = ""
        self.env["SIGNALK_READ_TOKEN"] = ""
        self.signalk.token = None
        self.apply()
        code, out, err = self.sync("fresh-token-0123456")
        self.assertIn("ha-setup apply", out)
        self.assertFalse((self.ha / render.SECRETS_FILE).exists())


REV3_SAVED = json.loads((ROOT / "tests/fixtures/ha-revision-3/saved-answers.json").read_text())["fixtures"]


def install_revision_three_answers(test, name):
    """A revision 3 installation: its generated files, and the answers and pins 780a3c2 saved for ``name``.

    Revision 3 wrote no role origins, so every probed bank is saved as role house."""
    test.apply()
    path = test.root / "config/ha-setup.json"
    state = json.loads(path.read_text())
    for rel in test.generated():
        data = (ROOT / "tests/fixtures/ha-revision-3" / Path(rel).name).read_bytes()
        (test.ha / rel).write_bytes(data)
        state["files"][rel] = hasetup.sha(data)
    state.pop("role_origins", None)
    state.update(generator=3, answers=REV3_SAVED[name]["answers"], pins=REV3_SAVED[name]["pins"])
    path.write_text(json.dumps(state))
    return path


class RevisionThreeSingleBankTests(Base):
    token = TOKEN
    body = DOCKED

    def test_single_default_house_bank_is_not_confirmed(self):
        path = install_revision_three_answers(self, "signalk-self-single-docked")
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual([(r["id"], r["role"], r["role_confirmed"]) for r in info["batteries"]], [("house", "house", False)])
        self.apply()
        state = json.loads(path.read_text())
        self.assertEqual(state["answers"]["batteries"], [{"id": "house", "label": "House", "role": "house"}])
        self.assertEqual(state["role_origins"], {"house": "unconfirmed"})
        briefing = next(line for line in (self.ha / render.DASHBOARD_FILE).read_text().splitlines()
                        if "From the local Signal K poll." in line)
        self.assertNotIn("House bank", briefing)
        self.assertIn("Battery house (role not confirmed) charge", briefing)
        boat = next(line for line in (self.ha / render.DASHBOARD_FILE).read_text().splitlines()
                    if "Speed over ground: **" in line)
        self.assertIn("Battery house (role not confirmed): **", boat)
        self.assertNotIn("House bank:", boat)


class PinnedCapabilityTests(Base):
    """Readings found by one apply stay generated when a later apply cannot read Signal K."""
    tree = json.loads(TWIN)
    tree["electrical"]["batteries"]["shunt"]["temperature"] = {"value": 298.15, "timestamp": "2026-01-01T12:00:00.000Z"}
    tree["environment"]["inside"] = {"temperature": {"value": 293.0, "timestamp": "2026-01-01T12:00:00.000Z"}}
    body = json.dumps(tree).encode()

    def test_battery_and_cabin_temperature_survive_an_unreachable_signal_k(self):
        names = ("VesselStack battery shunt temperature", "VesselStack battery shunt temperature source status",
                 "VesselStack Cabin temperature", "VesselStack Cabin temperature source status")
        self.apply()
        first = (self.ha / render.PACKAGE_FILE).read_text()
        for name in names:
            self.assertIn(f'name: "{name}"', first)
        self.env["SIGNALK_URL"] = "http://127.0.0.1:9"
        code, out, err, _ = self.stage()
        self.assertEqual(code, 0, err)
        self.assertIn("not reachable", out)
        again = (self.ha / render.PACKAGE_FILE).read_text()
        for name in names:
            self.assertIn(f'name: "{name}"', again)
        battery = {line for line in first.splitlines() if "vesselstack_battery_" in line and "unique_id" in line}
        self.assertEqual(battery, {line for line in again.splitlines()
                                   if "vesselstack_battery_" in line and "unique_id" in line})


class StatusTests(Base):
    token = TOKEN

    def install_revision_three(self):
        # Fictional no-probe output from 780a3c2, with the test installation's saved answers.
        self.apply()
        path = self.root / "config/ha-setup.json"
        previous = json.loads(path.read_text())
        for rel in self.generated():
            data = (ROOT / "tests/fixtures/ha-revision-3" / Path(rel).name).read_bytes()
            (self.ha / rel).write_bytes(data)
            previous["files"][rel] = hasetup.sha(data)
        path.write_text(json.dumps(dict(previous, generator=3)))
        return path, previous

    def test_revision_three_edits_block_upgrade_before_writes(self):
        self.install_revision_three()
        for rel in self.generated():
            target = self.ha / rel
            original = target.read_bytes()
            target.write_bytes(original + b"\n# Owner change\n")
            for args in (("plan",), ("stage", "--yes"), ("stage", "--yes", "--force")):
                with self.subTest(rel=rel, args=args):
                    before = snapshot(self.base)
                    code, _, err = self.run_tool(*args)
                    self.assertNotEqual(code, 0)
                    self.assertIn(rel, err)
                    self.assertIn("restore the original", err)
                    self.assertEqual(snapshot(self.base), before)
            target.write_bytes(original)

    def test_failed_revision_three_upgrade_restores_set_and_state(self):
        self.install_revision_three()
        before = world(self.base)
        self.assertEqual(self.stage()[0], 0)
        self.assertIn("source_status", (self.ha / render.TEMPLATE_FILE).read_text())
        self.assertEqual(self.run_tool("rollback")[0], 0)
        self.assertEqual(world(self.base), before)

    def test_revision_three_upgrade_keeps_owner_dashboard_and_answers(self):
        owner = self.ha / "personal.yaml"
        owner.write_text("views: []\n")
        path, previous = self.install_revision_three()
        self.assertIn("older tool revision", self.run_tool("status")[1])
        self.apply()
        current = json.loads(path.read_text())
        self.assertEqual(current["generator"], render.GENERATOR_REVISION)
        self.assertEqual(current["answers"], previous["answers"])
        for rel in self.generated():
            digest = hasetup.sha((self.ha / rel).read_bytes())
            self.assertNotEqual(digest, previous["files"][rel])
            self.assertEqual(digest, current["files"][rel])
        self.assertEqual(owner.read_text(), "views: []\n")
        self.assertIn("Battery banks · ", (self.ha / render.DASHBOARD_FILE).read_text())

    def test_revision_three_default_house_roles_are_kept_unconfirmed_until_the_owner_confirms(self):
        path = install_revision_three_answers(self, "signalk-self-twin")
        saved = json.loads(path.read_text())["answers"]
        _, text, _ = self.run_tool("plan", "--block-plan", "add")
        self.assertIn('shunt "Shunt" role house (not confirmed), start "Start" role house (not confirmed)', text)
        self.assertIn("not confirmed (shunt, start)", text)
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual([(r["id"], r["role"], r["role_confirmed"]) for r in info["batteries"]],
                         [("shunt", "house", False), ("start", "house", False)])
        self.assertEqual(info["role_review"], ["shunt", "start"])
        self.apply()
        state = json.loads(path.read_text())
        self.assertEqual(state["answers"], saved)                            # nothing rewritten
        self.assertEqual(state["role_origins"], {"shunt": "unconfirmed", "start": "unconfirmed"})
        dashboard = (self.ha / render.DASHBOARD_FILE).read_text()
        self.assertIn("House bank · **not identified**", dashboard)
        self.assertNotIn("House bank charge", dashboard)
        # A later --yes keeps them unconfirmed; an answer with roles confirms them.
        self.apply()
        self.assertEqual(json.loads(path.read_text())["role_origins"], {"shunt": "unconfirmed", "start": "unconfirmed"})
        doc = json.dumps({"batteries": [{"id": "shunt", "label": "House", "role": "house"},
                                        {"id": "start", "label": "Start", "role": "starter"}]})
        self.apply("--answers-stdin", stdin=doc)
        state = json.loads(path.read_text())
        self.assertEqual(state["role_origins"], {"shunt": "owner", "start": "owner"})
        self.assertEqual(state["answers"]["engines"], saved["engines"])
        briefing = next(line for line in (self.ha / render.DASHBOARD_FILE).read_text().splitlines()
                        if "From the local Signal K poll." in line)
        self.assertIn("House bank charge", briefing)
        self.assertIn("sensor.vesselstack_battery_shunt_charge", briefing)
        self.assertNotIn("battery_start_", briefing)

    def test_revision_three_prompt_order_is_kept_unconfirmed(self):
        # Revision 3's prompt saved the first bank typed as house and the rest as other: here the starter first.
        path = install_revision_three_answers(self, "signalk-self-twin typed start first")
        saved = json.loads(path.read_text())["answers"]
        _, text, _ = self.run_tool("plan", "--block-plan", "add")
        self.assertIn('start "Start" role house (not confirmed), shunt "Shunt" role other (not confirmed)', text)
        info = json.loads(self.run_tool("plan", "--json", "--block-plan", "add")[1])
        self.assertEqual(info["role_review"], ["start", "shunt"])
        self.assertIsNone(info["primary_battery"])
        self.apply()
        state = json.loads(path.read_text())
        self.assertEqual(state["answers"], saved)                            # nothing rewritten
        self.assertEqual(state["role_origins"], {"start": "unconfirmed", "shunt": "unconfirmed"})
        dashboard = (self.ha / render.DASHBOARD_FILE).read_text()
        self.assertIn("House bank · **not identified**", dashboard)
        self.assertNotIn("House bank charge", dashboard)
        self.assertNotIn("House bank voltage", dashboard)
        boat = next(line for line in dashboard.splitlines() if "Speed over ground: **" in line)
        self.assertIn("House bank: **not identified**", boat)
        self.assertNotIn("battery_start_", boat)

    def test_typed_roles_confirm_revision_three_answers(self):
        path = install_revision_three_answers(self, "signalk-self-twin")
        answers = iter(["", "house:shunt=House, starter:start=Start", "", "y"])

        class Tty(io.StringIO):
            def isatty(self):
                return True

        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=lambda prompt="": (out.write(prompt), next(answers))[1]), \
                mock.patch.object(sys, "stdin", Tty()):
            code, printed, err = self.run_tool("stage")
        self.assertEqual(code, 0, err)
        self.assertIn("shunt=Shunt (house, not confirmed)", printed)
        self.run_tool("commit")
        state = json.loads(path.read_text())
        self.assertEqual([(b["id"], b["role"]) for b in state["answers"]["batteries"]], [("shunt", "house"), ("start", "starter")])
        self.assertEqual(state["role_origins"], {"shunt": "owner", "start": "owner"})

    def warnings(self, **env):
        code, out, err = self.run_tool("check", env=env)
        self.assertEqual(code, 0)
        return err

    def test_not_generated(self):
        code, out, _ = self.run_tool("status")
        self.assertIn("not generated", out)
        self.assertEqual(self.run_tool("check")[1:], ("", ""))

    def test_current_setup_is_quiet(self):
        self.apply()
        self.assertEqual(self.warnings(), "")
        code, out, _ = self.run_tool("status", "--block-state", "managed")
        self.assertIn("as generated", out)
        self.assertNotIn("WARN", out)

    def test_changes_since_generation_warn_with_the_fix_command(self):
        self.apply()
        for env, text in (({"BOAT_UNITS": "metric"}, "BOAT_UNITS is metric"), ({"BOAT_NAME": "Other"}, "BOAT_NAME changed"),
                          ({"SIGNALK_READ_TOKEN": "rotated-token-12345"}, "differs"), ({"SIGNALK_READ_TOKEN": ""}, "was removed"),
                          ({"SIGNALK_URL": "http://127.0.0.1:3001"}, "SIGNALK_URL changed")):
            with self.subTest(env=env):
                err = self.warnings(**env)
                self.assertIn(text, err)
                self.assertIn("Fix: sudo vesselstackctl ha-setup apply", err)
        self.assertNotIn(TOKEN, self.warnings(SIGNALK_READ_TOKEN="rotated-token-12345"))

    def test_missing_files_and_missing_block_warn(self):
        self.apply()
        (self.ha / render.DASHBOARD_FILE).unlink()
        self.assertIn("generated file vesselstack/dashboard.yaml is missing", self.warnings())
        code, out, err = self.run_tool("check", "--block-state", "none")
        self.assertIn("no longer includes the VesselStack packages", err)

    def test_edited_files_are_reported_by_status(self):
        self.apply()
        (self.ha / render.PACKAGE_FILE).write_text("x: 1\n")
        _, out, _ = self.run_tool("status")
        self.assertIn("edited by you", out)

    def test_unreadable_secrets_are_reported_instead_of_guessed(self):
        self.apply()
        (self.ha / render.SECRETS_FILE).unlink()
        with mock.patch("os.geteuid", return_value=1000):
            self.assertIn("cannot check the Home Assistant secrets file without root", self.warnings())


class BlockTests(Base):
    def test_block_body_and_keys_come_from_the_tool(self):
        code, out, _ = self.run_tool("block")
        self.assertEqual(out, "homeassistant:\n  packages: !include_dir_named vesselstack/packages\n")
        self.assertEqual(self.run_tool("conflict-keys")[1].split(), ["homeassistant"])


CONTROLLER = (ROOT / "scripts/vesselstackctl").read_text()
BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")
REGION = CONTROLLER[CONTROLLER.index("# --- Home Assistant http bind (managed block)"):CONTROLLER.index("lan_firewall_report() {")]
LOCK_FN = re.search(r"^command_needs_lifecycle_lock\(\) \{\n.*?^\}\n", CONTROLLER, re.S | re.M).group(0)
RESTART_FN = re.search(r"^signalk_token_restart\(\) \{\n.*?^\}\n", CONTROLLER, re.S | re.M).group(0)
SYNC_FN = re.search(r"^ha_setup_sync_secret\(\) \{\n.*?^\}\n", CONTROLLER, re.S | re.M).group(0)
DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in
  *"ps --status running --services"*) [ "${DOCKER_RUNNING:-1}" = 1 ] && echo homeassistant; exit 0 ;;
  *check_config*) # the first check_config run of a command is the baseline taken before staging: it passes
                  n=$(cat "$BASE/ncheck" 2>/dev/null || echo 0); echo $((n+1)) > "$BASE/ncheck"
                  [ "$n" -ge 1 ] || exit 0
                  [ -f "$BASE/kill-on-check" ] && kill -TERM "$(cat "$BASE/shpid")"
                  [ -f "$BASE/check-fails" ] && { echo "Invalid config: bogus key"; exit 1; }; exit 0 ;;
  *restart*) [ -f "$BASE/restart-fails" ] && exit 1; exit 0 ;;
esac
exit 0
"""
USER_CONFIG = "# my own settings\ndefault_config:\n\nautomation: !include automations.yaml\n"
PKG_BLOCK = ("# BEGIN VESSELSTACK MANAGED packages (generated by vesselstackctl; do not edit)\n"
             "homeassistant:\n  packages: !include_dir_named vesselstack/packages\n# END VESSELSTACK MANAGED packages\n")
HTTP_BLOCK = ("# BEGIN VESSELSTACK MANAGED http bind - do not edit; remove with: sudo vesselstackctl lan dashboards\n"
              "http:\n  server_host: 127.0.0.1\n# END VESSELSTACK MANAGED http bind\n")


@unittest.skipUnless(BASH, "bash not available")
class ControllerTests(unittest.TestCase):
    """The shell side of ha-setup: managed block, check_config, restart, rollback, remove (functions cut from vesselstackctl)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.sysroot = self.base / "sys"
        self.data = self.base / "data"
        self.vroot = self.base / "root"
        (self.vroot / "config").mkdir(parents=True)
        (self.vroot / "ha-setup").symlink_to(ROOT / "ha-setup")
        self.ha = self.data / "homeassistant"
        self.ha.mkdir(parents=True)
        for path in (self.base, self.data, self.ha, self.vroot, self.vroot / "config"):
            path.chmod(0o755)
        self.config = self.ha / "configuration.yaml"
        self.config.write_text(USER_CONFIG)
        self.config.chmod(0o644)
        (self.base / "bin").mkdir()
        docker = self.base / "bin/docker"
        docker.write_text(DOCKER)
        docker.chmod(0o755)
        self.calls = self.base / "calls"
        self.calls.write_text("")
        self.signalk = FakeSignalK(TWIN)
        self.addCleanup(self.signalk.close)
        self.env = {"PATH": f"{self.base / 'bin'}:{os.environ['PATH']}", "CALLS": str(self.calls), "BASE": str(self.base),
                    "BOAT_UNITS": "us_customary", "BOAT_NAME": "Test Boat", "SIGNALK_URL": self.signalk.url,
                    "SIGNALK_READ_TOKEN": "", "HOME": str(self.base)}

    def sh(self, body, env=None):
        script = (f'set -euo pipefail\necho $$ > "$BASE/shpid"\nrm -f "$BASE/ncheck"\nSYSTEM_ROOT="{self.sysroot}"\nVESSELSTACK_DATA="{self.data}"\nVESSELSTACK_ROOT="{self.vroot}"\n'
                  + AGENT_STUBS + 'COMPOSE=(docker)\nusage() { echo usage >&2; }\n' + REGION + "\n" + body + "\n")
        return subprocess.run([BASH, "-c", script], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              env={**self.env, **(env or {})}, timeout=120)

    def docker_calls(self):
        return self.calls.read_text().splitlines()

    def world(self):
        """What the user owns: Home Assistant's directory and the install's config directory."""
        return {k: v for k, v in snapshot(self.base).items() if k.startswith(("data", "root"))}

    # --- apply -------------------------------------------------------------------------------
    def test_apply_adds_the_block_generates_files_checks_and_restarts(self):
        proc = self.sh("ha_setup_command apply --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Battery banks · ", (self.ha / render.DASHBOARD_FILE).read_text())
        self.assertEqual(self.config.read_text(), USER_CONFIG + PKG_BLOCK)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o644)
        for rel in (render.PACKAGE_FILE, render.DASHBOARD_FILE, render.TEMPLATE_FILE):
            self.assertTrue((self.ha / rel).is_file(), rel)
        calls = self.docker_calls()
        check = [i for i, c in enumerate(calls) if "check_config" in c]
        restart = [i for i, c in enumerate(calls) if "restart homeassistant" in c]
        self.assertTrue(check and restart and check[0] < restart[0])
        self.assertTrue((self.vroot / "config/ha-setup.json").is_file())
        self.assertFalse((self.sysroot / "var/lib/vesselstack/ha-setup-backup/pending").exists())
        self.assertIn("applied", proc.stdout)

    def test_a_second_apply_is_a_no_op_for_configuration_yaml_and_does_not_restart(self):
        self.sh("ha_setup_apply --yes")
        before, calls = self.world(), len(self.docker_calls())
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        after = self.world()
        for snap in (before, after):
            snap.pop("root/config/ha-setup.json")   # only its timestamp differs
        self.assertEqual(after, before)
        again = self.docker_calls()[calls:]
        self.assertFalse(any("restart" in c for c in again))
        self.assertLessEqual(sum("check_config" in c for c in again), 1)   # only the baseline taken before staging

    def test_a_users_own_homeassistant_section_is_left_byte_identical(self):
        own = "homeassistant:\n  name: Mine\n  unit_system: metric\n\ndefault_config:\n"
        self.config.write_text(own)
        before = self.world()
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(self.world(), before)
        self.assertEqual(self.config.read_bytes(), own.encode())
        self.assertIn("packages: !include_dir_named vesselstack/packages", proc.stderr)
        self.assertIn("NO change", proc.stderr)
        self.assertFalse(any("restart" in c for c in self.docker_calls()))

    def test_a_package_line_the_user_added_is_respected(self):
        own = "homeassistant:\n  packages: !include_dir_named vesselstack/packages\n"
        self.config.write_text(own)
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.config.read_text(), own)
        self.assertTrue((self.ha / render.PACKAGE_FILE).is_file())
        self.assertTrue(any("check_config" in c for c in self.docker_calls()))

    def test_check_config_rejection_restores_everything(self):
        before = self.world()
        (self.base / "check-fails").write_text("")
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.world(), before)
        self.assertIn("rejected", proc.stderr)
        self.assertIn("Invalid config", proc.stderr)
        self.assertFalse(any("restart" in c for c in self.docker_calls()))
        self.assertFalse((self.sysroot / "var/lib/vesselstack/ha-setup-backup/pending").exists())

    def test_rejection_of_a_later_change_restores_the_first_generation(self):
        self.sh("ha_setup_apply --yes")
        before = self.world()
        (self.base / "check-fails").write_text("")
        proc = self.sh("ha_setup_apply --yes", env={"BOAT_UNITS": "metric"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.world(), before)

    def test_apply_refuses_when_home_assistant_is_not_running(self):
        before = self.world()
        proc = self.sh("ha_setup_apply --yes", env={"DOCKER_RUNNING": "0"})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not running", proc.stderr)
        self.assertEqual(self.world(), before)

    def test_no_restart_flag_and_a_failed_restart(self):
        proc = self.sh("ha_setup_apply --yes --no-restart")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("docker restart vesselstack-homeassistant", proc.stdout)
        self.assertFalse(any("restart homeassistant" in c for c in self.docker_calls()))
        self.sh("ha_setup_remove --yes --no-restart")
        (self.base / "restart-fails").write_text("")
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 1)
        self.assertTrue((self.vroot / "config/ha-setup.json").is_file())   # the files passed check_config and are recorded

    def test_a_missing_configuration_yaml_is_created_like_home_assistant_does(self):
        self.config.unlink()
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = self.config.read_text()
        self.assertTrue(text.startswith("# Loads default set of integrations. Do not remove.\ndefault_config:\n"))
        self.assertIn("# END VESSELSTACK MANAGED packages", text)
        for name in ("automations.yaml", "scripts.yaml", "scenes.yaml"):
            self.assertTrue((self.ha / name).exists())

    def test_an_outdated_block_is_replaced_and_the_rest_kept(self):
        old = PKG_BLOCK.replace("vesselstack/packages", "somewhere/else")
        self.config.write_text("before: 1\n" + old + "after: 2\n")
        self.assertEqual(self.sh("ha_pkg_plan").stdout, "replace")
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = self.config.read_text()
        self.assertTrue(text.startswith("before: 1\n") and "after: 2\n" in text)
        self.assertNotIn("somewhere/else", text)
        self.assertEqual(text.count("BEGIN VESSELSTACK MANAGED packages"), 1)

    def test_controller_entry_point_previews_away_without_writing(self):
        # Simulate the installed controller’s root check only inside the fixture PATH.
        identity = self.base / "bin/id"
        identity.write_text("#!/bin/sh\necho 0\n")
        identity.chmod(0o755)
        settings = self.vroot / "config/vesselstack.env"
        settings.write_text(f'VESSELSTACK_ROOT="{self.vroot}"\nVESSELSTACK_DATA="{self.data}"\n'
                            f'SIGNALK_URL="{self.signalk.url}"\nBOAT_UNITS=metric\n')
        before = self.world()
        proc = subprocess.run([BASH, str(ROOT / "scripts/vesselstackctl"), "ha-setup", "plan", "--json"],
                              env=dict(self.env, VESSELSTACK_SYSTEM_ROOT=str(self.sysroot),
                                       VESSELSTACK_ROOT=str(self.vroot), VESSELSTACK_ENV=str(settings)),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["dashboard"]["views"],
                         ["Boat", "Underway", "Energy & comfort", "Check before leaving", "System"])
        self.assertEqual(self.world(), before)

    def test_plan_and_status_write_nothing(self):
        for applied in (False, True):
            if applied:
                self.sh("ha_setup_apply --yes")
            for body in ("ha_setup_plan", "ha_setup_plan --json", "ha_setup_status", "ha_setup_command", "ha_setup_command plan"):
                before = {k: v for k, v in snapshot(self.base).items() if k not in ("calls", "shpid", "ncheck")}
                proc = self.sh(body)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual({k: v for k, v in snapshot(self.base).items() if k not in ("calls", "shpid", "ncheck")}, before, body)

    def test_usage_errors(self):
        for body in ("ha_setup_command bogus", "ha_setup_apply --bogus", "ha_setup_remove --bogus", "ha_setup_command status extra"):
            self.assertEqual(self.sh(body).returncode, 2, body)

    # --- remove ------------------------------------------------------------------------------
    def test_remove_returns_to_the_prior_state(self):
        before = self.world()
        self.sh("ha_setup_apply --yes")
        proc = self.sh("ha_setup_remove --yes --purge")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.world(), before)
        self.assertEqual(self.config.read_text(), USER_CONFIG)
        self.assertIn("restart homeassistant", self.docker_calls()[-1])


    def test_remove_keeps_edited_files_and_lists_them(self):
        self.sh("ha_setup_apply --yes")
        (self.ha / render.DASHBOARD_FILE).write_text("# mine\n")
        proc = self.sh("ha_setup_remove --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.config.read_text(), USER_CONFIG)
        self.assertIn("Kept vesselstack/dashboard.yaml", proc.stdout)
        self.assertEqual((self.ha / render.DASHBOARD_FILE).read_text(), "# mine\n")
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())
        self.assertTrue((self.vroot / "config/ha-setup.json").is_file())   # saved labels survive a plain remove
        self.assertIn("saved equipment labels were kept", proc.stdout)

    def test_remove_with_a_rejected_configuration_restores_the_block_and_keeps_the_files(self):
        self.sh("ha_setup_apply --yes")
        before = self.world()
        (self.base / "check-fails").write_text("")
        proc = self.sh("ha_setup_remove --yes")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.world(), before)

    def test_remove_never_touches_the_http_block(self):
        self.config.write_text(USER_CONFIG + HTTP_BLOCK)
        self.sh("ha_setup_apply --yes")
        self.assertIn(HTTP_BLOCK, self.config.read_text())
        self.sh("ha_setup_remove --yes")
        self.assertEqual(self.config.read_text(), USER_CONFIG + HTTP_BLOCK)

    def test_remove_does_not_edit_a_configuration_without_our_block(self):
        self.sh("ha_setup_apply --yes")
        own = "homeassistant:\n  name: Mine\n"
        self.config.write_text(own)
        proc = self.sh("ha_setup_remove --yes")
        self.assertEqual(self.config.read_bytes(), own.encode())
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_an_interrupt_before_the_commit_restores_everything(self):
        (self.base / "kill-on-check").write_text("")
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 130, proc.stderr)
        self.assertIn("Interrupted", proc.stderr)
        self.assertEqual(self.config.read_text(), USER_CONFIG)
        self.assertFalse((self.vroot / "config/ha-setup.json").exists())
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())
        self.assertFalse((self.sysroot / "var/lib/vesselstack/ha-setup-backup/pending").exists())
        self.assertFalse(any("restart homeassistant" in c for c in self.docker_calls()))

    def test_the_commit_happens_before_the_restart(self):
        wrapper = self.base / "bin/restart-order"
        proc = self.sh("ha_setup_restart() { test -f \"$VESSELSTACK_ROOT/config/ha-setup.json\" && echo COMMITTED-BEFORE-RESTART; }\nha_setup_apply --yes")
        self.assertIn("COMMITTED-BEFORE-RESTART", proc.stdout, proc.stderr)
        del wrapper

    def test_remove_rolls_an_unfinished_apply_back_first_and_keeps_edits(self):
        self.assertEqual(self.sh("ha_setup_tool stage --yes --block-plan none").returncode, 0)
        self.assertTrue((self.sysroot / "var/lib/vesselstack/ha-setup-backup/pending").is_dir())
        (self.ha / render.DASHBOARD_FILE).write_text("# mine\n")
        proc = self.sh("ha_setup_remove --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("rolling its files back first", proc.stdout)
        self.assertFalse((self.sysroot / "var/lib/vesselstack/ha-setup-backup/pending").exists())
        self.assertEqual((self.ha / render.DASHBOARD_FILE).read_text(), "# mine\n")
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())

    def test_status_and_doctor_warn_when_an_apply_is_pending(self):
        self.sh("ha_setup_tool stage --yes --block-plan none")
        status = self.sh("ha_setup_status")
        self.assertIn("did not finish", status.stdout)
        doctor = self.sh("check_ha_setup")
        self.assertIn("did not finish", doctor.stderr)
        self.assertIn("ha-setup apply", doctor.stderr)

    def test_remove_strips_our_block_next_to_the_users_own_section(self):
        self.sh("ha_setup_apply --yes")
        own = "homeassistant:\n  name: Mine\n"
        self.config.write_text(self.config.read_text() + own)
        self.assertEqual(self.sh("ha_pkg_state").stdout, "conflict+managed")
        proc = self.sh("ha_setup_remove --yes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.config.read_text(), USER_CONFIG + own)

    def test_conflict_help_shows_the_form_for_a_users_own_packages_key(self):
        self.config.write_text("homeassistant:\n  name: Mine\n")
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 3)
        self.assertIn("vesselstack: !include vesselstack/packages/" + Path(render.PACKAGE_FILE).name, proc.stderr)
        self.assertNotIn("rejects", proc.stderr)
        self.assertIn("silently override", proc.stderr)

    def test_remove_asks_before_removing_and_refuses_without_a_terminal(self):
        self.sh("ha_setup_apply --yes")
        proc = self.sh("ha_setup_remove")
        self.assertEqual(proc.returncode, 1)
        self.assertTrue((self.ha / render.PACKAGE_FILE).exists())
        self.assertIn("packages: !include_dir_named", self.config.read_text())

    def test_a_changed_token_restarts_home_assistant_and_an_unchanged_one_does_not(self):
        self.env["SIGNALK_READ_TOKEN"] = "first-token-0123456789"
        self.assertEqual(self.sh("ha_setup_apply --yes").returncode, 0)
        body = (SYNC_FN + RESTART_FN + 'nodered_ready() { return 1; }\nsystemctl() { return 1; }\n'
                'ha_setup_sync_secret "$1"\nsignalk_token_restart\n')
        before = len([c for c in self.docker_calls() if "restart homeassistant" in c])
        proc = self.sh('set +e\n' + body.replace('"$1"', '"second-token-9876543210"'))
        restarts = [c for c in self.docker_calls() if "restart homeassistant" in c]
        self.assertEqual(len(restarts), before + 1, proc.stderr)
        self.assertIn("new Signal K token", proc.stdout)
        proc = self.sh('set +e\n' + body.replace('"$1"', '"second-token-9876543210"'))
        self.assertEqual(len([c for c in self.docker_calls() if "restart homeassistant" in c]), before + 1, proc.stderr)
        self.assertNotIn("Updated", proc.stdout)

    # --- the http block keeps working next to it ---------------------------------------------------
    def test_http_state_is_unchanged_and_ignores_the_packages_block(self):
        cases = {
            "": "none",
            "default_config:\n": "none",
            "http:\n  server_port: 8123\n": "conflict",
            HTTP_BLOCK: "managed:127.0.0.1",
            HTTP_BLOCK.replace("127.0.0.1", '"127.0.0.2"'): "managed:127.0.0.2",
            HTTP_BLOCK.replace("# END VESSELSTACK MANAGED http bind\n", ""): "broken",
            "# END VESSELSTACK MANAGED http bind\n": "broken",
        }
        for text, want in cases.items():
            for extra in ("", PKG_BLOCK):
                self.config.write_text(text + extra)
                self.assertEqual(self.sh("ha_http_state").stdout, want, text + extra)
        for text, want in ((HTTP_BLOCK.replace("\n", "\r\n"), "conflict"),
                           (HTTP_BLOCK + PKG_BLOCK[:-len("# END VESSELSTACK MANAGED packages\n")], "managed:127.0.0.1")):
            self.config.write_bytes(text.encode())
            self.assertEqual(self.sh("ha_http_state").stdout, want, text)
        self.config.write_text(HTTP_BLOCK + PKG_BLOCK)
        proc = self.sh("ha_http_command status", env={"HOMEASSISTANT_BIND_ADDRESS": "127.0.0.1"})
        self.assertEqual(proc.stdout, "HOMEASSISTANT_BIND_ADDRESS=127.0.0.1\nconfiguration.yaml: managed:127.0.0.1\n")

    def test_packages_state_skips_every_managed_block(self):
        cases = {
            USER_CONFIG: "none", USER_CONFIG + PKG_BLOCK: "managed", USER_CONFIG + HTTP_BLOCK: "none",
            HTTP_BLOCK + PKG_BLOCK: "managed", "homeassistant:\n  name: x\n": "conflict",
            PKG_BLOCK + "homeassistant:\n  name: x\n": "conflict+managed",
            '"homeassistant":\n  name: x\n': "conflict", "'homeassistant' :\n  name: x\n": "conflict",
            "homeassistant:\n  packages:\n    vesselstack: !include vesselstack/packages/boat.yaml\n": "manual",
            "homeassistant:\n  # vesselstack/packages is not wired here\n": "conflict",
            "homeassistant:\n  packages: !include_dir_named vesselstack/packages\n": "manual",
            PKG_BLOCK[:-len("# END VESSELSTACK MANAGED packages\n")]: "broken",
        }
        for text, want in cases.items():
            self.config.write_text(text)
            self.assertEqual(self.sh("ha_pkg_state").stdout, want, text)

    def test_http_apply_adds_and_removes_only_its_own_block(self):
        self.config.write_text(USER_CONFIG + PKG_BLOCK)
        proc = self.sh("ha_http_apply 127.0.0.1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.config.read_text(), USER_CONFIG + PKG_BLOCK + HTTP_BLOCK)
        self.assertEqual(self.sh("ha_http_apply 0.0.0.0").returncode, 0)
        self.assertEqual(self.config.read_text(), USER_CONFIG + PKG_BLOCK)

    def test_http_conflict_message_is_unchanged(self):
        self.config.write_text("http:\n  server_port: 8123\n")
        proc = self.sh("ha_http_apply 127.0.0.1")
        self.assertEqual(proc.returncode, 3)
        self.assertIn("already has its own top-level 'http:' section", proc.stderr)
        self.assertIn("server_host: 127.0.0.1", proc.stderr)
        self.assertEqual(self.config.read_text(), "http:\n  server_port: 8123\n")

    def test_unsafe_configuration_files_are_refused(self):
        outside = self.base / "outside.yaml"
        outside.write_text("keep: 1\n")
        self.config.unlink()
        self.config.symlink_to(outside)
        before = self.world()
        proc = self.sh("ha_setup_apply --yes")
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(outside.read_text(), "keep: 1\n")
        self.assertEqual(self.world(), before)

    # --- lock exemption, doctor, token -------------------------------------------------------------
    def test_lifecycle_lock_exemption(self):
        for args, exempt in ((("ha-setup",), True), (("ha-setup", "status"), True), (("ha-setup", "plan"), True),
                             (("ha-setup", "plan", "--json"), True), (("ha-setup", "apply"), False),
                             (("ha-setup", "remove"), False), (("ha-http", "status"), True), (("ha-http", "sync"), False)):
            proc = subprocess.run([BASH, "-c", LOCK_FN + '\ncommand_needs_lifecycle_lock "$@"', "x", *args])
            self.assertEqual(proc.returncode == 1, exempt, args)

    def test_doctor_check_warns_when_units_changed_and_is_quiet_otherwise(self):
        self.assertEqual(self.sh("check_ha_setup").stdout, "")   # nothing generated: nothing to say
        self.sh("ha_setup_apply --yes")
        self.assertIn("OK   Home Assistant starter setup", self.sh("check_ha_setup").stdout)
        loud = self.sh("check_ha_setup", env={"BOAT_UNITS": "metric"})
        self.assertIn("WARN Home Assistant starter setup: BOAT_UNITS is metric", loud.stderr)
        self.assertIn("Fix: sudo vesselstackctl ha-setup apply", loud.stderr)
        self.config.write_text(USER_CONFIG)
        self.assertIn("no longer includes the VesselStack packages", self.sh("check_ha_setup").stderr)

    def test_token_changes_reach_the_secrets_file_without_argv_exposure(self):
        self.env["SIGNALK_READ_TOKEN"] = "first-token-0123456789"
        self.assertEqual(self.sh("ha_setup_apply --yes").returncode, 0)
        secrets_file = self.ha / render.SECRETS_FILE
        self.assertIn("first-token-0123456789", secrets_file.read_text())
        log = self.base / "argv.log"
        wrapper = self.base / "bin/python3"
        wrapper.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexec {sys.executable} "$@"\n')
        wrapper.chmod(0o755)
        script = (f'set -euo pipefail\nVESSELSTACK_ROOT="{self.vroot}"\nVESSELSTACK_DATA="{self.data}"\nSYSTEM_ROOT="{self.sysroot}"\n'
                  + SYNC_FN + '\nha_setup_sync_secret "second-token-9876543210"\n')
        proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("second-token-9876543210", secrets_file.read_text())
        self.assertNotIn("second-token", log.read_text())
        self.assertIn("sync-secret", log.read_text())
        (self.vroot / "config/ha-setup.json").unlink()   # nothing generated: nothing happens and nothing fails
        proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0)

    def test_no_bash_4_only_syntax_in_the_new_shell(self):
        self.assertEqual(subprocess.run([BASH, "-n", str(ROOT / "scripts/vesselstackctl")]).returncode, 0)
        for banned in (r"\$\{[A-Za-z_]+,,\}", r"declare -A", r"\bmapfile\b", r"\[\[ -v "):
            self.assertIsNone(re.search(banned, REGION), banned)



class PendingJournalTests(Base):
    """An unfinished apply is rolled back only where the files are still what it wrote."""

    def test_an_edit_made_after_an_interrupted_apply_is_kept_and_copied(self):
        before = world(self.base)
        self.assertEqual(self.stage()[0], 0)
        dashboard = self.ha / render.DASHBOARD_FILE
        dashboard.write_text("# edited after the interrupted apply\n")
        code, out, err = self.run_tool("rollback")
        self.assertEqual(code, 0, err)
        self.assertEqual(dashboard.read_text(), "# edited after the interrupted apply\n")
        self.assertIn("vesselstack/dashboard.yaml", out)
        copies = list(self.backup.glob("edited-*/*dashboard.yaml"))
        self.assertEqual([c.read_text() for c in copies], ["# edited after the interrupted apply\n"])
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())   # the untouched ones are rolled back
        self.assertFalse((self.backup / "pending").exists())
        self.assertFalse((self.root / "config/ha-setup.json").exists())
        dashboard.unlink()
        for path in sorted(self.ha.rglob("*"), reverse=True):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        self.assertEqual(world(self.base), before)

    def test_a_file_deleted_after_an_interrupted_apply_does_not_wedge_the_rollback(self):
        self.apply()
        self.env["BOAT_UNITS"] = "metric"
        self.stage()   # updates the package file
        (self.ha / render.PACKAGE_FILE).unlink()
        code, out, err = self.run_tool("rollback")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.backup / "pending").exists())
        self.assertFalse((self.ha / render.PACKAGE_FILE).exists())
        self.assertIn("you deleted it", out)
        self.assertEqual(self.stage()[0], 0)

    def test_the_next_stage_also_keeps_such_an_edit(self):
        self.stage()
        package = self.ha / render.PACKAGE_FILE
        package.write_text("# mine\n")
        code, out, err, values = self.stage()
        self.assertEqual(code, 0, err)
        self.assertIn("rolled back first", out)
        self.assertIn("Kept vesselstack/packages/boat.yaml", out)
        self.assertEqual(self.run_tool("commit")[0], 0)
        self.assertEqual(package.read_text(), "# mine\n")

    def test_only_the_newest_five_edited_copies_are_kept(self):
        self.backup.mkdir(parents=True, mode=0o700)
        for n in range(8):
            folder = self.backup / f"edited-2026010{n}T000000Z"
            folder.mkdir(mode=0o700)
            (folder / "x").write_text("x")
        self.stage()
        self.apply("--force")   # nothing edited: no new copies, but prune never runs on an empty todo
        self.stage()
        dashboard = self.ha / render.DASHBOARD_FILE
        dashboard.write_text("# edit\n")
        self.run_tool("rollback")
        self.assertLessEqual(len(list(self.backup.glob("edited-*"))), 5)

    def test_status_and_check_warn_about_a_pending_apply(self):
        self.stage()
        for command in ("status", "check"):
            code, out, err = self.run_tool(command)
            self.assertIn("did not finish", out + err, command)
            self.assertIn("sudo vesselstackctl ha-setup apply", out + err, command)

    def test_corrupt_saved_answers_give_a_clean_error(self):
        self.apply()
        path = self.root / "config/ha-setup.json"
        state = json.loads(path.read_text())
        state["answers"] = {"engines": "port"}
        path.write_text(json.dumps(state))
        code, out, err = self.run_tool("plan")
        self.assertEqual(code, 1)
        self.assertIn("saved answers", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
