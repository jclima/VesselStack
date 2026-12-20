import re
import unittest
from pathlib import Path


CSS = (Path(__file__).resolve().parents[1] / "wizard" / "styles.css").read_text()
APP = (Path(__file__).resolve().parents[1] / "wizard" / "app.js").read_text()


class WizardStylesTests(unittest.TestCase):
    def test_signal_k_mode_choices_and_help_copy(self):
        self.assertIn("['docker','VesselStack runs Signal K']", APP)
        self.assertNotIn("VesselStack runs Signal K (recommended)", APP)
        self.assertIn("['existing','Use your existing Signal K server']", APP)
        self.assertIn("['native','Install Signal K on your computer']", APP)
        self.assertIn("Let VesselStack run Signal K for you, use a server you already have, or install Signal K directly on your boat computer.", APP)
        self.assertRegex(APP, r"selectField\('SIGNALK_MODE'[\s\S]*?\n\s*<p class=\"hint\" id=\"signalk-mode-help\">")

    def test_script_focused_panel_heading_has_only_scoped_suppression(self):
        self.assertIn('#panel h2[tabindex="-1"]:focus { outline:none; }', CSS)
        self.assertNotIn("h2:focus { outline:none; }", CSS)

    def test_mobile_step_names_remain_visible_and_steps_equal(self):
        self.assertNotIn("nav li.active { flex:3; }", CSS)
        self.assertNotIn("nav li:not(.active) .name", CSS)
        self.assertRegex(CSS, r"nav li \{ flex:1; min-width:0;")

    def test_text_and_select_controls_share_explicit_geometry(self):
        self.assertRegex(
            CSS,
            r"input,select \{ display:block; width:100%; height:2\.75rem; min-height:2\.75rem; margin-bottom:1rem; padding:\.6rem \.75rem;",
        )
        self.assertIn("select { appearance:none; }", CSS)
        self.assertIn(".select-wrap select { padding-right:2.25rem; }", CSS)

    def test_select_wrapper_draws_noninteractive_chevron(self):
        self.assertRegex(CSS, r"\.select-wrap \{ position:relative; \}")
        self.assertRegex(CSS, r"\.select-wrap::after \{[^}]*pointer-events:none;")
        self.assertRegex(CSS, r"\.select-wrap::after \{[^}]*border-right:2px solid var\(--muted\);")

    def test_help_spacing_is_scoped_to_controls(self):
        self.assertIn("input + .hint,select + .hint,.select-wrap + .hint { margin-top:-.65rem; }", CSS)

    def test_pre_wraps_long_commands_without_losing_command_text(self):
        pre = re.search(r"^pre \{([^}]*)\}", CSS, re.MULTILINE)
        self.assertIsNotNone(pre)
        self.assertIn("white-space:pre-wrap", pre.group(1))
        self.assertIn("overflow-wrap:anywhere", pre.group(1))
        self.assertIn("--config ${savedPath}", APP)

    def test_saved_commands_use_text_nodes_and_hanging_indents(self):
        self.assertIn('id="install-commands" class="command-list"', APP)
        self.assertIn("commands.forEach((command, index)", APP)
        self.assertIn('line.textContent = command', APP)
        self.assertIn('list.appendChild(document.createTextNode("\\n"))', APP)
        self.assertRegex(CSS, r"\.command-list \{[^}]*white-space:normal;")
        command_rule = re.search(r"\.command-list \.command-line \{([^}]*)\}", CSS)
        self.assertIsNotNone(command_rule)
        for declaration in ("display:block", "margin:.2rem 0", "padding-left:1rem", "text-indent:-1rem", "white-space:pre-wrap", "overflow-wrap:anywhere"):
            self.assertIn(declaration, command_rule.group(1))

    def test_choice_with_other_uses_existing_select_styles_and_hidden_input(self):
        self.assertIn("[hidden] { display:none !important; }", CSS)
        self.assertIn("const OTHER_CHOICE='__other__'", APP)
        for field in ("BOAT_TYPE", "BOAT_TIMEZONE", "SOCKETCAN_INTERFACE", "VESSELSTACK_UNTRUSTED_INTERFACE"):
            self.assertIn(f"choiceField('{field}'", APP)
        self.assertIn("Other…", APP)
        self.assertIn("field('SIGNALK_URL'", APP)

    def test_detail_summaries_match_field_label_size(self):
        summary = re.search(r"details > summary \{([^}]*)\}", CSS)
        self.assertIsNotNone(summary)
        self.assertIn("font-size:.88rem", summary.group(1))


if __name__ == "__main__":
    unittest.main()
