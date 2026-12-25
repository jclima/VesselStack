# MQTT access control

Purpose: how Mosquitto accounts, the access list, and display credentials are generated, where the files live, and how to rotate them.

[Back to README](../README.md) · [Documentation index](README.md)

Mosquitto always enforces an access list (`acl_file /mosquitto/auth/acl`,
`password_file /mosquitto/auth/passwords`). Every `install.sh` run that is not
`--dry-run` (including runs without `--start`), and `sudo vesselstackctl start` when the files are missing, render
the list and hashed passwords through
`python3 displays/displayctl.py sync-mqtt`. Passwords are hashed inside the
pinned Mosquitto image (`mosquitto_passwd -U`) and are never placed on a
command line. The plaintext list exists only briefly as `root:root` `0600`
before hashing and is never readable by the broker; the hashing container then
hands only the hashed file to `1883:1883`.

Where the files live and who owns them:

| Path | Owner | Mode | Notes |
| --- | --- | --- | --- |
| `$VESSELSTACK_ROOT/config/mosquitto/` | `root:root` | `0755` | mounted **read-only** as a directory at `/mosquitto/config`; holds `mosquitto.conf` (`root:root` `0644`) |
| `$VESSELSTACK_ROOT/config/mosquitto-auth/` | `root:1883` | `0750` | mounted **read-only** into the broker at `/mosquitto/auth` |
| `acl`, `passwords`, `acl.prev`, `passwords.prev` inside it | `1883:1883` | `0600` | the broker's user owns them, as Mosquitto expects |
| `$VESSELSTACK_ROOT/config/mosquitto.conf` (legacy) | unchanged | unchanged | no longer written or mounted by this release; left in place so a container created by an older release (and a downgrade) keeps working |

The Mosquitto configuration moved from the single-file mount
`config/mosquitto.conf` to the directory `config/mosquitto/` on purpose: a
single-file bind mount keeps pointing at the inode it was created with, and
`restart: unless-stopped` re-resolves the bind source on every restart, so
replacing that file under a still-running old container would send it into a
crash loop (it would load the new configuration without the `/mosquitto/auth`
mount). The installer refuses a symlinked `config/mosquitto` (or
`mosquitto.conf` inside it) and creates the directory `root:root` `0755`.

The directory is root-owned and not writable by the broker (uid/gid 1883), so a
compromised or misbehaving broker cannot create, remove, rename or replace
entries there, in particular it cannot plant symlinks for the root-run sync
code to follow. The files are owned by the broker user only because Mosquitto
warns about files it does not own and states that future versions will refuse
to load them; the broker cannot swap them out because the directory and mount
are read-only. The sync code is hardened accordingly: it refuses a symlinked
`config/` or `mosquitto-auth` directory, refuses (as root) a directory that is
not owned by root or is group/world writable, opens everything relative to a
directory file descriptor with `O_NOFOLLOW`, creates temporary files with
`O_CREAT|O_EXCL|O_NOFOLLOW`, sets owner and mode on the open file descriptor,
refuses symlinks or non-regular files at `acl`, `passwords` and their `.new`,
`.prev` and `.prev.tmp` names, and never touches
`$VESSELSTACK_DATA/mosquitto`. The hashing container runs with
`--network none --cap-drop ALL --cap-add CHOWN --security-opt
no-new-privileges` and `umask 077`; the plaintext file and any
`passwords.new.*` file `mosquitto_passwd` derives from it (such as its
`.backup.XXXXXX` copy) are removed on every outcome. The Mosquitto image must
be present to hash passwords; if it is missing and cannot be pulled (for
example offline), the installer stops with a clear message before changing any
file. `sync-mqtt`, `bridge-env` and the lifecycle commands all hold the same
exclusive lock (`config/.displays.lock`, 10 s wait), so applying settings in the Control Panel
cannot interleave with a concurrent `displayctl add`.

With `DISPLAYS_ENABLE=false` (the default) only the administrator account
(`MQTT_USERNAME`) exists: it has `readwrite #` and `read $SYS/#`, so Home
Assistant, Signal K and other existing clients that use that account keep
working. With `DISPLAYS_ENABLE=true` these accounts are added:

| Account | Read | Write |
| --- | --- | --- |
| `MQTT_USERNAME` (admin) | `#`, `$SYS/#` | `#` |
| `DISPLAYS_BRIDGE_MQTT_USERNAME` (default `vesselstack-bridge`) | `vesselstack/v1/displays/+/status` | `vesselstack/v1/instruments/#`, `vesselstack/v1/notifications/#`, `vesselstack/v1/alarms/#`, `vesselstack/v1/ha/#`, `vesselstack/v1/bridge/#` |
| `vsdisp-<display id>`, one per display in `config/displays.json` | `vesselstack/v1/instruments/#`, `vesselstack/v1/notifications/#`, `vesselstack/v1/alarms/#`, `vesselstack/v1/ha/#`, `vesselstack/v1/bridge/#` | `vesselstack/v1/displays/vsdisp-<display id>/status` only |

When `NODERED_ENABLE=true` the account `vesselstack-nodered` is added (independent of `DISPLAYS_ENABLE`): read `vesselstack/#`, read-write `vesselstack/nodered/#`. Its generated password lives in `config/displays.secrets.json` (root-only) and `config/nodered.env` (root-only); it is removed from the broker when Node-RED is disabled.

Display accounts are read-only for instrument, notification, alarm and Home Assistant
item data and cannot read other MQTT topics such as `homeassistant/#`. Any other MQTT
account is granted nothing. The `vesselstack/v1/ha/#` rule is new with Home Assistant
items: the next installer run or `sudo vesselstackctl display sync-mqtt` rewrites the ACL
on an existing install and signals the broker; until then the bridge cannot publish
Home Assistant items and displays cannot read them (the other topics keep working).

**Bridge liveness.** `vesselstack/v1/bridge/status` is a live signal, **not retained**: the
bridge publishes `online` (QoS 0) right after each connect and then every
`heartbeat_s`, and `offline` (also not retained) on a clean stop or, through
the MQTT last will, when its connection drops. Nothing about liveness is stored or queued
by the broker, so it can never be replayed after a restart; Mosquitto has
`persistence true`, and after a power cut (the broker dies with the bridge, so
no will fires) a retained `online` would otherwise come back from the broker's
last autosave and make old retained values look live. On every connect the
bridge first deletes any retained `bridge/status` left by an older version
(an empty retained payload). A client that subscribes sees nothing until the
next heartbeat (at most `heartbeat_s`, default 5 s). The display firmware
treats the bridge as offline until it has received `online`.

`vesselstack/v1/bridge/service` is the **retained** record for tools and
Node-RED (displays do not use it): `{"state":"online","ts":"2026-01-01T00:00:00Z"}`,
published on connect, refreshed every `heartbeat_s` and set to `offline` on a clean stop.
MQTT allows one last will per connection and it is used for `bridge/status`, so after a
crash or power loss this topic can still say `online` with an old `ts`: treat it as
"last known" and judge freshness by `ts` (`vesselstackctl display status` reports it
as stale after `max(3 x heartbeat_s, heartbeat_s + 15)` seconds). An owner's own flow that read the retained
`bridge/status` must switch to `bridge/service` or listen for the heartbeat. Other
`bridge/*` topics (`signalk`, `homeassistant`, `clock`) are unchanged and still retained.

**Existing installations:** the `vesselstack/v1/notifications/#` rules were added
with the display notifications feature. The ACL file is rewritten by the next
installer run (`install.sh`, `vesselstackctl update`) or by `sudo vesselstackctl
display sync-mqtt`; until then the bridge cannot publish notifications and
status-grid displays show `--` for them. The change only adds two rules; roll
back by restoring a backup made before the update, then run `display sync-mqtt` again.

The `vesselstack/v1/alarms/#` rules (bridge write, displays read) were added with the
alarm summary. They are picked up the same way: the next installer run
(`install.sh`, `vesselstackctl update`) or `sudo vesselstackctl display
sync-mqtt` rewrites the ACL and signals the broker. Until then the bridge
cannot publish `alarms/summary` (its publishes are refused, nothing else
breaks) and a display with `ui.alarm_takeover` never shows the banner. The
change only adds two rules; roll back by restoring a backup made before the
update, then run `display sync-mqtt` again.

Operational notes:

- Bridge and display passwords are generated once (`secrets.token_urlsafe(32)`)
  into `$VESSELSTACK_ROOT/config/displays.secrets.json` (mode 0600) and are
  reused on every later run; this file is inside the backed-up `config/`
  directory, so treat backups as secrets. `vesselstackctl display remove`
  deletes the display's entry here as well. Credentials of a display removed
  from `displays.json` by hand stop working immediately but remain in that file
  (so a temporarily broken or missing `displays.json` cannot destroy them);
  delete the entry by hand, or re-add and then `remove` the display, to retire
  it permanently. With displays enabled and no
  `displays.json`, only the admin and bridge accounts exist.
- The sync tool sets the ownership and modes above (it must run as root),
  keeps `acl.prev` and `passwords.prev` copies, and signals the running broker
  to reload (`SIGHUP` sent inside the container with `docker exec vesselstack-mosquitto kill -HUP 1`, never
  `docker kill`, which Docker records as a manual stop that blocks autostart at the next boot), which also
  disconnects removed accounts. Because the
  auth directory is mounted as a directory, replaced files reach the running
  broker without a restart.
- `install.sh --dry-run` (the Control Panel "Preflight", and the check that
  `vesselstackctl update` runs before it takes a backup) never writes files,
  pulls images, takes the lock or signals containers, but it runs
  `displayctl.py preflight`, which rejects up front everything the sync would
  reject: an administrator `MQTT_PASSWORD` containing `:` or leading/trailing
  whitespace (a generated one is always fine), invalid account names, a bridge
  name that collides with `MQTT_USERNAME` or a `vsdisp-<id>` account, an
  invalid `displays.json` (when `DISPLAYS_ENABLE=true`), and a missing
  Mosquitto image. A missing image is a failure only when the registry cannot
  be reached either (`docker manifest inspect`); the message names the
  `docker pull` to run once while online. With a reachable registry it is only a
  warning ("will be pulled"), so the documented first-install flow (dry run,
  then `--start`) still works on a boat that has not pulled anything yet. A real
  run repeats the same checks and pulls a missing image *before* it changes any
  file, then syncs the MQTT access files **before** it installs the new
  `compose.yml` and `config/mosquitto/mosquitto.conf`, so a failure leaves the
  previous broker definition in place. **Apply saved settings** and **Reinstall & start** may
  pull the pinned Mosquitto image on first use and send `SIGHUP` to a running
  broker (through `docker exec`, as above).
- Upgrade impact: the Mosquitto container is recreated (a brief MQTT
  interruption) by the first `install.sh --start`, `vesselstackctl start` or
  `vesselstackctl update` after the upgrade, because its compose definition
  changed (new configuration directory and read-only auth mount). **Until then
  the old container keeps its old configuration and mounts, also across reboots
  and `docker restart`:** it still bind-mounts the untouched legacy
  `config/mosquitto.conf` and reads the legacy `passwords` file in
  `$VESSELSTACK_DATA/mosquitto`, so existing clients keep working, but the new
  ACL, the bridge account and the display accounts do **not** exist on that
  broker. A render-only run
  (`sudo ./install.sh --config FILE` without `--start`) writes the new files but never
  recreates containers; it prints a `NOTICE` when the running broker predates
  the new definition (and when the displays bridge is enabled but not running)
  telling you to run `sudo vesselstackctl start`. In the Control Panel, **Save and apply**
  and **Apply saved settings** already run the installer with `--start`.
  Further configuration-only changes are applied by the same commands: the
  installer records the hash of the last applied `mosquitto.conf` in
  `config/.mosquitto-conf.sha256` and force-recreates the broker when a later
  `--start` (or `vesselstackctl start`) sees a different file, even if the file
  was rendered by an earlier render-only run.
- Legacy files: releases that kept `passwords`, `acl` and their `.prev`/`.new`
  copies in `$VESSELSTACK_DATA/mosquitto/` leave them there untouched and
  unused (the broker's persistence database stays in that directory). They are
  safe to delete by hand once the new configuration works; VesselStack never
  deletes or follows anything in that broker-writable directory.
- Manually added MQTT users are not preserved: every non-dry-run `install.sh`
  and `vesselstackctl update` rebuild the password file from `MQTT_USERNAME` and the
  displays accounts, and any account not in the ACL has no access. Add other
  clients by sharing the administrator account or extend VesselStack.
- Accounts are rebuilt when you change `DISPLAYS_ENABLE`, the bridge name or
  `displays.json` and run `sudo ./install.sh --config ...` (render-only runs sync too; add `--start`
  to recreate the broker). Names must
  match `[A-Za-z0-9_.-]{1,64}` and cannot collide; invalid input or a hashing
  failure aborts with an error and leaves the previous live files in place.
  An existing `MQTT_PASSWORD` containing `:` or leading/trailing spaces is
  rejected (by the preflight, before anything changes) because
  `mosquitto_passwd` would store a different password; change it in the
  Control Panel first.
- Rollback: set `DISPLAYS_ENABLE=false` and run `sudo ./install.sh --config
  ... --start`; the ACL returns to administrator-only. Downgrading to a release
  without this feature: this release never modifies the legacy
  `config/mosquitto.conf`, so the older release finds it as it left it; its
  Mosquitto configuration points at the legacy
  `$VESSELSTACK_DATA/mosquitto/passwords` path and its installer recreates the
  files there, so the broker works again after the downgrade; the
  `config/mosquitto/`, `config/mosquitto-auth/` directories and
  `displays.secrets.json` are left in place. `vesselstackctl restore` extracts with `--numeric-owner` so the
  `root:1883` and `1883:1883` ownership survives a restore.
- Troubleshooting: if the broker log contains "owner is not mosquitto",
  "world readable" or "permission denied" for `/mosquitto/auth/...`, re-run
  `sudo ./install.sh --config /opt/vesselstack/config/vesselstack.env` to
  rewrite the files with the correct ownership. If sync reports that the image
  "could not be pulled", connect the boat to the internet once (or load the
  image with `docker load`) and run it again; nothing is changed before then.
  "refusing to use ... symbolic link" or "group or world writable" means the
  auth directory was tampered with: inspect and remove it, then re-run.
- Verify the upgrade path with `sudo tests/test-mosquitto-upgrade.sh`: a
  release-0.3.0 broker (single-file conf, legacy passwords, no ACL) must
  survive the new render plus `docker restart`, and only the container
  recreated from the real `compose.yml` mounts enforces the ACL.
- `tests/test-displays-envfile-systemd.sh` boots systemd in a privileged
  Debian container and checks that a Signal K token containing dollar, backtick, quote, backslash,
  hash, semicolon and percent characters and spaces reaches the service environment unchanged through
  `EnvironmentFile=` (systemd does not expand `$` or `%` there), and that
  `systemd-analyze verify` accepts the rendered unit. If the container cannot
  boot systemd it skips loudly; `python3 -m unittest` also covers a
  parser-equivalent check. `sudo tests/test-displays-bridge.sh` builds the
  environment with the installer's helper under `umask 077` and runs the bridge
  as uid 1000, so an unreadable environment is caught.
- Verify with `sudo tests/test-displays-mosquitto.sh` (real broker in Docker;
  as root it verifies the real ownership, otherwise a one-shot container copies
  the files into a Docker volume with that ownership first)
  and `python3 -m unittest discover -s tests -p 'test_displays*.py'`.

## Limits and transport

The broker config sets `max_connections 200`, `max_keepalive 3600` and
`persistent_client_expiration 14d`, so a client that goes away for two weeks loses its
persistent session. The displays bridge connects with the client ID
`vesselstack-displays-bridge-<8 hex>`. MQTT on `1883` is still cleartext: anyone who can
reach the port on the network can read the traffic, which is why it is published on
`${MQTT_BIND_ADDRESS:-127.0.0.1}` (loopback by default). Optional TLS is described below.

## MQTT over TLS (optional)

MQTT over TLS is off by default (`MQTT_TLS_ENABLE=false`). Set `MQTT_TLS_ENABLE=true` in
`vesselstack.env` and rerun the installer. It then:

- creates a per-install certificate authority in `config/mqtt-ca/`. Give clients
  `config/mqtt-ca/ca.crt`. The key `config/mqtt-ca/ca.key` (root, `0600`) never leaves the Pi, is not
  mounted into the broker and is never regenerated while it exists; back it up with `config/`.
- issues a server certificate valid for two years with these names: the host name, `<host>.local`,
  the Pi's LAN IPv4 addresses, `127.0.0.1` and any names in `MQTT_TLS_EXTRA_NAMES`. It is reissued
  when that list changes or less than 30 days remain.
- adds a second Mosquitto listener on `MQTT_TLS_PORT` (default `8883`) with the same accounts and ACL
  as plain MQTT. The port is published on `MQTT_TLS_BIND_ADDRESS` (empty means the same as
  `MQTT_BIND_ADDRESS`; loopback by default) through the override file
  `$VESSELSTACK_ROOT/compose.mqtt-tls.yml`. With the firewall on, the TLS port is dropped on the
  untrusted interface like plain MQTT.

The override file's presence is the switch: the installer keeps `compose.mqtt-tls.yml` only while TLS
is on, and `vesselstackctl`, the Control Panel and the lifecycle reconciler add
`-f compose.mqtt-tls.yml` whenever it exists. If you run `docker compose` by hand on a TLS install, pass
`-f $VESSELSTACK_ROOT/compose.yml -f $VESSELSTACK_ROOT/compose.mqtt-tls.yml`, or the recreated broker
loses the TLS port. (Home Assistant Bluetooth, `compose.homeassistant-bluetooth.yml`, follows the same file-presence rule; see the README.) Plain MQTT on `1883` stays available and cleartext.

Check from a trusted device on the Pi (replace the placeholders; for example `192.0.2.10` as the LAN
address):

```bash
mosquitto_sub -h <host>.local -p 8883 --cafile <root>/config/mqtt-ca/ca.crt -u <user> -P <pass> -t 'vesselstack/#' -v
openssl s_client -connect <ip>:8883 -CAfile <root>/config/mqtt-ca/ca.crt
```

Rollback: set `MQTT_TLS_ENABLE=false` and rerun the installer. `config/mqtt-ca/` is kept, so turning
TLS on again reuses the same CA. Displays use TLS only when configured per display; see
[Instrument displays](DISPLAYS.md).
