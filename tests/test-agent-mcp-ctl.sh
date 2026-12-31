#!/bin/bash
# vesselstackctl agent-mcp and agent client, with the real controller, helper and adapter and a fake
# systemctl, tailscale and docker. It writes real system paths (/opt, /etc, /var/lib), so it runs only as
# root in a disposable container with no network:
#   docker run --rm --network none -v "$PWD:/src:ro" IMAGE bash /src/tests/test-agent-mcp-ctl.sh
set -euo pipefail
export VESSELSTACK_NONINTERACTIVE=true PYTHONDONTWRITEBYTECODE=1

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [ ! -f /.dockerenv ] || [ "$(id -u)" -ne 0 ] || [ -e /opt/vesselstack ]; then
    echo "SKIP: needs root in a disposable container" >&2
    exit 0
fi

ROOT=/opt/vesselstack
DATA=/opt/vesselstack-data
UNITS=/etc/systemd/system
STORE=/var/lib/vesselstack-agent-mcp-clients
STATE=/var/lib/vesselstack-agent-mcp
RECORD=/var/lib/vesselstack/agent-mcp-serve
T=$(mktemp -d)
export FAKE=$T/fake
LOG=$FAKE/calls.log
BIN=$T/bin
mkdir -p "$FAKE/active" "$FAKE/enabled" "$BIN"

fail() { echo "FAIL: $*" >&2; [ ! -f "$T/out" ] || sed 's/^/    | /' "$T/out" >&2; exit 1; }

cat > "$BIN/systemctl" <<'EOT'
#!/usr/bin/env python3
import os, signal, socket, subprocess, sys, time
fake = os.environ["FAKE"]
args = sys.argv[1:]
open(fake + "/calls.log", "a").write("systemctl %s\n" % " ".join(args))
words = [a for a in args if not a.startswith("-")]
verb = words[0] if words else ""
if verb == "show":
    unit = words[-1]
    if "LoadState" in args:
        path = "/etc/systemd/system/" + unit
        if os.path.islink(path) and os.readlink(path) == "/dev/null":
            print("masked")
        else:
            print("loaded" if os.path.exists(path) else "not-found")
    if "--property=Listen" in args and os.path.exists(fake + "/active/" + unit):
        if "--value" not in args:
            print("ActiveState=active")
        print(("" if "--value" in args else "Listen=") + "127.0.0.1:8791 (Stream)")
    sys.exit(0)
units = words[1:]
step = "%s %s" % (verb, " ".join(units))

def once(name):
    path = "%s/did-%s" % (fake, name)
    if os.path.exists(path):
        return False
    open(path, "w").close()
    return True

wanted = os.environ.get("FAKE_SIGNAL", "")
if wanted and wanted.rsplit(":", 1)[0] == step.strip() and once("signal"):
    os.kill(os.getppid(), getattr(signal, "SIG" + wanted.rsplit(":", 1)[1]))
    time.sleep(0.2)
if os.environ.get("FAKE_FAIL") == step.strip() and once("fail"):
    sys.exit(1)

def kill_saved(name):
    try:
        os.kill(int(open(fake + "/" + name).read()), signal.SIGKILL)
        os.unlink(fake + "/" + name)
        time.sleep(0.2)
    except (OSError, ValueError):
        pass

SOCKET, SERVICE = "vesselstack-agent-mcp.socket", "vesselstack-agent-mcp.service"

def stop_adapter():
    kill_saved("adapter.pid")

# Stands in for systemd holding the socket: it keeps the listener and hands it to each adapter it starts.
HOLDER = """
import os, signal, socket, subprocess, sys
fake = sys.argv[1]
listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", 8791))
listener.listen(32)
os.dup2(listener.fileno(), 3)
def adapter(*_):
    env = dict(os.environ, AGENT_MCP_CHAT_UID="1000", STATE_DIRECTORY="/var/lib/vesselstack-agent-mcp", LISTEN_FDS="1")
    os.makedirs(env["STATE_DIRECTORY"], exist_ok=True)
    log = open(fake + "/adapter.log", "a")
    child = subprocess.Popen(["sh", "-c", "LISTEN_PID=$$ exec python3 -B /opt/vesselstack/agent-mcp/server.py"], env=env,
                             pass_fds=(3,), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    open(fake + "/adapter.pid", "w").write(str(child.pid))
signal.signal(signal.SIGUSR1, adapter)
open(fake + "/holder.ready", "w").close()
while True:
    signal.pause()
"""

def start_socket():
    if os.path.exists(fake + "/active/" + SOCKET):
        return
    if os.environ.get("FAKE_SQUAT") and once("squat"):  # another program takes the port first
        squat = subprocess.Popen(["python3", "-c", "import socket,time; s=socket.socket(); "
                                  "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1',8791)); "
                                  "s.listen(); time.sleep(120)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        open(fake + "/squat.pid", "w").write(str(squat.pid))
        time.sleep(0.5)
    if os.path.exists(fake + "/holder.ready"):
        os.unlink(fake + "/holder.ready")
    holder = subprocess.Popen(["python3", "-c", HOLDER, fake], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        if os.path.exists(fake + "/holder.ready"):
            break
        if holder.poll() is not None:
            sys.exit(1)
        time.sleep(0.05)
    open(fake + "/holder.pid", "w").write(str(holder.pid))
    open(fake + "/active/" + SOCKET, "w").close()

def start(unit):
    if unit == SOCKET:
        return start_socket()
    if unit == SERVICE:
        start_socket()  # Requires= on the socket
    open("%s/active/%s" % (fake, unit), "w").close()
    if unit == "vesselstack-chat.service":
        path = "/run/vesselstack-agent-tools/tools.sock"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            os.unlink(path)
        line = open("/etc/systemd/system/" + unit).read()
        planted = os.environ.get("FAKE_PLANT")
        if planted and once("plant"):
            override = "/opt/vesselstack-data/boat-chat/boat-chat.env"
            os.unlink(override)
            kind = os.environ.get("FAKE_PLANT_AS", "link")
            if kind == "fifo":
                os.mkfifo(override)
            else:
                (os.link if kind == "hardlink" else os.symlink)(planted, override)
        kill_saved("chat.pid")
        if "BOAT_CHAT_AGENT_MCP=off" not in line:
            # A listening socket, or with FAKE_NO_SOCKET only the file an earlier process left behind.
            if os.environ.get("FAKE_NO_SOCKET"):
                socket.socket(socket.AF_UNIX).bind(path)
            else:
                listen = ("import socket,sys,time; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(); "
                          "[c[0].close() for c in iter(s.accept, None)]")
                child = subprocess.Popen(["python3", "-c", listen, path], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                open(fake + "/chat.pid", "w").write(str(child.pid))
                time.sleep(0.5)
    if unit == "vesselstack-agent-mcp.service" and not os.environ.get("FAKE_NO_ADAPTER"):
        stop_adapter()
        os.kill(int(open(fake + "/holder.pid").read()), signal.SIGUSR1)
        time.sleep(0.7)

def stop(unit):
    if os.path.exists("%s/active/%s" % (fake, unit)):
        os.unlink("%s/active/%s" % (fake, unit))
    if unit == SOCKET:
        kill_saved("holder.pid")
        stop(SERVICE)
    if unit == SERVICE:
        stop_adapter()

for unit in units:
    flag = "%s/enabled/%s" % (fake, unit)
    if verb == "is-active":
        sys.exit(0 if os.path.exists("%s/active/%s" % (fake, unit)) else 3)
    if verb == "is-enabled":
        sys.exit(0 if os.path.exists(flag) else 1)
    if verb == "is-failed":
        sys.exit(1)
    if verb in ("start", "restart"):
        start(unit)
    if verb == "stop":
        stop(unit)
    if verb == "enable":
        open(flag, "w").close()
    if verb == "disable":
        if os.path.exists(flag):
            os.unlink(flag)
        if "--now" in args:
            stop(unit)
EOT

cat > "$BIN/tailscale" <<'EOT'
#!/usr/bin/env python3
import json, os, signal, sys, time
fake = os.environ["FAKE"]
args = sys.argv[1:]
open(fake + "/calls.log", "a").write("tailscale %s\n" % " ".join(args))
path = fake + "/serve.json"
# No network map (offline after a reboot, or `tailscale down`): not Running, an empty serve status with exit 0, no
# change possible. serve.json, the saved configuration, is left as it is and answers again when back online.
no_netmap = os.environ.get("FAKE_TS_NO_NETMAP") or os.path.exists(fake + "/no-netmap")
if args[:2] == ["status", "--json"]:
    print(json.dumps({"BackendState": "Starting" if no_netmap else os.environ.get("FAKE_TS_STATE", "Running"),
                      "Self": {"DNSName": "boat.example-tailnet.ts.net.", "Online": not no_netmap},
                      "TailscaleIPs": ["100.64.0.1"]}))
    sys.exit(0)
if args[:1] != ["serve"]:
    sys.exit(0)
if no_netmap:
    if args[1:] == ["status", "--json"]:
        print("{}")
        sys.exit(0)
    sys.exit("netMap is nil")
if args[1:] == ["status", "--json"]:
    if os.environ.get("FAKE_TS_UNREADABLE"):
        sys.exit(1)
    times = int(os.environ.get("FAKE_TS_UNREADABLE_TIMES", "0"))
    if times:  # unreadable that many times, then readable
        seen = fake + "/did-unreadable"
        count = int(open(seen).read()) if os.path.exists(seen) else 0
        if count < times:
            open(seen, "w").write(str(count + 1))
            sys.exit(1)
    # As the real CLI: null until something has been served.
    sys.stdout.write(open(path).read() if os.path.exists(path) else "null")
    sys.exit(0)
config = json.load(open(path)) if os.path.exists(path) else {}
if "--bg" in args:
    if os.environ.get("FAKE_TS_FAIL"):
        sys.exit(1)
    port = args[2].split("=")[1]
    config.setdefault("TCP", {})[port] = {"HTTPS": True}
    config.setdefault("Web", {})["boat.example-tailnet.ts.net:" + port] = {"Handlers": {"/": {"Proxy": args[3]}}}
elif args[-1] == "off":
    if os.environ.get("FAKE_TS_OFF_FAIL"):  # the handler stays
        sys.exit(1)
    port = args[1].split("=")[1]
    config.get("TCP", {}).pop(port, None)
    config.get("Web", {}).pop("boat.example-tailnet.ts.net:" + port, None)
    config = {k: v for k, v in config.items() if v}
json.dump(config, open(path, "w"))
if "--bg" in args and os.environ.get("FAKE_TS_PUBLISH_THEN_FAIL"):  # published, but reported as failed
    sys.exit(1)
if "--bg" in args:
    if os.environ.get("FAKE_TS_LOSE_NETMAP"):  # the network goes away right after the publish
        open(fake + "/no-netmap", "w").close()
    if os.environ.get("FAKE_TS_BREAK_RECORD"):
        os.makedirs("/var/lib/vesselstack/agent-mcp-serve/x", exist_ok=True)
    wanted = os.environ.get("FAKE_SIGNAL", "")
    if wanted.startswith("serve:") and not os.path.exists(fake + "/did-signal"):
        open(fake + "/did-signal", "w").close()
        pid = os.getpid()
        while pid > 1:
            pid = int(open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[1])
            command = open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
            if any(part.endswith(b"vesselstackctl") for part in command[:2]):
                os.kill(pid, getattr(signal, "SIG" + wanted.split(":")[1]))
                break
EOT
printf '#!/bin/bash\nexit 0\n' > "$BIN/docker"
chmod +x "$BIN"/*
export PATH="$BIN:$PATH" VESSELSTACK_AGENT_MCP_WAIT=4 VESSELSTACK_AGENT_MCP_STATUS_PAUSE=0

useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vesselstack-agent
AGENT_GID=$(id -g vesselstack-agent)

install_boat() {
    mkdir -p "$ROOT/config" "$ROOT/installer" "$DATA/boat-chat" "$UNITS"
    cp -r "$REPO_ROOT/common" "$REPO_ROOT/agent-mcp" "$REPO_ROOT/control-panel" "$REPO_ROOT/boat-chat" "$ROOT/"
    cp -r "$REPO_ROOT/scripts" "$REPO_ROOT/common" "$ROOT/installer/"
    cat > "$ROOT/config/vesselstack.env" <<EOT
VESSELSTACK_ROOT=$ROOT
VESSELSTACK_DATA=$DATA
VESSELSTACK_USER=root
BOAT_NAME='Example Boat'
CONTROL_PANEL_HOST=127.0.0.1
CONTROL_PANEL_PORT=8780
AGENT_MCP_MODE="off"
EOT
    printf 'CONTROL_PANEL_HOST=127.0.0.1\nCONTROL_PANEL_PORT=8780\n' > "$ROOT/config/control-panel.env"
    printf 'BOAT_CHAT_HOST=127.0.0.1\nBOAT_CHAT_PORT=8765\nBOAT_CHAT_AGENT_TOOLS=propose\n' > "$ROOT/config/boat-chat.env"
    chmod 0600 "$ROOT"/config/*.env
    sed -e "s|@VESSELSTACK_USER@|root|g" -e "s|@VESSELSTACK_ROOT@|$ROOT|g" -e "s|@VESSELSTACK_DATA@|$DATA|g" \
        -e "s|@AGENT_UID@|$AGENT_GID|g" -e "s|@AGENT_MCP_MODE@|off|g" \
        "$REPO_ROOT/systemd/vesselstack-chat.service.in" > "$UNITS/vesselstack-chat.service"
    sed -e "s|@VESSELSTACK_ROOT@|$ROOT|g" -e "s|@VESSELSTACK_DATA@|$DATA|g" -e "s|@CHAT_UID@|1000|g" \
        "$REPO_ROOT/systemd/vesselstack-agent-mcp.service.in" > "$UNITS/vesselstack-agent-mcp.service"
    sed -e "s|@VESSELSTACK_ROOT@|$ROOT|g" "$REPO_ROOT/systemd/vesselstack-agent-mcp.socket.in" > "$UNITS/vesselstack-agent-mcp.socket"
    install -d -m 0750 -o root -g vesselstack-agent "$STORE"
    : > "$FAKE/active/vesselstack-chat.service"
}
install_boat

ctl() { "$REPO_ROOT/scripts/vesselstackctl" "$@" > "$T/out" 2>&1; }
run() { rm -f "$FAKE"/did-*; ctl "$@"; }
ok() { run "$@" || fail "expected success: $*"; }
refused() { if run "$@"; then fail "expected refusal: $*"; fi; }
said() { grep -q -- "$1" "$T/out" || fail "missing message: $1"; }
unsaid() { if grep -q -- "$1" "$T/out"; then fail "unexpected message: $1"; fi; }
mode() { sed -n 's/^AGENT_MCP_MODE=//p' "$ROOT/config/vesselstack.env" | tr -d '"'; }
line() { sed -n 's/^Environment=BOAT_CHAT_AGENT_MCP=//p' "$UNITS/vesselstack-chat.service"; }
serve() { cat "$FAKE/serve.json" 2>/dev/null || echo '{}'; }
field() { python3 -I -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))[sys.argv[2]]))' "$T/out" "$1"; }
changed() { grep -c -E 'tailscale serve (--bg|--https=[0-9]+ off|reset)|tailscale funnel' "$LOG" || true; }
# HTTP status of an initialize request to the running adapter with TOKEN, under the tailnet host name. No Boat
# Chat answers in this test, so an accepted key gets 503 and a refused one 401.
http() {
    curl -s -o /dev/null -m 5 -w '%{http_code}' -X POST http://127.0.0.1:8791/mcp \
        -H 'Host: boat.example-tailnet.ts.net:8791' -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
        -H "Authorization: Bearer $1" \
        -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' || true
}
assert_off() {
    [ "$(mode)" = off ] || fail "$1: mode is $(mode)"
    [ "$(line)" = off ] || fail "$1: chat unit says $(line)"
    [ ! -e "$FAKE/active/vesselstack-agent-mcp.service" ] || fail "$1: adapter active"
    [ ! -e "$FAKE/enabled/vesselstack-agent-mcp.service" ] || fail "$1: adapter enabled"
    [ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] || fail "$1: port still held"
    [ ! -e "$FAKE/enabled/vesselstack-agent-mcp.socket" ] || fail "$1: socket enabled"
    [ "$(serve)" = '{}' ] || fail "$1: still serving $(serve)"
    [ ! -f "$RECORD" ] || fail "$1: record left"
    [ ! -f "$STORE/hosts" ] || fail "$1: hosts left"
}

# Off: status has the whole shape, add is refused, disable without a record runs no tailscale serve.
ok agent-mcp status --json
python3 -I - "$T/out" <<'PY' || fail "status shape"
import json, sys
d = json.load(open(sys.argv[1]))
assert d == {"ok": True, "mode": "off", "lookups": "propose", "effective": "off", "service": "inactive",
             "published": False, "local": False, "address": None, "clients": [], "problem": None}, d
PY
refused agent client add laptop --json
[ "$(field code)" = '"off"' ] || fail "add while off"
ok agent client list
ok agent client list --json
ok agent client revoke --all
: > "$LOG"
ok agent-mcp disable
if grep -q 'tailscale serve' "$LOG"; then fail "disable without a record ran tailscale serve"; fi
echo "ok - off"

# Anything else on 8791 is refused and left byte for byte; so are an unreadable status and a stopped tailnet.
for foreign in \
    '{"TCP":{"8791":{"HTTPS":true}},"Web":{"boat.example-tailnet.ts.net:8791":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:9999"}}}}}' \
    '{"TCP":{"8791":{"TCPForward":"127.0.0.1:22"}}}' \
    '{"AllowFunnel":{"boat.example-tailnet.ts.net:8791":true}}' \
    '{"Foreground":{"abc":{"TCP":{"8791":{"HTTPS":true}}}}}' \
    '{"TCP":{"8791":{"HTTPS":true}},"Web":{"boat.example-tailnet.ts.net:8791":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8791"}}}}}' \
    'not json'; do
    printf '%s\n' "$foreign" > "$FAKE/serve.json"
    cp "$FAKE/serve.json" "$T/foreign"
    : > "$LOG"
    refused agent-mcp enable
    said "Nothing was changed"
    cmp -s "$T/foreign" "$FAKE/serve.json" || fail "a foreign handler was changed"
    [ "$(changed)" -eq 0 ] || fail "enable ran a serve change over: $foreign"
    ok agent-mcp disable
    cmp -s "$T/foreign" "$FAKE/serve.json" || fail "disable changed a foreign handler"
    [ "$(mode)" = off ] || fail "refused enable changed the mode"
done
rm -f "$FAKE/serve.json"
FAKE_TS_STATE=NeedsLogin refused agent-mcp enable
assert_off "tailnet down"
python3 -c 'import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1",8791)); s.listen(); time.sleep(60)' &
squatter=$!
sleep 1
refused agent-mcp enable
said "Port 8791"
kill "$squatter"; wait "$squatter" 2>/dev/null || true
assert_off "port taken"
echo "ok - refusals"

# A failure at every step, then an interrupt, undoes everything.
for inject in FAKE_FAIL=daemon-reload 'FAKE_FAIL=restart vesselstack-chat.service' FAKE_NO_SOCKET=1 \
    'FAKE_FAIL=enable vesselstack-agent-mcp.socket' 'FAKE_FAIL=start vesselstack-agent-mcp.socket' \
    'FAKE_FAIL=enable vesselstack-agent-mcp.service' 'FAKE_FAIL=restart vesselstack-agent-mcp.service' \
    'FAKE_SIGNAL=start vesselstack-agent-mcp.socket:TERM' \
    FAKE_NO_ADAPTER=1 HOSTS=1 FAKE_TS_FAIL=1 FAKE_TS_BREAK_RECORD=1 \
    'FAKE_SIGNAL=restart vesselstack-chat.service:TERM' 'FAKE_SIGNAL=restart vesselstack-chat.service:INT' \
    'FAKE_SIGNAL=restart vesselstack-agent-mcp.service:HUP' FAKE_SIGNAL=serve:TERM FAKE_SIGNAL=serve:INT FAKE_SIGNAL=serve:HUP; do
    rm -f "$FAKE"/did-*
    [ "$inject" != HOSTS=1 ] || mkdir -p "$STORE/hosts/x"
    if env "$inject" "$REPO_ROOT/scripts/vesselstackctl" agent-mcp enable > "$T/out" 2>&1; then fail "enable survived $inject"; fi
    said "NOT turned on"
    if [ "$inject" = FAKE_TS_BREAK_RECORD=1 ] || [ "$inject" = HOSTS=1 ]; then
        # The thing in the way cannot be removed by the rollback either: it says so.
        said "could not be put back completely"
        rm -rf "${RECORD:?}" "${STORE:?}/hosts"
        [ "$(serve)" = '{}' ] || fail "$inject: handler left"
        if [ -e "$FAKE/active/vesselstack-agent-mcp.socket" ]; then ok agent-mcp disable; fi  # the port was kept
    else
        said "Nothing was changed"
    fi
    assert_off "$inject"
done
# A Boat Chat that was stopped is stopped again.
rm -f "$FAKE/active/vesselstack-chat.service"
FAKE_FAIL='enable vesselstack-agent-mcp.service' refused agent-mcp enable
said "Nothing was changed"
[ ! -e "$FAKE/active/vesselstack-chat.service" ] || fail "a failed enable left Boat Chat running"
: > "$FAKE/active/vesselstack-chat.service"
echo "ok - rollback"

# Enable, give an app a key, and use it against the real adapter.
ok agent-mcp enable
said "What leaves the boat"
said "Boat lookups"
said "https://boat.example-tailnet.ts.net:8791/mcp"
[ "$(mode)" = read ] && [ "$(line)" = read ] || fail "mode after enable"
[ "$(cat "$STORE/hosts")" = boat.example-tailnet.ts.net:8791 ] || fail "hosts"
[ "$(stat -c '%a %U %G' "$STORE/hosts")" = '640 root vesselstack-agent' ] || fail "hosts mode"
[ "$(cat "$RECORD")" = boat.example-tailnet.ts.net:8791 ] || fail "record"
[ "$(stat -c '%a %U %G' "$RECORD")" = '600 root root' ] || fail "record mode"
[ -e "$FAKE/enabled/vesselstack-agent-mcp.service" ] || fail "not enabled at boot"
: > "$T/all-output"
ok agent client add laptop
token=$(grep -o '^vsmcp_[0-9a-f]\{8\}_[A-Za-z0-9_-]*$' "$T/out")
[ "$(grep -c "$token" "$T/out")" -eq 1 ] || fail "token not printed exactly once"
said 'read -rs VESSELSTACK_MCP_TOKEN && export VESSELSTACK_MCP_TOKEN'
# shellcheck disable=SC2016  # the variable is printed as is, for the owner's computer to expand
said "claude mcp add --transport http --scope user vesselstack https://boat.example-tailnet.ts.net:8791/mcp --header 'Authorization: Bearer \${VESSELSTACK_MCP_TOKEN}'"
said "codex mcp add vesselstack --url https://boat.example-tailnet.ts.net:8791/mcp --bearer-token-env-var VESSELSTACK_MCP_TOKEN"
[ "$(http "$token")" = 503 ] || fail "the new token was not accepted: $(http "$token")"
ok agent-mcp status --json
[ "$(field published)" = true ] && [ "$(field service)" = '"active"' ] && [ "$(field problem)" = null ] || fail "status when on"
cat "$T/out" >> "$T/all-output"
ok agent client list --json
cat "$T/out" >> "$T/all-output"
ok agent-mcp status
said "Apps with a working key: laptop"
cat "$T/out" >> "$T/all-output"
secret=${token#vsmcp_????????_}  # the secret may itself hold "_"
[ "${#secret}" -eq 43 ] || fail "unexpected key shape"
if grep -rq -- "$secret" "$T/all-output" "$LOG" "$FAKE/adapter.log" /var/lib/vesselstack* "$ROOT" "$DATA" "$UNITS"; then
    fail "the token was kept or repeated somewhere"
fi
ok agent client add phone --days 30 --json
[ "$(field ok)" = true ] || fail "add --json"
ok agent client revoke phone
refused agent client revoke nobody --json
[ "$(field code)" = '"not_found"' ] || fail "revoke code"
rc=0; run agent client add || rc=$?
[ "$rc" -eq 2 ] || fail "usage exit was $rc"
echo "ok - on, key accepted"

# Switching modes keeps the key; a failed switch keeps the mode it had.
FAKE_FAIL='restart vesselstack-chat.service' refused agent-mcp enable --propose
said "Nothing was changed: connected apps are on (read)"
[ "$(mode)" = read ] && [ "$(line)" = read ] && [ "$(cat "$RECORD")" = boat.example-tailnet.ts.net:8791 ] || fail "failed switch"
[ "$(http "$token")" = 503 ] || fail "failed switch lost access"
ok agent-mcp enable --propose
[ "$(mode)" = propose ] && [ "$(line)" = propose ] || fail "propose"
FAKE_SIGNAL='restart vesselstack-agent-mcp.service:TERM' refused agent-mcp enable --local
[ "$(mode)" = propose ] && [ -f "$RECORD" ] && [ "$(serve)" != '{}' ] || fail "interrupted switch to local"
ok agent-mcp enable --local
[ "$(serve)" = '{}' ] && [ ! -f "$RECORD" ] && [ ! -f "$STORE/hosts" ] || fail "local still published"
ok agent-mcp status --json
[ "$(field local)" = true ] && [ "$(field address)" = '"http://127.0.0.1:8791/mcp"' ] || fail "local status"
ok agent-mcp enable
sed -i 's/^BOAT_CHAT_AGENT_TOOLS=.*/BOAT_CHAT_AGENT_TOOLS=off/' "$ROOT/config/boat-chat.env"
ok agent-mcp enable
said "Boat lookups is OFF"
ok agent-mcp status --json
[ "$(field effective)" = '"off"' ] || fail "effective with lookups off"
printf 'BOAT_CHAT_AGENT_TOOLS=read\n' > "$DATA/boat-chat/boat-chat.env"
ok agent-mcp status --json
[ "$(field lookups)" = '"read"' ] || fail "saved lookups setting ignored"
echo "ok - switching"

# remote disable removes our handler only; disable keeps the keys; enable brings them back.
ok remote disable
[ "$(serve)" = '{}' ] && [ ! -f "$RECORD" ] || fail "remote disable left the handler"
ok agent-mcp enable
ok agent-mcp disable
assert_off disable
ok agent-mcp enable
[ "$(http "$token")" = 503 ] || fail "disable removed the keys"
echo "ok - disable"

# A Control Panel passphrase change and access strict remove every key.
printf 'example-passphrase-1\n' > "$T/pass"
ok passphrase set --stdin panel < "$T/pass"
said "Access keys of connected AI apps were removed"
[ "$(http "$token")" = 401 ] || fail "passphrase change kept the key"
ok agent client add laptop --json
token=$(field token | tr -d '"')
cp "$ROOT/agent-mcp/mcp_admin.py" "$T/helper"
printf 'raise SystemExit(3)\n' > "$ROOT/agent-mcp/mcp_admin.py"
printf 'example-passphrase-2\n' > "$T/pass"
rc=0; run passphrase set panel --stdin < "$T/pass" || rc=$?
[ "$rc" -eq 5 ] || fail "a failed removal exited $rc"
said "may still be connected"
refused access strict --stdin < "$T/pass"
said "Connected AI apps were NOT removed"
[ -e "$STORE/apps-to-be-removed" ] || fail "no removal marker"
[ "$(http "$token")" = 401 ] || fail "a key worked while its removal was waiting"
[ -e "$ROOT/config/.strict-signout-pending" ] || fail "a failed revoke cleared the marker"
cp "$T/helper" "$ROOT/agent-mcp/mcp_admin.py"
ok access strict --stdin < "$T/pass"
[ ! -e "$ROOT/config/.strict-signout-pending" ] || fail "marker left"
[ "$(http "$token")" = 401 ] || fail "access strict kept the key"
[ ! -e "$STORE/apps-to-be-removed" ] || fail "removal marker left"
# A switch to strict that is abandoned after the passphrase step still removes the keys.
ok agent client add laptop --json
token=$(field token | tr -d '"')
[ "$(http "$token")" = 503 ] || fail "no live key before the abandoned switch"
mkdir "$ROOT/config/.strict-signout-pending"
refused access strict --stdin < "$T/pass"
said "Could not record the pending strict sign-out marker"
[ "$(http "$token")" = 401 ] || fail "an abandoned switch kept the key"
rmdir "$ROOT/config/.strict-signout-pending"
# The installer's own switch to strict, and its finishing of an interrupted one, remove the keys too.
installer_step() {  # $@: a step of scripts/lib/access-mode.sh
    bash -c 'set -euo pipefail; source "$1"; shift; "$@"' _ "$REPO_ROOT/scripts/lib/access-mode.sh" "$@" > "$T/out" 2>&1
}
for step in "vs_strict_access_step $ROOT $DATA" "vs_easy_access_step $ROOT $DATA 0 127.0.0.1 8780"; do
    ok agent client add laptop --json
    token=$(field token | tr -d '"')
    [ "$(http "$token")" = 503 ] || fail "no live key before $step"
    : > "$ROOT/config/.strict-signout-pending"
    cp "$ROOT/agent-mcp/mcp_admin.py" "$T/helper"
    printf 'raise SystemExit(3)\n' > "$ROOT/agent-mcp/mcp_admin.py"
    # shellcheck disable=SC2086  # words on purpose
    if installer_step $step; then fail "$step: succeeded with the keys left"; fi
    said "connected AI apps were NOT removed"
    [ -e "$ROOT/config/.strict-signout-pending" ] || fail "$step: marker cleared with the keys left"
    cp "$T/helper" "$ROOT/agent-mcp/mcp_admin.py"
    # A linked list is not followed.
    mv "$STORE" "$T/elsewhere"
    ln -s "$T/elsewhere" "$STORE"
    cp "$T/elsewhere/clients.json" "$T/clients-before"
    # shellcheck disable=SC2086
    if installer_step $step; then fail "$step: succeeded over a linked store"; fi
    cmp -s "$T/clients-before" "$T/elsewhere/clients.json" || fail "$step: written through the link"
    rm "$STORE"
    mv "$T/elsewhere" "$STORE"
    # shellcheck disable=SC2086
    installer_step $step || fail "$step"
    [ ! -e "$ROOT/config/.strict-signout-pending" ] || fail "$step: marker left"
    [ "$(http "$token")" = 401 ] || fail "$step: a key still works"
done
echo "ok - sign-in changes"

# A removal that could not rewrite the list: no key works, every place says so, and only rewriting the list ends it.
ok agent client add laptop --json
token=$(field token | tr -d '"')
cp "$ROOT/agent-mcp/mcp_clients.py" "$T/clients.py"
printf '\ndef write_atomically(*_, **__):\n    raise OSError(28, "No space left on device")\n' >> "$ROOT/agent-mcp/mcp_clients.py"
printf 'example-passphrase-2\n' > "$T/pass"
rc=0; run passphrase set --stdin panel < "$T/pass" || rc=$?
[ "$rc" -eq 5 ] || fail "a blocked removal exited $rc"
said "No app key works now"
[ -e "$STORE/apps-blocked" ] || fail "no block marker"
[ "$(http "$token")" = 401 ] || fail "a blocked key worked"
ok agent client revoke --all
said "marked to be removed"
refused agent client add phone
said "an earlier removal did not finish"
refused agent-mcp enable
said "an earlier removal did not finish"
run doctor || true
said "no connected AI app key works"
ok agent-mcp status --json
[ "$(field clients)" = null ] || fail "status listed apps while blocked"
ok agent-mcp status
said "No app key works"
said "Apps with a working key: none"
ok agent client list
said blocked
unsaid active
cp "$T/clients.py" "$ROOT/agent-mcp/mcp_clients.py"
# The marker alone, with no list, is still asked about and cleared.
rm -f -- "$STORE/clients.json"
: > "$STORE/apps-blocked"
ok agent client revoke --all
[ ! -e "$STORE/apps-blocked" ] || fail "a marker without a list was left"
echo "ok - blocked keys"

# Removing a key does not wait for whatever holds the lifecycle lock; adding and turning off do.
ok agent client add laptop --json
token=$(field token | tr -d '"')
ok agent client add phone --json
python3 -I "$ROOT/common/lifecycle_lock.py" run --root "$ROOT" --system-root "" -- \
    bash -c 'touch "$1"; while [ -e "$1" ]; do sleep 0.2; done' _ "$T/locked" &
holder=$!
for _ in $(seq 100); do if [ -e "$T/locked" ]; then break; fi; sleep 0.1; done
[ -e "$T/locked" ] || fail "the lock was not taken"
refused agent client add tablet
refused agent-mcp disable
ok agent client revoke phone
[ "$(http "$token")" = 503 ] || fail "revoking one app removed another"
ok agent client revoke --all
[ "$(http "$token")" = 401 ] || fail "a key worked after revoke --all under the lock"
rm -f "$T/locked"
wait "$holder" || fail "the lock holder failed"
echo "ok - revoke under the lifecycle lock"

# The port is held by the socket unit, never free while the address is published.
held() {
    [ -e "$FAKE/active/vesselstack-agent-mcp.socket" ] || return 1
    ! python3 -c 'import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1",8791))' 2>/dev/null
}
probe() {
    python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from common import port_probe
print(len(port_probe.inspect_ports([dict(service="agent-mcp", label="x", host="127.0.0.1", port=8791, key="")], Path(sys.argv[1]))))' "$ROOT"
}
ok agent-mcp enable
[ "$(probe)" = 0 ] || fail "our own socket read as a conflict"
kill -KILL "$(cat "$FAKE/adapter.pid")"
sleep 1
held || fail "the port was free after the adapter died"
ok agent-mcp status --json
[ "$(field published)" = true ] || fail "status after the adapter died"
echo "ok - adapter killed, port held"

# Readiness fails because another program takes the port first: an address already published is removed.
systemctl stop vesselstack-agent-mcp.socket
ok agent-mcp status --json
grep -q 'not held' "$T/out" || fail "status did not report a port that is not held"
: > "$LOG"
FAKE_SQUAT=1 refused agent-mcp enable
[ "$(serve)" = '{}' ] && [ ! -f "$RECORD" ] || fail "an address stayed on a port that is not the adapter's"
if grep -q 'tailscale serve --bg' "$LOG"; then fail "published over a foreign listener"; fi
[ "$(probe)" = 1 ] || fail "a foreign listener was not a conflict"
kill "$(cat "$FAKE/squat.pid")"; rm "$FAKE/squat.pid"; sleep 1
ok agent-mcp disable
assert_off "after the foreign listener"
FAKE_SQUAT=1 refused agent-mcp enable
said "could not be taken"
kill "$(cat "$FAKE/squat.pid")"; rm "$FAKE/squat.pid"; sleep 1
assert_off "foreign listener, first enable"
echo "ok - foreign listener"

# A withdrawal that fails: the port stays held, no data is served, the keys stay, a rerun finishes.
ok agent-mcp enable
# shellcheck disable=SC2086  # two words on purpose
for command in 'agent-mcp disable' 'remote disable'; do
    FAKE_TS_OFF_FAIL=1 refused $command
    said "sudo tailscale serve --https=8791 off && sudo vesselstackctl agent-mcp disable"
    held || fail "$command: port released with the handler still there"
    [ -e "$FAKE/enabled/vesselstack-agent-mcp.socket" ] || fail "$command: the port would be free after a boot"
    [ "$(mode)" = off ] && [ "$(line)" = off ] && [ -f "$RECORD" ] && [ -f "$STORE/clients.json" ] || fail "$command: state"
    ok agent-mcp status --json
    grep -q 'may still be published' "$T/out" || fail "$command: status"
    ok agent-mcp disable
    assert_off "rerun after $command"
    ok agent-mcp enable
done
# systemd will not enable the socket: the port is held now, and it says that a restart frees it.
rm "$FAKE/enabled/vesselstack-agent-mcp.socket"
FAKE_TS_OFF_FAIL=1 FAKE_FAIL='enable vesselstack-agent-mcp.socket' refused agent-mcp disable
said "held now, but it will NOT be held after a restart"
said "sudo systemctl enable vesselstack-agent-mcp.socket"
unsaid "stays held"
held || fail "not enabled: the port was given back"
ok agent-mcp disable
assert_off "after a socket that could not be enabled"
ok agent-mcp enable
echo "ok - failed withdrawal"

# A failed switch with the adapter already stopped keeps the port and the address as they were.
systemctl stop vesselstack-agent-mcp.service
FAKE_FAIL='restart vesselstack-chat.service' refused agent-mcp enable --propose
said "Nothing was changed"
held && [ -f "$RECORD" ] && [ "$(serve)" != '{}' ] || fail "rollback lost the port or the address"
[ ! -e "$FAKE/active/vesselstack-agent-mcp.service" ] || fail "rollback left a stopped adapter running"
# With the port not held beforehand, a failed enable leaves no address behind.
systemctl stop vesselstack-agent-mcp.socket
FAKE_FAIL='restart vesselstack-chat.service' refused agent-mcp enable --propose
said "was not held for it before"
said "now without a tailnet address"
unsaid "Nothing was changed"
[ "$(serve)" = '{}' ] && [ ! -f "$RECORD" ] && [ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] || fail "an address without a held port"
echo "ok - rollback with a stopped adapter"

# Stopping: the handler is removed first.
ok agent-mcp enable
: > "$LOG"
ok agent-mcp disable
order=$(grep -E 'serve --https=8791 off|disable --now vesselstack-agent-mcp' "$LOG" | head -n 1)
case "$order" in tailscale*) ;; *) fail "the port was given back before the handler went" ;; esac

# A publish cut off before its record: disable and enable both finish it.
ok agent-mcp enable
mv "$RECORD" "$RECORD.intent"
ok agent-mcp disable
assert_off "intent only, disable"
[ ! -e "$RECORD.intent" ] || fail "intent left"
ok agent-mcp enable
mv "$RECORD" "$RECORD.intent"
ok agent-mcp enable
[ -f "$RECORD" ] && [ ! -e "$RECORD.intent" ] || fail "enable did not finish the publish"

# A recorded name that is no longer this boat's: the old handler goes and the new name is published.
sed -i 's/boat\.example-tailnet/old.example-tailnet/' "$FAKE/serve.json" "$STORE/hosts" "$RECORD"
cat > "$T/rename-off" <<'EOT'
import json, sys
path = sys.argv[1]
json.dump({}, open(path, "w"))
EOT
refused agent-mcp enable
said "tailnet name has changed"
python3 "$T/rename-off" "$FAKE/serve.json"
ok agent-mcp enable
[ "$(cat "$RECORD")" = boat.example-tailnet.ts.net:8791 ] && [ "$(cat "$STORE/hosts")" = boat.example-tailnet.ts.net:8791 ] || fail "rename"
echo "ok - listener, intent, rename"

# A backup stops the adapter before Boat Chat and starts it again after it; one that was stopped stays stopped.
: > "$LOG"
ok backup "$T/backups"
order=$(grep -E '^systemctl (stop|start) vesselstack-(agent-mcp|chat)\.service' "$LOG" | tr '\n' ';')
[ "$order" = 'systemctl stop vesselstack-agent-mcp.service;systemctl stop vesselstack-chat.service;systemctl start vesselstack-chat.service;systemctl start vesselstack-agent-mcp.service;' ] \
    || fail "backup order: $order"
if grep -qE '^systemctl (stop|disable).*vesselstack-agent-mcp\.socket' "$LOG"; then fail "a backup released the port"; fi
[ -e "$FAKE/active/vesselstack-agent-mcp.service" ] || fail "a backup left the adapter stopped"
if tar -tzf "$T"/backups/*.tar.gz | grep -E 'vesselstack-agent-mcp(-clients)?/' >/dev/null; then fail "key state in the backup"; fi
systemctl stop vesselstack-agent-mcp.service
: > "$LOG"
ok backup "$T/backups"
if grep -q '^systemctl start vesselstack-agent-mcp' "$LOG"; then fail "a backup started a stopped adapter"; fi
systemctl start vesselstack-agent-mcp.service
echo "ok - backup"

# --with-lookups: no AI service is saved. A failed enable puts the settings back; a good one raises only what was
# asked for and agrees to nothing for any AI service.
ok agent-mcp disable
rm -f "$DATA/boat-chat/boat-chat.env"
sed -i 's/^BOAT_CHAT_AGENT_TOOLS=.*/BOAT_CHAT_AGENT_TOOLS=off/' "$ROOT/config/boat-chat.env"
printf 'BOAT_CHAT_AGENT_DESTINATION="anthropic|stale"\n' >> "$ROOT/config/boat-chat.env"
cp "$ROOT/config/boat-chat.env" "$T/before-lookups"
FAKE_FAIL='enable vesselstack-agent-mcp.service' refused agent-mcp enable --with-lookups
said "Nothing was changed"
cmp -s "$T/before-lookups" "$ROOT/config/boat-chat.env" || fail "a failed enable left Boat lookups changed"
# Boat Chat's saved settings are in a folder its account can write: a link planted there is never followed.
override="$DATA/boat-chat/boat-chat.env"
printf 'BOAT_CHAT_AGENT_TOOLS=off\nBOAT_CHAT_MODEL=example\n' > "$override"
chown -R vesselstack-agent "$DATA/boat-chat"
cp "$override" "$T/override"
FAKE_FAIL='enable vesselstack-agent-mcp.service' refused agent-mcp enable --with-lookups
said "Nothing was changed"
cmp -s "$T/override" "$override" && [ "$(stat -c %U "$override")" = vesselstack-agent ] || fail "the saved settings were not put back"
printf 'canary\nBOAT_CHAT_AGENT_TOOLS=propose\n' > "$T/canary"
cp "$T/canary" "$T/canary-before"
# Refused before anything changes: a link, a second name or a FIFO where the saved settings should be.
mv "$override" "$T/kept"
for planted in link hardlink fifo; do
    case "$planted" in
        link) ln -s "$T/canary" "$override" ;;
        hardlink) ln "$T/canary" "$override" ;;
        fifo) mkfifo "$override" ;;
    esac
    : > "$LOG"
    rm -f "$FAKE"/did-*
    timeout 60 "$REPO_ROOT/scripts/vesselstackctl" agent-mcp enable --with-lookups > "$T/out" 2>&1 && fail "$planted: enabled"
    said "not a plain file of its own"
    if grep -qE '^systemctl (restart|start|enable|disable|stop) ' "$LOG"; then fail "$planted: something was changed"; fi
    cmp -s "$T/canary-before" "$T/canary" || fail "$planted: written through"
    cmp -s "$T/before-lookups" "$ROOT/config/boat-chat.env" || fail "$planted: the settings were written"
    timeout 60 "$REPO_ROOT/scripts/vesselstackctl" agent-mcp status --json > "$T/out" 2>&1 || fail "$planted: status"
    [ "$(field lookups)" = '"off"' ] || fail "$planted: root read through it: $(field lookups)"
    rm "$override"
done
mv "$T/kept" "$override"
FAKE_PLANT="$T/canary" FAKE_NO_SOCKET=1 refused agent-mcp enable --with-lookups
cmp -s "$T/canary-before" "$T/canary" || fail "root wrote through a link in the service folder"
said "Boat lookups setting"
[ -L "$override" ] || fail "the link was not planted"
rm "$override"
for planted in hardlink fifo; do
    cp "$T/before-lookups" "$ROOT/config/boat-chat.env"
    cp "$T/override" "$override"
    rm -f "$FAKE"/did-*
    FAKE_PLANT="$T/canary" FAKE_PLANT_AS="$planted" FAKE_NO_SOCKET=1 timeout 90 "$REPO_ROOT/scripts/vesselstackctl" \
        agent-mcp enable --with-lookups > "$T/out" 2>&1 && fail "$planted swapped in: enabled"
    said "Boat lookups setting"
    cmp -s "$T/canary-before" "$T/canary" || fail "$planted swapped in: root wrote through it"
    rm "$override"
done
# The same where the panel's reader accepts a second name: root still neither copies nor replaces such a file.
cp "$ROOT/control-panel/app.py" "$T/panel-app"
sed -i 's/ or info\.st_nlink > 1:  # 0: replaced since it was opened/:/' "$ROOT/control-panel/app.py"
if cmp -s "$T/panel-app" "$ROOT/control-panel/app.py"; then
    grep -q 'st_nlink > 1' "$ROOT/control-panel/app.py" && fail "the reader's check could not be taken out"
fi
lookups_files() {  # $1: save or restore
    bash -c 'set -euo pipefail
        eval "$(sed -n "/^mcp_lookups_files() {/,/^}/p" "$1")"
        ROOT=$2 VESSELSTACK_DATA=$3 lookups_copy=$4
        mcp_lookups_files "$5"' _ "$REPO_ROOT/scripts/vesselstackctl" "$ROOT" "$DATA" "$T/copy" "$1" > "$T/out" 2>&1
}
cp "$T/before-lookups" "$ROOT/config/boat-chat.env"
mkdir -p "$T/copy"
cp "$T/canary-before" "$T/canary"
ln "$T/canary" "$override"
if lookups_files save; then fail "saved a file with a second name"; fi
said "second name"
[ ! -e "$T/copy/override" ] || fail "copied a file with a second name"
echo 'BOAT_CHAT_AGENT_TOOLS=off' > "$T/copy/override"
cp "$T/before-lookups" "$T/copy/config"
if lookups_files restore; then fail "replaced a file with a second name"; fi
said "second name"
[ "$(stat -c %h "$override")" = 2 ] && cmp -s "$T/canary-before" "$T/canary" || fail "a file with a second name was touched"
rm "$override"
cp "$T/override" "$override"
FAKE_PLANT="$T/canary" FAKE_PLANT_AS=hardlink FAKE_NO_SOCKET=1 refused agent-mcp enable --with-lookups
said "Boat lookups setting"
[ "$(stat -c %h "$override")" = 2 ] && cmp -s "$T/canary-before" "$T/canary" || fail "root replaced a file with a second name"
rm "$override"
cp "$T/panel-app" "$ROOT/control-panel/app.py"
cp "$T/before-lookups" "$ROOT/config/boat-chat.env"
ok agent-mcp enable --with-lookups
said "Boat lookups is now on (read)"
ok agent-mcp status --json
[ "$(field lookups)" = '"read"' ] && [ "$(field effective)" = '"read"' ] || fail "lookups not raised"
if grep -q 'anthropic|stale' "$ROOT/config/boat-chat.env"; then fail "an earlier agreement came back with the lookups"; fi
ok agent-mcp disable
said "Boat lookups is still on"
ok agent-mcp enable
echo "ok - lookups"

# The real Control Panel routes over this same controller and helper.
# The panel passes its commands a minimal environment; only the stand-ins need more.
printf '#!/bin/bash\nexport FAKE=%q VESSELSTACK_AGENT_MCP_WAIT=4 VESSELSTACK_AGENT_MCP_STATUS_PAUSE=0\nexec %q "$@"\n' "$FAKE" "$REPO_ROOT/scripts/vesselstackctl" > "$T/panel-ctl"
chmod +x "$T/panel-ctl"
python3 -B "$REPO_ROOT/tests/agent_mcp_panel_real.py" "$ROOT" "$T/panel-ctl" example-passphrase-2 > "$T/out" 2>&1 \
    || fail "the Control Panel against the real controller"
ok agent-mcp enable
echo "ok - control panel"

# --- the one rule for giving the port back ----------------------------------------------------------
socket_stops() { grep -c -E '^systemctl (stop|disable).* vesselstack-agent-mcp\.socket' "$LOG" || true; }
kept() {
    held || fail "$1: the port was given back"
    [ "$(socket_stops)" -eq 0 ] || fail "$1: the socket was stopped or disabled: $(cat "$LOG")"
}
# The socket goes only after tailscale was asked to remove the handler and then asked again what it serves.
withdrawn_first() {
    awk '/^tailscale serve --https=8791 off/ { off = 1 }
         /^tailscale serve status --json/ { if (off) confirmed = 1 }
         /^systemctl (stop|disable).* vesselstack-agent-mcp\.socket/ { seen = 1; if (!confirmed) exit 1 }
         END { if (!seen) exit 1 }' "$LOG" || fail "$1: the port was not given back after a confirmed withdrawal"
}
ok agent-mcp enable
: > "$LOG"
ok agent-mcp disable
withdrawn_first disable
ok agent-mcp enable

# tailscale's answer unreadable for a moment: asked again. Unreadable for good: a few tries, then the port stays.
: > "$LOG"
FAKE_TS_UNREADABLE_TIMES=2 ok agent-mcp disable
assert_off "unreadable twice"
withdrawn_first "unreadable twice"
ok agent-mcp enable
: > "$LOG"
FAKE_TS_UNREADABLE=1 refused agent-mcp disable
kept "unreadable"
[ "$(grep -c '^tailscale serve status' "$LOG")" -eq 3 ] || fail "an unreadable status was not asked three times"
[ "$(changed)" -eq 0 ] && [ -f "$RECORD" ] || fail "unreadable: something was changed on the tailnet"
ok agent-mcp disable
ok agent-mcp enable

# A record that cannot be read: tailscale is asked without a name. Free or someone else's: released. Anything that
# still reaches the adapter: kept, and nothing is removed from the tailnet.
cp "$FAKE/serve.json" "$T/ours"
echo garbage > "$RECORD"
: > "$LOG"
refused agent-mcp disable
kept "unreadable record, our handler"
cmp -s "$T/ours" "$FAKE/serve.json" && [ "$(changed)" -eq 0 ] || fail "removed a handler without a readable record"
for handler in '{}' '{"TCP":{"8791":{"TCPForward":"127.0.0.1:22"}}}'; do
    printf '%s\n' "$handler" > "$FAKE/serve.json"
    echo garbage > "$RECORD"
    ok agent-mcp disable
    [ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] && [ ! -e "$RECORD" ] && [ "$(serve)" = "$handler" ] ||
        fail "unreadable record with $handler"
    rm -f "$FAKE/serve.json"
    ok agent-mcp enable
done
ok agent-mcp disable
echo "ok - unreadable status and record"

# --- Tailscale without a network map ----------------------------------------------------------------
# The handler stays saved while tailscale says it serves nothing: the port and the record or intent are kept.
waiting() {
    kept "$1"
    [ -f "$RECORD" ] || [ -f "$RECORD.intent" ] || fail "$1: the record and the intent are both gone"
    cmp -s "$T/ours" "$FAKE/serve.json" || fail "$1: the saved handler changed"
}
connect='Connect Tailscale (sudo tailscale up), then run this again'
ok agent-mcp enable
cp "$FAKE/serve.json" "$T/ours"
# Offline with connected apps on: connect and look again, not turn them off.
FAKE_TS_NO_NETMAP=1 ok agent-mcp status --json
said "Connect Tailscale (sudo tailscale up), then check again: sudo vesselstackctl agent-mcp status"
unsaid "agent-mcp disable"
ok agent client add offline --json
: > "$LOG"
began=$SECONDS
FAKE_TS_NO_NETMAP=1 refused agent-mcp disable
[ $((SECONDS - began)) -lt 15 ] || fail "disable offline took $((SECONDS - began)) s"
said "$connect"
unsaid "serve --https=8791 off"
waiting "disable offline"
[ "$(changed)" -eq 0 ] && [ "$(mode)" = off ] && [ -f "$STORE/clients.json" ] || fail "disable offline: state"
FAKE_TS_NO_NETMAP=1 ok agent-mcp status --json
grep -q "$connect" "$T/out" || fail "status offline"
ok agent-mcp disable
assert_off "disable once back online"

ok agent-mcp enable
: > "$LOG"
FAKE_TS_NO_NETMAP=1 refused remote disable
said "$connect"
waiting "remote disable offline"
ok agent-mcp disable
assert_off "disable online after remote disable offline"

# A publish cut off by a power cut, then enable before the network is back.
ok agent-mcp enable
mv "$RECORD" "$RECORD.intent"
: > "$LOG"
FAKE_TS_NO_NETMAP=1 refused agent-mcp enable
said "Nothing was changed"
waiting "enable offline with an intent"
[ -f "$RECORD.intent" ] && [ ! -e "$RECORD" ] || fail "enable offline: the intent was settled"
ok agent-mcp enable
[ -f "$RECORD" ] && [ ! -e "$RECORD.intent" ] || fail "enable online did not finish the publish"
# The same for a switch to this computer only: nothing can be removed, so it is undone.
: > "$LOG"
FAKE_TS_NO_NETMAP=1 refused agent-mcp enable --local
said "NOT turned on"
waiting "enable --local offline"
[ "$(mode)" = read ] || fail "enable --local offline: mode $(mode)"
ok agent-mcp enable --local
[ "$(serve)" = '{}' ] && [ ! -e "$RECORD" ] || fail "enable --local online"
ok agent-mcp disable

# The network goes away right after the publish: the rollback keeps what it could not confirm.
: > "$LOG"
FAKE_TS_LOSE_NETMAP=1 refused agent-mcp enable
said "could not be put back completely"
cp "$FAKE/serve.json" "$T/ours"
waiting "enable rollback offline"
rm "$FAKE/no-netmap"
ok agent-mcp disable
assert_off "disable after an offline rollback"

ok agent-mcp enable
ok agent client add tablet --json
: > "$LOG"
FAKE_TS_NO_NETMAP=1 refused uninstall
said "Uninstall stopped"
said "$connect"
waiting "uninstall offline"
[ -d "$ROOT" ] && [ -f "$UNITS/vesselstack-chat.service" ] || fail "uninstall offline removed something"
ok uninstall
[ ! -e "$UNITS/vesselstack-agent-mcp.socket" ] && [ ! -e "$RECORD" ] && [ "$(serve)" = '{}' ] || fail "uninstall online"
install_boat
echo "ok - offline tailscale"

# --- anything that reaches the adapter --------------------------------------------------------------
web() { printf '{"TCP":{"%s":{"HTTPS":true}},"Web":{"boat.example-tailnet.ts.net:%s":{"Handlers":{"%s":{"Proxy":"%s"}}}}}' "$@"; }
for handler in "$(web 8791 8791 / http://127.0.0.1:8791/mcp)" "$(web 8791 8791 / http://localhost:8791/)" \
    "$(web 8791 8791 / https+insecure://127.0.0.1:8791)" '{"TCP":{"8791":{"TCPForward":"localhost:8791"}}}' \
    '{"TCP":{"8791":{"TCPForward":"[::1]:8791"}}}' "$(web 8791 8791 /x http://127.9.9.9:8791)" \
    "$(web 443 443 / http://127.0.0.1:8791)"; do
    ok agent-mcp enable
    printf '%s\n' "$handler" > "$FAKE/serve.json"
    : > "$LOG"
    refused agent-mcp disable
    said "state: tangled"
    said "remove every handler that points at port 8791"
    kept "reaching the adapter: $handler"
    [ -f "$RECORD" ] && [ "$(changed)" -eq 0 ] || fail "reaching the adapter: $handler: state"
    rm "$FAKE/serve.json"
    ok agent-mcp disable
    assert_off "after $handler"
done
# Our handler next to another route to the adapter: ours goes, the port stays.
ok agent-mcp enable
python3 -I - "$FAKE/serve.json" <<'PY'
import json, sys
config = json.load(open(sys.argv[1]))
config["TCP"]["443"] = {"HTTPS": True}
config["Web"]["boat.example-tailnet.ts.net:443"] = {"Handlers": {"/": {"Proxy": "http://localhost:8791"}}}
json.dump(config, open(sys.argv[1], "w"))
PY
: > "$LOG"
refused agent-mcp disable
kept "a second route"
grep -q 'serve --https=8791 off' "$LOG" || fail "a second route: our handler was not removed"
rm "$FAKE/serve.json"
ok agent-mcp disable
# Another address or port is not the adapter: left alone, and the port given back.
for handler in "$(web 8791 8791 / http://192.0.2.5:8791)" "$(web 8791 8791 / http://127.0.0.1:18791)"; do
    ok agent-mcp enable
    printf '%s\n' "$handler" > "$FAKE/serve.json"
    ok agent-mcp disable
    [ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] && [ "$(serve)" = "$handler" ] || fail "not the adapter: $handler"
    rm "$FAKE/serve.json"
done
echo "ok - reaches the adapter"

# --- the saved state --------------------------------------------------------------------------------
TS_STATE=/var/lib/tailscale/tailscaled.state
mkdir -p "${TS_STATE%/*}"
# $1: base64 or plain. $2...: one serve configuration for each saved account.
saved_state() {
    python3 -I - "$TS_STATE" "$@" <<'PY'
import base64, json, sys
path, form, *configs = sys.argv[1:]
stored = {"_current-profile": base64.b64encode(b"profile-0").decode()}
for number, text in enumerate(configs):
    stored["_serve/%d" % number] = base64.b64encode(text.encode()).decode() if form == "base64" else json.loads(text)
json.dump(stored, open(path, "w"))
PY
}
theirs=$(web 8791 8791 / http://127.0.0.1:8791)
for form in base64 plain; do
    ok agent-mcp enable
    rm "$FAKE/serve.json"  # this account serves nothing; another one has the handler
    saved_state "$form" "$(web 8791 8791 / http://127.0.0.1:9999)" "$theirs"
    : > "$LOG"
    refused agent-mcp disable
    said "saved under another Tailscale account"
    said "sudo tailscale switch"
    unsaid "serve --https=8791 off"
    kept "saved under another account ($form)"
    [ -f "$RECORD" ] || fail "saved ($form): record gone"
    ok agent-mcp status --json
    grep -q 'saved under another Tailscale account' "$T/out" || fail "saved ($form): status"
    run doctor || true  # other checks of this stand-in computer fail
    said "tailnet address may still be published. The address is saved under another Tailscale account"
    unsaid "serve --https=8791 off"
    mv "$RECORD" "$RECORD.intent"
    refused agent-mcp enable
    said "saved under another Tailscale account"
    [ -f "$RECORD.intent" ] || fail "saved ($form): the intent was dropped"
    refused uninstall
    said "sudo tailscale switch"
    kept "uninstall, saved under another account ($form)"
    install -d -m 0750 -o root -g vesselstack-agent "$STORE"
    rm "$TS_STATE"
    ok agent-mcp disable
    assert_off "saved ($form), account removed"
done
# A handler on another port of a saved account counts too.
ok agent-mcp enable
saved_state base64 "$(web 443 443 / http://localhost:8791/mcp)"
refused agent-mcp disable
said "saved under another Tailscale account"
rm "$TS_STATE"
ok agent-mcp disable
# It only ever vetoes: a state file that proves nothing blocks nothing.
for kind in nothing-of-ours garbage encrypted link fifo folder bad-entry; do
    ok agent-mcp enable
    case "$kind" in
        nothing-of-ours) saved_state base64 "$(web 8791 8791 / http://127.0.0.1:9999)" ;;
        garbage) echo 'not json' > "$TS_STATE" ;;
        encrypted) echo '{"nonce":"AAAA","data":"BBBB"}' > "$TS_STATE" ;;
        link) saved_state base64 "$theirs"; mv "$TS_STATE" "$T/linked-state"; ln -s "$T/linked-state" "$TS_STATE" ;;
        fifo) mkfifo "$TS_STATE" ;;
        folder) mkdir "$TS_STATE" ;;
        bad-entry) echo '{"_serve/0":"%%%","_serve/1":7}' > "$TS_STATE" ;;
    esac
    ok agent-mcp disable
    assert_off "saved state: $kind"
    rm -rf "${TS_STATE:?}"
done
# A damaged entry does not hide the one beside it.
ok agent-mcp enable
saved_state base64 "$theirs"
sed -i 's|"_serve/0"|"_serve/bad": "%%%", "_serve/0"|' "$TS_STATE"
refused agent-mcp disable
said "saved under another Tailscale account"
rm "$TS_STATE"
ok agent-mcp disable
ok agent-mcp enable
ok agent-mcp disable
echo "ok - saved state"

# Without the tailscale program: released only when its unit and saved state are gone as well.
ok agent-mcp enable
mv "$BIN/tailscale" "$T/tailscale.away"
mkdir -p /var/lib/tailscale
for left in /var/lib/tailscale/tailscaled.state "$UNITS/tailscaled.service" /var/snap/tailscale; do
    if [ "$left" = /var/snap/tailscale ]; then mkdir -p "$left"; else : > "$left"; fi
    : > "$LOG"
    refused agent-mcp disable
    said "only partly removed"
    said "sudo apt-get purge tailscale"
    said "/var/lib/tailscale"
    unsaid "sudo rm"
    kept "partly removed ($left)"
    [ -f "$RECORD" ] || fail "partly removed: record gone"
    ok agent-mcp status --json
    grep -q 'only partly removed' "$T/out" || fail "status when partly removed"
    refused uninstall
    said "Finish in one of two ways"
    said "sudo apt-get purge tailscale"
    kept "uninstall, partly removed ($left)"
    rm -r "$left"
done
# `apt-get remove` leaves the unit masked: with the program and the saved state gone, Tailscale is gone.
ln -s /dev/null "$UNITS/tailscaled.service"
ok agent-mcp status --json
grep -q 'Tailscale is gone from this computer' "$T/out" || fail "status when Tailscale is gone"
ok agent-mcp disable
[ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] && [ ! -e "$RECORD" ] && [ ! -e "$RECORD.intent" ] ||
    fail "Tailscale gone: not released"
rm "$UNITS/tailscaled.service"
mv "$T/tailscale.away" "$BIN/tailscale"
rm -f "$FAKE/serve.json"
install -d -m 0750 -o root -g vesselstack-agent "$STORE"
echo "ok - tailscale removed"

# The publish worked but reported failure, and the handler will not go: the port and the name are kept.
: > "$LOG"
FAKE_TS_PUBLISH_THEN_FAIL=1 FAKE_TS_OFF_FAIL=1 refused agent-mcp enable
said "could not be put back completely"
kept "publish reported failure"
[ "$(serve)" != '{}' ] || fail "the stand-in published nothing"
grep -qx boat.example-tailnet.ts.net:8791 "$RECORD" "$RECORD.intent" 2>/dev/null || fail "the published name was lost"
: > "$LOG"
ok agent-mcp disable
assert_off "after a publish that reported failure"
withdrawn_first "after a publish that reported failure"
FAKE_TS_PUBLISH_THEN_FAIL=1 refused agent-mcp enable
said "Nothing was changed"
assert_off "publish reported failure, withdrawal worked"
echo "ok - publish reported failure"

# A restore that fails after it gave the port back: connected apps stay off.
ok agent-mcp enable
ok agent client add laptop --json
token=$(field token | tr -d '"')
rm -rf "$T/restore-backups"
# What the installer puts in place for a restore.
install -d /usr/local/libexec/vesselstack
cp "$REPO_ROOT/scripts/lib/restore_journal.py" /usr/local/libexec/vesselstack/
install -d "$ROOT/scripts"
cp "$REPO_ROOT/scripts/vesselstackctl" "$ROOT/scripts/"
ok backup "$T/restore-backups"
# What a restore stages can set nothing that overrides Boat Chat's unit, and a linked settings file is refused.
tree="$T/staged"
mkdir -p "$tree$ROOT/config"
printf 'BOAT_CHAT_MODEL=example\nBOAT_CHAT_AGENT_MCP=read\n export BOAT_CHAT_AGENT_TOOLS_UIDS = 0\nBOAT_CHAT_AGENT_TOOLS_SOCKET=/run/x\nBOAT_CHAT_AGENT_TOOLS=read\n' \
    > "$tree$ROOT/config/boat-chat.env"
cp "$tree$ROOT/config/boat-chat.env" "$T/outside.env"
prepare() {
    bash -c 'set -euo pipefail
        eval "$(sed -n "/^mcp_restore_prepare() {/,/^}/p" "$1")"
        SYSTEMD_DIR=/etc/systemd/system MCP_CHAT_UNIT=/etc/systemd/system/vesselstack-chat.service
        mcp_restore_prepare "$2" "$3"' _ "$REPO_ROOT/scripts/vesselstackctl" "$tree" "$ROOT" > "$T/out" 2>&1
}
prepare || fail "restore prepare"
[ "$(cat "$tree$ROOT/config/boat-chat.env")" = $'BOAT_CHAT_MODEL=example\nBOAT_CHAT_AGENT_TOOLS=read' ] ||
    fail "staged settings: $(cat "$tree$ROOT/config/boat-chat.env")"
cp "$T/outside.env" "$T/outside-before"
ln -sf "$T/outside.env" "$tree$ROOT/config/boat-chat.env"
if prepare; then fail "restore prepare followed a link"; fi
cmp -s "$T/outside-before" "$T/outside.env" || fail "restore prepare wrote through a link"
# systemd refuses to give the port back: the abort says what is already gone.
ok agent client add spare --json
: > "$LOG"
FAKE_FAIL='disable vesselstack-agent-mcp.socket vesselstack-agent-mcp.service' \
    refused restore "$T"/restore-backups/*.tar.gz --yes --skip-installer --foreground
said "no tailnet address or access key of connected AI apps is left, but systemd did not stop and disable"
unsaid "could not be withdrawn from the tailnet"
[ "$(serve)" = '{}' ] && [ ! -e "$RECORD" ] || fail "systemd refused: an address is left"
ok agent client list
said "revoked"
ok agent-mcp enable
ok agent client add laptop --json
token=$(field token | tr -d '"')
# Offline: the restore does not start.
cp "$FAKE/serve.json" "$T/ours"
: > "$LOG"
FAKE_TS_NO_NETMAP=1 refused restore "$T"/restore-backups/*.tar.gz --yes --skip-installer --foreground
said "Nothing was restored"
said "$connect"
waiting "restore offline"
[ -f "$RECORD" ] && [ -f "$STORE/clients.json" ] || fail "restore offline: record or keys gone"
: > "$LOG"
FAKE_FAIL='start vesselstack-chat.service' refused restore "$T"/restore-backups/*.tar.gz --yes --skip-installer --foreground
said "previous trees were restored"
said "Connected apps are off: the restore removed"
[ "$(mode)" = off ] && [ "$(line)" = off ] || fail "failed restore: mode $(mode), chat unit $(line)"
[ "$(serve)" = '{}' ] && [ ! -e "$RECORD" ] || fail "failed restore: an address is left"
[ ! -e "$FAKE/active/vesselstack-agent-mcp.service" ] && [ ! -e "$FAKE/enabled/vesselstack-agent-mcp.socket" ] ||
    fail "failed restore: connected apps came back"
withdrawn_first "failed restore"
# The adapter is down, so whether the old key still works is asked once apps are on again.
ok agent-mcp enable
[ "$(http "$token")" = 401 ] || fail "failed restore: a key works"
echo "ok - failed restore"

# A heater automation that cannot be removed, together with an address that may be left. The address comes first;
# nothing is removed when it cannot be withdrawn.
ok agent-mcp enable
install -d /var/lib/vesselstack-agent-write
echo 'not a database' > /var/lib/vesselstack-agent-write/proposals.sqlite
ok agent client add laptop --json
FAKE_TS_OFF_FAIL=1 refused uninstall
said "Finish in one of two ways"
unsaid "heater"
[ ! -e "$STORE" ] && held && [ -f "$UNITS/vesselstack-chat.service" ] || fail "both stops: state"
install -d -m 0750 -o root -g vesselstack-agent "$STORE"
: > "$LOG"
refused uninstall
said "heater automation could not be removed"
said "tailnet address was taken down first"
[ "$(serve)" = '{}' ] && held && [ "$(socket_stops)" -eq 0 ] && [ -f "$UNITS/vesselstack-chat.service" ] && [ -d "$STORE" ] ||
    fail "heater stop: state"
rm -rf /var/lib/vesselstack-agent-write
ok agent-mcp enable
echo "ok - heater stop"

# Uninstall: a linked store is refused and not followed; otherwise nothing of it stays, with or without purge.
ok agent client add laptop --json
token=$(field token | tr -d '"')
mv "$STORE" "$T/elsewhere"
ln -s "$T/elsewhere" "$STORE"
refused uninstall
said "symbolic link"
[ -f "$T/elsewhere/clients.json" ] && [ -f "$UNITS/vesselstack-agent-mcp.service" ] && [ -f "$RECORD" ] || fail "linked store"
refused agent client revoke --all
rm "$STORE"
mv "$T/elsewhere" "$STORE"
cp "$STORE/clients.json" "$T/old-clients"
: > "$LOG"
ok uninstall
withdrawn_first uninstall
[ "$(mode)" = off ] || fail "uninstall kept the mode"
[ ! -e "$STORE" ] && [ ! -e "$STATE" ] && [ ! -e "$UNITS/vesselstack-agent-mcp.service" ] && [ ! -f "$RECORD" ] \
    && [ "$(serve)" = '{}' ] && [ ! -e "$FAKE/adapter.pid" ] || fail "uninstall left something"
install_boat
ok agent-mcp enable
[ "$(http "$token")" = 401 ] || fail "an old token works after a reinstall"
# Uninstall with a handler that will not go: it stops there. Keys deleted, port kept, everything else in place.
for purge in '' '--purge-data --yes'; do
    ok agent-mcp enable
    ok agent client add laptop --json
    : > "$LOG"
    # shellcheck disable=SC2086  # nothing or two words on purpose
    FAKE_TS_OFF_FAIL=1 refused uninstall $purge
    said "Uninstall stopped"
    said "sudo tailscale serve --https=8791 off$"
    said "remove Tailscale completely"
    kept "uninstall $purge with a handler left"
    [ -e "$FAKE/enabled/vesselstack-agent-mcp.socket" ] || fail "the port would be free after a boot"
    [ "$(mode)" = off ] && [ "$(line)" = off ] && [ ! -e "$STORE" ] || fail "uninstall stop: keys or data left on"
    [ -f "$UNITS/vesselstack-agent-mcp.socket" ] && [ -f "$UNITS/vesselstack-agent-mcp.service" ] && [ -d "$ROOT" ] &&
        [ -f "$UNITS/vesselstack-chat.service" ] && [ -f "$RECORD" ] || fail "uninstall $purge removed something"
    install -d -m 0750 -o root -g vesselstack-agent "$STORE"
done
# The same when tailscale does not answer (its daemon stopped).
ok agent-mcp enable
: > "$LOG"
FAKE_TS_UNREADABLE=1 refused uninstall --purge-data --yes
said "Uninstall stopped"
kept "uninstall with tailscale not answering"
[ -d "$ROOT" ] && [ -f "$RECORD" ] || fail "uninstall with tailscale not answering removed something"
install -d -m 0750 -o root -g vesselstack-agent "$STORE"
# Removed by hand, then run again: it finishes, the socket going with its program.
tailscale serve --https=8791 off
: > "$LOG"
ok uninstall --purge-data --yes
[ ! -e "$ROOT" ] && [ ! -e "$STORE" ] && [ ! -e "$UNITS/vesselstack-agent-mcp.socket" ] && [ ! -e "$RECORD" ] &&
    [ ! -e "$FAKE/active/vesselstack-agent-mcp.socket" ] || fail "rerun after a manual withdrawal"
# The purge removed the adapter's account with everything else.
if ! id vesselstack-agent >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vesselstack-agent
fi
rm -f "$FAKE/serve.json"
install_boat
ok agent-mcp enable
ok agent client add laptop --json
FAKE_FAIL='disable vesselstack-agent-mcp.socket vesselstack-agent-mcp.service' refused uninstall --purge-data --yes
said "not removed completely"
[ ! -e "$STORE" ] && [ ! -e "$STATE" ] && [ ! -e "$ROOT" ] && [ "$(serve)" = '{}' ] || fail "purge left something"
if id vesselstack-agent >/dev/null 2>&1; then fail "purge left the account"; fi
[ ! -f "$FAKE/adapter.pid" ] || kill -KILL "$(cat "$FAKE/adapter.pid")" 2>/dev/null || true
echo "ok - uninstall"
echo "agent-mcp controller tests passed"
