#!/bin/bash
# SocketCAN unit rendering for physical (can*) and virtual (vcan*) interfaces.

set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TEST_ROOT=$(mktemp -d)
trap 'rm -rf -- "$TEST_ROOT"' EXIT
FAKE_BIN="$TEST_ROOT/bin"
APP_ROOT="$TEST_ROOT/app"
SYSTEM_ROOT="$TEST_ROOT/system-root"
FAKE_SYS="$TEST_ROOT/sys-class-net"
UNIT="$SYSTEM_ROOT/etc/systemd/system/vesselstack-socketcan.service"
install -d "$FAKE_BIN" "$APP_ROOT/systemd" "$SYSTEM_ROOT/etc/systemd/system" "$FAKE_SYS"
cp "$REPO_ROOT/systemd/vesselstack-socketcan.service.in" "$APP_ROOT/systemd/"
for command in ip systemctl; do printf '#!/bin/bash\nexit 0\n' > "$FAKE_BIN/$command"; chmod +x "$FAKE_BIN/$command"; done

render() {
    # render INTERFACE CREATE_VCAN -> runs configure-hardware.sh; status is the script's
    rm -f "$UNIT"
    cat > "$TEST_ROOT/env" <<EOF2
VESSELSTACK_ROOT=$APP_ROOT
SOCKETCAN_ENABLE=true
SOCKETCAN_INTERFACE='$1'
SOCKETCAN_BITRATE=250000
VESSELSTACK_CAN_CREATE_VCAN=$2
EOF2
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_SYS_CLASS_NET="$FAKE_SYS" \
        "$REPO_ROOT/scripts/configure-hardware.sh" "$TEST_ROOT/env" 2>"$TEST_ROOT/err"
}
fail() { echo "FAIL: $*" >&2; exit 1; }

# vcan, created on demand: no bitrate, no "type can".
render vcan0 true
grep -qx 'ExecStartPre=-/usr/sbin/modprobe vcan' "$UNIT"
grep -qx 'ExecStartPre=-/usr/sbin/ip link add dev vcan0 type vcan' "$UNIT"
grep -qx 'ExecStart=/usr/sbin/ip link set vcan0 up' "$UNIT"
grep '^Exec' "$UNIT" | grep -qE 'bitrate|type can|restart-ms' && fail "vcan unit passes physical-CAN arguments"
grep -q '@CAN' "$UNIT" && fail "unrendered placeholder in unit"

# An interface that is already up must not make the unit fail: a tolerant down step runs after the
# modprobe/create lines and before ExecStart (the kernel answers "busy" to bitrate on an up interface).
check_down_step() {
    # check_down_step INTERFACE
    local down_line="ExecStartPre=-/usr/sbin/ip link set $1 down"
    grep -qx -- "$down_line" "$UNIT" || fail "$1 unit lacks the tolerant down step"
    [ "$(grep -c '^ExecStartPre=.*ip link set .* down' "$UNIT")" = 1 ] || fail "$1 unit must have exactly one down step"
    local down_n modprobe_n create_n start_n
    down_n=$(grep -nxF -- "$down_line" "$UNIT" | cut -d: -f1)
    modprobe_n=$(grep -n '^ExecStartPre=.*modprobe\|^ExecStartPre=/bin/true' "$UNIT" | head -1 | cut -d: -f1)
    create_n=$(grep -n '^ExecStartPre=' "$UNIT" | sed -n 2p | cut -d: -f1)
    start_n=$(grep -n '^ExecStart=' "$UNIT" | cut -d: -f1)
    [ -n "$modprobe_n" ] && [ -n "$create_n" ] || fail "$1 unit lacks the modprobe/create lines"
    [ "$create_n" -lt "$down_n" ] || fail "$1 down step must come after the modprobe/create lines"
    [ "$down_n" -lt "$start_n" ] || fail "$1 down step must come before ExecStart"
    grep -qx "ExecStop=/usr/sbin/ip link set $1 down" "$UNIT" || fail "$1 ExecStop changed"
    grep -qx 'Restart=on-failure' "$UNIT" || fail "$1 Restart setting changed"
}
check_down_step vcan0

# vcan that must already exist.
if render vcan0 false; then fail "missing vcan accepted without VESSELSTACK_CAN_CREATE_VCAN"; fi
grep -q "ip link add dev vcan0 type vcan" "$TEST_ROOT/err"
touch "$FAKE_SYS/vcan0"
render vcan0 false
grep -qx 'ExecStart=/usr/sbin/ip link set vcan0 up' "$UNIT"
grep -q 'link add' "$UNIT" && fail "existing vcan must not be created"
check_down_step vcan0

# Physical CAN keeps bitrate and restart-ms and is never auto-created.
if render can0 true; then fail "missing can0 accepted"; fi
grep -q 'not detected' "$TEST_ROOT/err"
touch "$FAKE_SYS/can0"
render can0 true
grep -qx 'ExecStart=/usr/sbin/ip link set can0 up type can bitrate 250000 restart-ms 100' "$UNIT"
grep -q 'link add' "$UNIT" && fail "physical CAN must not be created"
check_down_step can0
if render eth0 false; then fail "invalid interface accepted"; fi
for hostile in 'vcan0 ; /bin/sh -c id ;' 'can0 up' 'can1234' 'vcan'; do
    if render "$hostile" true; then fail "hostile interface accepted: $hostile"; fi
    grep -q 'Invalid SOCKETCAN_INTERFACE' "$TEST_ROOT/err" || fail "no validation error for: $hostile"
    [ ! -e "$UNIT" ] || fail "unit rendered for hostile interface: $hostile"
done
if render vcan0 maybe; then fail "invalid VESSELSTACK_CAN_CREATE_VCAN accepted"; fi

# The settings file is data, never shell code: an unquoted command substitution and a bare command
# line must be refused by the strict parser and must never run (a sourced file would create MARKER).
MARKER="$TEST_ROOT/injected-marker"
rm -f "$UNIT" "$MARKER"
# shellcheck disable=SC2016  # Deliberately writes a literal $(touch ...) into the settings file.
printf 'VESSELSTACK_ROOT=%s\nSOCKETCAN_ENABLE=true\nSOCKETCAN_INTERFACE=$(touch %s)\nSOCKETCAN_BITRATE=250000\n' "$APP_ROOT" "$MARKER" > "$TEST_ROOT/env-inject"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_SYS_CLASS_NET="$FAKE_SYS" \
    "$REPO_ROOT/scripts/configure-hardware.sh" "$TEST_ROOT/env-inject" 2>"$TEST_ROOT/err"; then
    fail "settings file with a command substitution accepted"
fi
[ ! -e "$MARKER" ] || fail "command substitution in the settings file was executed"
[ ! -e "$UNIT" ] || fail "unit rendered from a refused settings file"
printf 'VESSELSTACK_ROOT=%s\nSOCKETCAN_ENABLE=true\ntouch %s\n' "$APP_ROOT" "$MARKER" > "$TEST_ROOT/env-inject"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_SYS_CLASS_NET="$FAKE_SYS" \
    "$REPO_ROOT/scripts/configure-hardware.sh" "$TEST_ROOT/env-inject" 2>"$TEST_ROOT/err"; then
    fail "settings file with a bare command line accepted"
fi
[ ! -e "$MARKER" ] || fail "bare command in the settings file was executed"

echo "socketcan checks passed"
