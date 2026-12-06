"""Every env reader must return what the shared parser (common/env_file.py) returns.

The standalone readers (Boat Chat, the alerts script, the control panel) cannot import common/ in every
environment they run in, so they keep their own parsing. This pins their agreement on every line that the
installer (env_file.canonical_line) or the wizard and control panel (shlex.quote) can actually write.
"""
import importlib.util
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import boat_profile, component_versions, config_registry, env_file  # noqa: E402


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# boat-chat/env_config.py imports nothing from the package; load it by path.
env_config = _load("vesselstack_env_config_agree", "boat-chat/env_config.py")
alerts = _load("vesselstack_alerts_agree", "scripts/vesselstack-alerts.py")
panel = _load("vesselstack_panel_agree", "control-panel/app.py")

KEY = "BOAT_CHAT_HOST"   # an allowed key of every reader (upper case, in config_registry's allow list)

CORPUS = [
    "Aurora", "abc123", "12345",
    "My Boat", " leading", "trailing ", "two  spaces",
    "My#Boat", "#start", "My #Boat", "a # b",
    "it's", "'quoted'", "'", "''",
    'say "hi"', '"', 'He said "it\'s"',
    "price $5", "$HOME", "${X}", "`id`", "a`b", "$(date)",
    "back\\slash", "\\", "C:\\path\\x", "tab\there",
    "", "a=b", "=", "x=", "a:b", "http://h:80/p?q=1&r=2",
    "Fjörd – Båt ⚓", "日本語", "é",
    "x" * 500, ("ab #c $d `e` " * 40)[:500],
    "*", "a;b", "a|b", "a&b", "(x)", "~", "!x", "<>",
]

FORMS = {
    "canonical": lambda value: env_file.canonical_line(KEY, value),
    "shlex.quote": lambda value: "%s=%s" % (KEY, shlex.quote(value)),
}


def _readers(directory):
    """name -> function(path, value_expected_key) returning the value read for KEY (or None)."""
    def registry(path):
        return config_registry._read_env_file(path).get(KEY)

    def versions(path):
        return component_versions.read_env_setting(str(path), KEY)

    def chat(path):
        return env_config.parse_env_file(path, {KEY}).get(KEY)

    def alerts_reader(path):
        return alerts.parse_env_file(path, {KEY}).get(KEY)

    def control_panel(path):
        return panel.parse_env(Path(path)).get(KEY)

    return {
        "config_registry": registry,
        "component_versions": versions,
        "boat-chat env_config": chat,
        "vesselstack-alerts": alerts_reader,
        "control-panel": control_panel,
    }


# Standalone-reader disagreements that are real defects (installer or shlex.quote can write the line).
# Each is pinned in its own expectedFailure test below; the generic test skips these (reader, value) pairs.
KNOWN = {}


class ReadersAgreeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _write(self, line):
        path = self.dir / "settings.env"
        path.write_bytes((line + "\n").encode("utf-8"))
        return path

    def _accepted(self, form, value):
        """(line, expected value) when the line can be written and the shared parser accepts it, else None."""
        try:
            line = FORMS[form](value)
        except ValueError:
            return None
        try:
            records = env_file.parse(line.encode("utf-8"))
        except env_file.EnvFileError:
            return None
        return line, records[0].value

    def test_shared_parser_round_trips_what_the_writers_write(self):
        for form in FORMS:
            for value in CORPUS:
                accepted = self._accepted(form, value)
                if accepted is None:
                    continue
                with self.subTest(form=form, value=value):
                    self.assertEqual(accepted[1], value)

    def test_every_reader_agrees_with_the_shared_parser(self):
        readers = _readers(self.dir)
        checked = 0
        for form in FORMS:
            for value in CORPUS:
                accepted = self._accepted(form, value)
                if accepted is None:
                    continue
                line, expected = accepted
                path = self._write(line)
                for name, read in readers.items():
                    if (name, value) in KNOWN:
                        continue
                    with self.subTest(reader=name, form=form, value=value):
                        self.assertEqual(read(path), expected)
                    checked += 1
        self.assertGreater(checked, 200)

    def test_boat_profile_reads_the_group_id_like_the_shared_parser(self):
        config = self.dir / "config"
        config.mkdir()
        for form in FORMS:
            for value in ("0", "1000", "65535", "007", "65536", "abc", "1 2", "", "12#3", "-1"):
                accepted = None
                try:
                    line = FORMS[form](value).replace(KEY, "VESSELSTACK_GID", 1)
                    records = env_file.parse(line.encode("utf-8"))
                    accepted = records[0].value
                except (ValueError, env_file.EnvFileError):
                    continue
                (config / "vesselstack.env").write_bytes((line + "\n").encode("utf-8"))
                with self.subTest(form=form, value=value):
                    if accepted.isdigit() and int(accepted) <= 65535:
                        self.assertEqual(boat_profile._configured_gid(self.dir), int(accepted))
                    else:
                        with self.assertRaises(boat_profile.ProfileError):
                            boat_profile._configured_gid(self.dir)

    def test_last_assignment_wins_in_every_reader(self):
        path = self._write("%s=first\n%s='second one'" % (KEY, KEY))
        for name, read in _readers(self.dir).items():
            with self.subTest(reader=name):
                self.assertEqual(read(path), "second one")


if __name__ == "__main__":
    unittest.main()
