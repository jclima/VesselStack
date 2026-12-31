# VesselStack documentation

Use this page as the short map. VesselStack is self-hosted: your boat data and
credentials stay on the Pi unless you separately configure an integration or a
Boat Chat provider that sends data elsewhere.

VesselStack shows what is happening on your boat now. VesselTwin keeps your boat's long-term record. VesselTwin for Signal K sends the readings you choose from one to the other. Each works alone, and VesselStack never needs a VesselTwin account.

## Start here

- [Getting started](GETTING_STARTED.md): prerequisites, first boot, SSH access,
  local addresses, tokens, and the difference between a lab Pi and a boat Pi.
- [Hardware bill of materials](BOM.md): the reference Pi, storage, power,
  enclosure, network, and NMEA 2000 interface choices.
- [End-to-end installation](INSTALLATION.md): assemble, configure, verify, and
  recover a new installation.

## Choose a task

| I want to… | Read |
|---|---|
| Install on a new Pi | [BOM](BOM.md) → [Installation](INSTALLATION.md) |
| Install on an existing Pi | [Getting started](GETTING_STARTED.md) → [Installation](INSTALLATION.md) |
| Stage releases in a home lab | [Deployment](DEPLOYMENT.md) |
| Carry an update to an offline boat | [Deployment: offline path](DEPLOYMENT.md#simple-path-one-command) |
| Understand every setting and command | [Technical reference](REFERENCE.md#4-configure-the-vessel) |
| Use or secure the Control Panel (tab-by-tab tour, backups, updates, recovery) | [Control Panel](CONTROL_PANEL.md) |
| Sign in with a passphrase or pair a phone; token rotation, limits and rollback | [Control Panel: Sign in](CONTROL_PANEL.md#sign-in), [Sign-in reference](CONTROL_PANEL.md#sign-in-reference) |
| Test the Control Panel on a lab Pi | [Control Panel lab testing](CONTROL_PANEL_TESTING.md) |
| Use Boat Chat, its access and admin codes, units and timezone | [Boat Chat setup](BOAT_CHAT.md), providers in [Boat Chat providers](../boat-chat/README.md) |
| Find the Grafana dashboards or change the Homepage tiles | [Installation: Grafana](INSTALLATION.md#grafana), [Homepage](INSTALLATION.md#homepage-the-front-door) |
| Describe engines, batteries and tanks (boat profile) | [Boat profile](BOAT_PROFILE.md) |
| Understand Boat Chat unit conversion, data age and fuel totals | [Signal K units and data age](BOAT_CHAT.md#signal-k-units-and-data-age), [Fuel totals and power integration](BOAT_CHAT.md#fuel-totals-and-power-integration) |
| Manage MQTT accounts and access lists | [MQTT access control](MQTT.md) |
| Reach dashboards from other devices | [Network access and security](NETWORK.md) |
| Update, roll back, or install offline | [Updating and offline install](UPDATING.md) |
| Verify a signed release tag | [Updating: verify a release tag](UPDATING.md#verify-a-release-tag) |
| Sign and publish a release (1Password key) | [Deployment: release signing](DEPLOYMENT.md#1-release-signing-with-an-ssh-signing-key) |
| Set up ESP32 instrument displays (preview) | [Instrument displays](DISPLAYS.md) |
| Configure Boat Chat providers | [Boat Chat providers](../boat-chat/README.md) |
| Review power sources and instrument-reading coverage | [Power monitoring](../boat-chat/POWER_MONITORING.md) |
| Connect selected readings to VesselTwin | [Optional VesselTwin connection](VESSELTWIN.md) |
| Develop, test, or cut a release | [Development](DEVELOPMENT.md) |
| Design a new entity, store, setting or unit | [Ontology](ONTOLOGY.md) |
| Review the approved Boat Chat AI agents design (lookups and approved changes are in version 0.21.1; local connected apps are built, not released) | [Design](superpowers/specs/2026-12-23-boat-chat-ai-agents-design.md) |
| Connect an AI service, turn on boat lookups and see what leaves the boat (version 0.21.1) | [Boat Chat: AI services and boat lookups](BOAT_CHAT.md#ai-services-and-boat-lookups) |
| Connect Claude Code or Codex CLI to your boat (unreleased, off by default) | [Boat Chat: connect your own AI app](BOAT_CHAT.md#connect-your-own-ai-app), [first-try field check](MCP-FIELD-CHECK.md) |
| Know how the installer and Control Panel share settings | [Development: Shared configuration contract](DEVELOPMENT.md#shared-configuration-contract) |
| Read the complete technical reference | [Technical reference](REFERENCE.md) |
| Pin a battery or generator-hours reading to the Homepage (Equipment tab) | [Control Panel: Equipment](CONTROL_PANEL.md#equipment) |
| Connect a boat data source and check what the boat computer can see (Boat data) | [Control Panel: Boat data](CONTROL_PANEL.md#boat-data) |
| Generate Home Assistant starter sensors, or record its history in InfluxDB (off by default) | [Technical reference: ha-setup](REFERENCE.md#starter-sensors-and-dashboard-ha-setup), [Technical reference: ha-influx](REFERENCE.md#home-assistant-history-in-influxdb-ha-influx) |
| Update to the current stable release or test a pre-release | [Updating](UPDATING.md) · [Release notes](../CHANGELOG.md) |
| Upgrade from 0.6.x or older | [Updating: upgrading from 0.6.x or older](UPDATING.md#upgrading-from-06x-or-older) |
| Get alerts on Telegram (off by default) | [Technical reference: Alerts](REFERENCE.md#alerts) |
| Reach the Control Panel from anywhere with Tailscale (off by default) | [Technical reference: Remote access with Tailscale](REFERENCE.md#remote-access-with-tailscale) |
| Add Node-RED flows (off by default) | [Technical reference: Node-RED](REFERENCE.md#node-red-optional) |
| Add marine essentials: NMEA 0183, KIP, Freeboard-SK, anchor alarm, logbook (off by default) | [Technical reference: Marine essentials](REFERENCE.md#marine-essentials-optional) |
| Back up on a schedule (off by default) | [Technical reference: Scheduled backups](REFERENCE.md#scheduled-backups) |
| Recover from an interrupted restore | [Technical reference: If a restore is interrupted](REFERENCE.md#if-a-restore-is-interrupted) |
| Run the boat computer unattended (watchdog, power, journal size) | [Technical reference: Unattended operation and power](REFERENCE.md#unattended-operation-and-power) |
| Fix an unhealthy service | [Technical reference: Troubleshooting](REFERENCE.md#troubleshooting) and [Installation troubleshooting](INSTALLATION.md#troubleshooting-boat-chat-not-ready-memory-index-empty) |

## Access and privacy in one minute

From another computer on the boat LAN, use the addresses printed by the
installer for Grafana, Home Assistant, and Boat Chat. Retrieve the Boat Chat
token on the Pi when needed; do not paste it into chat, tickets, or the
repository. In the default easy sign-in mode the Control Panel is on the boat network
over plain HTTP: see [Daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes).
When it is limited to the boat computer (strict mode), reach it through an SSH tunnel:

```bash
ssh -L 8780:127.0.0.1:8780 YOUR_USER@BOAT_COMPUTER
```

The tunnel is the recommended default. Panel access from a trusted LAN is opt-in: preview
then run `sudo vesselstackctl panel-access lan`; this changes only the panel bind and
uses unencrypted HTTP on all interfaces. With `VESSELSTACK_FIREWALL_ENABLE=true` the firewall still
drops the panel port on the untrusted interface (default mode always; strict mode unless the port is in
`VESSELSTACK_FIREWALL_ALLOW_TCP`).
Restore the tunnel-only default with `sudo vesselstackctl panel-access local`.

Managed Docker/native Signal K installs preload the plugin by default when its package is available. VesselStack never enables, pairs or authorizes readings for you. See the [connection guide](VESSELTWIN.md) and the [changelog](../CHANGELOG.md) for release history. Review any external Boat Chat provider's network and retention terms before enabling it.

## Troubleshooting

Start with read-only checks: `sudo vesselstackctl status`,
`sudo vesselstackctl doctor`, and `sudo vesselstackctl urls`, followed by the
service logs described in the [technical reference](REFERENCE.md#troubleshooting).
If the Pi is offline, do not expect a new Docker image, Debian package, or
remote AI provider to be available; use the prepared offline bundle and the
deployment rollback instructions. Never troubleshoot by sharing tokens,
MMSIs, call signs, vessel positions, or complete logs publicly.

## Contributing

Read [Development](DEVELOPMENT.md) before changing scripts, services, or
documentation. Keep examples fictional, preserve the README landing page and these reference documents, and
update the relevant documentation with every repository change. VesselStack is
licensed under the [Apache License 2.0](../LICENSE).
