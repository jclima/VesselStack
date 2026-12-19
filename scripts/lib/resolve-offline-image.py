#!/usr/bin/env python3
"""Resolve a release-pinned offline image to its local Docker config digest.

This helper is deliberately local-only.  It never asks Docker to pull an image
and it accepts a reference only when it is an exact key in offline-pins.json.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_CANONICAL = re.compile(r"^[^\s/@]+(?:/[^\s/@]+)*@sha256:[0-9a-f]{64}$")
_PLATFORMS = {"linux/arm64": "linux/arm64", "linux/arm64/v8": "linux/arm64", "linux/amd64": "linux/amd64"}
_INSPECT_FORMAT = "{{json .}}"


class ResolutionError(Exception):
    """A safe, user-facing resolution failure."""


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    """Run one Docker command without a shell, output, or network flags."""
    try:
        return subprocess.run(
            ["docker", *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResolutionError(f"Docker command failed: {exc}") from exc


def _normalise_platform(value: str) -> str:
    try:
        return _PLATFORMS[value.strip().lower()]
    except (KeyError, AttributeError):
        raise ResolutionError(f"unsupported platform: {value!r}")


def _docker_platform() -> str:
    result = _run("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    if result.returncode != 0:
        raise ResolutionError("could not determine Docker server platform")
    return _normalise_platform(result.stdout)


def _load_pins() -> dict[str, dict[str, str]]:
    path = Path(__file__).with_name("offline-pins.json")
    try:
        with path.open(encoding="utf-8") as stream:
            pins = json.load(stream)
    except (OSError, ValueError) as exc:
        raise ResolutionError(f"could not read trusted offline pins: {exc}") from exc
    if not isinstance(pins, dict):
        raise ResolutionError("trusted offline pins must be a JSON object")
    return pins


def _inspect(reference: str) -> tuple[dict[str, Any] | None, subprocess.CompletedProcess[str]]:
    result = _run("image", "inspect", "--format", _INSPECT_FORMAT, reference)
    if result.returncode != 0:
        return None, result
    try:
        document = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise ResolutionError(f"Docker returned invalid image metadata for {reference}") from exc
    if isinstance(document, list):
        if len(document) != 1 or not isinstance(document[0], dict):
            raise ResolutionError(f"Docker returned unexpected image metadata for {reference}")
        document = document[0]
    if not isinstance(document, dict):
        raise ResolutionError(f"Docker returned unexpected image metadata for {reference}")
    return document, result


def _metadata_matches(metadata: dict[str, Any], expected_id: str, platform: str, reference: str) -> None:
    if metadata.get("Id") != expected_id:
        raise ResolutionError(f"image ID does not match the release pin for {reference}")
    actual_platform = f"{metadata.get('Os', '')}/{metadata.get('Architecture', '')}"
    if _normalise_platform(actual_platform) != platform:
        raise ResolutionError(f"image platform does not match the release pin for {reference}")


def _index_metadata_matches(metadata: dict[str, Any], index_id: str, platform: str, reference: str) -> None:
    """Validate Docker 29's untagged manifest-index record after an offline load."""
    if metadata.get("Id") != index_id:
        raise ResolutionError(f"image index ID does not match the release pin for {reference}")
    descriptor = metadata.get("Descriptor")
    if not isinstance(descriptor, dict):
        raise ResolutionError(f"offline image index descriptor is missing for {reference}")
    if descriptor.get("digest") != index_id:
        raise ResolutionError(f"offline image index digest does not match the release pin for {reference}")
    if descriptor.get("mediaType") not in {
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    }:
        raise ResolutionError(f"offline image index media type is not trusted for {reference}")
    actual_platform = f"{metadata.get('Os', '')}/{metadata.get('Architecture', '')}"
    if _normalise_platform(actual_platform) != platform:
        raise ResolutionError(f"image platform does not match the release pin for {reference}")
    for key in ("RepoTags", "RepoDigests"):
        value = metadata.get(key)
        if value not in (None, []):
            raise ResolutionError(f"offline image index has unexpected {key} for {reference}")


def _repo_digest_matches(metadata: dict[str, Any], image: str) -> bool:
    repository, digest = image.rsplit("@", 1)
    # Strip the optional tag, retaining a registry port when present.
    last_slash = repository.rfind("/")
    colon = repository.rfind(":")
    if colon > last_slash:
        repository = repository[:colon]

    def forms(value: str) -> set[str]:
        result = {value}
        if "." not in value.split("/", 1)[0] and ":" not in value.split("/", 1)[0]:
            result.add("docker.io/" + value)
            if "/" not in value:
                result.add("docker.io/library/" + value)
        return result

    allowed = forms(repository)
    repo_digests = metadata.get("RepoDigests")
    if not isinstance(repo_digests, list):
        return False
    for candidate in repo_digests:
        if not isinstance(candidate, str) or "@" not in candidate:
            continue
        candidate_repo, candidate_digest = candidate.rsplit("@", 1)
        if candidate_digest == digest and candidate_repo in allowed:
            return True
    return False


def resolve(image: str, platform: str | None = None) -> str:
    if not isinstance(image, str) or not _CANONICAL.fullmatch(image):
        raise ResolutionError("IMAGE must be an exact canonical reference with a sha256 digest")
    selected_platform = _normalise_platform(platform) if platform is not None else _docker_platform()

    pins = _load_pins()
    entry = pins.get(image)
    if not isinstance(entry, dict):
        raise ResolutionError("image is not present in the trusted offline pins")
    expected_id = entry.get(selected_platform)
    if not isinstance(expected_id, str) or not _DIGEST.fullmatch(expected_id):
        raise ResolutionError("trusted offline pin has no valid config digest for this platform")

    # Containerd-backed Docker reports the manifest/index digest as .Id when
    # inspecting the canonical reference.  Prefer that path when available;
    # it also proves the exact repository digest, without requiring a config
    # object lookup that may not be addressable by the index ID.
    canonical_metadata, canonical_result = _inspect(image)
    if canonical_result.returncode == 0:
        if canonical_metadata is None:
            raise ResolutionError("canonical image metadata is unavailable")
        actual_platform = f"{canonical_metadata.get('Os', '')}/{canonical_metadata.get('Architecture', '')}"
        if _normalise_platform(actual_platform) != selected_platform:
            raise ResolutionError(f"image platform does not match the release pin for {image}")
        # Containerd may expose the manifest/index digest as .Id while the
        # trusted platform pin records the native config digest.
        index_id = image.rsplit("@", 1)[1]
        if canonical_metadata.get("Id") not in {expected_id, index_id}:
            raise ResolutionError(f"image ID does not match the release pin for {image}")
        if not _repo_digest_matches(canonical_metadata, image):
            raise ResolutionError(f"canonical image digest does not match the release pin for {image}")
        # Keep the exact canonical reference for containerd-backed callers;
        # its .Id may be a manifest/index digest rather than a config digest.
        return image

    # Classic Docker image stores may not retain the digest-qualified canonical
    # reference after `docker load`. Resolve by the immutable config ID as a
    # strict fallback; a mismatched ID or platform is never accepted.
    metadata, result = _inspect(expected_id)
    if result.returncode == 0 and metadata is not None:
        _metadata_matches(metadata, expected_id, selected_platform, expected_id)
        return expected_id

    # Docker 29 can retain only the trusted manifest index after an offline
    # load. Try that exact digest only after both canonical and config-ID
    # lookups were unavailable. A mismatched successful lookup never reaches
    # this fallback.
    index_id = image.rsplit("@", 1)[1]
    index_metadata, index_result = _inspect(index_id)
    if index_result.returncode != 0 or index_metadata is None:
        raise ResolutionError("the pinned image config or manifest index is not loaded locally")
    _index_metadata_matches(index_metadata, index_id, selected_platform, image)
    return index_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", metavar="IMAGE")
    parser.add_argument("--platform")
    args = parser.parse_args(argv)
    try:
        print(resolve(args.image, args.platform))
    except ResolutionError as exc:
        print(f"resolve-offline-image: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
