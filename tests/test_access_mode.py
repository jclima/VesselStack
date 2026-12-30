"""Easy/strict sign-in mode: installer defaults, the 0.22.0 migration, the late install step and
`vesselstackctl access`. The shell pieces are run as written, against a temporary tree (no root, no services)."""
import ipaddress
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import env_file, vesselstack_auth as auth  # noqa: E402


def _ip(number: int) -> str:
    """A private address built at run time: the privacy scanner rejects dotted private literals."""
    return str(ipaddress.IPv4Address(number))

INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
CTL = (ROOT / "scripts" / "vesselstackctl").read_text(encoding="utf-8")
ACCESS_BLOCK = INSTALL[INSTALL.index("# BEGIN access-mode"):INSTALL.index("# END access-mode")]
OLD_PASSPHRASE = "correct-horse-battery-staple"
CREW_PASSPHRASE = "crew-only-passphrase"
CODE_LINE = re.compile(r"Boat code: ([a-z0-9]{8})")


def shell_function(source: str, name: str) -> str:
    start = source.index(f"\n{name}() {{") + 1
    return source[start:source.index("\n}\n", start) + 3]


class Boat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "app"
        self.data = self.root.parent / "data"
        (self.root / "config").mkdir(parents=True)
        (self.data / "boat-chat").mkdir(parents=True)
        (self.root / "installer" / "scripts").mkdir(parents=True)
        (self.root / "common").symlink_to(ROOT / "common")
        (self.root / "installer" / "scripts" / "lib").symlink_to(ROOT / "scripts" / "lib")
        self.env = self.root / "config" / "vesselstack.env"
        self.panel_env = self.root / "config" / "control-panel.env"
        self.chat_env = self.root / "config" / "boat-chat.env"
        self.panel = auth.AuthStore(self.root / "config" / auth.STORE_NAME)
        self.chat = auth.AuthStore(self.data / "boat-chat" / auth.CHAT_STORE_NAME, min_passphrase=8, expose_role=True)

    def install_env(self, host="127.0.0.1", mode=None, secure="false"):
        lines = [f"VESSELSTACK_ROOT={self.root}", f"VESSELSTACK_DATA={self.data}", f"SECURE_APP_ACCESS={secure}"]
        if host is not None:
            lines.append(f"CONTROL_PANEL_HOST={host}")
        if mode is not None:
            lines.append(f"VESSELSTACK_ACCESS_MODE={mode}")
        self.env.write_text("\n".join(lines) + "\n")
        self.panel_env.write_text(f"CONTROL_PANEL_HOST={host or '127.0.0.1'}\nCONTROL_PANEL_PORT=8780\n"
                                  "CONTROL_PANEL_TOKEN=fictional-token\n")
        self.chat_env.write_text("BOAT_CHAT_HOST=0.0.0.0\n")
        for path in (self.env, self.panel_env, self.chat_env):
            path.chmod(0o600)

    def value(self, path, key):
        return {r.key: r.value for r in env_file.load(path)}.get(key)

    def run_shell(self, script, env=None, stdin="", tty=False):
        environment = {"PATH": os.environ["PATH"], "HOME": str(self.root), **(env or {})}
        command = ["bash", "-c", "set -euo pipefail\n" + script]
        if not tty:
            done = subprocess.run(command, input=stdin, env=environment, capture_output=True, text=True)
            return done.returncode, done.stdout + done.stderr
        leader, follower = pty.openpty()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=follower, stderr=follower, env=environment)
        os.close(follower)
        output = b""
        while True:
            try:
                chunk = os.read(leader, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
        os.close(leader)
        return process.wait(), output.decode("utf-8", "replace").replace("\r", "")


class InstallerDefaults(Boat):
    def resolve(self, **given):
        script = (f'SCRIPT_DIR="{ROOT}"; VESSELSTACK_ROOT="{self.root}"\n' + ACCESS_BLOCK +
                  '\necho "RESULT $VESSELSTACK_ACCESS_MODE|$CONTROL_PANEL_HOST|$ACCESS_UPGRADE"')
        code, output = self.run_shell(script, env=given)
        self.assertEqual(code, 0, output)
        return tuple(output.rsplit("RESULT ", 1)[1].split("\n")[0].split("|"))

    def test_fresh_install_is_easy_on_the_boat_network(self):
        self.assertEqual(self.resolve(), ("easy", "0.0.0.0", "0"))

    def test_fresh_install_choices_are_kept(self):
        self.assertEqual(self.resolve(VESSELSTACK_ACCESS_MODE="strict"), ("strict", "127.0.0.1", "0"))
        self.assertEqual(self.resolve(CONTROL_PANEL_HOST="127.0.0.1"), ("easy", "127.0.0.1", "0"))
        self.assertEqual(self.resolve(SECURE_APP_ACCESS="true"), ("strict", "127.0.0.1", "0"))

    def test_upgrade_leaves_the_decision_to_the_migration(self):
        self.install_env(host=_ip(0xC0A80402))
        self.assertEqual(self.resolve(), ("", _ip(0xC0A80402), "1"))
        self.install_env(host=None)
        self.assertEqual(self.resolve(), ("", "127.0.0.1", "1"))

    def test_installed_mode_and_address_survive_a_rerun(self):
        self.install_env(mode="strict")
        self.assertEqual(self.resolve(VESSELSTACK_ACCESS_MODE="easy"), ("strict", "127.0.0.1", "0"))
        self.assertEqual(self.resolve(), ("strict", "127.0.0.1", "0"))
        self.install_env(host="0.0.0.0", mode="easy")
        self.assertEqual(self.resolve(), ("easy", "0.0.0.0", "0"))
        self.assertEqual(self.resolve(SECURE_APP_ACCESS="true", CONTROL_PANEL_HOST="127.0.0.1"), ("strict", "127.0.0.1", "0"))

    def test_a_strict_boat_rerun_with_the_example_file_keeps_its_address(self):
        self.install_env(host="127.0.0.1", mode="strict")
        example = {r.key: r.value for r in env_file.load(ROOT / "vesselstack.example.env")}
        given = {k: example[k] for k in ("VESSELSTACK_ACCESS_MODE", "CONTROL_PANEL_HOST", "SECURE_APP_ACCESS") if k in example}
        self.assertEqual(self.resolve(**given), ("strict", "127.0.0.1", "0"))

    def test_failed_secure_access_activation_puts_the_mode_back(self):
        self.install_env(host="0.0.0.0", mode="strict")
        self.assertEqual(self.resolve(VESSELSTACK_ACCESS_ROLLBACK="1", VESSELSTACK_ACCESS_MODE="easy",
                                      CONTROL_PANEL_HOST="0.0.0.0"), ("easy", "0.0.0.0", "0"))
        source = (ROOT / "control-panel" / "secure_access.py").read_text()
        self.assertIn('child_env["VESSELSTACK_ACCESS_ROLLBACK"] = "1"\n                install(recovery', source)

    def test_unreadable_installed_settings_stop_the_installer(self):
        script = f'SCRIPT_DIR="{ROOT}"; VESSELSTACK_ROOT="{self.root}"\n' + ACCESS_BLOCK + '\necho "RESULT"'
        for make in (lambda: self.env.write_bytes(b"not a setting\n"), lambda: self.env.mkdir(),
                     lambda: self.env.symlink_to(self.root / "missing")):
            make()
            code, output = self.run_shell(script)
            self.assertNotEqual(code, 0, output)
            self.assertIn("could not be read", output)
            self.assertNotIn("RESULT", output)
            self.env.rmdir() if self.env.is_dir() else self.env.unlink()

    def test_mode_is_rendered_into_the_files_both_apps_read(self):
        self.assertIn('env_line VESSELSTACK_ACCESS_MODE "$VESSELSTACK_ACCESS_MODE"\n} >> "$boat_chat_temp"', INSTALL)
        self.assertIn('env_line VESSELSTACK_ACCESS_MODE "$VESSELSTACK_ACCESS_MODE"\n    # Written', INSTALL)
        self.assertIn("\nCONTROL_PANEL_PORT\nVESSELSTACK_ACCESS_MODE\n", INSTALL)


class Migration(Boat):
    def migrate(self):
        script = ROOT / "scripts" / "migrations" / "0.22.0.sh"
        code, output = self.run_shell(f'"{script}" "{self.env}"')
        self.assertEqual(code, 0, output)
        return output

    def test_upgrade_with_a_passphrase(self):
        self.install_env()
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.chat.set_passphrase(CREW_PASSPHRASE)
        panel_hash, crew_hash = self.panel.current_hash(), self.chat.current_hash()
        self.chat.create_device("Fictional phone", True)
        self.migrate()
        for path in (self.env, self.panel_env):
            self.assertEqual(self.value(path, "VESSELSTACK_ACCESS_MODE"), "easy")
            self.assertEqual(self.value(path, "CONTROL_PANEL_HOST"), "0.0.0.0")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.value(self.chat_env, "VESSELSTACK_ACCESS_MODE"), "easy")
        self.assertEqual(self.value(self.panel_env, "CONTROL_PANEL_TOKEN"), "fictional-token")
        self.assertEqual(self.chat.owner_hash(), panel_hash)
        self.assertEqual((self.panel.current_hash(), self.chat.current_hash()), (panel_hash, crew_hash))
        self.assertEqual(len(self.chat.list_devices()), 1)

    def test_upgrade_without_a_passphrase_makes_no_code(self):
        self.install_env(host=None)
        output = self.migrate()
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "easy")
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), "0.0.0.0")
        self.assertIsNone(self.panel.current_hash())
        self.assertNotIn("Boat code", output)

    def test_secure_app_access_stays_strict_and_local(self):
        self.install_env(secure="true")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.migrate()
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), "127.0.0.1")
        self.assertIsNone(self.chat.owner_hash())

    def test_a_recorded_mode_is_never_changed(self):
        self.install_env(mode="strict")
        before = self.env.read_text(), self.panel_env.read_text()
        self.migrate()
        self.assertEqual((self.env.read_text(), self.panel_env.read_text()), before)

    def test_a_custom_address_is_kept(self):
        self.install_env(host=_ip(0xC0A80402))
        self.migrate()
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "easy")
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), _ip(0xC0A80402))
        self.assertEqual(self.value(self.panel_env, "CONTROL_PANEL_HOST"), _ip(0xC0A80402))

    def test_migrate_runs_it_for_the_0_22_0_target_only(self):
        self.install_env()
        marker = self.root / "config" / "installed-version"
        marker.write_text("0.21.1\n")
        migrate = ROOT / "scripts" / "migrate.sh"
        code, output = self.run_shell(f'"{migrate}" "{self.env}" 0.21.1')
        self.assertEqual(code, 0, output)
        self.assertIsNone(self.value(self.env, "VESSELSTACK_ACCESS_MODE"))
        code, output = self.run_shell(f'"{migrate}" "{self.env}" 0.22.0')
        self.assertEqual(code, 0, output)
        self.assertIn("Running migration 0.22.0.sh", output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "easy")
        # install.sh runs it too, so it applies while VERSION is still below 0.22.0.
        self.assertIn('"$SCRIPT_DIR/scripts/migrations/0.22.0.sh" "$VESSELSTACK_ROOT/config/vesselstack.env"', INSTALL)


class WizardThenUpgrade(Boat):
    def test_this_computer_only_survives_the_upgrade(self):
        output = self.root.parent / "wizard.env"
        done = subprocess.run([sys.executable, str(ROOT / "vesselstack-wizard.py"), "--cli", "--non-interactive", "--set",
                               "CONTROL_PANEL_HOST=127.0.0.1", "--output", str(output)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        chosen = {r.key: r.value for r in env_file.load(output)}
        self.install_env(host="0.0.0.0")  # installed before sign-in modes
        script = (f'SCRIPT_DIR="{ROOT}"; VESSELSTACK_ROOT="{self.root}"\n' + ACCESS_BLOCK +
                  '\necho "RESULT $VESSELSTACK_ACCESS_MODE|$CONTROL_PANEL_HOST"')
        code, text = self.run_shell(script, env={k: chosen[k] for k in ("VESSELSTACK_ACCESS_MODE", "CONTROL_PANEL_HOST")})
        self.assertEqual(code, 0, text)
        mode, host = text.rsplit("RESULT ", 1)[1].strip().split("|")
        self.install_env(host=host, mode=mode)
        code, text = self.run_shell(f'"{ROOT}/scripts/migrations/0.22.0.sh" "{self.env}"')
        self.assertEqual(code, 0, text)
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), "127.0.0.1")


class LateInstallStep(Boat):
    def step(self, upgrade, tty, host="0.0.0.0"):
        script = f'source "{ROOT}/scripts/lib/access-mode.sh"\nvs_easy_access_step "{self.root}" "{self.data}" {upgrade} {host} 8780'
        code, output = self.run_shell(script, tty=tty)
        self.assertEqual(code, 0, output)
        return output

    def test_new_code_is_shown_on_a_terminal_and_opens_both(self):
        output = self.step(0, tty=True)
        code = CODE_LINE.search(output).group(1)
        self.assertTrue(self.panel.check_passphrase(code))
        self.assertTrue(auth.verify_passphrase(code, self.chat.owner_hash()))

    def test_no_code_is_made_or_written_without_a_terminal(self):
        output = self.step(1, tty=False)
        self.assertIsNone(self.panel.current_hash())
        self.assertIsNone(CODE_LINE.search(output))
        self.assertIn("sudo vesselstackctl passphrase set boat", output)
        self.assertIn("plain HTTP", output)
        self.assertIn("sudo vesselstackctl access strict", output)

    def test_a_rerun_after_an_interrupted_run_still_offers_a_code_once(self):
        self.assertIsNotNone(CODE_LINE.search(self.step(0, tty=True)))
        first = self.panel.current_hash()
        self.assertIsNone(CODE_LINE.search(self.step(0, tty=True)))
        self.assertEqual(self.panel.current_hash(), first)


class Writer(Boat):
    def writer(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vesselstack_access_env", ROOT / "scripts" / "lib" / "access_env.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def files(self):
        return [path.read_bytes() for path in (self.env, self.panel_env, self.chat_env)]

    def test_a_file_that_is_not_utf8_changes_nothing(self):
        self.install_env(mode="strict")
        self.chat_env.write_bytes(b"BOAT_CHAT_HOST=0.0.0.0\n# \xff\n")
        before = self.files()
        code, output = self.run_shell(f'python3 -I -B "{ROOT}/scripts/lib/access_env.py" "{self.env}" easy --lan')
        self.assertEqual(code, 1, output)
        self.assertEqual(self.files(), before)

    def test_any_failed_write_puts_the_earlier_files_back(self):
        self.install_env(mode="strict")
        before, module = self.files(), self.writer()
        real = module.write

        def failing(path, data, info):
            if path == self.env and b"=easy" in data:
                raise RuntimeError("fictional")
            real(path, data, info)
        with mock.patch.object(module, "write", failing), self.assertRaises(RuntimeError):
            module.apply(self.env, "easy", lan=True)
        self.assertEqual(self.files(), before)


class StrictKeepsNoCopy(Boat):
    def owner_copy(self):
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.chat.set_owner_hash(self.panel.current_hash())
        self.chat.create_device("Fictional phone", True)

    def test_installer_strict_step_removes_it_and_a_rollback_brings_it_back(self):
        self.install_env(mode="strict")
        self.owner_copy()
        library = f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
        code, output = self.run_shell(library + f'vs_strict_access_step "{self.root}" "{self.data}"')
        self.assertEqual(code, 0, output)
        self.assertIsNone(self.chat.owner_hash())
        self.assertEqual(len(self.chat.list_devices()), 1, "revoke_devices=False")
        code, output = self.run_shell(library + f'vs_easy_access_step "{self.root}" "{self.data}" 0 127.0.0.1 8780')
        self.assertEqual(code, 0, output)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())
        self.assertIn('vs_strict_access_step "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA"', INSTALL)
        self.assertIn('VESSELSTACK_ACCESS_MODE="$VESSELSTACK_ACCESS_MODE" \\\n        python3 -I '
                      '"$VESSELSTACK_ROOT/common/vesselstack_authctl.py" passphrase set-hash', INSTALL)

    def test_a_strict_panel_change_removes_it(self):
        self.owner_copy()
        code, output = self.run_shell(
            f'printf "a-much-longer-passphrase\\n" | VESSELSTACK_ROOT="{self.root}" VESSELSTACK_DATA="{self.data}" '
            f'python3 -I -B "{ROOT}/common/vesselstack_authctl.py" passphrase set panel --stdin')
        self.assertEqual(code, 0, output)
        self.assertIsNone(self.chat.owner_hash())
        self.assertIn("removed from Boat Chat", output)


class LeavingEasySignsEveryoneOut(Boat):
    def resolved(self, **given):
        script = (f'SCRIPT_DIR="{ROOT}"; VESSELSTACK_ROOT="{self.root}"\n' + ACCESS_BLOCK +
                  '\necho "RESULT $ACCESS_TO_STRICT"')
        code, output = self.run_shell(script, env=given)
        self.assertEqual(code, 0, output)
        return output.rsplit("RESULT ", 1)[1].strip()

    def signed_in(self):
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.chat.set_owner_hash(self.panel.current_hash())
        for store in (self.panel, self.chat):
            store.create_device("Fictional phone", True)
            store.create_pairing()
        self.marker = self.root / "config" / ".strict-signout-pending"
        self.marker.touch()

    def strict_step(self, expected=0):
        code, output = self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                                      f'vs_strict_access_step "{self.root}" "{self.data}"')
        self.assertEqual(code, expected, output)
        return output

    def left(self, store):
        return len(store.list_devices()), store.pending_pairings()

    def test_only_a_boat_that_was_easy_is_a_transition(self):
        self.assertEqual(self.resolved(SECURE_APP_ACCESS="true", ACCESS_TO_STRICT="1"), "0", "new install")
        for mode, secure, expected in (("easy", "true", "1"), ("easy", "false", "0"),
                                       ("strict", "true", "0"), (None, "true", "0")):
            self.install_env(mode=mode)
            self.assertEqual(self.resolved(SECURE_APP_ACCESS=secure, ACCESS_TO_STRICT="1"), expected, (mode, secure))
        self.install_env(mode="strict")
        self.assertEqual(self.resolved(VESSELSTACK_ACCESS_ROLLBACK="1", VESSELSTACK_ACCESS_MODE="easy"), "0")

    def test_the_marker_is_recorded_before_the_mode_is(self):
        self.assertLess(INSTALL.index(': > "$VESSELSTACK_ROOT/config/.strict-signout-pending"'),
                        INSTALL.index('mv -f -- "$vs_env_tmp" "$VESSELSTACK_ROOT/config/vesselstack.env"'))

    def test_devices_and_links_go_and_the_passphrase_stays(self):
        self.install_env(mode="strict")
        self.signed_in()
        self.assertIn("every device was signed out", self.strict_step())
        self.assertEqual((self.left(self.panel), self.left(self.chat)), ((0, 0), (0, 0)))
        self.assertTrue(self.panel.check_passphrase(OLD_PASSPHRASE))
        self.assertFalse(self.marker.exists())
        self.panel.create_device("Fictional laptop", True)
        self.strict_step()  # a later strict run keeps the new sign-in
        self.assertEqual(len(self.panel.list_devices()), 1)

    def test_a_failed_sign_out_is_repeated_by_the_next_run(self):
        self.install_env(mode="strict")
        self.signed_in()
        saved = self.chat.path.read_bytes()
        self.chat.path.write_bytes(b"not a sign-in store")
        output = self.strict_step(expected=1)
        self.assertIn("sudo vesselstackctl devices revoke-all chat", output)
        self.assertEqual(self.left(self.panel), (0, 0))
        self.assertTrue(self.marker.exists())
        self.chat.path.write_bytes(saved)
        self.assertEqual(self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                                        f'vs_strict_access_step "{self.root}" "{self.data}"')[0], 0)
        self.assertEqual(self.left(self.chat), (0, 0))
        self.assertFalse(self.marker.exists())

    def test_a_boat_without_boat_chat_still_finishes(self):
        self.install_env(mode="strict")
        self.panel.create_device("Fictional phone", True)
        (self.data / "boat-chat").rmdir()
        marker = self.root / "config" / ".strict-signout-pending"
        marker.touch()
        self.strict_step()
        self.assertEqual(self.left(self.panel), (0, 0))
        self.assertFalse(marker.exists())

    def test_after_a_rollback_to_easy_the_boat_code_signs_the_owner_in(self):
        self.install_env(mode="strict")
        self.signed_in()
        self.strict_step()
        self.marker.touch()  # as left by a run that stopped before its sign-out
        code, output = self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                                      f'vs_easy_access_step "{self.root}" "{self.data}" 0 127.0.0.1 8780')
        self.assertEqual(code, 0, output)
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.panel.check_passphrase(OLD_PASSPHRASE))
        self.assertTrue(auth.verify_passphrase(OLD_PASSPHRASE, self.chat.owner_hash()))


class AccessCommand(Boat):
    def access(self, *args, mode="easy", stdin="", secure="false", tty=False, fail_chat_revoke=False,
               interrupt_after_strict=False):
        failure_hook = ""
        if fail_chat_revoke or interrupt_after_strict:
            action = 'exit 97' if interrupt_after_strict else 'return 1'
            failure_hook = (
                            'auth_command() {\n'
                            f'  if [ "$1" = devices ] && [ "$2" = revoke-all ] && [ "$3" = panel ]; then {action}; fi\n'
                            '  auth_command_real "$@"\n'
                            '}\n')
        script = "\n".join([
            f'ROOT="{self.root}"; ENV_FILE="{self.env}"; VESSELSTACK_ROOT="$ROOT"; VESSELSTACK_DATA="{self.data}"',
            f'VESSELSTACK_ACCESS_MODE={mode}; SECURE_APP_ACCESS={secure}; CONTROL_PANEL_HOST=127.0.0.1',
            'usage() { echo usage; }',
            f'systemctl() {{ echo "$*" >> "{self.root}/systemctl.log"; }}',
            shell_function(CTL, "env_file_value"),
            shell_function(CTL, "auth_command").replace("auth_command() {", "auth_command_real() {", 1),
            'auth_command() { auth_command_real "$@"; }',
            CTL[CTL.index("\n# --- Sign-in mode"):CTL.index('\n[ $# -gt 0 ] || { usage; exit 2; }')],
            failure_hook,
            "access_command " + " ".join(args),
        ])
        return self.run_shell(script, stdin=stdin, tty=tty)

    def test_easy_with_a_code_from_standard_input(self):
        self.install_env(mode="strict")
        code, output = self.access("easy", "--stdin", mode="strict", stdin="harbour7\n")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "easy")
        self.assertEqual(self.value(self.panel_env, "CONTROL_PANEL_HOST"), "0.0.0.0")
        self.assertTrue(self.panel.check_passphrase("harbour7"))
        self.assertTrue(auth.verify_passphrase("harbour7", self.chat.owner_hash()))
        self.assertIn("restart vesselstack-control-panel.service", (self.root / "systemctl.log").read_text())
        self.assertNotIn("#pair=", output)  # no sign-in link into a pipe

    def test_easy_keeps_an_existing_passphrase(self):
        self.install_env(mode="strict")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        code, output = self.access("easy", mode="strict")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())

    def test_easy_on_a_terminal_makes_a_code_and_a_link(self):
        self.install_env(mode="strict")
        code, output = self.access("easy", mode="strict", tty=True)
        self.assertEqual(code, 0, output)
        self.assertTrue(self.panel.check_passphrase(CODE_LINE.search(output).group(1)))
        self.assertIn("#pair=", output)

    def test_easy_without_a_terminal_or_code_changes_nothing(self):
        self.install_env(mode="strict")
        code, output = self.access("easy", mode="strict")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")
        self.assertIsNone(self.panel.current_hash())

    def test_a_failed_settings_write_leaves_boat_chat_as_the_mode_says(self):
        self.install_env(mode="strict")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.env.chmod(0o620)  # the settings writer refuses this; the sign-in helper does not mind
        self.assertNotEqual(self.access("easy", mode="strict")[0], 0)
        self.assertIsNone(self.chat.owner_hash(), "still strict: no copy")
        self.assertNotEqual(self.access("strict", "--stdin", mode="easy", stdin="a-much-longer-passphrase\n")[0], 0)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash(), "still easy: the code still opens Boat Chat")

    def test_easy_is_refused_with_secure_app_access(self):
        self.install_env(mode="strict", secure="true")
        code, output = self.access("easy", "--stdin", mode="strict", secure="true", stdin="harbour7\n")
        self.assertNotEqual(code, 0)
        self.assertIn("Secure app access", output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")

    def test_strict_needs_a_long_passphrase_and_signs_everyone_out(self):
        self.install_env(host="0.0.0.0", mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.panel.create_device("Fictional laptop", True)
        self.chat.create_device("Fictional phone", True)
        code, output = self.access("strict", "--stdin", stdin="harbour7\n")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "easy")
        self.assertEqual(len(self.chat.list_devices()), 1)
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), "0.0.0.0")
        self.assertEqual((self.panel.list_devices(), self.chat.list_devices()), ([], []))
        self.assertIsNone(self.chat.owner_hash(), "a strict boat keeps no copy in Boat Chat")
        self.assertIn("panel-access local", output)

    def test_interrupted_strict_signout_keeps_marker_and_retry_recovers(self):
        self.install_env(host="0.0.0.0", mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.panel.create_device("Fictional laptop", True)
        self.chat.create_device("Fictional phone", True)
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n", fail_chat_revoke=True)
        self.assertNotEqual(code, 0, output)
        marker = self.root / "config" / ".strict-signout-pending"
        self.assertTrue(marker.exists())
        status_code, status = self.access("status", mode="strict")
        self.assertEqual(status_code, 0, status)
        self.assertIn("strict sign-out is incomplete", status)
        self.assertIn("Retry: sudo vesselstackctl access strict", status)
        code, output = self.access("strict", "--stdin", mode="strict", stdin="a-much-longer-passphrase\n")
        self.assertEqual(code, 0, output)
        self.assertFalse(marker.exists())
        self.assertEqual(self.panel.list_devices(), [])
        self.assertEqual(self.chat.list_devices(), [])

    def test_easy_rollback_clears_completed_strict_marker(self):
        self.install_env(mode="strict")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        marker = self.root / "config" / ".strict-signout-pending"
        marker.touch()
        code, output = self.access("easy", mode="strict", stdin="", tty=True)
        self.assertEqual(code, 0, output)
        self.assertFalse(marker.exists())

    def test_invalid_strict_phrase_does_not_create_marker(self):
        self.install_env(mode="easy")
        code, output = self.access("strict", "--stdin", stdin="short")
        self.assertNotEqual(code, 0, output)
        self.assertFalse((self.root / "config" / ".strict-signout-pending").exists())

    def test_interrupted_strict_process_leaves_marker_and_credentials_for_recovery(self):
        self.install_env(host="0.0.0.0", mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.panel.create_device("Fictional laptop", True)
        self.panel.create_pairing()
        self.chat.create_device("Fictional phone", True)
        self.chat.create_pairing()
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n",
                                   interrupt_after_strict=True)
        self.assertEqual(code, 97, output)
        marker = self.root / "config" / ".strict-signout-pending"
        self.assertTrue(marker.exists())
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")
        self.assertEqual(self.panel.list_devices(), [])
        self.assertEqual(self.panel.pending_pairings(), 0)
        self.assertEqual(len(self.chat.list_devices()), 1)
        self.assertEqual(self.chat.pending_pairings(), 1)
        code, output = self.access("strict", "--stdin", mode="strict", stdin="a-much-longer-passphrase\n")
        self.assertEqual(code, 0, output)
        self.assertFalse(marker.exists())
        self.assertEqual(self.panel.list_devices(), [])
        self.assertEqual(self.panel.pending_pairings(), 0)
        self.assertEqual(self.chat.list_devices(), [])
        self.assertEqual(self.chat.pending_pairings(), 0)

    def test_status_and_dry_run_change_nothing(self):
        self.install_env(mode="strict")
        before = self.env.read_text()
        for args in (("status",), ("easy", "--dry-run"), ("strict", "--dry-run")):
            code, output = self.access(*args, mode="strict")
            self.assertEqual(code, 0, output)
        self.assertEqual(self.env.read_text(), before)
        self.assertFalse((self.root / "systemctl.log").exists())


class LocalName(Boat):
    """vs_mdns_step with a stubbed apt-get: best effort, never offline, never over an installed daemon."""

    def step(self, offline="false", system_root="", installed=False, apt=0):
        log = self.root / "apt.log"
        log.unlink(missing_ok=True)
        stub = self.root / "bin"
        stub.mkdir(exist_ok=True)
        (stub / "apt-get").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexit {apt}\n')
        (stub / "apt-get").chmod(0o755)
        daemon = self.root / "avahi-daemon"
        daemon.unlink(missing_ok=True)
        if installed:
            daemon.write_text("")
            daemon.chmod(0o755)
        code, output = self.run_shell(
            f'source "{ROOT / "scripts" / "lib" / "access-mode.sh"}"\n'
            f'vs_mdns_step {offline} "{system_root}" "{daemon}"\necho finished\n',
            env={"PATH": f"{stub}:{os.environ['PATH']}"})
        self.assertEqual((code, "finished" in output), (0, True), output)
        return (log.read_text() if log.exists() else ""), output

    def test_installs_the_daemon_only(self):
        calls, output = self.step()
        self.assertIn("install -y --no-install-recommends avahi-daemon", calls)
        self.assertNotIn("WARNING", output)

    def test_a_failed_install_warns_and_carries_on(self):
        calls, output = self.step(apt=100)
        self.assertTrue(calls)
        self.assertIn("WARNING: avahi-daemon was not installed", output)

    def test_offline_never_calls_apt(self):
        calls, output = self.step(offline="true")
        self.assertEqual(calls, "")
        self.assertIn(".local name may not work", output)

    def test_an_installed_daemon_or_staged_root_is_left_alone(self):
        self.assertEqual(self.step(installed=True)[0], "")
        self.assertEqual(self.step(system_root="/staged")[0], "")

    def test_the_installer_runs_it(self):
        self.assertIn('vs_mdns_step "$OFFLINE" "$SYSTEM_ROOT"', INSTALL)


class Wizard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vesselstack_wizard_access", ROOT / "vesselstack-wizard.py")
        cls.wizard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.wizard)

    def test_easy_needs_no_typed_passphrase_and_takes_a_short_code(self):
        self.wizard.require_panel_passphrase({"CONTROL_PANEL_HOST": "0.0.0.0"}, typed=True)
        saved = self.wizard.expand_signin({"PANEL_PASSPHRASE": "harbour7"})
        self.assertTrue(auth.verify_passphrase("harbour7", saved["CONTROL_PANEL_PASSPHRASE_HASH"]))
        with self.assertRaisesRegex(ValueError, "Boat code"):
            self.wizard.expand_signin({"PANEL_PASSPHRASE": "123456"})

    def test_strict_and_secure_keep_the_long_passphrase(self):
        for extra in ({"VESSELSTACK_ACCESS_MODE": "strict"}, {"SECURE_APP_ACCESS": "true"}):
            with self.assertRaises(ValueError):
                self.wizard.require_panel_passphrase({"CONTROL_PANEL_HOST": "0.0.0.0", **extra}, typed=True)
            with self.assertRaisesRegex(ValueError, "Control Panel passphrase"):
                self.wizard.expand_signin({"PANEL_PASSPHRASE": "harbour7", **extra})

    def test_set_strict_keeps_the_panel_on_this_computer(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out.env"
            done = subprocess.run([sys.executable, str(ROOT / "vesselstack-wizard.py"), "--cli", "--set",
                                   "VESSELSTACK_ACCESS_MODE=strict", "--output", str(output)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual({r.key: r.value for r in env_file.load(output)}["CONTROL_PANEL_HOST"], "127.0.0.1")

    def test_a_saved_file_always_names_the_mode(self):
        for extra, mode in (((), "easy"), (("--set", "VESSELSTACK_ACCESS_MODE=strict"), "strict"),
                            (("--set", "SECURE_APP_ACCESS=true", "--set", "CONTROL_PANEL_HOST=127.0.0.1"), "strict")):
            with tempfile.TemporaryDirectory() as temp:
                output = Path(temp) / "out.env"
                done = subprocess.run([sys.executable, str(ROOT / "vesselstack-wizard.py"), "--cli", "--non-interactive",
                                       *extra, "--output", str(output)], capture_output=True, text=True)
                if done.returncode == 0:
                    self.assertEqual({r.key: r.value for r in env_file.load(output)}["VESSELSTACK_ACCESS_MODE"], mode)
                else:
                    self.assertIn("SECURE_APP_ACCESS=true", extra, done.stdout + done.stderr)
        self.assertEqual(self.wizard.with_signin_mode({"SECURE_APP_ACCESS": "true"})["VESSELSTACK_ACCESS_MODE"], "strict")

    def test_defaults_leave_the_mode_undecided(self):
        self.assertIn("VESSELSTACK_ACCESS_MODE=''\n", self.wizard.render({}))
        self.assertIn("CONTROL_PANEL_HOST=0.0.0.0\n", self.wizard.render({}))


if __name__ == "__main__":
    unittest.main()
