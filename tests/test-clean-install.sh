#!/bin/bash

set -euo pipefail
# A bare check (test, grep -q) that fails under set -e exits without a message; name the line instead.
trap 'echo "FAIL: unexpected exit at line $LINENO: $BASH_COMMAND" >&2' ERR

# Unattended by default: nothing in this file may block on a prompt. The interactive
# cases below unset it for their own runs and feed answers from a file.
export VESSELSTACK_NONINTERACTIVE=true
# The Wyze fetch is covered separately. Keep the installer fixtures independent of GitHub.
export HOMEASSISTANT_WYZE=false
# The fake curl answers every first-run account probe with an empty body ("unknown"), which the
# installer retries 6 times 5 s apart on each --start run; one attempt and no delay keeps the suite fast.
# tests/test_firstrun_warning.py covers the probe and its retries.
export VESSELSTACK_FIRSTRUN_ATTEMPTS=1 VESSELSTACK_FIRSTRUN_DELAY=0
REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# The installer edits a config file only inside root-controlled folders, so a root run keeps its
# scratch space under /usr/local/share rather than the sticky, world-writable /tmp.
if [ "$(id -u)" -eq 0 ]; then
    mkdir -p /usr/local/share/vs-test
    TEST_ROOT=$(mktemp -d /usr/local/share/vs-test/vs-ci.XXXXXX)
else
    TEST_ROOT=$(mktemp -d)
fi
# The installer refuses a uid-0 service account, so a root run installs for a dedicated non-root
# account (created here when missing, removed on exit only when this suite created it).
SVC_USER=$(id -un)
SVC_CREATED=""
if [ "$(id -u)" -eq 0 ]; then
    SVC_USER=vsstest
    if ! id "$SVC_USER" >/dev/null 2>&1; then
        useradd --system --no-create-home --user-group --shell /usr/sbin/nologin "$SVC_USER"
        SVC_CREATED=1
    fi
    chmod 0755 "$TEST_ROOT"
fi
vs_cleanup() {
    rm -rf -- "$TEST_ROOT"
    if [ -n "$SVC_CREATED" ]; then userdel "$SVC_USER" 2>/dev/null || true; fi
}
trap vs_cleanup EXIT
FAKE_BIN="$TEST_ROOT/bin"
APP_ROOT="$TEST_ROOT/opt/vesselstack"
DATA_ROOT="$TEST_ROOT/opt/vesselstack-data"
SYSTEM_ROOT="$TEST_ROOT/system-root"
CONFIG="$TEST_ROOT/vesselstack.env"
install -d "$FAKE_BIN"

cat > "$FAKE_BIN/docker" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$(dirname "$0")/docker.log"
# Docker Compose behaviour knobs: FAKE_COMPOSE_VERSION (default 2.40.0); FAKE_COMPOSE_OLD=1 behaves like
# Compose before 2.35 (no `config --no-env-resolution`: "unknown flag", exit 16, and an enabled nodered profile
# needs $VESSELSTACK_ROOT/config/nodered.env to exist); FAKE_COMPOSE_CONFIG_FAIL=<message> makes every
# `config` fail with that message.
if [ "${1:-}" = ps ] && [ -n "${FAKE_TCP_OWNER:-}" ]; then
    printf '%s\n' "$FAKE_TCP_OWNER"
    exit 0
fi
if [ "${1:-}" = compose ]; then
    if [ "${2:-}" = version ]; then
        if [ "${3:-}" = --short ]; then echo "${FAKE_COMPOSE_VERSION:-2.40.0}"; else echo "Docker Compose version v${FAKE_COMPOSE_VERSION:-2.40.0}"; fi
        exit 0
    fi
    if [ "${2:-}" = config ] && [ "${3:-}" = --help ]; then
        echo "Usage:  docker compose config [OPTIONS] [SERVICE...]"
        echo "      --images   Print the image names, one per line."
        [ -n "${FAKE_COMPOSE_OLD:-}" ] || echo "      --no-env-resolution   Don't resolve service env files"
        exit 0
    fi
    if [[ " $* " == *" config "* ]]; then
        if [ -n "${FAKE_COMPOSE_OLD:-}" ] && [[ " $* " == *" --no-env-resolution "* ]]; then
            echo "unknown flag: --no-env-resolution" >&2; exit 16
        fi
        if [ -n "${FAKE_COMPOSE_CONFIG_FAIL:-}" ]; then echo "$FAKE_COMPOSE_CONFIG_FAIL" >&2; exit 15; fi
        if [ -n "${FAKE_COMPOSE_OLD:-}" ] && [[ " $* " == *" --profile nodered "* ]]; then
            fake_root=${VESSELSTACK_ROOT:-}
            if [ -z "$fake_root" ]; then
                fake_args=("$@")
                for ((fake_i = 0; fake_i < ${#fake_args[@]}; fake_i++)); do
                    [ "${fake_args[$fake_i]}" = --env-file ] && fake_root=$(sed -n 's/^VESSELSTACK_ROOT="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' "${fake_args[$((fake_i + 1))]}")
                done
            fi
            [ -f "$fake_root/config/nodered.env" ] || { echo "env file $fake_root/config/nodered.env not found: stat $fake_root/config/nodered.env: no such file or directory" >&2; exit 14; }
        fi
    fi
fi
# Knobs for the preflight and failure tests.
if [ "${1:-}" = image ] && [ "${2:-}" = inspect ] && [ -n "${FAKE_DOCKER_NO_IMAGE:-}" ]; then exit 1; fi
if [ "${1:-}" = manifest ] && [ -z "${FAKE_DOCKER_REGISTRY_OK:-}" ]; then exit 1; fi
if [ "${1:-}" = pull ] && [ -n "${FAKE_DOCKER_NO_IMAGE:-}" ] && [ -z "${FAKE_DOCKER_REGISTRY_OK:-}" ]; then exit 1; fi
if [ "${1:-}" = run ] && [ -n "${FAKE_DOCKER_FAIL_RUN:-}" ]; then echo "simulated hashing failure" >&2; exit 1; fi
if [ "${1:-}" = compose ] && [[ " $* " == *" up "* ]] && [ -n "${FAKE_DOCKER_FAIL_UP:-}" ]; then echo "simulated compose up failure" >&2; exit 1; fi
# FAKE_INFLUX_UP_FAIL fails only a `compose up` that names InfluxDB.
if [ "${1:-}" = compose ] && [[ " $* " == *" up "* && " $* " == *" influxdb "* ]] && [ -n "${FAKE_INFLUX_UP_FAIL:-}" ]; then exit 1; fi
# A pre-existing broker container: FAKE_MOSQ_MOUNTS lists "destination=source" lines.
if [ "${1:-}" = inspect ] && [[ "$*" == *Mounts* ]]; then
    [ -n "${FAKE_MOSQ_MOUNTS:-}" ] && printf '%b' "$FAKE_MOSQ_MOUNTS"
    exit 0
fi
# Emulate the bcrypt hashing container used for the optional Node-RED sign-in (stdin: passphrase, hash).
if [ "${1:-}" = run ] && [[ "$*" == *bcryptjs* ]]; then
    cat > /dev/null
    printf '$2b$10$%s' "$(printf 'a%.0s' $(seq 1 53))"
    exit 0
fi
# Emulate the Mosquitto hashing container used by displayctl sync-mqtt.
if [ "${1:-}" = run ]; then
    for argument in "$@"; do
        case "$argument" in
            *:/auth)
                host_path=${argument%:/auth}
                # Emulate the hashing container: promote passwords.new as 1883:1883 0600.
                [ -f "$host_path/passwords.new" ] && mv -f "$host_path/passwords.new" "$host_path/passwords"
                chmod 0600 "$host_path/passwords"
                if [ "$(id -u)" -eq 0 ]; then chown 1883:1883 "$host_path/passwords"; fi
                ;;
        esac
    done
fi
exit 0
EOF
cat > "$FAKE_BIN/systemctl" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$(dirname "$0")/systemctl.log"
# Another watchdog daemon is only running when a test says so.
if { [ "${1:-}" = is-active ] || [ "${1:-}" = is-enabled ]; } && [[ " $* " == *" watchdog.service "* ]]; then
    case "${1:-}" in
        is-active) [ -n "${FAKE_WATCHDOG_SERVICE_ACTIVE:-}" ] || exit 3 ;;
        is-enabled) [ -n "${FAKE_WATCHDOG_SERVICE_ENABLED:-}" ] || exit 3 ;;
    esac
fi
# The control panel counts as running (an installed, started system) only when a test says so; without it a
# rerun behaves like a render-only first install.
# The write service is off by default, so it never runs here: an installer that fails must not start it.
if [ "${1:-}" = is-active ] && [[ " $* " == *" vesselstack-agent-write.service "* ]]; then exit 3; fi
if [ "${1:-}" = is-active ] && [[ " $* " == *" vesselstack-control-panel.service "* ]]; then
    [ -n "${FAKE_CONTROL_PANEL_ACTIVE:-}" ] || exit 3
fi
exit 0
EOF
cat > "$FAKE_BIN/curl" <<'EOF'
#!/bin/bash
# The Home Assistant history probe (wait_ha_history_ready) gets a ready answer; everything else an empty body.
case "$*" in *api/history/period*) printf 401 ;; esac
exit 0
EOF
cat > "$FAKE_BIN/python3" <<'EOF'
#!/bin/bash
if [ "${1:-}" = -m ] && [ "${2:-}" = venv ]; then
    install -d "$3/bin"
    cat > "$3/bin/pip" <<'PIP'
#!/bin/bash
printf '%s\n' "$*" >> "$(dirname "$0")/../pip.log"
# FAKE_PIP_FAIL=displays fails only the displays bridge requirements install.
if [ -n "${FAKE_PIP_FAIL:-}" ] && { [ "$FAKE_PIP_FAIL" != displays ] || [[ "$*" == *displays* ]]; }; then
    echo "simulated: no route to pypi.org" >&2; exit 1
fi
exit 0
PIP
    chmod +x "$3/bin/pip"
    # A usable interpreter in the venv (the memory index runs with it); omitted on
    # request to exercise the failure path. -f: like the real venv module, a rerun over an
    # existing environment (scripts/install-displays-venv.sh refreshes it) succeeds quietly.
    [ -n "${FAKE_VENV_NO_PYTHON:-}" ] || ln -sf /usr/bin/python3 "$3/bin/python"
    exit 0
fi
exec /usr/bin/python3 "$@"
EOF
# Records how the installer drops privileges, then really does it.
cat > "$FAKE_BIN/runuser" <<EOF
#!/bin/bash
printf '%s\\n' "\$*" >> "$TEST_ROOT/runuser.log"
# Drop this stub's directory wherever it sits in PATH, or exec would find itself again.
PATH=\$(printf '%s' "\$PATH" | tr ':' '\\n' | grep -vxF "$FAKE_BIN" | paste -sd:)
exec runuser "\$@"
EOF
chmod +x "$FAKE_BIN/docker" "$FAKE_BIN/systemctl" "$FAKE_BIN/python3" "$FAKE_BIN/curl" "$FAKE_BIN/runuser"
# A --start run with the firewall disabled calls the installed vesselstack-firewall remove with this test's
# settings and system root, and the helper uses absolute iptables paths (not PATH); point it at logging stubs
# so a root run on a real VesselStack host never changes the host's firewall rules.
cat > "$FAKE_BIN/fake-iptables" <<'EOF'
#!/bin/bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$(dirname "$0")/firewall.log"
case "$(basename "$0")" in *-restore) cat >/dev/null ;; esac
# No rule exists: -C (check) fails, so remove's "while -C; do -D" loop ends at once.
for argument in "$@"; do [ "$argument" != -C ] || exit 1; done
exit 0
EOF
chmod +x "$FAKE_BIN/fake-iptables"
for fw_command in ip6tables iptables-restore ip6tables-restore; do
    ln -sf fake-iptables "$FAKE_BIN/fake-$fw_command"
done
export VESSELSTACK_IPTABLES="$FAKE_BIN/fake-iptables" VESSELSTACK_IP6TABLES="$FAKE_BIN/fake-ip6tables"
export VESSELSTACK_IPTABLES_RESTORE="$FAKE_BIN/fake-iptables-restore" VESSELSTACK_IP6TABLES_RESTORE="$FAKE_BIN/fake-ip6tables-restore"

cat > "$CONFIG" <<EOF
BOAT_NAME="Test Vessel"
BOAT_TYPE="Test boat"
BOAT_MMSI=""
BOAT_CALLSIGN=""
BOAT_LOA_M=""
BOAT_BEAM_M=""
BOAT_TIMEZONE="UTC"
BOAT_UNITS="metric"
VESSELSTACK_USER="$SVC_USER"
VESSELSTACK_UID="$(id -u "$SVC_USER")"
VESSELSTACK_GID="$(id -g "$SVC_USER")"
VESSELSTACK_ROOT="$APP_ROOT"
VESSELSTACK_DATA="$DATA_ROOT"
VESSELSTACK_BACKUP="$TEST_ROOT/backups"
SIGNALK_MODE="existing"
SIGNALK_VERSION="v2.27.0"
SIGNALK_VESSELTWIN_PRELOAD="false"
SIGNALK_URL="http://127.0.0.1:3000"
SOCKETCAN_ENABLE="false"
SOCKETCAN_INTERFACE="can0"
SOCKETCAN_BITRATE="250000"
AIS_ENABLE="false"
AIS_IMAGE="ghcr.io/jvde-github/ais-catcher:v0.70"
AIS_DEVICE="/dev/bus/usb"
AIS_CATCHER_ARGS="-q -N 8100 -S 5011"
HOME_ASSISTANT_URL="http://127.0.0.1:8123"
HOME_ASSISTANT_TOKEN=""
INFLUXDB_URL="http://127.0.0.1:8086"
INFLUXDB_ORG="vesselstack"
INFLUXDB_USERNAME="boatadmin"
INFLUXDB_RAW_BUCKET="signalk"
INFLUXDB_HISTORY_BUCKET="signalk_1m"
INFLUXDB_HOME_ASSISTANT_BUCKET="homeassistant"
INFLUXDB_AIS_BUCKET="ais"
INFLUXDB_PASSWORD="GENERATE"
INFLUXDB_TOKEN="GENERATE"
GRAFANA_ADMIN_PASSWORD="GENERATE"
MQTT_USERNAME="homeassistant"
MQTT_PASSWORD="GENERATE"
BOAT_CHAT_PROVIDER="local"
BOAT_CHAT_HOST="0.0.0.0"
BOAT_CHAT_PORT="8765"
BOAT_CHAT_SETTINGS_TOKEN="GENERATE"
BOAT_CHAT_ACCESS_TOKEN="GENERATE"
VESSELSTACK_UNTRUSTED_INTERFACE="wlan0"
VESSELSTACK_FIREWALL_ENABLE="false"
TELEGRAM_ENABLE="false"
TELEMETRY_INDEXER_ENABLE="true"
EOF

env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" --dry-run > "$TEST_ROOT/dry-run.out"
grep -q 'Preflight passed' "$TEST_ROOT/dry-run.out"  # not a pipe: grep -q would SIGPIPE the installer under pipefail
# The same dry run runs before a release update backup. Simulate a foreign
# Docker publication without a userland proxy, before anything is installed.
sed 's/^AIS_ENABLE=.*/AIS_ENABLE=true/' "$CONFIG" > "$TEST_ROOT/ais.env"
if env -u VESSELSTACK_SYSTEM_ROOT PATH="$FAKE_BIN:$PATH" \
    FAKE_TCP_OWNER='["abc","other","nginx","0.0.0.0:8100->80/tcp","running","other","web","/srv/web"]' \
    "$REPO_ROOT/install.sh" --config "$TEST_ROOT/ais.env" --dry-run >"$TEST_ROOT/ais.out" 2>&1; then
    echo "Preflight overlooked a Docker publication on the AIS web port" >&2
    exit 1
fi
grep -q 'AIS_WEB_PORT=' "$TEST_ROOT/ais.out" || { cat "$TEST_ROOT/ais.out"; exit 1; }
test ! -e "$APP_ROOT/config/install-in-progress"
COLLISION_CONFIG="$TEST_ROOT/port-collision.env"
cp "$CONFIG" "$COLLISION_CONFIG"
printf '\nGRAFANA_PORT="8086"\nINFLUXDB_PORT="8086"\n' >> "$COLLISION_CONFIG"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$COLLISION_CONFIG" --dry-run >/dev/null 2>&1; then
    echo "Preflight accepted conflicting published ports" >&2
    exit 1
fi
NESTED_BACKUP_CONFIG="$TEST_ROOT/nested-backup.env"
cp "$CONFIG" "$NESTED_BACKUP_CONFIG"
printf '\nVESSELSTACK_BACKUP="%s/backups"\n' "$DATA_ROOT" >> "$NESTED_BACKUP_CONFIG"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$NESTED_BACKUP_CONFIG" --dry-run >/dev/null 2>&1; then
    echo "Preflight accepted a backup directory inside the data tree" >&2
    exit 1
fi
# An older `vesselstackctl update` is a bash script that bash reads from disk while it runs this
# installer as a child. The installer must replace the file by rename (new inode), never by
# rewriting it in place, or the old process continues in the new content at its old offset.
SBIN="$SYSTEM_ROOT/usr/local/sbin"
install -d -m 0755 "$SBIN"
printf '#!/bin/bash\n# old vesselstackctl: must stay readable through its open descriptor\necho old\n' > "$SBIN/vesselstackctl"
chmod 0755 "$SBIN/vesselstackctl"
cp "$SBIN/vesselstackctl" "$TEST_ROOT/old-vesselstackctl.expected"
: > "$SBIN/.vesselstackctl.new.99999"   # leftover of a killed run: removed
: > "$SBIN/.unrelated.new.99999"        # anything else: untouched
old_inode=$(stat -c %i "$SBIN/vesselstackctl")
exec 9< "$SBIN/vesselstackctl"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
# Parents the installer had to create stay traversable for the service user (uutils install, the default on
# Ubuntu 26.04, would otherwise make them root-only under the installer's umask 077).
[ "$(stat -c %a "$TEST_ROOT/opt")" = 755 ] || { echo "FAIL: $TEST_ROOT/opt is not 0755 after the install" >&2; exit 1; }
# The write service for approved changes is installed but stays off until the owner turns it on.
check_agent_write_off() {
    test -s "$APP_ROOT/agent-write/server.py" && test -s "$APP_ROOT/agent-write/aw_admin.py"
    test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-agent-write.service"
    if grep -q '@[A-Z_]*@' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-agent-write.service"; then echo 'unrendered write unit' >&2; exit 1; fi
    test ! -L "$SYSTEM_ROOT/etc/systemd/system/multi-user.target.wants/vesselstack-agent-write.service"
    if grep -Eq '^(enable|start|restart|enable --now) .*vesselstack-agent-write' "$FAKE_BIN/systemctl.log"; then
        echo 'the installer turned the write service on' >&2; exit 1
    fi
    grep -qx 'AGENT_WRITE_ENABLE=false' "$APP_ROOT/config/vesselstack.env"
}
check_agent_write_off
# Node-RED is optional and off by default: no environment file, no data directory, no secrets.
grep -qx 'NODERED_ENABLE=false' "$APP_ROOT/config/vesselstack.env"
test ! -e "$APP_ROOT/config/nodered.env"
test ! -e "$DATA_ROOT/node-red"
if grep -qE "^NODERED_ADMIN_PASSWORD=[^']" "$APP_ROOT/config/vesselstack.env"; then echo 'a Node-RED passphrase was generated while Node-RED is disabled' >&2; exit 1; fi
if grep -q 'vesselstack-nodered' "$APP_ROOT/config/mosquitto-auth/acl"; then echo 'the Node-RED MQTT account exists while Node-RED is disabled' >&2; exit 1; fi
cat <&9 > "$TEST_ROOT/old-vesselstackctl.read"
exec 9<&-
cmp "$TEST_ROOT/old-vesselstackctl.expected" "$TEST_ROOT/old-vesselstackctl.read"
test "$(stat -c %i "$SBIN/vesselstackctl")" != "$old_inode"
test "$(stat -c %a "$SBIN/vesselstackctl")" = 755
grep -qxF "ROOT=\${VESSELSTACK_ROOT:-$APP_ROOT}" "$SBIN/vesselstackctl"
if compgen -G "$SBIN/.vesselstackctl.new.*" >/dev/null; then
    echo "The installer left a temporary vesselstackctl behind" >&2
    exit 1
fi
test -e "$SBIN/.unrelated.new.99999"
rm -f -- "$SBIN/.unrelated.new.99999"

test -x "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl"
# The installed command defaults to this installation's root (no exported VESSELSTACK_ROOT needed).
grep -qxF "ROOT=\${VESSELSTACK_ROOT:-$APP_ROOT}" "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl"
# The update launcher and the helper root executes are installed root-owned (0755)
# in a root-owned directory chain, never run from a source checkout.
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/sbin/vesselstack-update")" = "0:755"
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/deploy-chat.py")" = "0:755"
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack")" = "0:755"
cmp "$REPO_ROOT/scripts/deploy-chat.py" "$SYSTEM_ROOT/usr/local/libexec/vesselstack/deploy-chat.py"
cmp "$REPO_ROOT/scripts/lib/restore_journal.py" "$SYSTEM_ROOT/usr/local/libexec/vesselstack/restore_journal.py"
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/restore_journal.py")" = "0:755"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-control-panel.service"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat-telegram.service"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-telemetry-indexer.service"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-telemetry-indexer.timer"
# The displays bridge unit is always rendered but stays disabled by default.
unit="$SYSTEM_ROOT/etc/systemd/system/vesselstack-displays-bridge.service"
test -s "$unit"
grep -q "^User=$SVC_USER\$" "$unit"
grep -q "^EnvironmentFile=$APP_ROOT/config/displays-bridge.env\$" "$unit"
grep -q "^ExecStart=$APP_ROOT/displays/.venv/bin/python $APP_ROOT/displays/bridge.py\$" "$unit"
grep -qx "Environment=VESSELSTACK_DISPLAYS_STATE_DIR=$DATA_ROOT/displays-bridge" "$unit"
grep -qx "ReadWritePaths=-$DATA_ROOT/displays-bridge" "$unit"
test -d "$DATA_ROOT/displays-bridge"
test "$(stat -c '%a' "$DATA_ROOT/displays-bridge")" = "700"
if grep -q '@' "$unit"; then echo "Unit contains an unrendered placeholder" >&2; exit 1; fi
grep -qx 'disable --now vesselstack-displays-bridge.service' "$FAKE_BIN/systemctl.log"
if grep -qx 'enable vesselstack-displays-bridge.service' "$FAKE_BIN/systemctl.log"; then
    echo "Displays bridge was enabled with DISPLAYS_ENABLE=false" >&2
    exit 1
fi
# Unattended operation defaults: no watchdog device in the test root, so no watchdog drop-in; the
# journal is capped; scheduled backups are off (service and helper exist, the timer does not).
WATCHDOG_DROPIN="$SYSTEM_ROOT/etc/systemd/system.conf.d/60-vesselstack-watchdog.conf"
JOURNAL_DROPIN="$SYSTEM_ROOT/etc/systemd/journald.conf.d/60-vesselstack.conf"
test ! -e "$WATCHDOG_DROPIN"
grep -qx 'SystemMaxUse=200M' "$JOURNAL_DROPIN"
grep -qx 'SystemKeepFree=1G' "$JOURNAL_DROPIN"
grep -qx 'MaxFileSec=1week' "$JOURNAL_DROPIN"
if grep -q '^Storage=' "$JOURNAL_DROPIN"; then echo "The journald drop-in must not set Storage=" >&2; exit 1; fi
grep -qx 'restart systemd-journald' "$FAKE_BIN/systemctl.log"
test ! -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
test -s "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
grep -qx 'ExecStart=/usr/local/sbin/vesselstackctl backup --scheduled' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
grep -qx 'Environment=VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
grep -qx 'ExecStopPost=/usr/local/libexec/vesselstack/record-backup-result' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/record-backup-result")" = "0:755"
grep -qx 'disable vesselstack-backup.timer' "$FAKE_BIN/systemctl.log"
if grep -qx 'enable vesselstack-backup.timer' "$FAKE_BIN/systemctl.log"; then
    echo "The backup timer was enabled with VESSELSTACK_BACKUP_SCHEDULE=off" >&2
    exit 1
fi
# Alerts are opt-in: with ALERTS_ENABLE unset the units exist (sandboxed, as the service user) but the timer is not enabled.
ALERTS_UNIT="$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.service"
ALERTS_TIMER="$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.timer"
grep -qx 'Type=oneshot' "$ALERTS_UNIT"
grep -qx "User=$SVC_USER" "$ALERTS_UNIT" || grep -q '^User=.\+' "$ALERTS_UNIT"
grep -qx 'ProtectSystem=strict' "$ALERTS_UNIT"
grep -qx "ReadWritePaths=$DATA_ROOT/alerts" "$ALERTS_UNIT"
grep -qx 'ExecStart=/usr/bin/python3 -I /usr/local/libexec/vesselstack/vesselstack-alerts.py run' "$ALERTS_UNIT"
grep -qx 'OnBootSec=2min' "$ALERTS_TIMER"
grep -qx 'OnUnitInactiveSec=60s' "$ALERTS_TIMER"
if grep -q '@[A-Z_]*@' "$ALERTS_UNIT" "$ALERTS_TIMER"; then echo "Unrendered placeholder in the alerts units" >&2; exit 1; fi
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/vesselstack-alerts.py")" = "0:755"
# The SocketCAN unit starts through this helper; it is installed whether or not SocketCAN is enabled.
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/socketcan-link.py")" = "0:755"
# The passive NMEA 2000 delivery check sits beside it (doctor and alerts load it), and the alerts may open a CAN socket.
test "$(stat -c '%u:%a' "$SYSTEM_ROOT/usr/local/libexec/vesselstack/vesselstack-can-delivery.py")" = "0:755"
grep -qx 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_CAN' "$ALERTS_UNIT"
grep -qx "Environment=VESSELSTACK_ROOT=$APP_ROOT" "$ALERTS_UNIT"
grep -qx 'SOCKETCAN_INTERFACE=can0' "$APP_ROOT/config/boat-chat.env"
test -d "$DATA_ROOT/alerts"
grep -qx 'ALERTS_ENABLE=false' "$APP_ROOT/config/boat-chat.env"
# SIGNALK_READ_TOKEN is empty by default: boat-chat.env carries no line for it.
if grep -q '^SIGNALK_READ_TOKEN=' "$APP_ROOT/config/boat-chat.env"; then echo "Default install wrote SIGNALK_READ_TOKEN to boat-chat.env" >&2; exit 1; fi
grep -qx 'disable vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"
if grep -qx 'enable vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"; then
    echo "The alerts timer was enabled with ALERTS_ENABLE=false" >&2
    exit 1
fi
# Recovery at boot: the script and the unit are installed, the unit is enabled and never started, the
# setting defaults to rollback, and the unit does not look like a vesselstack-* unit.
RECOVERY_SCRIPT="$SYSTEM_ROOT/usr/local/lib/vesselstack-recovery/restore-boot"
RECOVERY_UNIT="$SYSTEM_ROOT/etc/systemd/system/boot-vesselstack-restore.service"
RECOVERY_CONF="$SYSTEM_ROOT/etc/vesselstack-recovery.conf"
test "$(stat -c '%u:%a' "$RECOVERY_SCRIPT")" = "0:755"
test "$(stat -c '%u:%a' "$RECOVERY_UNIT")" = "0:644"
test "$(stat -c '%u:%a' "$RECOVERY_CONF")" = "0:644"
cmp -s "$REPO_ROOT/scripts/lib/restore-boot" "$RECOVERY_SCRIPT"
cmp -s "$REPO_ROOT/systemd/boot-vesselstack-restore.service.in" "$RECOVERY_UNIT"
grep -qx 'ExecStart=/usr/local/lib/vesselstack-recovery/restore-boot' "$RECOVERY_UNIT"
grep -qx 'ConditionPathExists=/var/lib/vesselstack/restore/current' "$RECOVERY_UNIT"
grep -qx 'RefuseManualStart=yes' "$RECOVERY_UNIT"
grep -qx 'enable boot-vesselstack-restore.service' "$FAKE_BIN/systemctl.log"
# The boot resume unit (it only acts while a resume marker exists) is enabled and never started.
grep -qx 'enable vesselstack-resume.service' "$FAKE_BIN/systemctl.log"
if grep -Eq '^(start|restart|enable --now) .*vesselstack-resume' "$FAKE_BIN/systemctl.log"; then
    echo "The boot resume unit was started by the installer" >&2
    exit 1
fi
if grep -Eq '^(start|restart|enable --now) .*boot-vesselstack-restore' "$FAKE_BIN/systemctl.log"; then
    echo "The boot recovery unit was started by the installer" >&2
    exit 1
fi
grep -qx 'MODE=rollback' "$RECOVERY_CONF"
test "$(grep -vc '^#' "$RECOVERY_CONF")" = 1
grep -q '^# .*hold' "$RECOVERY_CONF"
# Weekly schedule + a watchdog device on a Raspberry Pi: both drop-ins, the timer, and daemon-reexec.
UNATTENDED_CONFIG="$TEST_ROOT/unattended.env"
cp "$CONFIG" "$UNATTENDED_CONFIG"
printf '\nVESSELSTACK_BACKUP_SCHEDULE="weekly"\nVESSELSTACK_BACKUP_TIME="04:15"\nVESSELSTACK_JOURNAL_MAX_USE="64M"\n' >> "$UNATTENDED_CONFIG"
install -d "$SYSTEM_ROOT/sys/class/watchdog/watchdog0" "$SYSTEM_ROOT/dev" "$SYSTEM_ROOT/proc/device-tree"
printf '15\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
: > "$SYSTEM_ROOT/dev/watchdog"
run_unattended() {  # [env assignments...]
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$@" "$REPO_ROOT/install.sh" --config "$UNATTENDED_CONFIG"
}
# auto without a Raspberry Pi model: a watchdog device alone does not arm anything.
printf 'Generic x86 board\0' > "$SYSTEM_ROOT/proc/device-tree/model"
run_unattended >/dev/null
test ! -e "$WATCHDOG_DROPIN"
# VESSELSTACK_RESTORE_AT_BOOT=hold writes MODE=hold; running again is idempotent; a bad value is refused.
printf '\nVESSELSTACK_RESTORE_AT_BOOT="hold"\n' >> "$UNATTENDED_CONFIG"
run_unattended >/dev/null
grep -qx 'MODE=hold' "$RECOVERY_CONF"
run_unattended >/dev/null
grep -qx 'MODE=hold' "$RECOVERY_CONF"
test "$(grep -vc '^#' "$RECOVERY_CONF")" = 1
test "$(stat -c '%u:%a' "$RECOVERY_CONF")" = "0:644"
bad_config="$TEST_ROOT/bad-restore-at-boot.env"
cp "$UNATTENDED_CONFIG" "$bad_config"
printf 'VESSELSTACK_RESTORE_AT_BOOT="sometimes"\n' >> "$bad_config"
rc=0
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/install.sh" --config "$bad_config" >/dev/null 2>&1 || rc=$?
test "$rc" -ne 0
grep -qx 'MODE=hold' "$RECOVERY_CONF"
rm -f -- "$bad_config"
printf 'VESSELSTACK_RESTORE_AT_BOOT="rollback"\n' >> "$UNATTENDED_CONFIG"
run_unattended >/dev/null
grep -qx 'MODE=rollback' "$RECOVERY_CONF"
# true arms on any host that has the device.
printf '\nVESSELSTACK_WATCHDOG="true"\n' >> "$UNATTENDED_CONFIG"
run_unattended >/dev/null
grep -qx 'RuntimeWatchdogSec=10s' "$WATCHDOG_DROPIN"
sed -i '/^VESSELSTACK_WATCHDOG=/d' "$UNATTENDED_CONFIG"
rm -f -- "$WATCHDOG_DROPIN"
printf 'Raspberry Pi 4 Model B Rev 1.5\0' > "$SYSTEM_ROOT/proc/device-tree/model"
: > "$FAKE_BIN/systemctl.log"
run_unattended >/dev/null
grep -qx '\[Manager\]' "$WATCHDOG_DROPIN"
grep -qx 'RuntimeWatchdogSec=10s' "$WATCHDOG_DROPIN"
grep -qx 'RebootWatchdogSec=2min' "$WATCHDOG_DROPIN"
grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log"
grep -qx 'SystemMaxUse=64M' "$JOURNAL_DROPIN"
grep -qx 'OnCalendar=Sun \*-\*-\* 04:15' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
grep -qx 'RandomizedDelaySec=15min' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
grep -qx 'Persistent=false' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
grep -qx 'enable vesselstack-backup.timer' "$FAKE_BIN/systemctl.log"
# Alerts on: the timer is enabled and the (secret) heartbeat URL is only in the service-user env file, never echoed.
printf '\nALERTS_ENABLE="true"\nALERT_TELEGRAM_CHAT_IDS="12345"\nALERT_BATTERY_LOW_V="12.1"\nALERT_HEARTBEAT_URL="https://hc.example.org/ping/test-uuid"\n' >> "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
alerts_output=$(run_unattended 2>&1)
if printf '%s' "$alerts_output" | grep -q 'test-uuid'; then echo "The installer printed the heartbeat URL" >&2; exit 1; fi
grep -qx 'enable vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"
grep -qx 'ALERTS_ENABLE=true' "$APP_ROOT/config/boat-chat.env"
grep -qx 'ALERT_BATTERY_LOW_V=12.1' "$APP_ROOT/config/boat-chat.env"
grep -q '^ALERT_HEARTBEAT_URL=' "$APP_ROOT/config/boat-chat.env"
sed -i '/^ALERT/d' "$UNATTENDED_CONFIG"
# A plain rerun (no --start) only enables the opt-in timers; "enable" takes effect at the next boot. On a
# render-only first install (control panel not running) nothing is started or restarted ...
: > "$FAKE_BIN/systemctl.log"
run_unattended >/dev/null
grep -qx 'enable vesselstack-backup.timer' "$FAKE_BIN/systemctl.log"
if grep -Eq '^(start|restart) .*vesselstack-backup\.timer' "$FAKE_BIN/systemctl.log"; then
    echo "A rerun started the backup timer while the control panel was not running" >&2
    exit 1
fi
# ... but on a running system the timers are applied at once, so a toggled or re-scheduled timer does not
# sit inactive until reboot. Backup: restart (also applies a changed OnCalendar).
: > "$FAKE_BIN/systemctl.log"
run_unattended FAKE_CONTROL_PANEL_ACTIVE=1 >/dev/null
grep -qx 'restart vesselstack-backup.timer' "$FAKE_BIN/systemctl.log"
# Telemetry is on in this config: both telemetry timers are started when the installer finishes. Alerts on: restart; alerts off again: stop.
printf '\nALERTS_ENABLE="true"\nALERT_TELEGRAM_CHAT_IDS="12345"\n' >> "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
run_unattended FAKE_CONTROL_PANEL_ACTIVE=1 >/dev/null
grep -qx 'restart vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"
# They are started by the EXIT trap once the install has finished (separate calls, after the enable lines),
# not mid-install, so the early quiesce holds for the whole run.
grep -qx 'start vesselstack-telemetry-sample.timer' "$FAKE_BIN/systemctl.log"
grep -qx 'start vesselstack-telemetry-indexer.timer' "$FAKE_BIN/systemctl.log"
if [ "$(grep -nx 'enable vesselstack-telemetry-indexer.timer' "$FAKE_BIN/systemctl.log" | tail -n1 | cut -d: -f1)" -ge "$(grep -nx 'start vesselstack-telemetry-indexer.timer' "$FAKE_BIN/systemctl.log" | tail -n1 | cut -d: -f1)" ]; then
    echo "The telemetry timers were started before the installer finished" >&2
    exit 1
fi
sed -i '/^ALERT/d' "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
run_unattended FAKE_CONTROL_PANEL_ACTIVE=1 >/dev/null
grep -qx 'stop vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"
if grep -qx 'restart vesselstack-alerts.timer' "$FAKE_BIN/systemctl.log"; then
    echo "The alerts timer was restarted with ALERTS_ENABLE=false" >&2
    exit 1
fi
# Telemetry off: both timers are stopped.
cp "$UNATTENDED_CONFIG" "$UNATTENDED_CONFIG.telemetry-on"
sed -i '/^TELEMETRY_INDEXER_ENABLE=/d' "$UNATTENDED_CONFIG"
printf '\nTELEMETRY_INDEXER_ENABLE="false"\n' >> "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
run_unattended FAKE_CONTROL_PANEL_ACTIVE=1 >/dev/null
grep -qx 'stop vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer' "$FAKE_BIN/systemctl.log"
mv -f -- "$UNATTENDED_CONFIG.telemetry-on" "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
grep -qx 'TimeoutStopSec=15min' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
grep -qx "Documentation=file://$APP_ROOT/README.md" "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.service"
# A second identical run changes nothing, so it neither re-execs systemd nor restarts journald.
: > "$FAKE_BIN/systemctl.log"
run_unattended >/dev/null
if grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log" || grep -qx 'restart systemd-journald' "$FAKE_BIN/systemctl.log"; then
    echo "An unchanged rerun re-executed systemd or restarted journald" >&2
    exit 1
fi
# N = min(10, max_timeout - 1): 8 gives 7, 11 gives 10.
printf '8\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
run_unattended >/dev/null
grep -qx 'RuntimeWatchdogSec=7s' "$WATCHDOG_DROPIN"
printf '11\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
run_unattended >/dev/null
grep -qx 'RuntimeWatchdogSec=10s' "$WATCHDOG_DROPIN"
# A zero maximum means no positive kernel limit is advertised: remove any
# VesselStack drop-in without setting a new timeout. Without active sysfs state,
# the installer reports the conservative skip.
printf '0\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
: > "$FAKE_BIN/systemctl.log"
zero_output=$(run_unattended 2>&1 >/dev/null)
grep -q 'kernel did not report a positive maximum timeout' <<<"$zero_output"
if grep -q 'too short\|assuming 10 seconds' <<<"$zero_output"; then
    echo "A zero watchdog maximum produced an incorrect timeout warning" >&2
    exit 1
fi
test ! -e "$WATCHDOG_DROPIN"
grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log"
# An active watchdog outside VesselStack with no VesselStack drop-in is left alone.
: > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
printf 'active\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
: > "$FAKE_BIN/systemctl.log"
outside_output=$(run_unattended 2>&1 >/dev/null)
grep -q 'kernel watchdog is active and has no positive maximum timeout' <<<"$outside_output"
test ! -e "$WATCHDOG_DROPIN"
rm -f -- "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
printf '11\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
run_unattended >/dev/null
grep -qx 'RuntimeWatchdogSec=10s' "$WATCHDOG_DROPIN"
# A maximum that leaves fewer than 5 seconds skips the watchdog with a warning and removes the drop-in.
printf '5\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
: > "$FAKE_BIN/systemctl.log"
warn_output=$(run_unattended 2>&1 >/dev/null)
grep -q 'too short to use safely' <<<"$warn_output"
test ! -e "$WATCHDOG_DROPIN"
grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log"
# An unreadable maximum assumes 10 seconds and warns.
rm -f -- "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout"
warn_output=$(run_unattended 2>&1 >/dev/null)
grep -q 'could not read the hardware watchdog' <<<"$warn_output"
grep -qx 'RuntimeWatchdogSec=10s' "$WATCHDOG_DROPIN"
# watchdog.service active, or enabled: our drop-in is removed (systemd re-executed) and the installer warns.
for owner_env in FAKE_WATCHDOG_SERVICE_ACTIVE=1 FAKE_WATCHDOG_SERVICE_ENABLED=1; do
    run_unattended >/dev/null
    test -e "$WATCHDOG_DROPIN"
    : > "$FAKE_BIN/systemctl.log"
    warn_output=$(run_unattended "$owner_env" 2>&1 >/dev/null)
    grep -q 'watchdog.service is installed and active or enabled' <<<"$warn_output"
    test ! -e "$WATCHDOG_DROPIN"
    grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log"
done
# Device gone: the drop-in is removed and systemd re-executed. VESSELSTACK_WATCHDOG=false also removes it.
run_unattended >/dev/null
test -e "$WATCHDOG_DROPIN"
rm -f -- "$SYSTEM_ROOT/dev/watchdog"
: > "$FAKE_BIN/systemctl.log"
run_unattended >/dev/null
test ! -e "$WATCHDOG_DROPIN"
grep -qx 'daemon-reexec' "$FAKE_BIN/systemctl.log"
: > "$SYSTEM_ROOT/dev/watchdog"
run_unattended >/dev/null
test -e "$WATCHDOG_DROPIN"
printf 'VESSELSTACK_WATCHDOG="false"\n' >> "$UNATTENDED_CONFIG"
run_unattended >/dev/null
test ! -e "$WATCHDOG_DROPIN"
# VESSELSTACK_JOURNAL_MAX_USE=off removes VesselStack's journald drop-in and restarts journald once.
test -e "$JOURNAL_DROPIN"
printf 'VESSELSTACK_JOURNAL_MAX_USE="off"\n' >> "$UNATTENDED_CONFIG"
: > "$FAKE_BIN/systemctl.log"
run_unattended >/dev/null
test ! -e "$JOURNAL_DROPIN"
grep -qx 'restart systemd-journald' "$FAKE_BIN/systemctl.log"
# A drop-in that cannot be written is an error, not "unchanged".
printf 'VESSELSTACK_JOURNAL_MAX_USE="64M"\n' >> "$UNATTENDED_CONFIG"
rm -rf -- "$SYSTEM_ROOT/etc/systemd/journald.conf.d"
: > "$SYSTEM_ROOT/etc/systemd/journald.conf.d"   # a file where the directory belongs: nothing can be written
rc=0
run_unattended >/dev/null 2>&1 || rc=$?
test "$rc" -ne 0
rm -f -- "$SYSTEM_ROOT/etc/systemd/journald.conf.d"
run_unattended >/dev/null
test -e "$JOURNAL_DROPIN"
# Back to schedule off: the timer is removed again.
printf 'VESSELSTACK_BACKUP_SCHEDULE="off"\n' >> "$UNATTENDED_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$UNATTENDED_CONFIG" >/dev/null
test ! -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
rm -f -- "$SYSTEM_ROOT/dev/watchdog"
# Restore the default installed state for the checks below.
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
check_agent_write_off
# An unfinished restore blocks the installer; a finished one (committed, rolled back) does not, and the
# restore's own run identifies itself with the journal's id.
PENDING_DIR="$SYSTEM_ROOT/var/lib/vesselstack/restore/current"
install -d -m 0700 "$PENDING_DIR"
cp "$REPO_ROOT/scripts/lib/restore_journal.py" "$PENDING_DIR/restore_journal.py"
set_pending_phase() {
    python3 -I "$PENDING_DIR/restore_journal.py" set "$PENDING_DIR" format=1 id=pending123 "phase=$1"
}
run_pending_install() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$@" "$REPO_ROOT/install.sh" --config "$CONFIG"
}
set_pending_phase starting
ctl_inode=$(stat -c %i "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl")
if run_pending_install > "$TEST_ROOT/pending.out" 2> "$TEST_ROOT/pending.err"; then
    echo "The installer ran while a restore was unfinished" >&2
    exit 1
fi
grep -q 'A restore did not finish (phase: starting)' "$TEST_ROOT/pending.err"
test -z "$(cat "$TEST_ROOT/pending.out")"
test "$(stat -c %i "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl")" = "$ctl_inode"
for finished in committed rolled-back; do
    set_pending_phase "$finished"
    run_pending_install >/dev/null
done
set_pending_phase starting
run_pending_install VESSELSTACK_RESTORE_ID=pending123 >/dev/null
if run_pending_install VESSELSTACK_RESTORE_ID=other >/dev/null 2>&1; then
    echo "The installer accepted another restore's id" >&2
    exit 1
fi
# A journal whose state cannot be read (a repeated key) gets the manual procedure, like vesselstackctl prints.
printf 'phase=starting\nphase=starting\n' > "$PENDING_DIR/state"
if run_pending_install > "$TEST_ROOT/pending.out" 2> "$TEST_ROOT/pending.err"; then
    echo "The installer ran with an unreadable restore journal" >&2
    exit 1
fi
grep -q 'To resolve this by hand:' "$TEST_ROOT/pending.err"
grep -q "sudo mv -T $PENDING_DIR $PENDING_DIR.manual-" "$TEST_ROOT/pending.err"
grep -q 'finish with: sudo vesselstackctl doctor' "$TEST_ROOT/pending.err"
rm -rf -- "${PENDING_DIR:?}"
test ! -e "$APP_ROOT/config/displays-bridge.env"
test ! -e "$APP_ROOT/config/displays.json"
test ! -e "$APP_ROOT/displays/.venv"
test -s "$APP_ROOT/control-panel/app.py"
test -s "$APP_ROOT/common/vesselstack_auth.py"
test -s "$APP_ROOT/common/qrcodegen.py"
test -s "$APP_ROOT/installer/common/vesselstack_authctl.py"
test "$(stat -c '%a' "$APP_ROOT/common/vesselstack_auth.py")" = 644
test -s "$APP_ROOT/installer/install.sh"
test -s "$APP_ROOT/displays/displayctl.py"
test -s "$APP_ROOT/displays/mqtt_auth.py"
test -s "$APP_ROOT/installer/displays/mqtt_auth.py"
test ! -e "$APP_ROOT/displays/__pycache__"
grep -q '^acl_file /mosquitto/auth/acl$' "$APP_ROOT/config/mosquitto/mosquitto.conf"
grep -q '^password_file /mosquitto/auth/passwords$' "$APP_ROOT/config/mosquitto/mosquitto.conf"
grep -q 'config/mosquitto-auth:/mosquitto/auth:ro' "$APP_ROOT/compose.yml"
grep -q 'config/mosquitto:/mosquitto/config:ro' "$APP_ROOT/compose.yml"
# The new configuration lives in a root-owned directory mount; the legacy
# single-file path is never written (old containers keep using it).
test "$(stat -c '%a:%u:%g' "$APP_ROOT/config/mosquitto")" = 755:0:0
test "$(stat -c '%a:%u:%g' "$APP_ROOT/config/mosquitto/mosquitto.conf")" = 644:0:0
test ! -e "$APP_ROOT/config/mosquitto.conf"
grep -q '^DISPLAYS_ENABLE=false$' "$APP_ROOT/config/vesselstack.env"
grep -q '^DISPLAYS_BRIDGE_MQTT_USERNAME=vesselstack-bridge$' "$APP_ROOT/config/vesselstack.env"
test -s "$APP_ROOT/config/grafana/dashboards/system-health.json"
test -s "$DATA_ROOT/homeassistant/blueprints/automation/vesselstack/low-battery.yaml"
grep -qx 'cffi==2.0.0' "$APP_ROOT/config/homeassistant-dependencies/overrides.txt"
test ! -e "$DATA_ROOT/homeassistant/vesselstack-dashboard.example.yaml"
test -s "$APP_ROOT/ha-setup/hasetup.py" && test -s "$APP_ROOT/ha-setup/readings.json"
test "$(stat -c '%u:%a' "$APP_ROOT/ha-setup")" = 0:755
test ! -e "$DATA_ROOT/homeassistant/vesselstack"
# The data root is root-owned (service group, 0750); only leaf mount roots belong to
# the accounts that write them.
test "$(stat -c '%u:%a' "$DATA_ROOT")" = "0:750"
test "$(stat -c '%u:%g' "$DATA_ROOT/influxdb")" = "1000:1000"
test "$(stat -c '%u:%g' "$DATA_ROOT/grafana")" = "472:0"
test "$(stat -c '%u:%g:%a' "$DATA_ROOT/prometheus")" = "65534:65534:750"
grep -q '^PROMETHEUS_RETENTION=30d$' "$APP_ROOT/config/vesselstack.env" || grep -q '^PROMETHEUS_RETENTION="30d"$' "$APP_ROOT/config/vesselstack.env"
# Code, venv and generated facts are not writable by the service user; the
# service user may write only under the state directory in the data tree.
test "$(stat -c '%u' "$APP_ROOT/boat-chat")" = 0
test "$(stat -c '%u' "$APP_ROOT/boat-chat/.venv")" = 0
test "$(stat -c '%u:%a' "$APP_ROOT/boat-chat/boat_facts.json")" = "0:640"
test -z "$(find "$APP_ROOT/boat-chat" -not -type l \( -perm -g=w -o -perm -o=w \) -print -quit)"
test -d "$DATA_ROOT/boat-chat"
grep -qx 'ProtectSystem=strict' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
grep -qx "ReadWritePaths=$DATA_ROOT/boat-chat" "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
grep -qx "Environment=BOAT_CHAT_STATE_DIR=$DATA_ROOT/boat-chat" "$SYSTEM_ROOT/etc/systemd/system/vesselstack-telemetry-indexer.service"
grep -q 'Test Vessel Boat Chat' "$APP_ROOT/boat-chat/static/index.html"
grep -q '^INFLUXDB_HISTORY_BUCKET=signalk_1m$' "$APP_ROOT/config/vesselstack.env"
grep -q '^TELEGRAM_ENABLE=false$' "$APP_ROOT/config/vesselstack.env"
grep -q '^TELEMETRY_INDEXER_ENABLE=true$' "$APP_ROOT/config/boat-chat.env"
if grep -R 'GENERATE' "$APP_ROOT/config"; then
    echo "Rendered configuration contains an ungenerated secret" >&2
    exit 1
fi
test "$(stat -c '%a' "$APP_ROOT/config/vesselstack.env")" = 600
test "$(stat -c '%a' "$APP_ROOT/config/control-panel.env")" = 600
grep -Eq '^CONTROL_PANEL_TOKEN=[a-f0-9]{64}$' "$APP_ROOT/config/control-panel.env"
grep -Eq '^BOAT_CHAT_ACCESS_TOKEN=[a-f0-9]{64}$' "$APP_ROOT/config/boat-chat.env"
grep -q '^VESSELSTACK_DATA_BIND_ADDRESS=127.0.0.1$' "$APP_ROOT/config/vesselstack.env"
grep -q '^HOMEASSISTANT_BIND_ADDRESS=0.0.0.0$' "$APP_ROOT/config/vesselstack.env"
test ! -e "$DATA_ROOT/homeassistant/configuration.yaml"
grep -qx "Environment=BOAT_CHAT_ENV=$DATA_ROOT/boat-chat/boat-chat.env" "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
grep -qx "$(<"$REPO_ROOT/VERSION")" "$APP_ROOT/config/installed-version"

access_token_before=$(sed -n 's/^BOAT_CHAT_ACCESS_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")
panel_token_before=$(sed -n 's/^CONTROL_PANEL_TOKEN=//p' "$APP_ROOT/config/control-panel.env")
sed -i '/^BOAT_CHAT_PROVIDER=/d' "$APP_ROOT/config/boat-chat.env"
printf '%s\n' 'BOAT_CHAT_PROVIDER=ollama' 'OPENAI_API_KEY=preserve-test-secret' \
    >> "$APP_ROOT/config/boat-chat.env"
# A loopback BOAT_CHAT_HOST (`vesselstackctl lan local`) survives a re-render from the
# installed configuration, which never carries that key.
sed -i 's/^BOAT_CHAT_HOST=.*/BOAT_CHAT_HOST=127.0.0.1/' "$APP_ROOT/config/boat-chat.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$APP_ROOT/installer/install.sh" \
    --config "$APP_ROOT/config/vesselstack.env" >/dev/null
grep -qx 'BOAT_CHAT_PROVIDER=ollama' "$APP_ROOT/config/boat-chat.env"
grep -qx 'BOAT_CHAT_HOST=127.0.0.1' "$APP_ROOT/config/boat-chat.env"
grep -qx 'OPENAI_API_KEY=preserve-test-secret' "$APP_ROOT/config/boat-chat.env"
test "$(sed -n 's/^CONTROL_PANEL_TOKEN=//p' "$APP_ROOT/config/control-panel.env")" = \
    "$panel_token_before"
test "$(sed -n 's/^BOAT_CHAT_ACCESS_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")" = \
    "$access_token_before"

# Every generated secret survives a re-render from the ORIGINAL example-style
# config (which still says GENERATE): InfluxDB/Grafana/MQTT ignore changed
# credentials after first start, so regenerating would desynchronise them.
secret_keys=(INFLUXDB_PASSWORD INFLUXDB_TOKEN GRAFANA_ADMIN_PASSWORD MQTT_PASSWORD)
declare -A pw_before=()
for key in "${secret_keys[@]}"; do
    pw_before[$key]=$(sed -n "s/^${key}=//p" "$APP_ROOT/config/vesselstack.env")
    [[ "${pw_before[$key]}" =~ ^[a-f0-9]{64}$ ]] || { echo "$key was not generated" >&2; exit 1; }
done
influx_token_chat_before=$(sed -n 's/^INFLUXDB_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")
settings_token_before=$(sed -n 's/^BOAT_CHAT_SETTINGS_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
for key in "${secret_keys[@]}"; do
    test "$(sed -n "s/^${key}=//p" "$APP_ROOT/config/vesselstack.env")" = "${pw_before[$key]}"
done
# A configuration that really sets BOAT_CHAT_HOST (here the wizard-style original) does apply it.
grep -qx 'BOAT_CHAT_HOST=0.0.0.0' "$APP_ROOT/config/boat-chat.env"
test "$(sed -n 's/^INFLUXDB_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")" = "$influx_token_chat_before"
test "$(sed -n 's/^BOAT_CHAT_SETTINGS_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")" = "$settings_token_before"
test "$(sed -n 's/^BOAT_CHAT_ACCESS_TOKEN=//p' "$APP_ROOT/config/boat-chat.env")" = "$access_token_before"
test "$(sed -n 's/^CONTROL_PANEL_TOKEN=//p' "$APP_ROOT/config/control-panel.env")" = "$panel_token_before"
if grep -R 'GENERATE' "$APP_ROOT/config"; then
    echo "Re-render produced an ungenerated secret" >&2
    exit 1
fi

# One unrelated bad line in boat-chat.env and an `export` token line must not rotate either Boat Chat token or
# sign any device out; a mode line with a space before `=` must not sign devices out again at every install.
CHAT_ENV=$APP_ROOT/config/boat-chat.env
chat_token() { sed -nE "s/^(export )?$1=//p" "$CHAT_ENV" | tail -n 1; }
boat_devices() { # add: signs one device into each store; count: prints both numbers
    python3 -I -c 'import sys
sys.path.insert(0, sys.argv[1])
from common import vesselstack_auth as auth
stores = (auth.AuthStore(sys.argv[2] + "/config/" + auth.STORE_NAME),
          auth.AuthStore(sys.argv[3] + "/boat-chat/" + auth.CHAT_STORE_NAME, min_passphrase=8, expose_role=True))
for store in stores:
    if sys.argv[4] == "add":
        store.create_device("Fictional phone", True)
if sys.argv[4] == "count":
    print(*(len(store.list_devices()) for store in stores))' "$REPO_ROOT" "$APP_ROOT" "$DATA_ROOT" "$1"
    # Boat Chat's account owns its sign-in files; the ones just written as root are handed to it.
    find "$DATA_ROOT/boat-chat" -maxdepth 1 -name '*auth*' -exec chown --reference="$DATA_ROOT/boat-chat" {} +
}
reinstall() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
}
sed -i 's/^BOAT_CHAT_ACCESS_TOKEN=/export BOAT_CHAT_ACCESS_TOKEN=/' "$CHAT_ENV"
echo 'MY_NOTE=two words' >> "$CHAT_ENV"
boat_devices add
devices_before=$(boat_devices count)
for _ in 1 2; do
    reinstall
    test "$(chat_token BOAT_CHAT_ACCESS_TOKEN)" = "$access_token_before" || { echo "Boat Chat access token rotated" >&2; exit 1; }
    test "$(chat_token BOAT_CHAT_SETTINGS_TOKEN)" = "$settings_token_before" || { echo "Boat Chat settings token rotated" >&2; exit 1; }
    test "$(boat_devices count)" = "$devices_before" || { echo "a reinstall signed devices out" >&2; exit 1; }
done
# The three installed env files, saved here and put back after the two cases below.
env_files=("$APP_ROOT/config/vesselstack.env" "$APP_ROOT/config/control-panel.env" "$CHAT_ENV")
for file in "${env_files[@]}"; do cp "$file" "$TEST_ROOT/${file##*/}.before"; done
restore_env_files() { for file in "${env_files[@]}"; do cat "$TEST_ROOT/${file##*/}.before" > "$file"; done; }
# Only a strict boat signs devices out for an unreadable mode line, so this case runs on one.
sed -i 's/^VESSELSTACK_ACCESS_MODE=.*/VESSELSTACK_ACCESS_MODE=strict/' "${env_files[@]}"
reinstall
grep -qx 'VESSELSTACK_ACCESS_MODE=strict' "$CHAT_ENV"
echo 'VESSELSTACK_ACCESS_MODE =easy' >> "$CHAT_ENV"
reinstall
boat_devices add
devices_before=$(boat_devices count)
reinstall
test "$(boat_devices count)" = "$devices_before" || { echo "the second reinstall signed devices out" >&2; exit 1; }
if grep -q '^VESSELSTACK_ACCESS_MODE =' "$CHAT_ENV"; then echo "spaced mode line was kept" >&2; exit 1; fi
restore_env_files
# Boat Chat's address, port and provider: systemd ignores `export` lines, so each comes out as one plain line.
# The installed configuration names none of them, so the lines in boat-chat.env decide.
chat_case() { # KEY EXPECTED_LINE INPUT_LINE...: two installs from the installed configuration
    local key=$1 expected=$2 run
    shift 2
    restore_env_files
    sed -i -E "/^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*=/d" "$CHAT_ENV"
    [ $# -eq 0 ] || printf '%s\n' "$@" >> "$CHAT_ENV"
    for run in 1 2; do
        env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
            "$APP_ROOT/installer/install.sh" --config "$APP_ROOT/config/vesselstack.env" \
            >/dev/null 2>"$TEST_ROOT/chat-case-$run.err" \
            || { cat "$TEST_ROOT/chat-case-$run.err" >&2; echo "install failed for: $*" >&2; exit 1; }
        if [ "$(grep -cE "^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*=" "$CHAT_ENV")" != 1 ] \
            || ! grep -qx "$expected" "$CHAT_ENV"; then
            echo "run $run, wanted only $expected from: $*" >&2
            grep "$key" "$CHAT_ENV" >&2 || true
            exit 1
        fi
    done
}
# The first run of the last case, which had to say that Boat Chat is now loopback-only.
loopback_warned() {
    grep -q "BOAT_CHAT_HOST in $CHAT_ENV .*only on the boat computer.*sudo vesselstackctl lan dashboards" \
        "$TEST_ROOT/chat-case-1.err" || { echo "no loopback message" >&2; exit 1; }
}
loopback=BOAT_CHAT_HOST=127.0.0.1
chat_case BOAT_CHAT_HOST "$loopback" 'export BOAT_CHAT_HOST=127.0.0.1'
chat_case BOAT_CHAT_HOST "$loopback" 'export BOAT_CHAT_HOST="127.0.0.1"'
chat_case BOAT_CHAT_HOST "$loopback" "  export BOAT_CHAT_HOST='127.0.0.1'"
chat_case BOAT_CHAT_HOST "$loopback" '  BOAT_CHAT_HOST=127.0.0.1'
# systemd read the plain line, the owner may have meant the `export` one. When they differ and either address is
# loopback, Boat Chat stays on the boat computer; otherwise the plain line, which the service used, is kept.
conflict_warned() {
    grep -q "$CHAT_ENV holds two different addresses.*only on the boat computer.*sudo vesselstackctl lan dashboards.*MQTT.*lan dashboards --dry-run" \
        "$TEST_ROOT/chat-case-1.err" || { echo "no two-addresses message" >&2; cat "$TEST_ROOT/chat-case-1.err" >&2; exit 1; }
}
silent() {
    if grep -q BOAT_CHAT_HOST "$TEST_ROOT/chat-case-1.err"; then cat "$TEST_ROOT/chat-case-1.err" >&2; exit 1; fi
}
for pair in 'BOAT_CHAT_HOST=0.0.0.0|export BOAT_CHAT_HOST=127.0.0.1' \
    'BOAT_CHAT_HOST=127.0.0.1|export BOAT_CHAT_HOST=0.0.0.0' \
    'BOAT_CHAT_HOST =127.0.0.1|export BOAT_CHAT_HOST=0.0.0.0' \
    'BOAT_CHAT_HOST=127.0.0.2|export BOAT_CHAT_HOST=0.0.0.0'; do
    chat_case BOAT_CHAT_HOST "$loopback" "${pair%|*}" "${pair#*|}"
    conflict_warned
done
chat_case BOAT_CHAT_HOST "$loopback" 'BOAT_CHAT_HOST=192.0.2.45' 'export BOAT_CHAT_HOST=boat.local'
loopback_warned
chat_case BOAT_CHAT_HOST "$loopback" 'BOAT_CHAT_HOST=boat.local' 'export BOAT_CHAT_HOST=0.0.0.0'
loopback_warned
chat_case BOAT_CHAT_HOST BOAT_CHAT_HOST=192.0.2.45 'BOAT_CHAT_HOST=192.0.2.45' 'export BOAT_CHAT_HOST=0.0.0.0'
silent
chat_case BOAT_CHAT_HOST BOAT_CHAT_HOST=0.0.0.0 'export BOAT_CHAT_HOST=127.0.0.1' 'BOAT_CHAT_HOST=0.0.0.0'
silent
chat_case BOAT_CHAT_HOST BOAT_CHAT_HOST=127.0.0.2 'BOAT_CHAT_HOST=127.0.0.2'
silent
# systemd accepts a space before `=`.
chat_case BOAT_CHAT_HOST BOAT_CHAT_HOST=0.0.0.0 'BOAT_CHAT_HOST =0.0.0.0'
silent
for bad in 'BOAT_CHAT_HOST =boat.local' 'BOAT_CHAT_HOST="0.0.0.0' 'export BOAT_CHAT_HOST=boat.local'; do
    chat_case BOAT_CHAT_HOST "$loopback" "$bad"
    loopback_warned
done
chat_case BOAT_CHAT_HOST "BOAT_CHAT_HOST=''" 'export BOAT_CHAT_HOST='
chat_case BOAT_CHAT_HOST BOAT_CHAT_HOST=0.0.0.0
chat_case BOAT_CHAT_PORT BOAT_CHAT_PORT=8799 'export BOAT_CHAT_PORT="8799"'
chat_case BOAT_CHAT_PORT BOAT_CHAT_PORT=8765 'BOAT_CHAT_PORT=nope'
grep -q "BOAT_CHAT_PORT in $CHAT_ENV could not be used" "$TEST_ROOT/chat-case-1.err"
chat_case BOAT_CHAT_PROVIDER BOAT_CHAT_PROVIDER=ollama '  export BOAT_CHAT_PROVIDER=ollama'
chat_case BOAT_CHAT_PROVIDER BOAT_CHAT_PROVIDER=local 'BOAT_CHAT_PROVIDER="ollama'
grep -q "BOAT_CHAT_PROVIDER in $CHAT_ENV could not be used" "$TEST_ROOT/chat-case-1.err"
# A value the configuration gives wins over every spelling in the file.
restore_env_files
echo 'export BOAT_CHAT_HOST =0.0.0.0' >> "$CHAT_ENV"
cp "$APP_ROOT/config/vesselstack.env" "$TEST_ROOT/chat-given.env"
echo "$loopback" >> "$TEST_ROOT/chat-given.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$APP_ROOT/installer/install.sh" --config "$TEST_ROOT/chat-given.env" >/dev/null
test "$(grep -E 'BOAT_CHAT_HOST[[:space:]]*=' "$CHAT_ENV")" = "$loopback" \
    || { echo "the configured Boat Chat address did not win" >&2; exit 1; }
restore_env_files
# A boat-chat.env saved with Windows line endings keeps its address, port, provider and tokens.
sed -i -E '/^BOAT_CHAT_(HOST|PORT|PROVIDER)=/d' "$CHAT_ENV"
printf '%s\n' BOAT_CHAT_HOST=192.0.2.45 BOAT_CHAT_PORT=8799 BOAT_CHAT_PROVIDER=ollama >> "$CHAT_ENV"
token_before=$(grep '^BOAT_CHAT_ACCESS_TOKEN=' "$CHAT_ENV")
sed -i 's/$/\r/' "$CHAT_ENV"
for _ in 1 2; do
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        "$APP_ROOT/installer/install.sh" --config "$APP_ROOT/config/vesselstack.env" >/dev/null
    for line in BOAT_CHAT_HOST=192.0.2.45 BOAT_CHAT_PORT=8799 BOAT_CHAT_PROVIDER=ollama "$token_before"; do
        grep -qx "$line" "$CHAT_ENV" || { echo "CRLF boat-chat.env lost ${line%%=*}" >&2; exit 1; }
    done
done
restore_env_files
# A configuration without VESSELSTACK_DATA is named as such.
grep -v '^VESSELSTACK_DATA=' "$CONFIG" > "$TEST_ROOT/no-data.env"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$TEST_ROOT/no-data.env" >/dev/null 2>"$TEST_ROOT/no-data.err"; then
    echo "a configuration without VESSELSTACK_DATA was accepted" >&2; exit 1
fi
grep -qx 'Required setting is empty: VESSELSTACK_DATA' "$TEST_ROOT/no-data.err" \
    || { cat "$TEST_ROOT/no-data.err" >&2; exit 1; }
# A boat-chat.env that is not UTF-8 stops the installer with a message that names it.
cp "$CHAT_ENV" "$TEST_ROOT/boat-chat.env.saved"
printf 'MY_NOTE=caf\351\n' >> "$CHAT_ENV"
if reinstall 2>"$TEST_ROOT/utf8.err"; then echo "a non-UTF-8 boat-chat.env was accepted" >&2; exit 1; fi
grep -q "$CHAT_ENV is not UTF-8" "$TEST_ROOT/utf8.err"
if grep -q Traceback "$TEST_ROOT/utf8.err"; then cat "$TEST_ROOT/utf8.err" >&2; exit 1; fi
cat "$TEST_ROOT/boat-chat.env.saved" > "$CHAT_ENV"
sed -i '/^MY_NOTE=/d; /^export BOAT_CHAT_ACCESS_TOKEN=/d' "$CHAT_ENV"

# Boat Chat's memory index: built by the installer (nothing else builds it), as the
# service user with a minimal environment, idempotent, and a failure is loud but never
# aborts the installation.
memory_db="$DATA_ROOT/boat-chat/memory/boat_memory.sqlite"
index_chunks() {
    /usr/bin/python3 -c 'import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute("select count(*) from chunks").fetchone()[0])' "$1"
}
test -s "$memory_db"
[ "$(index_chunks "$memory_db")" -gt 0 ] || { echo "Fresh install did not build the memory index" >&2; exit 1; }
# The same run creates the owner data file, before anything opens the database above.
test -s "$DATA_ROOT/boat-chat/data/boat_owner.sqlite"
test -e "$DATA_ROOT/boat-chat/data/boat_owner.created"
grep -q -- "^-u $SVC_USER -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/nonexistent PYTHONDONTWRITEBYTECODE=1 BOAT_CHAT_STATE_DIR=$DATA_ROOT/boat-chat BOAT_CHAT_ENV=$DATA_ROOT/boat-chat/boat-chat.env $APP_ROOT/boat-chat/.venv/bin/python $APP_ROOT/boat-chat/memory_index.py ensure\$" "$TEST_ROOT/runuser.log"
# Idempotent: nothing changed, nothing rebuilt (and nothing printed as a warning).
rerun_output=$(env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" 2>&1)
grep -q 'memory index: unchanged' <<<"$rerun_output"
if grep -q 'WARN: the Boat Chat memory index' <<<"$rerun_output"; then
    echo "Idempotent re-run warned about the memory index" >&2
    exit 1
fi
# An existing install without an index (the upgrade case) gets one.
rm -f -- "$memory_db" "$memory_db-wal" "$memory_db-shm"
rerun_output=$(env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" 2>&1)
grep -q 'memory index: rebuilt' <<<"$rerun_output"
[ "$(index_chunks "$memory_db")" -gt 0 ]
# Failure path: no interpreter in the venv. The install still succeeds, prints the
# WARN with the exact manual command, and leaves the index absent for doctor to report.
rm -f -- "$memory_db" "$memory_db-wal" "$memory_db-shm"
env PATH="$FAKE_BIN:$PATH" FAKE_VENV_NO_PYTHON=1 VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null 2>"$TEST_ROOT/index-fail.stderr"
grep -q 'WARN: the Boat Chat memory index could not be built' "$TEST_ROOT/index-fail.stderr"
grep -q 'WARN: build it manually with: sudo vesselstackctl reindex' "$TEST_ROOT/index-fail.stderr"
test ! -e "$memory_db"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
[ "$(index_chunks "$memory_db")" -gt 0 ]

# Retention: empty by default (no implicit change to existing buckets), validated.
grep -q "^INFLUXDB_RAW_RETENTION=''\?$" "$APP_ROOT/config/vesselstack.env"
BAD_RETENTION_CONFIG="$TEST_ROOT/bad-retention.env"
cp "$CONFIG" "$BAD_RETENTION_CONFIG"
printf '\nINFLUXDB_RAW_RETENTION="1y"\n' >> "$BAD_RETENTION_CONFIG"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$BAD_RETENTION_CONFIG" --dry-run >/dev/null 2>&1; then
    echo "Preflight accepted an invalid INFLUXDB_RAW_RETENTION" >&2
    exit 1
fi

# Home Assistant bind address: validated, and a loopback value makes the installer manage one
# delimited http block (created with the stock configuration on a fresh data directory);
# the default value removes it again without touching anything else in the file.
BAD_HA_CONFIG="$TEST_ROOT/bad-ha.env"
cp "$CONFIG" "$BAD_HA_CONFIG"
printf '\nHOMEASSISTANT_BIND_ADDRESS="lan"\n' >> "$BAD_HA_CONFIG"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$BAD_HA_CONFIG" --dry-run >/dev/null 2>&1; then
    echo "Preflight accepted an invalid HOMEASSISTANT_BIND_ADDRESS" >&2
    exit 1
fi
HA_LOCAL_CONFIG="$TEST_ROOT/ha-local.env"
cp "$CONFIG" "$HA_LOCAL_CONFIG"
printf '\nHOMEASSISTANT_BIND_ADDRESS="127.0.0.1"\n' >> "$HA_LOCAL_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$HA_LOCAL_CONFIG" >/dev/null
grep -q '^HOMEASSISTANT_BIND_ADDRESS=127.0.0.1$' "$APP_ROOT/config/vesselstack.env"
HA_YAML="$DATA_ROOT/homeassistant/configuration.yaml"
grep -qx '  server_host: 127.0.0.1' "$HA_YAML"
test "$(grep -c '^http:' "$HA_YAML")" -eq 1
printf 'logger:\n  default: warning\n' >> "$HA_YAML"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$HA_LOCAL_CONFIG" >/dev/null
test "$(grep -c '^http:' "$HA_YAML")" -eq 1
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null
grep -q '^HOMEASSISTANT_BIND_ADDRESS=0.0.0.0$' "$APP_ROOT/config/vesselstack.env"
if grep -q 'VESSELSTACK\|server_host' "$HA_YAML"; then echo "unexpected content in $HA_YAML" >&2; exit 1; fi
grep -qx 'logger:' "$HA_YAML"
grep -qx 'default_config:' "$HA_YAML"

# Legacy runtime state that cannot be migrated (new path already exists) is moved
# into a root-only quarantine outside the code tree, never left in place and
# never deleted.
install -d "$DATA_ROOT/boat-chat/memory" "$DATA_ROOT/boat-chat/data" \
    "$APP_ROOT/boat-chat/memory" "$APP_ROOT/boat-chat/data"
printf 'current\n' > "$DATA_ROOT/boat-chat/memory/current.txt"
printf 'current\n' > "$DATA_ROOT/boat-chat/data/current.txt"
printf 'OPENAI_API_KEY=current\n' > "$DATA_ROOT/boat-chat/boat-chat.env"
printf 'legacy-memory\n' > "$APP_ROOT/boat-chat/memory/legacy.txt"
printf 'legacy-data\n' > "$APP_ROOT/boat-chat/data/legacy.txt"
printf 'OPENAI_API_KEY=legacy-secret\n' > "$APP_ROOT/boat-chat/boat-chat.env"
chmod 0666 "$APP_ROOT/boat-chat/boat-chat.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null 2>"$TEST_ROOT/quarantine.stderr"
grep -q 'moved legacy' "$TEST_ROOT/quarantine.stderr"
test ! -e "$APP_ROOT/boat-chat/memory"
test ! -e "$APP_ROOT/boat-chat/data"
test ! -e "$APP_ROOT/boat-chat/boat-chat.env"
QUARANTINE_ROOT="$SYSTEM_ROOT/var/lib/vesselstack/quarantine"
quarantine=$(find "$QUARANTINE_ROOT" -maxdepth 1 -type d -name 'boat-chat-legacy-*' | head -n 1)
test -n "$quarantine"
test "$(stat -c '%u:%a' "$QUARANTINE_ROOT")" = "0:700"
test "$(stat -c '%u:%a' "$quarantine")" = "0:700"
# Never inside the service-writable data tree.
test -z "$(find "$DATA_ROOT" -maxdepth 1 -name 'boat-chat-legacy-*' -print -quit)"
grep -qx 'legacy-memory' "$quarantine/memory/legacy.txt"
grep -qx 'legacy-data' "$quarantine/data/legacy.txt"
grep -qx 'OPENAI_API_KEY=legacy-secret' "$quarantine/boat-chat.env"
grep -qx 'current' "$DATA_ROOT/boat-chat/memory/current.txt"
test -z "$(find "$APP_ROOT/boat-chat" -not -type l \( -perm -g=w -o -perm -o=w \) -print -quit)"

# Non-root service user: ownership model, symlink refusal and quarantine relocation.
# Needs a real second account, so it only runs as root where useradd exists.
if [ "$(id -u)" -eq 0 ] && command -v useradd >/dev/null; then
    svc="$SVC_USER"
    svc_gid=$(id -g "$svc")
    APP2="$TEST_ROOT/opt2/vesselstack"
    DATA2="$TEST_ROOT/opt2/vesselstack-data"
    CONFIG2="$TEST_ROOT/service-user.env"
    VICTIM="$TEST_ROOT/victim"
    install -d -m 0755 "$TEST_ROOT/opt2"
    sed -e "s|^VESSELSTACK_USER=.*|VESSELSTACK_USER=\"$svc\"|" \
        -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$APP2\"|" \
        -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$DATA2\"|" "$CONFIG" > "$CONFIG2"
    # shellcheck disable=SC2120  # Optional extra installer arguments.
    install_two() {
        env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
            "$REPO_ROOT/install.sh" --config "$CONFIG2" "$@"
    }
    # An upgrade from a release where the service user owned the data root and had
    # planted a symlink: root must refuse before chowning through it.
    install -d -m 0750 -o "$svc" -g "$svc" "$DATA2" "$VICTIM"
    chown root:root "$VICTIM"
    ln -s "$VICTIM" "$DATA2/grafana"
    chown -h "$svc:$svc" "$DATA2/grafana"
    if install_two >/dev/null 2>"$TEST_ROOT/symlink.stderr"; then
        echo "Installer followed a service-planted symlink" >&2
        exit 1
    fi
    grep -q 'is a symlink' "$TEST_ROOT/symlink.stderr"
    test "$(stat -c '%u:%g' "$VICTIM")" = "0:0"
    rm -f -- "$DATA2/grafana"
    install_two >/dev/null
    test "$(stat -c '%u:%g:%a' "$DATA2")" = "0:$svc_gid:750"
    test "$(stat -c '%u:%g' "$DATA2/influxdb")" = "1000:1000"
    test "$(stat -c '%u:%g' "$DATA2/grafana")" = "472:0"
    test "$(stat -c '%U' "$DATA2/boat-chat")" = "$svc"
    # The memory index is created by the service user, never by root, and root leaves no
    # root-owned SQLite side files behind in the service-writable state directory.
    test -s "$DATA2/boat-chat/memory/boat_memory.sqlite"
    test "$(stat -c '%U' "$DATA2/boat-chat/memory/boat_memory.sqlite")" = "$svc"
    test -z "$(find "$DATA2/boat-chat/memory" -not -user "$svc" -print -quit)"
    test "$(stat -c '%U:%a' "$DATA2/boat-chat/data/boat_owner.sqlite")" = "$svc:600"
    test -z "$(find "$DATA2/boat-chat/data" -name 'boat_owner*' -not -user "$svc" -print -quit)"
    grep -q -- "^-u $svc -- env -i " "$TEST_ROOT/runuser.log"
    test "$(stat -c '%u' "$DATA2/homeassistant")" = 0
    # Native SignalK keeps its service-user-owned state directory (not 1000:1000).
    NATIVE_BIN="$TEST_ROOT/native-bin"
    install -d "$NATIVE_BIN"
    printf '#!/bin/bash\necho 22\n' > "$NATIVE_BIN/node"
    printf '#!/bin/bash\nexit 0\n' > "$NATIVE_BIN/npm"
    chmod +x "$NATIVE_BIN/node" "$NATIVE_BIN/npm"
    sed -e 's|^SIGNALK_MODE=.*|SIGNALK_MODE="native"|' "$CONFIG2" > "$TEST_ROOT/native.env"
    env PATH="$NATIVE_BIN:$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        "$REPO_ROOT/install.sh" --config "$TEST_ROOT/native.env" >/dev/null
    test "$(stat -c '%U:%a' "$DATA2/signalk")" = "$svc:750"
    # The service user can write its state directory but cannot create, rename or
    # replace anything directly under the data root.
    runuser -u "$svc" -- touch "$DATA2/boat-chat/state-write-test"
    if runuser -u "$svc" -- touch "$DATA2/planted" 2>/dev/null; then
        echo "Service user can create entries in the data root" >&2
        exit 1
    fi
    if runuser -u "$svc" -- mv "$DATA2/boat-chat" "$DATA2/boat-chat.moved" 2>/dev/null; then
        echo "Service user can rename a managed data entry" >&2
        exit 1
    fi
    # A managed intermediate directory that is not root-owned is refused, not followed.
    chown "$svc:$svc" "$DATA2/homeassistant"
    if install_two >/dev/null 2>"$TEST_ROOT/owner.stderr"; then
        echo "Installer wrote through a service-owned intermediate directory" >&2
        exit 1
    fi
    grep -q 'must be owned by root' "$TEST_ROOT/owner.stderr"
    chown root:root "$DATA2/homeassistant"
    # Quarantine directories created in the data tree by earlier builds move out of it.
    install -d -m 0700 "$DATA2/boat-chat-legacy-earlier.ABC123"
    printf 'old\n' > "$DATA2/boat-chat-legacy-earlier.ABC123/file"
    # A dangling symlink planted at a migration destination is never followed.
    install -d "$APP2/boat-chat/memory"
    printf 'legacy\n' > "$APP2/boat-chat/memory/legacy.txt"
    ln -s "$TEST_ROOT/not-created" "$DATA2/boat-chat/memory"
    install_two >/dev/null 2>"$TEST_ROOT/relocate.stderr"
    test ! -e "$DATA2/boat-chat-legacy-earlier.ABC123"
    test -f "$QUARANTINE_ROOT/boat-chat-legacy-earlier.ABC123/file"
    test ! -e "$TEST_ROOT/not-created"
    test ! -e "$APP2/boat-chat/memory"
    grep -q 'moved legacy' "$TEST_ROOT/relocate.stderr"
    # A symlinked quarantine root is refused.
    rm -rf -- "$QUARANTINE_ROOT"
    ln -s "$VICTIM" "$QUARANTINE_ROOT"
    install -d "$APP2/boat-chat/memory"
    if install_two >/dev/null 2>&1; then
        echo "Installer accepted a symlinked quarantine root" >&2
        exit 1
    fi
    rm -f -- "$QUARANTINE_ROOT"
fi

# A render-only re-run keeps the broker's ACL and passwords in sync without
# touching the broker-writable data directory.
AUTH_DIR="$APP_ROOT/config/mosquitto-auth"
rm -rf "$AUTH_DIR"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$APP_ROOT/installer/install.sh" \
    --config "$APP_ROOT/config/vesselstack.env" >/dev/null
test -s "$AUTH_DIR/acl"
test -s "$AUTH_DIR/passwords"
grep -qx 'user homeassistant' "$AUTH_DIR/acl"
test "$(stat -c '%a:%u:%g' "$AUTH_DIR")" = 750:0:1883
test "$(stat -c '%a:%u:%g' "$AUTH_DIR/acl")" = 600:1883:1883
test "$(stat -c '%a:%u:%g' "$AUTH_DIR/passwords")" = 600:1883:1883
test ! -e "$DATA_ROOT/mosquitto"
# Preflight (--dry-run) must not create or change any MQTT access files.
acl_before=$(sha256sum "$AUTH_DIR/acl")
log_before=$(wc -l < "$FAKE_BIN/docker.log")
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$APP_ROOT/installer/install.sh" --dry-run \
    --config "$APP_ROOT/config/vesselstack.env" >/dev/null
test "$(sha256sum "$AUTH_DIR/acl")" = "$acl_before"
if tail -n +"$((log_before + 1))" "$FAKE_BIN/docker.log" | grep -Eq '^(run|pull|kill|image (pull|load)|compose (up|pull))'; then
    echo 'Preflight ran or pulled a container or signalled the broker' >&2
    exit 1
fi
test ! -e "$APP_ROOT/config/displays.secrets.json"

# Opt in: seeded instruments-only displays.json, bridge environment file, venv and
# an enabled unit; an existing displays.json is never overwritten.
ON_APP="$TEST_ROOT/on/opt/vesselstack"
ON_DATA="$TEST_ROOT/on/opt/vesselstack-data"
ON_CONFIG="$TEST_ROOT/displays-on.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$ON_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$ON_DATA\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/on-backups\"|" "$CONFIG" > "$ON_CONFIG"
printf 'DISPLAYS_ENABLE="true"\nDISPLAYS_SIGNALK_TOKEN="to\\"k\\\\en"\nDISPLAYS_HA_TOKEN="ha\\"t\\\\ok"\n' >> "$ON_CONFIG"
: > "$FAKE_BIN/systemctl.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$ON_CONFIG" >/dev/null
grep -qx 'enable vesselstack-displays-bridge.service' "$FAKE_BIN/systemctl.log"
# A render-only run restarts an already running bridge so it reads the new environment.
grep -qx 'try-restart vesselstack-displays-bridge.service' "$FAKE_BIN/systemctl.log"
if grep -q 'disable --now vesselstack-displays-bridge.service' "$FAKE_BIN/systemctl.log"; then
    echo "Displays bridge was disabled with DISPLAYS_ENABLE=true" >&2
    exit 1
fi
DJSON="$ON_APP/config/displays.json"
test -s "$DJSON"
test "$(stat -c '%a' "$DJSON")" = 644
test "$(jq -c '.displays' "$DJSON")" = '{}'
test "$(jq '.instruments | length' "$DJSON")" -eq 4
jq -e '.instruments.depth | .convert == "none" and .unit == "m"' "$DJSON" >/dev/null
python3 "$REPO_ROOT/displays/displayctl.py" validate "$DJSON" >/dev/null
test ! -e "$ON_APP/config/mosquitto-auth/acl" || ! grep -q 'vsdisp-' "$ON_APP/config/mosquitto-auth/acl"
BENV="$ON_APP/config/displays-bridge.env"
test "$(stat -c '%a:%u:%g' "$BENV")" = 600:0:0
grep -qx "DISPLAYS_CONFIG=\"$ON_APP/config/displays.json\"" "$BENV"
grep -qx 'SIGNALK_URL="http://127.0.0.1:3000"' "$BENV"
grep -qx 'MQTT_HOST="127.0.0.1"' "$BENV"
grep -qx 'MQTT_PORT="1883"' "$BENV"
grep -qx 'DISPLAYS_BRIDGE_MQTT_USERNAME="vesselstack-bridge"' "$BENV"
grep -qx 'DISPLAYS_SIGNALK_TOKEN="to\\"k\\\\en"' "$BENV"
grep -qx 'DISPLAYS_HA_TOKEN="ha\\"t\\\\ok"' "$BENV"
grep -qx 'HOME_ASSISTANT_URL="http://127.0.0.1:8123"' "$BENV"
bridge_secret=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["bridge"]["mqtt_password"])' \
    "$ON_APP/config/displays.secrets.json")
grep -qx "DISPLAYS_BRIDGE_MQTT_PASSWORD=\"$bridge_secret\"" "$BENV"
grep -q 'displays/requirements.txt' "$ON_APP/displays/.venv/pip.log"
grep -q -- '--require-hashes' "$ON_APP/displays/.venv/pip.log"
test -s "$ON_APP/displays/bridge.py"
test ! -e "$ON_APP/installer/displays/.venv"
if grep -q 'DISPLAYS_BRIDGE_MQTT_PASSWORD\|'"$bridge_secret" "$ON_APP/config/vesselstack.env"; then
    echo "Bridge MQTT password leaked into vesselstack.env" >&2
    exit 1
fi
# Re-run: the operator's displays.json (and its mode fix-up) survives; the
# password is stable; turning displays off removes the secret-bearing env file.
jq '.mqtt_host = "boat.local"' "$DJSON" > "$TEST_ROOT/edited.json"
cp "$TEST_ROOT/edited.json" "$DJSON"
chmod 0600 "$DJSON"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$ON_APP/installer/install.sh" --config "$ON_APP/config/vesselstack.env" >/dev/null
test "$(jq -r '.mqtt_host' "$DJSON")" = boat.local
test "$(stat -c '%a' "$DJSON")" = 644
grep -qx "DISPLAYS_BRIDGE_MQTT_PASSWORD=\"$bridge_secret\"" "$BENV"
sed -i 's/^DISPLAYS_ENABLE=.*/DISPLAYS_ENABLE=false/' "$ON_APP/config/vesselstack.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$ON_APP/installer/install.sh" --config "$ON_APP/config/vesselstack.env" >/dev/null
test ! -e "$BENV"
test "$(jq -r '.mqtt_host' "$DJSON")" = boat.local
# A control character in a display token passes the settings format (a raw tab inside
# double quotes; a raw line break cannot be quoted) and is then refused by the
# installer's token check, by name and without echoing the value, before anything changes.
tree_digest() {
    (cd "$1" && { find . -print0 | sort -z | xargs -0 stat -c '%n %a %u:%g'; \
        find . -type f -print0 | sort -z | xargs -0 sha256sum; } | sha256sum)
}
for key in DISPLAYS_SIGNALK_TOKEN DISPLAYS_HA_TOKEN; do
    cfg="$TEST_ROOT/ctl-$key.env"
    grep -v "^$key=" "$ON_CONFIG" > "$cfg"
    printf '%s="bad\ttoken"\n' "$key" >> "$cfg"
    python3 -I "$REPO_ROOT/common/env_file.py" check "$cfg" >/dev/null
    before=$(tree_digest "$ON_APP")
    if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_NONINTERACTIVE=1 \
        "$REPO_ROOT/install.sh" --config "$cfg" --dry-run </dev/null >"$TEST_ROOT/ctl.out" 2>&1; then
        echo "Preflight accepted $key containing a control character" >&2
        exit 1
    fi
    grep -qx "$key must not contain line breaks or control characters" "$TEST_ROOT/ctl.out" \
        || { echo "$key: not refused by the control-character check" >&2; cat "$TEST_ROOT/ctl.out" >&2; exit 1; }
    if grep -q 'The settings file was not read' "$TEST_ROOT/ctl.out" || grep -q 'bad' "$TEST_ROOT/ctl.out"; then
        echo "$key: wrong refusal or the value was printed" >&2
        exit 1
    fi
    [ "$before" = "$(tree_digest "$ON_APP")" ] || { echo "$key: the refused run changed the installation" >&2; exit 1; }
done

# --- The service user must be able to run the bridge ------------------------------
# install.sh runs under umask 077 and as root; the bridge runs unprivileged. The
# environment and the copied sources must stay root-owned yet world-readable, even
# when the source checkout itself is private and when an earlier release left a
# 0700 environment behind.
assert_bridge_tree_readable() {
    local app=$1 venv=$1/displays/.venv
    test "$(stat -c '%a:%u:%g' "$venv")" = 755:0:0
    test -z "$(find "$venv" ! -perm -o=r)"
    test -z "$(find "$venv" -type d ! -perm -o=x)"
    test -z "$(find "$venv/bin" -type f ! -perm -o=x)"
    test -z "$(find "$app/displays" ! -perm -o=r)"
    test -z "$(find "$app/displays" -type d ! -perm -o=x)"
    test -r "$app/displays/boards/registry.json"
    test "$(find "$app/displays" ! -user root | wc -l)" -eq 0
}
assert_bridge_tree_readable "$ON_APP"
PRIVATE_SRC="$TEST_ROOT/private-src"
install -d -m 0755 "$PRIVATE_SRC"
tar -C "$REPO_ROOT" --exclude=.git --exclude=generated --exclude='__pycache__' -cf - . \
    | tar --no-same-owner -C "$PRIVATE_SRC" -xf -
chmod -R go-rwx "$PRIVATE_SRC"
P_APP="$TEST_ROOT/p/opt/vesselstack"
P_CONFIG="$TEST_ROOT/p.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$P_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$TEST_ROOT/p/opt/vesselstack-data\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/p-backups\"|" "$CONFIG" > "$P_CONFIG"
printf 'DISPLAYS_ENABLE="true"\n' >> "$P_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$PRIVATE_SRC/install.sh" --config "$P_CONFIG" >/dev/null
assert_bridge_tree_readable "$P_APP"
# A venv an earlier release left 0700/0600 is repaired by the next run.
chmod -R go-rwx "$P_APP/displays/.venv" "$P_APP/displays"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$PRIVATE_SRC/install.sh" --config "$P_CONFIG" >/dev/null
assert_bridge_tree_readable "$P_APP"
# The Boat Chat environment is root-owned (install.sh chowns it root:root); the service user only reads it.
test "$(stat -c '%u' "$P_APP/boat-chat/.venv")" = 0
# Unreachable PyPI aborts before anything is rendered, with a clear message.
OFF_APP="$TEST_ROOT/o/opt/vesselstack"
OFF_CONFIG="$TEST_ROOT/o.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$OFF_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$TEST_ROOT/o/opt/vesselstack-data\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/o-backups\"|" "$CONFIG" > "$OFF_CONFIG"
printf 'DISPLAYS_ENABLE="true"\n' >> "$OFF_CONFIG"
if env FAKE_PIP_FAIL=displays PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$OFF_CONFIG" >"$TEST_ROOT/offline.out" 2>&1; then
    echo "install.sh succeeded although pip failed" >&2
    exit 1
fi
grep -q 'Could not install the displays bridge dependencies' "$TEST_ROOT/offline.out"
test ! -e "$OFF_APP/compose.yml"
test ! -e "$OFF_APP/config/vesselstack.env"
test ! -e "$OFF_APP/config/mosquitto-auth"
test ! -e "$OFF_APP/boat-chat"

# --- Failure atomicity, preflight and the Mosquitto configuration path ---------
X_APP="$TEST_ROOT/x/opt/vesselstack"
X_DATA="$TEST_ROOT/x/opt/vesselstack-data"
X_CONFIG="$TEST_ROOT/x.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$X_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$X_DATA\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/x-backups\"|" "$CONFIG" > "$X_CONFIG"
printf 'DISPLAYS_ENABLE="true"\n' >> "$X_CONFIG"
# A release-0.3.0 style install left a single-file mosquitto.conf behind.
install -d -m 0755 "$X_APP/config"
printf 'legacy-marker\n' > "$X_APP/config/mosquitto.conf"
chmod 0640 "$X_APP/config/mosquitto.conf"
xinstall() { env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$@"; }
xinstall "$REPO_ROOT/install.sh" --config "$X_CONFIG" >/dev/null
grep -qx legacy-marker "$X_APP/config/mosquitto.conf"
test "$(stat -c '%a' "$X_APP/config/mosquitto.conf")" = 640
grep -q '^acl_file ' "$X_APP/config/mosquitto/mosquitto.conf"
XENV="$X_APP/config/vesselstack.env"

expect_unchanged_failure() { # LABEL COMMAND... : must fail and leave the install tree untouched
    local label=$1 before after
    shift
    before=$(tree_digest "$X_APP")
    if "$@" >"$TEST_ROOT/failure.out" 2>&1; then
        echo "$label: expected a failure" >&2
        cat "$TEST_ROOT/failure.out" >&2
        exit 1
    fi
    after=$(tree_digest "$X_APP")
    [ "$before" = "$after" ] || { echo "$label: the failed run changed the installation" >&2; exit 1; }
}

# 1. An administrator password that mosquitto_passwd would store differently is
# refused up front, by a dry run and by a real run, with nothing changed.
BADPW="$TEST_ROOT/badpw.env"
cp "$XENV" "$BADPW"
printf 'MQTT_PASSWORD="bad:password"\n' >> "$BADPW"
expect_unchanged_failure "dry-run with ':' password" xinstall "$X_APP/installer/install.sh" --config "$BADPW" --dry-run
grep -q "MQTT_PASSWORD" "$TEST_ROOT/failure.out"
expect_unchanged_failure "real run with ':' password" xinstall "$X_APP/installer/install.sh" --config "$BADPW"
printf '\nMQTT_PASSWORD=" padded"\n' >> "$BADPW"
expect_unchanged_failure "dry-run with padded password" xinstall "$X_APP/installer/install.sh" --config "$BADPW" --dry-run

# 1b. A value that breaks the settings-file grammar (a backslash before $ inside double
# quotes) is refused by the early strict-grammar check (common/env_file.py) in a dry run
# and a real run BEFORE anything changes: the installed env files stay byte-identical,
# no temp file is left behind, and the message names only the key, never the value.
BADVAL="$TEST_ROOT/badval.env"
cp "$XENV" "$BADVAL"
cat >> "$BADVAL" <<'CFG'
HOME_ASSISTANT_TOKEN="it's \$SECRET"
CFG
env_before=$(sha256sum "$XENV" "$X_APP/config/boat-chat.env" "$X_APP/config/control-panel.env")
expect_unchanged_failure "dry-run with malformed env value" xinstall "$X_APP/installer/install.sh" --config "$BADVAL" --dry-run
grep -q "HOME_ASSISTANT_TOKEN" "$TEST_ROOT/failure.out" || { echo "grammar refusal: key not named" >&2; exit 1; }
grep -q 'The settings file was not read' "$TEST_ROOT/failure.out" || { echo "grammar refusal: not refused by the settings-format check" >&2; exit 1; }
grep -q '4. Configure the vessel' "$TEST_ROOT/failure.out" || { echo "grammar refusal: no README pointer" >&2; exit 1; }
if grep -q 'SECRET' "$TEST_ROOT/failure.out"; then echo "the refusal printed the value" >&2; exit 1; fi
expect_unchanged_failure "real run with malformed env value" xinstall "$X_APP/installer/install.sh" --config "$BADVAL"
grep -q "HOME_ASSISTANT_TOKEN" "$TEST_ROOT/failure.out" || { echo "grammar refusal (real run): key not named" >&2; exit 1; }
test "$env_before" = "$(sha256sum "$XENV" "$X_APP/config/boat-chat.env" "$X_APP/config/control-panel.env")" || { echo "grammar refusal: env files changed" >&2; exit 1; }
test -z "$(find "$X_APP/config" -maxdepth 1 -name '.*.env.*' -print -quit)" || { echo "grammar refusal: temp env file left behind" >&2; exit 1; }
# 1b, second case. A value the grammar accepts but the env writers cannot hold safely (a
# single quote together with a double quote) reaches env_values_preflight and is refused
# there, by a dry run and a real run, with nothing changed and the value never printed.
UNSAFEVAL="$TEST_ROOT/unsafeval.env"
cp "$XENV" "$UNSAFEVAL"
cat >> "$UNSAFEVAL" <<'CFG'
BOAT_TYPE="Example's \"Placeholderhull\""
CFG
env_before=$(sha256sum "$XENV" "$X_APP/config/boat-chat.env" "$X_APP/config/control-panel.env")
expect_unchanged_failure "dry-run with unsafe env value" xinstall "$X_APP/installer/install.sh" --config "$UNSAFEVAL" --dry-run
grep -q "BOAT_TYPE" "$TEST_ROOT/failure.out" || { echo "unsafe-value refusal: key not named" >&2; exit 1; }
grep -q 'Refusing to continue: the settings above cannot be written safely' "$TEST_ROOT/failure.out" || { echo "unsafe-value refusal: not refused by the env-value preflight" >&2; exit 1; }
grep -q '4. Configure the vessel' "$TEST_ROOT/failure.out" || { echo "unsafe-value refusal: no README pointer" >&2; exit 1; }
if grep -q 'Placeholderhull' "$TEST_ROOT/failure.out"; then echo "the unsafe-value refusal printed the value" >&2; exit 1; fi
expect_unchanged_failure "real run with unsafe env value" xinstall "$X_APP/installer/install.sh" --config "$UNSAFEVAL"
grep -q "BOAT_TYPE" "$TEST_ROOT/failure.out" || { echo "unsafe-value refusal (real run): key not named" >&2; exit 1; }
grep -q 'Refusing to continue: the settings above cannot be written safely' "$TEST_ROOT/failure.out" || { echo "unsafe-value refusal (real run): not refused by the env-value preflight" >&2; exit 1; }
if grep -q 'Placeholderhull' "$TEST_ROOT/failure.out"; then echo "the unsafe-value refusal (real run) printed the value" >&2; exit 1; fi
test "$env_before" = "$(sha256sum "$XENV" "$X_APP/config/boat-chat.env" "$X_APP/config/control-panel.env")" || { echo "unsafe-value refusal: env files changed" >&2; exit 1; }
test -z "$(find "$X_APP/config" -maxdepth 1 -name '.*.env.*' -print -quit)" || { echo "unsafe-value refusal: temp env file left behind" >&2; exit 1; }
# A safe value with an apostrophe still passes the dry run.
GOODVAL="$TEST_ROOT/goodval.env"
cp "$XENV" "$GOODVAL"
cat >> "$GOODVAL" <<'CFG'
HOME_ASSISTANT_TOKEN="it's fine"
CFG
xinstall "$X_APP/installer/install.sh" --config "$GOODVAL" --dry-run > "$TEST_ROOT/goodval.out"
grep -q 'Preflight passed' "$TEST_ROOT/goodval.out"

# 1b-bis. Legacy BOAT_UNITS=nautical (offered by older wizards, unchecked before 0.5.7) is read as
# metric: the dry run prints one note and changes nothing; a real run persists metric. Any other
# unsupported value is refused before anything changes, with a message naming the file and fix.
NAUTICAL="$TEST_ROOT/nautical.env"
grep -v '^BOAT_UNITS=' "$XENV" > "$NAUTICAL"
printf 'BOAT_UNITS=nautical\n' >> "$NAUTICAL"
env_before=$(sha256sum "$XENV")
xinstall "$X_APP/installer/install.sh" --config "$NAUTICAL" --dry-run >"$TEST_ROOT/nautical.out" 2>&1
grep -q 'Preflight passed' "$TEST_ROOT/nautical.out"
test "$(grep -c 'BOAT_UNITS=nautical is no longer a separate option; using metric (knots and nautical miles are kept)' "$TEST_ROOT/nautical.out")" -eq 1
test "$env_before" = "$(sha256sum "$XENV")"
IMPERIAL="$TEST_ROOT/imperial.env"
grep -v '^BOAT_UNITS=' "$XENV" > "$IMPERIAL"
printf 'BOAT_UNITS=imperial\n' >> "$IMPERIAL"
expect_unchanged_failure "dry-run with unsupported units" xinstall "$X_APP/installer/install.sh" --config "$IMPERIAL" --dry-run
grep -qF "Refusing to continue: BOAT_UNITS=imperial in $IMPERIAL is not supported." "$TEST_ROOT/failure.out"
grep -qF "To fix: set it to us_customary or metric, for example: sudo sed -i 's/^BOAT_UNITS=.*/BOAT_UNITS=metric/' $IMPERIAL" "$TEST_ROOT/failure.out"
expect_unchanged_failure "real run with unsupported units" xinstall "$X_APP/installer/install.sh" --config "$IMPERIAL"
grep -q 'BOAT_UNITS=imperial' "$TEST_ROOT/failure.out"
xinstall "$X_APP/installer/install.sh" --config "$NAUTICAL" >/dev/null 2>&1
grep -q "^BOAT_UNITS=metric$" "$XENV"
if grep -q nautical "$XENV"; then echo "the installed config still says nautical" >&2; exit 1; fi

# 1b-ter. Interactive fixes (VESSELSTACK_PROMPT_ANSWERS is the test hook for the terminal):
# an unsupported units value or an unsafe saved value is fixed at the prompt, a copy of the
# previous file is kept (root-only), and the installer restarts with the same arguments.
# Cancel, end of input and unattended runs change nothing; generated secrets are never offered.
ANS="$TEST_ROOT/answers"
xask() { # ANSWERS_FILE COMMAND... : run with the terminal replaced by the answers file
    local answers=$1
    shift
    env -u VESSELSTACK_NONINTERACTIVE VESSELSTACK_PROMPT_ANSWERS="$answers" PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$@"
}
fresh_config() { # NAME : a copy of the installed config; sets FRESH
    FRESH="$TEST_ROOT/$1.env"
    cp "$XENV" "$FRESH"
}
copies_of() { compgen -G "$1.before-fix-*" || true; }
inst="$X_APP/installer/install.sh"

# Units: [2] metric.
fresh_config fix-units
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
printf '2\n' > "$ANS"
xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1
grep -q 'Preflight passed' "$TEST_ROOT/fix.out"
grep -qF "BOAT_UNITS in $FRESH is \"imperial\", which is not supported." "$TEST_ROOT/fix.out"
grep -qF '[1] US customary (feet, °F, psi, US gallons)' "$TEST_ROOT/fix.out"
grep -qF '[2] Metric (metres, °C, kPa, litres)' "$TEST_ROOT/fix.out"
grep -qF '[c] Cancel (nothing is changed)' "$TEST_ROOT/fix.out"
grep -q "^Changed BOAT_UNITS in $FRESH (previous copy: $FRESH.before-fix-" "$TEST_ROOT/fix.out"
grep -qx 'BOAT_UNITS=metric' "$FRESH"
test "$(grep -c '^BOAT_UNITS=' "$FRESH")" -eq 1
test "$(copies_of "$FRESH" | wc -l)" -eq 1
fix_copy=$(copies_of "$FRESH")
test "$(stat -c '%a %u:%g' "$fix_copy")" = "600 0:0"
grep -qx 'BOAT_UNITS=imperial' "$fix_copy"
test "$(stat -c '%a' "$FRESH")" = "$(stat -c '%a' "$XENV")"
test -z "$(find "$TEST_ROOT" -maxdepth 1 -name '.*.fix.*' -print -quit)"
# A bad choice is asked again; [1] is US customary; the dry run changed nothing installed.
fresh_config fix-units1
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
printf 'x\n1\n' > "$ANS"
xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1
grep -q 'Please enter one of: 1, 2, or c to cancel.' "$TEST_ROOT/fix.out"
grep -qx 'BOAT_UNITS=us_customary' "$FRESH"
# Anything but exactly one listed token is a bad answer: "1 2" and "1 b" are asked again and
# never guess (a bad answer must not fall through to metric).
fresh_config fix-units-multi
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
printf '1 2\n1 b\n 2 1 \n1\n' > "$ANS"
xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1
test "$(grep -c 'Please enter one of: 1, 2, or c to cancel.' "$TEST_ROOT/fix.out")" -eq 3
grep -qx 'BOAT_UNITS=us_customary' "$FRESH"
fresh_config fix-units-multi-cancel
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
multi_before=$(sha256sum "$FRESH")
printf '1 2\nc\n' > "$ANS"
if xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "a multi-token answer was accepted" >&2
    exit 1
fi
grep -qF '[c] Cancel (nothing is changed)' "$TEST_ROOT/fix.out"
grep -qx 'Cancelled. Nothing was changed.' "$TEST_ROOT/fix.out"
test "$multi_before" = "$(sha256sum "$FRESH")"
test -z "$(copies_of "$FRESH")"

# A config in a folder other users can change is never edited, even when the answer is valid.
if [ "$(id -u)" -eq 0 ]; then
    open_dir="$TEST_ROOT/open-dir"
    mkdir -p "$open_dir"
    chmod 0777 "$open_dir"
    grep -v '^BOAT_UNITS=' "$XENV" > "$open_dir/vs.env"
    printf 'BOAT_UNITS=imperial\n' >> "$open_dir/vs.env"
    open_before=$(sha256sum "$open_dir/vs.env")
    printf '2\n' > "$ANS"
    if xask "$ANS" "$inst" --config "$open_dir/vs.env" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
        echo "a config in a world-writable folder was edited" >&2
        exit 1
    fi
    grep -qF "its folder (or a parent folder) is not root-owned, or can be changed by other users" "$TEST_ROOT/fix.out"
    grep -qF "Edit it by hand instead:" "$TEST_ROOT/fix.out"
    test "$open_before" = "$(sha256sum "$open_dir/vs.env")"
    test -z "$(copies_of "$open_dir/vs.env")"
fi

# Cancel and end of input leave the file byte-identical and print one clear line.
fresh_config fix-cancel
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
cancel_before=$(sha256sum "$FRESH")
for answers in 'c\n' 'C\n' ''; do
    # shellcheck disable=SC2059
    printf "$answers" > "$ANS"
    if xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
        echo "a cancelled prompt succeeded" >&2
        exit 1
    fi
    # The fixer really asked (not an earlier refusal that also fails the run).
    grep -qF "BOAT_UNITS in $FRESH is \"imperial\", which is not supported." "$TEST_ROOT/fix.out"
    grep -qF '[c] Cancel (nothing is changed)' "$TEST_ROOT/fix.out"
    grep -qx 'Cancelled. Nothing was changed.' "$TEST_ROOT/fix.out"
    test "$cancel_before" = "$(sha256sum "$FRESH")"
    test -z "$(copies_of "$FRESH")"
done

# Unsafe saved value: hidden re-entry, nothing printed, an unsafe replacement is refused.
# The saved value passes the settings-file grammar (common/env_file.py; \" is allowed inside
# double quotes) so the run reaches env_values_preflight, which offers the fix; a backslash
# before $ would be refused earlier by the grammar check with no fix offered (see 1b).
fresh_config fix-token
printf 'HOME_ASSISTANT_TOKEN="it'"'"'s \\"PLACEHOLDERSECRET\\""\n' >> "$FRESH"
# The retry is typed text, not file syntax: a single quote with \ and $ is still refused.
# shellcheck disable=SC2016  # literal $ in the typed answer
printf '1\nzqbad'"'"'\\$x\nnew-token-value\n' > "$ANS"
xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1
grep -q 'Preflight passed' "$TEST_ROOT/fix.out"
grep -qF 'HOME_ASSISTANT_TOKEN in' "$TEST_ROOT/fix.out"
grep -qF '[1] Enter a new value for HOME_ASSISTANT_TOKEN' "$TEST_ROOT/fix.out"
grep -q 'That value still cannot be written safely' "$TEST_ROOT/fix.out"
for secret in SECRET zqbad 'new-token-value'; do
    if grep -q "$secret" "$TEST_ROOT/fix.out"; then echo "the prompt printed a typed or saved value" >&2; exit 1; fi
done
grep -qx 'HOME_ASSISTANT_TOKEN=new-token-value' "$FRESH"
test "$(grep -c '^HOME_ASSISTANT_TOKEN=' "$FRESH")" -eq 1
test "$(copies_of "$FRESH" | wc -l)" -eq 1
grep -q 'SECRET' "$(copies_of "$FRESH")"
# A control character in a display token is fixed the same way, after a units fix in the same
# run (two restarts; the answers carry over).
fresh_config fix-two
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\nDISPLAYS_SIGNALK_TOKEN="a\tb"\n' >> "$FRESH"
printf '2\n1\nclean-token\n' > "$ANS"
xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1
grep -q 'Preflight passed' "$TEST_ROOT/fix.out"
grep -qx 'BOAT_UNITS=metric' "$FRESH"
grep -qx 'DISPLAYS_SIGNALK_TOKEN=clean-token' "$FRESH"
test "$(copies_of "$FRESH" | wc -l)" -eq 2

# Generated or preserved secrets are never offered for replacement (the service still
# holds the old one); the hard stop explains. Unattended runs behave exactly as before.
fresh_config fix-secret
# Grammar-valid (see fix-token), so the env-value preflight is what refuses it.
printf 'INFLUXDB_PASSWORD="it'"'"'s \\"x\\""\n' >> "$FRESH"
hardstop_before=$(sha256sum "$FRESH")
printf '1\nreplacement\n' > "$ANS"
if xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "a bad secret was accepted" >&2
    exit 1
fi
grep -q 'INFLUXDB_PASSWORD' "$TEST_ROOT/fix.out"
grep -q 'must be changed in that service first' "$TEST_ROOT/fix.out"
grep -q 'Nothing was changed' "$TEST_ROOT/fix.out"
if grep -q 'Enter a new value' "$TEST_ROOT/fix.out"; then echo "a secret was offered for replacement" >&2; exit 1; fi
test "$hardstop_before" = "$(sha256sum "$FRESH")"
test -z "$(copies_of "$FRESH")"

# A value that does not come from the file cannot be fixed by editing it: hard stop.
fresh_config fix-env
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf '2\n' > "$ANS"
if BOAT_UNITS=imperial xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "an unsupported environment value was accepted" >&2
    exit 1
fi
grep -qF "BOAT_UNITS=imperial in $FRESH is not supported." "$TEST_ROOT/fix.out"
test -z "$(copies_of "$FRESH")"

# A symbolic link is never rewritten; the round cap stops a restart loop.
fresh_config fix-link-target
grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
ln -s "$FRESH" "$TEST_ROOT/fix-link.env"
link_before=$(sha256sum "$FRESH")
printf '2\n' > "$ANS"
if xask "$ANS" "$inst" --config "$TEST_ROOT/fix-link.env" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "a symbolic-link config was rewritten" >&2
    exit 1
fi
grep -q 'it is not a regular file' "$TEST_ROOT/fix.out"
grep -q 'Edit it by hand instead' "$TEST_ROOT/fix.out"
test "$link_before" = "$(sha256sum "$FRESH")"
printf '2\n' > "$ANS"
if VESSELSTACK_REMEDIATION_ROUND=3 xask "$ANS" "$inst" --config "$FRESH" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "the restart cap did not stop the run" >&2
    exit 1
fi
grep -q 'Too many fixes in one run' "$TEST_ROOT/fix.out"
test "$link_before" = "$(sha256sum "$FRESH")"
test -z "$(copies_of "$FRESH")"

# Unattended, with and without a terminal that is not available: the old message, nothing asked.
printf '2\n' > "$ANS"
# The answers hook is ignored unless the file is private to this user: a group- or world-writable
# file or a symbolic link is never read.
chmod 0666 "$ANS"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_PROMPT_ANSWERS="$ANS" \
    "$inst" --config "$IMPERIAL" --dry-run >"$TEST_ROOT/fix.out" 2>&1 </dev/null; then
    echo "a world-writable answers file was honoured" >&2
    exit 1
fi
if grep -q 'Choice:' "$TEST_ROOT/fix.out"; then echo "a world-writable answers file was read" >&2; exit 1; fi
chmod 0600 "$ANS"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_PROMPT_ANSWERS="$ANS" \
    "$inst" --config "$IMPERIAL" --dry-run >"$TEST_ROOT/fix.out" 2>&1; then
    echo "an unattended run accepted an unsupported value" >&2
    exit 1
fi
grep -qF "BOAT_UNITS=imperial in $IMPERIAL is not supported." "$TEST_ROOT/fix.out"
grep -qF "To fix: set it to us_customary or metric" "$TEST_ROOT/fix.out"
if grep -q 'Choice:' "$TEST_ROOT/fix.out"; then echo "an unattended run asked a question" >&2; exit 1; fi
if env -u VESSELSTACK_NONINTERACTIVE PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    setsid "$inst" --config "$IMPERIAL" --dry-run </dev/null >"$TEST_ROOT/fix.out" 2>&1; then
    echo "a run without a terminal accepted an unsupported value" >&2
    exit 1
fi
grep -qF "BOAT_UNITS=imperial in $IMPERIAL is not supported." "$TEST_ROOT/fix.out"
test -z "$(copies_of "$IMPERIAL")"

# The real thing: a pseudo-terminal, answers typed on stdin of `script`.
if command -v script >/dev/null 2>&1 && command -v setsid >/dev/null 2>&1; then
    fresh_config fix-pty
    grep -v '^BOAT_UNITS=' "$XENV" > "$FRESH"
    printf 'BOAT_UNITS=imperial\n' >> "$FRESH"
    pty_cmd="env -u VESSELSTACK_NONINTERACTIVE PATH=$FAKE_BIN:$PATH VESSELSTACK_SYSTEM_ROOT=$SYSTEM_ROOT $inst --config $FRESH --dry-run"
    # Give the installer a moment to reach the prompt; the pty keeps early input queued anyway.
    { sleep 2; printf '2\n'; sleep 3; } | timeout 120 setsid script -qec "$pty_cmd" /dev/null >"$TEST_ROOT/pty.out" 2>&1 || true
    grep -q 'Preflight passed' "$TEST_ROOT/pty.out"
    grep -qx 'BOAT_UNITS=metric' "$FRESH"
    test "$(copies_of "$FRESH" | wc -l)" -eq 1
else
    echo "SKIP: pty smoke test (script or setsid not installed)"
fi
# Nothing above touched the installed tree or left temp files beside the configs.
test -z "$(find "$TEST_ROOT" -maxdepth 1 -name '.*.fix.*' -print -quit)"

# 1c. Stale env temp files (exact mktemp names) are removed by a real run; a dry run
# leaves them, and similarly named files are never touched.
for stale in .vesselstack.env.AbC123 .boat-chat.env.xYz789 .control-panel.env.000000 .access-env.vesselstack.env.a_b3d9z_; do : > "$X_APP/config/$stale"; done
for keep in .vesselstack.env.short .vesselstack.env.AbC1234 .other.env.AbC123 vesselstack.env.AbC123 .vesselstack.env.original .boat-chat.env.previous; do : > "$X_APP/config/$keep"; done
xinstall "$X_APP/installer/install.sh" --config "$XENV" --dry-run >/dev/null
test -e "$X_APP/config/.vesselstack.env.AbC123"
xinstall "$X_APP/installer/install.sh" --config "$XENV" >/dev/null
for stale in .vesselstack.env.AbC123 .boat-chat.env.xYz789 .control-panel.env.000000 .access-env.vesselstack.env.a_b3d9z_; do
    test ! -e "$X_APP/config/$stale" || { echo "stale temp $stale was not removed" >&2; exit 1; }
done
for keep in .vesselstack.env.short .vesselstack.env.AbC1234 .other.env.AbC123 vesselstack.env.AbC123 .vesselstack.env.original .boat-chat.env.previous; do
    test -e "$X_APP/config/$keep" || { echo "$keep should not have been removed" >&2; exit 1; }
    rm -f "$X_APP/config/$keep"
done

# 2. Bridge username colliding with the administrator account.
COLLIDE="$TEST_ROOT/collide.env"
cp "$XENV" "$COLLIDE"
printf 'DISPLAYS_BRIDGE_MQTT_USERNAME="homeassistant"\n' >> "$COLLIDE"
expect_unchanged_failure "dry-run with colliding bridge name" xinstall "$X_APP/installer/install.sh" --config "$COLLIDE" --dry-run
grep -q "more than one account" "$TEST_ROOT/failure.out"

# 3. An invalid displays.json (checked only when displays are enabled).
cp "$X_APP/config/displays.json" "$TEST_ROOT/displays.good"
printf '{not json\n' > "$X_APP/config/displays.json"
expect_unchanged_failure "dry-run with invalid displays.json" xinstall "$X_APP/installer/install.sh" --config "$XENV" --dry-run
grep -q "displays.json" "$TEST_ROOT/failure.out"
cp "$TEST_ROOT/displays.good" "$X_APP/config/displays.json"

# 4. Missing Mosquitto image: offline is a clear failure that never pulls; with
# a reachable registry the dry run only warns ("will be pulled") and still pulls nothing.
: > "$FAKE_BIN/docker.log"
expect_unchanged_failure "dry-run without the image, offline" \
    env FAKE_DOCKER_NO_IMAGE=1 PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$X_APP/installer/install.sh" --config "$XENV" --dry-run
grep -q 'docker pull eclipse-mosquitto:' "$TEST_ROOT/failure.out"
env FAKE_DOCKER_NO_IMAGE=1 FAKE_DOCKER_REGISTRY_OK=1 PATH="$FAKE_BIN:$PATH" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$X_APP/installer/install.sh" --config "$XENV" --dry-run \
    > "$TEST_ROOT/dry.out" 2> "$TEST_ROOT/dry.err"
grep -q 'Preflight passed' "$TEST_ROOT/dry.out"
grep -q 'will be pulled' "$TEST_ROOT/dry.err"
if grep -Eq '^(pull|run) ' "$FAKE_BIN/docker.log"; then
    echo "A dry run pulled or ran a container" >&2
    exit 1
fi
# A real run offline without the image fails before any file is touched.
expect_unchanged_failure "real run without the image, offline" \
    env FAKE_DOCKER_NO_IMAGE=1 PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$X_APP/installer/install.sh" --config "$XENV"

# 5. A hashing failure during the real run aborts before the new compose
# definition and Mosquitto configuration are installed.
printf '# previous-compose-marker\n' >> "$X_APP/compose.yml"
printf '# previous-conf-marker\n' >> "$X_APP/config/mosquitto/mosquitto.conf"
conf_before=$(sha256sum "$X_APP/config/mosquitto/mosquitto.conf" "$X_APP/compose.yml")
if env FAKE_DOCKER_FAIL_RUN=1 PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$X_APP/installer/install.sh" --config "$XENV" >"$TEST_ROOT/failure.out" 2>&1; then
    echo "A hashing failure did not abort the installer" >&2
    exit 1
fi
grep -q 'hashing MQTT passwords' "$TEST_ROOT/failure.out"
test "$conf_before" = "$(sha256sum "$X_APP/config/mosquitto/mosquitto.conf" "$X_APP/compose.yml")"
grep -q previous-compose-marker "$X_APP/compose.yml"
grep -q previous-conf-marker "$X_APP/config/mosquitto/mosquitto.conf"
# ...and the next healthy run repairs both.
xinstall "$X_APP/installer/install.sh" --config "$XENV" >/dev/null
if grep -q previous- "$X_APP/compose.yml" "$X_APP/config/mosquitto/mosquitto.conf"; then
    echo "A healthy run did not restore compose.yml and mosquitto.conf" >&2
    exit 1
fi

# 6. A symlinked config/mosquitto is refused before anything is written.
S_APP="$TEST_ROOT/s/opt/vesselstack"
S_CONFIG="$TEST_ROOT/s.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$S_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$TEST_ROOT/s/opt/vesselstack-data\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/s-backups\"|" "$CONFIG" > "$S_CONFIG"
install -d -m 0755 "$S_APP/config" "$TEST_ROOT/elsewhere"
ln -s "$TEST_ROOT/elsewhere" "$S_APP/config/mosquitto"
if xinstall "$REPO_ROOT/install.sh" --config "$S_CONFIG" >"$TEST_ROOT/symlink.out" 2>&1; then
    echo "install.sh accepted a symlinked config/mosquitto" >&2
    exit 1
fi
grep -q 'symbolic link' "$TEST_ROOT/symlink.out"
test -z "$(ls -A "$TEST_ROOT/elsewhere")"
test ! -e "$S_APP/compose.yml"

# 7. Render-only runs never recreate containers, but tell the operator when the
# running broker predates the new configuration; a current broker needs no notice.
OLD_MOUNTS="/mosquitto/config/mosquitto.conf=$X_APP/config/mosquitto.conf\n/mosquitto/data=$X_DATA/mosquitto\n"
NEW_MOUNTS="/mosquitto/config=$X_APP/config/mosquitto\n/mosquitto/data=$X_DATA/mosquitto\n/mosquitto/auth=$X_APP/config/mosquitto-auth\n"
: > "$FAKE_BIN/docker.log"
env FAKE_MOSQ_MOUNTS="$OLD_MOUNTS" PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$X_APP/installer/install.sh" --config "$XENV" > "$TEST_ROOT/render-old.out"
grep -q 'NOTICE: the running Mosquitto container' "$TEST_ROOT/render-old.out"
grep -q 'vesselstackctl start' "$TEST_ROOT/render-old.out"
env FAKE_MOSQ_MOUNTS="$NEW_MOUNTS" PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$X_APP/installer/install.sh" --config "$XENV" > "$TEST_ROOT/render-new.out"
if grep -q 'NOTICE: the running Mosquitto container' "$TEST_ROOT/render-new.out"; then
    echo "A current broker produced the upgrade notice" >&2
    exit 1
fi
if grep -Eq '^(compose (up|down|stop|restart|rm)|stop|rm|restart|kill -s KILL)' "$FAKE_BIN/docker.log"; then
    echo "A render-only run recreated or stopped a container" >&2
    exit 1
fi

# Docker-mode SignalK: the bind-mount source is created for the container user
# (uid/gid 1000 of the signalk-server image; the ordering before compose up is
# checked statically in test-distribution.sh), a root:root directory
# left by Docker is repaired, symlinks are refused and existing mode creates nothing.
# Ownership assertions need root.
APP3="$TEST_ROOT/opt3/vesselstack"
DATA3="$TEST_ROOT/opt3/vesselstack-data"
CONFIG3="$TEST_ROOT/signalk-docker.env"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$APP3\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$DATA3\"|" \
    -e 's|^SIGNALK_MODE=.*|SIGNALK_MODE="docker"|' "$CONFIG" > "$CONFIG3"
install_three() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        "$REPO_ROOT/install.sh" --config "$CONFIG3"
}
install_three >/dev/null
test -d "$DATA3/signalk"
test ! -e "$DATA_ROOT/signalk"
if [ "$(id -u)" -eq 0 ]; then
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "1000:1000:750"
    # Docker created the source as root:root on an earlier run: empty, repaired.
    chown 0:0 "$DATA3/signalk"
    chmod 0755 "$DATA3/signalk"
    repair_output=$(install_three)
    grep -q 'Repaired SignalK data directory ownership' <<<"$repair_output"
    test "$(stat -c '%u:%g' "$DATA3/signalk")" = "1000:1000"
    # A non-empty root-owned tree is repaired recursively, locked while it happens, and
    # keeps its original mode.
    install -d "$DATA3/signalk/plugin-config-data"
    printf '{}\n' > "$DATA3/signalk/plugin-config-data/a.json"
    chown -R 0:0 "$DATA3/signalk"
    chmod 0755 "$DATA3/signalk"
    repair_output=$(install_three)
    grep -q 'recursive' <<<"$repair_output"
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "1000:1000:755"
    test "$(stat -c '%u:%g' "$DATA3/signalk/plugin-config-data/a.json")" = "1000:1000"
    # Prometheus (nobody, 65534): same helper; an empty root-owned directory is repaired.
    test "$(stat -c '%u:%g:%a' "$DATA3/prometheus")" = "65534:65534:750"
    chown 0:0 "$DATA3/prometheus"
    repair_output=$(install_three)
    grep -q 'Repaired Prometheus data directory ownership' <<<"$repair_output"
    test "$(stat -c '%u:%g' "$DATA3/prometheus")" = "65534:65534"
    { cat "$CONFIG3"; printf 'PROMETHEUS_RETENTION="0"\n'; } > "$CONFIG3.bad"
    if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/install.sh" --config "$CONFIG3.bad" >/dev/null 2>&1; then
        echo 'PROMETHEUS_RETENTION=0 must be rejected' >&2; exit 1
    fi
    # Already correct: nothing is printed or changed.
    test -z "$(install_three | grep 'Repaired SignalK' || true)"
    sk_refused() {
        # $1 = expected stderr text. Nothing may change: owner, mode and contents.
        if install_three >/dev/null 2>"$TEST_ROOT/sk-inner.stderr"; then
            echo "Installer repaired a SignalK directory it must refuse ($1)" >&2
            exit 1
        fi
        grep -q "$1" "$TEST_ROOT/sk-inner.stderr"
    }
    sk_reset_root() { chown -R -h 0:0 "$DATA3/signalk"; chmod 0755 "$DATA3/signalk"; }
    # A symlink inside the tree is refused and nothing is rewritten.
    VICTIM3="$TEST_ROOT/victim3"
    install -d -m 0755 "$VICTIM3"
    ln -s "$VICTIM3" "$DATA3/signalk/escape"
    sk_reset_root
    sk_refused 'contains symlinks'
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "0:0:755"
    test "$(stat -c '%u:%g' "$VICTIM3")" = "0:0"
    test "$(stat -c '%u:%g' "$DATA3/signalk/plugin-config-data/a.json")" = "0:0"
    rm -f -- "$DATA3/signalk/escape"
    # A file with a second hard link (possibly to a file outside) is refused.
    VICTIM_FILE="$TEST_ROOT/victim3-file"
    printf 'x\n' > "$VICTIM_FILE"
    chown 0:0 "$VICTIM_FILE"
    ln "$VICTIM_FILE" "$DATA3/signalk/plugin-config-data/linked.json"
    sk_reset_root
    sk_refused 'more than one hard link'
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "0:0:755"
    test "$(stat -c '%u:%g' "$VICTIM_FILE")" = "0:0"
    rm -f -- "$DATA3/signalk/plugin-config-data/linked.json"
    # A special file (a FIFO) is refused.
    mkfifo "$DATA3/signalk/pipe"
    sk_reset_root
    sk_refused 'special files'
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "0:0:755"
    rm -f -- "$DATA3/signalk/pipe"
    # A populated directory owned by somebody else is not the known Docker state:
    # no change at all, with manual instructions.
    sk_reset_root
    chown -R 4242:4242 "$DATA3/signalk"
    sk_refused 'owned by 4242:4242'
    grep -q 'making no change' "$TEST_ROOT/sk-inner.stderr"
    grep -q "chown -R -h 1000:1000" "$TEST_ROOT/sk-inner.stderr"
    test "$(stat -c '%u:%g:%a' "$DATA3/signalk")" = "4242:4242:755"
    test "$(stat -c '%u:%g' "$DATA3/signalk/plugin-config-data/a.json")" = "4242:4242"
    chown -R 1000:1000 "$DATA3/signalk"
fi
# A symlink in place of the signalk directory itself is refused.
rm -rf -- "$DATA3/signalk"
ln -s "$TEST_ROOT" "$DATA3/signalk"
if install_three >/dev/null 2>"$TEST_ROOT/sk-link.stderr"; then
    echo "Installer followed a symlinked SignalK data directory" >&2
    exit 1
fi
grep -q 'is a symlink' "$TEST_ROOT/sk-link.stderr"
rm -f -- "$DATA3/signalk"

# Firewall off, install WITHOUT --start (the fake systemctl reports every unit enabled, as after an
# earlier firewall-on install): the units are still disabled and the rules removed, so they never come back at boot.
: > "$FAKE_BIN/firewall.log"
: > "$FAKE_BIN/systemctl.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" >/dev/null 2>"$TEST_ROOT/nostart-firewall.stderr"
for fw_unit in vesselstack-firewall.service vesselstack-firewall-early.service; do
    grep -qx "disable --now $fw_unit" "$FAKE_BIN/systemctl.log" || { echo "install without --start left $fw_unit enabled" >&2; exit 1; }
done
grep -q '^fake-iptables ' "$FAKE_BIN/firewall.log" || { echo 'install without --start did not run vesselstack-firewall remove' >&2; cat "$TEST_ROOT/nostart-firewall.stderr" >&2; exit 1; }
if grep -Eq '^(enable|restart) vesselstack-firewall' "$FAKE_BIN/systemctl.log"; then echo 'install enabled the disabled firewall' >&2; exit 1; fi

# A failing InfluxDB (its container, or its setup: the fake docker never reports it running) does not keep
# the rest of the boat dark: the services are started, the run fails and the installation stays unfinished.
for influx_fault in FAKE_INFLUX_UP_FAIL=1 INFLUXDB_READY_TIMEOUT=0; do
    : > "$FAKE_BIN/systemctl.log"
    if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$influx_fault" \
        "$REPO_ROOT/install.sh" --config "$CONFIG" --start >"$TEST_ROOT/influx.stdout" 2>"$TEST_ROOT/influx.stderr"; then
        echo "install --start succeeded although InfluxDB failed ($influx_fault)" >&2
        exit 1
    fi
    grep -q 'ERROR: InfluxDB did not start' "$TEST_ROOT/influx.stderr" || { cat "$TEST_ROOT/influx.stderr" >&2; exit 1; }
    for started_unit in vesselstack-chat.service vesselstack-control-panel.service; do
        grep -qx "restart $started_unit" "$FAKE_BIN/systemctl.log" || {
            echo "A failing InfluxDB kept $started_unit down ($influx_fault)" >&2; cat "$TEST_ROOT/influx.stderr" >&2; exit 1; }
    done
    test -f "$APP_ROOT/config/install-in-progress"
    if grep -q 'rendered successfully' "$TEST_ROOT/influx.stdout"; then echo 'a failed install reported success' >&2; exit 1; fi
done

# Installer --start honors persisted component exclusions. Influx bootstrap is
# skipped, and an excluded broker is neither force-recreated nor stamped.
printf '\nVESSELSTACK_DISABLED_COMPONENTS="influxdb,mosquitto"\n' >> "$CONFIG"
rm -f -- "$APP_ROOT/config/.mosquitto-conf.sha256"
: > "$FAKE_BIN/docker.log"
: > "$FAKE_BIN/firewall.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" --start >/dev/null 2>"$TEST_ROOT/start-firewall.stderr"
# The firewall is disabled, so the installer ran vesselstack-firewall remove with this test's settings file
# and the loader under the test system root: it reached the (stub) iptables calls for IPv4 and IPv6, and
# never fell back to the host's /opt/vesselstack settings.
grep -q '^fake-iptables ' "$FAKE_BIN/firewall.log" || { echo 'vesselstack-firewall remove did not run with the test settings' >&2; cat "$TEST_ROOT/start-firewall.stderr" >&2; exit 1; }
grep -q '^fake-ip6tables ' "$FAKE_BIN/firewall.log" || { echo 'vesselstack-firewall remove skipped IPv6' >&2; exit 1; }
if grep -E 'Cannot read /opt/vesselstack|Missing environment file: /opt/vesselstack' "$TEST_ROOT/start-firewall.stderr"; then
    echo 'vesselstack-firewall looked for the host settings during a test-root install' >&2
    exit 1
fi
if grep -Eq 'compose .* up -d .*influxdb|compose .* up -d influxdb|bootstrap-influx' "$FAKE_BIN/docker.log"; then
    echo 'excluded InfluxDB was started or bootstrapped' >&2
    exit 1
fi
if grep -Eq 'force-recreate mosquitto|compose .* up -d .*mosquitto' "$FAKE_BIN/docker.log"; then
    echo 'excluded Mosquitto was started or recreated' >&2
    exit 1
fi
test ! -e "$APP_ROOT/config/.mosquitto-conf.sha256"

# install.sh --start resolves a boot recovery that rolled back but could not start the stack, as
# `vesselstackctl start` does; an informational record (rolled-back) stays, and nothing is resolved while a
# restore journal is pending.
BR_DIR="$SYSTEM_ROOT/var/lib/vesselstack/restore"
install -d -m 0700 "$BR_DIR"
br_record() { printf 'journal_id=abc123\nresult=%s\nfinished=2026-01-01T00:00:00Z\nfinished_epoch=%s\n' "$1" "$(date +%s)" > "$BR_DIR/boot-recovery"; }
br_start() { env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$CONFIG" --start >/dev/null 2>"$TEST_ROOT/br-start.stderr" || { cat "$TEST_ROOT/br-start.stderr" >&2; exit 1; }; }
br_record rolled-back-not-started
br_start
test ! -e "$BR_DIR/boot-recovery" || { echo 'install --start kept a rolled-back-not-started boot recovery record' >&2; exit 1; }
br_record rolled-back
br_start
grep -q '^result=rolled-back$' "$BR_DIR/boot-recovery" || { echo 'install --start removed an informational boot recovery record' >&2; exit 1; }
br_record rolled-back-not-started
install -d -m 0700 "$BR_DIR/current"; : > "$BR_DIR/current/state"
VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" restore-boot-resolve
grep -q '^result=rolled-back-not-started$' "$BR_DIR/boot-recovery" || { echo 'the boot recovery record was resolved while a restore is pending' >&2; exit 1; }
rm -rf -- "$BR_DIR"

# Settings from the Heimdall era: a retired "heimdall" entry in the disabled list is dropped (not
# translated to homepage) instead of aborting, HEIMDALL_PORT becomes HOMEPAGE_PORT and no
# HEIMDALL_* key is written back.
LEGACY_CONFIG="$TEST_ROOT/legacy-heimdall.env"
cp "$CONFIG" "$LEGACY_CONFIG"
printf '\nVESSELSTACK_DISABLED_COMPONENTS="heimdall, grafana"\nHEIMDALL_PORT="8081"\nHEIMDALL_HTTPS_PORT="8443"\n' >> "$LEGACY_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$LEGACY_CONFIG" >/dev/null 2>"$TEST_ROOT/legacy.stderr"
grep -q "retired 'heimdall'" "$TEST_ROOT/legacy.stderr"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana$' "$APP_ROOT/config/vesselstack.env"
grep -q '^HOMEPAGE_PORT=8081$' "$APP_ROOT/config/vesselstack.env"
if grep -qi 'heimdall' "$APP_ROOT/config/vesselstack.env"; then
    echo "Installed settings still mention Heimdall" >&2
    exit 1
fi
# An explicit HOMEPAGE_PORT wins over a leftover HEIMDALL_PORT.
printf 'HOMEPAGE_PORT="8090"\n' >> "$LEGACY_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    "$REPO_ROOT/install.sh" --config "$LEGACY_CONFIG" >/dev/null 2>&1
grep -q '^HOMEPAGE_PORT=8090$' "$APP_ROOT/config/vesselstack.env"

# ---- Boat overview dashboard: the raw bucket name is validated, then substituted.
dashboard_json="$APP_ROOT/config/grafana/dashboards/boat-overview.json"
test -s "$dashboard_json"
python3 -m json.tool "$dashboard_json" >/dev/null
test "$(stat -c '%a' "$dashboard_json")" = 644
if grep -Eq '__[A-Z_]+__' "$dashboard_json"; then
    echo 'the dashboard still has an installer placeholder' >&2; exit 1
fi
grep -q '"unit": "celsius"' "$dashboard_json"
grep -q 'from(bucket: \\"signalk\\")' "$dashboard_json"
if grep -q 'navigation.position' "$dashboard_json"; then echo 'the dashboard shows position' >&2; exit 1; fi
BUCKET_CONFIG="$TEST_ROOT/bucket.env"
{ grep -Ev '^(INFLUXDB_RAW_BUCKET|BOAT_UNITS)=' "$CONFIG"; printf 'INFLUXDB_RAW_BUCKET="my.raw-1_x"\nBOAT_UNITS=us_customary\n'; } > "$BUCKET_CONFIG"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/install.sh" --config "$BUCKET_CONFIG" >/dev/null
grep -q 'from(bucket: \\"my.raw-1_x\\")' "$dashboard_json"
grep -q '"unit": "fahrenheit"' "$dashboard_json"
python3 -m json.tool "$dashboard_json" >/dev/null
for hostile in 'a"b' 'a b' 'a/b' 'a&b' "$(printf 'x%.0s' $(seq 1 65))"; do
    { grep -v '^INFLUXDB_RAW_BUCKET=' "$CONFIG"; printf 'INFLUXDB_RAW_BUCKET="%s"\n' "$hostile"; } > "$BUCKET_CONFIG"
    if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/install.sh" --config "$BUCKET_CONFIG" >/dev/null 2>"$TEST_ROOT/bucket.stderr"; then
        echo "a bucket name of '$hostile' was accepted" >&2; exit 1
    fi
    # Characters the env-file writer cannot store safely are refused even earlier, with a different message.
    grep -q 'INFLUXDB_RAW_BUCKET' "$TEST_ROOT/bucket.stderr"
done
grep -q 'from(bucket: \\"my.raw-1_x\\")' "$dashboard_json"   # the refused runs changed nothing

# ---- Zero-touch Signal K data path through the installer (docker mode, --start). A fake
# Docker plays npm and a tiny fake InfluxDB answers the API calls; the helper itself is real.
DP_REL="$TEST_ROOT/dp-release"
cp -a "$REPO_ROOT" "$DP_REL"
rm -rf "$DP_REL/.git" "$DP_REL/generated"
printf '#!/bin/bash\nexit 0\n' > "$DP_REL/scripts/bootstrap-influx.sh"
DP_BIN="$TEST_ROOT/dp-bin"
install -d "$DP_BIN"
cat > "$DP_BIN/docker" <<'EOF2'
#!/bin/bash
# Fake npm container: --dry-run reports FAKE_NPM_REMOVE (a package name) or nothing.
# The real npm runs as the Signal K user under the container's umask 022; install.sh itself runs
# under umask 077, which would leave node_modules root-only (uutils "install -d", the default on
# Ubuntu 26.04, honours the umask for the directories it creates; GNU does not) and unreadable to
# the unprivileged helper.
umask 022
if [ "${1:-}" = run ] && [[ " $* " == *" --entrypoint npm "* ]]; then
    printf '%s\n' "$*" >> "$(dirname "$0")/../bin/docker.log"
    source_dir=
    for argument in "$@"; do case "$argument" in *:/home/node/.signalk) source_dir=${argument%:/home/node/.signalk} ;; esac; done
    if [[ " $* " == *" --dry-run "* ]]; then
        if [ -n "${FAKE_NPM_REMOVE:-}" ]; then
            printf 'remove %s 1.0.0\n{\n  "added": 1,\n  "removed": 1,\n  "remove": [{"name": "%s"}]\n}\n' "$FAKE_NPM_REMOVE" "$FAKE_NPM_REMOVE"
        else
            printf '{\n  "added": 1,\n  "removed": 0,\n  "remove": []\n}\n'
        fi
        exit 0
    fi
    deps=
    for argument in "$@"; do
        case "$argument" in
            -*|*:*) ;;
            *@[0-9]*.[0-9]*.[0-9]*)
                package=${argument%@*}
                install -d "$source_dir/node_modules/$package"
                printf '{"name":"%s","version":"%s"}\n' "$package" "${argument##*@}" > "$source_dir/node_modules/$package/package.json"
                deps="$deps${deps:+,}\"$package\":\"${argument##*@}\"" ;;
        esac
    done
    printf '{"dependencies":{%s}}\n' "$deps" > "$source_dir/package.json"
    exit 0
fi
exec "$(dirname "$0")/../bin/docker" "$@"
EOF2
chmod +x "$DP_BIN/docker"
cat > "$TEST_ROOT/fake-influx.py" <<'EOF2'
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if "/api/v2/buckets" in self.path:
            import urllib.parse
            name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", ["vesselstack_raw"])[0]
            self.reply({"buckets": [{"id": "b-" + name, "orgID": "o1", "name": name}]})
        elif "/api/v2/dbrps" in self.path: self.reply({"content": [{"id": "m1"}]})
        else: self.reply({"authorizations": []})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.reply({"token": "fake-writer-token", "id": "a1"})
server = http.server.HTTPServer(("127.0.0.1", 0), H)
open(sys.argv[1], "w").write(str(server.server_port))
server.serve_forever()
EOF2
python3 "$TEST_ROOT/fake-influx.py" "$TEST_ROOT/fake-influx.port" &
FAKE_INFLUX_PID=$!
trap 'kill "$FAKE_INFLUX_PID" 2>/dev/null || true; vs_cleanup' EXIT
for _ in $(seq 1 50); do [ -s "$TEST_ROOT/fake-influx.port" ] && break; sleep 0.1; done
APP4="$TEST_ROOT/opt4/vesselstack"
DATA4="$TEST_ROOT/opt4/vesselstack-data"
DPCONFIG="$TEST_ROOT/datapath.env"
{
    grep -vE '^(VESSELSTACK_DISABLED_COMPONENTS|VESSELSTACK_ROOT|VESSELSTACK_DATA|SIGNALK_MODE|INFLUXDB_RAW_BUCKET|INFLUXDB_PORT)=' "$CONFIG"
    printf 'VESSELSTACK_ROOT="%s"\nVESSELSTACK_DATA="%s"\nSIGNALK_MODE="docker"\nINFLUXDB_RAW_BUCKET="vesselstack_raw"\nINFLUXDB_PORT="%s"\n' \
        "$APP4" "$DATA4" "$(<"$TEST_ROOT/fake-influx.port")"
} > "$DPCONFIG"
SYSTEM4="$TEST_ROOT/system-root4"
dp_install() {
    : > "$FAKE_BIN/docker.log"
    env PATH="$DP_BIN:$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM4" "$@" "$DP_REL/install.sh" --config "$DPCONFIG" --start 2>&1
}
SK_PLUGIN_CONFIG="$DATA4/signalk/plugin-config-data/signalk-to-influxdb2.json"
SKIP_FILE="$SYSTEM4/var/lib/vesselstack/signalk-datapath-skipped"

# Skipped by the prune guard: the installation still succeeds, warns, and Signal K is not stopped.
dp_output=$(dp_install FAKE_NPM_REMOVE=their-plugin)
grep -q 'WARN: skipped installing signalk-to-influxdb2: npm would remove their-plugin' <<<"$dp_output"
grep -q "the Signal K data path was not configured" <<<"$dp_output"
test ! -e "$SK_PLUGIN_CONFIG"
grep -q 'their-plugin' "$SKIP_FILE"
if grep -Eq 'compose .* stop signalk' "$FAKE_BIN/docker.log"; then echo 'Signal K was stopped for a skipped run' >&2; exit 1; fi

# Normal run: stopped once, the plugin and its configuration appear, started again.
dp_output=$(dp_install)
test -s "$SK_PLUGIN_CONFIG"
test "$(stat -c '%a' "$SK_PLUGIN_CONFIG")" = 600
grep -q 'fake-writer-token' "$SK_PLUGIN_CONFIG"
test -s "$DATA4/signalk/node_modules/signalk-to-influxdb2/package.json"
test ! -e "$SKIP_FILE"
if grep -q 'fake-writer-token' <<<"$dp_output"; then echo 'the installer printed the writer token' >&2; exit 1; fi
stop_line=$(grep -nE 'compose .* stop signalk' "$FAKE_BIN/docker.log" | head -n 1 | cut -d: -f1)
npm_line=$(grep -n -- '--entrypoint npm' "$FAKE_BIN/docker.log" | tail -n 1 | cut -d: -f1)
start_line=$(grep -nE 'compose .* up -d signalk$' "$FAKE_BIN/docker.log" | tail -n 1 | cut -d: -f1)
test -n "$stop_line" && test -n "$npm_line" && test -n "$start_line"
test "$stop_line" -lt "$npm_line" && test "$npm_line" -lt "$start_line"
test "$(grep -cE 'compose .* stop signalk' "$FAKE_BIN/docker.log")" = 1

# Idempotent: a second run neither stops Signal K nor runs the real install.
dp_output=$(dp_install)
if grep -Eq 'compose .* stop signalk' "$FAKE_BIN/docker.log"; then echo 'a settled data path stopped Signal K again' >&2; exit 1; fi
if grep -q -- '--entrypoint npm.* install ' "$FAKE_BIN/docker.log"; then echo 'a settled data path reinstalled the plugin' >&2; exit 1; fi

# The owner's own configuration is never replaced, even when it is not ours.
printf '{"enabled":false}\n' > "$SK_PLUGIN_CONFIG"
dp_install >/dev/null
test "$(<"$SK_PLUGIN_CONFIG")" = '{"enabled":false}'

# Opt-out: nothing is run at all.
rm -rf "$DATA4/signalk/plugin-config-data" "$DATA4/signalk/node_modules"
printf 'SIGNALK_DATAPATH_AUTOCONFIG="false"\n' >> "$DPCONFIG"
dp_output=$(dp_install)
if grep -q -- '--entrypoint npm' "$FAKE_BIN/docker.log"; then echo 'SIGNALK_DATAPATH_AUTOCONFIG=false still ran npm' >&2; exit 1; fi
test ! -e "$SK_PLUGIN_CONFIG"
grep -q '^SIGNALK_DATAPATH_AUTOCONFIG=false$' "$APP4/config/vesselstack.env"

# Existing mode never touches the owner's Signal K.
sed -i -e 's|^SIGNALK_MODE=.*|SIGNALK_MODE="existing"|' -e 's|^SIGNALK_DATAPATH_AUTOCONFIG=.*|SIGNALK_DATAPATH_AUTOCONFIG="true"|' "$DPCONFIG"
rm -rf "$DATA4/signalk"
dp_output=$(dp_install)
if grep -q -- '--entrypoint npm' "$FAKE_BIN/docker.log"; then echo 'existing mode ran npm' >&2; exit 1; fi
if grep -q 'Signal K data path' <<<"$dp_output"; then echo 'existing mode reported on the data path' >&2; exit 1; fi
test ! -e "$DATA4/signalk/plugin-config-data"

# ---- Optional marine essentials bundle (README "Marine essentials (optional)"): off by default,
# rides on the data path run when that runs, runs alone (--bundle-only) when it does not, and
# never touches existing mode.
sed -i -e 's|^SIGNALK_MODE=.*|SIGNALK_MODE="docker"|' "$DPCONFIG"
rm -rf "$DATA4/signalk"
dp_install >/dev/null
grep -q '^SIGNALK_MARINE_BUNDLE=false$' "$APP4/config/vesselstack.env"
test ! -e "$DATA4/signalk/plugin-config-data/anchoralarm.json"
test ! -e "$DATA4/signalk/node_modules/signalk-anchoralarm-plugin"
printf 'SIGNALK_MARINE_BUNDLE="true"\n' >> "$DPCONFIG"
dp_output=$(dp_install)
grep -q '^SIGNALK_MARINE_BUNDLE=true$' "$APP4/config/vesselstack.env"
for plugin_id in sk-to-nmea0183 anchoralarm signalk-logbook signalk-autostate; do test -s "$DATA4/signalk/plugin-config-data/$plugin_id.json"; done
grep -q '"RMC": true' "$DATA4/signalk/plugin-config-data/sk-to-nmea0183.json"
test -s "$DATA4/signalk/node_modules/@meri-imperiumi/signalk-logbook/package.json"
grep -q -- 'signalk-anchoralarm-plugin@2.0.1' "$FAKE_BIN/docker.log"
test "$(grep -cE 'compose .* stop signalk' "$FAKE_BIN/docker.log")" = 1
dp_output=$(dp_install)   # settled: nothing stops Signal K again
if grep -Eq 'compose .* stop signalk' "$FAKE_BIN/docker.log"; then echo 'a settled marine bundle stopped Signal K again' >&2; exit 1; fi
# Without the data path the bundle runs alone, and no InfluxDB plugin or token is involved.
rm -rf "$DATA4/signalk"
printf 'SIGNALK_DATAPATH_AUTOCONFIG="false"\n' >> "$DPCONFIG"
dp_output=$(dp_install)
test -s "$DATA4/signalk/plugin-config-data/anchoralarm.json"
test ! -e "$SK_PLUGIN_CONFIG"
test ! -e "$DATA4/signalk/node_modules/signalk-to-influxdb2"
# Existing mode ignores the bundle completely.
sed -i -e 's|^SIGNALK_MODE=.*|SIGNALK_MODE="existing"|' -e 's|^SIGNALK_DATAPATH_AUTOCONFIG=.*|SIGNALK_DATAPATH_AUTOCONFIG="true"|' "$DPCONFIG"
rm -rf "$DATA4/signalk"
dp_output=$(dp_install)
if grep -q -- '--entrypoint npm' "$FAKE_BIN/docker.log"; then echo 'existing mode ran npm for the marine bundle' >&2; exit 1; fi
test ! -e "$DATA4/signalk/plugin-config-data"

# ---- Optional Node-RED (README "Node-RED (optional)"): rendering on and off, settings.js only when
# absent, nodered.env mode 0600, the passphrase never printed or put on a command line.
APP5="$TEST_ROOT/opt5/vesselstack"
DATA5="$TEST_ROOT/opt5/vesselstack-data"
SYSTEM5="$TEST_ROOT/system-root5"
NRCONFIG="$TEST_ROOT/nodered.install.env"
{
    grep -vE '^(VESSELSTACK_DISABLED_COMPONENTS|VESSELSTACK_ROOT|VESSELSTACK_DATA|INFLUXDB_RAW_BUCKET|INFLUXDB_PORT|NODERED_[A-Z_]+)=' "$CONFIG"
    printf 'VESSELSTACK_ROOT="%s"\nVESSELSTACK_DATA="%s"\nINFLUXDB_RAW_BUCKET="vesselstack_raw"\nINFLUXDB_PORT="%s"\n' \
        "$APP5" "$DATA5" "$(<"$TEST_ROOT/fake-influx.port")"
    printf 'NODERED_ENABLE="true"\nNODERED_PORT="1881"\nVESSELSTACK_WEB_BIND_ADDRESS="127.0.0.1"\n'
} > "$NRCONFIG"
# shellcheck disable=SC2119,SC2120
nr_install() {
    : > "$FAKE_BIN/docker.log"
    env PATH="$DP_BIN:$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$@" "$DP_REL/install.sh" --config "$NRCONFIG" --start 2>&1
}
nr_output=$(nr_install)
NR_ENV="$APP5/config/nodered.env"
test -f "$NR_ENV"
test "$(stat -c '%a %U' "$NR_ENV")" = '600 root'
grep -q "^MQTT_USER='vesselstack-nodered'$" "$NR_ENV"
grep -q "^MQTT_HOST='mosquitto'$" "$NR_ENV"
grep -q "^INFLUX_TOKEN='fake-writer-token'$" "$NR_ENV"
grep -q "^INFLUX_RAW_BUCKET='vesselstack_raw'$" "$NR_ENV"
grep -q "^SIGNALK_WS_URL='ws://host.docker.internal:3000/signalk/v1/stream?subscribe=self'$" "$NR_ENV"
grep -qF "NODERED_ADMIN_PASSWORD_HASH='\$2b\$10\$" "$NR_ENV"
grep -q "^NODERED_CREDENTIAL_SECRET='[0-9a-f]\{64\}'$" "$NR_ENV"
grep -qx 'NODERED_ENABLE=true' "$APP5/config/vesselstack.env"
grep -qx 'NODERED_BIND_ADDRESS=127.0.0.1' "$APP5/config/vesselstack.env"   # local-only by default, independent of the dashboards
NR_PASS=$(sed -n 's/^NODERED_ADMIN_PASSWORD=//p' "$APP5/config/vesselstack.env")
test "${#NR_PASS}" = 32
NR_SECRET=$(sed -n 's/^NODERED_CREDENTIAL_SECRET=//p' "$APP5/config/vesselstack.env")
# The passphrase is stored only in the root-only configuration: not in the output, a log, a command line or the data tree.
if grep -qF -- "$NR_PASS" <<<"$nr_output"; then echo 'the installer printed the Node-RED passphrase' >&2; exit 1; fi
grep -q "grep '^NODERED_.\*_PASSWORD='" <<<"$nr_output"
# A separate dashboard passphrase (user crew), generated, different from the editor's, hash only in nodered.env.
NR_DASH=$(sed -n 's/^NODERED_DASHBOARD_PASSWORD=//p' "$APP5/config/vesselstack.env")
[[ "$NR_DASH" =~ ^[0-9a-f]{32}$ ]]
[ "$NR_DASH" != "$NR_PASS" ]
grep -qF "NODERED_DASHBOARD_PASSWORD_HASH='\$2b\$10\$" "$NR_ENV"
if grep -qF -- "$NR_DASH" "$NR_ENV" "$FAKE_BIN/docker.log"; then echo 'the Node-RED dashboard passphrase leaked' >&2; exit 1; fi
# The firewall is restarted (not just started) so rule changes apply on every install.
# (the fake host has no iptables, so this is checked on the installer itself)
grep -q '^        systemctl restart vesselstack-firewall.service$' "$DP_REL/install.sh"
if grep -q 'enable --now vesselstack-firewall' "$DP_REL/install.sh"; then echo 'the firewall unit is only started, never restarted' >&2; exit 1; fi
if grep -qF -- "$NR_PASS" "$FAKE_BIN/docker.log" "$FAKE_BIN/systemctl.log" "$TEST_ROOT/runuser.log"; then echo 'the Node-RED passphrase reached a command line' >&2; exit 1; fi
if grep -rqF -- "$NR_PASS" "$DATA5"; then echo 'the Node-RED passphrase is in the data tree' >&2; exit 1; fi
if grep -qF -- "$NR_PASS" "$NR_ENV"; then echo 'nodered.env holds the plaintext passphrase' >&2; exit 1; fi
grep -qE 'compose .*--profile nodered .*up -d nodered$' "$FAKE_BIN/docker.log"
grep -q -- 'npm_config_cache' "$FAKE_BIN/docker.log"
grep -q -- 'node-red-contrib-home-assistant-websocket@0.83.0' "$FAKE_BIN/docker.log"
grep -q -- '@flowfuse/node-red-dashboard@1.36.1' "$FAKE_BIN/docker.log"
grep -q -- '--ignore-scripts' "$FAKE_BIN/docker.log"
# settings.js: root-owned outside the container-writable data directory, seeded once, never overwritten.
NR_SETTINGS="$APP5/config/node-red/settings.js"
test -f "$NR_SETTINGS"
test ! -e "$DATA5/node-red/settings.js"
test "$(stat -c '%u:%g %a' "$NR_SETTINGS")" = '0:0 644'
test "$(stat -c '%u:%g %a' "$APP5/config/node-red")" = '0:0 755'
test "$(stat -c '%u:%g' "$DATA5/node-red")" = '1000:1000'
# The installed compose file mounts it read-only and starts Node-RED with it explicitly (fail closed).
grep -q 'command: \["--settings", "/vesselstack/settings.js"\]' "$APP5/compose.yml"
# shellcheck disable=SC2016  # literal compose text
grep -q 'source: ${VESSELSTACK_ROOT}/config/node-red/settings.js' "$APP5/compose.yml"
grep -q 'read_only: true' "$APP5/compose.yml"
# A short owner-set passphrase is refused before anything changes; a long, different pair is accepted elsewhere.
{ grep -vE '^NODERED_ADMIN_PASSWORD=' "$NRCONFIG"; printf 'NODERED_ADMIN_PASSWORD=short\n'; } > "$TEST_ROOT/nodered.bad.env"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$DP_REL/install.sh" --config "$TEST_ROOT/nodered.bad.env" --dry-run >/dev/null 2>&1; then
    echo 'a short Node-RED passphrase was accepted' >&2; exit 1
fi
{ grep -vE '^NODERED_DASHBOARD_PASSWORD=' "$NRCONFIG"; printf 'NODERED_DASHBOARD_PASSWORD=short\n'; } > "$TEST_ROOT/nodered.bad.env"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$DP_REL/install.sh" --config "$TEST_ROOT/nodered.bad.env" --dry-run >/dev/null 2>&1; then
    echo 'a short Node-RED dashboard passphrase was accepted' >&2; exit 1
fi
printf '// my own edit\n' >> "$NR_SETTINGS"
# MQTT: a dedicated account with its own prefix and read access to vesselstack/#.
grep -qx 'user vesselstack-nodered' "$APP5/config/mosquitto-auth/acl"
sed -n '/^user vesselstack-nodered$/,/^$/p' "$APP5/config/mosquitto-auth/acl" | grep -qx 'topic readwrite vesselstack/nodered/#'
sed -n '/^user vesselstack-nodered$/,/^$/p' "$APP5/config/mosquitto-auth/acl" | grep -qx 'topic read vesselstack/#'
grep -q '^vesselstack-nodered:' "$APP5/config/mosquitto-auth/passwords"
# A re-run keeps the passphrase, the credential secret and the owner's settings.js.
nr_output=$(nr_install)
test "$(sed -n 's/^NODERED_ADMIN_PASSWORD=//p' "$APP5/config/vesselstack.env")" = "$NR_PASS"
test "$(sed -n 's/^NODERED_CREDENTIAL_SECRET=//p' "$APP5/config/vesselstack.env")" = "$NR_SECRET"
grep -qx '// my own edit' "$NR_SETTINGS"
grep -q 'Node-RED: kept config/node-red/settings.js' <<<"$nr_output" || true
# A symlinked settings.js is refused.
rm -f "$NR_SETTINGS"; ln -s /etc/passwd "$NR_SETTINGS"
if nr_install >/dev/null 2>&1; then echo 'a symlinked settings.js was accepted' >&2; exit 1; fi
rm -f "$NR_SETTINGS"
nr_install >/dev/null
grep -q 'NODERED_ADMIN_PASSWORD_HASH' "$NR_SETTINGS" && grep -q 'functionExternalModules: false' "$NR_SETTINGS"
# A settings.js left in the data directory by the first Node-RED release is kept, unused, with a note.
printf '// legacy\n' > "$DATA5/node-red/settings.js"
nr_output=$(nr_install)
grep -q 'is no longer used' <<<"$nr_output"
grep -qx '// legacy' "$DATA5/node-red/settings.js"
rm -f "$DATA5/node-red/settings.js"
# Disabled again: container removed, environment file and MQTT account gone, data and settings.js kept.
sed -i 's/^NODERED_ENABLE=.*/NODERED_ENABLE="false"/' "$NRCONFIG"
nr_install >/dev/null
grep -qE 'compose .*rm --stop --force nodered' "$FAKE_BIN/docker.log"
test ! -e "$NR_ENV"
test -f "$NR_SETTINGS"
if grep -q 'vesselstack-nodered' "$APP5/config/mosquitto-auth/acl"; then echo 'the Node-RED MQTT account survived disabling' >&2; exit 1; fi
# Bad values are refused before anything changes.
for bad in 'NODERED_PORT=0' 'NODERED_PORT=abc' 'NODERED_ENABLE=maybe' 'NODERED_BIND_ADDRESS=not-an-ip' 'NODERED_ADMIN_PASSWORD_HASH=plain'; do
    { grep -vE "^${bad%%=*}=" "$NRCONFIG"; printf '%s\n' "$bad"; } > "$TEST_ROOT/nodered.bad.env"
    if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$DP_REL/install.sh" --config "$TEST_ROOT/nodered.bad.env" --dry-run >/dev/null 2>&1; then
        echo "$bad was accepted" >&2; exit 1
    fi
done
# A port clash with another enabled component is refused.
{ grep -vE '^(NODERED_ENABLE|NODERED_PORT)=' "$NRCONFIG"; printf 'NODERED_ENABLE=true\nNODERED_PORT=43000\n'; } > "$TEST_ROOT/nodered.bad.env"
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$DP_REL/install.sh" --config "$TEST_ROOT/nodered.bad.env" --dry-run >/dev/null 2>&1; then
    echo 'a Node-RED port clash was accepted' >&2; exit 1
fi

# ---- Docker Compose older than 2.35 has no `config --no-env-resolution` (Debian packages Compose 2.26.1).
# The report this guards against: the dry run failed with "Compose template validation failed ..." and no
# reason. Own fake Compose behaviour: FAKE_COMPOSE_OLD=1 (see the fake docker above).
sed -i 's/^NODERED_ENABLE=.*/NODERED_ENABLE="true"/' "$NRCONFIG"
test ! -e "$NR_ENV"   # Node-RED is enabled before config/nodered.env exists
OLD_TMP="$TEST_ROOT/old-compose-tmp"
install -d "$OLD_TMP"
old_dry() { env TMPDIR="$OLD_TMP" PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM5" "$@" "$DP_REL/install.sh" --config "$NRCONFIG" --dry-run 2>&1; }
# New Compose: the flag is used, and no temporary root is needed.
: > "$FAKE_BIN/docker.log"
new_out=$(old_dry FAKE_COMPOSE_VERSION=2.40.0)
grep -q 'Docker Compose 2.40.0 found' <<<"$new_out"
grep -q 'Preflight passed' <<<"$new_out"
grep -q 'config --no-env-resolution --quiet' "$FAKE_BIN/docker.log"
# Old Compose (Debian's 2.26.1-4), Node-RED enabled, nodered.env missing: the dry run passes.
: > "$FAKE_BIN/docker.log"
old_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.26.1-4) || { echo "$old_out" >&2; echo 'dry run failed on old Compose (Node-RED enabled)' >&2; exit 1; }
grep -q 'Docker Compose 2.26.1-4 found' <<<"$old_out"
grep -q 'Preflight passed' <<<"$old_out"
if grep -q -- '--no-env-resolution' "$FAKE_BIN/docker.log"; then
    echo 'old Compose was given --no-env-resolution to validate' >&2; exit 1
fi
grep -q 'config --quiet' "$FAKE_BIN/docker.log"
test ! -e "$NR_ENV"                         # a dry run created nothing in the installed tree
test -z "$(ls -A "$OLD_TMP")"               # and left no temporary files behind
# Old Compose, Node-RED disabled: passes as well.
sed -i 's/^NODERED_ENABLE=.*/NODERED_ENABLE="false"/' "$NRCONFIG"
old_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.26.1-4) || { echo "$old_out" >&2; echo 'dry run failed on old Compose (Node-RED disabled)' >&2; exit 1; }
grep -q 'Preflight passed' <<<"$old_out"
sed -i 's/^NODERED_ENABLE=.*/NODERED_ENABLE="true"/' "$NRCONFIG"
# A genuinely invalid configuration is refused and the reason is printed, not just the heading.
if bad_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.26.1 FAKE_COMPOSE_CONFIG_FAIL='services.grafana.ports.0: invalid port "x"'); then
    echo 'an invalid Compose configuration was accepted' >&2; exit 1
fi
grep -q 'Compose template validation failed for this configuration' <<<"$bad_out"
grep -qF 'services.grafana.ports.0: invalid port "x"' <<<"$bad_out"
grep -q 'Nothing was changed' <<<"$bad_out"
test -z "$(ls -A "$OLD_TMP")"
# Compose older than the oldest checked version only warns, then the validation decides.
warn_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.9.0) || { echo "$warn_out" >&2; echo 'Compose 2.9.0 was refused' >&2; exit 1; }
grep -qF 'WARN: Docker Compose 2.9.0 is older than 2.10.2, the oldest version this release is checked with. The installer continues; if the check below fails, it prints why.' <<<"$warn_out"
grep -q 'Preflight passed' <<<"$warn_out"
# 2.26.1 and the oldest checked version itself print no warning.
for ok_version in 2.26.1-4 2.10.2 2.10.3; do
    ok_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=$ok_version)
    grep -q "Docker Compose $ok_version found" <<<"$ok_out"
    if grep -q 'WARN: Docker Compose' <<<"$ok_out"; then echo "warning printed for Compose $ok_version" >&2; exit 1; fi
done
# A too-old Compose that cannot read the template: the warning is followed by the real error.
if bad_out=$(old_dry FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.9.0 FAKE_COMPOSE_CONFIG_FAIL='services.nodered.env_file.0 must be a string'); then
    echo 'a Compose that cannot read the template was accepted' >&2; exit 1
fi
grep -q 'WARN: Docker Compose 2.9.0 is older than 2.10.2' <<<"$bad_out"
grep -qF 'services.nodered.env_file.0 must be a string' <<<"$bad_out"
grep -q 'Nothing was changed' <<<"$bad_out"
test -z "$(ls -A "$OLD_TMP")"
# A real install (--start) on old Compose with Node-RED enabled before nodered.env exists.
test ! -e "$NR_ENV"
nr_old_out=$(nr_install FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.26.1-4) || { echo "$nr_old_out" >&2; echo 'install failed on old Compose' >&2; exit 1; }
test -f "$NR_ENV"
grep -qE 'compose .*up -d' "$FAKE_BIN/docker.log"
sed -i 's/^NODERED_ENABLE=.*/NODERED_ENABLE="false"/' "$NRCONFIG"
nr_install >/dev/null

# ---- Install-in-progress marker: written at the first change, cleared when the start
# phase has succeeded, left behind when a --start run dies. Own root, own config.
M_APP="$TEST_ROOT/m/opt/vesselstack"
M_CONFIG="$TEST_ROOT/m.env"
M_MARKER="$M_APP/config/install-in-progress"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$M_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$TEST_ROOT/m/opt/vesselstack-data\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/m-backups\"|" "$CONFIG" > "$M_CONFIG"
M_SYSTEM="$TEST_ROOT/m-system-root"
minstall() { env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$M_SYSTEM" "$REPO_ROOT/install.sh" --config "$M_CONFIG" "$@"; }
marker_value() { sed -n "s/^$1=//p" "$M_MARKER"; }
M_VERSION=$(<"$REPO_ROOT/VERSION")
# (a) a dry run writes nothing
minstall --dry-run >/dev/null
test ! -e "$M_MARKER"
# (d) a render-only run on a clean root (own app and system root) leaves no marker
D_APP="$TEST_ROOT/md/opt/vesselstack"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=\"$D_APP\"|" \
    -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=\"$TEST_ROOT/md/opt/vesselstack-data\"|" \
    -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=\"$TEST_ROOT/md-backups\"|" "$CONFIG" > "$TEST_ROOT/md.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$TEST_ROOT/md-system-root" \
    "$REPO_ROOT/install.sh" --config "$TEST_ROOT/md.env" >/dev/null
test -s "$D_APP/config/installed-version"
test ! -e "$D_APP/config/install-in-progress"
# (b) a --start run that dies in the start phase leaves a marker; installed-version is already written
if env FAKE_DOCKER_FAIL_UP=1 PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$M_SYSTEM" \
    "$REPO_ROOT/install.sh" --config "$M_CONFIG" --start >/dev/null 2>&1; then
    echo 'a --start run succeeded although compose up failed' >&2; exit 1
fi
grep -qx "$M_VERSION" "$M_APP/config/installed-version"
test -f "$M_MARKER"
test "$(marker_value version)" = "$M_VERSION"
test "$(marker_value from)" = none
test "$(marker_value start)" = 1
test "$(marker_value source)" = "$REPO_ROOT"
test -z "$(marker_value backup)"
[[ $(marker_value started) =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]
# (g) regular file, mode 644, and no temp file left behind
test ! -L "$M_MARKER"
test "$(stat -c '%a' "$M_MARKER")" = 644
test ! -e "$M_MARKER.tmp"
# (e) a render-only run succeeds and keeps the marker, still start=1
minstall >/dev/null
test "$(marker_value start)" = 1
# (f) a second failing run keeps the first backup path
rm -f -- "$M_MARKER"
for backup_path in /first/backup.tar.gz /second/backup.tar.gz; do
    if env VESSELSTACK_PREUPDATE_BACKUP="$backup_path" FAKE_DOCKER_FAIL_UP=1 PATH="$FAKE_BIN:$PATH" \
        VESSELSTACK_SYSTEM_ROOT="$M_SYSTEM" "$REPO_ROOT/install.sh" --config "$M_CONFIG" --start >/dev/null 2>&1; then
        echo 'a --start run succeeded although compose up failed' >&2; exit 1
    fi
done
test "$(marker_value backup)" = /first/backup.tar.gz
test "$(marker_value from)" = "$M_VERSION"
# (c) a successful --start run clears it
minstall --start >/dev/null
test ! -e "$M_MARKER"

# Component versions (README "Component versions"). The installer only needs docker to render the template.
CV_ENV="$APP_ROOT/config/vesselstack.env"
cv_value() { bash -c 'source "$1"; printf %s "${!2-UNSET}"' _ "$1" "$2"; }
cv_install() {  # CONFIG [--dry-run]
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/install.sh" --config "$@"
}
# The first install ran with a config written by an older installer (SIGNALK_VERSION and AIS_IMAGE at the shipped defaults):
# the old defaults were cleared, and every new setting is written back, empty.
for key in SIGNALK_VERSION AIS_IMAGE NODERED_VERSION HOMEASSISTANT_VERSION INFLUXDB_VERSION GRAFANA_VERSION PROMETHEUS_VERSION NODE_EXPORTER_VERSION MOSQUITTO_VERSION HOMEPAGE_VERSION; do
    test "$(cv_value "$CV_ENV" "$key")" = ""
done
# An old default is cleared with one line; a custom value is kept.
CV_CONFIG="$TEST_ROOT/component-versions.env"
cp "$CONFIG" "$CV_CONFIG"
sed -i '/^SIGNALK_VERSION=/d' "$CV_CONFIG"
printf 'SIGNALK_VERSION="v2.27.0"\n' >> "$CV_CONFIG"
cv_install "$CV_CONFIG" --dry-run > "$TEST_ROOT/cv-old.out" 2>&1
grep -qF 'Signal K now follows the release default (was pinned at v2.27.0 by an older installer)' "$TEST_ROOT/cv-old.out"
grep -qF 'AIS-catcher now follows the release default' "$TEST_ROOT/cv-old.out"
# The decision is made from the FILE: a version setting inherited from the caller (the Control Panel's environment) does not hide it.
HOMEPAGE_VERSION=v2.7.1 GRAFANA_VERSION=13.9.9 cv_install "$CV_CONFIG" --dry-run > "$TEST_ROOT/cv-old-inherited.out" 2>&1
grep -qF 'Signal K now follows the release default (was pinned at v2.27.0 by an older installer)' "$TEST_ROOT/cv-old-inherited.out"
sed -i '/^SIGNALK_VERSION=/d;/^AIS_IMAGE=/d' "$CV_CONFIG"
printf 'SIGNALK_VERSION="v2.30.1"\nGRAFANA_VERSION="13.1.0"\n' >> "$CV_CONFIG"
cv_install "$CV_CONFIG" > "$TEST_ROOT/cv-custom.out" 2>&1
if grep -q 'now follows the release default' "$TEST_ROOT/cv-custom.out"; then exit 1; fi
test "$(cv_value "$CV_ENV" SIGNALK_VERSION)" = v2.30.1
test "$(cv_value "$CV_ENV" GRAFANA_VERSION)" = 13.1.0
test "$(cv_value "$CV_ENV" MOSQUITTO_VERSION)" = ""
# Once the settings exist, a value equal to the release default is a choice and stays (it is no longer treated as an old default).
sed -i '/^SIGNALK_VERSION=/d;/^GRAFANA_VERSION=/d' "$CV_CONFIG"
printf 'SIGNALK_VERSION="v2.27.0"\nHOMEPAGE_VERSION=""\n' >> "$CV_CONFIG"
cv_install "$CV_CONFIG" > "$TEST_ROOT/cv-kept.out" 2>&1
test "$(cv_value "$CV_ENV" SIGNALK_VERSION)" = v2.27.0
test "$(cv_value "$CV_ENV" GRAFANA_VERSION)" = ""
# An invalid value is refused before anything changes, also in a dry run, with the module's message.
before=$(cksum < "$CV_ENV")
for bad in 'GRAFANA_VERSION=latest' 'NODERED_VERSION=5.0.9' 'MOSQUITTO_VERSION=2.0.1-alpine' 'HOMEPAGE_VERSION=evil/x:v2.7.0' 'AIS_IMAGE=ghcr.io/x/y v1' 'AIS_IMAGE=-v/x:1'; do
    cp "$CV_CONFIG" "$CV_CONFIG.bad"
    printf '%s\n' "${bad%%=*}=\"${bad#*=}\"" >> "$CV_CONFIG.bad"
    for flag in --dry-run ""; do
        rc=0
        # shellcheck disable=SC2086
        cv_install "$CV_CONFIG.bad" $flag > "$TEST_ROOT/cv-bad.out" 2>&1 || rc=$?
        test "$rc" -ne 0
        grep -q "${bad%%=*}" "$TEST_ROOT/cv-bad.out"
        grep -q 'Nothing was changed' "$TEST_ROOT/cv-bad.out"
    done
    test "$(cksum < "$CV_ENV")" = "$before"
done
# The native Signal K installer and the data-path script get the release default when SIGNALK_VERSION is empty.
CV_NATIVE_BIN="$TEST_ROOT/cv-native-bin"
install -d "$CV_NATIVE_BIN"
printf '#!/bin/bash\necho "$*" >> "%s/cv-npm.log"\n' "$TEST_ROOT" > "$CV_NATIVE_BIN/npm"
printf '#!/bin/bash\necho 22\n' > "$CV_NATIVE_BIN/node"
chmod +x "$CV_NATIVE_BIN/npm" "$CV_NATIVE_BIN/node"
cv_native_env="$TEST_ROOT/cv-native.env"
{ printf 'VESSELSTACK_ROOT=%q\nVESSELSTACK_DATA=%q\nVESSELSTACK_USER=%q\nSIGNALK_MODE=native\nSIGNALK_VERSION=""\n' "$TEST_ROOT/native-root" "$TEST_ROOT/native-data" "$SVC_USER"; } > "$cv_native_env"
if [ "$(id -u)" -eq 0 ]; then
    install -d "$TEST_ROOT/native-root/systemd" "$SYSTEM_ROOT/etc/systemd/system"
    : > "$TEST_ROOT/native-root/systemd/vesselstack-signalk.service.in"
    env PATH="$CV_NATIVE_BIN:$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$REPO_ROOT/scripts/install-signalk-native.sh" "$cv_native_env" >/dev/null
    grep -q 'signalk-server@2.27.0' "$TEST_ROOT/cv-npm.log"
fi

echo "clean installation checks passed"
