#!/bin/bash
# Sign-in mode steps of install.sh. Sourced, never executed.

# vs_easy_access_step ROOT DATA UPGRADE(0|1) PANEL_HOST PANEL_PORT
# For an easy-mode boat: Boat Chat gets the owner's boat code; a boat without one gets a new code, but only
# when standard output is a terminal (never into a log), so an interrupted run can still offer it; and an upgraded
# boat is told that the Control Panel is now on the boat network. Never fails the installation.
vs_easy_access_step() {
    local root=$1 data=$2 upgrade=$3 host=$4 port=$5 status
    local helper="$root/common/vesselstack_authctl.py"
    local -a run=(env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=easy
                  VS_PANEL_HOST="$host" VS_PANEL_PORT="$port" python3 -I -B "$helper")
    "${run[@]}" passphrase sync boat </dev/null \
        || echo "WARNING: Boat Chat did not get the boat code. Run: sudo vesselstackctl access easy" >&2
    if [ "$upgrade" = 1 ]; then
        printf '\nSIGN-IN CHANGED: this boat now uses easy sign-in.\n'
        case "$host" in
            127.*|localhost|::1) echo "The Control Panel address was not changed ($host)." ;;
            *)
                echo "The Control Panel can now be opened from the boat network, over plain HTTP (not encrypted):"
                "${run[@]}" addresses panel </dev/null | sed 's/^/  /' || true ;;
        esac
        echo "To go back to the stricter sign-in: sudo vesselstackctl access strict"
    fi
    status=$("${run[@]}" passphrase status panel </dev/null) || return 0
    case "$status" in
        "panel passphrase: not set"*)
            if [ -t 1 ]; then
                "${run[@]}" passphrase generate boat </dev/null \
                    || echo "WARNING: no boat code was made. Run: sudo vesselstackctl passphrase set boat" >&2
            else
                echo "No boat code is set yet. Choose one with: sudo vesselstackctl passphrase set boat"
            fi ;;
    esac
    return 0
}

# vs_strict_access_step ROOT DATA
# A strict boat keeps no copy of the Control Panel's passphrase hash in Boat Chat. Never fails the installation.
vs_strict_access_step() {
    local root=$1 data=$2
    env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=strict \
        python3 -I -B "$root/common/vesselstack_authctl.py" passphrase sync boat </dev/null \
        || echo "WARNING: Boat Chat still holds the boat code. Run: sudo vesselstackctl passphrase sync boat" >&2
    return 0
}

# vs_mdns_step OFFLINE SYSTEM_ROOT [DAEMON]
# Best effort: install avahi-daemon so this computer answers as NAME.local. Never fails the installation, never
# touches an installed daemon (an owner may have disabled it), and does not use the network on an offline install.
vs_mdns_step() {
    local offline=$1 system_root=$2 daemon=${3:-/usr/sbin/avahi-daemon}
    [ -z "$system_root" ] || return 0
    [ ! -x "$daemon" ] || return 0
    if [ "$offline" = true ] || ! command -v apt-get >/dev/null 2>&1; then
        echo "NOTE: avahi-daemon is not installed, so the .local name may not work. Use the IP address, or install avahi-daemon."
        return 0
    fi
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 \
        -o Acquire::https::Timeout=10 install -y --no-install-recommends avahi-daemon </dev/null \
        || echo "WARNING: avahi-daemon was not installed, so the .local name may not work. Use the IP address." >&2
    return 0
}
