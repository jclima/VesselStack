"""scripts/socketcan-link.py: vesselstack-socketcan.service brings a CAN link up without disturbing a live bus.

The helper is run against a fake `ip` that answers `ip -details -json link show` from a synthetic fixture and
logs every other call. No real interface is touched and nothing is sent on a CAN bus. The link data is fictional.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "socketcan-link.py"

FAKE_IP = r"""#!/bin/sh
# Synthetic ip(8): "show" answers from $FAKE_LINK (absent file: no such device); every call is logged.
printf '%s\n' "$*" >> "$FAKE_IP_LOG"
case " $* " in
    *" -json link show "*)
        [ -f "$FAKE_LINK" ] || { echo 'Device "can0" does not exist.' >&2; exit 1; }
        cat "$FAKE_LINK"; exit 0 ;;
    *" link set "*) exit "${FAKE_SET_STATUS:-0}" ;;
esac
exit 0
"""


def can_link(name="can0", up=True, bitrate=250000, restart_ms=100, kind="can"):
    """An `ip -details -json link show` answer for a fictional interface."""
    info = {"ifname": name, "flags": ["NOARP", "UP", "LOWER_UP", "ECHO"] if up else ["NOARP", "ECHO"],
            "operstate": "UP" if up else "DOWN", "link_type": "can", "linkinfo": {"info_kind": kind}}
    if kind == "can":
        data = {"ctrlmode": [], "state": "ERROR-ACTIVE" if up else "STOPPED", "restart_ms": restart_ms}
        if bitrate is not None:
            data["bittiming"] = {"bitrate": bitrate, "sample_point": "0.875"}
        info["linkinfo"]["info_data"] = data
    if kind == "vcan":
        info["operstate"] = "UNKNOWN" if up else "DOWN"
    return [info]


class LinkFixture(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "ip").write_text(FAKE_IP)
        (self.bin / "ip").chmod(0o755)
        self.link = self.base / "link.json"
        self.log = self.base / "ip.log"

    def run_helper(self, *args, link=None, set_status=0):
        if link is not None:
            self.link.write_text(json.dumps(link))
        env = dict(os.environ, PATH=os.pathsep.join([str(self.bin), "/usr/bin", "/bin"]),
                   FAKE_LINK=str(self.link), FAKE_IP_LOG=str(self.log), FAKE_SET_STATUS=str(set_status))
        result = subprocess.run([sys.executable, "-I", str(HELPER), *args], env=env, capture_output=True, text=True)
        return result, [line for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def set_calls(self, calls):
        return [c for c in calls if " set " in f" {c} "]


class SocketCanLinkTests(LinkFixture):
    def test_physical_link_already_up_at_the_requested_bitrate_is_left_alone(self):
        # The regression: the unit took an up interface down and up again, and an external Signal K server
        # reading it never got its NMEA 2000 data back.
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100", link=can_link())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.set_calls(calls), [])
        self.assertIn("already up at 250000", result.stdout + result.stderr)

    def test_a_down_physical_link_is_configured_and_brought_up_once(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                        link=can_link(up=False, bitrate=500000))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.set_calls(calls), ["link set can0 up type can bitrate 250000 restart-ms 100"])

    def test_no_down_command_is_ever_issued(self):
        cases = [can_link(), can_link(up=False), can_link(bitrate=500000), can_link(bitrate=None),
                 can_link(restart_ms=0)]
        for link in cases:
            self.log.unlink(missing_ok=True)
            _, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100", link=link)
            self.assertFalse([c for c in calls if " down" in f" {c}"], (link, calls))

    def test_an_up_link_at_another_bitrate_fails_clearly_without_touching_it(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                        link=can_link(bitrate=500000))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(self.set_calls(calls), [])
        text = result.stdout + result.stderr
        self.assertIn("500000", text)
        self.assertIn("250000", text)
        self.assertIn("sudo ip link set can0 down", text)  # the owner-directed step, printed and never run

    def test_an_up_link_whose_bitrate_cannot_be_read_is_not_reported_healthy(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                        link=can_link(bitrate=None))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.set_calls(calls), [])
        self.assertIn("cannot be read", result.stdout + result.stderr)

    def test_an_up_interface_that_is_not_can_is_refused(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                        link=can_link(kind="dummy"))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.set_calls(calls), [])

    def test_a_different_restart_ms_on_an_up_link_is_a_note_not_a_reset(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                        link=can_link(restart_ms=0))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.set_calls(calls), [])
        self.assertIn("restart-ms", result.stdout + result.stderr)

    def test_a_missing_interface_fails_for_a_retry(self):
        result, calls = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.set_calls(calls), [])
        self.assertIn("can0", result.stderr)

    def test_a_failed_bring_up_fails_for_a_retry(self):
        result, _ = self.run_helper("up", "can0", "--bitrate", "250000", "--restart-ms", "100",
                                    link=can_link(up=False), set_status=2)
        self.assertEqual(result.returncode, 1)

    def test_virtual_can_up_is_left_alone_and_down_is_brought_up_without_can_arguments(self):
        result, calls = self.run_helper("up", "vcan0", link=can_link("vcan0", kind="vcan"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.set_calls(calls), [])
        self.log.unlink(missing_ok=True)
        result, calls = self.run_helper("up", "vcan0", link=can_link("vcan0", up=False, kind="vcan"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.set_calls(calls), ["link set vcan0 up"])

    def test_bad_arguments_are_refused_before_any_ip_call(self):
        for args in (("up",), ("down", "can0"), ("up", "eth0"), ("up", "can0 ; id"), ("up", "can0"),
                     ("up", "can0", "--bitrate", "fast", "--restart-ms", "100"),
                     ("up", "vcan0", "--bitrate", "250000", "--restart-ms", "100")):
            self.log.unlink(missing_ok=True)
            result, calls = self.run_helper(*args, link=can_link())
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(calls, [], args)


class SocketCanLinkCheckTests(LinkFixture):
    """`check` reads the link and changes nothing: status and the configurator use it on an active unit, whose
    start would not run again, to tell whether the interface really runs at the configured settings."""

    def check(self, link, *extra):
        args = ("check", "can0", "--bitrate", "250000", "--restart-ms", "100") if not extra else ("check", *extra)
        return self.run_helper(*args, link=link)

    def test_check_never_changes_the_link(self):
        for link in (can_link(), can_link(up=False), can_link(bitrate=500000), can_link(bitrate=None), None):
            self.log.unlink(missing_ok=True)
            self.link.unlink(missing_ok=True)
            _, calls = self.check(link)
            self.assertEqual(self.set_calls(calls), [], link)

    def test_check_answers(self):
        self.assertEqual(self.check(can_link())[0].returncode, 0)
        result, _ = self.check(can_link(bitrate=500000))
        self.assertEqual(result.returncode, 3)
        self.assertIn("500000", result.stdout + result.stderr)
        self.assertEqual(self.check(can_link(bitrate=None))[0].returncode, 3)
        result, _ = self.check(can_link(up=False))
        self.assertEqual(result.returncode, 4)
        self.assertIn("down", result.stdout + result.stderr)
        self.link.unlink()
        self.assertEqual(self.check(None)[0].returncode, 1)
        self.assertEqual(self.check(can_link(restart_ms=0))[0].returncode, 0)
        self.assertEqual(self.check(can_link("vcan0", kind="vcan"), "vcan0")[0].returncode, 0)
        self.assertEqual(self.check(can_link("vcan0", up=False, kind="vcan"), "vcan0")[0].returncode, 4)


class SocketCanUnitRenderTests(unittest.TestCase):
    """configure-hardware.sh renders a unit that starts through the helper and, with SIGNALK_MODE=existing, has no
    ExecStop. (tests/test-socketcan.sh checks the same rendering from the shell, with the injection cases.)"""

    HELPER_START = "ExecStart=/usr/bin/python3 -I /usr/local/libexec/vesselstack/socketcan-link.py up "

    def render(self, iface="can0", mode="docker", helper=True):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        app, system, sysnet, fake = base / "app", base / "system", base / "sys-class-net", base / "bin"
        for folder in (app / "systemd", system / "etc/systemd/system", sysnet, fake):
            folder.mkdir(parents=True)
        (app / "systemd" / "vesselstack-socketcan.service.in").write_text(
            (ROOT / "systemd" / "vesselstack-socketcan.service.in").read_text())
        if helper:
            target = system / "usr/local/libexec/vesselstack/socketcan-link.py"
            target.parent.mkdir(parents=True)
            target.write_text(HELPER.read_text())
        (sysnet / iface).touch()
        log = base / "calls.log"
        # The link is up at the settings (the unit is "started" by the fake systemctl), so the read-only check that
        # follows "enable --now" passes. tests/test_can_configure.py covers the other link states.
        link = base / "link.json"
        link.write_text(json.dumps(can_link(iface, kind="vcan" if iface.startswith("vcan") else "can")))
        (fake / "ip").write_text(f'#!/bin/sh\necho "ip $*" >> "{log}"\n'
                                 f'case " $* " in *" -json link show "*) cat "{link}" ;; esac\nexit 0\n')
        (fake / "systemctl").write_text(f'#!/bin/sh\necho "systemctl $*" >> "{log}"\nexit 0\n')
        for name in ("ip", "systemctl"):
            (fake / name).chmod(0o755)
        lines = [f"VESSELSTACK_ROOT={app}", "SOCKETCAN_ENABLE=true", f"SOCKETCAN_INTERFACE={iface}",
                 "SOCKETCAN_BITRATE=250000", "VESSELSTACK_CAN_CREATE_VCAN=false"]
        if mode is not None:
            lines.append(f"SIGNALK_MODE={mode}")
        env_file = base / "vesselstack.env"
        env_file.write_text("\n".join(lines) + "\n")
        env = dict(os.environ, PATH=os.pathsep.join([str(fake), os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
                   VESSELSTACK_SYSTEM_ROOT=str(system), VESSELSTACK_SYS_CLASS_NET=str(sysnet))
        result = subprocess.run([str(ROOT / "scripts/configure-hardware.sh"), str(env_file)], env=env,
                                capture_output=True, text=True)
        unit = system / "etc/systemd/system/vesselstack-socketcan.service"
        calls = log.read_text().splitlines() if log.exists() else []
        return result, unit.read_text() if unit.exists() else None, calls

    def exec_lines(self, unit):
        return [line for line in unit.splitlines() if line.startswith("Exec")]

    def assert_never_down_to_start(self, unit):
        for line in self.exec_lines(unit):
            if line.startswith(("ExecStart=", "ExecStartPre=", "ExecStartPost=")):
                self.assertNotIn(" down", line)

    def test_managed_modes_start_through_the_helper_and_stop_takes_the_link_down(self):
        for mode in ("docker", "native"):
            result, unit, calls = self.render(mode=mode)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_never_down_to_start(unit)
            self.assertIn(self.HELPER_START + "can0 --bitrate 250000 --restart-ms 100", unit.splitlines())
            self.assertIn("ExecStop=/usr/sbin/ip link set can0 down", unit.splitlines())
            self.assertIn("RestartPreventExitStatus=3", unit.splitlines())
            self.assertNotIn("@", unit)
            # Rendering only reloads, enables and then reads the link; it never restarts a running unit and never
            # sets the link itself.
            self.assertEqual([c for c in calls if c.startswith("systemctl")],
                             ["systemctl daemon-reload", "systemctl enable --now vesselstack-socketcan.service"])
            self.assertFalse([c for c in calls if c.startswith("ip") and " set " in c], calls)

    def test_existing_mode_and_the_default_have_no_exec_stop(self):
        for mode in ("existing", None):
            result, unit, _ = self.render(mode=mode)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_never_down_to_start(unit)
            self.assertIn(self.HELPER_START + "can0 --bitrate 250000 --restart-ms 100", unit.splitlines())
            self.assertFalse([line for line in unit.splitlines() if line.startswith("ExecStop")], unit)

    def test_the_unit_runs_nothing_from_the_application_folder(self):
        # It starts before a boot-time restore has put the application folder back (Before=docker.service).
        result, unit, _ = self.render(mode="existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in self.exec_lines(unit):
            self.assertNotIn("VESSELSTACK_ROOT", line)
            self.assertNotIn("/opt/vesselstack/", line)
            self.assertNotIn("/app/", line)

    def test_virtual_can_gets_no_can_arguments(self):
        result, unit, _ = self.render(iface="vcan0", mode="existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.HELPER_START + "vcan0", unit.splitlines())
        self.assertNotIn("bitrate", "\n".join(self.exec_lines(unit)))

    def test_missing_helper_or_invalid_mode_renders_nothing(self):
        result, unit, _ = self.render(helper=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("socketcan-link.py", result.stderr)
        self.assertIsNone(unit)
        result, unit, _ = self.render(mode="bogus")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(unit)


if __name__ == "__main__":
    unittest.main()
