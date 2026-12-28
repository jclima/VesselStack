# Getting started

Start here to set up VesselStack on an existing Raspberry Pi or a new build.
Installation is done in a terminal, with about nine commands for setup and checks. The installer asks you questions along the way.

On Windows, open **Terminal** or **PowerShell** from Start. On macOS, open **Terminal** from **Applications > Utilities**. Run the SSH commands there to connect to your boat computer.

For a complete hardware-to-commissioning run, use
[INSTALLATION.md](INSTALLATION.md).

## Before you begin

- A Raspberry Pi 4 or 5 running 64-bit Raspberry Pi OS (4 GB RAM minimum,
  8 GB recommended), or a supported Debian/Ubuntu host. On Raspberry Pi the
  installer expects `arm64`; a supported non-Pi host uses its native supported
  architecture. 32-bit Raspberry Pi OS is refused.
- A stable network connection for the first online install, preferably
  Ethernet, and a laptop or desktop with an SSH client.
- Storage with room for the operating system, containers, history, backups, and
  updates. An SSD is strongly preferred for time-series data.
- If using NMEA 2000, a compatible SocketCAN interface (isolated is preferred, safest; a
  non-isolated one such as the PiCAN-M works with caveats, see
  [BOM.md](BOM.md)), a powered and terminated backbone, and the vendor's Pi overlay configured before
  enabling CAN. VesselStack does not edit boot firmware or turn hardware on.
- A quiet commissioning window. Do not install or validate while underway, and
  do not use VesselStack as your only alarm or navigation system.

## Prepare a new Pi

For hardware choices, start with the [BOM](BOM.md). If your Pi already runs a supported 64-bit operating system, skip to the install below.

1. Open Raspberry Pi Imager. Choose your Raspberry Pi model, **Raspberry Pi OS Lite (64-bit)** and the storage card you want to erase.
2. In the customization settings, set a name for your boat computer, your username, a strong password and your timezone. Add Wi-Fi details only if you need them.
3. Enable **SSH** and choose password sign-in. You can use an SSH public key instead if you already have one.
4. Write the card, put it in the Pi and boot with Ethernet attached. Find the boat computer's address on your router. In the commands below, replace `BOAT_COMPUTER` with that address and `YOUR_USER` with your username.

## First boot: online install

On an internet-connected Pi, the normal path is one SSH session and one guided
installer. Replace `BOAT_COMPUTER` with your boat computer's address and `YOUR_USER` with your username. `-t` gives the session a terminal so the installer can ask questions:

```bash
ssh -t YOUR_USER@BOAT_COMPUTER
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh | sudo bash
```

The one-line command installs the current stable release. Pre-releases are for a test Pi. See [Updating](UPDATING.md#from-the-pinned-installer) to pin a version, and the [changelog](../CHANGELOG.md) for release notes. For a test Pi and an offline boat, follow [Deployment](DEPLOYMENT.md).

The guided installer has six steps. Expect about 25 setup questions on a new
installation. Allow 5 to 15 minutes for downloads and installation, longer on
a slow connection. If interrupted, run the same command again to continue.

The script checks the host first. It asks before installing missing Debian
packages or Docker Engine and Compose v2 from Docker's official apt repository
(this release is checked with Compose 2.10.2 through the current release),
then downloads and checksum-verifies VesselStack, asks configuration questions,
and shows a review before starting. It needs `sudo` because it changes system
packages, services, and protected directories. Re-running an existing install
offers the supported update flow; it does not silently overwrite it.

The terminal wizard explains defaults and keeps secrets out of the review. Boat
name, units, timezone, Signal K, CAN, firewall, retention, network reachability,
and the optional Boat Chat provider are configured there. Boat Chat defaults to
a local provider. A remote provider is optional and may require internet and
provider credentials.

### The optional browser wizard

`--web-wizard` (or `python3 vesselstack-wizard.py` on its own) opens the shorter browser wizard on loopback only. It prints a per-run address of the form
`http://127.0.0.1:PORT/#token=...`; open that exact address on the Pi, or from your laptop
through `ssh -L PORT:127.0.0.1:PORT YOUR_USER@BOAT_COMPUTER`. It has four steps:
**Your boat**, **Where your data comes from**, **Who can open it** and **Review**. Use
**Advanced** for storage, service account, adapters, plugins, firewall and optional passphrase
settings. **Back** keeps what you entered, and **Continue** stays blocked until the page has its
address token. The draft survives a browser refresh. Passphrases are never restored into a draft.
If a required access value is missing, the wizard returns you to **Who can open it**.

![Setup wizard showing the boat and data questions](images/wizard-preflight.png)

The screenshot above predates the choice lists: boat type and time zone now appear as lists instead of text boxes.

On **Your boat**, enter the name, then choose your boat type, time zone and display units from the lists. Choose **Other…** in a list to type your own value. Read **Check this Pi**. Under **Advanced** on **Who can open it**, the NMEA 2000 adapter and the connection to block are also lists of what the wizard found on your boat computer. If it found none, you type the name instead.
**Where your data comes from** covers Signal K, NMEA 2000 and a USB AIS receiver. **Who can open it** covers dashboard access and Control Panel access. The review includes
the exact choices and keeps secrets hidden:

![Setup wizard showing Signal K and NMEA 2000 choices](images/wizard-nmea.png)

Saving writes a private file with mode `600`. The installer generates credentials later.

![Setup wizard review page with the next commands](images/wizard-done.png)

Choose **Save configuration**. With `--web-wizard`, return to the installer in your
terminal. If you started the wizard on its own, follow the [manual installation
commands](INSTALLATION.md#6-preflight-install-and-start). The wizard can stop after saving.

## Finish setup

Keep **This computer only** for the Control Panel. If you choose **Devices on
your boat network** during interactive setup, enter and confirm a passphrase of
at least 12 characters. Plain HTTP sends it unencrypted. Use this option only
on a network you trust.

When missing owner accounts are the only failed check, the installer exits
with status `0`. "Installed. One step left." means you still need to create
accounts or approve Signal K access. "Installed. Two steps left." means you
need to do both. Follow the steps the installer prints.

The installer's last question on a fresh install waits for the Home Assistant
and Signal K accounts. Create them and press Enter, or type `continue` to do it
later.

On a fresh install `sudo vesselstackctl doctor` reports "attention required" until Signal K and Home Assistant have owner
accounts: whoever opens them first becomes the owner. Run `sudo vesselstackctl claim`, open the printed
addresses from a trusted device and create both accounts before the boat joins a shared network. See
[Installation](INSTALLATION.md#6-preflight-install-and-start).

After you claim Signal K, approve VesselStack's access request: in Signal K open **Security > Access
Requests**, approve **VesselStack read access** with **Read Only** and expiration **NEVER** (within one
hour). Without it Boat Chat, the displays and the alerts cannot read Signal K. `sudo vesselstackctl
signalk-token status` exits 0 when reading works; `sudo vesselstackctl signalk-token request` asks again.
See [Signal K read token](REFERENCE.md#signal-k-read-token).

Optional, once Home Assistant is running and you have created its owner account: `sudo vesselstackctl ha-setup plan`
shows the Signal K sensors and dashboard it can generate for your boat (nothing is written), and `sudo vesselstackctl
ha-setup apply` creates them. It is never run for you. See [Starter sensors and dashboard](REFERENCE.md#starter-sensors-and-dashboard-ha-setup).

The Control Panel **Equipment** tab lets you pin a battery or generator-hours reading to the Homepage. See [Equipment](CONTROL_PANEL.md#equipment). Check your data next with [See your first genuine reading](#see-your-first-genuine-reading).

## How to access it

At the end, the installer prints the LAN addresses for Grafana, Home Assistant,
and Boat Chat. Open those addresses from a computer on the same trusted boat
network. Near the end it asks whether to set a Control Panel passphrase and a Boat Chat
crew passphrase (typed twice, hidden; just Enter skips) and whether to pair this phone or
laptop with a link and QR code. With `--yes` or `--defaults` it asks nothing and prints the commands
to do it later. The long access tokens still exist for scripts; keep them private and never
commit `config/*.env`.

When you rerun the interactive terminal wizard with `--base FILE`, existing network access is kept and you
are not asked for another Control Panel passphrase. Non-interactive commands keep their existing
behavior and do not change access settings unless you set them explicitly.

## First sign-in to the Control Panel

The Control Panel is administration-only and binds to loopback by default. Reach it through an
SSH tunnel from your own computer:

```bash
ssh -L 8780:127.0.0.1:8780 YOUR_USER@BOAT_COMPUTER
```

Then open `http://127.0.0.1:8780` and sign in with the passphrase you chose during installation
(tick **Remember this device (30 days)** to skip it for 30 days). If you skipped it:

```bash
sudo vesselstackctl passphrase set panel   # choose a passphrase
sudo vesselstackctl panel-link             # or print a one-time link and QR code for a phone or laptop
```

The long token still works for scripts and as a fallback: run `sudo grep '^CONTROL_PANEL_TOKEN='
/opt/vesselstack/config/control-panel.env`, expand **Use the long token instead**, and paste it into
the token box. If you changed the panel
port in Settings, use that number. Do not expose port 8780 directly to the internet.

![Control Panel unlock screen](images/control-panel-login.png)

A first look at each tab is in the [Control Panel guide](CONTROL_PANEL.md). Exact ports, LAN presets, firewall behavior, token storage, and
rollback are documented in [Network access and security](NETWORK.md) and the
[Control Panel guide](CONTROL_PANEL.md).

The SSH tunnel is the recommended default. Direct panel access from the boat network is an
opt-in choice: for a deliberate trusted-LAN setup, preview and apply only the panel listener:
`sudo vesselstackctl panel-access lan --dry-run`, then
`sudo vesselstackctl panel-access lan`. This is unencrypted HTTP on all
interfaces; with `VESSELSTACK_FIREWALL_ENABLE=true` the firewall still drops the panel port on
the untrusted interface (default mode always; strict mode unless the port is in
`VESSELSTACK_FIREWALL_ALLOW_TCP`). Roll back with
`sudo vesselstackctl panel-access local`. The command prints the token retrieval
command but never prints the token itself.

## See your first genuine reading

Open the [Control Panel](#first-sign-in-to-the-control-panel). Check **Latest boat reading**
on **Home**. Choose **Boat data**, then **Check for a reading**. Compare the
value, units, source and observation time with your instrument. This is the
first proof that a source is live. The units follow your **Display units**
choice (`BOAT_UNITS`). A completed installation alone is not a reading.

If the result is empty and you have no instruments connected, that is expected: installing VesselStack does not create boat readings. Choose **Data source** under **How does your boat data arrive?** and follow its setup steps, then check again. See [Boat data](CONTROL_PANEL.md#boat-data) for the supported sources.

The setup flow distinguishes a first device from an additional phone. Use the
first device's passphrase or the boat computer's one-time setup link. From a
device that is already signed in, choose **Add a phone** to make a short-lived
pairing code. Keep the long Control Panel token under **Recover with the long
token** for local recovery; do not share it as a phone pairing method.

The browser wizard's **Custom network access** preset preserves the existing
dashboard and local Control Panel settings. Choose **This computer only** to
keep both the dashboards and panel local, or choose **Secure phone access** to
explicitly enable the HTTPS gateway and certificate-verified boat Wi-Fi access.
These access choices do not enable NMEA 2000. Keep the technical controls under
**Advanced** unless you have checked the adapter, network and certificate
requirements.

## Lab Pi versus boat Pi

Use an internet-connected home-lab Pi to stage and soak a release, test backup
and restore, and rehearse an update. A boat Pi can run without internet after
you carry in the release tarball, checksum, and matching offline bundle. Docker
and required Debian packages must be installed while the Pi is still online;
the offline installer cannot fetch them. Before leaving the lab, verify that
the matching offline bundle contains every required Python dependency and
container image.

Follow [DEPLOYMENT.md](DEPLOYMENT.md) for the pinned release workflow, offline
bundle verification, dock-side update, and rollback. Internet is not required
for the local Signal K/history/dashboard stack once its images and packages
are present. It may still be required by an explicitly selected remote Boat
Chat provider or another separately configured integration.

For a fresh offline managed Docker install, the default
`SIGNALK_VESSELTWIN_PRELOAD=true` reuses a valid existing plugin. If the plugin is absent the installer warns and continues without it, and
retries on the next online install or update; set
`SIGNALK_VESSELTWIN_PRELOAD=false` in the carried configuration to avoid the
warning. See the [changelog](../CHANGELOG.md) for earlier release behavior. Enabling,
pairing, and readings remain separate owner choices. Native Signal K is
unsupported offline. If `DISPLAYS_ENABLE=true`, provision the displays bridge
virtual environment on that Pi while it is online, or set
`DISPLAYS_ENABLE=false`. See the
[offline deployment path](DEPLOYMENT.md#simple-path-one-command) for the bundle
and verification details.

## After install: optional features

These are off by default. Turn on only what you need. Each link goes to the technical reference section with the
setting and the command.

- Telegram alerts: [Alerts](REFERENCE.md#alerts).
- Remote access with Tailscale: [Remote access with Tailscale](REFERENCE.md#remote-access-with-tailscale).
- Node-RED: [Node-RED (optional)](REFERENCE.md#node-red-optional).
- Marine essentials (NMEA 0183, KIP, Freeboard-SK, anchor alarm, logbook): [Marine essentials (optional)](REFERENCE.md#marine-essentials-optional).
- Scheduled backups: [Scheduled backups](REFERENCE.md#scheduled-backups).

The hardware watchdog is the exception: on a Raspberry Pi that has `/dev/watchdog` it is armed by
default (`VESSELSTACK_WATCHDOG=auto`), and an install or update turns it on without asking. Set
`VESSELSTACK_WATCHDOG="false"` to opt out. See
[Unattended operation and power](REFERENCE.md#unattended-operation-and-power).

## Keep data private

VesselStack is local-first but not automatically isolated from every network:
choose LAN access deliberately, use the firewall guidance, protect SSH, and
keep generated tokens per host. Do not copy lab secrets to the boat. Do not
publish vessel positions, MMSIs, call signs, device identifiers, telemetry
databases, backups, logs, or environment files.

[VesselTwin for Signal K](VESSELTWIN.md) is optional. Preloading the plugin does not enable it, pair your account or authorize readings. Read the connection guide before you turn it on.

## If something goes wrong

Run the same command again to continue.

Start with the read-only checks in [Troubleshooting](REFERENCE.md#troubleshooting):
`sudo vesselstackctl status`, `sudo vesselstackctl doctor`, and `sudo vesselstackctl urls`,
then inspect the relevant service logs. Stop before changing CAN or boot settings if `can0` is
missing. For release failures, use the deployment backup and rollback path;
do not delete `/opt/vesselstack-data` while investigating.

For deeper manual setup, every variable, port, service, security note, and
rollback command remains in the [full README reference](REFERENCE.md#4-configure-the-vessel) and
[Network access and security](NETWORK.md).
