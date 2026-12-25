"""Shared helper: publish an owner data file the way a release does (no committed databases)."""
import contextlib
import io
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import owner_store


def publish(path: Path) -> Path:
    """Create an empty owner file at ``path`` through the real import."""
    with contextlib.redirect_stderr(io.StringIO()):
        owner_store.ensure_imported(path, Path(path).parent / "no-legacy.sqlite")
    return Path(path)


def isolate(test, directory) -> Path:
    """Point the legacy and owner files into ``directory`` and publish the owner file."""
    base = Path(directory)
    patcher = mock.patch.dict(os.environ, {"BOAT_CHAT_MEMORY_DB": str(base / "legacy.sqlite"),
                                           "BOAT_CHAT_OWNER_DB": str(base / "owner.sqlite")})
    patcher.start()
    test.addCleanup(patcher.stop)
    return publish(base / "owner.sqlite")
