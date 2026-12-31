"""vesselstackctl's restore steps for connected AI apps, and what tailscale serves on port 8791.

The functions are taken from the controller and run with stand-ins.  The whole commands are covered by
tests/test-agent-mcp-ctl.sh, which needs a Linux container.
"""
import base64
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = (ROOT / "scripts/vesselstackctl").read_text()
NAME = "boat.example-tailnet.ts.net:8791"
OURS = {"TCP": {"8791": {"HTTPS": True}},
        "Web": {NAME: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8791"}}}}}


def function(name):
    start = CTL.index(f"\n{name}() {{") + 1
    line = CTL[start:CTL.index("\n", start)]
    return line if line.endswith("}") else CTL[start:CTL.index("\n}\n", start) + 3]


FUNCTIONS = "\n".join(function(name) for name in (
    "mcp_admin", "mcp_no_store", "mcp_removal_pending", "mcp_revoke_all", "mcp_record_read", "mcp_recorded", "mcp_serve_state",
    "mcp_serve_state_sure", "mcp_tailscale_absent", "mcp_unpublish", "mcp_rename_hint", "mcp_release",
    "mcp_restore_revoke", "mcp_restore_prepare", "mcp_rollback_off", "mcp_enable_rollback", "mcp_write_line",
    "mcp_finish_words", "mcp_finish_hint", "mcp_ts_running", "mcp_saved_words", "remote_status_line", "mcp_mode", "mcp_on", "mcp_chat_value", "env_file_value", "set_env_key"))
REMOTE_PARSE = CTL[CTL.index("\nREMOTE_PARSE='") + 1:CTL.index("\n'\n", CTL.index("\nREMOTE_PARSE='")) + 3]
SOCKET, SERVICE = "vesselstack-agent-mcp.socket", "vesselstack-agent-mcp.service"
RELEASED = f"systemctl disable --now {SOCKET} {SERVICE}"


class Controller(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.store = self.base / "store"
        self.record = self.base / "record"
        self.serve = self.base / "serve.json"
        self.log = self.base / "log"
        self.log.write_text("")
        self.units = self.base / "units"
        self.units.mkdir()
        (self.units / SOCKET).write_text("fictional\n")
        (self.units / SERVICE).write_text("fictional\n")
        self.chat = self.base / "chat.service"
        self.env = self.base / "vesselstack.env"
        self.env.write_text("AGENT_MCP_MODE=off\n")

    def bash(self, body, revoke_status=0):
        script = "\n".join([
            "set -u",
            f'MCP_STORE_DIR="{self.store}"; MCP_SERVE_RECORD="{self.record}"; MCP_SERVE_INTENT="{self.record}.intent"; MCP_PORT=8791',
            f'MCP_CHAT_UNIT="{self.chat}"; SYSTEMD_DIR="{self.units}"; ENV_FILE="{self.env}"',
            f'MCP_UNIT={SERVICE}; MCP_SOCKET={SOCKET}; MCP_USER=vesselstack-agent; SYSTEM_ROOT="{self.base}"',
            'MCP_STATUS_TRIES=3; MCP_STATUS_PAUSE=0; MCP_STATUS_LIMIT=5; MCP_SEEN_STATE=',
            REMOTE_PARSE,
            f'systemctl() {{ if [ "$1" = show ]; then echo not-found; else echo "systemctl $*" >> "{self.log}"; fi; }}',
            'timeout() { shift; "$@"; }',
            # GNU chown/chmod --reference are not on every test machine.
            'chown() { :; }; chmod() { :; }',
            f'tailscale() {{ if [ "$1" = status ]; then echo \'{{"BackendState": "Running"}}\'; '
            f'elif [ "$2" = status ]; then cat "{self.serve}"; else echo "tailscale $*" >> "{self.log}"; '
            f'echo "{{}}" > "{self.serve}"; fi; }}',
            FUNCTIONS,
            # What these do is the whole controller's test; here only the order counts.
            *(f'{name}() {{ echo "{name}" >> "{self.log}"; }}'
              for name in ("mcp_off_everywhere", "mcp_hold_and_say")),
            f'mcp_admin() {{ echo "admin $*" >> "{self.log}"; return {revoke_status}; }}',
            body,
        ])
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)

    def state(self, config, ours=NAME):
        self.serve.write_text(config if isinstance(config, str) else json.dumps(config))
        result = self.bash(f'mcp_serve_state "{ours}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_a_written_line_flushes_the_folder_after_the_rename(self):
        body = function("mcp_write_line")
        self.assertLess(body.index("os.rename(temporary, path)"), body.index("os.fsync(folder)"))
        result = self.bash(f'SYSTEM_ROOT=x; mcp_write_line "{self.record}" 600 "" fictional')
        self.assertEqual((0, "fictional\n"), (result.returncode, self.record.read_text()), result.stderr)

    def test_only_exactly_our_handler_is_ours(self):
        self.assertEqual(self.state(OURS), "ours")
        self.assertEqual(self.state({}), "free")
        self.assertEqual(self.state("null"), "free")
        self.assertEqual(self.state({"TCP": {"443": {"HTTPS": True}}}), "free")
        self.assertEqual(self.state(OURS, ""), "tangled")
        self.assertEqual(self.state(OURS, "renamed.example-tailnet.ts.net:8791"), "tangled")
        self.assertEqual(self.state(dict(OURS, AllowFunnel={NAME: True})), "tangled")
        two = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8791"}, "/x": {"Path": "/srv"}}}
        self.assertEqual(self.state(dict(OURS, Web={NAME: two})), "tangled")
        self.assertEqual(self.state({"TCP": {"8791": {"TCPForward": "127.0.0.1:22"}}}), "other")
        self.assertEqual(self.state({"Foreground": {"a": {"TCP": {"8791": {"HTTPS": True}}}}}), "other")
        self.assertEqual(self.state({"Services": {"svc:x": {"TCP": {"8791": {"HTTPS": True}}}}}), "other")
        for bad in ("", "nonsense", "[]", '{"TCP": []}', '{"Web": "x"}'):
            self.assertEqual(self.state(bad), "unreadable", bad)

    def revoke_setup(self):
        self.store.mkdir()
        (self.store / "clients.json").write_text("fictional\n")
        self.record.write_text(NAME + "\n")
        self.serve.write_text(json.dumps(OURS))

    def revoke_setup_again(self):
        self.record.write_text(NAME + "\n")
        self.serve.write_text(json.dumps(OURS))

    def logged(self):
        return self.log.read_text().splitlines()

    def test_a_restore_removes_our_handler_then_revokes_then_gives_the_port_back(self):
        self.revoke_setup()
        result = self.bash("mcp_restore_revoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(["tailscale serve --https=8791 off", "mcp_off_everywhere", "admin revoke-all", RELEASED],
                         self.logged())
        self.assertFalse(self.record.exists())
        self.assertIn("Connected apps are off", result.stderr)

    def test_a_restore_stops_when_the_keys_cannot_be_revoked(self):
        self.revoke_setup()
        result = self.bash("mcp_restore_revoke", revoke_status=3)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(RELEASED, self.logged())
        # The caller aborts on that status, before the phase in which anything is stopped is recorded.
        commit = function("restore_commit_transaction")
        abort = commit.index('restore_abort "$journal" "$why"')
        self.assertIn('why="connected AI apps could not be withdrawn from the tailnet and their access keys revoked"', commit)
        self.assertLess(commit.index("mcp_restore_revoke || revoked=$?"), abort)
        self.assertLess(abort, commit.index('restore_enter "$journal" stopping'))

    def test_a_restore_does_not_start_while_the_handler_cannot_be_confirmed_gone(self):
        state = self.base / "var/lib/tailscale/tailscaled.state"
        state.parent.mkdir(parents=True)
        state.write_text("fictional\n")
        for stand_in in ('tailscale() { [ "$2" != status ] || cat "%s"; }' % self.serve,  # "off" leaves it
                         "unset -f tailscale; PATH=/usr/bin:/bin; command() { return 1; }"):  # program gone, state left
            with self.subTest(stand_in=stand_in):
                if not self.store.exists():
                    self.revoke_setup()
                self.log.write_text("")
                result = self.bash(stand_in + "\nmcp_restore_revoke")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(["mcp_off_everywhere", "mcp_hold_and_say"], self.logged())
                self.assertTrue(self.record.exists())
                self.assertIn("sudo vesselstackctl agent-mcp disable", result.stderr)

    def test_a_handler_that_is_no_longer_ours_is_left_alone(self):
        self.revoke_setup()
        foreign = json.dumps({"TCP": {"8791": {"TCPForward": "127.0.0.1:22"}}})
        self.serve.write_text(foreign)
        result = self.bash("mcp_restore_revoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.serve.read_text(), foreign)
        self.assertNotIn("tailscale serve", self.log.read_text())

    def test_a_rollback_that_cannot_withdraw_keeps_the_name_and_the_socket(self):
        # The record is already written and the intent gone when the failure comes, and the handler will not go:
        # dropping the record there would leave nothing to say that the port must stay.
        self.revoke_setup()
        result = self.bash("\n".join([
            'tailscale() { [ "$2" != status ] || cat "%s"; }' % self.serve,
            'mcp_socket_held() { return 1; }; mcp_hold() { echo mcp_hold >> "%s"; }; mcp_recorded_name=1' % self.log,
            'tried_publish=1; tried_unpublish=0; name=boat.example-tailnet.ts.net; maybe_left=$name:8791',
            'old_record=""; old_state=free; old_hosts=""; lookups_copy=""; old_active=1; old_enabled=1; touched=0',
            'old_socket=0; old_socket_enabled=0; old_mode=off',
            'systemctl() { echo "systemctl $*" >> "%s"; }' % self.log,
            "mcp_enable_rollback",
        ]))
        intent = Path(f"{self.record}.intent")
        self.assertEqual(intent.read_text(), NAME + "\n", result.stderr)
        self.assertFalse(self.record.exists())
        self.assertIn("mcp_hold", self.logged())
        self.assertFalse([line for line in self.logged() if SOCKET in line])
        self.assertIn("could not be put back completely", result.stderr)

    def test_after_a_rollback_connected_apps_stay_off(self):
        # The snapshot put back a chat unit from before the restore turned the mode off.
        self.chat.write_text("Environment=BOAT_CHAT_AGENT_MCP=read\n")
        result = self.bash('mcp_chat_set() { echo "chat $1" >> "%s"; }\nmcp_rollback_off' % self.log)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(["chat off", RELEASED], self.logged())
        text = (ROOT / "scripts/vesselstackctl").read_text()
        run = function("restore_reconcile_run")
        self.assertLess(run.index("restore_restore_externals \"$journal\""), run.index("mcp_rollback_off"))
        self.assertLess(run.index("mcp_rollback_off"), run.index("systemctl daemon-reload"))

    def test_a_rollback_without_systemd_also_leaves_connected_apps_off(self):
        # A rescue system: nothing can be reloaded or started, but the next boot reads what was put back.
        run = function("restore_reconcile_run")
        start = run.index('            rm -f -- "$journal/removed-units"')
        step = run[start:run.index("            need_start=1 ;;", start)]
        self.chat.write_text("Environment=BOAT_CHAT_AGENT_MCP=read\n")
        result = self.bash("\n".join([
            f'mcp_chat_set() {{ echo "chat $1" >> "{self.log}"; }}',
            f'journal="{self.base}"; externals_restored=1',
            "restore_systemd_running() { return 1; }",
            step,
        ]))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(["chat off", RELEASED], self.logged())

    def test_a_restore_that_cannot_revoke_says_what_already_happened(self):
        self.revoke_setup()
        result = self.bash("mcp_restore_revoke", revoke_status=3)
        self.assertIn("address was already removed, but their access keys were NOT", result.stderr)
        self.assertNotIn("Connected apps are off", result.stderr)
        self.revoke_setup_again()
        result = self.bash("mcp_off_everywhere() { return 1; }\nmcp_restore_revoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Connected apps are off", result.stderr)

    def test_a_removal_that_could_only_block_the_keys_says_the_list_needs_cleaning_up(self):
        sys.path.insert(0, str(ROOT / "agent-mcp"))
        self.addCleanup(sys.path.remove, str(ROOT / "agent-mcp"))
        import mcp_admin
        self.revoke_setup()
        stand_in = f'mcp_admin() {{ echo "{mcp_admin.MARKED}"; }}\n'
        result = self.bash(stand_in + "mcp_revoke_all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("No app key works now", result.stderr)
        self.assertIn("sudo vesselstackctl agent client revoke --all", result.stderr)
        self.revoke_setup_again()
        result = self.bash(stand_in + "mcp_restore_revoke")
        self.assertIn("stopped their access keys", result.stderr)
        self.assertNotIn("and access keys", result.stderr)

    def test_a_marker_without_a_list_still_needs_the_helper(self):
        self.store.mkdir()
        for marker in ("apps-to-be-removed", "apps-blocked"):
            with self.subTest(marker=marker):
                (self.store / marker).write_text("")
                self.log.write_text("")
                self.assertEqual(self.bash("mcp_revoke_all").returncode, 0)
                self.assertEqual(self.logged(), ["admin revoke-all"])
                (self.store / marker).unlink()

    def test_removing_a_key_takes_no_lifecycle_lock(self):
        check = function("command_needs_lifecycle_lock")
        for args, locked in (("agent client revoke laptop", False), ("agent client revoke --all", False),
                             ("agent client revoke --all --json", False), ("agent client list", False),
                             ("agent client add laptop", True), ("agent-mcp disable", True),
                             ("agent-mcp enable", True)):
            done = subprocess.run(["bash", "-c", check + "command_needs_lifecycle_lock " + args])
            self.assertEqual(done.returncode == 0, locked, args)

    def test_a_connection_lost_while_serve_status_is_read_is_unreadable(self):
        asked = self.base / "asked"
        for config in (OURS, {}):
            asked.unlink(missing_ok=True)
            self.serve.write_text(json.dumps(config))
            result = self.bash("\n".join([
                f'tailscale() {{ if [ "$1" = status ]; then if [ -e "{asked}" ]; then echo \'{{"BackendState": "Starting"}}\'; '
                f'else : > "{asked}"; echo \'{{"BackendState": "Running"}}\'; fi; else cat "{self.serve}"; fi; }}',
                f'mcp_serve_state "{NAME}"',
            ]))
            self.assertEqual(result.stdout, "unreadable", config)
        # Also when an earlier answer was kept for the other steps of a command.
        result = self.bash("\n".join([
            f'tailscale() {{ if [ "$1" = status ]; then echo \'{{"BackendState": "Starting"}}\'; else cat "{self.serve}"; fi; }}',
            f'MCP_TS_RUNNING=yes; mcp_serve_state "{NAME}"',
        ]))
        self.assertEqual(result.stdout, "unreadable")

    def test_an_unspecified_target_on_the_port_reaches_the_adapter(self):
        saved = self.base / "var/lib/tailscale/tailscaled.state"
        saved.parent.mkdir(parents=True)
        for target in ("http://0.0.0.0:8791", "http://[::]:8791", "[::ffff:0.0.0.0]:8791", "0.0.0.0:8791"):
            with self.subTest(target=target):
                web = {"TCP": {"443": {"HTTPS": True}},
                       "Web": {"boat.example-tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": target}}}}}
                saved.unlink(missing_ok=True)
                self.assertEqual(self.state(web), "tangled")
                self.assertEqual(self.state({"TCP": {"10000": {"TCPForward": target}}}), "tangled")
                stored = base64.b64encode(json.dumps(web).encode()).decode()
                saved.write_text(json.dumps({"_serve/made-up": stored}))
                self.assertEqual(self.state({}), "saved")
        saved.unlink()
        self.assertEqual(self.state({"TCP": {"10000": {"TCPForward": "0.0.0.0:22"}}}), "free")

    def test_only_one_function_stops_disables_or_removes_the_socket_unit(self):
        release = function("mcp_release")
        rest = CTL.replace(release, "")
        self.assertNotEqual(rest, CTL)
        acting = re.compile(r"systemctl[^\n#]*\s(stop|disable|mask)\b|\brm\s+-|uninstall_disable|stop_unit_if_present")
        named = re.compile(r"MCP_SOCKET\b|vesselstack-agent-mcp\.socket")
        for line in rest.splitlines():
            if not named.search(line) or not acting.search(line):
                continue
            # The staged copy of a backup, not this computer's units, the loop that skips the socket, and the
            # by-hand restore commands, which leave it out of what they stop.
            allowed = ('"${tree:?}$SYSTEMD_DIR"' in line or '[ "$unit" = "$MCP_SOCKET" ] ||' in line
                       or "-e vesselstack-agent-mcp.socket | xargs" in line)
            self.assertTrue(allowed, line)
        # The generic stop paths.
        self.assertIn("vesselstack-agent-mcp.socket) return 0", function("restore_not_a_writer"))
        sync = function("restore_sync_system_files")
        self.assertLess(sync.index("mcp_release ||"), sync.index("*.wants/vesselstack-agent-mcp.socket"))
        self.assertIn('[ "$unit" = "$MCP_SOCKET" ] || systemctl stop "$unit"', sync)
        self.assertIn('case "$p" in */"$MCP_SOCKET") ! mcp_recorded || continue', function("restore_restore_externals"))
        for name in ("stop_stack", "uninstall_stack"):
            self.assertIsNone(named.search(function(name)), name)

    def test_the_staged_tree_has_connected_apps_off(self):
        # Also what a restore with --skip-installer starts: nothing renders the chat unit again.
        tree, root = self.base / "stage", "/opt/vesselstack"
        units = tree / "etc/systemd/system"
        (units / "multi-user.target.wants").mkdir(parents=True)
        (tree / "opt/vesselstack/config").mkdir(parents=True)
        env = tree / "opt/vesselstack/config/vesselstack.env"
        env.write_text('AGENT_MCP_MODE="propose"\nBOAT_NAME=Example\n')
        unit = units / "vesselstack-chat.service"
        unit.write_text("[Service]\nEnvironment=BOAT_CHAT_AGENT_MCP=propose\nEnvironment=BOAT_CHAT_AGENT_TOOLS_UIDS=4321\nExecStart=/bin/true\n")
        link = units / "multi-user.target.wants/vesselstack-agent-mcp.service"
        link.symlink_to("../vesselstack-agent-mcp.service")
        (units / "sockets.target.wants").mkdir()
        port = units / "sockets.target.wants/vesselstack-agent-mcp.socket"
        port.symlink_to("../vesselstack-agent-mcp.socket")
        here = 'MCP_CHAT_UNIT=/etc/systemd/system/vesselstack-chat.service; SYSTEMD_DIR=/etc/systemd/system\n'
        result = self.bash(here + f'id() {{ echo 777; }}; mcp_restore_prepare "{tree}" {root}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("AGENT_MCP_MODE=off\n", env.read_text())
        self.assertIn("Environment=BOAT_CHAT_AGENT_MCP=off\n", unit.read_text())
        self.assertIn("Environment=BOAT_CHAT_AGENT_TOOLS_UIDS=777\n", unit.read_text())
        self.assertFalse(link.is_symlink())
        self.assertFalse(port.is_symlink())


if __name__ == "__main__":
    unittest.main()
