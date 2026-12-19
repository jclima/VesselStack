![VesselStack banner](brand/github-banner.png)

# VesselStack

**See what's happening on your boat from one place.**

VesselStack brings instrument readings, dashboards and automation together on a Raspberry Pi you control. You can check your boat from a phone on the local network, even when internet access drops.

VesselStack is open source and modular. It runs on hardware you own and keeps your readings on board by default. You get independent components instead of one sealed box.

VesselStack is not a chartplotter.

## Why VesselStack

| What you gain on board | How it works |
| --- | --- |
| **Open source.** You can use VesselStack without a subscription, check how it handles your readings and change the code to suit your boat. | VesselStack uses the [Apache License 2.0](LICENSE). There is no software license fee. |
| **Yours.** You own the hardware and control your readings. You can check battery voltage on your boat network without internet, even beyond cellular coverage. | Your Pi can save readings locally in InfluxDB. They stay on board unless you set up a service that sends them elsewhere. |
| **Modular.** VesselStack is built from independent components. Each has one job, such as collecting boat data, saving history, showing dashboards, running automations, passing messages or checking system health. You can start, stop or restart each one separately and turn off the ones you do not need. A problem in one need not stop the others. You can stop or restart Grafana to fix a dashboard while InfluxDB keeps recording. | Docker Compose runs each of these components in its own container, a package that holds one program and the software it needs. Each release pins the container images to specific versions. You can update one component without rebuilding the rest. |
| **Tested together, updated independently.** You decide when to update. We recommend waiting for the next VesselStack release. Each release pins the component versions tested together. | Updating a single component is experimental. Read the [limits and recovery steps](docs/UPDATING.md#update-one-component-experimental) before choosing **Update version…**. You choose a newer version yourself. VesselStack pauses the whole system for a verified backup, then updates only the running container you selected. |
| **Open standards.** Keep using compatible instruments. Bring readings from different sources together on a dashboard you can change. | A boat data server (Signal K) can read your instrument network (NMEA 2000) through a [compatible adapter](docs/BOM.md#nmea-interface). You can edit the [Grafana dashboards](docs/INSTALLATION.md#grafana). |
| **Recoverable.** If an update fails, you can recover your previous settings and history. | [Restoring a verified backup](docs/UPDATING.md#rollback) rolls back the whole installation. You lose readings and changes made since that backup. |

### VesselStack compared with typical proprietary monitoring systems

With VesselStack, you set up and look after your own boat computer. If you want someone else to handle that work, a preconfigured system may suit you better.

| What matters | VesselStack | Typical proprietary system |
| --- | --- | --- |
| Source code | You can read and change it | Usually closed |
| Hardware and setup | You supply and configure the computer | Often ready to install, with no computer setup |
| Where readings live | On board by default | Often copied to the vendor's cloud |
| Without internet | Local dashboards and history still work | Local functions vary. Remote views need a connection. |
| Subscription | None for VesselStack. Optional services may cost extra. | Often required for remote monitoring |
| Adding or changing parts | Add compatible sources or disable individual components | Usually limited to supported accessories and integrations |
| Updates | Each release specifies exact versions. You decide when to install it. | The vendor usually supplies updates and may install them automatically |
| Support and warranty | You troubleshoot. The software comes without a warranty. | Often includes vendor support and a hardware warranty |
| Certification | No certification for navigation or safety | Hardware may be certified for specific uses. Check which ones. |
| Cellular access | You supply your own connection if needed | Often built in for remote monitoring |

### What runs on your boat computer

| Component | What it does | Setup |
| --- | --- | --- |
| Homepage | Links to your onboard tools | Included |
| Home Assistant | Automates tasks using sensor readings | Included |
| InfluxDB | Saves readings over time | Included |
| Grafana | Charts your boat's history | Included |
| Mosquitto | Passes messages between devices | Included. Uses a shared messaging protocol (MQTT) |
| Prometheus | Tracks how services are running | Included |
| Signal K | Collects and shares instrument readings | [Use an existing server or install one](docs/REFERENCE.md#signal-k-and-influxdb) |
| AIS-catcher | Receives nearby vessels' radio reports | Off by default. Enable with `AIS_ENABLE=true` |
| Node-RED | Builds automations with visual steps | Off by default. Enable with `NODERED_ENABLE=true` |
| Node exporter | Reports computer resource use | Off by default. Enable with `NODE_EXPORTER_ENABLE=true` |

These are the [ten components you can run in containers](docs/REFERENCE.md#what-vesselstack-installs). Boat Chat and the Control Panel run directly on the Pi. If you already run Signal K, [set up history separately](docs/REFERENCE.md#signal-k-and-influxdb).

### Check automatic recovery

Run `sudo vesselstackctl doctor` to check the hardware watchdog. Some Raspberry Pi systems already manage it. When the kernel reports an active watchdog, VesselStack 0.15.0 can show the current timeout even if the system reports a maximum of zero. Leave a working watchdog in place. See [watchdog settings and rollback](docs/REFERENCE.md#unattended-operation-and-power) before changing anything.

### Manage apps in the Control Panel

Choose **Apps → Installed** to check an app or **App Store** to see what you can add. The [Apps guide](docs/APPS.md) covers setup, private access, backups and recovery. Apps is included starting with 0.15.0.

**Operational impact**. Browsing works offline and leaves your settings alone. Changing Node-RED makes a verified backup and pauses managed services. Uptime Kuma and Dockge are off by default and require Docker Engine 28 or later. Install Uptime Kuma from Apps. Install Dockge from **App Store → Advanced → Dockge → Details → Install** after secure app access and a panel passphrase are ready; the guided flow requires explicit whole-computer access consent, then hands off to Dockge's native first administrator setup. Use a unique Dockge password. Custom projects need separate backups.

**Verify**. Open **Apps → Installed** or run `sudo vesselstackctl apps list --json`. Check that the apps you use still respond.

**Open apps on boat Wi-Fi**. Choose **Secure app access** during setup, or open **Apps → Set up secure app access** or **Settings → Secure app access** on an existing installation, set a Control Panel passphrase and choose **Prepare secure access**. The preview lasts 30 minutes and creates a QR setup link; it does not activate the gateway or accept passwords over HTTP. Verify the CA fingerprint out of band on the boat computer with `sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout -sha256 -fingerprint`, then return to the HTTPS Settings link and enable it. Activation applies saved settings and restarts services, so use the secure panel for future access. Open **Apps → Installed → Open** without an SSH tunnel after the boat computer returns. The panel and managed web apps work locally without internet. Each app keeps its own sign-in. Dockge installation is guided from **App Store → Advanced** and its administrator password must be separate from the panel passphrase. If an app session expires, its page links back to the Control Panel so you can open it again safely.

To test without touching an installed gateway, run `python3 -B -m unittest tests.test_secure_access tests.test_secure_access_api` in the source checkout. The tests use disposable settings and simulated network checks. Run `bash tests/test-secure-app-gateway.sh` to verify the unprivileged gateway service and its startup checks. Use the [offline migration checklist](docs/CONTROL_PANEL_TESTING.md#qualify-secure-access-on-an-existing-installation) for full lab and phone testing.

The panel uses local Linux network queries (`AF_NETLINK`) to find private addresses and check for conflicts. A direct connection to managed Signal K on TCP 3000 blocks both preparation and activation. Check powered-off instruments separately. External Signal K servers are unchanged.

Guided activation can need internet for missing components. For an offline switch, provision the matching verified bundle at `/var/lib/vesselstack/offline-bundle` as described in the [existing installation guide](docs/CONTROL_PANEL.md#enable-secure-app-access-from-an-existing-installation). If activation fails, VesselStack attempts to restore the earlier settings, including Boat Chat’s network address. If recovery also fails, a root-only settings file remains for manual recovery.

When setup finishes, keep the QR code and certificate fingerprint handy. Use them to connect another phone on the boat’s Wi-Fi. The installer also shows the secure Control Panel address to bookmark.

This opt-in setting makes managed dashboard ports local and adds ports 9442 for setup and 9443 for HTTPS on one private address. The gateway runs as the dedicated unprivileged `vesselstack-gateway` service user with no home directory or login shell, and reports readiness to systemd only after its HTTPS check reaches the secure panel. It blocks direct network access to Home Assistant TCP port 8123. For managed Signal K, it also blocks direct network access to TCP port 3000; active clients may disconnect and idle clients can fail when they reconnect, while existing external Signal K servers are unaffected. The host and VesselStack container network can still connect. Docker Engine 28 or later is required. For offline boats, prepare an offline bundle with `--with-gateway` (and `--with-apps` for optional apps), and preinstall `avahi-daemon`, `avahi-utils` and `nftables`. Read the [certificate, offline installation and rollback guide](docs/APPS.md#secure-app-access) before enabling it. Verify with Wi-Fi connected and internet disconnected. To remove the gateway, set `SECURE_APP_ACCESS=false`, rerun installation and remove the trusted certificate from your devices.

**Rollback**. Disable a new app to retain its data. For Dockge, run `sudo vesselstackctl apps dockge disable`. Review and re-enable add-ons after restoring a backup.

**Check secure access**. Run `sudo vesselstackctl doctor`. It checks that the gateway is running, verifies the panel certificate and checks the network rules for Home Assistant and managed Signal K. The gateway and certificate-renewal units wait until boot restore ordering is complete, so they cannot race a restore swap. It skips these checks when secure access is off. From a phone on the boat’s Wi-Fi, open the bookmarked panel and confirm you can open your apps. If you see a certificate warning, stop and recheck the fingerprint.

### Installing away from the internet

For a new boat computer, [prepare the offline bundle](docs/UPDATING.md#offline-install-no-internet-on-the-boat) before leaving coverage. Include `--with-gateway` for secure access and `--with-apps` for Dockge and Uptime Kuma. Loading the bundle checks that Docker can use each image, even on a new Pi. The installer can recognize an unnamed image by the exact ID recorded for that platform in the release.

If a check fails, stop and use a bundle for the same release and processor. Keep the original card or verified backup until the new setup works. Never rename a different image to get past the check. If Docker 29 retains only an untagged manifest index after loading, the resolver accepts it only when its immutable ID and descriptor digest equal the trusted release index, its OCI or Docker index media type and platform match, and it has no tags or repository digests. If Homepage uses an offline image ID, rerun the same installer online with your saved settings before updating Homepage separately.

### Existing Signal K in the Control Panel

If you use an existing Signal K server, the Control Panel shows it as an external, read-only component. It shows **Connected** after checking the configured local IP or `localhost` at `/signalk`. It shows **Not verified** when it cannot confirm the server, including when it is unreachable or needs authentication. The check sends no credentials and does not prove that instrument data is available. Inactive managed alternatives stay hidden, except for a managed service that is still running and needs attention. To verify, open **Home → Systems** and check the status and **Configure**. For software rollback, follow the [update and rollback guide](docs/UPDATING.md#rollback).

## Backup & recovery

In 0.16.0, open **Control Panel → Backups** to check the drive, see saved copies and choose **Back up now**. [Set up backups and recover your boat computer](docs/CONTROL_PANEL.md#backup--recovery). These controls require an updated installation. The published 0.15.0 panel keeps its original settings under **Settings → Storage & history**.

**Operational impact**. Automatic backups are off by default. Choose a mounted external drive, a daily or Sunday schedule, a local time (`VESSELSTACK_BACKUP_TIME`, default `03:30`) and 1–365 automatic copies to keep (default 2). Manual and update copies are kept separately. Save and apply the plan when services can restart. Backups pause dashboards and logging for several minutes. Allow up to 15 minutes after the selected time for the backup to start. Keep independent instruments and alarms available.

**Verify**. Check the next run and verify a saved copy. Download the ZIP to a trusted device and keep it private. It includes passwords and boat data. Unzip it before using the archive and checksum on another computer.

**Rollback**. To stop future runs, select **Off**, save and apply. To recover data, verify the desired copy and follow **Restore**. This replaces newer settings, credentials and readings. Only copies recorded by this installation support browser recovery. For older copies or a replacement computer, follow the [manual recovery guide](docs/UPDATING.md#rollback).

Recovery continues while the Control Panel restarts. Reconnect and open **Backups** to see the result. The recovery service (`run-vesselstack-panel-recovery.service`) stays active while the restore stops other VesselStack services.

The restore also reinstates the archived `/usr/local/sbin/vesselstackctl` automatically when that controller was included in the verified backup. The owner-installed `vesselstack-lab-cpu-limit.service` remains running throughout recovery, so its cooling limit does not depend on a manual repair.

If Homepage refresh was running before recovery, VesselStack checks it after restoring your data. If you see **Homepage needs attention**, check the service in Maintenance. You don’t need to repeat the restore.

## Current release

### 0.16.0

In **Control Panel → Backups**, choose when to back up and how many automatic
copies to keep. The default is 2, with 1–365 allowed. On a phone, **Back up
now** fills the available width. Each copy shows where it is saved. Expand
**Storage options** to change the destination. Manual and update copies are
kept separately. Upgrades preserve your schedule. New installations leave it
off. A verified restore reinstates the archived controller automatically and
keeps the configured cooling limit in place during recovery.

VesselStack 0.16.0 is the current release. The lab upgrade and mobile review
passed. Physical-phone setup, recovery from an independently stored drive,
fresh-media installation, and live instrument readings remain important
follow-up checks. Keep independent instruments available during maintenance.

[VesselStack 0.16.0](https://github.com/jclima/VesselStack/releases/tag/v0.16.0) adds the owner-friendly Backup & Recovery view and mobile improvements. Read the [release notes](CHANGELOG.md#0160---2026-12-18) and [upgrade guide](docs/UPDATING.md#upgrading-to-0160) before updating. [GitHub Latest](https://github.com/jclima/VesselStack/releases/latest) tracks the current release.

The installed 0.15.0 lab build upgraded to 0.16.0 and, after the retention revision was reapplied, recovered all seven running containers and 14 active VesselStack units. Scheduled backups stayed off. See [validation](VALIDATION.md#0160-release-validation).

In **Home → Systems**, Alerts shows **Disabled** when
`ALERTS_ENABLE` is off (the default) and **Stopped** when alerts are on but the
timer is inactive. The Control Panel still warns if the timer runs while alerts
are off. Configure boat alerts in **Settings → Boat Chat** independently of the
Telegram chat bot (`TELEGRAM_ENABLE`).

**Unreleased after 0.16.0.** The **Settings → AI provider** section
keeps the primary and fallback choices together. **Local (offline)** keeps
answer generation on the boat. Hosted providers may charge fees and send the
allowed context off the boat. Keys are write-only. Saving never calls a
provider. **Save and apply** can pause or restart affected services. Use the
HTTPS Control Panel or the local loopback Boat Chat page to edit provider
credentials. Vercel always uses `https://ai-gateway.vercel.sh/v1`. An old
`BOAT_CHAT_BASE_URL` override is
ignored. For an OpenAI-compatible service, use an HTTPS base address ending in
the provider path such as `/v1`. Enter the exact model ID and a new key when
changing destinations. HTTP is limited to an exact loopback local service.
Verify with a known non-sensitive question. Roll back by selecting Local or
restoring the previous provider settings.

## What you can do

- **Check the latest reading.** Open **Home** in the Control Panel. Choose **Boat data** to connect a source or check for a reading.
- **Spot changes over time.** Open **Boat Overview** in Grafana to review recorded battery voltage or tank levels.
- **Check a Boat Chat answer.** On board, Boat Chat shows the readings it used and when they were taken. It tells you if a time is missing or no readings were used. [Telegram answers](boat-chat/README.md#telegram-bot) are less detailed and off by default. Enable them with `TELEGRAM_ENABLE=true`.
- **Check the safety limits.** Boat Chat's **About** dialog keeps the VesselStack safety statement word for word, even when the page title uses your boat name.
- **Look after your boat computer.** Back up your settings, install updates and preview instrument displays in the Control Panel.

## What it looks like

The examples below use fictional data. Labels in older releases may differ.

![Control Panel Home](docs/images/control-panel-home.png)

The browser setup wizard takes you through three questions and a review. You can refresh the tab without losing your answers. Enter passphrases again after a refresh. On a phone, the [installation commands](docs/INSTALLATION.md) indent wrapped lines so you can see where each command starts.

When the wizard runs on a boat computer, it checks `http://127.0.0.1:3000/signalk` for a genuine Signal K `endpoints.v1` discovery document. On a fresh setup, a verified server is offered and preselected as **Use your existing Signal K server**, but you can edit the choice. Saved answers and explicit choices always win. The check is bounded and sends no credentials. For an existing server, enter its base address, such as `http://127.0.0.1:3000`, without a trailing `/signalk/v1/api` path. The installer also normalizes a trailing slash or the root `/signalk` discovery suffix to the base URL it stores. To use a server on another computer, select the existing-server option and enter its reachable address manually. Discovery never changes a saved configuration or an explicit choice, and unattended installs skip discovery.

Installer errors for this check omit the configured URL.

In Boat Chat, open **Sources and reading times** to check an answer against your instruments.

<p>
  <img src="docs/images/wizard-resume.png" width="320" alt="VesselStack setup wizard">
  <img src="docs/images/boat-chat-phone-dark.png" width="320" alt="Boat Chat on a phone">
</p>

[See the instrument display editor and preview](docs/images/control-panel-display-preview.png)

## Quick start

1. [Choose your hardware](docs/BOM.md). Start with a Raspberry Pi 4 or 5 running 64-bit Raspberry Pi OS, or a supported Debian computer.
2. Follow the [getting started guide](docs/GETTING_STARTED.md) at the dock. Install VesselStack and [create your owner accounts](docs/GETTING_STARTED.md#finish-setup) before joining a shared network.
3. Open the Control Panel and [check your first reading](docs/GETTING_STARTED.md#see-your-first-reading). Compare the value, units and time with your instrument.

The Control Panel and terminal wizard accept length and beam in decimal feet by default, or metres when you choose Metric. The `BOAT_LOA_M` and `BOAT_BEAM_M` settings in env files and `--set` always use metres. To verify, switch units and back in Settings. Your saved dimensions stay the same.

Boat Chat converts known Home Assistant readings to your preferred units, honours explicit units in history questions and compares port and starboard readings in the same unit. Conversion is presentation-only: source values and labels remain unchanged in stored readings.

**Pair a phone.** Use the Control Panel or `sudo vesselstackctl panel-link` to create [pairing links](docs/CONTROL_PANEL.md#pair-a-phone-link-or-qr-code) for the Control Panel or Boat Chat. If your Pi uses the Linux service manager systemd 256 or later, use `sudo vesselstackctl panel-link --for chat` on releases affected by the Boat Chat pairing issue fixed in 0.14.0.

**Use a custom network name.** By default, both apps reject addresses found only through a name lookup. Add the custom name to `CONTROL_PANEL_ALLOWED_HOSTS` or `BOAT_CHAT_ALLOWED_HOSTS` in the matching settings file. This does not add the name to pairing links. The [0.14.0 notes](CHANGELOG.md#0140---2026-12-16) cover startup, `/etc/hosts` and how buttons fit on small screens.

## VesselStack and VesselTwin

VesselStack shows what is happening on your boat now. VesselTwin keeps your boat's long-term record. VesselTwin for Signal K sends the readings you choose from one to the other. Each works alone, and VesselStack never needs a VesselTwin account.

**Know your boat.**

Sending is off by default. A managed Signal K installation can preload the plugin when available. Pairing alone sends no readings. Follow the [optional connection guide](docs/VESSELTWIN.md) to turn on **Send readings to VesselTwin** and choose what to share. Update an existing plugin through the Signal K Appstore.

## Documentation

Run `tests/test-distribution.sh` and `tests/test-lifecycle.sh` in an isolated
Linux environment. The lifecycle test checks that a failed backup leaves no
partial archive or checksum. `tests/test_ctl_lowfixes.py` checks which receipts
are removed when older automatic backups are pruned.

[Get started](docs/GETTING_STARTED.md) · [Browse the docs](docs/README.md)

| I want to… | Guide |
| --- | --- |
| Choose hardware and install VesselStack | [Hardware](docs/BOM.md) · [Installation](docs/INSTALLATION.md) |
| Connect instruments and set up dashboards | [Control Panel](docs/CONTROL_PANEL.md) · [Instrument displays](docs/DISPLAYS.md) |
| Use Boat Chat and Home Assistant | [Boat Chat](docs/BOAT_CHAT.md) · [Home Assistant setup](docs/REFERENCE.md#home-assistant) |
| Update, back up, or recover an installation | [Updates and rollback](docs/UPDATING.md) · [Deployment](docs/DEPLOYMENT.md) |
| Understand network access and remote connections | [Network guidance](docs/NETWORK.md) |
| Look up commands, settings, or troubleshooting | [Technical reference](docs/REFERENCE.md) · [Documentation index](docs/README.md) |
| Write documentation, or use the VesselStack name, icon or colours | [Brand, family tokens and writing rules](brand/README.md) |

Read the [changelog](CHANGELOG.md) and [validation notes](VALIDATION.md).

## Maintainer delivery helper

The release helper keeps build, verification and deployment gates in one place.
Install its two discoverable skills in your Codex skills directory when needed:

```bash
mkdir -p ~/.codex/skills
cp -R skills/vesselstack-build skills/vesselstack-deploy ~/.codex/skills/
```

Run it from a full Git checkout with `git`, Python 3 and the GitHub CLI
available; run `gh auth status` first. If an older checkout lacks
`scripts/deliver.py`, use `git worktree list` to locate the intended trusted
checkout. Preserve its work in progress and do not silently copy files or
change its branch. From a clean checkout, build the tracked `HEAD` package and pinned
installer with:

```bash
./scripts/deliver.py build
```

Verify a tag and its GitHub assets, including a CI draft, against the local
signed tag and `origin/main` with:

```bash
./scripts/deliver.py verify vX.Y.Z
```

Verification checks both SHA-256 files and compares the archive contents and
pinned installer with the signed tag. CI creates a draft release only; do not
promote it until the release checks in [Development](docs/DEVELOPMENT.md) pass.

Preview delivery to an existing older Pi without connecting to it:

```bash
./scripts/deliver.py deploy vX.Y.Z HOST
```

Only an explicit `--apply` uses strict, non-interactive SSH and `sudo -n` on an
existing older Pi. Use a pre-trusted SSH key and host alias, and remember that
`sudo -n` grants the helper root privileges on that host. The helper makes a
verified backup, pauses VesselStack services while files and containers are
updated, then checks the installed version and `vesselstackctl doctor --wait 180`.

```bash
./scripts/deliver.py deploy vX.Y.Z PI_ALIAS --apply
```

The helper performs the update and doctor check; do not repeat them manually.
Drafts and pre-releases are refused for deployment. If an update fails, stop and follow the named-backup recovery in
[Updates and rollback](docs/UPDATING.md); use [Getting started](docs/GETTING_STARTED.md)
for a fresh install. These commands do not imply permission to publish or take
live action.

## License and security

[Apache License 2.0](LICENSE) · [Security policy](SECURITY.md) · [Contributing](CONTRIBUTING.md)

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.
