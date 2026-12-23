#!/usr/bin/env python3
"""The container components VesselStack runs, their release defaults and version rules.

Data and small pure functions only (standard library, runnable with ``python3 -I``).
Each component has one setting in the settings file. An EMPTY setting means "follow the
release default"; a non-empty value is an owner override and is kept across updates.
The image repository is fixed here (except AIS_IMAGE, which stays a full reference), so
a value can never name another registry or repository.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass

try:  # package import (common.X) ...
    from . import env_file as _env_file
except ImportError:  # ... or run as a script / imported by file name (python3 -I common/X.py): load the sibling by path
    import importlib.util as _ilu
    import sys as _sys
    _spec = _ilu.spec_from_file_location("vesselstack_env_file", os.path.join(os.path.dirname(os.path.abspath(__file__)), "env_file.py"))
    _env_file = _sys.modules.get("vesselstack_env_file") or _ilu.module_from_spec(_spec)
    _sys.modules["vesselstack_env_file"] = _env_file
    if not hasattr(_env_file, "parse_all"):
        _spec.loader.exec_module(_env_file)


@dataclass(frozen=True)
class Component:
    id: str
    label: str
    setting: str
    repository: str
    default: str          # value of the setting at the release default (a full reference for ais-catcher)
    example: str          # a valid example for messages
    pattern: str          # regular expression the tag (without digest) must match
    one_way: bool         # holds data that a newer version may upgrade one way
    service: str          # docker compose service name
    min_minor: int | None = None    # for the major.minor rules: lowest accepted minor
    major: int | None = None


COMPONENTS: tuple[Component, ...] = (
    Component("signalk", "Signal K", "SIGNALK_VERSION", "cr.signalk.io/signalk/signalk-server", "v2.27.0", "v2.28.0",
              r"v?2\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9.]+)?", True, "signalk"),
    Component("ais-catcher", "AIS-catcher", "AIS_IMAGE", "ghcr.io/jvde-github/ais-catcher", "ghcr.io/jvde-github/ais-catcher:v0.70",
              "ghcr.io/jvde-github/ais-catcher:v0.71", r".*[0-9].*", False, "ais-catcher"),
    Component("nodered", "Node-RED", "NODERED_VERSION", "nodered/node-red", "5.0.9-debian", "5.0.10-debian",
              r"5\.[0-9]+\.[0-9]+-debian", True, "nodered"),
    Component("homeassistant", "Home Assistant", "HOMEASSISTANT_VERSION", "homeassistant/home-assistant", "2026.6.4", "2026.7.0",
              r"20[0-9]{2}\.[0-9]{1,2}\.[0-9]+", True, "homeassistant"),
    Component("influxdb", "InfluxDB", "INFLUXDB_VERSION", "influxdb", "2.9.1", "2.9.2",
              r"2\.[0-9]+\.[0-9]+", True, "influxdb"),
    Component("grafana", "Grafana", "GRAFANA_VERSION", "grafana/grafana", "13.0.1", "13.0.2",
              r"13\.[0-9]+\.[0-9]+", True, "grafana"),
    Component("prometheus", "Prometheus", "PROMETHEUS_VERSION", "prom/prometheus", "v2.55.0", "v2.55.1",
              r"v2\.[0-9]+\.[0-9]+", False, "prometheus"),
    Component("node-exporter", "Node exporter", "NODE_EXPORTER_VERSION", "quay.io/prometheus/node-exporter", "v1.10.2", "v1.10.3",
              r"v1\.[0-9]+\.[0-9]+", False, "node-exporter"),
    Component("mosquitto", "Mosquitto", "MOSQUITTO_VERSION", "eclipse-mosquitto", "2.1.2-alpine", "2.1.3-alpine",
              r"2\.[0-9]+\.[0-9]+-alpine", True, "mosquitto", min_minor=1),
    Component("homepage", "Homepage", "HOMEPAGE_VERSION", "ghcr.io/gethomepage/homepage",
              "v2.7.0@sha256:19c5c09184458a41b7b5915e71463a39f36cd33540f41bdbed008791b8182d5f", "v2.7.1",
              r"v2\.[0-9]+\.[0-9]+", False, "homepage"),
)

BY_ID = {c.id: c for c in COMPONENTS}
BY_SETTING = {c.setting: c for c in COMPONENTS}
FLOATING = frozenset({"latest", "stable", "main", "master", "edge", "nightly", "dev", "beta", "alpha", "rc"})
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
# An image name: an optional registry host (with an optional :port), then lowercase path parts. Every host
# label and path part starts and ends with a letter or digit; none is empty (so nothing can look like an option).
_PART = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_HOST = r"[a-z0-9]+(?:(?:\.|-+)[a-z0-9]+)*"
REPOSITORY_RE = re.compile(rf"(?:{_HOST}(?::[0-9]{{1,5}})?/)?{_PART}(?:/{_PART})*")
MAX_REFERENCE = 255
STATES = ("default", "newer", "older", "different")


def components() -> list[str]:
    return [c.id for c in COMPONENTS]


def settings() -> list[str]:
    """The names of the ten settings, in component order."""
    return [c.setting for c in COMPONENTS]


def scrub_environment(env: dict | None = None) -> dict:
    """A copy of ``env`` (default: the process environment) without the ten settings.

    Docker Compose lets an exported variable win over --env-file. A long-running process (the Control Panel)
    holds the values it started with, so every child that may run Compose gets this copy and the settings
    file stays the only source.
    """
    import os
    names = set(settings())
    return {k: v for k, v in (os.environ if env is None else env).items() if k not in names}


def _get(component_id: str) -> Component:
    try:
        return BY_ID[component_id]
    except KeyError:
        raise ValueError(f"Unknown component: {component_id}") from None


def default(component_id: str) -> str:
    """The release default, in the terms of the setting (a full reference for ais-catcher)."""
    return _get(component_id).default


def default_reference(component_id: str) -> str:
    return effective(component_id, "")


def _split_reference(comp: Component, value: str) -> tuple[str, str, str]:
    """(repository, tag, digest) of a non-empty setting value; digest without the '@'."""
    body, _, digest = value.partition("@")
    if comp.id == "ais-catcher":
        slash = body.rfind("/")
        colon = body.rfind(":")
        if colon <= slash:
            return body, "", digest
        return body[:colon], body[colon + 1:], digest
    return comp.repository, body, digest


def _version_numbers(tag: str) -> tuple[int, ...] | None:
    match = re.match(r"v?([0-9]+(?:\.[0-9]+)*)", tag)
    return tuple(int(x) for x in match.group(1).split(".")) if match else None


def is_moving(tag: str) -> bool:
    """True when a tag is empty, a floating name such as latest, or has no digit: it can change without notice."""
    return not tag or tag.lower() in FLOATING or not re.search(r"[0-9]", tag)


def validate(component_id: str, value: str) -> str | None:
    """None when the value is acceptable (empty follows the release), else a plain-language message.

    The eight settings added in 0.9.0 take a fixed version only. SIGNALK_VERSION and AIS_IMAGE keep the
    forms that earlier releases accepted: a Signal K tag with or without a leading v and with a suffix, and
    any safe image reference for AIS-catcher, a moving tag or no tag included (the report warns about those).
    """
    comp = _get(component_id)
    text = str(value if value is not None else "")
    if text == "":
        return None
    name, example = comp.setting, comp.example
    hint = f" Use a version such as {example}, or leave {name} empty to follow the release (default {comp.default})."
    if text != text.strip() or re.search(r"\s", text):
        return f"{name} must not contain spaces." + hint
    if "\x00" in text or not text.isprintable():
        return f"{name} contains characters that cannot be used." + hint
    repository, tag, digest = _split_reference(comp, text)
    if "@" in text and not DIGEST_RE.fullmatch(digest):
        return f"{name}: the part after @ must be sha256: followed by 64 hexadecimal characters." + hint
    if comp.id == "ais-catcher":
        full = f"Use a full image reference such as {example}, or leave {name} empty to follow the release (default {comp.default})."
        if len(text) > MAX_REFERENCE:
            return f"{name} is too long (at most {MAX_REFERENCE} characters). " + full
        if not REPOSITORY_RE.fullmatch(repository):
            return f"{name}: '{repository[:80]}' is not a valid image name. Names use lowercase letters, digits and . _ - / only, each part starting and ending with a letter or digit. " + full
        if tag and not TAG_RE.fullmatch(tag):
            return f"{name}: '{tag[:80]}' is not a valid image tag. " + full
        return None
    if "/" in tag or ":" in tag:
        return f"{name} is a version only, such as {example}. It cannot name another image or registry."
    if not TAG_RE.fullmatch(tag):
        return f"{name}: '{tag[:80]}' is not a valid version." + hint
    if comp.id != "signalk" and is_moving(tag):
        return f"{name}: '{tag}' is not a fixed version. Floating names such as latest are not accepted; use a numbered version." + hint
    if not re.fullmatch(comp.pattern, tag):
        if comp.id == "nodered" and not tag.endswith("-debian"):
            return f"{name}: '{tag}' must end in -debian, such as {example}."
        if comp.id == "mosquitto" and not tag.endswith("-alpine"):
            return f"{name}: '{tag}' must end in -alpine, such as {example}."
        return f"{name}: '{tag}' is not a version this release can run for {comp.label}." + hint
    if comp.min_minor is not None:
        nums = _version_numbers(tag)
        if nums is None or len(nums) < 2 or nums[1] < comp.min_minor:
            return f"{name}: {comp.label} {tag} is older than the release default {comp.default}, which this release needs at least." + hint
    return None


def notes(component_id: str, value: str) -> list[str]:
    """Plain-language warnings about a valid AIS_IMAGE value (a moving tag, or an image that is not the release's)."""
    comp = _get(component_id)
    text = str(value or "")
    if comp.id != "ais-catcher" or not text or validate(component_id, text):
        return []
    repository, tag, _digest = _split_reference(comp, text)
    found = []
    if is_moving(tag):
        found.append(f"AIS-catcher uses a moving version ({tag or 'no tag, which means latest'}): it can change without notice whenever the image is downloaded.")
    if repository != comp.repository:
        found.append(f"AIS-catcher runs an image from {repository}, not the one this release uses.")
    return found


def effective(component_id: str, value: str = "") -> str:
    """The full image reference that will run for this setting value (the release default when empty)."""
    comp = _get(component_id)
    text = str(value or "")
    if text:
        problem = validate(component_id, text)
        if problem:
            raise ValueError(problem)
    else:
        text = comp.default
    return text if comp.id == "ais-catcher" else f"{comp.repository}:{text}"


def compare(component_id: str, value: str = "") -> str:
    """One of default, newer, older, different, relative to the release default."""
    comp = _get(component_id)
    text = str(value or "")
    if text in ("", comp.default):
        return "default"
    problem = validate(component_id, text)
    if problem:
        return "different"
    d_repo, d_tag, d_digest = _split_reference(comp, comp.default)
    repo, tag, digest = _split_reference(comp, text)
    if repo != d_repo:
        return "different"
    mine, theirs = _version_numbers(tag), _version_numbers(d_tag)
    if mine is None or theirs is None:
        return "different"
    if mine == theirs:
        return "different"   # same numbers, another build (digest or suffix)
    width = max(len(mine), len(theirs))
    a = mine + (0,) * (width - len(mine))
    b = theirs + (0,) * (width - len(theirs))
    if a == b:
        return "different"
    return "newer" if a > b else "older"


_UPDATE_NUMBER = r"(?:0|[1-9][0-9]{0,3})"
_UPDATE_TAG_RE = re.compile(rf"v?{_UPDATE_NUMBER}(?:\.{_UPDATE_NUMBER}){{1,2}}(?:-alpine|-debian)?")


def homeassistant_uses_ui_http(version: str = "") -> bool:
    """Home Assistant 2026.8 imports HTTP YAML and manages these settings in its UI."""
    tag = (version or BY_ID["homeassistant"].default).split("@", 1)[0]
    numeric = _version_numbers(tag)
    return bool(numeric and len(numeric) >= 2 and numeric[:2] >= (2026, 8))


def configured_update_version(component_id: str, current: str) -> str | None:
    """Display a version only for a supported managed image, not arbitrary env values."""
    comp = _get(component_id)
    repo, tag, _ = _split_reference(comp, current or comp.default)
    if repo == comp.repository and _UPDATE_TAG_RE.fullmatch(tag) and not validate(component_id, current):
        return tag
    return None


def update_target(component_id: str, current: str, version: str) -> tuple[str, str]:
    """Choose a strictly newer stable tag from the built-in image repository."""
    comp = _get(component_id)
    if len(version) > 64 or not _UPDATE_TAG_RE.fullmatch(version):
        raise ValueError("Enter an exact stable numbered version, not a channel, registry, or prerelease.")
    old_repository, old_tag, _ = _split_reference(comp, current or comp.default)
    if old_repository != comp.repository:
        raise ValueError("This component uses a custom image repository. Update it using its existing workflow.")
    value = f"{comp.repository}:{version}" if component_id == "ais-catcher" else version
    image = effective(component_id, value)
    old_version = _version_numbers(old_tag)
    new_version = _version_numbers(version)
    default_version = _version_numbers(_split_reference(comp, comp.default)[1])
    if not old_version:
        raise ValueError("This component uses a non-numbered version. No safe forward comparison is available.")
    # Normalize v prefixes, distro suffixes and a missing patch number for comparisons.
    def pad(parts):
        return (parts + (0, 0, 0))[:3]
    if pad(new_version) <= pad(old_version) or pad(new_version) < pad(default_version):
        raise ValueError("Choose a version newer than the configured version and not below the release default.")
    return value, image


def save_update_pin(path: str, component_id: str, expected: str, version: str) -> None:
    """Replace only the selected setting, preserving unrelated bytes and file permissions."""
    comp = _get(component_id)
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Refusing to write a settings file that is not a regular file.")
    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    records = _env_file.parse_all(text)
    current = next((r.value for r in reversed(records) if r.key == comp.setting), "")
    if current != expected:
        raise ValueError("The component version changed since the update started. Review it and try again.")
    value, _ = update_target(component_id, current, version)
    remove = {r.line for r in records if r.key == comp.setting}
    lines = text.split("\n")
    body = "\n".join(line for n, line in enumerate(lines, 1) if n not in remove)
    if body and not body.endswith("\n"):
        body += "\n"
    body += _env_file.canonical_line(comp.setting, value) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".component-update-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            tmp_stat = os.fstat(handle.fileno())
            if (tmp_stat.st_uid, tmp_stat.st_gid) != (st.st_uid, st.st_gid):
                os.fchown(handle.fileno(), st.st_uid, st.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(st.st_mode))
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        now = os.lstat(path)
        if (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_ctime_ns) != (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns):
            raise ValueError("The settings file changed during the update. Review it and try again.")
        os.replace(tmp, path)
        # Do not start a potentially data-migrating image until the new pin survives loss of power.
        directory_fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def describe() -> list[dict]:
    return [{"id": c.id, "label": c.label, "setting": c.setting, "repository": c.repository, "default": c.default,
             "default_image": effective(c.id, ""), "one_way": c.one_way, "service": c.service} for c in COMPONENTS]


_ENV_KEY_RE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")


def _env_lines(text):
    """Per line: (number, key_or_None, record_or_None, error_or_None) using the shared strict env_file grammar.
    The grammar is line based, so a line is parsed alone; one bad line never hides the others."""
    for number, raw in enumerate(text.split("\n"), 1):
        found = _ENV_KEY_RE.match(raw)
        key = found.group(1) if found else None
        try:
            records = _env_file.parse_all(raw)
        except _env_file.EnvFileError as exc:
            yield number, key, None, exc
        else:
            yield number, key, (records[0] if records else None), None


def read_env_setting(path: str, key: str) -> str | None:
    """The value of KEY in an env file (the last assignment), or None when it has none. No shell evaluation.
    Read with the shared env_file grammar. A line for KEY that the grammar refuses is returned as written
    (or "?"), so that validation refuses it; other bad lines are ignored."""
    found = None
    try:
        with open(path, "rb") as handle:
            text = handle.read().decode("utf-8")
    except OSError:
        return None
    for number, line_key, record, error in _env_lines(text):
        if line_key != key:
            continue
        if error is not None:
            found = text.split("\n")[number - 1].split("=", 1)[1].strip() or "?"
        elif record is not None:
            found = record.value
    return found

# --- report: what is configured against what is running --------------------------------------

def container_name(component_id: str, settings: dict) -> str:
    if component_id == "influxdb":
        return settings.get("INFLUXDB_CONTAINER_NAME") or "vesselstack-influxdb"
    return "vesselstack-" + component_id


def is_enabled(component_id: str, settings: dict) -> bool:
    disabled = {x.strip() for x in (settings.get("VESSELSTACK_DISABLED_COMPONENTS") or "").split(",")}
    if component_id == "signalk":
        return settings.get("SIGNALK_MODE") == "docker"
    if component_id == "ais-catcher":
        return settings.get("AIS_ENABLE") == "true"
    if component_id == "node-exporter":
        return settings.get("NODE_EXPORTER_ENABLE") == "true"
    if component_id == "nodered":
        return settings.get("NODERED_ENABLE") == "true"
    return component_id not in disabled


class DockerUnavailable(Exception):
    pass


def docker_inspect(name: str) -> dict | None:
    """{'image', 'image_id', 'running'} of a container, None when it does not exist; DockerUnavailable otherwise."""
    import subprocess
    try:
        proc = subprocess.run(["docker", "inspect", "-f", "{{.Config.Image}}|{{.Image}}|{{.State.Running}}", name],
                              capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        raise DockerUnavailable() from None
    if proc.returncode != 0:
        if "No such" in proc.stderr:
            return None
        raise DockerUnavailable()
    parts = proc.stdout.strip().split("|")
    if len(parts) != 3:
        raise DockerUnavailable()
    return {"image": parts[0], "image_id": parts[1], "running": parts[2] == "true"}


def docker_image_present(reference: str) -> bool:
    """True when the image is on this computer, False when it is not; DockerUnavailable when Docker did not answer."""
    import subprocess
    try:
        proc = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", reference],
                              capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        raise DockerUnavailable() from None
    if proc.returncode == 0:
        return True
    if "No such" in proc.stderr:
        return False
    raise DockerUnavailable()


def check_all(settings: dict) -> str | None:
    """The first problem among the ten settings (the module's message), or None. Used before anything is started."""
    for c in COMPONENTS:
        problem = validate(c.id, str(settings.get(c.setting) or ""))
        if problem:
            return problem
    return None


def report(settings: dict, inspect=docker_inspect, image_present=docker_image_present) -> list[dict]:
    """One row per component. A setting that fails validation is reported as such, never run."""
    rows = []
    docker_ok = True
    for c in COMPONENTS:
        chosen = str(settings.get(c.setting) or "")
        problem = validate(c.id, chosen)
        enabled = is_enabled(c.id, settings)
        row = {"id": c.id, "label": c.label, "setting": c.setting, "release_default": c.default, "chosen": chosen,
               "enabled": enabled, "one_way": c.one_way, "effective_image": None, "running_image": None,
               "running_image_id": None, "running": None, "container": container_name(c.id, settings)}
        row["effective_image"] = None if problem else effective(c.id, chosen)
        relation = "different" if problem else compare(c.id, chosen)
        row["relation"] = relation
        row["invalid"] = problem
        row["notes"] = notes(c.id, chosen)
        row["image_present"] = None
        if chosen and not problem and relation != "default" and docker_ok:
            try:
                row["image_present"] = image_present(row["effective_image"])
            except DockerUnavailable:
                docker_ok = False
        if not enabled:
            row["running_state"] = "not enabled"
        elif not docker_ok:
            row["running_state"] = "unknown"
        else:
            try:
                found = inspect(row["container"])
            except DockerUnavailable:
                docker_ok = False
                found = None
                row["running_state"] = "unknown"
            else:
                if found is None:
                    row["running_state"] = "not running"
                else:
                    row.update(running_image=found["image"], running_image_id=found["image_id"], running=found["running"])
                    row["running_state"] = "running" if found["running"] else "stopped"
        drift = bool(row["effective_image"]) and row["running_image"] is not None and row["running_image"] != row["effective_image"]
        row["drift"] = drift
        if problem:
            row["state"] = "invalid"
        elif drift:
            row["state"] = "drift"
        elif relation == "default":
            row["state"] = "release default"
        else:
            row["state"] = "override" if relation == "different" else f"override ({relation})"
        rows.append(row)
    return rows


INSTALLER_COMMAND = "/opt/vesselstack/installer/install.sh --config /opt/vesselstack/config/vesselstack.env --start"
STATE_TEXT = {"drift": "running a different image than configured", "invalid": "invalid: nothing will start until fixed"}


def _short(value: str) -> str:
    return re.sub(r"(@sha256:[0-9a-f]{12})[0-9a-f]+", r"\1...", value or "")


def format_table(rows: list[dict]) -> str:
    out = ["Component versions", ""]
    head = ("COMPONENT", "RELEASE DEFAULT", "CHOSEN", "RUNNING", "STATE")
    table = [head]
    for r in rows:
        name = r["label"] + (" *" if r["one_way"] else "")
        running = _short(r["running_image"].split(":", 1)[1] if r["running_image"] and ":" in r["running_image"] and r["id"] != "ais-catcher" else (r["running_image"] or r["running_state"]))
        table.append((name, _short(r["release_default"]), _short(r["chosen"]) or "release default", running, STATE_TEXT.get(r["state"], r["state"])))
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    for row in table:
        out.append("  ".join(row[i].ljust(widths[i]) for i in range(4)) + "  " + row[4])
    out += ["", "* holds data that a newer version may upgrade one way: make a backup before using a different version."]
    if any(r["running_state"] == "unknown" for r in rows):
        out.append("Docker did not answer, so what is running is unknown. The configured side above is still correct.")
    for r in rows:
        if r["invalid"]:
            out.append(f"{r['setting']} is set to '{_short(r['chosen'])[:80]}', which cannot be used: {r['invalid']} Nothing will start until it is fixed. Fix or empty {r['setting']} in the settings file, then run the command again.")
        if r.get("image_present") is False:
            out.append(f"{r['label']} {_short(r['chosen'])} is set but that image is not on this computer; it must be downloaded before it can start.")
        if r["relation"] == "older" and r["one_way"] and r["chosen"] and not r["invalid"]:
            out.append(f"{r['label']} {_short(r['chosen'])} is older than the release default {_short(r['release_default'])}. Its data may already have been upgraded by a newer version; an older version may not start or may damage it. Restore a backup made with that version if you need to go back.")
        if r["chosen"] and r["relation"] != "default" and not r["one_way"] and not r["invalid"]:
            out.append(f"To go back to the release default for {r['label']}, make a backup, clear {r['setting']} in the settings file, then run sudo {INSTALLER_COMMAND}")
        out.extend(r.get("notes") or [])
    if any(r["state"] != "release default" for r in rows):
        out.append("A version other than the release default is not tested with this release.")
    if any(r["one_way"] and r["chosen"] and r["relation"] != "default" and not r["invalid"] for r in rows):
        out.append("For a component marked *, keep its version pinned until the release default is at least as new as the installed version. To roll back, restore a verified backup made before the upgrade. Do not reinstall an older image over the current data.")
    return "\n".join(out)


def lines_for(rows: list[dict], kind: str) -> tuple[list[str], list[str]]:
    """(stdout lines, stderr lines) for doctor or status."""
    out, err = [], []
    odd = [r for r in rows if r["state"] != "release default"]
    if kind == "status":
        if odd:
            out.append(f"{'Component versions':<20} {len(odd)} not at the release default; see: sudo vesselstackctl component versions")
        return out, err
    for r in rows:
        if r["invalid"]:
            out.append(f"WARN {r['setting']} is set to '{_short(r['chosen'])[:80]}', which cannot be used: {r['invalid']} "
                       f"Nothing will start until it is fixed. Fix or empty {r['setting']} in the settings file, then run the command again.")
        elif r["chosen"] and r["relation"] != "default":
            shown = _short(r["chosen"])
            if r["relation"] == "older" and r["one_way"]:
                out.append(f"WARN {r['label']} {shown} is older than the release default {_short(r['release_default'])}. "
                           "Its data may already have been upgraded by a newer version; an older version may not start or may damage it. "
                           "Restore a backup made with that version if you need to go back.")
            else:
                out.append(f"WARN {r['label']} {shown} is set; the release default is {_short(r['release_default'])}. This version is not tested with this release.")
            for note in r.get("notes") or []:
                out.append("WARN " + note)
            if r.get("image_present") is False:
                out.append(f"WARN {r['label']} {shown} is set but that image is not on this computer; it must be downloaded before it can start.")
        if r["drift"]:
            line = (f"{r['label']} is running {r['running_image']} but {r['effective_image']} is configured. "
                    f"Fix: rerun the installer, which checks the setting first: sudo {INSTALLER_COMMAND}. "
                    "Do not use 'vesselstackctl restart': it stops everything before the image is looked for.")
            if r["enabled"] and r["running"]:
                err.append("FAIL " + line)
            else:
                out.append("INFO " + line)
    return out, err


def _report_main(args) -> int:
    settings = {}
    keys = [c.setting for c in COMPONENTS] + ["SIGNALK_MODE", "AIS_ENABLE", "NODE_EXPORTER_ENABLE", "NODERED_ENABLE", "VESSELSTACK_DISABLED_COMPONENTS", "INFLUXDB_CONTAINER_NAME"]
    for key in keys:
        value = read_env_setting(args.env_file, key)
        if value is not None:
            settings[key] = value
    rows = report(settings)
    if args.format == "json":
        print(json.dumps({"components": rows, "docker": "unavailable" if any(r["running_state"] == "unknown" for r in rows) else "available"}, indent=2, sort_keys=True))
        return 0
    if args.format == "table":
        print(format_table(rows))
        return 0
    out, err = lines_for(rows, args.format)
    for line in out:
        print(line)
    for line in err:
        print(line, file=__import__("sys").stderr)
    return 1 if err else 0


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true")
    group.add_argument("--settings", action="store_true", help="the ten setting names, one per line")
    group.add_argument("--check-env", metavar="FILE", help="exit 1 and print the message when a setting in FILE is not usable")
    group.add_argument("--json", action="store_true")
    group.add_argument("--validate", nargs=2, metavar=("ID", "VALUE"))
    group.add_argument("--effective", nargs=2, metavar=("ID", "VALUE"))
    group.add_argument("--update-target", nargs=3, metavar=("ID", "CURRENT", "VERSION"))
    group.add_argument("--save-update-pin", nargs=4, metavar=("FILE", "ID", "CURRENT", "VERSION"))
    group.add_argument("--ha-ui-http", metavar="VERSION", help="exit 0 if Home Assistant manages HTTP in its UI")
    group.add_argument("--default", metavar="ID")
    group.add_argument("--compare", nargs=2, metavar=("ID", "VALUE"))
    group.add_argument("--report", action="store_true", help="configured against running; needs --env-file")
    parser.add_argument("--env-file")
    parser.add_argument("--format", choices=("table", "json", "doctor", "status"), default="table")
    args = parser.parse_args(argv)
    if args.report:
        if not args.env_file:
            parser.error("--report needs --env-file")
        return _report_main(args)
    if args.settings:
        print("\n".join(settings()))
        return 0
    if args.check_env:
        found = {}
        for key in settings():
            value = read_env_setting(args.check_env, key)
            if value is not None:
                found[key] = value
        for c in COMPONENTS:
            problem = validate(c.id, found.get(c.setting, ""))
            if problem:
                print(problem)
                print(f"Nothing was started. Fix or empty {c.setting} in {args.check_env}, then run the command again.")
                return 1
        return 0
    if args.list:
        for c in COMPONENTS:
            print(f"{c.id}\t{c.setting}\t{c.default}")
        return 0
    if args.json:
        print(json.dumps({"components": describe()}, indent=2, sort_keys=True))
        return 0
    try:
        if args.validate:
            problem = validate(*args.validate)
            if problem:
                print(problem)
                return 1
            return 0
        if args.effective:
            print(effective(*args.effective))
            return 0
        if args.ha_ui_http is not None:
            return 0 if homeassistant_uses_ui_http(args.ha_ui_http) else 1
        if args.update_target:
            print(update_target(*args.update_target)[1])
            return 0
        if args.save_update_pin:
            save_update_pin(*args.save_update_pin)
            return 0
        if args.compare:
            print(compare(*args.compare))
            return 0
        print(default(args.default))
        return 0
    except (OSError, ValueError) as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
