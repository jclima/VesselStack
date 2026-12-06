"""`vesselstackctl signalk-token request|status|clear`, the Signal K data line and the --quiet lock bypass.

The signalk-token block (between "# BEGIN signalk-token" and "# END signalk-token") is cut from
scripts/vesselstackctl and run under /bin/bash (3.2 on macOS) against the in-process fake Signal K
(tests/fixtures/fake_signalk.py, device access routes) with a fake SYSTEM_ROOT and stub systemctl and docker.
awk, curl and python3 are wrapped by loggers that record their arguments, so the tests prove the token is
never on a command line. GNU-only `chmod/chown --reference` are emulated by stubs on macOS.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
import fake_signalk  # noqa: E402

CONTROLLER_TEXT = (ROOT / "scripts/vesselstackctl").read_text()
BLOCK = CONTROLLER_TEXT[CONTROLLER_TEXT.index("# BEGIN signalk-token"):CONTROLLER_TEXT.index("# END signalk-token")]
BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")
TOKEN = fake_signalk.ACCESS_TOKEN
APPROVE = "approve 'VesselStack read access' with permission Read Only"


def extract(name):
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), CONTROLLER_TEXT, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found")
    return match.group(0)


def logger(real, log):
    return f'#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "{log}"\nexec "{real}" "$@"\n'


CHMOD = """#!/bin/sh
case "$1" in --reference=*) exec "{py}" -c 'import os,stat,sys; os.chmod(sys.argv[2], stat.S_IMODE(os.stat(sys.argv[1]).st_mode))' "${{1#--reference=}}" "$2" ;; esac
exec /bin/chmod "$@"
"""
SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$CALLS"
if [ "$1" = is-enabled ]; then for u in $ENABLED_UNITS; do [ "$u" = "$3" ] && exit 0; done; exit 1; fi
exit 0
"""
DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in *"ps --status running --services"*) echo nodered ;; esac
exit 0
"""


@unittest.skipUnless(BASH, "bash not available")
class SignalKTokenTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.sysroot = self.base / "sys"
        self.sysroot.mkdir()
        self.state = self.sysroot / "var/lib/vesselstack/signalk-token"
        self.config = self.base / "root/config"
        self.config.mkdir(parents=True)
        (self.config / "node-red").mkdir()
        (self.config / "node-red/settings.js").write_text("module.exports = {}\n")
        self.files = {"vesselstack.env": (0o640, "SIGNALK_URL=x\nDISPLAYS_SIGNALK_TOKEN=\n"),
                      "boat-chat.env": (0o600, "BOAT_CHAT_HOST=127.0.0.1\n"),
                      "displays-bridge.env": (0o640, "MQTT_HOST=127.0.0.1\n"),
                      "nodered.env": (0o600, "NODERED_CREDENTIAL_SECRET=abc\n")}
        for name, (mode, text) in self.files.items():
            (self.config / name).write_text(text)
            (self.config / name).chmod(mode)
        self.calls = self.base / "calls"
        self.argv = self.base / "argv"
        bindir = self.base / "bin"
        bindir.mkdir()
        scripts = {"systemctl": SYSTEMCTL, "docker": DOCKER, "chmod": CHMOD.format(py=sys.executable),
                   "chown": '#!/bin/sh\ncase "$1" in --reference=*) exit 0 ;; esac\nexec /usr/sbin/chown "$@"\n'}
        for name in ("awk", "curl", "python3"):
            scripts[name] = logger(shutil.which(name), self.argv)
        for name, text in scripts.items():
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        self.access = fake_signalk.AccessState()
        self.start_server(token=TOKEN)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SIGNALK", "VESSELSTACK", "TMPDIR"))}
        self.env.update(PATH=f"{bindir}:/usr/bin:/bin:/usr/sbin", CALLS=str(self.calls),
                        ENABLED_UNITS="vesselstack-displays-bridge.service", NODERED_ENABLE="true",
                        VESSELSTACK_SIGNALK_TOKEN_INTERVAL="1")

    def start_server(self, **kw):
        server, _thread = fake_signalk.serve_rest(0, access=self.access, **kw)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def run_ctl(self, call, **env):
        prelude = ("set -euo pipefail\numask 077\n"
                   f'SYSTEM_ROOT="{self.sysroot}"\nROOT="{self.base}/root"\nVESSELSTACK_ROOT=$ROOT\n'
                   'ENV_FILE="$ROOT/config/vesselstack.env"\nCOMPOSE=(docker compose)\n'
                   f'SIGNALK_URL="{self.url}"\nusage() {{ echo usage; }}\n')
        script = prelude + extract("env_file_value") + extract("nodered_ready") + BLOCK + call + "\n"
        result = subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                                env=dict(self.env, **env), timeout=60)
        for stream in (result.stdout, result.stderr, self.read(self.argv)):
            self.assertNotIn(TOKEN, stream)
        return result

    @staticmethod
    def read(path):
        return path.read_text() if path.exists() else ""

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_request_creates_private_pending_state_and_does_not_post_twice(self):
        r = self.run_ctl("signalk_token_command request")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn(APPROVE, r.stdout)
        self.assertEqual(self.mode(self.state), 0o700)
        self.assertEqual(self.mode(self.state / "pending.json"), 0o600)
        rid = next(iter(self.access.requests))
        self.assertNotIn(rid, r.stdout + r.stderr)
        self.assertEqual(self.access.posts[0]["permissions"], "readonly")
        self.assertEqual(self.access.posts[0]["description"], "VesselStack read access")
        r = self.run_ctl("signalk_token_command request")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.access.posts), 1)
        self.assertNotIn(rid, r.stdout + r.stderr)

    def test_approval_writes_the_token_everywhere_keeping_modes(self):
        self.access.approve_after = 1
        self.assertEqual(self.run_ctl("signalk_token_command request").returncode, 3)
        r = self.run_ctl("signalk_token_command status")
        self.assertEqual(r.returncode, 0, r.stderr)
        for name, key in (("vesselstack.env", "SIGNALK_READ_TOKEN"), ("boat-chat.env", "SIGNALK_READ_TOKEN"),
                          ("displays-bridge.env", "DISPLAYS_SIGNALK_TOKEN"), ("nodered.env", "SIGNALK_READ_TOKEN")):
            self.assertIn(f"{key}={TOKEN}\n", self.read(self.config / name), name)
            self.assertEqual(self.mode(self.config / name), self.files[name][0], name)
        self.assertIn("BOAT_CHAT_HOST=127.0.0.1\n", self.read(self.config / "boat-chat.env"))
        self.assertFalse((self.state / "pending.json").exists())
        self.assertFalse((self.state / "token.new").exists())
        calls = self.read(self.calls)
        self.assertIn("systemctl try-restart vesselstack-chat.service", calls)
        self.assertIn("systemctl try-restart vesselstack-displays-bridge.service", calls)
        self.assertNotIn("try-restart vesselstack-chat-telegram", calls)
        self.assertIn("docker compose up -d --no-deps nodered", calls)
        # A token now set: status probes it.
        r = self.run_ctl("signalk_token_command status")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_displays_token_set_by_the_owner_is_left_alone(self):
        (self.config / "vesselstack.env").write_text("DISPLAYS_SIGNALK_TOKEN=own\n")
        self.access.approve_after = 1
        self.run_ctl("signalk_token_command request")
        self.assertEqual(self.run_ctl("signalk_token_command status").returncode, 0)
        self.assertNotIn("DISPLAYS_SIGNALK_TOKEN", self.read(self.config / "displays-bridge.env"))

    def test_wait_collects_the_token(self):
        r = self.run_ctl("signalk_token_command request --wait 4")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"SIGNALK_READ_TOKEN={TOKEN}\n", self.read(self.config / "vesselstack.env"))

    def test_secret_writer_keeps_the_value_off_argv(self):
        body = extract("set_env_key_secret")
        self.assertIn('ENVIRON["VS_VALUE"]', body)
        self.assertNotIn("-v value", body)
        r = self.run_ctl(f'set_env_key_secret "$ENV_FILE" SIGNALK_READ_TOKEN "{TOKEN}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("awk", self.read(self.argv))
        self.assertIn(f"SIGNALK_READ_TOKEN={TOKEN}\n", self.read(self.config / "vesselstack.env"))
        r = self.run_ctl('set_env_key_secret "$ENV_FILE" K "a\nB=1"')
        self.assertEqual(r.returncode, 1)

    def test_denied_exits_5_and_stops_polling(self):
        self.access.outcome, self.access.approve_after = "DENIED", 1
        self.run_ctl("signalk_token_command request")
        r = self.run_ctl("signalk_token_command status --quiet")
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertTrue((self.state / "declined").exists())
        self.assertFalse((self.state / "pending.json").exists())

    def test_pruned_request_exits_6(self):
        self.run_ctl("signalk_token_command request")
        self.access.restarted = True
        r = self.run_ctl("signalk_token_command status")
        self.assertEqual(r.returncode, 6, r.stderr)
        self.assertIn("expired", r.stderr)
        self.assertFalse((self.state / "pending.json").exists())

    def test_timer_files_a_new_request_after_a_signalk_restart(self):
        self.run_ctl("signalk_token_command request")
        self.access.requests.clear()   # Signal K restarted (a reboot): the request is gone
        r = self.run_ctl("signalk_token_command status --quiet")
        self.assertEqual(r.returncode, 3, r.stderr)   # SuccessExitStatus=3: the unit is not failed
        self.assertIn("filing a new access request", r.stderr)
        # The journal gets stdout and stderr: no manual instruction that contradicts the new request.
        journal = r.stdout + r.stderr
        self.assertNotIn("expired or Signal K restarted", journal)
        self.assertNotIn("run: sudo vesselstackctl signalk-token request", journal)
        self.assertTrue((self.state / "pending.json").exists())
        self.assertEqual(len(self.access.posts), 2)
        r = self.run_ctl("signalk_token_command status --quiet")   # the next minute: still one request
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.access.posts), 2)

    def _age_pending(self, seconds):
        path = self.state / "pending.json"
        doc = json.loads(path.read_text())
        doc["createdAt"] -= seconds
        path.write_text(json.dumps(doc))

    def test_timer_does_not_refile_an_expired_request(self):
        self.run_ctl("signalk_token_command request")
        self._age_pending(3700)
        self.access.requests.clear()
        r = self.run_ctl("signalk_token_command status --quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("expired", r.stderr)
        self.assertIn("sudo vesselstackctl signalk-token request", r.stderr)
        self.assertFalse((self.state / "pending.json").exists())
        self.assertEqual(len(self.access.posts), 1)

    def test_timer_never_fails_when_the_new_request_cannot_be_filed(self):
        self.run_ctl("signalk_token_command request")
        self.access.requests.clear()
        self.access.allow = False   # the POST answers 403
        r = self.run_ctl("signalk_token_command status --quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Could not file a new access request", r.stderr)
        self.assertIn("To ask again: sudo vesselstackctl signalk-token request", r.stderr)
        self.assertFalse((self.state / "pending.json").exists())

    def test_request_after_a_restart_asks_again(self):
        self.run_ctl("signalk_token_command request")
        self.access.requests.clear()
        r = self.run_ctl("signalk_token_command request")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.access.posts), 2)

    def test_read_only_access_needs_no_token(self):
        self.access.login["readOnlyAccess"] = True
        r = self.run_ctl("signalk_token_command request")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not needed", r.stdout)
        self.assertEqual(self.access.posts, [])

    def test_device_requests_disabled_exits_4(self):
        self.access.login["allowDeviceAccessRequests"] = False
        r = self.run_ctl("signalk_token_command request")
        self.assertEqual(r.returncode, 4)
        self.assertIn("Allow New Device Registration", r.stderr)

    def test_rejected_token_and_missing_token(self):
        (self.config / "vesselstack.env").write_text("SIGNALK_READ_TOKEN=revoked-token\n")
        r = self.run_ctl("signalk_token_command status")
        self.assertEqual(r.returncode, 7, r.stderr)
        (self.config / "vesselstack.env").write_text("")
        r = self.run_ctl("signalk_token_command status")
        self.assertEqual(r.returncode, 8, r.stderr)

    def test_clear_removes_the_token_everywhere(self):
        self.access.approve_after = 1
        self.run_ctl("signalk_token_command request")
        self.assertEqual(self.run_ctl("signalk_token_command status").returncode, 0)
        self.calls.unlink()
        r = self.run_ctl("signalk_token_command clear")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Security > Devices", r.stdout)
        for name in self.files:
            self.assertNotIn(TOKEN, self.read(self.config / name), name)
            self.assertEqual(self.mode(self.config / name), self.files[name][0], name)
        self.assertTrue((self.state / "client-id").exists())
        self.assertIn("systemctl try-restart vesselstack-chat.service", self.read(self.calls))

    def test_status_and_doctor_lines_warn_only(self):
        r = self.run_ctl("check_signalk_data doctor; check_signalk_data status")
        self.assertEqual(r.returncode, 0)
        self.assertIn("WARN Signal K data: needs token; run: sudo vesselstackctl signalk-token request", r.stdout)
        self.assertRegex(r.stdout, r"Signal K data +needs token")
        self.run_ctl("signalk_token_command request")
        r = self.run_ctl("check_signalk_data doctor")
        self.assertIn("approval pending", r.stdout)
        r = self.run_ctl(f"SIGNALK_READ_TOKEN={TOKEN}; check_signalk_data doctor")
        self.assertIn("OK   Signal K data readable", r.stdout)
        r = self.run_ctl("SIGNALK_READ_TOKEN=other; check_signalk_data doctor")
        self.assertIn("token rejected or revoked", r.stdout)
        r = self.run_ctl("SIGNALK_URL=http://127.0.0.1:9; check_signalk_data doctor")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIn("check_signalk_data doctor", extract("doctor_stack"))
        self.assertIn("check_signalk_data status", extract("status_stack"))

    def test_quiet_status_steps_aside_when_the_lock_is_busy(self):
        helper = self.base / "root/common/lifecycle_lock.py"
        helper.parent.mkdir(parents=True)
        helper.write_text("import sys\nprint('lifecycle lock: busy', file=sys.stderr)\nsys.exit(75)\n")
        script = ("set -euo pipefail\n" + extract("command_needs_lifecycle_lock") + extract("ensure_lifecycle_lock")
                  + f'ROOT="{self.base}/root"\nensure_lifecycle_lock "$@"\necho reached\n')
        env = {k: v for k, v in self.env.items() if k != "VESSELSTACK_LIFECYCLE_LOCK_FD"}
        quiet = subprocess.run([BASH, "-c", script, "x", "signalk-token", "status", "--quiet"],
                               capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, "", ""))
        loud = subprocess.run([BASH, "-c", script, "x", "signalk-token", "status"],
                              capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(loud.returncode, 75)

    def test_units_and_uninstall(self):
        service = (ROOT / "systemd/vesselstack-signalk-token.service.in").read_text()
        self.assertIn("ConditionPathExists=/var/lib/vesselstack/signalk-token/pending.json", service)
        self.assertIn("ExecStart=/usr/local/sbin/vesselstackctl signalk-token status --quiet", service)
        self.assertIn("SuccessExitStatus=3", service)
        timer = (ROOT / "systemd/vesselstack-signalk-token.timer.in").read_text()
        self.assertIn("Persistent=false", timer)
        uninstall = extract("uninstall_stack")
        for name in ("vesselstack-signalk-token.timer", "vesselstack-signalk-token.service", 'rm -rf -- "$SK_TOKEN_DIR"'):
            self.assertIn(name, uninstall)

    def test_install_and_package_ship_units(self):
        install = (ROOT / "install.sh").read_text()
        self.assertIn("for unit in vesselstack-signalk-token.service vesselstack-signalk-token.timer; do", install)
        self.assertIn("systemctl enable --now vesselstack-signalk-token.timer", install)
        render = install.index("for unit in vesselstack-signalk-token.service")
        enable = install.index("systemctl enable --now vesselstack-signalk-token.timer")
        reload_ = install.index("systemctl daemon-reload", render)
        self.assertLess(render, reload_)
        self.assertLess(reload_, enable)
        package = (ROOT / "build-package.sh").read_text()
        for unit in ("systemd/vesselstack-signalk-token.service.in", "systemd/vesselstack-signalk-token.timer.in"):
            self.assertIn(unit, package)

    def test_display_tools_fall_back_to_shared_token(self):
        ctl = (ROOT / "scripts/vesselstackctl").read_text()
        self.assertIn('DISPLAYS_SIGNALK_TOKEN="${DISPLAYS_SIGNALK_TOKEN:-${SIGNALK_READ_TOKEN:-}}"', ctl)
        editor = (ROOT / "displays/editor.py").read_text()
        self.assertIn('ctx.env.get("DISPLAYS_SIGNALK_TOKEN", "") or ctx.env.get("SIGNALK_READ_TOKEN", "")', editor)
        displayctl = (ROOT / "displays/displayctl.py").read_text()
        keys = displayctl[displayctl.index("LIFECYCLE_ENV_KEYS = ("):]
        self.assertIn('"SIGNALK_READ_TOKEN"', keys[:keys.index(")")])


# Production runs under umask 022. The lock and state trust checks rightly reject the group-writable
# directories a umask of 002 (the Debian default for users) would give these fixtures.
_SAVED_UMASK = None


def setUpModule():
    global _SAVED_UMASK
    _SAVED_UMASK = os.umask(0o022)


def tearDownModule():
    if _SAVED_UMASK is not None:
        os.umask(_SAVED_UMASK)


if __name__ == "__main__":
    unittest.main()
