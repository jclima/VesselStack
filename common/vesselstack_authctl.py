#!/usr/bin/env python3
"""Command-line helper behind ``vesselstackctl passphrase`` and ``vesselstackctl devices``.

Run as root (the store is root-only). The passphrase is read from standard
input or a hidden prompt, never from argv.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import importlib.util
import os
import sys
import time
from pathlib import Path
from typing import Any, TextIO

SCOPES = ("panel", "chat")
EXIT_ALREADY_SET = 3  # set-hash --if-unset found a passphrase already stored
EXIT_APPS_LEFT = 5    # the passphrase change was made, but connected AI apps may still be connected


def load_auth() -> Any:
    spec = importlib.util.spec_from_file_location("vesselstack_auth", Path(__file__).with_name("vesselstack_auth.py"))
    if not spec or not spec.loader:
        raise SystemExit("Missing vesselstack_auth.py next to this helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stores_for(auth: Any, root: str | None = None, data: str | None = None) -> dict[str, Any]:
    """Both stores. The chat file lives in the service user's data directory; root-created files take that directory's owner."""
    base = Path(root or os.environ.get("VESSELSTACK_ROOT", "/opt/vesselstack"))
    data_dir = Path(data or os.environ.get("VESSELSTACK_DATA") or base / "data")
    panel_path = base / "config" / auth.STORE_NAME
    chat_path = data_dir / "boat-chat" / auth.CHAT_STORE_NAME

    mode = os.environ.get(auth.ACCESS_MODE_KEY)

    def other_hash(path: Path):
        def read() -> str | None:
            try:
                return auth.AuthStore(path).snapshot()["passphrase_hash"]
            except (OSError, auth.StoreError):
                return None
        return read
    return {
        "panel": auth.AuthStore(panel_path, access_mode=mode, differs_from=other_hash(chat_path),
                                differs_message="Choose a passphrase different from the Boat Chat one."),
        "chat": auth.AuthStore(chat_path, access_mode=mode, min_passphrase=auth.CHAT_MIN_PASSPHRASE_LENGTH, expose_role=True, inherit_owner=True,
                               differs_from=other_hash(panel_path),
                               differs_message="Choose a passphrase different from the Control Panel one."),
    }


def usage() -> str:
    return (
        "Usage:\n"
        "  vesselstackctl passphrase set panel|chat [--stdin]\n"
        "  vesselstackctl passphrase set boat [--stdin]   (easy sign-in mode: one boat code for the Control Panel and Boat Chat)\n"
        "  vesselstackctl passphrase clear panel|chat\n"
        "  vesselstackctl passphrase generate boat   (easy sign-in mode: make a boat code when none is set; else exits 3)\n"
        "  vesselstackctl passphrase sync boat       (give Boat Chat the current boat code; strict mode removes it there)\n"
        "  vesselstackctl passphrase set-hash panel|chat [--if-unset]   (scrypt hash line on stdin; used by the installer;\n"
        "                                       --if-unset stores it only when no passphrase exists, else exits 3)\n"
        "  vesselstackctl passphrase status [panel|chat]\n"
        "  vesselstackctl devices list [panel|chat]\n"
        "  vesselstackctl devices revoke ID [panel|chat]\n"
        "  vesselstackctl devices revoke-all [panel|chat]\n"
        "  vesselstackctl panel-link [--for panel|chat] [--admin] [--label TEXT]\n"
    )


def stamp(value: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value)) if value else "-"


def main(argv: list[str], stdin: TextIO | None = None, out: TextIO | None = None, err: TextIO | None = None) -> int:
    stdin, out, err = stdin or sys.stdin, out or sys.stdout, err or sys.stderr
    auth = load_auth()
    args = list(argv)
    if "--json" in args:
        return json_command(auth, stores_for(auth), [a for a in args if a != "--json"], stdin, out)
    if args and args[0] == "panel-link":
        try:
            return panel_link_command(auth, stores_for(auth), args[1:], out, err)
        except auth.AuthError as exc:
            err.write(f"{exc}\n")
            return 1
        except (auth.StoreError, OSError) as exc:
            err.write(f"Sign-in store problem: {exc}\n")
            return 1
    if len(args) < 2:
        err.write(usage())
        return 2
    group, verb, rest = args[0], args[1], args[2:]
    if (group, verb, rest) == ("addresses", "panel", []):
        host, port = listener("panel")
        for url in auth.pairing_urls("x", host, port)["urls"]:
            out.write(url.split("/#", 1)[0] + "\n")
        return 0
    if (group, verb, rest) == ("apps", "finish", []):
        if auth.finish_apps_removal():
            return 0
        if auth.apps_blocked(auth.apps_directory()):
            err.write("No app key works now, but the list of connected AI apps still has to be cleaned up. When there "
                      "is space on the boat computer, run: sudo vesselstackctl agent client revoke --all\n")
        else:
            err.write("Connected AI apps still have to be removed. Run: sudo vesselstackctl agent client revoke --all\n")
        return EXIT_APPS_LEFT
    try:
        stores = stores_for(auth)
        if group == "passphrase":
            left: list[bool] = []
            code = passphrase_command(auth, stores, verb, rest, stdin, out, err, left)
            return EXIT_APPS_LEFT if left and code == 0 else code
        if group == "devices":
            return devices_command(auth, stores, verb, rest, out, err)
        if (group, verb, rest) == ("store", "check", []):
            return store_check(auth, stores, err)
    except KeyboardInterrupt:  # Ctrl-C at a passphrase prompt
        err.write("\n")
        return 130
    except auth.AuthError as exc:
        err.write(f"{exc}\n")
        return 1
    except (auth.StoreError, OSError) as exc:
        err.write(f"Sign-in store problem: {exc}\n")
        return 1
    err.write(usage())
    return 2


EXIT_DAMAGED = 4


def store_check(auth: Any, stores: dict[str, Any], err: TextIO) -> int:
    """``store check``: 4 when a sign-in file is damaged (names it, with the recovery), 1 when the Control Panel's
    cannot be read for another reason, else 0. ``passphrase status`` reads a damaged file as empty."""
    result = 0
    for scope, store in stores.items():
        if not store.path.parent.is_dir():
            continue
        try:
            store.require_readable()
        except auth.DamagedStore as exc:
            err.write(f"The {NAMES[scope]} sign-in file is damaged ({exc}): {store.path}\n")
            result = EXIT_DAMAGED
        except (auth.StoreError, OSError) as exc:
            # Boat Chat's file is changed by its own account, which may manage where this read cannot: it is
            # named (a hard link, say, stops both), but does not fail the check.
            if scope == "panel" or isinstance(exc, auth.StoreError):
                err.write(f"Sign-in store problem: {store.path}: {exc}\n")
            if scope == "panel":
                result = result or 1
    if result == EXIT_DAMAGED:
        # The mode is the caller's: the boat's recorded one, or the one `access` is switching to.
        advice = ("sudo vesselstackctl access easy\n" if stores["panel"].easy else
                  "sudo vesselstackctl access strict\n(To use easy sign-in instead, not possible with Secure app access: "
                  "sudo vesselstackctl access easy. It opens the Control Panel to the boat network over "
                  "plain HTTP.)\n")
        err.write("To recover, delete the damaged file named above (this removes its passphrase and signed-in devices), "
                  "then run: " + advice)
    return result


def scope_ok(rest: list[str], err: TextIO, *, required: bool) -> bool:
    if rest and rest[0] in SCOPES:
        return True
    if not rest and not required:
        return True
    err.write(usage())
    return False


NAMES = {"panel": "Control Panel", "chat": "Boat Chat"}


def sync_owner_code(stores: dict[str, Any]) -> int:
    """Copy the Control Panel's passphrase hash into Boat Chat as the owner boat code (no plaintext needed).

    Returns the number of Boat Chat devices signed out. An unset (or unreadable) panel store changes nothing;
    removing the owner code is a separate, explicit ``set_owner_hash(None)``. In strict mode Boat Chat holds no
    copy of the panel's hash, so a code it has is removed instead."""
    chat = stores["chat"]
    if not chat.easy:
        return chat.set_owner_hash(None, revoke_devices=False) if chat.owner_code_set() else 0
    encoded = stores["panel"].current_hash()
    if encoded is None:
        return 0
    return stores["chat"].set_owner_hash(encoded, revoke_devices=stores["chat"].easy)


def follow_panel_change(stores: dict[str, Any], out: TextIO, *, cleared: bool = False) -> None:
    """After the panel passphrase changes, keep an owner code Boat Chat already has from going stale."""
    chat = stores["chat"]
    if not chat.owner_code_set():
        return
    try:
        revoked = chat.set_owner_hash(None, revoke_devices=chat.easy) if cleared else sync_owner_code(stores)
    except OSError as exc:
        raise OSError(f"the Control Panel changed, but Boat Chat still has the old boat code: {exc}") from exc
    except Exception as exc:
        raise type(exc)(f"the Control Panel changed, but Boat Chat still has the old boat code: {exc}") from exc
    done = "removed from Boat Chat too" if cleared or not chat.easy else "updated in Boat Chat"
    out.write(f"The boat code was {done}; {revoked} Boat Chat device(s) signed out.\n")


def listener(scope: str) -> tuple[str, int]:
    """(bind host, port) of the service, as passed in by vesselstackctl (the env files are the source of truth)."""
    prefix = "VS_PANEL" if scope == "panel" else "VS_CHAT"
    host = os.environ.get(prefix + "_HOST") or ("127.0.0.1" if scope == "panel" else "0.0.0.0")
    try:
        port = int(os.environ.get(prefix + "_PORT") or (8780 if scope == "panel" else 8765))
    except ValueError:
        port = 8780 if scope == "panel" else 8765
    return host, port


def chat_settings_token(auth: Any) -> str:
    """The admin code Boat Chat actually enforces: BOAT_CHAT_SETTINGS_TOKEN from the Settings-page override file when it
    names the key, else from the root-managed boat-chat.env (same precedence as the service); "" when none."""
    base = Path(os.environ.get("VESSELSTACK_ROOT", "/opt/vesselstack"))
    explicit = os.environ.get("BOAT_CHAT_ENV")
    data = os.environ.get("VESSELSTACK_DATA") or str(base / "data")
    override = Path(explicit) if explicit else Path(data) / "boat-chat" / "boat-chat.env"
    return auth.effective_chat_setting("BOAT_CHAT_SETTINGS_TOKEN", override, base / "config" / "boat-chat.env")


def panel_link_command(auth: Any, stores: dict[str, Any], rest: list[str], out: TextIO, err: TextIO) -> int:
    scope, admin, label, index = "panel", False, "", 0
    while index < len(rest):
        item = rest[index]
        if item == "--for" and index + 1 < len(rest):
            scope = rest[index + 1]
            index += 2
        elif item == "--admin":
            admin = True
            index += 1
        elif item == "--label" and index + 1 < len(rest):
            label = rest[index + 1]
            index += 2
        else:
            err.write(usage())
            return 2
    if scope not in SCOPES:
        err.write(usage())
        return 2
    if admin and scope != "chat":
        err.write("--admin only applies to --for chat.\n")
        return 2
    binding = stores["chat"].admin_binding(chat_settings_token(auth), create=True) if admin else ""
    if admin and binding == "none":
        raise auth.AuthError("Admin pairing needs an admin code: set BOAT_CHAT_SETTINGS_TOKEN first.")
    code, expires = stores[scope].create_pairing("admin" if admin else "access", label, binding)
    host, port = listener(scope)
    links = auth.pairing_urls(code, host, port)
    role = "admin" if admin else "access"
    out.write(f"{NAMES[scope]} pairing link ({role}). Valid once, until {stamp(expires)} (10 minutes).\n\n")
    for url in links["urls"]:
        out.write(f"  {url}\n")
    if links["tunnel"]:
        out.write(f"\n{NAMES[scope]} listens on this computer only. From the phone or laptop first open a tunnel:\n"
                  f"  ssh -L {port}:127.0.0.1:{port} USER@BOAT-HOSTNAME\n"
                  + ("or let the boat network reach it with: sudo vesselstackctl panel-access lan\n" if scope == "panel" else
                     "or set BOAT_CHAT_HOST to the boat network address.\n"))
    out.write(f"\nOr type this code on the sign-in screen: {auth.format_pairing_code(code)}\n\n")
    out.write(auth.qr_terminal(links["urls"][0], color=bool(getattr(out, "isatty", lambda: False)())) + "\n\n")
    out.write("Anyone who scans or opens this before it is used or expires gets a signed-in device. Keep it private.\n")
    return 0


def json_command(auth: Any, stores: dict[str, Any], args: list[str], stdin: TextIO, out: TextIO) -> int:
    """Machine interface used when root must change a store owned by a service user: JSON on stdin and stdout.

    Run by root as a separate process that has dropped to the directory owner's uid/gid (see AuthStore._helper_call)."""
    def reply(body: dict[str, Any], code: int = 0) -> int:
        out.write(json.dumps(body) + "\n")
        return code
    try:
        raw = stdin.read(65536).strip()
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            raise ValueError("JSON object required")
        group, verb, scope = (args + ["", "", ""])[:3]
        if scope not in SCOPES:
            return reply({"ok": False, "kind": "store", "message": "unknown store"}, 2)
        store = stores[scope]
        if (group, verb) == ("pairing", "create"):
            code, expires = store.create_pairing(str(payload.get("role") or "access"), payload.get("label") or "",
                                                 str(payload.get("binding") or ""), str(payload.get("ask") or ""))
            return reply({"ok": True, "code": code, "expires": expires})
        if (group, verb) == ("binding-key", "ensure"):
            return reply({"ok": True, "key": store.ensure_binding_key()})
        if (group, verb) == ("passphrase", "set-hash"):
            extra = {"expect_hash": payload["expect_hash"]} if "expect_hash" in payload else {}
            keep = payload.get("keep_device")
            with removing_apps(auth, stores, scope, sys.stderr, []):
                revoked = store.set_passphrase_hash(payload.get("hash"), keep_device=keep if isinstance(keep, str) else None, **extra)
            return reply({"ok": True, "revoked": revoked})
        if (group, verb) == ("owner-hash", "set") and scope == "chat" and "hash" in payload:
            keep = payload.get("keep_device")
            revoked = store.set_owner_hash(payload["hash"], revoke_devices=payload.get("revoke_devices") is not False,
                                           keep_device=keep if isinstance(keep, str) else None)
            return reply({"ok": True, "revoked": revoked})
        if (group, verb) == ("passphrase", "clear"):
            with removing_apps(auth, stores, scope, sys.stderr, []):
                revoked = store.clear_passphrase()
            return reply({"ok": True, "revoked": revoked})
        if (group, verb) == ("devices", "revoke") and isinstance(payload.get("id"), str):
            return reply({"ok": True, "found": store.revoke(payload["id"])})
        if (group, verb) == ("devices", "revoke-all"):
            keep = payload.get("keep")
            return reply({"ok": True, "revoked": store.revoke_all(keep=keep if isinstance(keep, str) else None)})
        return reply({"ok": False, "kind": "store", "message": "unknown helper command"}, 2)
    except auth.PassphraseChanged as exc:
        return reply({"ok": False, "kind": "changed", "message": str(exc)}, 1)
    except auth.DeviceLimitError as exc:
        return reply({"ok": False, "kind": "limit", "message": str(exc)}, 1)
    except auth.AuthError as exc:
        return reply({"ok": False, "kind": "auth", "message": str(exc)}, 1)
    except (auth.StoreError, OSError) as exc:
        return reply({"ok": False, "kind": "store", "message": getattr(exc, "strerror", None) or str(exc)}, 1)
    except ValueError as exc:
        return reply({"ok": False, "kind": "store", "message": str(exc)}, 2)


def boat_command(auth: Any, stores: dict[str, Any], verb: str, out: TextIO, err: TextIO, left: list[bool]) -> int:
    """``passphrase generate|sync boat`` for the installer and ``vesselstackctl access``. ``generate`` is easy mode
    only; in strict mode ``sync`` removes the owner code from Boat Chat."""
    panel = stores["panel"]
    if not panel.easy and verb != "sync":
        err.write("The boat code is only used in easy sign-in mode. In strict mode use: passphrase set panel|chat\n")
        return 1
    if verb == "generate":
        if panel.current_hash() is not None:
            err.write("A boat code is already set; nothing was changed. To change it: vesselstackctl passphrase set boat\n")
            return 3
        code = auth.new_boat_code()
        with removing_apps(auth, stores, "panel", err, left):
            panel.set_passphrase(code, expect_hash=None)
        # Shown before Boat Chat is updated: a failure there must not lose the only copy.
        out.write(f"\nBoat code: {code}\nWrite it down. It opens the Control Panel and Boat Chat.\n"
                  "Change it with: sudo vesselstackctl passphrase set boat\n\n")
        out.flush()
    if stores["chat"].path.parent.is_dir():
        sync_owner_code(stores)
    return 0


@contextlib.contextmanager
def removing_apps(auth: Any, stores: dict[str, Any], scope: str, err: TextIO, left: list[bool]):
    """Around one write of a passphrase.  Only the Control Panel's removes connected AI apps."""
    if scope != "panel":
        yield
        return
    apps = None
    try:
        with auth.panel_passphrase_change(stores["panel"]) as apps:
            yield
    finally:
        if apps is not None and apps.removed:
            err.write(auth.APPS_REMOVED + "\n")
        if apps is not None and apps.left:
            err.write((auth.APPS_LEFT_BLOCKED if apps.blocked else auth.APPS_LEFT) + "\n")
            left.append(True)


def passphrase_command(auth: Any, stores: dict[str, Any], verb: str, rest: list[str], stdin: TextIO, out: TextIO, err: TextIO,
                       left: list[bool]) -> int:
    if verb == "status":
        if not scope_ok(rest[:1], err, required=False) or len(rest) > 1:
            return 2
        for scope in (rest or list(SCOPES)):
            out.write(f"{scope} passphrase: {'set' if stores[scope].passphrase_set() else 'not set'}\n")
            out.write(f"{scope} signed-in devices: {len(stores[scope].list_devices())}\n")
        return 0
    if verb in ("generate", "sync"):
        if rest != ["boat"]:
            err.write(usage())
            return 2
        return boat_command(auth, stores, verb, out, err, left)
    if verb == "clear":
        if len(rest) != 1 or rest[0] not in SCOPES:
            err.write(usage())
            return 2
        with removing_apps(auth, stores, rest[0], err, left):
            revoked = stores[rest[0]].clear_passphrase()
        extra = " The long token still works." if rest[0] == "panel" else " The Access code still works."
        if rest[0] == "chat" and stores["chat"].easy and stores["chat"].owner_code_set():
            out.write(f"Boat Chat crew passphrase removed; {revoked} signed-in device(s) revoked. The owner's boat code still works.\n")
            return 0
        out.write(f"{NAMES[rest[0]]} passphrase sign-in is off; {revoked} signed-in device(s) revoked.{extra}\n")
        if rest[0] == "panel":
            follow_panel_change(stores, out, cleared=True)
        return 0
    if verb == "set":
        flags = [item for item in rest if item.startswith("--")]
        positional = [item for item in rest if not item.startswith("--")]
        if len(positional) != 1 or positional[0] not in (*SCOPES, "boat") or any(flag != "--stdin" for flag in flags):
            err.write(usage())
            return 2
        scope = positional[0]
        if scope == "boat" and not stores["panel"].easy:
            err.write("The boat code is only used in easy sign-in mode. In strict mode use: passphrase set panel|chat\n")
            return 1
        name = "boat code" if scope == "boat" else f"{NAMES[scope]} passphrase"
        if flags:
            first = stdin.readline().rstrip("\r\n")
        else:
            if not stdin.isatty():
                err.write("Refusing to read a passphrase from a pipe without --stdin.\n")
                return 2
            first = getpass.getpass(f"New {name}: ")
            if getpass.getpass("Repeat it: ") != first:
                err.write("The two entries differ; nothing was changed.\n" if scope == "boat" else
                          "The two passphrases differ; nothing was changed.\n")
                return 1
        if scope == "boat":
            return set_boat_code(auth, stores, first, out, err, left)
        with removing_apps(auth, stores, scope, err, left):
            revoked = stores[scope].set_passphrase(first)
        out.write(f"{NAMES[scope]} passphrase set; {revoked} previously signed-in device(s) revoked.\n")
        if scope == "panel":
            follow_panel_change(stores, out)
        return 0
    if verb == "set-hash":
        flags = [item for item in rest if item.startswith("--")]
        positional = [item for item in rest if not item.startswith("--")]
        if len(positional) != 1 or positional[0] not in SCOPES or any(flag != "--if-unset" for flag in flags):
            err.write(usage())
            return 2
        scope, hash_line = positional[0], stdin.readline().strip()
        if flags:
            try:
                with removing_apps(auth, stores, scope, err, left):
                    revoked = stores[scope].set_passphrase_hash(hash_line, expect_hash=None)
            except auth.PassphraseChanged:
                err.write(f"A {NAMES[scope]} passphrase is already set; left unchanged.\n")
                return EXIT_ALREADY_SET
        else:
            with removing_apps(auth, stores, scope, err, left):
                revoked = stores[scope].set_passphrase_hash(hash_line)
        out.write(f"{NAMES[scope]} passphrase set from a prepared hash; {revoked} previously signed-in device(s) revoked.\n")
        if scope == "panel":
            follow_panel_change(stores, out)
        return 0
    err.write(usage())
    return 2


def set_boat_code(auth: Any, stores: dict[str, Any], code: str, out: TextIO, err: TextIO, left: list[bool]) -> int:
    with removing_apps(auth, stores, "panel", err, left):
        revoked = stores["panel"].set_passphrase(code)
    out.write(f"Control Panel boat code set; {revoked} previously signed-in device(s) revoked.\n")
    if not stores["chat"].path.parent.is_dir():
        out.write("Boat Chat has no sign-in directory here, so only the Control Panel was changed.\n")
        return 0
    try:
        revoked = sync_owner_code(stores)
    except (auth.AuthError, auth.StoreError, OSError) as exc:
        err.write(f"The Control Panel code changed, but Boat Chat was NOT updated: {exc}\nRun the same command again.\n")
        return 1
    out.write(f"The same code now opens Boat Chat; {revoked} Boat Chat device(s) signed out.\n")
    return 0


def devices_command(auth: Any, stores: dict[str, Any], verb: str, rest: list[str], out: TextIO, err: TextIO) -> int:
    def pick(arguments: list[str]) -> Any:
        return stores[arguments[0] if arguments else "panel"]
    if verb == "list":
        if not scope_ok(rest, err, required=False) or len(rest) > 1:
            return 2
        store = pick(rest)
        devices = store.list_devices()
        if not devices:
            out.write("No signed-in devices.\n")
        for device in devices:
            role = f"  {device['role']}" if "role" in device else ""
            out.write(f"{device['id']}  {device['label']}{role}  created {stamp(device['created'])}  last seen {stamp(device['last_seen'])}  expires {stamp(device['expires'])}\n")
        return 0
    if verb == "revoke":
        if not rest or len(rest) > 2 or not scope_ok(rest[1:], err, required=False):
            err.write(usage())
            return 2
        if pick(rest[1:]).revoke(rest[0]):
            out.write(f"Revoked {rest[0]}.\n")
            return 0
        err.write(f"No signed-in device with id {rest[0]}.\n")
        return 1
    if verb == "revoke-all":
        if not scope_ok(rest, err, required=False) or len(rest) > 1:
            return 2
        out.write(f"Revoked {pick(rest).revoke_all()} device(s).\n")
        return 0
    err.write(usage())
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
