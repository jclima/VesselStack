#!/usr/bin/env bash
# The write service as a real process on Linux: real users, real SO_PEERCRED, real signals.
#
# Run as root in a disposable Linux container or a CI runner: it creates three users and removes them.
# It needs bash, python3 (3.9 or newer, standard library only) and useradd or adduser.  It uses only
# loopback, so no network is needed.  All tokens and entities are fictional.
#
#   docker run --rm --name "aw-linux-$$" --network none --cpus 2 --memory 512m \
#     -v "$PWD:/src:ro" IMAGE_WITH_PYTHON3 bash /src/tests/test-agent-write-linux.sh
set -euo pipefail

[ "$(uname -s)" = Linux ] && [ "$(id -u)" = 0 ] || { echo "Run this as root on Linux." >&2; exit 2; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE=vsaw-service CHAT=vsaw-chat OTHER=vsaw-other
WORK="$(mktemp -d)"
CREATED=()

cleanup() {
  for user in "${CREATED[@]:-}"; do
    [ -n "$user" ] && { userdel "$user" 2>/dev/null || deluser "$user" 2>/dev/null || true; }
  done
  rm -rf "$WORK"
}
trap cleanup EXIT

for user in "$SERVICE" "$CHAT" "$OTHER"; do
  id "$user" >/dev/null 2>&1 && { echo "User $user already exists; refusing to touch it." >&2; exit 2; }
  if command -v useradd >/dev/null; then
    useradd --system --no-create-home --shell /usr/sbin/nologin "$user"
  else
    adduser -S -D -H "$user"
  fi
  CREATED+=("$user")
done

# Copies the service's users can read, whatever the mount's permissions are.
mkdir -p "$WORK/app" "$WORK/run" "$WORK/state" "$WORK/cred"
cp "$ROOT"/agent-write/*.py "$ROOT/tests/fixtures/fake_ha_rest.py" "$WORK/app/"
chmod 0755 "$WORK" "$WORK/app" "$WORK/run"
chmod 0644 "$WORK"/app/*.py
printf 'fictional-admin-token\n' >"$WORK/cred/ha-token"
chown -R "$SERVICE" "$WORK/run" "$WORK/state" "$WORK/cred"
chmod 0700 "$WORK/state" "$WORK/cred"
chmod 0400 "$WORK/cred/ha-token"

PYTHONDONTWRITEBYTECODE=1 WORK="$WORK" SERVICE="$SERVICE" CHAT="$CHAT" OTHER="$OTHER" python3 -B - <<'PY'
import json
import os
import pwd
import signal
import socket
import stat
import subprocess
import sys
import time

WORK = os.environ["WORK"]
sys.path.insert(0, WORK + "/app")
import fake_ha_rest as fake

SERVICE, CHAT, OTHER = (pwd.getpwnam(os.environ[name]) for name in ("SERVICE", "CHAT", "OTHER"))
SOCKET = WORK + "/run/agent-write.sock"
HEATER, SENSOR = "switch.cabin_heater", "sensor.cabin_temperature"
HEX, SHA = "0" * 32, "0" * 64
failures = []


def check(what, good, detail=""):
    print("%s %s" % ("ok  " if good else "FAIL", what) + ("" if good else "  " + str(detail)[:300]))
    if not good:
        failures.append(what)


def ask(account, request, path=SOCKET):
    """Connect as `account` (None is root) in a child process and return the answer, or None."""
    program = """
import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(30); s.connect(sys.argv[1])
try:
    s.sendall(sys.stdin.buffer.read())
except (BrokenPipeError, ConnectionResetError):
    pass
data = b""
try:
    while True:
        piece = s.recv(65536)
        if not piece: break
        data += piece
except ConnectionResetError:
    pass
sys.stdout.buffer.write(data)
"""

    def become():
        if account is not None:
            os.setgroups([])
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)

    done = subprocess.run([sys.executable, "-I", "-c", program, path], input=json.dumps(request).encode() + b"\n",
                          capture_output=True, preexec_fn=become, timeout=60)
    if done.returncode:
        return {"ok": False, "code": "client_failed", "message": done.stderr.decode()[-300:]}
    return json.loads(done.stdout) if done.stdout else None


def call(account, op, **args):
    return ask(account, {"v": 1, "op": op, "args": args})


def start(env_changes=None, account=SERVICE):
    env = {"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1", "AGENT_WRITE_SOCKET": SOCKET,
           "AGENT_WRITE_HA_URL": ha.url, "AGENT_WRITE_SUBMIT_UIDS": str(CHAT.pw_uid),
           "AGENT_WRITE_APPROVE_UIDS": "0", "AGENT_WRITE_LIMITED_LOADS": "on",
           "STATE_DIRECTORY": WORK + "/state", "CREDENTIALS_DIRECTORY": WORK + "/cred"}
    env.update(env_changes or {})

    def become():
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)

    log = open(WORK + "/service.log", "ab")
    process = subprocess.Popen([sys.executable, "-B", WORK + "/app/server.py"], env=env, stderr=log, stdout=log,
                               preexec_fn=become)
    log.close()
    return process


def wait_up(process):
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            if (call(None, "health") or {}).get("ok"):
                return True
        except ValueError:
            pass
        time.sleep(0.1)
    return False


def stop(process, number=signal.SIGTERM):
    process.send_signal(number)
    try:
        return process.wait(29)  # TimeoutStopSec=30
    except subprocess.TimeoutExpired:
        process.kill()
        return "timed out"


ha = fake.FakeHA().start()
ha.set_state(SENSOR, "39", {"unit_of_measurement": "°F", "friendly_name": "Cabin temperature"})
ha.set_state("sensor.cabin_humidity", "42", {"unit_of_measurement": "%", "friendly_name": "Cabin humidity"})
ha.set_state(HEATER, "off", {"friendly_name": "Cabin heater"})
ha.set_state("switch.example_load", "off", {"friendly_name": "Example load"})

process = start()
try:
    check("the service starts as an unprivileged user", wait_up(process), open(WORK + "/service.log").read())
    mode = os.lstat(SOCKET).st_mode
    check("the socket is mode 0666", stat.S_ISSOCK(mode) and stat.S_IMODE(mode) == 0o666, oct(mode))

    heater = {"name": "Cabin heater below 40", "sensor_entity": SENSOR, "target_entity": HEATER, "on_below": 40,
              "off_above": 45, "unit": "F", "for_minutes": 5, "target_kind": "heater",
              "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}
    submit = dict(kind="threshold_switch", payload=heater, origin={"label": "linux test"})
    ARGS = {"submit": submit, "get": {"id": HEX}, "list": {}, "health": {},
            "approve": {"id": HEX, "payload_sha256": SHA, "card_sha256": SHA, "attested": True},
            "reject": {"id": HEX}, "undo": {"id": HEX}, "reset_limit": {"id": HEX}}

    # An account in neither list is closed before a byte is read.
    for op, args in ARGS.items():
        answer = call(OTHER, op, **args)
        check("unrelated user: %s gets nothing" % op, answer is None, answer)
    idle = subprocess.run(
        [sys.executable, "-I", "-c", "import socket,sys; s=socket.socket(socket.AF_UNIX); s.settimeout(5); "
         "s.connect(sys.argv[1]); sys.exit(0 if s.recv(1)==b'' else 1)", SOCKET],
        preexec_fn=lambda: (os.setgroups([]), os.setgid(OTHER.pw_gid), os.setuid(OTHER.pw_uid)), timeout=20)
    check("unrelated user is closed without sending anything", idle.returncode == 0, idle.returncode)
    check("the service user itself is not a client", call(SERVICE, "health") is None)
    check("nothing was proposed by refused accounts", call(None, "list")["result"] == [])

    for op in ("list", "approve", "reject", "undo", "reset_limit"):
        answer = call(CHAT, op, **ARGS[op])
        check("chat user: %s is forbidden" % op, answer and answer.get("code") == "forbidden", answer)
    answer = call(None, "submit", **submit)
    check("root: submit is forbidden", answer and answer.get("code") == "forbidden", answer)

    first = call(CHAT, "submit", **submit)
    check("chat user: submit is allowed", first["ok"], first)
    row = first["result"]
    check("chat user: get is allowed", call(CHAT, "get", id=row["id"])["ok"])
    check("chat user: health is allowed", call(CHAT, "health")["ok"])
    check("root: get is allowed", call(None, "get", id=row["id"])["ok"])
    check("root: list is allowed", len(call(None, "list")["result"]) == 1)
    check("root: health is allowed", call(None, "health")["ok"])
    approval = dict(id=row["id"], payload_sha256=row["payload_sha256"], card_sha256=row["card_sha256"], attested=True)
    answer = call(None, "approve", **approval)
    check("root: approve is allowed", answer["ok"] and answer["result"]["status"] == "applied", answer)
    answer = call(None, "reset_limit", id=row["id"])
    check("root: reset_limit is allowed", answer["code"] == "precondition", answer)
    answer = call(None, "undo", id=row["id"])
    check("root: undo is allowed", answer["ok"] and answer["result"]["record"]["status"] == "undone", answer)

    other = call(CHAT, "submit", kind="threshold_switch", origin={}, payload=dict(
        {k: v for k, v in heater.items() if k != "max_on_minutes"}, name="Example load below 40",
        target_entity="switch.example_load", target_kind="other", sensor_entity="sensor.cabin_humidity",
        unit="%"))
    check("root: reject is allowed", call(None, "reject", id=other["result"]["id"])["result"]["status"] == "rejected")

    # SIGTERM with a heater on.
    again = call(CHAT, "submit", **submit)["result"]
    answer = call(None, "approve", id=again["id"], payload_sha256=again["payload_sha256"],
                  card_sha256=again["card_sha256"], attested=True)
    check("a second heater automation is applied", answer["ok"], answer)
    ha.set_state(HEATER, "on")
    started = time.monotonic()
    code = stop(process)
    check("SIGTERM exits 0", code == 0, code)
    check("SIGTERM turned the heater off", ha.state(HEATER) == "off", ha.state(HEATER))
    check("SIGTERM finished within 25 s", time.monotonic() - started < 25)
    check("the socket file is removed", not os.path.lexists(SOCKET))

    # A stale socket is replaced; a symlink is not followed.
    old = socket.socket(socket.AF_UNIX)
    old.bind(SOCKET)
    old.close()
    os.chown(SOCKET, SERVICE.pw_uid, SERVICE.pw_gid)
    process = start()
    check("a stale socket is replaced", wait_up(process), open(WORK + "/service.log").read())
    check("SIGINT exits 0", stop(process, signal.SIGINT) == 0)
    os.symlink(WORK + "/elsewhere", SOCKET)
    process = start()
    code = process.wait(20)
    check("a symlink at the socket path exits 2", code == 2 and not os.path.lexists(WORK + "/elsewhere"), code)
    os.unlink(SOCKET)

    # No usable token: health answers, writes are refused, nothing is sent to Home Assistant.
    ha.calls.clear()
    process = start({"CREDENTIALS_DIRECTORY": WORK + "/nowhere"})
    check("without a token it still starts", wait_up(process))
    check("health says the token is missing", call(None, "health")["result"]["token"] == "missing")
    check("submit without a token is refused", call(CHAT, "submit", **submit)["code"] == "no_token")
    check("SIGTERM exits 0 without a token", stop(process) == 0)
    check("nothing was sent to Home Assistant", ha.calls == [], ha.calls)

    for name, change in (("a remote Home Assistant URL", {"AGENT_WRITE_HA_URL": "http://192.0.2.1:8123"}),
                         ("another approve UID", {"AGENT_WRITE_APPROVE_UIDS": str(CHAT.pw_uid)}),
                         ("root as a submitter", {"AGENT_WRITE_SUBMIT_UIDS": "0"})):
        process = start(change)
        code = process.wait(20)
        check("%s exits 2" % name, code == 2, code)
    check("the token is not in the log", "fictional-admin-token" not in open(WORK + "/service.log").read())
finally:
    if process.poll() is None:
        process.kill()
    ha.stop()

print("%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
PY
echo "agent-write Linux test passed"
