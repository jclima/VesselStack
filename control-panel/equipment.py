"""Read bounded observations from the owner's existing local integrations."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import urllib.parse
from datetime import datetime, timezone

from common.equipment import KINDS, finite, timestamp

FRESH_SECONDS = 15 * 60
MAX_CANDIDATES = 128
MAX_BODY = 4 * 1024 * 1024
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


def configured_url(value):
    parsed = urllib.parse.urlsplit(value)
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
    if (scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError("Use the configured local feed address.")
    host = parsed.hostname.rstrip(".").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path.rstrip("/")
    if path == "/signalk":
        path = ""
    return scheme, host, port, path


def local_connection(host, port, timeout):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for family, kind, protocol, _, address in addresses:
        ip = ipaddress.ip_address(address[0].split("%", 1)[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not any(ip in network for network in LOCAL_NETWORKS):
            continue
        with_socket = socket.socket(family, kind, protocol)
        try:
            with_socket.settimeout(timeout)
            with_socket.connect(address)
            return with_socket
        except OSError:
            with_socket.close()
    raise OSError("The configured local feed could not be reached.")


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


def read_feed(endpoint, suffix, token, expected):
    scheme, host, port, path = endpoint
    headers = {"Accept": "application/json", "Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    connection = LocalHTTPS(host, port, timeout=2, context=ssl.create_default_context()) if scheme == "https" else LocalHTTP(host, port, timeout=2)
    try:
        connection.request("GET", path + suffix, headers=headers)
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise FeedAuthorizationError()
            if response.status != 200:
                raise ValueError("The configured feed did not return a reading.")
            raw = response.read(MAX_BODY + 1)
    finally:
        connection.close()
    if len(raw) > MAX_BODY:
        raise ValueError("The configured feed response was too large.")
    document = json.loads(raw)
    if not isinstance(document, expected):
        raise ValueError("The configured feed returned an unexpected response.")
    return document


def observation(endpoint, source, path, label, value, stamp, kind, now):
    when = timestamp(stamp)
    if not finite(value) or when is None or not isinstance(label, str) or not 0 < len(label) <= 120:
        return None
    if any(ord(character) < 32 for character in label) or value < 0:
        return None
    age = (now - when).total_seconds()
    if age < -30:
        return None
    key = hashlib.sha256(json.dumps((endpoint, source, path, label), ensure_ascii=True).encode()).hexdigest()
    return {"id": key, "source": source, "source_path": path, "label": label, "value": value,
            "unit": KINDS[kind], "observed_at": stamp, "fresh": age <= FRESH_SECONDS}


def signalk_candidates(tree, endpoint, kind, now):
    groups = tree.get("electrical") if kind == "battery" else tree
    instances = groups.get("batteries" if kind == "battery" else "propulsion") if isinstance(groups, dict) else None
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
    sources = (("Signal K", "SIGNALK_URL", "SIGNALK_READ_TOKEN", "/signalk/v1/api/vessels/self", dict, signalk_candidates),
               ("Home Assistant", "HOME_ASSISTANT_URL", "HOME_ASSISTANT_TOKEN", "/api/states", list, ha_candidates))
    for source, url_key, token_key, path, expected, extract in sources:
        configured, token = settings.get(url_key, ""), settings.get(token_key, "")
        if not configured:
            status = "unconfigured"
        elif source == "Home Assistant" and not token:
            status = "needs_authorization"
        else:
            try:
                endpoint = configured_url(configured)
                document = read_feed(endpoint, path, token, expected)
                readings = list(extract(document, endpoint, kind, now))
                candidates.extend(readings[:MAX_CANDIDATES])
                status = "ready" if any(item["fresh"] for item in readings) else "quiet"
            except FeedAuthorizationError:
                status = "needs_authorization"
            except (OSError, ValueError, RecursionError, http.client.HTTPException):
                status = "unavailable"
        feeds.append({"source": source, "state": status})
    candidates.sort(key=lambda candidate: (not candidate["fresh"], candidate["source"], candidate["source_path"], candidate["label"]))
    return {"kind": kind, "candidates": candidates, "state": "ready" if any(item["fresh"] for item in candidates) else "quiet", "feeds": feeds}


def setup_observations(settings, now=None):
    """Check supported equipment and basic sailing instruments without reading a position."""
    now = now or datetime.now(timezone.utc)
    observations = []
    configured = settings.get("SIGNALK_URL", "")
    if configured:
        try:
            endpoint = configured_url(configured)
            tree = read_feed(endpoint, "/signalk/v1/api/vessels/self", settings.get("SIGNALK_READ_TOKEN", ""), dict)
            for kind in KINDS:
                observations.extend(signalk_candidates(tree, endpoint, kind, now))
            for path, unit in (("environment.wind.speedApparent", "m/s"),
                               ("environment.depth.belowTransducer", "m"),
                               ("navigation.speedThroughWater", "m/s")):
                node = tree
                for key in path.split("."):
                    node = node.get(key) if isinstance(node, dict) else None
                if not isinstance(node, dict):
                    continue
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
            entities = read_feed(endpoint, "/api/states", token, list)
            for kind in KINDS:
                observations.extend(ha_candidates(entities, endpoint, kind, now))
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            pass
    return observations
