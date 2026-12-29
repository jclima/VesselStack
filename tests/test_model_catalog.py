#!/usr/bin/env python3
"""The single model list and price table, and how it is shipped."""
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
import agent_loop

CATALOG = ROOT / "boat-chat" / "model_catalog.json"
GATEWAYS = {"anthropic", "openai", "xai", "openrouter", "vercel"}


class ModelCatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(CATALOG.read_text())

    def entry(self, gateway, model):
        return agent_loop.catalog_entry(agent_loop.load_catalog(CATALOG), gateway, model)

    def test_schema_is_valid(self):
        c = self.catalog
        self.assertEqual((1, "2026-12-23", "USD per million tokens"),
                         (c["schema_version"], c["prices_as_of"], c["price_unit"]))
        self.assertEqual(GATEWAYS, set(c["gateways"]))
        for name, gateway in c["gateways"].items():
            self.assertEqual({"label", "adapter", "key_setting", "default_model"}, set(gateway))
            self.assertIn(gateway["adapter"], ("anthropic", "openai_chat", "openai_responses"))
            self.assertRegex(gateway["key_setting"], r"^[A-Z_]+_API_KEY$")
        self.assertEqual("openai_responses", c["gateways"]["openai"]["adapter"])
        seen = set()
        for m in c["models"]:
            self.assertEqual({"gateway", "id", "tier", "input_price", "output_price", "price_verified",
                              "price_note", "context_tokens", "temperature", "token_param", "labels",
                              "verified"}, set(m))
            self.assertIn(m["gateway"], GATEWAYS)
            self.assertIn(m["tier"], ("best", "balanced", "budget", "other"))
            self.assertNotIn((m["gateway"], m["id"]), seen)
            seen.add((m["gateway"], m["id"]))
            self.assertIn(m["token_param"], ("max_tokens", "max_completion_tokens", "max_output_tokens"))
            if re.search(r"claude|gpt-", m["id"]):
                self.assertIs(False, m["temperature"], m["id"])
        self.assertEqual(len(c["models"]), len(agent_loop.load_catalog(CATALOG)["models"]))

    def test_spot_prices(self):
        sonnet = self.entry("anthropic", "claude-sonnet-5-6")
        self.assertEqual((2, 10, True), (sonnet["input_price"], sonnet["output_price"], sonnet["price_verified"]))
        haiku = self.entry("anthropic", "claude-haiku-5-5")
        self.assertEqual((0.1, 0.5), (haiku["input_price"], haiku["output_price"]))
        self.assertIn("100k", haiku["price_note"])
        for model in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna"):
            m = self.entry("openai", model)
            self.assertEqual((None, None, False), (m["input_price"], m["output_price"], m["price_verified"]))
        grok = self.entry("xai", "grok-4.7")
        self.assertEqual((2, 6, 500000), (grok["input_price"], grok["output_price"], grok["context_tokens"]))
        self.assertIn("12", grok["price_note"])
        self.assertEqual((0.06, 0.36), (self.entry("vercel", "alibaba/qwen4-35b-a3b")["input_price"],
                                        self.entry("vercel", "alibaba/qwen4-35b-a3b")["output_price"]))

    def test_default_models_exist_and_are_balanced(self):
        for name, gateway in self.catalog["gateways"].items():
            self.assertEqual("balanced", self.entry(name, gateway["default_model"])["tier"], name)

    def test_every_label_has_a_verified_record(self):
        for m in self.catalog["models"]:
            records = {record["label"] for record in m["verified"]}
            for label in m["labels"]:
                self.assertIn(label, ("recommended_questions", "recommended_changes"))
                self.assertIn(label, records)
            self.assertEqual(([], []), (m["labels"], m["verified"]))

    def test_deploy_files_include_the_two_data_files_only(self):
        spec = importlib.util.spec_from_file_location("deploy_chat", ROOT / "scripts" / "deploy-chat.py")
        deploy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(deploy)
        files = deploy.deploy_files(ROOT)
        self.assertIn("boat-chat/model_catalog.json", files)
        self.assertIn("boat-chat/knowledge/agent_tools.md", files)
        self.assertNotIn("boat-chat/boat_facts.json", files)
        self.assertNotIn("boat-chat/boat_facts.example.json", files)
        self.assertEqual("boat-chat/app.py", files[-1])

    def test_load_catalog_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([], agent_loop.load_catalog(Path(tmp) / "none.json")["models"])


if __name__ == "__main__":
    unittest.main()
