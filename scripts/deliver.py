#!/usr/bin/env python3
"""Build, verify, and (optionally) deliver a VesselStack release.

This is deliberately a small, fail-closed wrapper around git and gh.  It
never uses a working-tree archive as deployment input: the release commit is
first authenticated and then re-archived directly from that commit.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = "jclima/VesselStack"
ROOT = Path(__file__).resolve().parent.parent
SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:@[A-Za-z0-9][A-Za-z0-9_.-]*)?$")
REPLACEMENT_OLD = "ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b"
REPLACEMENT_TARGET = "0461383b5c9dbf6fd7cf26dc6a0755505363a29b"
REPLACEMENT_VERSION = "0.15.0"
REPLACEMENT_PATHS = (
    "scripts/",
    "systemd/",
    "templates/",
    "boat-chat/",
    "control-panel/",
    "common/",
    "displays/",
    "ha-setup/",
    "gateway/",
)
REPLACEMENT_FILES = (
    "install.sh",
    "VERSION",
    "brand/icon.png",
    "scripts/vesselstackctl",
    "common/env_file.py",
    "common/lifecycle_lock.py",
    "control-panel/app.py",
)


class DeliveryError(RuntimeError):
    pass


def run(argv, *, cwd=ROOT, input=None, check=True, capture=True, env=None):
    p = subprocess.run(
        argv,
        cwd=cwd,
        input=input,
        text=False,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=env,
        check=False,
    )
    if check and p.returncode:
        err = (p.stderr or b"").decode(errors="replace").strip()
        raise DeliveryError(
            f"command failed ({p.returncode}): {shlex.join(argv)}{(': ' + err) if err else ''}"
        )
    return p


def out(argv, **kw):
    return run(argv, **kw).stdout.decode().strip()


def require_version_tag(version):
    if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
        raise DeliveryError("release must be exactly vX.Y.Z")


def asset_names(version):
    version = version.lstrip("v")
    stem = f"vesselstack-{version}"
    return [
        f"{stem}.tar.gz",
        f"{stem}.tar.gz.sha256",
        "get-vesselstack.sh",
        "get-vesselstack.sh.sha256",
    ]


def checksum(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_checksum(asset, sidecar):
    fields = sidecar.read_text().split()
    if (
        len(fields) != 2
        or fields[0].lower() != checksum(asset)
        or fields[1] != asset.name
    ):
        raise DeliveryError(f"checksum mismatch or filename mismatch for {asset.name}")


def archive_entries(data):
    """Return safe regular-file/dir entries, rejecting ambiguous tar members."""
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for m in tf.getmembers():
            raw_name = m.name
            name = raw_name.rstrip("/") if m.isdir() else raw_name
            if not name or name.startswith("/") or "\\" in name:
                raise DeliveryError(f"unsafe archive member: {name!r}")
            parts = Path(name).parts
            if any(part in ("", ".", "..") for part in parts):
                raise DeliveryError(f"unsafe or duplicate archive member: {name!r}")
            if not (m.isdir() or m.isreg()):
                raise DeliveryError(
                    f"archive member is not a regular file or directory: {name!r}"
                )
            if name in result:
                raise DeliveryError(f"unsafe or duplicate archive member: {name!r}")
            result[name] = {
                "kind": "dir" if m.isdir() else "file",
                "mode": m.mode & 0o777,
                "data": b"" if m.isdir() else tf.extractfile(m).read(),
            }
    return result


def expected_archive(commit, version):
    prefix = f"vesselstack-{version}/"
    raw = run(
        [
            "git",
            "-c",
            "core.attributesFile=/dev/null",
            "archive",
            "--format=tar",
            f"--prefix={prefix}",
            commit,
        ]
    ).stdout
    entries = archive_entries(raw)
    commit_time = out(["git", "show", "-s", "--format=%cI", commit])
    root = f"vesselstack-{version}/"
    entries[root + "COMMIT"] = {
        "kind": "file",
        "mode": 0o644,
        "data": (commit + "\n").encode(),
    }
    entries[root + "BUILD_INFO"] = {
        "kind": "file",
        "mode": 0o644,
        "data": f"version={version}\ncommit={commit}\ncommit_time={commit_time}\n".encode(),
    }
    return entries


def archive_tree(commit, version):
    prefix = f"vesselstack-{version}/"
    entries = expected_archive(commit, version)
    result = {}
    for name, entry in entries.items():
        if name == prefix.rstrip("/"):
            continue
        if not name.startswith(prefix):
            raise DeliveryError("candidate archive has an unexpected prefix")
        result[name[len(prefix) :]] = entry
    return result


def replacement_digest_map(entries, *, target=False):
    paths = list(REPLACEMENT_FILES)
    if target:
        paths.append("vesselstack.example.env")
    selected = {}
    for path, entry in entries.items():
        if entry["kind"] != "file":
            continue
        if path in paths or any(
            path.startswith(prefix) for prefix in REPLACEMENT_PATHS
        ):
            selected[path] = hashlib.sha256(entry["data"]).hexdigest().lower()
    missing = [path for path in paths if path not in selected]
    missing += [
        prefix
        for prefix in REPLACEMENT_PATHS
        if not any(key.startswith(prefix) for key in selected)
    ]
    if missing:
        raise DeliveryError(
            "replacement candidate is missing critical bundled files: "
            + ", ".join(missing)
        )
    return selected


def verify_replacement_candidate(version, commit, target_entries):
    if version != "v" + REPLACEMENT_VERSION or commit != REPLACEMENT_TARGET:
        raise DeliveryError(
            "replacement candidate is only permitted for v0.15.0 and the pinned target commit"
        )
    if out(["git", "show", f"{REPLACEMENT_TARGET}:VERSION"]) != REPLACEMENT_VERSION:
        raise DeliveryError("replacement target VERSION does not match v0.15.0")
    run(["git", "merge-base", "--is-ancestor", REPLACEMENT_OLD, REPLACEMENT_TARGET])
    old_version = out(["git", "show", f"{REPLACEMENT_OLD}:VERSION"])
    if old_version != REPLACEMENT_VERSION:
        raise DeliveryError("replacement candidate VERSION does not match v0.15.0")
    before = replacement_digest_map(
        archive_tree(REPLACEMENT_OLD, old_version), target=False
    )
    after_entries = target_entries
    target_root = f"vesselstack-{REPLACEMENT_VERSION}/"
    after = replacement_digest_map(
        {
            name[len(target_root) :]: entry
            for name, entry in after_entries.items()
            if name.startswith(target_root)
        },
        target=True,
    )
    return before, after, after_entries


def verify_package(path, version, commit):
    if not SHA_RE.fullmatch(commit):
        raise DeliveryError("invalid trusted commit")
    entries = archive_entries(path.read_bytes())
    expected = expected_archive(commit, version)
    if set(entries) != set(expected):
        raise DeliveryError(
            "release archive filenames differ from the trusted git archive"
        )
    for name, actual in entries.items():
        wanted = expected[name]
        if actual["kind"] != wanted["kind"]:
            raise DeliveryError(f"release archive file/directory kind differs: {name}")
        if actual["kind"] == "file" and actual["data"] != wanted["data"]:
            raise DeliveryError(f"release archive content differs: {name}")
        if actual["mode"] & 0o111 != wanted["mode"] & 0o111:
            raise DeliveryError(f"release archive mode differs: {name}")
    root = f"vesselstack-{version}/"
    if entries[root + "COMMIT"]["data"].decode().strip() != commit:
        raise DeliveryError("COMMIT does not match trusted commit")
    if entries[root + "VERSION"]["data"] != (version + "\n").encode():
        raise DeliveryError("VERSION does not match requested release")
    return expected


def fresh_safe_archive(expected, destination):
    """Create deployment input from entries already verified against the commit."""
    with tarfile.open(fileobj=destination, mode="w:gz") as target:
        for name, entry in expected.items():
            info = tarfile.TarInfo(name + ("/" if entry["kind"] == "dir" else ""))
            info.mode = (
                0o755 if entry["kind"] == "dir" or entry["mode"] & 0o111 else 0o644
            )
            info.type = tarfile.DIRTYPE if entry["kind"] == "dir" else tarfile.REGTYPE
            info.size = 0 if entry["kind"] == "dir" else len(entry["data"])
            target.addfile(
                info, None if entry["kind"] == "dir" else io.BytesIO(entry["data"])
            )


def installer_for_commit(version, commit):
    source = run(
        ["git", "show", f"{commit}:scripts/get-vesselstack.sh"]
    ).stdout.decode()
    if re.search(rf'^DEFAULT_VERSION="{re.escape(version)}"$', source, re.MULTILINE):
        return source.encode()
    baked = re.sub(
        r'^DEFAULT_VERSION=".*"$',
        f'DEFAULT_VERSION="{version}"',
        source,
        count=1,
        flags=re.MULTILINE,
    )
    if baked == source or not re.search(
        rf'^DEFAULT_VERSION="{re.escape(version)}"$', baked, re.MULTILINE
    ):
        raise DeliveryError(
            "pinned installer source has no replaceable DEFAULT_VERSION"
        )
    return baked.encode()


def verify_generated(version, commit):
    generated = ROOT / "generated"
    verify_assets(generated, version, commit)


def verify_assets(directory, version, commit):
    names = asset_names(version)
    paths = [directory / n for n in names]
    if any(not p.is_file() for p in paths):
        raise DeliveryError("required release asset is missing")
    check_checksum(paths[0], paths[1])
    check_checksum(paths[2], paths[3])
    if paths[2].read_bytes() != installer_for_commit(version, commit):
        raise DeliveryError("installer does not match pinned source")
    return paths[0], verify_package(paths[0], version, commit)


def trusted_tag(version):
    tag_ref = f"refs/tags/{version}"
    if (
        run(["git", "show-ref", "--verify", "--quiet", tag_ref], check=False).returncode
        != 0
    ):
        raise DeliveryError(f"local signed tag is missing: {version}")
    commit = out(["git", "rev-parse", f"{tag_ref}^{{commit}}"])
    run([str(ROOT / "scripts/verify-release-tag.sh"), version, "", commit])
    run(["git", "merge-base", "--is-ancestor", commit, "refs/remotes/origin/main"])
    return commit


def fetch_release(version, directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name in asset_names(version):
        run(
            [
                "gh",
                "release",
                "download",
                version,
                "--repo",
                REPO,
                "-p",
                name,
                "--dir",
                str(directory),
                "--clobber",
            ]
        )


def require_published(version):
    """Deployments may consume only a non-draft, non-prerelease release."""
    raw = out(
        [
            "gh",
            "release",
            "view",
            version,
            "--repo",
            REPO,
            "--json",
            "tagName,isDraft,isPrerelease",
        ]
    )
    import json

    try:
        state = json.loads(raw)
    except json.JSONDecodeError as e:
        raise DeliveryError("gh returned invalid release state") from e
    if state.get("tagName") != version:
        raise DeliveryError("release tagName does not exactly match requested tag")
    if state.get("isDraft") is not False or state.get("isPrerelease") is not False:
        raise DeliveryError("deploy requires a published stable release")


def build(_args):
    version = Path(ROOT / "VERSION").read_text().strip()
    commit = out(["git", "rev-parse", "HEAD"])
    env = dict(os.environ, VESSELSTACK_BUILD_REQUIRE_CLEAN="true")
    run([str(ROOT / "build-package.sh")], env=env, capture=False)
    verify_generated(version, commit)
    print(f"built and verified {version} ({commit})")


def verify(version):
    require_version_tag(version)
    with tempfile.TemporaryDirectory(prefix="vesselstack-release-") as d:
        commit = trusted_tag(version)
        fetch_release(version, Path(d))
        verify_assets(Path(d), version.lstrip("v"), commit)
    print(f"verified {version} ({commit})")


def deploy(version, host, apply=False, replace_candidate=None, check_host=False):
    require_version_tag(version)
    if not HOST_RE.fullmatch(host) or host.startswith("-"):
        raise DeliveryError("invalid host")
    if replace_candidate is not None and not replace_candidate:
        raise DeliveryError("replacement candidate SHA must not be empty")
    if check_host and not replace_candidate:
        raise DeliveryError("--check-host is only valid with --replace-candidate")
    if check_host and apply:
        raise DeliveryError("--check-host and --apply are mutually exclusive")
    require_published(version)
    commit = trusted_tag(version)
    with tempfile.TemporaryDirectory(prefix="vesselstack-deploy-") as d:
        fetch_release(version, Path(d))
        _, expected = verify_assets(Path(d), version.lstrip("v"), commit)
        if replace_candidate:
            if (
                not SHA_RE.fullmatch(replace_candidate)
                or replace_candidate != REPLACEMENT_OLD
            ):
                raise DeliveryError(
                    "replacement candidate SHA is not the pinned candidate"
                )
            before, after, expected = verify_replacement_candidate(
                version, commit, expected
            )
            if not check_host and not apply:
                print(
                    f"preview: verified replacement {version} ({commit}) for {host}; no SSH connection made"
                )
                return
            from deliver_remote import replace_candidate as replace_remote

            payload = None
            if apply:
                safe_pkg = io.BytesIO()
                fresh_safe_archive(expected, safe_pkg)
                payload = safe_pkg.getvalue()
            replace_remote(host, before, after, payload)
            print(f"replacement {'checked' if check_host else 'applied'} for {host}")
            return
        if not apply:
            print(
                f"preview: verified {version} ({commit}) for {host}; no SSH connection made"
            )
            return
        safe_pkg = io.BytesIO()
        fresh_safe_archive(expected, safe_pkg)
        from deliver_remote import apply_update

        apply_update(host, version.lstrip("v"), safe_pkg.getvalue())
        print(f"deployed {version} to {host}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="deliver.py", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    p = sub.add_parser("verify")
    p.add_argument("version")
    p = sub.add_parser(
        "deploy",
        allow_abbrev=False,
        help="verify a release and optionally apply it remotely",
    )
    p.add_argument("version")
    p.add_argument("host")
    p.add_argument("--replace-candidate", metavar="FULL_SHA")
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--apply", action="store_true")
    actions.add_argument("--check-host", action="store_true")
    args = parser.parse_args(argv)
    try:
        return {
            "build": build,
            "verify": lambda a: verify(a.version),
            "deploy": lambda a: deploy(
                a.version, a.host, a.apply, a.replace_candidate, a.check_host
            ),
        }[args.command](args)
    except subprocess.CalledProcessError:
        print("deliver: remote update command failed", file=sys.stderr)
        return 1
    except (DeliveryError, OSError, tarfile.TarError, ValueError) as e:
        print(f"deliver: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
