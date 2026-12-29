#!/usr/bin/env python3
"""claude_cli always runs bare and never with a subscription login.  Keys here are fictional."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app

KEY = "example-anthropic-key-not-real"
CLOUDS = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


class ClaudeCliTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in (*CLOUDS, "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)
        self.settings = {}
        self.result = subprocess.CompletedProcess([], 0, json.dumps({"result": "ok"}), "")
        for patcher in (
            mock.patch.object(app, "ENV_CONFIG", Path(folder.name) / "boat-chat.env"),
            mock.patch.object(app, "setting_value", lambda key, default=None:
                              self.settings.get(key, os.environ.get(key, default))),
            mock.patch.object(app, "build_cli_prompt", return_value="prompt"),
            mock.patch.object(app.subprocess, "run", side_effect=lambda *a, **k: self.result),
        ):
            mocked = patcher.start()
            self.addCleanup(patcher.stop)
        self.run = mocked

    def call(self):
        return app.call_claude_cli("question", {}, raise_on_error=True)

    def test_bare_flag_is_present_with_every_setup(self):
        for name, value in (("ANTHROPIC_API_KEY", KEY), *((cloud, "1") for cloud in CLOUDS)):
            with self.subTest(setup=name), mock.patch.dict(os.environ, {name: value}):
                self.assertEqual("ok", self.call())
                self.assertEqual(["--bare", "-p"], self.run.call_args.args[0][1:3])

    def test_key_is_in_child_env_and_not_in_arguments(self):
        os.environ["ANTHROPIC_API_KEY"] = KEY
        os.environ["ANTHROPIC_AUTH_TOKEN"] = "example-bearer-token"
        os.environ["CLAUDE_CONFIG_DIR"] = "/example/logged-in"
        self.call()
        env = self.run.call_args.kwargs["env"]
        self.assertEqual(KEY, env["ANTHROPIC_API_KEY"])
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertEqual(self.run.call_args.kwargs["cwd"], env["CLAUDE_CONFIG_DIR"])
        self.assertNotIn(KEY, " ".join(self.run.call_args.args[0]))

    def test_key_from_settings_reaches_the_child(self):
        self.settings["ANTHROPIC_API_KEY"] = KEY
        self.call()
        self.assertEqual(KEY, self.run.call_args.kwargs["env"]["ANTHROPIC_API_KEY"])

    def test_a_saved_key_is_read_from_the_settings_file(self):
        mock.patch.stopall()
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "boat-chat.env"
            saved.write_text(f"ANTHROPIC_API_KEY={KEY}\n")
            with mock.patch.object(app, "ENV_CONFIG", saved), mock.patch.dict(os.environ):
                os.environ.pop("ANTHROPIC_API_KEY", None)
                self.assertEqual(KEY, app.setting_value("ANTHROPIC_API_KEY"))
                self.assertEqual("api_key", app.claude_cli_setup())

    def test_each_cloud_variable_starts_the_cli_without_a_key(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud), mock.patch.dict(os.environ, {cloud: "1", "CLAUDE_CONFIG_DIR": "/example/cloud"}):
                self.assertEqual("cloud", app.claude_cli_setup())
                self.call()
                env = self.run.call_args.kwargs["env"]
                self.assertEqual("1", env[cloud])
                self.assertEqual("/example/cloud", env["CLAUDE_CONFIG_DIR"])
                self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_no_setup_starts_no_process_and_names_both_options(self):
        cases = [{}, {"CLAUDE_CODE_OAUTH_TOKEN": "example-oauth"},
                 {"AWS_ACCESS_KEY_ID": "example", "GOOGLE_CLOUD_PROJECT": "example"},
                 *({cloud: off} for cloud in CLOUDS for off in ("", "0", "false", "no", "off"))]
        for extra in cases:
            with self.subTest(extra=extra), mock.patch.dict(os.environ, extra):
                self.settings = {"AWS_ACCESS_KEY_ID": "example", "CLAUDE_CODE_USE_BEDROCK": "1"}
                with self.assertRaises(app.ModelSetupError) as raised:
                    self.call()
                for words in ("ANTHROPIC_API_KEY", "Amazon Bedrock", "Google Cloud"):
                    self.assertIn(words, str(raised.exception))
        self.run.assert_not_called()

    def test_oauth_token_is_removed_from_child_env(self):
        for name, value in (("ANTHROPIC_API_KEY", KEY), ("CLAUDE_CODE_USE_BEDROCK", "1")):
            with self.subTest(setup=name), mock.patch.dict(os.environ, {name: value, "CLAUDE_CODE_OAUTH_TOKEN": "example-oauth"}):
                self.call()
                self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", self.run.call_args.kwargs["env"])

    def test_failed_cloud_run_is_not_retried(self):
        os.environ["CLAUDE_CODE_USE_VERTEX"] = "1"
        self.result = subprocess.CompletedProcess([], 1, "", "cloud credentials not found")
        with self.assertRaises(app.ModelCallError) as raised:
            self.call()
        self.assertNotIsInstance(raised.exception, app.ModelSetupError)
        self.assertEqual(1, self.run.call_count)

    def test_rejected_bare_is_not_retried_without_it(self):
        os.environ["ANTHROPIC_API_KEY"] = KEY
        self.result = subprocess.CompletedProcess([], 1, "", "error: unknown option '--bare'")
        with self.assertRaises(app.ModelSetupError) as raised:
            self.call()
        self.assertEqual(app.CLAUDE_CLI_BARE_MESSAGE, str(raised.exception))
        self.assertEqual(1, self.run.call_count)

    def test_setup_message_reaches_the_owner_when_no_fallback(self):
        self.settings = {"BOAT_CHAT_PROVIDER": "claude_cli"}
        answer = app.call_model("question", {})
        self.assertIsInstance(answer, app.ModelUnavailable)
        self.assertEqual(app.CLAUDE_CLI_SETUP_MESSAGE, answer)
        self.settings["BOAT_CHAT_FALLBACK_PROVIDER"] = "openai"
        self.assertEqual(app.CLAUDE_CLI_SETUP_MESSAGE, app.call_model("question", {}))


if __name__ == "__main__":
    unittest.main()
