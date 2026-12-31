"""The real Control Panel routes over the real vesselstackctl and mcp_admin.py.

Run by tests/test-agent-mcp-ctl.sh inside its disposable container, with that script's stand-in systemctl and
tailscale.  All data is fictional.  Arguments: the installed root, the controller, the current passphrase.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT, CTL, PASSPHRASE = sys.argv[1:4]
PORT = 18780
BASE = "http://127.0.0.1:%d" % PORT
TOKEN = "example-control-token-for-tests"


def call(method, path, body=None):
    headers = {"X-VesselStack-Token": TOKEN, "Origin": BASE, "Content-Type": "application/json"}
    request = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def check(condition, *context):
    if not condition:
        raise SystemExit("FAIL: panel: %r" % (context,))


def state():
    status, value = call("GET", "/api/agent/mcp")
    check(status == 200 and value["available"], status, value)
    return value


def switch(mode):
    body = {"mode": mode} if mode == "off" else {"mode": mode, "passphrase": PASSPHRASE}
    status, value = call("POST", "/api/agent/mcp/switch", body)
    check(status == 202, status, value)
    for _ in range(600):
        job = state()["job"]
        if job and job["number"] == value["job"] and not job["running"]:
            return job
        time.sleep(0.1)
    check(False, "job did not finish")


environment = dict(os.environ, VESSELSTACK_ROOT=ROOT, VESSELSTACK_ENV=ROOT + "/config/vesselstack.env",
                   VESSELSTACK_CTL=CTL, CONTROL_PANEL_HOST="127.0.0.1", CONTROL_PANEL_PORT=str(PORT),
                   CONTROL_PANEL_TOKEN=TOKEN)
panel = subprocess.Popen([sys.executable, "-B", ROOT + "/control-panel/app.py"], env=environment,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(100):
        try:
            call("GET", "/api/agent/mcp")
            break
        except OSError:
            time.sleep(0.2)
    job = switch("off")
    check(job["ok"], "switch off", job)
    value = state()
    check(value["mode"] == "off" and value["service"] == "inactive" and value["address"] is None, value)
    status, value = call("POST", "/api/agent/mcp/add", {"name": "panel", "days": 90, "passphrase": PASSPHRASE})
    check(status == 409 and "Turn Your own AI app on first" in value["error"], status, value)
    job = switch("read")
    check(job["ok"], job)
    value = state()
    check(value["mode"] == "read" and value["published"] and value["problem"] is None
          and value["address"] == "https://boat.example-tailnet.ts.net:8791/mcp", value)
    status, added = call("POST", "/api/agent/mcp/add", {"name": "panel", "days": 30, "passphrase": PASSPHRASE})
    check(status == 200 and added["token"].startswith("vsmcp_%s_" % added["client"]["id"]), status)
    check("panel" in [c["name"] for c in state()["clients"]], "listed", state())
    status, value = call("POST", "/api/agent/mcp/add", {"name": "panel", "days": 30, "passphrase": PASSPHRASE})
    check(status == 409 and "already connected" in value["error"], status, value)
    status, value = call("POST", "/api/agent/mcp/revoke", {"id": added["client"]["id"]})
    check(status == 200 and "panel" in value["message"], status, value)
    status, value = call("POST", "/api/agent/mcp/revoke", {"id": "ffffffff"})
    check(status == 404, status, value)

    # The lifecycle lock: status needs none, nor does removing an app.  Another change while it is held is exit 75.
    holder = subprocess.Popen([sys.executable, "-I", ROOT + "/common/lifecycle_lock.py", "run", "--root", ROOT,
                               "--system-root", "", "--", "sleep", "30"], start_new_session=True)
    try:
        time.sleep(1)
        check(state()["mode"] == "read")
        status, value = call("POST", "/api/agent/mcp/revoke", {"all": True})
        check(status == 200 and "No key works" in value["message"], status, value)
        job = switch("off")
        check(not job["ok"] and "busy" in job["message"], job)
        done = subprocess.run([CTL, "agent", "client", "revoke", "--all", "--json"], capture_output=True)
        check(done.returncode == 0, done.returncode)
        done = subprocess.run([CTL, "agent", "client", "add", "panel", "--json"], capture_output=True)
        check(done.returncode == 75, done.returncode)
    finally:
        os.killpg(holder.pid, 9)  # the group this script started
        holder.wait()
    # The usage exit the panel reads as "the installed command is older".
    for command in (["agent-mcp", "enable", "--no-such-option"], ["agent", "client", "add"]):
        done = subprocess.run([CTL, *command], capture_output=True)
        check(done.returncode == 2, command, done.returncode)

    status, added = call("POST", "/api/agent/mcp/add", {"name": "panel", "days": 30, "passphrase": PASSPHRASE})
    check(status == 200, status, added)
    changed = PASSPHRASE + "-changed"
    status, value = call("POST", "/api/auth/passphrase", {"current": PASSPHRASE, "new": changed})
    check(status == 200 and "note" not in value, status, value)
    check([c for c in state()["clients"] if c["status"] == "active"] == [], "keys survived a passphrase change")
    PASSPHRASE = changed
    job = switch("off")
    check(job["ok"], "switch off", job)
    check(state()["mode"] == "off")
finally:
    panel.kill()
    panel.wait()
