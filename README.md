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

### When a port is already in use

Before an install or update, VesselStack checks the TCP ports its services need. The Control Panel also checks when you apply settings or add an app. A running service from this installation can keep its own port.

- If another app uses a configurable port, choose **Use port 8101** (for example) to save the suggested port, then retry. VesselStack checks again before saving. Update bookmarks, clients and any custom firewall rules that refer to the old port. To undo the change, restore the old port in **Settings** once it is free and choose **Save and apply**.
- If you already run AIS-catcher or Node-RED separately, choose **Review settings** to turn off VesselStack’s copy. At a terminal, set `AIS_ENABLE=false` or `NODERED_ENABLE=false` in the settings file. For an existing Signal K server, select **existing** (`SIGNALK_MODE=existing`) and check its URL.
- For another copy of a core app, choose **Review Apps** to check which copy to keep. If VesselStack cannot identify the listener or suggest a safe change, run `sudo ss -ltnp` on the boat computer to see what is listening.

Duplicate alerts are grouped by service. AIS-catcher can report both its web and data listeners, but one duplicate alert is enough. Both listeners do not need to be occupied.

The same review options appear when an update fails these checks. Opening a review leaves settings and services untouched. Save any changes you choose, then retry the update.

The interactive choice requires a Control Panel that includes this feature. On a fresh install or when upgrading from an older panel, the installer reports the affected setting and a suggested value when available. Port checks do not reserve sockets. [How port checks work](docs/CONTROL_PANEL.md#port-conflicts)

### Check automatic recovery

Run `sudo vesselstackctl doctor` to check the hardware watchdog. Some Raspberry Pi systems already manage it. When the kernel reports an active watchdog, VesselStack 0.15.0 can show the current timeout even if the system reports a maximum of zero. Leave a working watchdog in place. See [watchdog settings and rollback](docs/REFERENCE.md#unattended-operation-and-power) before changing anything.

### See what’s running on the boat computer

Open **Control Panel → Containers** to see running and stopped containers, including Dockge itself. Choose a name for uptime, processor and memory use, image version and recent diagnostic events where available. [How to read the list](docs/CONTROL_PANEL.md#containers) explains why Dockge shows some projects as unmanaged.

**Operational impact.** Looking works offline and leaves services running. Stopping or restarting a service can interrupt readings and automations. Make changes dockside.

**Verify.** Refresh the list and check the affected app. **Rollback.** Start a stopped service again. For an image change, follow the [backup and recovery guide](docs/UPDATING.md).

### Manage apps in the Control Panel

Choose **Apps → Installed** to check an app or **App Store** to see what you can add. The [Apps guide](docs/APPS.md) covers setup, private access, backups and recovery. Apps is included starting with 0.15.0.

On wide screens the Control Panel uses a grouped sidebar. On a phone, Home,
Equipment, Ask and More stay in the bottom bar. Boat data, Displays and Add a
phone are grouped under More → Boat; Apps, Containers, Settings, Backups, Updates and Repair
are under More → System. Ask opens Boat Chat. See the [Control Panel guide](docs/CONTROL_PANEL.md)
for Settings, verification and rollback.

Repair leads with the non-destructive Check setup; service restarts and
reinstallation are under Advanced repair. Display setup gives a validated CLI
handoff for the supported board and a printable display name of up to 32
characters, safely quotes shell metacharacters, and never collects Wi-Fi
secrets. To verify the panel layout, run `node tests/test_control_panel_ui.cjs`,
`node tests/test_control_panel_layout.cjs` and `node tests/test_owner_setup_integrations.cjs`.
Rollback is the normal source checkout restore or a verified pre-update backup;
see [Updates and rollback](docs/UPDATING.md#rollback). No update or repair is
run by browsing these sections.

Settings topics are grouped by task: Your boat, Connections and Advanced. The
grouping changes only the layout; saved values, field focus and Settings
automation remain unchanged. Updates has one privacy note: GitHub is contacted
only when you press **Check for updates**.

**Operational impact**. Browsing works offline and leaves your settings alone. Changing Node-RED makes a verified backup and pauses managed services. Uptime Kuma and Dockge are off by default and require Docker Engine 28 or later. Install Uptime Kuma from Apps. Install Dockge from **App Store → Advanced → Dockge → Details → Install** after secure app access and a panel passphrase are ready; the guided flow requires explicit whole-computer access consent, then hands off to Dockge's native first administrator setup. Use a unique Dockge password. Custom projects need separate backups.

**Verify**. Open **Apps → Installed** or run `sudo vesselstackctl apps list --json`. Check that the apps you use still respond.

### Pinned instrument readings

Home shows the featured boat reading and each active Equipment pin. A pin is
updated only when its source reports the exact binding it was created from.
Each card keeps the source, unit and observation time visible. A stale,
disconnected or failed source is shown as last known or unavailable, never as
live data. A failed owner-setup refresh keeps cached pins visible as last known,
does not collect another history sample, and still applies the 10-minute expiry.
Signing in again clears the cached pins, trends and baselines before a new
check. Use the primary **History** navigation item for readings collected while
the panel is open; open **More → Equipment** to manage pins and sources.
Grafana remains available for retained history. Boat Chat
prompts contain the instrument name only, not raw readings.

**Open apps on boat Wi-Fi**. Choose **Secure app access** during setup, or open **Apps → Set up secure app access** or **Settings → Secure app access** on an existing installation, set a Control Panel passphrase (12 or more characters; this switches to strict sign-in) and choose **Prepare secure access**. The preview lasts 30 minutes and creates a QR setup link; it does not activate the gateway or accept passwords over HTTP. Verify the CA fingerprint out of band on the boat computer with `sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout -sha256 -fingerprint`, then return to the HTTPS Settings link and enable it. Activation applies saved settings and restarts services, so use the secure panel for future access. Open **Apps → Installed → Open** without an SSH tunnel after the boat computer returns. The panel and managed web apps work locally without internet. Each app keeps its own sign-in. Dockge installation is guided from **App Store → Advanced** and its administrator password must be separate from the panel passphrase. If an app session expires, its page links back to the Control Panel so you can open it again safely.

To test without touching an installed gateway, run `python3 -B -m unittest tests.test_secure_access tests.test_secure_access_api` in the source checkout. The tests use disposable settings and simulated network checks. Run `bash tests/test-secure-app-gateway.sh` to verify the unprivileged gateway service and its startup checks. Use the [offline migration checklist](docs/CONTROL_PANEL_TESTING.md#qualify-secure-access-on-an-existing-installation) for full lab and phone testing.

The panel uses local Linux network queries (`AF_NETLINK`) to find private addresses and check for conflicts. A direct connection to managed Signal K on TCP 3000 blocks both preparation and activation. Check powered-off instruments separately. External Signal K servers are unchanged.

Guided activation can need internet for missing components. For an offline switch, provision the matching verified bundle at `/var/lib/vesselstack/offline-bundle` as described in the [existing installation guide](docs/CONTROL_PANEL.md#enable-secure-app-access-from-an-existing-installation). If activation fails, VesselStack attempts to restore the earlier settings, including Boat Chat’s network address. If recovery also fails, a root-only settings file remains for manual recovery.

When setup finishes, keep the QR code and certificate fingerprint handy. Use them to connect another phone on the boat’s Wi-Fi. The installer also shows the secure Control Panel address to bookmark.

This opt-in setting makes managed dashboard ports local and adds ports 9442 for setup and 9443 for HTTPS on one private address. The gateway runs as the dedicated unprivileged `vesselstack-gateway` service user with no home directory or login shell, and reports readiness to systemd only after its HTTPS check reaches the secure panel. It blocks direct network access to Home Assistant TCP port 8123. For managed Signal K, it also blocks direct network access to TCP port 3000; active clients may disconnect and idle clients can fail when they reconnect, while existing external Signal K servers are unaffected. The host and VesselStack container network can still connect. Docker Engine 28 or later is required. For offline boats, prepare an offline bundle with `--with-gateway` (and `--with-apps` for optional apps), and preinstall `avahi-daemon`, `avahi-utils` and `nftables`. Read the [certificate, offline installation and rollback guide](docs/APPS.md#secure-app-access) before enabling it. Verify with Wi-Fi connected and internet disconnected. To remove the gateway, set `SECURE_APP_ACCESS=false`, rerun installation and remove the trusted certificate from your devices.

**Rollback**. Disable a new app to retain its data. For Dockge, run `sudo vesselstackctl apps dockge disable`. Review and re-enable add-ons after restoring a backup.

**Check secure access**. Run `sudo vesselstackctl doctor`. It checks that the gateway is running, verifies the panel certificate and checks the network rules for Home Assistant and managed Signal K. The gateway and certificate-renewal units wait until boot restore ordering is complete, so they cannot race a restore swap. It skips these checks when secure access is off. From a phone on the boat’s Wi-Fi, open the bookmarked panel and confirm you can open your apps. If you see a certificate warning, stop and recheck the fingerprint.

### Ask your boat

From a current Home check, choose **Ask** to open Boat Chat with an
allowlisted topic such as wind, depth or generator. The question stays
editable and is sent only after you press **Ask**. If Boat Chat is unavailable,
the panel takes you to **Apps → Installed** instead. No typed question, reading
or raw status text is sent by the Control Panel.

### Optional inline Home Assistant Boat Chat

Version 0.22.1 includes an optional Home Assistant custom component. It adds a
sidebar **Boat Chat** panel that opens the existing Boat Chat service. It is off
by default and does not change normal Boat Chat retention, approvals or data
sharing rules. See the [inline Home Assistant Boat Chat guide](docs/BOAT_CHAT.md#inline-home-assistant-boat-chat)
for safe copy, configuration, access-code and rollback steps.
In easy mode the panel accepts the boat code or crew passphrase once, stores only
an ordinary browser device token and works over unencrypted HTTP. **Sign out**
revokes that token. Anyone with Home Assistant access, including remote access,
who knows the code can ask Boat Chat. The panel has not been tried on an installed
Home Assistant, a Pi or a phone. If Boat Chat is offline when you sign out,
revoke the `Home Assistant:` device later in Boat Chat or with
`sudo vesselstackctl devices revoke ID chat`. Strict boats keep HTTPS or loopback
behavior. The updater does not refresh the panel; copy the matching folder manually.
The release check `tests/test-ha-chat-integration.sh` runs against the pinned
Home Assistant image in an isolated Docker network. It waits for Home Assistant
to report `RUNNING`, then polls the authenticated WebSocket panel list with
bounded, timed requests before checking the panel asset and proxy. The lifecycle
test keeps three history probes and checks the bounded warning when Home
Assistant does not answer; its one-second timeout allows for integer clock ticks.

### Installing away from the internet

The same phone dock clearance applies in an embedded Home Assistant view and on a short viewport.
The phone dock reserves space for the composer and keeps **More** above the dock. Press **More** again or `Escape` to close it. **Verify:** at 480 px wide, open and close **More**, then confirm focus returns to the **More** button.

For a new boat computer, [prepare the offline bundle](docs/UPDATING.md#offline-install-no-internet-on-the-boat) before leaving coverage. Include `--with-gateway` for secure access and `--with-apps` for Dockge and Uptime Kuma. Loading the bundle checks that Docker can use each image, even on a new Pi. The installer can recognize an unnamed image by the exact ID recorded for that platform in the release.

If a check fails, stop and use a bundle for the same release and processor. Keep the original card or verified backup until the new setup works. Never rename a different image to get past the check. If Docker 29 retains only an untagged manifest index after loading, the resolver accepts it only when its immutable ID and descriptor digest equal the trusted release index, its OCI or Docker index media type and platform match, and it has no tags or repository digests. If Homepage uses an offline image ID, rerun the same installer online with your saved settings before updating Homepage separately.

### Existing Signal K in the Control Panel

If you use an existing Signal K server, the Control Panel shows it as an external, read-only component. It shows **Connected** after checking the configured local IP or `localhost` at `/signalk`. It shows **Not verified** when it cannot confirm the server, including when it is unreachable or needs authentication. The check sends no credentials and does not prove that instrument data is available. Inactive managed alternatives stay hidden, except for a managed service that is still running and needs attention. To verify, open **Apps → Installed**, find it under **Other services** and check the status and **Configure**. For software rollback, follow the [update and rollback guide](docs/UPDATING.md#rollback).

## Backup & recovery

Open **Control Panel → Backups** to check the drive, see saved copies and choose **Back up now**. [Set up backups and recover your boat computer](docs/CONTROL_PANEL.md#backup--recovery). These controls require an updated installation. The published 0.15.0 panel keeps its original settings under **Settings → Storage & history**.

**Operational impact**. Automatic backups are off by default. Choose a mounted external drive, a daily or Sunday schedule, a local time (`VESSELSTACK_BACKUP_TIME`, default `03:30`) and how many backups of each kind to keep (1–365, default 2). After a new verified backup, older scheduled, manual or before-update copies of that kind made by this computer are [permanently deleted](docs/REFERENCE.md#backup-retention). Remove other copies by hand. Over a connection that may not delete saved copies, **Back up now** deletes nothing and you cannot lower the number. Save and apply the plan when services can restart. Backups pause dashboards and logging for several minutes. Allow up to 15 minutes after the selected time for the backup to start. Keep independent instruments and alarms available.

**Verify**. Check the next run and verify a saved copy. Download the ZIP to a trusted device and keep it private. It includes passwords and boat data. Unzip it before using the archive and checksum on another computer.

**Rollback**. To stop future runs, select **Off**, save and apply. To recover data, verify the desired copy and follow **Restore**. This replaces newer settings, credentials and readings. Only copies recorded by this installation support browser recovery. For older copies or a replacement computer, follow the [manual recovery guide](docs/UPDATING.md#rollback).

Recovery continues while the Control Panel restarts. Reconnect and open **Backups** to see the result. The recovery service (`run-vesselstack-panel-recovery.service`) stays active while the restore stops other VesselStack services.

The restore also reinstates the archived `/usr/local/sbin/vesselstackctl` automatically when that controller was included in the verified backup. The owner-installed `vesselstack-lab-cpu-limit.service` remains running throughout recovery, so its cooling limit does not depend on a manual repair.

If Homepage refresh was running before recovery, VesselStack checks it after restoring your data. If you see **Homepage needs attention**, check the service under **Apps**. You don’t need to repeat the restore.

## Current release

### 0.22.1

A privacy fix for Boat Chat. **Update if you use an online AI service, or a model
on another computer.** 0.22.0 and earlier could send an accented boat name, a
position in some formats, IP or MAC addresses and `*.ts.net` names, **also with
Boat lookups off**. Assume all earlier releases are affected. Data already sent
cannot be recalled. The [release notes](CHANGELOG.md#0221---2026-12-31) say what was found
in which releases, and the [upgrade guide](docs/UPDATING.md#upgrading-to-0221)
says how to update and verify. No install on a physical Raspberry Pi, offline
upgrade or lifecycle check on a real boat computer has been done, and no real AI
service was contacted in testing. **Rolling back brings the problem back.**

- **Hosted document search.** Hidden details are removed before passages are
  matched and ranked, and the boat facts file is not searched. Results for a
  hosted service can come in a different order, and a search for a fact may
  return nothing; the boat overview lookup still gives the permitted fields. If
  the search fails, the answer is given without documents. A model on the boat
  computer is not affected.
- **Hidden characters.** Text that holds a written-out escape (`\u00e9`, `%41`,
  `\n`) or a character that does not show is checked again with it decoded, and
  withheld whole (that excerpt, chat turn or reading) when a private value can be
  read there. Your Boat Chat instructions are checked line by line. Emoji are
  ordinary text, and a short boat name is matched only as a word. Letters such
  as `ß` and ligatures are ordinary text too.
- **Positions.** 0.22.0 and earlier could send all or half of a position in many
  formats, including two decimals with a hemisphere letter, degrees joined by
  hyphens, some map links and XML. They are now withheld, and a number beside a
  withheld position goes with it, so an unrelated number can be hidden too. So
  are short lists such as `[1,2.5]`, as before. Where a string holds a hidden
  character or written-out escape and also a reading such as `1,200 W`, only the
  reading goes, unless something private is found too. A reading such as `1,200 W` in
  ordinary text is withheld as in 0.22.0 wherever 0.22.0 withheld it (your
  question, earlier turns, other text in an answer without lookups, Telegram);
  only the reading goes. A number merely beside a no-break or thin space does not
  withhold the whole text, but the whole text is still withheld if a private value
  or position can be read across the space. A reading looked up in its own
  field is not affected; a lookup of a document passage can be. From 10,000 up,
  as in `12,345 W`, it is withheld as a possible longitude everywhere in free
  text. A number range written against or after a
  direction letter, such as `10-12W` or `N 10-15`, reads as half a position;
  `10-12 W` and `W 10-15 kn` stay.
- **Spaces and numbers.** A no-break or thin space is not counted as a hidden
  character by itself; one beside `v` or `version` can still withhold or redact
  a version number. Decimals before `W` are no longer exempt as power, so a
  reading such as `1,150.5 W` can be withheld as a position. Another vessel's
  MMSI written after a sign such as `nº` is withheld, and so are degrees,
  minutes and seconds separated by spaces.
- **Limits.** `&amp;`, `&nbsp;`, `%20`, Windows paths and files saved with a
  byte-order mark can get a whole passage or message withheld when it also holds
  something that looks private, such as a four-part version number, and such a
  passage may not be found by search. A figure such as `1,200 W` in ordinary text,
  or in a looked-up document passage, may be withheld as a possible longitude.
  Disguised values and unrecognised formats can pass; see the
  [full list](CHANGELOG.md#limits).
- **Home Assistant history and proposals.** A hosted service gets one reply for a
  missing entity and for one it may not read, in history and in automation
  proposals. A refused proposal of this kind shows on screen and counts toward
  the three allowed in an answer.
- **Network details.** A hosted service no longer gets hotspot names from Home
  Assistant, or IP addresses, MAC addresses (also written as twelve hex digits or
  with `_`) and `*.ts.net` names from your question, earlier turns, names, lookup
  results or documents. Entity IDs that hold one get stand-in IDs that still work.
  Commit IDs, serial numbers and four-part version numbers of the same shapes can
  be removed by mistake. No filter catches everything.
- **Control Panel settings file.** The panel no longer waits forever if the Boat
  Chat settings override file has been replaced by a pipe (a FIFO); it refuses
  it, as it does a link or a device. A hard-linked override is still read, and
  rewriting it leaves the other name unchanged. Verify with
  `python3 tests/test_control_panel.py`.
- **Operational impact, verify and rollback.** The document index is rebuilt once
  after the update (`sudo vesselstackctl reindex` repeats it). Verify with
  `python3 tests/test_agent_doc_privacy.py`,
  `python3 tests/test_agent_filter_privacy.py`,
  `python3 tests/test_agent_view_privacy.py`,
  `python3 tests/test_position_formats.py` (its positions are made up and marked
  for the public-tree check), `python3 tests/test_privacy_differential.py`,
  `python3 tests/test_release_blockers.py`, `python3 tests/test_release_0221.py` and
  `python3 tests/test_answer_only_privacy.py`, which use fictional data. To roll
  back, restore the verified pre-update backup.

### 0.22.0

#### Sign-in mode

**Easy** sign-in is now the default for every boat, new and updated. One short
**boat code** opens the Control Panel, and the Control Panel is on the boat
network. The previous behaviour is the opt-in **strict** mode. The Control Panel
and Boat Chat both follow the mode.

- **New install:** `VESSELSTACK_ACCESS_MODE=easy` and
  `CONTROL_PANEL_HOST=0.0.0.0`. The setup wizard takes a boat code (at least 6
  characters, at least 8 if only digits) or, left blank, the installer makes one and shows it. A code is
  only made and shown when the output is a terminal. Otherwise run
  `sudo vesselstackctl passphrase set boat`.
- **Update:** a boat with no recorded mode becomes easy. A Control Panel limited
  to the boat computer moves to the boat network. An explicit non-local address
  is preserved. A boat with an explicit mode is not changed.
  Existing passphrases, the crew passphrase and signed-in devices are kept, and
  the Control Panel passphrase also becomes the owner's boat code for Boat Chat.
  A boat with **Secure app access** becomes strict and keeps its address. A mode
  that is already recorded is never changed by an update or rerun.
- **Plain HTTP:** in easy mode the code and everything you do travel unencrypted
  on the boat network. Use it only on a network you trust. Firewall rules are not
  changed and may still block port 8780.
- **Check or change it:**

  ```bash
  sudo vesselstackctl access status
  sudo vesselstackctl access easy      # --dry-run shows the change first
  sudo vesselstackctl access strict    # new 12+ passphrase, every device signed out
  ```

  `access strict` leaves the address alone. To limit the Control Panel to the
  boat computer: `sudo vesselstackctl panel-access local`. `access easy` is
  refused while Secure app access is on.
- **In easy mode** signed-in devices stay signed in until 180 days without use, a
  21st device replaces the least recently used one, and Boat Chat also accepts
  the boat code. The crew passphrase does not open the Control Panel.
- **Boat Chat in easy mode:** the sign-in screen has one field for the boat code
  or the crew passphrase, and always remembers the device. Both give crew access
  only; settings still need the admin code or an admin device. Changing the crew
  passphrase in Boat Chat never changes or removes the boat code. Opening a
  sign-in link on a device that is already signed in uses nothing up and adds no
  device. That includes admin links: to give a signed-in device admin rights,
  type the code under **Have a pairing code?** instead. The same applies to
  Control Panel links.
- **Where the mode is read:** Boat Chat reads `VESSELSTACK_ACCESS_MODE` from the
  root-managed `config/boat-chat.env`. Its Settings page cannot change it.
- **Every day:** bookmark the Control Panel. On a new phone or computer, type the
  boat code once; the device is remembered. Pairing codes and the long token are
  under **Other ways to sign in**. **Ask** opens Boat Chat already signed in
  with a one-time crew link, or the plain page if no link can be made. **Settings
  → Add a phone → Invite crew to Boat Chat** makes a link without admin rights
  and never shows the boat code. Links that **Ask** makes never block an invite:
  a new one replaces that device's unused one, and the oldest makes room when
  three links are waiting. For an admin Boat Chat link:
  `sudo vesselstackctl panel-link --for chat --admin`.
- **Changing the code** in Settings → Sign-in also changes it for Boat Chat and
  signs other devices out. If Boat Chat did not get it, run
  `sudo vesselstackctl passphrase sync boat`.
- **What a signed-in device can do:** backup download and restore, AI keys, and
  change and heater approvals work from a device signed in on this computer or
  a private network, without Secure app access. Download and restore ask for the
  boat code again; heater approvals also still do. All
  of it travels unencrypted. Requests that carry forwarding headers (a proxy or
  Tailscale Serve) and long-token sign-ins from another computer are refused
  these actions. Public addresses are refused entirely, by the Control Panel and
  by Boat Chat. In strict mode these
  actions still need the boat computer or Secure app access.
- **Secure app access:** enabling it from an easy boat switches to strict mode,
  and the screen says so first. The boat code stays the Control Panel
  passphrase, a new one needs at least 12 characters, and the boat code stops
  opening Boat Chat. Use the Boat Chat access code or passphrase there. Secure
  app access moves both services to HTTPS, so plain HTTP bookmarks stop working.
  The device that enabled it is signed out too; its sign-in screen keeps the
  secure address. A boat that leaves easy sign-in this way signs every device of both services
  out and cancels waiting pairing links, as `access strict` does; reruns and
  updates of a strict boat do not. If activation fails and the boat returns to
  easy, devices stay signed out and the boat code still signs you in. If the
  sign-out itself fails, the installer stops and keeps the marker
  `config/.strict-signout-pending`; rerun the same installer command. For a CLI
  failure, run `sudo vesselstackctl access strict`. Run
  `sudo vesselstackctl access status` to see incomplete recovery. While the marker
  is there both apps refuse sign-ins (HTTP 503) and Boat Chat `/health` gives
  only the anonymous detail.
  **Verify:** after enabling, a previously signed-in phone asks you to sign in,
  and `sudo vesselstackctl devices list panel` shows no older device.
- **An interrupted switch to strict:** the marker is cleared only after both
  services are signed out. If `access strict` stopped before the mode was
  recorded, the boat stays easy: the next install or update, or
  `sudo vesselstackctl access easy`, signs every device out, cancels waiting
  pairing links and then clears the marker. If the settings cannot be written,
  the command says that the passphrase did change; it clears its own marker only
  when every settings file still says easy.
- **Signals:** Ctrl-C, a termination signal or a closed terminal stops a switch
  while it stores the passphrase or boat code (the command says it may have
  changed and how to finish; Boat Chat is kept as the recorded mode says) or while
  the settings are written (the files are put back). A termination signal sent only
  to the `vesselstackctl` shell during the settings write, as `kill` on that one
  process does, is held until the write ends, and the switch then completes. A
  kill or power cut cannot be caught.
- **Reinstalls:** the installer reads each stored token from the last line that
  sets it (`export` allowed), so an unrelated line it cannot parse in
  `boat-chat.env` no longer replaces the Boat Chat tokens or signs devices out.
  The Boat Chat address, port and provider are each written back as one plain line,
  because the service ignores `export` lines, so a loopback-only Boat Chat stays
  off the network. For the address, the last line without `export` is the one the
  service used (`BOAT_CHAT_HOST =address` counts). If the last line in any
  spelling differs from it and either address is loopback (`127.x.x.x`) or
  unusable, the address becomes `127.0.0.1`; if both are usable and neither is
  loopback, the line without `export` is kept. An address that cannot be read or
  is not IPv4 also becomes `127.0.0.1`. The installer says when it writes
  `127.0.0.1` for either reason. To share Boat Chat again run
  `sudo vesselstackctl lan dashboards`. It also shares the Home page, Grafana and
  Home Assistant **and limits MQTT, InfluxDB and Prometheus to this computer**,
  which could cut off a display that uses MQTT, so preview it first with
  `sudo vesselstackctl lan dashboards --dry-run`. An unusable port or unreadable
  provider line becomes `8765` or `local`, with a message. Windows (CRLF) line
  endings are accepted for these three settings and the kept tokens. The installer
  removes every spelling of the old sign-in mode line, stops with the file's name
  if a Boat Chat settings file is not UTF-8, and removes only its own leftover
  temporary files (a copy such as `.vesselstack.env.original` stays).
- **Damaged sign-in file:** retrying cannot finish a pending strict sign-out. The
  installer, `access easy` and `access strict` name the file. Delete it (this
  removes its passphrase and signed-in devices). Then run
  `sudo vesselstackctl access strict` on a strict boat, or
  `sudo vesselstackctl access easy` on an easy one. `access easy` on a
  strict boat turns easy sign-in on and opens the Control Panel to the boat
  network. A settings file that is not UTF-8 makes both commands stop, naming it,
  before they change anything.
- **Settings files that disagree** (for example after a power cut during
  `access easy`): `sudo vesselstackctl access status` names them. Run
  `sudo vesselstackctl access strict` or `sudo vesselstackctl access easy` to make
  them agree. A switch to strict signs everyone out if any file says easy. A
  settings file that cannot be read (read error, not a regular file, not UTF-8 or a
  bad `VESSELSTACK_ACCESS_MODE` line) is named too: repair or restore it. Other
  lines the parser refuses are ignored for this check.
- **Strict does not change** the long tokens or AI keys. Change them yourself if
  one may have been read.
- **Home page:** `access easy` also updates the home page tiles, since it may
  change the Control Panel address.
- **If the sign-in records cannot be read** the Control Panel and Boat Chat
  answer 503 and the browser keeps its sign-in. Check the drive, then reload.
- **Your boat's address:** Home shows the address to bookmark (the `.local` name
  first, then the IP address), a QR code holding only that address, and an Add to Home
  Screen hint. It is hidden when the panel answers only on the boat computer. The
  installer tries to install `avahi-daemon` for the `.local` name; it skips offline
  installs and a failure does not stop the installation.
- **Not verified:** a real Raspberry Pi, phones, `.local` names on iOS and Android,
  Home Screen behaviour and a real `avahi-daemon` install.
- Daily use, crew, strict mode and risks:
  [Control Panel guide](docs/CONTROL_PANEL.md#daily-use-and-sign-in-modes).
- **Verify:** `sudo vesselstackctl access status`, open the printed address from a
  phone on the boat network, type the boat code, close the page and open the
  bookmark again. Then choose **Ask** and check that Boat Chat opens signed in,
  and scan a crew invite from another phone.
- **Rollback:** to stay on this release but go private, run
  `sudo vesselstackctl access strict`, then `sudo vesselstackctl panel-access local`.
  To return to an older release, restore the pre-update backup, then check the panel
  address and sign-in.
- **Crew cannot learn the boat code from Boat Chat:** changing the crew passphrase
  in Boat Chat asks for the current *crew* passphrase (or the admin code), and no
  longer refuses a new one that equals the boat code. `vesselstackctl passphrase set
  chat` still refuses it. After a Control Panel sign-in with a code that is also the
  crew passphrase, the panel says to change the crew passphrase.
- **Guesses and codes:** in easy mode all signed-in devices share one limit for
  typing the code again, so pairing another device gives no new tries. A code made
  only of digits needs at least 8.
- **Strict boats keep no copy of the panel's hash in Boat Chat.** `access strict`,
  a passphrase change in strict mode and Secure app access remove it;
  `access easy` and a rolled-back activation copy it back.
- **Restoring:** after checking a copy that records no sign-in mode, the Restore
  steps warn that restoring it may limit the Control Panel to the boat computer
  and that a later update will open it to the boat network in easy mode. They
  also warn when a copy uses the other sign-in mode or its mode cannot be read.
  `vesselstackctl restore` prints the same kind of warning before it changes
  anything; it does not ask, and exit codes are unchanged.
- **Setup wizard:** the saved file always names the mode, so "this computer only"
  is kept by an update.
- **Installer:** if the installed settings file cannot be read or parsed, it stops
  and changes nothing. Addresses in 198.18.0.0/15 (used by some VPNs) count as
  private.
- **For maintainers:** the decision for existing boats is in
  `scripts/migrations/0.22.0.sh`. `install.sh` also runs it directly.

- With approved changes on, the Control Panel holds **Stop all**, **Restart
  all**, updates and Home Assistant **Stop** and **Restart** until heaters are
  confirmed off, unless you tick that you checked them. **Back up now**, scheduled backups, **Restore** and terminal
  commands are among the actions not held.
- Security: commands read and change the write service's live proposal store as
  the account that owns its folder, not as root.
- With approved changes on, a rule on a newly recognised temperature sensor that
  was not filed as a heater is removed after the upgrade, once its switch reads
  off. One you edited in Home Assistant is kept, and VesselStack tries to switch
  its switch off while its write service can reach Home Assistant.
- **Heater warning:** after the update, every existing heater automation gets no
  permit until you allow its heater. No heater is allowed by default. **Do not
  rely on VesselStack for frost protection.** Allow only after the [owner
  checklist](VALIDATION.md#approved-changes-owner-checklist) passes with a lamp.
  Heater control has never been tried with a real heater, switch or installed
  Home Assistant.
  See [Allowed heaters](docs/BOAT_CHAT.md#allowed-heaters). Fuel names written
  as one word or spaced out (also beside another single letter), and common
  fuel-heater makes, are refused too. A
  name list cannot be complete. A refused switch that is not a heater, such as
  "Wood shop light", can be renamed (its name and entity id).
- Allowing a heater needs [Secure app access](docs/APPS.md) or a browser on the
  boat computer, plus your passphrase. Ordinary boat Wi-Fi is refused, also in
  easy mode. `AGENT_WRITE_LIMITED_LOADS` no longer has any effect. The list of
  allowed heaters is not in backups.
- **Upgrade warning: backups are now deleted.** VesselStack keeps the newest 2 of
  each kind (scheduled, manual, before-update) made by this computer and
  permanently deletes its older ones. Manual and pre-update copies it made before
  0.22.0 count as manual and go at your first manual backups after upgrading.
  Copies it has no record of are left for you to remove. Copy any you want to a folder you
  never back up to, or raise **Backups to keep of each kind**, before backing up.
  See [Backup retention](docs/REFERENCE.md#backup-retention).
- The optional inline Home Assistant Boat Chat panel is installed by hand. It
  cannot sign in or ask while a strict sign-out is pending. See the [panel
  guide](docs/BOAT_CHAT.md#inline-home-assistant-boat-chat).
- Upgrades are from 0.21.1. The changes made for 0.21.2 are part of 0.22.0.

**Updating from 0.21.1 or earlier: check that every heater is off before you
update.** The panel that performs that update has no heater hold, and the command
line only warns. To stay on strict sign-in from the start, follow the
[opt-out](docs/UPDATING.md#stay-strict-when-you-update) before you update. After
any restore to 0.21.1, add its line again before the next update.

**Not done before this release, accepted by the owner:** an install on a physical
Raspberry Pi, an offline upgrade, and lifecycle checks on a real boat computer.
The checks in Linux containers and against fake services are separate and do not
replace them. See [VALIDATION.md](VALIDATION.md).

Read the [release notes](CHANGELOG.md#0220---2026-12-30) and the [0.22.0
upgrade guide](docs/UPDATING.md#upgrading-to-0220). Keep a verified backup. If
the upgrade fails, follow the recovery steps in the guide.

### 0.21.1

- Open **More → Containers** to inspect services. During installation or an
  update, review conflicts before choosing which copy of a service to keep.
- Boat Chat adds engine meters and repeating maintenance to your owner file.
- Boat lookups and approved Home Assistant changes are off by default. Keep
  heater approvals off until you complete the [owner
  checklist](VALIDATION.md#approved-changes-owner-checklist). From 0.22.0, see
  [Allowed heaters](docs/BOAT_CHAT.md#allowed-heaters).
- `claude_cli` now requires an API key or cloud setup. A claude.ai or Console
  subscription login no longer works. Codex answers questions only.

Read the [release notes](CHANGELOG.md#0211---2026-12-29) and the [0.21.1
upgrade guide](docs/UPDATING.md#upgrading-to-0211). Keep a verified backup. If
the upgrade fails, follow the recovery steps in the guide.

### 0.21.0

- Home keeps attention items, contact age and observation age distinct, with
  actionable reasons available offline.
- Setup starts with the owner's intended outcome, and Ask opens a focused
  Boat Chat question without sending it until **Ask** is pressed.
- Phone navigation is grouped more clearly, and the dock stays clear of the
  composer.
- Pinned instrument readings show their exact source, unit and observation
  time. Stale, disconnected and failed sources are never presented as live.

No settings migration or required service change is introduced for an
installation already on 0.20.0. If you are on an older release, follow each
intervening upgrade note first. Verify the fictional owner flow with
`node tests/test_owner_setup_integrations.cjs` and the Control Panel UI checks.
Physical Raspberry Pi, phone, Home Assistant, instrument and boat rehearsals
remain pending. Keep independent instruments and alarms available. Roll back
with the [updates and rollback guide](docs/UPDATING.md#rollback).

Read the [release notes](CHANGELOG.md#0210---2026-12-28) and the [updates and
rollback guide](docs/UPDATING.md#upgrading-to-0210).

### 0.20.0

- Both apps open with one clear status and what needs attention.
- They say so when the boat cannot be reached or a reading is old.
- Answers show from the top, and phones have simpler navigation.
- Alerts keep working when the data disk fails, and say when they cannot work.
- Your own records have their own file, with daily snapshots and recovery.
- Restoring and installing are safer.

Your chats, feedback, maintenance tasks and equipment reporting history move to
their own file, `boat_owner.sqlite`. Before 0.20.0 they shared
`boat_memory.sqlite` with rebuildable caches, so a damaged cache emptied them.
The new file is never silently replaced.

**Before you upgrade**

1. Take a backup and verify it: `sudo vesselstackctl backup`, then
   `sudo vesselstackctl verify-backup` with the archive it names. It is your way
   back. Do not skip the backup that the update takes. If your backup drive is
   not mounted, `sudo vesselstackctl backup --system-disk-once` writes to the
   system disk instead; a copy on the same disk does not survive a failed disk.
2. Check free space. The one-time copy needs at least twice the size of
   `boat_memory.sqlite`, and daily snapshots then use about 8 times the size of
   the new file.
3. Open **Trips & maintenance** and note your tasks.

**Operational impact:** the installer copies your records once and leaves the
older copy in place. If the copy cannot finish, Boat Chat still answers, shows
maintenance as unavailable and tries again at its next start. A
new optional setting, `BOAT_CHAT_OWNER_DB`, moves the file; it must be a path the
service user can write, without spaces.
When VesselStack opens an existing `boat_owner.sqlite`, it adds the engine-hour
meter table and the repeating-maintenance fields in place. It keeps the tasks
and readings already there, and older owner snapshots remain readable for
recovery; it does not silently recreate missing extension data after a marked
migration. Existing imports, backups and restore operations are retained.

**Verify**

- `sudo vesselstackctl owner-data status` shows `State: ok` and, after the
  history indexer has run, one snapshot.
- `sudo vesselstackctl doctor` passes. It may warn that there is no snapshot yet
  until the first one is taken.
- **Trips & jobs** lists the same tasks as before.

**Rollback:** the installer refuses downgrades, so you cannot reinstall 0.19.x
over 0.20.0. Restore the backup taken before the upgrade, as described under
[Rollback](docs/UPDATING.md#rollback). The restored system does not show tasks,
chats or feedback you added or changed after that backup, and chats are not moved
between releases. Readings and settings also go back to the backup. The restore
keeps the replaced folders as `*.pre-restore-STAMP` and does not merge them back.
Note new tasks before you restore. Uptime Kuma and Dockge are not started again:
enable each one in **Apps**. Signal K access may need approving again, and the
reading index needs a few minutes.

Also in 0.20.0:

- After a successful restore the reading index is refreshed right away. `doctor`
  may report it as old for a few minutes.
- A restore that succeeded can no longer leave the home page refresh failed with
  "A restore did not finish". The restore queues the refresh once more.
- From 0.20.0 on, a backup that interrupts a reading job no longer leaves it
  marked as failed. During the update from 0.19.x, the old version takes the
  backup, so an interrupted job may show as failed until its next run, usually
  within 5 minutes (sampler) or 30 minutes (index).
- When your records cannot be read because the file is missing or damaged, Boat
  Chat says so and names the command to run, and `vesselstackctl status` adds an
  **Owner records** line. `/health` then reports `missing` or `damaged`.
- `sudo vesselstackctl owner-data recover` shows a recovery plan for a damaged or
  missing owner file, and does it only with `--yes`. Nothing is recovered
  automatically. See
  [Recover a damaged owner data file](docs/BOAT_CHAT.md#recover-a-damaged-owner-data-file).
- The history indexer keeps the newest 7 daily snapshots, plus the one with the
  most tasks, in `boat-chat/data/snapshots/`. **They are on the same disk and do
  not replace backups.** They can hold cleared chats for as long as they are
  kept. None are taken while `TELEMETRY_INDEXER_ENABLE=false`.
- `doctor` fails on a damaged or missing owner file, so an install or delivery
  script that ends with `doctor` reports a problem although the release is
  installed. Backups warn and continue.
- A task without a due date can be ticked off and edited again.
- Boat Chat history counts only
  [your own boat](#quick-start), not other vessels your Signal K server
  records. **Warning:** history written by your own Signal K plugin that does
  not mark readings with `self` = `true` no longer appears in Boat Chat answers.
  The data stays in InfluxDB.
- The Equipment tab accepts the same metric unit names as Boat Chat, the alerts
  job uses the same older-install bucket name, and `component_versions.py --json`
  names AIS-catcher's compose service `ais-catcher`.
- The 0.19.1 port checks are included, if you are coming from 0.19.0 or earlier.

**Alerts**

- A full or read-only data disk no longer stops alerts. You are told once when
  alert storage fails and once when it works again.
- A new low disk space alert starts under 1 GiB free and clears at 1.5 GiB.
- Bilge "off again" and "Shore power is back" wait for 5 unbroken minutes, or 30
  when the alarm keeps returning. A renewed alarm is not held back.
- You are told when an alert cannot work: a battery limit with no reading, an
  unreadable bilge or shore sensor, a Home Assistant on another computer that
  cannot be reached, a battery alert with InfluxDB turned off, or a battery
  monitor that stops.
- Setting the clock at start-up no longer fires alerts early.

**Operational impact:** with a broken sensor or a nearly full disk you will start
getting messages. **Verify:** `sudo vesselstackctl alerts test`,
`sudo vesselstackctl alerts status` and `sudo vesselstackctl doctor`.
**Limits:** if both the data disk and `/run` cannot be written, a bilge message
repeats every minute. A battery monitor that stops while the boat computer is off
for more than 30 days is not reported. VesselStack alerts are not a sole alarm
system. See [Alerts](docs/REFERENCE.md#alerts).

**Boat Chat**

- Overview has one status headline with the attention list above the readings.
  Answers show from the beginning. **Boat Hub** is now **Trips & jobs**, with
  your own position and its age, including positions Signal K sends as one
  object. Browser alerts are under **Settings** and work only while the page is
  open. Answers have **Helpful** and **Not right**; **Options** holds the answer
  style and **Clear**.
- It no longer says all is well during a Signal K `warn`, `alarm` or
  `emergency`, while the configured bilge check is on, when a source cannot be
  read, or when nothing reports. Overdue jobs appear in status. A Signal K
  `alert` notification shows as a notice, and a notification with its own value
  no longer hides the ones under it.
- A low primary bank stays a warning when another reading is missing. Without a
  primary bank, or a charge sensor on it, the battery card is not judged. Readings
  dated ahead of the boat computer's clock are never shown as current. Browser
  alerts notify for a new or worse item, not for a changing number.
- Shore power history reports real changes only. Fuel answers give the date of
  the first engine data when it is more than a day into the period, and say when
  a request is capped at 365 days. "Last N hours" is correct across clock
  changes. AIS ages include the age of the snapshot.
- The history indexer does the cheap items first, keeps partial results and may
  run for up to 10 minutes.
- A new access or admin code needs at least 16 characters; codes you already have
  keep working. Responses over 16 MiB are not used.

**Verify:** compare Boat Chat's status with your instruments.

**Control Panel**

- Home has one status headline, and says what is last known when the boat cannot
  be reached. It is a summary, not an alarm. The large boat reading refreshes
  every 5 minutes and the checks every minute.
- Home expands the available attention items inline, up to the honest ten-item
  server limit. The choice is remembered in the browser and remains available
  offline. Each item keeps its severity and actionable reason. The headline
  separates the last computer contact from the observation age, and treats an
  unknown time as unknown.
- Services moved from Home to **Apps**. On phones the bar is **Home**, **Boat
  data**, **Apps** and **More**, and **Add a phone** is under **More**.
- **Maintenance** is now **Repair**, and backup jobs are under **Backups**.
  **Restore** checks the copy, makes a fresh
  backup and asks you to type `RESTORE`. It needs the protected connection.
- One Secure app access visitor's wrong passphrases no longer make everyone wait.
  The shared limits remain.
- It serves at most 128 connections, a request has 30 s to arrive, and status
  checks are reused for up to 2.5 s.
- A new signed-in `GET /api/boat-status` returns a state, short reasons, a count
  and an age. It is a summary, not an alarm. See
  [Boat status](docs/CONTROL_PANEL.md#boat-status-for-the-home-screen).
- The installer rebuilds the secure gateway.

**Install, start and restore**

- If InfluxDB fails, everything that does not need it still starts. The command
  exits with an error and the installation stays unfinished until a run succeeds.
- A command-line restore refuses an archive that differs from this computer's
  record of it. `--ignore-backup-record` overrides that, and an archive with no
  record gives a warning. Restore checks the bytes it unpacks.
- Restore rebuilds the settings loader, its parser and the restore journal helper
  from the restored release.
- Boat Chat and Telegram pause while the installer copies owner data, and start
  again even after a failure.
- A first installation at a terminal ends by waiting for the Home Assistant and
  Signal K owner accounts (`continue` skips). Updates and unattended runs only
  warn.
- Once VesselStack runs its own copy of a service, a second copy on another port
  is a warning.
- NMEA 2000 (SocketCAN) no longer fails to start when the CAN interface is
  already up. CAN traffic pauses briefly when the unit starts.

**Verify:** `sudo vesselstackctl doctor`, `sudo vesselstackctl claim` and, with
NMEA 2000, `systemctl status vesselstack-socketcan`. **Rollback:** restore the
pre-update backup, as above.

An upgrade from 0.19.0, a reboot, an owner records recovery and a rollback by
restore were rehearsed twice on a Raspberry Pi 4 test computer. The second run
also tried an InfluxDB start failure and the SocketCAN start with a virtual
interface. The home page refresh fix came after it and is covered only by tests.
The alert, Boat Chat and Control Panel changes above, the port check and the
owner account prompts have not been tested on a Raspberry Pi as such, and
nothing has been tried on a boat. The new layout of both apps has been tried
only with fictional data in one desktop browser engine, not on real phones.
Keep independent instruments and alarms available during maintenance.
Rebuild offline bundles for this version.

Read the [release notes](CHANGELOG.md#0200---2026-12-24),
[upgrade guide](docs/UPDATING.md#upgrading-to-0200) and
[validation results](VALIDATION.md#0200-release-validation).

### 0.19.1

This patch release adds a preflight for host TCP ports before installs, updates,
component changes and app activation. The Control Panel can suggest an available
port and saves it only after explicit confirmation. It pauses when a listener
looks like a second VesselStack service or cannot be identified, so owners can
review the existing service before continuing. Older installations receive the
check when they install this release and the new Control Panel starts.

Physical lab, Home Assistant hardware and boat validation remain pending. Keep a
verified backup and independent instruments available during maintenance.

Run `node tests/test_owner_setup_integrations.cjs` to verify the fictional Home
reading, Home-only Ask Boat Chat action, and offline behavior.

Read the [release notes](CHANGELOG.md#0191---2026-12-23),
[upgrade guide](docs/UPDATING.md#upgrading-to-0191) and
[validation results](VALIDATION.md#0191-release-validation).

### 0.19.0

On phones, Home, Apps and Equipment stay in the bottom bar. On wider screens,
use the grouped sidebar. Home highlights the next setup step, Settings groups
fields by topic and Apps lists problems first. When a reading reaches 15 minutes
old, choose **Check again** on Home.

The AIS-catcher web page and decoded TCP output have separate ports. Changing
the AIS web port only changes the browser page. Update clients that consume the
AIS TCP output separately if that port is changed.

The optional Home Assistant starter adapts its generated sensors and dashboard
to the equipment that is reporting. Its read-only plan previews dashboard
revision 3 before `ha-setup apply` writes anything. The dashboard falls back to
battery voltage when charge data is missing, marks an engine unknown when its
state cannot be established, puts missing readings first in System, and hides
stale map positions. Existing generated files remain protected when edited.

Synthetic Chromium and WebKit flows cover expiry, retry and the narrow phone
source picker. Physical lab, Home Assistant hardware and boat validation are
still pending. Keep a verified backup and independent instruments available
during maintenance. Rebuild offline bundles after publication.

Read the [release notes](CHANGELOG.md#0190---2026-12-22),
[upgrade guide](docs/UPDATING.md#upgrading-to-0190) and
[validation results](VALIDATION.md#0190-release-validation). The
[0.18.0 notes](CHANGELOG.md#0180---2026-12-20) cover the previous release.

Under **Apps → Installed → Other services**, Alerts shows **Disabled** when
`ALERTS_ENABLE` is off (the default) and **Stopped** when alerts are on but the
timer is inactive. The Control Panel still warns if the timer runs while alerts
are off. Configure boat alerts in **Settings → Boat Chat** independently of the
Telegram chat bot (`TELEGRAM_ENABLE`).

Settings with a short list of sensible answers (boat type, Boat Chat model,
battery alert voltage, how long data is kept, listening addresses and similar)
now offer a picker with an **Other…** entry that reveals the original text box.
The saved values and the settings file format are unchanged. The listening
addresses for the data services (InfluxDB, Prometheus and MQTT), Home Assistant,
Boat Chat and Node-RED use the **This computer only** or **Devices on the boat
network** choice. Changing the data services or Node-RED from **This computer
only** to anything else (including a typed address under **Advanced**) asks you
to confirm first, whether you choose **Save only** or **Save and apply**;
Cancel sends nothing. The Control Panel's own address (`CONTROL_PANEL_HOST`) is
deliberately not a choice: it stays the plain text box with its original help,
because one tap there could expose the privileged panel or lock out an owner who
is connected over the network. Boat type is one
list in the setup wizard and in Settings: Sailing yacht, Motor vessel, Motor
yacht, Catamaran, Power catamaran, Trimaran, Trawler, Sportfisher, Fishing boat,
Narrowboat, Houseboat, RIB and Workboat.

Settings also offers lists found on the boat computer itself:

- **Timezone** is a searchable box that suggests the system's time zone names as
  you type. Any saved name outside the list still shows and is kept.
- **Untrusted network interface** lists the Wi-Fi and Ethernet connections
  found (for example **Wi-Fi (wlan0)**). **CAN interface** lists the CAN
  adapters found. **AIS receiver device** offers **Any USB receiver
  (recommended)**, the default, and each USB serial device found under
  `/dev/serial/by-id`. **Signal K address** offers Signal K on this boat computer.
- **Bilge alert entity** and **Shore power alert entity** list your Home
  Assistant sensors, switches and binary sensors, but only when a Home Assistant
  address and token are saved and Home Assistant answers. Settings never waits for
  Home Assistant: the first load shows the text box with a short note while the
  panel asks in the background (one request at a time, remembered for 30 s), and
  the list fills in a moment later or when you open Settings again, without
  touching anything you have typed. The same restricted reader as the equipment
  pages sends the token, only to an IP address on the boat's own network, and the
  token is never shown. Otherwise you see the text box and a short note
  ("Connect Home Assistant to choose from a list." with no token, or that the
  list is not available right now when Home Assistant did not answer, the
  address is a host name, or the token was refused).
- When nothing is found, for example on a Mac, each field keeps its ready-made
  choice and **Other…**, as before.
- A blank saved value that means "use the default" now shows that default as
  chosen instead of **Not set**: alert repeat (60 minutes), stale-data
  alert (15 minutes), system log size (200 MB) and Prometheus history (30 days).
  The Signal K and Home Assistant addresses show **Not set** until you choose one,
  because the panel treats a blank address as not configured. Nothing is written
  until you save a change, and picking the displayed default again on a blank
  setting keeps it blank.

Verify with `python3 -B -m unittest tests.test_panel_discovery`. Rollback: revert
`control-panel/discovery.py` and the Settings page; the saved settings file is
unchanged either way.

The browser setup wizard now offers choices instead of blank fields. Boat type, time zone (the browser's list of zones), the NMEA 2000 adapter and the connection to block (the CAN and network connections found on the boat computer) are lists with an Other… entry that reveals the original text box. A saved value that is not in a list is shown under Other, never blank. When the wizard finds no connections (for example when run on a Mac), or the browser cannot list time zones, the original text box is shown. The saved `vesselstack.env` is the same for the same answers. Rollback: revert `wizard/app.js` and its tests. Verification: `python3 -B -m unittest tests.test_wizard tests.test_wizard_browser tests.test_wizard_styles`.

Boat Chat Settings now uses choice lists instead of blank fields for answer length (600/1200/2400/4000 tokens), background information limit (4000/8000/12000/18000/24000 characters), command wait time (1 to 10 minutes) and the AWS and Google Cloud regions. The current default is marked recommended, and Other… reveals the exact number or region. A saved value that is not in a list shows as Other with the value visible and is saved unchanged. The Codex and Claude command paths and the Claude per-answer spending limit moved under Advanced. `AWS_REGION` and `AWS_DEFAULT_REGION` remain two separate settings; the second is used only when the first is not set. No stored setting names or values change, and there is no server change. Rollback: revert `boat-chat/static/index.html` and `boat-chat/static/app.js`. Verification: `python3 -m unittest tests.test_boat_chat_settings_presets`.

The Control Panel no longer leaves you at a terminal prompt:

- **Home** has a **Finish setup** card that lists the steps left after install (passphrase, Signal K and Home Assistant owner accounts, Signal K read access, first backup, first reading) as Done, To do, Checking or Couldn't check, each with one link or one instruction. It reports and does not set anything up, and disappears when all are done. It appears at once: the passphrase and backup steps are answered immediately and the slower checks show **Checking…** until they finish (the page asks again every 1.5 s, at most 12 times). Only a real To do or a failure that may pass keeps the card open. Once the slow checks have settled, a later visit uses that result while a refresh runs in the background, so a boat that is fully set up does not see the card come back, and the card is never shown again while every step is Done or Checking. Opening Home sends `GET /api/first-run`, which reads the sign-in settings and the backup status. The panel itself sends Signal K requests with the saved read token, to the configured local address only: the battery branch (`electrical/batteries`) and, only when that answers with nothing, the engine subtree (`propulsion`) and three instrument paths (`environment/wind/speedApparent`, `environment/depth/belowTransducer`, `navigation/speedThroughWater`), all within about 8 s. It never reads a position, name or MMSI. The panel sends no Home Assistant request. It also runs `vesselstackctl claim`, which additionally asks each service's public sign-in status with no token (Signal K `/skServer/loginStatus`, Home Assistant `/api/onboarding`). The owner-account step names only what was checked (for example "Owner account found for Home Assistant") and is left out when there is nothing to claim. A native Signal K is outside what VesselStack manages: it does not hold the card open, and the step says Signal K is run separately and its owner account was not checked (an existing Signal K server is not named by `claim` at all, so it is not counted). The reading step claims only what was checked: battery data, or at least one engine, wind, depth or boat-speed reading. When Signal K answers but none of those has a value yet, the reading step is left out and the Signal K step says no readings were seen yet and to open Boat data. `vesselstackctl claim` creates nothing, but it is not strictly read-only: while the saved `VESSELSTACK_DISABLED_COMPONENTS` still lists the retired `heimdall` (spaces inside an item are ignored, as the tool does) it tidies that line in `vesselstack.env`, so the panel does not run it then and shows the step as Couldn't check. On installed systems the Backups card and the Backup step now show the last scheduled backup result, which the panel previously looked for under its working folder. Saving settings forgets the checklist's result, and saving the Home Assistant address or token drops the cached entity list for the old pair. Where a terminal is still the only way (asking Signal K for read access), it says so and shows the command to copy: `sudo vesselstackctl signalk-token request`. New files: `control-panel/first_run.py` and `control-panel/static/first-run.js`; new `GET /api/first-run`.
- **Boat data** shows the Bluetooth steps inline, so they work with no internet. The link to the longer guide now points at [Bluetooth for Home Assistant](docs/REFERENCE.md#bluetooth-for-home-assistant).
- After an update that did not finish, the notice leads with **Backup & recovery** (restore in the browser) and keeps `sudo vesselstackctl restore` as the fallback.
- The backup folder, schedule, time, number of copies and whether scheduled backups may use the system disk are edited only on the **Backups** tab. **Settings** links there. Stored values and the settings file are unchanged.
- If the install folder is writable by other users, the panel now says so in plain words, and what to do next, instead of dropping the connection; the check is unchanged.

Verify with `python3 -B -m unittest tests.test_first_run tests.test_control_panel tests.test_owner_setup`. Rollback: revert these files; nothing is stored.

**Operational impact.** Shortening **Keep raw data for** asks you to confirm
first, because raw readings older than the new window are permanently deleted
when settings are applied. Nothing else changes until you choose **Save and
apply**.

**Verify.** Open **Settings → Vessel**: **Boat type** shows a list. A saved value
that is not in a list shows **Other** with the value filled in.

**Rollback.** Pick the previous entry and save again. To go back to an earlier
release, restore a backup made before the update; the installer refuses
downgrades.

**In 0.17.0.** The **Settings → AI provider** section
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

- **Check the latest reading.** Open **Home** in the Control Panel. Choose **Boat data** to connect a source or check for a reading. A reading is downgraded to **Over 10 minutes old** when its observation time reaches the 10-minute limit; missing or implausible timestamps are **Time unverified**. Home offers **Check again** without adding another polling loop. Last-known and failed checks stay distinct from having no observation. Home expands up to ten available issues inline, remembers that choice in the browser and keeps actionable reasons visible offline. If you chose **I will connect it at the dock**, Home says that a source is still expected and offers **Connect a source**; it does not treat installation as a reading. **Verify:** open Home with four or more fictional checks, choose **Show all checks**, refresh and disconnect. **Rollback:** restore the previous Control Panel static files.
- **Spot changes over time.** Open **Boat Overview** in Grafana to review recorded battery voltage or tank levels.
- **Check a Boat Chat answer.** On board, Boat Chat shows the readings it used and when they were taken. It tells you if a time is missing or no readings were used. [Telegram answers](boat-chat/README.md#telegram-bot) are less detailed and off by default. Enable them with `TELEGRAM_ENABLE=true`.
- **Let your AI service look things up.** Connect a service on the Control Panel's **Connect your AI** page, then turn on **boat lookups**. They are off by default and read only. A separate option, also off, lets it [propose a change you approve](docs/BOAT_CHAT.md#approved-home-assistant-changes). Read [what this means](#ai-services-and-boat-lookups) first.
- **Check the safety limits.** Boat Chat's **About** dialog keeps the VesselStack safety statement word for word, even when the page title uses your boat name.
- **Look after your boat computer.** Back up your settings, install updates and preview instrument displays in the Control Panel.

### AI services and boat lookups

These are in the 0.21.1 release. Nothing was tested with a real AI service, a Raspberry Pi or real boat data.

- **Connect your AI.** Pick a service, paste a key and test it in the Control Panel. [How to connect](docs/BOAT_CHAT.md#connect-your-ai).
- **Boat lookups.** Off by default and read only. They send more of your boat's data to the service you agree to. Read [what leaves the boat](docs/BOAT_CHAT.md#what-leaves-the-boat-with-lookups) first. No filter catches everything.
- **Without lookups.** A hosted service gets a summary filtered with the same privacy rules, so answers about nearby vessels, places and weather are less specific. No filter catches everything. If Signal K asks for a login, run `sudo vesselstackctl signalk-token request`, or hosted answers carry no readings. See [what it can include, how to verify and how to roll back](docs/BOAT_CHAT.md#answers-without-lookups).
- **Maintenance by engine hours and fuel periods.** The installer refuses downgrades. If you [restore the verified pre-update backup](docs/UPDATING.md#rollback), engines, intervals and hour-meter readings added after it are gone, and on the older release ticking a task you had set to repeat closes it for good. Set schedules and engine hours under **Trips & jobs**. See [maintenance](docs/BOAT_CHAT.md#maintenance-schedule-and-engine-hours) and [fuel periods](docs/BOAT_CHAT.md#fuel-periods).
- **Claude CLI users.** A claude.ai subscription login stops working. [Set up an API key or a cloud account](boat-chat/README.md#claude-cli). You can save the Anthropic key in Boat Chat **Settings** or the Control Panel.
- **Clearer problems.** Lookups cannot be turned on while the saved service is missing its API key. **Trips & jobs** says in plain words when it cannot read Signal K for AIS.
- **Automations with approval (off by default).** Boat Chat can propose one Home Assistant automation. You approve it in the Control Panel. **No heater is allowed** until you choose it under [Allowed heaters](docs/BOAT_CHAT.md#allowed-heaters), new in 0.22.0. If the service stops, a heater it runs should turn off within about 4 minutes, if Home Assistant is running. Check that it has. You get no heat. With Home Assistant or the Pi down, nothing can switch a heater off. Any rule on a temperature sensor is treated as a heater. The run count restarts after 5 minutes off, names are not proof of what a switch powers, and a welded relay or wrong sensor is not detected. An automation that cannot be removed is given up with `sudo vesselstackctl agent-write forget ID` after cutting the power at the breaker. A heater automation is deleted only if its switch then reads off; otherwise it stays and, without a permit, tells the switch to turn off whenever it reads on, while Home Assistant is running and the automation is enabled and unchanged. A heater restored from a backup gets no permit until you reset it. Never tested on a real heater, Home Assistant installation or Pi. [What it can change, how to turn it on, verify and roll back](docs/BOAT_CHAT.md#approved-home-assistant-changes). [New in 0.22.0](CHANGELOG.md#heater-safety): a temperature rule that was not filed as a heater is removed only after its switch reads off. A reset is refused unless the switch reads off. The Control Panel does not stop or restart Home Assistant, stop or restart everything, or update while a heater is not confirmed off, unless you tick that you checked it. Backup, Apply and the command line are not held. Heater alarms repeat every 15 minutes while they hold.
- **The proposal store and root.** [New in 0.22.0](CHANGELOG.md#security-the-proposal-store-is-no-longer-opened-as-root): `vesselstackctl agent-write`, restore and the installer read and change the write service's live proposal store as the account that owns its folder, and do not follow a link there. A restore or rollback still copies and renames the store as root, and handles the copy from the backup after checking it. Before, someone who already controlled that account could make root delete or change other files; 0.21.1 has this through `agent-write forget`. A store that is a link, or that the account cannot read, counts as unreadable: heaters are not treated as confirmed off. A restore writes the store's temporary copy in `/var/lib`. If `/var/lib/vesselstack-agent-write` is its own mount or bind mount, restore says so and changes nothing. It also stops, with nothing moved, when the store is not a file. A backed-up store that holds anything VesselStack did not create, or in which a heater does not stay latched, is set aside as damaged. Verify with `tests/test-agent-write-linux.sh` and `tests/test-lifecycle.sh` as root in disposable Linux containers (the second must be allowed to mount); `sudo vesselstackctl doctor` only checks that the service runs. To roll back, restore the pre-update backup; the older release has the problem again.
- **Owner-data import and approved changes.** Boat Chat and Telegram pause while owner data is copied, then start again even after a failure. If the approved agent-write service was already active, a failed copy starts it before the chat services. An inactive service stays inactive. Verify the order with the installer test suite.
- **Connected-app test wording.** The tools socket test now expects the "may have been sent" sentence. Test only.
- **A test that failed when run alone.** `tests/run-python.sh -k test_propose_approve_and_undo` now registers its own boat tools. Test setup only; nothing changes on a boat.
- **Operational impact, verify and rollback.** Each topic above gives them. All changes are listed in the changelog for [0.21.1](CHANGELOG.md#0211---2026-12-29) and [0.22.0](CHANGELOG.md#0220---2026-12-30).

### Connecting your own AI app (unreleased)

An AI app on your own computer (Claude Code or Codex CLI) can read the boat through MCP. It is off by default.
Turn it on in the Control Panel (**Connect your AI**, **Your own AI app**) or on the command line.

```bash
sudo vesselstackctl agent-mcp enable            # read-only; --propose, --local (no tailnet), --with-lookups
sudo vesselstackctl agent client add laptop     # shows the access key once, with the two client commands
sudo vesselstackctl agent-mcp status
sudo vesselstackctl agent client revoke --all
sudo vesselstackctl agent-mcp disable
```

- **Control Panel routes.** `GET /api/agent/mcp` needs sign-in. `POST /api/agent/mcp/add` and turning access on
  (`/switch` to `read` or `propose`) need sign-in, a same-origin `Origin` header, the trusted secure Control Panel or
  a browser on the boat computer, and your passphrase (boat code). `/revoke` and turning off need an `Origin` header
  and a connection that may approve changes. A new key is in one reply only and is never logged or stored by the panel.
  Changing the Control Panel passphrase now removes every connected app; if that fails, the change stands and you
  are told how to remove them.
- **Control Panel section.** **Connect your AI** gains **Your own AI app**, below **Changes**: what leaves the boat
  and to whom, the state and address, **Turn off** / **Read only** / **Let apps propose changes**, the connected apps
  each with its created, expiry and last-used times, **Remove** and **Remove all apps**, and **Add an app** (30, 90 or 365 days). The key appears once with Claude
  Code and Codex commands that keep it out of your shell history, and is cleared when you leave the page. A session that ends also clears it. Claude
  Desktop, ChatGPT and websites are not supported. Keep the app's permission prompts on. A proposal expires after
  15 minutes and is approved on the boat, not from away.
- **Saved settings are not followed through links.** A failed `enable --with-lookups` puts Boat Chat's saved settings
  back without following a link its service account may have planted; if it cannot, it says so. The Control Panel
  refuses a link or anything but a plain file there, and never waits on a FIFO. A file with a second hard link is
  read, and saving leaves the other name unchanged, as in 0.22.1. `vesselstackctl agent-mcp` is stricter with such a
  file: it reads Boat lookups as off, and `enable --with-lookups` changes nothing. Remove the extra link. The
  adapter's own files must be plain files with one name.
- **Turning Boat lookups on for apps.** No AI service needs to be saved. `agent-mcp enable --with-lookups`, or the
  unticked box **Also turn on Boat lookups** shown when lookups are too low, raises the setting to what you asked for
  through the normal settings path. It records agreement for no AI service, so Boat Chat's own hosted AI stays
  paused until you agree there. Going from read to propose keeps an agreement you already gave. `disable` leaves
  lookups on and says so. The wizard does not set connected apps.
- **What leaves the boat.** When an app holding a key asks, the boat sends it what Boat lookups returns, within the
  privacy limits for a cloud AI service, and the app passes that to the company behind it. Boat lookups must be on;
  VesselStack changes that setting only when you ask it to, as below. A proposal changes nothing until you approve it. A connected app
  follows Boat lookups but not Boat Chat's pause for lookups agreed for a different AI service: turning connected
  apps on is its own agreement.
- **Publishing.** Your tailnet only, `tailscale serve` on port 8791, never Funnel and never `tailscale serve reset`.
  If anything else already uses port 8791, `enable` refuses. Only the handler VesselStack recorded in
  `/var/lib/vesselstack/agent-mcp-serve` is ever removed. A failed or interrupted `enable` puts the earlier state back
  and says what is left if it cannot, including a Boat Chat that was not running before.
- **The port is never free while the address is published.** systemd holds `127.0.0.1:8791`
  (`vesselstack-agent-mcp.socket`) and hands it to the adapter, which may create Unix sockets only and so cannot
  open a TCP connection to anything. A crashed, restarting or stopped adapter leaves the port held: a client waits
  or times out and never reaches another program. Neither unit has a start or trigger limit, because hitting one
  would close the socket; a failing adapter is retried every 10 seconds. The socket starts before `tailscaled`.
- **The order of turning off.** `disable`, `remote disable`, uninstall and restore remove the tailnet handler and
  confirm it is gone before the port is given back. If that cannot be confirmed the port stays held, the mode is
  off everywhere, no key is changed, the command exits non-zero and names what to run:
  `sudo tailscale serve --https=8791 off && sudo vesselstackctl agent-mcp disable`. A restore then does not start.
  If Tailscale has been removed altogether, `disable` says which record file to delete first. Uninstall deletes the
  keys first: if Tailscale cannot be asked it warns and gives the port back (the keys work nowhere), and if the
  handler is known to be still there it keeps the two units, holds the port and prints the finishing command. With
  `--purge-data` the adapter's code and account are still removed; the socket needs neither and keeps the port.
- **If something goes wrong.** `status` and `doctor` report a port that is not held and name `agent-mcp disable`.
  A failed switch that had to remove an address says so instead of saying nothing changed.
  A failed `enable` never publishes or keeps an address the socket does not hold.
- **Interrupted publishing and renames.** The intent is recorded before `tailscale serve`, so `disable` or `enable`
  can finish after a power cut. After a tailnet rename, `enable` removes the old handler and publishes the new name.
  If Tailscale will not remove it: rename the machine back in the Tailscale admin console, run
  `sudo vesselstackctl agent-mcp disable`, then rename again. This was tested with a stand-in, not a real rename.
- **Restore** also writes this computer's adapter account number into Boat Chat's unit, not the backup's.
- **Stops and backups.** `stop`, `restart` and backups stop the service with Boat Chat and bring it back, and a
  backup leaves a service that was not running stopped. The socket stays up, so a request made meanwhile starts the
  adapter again; with Boat Chat stopped it can only answer with an error. After `remote disable`, or a restore that
  rolled back, the mode stays on without a tailnet address: `status` then shows it as local only,
  and, when the port is no longer held, says to run `enable` again.
- **When keys stop working.** `access strict`, any change or removal of the Control Panel passphrase or boat code
  (the panel, `passphrase set|set-hash|clear|generate`, `access`), a restore (which also leaves connected apps off)
  and uninstall remove the keys. `remote disable` removes the tailnet address. Backups never hold keys.
- **A removal that did not finish.** While `/var/lib/vesselstack-agent-mcp-clients/apps-to-be-removed` exists no key
  works and none can be added. The next `vesselstackctl` command that changes something, or the Control Panel
  starting, finishes it; `sudo vesselstackctl agent client revoke --all` does it at once. The passphrase change
  stands either way; a command whose removal failed says so and exits non-zero (5 for `passphrase`). Boat Chat's own
  passphrase alone removes nothing. `passphrase set-hash` with `--if-unset` before the scope no longer crashes after
  storing.
- **Updates.** An update keeps the mode, the keys and the address. Updating from 0.22.1 or earlier, it stays off.
- **Uninstall** (with or without `--purge-data`) stops and removes the service and deletes both
  `/var/lib/vesselstack-agent-mcp-clients` and `/var/lib/vesselstack-agent-mcp`. It refuses a symlinked or mounted
  folder, and exits non-zero if something could not be removed. `agent client` commands do not follow a symlinked
  store either.
- **What is installed.** The adapter (`agent-mcp/`, MCP over HTTP on `127.0.0.1:8791` only), its systemd unit
  `vesselstack-agent-mcp.service` and `vesselstack-agent-mcp.socket`, not enabled and not started, its own account `vesselstack-agent` with no other
  group, and the root-owned folder `/var/lib/vesselstack-agent-mcp-clients` for the list of connected apps. Nothing new is downloaded.
- **Switch.** `AGENT_MCP_MODE` is `off` until `agent-mcp enable`. The installer keeps the installed value, ignores the one in its input file,
  and never enables, stops or restarts the socket, so a reinstall keeps the port held. It removes the unit's socket settings from `config/boat-chat.env`, which would
  otherwise override them. A reinstall or update keeps the mode, the list of apps and the host names.
- **A connected app is always treated as a hosted service**, also when Boat Chat's own model runs on the boat. Lookup
  results and lookup errors sent to it go through the 0.22.1 privacy filter. The limits of that filter apply here
  too. Instructions and tool descriptions are fixed text shipped with VesselStack.
- **Stand-in ids.** A sensor or switch whose id would be redacted is listed under a stand-in id. It works for the same
  app for one hour after it was last shown. An unknown or expired one is refused: list the entities again. Stand-in ids
  are not stored, so a Boat Chat restart forgets them. Their numbers then start at a random point, so an old one is
  almost always refused, but this is not guaranteed.
- **Refused proposals count.** A sensor or switch that cannot be used gets one reply, whether it exists or not, and
  counts toward the limit of 3 proposals in 15 minutes and 6 in an hour, shared by all apps.
- **Privacy and limits.** Boat lookups use the same privacy filter as a hosted AI service and never exceed the Boat
  lookups setting: the stricter of the two is checked on every request, so **Read** there means no proposals.
  Document search uses full text only and never loads the optional embedding model. InfluxDB queries end by the
  call's time limit, and a partial reply is an error. A proposal whose outcome is unknown is reported as "may have
  been sent": check the Control Panel before asking again. Token expiry never counts time backwards; after the
  boat's clock was set wrong, removing all connected apps clears that.
- **Impact.** Boat Chat's unit gains the folder for its tools socket and two settings; it starts as before if the
  account or folder is missing. With the mode off, no socket is opened and port 8791 is not used.
- **Limits.** Connections that have not signed in are capped apart, and the oldest makes way for a new one.
  Lookups wait a few seconds for a free place. A request body may be chunked (64 KiB, no trailers). Protocol
  versions `2025-11-25` and `2025-06-18` are offered. Connected apps use the change service one request at a
  time, and their slow sources do not pause Boat Chat's own lookups. Two lookups run at once, so several
  asked together succeed only while each takes about 2 seconds or less.
- **Verify.** `sudo vesselstackctl agent-mcp status`; `sudo vesselstackctl doctor` warns when it is on and not
  running. In a checkout, run `tests/run-python.sh -k test_agent_mcp` (includes the restore steps),
  `-k test_agent_tools_socket` and `node tests/test_control_panel_ui.cjs`, and
  `tests/test-agent-mcp-ctl.sh` as root in a disposable Linux container with no network (it includes the Control
  Panel routes against the real controller). It uses the real
  controller, helper and adapter with a fake systemd and tailscale: it is not a test against a real tailnet. `tests/test-agent-mcp-linux.sh` runs the adapter, Boat
  Chat and the change service under separate accounts with a stand-in Home Assistant and Signal K. CI runs both.
  `tests/test-agent-mcp-systemd.sh` (root, `VESSELSTACK_SYSTEMD_AGENT_MCP_TEST=true`, a throwaway Linux machine)
  is written to check on a real systemd that the units verify, the socket holds the port through `kill -9`, quick
  failures and missing code, the adapter cannot open TCP or read `config/` or the data folder, and Boat Chat's unit
  starts without the adapter's group. CI is set up to run it; **it has not run yet**, so none of this is proven.
- **Roll back.** Run `sudo vesselstackctl agent-mcp disable` **before** installing an older release. If you did not,
  remove the handler with `sudo tailscale serve --https=8791 off` and the service with
  `sudo systemctl disable --now vesselstack-agent-mcp.socket vesselstack-agent-mcp.service`.

## What it looks like

The examples below use fictional data. The [documentation pictures](VALIDATION.md#documentation-pictures) show 0.20.0, except the setup wizard, which is from an earlier release.

![Control Panel Home for a fictional boat: nothing needs attention, with a battery reading and backup status](docs/images/control-panel-home.png)

The browser setup wizard takes you through three questions and a review. The data step starts with your intended outcome: verify a first reading, use an existing Signal K server, use existing Home Assistant sensors, prepare NMEA 2000, or connect instruments later. These choices guide the review; NMEA 2000 remains an explicit opt-in. You can refresh the tab without losing your answers. Enter passphrases again after a refresh. Access uses one radio group for **Secure phone access**, **This computer only**, or **Custom network access**: the custom choice keeps the existing dashboard and local panel settings, while secure phone access explicitly enables the HTTPS gateway for certificate-verified boat Wi-Fi access. Custom values and technical Signal K choices remain available without changing their original setting IDs. On a phone, the [installation commands](docs/INSTALLATION.md) indent wrapped lines so you can see where each command starts.

When the wizard runs on a boat computer, it checks `http://127.0.0.1:3000/signalk` for a genuine Signal K `endpoints.v1` discovery document. On a fresh setup, a verified server is offered and preselected as **Use your existing Signal K server**, but you can edit the choice. Saved answers and explicit choices always win. The check is bounded and sends no credentials. For an existing server, enter its base address, such as `http://127.0.0.1:3000`, without a trailing `/signalk/v1/api` path. The installer also normalizes a trailing slash or the root `/signalk` discovery suffix to the base URL it stores. To use a server on another computer, select the existing-server option and enter its reachable address manually. Discovery never changes a saved configuration or an explicit choice, and unattended installs skip discovery.

Installer errors for this check omit the configured URL.

In Boat Chat, open **Sources and reading times** to check an answer against your instruments.

<p>
  <img src="docs/images/wizard-resume.png" width="320" alt="VesselStack setup wizard">
  <img src="docs/images/boat-chat-phone-dark.png" width="320" alt="Boat Chat Overview on a phone with fictional readings">
</p>

[See the instrument display editor and preview](docs/images/control-panel-display-preview.png)

## Quick start

1. [Choose your hardware](docs/BOM.md). Start with a Raspberry Pi 4 or 5 running 64-bit Raspberry Pi OS, or a supported Debian computer.
2. Follow the [getting started guide](docs/GETTING_STARTED.md) at the dock. Install VesselStack, choose whether you are checking a first reading now or connecting sources later, and [create your owner accounts](docs/GETTING_STARTED.md#finish-setup) before joining a shared network.
3. Open the Control Panel and [check your first genuine reading](docs/GETTING_STARTED.md#see-your-first-genuine-reading). Installation being complete does not mean boat data is live: compare the value, units, source and observation time with your instrument. If you have no instruments yet, the panel says so and leaves the next action with you.

The Control Panel and terminal wizard accept length and beam in decimal feet by default, or metres when you choose Metric. The `BOAT_LOA_M` and `BOAT_BEAM_M` settings in env files and `--set` always use metres. To verify, switch units and back in Settings. Your saved dimensions stay the same.

Boat Chat converts known Home Assistant readings to your preferred units, honours explicit units in history questions and compares port and starboard readings in the same unit. Conversion is presentation-only: source values and labels remain unchanged in stored readings.

Boat Chat history counts only your own boat. It reads the InfluxDB points that the Signal K plugin marks with `self` = `true`, plus pitch, roll and yaw, which the plugin never marks. **Operational impact:** there is no migration. Answers do not change where only your boat is recorded. If your Signal K server also records other vessels, such as AIS targets, they are no longer mixed in. Home Assistant history is not affected. `scripts/cruise-efficiency.py` follows the same rule. To verify, ask for your speed over ground for yesterday and compare it with your instruments or log. To roll back, restore the pre-update backup; the installer refuses downgrades.

The optional [Home Assistant starter](docs/REFERENCE.md#starter-sensors-and-dashboard-ha-setup) is off by default. Start with `sudo vesselstackctl ha-setup plan` to preview the actual dashboard views. Add `--json` for scripts. Boat shows a compact comfort summary when readings exist, a coverage count that points to System when readings are missing, and a primary battery value that falls back from charge to voltage. System lists live coverage gaps and gives the setup command when no core readings are configured. Battery detail stays in Energy & comfort rather than being duplicated in Aboard. Apply only when the preview is right with `sudo vesselstackctl ha-setup apply`. Use `sudo vesselstackctl ha-setup status` to check generated files and `sudo vesselstackctl ha-setup remove` to remove the managed setup. Engine status says running when any valid RPM is above 300, otherwise it needs every configured engine RPM. Fuel totals, endurance and range stay unavailable when their inputs are incomplete, invalid or negative. The map shows a position only while it is fresh. Keep independent marine instruments and alarms available.

**Pair a phone.** In easy sign-in you can simply type the boat code once on each device ([daily use](docs/CONTROL_PANEL.md#daily-use-and-sign-in-modes)). You can also use the Control Panel or `sudo vesselstackctl panel-link` to create [pairing links](docs/CONTROL_PANEL.md#pair-a-phone-link-or-qr-code) for the Control Panel or Boat Chat. If your Pi uses the Linux service manager systemd 256 or later, use `sudo vesselstackctl panel-link --for chat` on releases affected by the Boat Chat pairing issue fixed in 0.14.0.

**Use a custom network name.** By default, both apps reject addresses found only through a name lookup. Add the custom name to `CONTROL_PANEL_ALLOWED_HOSTS` or `BOAT_CHAT_ALLOWED_HOSTS` in the matching settings file. This does not add the name to pairing links. The [0.14.0 notes](CHANGELOG.md#0140---2026-12-16) cover startup, `/etc/hosts` and how buttons fit on small screens.

## VesselStack and VesselTwin

VesselStack shows what is happening on your boat now. VesselTwin keeps your boat's long-term record. VesselTwin for Signal K sends the readings you choose from one to the other. Each works alone, and VesselStack never needs a VesselTwin account.

**Know your boat.**

Sending is off by default. A managed Signal K installation can preload the plugin when available. Pairing alone sends no readings. Follow the [optional connection guide](docs/VESSELTWIN.md) to turn on **Send readings to VesselTwin** and choose what to share. Update an existing plugin through the Signal K Appstore.

## Documentation

Run `tests/test-distribution.sh` and `tests/test-lifecycle.sh` in an isolated
Linux environment. Run the distribution check with ShellCheck 0.11.0 and no
severity override or exclusions, so it reports the same notes as CI. The lifecycle test checks that a failed backup leaves no
partial archive or checksum. `tests/test_ctl_lowfixes.py` checks which archives
and receipts pruning removes, and that copies without this computer's receipt are
left alone.

[Get started](docs/GETTING_STARTED.md) · [Browse the docs](docs/README.md)

| I want to… | Guide |
| --- | --- |
| Choose hardware and install VesselStack | [Hardware](docs/BOM.md) · [Installation](docs/INSTALLATION.md) |
| Connect instruments and set up dashboards | [Control Panel](docs/CONTROL_PANEL.md) · [Instrument displays](docs/DISPLAYS.md) |
| Use Boat Chat and Home Assistant | [Boat Chat](docs/BOAT_CHAT.md) · [Home Assistant setup](docs/REFERENCE.md#home-assistant) |
| Update, back up, or recover an installation | [Updates and rollback](docs/UPDATING.md) · [Deployment](docs/DEPLOYMENT.md) |
| Understand network access and remote connections | [Network guidance](docs/NETWORK.md) |
| Design new features: concepts, stores, units and open decisions | [Ontology](docs/ONTOLOGY.md) |
| Review the design to connect your own AI to Boat Chat (lookups and approved changes are available as opt-ins) | [Boat Chat AI agents design](docs/superpowers/specs/2026-12-23-boat-chat-ai-agents-design.md) |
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
The CI `test` job may run for up to 75 minutes; see
[Developer validation](docs/REFERENCE.md#developer-validation).

Preview delivery to an existing older Pi without connecting to it. With no
action flag, the helper verifies the stable release and makes no SSH connection:

```bash
./scripts/deliver.py deploy vX.Y.Z HOST
```

For the 0.15.0 replacement path, the signed stable target is commit
`0461383b5c9dbf6fd7cf26dc6a0755505363a29b` and the only accepted known
candidate is commit `ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b`. Use a
pre-trusted SSH key and host alias. A candidate preview still makes no SSH
connection:

```bash
./scripts/deliver.py deploy v0.15.0 PI_ALIAS --replace-candidate ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b
```

Use `--check-host` for an explicit, read-only host check. It uses one strict
non-interactive SSH invocation with host-key checking and `sudo -n`; it does not
change the Pi. The guard checks the installed candidate's bundled files, active
`vesselstackctl` controller and Control Panel, and refuses unknown file drift,
a no-op, or a downgrade. It accepts the candidate controller or the one exact
watchdog-patched controller hash `97b4674775d0efbfdb18185f8bb87f48cf26a69af369ef25263389e54cb9bf7d`, approved for this transition. It also requires
`VESSELSTACK_BACKUP` to be a mounted `/media/NAME` or `/mnt/NAME` directory on a
different filesystem. An unmounted or system-disk fallback is refused.

```bash
./scripts/deliver.py deploy v0.15.0 PI_ALIAS --replace-candidate ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b --check-host
```

Only after explicit authorization, substitute `--apply` for `--check-host`,
retaining `--replace-candidate` and the full candidate SHA. The same checks run again
under the lifecycle lock. The existing updater then makes and verifies its
automatic backup on the mounted external filesystem before replacing files;
VesselStack services and readings are unavailable during the maintenance
window. It verifies the installed version, health with
`sudo vesselstackctl doctor --wait 180`, and the post-update files. If it fails,
stop, keep the named staging and prior verified backup, and follow
[Updates and rollback](docs/UPDATING.md) to restore that backup; do not retry
blindly. There is no generic force flag.

```bash
./scripts/deliver.py deploy v0.15.0 PI_ALIAS --replace-candidate ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b --apply
```

For the older stable-update flow, omit `--replace-candidate`; this remains the
explicitly authorized mutation path:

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
