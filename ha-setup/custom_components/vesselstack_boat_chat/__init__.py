"""Authenticated Home Assistant panel and proxy for VesselStack Boat Chat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any

import aiohttp
import voluptuous as vol
from aiohttp import web
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import (
    HomeAssistantView,
    KEY_HASS,
    KEY_HASS_USER,
    StaticPathConfig,
)
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

DOMAIN = "vesselstack_boat_chat"
DEFAULT_PORT = 8765
UPSTREAM_HOST = "127.0.0.1"
TOKEN_HEADER = "X-Boat-Chat-Token"
DEVICE_HEADER = "X-Boat-Chat-Device"
DEVICE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
# Boat Chat sees every Home Assistant user as 127.0.0.1. It starts backing off that address at the
# 5th failed sign-in and forgives after an hour without any attempt. One user stays below that, and
# counts are only forgiven after the same quiet hour, measured over all users of this proxy.
USER_SIGN_IN_FAILURES = 3
SIGN_IN_QUIET_SECONDS = 3605
FAILURES = "_failures"
LAST_ATTEMPT = "_last_attempt"
MAX_BODY_BYTES = 16 * 1024
MAX_TOKEN_LENGTH = 512
MAX_MESSAGE_LENGTH = 2000
MAX_UPSTREAM_RESPONSE_BYTES = 512 * 1024
MAX_ANSWER_LENGTH = 32 * 1024
MAX_EVIDENCE_ITEMS = 32
MAX_EVIDENCE_FIELD_LENGTH = 4096
CONCURRENCY = "_concurrency"
NONCE_RE = re.compile(r"^[0-9a-f]{32}$")

CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Any(
            None,
            vol.Schema({vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port}),
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _text(value: Any, limit: int = MAX_EVIDENCE_FIELD_LENGTH) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= limit else None


def _error(status: int, code: str | None = None) -> web.Response:
    body = {"error": "Boat Chat unavailable"}
    if code is not None:
        body["code"] = code
    return web.json_response(
        body,
        status=status,
        headers={"Cache-Control": "no-store"},
    )


def _user_id(request: web.Request) -> str | None:
    user_id = getattr(request.get(KEY_HASS_USER), "id", None)
    return user_id if isinstance(user_id, str) and user_id else None


def _user_lock(hass: HomeAssistant, user_id: str) -> asyncio.Lock:
    return hass.data[DOMAIN].setdefault(CONCURRENCY, {}).setdefault(user_id, asyncio.Lock())


async def _read_payload(request: web.Request) -> tuple[dict[str, Any] | None, web.Response | None]:
    """Read a bounded JSON object, or return the error response to send."""
    try:
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            return None, _error(413)
        chunks: list[bytes] = []
        body_size = 0
        while True:
            chunk = await request.content.read(64 * 1024)
            if not chunk:
                break
            body_size += len(chunk)
            if body_size > MAX_BODY_BYTES:
                return None, _error(413)
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, TypeError, ValueError, web.HTTPException):
        return None, _error(400)
    if not isinstance(payload, dict):
        return None, _error(400)
    return payload, None


async def _upstream(
    hass: HomeAssistant,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    device: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Call one fixed Boat Chat sign-in route on loopback."""
    origin = f"http://{UPSTREAM_HOST}:{hass.data[DOMAIN][CONF_PORT]}"
    headers = {"Origin": origin}
    if device is not None:
        headers[DEVICE_HEADER] = device
    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, timeout=aiohttp.ClientTimeout(total=30)
    ) as client:
        async with client.request(
            method, origin + path, json=payload, headers=headers, allow_redirects=False
        ) as response:
            raw = b""
            async for chunk in response.content.iter_chunked(64 * 1024):
                raw += chunk
                if len(raw) > MAX_UPSTREAM_RESPONSE_BYTES:
                    return 502, {}
            try:
                result = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                result = {}
            return response.status, result if isinstance(result, dict) else {}


async def _access_mode(hass: HomeAssistant) -> tuple[str | None, int, dict[str, Any]]:
    """("easy" | "strict" | None when unknown, upstream status, upstream body)."""
    try:
        status, body = await _upstream(hass, "GET", "/api/auth/status")
    except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
        return None, 502, {}
    # Easy mode names itself, also in the 503 for unreadable sign-in records.
    if status in (200, 503) and body.get("access_mode") == "easy":
        return "easy", status, body
    if status == 200 and "access_mode" not in body and "passphrase_set" in body:
        return "strict", status, body
    return None, status, body


def _reserve_attempt(hass: HomeAssistant, user_id: str) -> bool:
    """Count a sign-in as failed before it is sent; refuse a user who has used up their tries."""
    data = hass.data[DOMAIN]
    failures = data.setdefault(FAILURES, {})
    now = time.monotonic()
    if now - data.get(LAST_ATTEMPT, now) > SIGN_IN_QUIET_SECONDS:
        failures.clear()
    if failures.get(user_id, 0) >= USER_SIGN_IN_FAILURES:
        return False
    failures[user_id] = failures.get(user_id, 0) + 1
    data[LAST_ATTEMPT] = now
    return True


def _release_attempt(hass: HomeAssistant, user_id: str) -> None:
    failures = hass.data[DOMAIN][FAILURES]
    failures[user_id] = max(failures.get(user_id, 0) - 1, 0)


def _route_exists(hass: HomeAssistant, url: str) -> bool:
    """Return whether aiohttp already has a resource at url."""
    for resource in hass.http.app.router.resources():
        try:
            if resource.get_info().get("path") == url:
                return True
        except (AttributeError, TypeError):
            continue
    return False


def _panel_exists(hass: HomeAssistant, url_path: str) -> bool:
    panels = hass.data.get(frontend.DATA_PANELS, {})
    return isinstance(panels, dict) and url_path in panels


def _proposal_answer(proposals: Any) -> str | None:
    """Render only service-owned proposal fields; never show model-authored text."""
    if not isinstance(proposals, list) or not proposals:
        return None
    lines = [
        "Boat Chat cannot approve or apply changes. Check Control Panel > Connect your AI > Changes for current status."
    ]
    for proposal in proposals[:8]:
        if not isinstance(proposal, dict):
            continue
        outcome = proposal.get("outcome")
        outcome = outcome if outcome in {"sent", "refused", "unconfirmed"} else "unconfirmed"
        status = _text(proposal.get("status"), 120)
        parts = [f"Service outcome: {outcome}"]
        if status is not None:
            parts.append(f"status {status}")
        for key in ("title", "note", "notice", "attestation", "message"):
            value = _text(proposal.get(key), 600)
            if value is not None:
                parts.append(f"{key}: {value}")
        reading = _text(proposal.get("reading"), 120)
        read_at = _text(proposal.get("read_at"), 80)
        if reading is not None:
            parts.append(f"reading: {reading}" + (f" (read at {read_at})" if read_at else ""))
        lines.append("; ".join(parts))
    return "\n".join(lines) if len(lines) > 1 else lines[0]


class BoatChatView(HomeAssistantView):
    """Authenticated, per-user proxy to the loopback Boat Chat service."""

    url = "/api/vesselstack_boat_chat/ask"
    name = "api:vesselstack_boat_chat:ask"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        user_id = _user_id(request)
        if user_id is None:
            return _error(403)

        device = request.headers.get(DEVICE_HEADER)
        supplied_token = request.headers.get(TOKEN_HEADER, "")
        if device is not None:
            if supplied_token or not DEVICE_TOKEN_RE.fullmatch(device):
                return _error(403)
            credential = {DEVICE_HEADER: device}
        elif (
            not supplied_token.strip()
            or len(supplied_token) > MAX_TOKEN_LENGTH
            or any(ord(char) < 0x20 or ord(char) > 0x7E for char in supplied_token)
        ):
            return _error(403)
        else:
            credential = {TOKEN_HEADER: supplied_token}

        payload, failed = await _read_payload(request)
        if failed is not None:
            return failed

        message = payload.get("message")
        if not isinstance(message, str) or not 1 <= len(message) <= MAX_MESSAGE_LENGTH or not message.strip():
            return _error(400)
        nonce = payload.get("conversation")
        if nonce is not None and (not isinstance(nonce, str) or not NONCE_RE.fullmatch(nonce)):
            return _error(400)

        session_id = None
        if nonce is not None:
            session_id = hashlib.sha256(f"{user_id}:{nonce}".encode()).hexdigest()
        lock = _user_lock(hass, user_id)
        if lock.locked():
            return _error(429)

        port = hass.data[DOMAIN][CONF_PORT]
        upstream_url = f"http://{UPSTREAM_HOST}:{port}/api/chat"
        upstream_payload: dict[str, Any] = {"message": message, "answer_mode": "concise"}
        if session_id is not None:
            upstream_payload["session_id"] = session_id

        try:
            async with lock:
                timeout = aiohttp.ClientTimeout(total=180)
                async with aiohttp.ClientSession(
                    cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, timeout=timeout
                ) as client:
                    async with client.post(
                        upstream_url,
                        json=upstream_payload,
                        headers={"Origin": f"http://{UPSTREAM_HOST}:{port}", **credential},
                        allow_redirects=False,
                    ) as response:
                        if response.status == 401:
                            # Only this answer tells the panel to drop a stored sign-in. Boat Chat
                            # sends 503, not 401, when it cannot read its sign-in records.
                            return _error(403, "signed_out" if device is not None else None)
                        if response.status < 200 or response.status >= 300:
                            return _error(502)
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in response.content.iter_chunked(64 * 1024):
                            size += len(chunk)
                            if size > MAX_UPSTREAM_RESPONSE_BYTES:
                                return _error(502)
                            chunks.append(chunk)
                        raw = b"".join(chunks)
        except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
            return _error(502)

        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, TypeError, ValueError):
            return _error(502)
        result = result if isinstance(result, dict) else {}
        answer = _text(result.get("answer"), MAX_ANSWER_LENGTH)
        answered_at = _text(result.get("answered_at"), 256)
        if answer is None or answered_at is None:
            return _error(502)
        proposal_answer = _proposal_answer(
            result.get("experience", {}).get("proposals")
            if isinstance(result.get("experience"), dict)
            else None
        )
        if proposal_answer is not None:
            answer = proposal_answer
        evidence: list[dict[str, Any]] = []
        experience = result.get("experience")
        raw_evidence = experience.get("evidence") if isinstance(experience, dict) else None
        if isinstance(raw_evidence, list):
            for item in raw_evidence[:MAX_EVIDENCE_ITEMS]:
                if not isinstance(item, dict):
                    continue
                detail = _text(item.get("detail"))
                reading = item.get("reading")
                reading_value = reading.strip() if isinstance(reading, str) and 0 < len(reading.strip()) <= MAX_EVIDENCE_FIELD_LENGTH else None
                if detail is None and reading_value is None:
                    continue
                row: dict[str, Any] = {"detail": detail} if detail is not None else {}
                label = _text(item.get("label"))
                if label is not None:
                    row["label"] = label
                observed_at = item.get("observed_at")
                if isinstance(observed_at, (int, float)) and not isinstance(observed_at, bool) and math.isfinite(observed_at):
                    row["observed_at"] = observed_at
                if reading_value is not None:
                    row["reading"] = reading_value
                evidence.append(row)
        return web.json_response(
            {"answer": answer, "answered_at": answered_at, "evidence": evidence},
            headers={"Cache-Control": "no-store"},
        )


class BoatChatStatusView(HomeAssistantView):
    """Tell the panel which sign-in mode the boat uses."""

    url = "/api/vesselstack_boat_chat/status"
    name = "api:vesselstack_boat_chat:status"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        if _user_id(request) is None:
            return _error(403)
        mode, _, _ = await _access_mode(request.app[KEY_HASS])
        if mode is None:
            return _error(502)
        return web.json_response({"mode": mode}, headers={"Cache-Control": "no-store"})


class BoatChatSignInView(HomeAssistantView):
    """Easy mode only: exchange the boat code once for an access-role device token."""

    url = "/api/vesselstack_boat_chat/signin"
    name = "api:vesselstack_boat_chat:signin"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        user_id = _user_id(request)
        if user_id is None:
            return _error(403)
        payload, failed = await _read_payload(request)
        if failed is not None:
            return failed
        code = payload.get("code")
        if not isinstance(code, str) or not code.strip() or len(code) > MAX_TOKEN_LENGTH:
            return _error(400)

        lock = _user_lock(hass, user_id)
        if lock.locked():
            return _error(429, "busy")
        async with lock:
            mode, status, body = await _access_mode(hass)
            if mode is None:
                return _error(502)
            if mode != "easy":
                return _error(409, "not_easy")
            if status != 200:
                return _error(503)
            if body.get("passphrase_set") is False:
                return _error(409, "no_code")
            if not _reserve_attempt(hass, user_id):
                return _error(429, "tries")
            user_name = getattr(request.get(KEY_HASS_USER), "name", None)
            label = f"Home Assistant: {user_name}" if isinstance(user_name, str) and user_name else "Home Assistant"
            try:
                status, body = await _upstream(
                    hass,
                    "POST",
                    "/api/auth/login",
                    payload={"passphrase": code, "remember": True, "label": label},
                )
            except aiohttp.ClientConnectorError:
                _release_attempt(hass, user_id)
                return _error(502)
            except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
                return _error(502)  # Boat Chat may have counted it, so keep the count.
            if status == 401:
                return _error(403, "rejected")
            _release_attempt(hass, user_id)
            if status == 429:
                return _error(429, "wait")  # Boat Chat's own backoff, not this user's limit
            if status == 409:
                return _error(409, "device_limit")
            token = body.get("device_token")
            if (
                status != 200
                or body.get("role") != "access"
                or not isinstance(token, str)
                or not DEVICE_TOKEN_RE.fullmatch(token)
            ):
                return _error(502)
            return web.json_response({"device_token": token}, headers={"Cache-Control": "no-store"})


class BoatChatSignOutView(HomeAssistantView):
    """Revoke the caller's own device token."""

    url = "/api/vesselstack_boat_chat/signout"
    name = "api:vesselstack_boat_chat:signout"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        if _user_id(request) is None:
            return _error(403)
        device = request.headers.get(DEVICE_HEADER, "")
        if not DEVICE_TOKEN_RE.fullmatch(device):
            return _error(403)
        try:
            status, _ = await _upstream(
                request.app[KEY_HASS], "POST", "/api/auth/logout", payload={}, device=device
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
            return _error(502)
        if status not in (200, 401):
            return _error(502)
        return web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})


VIEWS = (BoatChatView, BoatChatStatusView, BoatChatSignInView, BoatChatSignOutView)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register the authenticated API and Boat Chat sidebar panel."""
    if any(_route_exists(hass, view.url) for view in VIEWS) or _route_exists(
        hass, "/vesselstack_boat_chat/panel.js"
    ) or _panel_exists(hass, "boat-chat"):
        return False
    domain_config = config.get(DOMAIN) or {}
    port = domain_config.get(CONF_PORT, DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return False
    hass.data.setdefault(DOMAIN, {})[CONF_PORT] = port
    hass.data[DOMAIN].setdefault(CONCURRENCY, {})
    for view in VIEWS:
        hass.http.register_view(view)
    panel_path = Path(__file__).with_name("panel.js")
    await hass.http.async_register_static_paths(
        [StaticPathConfig("/vesselstack_boat_chat/panel.js", str(panel_path), False)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="boat-chat",
        webcomponent_name="vesselstack-boat-chat",
        sidebar_title="Boat Chat",
        sidebar_icon="mdi:chat-outline",
        module_url="/vesselstack_boat_chat/panel.js?v=0.22.0",
        embed_iframe=False,
    )
    return True
