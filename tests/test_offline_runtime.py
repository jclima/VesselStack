import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "resolve_offline_image", ROOT / "scripts/lib/resolve-offline-image.py"
)
RESOLVER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(RESOLVER)


IMAGE = "ghcr.io/gethomepage/homepage:v2.7.0@sha256:" + "a" * 64
CONFIG = "sha256:" + "b" * 64


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, "")


class OfflineRuntimeTests(unittest.TestCase):
    def test_installer_fallback_transforms_the_real_compose_template(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        start = installer.index("<<'PY_OFFLINE_HOMEPAGE'\n") + len("<<'PY_OFFLINE_HOMEPAGE'\n")
        end = installer.index("\nPY_OFFLINE_HOMEPAGE", start)
        transform = installer[start:end]
        default = subprocess.check_output(
            ["python3", "-I", str(ROOT / "common/component_versions.py"), "--default", "homepage"],
            text=True,
        ).strip()
        expected = "ghcr.io/gethomepage/homepage:" + default
        with tempfile.TemporaryDirectory() as directory:
            compose = Path(directory) / "compose.yml"
            compose.write_text((ROOT / "templates/compose.yml").read_text(encoding="utf-8"), encoding="utf-8")
            result = subprocess.run(
                ["python3", "-I", "-B", "-", str(compose), expected, CONFIG],
                input=transform,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            rendered = compose.read_text(encoding="utf-8")
            self.assertIn(f"image: {CONFIG}\n    pull_policy: never", rendered)
            self.assertNotIn("HOMEPAGE_VERSION:-v2.7.0", rendered)

    def test_verified_canonical_reference_is_returned_unchanged(self):
        metadata = {
            "Id": CONFIG,
            "Os": "linux",
            "Architecture": "arm64",
            "RepoDigests": ["ghcr.io/gethomepage/homepage@sha256:" + "a" * 64],
        }

        def run(*args):
            if args[:2] == ("image", "inspect"):
                return completed(json.dumps(metadata))
            return completed("linux/arm64")

        with patch.object(RESOLVER, "_load_pins", return_value={IMAGE: {"linux/arm64": CONFIG}}), patch.object(
            RESOLVER, "_run", side_effect=run
        ):
            self.assertEqual(RESOLVER.resolve(IMAGE), IMAGE)

    def test_rejects_mutable_tag_before_docker_access(self):
        with patch.object(RESOLVER, "_run") as run:
            with self.assertRaises(RESOLVER.ResolutionError):
                RESOLVER.resolve("ghcr.io/gethomepage/homepage:v2.7.0")
            run.assert_not_called()

    def test_falls_back_to_verified_local_config_id(self):
        metadata = {"Id": CONFIG, "Os": "linux", "Architecture": "amd64"}

        def run(*args):
            if args[:2] == ("image", "inspect") and args[-1] == IMAGE:
                return completed(returncode=1)
            if args[:2] == ("image", "inspect") and args[-1] == CONFIG:
                return completed(json.dumps(metadata))
            return completed("linux/amd64")

        with patch.object(RESOLVER, "_load_pins", return_value={IMAGE: {"linux/amd64": CONFIG}}), patch.object(
            RESOLVER, "_run", side_effect=run
        ):
            self.assertEqual(RESOLVER.resolve(IMAGE, "linux/amd64"), CONFIG)


if __name__ == "__main__":
    unittest.main()
