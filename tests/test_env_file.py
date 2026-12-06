import os
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE = os.path.join(ROOT, "common", "env_file.py")
sys.path.insert(0, os.path.join(ROOT, "common"))
import env_file  # noqa: E402

BASH = shutil.which("bash")

# (line, expected value, expected exported)
ACCEPTED = [
    ("K=", "", False),
    ("K=''", "", False),
    ('K=""', "", False),
    ("K=plain", "plain", False),
    ("K=a@b%c+d=e:f,g./h-i_J9", "a@b%c+d=e:f,g./h-i_J9", False),
    ("export K=v", "v", True),
    ("  export   K=v", "v", True),
    ("\tK=v", "v", False),
    ("exportK=v", "v", False),
    ("K='pa$$word'", "pa$$word", False),
    ("K='x`id`y'", "x`id`y", False),
    ('K="My Boat"', "My Boat", False),
    ('K="My Boat" # note', "My Boat", False),
    ('K="My Boat"   # note $(id) `x`', "My Boat", False),
    ("K=My #Boat", "My", False),
    ("K=My\t#Boat", "My", False),
    ('K="say \\"hi\\""', 'say "hi"', False),
    ('K="a\\\\b"', "a\\b", False),
    ("K='a\\nb'", "a\\nb", False),
    ("K='a'\"'\"'b'", "a'b", False),
    ("K=a'b c'd\"e f\"", "ab cde f", False),
    ("K='a;b|c&d<e>(f)*?[]{}~!'", "a;b|c&d<e>(f)*?[]{}~!", False),
    ('K="a;b !x ~y"', "a;b !x ~y", False),
    ("K='caf\u00e9 \u2693'", "caf\u00e9 \u2693", False),
    ("K=v   ", "v", False),
    ("K=_k1", "_k1", False),
]

# (line, expected code)
REJECTED = [
    ('K="pa$$word"', "E_EXPANSION"),
    ('K="x`id`y"', "E_EXPANSION"),
    ("K=$(id)", "E_EXPANSION"),
    ("K=$HOME", "E_EXPANSION"),
    ("K=`id`", "E_EXPANSION"),
    ("FOO=1; touch X", "E_METACHAR"),
    ("K=a&&b", "E_METACHAR"),
    ("K=a|b", "E_METACHAR"),
    ("K=a>b", "E_METACHAR"),
    ("K=(a)", "E_METACHAR"),
    ("K=*", "E_METACHAR"),
    ("K=a?", "E_METACHAR"),
    ("K=[a]", "E_METACHAR"),
    ("K={a,b}", "E_METACHAR"),
    ("K=~", "E_METACHAR"),
    ("K=a!", "E_METACHAR"),
    ("K=My#Boat", "E_HASH"),
    ('K="a"#b', "E_HASH"),
    ("K=#x", "E_HASH"),
    ("K=two words", "E_SECOND_WORD"),
    ("K=a b # c", "E_SECOND_WORD"),
    ("K='a' 'b'", "E_SECOND_WORD"),
    ('K="a\\nb"', "E_BACKSLASH"),
    ('K="a\\$b"', "E_BACKSLASH"),
    ("K=a\\ b", "E_BACKSLASH"),
    ("K=\\$x", "E_BACKSLASH"),
    ("K='abc", "E_UNBALANCED_QUOTE"),
    ('K="abc', "E_UNBALANCED_QUOTE"),
    ('K="abc\\"', "E_UNBALANCED_QUOTE"),
    ("K=a'b", "E_UNBALANCED_QUOTE"),
    ("K=^a", "E_BARE_CHAR"),
    ("K=caf\u00e9", "E_BARE_CHAR"),
    ("K=a\x01b", "E_BARE_CHAR"),
    ("PATH=/x", "E_RESERVED_KEY"),
    ("export LD_PRELOAD=/x", "E_RESERVED_KEY"),
    ("IFS=x", "E_RESERVED_KEY"),
    ("PYTHONPATH=x", "E_RESERVED_KEY"),
    ("1K=v", "E_SYNTAX"),
    ("K V=v", "E_SYNTAX"),
    ("=v", "E_SYNTAX"),
    ("K", "E_SYNTAX"),
    ("export K", "E_SYNTAX"),
    ("export", "E_SYNTAX"),
    ("echo hi", "E_SYNTAX"),
    ("K =v", "E_SYNTAX"),
    ("K-1=v", "E_SYNTAX"),
]

# Rejected lines that bash would execute or expand.
EXECUTED_BY_BASH = [
    "FOO=1; touch CANARY",
    "K=$(touch CANARY)",
    "K=`touch CANARY`",
    'K="x`touch CANARY`y"',
    "K=a&touch CANARY",
    "K=a|touch CANARY",
    "K=a>CANARY",
]


def first_code(text):
    try:
        env_file.parse(text)
    except env_file.EnvFileError as exc:
        return [e[2] for e in exc.errors]
    return None


def run_cli(*args):
    return subprocess.run([sys.executable, "-I", MODULE] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, text, name="t.env"):
        path = os.path.join(self.tmp.name, name)
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(data)
        return path


class GrammarTable(Base):
    def test_accepted(self):
        for line, value, exported in ACCEPTED:
            with self.subTest(line=line):
                recs = env_file.parse(line + "\n")
                self.assertEqual(len(recs), 1)
                self.assertEqual(recs[0].value, value)
                self.assertEqual(recs[0].exported, exported)
                self.assertEqual(recs[0].key, "exportK" if line.startswith("exportK") else "K")
                self.assertEqual(recs[0].line, 1)

    def test_rejected(self):
        for line, code in REJECTED:
            with self.subTest(line=line):
                self.assertEqual(first_code(line + "\n"), [code])

    def test_errors_never_carry_the_value(self):
        for line, _ in REJECTED:
            if "=" not in line:
                continue
            secret = line.split("=", 1)[1]
            if len(secret) < 3:
                continue
            with self.subTest(line=line):
                try:
                    env_file.parse(line)
                except env_file.EnvFileError as exc:
                    self.assertNotIn(secret, str(exc))

    def test_blank_and_comment_lines(self):
        self.assertEqual(env_file.parse("\n  \n# c $(x)\n   # d\n\t\n"), [])

    def test_no_trailing_newline(self):
        self.assertEqual(env_file.parse("K=v")[0].value, "v")

    def test_crlf_rejected_with_windows_message(self):
        with self.assertRaises(env_file.EnvFileError) as ctx:
            env_file.parse("K=v\r\n")
        self.assertEqual(ctx.exception.errors[0][2], "E_CR")
        self.assertIn("Windows", str(ctx.exception))

    def test_nul_rejected(self):
        self.assertEqual(first_code("K=a\x00b\n"), ["E_NUL"])

    def test_bad_utf8_rejected(self):
        self.assertEqual(first_code(b"K=\xff\n"), ["E_ENCODING"])

    def test_bytes_input(self):
        self.assertEqual(env_file.parse(b"K='caf\xc3\xa9'\n")[0].value, "caf\u00e9")

    def test_duplicate_last_wins(self):
        recs = env_file.parse("A=1\nB=2\nA=3\nexport B=4\n")
        self.assertEqual([(r.key, r.value, r.exported, r.line) for r in recs],
                         [("A", "3", False, 3), ("B", "4", True, 4)])

    def test_collects_every_error_with_line_and_key(self):
        text = "A=ok\nB=$x\nC=two words\n# c\nD='x\nE=fine\n"
        with self.assertRaises(env_file.EnvFileError) as ctx:
            env_file.parse(text)
        self.assertEqual([(e[0], e[1], e[2]) for e in ctx.exception.errors],
                         [(2, "B", "E_EXPANSION"), (3, "C", "E_SECOND_WORD"),
                          (5, "D", "E_UNBALANCED_QUOTE")])
        for e in ctx.exception.errors:
            self.assertTrue(e[3])

    def test_load(self):
        path = self.write("export A=1\n")
        self.assertEqual(env_file.load(path)[0].key, "A")


class CanonicalLine(unittest.TestCase):
    def test_forms(self):
        cases = {
            "": "K=''",
            "abc": "K=abc",
            "a b": "K='a b'",
            "pa$$": "K='pa$$'",
            "a\\b": "K='a\\b'",
            'say "hi"': "K='say \"hi\"'",
            "it's": 'K="it\'s"',
            "a-b/c:d": "K=a-b/c:d",
        }
        for value, line in cases.items():
            with self.subTest(value=value):
                self.assertEqual(env_file.canonical_line("K", value), line)

    def test_refused(self):
        for value in ["a\nb", "a\rb", "it's \"x\"", "it's $x", "it's `x`", "it's \\x"]:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    env_file.canonical_line("K", value)

    def test_install_sh_agrees(self):
        if not BASH:
            self.skipTest("bash not available")
        install = os.path.join(ROOT, "install.sh")
        with open(install) as fh:
            text = fh.read()
        start = text.index("env_value_problem() {")
        end = text.index("# env-line-end")
        script = text[start:end] + '\nenv_line K "$1"\n'
        for value in ["", "abc", "a b", "pa$$", "a\\b", 'say "hi"', "it's", "a-b/c"]:
            with self.subTest(value=value):
                out = subprocess.run([BASH, "-c", script, "_", value],
                                     stdout=subprocess.PIPE).stdout.decode()
                self.assertEqual(out, env_file.canonical_line("K", value) + "\n")


@unittest.skipUnless(BASH, "bash not available")
class BashAndShlexAgreement(Base):
    def bash_value(self, line):
        path = self.write(line + "\n", "src.env")
        proc = subprocess.run([BASH, "-c", 'set -a; . "$1"; printf %s "$K"', "_", path],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.tmp.name)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.decode("utf-8")

    @staticmethod
    def shlex_value(line):
        body = line.lstrip()
        if body.startswith("export"):
            body = body[6:].lstrip()
        tokens = shlex.split(body, comments=True, posix=True)
        assert len(tokens) == 1, tokens
        return tokens[0].split("=", 1)[1]

    def check(self, line, expected):
        self.assertEqual(self.bash_value(line), expected, "bash: %r" % line)
        self.assertEqual(self.shlex_value(line), expected, "shlex: %r" % line)

    def test_accepted_table(self):
        for line, value, _ in ACCEPTED:
            if line.startswith("exportK"):
                continue  # a different key name, not K
            with self.subTest(line=line):
                self.check(line, value)

    def test_generated_values(self):
        rng = random.Random(20240601)
        alphabet = "abcXYZ019 _-./:@%+=,'\"\\$`;&|<>()*?[]{}~!#\u00e9\u2693\t^"
        checked = 0
        for _ in range(400):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
            lines = [("K=" + shlex.quote(value))]
            try:
                lines.append(env_file.canonical_line("K", value))
            except ValueError:
                pass
            for line in lines:
                try:
                    recs = env_file.parse(line + "\n")
                except env_file.EnvFileError:
                    # The grammar may refuse shlex's escaped form; bash or
                    # shlex must then be free to differ. Nothing to compare.
                    continue
                checked += 1
                self.assertEqual(recs[0].value, value, line)
                self.check(line, value)
        self.assertGreater(checked, 300)

    def test_canonical_line_roundtrip(self):
        rng = random.Random(7)
        alphabet = "abc 019_-.'\"\\#;"
        for _ in range(200):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 10)))
            try:
                line = env_file.canonical_line("K", value)
            except ValueError:
                continue
            self.assertEqual(env_file.parse(line)[0].value, value, line)
            self.check(line, value)


class Cli(Base):
    def test_check_ok_and_bad(self):
        self.assertEqual(run_cli("check", self.write("K=v\n")).returncode, 0)
        bad = run_cli("check", self.write("K='abc\n", "bad.env"))
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(bad.stdout, b"")
        self.assertIn(b"line 1: K: E_UNBALANCED_QUOTE", bad.stderr)

    def test_usage_and_io_errors(self):
        self.assertEqual(run_cli().returncode, 2)
        self.assertEqual(run_cli("bogus", "x").returncode, 2)
        self.assertEqual(run_cli("get", "x").returncode, 2)
        self.assertEqual(run_cli("check", os.path.join(self.tmp.name, "missing")).returncode, 2)

    def test_get(self):
        path = self.write("A=1\nB='two words'\nA=3\n")
        proc = run_cli("get", path, "A", "NOPE", "B")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"3\n\ntwo words\n")

    def test_dump0(self):
        path = self.write("A=1\nexport B='x y'\nC=\n")
        proc = run_cli("dump0", path)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout,
                         b"A\x001\x00-\x00B\x00x y\x00export\x00C\x00\x00-\x00"
                         b"__VESSELSTACK_ENV_END__\x003\x00-\x00")

    def test_dump0_bad_file_writes_nothing(self):
        proc = run_cli("dump0", self.write("A=1\nB=$x\n"))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, b"")

    def test_canonical(self):
        good = self.write("A=1\nB='x y'\nC=''\nD=\"it's\"\n")
        self.assertEqual(run_cli("canonical", good).returncode, 0)
        for text in ["A='1'\n", "export A=1\n", "A=1 # c\n", "  A=1\n", 'A="x y"\n', "A=\n"]:
            with self.subTest(text=text):
                proc = run_cli("canonical", self.write(text, "c.env"))
                self.assertEqual(proc.returncode, 1)
                self.assertIn(b"E_NOT_CANONICAL", proc.stderr)

    def test_canary_lines_rejected_without_leaking_values(self):
        for line in EXECUTED_BY_BASH:
            with self.subTest(line=line):
                proc = run_cli("check", self.write(line + "\n", "canary.env"))
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, b"")
                value = line.split("=", 1)[1]
                self.assertNotIn(value.encode(), proc.stderr)
                self.assertNotIn(b"CANARY", proc.stderr)
                self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "CANARY")))

    def test_secret_value_not_in_stderr(self):
        proc = run_cli("check", self.write('TOKEN="hunter2$x"\n'))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(b"hunter2", proc.stderr)

    def test_example_env_passes(self):
        proc = run_cli("check", os.path.join(ROOT, "vesselstack.example.env"))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())


if __name__ == "__main__":
    unittest.main()
