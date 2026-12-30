"""Authenticated Home Assistant panel and proxy for VesselStack Boat Chat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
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


def _error(status: int) -> web.Response:
    return web.json_response(
        {"error": "Boat Chat unavailable"},
        status=status,
        headers={"Cache-Control": "no-store"},
    )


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
        user = request.get(KEY_HASS_USER)
        user_id = getattr(user, "id", None)
        if not isinstance(user_id, str) or not user_id:
            return _error(403)

        supplied_token = request.headers.get(TOKEN_HEADER, "")
        if (
            not supplied_token.strip()
            or len(supplied_token) > MAX_TOKEN_LENGTH
            or any(ord(char) < 0x20 or ord(char) > 0x7E for char in supplied_token)
        ):
            return _error(403)

        try:
            if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
                return _error(413)
            chunks: list[bytes] = []
            body_size = 0
            while True:
                chunk = await request.content.read(64 * 1024)
                if not chunk:
                    break
                body_size += len(chunk)
                if body_size > MAX_BODY_BYTES:
                    return _error(413)
                chunks.append(chunk)
            raw_body = b"".join(chunks)
            if len(raw_body) > MAX_BODY_BYTES:
                return _error(413)
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, TypeError, ValueError, web.HTTPException):
            return _error(400)
        if not isinstance(payload, dict):
            return _error(400)

        message = payload.get("message")
        if not isinstance(message, str) or not 1 <= len(message) <= MAX_MESSAGE_LENGTH or not message.strip():
            return _error(400)
        nonce = payload.get("conversation")
        if nonce is not None and (not isinstance(nonce, str) or not NONCE_RE.fullmatch(nonce)):
            return _error(400)

        session_id = None
        if nonce is not None:
            session_id = hashlib.sha256(f"{user_id}:{nonce}".encode()).hexdigest()
        locks = hass.data[DOMAIN].setdefault(CONCURRENCY, {})
        lock = locks.setdefault(user_id, asyncio.Lock())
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
                        headers={"Origin": f"http://{UPSTREAM_HOST}:{port}", TOKEN_HEADER: supplied_token},
                        allow_redirects=False,
                    ) as response:
                        if response.status == 401:
                            return _error(403)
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


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register the authenticated API and Boat Chat sidebar panel."""
    if _route_exists(hass, BoatChatView.url) or _route_exists(
        hass, "/vesselstack_boat_chat/panel.js"
    ) or _panel_exists(hass, "boat-chat"):
        return False
    domain_config = config.get(DOMAIN) or {}
    port = domain_config.get(CONF_PORT, DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return False
    hass.data.setdefault(DOMAIN, {})[CONF_PORT] = port
    hass.data[DOMAIN].setdefault(CONCURRENCY, {})
    hass.http.register_view(BoatChatView)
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
        module_url="/vesselstack_boat_chat/panel.js?v=0.21.2",
        embed_iframe=False,
    )
    return True
