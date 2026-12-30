#!/usr/bin/env python3
"""Preflight and two-phase control for Secure App Access.

This module intentionally keeps the candidate settings outside the installation
configuration.  ``prepare`` can therefore be cancelled without changing a
running installation; only ``enable`` invokes the bundled installer.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import env_file, gateway  # noqa: E402
from common.lifecycle_lock import LifecycleLock  # noqa: E402

PREVIEW_NAME = "vesselstack-access-preview"
PRIVATE_NETWORKS = tuple(ipaddress.ip_network((address, prefix)) for address, prefix in (
    (0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16)
))


def _settings(root: Path) -> tuple[Path, dict[str, str]]:
    path = root / "config" / "vesselstack.env"
    if not path.is_file():
        path = root / "vesselstack.env"
    try:
        rows = env_file.load(path)
    except (OSError, env_file.EnvFileError):
        return path, {}
    return path, {r.key: r.value for r in rows}


def _system_root() -> Path:
    return Path(os.environ["VESSELSTACK_SYSTEM_ROOT"]) if os.environ.get("VESSELSTACK_SYSTEM_ROOT") else Path("/")


def _command(*args: str, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        result = subprocess.run(args, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return result.returncode == 0, result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False, ""


def _addresses_result() -> tuple[list[str], bool]:
    ok, text = _command("ip", "-j", "-4", "addr", "show", "up", "scope", "global")
    if not ok:
        return [], False
    values: list[str] = []
    try:
        data = json.loads(text)
        for link in data:
            if link.get("ifname", "").startswith(("docker", "br-", "veth", "tailscale", "tun", "wg", "virbr")):
                continue
            for item in link.get("addr_info", []):
                value = item.get("local")
                if value and any(ipaddress.ip_address(value) in net for net in PRIVATE_NETWORKS):
                    values.append(value)
    except (ValueError, TypeError, json.JSONDecodeError):
        return [], False
    return sorted(set(values), key=lambda value: tuple(int(x) for x in value.split("."))), True


def _gateway_dir() -> Path:
    return _system_root() / "etc" / "vesselstack-gateway"


def _preview_dir() -> Path:
    return _system_root() / "run" / "vesselstack-access-preview"


def _systemctl_active(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=3, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _fingerprint(ca: Path) -> str | None:
    try:
        import ssl
        der = ssl.PEM_cert_to_DER_cert(ca.read_text())
        return hashlib.sha256(der).hexdigest().upper()
    except (OSError, ValueError):
        return None


def _ports_conflict(env_path: Path) -> list[str]:
    problems: list[str] = []
    try:
        gateway.targets(env_path)
    except (ValueError, OSError, env_file.EnvFileError):
        return ["Check the saved app and Control Panel ports. Each needs a separate port."]
    ok, listening = _command("ss", "-H", "-ltn")
    if not ok:
        return ["could not inspect TCP port conflicts"]
    for line in listening.splitlines():
        match = re.search(r":(\d+)\s*$", line.split()[3] if len(line.split()) > 3 else "")
        if match and int(match.group(1)) in {9442, 9443}:
            problems.append("TCP port %s is already in use" % match.group(1))
    return problems


def inspect_access(root: Path) -> dict[str, Any]:
    root = Path(root)
    env_path, settings = _settings(root)
    addresses, address_ok = _addresses_result()
    mode = settings.get("SIGNALK_MODE", "existing")
    mode_invalid = mode not in {"existing", "native", "docker"}
    if mode_invalid:
        mode = "existing"
    bind = settings.get("SECURE_APP_BIND", "")
    blockers: list[str] = []
    warnings: list[str] = []
    clients: int | None = None
    enabled = settings.get("SECURE_APP_ACCESS", "false").lower() == "true"
    preview = preview_config(root)
    cfg_path = _gateway_dir() / "config.json"
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads(cfg_path.read_text())
    except (OSError, ValueError):
        pass
    if (_gateway_dir() / "pre-activation.env").exists():
        blockers.append("An earlier switch was interrupted. Recover the saved settings before trying again.")
        return {"state": "unavailable", "mode": mode, "bind": bind, "addresses": addresses,
                "clients": None, "blockers": blockers, "warnings": warnings}
    if not address_ok:
        blockers.append("could not detect private IPv4 addresses")
    if mode_invalid:
        blockers.append("SIGNALK_MODE is invalid")
    if enabled:
        state = "enabled" if cfg and _valid_gateway(cfg) and _systemctl_active("vesselstack-gateway.service") else "unavailable"
        if state == "unavailable":
            blockers.append("secure access is enabled but its active gateway configuration is unavailable")
    else:
        state = "off"
    if not enabled and preview and preview.get("mode") == mode and _systemctl_active(PREVIEW_NAME):
        bind = str(preview.get("bind", ""))
    elif not enabled and bind not in addresses:
        bind = addresses[0] if addresses else bind
    if not bind:
        if len(addresses) == 1:
            bind = addresses[0]
        else:
            blockers.append("no private boat-network address was detected")
    try:
        ip = ipaddress.ip_address(bind)
        if ip.version != 4 or not any(ip in net for net in PRIVATE_NETWORKS):
            blockers.append("secure access bind must be a private IPv4 address")
    except ValueError:
        if bind:
            blockers.append("secure access bind is not an IPv4 address")
    if not enabled and not _preview_ready(root, bind, mode):
        blockers.extend(_ports_conflict(env_path))
    if mode in {"native", "docker"}:
        ss_ok, established = _command("ss", "-H", "-nt", "state", "established", "(", "sport", "=", ":3000", ")")
        clients = 0
        if not ss_ok:
            blockers.append("could not inspect Signal K TCP 3000 connections")
        for line in established.splitlines():
            fields = line.split()
            if len(fields) < 4:
                blockers.append("malformed Signal K TCP connection data")
                continue
            try:
                peer = fields[-1].rsplit(":", 1)[0].strip("[]")
                peer_ip = ipaddress.ip_address(peer)
            except ValueError:
                blockers.append("unknown Signal K TCP peer")
                continue
            peer_ip = getattr(peer_ip, "ipv4_mapped", None) or peer_ip
            if not peer_ip.is_loopback:
                clients += 1
        if clients:
            blockers.append("Signal K has direct remote connections on TCP 3000")
        if not established and ss_ok:
            warnings.append("Signal K has no currently established local TCP 3000 connection; verify instruments after enabling")
    if len(addresses) > 1:
        warnings.append("multiple private interfaces were detected; LAN and Home Assistant routes may differ")
    if enabled and cfg:
        bind = str(cfg.get("bind", bind))
    result: dict[str, Any] = {"state": state, "addresses": addresses, "bind": bind, "mode": mode,
                              "clients": None, "blockers": blockers, "warnings": warnings}
    if not enabled and _preview_ready(root, bind, mode):
        state = "ready"
        result["state"] = state
        cfg = preview_config(root) or {}
        bind = str(cfg.get("bind", bind))
        result["bind"] = bind
    result["clients"] = clients if mode in {"native", "docker"} else None
    if state in {"ready", "enabled"} and cfg:
        result.update({"url": "https://%s.local:9443/" % cfg.get("prefix", "vesselstack"),
                       "setup_url": "http://%s:9442/" % cfg.get("bind", bind),
                       "fingerprint": _fingerprint(_gateway_dir() / "ca.crt")})
    return result


def preview_config(root: Path) -> dict[str, Any] | None:
    """Read the private preview config, including its secret for the server."""
    path = _preview_dir() / "config.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if (isinstance(data, dict) and isinstance(data.get("secret"), str)
                    and len(data["secret"]) >= 32) else None


def _preview_ready(root: Path, bind: str, mode: str) -> bool:
    cfg = preview_config(root)
    return bool(cfg and cfg.get("bind") == bind and cfg.get("mode") == mode and
                cfg.get("root") == str(root) and cfg.get("apps") == {} and
                _systemctl_active(PREVIEW_NAME))


def _valid_gateway(cfg: dict[str, Any]) -> bool:
    try:
        return (isinstance(cfg.get("bind"), str) and
                ipaddress.ip_address(cfg["bind"]).version == 4 and
                isinstance(cfg.get("apps"), dict) and isinstance(cfg.get("secret"), str) and
                len(cfg["secret"]) >= 32 and _fingerprint(_gateway_dir() / "ca.crt") is not None)
    except (ValueError, TypeError):
        return False


def _candidate(root: Path, bind: str, mode: str) -> Path:
    source, _ = _settings(root)
    destination = _preview_dir() / "candidate.env"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.parent.chmod(0o700)
    updates = {r.key: r.value for r in env_file.load(source)}
    updates.update({"SECURE_APP_ACCESS": "true", "SECURE_APP_BIND": bind,
                    "SIGNALK_MODE": mode, "CONTROL_PANEL_HOST": "127.0.0.1",
                    "VESSELSTACK_WEB_BIND_ADDRESS": "127.0.0.1",
                    "HOMEASSISTANT_BIND_ADDRESS": "127.0.0.1", "NODERED_BIND_ADDRESS": "127.0.0.1"})
    text = "\n".join(env_file.canonical_line(k, v) for k, v in updates.items()) + "\n"
    fd, name = tempfile.mkstemp(prefix="candidate.", dir=destination.parent)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(name, destination)
    return destination


def _recovery_settings(root: Path, source: Path) -> tuple[bytes, str | None]:
    """Capture only Boat Chat's bind host when it lives outside vesselstack.env."""
    original = source.read_bytes()
    settings = {record.key: record.value for record in env_file.parse(original)}
    if "BOAT_CHAT_HOST" in settings:
        return original, None
    chat_path = root / "config" / "boat-chat.env"
    if not chat_path.is_file():
        return original, None
    records = env_file.load(chat_path)
    host = next((record.value for record in records if record.key == "BOAT_CHAT_HOST"), None)
    if host is None:
        return original, None
    line = env_file.canonical_line("BOAT_CHAT_HOST", host).encode("utf-8") + b"\n"
    separator = b"" if not original or original.endswith(b"\n") else b"\n"
    return original + separator + line, host


def _locked(root: Path):
    return LifecycleLock(root, _system_root()).acquire()


def _cli(argv: list[str]) -> int:
    if len(argv) != 5 or argv[1] not in {"prepare", "enable", "cancel"}:
        raise SystemExit("usage: secure_access.py prepare|enable|cancel ROOT BIND MODE")
    action, root = argv[1], Path(argv[2])
    lock = _locked(root)
    try:
        current = inspect_access(root)
        if action == "cancel":
            if current["state"] != "ready" or [current["bind"], current["mode"]] != argv[3:]:
                raise SystemExit("Preview changed")
            subprocess.run(["systemctl", "stop", PREVIEW_NAME], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            shutil.rmtree(_preview_dir(), ignore_errors=True)
            return 0
        bind, mode = argv[3], argv[4]
        if not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", bind) or mode not in {"existing", "native", "docker"}:
            raise SystemExit("invalid secure access bind or Signal K mode")
        expected = "off" if action == "prepare" else "ready"
        if current["state"] != expected:
            raise SystemExit("secure app access is not off or has an active preview")
        if bind not in current["addresses"]:
            raise SystemExit("secure access bind is not a detected private address")
        if current["blockers"]:
            raise SystemExit("secure access preflight blocked: " + "; ".join(current["blockers"]))
        if mode != current["mode"]:
            raise SystemExit("Signal K mode changed; refresh Access and retry")
        script = root / "installer" / "scripts" / "secure-app-gateway.sh"
        if action == "enable" and not _preview_ready(root, bind, mode):
            raise SystemExit("no matching secure access preview is active")
        # A fixed administrator-provisioned bundle opts into the installer's
        # verified offline path. No client-supplied path or online fallback.
        bundle = _system_root() / "var/lib/vesselstack/offline-bundle"
        child_env = dict(os.environ)
        if bundle.exists() or bundle.is_symlink():
            child_env.update(VESSELSTACK_OFFLINE="true",
                             VESSELSTACK_WHEELHOUSE=str(bundle / "wheelhouse"))
        candidate = _candidate(root, bind, mode)
        original = _preview_dir() / "original.env"
        try:
            if action == "prepare":
                subprocess.run(["bash", str(script), str(root), str(candidate), "preview"], check=True, env=child_env)
                return 0
            installer = root / "installer" / "install.sh"
            source, _ = _settings(root)
            source_before = source.read_bytes()
            original_bytes, chat_host = _recovery_settings(root, source)
            original.write_bytes(original_bytes)
            os.chmod(original, 0o600)
            child_env = {**child_env, "VESSELSTACK_SKIP_PANEL_RESTART": "true",
                         "VESSELSTACK_LIFECYCLE_LOCK_FD": str(lock.fd)}

            def install(config: Path, flag: str) -> None:
                subprocess.run([str(installer), "--config", str(config), flag], check=True,
                               env=child_env, pass_fds=lock.pass_fds())

            install(candidate, "--dry-run")
            latest = inspect_access(root)
            if (latest["state"] != "ready" or latest["blockers"] or latest["mode"] != mode
                    or latest["bind"] != bind or bind not in latest["addresses"]
                    or source.read_bytes() != source_before
                    or _recovery_settings(root, source)[1] != chat_host):
                raise SystemExit("Secure access checks changed during the dry run")
            # Persist a private recovery copy before closing the working URL.
            # Never replace a prior unresolved snapshot or remove it on a double failure.
            recovery = _gateway_dir() / "pre-activation.env"
            recovery.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(recovery, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(original.read_bytes())
                handle.flush()
                os.fsync(handle.fileno())
            try:
                subprocess.run(["systemctl", "stop", PREVIEW_NAME], check=True)
            except (OSError, subprocess.CalledProcessError):
                recovery.unlink()
                raise
            try:
                install(candidate, "--start")
            except (OSError, subprocess.CalledProcessError):
                # The failed attempt recorded strict sign-in; put back the mode the boat had.
                child_env["VESSELSTACK_ACCESS_ROLLBACK"] = "1"
                install(recovery, "--start")
                recovery.unlink()
                raise
            recovery.unlink()
        finally:
            candidate.unlink(missing_ok=True)
            original.unlink(missing_ok=True)
        shutil.rmtree(_preview_dir(), ignore_errors=True)
        subprocess.run(["systemctl", "--no-block", "restart", "vesselstack-control-panel"], check=True)
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    try:
        raise SystemExit(_cli(sys.argv))
    except subprocess.CalledProcessError as exc:
        raise SystemExit("secure access operation failed") from exc
