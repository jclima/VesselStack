#!/usr/bin/env bash
# Verify a downloaded VesselStack release archive against the maintainer's detached SSH
# signature before installing it.
#
# Usage: scripts/verify-release.sh ARCHIVE [SIGNATURE] [--allowed-signers FILE] [--principal NAME]
#
# Exit status: 0 only when the signature is valid (and ARCHIVE.sha256, if present, matches);
# 2 when the release has no signature file; 1 for any other failure; 64 for usage errors.
set -euo pipefail

NAMESPACE=vesselstack-release
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

usage() {
    cat <<EOF
Usage: scripts/verify-release.sh ARCHIVE [SIGNATURE] [--allowed-signers FILE] [--principal NAME]

Verifies ARCHIVE (for example vesselstack-X.tar.gz) against a detached SSH signature
(default ARCHIVE.sig) made in the "$NAMESPACE" namespace by a key listed in the allowed
signers file (default: .github/allowed_signers in this repository). The principal is the
first entry of that file unless --principal is given. When ARCHIVE.sha256 exists next to
the archive, its checksum is checked too.

Use the script and allowed_signers file from a trusted clone, not from the archive being
checked. The key's allowed_signers entry must permit the "$NAMESPACE" namespace, for
example namespaces="git,$NAMESPACE".

Exit status: 0 valid signature; 2 no signature published; 1 verification failed; 64 usage.

Maintainer (opt-in, signs locally with the release key and uploads the .sig asset):
  ssh-keygen -Y sign -f <key> -n $NAMESPACE vesselstack-X.tar.gz
EOF
}

die() { echo "verify-release: $*" >&2; exit 1; }
usage_error() { echo "verify-release: $*" >&2; echo "Run with --help for usage." >&2; exit 64; }

archive='' signature='' signers='' principal=''
while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --allowed-signers)
            [ "$#" -ge 2 ] || usage_error "--allowed-signers needs a file"
            signers=$2; shift 2 ;;
        --allowed-signers=*) signers=${1#*=}; shift ;;
        --principal)
            [ "$#" -ge 2 ] || usage_error "--principal needs a name"
            principal=$2; shift 2 ;;
        --principal=*) principal=${1#*=}; shift ;;
        --) shift; break ;;
        -*) usage_error "unknown option: $1" ;;
        *)
            if [ -z "$archive" ]; then archive=$1
            elif [ -z "$signature" ]; then signature=$1
            else usage_error "too many arguments"
            fi
            shift ;;
    esac
done
while [ "$#" -gt 0 ]; do
    if [ -z "$archive" ]; then archive=$1
    elif [ -z "$signature" ]; then signature=$1
    else usage_error "too many arguments"
    fi
    shift
done

[ -n "$archive" ] || usage_error "missing ARCHIVE"
[ -f "$archive" ] || die "archive not found: $archive"
[ -n "$signature" ] || signature=$archive.sig
[ -n "$signers" ] || signers=$REPO_ROOT/.github/allowed_signers
[ -f "$signers" ] || die "allowed signers file not found: $signers"
command -v ssh-keygen >/dev/null 2>&1 || die "ssh-keygen is required (OpenSSH 8.1 or later)"

# The checksum is checked first: a corrupt download fails even when no signature exists.
if [ -f "$archive.sha256" ]; then
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum < "$archive" | awk '{print $1}')
    elif command -v shasum >/dev/null 2>&1; then
        actual=$(shasum -a 256 < "$archive" | awk '{print $1}')
    else
        die "neither sha256sum nor shasum is available to check $archive.sha256"
    fi
    expected=$(awk 'NF { print tolower($1); exit }' "$archive.sha256")
    [ -n "$expected" ] || die "checksum file is empty: $archive.sha256"
    [ "$actual" = "$expected" ] || die "checksum mismatch for $archive (expected $expected, got $actual); the download is corrupt or was altered"
    echo "Checksum OK: $archive matches $archive.sha256"
fi

if [ ! -f "$signature" ]; then
    echo "verify-release: no signature file $signature" >&2
    echo "verify-release: this release has no signature; the checksum only proves the download is intact, not who made it" >&2
    exit 2
fi

if [ -z "$principal" ]; then
    principal=$(awk '/^[[:space:]]*#/ || NF == 0 { next } { split($1, p, ","); print p[1]; exit }' "$signers")
    [ -n "$principal" ] || die "no signer entry found in $signers"
fi

if ssh-keygen -Y verify -f "$signers" -I "$principal" -n "$NAMESPACE" -s "$signature" < "$archive"; then
    echo "Signature OK: $archive was signed by $principal (namespace $NAMESPACE)"
    exit 0
fi
die "signature verification FAILED for $archive with $signature. Do not install it. Check that the file was not altered, that the signature belongs to this archive, and that the signer's entry in $signers allows the $NAMESPACE namespace."
