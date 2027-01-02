#!/bin/bash
# Configure explicitly enabled marine hardware after probing it.
#
# Exit status: 0 done; 1 a setting is invalid (nothing was changed); 3 SocketCAN needs the owner: the interface is
# up at other settings or they cannot be read, the adapter is missing, the unit did not start, or the unit template
# is not the one this script renders. With 3 the CAN interface was neither taken down nor brought up by this script,
# and the callers (vesselstackctl start, the installer) start everything else and end with a warning.

set -euo pipefail

ENV_FILE=${1:-/opt/vesselstack/config/vesselstack.env}
# Pure bash (no dirname): the directory of this script, "." when it was run by bare name.
case ${BASH_SOURCE[0]} in */*) vs_script_dir=${BASH_SOURCE[0]%/*} ;; *) vs_script_dir=. ;; esac
# shellcheck source=scripts/lib/env-load.sh
source "$vs_script_dir/lib/env-load.sh"
vs_load_env "$ENV_FILE"
SYSTEMD_DIR="${VESSELSTACK_SYSTEM_ROOT:-}/etc/systemd/system"
CAN_UNIT=vesselstack-socketcan.service
# The unit starts the interface through this helper (installed by install.sh outside the application folder).
CAN_LINK_HELPER=/usr/local/libexec/vesselstack/socketcan-link.py
# With SIGNALK_MODE=existing this drop-in replaces the start and stop commands of whatever unit file is in place,
# including one that an older release or a restored backup puts back (they neither write nor remove it).
CAN_DROPIN_DIR="$SYSTEMD_DIR/$CAN_UNIT.d"
CAN_DROPIN="$CAN_DROPIN_DIR/50-vesselstack-keep-can-link.conf"
CAN_ATTENTION=3

can_attention() { printf 'WARNING SocketCAN: %s\n' "$*" >&2; }

# Settings that cannot be right stop here, before anything is changed.
socketcan_validate() {
    [[ "${SOCKETCAN_INTERFACE:-}" =~ ^v?can[0-9]{1,3}$ ]] || { echo "Invalid SOCKETCAN_INTERFACE" >&2; exit 1; }
    case "${VESSELSTACK_CAN_CREATE_VCAN:-false}" in
        true|false) ;;
        *) echo "VESSELSTACK_CAN_CREATE_VCAN must be true or false" >&2; exit 1 ;;
    esac
    case "${SIGNALK_MODE:-existing}" in
        existing|docker|native) ;;
        *) echo "Invalid SIGNALK_MODE: ${SIGNALK_MODE:-}" >&2; exit 1 ;;
    esac
    case "$SOCKETCAN_INTERFACE" in
        vcan*) ;;
        *) case "${SOCKETCAN_BITRATE:-}" in ''|*[!0-9]*) echo "Invalid SOCKETCAN_BITRATE" >&2; exit 1 ;; esac ;;
    esac
    command -v ip >/dev/null || { echo "SocketCAN requires the ip command" >&2; exit 1; }
}

# The template must be this release's: one from another release (an update that did not finish) would render a unit
# that takes the interface down to start it, or leave placeholders in it.
socketcan_template_ok() {
    local template=$1 placeholder
    [ -f "$template" ] || return 1
    for placeholder in @CAN_INTERFACE@ @CAN_HELPER_ARGS@ @CAN_EXEC_STOP@ @CAN_PRE_MODPROBE@ @CAN_PRE_CREATE@; do
        grep -qF -- "$placeholder" "$template" || return 1
    done
    if grep -qF -- '@CAN_LINK_ARGS@' "$template"; then return 1; fi
    return 0
}

# The rendered unit starts through the helper, once, and never takes the interface down to start it.
socketcan_rendered_ok() {
    local file=$1 start_line=$2
    if grep -q '@CAN_' "$file"; then return 1; fi
    grep -qxF -- "$start_line" "$file" || return 1
    [ "$(grep -c '^ExecStart=' "$file")" = 1 ] || return 1
    if grep -Eq '^ExecStart(Pre|Post)?=.* down( |$)' "$file"; then return 1; fi
    return 0
}

# Writes the drop-in atomically. Arguments: the modprobe and create lines, and the ExecStart line.
socketcan_write_dropin() {
    local tmp
    install -d -m 0755 "$CAN_DROPIN_DIR" || return 1
    tmp=$(mktemp "$CAN_DROPIN_DIR/.keep-can-link.XXXXXX") || return 1
    if ! printf '%s\n' \
        "# Written by VesselStack (configure-hardware.sh) because SIGNALK_MODE=existing: the Signal K server that reads" \
        "# $SOCKETCAN_INTERFACE is not VesselStack's. It replaces the start and stop commands of the unit file in place, also" \
        "# one that an older release or a restored backup put back: stopping the unit never takes the interface down, and" \
        "# starting it leaves an interface that is already up as it is. VesselStack 0.22.1 and older neither write nor" \
        "# remove it. configure-hardware.sh removes it in the docker and native modes, and so does vesselstackctl uninstall." \
        "[Service]" \
        "RestartPreventExitStatus=3" \
        "ExecStartPre=" \
        "ExecStartPre=$1" \
        "ExecStartPre=$2" \
        "ExecStart=" \
        "$3" \
        "ExecStop=" > "$tmp" || ! chmod 0644 "$tmp" || ! mv -f -- "$tmp" "$CAN_DROPIN"; then
        rm -f -- "$tmp"
        return 1
    fi
}

# Renders and starts the unit. Returns 3 (after a WARNING) when SocketCAN needs the owner; never takes the interface
# down or up itself. It runs with errexit off (the caller tests it), so every step checks its own result.
socketcan_configure() {
    local iface=$SOCKETCAN_INTERFACE pre_modprobe=/bin/true pre_create=/bin/true exec_stop start_line template tmp
    local sysnet=${VESSELSTACK_SYS_CLASS_NET:-/sys/class/net} helper status out rc=0
    local -a helper_args=()
    case "$iface" in
        vcan*)
            # Virtual CAN has no bitrate and no "type can": never pass them.
            if [ "${VESSELSTACK_CAN_CREATE_VCAN:-false}" = true ]; then
                # The leading "-" tolerates an interface that already exists.
                pre_modprobe="-/usr/sbin/modprobe vcan"
                pre_create="-/usr/sbin/ip link add dev $iface type vcan"
            elif [ ! -e "$sysnet/$iface" ]; then
                can_attention "Virtual CAN interface not found: $iface (create it with 'ip link add dev $iface type vcan' or set VESSELSTACK_CAN_CREATE_VCAN=true). The SocketCAN unit was not changed."
                return "$CAN_ATTENTION"
            fi
            ;;
        *)
            helper_args=(--bitrate "$SOCKETCAN_BITRATE" --restart-ms 100)
            if [ ! -e "$sysnet/$iface" ]; then
                can_attention "SocketCAN interface not detected: $iface (is the CAN adapter connected?). The SocketCAN unit was not changed."
                return "$CAN_ATTENTION"
            fi
            ;;
    esac
    helper="${VESSELSTACK_SYSTEM_ROOT:-}$CAN_LINK_HELPER"
    if [ ! -f "$helper" ]; then
        can_attention "Missing the link helper $CAN_LINK_HELPER; rerun the installer. The SocketCAN unit was not changed."
        return "$CAN_ATTENTION"
    fi
    start_line="ExecStart=/usr/bin/python3 -I $CAN_LINK_HELPER up $iface${helper_args[*]:+ ${helper_args[*]}}"
    if [ "${SIGNALK_MODE:-existing}" = existing ]; then
        # Stopping the unit (uninstall, turning SocketCAN off, an older release's stop) must never take the interface
        # down under the external Signal K server: no ExecStop, and the drop-in makes sure of it for any unit file.
        exec_stop="# No ExecStop with SIGNALK_MODE=existing: stopping this unit leaves $iface up for the Signal K server that reads it."
        if ! socketcan_write_dropin "$pre_modprobe" "$pre_create" "$start_line"; then
            can_attention "could not write $CAN_DROPIN. The SocketCAN unit was not changed."
            return "$CAN_ATTENTION"
        fi
    else
        # In the managed modes VesselStack stops its own Signal K first, and stopping the unit takes the link down.
        exec_stop="ExecStop=/usr/sbin/ip link set $iface down"
        if [ -e "$CAN_DROPIN" ] || [ -L "$CAN_DROPIN" ]; then
            if ! rm -f -- "$CAN_DROPIN"; then
                can_attention "could not remove $CAN_DROPIN. The SocketCAN unit was not changed."
                return "$CAN_ATTENTION"
            fi
            rmdir -- "$CAN_DROPIN_DIR" 2>/dev/null || true
        fi
    fi
    template="$VESSELSTACK_ROOT/systemd/vesselstack-socketcan.service.in"
    if ! socketcan_template_ok "$template"; then
        # The drop-in written above still applies to the unit in place; reloading never restarts a unit.
        systemctl daemon-reload || true
        can_attention "the unit template $template is not the one this release renders (an update that did not finish?). The installed unit was left as it is and was not started. Rerun the installer."
        return "$CAN_ATTENTION"
    fi
    tmp=$(mktemp "$SYSTEMD_DIR/.vesselstack-socketcan.service.XXXXXX") || { can_attention "could not write to $SYSTEMD_DIR"; return "$CAN_ATTENTION"; }
    if ! sed -e "s|@CAN_INTERFACE@|$iface|g" \
        -e "s|@CAN_HELPER_ARGS@|${helper_args[*]:+ ${helper_args[*]}}|g" \
        -e "s|@CAN_EXEC_STOP@|$exec_stop|g" \
        -e "s|@CAN_PRE_MODPROBE@|$pre_modprobe|g" \
        -e "s|@CAN_PRE_CREATE@|$pre_create|g" \
        "$template" > "$tmp" || ! socketcan_rendered_ok "$tmp" "$start_line" \
        || ! chmod 0644 "$tmp" || ! mv -f -- "$tmp" "$SYSTEMD_DIR/$CAN_UNIT"; then
        rm -f -- "$tmp"
        can_attention "the unit could not be rendered from $template. The installed unit was left as it is and was not started. Rerun the installer."
        return "$CAN_ATTENTION"
    fi
    # Reloading never restarts a unit, and "enable --now" only starts one that is not active (the helper then leaves
    # an interface that is already up as it is).
    if ! systemctl daemon-reload; then
        can_attention "systemctl daemon-reload failed; the SocketCAN unit was not started."
        return "$CAN_ATTENTION"
    fi
    if ! systemctl enable --now "$CAN_UNIT"; then
        status=$(systemctl show -p ExecMainStatus --value "$CAN_UNIT" 2>/dev/null || true)
        out=$(python3 -I "$helper" check "$iface" ${helper_args[@]+"${helper_args[@]}"} 2>&1) || true
        if [ "$status" = 3 ]; then
            can_attention "$out The unit failed and does not retry; VesselStack did not take $iface down or up. See: journalctl -u $CAN_UNIT"
        else
            can_attention "$CAN_UNIT did not start (exit status ${status:-unknown}; it retries every 15 s). VesselStack did not take $iface down. ${out:+$out }See: journalctl -u $CAN_UNIT"
        fi
        return "$CAN_ATTENTION"
    fi
    # The unit is active: its start ran now, or at an earlier start (it does not run again). Compare the interface
    # with the settings without changing it, so a changed SOCKETCAN_BITRATE is never shown as healthy.
    out=$(python3 -I "$helper" check "$iface" ${helper_args[@]+"${helper_args[@]}"} 2>&1) || rc=$?
    case "$rc" in
        0) return 0 ;;
        3) can_attention "$out The unit stays active and $iface keeps running as it is. SOCKETCAN_BITRATE is applied only when VesselStack brings $iface up from down: at the next boot, or once nothing needs the bus: sudo ip link set $iface down && sudo systemctl restart $CAN_UNIT" ;;
        4) can_attention "$out The unit is active but $iface is down (taken down by hand?). To bring it up: sudo systemctl restart $CAN_UNIT" ;;
        *) can_attention "could not read $iface to compare it with the settings: $out" ;;
    esac
    return "$CAN_ATTENTION"
}

can_rc=0
if [ "${SOCKETCAN_ENABLE:-false}" = true ]; then
    socketcan_validate
    if socketcan_configure; then can_rc=0; else can_rc=$?; fi
fi

if [ "${AIS_ENABLE:-false}" = true ]; then
    [ -e "${AIS_DEVICE:-}" ] || { echo "AIS device not detected: ${AIS_DEVICE:-unset}" >&2; exit 1; }
fi
exit "$can_rc"
