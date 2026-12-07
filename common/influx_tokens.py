"""Mint, reuse and revoke scoped InfluxDB v2 API tokens (authorizations) with the admin token.

Shared by scripts/configure-nodered.py (the stack's read-only token) and ha-setup/hainflux.py (the Home Assistant
write-only token). Standard library only; the caller supplies ``dp``, an object with ``http_json(method, url,
token, body=None)``: scripts/configure-signalk-datapath.py provides one, and this module itself provides the same
helpers (``http_json``, ``influx_base``, ``NoRedirect``, ``OPENER``) so ha-setup/hainflux.py needs no script loaded by
path (the installed layout keeps the scripts under installer/scripts, not next to ha-setup).

A token is reused only while it is the single authorization with its description, still active and carrying
exactly the permissions wanted; otherwise every authorization with that description is deleted and a new one is
created. Nothing here prints or logs a token.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

BUCKET_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _q(value) -> str:
    """Percent-encode a value for a URL path or query, '/' included (an id from outside must never add path segments)."""
    return urllib.parse.quote(str(value), safe="")


class MintError(Exception):
    """A usage problem (bad bucket name, bucket missing, no token returned)."""


def influx_base(env) -> str:
    """http://host:port of the stack's InfluxDB, from INFLUXDB_PORT and VESSELSTACK_DATA_BIND_ADDRESS."""
    port = env.get("INFLUXDB_PORT", "8086")
    if not re.fullmatch(r"[0-9]{1,5}", port):
        raise MintError("INFLUXDB_PORT is not a port number")
    bind = env.get("VESSELSTACK_DATA_BIND_ADDRESS", "127.0.0.1")
    host = "127.0.0.1" if bind in ("", "0.0.0.0") else bind
    if not re.fullmatch(r"[0-9.]{7,15}", host):
        host = "127.0.0.1"
    return f"http://{host}:{port}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Every request here carries a token: never follow it to another place."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError(f"redirect refused ({code})")


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def http_json(method: str, url: str, token: str, body=None, timeout: float = 15):
    headers = {"Authorization": f"Token {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with OPENER.open(request, timeout=timeout) as response:
        raw = response.read(1 << 20)
    return json.loads(raw) if raw else {}


def perm_key(perms) -> list:
    return sorted((p.get("action", ""), (p.get("resource") or {}).get("type", ""), (p.get("resource") or {}).get("id") or "")
                  for p in perms if isinstance(p, dict))


def find_buckets(dp, base: str, admin: str, org: str, buckets):
    """(org_id, [ids of the buckets that exist, in order])."""
    q = _q
    org_id, ids = None, []
    for name in dict.fromkeys(b for b in buckets if b):
        if not BUCKET_RE.fullmatch(name):
            raise MintError(f"invalid bucket name {name!r}")
        found = dp.http_json("GET", f"{base}/api/v2/buckets?name={q(name)}&org={q(org)}", admin).get("buckets", [])
        match = next((b for b in found if b.get("name") == name and b.get("id") and b.get("orgID")), None)
        if match:
            org_id = org_id or match["orgID"]
            ids.append(match["id"])
    if not org_id or not ids:
        raise MintError("no InfluxDB bucket found")
    return org_id, ids


def list_by_description(dp, base: str, admin: str, org_id: str, description: str) -> list:
    q = _q
    listing = dp.http_json("GET", f"{base}/api/v2/authorizations?orgID={q(org_id)}", admin).get("authorizations", [])
    return [a for a in listing if a.get("description") == description]


def read_permissions(org_id: str, bucket_ids) -> list:
    perms = [{"action": "read", "resource": {"type": "orgs", "id": org_id}},
             {"action": "read", "resource": {"type": "dbrp", "orgID": org_id}}]
    perms += [{"action": "read", "resource": {"type": "buckets", "id": bid, "orgID": org_id}} for bid in bucket_ids]
    return perms


def write_permissions(org_id: str, bucket_id: str) -> list:
    """Exactly one permission: write to one bucket."""
    return [{"action": "write", "resource": {"type": "buckets", "id": bucket_id, "orgID": org_id}}]


def delete_authorization(dp, base: str, admin: str, auth_id: str) -> None:
    dp.http_json("DELETE", f"{base}/api/v2/authorizations/{_q(auth_id)}", admin)


def mint(dp, base: str, admin: str, org: str, buckets, current: str, description: str, kind: str = "read", probe=None) -> dict:
    """Returns {"token", "created", "id", "org_id", "bucket_ids"}. kind "read": orgs and dbrp read plus read on each
    existing bucket in ``buckets``; kind "write": write on the one bucket ``buckets[0]``.
    InfluxDB 2.9 no longer returns token values when listing authorizations; then ``probe(current)`` (a callable that
    returns True when ``current`` really works) decides whether the single matching authorization can be reused."""
    wanted = list(buckets) if kind == "read" else list(buckets)[:1]
    org_id, ids = find_buckets(dp, base, admin, org, wanted)
    if kind == "read":
        perms = read_permissions(org_id, ids)
    elif kind == "write":
        perms = write_permissions(org_id, ids[0])
    else:
        raise MintError(f"unknown token kind {kind!r}")
    existing = list_by_description(dp, base, admin, org_id, description)
    if (current and len(existing) == 1
            and (existing[0].get("token") == current or (not existing[0].get("token") and probe is not None and probe(current)))
            and existing[0].get("status", "active") == "active"
            and perm_key(existing[0].get("permissions") or []) == perm_key(perms)):
        return {"token": current, "created": False, "id": existing[0].get("id", ""), "org_id": org_id, "bucket_ids": ids}
    for auth in existing:
        if auth.get("id"):
            delete_authorization(dp, base, admin, auth["id"])
    return create_authorization(dp, base, admin, org_id, description, perms, ids)


def create_authorization(dp, base: str, admin: str, org_id: str, description: str, perms, bucket_ids=()) -> dict:
    """POST a new authorization; the same result shape as mint()."""
    created = dp.http_json("POST", f"{base}/api/v2/authorizations", admin,
                           {"orgID": org_id, "description": description, "permissions": perms})
    token = created.get("token") if isinstance(created, dict) else None
    if not isinstance(token, str) or not token:
        raise MintError("InfluxDB returned no token")
    return {"token": token, "created": True, "id": created.get("id", ""), "org_id": org_id, "bucket_ids": list(bucket_ids)}
