#!/usr/bin/env python3
"""Apply a trusted VesselStack release archive through one SSH call."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:@[A-Za-z0-9][A-Za-z0-9_.-]*)?$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")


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


def _snapshot_hashes(snapshot: dict) -> dict[str, str]:
    if not isinstance(snapshot, dict):
        raise TypeError("snapshot must be a path-to-SHA256 dictionary")
    result = {}
    for path, digest in snapshot.items():
        posix = PurePosixPath(path) if isinstance(path, str) else None
        if (
            not isinstance(path, str)
            or not path
            or not posix.parts
            or posix.is_absolute()
            or "\\" in path
            or str(posix) != path
            or any(part in ("", ".", "..") for part in posix.parts)
        ):
            raise ValueError("snapshot contains an invalid relative path")
        if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
            raise ValueError("snapshot contains an invalid SHA256")
        result[path] = digest.lower()
    return result


def _candidate_version(payload: bytes) -> str:
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            roots = set()
            for member in archive.getmembers():
                if (
                    member.name.startswith("/")
                    or "\\" in member.name
                    or ".." in Path(member.name).parts
                ):
                    raise ValueError("candidate archive contains an unsafe path")
                parts = Path(member.name).parts
                if parts:
                    roots.add(parts[0])
    except (tarfile.TarError, OSError) as exc:
        raise ValueError("payload must be a gzip tar archive") from exc
    if len(roots) != 1:
        raise ValueError("candidate archive must have one release directory")
    match = re.fullmatch(r"vesselstack-([0-9]+\.[0-9]+\.[0-9]+)", next(iter(roots)))
    if not match:
        raise ValueError("candidate archive has an invalid release directory")
    return match.group(1)


def _candidate_remote_script(
    version: str,
    payload_digest: str,
    before: dict[str, str],
    after: dict[str, str],
    guard_source: str,
    *,
    payload: bool,
    root: str = "/opt/vesselstack",
) -> str:
    lock_rel = "common/lifecycle_lock.py"
    lock_digest = before[lock_rel]
    if after[lock_rel] != lock_digest:
        raise ValueError("lifecycle lock helper differs between snapshots")
    before_json = json.dumps(before, sort_keys=True, separators=(",", ":"))
    after_json = json.dumps(after, sort_keys=True, separators=(",", ":"))
    q = shlex.quote
    guard_args = f"{q(guard_source)} {q(before_json)} {q(after_json)}"
    if not payload:
        return f"exec python3 -I -B -c {guard_args} check"
    stage_pattern = f"{Path(root).parent}/.vesselstack-candidate.XXXXXX"
    inner = f"""set -euo pipefail
root={q(root)}
version={q(version)}
expected_sha={q(payload_digest)}
stage=$(mktemp -d {q(stage_pattern)})
preserve=0
cleanup() {{
    rc=$?
    if [ "$preserve" -eq 1 ]; then
        printf '%s\\n' "Candidate staging preserved at $stage" >&2
        printf '%s\\n' \
            "Recovery: inspect the failed guard and use the reviewed release at" >&2
        printf '%s\\n' "$stage/vesselstack-$version" >&2
    else
        rm -rf -- "$stage"
    fi
    exit "$rc"
}}
trap cleanup EXIT
archive="$stage/candidate.tgz"
cat >"$archive"
test "$(sha256sum "$archive" | awk '{{print $1}}')" = "$expected_sha"
tar -tzf "$archive" >/dev/null
tar -xzf "$archive" -C "$stage" --no-same-owner --no-same-permissions
release="$stage/vesselstack-$version"
test -d "$release"
if ! python3 -I -B -c {guard_args} apply "$release"; then
    preserve=1
    echo "Candidate guard apply failed; do not retry blindly." >&2
    exit 1
fi
"""
    return f"""set -euo pipefail
root={q(root)}
lock="$root/common/lifecycle_lock.py"
test -f "$lock"
test ! -L "$lock"
test "$(sha256sum "$lock" | awk '{{print $1}}')" = {q(lock_digest)}
python3 -I -B "$lock" run --root "$root" -- bash -c {q(inner)}
vesselstackctl doctor --wait 180
"""


def replace_candidate(
    host: str,
    before: dict[str, str],
    after: dict[str, str],
    payload: bytes | None = None,
) -> None:
    """Check or apply a trusted candidate through one strict SSH invocation."""
    if not HOST_RE.fullmatch(host) or host.startswith("-"):
        raise ValueError("host must be an SSH host alias or user@host")
    before = _snapshot_hashes(before)
    after = _snapshot_hashes(after)
    lock_rel = "common/lifecycle_lock.py"
    if (
        lock_rel not in before
        or lock_rel not in after
        or before[lock_rel] != after[lock_rel]
    ):
        raise ValueError(
            "before and after must contain the same lifecycle lock helper checksum"
        )
    apply = payload is not None
    if apply:
        if not isinstance(payload, bytes) or not payload:
            raise ValueError("payload must be non-empty gzip tar bytes")
        version = _candidate_version(payload)
        if version != "0.15.0":
            raise ValueError("candidate payload must be vesselstack-0.15.0")
    else:
        version = "0.0.0"
    guard_path = Path(__file__).with_name("candidate_guard.py")
    try:
        guard_source = guard_path.read_text()
    except OSError as exc:
        raise ValueError("trusted scripts/candidate_guard.py is missing") from exc
    if len(guard_source.encode()) > 64 * 1024:
        raise ValueError("candidate guard source is too large for a safe SSH command")
    script = _candidate_remote_script(
        version,
        hashlib.sha256(payload).hexdigest() if apply else "0" * 64,
        before,
        after,
        guard_source,
        payload=apply,
    )
    command = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ConnectTimeout=15",
        host,
        "sudo",
        "-n",
        "bash",
        "-c",
        shlex.quote(script),
    ]
    try:
        if apply:
            subprocess.run(command, input=payload, check=True)
        else:
            subprocess.run(command, stdin=subprocess.DEVNULL, check=True)
    except subprocess.CalledProcessError:
        if not apply:
            raise ValueError(
                "host readiness check failed; no replacement attempted"
            ) from None
        raise ValueError("remote candidate replacement failed") from None


__all__ = ["_remote_script", "apply_update", "replace_candidate"]
