#!/bin/bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
sandbox=$(mktemp -d); trap 'rm -rf "$sandbox"' EXIT
export VESSELSTACK_SYSTEM_ROOT="$sandbox" PATH="$sandbox/bin:$PATH"
mkdir -p "$sandbox/bin" "$sandbox/etc/vesselstack-gateway" "$sandbox/etc/systemd/system" \
    "$sandbox/usr/local/libexec" "$sandbox/root/config"
cat > "$sandbox/bin/systemctl" <<'SH'
#!/bin/sh
printf '%s\n' "$*" >> "$SYSTEMCTL_LOG"
exit 0
SH
chmod 755 "$sandbox/bin/systemctl"
cp /usr/bin/true "$sandbox/bin/flock"
export SYSTEMCTL_LOG="$sandbox/systemctl.log"
root="$sandbox/root"
printf 'SECURE_APP_ACCESS=false\nCONTROL_PANEL_PORT=8780\n' > "$root/config/vesselstack.env"
printf '{"private_only":false}\n' > "$sandbox/etc/vesselstack-gateway/config.json"
if bash "$repo/scripts/private-app-access.sh" "$root" disable 2>"$sandbox/error"; then exit 1; fi
grep -F 'existing full secure-app gateway' "$sandbox/error"
rm "$sandbox/etc/vesselstack-gateway/config.json"
printf '{"private_only":true}\n' > "$sandbox/etc/vesselstack-gateway/config.json"
printf 'CA\n' > "$sandbox/etc/vesselstack-gateway/ca.crt"
printf 'stable-name\n' > "$sandbox/etc/vesselstack-gateway/name"
touch "$sandbox/etc/vesselstack-gateway/server.key" "$sandbox/etc/vesselstack-gateway/server.crt" \
    "$sandbox/etc/vesselstack-gateway/private.pending" "$sandbox/usr/local/libexec/vesselstack-gateway"
touch "$sandbox/etc/systemd/system/vesselstack-gateway.service" "$sandbox/etc/systemd/system/vesselstack-gateway-renew.timer"
bash "$repo/scripts/private-app-access.sh" "$root" disable
test -f "$sandbox/etc/vesselstack-gateway/ca.crt"
test -f "$sandbox/etc/vesselstack-gateway/name"
test -f "$sandbox/etc/vesselstack-gateway/private.pending"
test ! -e "$sandbox/etc/vesselstack-gateway/config.json"
test ! -e "$sandbox/etc/vesselstack-gateway/server.crt"
grep -F 'disable --now vesselstack-gateway-renew.timer vesselstack-gateway.service' "$SYSTEMCTL_LOG"
rm "$sandbox/etc/vesselstack-gateway/private.pending"
if bash "$repo/scripts/private-app-access.sh" "$root" prepare 192.0.2.2 2>"$sandbox/error"; then exit 1; fi
grep -F 'private.pending must be created' "$sandbox/error"
echo 'Private app access lifecycle checks passed'
