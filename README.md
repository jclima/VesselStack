![VesselStack banner](brand/github-banner.png)

# VesselStack

**See what’s happening on your boat from one place.**

VesselStack brings instrument readings, dashboards, and automation together on a Raspberry Pi you control. Check your boat from a phone on the local network, even when internet access drops. VesselStack is not a chartplotter.

[Get started](docs/GETTING_STARTED.md) · [Download v0.14.1](https://github.com/jclima/VesselStack/releases/tag/v0.14.1) · [Browse the docs](docs/README.md)

VesselStack 0.14.1 is the current release (GitHub Latest). Read the [release notes](CHANGELOG.md#0141---2026-12-16) and [upgrade checks](docs/UPDATING.md#upgrading-to-0141) before updating. Labels in older releases may differ. Version 0.14.0 fixes Control Panel Boat Chat pairing on systemd 256 or later. On older releases, use `sudo vesselstackctl panel-link --for chat`.

![Control Panel Home](docs/images/control-panel-home.png)

## What you can do

- **Check your boat.** Home in the Control Panel shows your latest boat reading. Open **Boat data** to connect a source or check for a reading.
- **Ask about your readings.** On the boat, Boat Chat shows the readings it used and their times. It tells you if a time is missing or no readings were used. [Telegram answers](boat-chat/README.md#telegram-bot) are less detailed.
- **Read the safety limit.** Boat Chat's About dialog keeps the VesselStack safety statement word for word when the page title uses your boat name.
- **Manage your boat computer.** Back up your settings, install updates and preview instrument displays in the Control Panel.
- **Update one component (experimental).** Wait for the next VesselStack release to get the version tested with the rest of the stack. If you need a newer version sooner, read the [limits, update steps and recovery instructions](docs/UPDATING.md#update-one-component-experimental) before choosing **Update version…**. VesselStack checks your backup folder before downloading the image. By default, an unmounted drive stops the update. Mount it at the shown path or change the backup folder in **Settings**. On Home, the buttons on a system card wrap onto a second row when they do not fit.

VesselStack shows what is happening on your boat now. VesselTwin keeps your boat's long-term record. VesselTwin for Signal K sends the readings you choose from one to the other. Each works alone, and VesselStack never needs a VesselTwin account.

**Know your boat.**

Read the [optional connection guide](docs/VESSELTWIN.md) to set up the plugin. Fresh managed Signal K installs can preload it; update an existing plugin through the Signal K Appstore.

## What it looks like

The setup wizard takes you through three questions and a review. You can refresh the tab without losing your answers. Enter passphrases again after a refresh. On a phone, the [installation commands](docs/INSTALLATION.md) indent wrapped lines so you can see where each command starts.

In Boat Chat, open **Sources and reading times** to check an answer against your instruments. The examples below use fictional data.

<p>
  <img src="docs/images/wizard-resume.png" width="320" alt="VesselStack setup wizard">
  <img src="docs/images/boat-chat-phone-dark.png" width="320" alt="Boat Chat on a phone">
</p>

[See the instrument display editor and preview](docs/images/control-panel-display-preview.png)

## Quick start

Start with a Raspberry Pi running 64-bit Raspberry Pi OS or Debian. Use the [getting started guide](docs/GETTING_STARTED.md) to install VesselStack, open the Control Panel, and check your first reading.

The Control Panel, Boat Chat and the setup wizard start without waiting for a reverse DNS lookup. The Control Panel and Boat Chat check host names without DNS. Both the Control Panel and `sudo vesselstackctl panel-link` now create [pairing links](docs/CONTROL_PANEL.md#pair-a-phone-link-or-qr-code) for either app without DNS.

By default, both apps now reject addresses found only by the name resolver. These addresses no longer appear in pairing links. One example is an `/etc/hosts` entry for an IP address the boat computer does not have. For a custom name, add it to `CONTROL_PANEL_ALLOWED_HOSTS` or `BOAT_CHAT_ALLOWED_HOSTS` in the matching settings file.

## Documentation

| I want to… | Guide |
| --- | --- |
| Choose hardware and install VesselStack | [Hardware](docs/BOM.md) · [Installation](docs/INSTALLATION.md) |
| Connect instruments and set up dashboards | [Control Panel](docs/CONTROL_PANEL.md) · [Instrument displays](docs/DISPLAYS.md) |
| Use Boat Chat and Home Assistant | [Boat Chat](docs/BOAT_CHAT.md) · [Home Assistant setup](docs/REFERENCE.md#home-assistant) |
| Update, back up, or recover an installation | [Updates and rollback](docs/UPDATING.md) · [Deployment](docs/DEPLOYMENT.md) |
| Look up commands, settings, or troubleshooting | [Technical reference](docs/REFERENCE.md) · [Documentation index](docs/README.md) |
| Write documentation, or use the VesselStack name, icon or colours | [Brand, family tokens and writing rules](brand/README.md) |

Read the [changelog](CHANGELOG.md) and [validation notes](VALIDATION.md).

## License and security

[Apache License 2.0](LICENSE) · [Security policy](SECURITY.md) · [Contributing](CONTRIBUTING.md)

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.
