#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
export VESSELSTACK_DATA="$TMP/data"
export VESSELSTACK_ROOT="$TMP/root"
export SYSTEM_ROOT="$TMP/system"
export DOCKER_STATE="$TMP/docker-state"
export DOCKER_COMPOSE_LOG="$TMP/compose.log"
mkdir -p "$TMP/bin" "$VESSELSTACK_DATA" "$VESSELSTACK_ROOT"

cat >"$TMP/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
state_file=${DOCKER_STATE:?}
touch "$state_file"
get_state() { awk -F= -v id="$1" '$1 == id {print $2}' "$state_file"; }
set_state() {
  local id=$1 value=$2 tmp
  tmp=$(mktemp "$state_file.XXXXXX")
  awk -F= -v id="$id" '$1 != id' "$state_file" >"$tmp"
  printf '%s=%s\n' "$id" "$value" >>"$tmp"
  mv "$tmp" "$state_file"
}
remove_state() {
  local id=$1 tmp
  tmp=$(mktemp "$state_file.XXXXXX")
  awk -F= -v id="$id" '$1 != id' "$state_file" >"$tmp"
  mv "$tmp" "$state_file"
}
case "${1:-}" in
  version) echo "${TEST_ENGINE:-29.0.0}" ;;
  image)
    case "${2:-}" in inspect) exit 0 ;; pull) exit 0 ;; esac ;;
  ps)
    requested=''
    for arg in "$@"; do case "$arg" in name=^/vesselstack-addon-*\$) requested=${arg#name=^/}; requested=${requested%\$} ;; esac; done
    [ -n "$requested" ] || exit 0
    id=${requested#vesselstack-addon-}
    current=$(get_state "$id")
    [ -n "$current" ] || exit 0
    printf 'vesselstack-addon-%s|vesselstack-addon-%s|%s|%s\n' "$id" "$id" "$id" "$current"
    ;;
  stop)
    id=${4#vesselstack-addon-}; set_state "$id" exited ;;
  start)
    id=${2#vesselstack-addon-}; set_state "$id" running ;;
  compose)
    cat >>"$DOCKER_COMPOSE_LOG"
    case " $* " in
      *' up '*) id=${*: -1}; set_state "$id" running ;;
      *' rm '*) id=${*: -1}; remove_state "$id" ;;
    esac
    ;;
  *) echo "unexpected docker call: $*" >&2; exit 90 ;;
esac
EOF
cat >"$TMP/bin/curl" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/curl"
export PATH="$TMP/bin:$PATH"
# shellcheck disable=SC1091
source "$ROOT/scripts/lib/apps-addons.sh"

assert_eq() { [ "$1" = "$2" ] || { echo "expected <$2>, got <$1>" >&2; exit 1; }; }
assert_contains() { grep -Fq -- "$1" <<<"$2" || { echo "missing <$1>" >&2; exit 1; }; }

if vs_addon_image invalid; then exit 1; fi
if vs_addon_port invalid; then exit 1; fi
if vs_addon_paths invalid; then exit 1; fi
for id in uptime-kuma dockge; do
  image=$(vs_addon_image "$id")
  [[ "$image" =~ @sha256:[0-9a-f]{64}$ ]]
done

compose=$(vs_addon_compose uptime-kuma)
assert_contains '127.0.0.1:3001:3001' "$compose"
assert_contains 'com.vesselstack.addon: uptime-kuma' "$compose"
if grep -Fq 'docker.sock' <<<"$compose"; then exit 1; fi
compose=$(vs_addon_compose dockge)
assert_contains '127.0.0.1:5001:5001' "$compose"
assert_contains 'com.vesselstack.addon: dockge' "$compose"
assert_contains '/var/run/docker.sock:/var/run/docker.sock' "$compose"
assert_contains '/var/lib/vesselstack-custom-stacks:/var/lib/vesselstack-custom-stacks' "$compose"
assert_contains "$VESSELSTACK_DATA/apps/dockge/data:/app/data" "$compose"

assert_eq "$(vs_addon_state uptime-kuma)" disabled
mkdir -p "$VESSELSTACK_DATA/apps/uptime-kuma/data"
if TEST_ENGINE=27.5.1 vs_addon_enable uptime-kuma; then exit 1; fi
vs_addon_enable uptime-kuma
assert_eq "$(vs_addon_state uptime-kuma)" running
test -f "$VESSELSTACK_DATA/apps/uptime-kuma/enabled"
vs_addon_stop uptime-kuma
assert_eq "$(vs_addon_state uptime-kuma)" stopped
vs_addon_start uptime-kuma
assert_eq "$(vs_addon_state uptime-kuma)" running
vs_addon_disable uptime-kuma
assert_eq "$(vs_addon_state uptime-kuma)" disabled
test -d "$VESSELSTACK_DATA/apps/uptime-kuma/data"

vs_addon_enable uptime-kuma
vs_addon_backup_pause
test -f "$SYSTEM_ROOT/var/lib/vesselstack/addons-backup.paused"
assert_eq "$(vs_addon_state uptime-kuma)" stopped
vs_addon_backup_resume
assert_eq "$(vs_addon_state uptime-kuma)" running
test ! -e "$SYSTEM_ROOT/var/lib/vesselstack/addons-backup.paused"

status=$(vs_addon_status)
assert_contains '"uptime-kuma":{"status":"running"' "$status"
assert_contains '"dockge":{"status":"disabled"' "$status"
assert_contains '"retained":true' "$status"
access=$(vs_addon_access dockge)
assert_contains 'ssh -N -L 5001:127.0.0.1:5001' "$access"
assert_contains 'create the first administrator account' "$access"

vs_addon_group stop
assert_eq "$(vs_addon_state uptime-kuma)" stopped
vs_addon_group start
assert_eq "$(vs_addon_state uptime-kuma)" running
vs_addon_group remove
assert_eq "$(vs_addon_state uptime-kuma)" disabled
test -d "$VESSELSTACK_DATA/apps/uptime-kuma/data"
# A name collision must never stop or adopt another project.
printf 'uptime-kuma=running\n' > "$DOCKER_STATE"
sed 's/vesselstack-addon-%s|vesselstack-addon-%s|%s|%s/vesselstack-addon-%s|another-%s|%s|%s/' "$TMP/bin/docker" > "$TMP/bin/foreign"
mv "$TMP/bin/foreign" "$TMP/bin/docker"
chmod +x "$TMP/bin/docker"
if vs_addon_group remove; then exit 1; fi
grep -qx 'uptime-kuma=running' "$DOCKER_STATE"
echo 'apps add-ons tests passed'
