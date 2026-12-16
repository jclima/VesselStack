"""Exercise the controller's targeted update with fixture Docker and backup boundaries."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = (ROOT / "scripts/vesselstackctl").read_text()
FUNCTIONS = CONTROLLER.split("\ncomponent_versions_helper() {", 1)[1].split("\n# component_versions_lines", 1)[0]
HARNESS = r'''
set -euo pipefail
ROOT=$REPO
ENV_FILE=$FIXTURE/vesselstack.env
RESUME_FILE=$FIXTURE/resume-pending
HOMEASSISTANT_VERSION=
COMPOSE=(docker compose)
OLD_ID=111111111111
NEW_ID=222222222222
NEW_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
function docker() {
    printf 'docker %s\n' "$*" >> "$FIXTURE/calls"
    case "$*" in
        'compose ps --status running --quiet homeassistant')
            if [ -f "$FIXTURE/recreated" ]; then echo "$NEW_ID"; else echo "$OLD_ID"; fi ;;
        "container inspect --format {{.Config.Image}} $OLD_ID")
            echo "${FIXTURE_OLD_IMAGE:-homeassistant/home-assistant:2026.6.4}" ;;
        'pull homeassistant/home-assistant:2026.6.5')
            [ "${FIXTURE_PULL_FAIL:-false}" != true ] ;;
        'image inspect --format {{.Id}} homeassistant/home-assistant:2026.6.5')
            if [ "${FIXTURE_DRIFT:-false}" = true ] && [ -f "$FIXTURE/backup" ]; then
                printf 'sha256:%064d\n' 1
            else
                echo "$NEW_IMAGE"
            fi ;;
        'compose up -d --no-deps --pull never homeassistant')
            grep -qx 'HOMEASSISTANT_VERSION=2026.6.5' "$ENV_FILE"
            [ "${FIXTURE_UP_FAIL:-false}" != true ] || return 1
            touch "$FIXTURE/recreated" ;;
        "container inspect --format {{.Image}} $NEW_ID") echo "$NEW_IMAGE" ;;
        "container inspect --format {{.State.Running}} {{.Image}} $NEW_ID") echo "true $NEW_IMAGE" ;;
        *) echo "Unexpected Docker call: $*" >&2; return 99 ;;
    esac
}
function backup_stack() {
    printf 'backup\n' >> "$FIXTURE/calls"
    [ "${FIXTURE_BACKUP_FAIL:-false}" != true ]
    cp "$ENV_FILE" "$FIXTURE/backup"
    LAST_BACKUP_ARCHIVE=$FIXTURE/backup
}
function ha_http_state() { echo "${FIXTURE_HA_HTTP_STATE:-none}"; }
function ha_influx_stop_and_guard() { printf 'ha guard\n' >> "$FIXTURE/calls"; }
function curl() {
    printf 'curl %s\n' "$*" >> "$FIXTURE/calls"
    [[ "$*" == *'http://127.0.0.1:8123/manifest.json' ]] && printf "%s" "${FIXTURE_HA_HTTP_CODE:-200}"
}
'''


class ComponentUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = Path(tmp.name)
        self.settings = self.fixture / "vesselstack.env"
        self.original = "MQTT_PASSWORD=fixture\n"
        self.settings.write_text(self.original)
        self.script = self.fixture / "run"
        self.script.write_text(
            HARNESS + "\ncomponent_versions_helper() {" + FUNCTIONS
            + '\n[ "$1" = component ] && { shift; component_update "$@"; exit $?; }\n'
        )

    def run_update(self, *args, **env):
        result = subprocess.run(
            ["/bin/bash", str(self.script), "component", "homeassistant", *args],
            env={**os.environ, **env, "REPO": str(ROOT), "FIXTURE": str(self.fixture)},
            text=True, capture_output=True, timeout=15,
        )
        calls = self.fixture / "calls"
        return result, calls.read_text().splitlines() if calls.exists() else []

    def test_preview_never_downloads_backs_up_or_changes_settings(self):
        result, calls = self.run_update("2026.6.5", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2026.6.4 -> homeassistant/home-assistant:2026.6.5", result.stdout)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_update_pulls_before_backup_then_recreates_only_target_and_checks_health(self):
        result, calls = self.run_update("2026.6.5", "--yes")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertLess(calls.index("docker pull homeassistant/home-assistant:2026.6.5"), calls.index("backup"))
        self.assertLess(calls.index("backup"), calls.index("ha guard"))
        self.assertEqual([c for c in calls if c.startswith("docker compose up ")],
                         ["docker compose up -d --no-deps --pull never homeassistant"])
        self.assertIn("Recovery if needed", result.stdout)
        self.assertIn("Home Assistant answered", result.stdout)
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
        self.assertEqual(self.settings.read_text(), self.original + "HOMEASSISTANT_VERSION=2026.6.5\n")

    def test_invalid_disabled_or_unconfirmed_updates_do_not_invoke_docker(self):
        for args, env in [
            (("latest", "--yes"), {}),
            (("2026.6.3", "--yes"), {}),
            (("2026.6.5",), {}),
            (("2026.6.5", "--yes"), {"VESSELSTACK_DISABLED_COMPONENTS": "homeassistant"}),
        ]:
            with self.subTest(args=args, env=env):
                result, calls = self.run_update(*args, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])
                self.assertEqual(self.settings.read_text(), self.original)

    def test_existing_local_health_must_pass_before_downloading_or_backing_up(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_HA_HTTP_CODE="301")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Nothing was changed", result.stderr)
        self.assertFalse(any(call == "backup" or call.startswith("docker pull") for call in calls))
        self.assertEqual(self.settings.read_text(), self.original)

    def test_ui_http_migration_refuses_custom_configuration_before_downloading(self):
        for env in ({"HOMEASSISTANT_BIND_ADDRESS": "127.0.0.1"},
                    {"FIXTURE_HA_HTTP_STATE": "managed:127.0.0.1"},
                    {"FIXTURE_HA_HTTP_STATE": "conflict"},
                    {"FIXTURE_HA_HTTP_STATE": "unsafe"}):
            with self.subTest(env=env):
                result, calls = self.run_update("2026.8.0", "--yes", **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("moves HTTP settings", result.stderr)
                self.assertFalse(any(call == "backup" or call.startswith("docker pull") for call in calls))
                self.assertEqual(self.settings.read_text(), self.original)
        result, calls = self.run_update("2026.12.2", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(call == "backup" or call.startswith("docker pull") for call in calls))

    def test_bad_pull_never_starts_the_backup(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_PULL_FAIL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("backup", calls)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_failed_backup_never_sets_pin_or_activates_target(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_BACKUP_FAIL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup", calls)
        self.assertNotIn("ha guard", calls)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_image_drift_after_backup_does_not_activate(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_DRIFT="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup", calls)
        self.assertNotIn("ha guard", calls)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_recreate_failure_leaves_verified_backup_and_never_downgrades_data(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_UP_FAIL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Recovery if needed", result.stdout)
        self.assertIn("Do not downgrade", result.stderr)
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
        self.assertEqual([c for c in calls if c.startswith("docker compose up ")],
                         ["docker compose up -d --no-deps --pull never homeassistant"])
