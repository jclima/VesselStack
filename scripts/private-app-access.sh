#!/bin/bash
# Lifecycle helper for the private Dockge/Uptime Kuma gateway.
# The API creates private.pending before calling prepare and owns the final
# pending -> enabled rename after systemd has been enabled successfully.
set -euo pipefail
umask 077

root=${1:?application root}
action=${2:?prepare or disable}
bind=${3:-}
system_root=${VESSELSTACK_SYSTEM_ROOT:-}
cfg="$system_root/etc/vesselstack-gateway"
units="$system_root/etc/systemd/system"
bin="$system_root/usr/local/libexec/vesselstack-gateway"
envfile="$root/config/vesselstack.env"
builder='golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59'

die() { echo "private app access: $*" >&2; exit 1; }

is_private_config() {
    [[ -f "$cfg/config.json" ]] || return 1
    python3 -I - "$cfg/config.json" <<'PY'
import json, sys
try:
    raise SystemExit(0 if json.load(open(sys.argv[1])).get("private_only") is True else 1)
except (OSError, ValueError, TypeError, KeyError):
    raise SystemExit(1)
PY
}

[[ "$action" == prepare || "$action" == disable ]] || die "usage: $0 ROOT prepare BIND | ROOT disable"
install -d -m 0700 "$cfg"

if [[ -f "$cfg/config.json" ]] && ! is_private_config; then
    die "an existing full secure-app gateway is present; disable it from Secure app access first"
fi

if [[ "$action" == disable ]]; then
    # This path is intentionally tolerant of an interrupted prepare.  Keep the
    # CA and stable .local name so re-enabling does not invalidate trust.
    exec 9>"$cfg/lock"
    flock 9
    # A download or build can fail before any units have been installed.
    installed=()
    for unit in vesselstack-gateway-renew.timer vesselstack-gateway.service; do
        if [[ -f "$units/$unit" ]]; then installed+=("$unit"); fi
    done
    if (( ${#installed[@]} )); then systemctl disable --now "${installed[@]}"; fi
    rm -f -- "$cfg/config.json" "$cfg/server.key" "$cfg/server.crt" \
        "$bin" "$system_root/usr/local/libexec/vesselstack-gateway-ready" \
        "$units/vesselstack-gateway.service" "$units/vesselstack-gateway-renew.service" \
        "$units/vesselstack-gateway-renew.timer"
    systemctl daemon-reload
    exit 0
fi

[[ -f "$cfg/private.pending" ]] || die "private.pending must be created by the lifecycle API before prepare"
[[ "$(python3 -I "$root/common/env_file.py" get "$envfile" SECURE_APP_ACCESS)" == false ]] || die "private app access requires SECURE_APP_ACCESS=false"
[[ "$bind" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "a private IPv4 bind address is required"

# shellcheck source=lib/apps-addons.sh
source "$root/installer/scripts/lib/apps-addons.sh"
vs_addon_check_engine

if [[ ! -x /usr/bin/avahi-publish || ! -x /usr/sbin/avahi-daemon ]]; then
    command -v apt-get >/dev/null 2>&1 || die "avahi-daemon and avahi-utils are required"
    DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 \
        -o Acquire::https::Timeout=10 --no-remove install -y --no-install-recommends avahi-daemon avahi-utils </dev/null \
        || die "could not install avahi-daemon and avahi-utils"
fi

# Resolve the exact release pin through the same offline resolver as install.sh;
# never build with a floating tag. An online pull is allowed only to obtain that
# exact pin; the compiler container itself always has --network none.
if ! docker image inspect "$builder" >/dev/null 2>&1; then
    resolver="$root/installer/scripts/lib/resolve-offline-image.py"
    [[ -f "$resolver" ]] || resolver="$root/scripts/lib/resolve-offline-image.py"
    resolved=''
    if [[ -f "$resolver" ]]; then resolved=$(python3 -I -B "$resolver" "$builder" 2>/dev/null || true); fi
    if [[ "$resolved" =~ ^sha256:[a-f0-9]{64}$ ]]; then
        builder="$resolved"
    elif [[ "${VESSELSTACK_OFFLINE:-false}" == true ]]; then
        die "offline private app access requires the verified gateway builder image"
    else
        docker pull "$builder" >/dev/null || die "could not obtain the pinned gateway builder"
    fi
fi

source_dir="$root/installer/gateway"
[[ -d "$source_dir" ]] || source_dir="$root/gateway"
[[ -f "$source_dir/main.go" ]] || die "gateway source is missing"
install -d -m 0755 "$root/gateway"
docker run --pull never --rm --network none \
    -v "$source_dir:/src:ro" -v "$root/gateway:/out" -w /src \
    -e CGO_ENABLED=0 -e GO111MODULE=off "$builder" \
    go build -trimpath -o /out/vesselstack-gateway main.go

START=1 VESSELSTACK_SYSTEM_ROOT="$system_root" bash "$root/installer/scripts/secure-app-gateway.sh" \
    "$root" "$envfile" private "$bind"
