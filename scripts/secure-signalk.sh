#!/bin/bash
# Keep the host-published Signal K port private to this boat computer.
#
# `on` installs the boot guard and applies the last verified Docker bridge (if
# any).  `refresh` is deliberately a separate operation: it is called after
# Docker has started and is the only operation which asks Docker for a bridge.
set -euo pipefail

root=${1:?VesselStack root is required}
mode=${2:?expected Signal K mode}
action=${3:?expected on, off, or refresh}
system_root=${VESSELSTACK_SYSTEM_ROOT:-}
state_dir="$system_root/var/lib/vesselstack/secure-signalk"
bridge_file="$state_dir/bridge-name"
rules_file="$state_dir/rules.nft"
unit_dir="$system_root/etc/systemd/system"
unit="$unit_dir/vesselstack-secure-signalk.service"
nft_bin=nft
docker_bin=docker
systemctl_bin=systemctl
table='vesselstack_signalk'

die() { echo "secure-signalk: $*" >&2; exit 1; }
valid_bridge() { [[ ${1:-} =~ ^[a-zA-Z0-9_.-]{1,15}$ && ${1:-} != lo ]]; }

write_rules() {
    local bridge=${1:-}
    local tmp
    tmp=$(mktemp "$state_dir/rules.XXXXXX")
    {
        echo "add table inet $table"
        echo "delete table inet $table"
        echo "add table inet $table"
        echo "add chain inet $table input { type filter hook input priority -300; policy accept; }"
        echo "add rule inet $table input iifname \"lo\" tcp dport 8123 accept"
        echo "add rule inet $table input tcp dport 8123 drop"
        if [[ $mode != existing ]]; then
            echo "add rule inet $table input iifname \"lo\" tcp dport 3000 accept"
            if [[ -n $bridge ]]; then
                printf 'add rule inet %s input iifname "%s" tcp dport 3000 accept\n' "$table" "$bridge"
            fi
            echo "add rule inet $table input tcp dport 3000 drop"
        fi
    } >"$tmp"
    # nft consumes the complete transaction; replacing the table is atomic.
    "$nft_bin" -f "$tmp"
    mv -f "$tmp" "$rules_file"
}

refresh_bridge() {
    local inspected bridge id
    [[ $mode != existing ]] || { write_rules ''; return; }
    inspected=$("$docker_bin" network inspect vesselstack_default \
        --format '{{.Id}} {{index .Options "com.docker.network.bridge.name"}}' 2>/dev/null || true)
    id=${inspected%% *}
    bridge=${inspected#* }
    [[ $inspected != "$bridge" ]] || bridge=''
    [[ $bridge == '<no value>' ]] && bridge=''
    if ! valid_bridge "$bridge"; then
        if [[ $id =~ ^[a-fA-F0-9]{12,64}$ ]]; then bridge="br-${id:0:12}"; else bridge=''; fi
    fi
    if [[ -n $bridge ]] && ! valid_bridge "$bridge"; then bridge=''; fi
    install -d -m 0750 "$state_dir"
    if [[ -n $bridge ]]; then printf '%s\n' "$bridge" >"$bridge_file"; else : >"$bridge_file"; fi
    write_rules "$bridge"
    echo "secure-signalk: refreshed" >&2
}

case $action in
    on)
        install -d -m 0750 "$state_dir" "$unit_dir"
        bridge=''
        [[ -r $bridge_file ]] && bridge=$(<"$bridge_file")
        valid_bridge "$bridge" || bridge=''
        write_rules "$bridge"
        sed "s|@ROOT@|$root|g" "$root/installer/systemd/vesselstack-secure-signalk.service.in" >"$unit"
        chmod 0644 "$unit"
        "$systemctl_bin" daemon-reload
        "$systemctl_bin" enable vesselstack-secure-signalk.service
        ;;
    refresh)
        refresh_bridge
        ;;
    off)
        # The transaction only deletes our table; it never touches Docker's
        # chains or any other VesselStack firewall table.
        printf 'add table inet %s\ndelete table inet %s\n' "$table" "$table" | "$nft_bin" -f -
        "$systemctl_bin" disable --now vesselstack-secure-signalk.service || true
        rm -f "$unit" "$bridge_file" "$rules_file"
        rmdir "$state_dir" 2>/dev/null || true
        "$systemctl_bin" daemon-reload || true
        ;;
    *) die "usage: $0 ROOT MODE on|off|refresh" ;;
esac
