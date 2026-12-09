#!/usr/bin/env python3
"""Install optional Home Assistant integrations without changing HA state.

The helper only stages code under ``custom_components``. It never writes
credentials, edits configuration.yaml, or replaces an integration a user has
already installed. The installer can call it while the Home Assistant
container is stopped, or it can be run manually against a config directory.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
from urllib.request import Request, urlopen


# Later releases require the Probatio validation engine from newer HA versions.
WYZE_VERSION = "0.1.41"
WYZE_URL = (
    "https://github.com/SecKatie/ha-wyzeapi/archive/refs/tags/"
    f"v{WYZE_VERSION}.tar.gz"
)
WYZE_SHA256 = "1faef3cc927bc239b062e65084e4667d744244759b9c8e5a54da1596093943a6"
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024


def _safe_member_name(name: str) -> bool:
    path = Path(name)
    return not path.is_absolute() and ".." not in path.parts


def _download(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "VesselStack Home Assistant integration installer"})
    with urlopen(request, timeout=20) as response:
        chunks = []
        size = 0
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > MAX_ARCHIVE_BYTES:
                raise RuntimeError("Wyze integration archive exceeds the 4 MiB limit")
            chunks.append(chunk)


def _extract_wyze(archive: bytes, destination: Path) -> None:
    if hashlib.sha256(archive).hexdigest() != WYZE_SHA256:
        raise RuntimeError("Wyze integration archive checksum did not match the pinned release")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = tar.getmembers()
        if any(not _safe_member_name(member.name) for member in members):
            raise RuntimeError("Wyze integration archive contains an unsafe path")
        prefix = f"ha-wyzeapi-{WYZE_VERSION}"
        manifest_name = f"{prefix}/custom_components/wyzeapi/manifest.json"
        if not any(member.name == manifest_name for member in members):
            prefix = None
        if prefix is None:
            raise RuntimeError("Wyze integration archive does not contain custom_components/wyzeapi")
        wanted = f"{prefix}/custom_components/wyzeapi/"
        for member in members:
            if member.name == wanted or not member.name.startswith(wanted):
                continue
            if not (member.isfile() or member.isdir()):
                raise RuntimeError("Wyze integration archive contains a link or special file")
            relative = Path(member.name[len(wanted) :])
            if not relative or not _safe_member_name(str(relative)):
                continue
            target = destination / relative
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise RuntimeError(f"could not read {member.name}")
                with target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o644)
        license_member = next((member for member in members if member.name == f"{prefix}/LICENSE"), None)
        if license_member is None or not license_member.isfile():
            raise RuntimeError("Wyze integration archive is missing its MIT LICENSE")
        source = tar.extractfile(license_member)
        if source is None:
            raise RuntimeError("could not read the Wyze LICENSE")
        with (destination / "LICENSE").open("xb") as output:
            shutil.copyfileobj(source, output)
        (destination / "LICENSE").chmod(0o644)
        manifest = destination / "manifest.json"
        if not manifest.is_file() or not (destination / "__init__.py").is_file() or not (destination / "config_flow.py").is_file():
            raise RuntimeError("Wyze integration archive did not produce manifest.json")
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        if metadata.get("domain") != "wyzeapi" or metadata.get("version") != WYZE_VERSION:
            raise RuntimeError("Wyze integration metadata did not match the pinned release")


def install_wyze(config_dir: Path, *, offline: bool) -> str:
    custom = config_dir / "custom_components"
    target = custom / "wyzeapi"
    if os.path.lexists(target):
        return "skipped existing custom_components/wyzeapi"
    if offline:
        return "skipped Wyze integration in offline mode"
    custom.mkdir(mode=0o755, parents=True, exist_ok=True)
    if custom.is_symlink():
        raise RuntimeError("Home Assistant custom_components is a symlink")
    with tempfile.TemporaryDirectory(prefix=".wyzeapi.", dir=custom) as staging:
        staged = Path(staging)
        _extract_wyze(_download(WYZE_URL), staged)
        try:
            os.rename(staged, target)
        except FileExistsError:
            return "skipped existing custom_components/wyzeapi"
    return f"installed Wyze {WYZE_VERSION}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config_dir", type=Path, help="Home Assistant /config directory")
    parser.add_argument("--offline", action="store_true", help="Do not download optional integrations")
    args = parser.parse_args()
    config_dir = args.config_dir.resolve()
    if not config_dir.is_dir():
        parser.error(f"Home Assistant config directory does not exist: {config_dir}")
    try:
        print(install_wyze(config_dir, offline=args.offline))
        print("Govee Bluetooth and Govee lights local are built into Home Assistant; add them from Settings > Devices & services > Add Integration.")
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(1, f"provision-ha-integrations: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
