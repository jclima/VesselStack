#!/usr/bin/env python3
"""Local MCP client tokens: the store, the clock rule and the root helper.  All data is fictional."""
from __future__ import annotations

import errno
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent-mcp"))
import mcp_admin
import mcp_clients

START = 1800000000  # an arbitrary fictional present
DAY = mcp_clients.DAY


class Wall:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.state = os.path.join(self.dir, "state")
        os.mkdir(self.state)
        self.wall = Wall()
        self.admin = mcp_admin.Admin(self.dir, self.state, uid=-1, state_uids={os.geteuid()}, wall=self.wall)
        self.path = os.path.join(self.dir, "clients.json")

    def reader(self, owners=None):
        clock = mcp_clients.Clock(os.path.join(self.state, "clock.json"), wall=self.wall)
        return mcp_clients.Reader(self.path, {os.geteuid()} if owners is None else owners, clock)

    def text(self):
        return Path(self.path).read_text()


class StoreTests(Case):
    def test_add_verify_and_nothing_secret_in_the_file(self):
        record, token = self.admin.add("laptop")
        self.assertRegex(token, r"\Avsmcp_%s_[A-Za-z0-9_-]{43}\Z" % record["id"])
        self.assertEqual(self.reader().verify(token), {"id": record["id"], "name": "laptop"})
        self.assertNotIn(token.split("_", 2)[2], self.text())
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual(record["expires"], START + 90 * DAY)

    def test_wrong_secret_unknown_id_and_junk(self):
        record, token = self.admin.add("laptop")
        reader = self.reader()
        other = "A" if token[-1] != "A" else "B"
        for bad in (token[:-1] + other, "vsmcp_00000000_" + "a" * 43, token + "x", token.upper(), "", None, 5,
                    "vsmcp_%s_" % record["id"]):
            self.assertIsNone(reader.verify(bad))

    def test_unknown_id_compares_like_a_wrong_secret(self):
        self.admin.add("laptop")
        reader = self.reader()
        with mock.patch.object(mcp_clients.hmac, "compare_digest", wraps=mcp_clients.hmac.compare_digest) as seen:
            reader.verify("vsmcp_00000000_" + "a" * 43)
        self.assertEqual(seen.call_count, 1)

    def test_revoke_applies_to_the_next_check(self):
        record, token = self.admin.add("laptop")
        _, other = self.admin.add("tablet")
        reader = self.reader()
        self.assertTrue(reader.verify(token))
        self.admin.revoke("LAPTOP")
        self.assertIsNone(reader.verify(token))
        self.assertTrue(reader.verify(other))
        self.assertEqual([c["status"] for c in self.admin.list()], ["revoked", "active"])
        self.assertEqual(json.loads(self.text())["clients"][0]["sha256"], "")
        self.admin.add("laptop")  # the name is free again
        with self.assertRaises(mcp_admin.Stop):
            self.admin.revoke(record["id"])
        self.assertEqual(self.admin.revoke_all(), 2)
        self.assertIsNone(reader.verify(other))

    def test_names_days_and_the_ninth_client(self):
        for bad in ("", " x", "x ", "-x", "a" * 41, "a\nb", "a1b2c3d4", "vsmcp_x", None):
            with self.assertRaises(mcp_admin.Stop, msg=repr(bad)):
                self.admin.add(bad)
        with self.assertRaises(mcp_admin.Stop):
            self.admin.add("x", 3650)
        for number in range(8):
            self.admin.add("app %d" % number)
        with self.assertRaises(mcp_admin.Stop) as raised:
            self.admin.add("APP 0")
        self.assertEqual(raised.exception.code, "duplicate")
        with self.assertRaises(mcp_admin.Stop) as raised:
            self.admin.add("ninth")
        self.assertEqual(raised.exception.code, "limit")

    def test_damaged_linked_writable_or_foreign_store_accepts_nothing(self):
        _, token = self.admin.add("laptop")
        good = self.text()
        document = json.loads(good)
        document["clients"].append({"id": "x"})
        for content in (b"", b"{", b"[1]", b"\xff", json.dumps(document).encode(), b"[" * 30000,
                        good.encode() + b" " * mcp_clients.STORE_CAP):
            Path(self.path).write_bytes(content)
            self.assertIsNone(self.reader().verify(token))
            with self.assertRaises(mcp_admin.Stop) as raised:
                self.admin.add("tablet")
            self.assertEqual(raised.exception.status, 3)
            self.assertEqual(Path(self.path).read_bytes(), content)
        Path(self.path).write_text(good)
        self.assertTrue(self.reader().verify(token))
        os.chmod(self.path, 0o662)
        self.assertIsNone(self.reader().verify(token))
        os.chmod(self.path, 0o640)
        self.assertIsNone(self.reader(owners={os.geteuid() + 1}).verify(token))
        real = os.path.join(self.dir, "real.json")
        os.rename(self.path, real)
        os.symlink(real, self.path)
        self.assertIsNone(self.reader().verify(token))
        with self.assertRaises(mcp_admin.Stop):
            self.admin.add("tablet")
        os.unlink(self.path)
        os.mkfifo(self.path)
        self.assertIsNone(self.reader().verify(token))

    def test_unreadable_store_accepts_nothing(self):
        _, token = self.admin.add("laptop")
        with mock.patch.object(mcp_clients.os, "open", side_effect=PermissionError):
            self.assertIsNone(self.reader().verify(token))

    def test_revoke_all_replaces_a_damaged_or_missing_store(self):
        self.assertEqual(self.admin.revoke_all(), 0)
        Path(self.path).write_text("{")
        self.assertEqual(self.admin.revoke_all(), 0)
        self.assertEqual(self.admin.list(), [])
        self.admin.add("laptop")

    def disk_full(self, marker_too=False):
        """Nothing can be written; with `marker_too` not even an empty file can be made."""
        def full(*_, **__):
            raise OSError(errno.ENOSPC, "No space left on device")

        def opening(path, flags, *rest, **named):
            if marker_too and path == mcp_clients.BLOCK_MARKER:
                full()
            return real_open(path, flags, *rest, **named)

        real_open = os.open
        for patcher in (mock.patch.object(mcp_clients, "write_atomically", full),
                        mock.patch.object(mcp_admin.os, "open", opening)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_revoke_all_without_space_marks_every_app_to_be_removed(self):
        _, token = self.admin.add("laptop")
        self.disk_full()
        status, out, _ = self.run_cli_of("revoke-all", "--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["ok"], answer["marked"]), (0, True, True))
        self.assertTrue(mcp_clients.removal_pending(self.dir))
        self.assertIsNone(self.reader().verify(token))
        self.assertIn("marked to be removed", self.run_cli_of("revoke-all")[1])

    def test_revoke_all_without_space_or_marker_deletes_the_list_and_never_through_a_link(self):
        _, token = self.admin.add("laptop")
        self.disk_full(marker_too=True)
        status, out, _ = self.run_cli_of("revoke-all")
        self.assertEqual(status, 0)
        self.assertIn("deleting the list", out)
        self.assertFalse(os.path.lexists(self.path))
        self.assertIsNone(self.reader().verify(token))
        elsewhere = os.path.join(self.dir, "elsewhere")
        Path(elsewhere).write_text("made up")
        os.symlink(elsewhere, self.path)
        self.assertEqual(self.run_cli_of("revoke-all")[0], 0)
        self.assertFalse(os.path.lexists(self.path))
        self.assertEqual(Path(elsewhere).read_text(), "made up")

    def test_revoke_all_without_a_lock_file_still_stops_every_key(self):
        _, token = self.admin.add("laptop")
        self.admin.lock_path = os.path.join(self.dir, "missing", "lock")
        self.disk_full()
        self.assertEqual(self.run_cli_of("revoke-all")[0], 0)
        self.assertIsNone(self.reader().verify(token))

    def test_revoke_all_that_cannot_do_anything_fails_and_says_keys_work(self):
        _, token = self.admin.add("laptop")
        self.disk_full(marker_too=True)
        with mock.patch.object(mcp_admin.os, "unlink", side_effect=OSError(errno.EROFS, "read-only")):
            status, out, _ = self.run_cli_of("revoke-all", "--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["ok"], answer["code"]), (3, False, "not_removed_all"))
        self.assertIn("still work", answer["message"])
        self.assertTrue(self.reader().verify(token))

    def test_a_single_removal_without_space_says_the_key_works(self):
        _, token = self.admin.add("laptop")
        self.disk_full()
        status, out, _ = self.run_cli_of("revoke", "laptop", "--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["code"]), (3, "not_removed"))
        for words in ("still works", "Remove all"):
            self.assertIn(words, answer["message"])
        self.assertTrue(self.reader().verify(token))

    def test_a_single_removal_while_keys_are_blocked_says_no_key_works(self):
        _, token = self.admin.add("laptop")
        self.disk_full()
        for name in (mcp_clients.REMOVE_MARKER, mcp_clients.BLOCK_MARKER):
            with self.subTest(marker=name):
                marker = Path(self.dir, name)
                marker.write_text("")
                status, out, _ = self.run_cli_of("revoke", "laptop", "--json")
                answer = json.loads(out)
                self.assertEqual((status, answer["code"]), (3, "not_removed_blocked"))
                for words in ("No key works now", "cleaned up", "revoke-all"):
                    self.assertIn(words, answer["message"])
                self.assertNotIn("still works", answer["message"])
                self.assertIsNone(self.reader().verify(token))
                marker.unlink()

    def run_cli_of(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        status = mcp_admin.main(list(argv), admin=self.admin, out=out, err=err)
        return status, out.getvalue(), err.getvalue()

    def test_prune_and_last_used(self):
        record, _ = self.admin.add("laptop")
        Path(self.state, "last-used.json").write_text(json.dumps({record["id"]: START + 5, "x": "y"}))
        self.assertEqual(self.admin.list()[0]["last_used"], START + 5)
        self.admin.revoke("laptop")
        self.assertEqual(self.admin.prune(), 0)
        self.wall.now += 31 * DAY
        self.assertEqual(self.admin.prune(), 1)

    def test_parallel_adds_lose_nothing(self):
        threads = [threading.Thread(target=self.admin.add, args=("app %d" % n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.admin.list()), 8)


class ClockTests(Case):
    def test_expiry_and_a_clock_set_back(self):
        _, token = self.admin.add("laptop", 30)
        reader = self.reader()
        self.assertTrue(reader.verify(token))
        self.wall.now = START + 30 * DAY
        self.assertIsNone(reader.verify(token))
        self.wall.now = START + 10
        self.assertIsNone(reader.verify(token), "same process")
        self.assertIsNone(self.reader().verify(token), "after a restart")

    def test_saved_time_survives_a_restart(self):
        _, token = self.admin.add("laptop", 30)
        _, other = self.admin.add("tablet", 365)
        self.wall.now = START + 40 * DAY
        self.assertTrue(self.reader().verify(other))
        self.wall.now = START
        self.assertIsNone(self.reader().verify(token))

    def test_a_newer_token_moves_the_time_forward(self):
        _, token = self.admin.add("laptop", 30)
        self.wall.now = START + 31 * DAY
        self.admin.add("tablet")
        self.wall.now = START
        self.assertIsNone(self.reader().verify(token))

    def test_token_made_under_a_future_clock_is_refused_and_recoverable(self):
        self.wall.now = START + 400 * DAY
        _, token = self.admin.add("laptop", 30)
        self.wall.now = START
        self.assertIsNone(self.reader().verify(token))
        with self.assertRaises(mcp_admin.Stop) as raised:
            self.admin.add("tablet")
        self.assertEqual(raised.exception.code, "clock")
        self.admin.revoke_all()
        self.assertTrue(self.reader().verify(self.admin.add("tablet")[1]))

    def recover(self, reader):
        """After the clock is corrected: add refuses until all are removed, then the same reader works."""
        with self.assertRaises(mcp_admin.Stop) as raised:
            self.admin.add("third")
        self.assertEqual(raised.exception.code, "clock")
        self.admin.revoke_all()
        token = self.admin.add("third")[1]
        self.assertTrue(reader.verify(token))
        self.assertTrue(self.reader().verify(token))

    def test_a_clock_seen_far_ahead_can_be_recovered_from(self):
        _, token = self.admin.add("laptop", 30)
        reader = self.reader()
        self.wall.now = START + 400 * DAY
        self.assertIsNone(reader.verify(token))
        self.wall.now = START
        self.assertEqual(self.admin.list()[0]["status"], "expired")
        self.recover(reader)

    def test_an_older_token_checked_beside_a_future_one_can_be_recovered_from(self):
        _, old = self.admin.add("laptop", 30)
        self.wall.now = START + 400 * DAY
        self.admin.add("tablet", 30)
        self.wall.now = START
        reader = self.reader()
        self.assertIsNone(reader.verify(old))
        self.recover(reader)

    def test_unset_clock_refuses_add(self):
        self.wall.now = 1000
        with self.assertRaises(mcp_admin.Stop):
            self.admin.add("laptop")

    def test_an_unwritable_clock_file_does_not_stop_verification(self):
        _, token = self.admin.add("laptop", 30)
        reader = mcp_clients.Reader(self.path, {os.geteuid()},
                                    mcp_clients.Clock("/nonexistent/clock.json", wall=self.wall))
        self.assertTrue(reader.verify(token))


class CliTests(Case):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        status = mcp_admin.main(list(argv), admin=self.admin, out=out, err=err)
        return status, out.getvalue(), err.getvalue()

    def test_token_printed_once_by_add_only(self):
        status, out, err = self.run_cli("add", "laptop", "--days", "365", "--json")
        answer = json.loads(out)
        token = answer["token"]
        self.assertEqual((status, err, out.count(token)), (0, "", 1))
        self.assertEqual(set(answer["client"]),
                         {"id", "name", "created", "expires", "revoked", "status", "last_used"})
        for argv in (["list"], ["list", "--json"], ["revoke", "laptop"], ["prune"], ["revoke-all", "--json"]):
            status, out, err = self.run_cli(*argv)
            self.assertEqual(status, 0)
            self.assertNotIn(token.split("_", 2)[2], out + err)
        status, out, _ = self.run_cli("add", "tablet")
        self.assertIn("vsmcp_", out)

    def test_no_message_repeats_an_argument(self):
        pasted = "vsmcp_00000000_" + "s" * 43
        for argv in (["revoke", pasted], ["add", pasted], ["revoke", pasted, "--json"], [pasted],
                     ["add", "x", "--days", pasted], ["list", pasted], ["--" + pasted]):
            status, out, err = self.run_cli(*argv)
            self.assertIn(status, (1, 2))
            self.assertNotIn("s" * 20, out + err)

    def test_exit_codes(self):
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.run_cli("revoke", "nobody")[0], 1)
        Path(self.path).write_text("{")
        status, out, _ = self.run_cli("list", "--json")
        self.assertEqual((status, json.loads(out)["code"]), (3, "damaged"))
        with mock.patch.object(mcp_admin.os, "geteuid", return_value=1000):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(mcp_admin.main(["list"], out=out, err=err), 4)


class PlantedFileTests(unittest.TestCase):
    """Root reads files in folders that a service account can write."""

    def test_a_second_name_a_fifo_and_a_link_are_refused_without_waiting(self):
        with tempfile.TemporaryDirectory() as folder:
            real = os.path.join(folder, "real")
            with open(real, "w") as handle:
                handle.write("made up")
            os.chmod(real, 0o600)
            self.assertEqual(b"made up", mcp_clients.read_safely(real, {os.geteuid()}, 100))
            os.link(real, os.path.join(folder, "second"))
            os.mkfifo(os.path.join(folder, "fifo"))
            os.symlink(real, os.path.join(folder, "link"))
            for name in ("real", "second", "fifo", "link"):
                with self.subTest(name=name), self.assertRaises(mcp_clients.StoreError):
                    mcp_clients.read_safely(os.path.join(folder, name), {os.geteuid()}, 100)

    def test_a_file_replaced_while_it_is_being_read_is_still_read(self):
        """Every writer replaces by rename, so the opened file can have no name left by the time it is checked."""
        with tempfile.TemporaryDirectory() as folder:
            real = os.path.join(folder, "real")
            with open(real, "w") as handle:
                handle.write("made up")
            os.chmod(real, 0o600)
            opened = os.open

            def open_then_replace(path, flags, *more):
                handle = opened(path, flags, *more)
                os.unlink(real)
                return handle

            with mock.patch.object(mcp_clients.os, "open", open_then_replace):
                self.assertEqual(b"made up", mcp_clients.read_safely(real, {os.geteuid()}, 100))


if __name__ == "__main__":
    unittest.main()
