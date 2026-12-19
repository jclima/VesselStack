import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts/lib/resolve-offline-image.py"
SPEC = importlib.util.spec_from_file_location("resolve_offline_image", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


IMAGE = "ghcr.io/vesselstack/gateway:1.2.3@sha256:" + "a" * 64
CONFIG = "sha256:" + "b" * 64


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, "")


class OfflineImageResolutionTests(unittest.TestCase):
    def pins(self, platform="linux/arm64"):
        return {IMAGE: {platform: CONFIG}}

    def docker(self, *args):
        if args[:2] == ("version", "--format"):
            return completed("linux/arm64/v8\n")
        ref = args[-1]
        if ref == CONFIG:
            return completed(json.dumps({"Id": CONFIG, "Os": "linux", "Architecture": "arm64"}))
        if ref == IMAGE:
            return completed(json.dumps({"Id": CONFIG, "Os": "linux", "Architecture": "arm64", "RepoDigests": [IMAGE.split(':1.2.3@')[0] + '@' + IMAGE.rsplit('@', 1)[1]]}))
        return completed(returncode=1)

    def resolve(self, image=IMAGE, platform=None, pins=None, docker=None):
        with patch.object(MODULE, "_load_pins", return_value=self.pins() if pins is None else pins), patch.object(
            MODULE, "_run", side_effect=self.docker if docker is None else docker
        ):
            return MODULE.resolve(image, platform)

    def test_resolves_exact_config_and_normalises_arm64_v8(self):
        self.assertEqual(self.resolve(), IMAGE)

    def test_wrong_config_id_is_rejected(self):
        wrong = "sha256:" + "c" * 64

        def docker(*args):
            result = self.docker(*args)
            if args[-1] == IMAGE:
                return completed(returncode=1)
            if args[-1] == CONFIG:
                result.stdout = json.dumps({"Id": wrong, "Os": "linux", "Architecture": "arm64"})
            return result

        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(docker=docker)

    def test_wrong_platform_is_rejected(self):
        def docker(*args):
            result = self.docker(*args)
            if args[-1] == IMAGE:
                return completed(returncode=1)
            if args[-1] == CONFIG:
                result.stdout = json.dumps({"Id": CONFIG, "Os": "linux", "Architecture": "amd64"})
            return result

        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(docker=docker)

    def test_divergent_canonical_identity_is_rejected(self):
        wrong = "sha256:" + "c" * 64

        def docker(*args):
            result = self.docker(*args)
            if args[-1] == IMAGE:
                result.stdout = json.dumps({"Id": wrong, "Os": "linux", "Architecture": "arm64"})
            return result

        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(docker=docker)

    def test_containerd_canonical_index_id_does_not_require_config_lookup(self):
        index_id = IMAGE.rsplit("@", 1)[1]

        def docker(*args):
            result = self.docker(*args)
            if args[-1] == IMAGE:
                result.stdout = json.dumps({
                    "Id": index_id,
                    "Os": "linux",
                    "Architecture": "arm64",
                    "RepoDigests": [IMAGE.split(':1.2.3@')[0] + '@' + IMAGE.rsplit('@', 1)[1]],
                })
            elif args[-1] == CONFIG:
                return completed(returncode=1)
            return result

        pins = self.pins()
        self.assertEqual(self.resolve(pins=pins, docker=docker), IMAGE)

    def test_docker29_untagged_index_fallback_requires_descriptor_binding(self):
        index_id = IMAGE.rsplit("@", 1)[1]

        def docker(*args):
            if args[:2] == ("version", "--format"):
                return completed("linux/arm64/v8\n")
            if args[-1] in {IMAGE, CONFIG}:
                return completed(returncode=1)
            if args[-1] == index_id:
                return completed(json.dumps({
                    "Id": index_id,
                    "Os": "linux",
                    "Architecture": "arm64",
                    "Descriptor": {
                        "digest": index_id,
                        "mediaType": "application/vnd.oci.image.index.v1+json",
                    },
                    "RepoTags": [],
                    "RepoDigests": None,
                }))
            return completed(returncode=1)

        self.assertEqual(self.resolve(docker=docker), index_id)

    def test_untagged_index_fallback_rejects_descriptor_or_platform_metadata(self):
        index_id = IMAGE.rsplit("@", 1)[1]
        cases = [
            {"Descriptor": {"digest": index_id}},
            {"Descriptor": {"digest": CONFIG, "mediaType": "application/vnd.oci.image.index.v1+json"}},
            {"Descriptor": {"digest": index_id, "mediaType": "application/json"}},
            {"Descriptor": {"digest": index_id, "mediaType": "application/vnd.oci.image.index.v1+json"}, "Architecture": "amd64"},
            {"Descriptor": {"digest": index_id, "mediaType": "application/vnd.oci.image.index.v1+json"}, "RepoTags": [IMAGE]},
            {"Descriptor": {"digest": index_id, "mediaType": "application/vnd.oci.image.index.v1+json"}, "RepoDigests": [IMAGE]},
        ]
        for extra in cases:
            def docker(*args, extra=extra):
                if args[:2] == ("version", "--format"):
                    return completed("linux/arm64/v8\n")
                if args[-1] in {IMAGE, CONFIG}:
                    return completed(returncode=1)
                if args[-1] == index_id:
                    metadata = {"Id": index_id, "Os": "linux", "Architecture": "arm64", "RepoTags": [], "RepoDigests": None}
                    metadata.update(extra)
                    return completed(json.dumps(metadata))
                return completed(returncode=1)
            with self.assertRaises(MODULE.ResolutionError):
                self.resolve(docker=docker)

    def test_canonical_wrong_repo_digest_is_rejected(self):
        def docker(*args):
            result = self.docker(*args)
            if args[-1] == IMAGE:
                result.stdout = json.dumps({
                    "Id": CONFIG,
                    "Os": "linux",
                    "Architecture": "arm64",
                    "RepoDigests": ["docker.io/other/image@" + IMAGE.rsplit('@', 1)[1]],
                })
            return result

        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(docker=docker)

    def test_unknown_pin_and_tag_fallback_are_rejected(self):
        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(image="ghcr.io/vesselstack/gateway:latest")
        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(image=IMAGE.replace("a" * 64, "d" * 64))

    def test_unsupported_platform_is_rejected(self):
        with self.assertRaises(MODULE.ResolutionError):
            self.resolve(platform="linux/386")


if __name__ == "__main__":
    unittest.main()
