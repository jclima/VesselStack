from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))

import app  # noqa: E402


class ProviderBoundaryTests(unittest.TestCase):
    def test_compatible_call_validates_destination_and_refuses_redirects(self) -> None:
        response = {"choices": [{"message": {"content": "ok"}}]}
        with mock.patch.object(app, "http_post_json", return_value=response) as request:
            answer = app.call_openai_compatible(
                "hello", {}, provider_name="Compatible", base_url="https://provider.example/v1/",
                api_key="secret-key", model="test-model",
            )
        self.assertEqual(answer, "ok")
        self.assertEqual(request.call_args.args[0], "https://provider.example/v1/chat/completions")
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], "Bearer secret-key")
        self.assertTrue(request.call_args.kwargs["refuse_redirects"])
        self.assertFalse(request.call_args.kwargs["direct_local"])

        with mock.patch.object(app, "http_post_json", return_value=response) as local_request:
            app.call_openai_compatible(
                "hello", {}, provider_name="Compatible", base_url="http://127.0.0.1:9000/v1",
                api_key="secret-key", model="test-model",
            )
        self.assertTrue(local_request.call_args.kwargs["direct_local"])

    def test_compatible_url_rejects_credentials_query_fragment_and_non_loopback_http(self) -> None:
        for value in (
            "https://user:" + "password" + "@provider.example/v1",
            "https://provider.example/v1?token=secret",
            "https://provider.example/v1#fragment",
            "http://provider.example/v1",
            "https:///v1",
            "https://provider.example:bad/v1",
            "https://provider.example\\evil/v1",
            "https://provider.example@evil.example/v1",
            "http://dev.localhost/v1",
            "https://provider.example:/v1",
            "http://localhost./v1",
            "http://127.0.0.1./v1",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    app.validate_compatible_base_url(value)
        self.assertEqual(app.validate_compatible_base_url("http://127.0.0.1:9000/v1/"), "http://127.0.0.1:9000/v1")

    def test_vercel_ignores_custom_compatible_base_url(self) -> None:
        values = {
            "AI_GATEWAY_API_KEY": "gateway-key",
            "BOAT_CHAT_BASE_URL": "https://attacker.example/v1",
            "BOAT_CHAT_MODEL": "gateway-model",
        }
        with mock.patch.object(app, "setting_value", side_effect=lambda key, default=None: values.get(key, default)):
            with mock.patch.object(app, "call_openai_compatible", return_value="ok") as call:
                self.assertEqual(app._call_provider_unmetered("vercel", "hello", {}), "ok")
        self.assertEqual(call.call_args.kwargs["base_url"], "https://ai-gateway.vercel.sh/v1")
        self.assertEqual(call.call_args.kwargs["api_key"], "gateway-key")

    def test_compatible_failures_do_not_echo_body_key_or_exception(self) -> None:
        with mock.patch.object(
            app, "http_post_json", side_effect=RuntimeError("upstream body leaked secret-key")
        ):
            with self.assertRaises(app.ModelCallError) as raised:
                app.call_openai_compatible(
                    "hello", {}, provider_name="Compatible", base_url="https://provider.example/v1",
                    api_key="secret-key", model="test-model", raise_on_error=True,
                )
        self.assertEqual(str(raised.exception), "Compatible request failed.")
        self.assertNotIn("secret-key", str(raised.exception))
        self.assertNotIn("upstream body", str(raised.exception))

    def test_changing_endpoint_with_saved_key_requires_replace_or_clear(self) -> None:
        current = {"BOAT_CHAT_BASE_URL": "https://old.example/v1", "BOAT_CHAT_API_KEY": "saved-key"}
        with self.assertRaises(ValueError):
            app._guard_compatible_key_change(current, {"BOAT_CHAT_BASE_URL": "https://new.example/v1"})
        app._guard_compatible_key_change(
            current, {"BOAT_CHAT_BASE_URL": "https://new.example/v1", "BOAT_CHAT_API_KEY": "new-key"}
        )
        app._guard_compatible_key_change(
            current, {"BOAT_CHAT_BASE_URL": "https://new.example/v1", "BOAT_CHAT_API_KEY": None}
        )


if __name__ == "__main__":
    unittest.main()
