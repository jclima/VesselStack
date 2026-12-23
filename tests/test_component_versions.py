import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cv_under_test", ROOT / "common" / "component_versions.py")
cv = importlib.util.module_from_spec(spec)
sys.modules["cv_under_test"] = cv
spec.loader.exec_module(cv)
from common import config_registry as registry  # noqa: E402

COMPOSE = (ROOT / "templates" / "compose.yml").read_text()
DIGEST = "sha256:19c5c09184458a41b7b5915e71463a39f36cd33540f41bdbed008791b8182d5f"

TABLE = {
    "signalk": ("SIGNALK_VERSION", "cr.signalk.io/signalk/signalk-server", "v2.27.0"),
    "ais-catcher": ("AIS_IMAGE", "ghcr.io/jvde-github/ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.70"),
    "nodered": ("NODERED_VERSION", "nodered/node-red", "5.0.9-debian"),
    "homeassistant": ("HOMEASSISTANT_VERSION", "homeassistant/home-assistant", "2026.6.4"),
    "influxdb": ("INFLUXDB_VERSION", "influxdb", "2.9.1"),
    "grafana": ("GRAFANA_VERSION", "grafana/grafana", "13.0.1"),
    "prometheus": ("PROMETHEUS_VERSION", "prom/prometheus", "v2.55.0"),
    "node-exporter": ("NODE_EXPORTER_VERSION", "quay.io/prometheus/node-exporter", "v1.10.2"),
    "mosquitto": ("MOSQUITTO_VERSION", "eclipse-mosquitto", "2.1.2-alpine"),
    "homepage": ("HOMEPAGE_VERSION", "ghcr.io/gethomepage/homepage", "v2.7.0@" + DIGEST),
}


class UpdateTests(unittest.TestCase):
    def test_homeassistant_http_migration_version_boundary(self):
        for version in ("", "2026.6.4", "2026.7.9"):
            self.assertFalse(cv.homeassistant_uses_ui_http(version))
        for version in ("2026.8.0", "2026.12.2", "2027.1.0"):
            self.assertTrue(cv.homeassistant_uses_ui_http(version))

    def test_only_forward_fixed_tags_from_the_managed_repository(self):
        self.assertEqual(cv.update_target("homeassistant", "", "2026.6.5"),
                         ("2026.6.5", "homeassistant/home-assistant:2026.6.5"))
        self.assertEqual(cv.update_target("ais-catcher", "", "v0.71")[0],
                         "ghcr.io/jvde-github/ais-catcher:v0.71")
        self.assertEqual(cv.update_target("homepage", "", "v2.7.1")[0], "v2.7.1")
        for version in ("latest", "2026.6.4", "2026.6.3", "2026.7.0-beta.1", "registry/ha:2026.7.0", "2026.6.5\n"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                cv.update_target("homeassistant", "", version)
        for current in ("2026.6.8", "2026.6.5"):
            with self.assertRaises(ValueError):
                cv.update_target("homeassistant", current, "2026.6.5")
        with self.assertRaises(ValueError):
            cv.update_target("ais-catcher", "custom/ais:v0.70", "v0.71")
        with self.assertRaises(ValueError):
            cv.update_target("ais-catcher", "ghcr.io/jvde-github/ais-catcher:latest", "v0.71")
        with self.assertRaises(ValueError):
            cv.update_target("influxdb", "", "3.0.0")

    def test_update_grammar_rejects_zero_padded_numeric_parts_only(self):
        for version in ("2026.06.5", "2026.6.05"):
            with self.subTest(version=version):
                self.assertIsNone(cv.validate("homeassistant", version))
                with self.assertRaises(ValueError):
                    cv.update_target("homeassistant", "2026.6.4", version)
        self.assertEqual(cv.update_target("homeassistant", "2026.6.4", "2026.7.0")[0], "2026.7.0")
        self.assertEqual(cv.update_target("ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.70", "v0.71")[0],
                         "ghcr.io/jvde-github/ais-catcher:v0.71")
        self.assertEqual(cv.update_target("nodered", "5.0.9-debian", "5.1.2-debian")[0], "5.1.2-debian")
        self.assertEqual(cv.update_target("mosquitto", "2.1.2-alpine", "2.1.3-alpine")[0], "2.1.3-alpine")

    def test_atomic_pin_removes_all_assignments_without_rewriting_unrelated_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "settings.env"
            source = "# keep me\nHOMEASSISTANT_VERSION=2026.6.3\n export HOMEASSISTANT_VERSION='2026.6.4' # old\nMQTT_PASSWORD='a value'\n\n"
            p.write_text(source)
            p.chmod(0o640)
            with self.assertRaises(ValueError):
                cv.save_update_pin(str(p), "homeassistant", "", "2026.6.5")
            self.assertEqual(p.read_text(), source)
            cv.save_update_pin(str(p), "homeassistant", "2026.6.4", "2026.6.5")
            self.assertEqual(p.read_text(), "# keep me\nMQTT_PASSWORD='a value'\n\nHOMEASSISTANT_VERSION=2026.6.5\n")
            self.assertEqual(p.stat().st_mode & 0o777, 0o640)
            symlink = p.with_name("link")
            symlink.symlink_to(p)
            with self.assertRaises(ValueError):
                cv.save_update_pin(str(symlink), "homeassistant", "2026.6.5", "2026.6.6")


class TableTests(unittest.TestCase):
    def test_the_component_table(self):
        self.assertEqual(cv.components(), list(TABLE))
        for cid, (setting, repository, default) in TABLE.items():
            with self.subTest(cid=cid):
                self.assertEqual(cv.BY_ID[cid].setting, setting)
                self.assertEqual(cv.BY_ID[cid].repository, repository)
                self.assertEqual(cv.default(cid), default)
                self.assertIsNone(cv.validate(cid, ""))
                self.assertIsNone(cv.validate(cid, default))
                self.assertEqual(cv.compare(cid, ""), "default")
                self.assertEqual(cv.compare(cid, default), "default")

    def test_every_component_image_in_compose_uses_the_default_form_with_the_module_default(self):
        images = re.findall(r"^\s*image:\s*(\S+)\s*$", COMPOSE, re.M)
        self.assertEqual(len(images), len(TABLE))
        for cid, comp in cv.BY_ID.items():
            if cid == "ais-catcher":
                expected = "${AIS_IMAGE:-" + comp.default + "}"
            else:
                expected = f"{comp.repository}:${{{comp.setting}:-{comp.default}}}"
            self.assertIn(expected, images, cid)
            self.assertEqual(cv.effective(cid, ""), expected.replace("${" + comp.setting + ":-", "").rstrip("}") if cid == "ais-catcher" else f"{comp.repository}:{comp.default}")


class ValidateTests(unittest.TestCase):
    def bad(self, cid, value, text=None):
        message = cv.validate(cid, value)
        self.assertIsNotNone(message, f"{cid} {value!r} should be refused")
        self.assertIn(cv.BY_ID[cid].setting, message)
        if text:
            self.assertIn(text, message)

    def test_accepts(self):
        for cid, value in (("signalk", "v2.28.1"), ("nodered", "5.1.0-debian"), ("homeassistant", "2026.12.0"), ("influxdb", "2.10.0"),
                           ("grafana", "13.2.0"), ("prometheus", "v2.60.0"), ("node-exporter", "v1.11.0"), ("mosquitto", "2.1.3-alpine"),
                           ("mosquitto", "2.2.0-alpine"), ("homepage", "v2.8.0"), ("homepage", "v2.8.0@" + DIGEST),
                           ("grafana", "13.0.1@" + DIGEST), ("ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.71"),
                           ("ais-catcher", "registry.example.net:5000/team/ais:1.2@" + DIGEST)):
            with self.subTest(cid=cid, value=value):
                self.assertIsNone(cv.validate(cid, value))

    def test_floating_tags_are_refused(self):
        # The eight settings added in 0.9.0 take a fixed version only. SIGNALK_VERSION and AIS_IMAGE keep
        # what earlier releases accepted (see test_ais_image_forms_that_earlier_releases_accepted).
        for cid in cv.components():
            if cid == "ais-catcher":
                continue
            for tag in ("latest", "stable", "main", "edge", "nightly"):
                with self.subTest(cid=cid, tag=tag):
                    self.bad(cid, tag)

    def test_another_repository_or_registry_or_whitespace(self):
        for cid in cv.components():
            if cid == "ais-catcher":
                continue
            for value in ("evil.example/x:13.0.1", "x/13.0.1", "13.0.1 ", " 13.0.1", "13.0.1 --privileged", "13.0.1\t", "a:b"):
                with self.subTest(cid=cid, value=value):
                    self.bad(cid, value)
        self.bad("ais-catcher", "ghcr.io/x/y:v1 --privileged")
        self.bad("ais-catcher", "GHCR.IO/X/y:v1")

    def test_rules_per_component(self):
        self.bad("signalk", "v3.0.0")
        self.bad("signalk", "3.0.0")
        self.bad("signalk", "v1.46.3")
        self.bad("signalk", "latest")
        self.bad("grafana", "12.4.0")
        self.bad("grafana", "14.0.0")
        self.bad("influxdb", "3.0.0")
        self.bad("prometheus", "v3.0.0")
        self.bad("node-exporter", "v2.0.0")
        self.bad("nodered", "5.1.0", "-debian")
        self.bad("nodered", "6.0.0-debian")
        self.bad("mosquitto", "2.1.3", "-alpine")
        self.bad("mosquitto", "2.0.9-alpine", "2.1.2-alpine")
        self.bad("mosquitto", "3.0.0-alpine")
        self.bad("homeassistant", "2026.7")
        self.bad("homeassistant", "v2026.7.0")
        self.bad("homepage", "v3.0.0")
        self.bad("grafana", "13.1.0@sha256:abc")
        self.bad("grafana", "13.1.0@" + DIGEST.upper())

    def test_signalk_forms_that_earlier_releases_accepted(self):
        # 0.8.0 wizard pattern: v?[0-9]+.[0-9]+.[0-9]+([.-][A-Za-z0-9.]+)? (the tag is kept exactly as written).
        for value in ("2.27.0", "v2.27.0", "v2.28.0-beta.1", "2.28.0-beta.1", "v2.28.0.rc2", "v2.9.10"):
            with self.subTest(value=value):
                self.assertIsNone(cv.validate("signalk", value))
                self.assertEqual(cv.effective("signalk", value), "cr.signalk.io/signalk/signalk-server:" + value)
        self.assertEqual(cv.compare("signalk", "v2.28.0-beta.1"), "newer")
        self.assertEqual(cv.compare("signalk", "2.9.0"), "older")
        for value in ("v2.27.0 ", "v2.27.0 --privileged", "v2.27.0$", "${X}", "v2.27.0'", "v2.27.0\n", "v2.27.0/x", "-v2.27.0", "v2.27", "v2"):
            with self.subTest(refused=value):
                self.bad("signalk", value)

    AIS = "ghcr.io/jvde-github/ais-catcher"

    def test_ais_image_forms_that_earlier_releases_accepted(self):
        # 0.8.0 wizard pattern: any reference of letters, digits and _ . / : - . A moving tag or no tag is
        # accepted for this setting only, and reported by notes().
        for value in (self.AIS + ":v0.70", self.AIS + ":edge", self.AIS + ":latest", self.AIS, "localhost:5000/x:1", "localhost:5000/x",
                      "registry.example.net:5000/team/ais:1.2@" + DIGEST, "x@" + DIGEST, "x:v1@" + DIGEST, "ais-catcher", "a/b_c/d.e:1"):
            with self.subTest(value=value):
                self.assertIsNone(cv.validate("ais-catcher", value))
                self.assertEqual(cv.effective("ais-catcher", value), value)

    def test_ais_image_hostile_values_are_refused(self):
        for value in ("-v/x:1", "--privileged/x:1", "--privileged:1", "-.-/x:1", "/x:1", "x:-1", "...:1", "a..b/x:1", "a/-b:1", "a/b-:1",
                      "a" * 5000 + ":1", "a" * 253 + "/x:1", self.AIS + ":" + "1" * 129, "${X}", "${A}:1", "x:1:2", "ghcr.io:x/y:1",
                      "x'y:1", 'x"y:1', "x\\y:1", "x#y:1", "x$y:1", "x:1\nx", "x y:1", " x:1", "x:1 ", "x\ty:1", "x:1\x00", "x:1\x07", "X/y:1", "x//y:1", "x/:1"):
            with self.subTest(value=value):
                self.bad("ais-catcher", value)

    def test_ais_image_notes(self):
        self.assertEqual(cv.notes("ais-catcher", ""), [])
        self.assertEqual(cv.notes("ais-catcher", self.AIS + ":v0.71"), [])
        for value, tag in ((self.AIS + ":edge", "edge"), (self.AIS + ":latest", "latest"), (self.AIS + ":nightly", "nightly"),
                           (self.AIS + ":main", "main"), (self.AIS + ":stable", "stable"), (self.AIS + ":abc", "abc")):
            with self.subTest(value=value):
                self.assertEqual(cv.notes("ais-catcher", value),
                                 [f"AIS-catcher uses a moving version ({tag}): it can change without notice whenever the image is downloaded."])
        self.assertIn("no tag", cv.notes("ais-catcher", self.AIS)[0])
        other = cv.notes("ais-catcher", "ghcr.io/other/ais:v1.2")
        self.assertEqual(other, ["AIS-catcher runs an image from ghcr.io/other/ais, not the one this release uses."])
        self.assertEqual(len(cv.notes("ais-catcher", "other/ais:latest")), 2)
        self.assertEqual(cv.notes("ais-catcher", "-v/x:1"), [])  # invalid values have no notes: they are refused
        self.assertEqual(cv.notes("grafana", "13.1.0"), [])

    def test_the_ten_settings_come_from_the_module(self):
        self.assertEqual(len(cv.settings()), 10)
        self.assertEqual(cv.scrub_environment({"GRAFANA_VERSION": "13.9.9", "PATH": "/bin", "AIS_IMAGE": "x:1"}), {"PATH": "/bin"})

    def test_the_built_in_name_lists_equal_the_module(self):
        # vesselstackctl and install.sh keep their own copy of the ten names so that they still clear inherited
        # values when the helper is missing; the copies must not drift from `--settings`.
        out = subprocess.run([sys.executable, "-I", str(ROOT / "common" / "component_versions.py"), "--settings"],
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(out, list(cv.settings()))
        ctl = (ROOT / "scripts" / "vesselstackctl").read_text()
        match = re.search(r"local version_settings=\(([^)]*)\)", ctl)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).split(), out)
        installer = (ROOT / "install.sh").read_text()
        match = re.search(r"^COMPONENT_VERSION_KEYS=\(([^)]*)\)", installer, re.M)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).split(), out)

    def test_check_all_and_check_env(self):
        self.assertIsNone(cv.check_all({"GRAFANA_VERSION": "13.1.0", "INFLUXDB_VERSION": ""}))
        self.assertIn("INFLUXDB_VERSION", cv.check_all({"INFLUXDB_VERSION": "latest"}))
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "vesselstack.env"
            for text, bad in (("INFLUXDB_VERSION=latest\n", "INFLUXDB_VERSION"), ("GRAFANA_VERSION='13.1.0 --privileged'\n", "GRAFANA_VERSION"),
                              ("GRAFANA_VERSION='unterminated\n", "GRAFANA_VERSION"), ("GRAFANA_VERSION=''\nAIS_IMAGE=\n", None)):
                env.write_text(text)
                out = subprocess.run([sys.executable, "-I", str(ROOT / "common" / "component_versions.py"), "--check-env", str(env)], capture_output=True, text=True)
                with self.subTest(text=text):
                    if bad:
                        self.assertEqual(out.returncode, 1)
                        self.assertIn(f"Nothing was started. Fix or empty {bad} in {env}, then run the command again.", out.stdout)
                    else:
                        self.assertEqual((out.returncode, out.stdout), (0, ""))

    def test_messages_name_the_setting_and_an_example(self):
        message = cv.validate("grafana", "latest")
        self.assertIn("GRAFANA_VERSION", message)
        self.assertIn("13.0.2", message)
        self.assertIn("empty", message)


class EmptyDigestTests(unittest.TestCase):
    def test_trailing_at_is_refused_for_every_component(self):
        for comp in cv.components():
            value = f"{cv.default(comp)}@"
            with self.subTest(component=comp):
                self.assertIsNotNone(cv.validate(comp, value))
        self.assertIsNotNone(cv.validate("signalk", "2.9.1@"))


class EffectiveCompareTests(unittest.TestCase):
    def test_effective(self):
        self.assertEqual(cv.effective("grafana", ""), "grafana/grafana:13.0.1")
        self.assertEqual(cv.effective("grafana", "13.2.0"), "grafana/grafana:13.2.0")
        self.assertEqual(cv.effective("ais-catcher", ""), "ghcr.io/jvde-github/ais-catcher:v0.70")
        self.assertEqual(cv.effective("ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.71"), "ghcr.io/jvde-github/ais-catcher:v0.71")
        self.assertEqual(cv.effective("homepage", ""), "ghcr.io/gethomepage/homepage:v2.7.0@" + DIGEST)
        with self.assertRaises(ValueError):
            cv.effective("grafana", "latest")

    def test_compare_is_version_aware(self):
        self.assertEqual(cv.compare("grafana", "13.0.10"), "newer")
        self.assertEqual(cv.compare("grafana", "13.0.0"), "older")
        self.assertEqual(cv.compare("signalk", "v2.100.0"), "newer")
        self.assertEqual(cv.compare("signalk", "v2.9.0"), "older")
        self.assertEqual(cv.compare("homeassistant", "2026.10.0"), "newer")
        self.assertEqual(cv.compare("homeassistant", "2026.6.3"), "older")
        self.assertEqual(cv.compare("mosquitto", "2.1.10-alpine"), "newer")
        self.assertEqual(cv.compare("ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.9"), "older")
        self.assertEqual(cv.compare("ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.71"), "newer")
        self.assertEqual(cv.compare("ais-catcher", "ghcr.io/other/ais:v9"), "different")
        self.assertEqual(cv.compare("homepage", "v2.7.0"), "different")  # same version, not the pinned build
        self.assertEqual(cv.compare("grafana", "latest"), "different")


class CliTests(unittest.TestCase):
    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-I", str(ROOT / "common" / "component_versions.py"), *args], capture_output=True, text=True, env=env)

    def test_list_json_validate_effective(self):
        out = self.run_cli("--list")
        self.assertEqual(out.returncode, 0)
        self.assertIn("grafana\tGRAFANA_VERSION\t13.0.1", out.stdout)
        data = json.loads(self.run_cli("--json").stdout)
        self.assertEqual([c["id"] for c in data["components"]], list(TABLE))
        self.assertEqual(self.run_cli("--validate", "grafana", "13.1.0").returncode, 0)
        bad = self.run_cli("--validate", "grafana", "latest")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("GRAFANA_VERSION", bad.stdout)
        self.assertEqual(self.run_cli("--effective", "influxdb", "").stdout.strip(), "influxdb:2.9.1")
        self.assertEqual(self.run_cli("--default", "signalk").stdout.strip(), "v2.27.0")
        self.assertEqual(self.run_cli("--compare", "grafana", "13.1.0").stdout.strip(), "newer")


class RegistryAndWizardTests(unittest.TestCase):
    def test_registry_settings_follow_the_module(self):
        for cid, comp in cv.BY_ID.items():
            spec = registry.SETTINGS[comp.setting]
            self.assertEqual(spec.default, "")
            self.assertFalse(spec.required)
            self.assertEqual(registry.validate_value(comp.setting, ""), "")
            good = "ghcr.io/jvde-github/ais-catcher:v0.71" if cid == "ais-catcher" else comp.example
            self.assertEqual(registry.validate_value(comp.setting, good), good)
            with self.assertRaises(ValueError):
                registry.validate_value(comp.setting, "bad value")

    def test_installer_and_example_env_carry_the_keys(self):
        installer = (ROOT / "install.sh").read_text()
        example = (ROOT / "vesselstack.example.env").read_text()
        for comp in cv.COMPONENTS:
            self.assertRegex(installer, rf"(?m)^{comp.setting}$")
            self.assertRegex(example, rf'(?m)^{comp.setting}=""$')
        self.assertNotIn(': "${SIGNALK_VERSION:=', installer)
        self.assertNotIn(': "${AIS_IMAGE:=', installer)

    def test_wizard_has_a_prompt_for_each_setting(self):
        wspec = importlib.util.spec_from_file_location("wizard_cv_test", ROOT / "vesselstack-wizard.py")
        wizard = importlib.util.module_from_spec(wspec)
        wspec.loader.exec_module(wizard)
        for comp in cv.COMPONENTS:
            self.assertIn(comp.setting, wizard.FIELD_INDEX)
            with self.assertRaises(ValueError):
                wizard.validate({comp.setting: "bad value"})
            self.assertEqual(wizard.validate({comp.setting: ""})[comp.setting], "")


class OneTimeBlankingTests(unittest.TestCase):
    """install.sh clears an old pinned default once, decided from the settings FILE, never from the environment."""

    def run_guard(self, file_text, inherited):
        source = (ROOT / "install.sh").read_text()
        # The real block: drop inherited keys, load the file with the real load_env_file (no source/eval), un-export the keys.
        start = source.index("load_env_file() {")
        loader = source[start:source.index("\n}\n", start) + 3]
        first = source[source.index("COMPONENT_VERSION_KEYS=("):]
        first = first[:first.index("unset component_key", first.index("export -n")) + len("unset component_key")]
        self.assertIn('load_env_file "$CONFIG_FILE" || exit 1', first)
        second = source[source.index("if ! config_key_assigned HOMEPAGE_VERSION"):]
        second = second[:second.index("unset component_key") + len("unset component_key")]
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "vesselstack.env"
            config.write_text(file_text)
            script = ('CONFIG_FILE="$1"\nSCRIPT_DIR=' + shlex.quote(str(ROOT)) + '\nconfig_key_assigned() { grep -Eq "^(export )?$1=" "$CONFIG_FILE"; }\n'
                      + loader + "\n" + first + "\n" + second + '\nprintf "S=%s|A=%s|H=%s|G=%s\\n" "$SIGNALK_VERSION" "$AIS_IMAGE" "${HOMEPAGE_VERSION-unset}" "${GRAFANA_VERSION-unset}"\n')
            env = dict(os.environ, **inherited)
            return subprocess.run(["bash", "-c", script, "bash", str(config)], capture_output=True, text=True, env=env)

    OLD = "SIGNALK_VERSION=v2.27.0\nAIS_IMAGE=ghcr.io/jvde-github/ais-catcher:v0.70\n"

    def test_old_file_is_blanked_even_when_the_environment_carries_homepage_version(self):
        for inherited in ({}, {"HOMEPAGE_VERSION": "v2.7.1", "SIGNALK_VERSION": "v2.99.0", "GRAFANA_VERSION": "13.9.9"}):
            with self.subTest(inherited=inherited):
                out = self.run_guard(self.OLD, inherited)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(out.stdout.strip(), "S=|A=|H=|G=")  # the file defines no Grafana setting: the inherited 13.9.9 is gone

    def test_inherited_values_never_survive_into_the_installer(self):
        out = self.run_guard(self.OLD + "GRAFANA_VERSION=''\n", {"GRAFANA_VERSION": "13.9.9"})
        self.assertEqual(out.stdout.strip(), "S=|A=|H=|G=")  # an EMPTY value in the file overrides an inherited one

    def test_the_files_value_wins_over_an_inherited_one(self):
        out = self.run_guard(self.OLD + "GRAFANA_VERSION='13.1.0'\nHOMEPAGE_VERSION=''\n", {"GRAFANA_VERSION": "13.9.9"})
        self.assertEqual(out.stdout.strip().split("|")[-1], "G=13.1.0")

    def test_a_file_that_has_the_new_keys_keeps_its_values(self):
        out = self.run_guard(self.OLD + "HOMEPAGE_VERSION=''\n", {})
        self.assertEqual(out.stdout.strip(), "S=v2.27.0|A=ghcr.io/jvde-github/ais-catcher:v0.70|H=|G=")

    def test_wizard_base_file_is_blanked_once_and_keeps_real_choices(self):
        wizard = ROOT / "vesselstack-wizard.py"

        def run(text):
            with tempfile.TemporaryDirectory() as tmp:
                base, out = Path(tmp) / "old.env", Path(tmp) / "out.env"
                base.write_text(text)
                done = subprocess.run([sys.executable, str(wizard), "--cli", "--non-interactive", "--base", str(base), "--output", str(out)], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                return {k: v.strip("'") for k, v in (line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)}, done.stderr

        values, err = run(self.OLD)
        self.assertEqual((values["SIGNALK_VERSION"], values["AIS_IMAGE"], values["HOMEPAGE_VERSION"]), ("", "", ""))
        self.assertIn("SIGNALK_VERSION now follows the release default", err)
        values, _ = run("SIGNALK_VERSION=v2.28.0\nAIS_IMAGE=ghcr.io/jvde-github/ais-catcher:edge\n")
        self.assertEqual((values["SIGNALK_VERSION"], values["AIS_IMAGE"]), ("v2.28.0", "ghcr.io/jvde-github/ais-catcher:edge"))
        values, _ = run(self.OLD + "HOMEPAGE_VERSION=''\n")
        self.assertEqual(values["SIGNALK_VERSION"], "v2.27.0")


class ParserTests(unittest.TestCase):
    def load(self, name, rel):
        s = importlib.util.spec_from_file_location(name, ROOT / rel)
        m = importlib.util.module_from_spec(s)
        sys.modules[name] = m
        s.loader.exec_module(m)
        return m

    def setUp(self):
        sys.path.insert(0, str(ROOT / "displays"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "displays")))
        self.mqtt = self.load("mqtt_auth_cv_test", "displays/mqtt_auth.py")
        self.nr = self.load("nodered_cv_test", "scripts/configure-nodered.py")
        self.compose = ROOT / "templates" / "compose.yml"
        self._saved = {k: os.environ.pop(k, None) for k in ("MOSQUITTO_VERSION", "NODERED_VERSION")}
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self._saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    def test_no_override_gives_todays_images(self):
        self.assertEqual(self.mqtt.find_image(ROOT, self.compose, {}), "eclipse-mosquitto:2.1.2-alpine")
        self.assertEqual(self.nr.find_image(self.compose), "nodered/node-red:5.0.9-debian")
        self.assertEqual(self.mqtt.find_image(ROOT, self.compose, {"MOSQUITTO_VERSION": ""}), "eclipse-mosquitto:2.1.2-alpine")

    def test_a_valid_override_is_used(self):
        self.assertEqual(self.mqtt.find_image(ROOT, self.compose, {"MOSQUITTO_VERSION": "2.1.3-alpine"}), "eclipse-mosquitto:2.1.3-alpine")
        os.environ["NODERED_VERSION"] = "5.0.10-debian"
        self.assertEqual(self.nr.find_image(self.compose), "nodered/node-red:5.0.10-debian")

    def test_override_is_read_from_the_stack_settings_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "vesselstack.env").write_text('MOSQUITTO_VERSION="2.1.4-alpine"\n')
            self.assertEqual(self.mqtt.find_image(root, self.compose), "eclipse-mosquitto:2.1.4-alpine")

    def test_an_invalid_value_is_refused_and_never_becomes_an_image_name(self):
        for bad in ("latest", "2.1.3-alpine --privileged", "evil/x:1", "2.0.1-alpine"):
            with self.subTest(bad=bad):
                with self.assertRaises(self.mqtt.MqttAuthError) as ctx:
                    self.mqtt.find_image(ROOT, self.compose, {"MOSQUITTO_VERSION": bad})
                self.assertIn("MOSQUITTO_VERSION", str(ctx.exception))
                os.environ["NODERED_VERSION"] = bad if "alpine" not in bad else "latest"
                with self.assertRaises(self.nr.Failure) as nctx:
                    self.nr.find_image(self.compose)
                self.assertIn("NODERED_VERSION", str(nctx.exception))


def shell_function(name):
    source = (ROOT / "scripts" / "vesselstackctl").read_text()
    start = source.index(f"{name}() {{")
    return source[start:source.index("\n}\n", start) + 3]


class SignalkConsumersTests(unittest.TestCase):
    def test_datapath_script_uses_the_release_default_for_an_empty_setting(self):
        s = importlib.util.spec_from_file_location("datapath_cv_test", ROOT / "scripts" / "configure-signalk-datapath.py")
        m = importlib.util.module_from_spec(s)
        sys.modules["datapath_cv_test"] = m
        s.loader.exec_module(m)
        self.assertEqual(m.signalk_tag(""), "v2.27.0")
        self.assertEqual(m.signalk_tag("v2.30.1"), "v2.30.1")
        with self.assertRaises(m.StepFailed):
            m.signalk_tag("latest")

    def test_native_install_script_resolves_the_effective_version(self):
        text = (ROOT / "scripts" / "install-signalk-native.sh").read_text()
        self.assertIn('--default signalk', text)
        self.assertIn('signalk-server@${signalk_version#v}', text)
        self.assertNotIn('${SIGNALK_VERSION#v}', text)


class ControlCommandTests(unittest.TestCase):
    def test_component_versions_is_allowed_without_the_lifecycle_lock(self):
        func = shell_function("command_needs_lifecycle_lock")
        script = func + '\nfor args in "component versions" "component versions --json" "component add grafana" "component remove grafana"; do\n' \
                        '  command_needs_lifecycle_lock $args && echo "lock $args" || echo "free $args"\ndone\n'
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(out, ["free component versions", "free component versions --json", "lock component add grafana", "lock component remove grafana"])

    def fake_docker(self, tmp, table):
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        lines = "\n".join(table)
        (bin_dir / "docker").write_text(
            "#!/bin/bash\nname=${@: -1}\nwhile IFS='|' read -r n image iid running; do\n"
            "  if [ \"$n\" = \"$name\" ]; then echo \"$image|$iid|$running\"; exit 0; fi\n"
            f"done <<'T'\n{lines}\nT\n"
            "echo \"Error: No such object: $name\" >&2; exit 1\n")
        (bin_dir / "docker").chmod(0o755)
        return bin_dir

    def run_report(self, env_text, table, fmt="table", docker=True):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "vesselstack.env"
            env_file.write_text(env_text)
            env = dict(os.environ)
            env["PATH"] = (str(self.fake_docker(tmp, table)) + ":" if docker else "") + ("/usr/bin:/bin" if not docker else env["PATH"])
            if not docker:
                env["PATH"] = str(Path(tmp) / "empty")
            result = subprocess.run([sys.executable, "-I", str(ROOT / "common" / "component_versions.py"), "--report", "--format", fmt, "--env-file", str(env_file)],
                                    capture_output=True, text=True, env=env)
            return result

    BASE = 'SIGNALK_MODE="docker"\nGRAFANA_VERSION=""\n'

    def test_no_override_means_no_doctor_or_status_line(self):
        table = ["vesselstack-grafana|grafana/grafana:13.0.1|sha256:a|true"]
        for fmt in ("doctor", "status"):
            r = self.run_report(self.BASE, table, fmt)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_override_newer_and_older(self):
        table = ["vesselstack-grafana|grafana/grafana:13.1.0|sha256:a|true", "vesselstack-influxdb|influxdb:2.8.0|sha256:b|true"]
        env = self.BASE + 'GRAFANA_VERSION="13.1.0"\nINFLUXDB_VERSION="2.8.0"\n'
        rows = {r["id"]: r for r in json.loads(self.run_report(env, table, "json").stdout)["components"]}
        self.assertEqual(rows["grafana"]["state"], "override (newer)")
        self.assertEqual(rows["influxdb"]["state"], "override (older)")
        self.assertEqual(rows["grafana"]["running_image"], "grafana/grafana:13.1.0")
        self.assertEqual(rows["prometheus"]["state"], "release default")
        doctor = self.run_report(env, table, "doctor")
        self.assertEqual(doctor.returncode, 0)
        self.assertIn("WARN Grafana 13.1.0 is set; the release default is 13.0.1. This version is not tested with this release.", doctor.stdout)
        status = self.run_report(env, table, "status")
        self.assertIn("2 not at the release default; see: sudo vesselstackctl component versions", status.stdout)
        text = self.run_report(env, table).stdout
        self.assertIn("override (newer)", text)
        self.assertIn("upgrade one way", text)

    def test_drift_is_a_failure_when_running_and_info_when_stopped(self):
        env = self.BASE
        running = self.run_report(env, ["vesselstack-grafana|grafana/grafana:13.0.0|sha256:a|true"], "doctor")
        self.assertEqual(running.returncode, 1)
        self.assertIn("FAIL Grafana is running grafana/grafana:13.0.0 but grafana/grafana:13.0.1 is configured", running.stderr)
        stopped = self.run_report(env, ["vesselstack-grafana|grafana/grafana:13.0.0|sha256:a|false"], "doctor")
        self.assertEqual(stopped.returncode, 0)
        self.assertIn("INFO Grafana is running", stopped.stdout)
        data = json.loads(self.run_report(env, ["vesselstack-grafana|grafana/grafana:13.0.0|sha256:a|true"], "json").stdout)
        self.assertEqual([r["state"] for r in data["components"] if r["id"] == "grafana"], ["drift"])

    def test_an_invalid_value_is_reported_as_configured_and_nothing_starts(self):
        env = self.BASE + 'INFLUXDB_VERSION="latest"\n'
        table = ["vesselstack-influxdb|influxdb:2.9.1|sha256:b|true"]
        rows = {r["id"]: r for r in json.loads(self.run_report(env, table, "json").stdout)["components"]}
        row = rows["influxdb"]
        self.assertEqual((row["chosen"], row["state"], row["effective_image"], row["drift"]), ("latest", "invalid", None, False))
        doctor = self.run_report(env, table, "doctor").stdout
        self.assertIn("WARN INFLUXDB_VERSION is set to 'latest', which cannot be used:", doctor)
        self.assertIn("Nothing will start until it is fixed. Fix or empty INFLUXDB_VERSION in the settings file", doctor)
        self.assertNotIn("used by the installer only after", doctor)
        text = self.run_report(env, table).stdout
        self.assertRegex(text, r"InfluxDB \*\s+2\.9\.1\s+latest\s+.*invalid: nothing will start until fixed")
        self.assertIn("Nothing will start until it is fixed", text)

    def test_newer_stateful_component_pin_does_not_suggest_reinstalling_an_older_default(self):
        env = self.BASE + 'HOMEASSISTANT_VERSION="2026.12.2"\n'
        image = "vesselstack-homeassistant|homeassistant/home-assistant:2026.12.2|sha256:b|true"
        text = self.run_report(env, [image]).stdout
        self.assertIn("keep its version pinned until the release default is at least as new", text)
        self.assertIn("restore a verified backup made before the upgrade", text)
        self.assertNotIn("empty its setting", text)

    def test_unstarred_override_has_a_go_back_pointer(self):
        env = self.BASE + 'AIS_ENABLE="true"\nAIS_IMAGE="ghcr.io/jvde-github/ais-catcher:v0.71"\nPROMETHEUS_VERSION="v2.56.0"\nNODE_EXPORTER_VERSION="v1.11.0"\nHOMEPAGE_VERSION="v2.8.0"\n'
        text = self.run_report(env, [], "table").stdout
        for label, setting in (("AIS-catcher", "AIS_IMAGE"), ("Prometheus", "PROMETHEUS_VERSION"), ("Node exporter", "NODE_EXPORTER_VERSION"), ("Homepage", "HOMEPAGE_VERSION")):
            with self.subTest(label=label):
                self.assertIn(f"To go back to the release default for {label}, make a backup, clear {setting} in the settings file, then run sudo {cv.INSTALLER_COMMAND}", text)
        self.assertNotIn("then rerun the installer:", text)
        self.assertNotIn("--start.", text)
        self.assertNotIn("To go back to the release default for InfluxDB", text)

    def test_older_override_of_a_one_way_component_gets_the_stronger_line(self):
        env = self.BASE + 'INFLUXDB_VERSION="2.8.0"\nPROMETHEUS_VERSION="v2.50.0"\n'
        doctor = self.run_report(env, ["vesselstack-influxdb|influxdb:2.8.0|sha256:b|true"], "doctor").stdout
        self.assertIn("WARN InfluxDB 2.8.0 is older than the release default 2.9.1. Its data may already have been upgraded by a newer version; "
                      "an older version may not start or may damage it. Restore a backup made with that version if you need to go back.", doctor)
        self.assertIn("WARN Prometheus v2.50.0 is set; the release default is v2.55.0. This version is not tested with this release.", doctor)

    def test_drift_advice_is_to_rerun_the_installer_not_restart(self):
        doctor = self.run_report(self.BASE, ["vesselstack-grafana|grafana/grafana:13.0.0|sha256:a|true"], "doctor").stderr
        self.assertIn("Fix: rerun the installer, which checks the setting first: sudo /opt/vesselstack/installer/install.sh --config /opt/vesselstack/config/vesselstack.env --start.", doctor)
        self.assertNotIn("Fix: sudo vesselstackctl restart", doctor)

    def test_an_override_whose_image_is_not_on_this_computer_is_said_so(self):
        env = self.BASE + 'GRAFANA_VERSION="13.0.99"\n'
        absent = self.run_report(env, ["vesselstack-grafana|grafana/grafana:13.0.99|sha256:a|true"], "doctor").stdout
        self.assertIn("WARN Grafana 13.0.99 is set but that image is not on this computer; it must be downloaded before it can start.", absent)
        rows = {r["id"]: r for r in json.loads(self.run_report(env, [], "json").stdout)["components"]}
        self.assertIs(rows["grafana"]["image_present"], False)
        self.assertIsNone(rows["influxdb"]["image_present"])  # not overridden: not looked for

    def test_report_function_with_image_presence_and_digest_form(self):
        # Observed with Docker 29.8.2: a container created from image: alpine:3.20@sha256:... reports
        # Config.Image as that same string, so a default Homepage install does not drift.
        home = cv.effective("homepage", "")
        rows = cv.report({"SIGNALK_MODE": "existing", "GRAFANA_VERSION": "13.1.0"},
                         inspect=lambda name: {"image": home, "image_id": "sha256:x", "running": True} if name == "vesselstack-homepage" else None,
                         image_present=lambda ref: ref != "grafana/grafana:13.1.0")
        by = {r["id"]: r for r in rows}
        self.assertFalse(by["homepage"]["drift"])
        self.assertEqual(by["homepage"]["state"], "release default")
        self.assertIs(by["grafana"]["image_present"], False)
        self.assertEqual([r["id"] for r in rows if r["image_present"] is not None], ["grafana"])
        ais = cv.report({"AIS_ENABLE": "true", "AIS_IMAGE": self.AIS_EDGE}, inspect=lambda name: None, image_present=lambda ref: True)
        self.assertEqual({r["id"]: r for r in ais}["ais-catcher"]["notes"], cv.notes("ais-catcher", self.AIS_EDGE))
        out, _err = cv.lines_for(ais, "doctor")
        self.assertIn("WARN AIS-catcher uses a moving version (edge): it can change without notice whenever the image is downloaded.", out)

    AIS_EDGE = "ghcr.io/jvde-github/ais-catcher:edge"

    def test_docker_absent_and_component_disabled(self):
        env = self.BASE + 'VESSELSTACK_DISABLED_COMPONENTS="grafana"\nGRAFANA_VERSION="13.1.0"\n'
        r = self.run_report(env, [], "json", docker=False)
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data["docker"], "unavailable")
        rows = {x["id"]: x for x in data["components"]}
        self.assertEqual(rows["grafana"]["running_state"], "not enabled")
        self.assertEqual(rows["grafana"]["state"], "override (newer)")
        self.assertEqual(rows["influxdb"]["running_state"], "unknown")
        self.assertIn("what is running is unknown", self.run_report(env, [], "table", docker=False).stdout)


class SharedEnvGrammarTests(unittest.TestCase):
    def read(self, text, key="GRAFANA_VERSION"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.env"
            path.write_text(text, encoding="utf-8")
            return cv.read_env_setting(str(path), key)

    def test_comment_after_whitespace_and_last_assignment_wins(self):
        self.assertEqual(self.read("GRAFANA_VERSION=1 # c\nGRAFANA_VERSION='2.0'\n"), "2.0")

    def test_unquoted_hash_is_returned_as_written_for_validation_to_refuse(self):
        self.assertEqual(self.read("GRAFANA_VERSION=v1#x\n"), "v1#x")
        self.assertEqual(self.read("GRAFANA_VERSION=a b\n"), "a b")
        self.assertEqual(self.read("GRAFANA_VERSION='open\n"), "'open")

    def test_unrelated_bad_lines_are_ignored_and_missing_key_is_none(self):
        self.assertIsNone(self.read("OTHER=a#b\n"))
        self.assertEqual(self.read("OTHER=a#b\nGRAFANA_VERSION=3\n"), "3")


class DriftGuards(unittest.TestCase):
    def test_every_component_service_is_a_compose_service(self):
        block = re.search(r"^services:\n(.*?)(?=^\S|\Z)", COMPOSE, re.M | re.S).group(1)
        services = set(re.findall(r"^  ([A-Za-z0-9_.-]+):[ \t]*$", block, re.M))
        for component in cv.COMPONENTS:
            with self.subTest(component=component.id):
                self.assertIn(component.service, services)

    def test_install_sh_home_assistant_fallback_is_the_release_default(self):
        # Only the ":-" fallback. The version it is compared with is deliberately fixed: the CFFI pin
        # written there is for that Home Assistant release, whatever the default becomes.
        text = (ROOT / "install.sh").read_text()
        fallbacks = re.findall(r"\$\{HOMEASSISTANT_VERSION:-([^}]+)\}", text)
        self.assertTrue(fallbacks)
        for fallback in fallbacks:
            self.assertEqual(fallback, cv.default("homeassistant"))


if __name__ == "__main__":
    unittest.main()
