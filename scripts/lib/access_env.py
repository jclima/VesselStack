#!/usr/bin/env python3
"""Record the sign-in mode (easy|strict) in the installed settings files.

Usage: access_env.py ENV_FILE easy|strict [--lan]
       access_env.py ENV_FILE report

report changes nothing: it prints "NAME easy|strict|unreadable" for each settings file, as the apps read it.

ENV_FILE is config/vesselstack.env; control-panel.env and boat-chat.env beside it are updated when they exist.
--lan also moves a Control Panel that is unset or limited to this computer to 0.0.0.0; any other address is kept.
vesselstack.env is written last: its mode line marks the change as complete, so an interrupted run is retried.
A failed or interrupted write (Ctrl-C, SIGTERM, SIGHUP unless it is ignored) puts the earlier files back. A kill or power cut cannot;
`vesselstackctl access status` then reports that the files disagree. Nothing in the files is executed.
"""
from __future__ import annotations

import os
import re
import signal
import stat
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from common import env_file  # noqa: E402

MODE_KEY, HOST_KEY = "VESSELSTACK_ACCESS_MODE", "CONTROL_PANEL_HOST"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def ignore_signals() -> None:
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)


def local_only(host: str) -> bool:
    return not host or host == "localhost" or host == "::1" or host.startswith("127.")


def read(path: Path, *, root_owned: bool) -> tuple[bytes, os.stat_result]:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file")
    if root_owned and (info.st_uid not in (0, os.geteuid()) or stat.S_IMODE(info.st_mode) & 0o022):
        raise ValueError(f"{path} must be root-owned and not group or world writable")
    return path.read_bytes(), info


def assignment(key: str) -> re.Pattern[str]:
    return re.compile(rf"\s*(?:export\s+)?{key}\s*=")


def recorded_mode(text: str) -> str:
    """"easy", "strict" or "unreadable". Line by line, as the services read it: a line the parser refuses is
    skipped unless it assigns the sign-in mode."""
    mode = "strict"
    for line in text.split("\n"):
        try:
            records = env_file.parse_all(line)
        except env_file.EnvFileError:
            if assignment(MODE_KEY).match(line):
                return "unreadable"
            continue
        for record in records:
            if record.key == MODE_KEY:
                mode = "easy" if record.value.strip().lower() == "easy" else "strict"
    return mode


def edit(data: bytes, updates: dict[str, str]) -> bytes:
    lines = data.decode("utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for key, value in updates.items():
        pattern = assignment(key)
        found = [index for index, line in enumerate(lines) if pattern.match(line)]
        if found:
            lines[found[0]] = f"{key}={value}"
            for index in reversed(found[1:]):
                del lines[index]
        else:
            lines.append(f"{key}={value}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def write(path: Path, data: bytes, info: os.stat_result) -> None:
    descriptor, temp = tempfile.mkstemp(prefix=f".access-env.{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    try:  # best effort: the new content is already in place
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    except OSError:
        pass


def report(env_path: Path) -> list[tuple[str, str]]:
    found = []
    for path in (env_path.parent / "control-panel.env", env_path.parent / "boat-chat.env", env_path):
        if path != env_path and not os.path.lexists(path):
            continue
        try:
            data, _ = read(path, root_owned=False)
            mode = recorded_mode(data.decode("utf-8"))
        except (OSError, ValueError):
            mode = "unreadable"
        found.append((path.name, mode))
    return found


def apply(env_path: Path, mode: str, *, lan: bool = False, exiting: bool = False) -> None:
    """Write the mode into every file, or none. Signals are ignored once the outcome is settled (all written, or
    being put back); ``exiting`` leaves them ignored, so that a late one cannot turn success into a failure."""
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
    handlers = {number: signal.getsignal(number) for number in SIGNALS}
    try:
        for path, new, data, info in planned:
            done.append((path, data, info))  # first: an interrupt may arrive just after the file was replaced
            write(path, new, info)
        ignore_signals()  # every file is written: the change stands
    except BaseException:
        ignore_signals()  # a second signal must not stop the files being put back
        stuck: list[Path] = []
        for path, data, info in done:
            try:
                if path.read_bytes() != data:
                    write(path, data, info)
            except Exception:  # keep putting the other files back
                stuck.append(path)
        for path in stuck:  # only now: the terminal may be gone
            try:
                print(f"Could not put back {path}", file=sys.stderr)
            except OSError:
                pass
        raise
    finally:
        if not exiting:
            for number, handler in handlers.items():
                if handler is not None:
                    signal.signal(number, handler)


def terminate(number: int, _frame: object) -> None:
    ignore_signals()
    raise SystemExit(128 + number)  # an exception, so that apply() puts the files back


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "report":
        for name, mode in report(Path(argv[0])):
            print(name, mode)
        return 0
    lan = "--lan" in argv
    args = [item for item in argv if item != "--lan"]
    if len(args) != 2 or args[1] not in ("easy", "strict"):
        print("Usage: access_env.py ENV_FILE easy|strict [--lan]", file=sys.stderr)
        return 2
    for number in SIGNALS:
        if signal.getsignal(number) != signal.SIG_IGN:  # as under nohup
            signal.signal(number, terminate)
    try:
        apply(Path(args[0]), args[1], lan=lan, exiting=True)
    except (OSError, ValueError, env_file.EnvFileError) as exc:
        # Parser errors carry line numbers and codes only, never values.
        print(f"Could not record the sign-in mode in the settings files: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
