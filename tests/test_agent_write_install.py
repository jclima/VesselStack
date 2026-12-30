#!/usr/bin/env python3
"""System integration of the write service: the root helper, the unit, the installer and the CLI.

All data is fictional."""
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_admin
import aw_store
import aw_template
import aw_server
import hot_journal
from agent_write_rig import Case

fake = rig.fake
UNIT = (ROOT / "systemd" / "vesselstack-agent-write.service.in")
INSTALL = (ROOT / "install.sh").read_text()
CTL = (ROOT / "scripts" / "vesselstackctl").read_text()


def jwt(name):
    return "eyJ%s.eyJ%s.sig%s" % (name, name, name)


class AdminCase(Case):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.r = self.rig()
        self.token = self.dir / "agent-write" / "ha-token"

    def run_admin(self, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            code = aw_admin.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def save(self, token, url=None):
        return self.run_admin("token", "--url", url or self.r.ha.url, "--token-file", str(self.token),
                              stdin=token + "\n")


def shell_function(name):
    start = CTL.index("\n%s() {" % name)
    return CTL[start:CTL.index("\n}\n", start)] + "\n}\n"


class StoreOwnerTests(AdminCase):
    """The store's folder belongs to the service user.  The root drop itself is proved on Linux by
    test-agent-write-linux.sh; here the child runs as this user."""

    def setUp(self):
        super().setUp()
        self.state = self.dir / "state"
        self.state.mkdir()
        self.db = str(self.state / "proposals.sqlite")
        store = aw_store.Store(self.db)
        self.ident = store.add_pending({"target_entity": rig.LOAD, "target_kind": "other"}, {"fixed": []}, {}, {},
                                       0)["id"]
        store.transition(self.ident, "pending", "approved")
        store.close()

    def forked(self):
        for name, value in (("_owner", lambda db: (os.getuid(), os.getgid())), ("_drop", lambda uid, gid: None)):
            patch = mock.patch.object(aw_admin, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def cannot_be_told(self):
        code, out, err = self.run_admin("heaters", "--db", self.db)
        self.assertEqual((code, out), (aw_admin.NOT_OFF, ""), err)
        self.assertIn("cannot be read", err)

    def test_a_linked_store_is_refused_and_not_touched(self):
        real = self.dir / "elsewhere.sqlite"
        os.rename(self.db, str(real))
        real.chmod(0o644)
        os.symlink(str(real), self.db)
        before = real.read_bytes()
        self.cannot_be_told()
        self.assertEqual(self.run_admin("recover", "--db", self.db)[0], 1)
        code, _, err = self.run_admin("forget", "--db", self.db, "--url", self.r.ha.url, "--token-file",
                                      str(self.token), "--id", self.ident)
        self.assertEqual(code, aw_admin.NO_ROW)
        self.assertIn("damaged", err)
        self.assertEqual((real.read_bytes(), stat.S_IMODE(real.stat().st_mode)), (before, 0o644))

    def test_the_child_answers_as_a_direct_read_does(self):
        direct = aw_admin.rows(self.db)
        self.forked()
        self.assertEqual(aw_admin.rows(self.db), direct)
        self.assertEqual(direct, [("approved", "other", rig.LOAD)])

    def test_an_unusable_reply_cannot_be_told(self):
        good = ["approved", "other", rig.LOAD, "0" * 32, False, "", "vesselstack_agent_" + "0" * 12]
        self.forked()
        replies = [None, 5, "x" * (aw_admin.MAX_REPLY + 1), [good[:3]]]
        for index, bad in ((2, "switch.a\x1b[2J"), (3, "0; reboot"), (4, 0), (6, "../x"), (1, ["heater"])):
            replies.append([good[:index] + [bad] + good[index + 1:]])
        for reply in replies:
            with self.subTest(reply=str(reply)[:60]), mock.patch.object(aw_admin, "_read_rows", lambda db: reply):
                self.cannot_be_told()

    def test_a_child_that_crashes_fails_or_hangs_cannot_be_told(self):
        self.forked()

        def fail(db):
            raise RuntimeError("x")

        for work in (lambda db: os.kill(os.getpid(), signal.SIGKILL), fail, lambda db: time.sleep(30)):
            with mock.patch.object(aw_admin, "_read_rows", work), mock.patch.object(aw_admin, "CHILD_TIMEOUT", 1):
                self.cannot_be_told()

    def test_a_killed_writers_journal_is_still_rolled_back(self):
        connection = sqlite3.connect(self.db)
        hot_journal.fill(connection)
        connection.commit()
        connection.close()
        subprocess.run([sys.executable, hot_journal.__file__, self.db, "UPDATE proposals SET result='half'"],
                       check=False)
        self.assertTrue(os.path.getsize(self.db + "-journal"))
        self.forked()
        self.assertEqual(self.run_admin("recover", "--db", self.db)[0], 0)
        self.assertFalse(os.path.lexists(self.db + "-journal"))

    def test_the_token_is_read_only_after_the_last_child(self):
        self.save(fake.ADMIN_TOKEN)
        self.forked()
        order, child, read = [], aw_admin._in_child, aw_admin.read_token
        with mock.patch.object(aw_admin, "_in_child", lambda *a: order.append("child") or child(*a)), \
                mock.patch.object(aw_admin, "read_token", lambda p: order.append("token") or read(p)):
            code, out, err = self.run_admin("forget", "--db", self.db, "--url", self.r.ha.url, "--token-file",
                                            str(self.token), "--id", self.ident, "--statement",
                                            aw_admin.statement(rig.LOAD))
        self.assertEqual(code, 0, err)
        self.assertEqual(order, ["child", "child", "token"])

    def test_a_row_that_changed_while_the_owner_was_asked_is_not_recorded(self):
        def answer(expected, given):
            store = aw_store.Store(self.db)
            store.forget(self.ident)
            store.close()

        with mock.patch.object(aw_admin, "_stated", answer):
            code, out, err = self.run_admin("forget", "--db", self.db, "--url", self.r.ha.url, "--token-file",
                                            str(self.token), "--id", self.ident)
        self.assertEqual((code, out), (aw_admin.NO_ROW, ""), err)

    def test_a_journal_beside_a_staged_store_is_set_aside_unread(self):
        Path(self.db + "-journal").write_bytes(b"fictional planted journal")
        self.assertEqual(self.run_admin("restore-prepare", "--db", self.db)[0], 0)
        aside = [name for name in os.listdir(str(self.state)) if ".unused-" in name]
        self.assertEqual([(self.state / name).read_bytes() for name in aside], [b"fictional planted journal"])

    def heater_backup(self, *statements, pending=False):
        """The store as a backup holds it, with a heater installed, then changed by statements."""
        store = aw_store.Store(self.db)
        heater = store.add_pending({"target_entity": rig.HEATER, "target_kind": "heater"}, {"fixed": []}, {}, {},
                                   0)["id"]
        store.transition(heater, "pending", "approved")
        store.transition(heater, "approved", "applied")
        if pending:
            store.add_pending({"target_entity": "switch.third", "target_kind": "other"}, {"fixed": []}, {}, {}, 0)
        store.close()
        connection = sqlite3.connect(self.db)
        with connection:
            for statement in statements:
                connection.execute(statement)
        connection.close()
        return heater

    def prepared(self):
        """(latched heater rows, all rows, set aside copies) after restore-prepare."""
        code, _, err = self.run_admin("restore-prepare", "--db", self.db)
        self.assertEqual(code, 0, err)
        connection = sqlite3.connect(self.db)
        self.addCleanup(connection.close)
        found = connection.execute("SELECT count(latched_at), count(*) FROM proposals").fetchone()
        aside = [name for name in os.listdir(str(self.state)) if ".damaged-" in name]
        self.assertEqual("damaged" in err, bool(aside), err)
        return found + (len(aside),)

    UNLATCH = ("CREATE TRIGGER t AFTER UPDATE ON proposals WHEN NEW.latched_at IS NOT NULL BEGIN "
               "UPDATE proposals SET latched_at=NULL WHERE id=NEW.id; END")

    def test_a_normal_backed_up_store_is_latched_and_kept(self):
        self.heater_backup()
        self.assertEqual(self.prepared(), (1, 2, 0))

    def test_a_backed_up_store_with_anything_added_is_set_aside_before_it_is_written(self):
        added = {"trigger": (self.UNLATCH,),
                 "trigger on expiry": ("UPDATE proposals SET expires_at=0 WHERE status='pending'",
                                       "CREATE TRIGGER t AFTER UPDATE ON proposals BEGIN DELETE FROM proposals; END"),
                 "view": ("CREATE VIEW v AS SELECT 1",),
                 "index": ("CREATE INDEX extra ON events(at)",),
                 "table": ("CREATE TABLE extra(n)",),
                 "column": ("ALTER TABLE proposals ADD COLUMN extra TEXT",)}
        for name, statements in added.items():
            with self.subTest(name):
                for left in os.listdir(str(self.state)):
                    os.unlink(str(self.state / left))
                aw_store.Store(self.db).close()
                self.heater_backup(*statements, pending=name == "trigger on expiry")
                before = Path(self.db).read_bytes()
                self.assertEqual(self.prepared(), (0, 0, 1))
                kept = [entry for entry in self.state.iterdir() if ".damaged-" in entry.name]
                self.assertEqual([entry.read_bytes() for entry in kept], [before])

    def test_a_heater_that_does_not_stay_latched_sets_the_store_aside(self):
        self.heater_backup(self.UNLATCH)
        with mock.patch.object(aw_admin, "_check_objects", lambda db: None):
            self.assertEqual(self.prepared(), (0, 0, 1))

    def test_a_child_does_not_outlive_a_killed_caller(self):
        note = self.dir / "child"
        program = ("import os, sys, time\n"
                   "sys.path.insert(0, %r)\n"
                   "import aw_admin\n"
                   "aw_admin.CHILD_TIMEOUT = 2\n"
                   "aw_admin._drop = lambda uid, gid: None\n"
                   "def work():\n"
                   "    with open(%r, 'w') as handle:\n"
                   "        handle.write(str(os.getpid()))\n"
                   "    time.sleep(60)\n"
                   "aw_admin._in_child((os.getuid(), os.getgid()), work)\n") % (str(ROOT / "agent-write"), str(note))
        caller = subprocess.Popen([sys.executable, "-B", "-c", program])
        self.addCleanup(caller.wait)
        self.addCleanup(caller.kill)
        for _ in range(200):
            if note.exists() and note.read_text():
                break
            time.sleep(0.05)
        child = int(note.read_text())
        caller.kill()
        caller.wait()

        def running():  # a zombie that nothing reaps has ended too
            found = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout
            return bool(found.strip()) and not found.strip().startswith("Z")

        for _ in range(200):
            if not running():
                break
            time.sleep(0.05)
        self.assertFalse(running())

    def test_a_store_that_is_not_a_file_stops_the_restore_before_anything_moves(self):
        journal = self.dir / "journal"
        for make in (os.mkdir, os.mkfifo):
            with self.subTest(make.__name__):
                if os.path.isfile(self.db):
                    os.unlink(self.db)
                elif os.path.isdir(self.db):
                    os.rmdir(self.db)
                make(self.db)
                done = self.shell("agent_write_resnapshot '%s'" % journal, ["agent_write_resnapshot"])
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("is not a file", done.stderr)

    def test_a_folder_in_place_of_a_journal_does_not_block_the_store(self):
        kept = self.dir / "kept"
        kept.mkdir()
        (kept / "file").write_text("x")
        os.mkdir(self.db + "-wal")
        os.makedirs(self.db + "-journal/deeper")
        os.symlink(str(kept), self.db + "-shm")
        done = self.shell("python3() { :; }\nrestore_drop_store_leftovers journal \"$AGENT_STORE\"",
                          ["restore_drop_store_leftovers"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(os.listdir(str(self.state)), ["proposals.sqlite"])
        self.assertEqual((kept / "file").read_text(), "x")

    def probe(self, before=""):
        body = before + 'restore_probe_store_rename && echo PROBED || echo "REFUSED $restore_probe_error"'
        done = self.shell(body, ["restore_probe_store_rename"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([name for folder in (self.dir, self.state) for name in os.listdir(str(folder))
                          if name.startswith(".restore-probe")], [])
        return done.stdout.strip()

    def test_the_store_folder_is_probed_with_a_rename(self):
        self.assertEqual(self.probe(), "PROBED")
        # what a mount on the folder answers
        refusing = self.dir / "refusing"
        refusing.mkdir()
        (refusing / "python3").write_text(
            "#!%s\nimport errno, os, sys\n"
            "def rename(*a, **k):\n    raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))\n"
            "os.rename = rename\nsys.argv = sys.argv[sys.argv.index('-'):]\n"
            "exec(compile(sys.stdin.read(), 'probe', 'exec'))\n" % sys.executable)
        (refusing / "python3").chmod(0o755)
        said = self.probe("PATH='%s':$PATH\n" % refusing)
        self.assertTrue(said.startswith("REFUSED a file cannot be renamed"), said)
        self.assertIn(os.strerror(18), said)
        self.assertIn("unmount it", said)

    def test_no_store_folder_needs_no_probe(self):
        os.unlink(self.db)
        os.rmdir(str(self.state))
        done = self.shell('restore_probe_store_rename && echo PROBED', ["restore_probe_store_rename"])
        self.assertEqual((done.returncode, done.stdout), (0, "PROBED\n"), done.stderr)

    def test_the_probe_is_run_before_the_journal_is_written(self):
        stack = CTL[CTL.index("\nrestore_stack() {"):]
        self.assertLess(stack.index("! restore_probe_store_rename"), stack.index('restore_create_journal "$stage"'))

    def shell(self, body, functions):
        script = "set -u\nAGENT_STORE=%s\nSYSTEM_ROOT=%s\n" % (self.db, self.dir)
        script += "agent_admin() { '%s' -I -B '%s' \"$@\"; }\n" % (sys.executable, ROOT / "agent-write/aw_admin.py")
        script += "".join(shell_function(name) for name in functions) + body
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    def test_the_mode_is_never_changed_through_a_link(self):
        victim = self.dir / "victim"
        victim.write_text("elsewhere")
        victim.chmod(0o644)
        self.state.chmod(0o755)
        os.chmod(self.db, 0o640)
        names = ["agent_write_restore_ownership"]
        self.assertEqual(self.shell("agent_write_restore_ownership", names).returncode, 0)
        self.assertEqual((stat.S_IMODE(os.stat(self.db).st_mode), stat.S_IMODE(self.state.stat().st_mode)),
                         (0o600, 0o700))
        os.unlink(self.db)
        os.symlink(str(victim), self.db)
        self.assertEqual(self.shell("agent_write_restore_ownership", names).returncode, 0)
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o644)

    def test_a_linked_store_is_not_read_or_copied_by_the_shell(self):
        os.unlink(self.db)
        os.symlink(str(self.dir / "nowhere"), self.db)  # to -e alone there is no store at all
        found = self.shell("agent_write_unconfirmed", ["agent_write_unconfirmed"])
        self.assertEqual(found.returncode, 2, found.stderr)
        secret = self.dir / "secret"
        secret.write_text("not the store")
        os.unlink(self.db)
        os.symlink(str(secret), self.db)
        journal = self.dir / "journal"
        copy = journal / "files" / self.db.lstrip("/")
        copy.parent.mkdir(parents=True)
        copy.write_text("the earlier copy")
        done = self.shell("agent_write_resnapshot '%s'" % journal, ["agent_write_resnapshot"])
        self.assertEqual((done.returncode, copy.read_text()), (0, "the earlier copy"), done.stderr)
        self.assertIn("WARN", done.stderr)

    def test_a_restored_store_replaces_a_link_to_a_folder(self):
        folder = self.dir / "folder"
        folder.mkdir()
        os.unlink(self.db)
        os.symlink(str(folder), self.db)
        (self.dir / "new").write_text("restored")
        (self.dir / "restore_journal.py").write_bytes((ROOT / "scripts/lib/restore_journal.py").read_bytes())
        done = self.shell("restore_durable_rename '%s' '%s' \"$AGENT_STORE\"" % (self.dir, self.dir / "new"),
                          ["restore_durable_rename"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((os.listdir(str(folder)), Path(self.db).read_text()), ([], "restored"))


class TokenTests(AdminCase):
    def test_saved_root_only_and_never_printed(self):
        code, out, err = self.save(fake.ADMIN_TOKEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.token.read_text(), fake.ADMIN_TOKEN + "\n")
        self.assertEqual(stat.S_IMODE(self.token.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.token.parent.stat().st_mode), 0o700)
        self.assertEqual(os.listdir(str(self.token.parent)), ["ha-token"])
        self.assertNotIn(fake.ADMIN_TOKEN, out + err)

    def test_exit_codes(self):
        user = [t for t, role in self.r.ha.tokens.items() if role != "admin"][0]
        for code, token, url in ((3, user, None), (3, "not.a.known-token-000000000", None),
                                 (4, fake.ADMIN_TOKEN, "http://127.0.0.1:1"),
                                 (4, fake.ADMIN_TOKEN, "http://192.0.2.5:8123"), (5, "two words", None), (5, "", None)):
            got, out, err = self.save(token, url)
            self.assertEqual(got, code, err)
            self.assertFalse(self.token.exists())
            if token:
                self.assertNotIn(token, out + err)


class EnableTests(AdminCase):
    def check(self, env="", mcp=None, groups="boat", url=None, token=True):
        if token:
            self.save(fake.ADMIN_TOKEN)
        env_file = self.dir / "boat-chat.env"
        env_file.write_text(env)
        args = ["check-enable", "--url", url or self.r.ha.url, "--token-file", str(self.token), "--groups", groups,
                "--env-file", str(env_file)]
        if mcp is not None:
            path = self.dir / "mcp.json"
            path.write_text(mcp)
            args += ["--mcp", str(path)]
        return self.run_admin(*args)

    def user_token(self):
        return [t for t, role in self.r.ha.tokens.items() if role != "admin"][0]

    def test_ok_and_sudo_warns(self):
        self.assertEqual(self.check("HOME_ASSISTANT_TOKEN='%s'\n" % self.user_token())[0], 0)
        code, _, err = self.check(groups="boat sudo")
        self.assertEqual(code, 0)
        self.assertIn("sudo", err)

    def test_refusals(self):
        self.assertEqual(self.check(token=False)[0], 10)
        self.assertEqual(self.check(url="http://192.0.2.5:8123")[0], 11)
        self.assertEqual(self.check(url="http://127.0.0.1:1", token=True)[0], 14)
        for group in ("docker", "lxd", "incus", "disk"):
            self.assertEqual(self.check(groups="boat " + group)[0], 13)

    def test_enable_refuses_admin_token_in_chat_or_mcp(self):
        self.r.ha.tokens[jwt("admin")] = "admin"
        for env, mcp in (('HOME_ASSISTANT_TOKEN="%s"\n' % fake.ADMIN_TOKEN, None),
                         ("", json.dumps({"mcpServers": {"ha": {"headers": {"Authorization": "Bearer " + jwt("admin")}}}})),
                         ("", json.dumps({"mcpServers": {"ha": {"env": {"HA_TOKEN": fake.ADMIN_TOKEN}}}})),
                         ("", "not json")):
            code, out, err = self.check(env, mcp)
            self.assertEqual(code, 12, (env, mcp, err))
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn(fake.ADMIN_TOKEN, out + err)


class RemoveTests(AdminCase):
    def serve(self):
        directory = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, directory)
        path = os.path.join(directory, "s")
        api = aw_server.Api(self.r.service, self.r.store, ha=self.r.client)
        server = aw_server.Server(path, api, {1001}, {0}, peer_uid=lambda _: 0)
        server.open()
        stop = threading.Event()
        thread = threading.Thread(target=server.serve, args=(stop,), daemon=True)
        thread.start()
        self.addCleanup(server.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        return path

    def remove(self, path):
        def sleep(seconds):
            self.r.clocks.advance(30)
            self.r.service.reconcile()
        return aw_admin.remove_heaters(path, clock=self.r.clocks.monotonic, sleep=sleep)

    def test_heaters_are_removed_and_other_automations_listed(self):
        heater, other = self.r.apply(), self.r.apply(rig.other_payload())
        self.r.on()
        self.assertEqual(self.remove(self.serve()), [rig.LOAD])
        self.assertEqual((self.r.row(heater)["status"], self.r.row(other)["status"]), ("undone", "applied"))
        self.assertEqual(self.r.ha.state(rig.HEATER), "off")

    def test_a_heater_that_stays_on_is_20(self):
        self.r.apply()
        self.r.on()
        self.r.ha.stuck_on(rig.HEATER)
        with self.assertRaises(aw_admin.Stop) as caught:
            self.remove(self.serve())
        self.assertEqual(caught.exception.code, 20)
        self.assertEqual(len(self.r.ha.configs), 1)

    def test_no_service_is_21(self):
        with self.assertRaises(aw_admin.Stop) as caught:
            aw_admin.remove_heaters(str(self.dir / "none"), deadline=0)
        self.assertEqual(caught.exception.code, 21)


class StoreTests(AdminCase):
    def test_installed_never_creates_the_store(self):
        missing = self.dir / "proposals.sqlite"
        code, out, _ = self.run_admin("installed", "--db", str(missing))
        self.assertEqual((code, out.strip()), (0, "heaters=0 other=0 unfinished=0"))
        self.assertFalse(missing.exists())
        self.r.apply()
        self.assertEqual(self.run_admin("installed", "--db", str(self.r.path))[1].strip(), "heaters=1 other=0 unfinished=0")
        missing.write_bytes(b"damaged" * 100)
        self.assertEqual(self.run_admin("installed", "--db", str(missing))[0], 20)

    def test_restored_store_expires_pending_and_looks_applied_rows_up(self):
        kept = self.r.apply(rig.other_payload())
        gone = self.r.apply()
        self.r.ha.set_state("switch.spare", "off", {"friendly_name": "Spare"})
        waiting = self.r.submit(rig.other_payload(target_entity="switch.spare", name="Spare"))["id"]
        self.r.client.delete_config(self.r.row(gone)["automation_id"])
        self.r.ha.restart(target_unavailable=False)
        self.assertEqual(self.run_admin("restore-prepare", "--db", str(self.r.path))[0], 0)
        self.r.boot()
        self.assertEqual(self.r.row(waiting)["status"], "expired")
        for _ in range(8):
            self.r.clocks.advance(30)
            self.r.service.reconcile()
        self.assertEqual((self.r.row(kept)["status"], self.r.row(kept)["result"]), ("applied", ""))
        self.assertEqual(self.r.row(gone)["status"], "undone")


def section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin) + len(end)]


BLOCK = section(CTL, "# BEGIN agent-write", "# END agent-write")


def function(name, text=CTL):
    return section(text, "\n%s() {" % name, "\n}\n")


class UnitTests(unittest.TestCase):
    def test_unit_has_each_line_of_the_plan(self):
        text = UNIT.read_text().splitlines()
        for line in ("User=vesselstack-write", "ConditionPathExists=@TOKEN_FILE@", "LoadCredential=ha-token:@TOKEN_FILE@",
                     "ExecStart=/usr/bin/python3 @VESSELSTACK_ROOT@/agent-write/server.py", "Restart=always",
                     "After=docker.service network.target boot-vesselstack-restore.service", "RestartSec=5",
                     "TimeoutStopSec=30", "StateDirectory=vesselstack-agent-write", "StateDirectoryMode=0700",
                     "ReadWritePaths=-/run/vesselstack-agent-write", "NoNewPrivileges=true",
                     "ExecStartPre=+/usr/bin/install -d -m 0750 -o vesselstack-write -g @CHAT_GROUP@ "
                     "/run/vesselstack-agent-write", "PrivateTmp=true",
                     "PrivateDevices=true", "ProtectSystem=strict", "ProtectHome=true", "CapabilityBoundingSet=",
                     "InaccessiblePaths=-@VESSELSTACK_ROOT@/config -@VESSELSTACK_DATA@",
                     "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", "IPAddressDeny=any", "IPAddressAllow=localhost",
                     "RestrictNamespaces=true", "RestrictRealtime=true", "LockPersonality=true",
                     "ProtectKernelModules=true", "ProtectKernelTunables=true", "ProtectKernelLogs=true",
                     "ProtectControlGroups=true", "SystemCallArchitectures=native", "UMask=0077", "MemoryHigh=64M",
                     "MemoryMax=96M", "Environment=AGENT_WRITE_APPROVE_UIDS=0"):
            self.assertIn(line, text)
        self.assertNotIn("EnvironmentFile", UNIT.read_text())
        self.assertFalse([line for line in text if line.startswith(("RuntimeDirectory", "SupplementaryGroups"))])

    def test_installer_renders_it_twice_alike_and_enables_only_when_asked(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        script = ("set -eu\nSYSTEM_ROOT=$1\nSYSTEMD_DIR=$1\nSCRIPT_DIR=$2\nVESSELSTACK_ROOT=/opt/vesselstack\n"
                  "VESSELSTACK_DATA=/opt/vesselstack-data\nVESSELSTACK_UID=1001\nVESSELSTACK_USER=$(id -un)\nAGENT_WRITE_LIMITED_LOADS=off\n"
                  "HOME_ASSISTANT_URL=http://192.0.2.5:8123\n"
                  + section(INSTALL, "# BEGIN agent-write unit", "# END agent-write unit"))
        unit = Path(directory) / "vesselstack-agent-write.service"
        seen = []
        for _ in range(2):
            subprocess.run(["bash", "-c", script, "_", directory, str(ROOT)], check=True, capture_output=True)
            seen.append(unit.read_text())
        self.assertEqual(seen[0], seen[1])
        self.assertNotRegex(seen[0], r"@[A-Z_]+@")
        self.assertIn("Environment=AGENT_WRITE_HA_URL=http://127.0.0.1:8123\n", seen[0])
        self.assertIn("Environment=AGENT_WRITE_SUBMIT_UIDS=1001\n", seen[0])
        self.assertIn('if [ "$AGENT_WRITE_ENABLE" = true ]; then\n    systemctl enable vesselstack-agent-write.service',
                      INSTALL)
        self.assertIn(': "${AGENT_WRITE_ENABLE:=false}"', INSTALL)

    def test_the_retired_heater_setting_renders_nothing_and_is_noticed_when_on(self):
        notice = ("AGENT_WRITE_LIMITED_LOADS is no longer used. No heater is allowed until you choose it in the "
                  "Control Panel, under Connect your AI, Changes, Allowed heaters. A heater automation that already "
                  "exists gets no permit until you allow its heater. Check every heater that has one.")
        for value, said in (("on", True), ("off", False)):
            directory = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, directory)
            script = ("set -eu\nSYSTEM_ROOT=$1\nSYSTEMD_DIR=$1\nSCRIPT_DIR=$2\nVESSELSTACK_ROOT=/opt/vesselstack\n"
                      "VESSELSTACK_DATA=/opt/vesselstack-data\nVESSELSTACK_UID=1001\nVESSELSTACK_USER=$(id -un)\n"
                      "AGENT_WRITE_LIMITED_LOADS=%s\nHOME_ASSISTANT_URL=http://127.0.0.1:8123\n" % value
                      + section(INSTALL, "# BEGIN agent-write unit", "# END agent-write unit"))
            done = subprocess.run(["bash", "-c", script, "_", directory, str(ROOT)], check=True,
                                  capture_output=True, text=True)
            self.assertEqual(notice in done.stdout, said, value)
            self.assertNotIn("LIMITED_LOADS",
                             (Path(directory) / "vesselstack-agent-write.service").read_text())
        self.assertNotIn("LIMITED_LOADS", UNIT.read_text())
        self.assertNotIn("LIMITED_LOADS", (ROOT / "scripts" / "vesselstackctl").read_text())
        self.assertIn('case "$AGENT_WRITE_LIMITED_LOADS" in\n    on|off) ;;', INSTALL)  # old settings still load


class CtlCase(AdminCase):
    """The real shell functions with a stub systemctl."""

    def shell(self, body, active=True, stdin="", enabled=None, **env):
        calls = self.dir / "calls"
        script = """set -euo pipefail
ROOT=%(root)s; SYSTEM_ROOT=%(dir)s; SYSTEMD_DIR=%(dir)s/systemd; VESSELSTACK_DATA=%(dir)s/data
VESSELSTACK_ROOT=%(dir)s/app; ENV_FILE=%(dir)s/env; VESSELSTACK_USER=$(id -un)
SBIN_DIR=%(dir)s/sbin
systemctl() { echo "systemctl $*" >> %(calls)s; case "$1" in is-active) return %(rc)d ;; is-enabled) [ "$2" = --quiet ] || echo "%(enabled)s"; return %(rc)d ;; esac; }
usage() { echo usage; }
# set_env_key uses GNU --reference, which macOS does not have.
chown() { case $1 in --reference=*) ;; *) command chown "$@" ;; esac; }
chmod() { case $1 in --reference=*) ;; *) command chmod "$@" ;; esac; }
""" % {"root": ROOT, "dir": self.dir, "calls": calls, "rc": 0 if active else 1,
       "enabled": enabled if enabled is not None else "enabled" if active else "disabled"}
        script += function("set_env_key") + BLOCK + "\n" + body + "\n"
        result = subprocess.run(["bash", "-c", script], input=stdin, capture_output=True, text=True,
                                env=dict(os.environ, **env))
        log = calls.read_text().splitlines() if calls.exists() else []
        return result, log


class SafetyCtlTests(CtlCase):
    """Stopping with a heater not seen off, forgetting a row and removing Home Assistant."""

    def heater(self):
        ident = self.r.apply()
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True, exist_ok=True)
        self.r.store.close()
        shutil.copy(str(self.r.path), str(store))
        return ident, store

    def test_confirm_off_holds_until_every_heater_was_seen_off(self):
        ident, store = self.heater()
        result, log = self.shell("agent_write_command confirm-off --stopped", active=False, enabled="enabled")
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertIn(ident, result.stderr)
        self.assertIn("systemctl start vesselstack-agent-write.service", log)  # it keeps trying
        connection = sqlite3.connect(str(store))
        with connection:
            connection.execute("UPDATE proposals SET last_off=1")
        connection.close()
        for args in ("confirm-off", "confirm-off --stopped"):
            result, _ = self.shell('systemctl() { case "$1" in show) echo 0 ;; esac; }\nagent_write_command ' + args)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""), args)
        # exit status 3 with nothing listed as unconfirmed, or a status that cannot be read, holds
        for show in ("echo 3", "return 1", "true"):
            body = 'systemctl() { case "$1" in show) %s ;; esac; }\nagent_write_command confirm-off --stopped' % show
            result, _ = self.shell(body)
            self.assertEqual(result.returncode, 40, (show, result.stderr))
            self.assertIn(ident, result.stderr)

    def test_confirm_off_does_not_turn_on_a_service_that_is_off(self):
        ident, _ = self.heater()
        result, log = self.shell("agent_write_command confirm-off", active=False)  # as after a restore
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertIn(ident, result.stderr)
        self.assertIn("turned off", result.stderr)
        self.assertFalse([line for line in log if " start " in line], log)
        result, log = self.shell("agent_write_command confirm-off", enabled="enabled")  # though it did not run
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertIn("systemctl start vesselstack-agent-write.service", log)

    def test_confirm_off_stopped_does_not_start_a_turned_off_service(self):
        self.heater()
        for answer in ("disabled", "masked", "masked-runtime", "not-found"):
            result, log = self.shell("agent_write_command confirm-off --stopped", enabled=answer)
            self.assertEqual(result.returncode, 40, result.stderr)
            self.assertFalse([line for line in log if " start " in line], (answer, log))
        result, log = self.shell("agent_write_command confirm-off --stopped", active=False, enabled="")  # no answer
        self.assertIn("systemctl start vesselstack-agent-write.service", log)

    def test_a_failed_stop_with_no_store_cannot_be_told(self):
        show = 'systemctl() { case "$1" in show) %s ;; esac; }\nagent_write_command confirm-off --stopped'
        for answer, code in (("echo 3", 40), ("return 1", 40), ("echo 0", 0), ("true", 0)):
            result, _ = self.shell(show % answer)
            self.assertEqual(result.returncode, code, (answer, result.stderr))

    def test_a_misfiled_switch_not_read_off_holds_and_cannot_wedge(self):
        # A temperature rule filed as "other", being removed, its switch not read off.
        with mock.patch.object(aw_template, "check_entities"):  # as stored before the rule existed
            ident = self.r.apply(rig.other_payload(sensor_entity=rig.SENSOR, unit="\u00b0F"))
        self.r.store.transition(ident, "applied", "undoing", result="needs_heater")
        target = self.r.row(ident)["target_entity"]
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True, exist_ok=True)
        self.r.store.close()
        shutil.copy(str(self.r.path), str(store))
        (self.dir / "env").write_text("AGENT_WRITE_ENABLE=true\n")
        result, _ = self.shell("agent_write_command confirm-off")
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertIn(ident, result.stderr)
        for body in ("agent_write_remove heaters", "agent_write_disable"):  # uninstall, then disable
            result, _ = self.shell("require_root() { :; }\n" + body)
            self.assertEqual(result.returncode, 0, (body, result.stderr))
        result, _ = self.shell("require_root() { :; }\nagent_write_command forget %s --statement 'I have switched off what %s powers "
                               "at the breaker.'" % (ident, target))
        self.assertEqual(result.returncode, 0, result.stderr)
        result, _ = self.shell("agent_write_command confirm-off")
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_confirm_off_holds_when_it_cannot_be_told_and_is_silent_without_a_heater(self):
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        result, log = self.shell("agent_write_command confirm-off --stopped", active=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse([line for line in log if " start " in line], log)
        store.parent.mkdir(parents=True)
        store.write_text("not a database, and long enough to be read as one" * 20)
        result, _ = self.shell("agent_write_command confirm-off")
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertIn("not known", result.stderr)

    def test_pause_warns_until_the_heater_was_seen_off(self):
        ident, store = self.heater()
        result, log = self.shell("agent_write_pause")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("breaker", result.stderr)
        self.assertIn(ident, result.stderr)
        self.assertIn("systemctl stop vesselstack-agent-write.service", log)
        connection = sqlite3.connect(str(store))
        with connection:
            connection.execute("UPDATE proposals SET last_off=1")
        connection.close()
        self.assertNotIn("breaker", self.shell("agent_write_pause")[0].stderr)
        # an exit status other than 0 counts even when the store still says off
        body = ('systemctl() { case "$1" in show) echo 3 ;; esac; }\nagent_write_pause')
        self.assertIn("breaker", self.shell(body)[0].stderr)

    def test_a_service_that_was_already_stopped_is_not_started_by_the_pause_and_resume(self):
        # As under the Control Panel's hold: start, backup and component update leave the start to the panel.
        result, log = self.shell("AGENT_PAUSED=0\nagent_write_pause; agent_write_resume", active=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse([line for line in log if " start " in line or " stop " in line], log)

    def test_removing_home_assistant_is_refused_with_a_heater(self):
        self.heater()
        body = ("CORE_COMPONENTS=(homeassistant); persist_disabled_components() { echo PERSISTED; }\n"
                "homepage_sync() { :; }; COMPOSE=(echo compose)\n" + function("component_change")
                + "component_change remove homeassistant")
        result, _ = self.shell(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("PERSISTED", result.stdout)
        self.assertIn("agent-write forget", result.stderr)

    def test_a_failed_pause_stops_the_change(self):
        body = ("CORE_COMPONENTS=(homeassistant); persist_disabled_components() { echo PERSISTED; }\n"
                "homepage_sync() { :; }; COMPOSE=(echo compose)\nrequire_valid_component_versions() { :; }\n"
                "ha_influx_stop_and_guard() { :; }; agent_write_resume() { :; }\n"
                "systemctl() { case \"$1\" in stop) return 1 ;; esac; }\n" + function("component_change")
                + "component_change add homeassistant")
        result, _ = self.shell(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("compose", result.stdout)
        self.assertNotIn("PERSISTED", result.stdout)  # paused before anything was changed

    def test_forget_from_the_command_line(self):
        ident, store = self.heater()
        body = "require_root() { :; }\nagent_write_command forget %s" % ident
        result, _ = self.shell(body, HOME_ASSISTANT_URL=self.r.ha.url)
        self.assertEqual(result.returncode, 30, result.stderr)
        result, log = self.shell(body + " --statement 'I have switched off what switch.cabin_heater powers at "
                                 "the breaker.'", HOME_ASSISTANT_URL=self.r.ha.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(aw_admin.rows(str(store)), [])
        self.assertIn("systemctl start vesselstack-agent-write.service", log)


class CtlTests(CtlCase):
    def test_status_json_never_shows_the_token(self):
        result, _ = self.shell("agent_write_command status --json", active=False)
        self.assertEqual(json.loads(result.stdout),
                         {"installed": False, "enabled": False, "running": False, "token": "missing"})
        token = self.dir / "var/lib/vesselstack/agent-write/ha-token"
        result, _ = self.shell("agent_write_command token --stdin", stdin=fake.ADMIN_TOKEN + "\n", active=False,
                               HOME_ASSISTANT_URL=self.r.ha.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(token.is_file())
        result, _ = self.shell("agent_write_command status --json")
        self.assertEqual(json.loads(result.stdout)["token"], "set")
        self.assertNotIn(fake.ADMIN_TOKEN, result.stdout + result.stderr)
        self.assertEqual(self.shell("agent_write_command token --stdin", stdin="x y\n")[0].returncode, 5)

    def test_restore_never_turns_it_on_and_the_token_stays_out(self):
        tree = self.dir / "stage"
        root = self.dir / "app"
        wants = Path("%s%s" % (tree, self.dir / "systemd/multi-user.target.wants"))
        wants.mkdir(parents=True)
        os.symlink("../x", str(wants / "vesselstack-agent-write.service"))
        config = Path("%s%s" % (tree, root / "config"))
        config.mkdir(parents=True)
        (config / "vesselstack.env").write_text("AGENT_WRITE_ENABLE=true\n")
        store = Path("%s%s" % (tree, self.dir / "var/lib/vesselstack-agent-write"))
        store.mkdir(parents=True)
        self.r.apply()
        shutil.copy(str(self.r.path), str(store / "proposals.sqlite"))
        result, _ = self.shell("agent_write_restore_prepare %s %s" % (tree, root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.listdir(str(wants)), [])
        self.assertEqual((config / "vesselstack.env").read_text(), "AGENT_WRITE_ENABLE=false\n")
        import sqlite3
        connection = sqlite3.connect(str(store / "proposals.sqlite"))
        self.addCleanup(connection.close)
        self.assertEqual(connection.execute("SELECT result FROM proposals").fetchone()[0], "restored")

    def test_the_rollback_copy_is_the_store_after_the_stop(self):
        journal = self.dir / "journal"
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        copy = Path("%s/files%s" % (journal, store))
        for path, text in ((store, "after the stop"), (copy, "before the stop")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        result, _ = self.shell("agent_write_resnapshot %s" % journal)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(copy.read_text(), "after the stop")

    def test_status_needs_no_lifecycle_lock(self):
        check = function("command_needs_lifecycle_lock")
        for args, code in (("agent-write status", 1), ("agent-write enable", 0), ("agent-write token", 0)):
            self.assertEqual(subprocess.run(["bash", "-c", check + "command_needs_lifecycle_lock " + args]).returncode,
                             code, args)

    def test_stop_stack_stops_the_write_service_first(self):
        body = function("stop_unit_if_present") + function("stop_telemetry") + function("stop_stack")
        result, log = self.shell(body + 'fake_compose() { echo "compose $*" >> %s; }; COMPOSE=(fake_compose)\nstop_stack'
                                 % (self.dir / "calls"))
        self.assertEqual(result.returncode, 0, result.stderr)
        stops = [line for line in log if line.startswith(("systemctl stop", "compose"))]
        self.assertEqual(stops[0], "systemctl stop vesselstack-agent-write.service")
        self.assertIn("compose down", stops)

    def test_stop_stack_warns_when_the_service_exit_status_is_3(self):
        ident = self.r.apply()
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True)
        self.r.store.close()
        shutil.copy(str(self.r.path), str(store))
        connection = sqlite3.connect(str(store))
        with connection:
            connection.execute("UPDATE proposals SET last_off=1")
        connection.close()
        body = function("stop_unit_if_present") + function("stop_telemetry") + function("stop_stack")
        for status, warned in (("0", False), ("3", True)):
            stub = ('systemctl() { case "$1" in show) [ "$3" = --value ] && [ "$2" = --property=ExecMainStatus ] '
                    '&& echo %s ;; esac; return 0; }\nCOMPOSE=(true)\nstop_stack\necho "paused=$AGENT_PAUSED"' % status)
            result, _ = self.shell(body + stub)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual("breaker" in result.stderr, warned, result.stderr)
            self.assertEqual(ident in result.stderr, warned)
            self.assertIn("paused=0", result.stdout)

    def test_the_installer_warns_like_a_pause_and_starts_the_service_again_after_a_failure(self):
        ident = self.r.apply()
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True)
        self.r.store.close()
        shutil.copy(str(self.r.path), str(store))
        connection = sqlite3.connect(str(store))
        with connection:
            connection.execute("UPDATE proposals SET last_off=1")
        connection.close()
        for status, warned in (("0", False), ("3", True)):
            stub = 'SCRIPT_DIR=$ROOT\nsystemctl() { case "$1" in show) echo %s ;; esac; return 0; }\n' % status
            result, _ = self.shell(stub + function("agent_write_stop", INSTALL) + "agent_write_stop")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(ident in result.stderr, warned, result.stderr)
        trap = ('STAGING_DIR=$SYSTEM_ROOT/staging; PLUGIN_STAGE=; START=1\n'
                'telemetry_sample_was_active=0; telemetry_indexer_was_active=0; cleanup_env_temps() { :; }\n'
                + function("restore_telemetry_on_exit", INSTALL) + "trap restore_telemetry_on_exit EXIT\n")
        for was_active in (1, 0):
            (self.dir / "calls").unlink(missing_ok=True)
            result, log = self.shell(trap + "agent_write_was_active=%d\nfalse" % was_active)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual("systemctl start vesselstack-agent-write.service" in log, bool(was_active), log)
        recorded = INSTALL.index("agent_write_was_active=1; fi")
        self.assertLess(recorded, INSTALL.index("trap restore_telemetry_on_exit EXIT"))
        self.assertLess(recorded, INSTALL.index("ha-influx guard --stop"))

    def test_a_damaged_store_in_a_backup_does_not_block_the_restore(self):
        tree, root = self.dir / "stage", self.dir / "app"
        config = Path("%s%s" % (tree, root / "config"))
        config.mkdir(parents=True)
        (config / "vesselstack.env").write_text("AGENT_WRITE_ENABLE=true\n")
        store = Path("%s%s" % (tree, self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"))
        store.parent.mkdir(parents=True)
        store.write_bytes(b"not a database, fictional")
        result, _ = self.shell("agent_write_restore_prepare %s %s" % (tree, root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("get no permit. Check every heater.", result.stderr)
        self.assertEqual(aw_admin.rows(str(store)), [])
        self.assertEqual((config / "vesselstack.env").read_text(), "AGENT_WRITE_ENABLE=false\n")

    def test_a_refusal_because_of_a_heater_lists_it(self):
        ident = self.r.apply()
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True)
        self.r.store.close()
        shutil.copy(str(self.r.path), str(store))
        for body in ("agent_write_component_check", "agent_write_release_check %s" % self.dir,
                     "agent_write_disable"):
            stub = 'agent_admin() { if [ "$1" = remove ]; then return 20; fi; python3 -I -B "$ROOT/agent-write/aw_admin.py" "$@"; }\n'
            result, _ = self.shell(stub + body)
            self.assertNotEqual(result.returncode, 0, body)
            self.assertIn("%s switch.cabin_heater" % ident, result.stderr, body)
        store.write_bytes(b"damaged" * 100)
        result, _ = self.shell("agent_write_component_check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("forget --damaged-store", result.stderr)

    def test_every_stub_in_the_older_harnesses_names_a_real_function(self):
        defined = set(re.findall(r"^(\w+)\(\)", CTL, re.M))
        called = set(re.findall(r"\bagent_write_\w+", CTL.replace(BLOCK, ""))) & defined
        for name in ("test_restore_transaction", "test_component_update", "test_ctl_lowfixes", "test_ha_influx",
                     "test_ha_setup_cli", "test_ha_setup_shell"):
            stubs = set(re.findall(r"(agent_write_\w+)\(\) \{ :; \}", (ROOT / "tests" / (name + ".py")).read_text()))
            self.assertLessEqual(stubs, defined, name)
            self.assertLessEqual(called - {"agent_write_command"}, stubs, name)

    def test_every_change_to_home_assistant_pauses_first(self):
        self.assertIn("agent_write_pause", function("start_stack").split('"${COMPOSE[@]}" up -d')[0])
        for name in ("ha_influx_stop_and_guard", "ha_influx_restart_homeassistant"):
            self.assertIn("agent_write_pause", function(name))
        before = INSTALL.split('"${compose_up[@]}" "${selected_services[@]}"')[0]
        self.assertIn("systemctl stop vesselstack-agent-write.service", before)

    def test_release_without_the_service_is_refused_only_with_a_heater(self):
        old = self.dir / "old-release"
        old.mkdir()
        call = "agent_write_release_check %s && echo allowed" % old
        self.assertIn("allowed", self.shell(call)[0].stdout)  # no store: an owner who never used it
        store = self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"
        store.parent.mkdir(parents=True)
        shutil.copy(str(self.r.path), str(store))
        self.assertIn("allowed", self.shell(call)[0].stdout)
        self.r.apply()
        shutil.copy(str(self.r.path), str(store))
        result = self.shell(call)[0]
        self.assertNotIn("allowed", result.stdout)
        self.assertIn("agent-write disable", result.stderr)
        self.assertIn("allowed", self.shell("agent_write_release_check %s && echo allowed" % ROOT)[0].stdout)

    def test_disable_without_anything_installed_needs_no_home_assistant(self):
        (self.dir / "env").write_text("AGENT_WRITE_ENABLE=true\n")
        result, log = self.shell("agent_write_command disable", active=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "env").read_text(), "AGENT_WRITE_ENABLE=false\n")

    def enable(self, **env):
        for name in ("systemd", "app/config", "data/homeassistant"):
            (self.dir / name).mkdir(parents=True, exist_ok=True)
        (self.dir / "systemd/vesselstack-agent-write.service").write_text("Environment=AGENT_WRITE_HA_URL=http://127.0.0.1:8123\n")
        (self.dir / "env").write_text("AGENT_WRITE_ENABLE=false\n")
        groups = "id() { case $1 in -un) echo boat ;; *) echo ${FAKE_GROUPS:-boat} ;; esac; }\n"
        return self.shell(groups + "agent_write_command enable",
                          **dict({"HOME_ASSISTANT_URL": self.r.ha.url}, **env))

    def test_enable_refusals_and_the_copy_of_automations(self):
        self.assertEqual(self.enable()[0].returncode, 10)
        path = self.dir / "var/lib/vesselstack/agent-write/ha-token"
        path.parent.mkdir(parents=True)
        path.write_text(fake.ADMIN_TOKEN + "\n")
        self.assertEqual(self.enable(HOME_ASSISTANT_URL="http://192.0.2.5:8123")[0].returncode, 11)
        self.assertEqual(self.enable(HOME_ASSISTANT_URL="http://127.0.0.1:1")[0].returncode, 14)
        self.assertEqual(self.enable(FAKE_GROUPS="boat docker")[0].returncode, 13)
        chat = self.dir / "app/config/boat-chat.env"
        chat.parent.mkdir(parents=True, exist_ok=True)
        chat.write_text("HOME_ASSISTANT_TOKEN=%s\n" % fake.ADMIN_TOKEN)
        self.assertEqual(self.enable()[0].returncode, 12)
        self.assertEqual((self.dir / "env").read_text(), "AGENT_WRITE_ENABLE=false\n")
        chat.unlink()
        source = self.dir / "data/homeassistant/automations.yaml"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# mine\n")
        source.chmod(0o640)
        result, log = self.enable()
        self.assertEqual(result.returncode, 0, result.stderr)
        copy = source.parent / "automations.yaml.before-vesselstack"
        self.assertEqual((copy.read_text(), stat.S_IMODE(copy.stat().st_mode)), ("# mine\n", 0o640))
        source.write_text("# later\n")
        self.enable()
        self.assertEqual(copy.read_text(), "# mine\n")
        self.assertEqual((self.dir / "env").read_text(), "AGENT_WRITE_ENABLE=true\n")
        self.assertIn("systemctl restart vesselstack-agent-write.service", log)


@unittest.skipUnless(subprocess.run("tar --version | grep -q GNU", shell=True).returncode == 0, "needs GNU tar")
class BackupTests(CtlCase):
    def test_archive_holds_the_store_and_not_the_token(self):
        for name in ("app", "data", "systemd", "sbin", "var/lib/vesselstack/agent-write",
                     "var/lib/vesselstack-agent-write"):
            (self.dir / name).mkdir(parents=True, exist_ok=True)
        (self.dir / "var/lib/vesselstack/agent-write/ha-token").write_text(fake.ADMIN_TOKEN + "\n")
        shutil.copy(str(self.r.path), str(self.dir / "var/lib/vesselstack-agent-write/proposals.sqlite"))
        tar = section(CTL, "stream_digest=$(tar --numeric-owner", "| sha256sum)")
        archive = self.dir / "backup.tar.gz"
        body = (function("extra_backup_paths") + "mapfile -t extras < <(extra_backup_paths)\narchive=%s\n" % archive
                + tar)
        result, _ = self.shell(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tarfile.open(str(archive)) as bundle:
            names = bundle.getnames()
        self.assertTrue(any(n.endswith("var/lib/vesselstack-agent-write/proposals.sqlite") for n in names), names)
        self.assertFalse(any(n.endswith("ha-token") for n in names), names)


class AlertsAndSettingsTests(unittest.TestCase):
    def test_neither_web_form_can_set_them(self):
        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, str(ROOT / path))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            return module
        sys.path.insert(0, str(ROOT))
        wizard = load("vs_wizard_agent", "vesselstack-wizard.py")
        for values in ({"AGENT_WRITE_ENABLE": "true"}, {"AGENT_WRITE_LIMITED_LOADS": "on"}):
            with self.assertRaises(ValueError):
                wizard.validate(values)
        sys.path.insert(0, str(ROOT / "control-panel"))
        panel = load("vs_panel_agent", "control-panel/app.py")
        self.assertFalse({"AGENT_WRITE_ENABLE", "AGENT_WRITE_LIMITED_LOADS"} & set(panel.FIELD_BY_KEY))

    def test_the_unit_is_watched_only_when_turned_on(self):
        spec = importlib.util.spec_from_file_location("vs_alerts", str(ROOT / "scripts" / "vesselstack-alerts.py"))
        alerts = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = alerts
        spec.loader.exec_module(alerts)
        for settings, expected in (({}, False), ({"AGENT_WRITE_ENABLE": "false"}, False),
                                   ({"AGENT_WRITE_ENABLE": "true"}, True)):
            names = [name for name, _ in alerts.component_plan(None, settings, mock.Mock())]
            self.assertEqual("vesselstack-agent-write.service" in names, expected)

    def test_registry_and_example_are_off_by_default(self):
        sys.path.insert(0, str(ROOT))
        from common.config_registry import SETTINGS
        self.assertEqual((SETTINGS["AGENT_WRITE_ENABLE"].default, SETTINGS["AGENT_WRITE_LIMITED_LOADS"].default),
                         ("false", "off"))
        example = (ROOT / "vesselstack.example.env").read_text()
        self.assertIn('AGENT_WRITE_ENABLE="false"\nAGENT_WRITE_LIMITED_LOADS="off"\n', example)


if __name__ == "__main__":
    unittest.main()
