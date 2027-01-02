import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESUME = (ROOT / "systemd" / "vesselstack-resume.service.in").read_text()
BACKUP = (ROOT / "systemd" / "vesselstack-backup.service.in").read_text()
CTL = (ROOT / "scripts" / "vesselstackctl").read_text()
INSTALL = (ROOT / "install.sh").read_text()
BASH = shutil.which("bash")

HOMEPAGE = "vesselstack-homepage-refresh.service"
RESUME_UNIT = "vesselstack-resume.service"
# Sites that name the homepage-refresh unit but are not unit lists and need no resume entry.
NOT_AFTER_BOOT_RECOVERY = {
    # Before=network-pre.target docker.service, and the boot recovery is After=docker.service: a cycle. It runs
    # (and finishes) before docker.service, so before the boot recovery starts, and never overlaps a swap.
    "vesselstack-firewall-early.service.in",
    # Before=docker.service (same cycle); it only runs ip/modprobe and the link helper in /usr/local/libexec/vesselstack,
    # and reads nothing under /opt/vesselstack.
    "vesselstack-socketcan.service.in",
    # The filtered BlueZ proxy must be ready before Docker creates containers that mount its socket.
    "vesselstack-bluetooth.service.in",
    # Reads only persisted nftables rules before Docker starts; it must not race a boot restore swap.
    "vesselstack-secure-signalk.service.in",
}
EXCEPTIONS = ("# Run at boot (vesselstack-homepage-refresh.service)", "# (homepage-refresh also has", "# (one unit, not a unit list)")


def directives(text, section):
    block = re.search(r"^\[%s\]\n(.*?)(?=^\[|\Z)" % section, text, re.S | re.M).group(1)
    return [line for line in block.splitlines() if line and not line.startswith("#")]


class ResumeUnitTests(unittest.TestCase):
    def test_every_vesselstack_unit_starts_after_the_boot_recovery(self):
        # A unit that reads the application or data tree or its env files would fail mid-swap (203/EXEC, "Failed to
        # load environment files") or be refused by vesselstackctl ("A restore did not finish") if it ran while
        # boot-vesselstack-restore.service is rolling back a restore. Timers need nothing: their service waits.
        checked = []
        for path in sorted((ROOT / "systemd").glob("vesselstack-*.service*")):
            after = " ".join(re.findall(r"^After=(.*)$", path.read_text(), re.M)).split()
            if path.name in NOT_AFTER_BOOT_RECOVERY:
                self.assertNotIn("boot-vesselstack-restore.service", after, path.name)
                continue
            self.assertIn("boot-vesselstack-restore.service", after, path.name)
            checked.append(path.name)
        for name in ("vesselstack-homepage-refresh.service.in", "vesselstack-backup.service.in",
                     "vesselstack-resume.service.in", "vesselstack-signalk-token.service.in",
                     "vesselstack-telemetry-sample.service.in", "vesselstack-chat.service.in"):
            self.assertIn(name, checked)
        self.assertTrue(set(NOT_AFTER_BOOT_RECOVERY) <= {p.name for p in (ROOT / "systemd").iterdir()})

    def test_the_boot_ordering_has_no_cycle(self):
        # Edges "a starts before b" from After=/Before= of every unit in systemd/, plus the packaged ordering the
        # VesselStack units depend on (docker.service is After=network-online.target, which follows network-pre).
        edges = {("network-pre.target", "network-online.target"), ("network-online.target", "docker.service"),
                 ("local-fs.target", "docker.service")}
        for path in (ROOT / "systemd").iterdir():
            name = path.name[:-3] if path.name.endswith(".in") else path.name
            text = path.read_text()
            for dep in " ".join(re.findall(r"^After=(.*)$", text, re.M)).split():
                edges.add((dep, name))
            for dep in " ".join(re.findall(r"^Before=(.*)$", text, re.M)).split():
                edges.add((name, dep))
        graph = {}
        for a, b in edges:
            graph.setdefault(a, set()).add(b)
        state = {}

        def visit(node, trail):
            if state.get(node) == "done":
                return
            self.assertNotEqual(state.get(node), "open", "ordering cycle: " + " -> ".join(trail + [node]))
            state[node] = "open"
            for nxt in sorted(graph.get(node, ())):
                visit(nxt, trail + [node])
            state[node] = "done"

        for node in sorted(graph):
            visit(node, [])

    def test_bluetooth_proxy_starts_before_docker(self):
        proxy = (ROOT / "systemd" / "vesselstack-bluetooth.service.in").read_text()
        self.assertIn("Before=docker.service", proxy)

    def test_homepage_refresh_waits_for_the_lifecycle_lock_within_its_start_timeout(self):
        text = (ROOT / "systemd" / "vesselstack-homepage-refresh.service.in").read_text()
        wait = int(re.search(r"^Environment=VESSELSTACK_LIFECYCLE_LOCK_WAIT=(\d+)$", text, re.M).group(1))
        timeout = int(re.search(r"^TimeoutStartSec=(\d+)$", text, re.M).group(1))
        self.assertLess(wait, timeout)
        self.assertIn('elif [[ ${VESSELSTACK_LIFECYCLE_LOCK_WAIT:-} =~ ^[1-9][0-9]{0,4}$ ]]; then wait_args=(--wait "$VESSELSTACK_LIFECYCLE_LOCK_WAIT"); fi', CTL)

    def test_resume_unit_text(self):
        unit, service, install = directives(RESUME, "Unit"), directives(RESUME, "Service"), directives(RESUME, "Install")
        self.assertIn("ConditionPathExists=/var/lib/vesselstack/resume-pending", unit)
        self.assertIn("After=local-fs.target docker.service boot-vesselstack-restore.service", unit)
        self.assertIn("Wants=docker.service", unit)
        self.assertNotIn("network-online", RESUME)
        self.assertIn("Type=oneshot", service)
        self.assertIn("ExecStart=/usr/local/sbin/vesselstackctl resume --boot", service)
        self.assertIn("TimeoutStartSec=30min", service)
        self.assertFalse([d for d in service if d.startswith(("Restart=", "Protect", "NoNewPrivileges", "PrivateTmp"))])
        self.assertEqual(install, ["WantedBy=multi-user.target"])

    def test_backup_unit_resumes_after_recording_result(self):
        stops = [d for d in directives(BACKUP, "Service") if d.startswith("ExecStopPost=")]
        self.assertEqual(stops, ["ExecStopPost=/usr/local/libexec/vesselstack/record-backup-result",
                                 "ExecStopPost=-/usr/local/sbin/vesselstackctl resume"])

    def test_every_unit_list_with_homepage_refresh_names_resume(self):
        lines = CTL.splitlines()
        sites = [i for i, line in enumerate(lines) if HOMEPAGE in line and not any(e in line for e in EXCEPTIONS)]
        self.assertGreaterEqual(len(sites), 5)
        for i in sites:
            if RESUME_UNIT in lines[i]:
                continue
            nearby = "\n".join(lines[i:i + 2])
            self.assertIn(RESUME_UNIT, nearby, "line %d names %s without %s" % (i + 1, HOMEPAGE, RESUME_UNIT))
        self.assertIn('rm -f -- "$RESUME_FILE"', CTL)


def function_text(source, name):
    start = source.index("%s() {" % name)
    return source[start:source.index("\n}\n", start) + 3]


class InstallResumeUnitTests(unittest.TestCase):
    def test_install_renders_and_chmods_the_unit(self):
        render = ('sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \\\n'
                  '    "$SCRIPT_DIR/systemd/vesselstack-resume.service.in" \\\n'
                  '    > "$SYSTEMD_DIR/vesselstack-resume.service"\n'
                  'chmod 0644 "$SYSTEMD_DIR/vesselstack-resume.service"\n')
        self.assertIn(render, INSTALL)
        self.assertIn("@VESSELSTACK_ROOT@", RESUME)

    def test_enable_is_unconditional_after_daemon_reload_and_never_starts(self):
        lines = INSTALL.splitlines()
        enables = [i for i, l in enumerate(lines) if l.strip() == "systemctl enable vesselstack-resume.service"]
        self.assertEqual(len(enables), 1)
        i = enables[0]
        self.assertEqual(lines[i], "systemctl enable vesselstack-resume.service")  # column 0: not nested
        # The boot-restore enable is skipped while a restore runs; the resume enable never is.
        self.assertEqual(lines[i - 3], '[ -n "${VESSELSTACK_RESTORE_ID:-}" ] || systemctl enable boot-vesselstack-restore.service')
        self.assertEqual(lines[i - 4], "systemctl daemon-reload")
        self.assertTrue(lines[i - 2].startswith("#") and lines[i - 1].startswith("#"))
        self.assertNotIn("--now", "\n".join(l for l in lines if "vesselstack-resume.service" in l and "enable" in l))
        self.assertFalse(re.search(r"systemctl (start|restart) [^\n]*vesselstack-resume", INSTALL))
        homepage = lines.index("    systemctl enable vesselstack-homepage-refresh.service")
        self.assertGreater(homepage - i, 50)  # a different block from the START/firewall conditional

    def test_package_and_distribution_lists_include_the_template(self):
        self.assertIn("systemd/vesselstack-resume.service.in", (ROOT / "build-package.sh").read_text())
        self.assertIn("vesselstack-resume.service.in", (ROOT / "tests" / "test-distribution.sh").read_text())


class DoctorEnvGrammarTests(unittest.TestCase):
    def test_doctor_runs_the_check_after_the_resume_check(self):
        doctor = function_text(CTL, "doctor_stack")
        self.assertIn("check_env_grammar || failed=1", doctor)
        self.assertLess(doctor.index("check_resume_state"), doctor.index("check_env_grammar"))
        self.assertIn('python3 -I "$parser" check "$ENV_FILE"', function_text(CTL, "check_env_grammar"))

    @unittest.skipUnless(BASH, "bash not available")
    def test_check_reports_ok_failure_and_missing_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "root")
            os.makedirs(os.path.join(root, "common"))
            shutil.copy(ROOT / "common" / "env_file.py", os.path.join(root, "common", "env_file.py"))
            good, bad = os.path.join(tmp, "good.env"), os.path.join(tmp, "bad.env")
            with open(good, "w") as f:
                f.write('A="x y"\nB=1\n')
            with open(bad, "w") as f:
                f.write("A=1\nB=$(secretvalue)\n")
            env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}

            def run(env_file, rt=root):
                script = "ROOT=%s\nENV_FILE=%s\n%s\ncheck_env_grammar\n" % (rt, env_file, function_text(CTL, "check_env_grammar"))
                return subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env)

            ok = run(good)
            self.assertEqual((ok.returncode, ok.stdout[:2]), (0, "OK"))
            fail = run(bad)
            self.assertEqual(fail.returncode, 1)
            self.assertIn("FAIL", fail.stderr)
            self.assertIn("line 2", fail.stderr)
            self.assertIn("E_EXPANSION", fail.stderr)
            self.assertIn("fix the line, then run doctor again", fail.stderr)
            self.assertNotIn("secretvalue", fail.stderr)
            old = run(good, os.path.join(tmp, "old"))
            self.assertEqual(old.returncode, 0)
            self.assertIn("WARN", old.stderr)


if __name__ == "__main__":
    unittest.main()
