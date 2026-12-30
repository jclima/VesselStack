# Security policy

## Supported versions

Security fixes are provided for the newest published release (the highest version
number, whether or not GitHub marks it Latest or as a pre-release) and for the default
branch. Older releases, including 0.4.x, receive no fixes: update to the newest release.
Pre-release builds may change without compatibility guarantees.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting feature for this repository. If
that feature is unavailable, contact the repository owner privately through
their GitHub profile before disclosing details.

Do not open a public issue containing credentials, API tokens, vessel
positions, remote-access details, or instructions that expose a running boat.
Include the affected version, component, reproduction steps, impact, and any
suggested mitigation. You should receive an acknowledgement within seven days.

## Operational scope

VesselStack is not certified navigation, collision-avoidance, engine-control,
alarm, or life-safety equipment. Operators must retain independent marine
instruments, alarms, and safe operating procedures. Never depend on this
software as the sole source of safety data.

## Administrative surface

The VesselStack Control Panel runs as root so it can coordinate Docker,
systemd, installation, backup, and hardware operations. Do not publish it to the
internet. Protect the token as a root credential and keep the `vesselstackctl` CLI
available as the recovery path.

**Easy sign-in is the default** (from 0.22.0, on new and updated boats; Secure app access
boats stay strict). It trades security for convenience:

- The panel listens over plain HTTP on every network the boat computer joins, including
  marina Wi-Fi and a Tailscale tailnet. The boat code, device tokens and everything sent are
  unencrypted and can be read by anyone able to watch that network.
- Tailscale addresses count as private, so a signed-in device connecting
  directly over the tailnet can use the protected actions below.
- The boat code can be as short as 6 characters (8 if only digits) and also opens Boat Chat. Wrong guesses
  are slowed, and anyone on the network can pause code sign-in for 15 minutes. All signed-in
  devices share one limit for typing the code again, so one device can also pause that for the others.
- Boat Chat never compares a crew member's input with the boat code, except at sign-in. A crew
  passphrase equal to the boat code therefore opens the Control Panel; change it when the panel says so.
- Boat Chat keeps a hash of the boat code. A compromised Boat Chat could crack a short code
  offline, where no sign-in limit applies, and then sign in to the Control Panel.
- Devices stay signed in until 180 days pass without use. A signed-in device on the boat network can
  download and restore backups (the code is asked again), change AI keys and approve
  changes. Backups contain credentials and private data.
- Public addresses are refused. That check does not protect against a proxy or tunnel on
  the boat computer that makes remote callers look local. The optional Home Assistant Boat Chat
  panel is one such path: anyone with Home Assistant access, remote access included, who knows the
  code can use it. See [the panel guide](docs/BOAT_CHAT.md#inline-home-assistant-boat-chat).

Leaving easy sign-in signs every device of the Control Panel and Boat Chat out and cancels
waiting pairing links, because they may have been sent unencrypted. This applies to `access strict`
and to enabling Secure app access on an easy boat. Strict sign-out is a completion gate: if
revocation or Boat Chat passphrase sync fails, the pending marker is retained and the boat does
not claim successful strict activation. Rerun `sudo vesselstackctl access strict`; `devices
revoke-all` alone does not clear the marker. A boat that stays on easy instead signs every
device out before the marker is cleared. Do not delete the marker by hand. A damaged sign-in
file keeps both apps refusing sign-ins; the recovery is in
[the Control Panel guide](docs/CONTROL_PANEL.md#daily-use-and-sign-in-modes).

`access strict` does not rotate the long tokens (`CONTROL_PANEL_TOKEN`,
`BOAT_CHAT_ACCESS_TOKEN`, `BOAT_CHAT_SETTINGS_TOKEN`) or AI keys. If one may have been
read, change it yourself.

Enabling Secure app access does not replace a short boat code: it stays the Control Panel
passphrase of the now strict boat until you change it with
`sudo vesselstackctl passphrase set panel` (12 or more characters).

Choose strict mode (`sudo vesselstackctl access strict`, then
`sudo vesselstackctl panel-access local`) on a network you do not trust, and use an SSH
tunnel, Secure app access or a trusted encrypted VPN. Strict mode listens on the boat
computer only on a new install. Details:
[Daily use and sign-in modes](docs/CONTROL_PANEL.md#daily-use-and-sign-in-modes).

The Control Panel API accepts the generated panel token, or the token of a signed-in
device (paired with a code or signed in with the passphrase). Without either, a caller
can reach only the page's static files, `/health`, `/api/auth/status` (whether a
passphrase is set), passphrase sign-in (`/api/auth/login`) and pairing
(`/api/auth/pair`). `/api/gateway/check` is for the secure gateway and requires its own
secret instead of a sign-in.

Wrong passphrases and pairing codes are slowed per client address: five free attempts,
then a growing wait. Through Secure app access the gateway tells the panel each client's
address, so one guest's wrong attempts do not make everyone else wait. The panel believes
that only from the gateway, uses it only for this wait, and groups IPv6 addresses by /64.
The shared limits remain: wrong passphrases from several addresses can still pause
passphrase sign-in for everyone for 15 minutes; the panel token and already signed-in
devices keep working. During the temporary Secure app access setup preview, gateway
visitors still share one wait.

`GET /api/boat-status` needs a sign-in like other panel reads. The panel asks Boat Chat on
this computer only, with the stored access token, and returns a state, short labels and
reasons, a count and an age. It never returns the position, the token or Boat Chat's raw
answer, and it replaces text that looks like a position, vessel identity or raw error.
That filter is a safeguard, not a guarantee. Missing, malformed or old data is never
reported as clear. It is a summary, not an alarm.

Remote access with Tailscale is off by default. When you enable it, the Control Panel is
published to your tailnet only and a sign-in is still required: the panel token, or a signed-in
device. In easy mode a boat code signs a device in. Tailscale gives every
device in your tailnet a route to the boat computer, so services bound to all interfaces are
reachable too: limit who can reach the boat with Tailscale ACLs. The Node-RED editor (an
optional feature, off by default) requires sign-in and can run code, so keep it on a trusted
LAN or reach it through Tailscale or an SSH tunnel. The Telegram bot token used by Boat Chat
and alerts is a credential stored on the Pi. The `*.pre-restore-*` and
`*.failed-restore-*` folders left by a restore hold a copy of your data including secrets and are
not removed automatically: delete them yourself once the restored system is verified. The restore
journal under `/var/lib/vesselstack/restore/current` is readable by root only and holds a snapshot
of system files while a restore is unfinished: do not delete it by hand, finish it with its
`recover` command (see [If a restore is interrupted](docs/REFERENCE.md#if-a-restore-is-interrupted)). At
boot, the root unit `boot-vesselstack-restore.service` runs that journal's own `recover` command
after an interrupted restore; a restore runs as the root unit `run-vesselstack-restore`.
`/etc/vesselstack-recovery.conf` is read as text and never run.

## Hardening in the current tree

These changes are unit-tested on macOS only. They have not been run on a Raspberry Pi, under real
systemd, with a live firewall or against a real InfluxDB (see [VALIDATION.md](VALIDATION.md)).

- `install.sh`, its preflight and `scripts/migrate.sh` read the settings file with a strict parser
  (`common/env_file.py`) without running it, and a grammar error stops the install before anything is
  changed. The installed settings file is never `source`d: `vesselstack-update`, `vesselstackctl`,
  `vesselstack-firewall`, `scripts/configure-hardware.sh`, `scripts/install-signalk-native.sh` and the
  other helpers read it through the same strict loader (`scripts/lib/env-load.sh` with
  `common/env_file.py`, installed in `/usr/local/libexec/vesselstack/`). Keep it writable by root only
  and limited to plain assignments. Installer inputs for the
  user, the root and data paths, the CAN and untrusted interface names, the AIS device and the AIS image
  are validated, and the data folder has a deny-list of system paths. The installer refuses root as the
  service user.
- The default firewall mode drops new connections on the untrusted interface to
  Grafana, InfluxDB, Prometheus, MQTT, Node-RED, the NMEA 0183 server `10110`, Signal K `3000`, Home Assistant `8123`, Boat Chat and the Control Panel; SSH stays
  open. `VESSELSTACK_FIREWALL_ALLOW_TCP` applies in strict mode only. Connections already open when the
  rules are applied are not cut until they reconnect. AIS-catcher ports follow `VESSELSTACK_WEB_BIND_ADDRESS`.
- The Control Panel starts the commands it runs from a minimal environment, so its tokens do not reach
  child processes. It and Boat Chat close sockets that stall for 15 s. The Control Panel also gives each
  request 30 s in all to arrive and refuses connections beyond 128 at once. Many addresses or repeated
  reconnects can still keep it busy. The sign-in store is always `0600`, and passphrase and pairing
  failures have separate lockout budgets. A new Boat Chat access token saved in the Control Panel needs
  at least 16 characters.
- Boat Chat limits messages to 4,000 characters and history reads to 100 000 rows, requires access for
  `/api/models`, and checks the `Host` name on sign-in, device-credential requests and, in open mode, all
  `/api/*` requests. The Telegram bot checks its allow-list before every command.
- Container logs are capped (10 MB, 3 files) and all ten services run with `no-new-privileges`. Root
  Python helpers run in isolated mode.

## Boat Chat AI services and boat lookups

Unit-tested with fictional data and fake services only. See [what leaves the boat](docs/BOAT_CHAT.md#what-leaves-the-boat-with-lookups).

- **The dispatcher is the boundary, not the model.** Boat Chat registers read-only lookups and one proposal tool, which can only submit a proposal for you to approve. No lookup takes a URL, file path, query language or service name. Arguments are checked against a schema, results are capped, and a failure returns a fixed sentence.
- **Names and document text are untrusted.** Home Assistant names, AIS vessel names and document passages can carry instructions aimed at the model. They are cleaned of control characters and sent as data. A model can still be misled into a wrong answer. It cannot act on the boat through a lookup.
- **Home Assistant token.** Use a non-admin Home Assistant user for `HOME_ASSISTANT_TOKEN`. That limits configuration changes. It does not stop the token from switching devices. The protection is that no lookup exposes a service call.
- **API keys.** In easy mode the **Connect your AI** page takes and tests keys from a device signed in on a private network, unencrypted. In strict mode it does so only on the boat computer or through the trusted secure Control Panel. Boat Chat's connection test answers only this computer. Boat Chat's own `POST /api/settings` still accepts changes, keys included, from any address that sends the admin code, and plain HTTP does not encrypt it. For privacy, use strict mode with the secure panel or the boat computer itself for keys. Saved keys are never shown again.
- **Consent is per service and checked at use.** A changed service or address, or a backup you have not agreed to, gets no lookups.
- **Answers without lookups follow the same privacy rules.** Every request to a hosted model is filtered before it leaves the boat, and the home port and registration fields are removed. If Home Assistant or Signal K cannot be read, readings, documents and earlier messages are not sent. See [answers without lookups](docs/BOAT_CHAT.md#answers-without-lookups).
- **Filters are not complete.** Free text can hold places, names and personal details that no filter recognises.

## Approved Home Assistant changes

Off by default. Unit-tested with fictional data and a fake Home Assistant. Never tested on a real heater, Home Assistant installation or Pi. **No heater is allowed by default.** See [the full description](docs/BOAT_CHAT.md#approved-home-assistant-changes).

- **Who can change anything.** A separate service, running as its own user, holds the Home Assistant administrator token and accepts approval only from root (the Control Panel and `vesselstackctl`). Boat Chat can only submit a proposal and read its status. There is no approve tool.
- **Any paired Control Panel device is an administrator** and can approve. A heater approval also needs your passphrase (the boat code in easy mode). In easy mode approval works from a signed-in device on a private network over unencrypted HTTP. Pair only devices you trust.
- **What is applied is what you read.** Approval carries hashes of the proposal and the card. The service writes the automation itself; model text reaches it only as the checked short name.
- **The token** is in a root-only file, not in settings, logs or backups.
- **Home Assistant user tokens.** An ordinary (non-administrator) token, including the one Boat Chat holds, can still switch devices and turn automations off. No model tool can. Turning changes on is refused while Boat Chat holds an administrator token.
- **Loss of control.** If the write service stops, its heaters should turn off within about 4 minutes, if Home Assistant is running; check that they have. There is no heat. If Home Assistant or the Pi is down, nothing here can switch a heater off. A heater needs its own thermostat and over-temperature cut-off, and its relay's power-on state must be off.
- **Refused loads are matched by name.** A badly named pump or other load can pass that check, and a sensor's name does not prove where it is. You confirm what each switch powers. Automations that use a device, area, label, scene or script are not checked for the same switch.
- **Not detected:** a welded relay, or a sensor that reads wrong. The run count restarts after 5 minutes off. A relay's power-on state must be off.
- **Who can change the allowed heaters.** Only root, over the write service's socket. Boat Chat's account is refused. The Control Panel runs as root; to allow, it requires a signed-in request with an Origin header, through Secure app access or from a browser on the boat computer, and your passphrase (the boat code in easy mode). An SSH tunnel or a program on the boat computer counts as local, but still needs sign-in and the code. Anything already running as root can change the list without them.
- **Easy sign-in connection rule.** In easy mode, a signed-in device on ordinary boat Wi-Fi can approve a proposal but cannot allow a heater. Turning on Secure app access switches the boat to strict sign-in. Stopping needs sign-in but no passphrase, over the same connections as other changes.
- **Where the list lives.** `/var/lib/vesselstack-agent-write/allowed-heaters.json`, mode `0600`, in the write service's own `0700` folder. It is not in backups.
- **A compromised write service** can rewrite the list and ignore it, and it holds the Home Assistant administrator token, so it can switch anything Home Assistant can.
- **A compromised Home Assistant**, or anyone who administers it, can switch heaters directly, change what a switch id or name points to, and report a false device. The device check and name screening are no defence against that.
- **Origin is untrusted.** Boat Chat's list of values you did not give can only add a warning to the card.
- **Socket.** Its directory is `0750` with Boat Chat's group; the write service gets no extra group. `agent-write forget` is command line only, not a socket operation. It deletes a heater automation only when its switch reads off; a kept one has no permit and tells the switch to turn off whenever it reads on, while Home Assistant is running and the automation is enabled and unchanged.
- **A damaged proposal list in a backup.** The restore replaces it with an empty one. No heater gets a permit, and you review the automations in Home Assistant.

## Known open limitations

- **First-run owner accounts.** Signal K (Docker mode) and Home Assistant accounts are not created for
  you: whoever opens either first becomes its owner. After `install.sh --start` the installer checks,
  read-only, whether either still has no owner and prints a WARNING with the address to open (for native
  Signal K only a reminder); it also warns when Signal K has no security enabled, because then anyone on
  the network can change settings. `sudo vesselstackctl doctor` reports FAIL until both are claimed.
  Run `sudo vesselstackctl claim` (add `--wait` to re-check every 10 s) and create both accounts from a
  trusted device before you connect the boat to a shared network. VesselStack never creates these
  accounts.
- **Equipment feed addresses.** The Control Panel's Equipment tab sends the Home Assistant token and the Signal K read token only
  to an IP address written in canonical form or to `localhost` (as `127.0.0.1`) in a loopback or private network; host names and
  non-canonical forms are refused and nothing is resolved, so a name cannot redirect a token (DNS rebinding). It asks Signal K only
  for the battery and propulsion subtrees and three instrument leaves, never the position or MMSI.
- **Signal K read token.** With Signal K security on, VesselStack reads with one device token
  (`SIGNALK_READ_TOKEN`, a secret in `vesselstack.env`, rendered to `boat-chat.env`, `nodered.env` and the
  displays bridge). Signal K does not enforce the permission requested: the owner must approve it as
  **Read Only**. It reads the whole data model, including position and AIS, so treat it like the InfluxDB
  read token. Remove it with `sudo vesselstackctl signalk-token clear` and revoke the device in Signal K
  **Security > Devices**. VesselStack never turns on Signal K **Allow Readonly Access**, which would expose
  position, MMSI and AIS to the whole network.
- **Release verification is opt-in.** The `.sha256` file next to a release archive proves only that the
  download is intact, not who made it. A release may also carry a detached SSH signature
  `vesselstack-X.tar.gz.sig`, signed locally by the maintainer (CI never signs) with namespace
  `vesselstack-release`. Check it with `scripts/verify-release.sh vesselstack-X.tar.gz`, using the script
  and `.github/allowed_signers` from a trusted clone: exit 0 valid, 2 no signature found, 1 failed (do not
  install), 64 usage error. `scripts/verify-release-tag.sh` checks the signed release tag. The installer
  verifies neither; its preflight only prints a reminder. The release key's `.github/allowed_signers`
  entry allows `namespaces="git,vesselstack-release"`; a signers file that allows `git` only fails every
  signed archive (exit 1). `vesselstack-update` verifies the commit or tag
  signature of the source it fetches, against a root-controlled allowed-signers file or keyring, unless
  `ALLOW_UNSIGNED_SOURCE=true` is set in its configuration.
- **Display firmware is not signed and secure boot is not enabled.** VesselStack never burns ESP32 eFuses
  (that is irreversible). Anyone who can reach a display's OTA port with its OTA password can flash it, so
  protect the OTA password and the boat network.
- **MQTT TLS is optional and off by default** (`MQTT_TLS_ENABLE=false`). Plain MQTT on `1883` stays
  cleartext and is published on `MQTT_BIND_ADDRESS` (loopback by default). With TLS on, the installer
  creates a per-install CA in `config/mqtt-ca/`; its key `ca.key` (root, `0600`) never leaves the Pi, is
  not mounted into the broker and is never regenerated while it exists. Back it up with `config/`. TLS
  protects the traffic, not the accounts: the same MQTT users and ACL apply on both listeners.
- **Boat Chat token budget is not a security control.** `BOAT_CHAT_DAILY_TOKEN_BUDGET` caps answer-model
  tokens per boat-local day to limit cost; usage is partly estimated and the last call can overshoot. It
  does not limit who can use Boat Chat.
- **Downsample v3 Flux is unverified.** The history task (version 3) now stores per-minute `min`/`max`
  and `sin`/`cos` direction means, but this Flux has not run against a real InfluxDB 2.x yet; see
  [VALIDATION.md](VALIDATION.md).
