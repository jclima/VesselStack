#!/bin/bash
# Run only from the installed, root-owned installer or the renewal timer.
set -euo pipefail
umask 077
root=${1:?application root}
envfile=${2:?settings file}
operation=${3:-install}
system_root=${VESSELSTACK_SYSTEM_ROOT:-}
if [[ "$operation" == preview ]]; then
    # Preview material is disposable, private, and deliberately separate from
    # the permanent gateway state so a cancelled prepare cannot alter access.
    cfg="$system_root/run/vesselstack-access-preview"
else
    cfg="$system_root/etc/vesselstack-gateway"
fi
units="$system_root/etc/systemd/system"
bin="$system_root/usr/local/libexec/vesselstack-gateway"
preview_bin="$system_root/usr/local/libexec/vesselstack-preview/vesselstack-gateway"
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
if [[ $operation == renew ]]; then
    openssl x509 -checkend 2592000 -noout -in "$cfg/server.crt" >/dev/null && exit 0
    [[ -s "$cfg/config.json" ]] || exit 0
fi

if [[ $operation == preview ]]; then
    avahi_root=${system_root:-}
    if [[ ! -x "${avahi_root}/usr/bin/avahi-publish" || ! -x "${avahi_root}/usr/sbin/avahi-daemon" ]]; then
        offline=${OFFLINE:-${VESSELSTACK_OFFLINE:-false}}
        if [[ "$offline" == true || -n "$system_root" ]]; then
            echo "Secure app access preview requires avahi-daemon and avahi-utils; install them before an offline preview." >&2
            exit 1
        fi
        DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 \
            -o Acquire::https::Timeout=10 install -y --no-install-recommends avahi-daemon avahi-utils </dev/null || {
            echo "Could not install avahi-daemon and avahi-utils for Secure app access preview." >&2
            exit 1
        }
    fi
    # Preview may be the first install, so do not assume that the release has a
    # compiled gateway. Build only from the bundled source and an immutable,
    # release-pinned builder image. The resolver proves an offline image is the
    # one recorded for this release before Docker sees it.
    gateway_builder='golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59'
    gateway_source="$root/installer/gateway"
    [[ -d "$gateway_source" ]] || { echo "Secure app access preview is missing bundled gateway source." >&2; exit 1; }
    builder="$gateway_builder"
    if ! docker image inspect "$gateway_builder" >/dev/null 2>&1; then
        offline=${OFFLINE:-${VESSELSTACK_OFFLINE:-false}}
        if [[ "$offline" == true ]]; then
            resolver="$root/installer/scripts/lib/resolve-offline-image.py"
            [[ -f "$resolver" ]] || { echo "Offline preview requires the bundled image resolver." >&2; exit 1; }
            builder=$(python3 -I -B "$resolver" "$gateway_builder") || {
                echo "Offline preview requires the verified gateway builder from the bundle." >&2
                exit 1
            }
            [[ "$builder" =~ ^(golang:1\.25-alpine@sha256:|sha256:)[0-9a-f]{64}$ ]] || {
                echo "Offline preview resolved an invalid gateway builder image." >&2
                exit 1
            }
        else
            docker pull "$gateway_builder"
        fi
    fi
    install -d -m 0755 "${preview_bin%/*}"
    build_dir=$(mktemp -d "${system_root:-/run}/vesselstack-preview-build.XXXXXX")
    trap 'rm -rf -- "$build_dir"' EXIT
    chmod 0755 "$build_dir"
    docker run --pull never --rm --network none \
        -v "$gateway_source:/src:ro" -v "$build_dir:/out" -w /src \
        -e CGO_ENABLED=0 -e GO111MODULE=off "$builder" \
        go build -trimpath -o /out/vesselstack-gateway main.go
    [[ -x "$build_dir/vesselstack-gateway" ]] || { echo "Gateway preview build did not produce an executable." >&2; exit 1; }
    install -m 0755 "$build_dir/vesselstack-gateway" "$preview_bin"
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
import ipaddress, json, os, re, secrets, shutil, subprocess, sys, tempfile
from pathlib import Path
root, env, cfg = map(Path, sys.argv[1:4])
preview = sys.argv[4] == "preview"
permanent_cfg = Path(os.environ.get("VESSELSTACK_SYSTEM_ROOT") or "/") / "etc" / "vesselstack-gateway"
if preview:
    permanent_cfg.mkdir(parents=True, exist_ok=True)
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
    name = (permanent_cfg if preview else cfg) / "name"
    saved = name.read_text().strip() if name.exists() else ""
    prefix = settings.get("SECURE_APP_PREFIX") or saved or "vs-" + secrets.token_hex(3)
    if not re.fullmatch("[a-z0-9][a-z0-9-]{1,28}[a-z0-9]", prefix) or (saved and prefix != saved):
        raise SystemExit("Keep the original secure name or leave the name blank.")
    data = dict(prefix=prefix, bind=bind, panel=int(settings.get("CONTROL_PANEL_PORT","8780")),
                apps={} if preview else gateway.targets(env), secret=secrets.token_hex(32))
    if preview:
        data.update(mode=settings.get("SIGNALK_MODE", "existing"), root=str(root))
    if not saved:
        name.write_text(prefix)
names = [prefix+".local"] + [prefix+"-"+app+".local" for app in sorted(gateway.WEB)]
ca, key = (permanent_cfg/"ca.crt", permanent_cfg/"ca.key") if preview else (cfg/"ca.crt", cfg/"ca.key")
with tempfile.TemporaryDirectory(dir=cfg) as folder, \
     tempfile.TemporaryDirectory(dir=(permanent_cfg if preview else cfg)) as ca_folder:
    tmp = Path(folder)
    ca_tmp = Path(ca_folder)
    if not ca.exists() and not key.exists():
        constraints = ",".join("permitted;DNS:"+n for n in names)
        run("openssl","req","-new","-x509","-nodes","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256",
            "-sha256","-days","3650","-subj","/CN="+prefix+" VesselStack CA",
            "-addext","basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext","keyUsage=critical,keyCertSign,cRLSign",
            "-addext","nameConstraints=critical,"+constraints,
            "-keyout",ca_tmp/"ca.key","-out",ca_tmp/"ca.crt")
        os.replace(ca_tmp/"ca.key",key)
        os.replace(ca_tmp/"ca.crt",ca)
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
    if preview:
        # The preview unit needs only the public trust anchor; retain the CA
        # private key exclusively in the permanent root-owned directory.
        shutil.copyfile(ca, cfg / "ca.crt")
        os.chmod(cfg / "ca.crt", 0o644)
if sys.argv[4] != "renew":
    url = f"http://{bind}:9442/"
    print("On the boat Wi-Fi, scan this code or open",url)
    print(qr_terminal(url, color=sys.stdout.isatty()))
    print("Before trusting the certificate, match every pair in this SHA-256 fingerprint.")
    print(run("openssl","x509","-noout","-in",ca,"-sha256","-fingerprint").split("=")[1])
    print("Bookmark your Control Panel at https://"+names[0]+":9443/")
PY
if [[ $operation == renew ]]; then
    systemctl try-restart vesselstack-gateway.service
    exit 0
fi

if [[ $operation == preview ]]; then
    # The transient unit receives credentials through systemd's credential
    # directory. It has no enablement or permanent service files and expires
    # automatically even when the caller disappears.
    systemd-run --unit=vesselstack-access-preview --property=RuntimeMaxSec=1800 \
        --property=CollectMode=inactive-or-failed --property=NoNewPrivileges=yes \
        --property=User=vesselstack-gateway --property=Group=vesselstack-gateway \
        --property=PrivateTmp=yes --property=ProtectSystem=strict \
        --property=ProtectHome=yes --property=LoadCredential=config.json:"$cfg/config.json" \
        --property=LoadCredential=server.key:"$cfg/server.key" \
        --property=LoadCredential=server.crt:"$cfg/server.crt" \
        --property=LoadCredential=ca.crt:"$cfg/ca.crt" \
        "$preview_bin"
    if ! systemctl is-active --quiet vesselstack-access-preview || \
       ! CREDENTIALS_DIRECTORY="$cfg" python3 -I "$root/installer/scripts/gateway-ready.py"; then
        systemctl stop vesselstack-access-preview || true
        exit 1
    fi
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
