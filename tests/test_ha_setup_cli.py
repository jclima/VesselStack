"""`vesselstackctl ha-setup`: the Python tool (plan, stage, commit, rollback, remove-files, sync-secret, status)."""
import contextlib
import io
import json
import os
import stat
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

    def test_plan_text_mentions_next_step(self):
        _, out, _ = self.run_tool("plan", "--block-plan", "conflict")
        self.assertIn("Engines [probe]: port \"Port\"", out)
        self.assertIn("sudo vesselstackctl ha-setup apply", out)
        self.assertIn("add the line shown by apply yourself", out)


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
        self.assertEqual(world(self.base), before)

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
        code, out, err = self.run_tool("remove-files", result=result)
        self.assertEqual(code, 0, err)
        self.assertEqual(world(self.base), before)
        self.assertIn("REMOVED=4", result.read_text())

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
        self.assertEqual(code, 0, err)
        secrets = self.ha / render.SECRETS_FILE
        self.assertIn("new-token-abcdefghij", secrets.read_text())
        self.assertNotIn(TOKEN, secrets.read_text())
        self.assertIn("docker restart", out)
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


class StatusTests(Base):
    token = TOKEN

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


if __name__ == "__main__":
    unittest.main()
