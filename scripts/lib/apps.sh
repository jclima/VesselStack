#!/bin/bash
# Sourced after load_config by vesselstackctl. Mutations inherit its lock and restore guards.

apps_review() {
    local status image_ref
    if { [ "$1" = uptime-kuma ] || [ "$1" = dockge ]; } && [ "$2" != remove ] && [ "$2" != stop ]; then
        vs_addon_check_engine || return 1
    fi
    status=$(vs_addon_status) || return 1
    if [ "$1" = uptime-kuma ] || [ "$1" = dockge ]; then
        image_ref=$(vs_addon_image "$1") || return 1
    else
        # Core components ignore this argument; retain a valid pinned value so
        # the planner's positional interface stays backward-compatible.
        image_ref=$(vs_addon_image uptime-kuma) || return 1
    fi
    python3 -I "$VESSELSTACK_ROOT/common/apps_plan.py" "$ENV_FILE" "$1" "$2" \
        "$image_ref" "${@:3}" <<<"$status"
}

apps_node_red() {
    local enabled=false
    [ "$1" != add ] || enabled=true
    # The installer is the only writer of credentials, ACLs, the read token and
    # the settings file. Never edit the live configuration before preflight.
    local installer="$VESSELSTACK_ROOT/installer/install.sh"
    [ -x "$installer" ] || { echo 'Error: The bundled installer is missing.' >&2; return 1; }
    VS_BACKUP_CONTEXT=component-update-backup backup_stack
    [ -n "$LAST_BACKUP_ARCHIVE" ] || return 1
    printf 'Recovery if needed: sudo vesselstackctl restore %q --yes\n' "$LAST_BACKUP_ARCHIVE"
    (
        candidate=$(mktemp "$VESSELSTACK_ROOT/config/.apps.XXXXXX")
        trap 'rm -f -- "$candidate"' EXIT
        cat "$ENV_FILE" > "$candidate"
        set_env_key "$candidate" NODERED_ENABLE "$enabled"
        "$installer" --config "$candidate" --start
    )
}

apps_verify_component() {
    local id=$1 action=$2 deadline=$((SECONDS + 90)) observed
    # A disabled profile may not be visible to compose ps. Query by the
    # installed container name and distinguish an absent container from daemon failure.
    local name="vesselstack-$id"
    [ "$id" != influxdb ] || name=${INFLUXDB_CONTAINER_NAME:-vesselstack-influxdb}
    if [ "$action" = remove ]; then
        observed=$(docker ps -a --filter "name=^/${name}$" --format '{{.Names}}')
        [ -z "$observed" ] && return 0
        echo 'Error: The container is still present. Check its status before trying again.' >&2
        return 1
    fi
    while [ "$SECONDS" -lt "$deadline" ]; do
        observed=$(docker container inspect --format '{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}running{{end}}' "$name" 2>/dev/null) || break
        case "$observed" in
            'true healthy') return 0 ;;
            'true running')
                if [ "$id" != nodered ] || curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:${NODERED_PORT:-1880}/" >/dev/null 2>&1; then return 0; fi ;;
            'false '*) break ;;
        esac
        sleep 2
    done
    echo 'Error: The app did not finish starting. Check its details before retrying.' >&2
    return 1
}

apps_apply() {
    local id=$1 action=$2 image resolver accept_host_access=${4:-}
    if [ "$id" = dockge ]; then
        [ "$accept_host_access" = --accept-host-access ] || { echo 'Dockge requires explicit --accept-host-access.' >&2; return 2; }
    elif [ -n "$accept_host_access" ]; then
        echo '--accept-host-access is only valid for Dockge.' >&2
        return 2
    fi
    [[ $3 =~ ^[a-f0-9]{64}$ ]] || { echo 'Review the app again.' >&2; return 2; }
    if [ -e "$VESSELSTACK_ROOT/config/install-in-progress" ] || [ -e "$RESUME_FILE" ]; then
        echo "Error: Finish the interrupted installation or restart before changing apps." >&2
        return 1
    fi
    image=$(apps_review "$id" "$action" "$3")
    if [ "$id" = uptime-kuma ] || [ "$id" = dockge ]; then
        if [ "$id" = dockge ]; then
            echo 'WARNING: Dockge can control the whole boat computer, including custom Compose projects. Keep backups separate and create the first administrator account immediately.' >&2
        fi
        case "$action" in
            add) vs_addon_enable "$id" ;;
            remove) vs_addon_disable "$id" ;;
            start) vs_addon_start "$id" ;;
            stop) [ "$id" = uptime-kuma ] || return 2; vs_addon_stop "$id" ;;
            restart) [ "$id" = uptime-kuma ] || return 2; vs_addon_stop "$id"; vs_addon_start "$id" ;;
            *) return 2 ;;
        esac
        return
    fi
    if [ "$action" = add ] && ! docker image inspect "$image" >/dev/null 2>&1; then
        # A digest-qualified app image may already be available by its local
        # config/index identity even when the canonical reference is absent.
        # Resolve it locally before taking the existing online pull fallback.
        resolver="$(dirname -- "${BASH_SOURCE[0]}")/resolve-offline-image.py"
        [ -f "$resolver" ] || resolver="$VESSELSTACK_ROOT/installer/scripts/lib/resolve-offline-image.py"
        if ! python3 -I -B "$resolver" "$image" >/dev/null 2>&1; then
            docker pull "$image"
        fi
    fi
    if [ "$id" = nodered ]; then
        apps_node_red "$action"
    else
        component_change "$action" "$id"
    fi
    apps_verify_component "$id" "$action"
}

apps_command() {
    case "${1:-}" in
        status) [ "$#" -eq 2 ] && [ "$2" = --json ] || return 2; vs_addon_status ;;
        list) [ "$#" -eq 2 ] && [ "$2" = --json ] || return 2
            vs_addon_status | python3 -I "$VESSELSTACK_ROOT/common/apps_plan.py" "$ENV_FILE" list ;;
        plan) [ "$#" -eq 4 ] && [ "$4" = --json ] || return 2; apps_review "$2" "$3" ;;
        apply)
            if [ "$2" = dockge ]; then
                [ "$#" -eq 6 ] && [ "$4" = --plan-id ] && [ "$6" = --accept-host-access ] || return 2
                apps_apply "$2" "$3" "$5" "$6"
            else
                [ "$#" -eq 5 ] && [ "$4" = --plan-id ] || return 2
                apps_apply "$2" "$3" "$5"
            fi ;;
        dockge)
            if [ "$#" -eq 3 ] && [ "$2" = enable ] && [ "$3" = --accept-host-access ]; then
                echo 'Dockge administrators can control the whole boat computer. Use an SSH tunnel and set up the first account now.'
                vs_addon_enable dockge
                vs_addon_access dockge
            elif [ "$#" -eq 2 ] && [ "$2" = disable ]; then
                vs_addon_disable dockge
            else
                echo 'Dockge can control this whole computer. Review the administrator guide before enabling it.' >&2
                return 2
            fi ;;
        *) usage; return 2 ;;
    esac
}
