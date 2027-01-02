"""A synthetic systemd and ip(8) for the SocketCAN lifecycle tests. Nothing real is started, stopped or sent.

`ip` keeps a fictional CAN link in a JSON file and behaves like the kernel where it matters: `link set DEV up type
can bitrate N` on a link that is already up fails with "Device or resource busy" (exit 2), and `-details -json link
show` answers like iproute2. Every change of the link (down, up) is logged, so a test can prove the link was never
cycled.

`systemctl` runs vesselstack-socketcan.service the way systemd would: the unit file merged with its drop-ins (an empty
`ExecStart=`-style assignment resets the list), ExecStartPre lines (a leading "-" ignores a failure), ExecStart, and
ExecStop on stop. A start of an active unit does nothing; a failed start records ExecMainStatus. Every other unit is
logged and succeeds. Paths of the real system in Exec lines are mapped into the test's system root.
"""

import json
import os
import sys
from pathlib import Path

UNIT = "vesselstack-socketcan.service"

FAKE_IP = r'''#!PYTHON
import json, os, sys
state_path, log_path = os.environ["SIM_LINKS"], os.environ["SIM_IP_LOG"]
args = sys.argv[1:]
links = json.load(open(state_path)) if os.path.exists(state_path) else {}
def save():
    json.dump(links, open(state_path, "w"))
def log(text):
    open(log_path, "a").write(text + "\n")
if args[:3] == ["-details", "-json", "link"] and args[3:4] == ["show"]:
    dev = args[-1]
    if dev not in links:
        sys.stderr.write('Device "%s" does not exist.\n' % dev); sys.exit(1)
    link = links[dev]
    kind = "vcan" if dev.startswith("vcan") else "can"
    record = {"ifname": dev, "flags": ["NOARP", "UP", "LOWER_UP"] if link["up"] else ["NOARP"],
              "linkinfo": {"info_kind": kind}}
    if kind == "can":
        data = {"restart_ms": link.get("restart_ms", 0)}
        if link.get("bitrate") is not None:
            data["bittiming"] = {"bitrate": link["bitrate"]}
        record["linkinfo"]["info_data"] = data
    print(json.dumps([record])); sys.exit(0)
if args[:2] == ["link", "set"]:
    rest = args[2:]
    if rest and rest[0] == "dev":
        rest = rest[1:]
    dev, words = rest[0], rest[1:]
    if dev not in links:
        sys.stderr.write("Cannot find device \"%s\"\n" % dev); sys.exit(1)
    link = links[dev]
    if "down" in words:
        link["up"] = False; save(); log("down " + dev); sys.exit(0)
    if "up" in words:
        if "bitrate" in words:
            if link["up"]:
                sys.stderr.write("RTNETLINK answers: Device or resource busy\n"); sys.exit(2)
            link["bitrate"] = int(words[words.index("bitrate") + 1])
        if "restart-ms" in words:
            link["restart_ms"] = int(words[words.index("restart-ms") + 1])
        link["up"] = True; save(); log("up " + " ".join([dev] + [w for w in words if w != "up"])); sys.exit(0)
if args[:2] == ["link", "add"]:
    sys.exit(0)
sys.exit(0)
'''

FAKE_SYSTEMCTL = r'''#!PYTHON
import json, os, re, shlex, subprocess, sys
UNIT = "vesselstack-socketcan.service"
root = os.environ.get("VESSELSTACK_SYSTEM_ROOT", "")
systemd_dir = root + "/etc/systemd/system"
state_path, log_path = os.environ["SIM_UNITS"], os.environ["SIM_SYSTEMCTL_LOG"]
python = os.environ["SIM_PYTHON"]
args = sys.argv[1:]
open(log_path, "a").write("systemctl " + " ".join(args) + "\n")
state = json.load(open(state_path)) if os.path.exists(state_path) else {}
def save():
    json.dump(state, open(state_path, "w"))
def unit_state(name):
    return state.setdefault(name, {"active": name in os.environ.get("SIM_ACTIVE", "").split(), "status": 0,
                                   "enabled": False})
def effective(name):
    lists = {"ExecStartPre": [], "ExecStart": [], "ExecStop": []}
    files = [os.path.join(systemd_dir, name)]
    d = os.path.join(systemd_dir, name + ".d")
    if os.path.isdir(d):
        files += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".conf")]
    for f in files:
        if not os.path.exists(f):
            continue
        for line in open(f).read().splitlines():
            m = re.match(r"^(ExecStartPre|ExecStart|ExecStop)=(.*)$", line)
            if not m:
                continue
            if m.group(2) == "":
                lists[m.group(1)] = []
            else:
                lists[m.group(1)].append(m.group(2))
    return lists
def run(line):
    ignore = line.startswith("-")
    line = line.lstrip("-")
    line = line.replace("/usr/local/libexec/vesselstack/", root + "/usr/local/libexec/vesselstack/")
    words = shlex.split(line)
    words[0] = {"/usr/sbin/ip": "ip", "/usr/sbin/modprobe": "true", "/bin/true": "true",
                "/usr/bin/python3": python}.get(words[0], words[0])
    rc = subprocess.run(words).returncode
    return 0 if ignore else rc
def start(name):
    s = unit_state(name)
    if name != UNIT:
        if name in os.environ.get("SIM_FAIL_START", "").split():
            return 1
        s["active"] = True; return 0
    if s["active"]:
        return 0
    lists = effective(name)
    for line in lists["ExecStartPre"] + lists["ExecStart"]:
        rc = run(line)
        if rc != 0:
            s["status"] = rc; s["active"] = False; save(); return 1
    s["status"] = 0; s["active"] = True; save(); return 0
def stop(name):
    s = unit_state(name)
    if name == UNIT and s["active"]:
        for line in effective(name)["ExecStop"]:
            run(line)
    s["active"] = False; save(); return 0
flags = [a for a in args if a.startswith("-")]
words = [a for a in args if not a.startswith("-")]
cmd, rest = (words[0], words[1:]) if words else ("", [])
if cmd == "show":
    prop = args[args.index("-p") + 1] if "-p" in args else ""
    for a in args:
        if a.startswith("--property="):
            prop = a.split("=", 1)[1]
    name = rest[-1]
    rest = [r for r in rest if r != prop]
    s = unit_state(name)
    value = {"LoadState": "loaded", "ExecMainStatus": str(s["status"]),
             "ActiveState": "active" if s["active"] else ("failed" if s["status"] else "inactive"),
             "Type": "oneshot" if name == UNIT else "simple"}.get(prop, "")
    print(value); save(); sys.exit(0)
rc = 0
if cmd == "is-active":
    sys.exit(0 if unit_state(rest[-1])["active"] else 3)
if cmd == "is-enabled":
    sys.exit(0 if unit_state(rest[-1])["enabled"] else 1)
if cmd == "is-failed":
    s = unit_state(rest[-1]); sys.exit(0 if (not s["active"] and s["status"]) else 1)
for name in rest:
    if cmd == "start":
        rc |= start(name)
    elif cmd == "stop":
        rc |= stop(name)
    elif cmd == "restart":
        stop(name); rc |= start(name)
    elif cmd == "enable":
        unit_state(name)["enabled"] = True
        if "--now" in flags:
            rc |= start(name)
    elif cmd == "disable":
        unit_state(name)["enabled"] = False
        if "--now" in flags:
            stop(name)
save()
sys.exit(1 if rc else 0)
'''


class CanSim:
    """A fictional boat computer: a system root, a CAN link, and the fake ip and systemctl in a bin folder."""

    def __init__(self, base, links=None, active=()):
        self.base = Path(base)
        self.bin = self.base / "sim-bin"
        self.system = self.base / "system"
        self.systemd = self.system / "etc/systemd/system"
        self.libexec = self.system / "usr/local/libexec/vesselstack"
        for folder in (self.bin, self.systemd, self.libexec):
            folder.mkdir(parents=True, exist_ok=True)
        self.links_file = self.base / "links.json"
        self.ip_log = self.base / "ip.log"
        self.systemctl_log = self.base / "systemctl.log"
        self.units_file = self.base / "units.json"
        self.links_file.write_text(json.dumps(links if links is not None else
                                              {"can0": {"up": True, "bitrate": 250000, "restart_ms": 100}}))
        for name, text in (("ip", FAKE_IP), ("systemctl", FAKE_SYSTEMCTL)):
            (self.bin / name).write_text(text.replace("#!PYTHON", "#!" + sys.executable, 1))
            (self.bin / name).chmod(0o755)
        (self.bin / "true").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "true").chmod(0o755)
        self.active = " ".join(active)

    def install_helper(self, source):
        (self.libexec / "socketcan-link.py").write_text(Path(source).read_text())

    def env(self, **extra):
        env = dict(os.environ, PATH=os.pathsep.join([str(self.bin), os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
                   VESSELSTACK_SYSTEM_ROOT=str(self.system), SIM_LINKS=str(self.links_file), SIM_IP_LOG=str(self.ip_log),
                   SIM_UNITS=str(self.units_file), SIM_SYSTEMCTL_LOG=str(self.systemctl_log),
                   SIM_PYTHON=sys.executable, SIM_ACTIVE=self.active, PYTHONDONTWRITEBYTECODE="1")
        env.update(extra)
        return env

    def link(self, dev="can0"):
        return json.loads(self.links_file.read_text())[dev]

    def links_set(self, dev="can0", **values):
        """Changes the fictional link behind the fakes' back (someone ran ip by hand); not logged as a change."""
        links = json.loads(self.links_file.read_text())
        links[dev].update(values)
        self.links_file.write_text(json.dumps(links))

    def link_changes(self):
        return self.ip_log.read_text().splitlines() if self.ip_log.exists() else []

    def systemctl_calls(self):
        return self.systemctl_log.read_text().splitlines() if self.systemctl_log.exists() else []

    def unit(self, name=UNIT):
        units = json.loads(self.units_file.read_text()) if self.units_file.exists() else {}
        return units.get(name, {})

    def set_unit(self, name=UNIT, **values):
        units = json.loads(self.units_file.read_text()) if self.units_file.exists() else {}
        units.setdefault(name, {"active": False, "status": 0, "enabled": False}).update(values)
        self.units_file.write_text(json.dumps(units))
