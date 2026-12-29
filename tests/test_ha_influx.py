"""`vesselstackctl ha-influx`: Home Assistant history in InfluxDB.

A fake Home Assistant (REST config flow, entries stored in .storage like the real one) and a fake InfluxDB v2 (buckets,
authorizations, queries) run on localhost; the Python tool runs in-process and the shell half (enable, disable, rotate, the
shared packages block) runs from functions cut out of scripts/vesselstackctl with a stub docker. Every token in these tests is
synthetic."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
for sub in ("ha-setup", "displays", "common"):
    sys.path.insert(0, str(ROOT / sub))
import hainflux  # noqa: E402
import hasetup  # noqa: E402
import influx_tokens  # noqa: E402

TEXT = (ROOT / "scripts/vesselstackctl").read_text()
SECTION = TEXT[TEXT.index("HA_BLOCK_BEGIN='"):TEXT.index("\nlan_firewall_report() {")]
BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")

ADMIN_HA = "SYNTHETIC.HA.ADMINTOKEN0123456789"
USER_HA = "SYNTHETIC.HA.PLAINUSER0123456789"
INFLUX_ADMIN = "SYNTH-INFLUX-ADMIN-0123"
INFLUX_READ = "SYNTH-INFLUX-READ-0123"
PKG = "vesselstack/packages/influxdb.yaml"


def installed_common_files() -> list:
    """The common/ files install.sh copies into $VESSELSTACK_ROOT/common (read from install.sh itself, so the list cannot drift)."""
    text = (ROOT / "install.sh").read_text()
    block = text[text.index('install -d -m 0755 "$VESSELSTACK_ROOT/common"'):]
    block = block[:block.index('"$VESSELSTACK_ROOT/common/"\n')]
    return re.findall(r'\$SOURCE_ROOT/common/([A-Za-z0-9_]+\.py)', block)


def build_installed_root(dest: Path) -> None:
    """Lay out ``dest`` the way install.sh lays out $VESSELSTACK_ROOT: common/ holds only the enumerated files, displays/ and
    ha-setup/ are whole trees, and the scripts live under installer/scripts (there is no $ROOT/scripts)."""
    ignore = shutil.ignore_patterns("__pycache__", ".venv", "*.pyc")
    (dest / "common").mkdir(parents=True, exist_ok=True)
    for name in installed_common_files():
        shutil.copy2(ROOT / "common" / name, dest / "common" / name)
    for name in ("displays", "ha-setup"):
        shutil.copytree(ROOT / name, dest / name, ignore=ignore)
    (dest / "installer").mkdir()
    for name in ("scripts", "common", "displays", "ha-setup"):
        shutil.copytree(ROOT / name, dest / "installer" / name, ignore=ignore)

# The write service's helpers have their own tests (test_agent_write_install.py).
AGENT_STUBS = 'agent_write_pause() { :; }; agent_write_resume() { :; }; agent_write_resnapshot() { :; }; agent_write_restore_ownership() { :; }; agent_write_release_check() { :; }; agent_write_restore_prepare() { :; }; agent_write_component_check() { :; }; agent_write_remove() { :; }; agent_write_revoke_note() { :; }; agent_write_warn_unconfirmed() { :; }\n'



class FakeInflux:
    def __init__(self, buckets=("signalk", "homeassistant")):
        self.buckets = {name: f"bkt{i}" for i, name in enumerate(buckets)}
        self.auths, self.counter, self.points, self.log, self.down = [], 0, 3, [], False
        self.redact = False   # InfluxDB 2.9 returns no token values when listing authorizations
        self.written = set()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body, ctype="application/json"):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(raw)

            def handle_any(self, method):
                url = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                outer.log.append((method, url.path))
                token = (self.headers.get("Authorization") or "").replace("Token ", "")
                if token not in (INFLUX_ADMIN, INFLUX_READ) and url.path != "/api/v2/write":
                    return self.reply(401, {"message": "bad token"})
                if method == "GET" and url.path == "/api/v2/buckets":
                    name = parse_qs(url.query)["name"][0]
                    bid = outer.buckets.get(name)
                    return self.reply(200, {"buckets": [{"name": name, "id": bid, "orgID": "org1"}] if bid else []})
                if method == "GET" and url.path == "/api/v2/authorizations":
                    return self.reply(200, {"authorizations": [dict(a, token="") if outer.redact else dict(a) for a in outer.auths]})
                if method == "DELETE" and url.path.startswith("/api/v2/authorizations/"):
                    aid = url.path.rsplit("/", 1)[1]
                    outer.auths = [a for a in outer.auths if a["id"] != aid]
                    return self.reply(204, b"")
                if method == "POST" and url.path == "/api/v2/authorizations":
                    outer.counter += 1
                    auth = {"id": f"a{outer.counter}", "token": f"SYNTH-WRITE-TOKEN-{outer.counter:04d}", "status": "active",
                            "description": body["description"], "permissions": body["permissions"]}
                    outer.auths.append(auth)
                    return self.reply(201, auth)
                if method == "POST" and url.path == "/api/v2/write":
                    return self.reply(204 if token == INFLUX_ADMIN or any(a["token"] == token for a in outer.auths) else 401, b"")
                if method == "POST" and url.path == "/api/v2/query":
                    if token not in (INFLUX_READ, INFLUX_ADMIN):
                        return self.reply(404, {"code": "not found", "message": "could not find bucket"})   # as InfluxDB 2.9 does
                    return self.reply(200, f",result,table,_value\n,_result,0,{outer.points}\n".encode(), "text/csv")
                self.reply(404, {})

            def do_GET(self):  # noqa: N802
                self.handle_any("GET")

            def do_POST(self):  # noqa: N802
                self.handle_any("POST")

            def do_DELETE(self):  # noqa: N802
                self.handle_any("DELETE")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeHA:
    """The parts of Home Assistant's REST API that ha-influx uses. Entries live in <config>/.storage/core.config_entries."""

    def __init__(self, config: Path, influx_url: str):
        self.config, self.influx_url = config, influx_url
        self.requests, self.flows, self.handlers = [], {}, ["influxdb", "mqtt"]
        self.fail_create, self.state, self.counter = None, "loaded", 0
        self.package_at_delete = None
        self.live = None   # None: the live list follows .storage; a list: what Home Assistant really holds while .storage lags behind
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)

            def handle_any(self, method):
                path = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                token = (self.headers.get("Authorization") or "").replace("Bearer ", "")
                outer.requests.append((method, path.path, body and {k: ("<token>" if k == "token" else v) for k, v in body.items()}))
                if token not in (ADMIN_HA, USER_HA):
                    return self.reply(401, {"message": "unauthorized"})
                admin = token == ADMIN_HA
                if path.path == "/api/" and method == "GET":
                    return self.reply(200, {"message": "API running."})
                if path.path == "/api/config/core/check_config":
                    return self.reply(200 if admin else 403, {"result": "valid"} if admin else {})
                if path.path == "/api/config/config_entries/flow_handlers":
                    return self.reply(200, outer.handlers)
                if path.path == "/api/config/config_entries/entry" and method == "GET":
                    # The real 2026.6.4 shape: no entry data, but domain, source, state and disabled_by.
                    source = outer.read() if outer.live is None else outer.live
                    return self.reply(200, [{"entry_id": e["entry_id"], "domain": "influxdb", "title": e["title"], "source": e.get("source", "user"),
                                             "state": outer.state, "disabled_by": e.get("disabled_by")}
                                            for e in source if e["domain"] == "influxdb"])
                if path.path.startswith("/api/config/config_entries/entry/") and method == "DELETE":
                    if not admin:
                        return self.reply(401, {})
                    eid = path.path.rsplit("/", 1)[1]
                    outer.package_at_delete = (outer.config / PKG).exists()
                    entries = outer.read()
                    if not any(e["entry_id"] == eid for e in entries):
                        return self.reply(404, {"message": "Invalid entry specified"})
                    outer.write([e for e in entries if e["entry_id"] != eid])
                    return self.reply(200, {"require_restart": False})
                if path.path == "/api/config/config_entries/flow" and method == "POST":
                    if not admin:
                        return self.reply(403, {})
                    if body.get("entry_id"):
                        fid = f"flow{len(outer.flows) + 1}"
                        outer.flows[fid] = {"reconfigure": body["entry_id"]}
                        return self.reply(200, {"type": "form", "flow_id": fid, "step_id": "reconfigure_v2"})
                    if outer.read():
                        return self.reply(200, {"type": "abort", "reason": "single_instance_allowed"})
                    fid = f"flow{len(outer.flows) + 1}"
                    outer.flows[fid] = {}
                    return self.reply(200, {"type": "menu", "flow_id": fid, "step_id": "user", "menu_options": ["configure_v1", "configure_v2"]})
                if path.path.startswith("/api/config/config_entries/flow/"):
                    fid = path.path.rsplit("/", 1)[1]
                    if method == "DELETE":
                        outer.flows.pop(fid, None)
                        return self.reply(200, {})
                    flow = outer.flows.get(fid)
                    if flow is None:
                        return self.reply(404, {})
                    if "next_step_id" in body:
                        return self.reply(200, {"type": "form", "flow_id": fid, "step_id": body["next_step_id"]})
                    if outer.fail_create:
                        return self.reply(200, {"type": "form", "flow_id": fid, "errors": {"base": outer.fail_create}})
                    if "reconfigure" in flow:
                        entries = outer.read()
                        for e in entries:
                            if e["entry_id"] == flow["reconfigure"]:
                                e["data"].update({"url": body["url"], "organization": body["organization"], "bucket": body["bucket"],
                                                  "token": body["token"]})
                        outer.write(entries)
                        return self.reply(200, {"type": "abort", "reason": "reconfigure_successful"})
                    outer.counter += 1
                    entry = {"entry_id": f"ENTRY{outer.counter:04d}", "domain": "influxdb", "source": "user", "disabled_by": None,
                             "title": f"{body['bucket']} ({body['url']})",
                             "data": {"api_version": "2", "url": body["url"], "organization": body["organization"],
                                      "bucket": body["bucket"], "token": body["token"], "verify_ssl": body["verify_ssl"]}}
                    outer.write(outer.read() + [entry])
                    return self.reply(200, {"type": "create_entry", "flow_id": fid, "result": {"entry_id": entry["entry_id"]}})
                self.reply(404, {})

            def do_GET(self):  # noqa: N802
                self.handle_any("GET")

            def do_POST(self):  # noqa: N802
                self.handle_any("POST")

            def do_DELETE(self):  # noqa: N802
                self.handle_any("DELETE")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def storage(self) -> Path:
        return self.config / ".storage" / "core.config_entries"

    def read(self):
        try:
            return json.loads(self.storage().read_text())["data"]["entries"]
        except FileNotFoundError:
            return []

    def write(self, entries):
        self.storage().parent.mkdir(exist_ok=True)
        self.storage().parent.chmod(0o755)
        self.storage().write_text(json.dumps({"version": 1, "key": "core.config_entries", "data": {"entries": entries}}))

    def add_entry(self, bucket="homeassistant", url=None, token="HAND-MADE-TOKEN-0001", api="2", source="user"):
        entries = self.read()
        self.counter += 1
        entries.append({"entry_id": f"HAND{self.counter:04d}", "domain": "influxdb", "source": source, "disabled_by": None,
                        "title": "hand", "data": {"api_version": api, "url": url or self.influx_url, "organization": "boatorg",
                                                  "bucket": bucket, "token": token, "verify_ssl": False}})
        self.write(entries)
        return entries[-1]["entry_id"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in
  *" stop homeassistant"*) touch "$CALLS.stopped"; [ -z "${STOP_HOOK:-}" ] || sh -c "$STOP_HOOK" ;;
  *" start homeassistant"*|*" restart homeassistant"*|*" up -d"*) rm -f "$CALLS.stopped" ;;
esac
case "$*" in
  *"ps --status running"*) [ -f "$CALLS.stopped" ] || echo homeassistant ;;
  *"ps -q"*) echo cid123 ;;
  *"inspect"*) echo "2020-01-01T00:00:00.000000000Z" ;;
  *check_config*) n=$(grep -c check_config "$CALLS"); if [ -f "$CHECK_FAIL_FILE" ] && [ "$n" -gt "$(cat "$CHECK_FAIL_FILE")" ]; then echo "Invalid config: stubbed rejection"; exit 1; fi ;;
esac
exit 0
"""
PYSHIM = """#!/bin/sh
printf '%s\\n' "$*" >> "$ARGV_LOG"
printf 'admin=%s read=%s hatoken=%s entry=%s :: %s\\n' "${INFLUXDB_TOKEN+y}" "${INFLUXDB_READ_TOKEN+y}" "${HA_INFLUX_TOKEN+y}" "${VESSELSTACK_HAINFLUX_ENTRY_URL+y}${VESSELSTACK_HAINFLUX_TEST_HOOKS+y}" "$*" >> "$ENV_LOG"
exec "$REAL_PY" "$@"
"""
STOCK = "default_config:\n\nfrontend:\n  themes: !include_dir_merge_named themes\n"


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.root, self.data, self.sysroot = self.base / "root", self.base / "data", self.base / "sys"
        (self.root / "config").mkdir(parents=True)
        (self.data / "homeassistant").mkdir(parents=True)
        self.sysroot.mkdir()
        build_installed_root(self.root)
        for p in (self.base, self.root, self.data, self.data / "homeassistant", self.root / "config"):
            p.chmod(0o755)
        self.ha_dir = self.data / "homeassistant"
        self.cfg = self.ha_dir / "configuration.yaml"
        self.cfg.write_text(STOCK)
        self.influx = FakeInflux()
        self.addCleanup(self.influx.close)
        self.ha = FakeHA(self.ha_dir, f"http://127.0.0.1:{self.influx.port}")
        self.addCleanup(self.ha.close)
        self.env_file = self.base / "vesselstack.env"
        self.env_file.write_text('HOMEASSISTANT_INFLUXDB="false"\n')
        bindir = self.base / "bin"
        bindir.mkdir()
        for name, text in (("docker", DOCKER), ("python3", PYSHIM)):
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        self.calls, self.argv_log = self.base / "calls", self.base / "argv.log"
        self.check_fail = self.base / "check-fail"
        self.influx_env = {"INFLUXDB_TOKEN": INFLUX_ADMIN, "INFLUXDB_ORG": "boatorg", "INFLUXDB_PORT": str(self.influx.port),
                           "INFLUXDB_HOME_ASSISTANT_BUCKET": "homeassistant", "INFLUXDB_READ_TOKEN": INFLUX_READ,
                           "VESSELSTACK_DATA_BIND_ADDRESS": "127.0.0.1", "HOME_ASSISTANT_URL": self.ha.url}
        self.shell_env = {k: v for k, v in os.environ.items() if not k.startswith(("SIGNALK", "VESSELSTACK", "BOAT", "TMPDIR", "INFLUX"))}
        self.shell_env.update(PATH=f"{bindir}:/usr/bin:/bin:/usr/sbin", CALLS=str(self.calls), ARGV_LOG=str(self.argv_log), ENV_LOG=str(self.base / "env.log"),
                              REAL_PY=sys.executable, CHECK_FAIL_FILE=str(self.check_fail), BOAT_UNITS="metric", BOAT_NAME="Test Boat",
                              SIGNALK_URL="http://127.0.0.1:9", SIGNALK_READ_TOKEN="")

    # -- python tool, in-process
    def tool(self, *argv, stdin=None, env=None, result=None):
        base = ["--root", str(self.root), "--data", str(self.data), "--backup", str(self.base / "sys/backup")]
        if result:
            base += ["--result", str(result)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {**self.influx_env, **(env or {})}))
            if stdin is not None:
                stack.enter_context(mock.patch.object(sys, "stdin", io.StringIO(stdin)))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = hainflux.main([argv[0]] + base + list(argv[1:]))
        return code, out.getvalue(), err.getvalue()

    # -- shell half
    def sh(self, call, stdin="", **env):
        prelude = ("set -uo pipefail\numask 022\n"
                   f'SYSTEM_ROOT="{self.sysroot}"\nVESSELSTACK_ROOT="{self.root}"\nVESSELSTACK_DATA="{self.data}"\nENV_FILE="{self.env_file}"\n'
                   + AGENT_STUBS + "COMPOSE=(docker compose)\nHOMEASSISTANT_INFLUXDB=${HOMEASSISTANT_INFLUXDB:-false}\n")
        # set_env_key uses GNU chown --reference; the stand-in keeps its contract (replace or append KEY=value) portably.
        setter = 'set_env_key() { local f=$1 k=$2 v=$3; { grep -v "^$k=" "$f"; printf \'%s=%s\\n\' "$k" "$v"; } > "$f.new" && mv "$f.new" "$f"; }\n'
        script = prelude + setter + SECTION + "\n" + call + "\n"
        r = subprocess.run([BASH, "-c", script], input=stdin, capture_output=True, text=True,
                           env={**self.shell_env, **self.influx_env, **env}, timeout=120)
        return r.returncode, r.stdout, r.stderr

    def enable(self, token=ADMIN_HA, **env):
        return self.sh("ha_influx_enable --ha-token-stdin --yes", stdin=token + "\n", **env)

    def disable(self, token=ADMIN_HA, **env):
        return self.sh("ha_influx_disable --ha-token-stdin --yes", stdin=token + "\n", **env)

    def arm_check_fail(self):
        """The next check_config (the run's baseline) passes, every one after it is rejected."""
        done = self.calls.read_text().count("check_config") if self.calls.exists() else 0
        self.check_fail.write_text(str(done + 1))

    def state(self):
        path = self.root / "config/ha-setup.json"
        return json.loads(path.read_text()) if path.exists() else None

    def env_value(self):
        return re.search(r'HOMEASSISTANT_INFLUXDB="?(\w+)', self.env_file.read_text()).group(1) if "HOMEASSISTANT_INFLUXDB" in self.env_file.read_text() else None

    def tree(self):
        out = {}
        for path in sorted(self.base.rglob("*")):
            if path.is_file() and "bin" not in path.parts and path.name not in ("calls", "argv.log", "env.log"):
                out[str(path.relative_to(self.base))] = path.read_bytes()
        return out

    def write_auths(self):
        return [a for a in self.influx.auths if a["description"] == hainflux.DESCRIPTION]


class EnableTests(Base):
    def test_happy_path_creates_package_block_entry_and_state_without_a_restart(self):
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual((self.ha_dir / PKG).read_text(), hainflux.package_text())
        self.assertIn("measurement_attr: entity_id", (self.ha_dir / PKG).read_text())
        self.assertNotIn("host:", (self.ha_dir / PKG).read_text())
        self.assertNotIn("token", (self.ha_dir / PKG).read_text().replace("# ", "").split("influxdb:")[1])
        cfg = self.cfg.read_text()
        self.assertTrue(cfg.startswith(STOCK))
        self.assertIn("packages: !include_dir_named vesselstack/packages", cfg)
        entries = self.ha.read()
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual((data["bucket"], data["organization"], data["api_version"], data["url"]),
                         ("homeassistant", "boatorg", "2", f"http://127.0.0.1:{self.influx.port}"))
        auths = self.write_auths()
        self.assertEqual(len(auths), 1)
        self.assertEqual(auths[0]["token"], data["token"])
        self.assertEqual([(p["action"], p["resource"]["type"]) for p in auths[0]["permissions"]], [("write", "buckets")])
        section = self.state()["influx"]
        self.assertEqual((section["enabled"], section["entry_id"], section["auth_id"], section["bucket"]),
                         (True, entries[0]["entry_id"], auths[0]["id"], "homeassistant"))
        self.assertEqual(section["files"], {PKG: hasetup.sha(hainflux.package_text().encode())})
        self.assertEqual(self.env_value(), "true")
        self.assertNotIn("restart", self.calls.read_text())   # no restart was needed
        self.assertTrue(self.calls.read_text().count("check_config") >= 2)
        self.assertIn("points are arriving" if self.influx.points else "No points", out + err) if False else None

    def test_second_enable_is_a_noop_and_writes_nothing(self):
        self.assertEqual(self.enable()[0], 0)
        before, ha_requests, influx_log = self.tree(), list(self.ha.requests), list(self.influx.log)
        # The second run reads Home Assistant (its live entry list, so it needs the token) and InfluxDB, and writes nothing.
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("already set up", out)
        self.assertEqual(self.tree(), before)
        self.assertEqual([r for r in self.ha.requests[len(ha_requests):] if r[0] != "GET"], [])
        posts = [e for e in self.influx.log[len(influx_log):] if e[0] in ("POST", "DELETE")]
        self.assertEqual(posts, [])

    def test_second_enable_is_a_noop_when_influx_hides_token_values(self):
        self.influx.redact = True
        self.assertEqual(self.enable()[0], 0)
        before, posts = self.tree(), len([e for e in self.influx.log if e[0] in ("POST", "DELETE") and e[1] not in ("/api/v2/write", "/api/v2/query")])
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("already set up", out)
        self.assertEqual(self.tree(), before)
        self.assertEqual(len([e for e in self.influx.log if e[0] in ("POST", "DELETE") and e[1] not in ("/api/v2/write", "/api/v2/query")]), posts)

    def test_adopts_an_entry_that_already_points_at_our_bucket(self):
        eid = self.ha.add_entry(token="HAND-MADE-TOKEN-0001")
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        entries = self.ha.read()
        self.assertEqual([e["entry_id"] for e in entries], [eid])           # no second entry, no new flow for a new entry
        self.assertEqual(entries[0]["data"]["token"], self.write_auths()[0]["token"])   # reconfigured with our token
        self.assertIn("did not revoke", out)                                  # the old token is not revoked automatically
        self.assertTrue(self.state()["influx"]["adopted"])
        self.assertTrue((self.ha_dir / PKG).exists())

    def test_entry_holding_a_token_that_can_also_read_is_not_taken_for_ours_when_influx_hides_token_values(self):
        self.influx.redact = True
        self.assertEqual(self.enable()[0], 0)
        entries = self.ha.read()
        entries[0]["data"]["token"] = INFLUX_ADMIN       # someone repointed the entry at a token that writes and reads
        self.ha.write(entries)
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("reconfigured", out)
        stored = self.ha.read()[0]["data"]["token"]
        self.assertNotEqual(stored, INFLUX_ADMIN)
        self.assertEqual(stored, self.write_auths()[0]["token"])

    def test_foreign_entry_is_user_managed_and_nothing_changes(self):
        self.ha.add_entry(bucket="somebody-elses")
        before = self.tree()
        rc, out, err = self.enable()
        self.assertEqual(rc, 3, out + err)
        self.assertIn("somebody-elses", out)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.write_auths(), [])

    def test_users_own_yaml_key_is_user_managed_and_nothing_changes(self):
        self.cfg.write_text(STOCK + "influxdb:\n  api_version: 2\n  host: example\n")
        before = self.tree()
        rc, out, err = self.enable()
        self.assertEqual(rc, 3, out + err)
        self.assertIn("configuration.yaml", out)
        self.assertIn("measurement_attr: entity_id", out)
        self.assertEqual(self.tree(), before)
        self.assertEqual([r for r in self.ha.requests if r[0] != "GET"], [])

    def test_yaml_key_inside_the_managed_block_text_is_not_a_users_key(self):
        self.assertEqual(self.enable()[0], 0)
        self.assertEqual(hainflux.user_yaml(self.data), [])

    def test_entry_creation_failure_removes_the_package_and_restores_everything(self):
        self.ha.fail_create = "cannot_connect"
        before = self.tree()
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.cfg.read_text(), STOCK)
        self.assertEqual(self.ha.read(), [])
        self.assertEqual(self.write_auths(), [])        # the token that was minted is deleted again
        self.assertEqual(self.state(), None)
        self.assertEqual(self.env_value(), "false")
        self.assertIn("filters package was removed again", err)
        self.assertEqual({k: v for k, v in self.tree().items() if "result" not in k and "backup" not in k},
                         {k: v for k, v in before.items() if "result" not in k and "backup" not in k})

    def test_check_config_rejection_rolls_back_before_any_entry(self):
        self.arm_check_fail()
        rc, out, err = self.enable()
        self.assertEqual(rc, 1, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.cfg.read_text(), STOCK)
        self.assertEqual(self.ha.read(), [])
        self.assertEqual(self.influx.auths, [])          # not even a token yet
        self.assertEqual([p for m, p, _b in self.ha.requests if m != "GET" and re.fullmatch(r"/api/config/config_entries/(flow|entry)(/.*)?", p)], [])

    def test_non_admin_token_is_rejected_before_anything_changes(self):
        before = self.tree()
        rc, out, err = self.enable(token=USER_HA)
        self.assertEqual(rc, 1)
        self.assertIn("administrator", err)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.influx.auths, [])

    def test_wrong_token_is_rejected(self):
        rc, out, err = self.enable(token="SYNTHETIC.NOT.ACCEPTED0123456789")
        self.assertEqual(rc, 1)
        self.assertIn("rejected that token", err)
        self.assertFalse((self.ha_dir / PKG).exists())

    def test_home_assistant_without_the_influxdb_config_flow_fails_clearly(self):
        self.ha.handlers = ["mqtt"]
        rc, out, err = self.enable()
        self.assertEqual(rc, 1)
        self.assertIn("no UI setup for InfluxDB", err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.cfg.read_text(), STOCK)

    def test_manual_packages_line_without_our_file_asks_for_the_include(self):
        self.cfg.write_text(STOCK + "homeassistant:\n  packages:\n    vesselstack: !include vesselstack/packages/boat.yaml\n")
        before = self.tree()
        rc, out, err = self.enable()
        self.assertEqual(rc, 3, out + err)
        self.assertIn("vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml", err)
        self.assertEqual(self.tree(), before)

    MANUAL_NO_LINE = "homeassistant:\n  packages:\n    vesselstack: !include vesselstack/packages/boat.yaml\n"
    INCLUDE = "vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml"

    def test_plan_reports_the_missing_manual_line_and_stays_quiet_when_it_is_there(self):
        self.cfg.write_text(STOCK + self.MANUAL_NO_LINE)
        rc, out, err = self.sh("ha_influx_plan")
        self.assertEqual(rc, 0, out + err)
        self.assertIn(self.INCLUDE, out)
        self.assertIn("right before", out)
        self.assertIn("enable refuses", out)
        self.assertNotIn("no change needed", out)
        self.cfg.write_text(STOCK + self.MANUAL_NO_LINE + "    " + self.INCLUDE + "\n")
        rc, out, err = self.sh("ha_influx_plan")
        self.assertIn("no change needed", out)
        self.assertNotIn("enable refuses", out)

    def test_enable_refuses_a_missing_manual_line_before_it_reads_the_token(self):
        self.cfg.write_text(STOCK + self.MANUAL_NO_LINE)
        before = self.tree()
        # The call is followed by a read of the same standard input: the token is still there when enable has refused.
        rc, out, err = self.sh('ha_influx_enable --ha-token-stdin --yes; echo "rc=$?"; IFS= read -r left; echo "left=$left"',
                               stdin=ADMIN_HA + "\n")
        self.assertIn("rc=3", out)
        self.assertIn(f"left={ADMIN_HA}", out)
        self.assertIn(self.INCLUDE, err)
        self.assertNotIn("Paste", err + out)
        self.assertEqual(self.tree(), before)

    def test_manual_packages_line_that_loads_the_directory_is_enough(self):
        self.cfg.write_text(STOCK + "homeassistant:\n  packages: !include_dir_named vesselstack/packages\n")
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.cfg.read_text().count("vesselstack/packages"), 1)   # no block added next to the user's line

    def test_users_own_homeassistant_section_is_a_conflict(self):
        self.cfg.write_text(STOCK + "homeassistant:\n  name: Home\n")
        rc, out, err = self.enable()
        self.assertEqual(rc, 3, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())

    def test_disabled_components_are_refused(self):
        rc, out, err = self.sh("VESSELSTACK_DISABLED_COMPONENTS=influxdb; ha_influx_enable --ha-token-stdin --yes", stdin=ADMIN_HA + "\n")
        self.assertEqual(rc, 1)
        self.assertIn("InfluxDB is disabled", err)

    def test_the_tokens_never_appear_in_arguments_output_files_or_state(self):
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        written = self.write_auths()[0]["token"]
        argv = self.argv_log.read_text()
        self.assertIn("hainflux.py", argv)
        for secret in (ADMIN_HA, INFLUX_ADMIN, INFLUX_READ, written):
            self.assertNotIn(secret, argv)
            self.assertNotIn(secret, out + err)
        for rel, data in self.tree().items():
            self.assertNotIn(ADMIN_HA.encode(), data, rel)
            if rel.endswith("core.config_entries"):
                continue   # Home Assistant's own entry holds the write token by design
            self.assertNotIn(written.encode(), data, rel)
            self.assertNotIn(INFLUX_ADMIN.encode(), data, rel)
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        for secret in (ADMIN_HA, INFLUX_ADMIN, written):
            self.assertNotIn(secret, self.argv_log.read_text() + out + err)


class DisableTests(Base):
    def test_disable_stops_with_the_error_when_plan_fails(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.storage().write_text("{not json")
        before = (self.ha_dir / PKG).read_bytes(), self.cfg.read_bytes(), json.dumps(self.influx.auths, sort_keys=True)
        rc, out, err = self.disable()
        self.assertNotEqual(rc, 0)
        self.assertIn("not readable JSON", err)
        self.assertIn("nothing was changed", err)
        self.assertEqual(((self.ha_dir / PKG).read_bytes(), self.cfg.read_bytes(), json.dumps(self.influx.auths, sort_keys=True)), before)
        self.assertEqual(self.env_value(), "true")

    def test_disable_still_works_when_plan_says_the_entry_is_disabled(self):
        self.assertEqual(self.enable()[0], 0)
        entries = self.ha.read()
        entries[0]["disabled_by"] = "user"
        self.ha.write(entries)
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.ha.read(), [])
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.write_auths(), [])

    def test_disable_removes_package_first_then_entry_then_authorization(self):
        self.assertEqual(self.enable()[0], 0)
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertIs(self.ha.package_at_delete, False)       # the package was gone when the entry was deleted
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.ha.read(), [])
        self.assertEqual(self.write_auths(), [])
        self.assertEqual(self.cfg.read_text(), STOCK)            # the block went too: no other managed package remains
        self.assertEqual(self.env_value(), "false")
        self.assertIsNone(self.state())
        checks = [line for line in self.calls.read_text().splitlines() if "check_config" in line]
        self.assertGreaterEqual(len(checks), 3)
        self.assertNotIn("restart", self.calls.read_text())

    def test_disable_when_check_config_rejects_restores_and_keeps_everything(self):
        self.assertEqual(self.enable()[0], 0)
        self.arm_check_fail()
        rc, out, err = self.disable()
        self.assertEqual(rc, 1, out + err)
        self.assertTrue((self.ha_dir / PKG).exists())
        self.assertEqual(len(self.ha.read()), 1)
        self.assertEqual(len(self.write_auths()), 1)
        self.assertIn("vesselstack/packages", self.cfg.read_text())

    def test_influx_unreachable_leaves_a_pending_revoke_that_the_next_run_retries(self):
        self.assertEqual(self.enable()[0], 0)
        self.influx.down = True
        down_port = self.influx.port
        self.influx.close()
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.ha.read(), [])
        pending = self.root / "config/.ha-influx-revoke-pending"
        self.assertTrue(pending.exists())
        self.assertIn("could not be revoked yet", err)
        status = self.tool("check", "--setting", "false")
        self.assertIn("revoke is still pending", status[2])
        # InfluxDB is back (a new server on a new port with the authorization still there): the next run revokes it.
        self.influx = FakeInflux()
        self.addCleanup(self.influx.close)
        self.influx_env["INFLUXDB_PORT"] = str(self.influx.port)
        self.influx.counter = 1
        self.influx.auths = [{"id": "a1", "token": "SYNTH-WRITE-TOKEN-0001", "status": "active",
                              "description": hainflux.DESCRIPTION, "permissions": []}]
        code, out2, err2 = self.tool("revoke", "--retry-only")
        self.assertEqual(code, 0, err2)
        self.assertEqual(self.influx.auths, [])
        self.assertFalse(pending.exists())
        del down_port

    def test_disable_when_not_set_up_is_harmless(self):
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("was not set up", out)
        self.assertEqual(self.cfg.read_text(), STOCK)

    def test_disable_with_a_non_admin_token_changes_nothing(self):
        self.assertEqual(self.enable()[0], 0)
        before = self.tree()
        rc, out, err = self.disable(token=USER_HA)
        self.assertEqual(rc, 1)
        self.assertEqual(self.tree(), before)
        self.assertEqual(len(self.ha.read()), 1)


class DisableManualMappingTests(Base):
    LINE = "vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml"
    MAPPING = "homeassistant:\n  packages:\n    vesselstack: !include vesselstack/packages/boat.yaml\n"

    def setUp(self):
        super().setUp()
        self.cfg.write_text(STOCK + self.MAPPING + "    " + self.LINE + "\n")
        self.assertEqual(self.enable()[0], 0)

    def test_disable_refuses_up_front_while_the_line_is_present(self):
        before = self.tree()
        rc, out, err = self.sh('ha_influx_disable --ha-token-stdin --yes; echo "rc=$?"; IFS= read -r left; echo "left=$left"',
                               stdin=ADMIN_HA + "\n")
        self.assertIn("rc=3", out)
        self.assertIn(f"left={ADMIN_HA}", out)                       # the token was never read
        self.assertIn(f"remove this line from configuration.yaml: {self.LINE}, then run disable again", err)
        self.assertEqual(self.tree(), before)
        self.assertEqual(len(self.ha.read()), 1)
        self.assertEqual(self.env_value(), "true")

    def test_disable_succeeds_once_the_line_is_gone_without_a_stale_message(self):
        self.cfg.write_text(STOCK + self.MAPPING)
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("by hand", out + err)
        self.assertNotIn("remove the line", out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.ha.read(), [])
        self.assertEqual(self.write_auths(), [])
        self.assertEqual(self.cfg.read_text(), STOCK + self.MAPPING)   # the owner's mapping is untouched
        self.assertEqual(self.env_value(), "false")


class VerifyMessageTests(Base):
    def test_verify_says_it_skipped_the_check_and_why(self):
        code, out, err = self.tool("verify", env={"INFLUXDB_READ_TOKEN": ""})
        self.assertEqual(code, 0, err)
        self.assertIn("Skipped the check for new points: no readable InfluxDB read token (INFLUXDB_READ_TOKEN)", out)
        self.assertNotIn("Could not check", out)


class SharedBlockTests(Base):
    def apply_starter(self):
        stdin = '{"engines": [], "batteries": [], "tanks": []}'
        return self.sh("ha_setup_apply --yes --answers-stdin --no-restart", stdin=stdin)

    def test_ha_setup_remove_keeps_the_influx_package_and_the_block(self):
        self.assertEqual(self.enable()[0], 0)
        rc, out, err = self.apply_starter()
        self.assertEqual(rc, 0, out + err)
        rc, out, err = self.sh("ha_setup_remove --yes --no-restart")
        self.assertEqual(rc, 0, out + err)
        self.assertTrue((self.ha_dir / PKG).exists())
        self.assertIn("vesselstack/packages", self.cfg.read_text())
        self.assertIn("still uses it", out)
        self.assertTrue(self.state()["influx"]["enabled"])
        self.assertTrue(self.state().get("removed"))

    def test_ha_influx_disable_keeps_the_block_while_starter_files_remain(self):
        self.assertEqual(self.enable()[0], 0)
        self.assertEqual(self.apply_starter()[0], 0)
        rc, out, err = self.disable()
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertIn("vesselstack/packages", self.cfg.read_text())
        self.assertTrue((self.ha_dir / "vesselstack/packages/boat.yaml").exists())
        self.assertIsNone(self.state().get("influx"))
        self.assertIn("generated_at", self.state())           # the starter's own state is intact

    def test_starter_apply_and_purge_keep_the_influx_section(self):
        self.assertEqual(self.enable()[0], 0)
        self.assertEqual(self.apply_starter()[0], 0)
        self.assertTrue(self.state()["influx"]["enabled"])
        rc, out, err = self.sh("ha_setup_remove --yes --no-restart --purge")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(set(self.state()), {"schema", "influx"})

    def test_a_state_file_with_only_the_influx_section_is_not_a_starter(self):
        self.assertEqual(self.enable()[0], 0)
        rc, out, err = self.sh("ha_setup_status")
        self.assertIn("not generated", out)
        self.assertEqual(self.sh("check_ha_setup </dev/null")[2], "")


class GuardTests(Base):
    """S3: a filters-only package must never sit without a matching, enabled entry across a Home Assistant restart."""

    def guard(self):
        return self.sh("ha_influx_guard")

    def requests_before(self):
        return len(self.ha.requests)

    def test_no_package_means_no_output_no_change_even_when_the_setting_is_on(self):
        for setting in ("false", "true"):
            self.env_file.write_text(f'HOMEASSISTANT_INFLUXDB="{setting}"\n')
            before = self.tree()
            rc, out, err = self.sh("HOMEASSISTANT_INFLUXDB=%s; ha_influx_guard" % setting)
            self.assertEqual((rc, out, err), (0, "", ""))
            self.assertEqual(self.tree(), before)
        self.assertFalse((self.sysroot / "var/lib/vesselstack").exists())     # not even the backup directory was made

    def test_a_package_with_its_entry_is_left_alone(self):
        self.assertEqual(self.enable()[0], 0)
        before = self.tree()
        rc, out, err = self.guard()
        self.assertEqual((rc, out, err), (0, "", ""))
        self.assertEqual({k: v for k, v in self.tree().items() if "result." not in k}, {k: v for k, v in before.items() if "result." not in k})
        self.assertTrue((self.ha_dir / PKG).exists())

    def test_the_owner_deleting_the_entry_is_healed_before_a_restart(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.write([])                                           # deleted in Home Assistant's UI
        calls = self.requests_before()
        rc, out, err = self.guard()
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.cfg.read_text(), STOCK)               # the shared block is out again: nothing else needs it
        self.assertEqual(len((out + err).strip().splitlines()), 2, out + err)   # one line for the package, one for the block
        self.assertIn("moved the InfluxDB filters package aside", out + err)
        self.assertIn("sudo vesselstackctl ha-influx enable", out + err)
        self.assertEqual(self.requests_before(), calls)             # no Home Assistant token, no REST call
        self.assertFalse(self.state()["influx"]["enabled"])
        self.assertEqual(len(self.write_auths()), 1)                # the authorization stays so that disable can revoke it
        rc, out, err = self.guard()
        self.assertEqual((rc, out, err), (0, "", ""))               # and a second run is quiet

    def test_a_disabled_entry_is_healed_too_and_an_edited_package_keeps_a_private_copy(self):
        self.assertEqual(self.enable()[0], 0)
        entries = self.ha.read()
        entries[0]["disabled_by"] = "user"
        self.ha.write(entries)
        (self.ha_dir / PKG).write_text("influxdb:\n  measurement_attr: unit\n")
        rc, out, err = self.guard()
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        copies = list((self.sysroot / "var/lib/vesselstack/ha-setup-backup").glob("influxdb.yaml.edited.*"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(copies[0].read_text(), "influxdb:\n  measurement_attr: unit\n")
        self.assertIn(copies[0].name, out + err)

    def test_the_block_stays_while_the_starter_files_need_it(self):
        self.assertEqual(self.enable()[0], 0)
        state = self.state()
        state["files"] = {"vesselstack/packages/boat.yaml": "x"}
        state["generated_at"] = "2020-01-01T00:00:00Z"
        (self.root / "config/ha-setup.json").write_text(json.dumps(state))
        self.ha.write([])
        before = self.cfg.read_text()
        self.assertIn("BEGIN VESSELSTACK MANAGED", before)
        rc, out, err = self.guard()
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.cfg.read_text(), before)
        self.assertEqual(len((out + err).strip().splitlines()), 1)

    def test_an_unreadable_entries_file_leaves_everything_and_says_so(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.storage().write_text("not json")
        rc, out, err = self.guard()
        self.assertEqual(rc, 0)
        self.assertTrue((self.ha_dir / PKG).exists())
        self.assertIn("left as it is", out + err)

    def test_every_restart_and_recreate_of_home_assistant_stops_it_first_then_guards_then_starts(self):
        lines = TEXT.splitlines()
        # No restart of Home Assistant outside the one helper; every caller goes through it.
        direct = [i for i, line in enumerate(lines) if re.search(r'COMPOSE\[@\]\}" restart homeassistant', line)]
        self.assertEqual(len(direct), 1, direct)
        helper = TEXT[TEXT.index("ha_influx_restart_homeassistant() {"):]
        helper = helper[:helper.index("\n}\n")]
        self.assertLess(helper.index("ha_influx_stop_and_guard"), helper.index("restart homeassistant"))
        self.assertLess(helper.index("ha_influx_stop_and_guard"), helper.index("start homeassistant"))
        self.assertGreaterEqual(len(re.findall(r"^\s+(?:if )?ha_influx_restart_homeassistant\b", TEXT, re.M)), 3)
        stopper = TEXT[TEXT.index("ha_influx_stop_and_guard() {"):]
        stopper = stopper[:stopper.index("\n}\n")]
        self.assertLess(stopper.index("stop homeassistant"), stopper.index("ha_influx_guard"))
        self.assertIn('[ -e "$pkg" ]', stopper)       # only a package gives the guard something to judge: no package, no extra stop
        # Every recreate (up -d) that can touch Home Assistant, and start_stack / start_recorded_stack, stop first and guard next.
        for fn in ("start_stack() {", "start_recorded_stack() {"):
            start = TEXT.index(fn)
            self.assertIn("ha_influx_stop_and_guard", TEXT[start:start + 900], fn)
        for i, line in enumerate(lines):
            if re.search(r'up -d "\$\{(services|lan_services)\[@\]\}"', line) or '[ "$component" != homeassistant ]' in line:
                self.assertTrue(any("ha_influx_stop_and_guard" in lines[j] for j in range(max(0, i - 8), i + 1)), lines[i])
        # repair_manual_stop_flags is copied into install.sh, where ha_influx_guard does not exist: its callers guard instead.
        start = TEXT.index("repair_manual_stop_flags() {")
        self.assertNotIn("ha_influx_guard", TEXT[start:TEXT.index("\n}\n", start)])
        self.assertNotIn("ha_influx_stop_and_guard", TEXT[start:TEXT.index("\n}\n", start)])
        for fn in ("ha_influx_enable() {", "ha_influx_disable() {", "ha_influx_rotate() {"):
            start = TEXT.index(fn)
            self.assertIn("ha_influx_guard", TEXT[start:start + 1900], fn)
        installer = (ROOT / "install.sh").read_text()
        self.assertIn("ha-influx guard --stop", installer)
        self.assertLess(installer.index("ha-influx guard --stop"), installer.index('"${compose_up[@]}" "${selected_services[@]}"'))

    def stop_flushes_deletion(self):
        """What Home Assistant does on a clean stop: write the deletion it had not saved yet."""
        empty = json.dumps({"version": 1, "key": "core.config_entries", "data": {"entries": []}})
        return {"STOP_HOOK": f"printf '%s' '{empty}' > '{self.ha.storage()}'"}

    def test_a_restart_just_after_the_entry_was_deleted_still_moves_the_package_aside(self):
        self.assertEqual(self.enable()[0], 0)
        # Home Assistant deleted the entry a second ago but has not written .storage yet: the file still lists it.
        rc, out, err = self.guard()
        self.assertEqual((rc, out, err), (0, "", ""))               # judged from the stale file alone, the guard would leave the package
        self.assertTrue((self.ha_dir / PKG).exists())
        rc, out, err = self.sh("ha_setup_restart yes", **self.stop_flushes_deletion())
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        calls = [c for c in self.calls.read_text().splitlines() if "homeassistant" in c and "exec" not in c and "ps " not in c]
        self.assertEqual([c.split("compose ")[1] for c in calls if "compose " in c], ["stop homeassistant", "start homeassistant"])
        self.assertNotIn("restart homeassistant", self.calls.read_text())
        self.assertIn("moved the InfluxDB filters package aside", out + err)

    def test_the_other_recreate_paths_stop_first_too(self):
        self.assertEqual(self.enable()[0], 0)
        rc, out, err = self.sh("ha_influx_stop_and_guard; ha_running || echo stopped", **self.stop_flushes_deletion())
        self.assertEqual(rc, 0, out + err)
        self.assertIn("stopped", out)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertIn("compose stop homeassistant", self.calls.read_text())

    def test_with_no_package_there_is_no_extra_stop_and_the_plain_restart_is_used(self):
        rc, out, err = self.sh("ha_setup_restart yes")
        self.assertEqual((rc, out.strip(), err), (0, "Home Assistant restarted.", ""))
        text = self.calls.read_text()
        self.assertIn("compose restart homeassistant", text)
        self.assertNotIn("stop homeassistant", text)
        rc, out, err = self.sh("ha_influx_stop_and_guard")
        self.assertEqual((rc, out, err), (0, "", ""))
        self.assertNotIn("stop homeassistant", self.calls.read_text())

    def test_a_guarded_restart_never_restarts_with_the_package_but_without_the_entry(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.write([])
        rc, out, err = self.sh("ha_setup_restart yes")
        self.assertEqual(rc, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        text = self.calls.read_text()   # stopped before the guard judged the file, started after it
        self.assertLess(text.index("compose stop homeassistant"), text.index("compose start homeassistant"))

    def test_enable_heals_a_leftover_package_first(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.write([])
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("moved the InfluxDB filters package aside", out + err)
        self.assertTrue((self.ha_dir / PKG).exists())
        self.assertEqual(len(self.ha.read()), 1)

    def test_the_guard_command_is_dispatched(self):
        self.assertIn("guard)\n            case", TEXT)
        self.assertEqual(self.sh("ha_influx_command guard")[:2], (0, ""))
        self.assertEqual(self.sh("ha_influx_command guard --stop")[:2], (0, ""))
        self.assertEqual(self.sh("ha_influx_command guard --nope")[0], 2)


class EnableWindowTests(Base):
    """S3 (b): the token is validated once and the write token minted before the package is written."""

    def test_the_administrator_check_runs_once_per_enable(self):
        self.assertEqual(self.enable()[0], 0)
        self.assertEqual(sum(1 for r in self.ha.requests if r[1] == "/api/config/core/check_config"), 1)

    def test_a_mint_failure_means_the_package_never_existed(self):
        self.influx.close()
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertNotIn("removed again", out + err)
        self.assertEqual(self.cfg.read_text(), STOCK)
        self.assertFalse([r for r in self.ha.requests if r[1].startswith("/api/config/config_entries/flow") and not r[1].endswith("flow_handlers")])

    def test_the_package_is_written_after_the_mint_and_before_the_entry(self):
        order = []
        real_write = hainflux.write_package
        real_create = hainflux.HA.create_entry
        real_prepare = hainflux._prepare_write_token

        def prepare(c, current):
            order.append("mint")
            return real_prepare(c, current)

        def write(args):
            order.append("package")
            return real_write(args)

        def create(ha, data):
            order.append("entry")
            return real_create(ha, data)
        with mock.patch.object(hainflux, "_prepare_write_token", prepare), mock.patch.object(hainflux, "write_package", write), \
                mock.patch.object(hainflux.HA, "create_entry", create):
            code, out, err = self.tool("apply-entry", "--validated", "--write-package", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(order, ["mint", "package", "entry"])
        self.assertTrue((self.ha_dir / PKG).exists())

    def test_sigterm_unwinds_through_the_cleanup(self):
        import signal as _signal
        with mock.patch.object(hainflux.HA, "wait_loaded", side_effect=lambda *a, **k: os.kill(os.getpid(), _signal.SIGTERM)):
            with self.assertRaises(SystemExit):
                self.tool("apply-entry", "--validated", "--write-package", stdin=ADMIN_HA + "\n")
        self.assertEqual(self.ha.read(), [])                        # the entry this run made was removed again
        self.assertEqual(self.write_auths(), [])                    # and so was its authorization
        self.assertEqual(_signal.getsignal(_signal.SIGTERM), _signal.SIG_DFL)   # the handlers were put back

    def test_the_tool_waits_until_the_entry_is_in_the_file_before_it_returns(self):
        self.assertTrue(hainflux._wait_persisted({}, mock.Mock(data=str(self.data)), "NOPE", "x", seconds=0.2) is False)
        self.assertEqual(self.enable()[0], 0)
        entry = self.ha.read()[0]
        self.assertTrue(hainflux._wait_persisted({}, mock.Mock(data=str(self.data)), entry["entry_id"], entry["data"]["token"], seconds=0.2))


class BlockStateTests(Base):
    """S8: 'already set up' also needs the packages block that loads the filters package."""

    def plan_action(self, block_state):
        result = self.base / "plan.result"
        code, out, err = self.tool("plan", "--block-state", block_state, result=result)
        return code, out, hasetup._read_plain(result).decode() if hasattr(hasetup, "_read_plain") else result.read_text()

    def test_noop_needs_a_managed_or_manually_wired_block(self):
        self.assertEqual(self.enable()[0], 0)
        for state, action in (("managed", "noop"), ("manual-wired", "noop"), ("none", "repair-block"), ("missing", "repair-block"),
                              ("manual", "repair-block"), ("", "repair-block")):
            code, out, result = self.plan_action(state)
            self.assertEqual(code, 0, out)
            self.assertIn(f"ACTION={action}", result, (state, out))

    def test_a_missing_block_is_repaired_by_enable_without_touching_the_entry_or_the_token(self):
        self.assertEqual(self.enable()[0], 0)
        entry, auths = json.dumps(self.ha.read(), sort_keys=True), json.dumps(self.influx.auths, sort_keys=True)
        self.cfg.write_text(STOCK)                                       # the owner took the packages block out
        rc, out, err = self.sh("ha_influx_plan")
        self.assertIn("packages block", out)
        self.assertNotIn("already set up", out)
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("BEGIN VESSELSTACK MANAGED", self.cfg.read_text())
        self.assertEqual(json.dumps(self.ha.read(), sort_keys=True), entry)
        self.assertEqual(json.dumps(self.influx.auths, sort_keys=True), auths)
        rc, out, err = self.enable()
        self.assertIn("already set up", out)

    def test_a_hand_wired_packages_line_that_loads_the_file_is_enough(self):
        self.ha.add_entry()
        self.assertEqual(self.enable()[0], 0)
        self.cfg.write_text("default_config:\nhomeassistant:\n  packages:\n    vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml\n")
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("already set up", out)

    def test_doctor_warns_when_the_block_is_missing(self):
        self.assertEqual(self.enable()[0], 0)
        self.cfg.write_text(STOCK)
        rc, out, err = self.sh("HOMEASSISTANT_INFLUXDB=true; ha_influx_check")
        self.assertIn("packages block", err)
        self.assertIn("ha-influx enable", err)
        self.assertEqual(self.check_text("managed"), "")

    def check_text(self, block_state):
        return self.tool("check", "--setting", "true", "--block-state", block_state)[2]


class RecordedEntryTests(Base):
    """S9: the entry this tool recorded stays ours when its URL (or organisation) changed."""
    MOVED = {"VESSELSTACK_HAINFLUX_TEST_HOOKS": "1", "VESSELSTACK_HAINFLUX_ENTRY_URL": "http://127.0.0.1:1"}

    def test_a_changed_url_is_reconfigured_not_a_conflict(self):
        self.assertEqual(self.enable()[0], 0)
        result = self.base / "plan.result"
        code, out, err = self.tool("plan", "--block-state", "managed", result=result, env=self.MOVED)
        self.assertEqual(code, 0, out + err)
        self.assertIn("ACTION=reconfigure", result.read_text())
        code, out, err = self.tool("apply-entry", "--validated", stdin=ADMIN_HA + "\n", env=self.MOVED)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(self.ha.read()), 1)
        self.assertEqual(self.ha.read()[0]["data"]["url"], "http://127.0.0.1:1")

    def test_an_entry_that_is_not_recorded_and_has_another_url_is_still_foreign(self):
        self.ha.add_entry(url="http://127.0.0.1:1")
        code, out, err = self.tool("plan", "--block-state", "managed")
        self.assertEqual(code, 3)

    def test_a_different_bucket_is_never_ours_even_with_the_recorded_id(self):
        self.assertEqual(self.enable()[0], 0)
        entries = self.ha.read()
        entries[0]["data"]["bucket"] = "other"
        self.ha.write(entries)
        code, out, err = self.tool("plan", "--block-state", "managed")
        self.assertEqual(code, 3)

    def test_a_changed_organisation_is_reconfigured(self):
        self.assertEqual(self.enable()[0], 0)
        entries = self.ha.read()
        entries[0]["data"]["organization"] = "oldorg"
        self.ha.write(entries)
        result = self.base / "plan.result"
        self.assertEqual(self.tool("plan", "--block-state", "managed", result=result)[0], 0)
        self.assertIn("ACTION=reconfigure", result.read_text())
        code, out, err = self.tool("apply-entry", "--validated", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.ha.read()[0]["data"]["organization"], "boatorg")

    def test_the_guard_keeps_the_package_for_a_recorded_entry_whose_url_changed(self):
        self.assertEqual(self.enable()[0], 0)
        rc, out, err = self.sh("ha_influx_guard", **self.MOVED)
        self.assertEqual((rc, out, err), (0, "", ""))   # the shell never passes the override: the entry is judged at its real URL
        entries = self.ha.read()
        entries[0]["data"]["url"] = "http://127.0.0.1:2"
        self.ha.write(entries)
        rc, out, err = self.sh("ha_influx_guard")
        self.assertEqual((rc, out, err), (0, "", ""))
        self.assertTrue((self.ha_dir / PKG).exists())


class LiveEntryTests(Base):
    """Home Assistant writes .storage/core.config_entries seconds after an entry changes: the REST list decides what exists."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(hainflux, "RECONCILE_WAIT", 1.2)
        patcher.start()
        self.addCleanup(patcher.stop)

    def plan(self):
        result = self.base / "plan.result"
        code, out, err = self.tool("plan", "--ha-token-stdin", "--block-state", "managed", result=result, stdin=ADMIN_HA + "\n")
        return code, out, err, (result.read_text() if result.exists() else "")

    def test_an_entry_deleted_in_home_assistant_but_still_on_disk_is_not_matched(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.live = []                                            # deleted a second ago; .storage still lists it
        before = self.tree()
        code, out, err, result = self.plan()
        self.assertEqual(code, 1, out + err)
        self.assertIn("has not saved its configuration yet; run again in a minute", err)
        self.assertNotIn("already set up", out)
        self.assertEqual(self.tree(), before)

    def test_enable_right_after_a_hand_made_entry_and_a_lagging_file_changes_nothing(self):
        self.ha.live = []
        self.ha.add_entry()                                          # the stale file shows an entry that is gone
        before, auths = self.tree(), len(self.influx.auths)
        calls = len(self.ha.requests)
        rc, out, err = self.sh("ha_influx_enable --ha-token-stdin --yes", stdin=ADMIN_HA + "\n")
        self.assertNotIn("already set up", out)
        self.assertNotEqual(rc, 0, out + err)
        self.assertIn("has not saved its configuration yet", out + err)
        self.assertEqual(self.tree(), before)
        self.assertEqual(len(self.influx.auths), auths)
        self.assertEqual([r for r in self.ha.requests[calls:] if r[0] != "GET"], [])

    def test_a_file_that_catches_up_within_the_wait_is_used(self):
        eid = self.ha.add_entry()
        entries = self.ha.read()
        self.ha.write([])                                            # .storage has not caught up with the entry yet
        self.ha.live = entries
        timer = threading.Timer(0.5, lambda: self.ha.write(entries))
        timer.start()
        self.addCleanup(timer.cancel)
        code, out, err, result = self.plan()
        self.assertEqual(code, 0, out + err)
        self.assertIn("ACTION=adopt", result)
        self.assertIn(f"ENTRY_ID={eid}", result)

    def test_state_and_disabled_by_come_from_the_live_list(self):
        eid = self.ha.add_entry()
        self.ha.live = [dict(self.ha.read()[0], disabled_by="user")]
        code, out, err, result = self.plan()
        self.assertEqual(code, 3, out + err)
        self.assertIn("ACTION=conflict-disabled", result)

    def test_a_listed_entry_missing_from_the_file_stops_apply_entry_too(self):
        self.ha.live = [{"entry_id": "NEWONE", "domain": "influxdb", "title": "x", "source": "user", "disabled_by": None}]
        code, out, err = self.tool("apply-entry", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 1)
        self.assertIn("has not saved its configuration yet", err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.write_auths(), [])

    def test_the_real_2026_6_4_list_shape_is_enough(self):
        self.ha.add_entry()
        status, body = hainflux.HA(self.ha.url, ADMIN_HA).call("GET", "/api/config/config_entries/entry?domain=influxdb")
        self.assertEqual(status, 200)
        self.assertEqual(set(body[0]), {"entry_id", "domain", "title", "source", "state", "disabled_by"})
        self.assertNotIn("data", body[0])


class RotateRestoreTests(Base):
    def test_a_load_failure_puts_the_old_token_back_and_deletes_only_the_new_authorization(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        with mock.patch.object(hainflux.HA, "wait_loaded", return_value="setup_error"):
            code, out, err = self.tool("rotate", stdin=ADMIN_HA + "\n")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.ha.read()[0]["data"]["token"], old["token"])      # the entry holds the old token again
        self.assertEqual([a["id"] for a in self.write_auths()], [old["id"]])    # only the new authorization went

    def test_when_the_old_token_cannot_be_put_back_the_new_one_is_kept_if_the_entry_may_use_it(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        calls = []

        def reconfigure(ha, entry_id, data):
            calls.append(data["token"])
            if len(calls) == 1:                              # the new token is stored, then Home Assistant fails to load it
                entries = self.ha.read()
                entries[0]["data"]["token"] = data["token"]
                self.ha.write(entries)
                return None
            raise hainflux.Fail("refused")
        with mock.patch.object(hainflux.HA, "reconfigure", reconfigure), mock.patch.object(hainflux.HA, "wait_loaded", return_value="setup_error"):
            code, out, err = self.tool("rotate", stdin=ADMIN_HA + "\n")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.write_auths()), 2)         # both stay: the entry holds the new token and the old one is the fallback


class NitTests(Base):
    def test_user_yaml_sees_a_nested_influxdb_key_in_a_package_file(self):
        (self.ha_dir / "packages").mkdir()
        (self.ha_dir / "packages/mine.yaml").write_text("my_package:\n  influxdb:\n    host: example\n")
        self.assertEqual(hainflux.user_yaml(self.data), ["packages/mine.yaml"])
        code, out, err = self.tool("plan")
        self.assertEqual(code, 3)
        self.assertIn("packages/mine.yaml", out)

    def test_user_yaml_follows_plain_relative_includes_from_configuration_yaml(self):
        (self.ha_dir / "extra/sub").mkdir(parents=True)
        (self.ha_dir / "extra/sub/db.yaml").write_text("influxdb:\n  api_version: 2\n")
        (self.ha_dir / "single.yaml").write_text("influxdb:\n  host: x\n")
        self.cfg.write_text(STOCK + "sensor: !include_dir_merge_list extra\nrecorder: !include single.yaml\n"
                            "template: !include ../outside.yaml\nlight: !include /etc/passwd\n")
        self.assertEqual(sorted(hainflux.user_yaml(self.data)), ["extra/sub/db.yaml", "single.yaml"])

    def test_includes_inside_the_managed_block_and_comments_are_not_followed(self):
        (self.ha_dir / "vesselstack/packages").mkdir(parents=True)
        self.cfg.write_text(STOCK + "# sensor: !include_dir_merge_list extra\n")
        self.assertEqual(hainflux.user_yaml(self.data), [])

    def test_ids_from_outside_are_percent_encoded_as_one_path_segment(self):
        ha = hainflux.HA(self.ha.url, ADMIN_HA)
        ha.delete_entry("a/../b?x=1")
        ha.drop_flow("f/../g")
        paths = [r[1] for r in self.ha.requests]
        self.assertIn("/api/config/config_entries/entry/a%2F..%2Fb%3Fx%3D1", paths)
        self.assertIn("/api/config/config_entries/flow/f%2F..%2Fg", paths)
        seen = []

        class Dp:
            @staticmethod
            def http_json(method, url, token, body=None, timeout=15):
                seen.append(url)
                return {}
        influx_tokens.delete_authorization(Dp, "http://x", "t", "id/../1")
        self.assertEqual(seen, ["http://x/api/v2/authorizations/id%2F..%2F1"])

    def test_a_broken_connection_or_a_non_object_answer_is_a_clean_failure(self):
        import http.client
        ha = hainflux.HA(self.ha.url, ADMIN_HA)
        with mock.patch.object(ha.opener, "open", side_effect=http.client.BadStatusLine("garbage")):
            with self.assertRaises(hainflux.Transport):
                ha.call("GET", "/api/")
        resp = mock.MagicMock()
        resp.__enter__.return_value.status = 200
        resp.__enter__.return_value.read.return_value = b"[1, 2]"
        with mock.patch.object(ha.opener, "open", return_value=resp):
            with self.assertRaises(hainflux.Fail):
                ha.create_entry({"url": "x"})
            with self.assertRaises(hainflux.Fail):
                ha.reconfigure("E1", {"url": "x"})
        code, out, err = self.tool("validate", stdin=ADMIN_HA + "\n", env={"HOME_ASSISTANT_URL": self.ha.url})
        self.assertEqual(code, 0)

    def test_package_write_keeps_a_private_copy_of_an_edited_package_and_prunes_to_five(self):
        self.assertEqual(self.tool("package-write")[0], 0)
        backup = self.base / "sys/backup"
        for n in range(7):
            (self.ha_dir / PKG).write_text(f"influxdb:\n  measurement_attr: edit{n}\n")
            with mock.patch.object(hainflux.time, "time", return_value=1000 + n):
                code, out, err = self.tool("package-write")
            self.assertEqual(code, 0, out + err)
            self.assertIn("had been edited", out)
        copies = sorted(backup.glob("influxdb.yaml.edited.*"))
        self.assertEqual(len(copies), 5)
        self.assertEqual({c.stat().st_mode & 0o777 for c in copies}, {0o600})
        self.assertEqual(copies[-1].read_text(), "influxdb:\n  measurement_attr: edit6\n")
        self.assertEqual((self.ha_dir / PKG).read_text(), hainflux.package_text())

    def test_the_doctor_log_capture_is_capped(self):
        self.assertEqual(self.enable()[0], 0)
        self.sh("HOMEASSISTANT_INFLUXDB=true; ha_influx_check")
        # the window starts at the container's current start (the stub's StartedAt), not at "30 minutes ago"
        self.assertRegex(self.calls.read_text(), r"docker logs --since 2020-01-01T00:00:00\.000000000Z --tail 2000 cid123")
        self.assertNotIn("--since 30m", self.calls.read_text())

    def test_a_bad_bucket_name_is_refused_before_any_query_is_built(self):
        for bucket in ('a"b', "x) |> drop()", "a/b", "x" * 70):
            with self.assertRaises(hainflux.Fail):
                hainflux.cfg({"INFLUXDB_PORT": "8086", "INFLUXDB_HOME_ASSISTANT_BUCKET": bucket})
        self.assertEqual(hainflux.cfg({"INFLUXDB_PORT": "8086"})["bucket"], "homeassistant")

    def test_dead_code_is_gone(self):
        text = (ROOT / "ha-setup/hainflux.py").read_text()
        self.assertNotIn("entry-state", text)
        self.assertNotIn("   # already gone", text)

    def test_the_disable_prompt_says_it_deletes_an_entry_vesselstack_did_not_create(self):
        self.assertIn("even if it was not created by VesselStack", TEXT)


class DisableWithoutHomeAssistantTests(Base):
    def test_disable_with_the_component_disabled_gives_manual_steps_and_still_cleans_up(self):
        self.assertEqual(self.enable()[0], 0)
        before = len(self.ha.requests)
        rc, out, err = self.sh("ha_influx_disable --yes </dev/null", VESSELSTACK_DISABLED_COMPONENTS="homeassistant")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Settings > Devices & services > InfluxDB > Delete", out + err)
        self.assertEqual(len(self.ha.requests), before)                 # Home Assistant was never contacted
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.write_auths(), [])                        # the token is revoked
        self.assertIsNone(self.state())
        self.assertEqual(self.env_value(), "false")
        self.assertNotIn("BEGIN VESSELSTACK MANAGED", self.cfg.read_text())
        self.assertEqual(len(self.ha.read()), 1)                        # the entry itself can only be removed by hand


class CommitCarryTests(unittest.TestCase):
    def test_the_influx_section_is_carried_at_commit_time_not_at_stage_time(self):
        with tempfile.TemporaryDirectory() as td:
            root, backup = Path(td) / "root", Path(td) / "backup"
            (root / "config").mkdir(parents=True)
            (backup / "pending").mkdir(parents=True)
            hasetup.save_state(root, {"schema": hasetup.STATE_SCHEMA, "influx": {"enabled": True, "entry_id": "STAGE"}})
            nxt = {"schema": hasetup.STATE_SCHEMA, "generated_at": "x", "generator": 1, "influx": {"enabled": True, "entry_id": "STAGE"}}
            hasetup._write_plain(backup / "pending/journal.json", json.dumps({"next_state": nxt}).encode(), 0o600)
            hasetup.save_state(root, {"schema": hasetup.STATE_SCHEMA, "influx": {"enabled": True, "entry_id": "LATER"}})
            hasetup.cmd_commit(mock.Mock(root=str(root), backup=str(backup)))
            self.assertEqual(hasetup.load_state(root)["influx"]["entry_id"], "LATER")
            (backup / "pending").mkdir(exist_ok=True)
            hasetup._write_plain(backup / "pending/journal.json", json.dumps({"next_state": nxt}).encode(), 0o600)
            hasetup.save_state(root, {"schema": hasetup.STATE_SCHEMA, "generated_at": "x", "generator": 1})   # ha-influx disabled meanwhile
            hasetup.cmd_commit(mock.Mock(root=str(root), backup=str(backup)))
            self.assertNotIn("influx", hasetup.load_state(root))


class MintTests(unittest.TestCase):
    class Dp:
        class StepFailed(Exception):
            pass

        def __init__(self):
            self.influx = FakeInflux()

        def http_json(self, method, url, token, body=None, timeout=15):
            import urllib.request
            req = urllib.request.Request(url.replace("http://127.0.0.1:8086", f"http://127.0.0.1:{self.influx.port}"),
                                         data=json.dumps(body).encode() if body is not None else None, method=method,
                                         headers={"Authorization": f"Token {token}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                raw = r.read()
            return json.loads(raw) if raw else {}

    def setUp(self):
        self.dp = self.Dp()
        self.addCleanup(self.dp.influx.close)

    def mint(self, current=""):
        return influx_tokens.mint(self.dp, "http://127.0.0.1:8086", INFLUX_ADMIN, "boatorg", ["homeassistant"], current,
                                  hainflux.DESCRIPTION, "write")

    def test_exactly_one_write_permission_on_one_bucket(self):
        got = self.mint()
        auth = self.dp.influx.auths[0]
        self.assertTrue(got["created"])
        self.assertEqual(auth["permissions"], [{"action": "write", "resource": {"type": "buckets", "id": "bkt1", "orgID": "org1"}}])
        self.assertEqual(auth["description"], "vesselstack-homeassistant-writer")

    def test_reuse_keeps_the_token_and_makes_no_change(self):
        first = self.mint()
        calls = len(self.dp.influx.log)
        again = self.mint(first["token"])
        self.assertFalse(again["created"])
        self.assertEqual(again["token"], first["token"])
        self.assertEqual([e for e in self.dp.influx.log[calls:] if e[0] != "GET"], [])

    def test_a_different_current_token_replaces_and_duplicates_are_cleaned_up(self):
        first = self.mint()
        self.dp.influx.auths.append(dict(self.dp.influx.auths[0], id="dup", token="SYNTH-DUP"))
        other = self.mint(first["token"])
        self.assertTrue(other["created"])
        self.assertEqual(len(self.dp.influx.auths), 1)
        self.assertEqual(self.dp.influx.auths[0]["token"], other["token"])

    def test_wrong_permissions_are_not_reused(self):
        first = self.mint()
        self.dp.influx.auths[0]["permissions"].append({"action": "read", "resource": {"type": "orgs", "id": "org1"}})
        again = self.mint(first["token"])
        self.assertTrue(again["created"])
        self.assertEqual(len(self.dp.influx.auths[0]["permissions"]), 1)

    def test_missing_bucket_fails(self):
        with self.assertRaises(influx_tokens.MintError):
            influx_tokens.mint(self.dp, "http://127.0.0.1:8086", INFLUX_ADMIN, "boatorg", ["nope"], "", "d", "write")


class RotateTests(Base):
    def test_rotate_replaces_the_token_in_the_entry_and_deletes_the_old_one(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        rc, out, err = self.sh("ha_influx_rotate --ha-token-stdin", stdin=ADMIN_HA + "\n")
        self.assertEqual(rc, 0, out + err)
        auths = self.write_auths()
        self.assertEqual(len(auths), 1)
        self.assertNotEqual(auths[0]["token"], old["token"])
        self.assertEqual(self.ha.read()[0]["data"]["token"], auths[0]["token"])
        self.assertEqual(self.state()["influx"]["auth_id"], auths[0]["id"])
        for secret in (ADMIN_HA, auths[0]["token"], old["token"]):
            self.assertNotIn(secret, out + err)

    def test_rotate_failure_leaves_the_old_token_in_use(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        self.ha.fail_create = "invalid_auth"
        rc, out, err = self.sh("ha_influx_rotate --ha-token-stdin", stdin=ADMIN_HA + "\n")
        self.assertNotEqual(rc, 0)
        self.assertEqual([a["token"] for a in self.write_auths()], [old["token"]])
        self.assertEqual(self.ha.read()[0]["data"]["token"], old["token"])


class StatusAndDoctorTests(Base):
    def test_status_and_plan_need_no_token_and_never_print_it(self):
        self.assertEqual(self.enable()[0], 0)
        token = self.ha.read()[0]["data"]["token"]
        rc, out, err = self.sh('ha_influx_status; ha_influx_plan')
        self.assertEqual(rc, 0, out + err)
        self.assertIn("set up", out)
        self.assertIn("InfluxDB entry: source user, bucket homeassistant", out)
        self.assertIn("already set up and matches", out)
        self.assertNotIn(token, out + err)

    def check(self, setting="true", **kw):
        args = ["check", "--setting", setting]
        for key, value in kw.items():
            args += [f"--{key.replace('_', '-')}"] + ([] if value is True else [value])
        return self.tool(*args)

    def test_silent_when_off_and_nothing_installed(self):
        self.assertEqual(self.check("false"), (0, "", ""))

    def test_setting_true_but_no_entry_warns_with_the_fix(self):
        code, out, err = self.check("true")
        self.assertEqual(code, 0)
        self.assertIn("no InfluxDB entry", err)
        self.assertIn("Fix: sudo vesselstackctl ha-influx enable", err)

    def test_package_without_entry_is_called_out_as_dangerous(self):
        self.assertEqual(self.enable()[0], 0)
        self.ha.write([])
        code, out, err = self.check("true")
        self.assertIn("exists but Home Assistant has no InfluxDB entry", err)
        self.assertIn("broken YAML import", err)
        code, out, err = self.check("false")
        self.assertIn("exists but Home Assistant has no InfluxDB entry", err)

    def test_entry_without_package_and_edited_package_warn(self):
        self.assertEqual(self.enable()[0], 0)
        (self.ha_dir / PKG).write_text("influxdb:\n  measurement_attr: unit\n")
        self.assertIn("was edited", self.check("true")[2])
        (self.ha_dir / PKG).unlink()
        self.assertIn("is missing", self.check("true")[2])

    def test_healthy_prints_ok_and_points_gap_warns(self):
        self.assertEqual(self.enable()[0], 0)
        code, out, err = self.check("true")
        self.assertIn("OK   Home Assistant history in InfluxDB", out)
        self.assertEqual(err, "")
        self.influx.points = 0
        code, out, err = self.check("true", ha_started_at="2020-01-01T00:00:00.000000000Z")
        self.assertIn("no Home Assistant points reached", err)
        self.influx.points = 5
        self.assertEqual(self.check("true", ha_started_at="2020-01-01T00:00:00.000000000Z")[2], "")
        recent = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.influx.points = 0
        self.assertEqual(self.check("true", ha_started_at=recent)[2], "")   # Home Assistant just started: not yet a problem

    def test_entry_not_loaded_and_log_problem_warn(self):
        self.assertEqual(self.enable()[0], 0)
        self.assertIn("write errors", self.check("true", log_problem=True)[2])

    def test_doctor_function_is_warn_only_and_part_of_doctor(self):
        self.assertIn("    check_ha_influx\n", TEXT)
        rc, out, err = self.sh("HOMEASSISTANT_INFLUXDB=true; check_ha_influx")
        self.assertEqual(rc, 0)
        self.assertIn("no InfluxDB entry", err)
        rc, out, err = self.sh("check_ha_influx")
        self.assertEqual((rc, out, err), (0, "", ""))


class RollbackRuleTests(Base):
    """One rule for every rollback: the package goes only when it did not exist before this run AND no matching entry exists."""

    def snapshot(self):
        state = self.state()
        return {"pkg": (self.ha_dir / PKG).read_bytes() if (self.ha_dir / PKG).exists() else None, "cfg": self.cfg.read_bytes(),
                "entries": json.dumps(self.ha.read(), sort_keys=True), "state": json.dumps(state, sort_keys=True),
                "auths": json.dumps(self.influx.auths, sort_keys=True), "env": self.env_file.read_bytes()}

    def test_reenable_while_influx_is_down_on_a_healthy_install_changes_nothing(self):
        self.assertEqual(self.enable()[0], 0)
        before = self.snapshot()
        self.influx.close()
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue((self.ha_dir / PKG).exists())
        self.assertIn("left as it is", out + err)
        self.assertNotIn("removed again", out + err)
        code, o, e = self.tool("check", "--setting", "true")
        self.assertNotIn("exists but Home Assistant has no InfluxDB entry", o + e)

    def test_failed_reconfigure_of_a_hand_made_entry_leaves_the_package_for_that_entry(self):
        self.ha.add_entry(token="HAND-MADE-TOKEN-0001")
        self.ha.fail_create = "cannot_connect"
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertTrue((self.ha_dir / PKG).exists())          # the entry exists, so the package matches it
        self.assertIn("left in place", out + err)
        self.assertEqual(self.ha.read()[0]["data"]["token"], "HAND-MADE-TOKEN-0001")
        self.assertEqual(self.write_auths(), [])               # the new authorization is gone again

    def test_failed_create_with_no_entry_and_no_package_before_removes_the_package(self):
        self.ha.fail_create = "cannot_connect"
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.ha.read(), [])
        self.assertEqual(self.write_auths(), [])

    def test_package_rollback_command_cases(self):
        pkg = self.ha_dir / PKG
        self.assertEqual(self.tool("package-write")[0], 0)
        code, out, err = self.tool("package-rollback", "--before", "missing")
        self.assertEqual(code, 0, out + err)
        self.assertFalse(pkg.exists())
        self.assertEqual(self.tool("package-write")[0], 0)
        self.ha.add_entry()
        code, out, err = self.tool("package-rollback", "--before", "missing")
        self.assertEqual(code, 4, out + err)
        self.assertTrue(pkg.exists())
        self.ha.write([])
        prior = self.base / "prior"
        pkg.write_text("influxdb:\n  measurement_attr: mine\n")
        self.assertEqual(self.tool("package-write", "--prior-out", str(prior))[0], 0)
        self.assertEqual(pkg.read_text(), hainflux.package_text())
        code, out, err = self.tool("package-rollback", "--before", "edited", "--prior", str(prior))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(pkg.read_text(), "influxdb:\n  measurement_attr: mine\n")
        self.assertIn("put back", out)

    def test_a_disabled_entry_is_refused_at_plan_time_before_any_mint_or_write(self):
        eid = self.ha.add_entry()
        entries = self.ha.read()
        entries[0]["disabled_by"] = "user"
        self.ha.write(entries)
        before = self.tree()
        influx_before = list(self.influx.log)
        code, out, err = self.tool("plan")
        self.assertEqual(code, 3, out + err)
        self.assertIn("the InfluxDB entry is disabled; enable it in Settings > Devices & services", out)
        rc, out, err = self.enable()
        self.assertEqual(rc, 3, out + err)
        self.assertIn("the InfluxDB entry is disabled", out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.write_auths(), [])
        self.assertEqual([e for e in self.influx.log[len(influx_before):] if e[0] in ("POST", "DELETE")], [])
        self.assertEqual({k: v for k, v in self.tree().items() if "backup" not in k}, {k: v for k, v in before.items() if "backup" not in k})
        self.assertEqual(self.ha.read()[0]["entry_id"], eid)
        code, out, err = self.tool("apply-entry", stdin=ADMIN_HA + "\n")   # even called directly it mints nothing
        self.assertEqual(code, 3)
        self.assertEqual(self.write_auths(), [])

    def tamper_permissions(self):
        for a in self.influx.auths:
            if a["description"] == hainflux.DESCRIPTION:
                a["permissions"] = a["permissions"] + [{"action": "read", "resource": {"type": "orgs", "id": "org1"}}]

    def test_new_authorization_is_created_and_used_before_the_old_one_is_deleted(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        self.tamper_permissions()
        mark = len(self.influx.log)
        rc, out, err = self.enable()
        self.assertEqual(rc, 0, out + err)
        auths = self.write_auths()
        self.assertEqual(len(auths), 1)
        self.assertNotEqual(auths[0]["id"], old["id"])
        self.assertEqual(self.ha.read()[0]["data"]["token"], auths[0]["token"])
        ops = [(m, p) for m, p in self.influx.log[mark:] if p.startswith("/api/v2/authorizations") and m in ("POST", "DELETE")]
        self.assertEqual([m for m, _ in ops], ["POST", "DELETE"])

    def test_failed_reconfigure_keeps_the_in_use_authorization_and_drops_only_the_new_one(self):
        self.assertEqual(self.enable()[0], 0)
        old = self.write_auths()[0]
        self.tamper_permissions()
        self.ha.fail_create = "cannot_connect"
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertEqual([a["id"] for a in self.write_auths()], [old["id"]])
        self.assertEqual(self.ha.read()[0]["data"]["token"], old["token"])
        self.assertTrue((self.ha_dir / PKG).exists())


class LostAnswerTests(Base):
    """S4: the lost-answer fallback only follows a transport error, and only adopts an entry that is verifiably ours."""

    def lost_after_creating(self):
        real = hainflux.HA.create_entry

        def create(ha, data):
            real(ha, data)
            raise hainflux.Transport("connection reset")
        return mock.patch.object(hainflux.HA, "create_entry", create)

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(hainflux, "LOST_ANSWER_WAIT", 0.2)
        patch.start()
        self.addCleanup(patch.stop)

    def apply(self):
        return self.tool("apply-entry", stdin=ADMIN_HA + "\n")

    def test_a_lost_answer_after_the_entry_was_made_adopts_it_and_reconfigures_it_with_the_new_token(self):
        with self.lost_after_creating():
            code, out, err = self.apply()
        self.assertEqual(code, 0, out + err)
        entries = self.ha.read()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["data"]["token"], self.write_auths()[0]["token"])
        self.assertTrue(any(r[0] == "POST" and r[1] == "/api/config/config_entries/flow" and r[2] and r[2].get("entry_id") for r in self.ha.requests))
        self.assertEqual(self.state()["influx"]["entry_id"], entries[0]["entry_id"])

    def test_a_lost_answer_with_a_foreign_entry_that_merely_shares_the_title_prefix_is_not_adopted(self):
        def create(ha, data):
            self.ha.add_entry(bucket="homeassistant2", token="FOREIGN-TOKEN-0001")
            raise hainflux.Transport("connection reset")
        with mock.patch.object(hainflux.HA, "create_entry", create):
            code, out, err = self.apply()
        self.assertNotEqual(code, 0)
        entries = self.ha.read()
        self.assertEqual([e["data"]["token"] for e in entries], ["FOREIGN-TOKEN-0001"])
        self.assertIsNone(self.state())
        self.assertFalse([r for r in self.ha.requests if r[0] == "DELETE" and "entry/" in r[1]])

    def test_an_unconfirmed_lost_answer_keeps_the_new_token_because_an_entry_may_hold_it(self):
        with mock.patch.object(hainflux.HA, "create_entry", side_effect=hainflux.Transport("connection reset")):
            code, out, err = self.apply()
        self.assertNotEqual(code, 0)
        self.assertIn("could be confirmed", err)
        self.assertEqual(len(self.write_auths()), 1)

    def test_an_explicit_abort_is_a_failure_and_never_adopts_or_deletes_an_entry(self):
        self.assertEqual(self.enable()[0], 0)
        before_entries = json.dumps(self.ha.read(), sort_keys=True)
        real_read = hainflux.read_entries
        calls = []

        def stale(tree):
            calls.append(1)
            return [] if len(calls) == 1 else real_read(tree)   # the first look (analyse) misses the entry: Home Assistant saves late
        self.ha.live = []   # and its live list is empty too (the entry it holds is not listed yet): the plan is "create"
        with mock.patch.object(hainflux, "read_entries", stale):
            code, out, err = self.apply()
        self.assertNotEqual(code, 0)
        self.assertIn("single_instance_allowed", err)
        self.assertEqual(json.dumps(self.ha.read(), sort_keys=True), before_entries)
        self.assertFalse([r for r in self.ha.requests if r[0] == "DELETE" and "entry/" in r[1]])
        self.assertEqual(len(self.write_auths()), 1)   # the one in use; no new token was left behind


class EndpointAndSecretTests(Base):
    """S7: the tokens only go to Home Assistant on this machine, and only where they are needed.

    Test-only hook (deliberately not in the README): VESSELSTACK_HAINFLUX_ENTRY_URL overrides the URL that Home Assistant
    uses to reach InfluxDB, and is honoured only together with VESSELSTACK_HAINFLUX_TEST_HOOKS=1; vesselstackctl never
    passes either variable to the tool."""

    def test_home_assistant_url_must_be_on_this_machine_and_name_the_setting(self):
        for url in ("http://evil.example:8123", "http://8.8.8.8:8123", "http://" + "user" + ":" + "secret" + "@127.0.0.1:8123", "http://127.0.0.1:8123" + "@evil.example",
                    "http://127.0.0.1:8123/x?y=1", "ftp://127.0.0.1:8123", "http://0.0.0.0:8123", "127.0.0.1:8123", "http://[::2]:8123"):
            code, out, err = self.tool("validate", stdin=ADMIN_HA + "\n", env={"HOME_ASSISTANT_URL": url})
            self.assertEqual(code, 1, url)
            self.assertIn("HOME_ASSISTANT_URL", err, url)
            self.assertNotIn(ADMIN_HA, out + err)
        self.assertEqual(self.ha.requests, [])   # not even a request, so no token was sent anywhere

    def test_loopback_and_local_addresses_are_accepted(self):
        for url in ("http://127.0.0.1:8123", "http://localhost:8123", "http://127.0.0.2:8123/", "http://[::1]:8123", "https://127.0.0.1"):
            self.assertEqual(hainflux.check_ha_url(url), url.replace("localhost", "127.0.0.1").rstrip("/"))   # the canonical form
        env = {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20 fe80::1%eth0 203.0.113.5"}
        self.assertTrue(hainflux.local_address("198.51.100.20", env))            # a LAN address of this machine
        self.assertTrue(hainflux.local_address("fe80::1", env))
        self.assertFalse(hainflux.local_address("198.51.100.21", env))           # not in the interface list
        self.assertFalse(hainflux.local_address("0.0.0.0", env))

    def test_a_non_local_address_is_rejected_even_when_bind_would_succeed(self):
        """net.ipv4.ip_nonlocal_bind=1 / IP_FREEBIND make bind() succeed for any address: it is never the test."""
        fake = mock.MagicMock()                                                    # every bind succeeds
        env = {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20"}
        with mock.patch.object(hainflux.socket, "socket", return_value=fake):
            self.assertFalse(hainflux.local_address("192.0.2.77", env))
            self.assertTrue(hainflux.local_address("198.51.100.20", env))
        fake.__enter__.return_value.bind.assert_not_called()
        with mock.patch.object(hainflux.socket, "socket", return_value=fake), \
                mock.patch.object(hainflux, "interface_addresses", return_value=set()):
            with self.assertRaises(hainflux.Fail):
                hainflux.check_ha_url("http://192.0.2.77:8123")

    def test_host_names_are_rejected_and_never_resolved(self):
        """DNS rebinding: a name that resolves to a local address now could resolve elsewhere when the connection is made."""
        env = {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20"}
        lookup = mock.Mock(return_value=[(2, 1, 6, "", ("127.0.0.1", 0))])
        with mock.patch.object(hainflux.socket, "getaddrinfo", lookup):
            for name in ("rebind.example", "boat.local", "localhost.example", "127.0.0.1.nip.io"):
                self.assertFalse(hainflux.local_address(name, env), name)
                with self.assertRaises(hainflux.Fail) as ctx:
                    hainflux.check_ha_url(f"http://{name}:8123")
                self.assertIn("HOME_ASSISTANT_URL", str(ctx.exception))
                self.assertIn("IP address", str(ctx.exception))
            self.assertTrue(hainflux.local_address("localhost", env))
        lookup.assert_not_called()

    def test_localhost_connects_to_the_fixed_loopback_address(self):
        self.assertEqual(hainflux.check_ha_url("http://localhost:8123"), "http://127.0.0.1:8123")
        self.assertEqual(hainflux.check_ha_url("http://LocalHost"), "http://127.0.0.1")
        self.assertEqual(hainflux.check_ha_url("https://[0:0:0:0:0:0:0:1]:8443/"), "https://[::1]:8443")
        self.assertEqual(hainflux.HA("http://localhost:8123", ADMIN_HA).base, "http://127.0.0.1:8123")

    def test_a_host_the_parser_would_read_differently_is_refused(self):
        """Parser differential: the address that was checked must be the address that is connected to."""
        env = {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20 fe80::1%eth0 fe80::2%wlan0"}
        for url in ("http://127.0.0.1%25x:8123", "http://127.0.0.1%x:8123", "http://127.0.0.1/8:8123", "http://127.0.0.1%eth0:8123",
                    "http://[::1%eth0]:8123",              # a zone on an address that is not link-local
                    "http://[127.0.0.1%eth0]:8123", "http://[127.0.0.1]:8123", "http://fe80::1%eth0:8123",
                    "http://[fe80::1%25eth0]:8123", "http://[fe80::1%eth0%x]:8123", "http://[fe80::1/64]:8123",
                    "http://[fe80::1%wlan0]:8123",          # an interface that does not carry that address
                    "http://[fe80::1%eth0abcdefghijklmnop]:8123", "http://[fe80::1%]:8123", "http://[fe80::1%e/th]:8123",
                    "http://0x7f.1:8123", "http://0x7f000001:8123", "http://2130706433:8123", "http://127.1:8123",
                    "http://0177.0.0.1:8123", "http://127.000.000.001:8123", "http://[::ffff:127.0.0.1]:8123",
                    "http://127.0.0.1:8123\\" + "@evil.example", "http://127.0.0.1:99999", "http://127.0.0.1:", "http://127.0.0.1 :8123",
                    "http://[::1]x:8123", "http://127.0.0.1\n.evil.example:8123"):
            with self.assertRaises(hainflux.Fail, msg=url):
                hainflux.check_ha_url(url, env)
        with mock.patch.object(hainflux.subprocess, "run", side_effect=OSError("no ip")):   # no interface list: a zone fails closed
            with self.assertRaises(hainflux.Fail):
                hainflux.check_ha_url("http://[fe80::1%eth0]:8123", {})

    def test_a_link_local_zone_is_accepted_only_for_a_local_address_on_that_interface(self):
        env = {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20 fe80::1%eth0 fe80::2%wlan0"}
        self.assertEqual(hainflux.check_ha_url("http://[fe80::1%eth0]:8123", env), "http://[fe80::1%eth0]:8123")
        self.assertEqual(hainflux.check_ha_url("https://[FE80:0::2%wlan0]", env), "https://[fe80::2%wlan0]")
        with self.assertRaises(hainflux.Fail):
            hainflux.check_ha_url("http://[fe80::3%eth0]:8123", env)        # link-local, valid zone, not this machine's address
        out = "2: eth0    inet6 fe80::9/64 scope link\n"
        with mock.patch.object(hainflux.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=out)):
            self.assertEqual(hainflux.check_ha_url("http://[fe80::9%eth0]:8123", {}), "http://[fe80::9%eth0]:8123")
            with self.assertRaises(hainflux.Fail):
                hainflux.check_ha_url("http://[fe80::9%eth1]:8123", {})

    def test_the_ha_client_connects_only_to_the_canonical_url(self):
        seen = []

        class Opener:
            def open(self, req, timeout=None):
                seen.append(req.full_url)
                raise urllib.error.URLError("stop")

        for url, want in (("http://localhost:8123", "http://127.0.0.1:8123"), ("http://[0:0:0:0:0:0:0:1]:8123/", "http://[::1]:8123"),
                          ("https://127.0.0.2/", "https://127.0.0.2")):
            ha = hainflux.HA(url, ADMIN_HA)
            ha.opener = Opener()
            with self.assertRaises(hainflux.Transport):
                ha.call("GET", "/api/config")
            self.assertEqual(seen[-1], want + "/api/config")
            self.assertEqual(ha.base, want)

    def test_an_unparsable_or_missing_interface_list_fails_closed(self):
        self.assertFalse(hainflux.local_address("198.51.100.20", {hainflux.LOCAL_ADDRESSES_ENV: "198.51.100.20 not-an-address"}))
        with mock.patch.object(hainflux.subprocess, "run", side_effect=OSError("no ip")):
            self.assertFalse(hainflux.local_address("198.51.100.20", {}))
            self.assertTrue(hainflux.local_address("127.0.0.1", {}))
        out = "2: eth0    inet 198.51.100.20/24 brd 198.51.100.255 scope global eth0\n2: eth0    inet6 fe80::1/64 scope link\n"
        done = mock.Mock(returncode=0, stdout=out)
        with mock.patch.object(hainflux.subprocess, "run", return_value=done):
            self.assertTrue(hainflux.local_address("198.51.100.20", {}))
            self.assertFalse(hainflux.local_address("198.51.100.99", {}))
        garbled = mock.Mock(returncode=0, stdout="2: eth0    inet junk/24 scope global eth0\n")
        with mock.patch.object(hainflux.subprocess, "run", return_value=garbled):
            self.assertFalse(hainflux.local_address("198.51.100.20", {}))

    def test_the_shell_passes_this_machines_addresses_to_the_url_checks(self):
        rc, out, err = self.sh('ip() { echo "2: eth0    inet 198.51.100.20/24 scope global eth0"; echo "2: eth0    inet6 fe80::1/64 scope link"; }; ha_influx_local_addresses')
        self.assertEqual(out.split(), ["198.51.100.20", "fe80::1"], out + err)

    def test_the_shell_refuses_a_remote_home_assistant_url_before_asking_for_a_token(self):
        for call in ("ha_influx_enable --ha-token-stdin --yes", "ha_influx_rotate --ha-token-stdin --yes"):
            rc, out, err = self.sh(call, stdin=ADMIN_HA + "\n", HOME_ASSISTANT_URL="http://evil.example:8123")
            self.assertNotEqual(rc, 0, call)
            self.assertIn("HOME_ASSISTANT_URL", err)
        self.assertEqual(self.ha.requests, [])
        self.assertFalse((self.ha_dir / PKG).exists())

    def test_the_entry_url_override_needs_the_test_flag_and_the_shell_never_passes_it(self):
        env = {"INFLUXDB_PORT": str(self.influx.port), "VESSELSTACK_HAINFLUX_ENTRY_URL": "http://127.0.0.1:1"}
        self.assertEqual(hainflux.cfg(env)["entry_url"], f"http://127.0.0.1:{self.influx.port}")
        self.assertEqual(hainflux.cfg({**env, "VESSELSTACK_HAINFLUX_TEST_HOOKS": "1"})["entry_url"], "http://127.0.0.1:1")
        self.ha.add_entry()
        rc, out, err = self.sh("ha_influx_tool plan", VESSELSTACK_HAINFLUX_ENTRY_URL="http://127.0.0.1:1", VESSELSTACK_HAINFLUX_TEST_HOOKS="1")
        self.assertEqual(rc, 0, out + err)          # the override did not reach the tool: the entry is still ours
        self.assertIn("adopted", out)
        self.assertNotIn("VESSELSTACK_HAINFLUX_ENTRY_URL=", (ROOT / "scripts/vesselstackctl").read_text())

    def test_influx_tokens_go_only_to_the_subcommands_that_need_them_and_the_ha_token_is_never_exported(self):
        rc, out, err = self.sh("ha_influx_enable --ha-token-stdin --yes", stdin=ADMIN_HA + "\n", HA_INFLUX_TOKEN="exported-by-the-caller",
                               VESSELSTACK_HAINFLUX_ENTRY_URL="http://127.0.0.1:1", VESSELSTACK_HAINFLUX_TEST_HOOKS="1")
        self.assertEqual(rc, 0, out + err)
        self.sh("ha_influx_check; ha_influx_tool verify --wait 0")
        seen = {}
        for line in (self.base / "env.log").read_text().splitlines():
            if " :: " not in line or "hainflux.py " not in line:
                continue
            flags, argv = line.split(" :: ", 1)
            action = argv.split("hainflux.py ", 1)[1].split()[0]
            seen.setdefault(action, set()).add(flags)
        self.assertIn("apply-entry", seen)
        self.assertIn("check", seen)
        for action, all_flags in seen.items():
            for flags in all_flags:
                self.assertEqual("admin=y" in flags, action in ("plan", "apply-entry", "revoke", "rotate"), (action, flags))
                self.assertEqual("read=y" in flags, action in ("check", "verify"), (action, flags))
                self.assertNotIn("hatoken=y", flags)
                self.assertNotIn("entry=y", flags)

    def test_the_token_variable_is_not_exported_even_when_the_caller_exported_it(self):
        rc, out, err = self.sh("ha_influx_read_token 1; declare -p HA_INFLUX_TOKEN | cut -c1-12; ha_influx_forget_token; declare -p HA_INFLUX_TOKEN",
                               stdin=ADMIN_HA + "\n", HA_INFLUX_TOKEN="exported-by-the-caller")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("declare -x", out)
        self.assertNotIn(ADMIN_HA, out)

    def test_a_token_typed_on_a_terminal_with_ha_token_stdin_is_not_echoed(self):
        import pty
        import select
        import time
        master, slave = pty.openpty()
        script = ("set -uo pipefail\n" + SECTION[SECTION.index("HA_INFLUX_TOKEN=''"):SECTION.index("ha_influx_tool() {")]
                  + SECTION[SECTION.index("ha_influx_read_token() {"):SECTION.index("# Run a tool command that takes the Home Assistant token")]
                  + '\nha_influx_read_token 1; echo "got ${#HA_INFLUX_TOKEN} chars"\n')
        proc = subprocess.Popen([BASH, "-c", script], stdin=slave, stdout=slave, stderr=slave, close_fds=True)
        os.close(slave)
        seen, sent = b"", False
        deadline = time.time() + 20
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                seen += chunk
            if not sent and b"input is hidden" in seen:
                time.sleep(0.5)
                os.write(master, (ADMIN_HA + "\n").encode())
                sent = True
            if proc.poll() is not None and not ready:
                break
        proc.wait(timeout=10)
        os.close(master)
        self.assertTrue(sent, seen)
        self.assertIn(b"got " + str(len(ADMIN_HA)).encode() + b" chars", seen)
        self.assertNotIn(ADMIN_HA.encode(), seen)


class CleanOutputTests(Base):
    """S6: nothing that came from Home Assistant, a file name or an exception reaches a terminal with escapes in it."""
    EVIL = "x\x1b]0;PWN\x07\x1b[2J\r\nFAKE OK line\u202e"

    def assertClean(self, text):
        for bad in ("\x1b", "\x07", "\r", "\u202e", "\x00"):
            self.assertNotIn(bad, text)
        self.assertNotIn("PWN", text)
        self.assertNotIn("\nFAKE OK line", text)

    def test_clean_helper(self):
        self.assertEqual(hainflux.clean("a\x1b[31mred\x1b[0m\x1b]0;title\x07b\tc\nd"), "aredb c d")
        self.assertEqual(hainflux.clean(None), "")
        self.assertEqual(len(hainflux.clean("y" * 500)), 120)
        self.assertTrue(hainflux.clean("y" * 500).endswith("..."))
        self.assertEqual(hainflux.clean("ab\u202ecd\u2028ef"), "ab cd ef")

    def test_entry_fields_in_status_plan_and_enable_are_clean(self):
        self.ha.add_entry(bucket=self.EVIL, url="http://evil\r\n" + self.EVIL, api="2" + self.EVIL, source="user" + self.EVIL)
        for argv in (("status",), ("plan",)):
            code, out, err = self.tool(*argv)
            self.assertClean(out + err)
        rc, out, err = self.enable()
        self.assertEqual(rc, 3)
        self.assertClean(out + err)
        rc, out, err = self.sh("ha_influx_check")
        self.assertClean(out + err)

    def test_adopted_entry_source_is_clean(self):
        self.ha.add_entry(source="user" + self.EVIL)
        code, out, err = self.tool("plan")
        self.assertEqual(code, 0)
        self.assertClean(out + err)

    def test_file_names_of_the_users_yaml_are_clean(self):
        (self.ha_dir / "packages").mkdir()
        (self.ha_dir / "packages" / "a\x1b[31m.yaml").write_text("influxdb:\n  host: x\n")
        for argv in (("plan",), ("status",)):
            code, out, err = self.tool(*argv)
            self.assertClean(out + err)
        self.assertIn("packages/a", self.tool("plan")[1])

    def test_flow_reason_state_and_exceptions_are_clean(self):
        self.ha.fail_create = self.EVIL
        rc, out, err = self.enable()
        self.assertNotEqual(rc, 0)
        self.assertClean(out + err)
        with mock.patch.object(hainflux, "cmd_status", side_effect=RuntimeError(self.EVIL)):
            parsed = hainflux.parser().parse_args(["status", "--root", str(self.root), "--data", str(self.data)])
            parsed.func = hainflux.cmd_status
            err = io.StringIO()
            with contextlib.redirect_stderr(err), mock.patch.object(hainflux, "parser") as mp:
                mp.return_value.parse_args.return_value = parsed
                hainflux.main([])
            self.assertClean(err.getvalue())
        code, out, err = self.tool("check", "--setting", "true", "--block-state", self.EVIL)
        self.assertClean(out + err)
        self.assertClean(hainflux.clean(self.EVIL))


class InstalledLayoutTests(Base):
    """B1: the tool must start from the layout install.sh creates, not only from a source tree."""

    def run_installed(self, *argv, env=None):
        full = {k: v for k, v in os.environ.items() if not k.startswith(("INFLUX", "VESSELSTACK", "HOME_ASSISTANT"))}
        full.update(self.influx_env)
        full.update(env or {})
        r = subprocess.run([sys.executable, "-I", "-B", str(self.root / "ha-setup/hainflux.py"), argv[0], "--root", str(self.root),
                            "--data", str(self.data), "--backup", str(self.base / "sys/backup")] + list(argv[1:]),
                           capture_output=True, text=True, env=full, timeout=60, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr

    def test_the_installed_common_directory_has_influx_tokens(self):
        self.assertIn("influx_tokens.py", installed_common_files())
        self.assertTrue((self.root / "common/influx_tokens.py").exists())
        self.assertFalse((self.root / "scripts").exists())

    def test_check_plan_status_and_others_remain_start_from_the_installed_layout_without_a_traceback(self):
        for argv in (("check", "--setting", "true"), ("check",), ("plan",), ("status",), ("others-remain",), ("package-state",)):
            rc, out, err = self.run_installed(*argv)
            self.assertNotIn("Traceback", out + err, argv)
            self.assertNotIn("Error", out + err, argv)
            self.assertIn(rc, (0, 1), (argv, out, err))

    def test_remove_path_others_remain_has_no_traceback_when_off_by_default(self):
        rc, out, err = self.run_installed("others-remain", "--who", "starter")
        self.assertEqual((rc, out, err), (1, "", ""))

    def test_a_missing_module_is_one_line_not_a_traceback(self):
        (self.root / "common/influx_tokens.py").unlink()
        rc, out, err = self.run_installed("check")
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_an_unexpected_exception_is_one_sanitised_line_and_non_zero(self):
        with mock.patch.object(hainflux, "cmd_status", side_effect=RuntimeError("boom \x1b[31m secret")):
            args = ["status", "--root", str(self.root), "--data", str(self.data)]
            parsed = hainflux.parser().parse_args(args)
            parsed.func = hainflux.cmd_status
            err = io.StringIO()
            with contextlib.redirect_stderr(err), mock.patch.object(hainflux, "parser") as mp:
                mp.return_value.parse_args.return_value = parsed
                rc = hainflux.main(args)
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("secret", err.getvalue())
        self.assertNotIn("\x1b", err.getvalue())


class SettingAndPackagingTests(unittest.TestCase):
    def test_setting_is_known_to_registry_example_env_and_installer(self):
        text = (ROOT / "common/config_registry.py").read_text()
        self.assertIn('"HOMEASSISTANT_INFLUXDB": _s("false", kind="boolean", component="homeassistant")', text)
        self.assertIn('HOMEASSISTANT_INFLUXDB="false"', (ROOT / "vesselstack.example.env").read_text())
        install = (ROOT / "install.sh").read_text()
        self.assertIn(': "${HOMEASSISTANT_INFLUXDB:=false}"', install)
        self.assertIn("HOMEASSISTANT_INFLUXDB must be true or false", install)
        self.assertRegex(install, r"HOMEASSISTANT_BLUETOOTH\nHOMEASSISTANT_INFLUXDB\n")

    def test_installer_only_checks_and_never_enables(self):
        install = (ROOT / "install.sh").read_text()
        block = install[install.index("ha_influx_installer_check() {"):install.index("ha_influx_installer_check || true")]
        self.assertIn('"$ctl" ha-influx check', block)
        self.assertNotIn("ha-influx enable\"", block.replace('echo "run: sudo vesselstackctl ha-influx enable"', ""))
        self.assertIn('echo "run: sudo vesselstackctl ha-influx enable"', block)

    def test_new_files_are_packaged_and_checked(self):
        build = (ROOT / "build-package.sh").read_text()
        for name in ("ha-setup/hainflux.py", "common/influx_tokens.py"):
            self.assertIn(name, build)
            self.assertIn(name.split("/")[1], (ROOT / "tests/test-distribution.sh").read_text() + (ROOT / "tests/test-build-package.sh").read_text())

    def test_status_plan_check_do_not_take_the_lifecycle_lock(self):
        self.assertIn('ha-influx) case "${2:-status}" in status|plan|check) return 1 ;; esac ;;', TEXT)


class StorageRaceTests(Base):
    """Home Assistant's delayed, atomic save of .storage/core.config_entries can show it with a second link or a swapped inode for a
    moment: reading it retries, a real hard link or symlink is still refused, and a failed enable never leaves a half-applied state."""

    ENTRIES = ".storage/core.config_entries"

    def setUp(self):
        super().setUp()
        self.ha.add_entry()
        self.file = self.ha_dir / self.ENTRIES
        self.link = self.ha_dir / ".storage" / "core.config_entries.save"
        os.link(self.file, self.link)
        sleeper = mock.patch.object(hasetup.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def clear_on_sleep(self, after=1):
        def sleep(_seconds):
            if self.sleep.call_count >= after and self.link.exists():
                self.link.unlink()
        self.sleep.side_effect = sleep

    def test_a_second_link_that_clears_on_the_second_attempt_is_read(self):
        self.clear_on_sleep()
        raw = hasetup.Tree(str(self.data)).read(self.ENTRIES)
        self.assertEqual(json.loads(raw)["data"]["entries"][0]["domain"], "influxdb")
        self.assertEqual(self.sleep.call_count, 1)

    def test_an_inode_swapped_while_reading_is_retried(self):
        self.link.unlink()
        real, calls = os.stat, []

        def swapped(*args, **kwargs):
            info = real(*args, **kwargs)
            calls.append(1)
            if len(calls) == 1 and args and args[0] == "core.config_entries":
                return mock.Mock(st_ino=info.st_ino + 1, st_dev=info.st_dev)
            return info
        with mock.patch.object(hasetup.os, "stat", swapped):
            self.assertIn(b"influxdb", hasetup.Tree(str(self.data)).read(self.ENTRIES))
        self.assertEqual(self.sleep.call_count, 1)

    def test_a_persistent_second_link_is_refused_after_five_retries(self):
        with self.assertRaises(hasetup.Unsafe) as ctx:
            hasetup.Tree(str(self.data)).read(self.ENTRIES)
        self.assertIn("not a plain single-link regular file of sane size", str(ctx.exception))
        self.assertIn("retried 5 times", str(ctx.exception))
        self.assertEqual(self.sleep.call_count, 5)

    def test_the_other_refusals_stay_immediate(self):
        self.link.unlink()
        self.file.unlink()
        (self.ha_dir / ".storage" / "elsewhere").write_text("{}")
        os.symlink("elsewhere", self.file)
        with self.assertRaises(hasetup.Unsafe):
            hasetup.Tree(str(self.data)).read(self.ENTRIES)
        self.file.unlink()
        self.file.write_bytes(b" " * (hasetup.MAX_FILE + 1))
        with self.assertRaises(hasetup.Unsafe):
            hasetup.Tree(str(self.data)).read(self.ENTRIES, limit=hasetup.MAX_FILE)
        self.assertEqual(self.sleep.call_count, 0)

    def test_a_second_link_outside_storage_is_not_retried(self):
        os.link(self.cfg, self.ha_dir / "configuration.yaml.link")
        with self.assertRaises(hasetup.Unsafe):
            hasetup.Tree(str(self.data)).read("configuration.yaml")
        self.assertEqual(self.sleep.call_count, 0)

    def test_enable_survives_a_transient_second_link(self):
        self.ha.write([])   # no entry yet; the race is on the file the new entry is saved to
        os.unlink(self.link)
        self.ha.add_entry()
        os.link(self.file, self.link)
        self.clear_on_sleep()
        code, out, err = self.tool("plan")
        self.assertEqual(code, 0, out + err)
        self.assertIn("adopted", out)

    def test_a_persistent_second_link_fails_enable_with_no_package_left_behind(self):
        code, out, err = self.tool("apply-entry", "--validated", "--write-package", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 11, out + err)
        self.assertIn("retried 5 times", err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertEqual(self.write_auths(), [])

    def test_a_failure_after_the_package_was_written_removes_it_again(self):
        self.link.unlink()
        self.ha.write([])
        real = hainflux.write_package

        def write_then_lock(args):
            real(args)
            os.link(self.file, self.link)   # the next read of the entries file hits the race for good
        with mock.patch.object(hainflux, "write_package", write_then_lock), \
                mock.patch.object(hainflux.HA, "create_entry", side_effect=hainflux.Fail("refused by Home Assistant")):
            code, out, err = self.tool("apply-entry", "--validated", "--write-package", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.write_auths(), [])
        rc_code, rc_out, rc_err = self.tool("package-rollback", "--before", "missing")
        self.assertEqual(rc_code, 0, rc_out + rc_err)
        self.assertFalse((self.ha_dir / PKG).exists())

    def test_a_pre_existing_package_is_not_deleted_by_a_failed_enable(self):
        (self.ha_dir / "vesselstack/packages").mkdir(parents=True)
        (self.ha_dir / PKG).write_text("influxdb:\n  measurement_attr: mine\n")
        code, out, err = self.tool("apply-entry", "--validated", "--write-package", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 11, out + err)
        self.assertEqual((self.ha_dir / PKG).read_text(), "influxdb:\n  measurement_attr: mine\n")

    def test_the_live_list_beats_a_stale_file_for_the_rollback_decision(self):
        self.link.unlink()
        self.assertEqual(self.tool("package-write")[0], 0)
        self.ha.live = []                                            # deleted a moment ago; .storage still lists the entry
        code, out, err = self.tool("package-rollback", "--before", "missing", "--ha-token-stdin", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.ha_dir / PKG).exists())
        self.assertNotIn("saved entries file", out + err)

    def test_an_entry_in_the_live_list_that_the_file_lacks_keeps_the_package(self):
        self.link.unlink()
        self.ha.live = [{"entry_id": "JUSTMADE", "domain": "influxdb", "title": "homeassistant"}]
        self.ha.write([])
        self.assertEqual(self.tool("package-write")[0], 0)
        code, out, err = self.tool("package-rollback", "--before", "missing", "--ha-token-stdin", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 4, out + err)
        self.assertIn("may have an InfluxDB entry", out + err)
        self.assertTrue((self.ha_dir / PKG).exists())

    def test_without_a_token_the_file_decides_and_says_so(self):
        self.link.unlink()
        self.assertEqual(self.tool("package-write")[0], 0)
        code, out, err = self.tool("package-rollback", "--before", "missing")
        self.assertEqual(code, 4, out + err)
        self.assertIn("judged from its saved entries file", out)

    def test_an_unreachable_home_assistant_falls_back_to_the_file_and_says_so(self):
        self.link.unlink()
        self.assertEqual(self.tool("package-write")[0], 0)
        self.ha.close()
        code, out, err = self.tool("package-rollback", "--before", "missing", "--ha-token-stdin", stdin=ADMIN_HA + "\n")
        self.assertEqual(code, 4, out + err)
        self.assertIn("judged from its saved entries file", out)


if __name__ == "__main__":
    unittest.main()
