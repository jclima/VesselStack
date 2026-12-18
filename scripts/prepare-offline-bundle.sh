#!/bin/bash
# Prepare (on a connected machine) or load (on the vessel) an offline install bundle.
#
#   prepare-offline-bundle.sh [--output DIR [--force]] [--platform TAG]... [--python-version X.Y]
#                             [--native] [--image-platform linux/arm64] [--with-apps] [--with-gateway] [--list]
#   prepare-offline-bundle.sh --verify DIR     check MANIFEST.sha256 and the release version
#   prepare-offline-bundle.sh --load DIR       verify, then `docker load` every image
#
# The bundle holds a wheelhouse built from the hash-pinned boat-chat/requirements.lock
# (only wheels whose sha256 the lock lists), a `docker save` tarball for every image
# the Compose template (all profiles, including Mosquitto) uses, BUNDLE_INFO
# (which records the lock sha256) and MANIFEST.sha256 with a checksum for each file.
# It contains no configuration, credentials or vessel data. --verify and --load
# refuse a bundle whose files differ from the manifest, that holds unlisted files, or
# whose lock hash or wheels do not match this release; as root they also refuse a
# bundle that is not root-owned and free of group/world write access.
#
# --output DIR refuses an existing non-empty DIR that has no BUNDLE_INFO (it is not an earlier
# bundle) unless --force is given. The bundle is built in DIR.tmp.<pid> and renamed into place, so
# a failed run leaves an earlier bundle untouched.

set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
VERSION=$(<"$ROOT/VERSION")
OUTPUT="$ROOT/generated/vesselstack-offline-$VERSION"
PLATFORMS=()
PYTHON_VERSION=${VESSELSTACK_PIP_PYTHON_VERSION:-3.11}
NATIVE=0
WITH_APPS=0
WITH_GATEWAY=0
LIST_ONLY=0
IMAGE_PLATFORM=${VESSELSTACK_IMAGE_PLATFORM:-linux/arm64}
MODE=build
FORCE=0
BUNDLE=
LOCK="$ROOT/boat-chat/requirements.lock"
GATEWAY_IMAGE='golang:1.25-alpine@sha256:1ae0735f00daffa3aaf1363a5184c0d2dc55c78e3db4ec70241cdac97bf84b59'

usage() { sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --output) OUTPUT=$2; shift 2 ;;
        --platform) PLATFORMS+=("$2"); shift 2 ;;
        --python-version) PYTHON_VERSION=$2; shift 2 ;;
        --native) NATIVE=1; shift ;;
        --force) FORCE=1; shift ;;
        --image-platform) IMAGE_PLATFORM=$2; shift 2 ;;
        --with-gateway) WITH_GATEWAY=1; shift ;;
        --with-apps) WITH_APPS=1; shift ;;
        --list) LIST_ONLY=1; shift ;;
        --verify) MODE=verify; BUNDLE=$2; shift 2 ;;
        --load) MODE=load; BUNDLE=$2; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done
if [ "${#PLATFORMS[@]}" -eq 0 ]; then
    # Raspberry Pi OS (64-bit). Override with --platform for another target.
    PLATFORMS=(manylinux2014_aarch64 manylinux_2_28_aarch64 manylinux_2_17_aarch64)
fi

sha256_of() {
    if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}
check_manifest() {
    ( cd "$1" && if command -v sha256sum >/dev/null; then sha256sum -c MANIFEST.sha256; else shasum -a 256 -c MANIFEST.sha256; fi )
}

image_list() {
    # The Mosquitto image that hashes the broker passwords is the compose one. `config --no-env-resolution`
    # (Docker Compose 2.35 and newer) skips the env_file files; older Compose has no such flag, so the same
    # template is read with VESSELSTACK_ROOT pointing at a temporary directory holding an empty
    # config/nodered.env (the only installed file the template reads). This matches install.sh.
    local help out err stub='' status=0
    local -a flags=() root_env=()
    help=$(docker compose config --help 2>&1 || true)
    if [[ "$help" == *--no-env-resolution* ]]; then
        flags=(--no-env-resolution)
    else
        stub=$(mktemp -d "${TMPDIR:-/tmp}/vesselstack-compose-check.XXXXXX")
        install -d "$stub/config"
        : > "$stub/config/nodered.env"
        root_env=("VESSELSTACK_ROOT=$stub")
    fi
    err=$(mktemp "${TMPDIR:-/tmp}/vesselstack-compose-config.XXXXXX")
    out=$(env ${root_env[@]+"${root_env[@]}"} docker compose --profile signalk --profile ais --profile metrics --profile nodered \
        --env-file "$ROOT/vesselstack.example.env" -f "$ROOT/templates/compose.yml" config ${flags[@]+"${flags[@]}"} --images 2>"$err") || status=$?
    if [ "$status" -ne 0 ]; then
        {
            echo "Could not list the container images (docker compose config --images exited $status):"
            if [ -s "$err" ]; then sed 's/^/  /' "$err"; else echo "  Docker Compose printed no message."; fi
        } >&2
    fi
    rm -rf -- "$err" "$stub"
    [ "$status" -eq 0 ] || return "$status"
    printf '%s\n' "$out" | sort -u
}

sha256_only() { sha256_of "$1" | cut -d' ' -f1; }

require_lock() {
    [ -s "$LOCK" ] || {
        echo "Missing $LOCK: the hash-pinned lock must ship with the release (regenerate it with scripts/update-requirements-lock.sh)" >&2
        return 1
    }
}

# Every component from the path up to / must be root-owned and not group/world
# writable, otherwise an unprivileged account could swap what root installs or loads.
require_root_controlled() {
    local label=$1 path=$2 resolved owner mode
    resolved=$(readlink -f -- "$path") || { echo "Cannot resolve $label: $path" >&2; return 1; }
    path=$resolved
    while :; do
        owner=$(stat -c %u -- "$path")
        mode=$(stat -c %a -- "$path")
        if [ "$owner" != 0 ] || [ $((8#$mode & 8#022)) -ne 0 ]; then
            echo "Refusing to use $label ($resolved) as root: $path must be root-owned and not group/world-writable (uid $owner, mode $mode). Copy the bundle to a root-controlled location, for example: sudo chown -R root:root BUNDLE && sudo chmod -R go-w BUNDLE" >&2
            return 1
        fi
        [ "$path" != / ] || break
        path=$(dirname -- "$path")
    done
}

# Wheels must be wheels and carry a sha256 that the release lock lists.
check_wheels_against_lock() {
    local dir=$1 file digest
    for file in "$dir"/*; do
        [ -e "$file" ] || continue
        case "$file" in
            *.whl) ;;
            *) echo "Refusing non-wheel file in the wheelhouse: ${file##*/}" >&2; return 1 ;;
        esac
        digest=$(sha256_only "$file")
        grep -qE -- "--hash=sha256:$digest( |$)" "$LOCK" || {
            echo "Wheel ${file##*/} is not listed in boat-chat/requirements.lock (sha256 $digest)" >&2
            return 1
        }
    done
}

image_archive_name() {
    printf '%s.tar\n' "$(printf '%s' "$1" | tr '/:@' '___')"
}

# BUNDLE_INFO is a manifest-covered description of the image set, not an
# input file. Keep its grammar deliberately small and compare it with the
# release-owned Compose/add-on references before loading anything.
check_bundle_images() {
    local dir=$1 info="$1/BUNDLE_INFO" line key value image archive expected actual standard allowed apps_uptime apps_dockge
    [ -f "$info" ] || { echo "Refusing bundle: missing BUNDLE_INFO" >&2; return 1; }
    local images=''
    local -a seen=()
    while IFS= read -r line || [ -n "$line" ]; do
        [ -n "$line" ] || { echo "Refusing bundle: blank BUNDLE_INFO line" >&2; return 1; }
        case "$line" in
            image=*)
                image=${line#image=}
                if [ -z "$image" ] || [[ "$image" == *[[:space:]]* ]]; then
                    echo "Refusing bundle: invalid image line" >&2
                    return 1
                fi
                for value in "${seen[@]}"; do [ "$value" != "$image" ] || { echo "Refusing bundle: duplicate image '$image'" >&2; return 1; }; done
                seen+=("$image"); images+="$image"$'\n' ;;
            release=*|created=*|python_version=*|pip_platforms=*|image_platform=*|requirements_sha256=*|lock_sha256=*)
                key=${line%%=*}; value=${line#*=}
                [ -n "$value" ] || { echo "Refusing bundle: empty BUNDLE_INFO value for $key" >&2; return 1; }
                case "$key" in
                    release|created|python_version|pip_platforms|image_platform|requirements_sha256|lock_sha256) ;;
                    *) echo "Refusing bundle: untrusted BUNDLE_INFO option '$line'" >&2; return 1 ;;
                esac ;;
            *) echo "Refusing bundle: untrusted BUNDLE_INFO option '$line'" >&2; return 1 ;;
        esac
    done < "$info"
    [ -n "$images" ] || { echo "Refusing bundle: BUNDLE_INFO has no images" >&2; return 1; }
    standard=$(image_list) || return
    allowed=$(printf '%s\n' "$standard" "$GATEWAY_IMAGE")
    # shellcheck disable=SC1091
    source "$ROOT/scripts/lib/apps-addons.sh"
    apps_uptime=$(vs_addon_image uptime-kuma)
    apps_dockge=$(vs_addon_image dockge)
    allowed=$(printf '%s\n%s\n%s\n' "$allowed" "$apps_uptime" "$apps_dockge")
    # Every bundle carries the complete release Compose set. Add-on and
    # gateway images are allowed extras when their build flags requested them.
    while IFS= read -r image; do
        [ -z "$image" ] && continue
        expected=0
        for value in "${seen[@]}"; do [ "$value" != "$image" ] || expected=1; done
        [ "$expected" -eq 1 ] || { echo "Refusing bundle: required release image '$image' is missing" >&2; return 1; }
    done <<<"$standard"
    for image in "${seen[@]}"; do
        expected=0
        while IFS= read -r value; do [ "$value" != "$image" ] || expected=1; done <<<"$allowed"
        [ "$expected" -eq 1 ] || { echo "Refusing bundle: image '$image' is not a release-sourced reference" >&2; return 1; }
        archive=$(image_archive_name "$image")
        [ -f "$dir/images/$archive" ] || { echo "Refusing bundle: missing image archive $archive for '$image'" >&2; return 1; }
    done
    local has_uptime=0 has_dockge=0
    for image in "${seen[@]}"; do
        [ "$image" = "$apps_uptime" ] && has_uptime=1
        [ "$image" = "$apps_dockge" ] && has_dockge=1
    done
    [ "$has_uptime" -eq "$has_dockge" ] || { echo "Refusing bundle: optional app images must be included as a complete pair" >&2; return 1; }
    actual=$(find "$dir/images" -maxdepth 1 -type f -name '*.tar' | wc -l | tr -d ' ')
    [ "$actual" -eq "${#seen[@]}" ] || { echo "Refusing bundle: image archive count ($actual) does not match BUNDLE_INFO (${#seen[@]})" >&2; return 1; }
}

check_loaded_images() {
    local dir=$1 image resolver_output
    while IFS= read -r image; do
        [ -n "$image" ] || continue
        if [[ "$image" == *@sha256:* ]]; then
            resolver_output=$(python3 -I -B "$ROOT/scripts/lib/resolve-offline-image.py" "$image") || {
                echo "Offline bundle image failed immutable identity verification: $image" >&2; return 1;
            }
            [[ "$resolver_output" == "$image" || "$resolver_output" =~ ^sha256:[0-9a-f]{64}$ ]] || {
                echo "Offline image resolver returned an invalid identity for $image: $resolver_output" >&2; return 1;
            }
        else
            docker image inspect "$image" >/dev/null 2>&1 || {
                echo "Offline bundle image is not usable under its exact reference after load: $image" >&2; return 1;
            }
        fi
    done < <(sed -n 's/^image=//p' "$dir/BUNDLE_INFO")
}

verify_bundle() {
    BUNDLE=$(readlink -f -- "$BUNDLE") || { echo "Cannot resolve bundle path" >&2; exit 1; }
    [ -f "$BUNDLE/MANIFEST.sha256" ] || { echo "Not an offline bundle (no MANIFEST.sha256): $BUNDLE" >&2; exit 1; }
    require_lock || exit 1
    if [ "$(id -u)" -eq 0 ]; then
        require_root_controlled "offline bundle" "$BUNDLE" || exit 1
        local loose
        loose=$(find "$BUNDLE" \( ! -uid 0 -o -perm /022 \) -print -quit)
        [ -z "$loose" ] || {
            echo "Refusing to use the offline bundle as root: $loose must be root-owned and not group/world-writable" >&2
            exit 1
        }
    fi
    local odd
    odd=$(find "$BUNDLE" ! -type f ! -type d -print -quit)
    [ -z "$odd" ] || { echo "Refusing bundle: $odd is not a regular file or directory" >&2; exit 1; }
    # The manifest must list exactly the files present: no extras, no missing entries.
    local listed present
    listed=$(sed -n 's/^[0-9a-f]\{64\}  \(.*\)$/\1/p' "$BUNDLE/MANIFEST.sha256" | LC_ALL=C sort)
    [ "$(wc -l < "$BUNDLE/MANIFEST.sha256")" -eq "$(printf '%s\n' "$listed" | grep -c .)" ] || {
        echo "Refusing bundle: MANIFEST.sha256 has malformed lines" >&2
        exit 1
    }
    if printf '%s\n' "$listed" | grep -E '(^|/)\.\.(/|$)|^/' >/dev/null; then
        echo "Refusing bundle: MANIFEST.sha256 lists an unsafe path" >&2
        exit 1
    fi
    present=$(cd "$BUNDLE" && find . -type f ! -name MANIFEST.sha256 | sed 's|^\./||' | LC_ALL=C sort)
    [ "$listed" = "$present" ] || {
        echo "Refusing bundle: files differ from MANIFEST.sha256 (unlisted or missing files):" >&2
        diff <(printf '%s\n' "$listed") <(printf '%s\n' "$present") >&2 || true
        exit 1
    }
    check_manifest "$BUNDLE"
    # Anchor the manifest to this release: the lock it was built from must be ours.
    local bundle_version bundle_lock
    bundle_version=$(sed -n 's/^release=//p' "$BUNDLE/BUNDLE_INFO")
    [ "$bundle_version" = "$VERSION" ] || {
        echo "Bundle was built for release '$bundle_version' but this is release $VERSION; rebuild the bundle" >&2
        exit 1
    }
    bundle_lock=$(sed -n 's/^lock_sha256=//p' "$BUNDLE/BUNDLE_INFO")
    if ! { [ -n "$bundle_lock" ] && [ "$bundle_lock" = "$(sha256_only "$LOCK")" ]; }; then
        echo "Bundle was built from a different requirements.lock than this release's; rebuild the bundle" >&2
        exit 1
    fi
    check_wheels_against_lock "$BUNDLE/wheelhouse"
}

case "$MODE" in
    verify) verify_bundle; echo "Bundle verified: $BUNDLE"; exit 0 ;;
    load)
        command -v docker >/dev/null || { echo "docker is required to load images" >&2; exit 1; }
        verify_bundle
        check_bundle_images "$BUNDLE"
        for archive in "$BUNDLE"/images/*.tar; do
            docker load -i "$archive"
        done
        check_loaded_images "$BUNDLE"
        echo "Images loaded. Install with: sudo VESSELSTACK_WHEELHOUSE=$BUNDLE/wheelhouse ./install.sh --offline --start"
        exit 0 ;;
esac

command -v docker >/dev/null || { echo "docker is required" >&2; exit 1; }
IMAGES=$(image_list)
if [ "$WITH_GATEWAY" -eq 1 ]; then
    IMAGES=$(printf '%s\n' "$IMAGES" "$GATEWAY_IMAGE")
fi
if [ "$WITH_APPS" -eq 1 ]; then
    # shellcheck disable=SC1091
    source "$ROOT/scripts/lib/apps-addons.sh"
    IMAGES=$(printf '%s\n' "$IMAGES" "$(vs_addon_image uptime-kuma)" "$(vs_addon_image dockge)")
fi
if [ "$LIST_ONLY" -eq 1 ]; then printf '%s\n' "$IMAGES"; exit 0; fi
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }

FINAL_OUTPUT=${OUTPUT%/}
if [ -e "$FINAL_OUTPUT" ] || [ -L "$FINAL_OUTPUT" ]; then
    if [ -L "$FINAL_OUTPUT" ] || [ ! -d "$FINAL_OUTPUT" ]; then
        [ "$FORCE" -eq 1 ] || { echo "Refusing to replace $FINAL_OUTPUT: it is not a directory (use --force)" >&2; exit 1; }
    elif [ -n "$(ls -A "$FINAL_OUTPUT")" ] && [ ! -f "$FINAL_OUTPUT/BUNDLE_INFO" ] && [ "$FORCE" -ne 1 ]; then
        echo "Refusing to replace $FINAL_OUTPUT: it is not empty and has no BUNDLE_INFO (not an offline bundle). Use --force to replace it." >&2
        exit 1
    fi
fi
# Build in a temporary sibling. The EXIT trap names only BUILD_DIR (never OUTPUT, which is
# reassigned to the finished bundle below) and is cleared once the bundle is renamed into place.
BUILD_DIR="$FINAL_OUTPUT.tmp.$$"
OUTPUT=$BUILD_DIR
trap 'rm -rf -- "$BUILD_DIR" "$BUILD_DIR.manifest.tmp"' EXIT
rm -rf -- "$OUTPUT"
install -d -m 0755 "$OUTPUT/wheelhouse" "$OUTPUT/images"

require_lock || exit 1
# Only wheels whose sha256 the release lock lists are fetched; never source distributions.
download_args=(download --disable-pip-version-check --dest "$OUTPUT/wheelhouse"
    -r "$LOCK" --require-hashes --only-binary=:all:)
if [ "$NATIVE" -eq 0 ]; then
    download_args+=(--python-version "$PYTHON_VERSION" --implementation cp)
    for platform in "${PLATFORMS[@]}"; do download_args+=(--platform "$platform"); done
fi
python3 -m pip "${download_args[@]}"
check_wheels_against_lock "$OUTPUT/wheelhouse"

while IFS= read -r image; do
    [ -n "$image" ] || continue
    docker pull --platform "$IMAGE_PLATFORM" "$image"
    docker save -o "$OUTPUT/images/$(printf '%s' "$image" | tr '/:@' '___').tar" "$image"
done <<<"$IMAGES"

{
    echo "release=$VERSION"
    echo "created=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "python_version=$([ "$NATIVE" -eq 1 ] && echo native || echo "$PYTHON_VERSION")"
    echo "pip_platforms=$([ "$NATIVE" -eq 1 ] && echo native || echo "${PLATFORMS[*]}")"
    echo "image_platform=$IMAGE_PLATFORM"
    echo "requirements_sha256=$(sha256_only "$ROOT/boat-chat/requirements.txt")"
    echo "lock_sha256=$(sha256_only "$LOCK")"
    # shellcheck disable=SC2001  # one image per line
    sed 's/^/image=/' <<<"$IMAGES"
} > "$OUTPUT/BUNDLE_INFO"
( cd "$OUTPUT" && find . -type f | LC_ALL=C sort | sed 's|^\./||' \
    | while IFS= read -r file; do sha256_of "$file"; done > "$OUTPUT.manifest.tmp" )
mv -- "$OUTPUT.manifest.tmp" "$OUTPUT/MANIFEST.sha256"

check_manifest "$OUTPUT" >/dev/null
if [ -e "$FINAL_OUTPUT" ] || [ -L "$FINAL_OUTPUT" ]; then
    mv -- "$FINAL_OUTPUT" "$FINAL_OUTPUT.old.$$"
    mv -- "$OUTPUT" "$FINAL_OUTPUT"
    rm -rf -- "$FINAL_OUTPUT.old.$$"
else
    mv -- "$OUTPUT" "$FINAL_OUTPUT"
fi
trap - EXIT
OUTPUT=$FINAL_OUTPUT
echo "Offline bundle written to $OUTPUT"
echo "Copy it to the vessel, then: sudo scripts/prepare-offline-bundle.sh --load $OUTPUT"
echo "and: sudo VESSELSTACK_WHEELHOUSE=$OUTPUT/wheelhouse ./install.sh --offline --start"
