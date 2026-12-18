import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vesselstack-firewall"


def render(**environment):
    env = {"PATH": os.environ["PATH"], "VESSELSTACK_ENV": "/nonexistent"}
    env.update(environment)
    return subprocess.run([str(SCRIPT), "print"], env=env, capture_output=True, text=True)


class FirewallRenderTests(unittest.TestCase):
    def test_private_gateway_respects_untrusted_interface(self):
        rules = render(SECURE_APP_ACCESS="true").stdout
        self.assertEqual(rules.count("--dports 9442,9443 "), 2)
        self.assertEqual(render().stdout.count("--dports 9442,9443 "), 2)

    def test_default_policy_drops_admin_ports_only(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("-A VESSELSTACK-INPUT -i wlan0 -p tcp -m multiport --dports 1883,8086,9090,43000,1880,10110,3000,8123,8765,8780 -m conntrack --ctstate NEW -j DROP", out)
        self.assertIn("-A VESSELSTACK-DOCKER -i wlan0 -p tcp -m multiport --dports 1883,3000,8086,9090,1880 -m conntrack --ctstate NEW -j DROP", out)
        self.assertNotIn("ESTABLISHED", out)

    def test_nodered_port_is_dropped_unconditionally(self):
        out = render(NODERED_ENABLE="true").stdout
        self.assertIn("--dports 1883,8086,9090,43000,1880,10110,3000,8123,8765,8780 -m conntrack --ctstate NEW -j DROP", out)
        self.assertIn("-A VESSELSTACK-DOCKER -i wlan0 -p tcp -m multiport --dports 1883,3000,8086,9090,1880 -m conntrack --ctstate NEW -j DROP", out)
        out = render(NODERED_ENABLE="true", NODERED_PORT="1881").stdout
        self.assertIn("--dports 1883,8086,9090,43000,1881,10110,3000,8123,8765,8780 -m conntrack --ctstate NEW -j DROP", out)
        self.assertIn("--dports 1883,3000,8086,9090,1880 -m conntrack --ctstate NEW -j DROP", out)  # the container port is fixed
        # Not gated on NODERED_ENABLE: a stale container or a later enable is never exposed.
        self.assertIn("--dports 1883,8086,9090,43000,1880,10110,3000,8123,8765,8780 -m conntrack --ctstate NEW -j DROP", render(NODERED_ENABLE="false").stdout)
        self.assertIn("--dports 1883,3000,8086,9090,1880 -m conntrack --ctstate NEW -j DROP", render().stdout)

    def test_default_policy_covers_host_services_for_both_families(self):
        out = render().stdout
        v4, rest = out.split("# ip6tables", 1)
        v6 = rest.split("# iptables (IPv4) VESSELSTACK-DOCKER", 1)[0]
        for family in (v4, v6):
            line = next(x for x in family.splitlines() if "-A VESSELSTACK-INPUT" in x and "multiport" in x)
            self.assertIn("-m conntrack --ctstate NEW -j DROP", line)
            for port in ("3000", "8123", "8765", "8780"):
                self.assertIn(port, line.split("--dports ")[1].split(" ")[0].split(","))
        out = render(BOAT_CHAT_PORT="9001", CONTROL_PANEL_PORT="9002").stdout
        self.assertIn("10110,3000,8123,9001,9002 -m conntrack --ctstate NEW -j DROP", out)
        for bad in ("x", "0", "70000", "80;reboot"):
            self.assertNotEqual(render(BOAT_CHAT_PORT=bad).returncode, 0, bad)
            self.assertNotEqual(render(CONTROL_PANEL_PORT=bad).returncode, 0, bad)

    def test_default_mode_honours_the_allow_list_before_the_drops(self):
        out = render(VESSELSTACK_FIREWALL_ALLOW_TCP="22,3000").stdout
        v4, rest = out.split("# ip6tables", 1)
        v6, docker = rest.split("# iptables (IPv4) VESSELSTACK-DOCKER", 1)
        for family in (v4, v6):
            lines = family.splitlines()
            allow = lines.index("-A VESSELSTACK-INPUT -i wlan0 -p tcp --dport 3000 -j RETURN")
            drop = next(i for i, x in enumerate(lines) if "multiport" in x and x.endswith("-j DROP"))
            self.assertIn("3000", lines[drop].split("--dports ")[1].split(" ")[0].split(","))
            self.assertLess(allow, drop)
        lines = docker.splitlines()
        allow = lines.index("-A VESSELSTACK-DOCKER -i wlan0 -p tcp -m conntrack --ctorigdstport 3000 -j RETURN")
        drop = next(i for i, x in enumerate(lines) if "multiport" in x and x.endswith("-j DROP"))
        self.assertLess(allow, drop)
        # The default allow-list (22) adds only RETURN rules for 22; the drops are unchanged.
        default = render().stdout
        added = [x for x in default.splitlines() if x.endswith("-j RETURN") and " 22 " in x]
        self.assertEqual(len(added), 3, added)
        without = render(VESSELSTACK_FIREWALL_ALLOW_TCP="").stdout.splitlines()
        self.assertEqual([x for x in default.splitlines()[1:] if x not in added], without[1:])
        self.assertEqual([x for x in default.splitlines() if x.endswith("DROP")],
                         [x for x in render(VESSELSTACK_FIREWALL_ALLOW_TCP="").stdout.splitlines() if x.endswith("DROP")])
        self.assertNotIn("ctorigdstport", render(VESSELSTACK_FIREWALL_ALLOW_TCP="").stdout)

    def test_strict_policy_has_no_ctstate_new_match(self):
        self.assertNotIn("ctstate NEW", render(VESSELSTACK_FIREWALL_STRICT="true").stdout)

    def test_tailscale_interface_is_never_mentioned(self):
        # Rules match only the untrusted interface, so tailnet traffic needs no allowance (README "Remote access with Tailscale").
        for environment in ({}, {"VESSELSTACK_FIREWALL_STRICT": "true"},
                            {"VESSELSTACK_FIREWALL_STRICT": "true", "VESSELSTACK_FIREWALL_ALLOW_UDP": "41641"}):
            out = render(**environment).stdout
            self.assertNotIn("tailscale0", out)
            self.assertNotIn("tailscale", out)
        self.assertIn("-p udp --dport 41641 -j RETURN", render(VESSELSTACK_FIREWALL_STRICT="true", VESSELSTACK_FIREWALL_ALLOW_UDP="41641").stdout)

    def test_homepage_is_covered_by_the_container_port_rule_and_no_published_port_rule(self):
        for port in ("80", "8088"):
            out = render(HOMEPAGE_PORT=port).stdout
            self.assertIn("--dports 1883,3000,8086,9090,1880 -m conntrack --ctstate NEW -j DROP", out)
            # Matching the published port would also drop replies to outbound HTTP on port 80. Only the
            # allow-list (default 22) matches published ports, and only to RETURN, never to DROP.
            for line in out.splitlines():
                if "ctorigdstport" in line:
                    self.assertTrue(line.endswith("-j RETURN"), line)
                    self.assertIn("--ctorigdstport 22 ", line)
        self.assertEqual(render(HOMEPAGE_PORT="x").returncode, 0)

    def test_payload_is_atomic_restore_input(self):
        out = render().stdout
        self.assertIn("*filter\n:VESSELSTACK-INPUT - [0:0]\n-F VESSELSTACK-INPUT\n", out)
        self.assertEqual(out.count("COMMIT"), 3)
        self.assertIn("-A VESSELSTACK-INPUT -j RETURN\nCOMMIT", out)

    def test_strict_defaults_allow_only_ssh(self):
        out = render(VESSELSTACK_FIREWALL_STRICT="true").stdout
        self.assertIn("-A VESSELSTACK-INPUT -i wlan0 -p tcp --dport 22 -j RETURN", out)
        self.assertIn("-A VESSELSTACK-INPUT -i wlan0 -j DROP", out)
        self.assertIn("-A VESSELSTACK-INPUT -i wlan0 -p ipv6-icmp -j RETURN", out)
        self.assertIn("-A VESSELSTACK-INPUT -i wlan0 -p udp --dport 68 -j RETURN", out)
        self.assertIn("-A VESSELSTACK-DOCKER -i wlan0 -j DROP", out)
        for exposed in ("3000", "8765", "80", "443"):
            self.assertNotIn(f"--dport {exposed} ", out)
        self.assertIn("-i wlan0 -j DROP\n-A VESSELSTACK-INPUT -j RETURN\nCOMMIT", out)

    def test_strict_allow_lists_are_configurable(self):
        out = render(
            VESSELSTACK_FIREWALL_STRICT="true",
            VESSELSTACK_FIREWALL_ALLOW_TCP="22,8765,5000:5100",
            VESSELSTACK_FIREWALL_ALLOW_UDP="5353",
            VESSELSTACK_UNTRUSTED_INTERFACE="wlan1",
        ).stdout
        self.assertIn("-A VESSELSTACK-INPUT -i wlan1 -p tcp --dport 8765 -j RETURN", out)
        self.assertIn("-A VESSELSTACK-INPUT -i wlan1 -p tcp --dport 5000:5100 -j RETURN", out)
        self.assertIn("-A VESSELSTACK-INPUT -i wlan1 -p udp --dport 5353 -j RETURN", out)
        self.assertIn("--ctorigdstport 8765 -j RETURN", out)

    def test_empty_allow_list_allows_nothing(self):
        out = render(VESSELSTACK_FIREWALL_STRICT="true", VESSELSTACK_FIREWALL_ALLOW_TCP="").stdout
        self.assertNotIn("--dport 22", out)

    def test_invalid_input_is_rejected(self):
        for bad in (
            {"VESSELSTACK_FIREWALL_STRICT": "yes"},
            {"VESSELSTACK_FIREWALL_ALLOW_TCP": "22;reboot"},
            {"VESSELSTACK_FIREWALL_ALLOW_TCP": "70000"},
            {"VESSELSTACK_FIREWALL_ALLOW_UDP": "0"},
            {"VESSELSTACK_UNTRUSTED_INTERFACE": "wlan0 -j ACCEPT"},
        ):
            self.assertNotEqual(render(**bad).returncode, 0, bad)

    def test_print_mode_reads_env_file_and_needs_no_root(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "vesselstack.env"
            env.write_text("VESSELSTACK_FIREWALL_STRICT=true\nVESSELSTACK_FIREWALL_ALLOW_TCP='22,80'\nMQTT_PORT=1999\n")
            out = render(VESSELSTACK_ENV=str(env)).stdout
        self.assertIn("--dport 80 -j RETURN", out)

    def test_unknown_action_is_a_usage_error(self):
        result = subprocess.run([str(SCRIPT), "bogus"], capture_output=True, text=True, env={"PATH": os.environ["PATH"], "VESSELSTACK_ENV": "/nonexistent"})
        self.assertEqual(result.returncode, 2)


STUB = """#!/bin/bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0")" in
    ip6tables-restore) cat >/dev/null; exit 1 ;;
    *restore) cat >/dev/null ;;
esac
exit 0
"""


class FirewallResolutionTests(unittest.TestCase):
    def layout(self, directory, vessel="", chat="BOAT_CHAT_PORT=9123\n", data_override=None):
        root = Path(directory) / "root"
        (root / "config").mkdir(parents=True)
        (root / "config" / "vesselstack.env").write_text(vessel)
        (root / "config" / "boat-chat.env").write_text(chat)
        if data_override is not None:
            data = Path(directory) / "data"
            (data / "boat-chat").mkdir(parents=True)
            (data / "boat-chat" / "boat-chat.env").write_text(data_override)
            (root / "config" / "vesselstack.env").write_text(vessel + f"VESSELSTACK_DATA={data}\n")
        return root / "config" / "vesselstack.env"

    def test_boat_chat_port_comes_from_boat_chat_env_not_the_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            env = self.layout(directory)
            # Only what the systemd unit provides: no BOAT_CHAT_PORT in the environment.
            result = render(VESSELSTACK_ENV=str(env))
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(x for x in result.stdout.splitlines() if "-A VESSELSTACK-INPUT" in x and "multiport" in x)
        ports = line.split("--dports ")[1].split(" ")[0].split(",")
        self.assertIn("9123", ports)
        self.assertNotIn("8765", ports)

    def test_settings_page_override_in_the_data_directory_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            env = self.layout(directory, data_override="BOAT_CHAT_PORT=9555\n")
            out = render(VESSELSTACK_ENV=str(env)).stdout
        self.assertIn(",9555,8780 -m conntrack", out)
        self.assertNotIn("9123", out)

    def test_unreadable_lookup_falls_back_to_8765_with_a_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            env = self.layout(directory, chat="BOAT_CHAT_PORT=not-a-port\n")
            result = render(VESSELSTACK_ENV=str(env))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(",8765,8780 -m conntrack", result.stdout)
        self.assertIn("WARNING", result.stderr)

    def test_local_signalk_and_home_assistant_ports_are_added(self):
        out = render(SIGNALK_URL="http://127.0.0.1:3100/signalk", HOME_ASSISTANT_URL="http://localhost:8124").stdout
        self.assertIn("10110,3000,8123,3100,8124,8765,8780 -m conntrack", out)
        out = render(SIGNALK_URL="http://[::1]:3100", HOME_ASSISTANT_URL="http://user:@:8124/x").stdout
        self.assertIn("10110,3000,8123,3100,8124,8765,8780 -m conntrack", out)
        # Default ports are not duplicated.
        self.assertIn("10110,3000,8123,8765,8780 -m conntrack", render(SIGNALK_URL="http://localhost:3000").stdout)

    def test_remote_or_malformed_urls_add_nothing_and_do_not_fail(self):
        for url in ("http://signalk.example.com:3100", "http://127.evil.com:3100", "http://198.51.100.5:3100",
                    "not a url", "http://127.0.0.1:99999", "http://127.0.0.1:0", "http://127.0.0.1:abc", "http://[::1", "http://127.0.0.1", ""):
            result = render(SIGNALK_URL=url, HOME_ASSISTANT_URL=url)
            self.assertEqual(result.returncode, 0, (url, result.stderr))
            self.assertIn("10110,3000,8123,8765,8780 -m conntrack", result.stdout, url)


class FirewallApplyOrderTests(unittest.TestCase):
    def test_apply_continues_after_ipv6_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            stubs = Path(directory) / "bin"
            stubs.mkdir()
            log = Path(directory) / "log"
            for name in ("iptables", "ip6tables", "iptables-restore", "ip6tables-restore"):
                (stubs / name).write_text(STUB)
                (stubs / name).chmod(0o755)
            # The script demands root and a real id; shadow id so the root check passes.
            (stubs / "id").write_text("#!/bin/bash\necho 0\n")
            (stubs / "id").chmod(0o755)
            env_file = Path(directory) / "vesselstack.env"
            env_file.write_text("VESSELSTACK_FIREWALL_ENABLE=true\n")
            env = {"PATH": f"{stubs}:{os.environ['PATH']}", "STUB_LOG": str(log), "VESSELSTACK_ENV": str(env_file),
                   "VESSELSTACK_FIREWALL_DOCKER_WAIT": "0"}
            for key, name in (("IPTABLES", "iptables"), ("IP6TABLES", "ip6tables"),
                              ("IPTABLES_RESTORE", "iptables-restore"), ("IP6TABLES_RESTORE", "ip6tables-restore")):
                env[f"VESSELSTACK_{key}"] = str(stubs / name)
            result = subprocess.run([str(SCRIPT), "apply"], env=env, capture_output=True, text=True)
            self.assertTrue(log.exists(), result.stderr)
            calls = log.read_text().splitlines()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("IPv6-INPUT", result.stderr)
        self.assertNotIn("IPv4-INPUT", result.stderr)
        self.assertNotIn("DOCKER-USER FAILED", result.stderr)
        self.assertIn("iptables-restore --noflush", calls)
        self.assertIn("iptables -C DOCKER-USER -j VESSELSTACK-DOCKER", calls)
        # Order: IPv4 INPUT restore, then Docker, then IPv6.
        restores = [c for c in calls if c.endswith("restore --noflush")]
        self.assertEqual(restores, ["iptables-restore --noflush", "iptables-restore --noflush", "ip6tables-restore --noflush"])


OK_STUB = """#!/bin/bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0") $*" in
    *restore*) cat >/dev/null ;;
    "iptables -C FORWARD -j DOCKER-USER") [ "$FORWARD_HOOK" = 1 ] || exit 1 ;;
    "systemctl is-active --quiet docker.service") [ "$DOCKER_ACTIVE" = 1 ] || exit 3 ;;
    "iptables -n -L DOCKER-USER") [ "$DOCKER_ACTIVE" = 1 ] || exit 1 ;;
    *" -C "*) exit 1 ;;  # no rule exists yet
esac
exit 0
"""


class FirewallDockerHookTests(unittest.TestCase):
    def apply(self, docker_active, forward_hook, interface="vsfw-absent0", enable="true", inherited=None):
        with tempfile.TemporaryDirectory() as directory:
            stubs = Path(directory) / "bin"
            stubs.mkdir()
            log = Path(directory) / "log"
            for name in ("iptables", "ip6tables", "iptables-restore", "ip6tables-restore", "systemctl"):
                (stubs / name).write_text(OK_STUB)
                (stubs / name).chmod(0o755)
            (stubs / "id").write_text("#!/bin/bash\necho 0\n")
            (stubs / "id").chmod(0o755)
            env_file = Path(directory) / "vesselstack.env"
            enable_line = f"VESSELSTACK_FIREWALL_ENABLE={enable}\n" if enable is not None else ""
            env_file.write_text(f"VESSELSTACK_UNTRUSTED_INTERFACE={interface}\n{enable_line}")
            env = {"PATH": f"{stubs}:{os.environ['PATH']}", "STUB_LOG": str(log), "VESSELSTACK_ENV": str(env_file),
                   "VESSELSTACK_FIREWALL_DOCKER_WAIT": "0", "DOCKER_ACTIVE": docker_active, "FORWARD_HOOK": forward_hook}
            if inherited is not None:
                env["VESSELSTACK_FIREWALL_ENABLE"] = inherited
            for key, name in (("IPTABLES", "iptables"), ("IP6TABLES", "ip6tables"),
                              ("IPTABLES_RESTORE", "iptables-restore"), ("IP6TABLES_RESTORE", "ip6tables-restore")):
                env[f"VESSELSTACK_{key}"] = str(stubs / name)
            result = subprocess.run([str(SCRIPT), "apply"], env=env, capture_output=True, text=True)
            calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def test_apply_is_a_no_op_while_the_firewall_is_disabled(self):
        for enable, inherited in (("false", None), (None, None), ("false", "true"), (None, "true")):
            result, calls = self.apply(docker_active="1", forward_hook="1", enable=enable, inherited=inherited)
            self.assertEqual(result.returncode, 0, (enable, inherited, result.stderr))
            self.assertIn("firewall disabled in config; not applying", result.stdout)
            self.assertEqual(calls, [], (enable, inherited))

    def test_unhooked_docker_user_fails_while_docker_runs(self):
        result, calls = self.apply(docker_active="1", forward_hook="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("published container ports are NOT filtered", result.stderr)
        self.assertIn("FAILED: DOCKER-USER", result.stderr)
        self.assertIn("iptables -C FORWARD -j DOCKER-USER", calls)
        # the other steps were still applied
        self.assertIn("ip6tables-restore --noflush", calls)

    def test_hooked_docker_user_passes(self):
        result, _ = self.apply(docker_active="1", forward_hook="1")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_is_not_checked_before_docker_runs(self):
        result, calls = self.apply(docker_active="0", forward_hook="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("iptables -C FORWARD -j DOCKER-USER", calls)
        # Early boot: DOCKER-USER is created by the script itself.
        self.assertIn("iptables -N DOCKER-USER", calls)

    def test_missing_interface_still_installs_the_rules(self):
        result, calls = self.apply(docker_active="0", forward_hook="0", interface="vsfw-absent0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("untrusted interface vsfw-absent0 not present yet", result.stderr)
        self.assertEqual([c for c in calls if c.endswith("restore --noflush")],
                         ["iptables-restore --noflush", "iptables-restore --noflush", "ip6tables-restore --noflush"])
        self.assertIn("iptables -I INPUT 1 -j VESSELSTACK-INPUT", calls)


ROOT = SCRIPT.parents[1]


class FirewallUnitTests(unittest.TestCase):
    def test_main_unit_reloads_and_never_removes_on_stop(self):
        text = (ROOT / "systemd" / "vesselstack-firewall.service.in").read_text()
        self.assertFalse(any(x.startswith("ExecStop") for x in text.splitlines()))
        self.assertIn("ExecReload=/usr/local/sbin/vesselstack-firewall apply", text)
        self.assertIn("After=network-online.target docker.service", text)

    def test_early_unit_runs_before_the_network_and_docker(self):
        lines = (ROOT / "systemd" / "vesselstack-firewall-early.service.in").read_text().splitlines()
        for line in ("DefaultDependencies=no", "After=local-fs.target", "Wants=network-pre.target",
                     "Before=network-pre.target docker.service", "RequiresMountsFor=@VESSELSTACK_ROOT@",
                     "Type=oneshot", "RemainAfterExit=yes", "ExecStart=/usr/local/sbin/vesselstack-firewall apply",
                     "Environment=VESSELSTACK_FIREWALL_DOCKER_WAIT=0",
                     "Environment=VESSELSTACK_ENV=@VESSELSTACK_ROOT@/config/vesselstack.env", "WantedBy=multi-user.target"):
            self.assertIn(line, lines)
        self.assertFalse(any(x.startswith("ExecStop") for x in lines))

    def test_installer_renders_enables_and_removes(self):
        text = (ROOT / "install.sh").read_text()
        self.assertIn('"$SCRIPT_DIR/systemd/vesselstack-firewall-early.service.in"', text)
        self.assertIn('chmod 0644 "$SYSTEMD_DIR/vesselstack-firewall-early.service"', text)
        start = text.rindex('if [ "$VESSELSTACK_FIREWALL_ENABLE" = true ]; then', 0, text.index("systemctl enable vesselstack-firewall.service"))
        enabled = text[start:].split("\n    fi\n", 1)[0]
        self.assertIn("systemctl enable vesselstack-firewall-early.service", enabled)
        self.assertIn("systemctl restart vesselstack-firewall.service", enabled)
        # The off switch runs on every install, outside (before) the --start block.
        off = text.index('\nif [ "$VESSELSTACK_FIREWALL_ENABLE" != true ]; then\n')
        start_block = text.index('\nif [ "$START" -eq 1 ]; then\n    "$SCRIPT_DIR/scripts/configure-hardware.sh"')
        self.assertLess(off, start_block)
        disabled = text[off:].split("\nfi\n", 1)[0]
        self.assertNotIn("enable vesselstack-firewall-early", disabled)
        self.assertIn("systemctl disable --now vesselstack-firewall-early.service", disabled)
        self.assertIn('"$SBIN_DIR/vesselstack-firewall" remove', disabled)
        self.assertLess(disabled.index("disable --now vesselstack-firewall.service"), disabled.index("vesselstack-firewall\" remove"))


if __name__ == "__main__":
    unittest.main()
