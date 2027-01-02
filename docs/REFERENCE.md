# VesselStack technical reference

[Back to README](../README.md) · [Documentation index](README.md)

[Install](#what-you-need) · [Settings](#4-configure-the-vessel) · [Network](#reaching-vesselstack-from-other-devices) · [Backups](#backups) · [Updating](#updating) · [Troubleshooting](#troubleshooting)

## What you need

The reference build, from [docs/BOM.md](BOM.md):

- Raspberry Pi 5 (8 GB; 4 GB is the minimum) with the Raspberry Pi Active Cooler.
- A 256 GB or larger high-endurance USB 3 SSD for the data disk.
- A dedicated, fused 12 V DC branch feeding an isolated or regulated marine
  supply that delivers a stable 5 V / 5 A to the Pi (the BOM allows a 10-32 V
  DC input).
- An NMEA 2000 interface, if you want boat data from the bus. A galvanically
  isolated interface is preferred; the PiCAN-M is field-proven on a boat but is
  not isolated and comes with grounding caveats.
- A separate backup drive, mounted outside the data disk.
- Optional: one Waveshare ESP32-S3-Touch-LCD-2.8C instrument display (a preview
  feature, see [Instrument displays](DISPLAYS.md)).

A Raspberry Pi 4 also works, and a Debian or Ubuntu host with systemd is
supported. Setup needs the internet once; afterwards the stack runs on the boat
network without it.

## Where to go next

| I want to… | Read |
|---|---|
| Understand the hardware and buy parts | [Hardware bill of materials](BOM.md) |
| Build a new Pi | [Hardware bill of materials](BOM.md), then [Installation](INSTALLATION.md) |
| Qualify a proposed owner field kit | [Owner-field qualification protocol](OWNER-FIELD-QUALIFICATION.md) lists the exact proposed dry-bench gateway and records alternate hardware as a separate run |
| Add VesselStack to an existing Pi | [Quick start](#quick-start-one-command-on-the-raspberry-pi), then [Getting started](GETTING_STARTED.md) |
| Do first boot, SSH and token steps | [Getting started](GETTING_STARTED.md) |
| Use or secure the Control Panel, set a passphrase, pair a phone | [Control Panel](CONTROL_PANEL.md), [sign-in reference](CONTROL_PANEL.md#sign-in-reference) |
| Find the Grafana dashboards or change the Homepage tiles | [Installation: Grafana](INSTALLATION.md#grafana), [Homepage](INSTALLATION.md#homepage-the-front-door) |
| Describe the boat's engines, batteries and tanks | [Boat profile](BOAT_PROFILE.md) |
| Set up Boat Chat, units and timezone | [Boat Chat setup](BOAT_CHAT.md) (also [Signal K units and data age](BOAT_CHAT.md#signal-k-units-and-data-age)), providers in [Boat Chat providers](../boat-chat/README.md) |
| Reach dashboards from other devices | [Network access and security](NETWORK.md) |
| Manage MQTT accounts and access lists | [MQTT access control](MQTT.md) |
| Update, roll back, or install offline | [Updating](#updating), [Updating and offline install](UPDATING.md) |
| Release to a lab Pi and an offline boat | [Deployment runbook](DEPLOYMENT.md) |
| Connect VesselTwin | [VesselTwin integration](VESSELTWIN.md) |
| Add ESP32 instrument displays | [Instrument displays (preview)](DISPLAYS.md) |
| Develop, test, or cut a release | [Development guide](DEVELOPMENT.md) |
| Upgrade an installed boat to 0.9.0 | [Upgrading to 0.9.0](#upgrading-to-090) |
| Get Telegram alerts | [Alerts](#alerts) |
| Reach the Control Panel from anywhere | [Remote access with Tailscale](#remote-access-with-tailscale) |
| Automate with flows | [Node-RED (optional)](#node-red-optional) |
| Add NMEA 0183, an anchor alarm, a logbook, KIP and Freeboard-SK | [Marine essentials](#marine-essentials-optional) |
| Back up and restore | [Backups](#backups) |
| See every document | [Documentation index](README.md) |

Power sources and instrument-reading coverage for Boat Chat are in
[Power monitoring](../boat-chat/POWER_MONITORING.md).

## What you get

- A local view of boat data from Signal K-compatible sources and supported NMEA
  2000/SocketCAN hardware. An isolated NMEA 2000 interface is preferred (safest); a
  non-isolated one such as the PiCAN-M works with caveats; see the
  [hardware guide](BOM.md).
- History and dashboards through InfluxDB, Grafana, MQTT, and Home Assistant.
- Boat Chat, a local diagnostic assistant with an optional provider you choose.
- A guided installer, backups, health checks, and an offline release path. A restore runs in the
  background and is rolled back automatically at the next boot if the power fails
  ([If a restore is interrupted](#if-a-restore-is-interrupted)).
- Optional, all off by default: [Telegram alerts](#alerts) (`ALERTS_ENABLE=true`),
  [Tailscale remote access](#remote-access-with-tailscale) (`sudo vesselstackctl remote enable`),
  [Node-RED](#node-red-optional) (`NODERED_ENABLE=true`), the
  [marine essentials bundle](#marine-essentials-optional) (`SIGNALK_MARINE_BUNDLE=true`) and
  [scheduled backups](#scheduled-backups) (`VESSELSTACK_BACKUP_SCHEDULE`).
- Run `sudo vesselstackctl component versions` to compare running versions with the release.
  Wait for the next release for tested updates. See [Component versions](#component-versions)
  for the experimental `sudo vesselstackctl component update ID VERSION` options
  `--plan` and `--yes`.
- A [hardware watchdog](#unattended-operation-and-power), armed by default on a Raspberry Pi that has
  `/dev/watchdog`. Set `VESSELSTACK_WATCHDOG="false"` to opt out.

![VesselStack architecture](images/vesselstack-map.svg)

### What runs locally

![VesselStack local data flow](images/vesselstack-hero.svg)

| Purpose | Local service or view | Typical use |
|---|---|---|
| Boat data | Signal K-compatible history and MQTT | Collect and share readings on the boat LAN |
| History | InfluxDB and Grafana | Explore trends and dashboards |
| Home automation | Home Assistant | Connect boat signals to automations |
| Diagnostics | Boat Chat | Ask questions about the data and system |
| Operations | Control Panel and `vesselstackctl` | Check health, configure, update, and back up |

Boat Chat defaults to a local provider. Other providers are optional and may
need internet access or their own credentials; VesselStack does not promise
that every provider works offline. The optional [instrument displays preview](DISPLAYS.md)
is another separately enabled local feature.

### Component lifecycle

The Control Panel and `vesselstackctl` manage six core components—Home
Assistant, InfluxDB, Grafana, Prometheus, Mosquitto, and Homepage—as a
persistent catalog. Add or remove components without deleting retained data;
membership survives restarts, upgrades, and reinstalls. Review and apply
changes in the component view at `http://127.0.0.1:8780` through an SSH tunnel,
or use the corresponding `vesselstackctl` commands. Hardware and systemd
services remain configuration-driven. See [Control Panel lab testing](CONTROL_PANEL_TESTING.md)
for acceptance steps.

### Component versions

Wait for the next VesselStack release to get the version tested with the rest of the stack.
If you need a newer version sooner, see [Update one component (experimental)](UPDATING.md#update-one-component-experimental).
This only moves a managed container forward and requires a verified backup.
You can still use the expert settings below on older VesselStack releases and
for configurations the updater does not support.

```bash
sudoedit /opt/vesselstack/config/vesselstack.env      # for example GRAFANA_VERSION="13.0.2"
sudo /opt/vesselstack/installer/install.sh --config /opt/vesselstack/config/vesselstack.env --start
```

The settings are `SIGNALK_VERSION`, `AIS_IMAGE` (a full image reference), `NODERED_VERSION`,
`HOMEASSISTANT_VERSION`, `INFLUXDB_VERSION`, `GRAFANA_VERSION`, `PROMETHEUS_VERSION`,
`NODE_EXPORTER_VERSION`, `MOSQUITTO_VERSION` and `HOMEPAGE_VERSION`. Leave a setting empty (the
default) and that component follows the release: it moves forward when you install a newer
release. A version that is not the default is an override:

- It is kept across updates, so it will not move forward with the release.
- It is not tested with this release. For the eight newer settings the installer only accepts a
  fixed, numbered version of the same line the release uses (for example Grafana 13.x); `latest`
  and similar names, other registries and other image names are refused, with a message that
  names the setting. `SIGNALK_VERSION` and `AIS_IMAGE` keep the forms that earlier releases
  accepted: a Signal K 2.x tag with or without the leading `v` (such as `2.27.0` or
  `v2.28.0-beta.1`, used exactly as you wrote it), and any plain image reference for AIS-catcher,
  including a name with no tag or a moving tag such as `edge` or `latest`. `doctor` warns when
  AIS-catcher uses a moving tag (it can change without notice whenever the image is downloaded) or
  an image that is not the one this release uses. Values with spaces, quotes, `$`, uppercase image
  names, names that start with `-`, a Signal K version that is not 2.x, and references longer
  than 255 characters are refused.
- A value that cannot be used is never started. `sudo vesselstackctl start`, `restart` and
  `component add` check all ten settings first and, if one is wrong, print its message and
  `Nothing was started. Fix or empty <SETTING> in <settings file>, then run the command again.`
  without stopping or starting anything. `status`, `doctor`, `component versions` and `stop` keep
  working.
- The settings file is the only source. The Control Panel and `vesselstackctl` ignore a
  version setting that is exported in the environment they were started from, because Docker
  Compose would otherwise prefer it over the file.
- With Signal K installed natively (`SIGNALK_MODE=native`), an empty `SIGNALK_VERSION` also follows
  the release: the installer installs that version of the npm package when it runs.
- Components that hold data (Signal K, Home Assistant, InfluxDB, Grafana, Node-RED, Mosquitto)
  may upgrade their data one way. Make a verified backup first with `sudo vesselstackctl backup`.
  For components marked `*`, keep the pin until the release default catches up. To go back
  to an older version, restore a verified backup made before the change. Do not run an
  older image over data that the newer image may have migrated.
- For other components, make a verified backup, empty the setting and run the installer again so
  the release default is selected.

To see what each component is set to and what is running, use the read-only command:

```bash
sudo vesselstackctl component versions          # a table
sudo vesselstackctl component versions --json   # for tools
```

**Update one component (experimental)**

```bash
sudo vesselstackctl component update ID VERSION --plan
sudo vesselstackctl component update ID VERSION --yes
```

`ID` and `VERSION` are placeholders. The `--plan` command checks the backup folder as it previews
the selected update and does not change the installation or download an image. The `--yes` command checks the backup folder
before downloading the image and again before making and verifying the required backup. See
[Update one component (experimental)](UPDATING.md#update-one-component-experimental)
for supported components, limits, verification and rollback.

For each component, `sudo vesselstackctl component versions` shows the release default, your chosen version (or "release default"), the
image that is running, and a state: `release default`, `override (newer)`, `override (older)`,
`override`, `invalid: nothing will start until fixed` (the value shown is what the file says, not
the default) or `running a different image than configured`. It works while Docker is down (the
running side then shows `unknown`) and while a restore is pending, and it changes nothing.
`sudo vesselstackctl doctor` adds one warning per override and a failure when a running container
does not match its setting. The drift advice is to rerun the installer, not `restart` (which
stops everything before it looks for the image); the installer checks the setting first and,
offline, that the image is already on the computer. When Docker answers, `doctor` also says if an
overridden version is not on this computer yet (it must be downloaded before it can start). An
override older than the release default for a component that holds data gets a stronger warning:
its data may already have been upgraded, and the older version may not start or may damage it;
restore a backup made with that version to go back. `sudo vesselstackctl status` adds one line when any component is not at
the release default. Older installers wrote the Signal K and AIS-catcher defaults into the settings
file; on the first update to a release with this feature those two values are cleared (and
only those that equal an old default), so those components follow the release from then on.

## Optional integrations

These features are off or inert until you deliberately enable them. Neither is needed for the core stack.

### Optional VesselTwin connection

VesselStack shows what is happening on your boat now. VesselTwin keeps your boat's long-term record. VesselTwin for Signal K sends the readings you choose from one to the other. Each works alone, and VesselStack never needs a VesselTwin account.

Use [the plugin](VESSELTWIN.md) only if you want to send selected readings. Managed Docker/native Signal K installs can preload the plugin; enabling it, pairing and reading consent remain your choices. See the [connection guide](VESSELTWIN.md) for setup and the [changelog](../CHANGELOG.md) for release history.

### Instrument displays (preview)

Optional ESP32 touch-screen displays that show Signal K values (speed, depth, wind,
battery voltage and so on) on pages you define. The first supported board is the
Waveshare ESP32-S3-Touch-LCD-2.8C running ESPHome with LVGL. This is a preview and
the bridge service runs only when `DISPLAYS_ENABLE=true`. Bridge liveness is a non-retained heartbeat on `vesselstack/v1/bridge/status`, so a broker restart after a power cut can never replay an old `online`; tools read the retained `vesselstack/v1/bridge/service` record (last known, judged by its timestamp) or run `vesselstackctl display status`.

With Signal K security on, the bridge reads with `DISPLAYS_SIGNALK_TOKEN` or, when that is empty, the shared
[Signal K read token](#signal-k-read-token).

```bash
sudo vesselstackctl display list
sudo vesselstackctl display status
```

Lifecycle commands are `vesselstackctl display list|add|remove|rotate|wifi|status|render|export|build|flash|deploy|themes|set-theme|catalog|show|set-pages|history|restore-config|serial-ports`.

Displays reach MQTT on `MQTT_BIND_ADDRESS` (see the settings table); `vesselstackctl display` passes it, together
with `MQTT_TLS_ENABLE` (default `false`) and `MQTT_TLS_PORT` (default `8883`), to the displays tool, and
`display show` reports MQTT readiness from the broker's bind address (falling back to
`VESSELSTACK_DATA_BIND_ADDRESS`). **Per-display MQTT TLS (opt-in, off by default).** Set `"mqtt_tls": true` for a
display in `displays.json` (there is no `display add` flag). It needs `MQTT_TLS_ENABLE=true` and an `esp-idf` board;
the firmware then connects to `MQTT_TLS_PORT` and embeds `config/mqtt-ca/ca.crt` in the device YAML (not in
`secrets.yaml`). The display's `mqtt_host` must be one of the names in the broker certificate (host name,
`<hostname>.local`, a LAN IPv4 address or an `MQTT_TLS_EXTRA_NAMES` entry); a DNS name is preferred and an IP
address gives a warning. `render`, `build` and `deploy` refuse `mqtt_tls` when TLS is off, the CA is missing or
invalid, or the board is not `esp-idf`. Changing `mqtt_tls`, `MQTT_TLS_PORT` or the CA needs a rebuild and reflash;
`display show` reports `needs-rebuild`. **Rollback:** set `"mqtt_tls": false`, rebuild and reflash. **Not verified on
hardware:** no ESPHome config or compile was run for TLS firmware, so the TLS handshake, IP-address certificate
matching and RAM headroom on the ESP32 are untested. Details are in [Instrument displays](DISPLAYS.md).
The alarm banner on a display comes back for every new alarm, even when another alarm clears at the same moment. A Wi-Fi blip no longer brings a dismissed banner back. An alarm a display has seen is never cleared by losing data or the bridge: the banner says `NO DATA` instead. The broker keeps the last alarm summary, so a display that boots while the bridge is down shows `NO DATA` with the first alarm's name if that summary was an alarm, and shows nothing only when the broker holds no summary. A summary left by a bridge that is no longer running stays `NO DATA` until you tap the banner or start the bridge, which publishes a fresh summary within one heartbeat of starting. If the bridge still remembers the alarm (see below), the banner then keeps saying `NO DATA`, now with a live link, until the data returns. A display treats the bridge as lost when it has not heard it for `max(3 × heartbeat_s, heartbeat_s + 15)` seconds (20 s with the example `heartbeat_s` of 5), even if the bridge hangs with its connection up, and then shows `--`. If the bridge is killed while an alarm is live, it remembers that alarm in `state.json` and restarts with it as `NO DATA` until its data returns: the page does not switch and a dismissed banner stays dismissed. It also compares the unit tag in each reading with the one it was built for, and shows `--` after you change a unit on the Pi until you reflash. Night mode only follows a live bridge. Rebuild and reflash each display to get this; it needs bridge 0.9.0 or later. The bridge part (saving live alarms) is applied by the normal update, which restarts the bridge; to roll it back, install the previous VesselStack version. An alarm that was live at a crash and whose source never sends again (a Signal K notification Signal K no longer sends, a Home Assistant entity that no longer exists) stays `NO DATA` with no time limit; to forget it, run `sudo systemctl stop vesselstack-displays-bridge`, then `sudo rm /opt/vesselstack-data/displays-bridge/state.json`, then `sudo systemctl start vesselstack-displays-bridge` (see docs/DISPLAYS.md, "Lost alarms"). Notification and Home Assistant tiles now use the same link limit as the bridge, and the bridge writes `state.json` at most once every 5 s when only alarms clear.

The displays bridge uses the same rules as the MQTT notes under [MQTT access control](#mqtt-access-control): a malformed notification does not clear a latched alarm, a notification never heard stays `unknown`, and the emergency ordering was corrected.

See [Instrument displays (preview)](DISPLAYS.md) for setup, firmware, layouts, the pinned ESPHome version and limitations, and [display code layout](../displays/README.md) for the code layout.

Displays show a full-screen alarm banner by default when anything
counts towards the alarm summary; set `"ui": {"alarm_takeover": false}` in `displays.json` to turn it off, then
rebuild and reflash (`vesselstackctl display build ID`, `display flash ID`).

A null or invalid Signal K value, or a lost Signal K connection, turns the tile to a grey `--` at once, and warning and alarm colours are judged on the reading before it is rounded for display. An alarm never clears because its data stopped: the bridge keeps counting an item that was in alarm when its sensor went silent as a lost alarm in the alarm summary, so the banner stays up until a fresh reading or an explicit all-clear says otherwise. The bridge remembers lost alarms and its alarm counter across restarts in a small private state file under the data directory, a repeated old Signal K reading no longer keeps a dead sensor looking fresh, and the Fire and Flooding catalog entries show `--` until a source reports.

Four colour themes are available for each display: `classic` (the default), `high-contrast`, `daylight` and `ocean`. Pick one, then upload the firmware over Wi-Fi or USB:

```bash
sudo vesselstackctl display themes                  # list the themes
sudo vesselstackctl display set-theme helm daylight
sudo vesselstackctl display deploy helm --ota 192.0.2.50   # or --serial DEVICE
```

**Wi-Fi (OTA) updates have not been verified on hardware yet**; the first flash of a new display must be over USB, and USB is an equal option. A deploy can take 3-6 minutes (10-15 minutes the first time, about 3 GB free disk). **Before downgrading VesselStack, run `set-theme ID classic` on every display that has a theme:** older versions reject the unknown `theme` key and the displays bridge then exits. To put the previous firmware back, see [Deploy and rollback](DISPLAYS.md#deploy-and-rollback).

The Control Panel's **Displays** tab edits themes and pages, saves, applies to the screen and restores older settings ([Control Panel Displays guide](CONTROL_PANEL.md#displays)). The editor previews only as many values as the selected layout can hold when a draft temporarily exceeds its capacity; remove the extras or choose a larger layout before saving. Use **View preview** beside a page layout to jump to that page's existing preview. Suggested alarm limits are shown but never applied by default. For themes see [Themes](DISPLAYS.md#themes), and for the command-line catalog, `set-pages`, history and restore see [Data catalog](DISPLAYS.md#data-catalog) and [Editing pages, backups and restore](DISPLAYS.md#editing-pages-backups-and-restore).

## Quick start: one command on the Raspberry Pi

**Headless is the normal case: the Pi needs no screen, keyboard or browser.** On a
Raspberry Pi running 64-bit Raspberry Pi OS (or Debian) with internet access, SSH into
it from your laptop (use `ssh -t` so the installer can ask its questions on that
session), run the guided installer and answer the questions in the same terminal:

```bash
ssh -t YOUR_USER@BOAT_COMPUTER
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh | sudo bash
```

For an exact, checksum-verified installer, download the pinned 0.22.1
asset and its manifest before running it:

```bash
curl -fsSLO https://github.com/jclima/VesselStack/releases/download/v0.22.1/get-vesselstack.sh
curl -fsSLO https://github.com/jclima/VesselStack/releases/download/v0.22.1/get-vesselstack.sh.sha256
sha256sum -c get-vesselstack.sh.sha256
sudo bash get-vesselstack.sh
```

A specific release (for example the 0.11.1 pre-release, on a lab Pi) is selected explicitly with `VESSELSTACK_VERSION=0.11.1` or `--version 0.11.1`:

```bash
curl -fsSL https://github.com/jclima/VesselStack/releases/download/v0.11.1/get-vesselstack.sh | sudo VESSELSTACK_VERSION=0.11.1 bash
curl -fsSL https://github.com/jclima/VesselStack/releases/download/v0.11.1/get-vesselstack.sh | sudo bash -s -- --version 0.11.1
```

> [!NOTE]
> The pinned URL names the release explicitly, so it installs exactly the version in the URL,
> whatever GitHub marks as Latest. The form `https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh`
> follows GitHub Latest. See the [0.22.0 release notes](../CHANGELOG.md#0220---2026-12-30).
> For a boat, see the status note at the top of this page.

The installer checks the host before changing it. It may install Debian
prerequisites and, after asking, Docker Engine and Compose v2 from Docker's
official apt repository (signing-key fingerprint checked; details and undo steps are in
[the installation guide](INSTALLATION.md#quick-path-one-command)). It then downloads and
checksum-verifies the release, asks for boat and service settings, and offers a final review
before starting VesselStack. `sudo` is required because installation writes system packages,
services, and `/opt/vesselstack`; the questions explain each change. Secrets are generated or
entered without echo and are not printed in the review. **32-bit Raspberry Pi OS (armhf) is
refused**: Docker Engine v28 was the last release for it. Re-flash with "Raspberry Pi OS
(64-bit)" in Raspberry Pi Imager (VesselStack supports Raspberry Pi 4 and 5);
`dpkg --print-architecture` must say `arm64`.

(Or paste the command into a terminal on the Pi itself. No address is opened and no
tunnel is needed.) The questions are grouped in short sections, each with a plain-language
explanation and a sensible default in `[brackets]`: **Enter** accepts the default, **?**
explains the question, **b** goes back one question, and a final review screen lists every
choice (never any secret) with *save*, *edit a section* and *quit*. A short example is in
[the installation guide](INSTALLATION.md#quick-path-one-command). At the end the
installer prints the Grafana, Home Assistant and Boat Chat addresses, the command that shows
the Boat Chat access token, and the SSH tunnel command for the Control Panel. Everything
printed at the end is information only: nothing in the install needs a browser, and nothing is
opened for you.

For a boat with no internet, prepare the release and offline bundle in the lab and follow the
[offline deployment path](DEPLOYMENT.md#simple-path-one-command).

Maintainers: how releases are built and signed is in the
[release checklist](DEVELOPMENT.md#release-checklist).

**No prompts at all** (scripts, a Pi without a terminal, repeatable installs):

```bash
# defaults, plus the settings you name (repeat --set; names as in vesselstack.example.env)
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh \
  | sudo bash -s -- --yes --set BOAT_NAME=Foo --set SOCKETCAN_ENABLE=true
# every question's own default answer, nothing asked
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh | sudo bash -s -- --defaults
# a ready-made vesselstack.env (optionally with --set overrides)
sudo bash get-vesselstack.sh --yes --config ./vesselstack.env --set BOAT_NAME=Foo
```

`--yes` answers yes to every question (Docker installation, final confirmation, upgrade of
an installed system) and takes the settings from `--config`, then `--set`, else the
defaults. `--defaults` gives every question its own default instead: it installs Docker
and VesselStack on a fresh Pi, but leaves an installed system alone (the upgrade question
defaults to no) and never removes conflicting Docker packages. With neither, and no
terminal to ask on (for example `curl | sudo bash` over `ssh` without `-t`), the installer
stops before changing anything and lists these options.

If you run the guided installer with `--web-wizard`, return to its terminal after saving in the browser. The installer picks up the configuration and continues there.
The browser wizard starts from the installer defaults for a first install; on an existing installation, use Control Panel **Settings** for input and network edits so the saved configuration remains the source of truth.
Refresh the same tab to resume your draft. Enter passphrases again under
**Who can open it**. You can skip only optional passphrases. Saving clears the
draft. If the link expires, open the new link from the terminal.

### Headless Raspberry Pi: open the panel from your laptop

Use Raspberry Pi Imager to prepare **Raspberry Pi OS Lite (64-bit)**. In its
customization screen, set a hostname, username, password and Wi-Fi details, and
turn on SSH. Boot the Pi, then connect once from your laptop with
`ssh -t YOUR_USER@BOAT_COMPUTER` (use the Pi's router-assigned IP if the name does
not resolve). You do not need a screen, keyboard or SSH tunnel on the Pi.

Run the guided installer in that terminal. Under **Who can open the Control Panel?**,
keep **Devices on your boat network** (the default) and, if you like, choose a boat code.
Then open the address the installer prints on your laptop. Plain HTTP is not encrypted; see
[Daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes).

For a panel limited to **This computer only**, run the tunnel command the installer prints.

```bash
ssh -L 8780:127.0.0.1:8780 YOUR_USER@BOAT_COMPUTER
```

Open `http://127.0.0.1:8780` and [sign in](CONTROL_PANEL.md#sign-in). To change access
after installation, run the following commands on the boat computer.

```bash
sudo vesselstackctl panel-access lan
sudo grep '^CONTROL_PANEL_TOKEN=' /opt/vesselstack/config/control-panel.env
```

To leave easy sign-in, run `sudo vesselstackctl access strict`, then
`sudo vesselstackctl panel-access local`. Strict sign-out revokes Control Panel
and Boat Chat devices and pairing links before it reports success. If a revoke
or Boat Chat passphrase sync fails, the pending marker remains, the installation
is incomplete and the affected APIs answer HTTP `503`. Rerun the same installer
to complete an installation failure. For a CLI failure, rerun
`sudo vesselstackctl access strict`; `devices revoke-all` alone does not clear
the marker. Staying on easy sign-in instead (`sudo vesselstackctl access easy`,
or an install that finds easy recorded) signs every device out before it clears
the marker. Do not delete the marker by hand.

The command restarts only the Control Panel. It preserves its token and port and
does not change any other service's listener or firewall rules. Use the address it
prints; `0.0.0.0` is a listen setting, not a browser address. Check the current
setting with `sudo vesselstackctl panel-access`. To undo network access:

```bash
sudo vesselstackctl panel-access local
```

For unattended **fresh installs**, `--panel-lan` is shorthand for
`--set CONTROL_PANEL_HOST=0.0.0.0`. Combine it with `--set LAN_ACCESS=local` to keep
the preset-managed dashboards and databases local. `LAN_ACCESS=local` does not
restrict Signal K's host-networked listener; see the network limitations below.
The panel option alone leaves every other network setting unchanged. For upgrades,
use `panel-access lan` after updating instead of passing configuration overrides
to the installer.

Network access binds the panel to **all IPv4 interfaces**. Use it only on a trusted
lab or boat network. You still need to sign in. Plain HTTP does not encrypt
administration traffic. Do not forward this port from the internet. The firewall drops new
connections to the panel port that arrive on the untrusted interface (`VESSELSTACK_UNTRUSTED_INTERFACE`) in
both modes; the default mode has no allow rule for it, and in strict mode only a port listed in
`VESSELSTACK_FIREWALL_ALLOW_TCP` gets through. Reach the panel over a trusted interface; setup never silently
opens firewall ports. Local-only (SSH tunnel) is the default and the recommendation.

The guided installer explains each step in plain language and asks before it
does anything beyond installing ordinary Debian packages:

1. Checks for Linux and root access. It checks the operating system and processor and warns about unsupported systems.
2. Checks disk space, memory and internet access, and detects an
   existing installation (an existing install is **never overwritten silently**: it
   is offered the built-in `vesselstackctl update` upgrade, with its backup);
3. Installs the packages VesselStack needs with `apt-get` (`ca-certificates curl jq
   openssl python3 python3-venv rsync tar gzip`; no `git`) and, if Docker Engine or
   the Compose v2 plugin is missing, **asks** before adding Docker's official apt
   repository (key fingerprint checked) and installing `docker-ce docker-ce-cli
   containerd.io docker-buildx-plugin docker-compose-plugin` (details and undo steps in
   the Docker box above; conflicting unofficial packages are only removed after you
   confirm, 32-bit Raspberry Pi OS is refused);
4. Downloads `vesselstack-<version>.tar.gz` and its `.sha256` from the GitHub
   release, verifies the checksum, refuses unsafe archives (absolute or `..` paths,
   links, devices, setuid bits) and unpacks to `/opt/vesselstack-release/<version>`,
   owned by root and not writable by others;
5. Asks the configuration questions **in the terminal** (the terminal wizard,
   `vesselstack-wizard.py --cli`, the default). It reads your answers from the terminal
   (`/dev/tty`, so the piped `curl | sudo bash` form works), validates every answer
   immediately, and offers sections for the boat (name, type, units, timezone detected
   from the system, optional and private MMSI, call sign, length and beam), Signal K
   (docker, existing or native; docker recommended), NMEA 2000 / CAN (`SOCKETCAN_ENABLE`,
   interface, bit rate and the home-lab virtual-CAN option `VESSELSTACK_CAN_CREATE_VCAN`),
   AIS, Home Assistant (URL, optional hidden token), Boat Chat provider (default `local`)
   and Telegram, the firewall (untrusted interface, enable, strict mode, allowed ports),
   raw-data retention (`INFLUXDB_RAW_RETENTION`; empty means 30 days on a new install and no
   change to an existing database) and who can reach the dashboards (`local`, `dashboards`
   or `all`; see "Reaching VesselStack from other devices"). Ports, container and bucket
   names, folders, the service account and the generated secrets sit behind "Advanced
   settings? [y/N]". Passwords and tokens default to being generated during installation, are
   read without echo when you do type one and are never printed or logged. It never turns
   hardware on by itself. The terminal wizard has no network surface. The optional browser
   wizard (`--web-wizard`) serves loopback only and cannot be combined with `--config`,
   `--set` or `--defaults`. How the wizards validate, stage and install the file is described
   in [Development: wizard internals](DEVELOPMENT.md#wizard-internals);
6. Shows a summary of the chosen configuration (no secrets), asks for confirmation,
   runs `install.sh --dry-run`, then `install.sh --start`, then `vesselstackctl
   doctor`, and prints `vesselstackctl urls` plus, as plain text, the service
   addresses to use from another computer (host name or IP), the command that shows
   the Boat Chat access token and either the panel network address or its local-only access hint
   (information only), where the generated tokens are stored and the next steps.
   If missing owner accounts are the only failed check, the installer exits with
   status `0`. Complete the [first sign-in steps](GETTING_STARTED.md) immediately.
   Other health failures still give status `3` after a retry.

Options (`sudo bash get-vesselstack.sh --help`):

- `--yes`: ask nothing, answer yes.
- `--defaults`: ask nothing, use each question's default.
- `--panel-lan`: share only the panel listener on a fresh install.
- `--set KEY=VALUE` (repeatable): set one setting. Avoid secrets here, they would show in the
  process list: leave them to be generated.
- `--config FILE`: use an existing `vesselstack.env` (`--no-wizard --config FILE` is the same).
- `--cli` / `--terminal`: the default terminal questions.
- `--web-wizard`: the optional browser wizard.
- `--version X.Y.Z`: the release to install.
- `--offline --bundle DIR [--tarball FILE]`: no internet, see
  [Offline install](#offline-install-no-internet-on-the-boat).
- `--sha256 HASH`: pin the tarball to a checksum you obtained elsewhere.
- `--dir DIR`: where releases are unpacked.
- `--wizard-port N`: the port for the browser wizard (browser wizard only).

`--set` values are checked early for shape and
fully (key, characters, enum, ranges) by the wizard before `install.sh` runs; an unknown
key or invalid value stops the installer without installing anything (Debian packages
and Docker may already have been installed by the earlier steps; re-running is safe).
`--set` cannot change the configuration of an installed system (an upgrade keeps it).
With a saved configuration from an earlier run, `--yes` and `--defaults` reuse it and
`--set` is applied on top of it (the old file is kept as `vesselstack.env.previous`).

Re-running is safe: finished steps are reported
and skipped, an already installed version reports "nothing to do", and an installation or update that did not finish is continued from where it stopped (see [An installation or update did not finish](#an-installation-or-update-did-not-finish)). The bootstrap also finds an installation at a custom root by reading the installed `vesselstackctl` (`sudo` does not pass `VESSELSTACK_ROOT`). Rollback of this
installer change: use the previous release's `get-vesselstack.sh`; nothing else changed. On an
installed system, add `--version` with the installed release or a newer one, because downgrades
are refused.

**What `curl | sudo bash` trusts.** It runs a script downloaded from GitHub as
root. You are trusting GitHub, TLS (the script enforces HTTPS with TLS 1.2+ for the
downloads) and the VesselStack release you fetch it from. The tarball's `.sha256`
is published in the *same* release, so it protects against corruption and partial
downloads but not against a compromised release or account: compare the printed
sha256 with the one on the GitHub release page, or pass `--sha256`. The whole
script is wrapped in functions and ends with a single `main "$@"` call, so a
truncated download cannot half-run. If you prefer to read it first (recommended):

```bash
curl -fsSLO https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh
curl -fsSLO https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh.sha256
sha256sum -c get-vesselstack.sh.sha256
less get-vesselstack.sh
sudo bash get-vesselstack.sh
```

The script is `scripts/get-vesselstack.sh` in this repository; each release ships
a copy with that release's version baked in as the default, plus
`get-vesselstack.sh.sha256`. Rollback: nothing outside the listed changes is
touched; `sudo vesselstackctl stop` stops the services and the README's
[uninstall](#stopping-or-removing-services) and restore sections cover the rest.
Releases are unpacked next to each other and never deleted; remove
`/opt/vesselstack-release/<version>` yourself when you no longer need it.

## Advanced: manual guided installation

Prefer to run each step yourself? After installing the OS and Docker prerequisites
from the end-to-end guide:

```bash
git clone https://github.com/jclima/VesselStack.git
cd VesselStack
git checkout v0.12.0                    # the pinned release example
python3 vesselstack-wizard.py --cli     # terminal questions (no browser)
# python3 vesselstack-wizard.py        # or the optional browser wizard
```

The terminal wizard (`--cli`) asks in the terminal and writes `vesselstack.env`; add
`--defaults` and `--set KEY=VALUE` to configure without questions, `--base FILE` to start
from an existing file, and `--validate FILE` to check an existing env file with the wizard's
rules (exit 0 if valid, 1 otherwise, no server started). The browser wizard asks three questions and shows a review.
Choose **Your boat**, **Where your data comes from**, **Who can open it** and
**Review** in order. **Back** keeps your choices. **Continue** needs the address token.
It prints a per-run
loopback address of the form `http://127.0.0.1:PORT/#token=...`; open that exact address, on
the Pi or through an `ssh -L` tunnel. Both wizards write a private `vesselstack.env` and
change nothing else: no boot firmware, firewall rules, marine wiring or services. The browser
wizard's options, token handling and request protections are described in
[Development: wizard internals](DEVELOPMENT.md#wizard-internals). When the browser wizard
saves the file, its last page shows the commands to run next (a `--dry-run` check, then
`--start`, then `sudo vesselstackctl doctor`) and the wizard may then stop by itself, which is
expected. Run `sudo ./install.sh --config vesselstack.env --dry-run` and `--start` as described
in the sections below. See the steps in [Getting started](GETTING_STARTED.md#the-optional-browser-wizard).

Rollback: delete the generated `vesselstack.env`; if a browser-wizard run was killed with
SIGKILL, remove its temporary account with `sudo userdel vesselstack-wizard`.

> [!WARNING]
> VesselStack is not certified navigation, collision-avoidance, engine-control,
> alarm, or life-safety equipment. Maintain independent marine instruments and
> alarms. Never depend on this software as the sole source of safety data.

## Before and after installation

Before installation, decide where the Pi will live, how it will be powered,
and whether its data disk and backups are separate from the boot media. If you
connect to NMEA 2000, confirm the bus is correctly powered and terminated and
that you have chosen the interface and its power source deliberately
(an isolated interface is preferred (safest); a non-isolated one such as the
PiCAN-M works with caveats, see docs/BOM.md). Commission on the bench first.

After installation, use the printed URLs from a trusted local device, run
`sudo vesselstackctl doctor`, and confirm the dashboards show the signals you expect.
Keep the generated credentials per host, back up to a separate device (turn on scheduled
backups with `VESSELSTACK_BACKUP_SCHEDULE`, see [Scheduled backups](#scheduled-backups), or run
`sudo vesselstackctl backup` yourself), and test restoring one before relying on the system. Read the deployment guide
before carrying an update to a boat without internet access.

## Upgrading to 0.9.0

Read this before updating an installed system. Update from [Updating](#updating) with a backup on a
mounted external drive while in harbour. The installer takes a verified backup first.
The background restore, the recovery at boot after a power loss and the new display
firmware have not yet been run on a real boat computer or display: keep the pre-update backup and try a
restore in harbour before you rely on it.

0.9.0 was published as a pre-release on 2026-11-16
and cannot be installed with Docker Compose older than 2.35 (Debian's packaged 2.26.1 is one): the
installer's check stopped with no reason shown and nothing was changed. 0.9.1 fixes that, and everything
below applies to an update to 0.9.1 or newer from 0.8.0 or earlier; from 0.9.0 there is nothing extra to do. See
["Compose template validation failed"](#compose-template-validation-failed).

**What you must know or do**

- **Use the full installer.** Upgrade from 0.8.0 (or 0.7.x) with `get-vesselstack.sh` or
  `vesselstackctl update`, so shared modules, configuration and services are updated together. The
  application-only updater is not enough for this release.
- **The hardware watchdog is armed by default on a Raspberry Pi** that has `/dev/watchdog`
  (`VESSELSTACK_WATCHDOG=auto`). To opt out, set `VESSELSTACK_WATCHDOG="false"` in `vesselstack.env`
  and rerun the installer. The journal size cap defaults to `200M`. See
  [Unattended operation and power](#unattended-operation-and-power).
- **`vesselstackctl status` shows `attention` for a failing timer component.** When the timer of the
  telemetry indexer, telemetry sample or alerts is active but its service failed its last run, the line
  says `attention (last run of ... failed)` with a WARN naming `journalctl -u <service>`; this does not
  change the exit status. `scripts/prepare-offline-bundle.sh` now keeps the bundle it has written.
- **The telemetry sample retries after a failure.** `vesselstack-telemetry-sample.service` retries every
  30 s for about 2-3 minutes (`Restart=on-failure`, at most 4 starts in 5 minutes; each failed attempt can
  spend about 15 s on Signal K timeouts before the 30 s wait), which covers Signal K
  still starting when the timer first fires 30 s after boot. While it waits to retry, `status` does not
  show `attention`; if every retry fails, the unit stays `failed` (systemd keeps `Result=exit-code`, not
  `start-limit-hit`, after an automatic restart hits the limit) and the WARN above appears until the
  next timer run succeeds. Needs systemd 244 or newer (Debian 12 has 252). To check after a reboot:
  `systemctl status vesselstack-telemetry-sample.service`. Rollback: remove the `Restart=`,
  `RestartSec=` and `StartLimit*` lines from the unit and run `sudo systemctl daemon-reload`.
- **`vesselstackctl status` exits non-zero while an installation or restore is unfinished.** A script of
  your own that checks it sees a failure in that state. While a restore is unfinished, commands that
  change the system and the installer refuse to run, and the Control Panel, a browser-started update and
  the boat profile command report that VesselStack is busy (see [If a restore is interrupted](#if-a-restore-is-interrupted)).
- **The first update into 0.9.0 runs on the old Control Panel.** The unfinished-update notice and the
  **Finish this update** button apply from the next update on.
- **Restoring a backup made before 0.9.0** turns off the features that version does not have, for
  example scheduled backups and Telegram alerts, and lists them after "Restore completed". They stay
  off until you update again.
- **The marine essentials bundle needs internet.** It downloads about 64 MB of npm packages.
  `--offline` installs skip the Signal K data path step. Tailscale is installed from Tailscale's apt
  repository and is not in the offline bundle.
- **A scheduled backup stops the whole stack while it runs.** The backup drive needs room for
  `VESSELSTACK_BACKUP_KEEP` plus one archives of that kind made by this computer, plus any other copies
  on the drive (see [Backup retention](#backup-retention)).
  Scheduled backups stay off when you upgrade.
- **Telegram alerts.** If you turned on the old "Send alerts to Telegram" switch expecting boat
  alerts, you were not receiving any: turn on "Boat alerts to Telegram" (`ALERTS_ENABLE`). If
  `ALERT_BILGE_ENTITY` or `ALERT_SHORE_POWER_ENTITY` is set without a valid `HOME_ASSISTANT_TOKEN`,
  new alert messages and `/fail` heartbeats appear: set the token in Control Panel settings.
- **A restore runs in the background and is recovered at boot.** `vesselstackctl restore` hands the
  swap to the unit `run-vesselstack-restore`, so a closed terminal does not interrupt it; re-attach
  with `sudo vesselstackctl restore --status --follow`, or use `--foreground` for the old behaviour.
  The installer adds `boot-vesselstack-restore.service` (enabled), the script
  `/usr/local/lib/vesselstack-recovery/restore-boot` and `/etc/vesselstack-recovery.conf`. After a
  power loss during a restore, the next boot rolls it back; set `VESSELSTACK_RESTORE_AT_BOOT="hold"`
  to only record what it found. Services still start before the recovery stops them. See
  [Recovery at boot](#recovery-at-boot).
- **Signal K and AIS-catcher may move to this release's versions at the first update.** An older
  installer wrote their versions into your settings file. The first update to 0.9.0 clears a
  `SIGNALK_VERSION` or `AIS_IMAGE` that it wrote, with one line telling you, so both follow the
  release from now on. A value you chose yourself is kept. To keep a specific version, set it in
  the settings file and rerun the installer (see [Component versions](#component-versions)).
- **Displays** need a rebuild and reflash to get the alarm banner and the other firmware changes:
  `vesselstackctl display build ID`, then `display flash ID`, or **Apply to screen** in the Control
  Panel. The new firmware needs this release's bridge; the bridge changes apply when the update
  restarts the bridge. See [Instrument displays (preview)](#instrument-displays-preview). Anything outside VesselStack that reads the retained
  `bridge/status` (for example a Node-RED flow) must read `bridge/service` or listen for the heartbeat.
- **Boat Chat** answers use new wording and units. Cached summaries keep the old text until they
  refresh.
- **If you ran an unreleased `main` build,** delete `config/node-red/settings.js` as root and rerun the
  installer to pick up the dashboard sign-in.

Database changes are additive columns only; historical samples without verified source timestamps
remain excluded from inferred-energy calculations. The [changelog](../CHANGELOG.md#090---2026-11-15)
lists everything else that changed.

**Coming from 0.6.x or 0.7.x.** The notes for those releases (a `BOAT_UNITS=nautical` setting, a backup
drive that is not mounted, Homepage replacing Heimdall, and a shell error after updating to 0.6.3) are
in [Upgrading from 0.6.x or older](UPDATING.md#upgrading-from-06x-or-older). The Control Panel
checks a few settings as you save. The timezone must be a valid IANA name such as `Europe/Lisbon`
(some legacy aliases such as `US/Eastern` may be rejected on newer systems where they moved to the
`tzdata-legacy` package). Boat length must be more than 0 and at most 500, beam more than 0 and at
most 100 (plain numbers in metres, no units), and CAN speed a whole number from 10000 to 1000000.
The checks apply only to fields you edit, so an existing saved value you do not touch is never
rejected or cleared; errors appear next to the field.
If an update newly preloads the pinned plugin into an already-running Signal K
container, the installer restarts that container so the plugin loads; an existing preloaded copy is
never overwritten. Plan for a short gap in Signal K data. Unauthenticated loopback settings writes
need a local `Host` name: reach Boat Chat through `127.0.0.1` or `localhost`, or send the token.

**Verify after updating**

```bash
cat /opt/vesselstack/config/installed-version     # 0.9.1
sudo vesselstackctl doctor --wait                 # RESULT healthy (see note below)
sudo vesselstackctl status
```

Home Assistant can take a minute or two to start after an update, and a plain `doctor` run during that time
fails on its health probe. `doctor --wait [SECONDS]` (default 180, allowed 1 to 3600) re-checks only the service
health every 5 seconds until it is healthy or the time is up, then runs the full `doctor` once and returns its
result; a bad value exits 2, and plain `doctor` behaves as before.

`doctor` now reports `RESULT attention required` while Signal K (Docker mode) or Home Assistant has no owner
account, or Signal K security is off; run `sudo vesselstackctl claim` (see
[Complete first-run setup](#9-complete-first-run-setup)). Open Boat Chat and the Control Panel, and confirm the dashboards show live values. Then check
`systemctl is-enabled boot-vesselstack-restore.service` (`enabled`) and
`cat /etc/vesselstack-recovery.conf` (`MODE=rollback`). If you use displays, reflash each one and
check that the banner says `NO DATA` when you stop the bridge during an alarm (the
[hardware bring-up checklist](DISPLAYS.md#hardware-bring-up-checklist-waveshare-esp32-s3-touch-lcd-28c)
has the steps).

**Rollback.** Downgrades are refused (`Downgrade from 0.9.1 to ... is not supported`). Restore the
verified pre-update backup instead:

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

The restore keeps the previous trees as `*.pre-restore-STAMP` until you delete them (see
[Backups](#backups)). To turn one feature off without restoring, change its setting and rerun the
installer:

- `ALERTS_ENABLE=false` (or `systemctl disable --now vesselstack-alerts.timer`).
- `NODERED_ENABLE=false` (data in `${VESSELSTACK_DATA}/node-red` is kept).
- `SIGNALK_MARINE_BUNDLE=false`.
- `VESSELSTACK_WATCHDOG=false`, `VESSELSTACK_JOURNAL_MAX_USE=off` and `VESSELSTACK_BACKUP_SCHEDULE=off`.
- `SIGNALK_DATAPATH_AUTOCONFIG=false`, then follow [Signal K and InfluxDB](#signal-k-and-influxdb) to
  remove the plugin configuration and the `vesselstack-signalk-writer` token.
- `sudo vesselstackctl remote disable --purge` for Tailscale.
- `"ui": {"alarm_takeover": false}` for a display in `displays.json`, then rebuild and reflash it.
- `VESSELSTACK_RESTORE_AT_BOOT="hold"` (or `sudo systemctl disable boot-vesselstack-restore.service`)
  for the recovery at boot, and `--foreground` to run a restore in your terminal.
- `sudo vesselstackctl display flash ID --previous` for the previous display firmware. Do this on
  every display if you roll the Pi back below 0.9.0, because the new firmware needs this
  release's bridge.

## What VesselStack installs

| Component | Purpose | Default address |
|---|---|---|
| Home Assistant | Automations, dashboards, notifications | `http://HOST:8123` |
| InfluxDB 2.9 | Time-series storage | `http://HOST:8086` |
| Grafana 13 | Historical dashboards | `http://HOST:43000` |
| Prometheus | Infrastructure metrics | `http://HOST:9090` |
| Mosquitto | Authenticated MQTT broker | `HOST:1883` |
| Homepage | Boat front door: tiles for every enabled service | `http://HOST` |
| Boat Chat | Telemetry-backed diagnostic assistant | `http://HOST:8765` |
| Control Panel | Component installation, configuration, and lifecycle | `http://127.0.0.1:8780` |
| Displays bridge (opt-in, `DISPLAYS_ENABLE=true`) | Publishes configured Signal K instruments to MQTT for instrument displays | systemd service `vesselstack-displays-bridge`; no listener |
| Node-RED (opt-in, `NODERED_ENABLE=true`) | Visual flow automation with the editor behind a sign-in; pre-wired to MQTT and read-only InfluxDB; see [Node-RED (optional)](#node-red-optional) | `http://HOST:1880` |
| Signal K (opt-in, `SIGNALK_MODE=docker`, pinned `v2.27.0`; or `native`) | Boat data server | `http://HOST:3000` |
| Marine NMEA 0183 (opt-in, `SIGNALK_MARINE_BUNDLE=true`) | Signal K data as NMEA 0183 sentences for chartplotter apps; no password | `HOST:10110` (TCP) |
| AIS-catcher (opt-in, `AIS_ENABLE=true`) | AIS receiver with a web page and a TCP output | `http://HOST:8100` and `HOST:5011` (defaults; both ports follow `VESSELSTACK_WEB_BIND_ADDRESS`) |
| Node Exporter (opt-in, `NODE_EXPORTER_ENABLE=true`) | Private host metrics that Prometheus reads | no published port |

The installer generates credentials, renders a pinned Docker Compose stack,
creates a confined systemd service for Boat Chat, creates configurable InfluxDB
buckets, provisions the one-minute downsample task expected by Boat Chat,
provisions Grafana datasources and the system-health and boat-overview dashboards, and installs the
`vesselstackctl` lifecycle command. It also installs a local-first, token-
authenticated Control Panel that can inspect and operate every managed
container and host service, edit redacted configuration, check the setup, save and apply
settings, create backups, and check for and install release updates.

The release defaults for all container tags are pinned and checked for Linux ARM64
availability; VesselStack does not rely on floating `latest` tags. You can set a different
version for each component (an expert setting, see "Component versions" below).

The installer supports an existing Signal K server, an opt-in
pinned Signal K container, or an opt-in pinned native Signal K installation. It
also provides hardware-probed SocketCAN and AIS-catcher modules. Hardware
modules remain disabled unless explicitly configured. It also includes generic
Home Assistant alert/dashboard templates and an optional untrusted-interface
firewall policy.

## Supported platform

- Raspberry Pi 4/5 with Raspberry Pi OS 64-bit, or Debian/Ubuntu with systemd
- At least 4 GB RAM; 8 GB recommended for the full stack
- SSD or NVMe storage strongly recommended
- Docker Engine with Docker Compose v2. This release is checked with real Compose from 2.10.2 through the
  current release, including 2.26.1 (the version Debian packages). The installer prints the version it
  found and warns, without stopping, about an older one
- Python 3 with `venv`
- Existing Signal K server or a selected VesselStack Signal K install mode
- Dedicated non-root service account

Installation downloads container images and a Python dependency, so temporary
internet access is required.

## Before installation

1. Back up existing Home Assistant, InfluxDB, Grafana, MQTT, and Signal K data.
2. Confirm ports `80`, `443`, `1883`, `8086`, `8123`, `8765`, `8780`, `9090`,
   and `43000` are free. Port `8780` is on the boat network in easy sign-in mode. Two optional features add
   `1880` (Node-RED, bound to this device only by default) and `10110` (NMEA 0183 from the
   marine essentials bundle).
3. If using `SIGNALK_MODE=existing`, confirm Signal K responds:

   ```bash
   curl -fsS http://127.0.0.1:3000/signalk
   ```

4. Put `/opt/vesselstack-data` on SSD/NVMe storage.
5. Do not deploy while underway or while relying on the computer for an anchor
   watch or alarm.

## 1. Install prerequisites

On Raspberry Pi OS or Debian/Ubuntu:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git jq openssl python3 python3-venv
```

Install Docker Engine and Compose v2 from Docker's official apt repository
(<https://docs.docker.com/engine/install/debian/> for 64-bit Raspberry Pi OS and
Debian), or let the one-line installer do it (see "Quick start" above).

```bash
sudo docker version
sudo docker compose version
```

Do not combine installation with a broad OS upgrade. Treat OS/kernel upgrades
as separate maintenance with a separate rollback plan.

## 2. Create the service account

The default configuration uses a locked `boat` account:

```bash
sudo useradd --system --create-home \
  --home-dir /var/lib/vesselstack \
  --shell /usr/sbin/nologin boat
```

If it already exists, keep it and set `VESSELSTACK_USER` accordingly. It does
not need membership in the `docker` group.

## 3. Download VesselStack

```bash
git clone https://github.com/jclima/VesselStack.git
cd VesselStack
```

To work from the 0.12.0 release, check out its tag:

```bash
git fetch --tags
git checkout v0.12.0
```

`v0.9.0` adds the restore recovery journal, unattended-operation settings, Telegram alerts, Tailscale remote access, Node-RED and the marine essentials bundle; see the [CHANGELOG](../CHANGELOG.md). Once
the signed release tag exists, verify it yourself (needs `ssh-keygen`, which ships
with OpenSSH):

```bash
git fetch --tags
scripts/verify-release-tag.sh v0.12.0
# maintainers and owners: also bind the tag to the commit you recorded when it was built
# (the full 40-character SHA from your release notes, not one read back from the tag itself)
scripts/verify-release-tag.sh v0.12.0 .github/allowed_signers "$RECORDED_COMMIT"
# equivalent plain git command:
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile=.github/allowed_signers verify-tag v0.12.0
```

The script prints the signer and key fingerprint, and exits non-zero for an unsigned,
lightweight or wrongly signed tag. The release key fingerprint is
`SHA256:01UcXtAoMkJ7zfQ2n7gIc4fUjPa3+0BVvHJ2VHIuTIw`. Older tags (`v0.5.x`) are unsigned and
fail this check by design.

**Release archives.** The `.sha256` file next to a release archive only proves the download is intact, not who made
it. A release may also carry a detached SSH signature, `vesselstack-X.tar.gz.sig`. Check it with the script and
`.github/allowed_signers` from a trusted clone (not from the archive you are checking):

```bash
scripts/verify-release.sh vesselstack-X.tar.gz
```

Exit status `0` means the signature is valid, `2` that there is no signature (the `.sha256` then only proves
integrity), `1` that verification failed (do not install), and `64` a usage error. The maintainer signs locally with
`ssh-keygen -Y sign -f <key> -n vesselstack-release vesselstack-X.tar.gz`; CI never signs. The installer preflight
prints a one-line reminder about `verify-release.sh` and `verify-release-tag.sh`. The release key's entry in
`.github/allowed_signers` allows `namespaces="git,vesselstack-release"`, so the same key verifies both signed tags
and signed archives. An allowed-signers file that lists the key with `namespaces="git"` only (as older copies of
the `docs/DEPLOYMENT.md` examples wrote) fails every archive check with exit `1`; add `vesselstack-release` to it.

## 4. Configure the vessel

```bash
cp vesselstack.example.env vesselstack.env
chmod 600 vesselstack.env
nano vesselstack.env
```

| Setting | Description |
|---|---|
| `BOAT_NAME` | Name displayed by Boat Chat |
| `BOAT_TYPE` | Vessel make/model or general type |
| `BOAT_MMSI`, `BOAT_CALLSIGN` | Optional identity fields |
| `*_PORT` | Host ports for Grafana, the Homepage front door (`HOMEPAGE_PORT`, default 80), InfluxDB, Prometheus, MQTT, and AIS |
| `VESSELSTACK_DATA_BIND_ADDRESS` | IPv4 address InfluxDB and Prometheus publish on, and MQTT when `MQTT_BIND_ADDRESS` is empty; default `127.0.0.1` (this device only) |
| `MQTT_BIND_ADDRESS` | IPv4 address the MQTT port publishes on. Empty means the same as `VESSELSTACK_DATA_BIND_ADDRESS`; the installer writes the effective value (loopback by default). For displays, set it to the Pi's LAN address (for example `192.0.2.20`) and rerun the installer, so displays reach MQTT without exposing InfluxDB or Prometheus (this replaces the earlier advice to change the data bind address) |
| `HOMEASSISTANT_BLUETOOTH` | `auto` (default), `true`, or `false`. Gives Home Assistant a filtered connection to the host Bluetooth adapter. See [Bluetooth for Home Assistant and Signal K](#bluetooth-for-home-assistant). |
| `SIGNALK_BLUETOOTH` | `auto` (default), `true`, or `false`. Lets BLE plugins in VesselStack-managed Docker Signal K use the host adapter through BlueZ. |
| `HOMEASSISTANT_WYZE` | `true` (default) preloads a pinned Wyze custom integration on online installs. Connect your account in Home Assistant when you are ready. |
| `HOMEASSISTANT_INFLUXDB` | `false` (default) or `true`: Home Assistant records its history in the InfluxDB bucket `homeassistant` that Boat Chat reads. Set by `sudo vesselstackctl ha-influx enable` / `disable`, not by hand: enabling needs a Home Assistant administrator's token, so the installer only checks it. See [Home Assistant history in InfluxDB](#home-assistant-history-in-influxdb-ha-influx) |
| `HOMEASSISTANT_BLUETOOTH_RECOVERY` | `false` (default) or `true`. Gives Bluetooth-enabled Home Assistant the `NET_ADMIN` and `NET_RAW` capabilities for full adapter management. These capabilities let the host-networked container change host networking. See [Bluetooth for Home Assistant and Signal K](#bluetooth-for-home-assistant). |
| `MQTT_TLS_ENABLE` | `false` (default) or `true`: adds a second Mosquitto listener with TLS and a per-install CA; see [MQTT access control](#mqtt-access-control) |
| `MQTT_TLS_PORT` | TLS listener port; default `8883` |
| `MQTT_TLS_BIND_ADDRESS` | IPv4 address the TLS port publishes on; empty means `MQTT_BIND_ADDRESS` |
| `MQTT_TLS_EXTRA_NAMES` | Extra comma-separated host names or addresses added to the broker certificate, besides the host name, `<hostname>.local`, the LAN IPv4 addresses and `127.0.0.1` |
| `VESSELSTACK_WEB_BIND_ADDRESS` | IPv4 address Grafana, Homepage and AIS-catcher's web (`8100`) and TCP (`5011`) ports publish on; default `0.0.0.0` (LAN dashboards), `127.0.0.1` to restrict |
| `HOMEASSISTANT_BIND_ADDRESS` | IPv4 address Home Assistant (host-networked, `8123`) listens on; default `0.0.0.0`. Any other value makes the installer manage one delimited `http:` block in `${VESSELSTACK_DATA}/homeassistant/configuration.yaml` (see "Reaching VesselStack from other devices"). Signal K has no equivalent setting |
| `BOAT_CHAT_ACCESS_TOKEN` | `GENERATE` (default) creates a random token, preserved on re-install; required for chat, status and data APIs |
| `INFLUXDB_CONTAINER_NAME` | Advanced override for existing/custom Compose deployments |
| `BOAT_TIMEZONE` | IANA timezone, such as `America/Los_Angeles` |
| `BOAT_UNITS` | `us_customary` or `metric` (the legacy value `nautical` is read as `metric`; case and surrounding spaces are ignored) |
| `VESSELSTACK_USER` | Existing non-root service account. The installer refuses a missing account or uid 0 before it changes anything, and warns when the account is in the `sudo` or `docker` group. The browser wizard refuses `root` as the service account name |
| `VESSELSTACK_UID`, `VESSELSTACK_GID` | Derived from the service account by the installer |
| `VESSELSTACK_ROOT` | Application path; default `/opt/vesselstack`. Must be absolute, use only letters, digits, `.`, `_`, `-` and `/`, contain no `..`, have no trailing slash and not be under `/home` or `/root` |
| `VESSELSTACK_DATA` | Persistent container-data path. Same character and location rules as `VESSELSTACK_ROOT`. Refused when it is `/` or one of `/var/lib`, `/srv`, `/opt`, `/usr`, `/etc`, `/var`, `/mnt`, `/media`, `/tmp`, `/boot`, `/dev`, or an existing non-empty folder that holds none of `influxdb`, `grafana`, `signalk` or `boat-chat` |
| `VESSELSTACK_BACKUP` | Backup destination; must be outside the application and data trees |
| `SIGNALK_MODE` | `existing`, `docker`, or `native` |
| `SIGNALK_VERSION` | Signal K version used by managed modes. Leave empty to follow the release default (`v2.27.0`); a 2.x value such as `v2.28.0` or `2.28.0` (used as written) keeps that version across updates. See "Component versions" |
| `AIS_IMAGE` | Full AIS-catcher image reference, such as `ghcr.io/jvde-github/ais-catcher:v0.71`. Leave empty to follow the release default; a value keeps that image across updates. A moving tag (`edge`, `latest`) or no tag is accepted but `doctor` warns. A trailing `@`, or any `@` not followed by a valid `sha256:` digest, is rejected by the shared version check (`common/component_versions.py`); saved from the Control Panel the value must also use the default image repository, `ghcr.io/jvde-github/ais-catcher` |
| `NODERED_VERSION`, `HOMEASSISTANT_VERSION`, `INFLUXDB_VERSION`, `GRAFANA_VERSION`, `PROMETHEUS_VERSION`, `NODE_EXPORTER_VERSION`, `MOSQUITTO_VERSION`, `HOMEPAGE_VERSION` | The version (image tag) of that container. Empty follows the release default; a value keeps that version across updates. See "Component versions" |
| `SIGNALK_URL` | Existing Signal K endpoint |
| `INFLUXDB_URL` | InfluxDB address used by Boat Chat and the alerts; default `http://127.0.0.1:8086` when absent |
| `HOME_ASSISTANT_URL` | Home Assistant address used by Boat Chat and the displays bridge; default `http://127.0.0.1:8123` when absent |
| `VESSELSTACK_UNTRUSTED_INTERFACE` | Network interface the firewall treats as untrusted; default `wlan0` when absent. 1-15 characters from letters, digits, `_`, `.`, `:` and `-`, not starting with `-` |
| `SIGNALK_VESSELTWIN_PRELOAD` | Managed Docker/native modes preload the pinned plugin when reachable (default `true`); unavailable optional packages warn and retry on a later run. The Homepage shows a connection guide link while this is `true`, including in existing mode or when the plugin is absent. Existing mode skips package installation. `false` hides the guide and skips future preloads without uninstalling. See [the connection guide](VESSELTWIN.md) and [release history](../CHANGELOG.md). |
| `SIGNALK_DATAPATH_AUTOCONFIG` | Managed Docker/native modes install `signalk-to-influxdb2` 2.3.0, add the NMEA 2000 provider and write the plugin's InfluxDB configuration (default `true`, see [Signal K and InfluxDB](#signal-k-and-influxdb)); existing mode ignores it, and `false` skips without removing anything |
| `SIGNALK_MARINE_BUNDLE` | Managed Docker/native modes only: NMEA 0183 on TCP 10110, anchor alarm, automatic logbook, KIP and Freeboard-SK tiles (default `false`, see [Marine essentials](#marine-essentials-optional)); existing mode ignores it, and `false` never uninstalls anything. |
| `HOME_ASSISTANT_TOKEN` | Optional long-lived token used by Boat Chat |
| `SOCKETCAN_ENABLE` | Opt in only after the CAN interface is present |
| `SOCKETCAN_INTERFACE`, `SOCKETCAN_BITRATE` | CAN device and NMEA 2000 bitrate (`vcan*` interfaces ignore the bitrate). The interface name must look like `can0` or `vcan0` (optional `v`, `can`, 1-3 digits); anything else is refused by the installer, the wizard and the Control Panel. When `vesselstack-socketcan.service` starts, it first takes the interface down (ignoring a missing or already-down interface) and then brings it up, so an interface that was already up is reconfigured with the configured bitrate and CAN traffic pauses briefly |
| `VESSELSTACK_CAN_CREATE_VCAN` | `true` creates a missing `vcan*` interface at boot (home-lab replay only; default `false`) |
| `AIS_ENABLE` | Opt in to the AIS-catcher Compose profile |
| `AIS_DEVICE` | USB bus or receiver device mapped into AIS-catcher. Must be a path under `/dev/bus/usb` or `/dev/serial/by-id/` |
| `AIS_CATCHER_ARGS` | Reviewed AIS-catcher receiver/output arguments |
| `INFLUXDB_ORG` | InfluxDB organization |
| `INFLUXDB_RAW_BUCKET` | Full-resolution Signal K data. The example file and the settings registry use `signalk`. Only when the key is missing from the settings file entirely does `install.sh` fall back to the legacy name `vesselstack_raw` |
| `INFLUXDB_HISTORY_BUCKET` | One-minute retained history. The example file, the wizard and the Control Panel use `signalk_1m`. Only when the key is missing from the settings file entirely does `install.sh` fall back to the legacy name `vesselstack_1m`, which earlier 0.x installs used. Boat Chat also defaults to `vesselstack_1m` when the variable is not set in its environment |
| `INFLUXDB_HOME_ASSISTANT_BUCKET` | Home Assistant history bucket |
| `INFLUXDB_AIS_BUCKET` | Short-retention AIS history bucket |
| `PROMETHEUS_RETENTION` | Prometheus metrics retention: `720h`, `30d` or `8w`; default `30d`; see "Prometheus data and retention" |
| `INFLUXDB_RAW_RETENTION` | Raw-bucket retention: `720h`, `30d`, `8w`, or `0` (forever). Empty (default) = `30d` on a new install and **no change** to an existing bucket; see "Raw data retention" |
| `*_PASSWORD`, `*_TOKEN` | Keep `GENERATE` for generated values; every generated secret is preserved from the installed config on re-runs |
| `INFLUXDB_READ_TOKEN` | Written by the installer: a read-only InfluxDB token (description `vesselstack-stack-reader`; read on orgs, DBRP mappings and each VesselStack bucket only). Grafana, Boat Chat and the alerts use it instead of the admin `INFLUXDB_TOKEN`. Kept across installer runs and `vesselstackctl update`: InfluxDB 2.9 no longer lists token values, so the installer proves the stored token is still the reader (it can read a bucket, cannot write and cannot list authorizations) and then changes nothing: no new token, no `vesselstack.env` or `boat-chat.env` rewrite, no Grafana recreation. It is replaced only when it is missing, rejected, can write or list, a bucket is added, or there is not exactly one `vesselstack-stack-reader`. If InfluxDB answers a check with a server error the token is left alone and the installer warns; rerun it once InfluxDB is healthy. Grafana is recreated when the token changes. If the token cannot be created or verified (InfluxDB down, 5xx, 429, network error) the installer never hands out the admin token and rewrites nothing: a stored read token is kept, a first install leaves it empty (Grafana, Boat Chat and the alerts cannot read InfluxDB until a later run succeeds), and an admin token stored by an earlier version's fallback is left in place until a good run replaces it. Grafana is not recreated for this. The installer warns and writes `config/.influx-read-token-fallback`; `doctor` then warns (skipped when InfluxDB is disabled) until you rerun the installer or `sudo vesselstackctl update` once InfluxDB is healthy. Rollback: none needed; remove the marker only after a successful run |
| `INFLUXDB_READY_TIMEOUT` | Seconds the InfluxDB bootstrap waits for InfluxDB to report healthy; default `120` |
| `VESSELSTACK_DISK_WARN_PERCENT` | `doctor` warns when a VesselStack filesystem is fuller than this; default `80` |
| `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED` | Empty (default), `true` or `false`; whether a backup may be written to a destination that is not a mounted drive; see [Backups](#backups) |
| `BOAT_CHAT_PROVIDER` | `local` works without an external LLM. Version 0.21.1 adds `anthropic`, `xai` and `openrouter` |
| `ANTHROPIC_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY` | Version 0.21.1. Secret keys for those providers; `claude_cli` can use the Anthropic key. Set in Boat Chat Settings, the Control Panel or `config/boat-chat.env`; the installer does not copy them from `vesselstack.env`. See [providers](../boat-chat/README.md#anthropic-xai-and-openrouter) |
| `BOAT_CHAT_AGENT_TOOLS` | Version 0.21.1. `off` (default), `read` or `propose` (also lets the model propose an automation while approved changes are on). See [Boat lookups](BOAT_CHAT.md#boat-lookups) |
| `AGENT_WRITE_ENABLE` | Version 0.21.1. `false` (default). Set by `sudo vesselstackctl agent-write enable` and `disable`, not by hand. See [Approved Home Assistant changes](BOAT_CHAT.md#approved-home-assistant-changes) |
| `AGENT_WRITE_LIMITED_LOADS` | No longer used from 0.22.0. Still accepted, with no effect; the installer prints a notice when it is `on`. Allow each heater under [Allowed heaters](BOAT_CHAT.md#allowed-heaters). 0.21.1 used it to permit heater approvals |

Approved changes, command line: `sudo vesselstackctl agent-write forget ID` (or `--damaged-store`), with `--statement "..."` when there is no terminal. Use it only after the power is cut at the breaker. Exit 30 the sentence was not given exactly, 31 no such installed change or the list is damaged, 32 the list is not damaged. A heater automation is deleted only when its switch reads `off`. `--damaged-store` lists every other VesselStack automation as kept. `sudo vesselstackctl agent-write confirm-off` exits 0 when every heater was last seen off or none is installed (this includes a rule being removed for acting on a temperature sensor), and 40 when one was not or that cannot be told; it then starts the write service again, unless the service is turned off. The Control Panel runs it before **Stop** and **Restart** of Home Assistant, **Stop all**, **Restart all** and every update. `confirm-off` and this hold are new in 0.22.0. The service stops with status 3 when a heater did not confirm off. See [When an automation cannot be removed](BOAT_CHAT.md#when-an-automation-cannot-be-removed).
| `BOAT_CHAT_AGENT_MAX_STEPS` | Version 0.21.1. 2 to 6 lookup steps for each question; default 6 |
| `BOAT_CHAT_AGENT_DESTINATION` | Version 0.21.1. The service and address you agreed lookups with. Written by Boat Chat or the Control Panel. Do not edit it |
| `BOAT_CHAT_DAILY_TOKEN_BUDGET` | Optional cap on answer-model tokens per boat-local day, whole tokens; empty or `0` turns it off; see [Boat Chat](#boat-chat) |
| `BOAT_CHAT_SHARE_IDENTITY` | `false` (default) withholds the boat’s MMSI and call sign from hosted models. `true` permits those identifiers and the boat’s name when web search is off. Boat coordinates and other vessels’ names are withheld from hosted models in either setting, as far as the [filters](BOAT_CHAT.md#answers-without-lookups) recognise them. Changed in Boat Chat Settings |
| `TELEGRAM_ENABLE` | Run the optional Telegram chat bot worker ("Ask Boat Chat from Telegram" in the Control Panel); requires its token and allowed chat IDs in Boat Chat Settings. It does not send boat alerts; those are `ALERTS_ENABLE` ("Boat alerts to Telegram"). The allow-list is checked before every command; a chat that is not allowed gets at most one reply per hour, and `/id`, `/start` and `/help` answer once.
| `ALERTS_ENABLE` and `ALERT_*` | Opt-in Telegram alerts, off by default; see [Alerts](#alerts) |
| `TELEMETRY_INDEXER_ENABLE` | Enable five-minute current/power sampling and thirty-minute history refreshes; a plain installer rerun on a running system stops these timers when off, and starts them when it finishes when on |
| `NODE_EXPORTER_ENABLE` | Optional private host metrics exporter; disabled by default; available in the wizard's advanced settings |
| `REMOTE_ACCESS`, `REMOTE_PANEL_SERVE` | `off` (default) or `tailscale`, and whether to publish the Control Panel on the tailnet (`true` by default); only record the choice, Tailscale is installed by `sudo vesselstackctl remote enable`; see [Remote access with Tailscale](#remote-access-with-tailscale) |
| `CONTROL_PANEL_HOST`, `CONTROL_PANEL_PORT` | Administration listener on `8780`; `0.0.0.0` in easy sign-in mode, loopback on a new strict install |
| `CONTROL_PANEL_ALLOWED_HOSTS` | Extra `Host` names the panel accepts (comma separated `name` or `name:port`); loopback and, in LAN mode, the machine's own names and addresses are always allowed |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Mosquitto administrator account; the username may contain letters, numbers, `.`, `_` and `-` (1-64), and a custom password must not contain `:` or leading/trailing whitespace |
| `DISPLAYS_ENABLE` | `false` by default; `true` adds the displays bridge and per-display MQTT accounts (see [MQTT access control](#mqtt-access-control)) |
| `DISPLAYS_BRIDGE_MQTT_USERNAME` | Bridge account name, 1-64 letters, numbers, dot, underscore or hyphen; default `vesselstack-bridge`; must differ from `MQTT_USERNAME` (the Control Panel rejects a collision when displays are enabled, and the installer preflight rejects it) |
| `DISPLAYS_SIGNALK_TOKEN` | Optional Signal K access token for the displays bridge, sent as `Authorization: Bearer`; leave empty to use `SIGNALK_READ_TOKEN`; must not contain line breaks or any other control character (the Control Panel and the installer both refuse them) |
| `SIGNALK_READ_TOKEN` | Optional secret: a read-only Signal K device token (three dot-separated parts) for VesselStack's readers when Signal K security is on and anonymous reads are off. Not in the Control Panel; set only by `sudo vesselstackctl signalk-token`. Rendered into `boat-chat.env`, `nodered.env` and the displays bridge (when `DISPLAYS_SIGNALK_TOKEN` is empty). See [Signal K read token](#signal-k-read-token) |
| `DISPLAYS_HA_TOKEN` | Optional long-lived access token of a dedicated Home Assistant user (a leaked token can operate every device in that Home Assistant; see [Home Assistant items](DISPLAYS.md#home-assistant-items)), used only by the displays bridge for Home Assistant items (`ha` in `displays.json`, see [Home Assistant items](DISPLAYS.md#home-assistant-items)); the bridge connects to `HOME_ASSISTANT_URL` (default `http://127.0.0.1:8123`). Stored only in the root-only 0600 `config/displays-bridge.env`, never logged; same rule as the Signal K token: no line breaks or other control characters. Different from `HOME_ASSISTANT_TOKEN` (Boat Chat) |
| Terminal wizard and `--set` | The `DISPLAYS_*` settings are asked under "Advanced settings" (the bridge user name and the two tokens only when displays are enabled; the tokens are hidden and optional) and can be set headless, for example `--set DISPLAYS_ENABLE=true`; they are kept when you re-run the wizard |

Never commit `vesselstack.env`. Generated secrets are stored in mode-600 files
under `/opt/vesselstack/config/` and are not printed.

**Settings file format.** Write one `KEY=value` per line. Comment lines start with `#`. Put a value that
holds spaces or `#` in double quotes; put a value that holds `$` or a backtick in single quotes, because
both are rejected inside double quotes. An unquoted `#` inside a value is rejected. `install.sh`, its preflight
and `scripts/migrate.sh` read the file with `common/env_file.py` without running it; the parser accepts only
this grammar. A file that breaks it stops the installer at preflight, before anything is changed, with
`Nothing was changed` and a message naming the line, the key (when the line has one) and an error code, never the
value, followed by a `To fix:` line that points back to this section. Check a file yourself
with `python3 -I common/env_file.py check vesselstack.env`. The wizard, the component-version code, the
boat-profile reader of `VESSELSTACK_GID` and the `doctor` grammar check use the same parser. The Control Panel,
Boat Chat (including the Telegram worker) and the alerts dispatcher keep their own readers, which a test
(`tests/test_env_readers_agree.py`) holds to the parser's results for every line the installer, wizard or panel
writes; `scripts/configure-nodered.py` and `scripts/configure-signalk-datapath.py` also read the file with their own
simple line readers. This is stricter than before, so an allowed key with two unquoted words or an unquoted `#`
is now refused. If a key appears twice, the last assignment wins (the boat-profile reader of `VESSELSTACK_GID`
used to take the first). Passwords and tokens containing `/`, `+`,
`:` or spaces now survive an update. The installer also refuses to generate new InfluxDB or Grafana passwords
when their data folders already hold data, because new passwords would not match the existing databases.

**Shell scripts never run the file either.** `scripts/configure-hardware.sh`, `scripts/install-signalk-native.sh`,
`vesselstackctl`, `vesselstack-firewall`, `vesselstack-update` and the other helper scripts read it through the
strict loader `scripts/lib/env-load.sh`, which uses `common/env_file.py`; neither `source`s the settings file. The
installer copies both to `/usr/local/libexec/vesselstack/` (and the loader to `<root>/installer/scripts/lib/`);
`vesselstackctl uninstall` removes the `/usr/local/libexec/vesselstack/` copies. Keep the file writable by root only.
The installer also ignores the ports of disabled components when it looks for port collisions, labels the wizard's
UID/GID fields as ignored, and does not rewrite recovery files during a restore.
`sudo vesselstackctl doctor` checks the installed file against the grammar (FAIL with the line and error code;
WARN on an older install that lacks `env_file.py`). When `INFLUXDB_URL`, `HOME_ASSISTANT_URL` or
`VESSELSTACK_UNTRUSTED_INTERFACE` are absent the installer uses the defaults in the table above.

**Env-file values are checked before anything changes.** The installer refuses a value that holds an
apostrophe together with a backslash, a double quote, a dollar sign or a backtick, and any
multi-line value, in the settings it writes to `vesselstack.env`, `boat-chat.env` and
`control-panel.env`. A vessel type such as `Example's "Placeholderhull"` (`BOAT_TYPE`) is affected;
`Example's Placeholderhull` is not. `BOAT_NAME` never reaches this check: the installer accepts only
letters, numbers, spaces, dot, underscore and hyphen there and stops earlier if it holds anything else. The check covers preserved and generated secrets too. The installer also deletes stale
`.vesselstack.env.*`, `.boat-chat.env.*` and `.control-panel.env.*` temp files from `config/`
(left by a killed run) before writing; no other file is touched.

**Env-file values are checked before anything changes.** `sudo ./install.sh --config FILE
--dry-run`, and therefore `vesselstackctl update` and the Control Panel updater (both run a dry
run first), refuse an unsafe value before the backup is taken, services are stopped or any file
is touched. The installer lists each offending setting by key name only (never the value), says
why, and exits with an error:

```text
  BOAT_TYPE: a single quote combined with a backslash, double quote, dollar sign or backtick
Refusing to continue: the settings above cannot be written safely to the environment files.
```

Edit that value (for example `BOAT_TYPE` in the Control Panel or `vesselstack.env`) so it no
longer combines an apostrophe with one of those characters or spans lines, then run the dry
run or the update again. Env files are also written atomically (to a temporary file that
replaces the old one only when complete), so a failed run leaves the previous file intact. If an
older release left an update stopped on this problem, restore the pre-update backup (see
[Backups](#backups)), fix the value, and update again.

## 5. Run preflight

The dry run checks commands, Docker Compose, configuration, paths, and the
service account without writing system configuration. It also rejects invalid
listener addresses, out-of-range ports, and duplicate ports among enabled
components before Docker or systemd encounters a harder-to-diagnose bind error:

```bash
sudo ./install.sh --config vesselstack.env --dry-run
```

It also looks for running services. A second copy of a managed service stops the
run. When VesselStack's own container for that service already exists, a copy on
another port only prints a warning; a copy on the same port still stops the run.

The dry run also validates the upgrade path from the installed version (so an
unsupported upgrade or a downgrade is reported before anything is overwritten)
and the Compose template. It prints one line with the Docker Compose version it found, and
a warning if that is older than 2.10.2, the oldest version this release is checked with. With `--offline` it also checks the wheelhouse and the
locally loaded container images (see Offline install).

Resolve every error before continuing.

For native Signal K, install Node.js 22 or newer and npm before preflight. For
SocketCAN or AIS, connect the adapter first: preflight intentionally fails when
an enabled device is not detected.

## 6. Render and review

```bash
sudo ./install.sh --config vesselstack.env
```

This copies the application to `/opt/vesselstack`, creates persistent paths,
generates credentials, creates Boat Chat's Python environment, installs and
enables (but does not start) Boat Chat and the configured optional workers, and
validates Compose. Telegram is disabled by default; the telemetry indexer is
enabled by default so recent boat data can be recalled in chat.

Review the rendered files:

```bash
sudo docker compose \
  --env-file /opt/vesselstack/config/vesselstack.env \
  -f /opt/vesselstack/compose.yml config

sudo systemd-analyze verify /etc/systemd/system/vesselstack-chat.service
sudo systemd-analyze verify /etc/systemd/system/vesselstack-chat-telegram.service
sudo systemd-analyze verify /etc/systemd/system/vesselstack-telemetry-indexer.service
sudo systemd-analyze verify /etc/systemd/system/vesselstack-telemetry-indexer.timer
sudo systemd-analyze verify /etc/systemd/system/vesselstack-control-panel.service
```

## 7. Start VesselStack

```bash
sudo ./install.sh --config vesselstack.env --start
```

This renders the Mosquitto ACL and hashed password file into
`/opt/vesselstack/config/mosquitto-auth/` (see
[MQTT access control](#mqtt-access-control)), starts Docker services, recreates
the Mosquitto container when its configuration changed, creates the
configured InfluxDB buckets and one-minute downsample task, and starts Boat
Chat plus each enabled worker. Allow several minutes for initial image downloads
and Home Assistant.

## 8. Verify the installation

Start with the operator commands; they use the URLs and ports in your rendered
configuration:

```bash
sudo vesselstackctl status
sudo vesselstackctl doctor
sudo vesselstackctl urls
sudo vesselstackctl help
```

`status` reports every required and enabled Compose service separately and
exits nonzero when a required service or endpoint is unhealthy, so one running
container cannot hide another that failed or stopped.
Right after an update or start, run `sudo vesselstackctl doctor --wait [SECONDS]` (default 180, 1 to 3600): it
first re-checks only the service health every 5 s, printing one progress line, then runs the full `doctor` once.
Without `--wait`, `doctor` is unchanged and fails while a service is still starting.
`vesselstackctl start` is also a complete first-start path: it configures
enabled hardware and firewall policy, creates the MQTT ACL and password files when
either is missing, starts services, and idempotently provisions InfluxDB history.
`doctor` adds dependency, Compose, free-space, service, memory-index and endpoint
checks and finishes with either `RESULT healthy` or `RESULT attention required`.
On a fresh install it FAILs, so the result is `attention required`, while Signal K (Docker mode) or Home Assistant
has no owner account or Signal K security is off; it is OK once they are claimed and WARNs when a service cannot be
reached (one 5 s try) or answers in a form VesselStack does not recognize (the WARN says which). Signal K 2.x
`/skServer/loginStatus` includes `noUsers: true` only while security has no users and omits it once an admin
account exists, so `authenticationRequired: true` without `noUsers` counts as claimed; `authenticationRequired:
false` means security is off. The installer's first-run note uses the same rule. Native Signal K gets an INFO reminder; existing mode and a disabled Home Assistant are
skipped. Claim them as described in [Complete first-run setup](#9-complete-first-run-setup).
If Boat Chat stays "not ready", `sudo vesselstackctl reindex`
rebuilds its memory index (see Troubleshooting). Use
`sudo vesselstackctl logs chat`, `sudo vesselstackctl logs containers`, or `sudo vesselstackctl logs all` for recent
diagnostic output without remembering systemd or Compose commands.

`sudo vesselstackctl owner-data status [--json]` shows whether the owner data
file (chats, feedback, maintenance tasks) passes its check, its import result and
its daily snapshots with their task counts. `sudo vesselstackctl owner-data
recover [--snapshot NAME] [--yes]` puts a snapshot in place of a damaged or
missing file; without `--yes` it changes nothing. See
[Daily snapshots](BOAT_CHAT.md#daily-snapshots).

`sudo vesselstackctl help` starts with **Everyday commands**. The next groups
cover sign-in, boat and display setup, who can connect, Home Assistant,
maintenance and backups. Run `sudo vesselstackctl urls` to check addresses
and access hints. InfluxDB and Prometheus stay on the boat computer by default.
InfluxDB requires an API token. Prometheus has no login. For an instrument
display, change only [`MQTT_BIND_ADDRESS`](NETWORK.md#reaching-vesselstack-from-other-devices).

For direct checks:

```bash
sudo docker compose \
  --env-file /opt/vesselstack/config/vesselstack.env \
  -f /opt/vesselstack/compose.yml ps

sudo systemctl status vesselstack-chat.service --no-pager
sudo systemctl status vesselstack-control-panel.service --no-pager
curl -fsS http://127.0.0.1:8765/health | jq
curl -fsS http://127.0.0.1:8780/health | jq
curl -fsS http://127.0.0.1:8086/health | jq
curl -fsS http://127.0.0.1:43000/api/health | jq
curl -fsS http://127.0.0.1:8123/manifest.json >/dev/null
```

Check for restart loops:

```bash
sudo docker compose \
  --env-file /opt/vesselstack/config/vesselstack.env \
  -f /opt/vesselstack/compose.yml ps --all
sudo journalctl -u vesselstack-chat.service --since "15 minutes ago" --no-pager
```

## 9. Complete first-run setup

Signal K and Home Assistant give the owner account to whoever opens them first, and VesselStack never creates
these accounts. After `install.sh --start` the installer checks, read-only, whether Signal K (Docker mode) and Home
Assistant still have no owner and prints a WARNING with the address to open: claim them now from a trusted device.
It also warns "Signal K has no security enabled: anyone on the network can change settings" when Signal K reports
authentication off. Native Signal K gets a reminder only. The check never fails the install and adds at most about
60 seconds (`VESSELSTACK_FIRSTRUN_ATTEMPTS` and `VESSELSTACK_FIRSTRUN_DELAY` tune it). Check at any time with:

```bash
sudo vesselstackctl claim          # owner status and, for an unclaimed service, the address to open
sudo vesselstackctl claim --wait   # re-check every 10 s until all are claimed (default 600 s; --wait SECONDS)
```

A loopback-bound service is shown as `http://<hostname>.local:<port>`. Exit status `0` means all claimed (or nothing
to check), `1` something unclaimed or Signal K security off, `2` unknown, `3` it could not read the settings (run
it with `sudo`). An `https://` address without a port means port 443, and a bracketed IPv6 address such as
`http://[::1]:3000` is understood. `claim` never creates accounts.
**Home Assistant after a restart.** Once onboarding is finished, Home Assistant stops serving `/api/onboarding`
after it restarts (HTTP 404). `claim`, `doctor` and the installer therefore first read the onboarding storage
`<VESSELSTACK_DATA>/homeassistant/.storage/onboarding` as root (claimed when its `done` list holds `user`). When
that file cannot be read, a 404 from a Home Assistant that is up (`/api/` answers 401 or `/manifest.json` 200) also
counts as claimed. A 404 while Home Assistant is down stays "unknown" (exit `2`), and an answer VesselStack cannot
parse stays "indeterminate". Rollback: restore a backup made before the update; the installer refuses
downgrades. The older check reports "unknown" after every Home Assistant restart.
**Not verified on a Pi:** the probes (Signal K `loginStatus` on a fresh install and with security off, `.local`
reachability) were unit-tested only. The Home Assistant probe after a restart was checked on a Debian test VM.

### Home Assistant

Open `http://HOST:8123` and finish onboarding. Configure a notification
provider, MQTT at `127.0.0.1:1883`, and sensors appropriate to the boat's
Signal K paths. VesselStack installs reusable low-battery, bilge/high-water, and
shore-power-loss blueprints under **Settings → Automations → Blueprints**.
Create automations from them only after validating the selected entities,
thresholds, durations, and notification actions.

To get ready-made sensors and a dashboard for the boat's Signal K data, run the optional
`sudo vesselstackctl ha-setup plan` and then `apply` (see [Starter sensors and dashboard](#starter-sensors-and-dashboard-ha-setup)).

#### Starter sensors and dashboard (`ha-setup`)

**What.** An optional, opt-in helper that gives a new Home Assistant the boat's Signal K data: sensors for
speed, course, heading, depth, each engine (RPM, coolant, oil pressure, load, fuel rate, alternator, hours),
each battery bank (charge, voltage, current, power, time left, charging), each tank (level, and volume when Signal K
provides it), tide and position when Signal K has them, a Raspberry Pi CPU temperature, and a dashboard named after
`BOAT_NAME` (views Boat, Underway, Energy & comfort, System). Boat includes a compact comfort summary when numeric
temperature or humidity readings exist and a core-reading coverage count; when readings are missing, the count points to
System. System lists live coverage gaps and provides the `ha-setup plan` command when no core readings are configured.
Battery detail is kept in Energy & comfort rather than duplicated in Aboard. An empty Underway view is omitted. The Comfort card lists every temperature and humidity sensor
you add yourself (for example Bluetooth sensors) and low sensor batteries, by entity id. Engine status says running when any
valid RPM is above 300. Otherwise every configured engine RPM is needed to show stopped. A total fuel rate needs a valid flow
reading from every configured engine, including one without a flow capability. Endurance and range need valid non-negative flow and volume inputs. They are never placed on the
dashboard. It is never run by the installer (which only prints a hint at the end of a `--start` run)
and not part of the setup wizard.

```bash
sudo vesselstackctl ha-setup plan            # show what would be generated; writes nothing (--json for scripts)
sudo vesselstackctl ha-setup apply           # ask about engines, batteries and tanks, then generate (--yes, --force, --no-restart)
sudo vesselstackctl ha-setup status          # what was generated, whether you edited it, whether it is out of date
sudo vesselstackctl ha-setup remove          # take it out again (asks first; --yes skips the question, --purge also forgets your labels)
```

`plan` is read-only and previews the generated files, entities and actual dashboard view tabs. Add `--json` for scripts, and inspect `dashboard.views`. The generated dashboard is revision 3. Position freshness is checked at 120 s on polling, while tank data has no age cutoff.
`apply` validates Home Assistant configuration and restarts Home Assistant only after the check passes. With `--force`, an
edited generated file is copied to the root-only backup area before replacement. `status` reports generated, edited and out-of-date files. `remove` removes the managed setup and leaves
owner configuration alone. The starter adds no dependencies and keeps the existing 10 s Signal K polling cadence.

When `apply` finishes it prints the dashboard address, `http://HOST:8123/vesselstack-boat` (also in the Home Assistant sidebar).
The port comes from `HOME_ASSISTANT_URL` when that is set (for `http://127.0.0.1:18123` the address is
`http://<this machine's host name>:18123/vesselstack-boat`; a non-loopback address in the URL is used as the host), else 8123.

**Entity id collisions.** `plan` and `apply` read Home Assistant's `.storage/core.entity_registry` (read only, never
changed) when it exists and warn when an entity id they would create is already registered to another platform or unique
id (for example an older `sensor.vesselstack_*` from your own YAML or MQTT): Home Assistant would create the new entity
as `<id>_2` and the generated dashboard would show the old one. It is a warning only: nothing fails, nothing is skipped.
Delete or rename the old entity in Settings, Devices & services, Entities, then rerun. Our own entities from an earlier
`apply` (same platform and unique id) are not reported. An unreadable or unexpected registry file only adds a note that
the check was skipped.

**Where the equipment list comes from**, in this order: your saved answers (`config/ha-setup.json`), a live read of
Signal K (the same read `vesselstackctl display catalog` uses; the token in `SIGNALK_READ_TOKEN` is used when set;
only numeric readings are looked at, and a position is never read, only whether one exists), the boat profile
(`config/boat-profile.json`, only when it differs from the built-in two-engine default), and finally questions.
Equipment you declare but Signal K is not reporting (engines off) is still generated: its sensors show
`unavailable`, its dashboard cards stay hidden and a hint says the engine is off. Equipment neither declared nor seen is
left out. `apply --yes` uses those sources without asking; `apply --answers-stdin` takes the answers as JSON
(`{"engines":[{"id":"port","label":"Port"}],"batteries":[{"id":"shunt","label":"House"}],"tanks":[{"kind":"fuel","id":"0","label":"Fuel"}]}`),
for a future Control Panel page. Labels, ids and the dashboard title (`BOAT_NAME`) are reduced to ASCII letters, digits, space,
`.`, `_` and `-`, and to 32 characters; `apply` prints the cleaned title it used. At most 8 engines, 16 battery banks and 16
tanks are generated: when Signal K reports more, the first ones are kept and the plan says so.

**What it writes**, under the Home Assistant configuration directory (`<VESSELSTACK_DATA>/homeassistant/`), owned by
root, mode 0644 (the secrets file 0600), each starting with a "generated by vesselstackctl ha-setup - do not edit" header:
`vesselstack/packages/boat.yaml` (one REST resource polling Signal K every 10 s, the sensors, template sensors and the
dashboard registration), `vesselstack/dashboard.yaml`, `custom_templates/vesselstack_signalk.jinja` (the helper that
returns a reading or nothing when it is missing or stale) and, only when Signal K needs a token,
`vesselstack/secrets.yaml` (the token as an `Authorization` header). The only change to `configuration.yaml` is one managed
block:

```yaml
# BEGIN VESSELSTACK MANAGED packages (generated by vesselstackctl; do not edit)
homeassistant:
  packages: !include_dir_named vesselstack/packages
# END VESSELSTACK MANAGED packages
```

The marker lines are matched verbatim and are the same whichever VesselStack feature uses the block, so their wording
is fixed from 0.11.0 on (other VesselStack commands may add their own package file to `vesselstack/packages/`). Take the
block out with `sudo vesselstackctl ha-setup remove`, not by hand; if you damage a marker line, `ha-setup` reports
"damaged markers" and changes nothing until you fix it.

If your `configuration.yaml` already has its own top-level `homeassistant:` section (quoted or not), VesselStack changes
nothing in it (byte for byte), writes no files and prints the line to add inside your section; run `apply` again
afterwards. A second top-level `homeassistant:` key would silently override yours: verified on Home Assistant 2026.6.4 in a
container, a duplicate only logs a warning, `check_config` passes and the last key wins without any error, which is why
VesselStack never adds one. If you already have your own `packages:` key under `homeassistant:`, keep it
and add this entry under it instead (any non-comment line that mentions `vesselstack/packages` counts as "you wired it
yourself"):

```yaml
homeassistant:
  packages:
    vesselstack: !include vesselstack/packages/boat.yaml
```

If your section instead pulls its packages from a whole directory, `packages: !include_dir_named packages` (or
`!include_dir_merge_named packages`), that line cannot take one more entry, and a second `packages:` key would silently
override it. `apply` recognises this form (read only; it never rewrites your section) and prints the steps. Turn your
line into an explicit mapping by hand, with one `!include` per file of yours plus VesselStack's file:

```yaml
homeassistant:
  packages:
    vesselstack_boat: !include vesselstack/packages/boat.yaml
    my_package: !include packages/my_package.yaml   # one line per file that was in your directory
```

The `!include_dir_named` form names each package after its file, so each `name: !include dir/name.yaml` line is
equivalent. With `!include_dir_merge_named` every file holds one or more named packages, so a file with several packages
has to be split into one file per package first (an `!include` entry takes one package). Any other file in
`vesselstack/packages/` needs its own `name: !include vesselstack/packages/FILE.yaml` line. After the edit,
`ha-setup status` reports `configuration.yaml: manual` and `apply` writes the files without touching your file.
Rollback: restore your own line; `ha-setup remove` never changes your section. Until you convert it, `apply` refuses (exit 3,
nothing changed). If you also use [`ha-influx`](#home-assistant-history-in-influxdb-ha-influx) with your own mapping, add the
`vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml` line yourself before `ha-influx enable` and remove it before `ha-influx disable`.

The block is unrelated to the `http` bind block (`ha-http`); the two coexist. `apply` and `plan` never overwrite a generated
file you edited, a file that existed before and was never generated, or anything an interrupted `apply` wrote that you then
edited (`--force` replaces an edited generated file after copying yours to the root-only
`/var/lib/vesselstack/ha-setup-backup/edited-<time>/`; only the newest five such copies are kept).
`apply` needs Home Assistant running: it writes the files, runs Home Assistant's own `check_config` inside the container
and, only if that passes, records the result and asks before restarting it (`--yes` restarts, `--no-restart` prints the
command). If `check_config` rejects the result, `configuration.yaml` and every generated file are put back and nothing is
restarted. `check_config` echoes resolved `!secret` values, so its output is never printed as it is: `apply` and `remove`
show at most 20 error-header lines (`Incorrect config`, `Setup of package`, `Invalid config`, ...) with every value from
`vesselstack/secrets.yaml` and `secrets.yaml`, `token:`/`password:`/`api_key:`/`Authorization:` values and `Bearer` tokens
replaced by `***` and control characters removed (handled in memory only, never written to a file or log). Home Assistant
exits 0 for a package-merge error and prints "Successful config (partial)", so that, "Incorrect config" and "Setup of
package" count as a rejection too. A run before anything is staged records the problems Home Assistant already has;
only errors that are new after the change reject it (line numbers ignored), and one line says that Home Assistant
already reported unrelated problems. If that first run cannot report (container unusable), any such error rejects.
The `http` bind check of `lan dashboards` only looks at the exit code and discards the output. Ctrl-C, `kill` or a hangup before that point does the same. Putting files back is hash-checked: a file is only
reverted when it still has exactly the bytes `apply` wrote; a file you changed in the meantime is kept, copied to
`edited-<time>/` and listed. If an `apply` is ever cut off hard (power loss), `ha-setup status` and `vesselstackctl doctor`
WARN that it did not finish; `sudo vesselstackctl ha-setup apply` or `remove` then rolls it back first (same hash check).

**Units.** Sensors follow `BOAT_UNITS` (`us_customary`: ft, psi, degrees F, gal; `metric`: m, bar, degrees C, L); speed is
always knots and distance nautical miles. Home Assistant has its own unit system and re-converts any sensor that has a
device class (distance, temperature, pressure, atmospheric pressure, speed, volume) into it, so set it to match
`BOAT_UNITS` before running `ha-setup` (Settings, System, General, Unit system) for full conversion in Home Assistant's own
graphs and statistics. `plan` and `apply` read Home Assistant's choice read-only from `.storage/core.config` (before
onboarding, or if the file is unreadable, they assume metric and say so) and, when it differs from `BOAT_UNITS`, keep
VesselStack's units and leave the `device_class` off the sensors Home Assistant would otherwise convert (the unit and
`state_class` stay, so history and long-term statistics keep working; the plan prints how many). Sensors Home Assistant
leaves alone, such as knots, volts and amps, keep their device class. The Home Assistant unit system used is recorded
in `config/ha-setup.json`, and `status` and `doctor` WARN when it changed since generation: rerun `apply`. Home Assistant
also locks a sensor's display unit in its entity registry when the entity is first created, so changing the unit system
afterwards does not fully fix an existing sensor: run `ha-setup remove`, delete the `vesselstack_*` entities in Settings,
Devices & services, Entities, then run `apply` again. The Pi CPU temperature sensor now uses
`cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || true` with an availability template, so an unreadable zone shows
the sensor as unavailable instead of logging an error every minute (checked on Home Assistant 2026.6.4 in a container, with
Home Assistant on metric and `BOAT_UNITS=us_customary`; see VALIDATION.md). The unit is written into the files when they are generated, so changing
`BOAT_UNITS`, `BOAT_NAME`, `SIGNALK_URL` or the Signal K token afterwards makes `ha-setup status` and
`vesselstackctl doctor` print a WARN with the fix: rerun `sudo vesselstackctl ha-setup apply`. Changing `BOAT_UNITS` and
re-applying also changes the unit of the existing statistics: Home Assistant may convert the history of sensors that have a
device class, but fuel volume and fuel flow have none, so their history keeps the old unit and the numbers no longer
line up; fix or delete those statistics (Developer tools, Statistics) if the mixed history bothers you. A new Signal K token from
`signalk-token request|clear` is written into the secrets file automatically and, when the file changed and Home Assistant
is running, Home Assistant is restarted so it reads it. The token itself is never stored in `config/ha-setup.json`
or printed; `status` and `doctor` compare it with the secrets file only as root. Stale-reading detection accepts an
age-limited Signal K reading only when its timestamp is valid, timezone-aware and not in the future. The Pi's clock must be
right. A boat without internet needs a battery-backed clock or GPS time. Position is shown on the map only for 120 s. Tank
level, tank volume and engine hours have no age cutoff.

**Customise.** The generated files are replaced by `apply`, so to change the dashboard copy `vesselstack/dashboard.yaml`
into a dashboard of your own (Settings, Dashboards, Add dashboard, raw configuration editor) and edit that copy; the
generated one keeps working. Sensors you add yourself in Home Assistant appear in the Comfort card without changes.

**Limitations.** Signal K path variants are handled for coolant temperature (`temperature` or `coolantTemperature`), depth
and a few navigation readings; other paths need your own sensors. Fuel remaining appears only when Signal K reports
`currentVolume` for every fuel tank. Endurance and range are never placed on the generated dashboard. No alarms, watch mode, anchor or dock helpers, or automations are
generated (use the blueprints). The tool does not read or write Home Assistant's UI storage. Rounding in Home Assistant
templates differs from the displays by at most one unit in the last place on exact halves.

**Rollback.** `sudo vesselstackctl ha-setup remove` asks for confirmation (`--yes` skips it), deletes the managed block (also
when you have your own `homeassistant:` section next to it; yours is left as it is), runs `check_config`, deletes the generated
files that are still as generated and lists those you edited (kept), then offers to restart Home Assistant. Directories it
created are removed when empty. `configuration.yaml` outside the block is never touched. Your saved equipment labels stay in
`config/ha-setup.json` for the next `apply` unless you pass `--purge`. The sensors and dashboard entities stay in Home
Assistant's entity registry after `remove`: delete them in Settings, Devices & services, Entities (search "VesselStack",
select all, Remove selected). The dashboard is registered from the generated package file, so it leaves the sidebar once Home
Assistant restarts without it. If an unfinished `apply` is pending, `remove`
rolls it back first.

**Verification status.** The generator, file handling, managed block, `check_config` rollback and removal are covered by unit
tests, including real Jinja rendering and PyYAML parsing in a test environment that has them. A Home Assistant 2026.6.4
container check confirmed package dashboard registration, `!secret` resolution, entity references and YAML dashboard reload.
Current card visibility, generated dashboard cards and derived sensors still need validation in Home Assistant on a Raspberry Pi,
as listed in `VALIDATION.md`.

#### Home Assistant history in InfluxDB (`ha-influx`)

**What.** Off by default. `sudo vesselstackctl ha-influx enable` makes Home Assistant write the states of its entities
into the InfluxDB bucket `homeassistant` (`INFLUXDB_HOME_ASSISTANT_BUCKET`), which the installer already creates with
30 days (720 h) of retention and which [Boat Chat](#boat-chat) reads. Each entity becomes one measurement named after its
`entity_id` (for example `sensor.cabin_temperature`), with the numeric or text state in the field `value`. These are the
default Home Assistant InfluxDB semantics with `measurement_attr: entity_id`; the domains `persistent_notification`,
`update` and `event` are left out. History is only recorded from the moment you enable it; nothing is back-filled.

```bash
sudo vesselstackctl ha-influx status     # entry, filters package and setting; read only, needs root to read Home Assistant's files
sudo vesselstackctl ha-influx plan       # what enable would do; read only
sudo vesselstackctl ha-influx enable     # asks for a Home Assistant administrator's token (hidden prompt); no restart (--yes, --ha-token-stdin)
sudo vesselstackctl ha-influx rotate     # new write token, the old one is deleted (asks for the same token)
sudo vesselstackctl ha-influx disable    # undo (asks first; --yes, --ha-token-stdin)
sudo vesselstackctl ha-influx check      # warn-only check used by the installer and `doctor`
```

**How it is connected.** Home Assistant's InfluxDB integration is set up from the UI (a config entry), so `enable` creates
that entry through Home Assistant's own REST API, exactly like Settings, Devices & services, Add integration, InfluxDB.
That needs the token of a Home Assistant administrator: create a long-lived access token on your Home Assistant profile
page (Security, bottom), paste it at the hidden prompt, and delete it from your profile afterwards if you like. It is
used for this one command and then discarded: it is never written to disk, never in a command line, the environment
file, `config/ha-setup.json`, a log or `ps`. For scripts pass it as one line on standard input with `--ha-token-stdin`.
The token must belong to an administrator and the command checks that before it changes anything. The command only talks to Home Assistant on this machine: `HOME_ASSISTANT_URL` must be a loopback IP address (`127.0.0.1`, `::1`), the name `localhost`, or an IP address that is assigned to one of this machine's network interfaces (read from `ip -o addr`; binding a socket is not used as the test). Host names other than the literal `localhost` are refused (the name could resolve elsewhere when the connection is made and the tokens would go there, a DNS rebinding risk), so use an IP address written in full (`0x7f.1`, `127.1`, decimal or octal forms and IPv4-mapped IPv6 are refused); `localhost` is connected as the fixed address `127.0.0.1`, with no user name or password in it. The URL is parsed once and every request to Home Assistant uses only the canonical URL rebuilt from the parsed address (scheme, the address with brackets for IPv6, port; no path, query or fragment), never the text that was checked. A `%interface` suffix is accepted only on a bracketed IPv6 link-local address (for example `http://[fe80::1%eth0]:8123`) whose interface name (up to 15 letters, digits, `_`, `.`, `-`) carries that address on this machine; a `%` or `/` anywhere else in the host is refused; anything else is refused before the token is asked for, because both this token and the new InfluxDB write token are sent to that address. With `--ha-token-stdin` on a terminal the token is read without echo. Only the sub-steps that need an InfluxDB token receive it. `enable` then:

1. refuses to touch anything you manage yourself (exit status 3, nothing changed, the values to use are printed): an
   `influxdb:` section of your own in your Home Assistant YAML, or an existing InfluxDB entry that points at another bucket
   or URL (Home Assistant allows only one), or an entry that points at VesselStack's bucket but is disabled (exit 3: "the InfluxDB
   entry is disabled; enable it in Settings > Devices & services"; no token is made first). An entry that already points at VesselStack's bucket (made by hand) is adopted;
2. makes (or reuses) an InfluxDB API token named `vesselstack-homeassistant-writer` with exactly one permission: write to
   the one `homeassistant` bucket (it cannot read or change anything) a new token is created first and the old one is deleted only after Home Assistant uses the new one;
3. writes `vesselstack/packages/influxdb.yaml` under the Home Assistant configuration directory: **filters only**
   (`measurement_attr: entity_id` and the excluded domains), with a do-not-edit header. It rides on the same managed
   `packages:` block in `configuration.yaml` as `ha-setup` (added if missing; with your own hand-wired packages line,
   `enable` refuses, before it asks for any token and with nothing changed (exit 3), until you have added
   `vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml` under your `packages:` mapping; `plan` prints that line
   and says to add it right before `enable`). Home Assistant's
   `check_config` runs on the result and everything is rolled back if it is rejected;
4. creates the InfluxDB entry through the REST config flow (or, for an adopted entry, reconfigures it with the new token). If Home Assistant does not answer at all while the entry is being made, the entry is looked up and used only when it is verifiably VesselStack's (it is then reconfigured with the new token); a refusal such as `single_instance_allowed` is a failure and never adopts or deletes an entry.
   Home Assistant reads the filters again whenever the entry is set up, so **no restart is needed**;
5. waits up to two minutes for points to arrive (using `INFLUXDB_READ_TOKEN` when it can read the bucket; otherwise it says
   it prints "Skipped the check for new points: no readable InfluxDB read token (INFLUXDB_READ_TOKEN)" and goes on).

The package is never left in place without the entry: if the entry cannot be created the package is removed again at once,
because Home Assistant would otherwise try a broken YAML import at its next start and raise a repair. One rule covers every failure:
the package is removed only when it did not exist before the run and Home Assistant has no matching entry; otherwise it is left
(or its previous content is put back) and the command says so, so running `enable` again while InfluxDB is down on a working
setup changes nothing. "Home Assistant has a matching entry" is judged from Home Assistant's live entry list (the administrator token is already held); only when Home Assistant cannot be asked is the saved `.storage/core.config_entries` used, and the command says so, because that file lags a minute or two behind a create or a delete. Reading it retries up to 5 times, 1 s apart, when Home Assistant is in the middle of saving it (a transient second link or swapped file); a symlink, an unusual file or one over the size cap is refused at once. For the same reason
connection settings (host, token) are never written to YAML (those keys are deprecated in Home Assistant). A second `enable`
changes nothing and does not ask for the token, but only while the packages block that loads the filters package is in
place (managed, or your own line that loads `vesselstack/packages/influxdb.yaml`); with the block missing `plan` says so, `enable`
adds it again (no change to the entry or the token) and `doctor` warns. An entry that `enable` recorded stays VesselStack's when its
URL changed (for example `VESSELSTACK_DATA_BIND_ADDRESS`) or its organisation differs: `plan` says "reconfigure" and `enable` updates the
URL, organisation and a write-only token instead of reporting a conflict.
`rotate` puts the entry's old token back if the new one is refused or does not load, and then deletes only the new authorization. `doctor` warns about the dangerous state (package without entry) and about
a missing or edited package, an entry that is not loaded, recent InfluxDB write errors in the Home Assistant log, or no points
for 15 minutes while Home Assistant has been up longer.

**The guard.** Deleting the InfluxDB entry in Home Assistant's own UI leaves the filters package without its entry, which makes the
next Home Assistant start try a failing YAML import (an error repair) and lose the filters. So every restart or recreate of Home
Assistant that VesselStack performs (`start`, `restart`, `ha-setup apply`/`remove` restarts, the secrets restart, `component add
homeassistant`, resume/restore starts, the installer and `update`) first runs `sudo vesselstackctl ha-influx guard`, and so does every
`ha-influx enable`, `disable` and `rotate`. If the package exists and there is no enabled InfluxDB entry for VesselStack's bucket in
`.storage/core.config_entries`, the guard moves the package aside (an edited one keeps a copy, mode 0600, in the root-only backup
directory; the newest 5 are kept), takes the shared packages block out when nothing else needs it, prints one clear line, and records
that `ha-influx` is no longer set up (the authorization stays so `disable` can revoke it; run `enable` to set it up again). It is silent, and touches nothing, when the package does
not exist. Home Assistant writes `.storage/core.config_entries` a few seconds AFTER an entry is created or deleted, but it flushes it on a clean stop, so
every restart or recreate VesselStack performs is ordered stop, guard, start: when the package exists and Home Assistant is running it is
stopped first, the guard judges the flushed file, then Home Assistant is started (`docker compose restart` becomes stop, guard, start; `up -d`
is preceded by the stop). With no package there is no extra stop and the plain restart is used. The installer calls `ha-influx guard --stop`
for the same reason. `enable`, `disable` and `rotate` (and `ha-influx plan --ha-token-stdin`) read what exists from Home Assistant's REST API
(so `enable` always asks for the administrator token, even when the answer is "already set up") and only read the entry's URL, bucket,
organisation and token from `.storage`; if the two disagree they wait up to 15 s for the file to catch up and otherwise stop, changing nothing,
with "Home Assistant has not saved its configuration yet; run again in a minute". `doctor` counts InfluxDB write errors only from the log
since the Home Assistant container's current start (still capped at 2000 lines), so an error from before a restart no longer warns.
Rollback: `git revert` of this change restores the file-only reads and the guard-before-restart order. It cannot protect against a restart you do yourself (`docker restart vesselstack-homeassistant`, Home Assistant's own
Restart button, a reboot of Home Assistant outside VesselStack): `doctor` warns about that state and names `enable`. To keep that window
short, `enable` checks Home Assistant's configuration first, validates the administrator token once, mints the write token, and only then
writes the package, immediately before it creates the entry and waits until Home Assistant has saved the entry to disk. SIGTERM and SIGHUP unwind
the tool through the same clean-up as Ctrl-C.

**Security.** The InfluxDB token is write-only for one bucket and is stored in Home Assistant's own entry, in
`<data>/homeassistant/.storage/core.config_entries` (plain text, as Home Assistant keeps all integration credentials). That
file is already inside the Home Assistant configuration that the VesselStack backup archives, so a backup of it contains this
write token; nothing was added to the backup exclusions. It is not stored in `vesselstack.env` or the secrets file, and
`config/ha-setup.json` only records the entry id and the InfluxDB authorization id. Whatever is printed from Home Assistant's files and answers (bucket, URL, source, state, error reasons) or from file names is shown with escape and control characters removed and its length capped. The administrator token is used once and
not stored. If a hand-made entry was adopted, its old token is not revoked automatically: revoke it in the InfluxDB UI
(Load Data, API Tokens) when you no longer need it. `enable` keeps an entry's token only when it is the write-only
token (InfluxDB 2.9 hides token values, so it is judged by one empty write that must succeed and one query that must be refused);
an entry holding any other token, for example an administrator's, is reconfigured. `rotate` replaces the write token without a restart.

**Setting.** `HOMEASSISTANT_INFLUXDB` (`false` by default) is set to `true` by `enable` and back by `disable`. The setup wizard asks
"Record Home Assistant history in InfluxDB?" (default no) in the Home Assistant section, only while Home Assistant and InfluxDB
are both enabled; answering yes only sets the setting, you still run `sudo vesselstackctl ha-influx enable` afterwards. The installer
only checks it: it prints `run: sudo vesselstackctl ha-influx enable` when the setting is `true` but the entry is missing, and
it never creates the entry or writes the filters package itself (that needs the administrator token). The setting counts as
off while Home Assistant or InfluxDB is disabled. `HOMEASSISTANT_VERSION` overrides older than the InfluxDB UI setup make
`enable` fail with a message.

**Undo.** `sudo vesselstackctl ha-influx disable` removes the filters package, takes the packages block out when no other
VesselStack package (`ha-setup`) still uses it (`ha-setup remove` likewise keeps the block while this package exists), runs
`check_config`, deletes the InfluxDB entry (needs the administrator token again), deletes the InfluxDB authorization, and sets
the setting to `false`. No restart is needed and no repair is left. History already recorded stays in the bucket until the
30-day retention removes it. With your own packages mapping (no managed block) that still has the
`vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml` line, `disable` refuses up front (exit 3, nothing changed,
no token asked) and prints the line: remove it from `configuration.yaml` yourself, then run `disable` again. `disable` first reads the current state and stops with the error (changing nothing) when that fails. Its prompt says that it deletes the InfluxDB entry that points at VesselStack's bucket even if VesselStack did not create it. With Home Assistant disabled (`VESSELSTACK_DISABLED_COMPONENTS`) and an entry recorded, it cannot reach Home Assistant: it prints the manual steps (Settings > Devices & services > InfluxDB > Delete), still removes the package and block, revokes the token and clears the record. If InfluxDB is unreachable the authorization cannot be deleted yet: a marker
(`config/.ha-influx-revoke-pending`) makes the next `ha-influx` command retry, and `doctor` warns meanwhile. By hand instead:
delete InfluxDB in Settings, Devices & services; delete `vesselstack/packages/influxdb.yaml`; and revoke the
`vesselstack-homeassistant-writer` token in the InfluxDB UI.

**Moving an existing hand-made setup.** If you already wired Home Assistant to InfluxDB yourself:

- A YAML `influxdb:` section blocks `ha-influx` (`plan` and `enable` say so, exit 3) until you remove it. Remove it, restart
  Home Assistant if you want the YAML import gone at once, then run `plan` and `enable`. An existing InfluxDB entry that
  points at VesselStack's bucket is adopted and given a new write-only token. The old hand-made token is NOT revoked: revoke
  it in the InfluxDB UI (Load Data, API Tokens).
- `ha-setup` refuses `packages: !include_dir_named packages` (and `!include_dir_merge_named`): turn it into an explicit mapping by
  hand, one `!include` per file of yours, for example
  `my_package: !include packages/my_package.yaml`, see [Starter sensors and dashboard](#starter-sensors-and-dashboard-ha-setup).
- With a mapping of your own, VesselStack never edits it: add the `vesselstack_influxdb` line before `enable`, and remove it
  before `disable`.

**Before downgrading** below the release that adds this command (0.11), run `sudo vesselstackctl ha-influx disable`: an older
release does not know the filters package or the pending marker, and a package without its entry raises a repair in Home Assistant.

**Limits.** A section of your own `influxdb:` in your Home Assistant YAML is detected in `configuration.yaml` (outside our
block), the top-level `*.yaml` files (top-level key), the files in `packages/` and `vesselstack/packages/` (the key at any depth, so a
package's own `influxdb:` counts), and the plain relative files and directories that `configuration.yaml` includes; elsewhere it is not seen. The points check needs a read token that can
read the bucket. Verified so far against a real Home Assistant 2026.6.4 and InfluxDB 2.9 in containers (see VALIDATION.md for
the on-boat steps) and, for the 0.11.0 release candidate, on a Raspberry Pi 4/5 test boat computer in a separate scratch Home Assistant and InfluxDB (VALIDATION.md, "0.11.0 release candidate: real-hardware scratch validation"); not yet on a boat. The tool is `ha-setup/hainflux.py` and needs `common/influx_tokens.py` (both installed by the installer; a missing module gives one error line, and `doctor` and the installer, which are warn-only, never show a traceback).

#### Bluetooth for Home Assistant

Bluetooth discovery is enabled automatically for Home Assistant and VesselStack-managed Docker Signal K
when the Linux host has Bluetooth support. Both containers talk to the host BlueZ service through
filtered D-Bus sockets. Signal K also gets access to Avahi for service discovery. The proxy directories
are mounted read-only and neither container requires privileged mode for BlueZ discovery.

- **Fresh install.** Keep `HOMEASSISTANT_BLUETOOTH=auto` and `SIGNALK_BLUETOOTH=auto`. Online Debian-based
  installations can provision the host dependencies if needed. For an offline install, prepare `bluez` and
  `xdg-dbus-proxy` first. Docker Signal K also uses `avahi-daemon` and a host account with UID 1000,
  matching the image's Signal K user. If the installer skipped Bluetooth, rerun it after attaching the adapter.
  The terminal wizard presents the same three choices. `auto` follows host detection, `true` requires the
  dependencies, and `false` disables that container's Bluetooth access.
- **Existing install.** Earlier installers saved `HOMEASSISTANT_BLUETOOTH=false` when you accepted
  the old default. An existing `false` stays off. Change it to `auto` in
  `/opt/vesselstack/config/vesselstack.env` before updating, or rerun the installer with the edited settings
  and `--start`. Use `true` to require the host dependencies. `sudo vesselstackctl start` applies rendered
  Compose changes by recreating affected containers. A render-only install prepares the proxy services.
  A plain container restart uses existing mounts.
  Backup and restore include the Bluetooth proxy units. Restoring an older backup leaves those units disabled
  until a current installer run recreates their configuration.
- **Find devices.** Open Home Assistant **Settings → Devices & services**, accept the discovered Bluetooth
  adapter when prompted, and add nearby supported devices. On the pinned Signal K release, install a
  BlueZ-compatible BLE plugin for your sensors and use the plugin's setup and discovery screen. External
  and native Signal K manage their own access. Some plugins require exclusive use of an adapter. If two
  integrations contend for the same adapter, use a separate adapter or network Bluetooth proxy where supported.
- **Troubleshoot.** Run `sudo vesselstackctl doctor` to check whether BlueZ can see at least one local adapter.
  Run `bluetoothctl list` to see each adapter. Discovery also depends on the adapter being powered and
  the device being in range.
  To verify discovery, check for a live reading from a nearby sensor in Home Assistant or the Signal K plugin.
- **Adapter management.** `HOMEASSISTANT_BLUETOOTH_RECOVERY=true` grants `NET_ADMIN` and `NET_RAW`
  for full Home Assistant adapter management. The default supports BlueZ discovery, with reduced
  advertising and management features. `NET_ADMIN` also grants Home Assistant control over host
  network interfaces, routes, and firewall rules.
  [Home Assistant Bluetooth requirements](https://www.home-assistant.io/integrations/bluetooth/#requirements-for-linux-systems)
- **Turn it off.** Set the corresponding Bluetooth setting to `false` and rerun the installer with
  `--start`. This removes the mount and recreates the affected container. Home Assistant and Signal K
  keep their application settings.

#### Add Govee, Wyze, and other integrations

Open the Control Panel's **Boat data** tab and choose **Open Home Assistant integrations**,
or open **Settings → Devices & services → Add Integration** directly in Home Assistant. The Control
Panel deep link removes embedded credentials, query parameters, and fragments before it opens.

- **Govee Bluetooth.** Supported nearby sensors appear after the Bluetooth integration is set up.
  [Supported Govee Bluetooth models](https://www.home-assistant.io/integrations/govee_ble/)
- **Govee lights local.** Search for **Govee lights local** and enable LAN control on the light where required.
  [Govee LAN setup and models](https://www.home-assistant.io/integrations/govee_light_local/)
- **Wyze.** Search for **Wyze** and enter your account details and Wyze API key in Home Assistant.
  Online installs make the pinned `ha-wyzeapi` v0.1.41 custom integration available without configuring an
  account. It uses the Wyze cloud for supported devices. If you ran a render-only install while Home Assistant
  was running, restart Home Assistant to load the newly installed files.
  [Wyze integration and supported devices](https://github.com/SecKatie/ha-wyzeapi/tree/v0.1.41)
- **Other devices.** Search by brand or protocol in the same **Add Integration** picker. For integrations
  distributed outside Home Assistant, follow the integration author's installation instructions.

An offline install skips the Wyze download. Rerun the installer online if you need it. VesselStack preserves
any existing `custom_components/wyzeapi` directory. Set `HOMEASSISTANT_WYZE=false` to skip preloading on
future runs. To remove Wyze, first remove the integration in Home Assistant, move the component directory
out of `custom_components`, and restart Home Assistant.

The installed Home Assistant 2026.6.4 container keeps the image's CFFI version when loading integration
dependencies. Other Home Assistant image tags use their own package resolution.
[Home Assistant upstream CFFI fix](https://github.com/home-assistant/core/pull/175907)

The installer no longer places an example dashboard (`vesselstack-dashboard.example.yaml`); a copy left by an earlier
version stays where it is and can be deleted. For ready-made sensors and a dashboard use the optional
[`vesselstackctl ha-setup`](#starter-sensors-and-dashboard-ha-setup) command, which the installer never runs. VesselStack
does not silently enable safety alerts or assume thresholds: Telegram alerts
are [opt-in](#alerts) (`ALERTS_ENABLE=false` by default) and every threshold is asked
explicitly, with a blank value leaving that alert off. The three Home Assistant
blueprints work as installed (their default action is a persistent notification in
Home Assistant) and can be switched to a phone push; see [Alerts](#alerts).

### Signal K and InfluxDB

With `SIGNALK_MODE=docker`, VesselStack starts the official pinned Signal K
image and persists its settings in `/opt/vesselstack-data/signalk` (owned by
uid/gid 1000, the image's `node` user, so the container can write it). With
`SIGNALK_MODE=native`, it installs the pinned npm package under
`/opt/vesselstack/signalk-server` and runs it as the locked VesselStack user.
`SIGNALK_MODE=existing` never modifies Signal K. The managed modes use the same
first-run admin onboarding at `http://HOST:3000`.

In `existing` mode VesselStack configures no InfluxDB writer. If you point an existing
`signalk-to-influxdb2` plugin at VesselStack's InfluxDB, give it a token with read on the
organization, read on the DBRP (v1 database/retention-policy) mappings, and read plus write on its
bucket or buckets: the permissions `writer_permissions()` in `scripts/configure-signalk-datapath.py`
grants to the managed modes' writer. A write-only token makes the plugin retry its startup silently
and write nothing.

Managed Docker and native installs preload the pinned, zero-runtime-dependency
plugin before
Signal K starts when the npm archive is available. The archive is integrity-checked before publication; an existing plugin
directory is preserved and never overwritten, so a boat that already has the plugin
updates it from the Signal K Appstore. If the optional archive is
unavailable (no network, a timeout, a dropped download or an offline install), the
local installation continues with the preload preference retained for a later retry;
See the [changelog](../CHANGELOG.md) for earlier release behavior. An unreadable
`VESSELSTACK_VESSELTWIN_ARCHIVE` override file, and any integrity failure, still stop
the installation.
When a re-run newly preloads the plugin into an
already-running Docker Signal K container, the installer restarts that container
so the plugin loads. The preload also lists the plugin in
`signalk/package.json` `dependencies` (created if missing, other keys kept) so a
later Signal K App Store `npm install --save` does not prune it. Preloading is
separate from plugin enablement, pairing, and reading switches, which remain
explicit owner actions (enable the plugin in **Server > Plugin Config** after
either a preload or an App Store install).

When AIS is enabled, AIS-catcher exposes its viewer on port `8100` and an NMEA
TCP feed on port `5011`. Add a Signal K NMEA 0183 TCP client connection to
`127.0.0.1:5011`. When SocketCAN is enabled, VesselStack validates the named
interface and installs a 250-kbit/s-by-default systemd unit; the matching
Signal K NMEA 2000 connection is added for you (below).

The unit (`vesselstack-socketcan.service`) starts through
`/usr/local/libexec/vesselstack/socketcan-link.py` and never takes an interface
that is already up down:

- Already up at `SOCKETCAN_BITRATE`: left as it is.
- Down: set to `SOCKETCAN_BITRATE` with `restart-ms 100` and brought up.
- Up at another bitrate, or one that cannot be read: the unit fails with exit
  status 3, does not retry and does not touch the interface. Once nothing needs
  the bus, run `sudo ip link set can0 down && sudo systemctl restart vesselstack-socketcan.service`.
- Missing: the unit retries every 15 s (a late or replugged adapter).

A changed `SOCKETCAN_BITRATE` is applied only when the interface comes up from
down. The unit is a oneshot that stays active, so `vesselstackctl start` does
not run it again. Instead, `configure-hardware.sh` compares the interface with
the settings after every start, read-only. `vesselstackctl status` does the same
while the unit is active, and shows `attention` for an interface at another bit
rate, one taken down by hand, or one it cannot read.

`configure-hardware.sh` exits with status 3 when SocketCAN needs you: the
interface is up at other settings or unreadable, the adapter or the link helper
is missing, the unit did not start, or the unit template is not this release's.
The installed unit is then left as it is. `vesselstackctl start`, `restart`,
backups and `install.sh --start` start everything else and end with a
`WARNING`. An invalid setting (exit status 1) still stops them. So does the
installer's preflight, which runs before anything is changed (and in the dry
run that `vesselstackctl update` does before its backup). An interface that
does not exist then stops the installation with "SocketCAN interface not
detected". A virtual `vcan*` with `VESSELSTACK_CAN_CREATE_VCAN=true` is the
exception. Only a status 3 after that preflight lets the other services
start.

With `SIGNALK_MODE=existing` the Signal K server reading the interface is not
VesselStack's. The unit has no `ExecStop`, and `vesselstackctl stop`, `restart`,
backups, updates and restore leave it running. The drop-in
`/etc/systemd/system/vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf`
replaces the start and stop commands of any unit file in place, so a 0.22.1 unit
that a restore puts back cannot take the interface down either. Backups do not
contain it. The docker and native modes, and uninstall, remove it. Under a
restored 0.22.1 or older, which neither writes nor removes it, the drop-in keeps
the interface and bit rate this release last wrote. This holds even when the
restored settings name others. The unit then never configures the restored
interface. An up interface at another bit rate makes it stop with exit status 3,
never taking an interface down. To apply the restored settings, remove the
drop-in as the
[changelog](../CHANGELOG.md#fixed-nmea-2000-stopped-reaching-an-existing-signal-k-server-after-a-backup-or-update)
shows, then run `sudo vesselstackctl restart`. Under that older release the
restart takes the interface down and up. Do it only when the boat is docked. Turning
SocketCAN off and `vesselstackctl uninstall` only disable the unit, and the
interface stays up until you take it down (`sudo ip link set can0 down`) or
restart. So does switching from existing to docker or native and turning
SocketCAN off in the same change. With `docker` or `native`, VesselStack stops
its own Signal K first, then the unit, which takes the interface down.

#### Home Assistant token for Boat Chat

`HOME_ASSISTANT_TOKEN` is optional. Without it Boat Chat and the history indexer cannot read Home Assistant
history (for example shore power), and the indexer logs `telemetry index skipped N items: Home Assistant token not
set` and exits 0 rather than failing every 30 minutes. To set it, create a long-lived access token in Home Assistant
(your profile, **Security** tab, **Long-lived access tokens**), put it in Boat Chat **Settings** or set
`HOME_ASSISTANT_TOKEN=` in the settings file, and run `sudo vesselstackctl restart`. A token that is set but
rejected (401/403) is recorded as `ha_auth_required` and still fails the run.

#### Signal K read token

When the owner creates the Signal K admin account, Signal K turns security on with anonymous reads
off. VesselStack's readers (Boat Chat telemetry and AIS, the displays bridge, Node-RED and the alerts)
then got HTTP 401, while `/signalk` discovery still answered 200, so health looked fine. Give them a
read-only device token:

```bash
sudo vesselstackctl signalk-token request     # ask Signal K for a device token (--wait N waits N seconds)
sudo vesselstackctl signalk-token status      # see the exit codes below
sudo vesselstackctl signalk-token clear       # remove the token and restart the readers
```

Within one hour open the Signal K admin page, **Security > Access Requests**, and approve
**VesselStack read access** with permission **Read Only** and expiration **NEVER**.
`vesselstack-signalk-token.timer` collects the token within a minute, stores it as `SIGNALK_READ_TOKEN`
in `vesselstack.env` and restarts Boat Chat, the displays bridge (if enabled) and Node-RED (if
running). The installer starts one request by itself when Signal K requires sign-in and there is no
token, pending request or declined request; it never waits and never fails the install.

`status` exits 0 (ok, or no token needed), 3 (waiting for approval), 4 (device access requests are
turned off in Signal K), 5 (denied), 6 (the request expired or Signal K restarted: run `request`
again), 7 (token rejected or revoked), 8 (a token is needed), 1 (error) or 2 (usage).

The timer runs `status --quiet`, which never leaves `vesselstack-signalk-token.service` failed because Signal K
forgot the request. When the lost request is younger than one hour (Signal K's own limit), Signal K restarted,
for example on a reboot while approval was pending: the timer logs `Signal K restarted before 'VesselStack read
access' was approved; filing a new access request.`, files one new request (only one is ever pending) and keeps
polling it every minute; approve it as before. An older request expired unanswered and is not filed again: the
timer logs that nothing is waiting and exits 0, and `status`/`doctor` show `needs token; run: sudo vesselstackctl
signalk-token request`. If the new request cannot be filed (for example device requests were turned off), it
logs the same instruction and exits 0. When the timer files a new request it does not also log the manual
`signalk-token request` instruction; that line appears only when nothing is waiting any more (expired, denied or
not filed). The installer clears a `failed` state left on this unit by older
releases (`systemctl reset-failed`). Check with `journalctl -u vesselstack-signalk-token.service`.

- **Where it goes.** `boat-chat.env` (Boat Chat, the Telegram bot, telemetry sample and indexer, the
  alerts), the displays bridge (`DISPLAYS_SIGNALK_TOKEN` when set, otherwise `SIGNALK_READ_TOKEN`) and
  `nodered.env`; the example flow's Signal K WebSocket sends it as `Authorization: Bearer` (`${SIGNALK_READ_TOKEN}`). A changed `nodered.env` needs
  `docker compose up -d --no-deps nodered`, which `signalk-token` runs for you. State is kept in
  `/var/lib/vesselstack/signalk-token` (root only) and removed by uninstall.
- **Limits.** Signal K keeps access requests in memory only: a request is lost after one hour or when
  Signal K restarts. Signal K does not enforce the requested permission; the owner chooses it when
  approving, so choose **Read Only**. The token reads the whole data model, including position and AIS:
  treat it like the InfluxDB read token. A revoked or invalid token is worse than none (401 even if
  anonymous reads are later allowed): run `clear`.
- **Detection.** `status` and `doctor` show a **Signal K data** line (readable, needs token, approval
  pending, token rejected); it is a WARN only and never changes the exit code. The alerts send one
  message when Signal K starts refusing reads and one on recovery. The telemetry sample skips with exit
  0 (`signalk_auth_required`) instead of failing every minute. The history indexer
  (`vesselstack-telemetry-indexer.service`) does the same when every failed item is
  `signalk_auth_required`: it logs `telemetry index skipped N items: Signal K needs a read token; run:
  sudo vesselstackctl signalk-token request`, prints `"skipped": N` in its quiet result and exits 0, so the
  unit and `status` stay green; the items stay `ok: false` in its output. Any other failure still exits 1.
  A 401/403 from Home Assistant (for example the shore-power history) with a token set is recorded as
  `ha_auth_required` ("Home Assistant rejected VesselStack's API token"), not a raw HTTP error, and still fails
  the run: replace the Home Assistant token. When `HOME_ASSISTANT_TOKEN` is empty (it is optional), those items
  are a logged skip instead: `telemetry index skipped N items: Home Assistant token not set ...`, `"error_class":
  "ha_token_missing"` and `"skipped": N` in the quiet result, exit 0; see
  [Home Assistant token for Boat Chat](#home-assistant-token-for-boat-chat). If the Home Assistant credentials
  cannot be read at all (only a malformed `.mcp.json` compatibility file does that; unreadable env files read as
  "not set"), the items are `ha_config_invalid` and the run fails: fix or remove the file. The installer stops the
  telemetry sample and indexer timers before it builds the new virtualenv and starts them again only at the end
  (or on failure, or without `--start`), so neither runs against a half-upgraded install; a run of an older
  release during an upgrade could report `refresh_failed` with `ha_auth_required` although no token was set.
  After the installer (with `--start`) or `sudo vesselstackctl start` recreates the Home Assistant container,
  it waits up to 150 s (polling every 3 s) for Home Assistant's history API before it starts the timers,
  because a restarted Home Assistant answers `/api/` (401) before its history integration has loaded, and the
  first shore-power history refresh would then fail with a 404. The probe is an unauthenticated
  `GET /api/history/period` on `HOME_ASSISTANT_URL` (no token is sent; 200, 401 or 403 mean ready) and prints
  `Home Assistant history API ready after N s.`. It is skipped when Home Assistant is a disabled component or
  telemetry is off. If it times out the installer prints a `WARN` and starts the timers anyway, so an install
  never fails or hangs on it (worst case: 150 s more on a Home Assistant that is down). In the environment of
  the command, `VESSELSTACK_HA_READY_TIMEOUT` (seconds, default 150; `0` skips the wait) and
  `VESSELSTACK_HA_READY_INTERVAL` (default 3) change it. Rollback: set `VESSELSTACK_HA_READY_TIMEOUT=0`, or
  revert the change; the only effect is that the first telemetry run may again log a Home Assistant 404, which
  the next run (five minutes later) clears.
  The displays bridge logs a distinct line
  on 401 and warns when it is connected but has had no data for 120 s. Boat Chat says "Signal K
  requires a read token (owner: sudo vesselstackctl signalk-token request)".
- **Not recommended.** Signal K's **Allow Readonly Access** lets anyone on the network read position,
  MMSI and AIS. VesselStack never turns it on.
- **Upgrade.** A boat that already has Signal K security has no token after updating: approve the
  request once (the installer starts it; otherwise run `request`).
- **Rollback.** `sudo vesselstackctl signalk-token clear` removes the token from `vesselstack.env`,
  `boat-chat.env`, `nodered.env` and (when VesselStack wrote it) `displays-bridge.env`, and restarts
  the services; then revoke the device in Signal K under **Security > Devices**. The services fall back
  to anonymous reads (401 as before).

#### The data path is configured automatically

With `SIGNALK_MODE=docker` or `native`, `SIGNALK_DATAPATH_AUTOCONFIG=true` (the
default) makes the installer do the following once InfluxDB is up
(`scripts/configure-signalk-datapath.py`). Every step is skipped when it is
already done, so a re-run changes nothing:

1. **Plugin.** Installs `signalk-to-influxdb2` 2.3.0 (exact version,
   `--ignore-scripts`, no lock file) into `<data>/signalk`. Docker mode runs
   `npm` from the pinned Signal K image as uid/gid 1000; native mode runs it as
   the VesselStack user. A plugin that is already installed at that version or
   newer is left alone.
2. **NMEA 2000 provider.** With `SOCKETCAN_ENABLE=true`, adds a provider
   `vesselstack-n2k-<interface>` (`canbus-canboatjs`) to Signal K's
   `settings.json`, unless some provider already uses that interface. The file
   is first copied to `settings.json.vesselstack-<UTC time>.bak` (mode 0600,
   same folder), written atomically, and no other entry is touched. A
   `settings.json` that is not valid JSON, is a symbolic link or has an
   unexpected structure is never replaced: only this provider step is skipped,
   with a `WARN`, and the plugin and its configuration are still handled.
3. **Plugin configuration.** Writes
   `<data>/signalk/plugin-config-data/signalk-to-influxdb2.json` (mode 0600,
   owned by the Signal K account) only when that file does not exist: your own
   configuration is never overwritten. It records only your own vessel
   (`onlySelf`) into `INFLUXDB_RAW_BUCKET` at 1-second resolution. A missing
   DBRP (v1 database/retention-policy) mapping for the bucket is created first;
   InfluxDB 2.9 normally has a virtual one already.

The plugin gets its own token, `vesselstack-signalk-writer`, never the admin
token. Its scope is exactly: read this organization, **read and write the raw
bucket only** and read DBRP mappings (the plugin checks all three when it
starts, and a write-only token silently records nothing). Be aware of what that
means: the token can read the raw bucket back, which includes position data, and
it sits in plain text in the plugin configuration file, which Signal K
administrators can also see under **Server > Plugin Config**. Signal K already
holds the live position, so this adds a readable history only through that one
bucket. The file and the `.bak` copies are in the data tree, so
`vesselstackctl backup` includes them (backup archives are mode 0600). A re-run
that finds the configuration file missing creates a new token and deletes the
previous `vesselstack-signalk-writer` one.

**Privilege model.** The installer runs as root, but the folder
`<data>/signalk` belongs to the Signal K account (and in native mode that
account also runs the chat, Telegram and alert services while the installer
runs). So root only reads the environment file, calls the InfluxDB API and
starts `npm` through its unprivileged paths (`docker run --user`, or a child
started as the Signal K account). Every file operation inside that folder
(reading and backing up `settings.json`, creating `plugin-config-data`, writing
the plugin configuration) happens in a child process that first drops to the
Signal K uid/gid (supplementary groups cleared, then gid, then uid, then
checked) and works only relative to that folder, which root opened beforehand
without following a link (the data folder above it is not open to the Signal K
account in Docker mode), and creates its files as that account, so there is no `chown` and no root-owned follow-a-link step. The
new writer token reaches that child over a pipe, never a command line or the
environment. Every refusal that can be known in advance (an unwritable folder,
`plugin-config-data` being a link or a file) is detected before the token is
created, and a token whose configuration could not be written is deleted again.
Requests to InfluxDB never follow a redirect, so a token is not forwarded.

**npm prune guard.** `npm install` deletes anything in `node_modules` that
`package.json` does not list. Before installing, the helper runs the same
command with `--dry-run --json`; if it would remove any package (typically a
plugin installed by hand instead of from the App Store), the install is
skipped, with a `WARN` naming the packages. Nothing else is changed, Signal K is
not stopped, the installation still succeeds and `vesselstackctl doctor` keeps
warning (the reason is kept in `/var/lib/vesselstack/signalk-datapath-skipped`).
The guard cannot protect against `npm` being killed part-way (a power cut, or
the 10-minute timeout) in **native** mode, which can leave a partial
`node_modules`; rerunning the installer repairs it. In Docker mode a timed-out
`npm` container (`vesselstack-npm-<pid>`) is force-removed.
Fix it by adding those packages to `dependencies` in
`<data>/signalk/package.json` (or deleting them if unused) and rerunning the
installer. The VesselTwin preload does this for its own plugin.

**Operational impact.**

- The first run stops Signal K while the plugin is installed and starts it once
  afterwards (a brief gap in data); later runs do not touch it. Signal K is
  started again in both modes (Docker: `compose up`; native: `systemctl start
  vesselstack-signalk.service`) even when the helper failed, and a failure to
  start it is only a warning: this step never fails the installation.
- The plugin is about 49 MB (108 packages) in `node_modules`, downloaded from the
  npm registry. Its direct dependencies are version ranges, not pins, so the
  sub-dependencies npm resolves can differ between boats and over time.
- InfluxDB receives continuous writes (every Signal K path of your vessel, at most
  once a second) and the raw bucket grows according to `INFLUXDB_RAW_RETENTION`
  (30 days at first creation), so plan SD-card or SSD space.
- `--offline` installs skip this step with a warning because it needs the npm
  registry. If InfluxDB or the npm step fails, the installer warns and carries
  on; rerun it when the network is back. The helper's exit status is 0 (nothing
  to do), 10 (changed) or 11 (skipped by the prune guard).
- Existing mode is never modified: configure an output plugin yourself using
  the values in `/opt/vesselstack/config/vesselstack.env` (URL
  `http://127.0.0.1:8086`, `INFLUXDB_ORG`, `INFLUXDB_RAW_BUCKET`, and a token you
  create).

**Verify.** `sudo vesselstackctl doctor` prints, for managed modes only (always
`OK`, `INFO` or `WARN`, never `FAIL`):

- `OK   Signal K data reaches InfluxDB: newest point Ns ago ...` when the newest
  point of your vessel is under 2 minutes old;
- `WARN the Signal K InfluxDB writer token was rejected` when InfluxDB no longer
  accepts the token in the plugin configuration (after InfluxDB's data was wiped
  or restored from another install, or the token was deleted). Fix: delete
  `<data>/signalk/plugin-config-data/signalk-to-influxdb2.json` and rerun the
  installer, which creates a new token and configuration. The check sends the
  token to InfluxDB through the environment of `docker exec`, never an argument;
- `WARN` when it is older (or there is none in the last hour), when the plugin
  configuration is missing or disabled, when InfluxDB cannot be queried, when
  the install was skipped by the prune guard, and, with SocketCAN enabled, when
  the interface has received 0 packets (check the NMEA 2000 power, termination
  and wiring). A boat at the dock with the instruments off will rightly warn.

The **VesselStack Boat Overview** Grafana dashboard (below) fills as soon as
data arrives. Its five task rows, **Batteries**, **Tanks**, **Engine**,
**Navigation** and **Environment**, are collapsed until you open one. Panel
titles and series names use plain words. The dashboard follows `BOAT_UNITS`.
US customary shows °F, psi, ft and inHg. Metric shows °C, kPa, m and hPa.
Speed remains knots in both presets. Instrument displays and Home Assistant
show metric oil pressure in bar, while Grafana, the setup wizard and Boat Chat
use kPa for metric oil pressure.

**Roll back.** Set `SIGNALK_DATAPATH_AUTOCONFIG="false"` and rerun the installer
(this stops future runs only), then, as you need:

```bash
sudo vesselstackctl stop
# Stop recording: delete the plugin configuration (or disable the plugin in Signal K)
sudo rm /opt/vesselstack-data/signalk/plugin-config-data/signalk-to-influxdb2.json
# Undo the provider: restore the copy made before it was added
sudo ls /opt/vesselstack-data/signalk/settings.json.vesselstack-*.bak
# (copy it as the Signal K account, so ownership stays right: use its uid, 1000 in Docker mode)
sudo -u '#1000' cp /opt/vesselstack-data/signalk/settings.json.vesselstack-<time>.bak /opt/vesselstack-data/signalk/settings.json
# Remove the plugin (Docker mode shown; native: npm uninstall --ignore-scripts --prefix <data>/signalk as the VesselStack user).
# Look at what npm would remove first, and stop if it lists anything but signalk-to-influxdb2 and its own dependencies:
sudo docker run --rm --user 1000:1000 --cap-drop ALL -e HOME=/tmp -v /opt/vesselstack-data/signalk:/home/node/.signalk \
  -w /home/node/.signalk --entrypoint npm cr.signalk.io/signalk/signalk-server:<SIGNALK_VERSION> \
  uninstall --ignore-scripts --dry-run --no-audit --no-fund --no-package-lock signalk-to-influxdb2
sudo docker run --rm --user 1000:1000 --cap-drop ALL -e HOME=/tmp -v /opt/vesselstack-data/signalk:/home/node/.signalk \
  -w /home/node/.signalk --entrypoint npm cr.signalk.io/signalk/signalk-server:<SIGNALK_VERSION> \
  uninstall --ignore-scripts --no-audit --no-fund --no-package-lock signalk-to-influxdb2
sudo vesselstackctl start
```

Then revoke the token: in the InfluxDB UI (**Load Data > API Tokens**) delete
`vesselstack-signalk-writer`. Recorded data stays in the bucket.

**If the token is rejected** (doctor says so, or the Signal K log shows
`signalk-to-influxdb2 unauthorized access`): delete
`<data>/signalk/plugin-config-data/signalk-to-influxdb2.json`, rerun
`sudo ./install.sh` and restart Signal K; the previous
`vesselstack-signalk-writer` token, if InfluxDB still has it, is replaced.

The installer provisions a one-minute mean downsample task into
`INFLUXDB_HISTORY_BUCKET`. Confirm it is running before depending on Boat
Chat's long-term engine, fuel, or battery analysis:

```bash
sudo docker exec vesselstack-influxdb influx task list \
  --org vesselstack --token "$(sudo sed -n 's/^INFLUXDB_TOKEN=//p' /opt/vesselstack/config/vesselstack.env)"
```

Upgrades from 0.x retain any previously configured InfluxDB bucket names
when those settings are absent, so existing history remains accessible.

Start, restart and the backup restart path all run `scripts/bootstrap-influx.sh`,
which first waits (up to 120 s, `INFLUXDB_READY_TIMEOUT`) for InfluxDB to report
healthy. A failed `bucket list` is retried and then reported as an error; a
bucket is created only when a *successful* listing lacks it. The admin token is
handed to the `influx` CLI through the environment, never as a command-line
argument. The one-minute downsample task averages **numeric fields only**
(string and boolean fields such as navigation state or relay status are dropped
before `mean()`, which would otherwise fail the whole run); an existing task from
an older release is updated in place to this version.

**Downsample task version 3.** For each one-minute window the task now writes `value` (the mean) plus `min` and
`max` for linear Signal K `value` fields. For directions (heading, course over ground, wind direction, current set,
bearings) and signed angles (apparent and true wind angle, yaw) it writes `sin` and `cos` means and sets `value` to
the vector-mean angle in radians (`[0, 2π)` for directions, `(−π, π]` for signed angles), with no `min` or `max`.
Other fields (such as latitude and longitude) keep the mean only. `scripts/bootstrap-influx.sh` replaces a version 2
task in place and is idempotent. The list of circular paths lives in `boat-chat/signalk_units.py`; regenerate the
Flux regexes with `cd boat-chat && python3 -c 'import app; print(app.downsample_circular_regexes())'`
(`tests/test_downsample_v3.py` fails on drift). **Impact:** the history bucket holds about three times as many points
per linear field. A custom Flux, Grafana or Node-RED query on the history bucket must filter
`r._field == "value"` (`tests/test_history_field_filters.py` checks the bundled ones); through InfluxQL/DBRP, select
`value` explicitly. To average a direction over a longer window, use `sin` and `cos`, not `value`.
**Rollback:** restore the version 2 Flux and `TASK_VERSION=2` in `scripts/bootstrap-influx.sh` and rerun it; the
extra fields age out with the bucket retention. **Not verified:** the new Flux was not executed against InfluxDB;
check it on InfluxDB 2.x before relying on it (see [VALIDATION.md](../VALIDATION.md)).

#### Prometheus data and retention

Prometheus stores its metrics in `<data>/prometheus` (bind mount at `/prometheus`;
the image runs as uid/gid 65534, so the installer creates it `65534:65534`, mode
0750, before `compose up`). It survives container re-creation and is included in
`vesselstackctl backup` and `restore` with the rest of the data directory.
`PROMETHEUS_RETENTION` (default `30d`; `720h`, `30d` or `8w`; `0` is not accepted)
sets `--storage.tsdb.retention.time`, so metrics older than the window are deleted
automatically. `vesselstackctl doctor` fails when the directory is not writable by
uid 65534 (fix: rerun the installer, or `sudo chown -R 65534:65534 <data>/prometheus`).
Upgrade note: releases before 0.4.4 kept metrics in an anonymous Docker volume. That
volume is left untouched; after updating, Prometheus starts with an empty store and the
old history stays in the orphaned volume until you remove it with `docker volume prune`
(nothing is copied or deleted automatically). Rollback: restore a backup made before the update;
the installer refuses downgrades. New metrics stay in `<data>/prometheus`.

#### Raw data retention

Keeping the full-resolution bucket (`INFLUXDB_RAW_BUCKET`) forever eventually fills
the boat's disk, so new installs create it with a 30-day retention
(`INFLUXDB_RAW_RETENTION`, default `30d`); the one-minute history bucket keeps one year. **Upgrades never change an existing bucket
implicitly**, because shortening retention permanently deletes older raw data.
To apply a window to an existing install, set `INFLUXDB_RAW_RETENTION` (for
example `90d`, or `0` to keep forever) in `vesselstack.env` or the Control Panel
and run `sudo vesselstackctl restart` (or the installer with `--start`); the
bootstrap step then runs `influx bucket update`. Back up first. Removing the
value later does not restore deleted data and leaves the bucket's current
retention as is. `vesselstackctl doctor` warns when the data filesystem is more
than 80 % full (`VESSELSTACK_DISK_WARN_PERCENT` overrides the threshold) and
prints the size of the data directory.

#### Rotating secrets

`INFLUXDB_PASSWORD`, `INFLUXDB_TOKEN` and `GRAFANA_ADMIN_PASSWORD` are read by
InfluxDB and Grafana only when their data volumes are first created, so they are
**read-only in the Control Panel**: editing the file alone would make the config
disagree with the running service. To rotate one deliberately, change it inside
the service first, then update `config/vesselstack.env`, then re-apply:

- Grafana: `docker exec vesselstack-grafana grafana cli admin reset-admin-password NEW`
- InfluxDB password: `docker exec -e INFLUX_TOKEN=... vesselstack-influxdb influx user password -n boatadmin -p NEW`
- InfluxDB admin token: create a new all-access token with `influx auth create`,
  put it in `INFLUXDB_TOKEN`, run `sudo ./install.sh --config /opt/vesselstack/config/vesselstack.env --start`,
  then delete the old token with `influx auth delete`. Grafana, Boat Chat and the alerts use the read-only
  `INFLUXDB_READ_TOKEN`; to replace it, remove that key from the settings file and rerun the installer with
  InfluxDB running: it deletes every `vesselstack-stack-reader` token and creates a new one.

`MQTT_PASSWORD` is editable: the Mosquitto password file is created only when
missing and otherwise updated in place (other users are kept) when the
username/password changed since the last run, so re-running the installer
does not reset MQTT credentials. Update Home Assistant's MQTT integration to match.

#### Virtual CAN for home-lab replay

On a lab machine without a CAN adapter you can replay a recorded log into a
virtual CAN interface and let Signal K read it as if it were the boat bus. Set

```bash
SOCKETCAN_ENABLE="true"
SOCKETCAN_INTERFACE="vcan0"
VESSELSTACK_CAN_CREATE_VCAN="true"   # creates vcan0 (modprobe vcan + ip link add) at boot
```

For `vcan*` interfaces the unit only brings `vcan0` up (when it is down): virtual
CAN has no bitrate and rejects `type can`/`restart-ms`, so `SOCKETCAN_BITRATE` is
ignored. With the default `VESSELSTACK_CAN_CREATE_VCAN=false` the interface must
already exist (`sudo ip link add dev vcan0 type vcan`). Physical `can*` interfaces
are unchanged (bitrate 250000 by default, never auto-created). Then replay a
log you recorded yourself with `candump -l can0` using `can-utils`:

```bash
sudo apt install can-utils
canplayer -I /path/to/your-candump.log vcan0=can0   # add -l i to loop forever
```

Point the Signal K NMEA 2000/SocketCAN connection at `vcan0`. Recorded logs
contain vessel identifiers and positions: keep them outside the repository (the
public-tree check rejects `.log` files) and never commit or share them.

#### NMEA 2000 delivery check

Signal K can keep answering while its SocketCAN connection has gone quiet. Its
web page works, a battery monitor or Home Assistant keeps writing to InfluxDB,
and no engine or tank reading arrives. The Signal K endpoint check and the
stale-data check cannot see that. The NMEA 2000 delivery check can.

It runs with `SOCKETCAN_ENABLE=true` in every Signal K mode: `docker`,
`native` and `existing`, your own Signal K. It has no setting of its own.
`sudo vesselstackctl doctor` runs it once, listening for 5 s.
`sudo vesselstackctl nmea2000 verify` gives a receipt for an installation or
update (see below). With alerts on (`ALERTS_ENABLE=true`) it also runs every
minute, listening for 2.5 s. Alerts stay off until you turn them on.

**Only a Signal K on this computer.** The check reads this computer's CAN
interface, so it judges only a Signal K that runs here. `SIGNALK_URL` must be
`localhost`, a loopback address such as `127.0.0.1` or `[::1]`, or an IP
address of one of this computer's interfaces, written as a literal address. No
host name is looked up, so `http://boat.local:3000` is not checked. Neither
are short or numeric IPv4 forms, an IPv6 zone, a user name in the URL or a
query. A `SIGNALK_URL` on another computer is never assumed to read this
computer's CAN interface. Either way the check reports `could not be checked`
and sends nothing to that address, not even the read token. `vesselstackctl`
passes this computer's addresses from `ip -o addr show`. The alerts unit reads
them from `/proc/net`. A managed Signal K uses `http://127.0.0.1:3000` when
`SIGNALK_URL` is empty. In existing mode, an empty `SIGNALK_URL` is not
checked.

The check connects to the literal address it verified: `localhost` becomes
`127.0.0.1`. With `https://`, the certificate must therefore be valid for that
IP address and trusted by the system. A certificate issued only for
`localhost` or a host name, or a self-signed one, fails that check. The result
is then `could not be checked` (Signal K did not answer), or `NOT VERIFIED` in
a receipt, and never a pass or a warning. Certificate checks are never turned
off. Keep the existing secure configuration; a certificate that covers the verified literal address is required for HTTPS verification.

**Access.** The check uses the read token that `sudo vesselstackctl
signalk-token request` saved (`SIGNALK_READ_TOKEN`), as Boat Chat does. It asks
for no other credential and files no request itself. A Signal K that allows
reading without signing in needs no token. A secured Signal K without a valid
token gives `could not be checked`, with the `signalk-token request` advice,
and never a warning.

How it decides, for your own vessel only (`vessels/self`):

1. It reads Signal K once.
2. It opens a receive-only `CAN_RAW` socket on `SOCKETCAN_INTERFACE`. The
   socket gets NMEA 2000 data frames only. For each frame it notes the message
   type (PGN) and the source address.
3. It reads Signal K again and compares the values that came through the
   Signal K connection for that interface. Each value is matched by its
   source reference and PGN.

The check finds the connection in one of two ways. With a managed Signal K, it
reads VesselStack's `settings.json`. With your own Signal K it uses the values
alone: it never reads your Signal K's settings. A source reference of the form
`can0.43` (a connection named after the interface, in any letter case) or
`vesselstack-n2k-can0.43` identifies the connection. Other labels are matched
by PGN and source address alone. A value from another label that matches
neither is another source, such as a network gateway.

If matching values moved on between the two reads, data is delivered. Data is
not delivered when two things are both true:

- the bus carried at least 3 frames from devices that Signal K has shown
  through that connection before;
- none of those values moved on.

A device that Signal K has never shown through the connection proves nothing
either way. Think of a Signal K that started without opening its CAN
connection. Then the result is `not verified`: it is neither a pass nor a
warning. Such frames count only when they are in a short list of engine, tank,
electrical, navigation and environment PGNs. With source priorities set (in
`settings.json`, so only with a managed Signal K), navigation and environment
types are left out of that list. Timestamps are only compared with each other,
so a wrong system clock does not change the result.

| `doctor` line | Meaning |
| --- | --- |
| `OK ... reaches Signal K` | Matching values moved on during the check. An extra `INFO` line says when some frequent message types did not update. That is normal for a device that sends "not available" values. |
| `WARN ... is not reaching Signal K` | The bus carried at least 3 frames from devices that Signal K has shown through that connection before, and none of them updated. The line gives the frame count, the message categories and the age of Signal K's newest value from that interface. |
| `INFO ... not verified` | Frames arrived, but Signal K shows no value that ever came from these devices through that connection, so there is nothing to compare. Check **Data Browser** for values from the interface. |
| `INFO no NMEA 2000 frames ...` | A quiet bus. This is normal when engines and instruments are off. |
| `INFO ... the same devices reach Signal K through another connection` | Another Signal K connection, such as a network gateway, delivers the same devices' data. |
| `INFO ... not checked` | VesselStack is stopped for a backup or restart, an installation or update has not finished, or a managed Signal K is stopped or started less than 2 minutes ago. |
| `INFO ... could not be checked` or `could not be compared` | `SIGNALK_URL` is not provably on this computer. Or Signal K did not answer, or refused the read (run `sudo vesselstackctl signalk-token request`). Or the frames carry no comparable message type. The passive listener may also be unavailable. Then only the kernel's receive counter is read, and the check never warns. |
| `WARN SocketCAN interface ... is missing` or `is down` | No NMEA 2000 data can reach Signal K. Check the adapter and `vesselstackctl status`. |

**What to do after a warning.** Nothing was restarted. The advice depends on
the mode:

- **Managed Signal K** (`docker` or `native`). Check **Server > Data
  Connections** and the Signal K log. When a short pause of Signal K data is
  safe, run `sudo vesselstackctl restart`: chartplotter apps and engine
  readings stop for about a minute.
- **Your own Signal K** (`existing`). VesselStack does not manage it:
  `sudo vesselstackctl restart` restarts neither that Signal K nor its CAN
  connection. Check its **Server > Data Connections** page and its log. Restart
  it yourself only when the boat is docked and a pause of its data is safe.
  Then run the check again.

**Install and upgrade receipt.** `sudo vesselstackctl nmea2000 verify` runs up
to 3 passive checks, 10 s apart (`--samples 1` to `5`, `--interval 0` to `60`,
`--window` up to 30 s). It stops at the first delivered result. It prints one
receipt, with `--json` for scripts:

| Receipt | Exit | Meaning |
| --- | --- | --- |
| `PASS` | 0 | At least one check saw Signal K update values from the interface. |
| `DEGRADED` | 4 | At least 2 checks found frames from known devices and no update, and none passed. The receipt carries the mode's advice. |
| `NOT VERIFIED` | 3 | Anything else: a quiet bus, no source evidence, another connection, a Signal K that did not answer or refused the read, a `SIGNALK_URL` not on this computer, a backup in progress, a missing helper, or a check that did not finish. |
| `NOT APPLICABLE` | 0 | SocketCAN is off or Signal K is not used. |

Any other exit status means the command did not run the check: for example 1
for an unfinished restore, or 75 while another operation holds the lifecycle
lock. Treat it as `NOT VERIFIED`. No data is never a pass. `NOT VERIFIED` is
not proof of delivery or of a fault. Run it again with the engines or instruments on. `sudo vesselstackctl
nmea2000 check` runs one check and prints the `doctor` line. Both commands
take the lifecycle lock, so a backup, restart, restore or update cannot begin
in the middle of the check. They hold it for as long as they run: `check` up to
40 s, and `verify` about 4 to 30 s with the defaults. The largest options
(`--samples 5 --interval 60 --window 30`) can take up to its 600 s limit.
While it is held, `vesselstackctl start`, `restart`, `backup`, `update` or
`restore` started by hand exits 75 ("lifecycle lock is busy") and changes
nothing: run it again afterwards. A scheduled backup that starts then is
recorded as `skipped_busy` and is not run until its next time. The boot-time
resume waits up to 600 s for the lock, and the homepage refresh up to 240 s.
Run a long `verify` when no backup is due. An installer or update that already holds the lock
can call `vesselstackctl nmea2000 verify` as it is. For such flows, the
shell function `can_delivery_run TIMEOUT check|verify [OPTIONS]` in
`vesselstackctl` runs the helper the same way and returns its exit status. The
helper never inherits the lifecycle lock's descriptor: `can_delivery_run`
closes it for the helper only, and `vesselstackctl` keeps holding the lock.

**The installer's receipt.** `install.sh --start` runs `vesselstackctl
nmea2000 verify` once, with its default 3 checks. So do `vesselstackctl update`
and Control Panel updates, which run it. It runs after every service has
started and after the installation is recorded as finished: while
`config/install-in-progress` exists, the check reports "an installation or update
has not finished". The installer holds the lifecycle lock and passes it on, so
the check never waits for it, and no backup, restart or restore can begin
during it.

| Installer line | When |
| --- | --- |
| `NMEA 2000 delivery receipt: PASS` | A check saw Signal K update values from the interface. |
| `... DEGRADED`, then `WARNING: NMEA 2000 data is not reaching Signal K` | At least 2 checks found frames from known devices and no update, and none passed. The mode's advice follows, and the warning says not to restore or roll back for this. An older release takes the interface down and up again. |
| `... NOT VERIFIED (... passive checks)` | A quiet bus, a Signal K that did not answer or refused the read, a Signal K that started less than 2 minutes ago, a `SIGNALK_URL` not on this computer, and the other cases above. |
| `... NOT VERIFIED (reason; nothing was restarted)` | The check did not run or did not finish: the lifecycle lock was busy (75), `vesselstackctl` could not be run, it returned another status, or it passed the time limit. |
| `... NOT VERIFIED (not checked during a restore)` | A restore runs the installer within its own time limit, so the check is left to you. |
| `... NOT VERIFIED (the installation has not finished ...)` | InfluxDB failed, so the installation is unfinished and exits 1 as before. |
| `... NOT APPLICABLE` | SocketCAN is off or Signal K is not used. |

The receipt never changes the installer's exit status. A finished update stays
finished and is never rolled back or restored because of it. Nothing is
restarted, your own Signal K least of all. The check takes about 4 s when it
passes and about 30 s otherwise. `VESSELSTACK_N2K_RECEIPT_TIMEOUT` caps it
at 180 s by default (1 to 600). After that the installer reports `NOT VERIFIED`
and goes on. Because the helper's own time limits are shorter, the cap is
reached only if something hangs.

After an update from 0.22.1 or older with `SIGNALK_MODE=existing`, when a
pre-update backup was taken, the installer first prints a `NOTE`. That older
release's backup took the CAN interface down and up once, and your Signal K may
have lost its NMEA 2000 data. See the
[changelog](../CHANGELOG.md#fixed-nmea-2000-stopped-reaching-an-existing-signal-k-server-after-a-backup-or-update).
A receipt that is not `PASS` then ends with the recovery. With the engines or
instruments on, check that your Signal K shows fresh NMEA 2000 data. If it has
stopped, restart that server yourself, and only when the boat is docked and a
pause of its data is safe. The installer cannot tell whether the boat is
underway, so it never acts on its own.

With alerts on, one bad minute is not enough. An alert needs 3 runs in a row
that found frames Signal K did not take in, then a 5-minute hold. One good run
resets the count. A quiet bus, a stopped Signal K, a backup, "not verified" or
"cannot tell" neither counts nor clears. The message ends "Nothing was
restarted. Run: sudo vesselstackctl doctor". It repeats every
`ALERT_REPEAT_MINUTES`, and "NMEA 2000 data is reaching Signal K again."
follows recovery.

**What it never does.** It never transmits a CAN frame. It never starts, stops
or restarts Signal K or any other service, and never changes a setting. It
never turns alerts on. It reports categories and counts only: never source
addresses, device names, your vessel's identity, the Signal K address or the
token. It runs as the VesselStack service user. A raw CAN socket needs no
capability, and the script refuses to run as root (exit 5). `vesselstackctl`
passes the read token on standard input, in an otherwise empty environment.
Requests to Signal K ignore proxy settings and never follow a redirect.

**Operational impact.** `doctor` takes about 6 s longer with SocketCAN on.
An installation or update with SocketCAN on takes about 4 to 30 s longer
for the receipt, at most 180 s.
`nmea2000 verify` takes about 4 s when its first check passes, and about 30 s
with the default 3 checks. With alerts on, each run listens for 2.5 s and
reads `vessels/self` twice. The alerts
unit allows `AF_CAN` sockets (`RestrictAddressFamilies`). It still has no
capabilities, and `ProtectKernelModules` stops it loading the CAN modules. If
the socket cannot be opened, the check falls back to the receive counter and
never warns.

**Limits.** It shows that delivery failed, not why. Signal K logs and **Server >
Data Connections** tell you more. It reads `vessels/self`, so NMEA 2000 data
that Signal K maps elsewhere is not judged. It does not check the
InfluxDB-to-VesselTwin leg. With your own Signal K, the check knows the
connection only from its values. A label that names neither the interface nor
`vesselstack-n2k-` is matched by PGN and source address alone. A Signal K
whose values carry no PGN and no such label is reported as `could not be
checked`. A Signal K at a host name, or on another computer, is not checked.
The installer's receipt only reports. Recovery is left to you. A guarded,
opt-in recovery could follow later. It would have to go through the
lifecycle lock, respect manual stops, backups, restores and updates, and never
act while underway or when that is unknown.

**Verify.** Run `sudo vesselstackctl nmea2000 verify` with the engines or
instruments on. The receipt should be `PASS`. `sudo vesselstackctl doctor`
shows the same result on its `NMEA 2000` line. With alerts on, run
`sudo vesselstackctl alerts status`. On a lab machine with `vcan0` (see above),
replay a log, then turn the Signal K connection off under **Server > Data
Connections** while the replay continues. The receipt should become
`DEGRADED` and `doctor` should warn. Turn the connection back on and both
should report a pass again.

**Rollback.** The check has no switch of its own. `doctor` and `nmea2000` only
report, and the alert stops when you turn the alerts off (see
[Alerts](#alerts)). An earlier release has no `nmea2000` command, and neither
runs nor removes
`/usr/local/libexec/vesselstack/vesselstack-can-delivery.py`, so the file stays
unused after a downgrade. Restoring a backup made before this change removes
it. Nothing else changes.

### Grafana

Open `http://HOST:43000`. Retrieve the generated initial password locally:

```bash
sudo grep '^GRAFANA_ADMIN_PASSWORD=' \
  /opt/vesselstack/config/vesselstack.env
```

The installer provisions the `VesselStack InfluxDB` and `VesselStack Prometheus` data sources, the
**VesselStack System Health** starter dashboard and the **VesselStack Boat Overview** dashboard. What the
Boat Overview shows, the `INFLUXDB_RAW_BUCKET` rule and how to extend the dashboards are in
[Installation: Grafana](INSTALLATION.md#grafana). Grafana reads InfluxDB with the read-only
`INFLUXDB_READ_TOKEN`. Its InfluxDB data source defaults to the history bucket; a panel you write on that bucket
must filter `r._field == "value"` (see [Signal K and InfluxDB](#signal-k-and-influxdb)). On Homepage, **See charts and history** opens Boat Overview.

Expand **Batteries**, **Tanks**, **Engine**, **Navigation** or **Environment**.
All five rows start collapsed. Plain series names help you distinguish engines
and batteries. Each tank type has its own chart. True and magnetic course
appear as separate point charts.

The installer sets Boat Overview units from `BOAT_UNITS`.

| Display units | Temperature | Oil pressure | Depth | Air pressure | Speed |
| --- | --- | --- | --- | --- | --- |
| US customary (default) | °F | psi | ft | inHg | knots |
| Metric | °C | kPa | m | hPa | knots |

For metric oil pressure, instrument displays and Home Assistant use bar.
Grafana, the setup wizard and Boat Chat use kPa.

### Boat Chat

When browser alerts are enabled, Boat Chat checks for updates while the page is open for devices signed in with a passphrase, pairing code, or access code. Background status checks keep keyboard focus on the current observation or alert action while it remains available.

Open `http://HOST:8765`. The page opens on **Overview** (boat condition, observations, what
needs attention and suggested actions); **Chat** is the question box. **More** holds
**Trips & jobs** (maintenance, last trip, nearby vessels and your position), **Questions** and **Settings**. When an access
code is required, choose **Connect** and enter it; it is kept in that browser tab only. The
access code is `BOAT_CHAT_ACCESS_TOKEN` in `config/boat-chat.env`, and the **Admin code**
(`BOAT_CHAT_SETTINGS_TOKEN`) authorizes changing Settings. The default `local` provider sends
nothing to an external model.

On **Overview**, a relevant item under **Needs attention** links to its Home
Assistant dashboard. Boat Chat uses the configured `HOME_ASSISTANT_URL`,
including its port and path prefix. If the address points to the boat computer
itself, the link uses the boat hostname on supported local connections. For a
Boat Chat-only SSH tunnel or an HTTPS proxy, Overview explains how to reach Home
Assistant separately. Boat Chat never includes credentials in the link.

![Boat Chat Overview with fictional readings and a Home Assistant dashboard link](images/boat-chat-overview.png)

Settings, the admin code, API access rules, telemetry refresh, optional host metrics, timezone
and units are in [Boat Chat setup](BOAT_CHAT.md); providers are in
[Boat Chat providers](../boat-chat/README.md).

How Boat Chat converts Signal K units, how it treats stale readings and what the answers state about data age are in
[Boat Chat setup: Signal K units and data age](BOAT_CHAT.md#signal-k-units-and-data-age).

Boat Chat limits and history. Requests time out after 15 seconds, the request body is read before a chat slot
is taken, and a message may hold at most 4000 characters. `/api/models` needs access and caches the Ollama list
for 60 seconds; `/health` gives only limited detail without access. The `Host` name check applies to
`/api/auth/*`, device-credential requests and, in open mode, all `/api/*`; access-code users who arrive through
another name are not affected. The Claude CLI provider receives the prompt on standard input from a temporary
directory. History is read in 31-day chunks with a cap of 100 000 rows; a question that needs more gets a message
asking to narrow the period. Indexed summaries are cached for 45 minutes. Measurement, bucket and path names are
escaped in queries, and names with control characters are skipped.

Averages of directions (heading, course, bearing, wind direction; wind angles and yaw in -180 to 180) are vector
means built from per-window sine and cosine means, and directions have no min or max. Below a steadiness of 0.3 Boat
Chat says "no steady direction". Min and max come from a separate query over the stored points and name the time of
each. With downsample task version 3 the history bucket keeps each minute's minimum and maximum, so the answer
says the values are "raw readings (kept as one-minute minimum and maximum)"; on history written before version 3 it
falls back to "one-minute averages", where a dip shorter than a minute is not visible. Battery voltage min and max work the same way. If that
query fails, Boat Chat falls back to the window averages and says so (for example "15-minute averages"). Direction
averages use the stored `sin` and `cos` means, with the same fallback for older history.

**Daily token budget.** `BOAT_CHAT_DAILY_TOKEN_BUDGET` (whole tokens; empty or `0` = off) caps answer-model tokens
per boat-local day (`BOAT_TIMEZONE`, UTC if unset). It covers the browser, Telegram, web search, and the primary
and fallback providers, lookup steps and connection tests. When it is reached no provider is called until midnight; answers from local telemetry
still work. Usage is what the provider reports, or an estimate of about 4 characters per token when it reports none.
The last call can overshoot, and two questions answered at once can together pass the budget. It is a token cap, not a money cap (there is no price table). The day's total is
in `$BOAT_CHAT_STATE_DIR/memory/chat-budget.json`; a corrupt file is moved to `*.corrupt-<time>` and the day restarts
at 0. **Rollback:** unset it or set `0`; deleting the file resets today's count.

Battery state of charge with Signal K units `ratio` is converted as the specification says (1.0 = 100 %); without
metadata, a value above 1.2 is read as a percentage. An over-full tank or battery shows `100% (sensor reads N%)`
instead of Unavailable. After changing `BOAT_CHAT_EMBEDDING_MODEL`, memory search uses full-text only until the
index is rebuilt (`sudo vesselstackctl reindex`). `/api/maintenance` answers 400 for a malformed request and 503
when the store cannot be written, and never saves part of a request. Owner records are in
`boat_owner.sqlite`; see [Owner data](BOAT_CHAT.md#owner-data).

Version 0.21.1 adds [AI services and boat lookups, maintenance by engine hours and clearer fuel periods](BOAT_CHAT.md#ai-services-and-boat-lookups).
The models and listed prices are in the [model catalogue](../boat-chat/model_catalog.json).

### Control Panel

The Control Panel is the browser page for looking after VesselStack: status, backups, settings,
updates and repairs. In the default easy sign-in mode it is on the boat network and one boat code
opens it ([daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes));
`sudo vesselstackctl panel-access lan|local` changes only its bind. You can also sign in with the token
from `sudo grep '^CONTROL_PANEL_TOKEN=' /opt/vesselstack/config/control-panel.env`; pasting the whole
`CONTROL_PANEL_TOKEN=...` line works too. **Limitation:** on plain HTTP (`panel-access lan`) the
code or passphrase and device token cross the network unencrypted. For privacy use strict mode
with the SSH tunnel.

Choose a passphrase once (`sudo vesselstackctl passphrase set panel`) or pair a phone with a link or
QR code (`sudo vesselstackctl panel-link`); the token keeps working. Boat Chat has its own crew
passphrase and pairing. Each step, its limits, rollback and verification are in the
[Control Panel guide](CONTROL_PANEL.md): [open the panel](CONTROL_PANEL.md#open-the-panel),
[sign in](CONTROL_PANEL.md#sign-in) and [sign-in details, rollback and verification](CONTROL_PANEL.md#sign-in-reference),
[the tabs](CONTROL_PANEL.md#the-tabs), [updates](CONTROL_PANEL.md#updates) and
[when the panel cannot connect](CONTROL_PANEL.md#when-the-panel-cannot-connect). Boat Chat sign-in is in
[Boat Chat setup](BOAT_CHAT.md#sign-in-with-a-crew-passphrase).

On a phone, open **More** for **Displays**, **Updates**, and **Repair**.
Choose **Save and apply** to put your edits into effect. This can restart or
recreate affected services. **Save only** writes your changes to disk. When
you are ready, choose **Apply saved settings** in **Settings**, even from
another device. Check **Home** and verify the change in the affected service.

Control Panel behaviour. A request that stalls, including a stalled body, is closed after 15 seconds with the
one-line `Request timed out`. Pairing has its own throttle budget. Sign-in throttling uses a monotonic clock
and keeps separate global budgets of 20 failed passphrase attempts and 200 failed pairing attempts per window,
with the per-address backoff shared between them; the sign-in store file is always mode 0600. The host allow-list
admits a `Host` without a port when `CONTROL_PANEL_ALLOWED_HOSTS` names `name:443` or `name:80` (a reverse proxy).
Commands the panel runs (Compose, the installer, `vesselstackctl`) start from a minimal environment: `PATH`, `HOME`,
`LANG`, `LC_*`, `TERM`, proxy variables, `DOCKER_HOST`, `DOCKER_CONFIG`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `TZ`, the
panel's `VESSELSTACK_ROOT`, `VESSELSTACK_ENV` and `VESSELSTACK_SYSTEM_ROOT`, and its own flags. Everything else comes from `vesselstack.env`,
so a saved setting takes effect without restarting the panel and the panel's tokens no longer reach child
processes.

### Homepage (the front door)

Open `http://HOST` (port 80) or `http://BOATNAME.local`. [Homepage](https://gethomepage.dev) shows task-named
tiles and follows the address you opened it with. Common tiles include **Ask your boat**, **Automate your boat**,
**Open boat data**, **Open instrument panels**, **See charts**, **Review the logbook**, **Watch the anchor**,
**See nearby vessels**, **Manage displays**, **Manage equipment**, **Set up boat data**, **Build automations**,
**See charts and history**, **Explore saved readings**, **Check system performance**, **Manage VesselStack**
and **Pair VesselTwin** when each feature is
available. The Control Panel tile links only
when `panel-access` is `lan`; otherwise a note explains how to reach it through an SSH tunnel. Choose its
palette, heading, tile layout and clock in **Control Panel → Settings → Homepage**; the manual keys are
`HOMEPAGE_THEME`, `HOMEPAGE_COLUMNS`, `HOMEPAGE_HEADING` and `HOMEPAGE_CLOCK`, followed by
`sudo vesselstackctl homepage sync`. Tiles, your own tiles and bookmarks, the allowed host names and the
file permissions are in [Installation: Homepage](INSTALLATION.md#homepage-the-front-door).

**Heimdall was removed.** Updating removes the old Heimdall container and image and leaves `/opt/vesselstack-data/heimdall` for you to delete; see [Upgrading from 0.6.x or older](UPDATING.md#upgrading-from-06x-or-older).

## Marine essentials (optional)

Off by default (`SIGNALK_MARINE_BUNDLE="false"`). With `SIGNALK_MARINE_BUNDLE="true"` in a **managed** Signal K mode
(`docker` or `native`; `existing` mode is never modified) the installer gives you what Venus OS Large advertises for
the same job:

| What | Where it comes from | Result |
| --- | --- | --- |
| NMEA 0183 for chartplotter apps | `@signalk/signalk-to-nmea0183` 1.16.2, **bundled with Signal K v2.27.0** | RMC, GGA, GLL, VTG, ZDA, DBT, DPT, MWV (apparent), HDM, HDT, MTW and barometer XDR sentences on **TCP 10110** |
| Anchor alarm | `signalk-anchoralarm-plugin` 2.0.1, installed | Web app at `/signalk-anchoralarm-plugin/` on the Signal K address |
| Automatic logbook | `@meri-imperiumi/signalk-logbook` 0.15.1 and `@meri-imperiumi/signalk-autostate` 0.6.4, installed | Web app at `/@meri-imperiumi/signalk-logbook/`; autostate records the moored, anchored, sailing and motoring changes |
| Instruments | `@mxtommy/kip` 4.8.0, **bundled with Signal K** | Web app at `/@mxtommy/kip/` |
| Charts | `@signalk/freeboard-sk` 2.22.1, **bundled with Signal K** | Web app at `/@signalk/freeboard-sk/` |

The Homepage gets KIP, Freeboard, Logbook and Anchor alarm tiles that open these on the Signal K address.

Native mode gets the three bundled packages from the same `npm install signalk-server` that installs Signal K itself. The data directory is part of every VesselStack backup.

**What the installer does** (the same helper as [Signal K and InfluxDB](#signal-k-and-influxdb), with the same rules:
npm runs as the Signal K user with `--ignore-scripts --save-exact`, a dry run first refuses to install when npm would
remove packages that `package.json` does not list, and Signal K is stopped once and started again only when something
changed): it installs the three pinned packages into the Signal K data directory and writes
`plugin-config-data/sk-to-nmea0183.json`, `anchoralarm.json`, `signalk-logbook.json` and `signalk-autostate.json`
**only when the file does not exist**, so your own settings are never overwritten. Signal K's NMEA 0183 TCP server
(interface `nmea-tcp`) is on by default; the installer edits `settings.json` only if you had set that interface
explicitly to `false` (a `.bak` copy is made first and no other key is touched). It needs the npm registry, so an
offline install skips it with a warning; rerun online. Without `SIGNALK_DATAPATH_AUTOCONFIG` the bundle still runs on
its own.

**Connect a navigation app** (Navionics, iSailor, Aqua Map and similar): add a TCP connection to the boat computer's
address, port **10110**. The port is read-only for nav apps in practice and has **no password**, so it is dropped by
the firewall on the untrusted interface (`VESSELSTACK_UNTRUSTED_INTERFACE`), like the other administrative ports. If
your phone or tablet reaches the boat through that interface, allow it in strict mode with
`VESSELSTACK_FIREWALL_ALLOW_TCP="22,10110"` (keep the `22`) and rerun the installer; in the default mode, join the
trusted network instead.

**Anchor alarm.** Open the Anchor alarm tile, drop the anchor at the boat's position and set the radius. Alarms are
Signal K notifications, so they reach a Signal K notification client; VesselStack's own Telegram alerts are not wired
to them. Check the alarm sound works on your display before relying on it.

**Logbook.** Entries (which contain **positions**) are stored in the Signal K data directory
(`${VESSELSTACK_DATA}/signalk`), so they are in VesselStack backups and in the Signal K directory you copy elsewhere;
treat both as private. Manual entries are made in the Logbook app.

**Operational impact.** About 64 MB of extra npm packages under `${VESSELSTACK_DATA}/signalk/node_modules` (the three
pinned packages pull 40 packages in total; their sub-dependencies are **not pinned**, and `--no-package-lock` is used,
as for the InfluxDB plugin), a few more Signal K plugins running, and one more listening port (10110). Venus OS
comparison: Venus OS Large ships these as modules on a Cerbo GX; here they are the equivalent Signal K plugins.

**Verify.**

```bash
nc BOAT_ADDRESS 10110          # sentences such as $GPRMC,... appear once Signal K has a position
sudo vesselstackctl doctor     # WARN (never FAIL) if 10110 is not listening or a plugin configuration is missing
```

**Roll back.** Set `SIGNALK_MARINE_BUNDLE="false"` and rerun the installer (nothing is removed). To remove it fully:
delete `${VESSELSTACK_DATA}/signalk/plugin-config-data/{sk-to-nmea0183,anchoralarm,signalk-logbook,signalk-autostate}.json`,
restore `settings.json` from its `settings.json.vesselstack-*.bak` if the installer changed it, then run
`npm uninstall --ignore-scripts --prefix ${VESSELSTACK_DATA}/signalk signalk-anchoralarm-plugin @meri-imperiumi/signalk-logbook @meri-imperiumi/signalk-autostate`
as the Signal K user (add `--dry-run` first) and restart Signal K. The logbook entries are kept.

## Node-RED (optional)

Node-RED is off by default. It adds a flow editor for custom automations, for example a
replacement for Victron Venus OS Node-RED flows. The Victron-specific nodes need a GX device and
are not available here; rebuild such flows with the MQTT, Signal K and Home Assistant nodes.

**Enable.** Set `NODERED_ENABLE=true` (Control Panel Settings or `vesselstack.env`) and rerun the
installer or choose **Reinstall & start**. The pinned `nodered/node-red:5.0.9-debian` image
(uid 1000, 384 MB memory limit, about 150 to 250 MB of RAM in use) listens on `NODERED_PORT`
(default `1880`) on `NODERED_BIND_ADDRESS`, which defaults to `127.0.0.1` and no longer follows
`VESSELSTACK_WEB_BIND_ADDRESS` (`sudo vesselstackctl lan` does not change it). `127.0.0.1` = only this
computer (recommended; reach it with an SSH tunnel, `ssh -L 1880:127.0.0.1:1880 user@boat`, or Tailscale);
`0.0.0.0` = the whole boat network over plain HTTP, protected by the passwords only. There are two separate
generated passphrases: the **editor** (`http://HOST:1880`, user `admin`, `NODERED_ADMIN_PASSWORD`) and the
**dashboards** (`/dashboard`, user `crew`, `NODERED_DASHBOARD_PASSWORD`). Retrieve them with
`sudo grep '^NODERED_.*_PASSWORD=' /opt/vesselstack/config/vesselstack.env` (adjust the root path if you changed it).
To rotate one, edit it and rerun the installer; only the bcrypt hash reaches the container. If you set your own,
each must be at least 16 characters and the two must differ (the installer refuses otherwise). The plaintext
passphrases live in `vesselstack.env` and therefore in backups, like the other generated secrets.

**Fail closed.** `settings.js` is seeded once, only if absent, to the root-owned
`config/node-red/settings.js` (mode 0644, `root:root`, directory 0755) and bind-mounted read-only at
`/vesselstack/settings.js`; Node-RED is started with `--settings /vesselstack/settings.js`. Code running inside
the container cannot rewrite the sign-in, and if the file is missing the container refuses to start instead of
booting Node-RED's unauthenticated defaults. Edit it as root (the installer never overwrites it). A `settings.js`
left in `${VESSELSTACK_DATA}/node-red` by the first release is kept but no longer used; the installer prints a
note, so move any custom edits to the new file and delete the old one. Node-RED is started (installer,
`vesselstackctl start|restart`, the Control Panel) only when `NODERED_ENABLE=true`, `config/nodered.env` exists
and is not empty, and the root-owned `settings.js` exists; otherwise it is skipped with a message, and the
compose `env_file` is required.

**What is pre-configured.** `settings.js` sets `adminAuth` (editor), `httpNodeAuth` (dashboards), an encrypted
credential store (`NODERED_CREDENTIAL_SECRET`), the `crew` sign-in on the dashboard live channel (`dashboard.ioMiddleware`), projects off, `functionExternalModules` off and telemetry off.
Connection values arrive as environment variables from the root-only `config/nodered.env` (mode 0600):
`MQTT_HOST`/`MQTT_PORT`/`MQTT_USER`/`MQTT_PASSWORD` for the dedicated Mosquitto account `vesselstack-nodered`
(read `vesselstack/#`, read-write `vesselstack/nodered/#`; see [MQTT access control](MQTT.md)), and a read-only
InfluxDB token limited to the raw and history buckets. Read them in a flow with `env.get("NAME")`. The two
bcrypt hashes and the credential secret are in the same file; `settings.js` reads them through `process.env` and
then deletes them from `process.env`, so flows, the Exec node and palette nodes cannot read them. No Home
Assistant token is preconfigured. The palette packages `node-red-contrib-home-assistant-websocket@0.83.0` and
`@flowfuse/node-red-dashboard@1.36.1` are preinstalled with `--ignore-scripts` when the Pi is online (skipped with
a warning offline); their own dependencies are not pinned, and installing other palette packages runs third-party
code on the Pi.

**Example flows.** Import `templates/node-red/vesselstack-example-flows.json` through the editor menu
(Import, Clipboard or file). It is never deployed automatically.

**Home Assistant.** Create a long-lived access token in your Home Assistant profile and enter it in the
Home Assistant server node (`http://host.docker.internal:8123`). **Signal K.** Use a websocket node to
`ws://host.docker.internal:3000/signalk/v1/stream`; if Signal K security is on, create a read-only device token
and supply it in the node.

**Tailscale.** With `NODERED_ENABLE=true`, `sudo vesselstackctl remote enable` also runs
`tailscale serve --bg --https=1880 http://127.0.0.1:${NODERED_PORT}` (tailnet only; the sign-in is still required)
and `remote status` shows the Node-RED tailnet URL. `remote disable` turns off only that handler
(`tailscale serve --https=1880 off`) after the Control Panel one, following the ordering in
[Remote access with Tailscale](#remote-access-with-tailscale). Keep the default `127.0.0.1` bind when using it.

**Security.** The editor can run arbitrary code as the container user and publish to MQTT: treat the sign-in
as administrator access to the Pi's data. Recommended: keep `NODERED_BIND_ADDRESS=127.0.0.1` and reach it
through Tailscale or an SSH tunnel. Limits to know about:

- The firewall always drops `NODERED_PORT` and container port 1880 on the untrusted interface (default mode), whether or not
  Node-RED is enabled; the installer restarts the firewall unit so rule changes apply.
- Values in `nodered.env` (MQTT password, InfluxDB token, hashes, credential secret) are visible with
  `docker inspect` to anyone in the `docker` group (equivalent to root), and the MQTT/InfluxDB values are
  readable by flows and palette nodes through the environment.
- `host.docker.internal` lets flows reach listeners on the host (Signal K, Home Assistant, SSH): turn on Signal K
  security so a flow cannot read or write it unauthenticated.
- Node-RED shares the default compose network with Mosquitto, InfluxDB, Prometheus and the other containers.
- Dashboard 2.0 live channel (socket.io): `httpNodeAuth` does not cover the pinned `@flowfuse/node-red-dashboard@1.36.1`
  socket (`/dashboard/socket.io/`), so `settings.js` sets `dashboard.ioMiddleware`. Every live connection must carry
  the `crew` sign-in, which browsers resend from the credentials cached for the dashboard page. Without it the
  connection is refused (`44{"message":"VesselStack: crew sign-in required"}`) and no widget data or button presses
  pass. Cross-origin pages and direct websocket connections are refused, as before. The first polling request still
  returns HTTP 200 with an empty session that closes after 45 s. With no bcrypt module available in the image,
  everything is refused and the log says `no bcrypt module found`. After changing the pinned dashboard version,
  rerun `tests/test-nodered-dashboard-auth.sh`.

**Operational impact.** One more container, a data directory `${VESSELSTACK_DATA}/node-red`,
`config/nodered.env` and `config/node-red/settings.js`, all included in backups. `sudo vesselstackctl doctor`
adds a WARN-only Node-RED check. A homepage tile appears when enabled.

**Verify.** `sudo docker ps --filter name=vesselstack-nodered`, then
`curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:1880/flows` must print `401` (and, once a dashboard
is deployed, `.../dashboard/` must also print `401`); anything else means the editor is not protected. `sudo
vesselstackctl doctor` runs the same probes and WARNs otherwise.

The dashboard live channel must be refused without the sign-in: take the `sid` from
`curl -s 'http://127.0.0.1:1880/dashboard/socket.io/?EIO=4&transport=polling'`, then
`curl -s -X POST --data 40 "http://127.0.0.1:1880/dashboard/socket.io/?EIO=4&transport=polling&sid=SID"` and
`curl -s "http://127.0.0.1:1880/dashboard/socket.io/?EIO=4&transport=polling&sid=SID"` must print
`44{"message":"VesselStack: crew sign-in required"}`. `tests/test-nodered-dashboard-auth.sh` (Docker and internet
needed) runs this and the other checks against the pinned image. Still to be checked by hand: the dashboard in iOS
Safari (including a home-screen app), Android Chrome and Firefox, on localhost, the LAN and the `tailscale serve` URL.

**Roll back.** Set `NODERED_ENABLE=false` and rerun the installer: the container, the MQTT account, the
InfluxDB token (revoked; the installer warns if InfluxDB is unreachable) and `nodered.env` are removed.
`${VESSELSTACK_DATA}/node-red`, `config/node-red/settings.js` and the generated secrets are kept so re-enabling
restores your flows; delete them yourself to discard them. To go back to the previous behavior of following the
dashboards' address, set `NODERED_BIND_ADDRESS` explicitly.

To reopen the dashboard live channel without a password (not recommended), remove the
`dashboard: { ioMiddleware: ... }` line from `config/node-red/settings.js` as root and run `sudo vesselstackctl restart`.
`settings.js` is seeded only when absent, so a Pi already installed from this branch keeps its old file: delete
`config/node-red/settings.js` as root and rerun the installer (or apply the change by hand) to get the protection.
Node-RED is not in any release yet.

**Signal K security.** With a [Signal K read token](#signal-k-read-token), `SIGNALK_READ_TOKEN` is written to
`nodered.env` (only when set) and the example flow's Signal K WebSocket sends it as `Authorization: Bearer` (`${SIGNALK_READ_TOKEN}`). Flows you import yourself must add the same header. If you imported the example flow before, re-import it or add
the header to its Signal K WebSocket client (name `Authorization`, type env, value `Bearer ${SIGNALK_READ_TOKEN}`);
the old `?token=` hint is retired.

## MQTT access control

Mosquitto always enforces an access list and hashed passwords, rendered by `install.sh` and
`vesselstackctl start`; plaintext secrets are never placed on a command line. File locations,
display accounts and rotation are in [MQTT access control](MQTT.md).

**How a changed access list reaches the broker.** Every MQTT access sync (`displayctl sync-mqtt`, the Control
Panel **Apply saved settings**, `vesselstackctl start` and display commands, `install.sh`) rewrites `passwords` and `acl` and,
when the broker is running, reloads it with `docker exec vesselstack-mosquitto kill -HUP 1` (Mosquitto is PID 1
in its container); no restart, and removed accounts are disconnected. If that command fails (for example a
custom image without `kill`), the sync stops with an error that names it; it never falls back to `docker kill`,
because Docker records any `docker kill` as a manual stop and a `restart: unless-stopped` container so marked
is not started at the next boot.

Mosquitto now sets `max_connections 200`, `max_keepalive 3600` and `persistent_client_expiration 14d`. The MQTT
port is published on `MQTT_BIND_ADDRESS` (loopback by default), separately from `VESSELSTACK_DATA_BIND_ADDRESS`.
Plain MQTT is cleartext: passwords and readings cross the boat network unencrypted.

**MQTT over TLS (optional, off by default).** With `MQTT_TLS_ENABLE=true` the installer creates a per-install CA in
`config/mqtt-ca/` and a second Mosquitto listener on `MQTT_TLS_PORT` (default `8883`) with the same accounts and
access list as plain MQTT; the port is added through the Compose override `compose.mqtt-tls.yml`. Give clients
`config/mqtt-ca/ca.crt`. The CA key `config/mqtt-ca/ca.key` (root, `0600`) never leaves the Pi, is not mounted into
the broker and is never regenerated while it exists; it is backed up with `config/`. The server certificate is
valid for 2 years and names the host, `<hostname>.local`, the LAN IPv4 addresses, `127.0.0.1` and
`MQTT_TLS_EXTRA_NAMES`; it is reissued when these names change or less than 30 days remain. The TLS port is
published on `MQTT_TLS_BIND_ADDRESS` (empty = `MQTT_BIND_ADDRESS`), and the firewall drops it on the untrusted
interface like plain MQTT. `vesselstackctl` (start, stop, backup, node-exporter removal), the Control Panel and the
lifecycle reconciler add `-f compose.mqtt-tls.yml` whenever `$VESSELSTACK_ROOT/compose.mqtt-tls.yml` exists (the
file's presence is the switch); a `docker compose` command you run by hand on a TLS install must pass it too.
**Verify** (on the Pi; replace the placeholders):

```bash
mosquitto_sub -h <hostname>.local -p 8883 --cafile /opt/vesselstack/config/mqtt-ca/ca.crt \
  -u <user> -P <password> -t 'vesselstack/#' -v
openssl s_client -connect 192.0.2.20:8883 -CAfile /opt/vesselstack/config/mqtt-ca/ca.crt
```

**Rollback:** set `MQTT_TLS_ENABLE=false` and rerun the installer; `config/mqtt-ca/` is kept. **Not verified:** a real
TLS handshake has not been tested on a Pi. The displays bridge uses the client ID `vesselstack-displays-bridge-<8 hex>` and
subscribes to notifications with the instant policy. A malformed notification no longer clears a latched alarm,
a notification not yet heard stays `unknown` until a delta arrives, and a repeat means the same timestamp and value.

## Reaching VesselStack from other devices

The installer asks who should reach the dashboards (`local`, `dashboards` (default) or `all`);
change it later with `sudo vesselstackctl lan`. The Control Panel is independent: it is on the
boat network in easy sign-in mode, and `sudo vesselstackctl panel-access local` limits it to the boat
computer. The full preset table and the
limits for host-networked containers are in [Network access and security](NETWORK.md).
For access from anywhere without opening router ports, see [Remote access with Tailscale](#remote-access-with-tailscale)
(optional, off by default).

### Remote access with Tailscale

Optional and **off by default** (`REMOTE_ACCESS=off`). It lets you reach the boat from anywhere over your
own [Tailscale](https://tailscale.com) network (tailnet) with **no inbound ports opened** on the boat's
router or firewall. Nothing is installed unless you run the command below; the installer, the wizard
and the Control Panel settings only record the choice.

**What it does.** `sudo vesselstackctl remote enable`:

1. installs the `tailscale` package from Tailscale's own apt repository if it is not installed (a
   signed-by keyring in `/usr/share/keyrings/tailscale-archive-keyring.gpg`, a source file
   `/etc/apt/sources.list.d/tailscale.list` for your Debian, Raspberry Pi OS or Ubuntu release, and the
   marker `/var/lib/vesselstack/tailscale-installed-by-vesselstack`; no `curl | sh`);
2. joins your tailnet with `tailscale up --hostname=vesselstack --accept-dns=false` and prints a sign-in link
   to open on any device. The default host name is neutral on purpose; choose another with
   `remote enable --hostname NAME` (lowercase letters, digits, hyphens; 1-63 characters). `--accept-dns=false`
   keeps the boat's own DNS resolver, so name lookups keep working offline and are not sent through Tailscale;
   you reach the boat by its `*.ts.net` name from other devices as usual;
3. with `REMOTE_PANEL_SERVE=true` (the default) publishes the Control Panel with
   `tailscale serve --bg --https=8780 http://127.0.0.1:8780`, adds `<name>.<tailnet>.ts.net:8780` to
   `CONTROL_PANEL_ALLOWED_HOSTS` in `config/control-panel.env` (kept across reinstalls and updates), and
   restarts the panel. The panel itself stays bound to `127.0.0.1`. The exact name added is recorded in
   `/var/lib/vesselstack/tailscale-panel-host`, so `disable` removes only that entry.
   When `NODERED_ENABLE=true` it also publishes Node-RED with `tailscale serve --bg --https=1880 http://127.0.0.1:${NODERED_PORT}`.
   `tailscale serve` must pass the original `Host` header to the panel (it does by design). The panel compares
   `Host` and `Origin` strictly and does not trust `X-Forwarded-Host`; if a future Tailscale version rewrote
   `Host`, writes from the tailnet would fail with `403` (fail safe, nothing is weakened) until fixed.
   **Public name warning:** with HTTPS enabled, Tailscale obtains a certificate for
   `<hostname>.<tailnet>.ts.net`, and that name is published in public Certificate Transparency logs. Do not
   use your boat name as `--hostname` if you do not want it public (the default does not contain it).

**Set it up.**

1. Create a free Tailscale account, and in its admin console enable MagicDNS and HTTPS certificates.
2. Check what will happen: `sudo vesselstackctl remote enable --dry-run`.
3. Run `sudo vesselstackctl remote enable` (the boat needs internet), open the printed link, and approve
   the boat. Optionally set `REMOTE_ACCESS=tailscale` in the wizard or in Control Panel settings first; it
   only records the choice and never installs anything.
4. Install Tailscale on your phone or laptop, sign in to the same account, and open
   `https://<name>.<tailnet>.ts.net:8780` (the exact URL is printed and shown on the Control Panel Home
   tab). Sign in with the panel token or passphrase as usual.

`--auth-key-stdin` (for an unattended join) is accepted only if the installed Tailscale can read the key from a
file (`tailscale up --auth-key=file:`); the key is read from one line of standard input (hidden when typed
at a terminal), written to a private temporary file that is deleted when `tailscale up` returns or the
command is interrupted, and is never placed on a command line, in an environment file, a log or a backup. Otherwise the command refuses and you use the sign-in link.

**What it does not do, and what to know.**

- **Tailnet-wide exposure.** Tailscale gives every device in your tailnet a route to the boat computer, so
  everything listening on a non-loopback address is reachable over the tailnet, not only the panel:
  SSH (port 22); the services bound to all interfaces (`0.0.0.0`: Grafana, the home page, Boat Chat, Home
  Assistant and Signal K in the default `dashboards` preset); InfluxDB and Prometheus when
  `VESSELSTACK_DATA_BIND_ADDRESS=0.0.0.0`; MQTT (and its TLS port) when `MQTT_BIND_ADDRESS` (or
  `MQTT_TLS_BIND_ADDRESS`) is a non-loopback address; the Node-RED editor when its own `NODERED_BIND_ADDRESS` is `0.0.0.0` (default `127.0.0.1`); and the
  Control Panel itself in `panel-access lan` mode (then it is reachable on its normal port too). The firewall
  rules match only the untrusted interface and do not mention `tailscale0`. Limit who can reach the boat with
  [Tailscale ACLs](https://tailscale.com/kb/1018/acls) (or use `lan local`). Example policy that lets only
  you reach the panel and SSH on the boat (tag the boat `tag:boat` and give your address in `src`):

  ```json
  {
    "tagOwners": { "tag:boat": ["owner@example.com"] },
    "acls": [
      { "action": "accept", "src": ["owner@example.com"], "dst": ["tag:boat:8780", "tag:boat:22"] }
    ]
  }
  ```

  Replace the sample address with your own; with no other `accept` rule, nothing else reaches the boat.
- **Shared sign-in throttle.** Behind `tailscale serve` every client appears to the panel as `127.0.0.1`, so
  failed sign-ins from the tailnet share one lockout bucket with SSH-tunnel users: someone guessing wrongly
  from the tailnet also locks you out of the tunnel for the lockout period.
- **Needs internet.** Enabling downloads Tailscale from `pkgs.tailscale.com` and joins the control plane;
  it refuses cleanly when offline or when `VESSELSTACK_OFFLINE=true`. Tailscale is **not** part of the
  [offline bundle](#offline-install-no-internet-on-the-boat); install it before you leave the dock.
- **Supply chain.** Adding the apt source trusts Tailscale's signing key for that repository, and the
  package runs as root. `remote disable --purge` removes the package, the source and the keyring again.
- **Direct connections.** Tailscale works through NAT with no inbound rule. With
  `VESSELSTACK_FIREWALL_STRICT=true` you may allow UDP `41641` in `VESSELSTACK_FIREWALL_ALLOW_UDP` for faster
  direct connections; otherwise traffic uses Tailscale's relays.
- No enable or disable buttons exist in the Control Panel; its Home tab only shows the read-only state
  (`remote` in `/api/status`).

**Verify.** `sudo vesselstackctl remote status` (or `--json`) shows whether Tailscale is online, the tailnet
name and addresses, the published serve configuration and the panel URL. `sudo vesselstackctl doctor`
adds `INFO`/`WARN` lines when `REMOTE_ACCESS=tailscale` but Tailscale is missing, signed out, or not
serving the panel (never a `FAIL`). `sudo ss -ltn` still shows the panel only on `127.0.0.1:8780`.

**Roll back.** `sudo vesselstackctl remote disable`, in this order: removes the recorded tailnet name from
`CONTROL_PANEL_ALLOWED_HOSTS` (your own entries stay; if the record is missing it warns and removes
`*.ts.net:8780` entries), sets `REMOTE_ACCESS=off`, restarts the panel, runs `tailscale serve --https=8780 off`
(only VesselStack's handlers, never `serve reset`; plus `tailscale serve --https=1880 off` for Node-RED when it is enabled or still published), and last runs `tailscale down` **only when VesselStack
installed Tailscale** (the marker file exists), after warning that an SSH session over the tailnet will drop.
If you installed Tailscale yourself, it is left connected and its other settings, serve rules and
login are untouched; only the panel handler and VesselStack's own allowlist entry go. Add `--purge` to also log
out and remove the Tailscale package, source and keyring, again only when the marker shows VesselStack
installed it. Remove the boat from your Tailscale admin console too. `vesselstackctl uninstall` does the same
automatically. By hand: `sudo tailscale serve --https=8780 off`, delete the `CONTROL_PANEL_ALLOWED_HOSTS` line
or the `.ts.net:8780` entry from `/opt/vesselstack/config/control-panel.env`, set `REMOTE_ACCESS=off` in
`/opt/vesselstack/config/vesselstack.env`, `sudo systemctl restart vesselstack-control-panel.service`, and
(if you want the boat off the tailnet) `sudo tailscale down`.

## Network security

InfluxDB, Prometheus and MQTT bind to `127.0.0.1` by default; Grafana and Homepage are LAN-reachable.
Keep Home Assistant, Signal K and Boat Chat off the public internet. The minimum checklist is in
[Network access and security](NETWORK.md#network-security).

Do not turn on Signal K's **Allow Readonly Access** to let VesselStack read: it exposes position, MMSI and AIS to
the whole network. Use the [Signal K read token](#signal-k-read-token) instead.

In the default firewall mode, new connections on the untrusted interface (`VESSELSTACK_UNTRUSTED_INTERFACE`) are
now also dropped for Signal K (`3000`), Home Assistant (`8123`), `BOAT_CHAT_PORT` and `CONTROL_PANEL_PORT`, as well
as the ports dropped before (Grafana, InfluxDB, Prometheus, MQTT, Node-RED, NMEA 0183 `10110`, and Homepage's
container port `3000`). SSH stays open. The Boat Chat port is resolved the way the installer resolves it
(`config/boat-chat.env`, then the Settings-page override under the data folder); if it cannot be read the firewall
warns and uses `8765`, and an invalid explicit `BOAT_CHAT_PORT` or `CONTROL_PANEL_PORT` makes it exit with an error.
When `SIGNALK_URL` or `HOME_ASSISTANT_URL` points at this host (loopback, `localhost` or no host) on another port,
that port is dropped too. Ports are read when the rules are applied: after changing the Boat Chat port, the Control
Panel port or those URLs, run `sudo systemctl restart vesselstack-firewall`. Only NEW connections are matched, so a
connection opened before the rules were applied (a Signal K or Home Assistant websocket, for example) is not cut
until it reconnects. `VESSELSTACK_FIREWALL_ALLOW_TCP` is read in strict mode only; in the default mode the only ways
to reopen one of these ports are a correct `VESSELSTACK_UNTRUSTED_INTERFACE` or `VESSELSTACK_FIREWALL_ENABLE=false`
followed by rerunning the installer. Turning the firewall off (`VESSELSTACK_FIREWALL_ENABLE` not `true`) takes effect on
the next install, with or without `--start`, and on the next `sudo vesselstackctl start`: both disable
`vesselstack-firewall` and `vesselstack-firewall-early` (so the rules no longer come back at boot) and remove the rules.
`vesselstack-firewall apply` itself refuses while the settings file does not enable the firewall: it prints
`firewall disabled in config; not applying` and exits 0 without touching any rule (only the settings file counts, not
the caller's environment), so a unit left enabled cannot bring a disabled firewall back. There is no override; set
`VESSELSTACK_FIREWALL_ENABLE=true` to apply. With the firewall disabled, the installer runs `vesselstack-firewall remove` with
its own settings path, `VESSELSTACK_ROOT` and `VESSELSTACK_SYSTEM_ROOT` (as it does for `vesselstackctl`), and the
helper takes the settings loader from `<system root>/usr/local/libexec/vesselstack/`, so an install to a custom root
never reads the host's `/opt/vesselstack` settings; a normal install (no system root) behaves as before. The rules are applied in the order IPv4 `INPUT`, Docker `DOCKER-USER`, IPv6
`INPUT`; a failing step no longer skips the later ones, and the script lists the failed steps and exits non-zero, so
`systemctl status vesselstack-firewall` shows the failure. The unit runs after Docker, so at boot the rules are applied
only after Docker has started, leaving a short window. This depends on the interface name being right and has not
been tested on a Raspberry Pi.
AIS-catcher's web and data ports (including `5011`) follow `VESSELSTACK_WEB_BIND_ADDRESS`. All ten compose services
keep json-file logs capped at 10 MB times 3 files and run with `no-new-privileges`. Signal K and Home Assistant
first-run accounts are not created for you, so whoever reaches them first on a trusted network can claim them; the
installer warns about this after `--start`, `doctor` FAILs until they are claimed, and `sudo vesselstackctl claim`
shows the address to open. The installer also warns when Docker Engine is older than 28: older engines let devices
on the same network segment reach ports published on `127.0.0.1` (InfluxDB, Prometheus, MQTT, Node-RED).

## Unattended operation and power

A boat computer is often left alone for weeks. These settings (all in `vesselstack.env`, the
wizard's advanced questions and the Control Panel Settings page) help it recover from a hang, keep
its logs from filling the disk and warn about a weak power supply. They are applied by the
installer; run `sudo vesselstackctl doctor` afterwards to see each one.

| Setting | Default | Meaning |
| --- | --- | --- |
| `VESSELSTACK_WATCHDOG` | `auto` | `auto` enables the hardware watchdog only on a Raspberry Pi (`/proc/device-tree/model` contains "Raspberry Pi") that has `/dev/watchdog`; `true` enables it on any computer that has `/dev/watchdog` and warns when the device is missing; `false` removes the VesselStack drop-in. |
| `VESSELSTACK_RESTORE_TIMEOUT` | `2700` | Time limit in whole seconds (45 minutes) for a restore from stopping the running stack to starting the restored one; `0` turns it off, any other value must be 600 to 86400. See [Restore time limit](#restore-time-limit). |
| `VESSELSTACK_RESTORE_AT_BOOT` | `rollback` | What happens at boot when a restore was interrupted (a power loss). `rollback` rolls it back automatically; `hold` only records what it found and leaves the decision to you. Written to `/etc/vesselstack-recovery.conf`. See [Recovery at boot](#recovery-at-boot). |
| `VESSELSTACK_JOURNAL_MAX_USE` | `200M` | Cap for the persistent system journal (`SystemMaxUse`), a size such as `200M` or `1G`; `off` writes no VesselStack journald drop-in and removes an existing one. |
| `VESSELSTACK_BACKUP_SCHEDULE` | `off` | `off`, `daily` or `weekly`. Stays `off` on upgrade. See [Scheduled backups](#scheduled-backups). |
| `VESSELSTACK_BACKUP_TIME` | `03:30` | Local 24-hour time (`HH:MM`) for a daily backup or the weekly Sunday backup. The timer adds up to 15 minutes of random delay. |
| `VESSELSTACK_BACKUP_KEEP` | `2` | Backups to keep of each kind: scheduled, manual and pre-update (a whole number from 1 to 365, no leading zero). Older ones made by this computer are permanently deleted: see [Backup retention](#backup-retention). The backup drive needs room for up to 3 x `KEEP` + 1 of them, plus any other copies. |
| `VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK` | `false` | Allow scheduled backups to a folder on the system disk (not recommended). |

Wi-Fi is not managed by VesselStack. If the Pi joins the boat's network over Wi-Fi, how it reconnects
after the access point drops out is a setting of the operating system: on Raspberry Pi OS and Debian
with NetworkManager, check the connection's `connection.autoconnect-retries` (`0` keeps retrying)
with `nmcli connection show`. Keep network names and passwords out of shared notes and issues.

**Hardware watchdog.** The installer writes
`/etc/systemd/system.conf.d/60-vesselstack-watchdog.conf` with `RuntimeWatchdogSec=<N>s` and
`RebootWatchdogSec=2min`, then runs `systemctl daemon-reexec`. `N` is `min(10, max_timeout - 1)`,
where `max_timeout` comes from `/sys/class/watchdog/watchdog0/max_timeout`. For example,
a maximum of 15 seconds gives a 10-second timeout. If the maximum is 1–5 seconds, the
installer leaves too little safety margin to arm the watchdog and removes any VesselStack
drop-in. A zero maximum means the driver did not advertise a positive limit. The installer
also skips setting a timeout in that case and removes any previous VesselStack drop-in.
If the maximum cannot be read, the installer assumes 10 seconds and prints a warning.

With no VesselStack drop-in, `doctor` checks the kernel state before interpreting that
limit. When the kernel reports an active watchdog, `doctor` reports its current timeout
if available. An operating system can run a watchdog independently of VesselStack.
Check `/sys/class/watchdog/watchdog0/state` and `/sys/class/watchdog/watchdog0/timeout`
without opening the watchdog device. An active state cannot prove recovery from a hang.
The watchdog protects against a system hang. Docker handles container restarts separately.

**Upgrading on a Raspberry Pi.** The default `auto` setting requests watchdog protection
on a Raspberry Pi with `/dev/watchdog`, subject to the limits above.
To opt out, set `VESSELSTACK_WATCHDOG="false"` in `vesselstack.env` before (or after) the upgrade and
rerun the installer. This removes the VesselStack drop-in and re-executes systemd if the file changed. Operating system settings still apply. Other computers are left
alone under `auto`; `true` arms them when `/dev/watchdog` exists. If `watchdog.service` is active or
enabled (it owns the device), the installer warns, removes its own drop-in if one exists and
does not configure systemd's watchdog; `doctor` then prints `INFO watchdog.service owns the hardware watchdog`.
The drop-in is also removed when the setting is `false` or the device is missing.

**Journal size.** The installer writes `/etc/systemd/journald.conf.d/60-vesselstack.conf` with
`SystemMaxUse=<VESSELSTACK_JOURNAL_MAX_USE>`, `SystemKeepFree=1G` and `MaxFileSec=1week` and restarts
`systemd-journald`. With `VESSELSTACK_JOURNAL_MAX_USE="off"` no drop-in is written and an existing one is removed (journald restarts once), leaving the system's own journal settings in place. It does not set `Storage=`: the caps matter when the journal is persistent
(`/var/log/journal` exists). Raspberry Pi OS often keeps the journal in memory, in which case there
is also no log from before a reboot. To keep logs across reboots, which also makes the
previous-boot check below meaningful, run `sudo mkdir -p /var/log/journal && sudo systemctl restart systemd-journald`.
Restarting journald is brief; the services keep running.

**Power and under-voltage.** `vesselstackctl doctor` runs `vcgencmd get_throttled` when it exists
(Raspberry Pi OS) and warns about: under-voltage now (bit `0x1`, worded emphatically because the
board can crash or corrupt data), ARM frequency capped (`0x2`), throttled (`0x4`), soft temperature
limit (`0x8`) and, for each, that it happened since boot (`0x10000`, `0x20000`, `0x40000`,
`0x80000`). All are warnings; they never turn `RESULT healthy` into a failure. The usual fix is a
better power supply, a shorter or thicker cable, or a regulated 12/24 V to 5 V converter with enough
current. Without `vcgencmd` the throttling check prints nothing; the GPIO shutdown `INFO` line below is independent of it and still prints. `vcgencmd` runs under a 5-second timeout.

**Safe shutdown on power loss (documentation only).** VesselStack does not edit
`/boot/firmware/config.txt`. For a shutdown button or a UPS signal you can add, yourself, an overlay
such as `dtoverlay=gpio-shutdown,gpio_pin=3,active_low=1,gpio_pull=up` (GPIO 3 is the pin the Raspberry
Pi uses for wake-up too), or follow your UPS HAT vendor's own daemon. `doctor` prints an `INFO` line
when it finds the `gpio-shutdown` overlay there. Test any shutdown path on the bench first.

**Previous boot.** When the journal is persistent, `doctor` looks at the end of the previous boot and
prints `INFO previous boot ended without a clean shutdown` if no shutdown target was reached
(power loss, crash or a watchdog reset; it cannot tell these apart). Otherwise, including when a
non-root user cannot read the system journal, it prints
`previous boot shutdown state unknown (journal not readable or not persistent)`. The journal queries run under a
10-second timeout.

**Operational impact.** A watchdog reset reboots the whole boat computer: dashboards, logging and
Signal K stop for the reboot time. The installer restarts `systemd-journald` once when its drop-in
changes and re-executes systemd (`daemon-reexec`) when the watchdog drop-in changes; neither stops
the VesselStack services. A scheduled backup stops the whole stack (see [Scheduled backups](#scheduled-backups)).

**Verification.**

```bash
sudo vesselstackctl doctor                                 # OK/WARN/INFO lines for each item above
cat /sys/class/watchdog/watchdog0/state                    # "active" once systemd is feeding the watchdog
systemctl show -p RuntimeWatchdogUSec -p RebootWatchdogUSec   # the configured values (10s and 2min); not proof by themselves
journalctl --disk-usage
```

**Rollback.** Set `VESSELSTACK_WATCHDOG="false"`, `VESSELSTACK_JOURNAL_MAX_USE="off"` and `VESSELSTACK_BACKUP_SCHEDULE="off"` in
`/opt/vesselstack/config/vesselstack.env` and rerun the installer
(`sudo /opt/vesselstack/installer/install.sh --config /opt/vesselstack/config/vesselstack.env`, or **Reinstall**
in the Control Panel). Or by hand:

```bash
sudo rm -f /etc/systemd/system.conf.d/60-vesselstack-watchdog.conf /etc/systemd/journald.conf.d/60-vesselstack.conf
sudo systemctl daemon-reexec
sudo systemctl restart systemd-journald
sudo systemctl disable --now vesselstack-backup.timer
```

`vesselstackctl uninstall` removes the backup timer, its service and the result helper but leaves the two
drop-ins above in place; remove them with the commands shown.

## Alerts

VesselStack can push Telegram messages for important boat and stack events. **It is
off by default:** you switch it on (`ALERTS_ENABLE=true`, one
yes/no question in the setup wizard next to the Telegram questions, or the Control
Panel Settings page). Safety thresholds (battery, bilge, shore power) are never
assumed: a blank threshold or entity leaves that alert off. **VesselStack alerts are a convenience, not a sole
alarm system:** a flat phone, no mobile signal, a stopped boat computer or a Telegram
outage all stop messages. Keep real alarms (bilge alarms, smoke and CO detectors) that
work without this software.

### What it does and what it costs

`vesselstack-alerts.timer` runs the one-shot `vesselstack-alerts.service` every 60
seconds (first run 2 minutes after boot) as the VesselStack service user. The script
(`/usr/local/libexec/vesselstack/vesselstack-alerts.py`, Python standard library only)
makes a few local HTTP requests and `systemctl is-active` checks, then sends
messages with the Telegram Bot API `sendMessage` call only. It never calls
`getUpdates`, so it does not conflict with the Boat Chat Telegram bot that already
polls the same bot token. The unit is sandboxed like the other VesselStack services
(`ProtectSystem=strict`, no capabilities, `PrivateDevices`, `ProtectKernelLogs`,
`RestrictSUIDSGID`, `RestrictRealtime`, `SystemCallFilter=@system-service`, read-write
access only to `$VESSELSTACK_DATA/alerts` and to its own `/run/vesselstack-alerts`).
`RestrictAddressFamilies` allows `AF_UNIX`, `AF_INET`, `AF_INET6` and, for the receive-only
[NMEA 2000 delivery check](#nmea-2000-delivery-check), `AF_CAN`. The script refuses to run as root
(`sudo vesselstackctl alerts ...` drops to the service user, or refuses when neither
`runuser` nor `setpriv` exists). The units are always rendered; the timer is
enabled only while `ALERTS_ENABLE=true`. A plain installer rerun on a running system starts
(restarts) the timer when it is on and stops it when it is off, without a reboot. Each run has a 90 second deadline (the unit
allows 300 s): when it is reached, remaining probes and messages are skipped,
logged and retried on the next run, and state is saved after every delivered message. Sending messages requires internet access to
`api.telegram.org`; the boat otherwise stays offline-capable.

### Telegram setup

1. In Telegram, message `@BotFather`, create a bot and copy its token.
2. Paste the token into **Boat Chat Settings** (Telegram bot token). Alerts reuse that
   token (the Telegram chat bot, "Ask Boat Chat from Telegram" / `TELEGRAM_ENABLE`, is a separate switch
   from the alerts, "Boat alerts to Telegram" / `ALERTS_ENABLE`); it is never stored in `vesselstack.env`, put on a command line or printed.
3. Find your numeric chat id (message your bot, then ask Boat Chat's Telegram bot
   `/id`, or use a bot such as `@userinfobot`) and put it in `ALERT_TELEGRAM_CHAT_IDS`
   (comma separated; a group chat id is negative). Alerts go only to those chats. Send
   your bot one message first so it is allowed to message you.
4. Set `ALERTS_ENABLE=true`, rerun the installer (or **Apply saved settings** in the Control Panel) and run
   `sudo vesselstackctl alerts test`. On a running system the rerun starts the timer at once
   (`systemctl list-timers vesselstack-alerts.timer` shows a `NEXT` time); 0.10.0 and earlier left it
   inactive until reboot, workaround: `sudo systemctl start vesselstack-alerts.timer`.

### Boat Chat on Telegram

**Ask Boat Chat from Telegram** is separate from alerts and off by default
(`TELEGRAM_ENABLE=true` turns it on). Telegram receives your question as you
type it. Replies can include your boat's name.

Answers are less detailed than on the boat. For boat data, the model gets
only readings from a fixed list that excludes position, with standard labels
such as “Battery 1 voltage”, UTC times, a count of notifications and whether
the boat watch is OK. Boat Chat leaves position, routes, anchor and watch
details, nearby vessels, MMSI, call sign, document text, conversation history
and your sensor names out of both the model's boat data and Telegram replies.
The bot does not offer `/nearby`. See [Telegram replies and limits](../boat-chat/README.md#telegram-bot).

### Settings

| Key | Default | Meaning |
|---|---|---|
| `ALERTS_ENABLE` | `false` | Opt in to alerts and enable the timer |
| `ALERT_TELEGRAM_CHAT_IDS` | blank | Numeric chat ids that receive alerts; blank = nothing is sent |
| `ALERT_BATTERY_LOW_V` | blank | Volts below which a battery alert is sent; blank = off. Use for example `12.0` for a 12 V bank or `24.0` for a 24 V bank (a rested, full 12 V lead-acid bank reads about 12.6 V, so `12.0` is nearly empty); choose for your battery chemistry |
| `ALERT_BILGE_ENTITY` | blank | Home Assistant entity id (for example `binary_sensor.bilge_pump`); alert on the first poll that reads `on`, "off again" after 5 minutes of `off`; blank = off. Set it in the Control Panel because the wizard cannot know your entity ids |
| `ALERT_SHORE_POWER_ENTITY` | blank | Home Assistant entity id; alert when its state is `off` (60 s hold), "is back" after 5 minutes of `on`; `unavailable`, `unknown` or a missing entity raises a separate "sensor not reporting" alert after 5 minutes; blank = off |
| `ALERT_HEARTBEAT_URL` | blank | Optional external heartbeat, `https://` only. A **secret**: it is stored with owner-only access in the service environment file, never printed, and never shown in the Control Panel after saving |
| `ALERT_REPEAT_MINUTES` | `60` | Repeat an active alert this often (5 to 10080) |
| `ALERT_STALE_DATA_MINUTES` | `15` | Stale-data limit (2 to 10080) |

### Events

- **Low battery** (needs `ALERT_BATTERY_LOW_V`): the newest `electrical.batteries.*.voltage`
  point of the own vessel (`self="true"`, `_field="value"`, measurement named by the Signal K
  path) in `INFLUXDB_RAW_BUCKET`, seen below the limit on consecutive runs for at least 2 minutes.
  When several sources report one battery, the point with the latest time is used.
  If a limit is set and no battery voltage has ever been received for 15 minutes, "Battery not
  reporting" says the alert cannot warn you. If InfluxDB is turned off and cannot be queried, the
  same applies even when readings arrived before: "Battery not reporting: a low-battery alert is set,
  but InfluxDB is turned off, so it cannot warn you." A message follows when readings arrive. The 15
  minutes start again after a backup or reboot.
  If a battery with an active alert stops reporting for `ALERT_STALE_DATA_MINUTES`, a "battery data
  missing" message replaces silence.
  Each battery bank that has reported is also remembered. When one without a low alert has sent no reading
  for `ALERT_STALE_DATA_MINUTES`, or 30 minutes if that is longer, one message says its readings have stopped
  and its low-battery alert cannot warn you; one more follows when it has reported without a break for 15
  minutes (the low-battery alert itself works from the first reading). It is never repeated, so a monitor
  switched off on purpose, or one that reports only now and then, costs one message. Banks that stop or
  return together share one message. The time is counted from when the bank's last point leaves the
  10-minute query, so the message can arrive about 10 minutes later than the limit. A backup, a reboot, InfluxDB not answering the query, or the "Signal K data stale" alert starts the count
  again, and nothing is sent while they last. A bank not seen for 30 days is forgotten (so one that died
  during a longer lay-up is not reported), as are all banks when the limit is blank; at most 16 are
  remembered. If InfluxDB answers 401 or 403 while a low-battery threshold or the
  stale-data check is active, "Battery and stale-data alerts are not working: InfluxDB rejected the read
  token." is sent the same way.
- **Signal K data stale**: no own-vessel point newer than `ALERT_STALE_DATA_MINUTES` (the query looks
  back at most 60 minutes; the newest point time is remembered for longer limits). Checked only
  when the managed Signal K data path is in use (`SIGNALK_MODE` docker or native with
  `SIGNALK_DATAPATH_AUTOCONFIG=true`). After a start, a new stale-data message also waits until the boat
  computer has been up for `ALERT_STALE_DATA_MINUTES`.
- **NMEA 2000 data not reaching Signal K** (`n2k`, with `SOCKETCAN_ENABLE=true` and a Signal K on this
  computer, managed or your own `existing` one):
  the [NMEA 2000 delivery check](#nmea-2000-delivery-check) found frames on the bus that Signal K did not
  take in, on 3 runs in a row, then held for 5 minutes. It catches a silent CAN connection that the
  stale-data check misses while other sources keep writing. One good run resets the count. A quiet bus,
  a stopped or starting Signal K, a backup, "not verified" or "cannot tell" neither counts nor clears it. Nothing is restarted.
  "NMEA 2000 data is reaching Signal K again." follows recovery.
- **Bilge** and **shore power** (need the entity keys): polls the Home Assistant REST API
  with the `HOME_ASSISTANT_TOKEN` already used by Boat Chat. Bilge alerts on the first poll
  that reads `on` (no hold-down); shore power alerts after `off` for 60 seconds. **An offline
  sensor is never an all-clear:** `unavailable`, `unknown`, an empty state, a 404 (entity not
  found) or an unreachable Home Assistant leave an active alert as it is (it keeps
  repeating) and never clear it; only an explicit `off` (bilge) or `on` (shore) clears.
  "Off again" for the bilge and "Shore power is back" are sent only after 5 minutes of `off` (bilge) or
  `on` (shore) without a break, so short pump cycles and a loose shore plug do not send a message each
  time. When the alarm returns within 30 minutes of that message, the next one needs 30 minutes without a
  break. A renewed alarm is not subject to the 30-minute re-announcement limit: a bilge is announced at
  once, lost shore power after its 60 second hold. If state reads keep failing for 30 minutes while Home
  Assistant's front page answers, "... sensor
  not reporting: <entity> cannot be read" is sent, and "... is reporting again" once it can be read.
  When Home Assistant runs on another computer (`homeassistant` in `VESSELSTACK_DISABLED_COMPONENTS`)
  and cannot be reached for 30 minutes, a message, repeated like any active alert, says
  "... sensor not reporting: Home Assistant
  cannot be reached, so <entity> cannot be checked and this alert cannot warn you." A managed Home
  Assistant has its own "is down" message instead. The 30 minutes start again after a backup or
  reboot. An
  entity setting that is not a valid entity id raises the same kind of message after 5 minutes.
  A sensor that is `unavailable`, `unknown` or not found for 5 minutes raises "bilge sensor not
  reporting" / "shore power sensor not reporting"; `doctor` also warns "entity not found" for a 404
  and when an entity is set but `HOME_ASSISTANT_TOKEN` is empty. **Missing or rejected token:**
  when an entity is set and `HOME_ASSISTANT_TOKEN` is empty or Home Assistant answers 401 or 403, the
  alert would otherwise go silent, so after a 5 minute hold a Telegram message says "Bilge alert is not
  working: Home Assistant token is missing or was rejected, so <entity> cannot be checked. Set a new
  long-lived access token in Control Panel settings." (likewise "Shore power"). It repeats every
  `ALERT_REPEAT_MINUTES`, "... alert is working again: <entity> can be read." follows once the entity is
  readable, and an already-active bilge or shore power alert is not cleared by it; network errors and 5xx
  answers behave as before. After upgrading, owners with an entity but no valid token start receiving this
  message (and `/fail` heartbeats); set the token to stop it. **Limit:** the dispatcher
  samples once a minute, so a bilge pump cycle that starts and ends between two polls is not
  seen (Home Assistant `last_changed` is not used); use the Home Assistant bilge blueprint or
  a hardware alarm for that. While Home Assistant is stopped (backup) these checks are blind.
- **Low disk space** (on whenever alerts are on): less than 1 GiB free, for 5 minutes, on the
  filesystem holding `$VESSELSTACK_DATA` (the level at which `vesselstackctl doctor` fails). It clears
  at 1.5 GiB free. Not checked while a backup runs.
- **Alert storage failing**: the alert records could not be saved on the data disk (full, read-only or
  failing). One message is sent, the heartbeat fails, and "Alert storage is working again." follows after
  5 minutes of successful saves. Meanwhile a copy of the records is kept in memory in
  `/run/vesselstack-alerts` (mode 0700, lost at reboot), so holds and repeats carry on. If that cannot be
  written either, nothing is remembered between runs: holds on readings are skipped, the battery "readings have
  stopped" and "reporting again" messages and the two "not reporting"
  messages that need a remembered start time (battery never reported, sensor cannot be read) are not sent,
  the bilge alarm is sent on every
  run while on, other messages only in roughly one run in each 15 minutes (they can be late, repeated or,
  if the timer drifts past the slot, missed until the next one), and neither "off again" nor "Shore power is
  back" is sent.
- **Stack component down** (3 minute hold-down): HTTP probes of InfluxDB (`/health`), Home
  Assistant and Signal K (managed modes), and `systemctl is-active` for the enabled
  VesselStack units. Among the reading checks, only these component-down checks, the stale-data check,
  the NMEA 2000 delivery check and the battery "readings have stopped" count pause while
  `vesselstack-backup.service` is really active (systemd `ActiveState`, not a stale marker file), because a backup stops the stack on purpose; battery,
  bilge and shore power keep running. The pause lasts as long as the backup (up to its timeout,
  about 2 h 15 min), and a manual `sudo vesselstackctl backup` can raise component-down alerts.
- **Boat computer restarted**: `/proc/sys/kernel/random/boot_id` changed. The message says whether
  the previous shutdown looked clean from the journal tail (needs journal read access for the
  service user, for example membership of the `adm` or `systemd-journal` group; otherwise it says "unknown").
- **InfluxDB queries failing** (`influx-query`, held): shown while a battery or stale-data check cannot read InfluxDB
  although it answers; "Battery and stale-data alerts are working again" follows when queries succeed. While it is raised
  the battery and stale-data alerts cannot fire. The message names the failure; run `sudo vesselstackctl doctor` and
  `sudo vesselstackctl status`, check that InfluxDB is running and that its token in the settings file is still valid,
  then wait for the recovery message.
- **Restart pending** (`resume-pending`): the resume record (see [Resuming after an interrupted backup or restart](#resuming-after-an-interrupted-backup-or-restart))
  is older than 15 minutes. The message is "VesselStack was stopped by an interrupted backup or restart and has not
  been started again. Run: sudo vesselstackctl resume". A new message also waits until the boat computer has
  been up for 15 minutes. It fails the heartbeat, stays quiet while a backup runs and
  sends a recovery message when the record is gone.
- **Faults inside the alert run**: a malformed HTTP reply counts as a failed check, each check is guarded so one
  fault cannot stop the others, and a faulted run reports `last_run_ok` false.

- **Backup failure or stale**: from `/var/lib/vesselstack/backup-last.json`. A `failed` result is
  announced once per `finished_at`; with scheduled backups on, no success within twice the
  interval raises a repeating alert.
- **External heartbeat** (optional): every run sends a GET to `ALERT_HEARTBEAT_URL`, and to
  `<url>/fail` (appended to the path, query kept) when a component-down alert has passed its hold-down, a held
  credentials-rejected alert (Home Assistant or InfluxDB token) is active, a Telegram
  delivery failed in this run, the alert records could not be saved on the data disk, or alerts are on but no
  bot token or chat id is configured
  (healthchecks.io style), so a dead or offline boat is noticed from outside. A running backup
  is not a problem and still sends the success ping.

Every message ends with "VesselStack alerts are a convenience, not a sole alarm system." Active alerts
repeat every `ALERT_REPEAT_MINUTES` and a single "cleared" message is sent on recovery. Hold times and
repeats are measured from boot (not the wall clock), so setting the clock at start-up cannot fire them early;
an alert still being held when the computer restarts is held again. State (first seen,
last sent, and the dispatcher's own last run and result) is in `$VESSELSTACK_DATA/alerts/state.json`
(mode 0600, written atomically, opened without following symlinks). Stored times in the future (the clock
went backwards) are pulled back to now; after a reboot still-active alerts are announced again (and one that
was delivered before the reboot is never reported as undelivered); entries for
settings that were removed are dropped; the 50 newest handled events are kept. If Telegram or the
network fails, the failure is logged as one line, the state is kept and the run exits 0, so the timer keeps going and
the message is retried on the next run.

### Credentials the alerts use

The Telegram bot token (Boat Chat Settings), `HOME_ASSISTANT_TOKEN` (Home Assistant) and `INFLUXDB_READ_TOKEN`.
Like Boat Chat and Grafana, the alerts service reads InfluxDB with the installer's read-only token (it never
falls back to the admin token on a new install, see `INFLUXDB_READ_TOKEN` in the settings table; read queries only; it can be read by anyone who can read the service environment file,
which is owned by the service user and `0600`/`0640`). The chat ids, bot token and heartbeat URL are
removed from anything the script prints.

### Home Assistant alternative: companion-app notifications

The blueprints under `/opt/vesselstack-data/homeassistant/blueprints/automation/vesselstack/` (low battery, bilge
activity, shore power lost) alert you inside Home Assistant by default. Under **What happens when the alert starts**,
you can change the notification action. To get a phone push without Telegram, install the Home Assistant companion app,
and in the blueprint's automation replace the action with `notify.mobile_app_YOUR_PHONE` (an example is
commented in each blueprint). Each blueprint says, “This alert appears inside Home Assistant only until you
add a notification action.” The low-battery blueprint keeps **Low-voltage threshold** at 12.0 V by default. It says that this suits a 12 V
lead-acid battery and tells you to set a value for your own system voltage and battery chemistry from your battery
manufacturer's guidance. This path needs Home Assistant to be running and the phone to reach it.

### Heartbeat setup

Create a check at a service such as healthchecks.io with a one-minute period and a few minutes of grace,
paste its ping address into `ALERT_HEARTBEAT_URL`, rerun the installer. The service sends the address
to the provider; treat it as a secret.

### Verify

```bash
sudo vesselstackctl alerts test      # sends one test message, prints success or failure only
sudo vesselstackctl alerts status    # active alerts and the last send result
sudo vesselstackctl doctor           # WARNs if alerts are on but the timer is inactive, no chat id or token, an entity is not found or has no Home Assistant token, the last send failed, or the dispatcher has not run for over 5 minutes or failed; FAILs (and exits non-zero) if a resume record is pending
systemctl list-timers vesselstack-alerts.timer
```

`doctor` only warns for alerts; it never fails because of them. `alerts test` and `alerts status` exit 1 on any error.

### Rollback

Set `ALERTS_ENABLE=false` and rerun the installer, or run
`sudo systemctl disable --now vesselstack-alerts.timer`. The state file in `$VESSELSTACK_DATA/alerts` can be
deleted; nothing else is changed. Blank `ALERT_HEARTBEAT_URL` stops the heartbeat; revoke the check at the provider if
the address leaked.

## Backups

Create a consistent backup. The stack is stopped briefly to avoid copying live
database files and is restarted automatically if it was running:

```bash
sudo vesselstackctl backup
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
```

Backup creation runs the same checksum, path, link, and special-file verifier
automatically. Backups made by 0.9.1 and earlier stored symbolic link targets
with a wrong `vesselstack-backup/` prefix (for example the Signal K and Node-RED
`node_modules/.bin` links). This version stores them correctly, and
`verify-backup` and `restore` repair the old form, so old backups remain
restorable; restore again with this version if an older one left those links
broken. Rebuildable Boat Chat virtual-environment and bytecode files are
excluded; application source, configuration, memory, and data remain included.
The destination is resolved before writing and is rejected if it falls inside
the application or data tree, including through a symlink. Destinations under
`/media` or `/mnt` must be a mounted filesystem (`mountpoint -q`), so a missing
USB drive cannot silently fill the SD card; pass
`vesselstackctl backup --allow-unmounted DIR` (or set
`VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true`, which also applies to
`vesselstackctl update`) to override. A warning is printed when the destination
is on the same filesystem as the data.

`vesselstackctl component update` honors `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true`, but it never offers the one-time system-disk choice or accepts `--allow-unmounted`.

When the drive is not mounted and you run `update` or `backup` from a terminal, the command
shows a menu instead of stopping. Nothing has been changed or stopped at that point:

```text
The backup folder <DEST> is on <MOUNT_DIR>, which is not mounted.
Backing up now would put the archive on the system disk (SD card).
Nothing has been changed yet.
  [1] Mount <MOUNT_DIR> now (it is listed in /etc/fstab)
  [2] Choose a connected drive to mount at <MOUNT_DIR>
  [3] I have plugged the drive in; check again
  [4] Back up to the system disk this once (not recommended)
  [c] Cancel the update
```

- **[1]** appears only when `/etc/fstab` has an entry for that folder; it runs `mount`.
- **[2]** lists connected USB drives that are not mounted and not part of the system disk
  (the disk holding `/`, `/boot/firmware` or the VesselStack data is never offered). Only
  **ext4** (recommended) and **exFAT** are accepted; vfat/FAT32 is refused because of its 4 GiB
  file limit, and other filesystems are listed with the reason. A drive that `/etc/fstab` assigns
  to a different mount point (for example a data SSD that failed to mount) is listed with that
  reason and cannot be picked. If no unmounted drive is found, the menu says so and names a
  removable ext4 or exFAT drive that is already mounted elsewhere (for example by the desktop
  under `/media/<user>/...`); unmount it with `sudo umount <path>` and choose [3]. The mount point
  must be empty. Before anything is written, the new mount's top folder must be owned by root and
  not writable by others, and no folder from there to the backup folder may be a symbolic link or
  owned by another user; otherwise the backup is refused.
  The drive is mounted with `nodev,nosuid,noexec` (exFAT also `uid=0,gid=0,umask=0077`) and stays
  mounted until reboot; the menu prints the `/etc/fstab` line to add to mount it at boot.
  VesselStack never edits `/etc/fstab` or formats a drive.
- **[3]** checks the mount again after you plug the drive in.
- **[4]** writes this one backup to the system disk after a warning. It is not offered when
  the free space is smaller than the data (`du -skx`, 60 s limit) or when `vesselstack.env` sets
  `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false`. Since 0.6.2 the archive goes to
  `/var/backups/vesselstack` on the system disk, not into the unmounted mount folder, which stays
  empty (so the mount point is still free to mount later). Nothing is saved: the next backup asks
  again.
- **[c]**, end of input or no answer within 5 minutes cancels without changing anything (in
  the pinned installer it prints `Cancelled. The update was not started; your installed VesselStack
  was not changed.`; the packages and the release folder may already be in place). An answer must
  be exactly one listed token: `1 2` is asked again.
  `vesselstackctl backup --require-mounted` (used by the Control Panel) offers only [1] to [3].

Without a terminal (cron, systemd, the Control Panel, `--yes`, `VESSELSTACK_NONINTERACTIVE=true`) it
still stops with `Refusing to back up: ... is not mounted ...` and a `To fix:` line. A direct
`sudo vesselstackctl update` from an installed 0.6.0 or earlier controller does not show the
menu; use `get-vesselstack.sh` (it asks before calling the controller) or
`sudo env VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update <dir>`.
Rollback: unmount the drive with `umount`; remove the added `/etc/fstab` line if you do not want it.

**Control Panel (0.6.2).** The panel cannot answer prompts, so before **Back up & install** and
**Back up & update from folder** it asks `GET /api/backup-preflight`. If the backup folder is on a
mounted drive the usual confirmation appears, unchanged. Otherwise a dialog offers, for this request
only (nothing is saved and `vesselstack.env` is never edited):

- mount the drive from `/etc/fstab`, when there is an entry for the backup folder;
- mount one of the listed USB drives (chosen by its UUID from a list the root side produced; the
  browser never sends a device path or a folder). The same rules as the terminal apply: ext4
  (recommended) or exFAT, removable, not part of the system disk, `nodev,nosuid,noexec` (exFAT also
  `uid=0,gid=0,umask=0077`), an empty mount folder, and the post-mount ownership and symbolic-link
  check. `/etc/fstab` is never written; refused and already-mounted drives are listed with the reason;
- back up to the system disk this once: `/var/backups/vesselstack` when the configured folder is on an
  unmounted `/media` or `/mnt` mount point (otherwise the configured folder). It is refused when the
  free space is smaller than the data;
- use a different backup folder: saves `VESSELSTACK_BACKUP` through the normal settings call, then
  checks again (not available while Settings has unsaved edits);
- install without a backup: needs the box **I understand there is no backup to restore if this update
  fails**. The result banner then says no backup was made.

Setting `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false` in `vesselstack.env`, or in the environment of the
panel or the controller, turns off the system-disk and no-backup choices (mounting remains available).
The Update worker checks this again right before it skips or redirects the backup, and the controller
refuses `--system-disk-once` while it is set. After a drive is mounted by UUID the controller checks
that the filesystem now at the mount folder has that UUID, and unmounts it again if not; the
`/etc/fstab` mount adds `nodev,nosuid,noexec`. The choice applies to `update` and `update-release`
only (`/api/action` answers 400 for any other action that carries `backup`), and `--system-disk-once`
is refused when the size of the data could not be measured. The choice is recorded in the operation
record as `backup_mode` / `backup_skipped` for display only; it is never written to `vesselstack.env`
or reused by a later request. The mount runs as root outside the panel's sandbox:
in the update worker for **Back up & install** (after the installer's `--dry-run`, before anything is
stopped), and in a transient `systemd-run --wait --pipe --collect --property=RuntimeMaxSec=300` unit for **update from folder**
(before the update starts). The controller gained `vesselstackctl backup --system-disk-once`,
`vesselstackctl backup-drive list --json` and `vesselstackctl backup-drive mount --fstab | --uuid UUID`;
`vesselstackctl update DIR --backup-choice=system-disk-once|skip` is accepted for the Control Panel and
the pinned installer and is not meant for terminal use (a terminal run shows the menu above). The
panel refuses these choices clearly when the installed controller is older. This cannot help the upgrade that delivers it: the Control Panel worker uses the controller and panel that are already installed. For the upgrade to 0.6.2 itself, mount the drive by hand (or run the update from a terminal with `get-vesselstack.sh`) as before.
Rollback: unmount with `umount`; to undo an update installed without a backup, restore an earlier
backup, if you have one (`vesselstackctl restore`, see [Updating](#updating)).

Besides the application and data trees the
archive includes `/etc/systemd/system/vesselstack-*`,
`/usr/local/sbin/vesselstack{ctl,-firewall}` and `/etc/vesselstack/update.env`
when they exist, so a restore across versions is complete. Enable links and libexec helpers are not archived; restore rebuilds them from the restored release.

The whole stack, including Home Assistant, stays stopped for the copy. Home
Assistant, Grafana, InfluxDB and Boat Chat all keep SQLite or write-ahead-log
state in the data tree, and a file copy of a running database is not
crash-consistent, so the archive is taken with the whole stack stopped.

Restore only during a maintenance window. Verification rejects path traversal,
absolute or escaping links, device nodes, FIFOs and any setuid, setgid or sticky
member (a legitimate backup never contains one) before anything is extracted:

```bash
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

Restore also compares the archive with the record this computer made when it
wrote it (`/var/lib/vesselstack/backup-receipts`). It compares the bytes it
unpacks, so a file that changes after the check is refused too. An archive that
differs from the record is refused and nothing changes. If you know why it
differs, the owner can add `--ignore-backup-record`; the checksum beside the
archive and the other checks still apply. With no usable record (a new computer,
a renamed copy, or a backup made before records were kept) restore warns and
carries on.

From step (4) on, the restore runs in the background when systemd is running, so it goes on if your
SSH session drops or your terminal closes. Your terminal follows it and prints the same lines. Ctrl-C
(or closing the terminal) only stops following: the restore continues, and there is no abort. To
follow it again, run `sudo vesselstackctl restore --status --follow`; it prints what the restore
printed so far and waits until it ends, with the same exit status. When no restore is running it
shows the result of the last one. Add `--foreground` to run the restore in your terminal instead
(it then stops if the terminal closes, and you undo it with `recover rollback`). Without systemd
(a rescue system or a chroot) the restore always runs in your terminal.

Restore never extracts over the live tree. It (1) verifies the archive,
(2) checks free space (staging holds a second full copy next to the live trees;
the previous trees are kept too, so you need room for old + new), (3) extracts
as root with the recorded numeric owners into a private `.vesselstack-restore.*`
directory beside the data directory, (4) stops the stack, (5) renames the live
trees to `/opt/vesselstack.pre-restore-STAMP` and
`/opt/vesselstack-data.pre-restore-STAMP` and moves the staged trees in (so
InfluxDB WAL/shard files created after the backup cannot mix with the restored
ones), (6) restores the unit files, control scripts and `update.env` by rename, removes the managed units, with their enable links, that the backup does not contain, and reinstalls `vesselstack-update` and the libexec helpers from the restored release's `installer/scripts`,
and (7) runs the restored bundled installer
(`/opt/vesselstack/installer/install.sh --config ... --start`) to rebuild the
Boat Chat virtualenv (not part of the backup), re-render units and start the
stack. This step needs network access for `pip`; use `--skip-installer` to
only start the restored controller and run the installer later. Restore then prints a
WARN with the command `sudo /opt/vesselstack/installer/install.sh --config
/opt/vesselstack/config/vesselstack.env --start` (with your install root), because the
Boat Chat and displays Python environments are not part of a backup and those services
do not run until the installer has been run. If the swap
fails the previous trees are put back. `/opt/vesselstack` and
`/opt/vesselstack-data` must be plain directories on one filesystem with their
parent; restore refuses a mount point (restore manually in that case). The
filesystem is the real one: a symbolic link in a parent path (for example
`/srv` pointing to `/mnt/ssd/srv`) is fine as long as both folders end up on the same
disk or partition, and the application and data folders must be on the same
filesystem as each other, because the restored copies are staged next to the data folder and swapped in by
renaming. A restore that would need to copy between filesystems is refused before
anything is written (the recovery would refuse it too), and a rename that crosses
filesystems fails instead of being turned into a copy.

The swap is a journaled transaction: managed unit/helper files and `update.env`
are recorded as present or absent before stopping, publication uses adjacent
temporary names, and a failed publication, daemon reload, or restored-controller
start attempts one rollback. Failed restored trees are renamed to
`*.failed-restore-STAMP`, and unrelated files outside the explicit managed
inventory are never removed. Renames of whole trees use `mv -T`, so a directory
that appears at a destination makes the step fail (and roll back) instead of
nesting the restored tree inside it. Before the swap, restore stops the Control
Panel, `vesselstack-homepage-refresh.service` and each active VesselStack timer
and its service, and lists them in `quiesced-units` in the journal; a rollback
starts exactly those again, and after a successful restore any that are not active
again are started. These paused units (and paused containers) start only after the
journal records the restore as `committed` (or `rolled-back`), so a unit that calls
`vesselstackctl`, such as the homepage refresh, is not refused as "A restore did not
finish". The restore (or the recovery) still holds the lifecycle lock while it starts
them, so a paused oneshot unit (the homepage refresh, a timer's service) is queued with
`systemctl start --no-block` and counts as started once queued; the homepage refresh
waits for the lock (`VESSELSTACK_LIFECYCLE_LOCK_WAIT=240` in its unit) instead of exiting
75 ("lifecycle lock is busy"), and a failure of the queued run shows only in
`systemctl status vesselstack-homepage-refresh`. Long-running units such as the Control
Panel are still started and checked one by one. At boot, every VesselStack service that reads the application or data
tree or its env files (the units that run `vesselstackctl`, such as `vesselstack-homepage-refresh`,
`vesselstack-backup`, `vesselstack-signalk-token` and `vesselstack-resume`, and also Boat Chat, the
Telegram bot, the Control Panel, the displays bridge, alerts, the telemetry sampler and indexer,
`vesselstack-firewall` and native Signal K) is ordered `After=boot-vesselstack-restore.service`, so
none runs during the boot recovery's swap (before, a timer such as `vesselstack-telemetry-sample.timer`
could fire mid-rollback and fail with `203/EXEC` or "Failed to load environment files"). Their timers
need no ordering: the service they start waits. Two units are left out on purpose, because they are
ordered `Before=docker.service` and the recovery is `After=docker.service` (a cycle):
`vesselstack-firewall-early` (it finishes before Docker, so before the recovery starts) and
`vesselstack-socketcan` (it reads nothing under the application folder). When no restore is pending
the recovery unit is skipped and the ordering costs nothing. Once they are started the journal records `resumed=1`. A crash in the short
gap between the `committed` or `rolled-back` record and that start no longer leaves
them stopped: whatever finishes the journal (`sudo <journal>/recover rollback`, the
boot recovery, or the next `vesselstackctl restore`) sees that `resumed=1` is missing
and starts the paused units that are not active (with `systemctl start --no-block`)
and the paused containers outside the stack (`docker start`); with `resumed=1` it
starts nothing again. The stack's own containers were already started before that
record. With `MODE=hold` the boot recovery holds such a journal instead of starting
anything. A journal left by 0.9.1 has no `resumed` key, so finishing it starts any
paused unit that is not active, a oneshot that already ran included. The rollback and commit start paths share one helper, `restore_unit_start`
(`--no-block` for a oneshot), which `tests/test_ctl_lowfixes.py` covers. Before each start the restore clears a
`failed` mark with `systemctl reset-failed`, only for units it stopped itself (a
running oneshot such as the telemetry sample ends "failed (signal)" when stopped). If the rollback succeeds, the stage directory
(`.vesselstack-restore.*`) is deleted; if it fails, the stage and the journal are
kept and their paths are printed, and both hold a copy of the backup including
secrets. If the restore fails before the swap starts, the rollback runs the same way and
leaves only the small record described under "If a restore is interrupted". Removed units, their enable links and rebuilt helpers are in the same journal, so a failed restore puts them back exactly and restarts the units that were running. With `--skip-installer` the restored release's own installer does not run, so only these removals and helper rebuilds repair system files; units that are in the archive keep their current enabled state. The journal is kept until the restore has completed or has been rolled back.
It lives at the fixed path `/var/lib/vesselstack/restore/current` (mode 0700) and is
self-contained: a state file written atomically before each step (phases `prepared`,
`stopping`, `stopped`, `data-swap`, `root-swap`, `externals`, `reloaded`, `starting`,
`committed`, and `rolling-back`, `rolled-back` or `rollback-failed` during a rollback),
copies of the running controller, the lifecycle-lock helper and the journal helper, a
`recover` script, and the snapshot of the system files. The whole journal and the
extracted backup are flushed to disk before the first change, and each tree rename is
followed by a directory flush. After a power loss, the boat computer recovers a restore that was
interrupted by itself at the next boot (see [Recovery at boot](#recovery-at-boot)).

Before it moves anything, a restore or rollback builds the list of services to stop and checks
that it is complete. If the list cannot be built in full, it stops and says "the list of units to
stop could not be built; nothing was moved". Nothing is changed, so run the restore or
`recover rollback` again.

The `*.pre-restore-STAMP` trees are kept until you delete them (they hold the
pre-restore config, secrets and databases, and are not covered by `uninstall
--purge-data`). Verify the system first, then
`sudo rm -rf -- /opt/vesselstack.pre-restore-STAMP /opt/vesselstack-data.pre-restore-STAMP`.
Rollback of a completed restore: stop the stack, move the current trees aside and rename
the `.pre-restore-STAMP` trees back.

#### If a restore is interrupted

A restore that runs in the background keeps going when your SSH session drops. Follow it again
with `sudo vesselstackctl restore --status --follow`; `restore --status`, `recover status` and
`vesselstackctl status` say "running in the background" while it runs, and `doctor` shows a WARN.
If the background restore itself stops (it was killed, or the Pi lost power), your terminal says
"The restore worker stopped in phase ..." and the journal stays in place, as below. After a reboot
the status commands no longer call it running, because the old process is gone; use `recover status`
and `recover rollback`.

If the restore stops half-way (it ran with `--foreground` and the SSH session dropped, the power
failed, the Pi was shut down or rebooted in an orderly way, the process was killed, or it printed
`RECOVERY ERROR`), the journal stays in place. After an orderly shutdown or reboot `recover status`
shows the phase it stopped in and "the system is shutting down" as its last error; the recovery at
boot normally rolls it back for you. Check
how far it got, then undo it:

```bash
sudo /var/lib/vesselstack/restore/current/recover status
sudo /var/lib/vesselstack/restore/current/recover rollback
```

While the journal is unfinished, the Control Panel, a browser-started update and the boat
profile command report that VesselStack is busy, as `vesselstackctl` commands already do. The
recovery itself is not affected.

The same two commands are available as `sudo vesselstackctl restore-recover status` and
`sudo vesselstackctl restore-recover rollback`, and `sudo vesselstackctl restore --status`
is a short form of `status`. The `recover` script works even when `/opt/vesselstack` has been moved aside or
replaced, because everything it runs is in the journal directory. `sudo vesselstackctl
restore-recover ...` runs the INSTALLED controller, which after an interrupted restore may be
the restored (possibly older) release's, so prefer the `recover` script. `rollback` puts the
previous application and data folders and the system files back and starts the previous
stack. It decides for each folder by its identity (inode): the folder put back is the one
recorded, and the rollback is recorded as done only with both originals in place. It never
deletes a folder it does not recognise: an EMPTY unrecognised directory in the way is removed
with `rmdir`, anything with content stops the recovery, which names the path and changes
nothing. Before moving folders it stops every writer unit (whatever its state, including one
that restarts by itself; each must end `inactive` or `failed`) and the Docker containers of
the `vesselstack` compose project or that mount the application or data folder, a folder inside them or (read-write) a parent of them, once,
and checks that they are gone; the ones outside the stack are started again afterwards, as for a restore; if anything cannot be stopped, or Docker does not answer while
its processes are running, the recovery ends with `rollback-failed`, nothing moved, and names
what is in the way. Such a refusal ends with one next step: fix the cause it names, then run `sudo /var/lib/vesselstack/restore/current/recover rollback` again. The by-hand procedure (see below) is printed only when the journal itself cannot be used (unreadable or invalid state, python3 or the helper missing or not working, an abandoned journal that no longer validates), because a retry cannot help then. Containers are named as stopped only after `docker stop` has run for them and they are gone. If the containers cannot be written to the journal (a full disk), the rollback does not stop: it warns, names them, tells you the `sudo docker start <names>` command (they will not be started again automatically), stops them and goes on; a restore that has not moved anything yet still ends cleanly instead. A host without a running systemd (a container, a rescue system) has no units to wait for: they all count as stopped. A rollback there puts the folders back but cannot reload systemd, restart the firewall or start anything: it says so in one note, ends like "the previous system is back in place, but it could not be started" (exit status 3, nothing pending) and tells you to run `sudo systemctl daemon-reload`, `sudo vesselstackctl start` and `sudo vesselstackctl doctor` after booting normally. (A restore itself still needs a running systemd.) `vesselstack-firewall.service` and `vesselstack-socketcan.service` are
deliberately left alone. It restores the system files from the snapshot only if the restore had
begun to change them; this holds after a failed attempt too, because the phase it started from
is remembered (`rollback_from`). It refuses a damaged snapshot, and validates everything it
reads from the journal before acting on it. The journal that a restore has just written is
validated the same way before anything is stopped, so a restore that the recovery would reject
refuses to start. A restore that had already completed is never rolled back;
`rollback` then only finishes the cleanup.

The journal records which boot last wrote it (`boot_id`, left out where the system does not
provide one) and, after a failed rollback, whether trying again can help. `recover status`
puts that on the `Last error` line: "can be retried" once you fix the cause, or "a retry will
not help" when the by-hand steps or the two ways out that were printed with the error are
the way forward. Journals written by 0.9.0 have neither and work as before. At the next boot, the journal's boot id is what tells the automatic recovery whether a restore may still be running (see [Recovery at boot](#recovery-at-boot)).

If the previous system is back in place but cannot be started, the journal is closed anyway
and the message says "The previous system is back in place, but it could not be started"
(exit status 3). Run `sudo vesselstackctl start`, then `sudo vesselstackctl doctor`. A start
problem unrelated to the restore therefore cannot lock you out.

While a restore is unfinished, every `vesselstackctl` command that changes the system, and
the installer, refuse to run ("A restore did not finish ... Nothing else can change this
system until it is resolved."). `status` and `doctor` report it, and `doctor` also warns
about leftover restore directories, which contain a copy of the backup including secrets.
A journal that only has cleanup left (phase `committed` or `rolled-back`) blocks nothing, with one exception: a new `restore` first tries to finish that cleanup and is refused ("an earlier restore did not finish") only if the journal is still in place afterwards; run `sudo /var/lib/vesselstack/restore/current/recover rollback`, which then only finishes the cleanup, and try again.

If the rollback keeps failing and both original folders are already in place, you can give
up on it instead:

```bash
sudo /var/lib/vesselstack/restore/current/recover abandon --yes
```

`abandon --yes` closes the journal without rolling back, removes the staged copy of the
backup and keeps the folders as they are; it does not re-check the system files and does not
start the stack (afterwards run `sudo vesselstackctl doctor` and `sudo vesselstackctl start`).
Because `vesselstackctl start` does not start `vesselstack-backup.timer` or
`vesselstack-alerts.timer`, `abandon` itself starts again the units the restore had stopped
(best effort) and prints which were started and which could not be, starts again the containers outside the stack that it had stopped (the same list, `quiesced-containers`), and says when the firewall is not running. The abandon records the phase it was abandoned from (`abandoned_from`), so the warning about system files appears only when the restore had begun publishing them (an older record without it gets a "may have begun" wording). A journal that was already marked abandoned (the abandon was cut short) gets the same follow-up the next time the recovery or a new restore finishes it, and an abandoned journal that no longer validates ends with the manual procedure below and is never turned into a rollback. If the restore had begun
publishing system files (phase or starting phase `externals`, `reloaded` or `starting`), the
unit files, `/usr/local/sbin/vesselstackctl` and the helpers may belong to the RESTORED release:
`abandon` then keeps the snapshot of the previous system files (`files/` and `manifest`) in the
`abandoned-STAMP` record and prints a warning with the command that brings them back to the
installed release, `sudo /opt/vesselstack/installer/install.sh --config
/opt/vesselstack/config/vesselstack.env --start` (with your real paths; if that installer is
not there it tells you to rerun the installer for the installed version). It also lists the
directories it leaves behind that exist (the stage if it could not be removed,
`<root>.failed-restore-STAMP`, `<data>.failed-restore-STAMP`, `<root>.pre-restore-STAMP`,
`<data>.pre-restore-STAMP`); they contain a copy of data including secrets and are not
removed. It is allowed only when both original folders are in place; otherwise it refuses and
names the folder that is not the original. Without `--yes` it only says what it would do and
lists the same.

If the state file of the journal is unreadable, has a repeated key or fails validation, every
recovery command refuses, changes nothing, and ends with the same procedure: 1) stop every
active `vesselstack-*` unit except `vesselstack-firewall` and `vesselstack-socketcan`, and the
containers of the `vesselstack` project and any other container that mounts the two folders, a folder inside them, or a folder that contains them (such as `/` or `/opt`) (found
with `sudo docker ps --no-trunc --format '{{.Names}} {{.Mounts}}'`, run again after the stop; go on only when none is left), with the `systemctl` and `docker`
commands it prints (`list-units ... --all --plain --no-legend`), and go on only when the same list shows
every other unit as `inactive` or `failed`; 2) check that
the application and data folders (printed when they can be read from the journal) are the ones you
expect; if one is missing, or was swapped, its previous copy is next to it as
`<name>.pre-restore-STAMP` (delete nothing; make each move with `sudo mv -T`, so a move onto an existing folder fails instead of nesting it; with an unreadable stamp it tells you to move no folder
if any unclaimed `<name>.pre-restore-*` exists it tells you to leave the journal, move nothing and get help); 3) both folders must come from the
same side; 4) move the journal aside
with `sudo mv -T /var/lib/vesselstack/restore/current /var/lib/vesselstack/restore/current.manual-DATE` (if it says the target exists, use another name);
5) start the stack with the installer of the application folder (`--start`), which also puts the unit
files, `/usr/local/sbin/vesselstackctl` and the helpers back in line and starts the timers; if it stops,
it says why: fix what it names and run it again; only if it cannot be run at all, use `sudo vesselstackctl start` (the
system files may then belong to the restored release and the timers (backups, alerts, telemetry) stay stopped until the
installer has been run); then run `sudo vesselstackctl doctor`. The commands in this by-hand procedure have
been checked by tests as text and have not yet been exercised on a boat computer with running services. There is deliberately no command that deletes or clears the
journal. The `recover` script prints the same procedure, with the folders shown as unreadable, when
`python3` is missing or the journal's helper does not run. A folder that is a file instead of a
directory is reported as something in the way at that path (move it away) rather than as a failed
filesystem check.

If the rollback finds that a previous folder cannot be put back (`<folder>.pre-restore-<stamp>` is missing, is a
different folder than the one recorded, or is a symbolic link), it refuses and prints two ways out instead of
the by-hand procedure, whose folder step would move a foreign folder into place. A missing, foreign or
symlinked previous folder is found before anything is moved, so both folders stay where they are; a retry
alone cannot succeed and `abandon` is refused too. (a) If the real previous folder still exists, MOVE it to
`<folder>.pre-restore-<stamp>` with `mv` on the same disk (a copy never matches, the folder is recognised by
its identity; for a symbolic link, remove the link itself and move the folder it pointed to), then run
`sudo /var/lib/vesselstack/restore/current/recover rollback` again. (b) If it is gone, this restore cannot
be rolled back: stop the stack units and containers by hand (the same commands and the same "check that
nothing is left" instruction as step 1 of the by-hand procedure), move the journal aside (`sudo mv -T
/var/lib/vesselstack/restore/current /var/lib/vesselstack/restore/current.manual-YYYYMMDD`) and restore
again from a backup with `sudo vesselstackctl restore /path/to/vesselstack-<time>.tar.gz --yes`, which
replaces both folders together. The restore needs both folders present, so if the application folder or
the data folder is missing at its normal path, first move its `<folder>.failed-restore-<stamp>` (the restored
copy this recovery set aside; the new restore replaces it anyway) back to the normal path with `sudo mv -T` (the text prints the
real paths). If that `.failed-restore-<stamp>` folder does not exist either, stop and get help; otherwise restore again as above. `/usr/local/sbin/vesselstackctl` may belong to the restored release if the restore had begun
publishing system files. On a full disk, when the
containers that had to be stopped could not be recorded in the journal, the warning says they "may not be
started again automatically" and suggests `docker start` only for containers outside the `vesselstack`
compose project (the stack's own containers come back with `vesselstackctl start`). A journal whose
`abandoned_from` is not a known phase is treated as having possibly published system files, and
`abandoned_from=rollback-failed` without a `rollback_from` counts as `starting`; with a `rollback_from` that
is not a known phase the journal does not say, so the snapshot is kept and the "may have begun" warning is shown. `recover abandon` (the dry run and `--yes`) makes the same decision from the phase the journal is in. Operational impact: only
rollback refusals and warnings changed. Rollback: revert the change.

A finished restore leaves a small record under `/var/lib/vesselstack/restore/done-*`, a
rolled-back one `rolled-back-*`, an abandoned one `abandoned-*` (the newest three of each
are kept), holding only the state and the unit lists. The installer puts the helper at
`/usr/local/libexec/vesselstack/restore_journal.py`.

Limits: after the system files have been published, the installed `vesselstackctl` is the
restored release's. If that release is older than this change it does not know about a
pending journal and will not refuse to run; use the `recover` script in the journal
directory. The previous folders kept as `*.pre-restore-STAMP` and any
`*.failed-restore-STAMP`, and any leftover `.vesselstack-restore.*` stage directory, are not
pruned automatically. They hold a copy of the data including secrets; remove them once you
have confirmed that the system is good. **Rollback of this feature:** revert the change; the
journal and record directories under `/var/lib/vesselstack/restore` can be deleted once no
restore is pending.

Back up at least:

```text
/opt/vesselstack/config/
/opt/vesselstack-data/homeassistant/
/opt/vesselstack-data/influxdb/
/opt/vesselstack-data/grafana/
/opt/vesselstack-data/mosquitto/
```

Keep an encrypted copy off the boat and test restoration. InfluxDB needs an
application-consistent backup or a snapshot made while stopped; blindly copying
live database files is insufficient.

### Lifecycle recovery

Applying a restore is a bounded transaction. VesselStack stages and validates
both application and data trees, journals the managed
systemd units, launchers, libexec helpers, update environment, and enable links
outside those trees, then stops the writers before swapping anything: the Control Panel, the homepage refresh, the active timers and their services, and the stack.

Right before the first folder is renamed it checks again, exactly as a rollback does: every writer unit gets a stop (including one that is restarting by itself) and must be inactive, and the Docker containers of the `vesselstack` compose project, or that mount the application or data folder (or a folder inside them) at all, or a parent of them read-write (for example `/` or `/opt`), are stopped and must be gone. A container that only mounts a parent read-only (a monitoring agent's `/:/host:ro`, for example) is left running.

The containers that are not part of the `vesselstack` compose project are written to `quiesced-containers` in the journal before they are stopped, and are started again with `docker start` when the restore completes, is rolled back or is abandoned; the restore says which ones it started and names any that did not start, without failing for it (the stack's own containers come back with the stack). If one cannot be stopped, nothing has moved: the restore ends, starts again what it stopped, and names the unit or container.

Before the journal is written, the restore also proves that the swap renames will work, by renaming an empty test folder into the parent folder of each tree and back, and refuses (changing nothing) when that fails, giving the system error and the two likely causes (the parent folder is not writable or read-only, or it is a separate mount of the same disk); empty test folders (`.vesselstack-restore-probe.*`) left by an interrupted earlier check are removed first, with `rmdir` only.

A restore refuses up front, with nothing changed, when the application or data folder is not a clean absolute path (after normalisation), is `/`, or when one is equal to or inside the other. Before it changes anything it flushes the extracted backup and the journal to disk, which on an SD card can take several minutes (it says so; do not interrupt it).

Every VesselStack unit file and enable link that exists is journaled too, because restoring an older release removes the managed units it does not have.

After the trees are swapped, restore turns off the managed units that the restored version does not have (it removes their unit files and enable links, never touching other `vesselstack-*` units you created), reinstalls `vesselstack-update` and the libexec helpers from the restored release's installer scripts (removing ones that release does not ship, and leaving them alone if the tree has no installer scripts), and lists what it turned off after "Restore completed".

If a later
swap, daemon reload, installer, or start fails, the old trees and journaled
managed paths are restored and a best-effort daemon reload/start is attempted;
failed trees and recovery materials are retained for inspection.

Before a rollback moves any folder it stops every writer unit (including one that is restarting by itself) and the Docker containers of the `vesselstack` compose project or with a mount under the application or data folder, and checks that they are gone; if one cannot be stopped nothing is moved and it is named.

The firewall (`vesselstack-firewall.service`) and the CAN link units (`vesselstack-socketcan.service`) are deliberately never stopped by a restore, a rollback or an abandon. When a rollback has put the system files back from the snapshot and the firewall is enabled, the firewall is restarted so that the previous rules are applied again; if that fails it says so, and the message that the stack could not be started, a failed or refused rollback, `recover status` and `abandon` all tell you plainly when the firewall was running before the restore and is not running now, and how to start it (the journal records at the start whether the firewall was enabled and running; the notice is also given when the firewall is enabled but not running, and then says it was already not running before the restore; a journal from an earlier release has no such record, and the notice then follows the current state). A restore that completes also says so when the firewall was running before and is not now (for example because the restored release does not ship the unit). A firewall restart that fails means the firewall is DOWN, because the restart removes the rules before applying them.

If the rollback
succeeds, the staged copy of the backup is removed; if it fails, the stage directory
and the recovery journal are kept (their paths are printed) and contain a copy of the
backup including secrets, so remove them after recovery.

While the trees are swapped,
the Control Panel, `vesselstack-homepage-refresh.service` and the active VesselStack
timers (and their services) are stopped and started again afterwards.

The restore
keeps a durable journal in `/var/lib/vesselstack/restore/current`, so an interrupted
restore (a lost SSH session, a power loss) can be undone with
`sudo /var/lib/vesselstack/restore/current/recover status` and then `recover rollback`
(see [If a restore is interrupted](#if-a-restore-is-interrupted)).

If the journal itself is damaged and the commands refuse to use it, they print a short procedure to resolve it by hand (see below). The procedure starts by stopping everything that uses the two folders, because after a reboot the stack and its `unless-stopped` containers start again and keep writing into a folder even after it is renamed (`vesselstackctl stop` is refused while the journal is pending): it gives plain `systemctl` and `docker` commands that stop every `vesselstack-*` unit except `vesselstack-firewall` and `vesselstack-socketcan` (`systemctl list-units 'vesselstack-*' --all --plain --no-legend`, so oneshot services that are still starting and units waiting to restart are included, and a unit whose file is gone does not shift the columns) and every container of the `vesselstack` compose project, gives `sudo docker ps --no-trunc --format '{{.Names}} {{.Mounts}}'` to find any other container that mounts either folder (stop it with `sudo docker stop NAME`), and says to go on only when the same `list-units` command shows every line except those two as `inactive` or `failed` (not `active`, `activating`, `deactivating` or `reloading`), repeating the stop otherwise.

It is safe after a failed forward restore too: for each of the two folders, a `<folder>.pre-restore-<stamp>` next to it means the folder at the normal path is the restored copy, which you move to `<folder>.failed-restore-<stamp>` before moving the previous one back; both folders must come from the same side before the journal is moved aside. The procedure names this restore's own stamp (`<folder>.pre-restore-<stamp>` and `<folder>.failed-restore-<stamp>` with the real value from the journal) and says to leave `.pre-restore-*` and `.failed-restore-*` folders with other stamps alone, because earlier restores can leave such folders behind. If the usual read of the journal fails (for example a repeated key), the stamp is read from the `stamp=` line of the state file; only a value of the expected shape is ever printed. When the stamp cannot be read at all, it keeps the generic `<stamp>` wording and says that these steps cannot tell this restore's folders from ones left by earlier restores: a `.pre-restore-*` folder whose stamp also names an archived journal next to the journal directory (`done-<stamp>`, `rolled-back-<stamp>` or `abandoned-<stamp>`) belongs to that earlier restore and is ignored, and if any `<folder>.pre-restore-*` exists next to either folder that no archived journal claims, this restore may have moved a folder and the steps cannot tell which: leave the journal in place, move nothing, and get help. Only when there is no such folder (this restore moved nothing) and both folders are present do you do the stop step, skip the folder step, and go on with the journal step and the start step; if a folder is missing, get help. Modification times are not used, because renaming a folder does not change them.

The last step starts the stack with the installer of the application folder, always: `sudo <application folder>/installer/install.sh --config <application folder>/config/vesselstack.env --start`. It also puts the unit files, `/usr/local/sbin/vesselstackctl` and the helpers back in line with that folder and starts the timers. If the installer stops, it says why: fix what it names and run it again. Only if it cannot be run at all (the file is missing, or it needs something not available at sea, such as a network or a device that is unplugged) does the procedure give `sudo vesselstackctl start`, which starts what is installed; the system files may then belong to the restored release and the timers (backups, alerts, telemetry) stay stopped until the installer has been run, so run it as soon as you can. The snapshot of the previous system files stays in the moved-aside journal. It finishes with `sudo vesselstackctl doctor`.

The stop step counts a container when it mounts either folder, a folder inside them, or a folder that contains them (such as `/` or `/opt`), however it is mounted, runs the `docker ps` command again after the stop and goes on only when no such container is left, and says that `Unit ... not loaded` printed for a unit that is not running is expected and harmless.

The folder moves are made with `sudo mv -T` too, so a move onto an existing folder fails instead of nesting it.

The journal is moved aside with `sudo mv -T`, so a second resolution on the same day fails instead of moving the journal inside the older `.manual-DATE` directory; if it says the target exists, use another name.

The commands in this by-hand procedure have been checked by tests as text and have not yet been exercised on a boat computer with running services. Folder paths read from the journal are printed with control characters replaced by `?`.

##### Recovery at boot

If the power fails in the middle of a restore, the boat computer does not wait for you. When it
starts again, a small service called `boot-vesselstack-restore.service` looks for a restore
journal. If it finds one that an earlier boot left behind, it runs the journal's own
`recover rollback` for you. The previous application and data folders come back and the
stack is started. You then see what happened in `sudo vesselstackctl status` and
`sudo vesselstackctl doctor`.

It only acts on a journal written in an EARLIER boot. A journal written in the boot that is
running now belongs to a restore that may still be going, so the service leaves it alone.
It decides from the journal alone. The service itself only runs the journal's `recover rollback`
command; what that command does depends on the phase (see the table). When the service is not
sure, it HOLDS: it runs nothing, changes nothing, writes down why, and leaves the decision to you
(`sudo /var/lib/vesselstack/restore/current/recover status` shows the state).

| What the journal says | Setting `rollback` (default) | Setting `hold` |
| --- | --- | --- |
| The restore finished or was rolled back (phase `committed`, `rolled-back`) | Cleanup only: `recover rollback` removes the staged copy of the backup and archives the journal | Same cleanup |
| The restore was abandoned (phase `abandoned`) | Cleanup: `recover rollback` archives the journal AND starts the services and containers that restore had stopped | Held: nothing is started |
| The restore was interrupted (phase `prepared` to `starting`) | Rolled back automatically: the folders and system files are put back, then the stack is started | Held |
| A rollback was interrupted (phase `rolling-back`) | Rolled back automatically if the journal says where it started, otherwise held | Held |
| A rollback failed and trying again can help (`rollback-failed`, `retry`) | Tried again, up to two automatic attempts in all; then held | Held |
| A rollback failed and trying again cannot help (`manual`, `previous`) | Held | Held |
| The journal cannot be read, has no boot id (written by 0.9.0) or this boot's id cannot be read | Held | Held |
| The service already ran 3 times for this journal (a rollback or cleanup that hung, was killed or failed) | Held | Held |
| Another VesselStack operation holds the lock (up to ten tries, 30 seconds apart) | Held | Held |

**The limit.** The service runs `recover rollback` at most 3 times for the same journal, whatever
the phase (after a failed rollback, 2 times). Every run counts, also one that hung, was killed by
the 28-minute limit or by a power loss, or ended with the journal in the same phase. A lock that
stays busy is not a run: status 75 counts as a busy lock only when the journal's `state` file is
unchanged by the call (compared by checksum); if the call changed it, the run counts and its result is
`failed`, with no second try in that boot. If `boot-recovery` exists and is not a regular file (a
directory, a link), the limit counts as reached and the service holds. The cleanup of a finished or abandoned restore has the same limit of 3.
After the limit the service HOLDS at every boot and never runs it again for that journal. That means
the system stays AS IT IS: possibly with the application and data folders half swapped and the
services stopped. Nothing then starts it by itself. Run
`sudo /var/lib/vesselstack/restore/current/recover status` and decide: fix the cause and run
`sudo /var/lib/vesselstack/restore/current/recover rollback` yourself, or follow the by-hand
procedure above. A new restore has a new journal and starts again from zero.

To turn the automatic rollback off, set `VESSELSTACK_RESTORE_AT_BOOT="hold"` in `vesselstack.env`
and rerun the installer. The installer writes the choice to `/etc/vesselstack-recovery.conf`
(`MODE=rollback` or `MODE=hold`), which the service reads at boot (it is read as text and never run).
The file must contain exactly one `MODE=rollback` or `MODE=hold` line (uppercase `MODE`, no spaces
around `=`; one pair of quotes around the value, a trailing ` # comment`, blank lines and lines
starting with `#` are fine if you edit it by hand). A missing file means `rollback`. An unrecognised
or empty file means `hold`: no `MODE=` line, another key, `mode=` in lower case, `export`, spaces
around `=`, more than one `MODE=` line, another value, a file that cannot be read or is not a regular
file. The log says why. The installer writes the file with a comment at the top and flushes it to disk
before it replaces the old one.

A restore runs the installer of the backup, with the settings of the backup. If those settings do
not contain `VESSELSTACK_RESTORE_AT_BOOT`, a release that knows the setting writes `MODE=rollback`
again, so a `hold` you chose is lost after such a restore. Check
`cat /etc/vesselstack-recovery.conf` after a restore, and set `VESSELSTACK_RESTORE_AT_BOOT="hold"`
again and rerun the installer if you want it. A release that does not know the setting leaves the
file as it was, and so does a restore with `--skip-installer`.

The service leaves two files in `/var/lib/vesselstack/restore/`, both readable by root only:
`boot-recovery` (what it decided and the result: `rolled-back`, `rolled-back-not-started`,
`cleaned-up`, `held`, `failed` or `timed-out`, with the journal id, the number of attempts,
the times and the reason) and `boot-recovery.log` (everything the rollback printed). A run that
acts starts the log afresh; a run that finds a journal written in the running boot only adds one
line to it. The starting of a new restore deletes the `boot-recovery` record of an earlier one (not
the log). The attempt is written down BEFORE the rollback starts, so a hang or a reboot loop still
counts, and it is flushed to disk (`sync`) before the rollback starts. A result `timed-out` means
the rollback ran past the time limit or was killed (by the limit or by the system). See the outcome with:

```bash
sudo vesselstackctl status
sudo vesselstackctl doctor
sudo journalctl -b -u boot-vesselstack-restore
sudo cat /var/lib/vesselstack/restore/boot-recovery
sudo cat /var/lib/vesselstack/restore/boot-recovery.log
```

`status` and `doctor` show the last automatic recovery in plain words, for example
"rolled back automatically at boot", "rolled back at boot but the stack was not started; run:
sudo vesselstackctl start", "HELD at boot: ...; see: sudo .../recover status" or "automatic
rollback failed at boot (see .../boot-recovery.log)". A rollback or cleanup is shown while its
journal is still pending, or, when none is pending, if it was finished in the current boot or less
than two days ago. A hold or a failure is shown only while its journal is still pending: resolving the
journal ends it. A restore that is still pending stays a FAIL in `doctor`, as before.
A successful `sudo vesselstackctl start` (also `restart`, and `resume` when it starts the whole stack) resolves a
`rolled-back-not-started` record when no restore is pending: it deletes the `boot-recovery`
record (the log stays), so `status` and `doctor` stop asking for a start, and it queues
again a `vesselstack-homepage-refresh.service` that had failed (`reset-failed`, then
`start --no-block`). `sudo vesselstackctl uninstall` deletes `boot-recovery` and
`boot-recovery.log` together with the recovery unit and script. A successful
`sudo ./install.sh --start` (and so an update that starts the stack) resolves it the same way, through the
internal `vesselstackctl restore-boot-resolve`; a render-only run of the installer (without `--start`)
does not clear the record; run `sudo vesselstackctl start` for that. Other results (such as an
informational `rolled-back`) are never removed by a start.

What to know:

- A restore that had finished all but its last step (phase `starting`) is rolled back too. The
  restored folders are kept as `*.failed-restore-<stamp>`, so nothing is lost.
- A failed automatic rollback leaves the services stopped. `status` shows the pending restore
  and `recover status` says what to do.
- The firewall is not stopped by a rollback, but if its restart fails it may not be running
  afterwards. The log then holds "The firewall (vesselstack-firewall.service) is NOT running ...";
  start it with `sudo systemctl start vesselstack-firewall.service`.
- Services still start at boot BEFORE the recovery stops them. Holding them back is not part of this
  release.
- Containers that Docker restarts by itself are stopped by the rollback; they are not prevented
  from starting.
- A journal written by 0.9.0 has no boot id. It is held, not rolled back: use the commands above.
- A restore that is interrupted WITHOUT a reboot is not recovered by this service, because its
  journal belongs to the running boot. A background restore survives a dropped SSH session or a
  closed terminal. This applies to a restore run with `--foreground` or without systemd, which a
  dropped session or a closed terminal stops, and to a background restore that was killed (for
  example with `kill -9`). A restore run with `--foreground` does not catch a hangup or a
  termination signal: it simply stops where it is (nothing is cleaned up), and the journal keeps
  the phase it had reached. Run
  `sudo /var/lib/vesselstack/restore/current/recover rollback`, or restart the boat computer and
  let the service do it.
- An orderly shutdown or reboot during a restore is handled like a power loss: the restore stops
  without a rollback and this service rolls it back at the next boot (or holds it with `hold`). The
  same applies to a rollback that the shutdown interrupted: its journal stays `rolling-back` and this
  service finishes it.
- `systemctl soft-reboot` keeps the kernel and its boot id, so after it the journal still looks like
  it belongs to the running boot and this service does nothing. Run
  `sudo /var/lib/vesselstack/restore/current/recover rollback` by hand after a soft reboot.
- A full `/var` blocks the automatic recovery. The service writes down its attempt before it runs
  anything; if it cannot (a full disk or an unwritable `/var/lib/vesselstack/restore`), it runs
  nothing, prints one line to the journal (`sudo journalctl -b -u boot-vesselstack-restore`) and the
  unit ends without a failure. The restore stays pending. Free some space and run `recover rollback`
  yourself.
- The service waits up to ten times 30 seconds for the lock of another VesselStack operation, then
  holds. Its unit allows 40 minutes in all.
- `sudo vesselstackctl uninstall` is refused while a restore is pending, like every other command
  that changes the system; resolve the journal first.
- You can still run `recover rollback` yourself at any time. The service never starts by hand
  (`sudo systemctl start boot-vesselstack-restore.service` is refused). To remove it, set the
  setting to `hold`, or run `sudo systemctl disable boot-vesselstack-restore.service`.

A restore runs in the background (the unit `run-vesselstack-restore`, see `systemctl status
run-vesselstack-restore` while it runs), so a dropped SSH session does not interrupt it. Ctrl-C
only stops following it. There is no abort: wait for it to end, or, once it has ended or stopped,
undo it with `recover rollback`. If you shut down or reboot the Pi (`sudo reboot`, `systemctl
reboot`, `poweroff`) while a restore runs, the journal records `stop_requested`. Before anything has
been stopped, the restore is cancelled (nothing was changed; the staged copy is removed). After that
it stops where it is at the next step: it is NOT rolled back during the shutdown, because systemd
refuses to start services while the system goes down, and a rollback then would leave the stack
stopped with nothing to start it. The journal keeps its phase, its `last_error` says "the system is
shutting down", and the next boot rolls it back (above). With `VESSELSTACK_RESTORE_AT_BOOT="hold"`
it is held instead, and the stack stays stopped until you run `recover rollback`. The shutdown may
wait up to 10 minutes for a step that is running (the unit's stop timeout); the filesystems of the
application, data and journal folders stay mounted until the restore has stopped. After a power
loss the recovery at boot rolls it back the same way. A restore counts as running only
while its worker process is alive in this boot: after a reboot, `status`, `doctor` and `recover
status` report an unfinished restore, not a running one. If you run `recover rollback` or `recover
abandon --yes` from another terminal while your terminal still follows a restore that has not
started, the terminal says "The restore is no longer pending" and exits with status 1.
If you press Ctrl-C in the first moments, before the background restore has started, the terminal
says it has not started yet and may still start; `restore --status --follow` then waits for it to
appear (up to 30 seconds) and otherwise shows the status with the rollback command.
`sudo vesselstackctl restore --status --follow` re-attaches to a running restore, and
`restore ARCHIVE --yes --foreground` runs the restore in your terminal as older releases did; on
that path, keep the connection stable or run it inside `screen` or `tmux`. Without systemd the
restore also runs in your terminal.

If stopping the
running stack fails, no rollback is attempted under live services. Unrelated
`/etc` files, Docker services, AIS devices, and SocketCAN interfaces are not
removed.

A restore still requires `--yes`, sufficient same-filesystem space,
and a verified archive; inspect and remove `*.pre-restore-*` only after health
checks pass.

### Backup retention

VesselStack keeps the newest `VESSELSTACK_BACKUP_KEEP` backups (default 2) of **each kind** made by
this computer and **permanently deletes** its older ones. Older files it has no record of are removed
by hand. Change it under **Control Panel → Backups → Backups to keep of
each kind**, or in `vesselstack.env`; a saved value applies to the next backup.

| Kind | Made by | Name |
| --- | --- | --- |
| Scheduled | the backup timer | `vesselstack-scheduled-<date>.tar.gz` |
| Manual | **Back up now**, `vesselstackctl backup` | `vesselstack-<date>.tar.gz` |
| Pre-update | updates, component version updates, adding or removing Node-RED | `vesselstack-pre-update-<date>.tar.gz` |

> **Upgrading from 0.21.1 or earlier:** manual and pre-update copies made there are both named
> `vesselstack-<date>.tar.gz` and count as **manual**. The first manual backup afterwards keeps
> itself and the newest older copy this computer made in that folder, and deletes its other older
> ones. To keep them, copy each archive with its `.sha256` to a folder you never back up to, or raise
> the number first. Copies with no record on this computer (made by releases before 0.16.0, on
> another computer or before a reinstall) are not counted or deleted.

- A kind is pruned only after a new backup of that kind has been written and verified, and only
  directly in the folder it was written to, including a `DIRECTORY` you name and the
  `--system-disk-once` folder. The new archive is never removed. Copies in other folders are left
  alone.
- Only regular files with exactly these names, a regular `.sha256` holding a SHA-256 and this
  computer's record of having made and verified them (in `/var/lib/vesselstack/backup-receipts/`)
  are counted or removed, with their checksum and record. Symbolic links and other files are left
  alone.
- A copy without that record, or whose checksum differs from it, is neither counted nor deleted. The
  run prints how many it left. This covers copies from another computer, from before a reinstall or
  a `--purge`, from releases before 0.16.0, and any whose record could not be saved. Remove them by
  hand: **Delete** under **Backups**, or delete the archive with its `.sha256`. One exception is not
  new: a scheduled run also removes a `vesselstack-scheduled-*.tar.gz` that has no `.sha256` at all
  (an interrupted run), wherever it was made.
- An older copy counts toward the number only when it matches its checksum. The first older one is
  read again each time; with a number above 2, further ones count on the record alone, so damage to
  those is not detected here. Copies older than the kept ones are deleted without being read.
- A backup named by an unfinished restore or installation is kept and does not count. If that
  record, or the folder listing, cannot be read, nothing is deleted.
- `vesselstackctl backup --no-prune` deletes nothing. The backup made by the Control Panel
  **Restore** steps uses it, so the copy you chose stays. Use it before restoring an older copy
  from a terminal.
- Over a connection that may not delete saved copies, the Control Panel's **Back up now** uses
  `--no-prune`, and saving a smaller number is refused. In strict mode that is any connection except
  the secure Control Panel or the computer itself. Updates and scheduled backups still delete.
- An invalid number (including `08` or `010`) warns and deletes nothing. A removal that fails is a
  warning and never fails the backup or update. Each removal is printed.
- The new archive is written before old ones go, so allow for up to 3 x `KEEP` + 1 of this
  computer's archives, plus any copies it does not delete. Two
  component updates in a row can replace the backup made before your last release update.
- Not covered: the `*.pre-restore-*` and `*.failed-restore-*` folders a restore leaves, and the
  Control Panel, Home Assistant and display-editor copies of single settings files.

### Scheduled backups

Scheduled backups are **off by default** (and stay off when you upgrade). Set
`VESSELSTACK_BACKUP_SCHEDULE="daily"` or `"weekly"` (the wizard offers this under advanced
settings) and rerun the installer to create, enable and start `vesselstack-backup.timer`. On a
system that is already running, a plain rerun (no `--start`) starts the timer immediately, and
restarts it so a change between `daily` and `weekly` takes effect without a reboot; on a first
install that has not been started yet, the timer starts with the stack. Check with
`systemctl list-timers vesselstack-backup.timer`: it must show a `NEXT` time. It runs at about
the configured local time (daily, or Sundays) with up to 15 minutes of random delay. Set
`VESSELSTACK_BACKUP_TIME="03:30"` (or another local `HH:MM`) before rerunning the installer.
The timer uses `Persistent=false`,
so a Raspberry Pi that is switched off at the scheduled time skips that run and does not make it up when it
boots; `doctor` warns once the last success is older than twice the interval.

> **Upgrading from 0.10.0 or earlier.** On those releases a plain rerun enabled the timer but left
> it inactive until the next reboot, so no scheduled backup ran in the meantime
> (`systemctl list-timers` showed no `NEXT` time). If you set a schedule on 0.10.0, run
> `sudo systemctl start vesselstack-backup.timer` once, or rerun the installer from this release.

> **A scheduled backup is an outage.** Like every backup it stops the whole stack (Signal K,
> InfluxDB, Home Assistant, Grafana, Boat Chat and the rest) while it copies the data, then starts it again.
> Expect no dashboards and no data logging for as long as the backup takes (several minutes, longer
> on a large database). Choose a time when you are not underway, or keep it off and back up by hand.

What a scheduled run does (`vesselstackctl backup --scheduled`, run by `vesselstack-backup.service`):

- It never asks questions. The backup folder must be on a **mounted** `/media` or `/mnt` drive that
  passes the usual safety check (root-owned, no symbolic links); otherwise it refuses without stopping
  anything and the run is recorded as failed. A folder on the system disk is refused unless you set
  `VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK="true"`. `--scheduled` cannot be combined with
  `--allow-unmounted`, `--system-disk-once` or a directory.
- After the new archive has been written and verified, older scheduled archives made by this computer
  are pruned as
  described in [Backup retention](#backup-retention). A run that fails removes the partial archive
  it was writing.
- If another VesselStack lifecycle operation (an update, a restore) holds the lifecycle lock, the run
  exits with status 75 and is recorded as `skipped_busy`. Exit 75 leaves `vesselstack-backup.service`
  in the failed state, so it shows up in `systemctl --failed` until the next successful run.

The result of the last scheduled run is in `/var/lib/vesselstack/backup-last.json`
(`{"result": "success" | "failed" | "skipped_busy", "exit_status", "finished_at", "last_success_at", "archive"}`;
`archive` is a file name only; `last_success_at` is carried forward across failed and skipped runs). `vesselstackctl doctor` reports it: it warns when scheduled backups are
off, when the last success is older than twice the interval (also after repeated skipped or failed runs), and when the last run was skipped, and it
reports a failed last run as a failure. The Control Panel Home page shows the schedule, the last scheduled result and the
timer's next run (read-only). See the logs with `journalctl -u vesselstack-backup.service`, the next
run with `systemctl list-timers vesselstack-backup.timer`, and run one now with
`sudo systemctl start vesselstack-backup.service`.

Rollback: set `VESSELSTACK_BACKUP_SCHEDULE="off"` and rerun the installer, or
`sudo systemctl disable --now vesselstack-backup.timer`. Backups already made are not deleted.

### Resuming after an interrupted backup or restart

A backup, restore or update stops the stack on purpose. If the boat computer loses power, or the command is
killed, while the stack is stopped, nothing used to start it again. Now, before anything stops the stack,
VesselStack writes a record, `/var/lib/vesselstack/resume-pending`, listing the VesselStack units it is about to
stop. If the record cannot be written, the command refuses to stop anything. The record is removed only after the
stack is started again. A leftover record is merged with a new one and never replaced by a shorter list.
`sudo vesselstackctl stop` clears it, so a deliberate stop stays stopped.

- `sudo vesselstackctl resume` starts the units the record lists.
- `vesselstack-resume.service` (a one-shot unit) runs `vesselstackctl resume --boot` at boot, and only while the record
  exists. `resume --boot` waits up to 120 seconds for Docker. Only these boot runs count as attempts: after 3 failed
  boot attempts the next boot skips the retry and logs how to run `sudo vesselstackctl resume`. Manual and
  post-backup resumes neither count nor are capped. A record written by an earlier version keeps its count, read as
  boot attempts. `install.sh` installs and enables it but never starts it. Existing installs get it the next time
  `install.sh` runs, which `sudo vesselstackctl update` does.
- `vesselstack-backup.service` runs `vesselstackctl resume` in `ExecStopPost`, so a killed scheduled backup starts
  the stack again.
- Restore and uninstall know about the unit; uninstall removes the record.
- The `resume-pending` alert (see [Alerts](#events)) fires when the record is older than 15 minutes, and `doctor`
  reports a pending record as FAIL.

**Operational impact:** after a power cut during a backup, the stack now starts by itself at the next boot, and the
interrupted backup is not completed. **Opt out:** `sudo systemctl disable vesselstack-resume.service`; a later
install or update enables it again. **Verify:** `systemctl is-enabled vesselstack-resume.service` and
`sudo vesselstackctl doctor`. **Rollback:** disable the unit as above; delete the record with
`sudo rm /var/lib/vesselstack/resume-pending` only if you want the stack to stay stopped; start by hand with
`sudo vesselstackctl start`. After any return to 0.9.1 (including a restore of a 0.9.1 backup), which has no
`resume` command and does not remove the unit, run `sudo systemctl disable vesselstack-resume.service`, remove
`/etc/systemd/system/vesselstack-resume.service` and `/var/lib/vesselstack/resume-pending`, then
`sudo systemctl daemon-reload`. This was exercised in unit tests only (see "Verification status" under
[Developer validation](#developer-validation)).

Backups also check free space first, flush the archive to disk, remove partial scheduled archives left by an
interrupted run, and record restarting as well as running containers so both are started again.

Further backup and restore checks: a manual backup to a mounted drive under `/media` or `/mnt` is refused unless
the path is root-owned, has no group or world write and no symlinks; a FAT or exFAT drive auto-mounted for a
non-root user is refused until it is remounted root-owned with mode 755. An existing backup folder keeps its
permissions; a missing one is created `0700`. Backup retention goes by file modification time (name as
tie-break), so archives copied without preserving times count as the newest. Backup verification resolves link
chains (including link-through-link chains from npm links and workspaces under `node_modules`) and refuses only when
a resolved path leaves the install, loops or is more than 40 deep, when `..` climbs above the archive root, for an
absolute substituted target, or for a hard link to a symlink; hard-link backups now verify (they were wrongly
refused). Restore flushes the system files it publishes or puts back to disk around each rename, also stops loaded
`vesselstack-*` services and timers the release does not know (owner units; never the firewall or socketcan units),
and after commit, rollback or abandon starts again exactly the units recorded as stopped in the journal, including
owner and template-instance `vesselstack-*` units; units that were inactive stay stopped.

A restore interrupted by a reboot records which filesystem (UUID, else device) each folder lives on. If that
filesystem is not mounted when boot recovery runs (for example a `nofail` USB SSD that mounts late), recovery holds
with "waiting for … to be mounted at …", changes nothing, does not count an attempt, and retries at the next boot;
once the disk is mounted you can also run `sudo /var/lib/vesselstack/restore/current/recover rollback`. Journals
from older releases are unaffected. **Not verified on a Pi:** exercised with a fake `findmnt` in unit tests only.

#### Restore time limit

`VESSELSTACK_RESTORE_TIMEOUT` (whole seconds, default 2700 = 45 minutes) limits how long a restore may take
from stopping the running stack to starting the restored one. Extraction and verification of the backup are
not timed. 0 turns the limit off; any other value must be 600 to 86400, and the restore refuses an invalid
value before reading the backup. If the limit has already passed before anything is stopped, the restore ends
and nothing is changed. If less than a quarter of the limit (at most 10 minutes) is left before the first
folder would be moved, the restore rolls back and nothing is moved. Only the stack controller and the restored
installer are bounded. Folder renames are never interrupted, and once the restored stack has started the
restore commits whatever the time.

While the limit is enforced, a step killed for another reason before it (for example by the out-of-memory
killer) is reported as killed, "(the step was killed, exit 137, before the time limit)", not as "(time limit reached)"; the restore
still rolls back.

A restore that runs out of time rolls back with its own budget of the limit, at most 30 minutes. If the
previous stack cannot be started within it, the previous folders are back but not running (exit 3): run `sudo
vesselstackctl start`, then `sudo vesselstackctl doctor`. As a last resort systemd stops the detached restore
worker after the limit plus the rollback budget plus 5 minutes (`RuntimeMaxSec`). That does not roll back: run
`sudo /var/lib/vesselstack/restore/current/recover rollback`, or reboot and boot recovery handles it.

`recover rollback` and boot-time recovery have no time limit. Without a `timeout` command on the system the
limit is not enforced and a warning is printed. In `--foreground` restores, Ctrl-C does not reach a running
stack controller or installer step while it is bounded; the journal still recovers. `restore --status`,
`recover status`, `vesselstackctl status` and `doctor` show the limit and when it runs out; a follower says
"The restore worker was stopped after its time limit in phase ..." when the worker ended after its deadline,
and `status` says "RUNNING PAST ITS TIME LIMIT" when it is still there after the limit and the rollback
budget.

Rollback: set `VESSELSTACK_RESTORE_TIMEOUT=0` in `vesselstack.env` to turn the limit off (the systemd backstop
is then not set either). **Not verified on a Pi:** exercised in unit tests only; see
[VALIDATION.md](../VALIDATION.md).

## Updating

This is the one place in the README that describes updating and rolling back.
Updates and backups started from the Control Panel never prompt; when one stops
for something you can fix, the result banner shows a **To fix:** line with the exact step.
**Back up & install** and **update from folder** instead show a dialog when the backup drive is
not mounted (see [Backups](#backups)).

1. **Back up first** to a mounted external drive (see [Backups](#backups)):

   ```bash
   sudo vesselstackctl backup
   ```

2. **Re-run the pinned release installer.** On the Pi, over `ssh -t`:

   ```bash
   curl -fsSL https://github.com/jclima/VesselStack/releases/download/v0.12.0/get-vesselstack.sh | sudo bash
   ```

   The installer finds the installed system, never overwrites it silently, and offers
   `vesselstackctl update <release dir>` for the release it unpacked under
   `/opt/vesselstack-release/<version>`. After you confirm, `vesselstackctl update` runs the
   release's `install.sh --dry-run` preflight, makes and verifies a full backup, then runs
   `install.sh --start`. Answer **n** to leave the system untouched; the installer prints
   the exact command to run later. Services restart briefly, so do not update while underway.
   If the backup drive is not mounted, the installer asks, before calling the controller and
   before anything is stopped, whether to mount it, pick a USB drive, check again, or back up
   to the system disk once (see [Backups](#backups)); `--yes` and `--defaults` never choose and
   the update stops with the reason. Plain `sudo vesselstackctl update` with no argument fails: the command needs the release
   directory, for example `sudo vesselstackctl update /opt/vesselstack-release/0.12.0`.
   Without internet, use `--offline --bundle ...` as described under
   [Offline install](#offline-install-no-internet-on-the-boat).

3. **Or use the Control Panel.** An authenticated session can check the public
   `jclima/VesselStack` releases. Stable releases are shown by default; enable
   **Include early test releases** on the Updates tab to list pre-releases as well, which you need for any release
   GitHub publishes as a pre-release. The panel shows the installed version and, for a newer release, a link to its release notes. Nothing contacts GitHub until you press
   **Check for updates**. **Back up & install** asks for confirmation in a dialog, verifies the downloaded SHA-256 manifest, safely extracts the
   release, runs preflight, then makes and verifies a backup on a mounted external drive
   (`/media` or `/mnt`; the browser cannot change the destination). A failed or unmounted
   backup stops the update unless you choose, in the dialog the panel shows, to mount the drive, back
   up to the system disk once or install without a backup. A detached updater restarts the Control Panel and verifies its
   new version before the browser reconnects. The panel uses ordinary HTTP and serializes
   its own update, configuration and component operations; do not run CLI maintenance
   commands at the same time. Transient updater files under `/var/lib/vesselstack` are not
   backed up; configuration and data are.

| Installed version | Update to 0.12.0 |
|---|---|
| 0.11.0, 0.11.1 | Control Panel, the pinned installer or `sudo vesselstackctl update <release dir>` (see [Upgrading to 0.12.0](UPDATING.md#upgrading-to-0120)); read the 0.12.0 and 0.11.1 [changelog](../CHANGELOG.md#0120---2026-12-09) notes first |
| 0.10.0, 0.10.1 | Control Panel, the pinned installer or `sudo vesselstackctl update <release dir>` (see [Upgrading to 0.12.0](UPDATING.md#upgrading-to-0120) and [Upgrading to 0.11.0](UPDATING.md#upgrading-to-0110)); read the 0.11.0, 0.11.1 and 0.12.0 [changelog](../CHANGELOG.md#0120---2026-12-09) notes first |
| 0.9.1 | Control Panel, the pinned installer or `sudo vesselstackctl update <release dir>` (see [Upgrading to 0.10.0](UPDATING.md#upgrading-to-0100)); read the 0.10.0, 0.10.1, 0.11.0 and 0.11.1 upgrade notes in the [changelog](../CHANGELOG.md#0100---2026-12-06) first |
| 0.9.0 | Control Panel, the pinned installer or `sudo vesselstackctl update <release dir>` (nothing extra; see [Upgrading to 0.9.0](#upgrading-to-090)) |
| 0.8.0 | Control Panel or the pinned installer |
| 0.7.0 to 0.7.1 | Control Panel or the pinned installer |
| 0.6.0 to 0.6.4 | Control Panel or the pinned installer |
| 0.5.7 | Control Panel or the pinned installer |
| 0.5.5, 0.5.6 | Same as 0.5.7: the browser updater was introduced in 0.5.5 |
| 0.5.4 or earlier, including 0.4.x | Run the pinned installer from the CLI once (these versions cannot update from the browser); read [Upgrading from 0.6.x or older](UPDATING.md#upgrading-from-06x-or-older) first |

The 0.10.0 upgrade notes in the [changelog](../CHANGELOG.md#0100---2026-12-06) apply from every row below 0.10.0, including the Signal K read-token approval. 0.10.0 and 0.12.0 are stable releases; 0.10.1, 0.11.0 and 0.11.1 remain historical pre-releases. The first update into 0.9.0 or newer from an older release is run by the previous Control Panel, so **Finish this update** applies from the next update on.

A checksum shows a download is intact; it is not signed provenance. The signature on the `v0.12.0` tag (see [Download VesselStack](#3-download-vesselstack)) is the provenance check, and the installer does not perform it for you.

Updating to 0.12.0 uses the full installer and preserves the verified-backup rollback path. The 0.6.4 installer replaced the `vesselstackctl` command atomically; retain that historical note when diagnosing an older upgrade.

**Rollback.** Downgrades are refused. If an update fails, the verified pre-update backup is
kept. Check it and restore it during a maintenance window:

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

There is no automatic rollback. To update from a reviewed source checkout with
`install.sh --dry-run` first, see [Updating and offline install](UPDATING.md).

### Offline install (no internet on the boat)

Prepare a bundle on a connected machine, carry it to the boat, and install with
`sudo bash get-vesselstack.sh --offline --bundle /path/to/offline-bundle --tarball /path/to/vesselstack-0.12.0.tar.gz`.
The bundle must be root-owned and not group/world-writable. Steps: [Updating and offline install](UPDATING.md#offline-install-no-internet-on-the-boat).
The bundle does not include Tailscale: [remote access](#remote-access-with-tailscale) needs internet to install, so run `sudo vesselstackctl remote enable` before going offline.

## Stopping or removing services

Stop services without deleting persistent data:

```bash
sudo systemctl stop vesselstack-chat.service
sudo systemctl stop vesselstack-control-panel.service
sudo docker compose \
  --env-file /opt/vesselstack/config/vesselstack.env \
  -f /opt/vesselstack/compose.yml down
```

With MQTT TLS on, add `-f /opt/vesselstack/compose.mqtt-tls.yml` after `-f /opt/vesselstack/compose.yml`.
Use the same additional `-f` argument for each rendered Bluetooth override present in the install root:
`compose.homeassistant-bluetooth.yml`, `compose.signalk-bluetooth.yml`, and
`compose.homeassistant-bluetooth-recovery.yml`.

Remove services while preserving configuration and data:

```bash
sudo vesselstackctl uninstall
```

This also removes the installed `vesselstack-update` launcher and its root-owned
`deploy-chat.py` helper.

Uninstall also removes the pending-restart record (`resume-pending`), the settings loader and parser in
`/usr/local/libexec/vesselstack/` (`env-load.sh`, `env_file.py`), `/etc/vesselstack/update.env`, and the watchdog
(`system.conf.d/60-vesselstack-watchdog.conf`) and journald (`journald.conf.d/60-vesselstack.conf`) drop-ins. The
watchdog stays armed until the next reboot and the journal cap until journald restarts. When the stack cannot be
stopped (for example because Docker was removed), uninstall warns and continues. It keeps Docker images and any
`*.pre-restore-*` or `*.failed-restore-*` folders, and lists them.

After verifying an off-boat backup, default-path installations can also remove
all configuration and data with the explicit destructive confirmation. Purge
confirmation and default-path safety checks run before any service is stopped
or file is removed:

```bash
sudo vesselstackctl uninstall --purge-data --yes
```

`--purge-data --yes` also removes `/var/lib/vesselstack` and `/opt/vesselstack` with its installer copy and marker.
It refuses, without changing anything, when `/opt/vesselstack`, `/opt/vesselstack-data` or `/var/lib/vesselstack` is
a symlink or a mount point.

The optional display firmware build keeps its toolchain cache (about 2 GB) in the
Docker volume `vesselstack-esphome-cache`. A plain `uninstall` leaves it and
prints how to remove it (`docker volume rm vesselstack-esphome-cache`);
`--purge-data --yes` removes it as well (best effort).

## Troubleshooting

### A prerequisite is missing

Install the reported command and rerun `--dry-run`. Confirm `docker compose`
works; the deprecated standalone `docker-compose` command is insufficient.

### "Compose template validation failed"

The installer checks the Compose template with `docker compose config` before it changes
anything, and prints Docker Compose's own message under that heading, indented. Read that
message: it names the setting or file at fault. Fix it, then rerun `--dry-run`. If it says
"Docker Compose printed no message", run `docker compose version` and report both.

- "WARN: Docker Compose ... is older than 2.10.2, the oldest version this release is checked with":
  the installer continues. If the template check fails afterwards, the message under the heading is the
  reason. To upgrade, install the Compose plugin from Docker's apt repository
  (<https://docs.docker.com/engine/install/debian/>), then run
  `sudo apt-get install --only-upgrade docker-compose-plugin`.
- Release 0.9.0 only: on Docker Compose older than 2.35 (for example Debian's 2.26.1) the
  check stopped with the heading and no reason, because 0.9.0 used a `config` option that
  Compose gained in 2.35 and hid the error. Nothing was changed. 0.9.1 and newer use that option
  only when the installed Compose has it, and otherwise check the same template with a
  temporary, empty `nodered.env`. Update with 0.9.1 or newer; `docker compose version` shows
  what you have.

Continuous integration checks the template with real Docker Compose 2.10.2 and 2.26.1 (Docker's
official `docker:20.10.17-cli` and `docker:26.0-cli` images, pinned by digest) in
`tests/test-old-compose.sh`, so a feature newer than the oldest one fails the build.

### `doctor` shows power, watchdog, journal or scheduled-backup lines

See [Unattended operation and power](#unattended-operation-and-power) and
[Scheduled backups](#scheduled-backups). `WARN UNDER-VOLTAGE RIGHT NOW` means the power supply or
cable is inadequate: fix it before trusting anything else. `FAIL the last scheduled backup failed`
means the last timer run did not complete (usually the backup drive was not mounted):
`journalctl -u vesselstack-backup.service`, mount the drive, then run
`sudo systemctl start vesselstack-backup.service`. `WARN a hardware watchdog device exists but VesselStack
has not enabled it` (Raspberry Pi only; `INFO watchdog.service owns the hardware watchdog` needs no action) and `WARN the system journal has no VesselStack size cap` are fixed by rerunning the
installer.

A `WARN Signal K data` line (needs token, approval pending, token rejected) means VesselStack cannot read
Signal K: see [Signal K read token](#signal-k-read-token). It never changes the exit code.

### "Refusing to back up: ... is not mounted"

The backup folder is under `/media` or `/mnt` and the drive is not mounted. From a terminal
(`ssh -t`) the update or backup now asks what to do: mount it, pick a connected ext4 or exFAT
USB drive, check again, or back up to the system disk once (see [Backups](#backups)). Without
a terminal, or from an installed 0.6.0 or earlier controller, mount the drive and run again, or
use `sudo env VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update <dir>` for one
backup on the system disk. In the Control Panel (0.6.2 or later) **Back up & install** shows a dialog
for this instead of failing. A FAT32 (vfat) drive is refused; use ext4 or exFAT.

### The installer stops on `BOAT_UNITS` or "cannot be written safely"

Run it from a terminal (`ssh -t`) and answer the prompt: it offers to set the units or to
enter a replacement value, keeps a root-only copy of the previous file as
`<file>.before-fix-<time>` (safe to delete once the install works), and then continues. If it
only prints the message, the run had no terminal, `--yes` or `VESSELSTACK_NONINTERACTIVE=true`
was set, or the value is a generated password or token or comes from the environment: edit the
named setting in the file as printed, then run again. See [Upgrading from 0.6.x or older](UPDATING.md#upgrading-from-06x-or-older).

The prompt for an unsupported units value looks like this:

```text
BOAT_UNITS in /opt/vesselstack/config/vesselstack.env is "imperial", which is not supported.
  [1] US customary (feet, °F, psi, US gallons)
  [2] Metric (metres, °C, kPa, litres)
  [c] Cancel (nothing is changed)
Choice:
```

An unsafe value (a token or other setting with an apostrophe plus a backslash, double quote,
dollar sign or backtick, a line break, or a control character) is offered as
`[1] Enter a new value for <KEY>`; what you type for a token, password or key is hidden and is
never printed or logged, and a replacement that is still unsafe is refused. Your answer is saved
in the settings file, the installer prints `Changed <KEY> in <file> (previous copy: <file>.before-fix-<time>)`
and starts over with the same options. The previous copy is root-only; delete the
`*.before-fix-*` copies once the install works. `c`, an empty answer at the end of input or
five minutes without an answer prints `Cancelled. Nothing was changed.` and leaves the file as
it was.

Limits: only settings written in the file you pass with `--config` are offered (a value
that comes from the environment is not), generated or preserved passwords and tokens (InfluxDB,
Grafana, MQTT, Boat Chat, Control Panel) are never offered because the running services still hold the
old value (change it in the service first, then edit the file), and a symbolic link, a file not
owned by root, a file in a folder (or under a parent folder) that other users can change, or a
file whose edit cannot be verified is left untouched. For an unsupported units value the manual
`sed` command is printed; for an unsafe value you are told to edit the setting by hand. Runs without a terminal (cron, a service, the Control Panel, `--yes`,
`VESSELSTACK_NONINTERACTIVE=true`) never ask: they stop before changing anything and print the
exact fix. A dry run that you answer does save the fix you chose.

### An installation or update did not finish

While an installation or update is running, the installer keeps `config/install-in-progress`; it is removed once the services have started (or, for a run without `--start`, when no earlier `--start` run failed), so a leftover file means the last run did not finish. `installed-version` is written before the services are started and does not by itself show that they were. `get-vesselstack.sh` reads the marker: a rerun for the same version continues the unfinished installation with the installed configuration, no wizard and no new backup (it asks first, unless `--yes` or `--defaults`); an older version is refused while a newer update is unfinished; and a failed update names the backup recorded in the marker. `vesselstackctl doctor`, `status` and `version` report the marker: `doctor` prints `FAIL installation of VERSION did not finish` with the command to continue and, when a backup is recorded, the command to restore it; `status` shows an `Installation INCOMPLETE` line and exits non-zero; and `vesselstackctl update` passes its backup to the installer in `VESSELSTACK_PREUPDATE_BACKUP`, so the marker records it and a failed update prints the exact restore command.

### A port is already allocated

```bash
sudo ss -lntup
```

Stop the conflicting service or deliberately change the published port in the
template and this README together.

### Boat Chat cannot read telemetry

```bash
curl -fsS http://127.0.0.1:3000/signalk
sudo journalctl -u vesselstack-chat.service -n 100 --no-pager
```

Confirm Signal K and InfluxDB values in
`/opt/vesselstack/config/boat-chat.env`.

If Boat Chat says "Signal K requires a read token", or `sudo vesselstackctl signalk-token status` exits 8,
request and approve a [Signal K read token](#signal-k-read-token).

### Mosquitto restarts repeatedly

```bash
sudo ls -lnd /opt/vesselstack/config/mosquitto-auth
sudo ls -ln /opt/vesselstack/config/mosquitto-auth/
sudo docker logs vesselstack-mosquitto --tail 100
```

The directory must be `root:1883` mode `0750`, and `passwords` and `acl` must
both exist and be owned by `1883:1883` with mode `0600`. To repair them, re-run
`sudo ./install.sh --config /opt/vesselstack/config/vesselstack.env` (add
`--start` to restart the stack); the sync rewrites the files and fixes the
modes. A client that
connects but receives nothing, or whose publishes vanish, is usually missing
from the ACL (see [MQTT access control](#mqtt-access-control)).

### MQTT broker (or another container) is down after a reboot

Versions before this fix reloaded Mosquitto with `docker kill -s HUP` after every MQTT access sync (Control
Panel **Apply saved settings**, display changes, `vesselstackctl start`, the installer). Docker records that as a manual stop,
so after the next reboot `vesselstack-mosquitto` stayed down even though it had kept running until then.
`sudo vesselstackctl doctor` warns about a running VesselStack container in that state ("Docker marked ... as
manually stopped"). To repair it, run `sudo vesselstackctl start` (or `sudo vesselstackctl resume`, or reinstall
with `--start`): after starting the stack it reads each running `vesselstack-*` container's Docker
`config.v2.json` (root only) and restarts each marked container once, with a `NOTE:` line (a few seconds of
MQTT interruption for the broker). It changes nothing when no container is marked or the file cannot be read.
Rollback: none needed; the repair is a plain `docker restart`. **Verify:** `sudo vesselstackctl doctor` shows no
"manually stopped" warning, then reboot and check `sudo vesselstackctl status`.

### Boat Chat reports "not ready"

`vesselstackctl status` prints `Boat Chat unreachable (URL)` when `/health` does not answer, and
`Boat Chat not ready: REASONS` when it answers but a readiness layer fails, naming each one: the memory index is
empty, the telemetry index is not built yet (the indexer first runs 2 minutes after boot), was built for another
boat profile, or is older than its limit (`limit_seconds` in `/health`, 45 minutes: the indexer runs every 30
minutes, so a healthy index is never older than about 30 minutes; an older one means a missed or failing run, see
`systemctl status vesselstack-telemetry-indexer.service`), or no supported answer provider is set. Before this
release the limit was 15 minutes, so a healthy Boat Chat showed `unavailable or not ready` for about half of
every indexer cycle. Right after a first install, "telemetry index not built yet" is expected for a few minutes.

#### Memory index empty

Symptom: `curl -fsS http://127.0.0.1:8765/health | jq .readiness` shows
`layers.memory = {"ready": false, "chunks": 0}`, `vesselstackctl status` says
`Boat Chat not ready: memory index is empty ...` and `vesselstackctl doctor` prints `FAIL Boat
Chat memory index is empty`. Releases before 0.4.3 never built the index on a
fresh install. 0.4.3 and later build it during installation, on upgrade and on
`vesselstackctl start`. To fix an install that predates that, or one whose build
failed (the installer printed `WARN: ... memory index could not be built`):

```bash
sudo vesselstackctl reindex      # builds it as the service user; prints "memory index: ... (N chunks)"
sudo vesselstackctl doctor
```

If `reindex` itself fails, its message names the cause (missing Python
environment: rerun the installer; state directory missing or a file owned by
root: the `chown` command it prints).

### Signal K not running / EACCES on package.json

Symptom (`SIGNALK_MODE=docker`): the `vesselstack-signalk` container restarts or
exits and `sudo docker logs vesselstack-signalk` shows
`EACCES: permission denied, open '/home/node/.signalk/package.json'`. The
`signalk-server` image runs Signal K as its `node` user (uid/gid 1000, config
directory `/home/node/.signalk`), but `<data>/signalk` was created by Docker as
`root:root`. No release before 0.4.3 created it; 0.4.3 and later create it
as `1000:1000` mode 0750 before `compose up` and repair a root-owned one on
every installer run, so rerunning the installer from the release (see
[Updating](#updating)) fixes it. `sudo vesselstackctl doctor` also
detects the condition and reports it. Start with the read-only doctor output
and inspect the exact configured Signal K data directory and ownership. The
installer repairs only the known state conservatively: an empty or root-owned
directory with safe contents may be repaired, while symlinks, hard links,
special files, or another owner are left untouched with instructions. Resolve
the indicated cause, then rerun the supported installer repair. Do not
blanket-chown the Signal K tree or restart the container while ownership and
symlink state are still unknown.

### Signal K plugin skipped (WARN: skipped ...)

Symptom: the installer prints `Signal K data path: WARN: skipped <package>: could
not read <data>/signalk/node_modules/<package>/package.json (permission denied)`
and the feature (the InfluxDB writer plugin `signalk-to-influxdb2`, or a marine
essentials plugin: `signalk-anchoralarm-plugin`, `@meri-imperiumi/signalk-logbook`,
`@meri-imperiumi/signalk-autostate`) is missing in Signal K. The unprivileged
Signal K data path helper could not read that plugin's `package.json`, so it
does not install or overwrite anything there. The cause is usually wrong ownership
or permissions of Signal K's `node_modules`, or a link or unusual file in its
place. Check with `ls -ld` on the path in the message; the directory tree should
belong to the Signal K user (uid/gid 1000 in Docker mode). Fix the ownership
(or remove the odd entry if it is yours), then rerun the installer. The warning
does not change the installer's exit status or any other step. Rollback of the
warning itself: revert the change; the plugin is skipped as before, silently.

### Container mount permissions fail

Inspect the affected container log and mount. Do not recursively change all
ownership: containers use different internal user IDs.

## Developer validation

Run `python3 -m unittest discover -s tests -p 'test_*.py'` and the shell suites under `tests/`
(protected temporary roots, CI jobs, and the ESPHome config test) as described in
[Development: Developer validation](DEVELOPMENT.md#developer-validation).
For the lifecycle/install boundary, also run `bash tests/test-clean-install.sh`
and `bash tests/test-lifecycle.sh` in an isolated Linux container. The lifecycle doctor power check hides any host `vcgencmd`, so the suite also passes on a real Raspberry Pi. Installer
dry runs set `PYTHONDONTWRITEBYTECODE=1`, so validation does not create Python
bytecode in the source or bundled runtime tree.
The restore time-limit tests use budgets large enough to be stable under load, so that class takes about a minute.
The lifecycle test fixtures stage the shared settings loader (`scripts/lib/env-load.sh`) next to the copied
`reconcile-lifecycle.sh` and `memory-index.sh`, as the installer does.
The real systemd browser-update acceptance test (`tests/test-browser-update-systemd.sh`) stages
`common/env_file.py` with the other `common/` modules, because `config_registry.py` and
`component_versions.py` load that shared env-file parser when the control panel starts.
Run the install suites as root on Linux: they install for a temporary non-root `vsstest` account,
because the installer refuses a uid-0 service account. The new check in `tests/test-clean-install.sh`
(the resume unit is enabled but never started) and the new resume and interrupted-backup blocks in `tests/test-lifecycle.sh` have
not been run yet and must pass on Linux CI before a release. A few new Python tests check source
order only, not behaviour; see the development guide.
`tests/test-clean-install.sh` and `tests/test-offline-install.sh` set `VESSELSTACK_FIRSTRUN_ATTEMPTS=1` and
`VESSELSTACK_FIRSTRUN_DELAY=0`, so the first-run account probe (which their fake `curl` never answers) does not wait
6 x 5 s on every `--start` run; `tests/test_firstrun_warning.py` covers the probe and its retries.
`tests/test-clean-install.sh` and `tests/test-offline-install.sh` also point `VESSELSTACK_IPTABLES`,
`VESSELSTACK_IP6TABLES` and their `-restore` variants at logging stubs: a `--start` run with the firewall disabled calls
the installed `vesselstack-firewall remove`, which does not use `PATH`, so a root run on a real VesselStack host must
never touch the host's rules. The installer passes the test's settings file and system root to that helper, so it reads
the test settings (never the host's `/opt/vesselstack` file); `tests/test-clean-install.sh` checks that the stubs logged
IPv4 and IPv6 calls and that no `/opt/vesselstack` settings error was printed.
GitHub `ubuntu-latest` is now Ubuntu 26.04, whose default coreutils are uutils. Its `install -d` creates missing
parent directories with the umask, so under the installer's `umask 077` a new parent of `VESSELSTACK_ROOT` or
`VESSELSTACK_DATA` (for example `/srv/boat` for `/srv/boat/vesselstack`) became root-only and the service user
could not run the Boat Chat venv. The installer now creates those two roots under a local `umask 022`, which
changes only directories that did not exist yet (GNU `install` already behaved this way); `tests/test-clean-install.sh`
checks that the new parent is 0755. That suite also prints `FAIL: unexpected exit at line N: <command>` when a bare
check stops it under `set -e`, instead of exiting silently. To reproduce CI locally, use an `ubuntu:26.04` container
(an `ubuntu:24.04` or Debian image has GNU coreutils and does not show uutils differences).
A `NOTICE: container vesselstack-heimdall does not belong ...` line in that suite's output comes from its fake `docker`
(every `container inspect` succeeds with an empty label), not from the host's Docker.
This changes tests only, with nothing to roll back at runtime.
The lifecycle backup test's invalid-`VESSELSTACK_BACKUP_KEEP` check counts only KEEP pruning (nothing pruned, one archive and its checksum added) and treats the orphaned-scheduled-archive cleanup as separate: it asserts that a checksum-less scheduled archive older than the newest verified one is removed. This changes tests only, with nothing to roll back at runtime.
The lifecycle backup test checks that a restarting service the configuration selects is brought back and an unselected one is not; its simulated power cut releases the lifecycle lock like a real one; the clean-install test covers the settings-format refusal (`common/env_file.py`), the unsafe-value refusal (`env_values_preflight`), and the display-token control-character refusal (a tab inside quotes, named by key, value not printed); its interactive fix cases use saved values that pass the settings format, so the fix prompt is really reached.

The service tests (`tests/test-displays-mosquitto.sh`, `test-displays-bridge.sh`, `test-mosquitto-upgrade.sh`, `test-nodered-dashboard-auth.sh`) take each component's image from `common/component_versions.py` (the release default, `--effective <id> ""`), not from the text of `templates/compose.yml`, whose image lines are `repository:${X_VERSION:-default}`; `tests/test-distribution.sh` fails if a test or script goes back to extracting an image from that file with `sed`. This changes tests only, with nothing to roll back at runtime.

`tests/test-displays-mosquitto.sh` passes a generated display password to `grep -qF -e` when it checks that `displayctl` output does not print it. `secrets.token_urlsafe` can start a password with `-`; before this fix GNU grep then read the password as options (for example `grep: warning: --unix-byte-offsets (-u) is obsolete` and `grep: invalid max count`), exited 2, and the negated check passed even if the password had leaked. This changes tests only; product behaviour is unaffected and there is nothing to roll back at runtime.

`scripts/get-vesselstack.sh` reads `vesselstackctl passphrase status` into a variable before searching it. It used to pipe the status into `grep -q` under `set -o pipefail`; when `grep` stopped at the first match the controller's next line could die of SIGPIPE, so a passphrase set seconds earlier sometimes showed as not set in the install summary (`tests/test-get-vesselstack.sh` failed intermittently on `Boat Chat: enter the crew passphrase you chose`). The suite now also checks `signin_is_set` against a controller that keeps writing after the "set" line, which fails every time on the old pipeline. Only the summary text and the passphrase offer changed; to roll back, revert `scripts/get-vesselstack.sh`. The rule now applies everywhere: no product shell script (`install.sh`, `build-package.sh`, `scripts/`) pipes into `grep -q`, `grep --quiet` or `grep --silent`; use the same flags without `q` plus `>/dev/null` so `grep` reads all of its input (a file argument or a here-string is fine). `tests/test-distribution.sh` enforces this with a static check, and `tests/test-offline-install.sh` checks that `prepare-offline-bundle.sh --verify` refuses a manifest larger than 128 KiB that lists `../escape` first.

CI runs the Python regressions with a 30 minute limit (`timeout-minutes: 30`) inside a 75 minute limit for the whole `test` job (`timeout-minutes: 75`), so a hanging test fails the job with a log instead of blocking it. The job limit was raised from 50 minutes because slow runners were repeatedly cancelled while the tests were still passing: passing runs took 39 to 47 minutes, of which the Python step took 21 to 24. No test was skipped or changed. To roll back, restore `timeout-minutes: 50` for the `test` job in `.github/workflows/ci.yml`. The other jobs keep their 20 minute limits.

CI jobs have timeouts, the checkout is pinned to a commit, and a step compares the working tree before and after the
tests so stray files fail the job. `scripts/check-public-tree.py` also flags MMSI-like numbers, coordinates and
carrier-grade NAT (Tailscale-range) addresses. Root-run Python helpers use `python3 -I` (isolated mode).

The Home Assistant starter generator tests (`tests/test_ha_setup_units.py`, `_inventory.py`, `_render.py`, `_cli.py`) run on any host; the YAML round-trip and real-Jinja checks skip themselves when PyYAML or jinja2 is not installed (use a virtual environment with both to run them, for example `pip install --require-hashes -r tests/requirements.txt`). When the `CI` environment variable is set they fail instead of skipping, and the CI workflow installs the hash-pinned `tests/requirements.txt` (PyYAML, Jinja2, MarkupSafe; regenerate with `scripts/pin-test-requirements.py`). They use synthetic Signal K documents (`tests/fixtures/signalk-self-*.json`) with no coordinates or identifiers. `tests/test-distribution.sh` also compiles `ha-setup/*.py` and checks the example dashboard is gone; `tests/test-clean-install.sh` checks that the installer copies `ha-setup/` (root-owned, 0755) and generates nothing under `homeassistant/vesselstack` (that suite needs Linux and root and was not run on the development Mac). This changes tests only, with nothing to roll back at runtime.

**Verification status.** The recent audit fixes in this README (settings grammar, installer guard rails, resume,
alerts, firewall, compose, Mosquitto, Control Panel, Boat Chat, displays and Telegram) were unit-tested on a
development machine only. The shell suites under `tests/` were not run for them. They have not been verified on a
Raspberry Pi, under systemd, or against a real InfluxDB; the new Flux queries for min, max and history in Boat Chat
in particular have never run against one. Treat the first update after installing this release as a maintenance
window and keep a verified backup.

**Known limitations (still open).** Signal K and Home Assistant first-run accounts are not seeded; the installer,
`doctor` and `vesselstackctl claim` only warn, so whoever reaches them first on a trusted network can claim them.
Display firmware has no signature check. The installer does not check a release signature itself: run
`scripts/verify-release.sh` (and `scripts/verify-release-tag.sh`) yourself, and `vesselstack-update` checks the
source signature only against keys you configure. Plain MQTT stays cleartext; TLS is opt-in. **Needs verification
on a Pi or real hardware:** the downsample version 3 Flux has not been executed on InfluxDB; display TLS firmware has
not been compiled; a real MQTT TLS handshake has not been tested; the first-run probes have not run against live
Signal K and Home Assistant.

Test clean-up only ever signals processes its own test started (never a pid read from a file under test, and never pid or process group 0 or 1, the runner or its parent)), and the restore hand-off tests wait the production 30 s for a worker to start, so a busy runner is not mistaken for a worker that never appeared; a failed wait prints the foreground output, the launcher log, the worker files and the processes.

The test-mechanics notes (directory-listing and `tar -t` assertions, `tests/test-remote.sh`, the CI profile check, scripted wizard answers and reproducing CI on a Mac) are in [Development: Developer validation](DEVELOPMENT.md#developer-validation).

## Add equipment from the dashboard

![Control Panel Equipment tab with fictional Sea Glass sample feed status, candidate readings, a name field and the Pin to Homepage button](images/control-panel-equipment.png)

*The Equipment tab, shown with fictional Sea Glass sample data (Sea Glass · Yanmar 3YM20 · Sample). Tab-by-tab detail: [Control Panel guide](CONTROL_PANEL.md#equipment).*

Open **Equipment** in the Control Panel. If you share the panel on your boat network,
you can also choose **Manage equipment** on Homepage.
Select **Find readings**. Choose a battery bank or generator-hours reading, check its source, unit and
observation time, then name it and select **Pin to Homepage**. When two feeds
report the same reading, choose the one that belongs to your equipment. A pin
shows the saved value and time until you check and pin a fresh reading in
Equipment. Pins are visible to anyone who can open your local Homepage.

If you are at home or the device is quiet, select **Save for later**. Equipment
restores the draft the next time you open it. Signal K uses its configured
read access, including the existing read token for secured servers. Equipment
checks local network or loopback addresses only, and `SIGNALK_URL` and
`HOME_ASSISTANT_URL` must be written as an IP address in its usual form (for
example `127.0.0.1` or an address of your boat network) or as `localhost`
(connected as `127.0.0.1`). A host name such as `boat.local`, a short or
numeric form (`127.1`, `2130706433`, `0x7f.0.0.1`), `localhost.` and an
IPv4-mapped IPv6 address are refused with the feed state "Use an IP address":
the tokens are sent only to the literal address, never to whatever a name
resolves to. Signal K is asked only for its battery and propulsion data and
three instrument readings (wind, depth, speed through water), never the whole
vessel, so the position and MMSI are not read; each feed read stops after 5 s
and Signal K replies are capped at 512 KiB (Home Assistant at 2 MiB). For Home
Assistant, use the configured address and token with access to voltage or
duration sensors. Loopback-only Control Panels retain their SSH tunnel access.

Choose **Replace equipment** for new hardware. The old record retains its
last observation and the replacement time. **Remove from Home** hides a
pinned reading's tile and keeps the record (it is not deleted); choosing the
same reading again pins it back. Only active records count toward the limit of
256; the oldest retired records are dropped first when the file is full. A pin
is tied to the reading it was made from, including the Signal K source label
(for example `can0.43`): if the NMEA 2000 source address behind that label
changes, the reading no longer matches and you pin it again (Replace equipment
keeps the history). Names, labels and paths may not contain control,
direction-changing or invisible characters. The Control Panel reads the feeds
before it takes its busy lock, so saving answers "VesselStack is busy" (409)
only while another operation runs. Existing telemetry stays in its
original store. VesselStack stores the local mappings, pins and draft in
`config/equipment.json` under the installation root. The normal backup includes
this file. Changing the dashboard does not enable cloud sharing. If a pin was
saved but Homepage could not refresh, retry **Pin to Homepage** or run
`sudo vesselstackctl homepage sync`. The Linux browser-update acceptance
fixture copies the panel and shared Python modules used by the installed service.

Available from 0.11.0. The installer places `common/equipment.py` next to the other shared modules, and the release
archive builder refuses to build without it. To undo the feature, revert to the pre-update backup (downgrades are refused,
see [Updating](#updating)); the saved `config/equipment.json` is not read by earlier releases. The guide below has been available since 0.11.0.

## Set up boat data

![Control Panel Boat data page with a fictional Sea Glass sample reading](images/control-panel-setup.png)

On Home, choose **Boat data**. If your Control Panel is available over the
boat network, you can also open **Set up boat data** from Homepage.
[Choose your source](CONTROL_PANEL.md#boat-data) to see its instructions.
Choosing a source does not connect it or save a new plan. If you have an
older choice in `config/owner-setup.json`, **Start again** clears it even
when the file is damaged.

Choose **Check for a reading** to see the latest supported value, source and
observation time. This check works independently of your source choice.
**Technical checks** distinguishes adapter detection, traffic, saved history
and storage space. Checking storage does not format it. Open **Optional features**
for displays, Bluetooth, scheduled backups and history. If the `.local` name
fails, use the address from `sudo vesselstackctl urls`.

## Documentation policy

Every repository change must update this README in the same pull request. CI
enforces this for pull requests. Keep commands, versions, paths, features,
limitations, verification, and rollback guidance synchronized with code. Writing rules for
user-facing text are in [Writing for VesselStack](../brand/README.md#writing-for-vesselstack).

## License and security

VesselStack is Apache-2.0 licensed. See `LICENSE` and `NOTICE`. Report security
issues according to `SECURITY.md`; never publish credentials, tokens, vessel
positions, or exploitable findings in a public issue.

### Privacy before publishing or sharing

Tracked files and release packages contain placeholders only. Runtime
configuration, vessel facts, positions, MMSIs, call signs, AIS target records,
hostnames, private network addresses, credentials, telemetry, backups, and Boat
Chat memory must remain outside the repository. Before sharing a fork or
diagnostic bundle, inspect both the current files and Git history; deleting a
value in a later commit does not remove it from earlier commits or releases.

The distribution test rejects populated identity fields and private key
material. This is a safety net, not a substitute for reviewing staged changes.

## Moved sections

Earlier versions of this README held these sections. Old links to them land here and point to the current location.

- <a id="alarm-summary-and-takeover"></a>[Alarm summary and takeover](DISPLAYS.md#alarm-summary-and-takeover)
- <a id="automatic-telemetry-refresh"></a>[Automatic telemetry refresh](BOAT_CHAT.md#automatic-telemetry-refresh)
- <a id="board-registry-schema-2"></a>[Board registry schema 2](DISPLAYS.md#board-registry-schema-2)
- <a id="boat-equipment-profiles"></a>[Boat equipment profiles](BOAT_PROFILE.md#how-boat-chat-uses-the-profile)
- <a id="building-and-flashing-on-the-pi"></a>[Building and flashing on the Pi](DISPLAYS.md#building-and-flashing-on-the-pi)
- <a id="choose-your-path"></a>[Choose your path](#where-to-go-next)
- <a id="configuration-and-validation"></a>[Configuration and validation](DISPLAYS.md#configuration-and-validation)
- <a id="current-development-improvements"></a>[Current development improvements](DEVELOPMENT.md#current-development-improvements)
- <a id="development-and-release-history"></a>[Development and release history](DEVELOPMENT.md#historical-notes)
- <a id="displays-bridge-service"></a>[Displays bridge service](DISPLAYS.md#displays-bridge-service)
- <a id="find-your-next-answer"></a>[Find your next answer](#where-to-go-next)
- <a id="firmware-generate-build-and-flash"></a>[Firmware: generate, build and flash](DISPLAYS.md#firmware-generate-build-and-flash)
- <a id="hardware-bring-up-checklist-waveshare-esp32-s3-touch-lcd-28c"></a>[Hardware bring-up checklist (Waveshare ESP32-S3-Touch-LCD-2.8C)](DISPLAYS.md#hardware-bring-up-checklist-waveshare-esp32-s3-touch-lcd-28c)
- <a id="home-assistant-items"></a>[Home Assistant items](DISPLAYS.md#home-assistant-items)
- <a id="icons"></a>[Icons](DISPLAYS.md#icons)
- <a id="managing-displays"></a>[Managing displays](DISPLAYS.md#managing-displays)
- <a id="mqtt-topics-and-freshness"></a>[MQTT topics and freshness](DISPLAYS.md#mqtt-topics-and-freshness)
- <a id="notifications"></a>[Notifications](DISPLAYS.md#notifications)
- <a id="one-command-application-updates"></a>[One-command application updates](DEVELOPMENT.md#one-command-application-updates)
- <a id="optional-host-metrics"></a>[Optional host metrics](BOAT_CHAT.md#optional-host-metrics)
- <a id="planned-limitations"></a>[Planned limitations](DISPLAYS.md#planned-limitations)
- <a id="quick-start-for-an-internet-connected-pi"></a>[Quick start for an internet-connected Pi](#quick-start-one-command-on-the-raspberry-pi)
- <a id="selective-core-component-lifecycle"></a>[Selective core component lifecycle](DEVELOPMENT.md#selective-core-component-lifecycle)
- <a id="settings-and-configuration-precedence"></a>[Settings and configuration precedence](BOAT_CHAT.md#settings-and-configuration-precedence)
- <a id="shared-configuration-contract"></a>[Shared configuration contract](DEVELOPMENT.md#shared-configuration-contract)
- <a id="shared-lifecycle-lock"></a>[Shared lifecycle lock](DEVELOPMENT.md#shared-lifecycle-lock)
- <a id="signalk-and-influxdb"></a>[SignalK and InfluxDB](#signal-k-and-influxdb)
- <a id="signalk-not-running--eacces-on-packagejson"></a>[SignalK not running / EACCES on package.json](#signal-k-not-running--eacces-on-packagejson)
- <a id="supported-boards"></a>[Supported boards](DISPLAYS.md#supported-boards)
- <a id="the-electrical-layout"></a>[The `electrical` layout](DISPLAYS.md#the-electrical-layout)
- <a id="the-status-grid-layout"></a>[The `status-grid` layout](DISPLAYS.md#the-status-grid-layout)
- <a id="the-tank-bars-and-gauge-arc-layouts"></a>[The `tank-bars` and `gauge-arc` layouts](DISPLAYS.md#the-tank-bars-and-gauge-arc-layouts)
- <a id="thresholds-and-severity-colours"></a>[Thresholds and severity colours](DISPLAYS.md#thresholds-and-severity-colours)
- <a id="touch-header-night-mode-and-dimming"></a>[Touch, header, night mode and dimming](DISPLAYS.md#touch-header-night-mode-and-dimming)
- <a id="update-from-the-control-panel-057-lab-release"></a>[Update from the Control Panel (0.5.7 lab release)](#updating)
- <a id="upgrading-to-060"></a>[Upgrading to 0.6.0](UPDATING.md#upgrading-from-06x-or-older)
- <a id="version-10-release-scope"></a>[Version 1.0 release scope](DEVELOPMENT.md#version-10-release-scope-historical)
