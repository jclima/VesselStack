#!/bin/bash
# Sign-in mode steps of install.sh. Sourced, never executed.

# vs_sign_out_all ROOT DATA MODE
# Signs out every Control Panel and Boat Chat device, cancels waiting pairing links and removes the access keys of
# connected AI apps. Fails if any of that could not be done.
vs_sign_out_all() {
    local root=$1 data=$2 mode=$3 scope failed=0
    for scope in panel chat; do
        if [ "$scope" = chat ] && [ ! -d "$data/boat-chat" ]; then continue; fi
        env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE="$mode" \
            python3 -I -B "$root/common/vesselstack_authctl.py" devices revoke-all "$scope" </dev/null >/dev/null || {
            echo "WARNING: devices were NOT all signed out. Run: sudo vesselstackctl devices revoke-all $scope" >&2
            failed=1; }
    done
    # A damaged sign-in file makes the command above fail every time; this names it and what to do.
    [ "$failed" -eq 0 ] || env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE="$mode" \
        python3 -I -B "$root/common/vesselstack_authctl.py" store check </dev/null >/dev/null || true
    # As `vesselstackctl access strict`: only where there is a list of apps, and never through a linked store.
    local store="${SYSTEM_ROOT:-}/var/lib/vesselstack-agent-mcp-clients"
    if [ -L "$store" ] || [ -e "$store/clients.json" ] || [ -L "$store/clients.json" ] ||
       [ -e "$store/apps-to-be-removed" ] || [ -e "$store/apps-blocked" ]; then
        local said
        if [ -L "$store" ] || ! said=$(AGENT_MCP_DIR="$store" python3 -I -B "$root/agent-mcp/mcp_admin.py" revoke-all </dev/null); then
            echo "WARNING: connected AI apps were NOT removed. Run: sudo vesselstackctl agent client revoke --all" >&2
            failed=1
        else
            case "$said" in *"marked to be removed"*)
                echo "WARNING: no AI app key works now, but the list of connected apps still has to be cleaned up. When there is space on the boat computer, run: sudo vesselstackctl agent client revoke --all" >&2 ;;
            esac
        fi
    fi
    return "$failed"
}

# vs_easy_access_step ROOT DATA UPGRADE(0|1) PANEL_HOST PANEL_PORT
# For an easy-mode boat: Boat Chat gets the owner's boat code; a boat without one gets a new code, but only
# when standard output is a terminal (never into a log), so an interrupted run can still offer it; and an upgraded
# boat is told that the Control Panel is now on the boat network. A strict sign-out left unfinished (marker
# present) is completed first: easy stays, every device and pairing link goes, then the marker. That is the only
# failure that fails the installation; the marker is then kept and both apps keep refusing sign-ins.
vs_easy_access_step() {
    local root=$1 data=$2 upgrade=$3 host=$4 port=$5 status
    local helper="$root/common/vesselstack_authctl.py"
    local -a run=(env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=easy
                  VS_PANEL_HOST="$host" VS_PANEL_PORT="$port" python3 -I -B "$helper")
    local marker="$root/config/.strict-signout-pending"
    if [ -e "$marker" ] || [ -L "$marker" ]; then
        if ! vs_sign_out_all "$root" "$data" easy || ! rm -f -- "$marker"; then
            echo "An earlier switch to strict sign-in did not finish. The marker is kept, so the Control Panel and Boat Chat refuse sign-ins. If a damaged sign-in file is named above, follow the steps given for it first. Then run the same install command again." >&2
            return 1
        fi
        echo "An earlier switch to strict sign-in did not finish. This boat stays on easy sign-in; every device was signed out and waiting pairing links were cancelled."
    fi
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
# A strict boat keeps no copy of the Control Panel's passphrase hash in Boat Chat. A boat that has just left
# easy sign-in (install.sh left the marker) also signs out every device and cancels every pairing link, as
# `vesselstackctl access strict` does; the passphrase and the long tokens stay. A sign-out that fails keeps
# the marker, so the next run repeats it.
vs_strict_access_step() {
    local root=$1 data=$2 failed=0
    local marker="$root/config/.strict-signout-pending"
    if [ -d "$data/boat-chat" ]; then
        env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=strict \
            python3 -I -B "$root/common/vesselstack_authctl.py" passphrase sync boat </dev/null >/dev/null || {
                echo "WARNING: Boat Chat still holds the boat code. Run: sudo vesselstackctl passphrase sync boat" >&2
                failed=1
            }
    fi
    if [ -e "$marker" ] || [ -L "$marker" ]; then
        vs_sign_out_all "$root" "$data" strict || failed=1
        if [ "$failed" -eq 0 ]; then
            if rm -f -- "$marker"; then
                echo "SIGN-IN CHANGED: this boat now uses strict sign-in, and every device was signed out. Sign in again with the Control Panel passphrase (your boat code, until you change it)."
            else
                echo "WARNING: strict sign-out completed, but its marker could not be cleared. Retry the install." >&2
                failed=1
            fi
        fi
        return "$failed"
    fi
    # Keep the strict-mode invariant on every installer run, including an
    # already-strict boat without a pending transition marker.
    return "$failed"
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
