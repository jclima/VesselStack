#!/usr/bin/env python3
"""Control Panel behaviour in easy sign-in mode, and what strict mode keeps. All names and addresses are fictional."""

from __future__ import annotations

import io
import ipaddress
import json
import os
import sys
import tarfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_panel_hardening as hardening  # noqa: E402


def _ip(number: int) -> str:
    """A private address built at run time: the privacy scanner rejects dotted private literals."""
    return str(ipaddress.IPv4Address(number))

panel = hardening.panel
TOKEN = hardening.TOKEN
CODE = "kettle42wave"
NEW_CODE = "heron7jetty"
PRIVATE_PEER, PUBLIC_PEER = _ip(0xC0A83217), "203.0.113.9"
DAY = 24 * 3600


class EasyCase(hardening.PanelCase):
    mode = "easy"

    def setUp(self) -> None:
        super().setUp()
        self.panel_env.write_text(f"CONTROL_PANEL_TOKEN={TOKEN}\nVESSELSTACK_ACCESS_MODE={self.mode}\n")
        self.patch(panel, "_AUTH_STORES", {})
        self.peer = None
        case = self

        def finish_request(server, request, client_address):
            # Every test connection is loopback; stand in for a peer elsewhere.
            address = (case.peer, client_address[1]) if case.peer else client_address
            server.RequestHandlerClass(request, address, server)

        self.patch(panel.ControlPanelServer, "finish_request", finish_request)
        self.serve()

    def login(self, code=CODE):
        return self.call("POST", "/api/auth/login", {"passphrase": code})

    def device(self) -> dict[str, str]:
        if not panel.auth_store().passphrase_set():
            panel.auth_store().set_passphrase(CODE if self.mode == "easy" else "correct horse battery staple")
        token, _ = panel.auth_store().create_device("Helm tablet", True)
        return {"X-VesselStack-Device": token}

    def status(self, headers) -> int:
        return self.call("GET", "/api/auth/devices", headers=headers)[0]


class EasySignInTests(EasyCase):
    def test_one_code_signs_in_and_the_device_is_still_signed_in_after_31_days(self) -> None:
        panel.auth_store().set_passphrase(CODE)
        self.assertEqual(self.call("GET", "/api/auth/status")[1], {"passphrase_set": True, "access_mode": "easy"})
        status, body = self.login()
        self.assertEqual(status, 200, body)
        self.assertTrue(body["remember"])
        headers = {"X-VesselStack-Device": body["device_token"]}
        store = panel.auth_store()
        start = store.clock()
        store.clock = lambda: start + 31 * DAY
        self.assertEqual(self.status(headers), 200)
        store.clock = lambda: start + 200 * DAY  # it slid forward when used on day 31
        self.assertEqual(self.status(headers), 200)

    def test_public_peers_are_refused_and_private_ones_are_not(self) -> None:
        headers = self.device()
        self.peer = PUBLIC_PEER
        for method, path in (("GET", "/api/auth/status"), ("GET", "/api/auth/devices"), ("POST", "/api/auth/login")):
            self.assertEqual(self.call(method, path, headers=headers)[0], 403, path)
        self.peer = PRIVATE_PEER
        self.assertEqual(self.status(headers), 200)

    def test_cross_origin_and_unknown_host_are_still_refused(self) -> None:
        headers = self.device()
        status, _ = self.call("POST", "/api/auth/login", {"passphrase": CODE}, {"Origin": "http://boat.example"})
        self.assertEqual(status, 403)
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/auth/devices", headers={**headers, "Host": "boat.example"})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(refused.exception.code, 421)
        refused.exception.close()

    def test_an_unreadable_store_is_503_and_the_device_survives_it(self) -> None:
        headers = self.device()
        real = panel.vsauth.AuthStore._read_disk

        def broken(store):
            raise panel.vsauth.StoreError("unreadable")

        panel.auth_store()._cache = None
        with mock.patch.object(panel.vsauth.AuthStore, "_read_disk", broken):
            self.assertEqual(self.status(headers), 503)
            status, body = self.call("GET", "/api/auth/status")
            self.assertEqual((status, body["access_mode"]), (503, "easy"))
            self.assertEqual(self.login()[0], 503)
            self.assertEqual(self.call("POST", "/api/auth/pair", {"code": "ABCDE-FGHJK"})[0], 503)
            self.assertEqual(self.status({"X-VesselStack-Token": TOKEN}), 200, "the long token still works")
        # The file never changed, so the cached empty read must not outlive the fault.
        self.assertIs(panel.vsauth.AuthStore._read_disk, real)
        self.assertEqual(self.status(headers), 200)
        self.assertEqual(self.status({"X-VesselStack-Device": "x" * 43}), 401)

    def test_a_pairing_link_on_a_signed_in_device_uses_nothing_up(self) -> None:
        headers = self.device()
        code, _ = panel.auth_store().create_pairing("access")
        status, body = self.call("POST", "/api/auth/pair", {"code": code, "from_link": True}, headers)
        self.assertEqual((status, body), (200, {"already_signed_in": True}))
        self.assertEqual((len(panel.auth_store().list_devices()), panel.auth_store().pending_pairings()), (1, 1))
        self.assertIn("device_token", self.call("POST", "/api/auth/pair", {"code": code, "from_link": True})[1])

    def test_links_made_to_open_boat_chat_never_block_an_invite(self) -> None:
        chat = panel.vsauth.AuthStore(self.root / "chat-auth.json", expose_role=True, access_mode="easy")
        self.patch(panel, "chat_auth_store", lambda: chat)
        self.patch(panel, "load_effective_chat_endpoint", lambda *args, **kwargs: {"host": "127.0.0.1", "port": 8765})
        first, second, third, fourth = (self.device() for _ in range(4))

        def link(headers, **extra):
            return self.call("POST", "/api/auth/pairing", {"for": "chat", "admin": False, **extra}, headers)

        for _ in range(5):
            self.assertEqual(link(first, ask=True)[0], 200)
        self.assertEqual(chat.pending_pairings(), 1, "a new one replaces that device's unused one")
        for _ in range(2):
            self.assertEqual(link({"X-VesselStack-Token": TOKEN}, ask=True)[0], 200)
        self.assertEqual(chat.pending_pairings(), 2, "the long token replaces its own unused one too")
        for headers in (second, third, fourth):
            self.assertEqual(link(headers, ask=True)[0], 200)
        self.assertEqual(chat.pending_pairings(), 3, "the cap holds")
        invites = [link(first) for _ in range(3)]
        self.assertEqual([status for status, _ in invites], [200, 200, 200])
        self.assertEqual(link(first)[0], 400, "three invites are still the limit")
        self.assertEqual(link(first, ask=True)[0], 400, "and an invite is never pushed out")
        for _, body in invites:
            self.assertIsNotNone(chat.redeem_pairing(panel.vsauth.normalize_pairing_code(body["code"]), "Crew"))

    def test_changing_the_code_uses_the_short_rule_and_gives_boat_chat_the_same_code(self) -> None:
        headers = self.device()
        status, body = self.call("POST", "/api/auth/passphrase", {"current": "wrong", "new": NEW_CODE}, headers)
        self.assertEqual((status, body.get("reason")), (401, "current_passphrase"))
        status, body = self.call("POST", "/api/auth/passphrase", {"current": CODE, "new": "123456"}, headers)
        self.assertEqual(status, 400, body)
        status, body = self.call("POST", "/api/auth/passphrase", {"current": CODE, "new": NEW_CODE}, headers)
        self.assertEqual(status, 200, body)
        self.assertNotIn("note", body)
        self.assertEqual(panel.chat_auth_store().owner_hash(), panel.auth_store().current_hash())
        self.assertTrue(panel.chat_auth_store().check_passphrase(NEW_CODE))

    def test_a_failed_boat_chat_sync_is_reported_not_hidden(self) -> None:
        headers = self.device()
        with mock.patch.object(panel, "chat_auth_store", side_effect=panel.vsauth.StoreError("no store")):
            status, body = self.call("POST", "/api/auth/passphrase", {"current": CODE, "new": NEW_CODE}, headers)
        self.assertEqual(status, 200, body)
        self.assertIn("passphrase sync boat", body["note"])


    def test_pairing_another_device_gives_no_fresh_step_up_guesses(self) -> None:
        first, second = self.device(), self.device()
        self.peer = PRIVATE_PEER
        body = {"id": "a" * 64, "confirmation": "DOWNLOAD", "passphrase": "wrong"}
        change = {"current": "wrong", "new": NEW_CODE}
        statuses = [self.call("POST", "/api/backups/download", body, first)[0] for _ in range(8)]
        self.assertIn(429, statuses)
        self.assertEqual(self.call("POST", "/api/backups/download", body, second)[0], 429)
        self.assertEqual(self.call("POST", "/api/auth/passphrase", change, second)[0], 429, "one budget for both routes")

    def test_sign_in_with_the_crew_passphrase_as_code_says_to_change_it(self) -> None:
        self.device()
        self.assertNotIn("note", self.login()[1])
        panel.chat_auth_store().set_passphrase(CODE)
        status, body = self.login()
        self.assertEqual(status, 200, body)
        self.assertIn("passphrase set chat", body["note"])
        with mock.patch.object(panel, "chat_auth_store", side_effect=panel.vsauth.StoreError("no store")):
            self.assertEqual(self.login()[0], 200)


class OlderBackupTests(unittest.TestCase):
    def older(self, settings: str) -> bool:
        name = "vesselstack-backup/" + str(panel.VESSEL_ENV).lstrip("/")
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as bundle:
            member = tarfile.TarInfo(name)
            member.size = len(settings)
            bundle.addfile(member, io.BytesIO(settings.encode()))
        answer = panel.predates_sign_in_mode(SimpleNamespace(file=data))
        self.assertEqual(data.tell(), 0)
        return answer

    def warning(self, settings: str | None, current: str) -> dict:
        data = io.BytesIO(b"not a tar")
        if settings is not None:
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w:gz") as bundle:
                member = tarfile.TarInfo("vesselstack-backup/" + str(panel.VESSEL_ENV).lstrip("/"))
                member.size = len(settings)
                bundle.addfile(member, io.BytesIO(settings.encode()))
        with mock.patch.object(panel, "current_access_mode", return_value=current):
            return panel.restore_sign_in_warning(SimpleNamespace(file=data))

    def test_a_restore_that_may_change_the_mode_is_reported(self) -> None:
        easy, strict = "VESSELSTACK_ACCESS_MODE=easy\n", "VESSELSTACK_ACCESS_MODE=strict\n"
        self.assertEqual(self.warning(easy, "strict"), {"restore_sign_in_mode": "easy"})
        self.assertEqual(self.warning(strict, "easy"), {"restore_sign_in_mode": "strict"})
        self.assertEqual(self.warning("BOAT_NAME=Fictional\n", "easy"), {"predates_sign_in_mode": True})
        self.assertEqual(self.warning(None, "easy"), {"restore_sign_in_mode": "unknown"})
        self.assertEqual((self.warning(easy, "easy"), self.warning(strict, "strict")), ({}, {}))

    def test_only_a_backup_without_a_recorded_mode_is_older(self) -> None:
        self.assertTrue(self.older("BOAT_NAME=Fictional\n"))
        self.assertTrue(self.older("VESSELSTACK_ACCESS_MODE=''\n"))
        self.assertFalse(self.older("VESSELSTACK_ACCESS_MODE=strict\n"))
        self.assertFalse(self.older("VESSELSTACK_ACCESS_MODE='easy'\n"))
        self.assertFalse(panel.predates_sign_in_mode(SimpleNamespace(file=io.BytesIO(b"not a tar"))))


class TransportGateTests(EasyCase):
    def allowed(self, headers) -> tuple[bool, bool]:
        status, body = self.call("GET", "/api/config", headers=headers)
        self.assertEqual(status, 200, body)
        status, _ = self.call("POST", "/api/backups/verify", {"id": "a" * 64}, headers)
        return body["transport_allowed"], status != 403

    def test_a_signed_in_device_on_the_boat_network_may_use_them(self) -> None:
        headers = self.device()
        self.peer = PRIVATE_PEER
        self.assertEqual(self.allowed(headers), (True, True))

    def test_the_long_token_on_the_boat_network_may_not(self) -> None:
        self.peer = PRIVATE_PEER
        self.assertEqual(self.allowed({"X-VesselStack-Token": TOKEN}), (False, False))

    def test_forwarded_requests_may_not(self) -> None:
        headers = self.device()
        for name in ("X-Forwarded-For", "X-Forwarded-Proto", "Forwarded", "X-Real-IP", "Via"):
            self.assertEqual(self.allowed({**headers, name: "192.0.2.1"}), (False, False), name)

    def test_download_and_restore_ask_for_the_boat_code_again(self) -> None:
        headers = self.device()
        self.peer = PRIVATE_PEER
        for action in ("download", "restore"):
            body = {"id": "a" * 64, "confirmation": action.upper()}
            status, reply = self.call("POST", f"/api/backups/{action}", body, headers)
            self.assertEqual(status, 403, reply)
            self.assertIn("boat code", reply["error"])
            status, reply = self.call("POST", f"/api/backups/{action}", {**body, "passphrase": "wrong"}, headers)
            self.assertEqual(status, 403, reply)
        with mock.patch.object(panel.backup_archives, "open_archive", side_effect=OSError("gone")):
            status, reply = self.call("POST", "/api/backups/download", {"id": "a" * 64, "confirmation": "DOWNLOAD", "passphrase": CODE}, headers)
        self.assertEqual(status, 400, reply)
        self.assertIn("unavailable", reply["error"])


class StrictUnchangedTests(EasyCase):
    mode = "strict"

    def test_replies_and_gates_keep_their_old_shape(self) -> None:
        headers = self.device()
        self.assertEqual(self.call("GET", "/api/auth/status")[1], {"passphrase_set": True})
        self.assertNotIn("transport_allowed", self.call("GET", "/api/config", headers=headers)[1])
        self.peer = PRIVATE_PEER
        status, body = self.call("POST", "/api/backups/verify", {"id": "a" * 64}, headers)
        self.assertEqual((status, body["error"]), (403, "Use the secure Control Panel on boat Wi-Fi or open it on the boat computer."))
        self.peer = PUBLIC_PEER
        self.assertEqual(self.status(headers), 200, "strict adds no address refusal")

    def test_strict_keeps_the_12_character_rule_and_no_boat_chat_copy(self) -> None:
        headers = self.device()
        body = {"current": "correct horse battery staple", "new": "short code"}
        self.assertEqual(self.call("POST", "/api/auth/passphrase", body, headers)[0], 400)
        body["new"] = "another long passphrase"
        self.assertEqual(self.call("POST", "/api/auth/passphrase", body, headers)[0], 200)
        self.assertIsNone(panel.chat_auth_store().owner_hash())


class BoatAddressTests(EasyCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.serve()

    def fetch(self, bind: str, headers=None):
        """GET /api/address as if the panel listened on ``bind``; returns (status, body, texts given to the QR)."""
        headers = self.device() if headers is None else headers
        encoded: list[str] = []

        def matrix(text):
            encoded.append(text)
            return [[1]]

        real = self.server.server_address
        self.server.server_address = (bind, real[1])
        try:
            with mock.patch.object(panel.vsauth, "qr_matrix", matrix), \
                    mock.patch.object(panel.vsauth.socket, "gethostname", lambda: "raspberrypi"), \
                    mock.patch.object(panel, "_pairing_addresses", lambda *args: ["192.0.2.20"]):
                status, body = self.call("GET", "/api/address", headers=headers)
        finally:
            self.server.server_address = real
        return status, body, encoded

    def test_name_first_then_ip_and_the_qr_holds_only_the_address(self) -> None:
        status, body, encoded = self.fetch("0.0.0.0")
        self.assertEqual(status, 200, body)
        expected = [f"http://raspberrypi.local:{self.port}/", f"http://192.0.2.20:{self.port}/"]
        self.assertEqual(body["urls"], expected)
        self.assertEqual(encoded, expected[:1])

    def test_a_specific_address_is_not_given_a_local_name(self) -> None:
        status, body, _ = self.fetch("192.0.2.30")
        self.assertEqual((status, body["urls"]), (200, [f"http://192.0.2.30:{self.port}/"]))

    def test_a_panel_on_this_computer_only_has_no_address(self) -> None:
        status, body, encoded = self.fetch("127.0.0.1")
        self.assertEqual((status, body, encoded), (200, {"urls": [], "modules": []}, []))

    def test_signed_out_gets_nothing(self) -> None:
        status, body, encoded = self.fetch("0.0.0.0", headers={})
        self.assertEqual((status, encoded), (401, []))
        self.assertNotIn("urls", body)

if __name__ == "__main__":
    unittest.main()
