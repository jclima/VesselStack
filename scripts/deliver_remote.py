#!/usr/bin/env python3
"""Apply a trusted VesselStack release archive through one SSH call."""

from __future__ import annotations

import hashlib
import re
import shlex
import subprocess

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:@[A-Za-z0-9][A-Za-z0-9_.-]*)?$")


def _validate(host: str, version: str, payload: bytes) -> None:
    if not HOST_RE.fullmatch(host) or host.startswith("-"):
        raise ValueError("host must be an SSH host alias or user@host")
    if not VERSION_RE.fullmatch(version):
        raise ValueError("version must be X.Y.Z")
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("payload must be non-empty gzip tar bytes")


def _remote_script(version: str, digest: str, root: str = "/opt") -> str:
    q_version, q_digest, q_root = map(shlex.quote, (version, digest, root))
    return f"""set -euo pipefail
root={q_root}
version={q_version}
expected_sha={q_digest}
stage=$(mktemp -d "$root/.vesselstack-delivery.XXXXXX")
preserve=0
cleanup() {{
    rc=$?
    if [ "$preserve" -eq 1 ]; then
        printf '%s\\n' "Update staging preserved at $stage" >&2
        printf '%s\\n' "Retry with: sudo vesselstackctl update $stage/vesselstack-$version </dev/null" >&2
    else
        rm -rf -- "$stage"
    fi
    exit "$rc"
}}
trap cleanup EXIT
archive="$stage/release.tgz"
cat >"$archive"
actual_sha=$(sha256sum "$archive" | awk '{{print $1}}')
test "$actual_sha" = "$expected_sha"
tar -tzf "$archive" >/dev/null
tar -xzf "$archive" -C "$stage" --no-same-owner --no-same-permissions
release="$stage/vesselstack-$version"
test -d "$release"
before=$(vesselstackctl version 2>&1)
if printf '%s\\n' "$before" | grep -Eiq 'installation[[:space:]]+incomplete|did not finish|install-in-progress'; then
    echo "VesselStack has an interrupted installation; repair it before updating." >&2
    exit 1
fi
before_line=$(printf '%s\\n' "$before" | grep -E '^VesselStack installed: [0-9]+\\.[0-9]+\\.[0-9]+$' | tail -n 1 || true)
test -n "$before_line"
before_version=${{before_line#VesselStack installed: }}
if [ "$(printf '%s\\n' "$before_version" "$version" | sort -V | tail -n 1)" != "$version" ] || [ "$before_version" = "$version" ]; then
    echo "Installed VesselStack version $before_version is not older than $version." >&2
    exit 1
fi
if ! vesselstackctl update "$release" </dev/null; then
    preserve=1
    echo "VesselStack update failed; fix the reported issue and retry the preserved staging path." >&2
    exit 1
fi
after=$(vesselstackctl version 2>&1)
if printf '%s\\n' "$after" | grep -Eiq 'installation[[:space:]]+incomplete|did not finish|install-in-progress'; then
    echo "VesselStack update left an interrupted installation." >&2
    exit 1
fi
if ! printf '%s\\n' "$after" | grep -Fx "VesselStack installed: $version" >/dev/null; then
    echo "VesselStack update reported an installed version other than $version." >&2
    exit 1
fi
vesselstackctl doctor --wait 180
"""


def apply_update(host: str, version: str, payload: bytes) -> None:
    """Apply trusted gzip-tar bytes; stdout and stderr remain live."""
    _validate(host, version, payload)
    script = _remote_script(version, hashlib.sha256(payload).hexdigest())
    subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=15",
            host,
            "sudo",
            "-n",
            "bash",
            "-c",
            shlex.quote(script),
        ],
        input=payload,
        check=True,
    )


__all__ = ["_remote_script", "apply_update"]
