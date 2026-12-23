"""Read bounded observations from the owner's existing local integrations."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
from datetime import datetime, timezone

from common.equipment import KINDS, finite, plain_text, timestamp

FRESH_SECONDS = 15 * 60
MAX_CANDIDATES = 128
# Signal K is asked only for the battery and propulsion subtrees and a few instrument leaves, so a reply is a few KiB; 512 KiB is
# generous. Home Assistant's /api/states lists every entity (about 1 KiB each), so it gets 2 MiB, roughly 2000 entities.
SIGNALK_BODY = 512 * 1024
SIGNALK_DISCOVERY_BODY = 64 * 1024
HOME_ASSISTANT_BODY = 2 * 1024 * 1024
FEED_DEADLINE = 5.0  # total seconds for one request (connect, send, headers and body), on top of the 2 s socket timeout
SIGNALK_SELF = "/signalk/v1/api/vessels/self"
SIGNALK_PATHS = {"battery": SIGNALK_SELF + "/electrical/batteries", "generator-hours": SIGNALK_SELF + "/propulsion"}
INSTRUMENTS = (("environment.wind.speedApparent", "m/s"), ("environment.depth.belowTransducer", "m"),
               ("navigation.speedThroughWater", "m/s"))
INSTANCE = re.compile(r"[A-Za-z0-9_-]{1,80}")
HA_ENTITY = re.compile(r"sensor\.[a-z0-9_]{1,120}")
# Standard network prefixes only. The project privacy scanner rejects
# dotted-decimal private addresses because they can identify an actual boat.
LOCAL_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    (0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16),  # RFC 1918
    (0xA9FE0000, 16), (0x7F000000, 8),  # IPv4 link-local and loopback
    "::1/128", "fc00::/7", "fe80::/10",
))


class FeedAuthorizationError(ValueError):
    pass


class HostNameError(ValueError):
    """The configured feed address is not a plain IP address or localhost."""


HOST_NAME_MESSAGE = "Use an IP address (host names are not used for token-bearing requests)."


def feed_host(host):
    """The canonical address text for a feed host: ``localhost`` as 127.0.0.1, or an IP literal written exactly as Python prints it.

    Nothing is resolved, so the address that is checked is the address that is connected to and a token cannot be sent to
    whatever a name resolves to. Host names, non-canonical IPv4 forms (127.1, 2130706433, 0x7f.0.0.1), a trailing dot,
    IPv6 zone ids and IPv4-mapped IPv6 are refused."""
    if host == "localhost":
        return "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise HostNameError(HOST_NAME_MESSAGE) from None
    if str(ip) != host or "%" in host or (ip.version == 6 and ip.ipv4_mapped is not None):
        raise HostNameError(HOST_NAME_MESSAGE)
    return str(ip)


def configured_url(value):
    parsed = urllib.parse.urlsplit(value)
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    if (scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError("Use the configured local feed address.")
    host = feed_host(parsed.hostname)
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path.rstrip("/")
    if path == "/signalk":
        path = ""
    return scheme, host, port, path


def _valid_signalk_endpoint(value, schemes):
    """Validate an endpoint advertised by Signal K without ever connecting to it."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme not in schemes or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return False
        if parsed.query or parsed.fragment:
            return False
        # Force validation of malformed ports while retaining the advertised address.
        _ = parsed.port
        return True
    except (TypeError, ValueError):
        return False


def discover_signalk(settings):
    """Read and verify the existing local Signal K discovery document.

    Only the configured local address is contacted. Advertised HTTP/WebSocket
    endpoints are treated as metadata and are never followed.
    """
    configured = settings.get("SIGNALK_URL", "") if isinstance(settings, dict) else ""
    if not configured:
        return {"verified": False, "state": "unknown", "message": "No existing Signal K server address is configured."}
    try:
        endpoint = configured_url(configured)
        document = read_feed(endpoint, "/signalk", "", dict, SIGNALK_DISCOVERY_BODY)
    except HostNameError:
        return {"verified": False, "state": "unknown", "message": "To check your existing Signal K server here, use a local IP address or localhost."}
    except FeedAuthorizationError:
        return {"verified": False, "state": "unknown", "message": "Signal K refused the discovery request (401/403)."}
    except (OSError, http.client.HTTPException):
        return {"verified": False, "state": "unknown", "message": "The existing Signal K server is unavailable."}
    except (ValueError, RecursionError):
        return {"verified": False, "state": "unknown", "message": "The existing Signal K server returned invalid discovery data."}
    try:
        v1 = document.get("endpoints", {}).get("v1", {})
        if not isinstance(v1, dict):
            raise ValueError
        http_endpoint = v1.get("signalk-http")
        ws_endpoint = v1.get("signalk-ws")
        if not (_valid_signalk_endpoint(http_endpoint, {"http", "https"}) or
                _valid_signalk_endpoint(ws_endpoint, {"ws", "wss"})):
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        return {"verified": False, "state": "unknown", "message": "The existing Signal K server returned invalid discovery data."}
    return {"verified": True, "state": "running", "message": "Existing Signal K server discovered."}


def local_connection(host, port, timeout):
    """Connect to the IP literal ``host`` (never a name) if it is in a loopback or private network."""
    ip = ipaddress.ip_address(feed_host(host))
    if not any(ip in network for network in LOCAL_NETWORKS):
        raise OSError("The configured local feed is not on a local network.")
    sock = socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect((str(ip), port))
        return sock
    except OSError:
        sock.close()
        raise


class LocalHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = local_connection(self.host, self.port, self.timeout)


class LocalHTTPS(http.client.HTTPSConnection):
    def connect(self):
        sock = local_connection(self.host, self.port, self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except (OSError, ValueError):
            sock.close()
            raise


def read_feed(endpoint, suffix, token, expected, limit=HOME_ASSISTANT_BODY, empty_when_missing=False):
    scheme, host, port, path = endpoint
    deadline = time.monotonic() + FEED_DEADLINE
    headers = {"Accept": "application/json", "Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    connection = LocalHTTPS(host, port, timeout=2, context=ssl.create_default_context()) if scheme == "https" else LocalHTTP(host, port, timeout=2)

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("The configured feed was too slow.")
        if connection.sock is not None:
            connection.sock.settimeout(min(2, left))
        return left

    def abort():
        # Headers are read one recv at a time, each with its own 2 s timeout, so a feed that drips them would never hit
        # remaining(); shutting the socket down at the deadline makes the blocked recv return.
        try:
            if connection.sock is not None:
                connection.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    watchdog = threading.Timer(FEED_DEADLINE, abort)
    watchdog.daemon = True
    watchdog.start()
    try:
        connection.request("GET", path + suffix, headers=headers)
        remaining()
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise FeedAuthorizationError()
            if response.status == 404 and empty_when_missing:
                return expected()
            if response.status != 200:
                raise ValueError("The configured feed did not return a reading.")
            chunks, size = [], 0
            while True:
                remaining()
                chunk = response.read1(min(65536, limit + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > limit:
                    raise ValueError("The configured feed response was too large.")
    finally:
        watchdog.cancel()
        connection.close()
    document = json.loads(b"".join(chunks))
    if not isinstance(document, expected):
        raise ValueError("The configured feed returned an unexpected response.")
    return document


def observation(endpoint, source, path, label, value, stamp, kind, now):
    when = timestamp(stamp)
    if not finite(value) or when is None or not isinstance(label, str) or not 0 < len(label) <= 120:
        return None
    if not plain_text(label) or value < 0:
        return None
    age = (now - when).total_seconds()
    if age < -30:
        return None
    key = hashlib.sha256(json.dumps((endpoint, source, path, label), ensure_ascii=True).encode()).hexdigest()
    return {"id": key, "source": source, "source_path": path, "label": label, "value": value,
            "unit": KINDS[kind], "observed_at": stamp, "fresh": age <= FRESH_SECONDS}


def _units(settings):
    return "metric" if str(settings.get("BOAT_UNITS", "")).strip().lower() in {"metric", "si", "metre", "meters", "nautical"} else "us_customary"


def display_reading(reading, settings):
    """Return a UI copy in the owner's units while retaining canonical raw fields."""
    result = dict(reading)
    raw_value = reading.get("raw_value", reading.get("value"))
    raw_unit = reading.get("raw_unit", reading.get("unit"))
    result["raw_value"], result["raw_unit"] = raw_value, raw_unit
    value, unit = raw_value, raw_unit
    if raw_unit == "m/s":
        value, unit = raw_value * 3600 / 1852, "kn"
    elif raw_unit == "m" and _units(settings) == "us_customary":
        value, unit = raw_value / 0.3048, "ft"
    if unit == "V":
        value = round(value, 2)
    else:
        value = round(value, 1)
    result["value"], result["unit"] = value, unit
    return result


def signalk_candidates(instances, endpoint, kind, now):
    """Readings from the Signal K ``electrical/batteries`` (battery) or ``propulsion`` (generator-hours) subtree."""
    field = "voltage" if kind == "battery" else "runTime"
    prefix = "electrical.batteries" if kind == "battery" else "propulsion"
    if not isinstance(instances, dict):
        return
    for instance, channel in instances.items():
        if not INSTANCE.fullmatch(instance) or not isinstance(channel, dict):
            continue
        leaf = channel.get(field)
        if not isinstance(leaf, dict):
            continue
        alternatives = leaf.get("values")
        sources = {leaf.get("$source"): leaf} if isinstance(leaf.get("$source"), str) else {}
        if isinstance(alternatives, dict):
            sources.update(alternatives)
        for label, reading in sources.items():
            if not isinstance(reading, dict):
                continue
            value = reading.get("value")
            if not finite(value):
                continue
            if kind == "generator-hours":
                value = round(value / 3600, 4)
            candidate = observation(endpoint, "Signal K", f"{prefix}.{instance}.{field}", label,
                                    value, reading.get("timestamp"), kind, now)
            if candidate:
                yield candidate


def ha_candidates(entities, endpoint, kind, now):
    for entity in entities:
        if not isinstance(entity, dict) or not isinstance(entity.get("entity_id"), str):
            continue
        path = entity["entity_id"]
        attrs = entity.get("attributes")
        if not HA_ENTITY.fullmatch(path) or not isinstance(attrs, dict):
            continue
        unit = attrs.get("unit_of_measurement")
        device_class = attrs.get("device_class")
        if kind == "battery":
            if device_class != "voltage" or unit not in ("V", "mV"):
                continue
            scaling = 0.001 if unit == "mV" else 1
        else:
            if device_class != "duration" or unit not in ("s", "min", "h"):
                continue
            scaling = {"s": 1 / 3600, "min": 1 / 60, "h": 1}[unit]
        try:
            value = round(float(entity.get("state")) * scaling, 4)
        except (ValueError, TypeError, OverflowError):
            continue
        candidate = observation(endpoint, "Home Assistant", path, path, value,
                                entity.get("last_reported") or entity.get("last_updated"), kind, now)
        if candidate:
            yield candidate


def discover(settings, kind, now=None):
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("Choose battery bank or generator hours.")
    now = now or datetime.now(timezone.utc)
    candidates, feeds = [], []
    sources = (("Signal K", "SIGNALK_URL", "SIGNALK_READ_TOKEN", SIGNALK_PATHS[kind], dict, signalk_candidates, SIGNALK_BODY),
               ("Home Assistant", "HOME_ASSISTANT_URL", "HOME_ASSISTANT_TOKEN", "/api/states", list, ha_candidates, HOME_ASSISTANT_BODY))
    for source, url_key, token_key, path, expected, extract, limit in sources:
        configured, token = settings.get(url_key, ""), settings.get(token_key, "")
        if not configured:
            status = "unconfigured"
        elif source == "Home Assistant" and not token:
            status = "needs_authorization"
        else:
            try:
                endpoint = configured_url(configured)
                document = read_feed(endpoint, path, token, expected, limit, empty_when_missing=source == "Signal K")
                readings = list(extract(document, endpoint, kind, now))
                candidates.extend(readings[:MAX_CANDIDATES])
                status = "ready" if any(item["fresh"] for item in readings) else "quiet"
            except HostNameError:
                status = "use_ip_address"
            except FeedAuthorizationError:
                status = "needs_authorization"
            except (OSError, ValueError, RecursionError, http.client.HTTPException):
                status = "unavailable"
        feeds.append({"source": source, "state": status})
        if status == "use_ip_address":
            feeds[-1]["message"] = HOST_NAME_MESSAGE
    candidates.sort(key=lambda candidate: (not candidate["fresh"], candidate["source"], candidate["source_path"], candidate["label"]))
    return {"kind": kind, "candidates": candidates, "state": "ready" if any(item["fresh"] for item in candidates) else "quiet", "feeds": feeds}


def setup_observations(settings, now=None):
    """Check supported equipment and basic sailing instruments without reading a position.

    Signal K is asked only for the battery and propulsion subtrees and three instrument leaves, never the whole vessel (which
    holds the position and the MMSI). A missing subtree is empty; the first unreachable request ends the Signal K checks."""
    now = now or datetime.now(timezone.utc)
    observations = []
    configured = settings.get("SIGNALK_URL", "")
    if configured:
        try:
            endpoint = configured_url(configured)
            token = settings.get("SIGNALK_READ_TOKEN", "")
            for kind in KINDS:
                tree = read_feed(endpoint, SIGNALK_PATHS[kind], token, dict, SIGNALK_BODY, empty_when_missing=True)
                observations.extend(signalk_candidates(tree, endpoint, kind, now))
            for path, unit in INSTRUMENTS:
                node = read_feed(endpoint, SIGNALK_SELF + "/" + path.replace(".", "/"), token, dict, SIGNALK_BODY,
                                 empty_when_missing=True)
                candidate = observation(endpoint, "Signal K", path, node.get("$source"),
                                        node.get("value"), node.get("timestamp"), "battery", now)
                if candidate:
                    candidate["unit"] = unit
                    observations.append(candidate)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            pass
    configured, token = settings.get("HOME_ASSISTANT_URL", ""), settings.get("HOME_ASSISTANT_TOKEN", "")
    if configured and token:
        try:
            endpoint = configured_url(configured)
            entities = read_feed(endpoint, "/api/states", token, list, HOME_ASSISTANT_BODY)
            for kind in KINDS:
                observations.extend(ha_candidates(entities, endpoint, kind, now))
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            pass
    return [display_reading(item, settings) for item in observations]
