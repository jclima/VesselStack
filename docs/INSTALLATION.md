# End-to-end installation

This runbook takes a new Raspberry Pi from unopened hardware to a verified,
recoverable VesselStack installation. Budget a quiet half-day for the first
build; do not commission while underway.

## Quick path: one command

**Docker is installed for you.** If Docker Engine with the Compose v2 plugin is missing,
the script asks once and then follows Docker's official apt-repository instructions
(<https://docs.docker.com/engine/install/debian/>; the Ubuntu page for Ubuntu). This release is checked with real Docker Compose from 2.10.2 through the current release.:

- it checks the system first: 64-bit Raspberry Pi OS, Debian 12 (bookworm) or 13
  (trixie), or Ubuntu; **32-bit Raspberry Pi OS (armhf) is refused** (see below);
- it downloads Docker's signing key over HTTPS, checks that the file holds exactly
  one key and that its fingerprint is `9DC8 5822 9FC7 DD38 854A  E2D8 8D81 803C 0EBF CD88`,
  and stops without changing anything if it does not match;
- it installs the key as `/etc/apt/keyrings/docker.asc`, writes
  `/etc/apt/sources.list.d/docker.sources` (Docker's deb822 entry for your release and
  CPU), runs `apt-get update` and installs `docker-ce docker-ce-cli containerd.io
  docker-buildx-plugin docker-compose-plugin`; it enables and starts the `docker`
  service and verifies `docker --version`, `docker compose version` (v2 or newer) and
  `docker info` (nothing is pulled);
- if Docker is already installed but the Compose plugin is missing, only
  `docker-compose-plugin` is added from the same repository;
- if Docker and Compose v2 are already present, it does nothing to Docker;
- unofficial packages that conflict with Docker's own (`docker.io`, `docker-cli`,
  `docker-compose`, `docker-compose-v2`, `docker-doc`, `docker-buildx`,
  `podman-docker`, `containerd`, `runc`) are **never removed silently**: the script
  lists the ones that are installed (plus any dependent packages apt would remove with
  them, taken from `apt-get -s remove`) and asks; `--yes` accepts. They are removed with
  `apt-get remove` (not purge), so `/var/lib/docker` is kept. If a Docker daemon
  already holds containers or volumes, `--yes` is not enough: the script stops, and you
  must confirm interactively (back up first) or remove the packages yourself;
- an older `docker.list` (the manual steps of v0.4.0) or any other apt source that
  already points at `download.docker.com` is renamed to `*.vesselstack-saved` after
  asking, because two entries with different keys make `apt-get update` fail;
- no `docker` group change is made: the installer runs as root and VesselStack's
  service account does not need Docker access;
- `--offline` cannot install Docker; install it first while online.

If a step fails, the script prints the failing command and what it left behind;
re-running is safe. **32-bit Raspberry Pi OS:** Docker Engine v28 was the last release
for it, so VesselStack needs 64-bit Raspberry Pi OS. Re-flash the card or SSD with
"Raspberry Pi OS (64-bit)" in Raspberry Pi Imager (Pi 3, 4, 5 and Zero 2 W support it);
`dpkg --print-architecture` must say `arm64` (`uname -m` can say `aarch64` on a 32-bit
system running a 64-bit kernel).

To undo the Docker part (your containers and data stay unless you delete them):

```bash
sudo apt-get remove docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo rm -f /etc/apt/sources.list.d/docker.sources /etc/apt/keyrings/docker.asc
sudo apt-get update
# optional, deletes ALL images, containers and volumes: sudo rm -rf /var/lib/docker /var/lib/containerd
```

Once the hardware is assembled, the operating system is installed (section 3),
and `can0` works if you use NMEA 2000 (section 4), SSH into the Raspberry Pi
from your laptop (`ssh -t YOUR_USER@BOAT_COMPUTER`; `-t` lets the installer
ask its questions). Paste this one line and answer the questions in the same
terminal. Your Pi needs no screen or keyboard. The terminal installer needs no browser or tunnel; to open the Control Panel afterwards, use the [Control Panel sign-in steps](CONTROL_PANEL.md#open-the-panel).

```bash
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh | sudo bash
```

The guided installer has six steps. It checks your computer and available
resources, installs prerequisites, downloads and verifies VesselStack, asks
you to configure it, then installs and checks it. Expect about 25 questions
on a new installation. Allow 5 to 15 minutes for downloads and installation.
A slow connection can take longer.

In the terminal, press Enter for the suggested answer, `?` for help or `b`
to go back. Review your answers before you save. The review hides secrets.
The installer generates passwords and tokens. Optional vessel details stay
on the boat computer. **Display units** defaults to US customary. Both presets
use knots for speed and nautical miles for distance.

At the end, the installer prints the service addresses to use from another
computer (Grafana, Home Assistant, and Boat Chat), how to sign in, and the SSH tunnel hint for the
Control Panel (`ssh -L 8780:127.0.0.1:8780 YOUR_USER@BOAT_COMPUTER`).

When missing owner accounts are the only failed check, the installer exits
with status `0`. "Installed. One step left." means you need to create owner
accounts or approve Signal K read access. "Installed. Two steps left." means
both are pending. [Finish those steps](GETTING_STARTED.md#finish-setup) and run
`sudo vesselstackctl doctor`. This standalone check still fails for missing
accounts. Other health check failures give installer status `3` after a retry.

**Sign-in questions.** After a successful install or update the guided installer asks, when a terminal
is available and neither `--yes` nor `--defaults` is used: "Set a Control Panel passphrase now?" and
"Set a Boat Chat crew passphrase now?" (each typed twice with hidden input, up to three tries, policy
errors are shown; Enter skips), then "Pair this phone/laptop with Boat Chat now?" (default no), which
prints `vesselstackctl panel-link --for chat` with its QR code. Passphrases go to `vesselstackctl` on
standard input only; they are never in arguments, environment variables or logs. Both setup wizards require a confirmed Control Panel passphrase of at least
12 characters when you first choose boat-network access interactively. It is
optional for local access. The Boat Chat passphrase is optional. The wizards
hash passphrases with the same scrypt code and write only `CONTROL_PANEL_PASSPHRASE_HASH` / `BOAT_CHAT_PASSPHRASE_HASH`, which `install.sh`
imports into the sign-in stores and then removes from the env file (never kept in `vesselstack.env`). Each
is imported only when no passphrase is stored yet, so a re-install never overwrites one you changed later; a
note says so and points to `sudo vesselstackctl passphrase set panel|chat`.
Skipped or scripted installs can do it later: `sudo vesselstackctl passphrase set panel`,
`sudo vesselstackctl passphrase set chat`, `sudo vesselstackctl panel-link [--for chat]`.

The administration panel remains loopback-only unless explicitly changed. To
make only that panel reachable on a trusted LAN, use
`sudo vesselstackctl panel-access lan` (HTTP is unencrypted and a strict
firewall may block it); restore the default with
`sudo vesselstackctl panel-access local`. Add `--dry-run` to preview either
change. The command requires the existing root-owned config files and a
non-empty panel token, and restarts only the control-panel service.

**First sign-in.** Run the tunnel command above on your own computer, open
`http://127.0.0.1:8780`, and enter the Control Panel passphrase you chose (or use a pairing link from
`sudo vesselstackctl panel-link`). No passphrase yet? `sudo vesselstackctl passphrase set panel`. The
long token remains as a fallback for scripts. Expand **Use the long token instead** before pasting it: `sudo grep '^CONTROL_PANEL_TOKEN='
/opt/vesselstack/config/control-panel.env` (paste into **Control Panel token**, then **Unlock with token**). If you
changed the panel port in Settings, use that number. See the
[Control Panel guide](CONTROL_PANEL.md) for a tour of the tabs.

**Without questions**

This fictional example enables the CAN interface. Use it only after your bench checks.

```bash
curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh \
  | sudo bash -s -- --yes --set BOAT_NAME=Foo --set SOCKETCAN_ENABLE=true
```

`--yes` answers yes to every question and uses the defaults plus your `--set KEY=VALUE`
values (repeatable; names as in `vesselstack.example.env`; keep secrets out of `--set`, they
are generated). `--defaults` gives every question its own default and asks nothing (it does
not upgrade an installed system or remove Docker conflicts). `--config FILE` uses a ready-made
`vesselstack.env` (with `--set` overrides on top). With none of these and no terminal, the
installer stops before changing anything and lists these options. `--web-wizard` is the
browser wizard (loopback only; needs a browser on the Pi or an `ssh -L` tunnel).

The one-line command installs the current stable release. Pre-releases are for a test Pi. See [Updating](UPDATING.md#from-the-pinned-installer) to pin a version and the [changelog](../CHANGELOG.md) for release notes. The script installs the Debian
prerequisites, asks before installing Docker Engine and Compose v2 from Docker's official apt
repository (see the box above), downloads and checksum-verifies the
release, asks the configuration questions in the terminal, then runs the installer dry run, the
installation, `vesselstackctl doctor` and `vesselstackctl urls`. It shows a list of
everything it changed at the end and is safe to re-run. Sections 5 and 6 below are
the same steps done by hand ("advanced / manual").

**What this trusts.** `curl | sudo bash` runs a script from GitHub as root, so you
trust GitHub, TLS and the VesselStack release. The tarball's `.sha256` comes from
the same release: it catches corrupt or truncated downloads, not a compromised
release. Compare the sha256 the script prints with the one on the GitHub release
page, or pass `--sha256 HASH`. To read the script first (recommended for the first
install):

```bash
curl -fsSLO https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh
curl -fsSLO https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh.sha256
sha256sum -c get-vesselstack.sh.sha256
less get-vesselstack.sh
sudo bash get-vesselstack.sh
```

Useful options: `--yes` (no questions), `--defaults`, `--set KEY=VALUE`, `--config FILE`
(`--no-wizard --config FILE`), `--web-wizard` (browser wizard) with `--wizard-port N`,
`--dir DIR`, `--offline --bundle DIR --tarball FILE` (no internet; see
[DEPLOYMENT.md](DEPLOYMENT.md)), `--help`. If VesselStack is already installed the
script reports an upgrade and offers `vesselstackctl update`; it never overwrites an
installation silently, and for the version that is already installed it reports "nothing to do".
If the previous run did not finish (for example the network dropped while images were
downloading), running the same command again continues it with the saved settings: no
questions are asked again and no new backup is made. After a failed update the message names
the backup to restore. The installer finds an installation at a custom root by itself, even
under `sudo`. Rollback: `sudo vesselstackctl stop`, and see the README
restore and uninstall sections; unpacked releases stay under
`/opt/vesselstack-release/` until you remove them.

## 1. Plan and buy

Use the [bill of materials](BOM.md). Before ordering the CAN interface, verify:

1. Raspberry Pi 5 support and a current 64-bit Raspberry Pi OS driver/overlay.
2. An isolated interface is preferred (safest); a non-isolated interface such
   as the PiCAN-M works with caveats (see docs/BOM.md).
3. Mechanical compatibility with the cooler, power hardware, and enclosure.
4. The vessel connector family and the correct drop cable/T-piece.
5. Whether the interface powers the Pi; design exactly one Pi power source.
   For the PiCAN-M on a Pi 5, buy the variant without SMPS and power the Pi
   from a dedicated fused 5 V / 5 A class supply; the SMPS variant is not
   suitable for a Pi 5.

Record the power circuit, fuse, device model, overlay lines, and rollback in the
boat's electrical documentation.

For under-voltage warnings, the optional GPIO shutdown button and the hardware watchdog, see
[Unattended operation and power](REFERENCE.md#unattended-operation-and-power).

## 2. Assemble on the bench

Leave the NMEA backbone disconnected. Fit the Active Cooler, CAN interface, and
SSD according to their manufacturers. Check jumper voltage, oscillator, CAN
channel, and termination settings. The reference build uses 3.3 V logic where
selectable, the isolated NMEA channel if the interface has one (isolated is preferred;
non-isolated interfaces such as the PiCAN-M work with caveats, see docs/BOM.md), and termination
**off** for a normal drop.

Use the official Pi supply during bench setup. Do not connect marine power at
the same time.

## 3. Install the operating system

1. Open Raspberry Pi Imager. Choose your Raspberry Pi model, **Raspberry Pi OS Lite (64-bit)** and the storage card you want to erase.
2. In the customization settings, set a name for your boat computer, your username, a strong password and your timezone. Add Wi-Fi details only if you need them.
3. Enable **SSH** and choose password sign-in. You can use an SSH public key instead if you already have one.
4. Write the card, put it in the Pi and boot with Ethernet attached. Find the boat computer's address on your router. In the commands below, replace `BOAT_COMPUTER` with that address and `YOUR_USER` with your username.

Connect with `ssh -t YOUR_USER@BOAT_COMPUTER`, then update once:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

After reconnecting, the one-line installer installs the prerequisites itself
(`ca-certificates curl jq openssl python3 python3-venv rsync tar gzip`, and Docker
Engine/Compose v2 after asking) and creates the service account. For the manual
path, install them yourself, with Docker Engine/Compose from Docker's official
Debian instructions:

```bash
sudo apt install -y ca-certificates curl git jq openssl python3 python3-venv rsync
docker compose version
```

Create the dedicated account before installer preflight (the one-line installer
does this for you after confirmation):

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin boat
id boat
```

## 4. Enable the CAN interface

Follow the exact overlay and jumper instructions for the selected interface;
VesselStack intentionally does not edit boot firmware. Reboot, then verify:

```bash
ip -details link show can0
```

For the recommended PiCAN-M, add these lines to `/boot/firmware/config.txt`
(the vendor guide uses `/boot/config.txt`, the pre-Bookworm location):

```ini
dtparam=spi=on
dtoverlay=mcp2515-can0,oscillator=16000000,interrupt=25
```

Add `enable_uart=1` and `dtparam=i2c_arm=on` only if you use its NMEA 0183
port or Qwiic connector. For NMEA 0183 on a Pi 5, check `ls -l /dev/serial0`
rather than assuming `ttyS0`.

If `can0` is absent, stop here. Inspect `dmesg`, `/boot/firmware/config.txt`, the
overlay name, oscillator frequency, SPI assignment, and HAT vendor guide. Do
not enable `SOCKETCAN_ENABLE` until this succeeds.

## 5. Download and run the wizard (advanced / manual)

Skip sections 5 and 6 if you used the one-line installer.

```bash
git clone https://github.com/jclima/VesselStack.git
cd VesselStack
git checkout v0.12.0                    # the pinned release example
python3 vesselstack-wizard.py --cli     # questions in the terminal, works over plain SSH
# python3 vesselstack-wizard.py         # the browser wizard (below)
```

`--cli` asks in the terminal and writes `vesselstack.env` (mode 600); `--defaults` and
`--set KEY=VALUE` skip the questions. For the browser wizard, on the Pi itself open the address the wizard prints (`http://127.0.0.1:8088/#token=...`; the token after `#` is required). For a headless Pi, keep the
wizard loopback-only and tunnel it from your workstation:

```bash
ssh -L 8088:127.0.0.1:8088 YOUR_USER@BOAT_COMPUTER
```

Then open the same printed address (with its `#token=...`) locally. The setup wizard checks your boat computer,
walks four steps (**Your boat**, **Where your data comes from**, **Who can open it**, **Review**)
and writes `vesselstack.env` with mode 600. **Advanced** contains storage, service account,
adapter, plugin, firewall and optional passphrase settings. The last page shows the
commands to run next; if the wizard has already stopped by itself, that is expected, and
otherwise stop it with Ctrl-C.

![Optional browser wizard showing the boat questions](images/wizard-preflight.png)

*The wizard checks the host for information, then asks for the boat and data sources.*

![Optional browser wizard showing step 2 Data choices](images/wizard-nmea.png)

*Step 2 shows your data source choices. Adapter settings are under Advanced on step 3, Access.*

![Optional browser wizard review page with the install commands](images/wizard-done.png)

*After saving, the page lists `sudo ./install.sh --config FILE --dry-run`, then `--start`, then
`sudo vesselstackctl doctor`. Nothing is installed yet.*

On a narrow screen, each command starts at the left edge. An indented line continues the
same command. Copy the block into a text editor to check that it contains three lines.

These images show the browser wizard (`--web-wizard`). The terminal questions are the default path, and wording may differ.

The browser draft survives a refresh. Passphrases are never restored into a draft. If a required
access value is missing, the wizard returns you to **Who can open it**. Choosing **Devices on your
boat network** for Control Panel access requires a confirmed passphrase of at least 12 characters.
The browser warns that this passphrase travels over plain HTTP, so use it only on a trusted boat
network. **This computer only** keeps the SSH tunnel as the recommended default.

When you rerun the interactive terminal wizard with `--base FILE`, existing network access is kept and you
are not asked for another Control Panel passphrase. Non-interactive commands keep their existing
behavior and do not change access settings unless you set them explicitly.

## 6. Preflight, install, and start

Review the generated file without sharing it publicly:

```bash
sudo ./install.sh --config vesselstack.env --dry-run
sudo ./install.sh --config vesselstack.env
sudo ./install.sh --config vesselstack.env --start
sudo vesselstackctl doctor
sudo vesselstackctl urls
```

If InfluxDB fails during `--start`, the installer still starts everything that
does not need it, then exits with an error. Check `sudo vesselstackctl logs
containers` and run the same command again.

The dry run must pass before installation. If Docker access is denied, follow
the Docker post-install guidance or run the documented commands with `sudo`.

**Verify the release first, before running the commands above.** The `.sha256` file only proves the download is intact. If the release
carries `vesselstack-X.tar.gz.sig`, check it before installing with `scripts/verify-release.sh
vesselstack-X.tar.gz`, using the script and `.github/allowed_signers` from a trusted clone: exit 0 means
valid, 2 no signature (the checksum then proves integrity only), 1 failed (do not install), 64 usage
error. See [SECURITY.md](../SECURITY.md).

**Claim the owner accounts now.** Signal K (Docker mode) and Home Assistant give the owner account to
whoever opens them first. After `install.sh --start` the installer checks, read-only, whether either still
has no owner and prints a WARNING with the address to open; for native Signal K it prints a reminder only.
It also warns "Signal K has no security enabled: anyone on the network can change settings" when that is
the case. The check never creates accounts and never fails the install; at worst it adds about 60 s
(`VESSELSTACK_FIRSTRUN_ATTEMPTS` and `VESSELSTACK_FIRSTRUN_DELAY` tune it). Until both are claimed,
`doctor` reports FAIL and "attention required". Run:

```bash
sudo vesselstackctl claim            # who has an owner, and the address to open for the rest
sudo vesselstackctl claim --wait     # re-check every 10 s, up to 600 s by default
```

On a first installation run from a terminal, the installer's last question
waits for these accounts when the services are reachable from the network.
Create them, then press Enter to check again, or type `continue` to finish
without them. No answer within five minutes also finishes, with a warning.
Updates, restores, unattended runs and the Control Panel are never held; they
print the warning. Native Signal K cannot be checked, so it gets a reminder.

Open the printed address (a loopback service is shown as `http://BOAT_COMPUTER:PORT`) from a trusted
device and create the accounts. `claim` exits 0 when everything is claimed or there is nothing to check,
1 when something is unclaimed or Signal K security is off, 2 when the state is unknown.

Once Signal K has an owner its anonymous reads are off, so VesselStack's readers need a read token. The
installer has already asked Signal K for one: open Signal K **Security > Access Requests** within one hour
and approve **VesselStack read access** as **Read Only**, expiration **NEVER**. Check with
`sudo vesselstackctl signalk-token status` (0 = readable); if the request expired, run
`sudo vesselstackctl signalk-token request`. See
[Signal K read token](REFERENCE.md#signal-k-read-token).

### What the installer checks before it changes anything

- **Settings file grammar.** The installer reads the settings file with a strict parser
  (`common/env_file.py`) and does not run it as shell code. A line that breaks the grammar stops
  the install with one message per line, in the form `line N: KEY: E_CODE: hint` (the value is never
  printed), followed by `The settings file was not read. Nothing was changed.` Check a file yourself with
  `python3 -I common/env_file.py check vesselstack.env`; it exits 0 when the file is fine. The installed copy
  is never `source`d either: `vesselstack-update`, `vesselstackctl`, `vesselstack-firewall`,
  `scripts/configure-hardware.sh`, `scripts/install-signalk-native.sh` and the other helpers read it through
  the same strict loader (`scripts/lib/env-load.sh` and `common/env_file.py`, installed in
  `/usr/local/libexec/vesselstack/`). Keep it writable by root only and limited to plain assignments.
- **Release verification reminder.** Preflight prints a one-line reminder to check the release with
  `scripts/verify-release.sh` or `scripts/verify-release-tag.sh`; it does not verify anything itself.
- **Docker Engine version.** The installer warns, and continues, when Docker Engine is older than 28:
  older engines let devices on the same network segment reach ports published on `127.0.0.1`.
- **Service account.** `VESSELSTACK_USER` must exist and must not be root (uid 0). The installer warns when the
  account is in the `sudo` or `docker` group, because `docker` group membership is root-equivalent; a dedicated
  account without those groups is safer.
- **Paths.** `VESSELSTACK_ROOT` and `VESSELSTACK_DATA` must be absolute, must not end with a slash or contain a
  `..` component, and may contain only letters, numbers, dot, underscore, hyphen and slash.
- **Data folder.** `VESSELSTACK_DATA` is refused when it is `/`, `/var/lib`, `/srv`, `/opt`, `/usr`, `/etc`, `/var`,
  `/mnt`, `/media`, `/tmp`, `/boot` or `/dev`, because the installer takes over the folder's ownership and
  permissions. An existing non-empty folder is refused unless it already holds `influxdb`, `grafana`, `signalk` or
  `boat-chat`. Use a dedicated folder. The defaults are `/opt/vesselstack` (application), `/opt/vesselstack-data`
  (data) and `/media/vesselstack-backup/backups` (backups).
- **Resume unit.** The installer installs and enables `vesselstack-resume.service` but never starts it. At boot it
  runs `vesselstackctl resume --boot`, and only while `/var/lib/vesselstack/resume-pending` exists. Check with
  `systemctl is-enabled vesselstack-resume.service`; opt out with `sudo systemctl disable vesselstack-resume.service`
  (the next install or update enables it again).

## 7. Connect and commission NMEA 2000

Power down the Pi and the NMEA backbone. Connect one drop cable to a T-piece on
the existing backbone. Confirm the backbone already has two end terminators and
the new interface's terminator is off. Restore backbone and Pi power, then:

```bash
ip -statistics link show can0
sudo vesselstackctl status
```

In Signal K, add an NMEA 2000/SocketCAN connection using `can0`. Confirm RX
packets increase and expected navigation values appear. A rising error or
dropped counter is a wiring, bitrate, termination, power, or interface problem;
disconnect the new drop and correct it before proceeding.

## 8. Configure integrations and acceptance tests

Follow the root README for Home Assistant, Signal K, AIS and Boat Chat; Grafana and Homepage are below.
Before relying on the system:

- Reboot and confirm `sudo vesselstackctl doctor` passes.
- Turn off upstream internet and confirm local dashboards remain available.
- Simulate only safe sensor conditions and verify alarms on every intended
  device. Never create a real flooding, over-temperature, or low-voltage event.
- Run and verify a backup to separate media:

```bash
sudo vesselstackctl backup
sudo vesselstackctl verify-backup /path/to/archive.tar.gz
```

- To run backups on a schedule (off by default), see [Scheduled backups](REFERENCE.md#scheduled-backups).
- Record the Pi hostname/IP, fuse location, power isolation point, CAN adapter,
  connector, installed version, backup location, and recovery owner.

### Grafana

Open `http://HOST:43000`. Retrieve the generated initial password locally:

```bash
sudo grep '^GRAFANA_ADMIN_PASSWORD=' \
  /opt/vesselstack/config/vesselstack.env
```

The installer provisions `VesselStack InfluxDB`, `VesselStack Prometheus`, the
**VesselStack / VesselStack System Health** starter dashboard and the
**VesselStack / VesselStack Boat Overview** dashboard. The Boat Overview reads
the raw bucket (`INFLUXDB_RAW_BUCKET`, validated as 1 to 64 letters, digits,
dots, hyphens or underscores because the name is written into its Flux queries)
and shows batteries, tank levels, engine readings and hours, navigation
and weather. The installer applies [your Grafana units](REFERENCE.md#grafana).
The configured message for a missing reading is "Nothing on your boat reports this yet."
Boat Overview deliberately has no position or map panel. Use these as the operational
baseline, then add vessel dashboards for the Signal K paths available on the
boat. Provisioned dashboards are editable in Grafana; keep
reusable versions in the repository so reinstallations remain reproducible.

### Homepage (the front door)

Open `http://HOST` (port 80) or `http://BOATNAME.local`. [Homepage](https://gethomepage.dev) groups links by task.
Choose **Ask your boat** for Boat Chat or **See charts and history** for Grafana.
By default, **Manage VesselStack** shows SSH instructions. If you share the
Control Panel, it links directly and you also see **Manage equipment** and
**Set up boat data**. **Manage displays** also needs `DISPLAYS_ENABLE=true`.
InfluxDB and Prometheus links appear only when the services are enabled and
available beyond the boat computer. With `SIGNALK_MODE=existing` and a `SIGNALK_URL` on another
computer, the Signal K tile links to that server (scheme, host and port only; no status dot). Links use
`$(hostname).local` and follow the address you opened the page with. The Boat Chat and Control Panel tiles
are plain links: each opens its own sign-in screen (passphrase or pairing link; see the [Control Panel guide](CONTROL_PANEL.md#sign-in) and
[Boat Chat setup](BOAT_CHAT.md#sign-in-with-a-crew-passphrase)); the home page itself holds no sign-in and no secrets.

The default Homepage uses VesselStack’s navy and teal palette, the bundled logo, your boat name,
three tiles per row on wide screens, and a 24-hour clock. In **Control Panel → Settings → Homepage**,
choose the light or dark palette, the boat name or VesselStack heading, the number of tiles per row,
and a 24-hour, 12-hour, or hidden clock. Choose **Save and apply**, then reload Homepage.

For a manual configuration, the equivalent keys in `config/vesselstack.env` are `HOMEPAGE_THEME`
(`dark` or `light`), `HOMEPAGE_COLUMNS` (`compact`, `standard`, or `wide`),
`HOMEPAGE_HEADING` (`boat` or `brand`), and `HOMEPAGE_CLOCK` (`24h`, `12h`, or `hidden`).
Run `sudo vesselstackctl homepage sync` after changing them manually. Restore the defaults by choosing
dark, three tiles, the boat name, and the 24-hour clock in Settings.

Tiles update automatically: `vesselstackctl homepage sync` runs at every start, on component
add/remove, `lan` and `panel-access` changes, display enable and install/update. The rendered files in
`config/homepage/` are overwritten each time and contain no passwords or tokens. Add your own tiles
and bookmarks in `config/homepage-custom/services.yaml` and `bookmarks.yaml` (created once, never
overwritten; an invalid file is skipped with a warning). The page accepts only the host names and
addresses in `HOMEPAGE_ALLOWED_HOSTS` (managed; add more with `HOMEPAGE_ALLOWED_HOSTS_EXTRA`). The
list is also refreshed at every boot by `vesselstack-homepage-refresh.service`
(`sudo vesselstackctl homepage refresh`, which recreates the container only if the list changed), so
IP access keeps working after a new DHCP lease; `BOATNAME.local` always works. IPv4 addresses only:
IPv6 is not added.

The `config/homepage*` folders are made world-readable (`0755`, files `0644`) so the container's
service user can read them; they hold no secrets. The container runs with all capabilities dropped
except `CHOWN`, `SETUID` and `SETGID`.

## Reaching VesselStack from other devices

The wizard asks "Who should be able to reach the dashboards?": `local` (only this Pi; use an
SSH tunnel), `dashboards` (recommended: Grafana, the Homepage front door and Boat Chat on your boat network;
InfluxDB, Prometheus and MQTT stay on the Pi) or `all` (also MQTT, InfluxDB and Prometheus,
which has no login). Unattended: `--set LAN_ACCESS=dashboards`. Change it later with
`sudo vesselstackctl lan [local|dashboards|all] [--dry-run]` (`all` needs `--yes`). The
LAN presets leave the Control Panel setting unchanged; it remains loopback by default unless
you explicitly use `vesselstackctl panel-access lan`. `local` also limits Home Assistant (8123) to the
Pi through a delimited `http:` block the installer manages in its `configuration.yaml` (it never
touches an `http:` section you wrote yourself and prints the manual step instead). Signal K (3000)
has no bind-address setting, so no preset restricts it; with `VESSELSTACK_FIREWALL_ENABLE=true` both the
default and the strict firewall mode drop it on the untrusted interface
(see [Network access and security](NETWORK.md)).

If `VESSELSTACK_FIREWALL_ENABLE=true` and the Pi is on your network over the untrusted
interface (default `wlan0`), other devices are blocked from Grafana, the data services, Signal K,
Home Assistant, Boat Chat and the Control Panel whatever the preset says; `vesselstackctl lan` warns and refuses (override:
`--allow-firewall-conflict`). Test from a laptop on the same network:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://BOAT_COMPUTER:43000/login   # 200 = Grafana reachable
```

See [Network access and security](NETWORK.md) for the full table.

## Troubleshooting: Boat Chat "not ready" (memory index empty)

`vesselstackctl doctor` prints `FAIL Boat Chat memory index is empty` (or `/health`
shows `readiness.layers.memory` with `chunks: 0`) on installs older than 0.4.3,
which never built the index, or when the build failed. Fix it with
`sudo vesselstackctl reindex` (it runs as the service user), then `sudo vesselstackctl
doctor`. 0.4.3 and later build the index during installation, on upgrade and on
`vesselstackctl start`. Details: [Boat Chat setup](BOAT_CHAT.md), "Memory index".

## Managed Signal K and VesselTwin preload

Managed Docker/native Signal K installs preload VesselTwin for Signal K when `SIGNALK_VESSELTWIN_PRELOAD=true` and the optional package is reachable. Preloading, enabling, pairing and reading permissions are separate steps. If the package is unavailable, your local installation continues and retries on a later online run. Existing plugins are preserved. Native Signal K remains unsupported offline. Integrity or unsafe-archive failures stop the installation. Set `SIGNALK_VESSELTWIN_PRELOAD=false` to skip future preloads; this does not remove an installed plugin.

See the [connection guide](VESSELTWIN.md) for setup, verification and removal, and the [changelog](../CHANGELOG.md) for release history. Update an installed plugin through the Signal K Appstore.

## Troubleshooting: Signal K not running / EACCES on package.json

Prometheus metrics live in `DATA_DIR/prometheus` (owned by uid/gid 65534, created by the
installer, included in backups) and are kept for `PROMETHEUS_RETENTION` (default `30d`).
Releases before 0.4.4 used an anonymous Docker volume that is left untouched on upgrade;
the old history stays there until `docker volume prune`. See the [Prometheus data
and retention](REFERENCE.md#prometheus-data-and-retention) section.

With `SIGNALK_MODE=docker`, if the `vesselstack-signalk` container keeps restarting
and `sudo docker logs vesselstack-signalk` shows
`EACCES: permission denied, open '/home/node/.signalk/package.json'`, the data
directory `DATA_DIR/signalk` is owned by root instead of uid/gid 1000 (the `node`
user in the Signal K image). Release 0.4.3 and later create and repair it on every
installer run (an empty or `root:root` directory only; a populated directory with symlinks,
hard links, special files or another owner is left untouched with instructions), and
`sudo vesselstackctl doctor` reports it. Start with the read-only doctor output
and inspect the exact configured Signal K data directory and ownership. Resolve
the indicated cause, then rerun the supported installer repair. Do not
blanket-chown the Signal K tree or restart the container while ownership and
symlink state are still unknown.

## Rollback and recovery

Before NMEA commissioning, rollback is simply: power down, disconnect the new
drop at its T-piece, and restore backbone power. For software rollback, stop the
stack with `sudo vesselstackctl stop`; preserve `/opt/vesselstack-data` and the
latest verified backup. See the README's backup and uninstall sections and [Updating and offline install](UPDATING.md)
before changing or removing persistent data.

### Uninstall

`sudo vesselstackctl uninstall` continues with a warning when the stack cannot be stopped (for example
when Docker was already removed). It removes `/etc/vesselstack/update.env`, the watchdog drop-in
(`system.conf.d/60-vesselstack-watchdog.conf`; the watchdog stays armed until the next reboot), the
journald drop-in (`journald.conf.d/60-vesselstack.conf`; the journal cap stays until journald restarts)
and the settings loader `/usr/local/libexec/vesselstack/env-load.sh` and `env_file.py`.
`uninstall --purge-data --yes` (default paths only; other paths are refused) also removes `/opt/vesselstack` (including the installer copy and its
marker), the data folder and `/var/lib/vesselstack`, but refuses, changing nothing, when
`/opt/vesselstack`, `/opt/vesselstack-data` or `/var/lib/vesselstack` is a symlink or a mount point.
Uninstall keeps Docker images and any `*.pre-restore-*` or `*.failed-restore-*` folders, and lists
them so you can remove them yourself.
