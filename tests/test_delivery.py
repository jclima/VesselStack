"""Release asset and non-mutating deployment tests."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deliver", ROOT / "scripts/deliver.py")
deliver = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(deliver)


class Fixture:
    version = "0.7.0"

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="vesselstack-delivery-")
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Tests")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "VERSION").write_text(self.version + "\n")
        (self.repo / "install.sh").write_text("#!/bin/sh\necho install\n")
        (self.repo / "install.sh").chmod(0o755)
        scripts = self.repo / "scripts"
        scripts.mkdir()
        installer = scripts / "get-vesselstack.sh"
        installer.write_text('#!/bin/sh\nDEFAULT_VERSION="0.7.0"\nexit 0\n')
        installer.chmod(0o755)
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.directory = Path(self.tmp.name) / "assets"
        self.directory.mkdir()
        self.write_assets()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True)

    def write_assets(self, mutate=None, installer=None):
        raw = subprocess.check_output(
            [
                "git",
                "archive",
                "--format=tar",
                f"--prefix=vesselstack-{self.version}/",
                self.commit,
            ],
            cwd=self.repo,
        )
        members = []
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source:
            for member in source:
                members.append(
                    (
                        member,
                        None if member.isdir() else source.extractfile(member).read(),
                    )
                )
        if mutate:
            mutate(members)
        stamp = self.git("show", "-s", "--format=%cI", self.commit).strip()
        for name, body in (
            (f"vesselstack-{self.version}/COMMIT", (self.commit + "\n").encode()),
            (
                f"vesselstack-{self.version}/BUILD_INFO",
                f"version={self.version}\ncommit={self.commit}\ncommit_time={stamp}\n".encode(),
            ),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            info.mode = 0o644
            members.append((info, body))
        archive = self.directory / f"vesselstack-{self.version}.tar.gz"
        with tarfile.open(archive, "w:gz") as target:
            for member, body in members:
                target.addfile(member, None if body is None else io.BytesIO(body))
        installer_path = self.directory / "get-vesselstack.sh"
        installer_path.write_bytes(
            installer
            if installer is not None
            else (self.repo / "scripts/get-vesselstack.sh").read_bytes()
        )
        self.sidecar(archive)
        self.sidecar(installer_path)

    @staticmethod
    def sidecar(path):
        path.with_name(path.name + ".sha256").write_text(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
        )

    def close(self):
        self.tmp.cleanup()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.env = {"GIT_DIR": str(self.f.repo / ".git")}

    def tearDown(self):
        self.f.close()

    def check(self):
        with patch.dict(os.environ, self.env, clear=False):
            deliver.verify_assets(self.f.directory, self.f.version, self.f.commit)

    def test_verify_assets_happy_path(self):
        self.check()

    def test_rehashed_installer_still_fails_source_check(self):
        installer = self.f.directory / "get-vesselstack.sh"
        installer.write_bytes(b"altered\n")
        self.f.sidecar(installer)
        with self.assertRaises(deliver.DeliveryError):
            self.check()

    def test_content_mode_and_metadata_changes_fail(self):
        def content(items):
            for i, (member, body) in enumerate(items):
                if member.name.endswith("VERSION"):
                    items[i] = (member, b"0.7.1\n")
                    return

        def mode(items):
            for member, _ in items:
                if member.name.endswith("install.sh"):
                    member.mode = 0o644
                    return

        def metadata(items):
            info = tarfile.TarInfo(f"vesselstack-{self.f.version}/BUILD_INFO")
            info.size = 5
            info.mode = 0o644
            items.append((info, b"wrong"))

        for mutate in (content, mode, metadata):
            with self.subTest(mutate=mutate.__name__):
                self.f.write_assets(mutate=mutate)
                with self.assertRaises(deliver.DeliveryError):
                    self.check()

    def test_bad_checksum_filename_and_link_or_traversal_fail(self):
        sidecar = self.f.directory / "vesselstack-0.7.0.tar.gz.sha256"
        sidecar.write_text(sidecar.read_text().replace(sidecar.stem, "other.tar.gz"))
        with self.assertRaises(deliver.DeliveryError):
            self.check()

        for kind in ("traversal", "link"):

            def unsafe(items, kind=kind):
                name = (
                    f"vesselstack-{self.f.version}/../escape"
                    if kind == "traversal"
                    else f"vesselstack-{self.f.version}/link"
                )
                info = tarfile.TarInfo(name)
                if kind == "link":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "VERSION"
                    items.append((info, None))
                else:
                    info.size = 1
                    items.append((info, b"x"))

            self.f.write_assets(mutate=unsafe)
            with self.subTest(kind=kind), self.assertRaises(deliver.DeliveryError):
                self.check()

    def test_preview_uses_verify_assets_and_never_ssh(self):
        with (
            patch.object(deliver, "trusted_tag", return_value="a" * 40),
            patch.object(deliver, "fetch_release"),
            patch.object(
                deliver, "verify_assets", return_value=(None, None)
            ) as verify_assets,
            patch.object(deliver, "require_published"),
            patch.object(deliver, "run") as run,
        ):
            deliver.deploy("v0.7.0", "pi.example", apply=False)
        verify_assets.assert_called_once()
        self.assertFalse(
            any(
                c.args and c.args[0] and c.args[0][0] == "ssh"
                for c in run.call_args_list
            )
        )

    def test_apply_delegates_verified_archive_without_ssh_in_controller(self):
        transmitted = []
        remote = types.ModuleType("deliver_remote")
        remote.apply_update = lambda host, version, payload: transmitted.append(
            (host, version, payload)
        )

        def copy_assets(_version, directory):
            for asset in self.f.directory.iterdir():
                (directory / asset.name).write_bytes(asset.read_bytes())

        with (
            patch.dict(sys.modules, {"deliver_remote": remote}),
            patch.dict(os.environ, self.env, clear=False),
            patch.object(deliver, "trusted_tag", return_value=self.f.commit),
            patch.object(deliver, "require_published"),
            patch.object(deliver, "fetch_release", side_effect=copy_assets),
        ):
            deliver.deploy("v0.7.0", "pi.example", apply=True)

        self.assertEqual(len(transmitted), 1)
        host, version, payload = transmitted[0]
        self.assertEqual((host, version), ("pi.example", "0.7.0"))
        entries = deliver.archive_entries(payload)
        self.assertIn("vesselstack-0.7.0/COMMIT", entries)
        self.assertEqual(
            entries["vesselstack-0.7.0/COMMIT"]["data"].decode().strip(), self.f.commit
        )

    def test_refuse_draft_prerelease_and_hostile_host(self):
        for state in (
            {"tagName": "v0.7.0", "isDraft": True, "isPrerelease": False},
            {"tagName": "v0.7.0", "isDraft": False, "isPrerelease": True},
        ):
            with (
                patch.object(deliver, "out", return_value=json.dumps(state)),
                self.assertRaises(deliver.DeliveryError),
            ):
                deliver.require_published("v0.7.0")
        with (
            patch.object(deliver, "require_published") as published,
            self.assertRaises(deliver.DeliveryError),
        ):
            deliver.deploy("v0.7.0", "pi.example;unexpected", apply=False)
        published.assert_not_called()

    def test_replacement_matching_pair_builds_before_and_after_maps(self):
        entries = {"VERSION": {"kind": "file", "mode": 0o644, "data": b"0.15.0\n"}}
        with (
            patch.object(deliver, "out", side_effect=["0.15.0", "0.15.0"]),
            patch.object(deliver, "run"),
            patch.object(deliver, "archive_tree", return_value=entries),
            patch.object(
                deliver,
                "replacement_digest_map",
                side_effect=[{"VERSION": "a"}, {"VERSION": "b"}],
            ),
        ):
            before, after, target = deliver.verify_replacement_candidate(
                "v0.15.0",
                deliver.REPLACEMENT_TARGET,
                {"vesselstack-0.15.0/VERSION": entries["VERSION"]},
            )
        self.assertEqual((before, after), ({"VERSION": "a"}, {"VERSION": "b"}))
        self.assertIn("vesselstack-0.15.0/VERSION", target)

    def test_replacement_rejects_wrong_source_sha_or_target(self):
        for version, commit, candidate in (
            ("v0.15.0", "0" * 40, deliver.REPLACEMENT_OLD),
            ("v0.15.0", deliver.REPLACEMENT_TARGET, "f" * 40),
            ("v0.14.1", deliver.REPLACEMENT_TARGET, deliver.REPLACEMENT_OLD),
        ):
            with (
                self.subTest(version=version, commit=commit, candidate=candidate),
                self.assertRaises(deliver.DeliveryError),
            ):
                deliver.verify_replacement_candidate(version, commit, {})

    def test_replacement_preview_does_not_import_or_call_remote(self):
        with (
            patch.object(deliver, "require_published"),
            patch.object(
                deliver, "trusted_tag", return_value=deliver.REPLACEMENT_TARGET
            ),
            patch.object(deliver, "fetch_release"),
            patch.object(deliver, "verify_assets", return_value=(None, {})),
            patch.object(
                deliver, "verify_replacement_candidate", return_value=({}, {}, {})
            ),
            patch.dict(sys.modules, {"deliver_remote": None}),
        ):
            deliver.deploy(
                "v0.15.0", "pi.example", replace_candidate=deliver.REPLACEMENT_OLD
            )

    def test_replacement_check_and_apply_dispatch(self):
        calls = []
        remote = types.ModuleType("deliver_remote")
        remote.replace_candidate = lambda *args: calls.append(args)
        with (
            patch.object(deliver, "require_published"),
            patch.object(
                deliver, "trusted_tag", return_value=deliver.REPLACEMENT_TARGET
            ),
            patch.object(deliver, "fetch_release"),
            patch.object(deliver, "verify_assets", return_value=(None, {})),
            patch.object(
                deliver,
                "verify_replacement_candidate",
                return_value=({"a": "b"}, {"a": "c"}, {}),
            ),
            patch.dict(sys.modules, {"deliver_remote": remote}),
        ):
            deliver.deploy(
                "v0.15.0",
                "pi.example",
                replace_candidate=deliver.REPLACEMENT_OLD,
                check_host=True,
            )
            deliver.deploy(
                "v0.15.0",
                "pi.example",
                replace_candidate=deliver.REPLACEMENT_OLD,
                apply=True,
            )
        self.assertEqual(calls[0], ("pi.example", {"a": "b"}, {"a": "c"}, None))
        self.assertEqual(calls[1][0:3], ("pi.example", {"a": "b"}, {"a": "c"}))
        self.assertIsInstance(calls[1][3], bytes)

    def test_replacement_conflicting_flags_and_check_host_do_not_call_remote(self):
        with self.assertRaises(deliver.DeliveryError):
            deliver.deploy(
                "v0.15.0",
                "pi.example",
                apply=True,
                check_host=True,
                replace_candidate=deliver.REPLACEMENT_OLD,
            )
        with (
            patch.object(deliver, "require_published"),
            patch.object(
                deliver, "trusted_tag", return_value=deliver.REPLACEMENT_TARGET
            ),
            patch.object(deliver, "fetch_release"),
            patch.object(deliver, "verify_assets", return_value=(None, {})),
            patch.object(
                deliver, "verify_replacement_candidate", return_value=({}, {}, {})
            ),
            patch.dict(sys.modules, {"deliver_remote": None}),
        ):
            deliver.deploy(
                "v0.15.0", "pi.example", replace_candidate=deliver.REPLACEMENT_OLD
            )


if __name__ == "__main__":
    unittest.main()
