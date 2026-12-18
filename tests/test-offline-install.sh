#!/bin/bash
# Transactional install ordering, offline mode, upgrade-path preflight and the
# offline bundle tooling and supply-chain integrity (hash-pinned lock, verified
# bundle manifest, root-controlled wheelhouse), against fake docker/pip/systemctl.
# Needs root and Linux (stat -c, chown).

set -euo pipefail
# These runs start the installer with no Home Assistant behind it: skip the wait for its history API.
export VESSELSTACK_HA_READY_TIMEOUT=0

# Unattended: no run in this file may wait on a prompt.
export VESSELSTACK_NONINTERACTIVE=true
# This suite also runs an online-shaped fixture with fake network clients.
export HOMEASSISTANT_WYZE=false
# The fake curl gives the first-run account probe no answer; skip its retries (6 x 5 s per --start run).
export VESSELSTACK_FIRSTRUN_ATTEMPTS=1 VESSELSTACK_FIRSTRUN_DELAY=0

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
TEST_ROOT=$(mktemp -d -p "$TEST_BASE" vs-offline.XXXXXX)
chmod 0755 "$TEST_ROOT"
# The installer refuses a uid-0 service account: install for a dedicated non-root account, created
# here when missing and removed on exit only when this suite created it.
SVC_USER=vsstest
SVC_CREATED=""
if ! id "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --no-create-home --user-group --shell /usr/sbin/nologin "$SVC_USER"
    SVC_CREATED=1
fi
vs_cleanup() {
    rm -rf -- "$TEST_ROOT"
    if [ -n "$SVC_CREATED" ]; then userdel "$SVC_USER" 2>/dev/null || true; fi
}
trap vs_cleanup EXIT
FAKE_BIN="$TEST_ROOT/bin"
APP_ROOT="$TEST_ROOT/opt/vesselstack"
DATA_ROOT="$TEST_ROOT/opt/vesselstack-data"
SYSTEM_ROOT="$TEST_ROOT/system-root"
CONFIG="$TEST_ROOT/vesselstack.env"
BUNDLE_IN="$TEST_ROOT/bundle-in"
WHEELHOUSE="$BUNDLE_IN/wheelhouse"
IMAGES_PRESENT="$TEST_ROOT/images-present"
VERSION=$(<"$REPO_ROOT/VERSION")
install -d "$FAKE_BIN"
# Work on a copy so the InfluxDB bootstrap (needs a live database) can be stubbed.
RELEASE="$TEST_ROOT/release"
cp -a "$REPO_ROOT" "$RELEASE"
rm -rf "$RELEASE/.git" "$RELEASE/generated"
printf '#!/bin/bash\nexit 0\n' > "$RELEASE/scripts/bootstrap-influx.sh"
# The fake `pip download` writes this wheel; the release lock pins exactly its hash.
FAKE_WHEEL_SHA=$(printf 'fake wheel\n' | sha256sum | cut -d' ' -f1)
cat > "$RELEASE/boat-chat/requirements.lock" <<EOF2
# requirements-sha256: test
sqlite-vec==0.0.0 \\
    --hash=sha256:$FAKE_WHEEL_SHA
EOF2
GOOD_LOCK="$TEST_ROOT/good.lock"
cp "$RELEASE/boat-chat/requirements.lock" "$GOOD_LOCK"
: > "$IMAGES_PRESENT"
export TEST_ROOT IMAGES_PRESENT
export FAKE_PROMETHEUS_RECREATE_FAIL=0
export FAKE_COMPOSE_UP_FAIL=0

cat > "$FAKE_BIN/docker" <<'EOF2'
#!/bin/bash
echo "$*" >> "$TEST_ROOT/docker.log"
# Docker Compose behaviour knobs: FAKE_COMPOSE_VERSION (default 2.40.0); FAKE_COMPOSE_OLD=1 behaves like
# Compose before 2.35 (no `config --no-env-resolution`: "unknown flag", exit 16, and an enabled nodered profile
# needs $VESSELSTACK_ROOT/config/nodered.env to exist); FAKE_COMPOSE_CONFIG_FAIL=<message> makes every
# `config` fail with that message.
if [ "${1:-}" = compose ]; then
    if [ "${2:-}" = version ]; then
        if [ "${3:-}" = --short ]; then echo "${FAKE_COMPOSE_VERSION:-2.40.0}"; else echo "Docker Compose version v${FAKE_COMPOSE_VERSION:-2.40.0}"; fi
        exit 0
    fi
    if [ "${2:-}" = config ] && [ "${3:-}" = --help ]; then
        echo "Usage:  docker compose config [OPTIONS] [SERVICE...]"
        echo "      --images   Print the image names, one per line."
        [ -n "${FAKE_COMPOSE_OLD:-}" ] || echo "      --no-env-resolution   Don't resolve service env files"
        exit 0
    fi
    if [[ " $* " == *" config "* ]]; then
        if [ -n "${FAKE_COMPOSE_OLD:-}" ] && [[ " $* " == *" --no-env-resolution "* ]]; then
            echo "unknown flag: --no-env-resolution" >&2; exit 16
        fi
        if [ -n "${FAKE_COMPOSE_CONFIG_FAIL:-}" ]; then echo "$FAKE_COMPOSE_CONFIG_FAIL" >&2; exit 15; fi
        if [ -n "${FAKE_COMPOSE_IMAGES_FAIL:-}" ] && [[ " $* " == *" --images "* ]]; then echo "$FAKE_COMPOSE_IMAGES_FAIL" >&2; exit 15; fi
        if [ -n "${FAKE_COMPOSE_OLD:-}" ] && [[ " $* " == *" --profile nodered "* ]]; then
            fake_root=${VESSELSTACK_ROOT:-}
            if [ -z "$fake_root" ]; then
                fake_args=("$@")
                for ((fake_i = 0; fake_i < ${#fake_args[@]}; fake_i++)); do
                    [ "${fake_args[$fake_i]}" = --env-file ] && fake_root=$(sed -n 's/^VESSELSTACK_ROOT="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' "${fake_args[$((fake_i + 1))]}")
                done
            fi
            [ -f "$fake_root/config/nodered.env" ] || { echo "env file $fake_root/config/nodered.env not found: stat $fake_root/config/nodered.env: no such file or directory" >&2; exit 14; }
        fi
    fi
fi
if [ "${FAKE_COMPOSE_UP_FAIL:-0}" = 1 ] && [ "${1:-}" = compose ] && [[ " $* " == *" up "* ]]; then echo "simulated compose up failure" >&2; exit 1; fi
if [ "${FAKE_PROMETHEUS_RECREATE_FAIL:-0}" = 1 ] && [[ " $* " == *" --force-recreate prometheus "* ]]; then
    exit 42
fi
case "${1:-}" in
    image)
        [ "${2:-}" = inspect ] && grep -qxF "$3" "$IMAGES_PRESENT"
        exit ;;
    pull) exit 0 ;;
    run)
        # Emulate the Mosquitto hashing container used by displayctl sync-mqtt:
        # promote passwords.new to passwords, as 1883:1883 0600 when root.
        for argument in "$@"; do
            case "$argument" in
                *:/auth)
                    host_path=${argument%:/auth}
                    [ -f "$host_path/passwords.new" ] && mv -f "$host_path/passwords.new" "$host_path/passwords"
                    chmod 0600 "$host_path/passwords"
                    if [ "$(id -u)" -eq 0 ]; then chown 1883:1883 "$host_path/passwords"; fi
                    ;;
            esac
        done
        exit 0 ;;
    save)
        out=$3; image=$4
        printf '%s\n' "$image" > "$out"; exit 0 ;;
    load)
        cat "$3" >> "$IMAGES_PRESENT"; exit 0 ;;
    compose)
        if [[ " $* " == *" --images "* ]]; then
            envf=; composef=; args=("$@")
            for ((i = 0; i < ${#args[@]}; i++)); do
                case "${args[$i]}" in
                    --env-file) envf=${args[$((i + 1))]} ;;
                    -f) composef=${args[$((i + 1))]} ;;
                esac
            done
            set -a
            # shellcheck disable=SC1090
            . "$envf"
            set +a
            while IFS= read -r line; do
                case "$line" in
                    *signalk-server*) [[ " $* " == *" signalk "* ]] || continue ;;
                    *'${AIS_IMAGE'*) [[ " $* " == *" ais "* ]] || continue ;;
                    *node-exporter*) [[ " $* " == *" metrics "* ]] || continue ;;
                    *node-red*) [[ " $* " == *" nodered "* ]] || continue ;;
                esac
                eval "echo $line"
            done < <(sed -n 's/^ *image: *//p' "$composef")
        fi
        exit 0 ;;
esac
exit 0
EOF2
for command in systemctl curl; do printf '#!/bin/bash\nexit 0\n' > "$FAKE_BIN/$command"; done
cat > "$FAKE_BIN/python3" <<'EOF2'
#!/bin/bash
if [ "${1:-}" = -I ] && [ "${2:-}" = -B ] && [[ "${3:-}" == */resolve-offline-image.py ]]; then
    printf 'sha256:%064d\n' 1
    exit 0
fi
if [ "${1:-}" = -m ] && [ "${2:-}" = venv ]; then
    echo "venv $3" >> "$TEST_ROOT/pip.log"
    install -d "$3/bin"
    cat > "$3/bin/pip" <<PIP
#!/bin/bash
echo "pip \$*" >> "$TEST_ROOT/pip.log"
[ ! -e "$TEST_ROOT/pip-fail" ] || { echo "simulated network failure" >&2; exit 1; }
exit 0
PIP
    printf '#!%s/bin/python\nVIRTUAL_ENV=%s\n' "$3" "$3" > "$3/bin/tool"
    chmod +x "$3/bin/pip" "$3/bin/tool"
    exit 0
fi
if [ "${1:-}" = -m ] && [ "${2:-}" = pip ] && [ "${3:-}" = download ]; then
    echo "pip $*" >> "$TEST_ROOT/pip.log"
    while [ $# -gt 0 ]; do
        if [ "$1" = --dest ]; then
            if [ -e "$TEST_ROOT/bad-wheel" ]; then
                printf 'not the pinned wheel\n' > "$2/sqlite_vec-0.0.0-py3-none-any.whl"
            else
                printf 'fake wheel\n' > "$2/sqlite_vec-0.0.0-py3-none-any.whl"
            fi
        fi
        shift
    done
    exit 0
fi
exec /usr/bin/python3 "$@"
EOF2
# A --start run with the firewall disabled calls the installed vesselstack-firewall remove with this test's
# settings and system root, and the helper uses absolute iptables paths (not PATH); point it at logging stubs
# (as in test-clean-install.sh) so a root run on a real VesselStack host never changes the host's firewall rules.
cat > "$FAKE_BIN/fake-iptables" <<'EOF2'
#!/bin/bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "$(dirname "$0")/firewall.log"
case "$(basename "$0")" in *-restore) cat >/dev/null ;; esac
# No rule exists: -C (check) fails, so remove's "while -C; do -D" loop ends at once.
for argument in "$@"; do [ "$argument" != -C ] || exit 1; done
exit 0
EOF2
chmod +x "$FAKE_BIN"/*
for fw_command in ip6tables iptables-restore ip6tables-restore; do
    ln -sf fake-iptables "$FAKE_BIN/fake-$fw_command"
done
export VESSELSTACK_IPTABLES="$FAKE_BIN/fake-iptables" VESSELSTACK_IP6TABLES="$FAKE_BIN/fake-ip6tables"
export VESSELSTACK_IPTABLES_RESTORE="$FAKE_BIN/fake-iptables-restore" VESSELSTACK_IP6TABLES_RESTORE="$FAKE_BIN/fake-ip6tables-restore"

cat > "$CONFIG" <<EOF2
BOAT_NAME="Test Vessel"
BOAT_TYPE="Test boat"
BOAT_MMSI=""
BOAT_CALLSIGN=""
BOAT_LOA_M=""
BOAT_BEAM_M=""
BOAT_TIMEZONE="UTC"
BOAT_UNITS="metric"
VESSELSTACK_USER="$SVC_USER"
VESSELSTACK_UID="$(id -u "$SVC_USER")"
VESSELSTACK_GID="$(id -g "$SVC_USER")"
VESSELSTACK_ROOT="$APP_ROOT"
VESSELSTACK_DATA="$DATA_ROOT"
VESSELSTACK_BACKUP="$TEST_ROOT/backups"
SIGNALK_MODE="existing"
SIGNALK_VERSION="v2.27.0"
SIGNALK_VESSELTWIN_PRELOAD="false"
SIGNALK_URL="http://127.0.0.1:3000"
SOCKETCAN_ENABLE="false"
AIS_ENABLE="false"
HOME_ASSISTANT_URL="http://127.0.0.1:8123"
INFLUXDB_URL="http://127.0.0.1:8086"
INFLUXDB_ORG="vesselstack"
INFLUXDB_USERNAME="boatadmin"
INFLUXDB_PASSWORD="GENERATE"
INFLUXDB_TOKEN="GENERATE"
GRAFANA_ADMIN_PASSWORD="GENERATE"
MQTT_USERNAME="homeassistant"
MQTT_PASSWORD="GENERATE"
BOAT_CHAT_SETTINGS_TOKEN="GENERATE"
BOAT_CHAT_ACCESS_TOKEN="GENERATE"
VESSELSTACK_UNTRUSTED_INTERFACE="wlan0"
VESSELSTACK_FIREWALL_ENABLE="false"
EOF2

installer() {
    env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$RELEASE/install.sh" --config "$CONFIG" "$@"
}
fail() { echo "FAIL: $*" >&2; exit 1; }
no_staging() { [ -z "$(find "$APP_ROOT" -maxdepth 1 -name '.venv-staging.*' -print -quit)" ] || fail "staging directory left behind"; }
snapshot() { (cd "$APP_ROOT" && find . -path ./.venv-staging.\* -prune -o -type f -print0 | sort -z | xargs -0 sha256sum; sha256sum "$SYSTEM_ROOT"/etc/systemd/system/*.service) | sha256sum; }

prepare() { env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" "$@"; }
remanifest() {
    # Rewrite MANIFEST.sha256 so it matches the files present (a forger who controls the bundle can do this).
    ( cd "$1" && find . -type f ! -name MANIFEST.sha256 | LC_ALL=C sort | sed 's|^\./||' \
        | while IFS= read -r file; do sha256sum "$file"; done > ../MANIFEST.new && mv ../MANIFEST.new MANIFEST.sha256 )
}
refuse_offline() {
    # $1 wheelhouse, $2 expected message: both preflight and a real run refuse, changing nothing.
    local wheelhouse=$1 pattern=$2
    if VESSELSTACK_WHEELHOUSE=$wheelhouse installer --offline --dry-run >/dev/null 2>"$TEST_ROOT/err"; then fail "dry-run accepted: $pattern"; fi
    grep -q -- "$pattern" "$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "dry-run: expected '$pattern'"; }
    if VESSELSTACK_WHEELHOUSE=$wheelhouse installer --offline >/dev/null 2>"$TEST_ROOT/err"; then fail "install accepted: $pattern"; fi
    grep -q -- "$pattern" "$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "install: expected '$pattern'"; }
    test ! -e "$APP_ROOT" || fail "refused offline install created files ($pattern)"
    test ! -s "$TEST_ROOT/pip.log" || fail "pip ran although the bundle was refused ($pattern)"
}
fresh_case() { rm -rf "$TEST_ROOT/case"; cp -a "$BUNDLE_IN" "$TEST_ROOT/case"; }

# The bundle is built from the release lock; the fake download only knows its wheel.
prepare --output "$BUNDLE_IN" >/dev/null
grep -qx "lock_sha256=$(sha256sum "$RELEASE/boat-chat/requirements.lock" | cut -d' ' -f1)" "$BUNDLE_IN/BUNDLE_INFO" || fail "BUNDLE_INFO lacks the lock hash"
grep -q 'pip -m pip download .*-r .*requirements.lock --require-hashes --only-binary=:all: --python-version 3.11' "$TEST_ROOT/pip.log" || fail "bundle not built from the hash-pinned lock"
: > "$TEST_ROOT/pip.log"
: > "$TEST_ROOT/docker.log"

# --- Offline preflight: no wheelhouse, then missing images ------------------
install -d "$TEST_ROOT/empty/wheelhouse"
if VESSELSTACK_WHEELHOUSE="$TEST_ROOT/empty/wheelhouse" installer --offline --dry-run >/dev/null 2>"$TEST_ROOT/err"; then fail "offline preflight accepted a missing wheelhouse"; fi
grep -q 'no Python wheels found' "$TEST_ROOT/err"
test ! -e "$APP_ROOT" || fail "preflight created files"

# --- Offline supply-chain integrity: every tampered bundle is refused ----------
fresh_case
printf 'x' >> "$TEST_ROOT/case/wheelhouse/sqlite_vec-0.0.0-py3-none-any.whl"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
# ... even when the forger also rewrites the manifest: the wheel is not in the release lock.
remanifest "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'not listed in boat-chat/requirements.lock'
fresh_case
printf 'extra' > "$TEST_ROOT/case/wheelhouse/evil-1.0-py3-none-any.whl"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
remanifest "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'not listed in boat-chat/requirements.lock'
# Source distributions are never built: sdist-only, or an sdist next to the wheel.
fresh_case
rm "$TEST_ROOT/case/wheelhouse/"*.whl
printf 'sdist' > "$TEST_ROOT/case/wheelhouse/sqlite-vec-0.0.0.tar.gz"
remanifest "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'no Python wheels found'
fresh_case
printf 'sdist' > "$TEST_ROOT/case/wheelhouse/sqlite-vec-0.0.0.tar.gz"
remanifest "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'non-wheel file'
# Manifest anchored to the release: another lock hash, or a release lock that changed.
fresh_case
sed -i 's/^lock_sha256=.*/lock_sha256=0000000000000000000000000000000000000000000000000000000000000000/' "$TEST_ROOT/case/BUNDLE_INFO"
remanifest "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
grep -q 'different requirements.lock' "$TEST_ROOT/err" || true
fresh_case
echo '# changed after the bundle was built' >> "$RELEASE/boat-chat/requirements.lock"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
cp "$GOOD_LOCK" "$RELEASE/boat-chat/requirements.lock"
# A traversal entry is refused even in a manifest far larger than a pipe buffer (>128 KiB): the unsafe-path
# check must read the whole listing, so "grep -q" stopping early cannot SIGPIPE the producer under pipefail.
fresh_case
{
    printf '%064d  ../escape\n' 0
    for i in $(seq 1 3000); do printf '%064d  wheelhouse/padding-%05d-%s.whl\n' "$i" "$i" "$(printf 'x%.0s' $(seq 1 20))"; done
    cat "$TEST_ROOT/case/MANIFEST.sha256"
} > "$TEST_ROOT/case/MANIFEST.big" && mv "$TEST_ROOT/case/MANIFEST.big" "$TEST_ROOT/case/MANIFEST.sha256"
[ "$(wc -c < "$TEST_ROOT/case/MANIFEST.sha256")" -gt 131072 ] || fail "traversal regression manifest is not large enough"
for _ in 1 2 3 4 5; do
    if env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --verify "$TEST_ROOT/case" >/dev/null 2>"$TEST_ROOT/err"; then
        fail "large manifest with a ../ entry was accepted"
    fi
    grep -q 'lists an unsafe path' "$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "large manifest: expected the unsafe-path refusal"; }
done
# A manifest-less directory and a wheelhouse that is not <bundle>/wheelhouse are refused.
fresh_case
rm "$TEST_ROOT/case/MANIFEST.sha256"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
fresh_case
mv "$TEST_ROOT/case/wheelhouse" "$TEST_ROOT/case/wheels"
refuse_offline "$TEST_ROOT/case/wheels" 'must be the wheelhouse/ directory'
# Missing lock: install and bundle build refuse clearly.
mv "$RELEASE/boat-chat/requirements.lock" "$TEST_ROOT/lock.away"
refuse_offline "$WHEELHOUSE" 'Missing .*requirements.lock'
if installer --dry-run >/dev/null 2>"$TEST_ROOT/err"; then fail "online preflight accepted a missing lock"; fi
grep -q 'Missing .*requirements.lock' "$TEST_ROOT/err"
if prepare --output "$TEST_ROOT/nolock" >/dev/null 2>"$TEST_ROOT/err"; then fail "bundle built without a lock"; fi
grep -q 'Missing .*requirements.lock' "$TEST_ROOT/err"
mv "$TEST_ROOT/lock.away" "$RELEASE/boat-chat/requirements.lock"
# The bundle build only keeps wheels the lock lists.
touch "$TEST_ROOT/bad-wheel"
if prepare --output "$TEST_ROOT/badbundle" >/dev/null 2>"$TEST_ROOT/err"; then fail "bundle built from a non-lock wheel"; fi
grep -q 'not listed in boat-chat/requirements.lock' "$TEST_ROOT/err"
rm -f "$TEST_ROOT/bad-wheel"
: > "$TEST_ROOT/pip.log"
# Root only uses a root-controlled bundle: owner, group/world write on any component.
fresh_case
chown -R 1000:1000 "$TEST_ROOT/case/wheelhouse"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
grep -q 'root-owned' "$TEST_ROOT/err" || fail "owner refusal not explained"
fresh_case
chmod g+w "$TEST_ROOT/case/wheelhouse/"*.whl
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
fresh_case
chmod o+w "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
fresh_case
chmod g+w "$TEST_ROOT/case/images"
refuse_offline "$TEST_ROOT/case/wheelhouse" 'did not verify'
fresh_case
ln -s "$TEST_ROOT/case" "$TEST_ROOT/case-link"
chmod 0775 "$TEST_ROOT/case"
refuse_offline "$TEST_ROOT/case-link/wheelhouse" 'did not verify'
rm -f "$TEST_ROOT/case-link"
fresh_case
chown 1000:1000 "$TEST_ROOT/case/images/"*.tar
if prepare --load "$TEST_ROOT/case" >/dev/null 2>"$TEST_ROOT/err"; then fail "--load accepted non-root-owned image tarballs"; fi
grep -q 'root-owned' "$TEST_ROOT/err"
if grep -q '^load ' "$TEST_ROOT/docker.log"; then fail "docker load ran for a refused bundle"; fi
rm -rf "$TEST_ROOT/case"

export VESSELSTACK_WHEELHOUSE="$WHEELHOUSE"
installer --offline --dry-run >"$TEST_ROOT/out" 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; exit 1; }
grep -q 'Preflight passed' "$TEST_ROOT/out"
grep -q 'Offline mode' "$TEST_ROOT/out"
grep -q 'eclipse-mosquitto:2.1.2-alpine' "$TEST_ROOT/err"
grep -q 'prepare-offline-bundle.sh --load' "$TEST_ROOT/err"
grep -q 'docker load' "$TEST_ROOT/err"
# Old Compose (no --no-env-resolution, Debian's 2.26.1-4) lists exactly the same images, and the dry run passes.
sed -n '/not present locally/,/^Load them/p' "$TEST_ROOT/err" > "$TEST_ROOT/images-new-compose"
test -s "$TEST_ROOT/images-new-compose" || fail "no missing-image list printed"
FAKE_COMPOSE_OLD=1 FAKE_COMPOSE_VERSION=2.26.1-4 installer --offline --dry-run >"$TEST_ROOT/out" 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "offline dry run failed on old Compose"; }
grep -q 'Preflight passed' "$TEST_ROOT/out"
grep -q 'Docker Compose 2.26.1-4 found' "$TEST_ROOT/out"
sed -n '/not present locally/,/^Load them/p' "$TEST_ROOT/err" > "$TEST_ROOT/images-old-compose"
cmp "$TEST_ROOT/images-new-compose" "$TEST_ROOT/images-old-compose" || fail "old and new Compose list different images"
# A failing `config --images` stops the check with Compose's own message, never an empty list.
if FAKE_COMPOSE_IMAGES_FAIL='simulated config --images failure' installer --offline --dry-run >"$TEST_ROOT/out" 2>"$TEST_ROOT/err"; then fail "a failing config --images was ignored"; fi
grep -q 'simulated config --images failure' "$TEST_ROOT/err" || fail "the config --images reason was not printed"
grep -q 'list of required container images could not be read' "$TEST_ROOT/err"
# Services cannot start without images: fail before touching anything.
if installer --offline --start >/dev/null 2>"$TEST_ROOT/err"; then fail "--offline --start accepted missing images"; fi
grep -q 'influxdb:2.9.1' "$TEST_ROOT/err"
test ! -e "$APP_ROOT" || fail "failed offline preflight created files"
test ! -s "$TEST_ROOT/pip.log" 2>/dev/null || fail "pip ran although preflight failed"

# --- Offline install with every image present --------------------------------
for image in homeassistant/home-assistant:2026.6.4 influxdb:2.9.1 grafana/grafana:13.0.1 \
    prom/prometheus:v2.55.0 eclipse-mosquitto:2.1.2-alpine ghcr.io/gethomepage/homepage:v2.7.0@sha256:19c5c09184458a41b7b5915e71463a39f36cd33540f41bdbed008791b8182d5f; do
    echo "$image" >> "$IMAGES_PRESENT"
done
: > "$TEST_ROOT/docker.log"
installer --offline --start >/dev/null 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "offline install failed"; }
dashboard="$APP_ROOT/config/grafana/dashboards/boat-overview.json"
grep -q '"unit": "celsius"' "$dashboard" || fail "offline dashboard did not use metric units"
if grep -Eq '__[A-Z_]+__' "$dashboard"; then fail "offline dashboard has unfilled placeholders"; fi
grep -q -- "--only-binary=:all: --require-hashes --no-index --find-links $WHEELHOUSE -r .*boat-chat/requirements.lock" "$TEST_ROOT/pip.log" || fail "offline pip flags missing"
grep -q -- 'compose .* up -d --pull never' "$TEST_ROOT/docker.log" || fail "offline start must not pull"
if grep -E '^(pull|compose .* pull)' "$TEST_ROOT/docker.log"; then fail "offline install pulled an image"; fi
PROM_STAMP="$APP_ROOT/config/.prometheus-conf.sha256"
PROM_CONFIG="$APP_ROOT/config/prometheus.yml"
test -r "$PROM_STAMP" || fail "offline --start did not write Prometheus apply stamp"
grep -qx "$(sha256sum "$PROM_CONFIG" | cut -d' ' -f1)" "$PROM_STAMP" || fail "Prometheus stamp does not match applied config"
# A finished install carries no install-in-progress marker; an offline --start that dies in the
# start phase leaves one, and the next successful offline --start clears it.
MARKER="$APP_ROOT/config/install-in-progress"
test ! -e "$MARKER" || fail "finished offline install left an install-in-progress marker"
export FAKE_COMPOSE_UP_FAIL=1
if installer --offline --start >/dev/null 2>"$TEST_ROOT/err"; then fail "offline --start ignored a failing compose up"; fi
export FAKE_COMPOSE_UP_FAIL=0
grep -qx 'start=1' "$MARKER" || fail "failed offline --start left no install-in-progress marker"
installer --offline --start >/dev/null 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "offline rerun failed"; }
test ! -e "$MARKER" || fail "successful offline rerun left the install-in-progress marker"
# Enabling node-exporter through the real installer selects a different scrape
# template and must recreate Prometheus, then stamp that applied file.
echo 'quay.io/prometheus/node-exporter:v1.10.2' >> "$IMAGES_PRESENT"
old_prom_stamp=$(<"$PROM_STAMP")
if grep -q '^NODE_EXPORTER_ENABLE=' "$CONFIG"; then
    sed -i 's/^NODE_EXPORTER_ENABLE=.*/NODE_EXPORTER_ENABLE="true"/' "$CONFIG"
else
    printf 'NODE_EXPORTER_ENABLE="true"\n' >> "$CONFIG"
fi
installer --offline >/dev/null 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "node-exporter enable render failed"; }
grep -qxF "$old_prom_stamp" "$PROM_STAMP" || fail "node-exporter render advanced Prometheus stamp"
: > "$TEST_ROOT/docker.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" start >/dev/null 2>"$TEST_ROOT/err" || {
    cat "$TEST_ROOT/err" >&2; fail "node-exporter enable start failed";
}
grep -q -- 'compose .* --force-recreate prometheus' "$TEST_ROOT/docker.log" || fail "enabling node-exporter did not recreate Prometheus"
grep -qx "$(sha256sum "$PROM_CONFIG" | cut -d' ' -f1)" "$PROM_STAMP" || fail "node-exporter enable stamp mismatch"
# The installed lifecycle command must not recreate Prometheus when the
# rendered configuration and applied stamp are unchanged.
: > "$TEST_ROOT/docker.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" start >/dev/null 2>"$TEST_ROOT/err" || {
    cat "$TEST_ROOT/err" >&2; fail "installed vesselstackctl start failed";
}
if grep -q -- 'force-recreate prometheus' "$TEST_ROOT/docker.log"; then
    fail "unchanged installed start recreated Prometheus"
fi
# Disabling node-exporter reverses the transition and applies the base scrape
# template. A failed targeted recreate must preserve the prior stamp and be
# retryable.
sed -i 's/^NODE_EXPORTER_ENABLE=.*/NODE_EXPORTER_ENABLE="false"/' "$CONFIG"
old_prom_stamp=$(<"$PROM_STAMP")
installer --offline >/dev/null 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "node-exporter disable render failed"; }
grep -qxF "$old_prom_stamp" "$PROM_STAMP" || fail "node-exporter disable render advanced Prometheus stamp"
: > "$TEST_ROOT/docker.log"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" start >/dev/null 2>"$TEST_ROOT/err" || {
    cat "$TEST_ROOT/err" >&2; fail "node-exporter disable start failed";
}
grep -q -- 'compose .* --force-recreate prometheus' "$TEST_ROOT/docker.log" || fail "disabling node-exporter did not recreate Prometheus"
grep -qx "$(sha256sum "$PROM_CONFIG" | cut -d' ' -f1)" "$PROM_STAMP" || fail "node-exporter disable stamp mismatch"
printf 'old-applied\n' > "$PROM_STAMP"
export FAKE_PROMETHEUS_RECREATE_FAIL=1
if env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" start >/dev/null 2>"$TEST_ROOT/err"; then
    fail "installed start hid targeted Prometheus recreate failure"
fi
grep -qx 'old-applied' "$PROM_STAMP" || fail "failed installed recreate changed Prometheus stamp"
export FAKE_PROMETHEUS_RECREATE_FAIL=0
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_ROOT="$APP_ROOT" \
    VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" VESSELSTACK_ENV="$APP_ROOT/config/vesselstack.env" \
    "$SYSTEM_ROOT/usr/local/sbin/vesselstackctl" start >/dev/null 2>"$TEST_ROOT/err" || {
    cat "$TEST_ROOT/err" >&2; fail "installed Prometheus recreate retry failed";
}
grep -qx "$(sha256sum "$PROM_CONFIG" | cut -d' ' -f1)" "$PROM_STAMP" || fail "retry did not update Prometheus stamp"
# A render-only run may rewrite the rendered file, but it never claims that
# the new file was applied by advancing the existing stamp.
printf 'previously-applied\n' > "$PROM_STAMP"
installer --offline >/dev/null 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "offline render-only install failed"; }
grep -qx 'previously-applied' "$PROM_STAMP" || fail "render-only install advanced Prometheus stamp"
grep -qx "$VERSION" "$APP_ROOT/config/installed-version"
test "$(head -n 1 "$APP_ROOT/boat-chat/.venv/bin/tool")" = "#!$APP_ROOT/boat-chat/.venv/bin/python" || fail "venv scripts not relocated"
grep -qx "VIRTUAL_ENV=$APP_ROOT/boat-chat/.venv" "$APP_ROOT/boat-chat/.venv/bin/tool" || fail "venv path not relocated"
no_staging
test "$(stat -c '%u' "$APP_ROOT/boat-chat/.venv")" = 0
# The service user can read and execute the venv but never write it.
test "$(( 0$(stat -c '%a' "$APP_ROOT/boat-chat/.venv/bin/tool") & 0044 ))" -ne 0 || fail "venv not readable by the service user"
test -z "$(find "$APP_ROOT/boat-chat/.venv" -not -type l \( -perm -g=w -o -perm -o=w \) -print -quit)"

# --- A failed package install changes nothing ---------------------------------
printf '0.3.0\n' > "$APP_ROOT/config/installed-version"
before=$(snapshot)
touch "$TEST_ROOT/pip-fail"
if installer >/dev/null 2>"$TEST_ROOT/err"; then fail "install succeeded although pip failed"; fi
grep -q 'Nothing was changed' "$TEST_ROOT/err"
test "$(snapshot)" = "$before" || fail "failed install modified the installation"
grep -qx '0.3.0' "$APP_ROOT/config/installed-version"
no_staging
# Offline failure message names the wheelhouse.
if installer --offline >/dev/null 2>"$TEST_ROOT/err"; then fail "offline install succeeded although pip failed"; fi
grep -q "from $WHEELHOUSE" "$TEST_ROOT/err"
test "$(snapshot)" = "$before"
rm -f "$TEST_ROOT/pip-fail"

# --- Upgrade path is a preflight check; downgrades are refused ----------------
printf '9.0.0\n' > "$APP_ROOT/config/installed-version"
before=$(snapshot)
for flags in "--dry-run" ""; do
    # shellcheck disable=SC2086
    if installer $flags >/dev/null 2>"$TEST_ROOT/err"; then fail "downgrade accepted ($flags)"; fi
    grep -q 'Downgrade from 9.0.0 to .* is not supported' "$TEST_ROOT/err"
    test "$(snapshot)" = "$before" || fail "refused downgrade modified the installation"
done
printf '0.3.0\n' > "$APP_ROOT/config/installed-version"
installer --dry-run >/dev/null 2>&1
installer >/dev/null 2>&1
grep -qx "$VERSION" "$APP_ROOT/config/installed-version"
# Online installs use the same hash-pinned, wheels-only lock.
grep -q -- "--only-binary=:all: --require-hashes -r .*boat-chat/requirements.lock" "$TEST_ROOT/pip.log" || fail "online install must use the hash-pinned lock"
if tail -n 1 "$TEST_ROOT/pip.log" | grep -q -- '--no-index'; then fail "online install must not be offline"; fi

# --- Offline bundle tooling -------------------------------------------------------
: > "$TEST_ROOT/pip.log"
BUNDLE="$TEST_ROOT/bundle"
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --output "$BUNDLE" >/dev/null
ls "$BUNDLE"/wheelhouse/*.whl >/dev/null
test "$(find "$BUNDLE/images" -type f | wc -l)" -eq 10 || fail "expected one tarball per image (10)"
grep -qx "release=$VERSION" "$BUNDLE/BUNDLE_INFO"
grep -qx 'image=eclipse-mosquitto:2.1.2-alpine' "$BUNDLE/BUNDLE_INFO"
grep -qx 'image=cr.signalk.io/signalk/signalk-server:v2.27.0' "$BUNDLE/BUNDLE_INFO"
grep -qx 'image=quay.io/prometheus/node-exporter:v1.10.2' "$BUNDLE/BUNDLE_INFO"
grep -q 'sqlite_vec' "$BUNDLE/MANIFEST.sha256"
grep -q 'pip -m pip download .*--require-hashes --only-binary=:all: --python-version 3.11 --implementation cp --platform manylinux2014_aarch64' "$TEST_ROOT/pip.log" || fail "pip download platform args missing"
grep -q -- 'pull --platform linux/arm64 influxdb:2.9.1' "$TEST_ROOT/docker.log"
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --verify "$BUNDLE" >/dev/null
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --python-version 3.13 --platform manylinux_2_39_aarch64 --output "$TEST_ROOT/bundle2" >/dev/null
grep -q -- '--python-version 3.13 --implementation cp --platform manylinux_2_39_aarch64' "$TEST_ROOT/pip.log"
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --native --output "$TEST_ROOT/bundle3" >/dev/null
tail -n 1 "$TEST_ROOT/pip.log" | grep -q -- '--platform' && fail "--native must not pin a platform"
# Tampering, truncation and version mismatch are detected before anything is loaded.
printf 'x' >> "$BUNDLE/wheelhouse/sqlite_vec-0.0.0-py3-none-any.whl"
if env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --load "$BUNDLE" >/dev/null 2>&1; then fail "tampered bundle loaded"; fi
: > "$TEST_ROOT/bundle2/wheelhouse/sqlite_vec-0.0.0-py3-none-any.whl"
sed -i 's/^release=.*/release=0.0.1/' "$TEST_ROOT/bundle3/BUNDLE_INFO"
if env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --verify "$TEST_ROOT/bundle3" >/dev/null 2>&1; then fail "mismatched bundle verified"; fi
# --load restores the images that offline preflight asks for.
: > "$IMAGES_PRESENT"
: > "$TEST_ROOT/docker.log"
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --output "$TEST_ROOT/bundle4" >/dev/null
env PATH="$FAKE_BIN:$PATH" "$RELEASE/scripts/prepare-offline-bundle.sh" --load "$TEST_ROOT/bundle4" >/dev/null
test -r "$APP_ROOT/installer/vesselstack.example.env" || fail "installed installer is missing vesselstack.example.env"
env PATH="$FAKE_BIN:$PATH" "$APP_ROOT/installer/scripts/prepare-offline-bundle.sh" --load "$TEST_ROOT/bundle4" >/dev/null
grep -qxF 'influxdb:2.9.1' "$IMAGES_PRESENT"
if grep -q '^image inspect ghcr.io/gethomepage/homepage:v2.7.0@sha256:' "$TEST_ROOT/docker.log"; then
    fail "digest-pinned image was required to retain its tag during cold-cache load"
fi
installer --offline --dry-run >/dev/null 2>"$TEST_ROOT/err"
if grep -q 'not present locally' "$TEST_ROOT/err"; then fail "images still missing after load"; fi

# --- Optional VesselTwin plugin: managed Signal K, preload true, plugin missing, offline ----
# The optional archive cannot be fetched offline: the run warns once and continues (it is not a failure).
sed -e 's/^SIGNALK_MODE=.*/SIGNALK_MODE="docker"/' -e 's/^SIGNALK_VESSELTWIN_PRELOAD=.*/SIGNALK_VESSELTWIN_PRELOAD="true"/' "$CONFIG" > "$TEST_ROOT/preload-true.env"
env PATH="$FAKE_BIN:$PATH" VESSELSTACK_SYSTEM_ROOT="$SYSTEM_ROOT" "$RELEASE/install.sh" --config "$TEST_ROOT/preload-true.env" --offline --dry-run \
    >"$TEST_ROOT/out" 2>"$TEST_ROOT/err" || { cat "$TEST_ROOT/err" >&2; fail "offline dry run with the optional VesselTwin plugin missing must not fail"; }
test "$(grep -c 'WARN: the optional VesselTwin Signal K plugin is unavailable' "$TEST_ROOT/err")" -eq 1 \
    || { cat "$TEST_ROOT/err" >&2; fail "expected exactly one optional-plugin WARN"; }
test ! -e "$DATA_ROOT/signalk/node_modules/signalk-vesseltwin" || fail "the dry run created the plugin directory"

echo "offline install checks passed"
