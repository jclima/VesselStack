#!/usr/bin/env python3
"""Fail-closed 0.15.0 replacement guard for the Raspberry Pi updater."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path("/opt/vesselstack")
ACTIVE_CTL = Path("/usr/local/sbin/vesselstackctl")
VERSION = "0.15.0"
WATCHDOG_CTL_SHA256 = "97b4674775d0efbfdb18185f8bb87f48cf26a69af369ef25263389e54cb9bf7d"
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class GuardError(RuntimeError):
    pass


def _fail(message: str):
    raise GuardError(message)


def _manifest(value):
    if not isinstance(value, dict) or not value:
        _fail("manifest is not a non-empty object")
    out = {}
    for key, digest in value.items():
        if (
            not isinstance(key, str)
            or not key
            or "\\" in key
            or Path(key).is_absolute()
            or ".." in Path(key).parts
        ):
            _fail("manifest contains an unsafe path")
        if not isinstance(digest, str) or not HEX64.fullmatch(digest.lower()):
            _fail("manifest contains an invalid hash")
        out[key] = digest.lower()
    return out


def _digest(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _safe_file(path: Path, boundary: Path | None = None):
    path = Path(path)
    if path.is_symlink():
        _fail(f"symlink is not trusted: {path}")
    try:
        st = path.lstat()
    except OSError:
        _fail(f"missing trusted file: {path}")
    if not stat.S_ISREG(st.st_mode):
        _fail(f"trusted path is not a file: {path}")
    cur = path.parent
    while True:
        try:
            if stat.S_ISLNK(cur.lstat().st_mode):
                _fail(f"symlink parent is not trusted: {cur}")
        except OSError:
            _fail(f"missing trusted parent: {cur}")
        if boundary is not None and cur == boundary:
            break
        if cur == cur.parent:
            break
        cur = cur.parent
    return path


def _safe_candidate(path: Path, boundary: Path):
    path = Path(path)
    if path.is_symlink():
        _fail(f"symlink is not trusted: {path}")
    cur = path.parent
    while True:
        try:
            if stat.S_ISLNK(cur.lstat().st_mode):
                _fail(f"symlink parent is not trusted: {cur}")
        except FileNotFoundError:
            pass
        except OSError:
            _fail(f"cannot inspect target path: {cur}")
        if cur == boundary:
            break
        if cur == cur.parent:
            _fail(f"target path escaped trusted root: {path}")
        cur = cur.parent
    return path


def _installer_path(relative: str):
    if relative.startswith("installer/"):
        _fail("manifest paths must be relative to installer")
    return _safe_file(ROOT / "installer" / relative, ROOT)


def _active_path(relative: str):
    if relative.startswith("installer/"):
        _fail("manifest paths must be relative to installer")
    return ACTIVE_CTL if relative == "scripts/vesselstackctl" else ROOT / relative


def _check_hash(path: Path, expected: str, boundary: Path | None = None):
    _safe_file(path, boundary)
    if _digest(path) != expected:
        _fail(f"hash mismatch: {path}")


def _version():
    _safe_file(ACTIVE_CTL, ACTIVE_CTL.parent)
    for pending in (
        ROOT / "config/install-in-progress",
        ROOT / "restore/current",
        Path("/var/lib/vesselstack/restore/current"),
    ):
        if pending.exists() or pending.is_symlink():
            _fail("an interrupted installation or restore is pending")
    try:
        result = subprocess.run(
            [str(ACTIVE_CTL), "version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except OSError:
        _fail("could not run vesselstackctl version")
    text = (result.stdout + result.stderr).decode("utf-8", "replace")
    if result.returncode or re.search(
        r"install-in-progress|installation incomplete|installation did not finish|restore did not finish|restore pending",
        text,
        re.IGNORECASE,
    ):
        _fail("vesselstackctl reports an interrupted installation or restore")
    installed = re.findall(
        r"^VesselStack installed:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$", text, re.MULTILINE
    )
    source = re.findall(
        r"^vesselstackctl source:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$", text, re.MULTILINE
    )
    if installed != [VERSION] or source != [VERSION]:
        _fail(f"installed VesselStack is not {VERSION}")
    return text


def _check_before(before):
    for rel, digest in before.items():
        _check_hash(_installer_path(rel), digest, ROOT)
    ctl = before.get("scripts/vesselstackctl")
    if not ctl:
        _fail("before manifest does not contain scripts/vesselstackctl")
    active_ctl = _digest(_safe_file(ACTIVE_CTL, ACTIVE_CTL.parent))
    if active_ctl not in (ctl, WATCHDOG_CTL_SHA256):
        _fail("active vesselstackctl is not the installed controller")
    for rel in (
        "control-panel/app.py",
        "common/lifecycle_lock.py",
        "common/env_file.py",
    ):
        expected = before.get(rel)
        if not expected or _digest(_safe_file(_active_path(rel), ROOT)) != expected:
            _fail(f"active {rel} does not match the installed source")
    _version()


def _check_target_absence(before, after):
    for rel in after:
        if rel in before:
            continue
        target = _safe_candidate(ROOT / "installer" / rel, ROOT)
        if target.exists() or target.is_symlink():
            _fail(f"target-only file already exists: {target}")


def _load_backup():
    env = ROOT / "config/vesselstack.env"
    _safe_file(env, ROOT)
    helper = _installer_path("common/env_file.py")
    code = "import json,runpy,sys; ns=runpy.run_path(sys.argv[1]); values={r.key:r.value for r in ns['load'](sys.argv[2])}; print(json.dumps({k:values.get(k,'') for k in ('VESSELSTACK_BACKUP','VESSELSTACK_BACKUP_ALLOW_UNMOUNTED')}))"
    result = subprocess.run(
        ["python3", "-I", "-B", "-c", code, str(helper), str(env)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        _fail("VesselStack settings could not be read safely")
    try:
        values = json.loads(result.stdout.decode())
    except (ValueError, UnicodeDecodeError):
        _fail("VesselStack settings could not be read safely")
    value = values.get("VESSELSTACK_BACKUP", "")
    if not value:
        _fail("VESSELSTACK_BACKUP is missing")
    return Path(value), values.get("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED", "")


def _check_backup():
    value, setting = _load_backup()
    if (
        setting.lower() == "true"
        or os.environ.get("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED", "").lower() == "true"
    ):
        _fail("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true is not accepted")
    if (
        ".." in value.parts
        or not value.is_absolute()
        or len(value.parts) < 3
        or value.parts[1] not in ("media", "mnt")
    ):
        _fail("VESSELSTACK_BACKUP must be an absolute /media/NAME or /mnt/NAME path")
    mount = Path("/") / value.parts[1] / value.parts[2]
    current = Path("/")
    for part in value.parts[1:]:
        current /= part
        if current.is_symlink():
            _fail("backup path contains a symlink")
    if not os.path.ismount(mount):
        _fail("backup drive is not mounted; connect it before updating")
    if hasattr(os, "statvfs") and os.statvfs(mount).f_flag & getattr(
        stat, "ST_RDONLY", 1
    ):
        _fail("backup drive is read-only")
    if os.stat(mount).st_dev == os.stat(ROOT).st_dev:
        _fail("backup path is on the system device")
    if not value.exists() or not value.is_dir():
        _fail("backup directory is missing")
    if os.stat(value).st_dev != os.stat(mount).st_dev:
        _fail("backup path redirects to a different device")


def check(before, after):
    before, after = _manifest(before), _manifest(after)
    if before == after:
        _fail("replacement is a no-op")
    _check_before(before)
    _check_target_absence(before, after)
    print("candidate guard: installed 0.15.0 and active source matched", flush=True)
    _check_backup()
    return True


def apply(before, after, release):
    before, after = _manifest(before), _manifest(after)
    fd_text = os.environ.get("VESSELSTACK_LIFECYCLE_LOCK_FD", "")
    if not fd_text.isdigit():
        _fail("apply requires an inherited lifecycle lock descriptor")
    fd = int(fd_text)
    try:
        os.fstat(fd)
    except OSError:
        _fail("inherited lifecycle lock descriptor is invalid")
    release = Path(release)
    if release.is_symlink() or not release.is_dir():
        _fail("release path is not a directory")
    check(before, after)
    env = dict(os.environ)
    env["VESSELSTACK_LIFECYCLE_LOCK_FD"] = str(fd)
    result = subprocess.run(
        [str(ACTIVE_CTL), "update", str(release)],
        stdin=subprocess.DEVNULL,
        pass_fds=(fd,),
        env=env,
        check=False,
    )
    if result.returncode:
        _fail("vesselstackctl update failed")
    _check_after(after)
    return True


def _check_after(after):
    for rel, digest in after.items():
        _check_hash(_installer_path(rel), digest, ROOT)
    panel = after.get("control-panel/app.py")
    lifecycle = after.get("common/lifecycle_lock.py")
    ctl = after.get("scripts/vesselstackctl")
    if not panel or _digest(_safe_file(ROOT / "control-panel/app.py", ROOT)) != panel:
        _fail("active control panel does not match the release")
    if (
        not lifecycle
        or _digest(_safe_file(ROOT / "common/lifecycle_lock.py", ROOT)) != lifecycle
    ):
        _fail("active lifecycle lock helper does not match the release")
    if not ctl or _digest(_safe_file(ACTIVE_CTL, ACTIVE_CTL.parent)) != ctl:
        _fail("active vesselstackctl does not match the release")
    _version()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(argv) < 3 or argv[2] not in ("check", "apply"):
            raise GuardError(
                "usage: candidate_guard.py BEFORE AFTER check|apply [RELEASE]"
            )
        before, after = json.loads(argv[0]), json.loads(argv[1])
        if argv[2] == "check":
            check(before, after)
        elif len(argv) != 4:
            raise GuardError("apply requires RELEASE")
        else:
            apply(before, after, argv[3])
        return 0
    except (GuardError, OSError, ValueError, json.JSONDecodeError) as e:
        print(f"candidate guard: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
