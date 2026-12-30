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
printf '%s\n' '#!/bin/sh' 'python3 /runtime/upstream.py >/tmp/upstream.log 2>&1 &' 'echo $! >/tmp/upstream.pid' \
  'cp -R /seed/. /config/' \
  'exec python3 -m homeassistant --config /config' > "$TMP/runtime/start.sh"
chmod +x "$TMP/runtime/start.sh"

CID=$(docker run -d --network none --tmpfs /config -v "$TMP/config:/seed:ro" \
  -v "$TMP/runtime:/runtime:ro" -v "$ROOT/boat-chat:/src/boat-chat:ro" -v "$ROOT/common:/src/common:ro" \
  -e PYTHONDONTWRITEBYTECODE=1 --entrypoint /bin/sh "$IMAGE" /runtime/start.sh)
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

# Second part: the real Boat Chat service, in easy and then strict sign-in mode.
import os, signal, subprocess, time
assert request("/api/vesselstack_boat_chat/status", headers=auth)[0] == 502  # the fake has no sign-in routes
os.kill(int(open("/tmp/upstream.pid").read()), signal.SIGTERM)
for _ in range(40):
    try:
        urllib.request.urlopen("http://127.0.0.1:8765/api/chat", timeout=0.2)
    except urllib.error.HTTPError:
        time.sleep(0.25)
        continue
    except OSError:
        break
    time.sleep(0.25)
else:
    raise AssertionError("stub Boat Chat did not release port 8765 after SIGTERM")
os.makedirs("/tmp/boat-chat", mode=0o700)
service = "http://127.0.0.1:8765"
def start(mode):
    env = dict(os.environ, VESSELSTACK_ACCESS_MODE=mode, BOAT_CHAT_HOST="127.0.0.1", BOAT_CHAT_PORT="8765",
               BOAT_CHAT_STATE_DIR="/tmp/boat-chat", BOAT_CHAT_ENV="/tmp/boat-chat/boat-chat.env",
               BOAT_CHAT_MEMORY_DB="/tmp/boat-chat/memory.sqlite", BOAT_CHAT_OWNER_DB="/tmp/boat-chat/owner.sqlite",
               BOAT_CHAT_PROVIDER="local", BOAT_CHAT_ACCESS_TOKEN="access-code-for-tests",
               BOAT_CHAT_SETTINGS_TOKEN="admin-code-for-tests")
    process = subprocess.Popen(["python3", "/src/boat-chat/app.py"], env=env,
                               stdout=open("/tmp/boat-chat.log", "a"), stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            urllib.request.urlopen(service + "/health", timeout=2)
            return process
        except OSError:
            time.sleep(0.5)
    raise AssertionError(open("/tmp/boat-chat.log").read())

process = start("easy")
crew_code = "blue heron crew"
set_up = urllib.request.Request(service + "/api/auth/passphrase", method="POST",
    data=json.dumps({"new": crew_code}).encode(),
    headers={"Content-Type": "application/json", "Origin": service, "X-Boat-Chat-Token": "admin-code-for-tests"})
assert urllib.request.urlopen(set_up, timeout=30).status == 200

async def second_user():
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(base.replace("http", "ws", 1) + "/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token["access_token"]})
            await ws.receive_json()
            await ws.send_json({"id": 1, "type": "config/auth/create", "name": "Crew", "group_ids": ["system-users"]})
            user = (await ws.receive_json())["result"]["user"]
            await ws.send_json({"id": 2, "type": "config/auth_provider/homeassistant/create",
                                "user_id": user["id"], "username": "crew", "password": "crew-password"})
            assert (await ws.receive_json())["success"]
asyncio.run(second_user())
client = "http://127.0.0.1:8123/"
_, flow = request("/auth/login_flow", "POST",
                  {"client_id": client, "handler": ["homeassistant", None], "redirect_uri": client})
_, done = request("/auth/login_flow/" + flow["flow_id"], "POST",
                  {"client_id": client, "username": "crew", "password": "crew-password"})
_, crew_token = request("/auth/token", "POST", {
    "grant_type": "authorization_code", "code": done["result"], "client_id": client}, form=True)
owner = {"Authorization": "Bearer " + token["access_token"], "Content-Type": "application/json"}
crew = {"Authorization": "Bearer " + crew_token["access_token"], "Content-Type": "application/json"}

def sign_in(who, code):
    return request("/api/vesselstack_boat_chat/signin", "POST", {"code": code}, who)

assert request("/api/vesselstack_boat_chat/status", headers=owner) == (200, {"mode": "easy"})
assert request("/api/vesselstack_boat_chat/status")[0] == 401
status, owner_signed = sign_in(owner, crew_code)
assert status == 200 and set(owner_signed) == {"device_token"}, (status, owner_signed)
owner_device = dict(owner); owner_device["X-Boat-Chat-Device"] = owner_signed["device_token"]
repo_root = subprocess.check_output(["sh", "-c", "printf %s /src"], text=True).strip()
assert repo_root == "/src", repo_root
subprocess.run(["sh", "-c", "mkdir -p /src/config && : > /src/config/.strict-signout-pending"], check=True)
status, pending = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, owner_device)
assert status == 502 and "signed_out" not in pending, (status, pending)
subprocess.run(["sh", "-c", "rm -f /src/config/.strict-signout-pending"], check=True)
status, resumed = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, owner_device)
assert status == 200 and resumed["answer"], (status, resumed)
assert sign_in({"Content-Type": "application/json"}, crew_code)[0] == 401
for _ in range(3):
    status, body = sign_in(owner, "not the boat code")
    assert (status, body.get("code")) == (403, "rejected"), (status, body)
status, body = sign_in(owner, crew_code)
assert (status, body.get("code")) == (429, "tries"), (status, body)
# One user's wrong tries do not lock another out.
status, signed = sign_in(crew, crew_code)
assert status == 200 and set(signed) == {"device_token"}, (status, signed)
device = dict(crew); device["X-Boat-Chat-Device"] = signed["device_token"]
status, answer = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello", "conversation": "a" * 32}, device)
assert status == 200 and answer["answer"] and answer["answered_at"], (status, answer)
both = dict(device); both["X-Boat-Chat-Token"] = "access-code-for-tests"
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, both)[0] == 403
# Interrupted strict sign-out: the service blocks everything; the panel keeps its token and no try is counted.
os.makedirs("/src/config", exist_ok=True)
marker = "/src/config/.strict-signout-pending"
open(marker, "w").close()
status, body = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, device)
assert status == 502 and "code" not in body, (status, body)
assert request("/api/vesselstack_boat_chat/status", headers=owner)[0] == 502
for _ in range(4):
    status, body = sign_in(crew, crew_code)
    assert status == 502 and "device_token" not in body and "code" not in body, (status, body)
os.remove(marker)
assert request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, device)[0] == 200
assert sign_in(crew, crew_code)[0] == 200
assert request("/api/vesselstack_boat_chat/signout", "POST", {}, device) == (200, {"ok": True})
status, body = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, device)
assert (status, body.get("code")) == (403, "signed_out"), (status, body)

# Boat Chat's own backoff (three owner guesses plus two more) is reported apart from the per-user limit.
for _ in range(2):
    status, body = sign_in(crew, "not the boat code")
    assert (status, body.get("code")) == (403, "rejected"), (status, body)
status, body = sign_in(crew, crew_code)
assert (status, body.get("code")) == (429, "wait"), (status, body)

process.terminate(); process.wait(timeout=20)
# Boat Chat down: not a reason to drop a stored sign-in.
status, body = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, device)
assert status == 502 and "code" not in body, (status, body)
assert request("/api/vesselstack_boat_chat/status", headers=owner)[0] == 502

process = start("strict")
assert request("/api/vesselstack_boat_chat/status", headers=owner) == (200, {"mode": "strict"})
status, body = sign_in(crew, crew_code)
assert (status, body.get("code")) == (409, "not_easy"), (status, body)
strict = dict(owner); strict["X-Boat-Chat-Token"] = "access-code-for-tests"
status, answer = request("/api/vesselstack_boat_chat/ask", "POST", {"message": "hello"}, strict)
assert status == 200 and answer["answer"], (status, answer)
process.terminate(); process.wait(timeout=20)
with open("/tmp/boat-chat.log") as handle:
    logged = handle.read()
assert crew_code not in logged and signed["device_token"] not in logged
print("Home Assistant Boat Chat sign-in checks passed against the real service")
PY
docker logs "$CID" 2>&1 | grep -E "blue heron|access-code-for-tests" && { echo "a secret was logged" >&2; exit 1; } || true
