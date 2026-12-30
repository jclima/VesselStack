#!/usr/bin/env bash
set -euo pipefail

IMAGE='homeassistant/home-assistant:2026.6.4@sha256:adb3341e31e03e0048e60d8c1cf952e118a381ae258bb921d3da12a3b27bf0c2'
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TMP=$(mktemp -d); CID=''
cleanup() { [[ -z "$CID" ]] || docker rm -f "$CID" >/dev/null 2>&1 || true; rm -rf "$TMP"; }
trap cleanup EXIT
mkdir -p "$TMP/config/custom_components/vesselstack_boat_chat" "$TMP/runtime"
cp "$ROOT/ha-setup/custom_components/vesselstack_boat_chat/__init__.py" \
  "$ROOT/ha-setup/custom_components/vesselstack_boat_chat/manifest.json" \
  "$TMP/config/custom_components/vesselstack_boat_chat/"
cp "$ROOT/ha-setup/custom_components/vesselstack_boat_chat/panel.js" \
  "$TMP/config/custom_components/vesselstack_boat_chat/panel.js"
printf '%s\n' 'frontend:' 'onboarding:' 'vesselstack_boat_chat:' '  port: 8765' > "$TMP/config/configuration.yaml"
printf '%s\n' \
  'import json' \
  'from aiohttp import web' \
  'async def ask(request):' \
  '    if request.headers.get("X-Boat-Chat-Token") not in ("test-token", "test token with spaces"): return web.json_response({"error":"unauthorized"},status=401)' \
  '    data=await request.json()' \
  '    with open("/tmp/upstream.json","a") as f: f.write(json.dumps(data)+"\\n")' \
  '    proposal={"outcome":"sent","status":"pending","title":"Heater change","note":"Owner review required","notice":"Test notice","attestation":"Checked by service","message":"Service message","reading":"18 C","read_at":"2026-12-29T00:00:00Z"}' \
  '    experience={"evidence":[{"label":"Battery","reading":"12.7 V","observed_at":1766966400}]}' \
  '    if data.get("message")=="proposal": experience["proposals"]=[proposal]; answer="MODEL CLAIM MUST NOT APPEAR"' \
  '    else: answer="ok"' \
  '    return web.json_response({"answer":answer,"answered_at":"2026-12-29T00:00:00Z","experience":experience})' \
  'app=web.Application(); app.router.add_post("/api/chat",ask)' \
  'web.run_app(app,host="127.0.0.1",port=8765)' > "$TMP/runtime/upstream.py"
printf '%s\n' '#!/bin/sh' 'python3 /runtime/upstream.py >/tmp/upstream.log 2>&1 &' \
  'cp -R /seed/. /config/' \
  'exec python3 -m homeassistant --config /config' > "$TMP/runtime/start.sh"
chmod +x "$TMP/runtime/start.sh"

CID=$(docker run -d --network none --tmpfs /config -v "$TMP/config:/seed:ro" \
  -v "$TMP/runtime:/runtime:ro" --entrypoint /bin/sh "$IMAGE" /runtime/start.sh)
for _ in $(seq 1 120); do
  docker exec "$CID" python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8123/api/onboarding", timeout=2)' >/dev/null 2>&1 && break
  sleep 2
done
docker exec -i "$CID" python3 - <<'PY'
import asyncio, json, time, urllib.error, urllib.request
import aiohttp
from urllib.parse import urlencode
base = "http://127.0.0.1:8123"
def request(path, method="GET", body=None, headers=None, form=False, timeout=10):
    if form:
        body = urlencode(body).encode()
        headers = {**(headers or {}), "Content-Type":"application/x-www-form-urlencoded"}
    elif body is not None:
        body = json.dumps(body).encode()
    req = urllib.request.Request(base + path, method=method, headers=headers or {},
        data=body)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            payload = {"error": raw.decode(errors="replace")}
        return error.code, payload
status, _ = request("/api/onboarding")
assert status == 200, status
status, created = request("/api/onboarding/users", "POST", {
    "name":"Boat owner", "username":"owner", "password":"owner-password",
    "language":"en", "client_id":"http://127.0.0.1:8123/"})
assert status in (200, 201) and created.get("auth_code"), (status, created)
status, token = request("/auth/token", "POST", {
    "grant_type":"authorization_code", "code":created["auth_code"],
    "client_id":"http://127.0.0.1:8123/"}, form=True)
assert status == 200 and token.get("access_token"), (status, token.get("error"))
auth = {"Authorization":"Bearer " + token["access_token"],
        "Content-Type":"application/json", "X-Boat-Chat-Token":"test-token"}
last_state = "no response"
for _ in range(30):
    status, config = request("/api/config", headers=auth, timeout=2)
    last_state = config.get("state", config.get("error", f"HTTP {status}"))
    if status == 200 and config.get("state") == "RUNNING":
        break
    time.sleep(1)
else:
    raise AssertionError(f"Home Assistant did not reach RUNNING: {last_state}")
async def check_panel():
    last_reason = "no panel response"
    timeout = aiohttp.ClientTimeout(total=8)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.ws_connect(base.replace("http", "ws", 1) + "/api/websocket") as ws:
            greeting = await asyncio.wait_for(ws.receive_json(), 5)
            assert greeting.get("type") == "auth_required", greeting.get("type")
            await ws.send_json({"type":"auth", "access_token":token["access_token"]})
            authenticated = await asyncio.wait_for(ws.receive_json(), 5)
            assert authenticated.get("type") == "auth_ok", authenticated.get("type")
            for attempt in range(60):
                message_id = attempt + 1
                await ws.send_json({"id":message_id, "type":"get_panels"})
                panels = await asyncio.wait_for(ws.receive_json(), 5)
                if panels.get("success"):
                    panel = panels.get("result", {}).get("boat-chat", {})
                    custom = panel.get("config", {}).get("_panel_custom", {})
                    if panel.get("component_name") == "custom" and custom.get("name") == "vesselstack-boat-chat":
                        return
                    last_reason = "boat-chat panel not registered"
                else:
                    error = panels.get("error", {})
                    last_reason = f"get_panels {error.get('code', 'failed')}"
                await asyncio.sleep(1)
            raise AssertionError(f"panel registration timeout: {last_reason}")
asyncio.run(check_panel())
panel = urllib.request.urlopen(base + "/vesselstack_boat_chat/panel.js", timeout=10)
assert panel.status == 200 and b"vesselstack-boat-chat" in panel.read()
status, answer = request("/api/vesselstack_boat_chat/ask", "POST", {"message":"hello"}, auth)
assert status == 200 and answer["answer"] == "ok", (status, answer)
assert answer["evidence"][0]["label"] == "Battery"
no_token = dict(auth); no_token.pop("X-Boat-Chat-Token")
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message":"hello"}, no_token)[0] == 403
auth_with_space = dict(auth); auth_with_space["X-Boat-Chat-Token"] = "test token with spaces"
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message":"hello"}, auth_with_space)[0] == 200
wrong_token = dict(auth); wrong_token["X-Boat-Chat-Token"] = "wrong code"
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message":"hello"}, wrong_token)[0] == 403
status, proposal = request("/api/vesselstack_boat_chat/ask", "POST", {"message":"proposal"}, auth)
assert status == 200 and "MODEL CLAIM MUST NOT APPEAR" not in proposal["answer"]
assert "Service outcome: sent" in proposal["answer"] and "read at 2026-12-29" in proposal["answer"]
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message":"x" * 17000}, auth)[0] == 413
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message":"hello"}, {})[0] == 401
print("Home Assistant Boat Chat integration checks passed")
PY
