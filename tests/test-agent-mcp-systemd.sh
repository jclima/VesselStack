#!/usr/bin/env bash
# Real-systemd acceptance for the connected-apps units: systemd holds 127.0.0.1:8791 and hands it to the adapter,
# which runs with its full hardening. It renders the shipped templates the way install.sh does and runs the shipped
# adapter; it never touches a VesselStack installation (it refuses when one is there). All data is made up.
#
# Opt-in: it installs units and an account on the host's systemd. CI runs it on a fresh Ubuntu VM.
set -euo pipefail

if [[ "${VESSELSTACK_SYSTEMD_AGENT_MCP_TEST:-false}" != "true" ]]; then
    echo "SKIP: set VESSELSTACK_SYSTEMD_AGENT_MCP_TEST=true to run the real-systemd connected-apps test"
    exit 0
fi

TEST_FAILED=0
fail() { TEST_FAILED=1; echo "FAIL: $*" >&2; exit 1; }
pass() { echo "PASS: $*"; }
[[ "$(uname -s)" == "Linux" ]] || fail "this test requires Linux"
[[ "$(id -u)" == 0 ]] || fail "this test requires root"
[[ "$(ps -p 1 -o comm= | tr -d ' ')" == "systemd" ]] || fail "PID 1 is not systemd"
for tool in systemctl systemd-analyze curl python3 useradd userdel; do
    command -v "$tool" >/dev/null || fail "$tool is required"
done

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SOCKET=vesselstack-agent-mcp.socket
SERVICE=vesselstack-agent-mcp.service
CHAT=vesselstack-chat-mcptest.service
UNITS=/etc/systemd/system
STORE=/var/lib/vesselstack-agent-mcp-clients
STATE=/var/lib/vesselstack-agent-mcp
RUNTIME=/run/vesselstack-agent-tools
URL=http://127.0.0.1:8791/mcp
CHAT_USER=vs-mcptest-chat   # stands for the Boat Chat account; systemd warns about "nobody"

# Refuse before changing anything.
for unit in "$SOCKET" "$SERVICE" "$CHAT" vesselstack-chat.service; do
    [[ "$(systemctl show -p LoadState --value "$unit" 2>/dev/null)" == "not-found" ]] || fail "$unit already exists; not touching it"
done
for path in "$STORE" "$STATE" "$RUNTIME"; do
    [[ ! -e "$path" ]] || fail "$path already exists; not touching it"
done
for account in vesselstack-agent "$CHAT_USER"; do
    if getent passwd "$account" >/dev/null || getent group "$account" >/dev/null; then
        fail "the $account account or group already exists; not touching it"
    fi
done
# 0 when something holds the port.
taken() {
    ! python3 -c 'import socket
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", 8791))' 2>/dev/null
}
if taken; then fail "port 8791 is already in use; not touching it"; fi

# Not under /home: the units hide it.
WORK=$(mktemp -d /opt/vesselstack-mcp-systemd-test.XXXXXX)
ROOT=$WORK/app DATA=$WORK/data
chmod 0755 "$WORK"
MADE_USER=0 MADE_CHAT_USER=0 OTHER_PID=''
remove_drop_ins() {
    rm -f -- /etc/systemd/system/vesselstack-agent-mcp.service.d/test.conf /etc/systemd/system/vesselstack-chat-mcptest.service.d/test.conf
}
cleanup() {
    set +e
    if [[ "$TEST_FAILED" == 1 ]]; then
        systemctl status "$SOCKET" "$SERVICE" --no-pager >&2
        journalctl -u "$SOCKET" -u "$SERVICE" -u "$CHAT" -n 60 --no-pager >&2
    fi
    [[ -z "$OTHER_PID" ]] || kill "$OTHER_PID" 2>/dev/null
    timeout 40 systemctl stop "$SOCKET" "$SERVICE" "$CHAT" >/dev/null 2>&1
    systemctl disable "$SOCKET" >/dev/null 2>&1
    systemctl reset-failed "$SOCKET" "$SERVICE" "$CHAT" >/dev/null 2>&1
    remove_drop_ins
    rmdir /etc/systemd/system/vesselstack-agent-mcp.service.d /etc/systemd/system/vesselstack-chat-mcptest.service.d 2>/dev/null
    rm -f -- /etc/systemd/system/vesselstack-agent-mcp.socket /etc/systemd/system/vesselstack-agent-mcp.service \
        /etc/systemd/system/vesselstack-chat-mcptest.service
    # The three folders did not exist when the test started.
    rm -rf -- /var/lib/vesselstack-agent-mcp-clients /var/lib/vesselstack-agent-mcp /run/vesselstack-agent-tools
    [[ "$WORK" != /opt/vesselstack-mcp-systemd-test.* ]] || rm -rf -- "${WORK:?}"
    systemctl daemon-reload
    [[ "$MADE_USER" == 0 ]] || userdel vesselstack-agent >/dev/null 2>&1
    [[ "$MADE_CHAT_USER" == 0 ]] || userdel vs-mcptest-chat >/dev/null 2>&1
}
trap cleanup EXIT

mkdir -p "$ROOT/config" "$DATA/boat-chat"
cp -r "$REPO_ROOT/agent-mcp" "$ROOT/"
echo "made-up secret" > "$ROOT/config/secret"
echo "made-up reading" > "$DATA/secret"
: > "$ROOT/config/boat-chat.env"
chmod -R a+rX "$WORK"

render() {  # template, unit, account for User=
    sed -e "s|@VESSELSTACK_USER@|$3|g" -e "s|@VESSELSTACK_ROOT@|$ROOT|g" -e "s|@VESSELSTACK_DATA@|$DATA|g" \
        -e "s|@CHAT_UID@|65534|g" -e "s|@AGENT_UID@||g" -e "s|@AGENT_MCP_MODE@|off|g" "$REPO_ROOT/systemd/$1" > "$UNITS/$2"
}

# Boat Chat must start where the adapter's group does not exist: the real unit, with a stand-in program.
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$CHAT_USER"
MADE_CHAT_USER=1
render vesselstack-chat.service.in "$CHAT" "$CHAT_USER"
mkdir -p "$UNITS/$CHAT.d"
printf '[Service]\nExecStart=\nExecStart=/bin/sleep 60\n' > "$UNITS/$CHAT.d/test.conf"
systemctl daemon-reload
systemctl start "$CHAT" || fail "Boat Chat's unit did not start without the adapter's group"
sleep 1
systemctl is-active --quiet "$CHAT" || fail "Boat Chat's unit is not running without the adapter's group"
systemctl stop "$CHAT"
pass "the chat unit starts when the group is missing"

useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vesselstack-agent
MADE_USER=1
install -d -m 0750 -o root -g vesselstack-agent "$STORE"
render vesselstack-agent-mcp.service.in "$SERVICE" vesselstack-agent
render vesselstack-agent-mcp.socket.in "$SOCKET" root
systemctl daemon-reload

# A warning about one of these units fails too: an unknown setting is only a warning to systemd-analyze.
report=$(systemd-analyze verify "$UNITS/$SOCKET" "$UNITS/$SERVICE" "$UNITS/$CHAT" 2>&1) || { echo "$report" >&2; fail "systemd-analyze verify"; }
if grep -E "/($SOCKET|$SERVICE|$CHAT)(\.d/[^:]*)?:[0-9]+:" <<< "$report" >&2; then fail "systemd-analyze warned about a unit"; fi
pass "the units verify"

field() { systemctl show -p "$2" --value "$1"; }
code() { curl -s -o /dev/null -m "${1:-30}" -w '%{http_code}' -X POST "$URL" || true; }
still_held() {
    systemctl is-active --quiet "$SOCKET" || fail "$1: the socket is $(field "$SOCKET" ActiveState) ($(field "$SOCKET" Result))"
    taken || fail "$1: port 8791 is free"
}
# Forget restarts and drop-ins, leaving the socket as it is.
fresh() {
    remove_drop_ins
    systemctl daemon-reload
    systemctl stop "$SERVICE" >/dev/null 2>&1 || true
    systemctl reset-failed "$SERVICE" >/dev/null 2>&1 || true
}
drop_in() { mkdir -p "$UNITS/$SERVICE.d"; cat > "$UNITS/$SERVICE.d/test.conf"; systemctl daemon-reload; }

systemctl enable --quiet "$SOCKET"
systemctl start "$SOCKET"
[[ "$(field "$SOCKET" Listen)" == "127.0.0.1:8791 (Stream)" ]] || fail "Listen is $(field "$SOCKET" Listen)"
still_held "socket start"
[[ "$(field "$SERVICE" ActiveState)" == inactive ]] || fail "the adapter ran before any request"
pass "the socket holds the port"

[[ "$(code)" == 401 ]] || fail "no 401 through the handed socket"
systemctl is-active --quiet "$SERVICE" || fail "the adapter did not stay up"
pass "a request starts the adapter, which answers 401"

pid=$(field "$SERVICE" MainPID)
[[ "$(ps -o user:32= -p "$pid" | tr -d ' ')" == vesselstack-agent ]] || fail "the adapter runs as someone else"
kill -KILL "$pid"
still_held "right after kill -9"
[[ "$(code 40)" == 401 ]] || fail "the adapter did not recover"
[[ "$(field "$SERVICE" MainPID)" != "$pid" ]] || fail "not a new process"
still_held "after the restart"
pass "kill -9 leaves the port held and the adapter comes back"

# Far more quick failures than the default start limit (5 in 10 s), with a request waiting.
fresh
drop_in <<'CONF'
[Service]
ExecStart=
ExecStart=/bin/false
RestartSec=200ms
CONF
code 8 >/dev/null
[[ "$(field "$SERVICE" NRestarts)" -gt 5 ]] || fail "only $(field "$SERVICE" NRestarts) restarts; the test proves nothing"
still_held "after quick failures"
pass "no start limit closes the socket"

# Activation after activation: a program that succeeds without accepting. The drop-in is in place before the
# running unit stops, because a request still waiting starts whatever is configured at that moment.
remove_drop_ins
# shellcheck disable=SC2016  # expanded by the stand-in, not here
printf '#!/bin/sh\necho x >> "$STATE_DIRECTORY/activations"\n' > "$ROOT/count.sh"
chmod 0755 "$ROOT/count.sh"
drop_in <<CONF
[Service]
ExecStart=
ExecStart=$ROOT/count.sh
CONF
systemctl stop "$SERVICE" >/dev/null 2>&1 || true
code 4 >/dev/null
activations=$(wc -l < "$STATE/activations")
[[ "$activations" -gt 1 ]] || fail "the stand-in ran $activations times; the test proves nothing"
still_held "after $activations activations"
if [[ "$activations" -gt 20 ]]; then
    pass "no trigger limit closes the socket ($activations activations, past the default of 20)"
else
    pass "the socket stayed up through $activations activations (the default trigger limit of 20 was NOT exceeded)"
fi

# The adapter's code is gone: retried at RestartSec, not in a loop.
mv "$ROOT/agent-mcp/server.py" "$WORK/server.py"   # first: a waiting request starts the adapter at once
fresh
code 25 >/dev/null
restarts=$(field "$SERVICE" NRestarts)
[[ "$restarts" -ge 1 && "$restarts" -le 4 ]] || fail "$restarts restarts in 25 s"
still_held "with the code missing"
mv "$WORK/server.py" "$ROOT/agent-mcp/server.py"
[[ "$(code 40)" == 401 ]] || fail "no recovery once the code was back"
pass "missing code is retried every 10 s with the port held"

# The same hardening, with a probe in place of the adapter.
python3 -c 'import socket, time
s = socket.socket()
s.bind(("127.0.0.1", 18791))
s.listen()
time.sleep(120)' &
OTHER_PID=$!
sleep 1
python3 -c 'import socket; socket.create_connection(("127.0.0.1", 18791), 3)' || fail "the other loopback listener is not there"
cat > "$ROOT/probe.py" <<PY
import os, socket
results = []
def attempt(name, call):
    try:
        call()
        results.append(name + " allowed")
    except OSError:
        results.append(name + " refused")
attempt("tcp", lambda: socket.create_connection(("127.0.0.1", 18791), timeout=3))
attempt("config", lambda: open("$ROOT/config/secret").read())
attempt("data", lambda: open("$DATA/secret").read())
attempt("store-write", lambda: open("$STORE/x", "w"))
attempt("unix", lambda: socket.socket(socket.AF_UNIX))
attempt("handed", lambda: socket.socket(fileno=3).getsockname())
open(os.path.join(os.environ["STATE_DIRECTORY"], "probe"), "w").write("\n".join(results) + "\n")
PY
chmod 0644 "$ROOT/probe.py"
fresh
drop_in <<CONF
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -B $ROOT/probe.py
CONF
systemctl start "$SERVICE"
for _ in $(seq 1 50); do [[ -s "$STATE/probe" ]] && break; sleep 0.2; done
expected=$'tcp refused\nconfig refused\ndata refused\nstore-write refused\nunix allowed\nhanded allowed'
[[ "$(cat "$STATE/probe")" == "$expected" ]] || { cat "$STATE/probe" >&2; fail "the hardening is not what it should be"; }
pass "no outbound TCP, no config or data, no write to the key store"

fresh
systemctl stop "$SOCKET"
if taken; then fail "a stopped socket still holds the port"; fi
pass "stopping the socket gives the port back"
echo "connected-apps systemd tests passed"
