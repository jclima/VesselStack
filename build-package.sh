#!/bin/bash
# Build a self-contained public tarball from COMMITTED, tracked files only.
#
# The package is produced by `git archive` of HEAD, so untracked or ignored
# files (virtualenvs, boat-chat/boat_facts.json, env files, memory/data, logs,
# anything private lying in the working tree) can never leak into it, and the
# tarball corresponds exactly to the embedded commit. Uncommitted edits to
# tracked files are not included (a warning is printed).

set -euo pipefail
umask 022

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
VERSION=$(<"$SCRIPT_DIR/VERSION")
PACKAGE_NAME="vesselstack-$VERSION"
STAGE=$(mktemp -d)
OUTPUT="$SCRIPT_DIR/generated/$PACKAGE_NAME.tar.gz"

cleanup() {
    rm -rf -- "$STAGE"
}
trap cleanup EXIT

sha256_of() {
    if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}

git_in_repo() {
    # Fixed config: ignore system/global/repo attribute and filter surprises.
    git -c core.attributesFile=/dev/null -c safe.directory="$SCRIPT_DIR" -C "$SCRIPT_DIR" "$@"
}

git_in_repo rev-parse --is-inside-work-tree >/dev/null 2>&1 || {
    echo "build-package.sh must run from a git checkout (it packages committed files only)" >&2
    exit 1
}
COMMIT=$(git_in_repo rev-parse --verify HEAD)
COMMIT_TIME=$(git_in_repo show -s --format=%cI HEAD)
if [ -n "$(git_in_repo status --porcelain --untracked-files=no)" ]; then
    if [ "${VESSELSTACK_BUILD_REQUIRE_CLEAN:-false}" = true ]; then
        echo "Tracked files have uncommitted changes and VESSELSTACK_BUILD_REQUIRE_CLEAN=true" >&2
        exit 1
    fi
    echo "WARNING: tracked files have uncommitted changes; the package contains commit $COMMIT, not those edits" >&2
fi

install -d "$SCRIPT_DIR/generated" "$STAGE/$PACKAGE_NAME"
git_in_repo archive --format=tar --prefix="$PACKAGE_NAME/" HEAD \
    | tar --no-same-owner -C "$STAGE" -xf -
# Brand/runtime presentation files are explicit release requirements. Keep this
# gate close to the archive extraction so a renamed or forgotten asset cannot
# silently disappear from an offline package.
for required_asset in \
    wizard/favicon.svg wizard/vesselstack-icon.svg \
    control-panel/static/favicon.svg control-panel/static/vesselstack-icon.svg control-panel/static/index.html control-panel/static/styles.css \
    boat-chat/static/favicon.svg boat-chat/static/vesselstack-icon.svg boat-chat/static/index.html boat-chat/static/styles.css \
    brand/icon.svg brand/icon.png brand/wordmark.svg brand/github-banner.svg brand/github-banner.png brand/design-tokens.json brand/README.md; do
    [ -s "$STAGE/$PACKAGE_NAME/$required_asset" ] || {
        echo "Refusing to package without required brand asset: $required_asset" >&2
        exit 1
    }
done
for required_runtime in \
    scripts/lib/offline-pins.json scripts/lib/resolve-offline-image.py scripts/prepare-offline-bundle.sh \
    common/port_plan.py common/port_probe.py common/apps_plan.py common/apps_catalog.py scripts/lib/apps.sh scripts/lib/apps-addons.sh control-panel/static/app.js \
    common/vesselstack_auth.py common/vesselstack_authctl.py common/qrcodegen.py common/config_registry.py common/component_versions.py common/boat_profile.py common/boat_profile_cli.py common/lifecycle_lock.py common/env_file.py common/influx_tokens.py common/equipment.py common/setting_choices.py control-panel/boat_status.py control-panel/equipment.py control-panel/discovery.py control-panel/owner_setup.py control-panel/static/owner-setup.js control-panel/first_run.py control-panel/static/first-run.js control-panel/agent_mcp.py \
    boat-chat/display_units.py boat-chat/signalk_units.py boat-chat/data_age.py boat-chat/profile_runtime.py boat-chat/telemetry_indexer.py boat-chat/owner_store.py scripts/owner-data.sh \
    boat-chat/agent_tools.py boat-chat/agent_loop.py boat-chat/agent_write_client.py boat-chat/agent_destination.py boat-chat/maintenance.py boat-chat/model_catalog.json boat-chat/knowledge/agent_tools.md \
    control-panel/agent_changes.py systemd/vesselstack-agent-write.service.in agent-write/server.py agent-write/aw_admin.py agent-write/aw_canonical.py agent-write/aw_card.py agent-write/aw_guard.py \
    agent-write/aw_ha.py agent-write/aw_heaters.py agent-write/aw_server.py agent-write/aw_service.py agent-write/aw_store.py agent-write/aw_template.py \
    boat-chat/agent_tools_socket.py systemd/vesselstack-agent-mcp.service.in systemd/vesselstack-agent-mcp.socket.in agent-mcp/server.py agent-mcp/mcp_admin.py agent-mcp/mcp_clients.py \
    agent-mcp/mcp_http.py agent-mcp/mcp_protocol.py agent-mcp/mcp_tools_client.py \
    common/container_inventory.py \
    templates/boat-profile.example.json templates/compose.mqtt-tls.yml templates/compose.homeassistant-bluetooth.yml templates/compose.homeassistant-bluetooth-recovery.yml templates/compose.signalk-bluetooth.yml \
    systemd/vesselstack-telemetry-indexer.timer systemd/vesselstack-telemetry-sample.service.in \
    systemd/vesselstack-bluetooth.service.in \
    systemd/vesselstack-telemetry-sample.timer.in templates/prometheus-node-exporter.yml scripts/render-homepage.py \
    systemd/vesselstack-homepage-refresh.service.in systemd/vesselstack-resume.service.in scripts/reconcile-lifecycle.sh \
    scripts/lib/record-backup-result scripts/lib/env-load.sh scripts/lib/remediate.sh scripts/lib/restore_journal.py \
    scripts/lib/restore-boot systemd/boot-vesselstack-restore.service.in \
    scripts/configure-signalk-datapath.py templates/grafana/dashboards/boat-overview.json \
    scripts/configure-nodered.py templates/node-red/settings.js templates/node-red/vesselstack-example-flows.json \
    ha-setup/custom_components/vesselstack_boat_chat/__init__.py ha-setup/custom_components/vesselstack_boat_chat/manifest.json ha-setup/custom_components/vesselstack_boat_chat/panel.js \
    systemd/vesselstack-backup.service.in systemd/vesselstack-backup.timer.in systemd/vesselstack-firewall-early.service.in \
    scripts/vesselstack-alerts.py systemd/vesselstack-alerts.service.in systemd/vesselstack-alerts.timer.in \
    systemd/vesselstack-signalk-token.service.in systemd/vesselstack-signalk-token.timer.in \
    scripts/verify-release.sh ha-setup/hasetup.py ha-setup/hasetup_render.py ha-setup/inventory.py ha-setup/yamlout.py \
    ha-setup/readings.json ha-setup/signalk.jinja ha-setup/hainflux.py scripts/provision-ha-integrations.py; do
    [ -s "$STAGE/$PACKAGE_NAME/$required_runtime" ] || {
        echo "Refusing to package without required runtime asset: $required_runtime" >&2
        exit 1
    }
done
# Defence in depth: tracked-only does not excuse a tracked private artifact.
for private in boat-chat/boat_facts.json boat-chat/boat-chat.env boat-chat/auth.json config/control-panel-auth.json control-panel-auth.json vesselstack.env .mcp.json boat-chat/.venv boat-chat/memory boat-chat/data; do
    if [ -e "$STAGE/$PACKAGE_NAME/$private" ]; then
        echo "Refusing to package tracked private artifact: $private" >&2
        exit 1
    fi
done

if grep -RInE --exclude=build-package.sh --exclude=test-distribution.sh \
    '(BOAT_MMSI="[1-9][0-9]+"|BOAT_CALLSIGN="[A-Z0-9]+"|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY)' \
    "$STAGE/$PACKAGE_NAME"; then
    echo "Refusing to package populated identity or credential fields" >&2
    exit 1
fi

printf '%s\n' "$COMMIT" > "$STAGE/$PACKAGE_NAME/COMMIT"
{
    echo "version=$VERSION"
    echo "commit=$COMMIT"
    echo "commit_time=$COMMIT_TIME"
} > "$STAGE/$PACKAGE_NAME/BUILD_INFO"

# bsdtar on macOS would otherwise add AppleDouble "._*" entries, which the
# one-line installer's archive check (rightly) refuses.
export COPYFILE_DISABLE=1
# Reproducible archive: two builds of the same commit give identical bytes. GNU tar can
# sort entries and pin owner and mtime; bsdtar (macOS) cannot, so there the archive is
# valid but byte-for-byte reproducibility is not promised (the CI build on Linux is
# the authoritative one).
COMMIT_EPOCH=$(git_in_repo show -s --format=%ct HEAD)
if tar --version 2>/dev/null | grep 'GNU tar' >/dev/null; then
    LC_ALL=C tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$COMMIT_EPOCH" \
        -cf - -C "$STAGE" "$PACKAGE_NAME" | gzip -n > "$OUTPUT"
else
    # bsdtar would also record extended attributes, ACLs and file flags, which GNU tar on the boat
    # computer does not know and warns about for every file.
    tar --no-xattrs --no-acls --no-fflags --no-mac-metadata -cf - -C "$STAGE" "$PACKAGE_NAME" | gzip -n > "$OUTPUT"
fi
(
    cd "$SCRIPT_DIR/generated"
    sha256_of "$PACKAGE_NAME.tar.gz" > "$PACKAGE_NAME.tar.gz.sha256"
    cat "$PACKAGE_NAME.tar.gz.sha256"
)

# The one-line bootstrap is published next to the tarball so that
# .../releases/latest/download/get-vesselstack.sh always matches the release it
# comes from: a copy of the committed script with this release's version baked in.
BOOTSTRAP="$SCRIPT_DIR/generated/get-vesselstack.sh"
sed "s/^DEFAULT_VERSION=\".*\"/DEFAULT_VERSION=\"$VERSION\"/" \
    "$STAGE/$PACKAGE_NAME/scripts/get-vesselstack.sh" > "$BOOTSTRAP"
chmod 0755 "$BOOTSTRAP"
grep -qx "DEFAULT_VERSION=\"$VERSION\"" "$BOOTSTRAP" || {
    echo "Could not bake version $VERSION into get-vesselstack.sh" >&2
    exit 1
}
bash -n "$BOOTSTRAP"
[ "$(tail -n 1 "$BOOTSTRAP")" = 'main "$@"' ] || {
    echo "get-vesselstack.sh must end with a single main call" >&2
    exit 1
}
(
    cd "$SCRIPT_DIR/generated"
    sha256_of get-vesselstack.sh > get-vesselstack.sh.sha256
    cat get-vesselstack.sh.sha256
)
echo "commit  $COMMIT"
echo "$OUTPUT"
echo "$BOOTSTRAP"
