#!/bin/bash

set -euo pipefail
# Nothing may wait at a terminal; interactive cases unset it and use VESSELSTACK_PROMPT_ANSWERS.
export VESSELSTACK_NONINTERACTIVE=true

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TEST_ROOT=$(mktemp -d)
trap 'rm -rf -- "$TEST_ROOT"' EXIT

APP_ROOT="$TEST_ROOT/opt/vesselstack"
DATA_ROOT="$TEST_ROOT/opt/vesselstack-data"
BACKUP_ROOT="$TEST_ROOT/backups"
FAKE_BIN="$TEST_ROOT/bin"
SYSTEM_ROOT="$TEST_ROOT/system-root"
install -d "$APP_ROOT/config" "$APP_ROOT/installer/scripts" "$DATA_ROOT" "$FAKE_BIN" \
    "$APP_ROOT/common" \
    "$SYSTEM_ROOT/etc/systemd/system" "$SYSTEM_ROOT/usr/local/sbin" \
    "$DATA_ROOT/grafana" "$DATA_ROOT/influxdb"
# A running systemd for the restore's unit checks (restore treats every unit as idle without this folder).
install -d "$SYSTEM_ROOT/run/systemd/system"

cat > "$APP_ROOT/config/vesselstack.env" <<EOF
VESSELSTACK_ROOT=$APP_ROOT
VESSELSTACK_DATA=$DATA_ROOT
VESSELSTACK_BACKUP=$BACKUP_ROOT
VESSELSTACK_BACKUP_KEEP=365
VESSELSTACK_USER=$(id -un)
SIGNALK_URL=http://127.0.0.1:3000
HOME_ASSISTANT_URL=http://127.0.0.1:8123
INFLUXDB_URL=http://127.0.0.1:8086
BOAT_CHAT_PORT=9876
GRAFANA_PORT=9877
HOMEPAGE_PORT=9878
MQTT_USERNAME=test-user
MQTT_PASSWORD=test-password
CONTROL_PANEL_HOST=127.0.0.1
CONTROL_PANEL_PORT=8780
EOF
cat > "$APP_ROOT/config/control-panel.env" <<EOF
CONTROL_PANEL_HOST=127.0.0.1
CONTROL_PANEL_PORT=8780
CONTROL_PANEL_TOKEN=test-panel-token
EOF
chmod 0600 "$APP_ROOT/config/vesselstack.env" "$APP_ROOT/config/control-panel.env"
printf 'version one\n' > "$DATA_ROOT/state.txt"
ln -s state.txt "$DATA_ROOT/current-state"
install -d "$APP_ROOT/boat-chat/.venv/bin"
ln -s /usr/bin/python3 "$APP_ROOT/boat-chat/.venv/bin/python3"
printf 'services:\n  mosquitto:\n    image: eclipse-mosquitto:2.1.2-alpine\n' > "$APP_ROOT/compose.yml"
cp -R "$REPO_ROOT/displays" "$APP_ROOT/displays"
install -d "$APP_ROOT/displays/.venv/bin" "$APP_ROOT/displays/__pycache__"
printf 'rebuildable\n' > "$APP_ROOT/displays/.venv/bin/python"
printf 'cache\n' > "$APP_ROOT/displays/__pycache__/x.pyc"
install -d -m 0700 "$APP_ROOT/build/displays/helm"
printf 'wifi_password: secret\n' > "$APP_ROOT/build/displays/helm/secrets.yaml"
install -d -m 0700 "$APP_ROOT/build/displays/helm/firmware"
printf 'firmware with embedded credentials\n' > "$APP_ROOT/build/displays/helm/firmware/firmware.factory.bin"
ln -s /usr/bin/python3 "$APP_ROOT/boat-chat/.venv/bin/python"
# The memory index code and knowledge files, and the state directory it writes to.
install -d "$APP_ROOT/boat-chat/knowledge" "$DATA_ROOT/boat-chat"
cp "$REPO_ROOT/boat-chat/memory_index.py" "$REPO_ROOT/boat-chat/owner_store.py" "$APP_ROOT/boat-chat/"
cp "$REPO_ROOT"/boat-chat/knowledge/*.md "$APP_ROOT/boat-chat/knowledge/"
cp "$REPO_ROOT/scripts/memory-index.sh" "$APP_ROOT/installer/scripts/memory-index.sh"
cp "$REPO_ROOT/scripts/owner-data.sh" "$APP_ROOT/installer/scripts/owner-data.sh"
cp "$REPO_ROOT/scripts/reconcile-lifecycle.sh" "$APP_ROOT/installer/scripts/reconcile-lifecycle.sh"
cp "$REPO_ROOT/common/lifecycle_lock.py" "$REPO_ROOT/common/config_registry.py" "$REPO_ROOT/common/component_versions.py" "$REPO_ROOT/common/boat_profile.py" "$REPO_ROOT/common/boat_profile_cli.py" "$REPO_ROOT/common/env_file.py" "$REPO_ROOT/common/equipment.py" "$APP_ROOT/common/"
chmod +x "$APP_ROOT/installer/scripts/reconcile-lifecycle.sh"
# The shared settings loader both scripts source from <scriptdir>/lib, as the installer stages it.
install -d "$APP_ROOT/installer/scripts/lib"
cp "$REPO_ROOT/scripts/lib/env-load.sh" "$APP_ROOT/installer/scripts/lib/env-load.sh"
cp "$REPO_ROOT/scripts/render-homepage.py" "$APP_ROOT/installer/scripts/render-homepage.py"
install -d "$APP_ROOT/installer/brand"
cp "$REPO_ROOT/brand/icon.png" "$APP_ROOT/installer/brand/icon.png"
printf '0.3.0\n' > "$APP_ROOT/config/installed-version"
# The real credential helper runs against the fake docker below.
for helper in configure-hardware.sh bootstrap-influx.sh; do
    # shellcheck disable=SC2016
    printf '#!/bin/bash\nprintf "%%s\\n" "$(basename "$0")" >> "%s/helper.log"\n' "$TEST_ROOT" > "$APP_ROOT/installer/scripts/$helper"
    # FAKE_BOOTSTRAP_FAIL fails InfluxDB provisioning; FAKE_BOOTSTRAP_FAIL_ONCE=FILE fails it until FILE exists.
    # shellcheck disable=SC2016
    [ "$helper" != bootstrap-influx.sh ] || printf '%s\n' '[ -z "${FAKE_BOOTSTRAP_FAIL:-}" ] || exit 1' \
        '[ -z "${FAKE_BOOTSTRAP_FAIL_ONCE:-}" ] || [ -e "$FAKE_BOOTSTRAP_FAIL_ONCE" ] || { : > "$FAKE_BOOTSTRAP_FAIL_ONCE"; exit 1; }' \
        >> "$APP_ROOT/installer/scripts/$helper"
    chmod +x "$APP_ROOT/installer/scripts/$helper"
done

for command in docker systemctl curl journalctl; do
cat > "$FAKE_BIN/$command" <<'EOF'
#!/bin/bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$(dirname "$0")/calls.log"
[ -z "${FAKE_CALL_LOG:-}" ] || printf '%s %s\n' "$(basename "$0")" "$*" >> "$FAKE_CALL_LOG"
# What a compose command would see in its process environment (Compose lets it win over --env-file).
if [ "$(basename "$0")" = docker ] && [ "${1:-}" = compose ]; then
    printf '%s\n' "${GRAFANA_VERSION-<unset>}" >> "$(dirname "$0")/compose-grafana-env.log"
fi
# The recovery asks for ActiveState: a unit is inactive unless a test keeps state and has not stopped it.
if [ "$(basename "$0")" = systemctl ] && [ "${1:-}" = show ] && [ "${3:-}" = ActiveState ]; then
    case " ${FAKE_SYSTEMCTL_ACTIVATING:-} " in *" ${!#} "*) echo activating; exit 0 ;; esac
    if [ -n "${FAKE_SYSTEMCTL_STATE_DIR:-}" ] && [ ! -e "$FAKE_SYSTEMCTL_STATE_DIR/${!#}.stopped" ]; then echo active; else echo inactive; fi
    exit 0
fi
if [ "$(basename "$0")" = systemctl ] && [ "${1:-}" = show ] && [ -n "${FAKE_SYSTEMCTL_NOT_FOUND_UNITS:-}" ]; then
    unit=${5:-}
    case " $FAKE_SYSTEMCTL_NOT_FOUND_UNITS " in
        *" $unit "*) echo not-found; exit 0 ;;
    esac
    echo loaded
fi
# Another watchdog daemon is only installed when a test says so.
if [ "$(basename "$0")" = systemctl ] && { [ "${1:-}" = is-active ] || [ "${1:-}" = is-enabled ]; } && [[ " $* " == *" watchdog.service "* ]] && [ -z "${FAKE_WATCHDOG_OWNER:-}" ]; then
    exit 3
fi
if [ "$(basename "$0")" = systemctl ] && [ "${1:-}" = stop ] && [ -n "${FAKE_SYSTEMCTL_FAIL_STOP_UNIT:-}" ]; then
    for unit in "${@:2}"; do
        [ "$unit" = "$FAKE_SYSTEMCTL_FAIL_STOP_UNIT" ] && exit 1
    done
fi
if [ "$(basename "$0")" = systemctl ] && [ "${FAKE_SYSTEMCTL_FAIL_ONCE:-}" = 1 ] && [ ! -e "${FAKE_SYSTEMCTL_FAIL_MARKER:?}" ]; then
    : > "$FAKE_SYSTEMCTL_FAIL_MARKER"
    exit 1
fi
# Units are all active unless a test asks for a state directory: stop marks a unit stopped, start and restart clear it.
if [ "$(basename "$0")" = systemctl ] && [ -n "${FAKE_SYSTEMCTL_FAIL_START_ONCE:-}" ] && [ "$*" = 'start vesselstack-chat.service' ] \
    && [ ! -e "$FAKE_SYSTEMCTL_FAIL_START_ONCE" ]; then
    : > "$FAKE_SYSTEMCTL_FAIL_START_ONCE"
    exit 1
fi
if [ "$(basename "$0")" = systemctl ] && [ -n "${FAKE_SYSTEMCTL_STATE_DIR:-}" ]; then
    case "${1:-}" in
        stop) for unit in "${@:2}"; do : > "$FAKE_SYSTEMCTL_STATE_DIR/$unit.stopped"; done ;;
        start|restart) for unit in "${@:2}"; do rm -f -- "$FAKE_SYSTEMCTL_STATE_DIR/$unit.stopped"; done ;;
        is-active) [ ! -e "$FAKE_SYSTEMCTL_STATE_DIR/${!#}.stopped" ] || exit 3 ;;
    esac
fi
if [ "$(basename "$0")" = curl ] && [[ "$*" == *api/history/period* ]]; then
    # Home Assistant history probe: FAKE_HA_HISTORY_CODES lists the status codes of successive polls (the last
    # one repeats); without it the history API is ready at once (401, as an unauthenticated request gets).
    count_file="$(dirname "$0")/history-probe.count"
    n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$count_file"
    read -r -a codes <<< "${FAKE_HA_HISTORY_CODES:-401}"
    i=$(( n - 1 )); [ "$i" -lt "${#codes[@]}" ] || i=$(( ${#codes[@]} - 1 ))
    printf '%s' "${codes[$i]}"
    exit 0
fi
if [ "$(basename "$0")" = curl ]; then
    if [ -n "${FAKE_MEMORY_CHUNKS:-}" ]; then
        printf '{"ok":true,"ready":true,"readiness":{"layers":{"memory":{"ready":true,"chunks":%s}}}}\n' "$FAKE_MEMORY_CHUNKS"
    else
        printf '%s\n' '{"ok":true,"ready":true}'
    fi
fi
# `docker inspect NAME` answers from FAKE_COMPONENT_INSPECT (lines NAME|image|image id|running) when a test sets it.
if [ "$(basename "$0")" = docker ] && [ "${1:-}" = inspect ] && [ -n "${FAKE_COMPONENT_INSPECT:-}" ]; then
    while IFS='|' read -r cname cimage cid crunning; do
        [ "$cname" = "${!#}" ] && { echo "$cimage|$cid|$crunning"; exit 0; }
    done < "$FAKE_COMPONENT_INSPECT"
    echo "Error: No such object: ${!#}" >&2
    exit 1
fi
# FAKE_KILL_ON_DOWN makes `compose down` kill its parent (the controller) with SIGKILL, like a power cut right
# after the containers were removed: no trap runs and nothing restarts the stack. Like a power cut, the
# controller and its children are all gone: this fake first closes every descriptor it inherited (the lifecycle
# lock among them), so the orphan cannot keep the flock and make the next `resume` find the lock busy.
if [ "${1:-}" = compose ] && [ -n "${FAKE_KILL_ON_DOWN:-}" ] && [[ " $* " == *" down "* ]]; then
    if [ -d /proc/$$/fd ]; then
        for fdpath in /proc/$$/fd/*; do
            fd=${fdpath##*/}
            [ "$fd" -gt 2 ] 2>/dev/null && eval "exec $fd>&-" 2>/dev/null
        done
    else
        for fd in $(seq 3 255); do eval "exec $fd>&-" 2>/dev/null; done
    fi
    kill -9 "$PPID"
    exit 1
fi
# FAKE_UP_FAIL=SERVICE: every `compose up -d` that names it fails.
if [ "${1:-}" = compose ] && [ -n "${FAKE_UP_FAIL:-}" ] && [[ " $* " == *" up -d "* && " $* " == *" $FAKE_UP_FAIL "* ]]; then
    exit 1
fi
if [ "${1:-}" = compose ] && [[ " $* " == *" --status running --services "* || " $* " == *" --status restarting --services "* ]]; then
    # FAKE_COMPOSE_PS_FAIL makes the service query fail like a Docker daemon that does not answer.
    [ -z "${FAKE_COMPOSE_PS_FAIL:-}" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
fi
# FAKE_COMPOSE_RUNNING (space-separated) overrides the running services; the default is every core service.
if [ "${1:-}" = compose ] && [[ " $* " == *" --status running --services "* ]]; then
    # shellcheck disable=SC2086 # the list is split into one service per line on purpose
    printf '%s\n' ${FAKE_COMPOSE_RUNNING:-homeassistant influxdb grafana prometheus mosquitto homepage}
fi
if [ "${1:-}" = compose ] && [[ " $* " == *" --status restarting --services "* ]]; then
    [ -z "${FAKE_COMPOSE_RESTARTING:-}" ] || printf '%s\n' "$FAKE_COMPOSE_RESTARTING"
fi
if [ "${1:-}" = compose ] && [[ " $* " == *" --status running --quiet "* ]]; then
    echo fake-container-id
fi
if [ "${1:-}" = compose ] && [[ " $* " == *" --script check_config "* ]]; then
    [ -z "${FAKE_HA_CHECK_HOOK:-}" ] || eval "$FAKE_HA_CHECK_HOOK"
    [ -z "${FAKE_HA_CHECK_FAIL:-}" ] || exit 1
fi
if [ "${1:-}" = container ] && [ "${2:-}" = inspect ]; then
    # Only a Heimdall container left by an older release can exist in these tests.
    if [ -n "${FAKE_HEIMDALL_IMAGE:-}" ]; then
        case "$*" in
            *compose.project*) echo "${FAKE_HEIMDALL_PROJECT-vesselstack}" ;;
            *) echo "$FAKE_HEIMDALL_IMAGE" ;;
        esac
        exit 0
    fi
    exit 1
fi
if [ "${1:-}" = run ]; then
    for argument in "$@"; do
        case "$argument" in
            *:/auth)
                host_path=${argument%:/auth}
                # Emulate the hashing container: promote passwords.new as 1883:1883 0600.
                if [ -f "$host_path/passwords.new" ]; then
                    mv -f "$host_path/passwords.new" "$host_path/passwords"
                else
                    printf 'test-password-file\n' > "$host_path/passwords"
                fi
                chmod 0600 "$host_path/passwords"
                if [ "$(id -u)" -eq 0 ]; then chown 1883:1883 "$host_path/passwords"; fi
                ;;
        esac
    done
fi
exit 0
EOF
    chmod +x "$FAKE_BIN/$command"
done

# Records how privileges are dropped for the memory index, then really drops them.
cat > "$FAKE_BIN/runuser" <<EOF
#!/bin/bash
printf '%s\\n' "\$*" >> "$TEST_ROOT/runuser.log"
# Drop this stub's directory wherever it sits in PATH, or exec would find itself again.
PATH=\$(printf '%s' "\$PATH" | tr ':' '\\n' | grep -vxF "$FAKE_BIN" | paste -sd:)
exec runuser "\$@"
EOF
chmod +x "$FAKE_BIN/runuser"

# Network stubs for `urls`: listening sockets (FAKE_SS_FILE, or fail with FAKE_SS_FAIL=1),
# addresses (a bridge and a veth that must be ignored) and the host name. Documentation
# addresses only.
cat > "$FAKE_BIN/ss" <<'EOF'
#!/bin/bash
[ -z "${FAKE_SS_FAIL:-}" ] || exit 1
cat "${FAKE_SS_FILE:?}"
EOF
cat > "$FAKE_BIN/ip" <<'EOF'
#!/bin/bash
if [[ " $* " == *" route "* ]]; then
    echo "default via 192.0.2.1 dev ${FAKE_DEFAULT_ROUTE_IF:-eth0}"
    exit 0
fi
cat <<'IPS'
1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 192.0.2.10/24 brd 192.0.2.255 scope global eth0
3: wlan0    inet 192.0.2.77/24 brd 192.0.2.255 scope global wlan0
4: docker0    inet 198.51.100.1/24 brd 198.51.100.255 scope global docker0
5: veth1a2b3c    inet 198.51.100.9/24 scope global veth1a2b3c
IPS
EOF
printf '#!/bin/bash\necho testboat.example\n' > "$FAKE_BIN/hostname"
chmod +x "$FAKE_BIN/ss" "$FAKE_BIN/ip" "$FAKE_BIN/hostname"
write_ss() {
    { printf 'State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n'
      for socket in "$@"; do printf 'LISTEN 0      4096   %s      0.0.0.0:*\n' "$socket"; done; } > "$TEST_ROOT/ss.txt"
}
export FAKE_SS_FILE="$TEST_ROOT/ss.txt"
write_ss '*:9876' '[::]:9877' 0.0.0.0:9878 127.0.0.1:8086 127.0.0.1:9090 127.0.0.1:1883 127.0.0.1:8780

# Fake mountpoint: only paths listed (one per line) in $FAKE_MOUNTS are mounted. With
# FAKE_MOUNT_AFTER=N the path FAKE_MOUNT_PATH reports "mounted" from its (N+1)th check on.
cat > "$FAKE_BIN/mountpoint" <<'EOF'
#!/bin/bash
path=${2:-$1}
if [ -n "${FAKE_MOUNT_AFTER:-}" ] && [ "$path" = "${FAKE_MOUNT_PATH:-}" ]; then
    count=$(cat "$FAKE_MOUNT_COUNT" 2>/dev/null || echo 0)
    count=$((count + 1))
    echo "$count" > "$FAKE_MOUNT_COUNT"
    [ "$count" -le "$FAKE_MOUNT_AFTER" ] || exit 0
fi
[ -n "${FAKE_MOUNTS:-}" ] && grep -Fxq -- "$path" "$FAKE_MOUNTS"
EOF
# Fake mount, findmnt and lsblk log their arguments; mount marks the last argument as mounted.
cat > "$FAKE_BIN/mount" <<EOF
#!/bin/bash
echo "mount \$*" >> "$TEST_ROOT/mount.log"
[ -z "\${FAKE_MOUNT_FAIL:-}" ] || { echo "mount: fake failure" >&2; exit 32; }
echo "\${*: -1}" >> "\$FAKE_MOUNTS"
# FAKE_MOUNT_CHOWN=uid hands the new mount root to that user; FAKE_MOUNT_LINK=1 puts a symbolic link in it.
[ -z "\${FAKE_MOUNT_CHOWN:-}" ] || chown "\$FAKE_MOUNT_CHOWN" "\${*: -1}"
if [ -n "\${FAKE_MOUNT_LINK:-}" ]; then ln -s /tmp "\${*: -1}/backups"; fi
EOF
# Fake umount logs its arguments and drops the folder from the mounted list.
cat > "$FAKE_BIN/umount" <<EOF
#!/bin/bash
echo "umount \$*" >> "$TEST_ROOT/mount.log"
grep -Fvx -- "\${*: -1}" "\$FAKE_MOUNTS" > "\$FAKE_MOUNTS.new" || true
mv "\$FAKE_MOUNTS.new" "\$FAKE_MOUNTS"
EOF
cat > "$FAKE_BIN/findmnt" <<EOF
#!/bin/bash
echo "findmnt \$*" >> "$TEST_ROOT/findmnt.log"
case " \$* " in
    *" --fstab "*) grep -Fxq -- "\${*: -1}" "\${FAKE_FSTAB:-/dev/null}" ;;
    # The UUID of the filesystem mounted at a folder: the drive that backup-drive mount chose, unless the test says otherwise.
    *" -o UUID "*) printf '%s\n' "\${FAKE_MOUNT_UUID:-1111-aaaa}" ;;
    *" --target "*) awk -v t="\${*: -1}" '\$1 == t {print \$2}' "\${FAKE_FINDMNT_SOURCES:-/dev/null}" ;;
esac
EOF
cat > "$FAKE_BIN/lsblk" <<EOF
#!/bin/bash
echo "lsblk \$*" >> "$TEST_ROOT/lsblk.log"
cat "\${FAKE_LSBLK:-/dev/null}"
EOF
# Fake df reports FAKE_DF_FREE KiB free when set.
cat > "$FAKE_BIN/df" <<EOF
#!/bin/bash
echo "df \$*" >> "$TEST_ROOT/df.log"
[ -z "\${FAKE_DF_HOOK:-}" ] || eval "\$FAKE_DF_HOOK"
if [ -n "\${FAKE_DF_FREE:-}" ]; then
    printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nfake 1000 0 %s 0%% /\n' "\$FAKE_DF_FREE"
    exit 0
fi
PATH=\$(printf '%s' "\$PATH" | tr ':' '\n' | grep -vxF "$FAKE_BIN" | paste -sd:)
exec df "\$@"
EOF
# Fake du fails like a timeout (exit 124) when FAKE_DU_TIMEOUT is set.
cat > "$FAKE_BIN/du" <<EOF
#!/bin/bash
[ -z "\${FAKE_DU_TIMEOUT:-}" ] || exit 124
PATH=\$(printf '%s' "\$PATH" | tr ':' '\n' | grep -vxF "$FAKE_BIN" | paste -sd:)
exec du "\$@"
EOF
chmod +x "$FAKE_BIN/du"
chmod +x "$FAKE_BIN/umount" "$FAKE_BIN/mountpoint" "$FAKE_BIN/mount" "$FAKE_BIN/findmnt" "$FAKE_BIN/lsblk" "$FAKE_BIN/df"
# The installed, root-owned prompt library the controller sources.
LIBEXEC_TEST="$SYSTEM_ROOT/usr/local/libexec/vesselstack"
install -d -m 0755 "$LIBEXEC_TEST"
install -m 0644 "$REPO_ROOT/scripts/lib/remediate.sh" "$LIBEXEC_TEST/remediate.sh"
install -m 0755 "$REPO_ROOT/scripts/lib/restore_journal.py" "$LIBEXEC_TEST/restore_journal.py"
# The settings loader and strict parser, where install.sh puts them (the controller reads the settings with them).
install -m 0644 "$REPO_ROOT/scripts/lib/env-load.sh" "$LIBEXEC_TEST/env-load.sh"
install -m 0644 "$REPO_ROOT/common/env_file.py" "$LIBEXEC_TEST/env_file.py"
export FAKE_MOUNT_COUNT="$TEST_ROOT/mount-count"
: > "$TEST_ROOT/mounts"
printf 'unit one\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
printf '#!/bin/sh\necho ctl-one\n' > "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl"
# The firewall stub only logs its arguments next to the other fakes' calls.
# shellcheck disable=SC2016  # The stub expands $* when it runs, not here.
printf '#!/bin/sh\necho "vesselstack-firewall $*" >> "%s"\n' "$FAKE_BIN/calls.log" > "$SYSTEM_ROOT/usr/local/sbin/vesselstack-firewall"
chmod +x "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" "$SYSTEM_ROOT/usr/local/sbin/vesselstack-firewall"
install -d "$SYSTEM_ROOT/etc/vesselstack"
printf 'UPDATE_KEY=one\n' > "$SYSTEM_ROOT/etc/vesselstack/update.env"
# Emitted into the fakes that simulate a power cut: kill_caller kills the restore process (vesselstackctl)
# with SIGKILL. The restore runs bounded steps as `timeout -k 30 <rem>s <cmd>`, so the fake's parent can be
# `timeout`: walk up past timeout/gtimeout to the controller, close every inherited descriptor above 2 (the
# lifecycle lock among them) so the orphan cannot hold the flock, then kill the controller and the timeouts.
# shellcheck disable=SC2016
KILL_CALLER_FN='
kill_caller_parent() {
    local stat
    if [ -r "/proc/$1/stat" ]; then
        stat=$(cat "/proc/$1/stat" 2>/dev/null) || return 1
        kc_comm=${stat#*(}; kc_comm=${kc_comm%)*}
        stat=${stat##*) }
        read -r _ kc_ppid _ <<< "$stat"
    else
        kc_ppid=$(ps -o ppid= -p "$1" 2>/dev/null | tr -d " ") || return 1
        kc_comm=$(ps -o comm= -p "$1" 2>/dev/null) || return 1
        kc_comm=${kc_comm##*/}
    fi
    [[ $kc_ppid =~ ^[0-9]+$ ]]
}
kill_caller() {
    local pid=$PPID timeouts="" fdpath fd p
    while [ "$pid" -gt 1 ] && kill_caller_parent "$pid"; do
        case "$kc_comm" in timeout|gtimeout) timeouts="$timeouts $pid"; pid=$kc_ppid ;; *) break ;; esac
    done
    if [ -d "/proc/$$/fd" ]; then
        for fdpath in "/proc/$$/fd/"*; do
            fd=${fdpath##*/}
            [ "$fd" -gt 2 ] 2>/dev/null && eval "exec $fd>&-" 2>/dev/null
        done
    else
        for fd in $(seq 3 255); do eval "exec $fd>&-" 2>/dev/null; done
    fi
    [ "$pid" -gt 1 ] && kill -KILL "$pid"
    for p in $timeouts; do kill -KILL "$p" 2>/dev/null; done
    exit 137
}
'
# KILL_ON_INSTALLER lets a test kill the restore (the caller) at the moment the restored installer runs.
# shellcheck disable=SC2016
printf '#!/bin/bash\n%s\nif [ -n "${KILL_ON_INSTALLER:-}" ]; then kill_caller; fi\necho "$@" > "%s/installer-ran"\n' "$KILL_CALLER_FN" "$TEST_ROOT" > "$APP_ROOT/installer/install.sh"
chmod +x "$APP_ROOT/installer/install.sh"
chown 1234:1234 "$DATA_ROOT/state.txt"

run_ctl() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
        VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
        FAKE_MOUNTS="$TEST_ROOT/mounts" \
        "$REPO_ROOT/scripts/vesselstackctl" "$@"
}

# A stand-in for systemd-run, used only through VESSELSTACK_TEST_SYSTEMD_RUN (the controller never runs a real
# systemd-run under a test root). It checks the arguments the restore passes and starts the command the way a
# transient unit starts one: a new session, default signal handling, and no environment but PATH (plus the
# FAKE_* and KILL_* settings of this script's own test doubles, which are not VesselStack settings).
RESTORE_LAUNCHER="$TEST_ROOT/systemd-run-stub"
cat > "$RESTORE_LAUNCHER" <<'EOF'
#!/usr/bin/env python3
import os, signal, sys
args = sys.argv[1:]
with open(os.environ["LAUNCHER_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")
for need in ("--unit=run-vesselstack-restore", "--collect", "--quiet", "Type=exec", "KillMode=mixed", "TimeoutStopSec=10min",
             "After=docker.service", "IgnoreOnIsolate=yes"):
    if need not in args:
        print("launcher stub: missing " + need, file=sys.stderr)
        sys.exit(98)
if "--wait" in args or "--pipe" in args:
    print("launcher stub: --wait and --pipe are not allowed", file=sys.stderr)
    sys.exit(98)
cmd = args[args.index("/bin/bash"):]
env = {"PATH": os.environ["PATH"]}
env.update({k: v for k, v in os.environ.items() if k.startswith(("FAKE_", "KILL_"))})
if os.fork() == 0:
    os.setsid()
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    os.execve("/bin/bash", cmd, env)
EOF
chmod +x "$RESTORE_LAUNCHER"
# The same as run_ctl, but a restore is handed to a background worker started by the stub above.
run_ctl_detached() {
    LAUNCHER_LOG="$TEST_ROOT/launcher.log" VESSELSTACK_TEST_SYSTEMD_RUN="$RESTORE_LAUNCHER" \
        VESSELSTACK_RESTORE_FOLLOW_INTERVAL=0.2 VESSELSTACK_RESTORE_DEAD_GRACE=2 run_ctl "$@"
}

# Telemetry is opt-out at start time as well as install time: disabling it must
# clean up both schedules and any legacy one-shot services, while preserving the
# existing start path when enabled.  This uses the production start_stack path
# and only the fake systemctl above; no host services are touched.
set_telemetry_flag() {
    if grep -q '^TELEMETRY_INDEXER_ENABLE=' "$APP_ROOT/config/vesselstack.env"; then
        sed -i "s/^TELEMETRY_INDEXER_ENABLE=.*/TELEMETRY_INDEXER_ENABLE=$1/" "$APP_ROOT/config/vesselstack.env"
    else
        printf 'TELEMETRY_INDEXER_ENABLE=%s\n' "$1" >> "$APP_ROOT/config/vesselstack.env"
    fi
}
# Firewall off: start disables the firewall units that an earlier configuration left enabled (the fake
# systemctl reports every unit enabled) and removes the rules, so they do not come back at boot.
sed -i '/^VESSELSTACK_FIREWALL_ENABLE=/d' "$APP_ROOT/config/vesselstack.env"
printf 'VESSELSTACK_FIREWALL_ENABLE=false\n' >> "$APP_ROOT/config/vesselstack.env"
: > "$FAKE_BIN/calls.log"
run_ctl start >/dev/null
for fw_unit in vesselstack-firewall.service vesselstack-firewall-early.service; do
    grep -qx "systemctl disable --now $fw_unit" "$FAKE_BIN/calls.log" || { echo "start left $fw_unit enabled with the firewall off" >&2; exit 1; }
done
grep -qx 'vesselstack-firewall remove' "$FAKE_BIN/calls.log" || { echo 'start did not remove the firewall rules with the firewall off' >&2; exit 1; }
if grep -q '^systemctl enable.* vesselstack-firewall' "$FAKE_BIN/calls.log"; then echo 'start enabled the disabled firewall' >&2; exit 1; fi
sed -i '/^VESSELSTACK_FIREWALL_ENABLE=/d' "$APP_ROOT/config/vesselstack.env"
set_telemetry_flag true
: > "$FAKE_BIN/calls.log"
run_ctl start >/dev/null
grep -qx 'systemctl start vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer' "$FAKE_BIN/calls.log"

# Home Assistant history readiness before the telemetry timers (wait_ha_history_ready). The fake curl above
# answers the unauthenticated /api/history/period probe from FAKE_HA_HISTORY_CODES.
history_probes() { cat "$FAKE_BIN/history-probe.count" 2>/dev/null || echo 0; }
history_reset() { : > "$FAKE_BIN/calls.log"; rm -f "$FAKE_BIN/history-probe.count"; }
timers_cmd='systemctl start vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer'
export VESSELSTACK_HA_READY_INTERVAL=0
# Ready on the first poll: one probe, no WARN, timers started.
history_reset
run_ctl start >"$TEST_ROOT/ready.out" 2>"$TEST_ROOT/ready.err"
test "$(history_probes)" -eq 1
grep -q 'Home Assistant history API ready' "$TEST_ROOT/ready.out"
if grep -q 'WARN: Home Assistant' "$TEST_ROOT/ready.err"; then echo 'ready history API warned' >&2; exit 1; fi
grep -qx "$timers_cmd" "$FAKE_BIN/calls.log"
# Ready after three polls (404 while the history integration loads, then 401).
history_reset
FAKE_HA_HISTORY_CODES='404 000 401' run_ctl start >"$TEST_ROOT/ready.out" 2>"$TEST_ROOT/ready.err"
test "$(history_probes)" -eq 3
grep -q 'Home Assistant history API ready' "$TEST_ROOT/ready.out"
grep -qx "$timers_cmd" "$FAKE_BIN/calls.log"
# Never ready: bounded, a WARN on stderr, and the timers are still started (the start itself succeeds).
history_reset
VESSELSTACK_HA_READY_TIMEOUT=1 FAKE_HA_HISTORY_CODES=404 run_ctl start >"$TEST_ROOT/ready.out" 2>"$TEST_ROOT/ready.err"
# SECONDS is integer-valued, so the first probe can consume the first tick before the timeout is measured.
test "$(history_probes)" -ge 1
grep -q "WARN: Home Assistant's history API did not answer within 1 s (last HTTP status: 404)" "$TEST_ROOT/ready.err"
grep -qx "$timers_cmd" "$FAKE_BIN/calls.log"
# Home Assistant disabled as a component, or the wait set to 0: no probe at all.
history_reset
VESSELSTACK_HA_READY_TIMEOUT=0 FAKE_HA_HISTORY_CODES=404 run_ctl start >/dev/null 2>&1
test "$(history_probes)" -eq 0
grep -qx "$timers_cmd" "$FAKE_BIN/calls.log"
history_reset
printf 'VESSELSTACK_DISABLED_COMPONENTS=homeassistant\n' >> "$APP_ROOT/config/vesselstack.env"
FAKE_HA_HISTORY_CODES=404 run_ctl start >/dev/null 2>&1
sed -i '/^VESSELSTACK_DISABLED_COMPONENTS=/d' "$APP_ROOT/config/vesselstack.env"
test "$(history_probes)" -eq 0
grep -qx "$timers_cmd" "$FAKE_BIN/calls.log"
unset VESSELSTACK_HA_READY_INTERVAL
# install.sh carries the same function as vesselstackctl, and calls it right before starting the timers.
extract_ha_wait() { sed -n '/^wait_ha_history_ready() {$/,/^}$/p' "$1"; }
test -n "$(extract_ha_wait "$REPO_ROOT/install.sh")"
test "$(extract_ha_wait "$REPO_ROOT/install.sh")" = "$(extract_ha_wait "$REPO_ROOT/scripts/vesselstackctl")"
grep -B1 '^        systemctl start vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer$' "$REPO_ROOT/install.sh" | grep '^        wait_ha_history_ready$' >/dev/null

set_telemetry_flag false
history_reset
run_ctl start >/dev/null
telemetry_stops=$(grep '^systemctl stop vesselstack-telemetry-' "$FAKE_BIN/calls.log")
test "$(printf '%s\n' "$telemetry_stops" | sed -n '1p')" = 'systemctl stop vesselstack-telemetry-sample.timer'
test "$(printf '%s\n' "$telemetry_stops" | sed -n '2p')" = 'systemctl stop vesselstack-telemetry-indexer.timer'
test "$(printf '%s\n' "$telemetry_stops" | sed -n '3p')" = 'systemctl stop vesselstack-telemetry-sample.service'
test "$(printf '%s\n' "$telemetry_stops" | sed -n '4p')" = 'systemctl stop vesselstack-telemetry-indexer.service'
if grep -q '^systemctl start vesselstack-telemetry-' "$FAKE_BIN/calls.log"; then
    echo 'disabled telemetry start path started a telemetry unit' >&2
    exit 1
fi
if [ "$(history_probes)" -ne 0 ]; then echo 'telemetry disabled but Home Assistant history was probed' >&2; exit 1; fi

export FAKE_SYSTEMCTL_NOT_FOUND_UNITS='vesselstack-telemetry-sample.service vesselstack-telemetry-indexer.service'
: > "$FAKE_BIN/calls.log"
run_ctl start >/dev/null
test "$(grep -c '^systemctl stop vesselstack-telemetry-.*\.timer$' "$FAKE_BIN/calls.log")" -eq 2
test "$(grep -c '^systemctl stop vesselstack-telemetry-.*\.service$' "$FAKE_BIN/calls.log")" -eq 0
unset FAKE_SYSTEMCTL_NOT_FOUND_UNITS

export FAKE_SYSTEMCTL_FAIL_STOP_UNIT=vesselstack-telemetry-indexer.timer
if run_ctl start >/dev/null 2>&1; then
    echo 'disabled telemetry start path hid a stop failure' >&2
    exit 1
fi
unset FAKE_SYSTEMCTL_FAIL_STOP_UNIT
set_telemetry_flag true

# The administration panel listener is an explicit, isolated change. Dry runs and
# invalid arguments are inert; applying it updates both bind files and restarts
# only the panel service, while preserving its token and port.
panel_before=$(sha256sum "$APP_ROOT/config/control-panel.env")
if run_ctl panel-access lan --dry-run >/dev/null 2>&1; then :; else
    echo 'panel-access dry-run failed' >&2; exit 1
fi
[ "$(sha256sum "$APP_ROOT/config/control-panel.env")" = "$panel_before" ] || {
    echo 'panel-access dry-run changed the panel config' >&2; exit 1;
}
if run_ctl panel-access invalid >/dev/null 2>&1; then
    echo 'panel-access accepted an invalid mode' >&2; exit 1
fi
: > "$TEST_ROOT/panel-calls.log"
export FAKE_CALL_LOG="$TEST_ROOT/panel-calls.log"
run_ctl panel-access lan >/dev/null
grep -qx 'systemctl restart vesselstack-control-panel.service' "$TEST_ROOT/panel-calls.log"
if grep -Eqv '^systemctl restart vesselstack-control-panel.service$|^docker compose .* (ps --status running --quiet homepage$|exec -T homepage node -e )' "$TEST_ROOT/panel-calls.log"; then
    echo 'panel-access made an unexpected service call' >&2
    exit 1
fi
grep -q '^CONTROL_PANEL_HOST=0.0.0.0$' "$APP_ROOT/config/vesselstack.env"
grep -q '^CONTROL_PANEL_HOST=0.0.0.0$' "$APP_ROOT/config/control-panel.env"
grep -q '^CONTROL_PANEL_PORT=8780$' "$APP_ROOT/config/control-panel.env"
grep -q '^CONTROL_PANEL_TOKEN=test-panel-token$' "$APP_ROOT/config/control-panel.env"
run_ctl panel-access local >/dev/null
grep -q '^CONTROL_PANEL_HOST=127.0.0.1$' "$APP_ROOT/config/vesselstack.env"
grep -q '^CONTROL_PANEL_HOST=127.0.0.1$' "$APP_ROOT/config/control-panel.env"
unset FAKE_CALL_LOG

# A failed first restart restores both complete files (including 0600 modes) and
# attempts the old restart. The failure is surfaced to the caller.
before_env=$(sha256sum "$APP_ROOT/config/vesselstack.env")
before_panel=$(sha256sum "$APP_ROOT/config/control-panel.env")
before_env_mode=$(stat -c '%a' "$APP_ROOT/config/vesselstack.env")
before_panel_mode=$(stat -c '%a' "$APP_ROOT/config/control-panel.env")
: > "$TEST_ROOT/restart-calls.log"
export FAKE_CALL_LOG="$TEST_ROOT/restart-calls.log" FAKE_SYSTEMCTL_FAIL_ONCE=1 FAKE_SYSTEMCTL_FAIL_MARKER="$TEST_ROOT/restart-failed"
if run_ctl panel-access lan >/dev/null 2>&1; then
    echo 'panel-access hid a failed restart' >&2; exit 1
fi
[ "$before_env" = "$(sha256sum "$APP_ROOT/config/vesselstack.env")" ]
[ "$before_panel" = "$(sha256sum "$APP_ROOT/config/control-panel.env")" ]
[ "$before_env_mode" = "$(stat -c '%a' "$APP_ROOT/config/vesselstack.env")" ]
[ "$before_panel_mode" = "$(stat -c '%a' "$APP_ROOT/config/control-panel.env")" ]
test "$(grep -c '^systemctl restart vesselstack-control-panel.service$' "$TEST_ROOT/restart-calls.log")" -eq 2
unset FAKE_CALL_LOG FAKE_SYSTEMCTL_FAIL_ONCE FAKE_SYSTEMCTL_FAIL_MARKER

# Unsafe config paths and missing tokens are refused before any write.
mv "$APP_ROOT/config/control-panel.env" "$APP_ROOT/config/control-panel.env.real"
ln -s control-panel.env.real "$APP_ROOT/config/control-panel.env"
if run_ctl panel-access lan >/dev/null 2>&1; then echo 'panel-access followed a config symlink' >&2; exit 1; fi
rm "$APP_ROOT/config/control-panel.env"
mv "$APP_ROOT/config/control-panel.env.real" "$APP_ROOT/config/control-panel.env"
cp -p "$APP_ROOT/config/control-panel.env" "$TEST_ROOT/control-panel.env.saved"
sed -i '/^CONTROL_PANEL_TOKEN=/d' "$APP_ROOT/config/control-panel.env"
if run_ctl panel-access lan >/dev/null 2>&1; then echo 'panel-access accepted a missing token' >&2; exit 1; fi
mv "$TEST_ROOT/control-panel.env.saved" "$APP_ROOT/config/control-panel.env"

install -d -m 0750 -o 65534 -g 65534 "$DATA_ROOT/prometheus"
printf 'tsdb\n' > "$DATA_ROOT/prometheus/lifecycle-marker"
# node_modules/.bin style relative links and a hard link: the backup must keep the link text as it is
# (0.9.1 and earlier stored "vesselstack-backup/../pkg/..." because GNU tar's transform also hit link targets).
LINK_NM="$DATA_ROOT/signalk/node_modules"
install -d "$LINK_NM/js-yaml/bin" "$LINK_NM/.bin"
printf 'js-yaml\n' > "$LINK_NM/js-yaml/bin/js-yaml.js"
ln -s ../js-yaml/bin/js-yaml.js "$LINK_NM/.bin/js-yaml"
ln "$LINK_NM/js-yaml/bin/js-yaml.js" "$LINK_NM/js-yaml/bin/hard.js"
check_restored_links() {
    [ "$(readlink "$LINK_NM/.bin/js-yaml")" = ../js-yaml/bin/js-yaml.js ] || {
        echo "$1: restored .bin link has the wrong target: $(readlink "$LINK_NM/.bin/js-yaml")" >&2; exit 1; }
    grep -qx 'js-yaml' "$LINK_NM/.bin/js-yaml" || { echo "$1: restored .bin link does not resolve" >&2; exit 1; }
    if [ "$(stat -c %h "$LINK_NM/js-yaml/bin/hard.js")" != 2 ] || \
       [ "$(stat -c %i "$LINK_NM/js-yaml/bin/hard.js")" != "$(stat -c %i "$LINK_NM/js-yaml/bin/js-yaml.js")" ]; then
        echo "$1: the hard link was not restored as a hard link" >&2; exit 1
    fi
}
archive=$(run_ctl backup "$BACKUP_ROOT" | tail -n 1)
link_listing=$(tar -tvzf "$archive")
grep -q '/signalk/node_modules/\.bin/js-yaml -> \.\./js-yaml/bin/js-yaml\.js$' <<<"$link_listing" || {
    echo 'The backup did not keep the relative symbolic link target' >&2
    grep -- ' -> ' <<<"$link_listing" >&2 || true
    exit 1
}
if grep -q -- '-> vesselstack-backup/' <<<"$link_listing"; then
    echo 'The backup prefixed a symbolic link target' >&2
    exit 1
fi
if ! grep -Eq "/signalk/node_modules/js-yaml/bin/(hard|js-yaml)\.js link to vesselstack-backup/${DATA_ROOT#/}/signalk/node_modules/js-yaml/bin/(js-yaml|hard)\.js$" <<<"$link_listing"; then
    echo 'The backup hard link does not name a prefixed member' >&2
    exit 1
fi
# The listing goes to a variable first: `tar -t | grep -q` under pipefail fails with SIGPIPE whenever grep
# matches early in a listing longer than one pipe write (which entry comes first depends on the filesystem).
prometheus_listing=$(tar -tzf "$archive")
grep -q '/prometheus/lifecycle-marker$' <<<"$prometheus_listing" || {
    echo 'Backup is missing the Prometheus data directory' >&2
    exit 1
}
[ -s "$archive" ]
[ -s "$archive.sha256" ]
run_ctl verify-backup "$archive" | grep -q 'Backup verified'

# NOTE: the next three blocks were written without being executed (they need Linux and root).
# A failed service query aborts the backup before anything is stopped.
: > "$FAKE_BIN/calls.log"
if FAKE_COMPOSE_PS_FAIL=1 run_ctl backup "$BACKUP_ROOT" >/dev/null 2>"$TEST_ROOT/ps-fail.err"; then
    echo 'Backup succeeded although the running-service query failed' >&2
    exit 1
fi
grep -q 'Nothing was stopped' "$TEST_ROOT/ps-fail.err" || {
    echo 'The failed service query did not say that nothing was stopped' >&2
    exit 1
}
if grep -Eq 'docker compose.* (down|stop|rm)( |$)' "$FAKE_BIN/calls.log"; then
    echo 'Backup stopped the stack after the running-service query failed' >&2
    exit 1
fi
# A selected service that is restarting (not running) is brought back; a restarting name the configuration
# does not select is not (backup_restart_stack keeps only selected components, as resume does).
: > "$FAKE_BIN/calls.log"
FAKE_COMPOSE_RUNNING='influxdb grafana prometheus mosquitto homepage' \
    FAKE_COMPOSE_RESTARTING=$'homeassistant\nflapping-service' run_ctl backup "$BACKUP_ROOT" >/dev/null || {
    echo 'Backup failed while a service was restarting' >&2
    exit 1
}
grep -Eq 'docker compose.* up -d .*homeassistant' "$FAKE_BIN/calls.log" || {
    echo 'Backup did not bring back the restarting selected service (homeassistant)' >&2
    exit 1
}
if grep -Eq 'docker compose.* up -d .*flapping-service' "$FAKE_BIN/calls.log"; then
    echo 'Backup started a restarting service that the configuration does not select (flapping-service)' >&2
    exit 1
fi
# Too little free space refuses before stopping (the newest archive in the folder sets the estimate).
: > "$FAKE_BIN/calls.log"
if FAKE_DF_FREE=1 run_ctl backup "$BACKUP_ROOT" >/dev/null 2>"$TEST_ROOT/space.err"; then
    echo 'Backup ran although the destination had no free space' >&2
    exit 1
fi
grep -q 'Refusing to back up: .* free but the archive needs' "$TEST_ROOT/space.err"
if grep -Eq 'docker compose.* (down|stop|rm)( |$)' "$FAKE_BIN/calls.log"; then
    echo 'Backup stopped the stack although the destination was too small' >&2
    exit 1
fi

# NOTE: the block below was written without being executed (it needs Linux and root).
# A normal backup leaves no pending restart record.
resume_record="$SYSTEM_ROOT/var/lib/vesselstack/resume-pending"
rm -f -- "$resume_record"
run_ctl backup "$BACKUP_ROOT" >/dev/null
[ ! -e "$resume_record" ]
# A reading index run that the backup cuts short is not left marked as failed; one that was not running is not touched.
if grep -q '^systemctl reset-failed vesselstack-telemetry-' "$FAKE_BIN/calls.log"; then
    echo 'A backup cleared the failed mark of a run it did not stop' >&2; exit 1
fi
: > "$FAKE_BIN/calls.log"
FAKE_SYSTEMCTL_ACTIVATING=vesselstack-telemetry-indexer.service run_ctl backup "$BACKUP_ROOT" >/dev/null
reset_line=$(grep -n -m1 '^systemctl reset-failed vesselstack-telemetry-indexer.service$' "$FAKE_BIN/calls.log" | cut -d: -f1 || true)
timer_line=$(grep -n -m1 '^systemctl start vesselstack-telemetry-indexer.timer$' "$FAKE_BIN/calls.log" | cut -d: -f1 || true)
[ -n "$reset_line" ] && [ -n "$timer_line" ] && [ "$reset_line" -lt "$timer_line" ] || {
    echo 'The backup did not clear the index run it stopped before restarting the timer' >&2; exit 1; }
if grep -qx 'systemctl reset-failed vesselstack-telemetry-sample.service' "$FAKE_BIN/calls.log"; then
    echo 'The backup cleared a sample run that was not running' >&2; exit 1
fi
# NOTE: the block below was written without being executed (it needs root); tests/test_can_lifecycle.py runs the same
# guard on the extracted functions as an ordinary user.
# SIGNALK_MODE=existing: a Signal K server VesselStack does not run reads the CAN interface. backup, restart and stop
# never stop vesselstack-socketcan.service (its ExecStop took the interface down under that server, whose NMEA 2000 data
# then stayed gone); with docker Signal K a restart still stops it after the containers.
cp -p "$APP_ROOT/config/vesselstack.env" "$TEST_ROOT/vesselstack.env.before-can"
printf 'SIGNALK_MODE=existing\nSOCKETCAN_ENABLE=true\nSOCKETCAN_INTERFACE=can0\n' >> "$APP_ROOT/config/vesselstack.env"
for can_command in backup restart stop; do
    : > "$FAKE_BIN/calls.log"
    can_args=()
    [ "$can_command" != backup ] || can_args=("$BACKUP_ROOT")
    run_ctl "$can_command" ${can_args[@]+"${can_args[@]}"} >/dev/null 2>"$TEST_ROOT/can-existing.err" || {
        cat "$TEST_ROOT/can-existing.err" >&2; echo "existing-mode $can_command failed" >&2; exit 1; }
    if grep -Eq '^systemctl (stop|restart|disable --now)( .*)? vesselstack-socketcan\.service' "$FAKE_BIN/calls.log"; then
        echo "existing-mode $can_command stopped vesselstack-socketcan.service under the external Signal K server" >&2
        grep 'socketcan' "$FAKE_BIN/calls.log" >&2; exit 1
    fi
done
grep -q 'was left up for the Signal K server' "$TEST_ROOT/can-existing.err" || {
    echo 'existing-mode stop did not say that the CAN interface was left up' >&2; exit 1; }
sed -i 's/^SIGNALK_MODE=existing$/SIGNALK_MODE=docker/' "$APP_ROOT/config/vesselstack.env"
: > "$FAKE_BIN/calls.log"
run_ctl restart >/dev/null 2>&1 || { echo 'docker-mode restart with SocketCAN failed' >&2; exit 1; }
down_line=$(grep -n -m1 '^docker compose.* down$' "$FAKE_BIN/calls.log" | cut -d: -f1 || true)
can_line=$(grep -n -m1 '^systemctl stop vesselstack-socketcan.service$' "$FAKE_BIN/calls.log" | cut -d: -f1 || true)
if [ -z "$down_line" ] || [ -z "$can_line" ] || [ "$down_line" -ge "$can_line" ]; then
    echo 'docker-mode restart no longer stops vesselstack-socketcan.service after the containers' >&2
    exit 1
fi
cp -p "$TEST_ROOT/vesselstack.env.before-can" "$APP_ROOT/config/vesselstack.env"
# A backup killed right after `compose down` leaves the record naming what was running (the fake docker lists six
# services), and `resume` starts exactly those and removes the record.
: > "$FAKE_BIN/calls.log"
if FAKE_KILL_ON_DOWN=1 run_ctl backup "$BACKUP_ROOT" >/dev/null 2>&1; then
    echo 'A killed backup reported success' >&2
    exit 1
fi
[ -f "$resume_record" ]
grep -qx 'mode=recorded' "$resume_record"
grep -qx 'operation=backup' "$resume_record"
grep -qx 'compose_services=homeassistant,influxdb,grafana,prometheus,mosquitto,homepage' "$resume_record"
if grep -Eq 'docker compose.* up -d' "$FAKE_BIN/calls.log"; then
    echo 'A killed backup restarted the stack by itself' >&2
    exit 1
fi
: > "$FAKE_BIN/calls.log"
run_ctl resume >/dev/null
[ ! -e "$resume_record" ]
resume_ups=$(grep -E 'docker compose.* up -d' "$FAKE_BIN/calls.log")
[ "$(printf '%s\n' "$resume_ups" | wc -l)" -eq 1 ]
case "$resume_ups" in
    *' up -d homeassistant influxdb grafana prometheus mosquitto homepage') ;;
    *) echo "resume did not start exactly the recorded services: $resume_ups" >&2; exit 1 ;;
esac
nothing_out=$(run_ctl resume 2>&1)  # not a pipe: grep -q would SIGPIPE the controller under pipefail
grep -q 'Nothing to resume' <<<"$nothing_out"
# A failing InfluxDB does not keep the rest of the boat dark: everything else is started, the command fails and
# the pending restart record stays, also through a boot retry.
for influx_fault in FAKE_BOOTSTRAP_FAIL=1 FAKE_UP_FAIL=influxdb; do
    : > "$FAKE_BIN/calls.log"
    if (export "${influx_fault?}"; run_ctl restart) >/dev/null 2>"$TEST_ROOT/influx.err"; then
        echo "restart succeeded although InfluxDB failed ($influx_fault)" >&2
        exit 1
    fi
    grep -q 'ERROR: InfluxDB did not start' "$TEST_ROOT/influx.err"
    for started_unit in vesselstack-chat.service vesselstack-control-panel.service; do
        grep -qx "systemctl start $started_unit" "$FAKE_BIN/calls.log" || {
            echo "A failing InfluxDB kept $started_unit down ($influx_fault)" >&2; exit 1; }
    done
    # A `compose up` that does not name InfluxDB started the other containers.
    grep -E 'docker compose.* up -d .*homeassistant' "$FAKE_BIN/calls.log" | grep -vqw influxdb || [[ $influx_fault != FAKE_UP_FAIL=* ]]
    grep -qx 'mode=full' "$resume_record"
    if (export "${influx_fault?}"; run_ctl resume --boot) >/dev/null 2>&1; then
        echo "resume succeeded although InfluxDB failed ($influx_fault)" >&2
        exit 1
    fi
    grep -qx 'attempts=1' "$resume_record"
    run_ctl resume >/dev/null
    [ ! -e "$resume_record" ]
done
# A failure that is not InfluxDB's still ends the start there.
: > "$FAKE_BIN/calls.log"
if FAKE_UP_FAIL=grafana run_ctl start >/dev/null 2>&1; then
    echo 'start succeeded although compose failed' >&2
    exit 1
fi
if grep -qx 'systemctl start vesselstack-chat.service' "$FAKE_BIN/calls.log"; then
    echo 'start carried on after a failure that was not InfluxDB' >&2
    exit 1
fi
# A scheduled run removes an orphaned scheduled archive (no manifest) but never a manual one.
orphan_dir="$TEST_ROOT/orphan-backups"
install -d -m 0700 "$orphan_dir"
orphan="$orphan_dir/vesselstack-scheduled-20200101T000000Z-1.tar.gz"
manual="$orphan_dir/vesselstack-20200101T000000Z-1.tar.gz"
printf 'partial' > "$orphan"; printf 'partial' > "$manual"
touch -d '3 days ago' "$orphan" "$manual"
# The settings file wins over the environment, so the scratch folder goes into an edited copy of it.
orphan_env="$TEST_ROOT/orphan-vesselstack.env"
sed -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=$orphan_dir|" "$APP_ROOT/config/vesselstack.env" > "$orphan_env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
    VESSELSTACK_ENV="$orphan_env" FAKE_MOUNTS="$TEST_ROOT/mounts" VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK=true \
    "$REPO_ROOT/scripts/vesselstackctl" backup --scheduled >/dev/null
test ! -e "$orphan"
test -e "$manual"
rm -rf -- "$orphan_dir" "$orphan_env"

# `update` passes offline mode through to the release's install.sh (flag or env).
UPDATE_SOURCE="$TEST_ROOT/update-source"
install -d "$UPDATE_SOURCE"
printf '#!/bin/bash\necho "$*" >> "%s/update-args"\n' "$TEST_ROOT" > "$UPDATE_SOURCE/install.sh"
chmod +x "$UPDATE_SOURCE/install.sh"
run_ctl update "$UPDATE_SOURCE" >/dev/null
test "$(wc -l < "$TEST_ROOT/update-args")" -eq 2
if grep -q -- '--offline' "$TEST_ROOT/update-args"; then
    echo 'update passed --offline without being asked' >&2
    exit 1
fi
grep -q -- '--dry-run' "$TEST_ROOT/update-args"
grep -q -- '--start' "$TEST_ROOT/update-args"
: > "$TEST_ROOT/update-args"
run_ctl update --offline "$UPDATE_SOURCE" >/dev/null
test "$(grep -c -- '--offline' "$TEST_ROOT/update-args")" -eq 2
: > "$TEST_ROOT/update-args"
VESSELSTACK_OFFLINE=true run_ctl update "$UPDATE_SOURCE" >/dev/null
test "$(grep -c -- '--offline' "$TEST_ROOT/update-args")" -eq 2
if VESSELSTACK_OFFLINE=maybe run_ctl update "$UPDATE_SOURCE" >/dev/null 2>&1; then
    echo 'update accepted an invalid VESSELSTACK_OFFLINE' >&2
    exit 1
fi
if run_ctl update --bogus "$UPDATE_SOURCE" >/dev/null 2>&1; then
    echo 'update accepted an unknown option' >&2
    exit 1
fi
# A failed installer prints how to retry and the exact archive of the backup just made, and it received
# that archive through VESSELSTACK_PREUPDATE_BACKUP; with no backup (skip) it says to look in the folder.
FAIL_SOURCE="$TEST_ROOT/update-fail-source"
install -d "$FAIL_SOURCE"
printf '9.9.9\n' > "$FAIL_SOURCE/VERSION"
cat > "$FAIL_SOURCE/install.sh" <<FAKE_INSTALLER
#!/bin/bash
case " \$* " in *" --dry-run "*) exit 0 ;; esac
printf '%s\\n' "\${VESSELSTACK_PREUPDATE_BACKUP-unset}" > "$TEST_ROOT/preupdate-env"
exit 1
FAKE_INSTALLER
chmod +x "$FAIL_SOURCE/install.sh"
rm -f "$TEST_ROOT/preupdate-env"
backups_before=$(find "$BACKUP_ROOT" -maxdepth 1 -name 'vesselstack-*.tar.gz' | sort)
if run_ctl update "$FAIL_SOURCE" >/dev/null 2>"$TEST_ROOT/update-fail.err"; then
    echo 'update succeeded although the installer failed' >&2
    exit 1
fi
new_archive=$(comm -13 <(printf '%s\n' "$backups_before") <(find "$BACKUP_ROOT" -maxdepth 1 -name 'vesselstack-*.tar.gz' | sort))
test "$(wc -l <<<"$new_archive")" -eq 1
# The backup an update makes has its own name, so it is pruned only against other pre-update backups.
case "${new_archive##*/}" in vesselstack-pre-update-*) ;; *) echo "pre-update backup has the wrong name: $new_archive" >&2; exit 1 ;; esac
test "$(cat "$TEST_ROOT/preupdate-env")" = "$new_archive"
grep -Fxq 'The update to 9.9.9 did not finish (see above). Your data is kept.' "$TEST_ROOT/update-fail.err"
grep -Fxq "Try again (for example once the network is back): sudo vesselstackctl update $FAIL_SOURCE" "$TEST_ROOT/update-fail.err"
grep -Fxq "Or go back to 0.3.0: sudo vesselstackctl restore $new_archive --yes" "$TEST_ROOT/update-fail.err"
rm -f "$TEST_ROOT/preupdate-env"
if run_ctl update --backup-choice=skip "$FAIL_SOURCE" >/dev/null 2>"$TEST_ROOT/update-fail.err"; then
    echo 'update (skip) succeeded although the installer failed' >&2
    exit 1
fi
test "$(cat "$TEST_ROOT/preupdate-env")" = unset
grep -Fxq 'Or go back: restore the newest vesselstack-*.tar.gz in your backup folder: sudo vesselstackctl restore FILE --yes' "$TEST_ROOT/update-fail.err"
grep -q 'did not finish' "$TEST_ROOT/update-fail.err"
if run_ctl backup "$DATA_ROOT/recursive-backups" >/dev/null 2>&1; then
    echo 'Backup accepted a destination inside the data tree' >&2
    exit 1
fi
archive_listing=$(tar -tzf "$archive")  # not piped into grep -q: SIGPIPE trips pipefail
if grep -q '/displays/.venv\|/displays/__pycache__' <<<"$archive_listing"; then
    echo 'Rebuildable displays virtual environment or bytecode was included in backup' >&2
    exit 1
fi
if grep -q '/build/' <<<"$archive_listing"; then
    echo 'Generated firmware build directories (with secrets) were included in backup' >&2
    exit 1
fi
if ! grep -q '/displays/bridge.py' <<<"$archive_listing"; then
    echo 'Displays sources are missing from the backup' >&2
    exit 1
fi
if grep -q '/boat-chat/.venv' <<<"$archive_listing"; then
    echo 'Rebuildable virtual environment was included in backup' >&2
    exit 1
fi
for extra in etc/systemd/system/vesselstack-chat.service usr/local/sbin/vesselstackctl \
    usr/local/sbin/vesselstack-firewall etc/vesselstack/update.env; do
    grep -q "${SYSTEM_ROOT#/}/$extra\$" <<<"$archive_listing" || {
        echo "Backup is missing $extra" >&2
        exit 1
    }
done

# /mnt and /media destinations must be mounted unless explicitly overridden.
unmounted=/mnt/vesselstack-lifecycle-test
trap 'rm -rf -- "$TEST_ROOT" "$unmounted"' EXIT

# The browser/update path uses the strict flag even when the general backup
# configuration permits unmounted destinations.  It must reject before any
# stack stop or archive creation, and the compatibility override must not
# weaken the strict flag.
strict_unmounted=/mnt/vesselstack-lifecycle-require-mounted
strict_calls="$TEST_ROOT/strict-backup-calls.log"
strict_config="$TEST_ROOT/vesselstack.env.before-strict-backup"
cp -p "$APP_ROOT/config/vesselstack.env" "$strict_config"
printf 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true\n' >> "$APP_ROOT/config/vesselstack.env"
: > "$strict_calls"
export FAKE_CALL_LOG="$strict_calls"
strict_before=$(sha256sum "$APP_ROOT/config/vesselstack.env")
if run_ctl backup --require-mounted "$strict_unmounted/backups" >/dev/null 2>&1; then
    echo 'Backup --require-mounted accepted an unmounted destination despite configuration override' >&2
    exit 1
fi
test ! -e "$strict_unmounted"
test "$(sha256sum "$APP_ROOT/config/vesselstack.env")" = "$strict_before"
test ! -s "$strict_calls"
if run_ctl backup --require-mounted --allow-unmounted "$strict_unmounted/backups" >/dev/null 2>&1; then
    echo 'Backup --require-mounted --allow-unmounted weakened the strict mount policy' >&2
    exit 1
fi
test ! -e "$strict_unmounted"
test ! -s "$strict_calls"

invalid_strict=/var/backups/vesselstack-lifecycle-require-mounted
if run_ctl backup --require-mounted "$invalid_strict" >/dev/null 2>&1; then
    echo 'Backup --require-mounted accepted a non-mounted /var/backups destination' >&2
    exit 1
fi
test ! -e "$invalid_strict"
test ! -s "$strict_calls"

# Canonicalize the CLI destination before mount checks or directory creation:
# traversal and a controlled symlink escape must not be accepted by a fake
# mountpoint or leave a destination behind.
raw_escape=/mnt/vesselstack-lifecycle-require-mounted/../../var/backups/vesselstack-raw-escape
if run_ctl backup --require-mounted "$raw_escape" >/dev/null 2>&1; then
    echo 'Backup accepted a canonical path traversal destination' >&2
    exit 1
fi
test ! -e /var/backups/vesselstack-raw-escape
link_parent="$TEST_ROOT/controlled-backup-link"
ln -s "$BACKUP_ROOT" "$link_parent"
if run_ctl backup --require-mounted "$link_parent/escape" >/dev/null 2>&1; then
    echo 'Backup accepted a controlled symlink destination escape' >&2
    exit 1
fi
test ! -e "$BACKUP_ROOT/escape"
cp -p "$strict_config" "$APP_ROOT/config/vesselstack.env"
unset FAKE_CALL_LOG

if run_ctl backup "$unmounted/backups" >/dev/null 2>&1; then
    echo 'Backup wrote to an unmounted /mnt destination' >&2
    exit 1
fi
test ! -e "$unmounted"
printf '%s\n' "$unmounted" > "$TEST_ROOT/mounts"
run_ctl backup "$unmounted/backups" >/dev/null
: > "$TEST_ROOT/mounts"
rm -rf -- "$unmounted"
override_archive=$(run_ctl backup --allow-unmounted "$unmounted/backups" 2>/dev/null | tail -n 1)
test -s "$override_archive"
rm -rf -- "$unmounted"

# ---- Unmounted backup drive: the interactive menu (needs root: the controller only sources a
# root-owned library). Answers come from VESSELSTACK_PROMPT_ANSWERS; nothing is stopped first.
if [ "$(id -u)" -eq 0 ]; then
    : > "$TEST_ROOT/mounts"
    LSBLK_JSON="$TEST_ROOT/lsblk.json"
    cat > "$LSBLK_JSON" <<EOF
{"blockdevices":[
 {"path":"/dev/mmcblk0","type":"disk","size":"58G","rm":false,"hotplug":false,"tran":null,"children":[
  {"path":"/dev/mmcblk0p1","type":"part","size":"512M","fstype":"vfat","uuid":"AAAA-0001","mountpoint":"/boot/firmware","rm":false},
  {"path":"/dev/mmcblk0p2","type":"part","size":"57G","fstype":"ext4","uuid":"sysroot","mountpoint":"/","rm":false}]},
 {"path":"/dev/nvme0n1","type":"disk","size":"500G","rm":false,"hotplug":false,"tran":"nvme","children":[
  {"path":"/dev/nvme0n1p1","type":"part","size":"500G","fstype":"ext4","uuid":"internal","mountpoint":null,"rm":false}]},
 {"path":"/dev/sda","type":"disk","size":"58G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sda1","type":"part","size":"58G","label":"BACKUP","fstype":"ext4","uuid":"1111-aaaa","mountpoint":null,"rm":true}]},
 {"path":"/dev/sdb","type":"disk","size":"29G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sdb1","type":"part","size":"29G","label":"CAMERA","fstype":"vfat","uuid":"2222-BBBB","mountpoint":null,"rm":true}]},
 {"path":"/dev/sdc","type":"disk","size":"100G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sdc1","type":"part","size":"90G","label":"SSD-SPARE","fstype":"ext4","uuid":"3333-cccc","mountpoint":null,"rm":true},
  {"path":"/dev/sdc2","type":"part","size":"10G","fstype":"ext4","uuid":"4444-dddd","mountpoint":null,"rm":true}]}
]}
EOF
    printf '/ /dev/mmcblk0p2\n%s /dev/sdc2\n' "$DATA_ROOT" > "$TEST_ROOT/findmnt-sources"
    : > "$TEST_ROOT/fstab"
    export FAKE_LSBLK="$LSBLK_JSON" FAKE_FSTAB="$TEST_ROOT/fstab" FAKE_FINDMNT_SOURCES="$TEST_ROOT/findmnt-sources" \
        FAKE_MOUNT_PATH="$unmounted"
    ask_ctl() {  # answers-file args...: the controller with a (scripted) terminal
        local answers=$1
        shift
        ( unset VESSELSTACK_NONINTERACTIVE; VESSELSTACK_PROMPT_ANSWERS=$answers run_ctl "$@" )
    }
    menu_run() {  # answers-text args...: sets MENU_RC, MENU_OUT (stdout) and MENU_ERR (stderr)
        local text=$1
        shift
        printf '%s' "$text" > "$TEST_ROOT/answers"
        : > "$TEST_ROOT/mount.log"
        : > "$TEST_ROOT/mounts"
        rm -f -- "$TEST_ROOT/mount-count"
        MENU_RC=0
        ask_ctl "$TEST_ROOT/answers" "$@" >"$TEST_ROOT/menu.out" 2>"$TEST_ROOT/menu.err" || MENU_RC=$?
        MENU_OUT=$(<"$TEST_ROOT/menu.out")
        MENU_ERR=$(<"$TEST_ROOT/menu.err")
    }
    want() {  # text: must appear on stderr
        grep -qF -- "$1" <<<"$MENU_ERR" || { echo "menu output lacks: $1" >&2; echo "$MENU_ERR" >&2; exit 1; }
    }
    refuse_text() {
        if grep -qF -- "$1" <<<"$MENU_ERR"; then echo "menu output must not contain: $1" >&2; echo "$MENU_ERR" >&2; exit 1; fi
    }
    rm -rf -- "$unmounted"
    menu_calls="$TEST_ROOT/menu-calls.log"
    export FAKE_CALL_LOG="$menu_calls"
    env_backup="$TEST_ROOT/vesselstack.env.before-menu"
    cp -p "$APP_ROOT/config/vesselstack.env" "$env_backup"
    env_hash=$(sha256sum "$APP_ROOT/config/vesselstack.env")

    # The menu text, and cancel / end of input change and stop nothing.
    : > "$menu_calls"
    menu_run $'c\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "The backup folder $unmounted/backups is on $unmounted, which is not mounted."
    want "Backing up now would put the archive on the system disk (SD card)."
    want "Nothing has been changed yet."
    want "[2] Choose a connected drive to mount at $unmounted"
    want "[3] I have plugged the drive in; check again"
    want "[4] Back up to the system disk this once (not recommended)"
    want "[c] Cancel the backup"
    refuse_text "[1] Mount"
    want "Cancelled. Nothing was changed."
    menu_run '' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "Cancelled. Nothing was changed."
    test ! -s "$menu_calls"
    test ! -s "$TEST_ROOT/mount.log"
    test ! -e "$unmounted"
    test "$(sha256sum "$APP_ROOT/config/vesselstack.env")" = "$env_hash"

    # [1] only with an /etc/fstab entry, and then a plain "mount -- DIR".
    menu_run $'1\nc\n' backup "$unmounted/backups"
    want "Please enter one of: 2, 3, 4, or c"
    test ! -s "$TEST_ROOT/mount.log"
    printf '%s\n' "$unmounted" > "$TEST_ROOT/fstab"
    : > "$menu_calls"
    menu_run $'1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want "[1] Mount $unmounted now (it is listed in /etc/fstab)"
    grep -qx -- "mount -- $unmounted" "$TEST_ROOT/mount.log"
    grep -qx -- "findmnt --fstab -n --mountpoint $unmounted" "$TEST_ROOT/findmnt.log"
    test -s "$MENU_OUT"
    : > "$TEST_ROOT/fstab"
    rm -rf -- "$unmounted"

    # A mount that fails shows the error and the menu again.
    printf '%s\n' "$unmounted" > "$TEST_ROOT/fstab"
    FAKE_MOUNT_FAIL=1 menu_run $'1\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "Could not mount $unmounted from /etc/fstab."
    : > "$TEST_ROOT/fstab"

    # [2]: only unmounted, removable, non-system ext4/exFAT drives; vfat is refused, never offered.
    : > "$menu_calls"
    menu_run $'2\n1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want '[1] /dev/sda1  58G  "BACKUP"  ext4'
    want "/dev/sdb1  29G  \"CAMERA\"  vfat -- vfat is not supported for backups; use ext4 (recommended) or exFAT"
    refuse_text "[2] /dev/sdb1"
    refuse_text "/dev/sdc1"
    refuse_text "/dev/sdc2"
    refuse_text "/dev/nvme0n1p1"
    refuse_text "/dev/mmcblk0"
    grep -qx -- "mount -t ext4 -o nodev,nosuid,noexec /dev/sda1 $unmounted" "$TEST_ROOT/mount.log"
    [ "$(wc -l < "$TEST_ROOT/mount.log")" -eq 1 ]
    want "It stays mounted until reboot. To mount it at boot, add this line to /etc/fstab:"
    want "UUID=1111-aaaa $unmounted ext4 nofail,noatime,nodev,nosuid,noexec 0 2"
    grep -q -- '-J -p -o PATH,TYPE,SIZE,LABEL,FSTYPE,UUID,MOUNTPOINT,RM,HOTPLUG,TRAN,PKNAME' "$TEST_ROOT/lsblk.log"
    test "$(stat -c %a "$unmounted")" = 700
    test -s "$MENU_OUT"
    grep -qx -- "$unmounted" "$TEST_ROOT/mounts"
    rm -rf -- "$unmounted"
    # Choosing the refused drive's number is not possible; "b" goes back to the menu.
    menu_run $'2\nb\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    test ! -s "$TEST_ROOT/mount.log"
    # No usable drive at all.
    printf '{"blockdevices":[]}\n' > "$TEST_ROOT/lsblk-empty.json"
    FAKE_LSBLK="$TEST_ROOT/lsblk-empty.json" menu_run $'2\nc\n' backup "$unmounted/backups"
    want "(none found)"
    want "Plug in a drive formatted as ext4"
    want "No unmounted USB drive was found. If your desktop already mounted the drive (for example under /media/<user>/...), unmount it first: sudo umount <path>."
    refuse_text "Already mounted elsewhere:"
    # A removable ext4 partition the desktop mounted elsewhere is named in the hint.
    cat > "$TEST_ROOT/lsblk-mounted.json" <<EOF
{"blockdevices":[
 {"path":"/dev/sde","type":"disk","size":"16G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sde1","type":"part","size":"16G","label":"USBSTICK","fstype":"ext4","uuid":"6666-ffff","mountpoint":"/media/pi/USBSTICK","rm":true}]}
]}
EOF
    FAKE_LSBLK="$TEST_ROOT/lsblk-mounted.json" menu_run $'2\nc\n' backup "$unmounted/backups"
    want "(none found)"
    want "Already mounted elsewhere:"
    want '/dev/sde1  16G  "USBSTICK"  ext4, mounted at /media/pi/USBSTICK'
    # A drive that /etc/fstab assigns to another mount point (a data SSD that failed to mount) is
    # not offered; one assigned to the backup folder's own mount point still is.
    printf 'UUID=1111-aaaa /srv/data ext4 defaults,nofail 0 2\n' > "$TEST_ROOT/fstab-other"
    VS_FSTAB_FILE="$TEST_ROOT/fstab-other" menu_run $'2\nc\n' backup "$unmounted/backups"
    want "/dev/sda1  58G  \"BACKUP\"  ext4 -- listed in /etc/fstab for /srv/data; not offered here"
    refuse_text "[1] /dev/sda1"
    printf 'LABEL=BACKUP /srv/data ext4 defaults 0 2\n' > "$TEST_ROOT/fstab-other"
    VS_FSTAB_FILE="$TEST_ROOT/fstab-other" menu_run $'2\nc\n' backup "$unmounted/backups"
    refuse_text "[1] /dev/sda1"
    printf 'UUID=1111-aaaa %s ext4 nofail 0 2\n' "$unmounted" > "$TEST_ROOT/fstab-other"
    VS_FSTAB_FILE="$TEST_ROOT/fstab-other" menu_run $'2\n1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want '[1] /dev/sda1  58G  "BACKUP"  ext4'
    rm -rf -- "$unmounted"

    # A drive mounted just now is checked before anything is written: a mount root owned by
    # another user, or a symbolic link on the drive, is refused (nothing created, no archive).
    FAKE_MOUNT_CHOWN=1234 menu_run $'2\n1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "the top folder of the newly mounted drive is not owned by root or can be changed by other users"
    test ! -e "$unmounted/backups"
    rm -rf -- "$unmounted"
    FAKE_MOUNT_LINK=1 menu_run $'2\n1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "on the newly mounted drive is a symbolic link"
    rm -rf -- "$unmounted"

    # An unlabeled partition keeps its columns (an empty LABEL must not shift the fields) and is
    # mounted with the right filesystem type and device.
    cat > "$TEST_ROOT/lsblk-nolabel.json" <<EOF
{"blockdevices":[
 {"path":"/dev/sdd","type":"disk","size":"8G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sdd1","type":"part","size":"8G","label":null,"fstype":"ext4","uuid":"5555-eeee","mountpoint":null,"rm":true}]}
]}
EOF
    FAKE_LSBLK="$TEST_ROOT/lsblk-nolabel.json" menu_run $'2\n1\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want '[1] /dev/sdd1  8G  (no label)  ext4'
    grep -qx -- "mount -t ext4 -o nodev,nosuid,noexec /dev/sdd1 $unmounted" "$TEST_ROOT/mount.log"
    want "UUID=5555-eeee $unmounted ext4 nofail,noatime,nodev,nosuid,noexec 0 2"
    rm -rf -- "$unmounted"
    # Only one listed token is an answer: "1 2" and "1 b" are asked again and mount nothing.
    menu_run $'2\n1 2\n1 b\n c\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    test "$(grep -cF 'Please enter one of: 1, b, or c' <<<"$MENU_ERR")" -eq 2
    test ! -s "$TEST_ROOT/mount.log"
    rm -rf -- "$unmounted"
    menu_run $'1 2\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "Please enter one of: 2, 3, 4, or c"
    test ! -s "$TEST_ROOT/mount.log"

    # A mount point that holds files is refused: they would be hidden by the mount.
    install -d "$unmounted"
    printf 'keep\n' > "$unmounted/precious.txt"
    menu_run $'2\n1\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "$unmounted is not empty"
    test ! -s "$TEST_ROOT/mount.log"
    test -f "$unmounted/precious.txt"
    rm -rf -- "$unmounted"

    # [3]: checks again; the second check finds the drive.
    FAKE_MOUNT_AFTER=2 menu_run $'3\n3\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want "$unmounted is still not mounted."
    want "$unmounted is mounted."
    test ! -s "$TEST_ROOT/mount.log"
    rm -rf -- "$unmounted"

    # [4]: one backup to the system disk, with a warning; nothing is saved for later.
    menu_run $'4\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 0
    want "WARNING: the backup will be written to the system disk (SD card) this once."
    want "It goes to $SYSTEM_ROOT/var/backups/vesselstack; $unmounted stays empty."
    test -s "$MENU_OUT"
    # The archive lands in the system-disk folder; the unmounted mount folder is never created.
    case "$(tail -n 1 "$TEST_ROOT/menu.out")" in
        "$SYSTEM_ROOT/var/backups/vesselstack/vesselstack-"*.tar.gz) ;;
        *) echo "menu choice [4] wrote the archive somewhere else: $(tail -n 1 "$TEST_ROOT/menu.out")" >&2; exit 1 ;;
    esac
    test ! -e "$unmounted"
    test "$(sha256sum "$APP_ROOT/config/vesselstack.env")" = "$env_hash"
    rm -rf -- "$unmounted"
    # Hidden when the system disk is too small for the backup ...
    FAKE_DF_FREE=1 menu_run $'4\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    want "so a backup to the system disk is not offered."
    refuse_text "[4] Back up"
    # ... and when the environment file pins false.
    printf 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false\n' >> "$APP_ROOT/config/vesselstack.env"
    menu_run $'4\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    refuse_text "[4] Back up"
    want "Please enter one of: 2, 3, or c"
    cp -p "$env_backup" "$APP_ROOT/config/vesselstack.env"
    # ... and when the lock is only in the process environment.
    VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false menu_run $'4\nc\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    refuse_text "[4] Back up"
    want "Please enter one of: 2, 3, or c"
    # The system-disk folder is where the free space is measured (the archive goes there), not the unmounted folder.
    ancestor_of() { local d=$1; while [ ! -e "$d" ] && [ "$d" != / ]; do d=$(dirname -- "$d"); done; printf '%s' "$d"; }
    : > "$TEST_ROOT/df.log"
    menu_run $'c\n' backup "$unmounted/backups"
    grep -qxF -- "df -Pk -- $(ancestor_of "$SYSTEM_ROOT/var/backups/vesselstack")" "$TEST_ROOT/df.log"
    rm -rf -- "$unmounted"

    # --require-mounted offers [1]-[3] only, even with the override in the file.
    printf 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true\n' >> "$APP_ROOT/config/vesselstack.env"
    menu_run $'4\nc\n' backup --require-mounted "$unmounted/backups"
    test "$MENU_RC" -eq 1
    refuse_text "[4] Back up"
    want "[3] I have plugged the drive in; check again"
    cp -p "$env_backup" "$APP_ROOT/config/vesselstack.env"
    rm -rf -- "$unmounted"

    # ---- Control Panel helpers: backup --system-disk-once, update --backup-choice, backup-drive.
    sed -i "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=$unmounted/backups|" "$APP_ROOT/config/vesselstack.env"
    sdo_env="$TEST_ROOT/vesselstack.env.sdo"
    cp -p "$APP_ROOT/config/vesselstack.env" "$sdo_env"
    sdo_hash=$(sha256sum "$APP_ROOT/config/vesselstack.env")
    sdo_run() {  # args...: the controller without a terminal; sets MENU_RC, MENU_OUT, MENU_ERR
        : > "$TEST_ROOT/mount.log"
        : > "$TEST_ROOT/mounts"
        : > "$TEST_ROOT/update-args"
        : > "$menu_calls"
        MENU_RC=0
        VESSELSTACK_NONINTERACTIVE=true run_ctl "$@" >"$TEST_ROOT/menu.out" 2>"$TEST_ROOT/menu.err" </dev/null || MENU_RC=$?
        MENU_OUT=$(<"$TEST_ROOT/menu.out")
        MENU_ERR=$(<"$TEST_ROOT/menu.err")
    }

    # backup --system-disk-once: system-disk folder, a warning, the unmounted folder stays absent.
    sdo_run backup --system-disk-once
    test "$MENU_RC" -eq 0
    want "WARNING: the backup will be written to the system disk (SD card) this once."
    case "$(tail -n 1 "$TEST_ROOT/menu.out")" in
        "$SYSTEM_ROOT/var/backups/vesselstack/vesselstack-"*.tar.gz) ;;
        *) echo "--system-disk-once wrote somewhere else" >&2; exit 1 ;;
    esac
    test ! -e "$unmounted"
    test "$(sha256sum "$APP_ROOT/config/vesselstack.env")" = "$sdo_hash"
    # It cannot be combined with the strict or override flags, or with a folder.
    for combo in "--require-mounted" "--allow-unmounted" "$BACKUP_ROOT"; do
        sdo_run backup --system-disk-once "$combo"
        test "$MENU_RC" -eq 2
        test ! -s "$menu_calls"
    done
    # The lock pinned in the environment file refuses it before anything is stopped.
    printf 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false\n' >> "$APP_ROOT/config/vesselstack.env"
    sdo_run backup --system-disk-once
    test "$MENU_RC" -eq 1
    want "VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false is set"
    test ! -s "$menu_calls"
    sdo_run update --backup-choice=system-disk-once "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 1
    test ! -s "$TEST_ROOT/update-args"
    sdo_run update --backup-choice=skip "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 1
    want "Refusing to update without the configured backup"
    test ! -s "$TEST_ROOT/update-args"
    test ! -s "$menu_calls"
    cp -p "$sdo_env" "$APP_ROOT/config/vesselstack.env"
    # A system disk that is too small refuses it before anything is stopped.
    FAKE_DF_FREE=1 sdo_run backup --system-disk-once
    test "$MENU_RC" -eq 1
    want "so a backup to the system disk is not offered."
    test ! -s "$menu_calls"
    test ! -e "$unmounted"
    # A data size that cannot be measured in time refuses the non-interactive choice (the menu only says "size unknown").
    FAKE_DU_TIMEOUT=1 sdo_run backup --system-disk-once
    test "$MENU_RC" -eq 1
    want "could not be measured"
    test ! -s "$menu_calls"
    test ! -e "$unmounted"
    # update: the chosen handling follows the dry run, and nothing is written to the unmounted folder.
    sdo_run update --backup-choice=system-disk-once "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 0
    test "$(wc -l < "$TEST_ROOT/update-args")" -eq 2
    tail -n 1 "$TEST_ROOT/update-args" | grep -q -- '--start'
    test ! -e "$unmounted"
    sdo_run update --backup-choice=skip "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 0
    want "WARNING: backup skipped at the owner's request for this update; there is no archive to restore from."
    test "$(wc -l < "$TEST_ROOT/update-args")" -eq 2
    test ! -s "$menu_calls"
    test ! -e "$unmounted"
    sdo_run update --backup-choice=bogus "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 2
    test ! -s "$TEST_ROOT/update-args"

    # backup-drive list --json: only usable drives are listed; refused and already-mounted ones carry reasons.
    json_check() {  # python-expression-on-d
        python3 -I - "$TEST_ROOT/menu.out" "$1" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
# The expressions are literals written in this test file, never external input.
if not eval(sys.argv[2]):
    sys.exit("json check failed: %s\n%s" % (sys.argv[2], json.dumps(d, indent=1)))
PY
    }
    sdo_run backup-drive list --json
    test "$MENU_RC" -eq 0
    json_check '[x["uuid"] for x in d["drives"]] == ["1111-aaaa"] and d["drives"][0]["device"] == "/dev/sda1"'
    json_check 'any(x["device"] == "/dev/sdb1" and "not supported" in x["reason"] for x in d["refused"])'
    json_check 'd["mounted"] is False and d["fstab_mount"] is False and d["mount_dir"] == "'"$unmounted"'"'
    printf '%s\n' "$unmounted" > "$TEST_ROOT/fstab"
    sdo_run backup-drive list --json
    json_check 'd["fstab_mount"] is True'
    : > "$TEST_ROOT/fstab"
    FAKE_LSBLK="$TEST_ROOT/lsblk-mounted.json" sdo_run backup-drive list --json
    json_check 'd["drives"] == [] and d["mounted_elsewhere"][0]["mountpoint"] == "/media/pi/USBSTICK"'
    sdo_run backup-drive list --json
    printf '%s\n' "$unmounted" > "$TEST_ROOT/mounts"
    ( VESSELSTACK_NONINTERACTIVE=true run_ctl backup-drive list --json ) > "$TEST_ROOT/menu.out" 2>/dev/null </dev/null
    json_check 'd["mounted"] is True and d["drives"] == []'
    : > "$TEST_ROOT/mounts"
    sdo_run backup-drive list
    test "$MENU_RC" -eq 2

    # backup-drive mount --uuid: re-lists, mounts exactly that drive, never edits /etc/fstab or the env file.
    sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 0
    grep -qx -- "mount -t ext4 -o nodev,nosuid,noexec /dev/sda1 $unmounted" "$TEST_ROOT/mount.log"
    [ "$(wc -l < "$TEST_ROOT/mount.log")" -eq 1 ]
    want "UUID=1111-aaaa $unmounted ext4 nofail,noatime,nodev,nosuid,noexec 0 2"
    test "$(stat -c %a "$unmounted")" = 700
    test "$(sha256sum "$APP_ROOT/config/vesselstack.env")" = "$sdo_hash"
    test ! -s "$TEST_ROOT/fstab"
    rm -rf -- "$unmounted"
    # A drive that is not in the list, a refused filesystem, a malformed id and a duplicate id mount nothing.
    for bad in 9999-zzzz 2222-BBBB 3333-cccc; do
        sdo_run backup-drive mount --uuid "$bad"
        test "$MENU_RC" -eq 1
        test ! -s "$TEST_ROOT/mount.log"
    done
    for bad in '/dev/sda1' 'a b' "\$(id)" ''; do
        sdo_run backup-drive mount --uuid "$bad"
        test "$MENU_RC" -eq 2
        test ! -s "$TEST_ROOT/mount.log"
    done
    sdo_run backup-drive mount --uuid
    test "$MENU_RC" -eq 2
    sdo_run backup-drive mount /dev/sda1
    test "$MENU_RC" -eq 2
    cat > "$TEST_ROOT/lsblk-dup.json" <<EOF
{"blockdevices":[
 {"path":"/dev/sda","type":"disk","size":"58G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sda1","type":"part","size":"58G","fstype":"ext4","uuid":"1111-aaaa","mountpoint":null,"rm":true}]},
 {"path":"/dev/sdb","type":"disk","size":"58G","rm":true,"hotplug":true,"tran":"usb","children":[
  {"path":"/dev/sdb1","type":"part","size":"58G","fstype":"ext4","uuid":"1111-aaaa","mountpoint":null,"rm":true}]}
]}
EOF
    FAKE_LSBLK="$TEST_ROOT/lsblk-dup.json" sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    test ! -s "$TEST_ROOT/mount.log"
    # Already mounted, a non-empty mount folder and a failing mount are refused.
    sdo_run backup-drive list --json
    : > "$TEST_ROOT/mount.log"
    printf '%s\n' "$unmounted" > "$TEST_ROOT/mounts"
    ( VESSELSTACK_NONINTERACTIVE=true run_ctl backup-drive mount --uuid 1111-aaaa ) >/dev/null 2>"$TEST_ROOT/menu.err" </dev/null && exit 1
    if grep -q '^mount ' "$TEST_ROOT/mount.log"; then echo 'mounted an already mounted folder' >&2; exit 1; fi
    rm -rf -- "$unmounted"
    install -d "$unmounted"
    printf 'keep\n' > "$unmounted/precious.txt"
    sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    want "is not empty"
    test ! -s "$TEST_ROOT/mount.log"
    rm -rf -- "$unmounted"
    FAKE_MOUNT_FAIL=1 sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    rm -rf -- "$unmounted"
    # A mount whose root another user owns is unmounted again.
    FAKE_MOUNT_CHOWN=1234 sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    want "not owned by root"
    grep -qx -- "umount -- $unmounted" "$TEST_ROOT/mount.log"
    if grep -qx -- "$unmounted" "$TEST_ROOT/mounts"; then echo 'the folder stayed mounted' >&2; exit 1; fi
    rm -rf -- "$unmounted"
    # A different filesystem at the folder than the chosen UUID is unmounted again and refused.
    FAKE_MOUNT_UUID=ffff-ffff sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    want "is not the drive that was chosen"
    grep -qx -- "umount -- $unmounted" "$TEST_ROOT/mount.log"
    if grep -qx -- "$unmounted" "$TEST_ROOT/mounts"; then echo 'the folder stayed mounted' >&2; exit 1; fi
    rm -rf -- "$unmounted"
    # --fstab needs an entry for the folder; then it is a plain "mount -- DIR".
    sdo_run backup-drive mount --fstab
    test "$MENU_RC" -eq 1
    want "is not listed in /etc/fstab"
    test ! -s "$TEST_ROOT/mount.log"
    printf '%s\n' "$unmounted" > "$TEST_ROOT/fstab"
    sdo_run backup-drive mount --fstab
    test "$MENU_RC" -eq 0
    grep -qx -- "mount -o nodev,nosuid,noexec -- $unmounted" "$TEST_ROOT/mount.log"
    : > "$TEST_ROOT/fstab"
    rm -rf -- "$unmounted"
    # A backup folder outside /media and /mnt has no drive to mount.
    sed -i "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=$BACKUP_ROOT|" "$APP_ROOT/config/vesselstack.env"
    sdo_run backup-drive mount --uuid 1111-aaaa
    test "$MENU_RC" -eq 1
    test ! -s "$TEST_ROOT/mount.log"
    cp -p "$env_backup" "$APP_ROOT/config/vesselstack.env"
    rm -rf -- "$unmounted"

    # Update: the question comes after the dry run and before anything is stopped.
    sed -i "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=$unmounted/backups|" "$APP_ROOT/config/vesselstack.env"
    : > "$TEST_ROOT/update-args"
    : > "$menu_calls"
    menu_run $'c\n' update "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 1
    want "[c] Cancel the update"
    test "$(cat "$TEST_ROOT/update-args")" = "--config $APP_ROOT/config/vesselstack.env --dry-run"
    test ! -s "$menu_calls"
    menu_run $'4\n' update "$UPDATE_SOURCE"
    test "$MENU_RC" -eq 0
    test ! -e "$unmounted"
    test "$(wc -l < "$TEST_ROOT/update-args")" -eq 3
    tail -n 1 "$TEST_ROOT/update-args" | grep -q -- '--start'
    : > "$TEST_ROOT/update-args"
    rm -rf -- "$unmounted"

    # Without a terminal the same refusal and fix are printed, per context.
    : > "$menu_calls"
    VESSELSTACK_NONINTERACTIVE=true run_ctl update "$UPDATE_SOURCE" >/dev/null 2>"$TEST_ROOT/menu.err" && exit 1
    test "$(sed -n 1p "$TEST_ROOT/menu.err")" = "Refusing to back up: $unmounted is not mounted, so the archive would land on the system disk (SD card). Nothing was changed."
    test "$(sed -n 2p "$TEST_ROOT/menu.err")" = "To fix: mount the backup drive at $unmounted and run again, or back up to the system disk this once: sudo env VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update $UPDATE_SOURCE"
    test "$(wc -l < "$TEST_ROOT/menu.err")" -eq 2
    test ! -s "$menu_calls"
    run_ctl backup "$unmounted/backups" >/dev/null 2>"$TEST_ROOT/menu.err" && exit 1
    test "$(sed -n 1p "$TEST_ROOT/menu.err")" = "Refusing to back up: $unmounted is not mounted, so the archive would land on the system disk (SD card). Nothing was changed."
    test "$(sed -n 2p "$TEST_ROOT/menu.err")" = "To fix: mount the backup drive at $unmounted and run again, or pass --allow-unmounted."
    run_ctl backup --require-mounted "$unmounted/backups" >/dev/null 2>"$TEST_ROOT/menu.err" && exit 1
    test "$(sed -n 2p "$TEST_ROOT/menu.err")" = "To fix: mount the backup drive at $unmounted and run again."
    # A library another user could change is never sourced; the same copy is printed instead.
    chmod 0666 "$LIBEXEC_TEST/remediate.sh"
    menu_run $'4\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    refuse_text "Choice:"
    want "To fix: mount the backup drive at $unmounted and run again, or pass --allow-unmounted."
    chmod 0644 "$LIBEXEC_TEST/remediate.sh"
    # The folders above the library must be root-controlled too.
    chmod 0777 "$SYSTEM_ROOT/usr/local/libexec"
    menu_run $'4\n' backup "$unmounted/backups"
    test "$MENU_RC" -eq 1
    refuse_text "Choice:"
    want "To fix: mount the backup drive at $unmounted and run again, or pass --allow-unmounted."
    chmod 0755 "$SYSTEM_ROOT/usr/local/libexec"
    test ! -e "$unmounted"
    cp -p "$env_backup" "$APP_ROOT/config/vesselstack.env"
    unset FAKE_CALL_LOG FAKE_MOUNT_PATH
    : > "$TEST_ROOT/mounts"
fi

# Boat Chat memory index: `reindex` builds it as the service user, the helper is idempotent
# and a damaged environment is reported with the one-line fix. Done before the first doctor
# run because an empty index is a doctor failure.
# Captured first: grep -q closing the pipe early would kill the writer with SIGPIPE under pipefail.
help_text=$(run_ctl help)
grep -q 'reindex  *Rebuild Boat Chat' <<< "$help_text"
if run_ctl reindex extra >/dev/null 2>&1; then
    echo 'reindex accepted an extra argument' >&2
    exit 1
fi
reindex_output=$(run_ctl reindex)
grep -Eq 'memory index: indexed \([1-9][0-9]* chunks\)' <<<"$reindex_output"
test -s "$DATA_ROOT/boat-chat/memory/boat_memory.sqlite"
test -s "$DATA_ROOT/boat-chat/data/boat_owner.sqlite"
grep -q -- "^-u $(id -un) -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/nonexistent PYTHONDONTWRITEBYTECODE=1 BOAT_CHAT_STATE_DIR=$DATA_ROOT/boat-chat .*/memory_index.py rebuild\$" "$TEST_ROOT/runuser.log"
ensure_output=$("$APP_ROOT/installer/scripts/memory-index.sh" "$APP_ROOT/config/vesselstack.env" ensure)
grep -Eq 'memory index: unchanged \([1-9][0-9]* chunks\)' <<<"$ensure_output"

urls_output=$(run_ctl urls)
version_output=$(run_ctl version)
status_output=$(run_ctl status)
doctor_output=$(run_ctl doctor)
grep -Eq 'OK   Boat Chat memory index: [1-9][0-9]* chunks' <<<"$doctor_output"

# Owner data: doctor passes it, a backup carries the file, its marker and the snapshots with their owner
# and mode, and `owner-data recover` puts a snapshot back after damage.
grep -q 'OK   owner data file passes its check' <<<"$doctor_output"
owner_doctor_all=$(run_ctl doctor 2>&1)
grep -q 'WARN no usable owner data snapshot' <<<"$owner_doctor_all"
grep -q 'owner-data recover' <<<"$help_text"
owner_db="$DATA_ROOT/boat-chat/data/boat_owner.sqlite"
env PYTHONPATH="$APP_ROOT/boat-chat" BOAT_CHAT_STATE_DIR="$DATA_ROOT/boat-chat" \
    python3 -B -c 'import owner_store; owner_store.take_snapshot()'
owner_status=$(run_ctl owner-data status)
grep -qx 'State: ok' <<<"$owner_status"
# Another owner while the backup runs, so the restore further down shows that numeric ownership comes back.
if [ "$(id -u)" -eq 0 ]; then chown -R 1234:1234 "$DATA_ROOT/boat-chat/data"; fi
owner_ids="$(stat -c %u "$owner_db")/$(stat -c %g "$owner_db")"
owner_archive=$(run_ctl backup "$TEST_ROOT/owner-backups" | tail -n 1)
if [ "$(id -u)" -eq 0 ]; then chown -R "$(id -u):$(id -g)" "$DATA_ROOT/boat-chat/data"; fi
owner_listing=$(tar --numeric-owner -tvzf "$owner_archive")
for owner_member in 'boat_owner\.sqlite' 'boat_owner\.created' 'snapshots/owner-000001-[0-9TZ]*\.sqlite'; do
    grep -Eq -- "^-rw------- +$owner_ids .*vesselstack-backup/${DATA_ROOT#/}/boat-chat/data/$owner_member\$" <<<"$owner_listing"
done
printf 'damaged' > "$owner_db"
rm -f -- "$owner_db-wal" "$owner_db-shm"
if damaged_doctor=$(run_ctl doctor 2>&1); then
    echo 'doctor passed a damaged owner data file' >&2
    exit 1
fi
grep -q 'FAIL owner data file is damaged' <<<"$damaged_doctor"
run_ctl owner-data recover | grep -q 'Nothing was changed'
[ "$(cat "$owner_db")" = damaged ]
mkdir "$TEST_ROOT/owner-units"
FAKE_SYSTEMCTL_STATE_DIR="$TEST_ROOT/owner-units" run_ctl owner-data recover --yes >/dev/null
if compgen -G "$TEST_ROOT/owner-units/*chat.service.stopped" >/dev/null; then
    echo 'owner-data recover left Boat Chat stopped' >&2
    exit 1
fi
test ! -e "$SYSTEM_ROOT/var/lib/vesselstack/resume-pending"
[ "$(cat "$DATA_ROOT"/boat-chat/data/damaged-*/boat_owner.sqlite)" = damaged ]
[ "$(stat -c '%a %u' "$owner_db")" = "600 $(id -u)" ]
owner_status=$(run_ctl owner-data status)
grep -qx 'State: ok' <<<"$owner_status"

# Component versions: everything at the release default prints no doctor or status line; an override and a drift do.
if grep -q 'Component versions' <<<"$status_output"; then exit 1; fi
if grep -q 'not tested with this release' <<<"$doctor_output"; then exit 1; fi
cv_table=$(run_ctl component versions)
grep -q 'release default' <<<"$cv_table"
cv_json=$(run_ctl component versions --json)
python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert [c["state"] for c in d["components"] if c["id"]=="grafana"]==["release default"]' "$cv_json"
printf 'GRAFANA_VERSION="13.1.0"\n' >> "$APP_ROOT/config/vesselstack.env"
printf '%s\n' 'vesselstack-grafana|grafana/grafana:13.1.0|sha256:aaa|true' > "$TEST_ROOT/component-inspect"
export FAKE_COMPONENT_INSPECT="$TEST_ROOT/component-inspect"
cv_table=$(run_ctl component versions)
grep -q 'override (newer)' <<<"$cv_table"
cv_status=$(run_ctl status)
grep -q 'Component versions *1 not at the release default; see: sudo vesselstackctl component versions' <<<"$cv_status"
cv_doctor=$(run_ctl doctor 2>&1 || true)
grep -qF 'WARN Grafana 13.1.0 is set; the release default is 13.0.1. This version is not tested with this release.' <<<"$cv_doctor"
unset FAKE_COMPONENT_INSPECT
sed -i '/^GRAFANA_VERSION=/d' "$APP_ROOT/config/vesselstack.env"

# Component version settings come from the settings file only. The Control Panel's environment holds the
# values it started with and Compose lets the environment win over --env-file, so a value inherited from the
# caller must never reach a compose command that can create a container (vesselstackctl start).
for file_value in "" 13.1.0; do
    sed -i '/^GRAFANA_VERSION=/d' "$APP_ROOT/config/vesselstack.env"
    printf "GRAFANA_VERSION='%s'\n" "$file_value" >> "$APP_ROOT/config/vesselstack.env"
    : > "$FAKE_BIN/compose-grafana-env.log"
    GRAFANA_VERSION=13.9.9 FAKE_SYSTEMCTL_NOT_FOUND_UNITS="vesselstack-signalk.service vesselstack-socketcan.service" run_ctl start > "$TEST_ROOT/cv-start.out" 2>&1 || { cat "$TEST_ROOT/cv-start.out" >&2; echo 'vesselstackctl start failed in the inherited-environment check' >&2; exit 1; }
    test -s "$FAKE_BIN/compose-grafana-env.log"
    if grep -vqx '<unset>' "$FAKE_BIN/compose-grafana-env.log"; then
        echo "vesselstackctl start passed an inherited GRAFANA_VERSION to compose (file value: '$file_value')" >&2
        cat "$FAKE_BIN/compose-grafana-env.log" >&2
        exit 1
    fi
done
sed -i '/^GRAFANA_VERSION=/d' "$APP_ROOT/config/vesselstack.env"

# A hand-edited value that cannot be used is refused before anything is started or stopped; reading commands still work.
printf 'INFLUXDB_VERSION=latest\n' >> "$APP_ROOT/config/vesselstack.env"
: > "$FAKE_BIN/calls.log"
for refused in start restart "component add grafana"; do
    # shellcheck disable=SC2086  # the command and its arguments are words on purpose
    if refusal=$(run_ctl $refused 2>&1); then echo "vesselstackctl $refused accepted INFLUXDB_VERSION=latest" >&2; exit 1; fi
    grep -qF "INFLUXDB_VERSION" <<<"$refusal"
    grep -qF "Nothing was started. Fix or empty INFLUXDB_VERSION in $APP_ROOT/config/vesselstack.env, then run the command again." <<<"$refusal"
done
if grep -Eq 'docker compose.* (up|down|stop|rm)( |$)' "$FAKE_BIN/calls.log"; then
    echo 'a refused command still changed containers' >&2; cat "$FAKE_BIN/calls.log" >&2; exit 1
fi
bad_table=$(run_ctl component versions)
grep -q 'invalid: nothing will start until fixed' <<<"$bad_table"
grep -q 'InfluxDB.*latest' <<<"$bad_table"
bad_doctor=$(run_ctl doctor 2>&1 || true)
grep -qF "WARN INFLUXDB_VERSION is set to 'latest', which cannot be used:" <<<"$bad_doctor"
run_ctl status >/dev/null 2>&1 || true
run_ctl stop >/dev/null
sed -i '/^INFLUXDB_VERSION=/d' "$APP_ROOT/config/vesselstack.env"

# An unfinished installation (config/install-in-progress) is reported by doctor, status and version.
MARKER_SRC="$TEST_ROOT/marker-source"
install -d "$MARKER_SRC"
printf '0.9.0\n' > "$MARKER_SRC/VERSION"
printf '#!/bin/bash\n' > "$MARKER_SRC/install.sh"
chmod +x "$MARKER_SRC/install.sh"
MARKER_FILE="$APP_ROOT/config/install-in-progress"
printf 'version=0.9.0\nfrom=0.3.0\nstarted=2026-01-02T03:04:05Z\nstart=1\nsource=%s\nbackup=/backups/vesselstack-x.tar.gz\nunknown=ignored\n' "$MARKER_SRC" > "$MARKER_FILE"
marker_doctor=$(run_ctl doctor 2>&1 || true)
grep -Fq 'FAIL installation of 0.9.0 did not finish (started 2026-01-02T03:04:05Z)' <<<"$marker_doctor"
grep -Fq "continue: sudo $MARKER_SRC/install.sh --config $APP_ROOT/config/vesselstack.env --start" <<<"$marker_doctor"
grep -Fq 'go back:  sudo vesselstackctl restore /backups/vesselstack-x.tar.gz --yes' <<<"$marker_doctor"
grep -Fq 'RESULT attention required' <<<"$marker_doctor"
test "$(grep -c 'did not finish' <<<"$marker_doctor")" -eq 1
marker_status=$(run_ctl status 2>&1 || true)
grep -Fq 'Installation         INCOMPLETE (0.9.0, started 2026-01-02T03:04:05Z); see: sudo vesselstackctl doctor' <<<"$marker_status"
if run_ctl status >/dev/null 2>&1; then echo 'status succeeded with an unfinished installation' >&2; exit 1; fi
grep -Fq 'VesselStack installed: 0.3.0 (installation did not finish; see: sudo vesselstackctl doctor)' <<<"$(run_ctl version)"
# A source whose VERSION differs falls back to the bootstrap command.
printf '0.8.0\n' > "$MARKER_SRC/VERSION"
grep -Fq 'continue: run get-vesselstack.sh again with --version 0.9.0' <<<"$(run_ctl doctor 2>&1 || true)"
# A symbolic link is never trusted.
mv "$MARKER_FILE" "$MARKER_FILE.real"
ln -s "$MARKER_FILE.real" "$MARKER_FILE"
if grep -Fq 'did not finish' <<<"$(run_ctl doctor 2>&1 || true)$(run_ctl status 2>&1 || true)$(run_ctl version)"; then
    echo 'a symlinked install marker was reported' >&2
    exit 1
fi
rm -f "$MARKER_FILE" "$MARKER_FILE.real"
if grep -Fq 'did not finish' <<<"$(run_ctl doctor 2>&1 || true)$(run_ctl status 2>&1 || true)$(run_ctl version)"; then
    echo 'doctor, status or version reported a removed install marker' >&2
    exit 1
fi
test "$(run_ctl version | sed -n 1p)" = 'VesselStack installed: 0.3.0'
grep -q '127.0.0.1:9876' <<<"$urls_output" || grep -q ':9876' <<<"$urls_output"
grep -q 'Boat Chat .*ALL interfaces' <<<"$urls_output"
grep -q 'InfluxDB .*this device only' <<<"$urls_output"
# urls reports the REAL bind state and copy-pasteable addresses for other devices.
grep -q 'testboat.local .*mDNS' <<<"$urls_output"
grep -q '192.0.2.10 .*interface eth0' <<<"$urls_output"
grep -Fq 'http://testboat.local:9876   (from other devices' <<<"$urls_output"
grep -Fq 'http://192.0.2.10:9876' <<<"$urls_output"
grep -Fq 'http://192.0.2.77:9877' <<<"$urls_output"
grep -Fq 'http://192.0.2.10:9878' <<<"$urls_output"
grep -Fq 'http://127.0.0.1:9876   (on this device)' <<<"$urls_output"
for hidden in 198.51.100 http://0.0.0.0; do
    if grep -qF "$hidden" <<<"$urls_output"; then
        echo "urls printed an address that is not usable from other devices: $hidden" >&2
        exit 1
    fi
done
grep -q 'Grafana .*ALL interfaces' <<<"$urls_output"
grep -q 'Home page .*ALL interfaces' <<<"$urls_output"
grep -q 'InfluxDB .*this device only; stays on this boat computer by default; API token required; see docs/NETWORK.md' <<<"$urls_output"
grep -q 'Prometheus .*this device only; stays on this boat computer by default; NO login; see docs/NETWORK.md' <<<"$urls_output"
grep -q 'MQTT .*this device only' <<<"$urls_output"
grep -Fq 'For an instrument display, you only need to set MQTT_BIND_ADDRESS.' <<<"$urls_output"
grep -Fq 'InfluxDB and Prometheus stay on this boat computer by default. See docs/NETWORK.md if you need network access. Prometheus has no login.' <<<"$urls_output"
grep -Fq 'Change who can reach the dashboards with: sudo vesselstackctl lan [local|dashboards]' <<<"$urls_output"
# `lan all` publishes InfluxDB and Prometheus (no login), so urls must never suggest it.
if grep -Fq 'lan all' <<<"$urls_output"; then
    echo 'urls suggested lan all, which publishes InfluxDB and Prometheus' >&2
    exit 1
fi
grep -Fq 'ssh -L 8780:127.0.0.1:8780 USER@HOST' <<<"$urls_output"
grep -q 'SignalK .*existing server, not managed here: http://127.0.0.1:3000' <<<"$urls_output"
if grep -q 'Control Panel .*ALL interfaces' <<<"$urls_output"; then
    echo 'urls reported the control panel as reachable from other devices' >&2
    exit 1
fi
# A specific-address listener, a service not seen listening, and host-networked
# SignalK/Home Assistant (docker mode) take the real sockets, not the client URLs.
sed 's|^SIGNALK_URL=.*|SIGNALK_URL=http://127.0.0.1:3000|' "$APP_ROOT/config/vesselstack.env" > "$TEST_ROOT/urls.env"
printf 'SIGNALK_MODE=docker\n' >> "$TEST_ROOT/urls.env"
run_urls() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        VESSELSTACK_ENV="$TEST_ROOT/urls.env" "$REPO_ROOT/scripts/vesselstackctl" urls
}
write_ss '*:9876' 192.0.2.10:8086 127.0.0.1:3000 '*:8123' 0.0.0.0:9878
docker_urls=$(run_urls)
grep -q 'SignalK .*this device only' <<<"$docker_urls"
grep -q 'Home Assistant .*ALL interfaces' <<<"$docker_urls"
grep -Fq 'http://192.0.2.10:8123' <<<"$docker_urls"
grep -q 'InfluxDB .*interface 192.0.2.10 only' <<<"$docker_urls"
grep -q 'Grafana .*(from configuration, not seen listening)' <<<"$docker_urls"
write_ss '*:9876' '*:3000' '*:8123'
grep -q 'SignalK .*ALL interfaces' <<<"$(run_urls)"
# Without usable socket information everything falls back to the configuration and says so.
fallback_urls=$(FAKE_SS_FAIL=1 run_urls)
grep -q 'listening sockets could not be inspected' <<<"$fallback_urls"
grep -q 'InfluxDB .*this device only (from configuration)' <<<"$fallback_urls"
grep -q 'Boat Chat .*ALL interfaces.*(from configuration)' <<<"$fallback_urls"
grep -q 'SignalK .*ALL interfaces.*(assumed: host networking, not verified)' <<<"$fallback_urls"
write_ss '*:9876' '[::]:9877' 0.0.0.0:9878 127.0.0.1:8086 127.0.0.1:9090 127.0.0.1:1883 127.0.0.1:8780
grep -q 'installed: 0.3.0' <<<"$version_output"
grep -q 'Boat Chat service' <<<"$status_output"
grep -q '^prometheus[[:space:]]\+healthy$' <<<"$status_output"
grep -q '^Displays bridge[[:space:]]\+disabled$' <<<"$status_output"
: > "$FAKE_BIN/calls.log"
run_ctl start
if grep -q 'displays-bridge' "$FAKE_BIN/calls.log"; then
    echo 'Disabled displays bridge was started' >&2
    exit 1
fi
AUTH_DIR="$APP_ROOT/config/mosquitto-auth"
test -s "$AUTH_DIR/passwords" || {
    echo 'Lifecycle start did not create the MQTT password file' >&2
    exit 1
}
test -s "$AUTH_DIR/acl" || {
    echo 'Lifecycle start did not create the MQTT ACL file' >&2
    exit 1
}
grep -qx 'user test-user' "$AUTH_DIR/acl"
grep -q '^topic readwrite #$' "$AUTH_DIR/acl"
if grep -q 'vsdisp-\|vesselstack-bridge' "$AUTH_DIR/acl"; then
    echo 'Displays are disabled but the ACL grants display accounts' >&2
    exit 1
fi
file_mode() { stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1"; }
test "$(file_mode "$AUTH_DIR")" = 750
test "$(file_mode "$AUTH_DIR/acl")" = 600
test "$(file_mode "$AUTH_DIR/passwords")" = 600
if [ "$(id -u)" -eq 0 ]; then
    test "$(stat -c '%u:%g' "$AUTH_DIR")" = 0:1883
    test "$(stat -c '%u:%g' "$AUTH_DIR/acl")" = 1883:1883
    test "$(stat -c '%u:%g' "$AUTH_DIR/passwords")" = 1883:1883
fi
# Root-run sync never creates anything in the broker-writable data directory.
test ! -e "$DATA_ROOT/mosquitto/acl"
test ! -e "$DATA_ROOT/mosquitto/passwords"
grep -q 'RESULT healthy' <<<"$doctor_output"

# Enabled displays bridge: status, start, stop and logs include the unit.
printf 'DISPLAYS_ENABLE=true\n' >> "$APP_ROOT/config/vesselstack.env"
enabled_status=$(run_ctl status)
grep -q '^Displays bridge[[:space:]]\+healthy$' <<<"$enabled_status"
: > "$FAKE_BIN/calls.log"
run_ctl start
grep -qx 'systemctl start vesselstack-displays-bridge.service' "$FAKE_BIN/calls.log"
: > "$FAKE_BIN/calls.log"
run_ctl logs displays >/dev/null
grep -qx 'journalctl -u vesselstack-displays-bridge.service -n 100 --no-pager' "$FAKE_BIN/calls.log"
: > "$FAKE_BIN/calls.log"
run_ctl logs >/dev/null
grep -q 'vesselstack-displays-bridge.service' "$FAKE_BIN/calls.log"
if run_ctl logs bogus >/dev/null 2>&1; then
    echo 'logs accepted an unknown target' >&2
    exit 1
fi
: > "$FAKE_BIN/calls.log"
run_ctl stop >/dev/null
grep -qx 'systemctl stop vesselstack-displays-bridge.service' "$FAKE_BIN/calls.log"
sed -i.bak '/^DISPLAYS_ENABLE=true$/d' "$APP_ROOT/config/vesselstack.env"
rm -f "$APP_ROOT/config/vesselstack.env.bak"

# Doctor and the memory index: an empty index fails with the one-line fix (asked of the
# running service when it reports readiness, else of the helper as the service user); an
# unusable helper only warns.
doctor_with() { env "$@" PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$REPO_ROOT/scripts/vesselstackctl" doctor 2>&1 || true; }
empty_output=$(doctor_with FAKE_MEMORY_CHUNKS=0)
grep -q 'FAIL Boat Chat memory index is empty (0 chunks)' <<<"$empty_output"
grep -Fq 'Fix: sudo vesselstackctl reindex' <<<"$empty_output"
grep -q 'RESULT attention required' <<<"$empty_output"
grep -Eq 'OK   Boat Chat memory index: 7 chunks' <<<"$(doctor_with FAKE_MEMORY_CHUNKS=7)"
mv "$DATA_ROOT/boat-chat/memory" "$DATA_ROOT/boat-chat/memory.away"
helper_empty_output=$(doctor_with)
grep -q 'FAIL Boat Chat memory index is empty (0 chunks)' <<<"$helper_empty_output"
rm -rf -- "$DATA_ROOT/boat-chat/memory"
mv "$DATA_ROOT/boat-chat/memory.away" "$DATA_ROOT/boat-chat/memory"
# Remote access: silent while off; a WARN (never a FAIL) when requested but Tailscale is not installed.
if grep -q 'Tailscale' <<<"$(doctor_with)"; then echo 'doctor mentioned Tailscale while REMOTE_ACCESS is off' >&2; exit 1; fi
remote_output=$(doctor_with REMOTE_ACCESS=tailscale FAKE_MEMORY_CHUNKS=7)
grep -Fq 'WARN REMOTE_ACCESS=tailscale but Tailscale is not installed' <<<"$remote_output"
if grep -q 'FAIL.*Tailscale' <<<"$remote_output"; then echo 'doctor failed on a missing Tailscale' >&2; exit 1; fi
mv "$APP_ROOT/boat-chat/.venv/bin/python" "$APP_ROOT/boat-chat/.venv/bin/python.away"
unknown_output=$(doctor_with)
grep -q 'WARN could not determine the Boat Chat memory index state' <<<"$unknown_output"
if grep -q 'FAIL Boat Chat memory index' <<<"$unknown_output"; then
    echo 'doctor failed on an undeterminable memory index' >&2
    exit 1
fi
if run_ctl reindex >/dev/null 2>"$TEST_ROOT/reindex.stderr"; then
    echo 'reindex succeeded without a Python environment' >&2
    exit 1
fi
grep -q 'the Python environment is missing' "$TEST_ROOT/reindex.stderr"
mv "$APP_ROOT/boat-chat/.venv/bin/python.away" "$APP_ROOT/boat-chat/.venv/bin/python"

# ---- Unattended operation: scheduled backups, their result file, power and journal checks in doctor.
SCHED_ENV="$TEST_ROOT/sched.env"
SCHED_DIR=/mnt/vesselstack-sched-test
RECORD_HELPER="$REPO_ROOT/scripts/lib/record-backup-result"
LAST_JSON="$SYSTEM_ROOT/var/lib/vesselstack/backup-last.json"
trap 'rm -rf -- "$TEST_ROOT" "$unmounted" "$SCHED_DIR"' EXIT
write_sched_env() {  # folder [extra lines...]
    local folder=$1
    shift
    sed -e "s|^VESSELSTACK_BACKUP=.*|VESSELSTACK_BACKUP=$folder|" -e '/^VESSELSTACK_BACKUP_KEEP=/d' \
        "$APP_ROOT/config/vesselstack.env" > "$SCHED_ENV"
    printf 'VESSELSTACK_BACKUP_SCHEDULE=weekly\nVESSELSTACK_BACKUP_KEEP=2\n' >> "$SCHED_ENV"
    [ $# -eq 0 ] || printf '%s\n' "$@" >> "$SCHED_ENV"
}
sched_ctl() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        VESSELSTACK_ENV="$SCHED_ENV" FAKE_MOUNTS="$TEST_ROOT/mounts" FAKE_MEMORY_CHUNKS=7 "$REPO_ROOT/scripts/vesselstackctl" "$@"
}
sched_doctor() { sched_ctl doctor 2>&1 || true; }
# Print a PATH in which `command -v NAME` finds nothing, even when the host ships NAME (a real Raspberry Pi has
# /usr/bin/vcgencmd). A directory holding NAME is replaced by a shadow directory of symlinks to everything else in it,
# so the other tools of that directory (bash, python3, coreutils) stay available and keep their order.
path_without() {  # NAME
    local name=$1 dir entry out="" idx=0 shadow
    local -a dirs
    IFS=: read -r -a dirs <<<"$PATH"
    for dir in "${dirs[@]}"; do
        if [ -d "$dir" ] && [ -x "$dir/$name" ]; then
            idx=$((idx + 1))
            shadow="$TEST_ROOT/path-without-$name-$idx"
            if [ ! -d "$shadow" ]; then
                mkdir -p -- "$shadow"
                for entry in "$dir"/*; do
                    [ "${entry##*/}" = "$name" ] || ln -s -- "$entry" "$shadow/${entry##*/}"
                done
            fi
            dir=$shadow
        fi
        out="${out:+$out:}$dir"
    done
    printf '%s\n' "$out"
}
record_result() {  # SERVICE_RESULT EXIT_STATUS
    env VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" SERVICE_RESULT="$1" EXIT_STATUS="$2" "$RECORD_HELPER"
}
json_field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "$LAST_JSON" "$1"; }

# Incompatible options are usage errors and change nothing.
write_sched_env "$SCHED_DIR/backups"
: > "$FAKE_BIN/calls.log"
for combo in "--allow-unmounted" "--system-disk-once" "$TEST_ROOT/elsewhere"; do
    rc=0
    sched_ctl backup --scheduled "$combo" >/dev/null 2>&1 || rc=$?
    test "$rc" -eq 2
done
test ! -s "$FAKE_BIN/calls.log"

# Unmounted /mnt drive: refused before anything is stopped or created; the failure is recorded.
: > "$TEST_ROOT/mounts"
rm -f -- "$LAST_JSON"
: > "$FAKE_BIN/calls.log"
rc=0
sched_ctl backup --scheduled >/dev/null 2>"$TEST_ROOT/sched.err" || rc=$?
test "$rc" -eq 1
grep -q 'is not mounted' "$TEST_ROOT/sched.err"
test ! -e "$SCHED_DIR"
test ! -s "$FAKE_BIN/calls.log"
record_result exit-code 1
test "$(json_field result)" = failed
test "$(json_field exit_status)" = 1
test -n "$(json_field finished_at)"
test "$(file_mode "$LAST_JSON")" = 644
test -z "$(json_field archive)"
failed_doctor=$(sched_doctor)
grep -q 'FAIL the last scheduled backup failed' <<<"$failed_doctor"
grep -q 'RESULT attention required' <<<"$failed_doctor"

# A busy lifecycle lock exits 75 and is recorded as skipped, which doctor only warns about.
python3 -I "$REPO_ROOT/common/lifecycle_lock.py" run --root "$APP_ROOT" --system-root "$SYSTEM_ROOT" -- \
    bash -c "touch \"\$0\"; sleep 30" "$TEST_ROOT/lock-held" &
lock_holder=$!
for _ in $(seq 1 100); do [ -e "$TEST_ROOT/lock-held" ] && break; sleep 0.1; done
test -e "$TEST_ROOT/lock-held"
rc=0
sched_ctl backup --scheduled >/dev/null 2>&1 || rc=$?
kill "$lock_holder" 2>/dev/null || true
wait "$lock_holder" 2>/dev/null || true
test "$rc" -eq 75
record_result exit-code 75
test "$(json_field result)" = skipped_busy
busy_doctor=$(sched_doctor)
grep -q 'WARN the last scheduled backup was skipped' <<<"$busy_doctor"
grep -q 'RESULT healthy' <<<"$busy_doctor"

# Scheduled backups off: doctor only warns.
write_sched_env "$SCHED_DIR/backups" VESSELSTACK_BACKUP_SCHEDULE=off
off_doctor=$(sched_doctor)
grep -q 'WARN scheduled backups are off' <<<"$off_doctor"
grep -q 'RESULT healthy' <<<"$off_doctor"

# System-disk folder: refused unless VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK=true.
SYSDISK_BACKUPS="$TEST_ROOT/sysdisk-backups"
write_sched_env "$SYSDISK_BACKUPS"
: > "$FAKE_BIN/calls.log"
rc=0
sched_ctl backup --scheduled >/dev/null 2>"$TEST_ROOT/sched.err" || rc=$?
test "$rc" -eq 1
grep -q 'is on the system disk' "$TEST_ROOT/sched.err"
test ! -e "$SYSDISK_BACKUPS"
test ! -s "$FAKE_BIN/calls.log"
write_sched_env "$SYSDISK_BACKUPS" VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK=true
sysdisk_archive=$(sched_ctl backup --scheduled 2>/dev/null | tail -n 1)
test -s "$sysdisk_archive"
test -s "$sysdisk_archive.sha256"
receipt_file="$SYSTEM_ROOT/var/lib/vesselstack/backup-receipts/$(basename "$sysdisk_archive")"
test -s "$receipt_file"
test "$(cat "$receipt_file")" = "$(sha256sum "$sysdisk_archive" | awk '{print $1}')"
test "$(cat "$SYSTEM_ROOT/var/lib/vesselstack/backup-last-archive")" = "$(basename "$sysdisk_archive")"
record_result success 0
test "$(json_field result)" = success
test "$(json_field archive)" = "$(basename "$sysdisk_archive")"
ok_doctor=$(sched_doctor)
grep -q 'OK   scheduled backups (weekly): last success' <<<"$ok_doctor"
grep -q 'RESULT healthy' <<<"$ok_doctor"
# A success older than twice the interval is a warning.
python3 - "$LAST_JSON" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
data["finished_at"] = "2020-01-01T00:00:00Z"
json.dump(data, open(sys.argv[1], "w"))
PY
stale_doctor=$(sched_doctor)
grep -q 'WARN the last successful scheduled backup was' <<<"$stale_doctor"
grep -q 'RESULT healthy' <<<"$stale_doctor"
# last_success_at survives a skipped run, and an old one escalates even when the last run was only skipped.
record_result success 0
success_stamp=$(json_field last_success_at)
test -n "$success_stamp"
record_result exit-code 75
test "$(json_field result)" = skipped_busy
test "$(json_field last_success_at)" = "$success_stamp"
record_result exit-code 1
test "$(json_field result)" = failed
test "$(json_field last_success_at)" = "$success_stamp"
python3 - "$LAST_JSON" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
data["result"] = "skipped_busy"
data["last_success_at"] = "2020-01-01T00:00:00Z"
json.dump(data, open(sys.argv[1], "w"))
PY
carry_doctor=$(sched_doctor)
grep -q 'WARN the last scheduled backup was skipped' <<<"$carry_doctor"
grep -q 'WARN no scheduled backup has succeeded for' <<<"$carry_doctor"
grep -q 'RESULT healthy' <<<"$carry_doctor"
rm -rf -- "${SYSDISK_BACKUPS:?}"

# Retention and the mounted-drive path (needs root: the mount root must be root-owned).
if [ "$(id -u)" -eq 0 ]; then
    rm -rf -- "${SCHED_DIR:?}"
    install -d -m 0755 "$SCHED_DIR" "$SCHED_DIR/backups"
    printf '%s\n' "$SCHED_DIR" > "$TEST_ROOT/mounts"
    for n in 1 2 3 4; do
        printf 'old\n' > "$SCHED_DIR/backups/vesselstack-scheduled-2020010${n}T000000000000000Z-1.tar.gz"
        sha256sum "$SCHED_DIR/backups/vesselstack-scheduled-2020010${n}T000000000000000Z-1.tar.gz" \
            > "$SCHED_DIR/backups/vesselstack-scheduled-2020010${n}T000000000000000Z-1.tar.gz.sha256"
    done
    # A scheduled run never prunes manual or pre-update backups (same folder, same checksum layout).
    # Two of each, oldest first, so a later manual or pre-update run has something to prune.
    for name in vesselstack-20190301T000000Z-5 vesselstack-20190303T000000Z-5 \
        vesselstack-pre-update-20190302T000000Z-7-3 vesselstack-pre-update-20190304T000000Z-7-3; do
        printf '%s\n' "$name" > "$SCHED_DIR/backups/$name.tar.gz"
        sha256sum "$SCHED_DIR/backups/$name.tar.gz" > "$SCHED_DIR/backups/$name.tar.gz.sha256"
    done
    touch -d 2019-03-01 "$SCHED_DIR/backups/vesselstack-20190301T000000Z-5.tar.gz"
    touch -d 2019-03-03 "$SCHED_DIR/backups/vesselstack-20190303T000000Z-5.tar.gz"
    touch -d 2019-03-02 "$SCHED_DIR/backups/vesselstack-pre-update-20190302T000000Z-7-3.tar.gz"
    touch -d 2019-03-04 "$SCHED_DIR/backups/vesselstack-pre-update-20190304T000000Z-7-3.tar.gz"
    # Retention counts and removes only what this computer has a receipt for.
    receipts="$SYSTEM_ROOT/var/lib/vesselstack/backup-receipts"
    install -d -m 0700 "$receipts"
    for file in "$SCHED_DIR/backups"/vesselstack-*.tar.gz; do
        awk '{print $1}' "$file.sha256" > "$receipts/${file##*/}"
    done
    # A copy from another computer or an earlier installation, older than everything else: it stays.
    foreign=vesselstack-scheduled-20180101T000000000000000Z-1.tar.gz
    printf 'foreign\n' > "$SCHED_DIR/backups/$foreign"
    sha256sum "$SCHED_DIR/backups/$foreign" > "$SCHED_DIR/backups/$foreign.sha256"
    touch -d 2018-01-01 "$SCHED_DIR/backups/$foreign"
    printf 'no checksum\n' > "$SCHED_DIR/backups/vesselstack-scheduled-20190101T000000000000000Z-1.tar.gz"   # no .sha256: KEEP pruning never touches it; orphan cleanup removes it once a newer verified scheduled archive exists
    printf 'x\n' > "$SCHED_DIR/backups/vesselstack-scheduled-latest.tar.gz"                             # not a stamped name
    printf 'x\n' > "$SCHED_DIR/backups/vesselstack-scheduled-latest.tar.gz.sha256"
    printf 'x\n' > "$SCHED_DIR/backups/other-20190101.tar.gz"                                # not ours
    printf 'x\n' > "$SCHED_DIR/backups/other-20190101.tar.gz.sha256"
    printf 'x\n' > "$SCHED_DIR/backups/notes.txt"
    printf 'x\n' > "$SCHED_DIR/backups/vesselstack-bad name.tar.gz"
    printf 'x\n' > "$SCHED_DIR/backups/vesselstack-bad name.tar.gz.sha256"
    write_sched_env "$SCHED_DIR/backups"
    mounted_archive=$(sched_ctl backup --scheduled 2>"$TEST_ROOT/prune.err" | tail -n 1)
    test -s "$mounted_archive"
    test -e "$SCHED_DIR/backups/$foreign"
    test -e "$SCHED_DIR/backups/$foreign.sha256"
    grep -q 'Left 1 older scheduled backup(s) with no record on this computer' "$TEST_ROOT/prune.err"
    # KEEP=2: the new archive and the newest old one remain; the three older pairs are gone.
    case "${mounted_archive##*/}" in vesselstack-scheduled-*.tar.gz) ;; *) echo "scheduled archive has the wrong name: $mounted_archive" >&2; exit 1 ;; esac
    test ! -e "$SCHED_DIR/backups/vesselstack-scheduled-20200101T000000000000000Z-1.tar.gz"
    test ! -e "$SCHED_DIR/backups/vesselstack-scheduled-20200101T000000000000000Z-1.tar.gz.sha256"
    test ! -e "$SCHED_DIR/backups/vesselstack-scheduled-20200103T000000000000000Z-1.tar.gz"
    test -e "$SCHED_DIR/backups/vesselstack-scheduled-20200104T000000000000000Z-1.tar.gz"
    test -e "$SCHED_DIR/backups/vesselstack-scheduled-20200104T000000000000000Z-1.tar.gz.sha256"
    test -e "$mounted_archive"
    test -e "$mounted_archive.sha256"
    # The scheduled archive still verifies, so restore and verify accept the new name.
    sched_ctl verify-backup "$mounted_archive" >/dev/null
    for kept in vesselstack-20190301T000000Z-5.tar.gz vesselstack-20190303T000000Z-5.tar.gz \
        vesselstack-pre-update-20190302T000000Z-7-3.tar.gz vesselstack-pre-update-20190304T000000Z-7-3.tar.gz \
        vesselstack-scheduled-20190101T000000000000000Z-1.tar.gz vesselstack-scheduled-latest.tar.gz vesselstack-scheduled-latest.tar.gz.sha256 other-20190101.tar.gz other-20190101.tar.gz.sha256 notes.txt \
        "vesselstack-bad name.tar.gz" "vesselstack-bad name.tar.gz.sha256"; do
        test -e "$SCHED_DIR/backups/$kept"
    done
    # An invalid KEEP (leading zero, zero, octal-looking, too large) warns and prunes nothing.
    # Orphan cleanup is a separate feature: the checksum-less scheduled fixture above is older than the
    # archive the previous run wrote, so the first run below legitimately removes it. Every other
    # pre-existing entry must survive, and exactly the new archive plus its .sha256 must be added.
    orphan_fixture="$SCHED_DIR/backups/vesselstack-scheduled-20190101T000000000000000Z-1.tar.gz"
    for bad_keep in 08 00 010 400; do
        listing_before=$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)
        write_sched_env "$SCHED_DIR/backups" "VESSELSTACK_BACKUP_KEEP=$bad_keep"
        sched_ctl backup --scheduled >/dev/null 2>"$TEST_ROOT/keep.err"
        listing_after=$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)
        grep -q 'VESSELSTACK_BACKUP_KEEP is not a whole number from 1 to 365' "$TEST_ROOT/keep.err" || {
            echo "KEEP=$bad_keep: no invalid-KEEP warning" >&2; cat "$TEST_ROOT/keep.err" >&2; exit 1; }
        removed=$(comm -23 <(printf '%s\n' "$listing_before") <(printf '%s\n' "$listing_after"))
        added=$(comm -13 <(printf '%s\n' "$listing_before") <(printf '%s\n' "$listing_after"))
        if [ -n "$removed" ] && [ "$removed" != "$orphan_fixture" ]; then
            echo "KEEP=$bad_keep pruned entries it must keep:" >&2; echo "$removed" >&2; exit 1
        fi
        [ "$(printf '%s\n' "$added" | grep -c .)" -eq 2 ] || {
            echo "KEEP=$bad_keep did not add exactly an archive and its checksum:" >&2; echo "$added" >&2; ls -la "$SCHED_DIR/backups" >&2; exit 1; }
        if [ "$bad_keep" = 08 ]; then
            # Orphan cleanup: older than the newest verified scheduled archive, so it goes.
            test ! -e "$orphan_fixture" || { echo "orphaned scheduled archive older than the newest verified one was not removed" >&2; exit 1; }
            grep -q 'Removed incomplete scheduled backup vesselstack-scheduled-20190101T000000000000000Z-1.tar.gz' "$TEST_ROOT/keep.err" || {
                echo "orphan removal was not reported" >&2; cat "$TEST_ROOT/keep.err" >&2; exit 1; }
        fi
    done
    write_sched_env "$SCHED_DIR/backups"
    # A run whose tar fails leaves no partial archive or checksum behind, and prunes nothing.
    mkdir -p "$TEST_ROOT/failtar"
    cat > "$TEST_ROOT/failtar/tar" <<'TAREOF'
#!/bin/bash
: > ./invoked
printf 'partial\n'
exit 1
TAREOF
    chmod +x "$TEST_ROOT/failtar/tar"
    listing_before=$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)
    rc=0
    (cd "$TEST_ROOT/failtar" && PATH="$TEST_ROOT/failtar:$PATH" sched_ctl backup --scheduled >/dev/null 2>"$TEST_ROOT/failtar.err") || rc=$?
    test -f "$TEST_ROOT/failtar/invoked"
    test ! -e "$TEST_ROOT/failtar/-"
    if [ "$rc" -eq 0 ] || [ "$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)" != "$listing_before" ]; then
        echo "A failed scheduled backup (rc=$rc) left files behind:" >&2
        diff <(printf '%s\n' "$listing_before") <(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort) >&2 || true
        cat "$TEST_ROOT/failtar.err" >&2
        exit 1
    fi
    # The same for a manual run, which would otherwise have an older manual backup to remove.
    listing_before=$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)
    rc=0
    (cd "$TEST_ROOT/failtar" && PATH="$TEST_ROOT/failtar:$PATH" sched_ctl backup >/dev/null 2>&1) || rc=$?
    test "$rc" -ne 0
    test "$(find "$SCHED_DIR/backups" -mindepth 1 | LC_ALL=C sort)" = "$listing_before"
    # A manual backup with --no-prune, or with an invalid KEEP, removes nothing.
    sched_archives() { find "$SCHED_DIR/backups" -maxdepth 1 -name 'vesselstack-*.tar.gz' | LC_ALL=C sort; }
    for args in "--no-prune|VESSELSTACK_BACKUP_KEEP=2" "|VESSELSTACK_BACKUP_KEEP=08"; do
        write_sched_env "$SCHED_DIR/backups" "${args#*|}"
        before=$(sched_archives)
        # shellcheck disable=SC2086  # an empty option must disappear
        sched_ctl backup ${args%|*} >/dev/null 2>&1
        test -z "$(comm -23 <(printf '%s\n' "$before") <(sched_archives))"
    done
    write_sched_env "$SCHED_DIR/backups"
    # A manual backup keeps itself and the newest other manual one, and touches no other kind.
    before=$(sched_archives)
    manual_archive=$(sched_ctl backup 2>"$TEST_ROOT/prune.err" | tail -n 1)
    after=$(sched_archives)
    test "$(printf '%s\n' "$after" | grep -cE '/vesselstack-[0-9]')" -eq 2
    grep -qxF "$manual_archive" <<<"$after"
    test ! -e "$SCHED_DIR/backups/vesselstack-20190301T000000Z-5.tar.gz"
    test ! -e "$SCHED_DIR/backups/vesselstack-20190303T000000Z-5.tar.gz.sha256"
    grep -q 'Removed old manual backup vesselstack-20190301T000000Z-5.tar.gz' "$TEST_ROOT/prune.err"
    test "$(grep -E -- '-(scheduled|pre-update)-' <<<"$after")" = "$(grep -E -- '-(scheduled|pre-update)-' <<<"$before")"
    # A mounted drive whose folder can be changed by other users is refused.
    chmod 0777 "$SCHED_DIR"
    rc=0
    sched_ctl backup --scheduled >/dev/null 2>&1 || rc=$?
    test "$rc" -eq 1
    rm -rf -- "${SCHED_DIR:?}"
    : > "$TEST_ROOT/mounts"
fi
rm -f -- "$LAST_JSON" "$SYSTEM_ROOT/var/lib/vesselstack/backup-last-archive"

# Power: a fake vcgencmd reporting under-voltage now and since boot (0x50005) only warns.
cat > "$FAKE_BIN/vcgencmd" <<'EOF'
#!/bin/bash
[ "${1:-}" = get_throttled ] && echo "throttled=${FAKE_THROTTLED:-0x0}"
EOF
chmod +x "$FAKE_BIN/vcgencmd"
write_sched_env "$SCHED_DIR/backups" VESSELSTACK_BACKUP_SCHEDULE=off
power_doctor=$(FAKE_THROTTLED=0x50005 sched_doctor)
grep -q 'WARN UNDER-VOLTAGE RIGHT NOW' <<<"$power_doctor"
grep -q 'WARN the CPU is throttled right now' <<<"$power_doctor"
grep -q 'WARN under-voltage has occurred since boot' <<<"$power_doctor"
grep -q 'WARN throttling has occurred since boot' <<<"$power_doctor"
if grep -q 'WARN ARM frequency\|soft temperature' <<<"$power_doctor"; then
    echo 'doctor reported power bits that were not set' >&2
    exit 1
fi
grep -q 'RESULT healthy' <<<"$power_doctor"
grep -q 'OK   no power or temperature throttling' <<<"$(FAKE_THROTTLED=0x0 sched_doctor)"
rm -f -- "$FAKE_BIN/vcgencmd"
# Hide any vcgencmd the host itself provides (a real Raspberry Pi has one in /usr/bin).
NO_VCGENCMD_PATH=$(path_without vcgencmd)
if PATH="$NO_VCGENCMD_PATH" command -v vcgencmd >/dev/null 2>&1; then
    echo 'a host vcgencmd is still visible' >&2
    exit 1
fi
if grep -qi 'throttl' <<<"$(PATH="$NO_VCGENCMD_PATH" sched_doctor)"; then
    echo 'doctor mentioned power without vcgencmd' >&2
    exit 1
fi
# The GPIO shutdown overlay is reported, never edited.
install -d "$SYSTEM_ROOT/boot/firmware"
printf 'dtoverlay=gpio-shutdown,gpio_pin=3,active_low=1,gpio_pull=up\n' > "$SYSTEM_ROOT/boot/firmware/config.txt"
config_before=$(sha256sum "$SYSTEM_ROOT/boot/firmware/config.txt")
grep -q 'INFO a GPIO shutdown' <<<"$(sched_doctor)"
test "$(sha256sum "$SYSTEM_ROOT/boot/firmware/config.txt")" = "$config_before"
rm -f -- "$SYSTEM_ROOT/boot/firmware/config.txt"

# Watchdog and journal lines (the drop-in contents are installer-tested in test-clean-install.sh).
wd_dir="$SYSTEM_ROOT/etc/systemd/system.conf.d"
jd_dir="$SYSTEM_ROOT/etc/systemd/journald.conf.d"
grep -q 'INFO no hardware watchdog device found' <<<"$(sched_doctor)"
grep -q 'WARN the system journal has no VesselStack size cap' <<<"$(sched_doctor)"
install -d "$jd_dir" "$wd_dir" "$SYSTEM_ROOT/dev"
printf '[Journal]\nSystemMaxUse=200M\n' > "$jd_dir/60-vesselstack.conf"
grep -q 'OK   journal size capped at 200M' <<<"$(sched_doctor)"
: > "$SYSTEM_ROOT/dev/watchdog"
# auto only arms on a Raspberry Pi: a different board gets an INFO, a Pi gets the "rerun" WARN.
grep -q 'INFO a hardware watchdog device exists, but VESSELSTACK_WATCHDOG=auto only enables it on a Raspberry Pi' <<<"$(sched_doctor)"
install -d "$SYSTEM_ROOT/proc/device-tree"
printf 'Raspberry Pi 4 Model B Rev 1.5\0' > "$SYSTEM_ROOT/proc/device-tree/model"
grep -q 'WARN a hardware watchdog device exists' <<<"$(sched_doctor)"
printf '[Manager]\nRuntimeWatchdogSec=10s\nRebootWatchdogSec=2min\n' > "$wd_dir/60-vesselstack-watchdog.conf"
# The kernel's state is preferred; without it an empty systemctl answer is "unknown", never OK.
install -d "$SYSTEM_ROOT/sys/class/watchdog/watchdog0"
printf 'active\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
grep -q 'OK   hardware watchdog configured' <<<"$(sched_doctor)"
printf 'inactive\n' > "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
grep -q 'WARN hardware watchdog is configured (10s) but the kernel reports it as "inactive"' <<<"$(sched_doctor)"
rm -f -- "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state"
grep -q 'WARN hardware watchdog is configured (10s) but whether systemd is using it is unknown' <<<"$(sched_doctor)"
rm -f -- "$wd_dir/60-vesselstack-watchdog.conf"
# Another watchdog daemon owns the device: INFO, not "rerun the installer".
owner_doctor=$(FAKE_WATCHDOG_OWNER=1 sched_doctor)
grep -q 'INFO watchdog.service owns the hardware watchdog' <<<"$owner_doctor"
if grep -q 'rerun the installer (VESSELSTACK_WATCHDOG' <<<"$owner_doctor"; then
    echo 'doctor told the owner of watchdog.service to rerun the installer' >&2
    exit 1
fi
# VESSELSTACK_JOURNAL_MAX_USE=off is reported as off, not as a missing cap.
rm -f -- "$jd_dir/60-vesselstack.conf"
write_sched_env "$SCHED_DIR/backups" VESSELSTACK_BACKUP_SCHEDULE=off VESSELSTACK_JOURNAL_MAX_USE=off
grep -q 'INFO the journal size cap is turned off' <<<"$(sched_doctor)"
rm -f -- "$SYSTEM_ROOT/dev/watchdog" "$SYSTEM_ROOT/proc/device-tree/model"

# `vesselstackctl lan`: presets map to the real bind settings, the files are rewritten
# atomically with owner and mode kept, the control panel is never touched, and the risky or
# conflicting cases are refused. Uses its own installation tree.
LAN_ROOT="$TEST_ROOT/lan"
install -d "$LAN_ROOT/config" "$LAN_ROOT/data/boat-chat"
install -d "$LAN_ROOT/common"
cp "$REPO_ROOT/common/lifecycle_lock.py" "$REPO_ROOT/common/config_registry.py" "$REPO_ROOT/common/component_versions.py" "$REPO_ROOT/common/boat_profile.py" "$REPO_ROOT/common/boat_profile_cli.py" "$REPO_ROOT/common/env_file.py" "$REPO_ROOT/common/equipment.py" "$LAN_ROOT/common/"
sed -e "s|^VESSELSTACK_ROOT=.*|VESSELSTACK_ROOT=$LAN_ROOT|" -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=$LAN_ROOT/data|" \
    "$APP_ROOT/config/vesselstack.env" > "$LAN_ROOT/config/vesselstack.env"
printf 'BOAT_CHAT_HOST=0.0.0.0\nBOAT_CHAT_PORT=9876\nOPENAI_API_KEY=keep-this-secret\n' > "$LAN_ROOT/config/boat-chat.env"
printf 'CONTROL_PANEL_HOST=127.0.0.1\nCONTROL_PANEL_PORT=8780\nCONTROL_PANEL_TOKEN=panel-token\n' > "$LAN_ROOT/config/control-panel.env"
printf 'services: {}\n' > "$LAN_ROOT/compose.yml"
chmod 0600 "$LAN_ROOT"/config/*.env
if [ "$(id -u)" -eq 0 ]; then chown 1234:1234 "$LAN_ROOT/config/boat-chat.env"; fi
run_lan() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$LAN_ROOT" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        VESSELSTACK_ENV="${LAN_ENV:-$LAN_ROOT/config/vesselstack.env}" FAKE_CALL_LOG="$TEST_ROOT/lan-calls.log" \
        "$REPO_ROOT/scripts/vesselstackctl" lan "$@"
}
run_lan_ha() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$LAN_ROOT" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" \
        VESSELSTACK_ENV="$LAN_ROOT/config/vesselstack.env" FAKE_CALL_LOG="$TEST_ROOT/lan-calls.log" \
        "$REPO_ROOT/scripts/vesselstackctl" ha-http "$@"
}
run_ctl_ha() { run_lan_ha "$@"; }
lan_value() { sed -n "s/^$2=//p" "$1" | tail -n 1; }
lan_files_digest() { sha256sum "$LAN_ROOT"/config/*.env | sha256sum; }
: > "$TEST_ROOT/lan-calls.log"
grep -q 'Current LAN access: dashboards' <<<"$(run_lan)"
grep -Fq 'Control panel                   127.0.0.1 (never changed by this command)' <<<"$(run_lan)"
# Dry run: prints the plan, changes and starts nothing.
before=$(lan_files_digest)
dry_output=$(run_lan local --dry-run 2>&1)
grep -q 'LAN access: dashboards -> local' <<<"$dry_output"
grep -Eq 'VESSELSTACK_WEB_BIND_ADDRESS +0.0.0.0 +-> 127.0.0.1' <<<"$dry_output"
grep -Eq 'BOAT_CHAT_HOST \(boat-chat.env\) +0.0.0.0 +-> 127.0.0.1' <<<"$dry_output"
grep -Eq 'MQTT_BIND_ADDRESS +\(not set\) +-> 127.0.0.1' <<<"$dry_output"
grep -q 'Dry run: nothing was changed' <<<"$dry_output"
grep -Eq 'HOMEASSISTANT_BIND_ADDRESS +0.0.0.0 +-> 127.0.0.1' <<<"$dry_output"
grep -q 'Home Assistant configuration.yaml: add the managed http block (server_host: 127.0.0.1)' <<<"$dry_output"
grep -q 'SignalK (3000) is host-networked and its server has no bind-address setting' <<<"$dry_output"
HA_CFG="$LAN_ROOT/data/homeassistant/configuration.yaml"
test ! -e "$HA_CFG"
[ "$(lan_files_digest)" = "$before" ] || { echo 'lan --dry-run changed the configuration' >&2; exit 1; }
test ! -s "$TEST_ROOT/lan-calls.log"
# local: all three bind settings move to loopback, other keys, mode and owner stay, and the
# stack is re-applied (compose up, chat restart).
run_lan local >/dev/null 2>&1
for pair in VESSELSTACK_WEB_BIND_ADDRESS=127.0.0.1 VESSELSTACK_DATA_BIND_ADDRESS=127.0.0.1 MQTT_BIND_ADDRESS=127.0.0.1; do
    test "$(lan_value "$LAN_ROOT/config/vesselstack.env" "${pair%%=*}")" = "${pair#*=}"
done
test "$(lan_value "$LAN_ROOT/config/boat-chat.env" BOAT_CHAT_HOST)" = 127.0.0.1
grep -qx 'OPENAI_API_KEY=keep-this-secret' "$LAN_ROOT/config/boat-chat.env"
grep -qx 'BOAT_CHAT_PORT=9876' "$LAN_ROOT/config/boat-chat.env"
test "$(stat -c %a "$LAN_ROOT/config/boat-chat.env")" = 600
test "$(stat -c %a "$LAN_ROOT/config/vesselstack.env")" = 600
if [ "$(id -u)" -eq 0 ]; then test "$(stat -c %u:%g "$LAN_ROOT/config/boat-chat.env")" = 1234:1234; fi
test "$(grep -c '^VESSELSTACK_WEB_BIND_ADDRESS=' "$LAN_ROOT/config/vesselstack.env")" -eq 1
test "$(grep -c '^MQTT_BIND_ADDRESS=' "$LAN_ROOT/config/vesselstack.env")" -eq 1
grep -Eq '^  MQTT_BIND_ADDRESS +127.0.0.1$' <<<"$(run_lan)"
grep -q ' up -d' "$TEST_ROOT/lan-calls.log"
grep -q 'systemctl restart vesselstack-chat.service' "$TEST_ROOT/lan-calls.log"
grep -qx 'CONTROL_PANEL_HOST=127.0.0.1' "$LAN_ROOT/config/control-panel.env"
grep -q 'Current LAN access: local' <<<"$(run_lan)"
# Home Assistant: local creates the stock configuration plus exactly one delimited http block,
# checks it inside the container and restarts only that container.
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" HOMEASSISTANT_BIND_ADDRESS)" = 127.0.0.1
grep -qx 'default_config:' "$HA_CFG"
grep -qx '  server_host: 127.0.0.1' "$HA_CFG"
test "$(grep -c '^http:' "$HA_CFG")" -eq 1
test "$(grep -c 'BEGIN VESSELSTACK MANAGED http bind' "$HA_CFG")" -eq 1
test -f "$LAN_ROOT/data/homeassistant/automations.yaml"
grep -q 'exec -T homeassistant python3 -m homeassistant --script check_config' "$TEST_ROOT/lan-calls.log"
grep -q 'restart homeassistant' "$TEST_ROOT/lan-calls.log"
grep -qx 'configuration.yaml: managed:127.0.0.1' <<<"$(run_ctl_ha status)"
: > "$TEST_ROOT/lan-calls.log"
grep -q 'Already set' <<<"$(run_lan local 2>&1)"
test ! -s "$TEST_ROOT/lan-calls.log"
ha_before=$(sha256sum "$HA_CFG")
run_lan_ha sync >/dev/null 2>&1
test "$(sha256sum "$HA_CFG")" = "$ha_before"
test ! -s "$TEST_ROOT/lan-calls.log"
printf '\n# my own\nlogger:\n  default: warning\n' >> "$HA_CFG"
# dashboards restores the recommended state; the control panel is untouched throughout.
run_lan dashboards >/dev/null 2>&1
# The managed block is gone again; the owner's own lines and the stock content stay.
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" HOMEASSISTANT_BIND_ADDRESS)" = 0.0.0.0
if grep -q 'VESSELSTACK\|server_host' "$HA_CFG"; then echo "unexpected content in $HA_CFG" >&2; exit 1; fi
grep -qx 'logger:' "$HA_CFG"
grep -qx 'default_config:' "$HA_CFG"
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" VESSELSTACK_WEB_BIND_ADDRESS)" = 0.0.0.0
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" VESSELSTACK_DATA_BIND_ADDRESS)" = 127.0.0.1
# An owner-managed http: section is never touched: the other settings still apply, nothing is
# written to configuration.yaml, and the exact manual step is printed.
printf 'http:\n  server_port: 8123\n' >> "$HA_CFG"
ha_before=$(sha256sum "$HA_CFG")
run_lan local >/dev/null 2>"$TEST_ROOT/lan.stderr"
test "$(sha256sum "$HA_CFG")" = "$ha_before"
grep -q 'made NO change\|VesselStack made NO change' "$TEST_ROOT/lan.stderr"
grep -q '    server_host: 127.0.0.1' "$TEST_ROOT/lan.stderr"
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" VESSELSTACK_WEB_BIND_ADDRESS)" = 127.0.0.1
grep -qx 'configuration.yaml: conflict' <<<"$(run_ctl_ha status)"
echo SECURE_APP_ACCESS=true >> "$LAN_ROOT/config/vesselstack.env"
if run_ctl_ha sync >/dev/null 2>&1; then echo "Secure mode accepted an unverified Home Assistant bind" >&2; exit 1; fi
sed -i '/^SECURE_APP_ACCESS=/d' "$LAN_ROOT/config/vesselstack.env"
run_lan dashboards >/dev/null 2>&1
test "$(sha256sum "$HA_CFG")" = "$ha_before"
sed -i '/^http:/,/^  server_port/d' "$HA_CFG"
if grep -q '^http:' "$HA_CFG"; then echo "unexpected content in $HA_CFG" >&2; exit 1; fi

# Hardening against the Home Assistant container (root, writes the same directory): every file
# operation refuses symlinks, hard links and unusual files, never follows a link at the
# destination, and keeps its backup in a root-only directory outside that tree.
HA_DIR="$LAN_ROOT/data/homeassistant"
HA_BACKUP="$SYSTEM_ROOT/var/lib/vesselstack/ha-http-backup"
HA_VICTIM="$TEST_ROOT/ha-victim"
HA_ENV="$LAN_ROOT/config/vesselstack.env"
ha_want() { sed -i "s/^HOMEASSISTANT_BIND_ADDRESS=.*/HOMEASSISTANT_BIND_ADDRESS=$1/" "$HA_ENV"; }
ha_fail() { echo "ha-http hardening: $1" >&2; exit 1; }
ha_victim_intact() { [ "$(cat "$HA_VICTIM")" = 'victim-secret-line' ] || ha_fail "victim file changed ($1)"; }
ha_no_leak() { if grep -rqF 'victim-secret-line' "$HA_DIR" "$HA_BACKUP" 2>/dev/null; then ha_fail "victim content leaked ($1)"; fi; }
printf 'victim-secret-line\n' > "$HA_VICTIM"
ha_want 127.0.0.1
# 1. symlink planted at configuration.yaml: refused, victim neither read nor written.
original_cfg=$(cat "$HA_CFG")
rm -f "$HA_CFG"; ln -s "$HA_VICTIM" "$HA_CFG"
run_lan_ha sync >/dev/null 2>"$TEST_ROOT/ha.stderr" || ha_fail 'sync with a symlink should refuse without failing'
grep -q 'made NO change\|NO change' "$TEST_ROOT/ha.stderr" || ha_fail 'no refusal message for a symlink'
[ -L "$HA_CFG" ] || ha_fail 'symlink was replaced'
ha_victim_intact symlink; ha_no_leak symlink
test "$(run_ctl_ha status | sed -n 's/^configuration.yaml: //p')" = unsafe
rm -f "$HA_CFG"; printf '%s\n' "$original_cfg" > "$HA_CFG"; chmod 0640 "$HA_CFG"
# 2. hard-linked file refused.
ln "$HA_CFG" "$TEST_ROOT/ha-hardlink"
run_lan_ha sync >/dev/null 2>&1 || ha_fail 'sync with a hard link should refuse without failing'
if grep -q VESSELSTACK "$HA_CFG"; then ha_fail 'hard-linked file was modified'; fi
test "$(run_ctl_ha status | sed -n 's/^configuration.yaml: //p')" = unsafe
rm -f "$TEST_ROOT/ha-hardlink"
# 3. symlinked homeassistant directory refused.
mv "$HA_DIR" "$HA_DIR.away"; ln -s "$HA_DIR.away" "$HA_DIR"
run_lan_ha sync >/dev/null 2>&1 || ha_fail 'sync with a symlinked directory should refuse without failing'
if grep -q VESSELSTACK "$HA_DIR.away/configuration.yaml"; then ha_fail 'symlinked directory target was modified'; fi
test "$(run_ctl_ha status | sed -n 's/^configuration.yaml: //p')" = unsafe
rm -f "$HA_DIR"; mv "$HA_DIR.away" "$HA_DIR"
# A group/world-writable directory is refused too.
chmod 0777 "$HA_DIR"
run_lan_ha sync >/dev/null 2>&1 || ha_fail 'sync with a writable directory should refuse without failing'
if grep -q VESSELSTACK "$HA_CFG"; then ha_fail 'writable directory was edited'; fi
chmod 0755 "$HA_DIR"
# 4. failing check_config: the previous file (content, mode, owner) comes back; the backup
# lives outside the Home Assistant directory with root-only mode while the check runs.
if [ "$(id -u)" -eq 0 ]; then chown 1234:1234 "$HA_CFG"; fi
before_sum=$(sha256sum < "$HA_CFG"); before_meta=$(stat -c '%a %u:%g' "$HA_CFG")
if FAKE_HA_CHECK_FAIL=1 FAKE_HA_CHECK_HOOK="stat -c %a '$HA_BACKUP' > '$TEST_ROOT/ha-backup-mode'; ls -A '$HA_BACKUP' > '$TEST_ROOT/ha-backup-list'; ls -A '$HA_DIR' > '$TEST_ROOT/ha-dir-list'" \
    run_lan_ha sync >/dev/null 2>"$TEST_ROOT/ha.stderr"; then ha_fail 'sync should fail when check_config rejects'; fi
grep -q 'previous file was restored' "$TEST_ROOT/ha.stderr" || ha_fail 'no restore message'
[ "$(sha256sum < "$HA_CFG")" = "$before_sum" ] || ha_fail 'content not restored'
[ "$(stat -c '%a %u:%g' "$HA_CFG")" = "$before_meta" ] || ha_fail 'mode/owner not restored'
[ "$(cat "$TEST_ROOT/ha-backup-mode")" = 700 ] || ha_fail 'backup directory is not mode 0700'
grep -q 'configuration.yaml.orig' "$TEST_ROOT/ha-backup-list" || ha_fail 'backup not in the root-only directory'
if grep -q 'orig\|absent\|meta' "$TEST_ROOT/ha-dir-list"; then ha_fail 'backup written inside the Home Assistant directory'; fi
if [ -n "$(ls -A "$HA_BACKUP")" ]; then ha_fail 'backup not cleaned up after restore'; fi
# 5. a symlink swapped in during the check: restore refuses, victim untouched, backup kept.
if FAKE_HA_CHECK_FAIL=1 FAKE_HA_CHECK_HOOK="rm -f '$HA_CFG'; ln -s '$HA_VICTIM' '$HA_CFG'" \
    run_lan_ha sync >/dev/null 2>"$TEST_ROOT/ha.stderr"; then ha_fail 'sync should fail (swap during check)'; fi
grep -q 'could NOT be restored' "$TEST_ROOT/ha.stderr" || ha_fail 'no manual-restore message after a swap'
ha_victim_intact swap; ha_no_leak swap
[ -L "$HA_CFG" ] || ha_fail 'swapped symlink was followed or replaced'
[ -f "$HA_BACKUP/configuration.yaml.orig" ] || ha_fail 'backup was not kept after a refused restore'
test "$(stat -c %a "$HA_BACKUP")" = 700
rm -f "$HA_CFG" "$HA_BACKUP"/*
# ... and the same with the directory swapped for a symlink.
printf '%s\n' "$original_cfg" > "$HA_CFG"
if FAKE_HA_CHECK_FAIL=1 FAKE_HA_CHECK_HOOK="mv '$HA_DIR' '$HA_DIR.away'; ln -s '$TEST_ROOT/ha-decoy' '$HA_DIR'" \
    run_lan_ha sync >/dev/null 2>"$TEST_ROOT/ha.stderr"; then ha_fail 'sync should fail (directory swap)'; fi
grep -q 'could NOT be restored' "$TEST_ROOT/ha.stderr" || ha_fail 'no manual-restore message after a directory swap'
rm -f "$HA_DIR"; mv "$HA_DIR.away" "$HA_DIR"; rm -f "$HA_BACKUP"/*
# 6. originally missing file + failing check: removed again (by name, relative to the directory).
rm -f "$HA_CFG"
if FAKE_HA_CHECK_FAIL=1 run_lan_ha sync >/dev/null 2>&1; then ha_fail 'sync should fail (created file)'; fi
[ ! -e "$HA_CFG" ] || ha_fail 'created file was not removed after a failing check'
# 7. normal replace/remove keeps the owner's lines, mode and owner.
printf '%s\n' "$original_cfg" > "$HA_CFG"; chmod 0640 "$HA_CFG"
if [ "$(id -u)" -eq 0 ]; then chown 1234:1234 "$HA_CFG"; fi
meta=$(stat -c '%a %u:%g' "$HA_CFG")
run_lan_ha sync >/dev/null 2>&1
grep -qx '  server_host: 127.0.0.1' "$HA_CFG"
[ "$(stat -c '%a %u:%g' "$HA_CFG")" = "$meta" ] || ha_fail 'mode/owner changed by sync'
ha_want 0.0.0.0
run_lan_ha sync >/dev/null 2>&1
if grep -q 'VESSELSTACK\|server_host' "$HA_CFG"; then ha_fail 'block not removed'; fi
[ "$(stat -c '%a %u:%g' "$HA_CFG")" = "$meta" ] || ha_fail 'mode/owner changed by removal'
[ "$(cat "$HA_CFG")" = "$original_cfg" ] || ha_fail 'user content changed'
ha_victim_intact final
test "$(lan_value "$LAN_ROOT/config/boat-chat.env" BOAT_CHAT_HOST)" = 0.0.0.0
grep -q 'Current LAN access: dashboards' <<<"$(run_lan)"
# all needs --yes (it opens Prometheus, which has no login); the dry run does not.
before=$(lan_files_digest)
if run_lan all >/dev/null 2>"$TEST_ROOT/lan.stderr"; then echo 'lan all ran without --yes' >&2; exit 1; fi
grep -q "repeat with --yes" "$TEST_ROOT/lan.stderr"
grep -q 'Prometheus has no login' "$TEST_ROOT/lan.stderr"
[ "$(lan_files_digest)" = "$before" ]
run_lan all --dry-run >/dev/null 2>&1
run_lan all --yes >/dev/null 2>&1
test "$(lan_value "$LAN_ROOT/config/vesselstack.env" VESSELSTACK_DATA_BIND_ADDRESS)" = 0.0.0.0
grep -q 'Current LAN access: all' <<<"$(run_lan)"
run_lan dashboards >/dev/null 2>&1
# A hand-edited combination is reported as custom.
set_value() { sed -i "s|^$2=.*|$2=$3|" "$1"; }
set_value "$LAN_ROOT/config/vesselstack.env" VESSELSTACK_DATA_BIND_ADDRESS 192.0.2.10
grep -q 'Current LAN access: custom' <<<"$(run_lan)"
run_lan dashboards >/dev/null 2>&1
# Refusals: unknown preset, extra argument, unknown option; nothing changes.
before=$(lan_files_digest)
for bad in bogus 'local dashboards' --bogus '0.0.0.0'; do
    # shellcheck disable=SC2086  # word splitting of the case is intended
    if run_lan $bad >/dev/null 2>&1; then echo "lan accepted: $bad" >&2; exit 1; fi
done
[ "$(lan_files_digest)" = "$before" ]
# Firewall interplay: with the firewall on and wlan0 untrusted, opening the LAN is refused
# (explicitly naming the interface and what is blocked), unless acknowledged; loopback is fine.
printf 'VESSELSTACK_FIREWALL_ENABLE=true\nVESSELSTACK_UNTRUSTED_INTERFACE=wlan0\n' >> "$LAN_ROOT/config/vesselstack.env"
run_lan local >/dev/null 2>&1
before=$(lan_files_digest)
if FAKE_DEFAULT_ROUTE_IF=wlan0 run_lan dashboards >/dev/null 2>"$TEST_ROOT/lan.stderr"; then echo 'lan opened the LAN against the firewall' >&2; exit 1; fi
grep -q 'treats wlan0 as untrusted' "$TEST_ROOT/lan.stderr"
grep -q 'blocked from the home page 9878, Grafana 9877, InfluxDB 8086, Prometheus 9090 and MQTT 1883' "$TEST_ROOT/lan.stderr"
grep -q 'This machine reaches your network over wlan0 itself' "$TEST_ROOT/lan.stderr"
grep -q 'Refusing to change LAN access while the firewall would block it' "$TEST_ROOT/lan.stderr"
[ "$(lan_files_digest)" = "$before" ]
run_lan dashboards --dry-run >/dev/null 2>&1 && { echo 'dry run hid the firewall conflict' >&2; exit 1; }
run_lan dashboards --allow-firewall-conflict >/dev/null 2>&1
test "$(lan_value "$LAN_ROOT/config/boat-chat.env" BOAT_CHAT_HOST)" = 0.0.0.0
printf 'VESSELSTACK_FIREWALL_STRICT=true\nVESSELSTACK_FIREWALL_ALLOW_TCP=22\n' >> "$LAN_ROOT/config/vesselstack.env"
run_lan local >/dev/null 2>&1
if run_lan dashboards >/dev/null 2>"$TEST_ROOT/lan.stderr"; then echo 'lan opened the LAN against the strict firewall' >&2; exit 1; fi
grep -q 'everything except the allow-listed TCP ports (22)' "$TEST_ROOT/lan.stderr"
# The Boat Chat Settings page override wins over boat-chat.env: say so.
sed -i '/^VESSELSTACK_FIREWALL_/d' "$LAN_ROOT/config/vesselstack.env"
printf 'BOAT_CHAT_HOST=0.0.0.0\n' > "$LAN_ROOT/data/boat-chat/boat-chat.env"
run_lan dashboards >/dev/null 2>&1
override_output=$(run_lan local 2>&1)
grep -q "Settings page overrides BOAT_CHAT_HOST with 0.0.0.0" <<<"$override_output"
rm -f -- "$LAN_ROOT/data/boat-chat/boat-chat.env"
# A symlinked service-writable file is refused before anything is written.
run_lan dashboards >/dev/null 2>&1
mv "$LAN_ROOT/config/boat-chat.env" "$LAN_ROOT/config/boat-chat.real"
ln -s boat-chat.real "$LAN_ROOT/config/boat-chat.env"
before=$(sha256sum "$LAN_ROOT/config/vesselstack.env")
if run_lan local >/dev/null 2>"$TEST_ROOT/lan.stderr"; then echo 'lan edited through a symlink' >&2; exit 1; fi
grep -q 'unsafe' "$TEST_ROOT/lan.stderr"
[ "$(sha256sum "$LAN_ROOT/config/vesselstack.env")" = "$before" ]
rm -f -- "$LAN_ROOT/config/boat-chat.env"
mv "$LAN_ROOT/config/boat-chat.real" "$LAN_ROOT/config/boat-chat.env"

# Docker-mode SignalK: doctor names the root-owned bind-mount source, the symptom
# and the one-line fix when the container is not running; other modes stay silent.
if grep -q 'SignalK data directory' <<<"$doctor_output"; then
    echo 'doctor reported SignalK data directory outside docker mode' >&2
    exit 1
fi
DOCTOR_DATA="$TEST_ROOT/doctor-data"
install -d "$DOCTOR_DATA/signalk"
sed -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=$DOCTOR_DATA|" \
    "$APP_ROOT/config/vesselstack.env" > "$TEST_ROOT/doctor.env"
printf 'SIGNALK_MODE=docker\n' >> "$TEST_ROOT/doctor.env"
run_doctor() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
        VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$TEST_ROOT/doctor.env" \
        "$REPO_ROOT/scripts/vesselstackctl" doctor 2>&1 || true
}
if [ "$(id -u)" -eq 0 ]; then
    chown 0:0 "$DOCTOR_DATA/signalk"
    chmod 0755 "$DOCTOR_DATA/signalk"
    broken_output=$(run_doctor)
    grep -q 'FAIL SignalK container is not running and its data directory' <<<"$broken_output"
    grep -Fq "sudo chown -R 1000:1000 $DOCTOR_DATA/signalk && docker restart vesselstack-signalk" <<<"$broken_output"
    chown 1000:1000 "$DOCTOR_DATA/signalk"
    chmod 0750 "$DOCTOR_DATA/signalk"
    fixed_output=$(run_doctor)
    grep -q 'OK   SignalK data directory is writable' <<<"$fixed_output"
    if grep -q 'FAIL SignalK container' <<<"$fixed_output"; then
        echo 'doctor still reports the fixed SignalK data directory' >&2
        exit 1
    fi
fi

# Signal K data path in doctor: managed modes only, always a WARN (never a FAIL), and the
# InfluxDB token reaches docker through the environment, never an argument.
DP_BIN="$TEST_ROOT/datapath-bin"
install -d "$DP_BIN"
cat > "$DP_BIN/docker" <<'EOF2'
#!/bin/bash
if [ "${1:-}" = exec ] && [[ " $* " == *" influx query --raw "* ]]; then
    printf '%s\n' "$*" >> "$DP_BIN_LOG"
    [ -z "${FAKE_INFLUX_FAIL:-}" ] || exit 1
    [ -n "${INFLUX_TOKEN:-}" ] || exit 1
    [ -z "${FAKE_INFLUX_REJECT:-}" ] || [ "$INFLUX_TOKEN" != "$FAKE_INFLUX_REJECT" ] || { echo "401 Unauthorized: unauthorized access" >&2; exit 1; }
    if [[ "$*" == *"-1h"* ]]; then
        [ -z "${FAKE_INFLUX_NEWEST:-}" ] || printf '#datatype,string,long,dateTime:RFC3339\r\n,result,table,_time\r\n,,0,%s\r\n\r\n' "$FAKE_INFLUX_NEWEST"
    else
        [ -z "${FAKE_INFLUX_COUNT:-}" ] || printf '#datatype,string,long,long\r\n,result,table,_value\r\n,,0,%s\r\n\r\n' "$FAKE_INFLUX_COUNT"
    fi
    exit 0
fi
if [ "${1:-}" = compose ] && [[ " $* " == *" --status running --services "* ]]; then
    "$FAKE_BIN/docker" "$@"
    echo signalk
    exit 0
fi
exec "$FAKE_BIN/docker" "$@"
EOF2
chmod +x "$DP_BIN/docker"
DP_DATA="$TEST_ROOT/datapath-data"
DP_ENV="$TEST_ROOT/datapath.env"
install -d "$DP_DATA/signalk/plugin-config-data"
if [ "$(id -u)" -eq 0 ]; then chown 1000:1000 "$DP_DATA/signalk"; fi  # doctor expects the container uid to own it
sed -e "s|^VESSELSTACK_DATA=.*|VESSELSTACK_DATA=$DP_DATA|" "$APP_ROOT/config/vesselstack.env" \
    | grep -vE '^(SIGNALK_MODE|SIGNALK_DATAPATH_AUTOCONFIG|SOCKETCAN_ENABLE|SOCKETCAN_INTERFACE|INFLUXDB_TOKEN|INFLUXDB_ORG|INFLUXDB_RAW_BUCKET|VESSELSTACK_DISABLED_COMPONENTS)=' > "$DP_ENV.base"
printf 'SIGNALK_MODE=docker\nINFLUXDB_TOKEN=test-token-not-secret\nINFLUXDB_ORG=vessel\nINFLUXDB_RAW_BUCKET=boatraw\n' >> "$DP_ENV.base"
dp_doctor() {  # extra env lines for the settings file; VAR=value arguments for the process
    local lines=() assigns=() item
    for item in "$@"; do case "$item" in FAKE_*) assigns+=("$item") ;; *) lines+=("$item") ;; esac; done
    { cat "$DP_ENV.base"; [ "${#lines[@]}" -eq 0 ] || printf '%s\n' "${lines[@]}"; } > "$DP_ENV"
    env "${assigns[@]}" DP_BIN_LOG="$TEST_ROOT/datapath-docker.log" FAKE_BIN="$FAKE_BIN" PATH="$DP_BIN:$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
        VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$DP_ENV" \
        VESSELSTACK_SYS_CLASS_NET="$TEST_ROOT/datapath-net" \
        "$REPO_ROOT/scripts/vesselstackctl" doctor 2>&1 || true
}
: > "$TEST_ROOT/datapath-docker.log"
DP_CONFIG="$DP_DATA/signalk/plugin-config-data/signalk-to-influxdb2.json"
DP_SKIP="$SYSTEM_ROOT/var/lib/vesselstack/signalk-datapath-skipped"
install -d "$SYSTEM_ROOT/var/lib/vesselstack"
rm -f -- "$DP_CONFIG" "$DP_SKIP"
out=$(dp_doctor)
grep -q 'WARN the Signal K InfluxDB plugin has no configuration' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
printf '{"enabled": false, "configuration": {}}\n' > "$DP_CONFIG"
out=$(dp_doctor)
grep -q 'WARN the Signal K InfluxDB plugin is disabled' <<<"$out"
printf '{"enabled": true, "configuration": {}}\n' > "$DP_CONFIG"
out=$(dp_doctor "FAKE_INFLUX_NEWEST=$(date -u -d '-20 seconds' +%Y-%m-%dT%H:%M:%SZ)" FAKE_INFLUX_COUNT=412)
grep -Eq 'OK   Signal K data reaches InfluxDB: newest point [0-9]+s ago, 412 points in the last 10 minutes' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
# The token is in the environment of the docker client, not in any argument.
if grep -q 'test-token-not-secret' "$TEST_ROOT/datapath-docker.log"; then echo 'doctor put the InfluxDB token on a command line' >&2; exit 1; fi
grep -q -- 'exec -e INFLUX_TOKEN -e INFLUX_ORG vesselstack-influxdb influx query --raw' "$TEST_ROOT/datapath-docker.log"
# A writer token InfluxDB no longer knows (after a wipe or restore) is called out, and neither
# token ever appears in an argument. A valid one passes.
printf '{"enabled": true, "configuration": {"influxes": [{"token": "stale-writer-token-not-secret"}]}}\n' > "$DP_CONFIG"
out=$(dp_doctor "FAKE_INFLUX_NEWEST=$(date -u -d '-20 seconds' +%Y-%m-%dT%H:%M:%SZ)" FAKE_INFLUX_COUNT=412 FAKE_INFLUX_REJECT=stale-writer-token-not-secret)
grep -q 'WARN the Signal K InfluxDB writer token was rejected' <<<"$out"
grep -q 'plugin-config-data/signalk-to-influxdb2.json' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
if grep -q 'Signal K data reaches InfluxDB' <<<"$out"; then echo 'doctor called a rejected writer token healthy' >&2; exit 1; fi
out=$(dp_doctor "FAKE_INFLUX_NEWEST=$(date -u -d '-20 seconds' +%Y-%m-%dT%H:%M:%SZ)" FAKE_INFLUX_COUNT=412 FAKE_INFLUX_REJECT=some-other-token)
grep -q 'OK   Signal K data reaches InfluxDB' <<<"$out"
if grep -q 'stale-writer-token-not-secret' "$TEST_ROOT/datapath-docker.log"; then echo 'doctor put the writer token on a command line' >&2; exit 1; fi
printf '{"enabled": true, "configuration": {}}\n' > "$DP_CONFIG"
out=$(dp_doctor "FAKE_INFLUX_NEWEST=$(date -u -d '-30 minutes' +%Y-%m-%dT%H:%M:%SZ)" FAKE_INFLUX_COUNT=0)
grep -Eq 'WARN the newest Signal K point in InfluxDB is 3[01] minutes old' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
out=$(dp_doctor)
grep -q 'WARN no Signal K data in InfluxDB in the last hour' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
out=$(dp_doctor FAKE_INFLUX_FAIL=1)
grep -q 'WARN could not query InfluxDB to check the Signal K data path' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
# SocketCAN with no frames received is called out; frames received are not.
install -d "$TEST_ROOT/datapath-net/can0/statistics"
printf '0\n' > "$TEST_ROOT/datapath-net/can0/statistics/rx_packets"
out=$(dp_doctor SOCKETCAN_ENABLE=true SOCKETCAN_INTERFACE=can0)
grep -q 'WARN SocketCAN interface can0 has received 0 packets' <<<"$out"
printf '9120\n' > "$TEST_ROOT/datapath-net/can0/statistics/rx_packets"
out=$(dp_doctor SOCKETCAN_ENABLE=true SOCKETCAN_INTERFACE=can0)
if grep -q 'received 0 packets' <<<"$out"; then echo 'doctor flagged a CAN interface that receives frames' >&2; exit 1; fi
# A skipped install (npm prune guard) is reported and takes precedence.
printf '2026-11-13T10:00:00Z their-plugin\n' > "$DP_SKIP"
out=$(dp_doctor)
grep -q 'WARN the signalk-to-influxdb2 plugin was not installed because npm would remove packages' <<<"$out"
grep -q 'their-plugin' <<<"$out"
grep -q 'RESULT healthy' <<<"$out"
rm -f -- "$DP_SKIP"
out=$(dp_doctor SIGNALK_DATAPATH_AUTOCONFIG=false)
grep -q 'INFO Signal K data path automation is off' <<<"$out"
# Existing mode is not judged at all.
sed -i 's|^SIGNALK_MODE=docker$|SIGNALK_MODE=existing|' "$DP_ENV.base"
out=$(dp_doctor)
if grep -qE 'Signal K (InfluxDB|data reaches)|signalk-to-influxdb2|no Signal K data' <<<"$out"; then echo 'doctor judged the data path of an existing Signal K' >&2; exit 1; fi

unsafe="$BACKUP_ROOT/unsafe.tar.gz"
python3 - "$unsafe" "${APP_ROOT#/}" <<'PY'
import io
import sys
import tarfile

with tarfile.open(sys.argv[1], "w:gz") as bundle:
    info = tarfile.TarInfo(f"vesselstack-backup/{sys.argv[2]}/../../escape")
    payload = b"unsafe\n"
    info.size = len(payload)
    bundle.addfile(info, io.BytesIO(payload))
PY
(cd "$BACKUP_ROOT" && sha256sum "$(basename "$unsafe")" > "$(basename "$unsafe").sha256")
if run_ctl verify-backup "$unsafe" >/dev/null 2>&1; then
    echo 'Unsafe traversal archive was accepted' >&2
    exit 1
fi

suid="$BACKUP_ROOT/suid.tar.gz"
python3 - "$suid" "${DATA_ROOT#/}" <<'PY'
import io
import sys
import tarfile

with tarfile.open(sys.argv[1], "w:gz") as bundle:
    info = tarfile.TarInfo(f"vesselstack-backup/{sys.argv[2]}/escalate")
    payload = b"x"
    info.size = len(payload)
    info.mode = 0o4755
    bundle.addfile(info, io.BytesIO(payload))
PY
(cd "$BACKUP_ROOT" && sha256sum "$(basename "$suid")" > "$(basename "$suid").sha256")
if run_ctl verify-backup "$suid" >/dev/null 2>&1; then
    echo 'setuid archive member was accepted' >&2
    exit 1
fi
if run_ctl restore "$suid" --yes >/dev/null 2>&1; then
    echo 'restore accepted a setuid archive' >&2
    exit 1
fi

# Restore swaps trees: files created after the backup must not mix into the result,
# and the previous trees are kept.
printf 'changed\n' > "$DATA_ROOT/state.txt"
printf 'wal after backup\n' > "$DATA_ROOT/created-after-backup.wal"
printf 'unit two\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
printf 'UPDATE_KEY=two\n' > "$SYSTEM_ROOT/etc/vesselstack/update.env"
rm -f -- "$TEST_ROOT/installer-ran"
# Units this system has but the archive does not (a newer release than the backup) are turned
# off and reported; an owner-made unit is left alone.
install -d "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants"
printf 'newer\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.timer"
printf 'newer\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.service"
printf 'owner\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-custom.service"
ln -s ../vesselstack-alerts.timer "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants/vesselstack-alerts.timer"
ln -s ../vesselstack-custom.service "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants/vesselstack-custom.service"
install -d -m 0755 "$SYSTEM_ROOT/var/lib/vesselstack"
: > "$FAKE_BIN/calls.log"
# A proposal store folder that is its own mount (here a bind mount of the same disk) could not be written back:
# the restore says so before it stops or moves anything.
store_dir="$SYSTEM_ROOT/var/lib/vesselstack-agent-write"
[ ! -e "$store_dir" ] || { echo "the store folder already exists; this check would not be a clean one" >&2; exit 1; }
install -d -m 0700 "$store_dir"
mount --bind "$store_dir" "$store_dir"
trees_before=$(sha256sum "$APP_ROOT/config/vesselstack.env" "$DATA_ROOT/state.txt")
: > "$FAKE_BIN/calls.log"
mounted_rc=0
run_ctl restore "$archive" --yes >"$TEST_ROOT/mounted.out" 2>&1 || mounted_rc=$?
left=$(find "$store_dir" "$SYSTEM_ROOT/var/lib" -maxdepth 1 -name '.restore-probe*')
umount "$store_dir"
rmdir "$store_dir"
[ "$mounted_rc" -ne 0 ] || { echo 'restore went on with a mounted store folder' >&2; exit 1; }
grep -q '^Refusing to restore: a file cannot be renamed .*Nothing was changed' "$TEST_ROOT/mounted.out" || {
    cat "$TEST_ROOT/mounted.out" >&2; exit 1; }
[ ! -e "$SYSTEM_ROOT/var/lib/vesselstack/restore/current" ] || { echo 'a journal was left' >&2; exit 1; }
[ "$trees_before" = "$(sha256sum "$APP_ROOT/config/vesselstack.env" "$DATA_ROOT/state.txt")" ]
if grep -Eq '^systemctl (stop|start|disable)|^docker compose .* (stop|down|up)' "$FAKE_BIN/calls.log"; then
    echo 'the refused restore touched services' >&2; exit 1
fi
[ -z "$left" ] || { echo "the probe left: $left" >&2; exit 1; }

restore_output=$(run_ctl restore "$archive" --yes)
grep -q 'Restore completed' <<<"$restore_output"
grep -qx 'Turned off because the restored version does not have them:' <<<"$restore_output" || {
    echo 'Restore did not report the units it turned off' >&2
    exit 1
}
grep -qx '  Telegram alerts (vesselstack-alerts.timer)' <<<"$restore_output"
if [ -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.timer" ] || \
   [ -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-alerts.service" ] || \
   [ -L "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants/vesselstack-alerts.timer" ]; then
    echo 'Restore left a unit the restored version does not have' >&2
    exit 1
fi
grep -qx 'owner' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-custom.service"
test -L "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants/vesselstack-custom.service"
rm -f -- "$SYSTEM_ROOT/etc/systemd/system/vesselstack-custom.service" \
    "$SYSTEM_ROOT/etc/systemd/system/timers.target.wants/vesselstack-custom.service"
grep -qx 'version one' "$DATA_ROOT/state.txt"
test ! -e "$DATA_ROOT/created-after-backup.wal"
check_restored_links 'restore'
[ "$(stat -c %u:%g "$DATA_ROOT/state.txt")" = 1234:1234 ] || {
    echo 'Restore did not preserve numeric ownership' >&2
    exit 1
}
grep -qx 'unit one' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
grep -qx 'UPDATE_KEY=one' "$SYSTEM_ROOT/etc/vesselstack/update.env"
grep -q -- '--start' "$TEST_ROOT/installer-ran"
pre_datas=("$DATA_ROOT".pre-restore-*)
pre_data=${pre_datas[0]}
grep -qx 'changed' "$pre_data/state.txt"
test -e "$pre_data/created-after-backup.wal"
test -d "$(printf '%s\n' "$APP_ROOT".pre-restore-* | head -n 1)"
for leftover in "$TEST_ROOT"/opt/.vesselstack-restore.*; do
    [ ! -e "$leftover" ] || { echo 'Restore left a staging directory behind' >&2; exit 1; }
done
# A restore that finished leaves no pending journal, only a small record that it committed.
RESTORE_RECORDS="$SYSTEM_ROOT/var/lib/vesselstack/restore"
# Only the restore directory is private; /var/lib/vesselstack keeps its mode (the alerts service reads it).
[ "$(stat -c %a "$SYSTEM_ROOT/var/lib/vesselstack")" = 755 ] || { echo 'The restore changed the mode of /var/lib/vesselstack' >&2; exit 1; }
[ "$(stat -c %a "$RESTORE_RECORDS")" = 700 ] || { echo 'The restore directory is not private' >&2; exit 1; }
[ ! -e "$RESTORE_RECORDS/current" ] || { echo 'A finished restore left restore/current behind' >&2; exit 1; }
done_records=("$RESTORE_RECORDS"/done-*)
if ! grep -qx 'phase=committed' "${done_records[0]}/state"; then
    echo 'A finished restore did not leave a committed record' >&2
    exit 1
fi
if [ -e "${done_records[0]}/files" ] || [ -e "${done_records[0]}/controller" ]; then
    echo 'The committed record still holds the system file snapshot or the controller copy' >&2
    exit 1
fi
# The Control Panel and the timers read or write the trees, so they are stopped for the swap.
grep -qx 'systemctl stop vesselstack-control-panel.service' "$FAKE_BIN/calls.log" || {
    echo 'Restore did not stop the Control Panel' >&2
    exit 1
}
grep -Eq '^systemctl stop vesselstack-[a-z-]+\.timer$' "$FAKE_BIN/calls.log" || {
    echo 'Restore did not stop a VesselStack timer' >&2
    exit 1
}
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*

# A backup made by 0.9.1 or earlier: the same trees, archived with the old transform scope, so every symbolic
# link target carries the prefix. It still verifies, and the restore writes the original link text.
legacy_archive="$BACKUP_ROOT/vesselstack-legacy.tar.gz"
# The old form, made from the archive above member by member: only symbolic link targets change, exactly
# as GNU tar's default transform scope (rsh) wrote them.
python3 - "$archive" "$legacy_archive" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1], "r:gz") as src, tarfile.open(sys.argv[2], "w:gz", format=src.format) as out:
    for member in src.getmembers():
        if member.issym():
            member.linkname = "vesselstack-backup/" + member.linkname
        out.addfile(member, src.extractfile(member) if member.isreg() else None)
PY
legacy_listing=$(tar -tvzf "$legacy_archive")
grep -q '/\.bin/js-yaml -> vesselstack-backup/\.\./js-yaml/bin/js-yaml\.js$' <<<"$legacy_listing" || {
    echo 'The crafted legacy archive does not have the old link form' >&2; exit 1; }
(cd "$BACKUP_ROOT" && sha256sum "$(basename "$legacy_archive")" > "$(basename "$legacy_archive").sha256")
legacy_sum=$(cat "$legacy_archive.sha256")
run_ctl verify-backup "$legacy_archive" | grep -q 'Backup verified'
ln -sfn ../nowhere "$LINK_NM/.bin/js-yaml"
legacy_output=$(run_ctl restore "$legacy_archive" --yes --skip-installer 2>&1)
grep -q 'has no record of' <<<"$legacy_output"
grep -q 'Restore completed' <<<"$legacy_output"
check_restored_links 'legacy restore'
if [ "$(cat "$legacy_archive.sha256")" != "$legacy_sum" ] || \
   ! (cd "$BACKUP_ROOT" && sha256sum -c --quiet "$(basename "$legacy_archive").sha256"); then
    echo 'The legacy archive or its checksum changed' >&2; exit 1
fi
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*
# A legacy link that leaves the tree once the prefix is stripped is still refused.
legacy_bad="$BACKUP_ROOT/vesselstack-legacy-bad.tar.gz"
python3 - "$legacy_bad" "${DATA_ROOT#/}" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1], "w:gz") as bundle:
    info = tarfile.TarInfo(f"vesselstack-backup/{sys.argv[2]}/escape")
    info.type = tarfile.SYMTYPE
    info.linkname = "vesselstack-backup/../../../../etc"
    bundle.addfile(info)
PY
(cd "$BACKUP_ROOT" && sha256sum "$(basename "$legacy_bad")" > "$(basename "$legacy_bad").sha256")
if run_ctl verify-backup "$legacy_bad" >/dev/null 2>&1; then
    echo 'A legacy link that escapes after stripping was accepted' >&2
    exit 1
fi
rm -f -- "$legacy_archive" "$legacy_archive.sha256" "$legacy_bad" "$legacy_bad.sha256"

# The command line holds an archive to the record this computer made when it wrote it. A copy under the same name
# with other bytes (here recompressed, with a new .sha256 beside it) is refused before anything is touched.
install -d "$TEST_ROOT/altered"
altered="$TEST_ROOT/altered/$(basename "$archive")"
gzip -dc "$archive" | gzip -1 -n > "$altered"
(cd "$TEST_ROOT/altered" && sha256sum "$(basename "$altered")" > "$(basename "$altered").sha256")
run_ctl verify-backup "$altered" >/dev/null
printf 'kept by a refused restore\n' > "$DATA_ROOT/refused-marker"
: > "$FAKE_BIN/calls.log"
if run_ctl restore "$altered" --yes --skip-installer >"$TEST_ROOT/altered.out" 2>&1; then
    echo 'restore accepted an archive that differs from the record of it' >&2
    exit 1
fi
grep -q 'does not match the record this computer made' "$TEST_ROOT/altered.out"
[ -e "$DATA_ROOT/refused-marker" ]
if grep -Eq 'docker compose.* (down|stop|rm)( |$)|^systemctl stop' "$FAKE_BIN/calls.log"; then
    echo 'A refused restore stopped something' >&2
    exit 1
fi
[ -z "$(find "$TEST_ROOT/opt" -maxdepth 1 -name '.vesselstack-restore.*')" ]
altered_output=$(run_ctl restore "$altered" --yes --skip-installer --ignore-backup-record 2>&1)
grep -q 'restoring it anyway' <<<"$altered_output"
grep -q 'Restore completed' <<<"$altered_output"
[ ! -e "$DATA_ROOT/refused-marker" ]
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*
# Without a record (a new computer) or with one that others could have written, it warns and carries on.
receipt="$SYSTEM_ROOT/var/lib/vesselstack/backup-receipts/$(basename "$archive")"
cp -p "$receipt" "$TEST_ROOT/receipt.saved"
rm -- "$receipt"
missing_output=$(run_ctl restore "$altered" --yes --skip-installer 2>&1)
grep -q 'has no record of' <<<"$missing_output"
grep -q 'Restore completed' <<<"$missing_output"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*
cp -p "$TEST_ROOT/receipt.saved" "$receipt"
chmod 0666 "$receipt"
unsafe_output=$(run_ctl restore "$altered" --yes --skip-installer 2>&1)
grep -q 'cannot be read or trusted' <<<"$unsafe_output"
grep -q 'Restore completed' <<<"$unsafe_output"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*
cp "$TEST_ROOT/receipt.saved" "$receipt"
chmod 0600 "$receipt"
# The bytes that are unpacked must be the ones that were checked: the drive swaps the file after the checks.
cp "$archive" "$TEST_ROOT/swap.saved"
printf 'kept by a refused restore\n' > "$DATA_ROOT/refused-marker"
if FAKE_DF_HOOK="cp -- '$altered' '$archive'" run_ctl restore "$archive" --yes --skip-installer >"$TEST_ROOT/swap.out" 2>&1; then
    echo 'restore accepted an archive that changed after it was checked' >&2
    exit 1
fi
grep -q 'changed while it was being read' "$TEST_ROOT/swap.out"
[ -e "$DATA_ROOT/refused-marker" ]
[ -z "$(find "$TEST_ROOT/opt" -maxdepth 1 -name '.vesselstack-restore.*')" ]
cp -- "$TEST_ROOT/swap.saved" "$archive"
rm -rf -- "$TEST_ROOT/altered" "$TEST_ROOT/swap.saved" "$TEST_ROOT/receipt.saved" "$DATA_ROOT/refused-marker"

# A restore brings the owner data file, its marker and the snapshots back with their owner and mode. The
# restore right after this one puts the earlier backup back.
run_ctl restore "$owner_archive" --yes --skip-installer >/dev/null 2>&1
for owner_entry in '600 boat_owner.sqlite' '600 boat_owner.created' '700 snapshots'; do
    [ "$(stat -c '%a %u/%g' "$DATA_ROOT/boat-chat/data/${owner_entry#* }")" = "${owner_entry%% *} $owner_ids" ]
done
[ "$(stat -c '%a %u/%g' "$DATA_ROOT"/boat-chat/data/snapshots/owner-000001-*.sqlite)" = "600 $owner_ids" ]
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*

# A restore whose InfluxDB setup fails has started more writers than before by the time it rolls back: the
# rollback still stops them, puts the previous system back and starts it.
# The restored controller of the other restores here is a stub, so this one needs a backup that holds the real one.
cp -p "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" "$TEST_ROOT/ctl.stub"
install -m 0755 "$REPO_ROOT/scripts/vesselstackctl" "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl"
influx_archive=$(run_ctl backup "$BACKUP_ROOT" | tail -n 1)
printf 'kept by a rolled back restore\n' > "$DATA_ROOT/refused-marker"
rm -f -- "$TEST_ROOT/bootstrap.failed"
: > "$FAKE_BIN/calls.log"
if FAKE_BOOTSTRAP_FAIL_ONCE="$TEST_ROOT/bootstrap.failed" run_ctl restore "$influx_archive" --yes --skip-installer --foreground \
    >"$TEST_ROOT/influx-restore.out" 2>&1; then
    echo 'restore succeeded although InfluxDB failed' >&2
    exit 1
fi
[ -e "$TEST_ROOT/bootstrap.failed" ]
[ -e "$DATA_ROOT/refused-marker" ] || { cat "$TEST_ROOT/influx-restore.out" >&2; exit 1; }
[ ! -e "$SYSTEM_ROOT/var/lib/vesselstack/restore/current" ] || { cat "$TEST_ROOT/influx-restore.out" >&2; exit 1; }
# Chat is stopped for the restore, started with the restored system, stopped by the rollback, started again.
awk '/^systemctl stop vesselstack-chat.service$/ {if (s == 0 || s == 2) s++} /^systemctl start vesselstack-chat.service$/ {if (s == 1 || s == 3) s++}
     END {exit s != 4}' "$FAKE_BIN/calls.log"
rm -f -- "$DATA_ROOT/refused-marker" "$influx_archive" "$influx_archive.sha256"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-* "$APP_ROOT".failed-restore-* "$DATA_ROOT".failed-restore-*
cp -p "$TEST_ROOT/ctl.stub" "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl"

# --skip-installer succeeds and says how to finish: the Python environments are not in a backup.
skip_output=$(run_ctl restore "$archive" --yes --skip-installer 2>&1)
grep -q 'Restore completed' <<<"$skip_output"
grep -qxF "sudo $APP_ROOT/installer/install.sh --config $APP_ROOT/config/vesselstack.env --start" <<<"$skip_output" || {
    echo 'restore --skip-installer did not print the installer command' >&2
    exit 1
}
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*

# --- the write service: a real backup and restore with a proposal store (all data fictional) ----------
agent_env_before="$TEST_ROOT/vesselstack.env.before-agent-write"
cp -p "$APP_ROOT/config/vesselstack.env" "$agent_env_before"
printf 'AGENT_WRITE_ENABLE=true\n' >> "$APP_ROOT/config/vesselstack.env"
install -d "$APP_ROOT/agent-write" "$SYSTEM_ROOT/var/lib/vesselstack/agent-write" \
    "$SYSTEM_ROOT/var/lib/vesselstack-agent-write" "$SYSTEM_ROOT/etc/systemd/system/multi-user.target.wants"
cp "$REPO_ROOT"/agent-write/*.py "$APP_ROOT/agent-write/"
agent_store="$SYSTEM_ROOT/var/lib/vesselstack-agent-write/proposals.sqlite"
agent_link="$SYSTEM_ROOT/etc/systemd/system/multi-user.target.wants/vesselstack-agent-write.service"
printf 'write unit\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-agent-write.service"
ln -s ../vesselstack-agent-write.service "$agent_link"
printf 'fictional-token-fictional-token\n' > "$SYSTEM_ROOT/var/lib/vesselstack/agent-write/ha-token"
python3 -B - "$REPO_ROOT/agent-write" "$agent_store" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import aw_store
store = aw_store.Store(sys.argv[2])
for target, status in (("switch.example_load", "applied"), ("switch.spare_load", "pending")):
    payload = {"name": "Example", "target_entity": target, "target_kind": "other"}
    row = store.add_pending(payload, {"fixed": {}}, {}, {"label": ""}, 1001)
    if status == "applied":
        store.transition(row["id"], "pending", "approved")
        store.transition(row["id"], "approved", "applied")
store.close()
PY
agent_rows() { python3 -c 'import sqlite3,sys; print(sorted(sqlite3.connect(sys.argv[1]).execute("SELECT status, result FROM proposals")))' "$agent_store"; }
agent_archive=$(run_ctl backup "$BACKUP_ROOT" | tail -n 1)
agent_listing=$(tar -tzf "$agent_archive")
grep -q 'var/lib/vesselstack-agent-write/proposals.sqlite$' <<<"$agent_listing" || { echo 'the proposal store is not in the backup' >&2; exit 1; }
if grep -q 'ha-token' <<<"$agent_listing"; then echo 'the write service token is in the backup' >&2; exit 1; fi
agent_archived=$(agent_rows)

# A restore that is rolled back returns the store, the setting and the enable link as they were.
python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("UPDATE proposals SET result=\"later\""); c.commit()' "$agent_store"
agent_later=$(agent_rows)
KILL_ON_INSTALLER=1 run_ctl restore "$agent_archive" --yes >/dev/null 2>&1 || true
env PATH="$FAKE_BIN:$PATH" "$SYSTEM_ROOT/var/lib/vesselstack/restore/current/recover" rollback >/dev/null 2>&1 \
    || { echo 'rollback with a proposal store failed' >&2; exit 1; }
[ "$(agent_rows)" = "$agent_later" ] || { echo "rollback did not return the store: $(agent_rows)" >&2; exit 1; }
test -L "$agent_link"
grep -qx 'AGENT_WRITE_ENABLE=true' "$APP_ROOT/config/vesselstack.env"
rm -rf -- "$APP_ROOT".failed-restore-* "$DATA_ROOT".failed-restore-*

printf 'a newer token\n' > "$SYSTEM_ROOT/var/lib/vesselstack/agent-write/ha-token"
run_ctl restore "$agent_archive" --yes > "$TEST_ROOT/agent-restore.out" 2>&1 || { cat "$TEST_ROOT/agent-restore.out" >&2; exit 1; }
[ "$(agent_rows)" = "[('applied', 'restored'), ('expired', '')]" ] || { echo "restored store: $(agent_rows), archived $agent_archived" >&2; exit 1; }
[ "$(stat -c %a "$agent_store")" = 600 ]
[ "$(stat -c %a "${agent_store%/*}")" = 700 ]
grep -qx 'AGENT_WRITE_ENABLE=false' "$APP_ROOT/config/vesselstack.env"
[ ! -e "$agent_link" ] && [ ! -L "$agent_link" ] || { echo 'restore left the write service enabled' >&2; exit 1; }
grep -qx 'a newer token' "$SYSTEM_ROOT/var/lib/vesselstack/agent-write/ha-token"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*

# An archive of a release without the service: refused while a heater automation is installed.
mv "$APP_ROOT/agent-write" "$TEST_ROOT/agent-write.aside"
old_archive=$(run_ctl backup "$BACKUP_ROOT" | tail -n 1)
mv "$TEST_ROOT/agent-write.aside" "$APP_ROOT/agent-write"
python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("UPDATE proposals SET status=\"applied\", payload_json=replace(payload_json, \"other\", \"heater\") WHERE status=\"applied\""); c.commit()' "$agent_store"
: > "$FAKE_BIN/calls.log"
if run_ctl restore "$old_archive" --yes > "$TEST_ROOT/agent-old.out" 2>&1; then echo 'a release without the write service was restored over a heater automation' >&2; exit 1; fi
grep -q 'agent-write disable' "$TEST_ROOT/agent-old.out"
if grep -Eq 'systemctl stop|compose.* down' "$FAKE_BIN/calls.log"; then echo 'the refused restore stopped something' >&2; exit 1; fi
python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("UPDATE proposals SET status=\"undone\""); c.commit()' "$agent_store"
run_ctl restore "$old_archive" --yes >/dev/null 2>&1 || { echo 'restore without a heater automation was refused' >&2; exit 1; }
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-* "$APP_ROOT/agent-write" \
    "${agent_store%/*}" "$SYSTEM_ROOT/var/lib/vesselstack/agent-write"
rm -f -- "$SYSTEM_ROOT/etc/systemd/system/vesselstack-agent-write.service" "$agent_link" "$agent_archive" "$agent_archive.sha256" \
    "$old_archive" "$old_archive.sha256"
cp -p "$agent_env_before" "$APP_ROOT/config/vesselstack.env"

# The same restore run in the terminal (--foreground) and by the background worker prints the same lines on
# stdout; the worker's run is followed by the foreground, which returns the worker's exit status.
normalise_restore_output() { sed -E 's/pre-restore-[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9]+/pre-restore-STAMP/g'; }
inline_output=$(run_ctl restore "$archive" --yes --foreground 2>"$TEST_ROOT/inline.err")
grep -qx 'Restore completed' <<<"$inline_output"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-*
: > "$TEST_ROOT/launcher.log"
detached_rc=0
detached_output=$(run_ctl_detached restore "$archive" --yes 2>"$TEST_ROOT/detached.err") || detached_rc=$?
[ "$detached_rc" -eq 0 ] || { echo "the detached restore exited $detached_rc" >&2; cat "$TEST_ROOT/detached.err" >&2; exit 1; }
if [ "$(normalise_restore_output <<<"$inline_output")" != "$(normalise_restore_output <<<"$detached_output")" ]; then
    echo 'a detached restore printed other lines than an inline one' >&2
    diff <(normalise_restore_output <<<"$inline_output") <(normalise_restore_output <<<"$detached_output") >&2 || true
    exit 1
fi
grep -q 'runs in the background' "$TEST_ROOT/detached.err"
[ "$(wc -l < "$TEST_ROOT/launcher.log")" -eq 1 ]
grep -q -- '--unit=run-vesselstack-restore' "$TEST_ROOT/launcher.log"
worker_records=("$SYSTEM_ROOT"/var/lib/vesselstack/restore/done-*)
grep -qx 'runner=worker' "${worker_records[${#worker_records[@]}-1]}/state" || { echo 'the journal does not say a worker ran the restore' >&2; exit 1; }
for rc_file in "$SYSTEM_ROOT"/var/lib/vesselstack/restore/worker-*.rc; do
    grep -qx 0 "$rc_file" || { echo 'the worker did not record status 0' >&2; exit 1; }
done
detached_status=$(run_ctl restore --status --follow)
grep -qx 'No restore is pending.' <<<"$detached_status"
grep -q '^The last restore that ran in the background completed at ' <<<"$detached_status"
rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-* "$SYSTEM_ROOT"/var/lib/vesselstack/restore/worker-* "$SYSTEM_ROOT"/var/lib/vesselstack/restore/done-*

# A restore that is killed part-way (no hooks in the product: test doubles for python3 and mv kill the restore
# process at the chosen tree rename) can be inspected and undone with the journal's own recover command,
# without help from the application folder, and a later restore then works.
KILL_BIN="$TEST_ROOT/kill-bin"
install -d "$KILL_BIN"
printf '#!/bin/bash\n%s\n' "$KILL_CALLER_FN" > "$KILL_BIN/mv"
cat >> "$KILL_BIN/mv" <<'EOF'
# Counts the restore's four tree renames (mv -T onto a live tree or a *.pre-restore-* name) and kills the
# shell that called mv, the restore itself, before or after the chosen one.
if [ -x /usr/bin/mv ]; then real_mv=/usr/bin/mv; else real_mv=/bin/mv; fi
if [ -n "${KILL_AT:-}" ] && [ "${1:-}" = -T ]; then
    dest=${*: -1}
    case "$dest" in
        "$KILL_APP_ROOT"|"$KILL_DATA_ROOT"|*.pre-restore-*)
            n=$(( $(cat "$KILL_COUNT" 2>/dev/null || echo 0) + 1 ))
            echo "$n" > "$KILL_COUNT"
            if [ "$n" = "$KILL_AT" ] && [ "$KILL_WHEN" = before ]; then kill_caller; fi
            "$real_mv" "$@" || exit $?
            if [ "$n" = "$KILL_AT" ] && [ "$KILL_WHEN" = after ]; then kill_caller; fi
            exit 0 ;;
    esac
fi
exec "$real_mv" "$@"
EOF
chmod +x "$KILL_BIN/mv"
# The tree swaps go through the journal helper (python3 -I .../restore_journal.py rename SRC DST), so the same
# counting is done by a python3 double that kills the caller around that subcommand and otherwise runs the
# real interpreter with its arguments unchanged.
REAL_PYTHON3=$(command -v python3)
cat > "$KILL_BIN/python3" <<EOF
#!/bin/bash
real_python3='$REAL_PYTHON3'
$KILL_CALLER_FN
EOF
cat >> "$KILL_BIN/python3" <<'EOF'
if [ -n "${KILL_AT:-}" ] && [ "${1:-}" = -I ] && [ "${3:-}" = rename ] && [ "$#" -eq 5 ]; then
    dest=$5
    case "$dest" in
        "$KILL_APP_ROOT"|"$KILL_DATA_ROOT"|*.pre-restore-*)
            n=$(( $(cat "$KILL_COUNT" 2>/dev/null || echo 0) + 1 ))
            echo "$n" > "$KILL_COUNT"
            echo "rename $n: $4 -> $5" >> "$KILL_COUNT.log"
            if [ "$n" = "$KILL_AT" ] && [ "$KILL_WHEN" = before ]; then kill_caller; fi
            "$real_python3" "$@" || exit $?
            if [ "$n" = "$KILL_AT" ] && [ "$KILL_WHEN" = after ]; then kill_caller; fi
            exit 0 ;;
    esac
fi
exec "$real_python3" "$@"
EOF
chmod +x "$KILL_BIN/python3"
run_ctl_killed() {
    local at=$1 when=$2
    shift 2
    PATH="$KILL_BIN:$PATH" KILL_AT=$at KILL_WHEN=$when KILL_COUNT="$TEST_ROOT/kill-count" \
        KILL_APP_ROOT="$APP_ROOT" KILL_DATA_ROOT="$DATA_ROOT" run_ctl "$@"
}
RESTORE_CURRENT="$SYSTEM_ROOT/var/lib/vesselstack/restore/current"
# From here the fake systemctl remembers which units were stopped, because recovery checks that no unit is running.
UNIT_STATE="$TEST_ROOT/unit-state"
export FAKE_SYSTEMCTL_STATE_DIR="$UNIT_STATE"
kill_number=0
# rename 1 = data aside, 2 = restored data in, 3 = application aside, 4 = restored application in
for point in "1 before data-swap" "2 before data-swap" "3 before root-swap" "4 after root-swap"; do
    read -r kill_at kill_when kill_phase <<<"$point"
    kill_number=$((kill_number + 1))
    rm -rf -- "$UNIT_STATE"; install -d "$UNIT_STATE"
    printf 'live data %s\n' "$kill_number" > "$DATA_ROOT/state.txt"
    printf 'live app %s\n' "$kill_number" > "$APP_ROOT/live-marker"
    live_app_inode=$(stat -c %i "$APP_ROOT")
    live_data_inode=$(stat -c %i "$DATA_ROOT")
    : > "$FAKE_BIN/calls.log"
    rm -f -- "$TEST_ROOT/kill-count" "$TEST_ROOT/kill-count.log"
    killed_rc=0
    run_ctl_killed "$kill_at" "$kill_when" restore "$archive" --yes > "$TEST_ROOT/killed.out" 2>&1 || killed_rc=$?
    [ "$killed_rc" -ge 128 ] || { echo "The restore was not killed at rename $kill_at (exit $killed_rc)" >&2; cat "$TEST_ROOT/killed.out" "$TEST_ROOT/kill-count.log" >&2; exit 1; }
    [ -f "$RESTORE_CURRENT/state" ] || { echo "No journal was left after a restore killed at rename $kill_at" >&2; exit 1; }
    [ -x "$RESTORE_CURRENT/recover" ] || { echo 'The journal has no recover command' >&2; exit 1; }
    grep -qx "phase=$kill_phase" "$RESTORE_CURRENT/state" || { echo "Unexpected phase after a kill at rename $kill_at" >&2; cat "$RESTORE_CURRENT/state" >&2; exit 1; }
    # Everything else is refused while the restore is pending; status and doctor say why.
    if run_ctl start > "$TEST_ROOT/pending.out" 2>&1; then echo 'start ran while a restore was pending' >&2; exit 1; fi
    grep -q "A restore did not finish (phase: $kill_phase)" "$TEST_ROOT/pending.out"
    grep -q "See: sudo $RESTORE_CURRENT/recover status" "$TEST_ROOT/pending.out"
    if run_ctl restore "$archive" --yes > "$TEST_ROOT/pending.out" 2>&1; then echo 'a second restore ran while one was pending' >&2; exit 1; fi
    grep -q "A restore did not finish" "$TEST_ROOT/pending.out"
    pending_status=$(run_ctl status 2>&1 || true)
    grep -q "^Restore              INCOMPLETE (phase $kill_phase); see: sudo $RESTORE_CURRENT/recover status" <<<"$pending_status" || {
        echo 'status does not report the unfinished restore' >&2
        exit 1
    }
    pending_doctor=$(run_ctl doctor 2>&1 || true)
    grep -q "FAIL restore did not finish (phase $kill_phase)" <<<"$pending_doctor"
    recover_status=$(env PATH="$FAKE_BIN:$PATH" "$RESTORE_CURRENT/recover" status)
    grep -q "^Phase:     $kill_phase" <<<"$recover_status"
    grep -q "sudo $RESTORE_CURRENT/recover rollback" <<<"$recover_status"
    : > "$FAKE_BIN/calls.log"
    recover_output=$(env PATH="$FAKE_BIN:$PATH" "$RESTORE_CURRENT/recover" rollback 2>&1) || {
        echo "recover rollback failed after a kill at rename $kill_at" >&2
        echo "$recover_output" >&2
        exit 1
    }
    grep -q 'Rollback completed' <<<"$recover_output"
    [ ! -e "$RESTORE_CURRENT" ] || { echo 'recover rollback left restore/current behind' >&2; exit 1; }
    rolled_back_records=("$RESTORE_RECORDS"/rolled-back-*)
    grep -qx 'phase=rolled-back' "${rolled_back_records[0]}/state"
    # The original trees are back, by identity and by content, and nothing of the restore is live.
    if [ "$(stat -c %i "$APP_ROOT")" != "$live_app_inode" ] || [ "$(stat -c %i "$DATA_ROOT")" != "$live_data_inode" ]; then
        echo "The original trees are not back in place after a kill at rename $kill_at" >&2
        exit 1
    fi
    grep -qx "live data $kill_number" "$DATA_ROOT/state.txt"
    grep -qx "live app $kill_number" "$APP_ROOT/live-marker"
    for leftover in "$TEST_ROOT"/opt/.vesselstack-restore.*; do
        [ ! -e "$leftover" ] || { echo 'The rollback left the staged copy behind' >&2; exit 1; }
    done
    grep -qx 'systemctl start vesselstack-control-panel.service' "$FAKE_BIN/calls.log" || {
        echo 'The rollback did not start the Control Panel again' >&2
        exit 1
    }
    grep -Eq 'docker compose.* up' "$FAKE_BIN/calls.log" || { echo 'The rollback did not start the stack again' >&2; exit 1; }
    # Nothing is pending any more, so a second restore runs and succeeds.
    run_ctl restore "$archive" --yes > "$TEST_ROOT/second.out" 2>&1 || { cat "$TEST_ROOT/second.out" >&2; exit 1; }
    grep -q 'Restore completed' "$TEST_ROOT/second.out"
    grep -qx 'version one' "$DATA_ROOT/state.txt"
    [ ! -e "$RESTORE_CURRENT" ]
    rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-* "$APP_ROOT".failed-restore-* "$DATA_ROOT".failed-restore-* \
        "$RESTORE_RECORDS"/rolled-back-* "$RESTORE_RECORDS"/done-*
done
if run_ctl restore --status | grep -qvx 'No restore is pending.'; then echo 'restore --status reports a restore after recovery' >&2; exit 1; fi

# A restore killed AFTER the system files were published (phase "starting": the restored installer is what
# kills it) is undone completely, trees and system files. And when the previous stack then fails to start
# during the recovery, the system is still rolled back: the journal is archived, nothing stays locked, and
# the owner is told to start it.
kill_at_installer() {
    rm -rf -- "$UNIT_STATE"; install -d "$UNIT_STATE"
    printf 'unit two\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
    printf 'UPDATE_KEY=two\n' > "$SYSTEM_ROOT/etc/vesselstack/update.env"
    printf 'live app installer kill\n' > "$APP_ROOT/live-marker"
    live_app_inode=$(stat -c %i "$APP_ROOT")
    live_data_inode=$(stat -c %i "$DATA_ROOT")
    : > "$FAKE_BIN/calls.log"
    killed_rc=0
    KILL_ON_INSTALLER=1 run_ctl restore "$archive" --yes > "$TEST_ROOT/killed.out" 2>&1 || killed_rc=$?
    [ "$killed_rc" -ge 128 ] || { echo "The restore was not killed at the restored installer (exit $killed_rc)" >&2; cat "$TEST_ROOT/killed.out" >&2; exit 1; }
    grep -qx 'phase=starting' "$RESTORE_CURRENT/state" || { echo 'Unexpected phase after a kill at the restored installer' >&2; cat "$RESTORE_CURRENT/state" >&2; exit 1; }
    grep -qx 'unit one' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service" || { echo 'The system files were not published before the kill' >&2; exit 1; }
}
assert_back_after_installer_kill() {
    if [ "$(stat -c %i "$APP_ROOT")" != "$live_app_inode" ] || [ "$(stat -c %i "$DATA_ROOT")" != "$live_data_inode" ]; then
        echo 'The original trees are not back in place after the kill at the restored installer' >&2
        exit 1
    fi
    grep -qx 'live app installer kill' "$APP_ROOT/live-marker"
    grep -qx 'unit two' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service" || { echo 'recover rollback did not restore the system files' >&2; exit 1; }
    grep -qx 'UPDATE_KEY=two' "$SYSTEM_ROOT/etc/vesselstack/update.env" || { echo 'recover rollback did not restore update.env' >&2; exit 1; }
    [ ! -e "$RESTORE_CURRENT" ] || { echo 'recover rollback left restore/current behind' >&2; exit 1; }
    for leftover in "$TEST_ROOT"/opt/.vesselstack-restore.*; do
        [ ! -e "$leftover" ] || { echo 'The rollback left the staged copy behind' >&2; exit 1; }
    done
}
cleanup_after_installer_kill() {
    rm -rf -- "$APP_ROOT".pre-restore-* "$DATA_ROOT".pre-restore-* "$APP_ROOT".failed-restore-* "$DATA_ROOT".failed-restore-* \
        "$RESTORE_RECORDS"/rolled-back-* "$RESTORE_RECORDS"/done-*
    rm -f -- "$APP_ROOT/live-marker" "$RESTORE_RECORDS/boot-recovery" "$RESTORE_RECORDS/boot-recovery.log"
}
kill_at_installer
recover_output=$(env PATH="$FAKE_BIN:$PATH" "$RESTORE_CURRENT/recover" rollback 2>&1) || {
    echo 'recover rollback failed after a kill at the restored installer' >&2
    echo "$recover_output" >&2
    exit 1
}
grep -q 'Rollback completed' <<<"$recover_output"
assert_back_after_installer_kill
cleanup_after_installer_kill

# The same kill, undone by the boot recovery script instead of by hand: a different boot id plays "the next boot".
kill_at_installer
printf 'f0e1d2c3-b4a5-4968-8776-655443322110\n' > "$TEST_ROOT/next-boot-id"
boot_output=$(env PATH="$FAKE_BIN:$PATH" SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_BOOT_ID_FILE="$TEST_ROOT/next-boot-id" \
    "$REPO_ROOT/scripts/lib/restore-boot" 2>&1) || {
    echo 'restore-boot failed after a kill at the restored installer' >&2
    echo "$boot_output" >&2
    exit 1
}
grep -q 'was rolled back' <<<"$boot_output"
assert_back_after_installer_kill
grep -qx 'result=rolled-back' "$RESTORE_RECORDS/boot-recovery"
grep -qx 'phase_before=starting' "$RESTORE_RECORDS/boot-recovery"
grep -qx 'phase_after=archived' "$RESTORE_RECORDS/boot-recovery"
grep -q 'Rollback completed' "$RESTORE_RECORDS/boot-recovery.log"
test "$(stat -c %a "$RESTORE_RECORDS/boot-recovery")" = 600
test "$(stat -c %a "$RESTORE_RECORDS/boot-recovery.log")" = 600
boot_status=$(run_ctl status 2>&1 || true)
grep -q '^Restore  *rolled back automatically at boot' <<<"$boot_status" || { echo 'status does not report the automatic recovery' >&2; echo "$boot_status" >&2; exit 1; }
grep -q 'INFO an interrupted restore was rolled back automatically at boot' <<<"$(run_ctl doctor 2>&1 || true)"
cleanup_after_installer_kill

kill_at_installer
fail_start_marker="$TEST_ROOT/fail-start-once"
rm -f -- "$fail_start_marker"
recover_rc=0
recover_output=$(env PATH="$FAKE_BIN:$PATH" FAKE_SYSTEMCTL_FAIL_START_ONCE="$fail_start_marker" "$RESTORE_CURRENT/recover" rollback 2>&1) || recover_rc=$?
[ "$recover_rc" -eq 3 ] || { echo "recover rollback exited $recover_rc, not 3, when the previous stack could not be started" >&2; echo "$recover_output" >&2; exit 1; }
grep -q 'The previous system is back in place, but it could not be started' <<<"$recover_output"
grep -q 'sudo vesselstackctl start, then sudo vesselstackctl doctor' <<<"$recover_output"
grep -q 'could not be started (see above)' <<<"$recover_output"
assert_back_after_installer_kill
rolled_back_records=("$RESTORE_RECORDS"/rolled-back-*)
grep -qx 'phase=rolled-back' "${rolled_back_records[0]}/state"
grep -q '^last_error=.*could not be started' "${rolled_back_records[0]}/state"
# The journal records the boot that wrote it (this host has a kernel boot id).
if [ -r /proc/sys/kernel/random/boot_id ]; then
    grep -Eq '^boot_id=[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' "${rolled_back_records[0]}/state"
fi
# Nothing is locked: the very next start is accepted and the status no longer reports a restore.
run_ctl start > "$TEST_ROOT/start-after.out" 2>&1 || { echo 'start was refused after a rolled-back restore' >&2; cat "$TEST_ROOT/start-after.out" >&2; exit 1; }
status_after=$(run_ctl status 2>&1 || true)
if grep -q '^Restore  ' <<<"$status_after"; then echo 'status still reports a restore after the rollback' >&2; exit 1; fi
cleanup_after_installer_kill

# The same kill at the restored installer when a background worker runs the restore: the worker dies, the
# foreground that follows it says so and exits 1, and the journal's recover rolls the restore back.
rm -rf -- "$UNIT_STATE"; install -d "$UNIT_STATE"
printf 'unit two\n' > "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
printf 'UPDATE_KEY=two\n' > "$SYSTEM_ROOT/etc/vesselstack/update.env"
printf 'live app installer kill\n' > "$APP_ROOT/live-marker"
live_app_inode=$(stat -c %i "$APP_ROOT")
live_data_inode=$(stat -c %i "$DATA_ROOT")
: > "$FAKE_BIN/calls.log"
killed_rc=0
KILL_ON_INSTALLER=1 run_ctl_detached restore "$archive" --yes > "$TEST_ROOT/killed.out" 2> "$TEST_ROOT/killed.err" || killed_rc=$?
[ "$killed_rc" -eq 1 ] || { echo "the detached restore killed at the installer exited $killed_rc, not 1" >&2; cat "$TEST_ROOT/killed.out" "$TEST_ROOT/killed.err" >&2; exit 1; }
grep -q "The restore worker stopped in phase starting the restored system. Run: sudo $RESTORE_CURRENT/recover status" "$TEST_ROOT/killed.err" || {
    echo 'the foreground did not report that the worker stopped' >&2; cat "$TEST_ROOT/killed.err" >&2; exit 1; }
grep -qx 'phase=starting' "$RESTORE_CURRENT/state"
grep -qx 'unit one' "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
status_running=$(run_ctl status 2>&1 || true)
grep -q '^Restore  *INCOMPLETE (phase starting)' <<<"$status_running" || { echo 'status does not call a dead worker an incomplete restore' >&2; echo "$status_running" >&2; exit 1; }
recover_output=$(env PATH="$FAKE_BIN:$PATH" "$RESTORE_CURRENT/recover" rollback 2>&1) || {
    echo 'recover rollback failed after the worker was killed at the installer' >&2; echo "$recover_output" >&2; exit 1; }
grep -q 'Rollback completed' <<<"$recover_output"
assert_back_after_installer_kill
cleanup_after_installer_kill
rm -rf -- "$SYSTEM_ROOT"/var/lib/vesselstack/restore/worker-*
unset FAKE_SYSTEMCTL_STATE_DIR

# A boot recovery that rolled back but could not start the stack: a successful start resolves its record
# (status and doctor stop asking for a start); the log stays.
boot_record_dir="$SYSTEM_ROOT/var/lib/vesselstack/restore"
install -d -m 0700 "$boot_record_dir"
printf 'journal_id=old1\nresult=rolled-back-not-started\nrc=3\nfinished=2026-01-01T00:00:00Z\nfinished_epoch=%s\n' "$(date +%s)" > "$boot_record_dir/boot-recovery"
printf 'log\n' > "$boot_record_dir/boot-recovery.log"
grep -q 'the stack was not started' <<<"$(run_ctl status 2>&1 || true)" || { echo 'status did not report the unresolved boot recovery' >&2; exit 1; }
run_ctl start >/dev/null || { echo 'start failed with a boot-recovery record present' >&2; exit 1; }
test ! -e "$boot_record_dir/boot-recovery" || { echo 'a successful start left the rolled-back-not-started record' >&2; exit 1; }
test -e "$boot_record_dir/boot-recovery.log"
if grep -q 'the stack was not started' <<<"$(run_ctl status 2>&1 || true)"; then echo 'status still reports a resolved boot recovery' >&2; exit 1; fi
# Uninstall removes the record and its log, like the rest of the recovery at boot.
cp "$boot_record_dir/boot-recovery.log" "$boot_record_dir/boot-recovery"

touch "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service" \
    "$SYSTEM_ROOT/etc/systemd/system/vesselstack-displays-bridge.service"
install -d "$SYSTEM_ROOT/usr/local/libexec/vesselstack"
touch "$SYSTEM_ROOT/usr/local/sbin/vesselstack-update" \
    "$SYSTEM_ROOT/usr/local/libexec/vesselstack/deploy-chat.py"
# Recovery at boot is not a vesselstack-* unit, so uninstall removes it by name: unit, script directory and setting.
install -d "$SYSTEM_ROOT/usr/local/lib/vesselstack-recovery"
touch "$SYSTEM_ROOT/usr/local/lib/vesselstack-recovery/restore-boot" "$SYSTEM_ROOT/etc/systemd/system/boot-vesselstack-restore.service" \
    "$SYSTEM_ROOT/etc/vesselstack-recovery.conf"
if run_ctl uninstall --purge-data >/dev/null 2>&1; then
    echo 'Purge uninstall accepted missing --yes confirmation' >&2
    exit 1
fi
test -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
: > "$FAKE_BIN/calls.log"
uninstall_output=$(run_ctl uninstall)
test ! -e "$boot_record_dir/boot-recovery" || { echo 'uninstall left the boot-recovery record' >&2; exit 1; }
test ! -e "$boot_record_dir/boot-recovery.log"
# Only units whose files exist are disabled (no "does not exist" errors); removed units are reset-failed.
test ! -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-backup.timer"
if grep -Eq '^systemctl disable.* (vesselstack-backup\.timer|vesselstack-socketcan\.service|vesselstack-signalk\.service)( |$)' "$FAKE_BIN/calls.log"; then
    echo 'uninstall disabled a unit that was never installed' >&2; grep '^systemctl disable' "$FAKE_BIN/calls.log" >&2; exit 1
fi
grep -qx 'systemctl disable --now vesselstack-displays-bridge.service' "$FAKE_BIN/calls.log"
grep -qx 'systemctl disable vesselstack-chat.service' "$FAKE_BIN/calls.log"
grep -qx 'systemctl reset-failed vesselstack-\*' "$FAKE_BIN/calls.log"
grep -q 'docker volume rm vesselstack-esphome-cache' <<<"$uninstall_output"
if grep -q 'volume rm' "$FAKE_BIN/calls.log"; then
    echo 'Plain uninstall removed the ESPHome cache volume' >&2
    exit 1
fi
test ! -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-chat.service"
test ! -e "$SYSTEM_ROOT/etc/systemd/system/vesselstack-displays-bridge.service"
# Uninstall also removes the root-owned update launcher and its helper.
test ! -e "$SYSTEM_ROOT/usr/local/sbin/vesselstack-update"
test ! -e "$SYSTEM_ROOT/usr/local/libexec/vesselstack/deploy-chat.py"
test ! -e "$SYSTEM_ROOT/etc/systemd/system/boot-vesselstack-restore.service"
test ! -e "$SYSTEM_ROOT/usr/local/lib/vesselstack-recovery"
test ! -e "$SYSTEM_ROOT/etc/vesselstack-recovery.conf"
grep -qx 'systemctl disable boot-vesselstack-restore.service' "$FAKE_BIN/calls.log"
test -e "$DATA_ROOT/state.txt"

if run_ctl status unexpected >/dev/null 2>&1; then
    echo 'Lifecycle command silently ignored an extra argument' >&2
    exit 1
fi

# Core component membership is durable: removing a service removes only its
# container, leaves its data mount intact, and filters every later re-apply.
printf 'grafana data sentinel\n' > "$DATA_ROOT/grafana/component-sentinel"
: > "$FAKE_BIN/calls.log"
run_ctl component remove grafana >/dev/null
grep -q 'docker compose.*rm --stop --force grafana' "$FAKE_BIN/calls.log"
grep -qx 'grafana data sentinel' "$DATA_ROOT/grafana/component-sentinel"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana$' "$APP_ROOT/config/vesselstack.env"
: > "$FAKE_BIN/calls.log"
run_ctl start >/dev/null
if grep -Eq 'compose .* up -d .*grafana|compose .* up -d grafana' "$FAKE_BIN/calls.log"; then
    echo 'start reintroduced removed Grafana' >&2
    exit 1
fi

# Homepage replaced Heimdall: start removes a leftover Heimdall container (before
# anything is started on its port) and its image, and never deletes its data.
install -d "$DATA_ROOT/heimdall"
printf 'heimdall data sentinel\n' > "$DATA_ROOT/heimdall/sentinel"
: > "$FAKE_BIN/calls.log"
run_ctl start >"$TEST_ROOT/start-no-heimdall.out"
if grep -q 'docker rm -f vesselstack-heimdall' "$FAKE_BIN/calls.log"; then
    echo 'start removed a Heimdall container that does not exist' >&2
    exit 1
fi
: > "$FAKE_BIN/calls.log"
FAKE_HEIMDALL_IMAGE=sha256:oldheimdall run_ctl start >"$TEST_ROOT/start-heimdall.out"
grep -q '^docker rm -f vesselstack-heimdall$' "$FAKE_BIN/calls.log"
grep -q '^docker image rm sha256:oldheimdall$' "$FAKE_BIN/calls.log"
remove_line=$(grep -n '^docker rm -f vesselstack-heimdall$' "$FAKE_BIN/calls.log" | head -n 1 | cut -d: -f1)
up_line=$(grep -n 'docker compose.* up -d' "$FAKE_BIN/calls.log" | head -n 1 | cut -d: -f1)
[ "$remove_line" -lt "$up_line" ] || { echo 'Heimdall was removed after compose up' >&2; exit 1; }
grep -q 'heimdall is no longer used by VesselStack' "$TEST_ROOT/start-heimdall.out"
grep -qx 'heimdall data sentinel' "$DATA_ROOT/heimdall/sentinel"
# A container with that name from another Compose project (or none) is left alone.
for project in other ''; do
    : > "$FAKE_BIN/calls.log"
    FAKE_HEIMDALL_IMAGE=sha256:foreign FAKE_HEIMDALL_PROJECT=$project run_ctl start >"$TEST_ROOT/start-foreign.out" 2>&1
    if grep -q 'docker rm -f vesselstack-heimdall' "$FAKE_BIN/calls.log"; then
        echo 'removed a Heimdall-named container outside the VesselStack project' >&2
        exit 1
    fi
    grep -q 'does not belong to the VesselStack Compose project' "$TEST_ROOT/start-foreign.out"
done
# The home page is rendered at start and its allowed hosts persisted for compose.
test -s "$APP_ROOT/config/homepage/services.yaml"
test -s "$APP_ROOT/config/homepage/settings.yaml"
test -s "$APP_ROOT/config/homepage-icons/vesselstack.png"
grep -q '^HOMEPAGE_ALLOWED_HOSTS=.*localhost' "$APP_ROOT/config/vesselstack.env"
# A user-edited tiles file survives a re-render.
printf -- '- Mine:\n    - Marina:\n        href: http://192.0.2.50/\n' > "$APP_ROOT/config/homepage-custom/services.yaml"
run_ctl homepage sync
grep -q 'Marina' "$APP_ROOT/config/homepage/services.yaml"
grep -q 'docker compose.*exec -T homepage node' "$FAKE_BIN/calls.log"
run_ctl homepage sync
grep -q 'Marina' "$APP_ROOT/config/homepage-custom/services.yaml"
# "refresh" (run at boot) re-renders and lets Compose recreate the container if the hosts changed.
: > "$FAKE_BIN/calls.log"
run_ctl homepage refresh
grep -q 'docker compose.* up -d homepage' "$FAKE_BIN/calls.log"
# A retired heimdall entry in the disabled list is dropped and persisted, not rejected.
cp "$APP_ROOT/config/vesselstack.env" "$TEST_ROOT/env.before-heimdall"
sed -i 's/^VESSELSTACK_DISABLED_COMPONENTS=.*/VESSELSTACK_DISABLED_COMPONENTS=heimdall,grafana/' "$APP_ROOT/config/vesselstack.env"
run_ctl homepage sync 2>"$TEST_ROOT/legacy-disabled.err"
grep -q "retired 'heimdall'" "$TEST_ROOT/legacy-disabled.err"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana$' "$APP_ROOT/config/vesselstack.env"
if run_ctl homepage bogus >/dev/null 2>&1; then echo 'homepage accepted an unknown action' >&2; exit 1; fi
# Removing the component removes only its container; the tiles file stays.
: > "$FAKE_BIN/calls.log"
run_ctl component remove homepage >/dev/null
grep -q 'docker compose.*rm --stop --force homepage' "$FAKE_BIN/calls.log"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana,homepage$' "$APP_ROOT/config/vesselstack.env"
run_ctl component add homepage >/dev/null
grep -q 'docker compose.*up -d homepage' "$FAKE_BIN/calls.log"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana$' "$APP_ROOT/config/vesselstack.env"
grep -q 'Marina' "$APP_ROOT/config/homepage-custom/services.yaml"

# LAN changes re-apply only selected services, and re-adding the component starts
# it without disturbing the retained data directory.
printf 'VESSELSTACK_DISABLED_COMPONENTS=grafana\n' >> "$LAN_ROOT/config/vesselstack.env"
run_lan local >/dev/null 2>&1
: > "$TEST_ROOT/lan-calls.log"
run_lan dashboards >/dev/null 2>&1
grep -q 'compose .* up -d .*homeassistant' "$TEST_ROOT/lan-calls.log"
if grep -Eq 'compose .* up -d .*grafana|compose .* up -d grafana' "$TEST_ROOT/lan-calls.log"; then
    echo 'LAN re-apply started removed Grafana' >&2
    exit 1
fi
run_ctl component add grafana >/dev/null
grep -q 'docker compose.*up -d grafana' "$FAKE_BIN/calls.log"
grep -qx 'grafana data sentinel' "$DATA_ROOT/grafana/component-sentinel"

# Re-adding stateful services uses the existing provisioners and leaves their
# existing data roots in place.
printf 'influx data sentinel\n' > "$DATA_ROOT/influxdb/component-sentinel"
run_ctl component remove influxdb >/dev/null
run_ctl component remove mosquitto >/dev/null
: > "$TEST_ROOT/helper.log"
run_ctl component add influxdb >/dev/null
grep -q '^bootstrap-influx.sh$' "$TEST_ROOT/helper.log"
run_ctl component add mosquitto >/dev/null
grep -qx 'influx data sentinel' "$DATA_ROOT/influxdb/component-sentinel"

# Invalid membership and duplicate entries are rejected before any file or
# service mutation.
sed -i 's/^VESSELSTACK_DISABLED_COMPONENTS=.*/VESSELSTACK_DISABLED_COMPONENTS=grafana,grafana/' "$APP_ROOT/config/vesselstack.env"
before=$(sha256sum "$APP_ROOT/config/vesselstack.env")
if run_ctl start >/dev/null 2>&1; then echo 'duplicate component was accepted' >&2; exit 1; fi
[ "$before" = "$(sha256sum "$APP_ROOT/config/vesselstack.env")" ] || {
    echo 'duplicate validation mutated the config' >&2; exit 1;
}
sed -i 's/^VESSELSTACK_DISABLED_COMPONENTS=.*/VESSELSTACK_DISABLED_COMPONENTS=not-a-component/' "$APP_ROOT/config/vesselstack.env"
before=$(sha256sum "$APP_ROOT/config/vesselstack.env")
if run_ctl start >/dev/null 2>&1; then echo 'unknown component was accepted' >&2; exit 1; fi
[ "$before" = "$(sha256sum "$APP_ROOT/config/vesselstack.env")" ] || {
    echo 'unknown validation mutated the config' >&2; exit 1;
}

# With all six core services disabled, optional Docker SignalK/AIS remain
# selectable and no bare Compose up is emitted.
sed -i 's/^VESSELSTACK_DISABLED_COMPONENTS=.*/VESSELSTACK_DISABLED_COMPONENTS=homeassistant,influxdb,grafana,prometheus,mosquitto,homepage/' "$APP_ROOT/config/vesselstack.env"
printf 'SIGNALK_MODE=docker\nAIS_ENABLE=true\n' >> "$APP_ROOT/config/vesselstack.env"
: > "$FAKE_BIN/calls.log"
run_ctl start >/dev/null
grep -q 'docker compose.*up -d signalk ais-catcher' "$FAKE_BIN/calls.log"
if grep -Eq 'docker compose.* up -d$|docker compose.* up -d --' "$FAKE_BIN/calls.log"; then
    echo 'all-disabled start emitted a bare Compose up' >&2
    exit 1
fi

echo "lifecycle backup and restore checks passed"
