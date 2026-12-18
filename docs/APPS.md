# Manage your apps

Open **Apps** in the [Control Panel](CONTROL_PANEL.md). On a phone, find Settings, Displays, Updates and Maintenance under **More**.

**Installed** shows what you use now. Apps that need attention appear first. Choose **Open** to use an app, or **Details** to see how to reach it, what it stores and what you can change. If you use a private connection to the Control Panel, other apps may need their own connection. **Home → Systems** still includes the background services.

**App Store** works without internet. Search by name or task, such as “charts” or “automations”. The catalog comes with your copy of VesselStack. Browsing it does not download software. Check the label below the app name. **Disabled · data saved** means you can enable the app again with its existing data. **Status unknown** means VesselStack could not verify its state. Enabling an app may require internet.

| Light mode | Dark mode |
| --- | --- |
| ![App Store on a phone](images/apps-light.png) | ![App Store on a phone in dark mode](images/apps-dark.png) |

*Fictional example on a phone. The available apps depend on what you already use.*

## Secure app access

![Installed apps on the secure Control Panel with fictional example data](images/apps-secure.png)

In **Settings → Secure app access**, choose **Set up secure access** and a trusted boat-side address. Set a Control Panel passphrase first. Use a private boat network. Anyone who can sign in to the panel can administer this computer. Keep the passphrase and pairing codes with the owner.

1. Join the boat’s Wi-Fi. Choose **Set up this device** to open the address ending in `:9442/`. This page only offers instructions and a public certificate. Never enter a password there.
2. Use a separate trusted connection to transfer or inspect the certificate. Before trusting it, view its SHA-256 fingerprint in your device’s certificate details and compare every pair with the value in Settings viewed through a trusted connection to the boat computer. An HTTP setup page alone cannot verify the certificate. If the code differs or you cannot check it, stop.
3. Follow the steps for your device. On iPhone or iPad, [enable trust in Settings](https://support.apple.com/en-us/102390) after installing the verified profile. Open the secure panel link ending in `.local:9443/`. If your browser warns about the certificate, stop and recheck the address, trust settings and time on both devices.
4. Within 15 minutes, bookmark the new HTTPS panel, sign in and choose **Keep secure access**. Enter the current Control Panel passphrase. The original HTTP panel remains available and unencrypted. Keep it available until the new panel works, or use it to choose **Cancel setup** or **Turn off secure access**.
5. In the secure panel choose **Apps → App Store → Dockge → Install**. Explicitly allow Dockge’s full control of the boat computer and enter the current panel passphrase. Create Dockge’s separate first administrator account immediately. When access expires, reopen the app from Apps.
6. Check access with the boat’s internet disconnected. Sign out from the panel and reload the app to confirm access ends. Sign out of each app too on shared devices. Apps may keep their own saved credentials or cached pages.

### Installation and network details

- The default is off. The Control Panel flow prepares the gateway without rerunning the full installer. The full installer mode remains separate and unchanged. For a manual full-mode install, set `SECURE_APP_ACCESS=true` and `CONTROL_PANEL_HOST=127.0.0.1`, set a panel passphrase and use the normal installer with `--start`. Read the network and integration caveats below before doing so. Keep a stable Wi-Fi address using a router reservation. If there are several private addresses set `SECURE_APP_BIND` to the boat-side IPv4 address. Leave `SECURE_APP_PREFIX` empty for a permanent generated name. An SSH tunnel remains available without reinstalling.
- Allow local name discovery (mDNS) between devices on that Wi-Fi. Guest isolation or an untrusted firewall interface can block access. Do not forward ports through a router. Existing Tailscale and other separately configured routes are independent. App launch is available on the secure local panel.
- Secure setup reserves ports 9442 and 9443 for the gateway. When the firewall is enabled, it excludes the untrusted address from the secure-access allow-list. Keep another trusted way into the boat computer while changing firewall settings.
- Online setup downloads the pinned Go gateway builder and uses Avahi. For offline installation, prepare and load the [offline bundle](UPDATING.md) with `--with-gateway` and optionally `--with-apps`. Use Docker Engine 28 or later. Preinstall `avahi-daemon`, `avahi-utils` and `nftables`. Run the bundle loader before leaving coverage. It verifies the pinned builder even when Docker drops its name on import. Running the gateway needs no cloud service. Third-party apps may have online features.
- **Full installer mode only** changes the panel and managed web ports to loopback. Old direct dashboard URLs, Homepage shortcuts and affected LAN integrations may stop working. Check data feeds and MQTT clients after changing network presets. VesselStack blocks direct Home Assistant access on port 8123 even when Home Assistant manages its own HTTP settings. For managed Signal K, VesselStack blocks direct network access to TCP port 3000 on IPv4 and IPv6. The host and the VesselStack container network can still connect. Check chartplotters, plugins and other clients before enabling this mode. Instruments that connect directly to port 3000 will lose access. Use the Settings flow for private apps if you depend on these connections. External Signal K servers stay outside the gateway. MQTT and Node Exporter have no interactive launch. A conflicting Home Assistant web configuration or a version with UI-managed HTTP settings can prevent secure setup. The installer preserves owner settings.
- Each local web app has its own HTTPS name. A single-use ticket expires after 30 seconds. Access lasts up to one hour or ten minutes for Dockge. Device revocation is checked on requests and every 20 seconds on live connections. Restarting the panel clears grants. The gateway runs under a dedicated, non-login service account with no Docker socket. The signing key remains root-only under `/etc/vesselstack-gateway`. The daily timer renews the server certificate. Keep the boat computer’s clock correct.
- Run `sudo vesselstackctl doctor` for full-mode checks. For this private mode, verify with `systemctl status vesselstack-gateway.service vesselstack-gateway-renew.timer` and check actual listeners with `sudo ss -lnt`. Verify direct app ports are private from another device. For Settings rollback, choose **Turn off secure access** in the original panel and remove the trust profile from each device. Check that the two gateway ports close. The local signing identity is retained for re-enabling and stays outside stack backups. After replacing the computer, remove old trust and verify the new certificate. To undo full installer mode, turn its setting off, rerun installation and restore the desired network access explicitly.

## Add an app

1. Select **App Store**. Choose **Details** to check the requirements.
2. Choose **Enable** for a built-in app or **Install** for a new Uptime Kuma installation. Apps that need special hardware or a choice of data source take you to **Settings** instead.
3. Review the access, download and service changes. Cancel if you rely on a service that will pause. If you have unsaved changes, finish or discard them in Settings first.
4. Confirm once. If you lose the connection, return to Apps and check the current state before trying again.

**Running** means the service has started. Open it and check that it responds. For a stopped app, try **Start**. Under **Details → Manage app**, **Stop** pauses the app and **Disable** keeps it off across restarts. Your saved data stays on the boat computer. **Enable** brings it back. Some apps offer only a subset of these controls.

**Operational impact**

- Enabling or disabling a built-in service uses the existing VesselStack settings. Disabling InfluxDB can leave gaps in recorded history. Check the effect on automations before stopping Home Assistant or Mosquitto.
- Node-RED is off by default. **Enable** makes a verified backup that pauses managed services, then runs the installer with the saved settings. This can restart other services and needs internet. Do this dockside. The editor can run code. Leave it private. See [Node-RED setup](REFERENCE.md#node-red-optional) for credentials and access. Disabling it also uses the backup and installer.
- **Details** samples resource use on demand. Missing values stay blank. Recent events summarize recognized problems from up to 80 log lines in the last 10 minutes, limited to 64 KiB. They never show the original log lines. A restart count covers the current container only. Check **Home → Systems** and **Maintenance** if a service still fails.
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

Dockge lets you create your own Docker Compose projects. Anyone who controls Dockge can control the whole boat computer through the Docker socket, including VesselStack settings and data. A separate folder helps avoid mistakes but provides no security isolation. Use a separate host if you need isolation. Do not import VesselStack’s generated Compose project, run custom projects during managed changes to the same resources, or share administrator access.

The catalog may show the pinned Dockge version even when it is not installed. In the secure panel choose **App Store → Dockge → Install**, explicitly allow full control and enter the current Control Panel passphrase. Create Dockge’s separate first administrator account immediately. Use the CLI command below only as an optional fallback. Disabling Dockge from **Details → Manage app** removes its managed container but keeps its saved data. Custom projects continue separately and need their own stop and backup steps.

```sh
sudo vesselstackctl apps dockge enable --accept-host-access
```

With secure access, select **Open** on Dockge, confirm your panel passphrase and create the first administrator account. For the optional SSH fallback, run the following command on your computer.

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

Use `sudo vesselstackctl apps list --json` or `sudo vesselstackctl apps status --json` on the boat computer. Confirm that the private ports are reachable through the tunnel, that a new browser must sign in and that the ports are unreachable directly from the boat network. Test backup and recovery with disposable data first. VesselStack has not verified these add-ons on a boat or a physical Raspberry Pi.

**Rollback**

Disable Uptime Kuma from Details. For Dockge run `sudo vesselstackctl apps dockge disable`. Verify the service is disabled and its private port is closed. Stop and remove custom projects separately when you no longer need them.

## Command line

Use `sudo vesselstackctl apps plan ID ACTION --json` to preview a change. Use `add` or `remove` for a core app, Node-RED or Uptime Kuma. Uptime Kuma also accepts `start`, `stop` and `restart`. Review the items and resolve any blockers. Run `sudo vesselstackctl apps apply ID ACTION --plan-id HASH` with the returned `plan_id`. A changed plan needs a new review. The controller accepts only known app IDs and actions.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.
