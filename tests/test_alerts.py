import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vesselstack_alerts", ROOT / "scripts" / "vesselstack-alerts.py")
alerts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alerts)

TOKEN = "123456:SECRET-bot-token-value"
HEARTBEAT = "https://hc.example.org/ping/secret-uuid-1234"
CHAT = "987654321"
T0 = 1_800_000_000.0


class FakeIo(alerts.Io):
    def __init__(self):
        self.clock = T0
        self.requests = []
        self.telegram_status = 200
        self.telegram_error = False
        self.voltage = None          # volts for house battery, None = no point
        self.banks = {}              # further battery banks: short name -> volts
        self.point_age = 30          # seconds since newest self point
        self.influx_up = True
        self.ha = {}                 # entity -> state
        self.active = set()          # inactive units are those NOT here; default all active
        self.down = set()
        self.boot = "boot-1"
        self.shutdown = "unknown"
        self.backup = None
        self.heartbeat_error = False
        self.resume_file = None      # a Path for the real Io.resume_pending_age; None = no record
        self.mono = 0.0
        self.up = 1_000_000.0        # seconds since boot; Harness.run() advances it with the clock, a clock step does not
        self.http_cost = 0.0
        self.runtime_dir = None      # tests that need one point it at a temporary directory; never the real /run
        self.free = 100 << 30        # free bytes on the data filesystem; never the test host's disk
        self.uid = 1000
        self.ha_error = False
        self.ha_status = None        # forced HTTP status for every Home Assistant state read
        self.influx_status = 200     # forced HTTP status for every InfluxDB query
        self.ha_raw = None           # forced raw body for every Home Assistant state read

    def now(self):
        return self.clock

    def monotonic(self):
        return self.mono

    def uptime(self):
        return self.up

    def disk_free(self, path):
        return self.free

    def euid(self):
        return self.uid

    def http(self, method, url, headers=None, body=None, timeout=10):
        self.requests.append((method, url))
        self.mono += self.http_cost
        if "://" not in url:         # malformed URL: go through the real transport, which must turn it into OSError
            return alerts.Io.http(self, method, url, headers, body, timeout)
        if "api.telegram.org" in url:
            if self.telegram_error:
                raise OSError("timed out")
            return self.telegram_status, b'{"ok": false, "description": "Bad Request"}'
        if url.startswith("https://hc.example.org") or url.startswith("https://hc2.example.org"):
            if self.heartbeat_error:
                raise OSError("down")
            return 200, b"OK"
        if "/api/v2/query" in url:
            if not self.influx_up:
                raise OSError("refused")
            if self.influx_status != 200:
                return self.influx_status, b""
            query = json.loads(body)["query"]
            if "electrical" in query:
                banks = dict(self.banks)
                if self.voltage is not None:
                    banks["house"] = self.voltage
                if not banks:
                    return 200, b""
                rows = "".join(",,0,2027-01-01T00:00:00Z,%s,value,electrical.batteries.%s.voltage,true\n" % (v, n) for n, v in banks.items())
                return 200, (",result,table,_time,_value,_field,_measurement,self\n" + rows).encode()
            stamp = alerts.dt.datetime.fromtimestamp(self.clock - self.point_age, alerts.dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return 200, (",result,table,_time,_value,_field,_measurement\n,,0,%s,1,value,x\n" % stamp).encode()
        if "/api/states/" in url:
            if self.ha_error:
                raise OSError("ha down")
            if self.ha_status:
                return self.ha_status, b""
            if self.ha_raw is not None:
                return 200, self.ha_raw
            entity = url.rsplit("/", 1)[1]
            if entity not in self.ha:
                return 404, b""
            return 200, json.dumps({"state": self.ha[entity]}).encode()
        if url.endswith("/health") and not self.influx_up:
            raise OSError("refused")
        return 200, b"ok"

    def unit_active(self, unit):
        return unit not in self.down

    def unit_failed(self, unit):
        return unit in getattr(self, "failed", set())

    def backup_running(self):
        return "vesselstack-backup.service" in self.down

    def boot_id(self):
        return self.boot

    def previous_shutdown(self):
        return self.shutdown

    def read_json(self, path):
        return self.backup

    def resume_pending_age(self, now):
        return None if self.resume_file is None else alerts.Io.resume_pending_age(self, now)

    def telegram_texts(self):
        return [m for m in self.sent]

    @property
    def sent(self):
        return [u for m, u in self.requests if "api.telegram.org" in u]


def settings(**extra):
    base = {"ALERTS_ENABLE": "true", "ALERT_TELEGRAM_CHAT_IDS": CHAT, "TELEGRAM_BOT_TOKEN": TOKEN,
            "SIGNALK_MODE": "docker", "SIGNALK_DATAPATH_AUTOCONFIG": "true", "TELEMETRY_INDEXER_ENABLE": "false",
            "ALERT_REPEAT_MINUTES": "60", "ALERT_STALE_DATA_MINUTES": "15"}
    base.update(extra)
    return base


class Harness:
    def __init__(self, test, **extra):
        self.dir = Path(tempfile.mkdtemp())
        test.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.io, self.extra = FakeIo(), extra
        self.state_path = self.dir / "alerts" / "state.json"
        self.err = io.StringIO()
        self.messages = []
        self.telegram_bodies = []
        orig = self.io.http

        def capture(method, url, headers=None, body=None, timeout=10):
            if "api.telegram.org" in url and body:
                self.telegram_bodies.append(json.loads(body)["text"])
            return orig(method, url, headers, body, timeout)
        self.io.http = capture

    def run(self, advance=0, **extra):
        self.io.clock += advance
        self.io.up += advance
        merged = settings(**{**self.extra, **extra})
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = alerts.run(merged, self.io, self.state_path, lambda m: stderr.write(m + "\n"), None)
        self.err.write(stderr.getvalue())
        self.out = stdout.getvalue()
        return code

    def state(self):
        return json.loads(self.state_path.read_text())

    def texts(self):
        return list(self.telegram_bodies)


class ResumePendingTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT)
        self.record = self.h.dir / "resume-pending"
        self.h.io.resume_file = self.record

    def write(self, age_s, started=True, text=None):
        stamp = alerts.iso(T0 - age_s)
        self.record.write_text(text if text is not None else "format=1\nid=x\noperation=backup\n" + ("started=%s\n" % stamp if started else ""))
        import os
        os.utime(self.record, (T0 - age_s, T0 - age_s))

    def ping(self):
        return [u for m, u in self.h.io.requests if u.startswith("https://hc.example.org")][-1]

    def test_recent_record_raises_nothing(self):
        self.write(300)
        self.h.run()
        self.assertEqual(self.h.texts(), [])
        self.assertEqual(self.ping(), HEARTBEAT)

    def test_old_record_alerts_once_and_fails_heartbeat(self):
        self.write(20 * 60)
        self.h.run()
        self.assertEqual(len(self.h.texts()), 1)
        self.assertIn("Run: sudo vesselstackctl resume", self.h.texts()[0])
        self.assertEqual(self.ping(), HEARTBEAT + "/fail")
        self.h.run(60)
        self.assertEqual(len(self.h.texts()), 1)

    def test_nothing_while_backup_runs(self):
        self.write(20 * 60)
        self.h.io.down = {"vesselstack-backup.service"}
        self.h.run()
        self.assertEqual(self.h.texts(), [])
        self.assertEqual(self.ping(), HEARTBEAT)

    def test_removed_record_sends_recovery(self):
        self.write(20 * 60)
        self.h.run()
        self.record.unlink()
        self.h.run(60)
        self.assertEqual(len(self.h.texts()), 2)
        self.assertIn("started again", self.h.texts()[1])
        self.assertEqual(self.h.state()["alerts"], {})
        self.assertEqual(self.ping(), HEARTBEAT)

    def test_malformed_record_falls_back_to_mtime(self):
        self.write(20 * 60, text="started=not-a-time\n\x00garbage")
        self.h.run()
        self.assertEqual(len(self.h.texts()), 1)

    def test_unreadable_record_alerts_by_mtime(self):
        self.write(20 * 60)
        real_open = open

        def deny(path, *a, **k):
            if str(path) == str(self.record):
                raise PermissionError(13, "denied")
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", deny):
            self.h.run()
        self.assertEqual(len(self.h.texts()), 1)

    def test_system_root_override(self):
        io_ = alerts.Io()
        root = self.h.dir / "root" / "var" / "lib" / "vesselstack"
        root.mkdir(parents=True)
        (root / "resume-pending").write_text("started=%s\n" % alerts.iso(T0 - 1200))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            alerts.main(["status", "--data", str(self.h.dir)], {"SYSTEM_ROOT": str(self.h.dir / "root")}, io_)
        self.assertEqual(io_.resume_pending_age(T0), 1200)


class AlertTests(unittest.TestCase):
    def test_disabled_does_nothing(self):
        h = Harness(self)
        h.run(ALERTS_ENABLE="false")
        self.assertEqual(h.io.requests, [])
        self.assertFalse(h.state_path.exists())

    def test_battery_hold_down_then_alert_repeat_and_cleared(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.5
        h.run()
        self.assertEqual(h.texts(), [])                      # first seen, held down
        h.run(60)
        self.assertEqual(h.texts(), [])                      # 60 s < 120 s
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("11.50 V", h.texts()[0])
        self.assertTrue(h.texts()[0].endswith(alerts.DISCLAIMER))
        h.run(60 * 30)
        self.assertEqual(len(h.texts()), 1)                  # not repeated yet
        h.run(60 * 31)
        self.assertEqual(len(h.texts()), 2)                  # repeat after 60 min
        h.io.voltage = 12.8
        h.run(60)
        self.assertEqual(len(h.texts()), 3)
        self.assertIn("recovered", h.texts()[2])
        h.run(60)
        self.assertEqual(len(h.texts()), 3)                  # cleared message only once
        self.assertEqual(h.state()["alerts"], {})

    def test_battery_recovers_before_hold_down_sends_nothing(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.io.voltage = 13.0
        h.run(60)
        self.assertEqual(h.texts(), [])
        self.assertEqual(h.state()["alerts"], {})

    def test_blank_threshold_means_alert_off(self):
        h = Harness(self)
        h.io.voltage = 1.0
        h.run()
        h.run(300)
        self.assertEqual(h.texts(), [])

    def test_stale_data(self):
        h = Harness(self)
        h.io.point_age = 20 * 60
        h.run()
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("15 minutes", h.texts()[0])
        h.io.point_age = 10
        h.run(60)
        self.assertIn("flowing again", h.texts()[-1])

    def test_stale_not_checked_without_datapath(self):
        h = Harness(self, SIGNALK_MODE="existing")
        h.io.point_age = 99999
        h.run()
        self.assertEqual(h.texts(), [])

    def test_bilge_and_shore_power_entities(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", ALERT_SHORE_POWER_ENTITY="binary_sensor.shore",
                    HOME_ASSISTANT_TOKEN="ha-token-1234")
        h.io.ha = {"binary_sensor.bilge": "on", "binary_sensor.shore": "unavailable"}
        h.io.ha = {"binary_sensor.bilge": "on", "binary_sensor.shore": "off"}
        h.run()
        self.assertEqual(len(h.texts()), 1)                  # bilge: first poll; shore still held 60 s
        self.assertIn("Bilge", h.texts()[0])
        h.run(60)
        self.assertEqual(len(h.texts()), 2)
        self.assertIn("Shore power lost", h.texts()[1])
        h.io.ha = {"binary_sensor.bilge": "off", "binary_sensor.shore": "on"}
        h.run(60)
        self.assertEqual(len(h.texts()), 2)                  # both all-clears must first stay that way
        h.run(alerts.CLEAR_HOLD_S)
        self.assertEqual(len(h.texts()), 4)

    def test_component_down_is_held_down_and_cleared(self):
        h = Harness(self)
        h.io.down = {"vesselstack-chat.service"}
        h.run()
        h.run(120)
        self.assertEqual(h.texts(), [])
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("vesselstack-chat.service is down", h.texts()[0])
        h.io.down = set()
        h.run(60)
        self.assertIn("back up", h.texts()[-1])

    def test_influx_down_probe(self):
        h = Harness(self)
        h.io.influx_up = False
        h.run()
        h.run(200)
        self.assertTrue(any("InfluxDB is down" in t for t in h.texts()))

    def test_stack_checks_paused_during_backup(self):
        h = Harness(self)
        h.io.down = {"vesselstack-backup.service"}
        h.run()
        h.run(600)
        self.assertEqual(h.texts(), [])

    def test_boot_change(self):
        h = Harness(self)
        h.run()
        self.assertEqual(h.texts(), [])                      # first run just records the boot id
        h.io.boot, h.io.shutdown = "boot-2", "unclean"
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("restarted", h.texts()[0])
        self.assertIn("not clean", h.texts()[0])
        h.run(60)
        self.assertEqual(len(h.texts()), 1)

    def test_boot_change_unknown_shutdown(self):
        h = Harness(self)
        h.run()
        h.io.boot = "boot-2"
        h.run(60)
        self.assertIn("unknown", h.texts()[0])

    def test_backup_failure_alerts_once_per_finished_at(self):
        h = Harness(self)
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-01T03:30:00Z"}
        h.run()
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("backup failed", h.texts()[0])
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-02T03:30:00Z"}
        h.run(60)
        self.assertEqual(len(h.texts()), 2)
        h.io.backup = {"result": "skipped_busy", "exit_status": 75, "finished_at": "2027-01-03T03:30:00Z"}
        h.run(60)
        self.assertEqual(len(h.texts()), 2)

    def test_stale_backup(self):
        h = Harness(self, VESSELSTACK_BACKUP_SCHEDULE="daily")
        old = alerts.iso(T0 - 3 * 86400)
        h.io.backup = {"result": "success", "finished_at": old, "last_success_at": old}
        h.run()
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("No successful scheduled backup", h.texts()[0])
        fresh = alerts.iso(T0 - 3600)
        h2 = Harness(self, VESSELSTACK_BACKUP_SCHEDULE="daily")
        h2.io.backup = {"result": "success", "finished_at": fresh, "last_success_at": fresh}
        h2.run()
        self.assertEqual(h2.texts(), [])
        h3 = Harness(self, VESSELSTACK_BACKUP_SCHEDULE="off")
        h3.io.backup = {"result": "success", "finished_at": old, "last_success_at": old}
        h3.run()
        self.assertEqual(h3.texts(), [])

    def test_schedule_with_no_success_alerts_after_two_intervals(self):
        h = Harness(self, VESSELSTACK_BACKUP_SCHEDULE="daily")
        h.run()
        self.assertEqual(h.texts(), [])
        self.assertTrue(h.state()["schedule_first_seen"])
        h.run(2 * 86400 - 60)
        self.assertEqual(h.texts(), [])
        h.run(120)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("none has succeeded since", h.texts()[0])
        h.io.backup = {"result": "success", "finished_at": alerts.iso(h.io.clock), "last_success_at": alerts.iso(h.io.clock)}
        h.run(60)
        self.assertIn("succeeding again", h.texts()[-1])
        self.assertNotIn("schedule_first_seen", h.state())

    def test_undelivered_alert_that_clears_is_reported_once(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.io.telegram_error = True
        h.run()
        h.run(60)
        h.io.ha = {"binary_sensor.bilge": "off"}
        h.run(60)
        self.assertEqual(len(h.state()["queued"]), 1)
        self.assertNotIn("bilge", h.state()["alerts"])
        h.io.telegram_error = False
        before = len(h.texts())      # failed attempts are captured too
        h.run(60)
        self.assertEqual(len(h.texts()), before + 1)
        self.assertIn("could not be delivered at the time", h.texts()[-1])
        self.assertEqual(h.state()["queued"], {})
        h.run(60)
        self.assertEqual(len(h.texts()), before + 1)

    def test_alert_cleared_before_hold_is_not_reported(self):
        h = Harness(self)
        h.io.down = {"vesselstack-chat.service"}
        h.run()
        h.io.down = set()
        h.run(60)
        self.assertEqual(h.texts(), [])
        self.assertEqual(h.state()["queued"], {})

    def test_cycling_alert_is_not_reannounced_within_thirty_minutes(self):
        # A stopped unit, not the bilge or shore power: suppressing those left the all-clear as the owner's last
        # message while the alarm was back, so they are exempt (see BilgeCyclingTests and ShorePowerTests).
        h = Harness(self)
        unit = {"vesselstack-chat.service"}
        h.io.down = unit
        h.run()
        h.run(180)
        self.assertEqual(len(h.texts()), 1)
        h.io.down = set()
        h.run(60)
        self.assertEqual(len(h.texts()), 2)
        h.io.down = unit
        h.run(60)
        h.run(200)                                            # past its own hold: only the suppression keeps it quiet
        self.assertEqual(len(h.texts()), 2)
        self.assertEqual(h.state()["queued"], {})
        h.run(1800)
        self.assertEqual(len(h.texts()), 3)

    def test_per_chat_failures_are_recorded_and_offline_logs_one_line(self):
        h = Harness(self, ALERT_TELEGRAM_CHAT_IDS="111,222", ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.io.telegram_error = True
        h.run()
        chats = h.state()["last_send"]["chats"]
        self.assertEqual(sorted(chats), ["111", "222"])
        self.assertFalse(chats["111"]["ok"])
        self.assertEqual(len([line for line in h.err.getvalue().splitlines() if line.strip()]), 1)

    def test_firewall_unit_is_watched_only_when_enabled_and_only_when_failed(self):
        h = Harness(self, VESSELSTACK_FIREWALL_ENABLE="true")
        h.io.down = {"vesselstack-firewall.service", "vesselstack-firewall-early.service"}
        h.run()
        h.run(400)
        self.assertEqual(h.texts(), [])           # inactive is not failed
        h.io.failed = {"vesselstack-firewall.service"}
        h.run(60)
        h.run(400)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("vesselstack-firewall.service is down", h.texts()[0])
        self.assertNotIn("firewall-early", h.texts()[0])
        h2 = Harness(self)
        h2.io.failed = {"vesselstack-firewall.service"}
        h2.run()
        h2.run(400)
        self.assertEqual(h2.texts(), [])

    def test_socketcan_unit_retries_on_failure(self):
        text = (Path(alerts.__file__).resolve().parent.parent / "systemd" / "vesselstack-socketcan.service.in").read_text()
        self.assertIn("Type=oneshot", text)
        self.assertIn("RemainAfterExit=yes", text)
        self.assertIn("Restart=on-failure", text)
        self.assertIn("RestartSec=15", text)

    def test_heartbeat_success_and_fail(self):
        h = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.run()
        pings = [u for m, u in h.io.requests if u.startswith("https://hc.example.org")]
        self.assertEqual(pings, [HEARTBEAT])
        h.io.down = {"vesselstack-chat.service"}
        h.run(60)
        h.run(200)
        pings = [u for m, u in h.io.requests if u.startswith("https://hc.example.org")]
        self.assertEqual(pings[-1], HEARTBEAT + "/fail")
        h.io.heartbeat_error = True
        h.run(60)
        self.assertNotIn(HEARTBEAT, h.err.getvalue())

    def test_telegram_failure_keeps_state_and_retries(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.io.telegram_error = True
        h.run()
        self.assertEqual(h.run(60), 0)
        state = h.state()
        self.assertEqual(state["alerts"]["bilge"]["last_sent"], "")
        self.assertFalse(state["last_send"]["ok"])
        h.io.telegram_error = False
        h.run(60)
        self.assertTrue(h.state()["alerts"]["bilge"]["last_sent"])
        self.assertTrue(h.state()["last_send"]["ok"])

    def test_telegram_http_error_recorded(self):
        h = Harness(self)
        h.io.telegram_status = 403
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-01T03:30:00Z"}
        h.run()
        self.assertIn("403", h.state()["last_send"]["error"])
        self.assertNotIn("backup", h.state()["events"])

    def test_only_sendmessage_is_used(self):
        h = Harness(self)
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-01T03:30:00Z"}
        h.run()
        self.assertTrue(h.io.sent)
        self.assertTrue(all(u.endswith("/sendMessage") for u in h.io.sent))
        self.assertFalse(any("getUpdates" in u for _, u in h.io.requests))

    def test_secrets_never_printed(self):
        h = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT, ALERT_BATTERY_LOW_V="12", HOME_ASSISTANT_TOKEN="ha-token-1234")
        h.io.telegram_error = True
        h.io.voltage = 10.0
        h.io.down = {"vesselstack-chat.service"}
        h.run()
        h.run(300)
        h.io.heartbeat_error = True
        h.run(60)
        combined = h.err.getvalue() + h.out
        for secret in (TOKEN, HEARTBEAT, CHAT, "ha-token-1234", "SECRET-bot-token"):
            self.assertNotIn(secret, combined)

    def test_main_status_and_doctor_never_print_secrets(self):
        with tempfile.TemporaryDirectory() as data:
            env = {**settings(ALERT_HEARTBEAT_URL=HEARTBEAT, ALERT_BATTERY_LOW_V="12"), "VESSELSTACK_DATA": data}
            for command in ("status", "doctor"):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(alerts.main([command], env, FakeIo()), 0)
                for secret in (TOKEN, HEARTBEAT, CHAT):
                    self.assertNotIn(secret, out.getvalue() + err.getvalue())

    def test_test_command_reports_failure_without_secrets_and_records_it(self):
        with tempfile.TemporaryDirectory() as data:
            fake = FakeIo()
            fake.telegram_error = True
            env = {**settings(), "VESSELSTACK_DATA": data}
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(alerts.main(["test"], env, fake), 1)
            self.assertIn("FAILED", out.getvalue())
            self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())
            last = json.loads((Path(data) / "alerts" / "state.json").read_text())["last_send"]
            self.assertFalse(last["ok"])
            fake.telegram_error = False
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(alerts.main(["test"], env, fake), 0)

    def test_doctor_warnings_and_exit_status(self):
        with tempfile.TemporaryDirectory() as data:
            env = {"ALERTS_ENABLE": "true", "VESSELSTACK_DATA": data}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(alerts.main(["doctor"], env, FakeIo()), 0)
            self.assertIn("ALERT_TELEGRAM_CHAT_IDS", out.getvalue())
            self.assertIn("bot token", out.getvalue())
            self.assertTrue(all(line.startswith("WARN") for line in out.getvalue().splitlines()))

    def test_state_is_atomic_and_private_and_corrupt_state_recovers(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12")
        h.io.voltage = 11
        h.run()
        self.assertEqual(h.state_path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(h.state_path.with_name("state.json.tmp").exists())
        h.state_path.write_text("{not json")
        self.assertEqual(h.run(60), 0)
        self.assertTrue(h.state_path.with_name("state.json.corrupt").exists())

    # ---- review fixes
    def bilge(self, **extra):
        return Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345", **extra)

    def test_bilge_single_poll_alerts_immediately(self):
        h = self.bilge()
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.run()
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("Bilge alarm", h.texts()[0])

    def test_bilge_offline_is_not_an_all_clear(self):
        h = self.bilge()
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.run()
        for state in ("unavailable", "unknown", ""):
            h.io.ha = {"binary_sensor.bilge": state}
            h.run(60)
            self.assertIn("bilge", h.state()["alerts"])
            self.assertFalse(any("off again" in t for t in h.texts()))
        h.io.ha_error = True                                  # HA down: also not an all-clear
        h.run(60)
        self.assertIn("bilge", h.state()["alerts"])
        h.io.ha_error = False
        h.io.ha = {"binary_sensor.bilge": "unavailable"}
        h.run(300)
        self.assertTrue(any("sensor not reporting" in t for t in h.texts()))
        self.assertIn("bilge", h.state()["alerts"])
        h.io.ha = {"binary_sensor.bilge": "off"}
        h.run(60)
        self.assertFalse(any("off again" in t for t in h.texts()))   # one off reading is not yet an all-clear
        h.run(alerts.CLEAR_HOLD_S)
        self.assertNotIn("bilge", h.state()["alerts"])
        self.assertTrue(any("off again" in t for t in h.texts()))

    def test_not_reporting_waits_five_minutes_and_404_warns_in_doctor(self):
        h = self.bilge()
        h.run()                                               # entity absent: 404
        h.run(240)
        self.assertEqual(h.texts(), [])
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("not reporting", h.texts()[0])
        self.assertIn("not found", h.texts()[0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            alerts.cmd_doctor(settings(ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345"), h.io, h.state_path, print)
        self.assertIn("entity not found", out.getvalue())

    def test_shore_unavailable_hold_and_wording(self):
        h = Harness(self, ALERT_SHORE_POWER_ENTITY="binary_sensor.shore", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha = {"binary_sensor.shore": "unavailable"}
        h.run()
        h.run(240)
        self.assertEqual(h.texts(), [])
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("sensor not reporting", h.texts()[0])
        self.assertNotIn("lost", h.texts()[0])

    def test_doctor_warns_entity_without_token(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as data, contextlib.redirect_stdout(out):
            env = {**settings(ALERT_SHORE_POWER_ENTITY="binary_sensor.shore"), "VESSELSTACK_DATA": data}
            alerts.main(["doctor"], env, FakeIo())
        self.assertIn("HOME_ASSISTANT_TOKEN is empty", out.getvalue())

    def pings(self, h):
        return [u for m, u in h.io.requests if u.startswith("https://hc.example.org")]

    def test_bilge_without_token_raises_not_working_alert_and_heartbeat_fails(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", ALERT_HEARTBEAT_URL=HEARTBEAT)   # no HOME_ASSISTANT_TOKEN
        h.run()
        h.run(240)
        self.assertEqual(h.texts(), [])                       # held 5 minutes like "not reporting"
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("Bilge alert is not working: Home Assistant token is missing or was rejected, so binary_sensor.bilge cannot be checked.", h.texts()[0])
        self.assertIn("Set a new long-lived access token in Control Panel settings.", h.texts()[0])
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        h.run(60)
        self.assertEqual(len(h.texts()), 1)                   # de-duplicated
        h.run(60 * 61)
        self.assertEqual(len(h.texts()), 2)                   # repeats on ALERT_REPEAT_MINUTES
        self.assertIn("bilge-auth", h.state()["alerts"])
        self.assertNotIn("bilge", h.state()["alerts"])

    def test_ha_401_and_403_raise_not_working_alert(self):
        for status in (401, 403):
            h = Harness(self, ALERT_SHORE_POWER_ENTITY="binary_sensor.shore", HOME_ASSISTANT_TOKEN="t-12345", ALERT_HEARTBEAT_URL=HEARTBEAT)
            h.io.ha_status = status
            h.run()
            h.run(300)
            self.assertEqual(len(h.texts()), 1, status)
            self.assertIn("Shore power alert is not working", h.texts()[0])
            self.assertNotIn("t-12345", h.texts()[0])
            self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")

    def test_active_bilge_alert_survives_rejected_token_and_recovery_clears_both(self):
        h = self.bilge(ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.run()
        self.assertEqual(len(h.texts()), 1)
        h.io.ha_status = 401
        h.run(60)
        h.run(300)
        self.assertIn("bilge", h.state()["alerts"])           # not cleared by a token failure
        self.assertFalse(any("off again" in t for t in h.texts()))
        self.assertTrue(any("Bilge alert is not working" in t for t in h.texts()))
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        h.io.ha_status = None
        h.io.ha = {"binary_sensor.bilge": "off"}
        h.run(60)
        h.run(alerts.CLEAR_HOLD_S)                        # "off again" needs the bilge to stay off
        self.assertEqual(h.state()["alerts"], {})
        self.assertTrue(any("Bilge alert is working again: binary_sensor.bilge can be read." in t for t in h.texts()))
        self.assertTrue(any("off again" in t for t in h.texts()))
        count = len(h.texts())
        h.run(60)
        self.assertEqual(len(h.texts()), count)               # clear message only once
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_transient_ha_failures_do_not_raise_not_working_alert(self):
        h = self.bilge(ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.ha_error = True
        h.run()
        h.run(600)
        h.io.ha_error, h.io.ha_status = False, 503
        h.run(600)
        self.assertEqual(h.texts(), [])
        self.assertEqual(h.state()["alerts"], {})
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_recovery_before_hold_sends_nothing(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge")
        h.run()
        h.run(60, HOME_ASSISTANT_TOKEN="t-12345")
        self.assertEqual(h.texts(), [])
        self.assertEqual(h.state()["alerts"].get("bilge-auth"), None)

    def test_influx_rejected_token_raises_alert_and_recovers(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0", ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.influx_status = 401
        h.run()
        h.run(299)
        self.assertEqual(h.texts(), [])
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)
        h.run(1)
        self.assertEqual(len(h.texts()), 1)
        self.assertTrue(h.texts()[0].startswith("Battery and stale-data alerts are not working: InfluxDB rejected the read token."))
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        h.io.influx_status = 503                              # transient: alert kept, nothing new
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        h.io.influx_status = 200
        h.run(60)
        self.assertEqual(len(h.texts()), 2)
        self.assertIn("working again", h.texts()[1])
        self.assertEqual(h.state()["alerts"], {})
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_influx_rejected_token_ignored_when_no_influx_check_configured(self):
        h = Harness(self, SIGNALK_MODE="existing")
        h.io.influx_status = 403
        h.run()
        h.run(600)
        self.assertEqual(h.texts(), [])

    def test_clock_backwards_clamps_and_boot_change_reannounces(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        self.assertEqual(len(h.texts()), 1)
        state = h.state()
        state["alerts"]["battery:electrical.batteries.house.voltage"]["last_sent"] = alerts.iso(T0 + 10 * 86400)
        h.state_path.write_text(json.dumps(state))
        h.run(60)                                             # last_sent in the future is clamped to now: not re-sent yet
        self.assertEqual(len(h.texts()), 1)
        self.assertLessEqual(alerts.parse_iso(h.state()["alerts"]["battery:electrical.batteries.house.voltage"]["last_sent"]), h.io.clock)
        h.io.boot = "boot-2"
        h.run(60)
        self.assertTrue(any("restarted" in t for t in h.texts()))
        self.assertEqual(sum("is low" in t for t in h.texts()), 2)   # announced again after the restart

    def test_events_pruned_by_time_not_dict_order(self):
        h = Harness(self)
        h.run()
        state = h.state()
        state["events"] = {f"zz-{i:03d}": alerts.iso(T0 - 1000 + i) for i in range(60)}
        state["events"]["aa-newest"] = alerts.iso(T0 + 500)
        h.state_path.write_text(json.dumps(state))
        h.run(60)
        events = h.state()["events"]
        self.assertEqual(len(events), 50)
        self.assertIn("aa-newest", events)
        self.assertNotIn("zz-000", events)

    def test_heartbeat_fail_when_telegram_fails_and_ok_during_backup(self):
        h = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.telegram_error = True
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-01T03:30:00Z"}
        h.run()
        pings = [u for m, u in h.io.requests if u.startswith("https://hc.example.org")]
        self.assertEqual(pings[-1], HEARTBEAT + "/fail")
        h2 = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT)
        h2.io.down = {"vesselstack-backup.service"}
        h2.run()
        pings = [u for m, u in h2.io.requests if u.startswith("https://hc.example.org")]
        self.assertEqual(pings, [HEARTBEAT])
        h3 = Harness(self, ALERT_HEARTBEAT_URL=HEARTBEAT, TELEGRAM_BOT_TOKEN="")
        h3.run(TELEGRAM_BOT_TOKEN="")
        pings = [u for m, u in h3.io.requests if u.startswith("https://hc.example.org")]
        self.assertEqual(pings[-1], HEARTBEAT + "/fail")

    def test_heartbeat_fail_url_keeps_query(self):
        h = Harness(self, ALERT_HEARTBEAT_URL="https://hc2.example.org/ping/abc/?create=1&x=2")
        h.io.telegram_error = True
        h.io.backup = {"result": "failed", "exit_status": 1, "finished_at": "2027-01-01T03:30:00Z"}
        h.run()
        pings = [u for m, u in h.io.requests if u.startswith("https://hc2.example.org")]
        self.assertEqual(pings[-1], "https://hc2.example.org/ping/abc/fail?create=1&x=2")

    def test_deadline_skips_work_and_saves_after_each_delivery(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.io.http_cost = 40.0                                 # each request burns 40 s of the 90 s budget
        h.io.down = {"vesselstack-chat.service"}
        h.run(200)
        self.assertGreater(h.state()["last_run_skipped"], 0)
        self.assertIn("deadline", h.err.getvalue())
        self.assertEqual(h.state()["last_run_ok"], True)

    def test_orphaned_entries_are_pruned(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        self.assertTrue(h.state()["alerts"])
        h.run(60, ALERT_BATTERY_LOW_V="")
        self.assertEqual(h.state()["alerts"], {})

    def test_battery_data_missing_message(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        h.io.voltage = None                                   # series vanished
        h.run(60)
        self.assertFalse(any("data is missing" in t for t in h.texts()))
        h.run(15 * 60)
        self.assertTrue(any("data is missing" in t for t in h.texts()))

    def test_reactivation_after_failed_clear_restarts(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        h.io.voltage, h.io.telegram_error = 13.0, True
        h.run(60)                                             # clear fails, entry kept
        h.io.voltage, h.io.telegram_error = 11.0, False
        h.run(60)
        self.assertEqual(h.state()["alerts"]["battery:electrical.batteries.house.voltage"]["last_sent"], "")

    def test_dispatcher_health_in_doctor(self):
        h = Harness(self)
        h.run()
        env = settings()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            h.io.clock += 60
            alerts.cmd_doctor(env, h.io, h.state_path, print)
        self.assertEqual(out.getvalue().count("dispatcher"), 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            h.io.clock += 600
            alerts.cmd_doctor(env, h.io, h.state_path, print)
        self.assertIn("more than 5 minutes", out.getvalue())

    def test_unexpected_failure_is_recorded_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as data:
            fake = FakeIo()
            fake.http = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
            env = {**settings(), "VESSELSTACK_DATA": data}
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(alerts.main(["run"], env, fake), 0)
            state = json.loads((Path(data) / "alerts" / "state.json").read_text())
            self.assertFalse(state["last_run_ok"])
            self.assertEqual(state["last_error_class"], "RuntimeError")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                alerts.cmd_doctor(settings(), fake, Path(data) / "alerts" / "state.json", print)
            self.assertIn("last alerts run failed", out.getvalue())

    def test_refuses_root(self):
        fake = FakeIo()
        fake.uid = 0
        with tempfile.TemporaryDirectory() as data, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(alerts.main(["run"], {**settings(), "VESSELSTACK_DATA": data}, fake), 1)
            self.assertFalse((Path(data) / "alerts").exists())
        self.assertIn("refusing", err.getvalue())

    def test_status_and_test_exit_one_on_exception(self):
        with tempfile.TemporaryDirectory() as data:
            (Path(data) / "alerts").mkdir()
            (Path(data) / "alerts" / "state.json").write_text("{}")
            fake = FakeIo()
            fake.now = lambda: (_ for _ in ()).throw(RuntimeError("x"))
            env = {**settings(), "VESSELSTACK_DATA": data}
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(alerts.main(["test"], env, fake), 1)

    def test_state_lock_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as data:
            alerts_dir = Path(data) / "alerts"
            alerts_dir.mkdir()
            (alerts_dir / "state.lock").symlink_to(Path(data) / "elsewhere")
            with self.assertRaises(OSError):
                alerts.open_lock(alerts_dir / "state.json")

    def test_status_does_not_rename_corrupt_state(self):
        with tempfile.TemporaryDirectory() as data:
            d = Path(data) / "alerts"
            d.mkdir()
            (d / "state.json").write_text("{bad")
            with contextlib.redirect_stdout(io.StringIO()):
                alerts.main(["status"], {**settings(), "VESSELSTACK_DATA": data}, FakeIo())
            self.assertTrue((d / "state.json").exists())
            self.assertFalse((d / "state.json.corrupt").exists())

    def test_override_file_supplies_bot_token(self):
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / "boat-chat.env"
            override.write_text("TELEGRAM_BOT_TOKEN='abc:override'\nOTHER=1\n")
            merged = alerts.load_settings({"BOAT_CHAT_ENV": str(override), "TELEGRAM_BOT_TOKEN": "old"}, [])
            self.assertEqual(merged["TELEGRAM_BOT_TOKEN"], "abc:override")
            self.assertNotIn("OTHER", merged)


    # ---- backup pause, input hardening, state repair, InfluxDB query failures
    def test_backup_state_mapping(self):
        for state in ("active", "activating", "deactivating", "reloading"):
            self.assertTrue(alerts.backup_state_is_running(state + "\n"), state)
        for state in ("inactive", "failed", "maintenance", ""):
            self.assertFalse(alerts.backup_state_is_running(state), state)

    def test_real_backup_running_reads_active_state(self):
        def completed(code, out):
            return mock.Mock(returncode=code, stdout=out)
        real = alerts.Io()
        with mock.patch.object(alerts.subprocess, "run", return_value=completed(0, "activating\n")) as run:
            self.assertTrue(real.backup_running())
            self.assertEqual(run.call_args.args[0], ["systemctl", "show", "-p", "ActiveState", "--value", "vesselstack-backup.service"])
        with mock.patch.object(alerts.subprocess, "run", return_value=completed(0, "inactive\n")):
            self.assertFalse(real.backup_running())
        with mock.patch.object(alerts.subprocess, "run", return_value=completed(1, "activating\n")):
            self.assertFalse(real.backup_running())
        with mock.patch.object(alerts.subprocess, "run", side_effect=OSError("no systemctl")):
            self.assertFalse(real.backup_running())

    def test_real_http_turns_bad_urls_and_truncated_answers_into_oserror(self):
        real = alerts.Io()
        for url in ("homeassistant.local:8123/", "http://127.0.0.1:notaport/"):
            with self.assertRaises(OSError) as caught:
                real.http("GET", url)
            self.assertNotIn("homeassistant", str(caught.exception))
        with mock.patch.object(alerts.urllib.request, "urlopen", side_effect=alerts.http.client.IncompleteRead(b"")):
            with self.assertRaises(OSError):
                real.http("GET", "http://127.0.0.1/")

    def test_home_assistant_url_without_scheme_does_not_stop_battery_alert(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0", HOME_ASSISTANT_URL="homeassistant.local:8123", ALERT_BILGE_ENTITY="binary_sensor.bilge",
                    HOME_ASSISTANT_TOKEN="t-12345", ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.voltage = 11.5
        h.run()
        h.run(120)
        self.assertTrue(any("is low" in t for t in h.texts()))
        self.assertTrue(h.state()["last_run_ok"])
        self.assertTrue(self.pings(h))                        # the heartbeat still goes out

    def test_home_assistant_json_list_does_not_abort_run(self):
        h = self.bilge(ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.5
        h.io.ha_raw = b'[1, 2, 3]'
        h.run()
        h.run(120)
        self.assertTrue(any("is low" in t for t in h.texts()))
        self.assertTrue(h.state()["last_run_ok"])
        self.assertEqual(h.err.getvalue(), "")
        h.io.telegram_status = 400                            # a Telegram error body that is a JSON list must not abort either
        orig = h.io.http
        h.io.http = lambda m, u, *a, **k: (400, b"[]") if "api.telegram.org" in u else orig(m, u, *a, **k)
        h.run(60 * 61)
        self.assertTrue(h.state()["last_run_ok"])

    def test_one_failing_check_does_not_stop_the_others(self):
        h = self.bilge(ALERT_BATTERY_LOW_V="12.0", ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.io.voltage = 11.0
        with mock.patch.object(alerts.Probes, "battery_voltages", side_effect=RuntimeError("boom " + TOKEN)):
            h.run()
        self.assertTrue(any("Bilge alarm" in t for t in h.texts()))   # later check still ran and delivered
        self.assertIn("RuntimeError", h.err.getvalue())
        self.assertNotIn("boom", h.err.getvalue())
        self.assertFalse(h.state()["last_run_ok"])
        self.assertEqual(h.state()["last_error_class"], "RuntimeError")
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        h.run(60)                                                       # fault gone: healthy again
        self.assertTrue(h.state()["last_run_ok"])
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_non_dict_alert_entries_are_repaired(self):
        h = self.bilge()
        h.io.ha = {"binary_sensor.bilge": "on"}
        h.run()
        state = h.state()
        state["alerts"] = {"bilge": "garbage", "battery:x": 5, "stale": None}
        h.state_path.write_text(json.dumps(state))
        self.assertEqual(h.run(1900), 0)   # past the 30 minute re-announce interval
        self.assertTrue(h.state()["last_run_ok"])
        self.assertEqual(h.err.getvalue(), "")
        alerts_state = h.state()["alerts"]
        self.assertTrue(all(isinstance(e, dict) for e in alerts_state.values()))
        self.assertEqual(set(alerts_state), {"bilge"})        # re-created as a real entry; the other bad ones are gone
        self.assertEqual(len(h.texts()), 2)                   # the dropped entry was treated as absent: announced again

    def test_influx_query_failure_raises_one_held_alert_and_clears(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0", ALERT_HEARTBEAT_URL=HEARTBEAT)
        h.io.influx_status = 404
        for i in range(120):
            h.run(10)
            if i < 29:                                        # NOT_REPORTING_HOLD_S = 300 s: 29 runs after the first are 290 s
                self.assertEqual(h.texts(), [], i)
                self.assertEqual(self.pings(h)[-1], HEARTBEAT, i)
        failing = [t for t in h.texts() if "not working" in t]
        self.assertEqual(len(h.texts()), 1)
        self.assertEqual(len(failing), 1)
        self.assertTrue(failing[0].startswith("Battery and stale-data alerts are not working: InfluxDB query failed (HTTP 404)."))
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        self.assertIn("influx-query", h.state()["alerts"])
        h.io.influx_status = 200
        h.run(10)
        self.assertEqual(len(h.texts()), 2)
        self.assertIn("working again", h.texts()[1])
        self.assertEqual(h.state()["alerts"], {})
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_influx_query_timeout_is_labelled_and_brief_failure_stays_silent(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        orig = h.io.http
        h.io.http = lambda m, u, *a, **k: (_ for _ in ()).throw(TimeoutError("timed out")) if "/api/v2/query" in u else orig(m, u, *a, **k)
        h.run()
        h.run(300)
        self.assertEqual(len(h.texts()), 1)
        self.assertIn("InfluxDB query failed (timeout).", h.texts()[0])
        h2 = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h2.io.influx_status = 500
        h2.run()
        h2.io.influx_status = 200
        h2.run(60)
        self.assertEqual(h2.texts(), [])
        self.assertEqual(h2.state()["alerts"], {})


if __name__ == "__main__":
    unittest.main()


class ClockAndRebootTests(unittest.TestCase):
    def test_clock_step_does_not_fire_a_hold_early(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.io.clock += 6 * 3600                                # NTP sets the clock; no real time passes
        h.run(60)
        self.assertEqual(h.texts(), [])
        h.run(60)
        self.assertEqual(len(h.texts()), 1)

    def test_clock_step_at_boot_raises_no_component_or_stale_alert(self):
        h = Harness(self)
        h.io.up = 120.0
        h.io.influx_up = False
        h.run()
        h.io.clock += 6 * 3600
        h.run(60)
        self.assertEqual(h.texts(), [])
        h.io.influx_up, h.io.point_age = True, 6 * 3600       # points stamped before the step look six hours old
        h.run(60)
        self.assertEqual(h.texts(), [])

    def test_a_pending_hold_restarts_after_a_reboot(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.io.boot, h.io.up = "boot-2", 130.0
        h.run(3600)
        self.assertFalse(any("is low" in t for t in h.texts()))
        h.run(120)
        self.assertTrue(any("is low" in t for t in h.texts()))

    def test_unreadable_state_does_not_raise_a_held_alert(self):
        h = Harness(self, ALERT_SHORE_POWER_ENTITY="binary_sensor.shore", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha = {"binary_sensor.shore": "off"}
        h.run()
        h.io.ha_error = True
        h.run(30)
        self.assertFalse(any("Shore power lost" in t for t in h.texts()))

    def test_delivered_alert_is_not_called_undelivered_after_a_reboot(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        h.io.boot, h.io.up, h.io.voltage = "boot-2", 130.0, 13.0
        h.run(600)
        self.assertFalse(any("could not be delivered" in t for t in h.texts()), h.texts())
        self.assertTrue(any("recovered" in t for t in h.texts()), h.texts())

    def test_alert_sent_before_an_upgrade_and_reboot_is_not_called_undelivered(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 11.0
        h.run()
        h.run(120)
        state = h.state()
        for entry in state["alerts"].values():
            del entry["delivered"]                            # as 0.19.0 wrote it
        h.state_path.write_text(json.dumps(state))
        h.io.boot, h.io.up, h.io.voltage = "boot-2", 130.0, 13.0
        h.run(600)
        self.assertFalse(any("could not be delivered" in t for t in h.texts()), h.texts())
        self.assertTrue(any("recovered" in t for t in h.texts()), h.texts())


class StorageFailureTests(unittest.TestCase):
    def harness(self, runtime=True, **extra):
        extra.setdefault("ALERT_HEARTBEAT_URL", HEARTBEAT)
        h = Harness(self, **extra)
        if runtime:
            (h.dir / "run").mkdir(mode=0o700)
            h.io.runtime_dir = str(h.dir / "run")
        return h

    @contextlib.contextmanager
    def full_disk(self):
        with mock.patch.object(alerts, "save_state", side_effect=OSError(28, "No space left on device")):
            yield

    def pings(self, h):
        return [u for m, u in h.io.requests if u.startswith("https://hc.example.org")]

    def count(self, h, text):
        return sum(text in t for t in h.texts())

    def test_failed_save_keeps_hold_timers_and_does_not_repeat(self):
        h = self.harness(ALERT_BATTERY_LOW_V="12.0")
        h.run()                                               # a good primary state to fall back from
        h.io.voltage = 11.0
        with self.full_disk():
            for _ in range(30):
                self.assertEqual(h.run(60), 0)
                self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        self.assertEqual(self.count(h, "is low"), 1)
        self.assertEqual(self.count(h, "Alert storage is failing"), 1)
        self.assertEqual(len(h.texts()), 2)
        mode = (h.dir / "run" / "state.json").stat().st_mode
        self.assertEqual(mode & 0o777, 0o600)
        h.run(60)                                             # saving works again
        self.assertEqual(len(h.texts()), 2)
        self.assertFalse((h.dir / "run" / "state.json").exists())
        h.run(300)
        self.assertEqual(self.count(h, "Alert storage is working again"), 1)
        self.assertEqual(self.count(h, "is low"), 1)
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)

    def test_fallback_is_chosen_by_what_it_replaced_not_by_the_clock(self):
        h = self.harness()
        h.run()
        old = alerts.load_state(h.state_path)
        old["marker"] = "fallback"
        self.assertTrue(alerts.save_fallback(h.state_path, old, h.io.runtime_dir))
        self.assertEqual(alerts.load_state(h.state_path, runtime=h.io.runtime_dir)["marker"], "fallback")
        newer = dict(old, marker="primary", last_run_at=alerts.iso(T0 - 86400 * 365))
        alerts.save_state(h.state_path, newer)                # a later write, with an earlier clock
        self.assertEqual(alerts.load_state(h.state_path, runtime=h.io.runtime_dir)["marker"], "primary")

    def test_symlinked_or_shared_runtime_directory_is_refused(self):
        h = self.harness()
        target = h.dir / "elsewhere"
        target.write_text("keep")
        (h.dir / "run" / "state.json.tmp").symlink_to(target)
        self.assertFalse(alerts.save_fallback(h.state_path, alerts.empty_state(), h.io.runtime_dir))
        self.assertEqual(target.read_text(), "keep")
        (h.dir / "link").symlink_to(h.dir / "run")
        self.assertIsNone(alerts.open_runtime_dir(str(h.dir / "link")))
        (h.dir / "run").chmod(0o777)
        self.assertIsNone(alerts.open_runtime_dir(h.io.runtime_dir))

    def test_both_locations_failing_still_alerts_without_a_message_every_minute(self):
        h = self.harness(runtime=False, ALERT_BATTERY_LOW_V="12.0", ALERT_BILGE_ENTITY="binary_sensor.bilge",
                         HOME_ASSISTANT_TOKEN="t-12345")
        h.run()
        h.io.voltage, h.io.ha = 11.0, {"binary_sensor.bilge": "on"}
        h.io.up = 900 * 100 + 100
        with self.full_disk():
            for _ in range(30):
                h.run(60)
        self.assertEqual(self.count(h, "Bilge alarm"), 30)    # the one alert that is never throttled
        self.assertEqual(self.count(h, "is low"), 2)
        self.assertEqual(self.count(h, "Alert storage is failing"), 2)
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")

    def test_main_evaluates_alerts_on_a_read_only_disk(self):
        h = self.harness(ALERT_BATTERY_LOW_V="12.0")
        h.run()
        h.io.voltage = 11.0
        real_open = alerts.os.open

        def read_only(path, flags, *args, **kwargs):
            if flags & alerts.os.O_WRONLY and str(path).endswith("state.lock"):
                raise OSError(30, "Read-only file system")
            return real_open(path, flags, *args, **kwargs)

        env = {**settings(**h.extra), "VESSELSTACK_DATA": str(h.dir)}
        with self.full_disk(), mock.patch.object(alerts.os, "open", read_only), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(alerts.main(["run"], env, h.io), 0)
        self.assertEqual(self.count(h, "Alert storage is failing"), 1)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_real_save_failure_falls_back_and_recovers(self):
        h = self.harness(ALERT_BATTERY_LOW_V="12.0")
        env = {**settings(**h.extra), "VESSELSTACK_DATA": str(h.dir)}
        err = io.StringIO()

        def run(times):
            for _ in range(times):
                h.io.clock += 60
                h.io.up += 60
                with contextlib.redirect_stderr(err):
                    self.assertEqual(alerts.main(["run"], env, h.io), 0)

        run(1)
        directory, fallback = h.state_path.parent, h.dir / "run" / "state.json"
        h.io.voltage = 11.0
        directory.chmod(0o500)                                # the real open of state.json.tmp now fails
        self.addCleanup(directory.chmod, 0o700)
        run(10)
        self.assertTrue(fallback.exists())
        self.assertEqual(self.pings(h)[-1], HEARTBEAT + "/fail")
        self.assertEqual(self.count(h, "is low"), 1)
        self.assertEqual(self.count(h, "Alert storage is failing"), 1)
        directory.chmod(0o700)
        run(7)
        self.assertFalse(fallback.exists())
        self.assertEqual(self.pings(h)[-1], HEARTBEAT)
        self.assertEqual(self.count(h, "Alert storage is working again"), 1)
        self.assertEqual(self.count(h, "is low"), 1)
        self.assertEqual(len(h.texts()), 3)

    def test_unit_keeps_the_runtime_directory(self):
        unit = (ROOT / "systemd" / "vesselstack-alerts.service.in").read_text()
        self.assertIn("RuntimeDirectory=vesselstack-alerts\n", unit)
        self.assertIn("RuntimeDirectoryPreserve=yes\n", unit)


class BilgeCyclingTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345")

    def read(self, state, advance=60):
        self.h.io.ha = {"binary_sensor.bilge": state}
        self.h.run(advance)

    def kinds(self):
        return ["on" if "Bilge alarm" in t else "off" if "off again" in t else t for t in self.h.texts()]

    def test_brief_off_then_on_never_leaves_off_as_the_last_message(self):
        self.read("on", 0)
        self.read("off")
        for _ in range(45):
            self.read("on")
        self.assertEqual(self.kinds(), ["on"])

    def test_on_again_after_an_off_message_is_announced_at_once(self):
        self.read("on", 0)
        self.read("off")
        self.read("off", 300)
        self.read("on")
        self.assertEqual(self.kinds(), ["on", "off", "on"])

    def test_pump_cycling_does_not_spam(self):
        self.read("on", 0)
        for _ in range(12):                                    # two hours: on 1 minute in every 10
            for _ in range(9):
                self.read("off")
            self.read("on")
        self.assertEqual(self.kinds(), ["on", "off", "on", "on"])   # the last one is the hourly reminder
        for _ in range(32):
            self.read("off")
        self.assertEqual(self.kinds(), ["on", "off", "on", "on", "off"])

    def test_off_must_be_continuous(self):
        self.read("on", 0)
        self.read("off")
        self.read("off", 200)
        self.read("unavailable")
        self.read("off", 200)
        self.read("off", 200)
        self.assertEqual(self.kinds(), ["on"])
        self.read("off", 100)
        self.assertEqual(self.kinds(), ["on", "off"])


class NotReportingTests(unittest.TestCase):
    def count(self, h, text):
        return sum(text in t for t in h.texts())

    def test_battery_limit_with_no_reading_ever_is_reported_once_and_recovers(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.run()
        h.run(840)
        self.assertEqual(h.texts(), [])                       # normal startup
        h.run(60)
        h.run(60)
        self.assertEqual(self.count(h, "Battery not reporting"), 1)
        self.assertEqual(len(h.texts()), 1)
        h.io.voltage = 12.8
        h.run(60)
        self.assertEqual(self.count(h, "readings are arriving"), 1)
        h.io.voltage = None
        h.run(3600)
        self.assertEqual(self.count(h, "Battery not reporting"), 1)   # seen once: not "never"

    def test_battery_hold_starts_again_after_a_backup(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.run()
        h.io.down = {"vesselstack-backup.service"}
        h.run(3600)
        h.io.down = set()
        h.run(60)
        self.assertEqual(h.texts(), [])

    def test_unreadable_entity_with_front_page_up_is_reported_and_recovers(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", ALERT_SHORE_POWER_ENTITY="binary_sensor.shore",
                    HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha_error = True
        h.run()
        h.run(1740)
        self.assertEqual(h.texts(), [])
        h.run(60)
        h.run(60)
        self.assertEqual(self.count(h, "Bilge sensor not reporting"), 1)
        self.assertEqual(self.count(h, "Shore power sensor not reporting"), 1)
        h.io.ha_error, h.io.ha = False, {"binary_sensor.bilge": "off", "binary_sensor.shore": "on"}
        h.run(60)
        self.assertEqual(self.count(h, "is reporting again"), 2)

    def test_home_assistant_down_is_not_reported_as_a_sensor_fault(self):
        h = Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", HOME_ASSISTANT_TOKEN="t-12345")
        h.io.ha_error = True
        real = h.io.http

        def down(method, url, *args):
            if url.endswith(":8123/"):
                raise OSError("refused")
            return real(method, url, *args)
        h.io.http = down
        h.run()
        h.run(7200)
        h.run(60)
        self.assertEqual(self.count(h, "sensor not reporting"), 0)

    def unreachable_home_assistant(self, h):
        real = h.io.http

        def down(method, url, *args):
            if url.endswith(":8123/") and h.io.ha_error:
                h.io.requests.append((method, url))
                raise OSError("refused")
            return real(method, url, *args)
        h.io.http = down

    def remote(self, **extra):
        return Harness(self, ALERT_BILGE_ENTITY="binary_sensor.bilge", ALERT_SHORE_POWER_ENTITY="binary_sensor.shore",
                       HOME_ASSISTANT_TOKEN="t-12345", VESSELSTACK_DISABLED_COMPONENTS="homeassistant", **extra)

    def test_unreachable_home_assistant_elsewhere_is_reported_once_and_recovers(self):
        h = self.remote()
        h.io.ha_error = True
        self.unreachable_home_assistant(h)
        h.run()
        h.run(1740)
        self.assertEqual(h.texts(), [])
        h.run(60)
        h.run(60)
        for label, entity in (("Bilge", "binary_sensor.bilge"), ("Shore power", "binary_sensor.shore")):
            self.assertIn(f"{label} sensor not reporting: Home Assistant cannot be reached, so {entity} cannot be checked "
                          "and this alert cannot warn you.", "\n".join(h.texts()))
        self.assertEqual(len(h.texts()), 2)
        self.assertEqual(sum(url.endswith(":8123/") for _m, url in h.io.requests), 4)   # one probe a run
        h.io.ha_error, h.io.ha = False, {"binary_sensor.bilge": "off", "binary_sensor.shore": "on"}
        h.run(60)
        self.assertEqual(self.count(h, "is reporting again"), 2)

    def test_unreadable_then_unreachable_is_one_message_and_the_repeat_is_true(self):
        h = self.remote()
        h.io.ha_error = True
        h.run()
        h.run(1800)
        self.assertEqual(self.count(h, "although Home Assistant is answering"), 2)
        self.unreachable_home_assistant(h)
        h.run(60)
        self.assertEqual(len(h.texts()), 2)
        h.run(3600)
        self.assertEqual(self.count(h, "cannot be reached"), 2)

    def test_the_unreachable_timer_stops_for_a_backup(self):
        h = self.remote()
        h.io.ha_error = True
        self.unreachable_home_assistant(h)
        h.run()
        h.io.down = {"vesselstack-backup.service"}
        h.run(3600)
        h.io.down = set()
        h.run(60)
        self.assertEqual(h.texts(), [])

    def test_a_deadline_keeps_the_unreachable_timer_running(self):
        h = self.remote()
        h.io.ha_error = True
        self.unreachable_home_assistant(h)
        h.run()
        real = h.io.http

        def slow(method, url, *args):
            if "/api/states/" in url:
                h.io.mono += alerts.RUN_DEADLINE_S + 1
            return real(method, url, *args)
        h.io.http = slow
        h.run(900)
        self.assertIn("bilge", h.state()["ha_unreadable"])

    def test_influxdb_turned_off_after_it_worked_is_reported(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        h.io.voltage = 12.8
        h.run()
        h.io.influx_up = False
        off = {"VESSELSTACK_DISABLED_COMPONENTS": "influxdb"}
        h.run(60, **off)
        h.run(840, **off)
        self.assertEqual(h.texts(), [])
        h.run(60, **off)
        h.run(60, **off)
        self.assertEqual([t.split("\n")[0] for t in h.texts()], [
            "Battery not reporting: a low-battery alert is set, but InfluxDB is turned off, so it cannot warn you."])
        h.io.influx_up = True
        h.io.voltage = None
        h.run(3600)                      # on again with no reading: it must not still say "turned off"
        self.assertEqual(self.count(h, "InfluxDB is turned off"), 1)
        self.assertEqual(self.count(h, "no battery voltage is being received"), 1)
        h.io.voltage = 12.8
        h.run(60)
        self.assertEqual(self.count(h, "readings are arriving"), 1)

    def test_nothing_configured_reports_nothing(self):
        h = Harness(self)
        h.io.ha_error = True
        h.run()
        h.run(7200)
        self.assertEqual(h.texts(), [])

    def test_invalid_entity_id_is_reported(self):
        h = Harness(self, ALERT_BILGE_ENTITY="Bilge Pump", HOME_ASSISTANT_TOKEN="t-12345")
        h.run()
        h.run(300)
        self.assertEqual(self.count(h, "not a valid Home Assistant entity id"), 1)


class ShorePowerTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self, ALERT_SHORE_POWER_ENTITY="binary_sensor.shore", HOME_ASSISTANT_TOKEN="t-12345",
                         ALERT_REPEAT_MINUTES="1440")

    def read(self, state, minutes=1):
        """One poll a minute for this many minutes."""
        self.h.io.ha = {"binary_sensor.shore": state}
        for _ in range(minutes):
            self.h.run(60)

    def kinds(self):
        return ["lost" if "power lost" in t else "back" if "is back" in t else t for t in self.h.texts()]

    def test_power_lost_again_after_back_is_announced_after_only_the_loss_hold(self):
        self.read("off", 2)
        self.read("on", 6)
        self.assertEqual(self.kinds(), ["lost", "back"])
        self.read("off")
        self.assertEqual(self.kinds(), ["lost", "back"])     # still the 60 s loss hold
        self.read("off")
        self.assertEqual(self.kinds(), ["lost", "back", "lost"])

    def test_back_needs_five_unbroken_minutes(self):
        self.read("off", 2)
        self.read("on", 4)
        self.read("unavailable")
        self.read("on", 5)
        self.assertEqual(self.kinds(), ["lost"])
        self.read("on")
        self.assertEqual(self.kinds(), ["lost", "back"])

    def test_lost_again_within_half_an_hour_needs_thirty_minutes_of_power(self):
        self.read("off", 2)
        self.read("on", 6)
        self.read("off", 2)
        self.read("on", 30)
        self.assertEqual(self.kinds(), ["lost", "back", "lost"])
        self.read("on")
        self.assertEqual(self.kinds(), ["lost", "back", "lost", "back"])

    def test_a_bouncing_plug_does_not_spam(self):
        for _ in range(3):                                    # ten minutes of two off, two on
            self.read("off", 2)
            self.read("on", 2)
        self.assertEqual(self.kinds(), ["lost"])
        self.read("on", 10)
        self.assertEqual(self.kinds(), ["lost", "back"])


class BatterySilenceTests(unittest.TestCase):
    def setUp(self):
        self.h = self.make()

    def make(self, **extra):
        extra.setdefault("ALERT_BATTERY_LOW_V", "12.0")
        h = Harness(self, **extra)
        h.io.voltage, h.io.banks = 12.8, {"start": 12.7}
        h.run()
        return h

    def poll(self, minutes, h=None):
        h = h or self.h
        for _ in range(minutes):
            h.run(60)

    def silent(self, house=True, start=True):
        if house:
            self.h.io.voltage = None
        if start:
            self.h.io.banks = {}

    def stopped(self):
        return [t for t in self.h.texts() if "stopped" in t]

    def back(self):
        return [t for t in self.h.texts() if "reporting again" in t]

    def test_one_of_two_banks_stopping_is_reported_once_and_so_is_its_return(self):
        self.silent(start=False)
        self.poll(29)
        self.assertEqual(self.h.texts(), [])
        self.poll(1)
        self.assertEqual(len(self.stopped()), 1)
        self.assertIn("Battery 'house' readings have stopped", self.stopped()[0])
        self.assertIn("cannot warn you", self.stopped()[0])
        self.poll(24 * 60)                                    # switched off overnight: no repeat
        self.assertEqual(len(self.h.texts()), 1)
        self.h.io.voltage = 12.8
        self.poll(15)
        self.assertEqual(self.back(), [])                     # 15 unbroken minutes after the first reading
        self.poll(60)
        self.assertEqual(len(self.h.texts()), 2)
        self.assertEqual(len(self.back()), 1)
        self.silent(start=False)                              # a second outage is a new one
        self.poll(30)
        self.assertEqual(len(self.stopped()), 2)

    def test_the_stale_data_minutes_raise_the_limit(self):
        h = self.make(ALERT_STALE_DATA_MINUTES="60")
        h.io.voltage = None
        self.poll(59, h)
        self.assertEqual(h.texts(), [])
        self.poll(1, h)
        self.assertIn("over 60 minutes", h.texts()[0])

    def test_all_banks_stopping_send_one_message_even_a_poll_apart(self):
        self.silent(start=False)
        self.poll(1)
        self.silent()
        self.poll(45)
        self.assertEqual(len(self.h.texts()), 1)
        self.assertIn("all batteries ('house', 'start')", self.h.texts()[0])
        self.h.io.voltage = 12.8
        self.poll(1)
        self.h.io.banks = {"start": 12.7}                     # a poll apart on the way back too
        self.poll(20)
        self.assertEqual(len(self.back()), 1)
        self.assertIn("'house', 'start'", self.back()[0])

    def test_a_monitor_that_reports_only_now_and_then_is_not_repeated(self):
        self.silent(start=False)
        self.poll(31)
        for _ in range(3):
            self.h.io.voltage = 12.8
            self.poll(10)                                     # one stray point stays in the query this long
            self.h.io.voltage = None
            self.poll(120)
        self.assertEqual(len(self.h.texts()), 1)

    def test_no_message_while_influxdb_is_down_refusing_or_failing(self):
        for fault in ({"influx_up": False}, {"influx_status": 401}, {"influx_status": 500}):
            h = self.make()
            h.io.voltage = None
            self.poll(20, h)
            for name, value in fault.items():
                setattr(h.io, name, value)
            self.poll(60, h)
            h.io.influx_up, h.io.influx_status = True, 200
            self.poll(29, h)                                  # the timer starts again
            self.assertEqual([t for t in h.texts() if "readings have stopped" in t], [], fault)
            self.poll(1, h)
            self.assertEqual(len([t for t in h.texts() if "readings have stopped" in t]), 1, fault)

    def test_a_backup_pauses_and_restarts_the_timer(self):
        self.silent(start=False)
        self.poll(20)
        self.h.io.down = {"vesselstack-backup.service"}
        self.poll(60)
        self.h.io.down = set()
        self.poll(29)
        self.assertEqual(self.h.texts(), [])
        self.poll(1)
        self.assertEqual(len(self.stopped()), 1)

    def test_a_general_stale_data_alert_covers_the_same_outage(self):
        self.silent()
        self.h.io.point_age = 3600
        self.poll(90)
        self.assertEqual(self.stopped(), [])
        self.h.io.point_age, self.h.io.voltage = 30, 12.8     # data flows again, one bank stays silent
        self.poll(29)
        self.assertEqual(self.stopped(), [])
        self.poll(2)
        self.assertEqual(len(self.stopped()), 1)
        self.assertIn("Battery 'start'", self.stopped()[0])

    def test_reboot_before_the_report_reports_once_and_after_it_never_again(self):
        self.silent(start=False)
        self.poll(10)
        self.h.io.boot, self.h.io.up = "boot-2", 60.0
        self.poll(29)
        self.assertEqual(self.stopped(), [])
        self.poll(2)
        self.assertEqual(len(self.stopped()), 1)
        self.h.io.boot, self.h.io.up = "boot-3", 60.0
        self.poll(90)
        self.assertEqual(len(self.stopped()), 1)

    def test_an_undelivered_message_is_retried_then_withdrawn_if_readings_return(self):
        self.silent(start=False)
        self.h.io.telegram_error = True
        self.poll(35)
        self.h.io.telegram_error = False
        before = len(self.h.texts())                          # failed attempts are captured too
        self.poll(10)
        self.assertEqual(len(self.h.texts()), before + 1)
        h = self.make()
        h.io.voltage = None
        h.io.telegram_error = True
        self.poll(35, h)
        h.io.voltage, h.io.telegram_error = 12.8, False
        before = len(h.texts())
        self.poll(10, h)
        self.assertEqual(len(h.texts()), before)
        self.assertEqual(h.state()["queued"], {})

    def test_no_duplicate_beside_a_low_alert_even_one_still_held(self):
        for minutes in (0, 5):                                # still inside the 120 s hold, or announced
            h = self.make()
            h.io.voltage = 11.0
            self.poll(1 + minutes, h)
            h.io.voltage = None
            self.poll(60, h)
            self.assertEqual([t for t in h.texts() if "readings have stopped" in t], [], minutes)
            self.assertEqual(len([t for t in h.texts() if "data is missing" in t]), 1, minutes)
            self.assertEqual([t for t in h.texts() if "not reporting" in t], [])

    def test_blank_limit_and_a_month_of_silence_forget_banks(self):
        self.h.run(60, ALERT_BATTERY_LOW_V="")
        self.assertNotIn("battery_banks", self.h.state())
        h = self.make()
        h.io.voltage = None
        self.poll(31, h)
        h.run(alerts.BATTERY_FORGET_S)
        self.assertEqual(list(h.state()["battery_banks"]), ["electrical.batteries.start.voltage"])
        h.io.voltage = 12.8
        before = len(h.texts())
        self.poll(2, h)
        self.assertFalse(any("reporting again" in t for t in h.texts()[before:]))

    def test_tracked_banks_are_capped_and_live_ones_are_kept(self):
        self.h.io.banks = {f"old{n}": 12.7 for n in range(alerts.BATTERY_BANKS_MAX + 4)}
        self.poll(1)
        self.assertEqual(len(self.h.state()["battery_banks"]), alerts.BATTERY_BANKS_MAX)
        self.h.io.voltage, self.h.io.banks = None, {"new": 12.7}
        self.poll(1)
        banks = self.h.state()["battery_banks"]
        self.assertEqual(len(banks), alerts.BATTERY_BANKS_MAX)
        self.assertIn("electrical.batteries.new.voltage", banks)

    def test_state_from_0_19_loads_and_the_new_keys_keep_the_old_shape(self):
        h = self.make()
        state = h.state()
        del state["battery_banks"]                            # 0.19.0 has no such key
        h.state_path.write_text(json.dumps(state))
        self.poll(1, h)
        h.io.voltage = None
        h.io.telegram_error = True
        self.poll(31, h)
        state = h.state()
        self.assertEqual(state["version"], 1)
        self.assertEqual(state["alerts"], {})                 # nothing 0.19.0 would repeat or prune
        self.assertTrue(all(isinstance(text, str) for text in state["queued"].values()))
        state["battery_banks"] = "garbage"
        h.state_path.write_text(json.dumps(state))
        self.assertEqual(h.run(60), 0)
        self.assertEqual(h.state()["last_run_ok"], True)

    def test_nothing_is_sent_once_when_nothing_can_be_remembered(self):
        self.silent(start=False)
        self.poll(30 - 1)
        with mock.patch.object(alerts, "save_state", side_effect=OSError(30, "read-only")):
            self.poll(60)
        self.assertEqual(self.stopped(), [])


class DiskSpaceTests(unittest.TestCase):
    def test_low_disk_alert_has_a_hold_and_hysteresis(self):
        h = Harness(self)
        h.io.free = 900 << 20
        h.run()
        self.assertEqual(h.texts(), [])
        h.run(300)
        self.assertIn("Disk space is low: 0.9 GiB free", h.texts()[-1])
        h.io.free = 1300 << 20                                # above 1 GiB, not yet 1.5
        h.run(60)
        self.assertEqual(len(h.texts()), 1)
        h.io.free = 2 << 30
        h.run(60)
        self.assertIn("Disk space is OK again", h.texts()[-1])
        self.assertEqual(h.state()["alerts"], {})

    def test_real_disk_free_reads_the_filesystem(self):
        with tempfile.TemporaryDirectory() as data:
            self.assertGreater(alerts.Io().disk_free(data), 0)
        self.assertIsNone(alerts.Io().disk_free("/nonexistent/path"))


class NewestVoltageTests(unittest.TestCase):
    def test_the_newest_point_wins_across_sources(self):
        h = Harness(self, ALERT_BATTERY_LOW_V="12.0")
        real = h.io.http
        header = ",result,table,_time,_value,_field,_measurement,self\n"
        row = ",,%d,%s,%s,value,electrical.batteries.house.voltage,true\n"

        def two_sources(method, url, headers=None, body=None, timeout=10):
            if "/api/v2/query" in url and "electrical" in json.loads(body)["query"]:
                return 200, (header + row % (0, "2027-01-01T00:09:50.123456789Z", 10.9) + row % (1, "2027-01-01T00:01:00Z", 12.8)).encode()
            return real(method, url, headers, body, timeout)
        h.io.http = two_sources
        h.run()
        h.run(120)
        self.assertIn("10.90 V", h.texts()[-1])
