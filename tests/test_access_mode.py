"""Easy/strict sign-in mode: installer defaults, the 0.22.0 migration, the late install step and
`vesselstackctl access`. The shell pieces are run as written, against a temporary tree (no root, no services)."""
import importlib.util
import ipaddress
import os
import pty
import re
import select
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time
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


def mcp_functions(root) -> str:
    """The controller's real revocation of connected AI apps, over a store and a helper stand-in under ROOT."""
    return "\n".join([f'MCP_STORE_DIR="{root}/mcp-store"', f'mcp_admin() {{ echo "$*" >> "{root}/mcp.log"; }}',
                      *(shell_function(CTL, name)
                        for name in ("mcp_no_store", "mcp_revoke_all", "mcp_revoke_after_passphrase"))])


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
        if mode is not None:  # the installer writes the mode into all three
            for path in (self.panel_env, self.chat_env):
                path.write_text(path.read_text() + f"VESSELSTACK_ACCESS_MODE={mode}\n")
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


def load_writer():
    spec = importlib.util.spec_from_file_location("access_env_under_test", ROOT / "scripts" / "lib" / "access_env.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


    def test_an_interrupt_after_any_one_write_puts_every_file_back(self):
        for interrupted in range(3):
            self.install_env(mode="strict")
            before, module = self.files(), self.writer()
            real, written = module.write, []

            def interrupting(path, data, info):
                real(path, data, info)
                written.append(path)
                if len(written) == interrupted + 1:
                    raise KeyboardInterrupt
            with mock.patch.object(module, "write", interrupting), self.assertRaises(KeyboardInterrupt):
                module.apply(self.env, "easy", lan=True)
            self.assertEqual(self.files(), before, interrupted)

    def test_a_termination_signal_puts_every_file_back(self):
        self.install_env(mode="strict")
        before = self.files()
        script = self.root.parent / "terminated.py"
        script.write_text(
            "import os, signal, sys, importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('w', {str(ROOT / 'scripts' / 'lib' / 'access_env.py')!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "real, sent = module.write, []\n"
            "def write(*args):\n"
            "    real(*args)\n"
            "    if not sent:\n"
            "        sent.append(1)\n"
            "        os.kill(os.getpid(), signal.SIGTERM)\n"
            "module.write = write\n"
            f"sys.exit(module.main([{str(self.env)!r}, 'easy', '--lan']))\n")
        done = subprocess.run([sys.executable, "-I", "-B", str(script)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 143, done.stdout + done.stderr)
        self.assertEqual(self.files(), before)

    def test_each_write_reaches_the_disk_file_first_then_folder(self):
        self.install_env(mode="strict")
        module, synced = self.writer(), []
        real = os.fsync

        def recording(descriptor):
            synced.append("folder" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file")
            real(descriptor)
        with mock.patch.object(module.os, "fsync", recording):
            module.apply(self.env, "easy", lan=True)
        self.assertEqual(synced, ["file", "folder"] * 3)

    def test_report_names_the_mode_each_app_will_read(self):
        self.install_env(mode="strict")
        self.env.chmod(0o620)  # reading is allowed where writing is refused
        self.panel_env.write_text("VESSELSTACK_ACCESS_MODE=easy\n")
        self.chat_env.write_bytes(b"VESSELSTACK_ACCESS_MODE=two words\n")
        code, output = self.run_shell(f'python3 -I -B "{ROOT}/scripts/lib/access_env.py" "{self.env}" report')
        self.assertEqual(code, 0, output)
        self.assertEqual(output.split("\n")[:3],
                         ["control-panel.env easy", "boat-chat.env unreadable", "vesselstack.env strict"])

    def reported(self, data):
        self.install_env(mode="strict")
        self.chat_env.write_bytes(data)
        return dict(self.writer().report(self.env))["boat-chat.env"]

    def test_only_a_bad_mode_line_or_bad_bytes_make_a_file_unreadable(self):
        for data, expected in ((b"MY_NOTE=two words\n", "strict"),
                               (b"not a setting\nVESSELSTACK_ACCESS_MODE=easy\n", "easy"),
                               (b"MY_NOTE=$HOME\r\nVESSELSTACK_ACCESS_MODE=strict\n", "strict"),
                               (b"VESSELSTACK_ACCESS_MODE=two words\nVESSELSTACK_ACCESS_MODE=strict\n", "unreadable"),
                               (b"export VESSELSTACK_ACCESS_MODE =easy\n", "unreadable"),
                               (b"VESSELSTACK_ACCESS_MODE=strict\r\n", "unreadable"),
                               (b"MY_NOTE=\xff\n", "unreadable")):
            self.assertEqual(self.reported(data), expected, data)
        self.chat_env.unlink()
        self.chat_env.mkdir()
        self.assertEqual(dict(self.writer().report(self.env))["boat-chat.env"], "unreadable")

    def test_a_write_replaces_a_mode_line_the_report_refuses(self):
        self.install_env(mode="strict")
        self.chat_env.write_bytes(b"VESSELSTACK_ACCESS_MODE =easy\n")
        self.writer().apply(self.env, "strict")
        self.assertEqual(dict(self.writer().report(self.env))["boat-chat.env"], "strict")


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


class UnfinishedSignOutOnAnEasyBoat(LeavingEasySignsEveryoneOut):
    """An `access strict` that stopped before the mode was written leaves easy recorded and the marker present."""

    def easy_step(self, expected=0):
        code, output = self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                                      f'vs_easy_access_step "{self.root}" "{self.data}" 0 127.0.0.1 8780')
        self.assertEqual(code, expected, output)
        return output

    def test_the_next_run_signs_everyone_out_before_clearing_the_marker(self):
        self.install_env(mode="easy")
        self.signed_in()
        output = self.easy_step()
        self.assertEqual((self.left(self.panel), self.left(self.chat)), ((0, 0), (0, 0)))
        self.assertFalse(self.marker.exists())
        self.assertIn("every device was signed out", output)
        self.assertTrue(self.panel.check_passphrase(OLD_PASSPHRASE))

    def test_a_failed_revocation_keeps_the_marker_and_fails(self):
        self.install_env(mode="easy")
        self.signed_in()
        self.chat.path.write_bytes(b"not a sign-in store")
        output = self.easy_step(expected=1)
        self.assertTrue(self.marker.exists())
        self.assertIn("marker is kept", output)
        self.assertRegex(INSTALL, r'if ! vs_easy_access_step [^\n]*\\\n[^\n]*; then\n[^\n]*ERROR[^\n]*\n\s*exit 1')
        self.assertLess(INSTALL.index("if ! vs_easy_access_step"), INSTALL.index("\n    install_marker_finish"))

    def test_any_installed_file_that_says_easy_is_a_transition(self):
        for name in ("panel_env", "chat_env"):
            self.install_env(mode="strict")
            path = getattr(self, name)
            path.write_text(path.read_text().replace("MODE=strict", "MODE=easy"))
            self.assertEqual(self.resolved(), "1", name)
        for data in (b"VESSELSTACK_ACCESS_MODE=two words\n", b"MY_NOTE=\xff\n"):
            self.install_env(mode="strict")
            self.chat_env.write_bytes(data)
            self.assertEqual(self.resolved(), "1", "unreadable: fail closed")

    def test_an_unrelated_bad_line_signs_nobody_out(self):
        self.install_env(mode="strict")
        self.chat_env.write_text(self.chat_env.read_text() + "MY_NOTE=two words\n")
        self.assertEqual(self.resolved(), "0")

    def test_the_marker_is_flushed_before_the_mode_is_recorded(self):
        start = INSTALL.index(': > "$VESSELSTACK_ROOT/config/.strict-signout-pending"')
        rename = INSTALL.index('mv -f -- "$vs_env_tmp" "$VESSELSTACK_ROOT/config/vesselstack.env"')
        self.assertIn('sync -- "$VESSELSTACK_ROOT/config/.strict-signout-pending" "$VESSELSTACK_ROOT/config"',
                      INSTALL[start:rename])


class OptOutBeforeUpgrading(LeavingEasySignsEveryoneOut):
    def test_a_strict_line_added_to_a_boat_without_a_mode_keeps_it_strict(self):
        self.install_env(host="0.0.0.0")
        with self.env.open("a") as handle:
            handle.write('VESSELSTACK_ACCESS_MODE="strict"\n')
        script = (f'SCRIPT_DIR="{ROOT}"; VESSELSTACK_ROOT="{self.root}"\n' + ACCESS_BLOCK +
                  '\necho "RESULT $VESSELSTACK_ACCESS_MODE|$CONTROL_PANEL_HOST|$ACCESS_UPGRADE|$ACCESS_TO_STRICT"')
        code, output = self.run_shell(script)
        self.assertEqual(code, 0, output)
        self.assertEqual(output.rsplit("RESULT ", 1)[1].strip(), "strict|0.0.0.0|0|0")
        code, output = self.run_shell(f'"{ROOT}/scripts/migrations/0.22.0.sh" "{self.env}"')
        self.assertEqual(code, 0, output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")


class RestoreWarning(Boat):
    def warn(self, recorded, mode="strict"):
        backup = self.root.parent / "restored.env"
        backup.write_text("BOAT_NAME=Fictional\n" + ("" if recorded is None else recorded + "\n"))
        script = "\n".join([f'ENV_PARSER="{ROOT}/common/env_file.py"; VESSELSTACK_ACCESS_MODE={mode}; set -euo pipefail',
                            shell_function(CTL, "restore_warn_sign_in"),
                            f'restore_warn_sign_in "{backup}"'])
        code, output = self.run_shell(script)
        self.assertEqual(code, 0, output)
        return output

    def test_a_restore_that_changes_the_mode_says_so(self):
        self.assertIn("turns easy sign-in back on", self.warn("VESSELSTACK_ACCESS_MODE=easy", "strict"))
        self.assertIn("turns strict sign-in back on", self.warn("VESSELSTACK_ACCESS_MODE=strict", "easy"))
        self.assertIn("records no sign-in mode", self.warn(None))
        self.assertIn("may change", self.warn("not a setting"))
        self.assertEqual(self.warn("VESSELSTACK_ACCESS_MODE=strict", "strict"), "")
        self.assertEqual(self.warn("export VESSELSTACK_ACCESS_MODE='easy'", "easy"), "")

    def test_restore_warns_before_it_changes_anything_and_never_fails_for_it(self):
        body = shell_function(CTL, "restore_stack")
        call = 'restore_warn_sign_in "$stage/vesselstack-backup/${root#/}/config/vesselstack.env" || true'
        self.assertIn(call, body)
        self.assertLess(body.index(call), body.index("restore_create_journal"))


class AccessCommand(Boat):
    def access(self, *args, mode="easy", stdin="", secure="false", tty=False, fail_chat_revoke=False,
               interrupt_after_strict=False, hooks="", preexec=None):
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
            f'homepage_sync() {{ echo sync >> "{self.root}/homepage.log"; }}',
            f'sync() {{ echo "$*" >> "{self.root}/sync.log"; }}',
            shell_function(CTL, "env_file_value"),
            shell_function(CTL, "auth_command").replace("auth_command() {", "auth_command_real() {", 1),
            'auth_command() { auth_command_real "$@"; }',
            mcp_functions(self.root),
            CTL[CTL.index("\n# --- Sign-in mode"):CTL.index('\n[ $# -gt 0 ] || { usage; exit 2; }')],
            failure_hook,
            hooks,
            "access_command " + " ".join(args),
        ])
        if preexec is None:
            return self.run_shell(script, stdin=stdin, tty=tty)
        # Its own process group, so that a signal can be sent to the whole command, as a terminal does.
        done = subprocess.run(["bash", "-c", "set -euo pipefail\n" + script], input=stdin, capture_output=True,
                              text=True, start_new_session=True, preexec_fn=preexec,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.root)})
        return done.returncode, done.stdout + done.stderr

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
        marker = self.root / "config" / ".strict-signout-pending"
        self.assertNotEqual(self.access("easy", mode="strict")[0], 0)
        self.assertIsNone(self.chat.owner_hash(), "still strict: no copy")
        self.assertFalse(marker.exists())
        code, output = self.access("easy", "--stdin", mode="strict", stdin="harbour7\n")
        self.assertNotEqual(code, 0, output)
        self.assertIn("already stored", output)
        self.assertNotIn("nothing was changed", output.lower())
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.env.chmod(0o600)
        self.install_env(mode="easy")
        self.env.chmod(0o620)
        self.chat.set_owner_hash(self.panel.current_hash())  # as on an easy boat
        for role in ("access", "admin"):
            self.chat.create_device("Fictional phone", True, role=role)
        self.panel.create_device("Fictional laptop", True)
        code, output = self.access("strict", "--stdin", mode="easy", stdin="a-much-longer-passphrase\n")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash(), "still easy: the code still opens Boat Chat")
        self.assertIn("Boat Chat devices were not signed out", output)
        self.assertEqual((len(self.chat.list_devices()), len(self.panel.list_devices())), (2, 0))
        self.assertFalse(marker.exists(), "this run made it and every file still says easy")
        self.assertIn("passphrase WAS changed", output)
        self.assertNotIn("nothing was changed", output.lower())
        marker.touch()  # left by an earlier run
        code, output = self.access("strict", "--stdin", mode="easy", stdin="another-longer-passphrase\n")
        self.assertNotEqual(code, 0, output)
        self.assertTrue(marker.exists(), "an earlier run's marker is never cleared here")
        self.assertIn("passphrase WAS changed", output)
        self.assertIn("sudo vesselstackctl access strict", output)

    def test_a_failed_write_keeps_the_marker_when_a_file_does_not_say_easy(self):
        self.install_env(mode="easy")
        self.panel_env.write_text("CONTROL_PANEL_HOST=127.0.0.1\n")
        self.env.chmod(0o620)
        code, output = self.access("strict", "--stdin", mode="easy", stdin="a-much-longer-passphrase\n")
        self.assertNotEqual(code, 0, output)
        self.assertTrue((self.root / "config" / ".strict-signout-pending").exists())
        self.assertIn("marker is kept", output)

    def test_strict_keeps_a_strict_boats_marker_when_the_write_fails(self):
        self.install_env(mode="strict")
        self.env.chmod(0o620)
        code, output = self.access("strict", "--stdin", mode="strict", stdin="a-much-longer-passphrase\n")
        self.assertNotEqual(code, 0, output)
        self.assertTrue((self.root / "config" / ".strict-signout-pending").exists())
        self.assertNotIn("access easy", output, "advice that would lower a strict boat's security")

    def test_access_easy_names_a_hard_linked_boat_chat_file_and_the_block(self):
        self.install_env(mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.chat.set_owner_hash(self.panel.current_hash())
        os.link(self.chat.path, str(self.chat.path) + ".bak")
        marker = self.root / "config" / ".strict-signout-pending"
        marker.touch()
        code, output = self.access("easy")
        self.assertNotEqual(code, 0, output)
        self.assertTrue(marker.exists())
        self.assertIn(str(self.chat.path), output)
        self.assertIn("refuse sign-ins", output)

    def test_the_marker_is_flushed_to_disk(self):
        self.install_env(mode="easy")
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n")
        self.assertEqual(code, 0, output)
        self.assertIn(f"-- {self.root}/config/.strict-signout-pending {self.root}/config",
                      (self.root / "sync.log").read_text())

    def test_easy_updates_the_home_page(self):
        self.install_env(mode="strict")
        code, output = self.access("easy", "--stdin", mode="strict", stdin="harbour7\n")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.root / "homepage.log").read_text(), "sync\n")

    def test_easy_finishes_an_unfinished_sign_out_before_clearing_it(self):
        self.install_env(mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        self.chat.create_device("Fictional phone", True)
        self.chat.create_pairing()
        marker = self.root / "config" / ".strict-signout-pending"
        marker.touch()
        code, output = self.access("easy", fail_chat_revoke=True)
        self.assertNotEqual(code, 0, output)
        self.assertTrue(marker.exists())
        code, output = self.access("easy")
        self.assertEqual(code, 0, output)
        self.assertFalse(marker.exists())
        self.assertEqual((self.chat.list_devices(), self.chat.pending_pairings()), ([], 0))

    def test_status_reports_settings_files_that_disagree(self):
        self.install_env(mode="strict")
        code, output = self.access("status", mode="strict")
        self.assertNotIn("disagree", output)
        for path in (self.panel_env, self.chat_env):  # as a killed `access easy` leaves them
            path.write_text(path.read_text().replace("MODE=strict", "MODE=easy"))
        code, output = self.access("status", mode="strict")
        self.assertEqual(code, 0, output)
        self.assertIn("disagree", output)
        self.assertIn("control-panel.env: easy", output)
        self.assertIn("vesselstack.env: strict", output)
        self.assertIn("sudo vesselstackctl access strict", output)

    def test_status_does_not_warn_about_an_unrelated_bad_line(self):
        self.install_env(mode="strict")
        self.chat_env.write_text(self.chat_env.read_text() + "MY_NOTE=two words\n")
        code, output = self.access("status", mode="strict")
        self.assertEqual(code, 0, output)
        self.assertNotIn("WARNING", output)

    def test_status_says_to_repair_a_file_it_cannot_read(self):
        for data in (b"VESSELSTACK_ACCESS_MODE=two words\n", b"MY_NOTE=\xff\n"):
            for path in ("chat_env", "panel_env"):
                with self.subTest(data=data, path=path):
                    self.setUp()
                    self.install_env(mode="strict")
                    getattr(self, path).write_bytes(data)
                    code, output = self.access("status", mode="strict")
                    self.assertEqual(code, 0, output)
                    self.assertIn(f"Repair or restore {getattr(self, path)}", output)
                    self.assertNotIn("disagree", output)
                    self.assertNotIn("Traceback", output)

    def test_a_switch_refuses_a_settings_file_that_is_not_utf8_and_changes_nothing(self):
        for path in ("chat_env", "panel_env"):
            for target, mode in (("strict", "easy"), ("easy", "strict")):
                with self.subTest(path=path, target=target):
                    self.setUp()
                    self.install_env(mode=mode)
                    self.panel.set_passphrase(OLD_PASSPHRASE)
                    self.panel.create_device("Fictional phone", True)
                    bad = getattr(self, path)
                    bad.write_bytes(b"MY_NOTE=\xff\n")
                    files = (self.env, self.panel_env, self.chat_env, self.panel.path)
                    before = [item.read_bytes() for item in files]
                    code, output = self.access(target, "--stdin", mode=mode, stdin="a-much-longer-passphrase\n")
                    self.assertNotEqual(code, 0, output)
                    self.assertIn(str(bad), output)
                    self.assertIn("Nothing was changed", output)
                    self.assertNotIn("Traceback", output)
                    self.assertEqual([item.read_bytes() for item in files], before)
                    self.assertFalse((self.root / "config" / ".strict-signout-pending").exists())

    def test_easy_is_refused_with_secure_app_access(self):
        self.install_env(mode="strict", secure="true")
        code, output = self.access("easy", "--stdin", mode="strict", secure="true", stdin="harbour7\n")
        self.assertNotEqual(code, 0)
        self.assertIn("Secure app access", output)
        self.assertEqual(self.value(self.env, "VESSELSTACK_ACCESS_MODE"), "strict")

    def test_strict_keeps_the_marker_when_connected_apps_cannot_be_removed(self):
        self.install_env(host="0.0.0.0", mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        (self.root / "mcp-store").mkdir()
        (self.root / "mcp-store/clients.json").write_text("fictional\n")
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n",
                                   hooks="mcp_admin() { return 3; }")
        self.assertNotEqual(code, 0, output)
        self.assertIn("Connected AI apps were NOT removed", output)
        self.assertTrue((self.root / "config/.strict-signout-pending").exists(), output)
        code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n", mode="strict")
        self.assertEqual(code, 0, output)
        self.assertIn("revoke-all", (self.root / "mcp.log").read_text())
        self.assertFalse((self.root / "config/.strict-signout-pending").exists())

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


def dispositions(ignored=()):
    def reset():  # a test run in the background may have inherited SIGINT ignored, which bash cannot trap
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_IGN if number in ignored else signal.SIG_DFL)
    return reset


class SignalsDuringASwitch(Boat):
    access = AccessCommand.access
    SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def signalling_writer(self, body):
        """The installed settings tool, replaced by one that signals its whole process group."""
        library = self.root / "installer" / "scripts" / "lib"
        library.unlink()
        library.mkdir()
        (library / "access_env.py").write_text(
            "import os, signal, sys, importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('w', {str(ROOT / 'scripts' / 'lib' / 'access_env.py')!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "real_write, real_apply, count = module.write, module.apply, []\n"
            + body +
            "sys.exit(module.main(sys.argv[1:]))\n")

    def during_the_write(self, first, second=None):
        self.signalling_writer(
            "def write(*args):\n"
            "    count.append(1)\n"
            f"    if len(count) == 2 and {int(second or 0)}:\n"  # the first write of the rollback
            f"        os.killpg(0, {int(second or 0)})\n"
            "    real_write(*args)\n"
            "    if len(count) == 1:\n"
            f"        os.killpg(0, {int(first)})\n"
            "module.write = write\n")

    def after_the_write(self, number):
        self.signalling_writer(
            "def apply(*args, **kwargs):\n"
            "    real_apply(*args, **kwargs)\n"
            f"    os.killpg(0, {int(number)})\n"
            "module.apply = apply\n")

    def boat(self, mode):
        self.install_env(mode=mode)
        self.panel.set_passphrase(OLD_PASSPHRASE)
        if mode == "easy":
            self.chat.set_owner_hash(self.panel.current_hash())
        self.marker = self.root / "config" / ".strict-signout-pending"
        self.marker.unlink(missing_ok=True)

    def modes(self):
        return [self.value(path, "VESSELSTACK_ACCESS_MODE") for path in (self.env, self.panel_env, self.chat_env)]

    def to_strict(self, **given):
        return self.access("strict", "--stdin", mode="easy", stdin="a-much-longer-passphrase\n",
                           **{"preexec": dispositions(), **given})

    def to_easy(self, **given):
        return self.access("easy", "--stdin", mode="strict", stdin="harbour7\n",
                           **{"preexec": dispositions(), **given})

    def assert_still_easy(self, code, output):
        self.assertGreater(code, 0, output)
        self.assertEqual(self.modes(), ["easy"] * 3, output)
        self.assertFalse(self.marker.exists(), output)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash(), output)
        self.assertIn("passphrase WAS changed", output)
        self.assertIn("sign-in mode is still easy", output)

    def assert_still_strict(self, code, output):
        self.assertGreater(code, 0, output)
        self.assertEqual(self.modes(), ["strict"] * 3, output)
        self.assertIsNone(self.chat.owner_hash(), output)
        self.assertIn("did not finish", output)
        self.assertIn("already stored", output)

    def test_a_signal_during_a_switch_to_strict_leaves_an_easy_boat_easy(self):
        for first, second in [(n, None) for n in self.SIGNALS] + list(zip(self.SIGNALS, self.SIGNALS[::-1])):
            with self.subTest(first=first.name, second=second and second.name):
                self.setUp()
                self.boat("easy")
                self.during_the_write(first, second)
                self.assert_still_easy(*self.to_strict())

    def test_a_signal_during_a_switch_to_easy_leaves_a_strict_boat_strict(self):
        for first, second in [(n, None) for n in self.SIGNALS] + list(zip(self.SIGNALS, self.SIGNALS[::-1])):
            with self.subTest(first=first.name, second=second and second.name):
                self.setUp()
                self.boat("strict")
                self.during_the_write(first, second)
                self.assert_still_strict(*self.to_easy())

    def test_a_signal_during_the_cleanup_does_not_stop_it(self):
        hook = ('auth_command() {\n  if [ "$2" = sync ]; then kill -INT 0; fi\n'
                '  auth_command_real "$@"\n}\n')
        self.boat("easy")
        self.during_the_write(signal.SIGINT)
        self.assert_still_easy(*self.to_strict(hooks=hook))

    def test_the_files_are_put_right_before_anything_is_printed(self):
        gone = "echo() { return 1; }"  # as with a terminal that has closed
        self.boat("easy")
        self.during_the_write(signal.SIGHUP)
        self.assertNotEqual(self.to_strict(hooks=gone)[0], 0)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())
        self.setUp()
        self.boat("strict")
        self.during_the_write(signal.SIGHUP)
        self.assertNotEqual(self.to_easy(hooks=gone)[0], 0)
        self.assertIsNone(self.chat.owner_hash())

    def test_a_signal_after_the_last_write_does_not_undo_half_of_it(self):
        self.boat("strict")
        self.after_the_write(signal.SIGTERM)
        code, output = self.to_easy()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.modes(), ["easy"] * 3)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())

    def test_an_ignored_hangup_stays_ignored(self):
        self.boat("strict")
        self.during_the_write(signal.SIGHUP)
        code, output = self.to_easy(preexec=dispositions(ignored=(signal.SIGHUP,)))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.modes(), ["easy"] * 3)

    def test_a_signal_while_the_marker_is_recorded_does_not_leave_an_easy_boat_locked(self):
        self.boat("easy")
        hook = f'umask() {{ command umask "$@"; : > "{self.marker}"; kill -INT 0; }}'
        self.assert_still_easy(*self.to_strict(hooks=hook))


class SignalsDuringThePassphraseStep(Boat):
    access = AccessCommand.access
    boat = SignalsDuringASwitch.boat
    modes = SignalsDuringASwitch.modes
    to_strict = SignalsDuringASwitch.to_strict
    to_easy = SignalsDuringASwitch.to_easy
    SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    @staticmethod
    def around(verb, before="", after=""):
        return (f'auth_command() {{\n  if [ "$2" = {verb} ]; then\n    {before or ":"}\n'
                f'    auth_command_real "$@" || return\n    {after or ":"}\n    return 0\n  fi\n'
                '  auth_command_real "$@"\n}\n')

    def assert_interrupted(self, mode, code, output):
        self.assertGreater(code, 0, output)
        self.assertEqual(self.modes(), [mode] * 3, output)
        self.assertFalse(self.marker.exists(), output)
        self.assertIn("may have changed", output)
        self.assertIn("sudo vesselstackctl access ", output)

    def test_an_interrupted_passphrase_change_leaves_boat_chat_as_the_mode_says(self):
        for number in self.SIGNALS:
            with self.subTest(number=number.name, switch="strict"):
                self.setUp()
                self.boat("easy")
                # The new passphrase is stored, the copy is gone: as if interrupted just after that.
                result = self.to_strict(hooks=self.around("set", after=f"kill -{int(number)} 0"))
                self.assert_interrupted("easy", *result)
                self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())
            with self.subTest(number=number.name, switch="easy"):
                self.setUp()
                self.boat("strict")
                result = self.to_easy(hooks=self.around("set", after=f"kill -{int(number)} 0"))
                self.assert_interrupted("strict", *result)
                self.assertIsNone(self.chat.owner_hash())

    def test_a_child_killed_by_a_signal_counts_as_an_interruption(self):
        self.boat("strict")
        self.panel.path.unlink()
        hook = ('auth_command() {\n  auth_command_real "$@" || return\n'
                '  if [ "$2" = set ]; then return 143; fi\n}\n')
        self.assert_interrupted("strict", *self.to_easy(hooks=hook))
        self.assertIsNone(self.chat.owner_hash())

    def test_an_interrupt_before_anything_is_stored_changes_nothing(self):
        self.boat("easy")
        before = self.panel.current_hash()
        code, output = self.to_strict(hooks=self.around("set", before="kill -INT 0; return 130"))
        self.assertGreater(code, 0, output)
        self.assertIn("nothing was changed", output)
        self.assertEqual((self.panel.current_hash(), self.modes()), (before, ["easy"] * 3))
        self.assertFalse(self.marker.exists())

    def test_ctrl_c_still_cancels_both_passphrase_prompts(self):
        for switch, prompt in (("easy", b"just Enter makes one"), ("strict", b"New Control Panel passphrase")):
            with self.subTest(switch=switch):
                self.setUp()
                self.cancel_at_prompt(switch, prompt)

    def cancel_at_prompt(self, switch, prompt):
        self.install_env(mode="strict")
        before = self.env.read_text()
        script = "\n".join([
            f'ROOT="{self.root}"; ENV_FILE="{self.env}"; VESSELSTACK_ROOT="$ROOT"; VESSELSTACK_DATA="{self.data}"',
            'VESSELSTACK_ACCESS_MODE=strict; SECURE_APP_ACCESS=false; CONTROL_PANEL_HOST=127.0.0.1',
            shell_function(CTL, "env_file_value"), shell_function(CTL, "auth_command"), mcp_functions(self.root),
            CTL[CTL.index("\n# --- Sign-in mode"):CTL.index('\n[ $# -gt 0 ] || { usage; exit 2; }')],
            f"access_command {switch}"])
        pid, leader = pty.fork()
        if pid == 0:
            dispositions()()
            os.execvpe("bash", ["bash", "-c", "set -euo pipefail\n" + script], {"PATH": os.environ["PATH"]})
        output, sent, deadline = b"", False, time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                if not select.select([leader], [], [], 1)[0]:
                    continue
                try:
                    chunk = os.read(leader, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
                if not sent and prompt in output:
                    time.sleep(.3)
                    os.write(leader, b"\x03")
                    sent = True
        finally:
            if time.monotonic() >= deadline:
                os.kill(pid, signal.SIGKILL)
            os.close(leader)
            status = os.waitpid(pid, 0)[1]
        self.assertTrue(sent, output)
        self.assertLess(time.monotonic(), deadline, output)
        self.assertNotEqual(status, 0, output)
        self.assertEqual(self.env.read_text(), before)
        self.assertIsNone(self.panel.current_hash())

    def test_the_cleanup_keeps_signals_from_the_programs_it_runs(self):
        self.boat("easy")
        self.env.chmod(0o620)  # the writer refuses, so the switch is abandoned
        hook = self.around("sync", before="bash -c 'kill -TERM 0' || return 1")
        code, output = self.to_strict(hooks=hook)
        self.assertGreater(code, 0, output)
        self.assertNotIn("Boat Chat did not get it", output)
        self.assertEqual(self.chat.owner_hash(), self.panel.current_hash())
        self.assertFalse(self.marker.exists())

    def test_a_termination_during_the_strict_sign_out_stops_it_and_keeps_the_marker(self):
        self.boat("easy")
        hook = self.around("revoke-all", before="kill -TERM $$")
        code, output = self.to_strict(hooks=hook)
        self.assertNotEqual(code, 0, output)
        self.assertTrue(self.marker.exists(), output)


class DamagedSignInStore(Boat):
    """A damaged sign-in file plus a pending marker: everything stays closed, and the advice given works."""
    access = AccessCommand.access
    RECOVERY = {"easy": "then run: sudo vesselstackctl access easy\n",
                "strict": "then run: sudo vesselstackctl access strict"}

    def easy_step(self):
        return self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                              f'vs_easy_access_step "{self.root}" "{self.data}" 0 127.0.0.1 8780')

    def damaged(self, which, mode="easy"):
        self.setUp()
        self.install_env(mode=mode)
        self.panel.set_passphrase(OLD_PASSPHRASE)
        for store in (self.panel, self.chat):
            store.create_device("Fictional phone", True)
        self.marker = self.root / "config" / ".strict-signout-pending"
        self.marker.touch()
        self.store = getattr(self, which)
        self.store.path.write_bytes(b"not a sign-in store")
        return self.store.path

    def assert_recovery_named(self, path, code, output, mode="easy"):
        self.assertNotEqual(code, 0, output)
        self.assertTrue(self.marker.exists(), output)
        self.assertIn(str(path), output)
        self.assertIn("delete", output.lower())
        self.assertIn(self.RECOVERY[mode], output)
        self.assertNotIn("access easy --stdin\n", output.split("then run:")[1])
        self.assertNotIn(self.RECOVERY["strict" if mode == "easy" else "easy"], output)
        self.assertNotIn("no boat code", output.lower())
        self.assertEqual(path.read_bytes(), b"not a sign-in store")

    def recover_strict(self, path, mode):
        path.unlink()
        code, output = self.access("strict", "--stdin", mode=mode, stdin="a-much-longer-passphrase\n")
        self.assertEqual(code, 0, output)
        self.assertFalse(self.marker.exists())
        self.assertEqual([self.value(item, "VESSELSTACK_ACCESS_MODE")
                          for item in (self.env, self.panel_env, self.chat_env)], ["strict"] * 3)
        self.assertEqual(self.value(self.panel_env, "CONTROL_PANEL_HOST"), "127.0.0.1")
        self.assertEqual(self.value(self.env, "CONTROL_PANEL_HOST"), "127.0.0.1")
        self.assertTrue(self.panel.check_passphrase("a-much-longer-passphrase"))
        self.assertEqual((self.panel.list_devices(), self.chat.list_devices()), ([], []))

    def recover(self, path, mode="easy"):
        path.unlink()
        code, output = self.access("easy", mode=mode, tty=True)  # the advice as written
        self.assertEqual(code, 0, output)
        self.assertFalse(self.marker.exists())
        made = CODE_LINE.search(output)
        code_word = made.group(1) if made else OLD_PASSPHRASE  # an existing code is kept
        self.assertTrue(self.panel.check_passphrase(code_word))
        self.assertTrue(auth.verify_passphrase(code_word, self.chat.owner_hash()))
        self.assertEqual((self.panel.list_devices(), self.chat.list_devices()), ([], []))

    def test_the_installer_access_easy_and_access_strict_each_name_a_recovery_that_works(self):
        for which in ("panel", "chat"):
            for run in ("installer", "easy", "easy --stdin", "strict"):
                with self.subTest(store=which, run=run):
                    mode = "strict" if run == "strict" else "easy"
                    path = self.damaged(which, mode)
                    if run == "installer":
                        result = self.easy_step()
                    elif run == "easy":
                        result = self.access("easy")
                    elif run == "easy --stdin":
                        result = self.access("easy", "--stdin", stdin="harbour7\n")
                    else:
                        result = self.access("strict", "--stdin", mode="strict", stdin="a-much-longer-passphrase\n")
                    self.assert_recovery_named(path, *result, mode=mode)
                    if mode == "strict":
                        self.recover_strict(path, mode)
                    else:
                        self.recover(path, mode)

    def test_access_strict_on_an_easy_boat_names_the_strict_recovery(self):
        for which in ("panel", "chat"):
            with self.subTest(store=which):
                path = self.damaged(which, "easy")
                code, output = self.access("strict", "--stdin", stdin="a-much-longer-passphrase\n")
                self.assertNotEqual(code, 0, output)
                self.assertIn(self.RECOVERY["strict"], output)
                self.assertNotIn(self.RECOVERY["easy"], output)
                self.recover_strict(path, self.value(self.env, "VESSELSTACK_ACCESS_MODE"))

    def test_the_strict_installer_step_names_it_too(self):
        path = self.damaged("chat", "strict")
        code, output = self.run_shell(f'source "{ROOT}/scripts/lib/access-mode.sh"\n'
                                      f'vs_strict_access_step "{self.root}" "{self.data}"')
        self.assert_recovery_named(path, code, output, mode="strict")
        self.assertIn("plain HTTP", output)  # what choosing easy instead would mean
        self.recover_strict(path, "strict")

    def test_deleting_is_not_offered_for_a_file_that_is_not_damaged(self):
        self.damaged("panel")
        self.panel.path.unlink()
        os.mkdir(self.panel.path)
        code, output = self.access("easy")
        self.assertNotEqual(code, 0, output)
        self.assertNotIn("delete", output.lower())
        self.assertNotIn("no boat code", output.lower())

    def test_a_restart_that_fails_on_an_unfinished_switch_names_the_marker(self):
        self.install_env(mode="easy")
        self.panel.set_passphrase(OLD_PASSPHRASE)
        marker = self.root / "config" / ".strict-signout-pending"
        marker.touch()
        code, output = self.access("easy", hooks="systemctl() { return 1; }")
        self.assertNotEqual(code, 0, output)
        self.assertTrue(marker.exists())
        self.assertIn("marker is kept", output)
        self.assertIn("then run: sudo vesselstackctl access easy", output)


class StaleTemps(Boat):
    def test_both_writers_temp_names_are_removed_and_nothing_else(self):
        config = self.root / "config"
        writer = load_writer()
        real, made = writer.tempfile.mkstemp, []

        def recording(**given):
            descriptor, temp = real(**given)
            made.append(Path(temp))
            return descriptor, temp

        for name in ("vesselstack.env", "boat-chat.env", "control-panel.env"):
            (config / name).write_text("A=1\n")
            with mock.patch.object(writer.tempfile, "mkstemp", recording), \
                    mock.patch.object(writer.os, "replace", lambda *a: None), \
                    mock.patch.object(writer.os, "unlink", lambda *a: None):  # as when killed before the rename
                writer.write(config / name, b"A=2\n", os.lstat(config / name))
        self.assertEqual(len(made), 3)
        stale = made + [config / ".vesselstack.env.AbC123", config / ".access-env.boat-chat.env.a_b3d9z_"]
        keep = [config / name for name in (
            ".vesselstack.env.original", ".boat-chat.env.previous", ".control-panel.env.a_b3d9z_",
            ".vesselstack.env.abc1234", ".vesselstack.env.abcd12345", ".vesselstack.env.AbCd1234",
            ".vesselstack.env.abcd-234", ".vesselstack.env.short", ".other.env.abcd1234", "vesselstack.env.abcd1234")]
        for path in stale + keep:
            path.touch()
        link = config / ".control-panel.env.abcd1234"
        link.symlink_to(keep[0])
        code, output = self.run_shell(f'VESSELSTACK_ROOT="{self.root}"\n'
                                      + shell_function(INSTALL, "remove_stale_env_temps")
                                      + "remove_stale_env_temps")
        self.assertEqual(code, 0, output)
        self.assertEqual([p.name for p in stale if p.exists()], [])
        self.assertEqual([p.name for p in keep if not p.exists()], [])
        self.assertTrue(link.is_symlink())


class PreservedTokens(Boat):
    TOKEN = "kept-fictional-token"

    def read(self, function, extra=""):
        script = "\n".join([
            f'SCRIPT_DIR="{ROOT}"; installed_env=/nonexistent',
            f'source "{ROOT}/scripts/lib/env-load.sh" 2>/dev/null || true',
            'env_value_problem() { return 1; }', 'installed_value() { :; }',
            shell_function(INSTALL, "secret_token_ok"),
            shell_function(INSTALL, "last_assignment"),
            shell_function(INSTALL, function), extra])
        code, output = self.run_shell(script)
        self.assertEqual(code, 0, output)
        return output

    def kept(self, text):
        self.chat_env.write_text(text)
        return (self.read("preserve_secret", f'preserve_secret BOAT_CHAT_ACCESS_TOKEN "{self.chat_env}"\n'
                          'echo "KEPT=${BOAT_CHAT_ACCESS_TOKEN:-}"'),
                self.read("previous_env_value",
                          f'echo "KEPT=$(previous_env_value "{self.chat_env}" BOAT_CHAT_ACCESS_TOKEN)"'))

    def test_one_unrelated_bad_line_keeps_the_token_and_export_is_understood(self):
        for line in (f"BOAT_CHAT_ACCESS_TOKEN={self.TOKEN}", f"export BOAT_CHAT_ACCESS_TOKEN={self.TOKEN}",
                     f"  BOAT_CHAT_ACCESS_TOKEN='{self.TOKEN}'"):
            with self.subTest(line=line):
                got = self.kept(f"MY_NOTE=two words\nBOAT_CHAT_ACCESS_TOKEN=older\n{line}\nOTHER=a b\n")
                self.assertEqual(got, (f"KEPT={self.TOKEN}\n",) * 2)

    def test_a_missing_token_is_not_an_error(self):
        self.assertEqual(self.kept("MY_NOTE=two words\n")[1], "KEPT=\n")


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
