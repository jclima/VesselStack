#!/bin/bash
# Check or recover the owner data file AS THE SERVICE USER.
#
# Usage: owner-data.sh ENV_FILE status [--json] | check | plan [--snapshot NAME] | recover [--snapshot NAME]
#
# Root never opens or moves anything in the state directory: every database and file
# operation is boat-chat/owner_store.py, run like the systemd units run it. This script
# stops nothing; `vesselstackctl owner-data recover` stops the writers first.

set -euo pipefail

usage() {
    echo "Usage: owner-data.sh ENV_FILE status [--json]|check|plan [--snapshot NAME]|recover [--snapshot NAME]" >&2
    exit 2
}

ENV_FILE=${1:-}
if [ -z "$ENV_FILE" ] || [ ! -r "$ENV_FILE" ] || [ "$#" -lt 2 ]; then usage; fi
shift
case "$1" in
    status|check|plan|recover) ;;
    *) usage ;;
esac

# Pure bash (no dirname): the directory of this script, "." when it was run by bare name.
case ${BASH_SOURCE[0]} in */*) vs_script_dir=${BASH_SOURCE[0]%/*} ;; *) vs_script_dir=. ;; esac
# shellcheck source=scripts/lib/env-load.sh
source "$vs_script_dir/lib/env-load.sh"
vs_load_env "$ENV_FILE"
: "${VESSELSTACK_ROOT:?Missing VESSELSTACK_ROOT}"
: "${VESSELSTACK_DATA:?Missing VESSELSTACK_DATA}"
: "${VESSELSTACK_USER:?Missing VESSELSTACK_USER}"

STATE_DIR="$VESSELSTACK_DATA/boat-chat"
PYTHON="$VESSELSTACK_ROOT/boat-chat/.venv/bin/python"
SCRIPT="$VESSELSTACK_ROOT/boat-chat/owner_store.py"
CHAT_ENV="$VESSELSTACK_ROOT/config/boat-chat.env"

fail() { echo "owner data: $*" >&2; exit 1; }

[ -x "$PYTHON" ] || fail "the Python environment is missing ($PYTHON)"
[ -r "$SCRIPT" ] || fail "$SCRIPT is missing"
[ -d "$STATE_DIR" ] || fail "the state directory $STATE_DIR does not exist"
service_uid=$(id -u "$VESSELSTACK_USER" 2>/dev/null) || fail "service user $VESSELSTACK_USER does not exist"
service_gid=$(id -g "$VESSELSTACK_USER")

environment=(PATH=/usr/local/bin:/usr/bin:/bin HOME=/nonexistent PYTHONDONTWRITEBYTECODE=1
    "BOAT_CHAT_STATE_DIR=$STATE_DIR" "BOAT_CHAT_ENV=$STATE_DIR/boat-chat.env")
# Same rule as memory-index.sh: the path comes from the env file the units load, read
# without sourcing it. A dropped path would look at, or recover, the wrong file.
owner_db=''
if [ -r "$CHAT_ENV" ]; then
    owner_db=$(grep -E "^BOAT_CHAT_OWNER_DB=" "$CHAT_ENV" 2>/dev/null | tail -n 1 | cut -d= -f2- || true)
    owner_db=${owner_db#\'}; owner_db=${owner_db%\'}; owner_db=${owner_db#\"}; owner_db=${owner_db%\"}
fi
if [ -n "$owner_db" ]; then
    [[ "$owner_db" =~ ^[A-Za-z0-9._/@:+-]+$ ]] || fail "BOAT_CHAT_OWNER_DB in $CHAT_ENV is not a plain path"
    environment+=("BOAT_CHAT_OWNER_DB=$owner_db")
fi

run_as_service_user() {
    if [ "$(id -u)" -ne 0 ]; then
        [ "$(id -u)" -eq "$service_uid" ] || fail "run as root or as $VESSELSTACK_USER"
        "$@"
    elif command -v runuser >/dev/null 2>&1; then
        runuser -u "$VESSELSTACK_USER" -- "$@"
    elif command -v setpriv >/dev/null 2>&1; then
        setpriv --reuid="$service_uid" --regid="$service_gid" --init-groups -- "$@"
    else
        fail "neither runuser nor setpriv is available to drop privileges"
    fi
}

# A neutral working directory the service user can always enter.
cd /
run_as_service_user env -i "${environment[@]}" "$PYTHON" "$SCRIPT" "$@"
