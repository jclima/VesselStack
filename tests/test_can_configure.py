"""configure-hardware.sh, start_stack, the installer and resume with a CAN interface that must not be disturbed.

Runs against the synthetic systemd and ip of tests/can_sim.py: the fictional link is logged, so every test can show
that the interface was never taken down or up unless it was down to begin with. Nothing real is touched.

configure-hardware.sh exits 3 when SocketCAN needs the owner (an interface up at other settings, one whose settings
cannot be read, a missing adapter, a template from another release): callers start everything else and warn.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from can_sim import CanSim, UNIT  # noqa: E402

CTL = (ROOT / "scripts/vesselstackctl").read_text()
INSTALL = (ROOT / "install.sh").read_text()
OLD = ROOT / "tests/fixtures/socketcan-0.22.1"
DROPIN = "vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf"


def function(text, name):
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    return found.group() if found else ""


class Boat:
    """A fictional boat computer with the installed helper and template, and a settings file."""

    def __init__(self, test, links=None, active=(), mode="existing", bitrate=250000, iface="can0", template=None):
        td = tempfile.TemporaryDirectory()
        test.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.sim = CanSim(self.base, links=links, active=active)
        self.sim.install_helper(ROOT / "scripts/socketcan-link.py")
        self.app = self.base / "app"
        (self.app / "systemd").mkdir(parents=True)
        (self.app / "systemd/vesselstack-socketcan.service.in").write_text(
            Path(template or ROOT / "systemd/vesselstack-socketcan.service.in").read_text())
        self.sysnet = self.base / "sys-class-net"
        self.sysnet.mkdir()
        for dev in (links if links is not None else {"can0": None}):
            (self.sysnet / dev).touch()
        self.env_file = self.base / "vesselstack.env"
        self.write_env(mode=mode, bitrate=bitrate, iface=iface)

    def write_env(self, mode="existing", bitrate=250000, iface="can0", enable="true"):
        self.env_file.write_text(f"VESSELSTACK_ROOT={self.app}\nSIGNALK_MODE={mode}\nSOCKETCAN_ENABLE={enable}\n"
                                 f"SOCKETCAN_INTERFACE={iface}\nSOCKETCAN_BITRATE={bitrate}\n"
                                 "VESSELSTACK_CAN_CREATE_VCAN=false\n")

    def env(self):
        return self.sim.env(VESSELSTACK_SYS_CLASS_NET=str(self.sysnet))

    def configure(self):
        return subprocess.run([str(ROOT / "scripts/configure-hardware.sh"), str(self.env_file)], env=self.env(),
                              capture_output=True, text=True)

    @property
    def unit_file(self):
        return self.sim.systemd / UNIT

    @property
    def dropin(self):
        return self.sim.systemd / DROPIN


class ConfigureHardwareTests(unittest.TestCase):
    def test_existing_mode_starts_an_up_link_without_touching_it_and_pins_the_safe_start(self):
        boat = Boat(self)
        result = boat.configure()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertTrue(boat.sim.unit()["active"])
        self.assertTrue(boat.dropin.exists(), "existing mode must write the drop-in that older releases keep")

    def test_a_down_link_is_brought_up_once_in_every_mode(self):
        for mode in ("existing", "docker", "native"):
            boat = Boat(self, links={"can0": {"up": False, "bitrate": 125000, "restart_ms": 0}}, mode=mode)
            result = boat.configure()
            self.assertEqual(result.returncode, 0, (mode, result.stderr))
            self.assertEqual(boat.sim.link_changes(), ["up can0 type can bitrate 250000 restart-ms 100"], mode)

    def test_an_up_link_at_another_rate_is_contained_not_fatal(self):
        # P1: this used to end configure-hardware.sh under set -e, and with it start_stack and the installer.
        boat = Boat(self, links={"can0": {"up": True, "bitrate": 500000, "restart_ms": 100}})
        result = boat.configure()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertIn("500000", result.stderr)
        self.assertIn("WARNING", result.stderr)
        self.assertEqual(boat.sim.unit()["status"], 3)  # a bounded failed state: the unit does not retry
        self.assertTrue(boat.unit_file.exists())

    def test_a_changed_bitrate_on_an_active_unit_is_reported_not_hidden(self):
        # P2-2: the unit is active, so "enable --now" does nothing; the configured rate must still be compared.
        boat = Boat(self, active=(UNIT,), bitrate=500000)
        result = boat.configure()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertIn("250000", result.stderr)
        self.assertIn("500000", result.stderr)
        self.assertIn("SOCKETCAN_BITRATE", result.stderr)
        self.assertTrue(boat.sim.unit()["active"])
        self.assertIn("SOCKETCAN_BITRATE=500000", boat.env_file.read_text())  # the owner's setting is kept

    def test_an_older_template_is_refused_and_the_installed_unit_kept(self):
        # P2-4: a new configurator with a template from 0.22.1 (an update cut short) would render the down step.
        boat = Boat(self, template=OLD / "vesselstack-socketcan.service.in")
        boat.unit_file.write_text("[Unit]\nDescription=installed before\n")
        result = boat.configure()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(boat.unit_file.read_text(), "[Unit]\nDescription=installed before\n")
        self.assertIn("template", result.stderr)
        self.assertFalse([c for c in boat.sim.systemctl_calls() if " enable" in c or " start" in c])
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertFalse(list(boat.sim.systemd.glob(".vesselstack-socketcan*")), "a temporary render was left")

    def test_a_template_with_a_placeholder_missing_is_refused(self):
        boat = Boat(self)
        template = boat.app / "systemd/vesselstack-socketcan.service.in"
        template.write_text(template.read_text().replace("@CAN_EXEC_STOP@\n", ""))
        result = boat.configure()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertFalse(boat.unit_file.exists())

    def test_managed_modes_remove_the_drop_in_and_keep_exec_stop(self):
        boat = Boat(self, mode="docker")
        boat.dropin.parent.mkdir(parents=True)
        boat.dropin.write_text("[Service]\nExecStop=\n")
        result = boat.configure()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(boat.dropin.exists())
        self.assertIn("ExecStop=/usr/sbin/ip link set can0 down", boat.unit_file.read_text().splitlines())
        self.assertEqual(boat.sim.link_changes(), [])

    def test_a_missing_adapter_is_contained(self):
        boat = Boat(self, links={})
        result = boat.configure()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("not detected", result.stderr)

    def test_invalid_settings_still_stop_with_nothing_changed(self):
        boat = Boat(self)
        boat.write_env(iface="eth0")
        result = boat.configure()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(boat.unit_file.exists())


class OlderReleaseTests(unittest.TestCase):
    """P2-3: the controller of a restored 0.22.1 backup, a restore rollback through it, or 0.22.1 running the backup
    of an update, stop and start the unit with 0.22.1's own unit file. The drop-in this release writes in existing
    mode overrides its ExecStartPre (the down step), ExecStart and ExecStop, and neither 0.22.1 nor a backup
    restore removes it."""

    def old_unit(self, boat):
        text = (OLD / "vesselstack-socketcan.service.in").read_text()
        for key, value in (("@CAN_INTERFACE@", "can0"), ("@CAN_LINK_ARGS@", " type can bitrate 250000 restart-ms 100"),
                           ("@CAN_PRE_MODPROBE@", "/bin/true"), ("@CAN_PRE_CREATE@", "/bin/true")):
            text = text.replace(key, value)
        boat.unit_file.write_text(text)

    def old_stop_stack(self, boat):
        script = ("set -euo pipefail\nSIGNALK_MODE=existing\nSOCKETCAN_ENABLE=true\nAGENT_UNIT=vesselstack-agent-write.service\n"
                  f'VESSELSTACK_DATA="{boat.base}/no-data"\nCOMPOSE=(true)\n'
                  "agent_write_warn_unconfirmed() { :; }\n"
                  + function(CTL, "stop_unit_if_present") + function(CTL, "stop_telemetry")
                  + (OLD / "stop_stack.sh").read_text() + "stop_stack\n")
        return subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)

    def test_the_old_unit_alone_cycles_the_link(self):
        # The fixture reproduces the fault: without the drop-in, 0.22.1's stop and start take can0 down and up.
        boat = Boat(self)
        self.old_unit(boat)
        boat.sim.set_unit(active=True)
        self.assertEqual(self.old_stop_stack(boat).returncode, 0)
        subprocess.run(["systemctl", "start", UNIT], env=boat.env(), check=True)
        # ExecStop, then the ExecStartPre down step (the link is already down), then the reconfigured bring-up.
        self.assertEqual(boat.sim.link_changes(),
                         ["down can0", "down can0", "up can0 type can bitrate 250000 restart-ms 100"])

    def test_the_drop_in_keeps_the_link_up_under_an_old_stop_and_start(self):
        boat = Boat(self)
        self.assertEqual(boat.configure().returncode, 0)
        self.old_unit(boat)  # a restore put 0.22.1's unit file back, then systemd was reloaded
        self.assertEqual(self.old_stop_stack(boat).returncode, 0)
        self.assertFalse(boat.sim.unit()["active"])
        subprocess.run(["systemctl", "start", UNIT], env=boat.env(), check=True)
        self.assertTrue(boat.sim.unit()["active"])
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertTrue(boat.sim.link()["up"])

    def test_a_restore_neither_publishes_nor_removes_the_drop_in_and_rollback_can_put_it_back(self):
        boat = Boat(self)
        self.assertEqual(boat.configure().returncode, 0)
        before = boat.dropin.read_text()
        journal, stage = boat.base / "journal", boat.base / "stage"
        journal.mkdir()
        staged = stage / "vesselstack-backup" / str(boat.sim.systemd).lstrip("/")
        staged.mkdir(parents=True)
        self.old_unit(boat)
        (staged / UNIT).write_text(boat.unit_file.read_text())
        root = boat.base / "restored-root"
        (root / "installer/scripts").mkdir(parents=True)
        sbin = boat.sim.system / "usr/local/sbin"
        sbin.mkdir(parents=True)
        script = (f'set -euo pipefail\nSYSTEM_ROOT="{boat.sim.system}"\nSYSTEMD_DIR="{boat.sim.systemd}"\n'
                  f'SBIN_DIR="{sbin}"\nLIBEXEC_DIR="{boat.sim.libexec}"\nAGENT_STORE="{boat.base}/no-store"\n'
                  'restore_sync_file() { :; }\nrestore_durable_rename() { mv -f -- "$2" "$3"; }\nid() { echo 1000; }\n'
                  + "".join(function(CTL, n) for n in (
                      "restore_known_units", "restore_helper_map", "restore_external_candidates",
                      "restore_journal_has_path", "restore_external_validate_path", "restore_drop_store_leftovers",
                      "restore_sync_system_files", "restore_publish_externals"))
                  + f'restore_external_candidates > "{journal}/inventory"\n'
                  + f'find "{stage}/vesselstack-backup" -type f > "{journal}/staged-all"\n'
                  + f'restore_sync_system_files "{journal}" "{stage}" "{root}"\n'
                  + f'restore_publish_externals "{journal}" "{stage}"\n')
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(boat.dropin.read_text(), before)
        self.assertIn(str(boat.dropin), (journal / "inventory").read_text().splitlines())


class ContainedStartTests(unittest.TestCase):
    """P1: a CAN interface that needs the owner never keeps the rest of the boat dark."""

    STUBS = ("require_valid_component_versions agent_write_pause ha_influx_stop_and_guard remove_heimdall homepage_sync "
             "sync_prometheus_config repair_manual_stop_flags ensure_memory_index wait_ha_history_ready stop_telemetry "
             "restore_boot_record_resolve sync_mqtt_access vs_addon_group")

    def start_stack(self, boat):
        installer = boat.app / "installer/scripts"
        installer.mkdir(parents=True)
        (installer / "reconcile-lifecycle.sh").write_text("#!/bin/sh\nexit 0\n")
        (installer / "reconcile-lifecycle.sh").chmod(0o755)
        # The real configurator, through a wrapper so that it finds its settings loader and parser in the checkout.
        (installer / "configure-hardware.sh").write_text(f'#!/bin/sh\nexec "{ROOT}/scripts/configure-hardware.sh" "$@"\n')
        (installer / "configure-hardware.sh").chmod(0o755)
        (installer / "bootstrap-influx.sh").write_text("#!/bin/sh\nexit 0\n")
        (installer / "bootstrap-influx.sh").chmod(0o755)
        compose_log = boat.base / "compose.log"
        script = ("set -euo pipefail\n"
                  f'VESSELSTACK_ROOT="{boat.app}"\nENV_FILE="{boat.env_file}"\nVESSELSTACK_DATA="{boat.base}/data"\n'
                  f'SYSTEMD_DIR="{boat.sim.systemd}"\nSBIN_DIR="{boat.base}/sbin"\nSYSTEM_ROOT="{boat.sim.system}"\n'
                  "SIGNALK_MODE=existing\nSOCKETCAN_ENABLE=true\nVESSELSTACK_DISABLED_COMPONENTS=mosquitto\n"
                  "AGENT_UNIT=vesselstack-agent-write.service\nTELEMETRY_INDEXER_ENABLE=false\n"
                  f'fake_compose() {{ echo "compose $*" >> "{compose_log}"; }}\nCOMPOSE=(fake_compose)\n'
                  'selected_services() { echo homeassistant; }\n'
                  'docker() { :; }\n'
                  + "".join(f"{name}() {{ :; }}\n" for name in self.STUBS.split())
                  + function(CTL, "socketcan_attention_warning") + function(CTL, "start_stack")
                  + "start_stack\necho START-RETURNED-0\n")
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        compose = compose_log.read_text() if compose_log.exists() else ""
        return result, compose

    def test_start_stack_starts_everything_else_when_the_interface_is_at_another_rate(self):
        boat = Boat(self, links={"can0": {"up": True, "bitrate": 500000, "restart_ms": 100}})
        result, compose = self.start_stack(boat)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("START-RETURNED-0", result.stdout)
        self.assertIn("compose up -d homeassistant", compose)
        calls = boat.sim.systemctl_calls()
        self.assertIn("systemctl start vesselstack-chat.service", calls)
        self.assertIn("systemctl start vesselstack-control-panel.service", calls)
        self.assertEqual(boat.sim.link_changes(), [])
        self.assertIn("SocketCAN", result.stderr)
        self.assertNotIn("restore", result.stderr.lower())  # no rollback advice: it would cycle the bus

    def test_invalid_settings_still_end_the_start(self):
        boat = Boat(self)
        boat.write_env(iface="eth0")
        result, compose = self.start_stack(boat)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("START-RETURNED-0", result.stdout)

    def test_installer_step_contains_the_same_failure(self):
        boat = Boat(self, links={"can0": {"up": True, "bitrate": 500000, "restart_ms": 100}})
        step = function(INSTALL, "configure_hardware_step")
        self.assertTrue(step, "install.sh has no configure_hardware_step")
        self.assertIn('configure_hardware_step "$VESSELSTACK_ROOT/config/vesselstack.env"', INSTALL)
        self.assertNotIn('    "$SCRIPT_DIR/scripts/configure-hardware.sh" "$VESSELSTACK_ROOT/config/vesselstack.env"\n',
                         INSTALL)
        script = (f'set -euo pipefail\nSCRIPT_DIR="{ROOT}"\nsocketcan_attention=0\n' + step
                  + function(INSTALL, "socketcan_install_warning")
                  + f'configure_hardware_step "{boat.env_file}"\necho "attention=$socketcan_attention"\n'
                  + "socketcan_install_warning\n")
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("attention=1", result.stdout)
        self.assertIn("WARNING", result.stderr)
        self.assertNotIn("restore", result.stderr.lower())
        self.assertEqual(boat.sim.link_changes(), [])
        boat.write_env(iface="eth0")
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)

    def test_resume_starts_the_rest_when_the_unit_ends_with_status_3(self):
        boat = Boat(self, links={"can0": {"up": True, "bitrate": 500000, "restart_ms": 100}})
        self.assertEqual(boat.configure().returncode, 3)
        boat.sim.set_unit(active=False, status=3)
        script = ("set -euo pipefail\n"
                  + 'COMPOSE=(true)\nha_influx_stop_and_guard() { :; }\nrepair_manual_stop_flags() { :; }\n'
                  + "RESUME_ALLOWED_UNITS=(vesselstack-socketcan.service vesselstack-chat.service)\n"
                  + function(CTL, "socketcan_start_recorded") + function(CTL, "start_recorded_stack")
                  + 'start_recorded_stack "" "vesselstack-socketcan.service,vesselstack-chat.service"\necho "rc=$?"\n')
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        self.assertIn("rc=0", result.stdout, result.stderr)
        self.assertIn("systemctl start vesselstack-chat.service", boat.sim.systemctl_calls())
        self.assertIn("SocketCAN", result.stderr)
        self.assertEqual(boat.sim.link_changes(), [])


class StatusTests(unittest.TestCase):
    """P2-2: an active oneshot unit says only that its start ran once; status compares the interface, read-only."""

    def status(self, boat, bitrate=250000):
        script = ("set -euo pipefail\n"
                  f'LIBEXEC_DIR="{boat.sim.libexec}"\nSOCKETCAN_ENABLE=true\nSOCKETCAN_INTERFACE=can0\n'
                  f"SOCKETCAN_BITRATE={bitrate}\n"
                  + function(CTL, "socketcan_helper_args") + function(CTL, "status_socketcan")
                  + 'rc=0; status_socketcan || rc=$?; echo "rc=$rc"\n')
        return subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)

    def test_status_compares_the_interface_with_the_settings(self):
        boat = Boat(self, active=(UNIT,))
        result = self.status(boat)
        self.assertIn("healthy", result.stdout)
        self.assertIn("rc=0", result.stdout, result.stderr)
        result = self.status(boat, bitrate=500000)
        self.assertIn("attention", result.stdout)
        self.assertNotIn(" healthy", result.stdout)
        self.assertIn("rc=1", result.stdout)
        self.assertIn("500000", result.stderr)
        boat.sim.links_set("can0", up=False)
        result = self.status(boat)
        self.assertIn("attention (can0 is down)", result.stdout)
        self.assertEqual(boat.sim.link_changes(), [])

    def test_a_unit_stopped_for_the_owner_is_named(self):
        boat = Boat(self)
        boat.sim.set_unit(active=False, status=3)
        result = self.status(boat)
        self.assertIn("needs the owner", result.stdout)
        self.assertIn("rc=1", result.stdout)

    def test_disabled_is_not_a_failure(self):
        boat = Boat(self)
        script = ("set -euo pipefail\nSOCKETCAN_ENABLE=false\nLIBEXEC_DIR=/nonexistent\n"
                  + function(CTL, "socketcan_helper_args") + function(CTL, "status_socketcan")
                  + 'status_socketcan; echo "rc=$?"\n')
        result = subprocess.run(["bash", "-c", script], env=boat.env(), capture_output=True, text=True)
        self.assertIn("disabled", result.stdout)
        self.assertIn("rc=0", result.stdout)


if __name__ == "__main__":
    unittest.main()
