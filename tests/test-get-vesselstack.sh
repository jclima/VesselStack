#!/bin/bash
# Guided bootstrap (scripts/get-vesselstack.sh) against fake curl, apt-get, docker,
# systemctl and vesselstackctl stubs and a fake release tarball. Nothing is
# installed on the host. Needs root and Linux (stat -c, setpriv).

set -euo pipefail
# These runs start the installer with no Home Assistant behind it: skip the wait for its history API.
export VESSELSTACK_HA_READY_TIMEOUT=0

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
# /tmp and (on GitHub runners) /opt are world-writable, so root-controlled
# fixtures need a base whose whole chain is root-owned and not group/world-writable.
TEST_BASE=/usr/local/share/vs-test
install -d -m 0755 -o root -g root "$TEST_BASE"
_chain=$(realpath "$TEST_BASE")
while :; do
    read -r _uid _mode < <(stat -c '%u %a' "$_chain")
    if [ "$_uid" != 0 ] || [ $(( 0$_mode & 0022 )) -ne 0 ]; then
        echo "test base $_chain is not root-controlled (uid $_uid, mode $_mode)" >&2
        exit 1
    fi
    [ "$_chain" = / ] && break
    _chain=$(dirname "$_chain")
done
TEST_ROOT=$(mktemp -d -p "$TEST_BASE" vs-get.XXXXXX)
chmod 0755 "$TEST_ROOT"
trap 'rm -rf -- "$TEST_ROOT"; userdel vesselstack-wizard >/dev/null 2>&1 || true' EXIT

GET="$TEST_ROOT/get-vesselstack.sh"
FAKE_BIN="$TEST_ROOT/bin"
SERVE="$TEST_ROOT/serve"
RELEASE_BASE="$TEST_ROOT/releases"
APP_ROOT="$TEST_ROOT/opt/vesselstack"
LOG="$TEST_ROOT/calls.log"
OUT="$TEST_ROOT/out"
VER=0.9.9
install -d "$FAKE_BIN" "$SERVE"
install -m 0755 "$REPO_ROOT/scripts/get-vesselstack.sh" "$GET"

# ---- stubs --------------------------------------------------------------
cat > "$FAKE_BIN/curl" <<'EOF2'
#!/bin/bash
echo "curl $*" >> "$TEST_ROOT/curl.log"
out=; url=; head=0
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift 2 ;;
        -I|-fsSI) head=1; shift ;;
        -*) case "$1" in *I*) head=1 ;; esac; shift ;;
        *) url=$1; shift ;;
    esac
done
[ "$head" -eq 1 ] && exit 0
name=${url##*/}
[ ! -e "$TEST_ROOT/serve/$name.fail" ] || exit 22
cp "$TEST_ROOT/serve/$name" "$out" || exit 22
EOF2
cat > "$FAKE_BIN/apt-get" <<'EOF2'
#!/bin/bash
echo "apt-get $*" >> "$LOG"
case "$1" in
    -s)  # simulation: "Remv" lines a test chose
        if [ "$2" = remove ] && [ -e "$TEST_ROOT/apt-sim-remove" ]; then cat "$TEST_ROOT/apt-sim-remove"; fi ;;
    update)
        if [ -e "$TEST_ROOT/apt-update-fail" ]; then echo "E: Failed to fetch https://download.docker.com" >&2; exit 100; fi ;;
    install)
        case "$*" in
            *docker*)
                if [ -e "$TEST_ROOT/apt-install-fail" ]; then echo "E: Unable to locate package" >&2; exit 100; fi
                touch "$TEST_ROOT/docker-installed"
                # The "no docker" PATH (docker_absent) gains the docker stub once the engine is installed.
                case "$*" in
                    *docker-ce*)
                        fake=$(dirname "$(readlink -f "$0")")
                        if [ -d "$TEST_ROOT/bin-nodocker" ]; then ln -sf "$fake/docker" "$TEST_ROOT/bin-nodocker/docker"; fi ;;
                esac ;;
        esac ;;
esac
exit 0
EOF2
cat > "$FAKE_BIN/apt-cache" <<'EOF2'
#!/bin/bash
# "policy PKG": candidates come from $TEST_ROOT/apt-candidates ("PKG VERSION" lines) and, once
# Docker's repository entry has been written, also from $TEST_ROOT/apt-candidates-repo.
[ "$1" = policy ] || exit 1
files=("$TEST_ROOT/apt-candidates")
if [ -e "$TEST_ROOT/etc-apt/sources.list.d/docker.sources" ]; then files+=("$TEST_ROOT/apt-candidates-repo"); fi
version=$(cat "${files[@]}" 2>/dev/null | awk -v p="$2" '$1 == p {print $2; exit}')
printf '%s:\n  Installed: (none)\n  Candidate: %s\n' "$2" "${version:-(none)}"
EOF2
cat > "$FAKE_BIN/dpkg-query" <<'EOF2'
#!/bin/bash
pkg=${*: -1}
if grep -qxF "$pkg" "$TEST_ROOT/missing-pkgs" 2>/dev/null; then exit 1; fi
case "$pkg" in
    # Docker-related packages count as installed only when a test lists them.
    docker-ce|docker.io|docker-cli|docker-compose|docker-compose-v2|docker-doc|docker-buildx|podman-docker|containerd|runc)
        grep -qxF "$pkg" "$TEST_ROOT/installed-pkgs" 2>/dev/null || exit 1 ;;
esac
printf installed
EOF2
cat > "$FAKE_BIN/dpkg" <<'EOF2'
#!/bin/bash
# Querying the architecture is read-only and is not logged (the truncation test counts logged calls).
if [ "$1" = --print-architecture ]; then cat "$TEST_ROOT/dpkg-arch"; exit 0; fi
echo "dpkg $*" >> "$LOG"
exit 0
EOF2
cat > "$FAKE_BIN/gpg" <<'EOF2'
#!/bin/bash
# Prints the colon-format listing a test chose for "the downloaded key".
echo "gpg $*" >> "$LOG"
[ ! -e "$TEST_ROOT/gpg-unreadable" ] || exit 2
cat "$TEST_ROOT/gpg-colons"
EOF2
cat > "$FAKE_BIN/docker" <<'EOF2'
#!/bin/bash
echo "docker $*" >> "$LOG"
case "$1" in
    --version) echo "Docker version 29.9.2, build 0000000" ;;
    info) [ ! -e "$TEST_ROOT/docker-info-fail" ] || exit 1 ;;
    ps) if [ -e "$TEST_ROOT/docker-containers" ]; then echo abc123; fi ;;
    volume) if [ -e "$TEST_ROOT/docker-volumes" ]; then echo vol1; fi ;;
    compose) [ -e "$TEST_ROOT/docker-installed" ] || exit 1
             echo "Docker Compose version $(cat "$TEST_ROOT/compose-version")" ;;
    *) [ -e "$TEST_ROOT/docker-installed" ] ;;
esac
EOF2
cat > "$FAKE_BIN/systemctl" <<'EOF2'
#!/bin/bash
echo "systemctl $*" >> "$LOG"
if [ "$1" = is-active ] && [ -e "$TEST_ROOT/docker-inactive" ]; then exit 3; fi
if [ "$1" = enable ]; then rm -f "$TEST_ROOT/docker-inactive"; fi
exit 0
EOF2
for tool in usermod gpasswd adduser groupadd; do
    cat > "$FAKE_BIN/$tool" <<EOF2
#!/bin/bash
echo "$tool \$*" >> "\$LOG"
EOF2
done
cat > "$FAKE_BIN/runuser" <<'EOF2'
#!/bin/bash
echo "runuser $*" >> "$LOG"
exec "$(PATH=/usr/sbin:/sbin:/usr/bin:/bin command -v runuser)" "$@"
EOF2
# Real account management only for the temporary wizard account; everything else is logged only.
cat > "$FAKE_BIN/useradd" <<'EOF2'
#!/bin/bash
echo "useradd $*" >> "$LOG"
if [ "${*: -1}" = vesselstack-wizard ]; then
    exec "$(PATH=/usr/sbin:/sbin:/usr/bin:/bin command -v useradd)" "$@"
fi
exit 0
EOF2
cat > "$FAKE_BIN/userdel" <<'EOF2'
#!/bin/bash
echo "userdel $*" >> "$LOG"
if [ "${*: -1}" = vesselstack-wizard ]; then
    exec "$(PATH=/usr/sbin:/sbin:/usr/bin:/bin command -v userdel)" "$@"
fi
exit 0
EOF2
cat > "$FAKE_BIN/vesselstackctl" <<'EOF2'
#!/bin/bash
echo "ctl $* WHEELHOUSE=${VESSELSTACK_WHEELHOUSE:-} OFFLINE=${VESSELSTACK_OFFLINE:-}" >> "$LOG"
echo "ctlenv $1 NONINTERACTIVE=${VESSELSTACK_NONINTERACTIVE:-} ALLOW=${VESSELSTACK_BACKUP_ALLOW_UNMOUNTED:-}" >> "$LOG"
# Behave like the released v0.2.0/v0.3.0 controllers: "update" reads ONLY $1, as the
# release directory, and fails on anything else (for example a leading --offline).
# FAKE_CTL_NEW=1 behaves like this release's controller: --help lists backup-drive and update takes
# --backup-choice=system-disk-once after the directory.
if [ "$1" = --help ] && [ -n "${FAKE_CTL_NEW:-}" ]; then
    echo "  backup-drive list --json"
    exit 0
fi
if [ "$1" = update ] && [ -n "${FAKE_CTL_WRITE_MARKER:-}" ]; then
    # An update that died after install.sh recorded its marker (FAKE_CTL_WRITE_MARKER is the backup path).
    mkdir -p "$VESSELSTACK_ROOT/config"
    printf 'version=%s\nfrom=0.0.1\nstarted=2026-11-14T10:00:00Z\nstart=1\nsource=%s\nbackup=%s\n' \
        "$(cat "$2/VERSION")" "$2" "${FAKE_CTL_WRITE_MARKER}" > "$VESSELSTACK_ROOT/config/install-in-progress"
fi
if [ "$1" = update ]; then
    [ -x "$2/install.sh" ] || { echo "Not a VesselStack release directory: $2" >&2; exit 1; }
    if [ -n "${FAKE_CTL_NEW:-}" ] && [ "$#" -eq 3 ] && [ "$3" = --backup-choice=system-disk-once ]; then :
    else [ "$#" -eq 2 ] || { echo "old ctl: unexpected extra arguments" >&2; exit 1; }; fi
fi
case "$1" in urls) echo "Boat Chat  http://0.0.0.0:8765" ;; esac
if [ "$1" = doctor ] && [ "${FAKE_PENDING_ACCOUNTS:-}" = 1 ] && [ "${VESSELSTACK_INSTALLER_DOCTOR_CONTEXT:-}" = 1 ]; then
    echo 'RESULT pending-owner-accounts' >&2
    exit 1
fi
# Sign-in stubs: "passphrase set SCOPE --stdin" reads the passphrase from standard input (never argv) and keeps
# a copy in $TEST_ROOT/pass-SCOPE so a test can compare it; policy: at least 8 characters.
if [ "$1" = passphrase ]; then
    case "$2" in
        status) if [ -e "$TEST_ROOT/pass-$3" ]; then echo "$3 passphrase: set"; else echo "$3 passphrase: not set"; fi
                echo "$3 signed-in devices: 0"; exit 0 ;;
        set) [ "$4" = --stdin ] || exit 2
             IFS= read -r pw
             if [ "${#pw}" -lt 8 ]; then echo "Use at least 8 characters; a few random words work well." >&2; exit 1; fi
             printf '%s' "$pw" > "$TEST_ROOT/pass-$3"; exit 0 ;;
    esac
fi
if [ "$1" = panel-link ]; then echo "PAIRING-LINK for $*"; echo "QR-CODE-BLOCK"; exit 0; fi
[ -z "${FAKE_CTL_FAIL:-}" ] || [ "$1" != "${FAKE_CTL_FAIL}" ]
EOF2
chmod 0755 "$FAKE_BIN"/*

# ---- fixture release tarball -----------------------------------------------
SRC="$TEST_ROOT/src/vesselstack-$VER"
install -d "$SRC/scripts" "$SRC/wizard"
printf '%s\n' "$VER" > "$SRC/VERSION"
printf 'deadbeef\n' > "$SRC/COMMIT"
cat > "$SRC/install.sh" <<'EOF2'
#!/bin/bash
echo "install $* WHEELHOUSE=${VESSELSTACK_WHEELHOUSE:-}" >> "$LOG"
echo "installenv $* NONINTERACTIVE=${VESSELSTACK_NONINTERACTIVE:-}" >> "$LOG"
case " $* " in
    *" --dry-run "*) [ -z "${FAKE_FAIL_DRY:-}" ] || exit 1; exit 0 ;;
esac
mkdir -p "$VESSELSTACK_ROOT/config"
[ -e "$VESSELSTACK_ROOT/config/vesselstack.env" ] || cp -- "$2" "$VESSELSTACK_ROOT/config/vesselstack.env"
# Like the real installer, the sign-in mode is resolved in the installed file only.
[ -z "${FAKE_EASY:-}" ] || echo VESSELSTACK_ACCESS_MODE=easy >> "$VESSELSTACK_ROOT/config/vesselstack.env"
printf '%s\n' "$(cat "$(dirname "$0")/VERSION")" > "$VESSELSTACK_ROOT/config/installed-version"
# Like the real installer: the marker stays until the start phase has succeeded.
if [ -n "${FAKE_FAIL_START:-}" ]; then
    printf 'version=%s\nfrom=%s\nstarted=2026-11-14T10:00:00Z\nstart=1\nsource=%s\nbackup=%s\n' \
        "$(cat "$(dirname "$0")/VERSION")" "${FAKE_MARKER_FROM:-none}" "$(dirname "$0")" "${FAKE_MARKER_BACKUP:-}" > "$VESSELSTACK_ROOT/config/install-in-progress"
    exit 1
fi
rm -f "$VESSELSTACK_ROOT/config/install-in-progress"
EOF2
cat > "$SRC/scripts/prepare-offline-bundle.sh" <<'EOF2'
#!/bin/bash
echo "bundle $*" >> "$LOG"
exit 0
EOF2
cat > "$SRC/vesselstack-wizard.py" <<'EOF2'
# Web mode runs as an unprivileged user with a minimal environment (no LOG, no TEST_ROOT).
# --validate, --help and --cli run the REAL wizard code from the repository (as root).
import os, runpy, sys
args = sys.argv[1:]
mode = ""
try:
    mode = open("@TEST_ROOT@/wizard-mode").read().strip()
except OSError:
    pass

def run_real():
    sys.argv = [sys.argv[0]] + args
    try:
        runpy.run_path("@REPO_ROOT@/vesselstack-wizard.py", run_name="__main__")
    except SystemExit as exc:
        return exc.code
    return 0

if "--validate" in args:
    with open("@TEST_ROOT@/validate.log", "a") as log:
        log.write(args[args.index("--validate") + 1] + "\n")
    sys.exit(run_real())
if "--help" in args or "--cli" in args:
    code = run_real()
    if "--cli" in args and not code and mode == "cli-tamper":
        with open(args[args.index("--output") + 1], "a") as handle:
            handle.write("NOT_A_SETTING=x\n")
    sys.exit(code)
out = args[args.index("--output") + 1]
port = args[args.index("--port") + 1]
print("VesselStack wizard: http://127.0.0.1:" + port)
print("Open this address (valid for this run only): http://127.0.0.1:" + port + "/#token=FAKETOKEN123")
print("uid=" + str(os.getuid()) + " env=" + ",".join(sorted(os.environ)))
if mode == "nosave":
    sys.exit(0)
if mode == "symlink":
    os.symlink("/etc/passwd", out); sys.exit(0)
if mode == "fifo":
    os.mkfifo(out); sys.exit(0)
with open(out, "w") as handle:
    handle.write("BOAT_NAME='Test Boat'\nVESSELSTACK_USER=daemon\nBOAT_MMSI=''\n")
    if mode == "big":
        handle.write("# " + "x" * 70000 + "\n")
    if mode == "unknown":
        handle.write("NOT_A_SETTING=x\n")
    if mode == "badchars":
        handle.write("BOAT_CALLSIGN='a;b'\n")
    if mode == "enum":
        handle.write("SIGNALK_MODE=surprise\n")
    if mode == "boolean":
        handle.write("AIS_ENABLE=yes\n")
    if mode == "inject":
        handle.write("BOAT_CALLSIGN=$(touch @TEST_ROOT@/pwned-wizard)\n")
EOF2
sed -i "s|@TEST_ROOT@|$TEST_ROOT|g; s|@REPO_ROOT@|$REPO_ROOT|g" "$SRC/vesselstack-wizard.py"
chmod 0755 "$SRC/install.sh" "$SRC/scripts/prepare-offline-bundle.sh"
# The release ships the prompt library the bootstrap uses for the unmounted-backup question.
install -d "$SRC/scripts/lib"
install -m 0644 "$REPO_ROOT/scripts/lib/remediate.sh" "$SRC/scripts/lib/remediate.sh"
GOOD="$TEST_ROOT/good.tar.gz"
tar -C "$TEST_ROOT/src" -czf "$GOOD" "vesselstack-$VER"
GOOD_SHA=$(sha256sum "$GOOD" | cut -d' ' -f1)

serve_tarball() {  # file [sha256]
    cp "$1" "$SERVE/vesselstack-$VER.tar.gz"
    printf '%s  vesselstack-%s.tar.gz\n' "${2:-$(sha256sum "$1" | cut -d' ' -f1)}" "$VER" > "$SERVE/vesselstack-$VER.tar.gz.sha256"
}

make_evil() {  # kind -> path
    python3 - "$1" "$TEST_ROOT/evil-$1.tar.gz" "$VER" <<'PY'
import io, sys, tarfile
kind, out, ver = sys.argv[1:]
top = f"vesselstack-{ver}"
def add(archive, name, data=b"x", **kw):
    info = tarfile.TarInfo(name); info.size = len(data); info.mode = kw.get("mode", 0o644)
    archive.addfile(info, io.BytesIO(data))
with tarfile.open(out, "w:gz") as archive:
    add(archive, f"{top}/VERSION", ver.encode() + b"\n")
    if kind == "traversal": add(archive, f"{top}/../../escaped.txt")
    elif kind == "absolute": add(archive, "/etc/vs-escaped.txt")
    elif kind == "prefix": add(archive, "elsewhere/file")
    elif kind == "setuid": add(archive, f"{top}/suid", mode=0o4755)
    elif kind in ("symlink", "hardlink"):
        info = tarfile.TarInfo(f"{top}/link"); info.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
        info.linkname = "/etc/passwd" if kind == "symlink" else f"{top}/VERSION"
        archive.addfile(info)
    elif kind == "device":
        info = tarfile.TarInfo(f"{top}/null"); info.type = tarfile.CHRTYPE; archive.addfile(info)
PY
    echo "$TEST_ROOT/evil-$1.tar.gz"
}

# ---- helpers -------------------------------------------------------------
write_config() {  # [user]
    cat > "$TEST_ROOT/in.env" <<EOF2
BOAT_NAME='Test Boat'
VESSELSTACK_USER=${1:-daemon}
VESSELSTACK_ROOT=$APP_ROOT
HOME_ASSISTANT_TOKEN=sekrit-token-value
BOAT_MMSI=''
EOF2
    chmod 0644 "$TEST_ROOT/in.env"
}

DOCKER_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88
# set_os ID CODENAME [EXTRA os-release lines...]: the os-release file the script reads.
set_os() {
    local id=$1 codename=$2
    shift 2
    { printf 'ID=%s\nVERSION_CODENAME=%s\nPRETTY_NAME="Fake %s %s"\n' "$id" "$codename" "$id" "$codename"; printf '%s\n' "$@"; } > "$TEST_ROOT/os-release"
}

reset_state() {
    rm -rf -- "$RELEASE_BASE" "$APP_ROOT" "$LOG" "$TEST_ROOT/curl.log" "$TEST_ROOT/docker-installed" "$TEST_ROOT/docker-inactive" \
        "$TEST_ROOT/missing-pkgs" "$TEST_ROOT/answers" "$TEST_ROOT/wizard-mode" "$TEST_ROOT/pwned-wizard" "$SERVE"/*.fail \
        "$TEST_ROOT/etc-apt" "$TEST_ROOT/var-lib-docker" "$TEST_ROOT/installed-pkgs" "$TEST_ROOT/apt-update-fail" \
        "$TEST_ROOT/apt-install-fail" "$TEST_ROOT/docker-info-fail" "$TEST_ROOT/docker-containers" "$TEST_ROOT/docker-volumes" \
        "$TEST_ROOT/gpg-unreadable" "$TEST_ROOT/bin-nodocker" "$TEST_ROOT/apt-sim-remove" "$TEST_ROOT/validate.log" \
        "$TEST_ROOT/signalk-token"
    : > "$TEST_ROOT/apt-candidates"
    printf 'docker-ce 5:29.9.2-1~debian.12~bookworm\ndocker-compose-plugin 5.6.1-1~debian.12~bookworm\n' > "$TEST_ROOT/apt-candidates-repo"
    : > "$TEST_ROOT/installed-pkgs"
    printf 'arm64\n' > "$TEST_ROOT/dpkg-arch"
    printf 'v5.6.1\n' > "$TEST_ROOT/compose-version"
    set_os debian bookworm
    printf 'pub:-:4096:1:8D81803C0EBFCD88:1487788586:::-:::escaESCA::::::23::0:\nfpr:::::::::%s:\nuid:-::::1487792064::B50C6A3598EE2C27B34302761B93B277BF674C93::Docker Release (CE deb) <docker@docker.com>::::::::::0:\nsub:-:4096:1:7EA0A9C3F273FCD8:1487788586:::::s::::::23:\nfpr:::::::::D3306A018370199E527AE7997EA0A9C3F273FCD8:\n' \
        "$DOCKER_FPR" > "$TEST_ROOT/gpg-colons"
    : > "$LOG"
    touch "$TEST_ROOT/docker-installed"
    serve_tarball "$GOOD"
    printf 'FAKE-DOCKER-KEY\n' > "$SERVE/gpg"
    write_config
}

RC=0
run() {  # args... (stdin is never a terminal)
    RC=0
    # SUDO_USER is always unset here (CI runs the test under sudo, which sets it); cases set it via EXTRA_ENV.
    timeout 600 env -u SUDO_USER PATH="${RUN_PATH:-$FAKE_BIN:$PATH}" TEST_ROOT="$TEST_ROOT" LOG="$LOG" VESSELSTACK_ROOT="$APP_ROOT" \
        VESSELSTACK_VERSION="$VER" VESSELSTACK_BOOTSTRAP_DOCTOR_WAIT=0 NO_COLOR=1 \
        VESSELSTACK_OS_RELEASE="$TEST_ROOT/os-release" VESSELSTACK_APT_KEYRING_DIR="$TEST_ROOT/etc-apt/keyrings" \
        VESSELSTACK_APT_SOURCES_DIR="$TEST_ROOT/etc-apt/sources.list.d" VESSELSTACK_APT_SOURCES_FILE="$TEST_ROOT/etc-apt/sources.list" \
        VESSELSTACK_DOCKER_DATA_DIR="$TEST_ROOT/var-lib-docker" \
        VESSELSTACK_SK_TOKEN_DIR="$TEST_ROOT/signalk-token" \
        ${EXTRA_ENV:+"$EXTRA_ENV"} ${EXTRA_ENV2:+"$EXTRA_ENV2"} ${EXTRA_ENV3:+"$EXTRA_ENV3"} \
        bash "$GET" --dir "$RELEASE_BASE" --base-url "https://example.invalid/releases/v$VER" "$@" \
        </dev/null >"$OUT" 2>&1 || RC=$?
}
fail_test() { echo "FAIL: $1" >&2; echo "--- output ---" >&2; cat "$OUT" >&2; echo "--- calls ---" >&2; cat "$LOG" >&2; exit 1; }
# The convenience alias must be translated at parse time, preserving ordering
# with ordinary --set values so the last explicit setting wins.
alias_line=$(grep -n -- "--panel-lan) SETS+=(\"CONTROL_PANEL_HOST=0.0.0.0\")" "$GET" | cut -d: -f1)
set_line=$(grep -n -- "SETS+=(\"\$2\")" "$GET" | head -n1 | cut -d: -f1)
if [ -z "$alias_line" ] || [ -z "$set_line" ]; then fail_test "panel-lan alias parser missing"; fi
[ "$alias_line" -gt "$set_line" ] || fail_test "panel-lan alias parser ordering changed"
expect_rc() { [ "$RC" -eq "$1" ] || fail_test "$2 (exit $RC, wanted $1)"; }
expect_out() { grep -qE -- "$1" "$OUT" || fail_test "output lacks /$1/"; }
# The headless summary reads <VESSELSTACK_ROOT>/config/control-panel.env when it is root-controlled, and
# the saved configuration names the default VESSELSTACK_ROOT=/opt/vesselstack. On a host with a real
# installation there (a test Pi), the panel hint follows that host's CONTROL_PANEL_HOST, so the
# panel hint is only asserted when no such installation exists. A new boat's panel is on the boat network.
expect_panel_hint() {
    if [ -f /opt/vesselstack/config/control-panel.env ]; then
        expect_out "Control Panel \\(administration, port [0-9]+\\):"
    else
        expect_out "$1"
    fi
}
refuse_out() { if grep -qE -- "$1" "$OUT"; then fail_test "output must not contain /$1/"; fi; }
expect_log() { grep -qE -- "$1" "$LOG" || fail_test "calls lack /$1/"; }
refuse_log() { if grep -qE -- "$1" "$LOG"; then fail_test "calls must not contain /$1/"; fi; }
expect_no_wizard_user() { if getent passwd vesselstack-wizard >/dev/null; then fail_test "temporary account vesselstack-wizard was not removed"; fi; }
expect_no_release() { [ ! -e "$RELEASE_BASE/$VER" ] || fail_test "release directory must not exist"; }

# ---- 1. help and refusals --------------------------------------------------
reset_state
run --help
expect_rc 0 "--help"
for option in --version --yes --defaults --set --no-wizard --config --cli --web-wizard --offline --bundle --dir; do expect_out -- "$option"; done
[ ! -e "$RELEASE_BASE" ] || fail_test "--help must not create anything"

# Not root: refuse before touching anything (and --help still works unprivileged).
RC=0
setpriv --reuid=65534 --regid=65534 --clear-groups env PATH="$FAKE_BIN:$PATH" TEST_ROOT="$TEST_ROOT" LOG="$LOG" \
    bash "$GET" --dir "$RELEASE_BASE" --yes </dev/null >"$OUT" 2>&1 || RC=$?
expect_rc 1 "non-root run must be refused"
expect_out "must run as root"
expect_out "sudo bash get-vesselstack.sh"
[ ! -e "$RELEASE_BASE" ] || fail_test "non-root run created files"
RC=0
setpriv --reuid=65534 --regid=65534 --clear-groups bash "$GET" --help </dev/null >"$OUT" 2>&1 || RC=$?
expect_rc 0 "--help as non-root"

run --version not-a-version --yes
expect_rc 1 "bad version"
run --offline --yes
expect_rc 1 "--offline without --bundle"
expect_out "--bundle"
run --no-wizard --yes
expect_rc 1 "--no-wizard without --config"
run --base-url http://insecure.invalid --yes
expect_rc 1 "non-https base url"

# ---- 2. truncated script does nothing -----------------------------------------
reset_state
size=$(stat -c %s "$GET")
for pct in 5 15 25 35 45 55 65 75 85 95; do
    head -c $(( size * pct / 100 )) "$GET" > "$TEST_ROOT/trunc.sh"
    RC=0
    env PATH="$FAKE_BIN:$PATH" TEST_ROOT="$TEST_ROOT" LOG="$LOG" VESSELSTACK_ROOT="$APP_ROOT" \
        bash -s -- --yes --dir "$RELEASE_BASE" --no-wizard --config "$TEST_ROOT/in.env" \
        < "$TEST_ROOT/trunc.sh" >"$OUT" 2>&1 || RC=$?
    [ ! -s "$LOG" ] || fail_test "truncated script (${pct}%) ran something"
    [ ! -e "$RELEASE_BASE" ] || fail_test "truncated script (${pct}%) created files"
done
head -c $(( size - 6 )) "$GET" > "$TEST_ROOT/trunc.sh"
RC=0
env PATH="$FAKE_BIN:$PATH" TEST_ROOT="$TEST_ROOT" LOG="$LOG" bash -s -- --yes --dir "$RELEASE_BASE" \
    < "$TEST_ROOT/trunc.sh" >"$OUT" 2>&1 || RC=$?
[ "$RC" -ne 0 ] || fail_test "script cut inside the final main call must fail"
if ! { [ ! -s "$LOG" ] && [ ! -e "$RELEASE_BASE" ]; }; then fail_test "script cut inside the final main call did something"; fi
[ "$(tail -n1 "$GET")" = 'main "$@"' ] || fail_test "main must be invoked on the last line"

# ---- 3. checksum and archive safety ----------------------------------------
reset_state
serve_tarball "$GOOD" "$(printf '%064d' 0)"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "sha256 mismatch must be refused"
expect_out "CHECKSUM MISMATCH"
expect_no_release
refuse_log "^install "

reset_state
head -c $(( $(stat -c %s "$GOOD") / 2 )) "$GOOD" > "$TEST_ROOT/partial.tar.gz"
serve_tarball "$TEST_ROOT/partial.tar.gz" "$GOOD_SHA"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "truncated tarball download must be refused"
expect_out "CHECKSUM MISMATCH"
expect_no_release
refuse_log "^install "

reset_state
: > "$SERVE/vesselstack-$VER.tar.gz.fail"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "failed download"
expect_out "Download failed"
expect_no_release

reset_state
printf 'not a checksum\n' > "$SERVE/vesselstack-$VER.tar.gz.sha256"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "garbage .sha256"
expect_no_release

reset_state
run --yes --no-wizard --config "$TEST_ROOT/in.env" --sha256 "$(printf '%064d' 1)"
expect_rc 1 "--sha256 pin that does not match"
expect_out "--sha256"
expect_no_release

for kind in traversal absolute prefix symlink hardlink setuid device; do
    reset_state
    evil=$(make_evil "$kind")
    serve_tarball "$evil"
    run --yes --no-wizard --config "$TEST_ROOT/in.env"
    expect_rc 1 "unsafe tarball ($kind) must be refused"
    expect_out "archive refused"
    expect_no_release
    refuse_log "^install "
    if ! { [ ! -e "$TEST_ROOT/releases/escaped.txt" ] && [ ! -e /etc/vs-escaped.txt ]; }; then fail_test "$kind: archive wrote outside the target"; fi
done

# ---- 4. fresh install with an existing config -----------------------------------
reset_state
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "fresh install with --no-wizard --config"
expect_out "checksum verified"
expect_out "sha256 $GOOD_SHA"
refuse_out "sekrit-token-value"
expect_out "BOAT_MMSI +\(not set\)"
# Order: dry run first, then the real install; then doctor and urls.
dry=$(grep -n -- "^install .*--dry-run" "$LOG" | head -n1 | cut -d: -f1)
real=$(grep -n -- "^install .*--start" "$LOG" | head -n1 | cut -d: -f1)
if ! { [ -n "$dry" ] && [ -n "$real" ] && [ "$dry" -lt "$real" ]; }; then fail_test "dry run must precede install"; fi
expect_log "^install --config $RELEASE_BASE/vesselstack.env --dry-run"
expect_log "^install --config $RELEASE_BASE/vesselstack.env --start"
expect_log "^ctl doctor"
# --yes: the fresh-install installer calls must not ask either.
expect_log "^installenv --config $RELEASE_BASE/vesselstack.env --dry-run NONINTERACTIVE=true$"
expect_log "^installenv --config $RELEASE_BASE/vesselstack.env --start NONINTERACTIVE=true$"
expect_log "^ctl urls"
refuse_log "^wizard "
refuse_log "^useradd"
read -r uid mode < <(stat -c '%u %a' "$RELEASE_BASE/vesselstack.env")
if ! { [ "$uid" = 0 ] && [ "$mode" = 600 ]; }; then fail_test "env copy must be root-only 600 (got $uid $mode)"; fi
[ "$(stat -c %u "$RELEASE_BASE/$VER")" = 0 ] || fail_test "release dir not root-owned"
[ -z "$(find "$RELEASE_BASE/$VER" \( ! -uid 0 -o -perm /022 \) -print -quit)" ] || fail_test "release tree is not root-owned and non-writable by others"
[ -x "$RELEASE_BASE/$VER/install.sh" ] || fail_test "install.sh lost its exec bit"
for leftover in "$RELEASE_BASE"/.stage.*; do
    [ ! -e "$leftover" ] || fail_test "staging directory left behind"
done
expect_out "This run changed"
expect_out "unpacked release to"
expect_out "can still use the long tokens"

# Re-running is safe: installed-version now exists, so it reports and stops.
before=$(wc -l < "$LOG")
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "re-run after install"
expect_out "already installed"
[ "$(wc -l < "$LOG")" -eq "$before" ] || fail_test "re-run must not call anything"

# Same tarball again (no installed-version): the verified release is reused.
rm -rf "$APP_ROOT"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "re-run after the marker was removed"
expect_out "reusing"

# A dry-run failure stops before the real install.
reset_state
EXTRA_ENV=FAKE_FAIL_DRY=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 1 "failed dry run"
expect_out "preflight failed"
refuse_log "^install .*--start"

# A working install with pending owner accounts needs setup, not a repair.
reset_state
EXTRA_ENV=FAKE_PENDING_ACCOUNTS=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 0 "pending owner accounts"
expect_out "Installed. One step left."
expect_out "Create your owner accounts: sudo vesselstackctl claim"
refuse_out "Approve VesselStack read access in Signal K within one hour"
refuse_out "doctor reported problems"

# doctor failing is reported, with a non-zero exit but the install kept.
reset_state
EXTRA_ENV=FAKE_CTL_FAIL=doctor run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 3 "unhealthy doctor"
expect_out "doctor reported problems"
expect_log "^install .*--start"

# Unsafe config contents are refused before anything is installed.
reset_state
printf 'BOAT_NAME=%s\n' "\$(touch $TEST_ROOT/pwned)" > "$TEST_ROOT/bad.env"
run --yes --no-wizard --config "$TEST_ROOT/bad.env"
expect_rc 1 "config with command substitution"
[ ! -e "$TEST_ROOT/pwned" ] || fail_test "config content was executed"
refuse_log "^install "

# The shipped example env passes the config linter.
reset_state
cp "$REPO_ROOT/vesselstack.example.env" "$TEST_ROOT/example.env"
run --yes --no-wizard --config "$TEST_ROOT/example.env"
expect_rc 0 "the shipped example env must pass the config linter"

# ---- 5. wizard flow -----------------------------------------------------------
reset_state
run --yes --web-wizard --wizard-port 8123
expect_rc 0 "wizard flow"
expect_out "ssh -L 8123:127.0.0.1:8123"
expect_out "http://127.0.0.1:8123/#token="
# No SUDO_USER: runs as a temporary dedicated account (never the shared nobody) with a minimal
# environment, never as root; the account is created before and removed after the run.
expect_log "^useradd --system --no-create-home --shell /usr/sbin/nologin vesselstack-wizard$"
expect_log "^userdel vesselstack-wizard$"
expect_no_wizard_user
refuse_log "runuser -u nobody"
refuse_out "uid=65534 "
expect_log "^runuser -u vesselstack-wizard -- env -i PATH=[^ ]+ HOME=/[^ ]+ LANG=C.UTF-8 VESSELSTACK_WIZARD_FROM_INSTALLER=1 python3 -I $RELEASE_BASE/$VER/vesselstack-wizard.py --port 8123 --output /[^ ]+/vesselstack.env --exit-after-save"
expect_out "uid=[1-9][0-9]* env=HOME,LANG,PATH,VESSELSTACK_WIZARD_FROM_INSTALLER$"
refuse_out "uid=0 "
wiz=$(grep -n "^runuser" "$LOG" | head -n1 | cut -d: -f1)
dry=$(grep -n -- "^install .*--dry-run" "$LOG" | head -n1 | cut -d: -f1)
[ "$wiz" -lt "$dry" ] || fail_test "wizard must run before install"
[ "$(stat -c '%a %U' "$RELEASE_BASE/vesselstack.env")" = "600 root" ] || fail_test "wizard output must be root-owned mode 600"
if ls -d "$RELEASE_BASE"/.wizard.* >/dev/null 2>&1; then fail_test "wizard directory was not removed"; fi

# SUDO_USER is used when it is a real unprivileged account; a random free port otherwise.
reset_state
EXTRA_ENV=SUDO_USER=daemon run --yes --web-wizard
EXTRA_ENV=
expect_rc 0 "wizard as SUDO_USER"
refuse_log "^useradd .*vesselstack-wizard"
expect_no_wizard_user
expect_log "^runuser -u daemon -- env -i .*--port [0-9]{4,5} "
expect_out "ssh -L ([0-9]{4,5}):127.0.0.1:\\1 "
reset_state
EXTRA_ENV=SUDO_USER=root run --yes --web-wizard
EXTRA_ENV=
expect_log "^runuser -u vesselstack-wizard "
expect_no_wizard_user
# An unknown SUDO_USER also falls back to the dedicated account.
reset_state
EXTRA_ENV=SUDO_USER=no-such-account-xyz run --yes --web-wizard
EXTRA_ENV=
expect_rc 0 "wizard with unknown SUDO_USER"
expect_log "^runuser -u vesselstack-wizard "
expect_no_wizard_user
# A stale account from an interrupted run is replaced by a fresh one and removed again.
reset_state
useradd --system --no-create-home --shell /usr/sbin/nologin vesselstack-wizard
run --yes --web-wizard
expect_rc 0 "wizard with a stale vesselstack-wizard account"
expect_log "^userdel vesselstack-wizard$"
expect_log "^useradd --system --no-create-home .* vesselstack-wizard$"
expect_no_wizard_user

# The wizard closed without saving: nothing is installed.
reset_state
echo nosave > "$TEST_ROOT/wizard-mode"
run --yes --web-wizard
expect_rc 1 "wizard closed without saving"
expect_no_wizard_user
expect_out "before a configuration was saved"
refuse_log "^install "

# Wizard output is copied once without following links, then linted: a symlink, a FIFO,
# an oversized file and injection content are all refused and nothing is installed.
# Output that passes the syntax lint but breaks the wizard's own rules (unknown key, characters,
# enum, boolean) is refused too. The temporary account is removed after every failure.
for mode in symlink fifo big inject unknown badchars enum boolean; do
    reset_state
    echo "$mode" > "$TEST_ROOT/wizard-mode"
    run --yes --web-wizard
    expect_rc 1 "wizard output ($mode) must be refused"
    expect_out "wizard output was refused|saved configuration is invalid"
    expect_log "^userdel vesselstack-wizard$"
    expect_no_wizard_user
    refuse_log "^install "
    [ ! -e "$TEST_ROOT/pwned-wizard" ] || fail_test "wizard output content was executed"
    [ ! -e "$RELEASE_BASE/vesselstack.env" ] || fail_test "refused wizard output must not be installed"
done
rm -f "$TEST_ROOT/wizard-mode"

# ---- 5a. terminal wizard (the default), non-interactive options, headless output ----------------
ANSWERS="$TEST_ROOT/answers"
run_asking() { EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$ANSWERS" run; EXTRA_ENV=; }
blank() { local n=$1; while [ "$n" -gt 0 ]; do printf '\n'; n=$((n - 1)); done; }
SAVED="$RELEASE_BASE/vesselstack.env"
expect_saved() { grep -qxF -- "$1" "$SAVED" || fail_test "saved configuration lacks the line: $1"; }
refuse_saved() { if grep -qF -- "$1" "$SAVED"; then fail_test "saved configuration must not contain: $1"; fi; }
expect_no_web_wizard() {
    refuse_out '#token='; refuse_out 'Open this address'; refuse_out 'ssh -L [0-9]+:127\.0\.0\.1:[0-9]+ .*wizard'
    refuse_out '[Bb]rowser wizard'; refuse_log '^runuser '; refuse_log '^useradd .*vesselstack-wizard'; expect_no_wizard_user
}

# Full walk with the default answer to every question (Enter): confirmation, 18 prompts, review, install.
reset_state
{ printf 'y\n'; blank 25; } > "$ANSWERS"
run_asking
expect_rc 0 "terminal wizard, all defaults"
expect_out "Review \\(secrets are never shown\\)"
expect_out "Boat name \\[My Boat\\]"
expect_out "Enable SocketCAN / NMEA 2000\\? \\[y/N\\]"
expect_out "Advanced settings"
expect_no_web_wizard
[ "$(stat -c '%a %U' "$SAVED")" = "600 root" ] || fail_test "saved configuration must be root-owned mode 600"
expect_saved "BOAT_NAME='My Boat'"
expect_saved "INFLUXDB_PASSWORD=GENERATE"
expect_saved "SOCKETCAN_ENABLE=false"
expect_saved "INFLUXDB_RAW_RETENTION=''"
# The wizard output went through staging, the lint and the root-side --validate, then the install.
grep -qE '/\.stage\.[A-Za-z0-9]+/wizard\.env$' "$TEST_ROOT/validate.log" || fail_test "the staged wizard output was not validated"
expect_log "^install .*--dry-run"
if ls -d "$RELEASE_BASE"/.wizard.* >/dev/null 2>&1; then fail_test "wizard directory was not removed"; fi
# Headless output: plain addresses, token command, tunnel hint; information only.
expect_out "Addresses \\(for information"
expect_out "Grafana \\(history dashboards\\) +http://[^ ]+:43000"
expect_out "Home Assistant +http://[^ ]+:8123"
expect_out "Boat Chat +http://[^ ]+:8765"
expect_out "sudo grep '\\^BOAT_CHAT_ACCESS_TOKEN=' /opt/vesselstack/config/boat-chat.env"
expect_panel_hint "It listens on all interfaces: http://[^ ]+:8780"
expect_out "sudo grep '\\^CONTROL_PANEL_TOKEN=' /opt/vesselstack/config/control-panel.env"
refuse_out 'Open the addresses printed above'

# A walk with edits, invalid input (re-prompt), ?, b (back) and a secret that must never be printed.
reset_state
SECRET=sekrit-token-value-123
{
    printf '%s\n' y 'Bad;Name' 'Sea Wolf' 'Sailing yacht' 2 Europe/Oslo y 12345 123456789 b '' ABCD1 11.5 3.8
    printf '%s\n' 2 http://192.0.2.10:3000                      # Signal K: existing server
    printf '%s\n' y n '' ''                                      # CAN on, no vcan, interface, bitrate
    printf '%s\n' y ''                                           # AIS on, device
    printf '%s\n' false n '' '?' "$SECRET" 1 n n                # Disable HA Bluetooth explicitly, HA history in InfluxDB off, HA url, help, HA token, provider, telegram bot, boat alerts
    printf '%s\n' '' ''                                         # sign-in passphrases: skip both
    printf '%s\n' y '' n 22,8080 -                               # firewall on ...
    printf '%s\n' 14d '' '' n                                    # retention, LAN access, panel access, no advanced
    printf '%s\n' s y                                            # save, install
} > "$ANSWERS"
run_asking
expect_rc 0 "terminal wizard with edits"
expect_out "Use only letters, digits, spaces"
expect_out "An MMSI has exactly 9 digits"
expect_out "A long-lived access token"
expect_out "Home Assistant access token \\(optional\\) \\[not set\\]"
expect_saved "BOAT_NAME='Sea Wolf'"
expect_saved "BOAT_TYPE='Sailing yacht'"
expect_saved "BOAT_UNITS=metric"
expect_saved "BOAT_TIMEZONE=Europe/Oslo"
expect_saved "BOAT_MMSI=123456789"
expect_saved "BOAT_CALLSIGN=ABCD1"
expect_saved "BOAT_LOA_M=11.5"
expect_saved "BOAT_BEAM_M=3.8"
expect_saved "SIGNALK_MODE=existing"
expect_saved "SIGNALK_URL=http://192.0.2.10:3000"
expect_saved "SOCKETCAN_ENABLE=true"
expect_saved "VESSELSTACK_CAN_CREATE_VCAN=false"
expect_saved "AIS_ENABLE=true"
expect_saved "HOMEASSISTANT_BLUETOOTH=false"
expect_saved "HOMEASSISTANT_INFLUXDB=false"
expect_saved "HOME_ASSISTANT_TOKEN=$SECRET"
expect_saved "ALERTS_ENABLE=false"
expect_saved "VESSELSTACK_FIREWALL_ENABLE=true"
expect_saved "VESSELSTACK_FIREWALL_ALLOW_TCP=22,8080"
expect_saved "VESSELSTACK_FIREWALL_ALLOW_UDP=''"
expect_saved "INFLUXDB_RAW_RETENTION=14d"
# Secrets and private identifiers are never printed or logged; the review shows only "set (hidden)".
refuse_out "$SECRET"; refuse_log "$SECRET"
expect_out "Home Assistant access token \\(optional\\) +set \\(hidden\\)"
refuse_out "123456789"
expect_out "MMSI \\(9 digits\\) +set \\(hidden\\)"
expect_no_web_wizard

# Quitting at the review, and input that ends early, install nothing.
reset_state
{ printf 'y\n'; blank 22; printf 'q\n'; } > "$ANSWERS"
run_asking
expect_rc 1 "quit at the review"
expect_out "Quit without saving"
refuse_log "^install "
[ ! -e "$SAVED" ] || fail_test "nothing may be saved after quit"
expect_no_wizard_user
reset_state
{ printf 'y\n'; blank 5; } > "$ANSWERS"
run_asking
expect_rc 1 "answers end early"
expect_out "answers ended"
refuse_log "^install "
[ ! -e "$SAVED" ] || fail_test "nothing may be saved when the input ends"

# Edit a section from the review screen, then save.
reset_state
{ printf 'y\n'; blank 22; printf '%s\n' e 1 'Edited Boat'; blank 5; printf '%s\n' s y; } > "$ANSWERS"
run_asking
expect_rc 0 "edit a section at the review"
expect_saved "BOAT_NAME='Edited Boat'"

# --yes / --defaults: nothing is asked.
reset_state
run --yes
expect_rc 0 "--yes uses the defaults"
expect_out "Configuring without questions"
expect_saved "BOAT_NAME='My Boat'"
expect_no_web_wizard
expect_panel_hint "It listens on all interfaces: http://[^ ]+:8780"
reset_state
run --defaults
expect_rc 0 "--defaults"
expect_out "-> yes \\(default\\)"
expect_saved "SOCKETCAN_ENABLE=false"
expect_no_web_wizard
# ... but never upgrades an installed system or removes Docker conflicts (those default to no).
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
run --defaults
expect_rc 0 "--defaults on an installed system"
expect_out "Nothing was changed on the installed system"
refuse_log "^ctl update"
# --set: valid values, on top of the defaults, a --config and a saved configuration.
reset_state
run --yes --set BOAT_NAME=Foo --set SOCKETCAN_ENABLE=true --set SOCKETCAN_BITRATE=500000
expect_rc 0 "--set on the defaults"
expect_saved "BOAT_NAME=Foo"
expect_saved "SOCKETCAN_ENABLE=true"
expect_saved "SOCKETCAN_BITRATE=500000"
expect_saved "BOAT_TYPE='Motor vessel'"
reset_state
write_config
run --yes --config "$TEST_ROOT/in.env" --set BOAT_NAME=Over
expect_rc 0 "--set on top of --config"
expect_saved "BOAT_NAME=Over"
expect_saved "VESSELSTACK_USER=daemon"
expect_saved "HOME_ASSISTANT_TOKEN=sekrit-token-value"
grep -qE '/\.stage\.[A-Za-z0-9]+/wizard\.env$' "$TEST_ROOT/validate.log" || fail_test "merged output was not validated"
reset_state
run --yes
expect_rc 0 "first run saves a configuration"
rm -rf "$APP_ROOT"; : > "$LOG"
run --yes --set BOAT_NAME=Again
expect_rc 0 "--set on top of the saved configuration"
expect_saved "BOAT_NAME=Again"
[ -f "$SAVED.previous" ] || fail_test "the old saved configuration must be kept as .previous"
grep -q "My Boat" "$SAVED.previous" || fail_test ".previous must hold the old content"
# --set is validated: unknown key, bad value, bad shape; nothing is installed and values are not echoed.
for bad in NOT_A_KEY=1 SIGNALK_MODE=bogus BOAT_MMSI=12 SOCKETCAN_ENABLE=maybe BOAT_NAME= INFLUXDB_RAW_RETENTION=1y VESSELSTACK_FIREWALL_ALLOW_TCP=abc; do
    reset_state
    run --yes --set "$bad"
    expect_rc 1 "--set $bad must be refused"
    expect_out "${bad%%=*}"
    refuse_log "^install "
    [ ! -e "$SAVED" ] || fail_test "--set $bad must not save anything"
done
reset_state
run --yes --set NOT_A_KEY=1
expect_out "Unknown setting NOT_A_KEY"
# shellcheck disable=SC2016  # literal text, no expansion wanted
for bad in lowercase=1 NOEQUALS 'HOME_ASSISTANT_TOKEN=sekr;et' 'BOAT_NAME=$(id)'; do
    reset_state
    run --yes --set "$bad"
    expect_rc 1 "--set $bad (shape) must be refused"
    refuse_out 'sekr;et'; refuse_out '\$\(id\)'
    refuse_log "^apt-get"
    expect_no_release
done
run --yes --set
expect_rc 1 "--set without a value"
# --set cannot change an installed system's configuration.
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
run --yes --set BOAT_NAME=Foo
expect_rc 1 "--set on an upgrade"
expect_out "--set cannot change the configuration of an installed system"
refuse_log "^ctl update"
# A --set secret value never appears in the output.
reset_state
run --yes --set HOME_ASSISTANT_TOKEN=$SECRET
expect_rc 0 "--set of a secret"
expect_saved "HOME_ASSISTANT_TOKEN=$SECRET"
refuse_out "$SECRET"; refuse_log "$SECRET"

# No terminal and no --yes/--defaults/--set/--config: a clear message, nothing changed, no hang.
reset_state
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS=/nonexistent/answers run
EXTRA_ENV=
expect_rc 1 "no terminal and no options"
expect_out "No terminal is available"
for option in -- --yes --defaults --set --config "ssh -t"; do expect_out -- "$option"; done
refuse_log "^apt-get|^docker "
expect_no_release
reset_state
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS=/nonexistent/answers run --set BOAT_NAME=Foo
EXTRA_ENV=
expect_rc 1 "--set alone still needs confirmations"
expect_out "No terminal is available"

# Option conflicts.
reset_state
run --yes --web-wizard --set BOAT_NAME=Foo
expect_rc 1 "--web-wizard with --set"
run --yes --web-wizard --defaults
expect_rc 1 "--web-wizard with --defaults"
run --yes --web-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "--web-wizard with --config"
run --yes --wizard-port 8123
expect_rc 1 "--wizard-port without --web-wizard"
expect_out "add --web-wizard"
run --yes --cli --set BOAT_NAME=Foo
expect_rc 0 "--cli is accepted"
run --yes --terminal
expect_rc 0 "--terminal is accepted"

# The browser wizard still works behind --web-wizard (also asked from a terminal: prints its address).
reset_state
run --yes --web-wizard
expect_rc 0 "--web-wizard"
expect_out "http://127.0.0.1:[0-9]+/#token="
expect_log "^runuser -u vesselstack-wizard "
# A release that predates the terminal wizard cannot be used for it.
reset_state
cp "$SRC/vesselstack-wizard.py" "$TEST_ROOT/wizard.keep"
# (the fixture's wizard is the stub: simulate an old one by hiding --cli from its help)
sed -i 's/"--help" in args or "--cli" in args/"--cli" in args/' "$SRC/vesselstack-wizard.py"
tar -C "$TEST_ROOT/src" -czf "$TEST_ROOT/old.tar.gz" "vesselstack-$VER"
serve_tarball "$TEST_ROOT/old.tar.gz"
run --yes
expect_rc 1 "release without the terminal wizard"
expect_out "older than the terminal wizard"
cp "$TEST_ROOT/wizard.keep" "$SRC/vesselstack-wizard.py"

# A tampered terminal-wizard output is refused by the staged validation, like web output.
reset_state
echo cli-tamper > "$TEST_ROOT/wizard-mode"
run --yes
expect_rc 1 "tampered terminal wizard output"
expect_out "saved configuration is invalid|wizard output was refused"
refuse_log "^install "
[ ! -e "$SAVED" ] || fail_test "refused output must not be installed"
rm -f "$TEST_ROOT/wizard-mode"

# ---- 5b. --config is staged once (no re-read of the user-controlled file) -------
reset_state
mkdir -p "$TEST_ROOT/cfg"
cp "$TEST_ROOT/in.env" "$TEST_ROOT/cfg/real.env"
ln -s real.env "$TEST_ROOT/cfg/link.env"
run --yes --no-wizard --config "$TEST_ROOT/cfg/link.env"
expect_rc 1 "--config symlink must be refused"
expect_out "refused"
refuse_log "^install "
mkfifo "$TEST_ROOT/cfg/fifo.env"
run --yes --no-wizard --config "$TEST_ROOT/cfg/fifo.env"
expect_rc 1 "--config FIFO must be refused (and must not hang)"
run --yes --no-wizard --config "$TEST_ROOT/cfg"
expect_rc 1 "--config directory must be refused"
run --yes --no-wizard --config "$TEST_ROOT/cfg/missing.env"
expect_rc 1 "--config missing file must be refused"
{ cat "$TEST_ROOT/in.env"; printf '# %070000d\n' 0; } > "$TEST_ROOT/cfg/big.env"
run --yes --no-wizard --config "$TEST_ROOT/cfg/big.env"
expect_rc 1 "oversized --config must be refused"
expect_out "larger than"
printf 'BOAT_NAME=%s\n' "\$(touch $TEST_ROOT/pwned-config)" > "$TEST_ROOT/cfg/inject.env"
run --yes --no-wizard --config "$TEST_ROOT/cfg/inject.env"
expect_rc 1 "--config injection must be refused"
[ ! -e "$TEST_ROOT/pwned-config" ] || fail_test "config content was executed"
refuse_log "^install "
# --config gets the same strict validation as the wizard output.
for bad in 'NOT_A_SETTING=x' "BOAT_CALLSIGN='a;b'" 'SIGNALK_MODE=surprise' 'AIS_ENABLE=yes' 'BOAT_NAME=two words'; do
    reset_state
    { cat "$TEST_ROOT/in.env"; printf '%s\n' "$bad"; } > "$TEST_ROOT/cfg/strict.env"
    run --yes --no-wizard --config "$TEST_ROOT/cfg/strict.env"
    expect_rc 1 "--config with '$bad' must be refused"
    expect_out "configuration file was refused"
    refuse_log "^install "
    [ ! -e "$RELEASE_BASE/vesselstack.env" ] || fail_test "refused --config must not be installed"
done
# A file swapped for a symlink after the check cannot matter: only the staged copy is used.
# The installed file is a root-owned copy, identical to the original content.
reset_state
run --yes --no-wizard --config "$TEST_ROOT/cfg/real.env"
expect_rc 0 "regular --config"
[ "$(stat -c '%a %U' "$RELEASE_BASE/vesselstack.env")" = "600 root" ] || fail_test "installed config must be root-owned 600"
cmp -s "$TEST_ROOT/cfg/real.env" "$RELEASE_BASE/vesselstack.env" || fail_test "installed config differs from staged input"
# shellcheck disable=SC2016  # literal text search, no expansion wanted
if grep -n 'install -m 0600 -o root -g root "\$CONFIG_ARG"\|lint "\$CONFIG_ARG"' "$GET"; then fail_test "script must not lint or install the original --config path"; fi
if ls -d "$RELEASE_BASE"/.stage.* >/dev/null 2>&1; then fail_test "staging directory was not removed"; fi

# A saved configuration from an earlier run is reused (default answer r).
reset_state
run --yes
expect_rc 0 "first wizard run"
rm -rf "$APP_ROOT"; : > "$LOG"
run --yes
expect_rc 0 "second run reuses the saved config"
expect_out "reusing the saved configuration"
refuse_log "^wizard "
# The reused saved config goes through the same strict validation as new input.
reset_state
run --yes
expect_rc 0 "run that saves a config"
rm -rf "$APP_ROOT"; : > "$LOG"
printf 'SOME_UNKNOWN_KEY=1\n' >> "$RELEASE_BASE/vesselstack.env"
run --yes
expect_rc 1 "reused config with an unknown key"
refuse_log "^install "

# ---- 6. prerequisites ------------------------------------------------------------
reset_state
printf 'rsync\njq\n' > "$TEST_ROOT/missing-pkgs"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "missing apt packages"
expect_log "^apt-get update"
expect_log "^apt-get install -y --no-install-recommends (.* )?jq rsync"
expect_out "installed Debian packages"

# Docker. The default fake docker binary counts as "Docker already installed". To simulate
# a machine without Docker the script runs under a PATH made only of the stubs (minus docker)
# and symlinks to every host tool except docker*, because CI runners ship a real docker in
# /usr/bin that hiding the stub would expose. (The apt-get stub puts the docker stub on that
# PATH when docker-ce is "installed".)
docker_absent() {
    local nodocker="$TEST_ROOT/bin-nodocker" dir tool name
    rm -rf -- "$nodocker"
    install -d "$nodocker"
    for tool in "$FAKE_BIN"/*; do
        name=${tool##*/}
        [ "$name" = docker ] || ln -s "$tool" "$nodocker/$name"
    done
    for dir in /usr/local/sbin /usr/local/bin /usr/sbin /usr/bin /sbin /bin; do
        [ -d "$dir" ] || continue
        for tool in "$dir"/*; do
            name=${tool##*/}
            case "$name" in docker|docker-*) continue ;; esac
            if ! { [ -x "$tool" ] && [ ! -d "$tool" ] && [ ! -e "$nodocker/$name" ]; }; then continue; fi
            ln -s "$tool" "$nodocker/$name"
        done
    done
    ! PATH="$nodocker" command -v docker >/dev/null 2>&1 || fail_test "docker is still on the isolated PATH"
    RUN_PATH=$nodocker
    rm -f "$TEST_ROOT/docker-installed"
}
docker_restore() { RUN_PATH=; }
KEYFILE="$TEST_ROOT/etc-apt/keyrings/docker.asc"
SRCFILE="$TEST_ROOT/etc-apt/sources.list.d/docker.sources"
# line_of REGEX: first line number in the calls log.
line_of() { grep -nE -- "$1" "$LOG" | head -n 1 | cut -d: -f1; }
expect_before() {  # REGEX1 REGEX2: the first call happens before the second
    local a b
    a=$(line_of "$1"); b=$(line_of "$2")
    { [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]; } || fail_test "/$1/ must come before /$2/ in the calls"
}
expect_sources() {  # URI SUITE ARCH
    [ -f "$SRCFILE" ] || fail_test "no $SRCFILE"
    grep -qxF "URIs: $1" "$SRCFILE" || fail_test "sources: wrong URIs ($(grep URIs "$SRCFILE"))"
    grep -qxF "Suites: $2" "$SRCFILE" || fail_test "sources: wrong Suites"
    grep -qxF "Architectures: $3" "$SRCFILE" || fail_test "sources: wrong Architectures"
    grep -qxF "Components: stable" "$SRCFILE" || fail_test "sources: wrong Components"
    grep -qxF "Signed-By: $KEYFILE" "$SRCFILE" || fail_test "sources: wrong Signed-By"
    cmp -s "$KEYFILE" "$SERVE/gpg" || fail_test "installed key differs from the verified download"
}
expect_untouched_apt() {
    [ ! -e "$KEYFILE" ] || fail_test "key must not be installed"
    [ ! -e "$SRCFILE" ] || fail_test "repository entry must not be written"
}
refuse_group_change() { refuse_log "^(usermod|gpasswd|adduser|groupadd) "; }

# --defaults and --yes with Docker missing: the consent and the final confirmation need no terminal.
# --defaults installs Docker (its question defaults to yes) without a prompt ...
reset_state
docker_absent
run --defaults
docker_restore
expect_rc 0 "--defaults installs Docker"
expect_log "^apt-get install -y docker-ce "
# ... and never removes conflicting packages (that question defaults to no).
reset_state
docker_absent
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
run --defaults
docker_restore
expect_rc 1 "--defaults does not remove conflicting packages"
refuse_log "^apt-get (install|remove)"

# --yes under the Docker consent and the final confirmation (also covered with --config above).
reset_state
docker_absent
run --yes --set BOAT_NAME=Foo
docker_restore
expect_rc 0 "--yes with Docker missing"
expect_log "^apt-get install -y docker-ce "
expect_log "^install --config $RELEASE_BASE/vesselstack.env --start"

# Without --yes and without a terminal the Docker question cannot be answered.
reset_state
docker_absent
printf 'y\n' > "$TEST_ROOT/answers"   # "Continue?" only
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 1 "no terminal and no --yes"
expect_out "no terminal|No answer"
refuse_log "^apt-get (install|remove)"
expect_untouched_apt

# Declining the Docker installation changes nothing.
reset_state
docker_absent
printf 'y\nn\n' > "$TEST_ROOT/answers"   # Continue? yes, install Docker? no
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 1 "declining the Docker install"
expect_out "Docker is required"
refuse_log "^apt-get (install|remove)"
expect_untouched_apt
[ ! -e "$TEST_ROOT/curl.log" ] || ! grep -q 'download.docker.com' "$TEST_ROOT/curl.log" || fail_test "nothing may be downloaded before the answer"
expect_no_release

# Fresh Raspberry Pi OS bookworm (arm64): official repository, verified key, full package set.
reset_state
docker_absent
touch "$TEST_ROOT/docker-inactive"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "fresh bookworm arm64"
expect_sources "https://download.docker.com/linux/debian" bookworm arm64
expect_log "^apt-get update"
expect_log "^apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin$"
expect_before "^apt-get update" "^apt-get install -y docker-ce"
expect_log "^gpg .*--show-keys --with-colons"
expect_log "^systemctl enable --now docker"
expect_before "^apt-get install -y docker-ce" "^systemctl enable --now docker"
expect_log "^docker --version"
expect_log "^docker compose version"
expect_log "^docker info"
expect_before "^systemctl enable --now docker" "^docker info"
expect_out "signing key verified"
expect_out "Docker Compose version v5.6.1"
refuse_log "docker\.io|docker-compose-v2|apt-get remove"
refuse_log "^apt-get install .*--no-install-recommends .*docker"
refuse_group_change
grep -qE -- "--proto '?=https'? .*https://download.docker.com/linux/debian/gpg" "$TEST_ROOT/curl.log" || fail_test "key must be fetched over https only"
grep -qE -- "--tlsv1.2" "$TEST_ROOT/curl.log" || fail_test "key download must require TLS 1.2"
[ ! -e "$TEST_ROOT/etc-apt/keyrings/.docker-key-verify" ] || fail_test "temporary key directory was not removed"
expect_out "No docker group change"
# Re-running when everything is in place is a no-op.
: > "$LOG"
rm -rf -- "$APP_ROOT" "$RELEASE_BASE"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "re-run after the install"
expect_out "Docker and Docker Compose v2 are installed"
refuse_log "^apt-get"

# Raspberry Pi OS / Debian 13 (trixie).
reset_state
docker_absent
set_os debian trixie
printf 'docker-ce 5:29.9.2-1~debian.13~trixie\ndocker-compose-plugin 2.40.3-1~debian.13~trixie\n' > "$TEST_ROOT/apt-candidates-repo"
printf 'v2.40.3\n' > "$TEST_ROOT/compose-version"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "trixie"
expect_sources "https://download.docker.com/linux/debian" trixie arm64
expect_out "Docker Compose version v2.40.3"

# Debian amd64.
reset_state
docker_absent
printf 'amd64\n' > "$TEST_ROOT/dpkg-arch"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "amd64"
expect_sources "https://download.docker.com/linux/debian" bookworm amd64

# Ubuntu uses Docker's ubuntu repository (and UBUNTU_CODENAME for derivatives).
reset_state
docker_absent
set_os ubuntu noble
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "ubuntu"
expect_sources "https://download.docker.com/linux/ubuntu" noble arm64
reset_state
docker_absent
set_os linuxmint wilma 'ID_LIKE="ubuntu debian"' 'UBUNTU_CODENAME=noble'
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "ubuntu derivative"
expect_sources "https://download.docker.com/linux/ubuntu" noble arm64

# A key that does not match the pinned fingerprint is refused before anything is written.
reset_state
docker_absent
sed -i 's/9DC858229FC7DD38854AE2D88D81803C0EBFCD88/0000000000000000000000000000000000000000/' "$TEST_ROOT/gpg-colons"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "fingerprint mismatch"
expect_out "Refusing to trust the downloaded Docker key"
expect_out "expected: $DOCKER_FPR"
expect_out "Nothing was changed"
refuse_log "^apt-get (install|remove|update)"
expect_untouched_apt
expect_no_release
# A file holding Docker's key plus a second key is refused too (apt trusts every key in Signed-By).
reset_state
docker_absent
printf 'pub:-:4096:1:AAAAAAAAAAAAAAAA:1487788586:::-:::escaESCA::::::23::0:\nfpr:::::::::AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA:\n' >> "$TEST_ROOT/gpg-colons"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "two keys in the file"
expect_out "2 key\\(s\\)"
refuse_log "^apt-get (install|remove|update)"
expect_untouched_apt
# Docker's key listed second (an attacker's key first) is refused as well.
reset_state
docker_absent
printf 'pub:-:4096:1:AAAAAAAAAAAAAAAA:1487788586:::-:::escaESCA::::::23::0:\nfpr:::::::::AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA:\n%s\n' "$(cat "$TEST_ROOT/gpg-colons")" > "$TEST_ROOT/gpg-colons.new"
mv "$TEST_ROOT/gpg-colons.new" "$TEST_ROOT/gpg-colons"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "attacker key first"
expect_untouched_apt
# Download and gpg failures stop cleanly.
reset_state
docker_absent
touch "$SERVE/gpg.fail"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "key download fails"
expect_out "Could not download Docker's package signing key"
expect_out "Failing command: curl"
expect_untouched_apt
reset_state
docker_absent
touch "$TEST_ROOT/gpg-unreadable"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "gpg cannot read the key"
expect_out "gpg could not read"
expect_untouched_apt

# 32-bit Raspberry Pi OS (armhf, even on a 64-bit kernel) is refused with reflash advice.
reset_state
docker_absent
printf 'armhf\n' > "$TEST_ROOT/dpkg-arch"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "armhf"
expect_out "32-bit Raspberry Pi OS"
expect_out "Raspberry Pi OS \\(64-bit\\)"
expect_out "Raspberry Pi Imager"
expect_out "Nothing was changed"
refuse_log "^apt-get (install|remove|update)"
expect_untouched_apt
[ ! -e "$TEST_ROOT/curl.log" ] || ! grep -q 'download.docker.com' "$TEST_ROOT/curl.log" || fail_test "no download for unsupported systems"
expect_no_release
# Other architectures and other distributions get a clear message too.
reset_state
docker_absent
printf 'riscv64\n' > "$TEST_ROOT/dpkg-arch"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "unsupported architecture"
expect_out "supports 64-bit ARM \\(arm64\\) and x86-64 \\(amd64\\)"
reset_state
docker_absent
set_os kali kali-rolling 'ID_LIKE=debian'
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "unsupported Debian derivative"
expect_out "supports Debian, Raspberry Pi OS \\(64-bit\\) and Ubuntu"
refuse_log "^apt-get (install|remove|update)"

# Conflicting unofficial packages: declined, accepted interactively, accepted with --yes.
reset_state
docker_absent
printf 'docker.io\ncontainerd\nrunc\n' > "$TEST_ROOT/installed-pkgs"
printf 'y\ny\nn\n' > "$TEST_ROOT/answers"   # Continue, install Docker, then the last question: no
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 1 "declining the removal of conflicting packages"
expect_out "must be removed first: docker.io containerd runc"
expect_out "Nothing was changed"
refuse_log "^apt-get (install|remove)"
expect_untouched_apt
reset_state
docker_absent
printf 'docker.io\ncontainerd\n' > "$TEST_ROOT/installed-pkgs"
printf 'y\ny\ny\ny\ny\ny\n' > "$TEST_ROOT/answers"   # Continue, install Docker, remove packages, then yes to everything after
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 0 "accepting the removal"
expect_log "^apt-get remove -y docker.io containerd$"
refuse_log "^apt-get purge|autoremove"
expect_log "^apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin$"
expect_before "^apt-get update" "^apt-get remove"
expect_before "^apt-get remove" "^apt-get install -y docker-ce"
expect_sources "https://download.docker.com/linux/debian" bookworm arm64
reset_state
docker_absent
printf 'docker.io\ndocker-compose\npodman-docker\n' > "$TEST_ROOT/installed-pkgs"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "--yes removes conflicting packages"
expect_log "^apt-get remove -y docker.io docker-compose podman-docker$"
expect_log "^apt-get install -y docker-ce"
# Packages that apt would remove as a side effect are named in the question and the output.
reset_state
docker_absent
printf 'runc\n' > "$TEST_ROOT/installed-pkgs"
printf 'Remv runc [1.1.5]\nRemv podman [4.3.1]\n' > "$TEST_ROOT/apt-sim-remove"
printf 'y\ny\nn\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 1 "declining the removal of dependents"
expect_out "apt would also remove packages that depend on them: podman"
expect_out "Remove runc \\(and, because they depend on them: podman\\)"
refuse_log "^apt-get (install|remove) "
expect_log "^apt-get -s remove runc$"
printf 'y\ny\ny\ny\ny\ny\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 0 "accepting the removal with dependents"
expect_log "^apt-get remove -y runc$"
expect_out "removed conflicting packages: runc \\(and dependents: podman\\)"
# The repository does not offer docker-ce: nothing is removed.
reset_state
docker_absent
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
: > "$TEST_ROOT/apt-candidates-repo"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "repository without docker-ce"
expect_out "does not offer docker-ce"
refuse_log "^apt-get (remove|install -y docker)"
# Conflicts while a daemon holds containers: --yes is not enough ...
reset_state
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
rm -f "$TEST_ROOT/docker-installed"   # Compose is missing
touch "$TEST_ROOT/docker-containers"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "containers present with --yes"
expect_out "already holds 1 container\\(s\\)"
expect_out "--yes is not enough"
refuse_log "^apt-get (install|remove|update)"
expect_untouched_apt
# ... and the same for volumes only.
reset_state
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
rm -f "$TEST_ROOT/docker-installed"   # Compose is missing
touch "$TEST_ROOT/docker-volumes"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "volumes present with --yes"
refuse_log "^apt-get (install|remove|update)"
# ... but an explicit interactive confirmation proceeds (default answer is no).
reset_state
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
rm -f "$TEST_ROOT/docker-installed"   # Compose is missing
touch "$TEST_ROOT/docker-containers"
printf 'y\ny\nn\n' > "$TEST_ROOT/answers"   # Continue, install Docker, then the last question: no
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 1 "declining with containers present"
refuse_log "^apt-get (install|remove)"
reset_state
printf 'docker.io\n' > "$TEST_ROOT/installed-pkgs"
rm -f "$TEST_ROOT/docker-installed"   # Compose is missing
touch "$TEST_ROOT/docker-containers"
printf 'y\ny\ny\ny\ny\ny\n' > "$TEST_ROOT/answers"   # Continue, install Docker, remove packages, then yes to everything after
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 0 "confirming with containers present"
expect_log "^apt-get remove -y docker.io$"
# A stray Compose v1 package alone is not an engine conflict, so --yes may remove it.
reset_state
printf 'docker-compose\n' > "$TEST_ROOT/installed-pkgs"
rm -f "$TEST_ROOT/docker-installed"
touch "$TEST_ROOT/docker-containers"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "docker-compose v1 removed, plugin installed"
expect_log "^apt-get remove -y docker-compose$"
expect_log "^apt-get install -y docker-compose-plugin$"
refuse_log "^apt-get install -y docker-ce"

# Docker present, Compose plugin missing: only the plugin is installed (candidate already known).
reset_state
rm -f "$TEST_ROOT/docker-installed"
printf 'docker-compose-plugin 5.6.1-1~debian.12~bookworm\n' > "$TEST_ROOT/apt-candidates"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "plugin only"
expect_log "^apt-get install -y docker-compose-plugin$"
refuse_log "docker-ce|docker\.io|apt-get remove"
expect_untouched_apt
refuse_group_change
# ... and the repository is set up first when apt has no candidate for the plugin.
reset_state
rm -f "$TEST_ROOT/docker-installed"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "plugin only after repository setup"
expect_sources "https://download.docker.com/linux/debian" bookworm arm64
expect_before "^apt-get update" "^apt-get install -y docker-compose-plugin"
refuse_log "^apt-get install -y docker-ce|docker\.io"
# Plugin missing and Docker's repository lacks it too: stop with instructions.
reset_state
rm -f "$TEST_ROOT/docker-installed"
: > "$TEST_ROOT/apt-candidates-repo"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "no plugin candidate"
expect_out "does not offer docker-compose-plugin"
refuse_log "^apt-get install -y docker"

# Already satisfied: nothing is installed, downloaded or removed.
reset_state
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "docker already satisfied"
expect_out "Docker and Docker Compose v2 are installed"
refuse_log "^apt-get (install|remove)"
refuse_log "^gpg"
expect_untouched_apt
[ ! -e "$TEST_ROOT/curl.log" ] || ! grep -q 'download.docker.com' "$TEST_ROOT/curl.log" || fail_test "no download when Docker is satisfied"
# ... and a stopped service is only started.
reset_state
touch "$TEST_ROOT/docker-inactive"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "docker installed but stopped"
expect_log "^systemctl enable --now docker"
refuse_log "^apt-get (install|remove)"

# apt-get update fails after the repository was added: say what was left behind.
reset_state
docker_absent
touch "$TEST_ROOT/apt-update-fail"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "apt-get update failure"
expect_out "apt-get update failed after adding Docker's repository"
expect_out "Failing command: apt-get update"
expect_out "To undo: sudo rm "
expect_out "$SRCFILE"
refuse_log "^apt-get (install|remove)"
expect_no_release
# apt-get install fails: command and state are reported.
reset_state
docker_absent
touch "$TEST_ROOT/apt-install-fail"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "apt-get install failure"
expect_out "Failing command: apt-get install -y docker-ce"
expect_out "Re-run this installer"
# Compose older than v2 is rejected after the install.
reset_state
docker_absent
printf 'v1.29.2\n' > "$TEST_ROOT/compose-version"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "Compose v1 after install"
expect_out "needs Compose v2 or newer"

# A leftover docker.list (the old manual instructions) is set aside, with consent.
reset_state
docker_absent
install -d "$TEST_ROOT/etc-apt/sources.list.d"
printf 'deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable\n' > "$TEST_ROOT/etc-apt/sources.list.d/docker.list"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 0 "leftover docker.list"
[ ! -e "$TEST_ROOT/etc-apt/sources.list.d/docker.list" ] || fail_test "docker.list must be set aside"
[ -f "$TEST_ROOT/etc-apt/sources.list.d/docker.list.vesselstack-saved" ] || fail_test "docker.list must be kept under the new name"
expect_sources "https://download.docker.com/linux/debian" bookworm arm64
reset_state
docker_absent
install -d "$TEST_ROOT/etc-apt/sources.list.d"
printf 'deb https://download.docker.com/linux/debian bookworm stable\n' > "$TEST_ROOT/etc-apt/sources.list.d/docker.list"
printf 'y\ny\nn\n' > "$TEST_ROOT/answers"   # Continue, install Docker, then the last question: no
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
docker_restore
expect_rc 1 "declining to set aside docker.list"
[ -f "$TEST_ROOT/etc-apt/sources.list.d/docker.list" ] || fail_test "docker.list must stay"
refuse_log "^apt-get (install|remove|update)"
expect_untouched_apt

# Offline mode cannot install Docker.
reset_state
docker_absent
install -d -m 0755 "$TEST_ROOT/bundle/wheelhouse"
install -d "$TEST_ROOT/carry"
cp "$GOOD" "$TEST_ROOT/carry/vesselstack-$VER.tar.gz"
printf '%s  vesselstack-%s.tar.gz\n' "$GOOD_SHA" "$VER" > "$TEST_ROOT/carry/vesselstack-$VER.tar.gz.sha256"
run --yes --offline --bundle "$TEST_ROOT/bundle" --tarball "$TEST_ROOT/carry/vesselstack-$VER.tar.gz" --no-wizard --config "$TEST_ROOT/in.env"
docker_restore
expect_rc 1 "offline without Docker"
expect_out "cannot be installed automatically"
refuse_log "^apt-get"
[ ! -e "$TEST_ROOT/curl.log" ] || fail_test "offline mode must not use curl"
rm -rf "$TEST_ROOT/bundle" "$TEST_ROOT/carry"

# Package lists are refreshed when a base package is missing.
reset_state
printf 'rsync\n' > "$TEST_ROOT/missing-pkgs"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_log "^apt-get update"

# ---- 7. service account -----------------------------------------------------------
reset_state
write_config vstestboat
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "missing service account"
expect_log "^useradd --system --create-home --shell /usr/sbin/nologin vstestboat"
useradd_line=$(grep -n "^useradd" "$LOG" | cut -d: -f1)
dry=$(grep -n -- "--dry-run" "$LOG" | head -n1 | cut -d: -f1)
[ "$useradd_line" -lt "$dry" ] || fail_test "the account must exist before the installer preflight"
reset_state
write_config root
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "root as service account"
refuse_log "^install "

# ---- 8. existing installation / upgrade -------------------------------------------------
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
run --yes
expect_rc 0 "upgrade with --yes"
expect_out "UPGRADE"
expect_log "^ctl update $RELEASE_BASE/$VER WHEELHOUSE= OFFLINE=$"
refuse_log "^wizard "
refuse_log "^install "
expect_out "backup made first"

reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
run --yes --panel-lan
expect_rc 1 "panel-lan refuses upgrade settings"
expect_out "--set cannot change the configuration of an installed system"

reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
printf 'y\nn\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 0 "declined upgrade"
expect_out "Nothing was changed on the installed system"
expect_out "vesselstackctl update"
refuse_log "^ctl update"

reset_state
install -d "$APP_ROOT/config"
echo 1.4.1 > "$APP_ROOT/config/installed-version"
run --yes
expect_rc 0 "renumbered 1.x install (older than $VER) is an upgrade"
expect_out "renumbered"
expect_log "^ctl update $RELEASE_BASE/$VER WHEELHOUSE= OFFLINE=$"

# 1.9.9 is the same release as 0.9.9 under the new numbering: still goes through update.
reset_state
install -d "$APP_ROOT/config"
echo 1.9.9 > "$APP_ROOT/config/installed-version"
run --yes
expect_rc 0 "renumbered 1.x install (same release as $VER)"
expect_out "renumbered"
expect_log "^ctl update $RELEASE_BASE/$VER WHEELHOUSE= OFFLINE=$"

reset_state
install -d "$APP_ROOT/config"
echo 99.0.0 > "$APP_ROOT/config/installed-version"
run --yes
expect_rc 1 "downgrade"
expect_out "Downgrades are not supported"
expect_no_release

# ---- 8b. an unfinished install is continued; a custom install root is found --------------
write_marker() {  # VERSION FROM [BACKUP]
    install -d "$APP_ROOT/config"
    printf 'version=%s\nfrom=%s\nstarted=2026-11-14T10:00:00Z\nstart=1\nsource=/x\nbackup=%s\n' "$1" "$2" "${3:-}" \
        > "$APP_ROOT/config/install-in-progress"
}
count_starts() { grep -c -- '^install .*--start' "$LOG" || true; }

# (1) A fresh install whose start phase fails stops part-way and says how to continue.
reset_state
EXTRA_ENV=FAKE_FAIL_START=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 1 "start phase fails on a fresh install"
expect_out "stopped part-way"
expect_out "Your settings are saved"
expect_out "get-vesselstack.sh --version $VER"
[ -f "$APP_ROOT/config/install-in-progress" ] || fail_test "fixture should have left the marker"

# (2) Rerun: not "nothing to do"; the installed configuration, a dry run, then --start; no wizard, no backup.
: > "$LOG"
run --yes
expect_rc 0 "rerun continues the unfinished install"
refuse_out "nothing to do"
expect_out "did not finish"
expect_out "continuing: the installed configuration"
expect_out "finished the interrupted installation of VesselStack $VER"
expect_log "^install --config $APP_ROOT/config/vesselstack.env --dry-run"
expect_log "^install --config $APP_ROOT/config/vesselstack.env --start"
expect_log "^installenv --config $APP_ROOT/config/vesselstack.env --start NONINTERACTIVE=true$"
refuse_log "^wizard "
refuse_log "^ctl update"
refuse_log "backup"
[ ! -e "$APP_ROOT/config/install-in-progress" ] || fail_test "marker should be gone after the continued install"
: > "$LOG"
run --yes
expect_rc 0 "further rerun after the continued install"
expect_out "nothing to do"
[ ! -s "$LOG" ] || fail_test "a finished install must not call anything"

# --set and --config on a continuation: --set is refused, --config is ignored.
reset_state
EXTRA_ENV=FAKE_FAIL_START=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
run --yes --set BOAT_NAME=Foo
expect_rc 1 "--set on a continuation"
expect_out "--set cannot change the configuration of an installed system"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "--config on a continuation is ignored"
expect_out "is ignored"
expect_out "finished the interrupted installation"

# A marker whose version cannot be read counts only when installed-version is the requested one.
reset_state
EXTRA_ENV=FAKE_FAIL_START=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
printf 'garbage\n' > "$APP_ROOT/config/install-in-progress"
run --yes
expect_rc 0 "unreadable marker next to the requested installed-version"
expect_out "could not be read"
expect_out "finished the interrupted installation"
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
printf 'garbage\n' > "$APP_ROOT/config/install-in-progress"
run --yes
expect_rc 0 "unreadable marker next to an older installed-version is an ordinary upgrade"
expect_out "could not be read"
expect_out "UPGRADE"
expect_log "^ctl update "

# A first install that died before its configuration was saved starts again from the beginning.
reset_state
write_marker "$VER" none
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "marker without a saved configuration"
expect_out "starts the installation again from the beginning"
expect_log "^install --config $RELEASE_BASE/vesselstack.env --start"

# (3) Declining the continuation changes nothing and says how to continue later.
reset_state
EXTRA_ENV=FAKE_FAIL_START=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
starts=$(count_starts)
printf 'y\nn\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 0 "declined continuation"
expect_out "Continue the unfinished installation now"
expect_out "Nothing was changed. To continue later"
expect_out "--version $VER"
[ "$(count_starts)" = "$starts" ] || fail_test "a declined continuation must not start anything"
[ -f "$APP_ROOT/config/install-in-progress" ] || fail_test "a declined continuation must keep the marker"

# (4) A marker for an older version, with a newer version requested: the ordinary upgrade replaces it.
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
write_marker 0.0.5 0.0.1
run --yes
expect_rc 0 "upgrade over an older unfinished install"
expect_out "An unfinished installation of 0.0.5 was found; it will be replaced by this upgrade to $VER"
expect_log "^ctl update $RELEASE_BASE/$VER WHEELHOUSE= OFFLINE=$"

# (5) A marker for a newer version than the requested one is refused, with the way back.
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
write_marker 99.0.0 0.0.1 /var/backups/x/vesselstack-0.0.1.tar.gz
run --yes
expect_rc 1 "older version requested than the unfinished one"
expect_out "update to 99.0.0 did not finish, so this computer is between versions"
expect_out "Finish it: .*--version 99.0.0"
expect_out "Or go back: sudo vesselstackctl restore /var/backups/x/vesselstack-0.0.1.tar.gz --yes"
expect_no_release
write_marker 99.0.0 0.0.1
run --yes
expect_rc 1 "older version requested, no backup recorded"
expect_out "Or go back: restore the newest vesselstack-\*.tar.gz in your backup folder \(default /var/backups/vesselstack\)"
expect_out "vesselstackctl restore FILE --yes"
expect_no_release

# (6) A failed update names the backup recorded in the marker; without a marker it changed nothing.
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
EXTRA_ENV=FAKE_CTL_FAIL=update EXTRA_ENV2=FAKE_CTL_WRITE_MARKER=/abs/x.tar.gz run --yes
EXTRA_ENV=; EXTRA_ENV2=
expect_rc 1 "failed update with a recorded backup"
expect_out "The update to $VER did not finish"
expect_out "Try again .*--version $VER"
expect_out "Or go back to 0.0.1: sudo vesselstackctl restore /abs/x.tar.gz --yes"
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
EXTRA_ENV=FAKE_CTL_FAIL=update run --yes
EXTRA_ENV=
expect_rc 1 "failed update before anything changed"
expect_out "The update stopped before changing anything. The installed version is unchanged"

# A continuation that fails again keeps everything and offers both ways on.
reset_state
EXTRA_ENV=FAKE_FAIL_START=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
EXTRA_ENV=FAKE_FAIL_START=1 EXTRA_ENV2=FAKE_MARKER_BACKUP=/abs/y.tar.gz run --yes
EXTRA_ENV=; EXTRA_ENV2=
expect_rc 1 "continuation fails again"
expect_out "The installation still did not finish"
expect_out "run the same command again: .*--version $VER"
expect_out "To go back to .* instead: sudo vesselstackctl restore /abs/y.tar.gz --yes"

# (7) A symlinked or oversized marker is ignored with a warning.
reset_state
install -d "$APP_ROOT/config"
echo "$VER" > "$APP_ROOT/config/installed-version"
printf 'version=%s\n' "$VER" > "$TEST_ROOT/real-marker"
ln -s "$TEST_ROOT/real-marker" "$APP_ROOT/config/install-in-progress"
run --yes
expect_rc 0 "symlinked marker"
expect_out "symbolic link"
expect_out "nothing to do"
rm -f "$APP_ROOT/config/install-in-progress"
{ printf 'version=%s\n' "$VER"; head -c 5000 /dev/zero | tr '\0' 'a'; printf '\n'; } > "$APP_ROOT/config/install-in-progress"
run --yes
expect_rc 0 "oversized marker"
expect_out "larger than 4096 bytes"
expect_out "nothing to do"

# (8) A custom install root: sudo strips VESSELSTACK_ROOT, so it is read from the installed vesselstackctl.
CUSTOM_ROOT="$TEST_ROOT/custom/opt/vesselstack"
fake_ctl_dir() {  # DIR ROOT-LINE-PATH: a vesselstackctl that records when it is run
    install -d "$1"
    # shellcheck disable=SC2016  # The $ are literal: they are the text the script reads from the file.
    printf '#!/bin/bash\necho "ctl-ran-for-discovery $*" >> "$LOG"\nROOT=${VESSELSTACK_ROOT:-%s}\n' "$2" > "$1/vesselstackctl"
    chmod 0755 "$1/vesselstackctl"
}
reset_state
install -d "$CUSTOM_ROOT/config"
echo "$VER" > "$CUSTOM_ROOT/config/installed-version"
fake_ctl_dir "$TEST_ROOT/bin-ctl" "$CUSTOM_ROOT"
EXTRA_ENV=VESSELSTACK_ROOT= RUN_PATH="$TEST_ROOT/bin-ctl:$FAKE_BIN:$PATH" run --yes
EXTRA_ENV=
expect_rc 0 "custom root found through vesselstackctl"
expect_out "Found the installation at $CUSTOM_ROOT"
expect_out "already installed in $CUSTOM_ROOT; nothing to do"
refuse_log "ctl-ran-for-discovery"
# An explicit VESSELSTACK_ROOT wins over the installed ctl.
EXTRA_ENV=VESSELSTACK_ROOT="$APP_ROOT" RUN_PATH="$TEST_ROOT/bin-ctl:$FAKE_BIN:$PATH" run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
refuse_out "Found the installation at"
expect_out "no existing installation found in $APP_ROOT"
# Falls back to the default for a ctl without such a line, and for a path that is not a directory.
rm -rf "$TEST_ROOT/bin-ctl"
if [ ! -e /opt/vesselstack/config/installed-version ]; then
    for ctl_root in '' /no/such/dir/for/vesselstack; do
        reset_state
        if [ -n "$ctl_root" ]; then fake_ctl_dir "$TEST_ROOT/bin-ctl" "$ctl_root"; run_path="$TEST_ROOT/bin-ctl:$FAKE_BIN:$PATH"; else run_path="$FAKE_BIN:$PATH"; fi
        printf 'y\nn\n' > "$TEST_ROOT/answers"
        EXTRA_ENV=VESSELSTACK_ROOT= EXTRA_ENV2=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" RUN_PATH="$run_path" run --no-wizard --config "$TEST_ROOT/in.env"
        EXTRA_ENV=; EXTRA_ENV2=
        expect_rc 0 "default root when the ctl names none ($ctl_root)"
        refuse_out "Found the installation at"
        expect_out "no existing installation found in /opt/vesselstack"
        refuse_log "ctl-ran-for-discovery"
        rm -rf "$TEST_ROOT/bin-ctl"
    done
fi

# ---- 9. offline -----------------------------------------------------------------------------
reset_state
install -d -m 0755 "$TEST_ROOT/bundle/wheelhouse"
cp "$GOOD" "$TEST_ROOT/carry-vesselstack-$VER.tar.gz"
install -d "$TEST_ROOT/carry"
cp "$GOOD" "$TEST_ROOT/carry/vesselstack-$VER.tar.gz"
printf '%s  vesselstack-%s.tar.gz\n' "$GOOD_SHA" "$VER" > "$TEST_ROOT/carry/vesselstack-$VER.tar.gz.sha256"
printf 'rsync\n' > "$TEST_ROOT/missing-pkgs"
run --yes --offline --bundle "$TEST_ROOT/bundle" --tarball "$TEST_ROOT/carry/vesselstack-$VER.tar.gz" --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "offline mode cannot install packages"
expect_out "Offline mode cannot install packages"
rm -f "$TEST_ROOT/missing-pkgs"
run --yes --offline --bundle "$TEST_ROOT/bundle" --tarball "$TEST_ROOT/carry/vesselstack-$VER.tar.gz" --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "offline install"
[ ! -e "$TEST_ROOT/curl.log" ] || fail_test "offline mode must not use curl"
refuse_log "^apt-get"
expect_log "^bundle --verify $TEST_ROOT/bundle"
expect_log "^bundle --load $TEST_ROOT/bundle"
expect_log "^install --config $RELEASE_BASE/vesselstack.env --offline --dry-run WHEELHOUSE=$TEST_ROOT/bundle/wheelhouse"
expect_log "^install --config $RELEASE_BASE/vesselstack.env --offline --start WHEELHOUSE=$TEST_ROOT/bundle/wheelhouse"

reset_state
run --yes --offline --bundle "$TEST_ROOT/no-such-bundle" --tarball "$TEST_ROOT/carry/vesselstack-$VER.tar.gz" --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "missing bundle"
refuse_log "^install "
# A local tarball without its checksum file is refused.
reset_state
cp "$GOOD" "$TEST_ROOT/lonely.tar.gz"
run --yes --offline --bundle "$TEST_ROOT/bundle" --tarball "$TEST_ROOT/lonely.tar.gz" --no-wizard --config "$TEST_ROOT/in.env" --version "$VER"
expect_rc 1 "tarball without .sha256"
expect_out "Checksum file not found"

# Offline upgrade passes the wheelhouse through to vesselstackctl update.
reset_state
install -d "$APP_ROOT/config"
echo 0.0.1 > "$APP_ROOT/config/installed-version"
run --yes --offline --bundle "$TEST_ROOT/bundle" --tarball "$TEST_ROOT/carry/vesselstack-$VER.tar.gz"
expect_rc 0 "offline upgrade"
expect_log "^ctl update $RELEASE_BASE/$VER WHEELHOUSE=$TEST_ROOT/bundle/wheelhouse OFFLINE=true$"
refuse_log "^ctl update --offline"
expect_out "VESSELSTACK_OFFLINE=true VESSELSTACK_WHEELHOUSE=$TEST_ROOT/bundle/wheelhouse vesselstackctl update"

# --defaults: same for the fresh install (no prompt may open inside install.sh).
reset_state
run --defaults --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "fresh install with --defaults"
expect_log "^installenv --config $RELEASE_BASE/vesselstack.env --dry-run NONINTERACTIVE=true$"
expect_log "^installenv --config $RELEASE_BASE/vesselstack.env --start NONINTERACTIVE=true$"

# ---- 9b. unmounted backup drive, asked before the installed ctl runs ----------------------
BACKUP_MNT=/mnt/vs-get-backup-test
trap 'rm -rf -- "$TEST_ROOT" "$BACKUP_MNT"; userdel vesselstack-wizard >/dev/null 2>&1 || true' EXIT
backup_upgrade() {  # [extra env line for the installed vesselstack.env]
    reset_state
    rm -rf -- "$BACKUP_MNT"
    install -d "$APP_ROOT/config" "$TEST_ROOT/opt/vesselstack-data"
    echo 0.0.1 > "$APP_ROOT/config/installed-version"
    printf 'VESSELSTACK_ROOT=%s\nVESSELSTACK_DATA=%s\nVESSELSTACK_BACKUP=%s/backups\n%s\n' \
        "$APP_ROOT" "$TEST_ROOT/opt/vesselstack-data" "$BACKUP_MNT" "${1:-}" > "$APP_ROOT/config/vesselstack.env"
}
backup_upgrade
printf 'y\ny\n4\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 0 "backup drive: system disk once"
expect_out "The backup folder $BACKUP_MNT/backups is on $BACKUP_MNT, which is not mounted"
expect_out "\\[4\\] Back up to the system disk this once"
expect_out "WARNING: the backup will be written to the system disk"
expect_log "^ctl update $RELEASE_BASE/$VER "
expect_log "^ctlenv update NONINTERACTIVE=true ALLOW=true$"
refuse_log "backup-choice"
expect_out "This installed controller is older, so it writes the archive under $BACKUP_MNT on the system disk"
refuse_out "stays empty"
test ! -e "$BACKUP_MNT"

# A controller of this release takes the choice as an option (the archive goes to the system-disk
# folder and the unmounted folder stays empty); the environment variable is not set.
backup_upgrade
printf 'y\ny\n4\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" EXTRA_ENV2=FAKE_CTL_NEW=1 run
EXTRA_ENV=
EXTRA_ENV2=
expect_rc 0 "backup drive: system disk once with a current controller"
expect_out "It goes to /var/backups/vesselstack; $BACKUP_MNT stays empty."
expect_log "^ctl update $RELEASE_BASE/$VER --backup-choice=system-disk-once "
expect_out "Running: vesselstackctl update $RELEASE_BASE/$VER --backup-choice=system-disk-once"
expect_log "^ctlenv update NONINTERACTIVE=true ALLOW=$"
test ! -e "$BACKUP_MNT"

backup_upgrade
printf 'y\ny\nc\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 1 "backup drive: cancel"
expect_out "Cancelled. The update was not started; your installed VesselStack was not changed."
refuse_log "^ctl update"

backup_upgrade
printf 'y\ny\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 1 "backup drive: input ends"
expect_out "Cancelled. The update was not started; your installed VesselStack was not changed."
refuse_log "^ctl update"

# The env file pins false: the system-disk choice is not offered.
backup_upgrade 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false'
printf 'y\ny\n4\nc\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 1 "backup drive: allow pinned to false"
refuse_out "Back up to the system disk this once"
refuse_log "^ctl update"

# An already allowed or mounted destination asks nothing; --yes and --defaults never pick a fix.
backup_upgrade 'VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true'
printf 'y\ny\n' > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" run
EXTRA_ENV=
expect_rc 0 "backup drive: unmounted allowed by configuration"
refuse_out "which is not mounted"
backup_upgrade
run --yes
expect_rc 0 "backup drive: --yes asks nothing"
refuse_out "which is not mounted"
expect_log "^ctlenv update NONINTERACTIVE=true ALLOW=$"
backup_upgrade
run --defaults
expect_rc 0 "backup drive: --defaults asks nothing"
refuse_out "which is not mounted"
refuse_log "^ctl update"
rm -rf -- "$BACKUP_MNT"

# ---- 9b. sign-in passphrase questions after the install -----------------------------------------
# --yes and --defaults ask nothing and print the commands for later.
reset_state
rm -f "$TEST_ROOT"/pass-*
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "--yes skips the passphrase questions"
expect_out "were not asked"
expect_out "sudo vesselstackctl passphrase set panel"
expect_out "sudo vesselstackctl passphrase set chat"
expect_out "sudo vesselstackctl panel-link --for chat"
refuse_out "Set a Control Panel passphrase now"
refuse_log "^ctl passphrase set"
# The summary says how to sign in; the token command stays, but second.
expect_out "Control Panel: set a passphrase with"
expect_out "sudo grep '\\^CONTROL_PANEL_TOKEN=' .*control-panel.env"

reset_state
rm -f "$TEST_ROOT"/pass-*
run --defaults --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 0 "--defaults skips the passphrase questions"
expect_out "were not asked"
refuse_log "^ctl passphrase set"

# Interactive (scripted terminal): panel passphrase typed twice; chat first too short (policy error shown, retry),
# then accepted; pairing link offered and accepted. Nothing secret reaches argv, the log or the output.
reset_state
rm -f "$TEST_ROOT"/pass-*
PANEL_PW='panel pass phrase one'; CHAT_SHORT='short'; CHAT_PW='crew pass two'
printf '%s\n' y y y "$PANEL_PW" "$PANEL_PW" y "$CHAT_SHORT" "$CHAT_SHORT" "$CHAT_PW" "$CHAT_PW" y > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" EXTRA_ENV2=VESSELSTACK_SIGNIN_QUESTIONS=1 run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=; EXTRA_ENV2=
expect_rc 0 "interactive passphrase questions"
expect_out "Set a Control Panel passphrase now\\? \\(recommended\\)"
expect_out "Control Panel passphrase set"
expect_out "Use at least 8 characters"
expect_out "Boat Chat crew passphrase set"
expect_out "Pair this phone/laptop with Boat Chat now"
expect_out "QR-CODE-BLOCK"
expect_log "^ctl passphrase set panel --stdin "
expect_log "^ctl passphrase set chat --stdin "
expect_log "^ctl panel-link --for chat "
[ "$(cat "$TEST_ROOT/pass-panel")" = "$PANEL_PW" ] || fail_test "panel passphrase did not arrive on stdin"
[ "$(cat "$TEST_ROOT/pass-chat")" = "$CHAT_PW" ] || fail_test "chat passphrase did not arrive on stdin"
refuse_out "$PANEL_PW"; refuse_out "$CHAT_PW"; refuse_log "$PANEL_PW"; refuse_log "$CHAT_PW"
expect_out "Control Panel: enter the passphrase you chose"
expect_out "Boat Chat: enter the crew passphrase you chose"

# signin_is_set under pipefail: a controller that keeps writing after the "set" line must still count as set
# (grep -q used to close the pipe early; the SIGPIPE exit then read as "not set", intermittently).
cat > "$TEST_ROOT/chatty-ctl" <<'EOF2'
#!/bin/bash
echo "$3 passphrase: set"
for _ in $(seq 1 20000); do echo "$3 signed-in devices: 0"; done
EOF2
chmod 0755 "$TEST_ROOT/chatty-ctl"
# shellcheck disable=SC2016  # $3 expands inside the generated stub
printf '#!/bin/bash\necho "$3 passphrase: not set"\n' > "$TEST_ROOT/unset-ctl"; chmod 0755 "$TEST_ROOT/unset-ctl"
# shellcheck disable=SC2016  # $3 expands inside the generated stub
printf '#!/bin/bash\necho "$3 passphrase: set"; exit 3\n' > "$TEST_ROOT/failing-ctl"; chmod 0755 "$TEST_ROOT/failing-ctl"
SIGNIN_FN=$(sed -n '/^signin_is_set() {$/,/^}$/p' "$GET")
[ -n "$SIGNIN_FN" ] || fail_test "signin_is_set not found in get-vesselstack.sh"
bash -c "set -euo pipefail; $SIGNIN_FN"'
for _ in 1 2 3 4 5; do signin_is_set "$1" chat || exit 1; done
! signin_is_set "$2" chat || exit 2
! signin_is_set "$3" chat || exit 3' _ "$TEST_ROOT/chatty-ctl" "$TEST_ROOT/unset-ctl" "$TEST_ROOT/failing-ctl" \
    || fail_test "signin_is_set misreads the passphrase status (rc $?)"

# Declining, an empty answer, or a passphrase already set: nothing is set, nothing is asked twice.
reset_state
rm -f "$TEST_ROOT"/pass-*
printf '%s\n' y y n n n > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" EXTRA_ENV2=VESSELSTACK_SIGNIN_QUESTIONS=1 run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=; EXTRA_ENV2=
expect_rc 0 "declining the passphrase questions"
refuse_log "^ctl passphrase set"
refuse_log "^ctl panel-link"
reset_state
echo set > "$TEST_ROOT/pass-panel"
printf '%s\n' y y n n > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" EXTRA_ENV2=VESSELSTACK_SIGNIN_QUESTIONS=1 run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=; EXTRA_ENV2=
expect_rc 0 "panel passphrase already set"
refuse_out "Set a Control Panel passphrase now"
expect_out "Set a Boat Chat crew passphrase now"
rm -f "$TEST_ROOT"/pass-*

# Easy sign-in on a fresh install: one boat code, and no strict passphrase instructions.
reset_state
rm -f "$TEST_ROOT"/pass-*
EXTRA_ENV=FAKE_EASY=1 run --yes --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=
expect_rc 0 "easy sign-in with --yes"
expect_out "sudo vesselstackctl passphrase set boat"
refuse_out "passphrase set panel"; refuse_out "passphrase set chat"
refuse_log "^ctl passphrase set"
reset_state
rm -f "$TEST_ROOT"/pass-*
BOAT_CODE='harbour seven'
printf '%s\n' y y y "$BOAT_CODE" "$BOAT_CODE" > "$TEST_ROOT/answers"
EXTRA_ENV=VESSELSTACK_BOOTSTRAP_ANSWERS="$TEST_ROOT/answers" EXTRA_ENV2=VESSELSTACK_SIGNIN_QUESTIONS=1 EXTRA_ENV3=FAKE_EASY=1
run --no-wizard --config "$TEST_ROOT/in.env"
EXTRA_ENV=; EXTRA_ENV2=; EXTRA_ENV3=
expect_rc 0 "easy sign-in questions"
expect_out "Choose your boat code now"
expect_log "^ctl passphrase set boat --stdin "
refuse_out "Boat Chat crew passphrase"
refuse_out "$BOAT_CODE"; refuse_log "$BOAT_CODE"
rm -f "$TEST_ROOT"/pass-*

# ---- 10. root-controlled release directory ------------------------------------------------
reset_state
install -d -m 0777 "$RELEASE_BASE"
run --yes --no-wizard --config "$TEST_ROOT/in.env"
expect_rc 1 "world-writable release base"
expect_out "root-owned"
refuse_log "^install "
rm -rf "$RELEASE_BASE"

echo "get-vesselstack tests passed"
