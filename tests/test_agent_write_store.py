#!/usr/bin/env python3
"""Write-service proposal store: transitions, expiry, limits and guard state.  All data is fictional."""
import os
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-write"))
import aw_canonical
import aw_store

NOW = 1_800_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def payload(target="switch.cabin_heater", kind="heater", name="Cabin heater below 40"):
    value = {"name": name, "sensor_entity": "sensor.cabin_temperature", "target_entity": target,
             "on_below": 40, "off_above": 45, "unit": "°F", "for_minutes": 5, "target_kind": kind,
             "when_sensor_unavailable": "turn_off"}
    if kind == "heater":
        value["max_on_minutes"] = 120
    return value


CARD = {"fixed": {"lines": ["Fictional"]}, "live": {"reading": "39"}}


class CanonicalTests(unittest.TestCase):
    def test_hash_is_stable(self):
        self.assertEqual(aw_canonical.canonical({"b": 1, "a": "°F"}), '{"a":"°F","b":1}'.encode("utf-8"))
        self.assertEqual(aw_canonical.sha({"a": 1, "b": 2}), aw_canonical.sha({"b": 2, "a": 1}))
        self.assertRegex(aw_canonical.sha({}), r"^[0-9a-f]{64}$")

    def test_nan_and_infinity_rejected(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                aw_canonical.canonical({"x": value})


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "proposals.sqlite"
        self.clock = Clock()
        self.stores = []
        self.addCleanup(lambda: [s.close() for s in self.stores])
        self.store = self.open()

    def open(self):
        store = aw_store.Store(self.path, clock=self.clock)
        self.stores.append(store)
        return store

    def add(self, store=None, **kwargs):
        return (store or self.store).add_pending(payload(**kwargs), CARD, {"s": 1}, {"label": "chat"},
                                                 submitter_uid=1001)

    def to(self, ident, *states):
        current = self.store.get(ident)["status"]
        for state in states:
            self.assertTrue(self.store.transition(ident, current, state), (current, state))
            current = state


class StoreTests(StoreCase):
    def test_new_row(self):
        row = self.add()
        self.assertRegex(row["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(row["automation_id"], "vesselstack_agent_" + row["id"][:12])
        self.assertEqual(row["status"], "pending")
        self.assertEqual((row["created_at"], row["expires_at"]), (NOW, NOW + 900))
        self.assertEqual(row["payload_sha256"], aw_canonical.sha(payload()))
        self.assertEqual(row["card_sha256"], aw_canonical.sha(CARD["fixed"]))
        self.assertEqual(row["revision"], 1)
        self.assertEqual(self.store.get(row["id"]), row)
        self.assertIsNone(self.store.get("0" * 32))

    def test_pragmas(self):
        self.assertEqual(self.store.pragma("journal_mode"), "delete")
        self.assertEqual(self.store.pragma("synchronous"), 3)  # EXTRA
        self.assertEqual(self.store.pragma("foreign_keys"), 1)

    def test_files_are_0600_even_with_open_umask(self):
        old = os.umask(0)
        try:
            path = self.dir / "other.sqlite"
            store = aw_store.Store(path, clock=self.clock)
            self.stores.append(store)
            self.add(store)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual([p.name for p in self.dir.glob("other.sqlite*")], [path.name])  # no log stays behind
        finally:
            os.umask(old)

    def test_every_allowed_edge_and_no_other(self):
        states = ("pending", "approved", "applied", "cleaning", "undoing", "undone", "failed",
                  "rejected", "expired")
        allowed = {("pending", "approved"), ("pending", "rejected"), ("pending", "expired"),
                   ("approved", "applied"), ("approved", "cleaning"), ("applied", "undoing"),
                   ("undoing", "undone"), ("undoing", "applied"), ("cleaning", "failed")}
        ident = self.add()["id"]
        for source in states:
            for target in states:
                if (source, target) not in allowed:
                    with self.assertRaises(ValueError, msg=(source, target)):
                        self.store.transition(ident, source, target)
        self.assertEqual(self.store.get(ident)["status"], "pending")

    def test_transition_is_guarded_by_the_current_status(self):
        ident = self.add()["id"]
        self.assertFalse(self.store.transition(ident, "approved", "applied"))
        self.assertFalse(self.store.transition("0" * 32, "pending", "approved"))
        self.assertEqual(self.store.get(ident)["status"], "pending")

    def test_full_path_records_times(self):
        ident = self.add()["id"]
        self.to(ident, "approved")
        self.clock.now += 5
        self.assertTrue(self.store.transition(ident, "approved", "applied", applied_config_sha256="a" * 64,
                                              automation_entity_id="automation.x", op="approve", peer_uid=0))
        self.to(ident, "undoing")
        self.clock.now += 5
        self.to(ident, "applied")
        self.assertEqual(self.store.get(ident)["applied_at"], NOW + 5)
        self.to(ident, "undoing", "undone")
        row = self.store.get(ident)
        self.assertEqual((row["applied_at"], row["undone_at"]), (NOW + 5, NOW + 10))
        self.assertEqual(row["applied_config_sha256"], "a" * 64)
        self.assertIn(("approve", 0, "applied", ident),
                      [(e["op"], e["peer_uid"], e["outcome"], e["proposal_id"]) for e in self.store.events()])

    def test_transition_cannot_rewrite_the_payload_or_guard(self):
        ident = self.add()["id"]
        for name in ("payload_json", "payload_sha256", "expires_at", "target_entity", "card_sha256",
                     "latched_at", "on_seconds", "status; --"):
            with self.assertRaises(ValueError, msg=name):
                self.store.transition(ident, "pending", "approved", **{name: "x"})
        with self.assertRaises(ValueError):
            self.store.transition(ident, "pending", "approved", result="Free text from somewhere!")

    def test_expired_refused(self):
        ident = self.add()["id"]
        self.clock.now = NOW + 900
        self.assertFalse(self.store.transition(ident, "pending", "approved"))
        self.assertFalse(self.store.transition(ident, "pending", "rejected"))
        self.assertEqual(self.store.get(ident)["status"], "expired")

    def test_approve_just_before_expiry(self):
        ident = self.add()["id"]
        self.clock.now = NOW + 899
        self.assertTrue(self.store.transition(ident, "pending", "approved"))

    def test_expired_row_frees_its_target(self):
        first = self.add()["id"]
        self.clock.now = NOW + 901
        second = self.add(name="Another name")
        self.assertNotEqual(second["id"], first)
        self.assertEqual(self.store.get(first)["status"], "expired")

    def test_two_approvals_one_wins(self):
        for attempt in range(20):
            row = self.add(target="switch.t%d" % attempt)
            stores = [self.open(), self.open()]
            barrier, results = threading.Barrier(2), []

            def approve(store):
                barrier.wait()
                results.append(store.transition(row["id"], "pending", "approved",
                                                expect={"revision": 1, "card_sha256": row["card_sha256"]}))

            threads = [threading.Thread(target=approve, args=(s,)) for s in stores]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(results), [False, True])
            self.to(row["id"], "cleaning", "failed")
            for store in stores:
                store.close()

    def test_rerender_bumps_revision_and_blocks_the_old_card(self):
        row = self.add()
        card = {"fixed": {"lines": ["Changed"]}, "live": {}}
        self.assertTrue(self.store.rerender(row["id"], 1, card, {"s": 2}))
        self.assertFalse(self.store.rerender(row["id"], 1, card, {"s": 2}))
        new = self.store.get(row["id"])
        self.assertEqual((new["revision"], new["status"], new["expires_at"]), (2, "pending", row["expires_at"]))
        self.assertEqual(new["card_sha256"], aw_canonical.sha(card["fixed"]))
        self.assertEqual(new["payload_sha256"], row["payload_sha256"])
        self.assertFalse(self.store.transition(row["id"], "pending", "approved",
                                               expect={"card_sha256": row["card_sha256"]}))

    def test_second_proposal_on_one_target_refused(self):
        first = self.add()["id"]
        for state in (None, "approved", "applied", "undoing"):
            if state:
                self.to(first, state)
            with self.assertRaises(aw_store.Refused) as caught:
                self.add(name="Something else")
            self.assertEqual(caught.exception.code, "target_busy")
        self.to(first, "undone")
        self.assertEqual(self.add(name="Something else")["status"], "pending")

    def test_cleaning_keeps_the_target(self):
        first = self.add()["id"]
        self.to(first, "approved", "cleaning")
        with self.assertRaises(aw_store.Refused):
            self.add(name="Something else")

    def test_identical_pending_returns_the_existing_row(self):
        first = self.add()
        self.clock.now += 10
        again = self.add()
        self.assertEqual((again["id"], again["expires_at"]), (first["id"], first["expires_at"]))
        self.assertEqual(len(self.store.list()), 1)

    def test_at_most_five_pending(self):
        for number in range(5):
            self.add(target="switch.t%d" % number)
        with self.assertRaises(aw_store.Refused) as caught:
            self.add(target="switch.t5")
        self.assertEqual(caught.exception.code, "too_many")

    def test_twenty_submissions_per_rolling_hour(self):
        for number in range(20):
            row = self.add(target="switch.t%d" % number)
            self.store.transition(row["id"], "pending", "rejected")
        with self.assertRaises(aw_store.Refused) as caught:
            self.add(target="switch.t20")
        self.assertEqual(caught.exception.code, "too_many")
        self.clock.now += 3601
        self.add(target="switch.t20")

    def test_list_newest_first_with_status(self):
        ids = []
        for number in range(3):
            self.clock.now += 1
            ids.append(self.add(target="switch.t%d" % number)["id"])
        self.store.transition(ids[0], "pending", "rejected")
        self.assertEqual([r["id"] for r in self.store.list()], ids[::-1])
        self.assertEqual([r["id"] for r in self.store.list("rejected")], [ids[0]])
        self.assertEqual(len(self.store.list(limit=2)), 2)

    def test_unfinished_and_guarded_rows(self):
        rows = [self.add(target="switch.t%d" % n, kind="heater" if n < 3 else "other")["id"] for n in range(5)]
        self.to(rows[0], "approved")
        self.to(rows[1], "approved", "applied")
        self.to(rows[2], "approved", "cleaning")
        self.to(rows[3], "approved", "applied", "undoing")  # not a heater
        self.to(rows[4], "approved")
        self.assertEqual({r["id"] for r in self.store.unfinished()}, {rows[0], rows[2], rows[3], rows[4]})
        self.assertEqual({r["id"] for r in self.store.guarded_heaters()}, set(rows[:3]))


class GuardStateTests(StoreCase):
    def heater(self):
        ident = self.add()["id"]
        self.to(ident, "approved", "applied")
        return ident

    def test_reopening_keeps_latch_and_run_time(self):
        ident = self.heater()
        self.assertTrue(self.store.guard_update(ident, run_open=True, on_seconds=7200.5, last_wall=NOW,
                                                last_off=False, off_fails=3, off_failed=True,
                                                guard_note="run_limit"))
        self.assertTrue(self.store.latch(ident))
        self.store.close()
        row = self.open().get(ident)
        self.assertEqual((row["run_open"], row["on_seconds"], row["last_wall"], row["last_off"]),
                         (True, 7200.5, NOW, False))
        self.assertEqual((row["off_fails"], row["off_failed"], row["latched_at"], row["guard_note"]),
                         (3, True, NOW, "run_limit"))

    def test_only_reset_clears_a_latch(self):
        ident = self.heater()
        self.store.latch(ident)
        self.clock.now += 50
        self.store.latch(ident)
        self.assertEqual(self.store.get(ident)["latched_at"], NOW)
        with self.assertRaises(ValueError):
            self.store.guard_update(ident, latched_at=None)
        self.store.guard_update(ident, run_open=False, on_seconds=0)
        self.assertEqual(self.store.get(ident)["latched_at"], NOW)
        self.assertTrue(self.store.reset_limit(ident, peer_uid=0))
        row = self.store.get(ident)
        self.assertEqual((row["latched_at"], row["run_open"], row["on_seconds"]), (None, False, 0))
        self.assertFalse(self.store.reset_limit(ident, peer_uid=0))

    def test_guard_writes_are_checked(self):
        ident = self.heater()
        for bad in ({"status": "undone"}, {"payload_json": "{}"}, {"on_seconds": -1},
                    {"on_seconds": float("nan")}, {"last_wall": float("inf")}):
            with self.assertRaises(ValueError, msg=bad):
                self.store.guard_update(ident, **bad)

    def test_unguarded_rows_take_no_guard_writes(self):
        ident = self.add()["id"]
        self.assertFalse(self.store.guard_update(ident, run_open=True))
        self.assertFalse(self.store.latch(ident))


class FailClosedTests(StoreCase):
    def assert_refuses(self, path):
        with self.assertRaises(aw_store.StoreError) as caught:
            aw_store.Store(path, clock=self.clock)
        self.assertIn("proposal store", str(caught.exception))

    def written(self):
        self.add()
        self.store.close()

    def test_looser_mode_is_tightened(self):
        self.written()
        self.path.chmod(0o644)
        self.open()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_garbage_file(self):
        self.written()
        self.path.write_bytes(b"not a database at all" * 100)
        self.assert_refuses(self.path)
        self.assertEqual(self.path.read_bytes(), b"not a database at all" * 100)

    def test_truncated_to_nothing_is_not_a_new_store(self):
        self.written()
        self.path.write_bytes(b"")
        self.assert_refuses(self.path)
        self.assertEqual(self.path.read_bytes(), b"")

    def test_truncated_file(self):
        for number in range(4):
            self.add(target="switch.t%d" % number)
        self.store.close()
        self.path.write_bytes(self.path.read_bytes()[:6000])
        self.assert_refuses(self.path)

    def test_another_database(self):
        path = self.dir / "foreign.sqlite"
        connection = sqlite3.connect(str(path))
        connection.execute("CREATE TABLE x(y)")
        connection.commit()
        connection.close()
        self.assert_refuses(path)

    def test_unreadable_file(self):
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        self.written()
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        self.assert_refuses(self.path)

    def test_missing_file_with_leftover_log(self):
        self.written()
        self.path.unlink()
        Path(str(self.path) + "-wal").write_bytes(b"x")
        self.assert_refuses(self.path)

    def test_altered_payload_is_refused_on_read(self):
        ident = self.add()["id"]
        connection = sqlite3.connect(str(self.path))
        connection.execute("UPDATE proposals SET payload_json=?", ('{"target_entity":"switch.other"}',))
        connection.commit()
        connection.close()
        with self.assertRaises(aw_store.StoreError):
            self.store.get(ident)

    def test_damage_after_open_is_a_store_error(self):
        connection = sqlite3.connect(str(self.path))
        connection.execute("DROP TABLE proposals")
        connection.commit()
        connection.close()
        with self.assertRaises(aw_store.StoreError):
            self.add()


if __name__ == "__main__":
    unittest.main()
