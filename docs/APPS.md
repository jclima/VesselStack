# Manage your apps

Open **Apps** in the [Control Panel](CONTROL_PANEL.md). On a phone, find Settings, Displays, Updates and Repair under **More**.

**Installed** shows what you use now. Apps that need attention appear first. Choose **Open** to use an app, or **Details** to see how to reach it, what it stores and what you can change. If you use a private connection to the Control Panel, other apps may need their own connection. Background services without an app card are listed under **Other services** on the same page.

**App Store** works without internet. Search by name or task, such as “charts” or “automations”. The catalog comes with your copy of VesselStack. Browsing it does not download software. Enabling an app may require internet.

| Light mode | Dark mode |
| --- | --- |
| <img src="images/apps-light.png" width="390" alt="App Store on a phone listing Node-RED, Uptime Kuma and AIS-catcher under Available"> | <img src="images/apps-dark.png" width="390" alt="App Store on a phone in dark mode listing Node-RED, Uptime Kuma and AIS-catcher under Available"> |

*Fictional example on a phone. The available apps depend on what you already use.*

## Secure app access

![Installed apps on the secure Control Panel, each running with an Open button where it has a web page; fictional example data](images/apps-secure.png)

Choose **Secure app access** in the setup wizard, or open **Apps → Set up secure app access** or **Settings → Secure app access** on an existing installation. Set a Control Panel passphrase before preparing it. Use a private boat network: anyone who can sign in to the panel can administer this computer. Keep the passphrase and pairing codes with the owner.

Direct connections to managed Signal K on TCP 3000 block preparation and activation. Verify that offline instruments will still work before proceeding.

1. In Settings choose a detected private Wi-Fi address and **Prepare secure access**. Preparation creates a temporary HTTPS setup link for 30 minutes; it does not activate the gateway or send a password over HTTP. Cancel it if the address or mode is wrong.
2. Join the boat’s Wi-Fi. Scan the QR code shown in Settings, or enter its setup address ending in `:9442/`. This page only offers setup instructions and a public certificate. Never enter a password there.
3. Download the certificate. Before trusting it, independently compare its SHA-256 fingerprint with the trusted boat computer console:
   ```bash
   sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout -sha256 -fingerprint
   ```
   Compare every pair. If the code differs or you cannot check it, stop. Ask the installer to transfer the certificate directly instead.
4. Follow the steps for your device. On iPhone or iPad, [enable trust in Settings](https://support.apple.com/en-us/102390) after installing the verified profile. Open the secure panel link ending in `.local:9443/`. If your browser warns about the certificate, stop and recheck the address, trust settings and time on both devices.
5. Return to the HTTPS Settings link, enter the current Control Panel passphrase and acknowledge the managed Signal K warning when applicable. **Enable secure app access** applies saved settings and restarts the stack; use Apps for Home Assistant and other managed web pages from then on. Reopen the same secure URL after the boat computer returns.
6. Bookmark the panel. Sign in and choose **Apps → Installed → Open**. An app may ask you to create its own first account. Give it a different password. Dockge also asks for your current panel passphrase. When access expires, reopen the app from Apps.
7. Check access with the boat’s internet disconnected. Sign out from the panel and reload the app to confirm access ends. Sign out of each app too on shared devices. Apps may keep their own saved credentials or cached pages.

### Installation and network details

For guided offline activation and recovery, see the [Control Panel instructions](CONTROL_PANEL.md#enable-secure-app-access-from-an-existing-installation).

- The default is off. For a manual install set `SECURE_APP_ACCESS=true` and `CONTROL_PANEL_HOST=127.0.0.1`, set a panel passphrase and use the normal installer with `--start`. Keep a stable Wi-Fi address using a router reservation. If there are several private addresses set `SECURE_APP_BIND` to the boat-side IPv4 address. Leave `SECURE_APP_PREFIX` empty for a permanent generated name. Rerun setup after an address change.
- Allow local name discovery (mDNS) between devices on that Wi-Fi. Guest isolation or an untrusted firewall interface can block access. Do not forward ports through a router. Existing Tailscale and other separately configured routes are independent. App launch is available on the secure local panel.
- Online installation uses the pinned Go builder image and Avahi. For offline installation, prepare and load the [offline bundle](UPDATING.md) with `--with-gateway` and optionally `--with-apps`. Use Docker Engine 28 or later. Preinstall `avahi-daemon`, `avahi-utils` and `nftables`. Run the bundle loader before leaving coverage. It verifies the pinned builder even when Docker drops its name on import. Running the gateway needs no cloud service. Third-party apps may have online features.
- The panel and managed web ports use loopback. Old direct dashboard URLs, Homepage shortcuts and affected LAN integrations may stop working. Check data feeds and MQTT clients after changing network presets. VesselStack blocks direct Home Assistant access on port 8123 even when Home Assistant manages its own HTTP settings. For managed Signal K, VesselStack blocks direct network access to TCP port 3000 on IPv4 and IPv6. Active clients may be disconnected; idle clients can fail later when they reconnect, so check chartplotters, plugins and other clients before enabling. The host and the VesselStack container network can still connect. External Signal K servers stay outside the gateway and are unaffected. Keep managed mode off if you depend on direct port-3000 access. MQTT and Node Exporter have no interactive launch. A conflicting Home Assistant web configuration or a version with UI-managed HTTP settings can prevent secure setup. The installer preserves owner settings.
- Enabling applies all saved settings and restarts the stack. Home Assistant’s direct LAN page closes and may need its integration or bookmark updated; its data remains local. Do not start activation while relying on an uninterrupted dashboard or instrument session.
- Each local web app has its own HTTPS name. A single-use ticket expires after 30 seconds. Access lasts up to one hour or ten minutes for Dockge. Device revocation is checked on requests and every 20 seconds on live connections. Restarting the panel clears grants. The gateway runs under a dedicated, non-login service account with no Docker socket. The signing key remains root-only under `/etc/vesselstack-gateway`. The daily timer renews the server certificate. Keep the boat computer’s clock correct.
- Run `sudo vesselstackctl doctor` to check HTTPS and the active port rules. Verify with `systemctl status vesselstack-gateway.service vesselstack-gateway-renew.timer` and check actual listeners with `sudo ss -lnt`. Verify direct app ports are private from another device. If activation fails, reconnect to the panel after the restart and use the last verified backup or rerun the installer with the saved configuration. To roll back, set `SECURE_APP_ACCESS=false`, rerun the normal installer with `--start`, and remove the trust profile from each device. Check that ports 9442 and 9443 close. The local signing identity is retained for re-enabling and stays outside stack backups. After replacing the computer, remove old trust and verify the new certificate. Restore any desired network access explicitly.

## Add an app

1. Select **App Store**. Choose **Details** to check the requirements.
2. Choose **Enable** for a built-in app or **Install** for a new Uptime Kuma installation. Apps that need special hardware or a choice of data source take you to **Settings** instead.
3. Review the access, download and service changes. Cancel if you rely on a service that will pause. If you have unsaved changes, finish or discard them in Settings first.
4. Confirm once. If you lose the connection, return to Apps and check the current state before trying again.

**Running** means the service has started. Open it and check that it responds. For a stopped app, try **Start**. Under **Details → Manage app**, **Stop** pauses the app and **Disable** keeps it off across restarts. Your saved data stays on the boat computer. **Enable** brings it back. Some apps offer only a subset of these controls.

**Operational impact**

- Enabling or disabling a built-in service uses the existing VesselStack settings. Disabling InfluxDB can leave gaps in recorded history. Check the effect on automations before stopping Home Assistant or Mosquitto.
- Node-RED is off by default. **Enable** makes a verified backup that pauses managed services, then runs the installer with the saved settings. This can restart other services and needs internet. Do this dockside. The editor can run code. Leave it private. See [Node-RED setup](REFERENCE.md#node-red-optional) for credentials and access. Disabling it also uses the backup and installer.
- **Details** samples resource use on demand. Missing values stay blank. Recent events summarize recognized problems from up to 80 log lines in the last 10 minutes, limited to 64 KiB. They never show the original log lines. A restart count covers the current container only. Check the service under **Apps** and use **Repair** if it still fails.
- The safest way to update is through **Updates**. [Updating one component](UPDATING.md#update-one-component-experimental) is experimental. Do not roll an older image over data a newer version has converted.

**Verify**

After a change, check the app in Installed. Open a chart or dashboard and confirm that fresh readings arrive. Reopen Apps after restarting the boat computer to check what stayed enabled.

**Rollback**

Disable a newly added app or re-enable a disabled one. For a failed Node-RED change, check the operation details for the backup path. [Restore instructions](UPDATING.md) apply to the whole boat computer. A restore discards changes and readings made since that backup.

## Private add-ons

Uptime Kuma and Dockge are off by default. You can use VesselStack without them. Both require Docker Engine 28 or later because [older releases could expose a local port to nearby computers](https://docs.docker.com/engine/network/port-publishing/). Both use separate accounts. A Control Panel sign-in does not sign you in to either app. Use only on a computer whose local users you trust. Arrange the private connection before setup and claim the first account immediately.

**Uptime Kuma** checks services you choose. It is an optional monitor, not a marine alarm. Choose **App Store → Uptime Kuma → Install**. With secure access, choose **Open** and follow database and account setup. For the optional SSH fallback, replace `USER` and `HOST` with the login and address of your boat computer. Keep this terminal open.

```sh
ssh -N -L 3001:127.0.0.1:3001 USER@HOST
```

Open [Uptime Kuma on this device](http://127.0.0.1:3001), create an administrator account and add your first monitor. Choose an address the monitor can reach. Inside the monitor, `localhost` means its own container. It has no access to the Docker socket. If you only need the built-in service status, use Home.

**Dockge for administrators**

This installation flow is included in 0.17.0.

Dockge lets you create your own Docker Compose projects. Anyone who controls Dockge can control the whole boat computer through the Docker socket, including VesselStack settings and data. A separate folder helps avoid mistakes but provides no security isolation. Use a separate host if you need isolation. Do not import VesselStack’s generated Compose project, run custom projects during managed changes to the same resources, or share administrator access.

If Dockge shows “This stack is not managed by Dockge”, open **Control Panel → [Containers](CONTROL_PANEL.md#containers)** to see the individual services. Keep the VesselStack projects under VesselStack’s control so updates and recovery work as expected.

With secure app access ready, use **Apps → App Store → Advanced → Dockge → Details → Install**. The Control Panel asks for the current panel passphrase and an explicit, unchecked consent: **I allow Dockge to control the whole boat computer.** If the install action is unavailable, follow the secure app access guidance above and set a panel passphrase under **Settings → Sign-in**. No SSH tunnel is needed for this flow. VesselStack requires Docker Engine 28 or later and the verified Dockge image; include Dockge in an offline bundle before leaving internet coverage.

When installation succeeds, select **Set up Dockge**. Dockge opens through the secure gateway so its native first-run screen can create the first administrator. Use a new password that is different from the Control Panel password. If you close the tab or the handoff is interrupted, return to **Apps → Installed → Dockge → Open** and enter the panel passphrase again.

For the optional SSH fallback on an older 0.16.0 (or earlier) installation, run the following command on your computer.

```sh
ssh -N -L 5001:127.0.0.1:5001 USER@HOST
```

Open [Dockge on this device](http://127.0.0.1:5001), claim the first administrator account and use a unique password. Keep the direct Dockge port private. Do not publish it through an additional proxy or remote access. Keep custom projects under `/var/lib/vesselstack-custom-stacks`. Keep custom storage outside both `VESSELSTACK_ROOT` and `VESSELSTACK_DATA`.

**Operational impact**

- Add-ons use private ports 3001 and 5001. Neither gets a public Homepage link. Starting all services only starts existing stopped add-ons that were enabled. Disabling Dockge leaves your custom projects running.
- Managed add-on state is in `VESSELSTACK_DATA/apps`. Backups pause running managed add-ons and resume that selection. After an interruption use `sudo vesselstackctl resume`. A backup can fail if another container has the managed folders mounted.
- Custom projects and their volumes require separate backups. Stop writes first. Export each database with its own tool, copy the project definitions, private environment files and bind-mounted data to protected storage, and back up named volumes separately. Restore to an isolated host and verify the data before relying on a copy.
- Restoring VesselStack removes the managed add-on containers before replacing their data. Review the restored data and explicitly enable each add-on again, including after an interrupted restore. Uninstall removes managed add-on containers. Purging data also deletes their managed state.
- The optional images are pinned to Uptime Kuma 2.5.13 and Dockge 1.5.0. For an [offline bundle](UPDATING.md), add `--with-apps` to `scripts/prepare-offline-bundle.sh`. Use `--list --with-apps` to inspect the image list. Load and verify the bundle before leaving internet coverage. The loader checks each release pin against the local Docker store. If a required image is missing or mismatched, use a matching verified bundle before setup.

**Verify**

Use **Apps → Installed → Open** from a trusted boat-network device and confirm that a new browser must sign in. Confirm that the private ports are unreachable directly from the boat network. The CLI checks remain available with `sudo vesselstackctl apps list --json` and `sudo vesselstackctl apps status --json`. Test backup and recovery with disposable data first.

**Rollback**

Disable Uptime Kuma from Details. For Dockge run `sudo vesselstackctl apps dockge disable`. Verify the service is disabled and its private port is closed. Stop and remove custom projects separately when you no longer need them.

## Command line

Use `sudo vesselstackctl apps plan ID ACTION --json` to preview a change. Use `add` or `remove` for a core app, Node-RED or Uptime Kuma. Uptime Kuma also accepts `start`, `stop` and `restart`. Review the items and resolve any blockers. Run `sudo vesselstackctl apps apply ID ACTION --plan-id HASH` with the returned `plan_id`. A changed plan needs a new review. The controller accepts only known app IDs and actions.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.
