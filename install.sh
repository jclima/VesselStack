#!/bin/bash
# VesselStack installer. Safe default: render only; --start launches services.

set -euo pipefail
umask 077
export PYTHONDONTWRITEBYTECODE=1

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SOURCE_ROOT=$SCRIPT_DIR
CONFIG_FILE="$SCRIPT_DIR/vesselstack.env"
SYSTEM_ROOT=${VESSELSTACK_SYSTEM_ROOT:-}
SYSTEMD_DIR="$SYSTEM_ROOT/etc/systemd/system"
SBIN_DIR="$SYSTEM_ROOT/usr/local/sbin"
LIBEXEC_PARENT="$SYSTEM_ROOT/usr/local/libexec"
LIBEXEC_DIR="$LIBEXEC_PARENT/vesselstack"
RELEASES_DIR="$SYSTEM_ROOT/var/lib/vesselstack/releases"
START=0
DRY_RUN=0
OFFLINE=${VESSELSTACK_OFFLINE:-false}

usage() {
    echo "Usage: sudo ./install.sh [--config FILE] [--dry-run] [--start] [--offline]"
    echo "  --offline  No network: install Python packages from VESSELSTACK_WHEELHOUSE and"
    echo "             require container images to be loaded already (see docs/UPDATING.md, Offline install)"
}

# The arguments as given, so a fix made at a prompt can restart this installer unchanged.
ORIGINAL_ARGS=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --config) CONFIG_FILE=$2; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --start) START=1; shift ;;
        --offline) OFFLINE=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

[ -f "$CONFIG_FILE" ] || { echo "Missing config: $CONFIG_FILE" >&2; exit 1; }
# This installer treats the settings file as data. common/env_file.py parses it with a strict grammar
# (values are literal; $, backticks and backslashes only inside single quotes) and refuses
# anything else before any line is executed or expanded; load_env_file below and scripts/migrate.sh
# read it the same way. A grammar error stops here, before anything is changed. The helper scripts
# (bootstrap-influx.sh, configure-hardware.sh, install-signalk-native.sh, memory-index.sh and
# reconcile-lifecycle.sh), vesselstack-update, vesselstackctl and vesselstack-firewall also read it with
# that parser through scripts/lib/env-load.sh (vs_load_env); none of them sources the settings file.
# Registry-owned values are then validated. Unknown keys remain available to the installer for
# legacy/provider settings.
python3 -I - "$CONFIG_FILE" "$SCRIPT_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
from common import env_file
from common.config_registry import SETTINGS, validate_value
try:
    records = env_file.load(sys.argv[1])
except OSError as exc:
    raise SystemExit(f"Cannot read config {sys.argv[1]}: {exc.strerror or 'error'}")
except env_file.EnvFileError as exc:
    # Keep in step with config_key_is_secret below. The old installer expanded a value such as
    # "pa$$word" and configured the services with the expanded text, so quoting it literally
    # would no longer match what the databases were initialised with.
    secret_keys = {k for k, s in SETTINGS.items() if s.default == "GENERATE"} | {
        "CONTROL_PANEL_PASSPHRASE_HASH", "BOAT_CHAT_PASSPHRASE_HASH", "ALERT_HEARTBEAT_URL"}
    for err in exc.errors:
        sys.stderr.write(env_file.format_error(err) + "\n")
        if err[1] in secret_keys:
            sys.stderr.write(f'line {err[0]}: {err[1]}: To keep the value that is installed now, set this line to "GENERATE".\n')
    sys.stderr.write("The settings file was not read. Nothing was changed.\n")
    sys.stderr.write(f"To fix: edit the line named above in {sys.argv[1]} so it follows the settings file format "
                     "(a value that holds $, a backtick or a backslash goes in single quotes), then run again. "
                     'See docs/REFERENCE.md, "4. Configure the vessel".\n')
    raise SystemExit(1)
for record in records:
    key, value = record.key, record.value
    if key not in SETTINGS: continue
    # The shell preflight below owns legacy nautical normalization and the
    # interactive remediation path for invalid units.
    if key == "BOAT_UNITS": continue
    if key in {"VESSELSTACK_UID", "VESSELSTACK_GID"} and value == "0": continue
    try: validate_value(key, value)
    except ValueError as exc:
        if key.endswith("_VERSION") or key == "AIS_IMAGE": raise SystemExit(f"{exc} Nothing was changed.")
        raise SystemExit(f"Invalid {key}: {exc}")
PY
# Prompt helpers for the fixes offered below (see scripts/lib/remediate.sh).
# shellcheck source=scripts/lib/remediate.sh
# shellcheck disable=SC1091  # Not followed without -x; scripts/lib/remediate.sh is shellchecked as its own input.
source "$SCRIPT_DIR/scripts/lib/remediate.sh"

# Docker records any kill-API call on a running container (such as the `docker kill -s HUP` that older
# VesselStack versions used to reload Mosquitto) as a manual stop, and does not start a restart: unless-stopped
# container so marked at the next boot. `docker inspect` does not show the mark; the container's own
# config.v2.json does. Prints the running vesselstack-* containers that carry it. Best effort: prints nothing
# when Docker, the file (root only) or its format is unavailable.
manual_stop_flagged_containers() {
    local docker_root names
    docker_root=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null) || return 0
    [ -n "$docker_root" ] || return 0
    names=$(docker ps --filter name=vesselstack- --format '{{.Names}}' 2>/dev/null) || return 0
    [ -n "$names" ] || return 0
    # shellcheck disable=SC2086  # One container name per word.
    docker inspect -f '{{.Name}} {{.Id}}' $names 2>/dev/null | python3 -I -c '
import json, os, re, sys
for line in sys.stdin:
    parts = line.split()
    if len(parts) != 2:
        continue
    name, cid = parts[0].lstrip("/"), parts[1]
    if not re.fullmatch(r"vesselstack-[A-Za-z0-9_.-]+", name) or not re.fullmatch(r"[0-9a-f]{64}", cid):
        continue
    try:
        with open(os.path.join(sys.argv[1], "containers", cid, "config.v2.json"), "rb") as config:
            data = json.load(config)
    except (OSError, ValueError):
        continue
    if isinstance(data, dict) and data.get("HasBeenManuallyStopped") is True:
        print(name)
' "$docker_root" 2>/dev/null || true
}

# Clears the manual-stop mark (see above) with one restart of each marked running container. Never fatal.
repair_manual_stop_flags() {
    local name
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        echo "NOTE: Docker had marked $name as manually stopped, so it would not start after a reboot; restarting it once to clear the mark." >&2
        docker restart "$name" >/dev/null 2>&1 || echo "WARN: could not restart $name; run: sudo docker restart $name" >&2
    done < <(manual_stop_flagged_containers)
    return 0
}
# After a fix this installer restarts itself with the answers descriptor still open; this process
# owns it now, so vs_prompt_close closes it before anything is installed or started.
if [ "${VESSELSTACK_REMEDIATION_ROUND:-0}" != 0 ] && [ -n "$VS_PROMPT_FD" ]; then
    # shellcheck disable=SC2034  # Read by vs_prompt_close in the sourced scripts/lib/remediate.sh.
    VS_PROMPT_OWNED=1
fi
# config_key_assigned KEY: true when CONFIG_FILE itself assigns KEY (so editing it can fix it).
config_key_assigned() { grep -Eq "^(export )?$1=" "$CONFIG_FILE"; }
# Set below when an interactive run may offer to fix the value instead of stopping.
FIX_BOAT_UNITS=0
FIX_TOKEN_KEY=
# load_env_file FILE: assigns the settings in FILE to shell variables without executing or expanding
# anything. common/env_file.py dump0 writes NUL-separated KEY, VALUE, FLAG records (FLAG is "export"
# or "-") and a final sentinel record carrying the record count. Nothing is assigned unless the
# emitter succeeded and the sentinel and the count are right; any failure returns 1 and the caller
# exits. Works on bash 3.2.
load_env_file() {
    local _vs_le_file=$1 _vs_le_dump _vs_le_rc=0 _vs_le_k _vs_le_v _vs_le_f _vs_le_n=0 _vs_le_count='' _vs_le_i
    local -a _vs_le_keys=() _vs_le_values=() _vs_le_flags=()
    _vs_le_dump=$(mktemp) || { echo "Cannot read $_vs_le_file: no temporary file" >&2; return 1; }
    python3 -I "$SCRIPT_DIR/common/env_file.py" dump0 "$_vs_le_file" >"$_vs_le_dump" || _vs_le_rc=$?
    if [ "$_vs_le_rc" -ne 0 ]; then
        rm -f "$_vs_le_dump"
        echo "Cannot read the settings file $_vs_le_file safely (nothing was loaded)." >&2
        return 1
    fi
    # shellcheck disable=SC2094  # The dump is only removed on the way out of the loop, never written to.
    while IFS= read -r -d '' _vs_le_k; do
        if ! IFS= read -r -d '' _vs_le_v || ! IFS= read -r -d '' _vs_le_f; then
            rm -f "$_vs_le_dump"; echo "The settings file $_vs_le_file was read incompletely (nothing was loaded)." >&2; return 1
        fi
        if [ -n "$_vs_le_count" ]; then
            rm -f "$_vs_le_dump"; echo "The settings file $_vs_le_file has data after its end marker (nothing was loaded)." >&2; return 1
        fi
        if [ "$_vs_le_k" = __VESSELSTACK_ENV_END__ ]; then _vs_le_count=$_vs_le_v; continue; fi
        _vs_le_keys[_vs_le_n]=$_vs_le_k; _vs_le_values[_vs_le_n]=$_vs_le_v; _vs_le_flags[_vs_le_n]=$_vs_le_f
        _vs_le_n=$((_vs_le_n + 1))
    done <"$_vs_le_dump"
    rm -f "$_vs_le_dump"
    if [ -z "$_vs_le_count" ] || [ "$_vs_le_count" != "$_vs_le_n" ]; then
        echo "The settings file $_vs_le_file was read incompletely (nothing was loaded)." >&2
        return 1
    fi
    for ((_vs_le_i = 0; _vs_le_i < _vs_le_n; _vs_le_i++)); do
        _vs_le_k=${_vs_le_keys[_vs_le_i]}
        if ! [[ $_vs_le_k =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || [[ $_vs_le_k == _vs_le_* ]]; then
            echo "Refusing the settings file $_vs_le_file: an unusable setting name (nothing was loaded)." >&2
            return 1
        fi
    done
    for ((_vs_le_i = 0; _vs_le_i < _vs_le_n; _vs_le_i++)); do
        _vs_le_k=${_vs_le_keys[_vs_le_i]}
        printf -v "$_vs_le_k" '%s' "${_vs_le_values[_vs_le_i]}" || return 1
        if [ "${_vs_le_flags[_vs_le_i]}" = export ]; then export "${_vs_le_k?}"; fi
    done
}

# The ten component version settings come from the settings file (and explicit installer options) only. An
# exported variable would win over --env-file in Docker Compose and would also hide that a file predates the
# feature, so a value inherited from the caller (for example the Control Panel) is dropped before loading.
# The sign-in mode likewise: an inherited value must not stand in for one the settings file does not have.
unset VESSELSTACK_ACCESS_MODE
COMPONENT_VERSION_KEYS=(SIGNALK_VERSION AIS_IMAGE NODERED_VERSION HOMEASSISTANT_VERSION INFLUXDB_VERSION GRAFANA_VERSION
                        PROMETHEUS_VERSION NODE_EXPORTER_VERSION MOSQUITTO_VERSION HOMEPAGE_VERSION)
for component_key in "${COMPONENT_VERSION_KEYS[@]}"; do unset "$component_key"; done
unset component_key
load_env_file "$CONFIG_FILE" || exit 1
# A version read from the file is not exported to child processes unless the script exports it later.
for component_key in "${COMPONENT_VERSION_KEYS[@]}"; do export -n "${component_key?}"; done
unset component_key

# Acquire before remediation prompts: config fixes below can write the input
# file and must serialize with every other lifecycle mutation. Dry runs remain
# read-only and deliberately skip this block.
if [ "$DRY_RUN" -eq 0 ]; then
    [ "$(id -u)" -eq 0 ] || { echo "Installation requires root" >&2; exit 1; }
    # An unfinished restore must be resolved first (vesselstackctl restore-recover). The restore itself runs
    # the restored installer and identifies it with the journal's id. A restore that already committed (or was
    # rolled back) and only left its journal behind does not block anything.
    RESTORE_PENDING_DIR="$SYSTEM_ROOT/var/lib/vesselstack/restore/current"
    # The way out of a journal that cannot be read: the same text as restore_manual_procedure in
    # vesselstackctl (a test keeps the two identical; this script cannot source vesselstackctl).
    restore_manual_procedure() {
        local dir=$1 root data app stamp suffix note stamp_re='^[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9]+$'
        root=$(python3 -I "$dir/restore_journal.py" get "$dir" root 2>/dev/null || true)
        data=$(python3 -I "$dir/restore_journal.py" get "$dir" data 2>/dev/null || true)
        root=${root//[![:print:]]/?}
        data=${data//[![:print:]]/?}
        app=$root
        [ -n "$root" ] || root='(not readable from the journal)'
        [ -n "$data" ] || data='(not readable from the journal)'
        [ -n "$app" ] || app='<application folder>'
        stamp=$(python3 -I "$dir/restore_journal.py" get "$dir" stamp 2>/dev/null || true)
        # A repeated key of another name makes the quiet read fail for every key: look at the stamp= lines directly.
        if ! [[ $stamp =~ $stamp_re ]]; then
            stamp=$(sed -n 's/^stamp=//p' "$dir/state" 2>/dev/null | sort -u 2>/dev/null || true)
        fi
        # Only a stamp of the shape the validator accepts is ever printed (anything else counts as not readable).
        if [[ $stamp =~ $stamp_re ]]; then
            suffix=$stamp
            note="Only folders carrying the stamp $stamp belong to this restore. Any other <folder>.pre-restore-* or
     <folder>.failed-restore-* folder with a different stamp was left by an earlier restore: leave it alone."
        else
            suffix='<stamp>'
            note="The stamp could not be read from the journal, so these steps cannot tell this restore's folders from
     ones left by earlier restores. A <folder>.pre-restore-* folder whose stamp also names an archived journal
     next to the journal directory (${dir%/*}/done-<stamp>, rolled-back-<stamp> or abandoned-<stamp>)
     belongs to that earlier restore: ignore it. If you cannot tell for certain which folder belongs to this
     restore, look for any <folder>.pre-restore-* next to either folder that no archived journal claims. If
     there is one, this restore may have moved a folder and these steps cannot tell which: leave the journal in
     place, move nothing, and get help. Only when there is no such folder (this restore moved nothing) and both
     folders are present, do step 1, skip this folder step, and go on with step 4 (the journal) and step 5 (the
     start). If a folder is missing, stop and get help."
        fi
        cat >&2 <<EOF
To resolve this by hand:
  1) stop everything that uses the two folders. After a reboot the stack starts again by itself and keeps
     writing into a folder even after it is renamed, and vesselstackctl stop is refused while this restore is
     pending. These commands need no vesselstackctl (never stop vesselstack-firewall or vesselstack-socketcan):
       systemctl list-units 'vesselstack-*' --all --plain --no-legend | awk '{print \$1}' | grep -vx -e vesselstack-firewall.service -e vesselstack-socketcan.service | xargs -r sudo systemctl stop
       sudo docker ps -q --filter label=com.docker.compose.project=vesselstack | xargs -r sudo docker stop
     Other containers are not found by that command. A container counts when it mounts either folder, a folder
     inside them, or a folder that contains them (such as / or /opt). List the containers with the first line below and stop each one that counts with the second:
       sudo docker ps --no-trunc --format '{{.Names}} {{.Mounts}}'
       sudo docker stop NAME
     "Unit ... not loaded" printed by the stop for a unit that is not running is expected and harmless.
     Then check that nothing is left: run systemctl list-units 'vesselstack-*' --all --plain --no-legend and go on
     only when every line except vesselstack-firewall and vesselstack-socketcan shows inactive or failed (not
     active, activating, deactivating or reloading), and run sudo docker ps --no-trunc --format '{{.Names}} {{.Mounts}}'
     again and go on only when no such container is left; if not, repeat the stop;
  2) the two folders are the application folder $root and the data folder $data. For each one:
     - if <folder>.pre-restore-$suffix exists next to it, the folder at the normal path is the RESTORED copy:
       move it to <folder>.failed-restore-$suffix, then move the .pre-restore-$suffix one back to the normal path;
     - if the folder is missing and <folder>.pre-restore-$suffix exists, move that one back;
     - make each move with sudo mv -T, so that a move onto an existing folder fails instead of nesting it;
     - do not delete anything;
     $note
  3) both folders must come from the same side (both the previous ones) before you go on;
  4) then move the journal aside: sudo mv -T $dir $dir.manual-$(date +%Y%m%d)
     (if it says the target exists, use another name);
  5) start the stack with the installer of the application folder. It also puts the unit files,
     /usr/local/sbin/vesselstackctl and the helpers back in line with that folder and starts the timers:
       sudo $app/installer/install.sh --config $app/config/vesselstack.env --start
     If the installer stops, it says why: fix what it names and run it again. Only if it
     cannot be run at all (the file $app/installer/install.sh is missing, or it needs something not available at
     sea, such as a network or a device that is unplugged), run: sudo vesselstackctl start
     That starts what is installed, but the system files may then belong to the restored release and the timers
     (backups, alerts, telemetry) stay stopped until the installer has been run: run it as soon as you can. The snapshot of
     the previous system files stays in the moved-aside journal.
     Either way, finish with: sudo vesselstackctl doctor
EOF
    }
    if [ -f "$RESTORE_PENDING_DIR/state" ]; then
        if ! python3 -I "$RESTORE_PENDING_DIR/restore_journal.py" dump "$RESTORE_PENDING_DIR" >/dev/null 2>&1; then
            echo "A restore did not finish and its journal state cannot be read (damaged, a repeated key, or no helper). Nothing else can change this system until it is resolved." >&2
            restore_manual_procedure "$RESTORE_PENDING_DIR"
            echo "See: sudo $RESTORE_PENDING_DIR/recover status" >&2
            exit 1
        fi
        RESTORE_PENDING_ID=$(python3 -I "$RESTORE_PENDING_DIR/restore_journal.py" get "$RESTORE_PENDING_DIR" id || true)
        RESTORE_PENDING_PHASE=$(python3 -I "$RESTORE_PENDING_DIR/restore_journal.py" get "$RESTORE_PENDING_DIR" phase || true)
        case "$RESTORE_PENDING_PHASE" in
            committed|rolled-back) ;;
            *)
                if [ -z "${VESSELSTACK_RESTORE_ID:-}" ] || [ "${VESSELSTACK_RESTORE_ID}" != "$RESTORE_PENDING_ID" ]; then
                    echo "A restore did not finish (phase: ${RESTORE_PENDING_PHASE:-unknown}). Nothing else can change this system until it is resolved." >&2
                    echo "See: sudo $RESTORE_PENDING_DIR/recover status" >&2
                    exit 1
                fi ;;
        esac
    fi
    LIFECYCLE_LOCK_HELPER="$SOURCE_ROOT/common/lifecycle_lock.py"
    [ -r "$LIFECYCLE_LOCK_HELPER" ] || { echo "Missing lifecycle lock helper: $LIFECYCLE_LOCK_HELPER" >&2; exit 1; }
    if [ -n "${VESSELSTACK_LIFECYCLE_LOCK_FD:-}" ]; then
        python3 -I "$LIFECYCLE_LOCK_HELPER" check --root "$VESSELSTACK_ROOT" --system-root "${VESSELSTACK_SYSTEM_ROOT:-}" || exit $?
    else
        exec python3 -I "$LIFECYCLE_LOCK_HELPER" run --root "$VESSELSTACK_ROOT" --system-root "${VESSELSTACK_SYSTEM_ROOT:-}" -- "$SCRIPT_DIR/install.sh" "${ORIGINAL_ARGS[@]}"
    fi
fi

# Component versions (README "Component versions"): an empty setting follows the release default
# through the ${VAR:-default} form in templates/compose.yml; a value is an owner override. Older
# installers wrote the release default of their day into SIGNALK_VERSION and AIS_IMAGE, so those
# settings never moved forward. An environment that does not carry the new settings yet predates
# this behaviour: a value equal to a default that was ever shipped (v2.27.0, and
# ghcr.io/jvde-github/ais-catcher:v0.70) is an old default, not a choice, and is cleared once.
# The test is on the FILE (does it define HOMEPAGE_VERSION?), never on a variable that may be inherited.
if ! config_key_assigned HOMEPAGE_VERSION; then
    if [ "${SIGNALK_VERSION:-}" = v2.27.0 ]; then
        echo "Signal K now follows the release default (was pinned at v2.27.0 by an older installer)." >&2
        SIGNALK_VERSION=""
    fi
    if [ "${AIS_IMAGE:-}" = ghcr.io/jvde-github/ais-catcher:v0.70 ]; then
        echo "AIS-catcher now follows the release default (was pinned at ghcr.io/jvde-github/ais-catcher:v0.70 by an older installer)." >&2
        AIS_IMAGE=""
    fi
fi
for component_key in "${COMPONENT_VERSION_KEYS[@]}"; do printf -v "$component_key" '%s' "${!component_key:-}"; export "${component_key?}"; done
unset component_key
# Existing 0.x installations did not define configurable bucket names.
: "${INFLUXDB_RAW_BUCKET:=vesselstack_raw}"
: "${INFLUXDB_HISTORY_BUCKET:=vesselstack_1m}"
: "${GRAFANA_PORT:=43000}"
# Heimdall settings from before Homepage: its port becomes the home page port when none is
# set; its keys are not written back (the installed env is rebuilt from known keys only).
if [ -z "${HOMEPAGE_PORT:-}" ] && [ -n "${HEIMDALL_PORT:-}" ]; then
    echo "Note: HEIMDALL_PORT is now HOMEPAGE_PORT; using $HEIMDALL_PORT." >&2
    HOMEPAGE_PORT=$HEIMDALL_PORT
fi
unset HEIMDALL_PORT HEIMDALL_HTTPS_PORT
: "${HOMEPAGE_PORT:=80}"
: "${HOMEPAGE_THEME:=dark}"
: "${HOMEPAGE_COLUMNS:=standard}"
: "${HOMEPAGE_HEADING:=boat}"
: "${HOMEPAGE_CLOCK:=24h}"
: "${INFLUXDB_PORT:=8086}"
: "${INFLUXDB_CONTAINER_NAME:=vesselstack-influxdb}"
: "${PROMETHEUS_PORT:=9090}"
: "${MQTT_PORT:=1883}"
: "${AIS_WEB_PORT:=8100}"
: "${AIS_TCP_PORT:=5011}"
: "${INFLUXDB_HOME_ASSISTANT_BUCKET:=homeassistant}"
: "${INFLUXDB_AIS_BUCKET:=ais}"
: "${SIGNALK_MODE:=existing}"
: "${SIGNALK_VESSELTWIN_PRELOAD:=true}"
: "${SIGNALK_DATAPATH_AUTOCONFIG:=true}"
: "${SIGNALK_MARINE_BUNDLE:=false}"
: "${SOCKETCAN_ENABLE:=false}"
: "${SOCKETCAN_INTERFACE:=can0}"
: "${SOCKETCAN_BITRATE:=250000}"
: "${VESSELSTACK_CAN_CREATE_VCAN:=false}"
: "${AIS_ENABLE:=false}"
: "${AIS_DEVICE:=/dev/bus/usb}"
: "${AIS_CATCHER_ARGS:=-q -N 8100 -S 5011}"
: "${VESSELSTACK_FIREWALL_ENABLE:=false}"
: "${VESSELSTACK_FIREWALL_STRICT:=false}"
: "${VESSELSTACK_FIREWALL_ALLOW_TCP=22}"
: "${VESSELSTACK_FIREWALL_ALLOW_UDP=}"
: "${CONTROL_PANEL_PASSPHRASE_HASH:=}"
: "${BOAT_CHAT_PASSPHRASE_HASH:=}"
# BEGIN access-mode
# Sign-in mode (README "Sign-in mode") and the Control Panel address that goes with it.
#   mode: the installed one, else the input, else easy on a new installation. An existing installation with
#         neither stays blank here; scripts/migrations/0.22.0.sh decides it after the files are rendered.
#         Secure app access always means strict. Change an installed mode with `vesselstackctl access`.
#         VESSELSTACK_ACCESS_ROLLBACK=1 (a failed Secure app access activation) restores the input's mode.
#   address: the input, else the installed one, else 0.0.0.0 for a new easy boat and 127.0.0.1 otherwise.
access_installed_value() {
    local file="$VESSELSTACK_ROOT/config/vesselstack.env"
    python3 -I "$SCRIPT_DIR/common/env_file.py" get "$file" "$1"
}
access_stop() {
    echo "ERROR: the installed settings file $VESSELSTACK_ROOT/config/vesselstack.env could not be read, so the sign-in mode is unknown. Nothing was changed." >&2
    exit 1
}
: "${VESSELSTACK_ACCESS_MODE:=}"
ACCESS_UPGRADE=0
ACCESS_NEW=1
ACCESS_TO_STRICT=0
installed_access_mode=
if [ -e "$VESSELSTACK_ROOT/config/vesselstack.env" ] || [ -L "$VESSELSTACK_ROOT/config/vesselstack.env" ]; then
    ACCESS_NEW=0
    [ -f "$VESSELSTACK_ROOT/config/vesselstack.env" ] || access_stop
    installed_access_mode=$(access_installed_value VESSELSTACK_ACCESS_MODE) || access_stop
    if [ -z "$installed_access_mode" ]; then
        ACCESS_UPGRADE=1
    elif [ "${VESSELSTACK_ACCESS_ROLLBACK:-}" != 1 ] || [ -z "$VESSELSTACK_ACCESS_MODE" ]; then
        if [ -n "$VESSELSTACK_ACCESS_MODE" ] && [ "$VESSELSTACK_ACCESS_MODE" != "$installed_access_mode" ]; then
            echo "Note: the installed sign-in mode ($installed_access_mode) is kept. Change it with: sudo vesselstackctl access $VESSELSTACK_ACCESS_MODE" >&2
        fi
        VESSELSTACK_ACCESS_MODE=$installed_access_mode
    fi
    [ -n "${CONTROL_PANEL_HOST:-}" ] || CONTROL_PANEL_HOST=$(access_installed_value CONTROL_PANEL_HOST) || access_stop
elif [ -z "$VESSELSTACK_ACCESS_MODE" ]; then
    VESSELSTACK_ACCESS_MODE=easy
fi
[ "${SECURE_APP_ACCESS:-false}" != true ] || VESSELSTACK_ACCESS_MODE=strict
# Sign-ins made under easy sign-in (plain HTTP, 180 days) must not outlive it.
# Any one installed file saying easy counts: an interrupted `access easy` can leave them disagreeing, and each
# app reads its own file. A file that cannot be read counts too.
if [ "$ACCESS_NEW" = 0 ] && [ "$VESSELSTACK_ACCESS_MODE" = strict ]; then
    access_report=$(python3 -I -B "$SCRIPT_DIR/scripts/lib/access_env.py" "$VESSELSTACK_ROOT/config/vesselstack.env" report) \
        || access_report="vesselstack.env unreadable"
    case "$access_report" in *" easy"*|*" unreadable"*) ACCESS_TO_STRICT=1 ;; esac
fi
if [ -z "${CONTROL_PANEL_HOST:-}" ]; then
    CONTROL_PANEL_HOST=127.0.0.1
    if [ "$ACCESS_NEW" = 1 ] && [ "$VESSELSTACK_ACCESS_MODE" = easy ]; then CONTROL_PANEL_HOST=0.0.0.0; fi
fi
# END access-mode
: "${CONTROL_PANEL_PORT:=8780}"
# Whether the INPUT configuration really sets BOAT_CHAT_HOST: the installed vesselstack.env
# never carries it (it lives in config/boat-chat.env), so a re-render from it must keep
# the installed value (for example one set by `vesselstackctl lan local`), not reset it.
BOAT_CHAT_HOST_FROM_CONFIG=${BOAT_CHAT_HOST+x}
BOAT_CHAT_PORT_FROM_CONFIG=${BOAT_CHAT_PORT+x}
: "${BOAT_CHAT_HOST:=0.0.0.0}"
: "${VESSELSTACK_DATA_BIND_ADDRESS:=127.0.0.1}"
# MQTT_BIND_ADDRESS empty means "same as the data bind"; the effective value is written to vesselstack.env so
# Compose needs no nested default.
[ -n "${MQTT_BIND_ADDRESS:-}" ] || MQTT_BIND_ADDRESS=$VESSELSTACK_DATA_BIND_ADDRESS
# Optional MQTT over TLS (off by default). An empty TLS bind means "same as the effective MQTT bind".
: "${MQTT_TLS_ENABLE:=false}"
: "${MQTT_TLS_PORT:=8883}"
[ -n "${MQTT_TLS_BIND_ADDRESS:-}" ] || MQTT_TLS_BIND_ADDRESS=$MQTT_BIND_ADDRESS
: "${MQTT_TLS_EXTRA_NAMES:=}"
: "${INFLUXDB_URL:=http://127.0.0.1:8086}"
: "${HOME_ASSISTANT_URL:=http://127.0.0.1:8123}"
: "${HOMEASSISTANT_WYZE:=true}"
: "${VESSELSTACK_UNTRUSTED_INTERFACE:=wlan0}"
: "${VESSELSTACK_WEB_BIND_ADDRESS:=0.0.0.0}"
: "${HOMEASSISTANT_BIND_ADDRESS:=0.0.0.0}"
# Share the host adapter with supported containers through filtered D-Bus sockets.
: "${HOMEASSISTANT_BLUETOOTH:=auto}"
: "${SIGNALK_BLUETOOTH:=auto}"
# Optional: Home Assistant history in the InfluxDB bucket (set by `vesselstackctl ha-influx enable`; the installer
# never creates the entry itself: that needs a Home Assistant administrator's token).
: "${HOMEASSISTANT_INFLUXDB:=false}"
# Optional, only with Bluetooth: NET_ADMIN/NET_RAW so Home Assistant can reset a stuck adapter itself.
: "${HOMEASSISTANT_BLUETOOTH_RECOVERY:=false}"
: "${BOAT_CHAT_PORT:=8765}"
# Boat Chat's settings are read as UTF-8 below and by the apps: say which file is not, before anything changes.
for boat_chat_file in "$VESSELSTACK_ROOT/config/boat-chat.env" "${VESSELSTACK_DATA:-}/boat-chat/boat-chat.env"; do
    [ -f "$boat_chat_file" ] && [ -r "$boat_chat_file" ] || continue
    python3 -I -c 'import sys; open(sys.argv[1], "rb").read().decode("utf-8")' "$boat_chat_file" 2>/dev/null || {
        echo "ERROR: $boat_chat_file is not UTF-8 text (or cannot be read). Repair or restore it, then run the installer again. Nothing was changed." >&2
        exit 1
    }
done
# Preserve an existing Boat Chat Settings-page port when the installer input
# omits BOAT_CHAT_PORT, so collision checks match the effective endpoint.
if [ -z "${BOAT_CHAT_PORT_FROM_CONFIG:-}" ] && [ -r "$SOURCE_ROOT/common/config_registry.py" ]; then
    BOAT_CHAT_PORT=$(python3 -I "$SOURCE_ROOT/common/config_registry.py" --endpoint-root "$VESSELSTACK_ROOT" --repairing 2>/dev/null | \
        python3 -I -c 'import json,sys; print(json.load(sys.stdin)["port"])') || exit 1
fi
: "${VESSELSTACK_BACKUP:=/var/backups/vesselstack}"
: "${TELEGRAM_ENABLE:=false}"
# Opt-in Telegram alerts (README "Alerts"): off by default, every threshold blank (= that alert off).
: "${ALERTS_ENABLE:=false}"
: "${REMOTE_ACCESS:=off}"
: "${REMOTE_PANEL_SERVE:=true}"
: "${SECURE_APP_ACCESS:=false}"
: "${SECURE_APP_PREFIX:=}"
: "${SECURE_APP_BIND:=}"
: "${ALERT_TELEGRAM_CHAT_IDS:=}"
: "${ALERT_BATTERY_LOW_V:=}"
: "${ALERT_BILGE_ENTITY:=}"
: "${ALERT_SHORE_POWER_ENTITY:=}"
: "${ALERT_HEARTBEAT_URL:=}"
: "${ALERT_REPEAT_MINUTES:=60}"
: "${ALERT_STALE_DATA_MINUTES:=15}"
: "${TELEMETRY_INDEXER_ENABLE:=true}"
: "${BOAT_UNITS:=us_customary}"
# Older setup wizards offered "nautical" and installers before 0.5.7 did not check it, so
# such configs exist. It is read as metric (knots and nautical miles are kept in both
# systems), and the rewritten vesselstack.env persists "metric". Surrounding whitespace and
# letter case are tolerated for the two supported values.
BOAT_UNITS_INPUT=$BOAT_UNITS
BOAT_UNITS=${BOAT_UNITS#"${BOAT_UNITS%%[![:space:]]*}"}
BOAT_UNITS=${BOAT_UNITS%"${BOAT_UNITS##*[![:space:]]}"}
BOAT_UNITS=${BOAT_UNITS,,}
if [ "$BOAT_UNITS" = nautical ]; then
    echo "Note: BOAT_UNITS=nautical is no longer a separate option; using metric (knots and nautical miles are kept)." >&2
    BOAT_UNITS=metric
fi
: "${NODE_EXPORTER_ENABLE:=false}"
# Optional Node-RED (README "Node-RED (optional)"). Local-only by default: it does not follow the dashboards' address.
: "${NODERED_ENABLE:=false}"
: "${AGENT_WRITE_ENABLE:=false}"
: "${AGENT_WRITE_LIMITED_LOADS:=off}"
: "${NODERED_PORT:=1880}"
: "${NODERED_BIND_ADDRESS:=127.0.0.1}"
: "${NODERED_ADMIN_PASSWORD:=}"
: "${NODERED_ADMIN_PASSWORD_HASH:=}"
: "${NODERED_DASHBOARD_PASSWORD:=}"
: "${NODERED_DASHBOARD_PASSWORD_HASH:=}"
: "${NODERED_CREDENTIAL_SECRET:=}"
: "${DISPLAYS_ENABLE:=false}"
: "${DISPLAYS_BRIDGE_MQTT_USERNAME:=vesselstack-bridge}"
: "${DISPLAYS_SIGNALK_TOKEN:=}"
: "${SIGNALK_READ_TOKEN:=}"
: "${DISPLAYS_HA_TOKEN:=}"
# Empty = unset: fresh InfluxDB setups get 30d on the raw bucket; existing buckets
# are never changed unless a value is set explicitly (see README).
: "${INFLUXDB_RAW_RETENTION:=}"
# Prometheus TSDB retention (time only; never 0, which Prometheus would treat as the default).
: "${PROMETHEUS_RETENTION:=30d}"
: "${VESSELSTACK_DISABLED_COMPONENTS:=}"
# Unattended operation (README "Unattended operation and power"). Upgrades keep scheduled backups off.
: "${VESSELSTACK_WATCHDOG:=auto}"
: "${VESSELSTACK_RESTORE_AT_BOOT:=rollback}"
: "${VESSELSTACK_RESTORE_TIMEOUT:=2700}"
: "${VESSELSTACK_JOURNAL_MAX_USE:=200M}"
: "${VESSELSTACK_BACKUP_SCHEDULE:=off}"
: "${VESSELSTACK_BACKUP_TIME:=03:30}"
: "${VESSELSTACK_BACKUP_KEEP:=2}"
: "${VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK:=false}"

if [ -r "$SOURCE_ROOT/common/config_registry.py" ]; then
    CORE_COMPONENTS=()
    # Captured first: a failing helper must not leave a silently short list.
    core_components_text=$(python3 -I "$SOURCE_ROOT/common/config_registry.py" --core-components) || { echo "Could not read the list of core components" >&2; exit 1; }
    while IFS= read -r component; do [ -z "$component" ] || CORE_COMPONENTS+=("$component"); done <<< "$core_components_text"
    [ "${#CORE_COMPONENTS[@]}" -gt 0 ] || { echo "The list of core components is empty" >&2; exit 1; }
else
    CORE_COMPONENTS=(homeassistant influxdb grafana prometheus mosquitto homepage)
fi
disabled_input=$VESSELSTACK_DISABLED_COMPONENTS
VESSELSTACK_DISABLED_COMPONENTS=""
component_disabled() { case ",${VESSELSTACK_DISABLED_COMPONENTS}," in *,"$1",*) return 0 ;; *) return 1 ;; esac; }

# wait_ha_history_ready: before the telemetry timers start, wait (bounded) until Home Assistant's history API
# is routed. A recreated container answers /api/ (401) before its history integration has loaded, and the
# history route returns 404 until then; the first indexer run would log that as a failure. The probe is
# unauthenticated and sends no credential: 200, 401 or 403 mean the route exists. Never fails: on a timeout it
# warns and returns 0 so the timers start anyway. Skipped (silently) when Home Assistant is disabled, telemetry
# is off or VESSELSTACK_HA_READY_TIMEOUT is 0. Settings: VESSELSTACK_HA_READY_TIMEOUT (seconds, default 150),
# VESSELSTACK_HA_READY_INTERVAL (seconds between polls, default 3). The same function is in scripts/vesselstackctl
# (tests/test-lifecycle.sh checks the two copies are identical).
wait_ha_history_ready() {
    local base=${HOME_ASSISTANT_URL:-http://127.0.0.1:8123} limit=${VESSELSTACK_HA_READY_TIMEOUT:-150}
    local pause=${VESSELSTACK_HA_READY_INTERVAL:-3} code start=$SECONDS
    case ",${VESSELSTACK_DISABLED_COMPONENTS:-}," in *,homeassistant,*) return 0 ;; esac
    [ "${TELEMETRY_INDEXER_ENABLE:-true}" = true ] || return 0
    case "$limit" in ''|*[!0-9]*) limit=150 ;; esac
    case "$pause" in ''|*[!0-9.]*) pause=3 ;; esac
    [ "$limit" -gt 0 ] || return 0
    while :; do
        code=$(curl --silent --max-time 5 -o /dev/null -w '%{http_code}' "${base%/}/api/history/period" 2>/dev/null) || true
        case "$code" in
            200|401|403) echo "Home Assistant history API ready after $((SECONDS - start)) s."; return 0 ;;
        esac
        if [ $((SECONDS - start)) -ge "$limit" ]; then break; fi
        sleep "$pause"
    done
    echo "WARN: Home Assistant's history API did not answer within ${limit} s (last HTTP status: ${code:-none}); starting the telemetry timers anyway. The first shore-power history refresh may log an error and is retried at the next run." >&2
    return 0
}
while [ -n "$disabled_input" ]; do
    case "$disabled_input" in *,*) disabled=${disabled_input%%,*}; disabled_input=${disabled_input#*,} ;; *) disabled=$disabled_input; disabled_input="" ;; esac
    disabled=${disabled//[[:space:]]/}; [ -z "$disabled" ] && continue
    # Heimdall no longer exists; dropped (not translated to homepage). The cleaned list is
    # written to the installed env with the rest of the settings.
    if [ "$disabled" = heimdall ]; then
        echo "Note: dropping the retired 'heimdall' entry from VESSELSTACK_DISABLED_COMPONENTS." >&2
        continue
    fi
    valid=0; for core in "${CORE_COMPONENTS[@]}"; do [ "$disabled" = "$core" ] && valid=1; done
    [ "$valid" -eq 1 ] || { echo "Unknown disabled component: $disabled" >&2; exit 1; }
    component_disabled "$disabled" && { echo "Duplicate disabled component: $disabled" >&2; exit 1; }
    VESSELSTACK_DISABLED_COMPONENTS="${VESSELSTACK_DISABLED_COMPONENTS:+$VESSELSTACK_DISABLED_COMPONENTS,}$disabled"
done

: "${VESSELSTACK_WHEELHOUSE:=$SCRIPT_DIR/offline/wheelhouse}"
case "$OFFLINE" in
    true|false) ;;
    *) echo "VESSELSTACK_OFFLINE must be true or false" >&2; exit 1 ;;
esac

# Install-path and service-account guard rails. Both run during validation, before
# anything is changed. The paths are rendered into unit files and scripts with sed, so
# only characters that need no escaping in sed or in a systemd unit are allowed.
check_install_path() {
    local label=$1 path=$2 part rest
    case "$path" in
        /*) ;;
        *) echo "$label must be an absolute path: $path" >&2; return 1 ;;
    esac
    case "$path" in
        *[!A-Za-z0-9._/-]*)
            echo "$label may contain only letters, numbers, dot, underscore, hyphen and slash: $path" >&2
            return 1 ;;
    esac
    case "$path" in
        /) ;;
        */) echo "$label must not end with a slash: $path" >&2; return 1 ;;
    esac
    rest=${path#/}
    while [ -n "$rest" ]; do
        part=${rest%%/*}
        case "$rest" in */*) rest=${rest#*/} ;; *) rest= ;; esac
        if [ "$part" = ".." ]; then
            echo "$label must not contain a .. component: $path" >&2
            return 1
        fi
    done
}

check_data_folder() {
    local path=$1 entry managed found
    case "$path" in
        /|/var/lib|/srv|/opt|/usr|/etc|/var|/mnt|/media|/tmp|/boot|/dev)
            echo "VESSELSTACK_DATA is a shared system directory ($path); the installer restricts its permissions to the service account, which would lock out everything else. Choose a dedicated folder such as /opt/vesselstack-data." >&2
            return 1 ;;
    esac
    [ -d "$path" ] || return 0
    found=
    for entry in "$path"/* "$path"/.[!.]* "$path"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        found=1
        for managed in influxdb grafana signalk boat-chat; do
            [ "$entry" = "$path/$managed" ] && return 0
        done
    done
    if [ -n "$found" ]; then
        echo "VESSELSTACK_DATA ($path) is not empty and does not look like a VesselStack data folder; the installer takes over its ownership and permissions. Choose a dedicated folder such as /opt/vesselstack-data." >&2
        return 1
    fi
}

check_service_account() {
    local account=$1 uid
    uid=$(id -u "$account" 2>/dev/null) || { echo "User does not exist: $account" >&2; return 1; }
    if [ "$uid" = 0 ]; then
        echo "VESSELSTACK_USER must not be root (uid 0): create a dedicated account such as boat" >&2
        return 1
    fi
    if id -nG "$account" 2>/dev/null | tr ' ' '\n' | grep -x -e sudo -e docker >/dev/null; then
        echo "WARNING: $account is a member of the sudo or docker group; docker group membership is root-equivalent. A dedicated account without those groups is safer." >&2
    fi
}

required=(BOAT_NAME BOAT_TIMEZONE VESSELSTACK_USER VESSELSTACK_ROOT VESSELSTACK_DATA
          SIGNALK_URL INFLUXDB_ORG INFLUXDB_USERNAME MQTT_USERNAME)
for key in "${required[@]}"; do
    [ -n "${!key:-}" ] || { echo "Required setting is empty: $key" >&2; exit 1; }
done
# Validate an existing boat profile before any installation mutation. A missing
# profile is initialized only after the canonical env and configured GID exist.
PROFILE_PATH="$VESSELSTACK_ROOT/config/boat-profile.json"
if [ -e "$PROFILE_PATH" ] || [ -L "$PROFILE_PATH" ]; then
    python3 "$SOURCE_ROOT/common/boat_profile_cli.py" validate "$PROFILE_PATH" >/dev/null || {
        echo "Existing boat profile is invalid; refusing to modify the installation." >&2
        exit 1
    }
fi

case "$VESSELSTACK_ROOT:$VESSELSTACK_DATA" in
    *" "*) echo "Install paths cannot contain spaces" >&2; exit 1 ;;
esac
case "$VESSELSTACK_ROOT:$VESSELSTACK_DATA" in
    /home/*|*:/home/*|/root/*|*:/root/*)
        echo "VESSELSTACK_ROOT and VESSELSTACK_DATA cannot be under /home or /root (services use ProtectHome=true)" >&2
        exit 1 ;;
esac
check_install_path VESSELSTACK_ROOT "$VESSELSTACK_ROOT" || exit 1
check_install_path VESSELSTACK_DATA "$VESSELSTACK_DATA" || exit 1
check_data_folder "$VESSELSTACK_DATA" || exit 1
check_service_account "$VESSELSTACK_USER" || exit 1
case "$BOAT_NAME" in
    *[!A-Za-z0-9_.\ -]*) echo "BOAT_NAME may contain letters, numbers, spaces, dot, underscore, and hyphen" >&2; exit 1 ;;
esac
case "$SIGNALK_MODE" in
    existing|docker|native) ;;
    *) echo "SIGNALK_MODE must be existing, docker, or native" >&2; exit 1 ;;
esac
if [ "$SIGNALK_MODE" = native ] && [ "$OFFLINE" = true ]; then
    echo "Offline install: native SignalK installation requires its npm packages to be installed online first; use managed docker or existing mode." >&2
    exit 1
fi
case "$INFLUXDB_CONTAINER_NAME" in
    ''|*[!A-Za-z0-9_.-]*)
        echo 'INFLUXDB_CONTAINER_NAME may contain letters, numbers, dot, underscore, and hyphen' >&2
        exit 1
        ;;
esac
if [ -n "$INFLUXDB_RAW_RETENTION" ] && \
    ! [[ "$INFLUXDB_RAW_RETENTION" =~ ^(0|[1-9][0-9]{0,4}[hdw])$ ]]; then
    echo "INFLUXDB_RAW_RETENTION must be empty, 0 (keep forever), or a duration such as 720h, 30d or 8w" >&2
    exit 1
fi
if ! [[ "$PROMETHEUS_RETENTION" =~ ^[1-9][0-9]{0,4}[hdw]$ ]]; then
    echo "PROMETHEUS_RETENTION must be a duration such as 720h, 30d or 8w" >&2
    exit 1
fi
case "$VESSELSTACK_WATCHDOG" in auto|true|false) ;; *) echo "VESSELSTACK_WATCHDOG must be auto, true or false" >&2; exit 1 ;; esac
case "$VESSELSTACK_RESTORE_AT_BOOT" in rollback|hold) ;; *) echo "VESSELSTACK_RESTORE_AT_BOOT must be rollback or hold" >&2; exit 1 ;; esac
if ! [[ "$VESSELSTACK_RESTORE_TIMEOUT" =~ ^[0-9]{1,6}$ ]] || { [ "$((10#$VESSELSTACK_RESTORE_TIMEOUT))" -ne 0 ] && { [ "$((10#$VESSELSTACK_RESTORE_TIMEOUT))" -lt 600 ] || [ "$((10#$VESSELSTACK_RESTORE_TIMEOUT))" -gt 86400 ]; }; }; then
    echo "VESSELSTACK_RESTORE_TIMEOUT must be 0 (no time limit) or whole seconds from 600 to 86400" >&2
    exit 1
fi
if ! [[ "$ALERT_REPEAT_MINUTES" =~ ^[0-9]{1,5}$ ]] || [ "$ALERT_REPEAT_MINUTES" -lt 5 ] || [ "$ALERT_REPEAT_MINUTES" -gt 10080 ]; then
    echo "ALERT_REPEAT_MINUTES must be a whole number from 5 to 10080" >&2
    exit 1
fi
if ! [[ "$ALERT_STALE_DATA_MINUTES" =~ ^[0-9]{1,5}$ ]] || [ "$ALERT_STALE_DATA_MINUTES" -lt 2 ] || [ "$ALERT_STALE_DATA_MINUTES" -gt 10080 ]; then
    echo "ALERT_STALE_DATA_MINUTES must be a whole number from 2 to 10080" >&2
    exit 1
fi
if [ -n "$ALERT_BATTERY_LOW_V" ] && ! [[ "$ALERT_BATTERY_LOW_V" =~ ^[0-9]{1,2}(\.[0-9]{1,2})?$ ]]; then
    echo "ALERT_BATTERY_LOW_V must be a voltage such as 12.0 or 24.0, or blank to turn the alert off" >&2
    exit 1
fi
if ! [[ "$ALERT_TELEGRAM_CHAT_IDS" =~ ^(-?[0-9]{1,20}([[:space:]]*,[[:space:]]*-?[0-9]{1,20})*)?$ ]]; then
    echo "ALERT_TELEGRAM_CHAT_IDS must be comma-separated numeric Telegram chat ids" >&2
    exit 1
fi
for key in ALERT_BILGE_ENTITY ALERT_SHORE_POWER_ENTITY; do
    if [ -n "${!key}" ] && ! [[ "${!key}" =~ ^[a-z_]+\.[A-Za-z0-9_]+$ ]]; then
        echo "$key must be a Home Assistant entity id such as binary_sensor.bilge_pump, or blank" >&2
        exit 1
    fi
done
if [ -n "$ALERT_HEARTBEAT_URL" ] && ! [[ "$ALERT_HEARTBEAT_URL" =~ ^https://[^[:space:]\'\"\$\`\\]+$ ]]; then
    echo "ALERT_HEARTBEAT_URL must be an https:// address, or blank (its value is not shown)" >&2
    exit 1
fi
case "$REMOTE_ACCESS" in off|tailscale) ;; *) echo "REMOTE_ACCESS must be off or tailscale" >&2; exit 1 ;; esac
case "$VESSELSTACK_BACKUP_SCHEDULE" in off|daily|weekly) ;; *) echo "VESSELSTACK_BACKUP_SCHEDULE must be off, daily or weekly" >&2; exit 1 ;; esac
if ! [[ "$VESSELSTACK_BACKUP_TIME" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]]; then
    echo "VESSELSTACK_BACKUP_TIME must be a local 24-hour time such as 03:30" >&2
    exit 1
fi
if [ "$VESSELSTACK_JOURNAL_MAX_USE" != off ] && ! [[ "$VESSELSTACK_JOURNAL_MAX_USE" =~ ^[1-9][0-9]*[KMG]$ ]]; then
    echo "VESSELSTACK_JOURNAL_MAX_USE must be a size such as 200M or 1G, or off" >&2
    exit 1
fi
# The raw bucket name is written into the Boat overview dashboard's Flux queries.
if ! [[ "$INFLUXDB_RAW_BUCKET" =~ ^[A-Za-z0-9_.-]{1,64}$ ]]; then
    echo "INFLUXDB_RAW_BUCKET must be 1 to 64 letters, digits, dots, hyphens or underscores" >&2
    exit 1
fi
if ! [[ "$VESSELSTACK_BACKUP_KEEP" =~ ^[1-9][0-9]{0,2}$ ]] || [ "$VESSELSTACK_BACKUP_KEEP" -gt 365 ]; then
    echo "VESSELSTACK_BACKUP_KEEP must be a whole number from 1 to 365" >&2
    exit 1
fi
for key in SOCKETCAN_ENABLE VESSELSTACK_CAN_CREATE_VCAN AIS_ENABLE VESSELSTACK_FIREWALL_ENABLE VESSELSTACK_FIREWALL_STRICT \
    TELEGRAM_ENABLE TELEMETRY_INDEXER_ENABLE DISPLAYS_ENABLE SIGNALK_VESSELTWIN_PRELOAD SIGNALK_DATAPATH_AUTOCONFIG NODE_EXPORTER_ENABLE NODERED_ENABLE SIGNALK_MARINE_BUNDLE VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK ALERTS_ENABLE REMOTE_PANEL_SERVE SECURE_APP_ACCESS AGENT_WRITE_ENABLE; do
    case "${!key}" in
        true|false) ;;
        *) echo "$key must be true or false" >&2; exit 1 ;;
    esac
done
case "$AGENT_WRITE_LIMITED_LOADS" in
    on|off) ;;
    *) echo "AGENT_WRITE_LIMITED_LOADS must be on or off" >&2; exit 1 ;;
esac
case "$BOAT_UNITS" in
    us_customary|metric) ;;
    *)
        if config_key_assigned BOAT_UNITS && vs_prompt_open; then
            FIX_BOAT_UNITS=1
        else
            echo "Refusing to continue: BOAT_UNITS=$(vs_printable "$BOAT_UNITS_INPUT") in $CONFIG_FILE is not supported." >&2
            echo "To fix: set it to us_customary or metric, for example: sudo sed -i 's/^BOAT_UNITS=.*/BOAT_UNITS=metric/' $CONFIG_FILE" >&2
            exit 1
        fi
        ;;
esac
# MQTT account names are written into the Mosquitto password and ACL files.
for key in MQTT_USERNAME DISPLAYS_BRIDGE_MQTT_USERNAME; do
    if ! [[ "${!key}" =~ ^[A-Za-z0-9_.-]{1,64}$ ]]; then
        echo "$key may contain 1-64 letters, numbers, dot, underscore, and hyphen" >&2
        exit 1
    fi
done
# The optional SignalK and Home Assistant tokens go into a systemd EnvironmentFile line.
for key in DISPLAYS_SIGNALK_TOKEN DISPLAYS_HA_TOKEN SIGNALK_READ_TOKEN; do
    if [[ "${!key}" =~ [[:cntrl:]] ]]; then
        if config_key_assigned "$key" && vs_prompt_open; then
            [ -n "$FIX_TOKEN_KEY" ] || FIX_TOKEN_KEY=$key
            continue
        fi
        echo "$key must not contain line breaks or control characters" >&2
        exit 1
    fi
done
# The Signal K read token is a device JWT: three base64url parts, at most 4096 characters.
if [ -n "$SIGNALK_READ_TOKEN" ] && ! [[ "$SIGNALK_READ_TOKEN" =~ [[:cntrl:]] ]] \
    && { [ "${#SIGNALK_READ_TOKEN}" -gt 4096 ] || ! [[ "$SIGNALK_READ_TOKEN" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]]; }; then
    echo "SIGNALK_READ_TOKEN must be a Signal K device token (three dot-separated parts); run: sudo vesselstackctl signalk-token request" >&2
    exit 1
fi
for key in VESSELSTACK_FIREWALL_ALLOW_TCP VESSELSTACK_FIREWALL_ALLOW_UDP; do
    [[ "${!key}" =~ ^([0-9]{1,5}(:[0-9]{1,5})?(,[0-9]{1,5}(:[0-9]{1,5})?)*)?$ ]] || {
        echo "$key must be comma-separated ports or LOW:HIGH ranges, e.g. 22,5000:5100" >&2
        exit 1
    }
done
for key in GRAFANA_PORT HOMEPAGE_PORT INFLUXDB_PORT \
    PROMETHEUS_PORT MQTT_PORT AIS_WEB_PORT AIS_TCP_PORT BOAT_CHAT_PORT \
    CONTROL_PANEL_PORT NODERED_PORT; do
    port_value=${!key}
    case "$port_value" in
        ''|*[!0-9]*) echo "$key must be a numeric TCP port" >&2; exit 1 ;;
    esac
    if [ "$port_value" -lt 1 ] || [ "$port_value" -gt 65535 ]; then
        echo "$key must be between 1 and 65535" >&2
        exit 1
    fi
done
[[ "${HOMEPAGE_ALLOWED_HOSTS_EXTRA:-}" =~ ^[A-Za-z0-9_.:,-]*$ ]] || {
    echo "HOMEPAGE_ALLOWED_HOSTS_EXTRA must be comma-separated host names or HOST:PORT entries" >&2
    exit 1
}
case "$HOMEASSISTANT_WYZE" in
    true|false) ;;
    *) echo "HOMEASSISTANT_WYZE must be true or false" >&2; exit 1 ;;
esac
case "$MQTT_TLS_ENABLE" in
    true|false) ;;
    *) echo "MQTT_TLS_ENABLE must be true or false" >&2; exit 1 ;;
esac
case "$HOMEASSISTANT_BLUETOOTH" in
    auto|true|false) ;;
    *) echo "HOMEASSISTANT_BLUETOOTH must be auto, true, or false" >&2; exit 1 ;;
esac
case "$SIGNALK_BLUETOOTH" in
    auto|true|false) ;;
    *) echo "SIGNALK_BLUETOOTH must be auto, true, or false" >&2; exit 1 ;;
esac
case "$HOMEASSISTANT_INFLUXDB" in
    true|false) ;;
    *) echo "HOMEASSISTANT_INFLUXDB must be true or false" >&2; exit 1 ;;
esac
case "$HOMEASSISTANT_BLUETOOTH_RECOVERY" in
    true|false) ;;
    *) echo "HOMEASSISTANT_BLUETOOTH_RECOVERY must be true or false" >&2; exit 1 ;;
esac
# BEGIN ha-bluetooth-preflight (sourced by tests/test_ha_bluetooth.py)
bluetooth_setting_wanted() {
    case "$1" in
        true) return 0 ;;
        false) return 1 ;;
        auto) command -v bluetoothctl >/dev/null 2>&1 || compgen -G "$SYSTEM_ROOT/sys/class/bluetooth/hci[0-9]*" >/dev/null ;;
    esac
}
ha_bluetooth_wanted() { ! component_disabled homeassistant && bluetooth_setting_wanted "$HOMEASSISTANT_BLUETOOTH"; }
signalk_bluetooth_wanted() { [ "$SIGNALK_MODE" = docker ] && ! component_disabled signalk && bluetooth_setting_wanted "$SIGNALK_BLUETOOTH"; }
ha_bluetooth_recovery_wanted() { ha_bluetooth_wanted && [ "$HOMEASSISTANT_BLUETOOTH_RECOVERY" = true ]; }
bluetooth_preflight() {
    if [ -S "$SYSTEM_ROOT/run/dbus/system_bus_socket" ]; then return 0; fi
    if { [ "$HOMEASSISTANT_BLUETOOTH" = true ] && ha_bluetooth_wanted; } ||
        { [ "$SIGNALK_BLUETOOTH" = true ] && signalk_bluetooth_wanted; }; then
        echo "Bluetooth was set to true but /run/dbus/system_bus_socket is missing. Start the host system D-Bus or use auto." >&2
        return 1
    fi
}
# END ha-bluetooth-preflight
bluetooth_preflight || exit 1
if ! [[ "$MQTT_TLS_PORT" =~ ^[0-9]{1,5}$ ]] || [ "$((10#$MQTT_TLS_PORT))" -lt 1 ] || [ "$((10#$MQTT_TLS_PORT))" -gt 65535 ]; then
    echo "MQTT_TLS_PORT must be a port number from 1 to 65535" >&2
    exit 1
fi
# The names are written into an openssl configuration file: only host names and IP addresses.
[[ "$MQTT_TLS_EXTRA_NAMES" =~ ^([A-Za-z0-9][A-Za-z0-9.:-]{0,252}(,[A-Za-z0-9][A-Za-z0-9.:-]{0,252})*)?$ ]] || {
    echo "MQTT_TLS_EXTRA_NAMES must be comma-separated host names or IP addresses" >&2
    exit 1
}
for key in BOAT_CHAT_HOST CONTROL_PANEL_HOST VESSELSTACK_DATA_BIND_ADDRESS MQTT_BIND_ADDRESS MQTT_TLS_BIND_ADDRESS \
    VESSELSTACK_WEB_BIND_ADDRESS HOMEASSISTANT_BIND_ADDRESS NODERED_BIND_ADDRESS; do
    python3 -I - "${!key}" <<'PY' || { echo "$key must be an IPv4 address" >&2; exit 1; }
import ipaddress
import sys
address = ipaddress.ip_address(sys.argv[1])
if address.version != 4:
    raise SystemExit(1)
PY
done

# Fail before installation when two enabled listeners would contend for the
# same host port. Host-networked Home Assistant and managed SignalK count too.
declare -A port_owner=()
register_port() {
    local owner=$1 value=$2
    if [ -n "${port_owner[$value]:-}" ]; then
        echo "Port $value is assigned to both ${port_owner[$value]} and $owner" >&2
        exit 1
    fi
    port_owner[$value]=$owner
}
register_port HomeAssistant 8123
component_disabled influxdb || register_port InfluxDB "$INFLUXDB_PORT"
component_disabled grafana || register_port Grafana "$GRAFANA_PORT"
component_disabled prometheus || register_port Prometheus "$PROMETHEUS_PORT"
component_disabled mosquitto || register_port MQTT "$MQTT_PORT"
if [ "$MQTT_TLS_ENABLE" = true ] && ! component_disabled mosquitto; then
    register_port MQTT-TLS "$MQTT_TLS_PORT"
fi
component_disabled homepage || register_port Homepage "$HOMEPAGE_PORT"
register_port BoatChat "$BOAT_CHAT_PORT"
register_port ControlPanel "$CONTROL_PANEL_PORT"
if [ "$SECURE_APP_ACCESS" = true ]; then
    register_port SecureSetup 9442
    register_port SecurePanel 9443
    [ "$CONTROL_PANEL_HOST" = 127.0.0.1 ] || { echo "Secure app access needs the Control Panel address set to 127.0.0.1." >&2; exit 1; }
    VESSELSTACK_WEB_BIND_ADDRESS=127.0.0.1
    VESSELSTACK_DATA_BIND_ADDRESS=127.0.0.1
    HOMEASSISTANT_BIND_ADDRESS=127.0.0.1
    NODERED_BIND_ADDRESS=127.0.0.1
    BOAT_CHAT_HOST=127.0.0.1
    BOAT_CHAT_HOST_FROM_CONFIG=x
    echo "Secure app access makes managed web ports private, including managed Signal K. Check instrument clients before continuing."
fi
if [ "$AIS_ENABLE" = true ]; then
    register_port AISWeb "$AIS_WEB_PORT"
    register_port AISTCP "$AIS_TCP_PORT"
fi
if [ "$SIGNALK_MODE" != existing ]; then
    register_port SignalK 3000
fi
if [ "$NODERED_ENABLE" = true ]; then
    register_port NodeRED "$NODERED_PORT"
fi

# Both update paths run this dry run before backup. Repeat under the
# lifecycle lock on the actual install. An alternate system root stages
# another machine's files and must not inspect this machine's sockets.
if [ -z "$SYSTEM_ROOT" ]; then
    python3 -B -I "$SOURCE_ROOT/common/port_plan.py" --repairing "$VESSELSTACK_ROOT" "$CONFIG_FILE"
fi

COMPOSE_PROFILES=()
[ "$SIGNALK_MODE" = docker ] && COMPOSE_PROFILES+=(--profile signalk)
[ "$AIS_ENABLE" = true ] && COMPOSE_PROFILES+=(--profile ais)
[ "$NODE_EXPORTER_ENABLE" = true ] && COMPOSE_PROFILES+=(--profile metrics)
[ "$NODERED_ENABLE" = true ] && COMPOSE_PROFILES+=(--profile nodered)

# MQTT over TLS adds a published port through an override file: a profile cannot add a port
# to an existing service, and with TLS off the definition stays exactly compose.yml.
COMPOSE_FILES=(-f "$VESSELSTACK_ROOT/compose.yml")
TEMPLATE_COMPOSE_FILES=(-f "$SCRIPT_DIR/templates/compose.yml")
if [ "$MQTT_TLS_ENABLE" = true ]; then
    COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.mqtt-tls.yml")
    TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.mqtt-tls.yml")
fi
# Validate the requested Bluetooth overrides. The installed Compose command uses
# only the overrides whose host proxies are ready.
if ha_bluetooth_wanted; then
    TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth.yml")
fi
if ha_bluetooth_recovery_wanted; then
    TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth-recovery.yml")
fi
if signalk_bluetooth_wanted; then
    TEMPLATE_COMPOSE_FILES+=(-f "$SCRIPT_DIR/templates/compose.signalk-bluetooth.yml")
fi

compose() {
    docker compose "${COMPOSE_PROFILES[@]}" --env-file "$VESSELSTACK_ROOT/config/vesselstack.env" \
        "${COMPOSE_FILES[@]}" "$@"
}

for command in curl docker jq openssl python3 sed sha256sum install tar systemctl; do
    command -v "$command" >/dev/null || { echo "Missing command: $command" >&2; exit 1; }
done
docker compose version >/dev/null || { echo "Docker Compose v2 is required" >&2; exit 1; }
# Docker Engine before 28 does not drop traffic from the local network segment to ports published on
# 127.0.0.1, so the loopback-only InfluxDB, Prometheus, MQTT and Node-RED ports are not a boundary there.
DOCKER_SERVER_VERSION=$(docker version -f '{{.Server.Version}}' 2>/dev/null || true)
if [[ "$DOCKER_SERVER_VERSION" =~ ^([0-9]+)\. ]] && [ "${BASH_REMATCH[1]}" -lt 28 ]; then
    echo "WARN: Docker Engine $DOCKER_SERVER_VERSION is older than 28. On older engines, ports published on 127.0.0.1 (InfluxDB, Prometheus, MQTT, Node-RED) can be reached from other devices on the same network segment. Update Docker Engine to 28 or later; the installer continues." >&2
fi
# The Compose template is checked with real Docker Compose releases from COMPOSE_OLDEST_CHECKED up to
# the current one (tests/test-old-compose.sh). An older Compose is not refused: the template check
# below prints the real reason if that Compose cannot read the template. Debian's own package reports a
# suffix such as 2.26.1-4; only the leading numbers count.
COMPOSE_OLDEST_CHECKED=2.10.2
COMPOSE_VERSION=$(docker compose version --short 2>/dev/null || true)
COMPOSE_VERSION=${COMPOSE_VERSION#v}
if [[ "$COMPOSE_VERSION" =~ ^([0-9]+)\.([0-9]+)(\.([0-9]+))? ]]; then
    echo "Docker Compose $COMPOSE_VERSION found"
    IFS=. read -r oldest_major oldest_minor oldest_patch <<<"$COMPOSE_OLDEST_CHECKED"
    found_patch=${BASH_REMATCH[4]:-0}
    if [ "$(printf '%05d%05d%05d' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "$found_patch")" \
        -lt "$(printf '%05d%05d%05d' "$oldest_major" "$oldest_minor" "$oldest_patch")" ]; then
        echo "WARN: Docker Compose $COMPOSE_VERSION is older than $COMPOSE_OLDEST_CHECKED, the oldest version this release is checked with. The installer continues; if the check below fails, it prints why."
    fi
else
    echo "Docker Compose found (version not recognised: ${COMPOSE_VERSION:-unknown})"
fi
id "$VESSELSTACK_USER" >/dev/null 2>&1 || { echo "User does not exist: $VESSELSTACK_USER" >&2; exit 1; }
python3 -I - "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA" "$VESSELSTACK_BACKUP" <<'PY'
import pathlib
import sys

root, data, backup = (pathlib.Path(value).resolve(strict=False) for value in sys.argv[1:])
for label, path in (("VESSELSTACK_ROOT", root), ("VESSELSTACK_DATA", data), ("VESSELSTACK_BACKUP", backup)):
    if not path.is_absolute() or path == pathlib.Path("/"):
        raise SystemExit(f"{label} must be a specific absolute path, not {path}")
if root == data or root in data.parents or data in root.parents:
    raise SystemExit("VESSELSTACK_ROOT and VESSELSTACK_DATA must be separate, non-nested paths")
if backup == root or root in backup.parents or backup == data or data in backup.parents:
    raise SystemExit("VESSELSTACK_BACKUP must be outside VESSELSTACK_ROOT and VESSELSTACK_DATA")
PY
# Written through the indirect configuration loop below.
# shellcheck disable=SC2034
VESSELSTACK_UID=$(id -u "$VESSELSTACK_USER")
# shellcheck disable=SC2034
VESSELSTACK_GID=$(id -g "$VESSELSTACK_USER")

if [ "$SIGNALK_MODE" = native ]; then
    command -v node >/dev/null || { echo "Native SignalK requires Node.js 22 or newer" >&2; exit 1; }
    command -v npm >/dev/null || { echo "Native SignalK requires npm" >&2; exit 1; }
    [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ] || {
        echo "Native SignalK requires Node.js 22 or newer" >&2
        exit 1
    }
fi
if [ "$SOCKETCAN_ENABLE" = true ]; then
    [[ "$SOCKETCAN_INTERFACE" =~ ^v?can[0-9]{1,3}$ ]] || { echo "SOCKETCAN_INTERFACE must look like can0 or vcan0" >&2; exit 1; }
    # A virtual interface may be created on demand (home-lab replay).
    if ! { [ "$VESSELSTACK_CAN_CREATE_VCAN" = true ] && [[ "$SOCKETCAN_INTERFACE" == vcan* ]]; }; then
        [ -e "${VESSELSTACK_SYS_CLASS_NET:-/sys/class/net}/$SOCKETCAN_INTERFACE" ] || {
            echo "SocketCAN interface not detected: $SOCKETCAN_INTERFACE" >&2
            exit 1
        }
    fi
fi
if [ "$AIS_ENABLE" = true ]; then
    [ -e "$AIS_DEVICE" ] || { echo "AIS device not detected: $AIS_DEVICE" >&2; exit 1; }
fi
if [ "$VESSELSTACK_FIREWALL_ENABLE" = true ]; then
    for firewall_command in /usr/sbin/iptables /usr/sbin/ip6tables; do
        [ -x "$firewall_command" ] || { echo "Missing firewall command: $firewall_command" >&2; exit 1; }
    done
    if [ -n "$VESSELSTACK_UNTRUSTED_INTERFACE" ] && ! [[ "$VESSELSTACK_UNTRUSTED_INTERFACE" =~ ^[A-Za-z0-9_.:][A-Za-z0-9_.:-]{0,14}$ ]]; then
        echo "VESSELSTACK_UNTRUSTED_INTERFACE must be a network interface name such as wlan0" >&2; exit 1
    fi
    [ -e "/sys/class/net/$VESSELSTACK_UNTRUSTED_INTERFACE" ] || {
        echo "Untrusted interface not detected: $VESSELSTACK_UNTRUSTED_INTERFACE" >&2
        exit 1
    }
fi
if [ "$SIGNALK_MODE" = existing ]; then
    # Treat an existing Signal K URL as its server root. Only simple HTTP(S)
    # authorities without userinfo, queries, or fragments are normalized; a
    # reverse-proxy prefix such as /marine/signalk remains intact.
    if [[ "$SIGNALK_URL" =~ ^(https?://[^/?#@]+)(/[^?#]*)?$ ]]; then
        signalk_authority=${BASH_REMATCH[1]}
        signalk_path=${BASH_REMATCH[2]:-}
        while [[ "$signalk_path" == */ ]]; do signalk_path=${signalk_path%/}; done
        [[ "$signalk_path" == /signalk ]] && signalk_path=
        SIGNALK_URL=$signalk_authority$signalk_path
    fi
    signalk_probe_status=''
    signalk_probe_rc=0
    signalk_probe_status=$(curl --fail --silent --output /dev/null --write-out '%{http_code}' --max-time 5 \
        "${SIGNALK_URL%/}/signalk" 2>/dev/null) || signalk_probe_rc=$?
    if [ "$signalk_probe_rc" -ne 0 ]; then
        case "$signalk_probe_status" in
            401|403)
                echo "Existing Signal K preflight failed because discovery returned HTTP $signalk_probe_status. Check authentication or access policy." >&2
                exit 1
                ;;
            [4-9][0-9][0-9])
                echo "Existing Signal K preflight failed because discovery returned HTTP $signalk_probe_status. Check the base address and Signal K path." >&2
                exit 1
                ;;
        esac
        echo "Existing Signal K preflight failed because discovery could not be reached. Check SIGNALK_URL and network access." >&2
        exit 1
    fi
fi

# Check the pinned plugin before any installed file is touched. Existing mode is
# intentionally a no-op; a plugin missing offline returns 12 (warn and continue).
if [ "$SIGNALK_VESSELTWIN_PRELOAD" = true ] && [ "$SIGNALK_MODE" != existing ] \
    && { [ "$OFFLINE" = true ] || [ "$DRY_RUN" -eq 1 ]; }; then
    preload_check_args=(--mode "$SIGNALK_MODE" --data "$VESSELSTACK_DATA" --check)
    [ "$OFFLINE" = true ] && preload_check_args+=(--offline)
    preload_check_rc=0
    python3 "$SCRIPT_DIR/scripts/preload-signalk-vesseltwin.py" "${preload_check_args[@]}" || preload_check_rc=$?
    case "$preload_check_rc" in
        0) ;;
        12) echo "WARN: the optional VesselTwin Signal K plugin is unavailable; continuing locally and retaining the preload preference for a later retry." >&2 ;;
        *) exit "$preload_check_rc" ;;
    esac
fi

# Everything that can fail for lack of a network, an image, a wheel or a supported
# upgrade path is checked here, before any installed file is touched.
if ! "$SCRIPT_DIR/scripts/migrate.sh" --check "$CONFIG_FILE" "$(<"$SCRIPT_DIR/VERSION")"; then
    echo "Preflight failed: this release cannot be installed over the current installation (see above). Nothing was changed." >&2
    exit 1
fi
# `docker compose config --no-env-resolution` (Compose 2.35 and newer) validates without reading
# `env_file` files. Older Compose has no such flag, so it is used only when `config --help` lists it.
# Without it the same template and settings are validated with VESSELSTACK_ROOT pointing at a
# temporary directory that holds an empty config/nodered.env: that file is the only thing the
# template reads from the installed tree, and it does not exist yet when Node-RED is first enabled.
# Nothing is created in the installed tree, so this is also safe for --dry-run.
compose_config_help=$(docker compose config --help 2>&1 || true)
COMPOSE_HAS_NO_ENV_RESOLUTION=false
[[ "$compose_config_help" != *--no-env-resolution* ]] || COMPOSE_HAS_NO_ENV_RESOLUTION=true
compose_template() {
    local -a version_env=()
    local version_key
    for version_key in "${COMPONENT_VERSION_KEYS[@]}"; do version_env+=("$version_key=${!version_key}"); done
    [ -z "${COMPOSE_STUB_ROOT:-}" ] || version_env+=("VESSELSTACK_ROOT=$COMPOSE_STUB_ROOT")
    env "${version_env[@]}" \
        docker compose "${COMPOSE_PROFILES[@]}" --env-file "$CONFIG_FILE" \
        "${TEMPLATE_COMPOSE_FILES[@]}" "$@"
}
# Runs `config` once with the options given, keeps its stderr and prints it when the command fails:
# the reason is never thrown away and no different command is run to find it. stdout is printed on
# success only. Temporary files are removed before returning.
compose_template_config() {
    local err stub='' status=0 out
    local -a flags=()
    err=$(mktemp "${TMPDIR:-/tmp}/vesselstack-compose-config.XXXXXX") || return 1
    if [ "$COMPOSE_HAS_NO_ENV_RESOLUTION" = true ]; then
        flags=(--no-env-resolution)
    else
        stub=$(mktemp -d "${TMPDIR:-/tmp}/vesselstack-compose-check.XXXXXX") || { rm -f -- "$err"; return 1; }
        install -d "$stub/config"
        : > "$stub/config/nodered.env"
    fi
    out=$(COMPOSE_STUB_ROOT=$stub compose_template config "${flags[@]}" "$@" 2>"$err") || status=$?
    if [ "$status" -ne 0 ]; then
        {
            echo "Compose template validation failed for this configuration (docker compose config $* exited $status):"
            if [ -s "$err" ]; then sed 's/^/  /' "$err"; else echo "  Docker Compose printed no message."; fi
        } >&2
    fi
    rm -rf -- "$err" "$stub"
    [ "$status" -ne 0 ] || [ -z "$out" ] || printf '%s\n' "$out"
    return "$status"
}
compose_template_config --quiet >/dev/null || {
    echo "Nothing was changed." >&2
    exit 1
}
# Python packages are only ever installed from the hash-pinned lock shipped in the
# release (pip --require-hashes, wheels only), online and offline.
PIP_LOCK="$SOURCE_ROOT/boat-chat/requirements.lock"
[ -s "$PIP_LOCK" ] || {
    echo "Missing $PIP_LOCK: the hash-pinned requirements lock must ship with the release (maintainers: scripts/update-requirements-lock.sh). Nothing was changed." >&2
    exit 1
}
if [ "$OFFLINE" = true ] && [ "$DISPLAYS_ENABLE" = true ] \
    && [ ! -x "$VESSELSTACK_ROOT/displays/.venv/bin/python" ]; then
    echo "Offline install: the displays bridge dependencies (displays/requirements.txt) are not part of the offline bundle yet. Install them once while online (run the installer without --offline), or set DISPLAYS_ENABLE=false. Nothing was changed." >&2
    exit 1
fi
gateway_builder='golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59'
if [ "$OFFLINE" = true ]; then
    [ -n "$(find "$VESSELSTACK_WHEELHOUSE" -maxdepth 1 -name '*.whl' -print -quit 2>/dev/null)" ] || {
        echo "Offline install: no Python wheels found in VESSELSTACK_WHEELHOUSE=$VESSELSTACK_WHEELHOUSE" >&2
        echo "Build the bundle on a connected machine with scripts/prepare-offline-bundle.sh and copy it here." >&2
        exit 1
    }
    # The wheelhouse must be <bundle>/wheelhouse of a bundle that verifies against this
    # release (manifest, lock hash, wheel hashes, no unlisted files; root-owned when
    # running as root). pip then reads exactly the verified directory.
    VESSELSTACK_WHEELHOUSE=$(readlink -f -- "$VESSELSTACK_WHEELHOUSE")
    [ "$(basename -- "$VESSELSTACK_WHEELHOUSE")" = wheelhouse ] || {
        echo "Offline install: VESSELSTACK_WHEELHOUSE must be the wheelhouse/ directory of an offline bundle" >&2
        exit 1
    }
    "$SCRIPT_DIR/scripts/prepare-offline-bundle.sh" --verify "$(dirname -- "$VESSELSTACK_WHEELHOUSE")" >/dev/null || {
        echo "Offline install: the offline bundle did not verify; refusing to install from it. Nothing was changed." >&2
        exit 1
    }
    # A failing `config --images` must stop the install with its own message, not yield an empty list.
    required_images_text=$(compose_template_config --images) || {
        echo "Offline install: the list of required container images could not be read. Nothing was changed." >&2
        exit 1
    }
    mapfile -t required_images < <(printf '%s\n' "$required_images_text" | sort -u)
    if [ "${#required_images[@]}" -eq 0 ] || [ -z "${required_images[0]}" ]; then
        echo "Offline install: Docker Compose listed no container images for this configuration. Nothing was changed." >&2
        exit 1
    fi
    missing_images=()
    offline_homepage_config_id=''
    offline_homepage_default=$(python3 -I "$SCRIPT_DIR/common/component_versions.py" --default homepage) || {
        echo "Offline install: could not determine the canonical Homepage release pin." >&2
        exit 1
    }
    offline_homepage_image="ghcr.io/gethomepage/homepage:$offline_homepage_default"
    for image in "${required_images[@]}"; do
        if docker image inspect "$image" >/dev/null 2>&1; then
            continue
        fi
        if [ "$image" = "$offline_homepage_image" ]; then
            offline_homepage_config_id=$(python3 -I -B "$SCRIPT_DIR/scripts/lib/resolve-offline-image.py" "$image" 2>/dev/null) || offline_homepage_config_id=''
            if [[ "$offline_homepage_config_id" =~ ^sha256:[a-f0-9]{64}$ ]]; then
                continue
            fi
        fi
        missing_images+=("$image")
    done
    if [ "${#missing_images[@]}" -gt 0 ]; then
        {
            echo "Offline install: these container images are not present locally:"
            printf '  %s\n' "${missing_images[@]}"
            echo "Load them from the offline bundle first, for example:"
            echo "  sudo scripts/prepare-offline-bundle.sh --load /path/to/offline-bundle"
            echo "(or: docker load -i <bundle>/images/<name>.tar for each image)"
        } >&2
        # Rendering configuration does not need images; starting services does.
        if [ "$START" -eq 1 ]; then exit 1; fi
        echo "WARNING: load the images before running with --start or starting services." >&2
    fi
    if [ "$SECURE_APP_ACCESS" = true ]; then
        offline_gateway_builder_resolved=''
        if ! docker image inspect "$gateway_builder" >/dev/null 2>&1; then
            offline_gateway_builder_resolved=$(python3 -I -B "$SCRIPT_DIR/scripts/lib/resolve-offline-image.py" "$gateway_builder" 2>/dev/null) || {
                echo "Offline install: secure app access requires the verified gateway builder from the bundle (build it with --with-gateway)." >&2
                exit 1
            }
            [[ "$offline_gateway_builder_resolved" =~ ^sha256:[a-f0-9]{64}$ ]] || {
                echo "Offline install: the verified gateway builder image ID is invalid." >&2
                exit 1
            }
            gateway_builder=$offline_gateway_builder_resolved
        fi
    fi
fi
# Environment-file values. One predicate decides what cannot be written safely so
# the preflight below and env_line can never disagree.
# env-line-begin
vesselstack_env_keys() {
    cat <<'EOF'
BOAT_NAME
BOAT_TYPE
BOAT_MMSI
BOAT_CALLSIGN
BOAT_LOA_M
BOAT_BEAM_M
BOAT_TIMEZONE
BOAT_UNITS
VESSELSTACK_USER
VESSELSTACK_UID
VESSELSTACK_GID
VESSELSTACK_ROOT
VESSELSTACK_DATA
VESSELSTACK_BACKUP
SIGNALK_MODE
SIGNALK_VERSION
NODERED_VERSION
HOMEASSISTANT_VERSION
INFLUXDB_VERSION
GRAFANA_VERSION
PROMETHEUS_VERSION
NODE_EXPORTER_VERSION
MOSQUITTO_VERSION
HOMEPAGE_VERSION
SIGNALK_URL
SIGNALK_VESSELTWIN_PRELOAD
SIGNALK_DATAPATH_AUTOCONFIG
SOCKETCAN_ENABLE
SIGNALK_MARINE_BUNDLE
SOCKETCAN_INTERFACE
SOCKETCAN_BITRATE
VESSELSTACK_CAN_CREATE_VCAN
AIS_ENABLE
AIS_IMAGE
AIS_DEVICE
AIS_CATCHER_ARGS
AIS_WEB_PORT
AIS_TCP_PORT
VESSELSTACK_DISABLED_COMPONENTS
VESSELSTACK_UNTRUSTED_INTERFACE
VESSELSTACK_FIREWALL_ENABLE
VESSELSTACK_FIREWALL_STRICT
VESSELSTACK_FIREWALL_ALLOW_TCP
VESSELSTACK_FIREWALL_ALLOW_UDP
CONTROL_PANEL_HOST
CONTROL_PANEL_PORT
VESSELSTACK_ACCESS_MODE
TELEGRAM_ENABLE
ALERTS_ENABLE
REMOTE_ACCESS
REMOTE_PANEL_SERVE
SECURE_APP_ACCESS
SECURE_APP_PREFIX
SECURE_APP_BIND
ALERT_TELEGRAM_CHAT_IDS
ALERT_BATTERY_LOW_V
ALERT_BILGE_ENTITY
ALERT_SHORE_POWER_ENTITY
ALERT_HEARTBEAT_URL
ALERT_REPEAT_MINUTES
ALERT_STALE_DATA_MINUTES
TELEMETRY_INDEXER_ENABLE
NODE_EXPORTER_ENABLE
NODERED_ENABLE
NODERED_PORT
NODERED_BIND_ADDRESS
NODERED_ADMIN_PASSWORD
NODERED_ADMIN_PASSWORD_HASH
NODERED_DASHBOARD_PASSWORD
NODERED_DASHBOARD_PASSWORD_HASH
NODERED_CREDENTIAL_SECRET
AGENT_WRITE_ENABLE
AGENT_WRITE_LIMITED_LOADS
DISPLAYS_ENABLE
DISPLAYS_BRIDGE_MQTT_USERNAME
DISPLAYS_SIGNALK_TOKEN
SIGNALK_READ_TOKEN
DISPLAYS_HA_TOKEN
HOME_ASSISTANT_URL
HOME_ASSISTANT_TOKEN
INFLUXDB_URL
INFLUXDB_PORT
INFLUXDB_CONTAINER_NAME
INFLUXDB_ORG
INFLUXDB_USERNAME
INFLUXDB_RAW_BUCKET
INFLUXDB_HISTORY_BUCKET
INFLUXDB_HOME_ASSISTANT_BUCKET
INFLUXDB_AIS_BUCKET
INFLUXDB_RAW_RETENTION
INFLUXDB_PASSWORD
INFLUXDB_TOKEN
INFLUXDB_READ_TOKEN
GRAFANA_ADMIN_PASSWORD
GRAFANA_PORT
HOMEPAGE_PORT
HOMEPAGE_THEME
HOMEPAGE_COLUMNS
HOMEPAGE_HEADING
HOMEPAGE_CLOCK
HOMEPAGE_ALLOWED_HOSTS
HOMEPAGE_ALLOWED_HOSTS_EXTRA
PROMETHEUS_PORT
PROMETHEUS_RETENTION
MQTT_USERNAME
MQTT_PASSWORD
MQTT_PORT
MQTT_BIND_ADDRESS
MQTT_TLS_ENABLE
MQTT_TLS_PORT
MQTT_TLS_BIND_ADDRESS
MQTT_TLS_EXTRA_NAMES
VESSELSTACK_DATA_BIND_ADDRESS
VESSELSTACK_WEB_BIND_ADDRESS
HOMEASSISTANT_BIND_ADDRESS
HOMEASSISTANT_BLUETOOTH
HOMEASSISTANT_INFLUXDB
HOMEASSISTANT_WYZE
HOMEASSISTANT_BLUETOOTH_RECOVERY
SIGNALK_BLUETOOTH
VESSELSTACK_WATCHDOG
VESSELSTACK_RESTORE_AT_BOOT
VESSELSTACK_RESTORE_TIMEOUT
VESSELSTACK_JOURNAL_MAX_USE
VESSELSTACK_BACKUP_SCHEDULE
VESSELSTACK_BACKUP_TIME
VESSELSTACK_BACKUP_KEEP
VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK
EOF
}
# Keys written to boat-chat.env and control-panel.env beyond the list above.
extra_env_keys() {
    printf '%s\n' BOAT_CHAT_PROVIDER BOAT_CHAT_HOST BOAT_CHAT_PORT \
        BOAT_CHAT_SETTINGS_TOKEN BOAT_CHAT_ACCESS_TOKEN CONTROL_PANEL_TOKEN \
        CONTROL_PANEL_PASSPHRASE_HASH BOAT_CHAT_PASSPHRASE_HASH
}
# env_value_problem VALUE: prints the reason and returns 0 when VALUE cannot be
# written. Compose cannot parse the '\'' idiom, so a value with a single quote is
# double-quoted, which is only portable when it has no \ " $ or backtick.
env_value_problem() {
    local value=$1
    case $value in
        *$'\n'*|*$'\r'*) echo "a multi-line value"; return 0 ;;
    esac
    if [[ $value == *\'* && $value == *[\\\"\$\`]* ]]; then
        echo "a single quote combined with a backslash, double quote, dollar sign or backtick"
        return 0
    fi
    return 1
}
# env_line KEY VALUE: one env-file line that bash (`source`), systemd
# EnvironmentFile, Python shlex and Docker Compose all read back identically.
# Plain values stay bare; others are POSIX single-quoted; a value with a single
# quote is double-quoted (see env_value_problem for what is refused).
env_line() {
    local key=$1 value=$2 reason
    if reason=$(env_value_problem "$value"); then
        echo "Refusing value for $key: $reason" >&2
        exit 1
    fi
    if [ -n "$value" ] && [[ $value =~ ^[A-Za-z0-9_@%+=:,./-]+$ ]]; then
        printf '%s=%s\n' "$key" "$value"
    elif [[ $value != *\'* ]]; then
        printf "%s='%s'\n" "$key" "$value"
    else
        printf '%s="%s"\n' "$key" "$value"
    fi
}
# env-line-end

# --- Interactive fixes -------------------------------------------------------
# These run in the validation block, before the root check, the plugin staging and any
# trap, so a Cancel (or a fix that cannot be applied safely) changes nothing else.

# config_key_is_secret KEY: generated or preserved secrets. Replacing one here would
# desynchronise a running service (see preserve_secret), so it is never offered. Secrets
# the user supplies (ALERT_HEARTBEAT_URL, a capability URL) are listed too: they are not
# generated, but a fix must never print or auto-replace them.
config_key_is_secret() {
    case $1 in
        INFLUXDB_PASSWORD|INFLUXDB_TOKEN|INFLUXDB_READ_TOKEN|GRAFANA_ADMIN_PASSWORD|MQTT_PASSWORD|\
        NODERED_ADMIN_PASSWORD|NODERED_ADMIN_PASSWORD_HASH|NODERED_DASHBOARD_PASSWORD|NODERED_DASHBOARD_PASSWORD_HASH|NODERED_CREDENTIAL_SECRET|\
        BOAT_CHAT_SETTINGS_TOKEN|BOAT_CHAT_ACCESS_TOKEN|CONTROL_PANEL_TOKEN|\
        CONTROL_PANEL_PASSPHRASE_HASH|BOAT_CHAT_PASSPHRASE_HASH|ALERT_HEARTBEAT_URL) return 0 ;;
    esac
    return 1
}

# config_env_snapshot FILE KEY: in a clean subshell, loads FILE with the safe parser (nothing in
# it is executed) and prints the declared state of every known setting except KEY (so a fix is
# checked against all the others).
config_env_snapshot() {
    local file=$1 skip=$2 key keys
    keys=$(vesselstack_env_keys; extra_env_keys) || return 1
    (
        set +eu
        while IFS= read -r key; do unset "$key"; done <<< "$keys"
        load_env_file "$file" >/dev/null 2>&1 || exit 3
        while IFS= read -r key; do
            [ "$key" = "$skip" ] && continue
            declare -p "$key" 2>/dev/null || echo "unset $key"
        done <<< "$keys"
    )
}

# root_controlled_chain PATH: every existing component from PATH up to / is root-owned and not
# group- or world-writable, so no other user can swap the file this installer is about to edit.
root_controlled_chain() {
    local resolved uid mode
    resolved=$(realpath -m -- "$1") || return 1
    while :; do
        if [ -e "$resolved" ]; then
            read -r uid mode < <(stat -c '%u %a' -- "$resolved") || return 1
            if [ "$uid" != 0 ] || [ $((0$mode & 0022)) -ne 0 ]; then return 1; fi
        fi
        [ "$resolved" != / ] || return 0
        resolved=$(dirname -- "$resolved")
    done
}

# config_fix_key FILE KEY VALUE: sets KEY=VALUE in FILE (an env file this installer reads),
# keeping a root-only copy, and restarts this installer with the original arguments.
# Refuses (returns 1, FILE untouched) unless the result provably reads back the same for
# every other setting and gives KEY exactly VALUE.
config_fix_key() {
    local file=$1 key=$2 value=$3 line stamp copy tmp n=1 got round restart_env
    round=${VESSELSTACK_REMEDIATION_ROUND:-0}
    [[ $round =~ ^[0-9]+$ ]] || round=0
    if [ "$round" -ge 3 ]; then
        echo "Too many fixes in one run. Nothing more was changed; run the installer again." >&2
        return 1
    fi
    if [ -L "$file" ] || [ ! -f "$file" ]; then
        echo "Not changing $file: it is not a regular file (or is a symbolic link)." >&2
        return 1
    fi
    if [ "$(id -u)" -eq 0 ] && [ "$(stat -c '%u' "$file")" != 0 ]; then
        echo "Not changing $file: it is not owned by root." >&2
        return 1
    fi
    if [ "$(id -u)" -eq 0 ] && ! root_controlled_chain "$(dirname -- "$file")"; then
        echo "Not changing $file: its folder (or a parent folder) is not root-owned, or can be changed by other users." >&2
        return 1
    fi
    if env_value_problem "$value" >/dev/null || [[ $value =~ [[:cntrl:]] ]]; then
        echo "Not changing $file: that value cannot be written safely." >&2
        return 1
    fi
    line=$(env_line "$key" "$value")
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    copy="$file.before-fix-$stamp"
    while [ -e "$copy" ]; do n=$((n + 1)); copy="$file.before-fix-$stamp.$n"; done
    tmp=$(mktemp "$(dirname "$file")/.$(basename "$file").fix.XXXXXX") || {
        echo "Not changing $file: its folder is not writable." >&2
        return 1
    }
    if ! FIX_KEY=$key FIX_LINE=$line awk '
        BEGIN { key = ENVIRON["FIX_KEY"]; line = ENVIRON["FIX_LINE"]; done = 0 }
        index($0, key "=") == 1 || index($0, "export " key "=") == 1 {
            if (!done) { print line; done = 1 }
            next
        }
        { print }
        END { if (!done) print line }' "$file" > "$tmp" \
        || ! python3 -I "$SCRIPT_DIR/common/env_file.py" check "$tmp" >/dev/null 2>&1 \
        || [ "$(config_env_snapshot "$file" "$key"; echo x)" != "$(config_env_snapshot "$tmp" "$key"; echo x)" ]; then
        rm -f -- "$tmp"
        echo "Not changing $file: the edit could not be verified. Edit $key in it by hand." >&2
        return 1
    fi
    got=$(
        set +eu
        load_env_file "$tmp" >/dev/null 2>&1 || exit 3
        printf '%s' "${!key}"
        echo x
    ) || got=
    if [ "$got" != "${value}x" ]; then
        rm -f -- "$tmp"
        echo "Not changing $file: the edit could not be verified. Edit $key in it by hand." >&2
        return 1
    fi
    if [ "$(id -u)" -eq 0 ]; then
        if ! install -m 0600 -o 0 -g 0 "$file" "$copy" || ! chown --reference="$file" "$tmp"; then
            rm -f -- "$tmp" "$copy"
            echo "Not changing $file: could not keep a copy." >&2
            return 1
        fi
    else
        install -m 0600 "$file" "$copy" \
            || { rm -f -- "$tmp"; echo "Not changing $file: could not keep a copy." >&2; return 1; }
    fi
    chmod --reference="$file" "$tmp"
    mv -f -- "$tmp" "$file"
    echo "Changed $key in $file (previous copy: $copy). The copy is safe to delete once the install works." >&2
    # The answers descriptor (if any) is handed on so scripted answers continue where they were.
    restart_env=(VESSELSTACK_REMEDIATION_ROUND=$((round + 1)))
    if [ -n "$VS_PROMPT_FD" ]; then restart_env+=(VS_PROMPT_FD="$VS_PROMPT_FD"); fi
    exec env "${restart_env[@]}" "${BASH:-bash}" "$SCRIPT_DIR/install.sh" ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"}
}

# BOAT_UNITS other than us_customary, metric or the nautical mapping (flagged above).
fix_boat_units() {
    local choice new
    {
        echo "BOAT_UNITS in $CONFIG_FILE is \"$(vs_printable "$BOAT_UNITS_INPUT")\", which is not supported."
        echo "  [1] US customary (feet, °F, psi, US gallons)"
        echo "  [2] Metric (metres, °C, kPa, litres)"
        echo "  [c] Cancel (nothing is changed)"
    } >&2
    vs_prompt_choice choice "1 2"
    case $choice in
        1) new=us_customary ;;
        2) new=metric ;;
        *) echo "Unexpected answer; nothing was changed." >&2; exit 1 ;;
    esac
    config_fix_key "$CONFIG_FILE" BOAT_UNITS "$new" || {
        echo "Edit it by hand instead: sudo sed -i 's/^BOAT_UNITS=.*/BOAT_UNITS=$new/' $CONFIG_FILE" >&2
        exit 1
    }
}

# fix_unsafe_value KEY REASON: asks for a replacement for a setting that cannot be written
# safely. Values typed for secrets are hidden and never echoed or logged.
fix_unsafe_value() {
    local key=$1 reason=$2 choice new mode=
    {
        echo "$key in $CONFIG_FILE cannot be written safely ($reason)."
        echo "  [1] Enter a new value for $key"
        echo "  [c] Cancel (nothing is changed)"
    } >&2
    vs_prompt_choice choice "1"
    if vs_is_secret_key "$key"; then mode=secret; fi
    while :; do
        vs_prompt_input new "$mode"
        if reason=$(env_value_problem "$new"); then
            echo "That value still cannot be written safely ($reason). Try another." >&2
        elif [[ $new =~ [[:cntrl:]] ]]; then
            echo "That value still cannot be written safely (control characters). Try another." >&2
        else
            break
        fi
    done
    config_fix_key "$CONFIG_FILE" "$key" "$new" || {
        echo "Edit $key in $CONFIG_FILE by hand, then run again. Nothing was changed." >&2
        exit 1
    }
}

if [ "$FIX_BOAT_UNITS" -eq 1 ]; then fix_boat_units; fi
if [ -n "$FIX_TOKEN_KEY" ]; then
    fix_unsafe_value "$FIX_TOKEN_KEY" "line breaks or control characters"
fi

# Env files are written to a 0600 temp file beside the target and renamed into
# place only when every line was written, so a failure never leaves a truncated file.
ENV_TEMPS=()
new_env_temp() {
    NEW_ENV_TEMP=$(mktemp "$VESSELSTACK_ROOT/config/.$1.XXXXXX")
    ENV_TEMPS+=("$NEW_ENV_TEMP")
}
cleanup_env_temps() {
    [ "${#ENV_TEMPS[@]}" -eq 0 ] || rm -f -- "${ENV_TEMPS[@]}"
    return 0
}

# Read-only check of every value that will reach vesselstack.env, boat-chat.env
# and control-panel.env, run before anything is changed and before the dry run
# exits. Reports KEY names and reasons only, never values.
env_values_preflight() {
    local key keys bad=0 hard=0 fixable='' fix_reason='' reason secrets=0 report=''
    keys=$(vesselstack_env_keys; extra_env_keys) || { echo "Could not build the list of settings to check" >&2; exit 1; }
    while IFS= read -r key; do
        if reason=$(env_value_problem "${!key:-}"); then
            report+="  $key: $reason"$'\n'
            bad=1
            if config_key_is_secret "$key"; then
                secrets=1; hard=1
            elif config_key_assigned "$key"; then
                if [ -z "$fixable" ]; then fixable=$key; fix_reason=$reason; fi
            else
                hard=1
            fi
        fi
    done <<< "$keys"
    if reason=$(env_value_problem "$(<"$SCRIPT_DIR/VERSION")"); then
        report+="  VERSION: $reason"$'\n'
        bad=1; hard=1
    fi
    if [ "$bad" -ne 0 ]; then
        # Only settings this file itself assigns, and that are not generated or preserved
        # secrets, can be fixed here; one per round (the installer restarts after each fix).
        if [ "$hard" -eq 0 ] && [ -n "$fixable" ] && vs_prompt_open; then
            fix_unsafe_value "$fixable" "$fix_reason"
        fi
        printf '%s' "$report" >&2
        echo "Refusing to continue: the settings above cannot be written safely to the environment files." >&2
        if [ "$secrets" -eq 1 ]; then
            echo "A password or token that a running service already uses must be changed in that service first (replacing it here alone would lock the service out); then edit it in $CONFIG_FILE." >&2
        fi
        echo "To fix: edit them in $CONFIG_FILE (values cannot combine a single quote with a backslash, double quote, dollar sign or backtick, and cannot span lines), then run again. Nothing was changed. See docs/REFERENCE.md, \"4. Configure the vessel\"." >&2
        exit 1
    fi
}
generate_secret() {
    local current=$1
    if [ -z "$current" ] || [ "$current" = GENERATE ]; then
        openssl rand -hex 32
    else
        printf '%s' "$current"
    fi
}

# Preserve EVERY generated secret across re-renders. When the input config says
# GENERATE (or leaves a secret empty, e.g. a fresh copy of the example file used
# to upgrade an installed system) the value already installed wins. InfluxDB and
# Grafana only read their initial credentials on first start and Mosquitto's
# password file is keyed to MQTT_PASSWORD, so regenerating any of them would
# silently desynchronise the config from the running services.
installed_env="$VESSELSTACK_ROOT/config/vesselstack.env"
# An installed settings file that exists but does not parse must never read as "no values": the
# installer would generate new secrets while the existing databases keep the old ones.
if [ -e "$installed_env" ] || [ -L "$installed_env" ]; then
    if ! python3 -I "$SCRIPT_DIR/common/env_file.py" check "$installed_env" >/dev/null 2>&1; then
        echo "The installed settings file $installed_env cannot be read safely (it does not follow the settings file rules, or is unreadable)." >&2
        echo "Restore it from a backup or correct it by hand (python3 $SCRIPT_DIR/common/env_file.py check $installed_env names the line). Nothing was changed." >&2
        exit 1
    fi
fi
installed_value() {
    # Prints the installed value of $1 from the root-owned, mode-600 config, read by the safe
    # parser (nothing is executed). The file was checked above; a missing file has no values.
    local value
    [ -r "$installed_env" ] || return 0
    value=$(python3 -I "$SCRIPT_DIR/common/env_file.py" get "$installed_env" "$1" 2>/dev/null) || exit 1
    [ "$value" = GENERATE ] || printf '%s' "$value"
}
# secret_token_ok VALUE: an owner-chosen token read back from a service env file is kept when it is
# usable as written: non-empty, not GENERATE, writable by env_line, no control characters, at most 512.
secret_token_ok() {
    local value=$1
    [ -n "$value" ] && [ "$value" != GENERATE ] && [ "${#value}" -le 512 ] || return 1
    [[ $value =~ [[:cntrl:]] ]] && return 1
    env_value_problem "$value" >/dev/null && return 1
    return 0
}
# last_assignment FILE KEY: the last line of FILE that assigns KEY (`export` allowed), or nothing. A service env file
# is read one assignment at a time, so that an unrelated line the parser refuses does not hide a stored value.
last_assignment() {
    # A trailing CR (a file saved on Windows) is dropped: the parser refuses it, which would replace a kept token.
    grep -aE "^[[:space:]]*(export[[:space:]]+)?$2=" "$1" 2>/dev/null | tail -n 1 | sed 's/\r$//' || true
}
preserve_secret() {
    # $2 optionally names a fallback app env file. Those files are writable by
    # the service user: they are read by the safe parser (never executed) and a
    # value is kept only when secret_token_ok accepts it.
    local key=$1 file=${2:-} current=${!1:-GENERATE} kept=
    if [ -n "$current" ] && [ "$current" != GENERATE ]; then
        return 0
    fi
    kept=$(installed_value "$key") || exit 1
    if [ -z "$kept" ] && [ -n "$file" ] && [ -r "$file" ]; then
        kept=$(python3 -I "$SCRIPT_DIR/common/env_file.py" get <(last_assignment "$file" "$key") "$key" 2>/dev/null) || kept=
        secret_token_ok "$kept" || kept=
    fi
    if [ -n "$kept" ]; then
        printf -v "$key" '%s' "$kept"
    fi
}
preserve_secret INFLUXDB_PASSWORD
preserve_secret INFLUXDB_TOKEN
preserve_secret INFLUXDB_READ_TOKEN
preserve_secret GRAFANA_ADMIN_PASSWORD
preserve_secret MQTT_PASSWORD
preserve_secret NODERED_ADMIN_PASSWORD
preserve_secret NODERED_ADMIN_PASSWORD_HASH
preserve_secret NODERED_DASHBOARD_PASSWORD
preserve_secret NODERED_DASHBOARD_PASSWORD_HASH
preserve_secret NODERED_CREDENTIAL_SECRET
preserve_secret BOAT_CHAT_SETTINGS_TOKEN "$VESSELSTACK_ROOT/config/boat-chat.env"
preserve_secret BOAT_CHAT_ACCESS_TOKEN "$VESSELSTACK_ROOT/config/boat-chat.env"
preserve_secret CONTROL_PANEL_TOKEN "$VESSELSTACK_ROOT/config/control-panel.env"

# Data-loss guard: existing InfluxDB or Grafana data whose passwords could not be read from the
# installed settings must not be paired with newly generated ones. Stops before anything is written.
secret_data_guard() {
    local dir=$1 label=$2 key unresolved=
    shift 2
    for key in "$@"; do
        if [ -z "${!key:-}" ] || [ "${!key}" = GENERATE ]; then unresolved=1; fi
    done
    [ -n "$unresolved" ] || return 0
    [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ] || return 0
    echo "Found existing $label data in $dir, but no saved password for it (the installed settings file $installed_env is missing or empty, and $CONFIG_FILE asks for GENERATE)." >&2
    echo "Generating new passwords would lock you out of the existing database. Restore the previous vesselstack.env from a backup, or put the known passwords in $CONFIG_FILE, or move $dir aside for a truly fresh install. Nothing was changed." >&2
    exit 1
}
secret_data_guard "${VESSELSTACK_DATA:-}/influxdb" InfluxDB INFLUXDB_PASSWORD INFLUXDB_TOKEN
secret_data_guard "${VESSELSTACK_DATA:-}/grafana" Grafana GRAFANA_ADMIN_PASSWORD

INFLUXDB_PASSWORD=$(generate_secret "${INFLUXDB_PASSWORD:-GENERATE}")
INFLUXDB_TOKEN=$(generate_secret "${INFLUXDB_TOKEN:-GENERATE}")
# Read-only token for Grafana, Boat Chat and the alerts. It is minted once InfluxDB is up (configure-nodered.py
# read-token, below). Until then, and whenever minting fails on a first install, it stays empty: the admin token
# is never copied into it.
[ "${INFLUXDB_READ_TOKEN:-}" != GENERATE ] || INFLUXDB_READ_TOKEN=
INFLUXDB_READ_TOKEN=${INFLUXDB_READ_TOKEN:-}
GRAFANA_ADMIN_PASSWORD=$(generate_secret "${GRAFANA_ADMIN_PASSWORD:-GENERATE}")
BOAT_CHAT_SETTINGS_TOKEN=$(generate_secret "${BOAT_CHAT_SETTINGS_TOKEN:-GENERATE}")
BOAT_CHAT_ACCESS_TOKEN=$(generate_secret "${BOAT_CHAT_ACCESS_TOKEN:-GENERATE}")
CONTROL_PANEL_TOKEN=$(generate_secret "${CONTROL_PANEL_TOKEN:-GENERATE}")
MQTT_PASSWORD=$(generate_secret "${MQTT_PASSWORD:-GENERATE}")
# Node-RED secrets exist only while it is enabled; they are kept (never regenerated) once created.
# GENERATE in the input config means "make one"; a stale hash would lock the owner out, so a
# changed NODERED_ADMIN_PASSWORD is re-hashed after the dry run (see below), so rotating the
# passphrase is: edit NODERED_ADMIN_PASSWORD, rerun the installer.
[ "$NODERED_ADMIN_PASSWORD" != GENERATE ] || NODERED_ADMIN_PASSWORD=
[ "$NODERED_ADMIN_PASSWORD_HASH" != GENERATE ] || NODERED_ADMIN_PASSWORD_HASH=
[ "$NODERED_DASHBOARD_PASSWORD" != GENERATE ] || NODERED_DASHBOARD_PASSWORD=
[ "$NODERED_DASHBOARD_PASSWORD_HASH" != GENERATE ] || NODERED_DASHBOARD_PASSWORD_HASH=
[ "$NODERED_CREDENTIAL_SECRET" != GENERATE ] || NODERED_CREDENTIAL_SECRET=
if [ "$NODERED_ENABLE" = true ]; then
    [ -n "$NODERED_ADMIN_PASSWORD" ] || [ -n "$NODERED_ADMIN_PASSWORD_HASH" ] || NODERED_ADMIN_PASSWORD=$(openssl rand -hex 16)
    [ -n "$NODERED_DASHBOARD_PASSWORD" ] || [ -n "$NODERED_DASHBOARD_PASSWORD_HASH" ] || NODERED_DASHBOARD_PASSWORD=$(openssl rand -hex 16)
    [ -n "$NODERED_CREDENTIAL_SECRET" ] || NODERED_CREDENTIAL_SECRET=$(openssl rand -hex 32)
fi
for nodered_hash_key in NODERED_ADMIN_PASSWORD_HASH NODERED_DASHBOARD_PASSWORD_HASH; do
    if [ -n "${!nodered_hash_key}" ] && ! [[ "${!nodered_hash_key}" =~ ^\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}$ ]]; then
        echo "$nodered_hash_key is not a bcrypt hash (its value is not shown); remove it to have one generated" >&2
        exit 1
    fi
done
if [ "$NODERED_ENABLE" = true ]; then
    # An owner-set passphrase protects code execution on the boat computer: at least 16 characters, and the
    # editor and dashboard passphrases must differ (values are never printed).
    for nodered_pw_key in NODERED_ADMIN_PASSWORD NODERED_DASHBOARD_PASSWORD; do
        if [ -n "${!nodered_pw_key}" ] && [ "$(printf %s "${!nodered_pw_key}" | wc -m)" -lt 16 ]; then
            echo "$nodered_pw_key must be at least 16 characters (leave it as GENERATE to have one generated)" >&2
            exit 1
        fi
    done
    if [ -n "$NODERED_ADMIN_PASSWORD" ] && [ "$NODERED_ADMIN_PASSWORD" = "$NODERED_DASHBOARD_PASSWORD" ]; then
        echo "NODERED_ADMIN_PASSWORD and NODERED_DASHBOARD_PASSWORD must be different" >&2
        exit 1
    fi
fi

# Secrets are resolved (preserved or generated) before the preflight so the
# check covers the values that will actually be written; read-only, so it is
# also safe ahead of the dry run.
env_values_preflight
# Sign-in passphrases chosen in the wizard arrive as scrypt hashes (never as text). Anything else is refused
# before a single change is made; only the key name is reported.
for hash_key in CONTROL_PANEL_PASSPHRASE_HASH BOAT_CHAT_PASSPHRASE_HASH; do
    if [ -n "${!hash_key}" ] && ! python3 -I -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("vesselstack_auth", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(0 if module.valid_hash(sys.stdin.readline().rstrip("\n")) else 1)
' "$SCRIPT_DIR/common/vesselstack_auth.py" <<<"${!hash_key}"; then
        echo "Refusing to continue: $hash_key is not a valid passphrase hash (it must come from the VesselStack wizard). Nothing was changed." >&2
        exit 1
    fi
done
if [ "$SECURE_APP_ACCESS" = true ]; then
    # Check before any network or storage changes, including on dry runs.
    # shellcheck disable=SC1091
    source "$SOURCE_ROOT/scripts/lib/apps-addons.sh"
    vs_addon_check_engine
    if ! command -v nft >/dev/null; then
        echo "Install nftables for secure app access before continuing." >&2
        exit 1
    fi
    python3 -I -B - "$SOURCE_ROOT" "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA" "${CONTROL_PANEL_PASSPHRASE_HASH:+provided}" "$SECURE_APP_BIND" "$SECURE_APP_PREFIX" <<'PY_PREFLIGHT'
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from common import vesselstack_auth as auth, config_registry, env_file
root = Path(sys.argv[2])
if not sys.argv[4] and not auth.AuthStore(root/"config"/auth.STORE_NAME).passphrase_set():
    raise SystemExit("Set a Control Panel passphrase in setup before enabling secure access.")
for key, value in zip(("SECURE_APP_BIND","SECURE_APP_PREFIX"),sys.argv[5:]):
    config_registry.validate_value(key,value)
override = Path(sys.argv[3])/"boat-chat"/"boat-chat.env"
if override.is_file() and {r.key:r.value for r in env_file.load(override)}.get("BOAT_CHAT_HOST","127.0.0.1")!="127.0.0.1":
    raise SystemExit("Set the Boat Chat address to 127.0.0.1 in Boat Chat before enabling secure access.")
PY_PREFLIGHT
fi
vs_prompt_close

PLUGIN_STAGE=
if [ "$SIGNALK_VESSELTWIN_PRELOAD" = true ] && [ "$SIGNALK_MODE" != existing ] && [ "$OFFLINE" = false ] && [ "$DRY_RUN" -eq 0 ]; then
    PLUGIN_STAGE=$(mktemp -d "${TMPDIR:-/tmp}/vesselstack-signalk-plugin-stage.XXXXXX")
    chmod 0700 "$PLUGIN_STAGE"
    trap 'rm -rf -- "$PLUGIN_STAGE"; cleanup_env_temps' EXIT
    preload_prepare_rc=0
    python3 "$SCRIPT_DIR/scripts/preload-signalk-vesseltwin.py" --mode "$SIGNALK_MODE" --data "$VESSELSTACK_DATA" \
        --stage "$PLUGIN_STAGE" --prepare || preload_prepare_rc=$?
    case "$preload_prepare_rc" in
        0) ;;
        12) echo "WARN: the optional VesselTwin Signal K plugin is unavailable; continuing locally and retaining the preload preference for a later retry." >&2; rm -rf -- "$PLUGIN_STAGE"; PLUGIN_STAGE= ;;
        *) exit "$preload_prepare_rc" ;;
    esac
fi
# Everything the MQTT access sync would reject is checked here, read-only and
# before anything is changed, so a dry run (and "vesselstackctl update", which
# runs one before taking a backup) fails early instead of partway through.
# Secrets travel in the child environment only. The release's own tool and
# compose template are used because the installed copies may be older.
MOSQUITTO_COMPOSE="$SCRIPT_DIR/templates/compose.yml"
displays_preflight() {
    PYTHONDONTWRITEBYTECODE=1 \
        MQTT_USERNAME="$MQTT_USERNAME" MQTT_PASSWORD="${MQTT_PASSWORD:-}" \
        DISPLAYS_ENABLE="$DISPLAYS_ENABLE" NODERED_ENABLE="$NODERED_ENABLE" \
        DISPLAYS_BRIDGE_MQTT_USERNAME="$DISPLAYS_BRIDGE_MQTT_USERNAME" \
        DISPLAYS_HA_TOKEN="$DISPLAYS_HA_TOKEN" HOME_ASSISTANT_URL="$HOME_ASSISTANT_URL" \
        python3 "$SCRIPT_DIR/displays/displayctl.py" preflight \
        --root "$VESSELSTACK_ROOT" --compose "$MOSQUITTO_COMPOSE" "$@"
}


echo "To check a downloaded release before installing: scripts/verify-release.sh vesselstack-X.tar.gz (needs the .sig the maintainer published) or scripts/verify-release-tag.sh in a git clone."
if [ "$DRY_RUN" -eq 1 ]; then
    displays_preflight --check-image
    echo "Preflight passed"
    [ "$OFFLINE" = true ] && echo "Offline mode: Python packages from $VESSELSTACK_WHEELHOUSE, no image pulls"
    echo "Would install to $VESSELSTACK_ROOT with data in $VESSELSTACK_DATA"
    echo "SignalK mode: $SIGNALK_MODE ($SIGNALK_URL)"
    exit 0
fi

[ "$(id -u)" -eq 0 ] || { echo "Installation requires root" >&2; exit 1; }

# Host packages are only needed when one of the enabled services will use a
# local adapter. Keep an automatic setup optional on offline and headless hosts.
install_bluetooth_packages() {
    [ "$#" -gt 0 ] || return 0
    [ "$OFFLINE" = false ] && [ -z "$SYSTEM_ROOT" ] && command -v apt-get >/dev/null 2>&1 || return 1
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 \
        -o Acquire::https::Timeout=10 install -y --no-install-recommends "$@" </dev/null
}

bluetooth_unavailable() {
    local setting=$1 reason=$2
    if [ "${!setting}" = true ]; then
        echo "ERROR: $setting=true could not be applied. $reason" >&2
        return 1
    fi
    echo "WARN: $setting=auto is unavailable. $reason" >&2
}

if [ "$SECURE_APP_ACCESS" = true ]; then
    if [ ! -x /usr/bin/avahi-publish ] || [ ! -x /usr/sbin/avahi-daemon ]; then
        install_bluetooth_packages avahi-daemon avahi-utils || {
            echo "Install avahi-daemon and avahi-utils before offline setup for Secure app access." >&2
            exit 1
        }
    fi
    if ! docker image inspect "$gateway_builder" >/dev/null 2>&1; then
        if [ "$OFFLINE" = true ]; then
            echo "Secure app access requires the verified gateway builder from the offline bundle; load the bundle prepared with --with-gateway before enabling it." >&2
            exit 1
        fi
        if [ "$OFFLINE" = false ]; then
            docker pull "$gateway_builder"
        fi
    fi
fi
ha_bluetooth_ready=false
signalk_bluetooth_ready=false
if ha_bluetooth_wanted || signalk_bluetooth_wanted; then
    bluetooth_packages=()
    command -v bluetoothctl >/dev/null 2>&1 || bluetooth_packages+=(bluez)
    command -v xdg-dbus-proxy >/dev/null 2>&1 || bluetooth_packages+=(xdg-dbus-proxy)
    if [ -S "$SYSTEM_ROOT/run/dbus/system_bus_socket" ] &&
        install_bluetooth_packages "${bluetooth_packages[@]}"; then
        ha_bluetooth_wanted && ha_bluetooth_ready=true
        if signalk_bluetooth_wanted; then
            avahi_packages=()
            [ -x /usr/sbin/avahi-daemon ] || avahi_packages+=(avahi-daemon)
            if getent passwd 1000 >/dev/null && install_bluetooth_packages "${avahi_packages[@]}"; then
                signalk_bluetooth_ready=true
            else
                bluetooth_unavailable SIGNALK_BLUETOOTH "Docker Signal K's proxy needs host UID 1000 and avahi-daemon." || exit 1
            fi
        fi
    else
        bluetooth_help="Start the host system D-Bus and install bluez and xdg-dbus-proxy."
        if ha_bluetooth_wanted; then bluetooth_unavailable HOMEASSISTANT_BLUETOOTH "$bluetooth_help" || exit 1; fi
        if signalk_bluetooth_wanted; then bluetooth_unavailable SIGNALK_BLUETOOTH "$bluetooth_help" || exit 1; fi
    fi
fi

# Node-RED sign-in: bcrypt runs inside the pinned Node-RED image (the passphrase goes in on stdin,
# never on a command line). A hash that still matches the passphrase is kept, so a re-run does not
# change it; editing NODERED_ADMIN_PASSWORD and rerunning the installer rotates the passphrase.
if [ "$NODERED_ENABLE" = true ]; then
    nodered_hash_args=(hash --compose "$SCRIPT_DIR/templates/compose.yml")
    [ "$OFFLINE" != true ] || nodered_hash_args+=(--offline)
    if [ -n "$NODERED_ADMIN_PASSWORD" ]; then
        NODERED_ADMIN_PASSWORD_HASH=$(printf '%s\n%s\n' "$NODERED_ADMIN_PASSWORD" "$NODERED_ADMIN_PASSWORD_HASH" \
            | python3 "$SCRIPT_DIR/scripts/configure-nodered.py" "${nodered_hash_args[@]}") || {
            echo "Could not prepare the Node-RED sign-in (see above). Nothing else was changed." >&2
            exit 1
        }
    fi
    if [ -n "$NODERED_DASHBOARD_PASSWORD" ]; then
        NODERED_DASHBOARD_PASSWORD_HASH=$(printf '%s\n%s\n' "$NODERED_DASHBOARD_PASSWORD" "$NODERED_DASHBOARD_PASSWORD_HASH" \
            | python3 "$SCRIPT_DIR/scripts/configure-nodered.py" "${nodered_hash_args[@]}") || {
            echo "Could not prepare the Node-RED dashboard sign-in (see above). Nothing else was changed." >&2
            exit 1
        }
    fi
fi

# Remove temp files left in config/ by an earlier run that was killed between
# creating and renaming an env file. Only the exact names new_env_temp creates
# (.vesselstack.env.XXXXXX, .boat-chat.env.XXXXXX, .control-panel.env.XXXXXX with
# six alphanumeric characters) and the ones scripts/lib/access_env.py creates
# (.access-env. before the file name, then eight of a-z, 0-9 or _); nothing else is
# touched, so an owner's copy such as .vesselstack.env.original stays.
remove_stale_env_temps() {
    local dir="$VESSELSTACK_ROOT/config" name file
    [ -d "$dir" ] || return 0
    for name in vesselstack.env boat-chat.env control-panel.env; do
        for file in "$dir/.$name."?????? "$dir/.access-env.$name."????????; do
            if [ ! -f "$file" ] || [ -L "$file" ]; then continue; fi
            case "${file##*/}" in
                .access-env.*) [[ ${file##*."env".} =~ ^[abcdefghijklmnopqrstuvwxyz0123456789_]{8}$ ]] || continue ;;
                *) [[ ${file##*/."$name".} =~ ^[A-Za-z0-9]{6}$ ]] || continue ;;
            esac
            rm -f -- "$file"
        done
    done
}
remove_stale_env_temps
# Same checks as the dry run; a missing Mosquitto image is pulled now, before
# any file is changed, so an offline boat fails here with nothing touched.
displays_preflight --pull-image
install -d -m 0755 "$SYSTEMD_DIR" "$SBIN_DIR"

# Transactional ordering: the network/package-dependent step runs FIRST, into a
# staging virtualenv. Only when it succeeds is anything else rewritten, and the
# staged venv is swapped in later. A failed (or offline) run therefore changes
# nothing: no env, units, code or installed-version are touched.
# umask 022 only here: uutils install (the default coreutils on Ubuntu 26.04) creates missing parent
# directories with the umask, and under 077 a new parent would be root-only, so the service user could not
# reach its venv or data. GNU install already creates them 0755; existing directories are not changed.
(umask 022 && install -d -m 0755 "$VESSELSTACK_ROOT")
STAGING_DIR=$(mktemp -d "$VESSELSTACK_ROOT/.venv-staging.XXXXXX")
# Quiesce the telemetry sample and indexer for the whole install, not only while their code is replaced: the
# virtualenv build below takes minutes, and an indexer run of the previous release in that window reported
# the half-upgraded system as failed. The EXIT trap starts the timers again when the install fails
# or runs without --start; with --start they are started at the end, after every env file is final.
stop_telemetry_for_migration() {
    local unit
    for unit in vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer \
        vesselstack-telemetry-sample.service vesselstack-telemetry-indexer.service; do
        if systemctl show -p LoadState --value "$unit" 2>/dev/null | grep -x not-found >/dev/null; then
            continue
        fi
        local state
        state=$(systemctl show -p ActiveState --value "$unit" 2>/dev/null || true)
        systemctl stop "$unit"
        # Stopping a running oneshot marks it failed; this run was cut short here, so it did not fail.
        case "$unit:$state" in
            *.service:activating) systemctl reset-failed "$unit" >/dev/null 2>&1 || true ;;
        esac
    done
}
telemetry_sample_was_active=0
telemetry_indexer_was_active=0
if systemctl is-active --quiet vesselstack-telemetry-sample.timer; then telemetry_sample_was_active=1; fi
if systemctl is-active --quiet vesselstack-telemetry-indexer.timer; then telemetry_indexer_was_active=1; fi
# Boat Chat and Telegram are stopped for the owner data import further down; the same trap brings back
# what was running when the run fails or does not start the services.
chat_was_active=0
telegram_was_active=0
case "$(systemctl show -p ActiveState --value vesselstack-chat.service 2>/dev/null || true)" in
    active|activating|reloading) chat_was_active=1 ;;
esac
case "$(systemctl show -p ActiveState --value vesselstack-chat-telegram.service 2>/dev/null || true)" in
    active|activating|reloading) telegram_was_active=1 ;;
esac
# Recorded before anything can stop it (the ha-influx guard does), so a later failure starts it again.
agent_write_was_active=0
if systemctl is-active --quiet vesselstack-agent-write.service; then agent_write_was_active=1; fi
restore_telemetry_on_exit() {
    local rc=$?
    if ! rm -rf -- "$STAGING_DIR" ${PLUGIN_STAGE:+"$PLUGIN_STAGE"}; then
        echo "Installer staging cleanup failed" >&2
        if [ "$rc" -eq 0 ]; then rc=1; fi
    fi
    cleanup_env_temps
    if [ "$rc" -ne 0 ] && [ "${agent_write_was_active:-0}" -eq 1 ]; then
        systemctl start vesselstack-agent-write.service 2>/dev/null || true
    fi
    if [ "$rc" -ne 0 ] || [ "$START" -eq 0 ]; then
        if [ "$telemetry_sample_was_active" -eq 1 ]; then systemctl start vesselstack-telemetry-sample.timer 2>/dev/null || true; fi
        if [ "$telemetry_indexer_was_active" -eq 1 ]; then systemctl start vesselstack-telemetry-indexer.timer 2>/dev/null || true; fi
        if [ "$chat_was_active" -eq 1 ]; then systemctl start vesselstack-chat.service 2>/dev/null || true; fi
        if [ "$telegram_was_active" -eq 1 ]; then systemctl start vesselstack-chat-telegram.service 2>/dev/null || true; fi
    fi
    return "$rc"
}
trap restore_telemetry_on_exit EXIT
stop_telemetry_for_migration
# The same stop and warning as `vesselstackctl` uses: a heater the service did not see off may still be on.
agent_write_stop() {
    local store="$SYSTEM_ROOT/var/lib/vesselstack-agent-write/proposals.sqlite" status='' heaters unconfirmed
    if systemctl is-active --quiet vesselstack-agent-write.service; then
        agent_write_was_active=1
        systemctl stop vesselstack-agent-write.service
        status=$(systemctl show --property=ExecMainStatus --value vesselstack-agent-write.service 2>/dev/null) || true
    fi
    [ -e "$store" ] || [ -L "$store" ] || return 0
    if ! heaters=$(python3 -I -B "$SCRIPT_DIR/agent-write/aw_admin.py" heaters --db "$store") \
        || ! unconfirmed=$(python3 -I -B "$SCRIPT_DIR/agent-write/aw_admin.py" unconfirmed --db "$store"); then
        echo "WARNING: it is not known whether a heater is off. Check every heater, and switch it off at the breaker." >&2
        return 0
    fi
    [ -n "$heaters" ] || return 0
    case "$status" in ""|0) [ -n "$unconfirmed" ] || return 0 ;; esac
    [ -n "$unconfirmed" ] || unconfirmed=$heaters
    echo "WARNING: these heaters did not confirm off. Switch them off at the breaker (id, switch):" >&2
    printf '%s\n' "$unconfirmed" >&2
}

STAGING_VENV="$STAGING_DIR/venv"
pip_args=(install --disable-pip-version-check --only-binary=:all: --require-hashes)
if [ "$OFFLINE" = true ]; then
    pip_args+=(--no-index --find-links "$VESSELSTACK_WHEELHOUSE")
fi
if ! python3 -m venv "$STAGING_VENV" \
    || ! "$STAGING_VENV/bin/pip" "${pip_args[@]}" -r "$PIP_LOCK"; then
    echo "ERROR: could not build the Python environment$([ "$OFFLINE" = true ] && echo " from $VESSELSTACK_WHEELHOUSE" || echo " (is the network reachable, and is there a wheel in boat-chat/requirements.lock for this platform? use --offline with a prepared bundle)")." >&2
    echo "Nothing was changed on this system." >&2
    exit 1
fi

# Install-in-progress marker. config/installed-version is written before the start phase, so
# a run that dies while starting services would otherwise look finished. The marker exists from
# the first change until the run has finished; absent means finished. Plain KEY=VALUE lines,
# never sourced. A failed run leaves it behind on purpose; nothing in an EXIT/ERR trap touches it.
INSTALL_MARKER="$VESSELSTACK_ROOT/config/install-in-progress"
install_marker_begin() {
    local dir="$VESSELSTACK_ROOT/config" key value
    local from=none backup="" start=0 line
    local old_from="" old_backup="" old_start=0 have_old=0
    [ -d "$dir" ] || install -d -m 0755 "$dir"
    [ ! -L "$INSTALL_MARKER" ] || rm -f -- "$INSTALL_MARKER"
    if [ -f "$INSTALL_MARKER" ]; then
        have_old=1
        while IFS='=' read -r key value || [ -n "$key" ]; do
            case "$key" in
                from) old_from=$value ;;
                backup) old_backup=$value ;;
                start) old_start=$value ;;
            esac
        done <"$INSTALL_MARKER"
    fi
    if [ "$have_old" -eq 1 ] && [[ $old_from =~ ^([0-9]+\.[0-9]+\.[0-9]+|none)$ ]]; then
        from=$old_from
    elif [ -f "$dir/installed-version" ]; then
        line=$(head -n 1 "$dir/installed-version" 2>/dev/null) || line=
        [[ $line =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] && from=$line
    fi
    if [ "$have_old" -eq 1 ] && [[ $old_backup == /* && $old_backup != *[[:cntrl:]]* ]]; then
        backup=$old_backup
    fi
    if [ -z "$backup" ] && [[ ${VESSELSTACK_PREUPDATE_BACKUP:-} == /* && ${VESSELSTACK_PREUPDATE_BACKUP:-} != *[[:cntrl:]]* ]]; then
        backup=$VESSELSTACK_PREUPDATE_BACKUP
    fi
    if [ "$START" -eq 1 ] || { [ "$have_old" -eq 1 ] && [ "$old_start" = 1 ]; }; then start=1; fi
    {
        printf 'version=%s\n' "$(<"$SCRIPT_DIR/VERSION")"
        printf 'from=%s\n' "$from"
        printf 'started=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        printf 'start=%s\n' "$start"
        printf 'source=%s\n' "$SCRIPT_DIR"
        printf 'backup=%s\n' "$backup"
    } >"$INSTALL_MARKER.tmp"
    chmod 0644 "$INSTALL_MARKER.tmp"
    mv -f -- "$INSTALL_MARKER.tmp" "$INSTALL_MARKER"
}
# Called once at the end of a successful run. A render-only run after a failed --start run
# leaves the marker, because the services were never started.
install_marker_finish() {
    local key value marker_start=0
    if [ -f "$INSTALL_MARKER" ] && [ ! -L "$INSTALL_MARKER" ]; then
        while IFS='=' read -r key value || [ -n "$key" ]; do
            [ "$key" != start ] || marker_start=$value
        done <"$INSTALL_MARKER"
    fi
    if [ "$START" -eq 1 ] || [ "$marker_start" != 1 ]; then
        rm -f -- "$INSTALL_MARKER"
    fi
}
install_marker_begin
# A first installation, also one resumed after a failure, and never one run by a restore.
install_fresh=0
if grep -qx 'from=none' "$INSTALL_MARKER" && [ -z "${VESSELSTACK_RESTORE_ID:-}" ]; then install_fresh=1; fi
# The release this run started from and the backup taken before it, for the NMEA 2000 receipt at the end
# (n2k_receipt_step): the marker is gone by then.
install_from=none install_backup=
while IFS='=' read -r marker_key marker_value || [ -n "$marker_key" ]; do
    case "$marker_key" in
        from) install_from=$marker_value ;;
        backup) install_backup=$marker_value ;;
    esac
done <"$INSTALL_MARKER"
unset marker_key marker_value

if [ "$START" -eq 1 ]; then
    # Reconcile before managed data ownership repair or native installation can
    # touch SignalK shared state. Desired values are from validated input.
    VESSELSTACK_DESIRED_SIGNALK_MODE="$SIGNALK_MODE" \
        VESSELSTACK_DESIRED_AIS_ENABLE="$AIS_ENABLE" \
        VESSELSTACK_DESIRED_SOCKETCAN_ENABLE="$SOCKETCAN_ENABLE" \
        SYSTEM_ROOT="$SYSTEM_ROOT" "$SCRIPT_DIR/scripts/reconcile-lifecycle.sh" \
        "$VESSELSTACK_ROOT/config/vesselstack.env" apply
fi

# Only boats that opt in need the extra network download. It runs before
# anything is rendered, so an offline boat fails here with the installation
# untouched. The environment is root-owned but readable by the service user
# (see the helper for why this cannot rely on this script's umask 077).
if [ "$DISPLAYS_ENABLE" = true ]; then
    install -d -m 0755 "$VESSELSTACK_ROOT" "$VESSELSTACK_ROOT/displays"
    "$SCRIPT_DIR/scripts/install-displays-venv.sh" \
        "$VESSELSTACK_ROOT/displays/.venv" "$SCRIPT_DIR/displays/requirements.txt"
fi

# Ownership model for VESSELSTACK_DATA: the directory itself and every managed
# intermediate component is ROOT-owned and not writable by the service user, so the
# service user can never rename, replace or symlink an entry that root later
# creates, chowns or writes through (no check-then-use race). Only the leaf mount
# roots are owned by the account that must write them (InfluxDB uid 1000, Grafana
# uid 472, the service user for boat-chat and native SignalK state).
fail_data_path() {
    echo "ERROR: $1" >&2
    exit 1
}
safe_data_path() {
    # $1: path under VESSELSTACK_DATA. Every existing component must be a real
    # directory/file (never a symlink) and, except an optional leaf, root-owned and
    # not group/world-writable. Mode "leaf" lets the final component exist with any
    # owner (a service-owned mount root) but still never as a symlink.
    local path=$1 mode=${2:-strict} current=$VESSELSTACK_DATA part owner perms index=0 count
    local rest=${path#"$VESSELSTACK_DATA"}
    local -a parts
    IFS=/ read -ra parts <<<"${rest#/}"
    count=${#parts[@]}
    for part in "${parts[@]}"; do
        index=$((index + 1))
        [ -n "$part" ] || continue
        current=$current/$part
        [ -e "$current" ] || [ -L "$current" ] || return 0
        [ ! -L "$current" ] || fail_data_path "$current is a symlink inside the data directory; remove it and rerun"
        if [ "$index" -eq "$count" ] && [ "$mode" = leaf ]; then
            continue
        fi
        owner=$(stat -c %u "$current")
        perms=$(stat -c %a "$current")
        if [ "$owner" != 0 ] || [ $((8#$perms & 8#022)) -ne 0 ]; then
            fail_data_path "$current must be owned by root and not group/world-writable (found uid $owner mode $perms); fix with: chown root:root '$current' && chmod go-w '$current'"
        fi
    done
}
install -d -m 0755 "$VESSELSTACK_ROOT" "$VESSELSTACK_ROOT/config" \
    "$VESSELSTACK_ROOT/boat-chat" "$VESSELSTACK_ROOT/control-panel" \
    "$VESSELSTACK_ROOT/common" "$VESSELSTACK_ROOT/displays" "$VESSELSTACK_ROOT/ha-setup" "$VESSELSTACK_ROOT/installer"
install -d -m 0755 "$RELEASES_DIR"
install -d -m 0755 "$VESSELSTACK_ROOT/systemd"
[ ! -L "$VESSELSTACK_DATA" ] || fail_data_path "$VESSELSTACK_DATA is a symlink"
# Take the data root away from the service user FIRST (upgrades from releases where
# it was service-owned): it stays traversable by the service group but is not
# writable. Entries planted before this point are rejected by the checks below.
# umask 022: missing parents must stay traversable for the service user (see VESSELSTACK_ROOT above).
(umask 022 && install -d -m 0750 -o root -g "$VESSELSTACK_GID" "$VESSELSTACK_DATA")
for managed in influxdb grafana prometheus boat-chat signalk mosquitto; do
    safe_data_path "$VESSELSTACK_DATA/$managed" leaf
done
# Official images run their data processes as these fixed container users.
# Change only the mount root itself; never recursively rewrite existing data.
install -d -m 0750 -o 1000 -g 1000 "$VESSELSTACK_DATA/influxdb"
install -d -m 0750 -o 472 -g 0 "$VESSELSTACK_DATA/grafana"
# The signalk-server image runs SignalK as its "node" user (uid/gid 1000, config
# dir /home/node/.signalk). Without a pre-created, correctly owned source directory
# Docker creates the bind mount as root:root and SignalK exits with
# "EACCES: permission denied, open '/home/node/.signalk/package.json'".
# Native mode keeps its own service-user-owned directory (install-signalk-native.sh).
SIGNALK_CONTAINER_UID=1000
SIGNALK_CONTAINER_GID=1000
ensure_container_data_dir() {
    # $1 dir, $2 uid, $3 gid, $4 label used in messages. Creates the directory, or
    # repairs an existing wrongly-owned one only under the conservative rules below.
    local dir=$1 uid=$2 gid=$3 label=$4 want="$2:$3" have mode
    safe_data_path "$dir" leaf
    if [ ! -e "$dir" ]; then
        install -d -m 0750 -o "$uid" -g "$gid" "$dir"
        return 0
    fi
    [ -d "$dir" ] || fail_data_path "$dir exists but is not a directory"
    have=$(stat -c %u:%g "$dir")
    [ "$have" != "$want" ] || return 0
    if [ -z "$(find "$dir" -mindepth 1 -print -quit)" ]; then
        chown -h "$want" "$dir"
        echo "Repaired $label data directory ownership: $dir $have -> $want (empty directory)"
        return 0
    fi
    # Populated. The only state repaired automatically is the known one: Docker created
    # the bind-mount source as root:root. A directory owned by anyone else may still be
    # written by that owner while a root-run chown walks it (symlink and hard-link
    # swaps), so it is left untouched.
    if [ "$have" != 0:0 ]; then
        fail_data_path "$dir is not empty and is owned by $have (neither root:root nor $want); making no change. Stop whatever uses it, review the contents, then run: chown -R -h $want '$dir' and rerun"
    fi
    # Lock the top directory first (root-only, no traversal) so no other user can swap
    # entries during the walk, then refuse anything a chown could be tricked through.
    mode=$(stat -c %a "$dir")
    chmod 0700 "$dir"
    local problem=''
    if [ -n "$(find -P "$dir" -xdev -mindepth 1 -type l -print -quit)" ]; then
        problem="contains symlinks (they may be legitimate, e.g. node_modules/.bin)"
    elif [ -n "$(find -P "$dir" -xdev -mindepth 1 -type f -links +1 -print -quit)" ]; then
        problem="contains files with more than one hard link"
    elif [ -n "$(find -P "$dir" -xdev -mindepth 1 -not -type f -not -type d -print -quit)" ]; then
        problem="contains special files (devices, sockets or pipes)"
    fi
    if [ -n "$problem" ]; then
        chmod "$mode" "$dir"
        fail_data_path "$dir $problem; refusing to change ownership. Review it, then run: chown -R -h $want '$dir' and rerun"
    fi
    find -P "$dir" -xdev -mindepth 1 -exec chown -h "$want" {} +
    chown -h "$want" "$dir"
    chmod "$mode" "$dir"
    echo "Repaired $label data directory ownership: $dir $have -> $want (recursive, locked during the change; no symlinks, hard links or special files found)"
}
ensure_signalk_docker_dir() {
    ensure_container_data_dir "$VESSELSTACK_DATA/signalk" "$SIGNALK_CONTAINER_UID" "$SIGNALK_CONTAINER_GID" SignalK
}
if [ "$SIGNALK_MODE" = docker ]; then
    ensure_signalk_docker_dir
fi
# The prom/prometheus image runs as nobody (65534:65534) and keeps its TSDB in
# /prometheus. Bind-mounting it here keeps metrics across container re-creation and
# puts them inside the backed-up data directory. Created before compose up.
PROMETHEUS_CONTAINER_UID=65534
PROMETHEUS_CONTAINER_GID=65534
ensure_container_data_dir "$VESSELSTACK_DATA/prometheus" "$PROMETHEUS_CONTAINER_UID" "$PROMETHEUS_CONTAINER_GID" Prometheus
# Code and the Python virtualenv are root-owned; the service user may only write
# under the state directory inside VESSELSTACK_DATA (see systemd ReadWritePaths).
BOAT_CHAT_STATE="$VESSELSTACK_DATA/boat-chat"
install -d -m 0750 -o "$VESSELSTACK_USER" -g "$VESSELSTACK_USER" "$BOAT_CHAT_STATE"
install -d -m 0700 -o "$VESSELSTACK_USER" -g "$VESSELSTACK_USER" "$VESSELSTACK_DATA/alerts"
# The displays bridge keeps its lost-alarm latch and alarm counter here (ReadWritePaths of its unit).
install -d -m 0700 -o "$VESSELSTACK_USER" -g "$VESSELSTACK_USER" "$VESSELSTACK_DATA/displays-bridge"
# Quarantined legacy state lives OUTSIDE every service-writable tree.
QUARANTINE_ROOT="$SYSTEM_ROOT/var/lib/vesselstack/quarantine"
ensure_quarantine_root() {
    [ ! -L "$QUARANTINE_ROOT" ] || fail_data_path "$QUARANTINE_ROOT is a symlink"
    install -d -m 0700 -o root -g root "$QUARANTINE_ROOT"
    python3 -I - "$QUARANTINE_ROOT" <<'PY' || fail_data_path "$QUARANTINE_ROOT must be a root-owned directory with mode 0700 (not a symlink)"
import os
import stat
import sys

info = os.lstat(sys.argv[1])
if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
    raise SystemExit(1)
PY
}
LEGACY_QUARANTINE=
quarantine_legacy() {
    # Legacy runtime state that cannot be migrated is moved (never deleted) into a
    # root-only directory outside the code tree and outside the service-writable
    # data tree, so nothing sensitive stays readable or replaceable by the service user.
    local old=$1
    if [ -z "$LEGACY_QUARANTINE" ]; then
        ensure_quarantine_root
        LEGACY_QUARANTINE=$(mktemp -d "$QUARANTINE_ROOT/boat-chat-legacy-$(date -u +%Y%m%dT%H%M%SZ).XXXXXX")
        chmod 0700 "$LEGACY_QUARANTINE"
    fi
    mv -- "$old" "$LEGACY_QUARANTINE/"
    echo "WARNING: moved legacy $old to $LEGACY_QUARANTINE (root-only); review and merge manually, then remove it" >&2
}
# Earlier 0.4.0 builds created quarantine directories inside the data tree.
for earlier_quarantine in "$VESSELSTACK_DATA"/boat-chat-legacy-*; do
    if [ -d "$earlier_quarantine" ] && [ ! -L "$earlier_quarantine" ]; then
        ensure_quarantine_root
        mv -- "$earlier_quarantine" "$QUARANTINE_ROOT/"
        echo "WARNING: moved earlier quarantine $earlier_quarantine to $QUARANTINE_ROOT/ (it sat in a service-writable tree; treat its contents as untrusted)" >&2
    fi
done
migrate_runtime_path() {
    local name=$1 old="$VESSELSTACK_ROOT/boat-chat/$1" new="$BOAT_CHAT_STATE/$1" stage
    if [ -L "$old" ]; then
        rm -f -- "$old"
        return 0
    fi
    [ -e "$old" ] || return 0
    if [ -e "$new" ] || [ -L "$new" ]; then
        quarantine_legacy "$old"
        return 0
    fi
    # The state directory is writable by the service user, so copy and chown in a
    # root-only staging directory and publish with rename(2), which never follows a
    # symlink planted at the destination.
    stage=$(mktemp -d "$VESSELSTACK_DATA/.migrate.XXXXXX")
    cp -a -- "$old" "$stage/$name"
    chown -hR "$VESSELSTACK_USER:$VESSELSTACK_USER" "$stage/$name"
    if mv -T -- "$stage/$name" "$new" 2>/dev/null; then
        rm -rf -- "$stage" "$old"
    else
        rm -rf -- "$stage"
        quarantine_legacy "$old"
    fi
}
if [ -e "$VESSELSTACK_ROOT/boat-chat/memory" ] || [ -e "$VESSELSTACK_ROOT/boat-chat/data" ] \
    || [ -e "$VESSELSTACK_ROOT/boat-chat/boat-chat.env" ] \
    || [ -L "$VESSELSTACK_ROOT/boat-chat/memory" ] || [ -L "$VESSELSTACK_ROOT/boat-chat/data" ]; then
    # Quiesce writers so SQLite files are not copied mid-write.
    systemctl stop vesselstack-chat.service vesselstack-chat-telegram.service
    stop_telemetry_for_migration
    for runtime_name in memory data boat-chat.env; do
        migrate_runtime_path "$runtime_name"
    done
fi
# Quiesce telemetry writers before replacing application files, even when no
# legacy runtime migration is needed.
stop_telemetry_for_migration
tar -C "$SOURCE_ROOT/boat-chat" \
    --exclude=boat-chat.env --exclude=.venv --exclude=memory --exclude=data \
    --exclude='__pycache__' --exclude='*.pyc' -cf - . \
    | tar --no-same-owner -C "$VESSELSTACK_ROOT/boat-chat" -xf -
# Discard any previously service-writable virtualenv, swap in the staged one
# (built above, root-owned) and take ownership of all application code before
# root ever executes anything from it. Same filesystem, so the move is a rename;
# scripts that embedded the staging path are rewritten to the final path.
rm -rf -- "$VESSELSTACK_ROOT/boat-chat/.venv"
mv -- "$STAGING_VENV" "$VESSELSTACK_ROOT/boat-chat/.venv"
grep -rlIF -- "$STAGING_VENV" "$VESSELSTACK_ROOT/boat-chat/.venv" 2>/dev/null \
    | while IFS= read -r relocated; do
        sed -i "s|$STAGING_VENV|$VESSELSTACK_ROOT/boat-chat/.venv|g" "$relocated"
    done || true
chown -hR root:root "$VESSELSTACK_ROOT/boat-chat"
# The service user must be able to read and execute the venv but never write it.
chmod -R go-w,go+rX "$VESSELSTACK_ROOT/boat-chat"
tar -C "$SOURCE_ROOT/control-panel" --exclude='__pycache__' --exclude='*.pyc' -cf - . \
    | tar --no-same-owner -C "$VESSELSTACK_ROOT/control-panel" -xf -
# Shared stdlib-only modules (sign-in store and CLI helper). Root-owned and
# not writable by anyone else: the panel and vesselstackctl load them as root.
install -d -m 0755 "$VESSELSTACK_ROOT/common"
install -m 0644 "$SOURCE_ROOT/common/vesselstack_auth.py" "$SOURCE_ROOT/common/vesselstack_authctl.py" "$SOURCE_ROOT/common/qrcodegen.py" \
    "$SOURCE_ROOT/common/config_registry.py" "$SOURCE_ROOT/common/component_versions.py" "$SOURCE_ROOT/common/port_plan.py" "$SOURCE_ROOT/common/port_probe.py" "$SOURCE_ROOT/common/apps_plan.py" "$SOURCE_ROOT/common/apps_catalog.py" "$SOURCE_ROOT/common/gateway.py" "$SOURCE_ROOT/common/boat_profile.py" "$SOURCE_ROOT/common/boat_profile_cli.py" \
    "$SOURCE_ROOT/common/container_inventory.py" \
    "$SOURCE_ROOT/common/lifecycle_lock.py" "$SOURCE_ROOT/common/env_file.py" "$SOURCE_ROOT/common/influx_tokens.py" "$SOURCE_ROOT/common/equipment.py" "$SOURCE_ROOT/common/setting_choices.py" "$VESSELSTACK_ROOT/common/"
tar -C "$SOURCE_ROOT/displays" --exclude=.venv --exclude='__pycache__' --exclude='*.pyc' -cf - . \
    | tar --no-same-owner -C "$VESSELSTACK_ROOT/displays" -xf -
# GNU tar run as root keeps the archive's modes, which are only as readable as the
# source checkout (often 0600/0700 under umask 077). The bridge runs as the
# service user and needs read access; the tree holds no secrets and stays root-owned.
chmod -R u=rwX,go=rX "$VESSELSTACK_ROOT/displays"
# The Home Assistant starter (`vesselstackctl ha-setup`, opt-in, never run by this installer): root-owned code,
# replaced as a whole so a removed file does not linger.
rm -rf -- "$VESSELSTACK_ROOT/ha-setup"
install -d -m 0755 "$VESSELSTACK_ROOT/ha-setup"
tar -C "$SOURCE_ROOT/ha-setup" --exclude=__pycache__ --exclude="*.pyc" -cf - . \
    | tar --no-same-owner -C "$VESSELSTACK_ROOT/ha-setup" -xf -
chmod -R u=rwX,go=rX "$VESSELSTACK_ROOT/ha-setup"
# The write service (approved Home Assistant changes): root-owned code, read by its own user.
rm -rf -- "$VESSELSTACK_ROOT/agent-write"
install -d -m 0755 "$VESSELSTACK_ROOT/agent-write"
for file in "$SOURCE_ROOT"/agent-write/*.py; do
    install -m 0644 "$file" "$VESSELSTACK_ROOT/agent-write/${file##*/}"
done
# Keep a bundled, reviewed installer so the control panel can run preflight and
# apply operations without depending on a source checkout that may be removed.
if [ "$SOURCE_ROOT" != "$VESSELSTACK_ROOT/installer" ]; then
    tar -C "$SOURCE_ROOT" --exclude=.venv --exclude='__pycache__' --exclude='*.pyc' \
        -cf - install.sh VERSION vesselstack.example.env scripts systemd templates boat-chat control-panel agent-write common displays ha-setup gateway \
        | tar --no-same-owner -C "$VESSELSTACK_ROOT/installer" -xf -
    # The installer UI uses the same icon as the release package.
    install -d -m 0755 "$VESSELSTACK_ROOT/installer/brand"
    install -m 0644 "$SOURCE_ROOT/brand/icon.png" "$VESSELSTACK_ROOT/installer/brand/icon.png"
fi
# Start isolation before managed services can accept connections.
secure_signalk() {
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" bash "$VESSELSTACK_ROOT/installer/scripts/secure-signalk.sh" "$VESSELSTACK_ROOT" "$SIGNALK_MODE" "$1"
}
if [ "$SECURE_APP_ACCESS" = true ]; then
    secure_signalk on
elif [ -f "$SYSTEMD_DIR/vesselstack-secure-signalk.service" ]; then
    secure_signalk off
fi
# The source application keeps legacy defaults for compatibility. Installed
# branding is vessel-specific; the generated facts file remains authoritative.
sed -i "s/VesselStack/$BOAT_NAME/g" \
    "$VESSELSTACK_ROOT/boat-chat/static/index.html" \
    "$VESSELSTACK_ROOT/boat-chat/BOAT_CHAT_AGENT.md" \
    "$VESSELSTACK_ROOT/boat-chat/telegram_bot.py"
# Render the always-on Mosquitto ACL and hashed passwords. Secrets travel in the
# child environment only, never on a command line. The release's compose template
# names the image because the installed compose.yml is still the previous one.
sync_mqtt_access() {
    PYTHONDONTWRITEBYTECODE=1 \
        MQTT_USERNAME="$MQTT_USERNAME" MQTT_PASSWORD="$MQTT_PASSWORD" \
        DISPLAYS_ENABLE="$DISPLAYS_ENABLE" NODERED_ENABLE="$NODERED_ENABLE" \
        DISPLAYS_BRIDGE_MQTT_USERNAME="$DISPLAYS_BRIDGE_MQTT_USERNAME" \
        python3 "$VESSELSTACK_ROOT/displays/displayctl.py" sync-mqtt \
        --root "$VESSELSTACK_ROOT" --data "$VESSELSTACK_DATA" \
        --compose "$MOSQUITTO_COMPOSE"
}
# Displays are opt-in. Seed an instruments-only displays.json once (no display
# entries, so no display account is created implicitly) and never overwrite an
# existing one. It holds no secrets and must be readable by the service user.
DISPLAYS_JSON="$VESSELSTACK_ROOT/config/displays.json"
if [ "$DISPLAYS_ENABLE" = true ]; then
    if [ ! -e "$DISPLAYS_JSON" ] && [ ! -L "$DISPLAYS_JSON" ]; then
        displays_seed=$(mktemp)
        jq --arg units "$BOAT_UNITS" '
            .displays = {} |
            if $units == "metric" then
                .instruments.depth += {"convert": "none", "unit": "m"}
            else . end
        ' "$VESSELSTACK_ROOT/displays/displays.example.json" > "$displays_seed"
        install -m 0644 "$displays_seed" "$DISPLAYS_JSON"
        rm -f -- "$displays_seed"
        echo "Seeded $DISPLAYS_JSON with the example instruments and no displays"
    elif [ -f "$DISPLAYS_JSON" ] && [ ! -L "$DISPLAYS_JSON" ]; then
        chmod 0644 "$DISPLAYS_JSON"
    fi
fi
# BEGIN mqtt-tls-certs (sourced by tests/test_mqtt_tls.py; keep it bash 3.2 compatible)
# Comma-separated subjectAltName entries for the broker certificate: short host name,
# <host>.local, this device's IPv4 LAN addresses, 127.0.0.1 and MQTT_TLS_EXTRA_NAMES ($1).
mqtt_tls_san_list() {
    local host short ip entry out="" seen=","
    host=$(hostname 2>/dev/null || true)
    short=${host%%.*}
    local ips=""
    for ip in $(hostname -I 2>/dev/null || true); do
        [[ $ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] && ips="$ips $ip"
    done
    for entry in $short ${short:+$short.local} $ips 127.0.0.1 ${1//,/ }; do
        case "$seen" in *",$entry,"*) continue ;; esac
        seen="$seen$entry,"
        out="${out:+$out,}$entry"
    done
    printf '%s\n' "$out"
}
# mqtt_tls_ensure_certs CA_DIR TLS_DIR SAN_LIST
# CA_DIR keeps the per-install CA (ca.key root 0600, never mounted; ca.crt public) and is
# never regenerated while ca.key exists. TLS_DIR (root:1883 0750, inside the broker's
# config mount) receives server.key (1883:1883 0600), server.crt and a ca.crt copy (0644).
# The server certificate is reissued when missing, when its SAN list changed, when it no
# longer verifies against the CA, or when it expires within 30 days.
mqtt_tls_ensure_certs() {
    local ca_dir=$1 tls_dir=$2 sans=$3 entry alt="" n_dns=0 n_ip=0 work root_run=false
    [ "$(id -u)" -eq 0 ] && root_run=true
    [ -n "$sans" ] || return 1
    install -d -m 0755 "$ca_dir" || return 1
    install -d -m 0750 "$tls_dir" || return 1
    if [ "$root_run" = true ]; then
        chown 0:0 "$ca_dir" && chown 0:1883 "$tls_dir" || return 1
    fi
    if [ ! -s "$ca_dir/ca.key" ]; then
        (umask 077 && openssl genrsa -out "$ca_dir/ca.key" 2048) >/dev/null 2>&1 || return 1
        rm -f -- "$ca_dir/ca.crt"
    fi
    chmod 0600 "$ca_dir/ca.key" || return 1
    if [ ! -s "$ca_dir/ca.crt" ]; then
        work=$(mktemp -d "$ca_dir/.ca.XXXXXX") || return 1
        printf '%s\n' '[req]' 'distinguished_name = dn' 'prompt = no' 'x509_extensions = v3_ca' \
            '[dn]' 'CN = VesselStack MQTT CA' \
            '[v3_ca]' 'basicConstraints = critical,CA:TRUE' 'keyUsage = critical,keyCertSign,cRLSign' \
            'subjectKeyIdentifier = hash' > "$work/ca.cnf"
        if ! openssl req -x509 -new -sha256 -days 3650 -key "$ca_dir/ca.key" -config "$work/ca.cnf" \
            -out "$work/ca.crt" >/dev/null 2>&1; then
            rm -rf -- "$work"; return 1
        fi
        install -m 0644 "$work/ca.crt" "$ca_dir/ca.crt" || { rm -rf -- "$work"; return 1; }
        rm -rf -- "$work"
    fi
    if [ -s "$tls_dir/server.crt" ] && [ -s "$tls_dir/server.key" ] \
        && [ "$(cat "$ca_dir/server.san" 2>/dev/null)" = "$sans" ] \
        && openssl x509 -checkend 2592000 -noout -in "$tls_dir/server.crt" >/dev/null 2>&1 \
        && openssl verify -CAfile "$ca_dir/ca.crt" "$tls_dir/server.crt" >/dev/null 2>&1; then
        :
    else
        for entry in ${sans//,/ }; do
            if [[ $entry =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ || $entry == *:* ]]; then
                n_ip=$((n_ip + 1)); alt="${alt}IP.$n_ip = $entry"$'\n'
            else
                n_dns=$((n_dns + 1)); alt="${alt}DNS.$n_dns = $entry"$'\n'
            fi
        done
        work=$(mktemp -d "$ca_dir/.server.XXXXXX") || return 1
        printf '%s\n' '[req]' 'distinguished_name = dn' 'prompt = no' '[dn]' "CN = ${sans%%,*}" > "$work/req.cnf"
        { printf '%s\n' '[v3_srv]' 'basicConstraints = critical,CA:FALSE' \
            'keyUsage = critical,digitalSignature,keyEncipherment' 'extendedKeyUsage = serverAuth' \
            'subjectAltName = @alt_names' '[alt_names]'; printf '%s' "$alt"; } > "$work/ext.cnf"
        if ! { (umask 077 && openssl genrsa -out "$work/server.key" 2048) >/dev/null 2>&1 \
            && openssl req -new -key "$work/server.key" -config "$work/req.cnf" -out "$work/server.csr" >/dev/null 2>&1 \
            && openssl x509 -req -sha256 -days 730 -in "$work/server.csr" -CA "$ca_dir/ca.crt" \
                -CAkey "$ca_dir/ca.key" -set_serial "0x$(openssl rand -hex 15)" \
                -extfile "$work/ext.cnf" -extensions v3_srv -out "$work/server.crt" >/dev/null 2>&1 \
            && install -m 0600 "$work/server.key" "$tls_dir/server.key.new" \
            && install -m 0644 "$work/server.crt" "$tls_dir/server.crt.new"; }; then
            rm -rf -- "$work" "$tls_dir/server.key.new" "$tls_dir/server.crt.new"; return 1
        fi
        rm -rf -- "$work"
        mv -f -- "$tls_dir/server.key.new" "$tls_dir/server.key" \
            && mv -f -- "$tls_dir/server.crt.new" "$tls_dir/server.crt" || return 1
        printf '%s\n' "$sans" > "$ca_dir/server.san" || return 1
    fi
    install -m 0644 "$ca_dir/ca.crt" "$tls_dir/ca.crt" || return 1
    chmod 0600 "$tls_dir/server.key" && chmod 0644 "$tls_dir/server.crt" || return 1
    if [ "$root_run" = true ]; then
        chown 1883:1883 "$tls_dir/server.key" && chown 0:0 "$tls_dir/server.crt" "$tls_dir/ca.crt" || return 1
    fi
}
# The TLS listener appended to mosquitto.conf. There is no per_listener_settings, so the
# global allow_anonymous, password_file and acl_file also apply here. $1 is the server
# certificate hash: a reissued certificate changes the file, so the broker is recreated.
mqtt_tls_conf_block() {
    printf '%s\n' '' '# MQTT over TLS (MQTT_TLS_ENABLE=true), rendered by install.sh.' \
        "# server certificate sha256 $1" 'listener 8883' \
        'cafile /mosquitto/config/tls/ca.crt' 'certfile /mosquitto/config/tls/server.crt' \
        'keyfile /mosquitto/config/tls/server.key' 'require_certificate false' 'tls_version tlsv1.2'
}
# END mqtt-tls-certs
# Mosquitto reads its configuration from the DIRECTORY config/mosquitto (mounted
# as a directory, so a replaced file reaches the broker). Refuse a planted
# symlink before anything is written.
MOSQUITTO_CONF_DIR="$VESSELSTACK_ROOT/config/mosquitto"
MOSQUITTO_CONF="$MOSQUITTO_CONF_DIR/mosquitto.conf"
MOSQUITTO_CONF_STAMP="$VESSELSTACK_ROOT/config/.mosquitto-conf.sha256"
MQTT_TLS_CA_DIR="$VESSELSTACK_ROOT/config/mqtt-ca"
MQTT_TLS_DIR="$MOSQUITTO_CONF_DIR/tls"
if [ -L "$MOSQUITTO_CONF_DIR" ] || [ -L "$MOSQUITTO_CONF" ] || [ -L "$MQTT_TLS_DIR" ] || [ -L "$MQTT_TLS_CA_DIR" ]; then
    echo "Refusing to use $MOSQUITTO_CONF_DIR: it contains a symbolic link" >&2
    exit 1
fi
if [ -e "$MOSQUITTO_CONF_DIR" ] && [ ! -d "$MOSQUITTO_CONF_DIR" ]; then
    echo "Refusing to use $MOSQUITTO_CONF_DIR: it is not a directory" >&2
    exit 1
fi
# The auth files live in the root-owned config/mosquitto-auth directory (mounted
# read-only into the broker), so syncing is safe on every run, including
# render-only runs such as Control Panel apply. It runs BEFORE the new compose
# definition and Mosquitto configuration are installed, so a failed sync aborts
# with the previous broker configuration still in place.
sync_mqtt_access

# Start the proxy before publishing an override with a required bind mount.
if [ "$ha_bluetooth_ready" = true ] || [ "$signalk_bluetooth_ready" = true ]; then
    systemctl enable --now bluetooth.service ||
        echo "WARN: could not start bluetooth.service. Check the host adapter and run sudo systemctl enable --now bluetooth." >&2
fi

configure_bluetooth_proxy() {
    local uid=$1 setting=$2 ready_var=$3 unit="vesselstack-bluetooth@$1.service"
    local deps='' extra='' unit_tmp changed=false
    if [ "${!ready_var}" = true ]; then
        if [ "$uid" = 1000 ]; then
            # The Signal K image switches to host Avahi when it detects this bus.
            deps=avahi-daemon.service
            extra=--talk=org.freedesktop.Avahi
        fi
        unit_tmp=$(mktemp "$SYSTEMD_DIR/.vesselstack-bluetooth-$uid.XXXXXX") || return 1
        if ! sed -e "s/@BLUETOOTH_DEPENDENCIES@/$deps/g" \
            -e "s/@BLUETOOTH_EXTRA_DESTINATION@/$extra/g" \
            "$SCRIPT_DIR/systemd/vesselstack-bluetooth.service.in" > "$unit_tmp" ||
            ! chmod 0644 "$unit_tmp"; then
            rm -f -- "$unit_tmp"
            return 1
        fi
        if cmp -s "$unit_tmp" "$SYSTEMD_DIR/$unit"; then
            rm -f -- "$unit_tmp"
        else
            mv -fT -- "$unit_tmp" "$SYSTEMD_DIR/$unit" || return 1
            systemctl daemon-reload || return 1
            changed=true
        fi
        if [ "$changed" = true ] && systemctl is-active --quiet "$unit" 2>/dev/null; then
            systemctl restart "$unit" || return 1
        fi
        if systemctl enable --now "$unit" &&
            [ -S "$SYSTEM_ROOT/var/lib/vesselstack-bluetooth-$uid/system_bus_socket" ]; then
            return 0
        fi
        bluetooth_unavailable "$setting" "Check sudo journalctl -u $unit." || return 1
        printf -v "$ready_var" '%s' false
    fi
    if [ -f "$SYSTEMD_DIR/$unit" ]; then
        local -a disable=(disable)
        [ "$START" -eq 0 ] || disable+=(--now)
        systemctl "${disable[@]}" "$unit" 2>/dev/null || true
    fi
}
configure_bluetooth_proxy 0 HOMEASSISTANT_BLUETOOTH ha_bluetooth_ready || exit 1
configure_bluetooth_proxy 1000 SIGNALK_BLUETOOTH signalk_bluetooth_ready || exit 1

install -m 0644 "$SCRIPT_DIR/templates/compose.yml" "$VESSELSTACK_ROOT/compose.yml"
if [[ "${offline_homepage_config_id:-}" =~ ^sha256:[a-f0-9]{64}$ ]]; then
    # A bundle may contain the verified config ID without preserving the
    # registry's manifest-digest alias. Keep this installed compose immutable
    # and local-only; component updates explicitly refuse this fallback mode.
    python3 -I -B - "$VESSELSTACK_ROOT/compose.yml" "$offline_homepage_image" "$offline_homepage_config_id" <<'PY_OFFLINE_HOMEPAGE'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
expected = sys.argv[2]
config_id = sys.argv[3]
text = path.read_text(encoding="utf-8")
repo, default = expected.split(":", 1)
pattern = rf"(?m)^(\s*)image: {re.escape(repo)}:\$\{{HOMEPAGE_VERSION:-{re.escape(default)}\}}\s*$"
replacement = r"\1image: " + config_id + r"\n\1pull_policy: never"
text, count = re.subn(pattern, replacement, text, count=1)
if count != 1:
    raise SystemExit("offline Homepage fallback could not identify the canonical compose image")
path.write_text(text, encoding="utf-8")
PY_OFFLINE_HOMEPAGE
fi
if [ "$MQTT_TLS_ENABLE" = true ]; then
    install -m 0644 "$SCRIPT_DIR/templates/compose.mqtt-tls.yml" "$VESSELSTACK_ROOT/compose.mqtt-tls.yml"
else
    rm -f -- "$VESSELSTACK_ROOT/compose.mqtt-tls.yml"
fi
if [ "$ha_bluetooth_ready" = true ]; then
    install -m 0644 "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth.yml" "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml"
    COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml")
else
    rm -f -- "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth.yml"
fi
if [ "$ha_bluetooth_ready" = true ] && [ "$HOMEASSISTANT_BLUETOOTH_RECOVERY" = true ]; then
    install -m 0644 "$SCRIPT_DIR/templates/compose.homeassistant-bluetooth-recovery.yml" "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml"
    COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml")
else
    rm -f -- "$VESSELSTACK_ROOT/compose.homeassistant-bluetooth-recovery.yml"
fi
if [ "$signalk_bluetooth_ready" = true ]; then
    install -m 0644 "$SCRIPT_DIR/templates/compose.signalk-bluetooth.yml" "$VESSELSTACK_ROOT/compose.signalk-bluetooth.yml"
    COMPOSE_FILES+=(-f "$VESSELSTACK_ROOT/compose.signalk-bluetooth.yml")
else
    rm -f -- "$VESSELSTACK_ROOT/compose.signalk-bluetooth.yml"
fi
if [ "$NODE_EXPORTER_ENABLE" = true ]; then
    install -m 0644 "$SCRIPT_DIR/templates/prometheus-node-exporter.yml" "$VESSELSTACK_ROOT/config/prometheus.yml"
else
    install -m 0644 "$SCRIPT_DIR/templates/prometheus.yml" "$VESSELSTACK_ROOT/config/prometheus.yml"
fi
PROMETHEUS_CONF="$VESSELSTACK_ROOT/config/prometheus.yml"
PROMETHEUS_CONF_STAMP="$VESSELSTACK_ROOT/config/.prometheus-conf.sha256"
PROMETHEUS_CONF_HASH=$(sha256sum "$PROMETHEUS_CONF" | cut -d' ' -f1)
write_prometheus_stamp() {
    local tmp
    tmp=$(mktemp "${PROMETHEUS_CONF_STAMP}.tmp.XXXXXX") || return 1
    if ! printf '%s\n' "$PROMETHEUS_CONF_HASH" > "$tmp" || ! chmod 0644 "$tmp" || ! mv -f -- "$tmp" "$PROMETHEUS_CONF_STAMP"; then
        rm -f -- "$tmp"
        return 1
    fi
}
# The legacy single-file config/mosquitto.conf is deliberately left alone: a
# container created by an older release keeps bind-mounting it, also across
# reboots, until it is recreated; a downgrade finds it unchanged.
install -d -m 0755 -o 0 -g 0 "$MOSQUITTO_CONF_DIR"
if [ "$MQTT_TLS_ENABLE" = true ]; then
    mqtt_tls_sans=$(mqtt_tls_san_list "$MQTT_TLS_EXTRA_NAMES")
    mqtt_tls_ensure_certs "$MQTT_TLS_CA_DIR" "$MQTT_TLS_DIR" "$mqtt_tls_sans" || {
        echo "Could not create the MQTT TLS certificates in $MQTT_TLS_CA_DIR and $MQTT_TLS_DIR" >&2
        exit 1
    }
    mqtt_tls_conf=$(mktemp "${TMPDIR:-/tmp}/vesselstack-mosquitto-conf.XXXXXX") || exit 1
    if ! { cat "$SCRIPT_DIR/templates/mosquitto.conf" \
        && mqtt_tls_conf_block "$(sha256sum "$MQTT_TLS_DIR/server.crt" | cut -d' ' -f1)"; } > "$mqtt_tls_conf" \
        || ! install -m 0644 -o 0 -g 0 "$mqtt_tls_conf" "$MOSQUITTO_CONF"; then
        rm -f -- "$mqtt_tls_conf"
        exit 1
    fi
    rm -f -- "$mqtt_tls_conf"
    echo "MQTT over TLS: port $MQTT_TLS_PORT on $MQTT_TLS_BIND_ADDRESS; CA certificate for clients: $MQTT_TLS_CA_DIR/ca.crt"
else
    install -m 0644 -o 0 -g 0 "$SCRIPT_DIR/templates/mosquitto.conf" "$MOSQUITTO_CONF"
fi
MOSQUITTO_CONF_HASH=$(sha256sum "$MOSQUITTO_CONF" | cut -d' ' -f1)
# The bridge environment file holds the bridge MQTT password generated by the
# sync above, so it is written by displayctl (never via argv) after that sync.
if [ "$DISPLAYS_ENABLE" = true ]; then
    PYTHONDONTWRITEBYTECODE=1 \
        SIGNALK_URL="$SIGNALK_URL" MQTT_PORT="$MQTT_PORT" \
        DISPLAYS_BRIDGE_MQTT_USERNAME="$DISPLAYS_BRIDGE_MQTT_USERNAME" \
        DISPLAYS_SIGNALK_TOKEN="${DISPLAYS_SIGNALK_TOKEN:-$SIGNALK_READ_TOKEN}" BOAT_TIMEZONE="$BOAT_TIMEZONE" \
        DISPLAYS_HA_TOKEN="$DISPLAYS_HA_TOKEN" HOME_ASSISTANT_URL="$HOME_ASSISTANT_URL" \
        python3 "$VESSELSTACK_ROOT/displays/displayctl.py" bridge-env \
        --root "$VESSELSTACK_ROOT" \
        --output "$VESSELSTACK_ROOT/config/displays-bridge.env" \
        >/dev/null
else
    rm -f -- "$VESSELSTACK_ROOT/config/displays-bridge.env"
fi
install -d -m 0755 "$VESSELSTACK_ROOT/config/grafana/provisioning/datasources" \
    "$VESSELSTACK_ROOT/config/grafana/provisioning/dashboards" \
    "$VESSELSTACK_ROOT/config/grafana/dashboards"
install -m 0644 "$SCRIPT_DIR/templates/grafana/provisioning/datasources/vesselstack.yml" \
    "$VESSELSTACK_ROOT/config/grafana/provisioning/datasources/vesselstack.yml"
install -m 0644 "$SCRIPT_DIR/templates/grafana/provisioning/dashboards/vesselstack.yml" \
    "$VESSELSTACK_ROOT/config/grafana/provisioning/dashboards/vesselstack.yml"
install -m 0644 "$SCRIPT_DIR/templates/grafana/dashboards/system-health.json" \
    "$VESSELSTACK_ROOT/config/grafana/dashboards/system-health.json"
# Signal K stores SI values. Keep the labels and Flux conversions together, using
# the setup wizard and Boat Chat presets. The raw bucket name was validated above.
render_boat_overview() {
    local temp_unit oil_unit depth_unit baro_unit temp_value oil_value depth_value baro_value
    if [ "$BOAT_UNITS" = metric ]; then
        temp_unit=celsius; oil_unit='suffix: kPa'; depth_unit='suffix: m'; baro_unit='suffix: hPa'
        temp_value='float(v: r._value) - 273.15'
        oil_value='float(v: r._value) / 1000.0'
        depth_value='float(v: r._value)'
        baro_value='float(v: r._value) / 100.0'
    else
        temp_unit=fahrenheit; oil_unit='suffix: psi'; depth_unit='suffix: ft'; baro_unit='suffix: inHg'
        temp_value='(float(v: r._value) - 273.15) * 1.8 + 32.0'
        oil_value='float(v: r._value) / 6894.757293168'
        depth_value='float(v: r._value) / 0.3048'
        baro_value='float(v: r._value) / 3386.389'
    fi
    sed -e "s/__VESSELSTACK_RAW_BUCKET__/$INFLUXDB_RAW_BUCKET/g" \
        -e "s|__TEMP_UNIT__|$temp_unit|g" -e "s|__TEMP_VALUE__|$temp_value|g" \
        -e "s|__OIL_UNIT__|$oil_unit|g" -e "s|__OIL_VALUE__|$oil_value|g" \
        -e "s|__DEPTH_UNIT__|$depth_unit|g" -e "s|__DEPTH_VALUE__|$depth_value|g" \
        -e "s|__BARO_UNIT__|$baro_unit|g" -e "s|__BARO_VALUE__|$baro_value|g" \
        "$SCRIPT_DIR/templates/grafana/dashboards/boat-overview.json"
}
render_boat_overview \
    > "$VESSELSTACK_ROOT/config/grafana/dashboards/boat-overview.json"
chmod 0644 "$VESSELSTACK_ROOT/config/grafana/dashboards/boat-overview.json"
safe_data_path "$VESSELSTACK_DATA/homeassistant/blueprints/automation/vesselstack"
install -d -m 0755 "$VESSELSTACK_DATA/homeassistant/blueprints/automation/vesselstack"
for blueprint in "$SCRIPT_DIR"/templates/homeassistant/blueprints/automation/vesselstack/*.yaml; do
    install -m 0644 "$blueprint" \
        "$VESSELSTACK_DATA/homeassistant/blueprints/automation/vesselstack/$(basename "$blueprint")"
done
# HA 2026.6.4 ships a CFFI 2.0.0 backend. Its unpinned dependency installer
# would otherwise upgrade the Python half while the existing backend is loaded.
# Upstream added this pin in home-assistant/core#175907.
ha_dependencies="$VESSELSTACK_ROOT/config/homeassistant-dependencies"
[ ! -L "$ha_dependencies" ] || fail_data_path "$ha_dependencies must not be a symlink"
install -d -o root -g root -m 0755 "$ha_dependencies"
new_env_temp homeassistant-dependencies
if [ "${HOMEASSISTANT_VERSION:-2026.6.4}" = 2026.6.4 ]; then
    printf '%s\n' 'cffi==2.0.0' > "$NEW_ENV_TEMP"
fi
chmod 0644 "$NEW_ENV_TEMP"
mv -fT -- "$NEW_ENV_TEMP" "$ha_dependencies/overrides.txt"

# Make Wyze available in Add Integration. Home Assistant owns account setup.
wyze_existing_ha_container=
if [ "$HOMEASSISTANT_WYZE" = true ] && ! component_disabled homeassistant; then
    ha_config_dir="$VESSELSTACK_DATA/homeassistant"
    if [ -e "$ha_config_dir/custom_components/wyzeapi" ] || [ -L "$ha_config_dir/custom_components/wyzeapi" ]; then
        : # Preserve a previously installed component, including HACS-managed installs.
    elif [ "$OFFLINE" = true ]; then
        echo "NOTICE: Wyze needs an online install to download its Home Assistant integration."
    elif (safe_data_path "$ha_config_dir/custom_components" && python3 -I \
        "$SCRIPT_DIR/scripts/provision-ha-integrations.py" "$ha_config_dir"); then
        if [ "$START" -eq 1 ]; then
            wyze_existing_ha_container=$(compose ps -q homeassistant 2>/dev/null) || wyze_existing_ha_container=
        fi
    else
        echo "WARN: Wyze could not be preloaded. Rerun the installer online to retry." >&2
    fi
fi
# The installed copy defaults to this installation's root, so a custom
# VESSELSTACK_ROOT works without exporting it (the environment still overrides).
# Render into a temporary file beside the target and rename it into place. A running
# `vesselstackctl update` (the parent of this installer) is a bash script that bash keeps
# reading from disk; rewriting the file in place would make it continue in the NEW content
# at its old byte offset. A rename gives the file a new inode, so that process keeps reading
# its own, now unlinked, copy. The temp name is dotted and specific; leftovers from a killed
# run are removed first, and nothing else is touched. (No trap here: later traps in this
# installer replace earlier ones, so cleanup is explicit.)
vsctl_tmp="$SBIN_DIR/.vesselstackctl.new.$$"
vsctl_abort() {
    rm -f -- "$vsctl_tmp"
    echo "ERROR: could not install $SBIN_DIR/vesselstackctl; the existing file was left unchanged" >&2
    exit 1
}
rm -f -- "$SBIN_DIR"/.vesselstackctl.new.*
if [[ $VESSELSTACK_ROOT =~ ^[A-Za-z0-9_./+-]+$ ]]; then
    sed "s|^ROOT=\${VESSELSTACK_ROOT:-/opt/vesselstack}\$|ROOT=\${VESSELSTACK_ROOT:-$VESSELSTACK_ROOT}|" \
        "$SCRIPT_DIR/scripts/vesselstackctl" > "$vsctl_tmp" || vsctl_abort
else
    echo "WARN: VESSELSTACK_ROOT contains unusual characters; export VESSELSTACK_ROOT when running vesselstackctl" >&2
    cp "$SCRIPT_DIR/scripts/vesselstackctl" "$vsctl_tmp" || vsctl_abort
fi
chmod 0755 "$vsctl_tmp" || vsctl_abort
mv -f -- "$vsctl_tmp" "$SBIN_DIR/vesselstackctl" || vsctl_abort
install -m 0755 "$SCRIPT_DIR/scripts/vesselstack-firewall" "$SBIN_DIR/vesselstack-firewall"
# The update launcher and the helper it runs as root are installed root-owned and
# never executed from a source checkout. A new helper version only arrives through
# this installer (i.e. from a reviewed/verified release tree).
install -d -m 0755 -o root -g root "$LIBEXEC_PARENT" "$LIBEXEC_DIR"
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/vesselstack-update" "$SBIN_DIR/vesselstack-update"
if [ "$SCRIPT_DIR/scripts/reconcile-lifecycle.sh" != "$VESSELSTACK_ROOT/installer/scripts/reconcile-lifecycle.sh" ]; then
    install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/reconcile-lifecycle.sh" "$VESSELSTACK_ROOT/installer/scripts/reconcile-lifecycle.sh"
fi
# reconcile-lifecycle.sh sources lib/env-load.sh next to itself; the loader then finds the parser at
# $VESSELSTACK_ROOT/common/env_file.py (installed above) through the settings file's tree.
if [ "$SCRIPT_DIR/scripts/lib/env-load.sh" != "$VESSELSTACK_ROOT/installer/scripts/lib/env-load.sh" ]; then
    install -d -m 0755 -o root -g root "$VESSELSTACK_ROOT/installer/scripts/lib"
    install -m 0644 -o root -g root "$SCRIPT_DIR/scripts/lib/env-load.sh" "$VESSELSTACK_ROOT/installer/scripts/lib/env-load.sh"
fi
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/deploy-chat.py" "$LIBEXEC_DIR/deploy-chat.py"
# Strict settings loader and parser used at run time by vesselstack-update, vesselstackctl and
# vesselstack-firewall (they look for them here first). Installed in the same run as the new vesselstack-update.
install -m 0644 -o root -g root "$SCRIPT_DIR/scripts/lib/env-load.sh" "$LIBEXEC_DIR/env-load.sh"
install -m 0644 -o root -g root "$SCRIPT_DIR/common/env_file.py" "$LIBEXEC_DIR/env_file.py"
install -m 0644 -o root -g root "$SCRIPT_DIR/scripts/lib/remediate.sh" "$LIBEXEC_DIR/remediate.sh"
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/lib/record-backup-result" "$LIBEXEC_DIR/record-backup-result"
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/lib/restore_journal.py" "$LIBEXEC_DIR/restore_journal.py"
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/vesselstack-alerts.py" "$LIBEXEC_DIR/vesselstack-alerts.py"
# vesselstack-socketcan.service brings the CAN interface up through this helper, which never takes an up interface
# down. It is outside the application folder because the unit starts before a boot-time restore puts that folder back.
# Installed before configure-hardware.sh renders the unit (it refuses to render without it).
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/socketcan-link.py" "$LIBEXEC_DIR/socketcan-link.py"
# Passive NMEA 2000 delivery check: run by vesselstackctl doctor and by the opt-in alerts (docs/REFERENCE.md "NMEA 2000 delivery check").
install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/vesselstack-can-delivery.py" "$LIBEXEC_DIR/vesselstack-can-delivery.py"
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-firewall.service.in" \
    > "$SYSTEMD_DIR/vesselstack-firewall.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-firewall.service"
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-firewall-early.service.in" \
    > "$SYSTEMD_DIR/vesselstack-firewall-early.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-firewall-early.service"
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-homepage-refresh.service.in" \
    > "$SYSTEMD_DIR/vesselstack-homepage-refresh.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-homepage-refresh.service"
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-resume.service.in" \
    > "$SYSTEMD_DIR/vesselstack-resume.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-resume.service"
install -m 0644 "$SCRIPT_DIR/systemd/vesselstack-signalk.service.in" \
    "$VESSELSTACK_ROOT/systemd/vesselstack-signalk.service.in"
install -m 0644 "$SCRIPT_DIR/systemd/vesselstack-socketcan.service.in" \
    "$VESSELSTACK_ROOT/systemd/vesselstack-socketcan.service.in"

new_env_temp vesselstack.env; vs_env_tmp=$NEW_ENV_TEMP
# The key list is read in full first: a short list would write a vesselstack.env with settings missing.
env_keys_text=$(vesselstack_env_keys) || { echo "Could not build the list of settings to write" >&2; exit 1; }
while IFS= read -r key; do
    env_line "$key" "${!key:-}" >> "$vs_env_tmp"
done <<< "$env_keys_text"
# Same flush pattern as the recovery conf below: file before the rename, directory entry after it.
sync -- "$vs_env_tmp" 2>/dev/null || sync
# Recorded before the mode is: a run that stops after this rename reads "strict" next time, and the late
# strict step still has to sign the easy devices out.
if [ "$ACCESS_TO_STRICT" = 1 ]; then
    : > "$VESSELSTACK_ROOT/config/.strict-signout-pending"
    sync -- "$VESSELSTACK_ROOT/config/.strict-signout-pending" "$VESSELSTACK_ROOT/config" 2>/dev/null || sync
fi
mv -f -- "$vs_env_tmp" "$VESSELSTACK_ROOT/config/vesselstack.env"
sync -- "$VESSELSTACK_ROOT/config" 2>/dev/null || sync
# Optional Node-RED: data directory, settings.js (only when absent) and the root-only nodered.env
# (MQTT and sign-in values; the InfluxDB token is added once InfluxDB is up). Removes nodered.env when disabled.
safe_data_path "$VESSELSTACK_DATA/node-red" leaf
python3 "$SCRIPT_DIR/scripts/configure-nodered.py" render --root "$VESSELSTACK_ROOT" --data "$VESSELSTACK_DATA" \
    --env-file "$VESSELSTACK_ROOT/config/vesselstack.env" \
    --settings-template "$SCRIPT_DIR/templates/node-red/settings.js" || {
    echo "Could not prepare Node-RED (see above)." >&2
    exit 1
}
if [ ! -e "$VESSELSTACK_ROOT/config/boat-profile.json" ] && [ ! -L "$VESSELSTACK_ROOT/config/boat-profile.json" ]; then
    python3 -I "$VESSELSTACK_ROOT/common/boat_profile_cli.py" init --root "$VESSELSTACK_ROOT" >/dev/null
fi

# Tokens as installed before this run, to notice a rotation afterwards (plain text compare, never evaluated;
# the app env files are writable by the service user).
previous_env_value() {
    local line value
    line=$(last_assignment "$1" "$2")
    # printf is a shell builtin, so the value never appears on a command line.
    value=$(python3 -I "$SCRIPT_DIR/common/env_file.py" get <(printf '%s\n' "$line") "$2" 2>/dev/null) || {
        value=${line#*=}; value=${value#[\'\"]}; value=${value%[\'\"]}; }
    printf '%s' "$value"
}
PREVIOUS_CONTROL_PANEL_ALLOWED_HOSTS=$(previous_env_value "$VESSELSTACK_ROOT/config/control-panel.env" CONTROL_PANEL_ALLOWED_HOSTS)
PREVIOUS_CONTROL_PANEL_TOKEN=$(previous_env_value "$VESSELSTACK_ROOT/config/control-panel.env" CONTROL_PANEL_TOKEN)
PREVIOUS_BOAT_CHAT_ACCESS_TOKEN=$(previous_env_value "$VESSELSTACK_ROOT/config/boat-chat.env" BOAT_CHAT_ACCESS_TOKEN)
PREVIOUS_BOAT_CHAT_SETTINGS_TOKEN=$(previous_env_value "$VESSELSTACK_ROOT/config/boat-chat.env" BOAT_CHAT_SETTINGS_TOKEN)

# Retain provider credentials and optional Boat Chat settings across installer
# re-renders while replacing the integration values owned by VesselStack.
new_env_temp boat-chat.env; boat_chat_temp=$NEW_ENV_TEMP
if [ -r "$VESSELSTACK_ROOT/config/boat-chat.env" ]; then
    cp "$VESSELSTACK_ROOT/config/boat-chat.env" "$boat_chat_temp"
fi
for key in BOAT_NAME BOAT_TIMEZONE VESSELSTACK_VERSION BOAT_CHAT_SETTINGS_TOKEN BOAT_CHAT_ACCESS_TOKEN \
    TELEGRAM_ENABLE TELEMETRY_INDEXER_ENABLE BOAT_UNITS \
    SIGNALK_URL SIGNALK_READ_TOKEN HOME_ASSISTANT_URL \
    HOME_ASSISTANT_TOKEN INFLUXDB_URL INFLUXDB_ORG INFLUXDB_TOKEN \
    INFLUXDB_RAW_BUCKET INFLUXDB_HISTORY_BUCKET \
    INFLUXDB_HOME_ASSISTANT_BUCKET INFLUXDB_AIS_BUCKET \
    ALERTS_ENABLE ALERT_TELEGRAM_CHAT_IDS ALERT_BATTERY_LOW_V ALERT_BILGE_ENTITY ALERT_SHORE_POWER_ENTITY \
    ALERT_HEARTBEAT_URL ALERT_REPEAT_MINUTES ALERT_STALE_DATA_MINUTES VESSELSTACK_BACKUP_SCHEDULE \
    SIGNALK_MODE SIGNALK_DATAPATH_AUTOCONFIG SIGNALK_MARINE_BUNDLE VESSELSTACK_DISABLED_COMPONENTS SOCKETCAN_ENABLE DISPLAYS_ENABLE \
    AGENT_WRITE_ENABLE AGENT_WRITE_LIMITED_LOADS VESSELSTACK_ACCESS_MODE; do
    sed -i "/^${key}=/d" "$boat_chat_temp"
done
# The mode line also in the other spellings the apps read (`export`, spaces): a leftover one reads as unreadable,
# which would sign every device out at every install.
sed -i -E "/^[[:space:]]*(export[[:space:]]+)?VESSELSTACK_ACCESS_MODE[[:space:]]*=/d" "$boat_chat_temp"
# systemd's EnvironmentFile ignores `export KEY=` lines, so these three are read with the project's parser and written
# back as one plain line each. An address that cannot be used becomes 127.0.0.1, never the whole network.
# chat_line_value KEY LINE: prints the value of one assignment line; fails when it cannot be used.
chat_line_value() {
    local key=$1 line=${2%$'\r'} value
    # systemd accepts `KEY =value`, but not after `export`.
    if [ "$key" = BOAT_CHAT_HOST ] && [[ $line =~ ^([[:space:]]*$key)[[:space:]]+(=.*)$ ]]; then
        line=${BASH_REMATCH[1]}${BASH_REMATCH[2]}
    fi
    value=$(python3 -I "$SCRIPT_DIR/common/env_file.py" get <(printf '%s\n' "$line") "$key" 2>/dev/null) || return 1
    ! env_value_problem "$value" >/dev/null || return 1
    # An empty value keeps its meaning (the app's default).
    if [ -n "$value" ]; then
        case "$key" in
            BOAT_CHAT_HOST)
                python3 -I -c 'import ipaddress, sys; sys.exit(ipaddress.ip_address(sys.argv[1]).version != 4)' \
                    "$value" 2>/dev/null || return 1 ;;
            BOAT_CHAT_PORT)
                [[ $value =~ ^[0-9]{1,5}$ ]] && (( 10#$value >= 1 && 10#$value <= 65535 )) || return 1 ;;
        esac
    fi
    printf '%s' "$value"
}
CHAT_SHARE_ADVICE="To share it on the boat network again: sudo vesselstackctl lan dashboards (this also shares the Home page, Grafana and Home Assistant, and limits MQTT, InfluxDB and Prometheus to this computer, which could cut off a display that uses MQTT). Preview first: sudo vesselstackctl lan dashboards --dry-run"
[ -z "$(tail -c 1 "$boat_chat_temp")" ] || echo >> "$boat_chat_temp"
for key in BOAT_CHAT_PROVIDER BOAT_CHAT_HOST BOAT_CHAT_PORT; do
    key_given=${!key+x}
    [ "$key" != BOAT_CHAT_HOST ] || key_given=$BOAT_CHAT_HOST_FROM_CONFIG
    [ "$key" != BOAT_CHAT_PORT ] || key_given=$BOAT_CHAT_PORT_FROM_CONFIG
    case "$key" in
        BOAT_CHAT_PROVIDER) chat_default=local ;;
        BOAT_CHAT_HOST) chat_default=0.0.0.0 ;;
        BOAT_CHAT_PORT) chat_default=8765 ;;
    esac
    assignment="^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*="
    if [ -n "$key_given" ]; then
        chat_value=${!key}
    else
        chat_line=$(grep -aE "$assignment" "$boat_chat_temp" | tail -n 1 || true)
        chat_value=$chat_default
        if [ -n "$chat_line" ]; then
            chat_usable=1
            chat_conflict=0
            chat_value=$(chat_line_value "$key" "$chat_line") || chat_usable=0
            # The service used the last line without `export`; the last line in any spelling may say otherwise.
            if [ "$key" = BOAT_CHAT_HOST ]; then
                plain_line=$(grep -aE "^[[:space:]]*${key}[[:space:]]*=" "$boat_chat_temp" | tail -n 1 || true)
                if [ -n "$plain_line" ]; then
                    if ! plain_value=$(chat_line_value "$key" "$plain_line"); then
                        chat_usable=0
                    elif [ "$chat_usable" = 1 ] && [ "$plain_value" != "$chat_value" ]; then
                        if python3 -I -c 'import ipaddress, sys; sys.exit(not any(a and ipaddress.ip_address(a).is_loopback for a in sys.argv[1:]))' \
                            "$plain_value" "$chat_value"; then
                            chat_conflict=1
                        else
                            chat_value=$plain_value
                        fi
                    fi
                fi
            fi
            if [ "$chat_conflict" = 1 ]; then
                chat_value=127.0.0.1
                echo "WARNING: $VESSELSTACK_ROOT/config/boat-chat.env holds two different addresses for $key, so it was set to 127.0.0.1: Boat Chat now answers only on the boat computer (unless an address saved in Boat Chat's Settings page overrides this file). $CHAT_SHARE_ADVICE" >&2
            elif [ "$chat_usable" = 0 ]; then
                chat_value=$chat_default
                if [ "$key" = BOAT_CHAT_HOST ]; then
                    chat_value=127.0.0.1
                    echo "WARNING: BOAT_CHAT_HOST in $VESSELSTACK_ROOT/config/boat-chat.env is not a usable IPv4 address line, so it was set to 127.0.0.1: Boat Chat now answers only on the boat computer (unless an address saved in Boat Chat's Settings page overrides this file). $CHAT_SHARE_ADVICE" >&2
                else
                    echo "WARNING: $key in $VESSELSTACK_ROOT/config/boat-chat.env could not be used, so it was set to the default, $chat_default." >&2
                fi
            fi
        fi
    fi
    sed -i -E "/$assignment/d" "$boat_chat_temp"
    env_line "$key" "$chat_value" >> "$boat_chat_temp"
done
{
    env_line BOAT_NAME "$BOAT_NAME"
    env_line BOAT_TIMEZONE "$BOAT_TIMEZONE"
    env_line VESSELSTACK_VERSION "$(<"$SCRIPT_DIR/VERSION")"
    env_line BOAT_CHAT_SETTINGS_TOKEN "$BOAT_CHAT_SETTINGS_TOKEN"
    env_line BOAT_CHAT_ACCESS_TOKEN "$BOAT_CHAT_ACCESS_TOKEN"
    env_line TELEGRAM_ENABLE "$TELEGRAM_ENABLE"
    env_line TELEMETRY_INDEXER_ENABLE "$TELEMETRY_INDEXER_ENABLE"
    env_line BOAT_UNITS "$BOAT_UNITS"
    env_line SIGNALK_URL "$SIGNALK_URL"
    # Read-only Signal K device token (sudo vesselstackctl signalk-token request); only written when set.
    if [ -n "$SIGNALK_READ_TOKEN" ]; then env_line SIGNALK_READ_TOKEN "$SIGNALK_READ_TOKEN"; fi
    env_line HOME_ASSISTANT_URL "$HOME_ASSISTANT_URL"
    env_line HOME_ASSISTANT_TOKEN "${HOME_ASSISTANT_TOKEN:-}"
    env_line INFLUXDB_URL "$INFLUXDB_URL"
    # shellcheck disable=SC2153  # Required and validated through the key list.
    env_line INFLUXDB_ORG "$INFLUXDB_ORG"
    # Boat Chat only reads InfluxDB, so it gets the read-only token.
    env_line INFLUXDB_TOKEN "$INFLUXDB_READ_TOKEN"
    env_line INFLUXDB_RAW_BUCKET "$INFLUXDB_RAW_BUCKET"
    env_line INFLUXDB_HISTORY_BUCKET "$INFLUXDB_HISTORY_BUCKET"
    env_line INFLUXDB_HOME_ASSISTANT_BUCKET "$INFLUXDB_HOME_ASSISTANT_BUCKET"
    env_line INFLUXDB_AIS_BUCKET "$INFLUXDB_AIS_BUCKET"
    # Read by the alerts one-shot (vesselstack-alerts.service); inert while ALERTS_ENABLE=false.
    env_line ALERTS_ENABLE "$ALERTS_ENABLE"
    env_line ALERT_TELEGRAM_CHAT_IDS "$ALERT_TELEGRAM_CHAT_IDS"
    env_line ALERT_BATTERY_LOW_V "$ALERT_BATTERY_LOW_V"
    env_line ALERT_BILGE_ENTITY "$ALERT_BILGE_ENTITY"
    env_line ALERT_SHORE_POWER_ENTITY "$ALERT_SHORE_POWER_ENTITY"
    env_line ALERT_HEARTBEAT_URL "$ALERT_HEARTBEAT_URL"
    env_line ALERT_REPEAT_MINUTES "$ALERT_REPEAT_MINUTES"
    env_line ALERT_STALE_DATA_MINUTES "$ALERT_STALE_DATA_MINUTES"
    env_line VESSELSTACK_BACKUP_SCHEDULE "$VESSELSTACK_BACKUP_SCHEDULE"
    env_line SIGNALK_MODE "$SIGNALK_MODE"
    env_line SIGNALK_DATAPATH_AUTOCONFIG "$SIGNALK_DATAPATH_AUTOCONFIG"
    env_line SIGNALK_MARINE_BUNDLE "$SIGNALK_MARINE_BUNDLE"
    env_line VESSELSTACK_DISABLED_COMPONENTS "$VESSELSTACK_DISABLED_COMPONENTS"
    env_line SOCKETCAN_ENABLE "$SOCKETCAN_ENABLE"
    # The alerts' NMEA 2000 delivery check listens on this interface.
    env_line SOCKETCAN_INTERFACE "$SOCKETCAN_INTERFACE"
    env_line DISPLAYS_ENABLE "$DISPLAYS_ENABLE"
    env_line VESSELSTACK_ACCESS_MODE "$VESSELSTACK_ACCESS_MODE"
} >> "$boat_chat_temp"
chown "$VESSELSTACK_USER:$VESSELSTACK_USER" "$boat_chat_temp"
mv -f -- "$boat_chat_temp" "$VESSELSTACK_ROOT/config/boat-chat.env"

new_env_temp control-panel.env; control_panel_temp=$NEW_ENV_TEMP
{
    env_line CONTROL_PANEL_HOST "$CONTROL_PANEL_HOST"
    env_line CONTROL_PANEL_PORT "$CONTROL_PANEL_PORT"
    env_line CONTROL_PANEL_TOKEN "$CONTROL_PANEL_TOKEN"
    env_line VESSELSTACK_ACCESS_MODE "$VESSELSTACK_ACCESS_MODE"
    # Written by `vesselstackctl remote enable` (the tailnet name); kept across reinstalls and updates.
    [ -z "$PREVIOUS_CONTROL_PANEL_ALLOWED_HOSTS" ] || env_line CONTROL_PANEL_ALLOWED_HOSTS "$PREVIOUS_CONTROL_PANEL_ALLOWED_HOSTS"
} >> "$control_panel_temp"
mv -f -- "$control_panel_temp" "$VESSELSTACK_ROOT/config/control-panel.env"

# Import sign-in passphrase hashes chosen in the wizard, then drop each key from the env files as soon as ITS
# import is settled: the hash lives only in the sign-in stores (the Control Panel one is root-only; Boat Chat's is
# written by the helper process that runs as the service user, never by root in that directory). The import is
# "only if no passphrase is stored yet" (set-hash --if-unset), so a re-install can never overwrite a passphrase
# changed since. A failed import keeps only its own key, so a later install can retry it.
# set_env_key FILE KEY VALUE: replaces (or adds) one KEY= line in an installer-written env file.
set_env_key() {
    local file=$1 key=$2 value=$3 line
    line=$(env_line "$key" "$value") || exit 1
    sed -i -E -e "/^(export[[:space:]]+)?${key}=/d" "$file"
    printf '%s\n' "$line" >> "$file"
}
# configure_influx_read_token: mint (or keep) the read-only InfluxDB token and write it to vesselstack.env
# (INFLUXDB_READ_TOKEN: Grafana, alerts) and boat-chat.env (INFLUXDB_TOKEN). When it cannot be minted or verified
# (InfluxDB down, 5xx, 429, network error) NOTHING is rewritten and the admin token is never handed out:
#   - a stored read token (non-empty, not the admin token) is kept;
#   - no stored token (first install): the read token stays empty, so Grafana, Boat Chat and the alerts cannot
#     read InfluxDB until a later run succeeds;
#   - a stored token equal to the admin token (an earlier fallback) is left as it is, so working services are not
#     broken by a hiccup; the next good run replaces it.
# INFLUX_READ_TOKEN_FALLBACK_MARKER records the failure for `vesselstackctl doctor`.
INFLUX_READ_TOKEN_FALLBACK_MARKER="$VESSELSTACK_ROOT/config/.influx-read-token-fallback"
configure_influx_read_token() {
    local token rc=0
    token=$(python3 "$SCRIPT_DIR/scripts/configure-nodered.py" read-token --root "$VESSELSTACK_ROOT" \
        --env-file "$VESSELSTACK_ROOT/config/vesselstack.env") || rc=$?
    case $rc in
        0|10) [ -n "$token" ] || rc=1 ;;
    esac
    case $rc in
        0|10) rm -f -- "$INFLUX_READ_TOKEN_FALLBACK_MARKER"
              [ "$rc" = 0 ] || echo "InfluxDB: created a read-only token for Grafana, Boat Chat and the alerts." ;;
        *) if [ -n "${INFLUXDB_READ_TOKEN:-}" ] && [ "$INFLUXDB_READ_TOKEN" != "$INFLUXDB_TOKEN" ]; then
               echo "WARNING: the read-only InfluxDB token could not be verified; the stored one was kept and nothing was rewritten. Rerun the installer or 'sudo vesselstackctl update' once InfluxDB is healthy." >&2
               printf '%s\n' "the read-only InfluxDB token could not be verified; the stored token was kept" > "$INFLUX_READ_TOKEN_FALLBACK_MARKER"
           elif [ -n "${INFLUXDB_READ_TOKEN:-}" ]; then
               echo "WARNING: could not create the read-only InfluxDB token; Grafana, Boat Chat and the alerts still use the InfluxDB admin token from an earlier run. Rerun the installer or 'sudo vesselstackctl update' once InfluxDB is healthy." >&2
               printf '%s\n' "the read-only InfluxDB token could not be created; the admin token from an earlier run is still in use" > "$INFLUX_READ_TOKEN_FALLBACK_MARKER"
           else
               echo "WARNING: could not create the read-only InfluxDB token; Grafana, Boat Chat and the alerts cannot read InfluxDB until it exists (the admin token is not used). Rerun the installer or 'sudo vesselstackctl update' once InfluxDB is healthy." >&2
               printf '%s\n' "the read-only InfluxDB token could not be created; Grafana, Boat Chat and the alerts cannot read InfluxDB" > "$INFLUX_READ_TOKEN_FALLBACK_MARKER"
           fi
           return 0 ;;
    esac
    [ "$token" != "$INFLUXDB_READ_TOKEN" ] || return 0
    INFLUXDB_READ_TOKEN=$token
    set_env_key "$VESSELSTACK_ROOT/config/vesselstack.env" INFLUXDB_READ_TOKEN "$token"
    set_env_key "$VESSELSTACK_ROOT/config/boat-chat.env" INFLUXDB_TOKEN "$token"
}
scrub_signin_hash() {
    local key=$1 file
    for file in "$CONFIG_FILE" "$VESSELSTACK_ROOT/config/vesselstack.env"; do
        if [ -f "$file" ] && [ ! -L "$file" ]; then sed -i -E -e "/^(export[[:space:]]+)?${key}=/d" "$file"; fi
    done
}
import_signin_hash() {
    local key=$1 scope=$2 label=$3 hash=${!1:-} status=0
    [ -n "$hash" ] || return 0
    env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_DATA="$VESSELSTACK_DATA" VESSELSTACK_ACCESS_MODE="$VESSELSTACK_ACCESS_MODE" \
        python3 -I "$VESSELSTACK_ROOT/common/vesselstack_authctl.py" passphrase set-hash "$scope" --if-unset <<<"$hash" >/dev/null 2>&1 || status=$?
    case $status in
        0) echo "$label passphrase from the wizard stored (hash only)."; scrub_signin_hash "$key" ;;
        3) echo "Notice: a $label passphrase is already set; the one from the installer settings was ignored - use \`sudo vesselstackctl passphrase set $scope\` to change it."
           scrub_signin_hash "$key" ;;
        *) echo "WARNING: could not store the $label passphrase from the wizard. Set it with: sudo vesselstackctl passphrase set $scope" >&2
           return 1 ;;
    esac
}
import_signin_hash CONTROL_PANEL_PASSPHRASE_HASH panel "Control Panel" || true
import_signin_hash BOAT_CHAT_PASSPHRASE_HASH chat "Boat Chat" || true
CONTROL_PANEL_PASSPHRASE_HASH=; BOAT_CHAT_PASSPHRASE_HASH=

# A rotated token signs out every device of that service (a device must not outlive the credential it was
# issued under). Only when an earlier, different token existed; a first install has no devices.
revoke_after_rotation() {
    local scope=$1 label=$2 previous=$3 current=$4
    [ -n "$previous" ] && [ "$previous" != "$current" ] || return 0
    if env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_DATA="$VESSELSTACK_DATA" \
        python3 -B -I "$VESSELSTACK_ROOT/common/vesselstack_authctl.py" devices revoke-all "$scope" >/dev/null 2>&1; then
        echo "A $label token changed: every signed-in $label device was signed out."
    else
        echo "WARNING: a $label token changed but its signed-in devices could not be signed out. Run: sudo vesselstackctl devices revoke-all $scope" >&2
    fi
}
revoke_after_rotation panel "Control Panel" "$PREVIOUS_CONTROL_PANEL_TOKEN" "$CONTROL_PANEL_TOKEN"
if [ -n "$PREVIOUS_BOAT_CHAT_ACCESS_TOKEN" ] && [ "$PREVIOUS_BOAT_CHAT_ACCESS_TOKEN" != "$BOAT_CHAT_ACCESS_TOKEN" ]; then
    revoke_after_rotation chat "Boat Chat" "$PREVIOUS_BOAT_CHAT_ACCESS_TOKEN" "$BOAT_CHAT_ACCESS_TOKEN"
elif [ -n "$PREVIOUS_BOAT_CHAT_SETTINGS_TOKEN" ] && [ "$PREVIOUS_BOAT_CHAT_SETTINGS_TOKEN" != "$BOAT_CHAT_SETTINGS_TOKEN" ]; then
    revoke_after_rotation chat "Boat Chat" "$PREVIOUS_BOAT_CHAT_SETTINGS_TOKEN" "$BOAT_CHAT_SETTINGS_TOKEN"
fi

# Vessel identity is generated into a root-owned temporary file in the (root-owned)
# application directory and renamed into place; the service user can only read it.
facts_temp=$(mktemp "$VESSELSTACK_ROOT/boat-chat/.boat_facts.XXXXXX")
jq -n \
    --arg name "$BOAT_NAME" --arg type "${BOAT_TYPE:-}" \
    --arg mmsi "${BOAT_MMSI:-}" --arg callsign "${BOAT_CALLSIGN:-}" \
    --arg loa "${BOAT_LOA_M:-}" --arg beam "${BOAT_BEAM_M:-}" \
    '{vessel:{name:$name,type:$type,mmsi:$mmsi,callsign:$callsign,loa_m:$loa,beam_m:$beam}}' \
    > "$facts_temp"
chown "root:$VESSELSTACK_USER" "$facts_temp"
chmod 0640 "$facts_temp"
mv -f -- "$facts_temp" "$VESSELSTACK_ROOT/boat-chat/boat_facts.json"

sed -e "s|@VESSELSTACK_USER@|$VESSELSTACK_USER|g" \
    -e "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    -e "s|@VESSELSTACK_DATA@|$VESSELSTACK_DATA|g" \
    "$SCRIPT_DIR/systemd/vesselstack-chat.service.in" > "$SYSTEMD_DIR/vesselstack-chat.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-chat.service"
systemctl daemon-reload
systemctl enable vesselstack-chat.service
for unit in vesselstack-chat-telegram.service vesselstack-telemetry-indexer.service vesselstack-telemetry-sample.service \
    vesselstack-displays-bridge.service; do
    sed -e "s|@VESSELSTACK_USER@|$VESSELSTACK_USER|g" \
        -e "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
        -e "s|@VESSELSTACK_DATA@|$VESSELSTACK_DATA|g" \
        "$SCRIPT_DIR/systemd/$unit.in" > "$SYSTEMD_DIR/$unit"
    chmod 0644 "$SYSTEMD_DIR/$unit"
done
sed -e "s|@VESSELSTACK_USER@|$VESSELSTACK_USER|g" \
    -e "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    -e "s|@VESSELSTACK_DATA@|$VESSELSTACK_DATA|g" \
    "$SCRIPT_DIR/systemd/vesselstack-telemetry-sample.timer.in" > "$SYSTEMD_DIR/vesselstack-telemetry-sample.timer"
chmod 0644 "$SYSTEMD_DIR/vesselstack-telemetry-sample.timer"
install -m 0644 "$SCRIPT_DIR/systemd/vesselstack-telemetry-indexer.timer" \
    "$SYSTEMD_DIR/vesselstack-telemetry-indexer.timer"
# Scheduled backups: the service always exists (it is also what "systemctl start" runs); the
# timer exists only while a schedule is set. Both are rendered before the daemon-reload below.
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-backup.service.in" > "$SYSTEMD_DIR/vesselstack-backup.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-backup.service"
case "$VESSELSTACK_BACKUP_SCHEDULE" in
    daily) backup_oncalendar="*-*-* $VESSELSTACK_BACKUP_TIME" ;;
    weekly) backup_oncalendar="Sun *-*-* $VESSELSTACK_BACKUP_TIME" ;;
    *) backup_oncalendar='' ;;
esac
if [ -n "$backup_oncalendar" ]; then
    sed "s|@BACKUP_ONCALENDAR@|$backup_oncalendar|g" \
        "$SCRIPT_DIR/systemd/vesselstack-backup.timer.in" > "$SYSTEMD_DIR/vesselstack-backup.timer"
    chmod 0644 "$SYSTEMD_DIR/vesselstack-backup.timer"
else
    systemctl disable --now vesselstack-backup.timer 2>/dev/null || true
    rm -f -- "$SYSTEMD_DIR/vesselstack-backup.timer"
fi
# Opt-in alerts: the units are always rendered (the service is what "systemctl start" runs);
# the timer is enabled only while ALERTS_ENABLE=true.
for unit in vesselstack-alerts.service vesselstack-alerts.timer; do
    sed -e "s|@VESSELSTACK_USER@|$VESSELSTACK_USER|g" \
        -e "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
        -e "s|@VESSELSTACK_DATA@|$VESSELSTACK_DATA|g" \
        "$SCRIPT_DIR/systemd/$unit.in" > "$SYSTEMD_DIR/$unit"
    chmod 0644 "$SYSTEMD_DIR/$unit"
done
# Signal K read-token approval: the timer is always enabled; the service's ConditionPathExists on
# /var/lib/vesselstack/signalk-token/pending.json keeps it idle unless a request is waiting.
for unit in vesselstack-signalk-token.service vesselstack-signalk-token.timer; do
    sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" "$SCRIPT_DIR/systemd/$unit.in" > "$SYSTEMD_DIR/$unit"
    chmod 0644 "$SYSTEMD_DIR/$unit"
done
# BEGIN agent-write unit
# Its own account and a root-only token folder.  Nothing is enabled here unless the owner turned it on.
if [ -z "$SYSTEM_ROOT" ] && ! id vesselstack-write >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin vesselstack-write
fi
install -d -m 0700 "$SYSTEM_ROOT/var/lib/vesselstack/agent-write"
case "$HOME_ASSISTANT_URL" in
    http://127.0.0.1:*|http://localhost:*|'http://[::1]:'*) agent_write_url=${HOME_ASSISTANT_URL%/} ;;
    *) agent_write_url=http://127.0.0.1:8123 ;;
esac
sed -e "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    -e "s|@VESSELSTACK_DATA@|$VESSELSTACK_DATA|g" \
    -e "s|@TOKEN_FILE@|/var/lib/vesselstack/agent-write/ha-token|g" \
    -e "s|@HA_URL@|$agent_write_url|g" \
    -e "s|@CHAT_UID@|$VESSELSTACK_UID|g" \
    -e "s|@CHAT_GROUP@|$(id -gn "$VESSELSTACK_USER")|g" \
    "$SCRIPT_DIR/systemd/vesselstack-agent-write.service.in" > "$SYSTEMD_DIR/vesselstack-agent-write.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-agent-write.service"
# Retired: still accepted in vesselstack.env, and read by nothing.
if [ "$AGENT_WRITE_LIMITED_LOADS" = on ]; then
    echo "AGENT_WRITE_LIMITED_LOADS is no longer used. No heater is allowed until you choose it in the Control Panel, under Connect your AI, Changes, Allowed heaters. A heater automation that already exists gets no permit until you allow its heater. Check every heater that has one."
fi
# END agent-write unit
sed "s|@VESSELSTACK_ROOT@|$VESSELSTACK_ROOT|g" \
    "$SCRIPT_DIR/systemd/vesselstack-control-panel.service.in" \
    > "$SYSTEMD_DIR/vesselstack-control-panel.service"
chmod 0644 "$SYSTEMD_DIR/vesselstack-control-panel.service"
systemctl daemon-reload
systemctl enable vesselstack-control-panel.service
if [ "$AGENT_WRITE_ENABLE" = true ]; then
    systemctl enable vesselstack-agent-write.service
else
    systemctl disable vesselstack-agent-write.service 2>/dev/null || true
fi
if [ "$TELEGRAM_ENABLE" = true ]; then
    systemctl enable vesselstack-chat-telegram.service
else
    systemctl disable vesselstack-chat-telegram.service 2>/dev/null || true
    telegram_was_active=0
fi
if [ "$TELEMETRY_INDEXER_ENABLE" = true ]; then
    systemctl enable vesselstack-telemetry-indexer.timer
    systemctl enable vesselstack-telemetry-sample.timer
else
    systemctl disable vesselstack-telemetry-indexer.timer 2>/dev/null || true
    systemctl disable vesselstack-telemetry-sample.timer 2>/dev/null || true
fi
if [ -n "$backup_oncalendar" ]; then
    systemctl enable vesselstack-backup.timer
else
    systemctl disable vesselstack-backup.timer 2>/dev/null || true
fi
if [ "$ALERTS_ENABLE" = true ]; then
    systemctl enable vesselstack-alerts.timer
else
    systemctl disable vesselstack-alerts.timer 2>/dev/null || true
fi
# "systemctl enable" alone only takes effect at the next boot. On a plain rerun (no --start) of a system
# that is already running, apply the opt-in timers now so a toggled or re-scheduled timer does not sit
# inactive until reboot. The --start path starts them itself at the end; a render-only first install
# (control panel not active) starts nothing.
if [ "$START" -eq 0 ] && systemctl is-active --quiet vesselstack-control-panel.service; then
    if [ -n "$backup_oncalendar" ]; then
        systemctl restart vesselstack-backup.timer \
            || echo "WARN: could not start vesselstack-backup.timer; run: sudo vesselstackctl restart" >&2
    fi
    if [ "$ALERTS_ENABLE" = true ]; then
        systemctl restart vesselstack-alerts.timer \
            || echo "WARN: could not start vesselstack-alerts.timer; run: sudo vesselstackctl restart" >&2
    else
        systemctl stop vesselstack-alerts.timer 2>/dev/null || true
    fi
    if [ "$TELEMETRY_INDEXER_ENABLE" = true ]; then
        # Not started here: the early quiesce keeps them stopped for the whole install, and the EXIT trap starts them once it has finished.
        telemetry_sample_was_active=1
        telemetry_indexer_was_active=1
    else
        systemctl stop vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer 2>/dev/null || true
        # The EXIT trap restarts timers that were active before the install; disabled ones must stay stopped.
        telemetry_sample_was_active=0
        telemetry_indexer_was_active=0
    fi
fi
systemctl enable --now vesselstack-signalk-token.timer
# Before 0.10.0 a request lost to a Signal K restart (a reboot while approval was pending) left the
# service failed for good; status --quiet no longer fails for that, so clear the stale state.
systemctl reset-failed vesselstack-signalk-token.service 2>/dev/null || true

# --- Recovery at boot after an interrupted restore (README "If a restore is interrupted") ---------
# The script lives outside the application folder and outside the helper folder a restore republishes,
# so a half-finished restore cannot take it away. The unit is enabled, never started: it runs at boot
# and only while a restore journal exists. Its name does not start with "vesselstack-" on purpose.
RECOVERY_DIR="$SYSTEM_ROOT/usr/local/lib/vesselstack-recovery"
RECOVERY_CONF="$SYSTEM_ROOT/etc/vesselstack-recovery.conf"
# A restore runs this installer from the restored release: the recovery files are not in the snapshot, so
# they are left exactly as the running restore needs them (RS-L1).
if [ -n "${VESSELSTACK_RESTORE_ID:-}" ]; then
    echo "Restore in progress: recovery-at-boot files left unchanged."
else
    install -d -m 0755 -o root -g root "$SYSTEM_ROOT/usr/local/lib" "$RECOVERY_DIR"
    install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/lib/restore-boot" "$RECOVERY_DIR/restore-boot"
    install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/boot-vesselstack-restore.service.in" "$SYSTEMD_DIR/boot-vesselstack-restore.service"
    recovery_conf_tmp=$(mktemp "$RECOVERY_CONF.XXXXXX")
    {
        printf '# VesselStack recovery at boot. MODE=rollback rolls an interrupted restore back automatically;\n'
        printf '# MODE=hold only records what was found. Anything else in this file (an empty file, another key,\n'
        printf '# spaces around "=", two MODE lines, an unknown value) is treated as MODE=hold.\n'
        printf 'MODE=%s\n' "$VESSELSTACK_RESTORE_AT_BOOT"
    } > "$recovery_conf_tmp"
    chmod 0644 "$recovery_conf_tmp"
    # install.sh has no fsync helper, so: flush the file to disk before the rename (GNU sync takes file
    # arguments; plain sync otherwise), and the directory entry after it.
    sync -- "$recovery_conf_tmp" 2>/dev/null || sync
    mv -f -- "$recovery_conf_tmp" "$RECOVERY_CONF"
    sync -- "$(dirname -- "$RECOVERY_CONF")" 2>/dev/null || sync
fi
systemctl daemon-reload
[ -n "${VESSELSTACK_RESTORE_ID:-}" ] || systemctl enable boot-vesselstack-restore.service
# Restarts what an interrupted operation left stopped. Enabled, never started: it runs at boot and only
# while /var/lib/vesselstack/resume-pending exists, so an install can never start the stack through it.
systemctl enable vesselstack-resume.service

# --- Unattended operation: hardware watchdog and journal cap ----------------------------------
# install_dropin DESTINATION: reads the new content on standard input and replaces DESTINATION
# only when it differs. Returns 0 when the file changed, 1 when it was already identical and
# 2 on any error (callers must treat 2 as a failure, never as "unchanged").
install_dropin() {
    local destination=$1 tmp
    install -d -m 0755 -o root -g root "$(dirname -- "$destination")" || return 2
    tmp=$(mktemp "$destination.XXXXXX") || return 2
    if ! cat > "$tmp" || ! chmod 0644 "$tmp"; then
        rm -f -- "$tmp"
        return 2
    fi
    if [ -f "$destination" ] && cmp -s -- "$tmp" "$destination"; then
        rm -f -- "$tmp"
        return 1
    fi
    if ! mv -f -- "$tmp" "$destination"; then
        rm -f -- "$tmp"
        return 2
    fi
}
# remove_dropin DESTINATION: returns 0 when a file was removed, 1 when there was none.
remove_dropin() {
    [ -e "$1" ] || [ -L "$1" ] || return 1
    rm -f -- "$1"
}
WATCHDOG_DROPIN="$SYSTEM_ROOT/etc/systemd/system.conf.d/60-vesselstack-watchdog.conf"
watchdog_arm=0
case "$VESSELSTACK_WATCHDOG" in
    true)
        if [ -e "$SYSTEM_ROOT/dev/watchdog" ]; then
            watchdog_arm=1
        else
            echo "WARNING: VESSELSTACK_WATCHDOG=true but $SYSTEM_ROOT/dev/watchdog does not exist; no hardware watchdog was configured." >&2
        fi
        ;;
    auto)
        # auto is limited to Raspberry Pi hardware, where the watchdog driver is known to be safe.
        if [ -e "$SYSTEM_ROOT/dev/watchdog" ] && grep -qa 'Raspberry Pi' "$SYSTEM_ROOT/proc/device-tree/model" 2>/dev/null; then
            watchdog_arm=1
        fi
        ;;
esac
if [ "$watchdog_arm" -eq 1 ]; then
    if systemctl is-active --quiet watchdog.service 2>/dev/null || systemctl is-enabled --quiet watchdog.service 2>/dev/null; then
        echo "WARNING: watchdog.service is installed and active or enabled, so it owns the hardware watchdog; VesselStack did not configure systemd's watchdog." >&2
        watchdog_arm=0
    else
        # systemd pings at half the timeout. Stay below the hardware maximum (Raspberry Pi: 15 s):
        # N = min(10, max_timeout - 1), and skip when that leaves fewer than 5 seconds.
        watchdog_seconds=10
        watchdog_max=$(cat "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/max_timeout" 2>/dev/null || true)
        if [[ $watchdog_max =~ ^[0-9]+$ ]]; then
            if [ "$watchdog_max" -eq 0 ]; then
                # Zero means the kernel does not advertise a positive limit;
                # do not invent or overwrite a systemd watchdog timeout. If
                # the kernel says it is already active, leave that external
                # watchdog alone; otherwise explain the conservative skip.
                if [ ! -e "$WATCHDOG_DROPIN" ] && grep -qx 'active' "$SYSTEM_ROOT/sys/class/watchdog/watchdog0/state" 2>/dev/null; then
                    echo "WARNING: the kernel watchdog is active and has no positive maximum timeout; leaving the existing watchdog alone and setting no VesselStack timeout." >&2
                else
                    echo "WARNING: the kernel did not report a positive maximum timeout; no VesselStack watchdog timeout was set." >&2
                fi
                watchdog_arm=0
            else
                watchdog_seconds=$((watchdog_max - 1))
                [ "$watchdog_seconds" -le 10 ] || watchdog_seconds=10
            fi
            if [ "$watchdog_arm" -eq 1 ] && [ "$watchdog_seconds" -lt 5 ]; then
                echo "WARNING: the hardware watchdog maximum timeout is ${watchdog_max}s, too short to use safely; VesselStack did not configure the hardware watchdog." >&2
                watchdog_arm=0
            fi
        else
            echo "WARNING: could not read the hardware watchdog's maximum timeout; assuming 10 seconds is safe." >&2
        fi
    fi
fi
if [ "$watchdog_arm" -eq 1 ]; then
    watchdog_rc=0
    # A here-string (not a pipe) keeps install_dropin and the exit below in this shell.
    install_dropin "$WATCHDOG_DROPIN" <<<"$(printf '[Manager]\nRuntimeWatchdogSec=%ss\nRebootWatchdogSec=2min' "$watchdog_seconds")" || watchdog_rc=$?
    if [ "$watchdog_rc" -eq 2 ]; then
        echo "ERROR: could not write $WATCHDOG_DROPIN" >&2
        exit 1
    fi
    if [ "$watchdog_rc" -eq 0 ]; then
        systemctl daemon-reexec
    fi
elif remove_dropin "$WATCHDOG_DROPIN"; then
    systemctl daemon-reexec
fi
# SystemMaxUse only limits the persistent journal (/var/log/journal); Storage= is left to the system.
# VESSELSTACK_JOURNAL_MAX_USE=off removes VesselStack's drop-in and leaves journald as the system has it.
JOURNAL_DROPIN="$SYSTEM_ROOT/etc/systemd/journald.conf.d/60-vesselstack.conf"
if [ "$VESSELSTACK_JOURNAL_MAX_USE" = off ]; then
    if remove_dropin "$JOURNAL_DROPIN"; then
        systemctl restart systemd-journald
    fi
else
    journal_rc=0
    install_dropin "$JOURNAL_DROPIN" <<<"$(printf '[Journal]\nSystemMaxUse=%s\nSystemKeepFree=1G\nMaxFileSec=1week' "$VESSELSTACK_JOURNAL_MAX_USE")" || journal_rc=$?
    if [ "$journal_rc" -eq 2 ]; then
        echo "ERROR: could not write $JOURNAL_DROPIN" >&2
        exit 1
    fi
    if [ "$journal_rc" -eq 0 ]; then
        systemctl restart systemd-journald
    fi
fi

if [ "$DISPLAYS_ENABLE" = true ]; then
    systemctl enable vesselstack-displays-bridge.service
    # The environment file was just rewritten; restart a running bridge so it
    # takes the new settings (a stopped one is started with the stack). Harmless
    # on a render-only run.
    [ "$START" -eq 1 ] || systemctl try-restart vesselstack-displays-bridge.service
else
    systemctl disable --now vesselstack-displays-bridge.service 2>/dev/null || true
fi

compose config --quiet

# Everything rendered and validated: record the new schema version last.
"$SCRIPT_DIR/scripts/migrate.sh" "$VESSELSTACK_ROOT/config/vesselstack.env" \
    "$(<"$SCRIPT_DIR/VERSION")"
# A boat still without a sign-in mode (VERSION below 0.22.0, so migrate.sh ran no such step) gets it now.
"$SCRIPT_DIR/scripts/migrations/0.22.0.sh" "$VESSELSTACK_ROOT/config/vesselstack.env"
VESSELSTACK_ACCESS_MODE=$(access_installed_value VESSELSTACK_ACCESS_MODE)
CONTROL_PANEL_HOST=$(access_installed_value CONTROL_PANEL_HOST)

if [ "$SIGNALK_MODE" = native ]; then
    "$SCRIPT_DIR/scripts/install-signalk-native.sh" "$VESSELSTACK_ROOT/config/vesselstack.env"
    SIGNALK_CONTAINER_UID=$VESSELSTACK_UID
    SIGNALK_CONTAINER_GID=$VESSELSTACK_GID
fi
# Zero-touch Signal K -> InfluxDB path (scripts/configure-signalk-datapath.py). It runs once
# InfluxDB is up (it needs an API token), so the call is in the start phase below. Exit 10
# means it changed something (Signal K is stopped for the change and started once after);
# 11 means the npm prune guard skipped the plugin install; anything else is a warning, never
# an installation failure. "--bundle-only" (extra argument) runs just the optional marine
# essentials bundle (SIGNALK_MARINE_BUNDLE=true) when the InfluxDB data path is not in use.
configure_signalk_datapath() {
    local rc=0 skip_file="$SYSTEM_ROOT/var/lib/vesselstack/signalk-datapath-skipped"
    local -a args=(--mode "$SIGNALK_MODE" --data "$VESSELSTACK_DATA" --env-file "$VESSELSTACK_ROOT/config/vesselstack.env"
        --uid "$SIGNALK_CONTAINER_UID" --gid "$SIGNALK_CONTAINER_GID" --status-file "$skip_file" "$@")
    install -d -m 0755 "$SYSTEM_ROOT/var/lib/vesselstack"
    python3 "$SCRIPT_DIR/scripts/configure-signalk-datapath.py" "${args[@]}" --check || rc=$?
    case "$rc" in
        0) return 0 ;;
        10) ;;
        11) echo "WARN: the Signal K data path was not configured (see above); 'vesselstackctl doctor' reports it until it is fixed." >&2; return 0 ;;
        *) echo "WARN: could not check the Signal K data path; see above, then rerun the installer or see docs/REFERENCE.md ('Signal K and InfluxDB')." >&2; return 0 ;;
    esac
    if [ "$SIGNALK_MODE" = docker ]; then
        compose stop signalk || true
    else
        systemctl stop vesselstack-signalk.service 2>/dev/null || true
    fi
    rc=0
    python3 "$SCRIPT_DIR/scripts/configure-signalk-datapath.py" "${args[@]}" || rc=$?
    # Signal K comes back whatever the helper did; a failure to start it is a warning, never an
    # installation failure (this hook is documented as such).
    if [ "$SIGNALK_MODE" = docker ]; then
        "${compose_up[@]}" signalk || echo "WARN: could not start Signal K again; run: sudo vesselstackctl start" >&2
    else
        systemctl start vesselstack-signalk.service || echo "WARN: could not start vesselstack-signalk.service; run: sudo systemctl start vesselstack-signalk.service" >&2
    fi
    case "$rc" in
        0|10) ;;
        11) echo "WARN: the Signal K data path was not configured (see above); 'vesselstackctl doctor' reports it until it is fixed." >&2 ;;
        *) echo "WARN: the Signal K data path step failed (see above); Signal K was started again unchanged. Rerun the installer or see docs/REFERENCE.md ('Signal K and InfluxDB')." >&2 ;;
    esac
    return 0
}

SIGNALK_PLUGIN_INSTALLED=0
if [ "$SIGNALK_VESSELTWIN_PRELOAD" = true ] && [ "$SIGNALK_MODE" != existing ] && { [ "$OFFLINE" = true ] || [ -n "$PLUGIN_STAGE" ]; }; then
    preload_args=(--mode "$SIGNALK_MODE" --data "$VESSELSTACK_DATA" --uid "$SIGNALK_CONTAINER_UID" --gid "$SIGNALK_CONTAINER_GID")
    if [ "$OFFLINE" = true ]; then
        preload_args+=(--offline --check)
    else
        preload_args+=(--stage "$PLUGIN_STAGE" --publish)
    fi
    # Exit status 10 means this run newly installed the plugin; a running Signal K
    # container only sees it after a restart (native mode restarts below anyway).
    preload_rc=0
    python3 "$SCRIPT_DIR/scripts/preload-signalk-vesseltwin.py" "${preload_args[@]}" || preload_rc=$?
    case "$preload_rc" in
        0) ;;
        10) SIGNALK_PLUGIN_INSTALLED=1 ;;
        12) ;;  # already reported by the preflight check (offline) or the prepare step above
        *) exit "$preload_rc" ;;
    esac
fi

# Home Assistant bind address: add, update or remove the managed http block in its
# configuration.yaml (only that block; never the owner's own http: section). A refusal is
# printed with manual instructions and never aborts the installation. With START=0 the
# container is not touched; it picks the file up at its next start.
env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstackctl" ha-http sync || {
    if [ "$SECURE_APP_ACCESS" = true ] && ! component_disabled homeassistant; then
        echo "Secure app access stopped. VesselStack could not make Home Assistant private. Review its web settings or disable Home Assistant before trying again." >&2
        exit 1
    fi
    echo "WARN: could not apply HOMEASSISTANT_BIND_ADDRESS to Home Assistant; run: sudo vesselstackctl ha-http sync" >&2
}

# Home page (Homepage): render its configuration from the installed settings and refresh
# HOMEPAGE_ALLOWED_HOSTS before any container starts. Your own tiles in
# config/homepage-custom/ are created once and never overwritten.
env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstackctl" homepage sync || \
    echo "WARN: could not render the home page configuration; run: sudo vesselstackctl homepage sync" >&2

# Boat Chat reports "not ready" until its memory index has content, and nothing else
# builds it. Do it here, after the code, facts file and virtualenv are in place and the
# state directory exists, as the service user (see scripts/memory-index.sh). `ensure` is
# idempotent, so a re-run or an upgrade only rebuilds when the bundled knowledge changed.
# A failure is loud but never aborts the installation (doctor reports it too).
# "ensure" also imports chats and other owner data from the older file. The running Boat Chat and Telegram
# are of the previous release and would keep writing there, so they are stopped first. They start again
# below with --start, and from the EXIT trap otherwise.
for unit in vesselstack-chat-telegram.service vesselstack-chat.service; do
    if systemctl show -p LoadState --value "$unit" 2>/dev/null | grep -x not-found >/dev/null; then
        continue
    fi
    systemctl stop "$unit"
done
if ! "$SCRIPT_DIR/scripts/memory-index.sh" "$VESSELSTACK_ROOT/config/vesselstack.env" ensure; then
    echo "WARN: the Boat Chat memory index could not be built, so Boat Chat will report 'not ready' (and 'vesselstackctl doctor' will fail)." >&2
    echo "WARN: build it manually with: sudo vesselstackctl reindex" >&2
fi

# Turning the firewall off takes effect on every install, with or without --start: otherwise a firewall that
# was once enabled keeps vesselstack-firewall-early enabled and its rules come back at every boot.
if [ "$VESSELSTACK_FIREWALL_ENABLE" != true ]; then
    # Quiet when the units do not exist or systemd is not running.
    systemctl disable --now vesselstack-firewall.service >/dev/null 2>&1 || true
    systemctl disable --now vesselstack-firewall-early.service >/dev/null 2>&1 || true
    # Stopping the units leaves the rules in place (no ExecStop), so remove them explicitly. The helper
    # gets this installation's settings and system root (like vesselstackctl below), so an install to a
    # custom root never reads the host's /opt/vesselstack settings or the host's libexec loader.
    if [ -x "$SBIN_DIR/vesselstack-firewall" ]; then
        env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
            VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstack-firewall" remove || true
    fi
fi

# configure-hardware.sh exits 3 when SocketCAN needs the owner (the interface is up at other settings or they cannot be
# read, the adapter is missing, the unit did not start). It then left the interface as it is, and the installation
# goes on: the rest of the boat starts, and socketcan_install_warning says so at the end. Any other failure (a setting
# that cannot be right) stops the installation as before.
socketcan_attention=0
configure_hardware_step() {
    local rc=0
    "$SCRIPT_DIR/scripts/configure-hardware.sh" "$1" || rc=$?
    case "$rc" in
        0) ;;
        3) socketcan_attention=1 ;;
        *) return "$rc" ;;
    esac
}
# No rollback or restore advice: an older release would take a live CAN interface down and up again.
socketcan_install_warning() {
    [ "$socketcan_attention" -eq 1 ] || return 0
    echo "WARNING: SocketCAN needs attention (see the SocketCAN warning above). Everything else was installed and started, and the CAN interface was not taken down or up. Check: sudo vesselstackctl status" >&2
}

influx_failed=0
if [ "$START" -eq 1 ]; then
    configure_hardware_step "$VESSELSTACK_ROOT/config/vesselstack.env"
    if [ "$VESSELSTACK_FIREWALL_ENABLE" = true ]; then
        systemctl enable vesselstack-firewall.service
        # Applies the rules at boot before the network and Docker start; the unit above applies them again after Docker.
        systemctl enable vesselstack-firewall-early.service
        # restart, not just start: rule changes (for example a new Node-RED port) apply on every install.
        # The unit has no ExecStop, so a restart only re-applies (atomically) and never removes the rules first.
        systemctl restart vesselstack-firewall.service
    fi
    # Re-render the home page's allowed hosts at every boot (DHCP addresses change).
    systemctl enable vesselstack-homepage-refresh.service
    install -d -m 0750 "$VESSELSTACK_DATA/mosquitto"
    # Heimdall (the previous start page) held port 80; remove its container and image
    # before Homepage is started. Its data directory is never touched.
    env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
        VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstackctl" homepage remove-heimdall || \
        echo "WARN: could not remove the old Heimdall container; run: sudo vesselstackctl homepage remove-heimdall" >&2
    # Never let Home Assistant (re)start with the InfluxDB filters package but without its InfluxDB entry (a failing YAML
    # import and an error repair): the guard moves such a package aside. Quiet, and a no-op when the package does not exist.
    env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
        VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstackctl" ha-influx guard --stop || \
        echo "WARN: could not check the Home Assistant InfluxDB filters package; run: sudo vesselstackctl ha-influx guard" >&2
    # Broker access files were already rendered by sync_mqtt_access above.
    selected_services=()
    for core in "${CORE_COMPONENTS[@]}"; do
        component_disabled "$core" || selected_services+=("$core")
    done
    [ "$SIGNALK_MODE" = docker ] && selected_services+=(signalk)
    [ "$AIS_ENABLE" = true ] && selected_services+=(ais-catcher)
    [ "$NODE_EXPORTER_ENABLE" = true ] && selected_services+=(node-exporter)
    compose_up=(compose up -d)
    [ "$OFFLINE" != true ] || compose_up=(compose up -d --pull never)
    # Stop the write agent while Home Assistant can still answer, so heaters turn off before restart.
    agent_write_stop
    if [ "${#selected_services[@]}" -gt 0 ] && ! "${compose_up[@]}" "${selected_services[@]}"; then
        # A failing InfluxDB must not keep the rest of the boat dark: start the others without it and
        # fail at the end. A failure that is not InfluxDB's ends the run here.
        other_services=()
        for service in "${selected_services[@]}"; do [ "$service" = influxdb ] || other_services+=("$service"); done
        [ "${#other_services[@]}" -lt "${#selected_services[@]}" ] || exit 1
        [ "${#other_services[@]}" -eq 0 ] || "${compose_up[@]}" "${other_services[@]}" || exit 1
        "${compose_up[@]}" influxdb || influx_failed=1
    fi
    if [ -n "$wyze_existing_ha_container" ] && \
        [ "$wyze_existing_ha_container" = "$(compose ps -q homeassistant)" ]; then
        # Compose keeps the same container when only files inside /config change.
        compose restart homeassistant
    fi
    if ! component_disabled prometheus && {
        [ ! -r "$PROMETHEUS_CONF_STAMP" ] ||
        [ "$(<"$PROMETHEUS_CONF_STAMP")" != "$PROMETHEUS_CONF_HASH" ];
    }; then
        "${compose_up[@]}" --force-recreate prometheus || exit 1
        write_prometheus_stamp || exit 1
    fi
    # "compose up -d" leaves a running Signal K container alone, so a plugin that this
    # run newly preloaded would stay unloaded until the next restart.
    if [ "$SIGNALK_MODE" = docker ] && [ "$SIGNALK_PLUGIN_INSTALLED" -eq 1 ]; then
        compose restart signalk
    fi
    [ "$NODE_EXPORTER_ENABLE" = true ] || compose rm --stop --force node-exporter 2>/dev/null || true
    # A changed compose definition is recreated by "compose up -d" itself; a
    # changed configuration file alone is not, and may have been rendered by an
    # earlier render-only run, so compare with the stamp of the last applied one.
    if ! component_disabled mosquitto && [ -r "$MOSQUITTO_CONF_STAMP" ] && [ "$(<"$MOSQUITTO_CONF_STAMP")" != "$MOSQUITTO_CONF_HASH" ]; then
        "${compose_up[@]}" --force-recreate mosquitto
    fi
    if ! component_disabled mosquitto; then
        printf '%s\n' "$MOSQUITTO_CONF_HASH" > "$MOSQUITTO_CONF_STAMP"
    fi
    # Older MQTT reloads could leave containers marked as manually stopped (no autostart at boot): clear it.
    repair_manual_stop_flags
    if [ "$influx_failed" -eq 0 ] && ! component_disabled influxdb; then
        "$SCRIPT_DIR/scripts/bootstrap-influx.sh" "$VESSELSTACK_ROOT/config/vesselstack.env" || influx_failed=1
    fi
    if [ "$influx_failed" -eq 0 ] && ! component_disabled influxdb; then
        configure_influx_read_token
        if [ "$SIGNALK_MODE" != existing ] && [ "$SIGNALK_DATAPATH_AUTOCONFIG" = true ]; then
            if [ "$OFFLINE" = true ]; then
                echo "WARN: offline install: the Signal K data path (signalk-to-influxdb2 plugin, CAN provider, InfluxDB token) was not configured because it needs the npm registry. Rerun online or see docs/REFERENCE.md ('Signal K and InfluxDB')." >&2
            else
                configure_signalk_datapath
            fi
        fi
    fi
    # Optional marine essentials bundle (the helper reads SIGNALK_MARINE_BUNDLE from the env file). It rides
    # on the data path run above when that ran; otherwise it runs alone.
    if [ "$SIGNALK_MODE" != existing ] && [ "$SIGNALK_MARINE_BUNDLE" = true ]; then
        if [ "$OFFLINE" = true ]; then
            echo "WARN: offline install: the marine essentials bundle (anchor alarm, logbook, NMEA 0183 setup) was not configured because it needs the npm registry. Rerun online or see docs/REFERENCE.md ('Marine essentials (optional)')." >&2
        elif component_disabled influxdb || [ "$SIGNALK_DATAPATH_AUTOCONFIG" != true ]; then
            configure_signalk_datapath --bundle-only
        fi
    fi
    # Grafana reads its InfluxDB token from its environment, fixed when the container is created: recreate it
    # (Compose does so only when the token changed) once the read-only token is settled.
    if ! component_disabled grafana; then
        "${compose_up[@]}" grafana || echo "WARN: could not recreate Grafana with the read-only InfluxDB token; run: sudo vesselstackctl restart" >&2
    fi
    # Optional Node-RED: read-only InfluxDB token, palette packages, then the container. Failures here are
    # warnings; nothing else depends on Node-RED.
    nodered_args=(--root "$VESSELSTACK_ROOT" --data "$VESSELSTACK_DATA" --env-file "$VESSELSTACK_ROOT/config/vesselstack.env"
        --compose "$SCRIPT_DIR/templates/compose.yml")
    [ "$OFFLINE" != true ] || nodered_args+=(--offline)
    if [ "$NODERED_ENABLE" = true ]; then
        if component_disabled influxdb; then
            echo "WARN: InfluxDB is disabled, so Node-RED gets no InfluxDB token." >&2
        else
            nodered_rc=0
            python3 "$SCRIPT_DIR/scripts/configure-nodered.py" token "${nodered_args[@]}" || nodered_rc=$?
            case "$nodered_rc" in
                0|10) ;;
                *) echo "WARN: Node-RED has no InfluxDB token yet; rerun the installer once InfluxDB is running." >&2 ;;
            esac
        fi
        python3 "$SCRIPT_DIR/scripts/configure-nodered.py" palette "${nodered_args[@]}" || true
        "${compose_up[@]}" nodered || echo "WARN: could not start Node-RED; run: sudo vesselstackctl start" >&2
    else
        compose rm --stop --force nodered 2>/dev/null || true
        if ! component_disabled influxdb; then
            python3 "$SCRIPT_DIR/scripts/configure-nodered.py" token "${nodered_args[@]}" >/dev/null 2>&1 \
                || echo "WARN: could not revoke Node-RED's InfluxDB token (is InfluxDB running?); rerun the installer once it is." >&2
        fi
    fi
    if [ "$AGENT_WRITE_ENABLE" = true ]; then
        systemctl restart vesselstack-agent-write.service ||
            echo "WARN: could not start the write service; run: sudo vesselstackctl start" >&2
    fi
    agent_write_was_active=0
    systemctl restart vesselstack-chat.service
    if [ "$TELEGRAM_ENABLE" = true ]; then
        systemctl restart vesselstack-chat-telegram.service
    else
        systemctl stop vesselstack-chat-telegram.service 2>/dev/null || true
    fi
    if [ "$TELEMETRY_INDEXER_ENABLE" = true ]; then
        wait_ha_history_ready
        systemctl start vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer
    else
        systemctl stop vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer 2>/dev/null || true
    fi
    if [ -n "$backup_oncalendar" ]; then
        systemctl start vesselstack-backup.timer
    fi
    if [ "$ALERTS_ENABLE" = true ]; then
        systemctl start vesselstack-alerts.timer
    else
        systemctl stop vesselstack-alerts.timer 2>/dev/null || true
    fi
    if [ "$DISPLAYS_ENABLE" = true ]; then
        systemctl restart vesselstack-displays-bridge.service
    else
        systemctl stop vesselstack-displays-bridge.service 2>/dev/null || true
    fi
    if [ "${VESSELSTACK_SKIP_PANEL_RESTART:-false}" != true ]; then
        systemctl restart vesselstack-control-panel.service
    fi
    if [ "$SIGNALK_MODE" = native ]; then
        systemctl restart vesselstack-signalk.service
    fi
    # The stack is started: a boot recovery that rolled back but could not start it (rolled-back-not-started)
    # is resolved, as `vesselstackctl start` does. Kept while a restore is pending; other results stay.
    if [ "$influx_failed" -eq 0 ]; then
        env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
            VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$SBIN_DIR/vesselstackctl" restore-boot-resolve || \
            echo "WARN: could not clear the boot recovery record; 'vesselstackctl start' clears it" >&2
    fi
fi

if [ "$START" -eq 0 ]; then
    # A render-only run never recreates containers. A broker created by an older
    # release (or before displays were enabled) keeps its old configuration and
    # mounts, across reboots too, until the stack is started.
    mosquitto_mounts=$(docker inspect -f \
        '{{range .Mounts}}{{.Destination}}={{.Source}}{{"\n"}}{{end}}' vesselstack-mosquitto \
        2>/dev/null) || mosquitto_mounts=
    if [ -n "$mosquitto_mounts" ] && {
        ! grep -qx "/mosquitto/config=$MOSQUITTO_CONF_DIR" <<<"$mosquitto_mounts" ||
            ! grep -q '^/mosquitto/auth=' <<<"$mosquitto_mounts"
    }; then
        echo "NOTICE: the running Mosquitto container was created by an older configuration and"
        echo "        keeps its old configuration and mounts, also after a reboot, until it is"
        echo "        recreated. New MQTT accounts (displays bridge, displays) and the ACL take"
        echo "        effect only after: sudo vesselstackctl start"
    fi
    if [ "$DISPLAYS_ENABLE" = true ] && ! systemctl is-active --quiet vesselstack-displays-bridge.service; then
        echo "NOTICE: the displays bridge is enabled but not running; start it with: sudo vesselstackctl start"
    fi
fi

if [ "$SECURE_APP_ACCESS" = true ]; then
    python3 -I -B - "$VESSELSTACK_ROOT" <<'PY_GATEWAY'
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from common import vesselstack_auth as auth, config_registry
if not auth.AuthStore(root / "config" / auth.STORE_NAME).passphrase_set():
    raise SystemExit("Set a Control Panel passphrase before enabling secure app access.")
if config_registry.load_effective_chat_endpoint(root)["host"] != "127.0.0.1":
    raise SystemExit("Boat Chat has its own network setting. Set its address to 127.0.0.1 in Boat Chat and retry.")
PY_GATEWAY
    if [ "$START" = 1 ]; then secure_signalk refresh; fi
    install -d -m 0755 "$VESSELSTACK_ROOT/gateway"
    docker run --pull never --rm --network none -v "$SOURCE_ROOT/gateway:/src:ro" \
        -v "$VESSELSTACK_ROOT/gateway:/out" -w /src -e CGO_ENABLED=0 -e GO111MODULE=off \
        "$gateway_builder" go build -trimpath -o /out/vesselstack-gateway main.go
else
    case "$CONTROL_PANEL_HOST" in
        127.*) echo "Control panel (this computer only): http://$CONTROL_PANEL_HOST:$CONTROL_PANEL_PORT" ;;
        *)
            echo "Control panel:"
            env VS_PANEL_HOST="$CONTROL_PANEL_HOST" VS_PANEL_PORT="$CONTROL_PANEL_PORT" \
                python3 -I -B "$VESSELSTACK_ROOT/common/vesselstack_authctl.py" addresses panel </dev/null | sed 's/^/  /' || true ;;
    esac
fi
VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" START="$START" bash "$VESSELSTACK_ROOT/installer/scripts/secure-app-gateway.sh" \
    "$VESSELSTACK_ROOT" "$VESSELSTACK_ROOT/config/vesselstack.env"

# shellcheck source=scripts/lib/access-mode.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/scripts/lib/access-mode.sh"
if [ "$VESSELSTACK_ACCESS_MODE" = strict ]; then
    if ! vs_strict_access_step "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA"; then
        echo "ERROR: strict sign-out is incomplete; the installation is not finished. Follow any step named above, then retry the same install command." >&2
        exit 1
    fi
fi
if [ "$VESSELSTACK_ACCESS_MODE" = easy ]; then
    vs_mdns_step "$OFFLINE" "$SYSTEM_ROOT"
    if ! vs_easy_access_step "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA" "$ACCESS_UPGRADE" \
        "$CONTROL_PANEL_HOST" "$CONTROL_PANEL_PORT"; then
        echo "ERROR: strict sign-out is incomplete; the installation is not finished. Follow any step named above, then retry the same install command." >&2
        exit 1
    fi
fi

# With InfluxDB failed the run is unfinished: the marker stays and the script fails at the end.
if [ "$influx_failed" -eq 0 ]; then
    install_marker_finish
    echo "VesselStack rendered successfully at $VESSELSTACK_ROOT"
fi
echo "Secrets are stored in mode-600 config files and were not printed."
if [ "$NODERED_ENABLE" = true ]; then
    echo "Node-RED editor: http://$NODERED_BIND_ADDRESS:$NODERED_PORT (user admin), dashboards under /dashboard (user crew). Passphrases: sudo grep '^NODERED_.*_PASSWORD=' $VESSELSTACK_ROOT/config/vesselstack.env"
fi
# BEGIN firstrun-check
# Signal K and Home Assistant let the first visitor create the admin/owner account.
# Read-only probe: report unclaimed services, never create accounts, never fail the
# installation. Arguments: SIGNALK_MODE SIGNALK_URL HA_ENABLED(true|false) HOME_ASSISTANT_URL [VESSELSTACK_DATA].
# Home Assistant counts as claimed when <VESSELSTACK_DATA>/homeassistant/.storage/onboarding has "user" done,
# or when /api/onboarding answers 404 (gone after a restart once onboarding is finished) while it is up.
# Retry count and delay can be overridden for tests.
firstrun_account_check() {
    local sk_mode=${1:-} sk_url=${2:-} ha_enabled=${3:-false} ha_url=${4:-} ha_data=${5:-}
    local attempts=${VESSELSTACK_FIRSTRUN_ATTEMPTS:-6} delay=${VESSELSTACK_FIRSTRUN_DELAY:-5}
    local body state i

    # Prints unclaimed, claimed, nosecurity, indeterminate (valid JSON without a usable
    # answer; not retried) or unknown (no JSON body; retried) for a body read from stdin.
    firstrun_classify() {
        python3 -I -c '
import json, sys
kind = sys.argv[1]
try:
    data = json.load(sys.stdin)
except Exception:
    print("unknown"); sys.exit(0)
if kind == "signalk":
    if not isinstance(data, dict):
        print("indeterminate"); sys.exit(0)
    # Signal K 2.x (tokensecurity getLoginStatus) adds noUsers: true only while security has
    # no users and otherwise omits it; authenticationRequired is true whenever security is on.
    # The no-security handler answers authenticationRequired: false without noUsers.
    value = data.get("noUsers")
    required = data.get("authenticationRequired")
    if value is True:
        print("unclaimed")
    elif value is False or ("noUsers" not in data and required is True):
        print("claimed")
    elif "noUsers" not in data and required is False:
        print("nosecurity")
    else:
        print("indeterminate")
elif kind == "homeassistant-storage":
    # <HA config>/.storage/onboarding: {"data": {"done": ["user", ...]}}. Only "user" done proves an owner;
    # anything else is unknown here and the caller falls back to the HTTP probe.
    inner = data.get("data") if isinstance(data, dict) else None
    done = inner.get("done") if isinstance(inner, dict) else None
    print("claimed" if isinstance(done, list) and "user" in done else "unknown")
else:
    steps = [s for s in data if isinstance(s, dict) and s.get("step") == "user"] if isinstance(data, list) else []
    if not steps:
        print("unknown")
    else:
        print("claimed" if steps[0].get("done") is True else "unclaimed")
' "$1" 2>/dev/null || echo unknown
    }

    # True when Home Assistant at BASE is demonstrably up: /api/ answers 401 or 200, or /manifest.json 200.
    firstrun_ha_up() {
        local code
        code=$(curl --silent --max-time 5 -o /dev/null -w '%{http_code}' "$1/api/" 2>/dev/null) || true
        case "$code" in 200|401) return 0 ;; esac
        code=$(curl --silent --max-time 5 -o /dev/null -w '%{http_code}' "$1/manifest.json" 2>/dev/null) || true
        [ "$code" = 200 ]
    }

    # Probe URL until it answers with a parsed JSON body or the attempts run out; only an
    # unreachable service or a non-JSON body (unknown) is retried. Home Assistant: the onboarding
    # storage first (readable as root), and a 404 from a Home Assistant that is up means claimed.
    firstrun_probe() {
        local kind=$1 url=$2 out code storage=${ha_data:+$ha_data/homeassistant/.storage/onboarding}
        state=unknown
        if [ "$kind" = homeassistant ] && [ -n "$storage" ] && [ -r "$storage" ] \
            && [ "$(firstrun_classify homeassistant-storage < "$storage")" = claimed ]; then
            state=claimed
            return 0
        fi
        i=0
        while [ "$i" -lt "$attempts" ]; do
            i=$((i + 1))
            out=$(curl --silent --max-time 5 -w '\n%{http_code}' "$url" 2>/dev/null) || true
            code=${out##*$'\n'}
            case "$code" in
                2??)
                    state=$(printf '%s' "${out%$'\n'*}" | firstrun_classify "$kind")
                    [ "$state" != unknown ] && return 0 ;;
                404)
                    if [ "$kind" = homeassistant ] && firstrun_ha_up "${url%/api/onboarding}"; then
                        state=claimed
                        return 0
                    fi ;;
            esac
            [ "$i" -lt "$attempts" ] && sleep "$delay"
        done
        return 0
    }

    firstrun_report() {
        local name=$1 url=$2
        case "$state" in
            unclaimed)
                echo "WARNING: $name has no owner account yet: $url"
                echo "         The first person to open it becomes the owner. Use a trusted device now."
                echo "         To see which address to open, run sudo vesselstackctl claim" ;;
            claimed) echo "$name: owner account already exists." ;;
            nosecurity)
                echo "WARNING: $name has no security enabled: anyone on the network can change settings ($url)."
                echo "         Open it now from a trusted device and enable security with an admin account." ;;
            indeterminate) echo "Note: could not confirm whether $name has an owner account ($url answered, but not in a form VesselStack recognizes); open it now from a trusted device and create one if asked." ;;
            *) echo "Note: could not confirm whether $name has an owner account ($url unreachable or gave no JSON answer); open it now from a trusted device and create one if asked." ;;
        esac
    }

    case "$sk_mode" in
        docker)
            if [ -n "$sk_url" ]; then
                firstrun_probe signalk "${sk_url%/}/skServer/loginStatus"
                firstrun_report "Signal K" "${sk_url%/}"
            fi ;;
        native)
            echo "Reminder: if Signal K has no admin account yet, the first person to open ${sk_url:-the Signal K web UI} becomes the owner; create it now from a trusted device." ;;
    esac
    if [ "$ha_enabled" = true ] && [ -n "$ha_url" ]; then
        firstrun_probe homeassistant "${ha_url%/}/api/onboarding"
        firstrun_report "Home Assistant" "${ha_url%/}"
    fi
    return 0
}

# Ask Signal K once for the shared read-only device token (README "Signal K read token") when it is
# needed and nothing is under way: security on, no read-only guest access, device requests allowed,
# no SIGNALK_READ_TOKEN, no request pending and none denied. Never blocks or fails the installation.
# Arguments: SIGNALK_MODE SIGNALK_URL HAS_TOKEN(set|empty). The token value never travels as an argument.
# install.sh holds the lifecycle lock here; vesselstackctl inherits it via VESSELSTACK_LIFECYCLE_LOCK_FD.
signalk_token_kickoff() {
    local sk_mode=${1:-} sk_url=${2:-} has_token=${3:-}
    local state_dir=${VESSELSTACK_SK_TOKEN_DIR:-${SYSTEM_ROOT:-}/var/lib/vesselstack/signalk-token}
    local ctl=${VESSELSTACK_CTL:-${SYSTEM_ROOT:-}/usr/local/sbin/vesselstackctl}
    local body needed rc=0
    case "$sk_mode" in
        docker|native) ;;
        existing)
            [ -n "$has_token" ] || echo "Hint: if your Signal K server requires login, give VesselStack read access with: sudo vesselstackctl signalk-token request"
            return 0 ;;
        *) return 0 ;;
    esac
    [ -z "$has_token" ] && [ -n "$sk_url" ] || return 0
    [ ! -e "$state_dir/pending.json" ] || return 0
    [ ! -e "$state_dir/declined" ] || return 0
    body=$(curl --fail --silent --max-time 5 "${sk_url%/}/skServer/loginStatus" 2>/dev/null) || return 0
    needed=$(printf '%s' "$body" | python3 -I -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    d = None
ok = isinstance(d, dict) and d.get("authenticationRequired") is True \
    and d.get("readOnlyAccess") is False and d.get("allowDeviceAccessRequests") is True
print("yes" if ok else "no")
' 2>/dev/null) || return 0
    [ "$needed" = yes ] || return 0
    echo "Signal K requires login: asking it for a read-only VesselStack token (approve it in the Signal K admin UI)."
    "$ctl" signalk-token request || rc=$?
    # 0 = token saved or not needed, 3 = waiting for the owner's approval (the timer collects it).
    [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ] || echo "Note: the Signal K token request did not complete (exit $rc); the installation continues. Retry with: sudo vesselstackctl signalk-token request"
    return 0
}
# END firstrun-check

# Home Assistant history in InfluxDB (`vesselstackctl ha-influx`, opt-in): the installer only checks and reports, warn-only.
# It cannot create the entry (that needs a Home Assistant administrator's token) and never writes the filters package.
ha_influx_installer_check() {
    local ctl=${VESSELSTACK_CTL:-${SYSTEM_ROOT:-}/usr/local/sbin/vesselstackctl} out
    component_disabled homeassistant && return 0
    [ -x "$ctl" ] || return 0
    out=$("$ctl" ha-influx check 2>&1) || true
    [ -z "$out" ] || printf '%s\n' "$out"
    if [ "$HOMEASSISTANT_INFLUXDB" = true ] && grep -q 'no InfluxDB entry' <<<"$out"; then
        echo "run: sudo vesselstackctl ha-influx enable"
    fi
    return 0
}
ha_influx_installer_check || true

# BEGIN account-setup
# Home Assistant and managed Signal K give the owner account to whoever opens them first. On a first
# installation with someone at the keyboard, the installer's last question waits for those accounts, with a
# way to carry on without them. Every other run (unattended, update, restore) only warns. It asks
# `vesselstackctl claim`, never creates anything and never fails the installation.
# Argument: 1 for a first installation.
account_setup_step() {
    local fresh=${1:-0} ctl=${VESSELSTACK_CTL:-${SYSTEM_ROOT:-}/usr/local/sbin/vesselstackctl}
    local attempts=${VESSELSTACK_FIRSTRUN_ATTEMPTS:-12} delay=${VESSELSTACK_FIRSTRUN_DELAY:-5}
    local exposed=0 ask=0 rc=0 i=0 answer report
    # Only services that others on the network can reach are worth stopping for.
    [ "$SECURE_APP_ACCESS" != true ] || return 0
    case "$SIGNALK_MODE" in docker|native) exposed=1 ;; esac
    if ! component_disabled homeassistant; then
        case "$HOMEASSISTANT_BIND_ADDRESS" in 127.*|localhost|::1) ;; *) exposed=1 ;; esac
    fi
    [ "$exposed" -eq 1 ] && [ -x "$ctl" ] || return 0
    account_claim() {
        rc=0
        report=$(env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
            VESSELSTACK_SYSTEM_ROOT="${SYSTEM_ROOT:-}" "$ctl" claim 2>&1) || rc=$?
    }
    account_claim
    if [ "$fresh" -eq 1 ] && vs_prompt_open; then ask=1; fi
    if [ "$ask" -eq 1 ]; then
        # 2 = no answer yet: Home Assistant can take a while on its first start.
        while [ "$rc" -eq 2 ] && [ "$i" -lt "$attempts" ]; do
            i=$((i + 1))
            sleep "$delay"
            account_claim
        done
        i=0
        while [ "$rc" -ne 0 ] && [ "$i" -lt 20 ]; do
            i=$((i + 1))
            printf '\nLast step: create the owner accounts\n%s\n' "$report"
            printf 'Create them now from a phone or computer on this network, then press Enter to check again.\n'
            printf 'To finish without them, type continue: '
            # End of input or no answer in time carries on; the warning below still says what is open.
            answer=
            IFS= read -r -t "${VESSELSTACK_PROMPT_TIMEOUT:-300}" -u "$VS_PROMPT_FD" answer || { echo; break; }
            [ "${answer%$'\r'}" != continue ] || break
            account_claim
        done
        vs_prompt_close
    fi
    case "$rc" in
        0) [ "$ask" -eq 0 ] || printf '%s\n' "$report" ;;
        1)
            printf '\n!!! WARNING: OWNER ACCOUNTS ARE MISSING !!!\n%s\n' "$report" >&2
            printf 'Anyone on this network can take control of these services. Create the accounts now; check with: sudo vesselstackctl claim\n' >&2 ;;
        *)
            [ "$fresh" -eq 0 ] || printf '\nWARNING: could not confirm that the owner accounts exist. Check with: sudo vesselstackctl claim\n' >&2 ;;
    esac
    return 0
}
# END account-setup

# BEGIN n2k-receipt
# One bounded, passive NMEA 2000 delivery receipt after the stack has started (docs/REFERENCE.md "NMEA 2000 delivery
# check"): `vesselstackctl nmea2000 verify` with its default 3 checks, under the lifecycle lock this installer already
# holds (VESSELSTACK_LIFECYCLE_LOCK_FD, so it never waits). It runs after the install-in-progress marker is removed:
# the installation or update has finished and is kept, whatever the receipt says. It only reports. It never fails,
# rolls back or restores, never starts or restarts anything (the owner's own Signal K least of all), sends no CAN
# frame and changes no setting. No data is never a pass.
# Arguments: FROM (the release this run started from, or none), BACKUP (the pre-update backup; empty when none was
# taken), FINISHED (1 when the installation finished).
n2k_receipt_step() {
    local from=${1:-none} backup=${2:-} finished=${3:-0}
    local ctl=${VESSELSTACK_CTL:-${SYSTEM_ROOT:-}/usr/local/sbin/vesselstackctl}
    local limit=${VESSELSTACK_N2K_RECEIPT_TIMEOUT:-180} rc=0 cycled=0 reason=''
    # The same rule as vesselstackctl can_delivery_applies.
    if [ "${SOCKETCAN_ENABLE:-false}" != true ] || component_disabled signalk \
        || ! [[ ${SIGNALK_MODE:-existing} =~ ^(docker|native|existing)$ ]]; then
        echo "NMEA 2000 delivery receipt: NOT APPLICABLE (SocketCAN is off or Signal K is not used)"
        return 0
    fi
    # A restore runs this installer inside its own time limit and readiness check, where a slow receipt could
    # only do harm: it is left to the owner.
    if [ -n "${VESSELSTACK_RESTORE_ID:-}" ]; then
        echo "NMEA 2000 delivery receipt: NOT VERIFIED (not checked during a restore). Once it has finished, with engines or instruments on: sudo vesselstackctl nmea2000 verify"
        return 0
    fi
    if [ "$finished" -ne 1 ]; then
        echo "NMEA 2000 delivery receipt: NOT VERIFIED (the installation has not finished, so nothing was checked)"
        return 0
    fi
    # 0.22.1 and older stopped vesselstack-socketcan.service for the backup an update takes, which took the CAN
    # interface down and up once before this release was installed (CHANGELOG "Operational impact"). Said, not assumed
    # harmless: the owner's own Signal K may have lost its NMEA 2000 data since then.
    if [ "${SIGNALK_MODE:-existing}" = existing ] && [ -n "$backup" ] && [[ $from =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
        && [ "$(printf '%s\n' "$from" 0.22.1 | sort -V | head -n 1)" = "$from" ]; then
        cycled=1
        echo "NOTE: VesselStack $from took the backup before this update, and that took the CAN interface down and up once. Your own Signal K server may have stopped receiving NMEA 2000 data since then. The receipt below checks it."
    fi
    [[ $limit =~ ^[1-9][0-9]{0,2}$ ]] && [ "$limit" -le 600 ] || limit=180
    if [ -x "$ctl" ]; then
        echo "Checking that NMEA 2000 data reaches Signal K (listens only, sends nothing; usually under a minute)..."
        env VESSELSTACK_ROOT="$VESSELSTACK_ROOT" VESSELSTACK_ENV="$VESSELSTACK_ROOT/config/vesselstack.env" \
            VESSELSTACK_SYSTEM_ROOT="${SYSTEM_ROOT:-}" timeout -k 10 "$limit" "$ctl" nmea2000 verify </dev/null || rc=$?
    else
        rc=127
    fi
    # vesselstackctl nmea2000 verify: 0 PASS or NOT APPLICABLE, 3 NOT VERIFIED, 4 DEGRADED (it printed the receipt).
    # Anything else means the check did not run or finish: 1 a pending restore or a lock error, 2 usage, 75 a busy
    # lifecycle lock, 124 or 137 this time limit, 126 or 127 no vesselstackctl to run.
    case "$rc" in
        0) return 0 ;;
        3|4) ;;
        75) reason="another VesselStack operation held the lifecycle lock" ;;
        124|137) reason="it did not finish within $limit s" ;;
        126|127) reason="vesselstackctl could not be run" ;;
        *) reason="the check did not run (exit $rc)" ;;
    esac
    if [ -n "$reason" ]; then
        echo "NMEA 2000 delivery receipt: NOT VERIFIED ($reason; nothing was restarted). With engines or instruments on, run: sudo vesselstackctl nmea2000 verify"
    fi
    if [ "$rc" -eq 4 ]; then
        echo "WARNING: NMEA 2000 data is not reaching Signal K (receipt DEGRADED above). The installation finished and is kept. Do not restore or roll back for this: an older release takes the CAN interface down and up again. Nothing was restarted." >&2
    else
        echo "The installation finished and is kept; this receipt does not change that."
    fi
    if [ "$cycled" -eq 1 ]; then
        echo "Recovery: with engines or instruments on, check that your Signal K shows fresh NMEA 2000 data. If it has stopped, restart your own Signal K server yourself, and only when the boat is docked and a pause of its data is safe. VesselStack does not restart it. Then check again: sudo vesselstackctl nmea2000 verify"
    fi
    return 0
}
# END n2k-receipt

if [ "$START" -eq 1 ]; then
    firstrun_ha_enabled=true
    component_disabled homeassistant && firstrun_ha_enabled=false
    firstrun_account_check "$SIGNALK_MODE" "$SIGNALK_URL" "$firstrun_ha_enabled" "$HOME_ASSISTANT_URL" "${VESSELSTACK_DATA:-}" || true
    account_setup_step "$install_fresh"
    signalk_token_kickoff "$SIGNALK_MODE" "$SIGNALK_URL" "${SIGNALK_READ_TOKEN:+set}" || true
    # After the services started and the marker is gone (with InfluxDB failed the run is unfinished: not checked).
    n2k_receipt_step "$install_from" "$install_backup" "$([ "$influx_failed" -eq 0 ] && echo 1 || echo 0)" || true
    if [ "$firstrun_ha_enabled" = true ]; then
        echo "Optional: ready-made Home Assistant sensors and a dashboard for this boat: sudo vesselstackctl ha-setup plan (then apply). Never run automatically."
    fi
fi

socketcan_install_warning
if [ "$influx_failed" -ne 0 ]; then
    echo "ERROR: InfluxDB did not start or could not be set up, so history is not being recorded. Everything that does not need it was started, and the installation is not finished. Check: sudo vesselstackctl logs containers, then run the same install command again." >&2
    exit 1
fi
