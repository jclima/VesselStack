#!/usr/bin/env python3
"""Record the sign-in mode (easy|strict) in the installed settings files.

Usage: access_env.py ENV_FILE easy|strict [--lan]

ENV_FILE is config/vesselstack.env; control-panel.env and boat-chat.env beside it are updated when they exist.
--lan also moves a Control Panel that is unset or limited to this computer to 0.0.0.0; any other address is kept.
vesselstack.env is written last: its mode line marks the change as complete, so an interrupted run is retried.
A failed write puts the earlier files back. Nothing in the files is executed.
"""
from __future__ import annotations

import os
import re
import stat
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from common import env_file  # noqa: E402

MODE_KEY, HOST_KEY = "VESSELSTACK_ACCESS_MODE", "CONTROL_PANEL_HOST"


def local_only(host: str) -> bool:
    return not host or host == "localhost" or host == "::1" or host.startswith("127.")


def read(path: Path, *, root_owned: bool) -> tuple[bytes, os.stat_result]:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file")
    if root_owned and (info.st_uid not in (0, os.geteuid()) or stat.S_IMODE(info.st_mode) & 0o022):
        raise ValueError(f"{path} must be root-owned and not group or world writable")
    return path.read_bytes(), info


def edit(data: bytes, updates: dict[str, str]) -> bytes:
    lines = data.decode("utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for key, value in updates.items():
        pattern = re.compile(rf"\s*(?:export\s+)?{key}=")
        found = [index for index, line in enumerate(lines) if pattern.match(line)]
        if found:
            lines[found[0]] = f"{key}={value}"
            for index in reversed(found[1:]):
                del lines[index]
        else:
            lines.append(f"{key}={value}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def write(path: Path, data: bytes, info: os.stat_result) -> None:
    descriptor, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def apply(env_path: Path, mode: str, *, lan: bool = False) -> None:
    panel_path, chat_path = env_path.parent / "control-panel.env", env_path.parent / "boat-chat.env"
    main_data, main_info = read(env_path, root_owned=True)
    files: list[tuple[Path, bytes, os.stat_result]] = []
    if os.path.lexists(panel_path):
        files.append((panel_path, *read(panel_path, root_owned=True)))
    if os.path.lexists(chat_path):
        files.append((chat_path, *read(chat_path, root_owned=False)))
    files.append((env_path, main_data, main_info))
    host_updates: dict[str, str] = {}
    if lan:
        hosts = {}
        for path, data, _ in files:
            if path != chat_path:
                hosts[path] = {r.key: r.value for r in env_file.parse_all(data.decode("utf-8"))}.get(HOST_KEY, "")
        if local_only(hosts.get(panel_path) or hosts[env_path]):
            host_updates = {HOST_KEY: "0.0.0.0"}
    # Every new file is computed before the first write, so an unreadable one (not UTF-8) changes nothing.
    planned = [(path, edit(data, {MODE_KEY: mode, **(host_updates if path != chat_path else {})}), data, info)
               for path, data, info in files]
    done: list[tuple[Path, bytes, os.stat_result]] = []
    try:
        for path, new, data, info in planned:
            write(path, new, info)
            done.append((path, data, info))
    except Exception:
        for path, data, info in done:
            try:
                write(path, data, info)
            except Exception:  # keep putting the other files back
                print(f"Could not put back {path}", file=sys.stderr)
        raise


def main(argv: list[str]) -> int:
    lan = "--lan" in argv
    args = [item for item in argv if item != "--lan"]
    if len(args) != 2 or args[1] not in ("easy", "strict"):
        print("Usage: access_env.py ENV_FILE easy|strict [--lan]", file=sys.stderr)
        return 2
    try:
        apply(Path(args[0]), args[1], lan=lan)
    except (OSError, ValueError, env_file.EnvFileError) as exc:
        # Parser errors carry line numbers and codes only, never values.
        print(f"Could not record the sign-in mode; nothing was changed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
