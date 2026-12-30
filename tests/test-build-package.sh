#!/bin/bash
# The release tarball must contain committed files only, and name its commit.

set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TEST_ROOT=$(mktemp -d)
trap 'rm -rf -- "$TEST_ROOT"' EXIT
REPO="$TEST_ROOT/repo"
install -d "$REPO"

# Hermetic copy of the current tree (tracked + not-yet-committed, minus ignored)
# committed into a scratch repository, so the test needs no particular history.
( cd "$ROOT" && git ls-files -z --cached --others --exclude-standard | grep -zv '^generated/' | tar --null -T - -cf - ) \
    | tar -C "$REPO" -xf -
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
git -C "$REPO" init -q
git -C "$REPO" add -A
git -C "$REPO" commit -q -m fixture
COMMIT=$(git -C "$REPO" rev-parse HEAD)

# Private and stray files, none tracked: ignored paths and plain untracked files.
install -d "$REPO/boat-chat/.venv/bin" "$REPO/boat-chat/memory" "$REPO/boat-chat/data" "$REPO/.local"
printf 'private facts\n' > "$REPO/boat-chat/boat_facts.json"
printf 'secret\n' > "$REPO/vesselstack.env"
printf 'secret\n' > "$REPO/boat-chat/boat-chat.env"
printf 'x\n' > "$REPO/boat-chat/.venv/bin/python"
printf 'x\n' > "$REPO/boat-chat/memory/chat.sqlite"
printf 'x\n' > "$REPO/boat-chat/data/telemetry.sqlite"
printf 'x\n' > "$REPO/.local/notes"
printf 'untracked\n' > "$REPO/untracked-private.txt"
printf 'untracked\n' > "$REPO/boat-chat/untracked-private.py"
# An uncommitted edit to a tracked file must not be packaged either.
printf '\nUNCOMMITTED-EDIT\n' >> "$REPO/README.md"

"$REPO/build-package.sh" > "$TEST_ROOT/build.out" 2> "$TEST_ROOT/build.err"
VERSION=$(<"$REPO/VERSION")
TARBALL="$REPO/generated/vesselstack-$VERSION.tar.gz"
test -s "$TARBALL"
tar -tzf "$TARBALL" > "$TEST_ROOT/listing"

for leaked in /boat_facts.json /vesselstack.env /boat-chat.env /.venv /memory/ /data/ /.local untracked-private; do
    if grep -qF -- "$leaked" "$TEST_ROOT/listing"; then
        echo "Package contains private or untracked file matching: $leaked" >&2
        exit 1
    fi
done
grep -q "^vesselstack-$VERSION/install.sh$" "$TEST_ROOT/listing"
grep -q "^vesselstack-$VERSION/boat-chat/app.py$" "$TEST_ROOT/listing"
grep -q "^vesselstack-$VERSION/boat-chat/boat_facts.example.json$" "$TEST_ROOT/listing"
for required in common/boat_profile.py common/boat_profile_cli.py common/config_registry.py common/component_versions.py common/lifecycle_lock.py common/influx_tokens.py common/equipment.py common/setting_choices.py control-panel/boat_status.py control-panel/equipment.py control-panel/discovery.py control-panel/owner_setup.py control-panel/static/owner-setup.js control-panel/first_run.py control-panel/static/first-run.js control-panel/agent_mcp.py ha-setup/hainflux.py ha-setup/custom_components/vesselstack_boat_chat/__init__.py ha-setup/custom_components/vesselstack_boat_chat/manifest.json ha-setup/custom_components/vesselstack_boat_chat/panel.js \
    boat-chat/agent_tools.py boat-chat/agent_loop.py boat-chat/agent_write_client.py boat-chat/agent_destination.py boat-chat/maintenance.py boat-chat/model_catalog.json boat-chat/knowledge/agent_tools.md \
    control-panel/agent_changes.py systemd/vesselstack-agent-write.service.in agent-write/server.py agent-write/aw_admin.py agent-write/aw_canonical.py agent-write/aw_card.py \
    agent-write/aw_guard.py agent-write/aw_ha.py agent-write/aw_heaters.py agent-write/aw_server.py agent-write/aw_service.py agent-write/aw_store.py agent-write/aw_template.py \
    boat-chat/agent_tools_socket.py systemd/vesselstack-agent-mcp.service.in systemd/vesselstack-agent-mcp.socket.in agent-mcp/server.py agent-mcp/mcp_admin.py agent-mcp/mcp_clients.py \
    agent-mcp/mcp_http.py agent-mcp/mcp_protocol.py agent-mcp/mcp_tools_client.py \
    common/container_inventory.py \
    boat-chat/profile_runtime.py scripts/reconcile-lifecycle.sh brand/icon.svg; do
    grep -q "^vesselstack-$VERSION/$required$" "$TEST_ROOT/listing" || {
        echo "Package is missing required runtime asset: $required" >&2
        exit 1
    }
done
# Every local import of a shipped program is shipped, and the package holds every file install.sh reads from it.
install -d "$TEST_ROOT/extracted"
tar -xzf "$TARBALL" -C "$TEST_ROOT/extracted"
python3 -I -B "$ROOT/tests/check_package_contents.py" "$ROOT" "$TEST_ROOT/extracted/vesselstack-$VERSION"
tar -xzOf "$TARBALL" "vesselstack-$VERSION/README.md" | grep -q 'UNCOMMITTED-EDIT' && {
    echo "Package contains an uncommitted edit" >&2
    exit 1
}
grep -q 'uncommitted changes' "$TEST_ROOT/build.err"

# The tarball names the commit it was built from, and the build prints sha256 + commit.
test "$(tar -xzOf "$TARBALL" "vesselstack-$VERSION/COMMIT")" = "$COMMIT"
tar -xzOf "$TARBALL" "vesselstack-$VERSION/BUILD_INFO" | grep -qx "commit=$COMMIT"
tar -xzOf "$TARBALL" "vesselstack-$VERSION/BUILD_INFO" | grep -qx "version=$VERSION"
grep -qx "commit  $COMMIT" "$TEST_ROOT/build.out"
expected=$(python3 -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$TARBALL")
grep -q "^$expected" "$TEST_ROOT/build.out"
grep -q "^$expected  vesselstack-$VERSION.tar.gz$" "$TARBALL.sha256"

# The bootstrap is emitted with the release version baked in, plus its sha256.
BOOTSTRAP="$REPO/generated/get-vesselstack.sh"
test -x "$BOOTSTRAP"
grep -qx "DEFAULT_VERSION=\"$VERSION\"" "$BOOTSTRAP"
test "$(tail -n 1 "$BOOTSTRAP")" = 'main "$@"'
bash -n "$BOOTSTRAP"
diff <(sed 's/^DEFAULT_VERSION=".*"//' "$BOOTSTRAP") \
    <(tar -xzOf "$TARBALL" "vesselstack-$VERSION/scripts/get-vesselstack.sh" | sed 's/^DEFAULT_VERSION=".*"//') >/dev/null
( cd "$REPO/generated" && sha256sum -c get-vesselstack.sh.sha256 >/dev/null )
grep -q "^[0-9a-f]\{64\}  get-vesselstack.sh$" "$REPO/generated/get-vesselstack.sh.sha256"
grep -q "get-vesselstack.sh" "$TEST_ROOT/build.out"

# No AppleDouble or other stray top-level entries (the bootstrap refuses them).
if grep -vE "^vesselstack-$VERSION(/|$)" "$TEST_ROOT/listing" | grep -q .; then
    echo "Package has entries outside vesselstack-$VERSION/" >&2
    exit 1
fi
if grep -q '/\._\|^\._' "$TEST_ROOT/listing"; then
    echo "Package contains AppleDouble entries" >&2
    exit 1
fi

# Two builds of the same commit are byte-identical where tar can pin metadata (GNU tar).
if tar --version 2>/dev/null | grep -q 'GNU tar'; then
    first=$(sha256sum "$TARBALL" | cut -d' ' -f1)
    sleep 2
    "$REPO/build-package.sh" >/dev/null 2>&1
    second=$(sha256sum "$TARBALL" | cut -d' ' -f1)
    [ "$first" = "$second" ] || { echo "Package build is not reproducible" >&2; exit 1; }
fi

# No extended-attribute headers: GNU tar on the boat computer warns about every one. The staged files get an
# attribute of their own just before tar reads them, so this does not depend on what macOS adds by itself.
if command -v xattr >/dev/null && ! tar --version 2>/dev/null | grep 'GNU tar' >/dev/null; then
    install -d "$TEST_ROOT/shim"
    cat > "$TEST_ROOT/shim/tar" <<'SHIM'
#!/bin/bash
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    if [ "${args[i]}" = -cf ] && [ "${args[i+2]:-}" = -C ]; then
        xattr -r -w user.vstest present "${args[i+3]}" && : > "$SHIM_MARKER"
    fi
done
exec "$REAL_TAR" "$@"
SHIM
    chmod 755 "$TEST_ROOT/shim/tar"
    REAL_TAR=$(command -v tar) SHIM_MARKER="$TEST_ROOT/shim/ran" PATH="$TEST_ROOT/shim:$PATH" \
        "$REPO/build-package.sh" >/dev/null 2>&1
    test -e "$TEST_ROOT/shim/ran"
    python3 -I - "$TARBALL" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1]) as archive:
    found = {key for member in archive for key in member.pax_headers
             if key.startswith(("LIBARCHIVE.xattr", "SCHILY.xattr"))}
if found:
    sys.exit("Package carries extended-attribute headers: " + ", ".join(sorted(found)))
PY
fi

# Strict mode refuses a dirty tracked tree.
if VESSELSTACK_BUILD_REQUIRE_CLEAN=true "$REPO/build-package.sh" >/dev/null 2>&1; then
    echo "Strict build accepted a dirty tracked tree" >&2
    exit 1
fi
# A checkout-less copy cannot build (nothing to prove what was packaged).
install -d "$TEST_ROOT/nogit"
cp "$REPO/build-package.sh" "$REPO/VERSION" "$TEST_ROOT/nogit/"
if "$TEST_ROOT/nogit/build-package.sh" >/dev/null 2>&1; then
    echo "Build succeeded outside a git checkout" >&2
    exit 1
fi

echo "build package checks passed"
