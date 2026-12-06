"""install.sh reports unclaimed Signal K / Home Assistant owner accounts (read-only, never fails)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "install.sh").read_text()
BLOCK = SOURCE[SOURCE.index("# BEGIN firstrun-check"):SOURCE.index("# END firstrun-check")]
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

# Fake curl: answers from files named after the probed path; a missing file means unreachable.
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


@unittest.skipUnless(BASH, "bash not available")
class FirstRunCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        bindir = self.dir / "bin"
        bindir.mkdir()
        (bindir / "curl").write_text(FAKE_CURL)
        (bindir / "sleep").write_text("#!/bin/sh\necho sleep >> \"$FAKE_DIR/sleeps\"\n")
        for name in ("curl", "sleep"):
            (bindir / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
        self.env["PATH"] = f"{bindir}:{self.env.get('PATH', '/usr/bin:/bin')}"
        self.env["FAKE_DIR"] = str(self.dir)

    def answer(self, name, body):
        (self.dir / name).write_text(body)

    def run_check(self, mode="docker", ha="true", data=""):
        script = "set -euo pipefail\n" + BLOCK + (
            'firstrun_account_check "$1" http://127.0.0.1:3000 "$2" http://127.0.0.1:8123 "$3"\n'
            'echo RC=$?\n')
        proc = subprocess.run([BASH, "-c", script, "_", mode, ha, data],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("RC=0", proc.stdout)
        return proc.stdout

    def sleeps(self):
        path = self.dir / "sleeps"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_ha_404_while_up_is_claimed_without_retries(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant.status", "404")
        self.answer("ha_api.status", "401")
        out = self.run_check()
        self.assertIn("Home Assistant: owner account already exists.", out)
        self.assertEqual(self.sleeps(), 0)

    def test_ha_404_while_down_is_retried_and_unknown(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant.status", "404")
        out = self.run_check()
        self.assertIn("could not confirm whether Home Assistant has an owner account", out)
        calls = (self.dir / "calls").read_text().splitlines()
        self.assertEqual(calls.count("http://127.0.0.1:8123/api/onboarding"), 6)

    def test_ha_onboarding_storage_is_read_first(self):
        self.answer("signalk", SK_CLAIMED)
        storage = self.dir / "data/homeassistant/.storage"
        storage.mkdir(parents=True)
        (storage / "onboarding").write_text('{"data":{"done":["user"]}}')
        out = self.run_check(data=str(self.dir / "data"))
        self.assertIn("Home Assistant: owner account already exists.", out)
        self.assertNotIn("/api/onboarding", (self.dir / "calls").read_text())

    def test_both_unclaimed_warn(self):
        self.answer("signalk", SK_UNCLAIMED)
        self.answer("homeassistant", HA_UNCLAIMED)
        out = self.run_check()
        self.assertIn("WARNING: Signal K has no owner account yet: http://127.0.0.1:3000", out)
        self.assertIn("WARNING: Home Assistant has no owner account yet: http://127.0.0.1:8123", out)
        self.assertIn("first person to open it becomes the owner", out)
        self.assertEqual(self.sleeps(), 0)

    def test_both_claimed_no_warning(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant", HA_CLAIMED)
        out = self.run_check()
        self.assertNotIn("WARNING", out)
        self.assertIn("Signal K: owner account already exists.", out)
        self.assertIn("Home Assistant: owner account already exists.", out)

    def test_unreachable_soft_note_bounded_retries(self):
        out = self.run_check()
        self.assertNotIn("WARNING", out)
        self.assertIn("Note: could not confirm whether Signal K", out)
        self.assertIn("Note: could not confirm whether Home Assistant", out)
        calls = (self.dir / "calls").read_text().splitlines()
        self.assertEqual(len(calls), 12)  # 6 attempts per service
        self.assertEqual(self.sleeps(), 10)  # no sleep after the last attempt

    def test_unparseable_home_assistant_is_unknown(self):
        self.answer("signalk", SK_CLAIMED)
        self.answer("homeassistant", "<html>not json</html>")
        out = self.run_check()
        self.assertNotIn("WARNING", out)
        self.assertIn("Note: could not confirm whether Home Assistant", out)

    def test_signalk_security_off_warns_without_retry(self):
        self.answer("signalk", SK_NO_SECURITY)
        out = self.run_check(ha="false")
        self.assertIn("WARNING: Signal K has no security enabled: anyone on the network can change settings", out)
        self.assertNotIn("Note: could not confirm whether Signal K", out)
        calls = (self.dir / "calls").read_text().splitlines()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.sleeps(), 0)

    def test_signalk_users_exist_without_nousers_key_is_claimed(self):
        # Observed on Signal K 2.27.0 with security on and an admin account: no noUsers key.
        for body in (SK_CLAIMED, SK_CLAIMED_EXPLICIT):
            (self.dir / "calls").unlink(missing_ok=True)
            self.answer("signalk", body)
            out = self.run_check(ha="false")
            self.assertIn("Signal K: owner account already exists.", out)
            self.assertNotIn("could not confirm", out)
            self.assertEqual(len((self.dir / "calls").read_text().splitlines()), 1)

    def test_signalk_parsed_but_indeterminate_soft_note_without_retry(self):
        self.answer("signalk", SK_UNRECOGNIZED)
        out = self.run_check(ha="false")
        self.assertNotIn("WARNING", out)
        self.assertIn("Note: could not confirm whether Signal K", out)
        self.assertIn("answered, but not in a form VesselStack recognizes", out)
        self.assertNotIn("unreachable", out)
        self.assertEqual(len((self.dir / "calls").read_text().splitlines()), 1)
        self.assertEqual(self.sleeps(), 0)

    def test_signalk_unparseable_is_retried(self):
        self.answer("signalk", "<html>starting</html>")
        out = self.run_check(ha="false")
        self.assertNotIn("WARNING", out)
        self.assertIn("Note: could not confirm whether Signal K", out)
        self.assertIn("unreachable or gave no JSON answer", out)
        self.assertEqual(len((self.dir / "calls").read_text().splitlines()), 6)
        self.assertEqual(self.sleeps(), 5)

    def test_home_assistant_disabled_not_probed(self):
        self.answer("signalk", SK_CLAIMED)
        out = self.run_check(ha="false")
        self.assertNotIn("Home Assistant", out)
        calls = (self.dir / "calls").read_text()
        self.assertNotIn("/api/onboarding", calls)

    def test_native_signalk_reminder_only(self):
        self.answer("signalk", SK_UNCLAIMED)
        out = self.run_check(mode="native", ha="false")
        self.assertIn("Reminder: if Signal K has no admin account yet", out)
        self.assertNotIn("WARNING", out)
        self.assertFalse((self.dir / "calls").exists())

    def test_existing_signalk_skipped(self):
        out = self.run_check(mode="existing", ha="false")
        self.assertNotIn("Signal K", out)
        self.assertFalse((self.dir / "calls").exists())

    def test_installer_calls_check_only_after_start(self):
        call = SOURCE.index('firstrun_account_check "$SIGNALK_MODE"')
        self.assertGreater(call, SOURCE.index("# END firstrun-check"))
        self.assertGreater(call, SOURCE.rindex('echo "Control panel:'))
        guard = SOURCE.rindex('if [ "$START" -eq 1 ]; then', 0, call)
        self.assertGreater(guard, SOURCE.index("# END firstrun-check"))

    def test_installer_kicks_off_token_request_after_start(self):
        call = SOURCE.index('signalk_token_kickoff "$SIGNALK_MODE"')
        self.assertGreater(call, SOURCE.index("# END firstrun-check"))
        guard = SOURCE.rindex('if [ "$START" -eq 1 ]; then', 0, call)
        self.assertGreater(guard, SOURCE.index("# END firstrun-check"))
        self.assertIn('"${SIGNALK_READ_TOKEN:+set}"', SOURCE[call:call + 200])


SK_NEEDS_TOKEN = {"status": "notLoggedIn", "authenticationRequired": True, "readOnlyAccess": False,
                  "allowDeviceAccessRequests": True}  # users exist: Signal K omits noUsers
FAKE_CTL = """#!/bin/sh
echo "$*" >> "$FAKE_DIR/ctl_calls"
echo "fake vesselstackctl output"
exit "${FAKE_CTL_RC:-3}"
"""


@unittest.skipUnless(BASH, "bash not available")
class SignalKTokenKickoff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        bindir = self.dir / "bin"
        bindir.mkdir()
        (bindir / "curl").write_text(FAKE_CURL)
        (bindir / "curl").chmod(0o755)
        ctl = self.dir / "vesselstackctl"
        ctl.write_text(FAKE_CTL)
        ctl.chmod(0o755)
        self.state = self.dir / "state"
        self.state.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
        self.env.update(PATH=f"{bindir}:{self.env.get('PATH', '/usr/bin:/bin')}", FAKE_DIR=str(self.dir),
                        VESSELSTACK_CTL=str(ctl), VESSELSTACK_SK_TOKEN_DIR=str(self.state))

    def login_status(self, **changes):
        import json
        (self.dir / "signalk").write_text(json.dumps({**SK_NEEDS_TOKEN, **changes}))

    def kickoff(self, mode="docker", has_token=""):
        script = "set -euo pipefail\n" + BLOCK + (
            'signalk_token_kickoff "$1" http://127.0.0.1:3000 "$2"\necho RC=$?\n')
        proc = subprocess.run([BASH, "-c", script, "_", mode, has_token],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("RC=0", proc.stdout)
        return proc.stdout

    def ctl_calls(self):
        path = self.dir / "ctl_calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_conditions_met_requests_once(self):
        self.login_status()
        for mode in ("docker", "native"):
            (self.dir / "ctl_calls").unlink(missing_ok=True)
            out = self.kickoff(mode)
            self.assertEqual(self.ctl_calls(), ["signalk-token request"])
            self.assertIn("fake vesselstackctl output", out)
            self.assertNotIn("did not complete", out)  # 3 = waiting for approval is normal

    def test_not_requested_when_not_needed(self):
        cases = [({}, "set", None), ({}, "", "pending.json"), ({}, "", "declined"),
                 ({"readOnlyAccess": True}, "", None), ({"allowDeviceAccessRequests": False}, "", None),
                 ({"authenticationRequired": False}, "", None)]
        for changes, token, marker in cases:
            with self.subTest(changes=changes, token=token, marker=marker):
                for name in ("pending.json", "declined"):
                    (self.state / name).unlink(missing_ok=True)
                if marker:
                    (self.state / marker).write_text("{}")
                self.login_status(**changes)
                self.kickoff(has_token=token)
                self.assertEqual(self.ctl_calls(), [])

    def test_unreachable_or_unparseable_signalk_not_requested(self):
        self.kickoff()
        (self.dir / "signalk").write_text("<html>")
        self.kickoff()
        self.assertEqual(self.ctl_calls(), [])

    def test_request_failure_is_not_fatal(self):
        self.login_status()
        self.env["FAKE_CTL_RC"] = "4"
        out = self.kickoff()
        self.assertEqual(self.ctl_calls(), ["signalk-token request"])
        self.assertIn("did not complete (exit 4)", out)

    def test_existing_mode_prints_hint_only(self):
        self.login_status()
        out = self.kickoff(mode="existing")
        self.assertIn("signalk-token request", out)
        self.assertEqual(self.ctl_calls(), [])
        self.assertFalse((self.dir / "calls").exists())
        self.assertNotIn("signalk-token", self.kickoff(mode="existing", has_token="set"))


if __name__ == "__main__":
    unittest.main()
