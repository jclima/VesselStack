"""Ready-made choices for Control Panel settings that used to be blank text boxes.

Data only. Nothing here changes what is stored: every option value is the exact string
that already goes into the env file, and common/config_registry.py (and the installer)
still validate it. The Control Panel merges these entries into its field list; the
browser shows a picker whose last entry is "Other", which reveals the original text input.

Entry keys:
  options      list of {"value", "label"}. A value of "" means "left empty".
  allow_other  show the "Other" entry so any valid value can still be typed.
  other_label  wording for the "Other" entry (default "Other…").
  control      "bind" shows the two-choice address radios instead of a picker.
  options_from / options_by  options that depend on another setting (the provider).
"""

from __future__ import annotations

from typing import Any


def _options(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"value": value, "label": label} for value, label in pairs]


# Keep this equal to STATIC_MODEL_SUGGESTIONS in boat-chat/app.py. A test asserts it.
MODEL_SUGGESTIONS: dict[str, list[str]] = {
    "codex_cli": ["gpt-5.4-mini", "gpt-5.4", "gpt-5.5-mini", "gpt-5.5"],
    "claude_cli": ["haiku", "sonnet", "opus"],
    "openai": ["gpt-5.5", "gpt-5.5-mini", "gpt-5.4", "gpt-5.4-mini", "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna"],
    "vercel": ["alibaba/qwen3.5-flash", "openai/gpt-5.5-mini", "anthropic/claude-haiku-4-5", "google/gemini-2.5-flash",
               "anthropic/claude-opus-5.6", "anthropic/claude-sonnet-5.6", "anthropic/claude-haiku-5.5", "openai/gpt-6.1-terra",
               "spacexai/grok-4.7", "zai/glm-5.4", "openai/gpt-6-luna", "alibaba/qwen4-35b-a3b"],
    "anthropic": ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"],
    "xai": ["grok-4.7"],
    "openrouter": ["anthropic/claude-sonnet-5.6", "anthropic/claude-opus-5.6", "anthropic/claude-haiku-5.5", "openai/gpt-6.1-terra",
                   "x-ai/grok-4.7", "google/gemini-helium", "openai/gpt-6-luna", "qwen/qwen4-35b-a3b"],
    "google": ["gemini-2.5-flash", "gemini-2.5-pro"],
    "bedrock": [],
    "openai_compatible": [],
    "local": [],
}

MODEL_OPTIONS_BY_PROVIDER: dict[str, list[dict[str, str]]] = {
    provider: _options(*[(name, name) for name in names])
    for provider, names in MODEL_SUGGESTIONS.items() if names
}

# One list for the setup wizard (wizard/app.js, BOAT_TYPES) and Settings. A test keeps them equal.
BOAT_TYPES = (
    "Sailing yacht", "Motor vessel", "Motor yacht", "Catamaran", "Power catamaran", "Trimaran", "Trawler",
    "Sportfisher", "Fishing boat", "Narrowboat", "Houseboat", "RIB", "Workboat",
)

AWS_REGIONS = (
    ("us-east-1", "US East (N. Virginia), us-east-1"),
    ("us-east-2", "US East (Ohio), us-east-2"),
    ("us-west-2", "US West (Oregon), us-west-2"),
    ("ca-central-1", "Canada (Central), ca-central-1"),
    ("eu-west-1", "Europe (Ireland), eu-west-1"),
    ("eu-west-2", "Europe (London), eu-west-2"),
    ("eu-west-3", "Europe (Paris), eu-west-3"),
    ("eu-central-1", "Europe (Frankfurt), eu-central-1"),
    ("eu-north-1", "Europe (Stockholm), eu-north-1"),
    ("ap-south-1", "Asia Pacific (Mumbai), ap-south-1"),
    ("ap-southeast-1", "Asia Pacific (Singapore), ap-southeast-1"),
    ("ap-southeast-2", "Asia Pacific (Sydney), ap-southeast-2"),
    ("ap-northeast-1", "Asia Pacific (Tokyo), ap-northeast-1"),
    ("sa-east-1", "South America (Sao Paulo), sa-east-1"),
)

# blank_means is what an empty saved value does today (the registry default).
# The Control Panel's own address (CONTROL_PANEL_HOST) is deliberately not here: one tap must never expose the
# privileged panel or lock out an owner connected over the network, so it stays a plain text field with its own help.
_BIND = {
    "control": "bind",
    "options": _options(("127.0.0.1", "This computer only"), ("0.0.0.0", "Devices on the boat network")),
}

# Retention windows use the installer's own duration syntax: whole hours, days or weeks.
# "0" keeps raw data forever (INFLUXDB_RAW_RETENTION only). 365d is one year.
FIELD_CHOICES: dict[str, dict[str, Any]] = {
    "BOAT_TYPE": {"options": _options(*[(name, name) for name in BOAT_TYPES]), "allow_other": True, "other_label": "Other…"},
    "VESSELSTACK_DATA_BIND_ADDRESS": {**_BIND, "blank_means": "127.0.0.1"},
    "HOMEASSISTANT_BIND_ADDRESS": {**_BIND, "blank_means": "0.0.0.0"},
    "BOAT_CHAT_HOST": {**_BIND, "blank_means": "0.0.0.0"},
    "NODERED_BIND_ADDRESS": {**_BIND, "blank_means": "127.0.0.1"},
    "BOAT_CHAT_MODEL": {"options": [], "options_from": "BOAT_CHAT_PROVIDER", "options_by": MODEL_OPTIONS_BY_PROVIDER, "allow_other": True,
                        "empty_label": "Provider default", "other_label": "Custom…"},
    "BOAT_CHAT_FALLBACK_MODEL": {"options": [], "options_from": "BOAT_CHAT_FALLBACK_PROVIDER", "options_by": MODEL_OPTIONS_BY_PROVIDER, "allow_other": True,
                                 "empty_label": "Provider default", "other_label": "Custom…"},
    "OLLAMA_HOST": {"options": _options(("http://127.0.0.1:11434", "This boat computer")), "allow_other": True, "other_label": "Another computer…"},
    "AWS_REGION": {"options": _options(*AWS_REGIONS), "allow_other": True, "other_label": "Other region…"},
    "ALERT_BATTERY_LOW_V": {"options": _options(
        ("", "Off (no battery alert)"),
        ("12.0", "12 V bank: below 12.0 V"), ("11.8", "12 V bank: below 11.8 V"), ("11.5", "12 V bank: below 11.5 V"),
        ("24.0", "24 V bank: below 24.0 V"), ("23.6", "24 V bank: below 23.6 V"), ("23.0", "24 V bank: below 23.0 V"),
        ("48.0", "48 V bank: below 48.0 V"), ("47.2", "48 V bank: below 47.2 V"), ("46.0", "48 V bank: below 46.0 V"),
    ), "allow_other": True, "other_label": "Other voltage…"},
    "ALERT_REPEAT_MINUTES": {"options": _options(
        ("15", "Every 15 minutes"), ("30", "Every 30 minutes"), ("60", "Every hour"), ("120", "Every 2 hours"),
        ("360", "Every 6 hours"), ("1440", "Once a day"),
    ), "blank_means": "60", "allow_other": True, "other_label": "Other (minutes)…"},
    "ALERT_STALE_DATA_MINUTES": {"options": _options(
        ("5", "5 minutes"), ("15", "15 minutes"), ("30", "30 minutes"), ("60", "1 hour"),
    ), "blank_means": "15", "allow_other": True, "other_label": "Other (minutes)…"},
    "SIGNALK_VERSION": {"options": _options(("", "Follow the release (recommended)")), "allow_other": True, "other_label": "Keep a specific version…"},
    "AIS_IMAGE": {"options": _options(("", "Follow the release (recommended)")), "allow_other": True, "other_label": "Keep a specific version…"},
    "SOCKETCAN_BITRATE": {"options": _options(("250000", "NMEA 2000 (250000)")), "allow_other": True, "other_label": "Other speed…"},
    "INFLUXDB_RAW_RETENTION": {"options": _options(
        ("", "Keep as installed (30 days on new installs)"), ("7d", "7 days"), ("30d", "30 days"), ("90d", "90 days"),
        ("365d", "1 year"), ("0", "Forever"),
    ), "allow_other": True, "other_label": "Other length…"},
    "PROMETHEUS_RETENTION": {"options": _options(("7d", "7 days"), ("30d", "30 days"), ("90d", "90 days"), ("365d", "1 year")),
                             "blank_means": "30d", "allow_other": True, "other_label": "Other length…"},
    "VESSELSTACK_JOURNAL_MAX_USE": {"options": _options(
        ("100M", "100 MB"), ("200M", "200 MB (default)"), ("500M", "500 MB"), ("1G", "1 GB"), ("off", "Off (leave system log settings alone)"),
    ), "blank_means": "200M", "allow_other": True, "other_label": "Other size…"},
    # No blank_means for the two addresses below: the panel's own readers treat a blank address as "not configured",
    # so the picker must not show an address as chosen when nothing is saved.
    "HOME_ASSISTANT_URL": {"options": _options(("http://127.0.0.1:8123", "Home Assistant on this boat computer")),
                           "allow_other": True, "other_label": "Another address…"},
    # Discovered lists are added at run time by control-panel/discovery.py; these presets are what shows when nothing is found.
    "VESSELSTACK_UNTRUSTED_INTERFACE": {"options": _options(("wlan0", "Wi-Fi (wlan0)")), "blank_means": "wlan0", "allow_other": True, "other_label": "Another connection…"},
    "SOCKETCAN_INTERFACE": {"options": _options(("can0", "NMEA 2000 adapter (can0)")), "blank_means": "can0", "allow_other": True, "other_label": "Another adapter…"},
    "AIS_DEVICE": {"options": _options(("/dev/bus/usb", "Any USB receiver (recommended)")), "blank_means": "/dev/bus/usb", "allow_other": True, "other_label": "A specific device…"},
    "SIGNALK_URL": {"options": _options(("http://127.0.0.1:3000", "Signal K on this boat computer")),
                    "allow_other": True, "other_label": "Another address…"},
    "ALERT_BILGE_ENTITY": {"options": [], "allow_other": True, "empty_label": "Off (no alert)", "other_label": "Type an entity name…"},
    "ALERT_SHORE_POWER_ENTITY": {"options": [], "allow_other": True, "empty_label": "Off (no alert)", "other_label": "Type an entity name…"},
}
