#!/bin/bash
# Disposable Linux tree and fake systemctl. Never configure host services.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
export VESSELSTACK_SYSTEM_ROOT="$sandbox"
export PATH="$sandbox/bin:$PATH"
root="$sandbox/root"
cfg="$sandbox/etc/vesselstack-gateway"
mkdir -p "$sandbox/bin" "$sandbox/etc/systemd/system" "$root"/{installer,config,gateway}
ln -s "$repo/common" "$root/common"
ln -s "$repo/systemd" "$root/installer/systemd"
mkdir -p "$root/installer/scripts"
cp "$repo/scripts/gateway-ready.py" "$root/installer/scripts/gateway-ready.py"
cp "$(which true)" "$root/gateway/vesselstack-gateway"
cp "$(which true)" "$sandbox/bin/systemctl"
cp "$(which true)" "$sandbox/bin/flock"
cat > "$sandbox/bin/getent" <<'GETENT'
#!/bin/sh
exit 2
GETENT
chmod 755 "$sandbox/bin/getent"
cat > "$sandbox/bin/systemd-sysusers" <<'SYSUSERS'
#!/bin/sh
printf '%s\n' "$*" >> "${SYSUSERS_LOG:?}"
exit 0
SYSUSERS
chmod 755 "$sandbox/bin/systemd-sysusers"
export SYSUSERS_LOG="$sandbox/sysusers.log"
settings="$root/config/vesselstack.env"
cat > "$settings" <<'ENV'
SECURE_APP_ACCESS=true
CONTROL_PANEL_PORT=9000
SIGNALK_MODE=native
ENV
python3 -c 'import ipaddress; print("SECURE_APP_BIND=" + str(ipaddress.IPv4Address(0x0A000001)))' >> "$settings"
configure() {
    bash "$repo/scripts/secure-app-gateway.sh" "$root" "$settings" "$@" > "$sandbox/output"
}
file_mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
configure
prefix=$(cat "$cfg/name")
grep -F "https://$prefix.local:9443/" "$sandbox/output"
grep -F '"panel": 9000' "$cfg/config.json" >/dev/null
test "$(file_mode "$cfg/ca.key")" = 600
test "$(file_mode "$cfg")" = 700
grep -Fx -- '-' "$sandbox/sysusers.log"
grep -F 'User=vesselstack-gateway' "$sandbox/etc/systemd/system/vesselstack-gateway.service"
grep -F 'ExecStartPost=/usr/local/libexec/vesselstack-gateway-ready' "$sandbox/etc/systemd/system/vesselstack-gateway.service"
test -x "$sandbox/usr/local/libexec/vesselstack-gateway-ready"
for app in -dockge -uptime-kuma -signalk-native -boat-chat ''; do
    openssl verify -CAfile "$cfg/ca.crt" -verify_hostname "$prefix$app.local" "$cfg/server.crt"
done
cp "$cfg/ca.crt" "$sandbox/initial.crt"
configure
cmp "$cfg/ca.crt" "$sandbox/initial.crt"
configure renew
echo SECURE_APP_ACCESS=false >> "$settings"
configure
test ! -e "$cfg/config.json"
test ! -e "$sandbox/etc/systemd/system/vesselstack-gateway.service"
cmp "$cfg/ca.crt" "$sandbox/initial.crt"
echo "Secure gateway certificate, settings, reapply and disable passed"

# An existing LAN panel stays in place throughout a private-app trial.
cat > "$sandbox/bin/systemctl" <<'SH'
#!/bin/sh
echo "$*" >> "$SYSTEMCTL_LOG"
SH
export SYSTEMCTL_LOG="$sandbox/calls"
echo CONTROL_PANEL_HOST=0.0.0.0 >> "$settings"
cp "$settings" "$sandbox/original"
touch "$cfg/private.pending"
START=1 configure private "$(python3 -c 'import ipaddress;print(ipaddress.IPv4Address(0x0A000001))')"
grep -q 'restart vesselstack-gateway.service' "$SYSTEMCTL_LOG"
if grep -E 'enable|renew.timer' "$SYSTEMCTL_LOG"; then exit 1; fi
python3 - "$cfg/config.json" <<'CHECK'
import json,sys
cfg=json.load(open(sys.argv[1]))
assert cfg['private_only'] and cfg['apps']=={'dockge':5001,'uptime-kuma':3001}
CHECK
openssl verify -CAfile "$cfg/ca.crt" -verify_hostname "$prefix-dockge.local" "$cfg/server.crt"
cp "$cfg/config.json" "$sandbox/pending"
configure
cmp "$cfg/config.json" "$sandbox/pending"
mv "$cfg/private.pending" "$cfg/private.enabled"
START=1 configure
grep -q 'enable vesselstack-gateway.service' "$SYSTEMCTL_LOG"
grep -q '"private_only": true' "$cfg/config.json"
cmp "$settings" "$sandbox/original"
cmp "$cfg/ca.crt" "$sandbox/initial.crt"
echo "Private HTTPS trial and confirmed reapply passed"
