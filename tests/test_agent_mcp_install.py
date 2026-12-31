#!/usr/bin/env python3
"""How the installer and the package set up the local MCP adapter: switched off, and only that.

The installer's own lines are run against a made-up system root.  All data is fictional."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
import config_registry
import port_plan
import port_probe

INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNIT = (ROOT / "systemd" / "vesselstack-agent-mcp.service.in").read_text(encoding="utf-8")
SOCKET = (ROOT / "systemd" / "vesselstack-agent-mcp.socket.in").read_text(encoding="utf-8")
CHAT_UNIT = (ROOT / "systemd" / "vesselstack-chat.service.in").read_text(encoding="utf-8")


def between(start, end):
    """The installer's lines from the one holding `start` up to and including the one holding `end`."""
    first = INSTALL.rindex("\n", 0, INSTALL.index(start)) + 1
    last = INSTALL.index("\n", INSTALL.index(end, first) + len(end))
    return INSTALL[first:last + 1]


MODE_LINES = between("AGENT_MCP_MODE=$(", 'case "$AGENT_MCP_MODE" in')
UNIT_LINES = between("# BEGIN agent-mcp unit", '"$SYSTEMD_DIR/vesselstack-chat.service"')


class Installed(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.root = self.dir / "opt"
        self.units = self.dir / "units"
        (self.root / "config").mkdir(parents=True)
        self.units.mkdir()
        self.settings = self.root / "config" / "vesselstack.env"

    def bash(self, script, **env):
        given = dict(os.environ, SOURCE_ROOT=str(ROOT), SCRIPT_DIR=str(ROOT), VESSELSTACK_ROOT=str(self.root),
                     VESSELSTACK_DATA=str(self.dir / "data"), VESSELSTACK_USER="boat", VESSELSTACK_UID="1001",
                     SYSTEM_ROOT=str(self.dir), SYSTEMD_DIR=str(self.units), **env)
        return subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=given, capture_output=True, text=True,
                              check=True).stdout

    def mode(self, **env):
        return self.bash(MODE_LINES + 'printf %s "$AGENT_MCP_MODE"', **env)

    def render(self, account="id() { echo 990; }\n"):
        self.bash(account + "umask 077\n" + MODE_LINES + UNIT_LINES)
        return ((self.units / "vesselstack-agent-mcp.service").read_text(),
                (self.units / "vesselstack-chat.service").read_text())

    def test_the_mode_is_the_installed_one_and_never_the_input_files(self):
        self.assertEqual("off", self.mode(AGENT_MCP_MODE="propose"))  # a new install
        for stored, kept in (("read", "read"), ('"propose"', "propose"), ("off", "off"), ("", "off"),
                             ("yes", "off"), ("read|x", "off")):
            self.settings.write_text("AGENT_MCP_MODE=%s\n" % stored)
            with self.subTest(stored=stored):
                self.assertEqual(kept, self.mode(AGENT_MCP_MODE="read" if kept == "off" else "off"))
        self.settings.write_text("BOAT_NAME=Example\n")
        self.assertEqual("off", self.mode(AGENT_MCP_MODE="read"))
        self.assertIn("\nAGENT_MCP_MODE\n", between("vesselstack_env_keys() {", "\nEOF"))

    def test_the_units_are_rendered_whole_and_switched_off(self):
        adapter, chat = self.render()
        for text in (adapter, chat):
            self.assertIsNone(re.search(r"@[A-Z_]+@", text), text)
        self.assertIn("Environment=BOAT_CHAT_AGENT_MCP=off\n", chat)
        self.assertIn("Environment=BOAT_CHAT_AGENT_TOOLS_UIDS=990\n", chat)
        self.assertIn("Environment=AGENT_MCP_CHAT_UID=1001\n", adapter)
        self.assertIn("ExecStart=/usr/bin/python3 -B %s/agent-mcp/server.py\n" % self.root, adapter)
        socket_unit = (self.dir / "units" / "vesselstack-agent-mcp.socket").read_text()
        self.assertIsNone(re.search(r"@[A-Z_]+@", socket_unit), socket_unit)

    def test_a_missing_account_still_renders_a_chat_unit_that_admits_nobody(self):
        adapter, chat = self.render(account="id() { return 1; }\n")
        self.assertIn("Environment=BOAT_CHAT_AGENT_TOOLS_UIDS=\n", chat)
        # "-" lets the start go on when the group does not exist; the write path may be missing too.
        self.assertIn("ExecStartPre=-+/usr/bin/install -d -m 0750 -o boat -g vesselstack-agent "
                      "/run/vesselstack-agent-tools\n", chat)
        self.assertIn("ReadWritePaths=-/run/vesselstack-agent-tools\n", chat)

    def test_a_reinstall_keeps_the_mode_the_apps_and_the_host_names(self):
        self.render()
        store = self.dir / "var/lib/vesselstack-agent-mcp-clients"
        sys.path.insert(0, str(ROOT / "agent-mcp"))
        import mcp_clients
        self.assertEqual("/" + str(store.relative_to(self.dir)), mcp_clients.STORE_DIR)
        self.assertEqual(0o750, store.stat().st_mode & 0o777)
        (store / "clients.json").write_text("fictional list")
        (store / "hosts").write_text("boat.example.ts.net\n")
        self.settings.write_text("AGENT_MCP_MODE=propose\n")
        _, chat = self.render()
        self.assertIn("Environment=BOAT_CHAT_AGENT_MCP=propose\n", chat)
        self.assertEqual("fictional list", (store / "clients.json").read_text())
        self.assertEqual("boat.example.ts.net\n", (store / "hosts").read_text())

    def test_the_installer_never_touches_the_socket(self):
        # The by-hand restore commands name the socket only to leave it out of what they stop.
        commands = INSTALL.replace("-e vesselstack-agent-mcp.socket | xargs -r sudo systemctl stop", "")
        self.assertNotEqual(commands, INSTALL)
        self.assertNotRegex(commands, r"systemctl[^\n]*vesselstack-agent-mcp\.socket")

    def test_the_installer_never_enables_or_starts_the_adapter(self):
        commands = "\n".join(line for line in INSTALL.splitlines() if 'echo "' not in line)
        self.assertEqual(["try-restart "], re.findall(r"systemctl ([^\n|&;]*?)vesselstack-agent-mcp", commands))

    def test_boat_chats_own_settings_file_cannot_override_the_unit(self):
        stale = self.dir / "boat-chat.env"
        stale.write_text("BOAT_CHAT_AGENT_MCP=propose\n export BOAT_CHAT_AGENT_TOOLS_UIDS = 0\n"
                         "BOAT_CHAT_AGENT_TOOLS_SOCKET=/tmp/x\nBOAT_CHAT_AGENT_TOOLS=read\n")
        line = between('BOAT_CHAT_AGENT_(MCP|', 'BOAT_CHAT_AGENT_(MCP|')
        if sys.platform == "darwin":  # BSD sed takes the suffix of -i as its own argument
            line = line.replace("sed -i -E", "sed -i '' -E")
        self.bash(line, boat_chat_temp=str(stale))
        self.assertEqual("BOAT_CHAT_AGENT_TOOLS=read\n", stale.read_text())

    def test_the_account_has_its_own_group_and_no_other(self):
        line, = [line for line in INSTALL.splitlines() if "useradd" in line and "vesselstack-agent" in line]
        self.assertIn("--user-group --no-create-home --shell /usr/sbin/nologin vesselstack-agent", line)
        self.assertNotIn("-G", line.split())
        self.assertIsNone(re.search(r"(usermod|gpasswd|adduser)[^\n]*vesselstack-agent", INSTALL))

    def test_the_unit_is_confined(self):
        lines = UNIT.splitlines()
        for wanted in ("User=vesselstack-agent", "Group=vesselstack-agent", "NoNewPrivileges=true",
                       "PrivateTmp=true", "PrivateDevices=true", "ProtectSystem=strict", "ProtectHome=true",
                       "CapabilityBoundingSet=", "IPAddressDeny=any", "IPAddressAllow=localhost",
                       "RestrictAddressFamilies=AF_UNIX", "TasksMax=32", "Restart=on-failure",
                       "UMask=0077", "MemoryHigh=64M", "MemoryMax=96M", "StateDirectory=vesselstack-agent-mcp",
                       "WorkingDirectory=@VESSELSTACK_ROOT@"):
            self.assertIn(wanted, lines)
        hidden, = [line for line in lines if line.startswith("InaccessiblePaths=")]
        self.assertEqual({"-@VESSELSTACK_ROOT@/config", "-@VESSELSTACK_DATA@", "-/run/vesselstack-agent-write",
                          "-/var/lib/vesselstack-agent-write", "-/var/lib/vesselstack/agent-write"},
                         set(hidden.partition("=")[2].split()))
        self.assertNotIn("SupplementaryGroups", UNIT)
        # No setting moves it off 127.0.0.1:8791.
        self.assertNotRegex(UNIT, r"AGENT_MCP_(PORT|HOST|BIND)")
        self.assertIn('BIND = "127.0.0.1"', (ROOT / "agent-mcp" / "mcp_http.py").read_text())

    def test_the_code_is_copied_and_kept_for_reruns(self):
        copied = between('rm -rf -- "$VESSELSTACK_ROOT/agent-mcp"', '"$VESSELSTACK_ROOT/VERSION"')
        (self.dir / "umask").mkdir()
        self.bash("umask 077\n" + copied)
        for name in ("server.py", "mcp_admin.py", "mcp_protocol.py"):
            self.assertEqual(0o644, (self.root / "agent-mcp" / name).stat().st_mode & 0o777)
        self.assertIn("agent-write agent-mcp common", between("-cf - install.sh VERSION", "gateway"))


class Ports(unittest.TestCase):
    def rows(self, mode):
        settings = {"AGENT_MCP_MODE": mode} if mode else {}
        return [row for row in port_plan.endpoints(settings) if row["service"] == "agent-mcp"]

    def test_the_port_is_planned_only_while_the_mode_is_on(self):
        self.assertEqual([], self.rows(""))
        self.assertEqual([], self.rows("off"))
        for mode in ("read", "propose"):
            row, = self.rows(mode)
            self.assertEqual(("127.0.0.1", 8791, ""), (row["host"], row["port"], row["key"]))

    def test_a_taken_port_is_a_conflict_and_our_own_service_is_not(self):
        root = Path("/opt/vesselstack")
        for group, directory, expected in (("/user.slice/other.scope", "/tmp", 1),
                                           ("/system.slice/vesselstack-agent-mcp.service", str(root), 0)):
            listeners = [("127.0.0.1", 8791, "python3", group, directory)]
            with self.subTest(group=group), mock.patch.object(port_probe, "_listeners", return_value=listeners), \
                    mock.patch.object(port_probe, "_docker_list", return_value=[]):
                self.assertEqual(expected, len(port_probe.inspect_ports(self.rows("read"), root)))

    def test_the_installer_checks_the_installed_mode_not_its_input(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "config" / "vesselstack.env").write_text("AGENT_MCP_MODE=read\n")
            listeners = [("127.0.0.1", 8791, "other", "/user.slice/other.scope", "/tmp")]
            probe = port_plan.port_probe  # the "common." copy the plan itself uses
            with mock.patch.object(probe, "_listeners", return_value=listeners), \
                    mock.patch.object(probe, "_docker_list", return_value=[]):
                for given, repairing, found in (("off", True, True), ("off", False, False)):
                    rows = port_plan.check({"AGENT_MCP_MODE": given}, root, repairing=repairing)
                    self.assertEqual(found, "agent-mcp" in {row["service"] for row in rows})
                (root / "config" / "vesselstack.env").unlink()  # a new install: off, so the port is not asked for
                rows = port_plan.check({"AGENT_MCP_MODE": "read"}, root, repairing=True)
                self.assertNotIn("agent-mcp", {row["service"] for row in rows})

    def test_the_setting_is_registered_off(self):
        self.assertEqual("off", config_registry.SETTINGS["AGENT_MCP_MODE"].default)
        with self.assertRaises(ValueError):
            config_registry.validate_value("AGENT_MCP_MODE", "on")
        self.assertIn('\nAGENT_MCP_MODE="off"\n', (ROOT / "vesselstack.example.env").read_text())


class SocketUnit(unittest.TestCase):
    """What keeps port 8791 taken.  A start or trigger limit, or a failure that is not waited out, would close
    the socket or spin."""

    def test_the_socket_holds_the_loopback_port(self):
        lines = SOCKET.splitlines()
        for wanted in ("ListenStream=127.0.0.1:8791", "Accept=no", "TriggerLimitIntervalSec=0",
                       "Before=tailscaled.service", "WantedBy=sockets.target"):
            self.assertIn(wanted, lines)
        # Nothing about the installed tree may stop the port from being taken at a boot.
        self.assertNotIn("\nCondition", SOCKET)
        self.assertNotIn("@VESSELSTACK", SOCKET)
        for unwanted in ("FreeBind", "ReusePort"):
            self.assertNotIn(unwanted + "=", SOCKET)

    def test_every_failure_of_the_service_waits_and_none_reaches_a_limit(self):
        lines = UNIT.splitlines()
        for wanted in ("StartLimitIntervalSec=0", "Restart=on-failure", "RestartSec=10",
                       "Requires=vesselstack-agent-mcp.socket", "RestrictAddressFamilies=AF_UNIX"):
            self.assertIn(wanted, lines)
        for skipped in ("ConditionPathExists=", "RestartPreventExitStatus="):
            self.assertNotIn("\n" + skipped, UNIT)
        self.assertRegex((ROOT / "agent-mcp" / "server.py").read_text(), r"type\(error\).__name__\)\n\s*return 1\n")

    def test_our_socket_is_not_a_conflict_and_another_holder_is(self):
        row = port_plan.endpoints({"AGENT_MCP_MODE": "read"})
        row = [item for item in row if item["service"] == "agent-mcp"]
        held = ["ActiveState=active", "Listen=127.0.0.1:8791 (Stream)"]
        listeners = [("127.0.0.1", 8791, "systemd", "0::/init.scope", "")]
        for shown, expected in ((held, 0), (["ActiveState=inactive", held[1]], 1),
                                (["ActiveState=active", "Listen=127.0.0.1:9 (Stream)"], 1)):
            with self.subTest(shown=shown), mock.patch.object(port_probe, "_listeners", return_value=listeners), \
                    mock.patch.object(port_probe, "_docker_list", return_value=[]), \
                    mock.patch.object(port_probe, "_lines", return_value=shown):
                self.assertEqual(expected, len(port_probe.inspect_ports(row, Path("/opt/vesselstack"))))


if __name__ == "__main__":
    unittest.main()
