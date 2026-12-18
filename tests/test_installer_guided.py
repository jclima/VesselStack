"""Run the guided installer's health check against the real doctor with fake services."""

import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = (ROOT / "scripts/vesselstackctl").read_text()
GUIDED = (ROOT / "scripts/get-vesselstack.sh").read_text()


def function(source, name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", source, re.M | re.S).group()


class GuidedInstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctl = Path(tmp.name) / "vesselstackctl"
        doctor = function(CTL, "doctor_stack")
        # Only the owner account probe, result classification and exit codes are under test.
        checks = set(re.findall(r"\bcheck_[a-z_]+\b", doctor)) - {"check_firstrun_accounts"}
        stubs = "".join(f"{name}() {{ :; }}\n" for name in sorted(checks))
        self.ctl.write_text("""#!/bin/bash
set -eu
[ "$1" = doctor ] || exit 0
COMPOSE=(true)
VESSELSTACK_DATA=/tmp
docker() { :; }
systemctl() { :; }
sha256sum() { :; }
df() { printf 'filesystem\\nvolume 0 0 2000000\\n'; }
disk_usage_warning() { echo 'WARN test warning' >&2; }
component_versions_lines() { :; }
status_stack() { [ "$SERVICE" = up ]; }
claim_services() {
    printf 'Signal K\\tlocal\\t%s\\nHome Assistant\\tlocal\\t%s\\n' "$SK" "$HA"
}
""" + stubs + function(CTL, "check_firstrun_accounts") + doctor + "doctor_stack\n")
        self.ctl.chmod(0o700)

    def guided(self, sk="unclaimed", ha="unclaimed", service="up"):
        # Bypass everything that would inspect or change the host. Keep the real
        # plan, doctor retry, final report and main's exit status.
        install = function(GUIDED, "step_install")
        check = install[install.rindex("    ctl=$(find_ctl)"):]
        script = GUIDED.rsplit('\nmain "$@"', 1)[0] + """
parse_args() { VERSION=test; }
cleanup() { :; }
step_check_computer() { :; }
discover_install_root() { :; }
require_terminal_or_options() { :; }
ask_yn() { return 0; }
step_preflight() { :; }
step_prerequisites() { :; }
step_download() { :; }
step_configure() { :; }
find_ctl() { echo "$FAKE_CTL"; }
offer_signin() { :; }
print_access_info() { :; }
step_install() {
    local ctl
""" + check + "\nmain\n"
        token_dir = Path(self.ctl).parent / "signalk-token"
        return subprocess.run(["bash", "-c", script], text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=10,
                              env=dict(PATH=os.environ["PATH"], VESSELSTACK_BOOTSTRAP_DOCTOR_WAIT="0",
                                       FAKE_CTL=str(self.ctl), SK=sk, HA=ha, SERVICE=service,
                                       VESSELSTACK_SK_TOKEN_DIR=str(token_dir)))

    def report(self, *, owner=0, upgrade=0, staged="", installed=None, pending=False):
        """Call only final_report with controlled fresh/upgrade config state."""
        tmp = Path(self.ctl).parent
        staged_path = tmp / "staged.env"
        staged_path.write_text(staged)
        install_root = tmp / "installed"
        (install_root / "config").mkdir(parents=True, exist_ok=True)
        if installed is not None:
            (install_root / "config" / "vesselstack.env").write_text(installed)
        token_dir = tmp / "signalk-token"
        token_dir.mkdir(exist_ok=True)
        (token_dir / "pending.json").unlink(missing_ok=True)
        if pending:
            (token_dir / "pending.json").write_text("{}")
        script = GUIDED.rsplit("\nmain \"$@\"", 1)[0] + """
OWNER_SETUP_PENDING=%s
UPGRADE=%s
ENV_FILE=%s
INSTALL_ROOT=%s
CHANGES=()
final_report
""" % (owner, upgrade, shlex.quote(str(staged_path)), shlex.quote(str(install_root)))
        return subprocess.run(["bash", "-c", script], text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=10,
                              env=dict(PATH=os.environ["PATH"], VESSELSTACK_SK_TOKEN_DIR=str(token_dir)))

    def test_account_setup_is_the_only_failure(self):
        for sk in ("unclaimed", "claimed"):
            result = self.guided(sk=sk)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("Installed. One step left.", result.stdout)
            self.assertIn("WARN test warning", result.stdout)
            self.assertNotIn("FAIL ", result.stdout)
            self.assertEqual(result.stdout.count("VesselStack diagnostics"), 1)
            self.assertNotIn("doctor reported problems", result.stdout)
            self.assertNotIn("RESULT pending-owner-accounts", result.stdout)
            self.assertIn("1. Create your owner accounts: sudo vesselstackctl claim", result.stdout)
            self.assertNotIn("Approve VesselStack read access", result.stdout)

    def test_secure_access_receipt_hides_legacy_urls_and_credentials(self):
        report = function(GUIDED, "print_access_info")
        self.assertIn("print_secure_access_info", report)
        secure_branch = report.split('SECURE_APP_ACCESS', 1)[1]
        self.assertIn("Direct HTTP app URLs and token/credential instructions are hidden", secure_branch)
        self.assertIn("return 0", secure_branch)
        self.assertIn("print_secure_access_info", function(GUIDED, "final_report"))
        self.assertIn("openssl x509 -in \"$secure_dir/ca.crt\" -noout -sha256 -fingerprint", GUIDED)
        self.assertIn("from common.vesselstack_auth import qr_terminal", GUIDED)

    def test_mixed_or_real_failures_still_exit_three(self):
        for case in ({"service": "down"}, {"sk": "nosecurity"}, {"sk": "unknown"},
                     {"sk": "claimed", "ha": "claimed", "service": "down"}):
            with self.subTest(case=case):
                result = self.guided(**case)
                self.assertEqual(result.returncode, 3, result.stdout)
                self.assertIn("doctor reported problems", result.stdout)
                self.assertNotIn("Installed. Two steps left.", result.stdout)
                self.assertEqual(result.stdout.count("VesselStack diagnostics"), 2)

    def test_old_controller_cannot_downgrade_a_failure(self):
        self.ctl.write_text("#!/bin/bash\necho 'FAIL Signal K has no owner account yet'\nexit 1\n")
        result = self.guided()
        self.assertEqual(result.returncode, 3, result.stdout)

    def test_marker_must_be_final_and_match_doctor_status(self):
        for script in ("echo 'RESULT pending-owner-accounts'\necho 'FAIL service'\nexit 1",
                       "echo 'RESULT pending-owner-accounts'\nexit 2"):
            self.ctl.write_text("#!/bin/bash\n" + script + "\n")
            self.assertEqual(self.guided().returncode, 3)

    def test_healthy_install_and_plan(self):
        result = self.guided(sk="claimed", ha="claimed")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("doctor reports a healthy installation", result.stdout)
        self.assertNotIn("Installed. Two steps left.", result.stdout)
        plan = result.stdout.split("Checking health")[0]
        self.assertEqual(re.findall(r"^    (\d)\. ", plan, re.M), list("123456"))
        self.assertRegex(plan, r"\d+ setup questions")
        self.assertIn("minutes", plan)

    def test_final_report_counts_only_real_pending_steps(self):
        cases = [(dict(staged=f"SIGNALK_MODE={mode}\n"), "== Done ==", [])
                 for mode in ("docker", "native", "existing")]
        cases += [
            (dict(owner=1), "Installed. One step left.", ["1. Create your owner accounts"]),
            (dict(owner=1, upgrade=1, installed="SIGNALK_READ_TOKEN=\n"), "Installed. One step left.", ["1. Create your owner accounts"]),
            (dict(pending=True), "Installed. One step left.", ["1. Approve VesselStack read access"]),
            (dict(owner=1, pending=True), "Installed. Two steps left.", ["1. Create your owner accounts", "2. Approve VesselStack read access"]),
        ]
        for kwargs, title, expected in cases:
            with self.subTest(kwargs=kwargs):
                result = self.report(**kwargs)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn(title, result.stdout)
                for text in expected:
                    self.assertIn(text, result.stdout)
                if not kwargs.get("pending"):
                    self.assertNotIn("Approve VesselStack read access", result.stdout)
                if not kwargs.get("owner"):
                    self.assertNotIn("Create your owner accounts", result.stdout)
                self.assertEqual("After setup:" in result.stdout, bool(kwargs.get("owner") or kwargs.get("pending")))
                if kwargs.get("owner") and kwargs.get("pending"):
                    self.assertLess(result.stdout.index("1. Create your owner accounts"),
                                    result.stdout.index("2. Approve VesselStack read access"))

    def test_final_report_configured_token_suppresses_approval(self):
        result = self.report(staged="SIGNALK_READ_TOKEN=staged.token.value\n", pending=True)
        self.assertIn("== Done ==", result.stdout)
        self.assertNotIn("Approve VesselStack read access", result.stdout)

        result = self.report(staged="SIGNALK_READ_TOKEN=\n", installed="SIGNALK_READ_TOKEN=installed.token.value\n",
                             upgrade=1, pending=True)
        self.assertIn("== Done ==", result.stdout)
        self.assertNotIn("Approve VesselStack read access", result.stdout)

    def test_final_report_upgrade_reads_installed_config(self):
        result = self.report(upgrade=1, staged="SIGNALK_READ_TOKEN=staged.token.value\n",
                             installed="SIGNALK_READ_TOKEN=\n", pending=True)
        self.assertIn("Installed. One step left.", result.stdout)
        self.assertIn("Approve VesselStack read access", result.stdout)

    def test_everyday_help_and_network_warning(self):
        help_text = subprocess.check_output(["bash", str(ROOT / "scripts/vesselstackctl"), "--help"], text=True)
        self.assertLess(help_text.index("  urls "), help_text.index("  remote enable"))
        script = """
lan_current_chat_host() { echo 127.0.0.1; }
lan_current_preset() { echo dashboards; }
env_file_value() { :; }
""" + function(CTL, "lan_stack") + "lan_stack\n"
        lan = subprocess.check_output(["bash", "-c", script], text=True)
        for output in (help_text, lan):
            self.assertIn("MQTT_BIND_ADDRESS", output)
            self.assertIn("InfluxDB", output)
            self.assertIn("Prometheus has no login", output)


if __name__ == "__main__":
    unittest.main()
