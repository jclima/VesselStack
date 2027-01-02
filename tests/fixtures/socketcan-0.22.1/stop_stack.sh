# shellcheck shell=bash
stop_stack() {
    local agent_was_active=0
    ! systemctl is-active --quiet "$AGENT_UNIT" 2>/dev/null || agent_was_active=1
    stop_unit_if_present "$AGENT_UNIT" || return 1  # first: heaters are turned off while Home Assistant answers
    # The same warning as a pause. The unit is not marked as paused: how it starts again is unchanged.
    if [ "$agent_was_active" -eq 1 ]; then
        agent_write_warn_unconfirmed "$(systemctl show --property=ExecMainStatus --value "$AGENT_UNIT" 2>/dev/null)"
    else
        agent_write_warn_unconfirmed
    fi
    if [ -d "$VESSELSTACK_DATA/apps" ]; then
        if [ -n "${VESSELSTACK_RESTORE_ID:-}" ]; then
            vs_addon_group remove || return 1
        else
            vs_addon_group stop || return 1
        fi
    fi
    stop_unit_if_present vesselstack-displays-bridge.service || return 1
    stop_unit_if_present vesselstack-chat-telegram.service || return 1
    stop_telemetry || return 1
    stop_unit_if_present vesselstack-chat.service || return 1
    if [ "${SIGNALK_MODE:-existing}" = native ]; then
        stop_unit_if_present vesselstack-signalk.service || return 1
    fi
    "${COMPOSE[@]}" down || return 1
    if [ "${SOCKETCAN_ENABLE:-false}" = true ]; then
        stop_unit_if_present vesselstack-socketcan.service || return 1
    fi
}
