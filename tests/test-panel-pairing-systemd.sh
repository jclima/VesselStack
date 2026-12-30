#!/bin/bash
# Exercise the control panel's root-owned Boat Chat pairing path under real systemd.
# The service is implicit-root: on systemd 256+, User= plus any seccomp-backed
# directive drops CAP_SETUID. NoNewPrivileges=true keeps it dropped.
set -euo pipefail
umask 022

[[ "${VESSELSTACK_SYSTEMD_PAIRING_TEST:-}" == true ]] || {
    echo "SKIP: set VESSELSTACK_SYSTEMD_PAIRING_TEST=true to run the real-systemd pairing check"
    exit 0
}
(( EUID == 0 )) || { echo "must run as root" >&2; exit 1; }
[[ "$(uname -s)" == Linux ]] || { echo "real systemd pairing test requires Linux" >&2; exit 1; }
[[ "$(ps -p 1 -o comm=)" == systemd ]] || { echo "real systemd pairing test requires systemd as PID 1" >&2; exit 1; }
systemctl --version | head -1

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WORK=$(mktemp -d /run/vesselstack-panel-pairing.XXXXXX)
UNIT="$(basename "$WORK").service"
UNIT_PATH="/run/systemd/system/$UNIT"
[[ ! -e "$UNIT_PATH" && ! -L "$UNIT_PATH" ]] || {
    rmdir "$WORK"
    echo "unit path already exists: $UNIT_PATH" >&2
    exit 1
}
cleanup() {
    systemctl stop "$UNIT" >/dev/null 2>&1 || true
    systemctl reset-failed "$UNIT" >/dev/null 2>&1 || true
    rm -f -- "$UNIT_PATH"
    systemctl daemon-reload >/dev/null 2>&1 || true
    rm -rf -- "$WORK"
}
trap cleanup EXIT

NOBODY_UID=$(id -u nobody)
NOBODY_GID=$(id -g nobody)
chmod 0711 "$WORK"
mkdir -p "$WORK/common" "$WORK/config" "$WORK/data/boat-chat"
chmod 0755 "$WORK/common" "$WORK/data"
chown "$NOBODY_UID:$NOBODY_GID" "$WORK/data/boat-chat"
chmod 0700 "$WORK/data/boat-chat"
install -m 0644 "$REPO_ROOT/common/vesselstack_auth.py" "$WORK/common/vesselstack_auth.py"
install -m 0644 "$REPO_ROOT/common/vesselstack_authctl.py" "$WORK/common/vesselstack_authctl.py"
: > "$WORK/config/vesselstack.env"
: > "$WORK/config/control-panel.env"

cat > "$WORK/probe.py" <<'PY'
import importlib.util
import json
import os
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("vesselstack_auth", ROOT / "common/vesselstack_auth.py")
assert spec and spec.loader
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)

assert os.getuid() == 0 and os.getgid() == 0
assert os.environ["HOME"] == "/root"
assert os.environ["LOGNAME"] == "root"
assert os.environ["SHELL"].startswith("/")
assert os.environ['USER'] == 'root'
status = {}
for line in Path("/proc/self/status").read_text().splitlines():
    if line.startswith(("CapEff:", "CapPrm:", "CapAmb:")):
        key, value = line.split(":", 1)
        status[key] = int(value.strip(), 16)
assert status["CapEff"] & (1 << 6) and status["CapEff"] & (1 << 7)
assert status["CapPrm"] & (1 << 6) and status["CapPrm"] & (1 << 7)
assert status["CapAmb"] == 0

path = ROOT / "data" / "boat-chat" / auth.CHAT_STORE_NAME
store = auth.AuthStore(path, min_passphrase=auth.CHAT_MIN_PASSPHRASE_LENGTH,
                       expose_role=True, inherit_owner=True,
                       helper_path=ROOT / "common" / "vesselstack_authctl.py")
store.create_pairing(ask="probe")  # the Control Panel's Boat Chat link, through the privilege-dropping helper
data = json.loads(path.read_text())
assert len(data["pairings"]) == 1
assert data["pairings"][0]["ask"] == "probe"
store.set_owner_hash(auth.hash_passphrase("fictional-probe-boat-code"))  # the owner's boat code, same helper
assert store.owner_code_set()
for item in (path, path.with_name(path.name + ".lock")):
    info = item.stat()
    assert info.st_uid == os.stat(ROOT / "data" / "boat-chat").st_uid
    assert info.st_gid == os.stat(ROOT / "data" / "boat-chat").st_gid
    assert stat.S_IMODE(info.st_mode) == 0o600
PY
chmod 0755 "$WORK/probe.py"

sed -e "s|@VESSELSTACK_ROOT@|$WORK|g" \
    -e 's/^Type=.*/Type=oneshot/' \
    -e '/^Restart=/d' -e '/^RestartSec=/d' \
    -e "s|^ExecStart=.*|ExecStart=/usr/bin/python3 -I $WORK/probe.py|" \
    "$REPO_ROOT/systemd/vesselstack-control-panel.service.in" > "$UNIT_PATH"

systemctl daemon-reload
systemd-analyze verify "$UNIT_PATH"
systemctl start "$UNIT" || {
    journalctl -u "$UNIT" --no-pager -n 40 >&2
    exit 1
}
result=$(systemctl show -p Result --value "$UNIT")
[[ "$result" == success ]] || { echo "pairing service failed: result=$result" >&2; exit 1; }
echo "real systemd control-panel pairing check passed"
