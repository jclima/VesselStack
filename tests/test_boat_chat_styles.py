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
        self.assertIn('signOutView("Connect this device to see your boat’s readings.")', APP)
        self.assertNotIn('signOutView("Sign-in failed.', APP)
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
        self.assertIn('Nothing needs attention', APP)
        self.assertIn('Updated just now.', APP)
        self.assertIn('Individual sensors may report less often.', INDEX)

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
        self.assertIn('window.matchMedia("(max-width: 480px)")', APP)
        self.assertRegex(STYLES, r'@media \(max-width:\s*480px\)')

    def test_phone_more_menu_and_composer_clear_the_fixed_dock(self) -> None:
        phone = re.search(r"@media \(max-width:480px\) \{([\s\S]*?)\n\}", STYLES)
        self.assertIsNotNone(phone)
        phone_css = phone.group(1)
        self.assertIn("--phone-dock-clearance: calc(70px + env(safe-area-inset-bottom))", phone_css)
        self.assertIn(".composer { padding-bottom:var(--phone-dock-clearance); }", phone_css)
        embedded = re.search(r"html\[data-embedded=\"ha\"\] \.more-items \{([^}]*)\}", STYLES)
        self.assertIsNotNone(embedded)
        self.assertIn("bottom:calc(58px + env(safe-area-inset-bottom))", embedded.group(1))
        self.assertNotIn("top:calc(100%", embedded.group(1))
        self.assertRegex(STYLES, r"html\[data-embedded=\"ha\"\] \.composer\s*\{[^}]*var\(--phone-dock-clearance\)")
        self.assertRegex(STYLES, r"body\[data-view=\"chat\"\] \.composer\s*\{[^}]*var\(--phone-dock-clearance\)")

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_more_menu_interactions(self):
        script = """
const assert = require("node:assert/strict");
const listeners = {};
function eventTarget() {
  return { addEventListener(k, fn) { (this.listeners ||= {})[k] = fn; },
    dispatch(k, event = {}) { this.listeners?.[k]?.(event); } };
}
const items = eventTarget();
const summary = {hidden:true, focused:false, focus() { this.focused = true; }};
const menu = eventTarget();
let menuOpen = false;
Object.defineProperty(menu, "open", {
  get() { return menuOpen; },
  set(value) { menuOpen = Boolean(value); this.dispatch("toggle"); }
});
Object.assign(menu, {
  querySelector(s) { return s === "summary" ? summary : items; },
  appendChild(node) { this.inside = node; }, after(node) { this.inside = null; },
  contains(node) { return node === items || node === summary; }
});
const phoneMoreButton = eventTarget();
Object.assign(phoneMoreButton, {
  attributes: {}, focused:false,
  setAttribute(name, value) { this.attributes[name] = value; },
  contains(node) { return node === this; },
  focus() { this.focused = true; },
  click() { this.dispatch("click", {target:this}); }
});
const media = {matches:true, addEventListener(k, fn) { listeners[k] = fn; }};
const window = {matchMedia() { return media; }};
const document = {querySelector(s) {
  if (s === ".more-menu") return menu;
  if (s === "#phone-more") return phoneMoreButton;
  return undefined;
}, addEventListener(k, fn) { listeners[k] = fn; }};
""" + APP[APP.index("const moreMenu ="):APP.index("showView(document.body.dataset.view", APP.index("const moreMenu ="))] + """
assert.equal(menu.open, false);
assert.equal(menu.inside, items);
assert.equal(phoneMore.attributes["aria-expanded"], "false");
phoneMore.click();
assert.equal(menu.open, true);
assert.equal(phoneMore.attributes["aria-expanded"], "true");
listeners.pointerdown({target:phoneMore});
assert.equal(menu.open, true);
const action = {closest(selector) { return selector === "button" ? this : null; }};
items.dispatch("click", {target:action});
assert.equal(menu.open, false);
assert.equal(phoneMore.focused, true);
phoneMore.focused = false;
phoneMore.click();
assert.equal(menu.open, true);
listeners.keydown({key:"Escape"});
assert.equal(menu.open, false);
assert.equal(phoneMore.focused, true);
assert.equal(summary.focused, false);
listeners.pointerdown({target:{}});
assert.equal(menu.open, false);
media.matches = false;
listeners.change();
assert.equal(menu.inside, null);
assert.equal(menu.open, false);
assert.equal(phoneMore.attributes["aria-expanded"], "false");
media.matches = true;
listeners.change();
assert.equal(menu.open, false);
assert.equal(menu.inside, items);
"""
        subprocess.run(["node", "-e", script], check=True)

    def test_trips_and_jobs_cards_stay_in_one_column(self) -> None:
        # Every rule counts, including later ones that would win and those in media queries.
        rules = re.findall(r"\.insights-content\s*\{([^}]*)\}", STYLES)
        columns = [value.strip() for rule in rules for value in re.findall(r"grid-template-columns\s*:\s*([^;]+)", rule)]
        self.assertTrue(columns)
        for value in columns:
            self.assertIn(value, {"1fr", "minmax(0,1fr)"})
        # The dialog itself sets the width and scrolls; no older panel rules on top of it.
        self.assertNotRegex(STYLES, r"\.(?:insights|capabilities)-panel\b")


if __name__ == "__main__":
    unittest.main()
