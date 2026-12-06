"""install.sh loads the settings file with common/env_file.py, never with `source`."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "install.sh").read_text()
START = SOURCE.index("load_env_file() {")
FUNCTION = SOURCE[START:SOURCE.index("\n}\n", START) + 3]
BASH = shutil.which("bash")
ENV = {k: v for k, v in os.environ.items() if k not in ("TMPDIR",)}


def run_bash(script, *args, cwd=None):
    return subprocess.run([BASH, "-c", script, "_", *args], capture_output=True, cwd=cwd, env=ENV)


@unittest.skipUnless(BASH, "bash not available")
class LoadEnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, text):
        path = self.dir / "vesselstack.env"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def load(self, text, tail="", wrapper=None):
        path = self.write(text)
        script = "set -u\nSCRIPT_DIR=%s\n%s\n" % (ROOT, FUNCTION)
        if wrapper:
            script += wrapper
        script += 'load_env_file "$1" || { echo LOAD_FAILED; exit 7; }\n' + tail
        return run_bash(script, path)

    def test_values_load_literally(self):
        text = ("A=plain\nB='two words'\nC='it'\"'\"'s'\nD=\"Captain's Pride\"\nE=\nF='a#b'\nG='pa$$word `x` \\n'\n"
                "H=x # trailing comment\n")
        tail = 'for k in A B C D E F G H; do printf "%s=[%s]\\n" "$k" "${!k}"; done\n'
        # C is not valid in this grammar (adjacent segments are), so check it separately.
        proc = self.load(text, tail)
        out = proc.stdout.decode()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("B=[two words]", out)
        self.assertIn("D=[Captain's Pride]", out)
        self.assertIn("E=[]", out)
        self.assertIn("F=[a#b]", out)
        self.assertIn("G=[pa$$word `x` \\n]", out)
        self.assertIn("H=[x]", out)
        self.assertIn("C=[it's]", out)

    def test_export_flag(self):
        tail = 'bash -c \'printf "%s|%s\\n" "${A-unset}" "${B-unset}"\'\n'
        proc = self.load("export A=1\nB=2\n", tail)
        self.assertEqual(proc.stdout.decode().strip(), "1|unset", proc.stderr)

    def test_grammar_error_loads_nothing(self):
        proc = self.load("A=1\nB=$HOME\nC=3\n", 'echo "A=${A-unset}"\n')
        self.assertEqual(proc.returncode, 7)
        self.assertIn(b"LOAD_FAILED", proc.stdout)
        self.assertNotIn(b"A=1", proc.stdout)

    def test_truncated_dump_is_refused(self):
        wrapper = ('python3() { command python3 "$@" | head -c "${CUT:-30}"; }\n')
        for cut in ("5", "30"):
            with self.subTest(cut=cut):
                path = self.write("AAAA=1111\nBBBB=2222\n")
                script = "SCRIPT_DIR=%s\nCUT=%s\n%s\n%s\nload_env_file \"$1\" || exit 7\necho \"A=${AAAA-unset}\"\n" % (ROOT, cut, wrapper, FUNCTION)
                proc = run_bash(script, path)
                self.assertEqual(proc.returncode, 7, proc.stdout)
                self.assertNotIn(b"A=1111", proc.stdout)

    def test_missing_count_is_refused(self):
        path = self.write("AAAA=1\n")
        wrapper = 'python3() { printf "AAAA\\0001\\000-\\000__VESSELSTACK_ENV_END__\\0005\\000-\\000"; }\n'
        script = "SCRIPT_DIR=%s\n%s\n%s\nload_env_file \"$1\" || exit 7\necho \"A=${AAAA-unset}\"\n" % (ROOT, wrapper, FUNCTION)
        proc = run_bash(script, path)
        self.assertEqual(proc.returncode, 7, proc.stdout)
        self.assertNotIn(b"A=1", proc.stdout)

    def test_emitter_failure_is_refused(self):
        path = self.write("A=1\n")
        script = "SCRIPT_DIR=%s\npython3() { return 3; }\n%s\nload_env_file \"$1\" || exit 7\n" % (ROOT, FUNCTION)
        self.assertEqual(run_bash(script, path).returncode, 7)

    def test_bad_key_from_emitter_is_refused(self):
        path = self.write("A=1\n")
        wrapper = 'python3() { printf "A;x\\0001\\000-\\000__VESSELSTACK_ENV_END__\\0001\\000-\\000"; }\n'
        script = "SCRIPT_DIR=%s\n%s\n%s\nload_env_file \"$1\" || exit 7\n" % (ROOT, wrapper, FUNCTION)
        self.assertEqual(run_bash(script, path).returncode, 7)

    def test_equivalent_to_source_for_example_file(self):
        example = ROOT / "vesselstack.example.env"
        keys = " ".join(
            line.split("=", 1)[0].replace("export ", "").strip()
            for line in example.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        )
        dump = 'for k in %s; do declare -p "$k" 2>&1; done\n' % keys
        old = run_bash('set -u\nsource "$1"\n' + dump, str(example))
        new = run_bash("set -u\nSCRIPT_DIR=%s\n%s\nload_env_file \"$1\"\n%s" % (ROOT, FUNCTION, dump), str(example))
        self.assertEqual(new.returncode, 0, new.stderr)
        self.assertEqual(old.stdout, new.stdout)
        self.assertTrue(old.stdout)


@unittest.skipUnless(BASH, "bash not available")
class Preflight(unittest.TestCase):
    def run_installer(self, extra_line):
        with tempfile.TemporaryDirectory() as tmp:
            canary = Path(tmp) / "CANARY"
            config = Path(tmp) / "vesselstack.env"
            config.write_text((ROOT / "vesselstack.example.env").read_text() + "\n" + extra_line.replace("CANARY", str(canary)) + "\n")
            proc = subprocess.run([BASH, str(ROOT / "install.sh"), "--config", str(config), "--dry-run"],
                                  capture_output=True, cwd=tmp, env=ENV, timeout=120)
            return proc, canary.exists()

    def test_command_injection_is_refused_before_execution(self):
        for line in ("FOO=`touch CANARY`", "FOO=1; touch CANARY", "FOO=$(touch CANARY)"):
            with self.subTest(line=line):
                proc, created = self.run_installer(line)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(created, "the canary command ran")
                self.assertIn(b"line ", proc.stderr)
                self.assertNotIn(b"touch", proc.stderr)

    def test_secret_key_gets_generate_hint(self):
        proc, _ = self.run_installer('MQTT_PASSWORD="pa$$word"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b'set this line to "GENERATE"', proc.stderr)
        self.assertNotIn(b"pa$$word", proc.stderr)

    def test_non_secret_key_has_no_generate_hint(self):
        proc, _ = self.run_installer('BOAT_NAME="a$b"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"E_EXPANSION", proc.stderr)
        self.assertNotIn(b"GENERATE", proc.stderr)



def _extract(name, end="\n}\n"):
    start = SOURCE.index(name + "() {")
    return SOURCE[start:SOURCE.index(end, start) + len(end)]


@unittest.skipUnless(BASH, "bash not available")
class InstalledSecrets(unittest.TestCase):
    """installed_value, token fallback, data-loss guard and remediation read env files with the safe parser."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "root" / "config").mkdir(parents=True)
        (self.dir / "data").mkdir()

    def region(self):
        a = SOURCE.index('installed_env="$VESSELSTACK_ROOT/config/vesselstack.env"')
        b = SOURCE.index("preserve_secret INFLUXDB_PASSWORD\n")
        guard = _extract("secret_data_guard")
        return SOURCE[a:b], guard

    def run_region(self, env_text, extra="", tail='echo "pw=[$INFLUXDB_PASSWORD] tok=[$BOAT_CHAT_ACCESS_TOKEN]"\n', settings=""):
        root = self.dir / "root"
        if env_text is not None:
            (root / "config" / "vesselstack.env").write_text(env_text, encoding="utf-8")
        region, guard = self.region()
        script = (
            "set -u\nSCRIPT_DIR=%s\nVESSELSTACK_ROOT=%s\nVESSELSTACK_DATA=%s\nCONFIG_FILE=/etc/x.env\n"
            "INFLUXDB_PASSWORD=GENERATE\nINFLUXDB_TOKEN=GENERATE\nGRAFANA_ADMIN_PASSWORD=GENERATE\n"
            "BOAT_CHAT_ACCESS_TOKEN=GENERATE\n%s\n%s\n%s\n%s\n"
            % (ROOT, root, self.dir / "data", _extract("env_value_problem"), region, guard, extra)
        )
        script += "preserve_secret INFLUXDB_PASSWORD\npreserve_secret INFLUXDB_TOKEN\npreserve_secret GRAFANA_ADMIN_PASSWORD\n"
        script += 'preserve_secret BOAT_CHAT_ACCESS_TOKEN "%s/boat-chat.env"\n' % (root / "config")
        script += 'secret_data_guard "$VESSELSTACK_DATA/influxdb" InfluxDB INFLUXDB_PASSWORD INFLUXDB_TOKEN\n'
        script += 'secret_data_guard "$VESSELSTACK_DATA/grafana" Grafana GRAFANA_ADMIN_PASSWORD\n' + tail
        return run_bash(script)

    def test_token_with_awkward_characters_is_kept(self):
        for token in ("a b!c~d", "correct/horse+battery:staple"):
            (self.dir / "root" / "config" / "boat-chat.env").write_text("BOAT_CHAT_ACCESS_TOKEN='%s'\n" % token)
            proc = self.run_region("INFLUXDB_PASSWORD=x\nINFLUXDB_TOKEN=y\nGRAFANA_ADMIN_PASSWORD=z\n")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("tok=[%s]" % token, proc.stdout.decode())

    def test_bad_tokens_are_replaced(self):
        for text in ("BOAT_CHAT_ACCESS_TOKEN=GENERATE\n", "BOAT_CHAT_ACCESS_TOKEN='%s'\n" % ("a" * 513), "BOAT_CHAT_ACCESS_TOKEN=\n"):
            (self.dir / "root" / "config" / "boat-chat.env").write_text(text)
            proc = self.run_region("INFLUXDB_PASSWORD=x\nINFLUXDB_TOKEN=y\nGRAFANA_ADMIN_PASSWORD=z\n")
            self.assertIn("tok=[GENERATE]", proc.stdout.decode())

    def test_installed_values_are_read_without_executing(self):
        canary = self.dir / "canary"
        proc = self.run_region("INFLUXDB_PASSWORD='pw 1'\nINFLUXDB_TOKEN=y\nGRAFANA_ADMIN_PASSWORD=z\nX='$(touch %s)'\n" % canary)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("pw=[pw 1]", proc.stdout.decode())
        self.assertFalse(canary.exists())

    def test_unparseable_installed_env_stops(self):
        proc = self.run_region("INFLUXDB_PASSWORD=secretvalue\nthis is not valid\n")
        self.assertNotEqual(proc.returncode, 0)
        err = proc.stderr.decode()
        self.assertIn("Nothing was changed", err)
        self.assertIn("vesselstack.env", err)
        self.assertNotIn("secretvalue", err)
        self.assertEqual(proc.stdout, b"")

    def test_missing_installed_env_gives_no_values(self):
        proc = self.run_region(None)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("pw=[GENERATE]", proc.stdout.decode())

    def test_data_found_without_settings_stops(self):
        (self.dir / "data" / "influxdb").mkdir()
        (self.dir / "data" / "influxdb" / "engine").write_text("x")
        proc = self.run_region("")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("lock you out", proc.stderr.decode())
        self.assertIn("Nothing was changed", proc.stderr.decode())

    def test_empty_data_folder_proceeds(self):
        (self.dir / "data" / "influxdb").mkdir()
        (self.dir / "data" / "grafana").mkdir()
        proc = self.run_region("")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_data_with_installed_secrets_proceeds(self):
        (self.dir / "data" / "influxdb").mkdir()
        (self.dir / "data" / "influxdb" / "engine").write_text("x")
        proc = self.run_region("INFLUXDB_PASSWORD=a\nINFLUXDB_TOKEN=b\nGRAFANA_ADMIN_PASSWORD=c\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_remediation_fixes_value_without_executing_canary(self):
        canary = self.dir / "canary"
        cfg = self.dir / "vesselstack.env"
        cfg.write_text("BOAT_UNITS=bad\nOTHER='$(touch %s)'\nVESSELSTACK_ROOT=/opt/x\n" % canary)
        funcs = "\n".join(_extract(n) for n in ("load_env_file", "env_value_problem", "env_line", "config_env_snapshot", "config_fix_key"))
        script = (
            "set -u\nSCRIPT_DIR=%s\nORIGINAL_ARGS=()\nVS_PROMPT_FD=\n"
            "vesselstack_env_keys() { printf '%%s\\n' BOAT_UNITS OTHER VESSELSTACK_ROOT; }\nextra_env_keys() { :; }\n"
            "exec() { echo EXEC_CALLED; }\n%s\n"
            'config_fix_key "$1" BOAT_UNITS metric; echo "rc=$?"\n' % (ROOT, funcs)
        )
        proc = run_bash(script, str(cfg))
        out = proc.stdout.decode()
        self.assertIn("EXEC_CALLED", out, proc.stderr)
        self.assertIn("BOAT_UNITS=metric", cfg.read_text())
        self.assertFalse(canary.exists())


@unittest.skipUnless(BASH, "bash not available")
class GuardRails(unittest.TestCase):
    FUNCS = "\n".join(_extract(n) for n in ("check_install_path", "check_data_folder", "check_service_account"))

    def call(self, call, pre=""):
        return run_bash(pre + self.FUNCS + "\n" + call).returncode

    def test_paths(self):
        for bad in ("/opt/a&b", "/opt/a|b", "/opt/a%b", "/opt/a b", "/opt/../etc", "/opt/..", "relative", "/opt/x/", "/opt/a;b"):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.call('check_install_path X "$1"'.replace('"$1"', "'" + bad + "'")), 0)
        for good in ("/opt/vesselstack", "/opt/vesselstack-data", "/srv/a.b_c-d"):
            with self.subTest(good=good):
                self.assertEqual(self.call("check_install_path X '" + good + "'"), 0)

    def test_data_folder(self):
        for bad in ("/", "/var/lib", "/srv", "/opt", "/usr", "/etc", "/var", "/mnt", "/media", "/tmp", "/boot", "/dev"):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.call("check_data_folder '" + bad + "'"), 0)
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty"
            empty.mkdir()
            ours = Path(tmp) / "ours"
            (ours / "influxdb").mkdir(parents=True)
            (ours / "other.txt").write_text("x")
            other = Path(tmp) / "other"
            other.mkdir()
            (other / "photos").mkdir()
            self.assertEqual(self.call(f"check_data_folder '{tmp}/missing'"), 0)
            self.assertEqual(self.call(f"check_data_folder '{empty}'"), 0)
            self.assertEqual(self.call(f"check_data_folder '{ours}'"), 0)
            self.assertNotEqual(self.call(f"check_data_folder '{other}'"), 0)

    def test_service_account(self):
        pre = 'id() { case "$1" in -u) [ "$2" = rootish ] && echo 0 || echo 1000 ;; -nG) echo "boat docker" ;; *) echo 1 ;; esac; }\n'
        self.assertNotEqual(self.call("check_service_account rootish", pre), 0)
        proc = run_bash(pre + self.FUNCS + "\ncheck_service_account boat")
        self.assertEqual(proc.returncode, 0)
        self.assertIn(b"WARNING", proc.stderr)

    def test_missing_defaults(self):
        for key, value in (("INFLUXDB_URL", "http://127.0.0.1:8086"), ("HOME_ASSISTANT_URL", "http://127.0.0.1:8123"),
                           ("VESSELSTACK_UNTRUSTED_INTERFACE", "wlan0")):
            with self.subTest(key=key):
                self.assertIn(': "${%s:=%s}"' % (key, value), SOURCE)
                line = ': "${%s:=%s}"' % (key, value)
                proc = run_bash("set -u\n" + line + '\necho "$' + key + '"')
                self.assertEqual(proc.stdout.decode().strip(), value)


class InstalledLoaderLocations(unittest.TestCase):
    """Text-level: the strict loader and parser are installed where their run-time readers look for them."""

    def test_libexec_and_installer_copies(self):
        self.assertIn('install -m 0644 -o root -g root "$SCRIPT_DIR/scripts/lib/env-load.sh" "$LIBEXEC_DIR/env-load.sh"', SOURCE)
        self.assertIn('install -m 0644 -o root -g root "$SCRIPT_DIR/common/env_file.py" "$LIBEXEC_DIR/env_file.py"', SOURCE)
        self.assertIn('"$SCRIPT_DIR/scripts/lib/env-load.sh" "$VESSELSTACK_ROOT/installer/scripts/lib/env-load.sh"', SOURCE)
        # Installed in the same run as the vesselstack-update launcher that requires them.
        self.assertLess(SOURCE.index('"$SBIN_DIR/vesselstack-update"'), SOURCE.index('"$LIBEXEC_DIR/env-load.sh"'))
        ctl = (Path(__file__).resolve().parents[1] / "scripts" / "vesselstackctl").read_text()
        self.assertIn("ENV_LOADER=$LIBEXEC_DIR/env-load.sh", ctl)
        self.assertIn("ENV_PARSER=$LIBEXEC_DIR/env_file.py", ctl)


class InstallGuardRailCallSite(unittest.TestCase):
    """Text-level only: the guard rails are called at the real call site, in order, before anything changes."""

    def test_guard_rails_are_called_unconditionally_before_first_system_change(self):
        lines = SOURCE.splitlines()
        calls = {}
        for i, line in enumerate(lines):
            for call in ("check_install_path VESSELSTACK_ROOT ", "check_install_path VESSELSTACK_DATA ",
                         "check_data_folder ", "check_service_account "):
                if line.startswith(call) and line.rstrip().endswith("|| exit 1"):
                    calls[call.strip()] = i
        self.assertEqual(len(calls), 4, calls)
        order = [calls[k] for k in ("check_install_path VESSELSTACK_ROOT", "check_install_path VESSELSTACK_DATA",
                                    "check_data_folder", "check_service_account")]
        self.assertEqual(order, sorted(order))
        # Top level (column 0): not inside an if/case/function, so nothing can skip them.
        first = order[0]
        change = re.compile(r"^\s*(install -d|mkdir|useradd|adduser|chown|apt-get|apt |systemctl)\b")
        later = [i for i, line in enumerate(lines) if i > first and change.match(line)
                 and not _inside_function(lines, i)]
        self.assertTrue(later, "no system-changing line found after the validation block")
        self.assertLess(order[-1], later[0], lines[later[0]])
        # No function-definition or open block between the first and last call.
        self.assertTrue(all(not lines[i].startswith((" ", "\t")) for i in order))


def _inside_function(lines, index):
    for j in range(index, -1, -1):
        if lines[j].startswith("}"):
            return False
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\(\) \{", lines[j]):
            return True
    return False


if __name__ == "__main__":
    unittest.main()
