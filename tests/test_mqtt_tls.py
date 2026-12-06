"""Opt-in MQTT over TLS: settings, broker listener, compose override, firewall and CA/cert generation."""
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
sys.path.insert(0, str(ROOT / "common"))
import config_registry  # noqa: E402

INSTALL = ROOT / "install.sh"
FIREWALL = ROOT / "scripts" / "vesselstack-firewall"
COMPOSE = ROOT / "templates" / "compose.yml"
OVERRIDE = ROOT / "templates" / "compose.mqtt-tls.yml"
MOSQUITTO = ROOT / "templates" / "mosquitto.conf"
KEYS = ("MQTT_TLS_ENABLE", "MQTT_TLS_PORT", "MQTT_TLS_BIND_ADDRESS", "MQTT_TLS_EXTRA_NAMES")


def tls_functions():
    text = INSTALL.read_text()
    match = re.search(r"^# BEGIN mqtt-tls-certs.*?^# END mqtt-tls-certs$", text, re.S | re.M)
    if not match:
        raise AssertionError("mqtt-tls-certs block not found in install.sh")
    return match.group(0)


def run_bash(script, *args):
    # /bin/bash is 3.2 on macOS: running the block there checks it stays 3.2 compatible.
    return subprocess.run(["/bin/bash", "-c", tls_functions() + "\n" + script, "bash", *args],
                          capture_output=True, text=True)


class RegistryTests(unittest.TestCase):
    def test_defaults_keep_tls_off(self):
        self.assertEqual(config_registry.DEFAULTS["MQTT_TLS_ENABLE"], "false")
        self.assertEqual(config_registry.DEFAULTS["MQTT_TLS_PORT"], "8883")
        self.assertEqual(config_registry.DEFAULTS["MQTT_TLS_BIND_ADDRESS"], "")
        self.assertEqual(config_registry.DEFAULTS["MQTT_TLS_EXTRA_NAMES"], "")

    def test_valid_values(self):
        for key, value in (("MQTT_TLS_ENABLE", "true"), ("MQTT_TLS_PORT", "8884"),
                           ("MQTT_TLS_BIND_ADDRESS", "192.0.2.20"), ("MQTT_TLS_BIND_ADDRESS", ""),
                           ("MQTT_TLS_EXTRA_NAMES", "boat.lan,192.0.2.20,fd00::1")):
            self.assertEqual(config_registry.validate_value(key, value), value)

    def test_invalid_values(self):
        for key, value in (("MQTT_TLS_ENABLE", "yes"), ("MQTT_TLS_PORT", "0"), ("MQTT_TLS_PORT", "65536"),
                           ("MQTT_TLS_PORT", ""), ("MQTT_TLS_BIND_ADDRESS", "::1"),
                           ("MQTT_TLS_BIND_ADDRESS", "boat.lan"), ("MQTT_TLS_EXTRA_NAMES", "a b"),
                           ("MQTT_TLS_EXTRA_NAMES", "a,,b"), ("MQTT_TLS_EXTRA_NAMES", "=x"),
                           ("MQTT_TLS_EXTRA_NAMES", "a\nDNS.9 = evil")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                config_registry.validate_value(key, value, allow_blank=False)

    def test_example_env_wizard_and_installer_know_the_keys(self):
        example = (ROOT / "vesselstack.example.env").read_text()
        wizard = (ROOT / "vesselstack-wizard.py").read_text()
        installer = INSTALL.read_text()
        for key in KEYS:
            self.assertRegex(example, rf"(?m)^{key}=")
            self.assertIn(f'F("{key}"', wizard)
            self.assertRegex(installer, rf"(?m)^{key}$")  # persisted to the installed vesselstack.env
        self.assertIn('MQTT_TLS_ENABLE="false"', example)


class BrokerConfigTests(unittest.TestCase):
    def test_template_is_unchanged_without_tls(self):
        text = MOSQUITTO.read_text()
        self.assertNotIn("8883", text)
        self.assertNotIn("per_listener_settings", text)  # globals (passwords, ACL) cover every listener
        self.assertEqual(re.findall(r"(?m)^listener .*$", text), ["listener 1883"])

    def test_tls_block_adds_a_second_listener(self):
        result = run_bash('{ cat "$1"; mqtt_tls_conf_block abc123; }', str(MOSQUITTO))
        self.assertEqual(result.returncode, 0, result.stderr)
        conf = result.stdout
        self.assertEqual(re.findall(r"(?m)^listener .*$", conf), ["listener 1883", "listener 8883"])
        tls = conf.split("listener 8883", 1)[1]
        for line in ("cafile /mosquitto/config/tls/ca.crt", "certfile /mosquitto/config/tls/server.crt",
                     "keyfile /mosquitto/config/tls/server.key", "require_certificate false"):
            self.assertIn(line, tls)
        self.assertIn("# server certificate sha256 abc123", conf)
        self.assertIn("password_file /mosquitto/auth/passwords", conf)
        self.assertIn("acl_file /mosquitto/auth/acl", conf)


class ComposeTests(unittest.TestCase):
    def test_base_compose_has_no_tls_port(self):
        self.assertNotIn("8883", COMPOSE.read_text())
        self.assertNotIn("MQTT_TLS", COMPOSE.read_text())

    def test_override_port_is_explicitly_bound(self):
        ports = re.findall(r'(?m)^\s*-\s*"([^"]+)"', OVERRIDE.read_text())
        self.assertEqual(ports, ["${MQTT_TLS_BIND_ADDRESS:-127.0.0.1}:${MQTT_TLS_PORT:-8883}:8883"])

    def test_installer_includes_override_only_when_enabled(self):
        text = INSTALL.read_text()
        self.assertIn('COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.mqtt-tls.yml")', text)
        self.assertIn('rm -f -- "$VESSELSTACK_ROOT/compose.mqtt-tls.yml"', text)
        self.assertIn('"${COMPOSE_FILES[@]}" "$@"', text)
        self.assertIn('"${TEMPLATE_COMPOSE_FILES[@]}" "$@"', text)

    @unittest.skipUnless(shutil.which("docker"), "docker CLI not available")
    def test_compose_config_with_and_without_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            # HOME is kept: the compose CLI plugin may live in ~/.docker/cli-plugins.
            env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", tmp), "VESSELSTACK_ROOT": tmp, "VESSELSTACK_DATA": tmp,
                   "MQTT_TLS_BIND_ADDRESS": "192.0.2.20", "MQTT_TLS_PORT": "8884"}
            (Path(tmp) / "config").mkdir()

            def config(*files):
                args = ["docker", "compose"]
                for name in files:
                    args += ["-f", str(name)]
                return subprocess.run(args + ["config", "--format", "json"], env=env, cwd=tmp,
                                      capture_output=True, text=True)

            base = config(COMPOSE)
            if base.returncode != 0:
                self.skipTest(f"docker compose config unavailable: {base.stderr.strip()[:200]}")
            base_ports = json.loads(base.stdout)["services"]["mosquitto"]["ports"]
            self.assertEqual([p["target"] for p in base_ports], [1883])
            tls = config(COMPOSE, OVERRIDE)
            self.assertEqual(tls.returncode, 0, tls.stderr)
            ports = json.loads(tls.stdout)["services"]["mosquitto"]["ports"]
            self.assertIn({"target": 8883, "published": "8884", "host_ip": "192.0.2.20", "protocol": "tcp",
                           "mode": "ingress"}, ports)
            self.assertEqual(len(ports), 2)


class FirewallTests(unittest.TestCase):
    def render(self, **environment):
        env = {"PATH": os.environ["PATH"], "VESSELSTACK_ENV": "/nonexistent"}
        env.update(environment)
        return subprocess.run([str(FIREWALL), "print"], env=env, capture_output=True, text=True)

    def test_tls_port_absent_by_default(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("8883", result.stdout)

    def test_tls_port_dropped_like_plain_mqtt_when_enabled(self):
        result = self.render(MQTT_TLS_ENABLE="true", MQTT_TLS_PORT="8884")
        self.assertEqual(result.returncode, 0, result.stderr)
        plain = [line for line in result.stdout.splitlines() if "1883" in line]
        tls = [line for line in result.stdout.splitlines() if "8884" in line]
        self.assertTrue(plain and tls)
        self.assertTrue(all("DROP" in line or "REJECT" in line for line in tls), tls)
        self.assertTrue(any("8883" in line for line in result.stdout.splitlines()))  # container-side port
        self.assertNotIn("RETURN", "\n".join(tls))

    def test_invalid_tls_port_is_rejected(self):
        result = self.render(MQTT_TLS_ENABLE="true", MQTT_TLS_PORT="88;83")
        self.assertNotEqual(result.returncode, 0)


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ca = Path(self.tmp.name) / "config" / "mqtt-ca"
        self.tls = Path(self.tmp.name) / "config" / "mosquitto" / "tls"

    def tearDown(self):
        self.tmp.cleanup()

    def ensure(self, sans):
        result = run_bash('mqtt_tls_ensure_certs "$1" "$2" "$3"', str(self.ca), str(self.tls), sans)
        self.assertEqual(result.returncode, 0, result.stderr)

    def text(self, path):
        return subprocess.run(["openssl", "x509", "-noout", "-text", "-in", str(path)],
                              capture_output=True, text=True, check=True).stdout

    def test_san_list_includes_loopback_and_extras_without_duplicates(self):
        result = run_bash('mqtt_tls_san_list "$1"', "boat.lan,127.0.0.1,boat.lan")
        self.assertEqual(result.returncode, 0, result.stderr)
        entries = result.stdout.strip().split(",")
        self.assertIn("127.0.0.1", entries)
        self.assertIn("boat.lan", entries)
        self.assertEqual(len(entries), len(set(entries)))

    def test_creates_ca_and_server_certificate(self):
        self.ensure("myboat,myboat.local,192.0.2.20,127.0.0.1")
        self.assertEqual(stat.S_IMODE((self.ca / "ca.key").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.tls / "server.key").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.tls.stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((self.tls / "ca.crt").stat().st_mode), 0o644)
        self.assertFalse((self.tls / "ca.key").exists())  # the CA key is never in the broker mount
        self.assertEqual((self.ca / "ca.crt").read_bytes(), (self.tls / "ca.crt").read_bytes())
        server = self.text(self.tls / "server.crt")
        for name in ("DNS:myboat", "DNS:myboat.local", "IP Address:192.0.2.20", "IP Address:127.0.0.1"):
            self.assertIn(name, server)
        self.assertIn("TLS Web Server Authentication", server)
        self.assertIn("CA:TRUE", self.text(self.ca / "ca.crt"))
        verify = subprocess.run(["openssl", "verify", "-CAfile", str(self.ca / "ca.crt"),
                                 str(self.tls / "server.crt")], capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)

    def test_rerun_keeps_certificates_and_san_change_reissues_only_the_server(self):
        self.ensure("myboat,127.0.0.1")
        ca_key, ca_crt = (self.ca / "ca.key").read_bytes(), (self.ca / "ca.crt").read_bytes()
        server = (self.tls / "server.crt").read_bytes()
        self.ensure("myboat,127.0.0.1")
        self.assertEqual((self.tls / "server.crt").read_bytes(), server)
        self.ensure("myboat,127.0.0.1,boat.lan")
        self.assertNotEqual((self.tls / "server.crt").read_bytes(), server)
        self.assertIn("DNS:boat.lan", self.text(self.tls / "server.crt"))
        self.assertEqual((self.ca / "ca.key").read_bytes(), ca_key)
        self.assertEqual((self.ca / "ca.crt").read_bytes(), ca_crt)

    def test_expiring_server_certificate_is_reissued(self):
        self.ensure("myboat,127.0.0.1")
        # A CA-signed certificate with the same SAN stamp that expires in a day: only the
        # 30-day expiry check can trigger the reissue.
        csr = Path(self.tmp.name) / "old.csr"
        steps = (["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=old",
                  "-keyout", str(self.tls / "server.key"), "-out", str(csr)],
                 ["openssl", "x509", "-req", "-days", "1", "-in", str(csr), "-CA", str(self.ca / "ca.crt"),
                  "-CAkey", str(self.ca / "ca.key"), "-set_serial", "7", "-out", str(self.tls / "server.crt")])
        for step in steps:
            done = subprocess.run(step, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
        old = (self.tls / "server.crt").read_bytes()
        self.ensure("myboat,127.0.0.1")
        self.assertNotEqual((self.tls / "server.crt").read_bytes(), old)
        self.assertIn("DNS:myboat", self.text(self.tls / "server.crt"))

    def test_empty_san_list_fails(self):
        result = run_bash('mqtt_tls_ensure_certs "$1" "$2" ""', str(self.ca), str(self.tls))
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
