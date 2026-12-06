"""First-run owner accounts: doctor's check_firstrun_accounts and `vesselstackctl claim` (read-only).

The functions are extracted from scripts/vesselstackctl and run on their own under the bash on PATH with a
fake curl (answers from files named after the probed path; a missing file means unreachable) and a fake
hostname, so this works on any bash. A consistency test runs the installer's firstrun-check parser
(install.sh) and the controller's parser on the same bodies.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"
INSTALLER = (ROOT / "install.sh").read_text()
BLOCK = INSTALLER[INSTALLER.index("# BEGIN firstrun-check"):INSTALLER.index("# END firstrun-check")]
BASH = shutil.which("bash")

# Signal K 2.x getLoginStatus (tokensecurity) for an unauthenticated probe: noUsers appears (true)
# only while security has no users; userLevel/username only for an authenticated request.
SK_UNCLAIMED = ('{"status":"notLoggedIn","readOnlyAccess":false,"authenticationRequired":true,'
                '"allowNewUserRegistration":true,"allowDeviceAccessRequests":true,"noUsers":true}')
SK_CLAIMED = ('{"status":"notLoggedIn","readOnlyAccess":false,"authenticationRequired":true,'
              '"allowNewUserRegistration":false,"allowDeviceAccessRequests":true}')
SK_CLAIMED_EXPLICIT = '{"status":"notLoggedIn","readOnlyAccess":false,"authenticationRequired":true,"noUsers":false}'
SK_UNRECOGNIZED = '{"status":"notLoggedIn"}'
SK_NO_SECURITY = '{"status":"notLoggedIn","readOnlyAccess":false,"authenticationRequired":false}'
HA_UNCLAIMED = '[{"step":"user","done":false},{"step":"core_config","done":false}]'
HA_CLAIMED = '[{"step":"user","done":true},{"step":"core_config","done":true}]'

FUNCTIONS = ("url_host_port", "claim_classify", "claim_ha_up", "claim_probe", "claim_services", "check_firstrun_accounts",
             "claim_report", "claim_command")

# A file NAME.second (when present) answers from the second probe of that path on.
FAKE_CURL = r"""#!/bin/sh
w=; o=; prev=
for a in "$@"; do
    case "$prev" in -w) w=$a ;; -o) o=$a ;; esac
    prev=$a; url=$a
done
echo "$url" >> "$FAKE_DIR/calls"
case "$url" in
    */skServer/loginStatus) f=$FAKE_DIR/signalk ;;
    */api/onboarding) f=$FAKE_DIR/homeassistant ;;
    */api/) f=$FAKE_DIR/ha_api ;;
    */manifest.json) f=$FAKE_DIR/ha_manifest ;;
    *) exit 22 ;;
esac
n=$(grep -cxF "$url" "$FAKE_DIR/calls")
if [ "$n" -ge 2 ] && [ -f "$f.second" ]; then f=$f.second; fi
emit() { [ -n "$w" ] && printf '%b' "$(printf '%s' "$w" | sed "s/%{http_code}/$1/")"; return 0; }
if [ -f "$f.status" ]; then emit "$(cat "$f.status")"; exit 0; fi
if [ ! -f "$f" ]; then emit 000; exit 7; fi
[ -n "$o" ] || cat "$f"
emit 200
"""


def extract(name):
    text = CONTROLLER.read_text()
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in {CONTROLLER}")
    return match.group(0)


@unittest.skipUnless(BASH, "bash not available")
class ClaimTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        bindir = self.dir / "bin"
        bindir.mkdir()
        (bindir / "curl").write_text(FAKE_CURL)
        (bindir / "hostname").write_text("#!/bin/sh\necho boatpi.example\n")
        for name in ("curl", "hostname"):
            (bindir / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("TMPDIR", "VESSELSTACK_DISABLED_COMPONENTS", "VESSELSTACK_CLAIM_INTERVAL")}
        self.env.update(PATH=f"{bindir}:{self.env.get('PATH', '/usr/bin:/bin')}", FAKE_DIR=str(self.dir),
                        SIGNALK_MODE="docker", SIGNALK_URL="http://127.0.0.1:3000",
                        HOME_ASSISTANT_URL="http://127.0.0.1:8123/")

    def answer(self, name, body):
        (self.dir / name).write_text(body)

    def run_fn(self, call, **env):
        script = "set -euo pipefail\n" + "".join(extract(n) for n in FUNCTIONS) + call + "\n"
        return subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                              env=dict(self.env, **env), timeout=60)

    def calls(self):
        path = self.dir / "calls"
        return path.read_text().splitlines() if path.exists() else []

    # doctor
    def test_doctor_claimed_passes(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("check_firstrun_accounts")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK   Signal K owner account exists (http://127.0.0.1:3000)", r.stdout)
        self.assertIn("OK   Home Assistant owner account exists (http://127.0.0.1:8123)", r.stdout)
        self.assertEqual(r.stderr, "")

    def test_doctor_unclaimed_fails_per_service(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("homeassistant", HA_UNCLAIMED)
        r = self.run_fn("check_firstrun_accounts")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL Signal K has no owner account yet (http://127.0.0.1:3000): the first visitor "
                      "becomes owner; run: sudo vesselstackctl claim", r.stderr)
        self.assertIn("FAIL Home Assistant has no owner account yet (http://127.0.0.1:8123)", r.stderr)

    def test_doctor_security_off_fails(self):
        self.answer("signalk", SK_NO_SECURITY)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("check_firstrun_accounts")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL Signal K has no security enabled (http://127.0.0.1:3000)", r.stderr)

    def test_doctor_signalk_users_exist_without_nousers_key(self):
        for body in (SK_CLAIMED, SK_CLAIMED_EXPLICIT):
            self.answer("signalk", body)
            self.answer("homeassistant", HA_CLAIMED)
            r = self.run_fn("check_firstrun_accounts")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("OK   Signal K owner account exists (http://127.0.0.1:3000)", r.stdout)
            self.assertEqual(r.stderr, "")

    def test_doctor_unrecognized_answer_is_not_called_unreachable(self):
        self.answer("signalk", SK_UNRECOGNIZED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("check_firstrun_accounts")
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN could not confirm whether Signal K has an owner account (http://127.0.0.1:3000 "
                      "answered, but not in a form VesselStack recognizes)", r.stderr)
        self.assertNotIn("unreachable", r.stderr)
        c = self.run_fn("claim_command")
        self.assertEqual(c.returncode, 2)
        self.assertIn("Signal K        unknown: http://127.0.0.1:3000 answered, but not in a form", c.stdout)

    def test_doctor_unreachable_warns_after_one_attempt(self):
        r = self.run_fn("check_firstrun_accounts")
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN could not confirm whether Signal K has an owner account", r.stderr)
        self.assertIn("WARN could not confirm whether Home Assistant has an owner account", r.stderr)
        self.assertIn("(http://127.0.0.1:3000 unreachable or gave no JSON answer)", r.stderr)
        self.assertEqual(self.calls(), ["http://127.0.0.1:3000/skServer/loginStatus",
                                        "http://127.0.0.1:8123/api/onboarding"])

    def test_doctor_skips_disabled_ha_native_and_existing(self):
        self.answer("homeassistant", HA_UNCLAIMED)
        r = self.run_fn("check_firstrun_accounts", SIGNALK_MODE="native",
                        VESSELSTACK_DISABLED_COMPONENTS="grafana,homeassistant")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("INFO Signal K (native) owner account not checked", r.stdout)
        self.assertNotIn("Home Assistant", r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.run_fn("check_firstrun_accounts", SIGNALK_MODE="existing")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Signal K", r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["http://127.0.0.1:8123/api/onboarding"])

    def test_doctor_runs_the_check(self):
        self.assertIn("check_firstrun_accounts || failed=1", extract("doctor_stack"))
        self.assertIn("claim_services", extract("check_firstrun_accounts"))

    # claim
    def test_claim_all_claimed_exits_0(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claimed: an owner account exists", r.stdout)
        self.assertIn("Nothing left to claim.", r.stdout)

    def test_claim_unclaimed_shows_lan_address_and_exits_1(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Signal K        UNCLAIMED: the first visitor becomes the owner", r.stdout)
        self.assertIn("http://127.0.0.1:3000", r.stdout)
        self.assertIn("from another device: http://boatpi.local:3000 (that browser must be able to reach", r.stdout)
        self.assertNotIn("boatpi.local:8123", r.stdout)

    def test_claim_lan_url_is_shown_as_is(self):
        self.answer("homeassistant", HA_UNCLAIMED)
        r = self.run_fn("claim_command", SIGNALK_MODE="existing", HOME_ASSISTANT_URL="http://192.0.2.5:8123")
        self.assertEqual(r.returncode, 1)
        self.assertIn("http://192.0.2.5:8123", r.stdout)
        self.assertNotIn(".local", r.stdout)

    def test_claim_security_off_exits_1(self):
        self.answer("signalk", SK_NO_SECURITY)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command")
        self.assertEqual(r.returncode, 1)
        self.assertIn("SECURITY OFF", r.stdout)

    def test_claim_unknown_exits_2_but_unclaimed_wins(self):
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Signal K        unknown: could not read the claim status", r.stdout)
        self.answer("homeassistant", HA_UNCLAIMED)
        self.assertEqual(self.run_fn("claim_command").returncode, 1)

    def test_claim_nothing_to_claim(self):
        r = self.run_fn("claim_command", SIGNALK_MODE="existing", VESSELSTACK_DISABLED_COMPONENTS="homeassistant")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Nothing to claim", r.stdout)
        r = self.run_fn("claim_command", SIGNALK_MODE="native", VESSELSTACK_DISABLED_COMPONENTS="homeassistant")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not checked (native server)", r.stdout)
        self.assertEqual(self.calls(), [])
        r = self.run_fn("check_firstrun_accounts", SIGNALK_MODE="native", SIGNALK_URL="",
                        VESSELSTACK_DISABLED_COMPONENTS="homeassistant")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("the first visitor to the Signal K web UI becomes owner", r.stdout)

    def test_claim_wait_returns_when_claimed_on_second_probe(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("signalk.second", SK_CLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command --wait 30", VESSELSTACK_CLAIM_INTERVAL="0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls().count("http://127.0.0.1:3000/skServer/loginStatus"), 2)
        self.assertIn("UNCLAIMED", r.stdout)
        self.assertIn("Waiting up to 30 s", r.stdout)
        self.assertIn("Signal K        claimed", r.stdout)

    def test_claim_wait_times_out_with_1(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command --wait 0", VESSELSTACK_CLAIM_INTERVAL="0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Still not claimed after waiting 0 s", r.stderr)

    def test_url_host_port_handles_ipv6_brackets_and_https(self):
        cases = {
            "http://[::1]:3000/": "[::1] 3000",
            "http://[::1]/": "[::1] 80",
            "http://[fd00::5]:8123": "[fd00::5] 8123",
            "https://boat.example": "boat.example 443",
            "HTTPS://[::1]/path": "[::1] 443",
            "https://boat.example:8443": "boat.example 8443",
            "http://user@127.0.0.1:8123/x": "127.0.0.1 8123",
            "http://boat.example": "boat.example 80",
        }
        for url, expected in cases.items():
            with self.subTest(url):
                r = self.run_fn(f"url_host_port '{url}' 80")
                self.assertEqual(r.stdout.strip(), expected, r.stderr)

    def test_claim_ipv6_loopback_shows_lan_address(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        r = self.run_fn("claim_command", SIGNALK_URL="http://[::1]:3000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("from another device: http://boatpi.local:3000", r.stdout)

    @unittest.skipIf(os.geteuid() == 0, "needs a normal user")
    def test_claim_without_root_exits_3_and_says_sudo(self):
        r = subprocess.run([BASH, str(CONTROLLER), "claim"], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("could not read the VesselStack settings", r.stderr)
        self.assertIn("sudo vesselstackctl claim", r.stderr)
        self.assertEqual(self.calls(), [])
        # As root, settings that cannot be read or loaded are also 3 for claim (1 for every other command).
        text = CONTROLLER.read_text()
        self.assertIn('if [ "${command:-}" = claim ]; then echo "Run with sudo: sudo vesselstackctl claim" >&2; exit 3; fi', extract("load_config"))
        self.assertIn('[ "${command:-}" != claim ] || exit 3', extract("config_load_failed"))
        self.assertIn('[ "$command" = claim ] && [ "$(id -u)" -ne 0 ]', text)

    def test_claim_bad_option(self):
        self.assertEqual(self.run_fn("claim_command --bogus").returncode, 2)
        self.assertEqual(self.run_fn("claim_command --wait=abc").returncode, 2)
        r = self.run_fn("claim_command --help")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_claim_is_wired_and_read_only(self):
        text = CONTROLLER.read_text()
        self.assertIn('    claim) claim_command "$@" ;;', text)
        self.assertIn("  claim [--wait [SECONDS]]", extract("usage"))
        self.assertIn("|claim|", extract("command_needs_lifecycle_lock"))
        body = "".join(extract(n) for n in FUNCTIONS[1:])
        for word in ("POST", "-X", "--data", "-d ", "set_env_key"):
            self.assertNotIn(word, body)

    # Home Assistant after a restart: /api/onboarding is gone (404) once onboarding is finished.
    def ha_state(self, **env):
        result = self.run_fn("claim_services", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [l.split("\t") for l in result.stdout.splitlines() if l.startswith("Home Assistant")]
        return lines[0][2]

    def test_ha_404_while_api_answers_401_is_claimed(self):
        self.answer("homeassistant.status", "404")
        self.answer("ha_api.status", "401")
        self.assertEqual(self.ha_state(), "claimed")
        self.assertEqual(self.calls().count("http://127.0.0.1:8123/api/onboarding"), 1)

    def test_ha_404_while_manifest_answers_is_claimed(self):
        self.answer("homeassistant.status", "404")
        self.answer("ha_manifest", "{}")
        self.assertEqual(self.ha_state(), "claimed")

    def test_ha_404_without_a_running_home_assistant_stays_unknown(self):
        self.answer("homeassistant.status", "404")
        self.answer("ha_api.status", "502")
        self.assertEqual(self.ha_state(), "unknown")
        self.answer("signalk", SK_CLAIMED)
        result = self.run_fn("check_firstrun_accounts")
        self.assertIn("WARN could not confirm whether Home Assistant", result.stderr)

    def test_ha_other_http_errors_stay_unknown(self):
        self.answer("homeassistant.status", "500")
        self.answer("ha_api.status", "401")
        self.assertEqual(self.ha_state(), "unknown")

    def test_ha_onboarding_storage_user_done_is_claimed_without_http(self):
        storage = self.dir / "data/homeassistant/.storage"
        storage.mkdir(parents=True)
        (storage / "onboarding").write_text('{"version":4,"key":"onboarding","data":{"done":["user","core_config"]}}')
        self.assertEqual(self.ha_state(VESSELSTACK_DATA=str(self.dir / "data")), "claimed")
        self.assertNotIn("http://127.0.0.1:8123/api/onboarding", self.calls())

    def test_ha_onboarding_storage_without_user_falls_back_to_http(self):
        storage = self.dir / "data/homeassistant/.storage"
        storage.mkdir(parents=True)
        (storage / "onboarding").write_text('{"data":{"done":[]}}')
        self.answer("homeassistant", HA_UNCLAIMED)
        self.assertEqual(self.ha_state(VESSELSTACK_DATA=str(self.dir / "data")), "unclaimed")
        # Missing storage file: HTTP decides.
        self.answer("homeassistant", HA_CLAIMED)
        self.assertEqual(self.ha_state(VESSELSTACK_DATA=str(self.dir / "missing")), "claimed")

    def test_claim_after_ha_restart_exits_0(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant.status", "404")
        self.answer("ha_api.status", "401")
        result = self.run_fn("check_firstrun_accounts")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK   Home Assistant owner account exists", result.stdout)

    # The installer and the controller classify the same bodies the same way.
    def test_parser_matches_installer(self):
        bodies = {
            "signalk": [SK_UNCLAIMED, SK_CLAIMED, SK_CLAIMED_EXPLICIT, SK_NO_SECURITY, SK_UNRECOGNIZED, "{}",
                        '{"noUsers":null}', '{"noUsers":null,"authenticationRequired":true}', "[]", '"x"',
                        "not json", "", '{"authenticationRequired":true}'],
            "homeassistant": [HA_UNCLAIMED, HA_CLAIMED, "[]", "{}", '[{"step":"core_config","done":true}]',
                              '[{"step":"user"}]', "not json", ""],
            "homeassistant-storage": ['{"data":{"done":["user","core_config"]}}', '{"data":{"done":[]}}',
                                      '{"data":{"done":"user"}}', '{"data":[]}', "[]", "{}", "not json", ""],
        }
        for kind, samples in bodies.items():
            for body in samples:
                env = dict(self.env, BODY=body, KIND=kind)
                installer = subprocess.run(
                    [BASH, "-c", BLOCK + 'firstrun_account_check "" "" false ""\n'
                     'printf "%s" "$BODY" | firstrun_classify "$KIND"\n'],
                    capture_output=True, text=True, env=env, timeout=30)
                controller = subprocess.run(
                    [BASH, "-c", extract("claim_classify") + 'printf "%s" "$BODY" | claim_classify "$KIND"\n'],
                    capture_output=True, text=True, env=env, timeout=30)
                self.assertEqual(installer.returncode, 0, installer.stderr)
                self.assertTrue(installer.stdout.strip(), (kind, body))
                self.assertEqual(installer.stdout, controller.stdout, (kind, body))


if __name__ == "__main__":
    unittest.main()
