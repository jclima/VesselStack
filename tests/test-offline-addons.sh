#!/usr/bin/env bash
# Exercise the apps-only local image resolver with a Docker CLI fixture.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/vesselstack-offline-addons.XXXXXX")
trap 'rm -rf -- "$TEST_ROOT"' EXIT

export VESSELSTACK_DATA="$TEST_ROOT/data"
export VESSELSTACK_ROOT="$ROOT"
export FAKE_DOCKER_LOG="$TEST_ROOT/docker.log"
mkdir -p "$VESSELSTACK_DATA" "$TEST_ROOT/bin"

get_pin() {
    PIN_IMAGE=$1 PIN_PLATFORM=$2 python3 - <<'PY'
import json, os
with open("scripts/lib/offline-pins.json", encoding="utf-8") as stream:
    pins = json.load(stream)
print(pins[os.environ["PIN_IMAGE"]][os.environ["PIN_PLATFORM"]])
PY
}

DOCKGE_IMAGE=$(python3 - <<'PY'
import json
pins=json.load(open("scripts/lib/offline-pins.json", encoding="utf-8"))
print(next(k for k in pins if k.startswith("louislam/dockge:")))
PY
)
UPTIME_IMAGE=$(python3 - <<'PY'
import json
pins=json.load(open("scripts/lib/offline-pins.json", encoding="utf-8"))
print(next(k for k in pins if k.startswith("louislam/uptime-kuma:")))
PY
)
DOCKGE_ID=$(get_pin "$DOCKGE_IMAGE" linux/arm64)
UPTIME_ID=$(get_pin "$UPTIME_IMAGE" linux/arm64)
export DOCKGE_IMAGE UPTIME_IMAGE DOCKGE_ID UPTIME_ID

cat > "$TEST_ROOT/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FAKE_DOCKER_LOG"
case "${1:-}" in
    version) printf 'linux/arm64/v8\n'; exit 0 ;;
    image)
        [ "${2:-}" = inspect ] || exit 2
        ref=${@: -1}
        case "$ref" in
            "$DOCKGE_IMAGE"|"$UPTIME_IMAGE") exit 1 ;;
            "$DOCKGE_ID") id=$DOCKGE_ID; arch=arm64 ;;
            "$UPTIME_ID") id=$UPTIME_ID; arch=arm64 ;;
            *) exit 1 ;;
        esac
        if [ "${FAKE_WRONG_ID:-0}" = 1 ]; then id=sha256:$(printf '%064d' 9); fi
        printf '{"Id":"%s","Os":"linux","Architecture":"%s"}\n' "$id" "$arch"
        ;;
    pull) echo 'unexpected pull' >&2; exit 9 ;;
    *) echo 'unexpected docker command' >&2; exit 9 ;;
esac
EOF
chmod +x "$TEST_ROOT/bin/docker"
export PATH="$TEST_ROOT/bin:$PATH"

run_layout() {
    local layout=$1 script_dir resolved compose
    if [ "$layout" = installed ]; then
        script_dir="$TEST_ROOT/installer/scripts/lib"
        mkdir -p "$script_dir"
        cp "$ROOT/scripts/lib/apps-addons.sh" "$script_dir/apps-addons.sh"
        cp "$ROOT/scripts/lib/resolve-offline-image.py" "$script_dir/resolve-offline-image.py"
        cp "$ROOT/scripts/lib/offline-pins.json" "$script_dir/offline-pins.json"
        export VESSELSTACK_ROOT="$TEST_ROOT"
    else
        script_dir="$ROOT/scripts/lib"
        export VESSELSTACK_ROOT="$ROOT"
    fi
    # shellcheck disable=SC1090
    source "$script_dir/apps-addons.sh"
    for id in dockge uptime-kuma; do
        resolved=$(vs_addon_local_image "$id")
        case "$id" in
            dockge) [ "$resolved" = "$DOCKGE_ID" ] ;;
            uptime-kuma) [ "$resolved" = "$UPTIME_ID" ] ;;
        esac
        compose=$(vs_addon_compose "$id" "$resolved")
        grep -q "image: $resolved" <<<"$compose"
        grep -q 'image: sha256:' <<<"$compose"
    done
}

run_layout source
run_layout installed

: > "$FAKE_DOCKER_LOG"
if FAKE_WRONG_ID=1 vs_addon_local_image dockge >/dev/null 2>&1; then
    echo 'wrong local config ID was accepted' >&2
    exit 1
fi
if grep -Eq '(^| )pull( |$)' "$FAKE_DOCKER_LOG"; then
    echo 'resolver attempted a pull' >&2
    exit 1
fi
if grep -Eq 'curl|wget|buildx|compose' "$FAKE_DOCKER_LOG"; then
    echo 'resolver attempted network or compose access' >&2
    exit 1
fi
echo 'offline addon checks passed'
