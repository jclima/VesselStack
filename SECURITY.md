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
systemd, installation, backup, and hardware operations. Its default listener is
loopback-only. Do not publish it directly to the internet. Use an SSH tunnel or a
trusted encrypted VPN, protect the token as a root credential, and keep the
`vesselstackctl` CLI available as the recovery path.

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
published to your tailnet only and the panel token is still required. Tailscale gives every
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
