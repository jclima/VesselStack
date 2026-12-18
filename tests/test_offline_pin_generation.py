import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("refresh_offline_pins", ROOT / "scripts/refresh-offline-pins.py")
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class OfflinePinGenerationTests(unittest.TestCase):
    def make_index(self, descriptors):
        raw = json.dumps({"schemaVersion": 2, "manifests": descriptors}, separators=(",", ":")).encode()
        return raw, sha(raw)

    def descriptor(self, digest, architecture, variant=None):
        platform = {"os": "linux", "architecture": architecture}
        if variant is not None:
            platform["variant"] = variant
        return {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": digest, "platform": platform}

    def test_tampered_raw_index_is_rejected(self):
        raw, _ = self.make_index([])
        with patch.object(MODULE, "raw_manifest", return_value=raw), self.assertRaises(SystemExit) as caught:
            MODULE.platform_config("example/image:1@sha256:" + "a" * 64, "sha256:" + "b" * 64, "arm64", "v8")
        self.assertIn("raw index digest changed", str(caught.exception))

    def test_child_digest_mismatch_is_rejected(self):
        child = b'{"config":{"digest":"sha256:' + b"c" * 64 + b'"}}'
        child_digest = "sha256:" + "d" * 64
        index, pinned = self.make_index([self.descriptor(child_digest, "arm64", "v8")])
        with patch.object(MODULE, "raw_manifest", side_effect=[index, child]), self.assertRaises(SystemExit) as caught:
            MODULE.platform_config("example/image:1@" + pinned, pinned, "arm64", "v8")
        self.assertIn("raw child digest changed", str(caught.exception))

    def test_platform_ambiguity_is_rejected(self):
        index, pinned = self.make_index([
            self.descriptor("sha256:" + "a" * 64, "arm64", "v8"),
            self.descriptor("sha256:" + "b" * 64, "arm64", "v8"),
        ])
        with patch.object(MODULE, "raw_manifest", return_value=index), self.assertRaises(SystemExit) as caught:
            MODULE.platform_config("example/image:1@" + pinned, pinned, "arm64", "v8")
        self.assertIn("has 2 arm64/v8 descriptors", str(caught.exception))

    def test_success_returns_platform_config_digest(self):
        config = "sha256:" + "e" * 64
        child = json.dumps({"schemaVersion": 2, "config": {"digest": config}}, separators=(",", ":")).encode()
        child_digest = sha(child)
        index, pinned = self.make_index([self.descriptor(child_digest, "arm64", "v8")])
        with patch.object(MODULE, "raw_manifest", side_effect=[index, child]):
            self.assertEqual(MODULE.platform_config("example/image:1@" + pinned, pinned, "arm64", "v8"), config)


if __name__ == "__main__":
    unittest.main()
