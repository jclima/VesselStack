import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ModeReconciliationTests(unittest.TestCase):
    def run_case(self, mode, *, ais="false", socketcan="false", fail_inspect=False, keep_link_dropin=False):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td); root = base / "opt" / "vesselstack"; system = base / "system"
            (root / "config").mkdir(parents=True); (root / "compose.yml").write_text("services: {}\n")
            (system / "etc/systemd/system").mkdir(parents=True)
            for unit in ("vesselstack-signalk.service", "vesselstack-socketcan.service"):
                (system / "etc/systemd/system" / unit).write_text("")
            if keep_link_dropin:
                # configure-hardware.sh wrote it the last time it ran, with SIGNALK_MODE=existing.
                dropin = system / "etc/systemd/system/vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf"
                dropin.parent.mkdir()
                dropin.write_text("[Service]\nExecStop=\n")
            env_file = root / "config/vesselstack.env"
            env_file.write_text(f"VESSELSTACK_ROOT={root}\nSIGNALK_MODE={mode}\nAIS_ENABLE={ais}\nSOCKETCAN_ENABLE={socketcan}\n")
            bindir = base / "bin"; bindir.mkdir(); log = base / "calls.log"
            fake = bindir / "systemctl"
            fake.write_text("#!/bin/sh\necho systemctl $* >> \"$LOG\"\nif [ \"$1\" = show ]; then [ \"${FAIL_INSPECT:-}\" = 1 ] && exit 1; echo loaded; fi\n")
            fake.chmod(0o755)
            docker = bindir / "docker"
            docker.write_text("#!/bin/sh\necho docker $* >> \"$LOG\"\ncase \" $* \" in *' ps -q '*) echo fake-id ;; esac\n")
            docker.chmod(0o755)
            # Fakes first; the system tools after them (the settings loader needs python3, mktemp and rm).
            runenv = dict(os.environ, PATH=os.pathsep.join([str(bindir), os.path.dirname(sys.executable), "/usr/bin", "/bin"]), LOG=str(log), VESSELSTACK_SYSTEM_ROOT=str(system))
            if fail_inspect: runenv["FAIL_INSPECT"] = "1"
            result = subprocess.run([str(ROOT / "scripts/reconcile-lifecycle.sh"), str(env_file), "apply"], env=runenv, capture_output=True, text=True)
            return result, log.read_text() if log.exists() else ""

    def test_docker_stops_native_and_socketcan_when_disabled(self):
        result, log = self.run_case("docker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("systemctl stop vesselstack-signalk.service", log)
        self.assertIn("systemctl disable vesselstack-signalk.service", log)
        self.assertIn("systemctl stop vesselstack-socketcan.service", log)

    def test_native_stops_compose_signalk(self):
        result, log = self.run_case("native")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("docker compose", log); self.assertIn("stop signalk", log)

    def test_existing_stops_both(self):
        result, log = self.run_case("existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("vesselstack-signalk.service", log); self.assertIn("stop signalk", log)

    def test_ais_and_socketcan_enabled_are_not_stopped(self):
        result, log = self.run_case("existing", ais="true", socketcan="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ais-catcher", log); self.assertNotIn("vesselstack-socketcan.service", log)

    def test_existing_mode_disables_socketcan_without_taking_the_link_down(self):
        # SIGNALK_MODE=existing: a Signal K server VesselStack does not run reads the interface. Turning
        # SocketCAN off stops VesselStack bringing it up at boot; stopping the unit now would run its
        # ExecStop (ip link set ... down) under that server.
        result, log = self.run_case("existing", socketcan="false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("systemctl disable vesselstack-socketcan.service", log)
        self.assertNotIn("systemctl stop vesselstack-socketcan.service", log)
        self.assertIn("left up", result.stderr)

    def test_managed_modes_still_stop_socketcan_when_disabled(self):
        for mode in ("docker", "native"):
            result, log = self.run_case(mode, socketcan="false")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("systemctl stop vesselstack-socketcan.service", log, mode)
            self.assertIn("systemctl disable vesselstack-socketcan.service", log, mode)

    def test_leaving_existing_mode_and_turning_socketcan_off_together_leaves_the_link_alone(self):
        # P2-5: the unit was last set up for an external Signal K server (the drop-in is there), and the same change
        # switches to a managed mode and turns SocketCAN off. That server may still read the interface, so it is
        # neither stopped nor taken down: disabled, with a note that says how the owner takes it down.
        for mode in ("docker", "native"):
            result, log = self.run_case(mode, socketcan="false", keep_link_dropin=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("systemctl disable vesselstack-socketcan.service", log, mode)
            self.assertNotIn("systemctl stop vesselstack-socketcan.service", log, mode)
            self.assertIn("left up", result.stderr, mode)
            self.assertIn("ip link set", result.stderr, mode)

    def test_probe_failure_is_not_success(self):
        result, _ = self.run_case("existing", fail_inspect=True)
        self.assertNotEqual(result.returncode, 0)
    def test_fresh_missing_config_is_a_noop_without_service_probes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "opt" / "vesselstack"
            env = dict(os.environ, VESSELSTACK_SYSTEM_ROOT=str(Path(td) / "system"), PATH=str(Path(td) / "missing-bin"))
            result = subprocess.run([str(ROOT / "scripts/reconcile-lifecycle.sh"), str(root / "config" / "vesselstack.env"), "apply"], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
