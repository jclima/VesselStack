#!/usr/bin/env bash
# The connected-apps path as real processes on Linux: real users and real SO_PEERCRED. The adapter, Boat Chat and
# the change service run under their own accounts; only Home Assistant and Signal K are stand-ins.
#
# Run as root in a disposable Linux container or a CI runner: it creates four users, one with the change service's real name, and removes them. It needs bash,
# python3 (standard library only) and useradd or adduser, and uses only loopback (port 8791 must be free). It does
# not check the systemd unit or an installed boat's folder modes beyond what it sets itself. All data is fictional.
#
#   docker run --rm --network none -v "$PWD:/src:ro" IMAGE_WITH_PYTHON3 bash /src/tests/test-agent-mcp-linux.sh
set -euo pipefail

[ "$(uname -s)" = Linux ] && [ "$(id -u)" = 0 ] || { echo "Run this as root on Linux." >&2; exit 2; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# The change service's account keeps its real name: Boat Chat checks who owns that socket.
CHAT=vsam-chat ADAPTER=vsam-adapter SERVICE=vesselstack-write OTHER=vsam-other
WORK="$(mktemp -d)"
CREATED=()

cleanup() {
  for user in "${CREATED[@]:-}"; do
    [ -n "$user" ] && { userdel "$user" 2>/dev/null || deluser "$user" 2>/dev/null || true; }
  done
  rm -rf "$WORK"
}
trap cleanup EXIT

for user in "$CHAT" "$ADAPTER" "$SERVICE" "$OTHER"; do
  id "$user" >/dev/null 2>&1 && { echo "User $user already exists; refusing to touch it." >&2; exit 2; }
  if command -v useradd >/dev/null; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$user"
  else
    adduser -S -D -H "$user"
  fi
  CREATED+=("$user")
done

mkdir -p "$WORK/app" "$WORK/config" "$WORK/data" "$WORK/tools" "$WORK/run" "$WORK/state" "$WORK/cred" \
  "$WORK/store" "$WORK/adapter-state" "$WORK/chat-state"
cp -r "$ROOT/agent-mcp" "$ROOT/agent-write" "$ROOT/boat-chat" "$ROOT/common" "$WORK/app/"
cp "$ROOT/tests/fixtures/fake_ha_rest.py" "$WORK/app/"
chmod -R u=rwX,go=rX "$WORK/app"
chmod 0755 "$WORK" "$WORK/run"
printf 'CONTROL_PANEL_TOKEN=fictional-config-secret\n' >"$WORK/config/control-panel.env"
chmod 0600 "$WORK/config/control-panel.env"
chmod 0700 "$WORK/config"
printf 'fictional-data-secret\n' >"$WORK/data/history"
chown -R "$CHAT" "$WORK/data" "$WORK/tools" "$WORK/chat-state"
chmod 0750 "$WORK/data"
chmod 0755 "$WORK/tools"
printf 'fictional-admin-token\n' >"$WORK/cred/ha-token"
chown -R "$SERVICE" "$WORK/run" "$WORK/state" "$WORK/cred"
chmod 0700 "$WORK/state" "$WORK/cred"
chmod 0400 "$WORK/cred/ha-token"
chown "$ADAPTER" "$WORK/adapter-state"
chmod 0700 "$WORK/adapter-state"
chgrp "$ADAPTER" "$WORK/store"
chmod 0750 "$WORK/store"

PYTHONDONTWRITEBYTECODE=1 WORK="$WORK" CHAT="$CHAT" ADAPTER="$ADAPTER" SERVICE="$SERVICE" OTHER="$OTHER" \
  python3 -B - <<'PY'
import http.server
import json
import os
import pwd
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

WORK = os.environ["WORK"]
APP = WORK + "/app"
sys.path[:0] = [APP, APP + "/agent-mcp"]
import fake_ha_rest as fake
import mcp_admin

CHAT, ADAPTER, SERVICE, OTHER = (pwd.getpwnam(os.environ[n]) for n in ("CHAT", "ADAPTER", "SERVICE", "OTHER"))
TOOLS, WRITE = WORK + "/tools/tools.sock", WORK + "/run/agent-write.sock"
failures, processes = [], []


def check(what, good, detail=""):
    print("%s %s" % ("ok  " if good else "FAIL", what) + ("" if good else "  " + str(detail)[:600]))
    if not good:
        failures.append(what)


def as_user(account):
    def become():
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    return become


def start(name, account, script, env):
    log = open("%s/%s.log" % (WORK, name), "ab")
    processes.append(subprocess.Popen([sys.executable, "-B", script], stdout=log, stderr=log, cwd=APP,
                                      env=dict(env, PATH=os.environ["PATH"], PYTHONDONTWRITEBYTECODE="1"),
                                      preexec_fn=as_user(account)))
    log.close()


def ask(account, path, request):
    """What `account` gets back from the Unix socket at `path`; b"" when it is closed without a byte."""
    program = """
import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(sys.argv[1])
data = b""
try:
    s.sendall(sys.stdin.buffer.read())
    while True:
        piece = s.recv(65536)
        if not piece: break
        data += piece
except (BrokenPipeError, ConnectionResetError):
    pass
sys.stdout.buffer.write(data)
"""
    done = subprocess.run([sys.executable, "-I", "-c", program, path], input=json.dumps(request).encode() + b"\n",
                          capture_output=True, preexec_fn=as_user(account) if account else None, timeout=60)
    return done.stdout if done.returncode == 0 else b"failed: " + done.stderr[-300:]


def post(method, params=None, token=None):
    request = urllib.request.Request(
        "http://127.0.0.1:8791/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode(),
        headers={"Authorization": "Bearer " + (token or TOKEN), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=40) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def tool(name, arguments=None):
    status, body = post("tools/call", {"name": name, "arguments": arguments or {}})
    if status != 200:
        return True, "%s %r" % (status, body)
    result = body["result"]
    return result["isError"], result["content"][0]["text"]


ha = fake.FakeHA().start()
ha.set_state("sensor.cabin_humidity", "42", {"unit_of_measurement": "%", "friendly_name": "Cabin humidity"})
ha.set_state("switch.example_load", "off", {"friendly_name": "Example load"})


class SignalK(http.server.BaseHTTPRequestHandler):
    """A stand-in Signal K: a fictional boat with a name and no position."""

    def do_GET(self):
        body = json.dumps({"name": "Example Boat"} if self.path.endswith("/self") else {}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


signalk = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SignalK)
threading.Thread(target=signalk.serve_forever, daemon=True).start()
admin = mcp_admin.Admin(WORK + "/store", WORK + "/adapter-state", uid=0, gid=ADAPTER.pw_gid,
                        state_uids={ADAPTER.pw_uid})
_, TOKEN = admin.add("laptop")
try:
    start("write", SERVICE, APP + "/agent-write/server.py", {
        "AGENT_WRITE_SOCKET": WRITE, "AGENT_WRITE_HA_URL": ha.url, "AGENT_WRITE_SUBMIT_UIDS": str(CHAT.pw_uid),
        "AGENT_WRITE_APPROVE_UIDS": "0", "STATE_DIRECTORY": WORK + "/state",
        "CREDENTIALS_DIRECTORY": WORK + "/cred"})
    start("chat", CHAT, APP + "/boat-chat/app.py", {
        "HOME": WORK + "/chat-state", "VESSELSTACK_ROOT": WORK, "VESSELSTACK_DATA": WORK + "/data",
        "BOAT_CHAT_STATE_DIR": WORK + "/chat-state", "BOAT_CHAT_HOST": "127.0.0.1", "BOAT_CHAT_PORT": "18765",
        "BOAT_CHAT_SHARE_IDENTITY": "false", "BOAT_CHAT_AGENT_TOOLS": "propose", "BOAT_CHAT_AGENT_MCP": "propose",
        "BOAT_CHAT_AGENT_TOOLS_UIDS": str(ADAPTER.pw_uid), "BOAT_CHAT_AGENT_TOOLS_SOCKET": TOOLS,
        "BOAT_CHAT_AGENT_WRITE_SOCKET": WRITE, "HOME_ASSISTANT_URL": ha.url,
        "HOME_ASSISTANT_TOKEN": fake.READONLY_TOKEN,
        "SIGNALK_URL": "http://127.0.0.1:%d" % signalk.server_address[1]})
    start("adapter", ADAPTER, APP + "/agent-mcp/server.py", {
        "AGENT_MCP_CHAT_UID": str(CHAT.pw_uid), "AGENT_MCP_TOOLS_SOCKET": TOOLS, "AGENT_MCP_DIR": WORK + "/store",
        "STATE_DIRECTORY": WORK + "/adapter-state", "AGENT_MCP_TEST_BIND": "1"})
    for _ in range(300):
        try:
            if os.path.exists(TOOLS) and os.path.exists(WRITE) and post("ping")[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.1)

    status, body = post("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "1"}})
    check("initialize", status == 200 and body["result"]["protocolVersion"] == "2025-11-25", (status, body))
    status, body = post("tools/list")
    names = [t["name"] for t in body["result"]["tools"]] if status == 200 else []
    check("list", "ha_entities" in names and "propose_automation" in names, (status, body))
    failed, text = tool("ha_entities", {"search": "humidity"})
    check("a read reaches the stand-in Home Assistant", not failed and "42" in text, text)
    failed, text = tool("propose_automation", {
        "name": "Example load below 40", "sensor_entity": "sensor.cabin_humidity",
        "target_entity": "switch.example_load", "on_below": 40, "off_above": 45, "unit": "%",
        "target_kind": "other", "when_sensor_unavailable": "turn_off"})
    check("a proposal is accepted", not failed, text)
    listed = ask(None, WRITE, {"v": 1, "op": "list", "args": {}}).decode()
    check("the proposal is labelled with the app's name", "Connected app: laptop" in listed, listed)
    check("a wrong key is refused", post("tools/list", token="vsmcp_00000000_" + "a" * 43)[0] == 401)

    probe = {"v": 1, "op": "health", "args": {}}
    check("the change service gives the adapter's account nothing", ask(ADAPTER, WRITE, probe) == b"",
          ask(ADAPTER, WRITE, probe))
    check("the tools socket answers the adapter's account", b'"ok"' in ask(ADAPTER, TOOLS, probe),
          ask(ADAPTER, TOOLS, probe))
    check("the tools socket gives a third account nothing", ask(OTHER, TOOLS, probe) == b"", ask(OTHER, TOOLS, probe))
    for name in ("config/control-panel.env", "data/history", "state", "cred/ha-token"):
        program = "import os,sys; p=sys.argv[1]; os.listdir(p) if os.path.isdir(p) else open(p).read()"
        done = subprocess.run([sys.executable, "-I", "-c", program, "%s/%s" % (WORK, name)], capture_output=True,
                              preexec_fn=as_user(ADAPTER), timeout=20)
        check("the adapter's account cannot read " + name, b"PermissionError" in done.stderr, done.stderr)
finally:
    for process in processes:
        process.terminate()
    for process in processes:
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
    ha.stop()

if failures:
    for name in ("chat", "adapter", "write"):
        with open("%s/%s.log" % (WORK, name), errors="replace") as handle:
            print("--- %s\n%s" % (name, handle.read()[-1500:]))
print("%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
PY
