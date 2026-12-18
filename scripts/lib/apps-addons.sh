#!/bin/bash
# Trusted templates only. Never read Compose files, overrides or .env from a data volume.
VS_ADDONS_ROOT=${VESSELSTACK_DATA:-/opt/vesselstack-data}/apps
VS_ADDONS_CUSTOM_ROOT=/var/lib/vesselstack-custom-stacks
VS_ADDON_RECORD=${SYSTEM_ROOT:-}/var/lib/vesselstack/addons-backup.paused

vs_addon_image() {
    case "$1" in
        dockge) echo 'louislam/dockge:1.5.0@sha256:335c6368b880ecc203236ed89e6e5232e0d6578e8ef5920e4a502390451502bf' ;;
        uptime-kuma) echo 'louislam/uptime-kuma:2.5.13@sha256:d4cc60d8f4f2b103425ae4206ddbb2f2cc8f01b3280c7b9f9b4f1a5dc9eb279e' ;;
        *) return 2 ;;
    esac
}

vs_addon_port() {
    case "$1" in dockge) echo 5001 ;; uptime-kuma) echo 3001 ;; *) return 2 ;; esac
}

vs_addon_paths() {
    # The dedicated data parent belongs to root. Do not follow symlinks or
    # interpolate YAML, Compose variables or arbitrary mount options from settings.
    local id=$1 path
    vs_addon_image "$id" >/dev/null || return 2
    [[ "$VS_ADDONS_ROOT" =~ ^/[a-zA-Z0-9_./-]+$ ]] || return 1
    for path in "$VS_ADDONS_ROOT" "$VS_ADDONS_ROOT/$id" "$VS_ADDONS_ROOT/$id/data"; do
        [ ! -L "$path" ] && { [ ! -e "$path" ] || [ -d "$path" ]; } || return 1
    done
    if [ "$id" = dockge ]; then
        [ ! -L "$VS_ADDONS_CUSTOM_ROOT" ] || return 1
        for path in "$VESSELSTACK_DATA" "$VESSELSTACK_ROOT"; do
            case "$VS_ADDONS_CUSTOM_ROOT/" in "$path/"*) return 1 ;; esac
            case "$path/" in "$VS_ADDONS_CUSTOM_ROOT/"*) return 1 ;; esac
        done
    fi
}

vs_addon_local_image() {
    local id=$1 image helper
    image=$(vs_addon_image "$id") || return 2
    # Preserve the canonical pinned reference whenever Docker already knows it.
    if docker image inspect "$image" >/dev/null 2>&1; then
        printf '%s\n' "$image"
    else
        helper="$(dirname -- "${BASH_SOURCE[0]}")/resolve-offline-image.py"
        [ -f "$helper" ] || helper="$VESSELSTACK_ROOT/installer/scripts/lib/resolve-offline-image.py"
        # Resolve through the trusted pin table when only the local config or
        # containerd index identity is available; this never pulls.
        python3 -I -B "$helper" "$image"
    fi
}

vs_addon_compose() {
    local id=$1 image=${2:-} port
    vs_addon_paths "$id" || return 1
    [ -n "$image" ] || image=$(vs_addon_image "$id") || return 2
    port=$(vs_addon_port "$id") || return 2
    cat <<EOF
services:
  $id:
    image: $image
    container_name: vesselstack-addon-$id
    labels:
      com.vesselstack.addon: $id
    restart: unless-stopped
    security_opt: ["no-new-privileges:true"]
    logging:
      driver: json-file
      options: {max-size: "5m", max-file: "2"}
    ports:
      - "127.0.0.1:$port:$port"
    volumes:
      - "$VS_ADDONS_ROOT/$id/data:/app/data"
EOF
    if [ "$id" = dockge ]; then
        cat <<EOF
      - "/var/run/docker.sock:/var/run/docker.sock"
      - "$VS_ADDONS_CUSTOM_ROOT:$VS_ADDONS_CUSTOM_ROOT"
    environment:
      DOCKGE_STACKS_DIR: "$VS_ADDONS_CUSTOM_ROOT"
EOF
    fi
}

# Only touch the container with this exact name and ownership, even on a shared host.
vs_addon_state() {
    local id=$1 name="vesselstack-addon-$1" out
    vs_addon_paths "$id" || return 1
    out=$(docker ps -a --filter "name=^/$name$" --format '{{.Names}}|{{.Label "com.docker.compose.project"}}|{{.Label "com.vesselstack.addon"}}|{{.State}}') || return 1
    case "$out" in
        '') if [ -f "$VS_ADDONS_ROOT/$id/enabled" ]; then echo missing; else echo disabled; fi ;;
        "$name|$name|$id|running") echo running ;;
        "$name|$name|$id|exited"|"$name|$name|$id|created") echo stopped ;;
        "$name|$name|$id|restarting") echo restarting ;;
        *) echo "Error: Cannot verify ownership or state of $name." >&2; return 1 ;;
    esac
}

vs_addon_status() {
    local id status image version retained
    printf '{'
    for id in uptime-kuma dockge; do
        retained=false
        [ ! -d "$VS_ADDONS_ROOT/$id/data" ] || retained=true
        image=$(vs_addon_image "$id")
        version=${image#*:}; version=${version%%@*}
        status=$(vs_addon_state "$id") || status=unknown
        case "$status" in missing) status=disabled ;; restarting) status=starting ;; esac
        [ "$id" = uptime-kuma ] || printf ','
        printf '"%s":{"status":"%s","version":"%s","port":%s,"retained":%s}' "$id" "$status" "$version" "$(vs_addon_port "$id")" "$retained"
    done
    printf '}\n'
}

vs_addon_ready() {
    local id=$1 deadline=$((SECONDS + 90)) port
    port=$(vs_addon_port "$id") || return 2
    while [ "$SECONDS" -lt "$deadline" ]; do
        if curl --noproxy '*' -fs --max-time 3 "http://127.0.0.1:$port/" >/dev/null &&
           [ "$(vs_addon_state "$id")" = running ]; then return 0; fi
        sleep 2
    done
    echo 'Error: The app has not answered yet. Check its status before trying again.' >&2
    return 1
}

# Older engines could expose loopback-published ports to peers on the same
# link. Both apps start with an unclaimed account, so fail before pulling.
vs_addon_check_engine() {
    local version
    version=$(docker version --format '{{.Server.Version}}') || return 1
    if ! [[ "$version" =~ ^([0-9]+)\. ]] || [ "${BASH_REMATCH[1]}" -lt 28 ]; then
        echo "Error: These private apps require Docker Engine 28 or later. Update Docker before continuing." >&2
        return 1
    fi
}

vs_addon_enable() {
    vs_addon_check_engine || return 1
    local id=$1 state image canonical dir="$VS_ADDONS_ROOT/$1"
    state=$(vs_addon_state "$id") || return 1
    case "$state" in
        running) vs_addon_ready "$id"; return ;;
        stopped) vs_addon_start "$id"; return ;;
        disabled|missing) ;;
        *) return 1 ;;
    esac
    canonical=$(vs_addon_image "$id") || return 2
    if ! image=$(vs_addon_local_image "$id" 2>/dev/null); then
        # A present but divergent canonical image is a hard failure; only a
        # genuinely absent local image may use the existing online pull path.
        if docker image inspect "$canonical" >/dev/null 2>&1; then
            echo "Error: local $canonical does not match the trusted release pin." >&2
            return 1
        fi
        docker pull "$canonical" || return 1
        image=$canonical
    fi
    mkdir -p -- "$dir/data" || return 1
    if [ "$id" = dockge ]; then mkdir -p -- "$VS_ADDONS_CUSTOM_ROOT" || return 1; fi
    vs_addon_compose "$id" "$image" | docker compose --env-file /dev/null -p "vesselstack-addon-$id" -f - up -d --pull never "$id" || return 1
    [ ! -L "$dir/enabled" ] && : > "$dir/enabled" || return 1
    vs_addon_ready "$id"
}

vs_addon_disable() {
    local id=$1 state
    state=$(vs_addon_state "$id") || return 1
    case "$state" in
        running|stopped|restarting)
            docker stop -t 30 "vesselstack-addon-$id" >/dev/null || return 1
            vs_addon_compose "$id" | docker compose --env-file /dev/null -p "vesselstack-addon-$id" -f - rm -f "$id" || return 1 ;;
    esac
    rm -f -- "$VS_ADDONS_ROOT/$id/enabled"
    [ "$(vs_addon_state "$id")" = disabled ]
}

vs_addon_stop() {
    case "$(vs_addon_state "$1")" in
        running|restarting) docker stop -t 30 "vesselstack-addon-$1" >/dev/null ;;
        stopped) return 0 ;;
        *) return 1 ;;
    esac
}

vs_addon_start() {
    vs_addon_check_engine || return 1
    case "$(vs_addon_state "$1")" in
        stopped) docker start "vesselstack-addon-$1" >/dev/null || return 1 ;;
        running) ;;
        *) return 1 ;;
    esac
    vs_addon_ready "$1"
}

vs_addon_access() {
    local port
    port=$(vs_addon_port "$1") || return 2
    printf 'From your own device, run ssh -N -L %s:127.0.0.1:%s USER@HOST\nOpen http://127.0.0.1:%s and create the first administrator account immediately.\n' "$port" "$port" "$port"
}

vs_addon_backup_pause() {
    local id state tmp selected=''
    [ ! -e "$VS_ADDON_RECORD" ] || { echo 'Run sudo vesselstackctl resume before another backup.' >&2; return 1; }
    for id in uptime-kuma dockge; do
        state=$(vs_addon_state "$id") || return 1
        case "$state" in running|restarting) selected="$selected$id"$'\n' ;; esac
    done
    [ -n "$selected" ] || return 0
    mkdir -p -- "$(dirname "$VS_ADDON_RECORD")" || return 1
    tmp=$(mktemp "$VS_ADDON_RECORD.XXXXXX") || return 1
    printf '%s' "$selected" > "$tmp" && mv -- "$tmp" "$VS_ADDON_RECORD" || return 1
    while IFS= read -r id; do vs_addon_stop "$id" || return 1; done < "$VS_ADDON_RECORD"
}

vs_addon_backup_resume() {
    local id failed=0
    [ -f "$VS_ADDON_RECORD" ] || return 0
    while IFS= read -r id; do
        if [ -f "$VS_ADDONS_ROOT/$id/enabled" ]; then vs_addon_start "$id" || failed=1; fi
    done < "$VS_ADDON_RECORD"
    [ "$failed" -eq 0 ] || return 1
    rm -f -- "$VS_ADDON_RECORD"
}

# Ordinary stop/start affects only existing managed containers. Restoring old
# data must never grant fresh Docker access or expose a new account setup.
vs_addon_group() {
    local mode=$1 id state failed=0
    for id in uptime-kuma dockge; do
        state=$(vs_addon_state "$id") || return 1
        case "$mode:$state" in
            stop:running|stop:restarting) vs_addon_stop "$id" || failed=1 ;;
            start:stopped)
                if [ -f "$VS_ADDONS_ROOT/$id/enabled" ]; then vs_addon_start "$id" || failed=1; fi ;;
            remove:running|remove:stopped|remove:restarting)
                vs_addon_disable "$id" || return 1
                echo "Removed $id. Its data stays in the data folder until that folder is replaced or purged." ;;
        esac
    done
    [ "$failed" = 0 ]
}
