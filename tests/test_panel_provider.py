from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_panel_provider", ROOT / "control-panel" / "app.py")
assert spec and spec.loader
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class ProviderPanelTests(unittest.TestCase):
    def check(self, updates, *, chat=None, vessel=None):
        problems = {}
        panel.validate_provider_updates(updates, vessel or {}, chat or {}, problems)
        return problems

    def test_provider_fields_are_in_owner_facing_ai_section(self):
        fields = {item["key"]: item for item in panel.FIELDS}
        for key in ("BOAT_CHAT_PROVIDER", "BOAT_CHAT_MODEL", "BOAT_CHAT_FALLBACK_PROVIDER", "BOAT_CHAT_FALLBACK_MODEL",
                    "OLLAMA_HOST", "BOAT_CHAT_BASE_URL", "OPENAI_API_KEY", "AI_GATEWAY_API_KEY", "BOAT_CHAT_API_KEY",
                    "AWS_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT"):
            self.assertEqual(fields[key]["section"], panel.SEC_AI)
        self.assertFalse(next(section for section in panel.SECTIONS if section["name"] == panel.SEC_AI)["advanced"])

    def test_compatible_provider_requires_explicit_model_key_and_endpoint(self):
        errors = self.check({"BOAT_CHAT_PROVIDER": "openai_compatible"})
        self.assertIn("BOAT_CHAT_MODEL", errors)
        self.assertIn("BOAT_CHAT_API_KEY", errors)
        self.assertIn("BOAT_CHAT_BASE_URL", errors)

        valid = self.check({"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "boat-model",
                            "BOAT_CHAT_API_KEY": "new-key", "BOAT_CHAT_BASE_URL": "https://provider.example/v1"})
        self.assertEqual(valid, {})

        cleared = self.check({"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "boat-model",
                              "BOAT_CHAT_API_KEY": None, "BOAT_CHAT_BASE_URL": "https://provider.example/v1"},
                             chat={"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "old",
                                   "BOAT_CHAT_API_KEY": "old", "BOAT_CHAT_BASE_URL": "https://provider.example/v1"})
        self.assertNotIn("BOAT_CHAT_API_KEY", cleared)

    def test_compatible_url_rejects_userinfo_query_fragment_and_non_loopback_http(self):
        base = {"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "m", "BOAT_CHAT_API_KEY": "k"}
        for url in ("https://user:" + "pass" + "@example.test/v1", "https://example.test/v1?x=1", "https://example.test/v1#frag", "http://boat.example/v1", "https://example.test:0/v1", "https://example.test:/v1", "https://example.test\\v1", "not-a-url"):
            errors = self.check({**base, "BOAT_CHAT_BASE_URL": url})
            self.assertIn("BOAT_CHAT_BASE_URL", errors, url)
        self.assertEqual(self.check({**base, "BOAT_CHAT_BASE_URL": "http://127.0.0.1:11434/v1"}), {})
        self.assertEqual(self.check({**base, "BOAT_CHAT_BASE_URL": "http://[::1]:11434/v1"}), {})

    def test_existing_provider_key_requires_a_fresh_key_when_destination_changes(self):
        old = {"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "m",
               "BOAT_CHAT_API_KEY": "old-key", "BOAT_CHAT_BASE_URL": "https://old.example/v1"}
        errors = self.check({"BOAT_CHAT_BASE_URL": "https://new.example/v1"}, chat=old)
        self.assertIn("BOAT_CHAT_API_KEY", errors)
        self.assertEqual(self.check({"BOAT_CHAT_BASE_URL": "https://new.example/v1", "BOAT_CHAT_API_KEY": "fresh"}, chat=old), {})
        inactive = {"BOAT_CHAT_PROVIDER": "openai", "BOAT_CHAT_BASE_URL": "https://old.example/v1", "BOAT_CHAT_API_KEY": "old-key"}
        self.assertIn("BOAT_CHAT_API_KEY", self.check({"BOAT_CHAT_BASE_URL": "https://new.example/v1"}, chat=inactive))
        self.assertEqual(self.check({"BOAT_CHAT_BASE_URL": "https://new.example/v1", "BOAT_CHAT_API_KEY": None}, chat=inactive), {})

    def test_boat_chat_override_is_part_of_effective_state_and_unreadable_override_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            override = Path(folder) / "boat-chat.env"
            override.write_text("BOAT_CHAT_PROVIDER=openai_compatible\nBOAT_CHAT_MODEL=m\nBOAT_CHAT_BASE_URL=https://old.example/v1\nBOAT_CHAT_API_KEY=old\n", encoding="utf-8")
            with mock.patch.dict(panel.os.environ, {"BOAT_CHAT_ENV": str(override)}):
                errors = self.check({"BOAT_CHAT_BASE_URL": "https://new.example/v1"}, vessel={"VESSELSTACK_DATA": folder})
                self.assertIn("BOAT_CHAT_API_KEY", errors)
            override.unlink()
            override.symlink_to(Path(folder) / "missing-target")
            with mock.patch.dict(panel.os.environ, {"BOAT_CHAT_ENV": str(override)}):
                with self.assertRaises(ValueError):
                    self.check({"BOAT_CHAT_PROVIDER": "openai_compatible"}, vessel={"VESSELSTACK_DATA": folder})
            override.unlink()
            with mock.patch.dict(panel.os.environ, {"BOAT_CHAT_ENV": str(override)}):
                self.assertEqual(self.check({"BOAT_CHAT_PROVIDER": "openai_compatible", "BOAT_CHAT_MODEL": "m",
                                             "BOAT_CHAT_API_KEY": "key", "BOAT_CHAT_BASE_URL": "https://provider.example/v1"},
                                            vessel={"VESSELSTACK_DATA": folder}), {})

    def test_provider_edits_require_loopback_or_trusted_gateway(self):
        handler = object.__new__(panel.ControlPanelHandler)
        handler.client_address = ("192.0.2.50", 1234)
        with mock.patch.object(panel.gateway, "configuration", return_value=None), mock.patch.object(panel.gateway, "trusted", return_value=False):
            self.assertFalse(handler.provider_edit_allowed({"BOAT_CHAT_BASE_URL": "https://provider.example/v1"}))
        handler.client_address = ("127.0.0.1", 1234)
        self.assertTrue(handler.provider_edit_allowed({"BOAT_CHAT_BASE_URL": "https://provider.example/v1"}))
        handler.client_address = ("192.0.2.50", 1234)
        with mock.patch.object(panel.gateway, "configuration", return_value={}), mock.patch.object(panel.gateway, "trusted", return_value=True):
            self.assertTrue(handler.provider_edit_allowed({"BOAT_CHAT_BASE_URL": "https://provider.example/v1"}))
        self.assertTrue(handler.provider_edit_allowed({"BOAT_NAME": "Sea Glass"}))


if __name__ == "__main__":
    unittest.main()
