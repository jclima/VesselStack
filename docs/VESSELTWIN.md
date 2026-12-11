# Optional VesselTwin connection

VesselStack is the onboard system for monitoring, automation, local history, and
Boat Chat. [VesselTwin](https://www.vesseltwin.io/) is a separate service for your
long-term boat record: service, manuals, parts, photos, and expenses.
[See how the tools fit together](https://www.vesseltwin.io/connected-boat).
Managed Docker and native installs preload the separate VesselTwin Signal K
plugin by default, but the connection remains opt-in.

If you choose to connect them, the supported path is the separate
[VesselTwin Signal K plugin](https://github.com/jclima/signalk-vesseltwin). It
can send selected sensor values from your Signal K server to your VesselTwin
account. Pairing is optional, and pairing by itself does not send readings.

## Before you install anything

Managed Docker and native installs preload the pinned `signalk-vesseltwin`
0.3.0 package by default (0.2.4 in 0.11.1 and 0.12.0, 0.2.3 before 0.11.1) when the optional npm archive is available; from 0.11.1 an unavailable archive is a warning, not an installer failure. Preloading the package does not enable the plugin,
pair the account, or send readings. An existing copy of the plugin is never
overwritten, so a boat that already has the plugin keeps its version; update it
from the Signal K Appstore. If a re-run of the installer newly preloads the
plugin into a running Docker Signal K container, the installer restarts that
container so the plugin loads. The preload also lists the plugin under
`dependencies` in `signalk/package.json` (created if missing, other keys kept),
because a later `npm install --save` from the Signal K Appstore removes
packages that file does not list. Existing mode is untouched;
`SIGNALK_VESSELTWIN_PRELOAD=false` skips future preloads without uninstalling.
Offline Docker installs reuse a valid existing plugin; from 0.11.1, if preload
is enabled and the plugin is missing, the installer warns and continues without
the plugin and retries on the next online install or update (0.11.0 and earlier
fail before mutation). Native Signal K is
unsupported offline. Disable the plugin itself separately in Signal K's Plugin
Config UI.

Check the account and rollout first:

- You need a VesselTwin account and a plan that includes the Signal K
  integration. In the current rollout this is normally the Owner Pro plan, but
  buying a plan alone is not a guarantee that the integration is enabled for
  your account.
- Sign up or check your account at the [VesselTwin home page](https://www.vesseltwin.io/).
  Use the home page rather than bookmarking a direct signup route.
- In VesselTwin, open **Settings > Integrations > Signal K**. If that entry is not
  available there, stop and ask about access before installing the plugin.
- The upstream plugin currently requires **Node.js 20.3 or newer** and a
  **Signal K 2.x** server. Those are upstream requirements, not a promise that
  every Signal K version pinned by a VesselStack image is supported. Check the
  [plugin's current requirements](https://github.com/jclima/signalk-vesseltwin#requirements)
  before upgrading a managed installation.

For existing Signal K mode, do not assume that the Signal K Appstore listing is
present immediately. If it is not listed, use the upstream installation
instructions and identify the configuration directory used by your actual
Signal K service first. Managed
roots, containers, and mounted volumes differ. Do not blindly run an npm
install in `~/.signalk`; back up the Signal K administrator configuration before
changing it. VesselStack's existing install and first-boot guidance is in
[INSTALLATION.md](INSTALLATION.md) and [GETTING_STARTED.md](GETTING_STARTED.md).

## How the connection works

```mermaid
flowchart LR
    A[Onboard instruments] --> B[Signal K server]
    B --> L[VesselStack local views\nautomation + history]
    B --> C{VesselTwin plugin\nmaster + category switches}
    C -->|selected readings only\noutbound HTTPS| D[VesselTwin]
    D --> E[Owner maps and confirms\neach channel]
    E --> F[Optional maintenance\nrecord history]
    C -. pairing/status metadata\nand credential .-> D
```

The plugin sends selected engine or generator hours, battery voltage or state
of charge, and tank level or volume. It does not provide remote equipment
control, and it does not require inbound port forwarding: communication is
outbound HTTPS from Signal K.

Pairing and status still involve a network connection, pairing metadata, and a
stored credential. Before readings are enabled, no sensor readings are sent.
The plugin's closed reading allowlist does not read or upload position tracks,
AIS, MMSI, call signs, vessel or crew names, or free text. Treat the plugin data
directory and administrator account as private.

## Owner setup

Do this while safely alongside, with Signal K security enabled and an
administrator session open.

1. Install the plugin if the VesselStack installer did not preload it: in the
   Signal K admin UI, open **Appstore**, search for **VesselTwin**, choose
   **Install**, and restart Signal K.
2. Open **Server > Plugin Config**, enable **VesselTwin**, and save. Preloading
   or installing never enables the plugin, so this step applies to everyone.
3. Open **Webapps > VesselTwin** and choose **Pair**. The page shows a link and
   a short code. Open the link, sign in to VesselTwin, enter the code, choose
   the boat, and approve it. The code expires after 10 minutes; choose
   **Try again** if it does.
4. Wait for the page to say **Paired with …**. Pairing alone sends no readings.
5. Return to **Server > Plugin Config > VesselTwin**. Turn on the master switch
   **Send readings to VesselTwin**, then explicitly choose the categories you
   want. Engine/generator hours, battery readings, and tank levels are off by
   default.
6. For each category, choose **All instances** or **Only the ids listed below**.
   Prefer the narrow list when you know which engine, battery bank, or tank you
   want. Instance ids are the names Signal K uses in its paths: `main` for
   `propulsion.main.runTime`, `house` for `electrical.batteries.house.voltage`,
   and `fuel.0` for `tanks.fuel.0.currentLevel` (tank type, a dot, then the tank
   id). A list with no valid entries records nothing for that category. Save
   the settings.
7. In VesselTwin, open the boat **Details > Sensor channels** panel. Map each
   channel to the proper equipment or boat-level meter. For an engine or
   generator runtime channel, compare the sensor value with the current physical
   hour-meter reading. If they differ, explicitly choose the offset you want;
   the plugin does not calibrate it automatically. Then choose **Confirm**. A
   transmitted value is not written to the maintenance record until you
   complete this step.

After you save, the plugin's status line reads `Sending is on; waiting for
readings from Signal K.` until the first reading is recorded, and `Sending
readings to VesselTwin.` after that. The first readings go out a few minutes
after the plugin starts, then at most as often as the send interval you
configured (once a day by default). Signal K keeps current values in memory
only, so after a restart a reading appears once the device sends a value again;
engine hours, for example, show up the next time the engine runs.

Signal K must publish a current runtime sample before the plugin can send an
engine or generator channel. That sample is separate from the owner's physical
gauge/hour-meter baseline: Signal K supplies the channel value, and the owner
confirms the real-world starting reading in VesselTwin.

| Setting | What it controls | Safe starting choice |
|---|---|---|
| Send readings to VesselTwin | Master permission for all reading uploads | Off until paired and ready to send selected readings |
| Engine and generator hours | Runtime-hour channels | Enable only the engines/generators you recognize |
| Battery readings | Voltage and state of charge | Select the intended bank(s) |
| Tank levels | Level and volume | Select the intended tank(s) |
| Record from | All instances or named Signal K instance ids | Named ids when possible |

The default behavior is periodic record collection, not a live VesselTwin
dashboard mirror. The upstream plugin documents a bounded local waiting queue:
while sending is enabled, values are retained for up to seven days or 50,000
readings, with the oldest dropped first. Turning sending off or unpairing clears
waiting values, so do not describe this as unlimited offline storage. VesselStack's local
monitoring, automation, and history can continue when the internet is down if
those local services are configured; the cloud connection cannot.

## Reaching the admin page

Open the Signal K admin UI on the boat network at `http://<boat-host>:3000`, or
from elsewhere through an SSH tunnel:

```sh
ssh -L 3000:127.0.0.1:3000 <user>@<boat-host>
```

then browse to `http://localhost:3000`. Open **Webapps > VesselTwin** from that
same admin UI tab: the plugin rejects requests that come from other sites or
through a proxy that rewrites the address.

The plugin documents its pairing page as admin-only when Signal K security is
enabled. If Signal K security is off, anyone on the boat network can open the
page, see the code, and pair, so turn security on first. In a throwaway test of
Signal K 2.27.0 with security enabled and read-only access allowed, anonymous
requests to the plugin's routes were refused (HTTP 401) while the read-only API
answered; that test did not cover the logged-in administrator flow.

## Privacy and disconnecting

The integration is outbound-only. It does not open an inbound port and does not
control equipment. Pairing credentials are created during pairing and stored by
the plugin in its private data directory with restrictive permissions; do not
paste credentials into plugin settings, tickets, or chat.

To disconnect, choose **Unpair** in **Webapps > VesselTwin** and confirm. That
removes the local connection, but it does not revoke the connection shown in
VesselTwin. Remove or revoke the boat connection there as a separate step.

## Troubleshooting

| What you see | What to check |
|---|---|
| The Appstore has no VesselTwin entry | Confirm Signal K and Node requirements, then follow the [upstream install instructions](https://github.com/jclima/signalk-vesseltwin#install) for the actual managed configuration directory. |
| Pairing is unavailable or account access is denied | Recheck **Settings > Integrations > Signal K** and the account plan/rollout. A paid plan does not by itself prove access is enabled. |
| It says paired, but no readings arrive | Confirm the master switch, the desired category switches, and the instance filters. Pairing alone sends nothing. |
| A new engine, battery, or tank is missing | Check that Signal K is publishing a current value under a selected instance id, then save the plugin settings and wait for the next value. |
| Values arrive but are not in the record | Open **Sensor channels** in VesselTwin, map each channel to equipment, and **Confirm** it. |
| Status says to update the plugin | VesselTwin no longer supports this plugin version. Update VesselTwin in the Signal K Appstore and restart Signal K; queued readings are kept. |
| Status says "Can't reach VesselTwin right now. The plugin will keep trying." | A network problem or VesselTwin is down. Check the boat's internet connection; the plugin retries by itself and queued readings are kept for up to 7 days. |
| It stopped after a restart | Check the Signal K plugin status and wait briefly for the next instrument value. Verify Signal K's clock, network, and the account connection before re-pairing. |
| You want to stop sending temporarily | Turn off **Send readings to VesselTwin** and save. Remember that queued waiting values are cleared when sending is off. |

## Replaying CAN logs

Turn **Send readings to VesselTwin** off before replaying `candump` logs onto
`vcan0`, or the old values upload as current readings.

## About this guide

Use the upstream [signalk-vesseltwin GitHub repository](https://github.com/jclima/signalk-vesseltwin)
and the [VesselTwin home page](https://www.vesseltwin.io/) for current
requirements and behavior. Appstore listing and account availability may vary;
verify the first reading in a safe lab or dockside session before relying on
the connection aboard.
