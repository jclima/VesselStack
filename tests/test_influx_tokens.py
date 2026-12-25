"""Read-only InfluxDB token (E4), MQTT bind (E5) and related installer checks, runnable on macOS."""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text()


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nodered = _load("vs_configure_nodered_tokens", ROOT / "scripts" / "configure-nodered.py")
sys.path.insert(0, str(ROOT))
from common import config_registry as registry  # noqa: E402


class FakeInflux:
    """Just enough of the InfluxDB v2 HTTP API: buckets and authorizations."""

    class StepFailed(Exception):
        pass

    def __init__(self, buckets=("signalk", "signalk_1m", "homeassistant", "ais"), down=False, hide_tokens=False):
        self.hide_tokens = hide_tokens  # InfluxDB 2.9: listings carry no token values
        self.powers: dict[str, set] = {"ADMIN": {"read", "write", "list"}}  # token -> what it can do
        self.probe_status: dict[tuple[str, str], int] = {}  # (method, url fragment) -> forced HTTP status
        self.buckets = {name: f"b{i}" for i, name in enumerate(buckets)}
        self.auths: list[dict] = []
        self.down = down
        self.counter = 0
        self.calls: list[tuple[str, str]] = []

    def influx_base(self, env):
        return "http://127.0.0.1:8086"

    def http_json(self, method, url, token, body=None, timeout=15):
        self.calls.append((method, url))
        if self.down:
            raise OSError("connection refused")
        for (m, fragment), code in self.probe_status.items():
            if token != "ADMIN" and m == method and fragment in url:
                with urllib.error.HTTPError(url, code, "forced", {}, None) as error:
                    raise error
        if token != "ADMIN":
            return self.probe(method, url, token)
        if method == "GET" and "/api/v2/buckets?" in url:
            name = re.search(r"name=([^&]+)", url).group(1)
            bid = self.buckets.get(name)
            return {"buckets": [{"name": name, "id": bid, "orgID": "org1"}] if bid else []}
        if method == "GET" and "/api/v2/authorizations?" in url:
            return {"authorizations": [dict(a, token="") if self.hide_tokens else dict(a) for a in self.auths]}
        if method == "DELETE":
            aid = url.rsplit("/", 1)[1]
            self.auths = [a for a in self.auths if a["id"] != aid]
            return {}
        if method == "POST" and url.endswith("/api/v2/authorizations"):
            self.counter += 1
            auth = {"id": f"a{self.counter}", "token": f"tok{self.counter}", "status": "active",
                    "description": body["description"], "permissions": body["permissions"]}
            self.auths.append(auth)
            self.powers[auth["token"]] = {"read"}
            return dict(auth)
        raise AssertionError((method, url))

    def probe(self, method, url, token):
        """A call made with a stack token (not the admin one): what InfluxDB 2.9.1 answers to each probe."""
        def deny(code):
            with urllib.error.HTTPError(url, code, "denied", {}, None) as error:
                raise error
        powers = self.powers.get(token)
        if powers is None:
            deny(401)
        if method == "GET" and "/api/v2/buckets/" in url:
            return {"id": url.rsplit("/", 1)[1]} if "read" in powers else deny(403)
        if method == "POST" and "/api/v2/write?" in url:
            return {} if "write" in powers else deny(403)
        if method == "GET" and "/api/v2/authorizations?" in url:  # 200 with only what the token may see
            return {"authorizations": [dict(a, token="") for a in self.auths] if "list" in powers else []}
        raise AssertionError((method, url))


BUCKETS = ["signalk", "signalk_1m", "homeassistant", "ais"]


class MintTests(unittest.TestCase):
    def mint(self, fake, current="", buckets=BUCKETS):
        return nodered.mint_read_token(fake, "http://127.0.0.1:8086", "ADMIN", "boat", buckets, current)

    def test_creates_a_read_only_token_for_every_bucket(self):
        fake = FakeInflux()
        token, created = self.mint(fake)
        self.assertEqual((token, created), ("tok1", True))
        perms = fake.auths[0]["permissions"]
        self.assertTrue(all(p["action"] == "read" for p in perms))
        self.assertEqual(sorted(p["resource"]["type"] for p in perms), ["buckets"] * 4 + ["dbrp", "orgs"])
        self.assertEqual(fake.auths[0]["description"], nodered.STACK_READ_DESCRIPTION)

    def test_reuses_the_stored_token(self):
        fake = FakeInflux()
        token, _ = self.mint(fake)
        before = len(fake.calls)
        self.assertEqual(self.mint(fake, current=token), (token, False))
        self.assertTrue(fake.calls[before:])
        self.assertFalse(any(m in ("POST", "DELETE") for m, _ in fake.calls[before:]))

    def test_remints_after_deletion_or_with_the_admin_fallback(self):
        fake = FakeInflux()
        token, _ = self.mint(fake)
        fake.auths.clear()
        self.assertEqual(self.mint(fake, current=token), ("tok2", True))
        # The stored value is the admin fallback: a real read token replaces it, old reader tokens go.
        self.assertEqual(self.mint(fake, current="ADMIN"), ("tok3", True))
        self.assertEqual([a["token"] for a in fake.auths], ["tok3"])

    def test_remints_when_a_bucket_appears(self):
        fake = FakeInflux(buckets=("signalk", "signalk_1m"))
        token, _ = self.mint(fake)
        fake.buckets["ais"] = "b9"
        new, created = self.mint(fake, current=token)
        self.assertTrue(created)
        self.assertEqual(len(fake.auths), 1)

    def hidden(self):
        fake = FakeInflux(hide_tokens=True)
        token, _ = self.mint(fake)
        return fake, token

    @staticmethod
    def changes(fake, start=0):
        return [(m, u) for m, u in fake.calls[start:] if m in ("POST", "DELETE")]

    def test_hidden_token_values_valid_reader_is_reused(self):
        fake, token = self.hidden()
        before = len(fake.calls)
        self.assertEqual(self.mint(fake, current=token), (token, False))
        self.assertEqual(self.changes(fake, before), [(m, u) for m, u in fake.calls[before:] if "/write?" in u])
        self.assertFalse([c for c in self.changes(fake, before) if "/write?" not in c[1]])  # no DELETE, no new authorization
        self.assertEqual([a["id"] for a in fake.auths], ["a1"])

    def test_hidden_token_values_writer_is_replaced(self):
        fake, token = self.hidden()
        fake.powers[token].add("write")
        new, created = self.mint(fake, current=token)
        self.assertTrue(created)
        self.assertEqual([a["id"] for a in fake.auths], ["a2"])

    def test_hidden_token_values_admin_that_can_list_is_replaced(self):
        fake, token = self.hidden()
        fake.powers[token].add("list")
        self.assertEqual(self.mint(fake, current=token), ("tok2", True))
        self.assertEqual([a["id"] for a in fake.auths], ["a2"])

    def test_hidden_token_values_unlisting_status_counts_as_reader(self):
        fake, token = self.hidden()
        for code in (401, 403, 404):
            fake.probe_status = {("GET", "/api/v2/authorizations?"): code}
            self.assertEqual(self.mint(fake, current=token), (token, False), code)

    def test_hidden_token_values_unknown_or_unreadable_token_is_replaced(self):
        fake, token = self.hidden()
        self.assertEqual(self.mint(fake, current="not-a-token"), ("tok2", True))
        fake.powers["tok2"].clear()  # authenticated but cannot read the bucket
        self.assertEqual(self.mint(fake, current="tok2"), ("tok3", True))

    def test_hidden_token_values_probe_server_error_deletes_nothing(self):
        for method, fragment in (("GET", "/api/v2/buckets/"), ("POST", "/write?"), ("GET", "/api/v2/authorizations?")):
            for code in (500, 503, 429):
                fake, token = self.hidden()
                fake.probe_status = {(method, fragment): code}
                before = len(fake.calls)
                with self.assertRaises(nodered.Failure):
                    self.mint(fake, current=token)
                self.assertEqual([a["id"] for a in fake.auths], ["a1"], (method, fragment, code))
                self.assertFalse([c for c in fake.calls[before:] if c[0] == "DELETE"])

    def test_probe_network_error_is_not_a_replacement(self):
        fake, token = self.hidden()
        with mock.patch.object(fake, "probe", side_effect=OSError("reset")):
            with self.assertRaises(OSError):
                self.mint(fake, current=token)
        self.assertEqual([a["id"] for a in fake.auths], ["a1"])

    def test_hidden_token_values_two_authorizations_are_replaced(self):
        fake, token = self.hidden()
        fake.auths.append(dict(fake.auths[0], id="dup", token="dup-tok"))
        before = len(fake.calls)
        self.assertEqual(self.mint(fake, current=token), ("tok2", True))
        self.assertEqual([a["id"] for a in fake.auths], ["a2"])
        self.assertFalse([c for c in fake.calls[before:] if "/write?" in c[1]])  # decided without probing

    def test_hidden_token_values_changed_permissions_are_replaced_without_probing(self):
        fake, token = self.hidden()
        fake.buckets["extra"] = "b9"
        new, created = nodered.mint_read_token(fake, "http://127.0.0.1:8086", "ADMIN", "boat", BUCKETS + ["extra"], token)
        self.assertTrue(created)

    def test_listing_that_shows_a_different_token_is_replaced(self):
        fake = FakeInflux()
        token, _ = self.mint(fake)
        self.assertEqual(self.mint(fake, current="someone-else"), ("tok2", True))

    def test_node_red_tokens_are_left_alone(self):
        fake = FakeInflux()
        fake.auths.append({"id": "nr", "token": "nrtok", "description": nodered.READ_DESCRIPTION, "permissions": []})
        self.mint(fake)
        self.assertIn("nr", [a["id"] for a in fake.auths])

    def run_cmd(self, fake, env_text):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "vesselstack.env"
            env.write_text(env_text)
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(nodered, "_datapath", return_value=fake), redirect_stdout(out), redirect_stderr(err):
                rc = nodered.main(["read-token", "--root", tmp, "--env-file", str(env)])
        return rc, out.getvalue(), err.getvalue()

    def test_command_prints_only_the_token(self):
        env = "INFLUXDB_TOKEN=ADMIN\nINFLUXDB_ORG=boat\nINFLUXDB_RAW_BUCKET=signalk\nINFLUXDB_HISTORY_BUCKET=signalk_1m\n"
        fake = FakeInflux()
        self.assertEqual(self.run_cmd(fake, env), (nodered.EXIT_CHANGED, "tok1\n", ""))
        self.assertEqual(self.run_cmd(fake, env + "INFLUXDB_READ_TOKEN=tok1\n"), (0, "tok1\n", ""))

    def test_command_failure_prints_no_token(self):
        env = "INFLUXDB_TOKEN=ADMIN\nINFLUXDB_ORG=boat\nINFLUXDB_RAW_BUCKET=signalk\n"
        rc, out, err = self.run_cmd(FakeInflux(down=True), env)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("read-only InfluxDB token", err)


class InstallerTextTests(unittest.TestCase):
    def test_failure_never_writes_the_admin_token_and_leaves_a_doctor_marker(self):
        body = INSTALL.split("configure_influx_read_token() {", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("token=$INFLUXDB_TOKEN", body)
        self.assertNotIn("token=$INFLUXDB_TOKEN", INSTALL)
        self.assertNotIn("INFLUXDB_READ_TOKEN=$INFLUXDB_TOKEN", INSTALL)
        self.assertIn('> "$INFLUX_READ_TOKEN_FALLBACK_MARKER"', body)
        self.assertIn('rm -f -- "$INFLUX_READ_TOKEN_FALLBACK_MARKER"', body)
        self.assertIn('INFLUX_READ_TOKEN_FALLBACK_MARKER="$VESSELSTACK_ROOT/config/.influx-read-token-fallback"', INSTALL)
        self.assertIn('set_env_key "$VESSELSTACK_ROOT/config/vesselstack.env" INFLUXDB_READ_TOKEN', body)
        self.assertIn('set_env_key "$VESSELSTACK_ROOT/config/boat-chat.env" INFLUXDB_TOKEN', body)

    def run_configure(self, *, rc, minted, stored, admin="ADMINTOKEN", boat="ignored"):
        """Runs the real configure_influx_read_token with a fake read-token helper; returns (output, files)."""
        func = INSTALL.split("configure_influx_read_token() {", 1)[1].split("\n}\n", 1)[0]
        setenv = INSTALL.split("set_env_key() {", 1)[1].split("\n}\n", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            bindir = root / "bin"
            bindir.mkdir()
            (bindir / "python3").write_text(f'#!/bin/sh\n[ -z "{minted}" ] || printf "%s\\n" "{minted}"\nexit {rc}\n')
            (bindir / "python3").chmod(0o755)
            sed = shutil.which("gsed") or (shutil.which("sed") if sys.platform.startswith("linux") else None)
            if sed:
                (bindir / "sed").write_text(f'#!/bin/sh\nexec "{sed}" "$@"\n')
                (bindir / "sed").chmod(0o755)
            main, chat = root / "config/vesselstack.env", root / "config/boat-chat.env"
            main.write_text(f"INFLUXDB_TOKEN={admin}\nINFLUXDB_READ_TOKEN={stored}\n")
            chat.write_text(f"INFLUXDB_TOKEN={stored}\nBOAT_NAME=x\n")
            before = (main.read_bytes(), chat.read_bytes())
            script = ("env_line() { printf '%s=%s\\n' \"$1\" \"$2\"; }\n"
                      "set_env_key() {" + setenv + "\n}\n"
                      "INFLUX_READ_TOKEN_FALLBACK_MARKER=\"$VESSELSTACK_ROOT/config/.influx-read-token-fallback\"\n"
                      "configure_influx_read_token() {" + func + "\n}\nconfigure_influx_read_token\n")
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                               env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "VESSELSTACK_ROOT": tmp,
                                    "SCRIPT_DIR": tmp, "INFLUXDB_TOKEN": admin, "INFLUXDB_READ_TOKEN": stored})
            marker = root / "config/.influx-read-token-fallback"
            return r, before, (main.read_bytes(), chat.read_bytes()), (marker.read_text() if marker.exists() else None), (main.read_text(), chat.read_text())

    def test_failure_with_a_stored_read_token_keeps_it_and_rewrites_nothing(self):
        r, before, after, marker, _ = self.run_configure(rc=1, minted="", stored="READTOKEN")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(before, after)
        self.assertNotIn("ADMINTOKEN", after[0].decode().split("INFLUXDB_READ_TOKEN")[1] + after[1].decode())
        self.assertIn("could not be verified", r.stderr)
        self.assertIn("kept", marker)
        self.assertNotIn("READTOKEN", r.stderr + r.stdout + marker)

    def test_failure_with_no_stored_token_leaves_it_empty_and_never_uses_the_admin_token(self):
        r, before, after, marker, text = self.run_configure(rc=1, minted="", stored="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(before, after)
        self.assertNotIn("ADMINTOKEN", text[0].split("INFLUXDB_READ_TOKEN", 1)[1] + text[1])
        self.assertIn("admin token is not used", r.stderr)
        self.assertIn("cannot read InfluxDB", marker)

    def test_failure_with_the_admin_token_stored_from_an_earlier_fallback_changes_nothing(self):
        r, before, after, marker, _ = self.run_configure(rc=1, minted="", stored="ADMINTOKEN")
        self.assertEqual(before, after)
        self.assertIn("earlier run", marker)
        self.assertNotIn("ADMINTOKEN", r.stderr + r.stdout + marker)

    @unittest.skipUnless(shutil.which("gsed") or sys.platform.startswith("linux"), "needs GNU sed")
    def test_success_replaces_a_stored_admin_token_and_clears_the_marker(self):
        r, before, after, marker, text = self.run_configure(rc=10, minted="NEWREAD", stored="ADMINTOKEN")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(marker)
        self.assertIn("INFLUXDB_READ_TOKEN=NEWREAD", text[0])
        self.assertIn("INFLUXDB_TOKEN=NEWREAD", text[1])
        self.assertNotIn("ADMINTOKEN", text[0].split("INFLUXDB_READ_TOKEN", 1)[1] + text[1])

    def test_a_first_install_does_not_copy_the_admin_token_into_the_read_token(self):
        self.assertIn("INFLUXDB_READ_TOKEN=\n", INSTALL)
        self.assertNotIn("|| INFLUXDB_READ_TOKEN=$INFLUXDB_TOKEN", INSTALL)

    def test_grafana_is_recreated_after_minting(self):
        bootstrap = INSTALL.index('bootstrap-influx.sh" "$VESSELSTACK_ROOT/config/vesselstack.env" || influx_failed=1\n')
        # The guard together with the call: minting only after a successful bootstrap (not the function definition).
        mint = INSTALL.index('if [ "$influx_failed" -eq 0 ] && ! component_disabled influxdb; then\n'
                             '        configure_influx_read_token\n')
        recreate = INSTALL.index('"${compose_up[@]}" grafana')
        self.assertLess(bootstrap, mint)
        self.assertLess(mint, recreate)
        self.assertLess(recreate, INSTALL.index("systemctl restart vesselstack-chat.service", recreate))

    def test_boat_chat_gets_the_read_token(self):
        self.assertIn('env_line INFLUXDB_TOKEN "$INFLUXDB_READ_TOKEN"', INSTALL)
        self.assertIn("\nINFLUXDB_READ_TOKEN\n", INSTALL)
        self.assertIn("|INFLUXDB_READ_TOKEN|", INSTALL.split("config_key_is_secret()")[1].split("}")[0])

    def test_restore_skips_the_recovery_files(self):
        guard = INSTALL.index('if [ -n "${VESSELSTACK_RESTORE_ID:-}" ]; then\n    echo "Restore in progress')
        block_end = INSTALL.index("\nfi\n", guard)
        for needle in ('scripts/lib/restore-boot" "$RECOVERY_DIR/restore-boot"', "boot-vesselstack-restore.service.in",
                       'mv -f -- "$recovery_conf_tmp" "$RECOVERY_CONF"'):
            self.assertTrue(guard < INSTALL.index(needle) < block_end, needle)
        self.assertIn('[ -n "${VESSELSTACK_RESTORE_ID:-}" ] || systemctl enable boot-vesselstack-restore.service', INSTALL)

    def test_disabled_components_do_not_claim_ports(self):
        for line in ('component_disabled influxdb || register_port InfluxDB', 'component_disabled grafana || register_port Grafana',
                     'component_disabled mosquitto || register_port MQTT', 'component_disabled prometheus || register_port Prometheus',
                     'component_disabled homepage || register_port Homepage'):
            self.assertIn(line, INSTALL)

    def test_docker_engine_warning_is_not_a_refusal(self):
        block = INSTALL.split("DOCKER_SERVER_VERSION=$(docker version", 1)[1].split("\nfi\n", 1)[0]
        self.assertIn("-lt 28", block)
        self.assertIn("WARN:", block)
        self.assertNotIn("exit", block)

    @unittest.skipUnless(shutil.which("gsed") or sys.platform.startswith("linux"), "needs GNU sed")
    def test_scrub_signin_hash_removes_export_lines(self):
        func = INSTALL.split("scrub_signin_hash() {", 1)[1].split("\n}\n", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            gsed = shutil.which("gsed") or shutil.which("sed")
            (bindir / "sed").write_text(f'#!/bin/sh\nexec "{gsed}" "$@"\n')
            (bindir / "sed").chmod(0o755)
            (Path(tmp) / "config").mkdir()
            cfg, env = Path(tmp) / "install.env", Path(tmp) / "config" / "vesselstack.env"
            cfg.write_text("A=1\nexport CONTROL_PANEL_PASSPHRASE_HASH='x'\n")
            env.write_text("CONTROL_PANEL_PASSPHRASE_HASH=y\nB=2\n")
            script = "scrub_signin_hash() {" + func + "\n}\nscrub_signin_hash CONTROL_PANEL_PASSPHRASE_HASH\n"
            subprocess.run(["bash", "-c", script], check=True,
                           env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "CONFIG_FILE": str(cfg), "VESSELSTACK_ROOT": tmp})
            self.assertEqual(cfg.read_text(), "A=1\n")
            self.assertEqual(env.read_text(), "B=2\n")


class ConsumerTests(unittest.TestCase):
    def test_grafana_datasource_and_compose_use_the_read_token(self):
        ds = (ROOT / "templates/grafana/provisioning/datasources/vesselstack.yml").read_text()
        self.assertIn("token: $INFLUXDB_READ_TOKEN", ds)
        self.assertNotIn("$INFLUXDB_TOKEN", ds)
        grafana = (ROOT / "templates/compose.yml").read_text().split("\n  grafana:", 1)[1].split("\n  prometheus:", 1)[0]
        self.assertIn("INFLUXDB_READ_TOKEN: ${INFLUXDB_READ_TOKEN}", grafana)
        self.assertNotIn("${INFLUXDB_TOKEN}", grafana)

    def test_alerts_prefer_the_read_token(self):
        src = (ROOT / "scripts/vesselstack-alerts.py").read_text()
        self.assertIn('token = self.s.get("INFLUXDB_READ_TOKEN") or self.s.get("INFLUXDB_TOKEN", "")', src)
        secret_keys = ast.literal_eval(src.split("SECRET_KEYS = ", 1)[1].split("\n", 1)[0])
        self.assertIn("INFLUXDB_READ_TOKEN", secret_keys)

    def test_registry_and_example_agree_on_the_new_keys(self):
        example = (ROOT / "vesselstack.example.env").read_text()
        for key, default in (("MQTT_BIND_ADDRESS", ""), ("INFLUXDB_READ_TOKEN", ""), ("INFLUXDB_READY_TIMEOUT", "120"),
                             ("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED", ""), ("VESSELSTACK_DISK_WARN_PERCENT", "80"),
                             ("BOAT_CHAT_SHARE_IDENTITY", "false")):
            with self.subTest(key=key):
                self.assertEqual(registry.DEFAULTS[key], default)
                self.assertRegex(example, rf'(?m)^(# )?{key}="{re.escape(default)}"$')
        self.assertEqual(registry.validate_value("MQTT_BIND_ADDRESS", ""), "")
        with self.assertRaises(ValueError):
            registry.validate_value("MQTT_BIND_ADDRESS", "lan")

    @unittest.skipUnless(shutil.which("docker"), "needs the docker CLI")
    def test_compose_binds_mqtt_to_its_own_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "test.env"
            text = (ROOT / "vesselstack.example.env").read_text()
            text = text.replace('MQTT_BIND_ADDRESS=""', 'MQTT_BIND_ADDRESS="192.0.2.10"')
            env.write_text(text + 'VESSELSTACK_DATA=/tmp/vs-data\n')
            result = subprocess.run(["docker", "compose", "--env-file", str(env), "-f", str(ROOT / "templates/compose.yml"),
                                     "config", "--format", "json"], capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest(f"docker compose config failed: {result.stderr[:200]}")
            services = json.loads(result.stdout)["services"]
            mqtt_ips = {p.get("host_ip") for p in services["mosquitto"]["ports"]}
            influx_ips = {p.get("host_ip") for p in services["influxdb"]["ports"]}
            self.assertEqual(mqtt_ips, {"192.0.2.10"})
            self.assertEqual(influx_ips, {"127.0.0.1"})


if __name__ == "__main__":
    unittest.main()
