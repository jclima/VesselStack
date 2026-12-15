#!/usr/bin/env python3
"""Telegram long-polling bridge for Boat Chat."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import env_config


ROOT = Path(__file__).resolve().parent
# Runtime-written files live under BOAT_CHAT_STATE_DIR (VESSELSTACK_DATA/boat-chat
# when installed); the code directory is root-owned. Defaults to ROOT for development.
RUNTIME_DIR = Path(os.environ.get("BOAT_CHAT_STATE_DIR") or ROOT)
# Same settings-page override file as app.py (BOAT_CHAT_ENV); it takes
# precedence over the systemd-provided base environment.
ENV_CONFIG = env_config.env_path()
STATE_DIR = RUNTIME_DIR / "memory"
OFFSET_FILE = STATE_DIR / "telegram-offset.json"
CONVERSATIONS_FILE = STATE_DIR / "telegram-conversations.json"
DEFAULT_BOAT_CHAT_URL = "http://127.0.0.1:8765"
TELEGRAM_MAX_MESSAGE = 3900
_COORD_PAIR_RE = re.compile(r"(?<![\w.])(?:[-+]?\d{1,3}(?:\.\d+)?)(?:°\s*[NSEW])?\s*[,/]\s*[-+]?\d{1,3}(?:\.\d+)?(?:°\s*[NSEW])?(?![\w.])", re.IGNORECASE)
CONVERSATIONS: dict[str, list[dict[str, str]]] = {}
# Unauthorised chats get at most one reply per hour; chat_id -> last reply time.
UNAUTHORIZED_REPLY_INTERVAL = 3600
UNAUTHORIZED_REPLY_MAX_CHATS = 1000
UNAUTHORIZED_REPLIES: dict[str, float] = {}

SETTING_KEYS = {
    "BOAT_CHAT_URL",
    "BOAT_CHAT_PORT",
    "BOAT_CHAT_ACCESS_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWED_CHAT_IDS",
    "TELEGRAM_POLL_TIMEOUT",
}


def log(message: str) -> None:
    sys.stderr.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    sys.stderr.flush()


def parse_env_config() -> dict[str, str]:
    settings = {key: os.environ[key] for key in SETTING_KEYS if key in os.environ}
    settings.update(env_config.parse_env_file(ENV_CONFIG, SETTING_KEYS))
    return settings


def normalize_http_url(value: str, default_scheme: str = "http") -> str:
    text = value.strip()
    if not text:
        return text
    if "://" not in text:
        return f"{default_scheme}://{text}"
    return text


def boat_chat_url(settings: dict[str, str]) -> str:
    configured = settings.get("BOAT_CHAT_URL", "").strip()
    if configured:
        return normalize_http_url(configured).rstrip("/")
    port = settings.get("BOAT_CHAT_PORT", "8765").strip() or "8765"
    return f"http://127.0.0.1:{port}"


def allowed_chat_ids(settings: dict[str, str]) -> set[str]:
    raw = settings.get("TELEGRAM_ALLOWED_CHAT_IDS", "")
    return {item.strip() for item in raw.replace(";", ",").split(",") if item.strip()}


def http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 30, headers: dict[str, str] | None = None) -> Any:
    data = None
    method = "GET"
    request_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        method = "POST"
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def telegram_api(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> Any:
    url = f"https://api.telegram.org/bot{urllib.parse.quote(token)}/{method}"
    return http_json(url, payload=payload, timeout=timeout)


def load_offset() -> int | None:
    try:
        data = json.loads(OFFSET_FILE.read_text())
        offset = data.get("offset")
        return int(offset) if offset is not None else None
    except Exception:
        return None


def save_offset(offset: int) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    OFFSET_FILE.write_text(json.dumps({"offset": offset}) + "\n")


def load_conversations() -> None:
    try:
        payload = json.loads(CONVERSATIONS_FILE.read_text())
        if isinstance(payload, dict):
            CONVERSATIONS.update({str(key): value[-8:] for key, value in payload.items() if isinstance(value, list)})
    except Exception:
        return


def save_conversations() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = CONVERSATIONS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(CONVERSATIONS))
    temporary.replace(CONVERSATIONS_FILE)


def split_message(text: str) -> list[str]:
    chunks: list[str] = []
    remaining = text.strip() or "(No answer returned)"
    while len(remaining) > TELEGRAM_MAX_MESSAGE:
        split_at = remaining.rfind("\n", 0, TELEGRAM_MAX_MESSAGE)
        if split_at < 500:
            split_at = remaining.rfind(" ", 0, TELEGRAM_MAX_MESSAGE)
        if split_at < 500:
            split_at = TELEGRAM_MAX_MESSAGE
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    chunks.append(remaining)
    return chunks


def telegram_safe_text(text: str) -> str:
    """Last-mile privacy guard for Telegram; browser results and stored history stay intact."""
    return _COORD_PAIR_RE.sub("[location withheld]", text)


FIXED_FAILURE_REPLY = "Boat Chat could not answer your question. Try again shortly."


def valid_boat_response(response: Any) -> bool:
    """Accept only a marked, answer-bearing payload reserved for Telegram."""
    if not isinstance(response, dict) or response.get("bridge") != "telegram":
        return False
    answer = response.get("answer")
    experience = response.get("experience", {})
    if not isinstance(answer, str) or not answer.strip() or not isinstance(experience, dict):
        return False
    for values in (response.get("readings", []), experience.get("followups", [])):
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            return False
    return isinstance(response.get("answered_at", ""), str)


def format_boat_response(response: dict[str, Any], failed: bool = False) -> str:
    """Add Telegram-only timing and reading context to a Boat Chat answer."""
    answer = telegram_safe_text(str(response.get("answer") or "(No answer returned)").strip())
    timestamp = str(response.get("answered_at") or time.strftime("%Y-%m-%d %H:%M:%S"))
    label = "Tried at" if failed or response.get("error") else "Answered"
    readings = response.get("readings")
    reading_lines = [
        f"- {telegram_safe_text(str(reading).strip())}"
        for reading in (readings[:5] if isinstance(readings, list) else [])
        if str(reading).strip()
    ]
    if response.get("readings_withheld"):
        reading_lines.append("Some readings are shown only in Boat Chat on the boat.")
    evidence = "\n".join(reading_lines) or "No boat readings were used."
    return f"{answer}\n\n{label} {timestamp}.\n{evidence}"


def send_message(
    token: str,
    chat_id: int | str,
    text: str,
    message_thread_id: int | None = None,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    result: dict[str, Any] | None = None
    chunks = split_message(telegram_safe_text(text))
    for index, chunk in enumerate(chunks):
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        if reply_markup and index == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        response = telegram_api(token, "sendMessage", payload)
        if isinstance(response, dict) and isinstance(response.get("result"), dict):
            result = response["result"]
    return result


def edit_message(
    token: str,
    chat_id: int | str,
    message_id: int,
    text: str,
    reply_markup: dict[str, Any] | None = None,
    message_thread_id: int | None = None,
) -> None:
    chunks = split_message(telegram_safe_text(text))
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": chunks[0],
        "disable_web_page_preview": True,
    }
    if reply_markup and len(chunks) == 1:
        payload["reply_markup"] = reply_markup
    telegram_api(token, "editMessageText", payload)
    for index, chunk in enumerate(chunks[1:], start=1):
        send_message(
            token,
            chat_id,
            chunk,
            message_thread_id,
            reply_markup if index == len(chunks) - 1 else None,
        )


def send_action(token: str, chat_id: int | str, action: str = "typing", message_thread_id: int | None = None) -> None:
    try:
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        telegram_api(token, "sendChatAction", payload, timeout=10)
    except Exception as exc:
        log(f"sendChatAction failed: {exc}")


def chat_with_boat(settings: dict[str, str], message: str, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
    url = boat_chat_url(settings) + "/api/chat"
    headers = {"X-Boat-Chat-Bridge": "telegram"}
    if settings.get("BOAT_CHAT_ACCESS_TOKEN"):
        headers["X-Boat-Chat-Token"] = settings["BOAT_CHAT_ACCESS_TOKEN"]
    safe_history = [
        {**turn, "content": telegram_safe_text(turn.get("content", ""))}
        for turn in (history or [])
    ]
    response = http_json(url, payload={"message": telegram_safe_text(message), "history": safe_history, "session_id": settings.get("_SESSION_ID", "")}, timeout=240, headers=headers)
    if not valid_boat_response(response):
        return {}
    return response


def followup_keyboard(response: dict[str, Any]) -> dict[str, Any] | None:
    followups = (response.get("experience") or {}).get("followups") or []
    rows = []
    for prompt in followups[:3]:
        prompt = telegram_safe_text(str(prompt).strip())
        callback_data = f"q:{prompt}"
        if not prompt or len(callback_data.encode("utf-8")) > 64:
            continue
        label = prompt if len(prompt) <= 42 else prompt[:39].rstrip() + "..."
        rows.append([{"text": label, "callback_data": callback_data}])
    return {"inline_keyboard": rows} if rows else None


def status_text(settings: dict[str, str]) -> str:
    try:
        health = http_json(boat_chat_url(settings) + "/health", timeout=10)
        memory = health.get("memory", {}) if isinstance(health, dict) else {}
        return (
            f"Boat Chat: {'OK' if health.get('ok') else 'not OK'}\n"
            f"Provider: {health.get('provider', 'unknown')}\n"
            f"Memory chunks: {memory.get('chunks', 'unknown')}\n"
            f"sqlite-vec: {memory.get('sqlite_vec', 'unknown')}"
        )
    except Exception:
        return FIXED_FAILURE_REPLY


def help_text(chat_id: int | str, authorized: bool) -> str:
    auth_line = "authorized" if authorized else "not authorized for boat questions yet"
    return (
        "VesselStack Boat Chat Telegram bot\n\n"
        "Send a boat-specific question and I will answer using the local Boat Chat service.\n\n"
        "Commands:\n"
        "/status - Boat Chat service status\n"
        "/brief - current boat status briefing\n"
        "/alerts - active warnings and alarms\n"
        "/engines - compare both engines now\n"
        "/battery - current battery and charging status\n"
        "/clear - clear this conversation's context\n"
        "/id - show this Telegram chat ID\n"
        "/help - show this help\n\n"
        f"Chat ID: {chat_id}\n"
        f"Access: {auth_line}"
    )


SHORTCUTS = {
    "/brief": "Give me a current boat status briefing",
    "/alerts": "Show active warnings",
    "/engines": "Compare both engines right now",
    "/battery": "What is the current battery and charging status?",
    "/nearby": "Which vessel is closest?",
}


def unauthorized_reply_due(chat_id: int | str) -> bool:
    """Record and allow a reply to an unauthorised chat at most once per hour."""
    key = str(chat_id)
    now = time.time()
    last = UNAUTHORIZED_REPLIES.get(key)
    if last is not None and 0 <= now - last < UNAUTHORIZED_REPLY_INTERVAL:
        return False
    UNAUTHORIZED_REPLIES.pop(key, None)
    UNAUTHORIZED_REPLIES[key] = now
    while len(UNAUTHORIZED_REPLIES) > UNAUTHORIZED_REPLY_MAX_CHATS:
        del UNAUTHORIZED_REPLIES[next(iter(UNAUTHORIZED_REPLIES))]
    return True


def handle_message(token: str, settings: dict[str, str], message: dict[str, Any], override_text: str | None = None) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    message_thread_id = message.get("message_thread_id")
    text = str(override_text if override_text is not None else message.get("text") or "").strip()
    if chat_id is None or not text:
        return

    allowed = allowed_chat_ids(settings)
    authorized = str(chat_id) in allowed
    command = text.split()[0].split("@", 1)[0].lower()
    log(f"received message chat_id={chat_id} thread_id={message_thread_id} command={command} authorized={authorized}")

    if not authorized:
        if not unauthorized_reply_due(chat_id):
            return
        if command in ("/start", "/help"):
            send_message(token, chat_id, help_text(chat_id, authorized), message_thread_id)
        elif command == "/id":
            send_message(token, chat_id, f"Telegram chat ID: {chat_id}", message_thread_id)
        else:
            send_message(
                token,
                chat_id,
                "This chat is not authorized for boat questions.\n"
                f"Add this ID to TELEGRAM_ALLOWED_CHAT_IDS in Boat Chat Settings: {chat_id}",
                message_thread_id,
            )
        return

    if command in ("/start", "/help"):
        send_message(token, chat_id, help_text(chat_id, authorized), message_thread_id)
        return
    if command == "/id":
        send_message(token, chat_id, f"Telegram chat ID: {chat_id}", message_thread_id)
        return
    if command == "/status":
        send_message(token, chat_id, status_text(settings), message_thread_id)
        return
    conversation_key = f"{chat_id}:{message_thread_id or 0}"
    if command == "/clear":
        CONVERSATIONS.pop(conversation_key, None)
        save_conversations()
        try:
            headers = {"X-Boat-Chat-Bridge": "telegram"}
            if settings.get("BOAT_CHAT_ACCESS_TOKEN"):
                headers["X-Boat-Chat-Token"] = settings["BOAT_CHAT_ACCESS_TOKEN"]
            http_json(boat_chat_url(settings) + "/api/session/clear", payload={"session_id": f"telegram:{conversation_key}"}, timeout=10, headers=headers)
        except Exception as exc:
            log(f"server-side conversation clear failed: {exc}")
        send_message(token, chat_id, "Conversation context cleared.", message_thread_id)
        return

    text = SHORTCUTS.get(command, text)

    send_action(token, chat_id, message_thread_id=message_thread_id)
    progress: dict[str, Any] | None = None
    history = CONVERSATIONS.get(conversation_key, [])
    try:
        progress = send_message(token, chat_id, "Checking your boat’s readings…", message_thread_id)
        request_settings = {**settings, "_SESSION_ID": f"telegram:{conversation_key}"}
        response = chat_with_boat(request_settings, text, history=history)
    except Exception:
        # HTTP errors and transport exceptions can include unfiltered server data.
        response = {}
    accepted = valid_boat_response(response)
    try:
        answer = format_boat_response(response) if accepted else FIXED_FAILURE_REPLY
        keyboard = followup_keyboard(response) if accepted else None
        message_id = progress.get("message_id") if progress else None
        if isinstance(message_id, int):
            edit_message(token, chat_id, message_id, answer, keyboard, message_thread_id)
        elif send_message(token, chat_id, answer, message_thread_id, keyboard) is None:
            return
        if accepted and not response.get("error"):
            CONVERSATIONS[conversation_key] = (history + [
                {"role": "user", "content": text},
                {"role": "assistant", "content": telegram_safe_text(response["answer"].strip())},
            ])[-8:]
            save_conversations()
    except Exception as exc:
        log(f"sendMessage failed for chat_id={chat_id}: {exc}")


def handle_callback_query(token: str, settings: dict[str, str], callback: dict[str, Any]) -> None:
    callback_id = callback.get("id")
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    if callback_id:
        try:
            telegram_api(token, "answerCallbackQuery", {"callback_query_id": callback_id})
        except Exception as exc:
            log(f"answerCallbackQuery failed: {exc}")
    if not data.startswith("q:") or not isinstance(message, dict):
        return
    prompt = data[2:].strip()
    if prompt:
        handle_message(token, settings, message, override_text=prompt)


def poll_once(token: str, settings: dict[str, str], offset: int | None) -> int | None:
    timeout = int(settings.get("TELEGRAM_POLL_TIMEOUT", "25") or "25")
    payload: dict[str, Any] = {
        "timeout": timeout,
        "allowed_updates": ["message", "callback_query"],
    }
    if offset is not None:
        payload["offset"] = offset
    result = telegram_api(token, "getUpdates", payload, timeout=timeout + 10)
    updates = result.get("result", []) if isinstance(result, dict) else []
    for update in updates:
        update_id = int(update.get("update_id", 0))
        next_offset = update_id + 1
        try:
            message = update.get("message")
            if isinstance(message, dict):
                handle_message(token, settings, message)
            callback = update.get("callback_query")
            if isinstance(callback, dict):
                handle_callback_query(token, settings, callback)
        finally:
            save_offset(next_offset)
            offset = next_offset
    return offset


def main() -> None:
    offset = load_offset()
    load_conversations()
    log("Boat Chat Telegram bot starting")
    while True:
        settings = parse_env_config()
        token = settings.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            log("TELEGRAM_BOT_TOKEN is not configured; sleeping")
            time.sleep(60)
            continue
        try:
            offset = poll_once(token, settings, offset)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            log(f"Telegram API error {exc.code}: {body[:1000]}")
            time.sleep(15)
        except Exception as exc:
            log(f"Telegram polling failed: {exc}")
            time.sleep(15)


if __name__ == "__main__":
    main()
