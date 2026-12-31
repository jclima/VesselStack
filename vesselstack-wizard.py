#!/usr/bin/env python3
"""Loopback-only first-run configuration wizard for VesselStack."""

import argparse, contextlib, hmac, http.client, importlib.util, ipaddress, json, os, platform, re, secrets, shlex, shutil, socketserver, subprocess, sys, threading
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent
WIZARD = ROOT / "wizard"
OUTPUT = ROOT / "vesselstack.env"
ALLOWED = re.compile(r"^[A-Za-z0-9 _.,:/@+()-]*$")
CORE_COMPONENTS = ("homeassistant", "influxdb", "grafana", "prometheus", "mosquitto", "homepage")
from common import env_file
from common.config_registry import DEFAULTS as REGISTRY_DEFAULTS, CORE_COMPONENTS as REGISTRY_CORE_COMPONENTS, validate_value as registry_validate_value
CORE_COMPONENTS = REGISTRY_CORE_COMPONENTS
DEFAULTS = dict(REGISTRY_DEFAULTS)
# Sign-in passphrases are hashed here (scrypt, the shared module) and only the hash is ever written; install.sh
# imports each hash into its sign-in store and removes the key. The plaintext never reaches validate() or render().
HASH_KEYS=("CONTROL_PANEL_PASSPHRASE_HASH","BOAT_CHAT_PASSPHRASE_HASH")
PASSPHRASE_PSEUDO={"PANEL_PASSPHRASE":("CONTROL_PANEL_PASSPHRASE_HASH",12,"Control Panel"),"CHAT_PASSPHRASE":("BOAT_CHAT_PASSPHRASE_HASH",8,"Boat Chat")}
_AUTH=None
def auth_module():
    global _AUTH
    if _AUTH is None:
        spec=importlib.util.spec_from_file_location("vesselstack_auth",ROOT/"common"/"vesselstack_auth.py")
        if not spec or not spec.loader or not (ROOT/"common"/"vesselstack_auth.py").is_file(): raise ValueError("common/vesselstack_auth.py is missing; sign-in passphrases cannot be set here")
        module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); _AUTH=module
    return _AUTH

def hash_signin(pseudo,passphrase,values):
    """Check a typed passphrase with the stores' own rules and return its hash (never the text)."""
    key,minimum,name=PASSPHRASE_PSEUDO[pseudo]; module=auth_module()
    if not isinstance(passphrase,str): raise ValueError(f"{name} passphrase must be text")
    boat_code=key=="CONTROL_PANEL_PASSPHRASE_HASH" and easy_signin(values)
    if boat_code: name="Boat code"
    try: module.check_new_code(passphrase) if boat_code else module.check_new_passphrase(passphrase,minimum)
    except module.AuthError as exc: raise ValueError(f"{name if boat_code else name+' passphrase'}: {exc}") from None
    other=values.get("BOAT_CHAT_PASSPHRASE_HASH" if key=="CONTROL_PANEL_PASSPHRASE_HASH" else "CONTROL_PANEL_PASSPHRASE_HASH","")
    if other and module.verify_passphrase(passphrase,other): raise ValueError("Choose different passphrases for the Control Panel and Boat Chat.")
    return module.hash_passphrase(passphrase)

def expand_signin(values):
    """Web API: replace PANEL_PASSPHRASE / CHAT_PASSPHRASE (typed text, or empty to skip) by their hashes."""
    if not isinstance(values,dict) or not any(k in values for k in PASSPHRASE_PSEUDO): return values
    values=dict(values); typed={k:values.pop(k) for k in PASSPHRASE_PSEUDO if k in values}
    typed={k:v for k,v in typed.items() if v!=""}
    if len(typed)==2 and typed["PANEL_PASSPHRASE"]==typed["CHAT_PASSPHRASE"]: raise ValueError("Choose different passphrases for the Control Panel and Boat Chat.")
    mode={k:values[k] for k in ("VESSELSTACK_ACCESS_MODE","SECURE_APP_ACCESS") if k in values}
    for pseudo,text in typed.items(): values[PASSPHRASE_PSEUDO[pseudo][0]]=hash_signin(pseudo,text,mode)
    return values

def with_signin_mode(values):
    """The saved file names the sign-in mode, so an upgrade never decides it over what was chosen here (the 0.22.0
    migration opens an unrecorded boat to the network). Secure app access means strict; otherwise easy unless given."""
    mode=str(values.get("VESSELSTACK_ACCESS_MODE","")).strip()
    if str(values.get("SECURE_APP_ACCESS","false")).strip()=="true": mode="strict"
    return {**values,"VESSELSTACK_ACCESS_MODE":mode or "easy"}

def easy_signin(values):
    """Easy sign-in unless strict is set or Secure app access is on (install.sh decides the same way)."""
    return str(values.get("VESSELSTACK_ACCESS_MODE", "")).strip() != "strict" and str(values.get("SECURE_APP_ACCESS", "false")).strip() != "true"

def panel_passphrase_required(values):
    """Whether a typed panel passphrase is needed: strict sign-in with a network Control Panel, or Secure app
    access. An easy boat without a typed boat code gets one from the installer."""
    if str(values.get("SECURE_APP_ACCESS", "false")).strip() == "true": return True
    if easy_signin(values): return False
    try: return not ipaddress.ip_address(str(values.get("CONTROL_PANEL_HOST", DEFAULTS["CONTROL_PANEL_HOST"])).strip()).is_loopback
    except ValueError: return False

def require_panel_passphrase(values, *, typed=False):
    """Enforce the network-panel passphrase gate at an explicit save boundary."""
    if not panel_passphrase_required(values): return
    key = "PANEL_PASSPHRASE" if typed else "CONTROL_PANEL_PASSPHRASE_HASH"
    if not values.get(key):
        raise ValueError("A Control Panel passphrase is required when devices on your boat network can open the Control Panel")

def normalize_disabled_components(value):
    items=[item.strip() for item in value.split(",") if item.strip() and item.strip() != "heimdall"]  # Heimdall was retired
    if len(items) != len(set(items)) or any(item not in CORE_COMPONENTS for item in items):
        raise ValueError("VESSELSTACK_DISABLED_COMPONENTS must contain unique allowed core component IDs")
    return ",".join(items)

def compose_available():
    if not shutil.which("docker"): return False
    try:
        return subprocess.run(["docker","compose","version"], timeout=4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired): return False

def probe_signalk(host="127.0.0.1", port=3000, timeout=0.8, max_body=65536):
    """Return a verified local Signal K base URL, or None.

    This deliberately uses a direct HTTPConnection. It does not follow redirects,
    consult proxy settings, or send credentials. Only the discovery document's
    endpoints.v1 signalk-http/signalk-ws entries count as Signal K evidence.
    """
    connection = None
    try:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        connection.request("GET", "/signalk", headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        body = response.read(max_body + 1)
        if len(body) > max_body:
            return None
        document = json.loads(body.decode("utf-8"))
        if not isinstance(document, dict):
            return None
        endpoint_root = document.get("endpoints", {})
        if not isinstance(endpoint_root, dict):
            return None
        endpoints = endpoint_root.get("v1", {})
        if not isinstance(endpoints, dict):
            return None
        candidates = (endpoints.get("signalk-http"), endpoints.get("signalk-ws"))
        for candidate in candidates:
            if not isinstance(candidate, str) or len(candidate) > 2048:
                continue
            parsed = urlsplit(candidate)
            if parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.netloc or parsed.username or parsed.password:
                continue
            # Never trust an advertised host. Discovery was made against this
            # local server, so keep the verified local base address.
            return f"http://{host}:{port}"
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError, http.client.HTTPException, RecursionError):
        return None
    finally:
        if connection is not None:
            try: connection.close()
            except OSError: pass
    return None

def system_report(*, probe=True):
    # Exclude container/VPN/bridge names: they add noise and can expose local
    # topology in support screenshots. Only installation-relevant links belong
    # in the browser inventory.
    interfaces=sorted(p.name for p in Path("/sys/class/net").glob("*") if p.name.startswith(("eth","en","wlan","wl","can")))
    signalk_url = probe_signalk() if probe else None
    return {"architecture":platform.machine(),"os":platform.platform(),"docker":bool(shutil.which("docker")),"compose":compose_available(),"interfaces":interfaces,"can0":"can0" in interfaces,"memory_gib":round(os.sysconf("SC_PAGE_SIZE")*os.sysconf("SC_PHYS_PAGES")/2**30,1),"output":str(OUTPUT),"signalk":{"verified":bool(signalk_url),"url":signalk_url or ""}}

def normalize_units(value):
    """Older wizards offered "nautical"; it is read as metric (knots and nautical miles are kept anyway)."""
    text=value.strip().lower() if isinstance(value,str) else value
    if text=="nautical":
        print("Note: BOAT_UNITS=nautical is no longer a separate option; using metric (knots and nautical miles are kept).",file=sys.stderr)
        return "metric"
    return text if text in {"us_customary","metric"} else value

def validate(values):
    result=DEFAULTS.copy()
    for key,value in values.items():
        if key in HASH_KEYS:
            if not isinstance(value,str) or (value and not auth_module().valid_hash(value)): raise ValueError(f"Invalid value for {key}: it must be a hash made by this wizard")
            result[key]=value; continue
        if not isinstance(value,str) or "\n" in value or "\r" in value or not ALLOWED.fullmatch(value): raise ValueError(f"Invalid value for {key}")
        if key in ("AGENT_WRITE_ENABLE", "AGENT_WRITE_LIMITED_LOADS", "AGENT_MCP_MODE") and value != DEFAULTS[key]:
            raise ValueError(f"{key} is not set in this wizard")
        if key == "BOAT_UNITS": value = normalize_units(value)
        result[key]=registry_validate_value(key,value)
    result["VESSELSTACK_DISABLED_COMPONENTS"] = normalize_disabled_components(result["VESSELSTACK_DISABLED_COMPONENTS"])
    if result.get("VESSELSTACK_USER")=="root": raise ValueError("Invalid VESSELSTACK_USER: the service account must not be root")
    for key in ("VESSELSTACK_ROOT","VESSELSTACK_DATA"):
        path=result.get(key,"")
        if not path.startswith("/") or ".." in path.split("/") or (path!="/" and path.endswith("/")) or not re.fullmatch(r"[A-Za-z0-9._/-]+",path): raise ValueError(f"Invalid {key}: use an absolute path of letters, numbers, dot, underscore, hyphen and slash")
    if result.get("VESSELSTACK_DATA") in {"/","/var/lib","/srv","/opt","/usr","/etc","/var","/mnt","/media","/tmp","/boot","/dev"}: raise ValueError("Invalid VESSELSTACK_DATA: choose a dedicated folder such as /opt/vesselstack-data, not a shared system directory")
    if result["SIGNALK_MODE"] not in {"existing","docker","native"}: raise ValueError("Invalid Signal K mode")
    result["BOAT_UNITS"]=normalize_units(result["BOAT_UNITS"])
    if result["BOAT_UNITS"] not in {"us_customary","metric"}: raise ValueError("Invalid BOAT_UNITS: use us_customary or metric")
    if result["SECURE_APP_ACCESS"] == "true":
        result.update(LAN_PRESETS["local"])
        result["CONTROL_PANEL_HOST"] = "127.0.0.1"
    if _any_ip(result["CONTROL_PANEL_HOST"]): raise ValueError("Invalid CONTROL_PANEL_HOST: enter an IP address")
    for key in ("SIGNALK_VESSELTWIN_PRELOAD","SIGNALK_DATAPATH_AUTOCONFIG","SIGNALK_MARINE_BUNDLE","SOCKETCAN_ENABLE","VESSELSTACK_CAN_CREATE_VCAN","AIS_ENABLE","TELEGRAM_ENABLE","ALERTS_ENABLE","TELEMETRY_INDEXER_ENABLE","NODE_EXPORTER_ENABLE","NODERED_ENABLE","DISPLAYS_ENABLE","VESSELSTACK_FIREWALL_ENABLE","VESSELSTACK_FIREWALL_STRICT","VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK","REMOTE_PANEL_SERVE","SECURE_APP_ACCESS"):
        if result[key] not in {"true","false"}: raise ValueError(f"Invalid boolean for {key}")
    if result["REMOTE_ACCESS"] not in {"off","tailscale"}: raise ValueError("Invalid REMOTE_ACCESS: use off or tailscale")
    if result["SECURE_APP_ACCESS"] == "true" and result.get("SECURE_APP_BIND"):
        import ipaddress
        ip = ipaddress.ip_address(result["SECURE_APP_BIND"])
        if not ip.is_private or ip.is_loopback or ip.is_link_local: raise ValueError("SECURE_APP_BIND must be a private LAN IPv4 address")
    for key in ("VESSELSTACK_FIREWALL_ALLOW_TCP","VESSELSTACK_FIREWALL_ALLOW_UDP"):
        if result[key] and not re.fullmatch(r"[0-9]{1,5}(:[0-9]{1,5})?(,[0-9]{1,5}(:[0-9]{1,5})?)*",result[key]): raise ValueError(f"Invalid port list for {key}")
    if result["INFLUXDB_RAW_RETENTION"] and not re.fullmatch(r"0|[1-9][0-9]{0,4}[hdw]",result["INFLUXDB_RAW_RETENTION"]): raise ValueError("Invalid raw retention: use 0, or a duration such as 720h, 30d or 8w")
    if not re.fullmatch(r"[1-9][0-9]{0,4}[hdw]",result["PROMETHEUS_RETENTION"]): raise ValueError("Invalid Prometheus retention: use a duration such as 720h, 30d or 8w")
    return result

def load_env(path):
    """Parse a KEY=VALUE env file with the shared strict grammar (common/env_file.py; nothing is expanded or
    executed, the last assignment wins). A line the grammar refuses raises ValueError naming the line numbers, never the value."""
    try: return {r.key: r.value for r in env_file.load(path)}
    except env_file.EnvFileError as exc:
        raise ValueError("; ".join(f"line {n}: {code}: {hint}" for n,_,code,hint in exc.errors)) from None
    except UnicodeDecodeError as exc: raise ValueError("not valid UTF-8") from None

# Older installers wrote the release default of their day into these two settings, so they never moved forward.
OLD_PINNED_DEFAULTS={"SIGNALK_VERSION":"v2.27.0","AIS_IMAGE":"ghcr.io/jvde-github/ais-catcher:v0.70"}

def blank_old_defaults(base):
    """A base file without HOMEPAGE_VERSION predates the component version settings: an old pinned default
    is not a choice, so it is cleared once (the same rule as install.sh). Otherwise the wizard would write
    HOMEPAGE_VERSION next to the old value and the installer could no longer tell."""
    if "HOMEPAGE_VERSION" in base: return base
    base=dict(base)
    for key,old in OLD_PINNED_DEFAULTS.items():
        if base.get(key)==old:
            print(f"Note: {key} now follows the release default (it was pinned at {old} by an older installer).",file=sys.stderr)
            base[key]=""
    return base

def expand_lan_access(values):
    """Web API: replace the LAN_ACCESS pseudo-setting (see LAN_PRESETS, shared with the terminal
    wizard) by the real bind settings. The preset wins over explicit bind values; the control
    panel is in no preset; LAN_ACCESS itself is never stored (validate() rejects it)."""
    if not isinstance(values,dict): raise ValueError("values must be an object")
    if "LAN_ACCESS" not in values: return values
    values=dict(values); name=values.pop("LAN_ACCESS")
    if not isinstance(name,str) or name not in LAN_PRESETS: raise ValueError("Invalid LAN_ACCESS: use one of "+", ".join(LAN_PRESETS))
    values.update(LAN_PRESETS[name])
    if values.get("SECURE_APP_ACCESS") == "true":
        values.update(LAN_PRESETS["local"])
        values["CONTROL_PANEL_HOST"] = "127.0.0.1"
    return values

def render(values):
    return "# Generated by the VesselStack installation wizard.\n"+"".join(f"{key}={shlex.quote(value)}\n" for key,value in validate(values).items())

def save_env(path,text):
    """Write the env file 0600 from the start (never briefly world-readable), never through a symlink."""
    temp=path.with_name(path.name+".tmp")
    try: os.unlink(temp)
    except FileNotFoundError: pass
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as handle: handle.write(text)
    os.replace(temp,path)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

class Handler(SimpleHTTPRequestHandler):
    # Per-run secret; set by main() (or tests). While unset, every API call is refused.
    token = None  # never embedded in served files: delivered in the URL fragment (see main)
    # When true (--exit-after-save) the server stops after the first successful save,
    # so a calling installer knows the wizard is finished.
    exit_after_save = False
    launched_by_installer = False
    def __init__(self,*args,**kwargs): super().__init__(*args,directory=str(WIZARD),**kwargs)
    def log_message(self,fmt,*args): pass
    def end_headers(self):
        self.send_header("Cache-Control","no-store"); self.send_header("X-Content-Type-Options","nosniff"); self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'"); super().end_headers()
    def reply(self,status,payload):
        body=json.dumps(payload).encode(); self.send_response(status); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
    def allowed_origins(self):
        port=self.server.server_address[1]
        return {f"{host}:{port}" for host in LOCAL_HOSTS}
    def host_ok(self):
        # DNS-rebinding defence: only the loopback names on the bound port are served.
        if self.headers.get("Host","").lower() not in self.allowed_origins(): return False
        origin=self.headers.get("Origin")
        if origin is not None and origin.lower() not in {"http://"+h for h in self.allowed_origins()}: return False
        return True
    def token_ok(self):
        expected=type(self).token; given=self.headers.get("X-Wizard-Token","")
        return bool(expected) and hmac.compare_digest(expected.encode(),given.encode())
    def do_GET(self):
        if not self.host_ok(): return self.reply(403,{"error":"Forbidden host or origin"})
        route=self.path.split("?",1)[0]
        if route=="/api/system":
            if not self.token_ok(): return self.reply(403,{"error":"Missing or invalid wizard token"})
            return self.reply(200,{**system_report(),"installer":type(self).launched_by_installer})
        return super().do_GET()
    def do_POST(self):
        if not self.host_ok(): return self.reply(403,{"error":"Forbidden host or origin"})
        if self.path!="/api/save": return self.reply(404,{"error":"Not found"})
        if not self.token_ok(): return self.reply(403,{"error":"Missing or invalid wizard token"})
        if self.headers.get_content_type()!="application/json": return self.reply(415,{"error":"Content-Type must be application/json"})
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size>65536: raise ValueError("Request too large")
            values=json.loads(self.rfile.read(size)).get("values",{})
            values=expand_lan_access(values)
            require_panel_passphrase(values, typed=True)
            save_env(OUTPUT,render(with_signin_mode(expand_signin(values))))
            self.reply(200,{"saved":str(OUTPUT),"next":f"sudo ./install.sh --config {OUTPUT.name} --dry-run",
                            "finished":type(self).exit_after_save,"installer":type(self).launched_by_installer})
            if type(self).exit_after_save: threading.Thread(target=self.server.shutdown,daemon=True).start()
        except (ValueError,json.JSONDecodeError,OSError,AttributeError) as exc: self.reply(400,{"error":str(exc)})

# ---------------------------------------------------------------------------
# Terminal wizard (--cli). No network surface: it only reads answers and writes
# the env file. It reuses DEFAULTS, validate(), render() and ALLOWED above, so the
# rules are the same as in the web wizard; FIELDS only adds prompts, help text and a
# few stricter checks that install.sh enforces anyway (so mistakes show up now, not later).
# ---------------------------------------------------------------------------

TIMEZONE_FILE = Path("/etc/timezone")
LOCALTIME_LINK = Path("/etc/localtime")
YES_NO = {"y":"true","yes":"true","true":"true","1":"true","n":"false","no":"false","false":"false","0":"false"}
BACK = object()

class Aborted(Exception):
    """The answers ended (EOF) before the configuration was saved."""

def _re(regex,message):
    compiled=re.compile(regex)
    return lambda value: None if compiled.fullmatch(value) else message

def _version(key):
    def check(value):
        try: registry_validate_value(key,value)
        except ValueError as exc: return str(exc)
        return None
    return check

def _number(low,high,what):
    def check(value):
        if not re.fullmatch(r"[0-9]{1,7}",value) or not low<=int(value)<=high: return f"{what}: enter a whole number from {low} to {high}."
    return check

def _ipv4(value):
    try: ipaddress.IPv4Address(value)
    except ValueError: return "Enter an IPv4 address such as 127.0.0.1 (this device only) or 0.0.0.0 (all networks)."

def _host_list(value):
    if not re.fullmatch(r"[A-Za-z0-9_.:,-]*", value): return "Use host names (or HOST:PORT) separated by commas."

def _any_ip(value):
    try: ipaddress.ip_address(value)
    except ValueError: return "Enter an IP address such as 127.0.0.1."

def _timezone(value):
    if not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}",value): return "Use a name such as Europe/Oslo or UTC."
    try:
        import zoneinfo
        known=zoneinfo.available_timezones()
    except (ImportError,OSError): known=set()
    if known and value not in known and value!="UTC": return "Unknown timezone. Use a name such as Europe/Oslo, America/New_York or UTC."

def _install_path(value):
    if not value.startswith("/") or ".." in value.split("/"): return "Enter an absolute path such as /opt/vesselstack."
    if " " in value: return "The path cannot contain spaces."
    if value.startswith(("/home/","/root/")) or value in ("/home","/root"): return "Not under /home or /root (the services run with ProtectHome)."

def _backup_path(value):
    if not value.startswith("/") or ".." in value.split("/"): return "Enter an absolute path such as /media/vesselstack-backup/backups."

def _account(value):
    if value=="root" or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}",value): return "Use a plain lower-case account name (not root), for example boat."

DIMENSION_KEYS = {"BOAT_LOA_M", "BOAT_BEAM_M"}
_DIMENSION_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_METRES_PER_FOOT = Decimal("0.3048")

def _dimension_check(key, value):
    """Validate a canonical metres value using the registry's range and number rules."""
    if not _DIMENSION_NUMBER.fullmatch(value):
        return "Enter a positive decimal number."
    try:
        registry_validate_value(key, value)
    except ValueError as exc:
        return str(exc)

def _dimension_to_metres(value, units):
    """Convert an interactive value to a stable canonical metres string."""
    if not _DIMENSION_NUMBER.fullmatch(value):
        raise ValueError("Enter a positive decimal number.")
    try:
        amount = Decimal(value)
        metres = amount if units == "metric" else amount * _METRES_PER_FOOT
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a positive decimal number.") from None
    return format(metres.normalize(), "f")

def _dimension_from_metres(value, units):
    """Format a stored canonical metres value for an interactive prompt/review."""
    if not value:
        return value
    amount = Decimal(value)
    shown = amount if units == "metric" else (amount / _METRES_PER_FOOT).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(shown.normalize(), "f")

def _dimension_field(field, units):
    """Return a prompt copy whose labels and help describe the selected display units."""
    if field["key"] not in DIMENSION_KEYS:
        return field
    result = dict(field)
    unit = "metres" if units == "metric" else "decimal feet"
    noun = "Length overall" if field["key"] == "BOAT_LOA_M" else "Beam"
    result["label"] = f"{noun} ({unit})"
    if field["key"] == "BOAT_LOA_M":
        example = "12.5" if units == "metric" else "41"
    else:
        example = "3.2" if units == "metric" else "10.5"
    result["help"] = f"Optional, entered in {unit}. For example {example}. Type - to clear. Settings are stored in metres."
    return result

PORT=_number(1,65535,"Port")
NAME=_re(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}","Letters, digits, dot, underscore and hyphen only (no spaces).")
URL=_re(r"https?://[A-Za-z0-9_.-]+(:[0-9]{1,5})?(/[A-Za-z0-9_./-]*)?","Enter an address such as http://127.0.0.1:3000.")
SECRET=_re(r"\S{12,128}","At least 12 characters, no spaces. (Press Enter to have one generated instead.)")
TOKEN=_re(r"\S{1,2048}","No spaces.")
BOATCHAT_PROVIDERS=[("local","built into your boat computer, no cloud account needed (recommended)"),("openai","OpenAI (API key added later in Boat Chat Settings)"),("vercel","Vercel AI Gateway"),("bedrock","Amazon Bedrock"),("google","Google Gemini"),("ollama","an Ollama server you run"),("openai_compatible","any OpenAI-compatible endpoint"),("anthropic","Anthropic (API key added later in Boat Chat Settings)"),("xai","xAI (API key added later in Boat Chat Settings)"),("openrouter","OpenRouter (API key added later in Boat Chat Settings)"),("codex_cli","Codex CLI, already installed and signed in on this computer"),("claude_cli","Claude CLI, already installed, with an Anthropic API key, Bedrock or Google Cloud set up")]

def F(key,label,help,kind="text",**extra):
    spec={"key":key,"label":label,"help":help,"kind":kind,"advanced":False,"optional":False,"required":False}
    spec.update(extra); return spec

def _can_hint(s):
    if s.facts.get("can0"): return "Found a can0 interface on this computer. Even so, enable it only after the bench checks in docs/INSTALLATION.md."
    return "No can0 interface found yet (normal before the CAN HAT overlay is installed). You can enable it later."

def _vcan_after(s):
    v=s.values
    if v["VESSELSTACK_CAN_CREATE_VCAN"]=="true" and v["SOCKETCAN_INTERFACE"]=="can0": v["SOCKETCAN_INTERFACE"]="vcan0"
    if v["VESSELSTACK_CAN_CREATE_VCAN"]=="false" and v["SOCKETCAN_INTERFACE"]=="vcan0": v["SOCKETCAN_INTERFACE"]="can0"

def _fw_hint(s):
    names=[n for n in s.facts.get("interfaces",[]) if n.startswith(("wl",))]
    return ("Wi-Fi interface found: "+", ".join(names)+".") if names else "No Wi-Fi interface found; the default name is wlan0."

# "Who can reach the dashboards?" is a pseudo-setting: it expands at once into the real bind
# settings and is never written to the env file (so it cannot drift from them). The control
# panel (CONTROL_PANEL_HOST) is deliberately in NO preset: it is a root-level configuration editor.
LAN_PRESETS={
 "local":{"VESSELSTACK_WEB_BIND_ADDRESS":"127.0.0.1","VESSELSTACK_DATA_BIND_ADDRESS":"127.0.0.1","BOAT_CHAT_HOST":"127.0.0.1","HOMEASSISTANT_BIND_ADDRESS":"127.0.0.1"},
 "dashboards":{"VESSELSTACK_WEB_BIND_ADDRESS":"0.0.0.0","VESSELSTACK_DATA_BIND_ADDRESS":"127.0.0.1","BOAT_CHAT_HOST":"0.0.0.0","HOMEASSISTANT_BIND_ADDRESS":"0.0.0.0"},
 "all":{"VESSELSTACK_WEB_BIND_ADDRESS":"0.0.0.0","VESSELSTACK_DATA_BIND_ADDRESS":"0.0.0.0","BOAT_CHAT_HOST":"0.0.0.0","HOMEASSISTANT_BIND_ADDRESS":"0.0.0.0"},
}
LAN_DEFAULT="dashboards"

def lan_preset_of(values):
    for name,keys in LAN_PRESETS.items():
        if all(values.get(key)==value for key,value in keys.items()): return name
    return "custom"

def apply_lan_preset(values,name): values.update(LAN_PRESETS[name])

def firewall_note(values):
    """Plain statement of what an enabled firewall does to LAN access (empty when it is off)."""
    if values.get("VESSELSTACK_FIREWALL_ENABLE")!="true": return ""
    iface=values.get("VESSELSTACK_UNTRUSTED_INTERFACE","wlan0")
    if values.get("VESSELSTACK_FIREWALL_STRICT")=="true":
        what="everything except the allow-listed ports ("+(values.get("VESSELSTACK_FIREWALL_ALLOW_TCP") or "none")+")"
    else:
        what="Grafana, InfluxDB, Prometheus, MQTT, Node-RED, NMEA 0183 (10110), Signal K, Home Assistant, Boat Chat and the Control Panel"
    return (f"The firewall is ON and treats {iface} as untrusted: devices that reach this boat computer over {iface} (usually Wi-Fi) are blocked from {what}. "
            f"If this boat computer is on your network over {iface}, those services will NOT be reachable from other devices: pick another untrusted interface, or turn the firewall off.")

def lan_notes(values):
    """Warnings that go with the chosen access level (never secrets)."""
    preset=lan_preset_of(values); notes=[]
    if preset!="local" and firewall_note(values): notes.append(firewall_note(values))
    if preset in ("all","custom") and values.get("VESSELSTACK_DATA_BIND_ADDRESS")!="127.0.0.1":
        notes.append("InfluxDB (API token), MQTT (password) and Prometheus (NO login at all) are open to every device on the network. Turn on the firewall (and keep Ethernet or a VPN as your way in), or use the 'dashboards' option.")
    if preset=="local":
        notes.append("Home Assistant (8123) only opens on this boat computer. If your existing http settings conflict, the installer stops. See docs/NETWORK.md. Signal K (3000) is still reachable on every network. Use strict firewall rules or keep your boat computer off untrusted networks. Check with sudo vesselstackctl urls.")
    return notes

def _lan_hint(s):
    lines=["Grafana, Homepage, Boat Chat (needs its access token), Home Assistant and Signal K; the Control Panel has its own access choice below."]
    note=firewall_note(s.values)
    if note: lines.append("WARNING: "+note)
    return "\n    ".join(lines)

def _secret(key,label,what):
    return F(key,label,f"{what} Press Enter to have a strong random value generated during installation (recommended). It is never shown on screen or stored anywhere but the root-only configuration.",
        "secret",advanced=True,check=SECRET,generate=True)

SECTIONS=[
 {"title":"Your boat","intro":"Your dashboards and Boat Chat use these details to identify your boat.","fields":[
  F("BOAT_NAME","Boat name","Shown in dashboards and Boat Chat. Letters, digits, spaces, dot, underscore, hyphen.",required=True,check=_re(r"[A-Za-z0-9_. -]{1,60}","Letters, digits, spaces, dot, underscore and hyphen only (up to 60).")),
  F("BOAT_TYPE","Boat type","For example Motor vessel, Sailing yacht, Catamaran. Free text.",required=True),
  F("BOAT_UNITS","Display units","How depths, temperatures, pressures and volumes are shown. Speeds stay in knots and distances in nautical miles either way.","choice",choices=[("us_customary","feet, degrees F, psi, US gallons"),("metric","metres, degrees C, kPa, litres")]),
  F("BOAT_TIMEZONE","Timezone","Used for timestamps, daily summaries and charts. Detected from this computer when possible.",required=True,check=_timezone,hint=lambda s:"Detected from this computer: "+s.facts["timezone"] if s.facts.get("timezone") else None),
  F("@details","Add optional vessel details (MMSI, call sign, length, beam)?","All of these are optional and private: they are stored only in the root-only configuration on your boat computer, never sent anywhere, and only used to label your own data (for example to recognise your own vessel in AIS). Skip them if unsure.","gate",
    default=lambda s:any(s.values[k] for k in ("BOAT_MMSI","BOAT_CALLSIGN","BOAT_LOA_M","BOAT_BEAM_M"))),
  F("BOAT_MMSI","MMSI (9 digits)","Your Maritime Mobile Service Identity. Optional and private. Type - to clear.",optional=True,private=True,check=_re(r"[0-9]{9}","An MMSI has exactly 9 digits."),when=lambda s:s.flags.get("@details")),
  F("BOAT_CALLSIGN","Call sign","Your radio call sign. Optional and private. Type - to clear.",optional=True,private=True,check=_re(r"[A-Za-z0-9]{3,10}","Letters and digits only, 3 to 10 characters."),when=lambda s:s.flags.get("@details")),
  F("BOAT_LOA_M","Length overall (metres)","Optional, entered in metres. For example 12.5. Type - to clear. Settings are stored in metres.",optional=True,check=lambda v:_dimension_check("BOAT_LOA_M",v),when=lambda s:s.flags.get("@details")),
  F("BOAT_BEAM_M","Beam (metres)","Optional, entered in metres. For example 3.2. Type - to clear. Settings are stored in metres.",optional=True,check=lambda v:_dimension_check("BOAT_BEAM_M",v),when=lambda s:s.flags.get("@details")),
  F("VESSELSTACK_USER","Service account","The Linux account the services run as. It is created if missing (no login shell).",advanced=True,required=True,check=_account),
  F("VESSELSTACK_UID","Service account user id","Ignored: the installer always uses the user id of VESSELSTACK_USER.",advanced=True,required=True,check=_number(1,65534,"User id")),
  F("VESSELSTACK_GID","Service account group id","Ignored: the installer always uses the group id of VESSELSTACK_USER.",advanced=True,required=True,check=_number(1,65534,"Group id")),
  F("VESSELSTACK_ROOT","Application folder","Where the application is installed. Not under /home or /root, no spaces.",advanced=True,required=True,check=_install_path),
  F("VESSELSTACK_DATA","Data folder","Where databases and logs live. Put it on the SSD. Not under /home or /root, no spaces.",advanced=True,required=True,check=_install_path),
  F("VESSELSTACK_BACKUP","Backup folder","Where backups are written; removable media is best.",advanced=True,required=True,check=_backup_path),
  F("VESSELSTACK_DISABLED_COMPONENTS","Disabled core components","Managed by the Control Panel or vesselstackctl; this membership is preserved by the wizard.",advanced=True,when=lambda s:False)]},
 {"title":"Signal K (the boat data hub)","intro":"Signal K collects data from your instruments and serves it to everything else.","fields":[
  F("SIGNALK_MODE","How should Signal K run?","docker: VesselStack installs and manages Signal K in a container and can include the VesselTwin plugin. existing: you already run Signal K on this computer or another one and VesselStack does not modify its plugins. native: installed directly on your boat computer.","choice",hint=lambda s:"Signal K was verified at "+str(s.facts.get("signalk",{}).get("url"))+". Existing mode is preselected; change it if this is not the server you want." if s.facts.get("signalk",{}).get("verified") else "No local Signal K server was verified. Choose how to provide one.",
    choices=[("docker","VesselStack runs Signal K for you"),("existing","use a Signal K server you already have"),("native","install Signal K directly on your boat computer")]),
  F("SIGNALK_VESSELTWIN_PRELOAD","Include the VesselTwin for Signal K plugin, switched off.","VesselStack can install this plugin when it sets up Signal K for you. It leaves existing servers unchanged.","bool",advanced=True,hint=lambda s:"Nothing is sent until you pair it and turn sending on. VesselTwin keeps your boat's long-term record. You do not need a VesselTwin account to use VesselStack.",when=lambda s:s.values["SIGNALK_MODE"]!="existing"),
  F("SIGNALK_DATAPATH_AUTOCONFIG","Configure the Signal K data path","Managed Docker/native modes install the pinned signalk-to-influxdb2 plugin, add the CAN provider when SocketCAN is on, and give the plugin its own InfluxDB token (read and write on the raw bucket only). Existing mode is never modified.","bool",advanced=True,when=lambda s:s.values["SIGNALK_MODE"]!="existing"),
  F("SIGNALK_MARINE_BUNDLE","Marine essentials bundle","Managed Docker/native modes only: NMEA 0183 on TCP port 10110 for chartplotter apps, an anchor alarm, an automatic logbook, and the KIP and Freeboard-SK web apps. Off by default; needs internet during install. Existing mode is never modified.","bool",advanced=True,when=lambda s:s.values["SIGNALK_MODE"]!="existing"),
  F("SIGNALK_URL","Address of your Signal K server","For example http://127.0.0.1:3000 (or another computer on the boat network).",required=True,check=URL,when=lambda s:s.values["SIGNALK_MODE"]=="existing"),
  F("SIGNALK_READ_TOKEN","Signal K read token (optional)","A read-only Signal K device token, needed only when Signal K security is on and anonymous reads are off. Usually filled later by sudo vesselstackctl signalk-token request after you approve the request in Signal K. Optional: press Enter to skip. Input is hidden and never printed.","secret",advanced=True,optional=True,check=_re(r"(?=.{1,4096}$)[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+","A Signal K device token: three dot-separated parts."),generate=False),
  F("SIGNALK_VERSION","Signal K version (optional)","Leave empty to follow the release default. A value keeps that Signal K version across updates; it is not tested with this release, and Signal K data may upgrade one way. Back up first. Type - to clear.",advanced=True,optional=True,check=_version("SIGNALK_VERSION"))]},
 {"title":"NMEA 2000 (CAN bus)","intro":"Reads your boat's NMEA 2000 network through a CAN interface (isolated is preferred, safest; a non-isolated one such as the PiCAN-M works with caveats, see docs/BOM.md). Skip this until the hardware is installed and bench-tested; you can enable it later by running the installer again.","fields":[
  F("SOCKETCAN_ENABLE","Enable SocketCAN / NMEA 2000?","An isolated CAN interface is preferred (safest); a non-isolated one such as the PiCAN-M works with caveats (see docs/BOM.md). Needs a powered and terminated backbone and the can0 device present. Leave it off for a first dry run or a desk install.","bool",hint=_can_hint),
  F("VESSELSTACK_CAN_CREATE_VCAN","Home-lab mode: create a virtual CAN interface (vcan0, no real bus)?","For replaying recorded data at a desk. It creates a virtual vcan interface at boot. Answer no on a boat.","bool",when=lambda s:s.values["SOCKETCAN_ENABLE"]=="true",after=_vcan_after),
  F("SOCKETCAN_INTERFACE","CAN interface name","Usually can0 (vcan0 in home-lab mode).",required=True,check=_re(r"[A-Za-z][A-Za-z0-9_.-]{0,14}","Letters, digits, dot, underscore, hyphen; up to 15 characters."),when=lambda s:s.values["SOCKETCAN_ENABLE"]=="true"),
  F("SOCKETCAN_BITRATE","CAN bit rate","NMEA 2000 always uses 250000. Change it only for a non-marine CAN network.",required=True,check=_number(10000,1000000,"Bit rate"),when=lambda s:s.values["SOCKETCAN_ENABLE"]=="true")]},
 {"title":"AIS receiver","intro":"Optional: a USB AIS receiver shows nearby ships.","fields":[
  F("AIS_ENABLE","Do you have a USB AIS receiver to enable?","Needs a connected receiver under /dev/bus/usb. Say no if unsure.","bool"),
  F("AIS_DEVICE","AIS device","USB bus or receiver device path passed to AIS-catcher. The default works for most single receivers.",required=True,check=_re(r"/dev/[A-Za-z0-9_./-]+","A device path such as /dev/bus/usb."),when=lambda s:s.values["AIS_ENABLE"]=="true"),
  F("AIS_IMAGE","AIS-catcher container image (optional)","Leave empty to follow the release default. A value is a full image reference such as ghcr.io/jvde-github/ais-catcher:v0.70 and keeps that version across updates; it is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("AIS_IMAGE")),
  F("AIS_CATCHER_ARGS","AIS-catcher arguments","Command-line options for the decoder; must match the two ports below.",advanced=True,required=True),
  F("AIS_WEB_PORT","AIS web port","Port of the decoder's status page.",advanced=True,required=True,check=PORT),
  F("AIS_TCP_PORT","AIS TCP port","Port Signal K reads decoded AIS from.",advanced=True,required=True,check=PORT)]},
 {"title":"Home Assistant, Boat Chat and Telegram","intro":"Optional connections. None of them is needed to get started.","fields":[
  F("HOMEASSISTANT_BLUETOOTH","Home Assistant Bluetooth","Use the boat computer's Bluetooth adapter for Govee, Victron and other BLE integrations.","choice",choices=[("auto","automatic when host Bluetooth is detected (recommended)"),("true","require host Bluetooth"),("false","disable host Bluetooth access")]),
  F("SIGNALK_BLUETOOTH","Signal K Bluetooth","Use the host adapter for Signal K BLE integrations when Signal K runs in Docker.","choice",advanced=True,choices=[("auto","automatic when host Bluetooth is detected (recommended)"),("true","require host Bluetooth"),("false","disable host Bluetooth access")],when=lambda s:s.values.get("SIGNALK_MODE")=="docker"),
  F("HOMEASSISTANT_BLUETOOTH_RECOVERY","Let Home Assistant reset a stuck Bluetooth adapter itself?","Adds NET_ADMIN and NET_RAW for full adapter management. These permissions also let Home Assistant change the computer's network interfaces, routes and firewall.","bool",advanced=True,when=lambda s:s.values.get("HOMEASSISTANT_BLUETOOTH") in {"auto","true"}),
  F("HOMEASSISTANT_WYZE","Make Wyze available in Home Assistant?","Preloads the pinned Wyze integration during an online install. Connect your account in Home Assistant.","bool",advanced=True),
  F("HOMEASSISTANT_INFLUXDB","Record Home Assistant history in InfluxDB?","Records Home Assistant history in the VesselStack InfluxDB bucket. After the install, run sudo vesselstackctl ha-influx enable: it asks for a Home Assistant admin token once, and a write-only token is stored in Home Assistant. Off by default.","bool",when=lambda s:not({"homeassistant","influxdb"} & set(s.values.get("VESSELSTACK_DISABLED_COMPONENTS","").split(",")))),
  F("HOME_ASSISTANT_URL","Home Assistant address","Where your Home Assistant runs; the default is the one VesselStack installs on your boat computer.",check=URL,optional=True),
  F("HOME_ASSISTANT_TOKEN","Home Assistant access token (optional)","A long-lived access token from your Home Assistant profile, so Boat Chat can read it. Optional: press Enter to skip, you can add it later in Boat Chat Settings. Input is hidden and never printed.","secret",optional=True,check=TOKEN,generate=False),
  F("BOAT_CHAT_PROVIDER","Boat Chat language model","Boat Chat answers questions about your boat's data. local needs no account and sends nothing out. Other providers need an API key, which you add later in Boat Chat Settings.","choice",choices=BOATCHAT_PROVIDERS),
  F("BOAT_CHAT_SHARE_IDENTITY","Share boat identity with hosted AI providers","Set in Boat Chat Settings. This permits MMSI and call sign for hosted models when web search is off. Boat coordinates stay on the boat. Off by default.","bool",advanced=True,when=lambda s:False),
  F("BOAT_CHAT_DAILY_TOKEN_BUDGET","Boat Chat daily token budget","Set in Boat Chat Settings, not here: whole answer-model tokens per boat-local day; 0 or empty = off.",advanced=True,optional=True,check=lambda v: None if re.fullmatch(r"[0-9]{1,10}",v) else "Daily token budget: enter a whole number of tokens (0 = off).",when=lambda s:False),
  F("BOAT_CHAT_AGENT_TOOLS","Boat Chat boat lookups","Set in Boat Chat Settings or the Control Panel, not here: on lets the answer model look up readings, read only. propose also lets it propose a Home Assistant automation, which you approve in the Control Panel. Off by default.","choice",choices=[("off","off (default)"),("read","on, read only"),("propose","propose changes for the owner to approve")],advanced=True,when=lambda s:False),
  F("BOAT_CHAT_AGENT_MAX_STEPS","Most lookup steps in one Boat Chat answer","Set in Boat Chat Settings, not here: 2 to 6.",advanced=True,optional=True,check=lambda v: None if re.fullmatch(r"[2-6]",v) else "Lookup steps: enter a number from 2 to 6.",when=lambda s:False),
  F("TELEGRAM_ENABLE","Run the Telegram bot worker?","Lets you ask Boat Chat questions from Telegram. It also needs a bot token and allowed chat ids in Boat Chat Settings. Say no if unsure.","bool"),
  F("ALERTS_ENABLE","Send boat alerts to Telegram? (opt-in)","Off by default. When on, the boat computer sends Telegram messages for a low battery you set a limit for, stale Signal K data, stack components that stop, restarts and failed backups. It needs the Telegram bot token (Boat Chat Settings) and your chat id. It is a convenience, not a sole alarm system. Say no if unsure.","bool"),
  F("ALERT_TELEGRAM_CHAT_IDS","Telegram chat ids for alerts","Numeric chat ids, comma separated (message the bot, then send /id to Boat Chat's bot or use a bot such as @userinfobot). Alerts are only sent to these chats. Type - to clear.",optional=True,private=True,check=_re(r"-?[0-9]{1,20}(\s*,\s*-?[0-9]{1,20})*","Numeric chat ids separated by commas."),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_BATTERY_LOW_V","Low battery alert voltage (blank = no battery alert)","No limit is assumed. Enter the voltage below which you want a message after 2 minutes: for example 12.0 for a 12 V bank or 24.0 for a 24 V bank (a resting 12 V lead-acid bank is about 12.6 V full, 12.0 V is near empty). Leave blank to turn this alert off. Type - to clear.",optional=True,check=_re(r"[0-9]{1,2}(\.[0-9]{1,2})?","A voltage such as 12.0 or 24.0."),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_HEARTBEAT_URL","External heartbeat URL (optional)","An https address from a service such as healthchecks.io. The boat pings it every minute and pings <address>/fail when a stack component is down or an alert cannot be sent, so you hear about a boat that is off or offline. Treated as a secret. Blank = off. Type - to clear.",kind="secret",optional=True,private=True,check=_re(r"https://[^\s'\"$`\\]+","An https:// address."),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_BILGE_ENTITY","Bilge alert: Home Assistant entity id","Optional. For example binary_sensor.bilge_pump; alerts when it is on. The wizard cannot know your entity ids, so this is normally set later in Control Panel settings. Needs the Home Assistant token. Blank = off. Type - to clear.",optional=True,advanced=True,check=_re(r"[a-z_]+\.[A-Za-z0-9_]+","An entity id such as binary_sensor.bilge_pump."),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_SHORE_POWER_ENTITY","Shore power alert: Home Assistant entity id","Optional. Alerts when it is off or unavailable. Normally set later in Control Panel settings. Needs the Home Assistant token. Blank = off. Type - to clear.",optional=True,advanced=True,check=_re(r"[a-z_]+\.[A-Za-z0-9_]+","An entity id such as binary_sensor.shore_power."),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_REPEAT_MINUTES","Repeat an active alert every (minutes)","How often a still-active alert is sent again. 5 to 10080.",advanced=True,check=_number(5,10080,"Minutes"),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("ALERT_STALE_DATA_MINUTES","Stale Signal K data after (minutes)","Alert when no Signal K data has been logged for this long (only with the managed Signal K data path). 2 to 10080.",advanced=True,check=_number(2,10080,"Minutes"),when=lambda s:s.values.get("ALERTS_ENABLE")=="true"),
  F("TELEMETRY_INDEXER_ENABLE","Refresh current telemetry every five minutes and history every thirty minutes?","Recommended. Turn it off only to save a little CPU.","bool",advanced=True),
  F("NODE_EXPORTER_ENABLE","Enable optional host metrics?","Advanced and disabled by default; exposes only selected private host metrics to Prometheus.","bool",advanced=True),
  F("NODERED_ENABLE","Enable optional Node-RED?","Advanced and disabled by default. Adds a password-protected Node-RED editor pre-wired to MQTT, InfluxDB (read-only) and Home Assistant, plus Dashboard 2.0. The editor can run code on the Pi: keep it on a trusted network. Two passphrases (editor and dashboard) are generated during installation.","bool",advanced=True),
  F("NODERED_PORT","Node-RED port","TCP port of the Node-RED editor.",advanced=True,required=True,check=PORT,when=lambda s:s.values.get("NODERED_ENABLE")=="true"),
  F("NODERED_BIND_ADDRESS","Node-RED listens on","Optional. 127.0.0.1 = only this computer (recommended; use an SSH tunnel or Tailscale); 0.0.0.0 = whole boat network, plain HTTP, password only.",advanced=True,optional=True,check=_ipv4,when=lambda s:s.values.get("NODERED_ENABLE")=="true"),
  # Generated by the installer (kept across runs, never prompted): the sign-in passphrase, its bcrypt hash and the credential secret.
  F("NODERED_ADMIN_PASSWORD","Node-RED sign-in passphrase","Generated during installation; retrieve it from the root-only configuration (see docs/REFERENCE.md, Node-RED).","secret",advanced=True,check=SECRET,generate=True,when=lambda s:False),
  F("NODERED_DASHBOARD_PASSWORD","Node-RED dashboard passphrase","Generated during installation (user crew); retrieve it from the root-only configuration (see docs/REFERENCE.md, Node-RED).","secret",advanced=True,check=SECRET,generate=True,when=lambda s:False),
  F("NODERED_DASHBOARD_PASSWORD_HASH","Node-RED dashboard hash","Generated during installation from the dashboard passphrase.","secret",advanced=True,check=SECRET,generate=True,when=lambda s:False),
  F("NODERED_ADMIN_PASSWORD_HASH","Node-RED sign-in hash","Generated during installation from the passphrase.","secret",advanced=True,check=SECRET,generate=True,when=lambda s:False),
  F("NODERED_CREDENTIAL_SECRET","Node-RED credential secret","Generated during installation; encrypts credentials saved in flows.","secret",advanced=True,check=SECRET,generate=True,when=lambda s:False),
  F("VESSELSTACK_ACCESS_MODE","Sign-in mode","Set by the installer (easy on a new boat) and changed with sudo vesselstackctl access easy or strict.","choice",choices=[("","decided by the installer"),("easy","easy"),("strict","strict")],advanced=True,when=lambda s:False),
  F("AGENT_WRITE_ENABLE","Approved Home Assistant changes","Set with sudo vesselstackctl agent-write enable or disable, not here: they run safety checks. Off by default.","bool",advanced=True,when=lambda s:False),
  F("AGENT_MCP_MODE","Connected AI apps","Set with sudo vesselstackctl agent-mcp enable or disable, not here: they run safety checks. Off by default.","choice",choices=[("off","off (default)"),("read","on, read only"),("propose","propose changes for the owner to approve")],advanced=True,when=lambda s:False),
  F("AGENT_WRITE_LIMITED_LOADS","Heater approvals (no longer used)","No longer used. Heaters are allowed one at a time in the Control Panel, under Connect your AI, Changes, Allowed heaters.","choice",choices=[("off","off (default)"),("on","on")],advanced=True,when=lambda s:False),
  F("DISPLAYS_ENABLE","Run the instrument displays bridge?","Publishes the instruments configured in displays.json to MQTT for ESP32 displays (preview). Say no if you have no display. The displays themselves are managed with vesselstackctl display.","bool",advanced=True),
  F("DISPLAYS_BRIDGE_MQTT_USERNAME","Displays bridge MQTT user name","MQTT account the displays bridge uses; it must differ from the Home Assistant MQTT user name. Its password is generated during installation.",advanced=True,required=True,check=NAME,when=lambda s:s.values["DISPLAYS_ENABLE"]=="true"),
  F("DISPLAYS_SIGNALK_TOKEN","Signal K access token for the displays bridge (optional)","Only needed when your Signal K server requires a token to read data. Optional: press Enter to skip. Input is hidden and never printed.","secret",advanced=True,optional=True,check=TOKEN,generate=False,when=lambda s:s.values["DISPLAYS_ENABLE"]=="true"),
  F("DISPLAYS_HA_TOKEN","Home Assistant access token for the displays bridge (optional)","Only needed to show Home Assistant items (the ha section of displays.json) on a display. Use a long-lived access token of a dedicated Home Assistant user. A leaked token can operate every device in your Home Assistant; a non-admin user only prevents configuration changes. Keep it on the Pi, never reuse it, and revoke it in Home Assistant (Profile -> Security) if it leaks. Optional: press Enter to skip. Input is hidden and never printed.","secret",advanced=True,optional=True,check=TOKEN,generate=False,when=lambda s:s.values["DISPLAYS_ENABLE"]=="true"),
  F("BOAT_CHAT_HOST","Boat Chat listens on","IP address Boat Chat binds to. 0.0.0.0 = every network (needs its access token); 127.0.0.1 = this device only.",advanced=True,required=True,check=_any_ip),
  F("BOAT_CHAT_PORT","Boat Chat port","TCP port of Boat Chat.",advanced=True,required=True,check=PORT),
  _secret("BOAT_CHAT_ACCESS_TOKEN","Boat Chat access token","Needed to open Boat Chat from another device."),
  _secret("BOAT_CHAT_SETTINGS_TOKEN","Boat Chat settings token","Protects the Boat Chat settings page.")]},
 {"title":"Sign-in passphrases","intro":"A Control Panel passphrase is required when devices on your boat network can open the Control Panel. Otherwise it is optional. A passphrase is easier to type than the long access tokens, and with it other devices can be remembered.","fields":[
  F("CONTROL_PANEL_PASSPHRASE_HASH","Control Panel passphrase","Use at least 12 characters. Enter the passphrase twice. The setup wizard never saves the text of your passphrase. You can change it later with sudo vesselstackctl passphrase set panel. Type - to clear it if access is limited to this computer.","secret",optional=True,passphrase=("PANEL_PASSPHRASE",),confirm=True,when=lambda s: not s.initial_network_enabled),
  F("BOAT_CHAT_PASSPHRASE_HASH","Boat Chat crew passphrase (optional)","At least 8 characters and different from the Control Panel one. Hashed here; only the hash is saved. Later: sudo vesselstackctl passphrase set chat. Type - to clear.","secret",optional=True,passphrase=("CHAT_PASSPHRASE",),confirm=True)]},
 {"title":"Network protection (firewall)","intro":"Optionally block administration ports on an untrusted network such as marina Wi-Fi.","fields":[
  F("VESSELSTACK_FIREWALL_ENABLE","Enable the VesselStack firewall rules?","Blocks administration ports on the untrusted interface. Turn it on only after confirming the interface name and that you have another way in (for example Ethernet or a VPN).","bool",hint=_fw_hint),
  F("VESSELSTACK_UNTRUSTED_INTERFACE","Untrusted network interface","The interface to protect, usually the Wi-Fi adapter.",required=True,check=_re(r"[A-Za-z][A-Za-z0-9_.-]{0,14}","Letters, digits, dot, underscore, hyphen; up to 15 characters."),when=lambda s:s.values["VESSELSTACK_FIREWALL_ENABLE"]=="true"),
  F("VESSELSTACK_FIREWALL_STRICT","Strict mode (drop everything except the allow list)?","Strict mode only lets the ports below through on the untrusted interface. Say no unless you know you need it.","bool",when=lambda s:s.values["VESSELSTACK_FIREWALL_ENABLE"]=="true"),
  F("VESSELSTACK_FIREWALL_ALLOW_TCP","TCP ports to keep open","Comma-separated ports or ranges, for example 22 or 22,5000:5100. Keep 22 so you can still log in over SSH. Type - for none.",optional=True,when=lambda s:s.values["VESSELSTACK_FIREWALL_ENABLE"]=="true"),
  F("VESSELSTACK_FIREWALL_ALLOW_UDP","UDP ports to keep open","Comma-separated ports or ranges. Usually none. Type - for none.",optional=True,when=lambda s:s.values["VESSELSTACK_FIREWALL_ENABLE"]=="true")]},
 {"title":"Component versions","intro":"Advanced and optional. Each container follows the version this release was tested with unless you set a different one here. A version you set is kept across updates and is not tested with this release; components that hold data (Home Assistant, InfluxDB, Grafana, Node-RED, Mosquitto, Signal K) may upgrade it one way, so make a backup first. Leave these empty if unsure.","fields":[
  F("NODERED_VERSION","Node-RED version (optional)","Leave empty to follow the release default. A value such as 5.0.10-debian keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("NODERED_VERSION")),
  F("HOMEASSISTANT_VERSION","Home Assistant version (optional)","Leave empty to follow the release default. A value such as 2026.7.0 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("HOMEASSISTANT_VERSION")),
  F("INFLUXDB_VERSION","InfluxDB version (optional)","Leave empty to follow the release default. A value such as 2.9.2 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("INFLUXDB_VERSION")),
  F("GRAFANA_VERSION","Grafana version (optional)","Leave empty to follow the release default. A value such as 13.0.2 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("GRAFANA_VERSION")),
  F("PROMETHEUS_VERSION","Prometheus version (optional)","Leave empty to follow the release default. A value such as v2.55.1 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("PROMETHEUS_VERSION")),
  F("NODE_EXPORTER_VERSION","Node exporter version (optional)","Leave empty to follow the release default. A value such as v1.10.3 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("NODE_EXPORTER_VERSION")),
  F("MOSQUITTO_VERSION","Mosquitto version (optional)","Leave empty to follow the release default. A value such as 2.1.3-alpine keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("MOSQUITTO_VERSION")),
  F("HOMEPAGE_VERSION","Homepage version (optional)","Leave empty to follow the release default. A value such as v2.7.1 keeps that version across updates and is not tested with this release. Type - to clear.",advanced=True,optional=True,check=_version("HOMEPAGE_VERSION"))]},
 {"title":"Data retention","intro":"How long InfluxDB keeps the full-detail (raw) readings. One-minute averages are kept much longer.","fields":[
  F("INFLUXDB_RAW_RETENTION","Keep raw data for","Enter a duration such as 30d, 8w or 720h, 0 to keep it forever, or press Enter for the installer default: 30d on a new install and no change to an existing database. Raw data is large: 30 days suits a small SSD.",optional=True)]},
 {"title":"Unattended operation","intro":"How the boat computer looks after itself while you are away. All optional; the defaults are safe.","fields":[
  F("VESSELSTACK_WATCHDOG","Hardware watchdog (reboot if the system hangs)","auto enables it only on a Raspberry Pi that has /dev/watchdog. true enables it on any computer that has /dev/watchdog; false removes the VesselStack drop-in.","choice",advanced=True,choices=[("auto","enable on a Raspberry Pi with a watchdog device (recommended)"),("true","enable on any computer with a watchdog device"),("false","never configure it")]),
  F("VESSELSTACK_RESTORE_AT_BOOT","After a power loss during a restore","rollback (default) puts the previous folders back automatically at the next boot. hold only records what it found and leaves the decision to you.","choice",advanced=True,choices=[("rollback","roll back an interrupted restore automatically (recommended)"),("hold","do nothing; decide by hand")]),
  F("VESSELSTACK_RESTORE_TIMEOUT","Restore time limit (seconds)","Whole seconds a restore may take from stopping the stack to starting the restored one; past it the restore rolls back. 0 turns the limit off; otherwise 600 to 86400. Default 2700 (45 minutes).",advanced=True,when=lambda s:False,check=lambda v: None if not v or v.strip()=="0" else _number(600,86400,"Seconds")(v)),
  F("VESSELSTACK_JOURNAL_MAX_USE","Maximum disk used by the system journal","Caps persistent journal logs, for example 200M or 1G. off leaves the system journal settings alone. Only applies when the journal is stored on disk.",advanced=True,required=True,check=_re(r"(?:[1-9][0-9]*[KMG]|off)","A size such as 200M or 1G, or off.")),
  F("VESSELSTACK_BACKUP_SCHEDULE","Scheduled backups","off (default), daily or weekly. WARNING: a backup stops the whole stack while it runs, so the boat has no dashboards or logging for that time. weekly is a sensible choice once a backup drive is permanently connected.","choice",advanced=True,choices=[("off","no scheduled backups (default)"),("weekly","weekly, Sunday"),("daily","every day")]),
  F("VESSELSTACK_BACKUP_TIME","Backup time","Local 24-hour time for a scheduled backup. The timer adds up to 15 minutes of random delay.",advanced=True,required=True,check=lambda v: None if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",v) else "Backup time: enter a local time such as 03:30.",when=lambda s:s.values["VESSELSTACK_BACKUP_SCHEDULE"]!="off"),
  F("VESSELSTACK_BACKUP_KEEP","Backups to keep of each kind","Keep 1–365 backups of each kind: scheduled, manual and before-update (the default is 2). Older ones of the same kind made by this computer are permanently deleted after a verified new one.",advanced=True,required=True,check=lambda v: None if re.fullmatch(r"[1-9][0-9]{0,2}",v) and int(v)<=365 else "Backups to keep: enter a whole number from 1 to 365 (no leading zero)."),
  F("REMOTE_ACCESS","Remote access over Tailscale (optional)","off (default) or tailscale. This only records your choice: the installer never installs Tailscale and opens no inbound ports. After installation run 'sudo vesselstackctl remote enable' (needs internet, and a free Tailscale account) to join your tailnet.","choice",advanced=True,choices=[("off","no remote access (default)"),("tailscale","use Tailscale; finish with: sudo vesselstackctl remote enable")]),
  F("REMOTE_PANEL_SERVE","Publish the Control Panel on your tailnet?","With Tailscale remote access, publish the Control Panel (which stays bound to this device) to your tailnet only, at https://<boat-name>.<tailnet>.ts.net:8780.","bool",advanced=True,when=lambda s:s.values.get("REMOTE_ACCESS")=="tailscale"),
  F("SECURE_APP_ACCESS","Secure app access","Open apps from your phone on the boat’s Wi-Fi. Set a Control Panel passphrase and scan the setup code after installation. This makes direct dashboard links private. Clients using port 3000 on this computer will need a new connection. External Signal K servers stay unchanged.","bool",advanced=True),
  F("SECURE_APP_PREFIX","Secure gateway name (optional)","Stable short name used for .local addresses. Leave blank to derive one from this installation.",advanced=True,optional=True,check=_re(r"[a-z][a-z0-9-]{2,29}","Use 3-30 lowercase letters, numbers and hyphens."),when=lambda s:s.values.get("SECURE_APP_ACCESS")=="true"),
  F("SECURE_APP_BIND","Secure gateway LAN IPv4 (optional)","Leave blank if the computer has only one private network address. Otherwise enter the boat network address.",advanced=True,optional=True,check=_ipv4,when=lambda s:s.values.get("SECURE_APP_ACCESS")=="true"),
  F("VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK","Allow scheduled backups onto the system disk?","Normally scheduled backups need a mounted external drive. Say yes only if the backup folder is on the system disk on purpose (it will not survive a card or SSD failure).","bool",advanced=True,when=lambda s:s.values["VESSELSTACK_BACKUP_SCHEDULE"]!="off"),
  F("VESSELSTACK_BACKUP_ALLOW_UNMOUNTED","Backups when the backup drive is not mounted","Empty (default): an update asks what to do. true allows backing up to the system disk without asking; false turns off the system-disk and no-backup choices.",advanced=True,check=lambda v: None if v in ("","true","false") else "Enter true, false or leave it empty."),
  F("VESSELSTACK_DISK_WARN_PERCENT","Disk use warning (percent)","vesselstackctl doctor warns when the data disk is fuller than this. 1 to 100; default 80.",advanced=True,check=lambda v: None if not v else _number(1,100,"Percent")(v))]},
 {"title":"Who can reach what","intro":"Which devices on your network can open the dashboards. By default, your boat network can reach the dashboards. The databases stay on your boat computer. You can change this later with sudo vesselstackctl lan.","fields":[
  F("LAN_ACCESS","Who should be able to reach the dashboards?","local: only this boat computer (reach everything through an SSH tunnel). dashboards (recommended): Grafana, Homepage, Boat Chat, Home Assistant and Signal K on your boat network, while InfluxDB, Prometheus and MQTT stay on this boat computer. all: also InfluxDB, Prometheus (it has no login) and MQTT on the network; turn the firewall on if you choose this. The Control Panel has a separate access choice.","choice",
    choices=[("local","your boat computer only (SSH tunnel for remote access)"),("dashboards","dashboards on the boat network (recommended)"),("all","dashboards plus MQTT, InfluxDB, Prometheus on the network")],hint=_lan_hint),
  F("VESSELSTACK_WEB_BIND_ADDRESS","Dashboards (Grafana, Homepage) listen on","0.0.0.0 shares them with every device on the boat network (default). 127.0.0.1 keeps them on this boat computer only. (Set by the question above.)",advanced=True,required=True,check=_ipv4),
  F("VESSELSTACK_DATA_BIND_ADDRESS","Databases (InfluxDB, Prometheus, MQTT) listen on","127.0.0.1 keeps them private to your boat computer (default and recommended). Change it only to a trusted LAN or VPN address. (Set by the question above.)",advanced=True,required=True,check=_ipv4),
  F("MQTT_BIND_ADDRESS","MQTT listens on","Empty: the same address as the databases above. Set this device's LAN address (or 0.0.0.0) so ESPHome displays can reach MQTT without opening InfluxDB and Prometheus.",advanced=True,check=lambda v: None if not v else _ipv4(v)),
  F("MQTT_TLS_ENABLE","Also offer MQTT over TLS?","Adds an encrypted MQTT listener with a certificate from a CA created on your boat computer (config/mqtt-ca/ca.crt). Same accounts and ACL as plain MQTT. Off by default.","bool",advanced=True),
  F("MQTT_TLS_PORT","MQTT over TLS port","TCP port of the encrypted MQTT listener.",advanced=True,required=True,check=PORT,when=lambda s:s.values.get("MQTT_TLS_ENABLE")=="true"),
  F("MQTT_TLS_BIND_ADDRESS","MQTT over TLS listens on","Empty: the same address as MQTT.",advanced=True,check=lambda v: None if not v else _ipv4(v),when=lambda s:s.values.get("MQTT_TLS_ENABLE")=="true"),
  F("MQTT_TLS_EXTRA_NAMES","Extra certificate names","Comma-separated host names or IP addresses clients use to reach your boat computer, beyond its host name, .local name and LAN addresses.",advanced=True,when=lambda s:s.values.get("MQTT_TLS_ENABLE")=="true"),
  F("HOMEASSISTANT_BIND_ADDRESS","Home Assistant listens on","0.0.0.0 shares it with every device on the boat network (default). 127.0.0.1 keeps it on this boat computer only; the installer then manages a delimited http block in Home Assistant's configuration.yaml (see docs/NETWORK.md). (Set by the question above. Signal K has no such setting.)",advanced=True,required=True,check=_ipv4),
  F("CONTROL_PANEL_HOST","Who can open the Control Panel?","Devices on your boat network can open it with your boat code (plain HTTP, not encrypted). Choose this computer only if you do not trust every network it connects to. You can also enter a specific IP address. Your firewall rules still apply.","choice",choices=[("127.0.0.1","This computer only"),("0.0.0.0","Devices on your boat network")],required=True,check=_any_ip),
  F("CONTROL_PANEL_PORT","Control Panel port","TCP port of the Control Panel.",advanced=True,required=True,check=PORT),
  F("GRAFANA_PORT","Grafana port","TCP port of Grafana.",advanced=True,required=True,check=PORT),
  F("HOMEPAGE_PORT","Homepage port","TCP port of the Homepage (HTTP).",advanced=True,required=True,check=PORT),
  F("HOMEPAGE_THEME","Homepage appearance","Choose the VesselStack palette.","choice",advanced=True,choices=[("dark","VesselStack dark"),("light","VesselStack light")]),
  F("HOMEPAGE_COLUMNS","Homepage tiles per row","Applies on wide screens.","choice",advanced=True,choices=[("compact","two"),("standard","three"),("wide","four")]),
  F("HOMEPAGE_HEADING","Homepage heading","Choose what appears next to the VesselStack logo.","choice",advanced=True,choices=[("boat","boat name"),("brand","VesselStack")]),
  F("HOMEPAGE_CLOCK","Homepage clock","Choose how time appears in the header.","choice",advanced=True,choices=[("24h","24-hour"),("12h","12-hour"),("hidden","hidden")]),
  F("HOMEPAGE_ALLOWED_HOSTS_EXTRA","Extra Homepage host names","Optional comma-separated host names (HOST or HOST:PORT) the Homepage should also answer to, for example a reverse proxy name. This boat computer's names and addresses are added automatically.",advanced=True,check=_host_list),
  F("HOMEPAGE_ALLOWED_HOSTS","Homepage allowed hosts","Generated at every start; not edited by hand.",advanced=True,when=lambda s:False),
  F("PROMETHEUS_PORT","Prometheus port","TCP port of Prometheus.",advanced=True,required=True,check=PORT),
  F("PROMETHEUS_RETENTION","Prometheus retention","How long Prometheus keeps metrics, for example 30d, 8w or 720h.",advanced=True,required=True),
  F("MQTT_PORT","MQTT port","TCP port of the MQTT broker.",advanced=True,required=True,check=PORT),
  F("MQTT_USERNAME","MQTT user name","User name Home Assistant uses on the MQTT broker.",advanced=True,required=True,check=NAME),
  _secret("MQTT_PASSWORD","MQTT password","The MQTT broker password.")]},
 {"title":"Time-series database","intro":"InfluxDB stores the history. The defaults are fine for nearly everyone.","fields":[
  F("INFLUXDB_URL","InfluxDB address","How other services reach InfluxDB.",advanced=True,required=True,check=URL),
  F("INFLUXDB_PORT","InfluxDB port","TCP port of InfluxDB.",advanced=True,required=True,check=PORT),
  F("INFLUXDB_CONTAINER_NAME","InfluxDB container name","Name of the InfluxDB container.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_ORG","InfluxDB organisation","InfluxDB organisation name.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_USERNAME","InfluxDB administrator","InfluxDB administrator user name.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_RAW_BUCKET","Raw data bucket","Bucket for full-detail readings.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_HISTORY_BUCKET","One-minute history bucket","Bucket for one-minute averages.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_HOME_ASSISTANT_BUCKET","Home Assistant bucket","Bucket for Home Assistant data.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_AIS_BUCKET","AIS bucket","Bucket for AIS data.",advanced=True,required=True,check=NAME),
  F("INFLUXDB_READY_TIMEOUT","Seconds to wait for InfluxDB to start","How long the installer waits for InfluxDB to report healthy. 1 to 3600; default 120.",advanced=True,check=lambda v: None if not v else _number(1,3600,"Timeout")(v)),
  F("INFLUXDB_READ_TOKEN","InfluxDB read-only token","Created by the installer for Grafana, Boat Chat and the alerts; not edited by hand.",advanced=True,when=lambda s:False),
  _secret("INFLUXDB_PASSWORD","InfluxDB administrator password","The InfluxDB administrator password."),
  _secret("INFLUXDB_TOKEN","InfluxDB API token","The token services use to read and write InfluxDB."),
  _secret("GRAFANA_ADMIN_PASSWORD","Grafana administrator password","The password of the Grafana admin account.")]},
]
FIELDS=[f for section in SECTIONS for f in section["fields"] if not f["key"].startswith("@")]
FIELD_INDEX={f["key"]:f for f in FIELDS}
INTERACTIVE_ONLY_KEYS=set()  # every DEFAULTS key has a prompt; tests assert this

class Session:
    """Everything a prompt needs: the settings so far, the yes/no gates, the console and system facts."""
    def __init__(self,console,values,facts):
        self.console=console; self.values=values; self.facts=facts; self.flags={}
        # Preserve the access state at the start of an interactive run. The
        # installer moves the panel hash into its sign-in store, so a rerun can
        # legitimately have a network host without a hash in this env file.
        self.initial_network_enabled=panel_passphrase_required(values)
        self.typed_boat_code=False

class Console:
    def __init__(self,read_line,read_secret,write,quiet=None):
        self.read_line=read_line; self.read_secret=read_secret; self.write=write; self.quiet=quiet
    def say(self,text=""): self.write(text+"\n")
    def ask(self,prompt,secret=False):
        if secret and self.quiet:
            # Echo goes off BEFORE the prompt is shown, so even typed-ahead or pasted text is never displayed.
            with self.quiet():
                self.write(prompt); line=self.read_secret()
        else:
            self.write(prompt); line=(self.read_secret if secret else self.read_line)()
        if line is None: raise Aborted()
        return line.strip()

class FdInput:
    """Reads answers one byte at a time from a file descriptor.

    Unbuffered on purpose: the bootstrap hands over the SAME descriptor (/dev/tty or the
    scripted-answers file) that it keeps reading its own questions from afterwards, so a
    buffered reader would swallow the answers meant for the next question."""
    def __init__(self,fd,write): self.fd=fd; self.write=write; self.tty=os.isatty(fd)
    def line(self):
        data=bytearray()
        while True:
            try: byte=os.read(self.fd,1)
            except InterruptedError: continue
            if not byte:
                if not data: return None
                break
            if byte==b"\n": break
            data+=byte
        if not self.tty: self.write("\n")  # keep scripted transcripts readable; nothing typed is repeated
        return data.decode("utf-8","replace").rstrip("\r")
    def secret(self): return self.line()
    @contextlib.contextmanager
    def quiet(self):
        """Terminal echo off for the duration (restored even on Ctrl-C); a no-op when the input is not a terminal."""
        if not self.tty:
            yield; return
        import termios
        saved=termios.tcgetattr(self.fd); hidden=termios.tcgetattr(self.fd); hidden[3]&=~termios.ECHO
        try:
            termios.tcsetattr(self.fd,termios.TCSADRAIN,hidden)
            yield
        finally:
            termios.tcsetattr(self.fd,termios.TCSADRAIN,saved); self.write("\n")

def detect_timezone():
    pattern=re.compile(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}")
    candidates=[]
    try: candidates.append(TIMEZONE_FILE.read_text().strip())
    except OSError: pass
    try:
        target=os.path.realpath(LOCALTIME_LINK)
        if "/zoneinfo/" in target: candidates.append(target.split("/zoneinfo/",1)[1])
    except OSError: pass
    for name in candidates:
        if name and pattern.fullmatch(name): return name
    return "UTC"

def detect_facts(*, probe=True):
    """System facts that inform defaults and hints (never a reason to enable hardware)."""
    facts=system_report(probe=probe); facts["timezone"]=detect_timezone()
    facts["wifi"]=next((n for n in facts["interfaces"] if n.startswith(("wl",))),"")
    return facts

def initial_values(facts):
    values=DEFAULTS.copy(); values["BOAT_TIMEZONE"]=facts.get("timezone") or "UTC"
    if facts.get("wifi") and "wlan0" not in facts.get("interfaces",[]): values["VESSELSTACK_UNTRUSTED_INTERFACE"]=facts["wifi"]
    detected=facts.get("signalk")
    if isinstance(detected,dict) and detected.get("verified") and detected.get("url"):
        values["SIGNALK_MODE"]="existing"
        values["SIGNALK_URL"]=detected["url"]
    return values

def normalize(field,raw,values, *, interactive_units=None):
    """Turn typed text into a value for this field. Returns (value, None) or (None, message). Never echoes the input."""
    key=field["key"]; kind=field["kind"]; raw=raw.strip()
    if kind=="bool":
        value=YES_NO.get(raw.lower())
        if value is None: return None,"Please answer y or n."
    elif kind=="choice":
        names=[name for name,_ in field["choices"]]
        if raw.isdigit() and 1<=int(raw)<=len(names): value=names[int(raw)-1]
        elif raw.lower() in names: value=raw.lower()
        elif key == "CONTROL_PANEL_HOST": value=raw
        else: return None,"Choose a number from 1 to "+str(len(names))+" or one of: "+", ".join(names)+"."
    elif field.get("passphrase"):
        if raw=="": return None,"This setting cannot be empty."
        try: value=hash_signin(field["passphrase"][0],raw,values)
        except ValueError as exc: return None,str(exc)
        try: validate({**values,key:value})
        except ValueError as exc: return None,str(exc)
        return value,None
    else:
        value=raw
        if kind=="secret" and field.get("generate") and raw.lower()=="generate": value="GENERATE"
        elif key=="INFLUXDB_RAW_RETENTION" and raw.lower()=="default": value=""
    # CONTROL_PANEL_HOST is a friendly two-choice prompt, but retain existing
    # valid custom IPs when upgrading older configurations or using --set.
    if interactive_units and key in DIMENSION_KEYS and value != "GENERATE":
        try:
            value = _dimension_to_metres(value, interactive_units)
        except ValueError as exc:
            return None, str(exc)
    custom_choice = kind == "choice" and key == "CONTROL_PANEL_HOST"
    if kind in ("bool","choice") and not custom_choice or value=="GENERATE" and field.get("generate"): pass
    elif value=="":
        if field["required"]: return None,"This setting cannot be empty."
    else:
        if not ALLOWED.fullmatch(value): return None,"Use only letters, digits, spaces and . , : / @ + ( ) - _"
        if key.startswith("VESSELSTACK_FIREWALL_ALLOW_") and not re.fullmatch(r"[0-9]{1,5}(:[0-9]{1,5})?(,[0-9]{1,5}(:[0-9]{1,5})?)*",value): return None,"Ports separated by commas, ranges as LOW:HIGH, for example 22,5000:5100."
        if key=="INFLUXDB_RAW_RETENTION" and not re.fullmatch(r"0|[1-9][0-9]{0,4}[hdw]",value): return None,"Use 0 (forever) or a duration such as 720h, 30d or 8w."
        if key=="PROMETHEUS_RETENTION" and not re.fullmatch(r"[1-9][0-9]{0,4}[hdw]",value): return None,"Use a duration such as 720h, 30d or 8w."
        check=field.get("check")
        if check:
            message=check(value)
            if message: return None,message
    if key=="LAN_ACCESS": return value,None
    try: validate({**values,key:value})
    except ValueError as exc: return None,str(exc)
    return value,None

def apply_settings(values,pairs):
    """Apply KEY=VALUE pairs (the --set option) with the same rules as the prompts."""
    for pair in pairs:
        key,separator,raw=pair.partition("=")
        if not separator: raise ValueError(f"--set needs KEY=VALUE (got {key!r} without a value)")
        if key in HASH_KEYS:
            if not raw or auth_module().valid_hash(raw): values[key]=raw; continue
            raise ValueError(f"{key}: give a hash made by this wizard, never a passphrase")
        field=FIELD_INDEX.get(key)
        if field is None: raise ValueError(f"Unknown setting {key}: see vesselstack.example.env for the settings VesselStack knows")
        value,message=normalize(field,raw,values)
        if message: raise ValueError(f"{key}: {message}")
        if key=="LAN_ACCESS": apply_lan_preset(values,value); continue
        values[key]=value
        if field.get("after"): field["after"](Session(None,values,{}))
    return values

def describe(field,value, units=None):
    """How a value is shown on screen: secrets never are."""
    if field["kind"]=="secret":
        if value=="GENERATE": return "generated during installation"
        return "set (hidden)" if value else "not set"
    if field.get("private"): return "set (hidden)" if value else "none"
    if field["key"] in DIMENSION_KEYS and units and value:
        return _dimension_from_metres(value, units) + (" m" if units == "metric" else " ft")
    if field["key"]=="CONTROL_PANEL_HOST": return dict(field["choices"]).get(value,value)
    if field["kind"]=="choice": return value
    if field["kind"]=="bool": return "yes" if value=="true" else "no"
    if field["key"]=="INFLUXDB_RAW_RETENTION" and not value: return "installer default (30d on a new install)"
    return value if value else "none"

def prompt_text(field,value, units=None):
    shown=describe(field,value,units)
    if field["kind"]=="bool": return "  "+field["label"]+(" [Y/n]: " if value=="true" else " [y/N]: ")
    if field["kind"]=="choice": return f"  {field['label']} - choose 1-{len(field['choices'])} [{shown}]: "
    return f"  {field['label']} [{shown}]: "

def show_help(console,field):
    console.say("    "+field["help"])
    if field["kind"]=="choice":
        for number,(name,text) in enumerate(field["choices"],1): console.say(f"      {number}) {name:<18} {text}")
    elif field["kind"]=="bool": console.say("    Answer y or n; Enter keeps the answer in the brackets.")
    elif field.get("passphrase") and field["required"]: console.say("    Enter a passphrase or type b to change who can open the Control Panel.")
    elif field["optional"] or field["kind"]=="secret" and not field.get("generate"): console.say("    Enter keeps the value in the brackets; type - to clear it.")
    else: console.say("    Enter keeps the value in the brackets.")
    console.say("    b = previous question")

def ask_gate(session,field):
    console=session.console; current="true" if field["default"](session) else "false"
    gate={"key":field["key"],"label":field["label"],"kind":"bool","help":field["help"],"optional":False,"required":False}
    while True:
        raw=console.ask(prompt_text(gate,current))
        if raw=="?": show_help(console,gate); continue
        if raw.lower()=="b": return BACK
        value=current if raw=="" else YES_NO.get(raw.lower())
        if value is None: console.say("    Please answer y or n."); continue
        session.flags[field["key"]]=value=="true"; return None

def ask_field(session,field):
    """Prompt until the answer is valid. Returns None when the value was set, BACK to go back."""
    console=session.console
    if field["kind"]=="gate": return ask_gate(session,field)
    if field["key"]=="CONTROL_PANEL_PASSPHRASE_HASH" and easy_signin(session.values):
        field={**field,"label":"Boat code (Enter: one is made for you and shown during installation)",
               "help":"One code that opens the Control Panel and Boat Chat. At least 6 characters, or 8 if it is only digits. Devices stay signed in. Change it later with sudo vesselstackctl passphrase set boat. Type - to clear."}
    units = session.values.get("BOAT_UNITS", DEFAULTS["BOAT_UNITS"])
    prompt_field = _dimension_field(field, units)
    hint=prompt_field.get("hint")
    if hint:
        text=hint(session)
        if text: console.say("    "+text)
    if field["kind"]=="choice":
        for number,(name,text) in enumerate(field["choices"],1):
            console.say(f"    {number}) {text}" if prompt_field["key"]=="CONTROL_PANEL_HOST" else f"    {number}) {name:<18} {text}")
    current=lan_preset_of(session.values) if field["key"]=="LAN_ACCESS" else session.values[field["key"]]

    def network_panel_followup():
        if field["key"] not in ("CONTROL_PANEL_HOST","SECURE_APP_ACCESS") or not panel_passphrase_required(session.values): return None
        if session.values.get("SECURE_APP_ACCESS")=="true":
            session.values["CONTROL_PANEL_HOST"]="127.0.0.1"
            apply_lan_preset(session.values,"local")
            console.say("    After installation, scan the setup code on your private boat Wi-Fi.")
        else: console.say("    Your passphrase travels unencrypted on the boat network. Use this option only on a network you trust. Keep your access token private. Your firewall may still block access.")
        if session.initial_network_enabled: return None
        # A short boat code typed earlier in this run does not meet the passphrase rule Secure app access needs.
        if session.typed_boat_code: session.values["CONTROL_PANEL_PASSPHRASE_HASH"]=""; session.typed_boat_code=False
        if session.values.get("CONTROL_PANEL_PASSPHRASE_HASH"): return None
        required=dict(FIELD_INDEX["CONTROL_PANEL_PASSPHRASE_HASH"])
        required["optional"]=False
        required["required"]=True
        required["label"]="Control Panel passphrase (required, at least 12 characters)"
        return ask_field(session,required)

    while True:
        raw=console.ask(prompt_text(prompt_field,current,units),secret=field["kind"]=="secret")
        if raw=="?": show_help(console,prompt_field); continue
        if raw.lower()=="b": return BACK
        if raw=="":
            if field.get("passphrase") and field["required"] and not current:
                console.say("    This setting cannot be empty. Type ? for help.")
                continue
            if network_panel_followup() is BACK: continue
            return None  # Enter keeps the value shown in the brackets
        if raw=="-":
            if field["key"]=="CONTROL_PANEL_PASSPHRASE_HASH" and panel_passphrase_required(session.values):
                console.say("    A Control Panel passphrase is required when devices on your boat network can open the Control Panel.")
                continue
            if field["optional"]: session.values[field["key"]]=""; return None
            console.say("    This setting cannot be cleared. Press Enter to keep it, or type ? for help."); continue
        value,message=normalize(field,raw,session.values,interactive_units=units)
        if message: console.say("    "+message+" (type ? for help)"); continue
        if field.get("confirm") and console.ask("  Repeat it: ",secret=True)!=raw:
            console.say("    The two entries differ; nothing was changed. Try again."); continue
        if field["key"]=="LAN_ACCESS":
            apply_lan_preset(session.values,value)
            for note in lan_notes(session.values): console.say("    NOTE: "+note)
            return None
        session.values[field["key"]]=value
        if field["key"]=="CONTROL_PANEL_PASSPHRASE_HASH": session.typed_boat_code=easy_signin(session.values)
        if field.get("after"): field["after"](session)
        if network_panel_followup() is BACK:
            session.values[field["key"]]=current
            continue
        return None

def walk(session,fields):
    """Ask the visible fields in order; b goes back to the previous question."""
    history=[]; index=0
    while index<len(fields):
        field=fields[index]; when=field.get("when")
        if when and not when(session): index+=1; continue
        if ask_field(session,field) is BACK:
            if history: index=history.pop()
            else: session.console.say("    That is the first question here.")
            continue
        history.append(index); index+=1

def section_fields(section,advanced):
    return [f for f in section["fields"] if f["advanced"]==advanced or f["kind"]=="gate" and not advanced]

def run_section(session,number,advanced=False):
    section=SECTIONS[number]
    session.console.say(); session.console.say(f"[{number+1}/{len(SECTIONS)}] {section['title']}" + (" - advanced" if advanced else ""))
    if not advanced: session.console.say("  "+section["intro"])
    walk(session,section_fields(section,advanced))

def review(session):
    c=session.console
    c.say(); c.say("Review (secrets are never shown):")
    c.say('  VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.')
    for number,section in enumerate(SECTIONS):
        lines=[]
        for f in section["fields"]:
            if f["kind"]=="gate": continue
            when=f.get("when")
            lan=f["key"]=="LAN_ACCESS"
            value=lan_preset_of(session.values) if lan else session.values[f["key"]]
            default=LAN_DEFAULT if lan else DEFAULTS[f["key"]]
            if when and not when(session) and value==default: continue
            if f["advanced"] and value==default: continue
            shown_field = _dimension_field(f, session.values.get("BOAT_UNITS", DEFAULTS["BOAT_UNITS"]))
            lines.append(f"      {shown_field['label']:<52} {describe(f,value,session.values.get('BOAT_UNITS', DEFAULTS['BOAT_UNITS']))}")
        c.say(f"  {number+1}. {section['title']}")
        for line in lines or ["      (all defaults)"]: c.say(line)
    c.say("  (Advanced settings you did not change are not listed; they keep their defaults.)")
    for note in lan_notes(session.values): c.say("  NOTE: "+note)

def run_cli(console,values,facts):
    """Walk through every section, then review. Returns the final values, or None if the user quits."""
    session=Session(console,values,facts)
    console.say("VesselStack setup wizard. Press Enter to accept the answer in [brackets]. ? explains a question, b goes back one question.")
    console.say("Your settings stay on your Raspberry Pi. The setup wizard hides your passwords and access tokens.")
    console.say(f"Your boat computer: {facts.get('architecture','?')}, {facts.get('memory_gib','?')} GiB RAM, Docker {'ready' if facts.get('docker') and facts.get('compose') else 'not ready yet'}; "
                f"CAN: {'can0 found' if facts.get('can0') else 'no can0 yet'}; network: {', '.join(facts.get('interfaces',[])) or 'none found'}.")
    for number in range(len(SECTIONS)): 
        if any(not f["advanced"] for f in SECTIONS[number]["fields"]): run_section(session,number)
    console.say()
    if console.ask("Advanced settings (service account, folders, ports, container and bucket names, passwords)? [y/N]: ").lower() in ("y","yes"):
        for number,section in enumerate(SECTIONS):
            if any(f["advanced"] for f in section["fields"]): run_section(session,number,advanced=True)
    while True:
        review(session)
        console.say()
        answer=console.ask("  [s] save and continue   [e] edit a section   [q] quit without saving - choose [s]: ").lower() or "s"
        if answer in ("s","save"):
            try:
                if not session.initial_network_enabled:
                    require_panel_passphrase(values)
                render(values)
            except ValueError as exc: console.say("  Cannot save: "+str(exc)); continue
            return values
        if answer in ("q","quit"): return None
        if answer in ("e","edit"):
            picked=console.ask(f"  Section number (1-{len(SECTIONS)}): ")
            if picked.isdigit() and 1<=int(picked)<=len(SECTIONS):
                number=int(picked)-1; run_section(session,number)
                if any(f["advanced"] for f in SECTIONS[number]["fields"]) and console.ask("  Also review this section's advanced settings? [y/N]: ").lower() in ("y","yes"): run_section(session,number,advanced=True)
            else: console.say("  Please enter a section number from the list.")
            continue
        console.say("  Please answer s, e or q.")

def cli_main(args):
    # A base file or unattended settings are explicit choices. Do not make a
    # network request or let discovery alter them.
    facts=detect_facts(probe=not (args.base or args.non_interactive or args.set)); values=initial_values(facts)
    try:
        if args.base: values=validate({**values,**blank_old_defaults(load_env(args.base))})
        apply_settings(values,args.set or [])
        given={pair.partition("=")[0] for pair in args.set or []}
        # Strict sign-in keeps the previous default: without an address of its own the panel stays on this computer.
        if "VESSELSTACK_ACCESS_MODE" in given and values["VESSELSTACK_ACCESS_MODE"]=="strict" and not args.base and "CONTROL_PANEL_HOST" not in given:
            values["CONTROL_PANEL_HOST"]="127.0.0.1"
    except (OSError,ValueError) as exc: raise SystemExit(f"error: {exc}")
    output=Path(args.output).resolve() if args.output else OUTPUT
    def write(text): sys.stdout.write(text); sys.stdout.flush()
    if args.set and any(pair.partition("=")[0]=="LAN_ACCESS" for pair in args.set):
        for note in lan_notes(values): write("NOTE: "+note+"\n")
    if args.non_interactive:
        write("VesselStack setup wizard: no questions asked"+(f" ({len(args.set)} setting(s) given with --set)" if args.set else "")+".\n")
    else:
        reader=FdInput(args.input_fd,write)
        try: result=run_cli(Console(reader.line,reader.secret,write,reader.quiet),values,facts)
        except Aborted: write("\nThe answers ended before the configuration was saved. Nothing was written.\n"); return 1
        except KeyboardInterrupt: write("\nCancelled. Nothing was written.\n"); return 130
        if result is None: write("Quit without saving. Nothing was written.\n"); return 1
        values=result
    try: save_env(output,render(with_signin_mode(values)))
    except (OSError,ValueError) as exc: raise SystemExit(f"error: {exc}")
    write("Configuration saved (secrets are generated during installation and are not shown).\n")
    return 0

class WizardServer(ThreadingHTTPServer):
    def server_bind(self):
        # Skip HTTPServer's reverse DNS lookup, which can stall startup offline.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main():
    global OUTPUT
    parser=argparse.ArgumentParser(description="VesselStack setup wizard"); parser.add_argument("--host",default="127.0.0.1",choices=["127.0.0.1","::1"]); parser.add_argument("--port",type=int,default=8088,help="TCP port; 0 picks a random free port")
    parser.add_argument("--output",help="where to write the generated env file (default: vesselstack.env next to this script)")
    parser.add_argument("--validate",metavar="FILE",help="check an existing env file with the wizard's own rules (known keys, allowed characters, enums); exit 0 if valid, 1 otherwise; starts no server")
    parser.add_argument("--exit-after-save",action="store_true",help="stop the wizard after the configuration has been saved once")
    parser.add_argument("--cli",action="store_true",help="terminal wizard: ask the questions in this terminal (no web server, no token)")
    parser.add_argument("--non-interactive","--defaults",dest="non_interactive",action="store_true",help="with --cli: ask nothing; use the defaults plus any --set and --base values (implied by --set)")
    parser.add_argument("--set",action="append",metavar="KEY=VALUE",help="with --cli: set one setting (repeatable), validated with the wizard's rules")
    parser.add_argument("--base",metavar="FILE",help="with --cli: start from this existing env file instead of the defaults")
    parser.add_argument("--input-fd",type=int,default=0,metavar="N",help="with --cli: read answers from this file descriptor (default 0, standard input)")
    args=parser.parse_args()
    if args.set: args.non_interactive=True  # --set means "no questions"; --base alone prefills the questions
    if args.non_interactive or args.base: args.cli=True
    if args.validate:
        try: validate(load_env(args.validate))
        except (OSError,ValueError) as exc: raise SystemExit(f"{args.validate}: {exc}")
        print(f"{args.validate}: valid"); return
    if args.output: OUTPUT=Path(args.output).resolve()
    if args.cli: sys.exit(cli_main(args))
    Handler.exit_after_save=args.exit_after_save
    Handler.launched_by_installer=args.exit_after_save and os.environ.get("VESSELSTACK_WIZARD_FROM_INSTALLER")=="1"
    Handler.token=secrets.token_urlsafe(32)
    server=WizardServer((args.host,args.port),Handler); shown=f"[{args.host}]" if ":" in args.host else args.host
    port=server.server_address[1]; print(f"VesselStack setup wizard: http://{shown}:{port}",flush=True)
    # The token travels in the URL fragment: browsers never send it to the server, so it is
    # not in any request line, log or served file. app.js reads it and removes it from the address bar.
    print(f"Open this address (valid for this run only): http://{shown}:{port}/#token={Handler.token}",flush=True); print(f"Configuration will be written to: {OUTPUT}",flush=True); print("The setup wizard stops by itself after you save." if args.exit_after_save else "Press Ctrl-C to stop.",flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
if __name__=="__main__": main()
