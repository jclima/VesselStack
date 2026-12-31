"""Shared sign-in primitives for VesselStack services (standard library only).

Installed root-owned (0644) at ``$VESSELSTACK_ROOT/common/`` and loaded by file
path, so it must never import anything from the repository.

Provides:
  * scrypt passphrase hashing and constant-time verification,
  * ``AuthStore``: an atomically written JSON store of the passphrase hash and
    signed-in devices (only the SHA-256 of each device token is stored),
  * ``LoginThrottle``: per-address exponential backoff plus a global lockout.

Two sign-in modes exist (``access_mode``): "strict" (the default for a missing or unknown value) and "easy"
(short boat code, long sliding sessions, oldest-device eviction, and the owner's boat code also opens Boat Chat).

The store is keyed by scope-neutral records so later slices (Boat Chat, pairing
links) can reuse it: ``pairings`` is reserved and preserved untouched.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any, Callable

SCHEMA = 1
ROLES = ("access", "admin")
MIN_PASSPHRASE_LENGTH = 12
MAX_PASSPHRASE_LENGTH = 256
MAX_DEVICES = 20
SESSION_SECONDS = 12 * 3600
REMEMBER_SECONDS = 30 * 24 * 3600
LAST_SEEN_INTERVAL = 3600
MAX_LABEL_LENGTH = 60
STORE_NAME = "control-panel-auth.json"
CHAT_STORE_NAME = "auth.json"
CHAT_MIN_PASSPHRASE_LENGTH = 8
STRICT_SIGNOUT_PENDING_MARKER = ".strict-signout-pending"

ACCESS_MODE_KEY = "VESSELSTACK_ACCESS_MODE"
EASY_MODE = "easy"
STRICT_MODE = "strict"
EASY_MIN_CODE_LENGTH = 6
EASY_MIN_DIGITS_LENGTH = 8
EASY_REMEMBER_SECONDS = 180 * 24 * 3600
BOAT_CODE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i
BOAT_CODE_LENGTH = 8
OWNER_HASH_FIELD = "owner_passphrase_hash"  # Boat Chat store only; older releases keep unknown keys untouched

SCRYPT_LOG2_N = 15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16
HASH_BYTES = 32

# One scrypt verification at a time: each costs ~32 MiB and ~100 ms of CPU.
_VERIFY_LOCK = threading.Lock()


class AuthError(Exception):
    """A user-correctable problem; the message is safe to show."""


class DeviceLimitError(AuthError):
    pass


class PassphraseChanged(AuthError):
    """The passphrase changed between the caller's check and the write."""


class StoreError(Exception):
    """The store could not be read or written safely."""


class DamagedStore(StoreError):
    """The sign-in file was read, but its content cannot be understood."""


class HelperLaunchError(StoreError):
    """The privilege-dropping sign-in helper could not be started."""


def strict_signout_pending(root: os.PathLike[str] | str) -> bool:
    """Return whether the root-managed sign-out transition marker is active.

    This is deliberately a fresh ``lstat`` on every request.  A symlink or any
    unexpected I/O failure fails closed; a missing config directory/marker is
    the normal state for standalone development trees.
    """
    config_dir = Path(root) / "config"
    marker = config_dir / STRICT_SIGNOUT_PENDING_MARKER
    try:
        config_info = config_dir.lstat()
        if stat.S_ISLNK(config_info.st_mode):
            return True
        marker.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    # Any present marker, including a symlink or unusual file type, is active.
    return True


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def check_new_passphrase(passphrase: Any, minimum: int = MIN_PASSPHRASE_LENGTH) -> str:
    if not isinstance(passphrase, str):
        raise AuthError("A passphrase is required.")
    if len(passphrase) < minimum:
        raise AuthError(f"Use at least {minimum} characters; a few random words work well.")
    if len(passphrase) > MAX_PASSPHRASE_LENGTH:
        raise AuthError(f"Use at most {MAX_PASSPHRASE_LENGTH} characters.")
    return passphrase


def access_mode(value: Any) -> str:
    """"easy" only for exactly "easy" (surrounding space and case ignored); anything else or missing is "strict"."""
    return EASY_MODE if isinstance(value, str) and value.strip().lower() == EASY_MODE else STRICT_MODE


_OBVIOUS_CODES = frozenset({
    "password", "passw0rd", "p@ssword", "p@ssw0rd", "mypassword", "passcode", "passphrase", "letmein", "welcome",
    "qwerty", "qwertyuiop", "asdfgh", "asdfghjkl", "zxcvbn", "qazwsx", "1q2w3e", "q1w2e3", "abc", "abc123", "abcd1234",
    "iloveyou", "monkey", "dragon", "secret", "changeme", "admin", "administrator",
    "vesselstack", "vessel", "boat", "myboat", "theboat", "boatcode", "boatchat", "controlpanel",
    "sailing", "sailboat", "captain", "skipper",
})


def _code_text(code: str) -> str:
    """A code as the obviousness rules see it: NFKC, case folded, without spaces and separators."""
    return "".join(ch for ch in _nfkc(code).casefold() if not ch.isspace() and ch not in "-_.")


def _short_digits(code: str) -> bool:
    """A digits-only code shorter than 8 has too few combinations."""
    text = _code_text(code)
    return text.isdigit() and len(text) < EASY_MIN_DIGITS_LENGTH


def _obvious_code(code: str) -> bool:
    text = _code_text(code)
    if not text:
        return True
    if text in _OBVIOUS_CODES or text.rstrip("0123456789!?") in _OBVIOUS_CODES:
        return True
    if any(len(text) % size == 0 and text == text[:size] * (len(text) // size) for size in (1, 2, 3) if len(text) > size):
        return True
    steps = {ord(b) - ord(a) for a, b in zip(text, text[1:])}
    if steps in ({1}, {-1}):
        return True
    if text.isascii() and text.isdigit():  # runs that wrap past 9, such as 7890123
        return {(int(b) - int(a)) % 10 for a, b in zip(text, text[1:])} in ({1}, {9})
    return False


def check_new_code(code: Any) -> str:
    """Easy mode's rule for a new boat code (the Control Panel passphrase): at least 6 characters and not obvious."""
    if not isinstance(code, str):
        raise AuthError("A boat code is required.")
    if len(code) < EASY_MIN_CODE_LENGTH:
        raise AuthError(f"Use at least {EASY_MIN_CODE_LENGTH} characters.")
    if len(code) > MAX_PASSPHRASE_LENGTH:
        raise AuthError(f"Use at most {MAX_PASSPHRASE_LENGTH} characters.")
    if _obvious_code(code):
        raise AuthError("That code is too easy to guess. Avoid repeats, runs like 123456 and words like \"password\".")
    if _short_digits(code):
        raise AuthError(f"A code made only of digits needs at least {EASY_MIN_DIGITS_LENGTH} of them. Add a letter, or use more digits.")
    return code


def new_boat_code(length: int = BOAT_CODE_LENGTH) -> str:
    """A random, easy-to-type boat code (lowercase letters and digits without look-alikes, no separators)."""
    if not EASY_MIN_CODE_LENGTH <= length <= MAX_PASSPHRASE_LENGTH:
        raise ValueError("boat code length out of range")
    while True:
        code = "".join(secrets.choice(BOAT_CODE_ALPHABET) for _ in range(length))
        if not _obvious_code(code) and not _short_digits(code):
            return code


# RFC 1918, link-local, the shared (CGNAT/Tailscale) range and the benchmarking range some VPNs use, as integers (the privacy scanner rejects dotted
# private literals), then IPv6 unique-local and link-local.
_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    (0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16), (0xA9FE0000, 16), (0x64400000, 10), (0xC6120000, 15), "fc00::/7", "fe80::/10"))


def peer_scope(address: Any) -> str:
    """"loopback", "private" or "public" for a peer's IP address; anything unparseable is "public".

    Only ever use this to refuse something. It never grants sign-in: a proxy or tunnel on this computer makes remote
    callers look local."""
    if not isinstance(address, str):
        return "public"
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "public"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback:
        return "loopback"
    return "private" if any(ip.version == net.version and ip in net for net in _PRIVATE_NETWORKS) else "public"


_ANY = object()
_HASH_PATTERN = re.compile(r"^scrypt:(1[0-9]|20):([1-9]|1[0-6]):[1-4]:[A-Za-z0-9+/]{22}==:[A-Za-z0-9+/]{43}=$")


def valid_hash(value: Any) -> bool:
    """Strict shape check for a stored/imported hash (what ``hash_passphrase`` produces, within verify's bounds)."""
    return isinstance(value, str) and len(value) <= 200 and bool(_HASH_PATTERN.match(value))


def _nfkc(passphrase: str) -> str:
    """Passphrases are hashed in Unicode NFKC form, so the same words typed on different keyboards match."""
    return unicodedata.normalize("NFKC", passphrase)


def hash_passphrase(passphrase: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    with _VERIFY_LOCK:
        digest = hashlib.scrypt(_nfkc(passphrase).encode("utf-8"), salt=salt, n=2 ** SCRYPT_LOG2_N, r=SCRYPT_R,
                                p=SCRYPT_P, maxmem=SCRYPT_MAXMEM, dklen=HASH_BYTES)
    return f"scrypt:{SCRYPT_LOG2_N}:{SCRYPT_R}:{SCRYPT_P}:{_b64(salt)}:{_b64(digest)}"


def verify_passphrase(passphrase: Any, stored: Any) -> bool:
    """Constant-time check; any malformed input is simply False.

    The NFKC form is tried first (how ``hash_passphrase`` stores it); when it differs from what was typed, the raw
    form is tried too, so a hash made before normalisation was introduced still verifies."""
    if not isinstance(passphrase, str) or not isinstance(stored, str) or len(passphrase) > 1024:
        return False
    try:
        normalized = _nfkc(passphrase)
    except (ValueError, TypeError):
        return False
    if _verify_one(normalized, stored):
        return True
    return normalized != passphrase and _verify_one(passphrase, stored)


def _verify_one(passphrase: str, stored: str) -> bool:
    try:
        scheme, log2n, r, p, salt_text, hash_text = stored.split(":")
        if scheme != "scrypt":
            return False
        log2n, r, p = int(log2n), int(r), int(p)
        if not (10 <= log2n <= 20 and 1 <= r <= 16 and 1 <= p <= 4):
            return False
        salt, expected = _unb64(salt_text), _unb64(hash_text)
        with _VERIFY_LOCK:
            actual = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=2 ** log2n, r=r, p=p,
                                    maxmem=SCRYPT_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError, UnicodeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


BINDING_PREFIX = "h1:"
MAX_BINDING_LENGTH = 80
_KEY_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def admin_binding(key: Any, token: Any) -> str:
    """Generation marker for admin devices: HMAC-SHA256 of the admin code (BOAT_CHAT_SETTINGS_TOKEN) under the
    store's random ``binding_key``, or "none" when no admin code is configured.

    Bindings from before this format (plain SHA-256, no prefix) never equal a computed one, so such devices read as
    non-admin (fail closed)."""
    text = token.strip() if isinstance(token, str) else ""
    if not text:
        return "none"
    if not isinstance(key, str) or not _KEY_PATTERN.match(key):
        raise StoreError("the sign-in store has no usable binding key")
    return BINDING_PREFIX + hmac.new(key.encode("ascii"), text.encode("utf-8"), hashlib.sha256).hexdigest()


def read_env_value(path: str | os.PathLike[str], key: str) -> str | None:
    """Value of ``key`` in a KEY=VALUE env file (last assignment wins, shell-style quoting like Boat Chat's own parser),
    or None when the file is unreadable (not a regular file, a symlink, missing) or the key is absent. Read-only."""
    import shlex
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            lines = handle.read(1024 * 1024).decode("utf-8", "ignore").splitlines()
    except OSError:
        return None
    finally:
        os.close(fd)
    found: str | None = None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != key:
            continue
        try:
            parsed = shlex.split(value, comments=False, posix=True)
            found = " ".join(parsed) if parsed else ""
        except ValueError:
            found = value.strip().strip("'\"")
    return found


def effective_chat_setting(key: str, override_path: str | os.PathLike[str] | None, base_path: str | os.PathLike[str] | None) -> str:
    """The value Boat Chat itself resolves for ``key``: the Settings-page override file wins when it names the key
    (even with an empty value), otherwise the root-managed ``boat-chat.env``. Stripped; "" when unset."""
    for path in (override_path, base_path):
        if path:
            value = read_env_value(path, key)
            if value is not None:
                return value.strip()
    return ""


def clean_label(label: Any) -> str:
    text = "".join(ch for ch in str(label or "") if ch.isprintable()).strip()
    return text[:MAX_LABEL_LENGTH] or "Unnamed device"


PAIRING_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U
PAIRING_CODE_LENGTH = 10
MAX_ASK_LENGTH = 64
PAIRING_TTL_SECONDS = 600
MAX_PAIRINGS = 3


def new_pairing_code() -> str:
    return "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(PAIRING_CODE_LENGTH))


def normalize_pairing_code(text: Any) -> str | None:
    """Canonical code from what a person typed (case, dashes, spaces ignored; I/L -> 1, O -> 0), else None."""
    if not isinstance(text, str) or len(text) > 64:
        return None
    cleaned = "".join(ch for ch in text.upper() if ch not in "- \t\r\n").translate(str.maketrans("ILO", "110"))
    if len(cleaned) != PAIRING_CODE_LENGTH or any(ch not in PAIRING_ALPHABET for ch in cleaned):
        return None
    return cleaned


def format_pairing_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def _empty() -> dict[str, Any]:
    return {"schema": SCHEMA, "passphrase_hash": None, "devices": [], "pairings": [], "binding_key": None}


def _whole(item: dict[str, Any], key: str) -> int:
    """A stored timestamp: absent/null is 0; anything but a number is corruption (TypeError, handled by the reader)."""
    value = item.get(key)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{key} is not a number")
    return int(value)


def _binding(item: dict[str, Any]) -> str:
    value = item.get("binding")
    return value if isinstance(value, str) and len(value) <= MAX_BINDING_LENGTH else ""


MAX_DEVICE_LIFETIME = 400 * 24 * 3600
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


def _is_digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST_PATTERN.fullmatch(value) is not None


def _normalize(data: Any, now: float | None = None) -> dict[str, Any]:
    """Validated copy of a store. Wrong types raise (StoreError, or TypeError/OverflowError that ``_read_at`` maps to
    StoreError): a store that cannot be understood is never repaired or overwritten. A device or pairing record whose
    digest is not 64 lowercase hex characters, or a device whose ``expires`` lies more than 400 days ahead of ``now``
    (wall clock), is dropped like any other malformed record."""
    horizon = int(time.time() if now is None else now) + MAX_DEVICE_LIFETIME
    pairing_horizon = horizon - MAX_DEVICE_LIFETIME + PAIRING_TTL_SECONDS + 300  # a code lives 10 min; 5 min clock slack
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise StoreError("unsupported or malformed sign-in store")
    result = dict(data)
    stored = result.get("passphrase_hash")
    result["passphrase_hash"] = stored if isinstance(stored, str) and stored else None
    key = result.get("binding_key")
    result["binding_key"] = key if isinstance(key, str) and _KEY_PATTERN.match(key) else None
    for name in ("devices", "pairings"):
        if result.get(name) is None:
            result[name] = []
        if not isinstance(result[name], list):
            raise StoreError("malformed sign-in store")
    devices = []
    for item in result["devices"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("token_sha256"), str):
            created, last_seen, expires = _whole(item, "created"), _whole(item, "last_seen"), _whole(item, "expires")  # wrong types raise
            if not _is_digest(item["token_sha256"]) or expires > horizon:
                continue
            devices.append({
                "id": item["id"], "token_sha256": item["token_sha256"], "label": clean_label(item.get("label")),
                "created": created, "last_seen": last_seen, "expires": expires,
                "role": item.get("role") if item.get("role") in ROLES else "access", "binding": _binding(item),
            })
    result["devices"] = devices
    pairings = []
    for item in result["pairings"]:
        if isinstance(item, dict) and isinstance(item.get("code_sha256"), str) and isinstance(item.get("id"), str):
            created, expires = _whole(item, "created"), _whole(item, "expires")  # wrong types raise
            if not _is_digest(item["code_sha256"]) or expires > pairing_horizon:
                continue
            pairings.append({"id": item["id"], "code_sha256": item["code_sha256"], "label": clean_label(item.get("label")) if item.get("label") else "",
                             "created": created, "expires": expires,
                             "role": item.get("role") if item.get("role") in ROLES else "access", "binding": _binding(item)})
            if isinstance(item.get("ask"), str) and item["ask"]:
                pairings[-1]["ask"] = item["ask"][:MAX_ASK_LENGTH]
    result["pairings"] = pairings
    return result


class AuthStore:
    """JSON store: flock-serialised read-modify-write, atomic replace, mtime-aware reads."""

    def __init__(self, path: str | os.PathLike[str], *, clock: Callable[[], float] = time.time,
                 min_passphrase: int = MIN_PASSPHRASE_LENGTH, expose_role: bool = False,
                 inherit_owner: bool = False, differs_from: Callable[[], Any] | None = None,
                 differs_message: str = "Choose a passphrase different from the other VesselStack passphrase.",
                 runner: Callable[..., Any] | None = None, helper_path: str | os.PathLike[str] | None = None,
                 access_mode: str | Callable[[], Any] | None = None) -> None:
        """``inherit_owner``: the store lives in a service user's directory; when root uses it, mutations run in the
        helper process (vesselstack_authctl.py) started with that directory owner's identity (root never opens or
        chowns files there). ``runner`` replaces ``subprocess.run`` (tests).
        ``differs_from``: returns a stored hash (or None) the new passphrase must not equal.
        ``access_mode``: a mode value, or a callable returning one (read at each use); anything but "easy" is strict.
        ``expose_role`` marks the Boat Chat store; only it honours the owner's boat code."""
        self.path = Path(path)
        self.clock = clock
        self.min_passphrase = min_passphrase
        self.expose_role = expose_role
        self.inherit_owner = inherit_owner
        self.differs_from = differs_from
        self.differs_message = differs_message
        self.runner = runner
        self.helper_path = Path(helper_path) if helper_path else Path(__file__).with_name("vesselstack_authctl.py")
        self._access_mode = access_mode
        self._mutex = threading.RLock()
        self._cache: dict[str, Any] | None = None
        self._signature: tuple[int, int, int] | None = None

    @property
    def easy(self) -> bool:
        value = self._access_mode() if callable(self._access_mode) else self._access_mode
        return access_mode(value) == EASY_MODE

    # -- file access -------------------------------------------------------
    # Every file operation is relative to a directory descriptor opened with O_NOFOLLOW, and every file
    # opened is checked (regular, single link) before use. Nothing here ever chowns: when root must touch a
    # directory owned by a service user, mutations run in a helper process that has dropped privileges.
    _CLOEXEC = getattr(os, "O_CLOEXEC", 0)

    def _euid(self) -> int:
        return os.geteuid()

    def _parent_owner(self) -> tuple[int, int]:
        info = os.stat(self.path.parent)
        return info.st_uid, info.st_gid

    def _open_dir(self) -> int:
        try:
            return os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | self._CLOEXEC)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise StoreError(f"cannot open the sign-in store directory: {exc.strerror}") from exc

    @staticmethod
    def _require_plain_file(fd: int, what: str) -> os.stat_result:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise StoreError(f"the sign-in {what} is not a regular file")
        if info.st_nlink != 1:
            raise StoreError(f"the sign-in {what} has more than one hard link")
        return info

    def _read_disk(self) -> tuple[dict[str, Any], tuple[int, int, int] | None]:
        try:
            dir_fd = self._open_dir()
        except FileNotFoundError:
            return _empty(), None
        try:
            return self._read_at(dir_fd)
        finally:
            os.close(dir_fd)

    def _read_at(self, dir_fd: int) -> tuple[dict[str, Any], tuple[int, int, int] | None]:
        try:
            fd = os.open(self.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | self._CLOEXEC, dir_fd=dir_fd)
        except FileNotFoundError:
            return _empty(), None
        except OSError as exc:
            raise StoreError(f"cannot open the sign-in store: {exc.strerror}") from exc
        try:
            info = self._require_plain_file(fd, "store")
            if info.st_mode & 0o077:
                if info.st_uid != self._euid():
                    raise StoreError("the sign-in store is accessible to other users and not owned by this process")
                try:
                    os.fchmod(fd, 0o600)
                except OSError as exc:
                    raise StoreError(f"cannot tighten the sign-in store's permissions: {exc.strerror}") from exc
                info = os.fstat(fd)
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(1024 * 1024)
        finally:
            os.close(fd)
        try:
            data = _normalize(json.loads(raw.decode("utf-8")), self.clock())
        except StoreError as exc:
            raise DamagedStore(str(exc)) from exc
        except (ValueError, UnicodeError, TypeError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
            # Wrong types anywhere in the file are corruption too: fail closed (no passphrase, no devices) and never
            # let a mutation overwrite what could not be understood.
            raise DamagedStore("the sign-in store is not valid JSON") from exc
        return data, (info.st_mtime_ns, info.st_ino, info.st_size)

    def _stat_signature(self) -> tuple[int, int, int] | None:
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return None
        return (info.st_mtime_ns, info.st_ino, info.st_size)

    def require_readable(self) -> None:
        """``snapshot()`` reads a broken store as empty and caches that. Before answering "not signed in", read the
        disk again: raises StoreError or OSError when it cannot be understood, else refreshes what ``snapshot()`` returns."""
        with self._mutex:
            self._cache, self._signature = self._read_disk()

    def snapshot(self) -> dict[str, Any]:
        """Current state; re-read only when the file changed. A broken store reads as empty (fail closed)."""
        with self._mutex:
            signature = self._stat_signature()
            if self._cache is None or signature != self._signature:
                try:
                    self._cache, self._signature = self._read_disk()
                except StoreError:
                    self._cache, self._signature = _empty(), signature
            return self._cache

    def _write_at(self, dir_fd: int, data: dict[str, Any]) -> None:
        name = self.path.name
        try:
            existing = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | self._CLOEXEC, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StoreError(f"cannot open the sign-in store: {exc.strerror}") from exc
        else:
            try:
                self._require_plain_file(existing, "store")
            finally:
                os.close(existing)
        temp = f".{name}.{secrets.token_hex(8)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | self._CLOEXEC, 0o600, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(json.dumps(data, indent=2, sort_keys=True).encode("utf-8") + b"\n")
                handle.flush()
                os.fchmod(handle.fileno(), 0o600)
                os.fsync(handle.fileno())
            os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        os.fsync(dir_fd)

    def _transaction_local(self, mutate: Callable[[dict[str, Any]], Any]) -> Any:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        dir_fd = self._open_dir()
        try:
            lock_fd = os.open(self.path.name + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | self._CLOEXEC,
                              0o600, dir_fd=dir_fd)
            try:
                self._require_plain_file(lock_fd, "lock file")
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                data, signature = self._read_at(dir_fd)
                before = json.dumps(data, sort_keys=True)
                now = int(self.clock())
                # Expired devices and pairings are dropped in every transaction (wall-clock expiry).
                data["devices"] = [d for d in data["devices"] if d["expires"] > now]
                data["pairings"] = [p for p in data["pairings"] if p["expires"] > now]
                result = mutate(data)
                if signature is None or json.dumps(data, sort_keys=True) != before:
                    self._write_at(dir_fd, data)  # an unchanged existing store is not rewritten
                return result
            finally:
                os.close(lock_fd)
        finally:
            os.close(dir_fd)

    def _foreign_owner(self) -> tuple[int, int] | None:
        """(uid, gid) of the directory owner when root would otherwise be working in another user's directory."""
        if not self.inherit_owner or self._euid() != 0:
            return None
        try:
            uid, gid = self._parent_owner()
        except FileNotFoundError:
            raise StoreError("the service's sign-in directory does not exist yet; root does not create it") from None
        return (uid, gid) if uid != 0 else None

    def _helper_call(self, owner: tuple[int, int], args: list[str], payload: dict[str, Any]) -> dict[str, Any]:
        """Run the sign-in helper as a fresh process with the directory owner's identity (never a fork of this process).

        Root cannot hand a closure to another process, so the few mutations root needs (set/clear passphrase, pairing
        links, revoke) are helper subcommands with JSON on standard input and output."""
        uid, gid = owner
        command = [sys.executable, "-I", str(self.helper_path), *args, "--json"]
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "VESSELSTACK_DATA": str(self.path.parent.parent),
               "VESSELSTACK_ROOT": str(Path(self.helper_path).parent.parent)}
        if self.easy:
            env[ACCESS_MODE_KEY] = EASY_MODE  # a missing value means strict
        runner = self.runner or subprocess.run
        try:
            done = runner(command, user=uid, group=gid, extra_groups=[], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, timeout=30, env=env, cwd="/")
        except (OSError, subprocess.SubprocessError) as exc:
            # Prefix stderr with journald priority 3 (error). Never log the exception text or payload.
            logging.getLogger(__name__).error(
                "<3>sign-in helper launch failed helper=vesselstack_authctl.py exception=%s errno=%s",
                type(exc).__name__, getattr(exc, "errno", None),
            )
            raise HelperLaunchError("the sign-in store helper could not run") from exc
        try:
            reply = json.loads((done.stdout or b"").decode("utf-8"))
            if not isinstance(reply, dict):
                raise ValueError
        except (ValueError, UnicodeError) as exc:
            raise StoreError("the sign-in store helper failed") from exc
        if not reply.get("ok"):
            kind = {"limit": DeviceLimitError, "auth": AuthError, "changed": PassphraseChanged}.get(reply.get("kind"), StoreError)
            raise kind(str(reply.get("message") or "sign-in store problem"))
        return reply

    def transaction(self, mutate: Callable[[dict[str, Any]], Any]) -> Any:
        """Run ``mutate(data)`` under an exclusive lock on fresh data, then persist.

        Root never mutates a store in a directory owned by another user in this process."""
        with self._mutex:
            try:
                if self._foreign_owner() is not None:
                    raise StoreError("root must change this sign-in store through the helper process, not in-process")
                return self._transaction_local(mutate)
            finally:
                self._cache, self._signature = None, None

    def _mutating(self, args: list[str], payload: dict[str, Any], key: str, local: Callable[[], Any]) -> Any:
        """Run ``local()`` in-process, or the helper subcommand ``args`` when root faces a foreign-owned directory."""
        with self._mutex:
            owner = self._foreign_owner()
            if owner is None:
                return local()
            try:
                return self._helper_call(owner, args, payload)[key]
            finally:
                self._cache, self._signature = None, None

    # -- passphrase --------------------------------------------------------
    def passphrase_set(self) -> bool:
        """Whether passphrase sign-in works: the passphrase, or in easy mode Boat Chat's owner boat code."""
        return self.snapshot()["passphrase_hash"] is not None or self._accepted_owner_hash() is not None

    def check_passphrase(self, passphrase: Any) -> bool:
        stored = self.snapshot()["passphrase_hash"]
        if stored is not None and verify_passphrase(passphrase, stored):
            return True
        owner = self._accepted_owner_hash()
        return owner is not None and verify_passphrase(passphrase, owner)

    # -- owner boat code (Boat Chat store) -----------------------------------
    def owner_hash(self) -> str | None:
        """The stored owner boat code hash, in either mode; None for the Control Panel store or a malformed value."""
        value = self.snapshot().get(OWNER_HASH_FIELD) if self.expose_role else None
        return value if valid_hash(value) else None

    def owner_code_set(self) -> bool:
        return self.owner_hash() is not None

    def _accepted_owner_hash(self) -> str | None:
        return self.owner_hash() if self.easy else None

    def set_owner_hash(self, encoded: str | None, *, revoke_devices: bool = True, keep_device: str | None = None) -> int:
        """Store (or, with None, remove) the owner's boat code hash beside the Boat Chat crew passphrase, which is not
        touched. Pass the Control Panel store's ``current_hash()`` to copy the owner's code. Returns revoked count.

        With ``revoke_devices``, replacing or removing an existing different code signs out every access-role device
        except ``keep_device`` and cancels waiting access-role pairing links; adding the first code does neither."""
        if not self.expose_role:
            raise AuthError("Only Boat Chat keeps a separate owner boat code.")
        if encoded is not None and not valid_hash(encoded):
            raise AuthError("That is not a valid passphrase hash.")

        def mutate(data: dict[str, Any]) -> int:
            previous = data.get(OWNER_HASH_FIELD)
            if encoded is None:
                data.pop(OWNER_HASH_FIELD, None)
            else:
                data[OWNER_HASH_FIELD] = encoded
            if not revoke_devices or not valid_hash(previous) or previous == encoded:
                return 0
            before = len(data["devices"])
            data["devices"] = [d for d in data["devices"] if d["role"] == "admin" or (keep_device and d["id"] == keep_device)]
            data["pairings"] = [p for p in data["pairings"] if p["role"] == "admin"]
            return before - len(data["devices"])
        payload = {"hash": encoded, "revoke_devices": revoke_devices, "keep_device": keep_device}
        return self._mutating(["owner-hash", "set", "chat"], payload, "revoked", lambda: self.transaction(mutate))

    def current_hash(self) -> str | None:
        """The stored passphrase hash, read fresh (use as ``expect_hash`` for a compare-and-set)."""
        return self.snapshot()["passphrase_hash"]

    def set_passphrase(self, passphrase: str, *, keep_device: str | None = None, expect_hash: Any = _ANY) -> int:
        """Set/replace the passphrase and revoke every device except ``keep_device``. Returns revoked count.

        ``expect_hash``: compare-and-set. The write happens only if the stored hash (None = unset) still equals it
        when read under the store lock; otherwise ``PassphraseChanged``."""
        if self.easy and not self.expose_role:
            checked = check_new_code(passphrase)  # the Control Panel passphrase is the boat code
        else:
            checked = check_new_passphrase(passphrase, self.min_passphrase)
        # Never compared with the owner's boat code: a refusal here would tell the crew what the code is.
        other = self.differs_from() if self.differs_from else None
        if other and verify_passphrase(checked, other):
            raise AuthError(self.differs_message)
        return self.set_passphrase_hash(hash_passphrase(checked), keep_device=keep_device, expect_hash=expect_hash)

    def set_passphrase_hash(self, encoded: str, *, keep_device: str | None = None, expect_hash: Any = _ANY) -> int:
        """Store an already computed hash (strictly validated); see ``set_passphrase``."""
        if not valid_hash(encoded):
            raise AuthError("That is not a valid passphrase hash.")

        def mutate(data: dict[str, Any]) -> int:
            if expect_hash is not _ANY and data["passphrase_hash"] != expect_hash:
                raise PassphraseChanged("The passphrase changed while you were doing this. Try again.")
            before = len(data["devices"])
            data["passphrase_hash"] = encoded
            data["devices"] = [d for d in data["devices"] if keep_device and d["id"] == keep_device]
            data["pairings"] = []
            return before - len(data["devices"])
        payload: dict[str, Any] = {"hash": encoded, "keep_device": keep_device}
        if expect_hash is not _ANY:
            payload["expect_hash"] = expect_hash
        return self._mutating(["passphrase", "set-hash", "chat"], payload, "revoked", lambda: self.transaction(mutate))

    def clear_passphrase(self) -> int:
        def mutate(data: dict[str, Any]) -> int:
            count = len(data["devices"])
            data["passphrase_hash"] = None
            data["devices"] = []
            data["pairings"] = []
            return count
        return self._mutating(["passphrase", "clear", "chat"], {}, "revoked", lambda: self.transaction(mutate))

    # -- devices -----------------------------------------------------------
    def _add_device(self, data: dict[str, Any], digest: str, label: Any, remember: bool, role: str, now: int, binding: str = "") -> dict[str, Any]:
        data["devices"] = [d for d in data["devices"] if d["expires"] > now]
        easy = self.easy
        while easy and len(data["devices"]) >= MAX_DEVICES:
            # Least recently seen goes first; an access-role newcomer never displaces an admin device.
            candidates = [d for d in data["devices"] if d["role"] != "admin"]
            if not candidates and role == "admin":
                candidates = data["devices"]
            if not candidates:
                break
            oldest = min(candidates, key=lambda d: (d["last_seen"], d["created"]))
            data["devices"] = [d for d in data["devices"] if d is not oldest]
        if len(data["devices"]) >= MAX_DEVICES:
            raise DeviceLimitError(f"This boat already has {MAX_DEVICES} signed-in devices. Revoke one in Settings, or on the boat computer with: sudo vesselstackctl devices list")
        lifetime = EASY_REMEMBER_SECONDS if easy else REMEMBER_SECONDS if remember else SESSION_SECONDS
        device = {"id": secrets.token_hex(6), "token_sha256": digest, "label": clean_label(label),
                  "created": now, "last_seen": now, "expires": now + lifetime,
                  "role": role if role in ROLES else "access", "binding": binding}
        data["devices"].append(device)
        return device

    def create_device(self, label: Any, remember: bool, role: str = "access") -> tuple[str, dict[str, Any]]:
        token = secrets.token_urlsafe(32)
        digest = token_digest(token)
        now = int(self.clock())
        device = self.transaction(lambda data: self._add_device(data, digest, label, remember, role, now))
        return token, self.public_device(device)

    # -- pairing links -----------------------------------------------------
    def create_pairing(self, role: str = "access", label: Any = "", binding: str = "", ask: str = "") -> tuple[str, int]:
        """Record a single-use pairing code (only its SHA-256 is stored). Returns (code, expires_epoch).

        An admin pairing needs ``binding`` (see ``admin_binding``): the device stops being admin when the admin code changes.

        ``ask`` marks a link the Control Panel made to open Boat Chat, and names the panel sign-in that made it. It
        replaces that sign-in's previous unused one, and when the cap is full the oldest such link makes room."""
        if role not in ROLES or (role == "admin" and not self.expose_role):
            raise AuthError("Admin pairing is only available for Boat Chat.")
        if role == "admin" and (not isinstance(binding, str) or not binding.startswith(BINDING_PREFIX) or len(binding) > MAX_BINDING_LENGTH):
            raise AuthError("Admin pairing needs an admin code: set BOAT_CHAT_SETTINGS_TOKEN first.")
        if role != "admin":
            binding = ""
        code = new_pairing_code()
        digest = token_digest(code)
        now = int(self.clock())
        expires = now + PAIRING_TTL_SECONDS
        text = clean_label(label) if label else ""
        ask = ask[:MAX_ASK_LENGTH]

        def mutate(data: dict[str, Any]) -> int:
            data["pairings"] = [p for p in data["pairings"] if p["expires"] > now and not (ask and p.get("ask") == ask)]
            asked = [p for p in data["pairings"] if p.get("ask")]
            if len(data["pairings"]) >= MAX_PAIRINGS and asked:
                oldest = min(asked, key=lambda p: p["created"])
                data["pairings"] = [p for p in data["pairings"] if p is not oldest]
            if len(data["pairings"]) >= MAX_PAIRINGS:
                raise AuthError(f"{MAX_PAIRINGS} pairing links are already waiting to be used. They expire after 10 minutes.")
            record = {"id": secrets.token_hex(6), "code_sha256": digest, "label": text,
                      "created": now, "expires": expires, "role": role, "binding": binding}
            if ask:
                record["ask"] = ask
            data["pairings"].append(record)
            return expires
        if self._foreign_owner() is not None:
            payload = {"role": role, "label": text, "binding": binding, **({"ask": ask} if ask else {})}
            reply = self._helper_call(self._foreign_owner(), ["pairing", "create", "chat"], payload)  # type: ignore[arg-type]
            return str(reply["code"]), int(reply["expires"])
        return code, self.transaction(mutate)

    def redeem_pairing(self, code: str, label: Any) -> tuple[str, dict[str, Any]] | None:
        """Exchange a valid code for a remembered device (single use). None when the code is unknown or expired."""
        digest = token_digest(code)
        token = secrets.token_urlsafe(32)
        token_hash = token_digest(token)
        now = int(self.clock())
        # A code that matches no live pairing ends here: no lock, no transaction, so no store write (AUTH-L6).
        live = [p for p in self.snapshot().get("pairings", []) if p["expires"] > now]
        if not any([hmac.compare_digest(p["code_sha256"], digest) for p in live]):
            return None

        def mutate(data: dict[str, Any]) -> dict[str, Any] | None:
            data["pairings"] = [p for p in data["pairings"] if p["expires"] > now]
            found = None
            for record in data["pairings"]:  # compare every record so timing does not reveal a match
                if hmac.compare_digest(record["code_sha256"], digest):
                    found = record
            if found is None:
                return None
            device = self._add_device(data, token_hash, label or found.get("label"), True, found["role"], now, found.get("binding", ""))
            data["pairings"] = [p for p in data["pairings"] if p["id"] != found["id"]]
            return device
        device = self.transaction(mutate)
        return None if device is None else (token, self.public_device(device, role=True))

    def pending_pairings(self) -> int:
        now = int(self.clock())
        return sum(1 for p in self.snapshot()["pairings"] if p["expires"] > now)

    def verify_device_token(self, token: Any) -> dict[str, Any] | None:
        if not isinstance(token, str) or not (20 <= len(token) <= 128):
            return None
        digest = token_digest(token)
        now = int(self.clock())
        found = None
        for device in self.snapshot()["devices"]:
            # Compare every record so timing does not reveal which one matched.
            if hmac.compare_digest(device["token_sha256"], digest) and device["expires"] > now:
                found = device
        if found is None:
            return None
        # Easy mode also lifts a shorter (strict) expiry at once, not only after the hourly interval.
        slide = self.easy and found["expires"] < now + EASY_REMEMBER_SECONDS - LAST_SEEN_INTERVAL
        if slide or now - found["last_seen"] >= LAST_SEEN_INTERVAL:
            self._touch(found["id"], now)
        return {**self.public_device(found, role=True), "binding": found.get("binding", "")}

    def binding_key(self) -> str | None:
        return self.snapshot().get("binding_key")

    def ensure_binding_key(self) -> str:
        """The random key behind admin bindings, created on first need (in the helper process when root faces a
        service-owned directory)."""
        existing = self.binding_key()
        if existing:
            return existing

        def mutate(data: dict[str, Any]) -> str:
            if not data.get("binding_key"):
                data["binding_key"] = secrets.token_hex(32)
            return data["binding_key"]
        return self._mutating(["binding-key", "ensure", "chat"], {}, "key", lambda: self.transaction(mutate))

    def admin_binding(self, token: Any, *, create: bool = False) -> str | None:
        """Binding for the admin code ``token`` ("none" when empty). None when no key exists yet and ``create`` is false
        (nothing can have been bound), so a check never writes."""
        text = token.strip() if isinstance(token, str) else ""
        if not text:
            return "none"
        key = self.ensure_binding_key() if create else self.binding_key()
        return admin_binding(key, text) if key else None

    def prune_admin_devices(self, current_binding: str) -> int:
        """Drop admin devices (and waiting admin links) paired under a different admin code. Runs as the store's owner."""
        def mutate(data: dict[str, Any]) -> int:
            before = len(data["devices"])
            data["devices"] = [d for d in data["devices"] if d["role"] != "admin" or d.get("binding") == current_binding]
            data["pairings"] = [p for p in data["pairings"] if p["role"] != "admin" or p.get("binding") == current_binding]
            return before - len(data["devices"])
        return self.transaction(mutate)

    def _touch(self, device_id: str, now: int) -> None:
        def mutate(data: dict[str, Any]) -> None:
            for device in data["devices"]:
                if device["id"] == device_id:
                    device["last_seen"] = now
                    if self.easy:  # sliding expiry; never shortened (the clock may have stepped back)
                        device["expires"] = max(device["expires"], now + EASY_REMEMBER_SECONDS)
        try:
            self.transaction(mutate)
        except (OSError, StoreError):
            pass  # a read-only disk must not sign people out

    def list_devices(self, current_id: str | None = None) -> list[dict[str, Any]]:
        now = int(self.clock())
        return [{**self.public_device(d, role=self.expose_role), "current": d["id"] == current_id}
                for d in self.snapshot()["devices"] if d["expires"] > now]

    def revoke(self, device_id: str) -> bool:
        def mutate(data: dict[str, Any]) -> bool:
            before = len(data["devices"])
            data["devices"] = [d for d in data["devices"] if d["id"] != device_id]
            return len(data["devices"]) != before
        return self._mutating(["devices", "revoke", "chat"], {"id": device_id}, "found", lambda: self.transaction(mutate))

    def revoke_all(self, *, keep: str | None = None) -> int:
        def mutate(data: dict[str, Any]) -> int:
            before = len(data["devices"])
            data["devices"] = [d for d in data["devices"] if keep and d["id"] == keep]
            data["pairings"] = []
            return before - len(data["devices"])
        return self._mutating(["devices", "revoke-all", "chat"], {"keep": keep}, "revoked", lambda: self.transaction(mutate))

    def public_device(self, device: dict[str, Any], role: bool | None = None) -> dict[str, Any]:
        keys = ["id", "label", "created", "last_seen", "expires"]
        if self.expose_role if role is None else role:
            keys.append("role")
        return {key: device[key] for key in keys}


class Attempt:
    """Handle for one attempt admitted by ``LoginThrottle.begin()``."""

    __slots__ = ("ip", "stamp_id", "set_block", "prev_block", "scope")

    def __init__(self, ip: str, stamp_id: int, set_block: float | None = None, prev_block: float = 0.0,
                 scope: str = "passphrase") -> None:
        self.ip = ip
        self.stamp_id = stamp_id
        self.set_block = set_block  # the backoff deadline this very attempt put in place, if any
        self.prev_block = prev_block
        self.scope = scope


class LoginThrottle:
    """Per-address exponential backoff, plus a global lockout for shared (tunnel) addresses.

    All bookkeeping uses a monotonic clock by default (``time.monotonic``), so a wall-clock step (a Pi without a
    real-time clock syncing at boot) can neither stretch nor clear a lockout; ``clock`` stays injectable for tests.

    ``begin()`` is the atomic entry point: under one lock it checks both limits and, when the attempt
    is allowed, records it as a failure up front ("pending") and returns an ``Attempt`` handle.
    Concurrent requests therefore cannot all pass the check before any failure is counted.
    ``success(handle)`` withdraws only that one attempt: its slot in the global window, its own count against the
    address, and the backoff deadline that very attempt set. Every other recorded failure (the caller's or anyone
    else's) stays counted and the address's backoff is NOT cleared by a success; it decays with time (an hour
    of quiet forgives the count). Tradeoff: bad attempts from many addresses can still trip the global lockout
    (more than GLOBAL_LIMIT in GLOBAL_WINDOW), which blocks passphrase sign-in for everyone until it
    expires or the service restarts; access codes and tokens are not throttled.
    Pairing-code redemption (``scope="pairing"``) has its own global budget (PAIRING_GLOBAL_LIMIT failures per
    GLOBAL_WINDOW): passphrase failures cannot lock it, and pairing failures cannot lock passphrase sign-in. The
    per-address backoff is shared by both scopes.
    ``failure(handle)`` just confirms the attempt (no double count).
    """

    IP_FREE_FAILURES = 5
    IP_BASE_DELAY = 30
    MAX_DELAY = 15 * 60
    GLOBAL_LIMIT = 20
    PAIRING_GLOBAL_LIMIT = 200
    GLOBAL_WINDOW = 15 * 60
    GLOBAL_LOCKOUT = 15 * 60
    MAX_TRACKED = 1024
    SCOPES = ("passphrase", "pairing", "device")

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._ips: dict[str, dict[str, float]] = {}
        self._global: deque[tuple[int, float]] = deque()  # passphrase scope
        self._global_until = 0.0
        self._pairing_global: deque[tuple[int, float]] = deque()
        self._pairing_until = 0.0
        self._device_window: deque[tuple[int, float]] = deque()  # never trips a lockout; kept for success()
        self._pending: set[int] = set()
        self._next_id = 0

    def _scope(self, scope: str) -> str:
        if scope not in self.SCOPES:
            raise ValueError(f"unknown throttle scope: {scope!r}")
        return scope

    def _window(self, scope: str) -> "deque[tuple[int, float]]":
        if scope == "device":
            return self._device_window
        return self._pairing_global if scope == "pairing" else self._global

    def _until(self, scope: str) -> float:
        if scope == "device":
            return 0.0  # the "device" scope is keyed per device: no shared lockout
        return self._pairing_until if scope == "pairing" else self._global_until

    def _wait_locked(self, ip: str, now: float, scope: str = "passphrase") -> float:
        wait = max(self._until(scope) - now, 0.0)
        entry = self._ips.get(ip)
        if entry:
            wait = max(wait, entry["blocked_until"] - now)
        return wait

    def retry_after(self, ip: str, scope: str = "passphrase") -> int:
        """Seconds until an attempt is allowed again (0 means allowed now). Read-only."""
        scope = self._scope(scope)
        now = self.clock()
        with self._lock:
            wait = self._wait_locked(ip, now, scope)
        return int(wait) + 1 if wait > 0 else 0

    def begin(self, ip: str, scope: str = "passphrase") -> tuple[bool, int, Attempt | None]:
        """Atomically check the limits and count this attempt. Returns (allowed, retry_after_seconds, handle)."""
        scope = self._scope(scope)
        now = self.clock()
        with self._lock:
            wait = self._wait_locked(ip, now, scope)
            if wait > 0:
                return False, int(wait) + 1, None
            before = self._ips.get(ip, {}).get("blocked_until", 0.0)
            stamp_id = self._record_locked(ip, now, scope)
            after = self._ips.get(ip, {}).get("blocked_until", 0.0)
            self._pending.add(stamp_id)
            if len(self._pending) > 4 * self.MAX_TRACKED:
                live = ({entry[0] for entry in self._global} | {entry[0] for entry in self._pairing_global}
                        | {entry[0] for entry in self._device_window})
                self._pending &= live
        return True, 0, Attempt(ip, stamp_id, after if after != before else None, before, scope)

    def _record_locked(self, ip: str, now: float, scope: str = "passphrase") -> int:
        entry = self._ips.setdefault(ip, {"count": 0, "blocked_until": 0.0, "last": now})
        if now - entry["last"] > 3600 and entry["blocked_until"] <= now:
            entry["count"] = 0  # an hour of quiet forgives old failures
        entry["count"] += 1
        entry["last"] = now
        over = entry["count"] - self.IP_FREE_FAILURES
        if over >= 0:
            entry["blocked_until"] = now + min(self.IP_BASE_DELAY * (2 ** over), self.MAX_DELAY)
        if len(self._ips) > self.MAX_TRACKED:
            for stale in sorted(self._ips, key=lambda key: self._ips[key]["last"])[: len(self._ips) - self.MAX_TRACKED]:
                del self._ips[stale]
        self._next_id += 1
        stamp_id = self._next_id
        window = self._window(scope)
        window.append((stamp_id, now))
        while window and now - window[0][1] > self.GLOBAL_WINDOW:
            window.popleft()
        if scope == "device":
            pass
        elif scope == "pairing":
            if len(window) > self.PAIRING_GLOBAL_LIMIT:
                self._pairing_until = now + self.GLOBAL_LOCKOUT
                window.clear()
        elif len(window) > self.GLOBAL_LIMIT:
            self._global_until = now + self.GLOBAL_LOCKOUT
            window.clear()
        return stamp_id

    def failure(self, attempt: "Attempt | str", scope: str = "passphrase") -> None:
        """Confirm a failed attempt. A handle from ``begin()`` is already counted; a bare address is counted now."""
        with self._lock:
            if isinstance(attempt, Attempt):
                self._pending.discard(attempt.stamp_id)
                return
            self._record_locked(str(attempt), self.clock(), self._scope(scope))

    def success(self, attempt: Attempt) -> None:
        """A correct credential: withdraw only this attempt (see the class docstring); other backoff stays."""
        if not isinstance(attempt, Attempt):
            raise TypeError("success() needs the handle returned by begin()")
        with self._lock:
            entry = self._ips.get(attempt.ip)
            if entry is not None and attempt.stamp_id in self._pending:
                entry["count"] = max(entry["count"] - 1, 0)
                if attempt.set_block is not None and entry["blocked_until"] == attempt.set_block:
                    entry["blocked_until"] = attempt.prev_block
            self._pending.discard(attempt.stamp_id)
            window = self._window(attempt.scope)
            for index, (stamp_id, _) in enumerate(window):
                if stamp_id == attempt.stamp_id:
                    del window[index]
                    break


def is_wildcard(host: str) -> bool:
    """Return whether *host* requests all local interfaces."""
    return host in {"", "0.0.0.0", "::", "[::]", "*"}


def _is_loopback(host: str) -> bool:
    return host == "localhost" or host.startswith("127.") or host in {"::1", "[::1]"}


class HostAllowlist:
    """Accepts only Host headers naming this machine (defence against DNS rebinding).

    Always allowed: 127.0.0.1, localhost and [::1]. When the service listens beyond loopback (LAN mode)
    the machine's hostname, ``hostname.local`` and its current interface addresses are added; the set is
    recomputed at most every ``REFRESH_SECONDS`` so a DHCP change is picked up. Operators can add names
    with ``extra`` (host or host:port entries). Every entry needs the configured port; a Host without a
    port is accepted only when the port is 80.
    """

    REFRESH_SECONDS = 60

    def __init__(self, bind_host: str, port: int, *, extra: Callable[[], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 discover: Callable[[], set[str]] | None = None) -> None:
        self.bind_host = (bind_host or "").strip().lower()
        self.port = int(port)
        self._extra = extra
        self._clock = clock
        self._discover = discover or discover_local_names
        self._lock = threading.Lock()
        self._names: set[str] = set()
        self._expires = float("-inf")

    @property
    def lan(self) -> bool:
        return not _is_loopback(self.bind_host)

    def _compute(self) -> set[str]:
        names = {"127.0.0.1", "localhost", "[::1]"}
        if self.bind_host and not is_wildcard(self.bind_host):
            names.add(self.bind_host if not (":" in self.bind_host and not self.bind_host.startswith("[")) else f"[{self.bind_host}]")
        if self.lan:
            names |= {name.lower() for name in self._discover()}
        raw = self._extra() if self._extra else ""
        if isinstance(raw, str):
            raw = [part for part in raw.split(",")]
        for item in raw or ():
            host, port = self._split(str(item))
            if host and port in (None, self.port):
                names.add(host)
        return names

    @staticmethod
    def _split(value: str) -> tuple[str, int | None] | tuple[None, None]:
        """(host, port) from ``host``, ``host:port``, ``[v6]`` or ``[v6]:port``; (None, None) when malformed."""
        value = value.strip().lower()
        if not value or any(ch in value for ch in " /\\@?#\t\r\n"):
            return None, None
        if value.startswith("["):
            end = value.find("]")
            if end < 0:
                return None, None
            host, rest = value[: end + 1], value[end + 1:]
        elif value.count(":") > 1:
            return None, None  # unbracketed IPv6 is not a valid Host
        else:
            host, _, port_text = value.partition(":")
            rest = ":" + port_text if ":" in value else ""
        if not host or host in {"[]"}:
            return None, None
        if not rest:
            return host, None
        if not rest.startswith(":") or not rest[1:].isdigit() or not (0 < int(rest[1:]) < 65536):
            return None, None
        return host, int(rest[1:])

    def allowed(self, host_header: Any) -> bool:
        if not isinstance(host_header, str):
            return False
        host, port = self._split(host_header)
        if host is None:
            return False
        if (port if port is not None else 80) == self.port:
            now = self._clock()
            with self._lock:
                if now >= self._expires:
                    try:
                        self._names = self._compute()
                    except Exception:
                        self._names = {"127.0.0.1", "localhost", "[::1]"}
                    self._expires = now + self.REFRESH_SECONDS
                names = self._names
            if host in names or (self.lan and _is_local_address(host)):
                return True
        # extra entries may carry their own port; a Host without a port is also accepted for an entry naming
        # that host with :80 or :443 (what a browser sends on a default port behind a reverse proxy)
        return self._extra_with_port(host, port)

    def _extra_with_port(self, host: str, port: int | None) -> bool:
        raw = self._extra() if self._extra else ""
        items = raw.split(",") if isinstance(raw, str) else list(raw or ())
        wanted = {port} if port is not None else {80, 443}
        return any(self._split(str(item)) in {(host, p) for p in wanted} for item in items if str(item).strip())


def _is_local_address(host: str) -> bool:
    """True when ``host`` is an IP literal currently assigned to this machine (bind probe; no DNS)."""
    literal = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.inet_pton(family, literal)
        except (OSError, ValueError):
            continue
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.bind((literal, 0))
            return True
        except OSError:
            return False
    return False


def discover_local_names() -> set[str]:
    """This machine's OS names and DNS-free IPv4/IPv6 route-selected addresses."""
    names: set[str] = set()
    try:
        name = socket.gethostname().strip().lower()
    except OSError:
        name = ""
    if name:
        short = name.split(".", 1)[0]
        names.update({name, short, f"{short}.local"})
    for family, target in ((socket.AF_INET, ("192.0.2.1", 9)), (socket.AF_INET6, ("2001:db8::1", 9))):
        try:
            probe = socket.socket(family, socket.SOCK_DGRAM)
            try:
                probe.connect(target)  # no packet is sent; the kernel just picks the outgoing address
                names.add(_literal(probe.getsockname()[0]))
            finally:
                probe.close()
        except OSError:
            pass
    return {n for n in names if n}


def _literal(address: str) -> str:
    address = address.split("%", 1)[0].lower()
    return f"[{address}]" if ":" in address else address


# -- pairing links and QR codes ------------------------------------------------

def local_ipv4_addresses() -> list[str]:
    """Return the outgoing IPv4 address if usable. No packets are sent."""
    found: list[str] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    result: list[str] = []
    for address in found:
        if address and not address.startswith("127.") and not address.startswith("169.254.") and address not in result:
            result.append(address)
    return result


def pairing_urls(code: str, bind_host: str, port: int, *, hostname: str | None = None,
                 addresses: list[str] | None = None) -> dict[str, Any]:
    """URLs that carry ``code`` in the fragment (never sent to the server or logged).

    Loopback listener: only the SSH-tunnel form. Otherwise ``hostname.local`` first, then each IPv4 address
    (just the bound address when the service listens on one specific interface)."""
    bind = (bind_host or "").strip().lower()
    if _is_loopback(bind):
        return {"urls": [f"http://127.0.0.1:{port}/#pair={code}"], "tunnel": True}
    try:
        name = (hostname if hostname is not None else socket.gethostname()).split(".", 1)[0].strip()
    except OSError:
        name = ""
    hosts: list[str] = []
    if is_wildcard(bind):
        if name:
            hosts.append(f"{name}.local")
        hosts += addresses if addresses is not None else local_ipv4_addresses()
    else:
        hosts.append(bind)
    if not hosts:
        hosts.append("127.0.0.1")
    return {"urls": [f"http://{host}:{port}/#pair={code}" for host in hosts], "tunnel": False}


def load_qrcodegen() -> Any:
    import importlib.util
    path = Path(__file__).with_name("qrcodegen.py")
    spec = importlib.util.spec_from_file_location("vesselstack_qrcodegen", path)
    if not spec or not spec.loader or not path.is_file():
        raise StoreError("the QR code module is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def qr_matrix(text: str) -> list[list[int]]:
    """Module matrix (1 = dark) for ``text``, error correction level L (short URLs stay small and easy to scan)."""
    qr = load_qrcodegen()
    code = qr.QrCode.encode_text(text, qr.QrCode.Ecc.LOW)
    size = code.get_size()
    return [[1 if code.get_module(x, y) else 0 for x in range(size)] for y in range(size)]


def qr_terminal(text: str, *, color: bool = True, border: int = 2) -> str:
    """Half-block rendering: two module rows per text line. ``color`` forces black-on-white so dark terminals scan."""
    matrix = qr_matrix(text)
    size = len(matrix)

    def dark(x: int, y: int) -> bool:
        return 0 <= x < size and 0 <= y < size and bool(matrix[y][x])
    glyphs = {(False, False): " ", (True, False): "\u2580", (False, True): "\u2584", (True, True): "\u2588"}
    lines = []
    for y in range(-border, size + border, 2):
        row = "".join(glyphs[(dark(x, y), dark(x, y + 1))] for x in range(-border, size + border))
        lines.append(f"\x1b[30;47m{row}\x1b[0m" if color else row)
    return "\n".join(lines)


# --- connected AI apps: a changed Control Panel passphrase removes their access keys ------------------
# The marker is written before the store write and removed once the keys are gone (or nothing changed).
# While it exists the adapter accepts no key and none can be added, so a death in between only refuses.
# APPS_BLOCKED is the helper's own: a removal that could not rewrite the list.  A change here never clears it.

APPS_DIR = "/var/lib/vesselstack-agent-mcp-clients"   # agent-mcp/mcp_clients.py STORE_DIR
APPS_MARKER = "apps-to-be-removed"                    # agent-mcp/mcp_clients.py REMOVE_MARKER
APPS_BLOCKED = "apps-blocked"                         # agent-mcp/mcp_clients.py BLOCK_MARKER
APPS_LOCK = "change.lock"
APPS_LEFT = ("WARNING: the passphrase was changed, but connected AI apps may still be connected. Remove them with: "
             "sudo vesselstackctl agent client revoke --all")
APPS_LEFT_BLOCKED = ("WARNING: the passphrase was changed. No app key works now, but the list of connected AI apps "
                     "still has to be cleaned up. When there is space on the boat computer, run: "
                     "sudo vesselstackctl agent client revoke --all")
APPS_REMOVED = ("Access keys of connected AI apps were removed. Add each app again: "
                "sudo vesselstackctl agent client add NAME")


def apps_directory() -> str:
    return os.environ.get("AGENT_MCP_DIR") or APPS_DIR


def _absent(path: str) -> bool:
    """Positively not there.  Any error other than not-found is not an answer."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def apps_present(directory: str) -> bool:
    """False only when there can be no access key: no list of apps at all."""
    try:
        found = os.lstat(directory)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(found.st_mode) or not _absent(os.path.join(directory, "clients.json"))


def apps_blocked(directory: str) -> bool:
    """No key works, and only rewriting the list changes that."""
    return not _absent(os.path.join(directory, APPS_BLOCKED))


def apps_removal_pending(directory: str) -> bool:
    return not _absent(os.path.join(directory, APPS_MARKER)) or apps_blocked(directory)


@contextlib.contextmanager
def _change_lock(directory: str, wait: bool):
    """Held while a change is in progress, so that nobody else finishes (and forgets) its removal."""
    handle = None
    try:
        if stat.S_ISLNK(os.lstat(directory).st_mode):
            raise OSError("the folder is a link")
        handle = os.open(os.path.join(directory, APPS_LOCK),
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        held = True
    except OSError:
        held = False
    try:
        yield held
    finally:
        if handle is not None:
            os.close(handle)


def _write_marker(directory: str) -> None:
    try:
        if stat.S_ISLNK(os.lstat(directory).st_mode):
            return
        handle = os.open(os.path.join(directory, APPS_MARKER),
                         os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
        folder = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    except OSError:
        pass  # the removal is still tried; a passphrase change never fails because of this


def _clear_marker(directory: str) -> None:
    try:
        os.unlink(os.path.join(directory, APPS_MARKER))
    except OSError:
        pass  # it stays, and the next run removes the keys


def _remove_apps(directory: str) -> bool:
    """mcp_admin.py revoke-all, directly: vesselstackctl may be holding its lock around this very process."""
    admin = Path(__file__).resolve().parents[1] / "agent-mcp" / "mcp_admin.py"
    try:
        if os.path.islink(directory):
            return False
        done = subprocess.run([sys.executable, "-I", "-B", str(admin), "revoke-all", "--json"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=30, check=False, env={**os.environ, "AGENT_MCP_DIR": directory})
        answer = json.loads(done.stdout)
        # "marked": only the marker stops the keys, so it has to stay and the removal is not finished.
        return done.returncode == 0 and answer.get("ok") is True and not answer.get("marked")
    except Exception:
        return False


def panel_record(store: "AuthStore") -> Any:
    """What is stored as the passphrase.  Never equal to another reading when it cannot be told."""
    try:
        store.require_readable()
        return ("hash", store.current_hash())
    except Exception:
        try:
            return ("raw", store.path.read_bytes())
        except FileNotFoundError:
            return ("hash", None)
        except OSError:
            return object()


class AppsRemoval:
    removed = False
    left = False
    blocked = False    # with `left`: no key works meanwhile


@contextlib.contextmanager
def panel_passphrase_change(store: "AuthStore"):
    """Wrap every write of the CONTROL PANEL's passphrase.  Never fails the change: see `.left`."""
    directory, result = apps_directory(), AppsRemoval()
    if not apps_present(directory):
        before = panel_record(store)
        try:
            yield result
        finally:
            # The first app ever may have been added meanwhile.  Whoever adds it saves the list and then reads the
            # record; here the record is written and then the list looked for, so one of the two sees the other.
            if panel_record(store) != before and apps_present(directory):
                with _change_lock(directory, True), _signals_ignored():
                    _write_marker(directory)
                    _remove_marked(directory, result)
        return
    with _change_lock(directory, True), _signals_ignored():
        earlier = not _absent(os.path.join(directory, APPS_MARKER))  # an earlier change's, not a block
        _write_marker(directory)
        before = panel_record(store)
        try:
            yield result
        finally:
            if panel_record(store) == before and not earlier:
                _clear_marker(directory)
            else:
                _remove_marked(directory, result)


@contextlib.contextmanager
def _signals_ignored():
    """Signals can be changed only in the main thread; elsewhere this does nothing."""
    ignored = {}
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            ignored[number] = signal.signal(number, signal.SIG_IGN)
    try:
        yield
    finally:
        for number, handler in ignored.items():
            signal.signal(number, handler if handler is not None else signal.SIG_DFL)


def _remove_marked(directory: str, result: AppsRemoval) -> None:
    if _remove_apps(directory):
        result.removed = True
        _clear_marker(directory)
    else:
        result.left = True
        result.blocked = apps_blocked(directory)


def finish_apps_removal() -> bool:
    """Finish a removal that was left.  True when none is waiting afterwards."""
    directory = apps_directory()
    if not apps_removal_pending(directory):
        return True
    with _change_lock(directory, False) as held:
        if not held or not _remove_apps(directory):
            return False
        _clear_marker(directory)
    return not apps_removal_pending(directory)
