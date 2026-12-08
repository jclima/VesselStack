#!/usr/bin/env python3
"""Home Assistant history in InfluxDB for VesselStack (``sudo vesselstackctl ha-influx``).

Connects Home Assistant's InfluxDB integration to the stack's ``homeassistant`` bucket. Home Assistant's InfluxDB
integration is a config-flow integration: the connection (URL, organisation, bucket, write token) lives in an entry
that is created through Home Assistant's REST API with an admin token the owner pastes for this one command. The
filters and the naming (one measurement per entity_id) are not part of the entry; they come from a filters-only YAML
package, ``vesselstack/packages/influxdb.yaml``, that Home Assistant re-reads every time the entry is set up.

DANGER this tool is built around: that YAML package without the entry makes Home Assistant try a YAML import with
schema defaults at its next start, which fails and raises a repair. So the package must never exist across a Home
Assistant restart without the entry. The shell (vesselstackctl) orders the steps and rolls the package back when the
entry cannot be created; this tool never writes connection keys (api_version, host, token) into YAML.

The shell orchestrates; this tool does the parts that need Python (state, the Home Assistant REST flow, InfluxDB
tokens). It never calls back into vesselstackctl. Secrets: the Home Assistant admin token arrives on standard input
(one line) and is never stored; the InfluxDB write token only travels from InfluxDB to Home Assistant's entry and is
never printed, logged or recorded. The state records the authorization id and the entry id, not tokens.
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _dir in (_HERE.parent / "common", _HERE.parent / "displays", _HERE):   # python3 -I does not add the script directory
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
try:
    import hasetup  # noqa: E402
    import influx_tokens  # noqa: E402
    from hasetup import Fail, Tree, Unsafe, sha  # noqa: E402
except ImportError as _exc:   # an incomplete install must give one line, never a traceback (callers are warn-only)
    print(f"error: the Home Assistant InfluxDB tool is incomplete ({type(_exc).__name__}); rerun the installer", file=sys.stderr)
    sys.exit(1)

PKG_REL = "vesselstack/packages/influxdb.yaml"
ENTRIES_REL = ".storage/core.config_entries"
DESCRIPTION = "vesselstack-homeassistant-writer"
PENDING_REL = Path("config") / ".ha-influx-revoke-pending"
POINTS_WINDOW_MIN = 15
PERSIST_WAIT = 25.0   # seconds Home Assistant may take to write a new entry to .storage (it delays the save)
RECONCILE_WAIT = 15.0   # seconds to wait for .storage to catch up with Home Assistant's live entry list
NOT_SAVED_MESSAGE = "Home Assistant has not saved its configuration yet; run again in a minute (VesselStack made NO change)"
LOST_ANSWER_WAIT = 6.0   # seconds to wait for Home Assistant to save an entry whose creation answer was lost
EXIT_USER_MANAGED = 3
HA_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,4096}$")
EXCLUDED_DOMAINS = ("persistent_notification", "update", "event")


class Transport(Fail):
    """No HTTP answer at all (connection refused, reset, timeout): the one case where a request may have been carried out."""


class Refused(Fail):
    """The owner (or Home Assistant) manages InfluxDB themselves: nothing was changed (exit 3)."""


# --- settings, helpers ------------------------------------------------------------------------

def _q(value) -> str:
    return urllib.parse.quote(str(value), safe="")


def datapath():
    """The InfluxDB helpers (http_json, influx_base, OPENER): common/influx_tokens.py, which every layout has."""
    return influx_tokens


def cfg(env=None) -> dict:
    env = dict(os.environ if env is None else env)
    try:
        base = datapath().influx_base(env)
    except influx_tokens.MintError as exc:
        raise Fail(str(exc))
    bucket = env.get("INFLUXDB_HOME_ASSISTANT_BUCKET", "") or "homeassistant"
    if not influx_tokens.BUCKET_RE.fullmatch(bucket):   # before it can reach a Flux query or a URL
        raise Fail("INFLUXDB_HOME_ASSISTANT_BUCKET is not a usable bucket name")
    return {"env": env, "base": base, "admin": env.get("INFLUXDB_TOKEN", ""), "org": env.get("INFLUXDB_ORG", ""),
            "bucket": bucket,
            "read_token": env.get("INFLUXDB_READ_TOKEN", ""),
            "ha_url": ((env.get("HOME_ASSISTANT_URL") or "http://127.0.0.1:8123").strip()).rstrip("/"),
            # What Home Assistant (host network) uses to reach InfluxDB. Only the test suite overrides it, and only with the
            # explicit test flag: the override is ignored in every other run.
            "entry_url": ((env.get("VESSELSTACK_HAINFLUX_ENTRY_URL") if env.get("VESSELSTACK_HAINFLUX_TEST_HOOKS") == "1" else "")
                          or base).rstrip("/")}


_UNSAFE_TEXT = re.compile(r"[\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def clean(value, limit=120) -> str:
    """Text that came from Home Assistant, a file name or an exception, made safe to print: ANSI/OSC escapes dropped, control
    and bidirectional-control characters turned into spaces, and the length capped. Everything printed from outside goes
    through this (install.sh and doctor re-print this tool's output)."""
    text = "" if value is None else str(value)
    text = hasetup.CHECK_CONTROL.sub(" ", hasetup.CHECK_ANSI.sub("", text))
    text = " ".join(_UNSAFE_TEXT.sub(" ", text).split())
    return text if len(text) <= limit else text[:max(1, limit - 3)] + "..."


LOCAL_ADDRESSES_ENV = "VESSELSTACK_LOCAL_ADDRESSES"


def _parse_ip(text):
    """An ipaddress object for ``text`` (a zone id or a prefix length is dropped; an IPv4-mapped IPv6 address becomes IPv4), or None."""
    try:
        ip = ipaddress.ip_address(str(text).strip().split("%", 1)[0].split("/", 1)[0].strip("[]"))
    except ValueError:
        return None
    return ip.ipv4_mapped if ip.version == 6 and ip.ipv4_mapped else ip


def interface_addresses(env=None) -> set:
    """The addresses assigned to this machine's network interfaces. vesselstackctl passes them (read from ``ip -o addr``) in
    VESSELSTACK_LOCAL_ADDRESSES; otherwise ``ip -o addr`` is run here. Binding a socket is NOT a test of this: with
    net.ipv4.ip_nonlocal_bind=1 or IP_FREEBIND a bind to any address succeeds. Fails closed: anything unparsable, or no answer,
    gives an empty set (so no address except loopback counts as this machine's)."""
    env = os.environ if env is None else env
    raw = env.get(LOCAL_ADDRESSES_ENV, "").strip()
    found = set()
    if raw:
        for word in raw.replace(",", " ").split():
            ip = _parse_ip(word)
            if ip is None:
                return set()
            found.add(ip)
        return found
    try:
        done = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return set()
    if done.returncode != 0:
        return set()
    for line in done.stdout.splitlines():
        words = line.split()
        if len(words) >= 4 and words[2] in ("inet", "inet6"):
            ip = _parse_ip(words[3])
            if ip is None:
                return set()
            found.add(ip)
    return found


def interface_zone_pairs(env=None) -> set:
    """(address, interface name) pairs of this machine's interfaces, from the same source as interface_addresses (a word
    ``addr%zone`` in VESSELSTACK_LOCAL_ADDRESSES, or the interface column of ``ip -o addr``). Fails closed: empty set."""
    env = os.environ if env is None else env
    raw = env.get(LOCAL_ADDRESSES_ENV, "").strip()
    found = set()
    if raw:
        for word in raw.replace(",", " ").split():
            ip, _, zone = word.partition("%")
            ip = _parse_ip(ip)
            if ip is not None and zone:
                found.add((ip, zone))
        return found
    try:
        done = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return set()
    if done.returncode != 0:
        return set()
    for line in done.stdout.splitlines():
        words = line.split()
        if len(words) >= 4 and words[2] == "inet6":
            ip = _parse_ip(words[3])
            if ip is not None:
                found.add((ip, words[1].split("@", 1)[0]))
    return found


def _is_local_ip(ip, addresses) -> bool:
    if ip.is_loopback:
        return True
    if ip.is_unspecified or ip.is_multicast:
        return False
    return ip in addresses


def _strict_ip(text):
    """The ipaddress object for exactly ``text``, or None. Nothing is stripped or cut off (no zone, no prefix, no brackets), and
    an IPv4-mapped IPv6 address is refused, so the address that was checked is the address that is connected to."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    return None if ip.version == 6 and ip.ipv4_mapped else ip


def local_address(host: str, env=None) -> bool:
    """True for the literal name localhost, a loopback IP literal, or an IP literal that is in this machine's interface address
    list. The text must be exactly an address (see _strict_ip). No other host name is accepted and no name is ever resolved
    here: a name that resolved to a local address at check time could resolve elsewhere when the connection is made (DNS
    rebinding). Any error is False."""
    if host == "localhost":
        return True
    ip = _strict_ip(host)
    if ip is None:
        return False
    try:
        return _is_local_ip(ip, set() if ip.is_loopback else interface_addresses(env))
    except (OSError, ValueError):
        return False


_NETLOC_RE = re.compile(r"(?:\[(?P<v6>[0-9A-Fa-f:.]+)(?:%(?P<zone>[A-Za-z0-9_.-]{1,15}))?\]|(?P<plain>[0-9A-Za-z.-]+))"
                        r"(?::(?P<port>[0-9]{1,5}))?")


def check_ha_url(url: str, env=None) -> str:
    """HOME_ASSISTANT_URL receives the Home Assistant administrator token and the new InfluxDB write token, so it must be
    Home Assistant on this machine: http(s) to a loopback host or an address of this machine, no user info, no query.

    Returns the CANONICAL URL, built from the parsed address (``str(ip)``, brackets for IPv6, scheme and port kept, nothing
    else), and every request to Home Assistant uses only that URL: the host text that was validated is never reused. The
    host must be exactly an IP literal or the name localhost (which becomes 127.0.0.1). A ``%zone`` is accepted only on a
    bracketed IPv6 link-local literal, as an interface name of this machine that carries that address; ``/`` and ``%`` in any
    other form are refused, and so are non-canonical IPv4 forms (``0x7f.1``) and IPv4-mapped IPv6."""
    shown = clean(url, 80)
    bad = Fail("HOME_ASSISTANT_URL is not a valid URL")
    if not isinstance(url, str) or not url.isascii() or not url.isprintable() or any(c in url for c in " \\?#"):
        raise bad
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise bad
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise Fail("HOME_ASSISTANT_URL must start with http:// or https:// and name a host")
    if "@" in parts.netloc:
        raise Fail("HOME_ASSISTANT_URL must not contain a user name or password")
    if parts.path not in ("", "/"):
        raise Fail("HOME_ASSISTANT_URL must be only the scheme, host and port of Home Assistant")
    m = _NETLOC_RE.fullmatch(parts.netloc)
    if not m or (m.group("port") and not 0 < int(m.group("port")) < 65536):
        raise Fail(f"HOME_ASSISTANT_URL ({shown}) has a host or port that is not valid; use an IP address of this machine "
                   "(for example http://127.0.0.1:8123), with a % interface name only on a bracketed IPv6 link-local address")
    port = f":{m.group('port')}" if m.group("port") else ""
    zone = m.group("zone")
    if m.group("plain") is not None:
        text = m.group("plain")
        ip = ipaddress.IPv4Address("127.0.0.1") if text.lower() == "localhost" else _strict_ip(text)
        if ip is None or ip.version != 4:
            raise Fail(f"HOME_ASSISTANT_URL ({shown}) uses a host name or a non-canonical address; use an IP address of this "
                       "machine written in full (for example http://127.0.0.1:8123) or the literal name localhost. Host names "
                       "are refused because the name could resolve elsewhere when the connection is made and the tokens "
                       "would be sent there")
        host = str(ip)
    else:
        ip = _strict_ip(m.group("v6"))
        if ip is None or ip.version != 6:
            raise Fail(f"HOME_ASSISTANT_URL ({shown}) has a bracketed host that is not a plain IPv6 address")
        host = f"[{ip}]"
    if zone is not None:
        if not ip.is_link_local or (ip, zone) not in interface_zone_pairs(env):
            raise Fail(f"HOME_ASSISTANT_URL ({shown}) has a % interface name that is not an interface of this machine "
                       "carrying that IPv6 link-local address")
        host = f"[{ip}%{zone}]"
    if not local_address(str(ip), env):
        raise Fail(f"HOME_ASSISTANT_URL ({shown}) is not on this machine; the Home Assistant administrator token and the new "
                   "InfluxDB write token are only sent to a loopback address or an address of this machine. Set HOME_ASSISTANT_URL "
                   "to Home Assistant on this machine (for example http://127.0.0.1:8123)")
    return f"{parts.scheme}://{host}{port}"


def need_influx(c):
    if not (c["admin"] and c["org"]):
        raise Fail("the InfluxDB settings are incomplete (INFLUXDB_TOKEN or INFLUXDB_ORG is missing)")
    if not influx_tokens.BUCKET_RE.fullmatch(c["bucket"]):
        raise Fail("INFLUXDB_HOME_ASSISTANT_BUCKET is not a usable bucket name")


def norm_url(url) -> str:
    return str(url or "").strip().rstrip("/").lower()


def package_text() -> str:
    domains = "".join(f"      - {d}\n" for d in EXCLUDED_DOMAINS)
    return ("# Generated by `sudo vesselstackctl ha-influx enable`. Do not edit: it is rewritten by that command and\n"
            "# removed by `sudo vesselstackctl ha-influx disable`.\n"
            "# Only the naming and the filters are here: every entity becomes one InfluxDB measurement named after its\n"
            "# entity_id (field \"value\"), which is what Boat Chat reads. The connection (URL, bucket, write token) is the\n"
            "# InfluxDB entry in Home Assistant (Settings > Devices & services). This file is only valid while that entry\n"
            "# exists; never leave it in place without the entry.\n"
            "influxdb:\n"
            "  measurement_attr: entity_id\n"
            "  exclude:\n"
            "    domains:\n" + domains)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- state: config/ha-setup.json "influx" section ----------------------------------------------

def influx_state(root) -> dict:
    state = hasetup.load_state(root)
    sec = (state or {}).get("influx")
    return dict(sec) if isinstance(sec, dict) else {}


def put_influx_state(root, section):
    """Store (or, with None, drop) the section; the starter's own keys are left alone. A file that only held
    the section is removed with it."""
    state = hasetup.load_state(root) or {"schema": hasetup.STATE_SCHEMA}
    if section is None:
        state.pop("influx", None)
    else:
        state["influx"] = section
    if set(state) <= {"schema"}:
        try:
            os.unlink(Path(root) / hasetup.STATE_REL)
        except FileNotFoundError:
            pass
        return
    hasetup.save_state(root, state)


# --- reading Home Assistant's files ------------------------------------------------------------

def read_entries(tree) -> list:
    """The influxdb config entries from .storage/core.config_entries (needs root to read). Tokens stay in memory."""
    try:
        raw = tree.read(ENTRIES_REL, limit=64 << 20)
    except PermissionError:
        raise Fail("cannot read Home Assistant's .storage without root; rerun with sudo")
    except OSError as exc:
        raise Fail(f"cannot read Home Assistant's config entries: {exc.strerror}")
    if raw is None:
        return []
    try:
        doc = json.loads(raw.decode("utf-8"))
        items = doc["data"]["entries"]
    except (ValueError, KeyError, TypeError):
        raise Fail("Home Assistant's core.config_entries is not readable JSON")
    found = []
    for item in items:
        if not isinstance(item, dict) or item.get("domain") != "influxdb":
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        found.append({"entry_id": clean(item.get("entry_id", ""), 64), "source": clean(item.get("source", ""), 32),
                      "disabled_by": item.get("disabled_by"), "api_version": clean(data.get("api_version", ""), 16),
                      "bucket": clean(data.get("bucket", ""), 80), "url": clean(data.get("url", ""), 200),
                      "organization": clean(data.get("organization", ""), 80), "verify_ssl": data.get("verify_ssl"),
                      "has_token": bool(data.get("token")), "_token": str(data.get("token", ""))})
    return found


def reconciled_entries(ha, tree, wait=None) -> list:
    """The InfluxDB entries as Home Assistant has them NOW. Home Assistant writes .storage/core.config_entries a few seconds after
    an entry is created or deleted, so the file alone can show an entry that is already gone or miss one that was just made.
    Existence, entry_id, state and disabled_by come from the REST list; the entry data (url, bucket, organisation, token) can only
    come from the file, so when the two disagree on which entries exist the file is re-read until they agree. If they never do,
    nothing is decided from stale data."""
    wait = RECONCILE_WAIT if wait is None else wait
    deadline = time.monotonic() + wait
    while True:
        live = {e["entry_id"]: e for e in ha.live_entries()}
        stored = read_entries(tree)
        if set(live) == {e["entry_id"] for e in stored}:
            merged = []
            for e in stored:
                item = dict(e)
                item["disabled_by"] = live[e["entry_id"]].get("disabled_by")
                item["source"] = clean(live[e["entry_id"]].get("source", item["source"]), 32)
                item["state"] = clean(live[e["entry_id"]].get("state", ""), 32)
                merged.append(item)
            return merged
        if time.monotonic() >= deadline:
            raise Fail(NOT_SAVED_MESSAGE)
        time.sleep(0.5)


def is_ours(entry, c, section=None) -> bool:
    """An API v2 entry for VesselStack's bucket at VesselStack's InfluxDB URL, or the entry this tool recorded (its entry_id in
    the state) for that bucket even when the URL has changed since (VESSELSTACK_DATA_BIND_ADDRESS)."""
    if entry["api_version"] != "2" or entry["bucket"] != c["bucket"]:
        return False
    if norm_url(entry["url"]) == norm_url(c["entry_url"]):
        return True
    return bool(section and section.get("entry_id") and entry["entry_id"] == section["entry_id"])


YAML_KEY = re.compile(r"""^\s*["']?influxdb["']?\s*:""")
YAML_TOP = re.compile(r"""^["']?influxdb["']?\s*:""")


def _scan(text, pattern, skip_block=False) -> bool:
    inside = False
    for line in text.splitlines():
        if skip_block:
            if line.startswith("# BEGIN VESSELSTACK MANAGED"):
                inside = True
                continue
            if line.startswith("# END VESSELSTACK MANAGED"):
                inside = False
                continue
            if inside:
                continue
        if pattern.match(line):
            return True
    return False


INCLUDE_REF = re.compile(r"""!include(?:_dir_(?:merge_)?(?:named|list))?\s+["']?([A-Za-z0-9_][A-Za-z0-9_./-]*)["']?\s*(?:#.*)?$""")
SCAN_FILES_MAX = 400


def _plain_rel(path) -> bool:
    return bool(path) and not path.startswith("/") and ".." not in path.split("/")


def _referenced_files(base, text) -> list:
    """Relative YAML files that configuration.yaml (outside the managed block) includes, directly or by directory, when the
    reference is a plain relative path. Directories are walked without following links, to a bounded size."""
    found = []
    inside = False
    for line in text.splitlines():
        if line.startswith("# BEGIN VESSELSTACK MANAGED"):
            inside = True
            continue
        if line.startswith("# END VESSELSTACK MANAGED"):
            inside = False
            continue
        if inside or line.lstrip().startswith("#"):
            continue
        m = INCLUDE_REF.search(line.rstrip())
        if not m or not _plain_rel(m.group(1).strip("/")):
            continue
        rel = m.group(1).strip("/")
        target = base / rel
        if target.is_symlink():
            continue
        if target.is_file() and rel.endswith((".yaml", ".yml")):
            found.append(rel)
        elif target.is_dir():
            for root, dirs, files in os.walk(target, followlinks=False):
                dirs[:] = sorted(d for d in dirs if not (Path(root) / d).is_symlink())[:50]
                depth = len(Path(root).relative_to(target).parts)
                if depth > 4:
                    dirs[:] = []
                for name in sorted(files):
                    if name.endswith((".yaml", ".yml")) and not (Path(root) / name).is_symlink():
                        found.append(str((Path(root) / name).relative_to(base)))
                if len(found) > SCAN_FILES_MAX:
                    break
    return found[:SCAN_FILES_MAX]


def user_yaml(data) -> list:
    """Files (relative names) where the owner has their own influxdb: key, at any depth (a package key's own key counts).
    Best effort: configuration.yaml (outside the managed block), the top-level YAML files (top-level key only), the files in
    packages/ and vesselstack/packages/, and the plain relative files and directories that configuration.yaml includes."""
    base = Path(data) / hasetup.HA_DIR
    hits = []
    seen = set()
    tree = Tree(data)

    def look(rel, pattern):
        if rel in seen or rel == PKG_REL:
            return
        seen.add(rel)
        try:
            raw = tree.read(rel)
        except (Unsafe, Fail, OSError):
            return
        if raw is not None and _scan(raw.decode("utf-8", "replace"), pattern):
            hits.append(clean(rel, 100))
    try:
        cur = tree.read("configuration.yaml")
    except (Unsafe, Fail, OSError):
        cur = None
    seen.add("configuration.yaml")
    text = cur.decode("utf-8", "replace") if cur is not None else ""
    if cur is not None and _scan(text, YAML_KEY, skip_block=True):
        hits.append("configuration.yaml")
    for sub in ("", "packages", "vesselstack/packages"):
        folder = base / sub if sub else base
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith((".yaml", ".yml")))
        except OSError:
            continue
        for name in names:
            look(f"{sub}/{name}" if sub else name, YAML_KEY if sub else YAML_TOP)
    for rel in _referenced_files(base, text):
        look(rel, YAML_KEY)
    return hits


def package_status(tree, section) -> str:
    """missing | as generated | edited."""
    try:
        current = tree.read(PKG_REL)
    except (Unsafe, Fail):
        return "edited"
    if current is None:
        return "missing"
    recorded = (section.get("files") or {}).get(PKG_REL) or sha(package_text().encode())
    return "as generated" if sha(current) == recorded else "edited"


# --- InfluxDB -----------------------------------------------------------------------------------

def influx_ok_for_noop(c, section, entry) -> bool:
    """Read-only: exactly one active authorization with our description and one write permission, its id the recorded
    one, and its token the one in Home Assistant's entry."""
    dp = datapath()
    try:
        org_id, ids = influx_tokens.find_buckets(dp, c["base"], c["admin"], c["org"], [c["bucket"]])
        existing = influx_tokens.list_by_description(dp, c["base"], c["admin"], org_id, DESCRIPTION)
    except (influx_tokens.MintError, urllib.error.URLError, OSError, ValueError):
        return False
    if len(existing) != 1:
        return False
    auth = existing[0]
    return (auth.get("status", "active") == "active" and bool(entry["_token"])
            and (auth.get("token") == entry["_token"] or (not auth.get("token") and write_probe(c, entry["_token"])))
            and influx_tokens.perm_key(auth.get("permissions") or [])
            == influx_tokens.perm_key(influx_tokens.write_permissions(org_id, ids[0]))
            and (not section.get("auth_id") or section.get("auth_id") == auth.get("id")))


def write_probe(c, token) -> bool:
    """True when ``token`` can write to the bucket (an empty write: 204) and can NOT read it (a query is refused: 401/403, or 404 because a write-only token cannot see the bucket).
    InfluxDB 2.9 does not return token values in authorization listings, so this is how a stored token is recognised as
    still the write-only one: a hand-made or administrator token can write too, but it can also read."""
    if not token:
        return False
    org = _q(c["org"])
    req = urllib.request.Request(f"{c['base']}/api/v2/write?org={org}&bucket={_q(c['bucket'])}",
                                 data=b"", method="POST", headers={"Authorization": f"Token {token}"})
    try:
        with influx_tokens.OPENER.open(req, timeout=15) as response:
            if response.status != 204:
                return False
    except (urllib.error.URLError, OSError, ValueError):
        return False
    flux = f'from(bucket: "{c["bucket"]}") |> range(start: -1m) |> limit(n: 1)'
    req = urllib.request.Request(f"{c['base']}/api/v2/query?org={org}", data=json.dumps({"query": flux, "type": "flux"}).encode(),
                                 method="POST", headers={"Authorization": f"Token {token}", "Accept": "application/csv",
                                                         "Content-Type": "application/json"})
    try:
        with influx_tokens.OPENER.open(req, timeout=15):
            return False
    except urllib.error.HTTPError as exc:
        return exc.code in (401, 403, 404)   # InfluxDB 2.9 answers 404 (bucket not found) to a write-only token
    except (urllib.error.URLError, OSError, ValueError):
        return False


def count_points(c, minutes):
    """Points in the bucket in the last ``minutes`` (INFLUXDB_READ_TOKEN), None when that cannot be told."""
    token = c["read_token"]
    if not token or not c["org"]:
        return None
    flux = (f'from(bucket: "{c["bucket"]}") |> range(start: -{int(minutes)}m) |> filter(fn: (r) => r._field == "value") '
            f'|> group() |> count()')
    req = urllib.request.Request(f"{c['base']}/api/v2/query?org={_q(c['org'])}",
                                 data=json.dumps({"query": flux, "type": "flux"}).encode(), method="POST",
                                 headers={"Authorization": f"Token {token}", "Accept": "application/csv",
                                          "Content-Type": "application/json"})
    try:
        with influx_tokens.OPENER.open(req, timeout=20) as response:
            text = response.read(1 << 20).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    total, col = 0, None
    for row in text.splitlines():
        cells = row.split(",")
        if "_value" in cells:
            col = cells.index("_value")
        elif col is not None and len(cells) > col and cells[col].strip().isdigit():
            total += int(cells[col])
    return total


# --- Home Assistant REST -----------------------------------------------------------------------

class HA:
    def __init__(self, base, token):
        if not HA_TOKEN_RE.match(token or ""):
            raise Fail("that does not look like a Home Assistant long-lived access token")
        self.base, self.token = check_ha_url(base), token   # the canonical URL: the only one ever connected to
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), influx_tokens.NoRedirect)

    def call(self, method, path, body=None, timeout=60, expect=None):
        """(status, parsed JSON). A connection that breaks mid-answer (http.client errors) counts as no answer (Transport). With
        ``expect=dict`` an answer that is not a JSON object is a clean Fail."""
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=timeout) as response:
                status, raw = response.status, response.read(4 << 20)
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read(1 << 20)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise Transport(f"cannot reach Home Assistant at {clean(self.base)}: {clean(getattr(exc, 'reason', exc))}")
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        if expect is not None and not isinstance(body, expect):
            raise Fail(f"Home Assistant answered {status} with something unexpected instead of a JSON object")
        return status, body

    def validate(self):
        """The token is valid, belongs to an administrator, and Home Assistant has the InfluxDB config flow."""
        status, _ = self.call("GET", "/api/")
        if status != 200:
            raise Fail("Home Assistant rejected that token (create a long-lived access token on your profile page and paste it)")
        # Admin-only and read-only in effect; its body can carry resolved secrets, so only the status is used.
        status, _ = self.call("POST", "/api/config/core/check_config", {})
        if status in (401, 403):
            raise Fail("that Home Assistant token does not belong to an administrator; use an administrator's long-lived token")
        if status != 200:
            raise Fail(f"Home Assistant answered {status} to the administrator check")
        status, handlers = self.call("GET", "/api/config/config_entries/flow_handlers?type=integration")
        if status != 200 or not isinstance(handlers, list) or "influxdb" not in handlers:
            raise Fail("this Home Assistant version has no UI setup for InfluxDB (an older HOMEASSISTANT_VERSION override); "
                       "update Home Assistant, or configure the influxdb: section yourself")

    def entries(self):
        status, body = self.call("GET", "/api/config/config_entries/entry?domain=influxdb")
        return body if status == 200 and isinstance(body, list) else []

    def live_entries(self):
        """Home Assistant's own, current list of its InfluxDB entries (entry_id, domain, title, source, state, disabled_by; never
        the entry data). Unlike entries(), an answer that is not a list is a failure rather than 'none'."""
        status, body = self.call("GET", "/api/config/config_entries/entry?domain=influxdb")
        if status in (401, 403):
            raise Fail("Home Assistant rejected that token (create a long-lived access token on your profile page and paste it)")
        if status != 200 or not isinstance(body, list):
            raise Fail(f"Home Assistant answered {status} to the list of its InfluxDB entries")
        return [e for e in body if isinstance(e, dict) and e.get("domain", "influxdb") == "influxdb" and e.get("entry_id")]

    def wait_loaded(self, entry_id, seconds=30):
        state = ""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for e in self.entries():
                if e.get("entry_id") == entry_id:
                    state = e.get("state", "")
            if state == "loaded":
                return state
            if state in ("setup_error", "setup_retry", "not_loaded", "failed_unload", "migration_error"):
                time.sleep(1)
            else:
                time.sleep(0.5)
        return state or "unknown"

    def drop_flow(self, flow_id):
        try:
            self.call("DELETE", f"/api/config/config_entries/flow/{_q(flow_id)}")
        except Fail:
            pass

    def _flow_fail(self, body, flow_id):
        errors = body.get("errors") if isinstance(body, dict) else None
        reason = (errors or {}).get("base") or (body.get("reason") if isinstance(body, dict) else "") or "unknown"
        self.drop_flow(flow_id)
        raise Fail(f"Home Assistant's InfluxDB setup was refused ({clean(reason, 60)})")

    def create_entry(self, data) -> str:
        status, flow = self.call("POST", "/api/config/config_entries/flow", {"handler": "influxdb"}, expect=dict)
        if status in (401, 403):
            raise Fail("that Home Assistant token does not belong to an administrator")
        if status != 200 or not isinstance(flow, dict):
            raise Fail(f"Home Assistant refused to start the InfluxDB setup ({status})")
        if flow.get("type") == "abort":
            raise Fail(f"Home Assistant's InfluxDB setup was refused ({clean(flow.get('reason', 'aborted'), 60)})")
        fid = flow.get("flow_id", "")
        if flow.get("type") == "menu":
            status, flow = self.call("POST", f"/api/config/config_entries/flow/{_q(fid)}", {"next_step_id": "configure_v2"}, expect=dict)
        if status != 200 or flow.get("type") != "form":
            self._flow_fail(flow, fid)
        status, flow = self.call("POST", f"/api/config/config_entries/flow/{_q(fid)}", data, expect=dict)
        if status != 200 or flow.get("type") != "create_entry":
            self._flow_fail(flow, fid)
        entry_id = ((flow.get("result") or {}).get("entry_id")) if isinstance(flow.get("result"), dict) else None
        if not entry_id:
            raise Fail("Home Assistant created the InfluxDB entry but did not report its id")
        return str(entry_id)

    def reconfigure(self, entry_id, data):
        status, flow = self.call("POST", "/api/config/config_entries/flow", {"handler": "influxdb", "entry_id": entry_id}, expect=dict)
        if status != 200 or not isinstance(flow, dict) or flow.get("type") != "form":
            raise Fail(f"Home Assistant refused to reconfigure the InfluxDB entry ({status})")
        fid = flow.get("flow_id", "")
        status, flow = self.call("POST", f"/api/config/config_entries/flow/{_q(fid)}", data, expect=dict)
        if status != 200 or flow.get("type") != "abort" or flow.get("reason") != "reconfigure_successful":
            self._flow_fail(flow, fid)

    def delete_entry(self, entry_id) -> bool:
        status, _ = self.call("DELETE", f"/api/config/config_entries/entry/{_q(entry_id)}")
        if status in (401, 403):
            raise Fail("that Home Assistant token does not belong to an administrator")
        if status == 404:
            return False
        if status != 200:
            raise Fail(f"Home Assistant answered {status} when removing the InfluxDB entry")
        return True


def read_ha_token() -> str:
    """The Home Assistant admin token: one line on standard input. Never an argument, never stored."""
    line = sys.stdin.readline()
    token = line.strip()
    if not token:
        raise Fail("no Home Assistant token was given")
    return token


def entry_payload(c, token) -> dict:
    return {"url": c["entry_url"], "verify_ssl": c["entry_url"].lower().startswith("https://"),
            "organization": c["org"], "bucket": c["bucket"], "token": token}


# --- commands ----------------------------------------------------------------------------------

def _result(args, values):
    hasetup._write_result(getattr(args, "result", ""), values)


def analyse(args, c, ha=None):
    tree = Tree(args.data)
    section = influx_state(args.root)
    entries = reconciled_entries(ha, tree) if ha is not None else read_entries(tree)
    ours = [e for e in entries if is_ours(e, c, section)]
    foreign = [e for e in entries if not is_ours(e, c, section)]
    return {"tree": tree, "section": section, "entries": entries, "ours": ours, "foreign": foreign,
            "pkg": package_status(tree, section), "yaml": user_yaml(args.data), "block": args.block_state}


def print_user_managed_yaml(c, files):
    print("Home Assistant: your configuration has its own influxdb: section ("
          + ", ".join(files) + "), so VesselStack made NO change.\n"
          "Keep it as it is. To record into the VesselStack bucket (what Boat Chat reads), it needs:\n"
          f"    bucket: {c['bucket']}   (organisation {clean(c['org'], 80)}, InfluxDB at {clean(c['entry_url'], 200)})\n"
          "    measurement_attr: entity_id\n"
          "and a token with write access to that one bucket (create it in the InfluxDB UI under Load Data > API Tokens).\n"
          "Home Assistant's YAML connection settings are deprecated; prefer removing the section and running this command again.")


def print_user_managed_entry(c, entries):
    print("Home Assistant: an InfluxDB integration is already set up and it does not point at VesselStack's bucket:")
    for e in entries:
        print(f"    bucket {clean(e['bucket']) or '?'} at {clean(e['url']) or '?'} (api version {clean(e['api_version']) or '?'})")
    print("VesselStack made NO change. Home Assistant allows only one InfluxDB entry. To use VesselStack's bucket instead, "
          "remove that entry in Settings > Devices & services > InfluxDB, then run this command again. VesselStack's bucket is "
          f"{c['bucket']} at {c['entry_url']}.")


DISABLED_MESSAGE = ("the InfluxDB entry is disabled; enable it in Settings > Devices & services, then run this command again "
                    "(VesselStack made NO change)")


BLOCK_OK = ("managed", "manual-wired")   # the packages block is ours, or the owner wired vesselstack/packages/influxdb.yaml in themselves


def stale_entry(entry, c) -> bool:
    """The entry's URL or organisation is not what VesselStack uses now (for example VESSELSTACK_DATA_BIND_ADDRESS changed)."""
    return norm_url(entry["url"]) != norm_url(c["entry_url"]) or entry["organization"] != c["org"]


def decide(a, c):
    """The action enable would take: conflict-yaml, conflict-entry, conflict-disabled, noop, repair-block, reconfigure, adopt,
    create. Nothing is a noop unless the packages block is in place (a missing block means the filters are never loaded)."""
    if a["yaml"]:
        return "conflict-yaml"
    if a["foreign"] or len(a["ours"]) > 1:
        return "conflict-entry"
    if a["ours"]:
        entry = a["ours"][0]
        sec = a["section"]
        if entry["disabled_by"]:
            return "conflict-disabled"
        if stale_entry(entry, c):
            return "reconfigure"
        if (a["pkg"] == "as generated" and sec.get("enabled") and sec.get("entry_id") == entry["entry_id"]
                and influx_ok_for_noop(c, sec, entry)):
            return "noop" if a["block"] in BLOCK_OK else "repair-block"
        return "adopt"
    return "create"


def cmd_plan(args):
    c = cfg()
    need_influx(c)
    ha = None
    if getattr(args, "ha_token_stdin", False):   # the live entry list needs the administrator token
        ha = HA(c["ha_url"], read_ha_token())
    a = analyse(args, c, ha)
    action = decide(a, c)
    values = {"ACTION": action, "PKG": a["pkg"], "ENTRY_ID": (a["ours"][0]["entry_id"] if a["ours"] else ""),
              "STATE_ENTRY_ID": a["section"].get("entry_id", ""), "ENABLED": 1 if a["section"].get("enabled") else 0}
    if action == "conflict-yaml":
        print_user_managed_yaml(c, a["yaml"])
        _result(args, values)
        return EXIT_USER_MANAGED
    if action == "conflict-entry":
        print_user_managed_entry(c, a["foreign"] + (a["ours"] if len(a["ours"]) > 1 else []))
        _result(args, values)
        return EXIT_USER_MANAGED
    if action == "conflict-disabled":
        print(DISABLED_MESSAGE)
        _result(args, values)
        return EXIT_USER_MANAGED
    if action == "noop":
        print("Home Assistant history in InfluxDB is already set up and matches; nothing to change.")
    elif action == "repair-block":
        print("Home Assistant history in InfluxDB is set up, but the packages block that loads the filters package is missing from "
              "configuration.yaml; it will be added again (no change to the entry or the token).")
    elif action == "reconfigure":
        e = a["ours"][0]
        print(f"Home Assistant's InfluxDB entry for bucket {c['bucket']} points at {clean(e['url']) or '?'} (organisation "
              f"{clean(e['organization']) or '?'}), not at VesselStack's InfluxDB {clean(c['entry_url'], 200)}: it will be reconfigured "
              "(URL, organisation and a write-only token); the filters package is written.")
    elif action == "adopt":
        e = a["ours"][0]
        print(f"Home Assistant already has an InfluxDB entry for bucket {c['bucket']} (source {clean(e['source']) or '?'}): it will be "
              "adopted and given a write-only token; the filters package is written (package file: " + a["pkg"] + ").")
    else:
        print(f"Would: write the filters package {PKG_REL}, make a write-only InfluxDB token for bucket {c['bucket']}, and create "
              "the InfluxDB entry in Home Assistant (needs a Home Assistant administrator's long-lived access token, used once).")
    _result(args, values)
    return 0


def cmd_status(args):
    c = cfg()
    tree = Tree(args.data)
    section = influx_state(args.root)
    entries = read_entries(tree)
    pkg = package_status(tree, section)
    print("Home Assistant history in InfluxDB: " + ("set up" if section.get("enabled") else "not set up")
          + f" (setting HOMEASSISTANT_INFLUXDB={c['env'].get('HOMEASSISTANT_INFLUXDB', 'false') or 'false'})")
    if not entries:
        print("  InfluxDB entry in Home Assistant: none")
    for e in entries:
        mark = "VesselStack's bucket" if is_ours(e, c, section) else "NOT VesselStack's bucket"
        print(f"  InfluxDB entry: source {clean(e['source']) or '?'}, bucket {clean(e['bucket']) or '?'}, url {clean(e['url']) or '?'} ({mark})"
              + (", disabled" if e["disabled_by"] else ""))
    print(f"  {PKG_REL}: {pkg}")
    print(f"  configuration.yaml: {args.block_state or 'unknown'}")
    for name in user_yaml(args.data):
        print(f"  your own influxdb: section in {clean(name, 100)}")
    if PENDING_PATH(args.root).exists():
        print("  an InfluxDB token revoke is pending (it is retried by the next ha-influx command)")
    return 0


def PENDING_PATH(root) -> Path:
    return Path(root) / PENDING_REL


def cmd_check(args):
    """Doctor and installer: warn-only, read-only, no Home Assistant token."""
    c = cfg()
    setting = args.setting == "true"
    tree = Tree(args.data)
    section = influx_state(args.root)
    pending = PENDING_PATH(args.root).exists()
    try:
        entries = read_entries(tree)
    except Fail as exc:
        if setting or section.get("enabled"):
            print(f"WARN Home Assistant history in InfluxDB: {clean(exc, 300)}", file=sys.stderr)
        return 0
    pkg = package_status(tree, section)
    ours = [e for e in entries if is_ours(e, c, section)]
    warns = []
    fix = "sudo vesselstackctl ha-influx enable"
    if pending:
        warns.append("an InfluxDB token revoke is still pending (InfluxDB was unreachable). Fix: sudo vesselstackctl ha-influx disable")
    if pkg != "missing" and not ours:
        warns.append(f"{PKG_REL} exists but Home Assistant has no InfluxDB entry for VesselStack's bucket: the next Home Assistant "
                     f"restart would try a broken YAML import and raise a repair. VesselStack moves the file aside before any restart it "
                     f"performs itself (it is healed at the next restart or start); a restart you do by hand (docker restart) is not covered. "
                     f"Fix now: {fix} (or remove the file: sudo vesselstackctl ha-influx disable)")
    elif setting:
        if not ours:
            warns.append(f"HOMEASSISTANT_INFLUXDB=true but Home Assistant has no InfluxDB entry for VesselStack's bucket. Fix: {fix}")
        elif ours[0]["disabled_by"]:
            warns.append(f"the InfluxDB entry in Home Assistant is disabled. Fix: enable it in Settings > Devices & services, or {fix}")
        if ours and pkg == "missing":
            warns.append(f"{PKG_REL} is missing, so measurements would be named by unit instead of entity_id. Fix: {fix}")
        elif ours and args.block_state and args.block_state not in BLOCK_OK:
            warns.append(f"the packages block that loads {PKG_REL} is missing from configuration.yaml ({clean(args.block_state, 30)}), "
                         f"so the filters and the entity_id naming are not applied. Fix: {fix}")
        elif pkg == "edited":
            warns.append(f"{PKG_REL} was edited (it is generated). Fix: {fix}")
        if args.log_problem:
            warns.append("Home Assistant's log reports InfluxDB write errors recently. Fix: sudo vesselstackctl logs homeassistant; then " + fix)
        if not warns and args.ha_started_at:
            try:
                started = datetime.datetime.strptime(args.ha_started_at[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
                up = (datetime.datetime.now(datetime.timezone.utc) - started).total_seconds() / 60
            except ValueError:
                up = 0
            if up > POINTS_WINDOW_MIN:
                points = count_points(c, POINTS_WINDOW_MIN)
                if points == 0:
                    warns.append(f"no Home Assistant points reached InfluxDB bucket {c['bucket']} in the last {POINTS_WINDOW_MIN} minutes "
                                 f"although Home Assistant has been up longer. Fix: sudo vesselstackctl logs homeassistant; then {fix}")
    elif not setting and not section.get("enabled") and not ours and pkg == "missing" and not warns:
        return 0
    for line in warns:
        print(f"WARN Home Assistant history in InfluxDB: {line}", file=sys.stderr)
    if not warns and setting:
        print(f"OK   Home Assistant history in InfluxDB: entry present, filters package {pkg}")
    if not warns and not setting and section.get("enabled"):
        print("OK   Home Assistant history in InfluxDB is set up (the setting HOMEASSISTANT_INFLUXDB is false: run the installer or enable to align them)")
    return 0


EDITED_KEEP = 5


def keep_edited_copy(backup, current) -> str:
    """A root-only (0600) copy of an edited filters package in the backup directory; only the newest EDITED_KEEP are kept.
    Returns the file name, or "" when there is no backup directory to put it in."""
    if not backup or current is None:
        return ""
    folder = hasetup.open_backup(backup)
    name = f"influxdb.yaml.edited.{int(time.time())}"
    hasetup._write_plain(folder / name, current, 0o600)
    try:
        olds = sorted((p for p in folder.glob("influxdb.yaml.edited.*") if p.is_file() and not p.is_symlink()),
                      key=lambda p: (p.stat().st_mtime, p.name))
    except OSError:
        return name
    for old in olds[:-EDITED_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return name


def _recorded_sha(section) -> str:
    return (section.get("files") or {}).get(PKG_REL) or sha(package_text().encode())


def write_package(args):
    """Write the filters package. State is recorded first as pending so a crash leaves a trace the doctor reports. A file the
    owner edited is copied (0600) to the backup directory before it is overwritten."""
    tree = Tree(args.data)
    created: list = []
    data = package_text().encode()
    section = influx_state(args.root)
    try:
        prior = tree.read(PKG_REL)
    except (Unsafe, Fail):
        prior = None
    if args.prior_out and prior is not None:   # what is there now, so a rollback can put it back
        hasetup._write_plain(Path(args.prior_out), prior, 0o600)
    if prior is not None and sha(prior) != _recorded_sha(section) and sha(prior) != sha(data):
        kept = keep_edited_copy(args.backup, prior)
        if kept:
            print(f"  {PKG_REL} had been edited; a copy is in the root-only backup directory ({kept})")
    if not section.get("enabled"):
        section["enabled"] = False
        section["pending"] = True
    section["files"] = {PKG_REL: sha(data)}
    section["created_dirs"] = sorted(set((section.get("created_dirs") or []) + created))
    put_influx_state(args.root, section)
    tree.write(PKG_REL, data, 0o644, created)
    section["created_dirs"] = sorted(set(section["created_dirs"] + created))
    put_influx_state(args.root, section)
    print(f"  Wrote {PKG_REL}")


def cmd_package_write(args):
    write_package(args)
    return 0


def remove_package(args, keep_state=False, quiet=False):
    """Remove the filters package (a copy of an edited file is kept in the backup directory) and its record."""
    tree = Tree(args.data)
    section = influx_state(args.root)
    try:
        current = tree.read(PKG_REL)
    except (Unsafe, Fail):
        current = None
    if current is not None and sha(current) != _recorded_sha(section) and args.backup:
        keep_edited_copy(args.backup, current)
        print(f"  {PKG_REL} had been edited; a copy is in the root-only backup directory {args.backup}")
    tree.remove(PKG_REL)
    for rel in sorted(section.get("created_dirs") or [], key=lambda d: -d.count("/")):
        tree.rmdir_if_empty(rel)
    if section.get("enabled") and not keep_state:
        section["files"] = {}
        section["pending"] = False
        put_influx_state(args.root, section)
    elif not section.get("enabled"):
        put_influx_state(args.root, None)
    if not quiet:
        print(f"  Removed {PKG_REL}")


def cmd_package_remove(args):
    remove_package(args, keep_state=args.keep_state)
    return 0


def cmd_guard(args):
    """Heal the one dangerous state: the filters package without a matching, enabled InfluxDB entry in Home Assistant, which
    makes Home Assistant try a failing YAML import at its next start (an error repair) and lose the filters and naming.
    Run before every Home Assistant restart or recreate that VesselStack performs and at the start of every mutating
    ha-influx command. It does nothing, and prints nothing, when the package does not exist. The package is moved aside (an
    edited one keeps a 0600 copy); the result file says whether the shared packages block may now go (BLOCK_STRIP=1)."""
    tree = Tree(args.data)
    try:
        current = tree.read(PKG_REL)
    except (Unsafe, Fail):
        print(f"WARN Home Assistant history in InfluxDB: {PKG_REL} is not a plain file, so it was left alone; remove it by hand if "
              "Home Assistant has no InfluxDB entry", file=sys.stderr)
        return 0
    if current is None:
        return 0
    section = influx_state(args.root)
    try:
        c = cfg()
        entries = read_entries(tree)
    except Fail as exc:
        print(f"WARN Home Assistant history in InfluxDB: cannot tell whether {PKG_REL} still has its InfluxDB entry ({clean(exc, 200)}); "
              "left as it is", file=sys.stderr)
        return 0
    if any(not e["disabled_by"] for e in entries if is_ours(e, c, section)):
        return 0
    edited = sha(current) != _recorded_sha(section)
    if edited and not args.backup:
        print(f"WARN Home Assistant history in InfluxDB: {PKG_REL} has no InfluxDB entry but was edited and there is no backup "
              "directory for a copy; left as it is", file=sys.stderr)
        return 0
    copy = keep_edited_copy(args.backup, current) if edited else ""
    remove_package(args, keep_state=True, quiet=True)
    section = influx_state(args.root)
    if section:   # nothing is set up any more; the authorization id stays so that `disable` can still revoke the token
        section.update({"enabled": False, "pending": False, "files": {}, "healed": now()})
        put_influx_state(args.root, section)
    print("Home Assistant: moved the InfluxDB filters package aside (Home Assistant has no enabled InfluxDB entry for VesselStack's "
          "bucket, and a restart would raise an error repair)" + (f"; your edited copy is in the root-only backup directory as {copy}" if copy else "")
          + ". Set it up again with: sudo vesselstackctl ha-influx enable")
    _result(args, {"BLOCK_STRIP": 1})
    return 0


def _entry_known(args, c, tree):
    """(known, unsure, note): does Home Assistant have an InfluxDB entry for VesselStack's bucket. Judged from Home Assistant's live
    entry list when a token is given and Home Assistant answers (the saved file lags a minute or two behind a create or a delete,
    so a stale file can show an entry that is gone); otherwise from the saved file, and the note says so. ``unsure`` is an entry
    Home Assistant lists that the file does not hold yet, whose data therefore cannot be matched."""
    section = influx_state(args.root)
    note = "Home Assistant could not be asked, so this was judged from its saved entries file, which can lag behind"
    if getattr(args, "ha_token_stdin", False):
        try:
            live = {e["entry_id"] for e in HA(c["ha_url"], read_ha_token()).live_entries()}
        except Fail:
            live = None
        if live is not None:
            if not live:
                return False, False, ""
            try:
                stored = read_entries(tree)
            except (Fail, Unsafe):
                return False, True, ""
            if any(e["entry_id"] in live and is_ours(e, c, section) for e in stored):
                return True, False, ""
            return False, bool(live - {e["entry_id"] for e in stored}), ""
    try:
        return any(is_ours(e, c, section) for e in read_entries(tree)), False, note
    except (Fail, Unsafe):
        return False, False, note   # cannot tell: the safe direction is that no package outlives a missing entry


def cmd_package_rollback(args):
    """Undo the filters package after a failed enable, by ONE rule: remove it only when it did not exist before this run AND
    Home Assistant has no matching InfluxDB entry. Otherwise leave it, or put its prior content back. Exit 0 when nothing
    of this run's package is left (removed or restored), 4 when the package stays because the entry exists."""
    c = cfg()
    tree = Tree(args.data)
    existed = args.before in ("as generated", "edited")
    known, unsure, source = _entry_known(args, c, tree)
    if source:
        print(f"  {source}")
    entry = known or unsure or bool(args.entry_left)
    if existed:
        prior = None
        if args.prior and os.path.exists(args.prior) and os.path.getsize(args.prior):
            prior = Path(args.prior).read_bytes()
        if prior is not None and (tree.read(PKG_REL) or b"") != prior:
            tree.write(PKG_REL, prior, 0o644, [])
            print(f"  {PKG_REL} was put back as it was before this run")
        else:
            print(f"  {PKG_REL} existed before this run and was left as it is")
        if not entry:
            print("  Home Assistant has no InfluxDB entry for VesselStack's bucket (this was already so): run "
                  "`sudo vesselstackctl ha-influx enable` again, or `disable` to remove the file, before Home Assistant restarts")
        return 0
    if entry:
        print(f"  {PKG_REL} was left in place because Home Assistant " + ("has" if known else "may have")
              + " an InfluxDB entry for VesselStack's bucket (check Settings > Devices & services)")
        return 4
    try:
        present = tree.read(PKG_REL) is not None
    except (Unsafe, Fail):
        present = True
    if not present:
        return 0   # this run never got as far as writing it
    remove_package(args)
    print("  The filters package was removed again, so nothing is left half-way.")
    return 0


def cmd_others_remain(args):
    """Exit 0 when another managed package file than ``--who`` still needs the shared packages block."""
    state = hasetup.load_state(args.root) or {}
    starter = bool(state.get("files"))
    section = state.get("influx") or {}
    influx = bool(section.get("files")) or bool(section.get("enabled")) or bool(section.get("pending"))
    try:
        if Tree(args.data).read(PKG_REL) is not None:
            influx = True
    except (Unsafe, Fail, OSError):
        influx = True
    other = influx if args.who == "starter" else starter
    return 0 if other else 1


def _delete_auth(c, auth_id):
    influx_tokens.delete_authorization(datapath(), c["base"], c["admin"], auth_id)


def _prepare_write_token(c, current):
    """Reuse the single matching authorization, or CREATE a new one without deleting anything (the caller deletes the
    others once Home Assistant uses the new token). Returns the mint() shape plus ``others``: ids to delete afterwards."""
    dp = datapath()
    try:
        org_id, ids = influx_tokens.find_buckets(dp, c["base"], c["admin"], c["org"], [c["bucket"]])
        existing = influx_tokens.list_by_description(dp, c["base"], c["admin"], org_id, DESCRIPTION)
        perms = influx_tokens.write_permissions(org_id, ids[0])
        if (current and len(existing) == 1 and existing[0].get("status", "active") == "active"
                and (existing[0].get("token") == current or (not existing[0].get("token") and write_probe(c, current)))
                and influx_tokens.perm_key(existing[0].get("permissions") or []) == influx_tokens.perm_key(perms)):
            return {"token": current, "created": False, "id": existing[0].get("id", ""), "org_id": org_id, "bucket_ids": ids,
                    "others": []}
        made = influx_tokens.create_authorization(dp, c["base"], c["admin"], org_id, DESCRIPTION, perms, ids)
    except influx_tokens.MintError as exc:
        raise Fail(str(exc))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Fail("could not create the write-only InfluxDB token (is InfluxDB running?)") from exc
    made["others"] = [a["id"] for a in existing if a.get("id") and a["id"] != made["id"]]
    return made


def cmd_apply_entry(args):
    """Create (or reuse) the write token and create or reconfigure the Home Assistant entry; only then are the other
    authorizations with our description deleted. Admin token on stdin."""
    c = cfg()
    need_influx(c)
    ha = HA(c["ha_url"], read_ha_token())
    if not args.validated:   # enable validates the token (and Home Assistant's check) once, before anything is written
        ha.validate()
    a = analyse(args, c, ha)
    if a["yaml"]:
        print_user_managed_yaml(c, a["yaml"])
        return EXIT_USER_MANAGED
    if a["foreign"] or len(a["ours"]) > 1:
        print_user_managed_entry(c, a["foreign"] + (a["ours"] if len(a["ours"]) > 1 else []))
        return EXIT_USER_MANAGED
    entry = a["ours"][0] if a["ours"] else None
    if entry and entry["disabled_by"]:
        print(DISABLED_MESSAGE)
        return EXIT_USER_MANAGED
    minted = _prepare_write_token(c, entry["_token"] if entry else "")
    token = minted["token"]
    old_token = entry["_token"] if entry else ""
    adopted_other_token = bool(entry and old_token and old_token != token)
    changed = False
    entry_id = entry["entry_id"] if entry else ""
    reconfigured = made_entry = uncertain = False
    try:
        if args.write_package:   # the token is minted: only now does the filters package exist, a moment before its entry
            write_package(args)
        if entry:
            if minted["created"] or not old_token or norm_url(entry["url"]) != norm_url(c["entry_url"]) \
                    or entry["organization"] != c["org"]:
                reconfigured = True
                ha.reconfigure(entry_id, entry_payload(c, token))
                changed = True
        else:
            try:
                entry_id = ha.create_entry(entry_payload(c, token))
                made_entry = changed = True
            except Transport:
                # No answer at all: Home Assistant may have made the entry. Adopt it only when it is verifiably ours,
                # and always give it the new token before it is recorded. A refusal (an abort, a form error) is a failure.
                uncertain = True
                entry_id = _find_lost_entry(ha, c, args)
                uncertain = False
                made_entry = changed = True
                ha.reconfigure(entry_id, entry_payload(c, token))
        state = ha.wait_loaded(entry_id) if changed else "loaded"
        if state != "loaded":
            raise Fail(f"Home Assistant created the InfluxDB entry but it did not start (state {clean(state, 30)}); check "
                       "Settings > Devices & services > InfluxDB, or: sudo vesselstackctl logs homeassistant")
        if changed:
            _wait_persisted(c, args, entry_id, token)
    except BaseException:
        left = _undo_apply(c, ha, args, minted, entry, entry_id, old_token, reconfigured, made_entry, uncertain)
        _result(args, {"ENTRY_LEFT": 1 if left else 0})
        raise
    kept_old = 0
    for auth_id in minted["others"]:
        try:
            _delete_auth(c, auth_id)
        except Exception:
            kept_old += 1
    section = influx_state(args.root)
    section.update({"enabled": True, "pending": False, "entry_id": entry_id, "auth_id": minted["id"], "bucket": c["bucket"],
                    "url": c["entry_url"], "org_id": minted["org_id"], "adopted": bool(entry), "since": section.get("since") or now()})
    put_influx_state(args.root, section)
    try:
        PENDING_PATH(args.root).unlink()
    except FileNotFoundError:
        pass
    print("Home Assistant: the InfluxDB entry " + ("was reconfigured with a new write-only token." if entry and changed else
          "is already set up." if entry else "was created."))
    if kept_old:
        print("An older VesselStack write token could not be deleted from InfluxDB; run: sudo vesselstackctl ha-influx rotate")
    if adopted_other_token and minted["created"]:
        print("The entry used a different token before. VesselStack did not revoke it; if you no longer need it, revoke it in "
              "the InfluxDB UI (Load Data > API Tokens) or with: influx auth delete --id <id>")
    _result(args, {"ENTRY_ID": entry_id, "AUTH_ID": minted["id"], "ADOPTED": 1 if entry else 0, "CHANGED": 1 if changed else 0})
    return 0


def _wait_persisted(c, args, entry_id, token, seconds=PERSIST_WAIT):
    """Home Assistant saves a new entry to .storage a few seconds after it made it. Until then a restart (or a crash) would find the
    filters package without the entry, so wait until the entry is in the file with this token. Only a warning when it is not."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            if any(e["entry_id"] == entry_id and e["_token"] == token for e in read_entries(Tree(args.data))):
                return True
        except (Fail, Unsafe):   # the entry exists in Home Assistant; an unreadable file only means the warning below
            pass
        if time.monotonic() >= deadline:
            print("WARN: Home Assistant has not saved the InfluxDB entry to disk yet; do not restart Home Assistant for a few seconds",
                  file=sys.stderr)
            return False
        time.sleep(0.5)


def _find_lost_entry(ha, c, args) -> str:
    """The id of VesselStack's entry that Home Assistant made although its answer was lost, confirmed in both Home Assistant's
    entry list and its saved entries (is_ours); otherwise a failure."""
    deadline = time.monotonic() + LOST_ANSWER_WAIT
    while True:
        try:
            listed = {e.get("entry_id") for e in ha.entries() if (e.get("title") or "").startswith(c["bucket"])}
            ours = [e for e in read_entries(Tree(args.data)) if is_ours(e, c) and e["entry_id"] in listed]
        except (Fail, Unsafe):
            ours = []
        if len(ours) == 1:
            return ours[0]["entry_id"]
        if time.monotonic() >= deadline:
            raise Fail("Home Assistant did not answer while the InfluxDB entry was being created, and no entry of VesselStack's "
                       "could be confirmed afterwards; check Settings > Devices & services > InfluxDB")
        time.sleep(0.5)


def _old_token_back(c, ha, args, entry, old_token) -> bool:
    """Put the entry's previous token back. True when the entry no longer uses the new one (it was put back, or the entry is seen
    still holding the old one); False when the new token may still be in use, so it must not be deleted."""
    if not old_token:
        return False
    try:
        ha.reconfigure(entry["entry_id"], entry_payload(c, old_token))
        return True
    except Fail:
        try:
            held = [e["_token"] for e in read_entries(Tree(args.data)) if e["entry_id"] == entry["entry_id"]]
        except (Fail, Unsafe):
            held = []
        return held == [old_token]


def _undo_apply(c, ha, args, minted, entry, entry_id, old_token, reconfigured, made_entry, uncertain=False) -> bool:
    """Undo what a failed apply-entry did. Never deletes an authorization that Home Assistant's entry may still use, and
    never deletes an entry that existed before. Returns True when an entry that this run made could not be removed."""
    entry_left = bool(uncertain)   # an entry may exist that this run cannot see: keep its token and the package
    if made_entry and entry_id:
        try:
            ha.delete_entry(entry_id)
        except Fail:
            entry_left = True
    new_in_use = entry_left
    if reconfigured and entry is not None:
        new_in_use = not _old_token_back(c, ha, args, entry, old_token)
    if minted["created"] and not new_in_use:
        try:
            _delete_auth(c, minted["id"])
        except Exception:
            pass
    return entry_left


def cmd_entry_delete(args):
    """Delete VesselStack's InfluxDB entry from Home Assistant. Admin token on stdin."""
    c = cfg()
    ha = HA(c["ha_url"], read_ha_token())
    status, _ = ha.call("GET", "/api/")
    if status != 200:
        raise Fail("Home Assistant rejected that token")
    section = influx_state(args.root)
    ids = []
    if section.get("entry_id"):
        ids.append(section["entry_id"])
    for e in reconciled_entries(ha, Tree(args.data)):
        if is_ours(e, c, section) and e["entry_id"] not in ids:
            ids.append(e["entry_id"])
    live = {e["entry_id"] for e in ha.live_entries()}
    ids = [i for i in ids if i in live]   # the state may still name an entry Home Assistant has already deleted
    removed = 0
    for entry_id in ids:
        if ha.delete_entry(entry_id):
            removed += 1
    print("Home Assistant: the InfluxDB entry was removed." if removed else "Home Assistant: no InfluxDB entry of VesselStack's was found.")
    return 0


def cmd_revoke(args):
    """Delete the write authorization (by description and recorded id). InfluxDB unreachable: leave a pending marker."""
    c = cfg()
    pending = PENDING_PATH(args.root)
    section = influx_state(args.root)
    if args.retry_only and not pending.exists():
        return 0
    try:
        need_influx(c)
        dp = datapath()
        org_id, _ids = influx_tokens.find_buckets(dp, c["base"], c["admin"], c["org"], [c["bucket"]])
        found = influx_tokens.list_by_description(dp, c["base"], c["admin"], org_id, DESCRIPTION)
        for auth in found:
            if auth.get("id"):
                _delete_auth(c, auth["id"])
        print("InfluxDB: revoked the Home Assistant write token." if found else "InfluxDB: no Home Assistant write token to revoke.")
    except (urllib.error.URLError, OSError):
        hasetup._write_plain(pending, (json.dumps({"description": DESCRIPTION, "since": now()}) + "\n").encode(), 0o600)
        print("WARN: InfluxDB is not reachable, so the Home Assistant write token could not be revoked yet. It is retried by the "
              "next ha-influx command; Home Assistant no longer uses it.", file=sys.stderr)
        return 0
    except influx_tokens.MintError:
        # The bucket is gone: its tokens went with it or there is nothing to find.
        print("InfluxDB: bucket not found; nothing to revoke.")
    try:
        pending.unlink()
    except FileNotFoundError:
        pass
    return 0


def cmd_state_clear(args):
    put_influx_state(args.root, None)
    return 0


def cmd_rotate(args):
    """New token first, reconfigure the entry with it, then delete the old authorization. Admin token on stdin."""
    c = cfg()
    need_influx(c)
    ha = HA(c["ha_url"], read_ha_token())
    ha.validate()
    a = analyse(args, c, ha)
    if len(a["ours"]) != 1:
        raise Fail("there is no InfluxDB entry for VesselStack's bucket to rotate; run: sudo vesselstackctl ha-influx enable")
    entry = a["ours"][0]
    dp = datapath()
    try:
        org_id, ids = influx_tokens.find_buckets(dp, c["base"], c["admin"], c["org"], [c["bucket"]])
        old = influx_tokens.list_by_description(dp, c["base"], c["admin"], org_id, DESCRIPTION)
        new = influx_tokens.create_authorization(dp, c["base"], c["admin"], org_id, DESCRIPTION,
                                                 influx_tokens.write_permissions(org_id, ids[0]), ids)
    except influx_tokens.MintError as exc:
        raise Fail(str(exc))
    except (urllib.error.URLError, OSError) as exc:
        raise Fail("could not create the write-only InfluxDB token (is InfluxDB running?)") from exc
    try:
        ha.reconfigure(entry["entry_id"], entry_payload(c, new["token"]))
        state = ha.wait_loaded(entry["entry_id"])
        if state != "loaded":
            raise Fail(f"the InfluxDB entry did not start with the new token (state {clean(state, 30)})")
    except BaseException:
        # The old token goes back into the entry first; only then is the new authorization (and nothing else) deleted.
        if _old_token_back(c, ha, args, entry, entry["_token"]):
            try:
                _delete_auth(c, new["id"])
            except Exception:
                pass
        raise
    failed = 0
    for auth in old:
        if auth.get("id") and auth["id"] != new["id"]:
            try:
                _delete_auth(c, auth["id"])
            except Exception:
                failed += 1
    section = influx_state(args.root)
    section.update({"enabled": True, "auth_id": new["id"], "entry_id": entry["entry_id"], "org_id": org_id, "bucket": c["bucket"]})
    put_influx_state(args.root, section)
    print("Rotated: Home Assistant now writes with a new write-only token" + ("; the old one could not be deleted (retry: sudo vesselstackctl ha-influx rotate)." if failed else "; the old one was deleted."))
    return 0


def cmd_verify(args):
    """Wait for points to arrive (INFLUXDB_READ_TOKEN). Skips, with a note, when that token cannot read the bucket."""
    c = cfg()
    if count_points(c, 1) is None:
        print("Skipped the check for new points: no readable InfluxDB read token (INFLUXDB_READ_TOKEN); look at the Home Assistant dashboard in Grafana or Boat Chat in a few minutes.")
        return 0
    deadline = time.monotonic() + args.wait
    while True:
        n = count_points(c, max(2, int(args.wait // 60) + 1))
        if n:
            print(f"InfluxDB: Home Assistant points are arriving in bucket {c['bucket']}.")
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(min(5, max(0.2, args.interval)))
    print(f"No points have reached bucket {c['bucket']} yet. Home Assistant writes when an entity changes; this can take longer "
          "on a quiet boat. Check again later: sudo vesselstackctl ha-influx check", file=sys.stderr)
    return 0


def cmd_ha_url(args):
    """Check HOME_ASSISTANT_URL before anyone is asked for a token."""
    check_ha_url(cfg()["ha_url"])
    return 0


def cmd_validate(args):
    """Check the Home Assistant administrator token (stdin) before anything is changed."""
    c = cfg()
    HA(c["ha_url"], read_ha_token()).validate()
    return 0


def cmd_package_state(args):
    section = influx_state(args.root)
    tree = Tree(args.data)
    print(package_status(tree, section))
    return 0


def cmd_block_wired(args):
    """Exit 0 when the owner's own configuration.yaml already loads vesselstack/packages/influxdb.yaml (manual state).
    With --explicit only a line that names that file counts (a directory include is not ours to take out), and the line is
    printed so a command can tell the owner which one to remove."""
    cur = Tree(args.data).read("configuration.yaml") or b""
    text = cur.decode("utf-8", "replace")
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if "vesselstack/packages/influxdb.yaml" in line:
            if args.explicit:
                print(clean(line.strip(), 200))
            return 0
        if not args.explicit and re.search(r"!include_dir_(merge_)?named\s+vesselstack/packages\b", line):
            return 0
    return 1


def parser():
    p = argparse.ArgumentParser(prog="hainflux.py", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for name, fn in (("plan", cmd_plan), ("status", cmd_status), ("check", cmd_check), ("package-write", cmd_package_write),
                     ("package-remove", cmd_package_remove), ("package-rollback", cmd_package_rollback), ("others-remain", cmd_others_remain),
                     ("apply-entry", cmd_apply_entry), ("entry-delete", cmd_entry_delete), ("revoke", cmd_revoke),
                     ("state-clear", cmd_state_clear), ("rotate", cmd_rotate), ("verify", cmd_verify),
                     ("package-state", cmd_package_state), ("block-wired", cmd_block_wired),
                     ("validate", cmd_validate), ("ha-url", cmd_ha_url), ("guard", cmd_guard)):
        sp = sub.add_parser(name)
        sp.add_argument("--root", required=True)
        sp.add_argument("--data", required=True)
        sp.add_argument("--backup", default="")
        sp.add_argument("--result", default="")
        sp.add_argument("--block-state", default="")
        sp.add_argument("--setting", default="false")
        sp.add_argument("--ha-started-at", default="")
        sp.add_argument("--log-problem", action="store_true")
        sp.add_argument("--who", default="influx", choices=("influx", "starter"))
        sp.add_argument("--keep-state", action="store_true")
        sp.add_argument("--explicit", action="store_true")
        sp.add_argument("--validated", action="store_true")
        sp.add_argument("--ha-token-stdin", action="store_true")
        sp.add_argument("--write-package", action="store_true")
        sp.add_argument("--retry-only", action="store_true")
        sp.add_argument("--prior-out", default="")
        sp.add_argument("--prior", default="")
        sp.add_argument("--before", default="missing")
        sp.add_argument("--entry-left", action="store_true")
        sp.add_argument("--wait", type=float, default=120.0)
        sp.add_argument("--interval", type=float, default=5.0)
        sp.set_defaults(func=fn)
    return p


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)   # unwinds through the `except BaseException` clean-ups, like Ctrl-C


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    saved = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP):
            saved[sig] = signal.signal(sig, _terminate)
    try:
        return args.func(args)
    except Unsafe as exc:
        print(f"refused: {clean(exc, 300)}", file=sys.stderr)
        return 11
    except (Fail, ValueError, OSError, KeyError, TypeError) as exc:
        print(f"error: {clean(exc, 300)}", file=sys.stderr)
        return 1
    except Exception as exc:   # last resort: one sanitised line, never a traceback (install.sh and doctor call this warn-only)
        print(f"error: unexpected {type(exc).__name__} in the Home Assistant InfluxDB tool", file=sys.stderr)
        return 1
    finally:
        for sig, old in saved.items():
            signal.signal(sig, old)


if __name__ == "__main__":
    sys.exit(main())
