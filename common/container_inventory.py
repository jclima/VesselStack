"""Bounded, read-only Docker inventory for the owner-facing Containers view."""

from __future__ import annotations

import datetime as _dt
import json
import math
import re
from pathlib import Path
from typing import Any, Callable

from common import component_versions

Run = Callable[[list[str], int], tuple[int, str]]
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,254}(?::[A-Za-z0-9_.-]+)?$")
# Quote each field separately so arbitrary labels cannot inject rows or separators.
_INSPECT_FORMAT = (
    '[{{json .Id}},{{json .Name}},{{json .Config.Image}},{{json .State.Status}},'
    '{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},'
    '{{json .State.StartedAt}},{{json .RestartCount}},'
    '{{with index .Config "Labels"}}{{json (index . "com.docker.compose.project")}},'
    '{{json (index . "com.docker.compose.service")}},'
    '{{json (index . "com.vesselstack.addon")}}{{else}}null,null,null{{end}}]'
)
_STATS_FORMAT = "{{.ID}}\t{{.CPUPerc}}\t{{.MemUsage}}"


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _number(value: Any) -> float | None:
    try:
        return _finite(float(str(value).strip().rstrip("%")))
    except (TypeError, ValueError):
        return None


def _memory(value: Any) -> float | None:
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KiB|MiB|GiB)", str(value or ""), re.I)
    if not match:
        return None
    amount = float(match.group(1))
    multiplier = {"b": 1 / 1048576, "kib": 1 / 1024, "mib": 1, "gib": 1024}
    return _finite(round(amount * multiplier[match.group(2).lower()], 2))


def _resident_mb(cid: str, root: Path = Path("/")) -> float | None:
    """Pi kernels without memory accounting report 0B / 0B for every service.

    Sum resident process memory only for the exact Docker systemd scope.
    Shared pages can count more than once. Never report a partial sample.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", cid):
        return None
    scope = root / "sys/fs/cgroup/system.slice" / f"docker-{cid}.scope"
    try:
        with (scope / "cgroup.procs").open("rb") as stream:
            pids = stream.read(4097).split()
        if not pids or len(pids) > 256:
            return None
        total = 0
        for pid in set(pids):
            if not pid.isdigit():
                return None
            with (root / "proc" / pid.decode("ascii") / "status").open("rb") as status:
                rss = re.search(rb"(?m)^VmRSS:[ \t]+([0-9]+) kB$", status.read(8192))
            if not rss:
                return None
            total += int(rss[1])
        return round(total / 1024, 2) if total else None
    except (OSError, ValueError):
        return None


def _uptime(started: Any) -> int | None:
    try:
        when = _dt.datetime.fromisoformat(str(started).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=_dt.timezone.utc)
        return max(0, int((_dt.datetime.now(_dt.timezone.utc) - when).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _image(reference: str) -> tuple[str | None, str | None]:
    body, _, digest = reference.partition("@")
    if not _IMAGE.fullmatch(body) or (digest and not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        return None, None
    if ":" in body.rsplit("/", 1)[-1]:
        return body, body.rsplit(":", 1)[1]
    return (body + "@" + digest[:19], digest[:19]) if digest else (body, None)


def _newer(version: str | None, target: str | None) -> bool | None:
    # Compare only like-for-like stable tags, never sort an unknown version as zero.
    pattern = r"v?([0-9]+(?:\.[0-9]+){1,3})(-alpine|-debian)?"
    old = re.fullmatch(pattern, version or "")
    new = re.fullmatch(pattern, target or "")
    if not old or not new or old[2] != new[2]:
        return None
    return tuple(map(int, old[1].split("."))) < tuple(map(int, new[1].split(".")))


def _actions(component: dict[str, Any], state: str) -> list[str]:
    if not component.get("enabled"):
        return []
    if state == "running" and component.get("status") == "running":
        return ["restart", "stop"] + (["update"] if component.get("version_update") else [])
    if state in {"exited", "created"} and component.get("status") == "stopped":
        return ["start"]
    return []


def snapshot(settings: dict[str, str], components: list[dict[str, Any]], run: Run) -> dict[str, Any]:
    """Read one batch of metadata, then sample only running containers."""
    code, output = run(["docker", "ps", "--all", "--quiet", "--no-trunc"], 5)
    ids = output.split()
    if code or any(not re.fullmatch(r"[a-f0-9]{64}", cid) for cid in ids):
        raise RuntimeError("Cannot list containers")
    if not ids:
        return {"containers": []}
    code, output = run(["docker", "inspect", "--type", "container", "--format", _INSPECT_FORMAT, *ids], 8)
    if code:
        raise RuntimeError("Cannot inspect containers")
    rows = [json.loads(line) for line in output.splitlines()]
    if len(rows) != len(ids) or any(not isinstance(row, list) or len(row) != 10 for row in rows):
        raise ValueError("Incomplete Docker inventory")
    if {row[0] for row in rows} != set(ids):
        raise ValueError("Container list changed during inspection")
    running = [row[0] for row in rows if row[3] == "running"]
    stats = {}
    if running:
        code, output = run(["docker", "stats", "--no-stream", "--no-trunc", "--format", _STATS_FORMAT, *running], 7)
        if not code:
            for line in output.splitlines():
                fields = line.split("\t")
                if len(fields) == 3:
                    stats[fields[0]] = (_number(fields[1]), _memory(fields[2]))

    managed = {c["id"]: c for c in components if c.get("kind") == "container"}
    result = []
    for cid, raw_name, ref, state, health, started, restarts, project, service, addon in rows:
        name = raw_name.removeprefix("/")
        image, version = _image(ref)
        ident, group, label = None, "other", name
        actions, description = [], ""
        release = available = None
        expected = "vesselstack-" + (service or "")
        if service == "influxdb":
            expected = settings.get("INFLUXDB_CONTAINER_NAME") or expected
        if (project == "vesselstack" and service in managed and name == expected
                and service in component_versions.BY_ID and not addon):
            component = managed[service]
            ident, group, label = service, "core", component["label"]
            description = component.get("description", "")
            actions = _actions(component, state)
            default, release = _image(component_versions.default_reference(ident))
            if image and default and image.rpartition(":")[0] == default.rpartition(":")[0]:
                available = _newer(version, release)
        elif (addon in {"dockge", "uptime-kuma"} and service == addon
              and name == project == "vesselstack-addon-" + addon):
            ident, group = addon, "addon"
            label = "Dockge" if addon == "dockge" else "Uptime Kuma"
            description = "Optional app managed from Apps."
        cpu, memory = stats.get(cid, (None, None))
        estimated = False
        if state == "running" and memory == 0:
            memory = _resident_mb(cid)
            estimated = memory is not None
        result.append({
            "id": ident, "name": name, "label": label, "description": description, "group": group,
            "state": state, "health": health or None, "restarts": restarts,
            "disabled": bool(ident and managed.get(ident, {}).get("enabled") is False),
            "uptime_seconds": _uptime(started) if state == "running" else None,
            "cpu_percent": cpu, "memory_mb": memory, "memory_estimated": estimated, "image": image, "version": version,
            "release_version": release, "update_available": available, "actions": actions,
        })
    return {"containers": sorted(result, key=lambda row: row["label"].casefold())}
