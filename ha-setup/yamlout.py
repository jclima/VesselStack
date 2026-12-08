"""A small block-YAML emitter for the Home Assistant files `vesselstackctl ha-setup` generates.

Only what those files need: mappings, sequences, scalars and the two tags Home Assistant adds
(``!secret`` and ``!include_dir_named``). Every string is written as a JSON double-quoted scalar, which
is also a valid YAML double-quoted scalar, so no value can change the structure of the file.
"""
from __future__ import annotations

import json
import re

_PLAIN_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
# YAML 1.1 words that a plain key would be read as a boolean or null.
_RESERVED_KEYS = frozenset({"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"})


class Tag:
    """A tagged scalar such as ``!secret name`` (the value is a plain, restricted word or path)."""

    _NAME = re.compile(r"^[a-z_]+$")
    _VALUE = re.compile(r"^[A-Za-z0-9_./-]+$")

    def __init__(self, name: str, value: str):
        if not self._NAME.match(name) or not self._VALUE.match(value):
            raise ValueError(f"unsafe YAML tag {name!r} {value!r}")
        self.name = name
        self.value = value

    def __repr__(self) -> str:
        return f"!{self.name} {self.value}"


_ESCAPE = re.compile("[\x7f-\x9f\u2028\u2029\ufffe\uffff]")


def quote(text: str) -> str:
    """JSON double-quoted scalar; DEL, C1 controls, line-break and non-character code points are escaped."""
    for char in text:
        if ord(char) > 0xFFFF:
            raise ValueError("characters outside the Basic Multilingual Plane are not supported")
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError("unpaired surrogate")
    out = json.dumps(text, ensure_ascii=False)
    return _ESCAPE.sub(lambda m: "\\u%04x" % ord(m.group()), out)


def _key(key) -> str:
    if not isinstance(key, str):
        raise TypeError(f"mapping keys must be strings, got {key!r}")
    if _PLAIN_KEY.match(key) and key.lower() not in _RESERVED_KEYS:
        return key
    return quote(key)


def _scalar(value) -> str:
    if isinstance(value, Tag):
        return repr(value)
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite number")
        text = repr(value)
        if "e" in text and "." not in text:   # YAML 1.1 (PyYAML) reads 1e-05 as a string; 1.0e-05 is a float
            text = text.replace("e", ".0e", 1)
        return text
    if isinstance(value, str):
        return quote(value)
    raise TypeError(f"cannot emit {type(value).__name__}")


def _nonempty(value) -> bool:
    return isinstance(value, (dict, list, tuple)) and bool(value)


def _empty_or_scalar(value) -> str:
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, (list, tuple)):
        return "[]"
    return _scalar(value)


def _lines(value, indent: int) -> list:
    pad = "  " * indent
    if isinstance(value, dict) and value:
        out = []
        for key, item in value.items():
            if _nonempty(item):
                out.append(f"{pad}{_key(key)}:")
                out.extend(_lines(item, indent + 1))
            else:
                out.append(f"{pad}{_key(key)}: {_empty_or_scalar(item)}")
        return out
    if isinstance(value, (list, tuple)) and value:
        out = []
        for item in value:
            if _nonempty(item):
                inner = _lines(item, indent + 1)
                out.append(f"{pad}- {inner[0].lstrip()}")
                out.extend(inner[1:])
            else:
                out.append(f"{pad}- {_empty_or_scalar(item)}")
        return out
    return [f"{pad}{_empty_or_scalar(value)}"]


def dump(value, header: str = "") -> str:
    """Block YAML text for ``value``; ``header`` (comment lines, no trailing newline) goes first."""
    text = "\n".join(_lines(value, 0)) + "\n"
    if header:
        lines = header.splitlines()
        if any(not line.startswith("#") for line in lines):
            raise ValueError("header lines must be YAML comments")
        text = "\n".join(lines) + "\n" + text
    return text
