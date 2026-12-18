#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/root"
ln -s "$root" "$tmp/root/installer"
log="$tmp/calls"
cat >"$tmp/bin/nft" <<'EOF'
#!/bin/bash
if [[ ${1:-} == -f && ${2:-} == - ]]; then cat >>"$LOG"; else cat "${2:?}" >>"$LOG"; fi
EOF
cat >"$tmp/bin/docker" <<'EOF'
#!/bin/bash
echo '0123456789abcdef0123456789abcdef <no value>'
EOF
cat >"$tmp/bin/systemctl" <<'EOF'
#!/bin/bash
echo "systemctl $*" >>"$LOG"
EOF
chmod +x "$tmp/bin"/*
export LOG="$log" PATH="$tmp/bin:$PATH" VESSELSTACK_SYSTEM_ROOT="$tmp/system"
mkdir -p "$tmp/system/var/lib/vesselstack/secure-signalk"
printf 'br-existing\n' >"$tmp/system/var/lib/vesselstack/secure-signalk/bridge-name"
"$root/scripts/secure-signalk.sh" "$tmp/root" docker on
grep -q 'iifname "br-existing".*accept' "$log" || { echo 'on did not use persisted bridge' >&2; exit 1; }
"$root/scripts/secure-signalk.sh" "$tmp/root" docker refresh
grep -q 'br-0123456789ab' "$log" || { echo 'refresh did not derive Docker bridge' >&2; exit 1; }
grep -q 'docker' "$log" && { echo 'docker call leaked into nft log' >&2; exit 1; } || true
"$root/scripts/secure-signalk.sh" "$tmp/root" docker off
grep -q 'delete table inet vesselstack_signalk' "$log" || { echo 'off did not delete owned table' >&2; exit 1; }
[[ ! -e "$tmp/system/etc/systemd/system/vesselstack-secure-signalk.service" ]] || { echo 'off left unit' >&2; exit 1; }
rm -f "$log"
"$root/scripts/secure-signalk.sh" "$tmp/root" existing on
! grep -q 'dport 3000' "$log" || { echo 'existing mode touched Signal K port' >&2; exit 1; }
grep -q 'dport 8123 drop' "$log" || { echo 'existing mode did not guard Home Assistant' >&2; exit 1; }
"$root/scripts/secure-signalk.sh" "$tmp/root" existing off
echo 'secure Signal K guard tests passed'
