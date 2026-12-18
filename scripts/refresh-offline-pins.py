#!/usr/bin/env python3
"""Refresh the platform config-digest lock for the release-time images.

The index and each selected child manifest are obtained as raw bytes so the
digest checks cannot accidentally validate a re-serialized JSON document.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "scripts/lib/offline-pins.json"
REFERENCES = (
    ROOT / "templates/compose.yml",
    ROOT / "install.sh",
    ROOT / "scripts/lib/apps-addons.sh",
    ROOT / "scripts/prepare-offline-bundle.sh",
)
IMAGE_RE = re.compile(
    r"(?P<repo>[A-Za-z0-9._/-]+):"
    r"(?:\$\{[^:}]+:-)?(?P<tag>[A-Za-z0-9._-]+)@"
    r"(?P<digest>sha256:[0-9a-f]{64})"
)
REQUIRED = frozenset({
    "ghcr.io/gethomepage/homepage",
    "golang",
    "louislam/dockge",
    "louislam/uptime-kuma",
})


def image_references() -> list[str]:
    found: dict[str, str] = {}
    for path in REFERENCES:
        for match in IMAGE_RE.finditer(path.read_text(encoding="utf-8")):
            repo = match.group("repo")
            # golang is the only unqualified reference and is intentionally
            # preserved as written for Docker's default registry.
            if repo in REQUIRED:
                reference = f"{repo}:{match.group('tag')}@{match.group('digest')}"
                found.setdefault(repo, reference)
                if found[repo] != reference:
                    raise SystemExit(f"conflicting pinned references for {repo}")
    missing = REQUIRED - found.keys()
    if missing:
        raise SystemExit(f"missing pinned references: {', '.join(sorted(missing))}")
    return [found[repo] for repo in sorted(REQUIRED)]


def raw_manifest(reference: str) -> bytes:
    command = ["docker", "buildx", "imagetools", "inspect", "--raw", reference]
    try:
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise SystemExit("docker is required to refresh offline pins") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(f"failed to inspect {reference}: {detail}") from exc
    return result.stdout


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def digest(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise SystemExit(f"{label} is not a sha256 digest")
    return value


def decode(data: bytes, label: str) -> dict:
    try:
        value = json.loads(data)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"{label} is not a JSON object")
    return value


def platform_config(reference: str, pinned: str, platform: str, variant: str | None) -> str:
    index_raw = raw_manifest(f"{reference.split('@', 1)[0]}@{pinned}")
    if sha256(index_raw) != pinned:
        raise SystemExit(f"raw index digest changed for {reference}: expected {pinned}, got {sha256(index_raw)}")
    index = decode(index_raw, f"index for {reference}")
    manifests = index.get("manifests")
    if not isinstance(manifests, list):
        raise SystemExit(f"{reference} does not contain a multi-platform index")
    matches = []
    for descriptor in manifests:
        if not isinstance(descriptor, dict):
            continue
        platform_info = descriptor.get("platform")
        if not isinstance(platform_info, dict):
            continue
        if platform_info.get("os") != "linux" or platform_info.get("architecture") != platform:
            continue
        # Registries commonly omit the default arm64 v8 variant. Accept that
        # spelling as equivalent to an explicit v8, while still rejecting
        # non-default variants and duplicate descriptors.
        actual_variant = platform_info.get("variant")
        if variant is None:
            if actual_variant is not None:
                continue
        elif actual_variant not in (None, variant):
            continue
        matches.append(descriptor)
    if len(matches) != 1:
        raise SystemExit(f"{reference} has {len(matches)} {platform}{('/' + variant) if variant else ''} descriptors")
    child_digest = digest(matches[0].get("digest"), f"{reference} {platform} child")
    child_raw = raw_manifest(f"{reference.split('@', 1)[0]}@{child_digest}")
    if sha256(child_raw) != child_digest:
        raise SystemExit(f"raw child digest changed for {reference} {platform}")
    child = decode(child_raw, f"child manifest for {reference} {platform}")
    config = child.get("config")
    if not isinstance(config, dict):
        raise SystemExit(f"{reference} {platform} child has no config descriptor")
    return digest(config.get("digest"), f"{reference} {platform} config")


def generate() -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for reference in image_references():
        pinned = reference.rsplit("@", 1)[1]
        result[reference] = {
            "linux/arm64": platform_config(reference, pinned, "arm64", "v8"),
            "linux/amd64": platform_config(reference, pinned, "amd64", None),
        }
    return dict(sorted(result.items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="regenerate in memory and fail if the lock differs")
    args = parser.parse_args()
    generated = json.dumps(generate(), indent=2, sort_keys=True) + "\n"
    if args.check:
        try:
            current = OUTPUT.read_text(encoding="utf-8")
        except FileNotFoundError:
            current = ""
        if current != generated:
            print(f"{OUTPUT} is stale; run {Path(__file__).name}", file=sys.stderr)
            return 1
        return 0
    OUTPUT.write_text(generated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
