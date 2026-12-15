"""Fictional Telegram messages and redaction examples."""
import io
import sys
import urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))

import unittest
from unittest import mock

import telegram_bot


class TelegramBoatResponseTests(unittest.TestCase):
    def test_format_boat_response_includes_time_and_at_most_five_redacted_readings(self):
        rendered = telegram_bot.format_boat_response({
            "answer": "Battery is healthy.",
            "answered_at": "Monday 14:02 local time",
            "readings": ["Battery 85%", "Position 12.345, -34.567", "one", "two", "three", "six"],
        })
        self.assertIn("Battery is healthy.\n\nAnswered Monday 14:02 local time.", rendered)
        self.assertIn("- Position [location withheld]", rendered)
        self.assertNotIn("six", rendered)
        self.assertEqual(5, rendered.count("\n- "))

    def test_format_boat_response_reports_missing_readings(self):
        rendered = telegram_bot.format_boat_response({"answer": "No current data.", "answered_at": "14:02"})
        self.assertEqual("No current data.\n\nAnswered 14:02.\nNo boat readings were used.", rendered)

    def test_format_boat_response_keeps_safe_rows_alongside_withholding_notice(self):
        rendered = telegram_bot.format_boat_response({
            "answer": "Battery is available.",
            "answered_at": "14:02",
            "readings": ["Battery 85%"],
            "readings_withheld": True,
        })
        self.assertIn("Some readings are shown only in Boat Chat on the boat.", rendered)
        self.assertIn("Battery 85%", rendered)
        self.assertNotIn("No boat readings were used.", rendered)

    def test_send_without_progress_edit_keeps_evidence_out_of_history(self):
        reply = {"bridge": "telegram", "answer": "Sample answer", "answered_at": "14:02", "readings": ["Voltage: 12 V, 14:00"]}
        with mock.patch.dict(telegram_bot.CONVERSATIONS, {}, clear=True), \
             mock.patch.object(telegram_bot, "allowed_chat_ids", return_value={"123"}), \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "send_message", side_effect=[None, {"message_id": 1}]) as send, \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value=reply), \
             mock.patch.object(telegram_bot, "save_conversations"):
            telegram_bot.handle_message("", {}, {"chat": {"id": 123}, "text": "Sample question"})
            self.assertIn("Answered 14:02.\n- Voltage: 12 V, 14:00", send.call_args.args[2])
            self.assertEqual("Sample answer", telegram_bot.CONVERSATIONS["123:0"][-1]["content"])

    def test_error_response_uses_tried_at(self):
        rendered = telegram_bot.format_boat_response({
            "answer": "The model is unavailable.",
            "answered_at": "14:02",
            "error": "provider unavailable",
            "readings": ["Battery 85%"],
        })
        self.assertIn("Tried at 14:02.", rendered)
        self.assertNotIn("Answered", rendered)

    def test_error_turn_is_sent_with_metadata_but_not_saved(self):
        self.addCleanup(telegram_bot.CONVERSATIONS.clear)
        telegram_bot.CONVERSATIONS["123:0"] = [{"role": "user", "content": "older"}]
        with mock.patch.object(telegram_bot, "send_message", return_value={"message_id": 1}), \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "edit_message") as edit, \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value={
                 "bridge": "telegram", "answer": "The model is unavailable.", "answered_at": "14:02",
                 "readings": ["Battery 85%"], "error": "provider unavailable",
                 "experience": {},
             }), \
             mock.patch.object(telegram_bot, "save_conversations") as save:
            telegram_bot.handle_message("", {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}, {
                "chat": {"id": 123}, "text": "What is the battery?"
            })
        self.assertEqual([{"role": "user", "content": "older"}], telegram_bot.CONVERSATIONS["123:0"])
        save.assert_not_called()
        self.assertIn("Tried at 14:02.", edit.call_args.args[3])
        self.assertIn("- Battery 85%", edit.call_args.args[3])

    def test_unmarked_web_response_never_reaches_the_formatter(self):
        web = {"answer": "Example Cove", "experience": {"followups": ["Where is the boat?"]}}
        with mock.patch.object(telegram_bot, "http_json", return_value=web):
            self.assertEqual({}, telegram_bot.chat_with_boat({"BOAT_CHAT_URL": "http://192.0.2.1"}, "Battery?"))
        for malformed in ("Example Cove", {"bridge": "web"}, {"bridge": "telegram", "answer": "OK", "readings": [web]}):
            with self.subTest(malformed=malformed):
                self.assertFalse(telegram_bot.valid_boat_response(malformed))

    def test_unmarked_response_is_rejected_before_history_or_followups(self):
        self.addCleanup(telegram_bot.CONVERSATIONS.clear)
        with mock.patch.object(telegram_bot, "send_message", return_value={"message_id": 1}) as send, \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "edit_message") as edit, \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value={
                 "answer": "Example Cove", "experience": {"followups": ["Where is the boat?"]}
             }), \
             mock.patch.object(telegram_bot, "save_conversations") as save:
            telegram_bot.handle_message("", {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}, {
                "chat": {"id": 123}, "text": "Question"
            })
        self.assertEqual(telegram_bot.FIXED_FAILURE_REPLY, edit.call_args.args[3])
        self.assertNotIn("123:0", telegram_bot.CONVERSATIONS)
        save.assert_not_called()
        self.assertIsNone(edit.call_args.args[4])
        self.assertNotIn("Example Cove", repr(send.call_args_list))

    def test_http_failure_does_not_forward_status_or_body(self):
        failure = urllib.error.HTTPError(
            "http://127.0.0.1/api/chat", 503, "unavailable", {}, io.BytesIO(b"Example Cove latitude 12.3457 longitude -34.5679")
        )
        self.addCleanup(failure.close)
        with mock.patch.object(telegram_bot, "send_message", return_value={"message_id": 1}), \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "edit_message") as edit, \
             mock.patch.object(telegram_bot, "http_json", side_effect=failure):
            telegram_bot.handle_message("", {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}, {
                "chat": {"id": 123}, "text": "Question"
            })
        self.assertEqual(telegram_bot.FIXED_FAILURE_REPLY, edit.call_args.args[3])

    def test_help_omits_nearby_but_shortcut_remains(self):
        rendered = telegram_bot.help_text(123, True)
        self.assertNotIn("/nearby", rendered)
        self.assertIn("/nearby", telegram_bot.SHORTCUTS)

    def test_chat_request_sets_bridge_and_configured_token(self):
        seen = {}
        def fake(url, payload=None, timeout=30, headers=None):
            seen.update(headers or {})
            return {"bridge": "telegram", "answer": "ok"}
        with mock.patch.object(telegram_bot, "http_json", side_effect=fake):
            telegram_bot.chat_with_boat({"BOAT_CHAT_ACCESS_TOKEN": "fictional-token"}, "Question")
        self.assertEqual("telegram", seen["X-Boat-Chat-Bridge"])
        self.assertEqual("fictional-token", seen["X-Boat-Chat-Token"])

    def test_status_failure_uses_fixed_sentence(self):
        with mock.patch.object(telegram_bot, "http_json", side_effect=RuntimeError("secret detail")):
            self.assertEqual(telegram_bot.FIXED_FAILURE_REPLY, telegram_bot.status_text({}))

    def test_failed_final_send_does_not_save_history(self):
        with mock.patch.object(telegram_bot, "send_message", return_value=None), \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value={
                 "bridge": "telegram", "answer": "answer", "experience": {}
             }), \
             mock.patch.object(telegram_bot, "save_conversations") as save:
            telegram_bot.handle_message("", {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}, {
                "chat": {"id": 123}, "text": "Question"
            })
        save.assert_not_called()
        self.assertNotIn("123:0", telegram_bot.CONVERSATIONS)


if __name__ == "__main__":
    unittest.main()
