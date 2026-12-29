"""Exercise the controller's targeted update with fixture Docker and backup boundaries."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = (ROOT / "scripts/vesselstackctl").read_text()
FUNCTIONS = CONTROLLER.split("\ncomponent_versions_helper() {", 1)[1].split("\n# component_versions_lines", 1)[0]
BACKUP_FUNCTIONS = CONTROLLER[CONTROLLER.index("\nexisting_ancestor() {"):CONTROLLER.index("\n# flush_backup_files")]
HARNESS = r'''
set -euo pipefail
# The write service helpers have their own tests.
agent_write_pause() { :; }; agent_write_resume() { :; }; agent_write_resnapshot() { :; }; agent_write_restore_ownership() { :; }; agent_write_release_check() { :; }; agent_write_restore_prepare() { :; }; agent_write_component_check() { :; }; agent_write_remove() { :; }; agent_write_revoke_note() { :; }; agent_write_warn_unconfirmed() { :; }
ROOT=$REPO
VESSELSTACK_ROOT=$REPO
ENV_FILE=$FIXTURE/vesselstack.env
VESSELSTACK_DATA=$FIXTURE/data
mkdir -p "$VESSELSTACK_DATA"
RESUME_FILE=$FIXTURE/resume-pending
HOMEASSISTANT_VERSION=
COMPOSE=(docker compose)
COMPOSE_FILES=(-f "$FIXTURE/compose.yml")
OLD_ID=111111111111
NEW_ID=222222222222
NEW_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
unset SECONDS
SECONDS=0
function docker() {
    printf 'docker %s\n' "$*" >> "$FIXTURE/calls"
    case "$*" in
        'compose ps --status running --quiet homeassistant')
            if [ -f "$FIXTURE/recreated" ]; then
                [ "${FIXTURE_PS_FAIL:-false}" != true ] || return 1
                [ "${FIXTURE_PS_EMPTY:-false}" != true ] || return 0
                echo "$NEW_ID"
            else echo "$OLD_ID"; fi ;;
        "container inspect --format {{.Config.Image}} $OLD_ID")
            echo "${FIXTURE_OLD_IMAGE:-homeassistant/home-assistant:2026.6.4}" ;;
        'pull homeassistant/home-assistant:2026.6.5')
            if [ "${FIXTURE_PULL_FAIL:-false}" = true ]; then echo 'fixture pull failed' >&2; return 1; fi
            [ "${FIXTURE_UNMOUNT_AFTER_PULL:-false}" != true ] || touch "$FIXTURE/unmounted-after-pull" ;;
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
        "container inspect --format {{.State.Running}} {{.Image}} $NEW_ID")
            if [ "${FIXTURE_HA_NOT_RUNNING:-false}" = true ]; then echo "false $NEW_IMAGE"; else echo "true $NEW_IMAGE"; fi ;;
        "container inspect --format {{.State.Running}} {{.State.Restarting}} {{.RestartCount}} {{.Image}} $NEW_ID")
            local samples
            samples=$(grep -Fc '{{.State.Restarting}}' "$FIXTURE/calls")
            if [ "$samples" -ge 3 ] && [ "${FIXTURE_RESTART:-false}" = true ]; then
                echo "true false 1 $NEW_IMAGE"
            else
                echo "true false 0 $NEW_IMAGE"
            fi ;;
        *) echo "Unexpected Docker call: $*" >&2; return 99 ;;
    esac
}
function mountpoint() {
    printf 'mountpoint %s\n' "$*" >> "$FIXTURE/calls"
    [ "${FIXTURE_MOUNTED:-true}" = true ] && [ ! -f "$FIXTURE/unmounted-after-pull" ]
}
function stat() { echo 1; }
function backup_stack() {
    local destination
    destination=$(canonical_backup_destination)
    check_backup_tree_overlap "$destination"
    check_backup_destination "$destination" 0
    printf 'backup\n' >> "$FIXTURE/calls"
    [ "${FIXTURE_BACKUP_FAIL:-false}" != true ]
    cp "$ENV_FILE" "$FIXTURE/backup"
    LAST_BACKUP_ARCHIVE=$FIXTURE/backup
}
function sleep() { printf 'sleep %s\n' "$*" >> "$FIXTURE/calls"; SECONDS=$((SECONDS + $1)); }
function ha_http_state() { echo "${FIXTURE_HA_HTTP_STATE:-none}"; }
function ha_influx_stop_and_guard() { printf 'ha guard\n' >> "$FIXTURE/calls"; }
function curl() {
    printf 'curl %s\n' "$*" >> "$FIXTURE/calls"
    if [[ "$*" == *'http://127.0.0.1:8123/manifest.json' ]]; then
        if [ -f "$FIXTURE/recreated" ] && [ "${FIXTURE_HA_STARTUP_TIMEOUT:-false}" = true ]; then printf '503'; else printf "%s" "${FIXTURE_HA_HTTP_CODE:-200}"; fi
    fi
}
'''


class ComponentUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = Path(tmp.name)
        # The Python probe runs commands outside the shell fixture functions.
        for name in ("docker", "ss"):
            executable = self.fixture / name
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        self.settings = self.fixture / "vesselstack.env"
        self.original = "MQTT_PASSWORD=fixture\n"
        self.settings.write_text(self.original)
        (self.fixture / "compose.yml").write_text("services:\n  homepage:\n    image: ghcr.io/gethomepage/homepage:v2.7.0\n")
        self.script = self.fixture / "run"
        self.script.write_text(
            HARNESS + "\n" + BACKUP_FUNCTIONS + "\ncomponent_versions_helper() {" + FUNCTIONS
            + '\n[ "$1" = component ] && { shift; component_update "$@"; exit $?; }\n'
        )

    def run_update(self, *args, component="homeassistant", **env):
        if component == "mosquitto":
            harness = (HARNESS.replace("homeassistant/home-assistant:2026.6.4", "eclipse-mosquitto:2.1.2-alpine")
                       .replace("homeassistant/home-assistant:2026.6.5", "eclipse-mosquitto:2.1.3-alpine")
                       .replace("HOMEASSISTANT_VERSION=2026.6.5", "MOSQUITTO_VERSION=2.1.3-alpine")
                       .replace("HOMEASSISTANT_VERSION=", "MOSQUITTO_VERSION=")
                       .replace("--quiet homeassistant", "--quiet mosquitto")
                       .replace("--pull never homeassistant", "--pull never mosquitto"))
            self.script.write_text(self.script.read_text().replace(HARNESS, harness, 1))
        env.setdefault("VESSELSTACK_BACKUP", str(self.fixture / "backups"))
        process_env = {**os.environ, **env, "REPO": str(ROOT), "FIXTURE": str(self.fixture)}
        process_env["PATH"] = str(self.fixture) + os.pathsep + process_env["PATH"]
        if env.get("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED") is None:
            process_env.pop("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED", None)
        result = subprocess.run(
            ["/bin/bash", str(self.script), "component", component, *args],
            env=process_env,
            text=True, capture_output=True, timeout=15,
        )
        calls = self.fixture / "calls"
        return result, calls.read_text().splitlines() if calls.exists() else []

    def test_duplicate_before_pull_or_backup(self):
        (self.fixture / "docker").write_text(
            "#!/bin/sh\necho '[\"abc\",\"other\",\"homeassistant/home-assistant:stable\",\"\","
            "\"running\",\"other\",\"ha\",\"/srv/other\"]'\n")
        result, calls = self.run_update("2026.6.5", "--yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another copy", result.stderr)
        self.assertFalse(any("pull " in line or "backup " in line for line in calls))
        self.assertEqual(self.settings.read_text(), self.original)

    def test_post_pin_recovery_trap_is_cleared_only_at_branch_success(self):
        pin = CONTROLLER.index('trap component_update_recovery EXIT')
        ha_success = CONTROLLER.index('trap - EXIT\n        echo "Home Assistant answered', pin)
        other_success = CONTROLLER.index('trap - EXIT\n        echo "The requested container stayed', pin)
        self.assertLess(pin, ha_success)
        self.assertLess(pin, other_success)
        self.assertNotIn('trap \'if [ "$?" -ne 0 ]', CONTROLLER[pin:])

    def test_preview_never_downloads_backs_up_or_changes_settings(self):
        result, calls = self.run_update("2026.6.5", "--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2026.6.4 -> homeassistant/home-assistant:2026.6.5", result.stdout)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_update_preflights_destination_then_pulls_backs_up_and_recreates_only_target(self):
        result, calls = self.run_update("2026.6.5", "--yes",
                                        VESSELSTACK_BACKUP="/media/backup-drive/vesselstack")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertLess(calls.index("docker pull homeassistant/home-assistant:2026.6.5"), calls.index("backup"))
        probes = [index for index, call in enumerate(calls) if call.startswith("mountpoint")]
        self.assertGreaterEqual(len(probes), 2)
        self.assertLess(probes[0], calls.index("docker pull homeassistant/home-assistant:2026.6.5"))
        self.assertLess(calls.index("docker pull homeassistant/home-assistant:2026.6.5"), probes[-1])
        self.assertLess(probes[-1], calls.index("backup"))
        self.assertLess(calls.index("backup"), calls.index("ha guard"))
        self.assertEqual([c for c in calls if c.startswith("docker compose up ")],
                         ["docker compose up -d --no-deps --pull never homeassistant"])
        self.assertIn("Recovery if needed", result.stdout)
        self.assertIn("Home Assistant answered", result.stdout)
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
        self.assertEqual(self.settings.read_text(), self.original + "HOMEASSISTANT_VERSION=2026.6.5\n")

    def test_unmounted_component_update_refuses_before_pull_when_setting_absent_or_false(self):
        for setting in (None, "false"):
            for mode in ("--plan", "--yes"):
                with self.subTest(setting=setting, mode=mode):
                    result, calls = self.run_update("2026.6.5", mode,
                                                    VESSELSTACK_BACKUP="/media/backup-drive/vesselstack",
                                                    FIXTURE_MOUNTED="false",
                                                    VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=setting)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stderr.splitlines()[-2:], [
                        "Refusing to back up: /media/backup-drive is not mounted, so the archive would land on the system disk (SD card). Nothing was changed.",
                        "To fix: mount the backup drive at /media/backup-drive and run again, or change the backup folder in Settings.",
                    ])
                    self.assertNotIn("--allow-unmounted", result.stderr)
                    self.assertNotIn("backup", calls)
                    self.assertFalse(any(call.startswith("docker pull") for call in calls))
                    self.assertEqual(self.settings.read_text(), self.original)

    def test_unmounted_component_update_warns_with_true_setting_then_pulls_and_backs_up(self):
        result, calls = self.run_update("2026.6.5", "--yes",
                                        VESSELSTACK_BACKUP="/media/backup-drive/vesselstack",
                                        FIXTURE_MOUNTED="false",
                                        VESSELSTACK_BACKUP_ALLOW_UNMOUNTED="true")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertIn("WARNING: /media/backup-drive is not a mounted filesystem; the backup will be written to the system disk", result.stderr)
        self.assertLess(calls.index("docker pull homeassistant/home-assistant:2026.6.5"), calls.index("backup"))
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
        self.assertEqual(self.settings.read_text(), self.original + "HOMEASSISTANT_VERSION=2026.6.5\n")

    def test_destination_disappearance_after_pull_refuses_before_backup(self):
        result, calls = self.run_update("2026.6.5", "--yes",
                                        VESSELSTACK_BACKUP="/media/backup-drive/vesselstack",
                                        FIXTURE_UNMOUNT_AFTER_PULL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("The running stack and settings were not changed.", result.stderr)
        self.assertIn("change the backup folder in Settings.", result.stderr)
        self.assertTrue(result.stderr.rstrip().endswith("To fix: mount the backup drive at /media/backup-drive and run again, or change the backup folder in Settings."))
        self.assertNotIn("Nothing was changed.", result.stderr)
        self.assertNotIn("--allow-unmounted", result.stderr)
        self.assertIn("docker pull homeassistant/home-assistant:2026.6.5", calls)
        self.assertNotIn("backup", calls)
        self.assertEqual(self.settings.read_text(), self.original)

    def test_offline_homepage_config_id_fallback_refuses_before_docker(self):
        (self.fixture / "compose.yml").write_text(
            "services:\n  homepage:\n    image: sha256:" + "a" * 64 + "\n"
        )
        result, calls = self.run_update("v2.7.1", "--yes", component="homepage")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("offline config-ID fallback", result.stderr)
        self.assertIn("Reapply the release while online", result.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(self.settings.read_text(), self.original)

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
                if len(args) == 2:
                    self.assertTrue(result.stderr.rstrip().endswith("Nothing was changed."))
                self.assertEqual(calls, [])
                self.assertEqual(self.settings.read_text(), self.original)

    def test_existing_local_health_must_pass_before_downloading_or_backing_up(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_HA_HTTP_CODE="301")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Nothing was changed", result.stderr)
        self.assertTrue(result.stderr.rstrip().endswith("Nothing was changed."))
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
        self.assertIn("fixture pull failed", result.stderr)
        self.assertTrue(result.stderr.rstrip().endswith("Could not download the requested image. Nothing was changed."))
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
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
        self.assertEqual([c for c in calls if c.startswith("docker compose up ")],
                         ["docker compose up -d --no-deps --pull never homeassistant"])

    def test_post_pin_ps_failure_prints_recovery(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_PS_EMPTY="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not verify that the requested image is running", result.stderr)
        self.assertIn("HOMEASSISTANT_VERSION=2026.6.5", self.settings.read_text())
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")

    def test_post_pin_ps_command_error_prints_recovery(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_PS_FAIL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not find the updated container", result.stderr)
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")

    def test_homeassistant_timeout_running_new_image_explains_wait(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_HA_STARTUP_TIMEOUT="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("running the requested image", result.stderr)
        self.assertIn("wait a few minutes", result.stderr)
        self.assertIn("open Home Assistant before restoring", result.stderr)
        self.assertEqual(calls.count("sleep 3"), 100)
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")

    def test_running_image_mismatch_prints_reconcile_command_and_plain_ending(self):
        result, calls = self.run_update("2026.6.5", "--yes",
                                       FIXTURE_OLD_IMAGE="homeassistant/home-assistant:2026.6.3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sudo /opt/vesselstack/installer/install.sh --config /opt/vesselstack/config/vesselstack.env --start", result.stderr)
        self.assertTrue(result.stderr.rstrip().endswith("Nothing was changed."))
        self.assertFalse(any(call == "backup" or call.startswith("docker pull") for call in calls))

    def test_homeassistant_timeout_not_running_says_so(self):
        result, calls = self.run_update("2026.6.5", "--yes", FIXTURE_HA_STARTUP_TIMEOUT="true",
                                       FIXTURE_HA_NOT_RUNNING="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("The Home Assistant container is not running", result.stderr)
        self.assertEqual(calls.count("sleep 3"), 100)
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")


    def test_other_component_must_stay_running_through_the_observation_window(self):
        result, calls = self.run_update("2.1.3-alpine", "--yes", component="mosquitto")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(sum("{{.State.Restarting}}" in call for call in calls), 6)
        self.assertEqual(calls.count("sleep 4"), 5)
        self.assertIn("not an application health check", result.stdout)

    def test_other_component_restart_after_first_inspection_is_a_failed_update(self):
        result, calls = self.run_update("2.1.3-alpine", "--yes", component="mosquitto", FIXTURE_RESTART="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("The requested image is running", result.stdout)
        self.assertIn("To fix: sudo vesselstackctl restore", result.stderr)
        self.assertEqual(result.stderr.rstrip().splitlines()[-1],
                         f"To fix: sudo vesselstackctl restore {self.fixture / 'backup'} --yes")
        self.assertEqual(sum("{{.State.Restarting}}" in call for call in calls), 3)
        self.assertIn("MOSQUITTO_VERSION=2.1.3-alpine", self.settings.read_text())
        self.assertEqual((self.fixture / "backup").read_text(), self.original)
