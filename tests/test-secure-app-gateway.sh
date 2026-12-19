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
mkdir -p "$root/installer/gateway" "$root/installer/scripts/lib" "$sandbox/usr/bin" "$sandbox/usr/sbin"
ln -s "$repo/common" "$root/common"
ln -s "$repo/systemd" "$root/installer/systemd"
mkdir -p "$root/installer/scripts"
cp "$repo/scripts/gateway-ready.py" "$root/installer/scripts/gateway-ready.py"
cp "$repo/gateway/main.go" "$root/installer/gateway/main.go"
cp "$repo/scripts/lib/resolve-offline-image.py" "$root/installer/scripts/lib/resolve-offline-image.py"
cp "$(which true)" "$root/gateway/vesselstack-gateway"
cat > "$sandbox/bin/systemctl" <<'SYSTEMCTL'
#!/bin/sh
printf 'systemctl %s\n' "$*" >> "${SYSTEMCTL_LOG:?}"
exit 0
SYSTEMCTL
chmod 755 "$sandbox/bin/systemctl"
cp "$(which true)" "$sandbox/bin/flock"
cat > "$sandbox/bin/docker" <<'DOCKER'
#!/bin/sh
printf 'docker %s\n' "$*" >> "${DOCKER_LOG:?}"
case "$1 $2" in
    "image inspect") exit 1 ;;
    pull*) exit 0 ;;
    "run "*)
        out=''
        previous=''
        for arg in "$@"; do
            if [ "$previous" = -v ]; then
                case "$arg" in */out) out=${arg%:/out} ;; esac
            fi
            previous=$arg
        done
        : > "$out/vesselstack-gateway"
        chmod 755 "$out/vesselstack-gateway"
        exit 0
        ;;
esac
exit 1
DOCKER
chmod 755 "$sandbox/bin/docker"
cat > "$sandbox/bin/systemd-run" <<'SYSTEMDRUN'
#!/bin/sh
printf 'systemd-run %s\n' "$*" >> "${SYSTEMD_RUN_LOG:?}"
exit 0
SYSTEMDRUN
chmod 755 "$sandbox/bin/systemd-run"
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
export SYSTEMCTL_LOG="$sandbox/systemctl.log"
export SYSTEMD_RUN_LOG="$sandbox/systemd-run.log"
export DOCKER_LOG="$sandbox/docker.log"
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
grep -F 'Type=notify' "$sandbox/etc/systemd/system/vesselstack-gateway.service"
grep -F 'NotifyAccess=main' "$sandbox/etc/systemd/system/vesselstack-gateway.service"
grep -F 'TimeoutStartSec=60s' "$sandbox/etc/systemd/system/vesselstack-gateway.service"
if grep -q '^ExecStartPost=' "$sandbox/etc/systemd/system/vesselstack-gateway.service"; then
    echo "Gateway readiness must use the main process's credential context" >&2
    exit 1
fi
test -x "$sandbox/usr/local/libexec/vesselstack-gateway-ready"
for app in -dockge -uptime-kuma -signalk-native -boat-chat ''; do
    openssl verify -CAfile "$cfg/ca.crt" -verify_hostname "$prefix$app.local" "$cfg/server.crt"
done
cp "$cfg/ca.crt" "$sandbox/initial.crt"
configure
cmp "$cfg/ca.crt" "$sandbox/initial.crt"
configure renew
install -m 755 "$(which true)" "$sandbox/usr/bin/avahi-publish"
install -m 755 "$(which true)" "$sandbox/usr/sbin/avahi-daemon"
cat > "$root/installer/scripts/gateway-ready.py" <<'READY'
raise SystemExit(0)
READY
configure preview
preview_cfg="$sandbox/run/vesselstack-access-preview"
test -x "$sandbox/usr/local/libexec/vesselstack-preview/vesselstack-gateway"
test "$(cat "$cfg/name")" = "$prefix"
grep -F '"apps": {}' "$preview_cfg/config.json" >/dev/null
grep -F '"mode": "native"' "$preview_cfg/config.json" >/dev/null
grep -F "\"root\": \"$root\"" "$preview_cfg/config.json" >/dev/null
cmp "$preview_cfg/ca.crt" "$sandbox/initial.crt"
grep -F -- '--pull never' "$sandbox/docker.log"
grep -F -- '--network none' "$sandbox/docker.log"
grep -F 'golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59' "$sandbox/docker.log"
grep -F "$sandbox/usr/local/libexec/vesselstack-preview/vesselstack-gateway" "$sandbox/systemd-run.log"
echo SECURE_APP_ACCESS=false >> "$settings"
configure
test ! -e "$cfg/config.json"
test ! -e "$sandbox/etc/systemd/system/vesselstack-gateway.service"
cmp "$cfg/ca.crt" "$sandbox/initial.crt"
echo "Secure gateway certificate, settings, reapply and disable passed"
