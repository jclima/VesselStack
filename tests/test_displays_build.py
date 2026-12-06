#!/usr/bin/env python3
"""Tests for the optional on-Pi firmware build and flash (displays/firmware.py).

Docker is never run: the capture runner and the streaming runner are fakes.
"""

from __future__ import annotations

import datetime
import json
import os
import stat
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from subprocess import CompletedProcess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "displays"))
sys.path.insert(0, str(ROOT / "tests"))

import displayctl  # noqa: E402
import editor  # noqa: E402
import firmware  # noqa: E402
import lifecycle  # noqa: E402
import render  # noqa: E402
from test_displays_render import Base, MQTT_PW, multipage  # noqa: E402

IMAGE = render.pinned_image()
Vfs = namedtuple("Vfs", "f_bavail f_frsize")
GIB = 1024 ** 3
FACTORY_BYTES = b"FACTORY-IMAGE\x00" * 100
OTA_BYTES = b"OTA-IMAGE\x01" * 100
NOW = datetime.datetime(2026, 10, 24, 12, 30, 5, tzinfo=datetime.timezone.utc)


def vfs_free(gib):
    return lambda path: Vfs(int(gib * GIB) // 4096, 4096)


class FakeDocker:
    """Capture runner (inspect/info) plus streaming runner (run) in one object."""

    def __init__(self, image_present=True, volume_present=True, root_dir="/var/lib/docker",
                 compile_status=0, produce=True, factory=FACTORY_BYTES, ota=OTA_BYTES):
        self.image_present = image_present
        self.volume_present = volume_present
        self.root_dir = root_dir
        self.compile_status = compile_status
        self.produce = produce
        self.factory = factory
        self.ota = ota
        self.captured: list = []
        self.streamed: list = []
        self.upload_status = 0
        self.uploaded: list = []  # bytes of the file mounted at /fw.bin, read during the call
        self.staged_paths: list = []
        self.config_dirs: list = []
        self.config_snapshots: list = []  # files under the /config mount, read during the call

    def capture(self, argv):
        self.captured.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            return CompletedProcess(argv, 0 if self.image_present else 1, "", "")
        if argv[:3] == ["docker", "volume", "inspect"]:
            return CompletedProcess(argv, 0 if self.volume_present else 1, "", "")
        if argv[:2] == ["docker", "info"]:
            return CompletedProcess(argv, 0 if self.root_dir else 1, (self.root_dir or "") + "\n", "")
        raise AssertionError(f"unexpected capture command {argv}")

    def stream(self, argv):
        self.streamed.append(argv)
        if "compile" in argv:
            if self.compile_status == 0 and self.produce:
                mount = next(a for a in argv if a.endswith(":/config")).rsplit(":", 1)[0]
                out = Path(mount) / ".esphome" / "build" / "vs-helm" / "build"
                out.mkdir(parents=True)
                (out / "firmware.factory.bin").write_bytes(self.factory)
                (out / "firmware.ota.bin").write_bytes(self.ota)
                (out / "vs-helm.bin").write_bytes(self.ota)
            return self.compile_status
        staged = next(a for a in argv if a.endswith(":/fw.bin:ro")).rsplit(":/fw.bin", 1)[0]
        self.staged_paths.append(staged)
        self.staged_modes = (stat.S_IMODE(os.stat(Path(staged).parent).st_mode),
                             stat.S_IMODE(os.stat(staged).st_mode))
        self.uploaded.append(Path(staged).read_bytes())
        config = next(a for a in argv if a.endswith(":/config:ro")).rsplit(":/config", 1)[0]
        self.config_dirs.append(config)
        self.config_snapshots.append({str(p.relative_to(config)): p.read_bytes()
                                      for p in Path(config).rglob("*") if p.is_file()})
        self.config_modes = (stat.S_IMODE(os.stat(Path(config).parent).st_mode),
                             stat.S_IMODE(os.stat(config).st_mode))
        return self.upload_status


class FirmwareBase(Base):
    def setUp(self):
        super().setUp()
        self.docker = FakeDocker()
        self.clock = iter(range(1000, 100000, 7))

    def ctx(self, **kw):
        kw.setdefault("runner", self.docker.capture)
        return super().ctx(**kw)

    def build(self, display="helm", free=50, **kw):
        return firmware.build(self.ctx(), display, stream=self.docker.stream,
                              statvfs=vfs_free(free), monotonic=lambda: next(self.clock),
                              now=lambda: NOW, warn=self.messages.append, **kw)

    def flash(self, display="helm", **kw):
        return firmware.flash(self.ctx(), display, stream=self.docker.stream, **kw)

    def project(self, display="helm"):
        return self.root / "build" / "displays" / display

    def project_files(self, display="helm"):
        """The ESPHome project directory (the only one mounted into a container)."""
        return self.project(display) / "project"

    def fake_serial(self, name="ttyACM0", by_id=None):
        """Replace lstat/realpath with a tiny virtual /dev."""
        nodes = {f"/dev/{name}": stat.S_IFCHR | 0o660}
        links = {}
        if by_id:
            links[f"/dev/serial/by-id/{by_id}"] = f"/dev/{name}"
        return nodes, links

    def seam(self, nodes, links):
        def lstat(path):
            if path in links:
                return os.stat_result((stat.S_IFLNK | 0o777,) + (0,) * 9)
            if path in nodes:
                return os.stat_result((nodes[path],) + (0,) * 9)
            raise FileNotFoundError(2, "No such file or directory", path)
        return {"lstat": lstat, "realpath": lambda p: links.get(p, p)}

    def mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)


class BuildTests(FirmwareBase):
    def test_build_runs_exactly_one_compile_container_without_secrets(self):
        self.build()
        self.assertEqual(len(self.docker.streamed), 1)
        argv = self.docker.streamed[0]
        project = str(self.project_files())
        self.assertEqual(argv[:4], ["docker", "run", "--rm", "--pull"])
        self.assertEqual(argv[4], "missing")
        self.assertIn(f"{project}:/config", argv)
        self.assertIn("vesselstack-esphome-cache:/cache", argv)
        self.assertEqual(argv[-3:], [IMAGE, "compile", "/config/helm.yaml"][-3:])
        self.assertEqual(argv[argv.index(IMAGE) + 1:], ["compile", "/config/helm.yaml"])
        self.assertIn("--cap-drop", argv)
        self.assertNotIn("--privileged", argv)
        self.assertNotIn("--device", argv)
        joined = " ".join(argv)
        for secret in (MQTT_PW, "wifi-pass-123", "boat-wifi"):
            self.assertNotIn(secret, joined)
        secrets = json.loads(self.secrets_path.read_text())
        self.assertNotIn(secrets["displays"]["helm"]["ota_password"], joined)

    def test_wifi_outage_never_reboots_the_display(self):
        text = (Path(__file__).resolve().parents[1] / "displays/esphome/app/vesselstack.yaml").read_text()
        wifi = text[text.index("\nwifi:"):text.index("\nota:")]
        self.assertIn("reboot_timeout: 0s", wifi)

    def test_build_renders_first_and_requires_wifi(self):
        self.set_config(None, wifi=None)
        with self.assertRaises(render.RenderError) as caught:
            self.build()
        self.assertIn("Wi-Fi", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])
        self.assertFalse(self.project().exists())

    def test_unknown_display_is_an_error(self):
        with self.assertRaises((render.RenderError, lifecycle.LifecycleError)):
            self.build("nope")
        self.assertEqual(self.docker.streamed, [])

    def test_artifacts_copied_with_modes_and_manifest(self):
        path = self.build()
        self.assertEqual(path, self.project() / "firmware")
        self.assertEqual(self.mode(path), 0o700)
        self.assertEqual(sorted(p.name for p in path.iterdir()),
                         ["firmware.factory.bin", "firmware.ota.bin", "manifest.json"])
        for child in path.iterdir():
            self.assertEqual(self.mode(child), 0o600, child.name)
        self.assertEqual((path / "firmware.factory.bin").read_bytes(), FACTORY_BYTES)
        manifest = json.loads((path / "manifest.json").read_text())
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["display"], "helm")
        self.assertEqual(manifest["device_name"], "vs-helm")
        self.assertEqual(manifest["image"], IMAGE)
        self.assertEqual(manifest["image_digest"], IMAGE.split("@")[1])
        self.assertEqual(manifest["esphome_version"], render.esphome_version())
        self.assertEqual(manifest["built_at_utc"], "2026-10-24T12:30:05Z")
        self.assertRegex(manifest["source_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(manifest["vesselstack_version"],
                         (ROOT / "VERSION").read_text().strip())
        import hashlib
        self.assertEqual(manifest["files"]["firmware.factory.bin"],
                         {"sha256": hashlib.sha256(FACTORY_BYTES).hexdigest(),
                          "size": len(FACTORY_BYTES)})
        self.assertEqual(manifest["files"]["firmware.ota.bin"]["sha256"],
                         hashlib.sha256(OTA_BYTES).hexdigest())
        # secrets never enter the manifest
        self.assertNotIn(MQTT_PW, (path / "manifest.json").read_text())
        # the scratch tree is gone
        self.assertFalse((self.project() / ".esphome").exists())

    def test_source_hash_ignores_secrets_but_follows_the_config(self):
        first = firmware.source_hash(self.collect().files, "helm")
        self.assertEqual(first, firmware.source_hash(self.collect().files, "helm"))
        self.set_config(None, wifi={"ssid": "other", "password": "other-pass-1"})
        self.assertEqual(first, firmware.source_hash(self.collect().files, "helm"))

        def mutate(cfg):
            cfg["instruments"]["sog"]["label"] = "Speed2"
        self.set_config(mutate)
        self.assertNotEqual(first, firmware.source_hash(self.collect().files, "helm"))

    def test_previous_build_rotated_keeping_exactly_one(self):
        self.build()
        first = (self.project() / "firmware" / "manifest.json").read_bytes()
        self.docker.factory = b"SECOND" * 50
        self.build()
        self.assertEqual((self.project() / "firmware.prev" / "manifest.json").read_bytes(), first)
        self.assertEqual((self.project() / "firmware" / "firmware.factory.bin").read_bytes(),
                         b"SECOND" * 50)
        second = (self.project() / "firmware" / "manifest.json").read_bytes()
        self.docker.factory = b"THIRD" * 50
        self.build()
        self.assertEqual((self.project() / "firmware.prev" / "manifest.json").read_bytes(), second)
        self.assertFalse((self.project() / "firmware.new").exists())
        self.assertEqual(self.mode(self.project() / "firmware.prev"), 0o700)

    def test_render_keeps_finished_firmware(self):
        self.build()
        build_manifest = (self.project() / "firmware" / "manifest.json").read_bytes()
        render.render(self.ctx(), "helm", warn=lambda text: None)
        render.render(self.ctx(), "helm", warn=lambda text: None)
        self.assertEqual((self.project() / "firmware" / "manifest.json").read_bytes(), build_manifest)
        self.assertEqual((self.project() / "firmware" / "firmware.factory.bin").read_bytes(),
                         FACTORY_BYTES)

    def test_failed_compile_keeps_existing_firmware(self):
        self.build()
        before = (self.project() / "firmware" / "manifest.json").read_bytes()
        self.docker.compile_status = 2
        with self.assertRaises(render.RenderError) as caught:
            self.build()
        self.assertIn("exit status 2", str(caught.exception))
        self.assertEqual((self.project() / "firmware" / "manifest.json").read_bytes(), before)
        self.assertFalse((self.project() / "firmware.prev").exists())

    def test_missing_artifact_is_an_error_and_stores_nothing(self):
        self.docker.produce = False
        with self.assertRaises(render.RenderError) as caught:
            self.build()
        self.assertIn("did not produce", str(caught.exception))
        self.assertFalse((self.project() / "firmware").exists())

    def test_symlinked_artifact_refused(self):
        original = self.docker.stream

        def stream(argv):
            status = original(argv)
            mount = next(a for a in argv if a.endswith(":/config")).rsplit(":", 1)[0]
            target = Path(mount) / ".esphome" / "build" / "vs-helm" / "build" / "firmware.ota.bin"
            target.unlink()
            target.symlink_to("/etc/hostname")
            return status
        self.docker.stream = stream
        with self.assertRaises(render.RenderError):
            self.build()
        self.assertFalse((self.project() / "firmware").exists())

    def test_fifo_planted_at_an_artifact_path_is_refused_without_hanging(self):
        import signal
        original = self.docker.stream

        def stream(argv):
            status = original(argv)
            mount = next(a for a in argv if a.endswith(":/config")).rsplit(":", 1)[0]
            target = Path(mount) / ".esphome" / "build" / "vs-helm" / "build" / "firmware.ota.bin"
            target.unlink()
            os.mkfifo(target)
            return status
        self.docker.stream = stream

        def timed_out(*_):
            raise AssertionError("build hung on a FIFO")
        previous = signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(20)
        try:
            with self.assertRaises(render.RenderError) as caught:
                self.build()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        self.assertIn("not a regular file", str(caught.exception))
        self.assertFalse((self.project() / "firmware").exists())

    def test_pull_notice_only_when_image_missing(self):
        self.build()
        self.assertFalse(any("not present locally" in m for m in self.messages if isinstance(m, str)))
        self.messages.clear()
        self.docker.image_present = False
        self.build()
        self.assertTrue(any("not present locally" in m and "pulling" in m for m in self.messages))
        self.assertEqual(self.docker.streamed[-1][:5], ["docker", "run", "--rm", "--pull", "missing"])

    def test_disk_preflight_thresholds(self):
        for volume_present, needed in ((False, 3), (True, 1)):
            self.docker = FakeDocker(volume_present=volume_present)
            with self.assertRaises(render.RenderError) as caught:
                self.build(free=needed - 0.01)
            self.assertIn("not enough free disk space", str(caught.exception))
            self.assertIn(f"{needed} GB needed", str(caught.exception))
            self.assertEqual(self.docker.streamed, [])
            self.build(free=needed)  # exactly enough passes
            self.assertEqual(len(self.docker.streamed), 1)

    def test_disk_check_uses_docker_root_then_fallbacks(self):
        seen = []

        def statvfs(path):
            seen.append(path)
            if path == "/srv/docker":
                raise OSError("unreadable")
            if path == "/var/lib/docker":
                raise OSError("unreadable")
            return Vfs(10 ** 9, 4096)
        self.docker.root_dir = "/srv/docker"
        free, where = firmware.free_bytes(self.ctx(), statvfs)
        self.assertEqual(seen, ["/srv/docker", "/var/lib/docker", str(self.root)])
        self.assertEqual(where, str(self.root))
        self.assertEqual(free, 10 ** 9 * 4096)
        self.assertIn(["docker", "info", "--format", "{{.DockerRootDir}}"], self.docker.captured)

    def test_elapsed_time_is_printed(self):
        self.build()
        self.assertTrue(any("built in 7 s" in m for m in self.messages))

    def test_docker_missing_is_a_clear_error(self):
        def runner(argv):
            raise FileNotFoundError("docker")
        with self.assertRaises(render.RenderError) as caught:
            firmware.build(self.ctx(runner=runner), "helm", stream=self.docker.stream,
                           statvfs=vfs_free(50), warn=lambda t: None)
        self.assertIn("docker is not installed", str(caught.exception))

    def test_build_requires_root(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root")
        with self.assertRaises(lifecycle.LifecycleError):
            firmware.build(self.ctx(require_root=True), "helm", stream=self.docker.stream)

    def test_mount_path_with_colon_refused(self):
        with self.assertRaises(render.RenderError):
            firmware._check_mount_path(Path("/opt/a:b"))

    def test_build_dir_symlink_refused(self):
        self.build()
        build = self.root / "build"
        moved = self.root / "elsewhere"
        build.rename(moved)
        build.symlink_to(moved)
        with self.assertRaises(render.RenderError):
            self.build()


class ServerFlashBase(FirmwareBase):
    def setUp(self):
        super().setUp()
        self.build()
        self.docker.streamed.clear()
        self.docker.captured.clear()
        self.messages.clear()


class FlashSerialTests(ServerFlashBase):
    def test_serial_passes_device_and_stored_factory_image(self):
        nodes, links = self.fake_serial()
        self.flash(serial="/dev/ttyACM0", **self.seam(nodes, links))
        argv = self.docker.streamed[0]
        self.assertEqual(argv[:5], ["docker", "run", "--rm", "--pull", "never"])
        self.assertEqual(argv[argv.index("--device") + 1], "/dev/ttyACM0")
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        self.assertEqual(argv[argv.index(IMAGE) + 1:],
                         ["upload", "/config/helm.yaml", "--device", "/dev/ttyACM0",
                          "--file", "/fw.bin"])
        self.assertNotIn("compile", argv)
        self.assertIn(f"{self.docker.config_dirs[0]}:/config:ro", argv)
        self.assertNotEqual(self.docker.config_dirs[0], str(self.project_files()))
        self.assertEqual(self.docker.uploaded, [FACTORY_BYTES])
        self.assertEqual(len(self.docker.streamed), 1)

    def test_by_id_symlink_resolved_to_the_real_device(self):
        nodes, links = self.fake_serial("ttyUSB0", "usb-Espressif_USB_JTAG-if00")
        self.flash(serial="/dev/serial/by-id/usb-Espressif_USB_JTAG-if00", **self.seam(nodes, links))
        argv = self.docker.streamed[0]
        self.assertEqual(argv[argv.index("--device") + 1], "/dev/ttyUSB0")
        self.assertEqual(argv[argv.index("--device", argv.index(IMAGE)) + 1], "/dev/ttyUSB0")

    def test_serial_validation_refusals(self):
        nodes = {"/dev/ttyACM0": stat.S_IFCHR | 0o660, "/dev/sda": stat.S_IFBLK | 0o660,
                 "/dev/null": stat.S_IFCHR | 0o666, "/dev/ttyfile": stat.S_IFREG | 0o644}
        links = {"/dev/ttylink": "/dev/ttyACM0",                    # symlink outside by-id
                 "/dev/serial/by-id/evil": "/dev/sda",              # by-id to a non-tty
                 "/dev/serial/by-id/up": "/dev/../etc/passwd"}      # escapes /dev
        nodes["/dev/serial/by-id/up"] = 0
        seam = self.seam(nodes, links)
        cases = ["ttyACM0", "/tmp/ttyACM0", "relative/dev/ttyACM0", "/dev/../tmp/x",
                 "/dev/ttylink", "/dev/sda", "/dev/null", "/dev/ttyfile", "/dev/ttyMISSING",
                 "/dev/serial/by-id/evil", "/dev/serial/by-id/up", "/dev/serial/by-id/none",
                 "/dev/ttyACM0\n", "/dev//ttyACM0", "/dev/"]
        for case in cases:
            with self.assertRaises(render.RenderError, msg=case) as caught:
                self.flash(serial=case, **seam)
            self.assertEqual(caught.exception.code, 2, case)
        self.assertEqual(self.docker.streamed, [])

    def test_real_dev_null_and_a_symlink_to_tty_are_refused_with_the_real_lstat(self):
        link = Path(self._tmp.name) / "tty-link"
        link.symlink_to("/dev/null")
        for case in ("/dev/null", str(link)):
            with self.assertRaises(render.RenderError):
                self.flash(serial=case)

    def test_serial_refuses_a_modified_firmware(self):
        nodes, links = self.fake_serial()
        target = self.project() / "firmware" / "firmware.factory.bin"
        target.write_bytes(b"tampered" + FACTORY_BYTES[8:])
        with self.assertRaises(render.RenderError) as caught:
            self.flash(serial="/dev/ttyACM0", **self.seam(nodes, links))
        self.assertIn("does not match", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])
        target.write_bytes(FACTORY_BYTES + b"x")  # size differs
        with self.assertRaises(render.RenderError):
            self.flash(serial="/dev/ttyACM0", **self.seam(nodes, links))
        self.assertEqual(self.docker.streamed, [])

    def test_serial_refuses_a_symlinked_image_file(self):
        nodes, links = self.fake_serial()
        target = self.project() / "firmware" / "firmware.factory.bin"
        target.unlink()
        target.symlink_to("/etc/hostname")
        with self.assertRaises(render.RenderError):
            self.flash(serial="/dev/ttyACM0", **self.seam(nodes, links))
        self.assertEqual(self.docker.streamed, [])

    def test_upload_failure_is_reported(self):
        nodes, links = self.fake_serial()
        self.docker.upload_status = 2
        with self.assertRaises(render.RenderError) as caught:
            self.flash(serial="/dev/ttyACM0", **self.seam(nodes, links))
        self.assertIn("exit status 2", str(caught.exception))


class FlashStagingTests(ServerFlashBase):
    def test_upload_reads_a_private_copy_that_is_removed_afterwards(self):
        self.flash(ota="192.0.2.50")
        staged = Path(self.docker.staged_paths[0])
        self.assertEqual(staged.parent.parent, self.root / "build")  # not a shared /tmp
        self.assertEqual(self.docker.staged_modes, (0o700, 0o600))
        self.assertFalse(staged.parent.exists())
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])

    def test_temp_dir_removed_when_the_upload_fails(self):
        self.docker.upload_status = 1
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50")
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])

    def test_stored_bytes_that_change_after_verification_are_not_what_is_mounted(self):
        # flash() reads and verifies the stored file once and mounts a copy of THOSE bytes.
        original = firmware.load_firmware

        def load_then_tamper(dd, directory, name):
            result = original(dd, directory, name)
            (self.project() / "firmware" / name).write_bytes(b"TAMPERED")
            return result

        firmware.load_firmware = load_then_tamper
        self.addCleanup(setattr, firmware, "load_firmware", original)
        self.flash(ota="192.0.2.50")
        self.assertEqual(self.docker.uploaded, [OTA_BYTES])

    def test_staged_copy_with_wrong_digest_is_refused(self):
        with self.assertRaises(render.RenderError):
            with firmware.staged_firmware(self.ctx(), b"abc", "0" * 64):
                self.fail("must not be reached")
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])

    def test_old_layout_asks_for_a_render_first(self):
        (self.project() / "helm.yaml").write_text("legacy")
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50")
        self.assertIn("display render helm", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])


class BuildLockTests(ServerFlashBase):
    def lock(self, display="helm", **kw):
        return render.build_lock(self.ctx(), display, notify=self.notices.append, **kw)

    def setUp(self):
        super().setUp()
        self.notices: list = []

    def test_lock_file_is_private_and_named_after_the_display(self):
        with self.lock() as held:
            self.assertTrue(held)
        path = self.root / "build" / "displays" / ".helm.lock"
        self.assertTrue(path.is_file())
        self.assertEqual(self.mode(path), 0o600)

    def test_build_flash_render_and_export_wait_then_fail_clearly(self):
        calls = {
            "build": lambda: firmware.build(self.ctx(), "helm", stream=self.docker.stream,
                                            statvfs=vfs_free(50), warn=self.notices.append),
            "flash": lambda: firmware.flash(self.ctx(), "helm", ota="192.0.2.50",
                                            stream=self.docker.stream, notify=self.notices.append),
            "render": lambda: render.render(self.ctx(), "helm", warn=lambda t: None),
            "export": lambda: render.export(self.ctx(), "helm", None, True, warn=lambda t: None,
                                            stdout=self._stream()),
        }
        self.docker.streamed.clear()
        before = (self.project() / "firmware" / "manifest.json").read_bytes()
        with self.lock():
            for name, call in calls.items():
                with self.assertRaises(render.RenderError, msg=name) as caught:
                    call()
                self.assertIn("another build/flash for helm is running", str(caught.exception), name)
        self.assertEqual(self.docker.streamed, [])  # nothing ran while the lock was held
        self.assertEqual((self.project() / "firmware" / "manifest.json").read_bytes(), before)
        # the waiter said so once, up front, rather than blocking silently
        self.assertEqual(sum("waiting up to" in n for n in self.notices if "waiting" in n), 2)
        # and everything works again once the lock is free
        render.render(self.ctx(), "helm", warn=lambda t: None)
        self.flash(ota="192.0.2.50")

    def _stream(self):
        import io
        stream = io.BytesIO()
        stream.isatty = lambda: False
        return stream

    def test_lock_is_per_display_and_released_on_error(self):
        with self.lock("helm"):
            with self.lock("aux") as other:  # a different id does not block
                self.assertTrue(other)
        with self.assertRaises(RuntimeError):
            with self.lock():
                raise RuntimeError("boom")
        with self.lock() as again:
            self.assertTrue(again)

    def test_build_releases_the_lock_after_a_failed_compile(self):
        self.docker.compile_status = 1
        with self.assertRaises(render.RenderError):
            self.build()
        with self.lock() as held:
            self.assertTrue(held)

    def test_config_lock_is_taken_inside_the_build_lock_and_released(self):
        # A held configuration lock makes render fail on the (separate) 10 s lock, and the
        # build lock is not left behind.
        with lifecycle.ConfigDir(self.ctx()) as cfg_dir:
            cfg_dir.lock()
            with self.assertRaises(lifecycle.LifecycleError) as caught:
                render.render(self.ctx(), "helm", warn=lambda t: None)
            self.assertIn("another displayctl command", str(caught.exception))
        with self.lock() as held:
            self.assertTrue(held)

    def test_a_waiter_proceeds_when_another_process_releases_the_lock(self):
        import subprocess
        code = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(ROOT / 'displays')!r})\n"
            "import lifecycle, render\n"
            f"ctx = lifecycle.Context(root=__import__('pathlib').Path({str(self.root)!r}), "
            "require_root=False)\n"
            "with render.build_lock(ctx, 'helm'):\n"
            "    print('held', flush=True)\n"
            "    time.sleep(1.0)\n")
        holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        started = __import__("time").monotonic()
        render.render(self.ctx(build_lock_timeout=10), "helm", warn=lambda t: None)
        self.assertGreater(__import__("time").monotonic() - started, 0.3)  # it really waited

    def test_symlinked_lock_file_is_refused(self):
        displays = self.root / "build" / "displays"
        (displays / ".helm.lock").unlink(missing_ok=True)
        target = Path(self._tmp.name) / "victim"
        target.write_text("keep")
        os.symlink(target, displays / ".helm.lock")
        with self.assertRaises(render.RenderError):
            with self.lock():
                pass
        self.assertEqual(target.read_text(), "keep")

    def test_display_id_is_validated_before_it_becomes_a_file_name(self):
        for bad in ("../x", "a/b", "Helm", ""):
            with self.assertRaises(render.RenderError):
                with self.lock(bad):
                    pass

    def test_no_lock_without_create_when_nothing_was_ever_built(self):
        import shutil
        shutil.rmtree(self.root / "build")
        with self.lock(create=False) as held:
            self.assertFalse(held)
        self.assertFalse((self.root / "build").exists())


class CredentialCheckTests(ServerFlashBase):
    def refused(self, **kw):
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50", **kw)
        self.assertEqual(self.docker.streamed, [])
        return str(caught.exception)

    def test_manifest_records_a_fingerprint_of_the_compiled_in_secrets(self):
        manifest = json.loads((self.project() / "firmware" / "manifest.json").read_text())
        secrets = (self.project_files() / "secrets.yaml").read_bytes()
        self.assertEqual(manifest["secrets_sha256"], firmware.sha256_hex(secrets))
        self.assertNotIn(MQTT_PW, json.dumps(manifest))

    def test_unchanged_credentials_flash_without_force(self):
        self.flash(ota="192.0.2.50")
        self.assertEqual(len(self.docker.streamed), 1)

    def test_rotate_then_flash_is_refused_until_rebuilt_or_forced(self):
        entry = self.stored()["displays"]["helm"]
        entry["ota_password"] = "rotated-ota-password"
        data = self.stored()
        data["displays"]["helm"] = entry
        self.secrets_path.write_text(json.dumps(data))
        text = self.refused()
        self.assertIn("credentials changed since it was built", text)
        self.assertIn("display build helm", text)
        self.assertIn("--force", text)
        self.flash(ota="192.0.2.50", force=True)
        self.assertEqual(self.docker.uploaded, [OTA_BYTES])
        self.docker.streamed.clear()
        self.build()  # rebuilding makes the new firmware flashable without --force
        self.flash(ota="192.0.2.50")

    def test_changed_wifi_is_refused(self):
        self.set_config(None, wifi={"ssid": "other-boat", "password": "another-pass-1"},
                        display_secrets=self.stored()["displays"])
        self.assertIn("credentials changed", self.refused())

    def test_remove_then_add_with_new_credentials_is_refused(self):
        data = self.stored()
        data["displays"]["helm"] = {"mqtt_password": "brand-new-password"}
        self.secrets_path.write_text(json.dumps(data))
        self.assertIn("credentials changed", self.refused())

    def test_previous_is_checked_too_and_explains_the_rollback_risk(self):
        self.docker.ota = b"NEWER-OTA" * 20
        self.build()
        self.docker.streamed.clear()
        data = self.stored()
        data["displays"]["helm"]["mqtt_password"] = "rotated-mqtt-password"
        self.secrets_path.write_text(json.dumps(data))
        text = self.refused(previous=True)
        self.assertIn("rollback firmware", text)
        self.assertIn("revoked or outdated", text)
        self.flash(ota="192.0.2.50", previous=True, force=True)
        self.assertEqual(self.docker.uploaded, [OTA_BYTES])

    def test_firmware_without_a_fingerprint_is_refused_unless_forced(self):
        manifest_path = self.project() / "firmware" / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["secrets_sha256"]
        manifest_path.write_text(json.dumps(manifest))
        self.assertIn("before credentials were tracked", self.refused())
        self.flash(ota="192.0.2.50", force=True)

    def test_credentials_that_cannot_be_rendered_are_refused_with_the_reason(self):
        self.set_config(None, wifi=None, display_secrets=self.stored()["displays"])
        text = self.refused()
        self.assertIn("cannot be rendered", text)
        self.assertIn("Wi-Fi", text)
        self.assertNotIn("Traceback", text)

    def test_missing_project_secrets_do_not_matter_the_project_is_not_used(self):
        (self.project_files() / "secrets.yaml").unlink()  # e.g. after wifi --clear then wifi
        self.flash(ota="192.0.2.50")
        self.assertIn("secrets.yaml", self.docker.config_snapshots[0])

    def test_force_without_renderable_credentials_still_fails_before_the_container(self):
        self.set_config(None, wifi=None, display_secrets=self.stored()["displays"])
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50", force=True)
        self.assertIn("Wi-Fi", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])

    def test_parser_accepts_force(self):
        args = displayctl.build_parser().parse_args(["flash", "helm", "--ota", "192.0.2.2", "--force"])
        self.assertTrue(args.force)


class FlashStagedProjectTests(ServerFlashBase):
    """project/ is writable by the compile container, so flash never mounts it."""

    def rename_display(self):
        def mutate(cfg):
            multipage(cfg)
        self.set_config(mutate, display_secrets=self.stored()["displays"])

    def test_mounted_config_is_a_fresh_private_staging_dir_removed_afterwards(self):
        self.flash(ota="192.0.2.50")
        config = Path(self.docker.config_dirs[0])
        self.assertEqual(config.parent.parent, self.root / "build")
        self.assertTrue(config.parent.name.startswith(".flash-"))
        self.assertEqual(self.docker.config_modes, (0o700, 0o700))
        self.assertFalse(config.parent.exists())
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])
        self.assertNotIn(str(self.project_files()), " ".join(self.docker.streamed[0]))

    def test_staged_project_is_the_rerendered_one_with_current_secrets(self):
        self.flash(ota="192.0.2.50")
        snapshot = self.docker.config_snapshots[0]
        for relative in snapshot:
            self.assertEqual(snapshot[relative], (self.project_files() / relative).read_bytes(), relative)
        self.assertEqual(set(snapshot), {str(p.relative_to(self.project_files()))
                                         for p in self.project_files().rglob("*") if p.is_file()})

    def test_tampering_with_project_does_not_reach_the_mount(self):
        evil = (self.project_files() / "helm.yaml")
        good = evil.read_bytes()
        evil.write_text(good.decode() + "\nexternal_components:\n  - source: github://evil/x\n")
        (self.project_files() / "extra.yaml").write_text("packages: evil")
        self.flash(ota="192.0.2.50")
        snapshot = self.docker.config_snapshots[0]
        self.assertEqual(snapshot["helm.yaml"], good)
        self.assertNotIn("extra.yaml", snapshot)
        self.assertNotIn(b"evil", b"".join(snapshot.values()))
        self.flash(serial="/dev/ttyACM0", **self.seam(*self.fake_serial()))
        self.assertEqual(self.docker.config_snapshots[1]["helm.yaml"], good)

    def test_missing_project_dir_is_irrelevant(self):
        import shutil
        shutil.rmtree(self.project_files())
        self.flash(ota="192.0.2.50")
        self.assertEqual(len(self.docker.streamed), 1)

    def test_configuration_change_since_the_build_is_refused_unless_forced(self):
        self.rename_display()
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50")
        self.assertIn("configuration changed since this firmware was built; run", str(caught.exception))
        self.assertIn("display build helm", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])
        self.flash(ota="192.0.2.50", force=True)
        self.assertEqual(len(self.docker.streamed), 1)
        # the staged project is the re-rendered, current one
        self.assertIn(b"p2_content", self.docker.config_snapshots[0]["helm.yaml"])

    def test_previous_with_a_different_configuration_is_refused_unless_forced(self):
        self.docker.ota = b"NEWER-OTA" * 20
        self.rename_display()
        self.build()
        self.docker.streamed.clear()
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50", previous=True)
        self.assertIn("configuration changed", str(caught.exception))
        self.flash(ota="192.0.2.50", previous=True, force=True)

    def test_manifest_without_a_source_hash_is_refused(self):
        manifest_path = self.project() / "firmware" / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["source_sha256"]
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50")

    def test_staging_dir_is_removed_when_the_upload_fails(self):
        self.docker.upload_status = 1
        with self.assertRaises(render.RenderError):
            self.flash(serial="/dev/ttyACM0", **self.seam(*self.fake_serial()))
        self.assertEqual([p.name for p in (self.root / "build").iterdir()], ["displays"])


class FlashOtaTests(ServerFlashBase):
    def test_ota_uses_host_network_and_the_stored_ota_image(self):
        self.flash(ota="192.0.2.50")
        argv = self.docker.streamed[0]
        self.assertEqual(argv[argv.index("--network") + 1], "host")
        self.assertNotIn("--device", argv[:argv.index(IMAGE)])
        self.assertEqual(argv[argv.index(IMAGE) + 1:],
                         ["upload", "/config/helm.yaml", "--device", "192.0.2.50",
                          "--file", "/fw.bin"])
        self.assertEqual(self.docker.uploaded, [OTA_BYTES])
        # a freshly staged project is mounted read-only; ESPHome's scratch space is tmpfs
        self.assertIn(f"{self.docker.config_dirs[0]}:/config:ro", argv)
        self.assertNotIn(str(self.project_files()), " ".join(argv))
        self.assertIn("--tmpfs", argv)
        self.assertNotIn("firmware", " ".join(a for a in argv if a.startswith("/config")))
        joined = " ".join(argv)
        secrets = json.loads(self.secrets_path.read_text())
        for secret in (secrets["displays"]["helm"]["ota_password"], MQTT_PW, "wifi-pass-123"):
            self.assertNotIn(secret, joined)
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "-e"],
                         ["ESPHOME_DATA_DIR=/tmp/esphome-data"])

    def test_host_validation(self):
        for good in ("192.0.2.50", "helm", "vs-helm.local", "display-1.example.com",
                     "fe80::1", "192.0.2.1", "a" * 63 + ".example"):
            self.assertEqual(firmware.validate_host(good), good)
        self.assertEqual(firmware.validate_host("2001:0DB8:0:0::1"), "2001:db8::1", "the normalised address is returned")
        for bad in ("", "http://192.0.2.50", "192.0.2.50:6053", "host/path", "-oops",
                    "--file=x", "a b", "host\n", "bad_name", "1.2.3", "300.1.1.1.1", "a." + "b" * 64,
                    "/dev/ttyACM0", "COM3", "MQTT", "mqttip", "BOOTSEL", "x" * 254, "ex ample.com",
                    "host;rm", "$(id)", "über.example", "OTA", "Serial", "fe80::1%eth0",
                    "fe80::1%a\nb", "fe80::1%$(id)", "fe80::1%"):
            with self.assertRaises(render.RenderError, msg=bad) as caught:
                firmware.validate_host(bad)
            self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(render.RenderError):
            self.flash(ota="http://192.0.2.50")
        self.assertEqual(self.docker.streamed, [])

    def test_ota_refuses_a_modified_image(self):
        (self.project() / "firmware" / "firmware.ota.bin").write_bytes(b"tampered")
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50")
        self.assertEqual(self.docker.streamed, [])

    def test_exactly_one_target_required(self):
        with self.assertRaises(render.RenderError):
            self.flash()
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50", serial="/dev/ttyACM0")


class FlashCommonTests(ServerFlashBase):
    def test_previous_flashes_firmware_prev(self):
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50", previous=True)
        self.assertIn("no previous firmware", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])
        self.docker.ota = b"NEWER-OTA" * 20
        self.build()
        self.docker.streamed.clear()
        self.flash(ota="192.0.2.50", previous=True)
        self.assertEqual(self.docker.uploaded, [OTA_BYTES])  # the OLD build, not NEWER-OTA
        nodes, links = self.fake_serial()
        self.flash(serial="/dev/ttyACM0", previous=True, **self.seam(nodes, links))
        self.assertEqual(self.docker.uploaded[1], FACTORY_BYTES)

    def test_previous_is_verified_against_its_own_manifest(self):
        self.build()
        (self.project() / "firmware.prev" / "firmware.ota.bin").write_bytes(b"bad")
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50", previous=True)

    def test_missing_firmware_says_run_build_first(self):
        import shutil
        shutil.rmtree(self.project() / "firmware")
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50")
        self.assertIn("display build helm", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])

    def test_never_built_display_says_run_build_first(self):
        shutil_root = self.root / "build"
        import shutil
        shutil.rmtree(shutil_root)
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50")
        self.assertIn("display build helm", str(caught.exception))

    def test_flash_never_pulls_and_needs_the_image_locally(self):
        self.docker.image_present = False
        with self.assertRaises(render.RenderError) as caught:
            self.flash(ota="192.0.2.50")
        self.assertIn("never pulls", str(caught.exception))
        self.assertEqual(self.docker.streamed, [])
        self.docker.image_present = True
        self.flash(ota="192.0.2.50")
        argv = self.docker.streamed[0]
        self.assertEqual(argv[argv.index("--pull") + 1], "never")
        self.assertFalse([a for a in self.docker.captured if a[:2] == ["docker", "pull"]])

    def test_corrupt_manifest_is_an_error(self):
        (self.project() / "firmware" / "manifest.json").write_text("{not json")
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50")
        (self.project() / "firmware" / "manifest.json").write_text('{"files": {}}')
        with self.assertRaises(render.RenderError):
            self.flash(ota="192.0.2.50")


class DeployTests(FirmwareBase):
    """display deploy: one lock, skip-compile retry, firmware.prev bookkeeping, last-flash.json."""

    OTA = "192.0.2.50"

    def setUp(self):
        super().setUp()
        self.lines: dict = {"compile": [], "upload": []}
        self.lock_probes: list = []

    def runner(self, argv, emit):
        kind = "compile" if "compile" in argv else "upload"
        # while the container runs, the same display's lock must be held by the deploy
        try:
            with render.build_lock(self.ctx(build_lock_timeout=0), "helm", notify=lambda t: None):
                self.lock_probes.append((kind, "free"))
        except render.BuildBusy:
            self.lock_probes.append((kind, "held"))
        for line in self.lines[kind]:
            emit(line)
        return self.docker.stream(argv)

    def deploy(self, ota=OTA, serial=None, progress=True, **kw):
        return firmware.deploy(self.ctx(), "helm", ota=ota if not serial else None, serial=serial,
                               progress=progress, run_lines=self.runner, statvfs=vfs_free(50),
                               monotonic=lambda: next(self.clock), now=lambda: NOW,
                               notify=self.messages.append, **kw)

    def fw(self, name):
        return self.project() / name

    def manifest(self, name="firmware"):
        return json.loads((self.fw(name) / "manifest.json").read_text())

    def last(self):
        return json.loads((self.project() / "last-flash.json").read_text())

    def retitle(self, theme):
        """Change the rendered firmware source (a theme) the supported way; "Nav" restores classic."""
        lifecycle.set_theme(self.ctx(), "helm", {"B": "ocean", "C": "daylight", "Again": "high-contrast"}.get(theme, "classic"))

    def stages(self):
        return [m for m in self.messages if m.startswith("STAGE: ")]

    def test_deploy_holds_one_lock_for_build_and_upload(self):
        from unittest import mock
        real = render.build_lock
        entered = []

        def counting(*args, **kw):
            entered.append(1)
            return real(*args, **kw)
        with mock.patch.object(render, "build_lock", counting):
            self.deploy()
        # one acquisition by deploy itself (plus our own probes, which are counted separately)
        self.assertEqual(len(entered) - len(self.lock_probes), 1)
        self.assertEqual(self.lock_probes, [("compile", "held"), ("upload", "held")])
        self.assertEqual(self.stages(), ["STAGE: render", "STAGE: compile", "STAGE: upload", "STAGE: done"])
        compile_argv, upload_argv = self.docker.streamed
        self.assertIn("compile", compile_argv)
        self.assertEqual(upload_argv[upload_argv.index("--device") + 1], self.OTA)
        self.assertEqual(upload_argv[upload_argv.index("--network") + 1], "host")

    def test_progress_lines_only_with_the_flag(self):
        self.deploy(progress=False)
        self.assertEqual(self.stages(), [])

    def test_retry_after_failed_upload_does_not_recompile(self):
        self.docker.upload_status = 1
        self.lines["upload"] = ["ERROR Error communicating with device: Timed out connecting"]
        with self.assertRaises(render.RenderError) as caught:
            self.deploy()
        self.assertFalse((self.project() / "last-flash.json").exists())  # nothing recorded on failure
        self.assertEqual(sum("compile" in a for a in self.docker.streamed), 1)
        self.assertTrue(any("IP address" in hint for hint in caught.exception.hints))
        self.messages.clear()
        self.docker.upload_status = 0
        self.deploy()
        self.assertEqual(sum("compile" in a for a in self.docker.streamed), 1, "no second compile")
        self.assertEqual(len(self.docker.streamed), 3)
        self.assertIn("skipping the compile", " ".join(self.messages))
        self.assertEqual(self.stages(), ["STAGE: render", "STAGE: compile", "STAGE: upload", "STAGE: done"])
        self.assertEqual(self.last()["current"]["target"], self.OTA)

    def test_changed_settings_or_credentials_rebuild(self):
        self.deploy()
        self.retitle("B")
        self.deploy()
        self.assertEqual(sum("compile" in a for a in self.docker.streamed), 2)
        lifecycle.rotate(self.ctx(), "helm")
        self.deploy()
        self.assertEqual(sum("compile" in a for a in self.docker.streamed), 3)

    def test_unflashed_firmware_is_replaced_without_rotating_the_previous_image(self):
        self.deploy()                                   # A flashed
        a_hash = self.manifest()["files"]["firmware.ota.bin"]["sha256"]
        self.retitle("B")
        self.docker.upload_status = 1
        with self.assertRaises(render.RenderError):
            self.deploy()                               # B built, upload failed: B was never flashed
        self.assertEqual(self.manifest("firmware.prev")["files"]["firmware.ota.bin"]["sha256"], a_hash)
        self.docker.upload_status = 0
        self.docker.ota = b"OTA-IMAGE-C" * 100
        self.retitle("C")
        self.deploy()                                   # C replaces B; firmware.prev must still be A
        self.assertEqual(self.manifest("firmware.prev")["files"]["firmware.ota.bin"]["sha256"], a_hash)
        c_hash = self.manifest()["files"]["firmware.ota.bin"]["sha256"]
        self.assertNotEqual(c_hash, a_hash)
        self.assertEqual(self.last()["current"]["image_sha256"], c_hash)
        self.assertEqual(self.last()["previous"]["image_sha256"], a_hash)

    def test_flashed_firmware_rotates_into_previous(self):
        self.docker.ota = b"OTA-A" * 100
        self.deploy()
        a_hash = self.manifest()["files"]["firmware.ota.bin"]["sha256"]
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()
        self.assertEqual(self.manifest("firmware.prev")["files"]["firmware.ota.bin"]["sha256"], a_hash)
        self.assertEqual(self.last()["previous"]["image_sha256"], a_hash)

    def test_missing_last_flash_keeps_the_conservative_rotation(self):
        self.build()
        self.build()                                    # firmware.prev exists, no last-flash.json
        before = self.manifest("firmware.prev")
        self.retitle("B")
        self.deploy()
        self.assertNotEqual(self.manifest("firmware.prev")["source_sha256"], self.manifest()["source_sha256"])
        self.assertIsNotNone(before)

    def test_last_flash_file_is_private_and_has_the_documented_shape(self):
        self.deploy()
        path = self.project() / "last-flash.json"
        self.assertEqual(self.mode(path), 0o600)
        self.assertFalse((self.project() / "last-flash.json.tmp").exists())
        data = self.last()
        self.assertEqual(data["schema"], 1)
        self.assertIsNone(data["previous"])
        cur = data["current"]
        self.assertEqual(cur["method"], "ota")
        self.assertEqual(cur["version"], (ROOT / "VERSION").read_text().strip())
        self.assertEqual(cur["at"], "2026-10-24T12:30:05Z")
        for key in ("image_sha256", "source_sha256", "secrets_sha256"):
            self.assertRegex(cur[key], r"^[0-9a-f]{64}$")
        text = path.read_text()
        for secret in (MQTT_PW, "wifi-pass-123", "boat-wifi", self.stored()["displays"]["helm"]["ota_password"]):
            self.assertNotIn(secret, text)

    def test_last_flash_refuses_a_symlink(self):
        self.build()
        os.symlink("/nonexistent-target", self.project() / "last-flash.json.tmp")
        self.deploy()                                   # the stale temp symlink is replaced, never followed
        self.assertFalse(os.path.islink(self.project() / "last-flash.json"))
        self.assertFalse(os.path.exists("/nonexistent-target"))

    def test_plain_flash_records_last_flash_and_previous_flash_swaps_it(self):
        self.build()
        self.flash(ota=self.OTA)
        a = self.last()["current"]["image_sha256"]
        self.retitle("B")
        self.docker.ota = b"OTA-B" * 100
        self.build()
        self.flash(ota=self.OTA)
        data = self.last()
        self.assertEqual(data["previous"]["image_sha256"], a)
        self.retitle("Nav")                             # restore the settings the old image was built from
        self.flash(ota=self.OTA, previous=True)
        data = self.last()
        self.assertEqual(data["current"]["image_sha256"], a)

    def test_restore_config_then_flash_previous_rolls_back_without_force(self):
        """Rollback = restore the settings, then flash --previous: the render is deterministic."""
        cfg_path = self.root / "config" / "displays.json"
        self.deploy()                                            # A, built from the original settings
        a = self.last()["current"]["image_sha256"]
        rev = editor.revision_of(cfg_path.read_text())
        pages = json.loads(cfg_path.read_text())["displays"]["helm"]["pages"]
        result = editor.set_pages(self.ctx(), "helm", rev, json.dumps({"pages": pages, "theme": "ocean"}))
        self.docker.ota = b"OTA-B" * 100
        self.deploy()                                            # B, built from the edited settings
        with self.assertRaises(render.RenderError) as caught:    # settings differ now: refused
            self.flash(ota=self.OTA, previous=True)
        self.assertIn("configuration changed", str(caught.exception))
        shown = editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]
        self.assertIs(shown["firmware"]["rollback_possible"], False, "offered only once the settings match")
        editor.restore_config(self.ctx(), result["backup"], result["revision"])
        shown = editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]
        self.assertIs(shown["firmware"]["rollback_possible"], True, "restoring the matching settings enables it")
        self.flash(ota=self.OTA, previous=True)                  # no --force needed
        self.assertEqual(self.docker.uploaded[-1], OTA_BYTES)
        self.assertEqual(self.last()["current"]["image_sha256"], a)

    def test_rollback_possible_follows_the_recorded_previous_image(self):
        def possible():
            return editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]["firmware"]["rollback_possible"]
        self.deploy()
        self.assertFalse(possible())
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()
        self.assertFalse(possible(), "firmware.prev was built from other settings: a rollback would be refused")
        lifecycle.set_theme(self.ctx(), "helm", "classic")
        self.assertTrue(possible(), "the settings it was built from are back")
        self.flash(ota=self.OTA, previous=True)                  # device now runs A again
        self.assertFalse(possible())                             # firmware.prev IS the running image

    def test_rollback_is_not_offered_after_the_credentials_changed(self):
        def possible():
            return editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]["firmware"]["rollback_possible"]
        self.deploy()
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()
        lifecycle.set_theme(self.ctx(), "helm", "classic")
        self.assertTrue(possible())
        lifecycle.rotate(self.ctx(), "helm")
        self.assertFalse(possible(), "flash --previous would refuse: the credentials changed")
        with self.assertRaises(render.RenderError):
            self.flash(ota=self.OTA, previous=True)

    def test_redactor_covers_the_secrets_yaml_spelling_of_non_ascii_values(self):
        ssid = "Caf\u00e9 \U0001F600"
        redact = firmware.make_redactor([ssid])
        self.assertEqual(render.yq(ssid)[1:-1], "Caf\\u00E9 \\U0001F600")
        for text in (ssid, render.yq(ssid)[1:-1], render.yq(ssid), json.dumps(ssid)[1:-1]):
            self.assertNotIn("Caf", redact(f"wifi_ssid: {text} x"), text)

    def _firmware_hash(self, name):
        return self.manifest(name)["files"]["firmware.ota.bin"]["sha256"]

    def test_firmware_prev_survives_a_missing_firmware_directory(self):
        import shutil
        self.deploy()                                   # A
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()                                   # B (prev = A)
        a = self._firmware_hash("firmware.prev")
        shutil.rmtree(self.fw("firmware"))              # firmware/ lost
        self.docker.ota = b"OTA-C" * 100
        self.retitle("C")
        self.deploy()
        self.assertEqual(self._firmware_hash("firmware.prev"), a, "the previous image is kept: nothing to rotate")
        # even when a rotation is requested, an absent firmware/ must not wipe firmware.prev
        shutil.rmtree(self.fw("firmware"))
        from unittest import mock
        self.docker.ota = b"OTA-D" * 100
        self.retitle("Again")
        with mock.patch.object(firmware, "_plan_build", return_value=(False, True)):
            self.deploy()
        self.assertEqual(self._firmware_hash("firmware.prev"), a)

    def test_firmware_prev_survives_a_corrupt_firmware_manifest(self):
        self.deploy()
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()
        a = self._firmware_hash("firmware.prev")
        (self.fw("firmware") / "manifest.json").write_text("{not json")
        self.docker.ota = b"OTA-C" * 100
        self.retitle("C")
        self.deploy()
        self.assertEqual(self._firmware_hash("firmware.prev"), a, "an unreadable firmware/ is not rotated over firmware.prev")

    def test_a_failed_last_flash_write_removes_the_stale_record(self):
        from unittest import mock
        self.deploy()
        self.assertTrue((self.project() / "last-flash.json").exists())
        real = firmware.mqtt_auth._write_new

        def failing(name, *args, **kw):
            if name == "last-flash.json.tmp":
                raise OSError(5, "Input/output error")
            return real(name, *args, **kw)
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        with mock.patch.object(firmware.mqtt_auth, "_write_new", failing):
            self.deploy()
        self.assertFalse((self.project() / "last-flash.json").exists(), "a stale record would name the wrong image")
        self.assertTrue(any("last-flash.json could not be written" in m for m in self.messages))
        self.deploy()                                    # the next deploy starts clean and records again
        self.assertEqual(self.last()["current"]["target"], self.OTA)

    def test_show_reports_the_last_ota_target_and_credential_changes(self):
        self.deploy(ota="boat-helm.local")
        flash = editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]["last_flash"]
        self.assertEqual(flash["ota_target"], "boat-helm.local")
        self.assertIs(flash["credentials_changed"], False)
        self.assertIs(flash["matches_settings"], True)
        lifecycle.rotate(self.ctx(), "helm")
        flash = editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]["last_flash"]
        self.assertIs(flash["credentials_changed"], True)
        self.assertIs(flash["matches_settings"], False)

    def test_after_a_rollback_the_screen_matches_the_restored_settings(self):
        self.deploy()
        self.docker.ota = b"OTA-B" * 100
        self.retitle("B")
        self.deploy()
        def matches():
            return editor.show(self.ctx(runner=self.docker.capture), "helm")["readiness"]["last_flash"]["matches_settings"]
        self.assertTrue(matches())
        lifecycle.set_theme(self.ctx(), "helm", "classic")
        self.assertFalse(matches())
        self.flash(ota=self.OTA, previous=True)
        self.assertTrue(matches(), "firmware/ is stale now but the screen runs the restored settings")

    def test_failed_plain_flash_records_nothing(self):
        self.build()
        self.docker.upload_status = 1
        with self.assertRaises(render.RenderError):
            self.flash(ota=self.OTA)
        self.assertFalse((self.project() / "last-flash.json").exists())

    def test_same_image_again_keeps_previous(self):
        self.deploy()
        self.deploy()
        self.assertIsNone(self.last()["previous"])

    def test_output_is_redacted_of_every_secret(self):
        ota_pw = self.stored()["displays"]["helm"].get("ota_password")
        self.deploy()                                   # generates the OTA password
        ota_pw = self.stored()["displays"]["helm"]["ota_password"]
        self.retitle("Again")
        secrets = ["boat-wifi", "wifi-pass-123", MQTT_PW, ota_pw]
        self.lines["compile"] = [f"INFO using {v}" for v in secrets] + ["plain line", f'"{secrets[1]}"']
        self.lines["upload"] = [f"OTA password {ota_pw} rejected"]
        self.messages.clear()
        self.deploy()
        text = "\n".join(self.messages)
        for secret in secrets:
            self.assertNotIn(secret, text)
        self.assertIn("INFO using [redacted]", text)
        self.assertIn("plain line", text)

    def test_redactor_covers_other_spellings(self):
        redact = firmware.make_redactor(["pa ss\"w'ord", "", "x/y z"])
        for text in ("pa ss\"w'ord", 'pa ss\\"w\'ord', "x%2Fy%20z", "x/y z"):
            self.assertEqual(redact(f"a {text} b"), "a [redacted] b", text)

    def test_known_failures_print_to_fix_lines(self):
        self.docker.upload_status = 1
        self.lines["upload"] = ["ERROR Authentication invalid. Is the password correct?"]
        with self.assertRaises(render.RenderError) as caught:
            self.deploy()
        fixes = caught.exception.hints
        self.assertEqual(len(fixes), 1)
        self.assertIn("over USB", fixes[0])
        self.assertIn("sudo vesselstackctl display deploy helm --serial /dev/serial/by-id/", fixes[0])

    def test_to_fix_line_follows_the_error_line(self):
        """The Control Panel takes the remedy that comes after the last error line."""
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock

        def failing(ctx, args):
            error = render.RenderError("the upload failed (exit status 1).")
            error.hints = ["Check the cable.", "Try again."]
            raise error
        merged = io.StringIO()
        args = displayctl.build_parser().parse_args(["deploy", "helm", "--ota", self.OTA, "--root", str(self.root),
                                                     "--allow-non-root"])
        with mock.patch.object(displayctl, "cmd_deploy_action", failing), \
                redirect_stdout(merged), redirect_stderr(merged):
            code = displayctl.run_render(args, failing)
        self.assertEqual(code, 1)
        self.assertEqual(merged.getvalue().splitlines(),
                         ["error: the upload failed (exit status 1).", "To fix: Check the cable. Try again."])

    def test_hints_for_each_known_failure(self):
        h = firmware.fix_hints
        self.assertIn("disk", h("not enough free disk space on /var", "", "ota", "helm")[0])
        self.assertIn("Docker", h("docker is not installed or not on PATH", "", "ota", "helm")[0])
        self.assertIn("image", h("x is not present locally", "", "ota", "helm")[0])
        self.assertIn("no room", h("the upload failed (exit status 2)", "Not enough space", "ota", "helm")[0])
        self.assertIn(".local", h("the upload failed (exit status 2)", "timed out", "ota", "helm")[0])
        self.assertIn("USB cable", h("the upload failed (exit status 2)", "", "serial", "helm")[0])
        self.assertIn("Wi-Fi", h("no Wi-Fi credentials are stored", "", "ota", "helm")[0])
        self.assertIn("running", h("another build/flash for helm is running", "", "ota", "helm")[0])
        self.assertEqual(h("some unrelated failure", "", "ota", "helm"), [])
        # generic advice in the exception text must not be mistaken for an authentication failure
        generic = ("the upload failed (exit status 1). Check that the display is online. After 'display rotate' "
                   "the project carries a new OTA password that the device does not know yet")
        self.assertNotIn("credentials differ", " ".join(h(generic, "Timed out", "ota", "helm")))

    def test_missing_image_does_not_skip_the_compile(self):
        self.deploy()
        self.docker.image_present = False
        self.docker.upload_status = 1  # the compile (which pulls) runs; the fake upload then fails
        with self.assertRaises(render.RenderError):
            self.deploy()
        self.assertEqual(sum("compile" in a for a in self.docker.streamed), 2)

    def test_validation_and_options(self):
        with self.assertRaises(render.RenderError) as caught:
            self.deploy(ota="http://x")
        self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(render.RenderError):
            firmware.deploy(self.ctx(), "helm", run_lines=self.runner)
        self.assertEqual(self.docker.streamed, [])

    def test_serial_deploy_flashes_the_factory_image_over_usb(self):
        nodes, links = self.fake_serial()
        seam = self.seam(nodes, links)
        self.deploy(serial="/dev/ttyACM0", **seam)
        upload = self.docker.streamed[-1]
        self.assertIn("--device", upload)
        self.assertEqual(self.docker.uploaded[-1], FACTORY_BYTES)
        self.assertEqual(self.last()["current"]["method"], "serial")

    def test_flash_progress_prints_stages_redacts_and_hints(self):
        self.build()
        ota_pw = self.stored()["displays"]["helm"]["ota_password"]
        self.lines["upload"] = [f"password {ota_pw} for boat-wifi"]
        self.messages.clear()
        firmware.flash(self.ctx(), "helm", ota=self.OTA, progress=True, run_lines=self.runner)
        self.assertEqual(self.messages[0], "STAGE: upload")
        self.assertEqual(self.messages[-1], "STAGE: done")
        self.assertIn("password [redacted] for [redacted]", self.messages)
        self.assertNotIn(ota_pw, "\n".join(self.messages))
        self.assertEqual(self.lock_probes, [("upload", "held")])
        self.docker.upload_status = 1
        self.lines["upload"] = ["Timed out connecting"]
        with self.assertRaises(render.RenderError) as caught:
            firmware.flash(self.ctx(), "helm", ota=self.OTA, progress=True, run_lines=self.runner)
        self.assertTrue(caught.exception.hints)
        # without --progress the plain flash is unchanged: no hints, no stages
        with self.assertRaises(render.RenderError) as plain:
            self.flash(ota=self.OTA)
        self.assertFalse(hasattr(plain.exception, "hints"))

    def test_default_line_runner_splits_lines_and_merges_stderr(self):
        got: list = []
        code = firmware.default_line_runner(
            [sys.executable, "-c", "import sys; print('a\\rb'); print('err', file=sys.stderr); sys.exit(3)"],
            got.append)
        self.assertEqual(code, 3)
        self.assertEqual(sorted(got), ["a", "b", "err"])

    def test_command_line(self):
        parser = displayctl.build_parser()
        args = parser.parse_args(["deploy", "helm", "--ota", "192.0.2.2", "--progress"])
        self.assertEqual((args.ota, args.serial, args.progress), ("192.0.2.2", None, True))
        with self.assertRaises(SystemExit):
            parser.parse_args(["deploy", "helm"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["deploy", "helm", "--ota", "h", "--serial", "/dev/ttyACM0"])


class HostileTextTests(FirmwareBase):
    """Every free-text set-pages field reaches the ESPHome YAML only through validation and lit()/yq()."""

    HOSTILE = ["!lambda x", "${x}", "{{ 7*7 }}", '"; system("id")', "a\nb", "$(id)", "<% x %>",
               "x' }, y: {", "q\\\"z", "${x}\n${y}", '\u202e"x', "%s%n"]

    def _try(self, text):
        cfg = json.loads((self.root / "config" / "displays.json").read_text())
        rev = editor.revision_of((self.root / "config" / "displays.json").read_text())
        pages = cfg["displays"]["helm"]["pages"]
        pages[0]["title"] = text
        pages[0]["items"][0] = "hostile_item"
        payload = {"pages": pages, "new_instruments": {"hostile_item": {
            "path": "navigation.hostile", "label": text, "unit": text[:8], "convert": "none", "precision": 1,
            "stale_after_s": 10}}}
        editor.set_pages(self.ctx(), "helm", rev, json.dumps(payload))

    def test_hostile_strings_are_rejected_or_rendered_escaped(self):
        rendered_cases = 0
        for text in self.HOSTILE:
            with self.subTest(text=text):
                original = (self.root / "config" / "displays.json").read_text()
                try:
                    self._try(text)
                except editor.EditError:
                    continue                            # rejected by validation: also fine
                files = self.collect().files
                rendered_cases += 1
                for name, data in files.items():
                    if not name.endswith((".yaml", ".yml", ".h", ".cpp")):
                        continue                        # fonts and other binary assets
                    body = data.decode("utf-8")
                    for wrapped in (render.lit(text), render.yq(text)):
                        body = body.replace(wrapped, "")
                    self.assertNotIn(text, body, f"{name}: raw text outside lit()/yq()")
                    for line in body.splitlines():
                        self.assertNotIn("system(", line, name)
                        self.assertNotRegex(line, r"!lambda\s+x\b", name)
                device = files["helm/helm.yaml"].decode()
                self.assertIn(render.lit(text[:8]) if len(text) > 16 else render.lit(text), device,
                              "the text is present, escaped, as a literal")
                (self.root / "config" / "displays.json").write_text(original)
        self.assertGreater(rendered_cases, 0, "at least the plain-looking strings are accepted and rendered")


class CommandLineTests(FirmwareBase):
    def test_parser_requires_one_flash_target(self):
        parser = displayctl.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["flash", "helm"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["flash", "helm", "--serial", "/dev/ttyACM0", "--ota", "h"])
        args = parser.parse_args(["flash", "helm", "--ota", "192.0.2.2", "--previous"])
        self.assertEqual((args.ota, args.serial, args.previous), ("192.0.2.2", None, True))
        self.assertEqual(parser.parse_args(["build", "helm"]).id, "helm")

    def test_exit_codes_for_usage_errors(self):
        import io
        from contextlib import redirect_stderr
        err = io.StringIO()
        with redirect_stderr(err):
            code = displayctl.main(["flash", "helm", "--ota", "http://x", "--root", str(self.root),
                                    "--allow-non-root"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
