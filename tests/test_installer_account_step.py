"""The installer's account step, and keeping Boat Chat quiet during the owner data import."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "install.sh").read_text()


def prompt_support_missing():
    """Why vs_prompt_open cannot read scripted answers here, or None."""
    probe = 'exec {fd}</dev/null && stat -c %u -- /'
    if subprocess.run(["bash", "-c", probe], capture_output=True).returncode == 0:
        return None
    return "scripted installer prompts need GNU stat -c and bash 4.1 or newer"


PROMPTS_MISSING = prompt_support_missing()
STEP = SOURCE[SOURCE.index("# BEGIN account-setup"):SOURCE.index("# END account-setup")]


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SOURCE, re.M | re.S).group()


class AccountStepTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        # Answers with the next exit status of "codes"; the last one repeats.
        self.ctl = self.dir / "ctl"
        self.ctl.write_text('#!/bin/bash\n[ "$1" = claim ] || exit 9\ncd "$(dirname "$0")"\n'
                            'n=$(($(cat count 2>/dev/null || echo 0) + 1)); echo "$n" > count\n'
                            'read -r -a codes < codes\ni=$((n - 1)); [ "$i" -lt "${#codes[@]}" ] || i=$((${#codes[@]} - 1))\n'
                            'echo "claim says ${codes[$i]}"\nexit "${codes[$i]}"\n')
        self.ctl.chmod(0o700)

    def run_step(self, codes="1", answers=None, fresh=1, secure="false", signalk="docker", ha_bind="0.0.0.0"):
        if answers is not None and PROMPTS_MISSING:
            self.skipTest(PROMPTS_MISSING)
        (self.dir / "codes").write_text(codes + "\n")
        env = {"PATH": os.environ["PATH"], "VESSELSTACK_CTL": str(self.ctl), "VESSELSTACK_ROOT": str(self.dir),
               "VESSELSTACK_FIRSTRUN_ATTEMPTS": "2", "VESSELSTACK_FIRSTRUN_DELAY": "0"}
        if answers is None:
            env["VESSELSTACK_NONINTERACTIVE"] = "true"
        else:
            (self.dir / "answers").write_text(answers)
            (self.dir / "answers").chmod(0o600)
            env["VESSELSTACK_PROMPT_ANSWERS"] = str(self.dir / "answers")
        script = (f'set -euo pipefail\nsource "{ROOT}/scripts/lib/remediate.sh"\n'
                  f'SECURE_APP_ACCESS={secure} SIGNALK_MODE={signalk} HOMEASSISTANT_BIND_ADDRESS={ha_bind}\n'
                  'component_disabled() { return 1; }\n' + STEP + f'account_setup_step {fresh}\necho finished\n')
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60,
                                start_new_session=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("finished", result.stdout)
        count = self.dir / "count"
        calls = int(count.read_text()) if count.exists() else 0
        count.unlink(missing_ok=True)
        return result.stdout + result.stderr, calls

    def test_first_installation_waits_until_the_accounts_exist(self):
        output, calls = self.run_step(codes="1 1 0", answers="\n\n")
        self.assertIn("Last step: create the owner accounts", output)
        self.assertEqual(calls, 3)
        self.assertNotIn("OWNER ACCOUNTS ARE MISSING", output)

    def test_owner_can_continue_knowingly_and_is_warned(self):
        output, calls = self.run_step(answers="continue\n")
        self.assertEqual(calls, 1)
        self.assertIn("OWNER ACCOUNTS ARE MISSING", output)

    def test_end_of_input_never_fails_the_installation(self):
        output, _ = self.run_step(answers="")
        self.assertIn("OWNER ACCOUNTS ARE MISSING", output)

    def test_unanswered_status_is_retried_and_then_still_asked(self):
        output, calls = self.run_step(codes="2", answers="continue\n")
        self.assertEqual(calls, 3)
        self.assertIn("Last step", output)
        self.assertIn("could not confirm", output)

    def assert_only_warns(self, **kwargs):
        output, calls = self.run_step(**kwargs)
        self.assertNotIn("Last step", output)
        self.assertEqual(calls, 1)
        self.assertIn("OWNER ACCOUNTS ARE MISSING", output)

    def test_unattended_runs_only_warn(self):
        self.assert_only_warns(answers=None)

    def test_updates_only_warn(self):
        self.assert_only_warns(answers="\n", fresh=0)

    def test_claimed_system_is_not_asked(self):
        output, _ = self.run_step(codes="0", answers="\n")
        self.assertNotIn("Last step", output)
        self.assertNotIn("WARNING", output)

    def test_services_that_only_this_computer_reaches_do_not_stop_the_installer(self):
        for kwargs in ({"secure": "true"}, {"signalk": "existing", "ha_bind": "127.0.0.1"}):
            output, calls = self.run_step(answers="\n", **kwargs)
            self.assertEqual(calls, 0)
            self.assertNotIn("Last step", output)


class OwnerDataImportQuiesceTests(unittest.TestCase):
    def shell(self, body, active=True):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "log"
            log.write_text("")
            script = (f'set -euo pipefail\nLOG="{log}"\n'
                      'systemctl() { if [ "$1" = is-active ]; then '
                      + ("return 0" if active else "return 3") + '; '
                      'elif [ "$1" = show ]; then case "$3" in ActiveState) echo '
                      + ("active" if active else "inactive") + ' ;; *) echo loaded ;; esac; else echo "$*" >> "$LOG"; fi; }\n'
                      + body)
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            return result.returncode, log.read_text().splitlines()

    def test_chat_and_telegram_stop_before_the_import(self):
        start = SOURCE.index('# "ensure" also imports chats')
        block = SOURCE[start:SOURCE.index("\nfi\n", start) + 4]
        block = block.replace('"$SCRIPT_DIR/scripts/memory-index.sh" "$VESSELSTACK_ROOT/config/vesselstack.env"',
                              'memory_index')
        code, calls = self.shell('memory_index() { echo "import $1" >> "$LOG"; }\n' + block)
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["stop vesselstack-chat-telegram.service", "stop vesselstack-chat.service",
                                 "import ensure"])

    def on_exit(self, start, status, active=True):
        begin = SOURCE.index("chat_was_active=0\n")
        end = SOURCE.index("trap restore_telemetry_on_exit EXIT\n")
        body = (f'START={start} STAGING_DIR=/nonexistent PLUGIN_STAGE= telemetry_sample_was_active=0 '
                'telemetry_indexer_was_active=0\ncleanup_env_temps() { :; }\n'
                + SOURCE[begin:end] + f'trap restore_telemetry_on_exit EXIT\nexit {status}\n')
        return self.shell(body, active)

    def test_running_chat_and_telegram_come_back_on_every_path(self):
        after_failure = ["start vesselstack-agent-write.service", "start vesselstack-chat.service", "start vesselstack-chat-telegram.service"]
        after_success = ["start vesselstack-chat.service", "start vesselstack-chat-telegram.service"]
        self.assertEqual(self.on_exit(start=1, status=1), (1, after_failure))
        self.assertEqual(self.on_exit(start=0, status=0), (0, after_success))
        # With --start the normal start phase restarts them; stopped services stay stopped.
        self.assertEqual(self.on_exit(start=1, status=0), (0, []))
        self.assertEqual(self.on_exit(start=0, status=1, active=False), (1, []))


if __name__ == "__main__":
    unittest.main()
