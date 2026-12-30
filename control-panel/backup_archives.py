"""Read and remove archive pairs in private backup folders without following links."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import heapq
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile

_NAME = re.compile(r"vesselstack-(scheduled-|pre-update-)?[0-9]{8}T[0-9]{6}(?:[0-9]{9})?Z(?:-[0-9]+){0,2}\.tar\.gz")
_MAX_ARCHIVES = 500


@contextmanager
def _directory(path):
    # Walk from / by descriptor. An unmount or path replacement must not
    # redirect a pending download or deletion into the underlying folder.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise PermissionError
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise PermissionError
        if info.st_mode & 0o022:
            raise PermissionError
        yield fd
    finally:
        os.close(fd)


def _identity(fd, name, pair):
    directory = os.fstat(fd)
    key = [directory.st_dev, directory.st_ino, name]
    for info in pair:
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise PermissionError
        key.extend([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns])
    return hashlib.sha256(repr(key).encode()).hexdigest()


def _pair(fd, name):
    return tuple(os.stat(n, dir_fd=fd, follow_symlinks=False) for n in (name, name + ".sha256"))


def _rows(fd, location):
    with os.scandir(fd) as entries:
        for entry in entries:
            match = _NAME.fullmatch(entry.name)
            if not match:
                continue
            try:
                pair = _pair(fd, entry.name)
                identity = _identity(fd, entry.name, pair)
            except OSError:
                continue
            yield dict(id=identity, filename=entry.name, kind=(match[1] or "manual-").rstrip("-"),
                       created_at=int(pair[0].st_mtime), size_bytes=pair[0].st_size, location=location)


def _folders(folder, system_folder, mounted):
    if mounted or folder == system_folder:
        yield folder, "system" if folder == system_folder else "drive"
    if folder != system_folder:
        yield system_folder, "system"


def inventory(folder: Path, system_folder: Path, mounted: bool) -> dict:
    rows = []
    free = total = None
    order = lambda row: (row["created_at"], row["filename"])
    for path, location in _folders(folder, system_folder, mounted):
        try:
            with _directory(path) as fd:
                rows.extend(heapq.nlargest(_MAX_ARCHIVES + 1, _rows(fd, location), key=order))
                if path == folder:
                    usage = shutil.disk_usage(fd)
                    free, total = usage.free, usage.total
        except OSError:
            continue
    rows.sort(key=order, reverse=True)
    return dict(free_bytes=free, total_bytes=total, archives=rows[:_MAX_ARCHIVES],
                truncated=len(rows) > _MAX_ARCHIVES)


class Archive:
    def __init__(self, path, fd, handle, manifest, identity):
        self.path, self.fd, self.file = path, fd, handle
        self.identity = identity
        self.size_bytes = os.fstat(handle.fileno()).st_size
        self.checksum = manifest.read(65).split()[:1]

    def check_identity(self):
        if _identity(self.fd, self.path.name, _pair(self.fd, self.path.name)) != self.identity:
            raise FileNotFoundError

    def verify(self):
        self.file.seek(0)
        digest = hashlib.sha256()
        while chunk := self.file.read(1024 * 1024):
            digest.update(chunk)
        self.file.seek(0)
        self.check_identity()
        return self.checksum == [digest.hexdigest().encode()]

    def export(self, stream):
        # Already compressed. Stream the archive and a portable relative sidecar.
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as bundle:
            with bundle.open(self.path.name, "w", force_zip64=True) as output:
                shutil.copyfileobj(self.file, output, length=256 * 1024)
            self.check_identity()
            bundle.writestr(self.path.name + ".sha256", self.checksum[0] + b"  " + self.path.name.encode() + b"\n")

    def delete(self):
        self.check_identity()
        os.unlink(self.path.name, dir_fd=self.fd)
        os.unlink(self.path.name + ".sha256", dir_fd=self.fd)


@contextmanager
def open_archive(folder: Path, system_folder: Path, mounted: bool, archive_id: str):
    if not re.fullmatch("[a-f0-9]{64}", archive_id):
        raise FileNotFoundError
    for directory, location in _folders(folder, system_folder, mounted):
        found = False
        try:
            with _directory(directory) as fd:
                for row in _rows(fd, location):
                    if row["id"] != archive_id:
                        continue
                    found = True
                    name = row["filename"]
                    def opener(path, flags):
                        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                    with open(name, "rb", opener=opener) as handle, open(name + ".sha256", "rb", opener=opener) as manifest:
                        pair = os.fstat(handle.fileno()), os.fstat(manifest.fileno())
                        if _identity(fd, name, pair) != archive_id:
                            raise FileNotFoundError
                        yield Archive(directory / name, fd, handle, manifest, archive_id)
                        return
        except OSError:
            if found:
                raise
    raise FileNotFoundError
