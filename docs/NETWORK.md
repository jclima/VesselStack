# Network access and security

**Home Assistant 2026.8 and later.** Set and verify who can reach Home Assistant in
Home Assistant’s own **Settings**. Its web settings move there from `configuration.yaml`.
After the update, VesselStack refuses `sudo vesselstackctl lan local` and any other
preset that would need to change that address. In Control Panel **Settings**,
`HOMEASSISTANT_BIND_ADDRESS` is read-only. `sudo vesselstackctl doctor` reports this
as information. The address shown in VesselStack does not prove that access is
restricted. Check access from another device on your network.

Purpose: who can reach which VesselStack service from other devices, what the firewall and bind settings enforce, and the minimum network hardening to apply.

[Back to README](../README.md) · [Documentation index](README.md)

## Reaching VesselStack from other devices

The installer asks "Who should be able to reach the dashboards?" (terminal wizard
question in the "Who can reach what" section; `--set LAN_ACCESS=local|dashboards|all`
for unattended installs) and `sudo vesselstackctl lan` changes it later. The answer is
a preset that sets the real bind settings; `LAN_ACCESS` itself is never written to a file.

| Preset | Grafana, Homepage (`VESSELSTACK_WEB_BIND_ADDRESS`) | Boat Chat (`BOAT_CHAT_HOST`) | InfluxDB, Prometheus, MQTT (`VESSELSTACK_DATA_BIND_ADDRESS`; MQTT see note) | Home Assistant (`HOMEASSISTANT_BIND_ADDRESS`) |
| --- | --- | --- | --- | --- |
| `local` | `127.0.0.1` | `127.0.0.1` | `127.0.0.1` | `127.0.0.1` |
| `dashboards` (default, recommended) | `0.0.0.0` | `0.0.0.0` | `127.0.0.1` | `0.0.0.0` |
| `all` | `0.0.0.0` | `0.0.0.0` | `0.0.0.0` | `0.0.0.0` |

Keep the recommended `dashboards` preset for dashboard access. The `all` preset
requires `--yes` with `sudo vesselstackctl lan`. It exposes InfluxDB and
Prometheus to your network. Prometheus has no login.

MQTT has its own `MQTT_BIND_ADDRESS`. Empty means the same as `VESSELSTACK_DATA_BIND_ADDRESS`, and the
installer writes the effective value to `vesselstack.env`. To let displays reach MQTT without exposing
InfluxDB and Prometheus, set `MQTT_BIND_ADDRESS` to the Pi's LAN address and rerun the installer; this
replaces the earlier advice to change the data bind address for displays.

Optional Node-RED (`NODERED_BIND_ADDRESS`, port `NODERED_PORT`) defaults to `127.0.0.1` (this computer only) and does not follow the Grafana/Homepage column or `vesselstackctl lan`; `0.0.0.0` publishes it on the whole boat network over plain HTTP. The firewall always drops its port on the untrusted interface. Its editor can run code: use an SSH tunnel or Tailscale.

The Control Panel (`CONTROL_PANEL_HOST`) is independent of every preset. In easy sign-in
mode, the default, it is `0.0.0.0`: reachable from the boat network over unencrypted HTTP.
Updating moves a loopback-only panel there too. Run `sudo vesselstackctl panel-access local`
to limit it to the boat computer, and `panel-access lan` to share it again. A strict new
install keeps `127.0.0.1`. See [Daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes).
The `.local` name needs `avahi-daemon`, which the installer tries to add. The dashboard presets leave this choice
unchanged. `all` also opens
Prometheus, which has **no login**, plus InfluxDB (token) and MQTT (password) to every
device on the network; turn the firewall on and prefer Ethernet or a VPN as the way in.

**What is enforced and what is not (host-networked containers).** Signal K (3000) and Home
Assistant (8123) run with `network_mode: host`, so Compose port bindings cannot restrict them.

- **Home Assistant: enforced by `local`.** Home Assistant binds the address in
  `http: server_host`. With `HOMEASSISTANT_BIND_ADDRESS=127.0.0.1` the installer (and
  `vesselstackctl lan`/`ha-http sync`) adds one block to
  `${VESSELSTACK_DATA}/homeassistant/configuration.yaml`, delimited by the lines
  `# BEGIN VESSELSTACK MANAGED http bind ...` and `# END VESSELSTACK MANAGED http bind`,
  containing `http:` / `server_host: 127.0.0.1`. Nothing outside those markers is ever
  changed. On a fresh data directory the file is created with Home Assistant's stock content
  (plus empty `automations.yaml`, `scripts.yaml`, `scenes.yaml`). Home Assistant rejects a
  second top-level `http:` key, so if your `configuration.yaml` already has its **own**
  `http:` section VesselStack changes nothing in it, still applies the other settings, and
  prints the exact line to add inside your section (`server_host: 127.0.0.1`) and the restart
  command; `vesselstackctl doctor` then warns until you do. An already-running container gets
  the new file checked with Home Assistant's `check_config` (the previous file is restored if
  it fails) and is the only container restarted. `dashboards` and `all` remove the block again.
  *Security note:* the Home Assistant container runs as root and can write that directory
  while VesselStack edits the file as root, so every read, write, restore and removal goes
  through one small Python helper that opens the directory with `O_NOFOLLOW` (refusing
  symlinked or group/world-writable directories), opens the file with `O_NOFOLLOW` and
  requires a plain single-link regular file, and replaces it with a temporary file in the same
  directory descriptor plus `rename(2)`, never following a link at the destination. A symlink,
  hard link, unusual file or symlinked directory makes `sync` change nothing and print the
  manual instructions (`ha-http status` shows `unsafe`). The pre-change backup is kept in the
  root-only `/var/lib/vesselstack/ha-http-backup` (mode 0700, outside the container-writable
  tree) and restored through the same helper; if the file or directory was swapped while
  `check_config` ran, the restore is refused, the backup stays there and the message says so.
  Rollback of this hardening: restore a backup made before the update; the installer
  refuses downgrades. The managed block itself is unchanged.
  Only the web/API port follows the setting; other Home Assistant listeners (for example
  discovery or HomeKit integrations you add) are outside it. Boat Chat, the telemetry indexer
  and the installer already reach it on `http://127.0.0.1:8123`, and Home Assistant reaches
  MQTT and InfluxDB on loopback, so nothing else depends on the LAN address.
- **Signal K: NOT restricted by any preset (documented limitation).** Verified against the
  pinned image (`signalk-server` v2.27.0): the server starts its HTTP/WebSocket listener with
  `server.listen(port)` and logs `signalk-server running at 0.0.0.0:3000`; there is no
  environment variable, `settings.json` key or command-line option for the bind address (only
  the optional TCP stream has `TCPSTREAMADDRESS`). Running it in a bridge network would
  restrict the port but breaks SocketCAN and local NMEA feeds, so it is not done. The only
  VesselStack control is the firewall (`VESSELSTACK_FIREWALL_ENABLE=true`): its default mode
  and its strict mode (`VESSELSTACK_FIREWALL_STRICT=true`) both drop port 3000 on the
  untrusted interface only; the firewall is not enabled by a preset. On
  a trusted network, or with the firewall off, Signal K stays reachable by other devices
  even under `local`. `sudo vesselstackctl urls` shows how every service really listens.

```bash
sudo vesselstackctl lan                      # show the current preset and its values
sudo vesselstackctl ha-http status           # Home Assistant bind setting and configuration.yaml state
sudo vesselstackctl ha-http sync             # re-apply HOMEASSISTANT_BIND_ADDRESS (repair drift)
sudo vesselstackctl lan local --dry-run      # print what would change, change nothing
sudo vesselstackctl lan dashboards           # apply (root); rewrites the keys atomically
```

`lan` rewrites `VESSELSTACK_WEB_BIND_ADDRESS`, `VESSELSTACK_DATA_BIND_ADDRESS` and
`HOMEASSISTANT_BIND_ADDRESS` in `config/vesselstack.env` and `BOAT_CHAT_HOST` in `config/boat-chat.env` (temporary file in
the same directory, owner and mode kept, symlinks refused; a failure restores both files),
then runs `compose up -d` (only containers whose published ports changed are recreated) and
restarts `vesselstack-chat.service`; `--dry-run` prints the planned Home Assistant file action too.
A `BOAT_CHAT_HOST` saved from Boat Chat's Settings page
wins over `boat-chat.env`; `lan` warns when it differs. Rollback: run `lan` with the previous
preset (`dashboards` removes the managed Home Assistant block). Manual rollback: delete the
lines between the BEGIN/END markers in `configuration.yaml`, set
`HOMEASSISTANT_BIND_ADDRESS=0.0.0.0` in `config/vesselstack.env`, and `docker restart
vesselstack-homeassistant`. The installer re-applies the setting on every run and
upgrade: with the default `0.0.0.0` it only removes a block it previously added.

**Firewall caveat (`wlan0`).** With `VESSELSTACK_FIREWALL_ENABLE=true` the interface
`VESSELSTACK_UNTRUSTED_INTERFACE` (default `wlan0`) is untrusted: other devices that reach the
Pi over it cannot open Grafana, InfluxDB, Prometheus, MQTT, Node-RED, the
NMEA 0183 server `10110`, Signal K `3000`, Home Assistant `8123`, Boat Chat and the Control Panel (in strict mode, anything except the allow-listed TCP ports), whatever
the preset says; SSH stays open. If the Pi is on your network over
`wlan0`, that locks every other device out. `lan` and the wizard say so; `lan` refuses to open
the network in that state unless you pass `--allow-firewall-conflict`. Pick another untrusted
interface (for example a hotspot or modem) or leave the firewall off on a trusted network.

Test from a laptop on the same network (replace `PI` with the address that
`sudo vesselstackctl urls` prints):

```bash
curl -sS -o /dev/null -w 'grafana %{http_code}\n' http://PI:43000/login   # 200 when reachable
curl -sS -m 5 -o /dev/null -w 'influx %{http_code}\n' http://PI:8086/health || echo 'influx: not reachable (expected unless preset all)'
```

## Home page host names

Homepage answers only to the host names and addresses in `HOMEPAGE_ALLOWED_HOSTS`
(managed; the Pi's `.local` name, host name, current IPv4 addresses and loopback, plus
`HOMEPAGE_ALLOWED_HOSTS_EXTRA`). The list is refreshed at every start and, because Docker
restarts the container with the value it was created with, again at every boot by
`vesselstack-homepage-refresh.service` (`vesselstackctl homepage refresh`), which
recreates the container only when the list changed (for example after a new DHCP lease).
IPv6 addresses are not added: use the `.local` name, an IPv4 address or
`HOMEPAGE_ALLOWED_HOSTS_EXTRA`. A request with any other Host header gets `400`.

## Network security

Compose publishes InfluxDB `8086` and Prometheus `9090` on
`127.0.0.1` by default (`VESSELSTACK_DATA_BIND_ADDRESS`), and MQTT `1883` on
`${MQTT_BIND_ADDRESS:-127.0.0.1}`, separate from the data bind (tests require the loopback default).
Optional MQTT over TLS (`MQTT_TLS_PORT`, default `8883`) is published on `MQTT_TLS_BIND_ADDRESS`
(empty means `MQTT_BIND_ADDRESS`) and dropped on the untrusted interface by the firewall like plain
MQTT; see [MQTT over TLS](MQTT.md#mqtt-over-tls-optional). Docker Engine older than 28 lets devices on
the same segment reach ports published on `127.0.0.1`; the installer and `doctor` warn about it, so
update Docker Engine or enable the firewall. Grafana `43000` and
Homepage `80` are published on every interface by default
(`VESSELSTACK_WEB_BIND_ADDRESS=0.0.0.0`) because the documented dashboards are
used over the boat LAN; set it to `127.0.0.1` to keep them local. With the
firewall enabled (see below), Grafana and Homepage are dropped on the untrusted
interface only; every other interface still reaches them. Grafana still
reaches InfluxDB and Prometheus by service name, and host-networked Home
Assistant reaches MQTT on loopback. AIS-catcher's published ports, the viewer and the
data port `5011`, follow `VESSELSTACK_WEB_BIND_ADDRESS` too. At minimum:

- restrict Grafana `43000` and Homepage to trusted management networks; set
  `MQTT_BIND_ADDRESS` to a trusted LAN/VPN IPv4 address only if external devices
  (for example displays) must reach MQTT, and `VESSELSTACK_DATA_BIND_ADDRESS` only if
  they must reach InfluxDB;
- keep Home Assistant, Signal K, and Boat Chat off the public internet unless
  protected by an authenticated reverse proxy;
- never expose the root-privileged Control Panel to the internet. Easy mode opens it to the boat
  network; use strict mode and `panel-access local`, or a trusted VPN, on networks you do not trust;
- use ZeroTier, Tailscale, or WireGuard for remote access (VesselStack has optional Tailscale support,
  off by default: `sudo vesselstackctl remote enable`, see
  [Remote access with Tailscale](REFERENCE.md#remote-access-with-tailscale)). Tailscale reaches every service
  bound to `0.0.0.0` on the boat, not only the Control Panel, so restrict it with Tailscale ACLs. The firewall
  rules match only the untrusted interface and never mention `tailscale0`; under strict mode UDP `41641` may be
  added to `VESSELSTACK_FIREWALL_ALLOW_UDP` for direct connections; and
- keep `/opt/vesselstack/config/*.env` readable only by root or the required
  service account.

VesselStack does not install firewall rules because interface names and trusted
network ranges differ between boats by default. To enable its conservative
untrusted-interface policy, set:

```bash
VESSELSTACK_FIREWALL_ENABLE="true"
VESSELSTACK_UNTRUSTED_INTERFACE="wlan0"
```

Preflight requires that interface to exist. The default mode drops new
connections arriving on that interface, including Docker-forwarded traffic, to
Grafana, InfluxDB, Prometheus, MQTT, Node-RED, the NMEA 0183 server `10110`,
Signal K `3000`, Home Assistant `8123`, Boat Chat and the Control Panel. Homepage
listens on container port `3000`, so it is dropped too, whatever `HOMEPAGE_PORT`
is. The Boat Chat port is resolved the way the installer resolves it
(`config/boat-chat.env`, then the Settings-page override under
`<VESSELSTACK_DATA>/boat-chat/boat-chat.env`; if it cannot be read the firewall
warns and uses `8765`). The ports of `SIGNALK_URL` and `HOME_ASSISTANT_URL` are
dropped too when those URLs point at this host (loopback, `localhost` or no
host); `3000` and `8123` are always dropped. SSH, the AIS viewer, loopback, VPN
and outbound traffic are left alone. `VESSELSTACK_FIREWALL_ALLOW_TCP` is read in
strict mode only, so in default mode no setting reopens one of those ports: set
`VESSELSTACK_UNTRUSTED_INTERFACE` correctly, or set
`VESSELSTACK_FIREWALL_ENABLE=false` and rerun the installer. Ports are read when
the firewall is applied: after changing the Boat Chat port, the Control Panel
port, `SIGNALK_URL` or `HOME_ASSISTANT_URL`, run
`sudo systemctl restart vesselstack-firewall`. Only new connections are matched,
so one already open when the rules are applied (for example a Signal K or Home
Assistant websocket) is not cut until it reconnects. Older releases left Signal K, Home Assistant, Boat Chat
and the Control Panel open on that interface; if you used them over it, reach
them through another network, a VPN or an SSH tunnel. This rule set has not been
loaded into a live kernel in the development environment: check it on the Pi
with `sudo iptables -S VESSELSTACK-INPUT`.
Review the policy without root or any change using
`vesselstack-firewall print` (renders the exact `iptables-restore` payloads).
Chain contents are replaced atomically (`iptables-restore --noflush`), so an
existing chain is never briefly empty. The steps run in the order IPv4 `INPUT`,
Docker `DOCKER-USER`, IPv6 `INPUT`; a failing step does not skip the later ones,
and the script lists the failed steps and exits non-zero, so
`systemctl status vesselstack-firewall` shows the failure. `DOCKER-USER` only
exists once Docker is running, so the service waits up to 60 s for it
(`TimeoutStartSec=180`) and, if Docker is still absent, creates the chain itself.
The unit starts after Docker, so at boot the rules are applied after Docker has
started and published its ports, leaving a short window; changing that order
needs testing on a Pi. A missing untrusted interface no longer aborts: rules are
installed anyway (with a warning) and take effect when the interface appears.

Strict mode (opt-in, default off) is for boats where nothing should be reachable
over Wi-Fi except what you list:

```bash
VESSELSTACK_FIREWALL_STRICT="true"
VESSELSTACK_FIREWALL_ALLOW_TCP="22"        # comma-separated ports or LOW:HIGH ranges
VESSELSTACK_FIREWALL_ALLOW_UDP=""
```

On the untrusted interface strict mode drops everything except replies to
connections the boat started, ICMP/ICMPv6, DHCP client replies and the
allow-lists. That covers host-networked Signal K `3000`, AIS, Boat Chat `8765`
(INPUT) and published container ports such as Homepage `80` and Grafana
(`DOCKER-USER`; Homepage is matched by its container port `3000`, whatever
`HOMEPAGE_PORT` is, so replies to the Pi's own outbound HTTP on port 80 are never
dropped). The allow-list therefore opens
ports on both paths; the default `22` only lets SSH in. Keep Ethernet, a VPN or
console access before enabling it: a wrong interface name or allow-list can lock
you out of Wi-Fi access, and remote `ssh` on that interface needs `22` listed.
Rollback: set `VESSELSTACK_FIREWALL_STRICT="false"` and
`sudo systemctl restart vesselstack-firewall.service` (or `vesselstack-firewall
remove`). IPv6 is restricted only for INPUT; Docker's IPv6 forwarding is not
managed. The rules were rendered and tested but not loaded into a live kernel
in the development environment; confirm with `sudo iptables -S
VESSELSTACK-INPUT` on the Pi.

Disable and remove its chains with:

```bash
sudo systemctl disable --now vesselstack-firewall.service
sudo vesselstack-firewall remove
```
