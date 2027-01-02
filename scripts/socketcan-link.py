#!/usr/bin/env python3
"""Bring a SocketCAN interface up for vesselstack-socketcan.service without disturbing a live bus.

    socketcan-link.py up can0 --bitrate 250000 --restart-ms 100
    socketcan-link.py up vcan0
    socketcan-link.py check can0 --bitrate 250000 --restart-ms 100   (read only)

The interface is only ever configured while it is down. An interface that is already up is never taken down:
a program that reads it (such as a Signal K server that VesselStack does not run) would lose its connection, and
some do not reconnect. So an up interface at the requested bit rate is left as it is, and an up interface at
another bit rate, or one whose bit rate cannot be read, is reported and left as it is.

Exit status: 0 the interface is up at the requested settings; 1 it is missing or could not be read or brought up
(the unit retries: a late or replugged adapter); 2 bad arguments; 3 it is up at other settings or they cannot be
confirmed (the unit does not retry: only the owner can decide to take a live bus down). Never sends a CAN frame.
`check` changes nothing and answers the same, plus 4 when the interface is down. vesselstackctl status and
configure-hardware.sh use it for a unit that is already active, whose start does not run again.
Installed by install.sh as /usr/local/libexec/vesselstack/socketcan-link.py, outside the application folder, so
the unit can start at boot while a restore is putting that folder back.
"""

import json
import re
import shutil
import subprocess
import sys

USAGE = ("usage: socketcan-link.py up|check IFACE [--bitrate BITS --restart-ms MS] "
         "(bit rate and restart-ms for can* only)")
IFACE_RE = re.compile(r"^v?can[0-9]{1,3}$")
NUMBER_RE = re.compile(r"^[0-9]{1,9}$")
MISSING, USAGE_ERROR, MISMATCH, DOWN = 1, 2, 3, 4


def parse(argv):
    """(action, interface, bit rate, restart-ms), or None for bad arguments."""
    if len(argv) < 2 or argv[0] not in ("up", "check"):
        return None
    found = parse_link(argv[1:])
    return None if found is None else (argv[0],) + found


def parse_link(argv):
    if not IFACE_RE.match(argv[0]):
        return None
    iface, rest, options = argv[0], argv[1:], {}
    while rest:
        if len(rest) < 2 or rest[0] not in ("--bitrate", "--restart-ms") or rest[0] in options \
                or not NUMBER_RE.match(rest[1]):
            return None
        options[rest[0]] = int(rest[1])
        rest = rest[2:]
    if iface.startswith("vcan"):
        return (iface, None, None) if not options else None
    if set(options) != {"--bitrate", "--restart-ms"} or options["--bitrate"] <= 0:
        return None
    return iface, options["--bitrate"], options["--restart-ms"]


def read_link(ip, iface):
    """The `ip -details -json link show` record of IFACE, or (None, why)."""
    try:
        result = subprocess.run([ip, "-details", "-json", "link", "show", "dev", iface],
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    if result.returncode != 0:
        return None, (result.stderr or result.stdout).strip() or f"ip exited with status {result.returncode}"
    try:
        records = json.loads(result.stdout)
    except ValueError:
        return None, "ip gave an answer that is not JSON (iproute2 too old for -json?)"
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        return None, "ip gave an unexpected answer"
    return records[0], ""


def say(text):
    print(text, flush=True)


def main(argv):
    parsed = parse(argv)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return USAGE_ERROR
    action, iface, bitrate, restart_ms = parsed
    ip = shutil.which("ip") or "/usr/sbin/ip"
    link, why = read_link(ip, iface)
    if link is None:
        print(f"SocketCAN interface {iface} not detected or not readable: {why}", file=sys.stderr)
        return MISSING
    flags = link.get("flags") if isinstance(link.get("flags"), list) else []
    if "UP" in flags:
        return already_up(iface, link, bitrate, restart_ms)
    if action == "check":
        say(f"{iface} is down. vesselstack-socketcan.service brings it up"
            + (f" at {bitrate} bit/s" if bitrate else "") + " when it starts.")
        return DOWN
    command = [ip, "link", "set", iface, "up"]
    if bitrate is not None:
        command += ["type", "can", "bitrate", str(bitrate), "restart-ms", str(restart_ms)]
    try:
        result = subprocess.run(command, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Could not bring {iface} up: {error}", file=sys.stderr)
        return MISSING
    if result.returncode != 0:
        print(f"Could not bring {iface} up (ip exited with status {result.returncode})", file=sys.stderr)
        return MISSING
    say(f"{iface} was down; brought it up" + (f" at {bitrate} bit/s, restart-ms {restart_ms}." if bitrate else "."))
    return 0


def already_up(iface, link, bitrate, restart_ms):
    keep = "It is left up as it is: taking it down would cut off every program reading it, such as a Signal K server."
    if bitrate is None:
        say(f"{iface} is already up. {keep}")
        return 0
    info = link.get("linkinfo") if isinstance(link.get("linkinfo"), dict) else {}
    data = info.get("info_data") if isinstance(info.get("info_data"), dict) else {}
    timing = data.get("bittiming") if isinstance(data.get("bittiming"), dict) else {}
    current = timing.get("bitrate")
    owner_step = (f"If nothing must keep reading {iface} (stop the programs that do, such as the Signal K server, "
                  f"first), the owner can run: sudo ip link set {iface} down && "
                  "sudo systemctl restart vesselstack-socketcan.service")
    if info.get("info_kind") != "can":
        print(f"ERROR {iface} is up but is not a CAN interface (kind {info.get('info_kind') or 'unknown'}). "
              "VesselStack left it as it is. Check SOCKETCAN_INTERFACE.", file=sys.stderr)
        return MISMATCH
    if not isinstance(current, int) or isinstance(current, bool):
        print(f"ERROR {iface} is up, but its bit rate cannot be read, so VesselStack cannot confirm it is "
              f"SOCKETCAN_BITRATE={bitrate}. {keep} Check it with: ip -details link show {iface}. "
              f"{owner_step}", file=sys.stderr)
        return MISMATCH
    if current != bitrate:
        print(f"ERROR {iface} is up at {current} bit/s, but SOCKETCAN_BITRATE is {bitrate}. VesselStack does not "
              f"change the bit rate of a live CAN interface. {keep} If the bus runs at {current} bit/s, set "
              f"SOCKETCAN_BITRATE={current}. To apply {bitrate}: {owner_step}", file=sys.stderr)
        return MISMATCH
    say(f"{iface} is already up at {bitrate} bit/s. {keep}")
    current_restart = data.get("restart_ms")
    if current_restart != restart_ms:
        say(f"NOTE {iface} has restart-ms {current_restart if current_restart is not None else 'unknown'}, not "
            f"{restart_ms}. Left as it is; it takes effect the next time {iface} is brought up by VesselStack.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
