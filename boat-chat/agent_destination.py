"""Where boat lookups send data, as one string the owner can agree to.

Boat Chat and the Control Panel both load this file, so they cannot disagree. Stdlib only, no I/O.
"""
from __future__ import annotations

import urllib.parse
from typing import Callable

SETTING = "BOAT_CHAT_AGENT_DESTINATION"
CONFIRM = "confirm"  # a client may only ask to agree; the server works out what is agreed
# 2026-12-23: xAI's API reference says "The API is served at https://api.grok.com".
FIXED_BASE_URLS = {"anthropic": "https://api.anthropic.com/v1", "openai": "https://api.openai.com/v1",
                   "xai": "https://api.grok.com/v1", "openrouter": "https://openrouter.ai/api/v1",
                   "vercel": "https://ai-gateway.vercel.sh/v1"}
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


def ollama_cloud_model(model: object) -> bool:
    """True for a model the local Ollama only relays to its hosted service ("name:120b-cloud", "name:cloud")."""
    name = str(model or "").strip().lower().rsplit("/", 1)[-1]
    return name.rsplit(":", 1)[-1].endswith("cloud")


def normalise_url(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urllib.parse.urlsplit(text)
        host, port = (parsed.hostname or "").rstrip("."), parsed.port
    except ValueError:
        return ""
    if not host or parsed.username or parsed.password:
        return ""
    scheme = parsed.scheme.lower()
    host = "127.0.0.1" if host == "localhost" else host
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443}.get(scheme):
        host = f"{host}:{port}"
    return f"{scheme}://{host}{parsed.path.rstrip('/')}"


def destination(provider: object, get: Callable[[str], object], model: object = None) -> str:
    """"provider address" for a provider that can use lookups, else "".  get reads one saved setting."""
    name = str(provider or "").strip().lower()
    if name in FIXED_BASE_URLS:
        return f"{name} {FIXED_BASE_URLS[name]}"
    if name == "openai_compatible":
        url = normalise_url(get("BOAT_CHAT_BASE_URL"))
        return f"{name} {url}" if url else ""
    if name == "ollama":
        url = normalise_url(get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL)
        label = "ollama-cloud" if ollama_cloud_model(model) else "ollama"
        return f"{label} {url}/v1" if url else ""
    return ""
