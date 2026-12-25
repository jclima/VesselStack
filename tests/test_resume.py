"""vesselstackctl resume: the durable pending-restart record and the command that acts on it.

The real scripts/vesselstackctl runs against a temporary system root with stub docker, systemctl and id. Only
start_stack and stop_stack are replaced (by text patch, as tests/test_restore_transaction.py patches its
controller): they stand for the real ones, which need a full installation, and log what they do.
"""
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "scripts/vesselstackctl"
LOCK_HELPER = ROOT / "common/lifecycle_lock.py"
ENV_LOADER = ROOT / "scripts/lib/env-load.sh"
ENV_PARSER = ROOT / "common/env_file.py"

HOOK = r'''
start_stack() { echo "start_stack" >> "$TEST_LOG"; [ ! -e "$TEST_FAIL_START" ] || return 1; docker compose up -d full; }
stop_stack() { echo "stop_stack" >> "$TEST_LOG"; docker compose down; [ ! -e "$TEST_KILL_ON_STOP" ] || kill -9 $$; }
'''

# The development machine's bash may be 3.2 (no mapfile, no declare -g), which the real backup_stack needs, so
# backup_stack itself is not run here (tests/test-lifecycle.sh does that on Linux). backup_sim is the backup's
# resume-related skeleton: the same probes, then the real backup_record_begin, an EXIT trap that calls the real
# backup_restart_stack as cleanup_backup does, and the stubbed stop_stack. Everything in between (tar, verify) is
# not involved with the record.
SIM = r'''
backup_sim() {
    local line compose_running compose_restarting
    was_compose_services=()
    sample_timer_active=0 indexer_timer_active=0 chat_active=0 telegram_active=0 displays_active=0 signalk_active=0 socketcan_active=0
    compose_running=$("${COMPOSE[@]}" ps --status running --services) || exit 1
    compose_restarting=$("${COMPOSE[@]}" ps --status restarting --services) || exit 1
    while IFS= read -r line; do [ -z "$line" ] || was_compose_services+=("$line"); done < <(printf '%s\n%s\n' "$compose_running" "$compose_restarting" | awk 'NF && !seen[$0]++')
    if systemctl is-active --quiet vesselstack-chat.service; then chat_active=1; fi
    if systemctl is-active --quiet vesselstack-chat-telegram.service; then telegram_active=1; fi
    if systemctl is-active --quiet vesselstack-displays-bridge.service; then displays_active=1; fi
    if systemctl is-active --quiet vesselstack-signalk.service; then signalk_active=1; fi
    if systemctl is-active --quiet vesselstack-socketcan.service; then socketcan_active=1; fi
    if systemctl is-active --quiet vesselstack-telemetry-sample.timer; then sample_timer_active=1; fi
    if systemctl is-active --quiet vesselstack-telemetry-indexer.timer; then indexer_timer_active=1; fi
    BK_SERVICES='' BK_UNITS='' BK_MODE=recorded BK_RECORDED=0
    backup_record_begin || exit 1
    sim_cleanup() { local rc=$?; backup_restart_stack || { echo "Backup recovery failed; inspect service state" >&2; rc=1; }; return "$rc"; }
    trap sim_cleanup EXIT
    stop_stack
    echo "archive written" >> "$TEST_LOG"
}
'''


class ResumeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = base = Path(td.name).resolve()
        self.root = base / "opt/vesselstack"
        self.data = base / "opt/vesselstack-data"
        (self.root / "common").mkdir(parents=True)
        (self.root / "config").mkdir()
        self.data.mkdir(parents=True)
        shutil.copy(LOCK_HELPER, self.root / "common/lifecycle_lock.py")
        # load_config reads the settings with the installed loader and parser (never `source`).
        libexec = base / "usr/local/libexec/vesselstack"
        libexec.mkdir(parents=True)
        shutil.copy(ENV_LOADER, libexec / "env-load.sh")
        shutil.copy(ENV_PARSER, libexec / "env_file.py")
        self.libexec = libexec
        self.env_file = self.root / "config/vesselstack.env"
        self.set_env("")
        self.state = base / "var/lib/vesselstack"
        self.state.mkdir(parents=True)
        self.record = self.state / "resume-pending"
        self.log = base / "calls.log"
        self.fail_start = base / "fail-start"
        self.kill_on_stop = base / "kill-on-stop"
        self.running = base / "running-services"
        self.active = base / "active-units"
        self.running.write_text("")
        self.active.write_text("")
        self.backups = base / "backups"
        fakebin = base / "fakebin"
        fakebin.mkdir()
        (fakebin / "id").write_text("#!/bin/sh\necho 0\n")
        # docker answers `compose ps --status running` from a file; systemctl is-active from another one.
        (fakebin / "docker").write_text(
            f'#!/bin/sh\ncase "$*" in *"--status running --services"*) cat "{self.running}"; exit 0;; '
            f'*"--status restarting --services"*) exit 0;; esac\necho "docker $*" >> "{self.log}"\nexit 0\n')
        (fakebin / "systemctl").write_text(
            f'#!/bin/sh\nif [ "$1" = is-active ]; then grep -qx -- "$3" "{self.active}"; exit $?; fi\n'
            f'echo "systemctl $*" >> "{self.log}"\nexit 0\n')
        for path in fakebin.iterdir():
            path.chmod(0o755)
        self.fakebin = fakebin
        text = CONTROLLER.read_text()
        marker = "\n[ $# -gt 0 ] || { usage; exit 2; }\n"
        self.assertEqual(text.count(marker), 1)
        self.ctl = base / "test-controller"
        case = '\ncase "$command" in\n    apps)'
        self.assertEqual(text.count(case), 1)
        text = text.replace(case, '\ncase "$command" in\n    __backup_sim) backup_sim ;;\n    apps)', 1)
        self.ctl.write_text(text.replace(marker, HOOK + SIM + marker))
        self.ctl.chmod(0o700)

    def set_env(self, extra):
        self.env_file.write_text(f'VESSELSTACK_ROOT="{self.root}"\nVESSELSTACK_DATA="{self.data}"\n{extra}')

    def run_ctl(self, *args):
        env = dict(os.environ, PATH=f"{self.fakebin}:{os.environ['PATH']}", VESSELSTACK_ROOT=str(self.root),
                   VESSELSTACK_ENV=str(self.env_file), VESSELSTACK_SYSTEM_ROOT=str(self.base),
                   TEST_LOG=str(self.log), TEST_FAIL_START=str(self.fail_start),
                   TEST_KILL_ON_STOP=str(self.kill_on_stop))
        for name in ("VESSELSTACK_LIFECYCLE_LOCK_FD", "VESSELSTACK_RESTORE_ID"):
            env.pop(name, None)
        result = subprocess.run(["bash", str(self.ctl), *args], capture_output=True, text=True, env=env, timeout=60)
        return result

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def write_record(self, extra=None, **over):
        values = {"format": "1", "id": "20260101T000000Z-123", "operation": "backup", "mode": "recorded",
                  "started": "2026-01-01T00:00:00Z", "boot_id": "", "compose_services": "grafana",
                  "units": "vesselstack-chat.service", "attempts": "0", "last_error": ""}
        values.update(over)
        text = "".join(f"{k}={v}\n" for k, v in values.items()) + (extra or "")
        self.record.write_text(text)

    def test_restart_failure_leaves_full_record_and_resume_starts_and_clears(self):
        self.fail_start.touch()
        result = self.run_ctl("restart")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        text = self.record.read_text()
        self.assertIn("mode=full\n", text)
        self.assertIn("operation=restart\n", text)
        self.assertIn("format=1\n", text)
        self.assertEqual(oct(self.record.stat().st_mode & 0o777), "0o644")
        self.fail_start.unlink()
        self.log.write_text("")
        result = self.run_ctl("resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("docker compose up -d full", self.calls())
        self.assertFalse(self.record.exists())

    def test_successful_restart_clears_record(self):
        result = self.run_ctl("restart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.record.exists())
        self.assertEqual([c for c in self.calls() if c.startswith("docker")], ["docker compose down", "docker compose up -d full"])

    def test_stop_clears_record_and_resume_then_does_nothing(self):
        self.write_record()
        result = self.run_ctl("stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.record.exists())
        self.log.write_text("")
        result = self.run_ctl("resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])

    def test_other_lifecycle_command_warns_and_continues(self):
        self.write_record()
        result = self.run_ctl("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.record.exists())
        self.write_record()
        result = self.run_ctl("reindex")
        self.assertIn("WARNING", result.stderr)
        self.assertIn("vesselstackctl resume", result.stderr)
        self.assertTrue(self.record.exists())

    def test_unfinished_restore_holds_resume_boot_and_keeps_record(self):
        self.write_record()
        journal = self.state / "restore/current"
        journal.mkdir(parents=True)
        (journal / "state").write_text("phase=copying\n")
        before = self.record.read_text()
        result = self.run_ctl("resume", "--boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.record.read_text(), before)
        self.assertNotEqual(self.run_ctl("resume").returncode, 0)
        self.assertEqual(self.record.read_text(), before)

    def test_fourth_boot_attempt_holds(self):
        self.write_record(attempts="2", compose_services="grafana")
        # recorded mode with every unit start failing
        (self.fakebin / "systemctl").write_text(f'#!/bin/sh\necho "systemctl $*" >> "{self.log}"\nexit 1\n')
        result = self.run_ctl("resume", "--boot")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("attempts=3\n", self.record.read_text())
        self.log.write_text("")
        result = self.run_ctl("resume", "--boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn("attempts=3\n", self.record.read_text())

    def test_failed_manual_resumes_do_not_use_up_the_boot_attempts(self):
        self.write_record(attempts="0", compose_services="grafana")
        (self.fakebin / "systemctl").write_text(f'#!/bin/sh\necho "systemctl $*" >> "{self.log}"\nexit 1\n')
        for _ in range(3):
            self.assertNotEqual(self.run_ctl("resume").returncode, 0)
        self.assertIn("attempts=0\n", self.record.read_text())
        self.log.write_text("")
        result = self.run_ctl("resume", "--boot")
        self.assertNotIn("not trying again", result.stderr)
        self.assertNotEqual(self.calls(), [])
        self.assertIn("attempts=1\n", self.record.read_text())

    def test_damaged_record_is_refused_and_left_in_place(self):
        for label, kwargs, extra in (("duplicate key", {}, "mode=full\n"),
                                     ("bad service name", {"compose_services": "good,Bad Name"}, None),
                                     ("unknown unit", {"units": "evil.service"}, None),
                                     ("unknown key", {}, "surprise=1\n")):
            with self.subTest(label):
                self.write_record(extra, **kwargs)
                before = self.record.read_text()
                self.log.write_text("")
                result = self.run_ctl("resume")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("damaged", result.stderr)
                self.assertEqual(self.record.read_text(), before)
                self.assertEqual(self.calls(), [])
                boot = self.run_ctl("resume", "--boot")
                self.assertEqual(boot.returncode, 0, boot.stderr)
                self.assertEqual(self.record.read_text(), before)
                self.assertEqual(self.calls(), [])

    def test_recorded_service_no_longer_selected_is_not_started(self):
        self.set_env('VESSELSTACK_DISABLED_COMPONENTS="grafana"\nTELEGRAM_ENABLE=false\n')
        self.write_record(compose_services="grafana,influxdb",
                          units="vesselstack-chat.service,vesselstack-chat-telegram.service")
        result = self.run_ctl("resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        up = [c for c in calls if c.startswith("docker compose") and " up -d " in c]
        self.assertEqual(len(up), 1, calls)
        self.assertTrue(up[0].endswith(" up -d influxdb"), up)
        self.assertIn("systemctl start vesselstack-chat.service", calls)
        self.assertNotIn("systemctl start vesselstack-chat-telegram.service", calls)
        self.assertFalse(self.record.exists())

    def test_write_failure_refuses_stop_without_changing_anything(self):
        shutil.rmtree(self.state)
        (self.base / "var/lib").joinpath("vesselstack").write_text("not a directory")
        result = self.run_ctl("restart")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip().endswith("Nothing was changed"), result.stderr)
        self.assertNotIn("stop_stack", self.calls())

    # ---- backup integration. run_backup calls the hand-written stand-in __backup_sim, NOT the real backup_stack
    # (no tar, checksum or verify). What is real here: the record functions (backup_record_begin,
    # backup_restart_stack, resume_record_clear and the record parsing). What is simulated: the backup's own
    # sequence, and stop_stack/start_stack (stubs). The kill is a SIGKILL of the controller from inside the
    # stubbed stop_stack, so no trap runs, exactly like a power cut after the containers were removed.
    # The real ordering inside backup_stack is covered only by tests/test-lifecycle.sh (Linux) plus the
    # text-level guard test_backup_stack_text_order_guard below.
    def run_backup(self, running=("grafana", "influxdb"), active=("vesselstack-chat.service", "vesselstack-telemetry-sample.timer")):
        self.running.write_text("".join(f"{s}\n" for s in running))
        self.active.write_text("".join(f"{u}\n" for u in active))
        self.log.write_text("")
        return self.run_ctl("__backup_sim")

    def fields(self):
        return dict(line.split("=", 1) for line in self.record.read_text().splitlines())

    def test_killed_backup_leaves_record_and_resume_starts_exactly_those(self):
        self.kill_on_stop.touch()
        result = self.run_backup()
        self.assertEqual(result.returncode, -9, result.stderr)
        self.assertEqual(self.calls().count("stop_stack"), 1)
        fields = self.fields()
        self.assertEqual((fields["mode"], fields["operation"]), ("recorded", "backup"))
        self.assertEqual(sorted(fields["compose_services"].split(",")), ["grafana", "influxdb"])
        self.assertEqual(fields["units"], "vesselstack-chat.service,vesselstack-telemetry-sample.timer")
        self.kill_on_stop.unlink()
        self.log.write_text("")
        result = self.run_ctl("resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        ups = [c for c in calls if " up -d " in c]
        self.assertEqual(len(ups), 1, calls)
        self.assertTrue(ups[0].endswith(" up -d grafana influxdb"), ups)
        self.assertEqual([c for c in calls if c.startswith("systemctl")],
                         ["systemctl start vesselstack-chat.service", "systemctl start vesselstack-telemetry-sample.timer"])
        self.assertFalse(self.record.exists())

    def test_normal_backup_leaves_no_record_and_restarts(self):
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.record.exists())
        self.assertTrue([c for c in self.calls() if c.endswith(" up -d grafana influxdb")], self.calls())
        self.assertIn("systemctl start vesselstack-chat.service", self.calls())

    def test_backup_with_nothing_running_writes_no_record(self):
        result = self.run_backup(running=(), active=())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.record.exists())
        self.assertEqual([c for c in self.calls() if " up -d " in c or c.startswith("systemctl")], [])

    def test_failed_record_write_refuses_backup_before_any_stop(self):
        shutil.rmtree(self.state)
        (self.base / "var/lib").joinpath("vesselstack").write_text("not a directory")
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Nothing was changed", result.stderr)
        self.assertNotIn("stop_stack", self.calls())
        self.assertNotIn("docker compose down", self.calls())

    def test_failed_restart_keeps_record_and_reports_recovery_failure(self):
        (self.fakebin / "systemctl").write_text(
            f'#!/bin/sh\nif [ "$1" = is-active ]; then grep -qx -- "$3" "{self.active}"; exit $?; fi\n'
            f'echo "systemctl $*" >> "{self.log}"\nexit 1\n')
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Backup recovery failed", result.stderr)
        self.assertTrue(self.record.exists())
        self.assertIn("compose_services=grafana,influxdb\n", self.record.read_text())

    def test_stale_record_is_united_with_current_state(self):
        # The displays bridge is still enabled, so the adopted record's unit is still selected.
        self.set_env("DISPLAYS_ENABLE=true\n")
        self.write_record(compose_services="mosquitto,grafana", units="vesselstack-displays-bridge.service",
                          started="2026-01-01T00:00:00Z")
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        up = [c for c in self.calls() if " up -d " in c]
        self.assertEqual(len(up), 1, up)
        self.assertEqual(sorted(up[0].split(" up -d ")[1].split()), ["grafana", "influxdb", "mosquitto"])
        started = [c for c in self.calls() if c.startswith("systemctl start")]
        self.assertEqual(sorted(started), ["systemctl start vesselstack-chat.service",
                                           "systemctl start vesselstack-displays-bridge.service",
                                           "systemctl start vesselstack-telemetry-sample.timer"])
        self.assertFalse(self.record.exists())

    def test_backup_restart_skips_recorded_components_no_longer_selected(self):
        # RST-1: an adopted record from an interrupted backup names grafana and the displays bridge, both disabled
        # since; the backup's restart applies the same selection filter as resume and starts neither.
        self.set_env('VESSELSTACK_DISABLED_COMPONENTS="grafana"\nDISPLAYS_ENABLE=false\n')
        self.write_record(compose_services="mosquitto,grafana", units="vesselstack-displays-bridge.service")
        result = self.run_backup(running=("influxdb",), active=("vesselstack-chat.service",))
        self.assertEqual(result.returncode, 0, result.stderr)
        up = [c for c in self.calls() if " up -d " in c]
        self.assertEqual(len(up), 1, up)
        self.assertEqual(sorted(up[0].split(" up -d ")[1].split()), ["influxdb", "mosquitto"])
        started = [c for c in self.calls() if c.startswith("systemctl start")]
        self.assertEqual(started, ["systemctl start vesselstack-chat.service"])
        self.assertFalse(self.record.exists())

    def test_settings_file_is_data_not_shell(self):
        # SRC-2: a command substitution in the settings file is never run.
        marker = self.base / "ran"
        self.set_env(f"X=$(touch {marker})\n")
        result = self.run_ctl("resume")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertIn("could not be read safely", result.stderr)

    def test_missing_loader_names_the_fix(self):
        (self.libexec / "env-load.sh").unlink()
        result = self.run_ctl("resume")
        self.assertEqual(result.returncode, 1)
        self.assertIn("the settings loader is missing", result.stderr)
        self.assertIn("sudo ./install.sh", result.stderr)

    def test_doctor_still_runs_its_checks_when_the_loader_is_missing(self):
        # SRC-2: an older install without the loader; doctor reports it with the fix but still checks.
        (self.libexec / "env-load.sh").unlink()
        result = self.run_ctl("doctor")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("VesselStack diagnostics", result.stdout)
        self.assertIn("command available: python3", result.stdout)
        self.assertIn("FAIL the settings loader is missing", result.stderr)
        self.assertIn("sudo ./install.sh", result.stderr)
        self.assertIn("RESULT attention required", result.stderr)

    def test_stale_record_is_rewritten_with_union_and_never_emptier(self):
        self.kill_on_stop.touch()
        self.write_record(compose_services="mosquitto,grafana", units="vesselstack-displays-bridge.service")
        self.run_backup(running=("influxdb",), active=())
        fields = self.fields()
        self.assertEqual(sorted(fields["compose_services"].split(",")), ["grafana", "influxdb", "mosquitto"])
        self.assertEqual(fields["units"], "vesselstack-displays-bridge.service")
        self.assertEqual(fields["started"], "2026-01-01T00:00:00Z")
        # Nothing running now: the stale record still stands unchanged.
        self.run_backup(running=(), active=())
        self.assertEqual(sorted(self.fields()["compose_services"].split(",")), ["grafana", "influxdb", "mosquitto"])

    def test_damaged_record_makes_backup_refuse_before_stopping(self):
        self.write_record("surprise=1\n")
        before = self.record.read_text()
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("vesselstackctl resume", result.stderr)
        self.assertIn(str(self.record), result.stderr)
        self.assertNotIn("stop_stack", self.calls())
        self.assertEqual(self.record.read_text(), before)

    def test_backup_stack_text_order_guard(self):
        """Text-level only: checks the order of lines in the real backup_stack source, not that it behaves."""
        text = CONTROLLER.read_text()
        start = text.index("\nbackup_stack() {")
        body = text[start:text.index("\n}\n", start)]
        begin = body.index("backup_record_begin || exit 1")
        trap = body.index("trap cleanup_backup EXIT")
        stop = body.index("\n    stop_stack\n")
        self.assertLess(begin, trap)
        self.assertLess(trap, stop)
        # The EXIT trap's cleanup restarts the recorded stack...
        cleanup = body[body.index("cleanup_backup() {"):trap]
        self.assertIn("backup_restart_stack", cleanup)
        # ...and the record is cleared only after the restart succeeded.
        restart = text[text.index("\nbackup_restart_stack() {"):]
        restart = restart[:restart.index("\n}\n")]
        self.assertLess(restart.index("start_recorded_stack"), restart.index("resume_record_clear"))

    def doctor_output(self):
        result = self.run_ctl("doctor")
        return result.stdout + result.stderr

    def test_doctor_fails_with_fix_for_valid_record(self):
        self.write_record(operation="restart", started="2026-02-03T04:05:06Z")
        out = self.doctor_output()
        line = next(l for l in out.splitlines() if "interrupted restart since 2026-02-03T04:05:06Z" in l)
        self.assertTrue(line.startswith("FAIL"), line)
        self.assertIn("grafana", line)
        self.assertIn("vesselstack-chat.service", line)
        self.assertIn("Fix: sudo vesselstackctl resume", out)

    def test_doctor_fails_naming_file_for_damaged_record(self):
        self.write_record("surprise=1\n")
        out = self.doctor_output()
        line = next(l for l in out.splitlines() if "damaged" in l and "pending restart record" in l)
        self.assertTrue(line.startswith("FAIL"), line)
        self.assertIn(str(self.record), line)

    def test_doctor_is_quiet_without_record_and_info_while_lock_is_held(self):
        self.assertNotIn("pending restart", self.doctor_output())
        self.write_record()
        helper = self.root / "common/lifecycle_lock.py"
        # The holder signals from inside the lock, so no probe can take the lock first (a probe that won the
        # race made the holder give up) and nothing depends on timing.
        ready = self.base / "lock-held"
        holder = subprocess.Popen(
            ["python3", "-I", str(helper), "run", "--root", str(self.root), "--system-root", str(self.base), "--",
             "sh", "-c", f'touch "{ready}"; exec sleep 3600'], start_new_session=True)

        def stop_holder():
            # Kill the whole group, so no orphaned sleep keeps the inherited lock fd open.
            try:
                os.killpg(holder.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            holder.wait()
        self.addCleanup(stop_holder)
        deadline = time.time() + 30
        while not ready.exists() and holder.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "the lock holder never started")
        out = self.doctor_output()
        line = next((l for l in out.splitlines() if "is in progress" in l), None)
        self.assertIsNotNone(line, out)
        self.assertTrue(line.startswith("INFO"), line)
        self.assertNotIn("FAIL an interrupted", out)


# Production runs under umask 022. The lock and state trust checks rightly reject the group-writable
# directories a umask of 002 (the Debian default for users) would give these fixtures.
_SAVED_UMASK = None


class InstallerQuiesceTests(unittest.TestCase):
    def test_only_a_running_index_run_the_installer_stops_is_cleared(self):
        text = (CONTROLLER.parents[1] / "install.sh").read_text()
        start = text.index("stop_telemetry_for_migration() {")
        function = text[start:text.index("\n}\n", start) + 3]
        stub = ('''systemctl() {
    case "$1 ${3:-}" in
        "show LoadState") echo loaded ;;
        "show ActiveState") case "${@: -1}" in vesselstack-telemetry-indexer.*) echo activating ;; *) echo inactive ;; esac ;;
        *) echo "$*" >&3 ;;
    esac
}
exec 3>&1
''')
        out = subprocess.run(["bash", "-c", "set -eu\n" + stub + function + "stop_telemetry_for_migration"],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        at = out.index("stop vesselstack-telemetry-indexer.service")
        self.assertEqual("reset-failed vesselstack-telemetry-indexer.service", out[at + 1], out)
        self.assertEqual(1, sum(line.startswith("reset-failed") for line in out), out)


def setUpModule():
    global _SAVED_UMASK
    _SAVED_UMASK = os.umask(0o022)


def tearDownModule():
    if _SAVED_UMASK is not None:
        os.umask(_SAVED_UMASK)


if __name__ == "__main__":
    unittest.main()
