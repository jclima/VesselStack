"""Hand a private, authenticated copy to the existing transactional restore command."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

STATE = Path("/var/lib/vesselstack")
# Keep this outside the vesselstack-* lifecycle namespace: restore quiescing
# stops matching units, and must not kill its own worker.
UNIT = "run-vesselstack-panel-recovery.service"
HOMEPAGE_UNIT = "vesselstack-homepage-refresh.service"


def _unit_active(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=3, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _restart_homepage_if_needed(was_active: bool) -> bool:
    """Restore a pre-existing homepage oneshot after its journal is retired."""
    if not was_active:
        return True
    if (STATE / "restore" / "current").exists():
        return False
    try:
        loaded = subprocess.run(["systemctl", "show", "-p", "LoadState", "--value", HOMEPAGE_UNIT],
                                timeout=3, check=False, capture_output=True, text=True)
        if loaded.returncode != 0 or loaded.stdout.strip() != "loaded":
            return False
        for attempt in range(2):
            # A normal start waits for readiness. --wait would wait for this persistent unit to stop.
            started = subprocess.run(["systemctl", "start", HOMEPAGE_UNIT], timeout=310, check=False)
            if started.returncode == 0 and _unit_active(HOMEPAGE_UNIT):
                return True
            if attempt == 0:
                failed = subprocess.run(["systemctl", "is-failed", "--quiet", HOMEPAGE_UNIT], timeout=3, check=False)
                if failed.returncode != 0:
                    break
        return False
    except (OSError, subprocess.TimeoutExpired):
        return False


def receipt(name: str) -> str | None:
    """The digest comes from the controller's tar stream, never the removable drive."""
    path = STATE / "backup-receipts" / name
    try:
        for item in (STATE, path.parent, path):
            info = item.lstat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                return None
        if not stat.S_ISREG(info.st_mode) or info.st_size != 65:
            return None
        digest = path.read_text(encoding="ascii").strip()
        return digest if re.fullmatch("[a-f0-9]{64}", digest) else None
    except (OSError, UnicodeError):
        return None


def state() -> str | None:
    try:
        result = (STATE / "panel-restore-result").read_text().strip()
        if result == "running":
            active = subprocess.run(["systemctl", "is-active", "--quiet", UNIT], timeout=3, check=False)
            return "running" if active.returncode == 0 else "failed"
        return result if result in {"attention", "failed", "succeeded"} else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def stage(archive) -> Path:
    expected = receipt(archive.path.name)
    if not expected:
        raise ValueError("This copy has no local backup record. Restore it from the boat computer.")
    if shutil.disk_usage(STATE).free < archive.size_bytes + 256 * 1024**2:
        raise ValueError("Free up space on the boat computer before recovering this backup.")
    directory = Path(tempfile.mkdtemp(prefix="panel-recovery-", dir=STATE))
    try:
        target = directory / archive.path.name
        digest = hashlib.sha256()
        archive.file.seek(0)
        with target.open("xb") as output:
            remaining = archive.size_bytes
            while remaining:
                chunk = archive.file.read(min(1024**2, remaining))
                if not chunk:
                    raise ValueError("The drive disconnected. Reconnect it and try again.")
                output.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("This copy does not match the boat computer’s backup record. Choose another backup.")
        (directory / (target.name + ".sha256")).write_text(f"{expected}  {target.name}\n")
        return target
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def launch(target: Path, controller: Path, root: Path, env_file: Path) -> None:
    # The controller takes the lifecycle lock itself and can restart this panel.
    # Keep the worker in a separate unit and pass only server-selected paths.
    try:
        subprocess.run([
            "systemd-run", "--quiet", "--collect", "--service-type=exec", "--unit=" + UNIT,
            "--property=UMask=0077", "/usr/bin/python3", "-I", str(Path(__file__).resolve()),
            str(target), str(controller), str(root), str(env_file),
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as exc:
        shutil.rmtree(target.parent, ignore_errors=True)
        raise ValueError("Recovery could not start. Check for another active recovery.") from exc


def run(target: Path, controller: str, root: str, env_file: str) -> int:
    if target.parent.parent != STATE or not target.parent.name.startswith("panel-recovery-"):
        raise ValueError("Invalid recovery folder")
    result = STATE / "panel-restore-result"
    result.write_text("running")
    code = 1
    homepage_was_active = _unit_active(HOMEPAGE_UNIT)
    outcome = "failed"
    try:
        code = subprocess.run([controller, "restore", str(target), "--yes"],
                              env=dict(os.environ, VESSELSTACK_ROOT=root, VESSELSTACK_ENV=env_file),
                              stdin=subprocess.DEVNULL, check=False).returncode
        if code == 0:
            outcome = "succeeded" if _restart_homepage_if_needed(homepage_was_active) else "attention"
        return code
    finally:
        shutil.rmtree(target.parent, ignore_errors=True)
        result.write_text(outcome)


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]), *sys.argv[2:]))
