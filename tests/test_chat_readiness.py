"""Boat Chat readiness: the telemetry index limit follows the indexer timer, and `status` says why it is not ready.

check_chat_endpoint is extracted from scripts/vesselstackctl and run with a fake curl that prints $FAKE_BODY
(or fails when FAKE_BODY is unset).
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")


def extract(name):
    text = (ROOT / "scripts/vesselstackctl").read_text()
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.S | re.M)
    assert match, name
    return match.group(0)


def health(ready, **layers):
    base = {"process": {"ready": True}, "memory": {"ready": True, "chunks": 5},
            "telemetry_cache": {"ready": True, "age_seconds": 60, "limit_seconds": 2700, "profile_match": True},
            "answer_provider": {"ready": True, "provider": "openai"}}
    base.update(layers)
    return json.dumps({"ok": True, "ready": ready, "readiness": {"ready": ready, "layers": base}})


class ReadinessLimitTests(unittest.TestCase):
    def test_index_limit_exceeds_the_indexer_timer_interval(self):
        timer = (ROOT / "systemd/vesselstack-telemetry-indexer.timer").read_text()
        minutes = int(re.search(r"^OnUnitInactiveSec=(\d+)min$", timer, re.M).group(1))
        app = (ROOT / "boat-chat/app.py").read_text()
        limit = eval(re.search(r"^TELEMETRY_INDEX_READY_SECONDS = (.+)$", app, re.M).group(1), {})
        # A healthy index is up to one interval (plus the run time) old; it must not read as not ready.
        self.assertGreater(limit, minutes * 60 + 5 * 60)
        self.assertLessEqual(limit, 2 * minutes * 60)
        self.assertIn("<= TELEMETRY_INDEX_READY_SECONDS", app)


@unittest.skipUnless(BASH, "bash not available")
class ChatStatusMessageTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        bindir = Path(td.name)
        (bindir / "curl").write_text('#!/bin/sh\n[ -n "${FAKE_BODY+x}" ] || exit 7\nprintf "%s" "$FAKE_BODY"\n')
        (bindir / "curl").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}")
        self.env.pop("FAKE_BODY", None)

    def run_check(self, body=None):
        env = dict(self.env) if body is None else dict(self.env, FAKE_BODY=body)
        return subprocess.run([BASH, "-c", extract("check_chat_endpoint") + 'check_chat_endpoint http://127.0.0.1:8765/health\n'],
                              capture_output=True, text=True, env=env, timeout=30)

    def test_ready(self):
        result = self.run_check(health(True))
        self.assertEqual(result.returncode, 0)
        self.assertIn("ready", result.stdout)

    def test_unreachable_is_not_called_not_ready(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("unreachable (http://127.0.0.1:8765/health)", result.stderr)

    def test_not_ready_names_each_failing_layer(self):
        cases = {
            "telemetry index is 50 min old (limit 45 min)": {"telemetry_cache": {"ready": False, "age_seconds": 3000, "limit_seconds": 2700, "profile_match": True}},
            "telemetry index not built yet": {"telemetry_cache": {"ready": False, "age_seconds": None, "profile_match": False}},
            "another boat profile": {"telemetry_cache": {"ready": False, "age_seconds": 60, "profile_match": False}},
            "memory index is empty": {"memory": {"ready": False, "chunks": 0}},
            "no supported answer provider configured (bogus)": {"answer_provider": {"ready": False, "provider": "bogus"}},
        }
        for expected, layers in cases.items():
            result = self.run_check(health(False, **layers))
            self.assertEqual(result.returncode, 1, expected)
            self.assertIn("Boat Chat", result.stderr)
            self.assertIn("not ready: ", result.stderr)
            self.assertIn(expected, result.stderr)

    def test_owner_records_line_for_status_only_when_missing_or_damaged(self):
        def run(state, ready=True, flag="owner"):
            body = json.loads(health(ready, **({} if ready else {"memory": {"ready": False}})))
            body["owner_store"] = {"state": state}
            return subprocess.run([BASH, "-c", extract("check_chat_endpoint") + f'check_chat_endpoint http://127.0.0.1:8765/health {flag}\n'],
                                  capture_output=True, text=True, env=dict(self.env, FAKE_BODY=json.dumps(body)), timeout=30)
        for state in ("missing", "damaged"):
            for ready in (True, False):
                result = run(state, ready)
                self.assertEqual(0 if ready else 1, result.returncode, "the line never changes the result")
                self.assertIn(f"Owner records        {state}; run: sudo vesselstackctl owner-data status\n", result.stdout)
            self.assertNotIn("Owner records", run(state, flag="").stdout)
        for state in ("ok", "not_imported", "unavailable"):
            self.assertEqual(f"{'Boat Chat':<20} ready\n", run(state).stdout)
        self.assertIn('check_chat_endpoint "http://127.0.0.1:${chat_port}/health" "$owner_line"', (ROOT / "scripts/vesselstackctl").read_text())

    def test_garbage_answer(self):
        result = self.run_check("<html>")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not ready: no valid /health answer", result.stderr)


if __name__ == "__main__":
    unittest.main()
