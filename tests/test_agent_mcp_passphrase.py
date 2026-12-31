"""A changed Control Panel passphrase removes connected AI apps, whichever command changes it.

The real sign-in helper is run from a copy of common/ with a stand-in mcp_admin.py beside it.  All data is
fictional.
"""
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = (ROOT / "scripts/vesselstackctl").read_text()
PASS = "fictional owner passphrase"
OTHER = "another fictional passphrase"
ADMIN = """import json, os, sys, time
directory = os.environ["AGENT_MCP_DIR"]
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "admin.log"), "a") as log:
    log.write(sys.argv[1] + "\\n")
if os.path.exists(os.path.join(here, "slow")):
    time.sleep(30)
if os.path.exists(os.path.join(here, "fail")):
    sys.exit(3)
print(json.dumps({"ok": True, "revoked": 1}))
"""


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Boat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        for folder in ("common", "agent-mcp", "config", "data/boat-chat", "apps"):
            (self.base / folder).mkdir(parents=True)
        for name in ("vesselstack_auth.py", "vesselstack_authctl.py", "qrcodegen.py"):
            shutil.copy(ROOT / "common" / name, self.base / "common" / name)
        (self.base / "agent-mcp/mcp_admin.py").write_text(ADMIN)
        self.apps = self.base / "apps"
        (self.apps / "clients.json").write_text("{}")
        self.marker = self.apps / "apps-to-be-removed"

    def env(self, mode):
        return {**os.environ, "VESSELSTACK_ROOT": str(self.base), "VESSELSTACK_DATA": str(self.base / "data"),
                "VESSELSTACK_ACCESS_MODE": mode, "AGENT_MCP_DIR": str(self.apps)}

    def run_helper(self, *args, stdin="", mode="strict"):
        return subprocess.run([sys.executable, "-I", "-B", str(self.base / "common/vesselstack_authctl.py"), *args],
                              input=stdin, text=True, capture_output=True, env=self.env(mode), timeout=60)

    def removals(self):
        log = self.base / "agent-mcp/admin.log"
        count = len(log.read_text().splitlines()) if log.exists() else 0
        log.unlink(missing_ok=True)
        return count

    def hash_line(self):
        auth = load("vs_auth_for_hash", ROOT / "common/vesselstack_auth.py")
        return auth.hash_passphrase(OTHER) + "\n"


class Paths(Boat):
    def paths(self):
        yield ("passphrase", "set", "panel", "--stdin"), PASS + "\n", "strict"
        yield ("passphrase", "set", "--stdin", "panel"), OTHER + "\n", "strict"
        yield ("passphrase", "set-hash", "panel"), self.hash_line(), "strict"
        yield ("passphrase", "clear", "panel"), "", "strict"
        yield ("passphrase", "set-hash", "--if-unset", "panel"), self.hash_line(), "strict"
        yield ("passphrase", "clear", "panel"), "", "easy"
        yield ("passphrase", "generate", "boat"), "", "easy"
        yield ("passphrase", "set", "boat", "--stdin"), "k7m2qx9a\n", "easy"

    def test_every_change_of_the_panel_record_removes_apps(self):
        for args, stdin, mode in self.paths():
            done = self.run_helper(*args, stdin=stdin, mode=mode)
            self.assertEqual((done.returncode, self.removals()), (0, 1), (args, done.stderr))
            self.assertIn("were removed", done.stderr)
            self.assertFalse(self.marker.exists())

    def test_a_failed_removal_keeps_the_marker_and_exits_5(self):
        (self.base / "agent-mcp/fail").write_text("")
        for args, stdin, mode in self.paths():
            done = self.run_helper(*args, stdin=stdin, mode=mode)
            self.assertEqual(done.returncode, 5, (args, done.stderr))
            self.assertIn("may still be connected", done.stderr)
            self.assertTrue(self.marker.exists())
        done = self.run_helper("passphrase", "status", "panel")
        self.assertIn("panel passphrase: set", done.stdout)
        self.assertEqual(self.run_helper("apps", "finish").returncode, 5)
        (self.base / "agent-mcp/fail").unlink()
        self.assertEqual(self.run_helper("apps", "finish").returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_boat_chat_alone_and_a_refused_change_remove_nothing(self):
        for args, stdin in ((("passphrase", "set", "chat", "--stdin"), PASS + "\n"),
                            (("passphrase", "clear", "chat"), ""),
                            (("passphrase", "set", "panel", "--stdin"), "short\n")):
            self.run_helper(*args, stdin=stdin)
            self.assertEqual(self.removals(), 0, args)
            self.assertFalse(self.marker.exists())
        self.run_helper("passphrase", "set", "panel", "--stdin", stdin=PASS + "\n")
        self.removals()
        done = self.run_helper("passphrase", "set-hash", "panel", "--if-unset", stdin=self.hash_line())
        self.assertEqual((done.returncode, self.removals()), (3, 0))
        self.assertFalse(self.marker.exists())

    def test_never_installed_runs_nothing(self):
        (self.apps / "clients.json").unlink()
        done = self.run_helper("passphrase", "set", "panel", "--stdin", stdin=PASS + "\n")
        self.assertEqual((done.returncode, self.removals()), (0, 0))
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()), [])

    def test_a_damaged_app_store_is_still_removed(self):
        (self.apps / "clients.json").write_text("not json")
        done = self.run_helper("passphrase", "set", "panel", "--stdin", stdin=PASS + "\n")
        self.assertEqual((done.returncode, self.removals()), (0, 1))

    @unittest.skipIf(os.geteuid() == 0, "root writes into a read-only folder")
    def test_a_later_failure_after_the_change_still_removes_and_keeps_its_status(self):
        self.run_helper("passphrase", "set", "boat", "--stdin", stdin="k7m2qx9a\n", mode="easy")
        self.removals()
        chat = self.base / "data/boat-chat"
        chat.chmod(0o500)
        self.addCleanup(chat.chmod, 0o700)
        done = self.run_helper("passphrase", "set", "panel", "--stdin", stdin="p4n8vz2c\n", mode="easy")
        self.assertEqual((done.returncode, self.removals()), (1, 1), done.stderr)

    def test_a_death_between_the_change_and_the_removal_is_finished_later(self):
        (self.base / "agent-mcp/slow").write_text("")
        child = subprocess.Popen([sys.executable, "-I", "-B", str(self.base / "common/vesselstack_authctl.py"),
                                  "passphrase", "set", "panel", "--stdin"], stdin=subprocess.PIPE, text=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env("strict"),
                                 start_new_session=True)
        child.stdin.write(PASS + "\n")
        child.stdin.close()
        log = self.base / "agent-mcp/admin.log"
        for _ in range(600):
            if log.exists() and log.read_text():
                break
            time.sleep(0.05)
        child.send_signal(signal.SIGINT)     # ignored from the marker until the removal ends
        time.sleep(0.3)
        self.assertIsNone(child.poll())
        os.killpg(child.pid, signal.SIGKILL)  # the group this test started
        child.wait()
        self.assertTrue(self.marker.exists())
        self.assertIn("panel passphrase: set", self.run_helper("passphrase", "status", "panel").stdout)
        (self.base / "agent-mcp/slow").unlink()
        self.assertEqual(self.run_helper("apps", "finish").returncode, 0)
        self.assertFalse(self.marker.exists())


class Marked(Boat):
    def test_apps_that_could_only_be_marked_keep_the_marker(self):
        """The helper reports success when the marker alone blocks the keys: forgetting it would revive them."""
        (self.base / "agent-mcp/mcp_admin.py").write_text('print(\'{"ok": true, "revoked": 0, "marked": true}\')\n')
        done = self.run_helper("passphrase", "set", "panel", "--stdin", stdin=PASS + "\n")
        self.assertEqual(done.returncode, 5, done.stderr)
        self.assertTrue(self.marker.exists())


class Store(unittest.TestCase):
    def test_while_the_marker_exists_no_key_is_accepted_and_none_is_added(self):
        sys.path.insert(0, str(ROOT / "agent-mcp"))
        self.addCleanup(sys.path.remove, str(ROOT / "agent-mcp"))
        import mcp_admin
        import mcp_clients
        with tempfile.TemporaryDirectory() as temp:
            admin = mcp_admin.Admin(temp, temp, uid=-1)
            _, token = admin.add("laptop")
            reader = mcp_clients.Reader(admin.path, {os.geteuid()})
            self.assertTrue(reader.verify(token))
            marker = Path(temp) / mcp_clients.REMOVE_MARKER
            marker.write_text("")
            self.assertIsNone(reader.verify(token))
            with self.assertRaises(mcp_admin.Stop) as refused:
                admin.add("phone")
            self.assertEqual(refused.exception.code, "pending")
            admin.revoke_all()
            self.assertFalse(marker.exists())
            self.assertIsNone(reader.verify(token))


class Controller(unittest.TestCase):
    def test_a_missing_marker_is_not_proof_that_apps_were_removed(self):
        def function(name):
            start = CTL.index(f"\n{name}() {{") + 1
            return CTL[start:CTL.index("\n}\n", start) + 3]

        start = CTL.index('    access) access_command "$@"')
        branch = CTL[start:CTL.index(";;", start) + 2]
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "clients.json").write_text("{}")  # no removal marker beside it
            for access, revoke, expected in (("MCP_APPS_LEFT=1", 3, (1, 1)), ("MCP_APPS_LEFT=1", 0, (0, 1)),
                                             ("MCP_APPS_LEFT=1; mcp_revoke_all", 0, (0, 1)), (":", 3, (0, 0))):
                log = Path(temp) / "log"
                log.write_text("")
                script = "\n".join([
                    f'MCP_STORE_DIR="{temp}"', function("mcp_revoke_all"),
                    function("mcp_no_store"),
                    f'mcp_admin() {{ echo "$*" >> "{log}"; return {revoke}; }}',
                    f"access_command() {{ {access}; }}",
                    f"case access in\n{branch}\nesac",
                ])
                done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
                self.assertEqual((done.returncode, len(log.read_text().splitlines())), expected, (access, done.stderr))

    def test_access_goes_on_when_only_the_removal_failed(self):
        start = CTL.index("\nauth_store_step() {") + 1
        step = CTL[start:CTL.index("\n}\n", start) + 3]
        for status, expected in ((0, "0 0"), (5, "0 1"), (1, "1 0"), (130, "130 0")):
            script = f"{step}\nauth_command() {{ return {status}; }}\nrc=0; auth_store_step x || rc=$?; echo $rc ${{MCP_APPS_LEFT:-0}}"
            done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual(done.stdout.strip(), expected)


if __name__ == "__main__":
    unittest.main()
