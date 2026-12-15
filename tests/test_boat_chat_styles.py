#!/usr/bin/env python3

from pathlib import Path
import re
import shutil
import subprocess
import unittest


STYLES = (Path(__file__).resolve().parents[1] / "boat-chat" / "static" / "styles.css").read_text()
INDEX = (Path(__file__).resolve().parents[1] / "boat-chat" / "static" / "index.html").read_text()
APP = (Path(__file__).resolve().parents[1] / "boat-chat" / "static" / "app.js").read_text()


class BoatChatStyleRegressionTests(unittest.TestCase):
    def test_mobile_messages_do_not_reserve_keyboard_space(self) -> None:
        self.assertNotRegex(STYLES, r"\.messages\s*\{[^}]*min-height\s*:\s*220px")

    def test_safe_area_padding_covers_header_composer_and_messages(self) -> None:
        for selector in (".app-header", ".composer", ".messages"):
            self.assertRegex(STYLES, rf"{re.escape(selector)}[^{{]*\{{[^}}]*safe-area-inset-(?:top|left|right)")

    def test_text_controls_use_sixteen_pixel_minimum(self) -> None:
        self.assertRegex(STYLES, r"input, select, textarea\s*\{[^}]*font-size:\s*16px")

    def test_compact_interactions_keep_forty_four_pixel_targets(self) -> None:
        for selector in ("button", ".examples button", ".followups button", ".owner-issue a", "details > summary"):
            self.assertRegex(STYLES, rf"{re.escape(selector)}[^{{]*\{{[^}}]*min-height:\s*44px")
        self.assertRegex(STYLES, r"\.check-row input,[\s\S]*?height:\s*44px")
        embedded = re.search(r'html\[data-embedded="ha"\][\s\S]+?(?=\n@media \(max-width: 760px\))', STYLES)
        self.assertIsNotNone(embedded)
        self.assertNotRegex(embedded.group(0), r"min-height:\s*(?:30|34)px")

    def test_embedded_provider_status_remains_visible_and_untruncated(self) -> None:
        self.assertNotRegex(STYLES, r'html\[data-embedded="ha"\][^{]*(?:#route-status|\.status-secondary)[^{]*\{[^}]*display:\s*none')
        self.assertRegex(STYLES, r"#route-status\s*\{[^}]*overflow-wrap:\s*anywhere")
        self.assertRegex(STYLES, r"\.composer-actions\s*\{[^}]*flex-wrap:\s*wrap")

    def test_links_and_focus_use_theme_tokens(self) -> None:
        self.assertRegex(STYLES, r"a\s*\{[^}]*color:\s*var\(--accent\)")
        self.assertRegex(STYLES, r"a:visited\s*\{[^}]*color:\s*var\(--accent\)")
        self.assertIn("--focus: var(--accent)", STYLES)
        self.assertIn("--focus:var(--accent-strong)", STYLES)
        self.assertRegex(STYLES, r"focus-visible[^}]*outline:3px solid var\(--focus\)")

    def test_light_cards_use_stronger_existing_border_token(self) -> None:
        self.assertRegex(
            STYLES,
            r"@media \(prefers-color-scheme: light\)[^{]*\{[\s\S]*?\.message\.assistant,[\s\S]*?border-color:\s*var\(--border-strong\)",
        )

    def test_signed_out_overview_is_one_calm_connect_card(self) -> None:
        self.assertIn('id="signed-out-card" class="signed-out-card"', INDEX)
        self.assertIn("Connect to see your boat.", INDEX)
        self.assertRegex(STYLES, r'\.owner-overview\[data-connection="disconnected"\]\s*>\s*:\s*not\(\.signed-out-card\)')
        self.assertIn('overview.dataset.connection = "connected"', APP)
        self.assertIn('overview.dataset.connection = signedOut ? "disconnected" : "offline"', APP)

    def test_setup_guidance_replaces_empty_attention_copy(self) -> None:
        self.assertIn("data.setup_guidance", APP)
        self.assertIn("detail.textContent = data.setup_guidance", APP)
        self.assertIn("heading.hidden = attention.hidden = !data.attention.length", APP)

    def test_safety_statement_is_available_in_about(self) -> None:
        statement = "VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data."
        self.assertNotIn(statement, INDEX)
        self.assertEqual(APP.count(statement), 1)
        self.assertIn('const SAFETY_STATEMENT = "' + statement + '";', APP)
        self.assertIn('aboutSafety.textContent = SAFETY_STATEMENT', APP)
        self.assertIn('aboutTitle.textContent = "About VesselStack"', APP)
        self.assertIn('id="about-open"', INDEX)
        self.assertIn('id="about-dialog" aria-labelledby="about-title"', INDEX)
        self.assertIn('id="about-title"', INDEX)
        self.assertIn('id="about-safety"', INDEX)
        self.assertIn('id="about-close"', INDEX)

    def test_desktop_composer_keeps_style_and_ask_aligned(self) -> None:
        self.assertRegex(STYLES, r"\.composer-actions\s*\{[^}]*flex-wrap:\s*nowrap")
        self.assertRegex(STYLES, r"\.mode-control\s*\{[^}]*align-items:center")
        self.assertRegex(STYLES, r"\.mode-control select\s*\{[^}]*height:44px")

    def test_maintenance_checkbox_and_connection_control_keep_their_states(self) -> None:
        self.assertRegex(STYLES, r"\.maintenance-row input\[type=\"checkbox\"\]\s*\{[^}]*width:\s*44px[^}]*height:\s*44px[^}]*min-height:\s*44px")
        self.assertIn('body[data-view="overview"]:has(#owner-overview[data-connection="disconnected"]) #connect-open', STYLES)

    def test_automatic_401_keeps_connect_copy_and_offline_keeps_refresh(self) -> None:
        self.assertIn('clearDeviceStatus("Connect this device to see your boat’s readings.")', APP)
        self.assertNotIn('clearDeviceStatus("Sign-in failed.', APP)
        self.assertIn('overview.dataset.connection = signedOut ? "disconnected" : "offline"', APP)

    def test_status_cards_can_explain_neutral_missing_history(self) -> None:
        self.assertIn("card.note", APP)
        self.assertIn('className = "status-card-note"', APP)

    def test_overview_hides_setup_cards_and_explains_setup_count(self) -> None:
        self.assertIn('cards.filter(card => card.value !== "Not set up")', APP)
        self.assertIn('id="setup-readings"', INDEX)
        self.assertIn('can be set up.', APP)
        self.assertIn('Open Boat data in the Control Panel', INDEX)

    def test_overview_attention_and_condition_copy_are_scoped(self) -> None:
        self.assertIn('heading.hidden = attention.hidden = !data.attention.length', APP)
        self.assertIn('Nothing needs attention', APP)
        self.assertIn('Boat Chat only knows about what is set up.', APP)
        self.assertIn('Updated just now.', APP)
        self.assertIn('Individual sensors may report less often.', INDEX)

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_overview_refresh_with_fictional_readings(self):
        # Run the shipped renderers against a minimal DOM without opening a port.
        script = APP[APP.index("function setStatus("):APP.index("function providerName(")]
        script += APP[APP.index("function statusSeconds("):APP.index("function addConnectButton(")]
        script += APP[APP.index("function readingAge("):APP.index("function updateReadingSummary(")]
        script += """
const assert = require("node:assert/strict");
const element = () => ({
  children: [], dataset: {}, classList: {toggle(key, value) { this[key] = value; }, add(key) { this[key] = true; }},
  setAttribute(key, value) { this[key] = value; if (key === "aria-label") this.ariaLabel = value; },
  replaceChildren(...items) { this.children = items; }, append(...items) { this.children.push(...items); },
  appendChild(item) { this.children.push(item); }, addEventListener() {}, querySelectorAll() { return []; }
});
const nodes = new Map();
function get(id) {
  if (!nodes.has(id)) nodes.set(id, element());
  return nodes.get(id);
}
const document = {querySelector: get, createElement: element};
const status = get("#status"), boatStatusStrip = get("#boat-status-strip");
const activeController = null, accessTokenRequired = false;
let connectionState = "connected", lastBoatStatus, lastStatusReceived;
function updateAccessControls() {}
healthState = "limited";
const setup = ["Boat", "Watch mode", "Charging", "Engine RPM", "Fuel tanks"]
  .map(label => ({label, value: "Not set up", tone: "neutral"}));
const battery = {id:"battery", label:"Battery", value:"82 % · 12.80 V", tone:"normal"};
const healthy = {cards:[...setup, battery], attention:[], age_seconds:1, freshness:"current", unavailable_count:0};
function pill(label, warning, error) {
  assert.equal(status.textContent, label);
  assert.equal(status.classList["is-busy"], warning);
  assert.equal(status.classList["is-error"], error);
}
renderBoatStatus(healthy);
pill("Connected", false, false);
assert.equal(boatStatusStrip.children.length, 1);
assert.equal(boatStatusStrip.children[0].children[0].textContent, "Battery");
assert.equal(get("#setup-readings-summary").textContent, "5 more readings can be set up.");
assert.deepEqual(get("#setup-readings-list").children.map(n => n.textContent), setup.map(c => c.label));
assert.equal(get("#boat-condition").textContent, "Nothing needs attention");
assert.equal(get("#condition-detail").textContent, "Based on 1 reading. Boat Chat only knows about what is set up.");
assert.equal(get("#observation-age").textContent, "Updated just now.");
const batteries = [
  {id:"battery", label:"Battery", value:"House 2 Bank 82 % · 12.80 V\\nStart not reporting", tone:"normal"},
  {id:"battery-aux", label:"Aux battery", value:"Unknown provider format", tone:"unknown"},
];
renderBoatStatus({...healthy, cards:batteries});
assert.equal(boatStatusStrip.children.length, 2);
assert.equal(boatStatusStrip.children[0].dataset.multiline, "true");
assert.equal(boatStatusStrip.children[0].children[1].children[0].children[0].textContent, "House 2 Bank");
assert.equal(boatStatusStrip.children[0].children[1].children[0].children[1].textContent, "82 % · 12.80 V");
assert.equal(boatStatusStrip.children[0].children[1].ariaLabel, "House 2 Bank 82 % · 12.80 V\\nStart not reporting");
assert.equal(boatStatusStrip.children[0].children[1].children[1].classList.fallback, true);
assert.equal(boatStatusStrip.children[1].children[1].textContent, "Unknown provider format");
const silent = {...battery, value:"Not reporting", tone:"unknown"};
renderBoatStatus({...healthy, cards:[silent], attention:[{label:"Battery", severity:"unknown"}], unavailable_count:1});
pill("Limited data", true, false);
assert.equal(boatStatusStrip.children[0].children[1].children[0].textContent, "Not reporting");
assert.equal(get("#owner-attention").children.length, 1);
assert.equal(get("#owner-attention-heading").hidden, false);
assert.equal(get("#setup-readings").hidden, true);
renderBoatStatus({...healthy, attention:[{label:"Battery", severity:"warning"}]});
pill("Connected", false, false);
renderBoatStatus({...healthy, cards:[setup[0], battery, {label:"Charging", tone:"normal"}], age_seconds:180});
assert.equal(get("#owner-attention-heading").hidden, true);
assert.equal(get("#owner-attention").hidden, true);
assert.equal(get("#owner-attention").children.length, 0);
assert.equal(get("#setup-readings-summary").textContent, "1 more reading can be set up.");
assert.match(get("#condition-detail").textContent, /^Based on 2 readings[.]/);
assert.equal(get("#observation-age").textContent, "Updated 3 min ago.");
renderBoatStatus({...healthy, age_seconds:601});
pill("Status outdated", true, false);
assert.equal(get("#condition-detail").hidden, true);
connectionState = "offline";
refreshConnectionStatus();
pill("Offline", false, true);
"""
        result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_small_status_grids_span_full_width_and_leave_composer_room(self) -> None:
        self.assertRegex(STYLES, r'boat-status-strip\[data-card-count="1"\]')
        self.assertRegex(STYLES, r'boat-status-strip\[data-card-count="2"\]')
        self.assertRegex(STYLES, r'\.owner-overview[^{]*\{[^}]*safe-area-inset-bottom')
        self.assertIn('var(--composer-height', STYLES)
        self.assertIn('form.offsetHeight', APP)
        self.assertRegex(STYLES, r'\.owner-actions button[^}]*white-space:\s*normal')

    def test_status_cards_align_values_and_span_lone_last_cards(self) -> None:
        self.assertRegex(STYLES, r'\.owner-overview \.status-card[^}]*display:flex[^}]*flex-direction:column[^}]*justify-content:flex-start')
        self.assertNotRegex(STYLES, r'\.status-card span[^}]*text-transform:uppercase')
        self.assertRegex(STYLES, r'\.status-card strong[^}]*white-space:\s*pre-line')
        self.assertRegex(STYLES, r'\.status-card:last-child:nth-child\(3n \+ 1\)[^}]*grid-column:\s*1 / -1')
        self.assertRegex(STYLES, r'\.status-card:last-child:nth-child\(odd\)[^}]*grid-column:\s*1 / -1')
        self.assertIn('button.dataset.multiline = "true"', APP)
        self.assertIn('card.id !== "battery"', APP)
        self.assertIn('status-card-value-name', APP)
        self.assertRegex(STYLES, r'\.status-card\[data-multiline="true"\][^}]*grid-column:1 / -1')
        self.assertRegex(STYLES, r'\.status-card-value-line\s*\{[^}]*display:flex[^}]*flex-wrap:nowrap')
        self.assertRegex(STYLES, r'\.status-card-value-name\s*\{[^}]*min-width:0[^}]*overflow:hidden[^}]*text-overflow:ellipsis')
        self.assertRegex(STYLES, r'\.status-card-value-name\s*\{[^}]*white-space:nowrap')
        self.assertRegex(STYLES, r'\.status-card-value-reading\s*\{[^}]*flex-shrink:0[^}]*white-space:nowrap')

    def test_overview_refresh_shares_update_row(self) -> None:
        self.assertIn('class="overview-meta"', INDEX)
        self.assertRegex(STYLES, r'\.overview-meta\s*\{[^}]*display:flex[^}]*align-items:center')
        self.assertIn('id="refresh-status"', INDEX)

    def test_more_menu_starts_closed_and_dismisses_on_phone(self) -> None:
        self.assertNotIn('<details class="more-menu" open>', INDEX)
        self.assertNotIn("moreMenu.open = true", APP)
        self.assertIn("moreMenu.after(moreItems)", APP)
        self.assertIn('event.key === "Escape"', APP)
        self.assertIn('!moreMenu.contains(event.target)', APP)

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_more_menu_interactions(self):
        script = """
const assert = require("node:assert/strict");
const listeners = {};
const items = {addEventListener(k, fn) { listeners[k] = fn; }};
const summary = {focus() { this.focused = true; }};
const menu = {
  querySelector(s) { return s === "summary" ? summary : items; },
  appendChild(node) { this.inside = node; }, after(node) { this.inside = null; },
  contains(node) { return node === items; }
};
const media = {matches:true, addEventListener(k, fn) { listeners[k] = fn; }};
const window = {matchMedia() { return media; }};
const document = {querySelector() { return menu; }, addEventListener(k, fn) { listeners[k] = fn; }};
""" + APP[APP.index("const moreMenu ="):APP.index("showView(document.body.dataset.view", APP.index("const moreMenu ="))] + """
assert.equal(menu.open, false);
assert.equal(menu.inside, items);
menu.open = true;
listeners.pointerdown({target:items});
assert.equal(menu.open, true);
listeners.pointerdown({target:{}});
assert.equal(menu.open, false);
menu.open = true;
listeners.keydown({key:"Escape"});
assert.equal(menu.open, false);
assert.equal(summary.focused, true);
media.matches = false;
listeners.change();
assert.equal(menu.inside, null);
assert.equal(menu.open, false);
media.matches = true;
listeners.change();
assert.equal(menu.open, false);
"""
        subprocess.run(["node", "-e", script], check=True)


if __name__ == "__main__":
    unittest.main()
