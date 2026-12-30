#!/bin/bash
# Exercise the installed CLI (including lock inheritance) in a throwaway Linux fixture.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
export VESSELSTACK_ROOT=$temp/application VESSELSTACK_SYSTEM_ROOT=$temp/system
export PATH="$temp/bin:$PATH" APP_TEST_DIR=$temp
mkdir -p "$temp"/{data,bin,system} "$VESSELSTACK_ROOT"/{config,installer}
cp -R "$root/common" "$VESSELSTACK_ROOT/"
cp -R "$root/scripts" "$VESSELSTACK_ROOT/installer/"
ctl=$VESSELSTACK_ROOT/installer/scripts/vesselstackctl
env_file=$VESSELSTACK_ROOT/config/vesselstack.env
cat >"$env_file" <<EOF
VESSELSTACK_ROOT=$VESSELSTACK_ROOT
VESSELSTACK_DATA=$temp/data
VESSELSTACK_BACKUP=$temp/backups
NODERED_ENABLE=false
NODERED_PORT=39889
VESSELSTACK_DISABLED_COMPONENTS=grafana
GRAFANA_PORT=39888
EOF
cat >"$temp/bin/docker" <<'EOF'
#!/bin/bash
set -eu
dir=$APP_TEST_DIR
case "$1" in
  ps) exit 0 ;;
  image) echo sha256:example ;;
  inspect) echo "image|id|true" ;;
  container) echo 'true running' ;;
  compose)
    case " $* " in
      *" up -d grafana "*) touch "$dir/running" ;;
      *" rm --stop --force grafana "*) rm -f "$dir/running" ;;
    esac ;;
  *) echo "Unexpected command" >&2; exit 1 ;;
esac
EOF
chmod +x "$temp/bin/docker"
plan() {
    "$ctl" apps plan grafana "$1" --json | python3 -c 'import json,sys; p=json.load(sys.stdin); assert not p["blockers"], p; print(p["plan_id"])'
}
"$ctl" apps list --json | python3 -c 'import json,sys; apps={a["id"]:a for a in json.load(sys.stdin)["apps"]}; assert apps["grafana"]["actions"]==["add"]; assert apps["dockge"]["actions"]==[]'
review=$(plan add)
test ! -e "$temp/running"
echo "# saved settings changed" >> "$env_file"
if "$ctl" apps apply grafana add --plan-id "$review"; then exit 1; fi
test ! -e "$temp/running"
review=$(plan add)
"$ctl" apps apply grafana add --plan-id "$review"
test -e "$temp/running"
if "$ctl" apps apply grafana add --plan-id "$review"; then exit 1; fi
"$ctl" apps apply grafana remove --plan-id "$(plan remove)"
test ! -e "$temp/running"
grep -q '^VESSELSTACK_DISABLED_COMPONENTS=grafana' "$env_file"
if "$ctl" apps plan dockge add --json; then exit 1; fi
if "$ctl" apps dockge enable; then exit 1; fi
# Exercise the real backup/lock/installer handoff with a stand-in installer.
# Everything that talks to Docker, systemd, or the app stays in this fixture.
cat >"$temp/bin/systemctl" <<'EOF'
#!/bin/bash
case "$1" in is-active|is-enabled|cat) exit 1 ;; esac
exit 0
EOF
printf '#!/bin/bash\nexit 0\n' > "$temp/bin/curl"
cat > "$VESSELSTACK_ROOT/installer/install.sh" <<'EOF'
#!/bin/bash
set -eu
test "$1" = --config && test "$3" = --start
test "$2" != "$VESSELSTACK_ROOT/config/vesselstack.env"
test "$(stat -c %a "$2")" = 600
test -n "$VESSELSTACK_LIFECYCLE_LOCK_FD"
test -n "$(find "$APP_TEST_DIR/backups" -name '*.tar.gz.sha256' -print -quit)"
case "${VESSELSTACK_PREUPDATE_BACKUP:-}" in "$APP_TEST_DIR"/backups/vesselstack-pre-update-*.tar.gz) ;; *) exit 1 ;; esac
test -f "$VESSELSTACK_PREUPDATE_BACKUP"
cp "$2" "$VESSELSTACK_ROOT/config/vesselstack.env"
EOF
chmod +x "$temp/bin/systemctl" "$temp/bin/curl" "$VESSELSTACK_ROOT/installer/install.sh"
for action in add remove; do
    review=$("$ctl" apps plan nodered "$action" --json | python3 -c 'import json,sys; p=json.load(sys.stdin); assert not p["blockers"]; print(p["plan_id"])')
    "$ctl" apps apply nodered "$action" --plan-id "$review"
    expected=true
    if [ "$action" = remove ]; then expected=false; fi
    grep -qx "NODERED_ENABLE=$expected" "$env_file"
    test -z "$(find "$VESSELSTACK_ROOT/config" -name '.apps.*' -print -quit)"
done
echo "Apps controller checks passed"
