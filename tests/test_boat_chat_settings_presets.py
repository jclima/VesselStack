#!/usr/bin/env python3
"""Boat Chat Settings: preset selects, "Other" path and Advanced placement."""

from html.parser import HTMLParser
from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "boat-chat/static/index.html").read_text()
APP_JS = (ROOT / "boat-chat/static/app.js").read_text()
SERVER = (ROOT / "boat-chat/app.py").read_text()

PRESET_INPUTS = {
    "setting-max-tokens": "1200",
    "setting-context-chars": "12000",
    "setting-cli-timeout": "120",
}
REGION_INPUTS = ("setting-aws-region", "setting-aws-default-region", "setting-google-location")


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.selects: dict[str, list[str]] = {}
        self.recommended: dict[str, str] = {}
        self.inputs: dict[str, dict] = {}
        self.advanced_inputs: set[str] = set()
        self.select_for: dict[str, str] = {}
        self._select: str | None = None
        self._option: dict | None = None
        self._text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag not in {"input", "option", "br", "meta", "link"}:
            self.stack.append((tag, a))
        if tag == "select" and "data-preset-for" in a:
            self._select = a["id"]
            self.selects[self._select] = []
            self.select_for[a["data-preset-for"]] = self._select
        if tag == "option" and self._select:
            self.selects[self._select].append(a.get("value", ""))
            if "data-recommended" in a:
                self.recommended[self._select] = a.get("value", "")
        if tag == "input" and a.get("id"):
            self.inputs[a["id"]] = a
            if any(t == "details" and "settings-advanced" in x.get("class", "") for t, x in self.stack):
                self.advanced_inputs.add(a["id"])

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()


PAGE = Page()
PAGE.feed(INDEX)


class SettingsPresetTests(unittest.TestCase):
    def test_numeric_fields_are_selects_with_recommended_default(self) -> None:
        for input_id, default in PRESET_INPUTS.items():
            select = PAGE.select_for[input_id]
            values = PAGE.selects[select]
            self.assertIn(default, values)
            self.assertEqual(default, PAGE.recommended[select])
            self.assertEqual("__other__", values[-1])
            self.assertIn(f'id="{input_id}-wrap" hidden', INDEX)
        self.assertNotRegex(INDEX, r'<select[^>]*data-preset-for[^>]*\bname=')

    def test_defaults_match_the_server(self) -> None:
        self.assertIn('setting_value("BOAT_CHAT_MAX_TOKENS", "1200")', SERVER)
        self.assertIn('setting_value("BOAT_CHAT_CONTEXT_CHARS", "12000")', SERVER)
        self.assertIn("DEFAULT_CLI_TIMEOUT_SECONDS = 120", SERVER)

    def test_other_inputs_keep_their_names_and_ids(self) -> None:
        for input_id, key in (
            ("setting-max-tokens", "BOAT_CHAT_MAX_TOKENS"),
            ("setting-context-chars", "BOAT_CHAT_CONTEXT_CHARS"),
            ("setting-cli-timeout", "BOAT_CHAT_CLI_TIMEOUT"),
            ("setting-aws-region", "AWS_REGION"),
            ("setting-aws-default-region", "AWS_DEFAULT_REGION"),
            ("setting-google-location", "GOOGLE_CLOUD_LOCATION"),
        ):
            self.assertEqual(key, PAGE.inputs[input_id]["name"])

    def test_regions_are_selects_and_stay_two_separate_settings(self) -> None:
        for input_id in REGION_INPUTS:
            self.assertIn("__other__", PAGE.selects[PAGE.select_for[input_id]])
        self.assertIn("us-east-1", PAGE.selects[PAGE.select_for["setting-aws-region"]])
        self.assertIn("", PAGE.selects[PAGE.select_for["setting-aws-default-region"]])
        # The server reads AWS_REGION first and AWS_DEFAULT_REGION only as a fallback, so they are
        # two stored settings and both controls remain.
        self.assertIn('setting_value("AWS_REGION") or setting_value("AWS_DEFAULT_REGION")', SERVER)

    def test_expert_fields_live_under_advanced(self) -> None:
        for input_id in ("setting-codex-bin", "setting-claude-bin", "setting-claude-max-budget"):
            self.assertIn(input_id, PAGE.advanced_inputs)
        self.assertNotIn("setting-max-tokens", PAGE.advanced_inputs)

    def test_script_syncs_presets_on_load_and_change(self) -> None:
        load = APP_JS[APP_JS.index("async function loadSettings"):APP_JS.index("function settingsToken")]
        self.assertIn("syncPresetSelects();", load)
        # The listener registration, not just the function definition.
        self.assertRegex(
            APP_JS,
            r'presetSelects\(\)\.forEach\(\(select\) => select\.addEventListener\("change", \(\) => onPresetChange\(select\)\)\);',
        )

    @unittest.skipUnless(shutil.which("node"), "node is required")
    def test_other_path_round_trips_values_unchanged(self) -> None:
        start = APP_JS.index("const PRESET_OTHER")
        end = APP_JS.index("function primaryModelKey")
        harness = """
const els = {};
function mk(id, value, options) { return { id, value, options, hidden: false, dataset: {}, focus() { this.focused = true; },
  hasOwn: 0 }; }
function opt(value, rec) { return { value, hasAttribute: (n) => rec && n === "data-recommended" }; }
function make(inputId, presets, rec) {
  const input = { id: inputId, value: "" , focus() { this.focused = true; } };
  const wrap = { hidden: true };
  const select = { dataset: { presetFor: inputId }, value: "", options: [...presets.map((v) => opt(v, v === rec)), opt("__other__")] };
  els[inputId] = input; els[inputId + "-wrap"] = wrap;
  return { input, wrap, select };
}
const document = { getElementById: (id) => els[id] };
const tokens = make("t", ["600", "1200", "2400"], "1200");
const aws = make("a", ["", "us-east-1"], null);
const settingsForm = { querySelectorAll: () => [tokens.select, aws.select] };
""" + APP_JS[start:end] + """
const out = [];
function state(c) { return { select: c.select.value, input: c.input.value, wrapHidden: c.wrap.hidden }; }
syncPresetSelects(); out.push(state(tokens), state(aws));          // empty -> recommended / Not set
tokens.input.value = "1500"; syncPresetSelects(); out.push(state(tokens));   // custom survives
tokens.input.value = "2400"; syncPresetSelects(); out.push(state(tokens));   // preset match
tokens.select.value = "__other__"; onPresetChange(tokens.select); out.push(state(tokens));
tokens.select.value = "600"; onPresetChange(tokens.select); out.push(state(tokens));
aws.input.value = "me-south-1"; syncPresetSelects(); out.push(state(aws));
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            script = Path(tmp) / "h.js"
            script.write_text(harness)
            result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual({"select": "1200", "input": "", "wrapHidden": True}, out[0])
        self.assertEqual({"select": "", "input": "", "wrapHidden": True}, out[1])
        self.assertEqual({"select": "__other__", "input": "1500", "wrapHidden": False}, out[2])
        self.assertEqual({"select": "2400", "input": "2400", "wrapHidden": True}, out[3])
        self.assertEqual({"select": "__other__", "input": "2400", "wrapHidden": False}, out[4])
        self.assertEqual({"select": "600", "input": "600", "wrapHidden": True}, out[5])
        self.assertEqual({"select": "__other__", "input": "me-south-1", "wrapHidden": False}, out[6])


    @unittest.skipUnless(shutil.which("node"), "node is required")
    def test_recommended_value_shown_on_unset_setting_is_never_sent(self) -> None:
        registration = re.search(r"^presetSelects\(\)\.forEach\(.*\);$", APP_JS, re.M)
        self.assertIsNotNone(registration, "preset change listeners are no longer registered")
        harness = """
const els = {};
const input = { id: "t", name: "BOAT_CHAT_MAX_TOKENS", value: "", focus() {} };
const wrap = { hidden: true };
els.t = input; els["t-wrap"] = wrap;
function opt(value, rec) { return { value, hasAttribute: (n) => rec && n === "data-recommended" }; }
const listeners = {};
const select = { dataset: { presetFor: "t" }, value: "", options: [opt("600"), opt("1200", true), opt("2400"), opt("__other__")],
  addEventListener(name, fn) { listeners[name] = fn; } };
const document = { getElementById: (id) => els[id] };
const settingsForm = { querySelectorAll: () => [select], named: [input] };
class FormData { constructor(form) { this.form = form; } entries() { return this.form.named.map((i) => [i.name, i.value]); } }
const secretKeys = new Set();
const loadedSettings = {};
const primaryModelKey = () => "BOAT_CHAT_MODEL";
const selectedModel = () => "";
const REQUIRED_SETTING_LABELS = {};
""" + APP_JS[APP_JS.index("const PRESET_OTHER"):APP_JS.index("function primaryModelKey")] + """
let initialSettings = {};
""" + APP_JS[APP_JS.index("function currentSettingValues"):APP_JS.index("async function loadSettings")] + """
""" + APP_JS[APP_JS.index("function changedSettings"):APP_JS.index("async function saveSettings")] + """
""" + registration.group(0) + """
syncPresetSelects();
initialSettings = currentSettingValues();
const out = { shown: select.value, stored: input.value, untouched: changedSettings() };
select.value = "2400"; listeners.change();
out.chosen = changedSettings();
select.value = "__other__"; listeners.change(); input.value = "1500";
out.other = changedSettings();
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            script = Path(tmp) / "h.js"
            script.write_text(harness)
            result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual("1200", out["shown"])
        self.assertEqual("", out["stored"])
        self.assertEqual({}, out["untouched"])
        self.assertEqual({"BOAT_CHAT_MAX_TOKENS": "2400"}, out["chosen"])
        self.assertEqual({"BOAT_CHAT_MAX_TOKENS": "1500"}, out["other"])


if __name__ == "__main__":
    unittest.main()
