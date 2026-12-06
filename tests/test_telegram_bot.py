import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
#!/usr/bin/env python3
import unittest
from unittest import mock

import telegram_bot


class TelegramBotTests(unittest.TestCase):
    def setUp(self):
        telegram_bot.CONVERSATIONS.clear()
        telegram_bot.UNAUTHORIZED_REPLIES.clear()

    def test_followup_keyboard_uses_safe_callback_queries(self):
        keyboard = telegram_bot.followup_keyboard({
            "experience": {"followups": ["Compare port and starboard", "x" * 70]}
        })
        self.assertEqual("q:Compare port and starboard", keyboard["inline_keyboard"][0][0]["callback_data"])
        self.assertEqual(1, len(keyboard["inline_keyboard"]))

    def test_shortcut_is_sent_as_natural_language_question(self):
        calls = []

        def fake_api(token, method, payload=None, timeout=35):
            if method == "sendMessage":
                return {"result": {"message_id": 7}}
            calls.append((method, payload))
            return {"ok": True}

        with mock.patch.object(telegram_bot, "telegram_api", side_effect=fake_api), \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value={"answer": "All clear", "experience": {}}) as chat, \
             mock.patch.object(telegram_bot, "save_conversations"):
            telegram_bot.handle_message("token", {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}, {
                "chat": {"id": 123}, "text": "/brief"
            })
        self.assertEqual("Give me a current boat status briefing", chat.call_args.args[1])
        self.assertIn(("editMessageText", mock.ANY), calls)

    def test_callback_runs_followup_in_same_chat(self):
        callback = {"id": "cb1", "data": "q:Show the last trip", "message": {"chat": {"id": 123}, "message_id": 9}}
        with mock.patch.object(telegram_bot, "telegram_api", return_value={"ok": True}) as api, \
             mock.patch.object(telegram_bot, "handle_message") as handle:
            telegram_bot.handle_callback_query("token", {}, callback)
        api.assert_called_once_with("token", "answerCallbackQuery", {"callback_query_id": "cb1"})
        handle.assert_called_once_with("token", {}, callback["message"], override_text="Show the last trip")

    def run_message(self, chat_id, text, settings=None):
        settings = settings or {"TELEGRAM_ALLOWED_CHAT_IDS": "123"}
        with mock.patch.object(telegram_bot, "send_message", return_value={"message_id": 1}) as send, \
             mock.patch.object(telegram_bot, "send_action"), \
             mock.patch.object(telegram_bot, "edit_message"), \
             mock.patch.object(telegram_bot, "http_json", return_value={"ok": True}) as http, \
             mock.patch.object(telegram_bot, "status_text", return_value="STATUS-TEXT") as status, \
             mock.patch.object(telegram_bot, "chat_with_boat", return_value={"answer": "hi", "experience": {}}) as chat, \
             mock.patch.object(telegram_bot, "save_conversations"):
            telegram_bot.handle_message("token", settings, {"chat": {"id": chat_id}, "text": text})
        return send, http, status, chat

    def test_unauthorized_chat_cannot_touch_state_or_config(self):
        for text in ("/clear", "/status", "What is the battery?", "/brief"):
            with self.subTest(text=text):
                telegram_bot.UNAUTHORIZED_REPLIES.clear()
                telegram_bot.CONVERSATIONS["999:0"] = [{"role": "user", "content": "x"}]
                before = dict(telegram_bot.CONVERSATIONS)
                send, http, status, chat = self.run_message(999, text)
                http.assert_not_called()
                status.assert_not_called()
                chat.assert_not_called()
                self.assertEqual(before, telegram_bot.CONVERSATIONS)
                self.assertEqual(1, send.call_count)
                self.assertIn("not authorized", send.call_args.args[2])
                self.assertNotIn("STATUS-TEXT", send.call_args.args[2])

    def test_unauthorized_chat_is_answered_once_per_hour(self):
        send, *_ = self.run_message(999, "hello")
        self.assertEqual(1, send.call_count)
        send, http, status, chat = self.run_message(999, "/clear")
        send.assert_not_called()
        http.assert_not_called()
        send, *_ = self.run_message(999, "/id")
        send.assert_not_called()
        telegram_bot.UNAUTHORIZED_REPLIES["999"] -= telegram_bot.UNAUTHORIZED_REPLY_INTERVAL + 1
        send, *_ = self.run_message(999, "hello")
        self.assertEqual(1, send.call_count)

    def test_unauthorized_start_help_id_answer_once(self):
        for text, expected in (("/id", "Telegram chat ID: 999"), ("/help", "Chat ID: 999"), ("/start", "Chat ID: 999")):
            with self.subTest(text=text):
                telegram_bot.UNAUTHORIZED_REPLIES.clear()
                send, http, status, chat = self.run_message(999, text)
                self.assertEqual(1, send.call_count)
                self.assertIn(expected, send.call_args.args[2])
                http.assert_not_called()
                send, *_ = self.run_message(999, text)
                send.assert_not_called()

    def test_unauthorized_reply_table_is_bounded_dropping_oldest(self):
        for chat_id in range(telegram_bot.UNAUTHORIZED_REPLY_MAX_CHATS + 5):
            self.assertTrue(telegram_bot.unauthorized_reply_due(chat_id))
        self.assertEqual(telegram_bot.UNAUTHORIZED_REPLY_MAX_CHATS, len(telegram_bot.UNAUTHORIZED_REPLIES))
        self.assertNotIn("0", telegram_bot.UNAUTHORIZED_REPLIES)
        self.assertIn(str(telegram_bot.UNAUTHORIZED_REPLY_MAX_CHATS + 4), telegram_bot.UNAUTHORIZED_REPLIES)

    def test_authorized_clear_and_status_behave_as_before(self):
        telegram_bot.CONVERSATIONS["123:0"] = [{"role": "user", "content": "x"}]
        send, http, status, chat = self.run_message(123, "/clear")
        self.assertNotIn("123:0", telegram_bot.CONVERSATIONS)
        self.assertTrue(http.call_args.args[0].endswith("/api/session/clear"))
        self.assertEqual("Conversation context cleared.", send.call_args.args[2])
        send, http, status, chat = self.run_message(123, "/status")
        self.assertEqual("STATUS-TEXT", send.call_args.args[2])
        send, http, status, chat = self.run_message(123, "/status")
        self.assertEqual("STATUS-TEXT", send.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
