#!/usr/bin/env python3
"""Write service: the Home Assistant client, submit, approve, verify and reconcile.  All data is fictional."""
import json
import logging
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import agent_write_rig as rig
import aw_ha
import aw_service
from agent_write_rig import Case

fake = rig.fake


class ClientTests(Case):
    def test_non_loopback_and_redirect_refused(self):
        for url in ("http://192.0.2.5:8123", "http://homeassistant.local:8123", "https://127.0.0.1:8123",
                    "http://user@127.0.0.1:8123", "http://127.0.0.1:8123/path", "http://127.0.0.1.example:80",
                    "file:///etc/passwd", ""):
            with self.subTest(url=url), self.assertRaises(ValueError):
                aw_ha.HA(url, fake.ADMIN_TOKEN)
        for url in ("http://127.0.0.1:8123", "http://[::1]:8123", "http://localhost:8123/"):
            aw_ha.HA(url, fake.ADMIN_TOKEN)
        r = self.rig()
        r.ha.redirect_next = "http://192.0.2.5/api/"
        with self.assertRaises(aw_ha.HAError) as caught:
            r.client.version()
        self.assertEqual(caught.exception.code, "ha_unreachable")
        self.assertEqual(len(r.ha.calls), 1)

    def test_proxy_settings_are_ignored(self):
        r = self.rig()
        import os
        old = os.environ.get("http_proxy")
        os.environ["http_proxy"] = "http://192.0.2.9:3128"
        self.addCleanup(lambda: os.environ.pop("http_proxy") if old is None else
                        os.environ.update(http_proxy=old))
        self.assertEqual(r.client.version(), "2026.6.4")

    def test_oversize_answer_refused(self):
        client = aw_ha.HA("http://127.0.0.1:1", fake.ADMIN_TOKEN,
                          transport=lambda *a: (200, b"x" * (aw_ha.MAX_BYTES + 1)))
        with self.assertRaises(aw_ha.HAError):
            client.get_states()

    def test_a_trickling_answer_ends_at_the_deadline(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        stop = threading.Event()

        def serve():
            connection, _ = server.accept()
            connection.recv(1000)
            try:
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
                while not stop.wait(0.05):
                    connection.sendall(b"x")
            except OSError:
                pass
            connection.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(server.close)
        self.addCleanup(stop.set)
        client = aw_ha.HA("http://127.0.0.1:%d" % server.getsockname()[1], fake.ADMIN_TOKEN, timeout=0.4)
        import time
        started = time.monotonic()
        with self.assertRaises(aw_ha.HAError):
            client.get_states()
        self.assertLess(time.monotonic() - started, 2)

    def test_body_id_must_equal_url_id(self):
        r = self.rig()
        with self.assertRaises(ValueError):
            r.client.post_config("vesselstack_agent_" + "a" * 12, {"id": "vesselstack_agent_" + "b" * 12})
        self.assertEqual(r.calls("POST"), [])

    def test_bad_token_text_never_reaches_an_error(self):
        secret = "fictional\nsecret"
        with self.assertRaises(ValueError) as caught:
            aw_ha.HA("http://127.0.0.1:8123", secret)
        self.assertNotIn("secret", str(caught.exception))

    def test_one_401_stops_polling(self):
        r = self.rig()
        r.ha.revoke_token(fake.ADMIN_TOKEN)
        for _ in range(3):
            with self.assertRaises(aw_ha.HAError) as caught:
                r.client.get_states()
            self.assertEqual(caught.exception.code, "token_rejected")
        self.assertEqual(len(r.ha.calls), 1)
        self.assertEqual(r.service.health()["token"], "rejected")


class SubmitTests(Case):
    def test_submit_returns_card_and_hashes(self):
        r = self.rig()
        row = r.submit()
        self.assertEqual(set(row), {"id", "status", "expires_at", "card", "payload_sha256", "card_sha256"})
        self.assertEqual(row["status"], "pending")
        self.assertEqual(r.calls("POST", rig.CONFIG), [])

    def test_template_refusal_and_store_refusal_share_one_error(self):
        r = self.rig()
        self.refused("refused_target", r.submit, rig.heater_payload(name="CPAP warmer"))
        r.submit()
        self.refused("target_busy", r.submit, rig.heater_payload(name="Something else"))

    def test_ha_down_and_missing_entity(self):
        r = self.rig()
        self.refused("precondition", r.submit, rig.heater_payload(sensor_entity="sensor.none"))
        r.ha.stop()
        self.refused("ha_unreachable", r.submit)
        self.assertEqual(r.store.list(), [])

    def test_card_lists_other_automations_on_the_switch(self):
        r = self.rig()
        r.client.post_config("vesselstack_agent_" + "c" * 12, {
            "id": "vesselstack_agent_" + "c" * 12, "alias": "Fictional night rule", "triggers": [],
            "actions": [{"action": "switch.turn_on", "target": {"entity_id": rig.HEATER}}]})
        r.client.post_config("vesselstack_agent_" + "d" * 12, {
            "id": "vesselstack_agent_" + "d" * 12, "alias": "Different switch", "triggers": [],
            "actions": [{"action": "switch.turn_on", "target": {"entity_id": rig.HEATER + "_two"}}]})
        lines = "\n".join(r.submit()["card"]["fixed"]["lines"])
        self.assertIn("Fictional night rule", lines)
        self.assertNotIn("Different switch", lines)


class ApproveTests(Case):
    def test_approve_writes_verifies_and_records(self):
        r = self.rig()
        ident = r.apply()
        row = r.row(ident)
        self.assertEqual(row["status"], "applied")
        self.assertEqual(row["applied_config_sha256"],
                         aw_service.aw_canonical.sha(r.client.get_config(row["automation_id"])))
        self.assertTrue(row["automation_entity_id"].startswith("automation."))
        posted = r.calls("POST", rig.CONFIG)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["body"]["id"], row["automation_id"])
        self.assertEqual(r.calls("POST", "/api/services/"), [])  # nothing is switched or triggered

    def test_changed_hashes_refused(self):
        r = self.rig()
        row = r.submit()
        for change in ({"payload_sha256": "0" * 64}, {"card_sha256": "0" * 64}, {"card_sha256": "é"},
                       {"payload_sha256": None}):
            self.refused("hash_mismatch", r.approve, row, **change)
        self.assertEqual(r.row(row["id"])["status"], "pending")
        self.assertEqual(r.calls("POST", rig.CONFIG), [])

    def test_a_proposal_stored_with_the_earlier_card_wording_still_approves(self):
        r = self.rig()
        earlier = ("If VesselStack's service stops, the heater turns off within about 4 minutes, if Home Assistant "
                   "is running, and stays off. Do not rely on it for frost protection.")
        build = aw_service.aw_card.build

        def old_build(*args, **kwargs):
            card = build(*args, **kwargs)
            lines = card["fixed"]["lines"]
            at = [n for n, line in enumerate(lines) if line.startswith("If VesselStack's service stops")]
            lines[at[0]] = earlier
            return card

        with mock.patch.object(aw_service.aw_card, "build", old_build):
            row = r.submit()
        self.assertIn(earlier, row["card"]["fixed"]["lines"])
        ident = r.approve(row)["id"]
        self.assertEqual(r.row(ident)["status"], "applied")
        self.assertEqual(r.row(ident)["card_sha256"], row["card_sha256"])

    def test_body_cannot_supply_config(self):
        r = self.rig()
        row = r.submit()
        with self.assertRaises(TypeError):
            r.service.approve(row["id"], row["payload_sha256"], row["card_sha256"], True, config={})
        ident = r.approve(row)["id"]
        sent = r.calls("POST", rig.CONFIG)[0]["body"]
        self.assertEqual(sent, aw_service.aw_template.automation(r.row(ident)["payload"],
                                                                 r.row(ident)["automation_id"]))

    def test_approve_needs_attestation(self):
        r = self.rig()
        row = r.submit()
        for value in (False, None, 1, "true"):
            self.refused("not_attested", r.approve, row, attested=value)

    def test_a_heater_that_is_not_on_the_list_is_refused_but_another_rule_is_not(self):
        r = self.rig()
        row = r.submit()
        r.heaters.remove(rig.HEATER)
        self.refused("heater_not_allowed", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "pending")
        self.assertEqual(r.row(r.apply(rig.other_payload()))["status"], "applied")

    def test_non_admin_token_refused(self):
        r = self.rig()
        row = r.submit()
        r.ha.tokens[fake.ADMIN_TOKEN] = "user"
        self.refused("token_rejected", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def test_ha_down_leaves_pending(self):
        r = self.rig()
        row = r.submit()
        r.ha.stop()
        self.refused("ha_unreachable", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "pending")

    def test_old_version(self):
        r = self.rig()
        row = r.submit()
        for version in ("2024.9.3", "nonsense"):
            r.ha.version = version
            self.refused("ha_too_old", r.approve, row)

    def test_existing_id_refused(self):
        r = self.rig()
        row = r.submit()
        aid = r.row(row["id"])["automation_id"]
        r.client.post_config(aid, {"id": aid, "alias": "Someone's", "triggers": [], "actions": []})
        self.refused("precondition", r.approve, row)
        self.assertEqual(r.client.get_config(aid)["alias"], "Someone's")

    def test_stale_from_template_not_rest(self):
        r = self.rig()
        r.clocks.advance(3600)
        r.ha.set_state(rig.SENSOR, "50")  # re-reported: REST keeps the old stamp
        row = r.submit()
        self.assertEqual(r.row(r.approve(row)["id"])["status"], "applied")
        r2 = self.rig()
        r2.clocks.advance(1801)
        row = r2.submit()
        self.assertIn("reported", self.refused("precondition", r2.approve, row))

    def test_unavailable_target_refused(self):
        r = self.rig()
        row = r.submit()
        r.ha.set_state(rig.HEATER, "unavailable")
        self.refused("changed", r.approve, row)
        self.refused("precondition", r.approve, r.store.get(row["id"]))

    def test_changed_snapshot_rerenders_and_stays_pending(self):
        r = self.rig()
        row = r.submit()
        r.ha.set_state(rig.SENSOR, "30")
        self.refused("changed", r.approve, row)
        new = r.row(row["id"])
        self.assertEqual((new["status"], new["revision"]), ("pending", 2))
        self.refused("hash_mismatch", r.approve, row)
        self.assertEqual(r.row(r.approve(new)["id"])["status"], "applied")

    def test_expired_and_unknown(self):
        r = self.rig()
        row = r.submit()
        r.clocks.advance(901)
        self.refused("expired", r.approve, row)
        self.refused("not_found", r.approve, dict(row, id="f" * 32))

    def test_delayed_reload_is_waited_for(self):
        r = self.rig()
        r.ha.reload_delay = 20
        self.assertEqual(r.row(r.apply())["status"], "applied")

    def test_loaded_but_off_fails(self):
        r = self.rig()
        original = r.ha._write_config

        def write_off(url_id, body):
            answer = original(url_id, body)
            r.ha.set_automation_state(url_id, "off")
            return answer

        r.ha._write_config = write_off
        row = r.submit()
        self.refused("not_loaded", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "failed")
        self.assertEqual(r.ha.configs, {})

    def test_missing_include_goes_to_cleaning_then_failed(self):
        r = self.rig()
        r.ha.include_automations = False
        row = r.submit()
        r.on()  # someone switched the heater on by hand: the row may not be closed while it is on
        r.ha.set_state(rig.HEATER, "off")
        r.ha.fail_next(path=rig.CONFIG, method="DELETE", count=1)
        message = self.refused("not_loaded", r.approve, row)
        self.assertIn("configuration.yaml includes automations.yaml", message)
        self.assertEqual(r.row(row["id"])["status"], "cleaning")
        r.service.reconcile()
        self.assertEqual((r.row(row["id"])["status"], r.row(row["id"])["result"]), ("failed", "not_loaded"))
        self.assertEqual(r.ha.configs, {})

    def test_failed_only_after_404_and_off(self):
        r = self.rig()
        r.ha.include_automations = False
        row = r.submit()
        r.ha.fail_next(path=rig.CONFIG, method="DELETE", count=2)
        self.refused("not_loaded", r.approve, row)
        r.service.reconcile()
        self.assertEqual(r.row(row["id"])["status"], "cleaning")
        r.on()
        r.service.reconcile()
        self.assertEqual(r.row(row["id"])["status"], "cleaning")
        self.assertEqual(len(r.ha.configs), 1)  # not deleted while the heater is on
        r.ha.set_state(rig.HEATER, "off")
        r.service.reconcile()
        self.assertEqual(r.row(row["id"])["status"], "failed")

    def test_rejected_write_and_unknown_outcome_go_to_cleaning(self):
        r = self.rig()
        row = r.submit()
        r.ha.fail_next(path=rig.CONFIG, method="POST", status=400)
        self.refused("precondition", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "failed")
        row = r.submit()
        r.ha.drop_after_write = True
        self.refused("ha_unreachable", r.approve, row)
        self.assertEqual(r.row(row["id"])["status"], "cleaning")
        self.assertEqual(r.ha.configs, {})
        r.settle()
        self.assertEqual(r.row(row["id"])["status"], "failed")

    def test_interrupted_apply_reconciled(self):
        r = self.rig()
        done = r.submit()
        lost = r.submit(rig.other_payload())
        for row in (done, lost):
            r.store.transition(row["id"], "pending", "approved")
        stored = r.row(done["id"])
        r.client.post_config(stored["automation_id"],
                             aw_service.aw_template.automation(stored["payload"], stored["automation_id"]))
        r.boot()
        r.service.reconcile()
        self.assertEqual(r.row(done["id"])["status"], "applied")
        self.assertEqual(r.row(lost["id"])["status"], "approved")  # Home Assistant may still be loading
        r.clocks.advance(31)
        r.service.reconcile()
        r.settle()
        self.assertEqual(r.row(lost["id"])["status"], "failed")

    def test_two_approvals_one_wins(self):
        r = self.rig()
        row = r.submit()
        r.approve(row)
        self.refused("changed", r.approve, row)
        self.assertEqual(len(r.calls("POST", rig.CONFIG)), 1)

    def test_reject(self):
        r = self.rig()
        row = r.submit()
        self.assertEqual(r.service.reject(row["id"], peer_uid=0)["status"], "rejected")
        self.refused("changed", r.service.reject, row["id"])
        self.refused("changed", r.approve, row)

    def test_broken_store_is_a_fixed_message(self):
        r = self.rig()
        row = r.submit()
        r.store.close()
        for function in (lambda: r.approve(row), r.service.list, lambda: r.service.get(row["id"]), r.submit):
            message = self.refused("precondition", function)
            self.assertNotIn(str(r.path), message)

    def test_no_response_or_log_contains_token(self):
        r = self.rig()
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(handler.format(record))
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        ident = r.apply()
        seen = [r.service.get(ident), r.service.list(), r.service.health()]
        r.ha.revoke_token(fake.ADMIN_TOKEN)
        seen.append(self.refused("token_rejected", r.submit, rig.other_payload()))
        seen.append(r.service.health())
        if r.guard:
            r.guard.tick()
        text = json.dumps(seen) + "".join(records) + repr(r.client) + str(r.store.events())
        self.assertNotIn(fake.ADMIN_TOKEN, text)


if __name__ == "__main__":
    unittest.main()
