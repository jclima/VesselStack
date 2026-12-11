# VesselStack

**See what’s happening on your boat from one place.**

VesselStack brings instrument readings, dashboards, and automation together on a Raspberry Pi you control. Check your boat from a phone on the local network, even when internet access drops.

[Get started](docs/GETTING_STARTED.md) · [Download stable v0.12.0](https://github.com/jclima/VesselStack/releases/tag/v0.12.0) · [Try the v0.13.0 pre-release](https://github.com/jclima/VesselStack/releases/tag/v0.13.0) · [Browse the docs](docs/README.md)

![VesselStack Control Panel showing service, backup, and software status and the Check boat data action](docs/images/control-panel-home.png)

## What you can do

- **See the readings that matter.** Bring in data from Signal K, compatible NMEA 2000 and NMEA 0183 instruments, or Home Assistant. Pin battery voltage or generator hours to your onboard dashboard.
- **Find out what changed.** See recent observations and what needs attention. Use Boat Chat to ask about your boat’s recorded data.
- **Set up your boat computer from one place.** Follow the setup wizard, check that a source is reporting, and manage backups and updates in the Control Panel. Preview layouts for supported instrument displays before sending them to the screen.

VesselStack is an open-source project from the maker of VesselTwin. The core tools run onboard. You choose whether to connect external services, including the [optional VesselTwin integration](docs/VESSELTWIN.md).

## What it looks like

The setup wizard saves your place if you refresh the tab. In Boat Chat, open **Sources and reading times** to see the source readings and their observation times when available. Boat Chat keeps boat coordinates available to models on the boat and explains when a hosted answer needs location context. The screenshots show Sea Glass (Yanmar 3YM20), a sample boat. Fresh managed Signal K installs can preload VesselTwin for Signal K 0.3.0. Update an existing plugin through the Signal K Appstore.

<p>
  <img src="docs/images/wizard-resume.png" width="320" alt="Setup wizard resumed at the vessel name step with the draft name still filled in">
  <img src="docs/images/boat-chat-phone-dark.png" width="320" alt="Boat Chat on a phone with sample readings and the Open Home Assistant action">
</p>

[See the instrument display editor and preview](docs/images/control-panel-display-preview.png)

## Quick start

Start with a Raspberry Pi running 64-bit Raspberry Pi OS or Debian. Use the [getting started guide](docs/GETTING_STARTED.md) to install VesselStack, open the Control Panel, and check your first reading.

## Documentation

| I want to… | Guide |
| --- | --- |
| Choose hardware and install VesselStack | [Hardware](docs/BOM.md) · [Installation](docs/INSTALLATION.md) |
| Connect instruments and set up dashboards | [Control Panel](docs/CONTROL_PANEL.md) · [Instrument displays](docs/DISPLAYS.md) |
| Use Boat Chat and Home Assistant | [Boat Chat](docs/BOAT_CHAT.md) · [Home Assistant setup](docs/REFERENCE.md#home-assistant) |
| Update, back up, or recover an installation | [Updates and rollback](docs/UPDATING.md) · [Deployment](docs/DEPLOYMENT.md) |
| Look up commands, settings, or troubleshooting | [Technical reference](docs/REFERENCE.md) · [Documentation index](docs/README.md) |
| Write documentation, or use the VesselStack name, icon or colours | [Brand, family tokens and writing rules](brand/README.md) |

Release changes and validation status are in the [changelog](CHANGELOG.md).

## License and security

[Apache License 2.0](LICENSE) · [Security policy](SECURITY.md) · [Contributing](CONTRIBUTING.md)

Use independent marine instruments and alarms for navigation and safety.
