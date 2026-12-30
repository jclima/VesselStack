"""Run the setup wizard's rendering, validation and draft logic without a server."""

from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const assert = require("node:assert/strict");
const script = new (require("node:vm").Script)(
  require("node:fs").readFileSync("wizard/app.js", "utf8") +
  "\nthis.wizard = {pages, state, stepNames, navNames, persist, problem, renderInstallCommands, loadSystem, sync, focusField, draw};"
);
let draft;
let fetchResponse;
function load(elements = {}, overrides = {}) {
  const node = {addEventListener() {}};
  const context = {
    URLSearchParams, location: {hash: draft ? "" : "#token=test-token"}, history: {replaceState() {}},
    sessionStorage: {getItem: () => draft, setItem: (_, text) => draft = text, removeItem: () => draft = null},
    window: {addEventListener() {}}, document: {
      querySelector: selector => elements[selector] || node,
      getElementById: id => elements["#" + id],
      get activeElement() { return elements.__active || null; },
      createElement: tagName => ({tagName, className: "", textContent: "", nodeType: 1}),
      createTextNode: textContent => ({textContent, nodeType: 3}),
    },
    fetch: () => fetchResponse ? Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(fetchResponse)}) : new Promise(() => {}),
  };
  Object.assign(context, overrides);
  script.runInNewContext(context);
  return context.wizard;
}
"""


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class WizardBrowserRegression(unittest.TestCase):
    def run_node(self, body):
        result = subprocess.run(["node", "-e", HARNESS + body], cwd=ROOT, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_steps_checks_plugins_and_review(self):
        self.run_node(r"""
const {pages, stepNames, navNames, state} = load();
assert.deepEqual([...stepNames], ["Your boat", "Where your data comes from", "Who can open it", "Review"]);
assert.deepEqual([...navNames], ["Boat", "Data", "Access", "Review"]);
assert.equal(pages.length, 4);
state.system = {architecture: "arm64", docker: true, compose: true};
state.sysStatus = "ok";
assert.match(pages[0](), /Check this Pi[\s\S]*<details><summary>Technical details<\/summary>[\s\S]*arm64/);
assert.match(pages[1](), /<label class="choice">\s*<input id="AIS_ENABLE"/);
assert.ok(pages[2]().includes("<summary>Advanced</summary>"));
assert.ok(pages[2]().includes("Include the VesselTwin for Signal K plugin, switched off."));
assert.ok(pages[2]().includes("Nothing is sent until you pair it and turn sending on."));
assert.ok(pages[3]().includes("VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data."));
state.values.SIGNALK_MODE = "existing";
assert.ok(!pages.map(page => page()).join("").includes("SIGNALK_VESSELTWIN_PRELOAD"));
assert.ok(!pages[3]().includes("VesselTwin"));
""")

    def test_access_copy_and_review_summaries(self):
        self.run_node(r"""
const {pages, state} = load();
state.values.LAN_ACCESS = "all";
const access = pages[2]();
assert.match(access, /<div class="select-wrap"><select id="LAN_ACCESS"/);
assert.match(access, /Prometheus \(no login at all\)/);
assert.match(access, /Turn on the firewall/);
assert.match(access, /The Control Panel has its own access choice\./);
assert.match(access, /<summary>Advanced<\/summary>[\s\S]*sudo vesselstackctl lan[\s\S]*<\/details>/);
assert.ok(!access.slice(access.indexOf('</details>') + '</details>'.length).includes('sudo vesselstackctl lan'));
state.values.VESSELSTACK_FIREWALL_ENABLE = 'false';
assert.ok(pages[3]().includes('The VesselStack firewall will be off.'));
state.values.VESSELSTACK_FIREWALL_ENABLE = 'true';
state.values.VESSELSTACK_UNTRUSTED_INTERFACE = 'wlan0';
assert.ok(pages[3]().includes('The VesselStack firewall will block connections over wlan0.'));
state.values.SIGNALK_VESSELTWIN_PRELOAD = 'true';
assert.ok(pages[3]().includes('If available, VesselTwin for Signal K will be included but switched off. Nothing is sent.'));
""")

    def test_access_has_one_radio_group_and_remembers_explicit_custom_mode(self):
        self.run_node(r"""
const {state, pages, persist} = load();
state.values.CONTROL_PANEL_HOST = "127.0.0.1";
state.values.LAN_ACCESS = "local";
state.accessMode = "custom";
const access = pages[2]();
assert.equal((access.match(/name="access-mode"/g) || []).length, 3);
assert.doesNotMatch(access, /id="SECURE_APP_ACCESS"/);
assert.match(access, /id="access-custom"[^>]*>/);
assert.doesNotMatch(access, /id="access-custom" hidden/);
persist();
assert.match(draft, /"accessMode":"custom"/);
state.accessMode = "local";
assert.match(pages[2](), /id="access-custom" hidden/);
""")

    def test_signalk_technical_controls_are_disclosed_and_intent_advice_is_actionable(self):
        self.run_node(r"""
const {state, pages} = load();
state.values.SIGNALK_MODE = "docker";
assert.match(pages[1](), /<summary>Signal K technical settings<\/summary>/);
state.values.SIGNALK_MODE = "existing";
assert.doesNotMatch(pages[1](), /<summary>Signal K technical settings<\/summary>/);
state.intent = "home-assistant";
assert.match(pages[3](), /Open Home Assistant/);
state.intent = "nmea2000";
assert.match(pages[3](), /adapter, power and termination/);
""")

    def test_saved_commands_are_plain_text_with_exact_newlines(self):
        self.run_node(r"""
const commandList = {children: [], textContent: "", appendChild(child) { this.children.push(child); return child; }};
const savedPath = {textContent: ""};
const {state, renderInstallCommands} = load({"#install-commands": commandList, "#saved-config-path": savedPath});
state.done = {saved: '/tmp/boat config/<unsafe>&value'};
renderInstallCommands();
assert.equal(savedPath.textContent, '/tmp/boat config/<unsafe>&value');
assert.equal(commandList.children.map(child => child.textContent).join(""), [
  'sudo ./install.sh --config /tmp/boat config/<unsafe>&value --dry-run',
  '\n',
  'sudo ./install.sh --config /tmp/boat config/<unsafe>&value --start',
  '\n',
  'sudo vesselstackctl doctor',
].join(""));
assert.equal(commandList.children.filter(child => child.nodeType === 1).length, 3);
""")

    def test_dashboard_help_keeps_its_size_when_access_changes(self):
        self.run_node(r"""
let change;
const lan = {addEventListener(event, callback) { if (event === "change") change = callback; }};
const classes = new Set(["hint"]);
const note = {classList: {toggle(name, on) { if (on) classes.add(name); else classes.delete(name); }}};
const {pages} = load({"#LAN_ACCESS": lan, "#lan-note": note});
assert.match(pages[2](), /id="lan-note" class="hint"/);
for (const value of ["all", "local", "dashboards"]) {
  lan.value = value;
  change();
  assert.equal(classes.has("warn"), value === "all");
  assert.equal(note.textContent.split(". ").length, 2);
  assert.ok(pages[2]().includes('class="hint' + (value === "all" ? ' warn' : '') + '">' + note.textContent));
}
""")

    def test_secure_app_access_requires_just_one_passphrase_form(self):
        self.run_node(r"""
const {state, pages, problem} = load();
state.step = 2;
Object.assign(state.values, {VESSELSTACK_ROOT:"/opt/vesselstack", VESSELSTACK_DATA:"/opt/vesselstack-data",
  VESSELSTACK_BACKUP:"/media/vesselstack-backup/backups", SOCKETCAN_INTERFACE:"can0",
  SECURE_APP_ACCESS:"true", LAN_ACCESS:"local"});
assert.equal((pages[2]().match(/id="PANEL_PASSPHRASE"/g)||[]).length, 1);
assert.doesNotMatch(pages[2](), /passphrase travels unencrypted/);
assert.match(problem(), /passphrase/);
assert.match(pages[3](), /Secure app access is on/);
assert.doesNotMatch(pages[3](), /only on this computer/);
""")

    def test_network_passphrase_and_refresh(self):
        self.run_node(r"""
const {state, pages, problem, persist} = load();
state.step = 2;
Object.assign(state.values, {VESSELSTACK_ROOT:"/opt/vesselstack", VESSELSTACK_DATA:"/opt/vesselstack-data",
  VESSELSTACK_BACKUP:"/media/vesselstack-backup/backups", SOCKETCAN_INTERFACE:"can0"});
assert.equal(state.values.CONTROL_PANEL_HOST, "0.0.0.0");
assert.equal(problem(), "");  // easy sign-in: the boat code is optional, the installer can make one
assert.ok(pages[2]().includes("unencrypted"));
assert.ok(pages[2]().includes("Boat code"));
state.secrets.PANEL_PASSPHRASE = state.secrets.PANEL_PASSPHRASE2 = "abc";
assert.match(problem(), /6 to 256 characters for your boat code/);
state.secrets.PANEL_PASSPHRASE2 = "";
const secret = require("node:crypto").randomUUID();
state.secrets.PANEL_PASSPHRASE = secret;
assert.match(problem(), /differ/);
state.secrets.PANEL_PASSPHRASE2 = secret;
assert.equal(problem(), "");
state.step = 3;
persist();
assert.ok(!draft.includes(secret));
const restored = load();
assert.equal(restored.state.step, 2);
assert.equal(restored.state.values.CONTROL_PANEL_HOST, "0.0.0.0");
assert.ok(Object.values(restored.state.secrets).every(value => value === ""));
assert.match(restored.problem(), /boat code again/);
""")

    def test_older_draft_preserves_answers(self):
        self.run_node(r"""
for (const [step, target] of [0, 0, 0, 2, 1, 2, 3].entries()) {
  draft = JSON.stringify({version:1, token:"test-token", step, values:{BOAT_UNITS:"metric"}});
  const {state} = load();
  assert.equal(state.step, target);
  assert.equal(state.values.BOAT_UNITS, "metric");
}
draft = JSON.stringify({version:1, token:"test-token", step:6, values:{CONTROL_PANEL_HOST:"0.0.0.0"}});
assert.equal(load().state.step, 3);
draft = JSON.stringify({version:1, token:"test-token", step:6, values:{SECURE_APP_ACCESS:"true"}});
assert.equal(load().state.step, 2);
""")

    def test_four_settings_offer_choices_with_other(self):
        self.run_node(r"""
const {pages, state} = load();
state.values.BOAT_TIMEZONE = "Europe/Lisbon";
const boat = pages[0]();
assert.match(boat, /<select id="BOAT_TYPE-choice"[^>]*>[\s\S]*<option value="Motor vessel" selected>[\s\S]*<option value="Fishing boat">[\s\S]*<option value="__other__">Other…<\/option>/);
assert.match(boat, /<input id="BOAT_TYPE" [^>]*value="Motor vessel"[^>]* hidden/);
assert.match(boat, /<select id="BOAT_TIMEZONE-choice"[\s\S]*<option value="UTC"/);
assert.match(boat, /<input id="BOAT_TIMEZONE" [^>]* hidden/);
state.system = {interfaces: ["can0", "can1", "eth0", "wlan0"]};
state.values.VESSELSTACK_FIREWALL_ENABLE = "true";
const access = pages[2]();
const can = access.match(/<select id="SOCKETCAN_INTERFACE-choice"[\s\S]*?<\/select>/)[0];
assert.ok(can.includes('value="can0" selected') && can.includes('value="can1"') && !can.includes("eth0"));
const block = access.match(/<select id="VESSELSTACK_UNTRUSTED_INTERFACE-choice"[\s\S]*?<\/select>/)[0];
assert.ok(block.includes('value="wlan0" selected') && block.includes('value="eth0"') && !block.includes("can0"));
""")

    def test_saved_value_outside_the_list_shows_as_other_and_survives_a_draft(self):
        self.run_node(r"""
draft = JSON.stringify({version: 2, token: "test-token", step: 2, values: {
  BOAT_TYPE: "Gaff cutter", BOAT_TIMEZONE: "Mars/Olympus", SOCKETCAN_INTERFACE: "can7", VESSELSTACK_UNTRUSTED_INTERFACE: "ppp0"}});
const {pages, state} = load();
state.system = {interfaces: ["can0", "wlan0"]};
for (const [page, id, value] of [[0, "BOAT_TYPE", "Gaff cutter"], [0, "BOAT_TIMEZONE", "Mars/Olympus"],
    [2, "SOCKETCAN_INTERFACE", "can7"], [2, "VESSELSTACK_UNTRUSTED_INTERFACE", "ppp0"]]) {
  const html = pages[page]();
  assert.match(html, new RegExp(`<option value="__other__" selected>Other…</option></select></div><input id="${id}" [^>]*value="${value}"[^>]*>`));
  assert.doesNotMatch(html, new RegExp(`<input id="${id}" [^>]*hidden`));
}
""")

    def test_empty_interface_list_and_missing_timezone_api_keep_text_inputs(self):
        self.run_node(r"""
const {pages, state} = load({}, {Intl: {DateTimeFormat: Intl.DateTimeFormat}});
state.system = {interfaces: []};
const access = pages[2]();
assert.match(access, /<input id="SOCKETCAN_INTERFACE" value="can0"/);
assert.match(access, /<input id="VESSELSTACK_UNTRUSTED_INTERFACE" value="wlan0"/);
assert.doesNotMatch(access, /SOCKETCAN_INTERFACE-choice|VESSELSTACK_UNTRUSTED_INTERFACE-choice/);
state.system = {interfaces: ["eth0"]};
assert.doesNotMatch(pages[2](), /SOCKETCAN_INTERFACE-choice/);
const boat = pages[0]();
assert.match(boat, /<input id="BOAT_TIMEZONE" value="[^"]+"/);
assert.doesNotMatch(boat, /BOAT_TIMEZONE-choice/);
assert.match(boat, /<select id="BOAT_TYPE-choice"/);
""")

    def test_choosing_a_list_entry_or_other_keeps_the_saved_value_unchanged(self):
        self.run_node(r"""
function element(value) {
  const listeners = {};
  return {value, hidden: true, focused: false, addEventListener(name, fn) { listeners[name] = fn; },
    fire(name) { listeners[name](); }, focus() { this.focused = true; }, select() { this.selected = true; }};
}
const ids = ["BOAT_TYPE", "BOAT_TIMEZONE", "SOCKETCAN_INTERFACE", "VESSELSTACK_UNTRUSTED_INTERFACE"];
const elements = {};
for (const id of ids) { elements["#" + id] = element(""); elements["#" + id + "-choice"] = element(""); }
const {state, sync} = load(elements);
elements["#BOAT_TYPE-choice"].value = "Catamaran";
elements["#BOAT_TYPE-choice"].fire("change");
assert.equal(elements["#BOAT_TYPE"].value, "Catamaran");
assert.equal(elements["#BOAT_TYPE"].hidden, true);
elements["#BOAT_TIMEZONE-choice"].value = "Europe/Lisbon";
elements["#BOAT_TIMEZONE-choice"].fire("change");
elements["#SOCKETCAN_INTERFACE-choice"].value = "__other__";
elements["#SOCKETCAN_INTERFACE-choice"].fire("change");
assert.equal(elements["#SOCKETCAN_INTERFACE"].hidden, false);
assert.equal(elements["#SOCKETCAN_INTERFACE"].focused, true);
// The box opens with the previous list value; selecting it lets typing replace it.
assert.equal(elements["#SOCKETCAN_INTERFACE"].selected, true);
elements["#SOCKETCAN_INTERFACE"].value = "vcan0";
sync();
assert.equal(state.values.BOAT_TYPE, "Catamaran");
assert.equal(state.values.BOAT_TIMEZONE, "Europe/Lisbon");
assert.equal(state.values.SOCKETCAN_INTERFACE, "vcan0");
// Stored values stay plain strings under the same keys, so the env file is unchanged.
assert.ok(ids.every(id => typeof state.values[id] === "string"));
assert.ok(!Object.keys(state.values).some(key => key.endsWith("-choice") || key.includes("__")));
""")

    def test_late_interface_list_redraws_once_and_keeps_typing_focus_and_message(self):
        self.run_node(r"""
(async () => {
  draft = JSON.stringify({version: 2, token: "test-token", step: 2, values: {}});
  fetchResponse = {docker: true, compose: true, interfaces: ["can0", "eth0", "wlan0"], signalk: {verified: false, url: ""}};
  const elements = {};
  function passphrase(value) {
    return {id: "PANEL_PASSPHRASE", value, hidden: false, selectionStart: value.length, selectionEnd: value.length,
      ranges: [], addEventListener() {}, setSelectionRange(a, b) { this.ranges.push([a, b]); },
      focus() { elements.__active = this; }};
  }
  let redraws = 0;
  elements["#PANEL_PASSPHRASE"] = passphrase("typed-before-the-list-arrived");
  elements["#panel"] = {
    addEventListener() {},
    contains: el => Boolean(el) && el.id === "PANEL_PASSPHRASE",
    set innerHTML(html) {
      // A real redraw replaces every node; the new box takes its text from the markup.
      redraws++;
      elements["#PANEL_PASSPHRASE"] = passphrase((html.match(/id="PANEL_PASSPHRASE"[^>]*value="([^"]*)"/) || [])[1] || "");
    },
  };
  elements["#status"] = {className: "", textContent: ""};
  const {loadSystem, state, pages} = load(elements);
  await new Promise(resolve => setTimeout(resolve, 0));  // the load-time system check settles
  // The page is drawn on load. From here the user is typing in the passphrase box.
  const old = passphrase("typed-before-the-list-arrived");
  elements["#PANEL_PASSPHRASE"] = old;
  elements.__active = old;
  elements["#status"].className = "error";
  elements["#status"].textContent = "Enter a Control Panel passphrase.";
  redraws = 0;
  await loadSystem();
  assert.equal(state.sysStatus, "ok");
  assert.equal(redraws, 1);
  const current = elements["#PANEL_PASSPHRASE"];
  assert.notEqual(current, old);
  assert.equal(elements.__active, current);
  assert.equal(elements.__active.id, "PANEL_PASSPHRASE");
  assert.equal(current.value, "typed-before-the-list-arrived");
  assert.equal(state.secrets.PANEL_PASSPHRASE, "typed-before-the-list-arrived");
  assert.deepEqual(current.ranges, [[29, 29]]);
  assert.equal(elements["#status"].className, "error");
  assert.equal(elements["#status"].textContent, "Enter a Control Panel passphrase.");
  assert.match(pages[2](), /SOCKETCAN_INTERFACE-choice/);
})();
""")

    def test_late_interface_list_leaves_focus_alone_when_nothing_was_focused(self):
        self.run_node(r"""
(async () => {
  draft = JSON.stringify({version: 2, token: "test-token", step: 2, values: {}});
  fetchResponse = {docker: true, compose: true, interfaces: ["can0"], signalk: {verified: false, url: ""}};
  const elements = {__active: {id: "outside-the-panel"}};
  elements["#panel"] = {addEventListener() {}, contains: () => false, set innerHTML(html) {}};
  elements["#status"] = {className: "", textContent: ""};
  let focused = false;
  elements["#outside-the-panel"] = {focus() { focused = true; }};
  const {loadSystem} = load(elements);
  await loadSystem();
  assert.equal(focused, false);
})();
""")

    def test_focusing_a_hidden_other_box_falls_back_to_its_list(self):
        self.run_node(r"""
const input = {hidden: true, focused: false, addEventListener() {}, closest: () => null, setAttribute() {}, focus() { this.focused = true; }};
const choice = {focused: false, addEventListener() {}, focus() { this.focused = true; }};
const {focusField} = load({"#BOAT_TYPE": input, "#BOAT_TYPE-choice": choice});
focusField("BOAT_TYPE");
assert.equal(choice.focused, true);
assert.equal(input.focused, false);
input.hidden = false; choice.focused = false;
focusField("BOAT_TYPE");
assert.equal(input.focused, true);
assert.equal(choice.focused, false);
""")

    def test_choosing_a_connection_to_block_refreshes_the_firewall_warning(self):
        self.run_node(r"""
function listening(extra) {
  const listeners = {};
  return Object.assign({listeners, addEventListener(name, fn) { listeners[name] = fn; }, fire(name) { listeners[name](); }, focus() {}, select() {}}, extra);
}
const elements = {
  "#LAN_ACCESS": listening({value: "all"}),
  "#VESSELSTACK_FIREWALL_ENABLE": listening({checked: true}),
  "#VESSELSTACK_UNTRUSTED_INTERFACE": listening({value: "wlan0", hidden: true}),
  "#VESSELSTACK_UNTRUSTED_INTERFACE-choice": listening({value: "wlan0"}),
  "#lan-note": {textContent: "", classList: {toggle() {}}},
  "#lan-warning": {innerHTML: "", hidden: true},
  "#iface-row": {hidden: true},
};
const {state, draw} = load(elements);
state.step = 2;
state.values.VESSELSTACK_FIREWALL_ENABLE = "true";
state.values.LAN_ACCESS = "all";
draw();
const choice = elements["#VESSELSTACK_UNTRUSTED_INTERFACE-choice"];
choice.value = "eth0";
choice.fire("change");
assert.equal(elements["#VESSELSTACK_UNTRUSTED_INTERFACE"].value, "eth0");
assert.equal(elements["#VESSELSTACK_UNTRUSTED_INTERFACE"].hidden, true);
assert.match(elements["#lan-warning"].innerHTML, /<code>eth0<\/code>/);
assert.equal(elements["#lan-warning"].hidden, false);
assert.equal(elements["#iface-row"].hidden, false);
""")

    def test_verified_signalk_preselects_only_on_a_fresh_token(self):
        self.run_node(r"""
(async () => {
  draft = null;
  fetchResponse = {signalk: {verified: true, url: "http://127.0.0.1:3000"}, docker: true, compose: true, interfaces: [], can0: false};
  let wizard = load();
  await wizard.loadSystem();
  assert.equal(wizard.state.values.SIGNALK_MODE, "existing");
  assert.equal(wizard.state.signalkAutoSelected, true);
  assert.match(wizard.pages[0](), /Existing mode is preselected/);

  draft = JSON.stringify({version: 2, token: "test-token", values: {SIGNALK_MODE: "docker", SIGNALK_URL: "http://127.0.0.1:3000"}, step: 0});
  wizard = load();
  await wizard.loadSystem();
  assert.equal(wizard.state.values.SIGNALK_MODE, "docker");
  assert.equal(wizard.state.signalkAutoSelected, false);
  assert.doesNotMatch(wizard.pages[0](), /Existing mode is preselected/);
})();
""")

    def test_boat_type_list_is_the_one_settings_offers(self):
        import ast
        import re
        import sys
        sys.path.insert(0, str(ROOT))
        from common.setting_choices import BOAT_TYPES
        match = re.search(r"const boatTypeChoices=(\[[^\]]*\]);", (ROOT / "wizard/app.js").read_text())
        self.assertIsNotNone(match, "wizard/app.js no longer defines boatTypeChoices")
        self.assertEqual(ast.literal_eval(match.group(1)), list(BOAT_TYPES))
