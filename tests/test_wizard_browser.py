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
  "\nthis.wizard = {pages, state, stepNames, navNames, persist, problem, renderInstallCommands, loadSystem};"
);
let draft;
let fetchResponse;
function load(elements = {}) {
  const node = {addEventListener() {}};
  const context = {
    URLSearchParams, location: {hash: draft ? "" : "#token=test-token"}, history: {replaceState() {}},
    sessionStorage: {getItem: () => draft, setItem: (_, text) => draft = text, removeItem: () => draft = null},
    window: {addEventListener() {}}, document: {
      querySelector: selector => elements[selector] || node,
      getElementById: id => elements["#" + id],
      createElement: tagName => ({tagName, className: "", textContent: "", nodeType: 1}),
      createTextNode: textContent => ({textContent, nodeType: 3}),
    },
    fetch: () => fetchResponse ? Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(fetchResponse)}) : new Promise(() => {}),
  };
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
assert.equal(state.values.CONTROL_PANEL_HOST, "127.0.0.1");
assert.equal(problem(), "");
state.values.CONTROL_PANEL_HOST = "0.0.0.0";
assert.ok(pages[2]().includes("unencrypted"));
assert.match(problem(), /passphrase/);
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
assert.match(restored.problem(), /passphrase/);
""")

    def test_older_draft_preserves_answers_and_requires_network_sign_in(self):
        self.run_node(r"""
for (const [step, target] of [0, 0, 0, 2, 1, 2, 3].entries()) {
  draft = JSON.stringify({version:1, token:"test-token", step, values:{BOAT_UNITS:"metric"}});
  const {state} = load();
  assert.equal(state.step, target);
  assert.equal(state.values.BOAT_UNITS, "metric");
}
draft = JSON.stringify({version:1, token:"test-token", step:6, values:{CONTROL_PANEL_HOST:"0.0.0.0"}});
assert.equal(load().state.step, 2);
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
