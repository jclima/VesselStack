import hashlib
import importlib.util
import json
from pathlib import Path
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("provision", ROOT / "scripts/provision-ha-integrations.py")
provision = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(provision)


class ProvisionHomeAssistantIntegrationTests(unittest.TestCase):
    def test_extracts_only_the_wyze_component_and_checks_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            release = f"ha-wyzeapi-{provision.WYZE_VERSION}"
            component = source / release / "custom_components" / "wyzeapi"
            component.mkdir(parents=True)
            (component / "manifest.json").write_text(json.dumps({"domain": "wyzeapi", "version": provision.WYZE_VERSION}))
            (component / "__init__.py").write_text("# test")
            (component / "config_flow.py").write_text("# test")
            (source / release / "LICENSE").write_text("MIT")
            archive_path = Path(temp) / "wyze.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(source / release, arcname=release)
            archive = archive_path.read_bytes()
            old_hash = provision.WYZE_SHA256
            provision.WYZE_SHA256 = hashlib.sha256(archive).hexdigest()
            try:
                destination = Path(temp) / "destination"
                destination.mkdir()
                provision._extract_wyze(archive, destination)
                self.assertTrue((destination / "manifest.json").is_file())
                self.assertTrue((destination / "LICENSE").is_file())
                self.assertFalse((destination / "custom_components").exists())
            finally:
                provision.WYZE_SHA256 = old_hash

    def test_existing_component_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            target = config / "custom_components" / "wyzeapi"
            target.mkdir(parents=True)
            marker = target / "user-file"
            marker.write_text("keep")
            self.assertEqual(provision.install_wyze(config, offline=False), "skipped existing custom_components/wyzeapi")
            self.assertEqual(marker.read_text(), "keep")

    def test_offline_mode_does_not_create_custom_components(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.assertEqual(provision.install_wyze(config, offline=True), "skipped Wyze integration in offline mode")
            self.assertFalse((config / "custom_components").exists())


if __name__ == "__main__":
    unittest.main()
