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
printf '#!/bin/bash\nexit 0\n' > "$FAKE_BIN/systemctl"
# The configurator reads the link after "enable --now" (socketcan-link.py check): a fictional interface that is up at
# the requested settings. Any other ip call succeeds without output; tests/test_can_configure.py covers other states.
cat > "$FAKE_BIN/ip" <<'FAKE_IP'
#!/bin/bash
case " $* " in
    *" -json link show "*)
        dev=${!#}
        case "$dev" in
            vcan*) printf '[{"ifname":"%s","flags":["NOARP","UP","LOWER_UP"],"operstate":"UNKNOWN","linkinfo":{"info_kind":"vcan"}}]\n' "$dev" ;;
            *) printf '[{"ifname":"%s","flags":["NOARP","UP","LOWER_UP","ECHO"],"operstate":"UP","linkinfo":{"info_kind":"can","info_data":{"restart_ms":100,"bittiming":{"bitrate":250000}}}}]\n' "$dev" ;;
        esac ;;
esac
exit 0
FAKE_IP
chmod +x "$FAKE_BIN/systemctl" "$FAKE_BIN/ip"
DROPIN="$SYSTEM_ROOT/etc/systemd/system/vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf"
# The installer puts the link helper outside the application folder (the unit starts before a boot-time restore
# can put that folder back), so the configurator refuses to render a unit that would point at a missing helper.
LINK_HELPER="$SYSTEM_ROOT/usr/local/libexec/vesselstack/socketcan-link.py"
install -d "${LINK_HELPER%/*}"
cp "$REPO_ROOT/scripts/socketcan-link.py" "$LINK_HELPER"

render() {
    # render INTERFACE CREATE_VCAN [SIGNALK_MODE] -> runs configure-hardware.sh; status is the script's
    rm -f "$UNIT"
    cat > "$TEST_ROOT/env" <<EOF2
VESSELSTACK_ROOT=$APP_ROOT
SIGNALK_MODE=${3:-docker}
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
grep -qx 'ExecStart=/usr/bin/python3 -I /usr/local/libexec/vesselstack/socketcan-link.py up vcan0' "$UNIT"
grep '^Exec' "$UNIT" | grep -qE 'bitrate|type can|restart-ms' && fail "vcan unit passes physical-CAN arguments"
grep -q '@CAN' "$UNIT" && fail "unrendered placeholder in unit"

# The unit never takes the interface down to start it: a link that is already up at the requested settings is left
# as it is (a Signal K server reading it keeps its connection), a down link is configured and brought up once, and
# an up link at other settings fails without a retry (exit 3). Only an explicit stop of the unit in a managed
# Signal K mode takes the link down; with SIGNALK_MODE=existing nothing in the unit ever does.
HELPER_START="ExecStart=/usr/bin/python3 -I /usr/local/libexec/vesselstack/socketcan-link.py up"
check_start_steps() {
    # check_start_steps INTERFACE EXPECTED_HELPER_ARGS managed|existing
    if grep -E '^Exec(Start|StartPre|StartPost|Reload)=.*ip link set .* down' "$UNIT"; then
        fail "$1 unit takes the interface down to start it"
    fi
    grep -qx -- "$HELPER_START $1$2" "$UNIT" || { grep '^ExecStart=' "$UNIT" >&2; fail "$1 unit does not start through the link helper"; }
    [ "$(grep -c '^ExecStart=' "$UNIT")" = 1 ] || fail "$1 unit must have exactly one ExecStart"
    local start_n pre_n
    start_n=$(grep -n '^ExecStart=' "$UNIT" | cut -d: -f1)
    pre_n=$(grep -n '^ExecStartPre=' "$UNIT" | tail -1 | cut -d: -f1)
    if [ -z "$pre_n" ] || [ "$pre_n" -ge "$start_n" ]; then
        fail "$1 modprobe/create lines must come before ExecStart"
    fi
    grep -qx 'Restart=on-failure' "$UNIT" || fail "$1 Restart setting changed"
    grep -qx 'RestartPreventExitStatus=3' "$UNIT" || fail "$1 unit retries a settings mismatch forever"
    case "$3" in
        managed) grep -qx "ExecStop=/usr/sbin/ip link set $1 down" "$UNIT" || fail "$1 managed-mode ExecStop changed" ;;
        existing) if grep -q '^ExecStop' "$UNIT"; then fail "$1 unit takes the link down on stop with SIGNALK_MODE=existing"; fi ;;
    esac
}
check_start_steps vcan0 '' managed

# vcan that must already exist.
if render vcan0 false; then fail "missing vcan accepted without VESSELSTACK_CAN_CREATE_VCAN"; fi
grep -q "ip link add dev vcan0 type vcan" "$TEST_ROOT/err"
touch "$FAKE_SYS/vcan0"
render vcan0 false
grep -qx 'ExecStart=/usr/bin/python3 -I /usr/local/libexec/vesselstack/socketcan-link.py up vcan0' "$UNIT"
grep -q 'link add' "$UNIT" && fail "existing vcan must not be created"
check_start_steps vcan0 '' managed

# Physical CAN keeps bitrate and restart-ms and is never auto-created.
if render can0 true; then fail "missing can0 accepted"; fi
grep -q 'not detected' "$TEST_ROOT/err"
touch "$FAKE_SYS/can0"
render can0 true
grep -q 'link add' "$UNIT" && fail "physical CAN must not be created"
check_start_steps can0 ' --bitrate 250000 --restart-ms 100' managed
render can0 false native
check_start_steps can0 ' --bitrate 250000 --restart-ms 100' managed
# SIGNALK_MODE=existing (also the default when the setting is absent): the Signal K server that reads the link is
# not VesselStack's, so stopping the unit (uninstall, turning SocketCAN off, an old stop path) never takes it down.
render can0 false existing
check_start_steps can0 ' --bitrate 250000 --restart-ms 100' existing
# The drop-in keeps that true for a unit file that an older release or a restored backup puts back.
[ -f "$DROPIN" ] || fail "existing mode wrote no drop-in"
grep -qx 'ExecStop=' "$DROPIN" || fail "drop-in does not clear ExecStop"
grep -qx 'ExecStartPre=' "$DROPIN" || fail "drop-in does not clear the start steps of an older unit"
grep -qx -- "$HELPER_START can0 --bitrate 250000 --restart-ms 100" "$DROPIN" || fail "drop-in does not start through the helper"
if grep -E '^ExecStart(Pre)?=.* down' "$DROPIN"; then fail "drop-in takes the interface down to start it"; fi
render can0 false docker
[ ! -e "$DROPIN" ] || fail "managed mode kept the drop-in"
# A template from another release (an update cut short) is refused; the installed unit is kept and not started.
render can0 false docker
cp "$UNIT" "$TEST_ROOT/unit-before"
sed -i 's/@CAN_HELPER_ARGS@/@CAN_LINK_ARGS@/' "$APP_ROOT/systemd/vesselstack-socketcan.service.in"
cp "$TEST_ROOT/unit-before" "$UNIT"
sed -i '/^SIGNALK_MODE=/s/=.*/=docker/' "$TEST_ROOT/env"
set +e
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_SYS_CLASS_NET="$FAKE_SYS" \
    "$REPO_ROOT/scripts/configure-hardware.sh" "$TEST_ROOT/env" 2>"$TEST_ROOT/err"
rc=$?
set -e
[ "$rc" = 3 ] || fail "older template: expected exit 3, got $rc"
cmp -s "$UNIT" "$TEST_ROOT/unit-before" || fail "older template replaced the installed unit"
grep -q 'template' "$TEST_ROOT/err" || fail "older template not named"
cp "$REPO_ROOT/systemd/vesselstack-socketcan.service.in" "$APP_ROOT/systemd/"
sed -i '/^SIGNALK_MODE=/d' "$TEST_ROOT/env"
rm -f "$UNIT"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_SYS_CLASS_NET="$FAKE_SYS" \
    "$REPO_ROOT/scripts/configure-hardware.sh" "$TEST_ROOT/env" 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "default mode not rendered"; }
check_start_steps can0 ' --bitrate 250000 --restart-ms 100' existing
render vcan0 true existing
check_start_steps vcan0 '' existing
if render can0 false bogus; then fail "invalid SIGNALK_MODE accepted"; fi
[ ! -e "$UNIT" ] || fail "unit rendered for an invalid SIGNALK_MODE"
# A missing helper is refused before the unit is written (the unit would fail at every boot).
mv "$LINK_HELPER" "$LINK_HELPER.away"
if render can0 false docker; then fail "unit rendered without the installed link helper"; fi
grep -q 'socketcan-link.py' "$TEST_ROOT/err" || fail "missing helper not named"
[ ! -e "$UNIT" ] || fail "unit rendered without the installed link helper"
mv "$LINK_HELPER.away" "$LINK_HELPER"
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
