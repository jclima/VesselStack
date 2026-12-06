#!/usr/bin/env python3
"""Per-display opt-in MQTT over TLS (displays.json ``mqtt_tls``): validation, refusals and rendering."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "displays"))

import editor  # noqa: E402
import firmware  # noqa: E402
import lifecycle  # noqa: E402
import mqtt_auth  # noqa: E402
import render  # noqa: E402
import schema  # noqa: E402

EXAMPLE = json.loads((ROOT / "displays" / "displays.example.json").read_text())
REGISTRY = schema.load_registry()
WIFI = {"ssid": "boat-wifi", "password": "wifi-pass-123"}
# Shaped like a PEM certificate; not a real one (nothing here does a handshake).
CA_TEXT = ("-----BEGIN CERTIFICATE-----\n"
           + "MIIBszCCAVmgAwIBAgIUQ0FURVNUQ0FURVNUQ0FURVNUQ0EwCgYIKoZIzj0EAwIw\n" * 3
           + "TESTCAONLY==\n"
           + "-----END CERTIFICATE-----\n")
TLS_ENV = {"MQTT_TLS_ENABLE": "true", "MQTT_TLS_PORT": "8883"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "root"
        (self.root / "config").mkdir(parents=True)

    def write_ca(self, text=CA_TEXT):
        path = self.root / "config" / "mqtt-ca"
        path.mkdir(parents=True, exist_ok=True)
        (path / "ca.crt").write_text(text)

    def config(self, tls=None):
        cfg = copy.deepcopy(EXAMPLE)
        if tls is not None:
            cfg["displays"]["helm"]["mqtt_tls"] = tls
        return cfg

    def write_config(self, cfg):
        (self.root / "config" / "displays.json").write_text(json.dumps(cfg, indent=2))
        secrets = {"schema": 1, "bridge": {}, "wifi": WIFI,
                   "displays": {d: {"mqtt_password": "mqtt-secret-value"} for d in cfg["displays"]}}
        (self.root / "config" / mqtt_auth.SECRETS_NAME).write_text(json.dumps(secrets))

    def ctx(self, env=None):
        return lifecycle.Context(root=self.root, env=dict(env or {}), require_root=False, lock_timeout=0.3,
                                 build_lock_timeout=0.3, out=lambda _text: None)

    def device(self, cfg, tls=None):
        return render.render_device_yaml(cfg, REGISTRY, "helm", board_package="boards/x.yaml", tls=tls)


class Validation(Base):
    def test_absent_is_valid_and_off(self):
        cfg = self.config()
        self.assertEqual(schema.validate_config(cfg, REGISTRY), [])
        self.assertIsNone(render.mqtt_tls(self.ctx(), cfg, REGISTRY, "helm"))

    def test_booleans_accepted_other_values_rejected(self):
        for value in (True, False):
            self.assertEqual(schema.validate_config(self.config(value), REGISTRY), [])
        for value in ("true", 1, None):
            cfg = self.config()
            cfg["displays"]["helm"]["mqtt_tls"] = value
            errors = schema.validate_config(cfg, REGISTRY)
            self.assertIn("$.displays.helm.mqtt_tls: must be true or false", errors)

    def test_refuses_when_tls_disabled_on_stack(self):
        self.write_ca()
        for env in ({}, {"MQTT_TLS_ENABLE": "false"}):
            with self.assertRaises(render.RenderError) as caught:
                render.mqtt_tls(self.ctx(env), self.config(True), REGISTRY, "helm")
            self.assertIn("MQTT_TLS_ENABLE", str(caught.exception))
            self.assertEqual(caught.exception.code, 2)

    def test_refuses_when_ca_missing(self):
        with self.assertRaises(render.RenderError) as caught:
            render.mqtt_tls(self.ctx(TLS_ENV), self.config(True), REGISTRY, "helm")
        self.assertIn("does not exist", str(caught.exception))

    def test_refuses_bad_ca_symlink_and_port(self):
        self.write_ca("not a certificate\n")
        with self.assertRaises(render.RenderError):
            render.mqtt_tls(self.ctx(TLS_ENV), self.config(True), REGISTRY, "helm")
        ca = self.root / "config" / "mqtt-ca" / "ca.crt"
        ca.unlink()
        target = self.root / "elsewhere.crt"
        target.write_text(CA_TEXT)
        os.symlink(target, ca)
        with self.assertRaises(render.RenderError):
            render.mqtt_tls(self.ctx(TLS_ENV), self.config(True), REGISTRY, "helm")
        ca.unlink()
        self.write_ca()
        for port in ("0", "70000", "x"):
            with self.assertRaises(render.RenderError):
                render.mqtt_tls(self.ctx({"MQTT_TLS_ENABLE": "true", "MQTT_TLS_PORT": port}),
                                self.config(True), REGISTRY, "helm")

    def test_refuses_non_idf_board(self):
        self.write_ca()
        original = render._read_package
        self.addCleanup(setattr, render, "_read_package", original)
        render._read_package = lambda rel: b"esp32:\n  framework:\n    type: arduino\n"
        with self.assertRaises(render.RenderError) as caught:
            render.mqtt_tls(self.ctx(TLS_ENV), self.config(True), REGISTRY, "helm")
        self.assertIn("esp-idf", str(caught.exception))

    def test_default_port_and_ca(self):
        self.write_ca()
        tls = render.mqtt_tls(self.ctx({"MQTT_TLS_ENABLE": "true"}), self.config(True), REGISTRY, "helm")
        self.assertEqual(tls, {"port": 8883, "ca": CA_TEXT})


class Rendering(Base):
    def test_tls_off_is_unchanged(self):
        before = self.device(self.config())
        self.assertEqual(self.device(self.config(False)), before)
        self.assertNotIn("certificate_authority", before)
        self.assertNotIn("port:", before)

    def test_tls_on_overrides_port_and_embeds_ca(self):
        text = self.device(self.config(True), tls={"port": 8883, "ca": CA_TEXT})
        self.assertIn("mqtt:\n  port: 8883\n  certificate_authority: |-\n    -----BEGIN CERTIFICATE-----\n", text)
        self.assertIn("    -----END CERTIFICATE-----\n  on_message:\n", text)
        self.assertNotIn("skip_cert_cn_check", text)

    def test_collect_build_path(self):
        self.write_ca()
        cfg = self.config(True)
        self.write_config(cfg)
        rendered = render.collect(self.ctx(TLS_ENV), "helm")
        device = rendered.files["helm/helm.yaml"].decode()
        self.assertIn("port: 8883", device)
        self.assertIn("    TESTCAONLY==", device)
        self.assertNotIn("TESTCAONLY", rendered.files["helm/secrets.yaml"].decode())
        self.assertFalse(any("verifies the broker certificate" in w for w in rendered.warnings))  # a name
        self.assertNotIn("PLACEHOLDER", rendered.files["helm/README.txt"].decode())
        with self.assertRaises(render.RenderError):
            render.collect(self.ctx({}), "helm")

    def test_ip_broker_host_warns(self):
        self.write_ca()
        cfg = self.config(True)
        cfg["mqtt_host"] = "192.0.2.10"
        self.write_config(cfg)
        rendered = render.collect(self.ctx(TLS_ENV), "helm")
        self.assertTrue(any("verifies the broker certificate" in w for w in rendered.warnings))
        self.assertNotIn("PLACEHOLDER", rendered.files["helm/README.txt"].decode())

    def test_rebuild_detected_on_toggle_and_ca_change(self):
        self.write_ca()
        off = self.config(False)
        on = self.config(True)
        hashes = []
        for cfg in (off, on):
            hashes.append(editor._source_hashes(self.ctx(TLS_ENV), cfg, REGISTRY)["helm"])
        self.write_ca(CA_TEXT.replace("TESTCAONLY==", "OTHERCA0001="))
        hashes.append(editor._source_hashes(self.ctx(TLS_ENV), on, REGISTRY)["helm"])
        hashes.append(editor._source_hashes(self.ctx({}), on, REGISTRY)["helm"])   # stack side not ready
        self.assertEqual(len(set(hashes)), 4, hashes)
        self.assertTrue(hashes[3].startswith("tls-unavailable:"))
        plain = firmware.source_hash(render.source_files(off, REGISTRY, "helm"), "helm")
        self.assertEqual(hashes[0], plain)


if __name__ == "__main__":
    unittest.main()
