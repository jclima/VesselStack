#!/usr/bin/env python3
"""Settings and providers for the agent slice.  All keys are fictional."""
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "boat-chat"))
import app
from common import config_registry, setting_choices

NEW_PROVIDERS = ("anthropic", "xai", "openrouter")
NEW_SECRETS = ("ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY")


class Isolated(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env_file = Path(folder.name) / "boat-chat.env"
        environment = mock.patch.dict(os.environ, {"BOAT_CHAT_STATE_DIR": folder.name})
        environment.start()
        self.addCleanup(environment.stop)
        for key in app.SETTING_KEYS:
            os.environ.pop(key, None)
        patcher = mock.patch.object(app, "ENV_CONFIG", self.env_file)
        patcher.start()
        self.addCleanup(patcher.stop)


class AgentSettingsTests(Isolated):
    def test_provider_lists_agree(self):
        expected = tuple(app.PROVIDER_OPTIONS)
        for name in NEW_PROVIDERS:
            self.assertIn(name, expected)
            self.assertIn(name, app.STATIC_MODEL_SUGGESTIONS)
        self.assertEqual(expected, config_registry.SETTINGS["BOAT_CHAT_PROVIDER"].enum)
        panel = (ROOT / "control-panel/app.py").read_text()
        for key, prefix in (("BOAT_CHAT_PROVIDER", []), ("BOAT_CHAT_FALLBACK_PROVIDER", [""])):
            line = next(item for item in panel.splitlines() if item.strip().startswith(f'field("{key}"'))
            choices = json.loads(re.search(r"choices=(\[[^\]]*\])", line).group(1))
            self.assertEqual(prefix + list(expected), choices, key)

    def test_new_secrets_are_masked_and_blank_keeps_the_saved_value(self):
        for key in NEW_SECRETS:
            with self.subTest(key=key):
                self.assertIn(key, app.SETTING_KEYS)
                self.assertIn(key, app.SECRET_SETTING_KEYS)
                app.update_settings({key: "example-key-value"})
                public = app.update_settings({key: ""})
                self.assertTrue(public["secrets"][key])
                self.assertNotIn(key, public["settings"])
                self.assertEqual("example-key-value", app.setting_value(key))
                self.assertNotIn("example-key-value", json.dumps(public))

    def test_agent_tools_setting_is_validated(self):
        self.assertEqual("off", config_registry.SETTINGS["BOAT_CHAT_AGENT_TOOLS"].default)
        for value in ("off", "read", "propose"):
            app.validate_settings_update({"BOAT_CHAT_AGENT_TOOLS": value})
        for value in ("2", "6"):
            app.validate_settings_update({"BOAT_CHAT_AGENT_MAX_STEPS": value})
        for key, value in (("BOAT_CHAT_AGENT_TOOLS", "write"), ("BOAT_CHAT_AGENT_MAX_STEPS", "0"), ("BOAT_CHAT_AGENT_MAX_STEPS", "1"),
                           ("BOAT_CHAT_AGENT_MAX_STEPS", "7"), ("BOAT_CHAT_AGENT_MAX_STEPS", "two")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                app.validate_settings_update({key: value})
            with self.assertRaises(ValueError):
                config_registry.validate_value(key, value)

    def test_existing_default_models_are_unchanged(self):
        self.assertEqual("gpt-5.5", app.resolved_model("openai", None))
        self.assertEqual("alibaba/qwen3.5-flash", app.resolved_model("vercel", ""))
        self.assertEqual("gemini-2.5-flash", app.resolved_model("google", None))
        self.assertEqual("llama3.2", app.resolved_model("ollama", None))
        self.assertEqual("claude-sonnet-5-6", app.resolved_model("anthropic", None))
        self.assertEqual("grok-4.7", app.resolved_model("xai", None))
        self.assertEqual("anthropic/claude-sonnet-5.6", app.resolved_model("openrouter", None))

    def test_new_provider_keys_do_not_change_an_existing_choice(self):
        os.environ["ANTHROPIC_API_KEY"] = "example-key"
        os.environ["OPENAI_API_KEY"] = "example-key"
        self.assertEqual("openai", app.configured_provider())
        del os.environ["OPENAI_API_KEY"]
        self.assertEqual("anthropic", app.configured_provider())

    def test_catalogue_models_are_suggested(self):
        catalog = json.loads((ROOT / "boat-chat/model_catalog.json").read_text())
        for item in catalog["models"]:
            self.assertIn(item["id"], app.STATIC_MODEL_SUGGESTIONS[item["gateway"]])
        self.assertEqual(app.STATIC_MODEL_SUGGESTIONS, setting_choices.MODEL_SUGGESTIONS)

    def test_compatible_call_retries_once_without_temperature(self):
        sent = []

        def post(url, payload, **options):
            sent.append(dict(payload))
            if "temperature" in payload:
                raise urllib.error.HTTPError(url, 400, "bad", {}, io.BytesIO(b"temperature is not supported"))
            return {"choices": [{"message": {"content": "Example answer."}}]}

        with mock.patch.object(app, "http_post_json", side_effect=post):
            answer = app.call_openai_compatible("hi", {}, provider_name="Example", base_url="https://model.example.test/v1",
                                                api_key="example-key", model="example-model", raise_on_error=True)
        self.assertEqual("Example answer.", answer)
        self.assertEqual([0.2, None], [item.get("temperature") for item in sent])
        with mock.patch.object(app, "http_post_json",
                               side_effect=urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"no"))) as failing:
            with self.assertRaises(app.ModelCallError):
                app.call_openai_compatible("hi", {}, provider_name="Example", base_url="https://model.example.test/v1",
                                           api_key="example-key", model="example-model", raise_on_error=True)
        self.assertEqual(2, failing.call_count)

    def test_xai_and_openrouter_use_their_fixed_addresses(self):
        for provider, key, base in (("xai", "XAI_API_KEY", "https://api.grok.com/v1"),
                                    ("openrouter", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1")):
            with self.subTest(provider=provider), mock.patch.dict(os.environ, {key: "example-key"}), \
                    mock.patch.object(app, "http_post_json",
                                      return_value={"choices": [{"message": {"content": "ok"}}]}) as post:
                self.assertEqual("ok", app.call_provider(provider, "hi", {}, raise_on_error=True))
                self.assertEqual(base + "/chat/completions", post.call_args.args[0])
                self.assertTrue(post.call_args.kwargs["refuse_redirects"])

    def test_anthropic_answer_only_sends_no_tools(self):
        os.environ["ANTHROPIC_API_KEY"] = "example-key"
        reply = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Example answer."}],
                 "usage": {"input_tokens": 1, "output_tokens": 1}}
        with mock.patch.object(app, "http_post_json", return_value=reply) as post:
            self.assertEqual("Example answer.", app.call_provider("anthropic", "hi", {}, raise_on_error=True))
        url, payload = post.call_args.args[:2]
        self.assertEqual("https://api.anthropic.com/v1/messages", url)
        self.assertNotIn("tools", payload)
        self.assertNotIn("tool_choice", payload)
        self.assertNotIn("temperature", payload)
        self.assertEqual(4096, payload["max_tokens"])
        self.assertEqual("claude-sonnet-5-6", payload["model"])
        self.assertTrue(post.call_args.kwargs["refuse_redirects"])

    def test_anthropic_without_a_key_says_so(self):
        with mock.patch.object(app, "http_post_json") as post, self.assertRaises(app.ModelCallError):
            app.call_provider("anthropic", "hi", {}, raise_on_error=True)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
