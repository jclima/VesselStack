#!/bin/bash
# Run only from the installed, root-owned installer or the renewal timer.
set -euo pipefail
umask 077
root=${1:?application root}
envfile=${2:?settings file}
system_root=${VESSELSTACK_SYSTEM_ROOT:-}
cfg="$system_root/etc/vesselstack-gateway"
units="$system_root/etc/systemd/system"
bin="$system_root/usr/local/libexec/vesselstack-gateway"
templates="$root/installer/systemd"
enabled=$(python3 -I "$root/common/env_file.py" get "$envfile" SECURE_APP_ACCESS)
if [[ "$enabled" != true ]]; then
    [[ -f "$units/vesselstack-gateway.service" ]] || exit 0
    systemctl disable --now vesselstack-gateway-renew.timer vesselstack-gateway.service
    rm -f "$cfg/config.json" "$cfg/server.key" "$cfg/server.crt" "$bin" "$system_root/usr/local/libexec/vesselstack-gateway-ready" \
        "$units/vesselstack-gateway.service" "$units/vesselstack-gateway-renew."{service,timer}
    systemctl daemon-reload
    exit 0
fi
install -d -m 0700 "$cfg"
exec 9>"$cfg/lock"
flock 9
if [[ ${3:-} == renew ]]; then
    openssl x509 -checkend 2592000 -noout -in "$cfg/server.crt" >/dev/null && exit 0
    [[ -s "$cfg/config.json" ]] || exit 0
fi

# DynamicUser cannot access Avahi's D-Bus policy reliably. Keep one dedicated,
# unprivileged identity with no home and no login shell instead.
if getent passwd vesselstack-gateway >/dev/null; then
    IFS=: read -r _ _ uid _ _ home shell < <(getent passwd vesselstack-gateway)
    groups=$(id -Gn vesselstack-gateway)
    if (( uid == 0 || uid >= 1000 )) || [[ "$home" != "/nonexistent" ]] || [[ "$shell" != "/usr/sbin/nologin" && "$shell" != "/bin/false" ]] || [[ "$groups" != "vesselstack-gateway" ]]; then
        echo "Refusing unexpected existing vesselstack-gateway account (uid/home/shell); inspect it before continuing." >&2
        exit 1
    fi
else
    printf 'u vesselstack-gateway - "VesselStack secure gateway" /nonexistent /usr/sbin/nologin\n' | systemd-sysusers -
fi
python3 -I -B - "$root" "$envfile" "$cfg" "${3:-install}" <<'PY'
import ipaddress, json, os, re, secrets, subprocess, sys, tempfile
from pathlib import Path
root, env, cfg = map(Path, sys.argv[1:4])
sys.path.insert(0, str(root))
from common import config_registry, env_file, gateway
from common.vesselstack_auth import qr_terminal
settings = {r.key:r.value for r in env_file.load(env)}
def run(*args):
    return subprocess.check_output(args, text=True).strip()

def private(value):
    ip = ipaddress.IPv4Address(value)
    return any(ip in network for network in config_registry.PRIVATE_LAN)

path = cfg / "config.json"
if sys.argv[4] == "renew":
    data = json.loads(path.read_text())
    prefix = data["prefix"]
else:
    bind = settings.get("SECURE_APP_BIND")
    if not bind:
        addresses = json.loads(run("ip", "-j", "-4", "addr", "show", "up", "scope", "global"))
        choices = [addr["local"] for link in addresses if not link["ifname"].startswith(
            ("docker", "br-", "veth", "tailscale", "tun", "wg", "virbr"))
            for addr in link["addr_info"] if private(addr["local"])]
        if len(choices) != 1:
            raise SystemExit("Choose the boat Wi-Fi address in Secure app access settings.")
        bind = choices[0]
    if not private(bind) or settings.get("CONTROL_PANEL_HOST","127.0.0.1") != "127.0.0.1":
        raise SystemExit("Use a private boat network address and a local-only Control Panel.")
    name = cfg / "name"
    saved = name.read_text().strip() if name.exists() else ""
    prefix = settings.get("SECURE_APP_PREFIX") or saved or "vs-" + secrets.token_hex(3)
    if not re.fullmatch("[a-z0-9][a-z0-9-]{1,28}[a-z0-9]", prefix) or (saved and prefix != saved):
        raise SystemExit("Keep the original secure name or leave the name blank.")
    data = dict(prefix=prefix, bind=bind, panel=int(settings.get("CONTROL_PANEL_PORT","8780")),
                apps=gateway.targets(env), secret=secrets.token_hex(32))
    if not saved:
        name.write_text(prefix)
names = [prefix+".local"] + [prefix+"-"+app+".local" for app in sorted(gateway.WEB)]
ca, key = cfg/"ca.crt", cfg/"ca.key"
with tempfile.TemporaryDirectory(dir=cfg) as folder:
    tmp = Path(folder)
    if not ca.exists() and not key.exists():
        constraints = ",".join("permitted;DNS:"+n for n in names)
        run("openssl","req","-new","-x509","-nodes","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256",
            "-sha256","-days","3650","-subj","/CN="+prefix+" VesselStack CA",
            "-addext","basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext","keyUsage=critical,keyCertSign,cRLSign",
            "-addext","nameConstraints=critical,"+constraints,
            "-keyout",tmp/"ca.key","-out",tmp/"ca.crt")
        os.replace(tmp/"ca.key",key)
        os.replace(tmp/"ca.crt",ca)
    run("openssl","req","-new","-nodes","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256",
        "-subj","/CN="+names[0],"-keyout",tmp/"server.key","-out",tmp/"request")
    (tmp/"ext").write_text("basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName="
                          + ",".join("DNS:"+n for n in names)+"\n")
    run("openssl","x509","-req","-sha256","-days","365","-in",tmp/"request","-CA",ca,"-CAkey",key,
        "-set_serial","0x"+secrets.token_hex(16),"-extfile",tmp/"ext","-out",tmp/"server.crt")
    run("openssl","verify","-CAfile",ca,tmp/"server.crt")
    (tmp/"config.json").write_text(json.dumps(data, sort_keys=True))
    for filename in ("server.key","server.crt","config.json"):
        os.replace(tmp/filename,cfg/filename)
if sys.argv[4] != "renew":
    url = f"http://{bind}:9442/"
    print("On the boat Wi-Fi, scan this code or open",url)
    print(qr_terminal(url, color=sys.stdout.isatty()))
    print("Before trusting the certificate, match every pair in this SHA-256 fingerprint.")
    print(run("openssl","x509","-noout","-in",ca,"-sha256","-fingerprint").split("=")[1])
    print("Bookmark your Control Panel at https://"+names[0]+":9443/")
PY
if [[ ${3:-} == renew ]]; then
    systemctl try-restart vesselstack-gateway.service
    exit 0
fi
install -d -m 0755 "${bin%/*}"
install -m 0755 "$root/gateway/vesselstack-gateway" "$bin"
ready="$system_root/usr/local/libexec/vesselstack-gateway-ready"
install -d -m 0755 "${ready%/*}"
install -m 0755 "$root/installer/scripts/gateway-ready.py" "$ready"
install -m 0644 "$templates/vesselstack-gateway.service.in" "$units/vesselstack-gateway.service"
sed "s|@ROOT@|$root|g" "$templates/vesselstack-gateway-renew.service.in" > "$units/vesselstack-gateway-renew.service"
chmod 0644 "$units/vesselstack-gateway-renew.service"
install -m 0644 "$templates/vesselstack-gateway-renew.timer.in" "$units/vesselstack-gateway-renew.timer"
systemctl daemon-reload
systemctl enable vesselstack-gateway.service vesselstack-gateway-renew.timer
if [[ ${START:-0} == 1 ]]; then
    systemctl restart vesselstack-gateway.service
    systemctl start vesselstack-gateway-renew.timer
else
    systemctl try-restart vesselstack-gateway.service
fi
