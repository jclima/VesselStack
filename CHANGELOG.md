# Changelog

All notable changes to VesselStack are documented here. The project follows
Semantic Versioning.

## Unreleased

### Fixed: NMEA 2000 stopped reaching an existing Signal K server after a backup or update

With `SIGNALK_MODE=existing` and `SOCKETCAN_ENABLE=true`, your own Signal K server
reads the CAN interface that VesselStack brings up. Up to 0.22.1, every
`vesselstackctl stop`, `restart` and backup stopped `vesselstack-socketcan.service`.
That includes the nightly backups and the backup every update takes. Stopping the
unit took the interface down. From 0.20.0, starting it also took an interface
that was already up down and up again. A Signal K server reading the interface could lose its NMEA 2000 data
until it was restarted, while other readings kept arriving. VesselStack never
restarts a Signal K server it does not run.

- **Existing Signal K.** `stop`, `restart`, backups, updates and restore leave
  the unit and the interface running. `vesselstackctl stop` says it left the
  interface up and how to take it down. The unit has no `ExecStop` in this
  mode, so stopping it never takes the interface down. Turning SocketCAN off
  and `vesselstackctl uninstall` disable the unit but leave the interface up
  until you take it down (`sudo ip link set can0 down`) or restart the boat
  computer. They print how.
- **Protected from older releases too.** In this mode VesselStack also writes
  `/etc/systemd/system/vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf`.
  It replaces the start and stop commands of whatever unit file is in place. A
  0.22.1 unit file that a restored backup puts back, a restore that rolls back
  through the older release, and 0.22.1 itself then start the interface the
  same safe way and never take it down. Backups do not contain the drop-in, so
  a restore neither removes it nor puts an old one back, and a restore rollback
  returns it to how it was. The docker and native modes remove it.
- **Every mode.** The unit never takes an up interface down to start it. It
  starts through `/usr/local/libexec/vesselstack/socketcan-link.py`. An
  interface that is already up at `SOCKETCAN_BITRATE` is left as it is. A down
  interface is set to that bit rate, with `restart-ms 100`, and brought up. An
  interface that is up at another bit rate, or whose bit rate cannot be read,
  makes the unit fail with a message naming both rates. It does not retry
  (exit status 3) and does not touch the interface. Only you can decide to take
  a live bus down. A different `restart-ms` on an up interface is only a note.
  Virtual `vcan*` interfaces are brought up when down and left alone when up.
  The helper never sends a CAN frame.
- **The rest of the boat still starts.** When SocketCAN needs you (the
  interface is up at another bit rate or cannot be read, the adapter is
  missing, the unit did not start), `vesselstackctl start`, `restart`, backups
  and `install.sh --start` start everything else and end with a `WARNING`.
  Before, this could stop the start after the containers were taken down, and
  leave the whole stack down. The warning never suggests going back to an older
  release, which would take the interface down and up. A setting that cannot be
  right, such as `SOCKETCAN_INTERFACE=eth0`, still stops the start with nothing
  changed. So does an adapter that is missing when the installer begins: its
  preflight stops `install.sh` (and the dry run of `vesselstackctl update`,
  before the backup) with "SocketCAN interface not detected" and nothing
  changed. Only an adapter that disappears after that preflight, when the unit
  starts, gives the `WARNING` and lets everything else start.
- **Status compares the interface with the settings.** `vesselstackctl status`
  reads the interface (read-only) while the unit is active. An interface up at
  another bit rate, taken down by hand, or unreadable is `attention`, never
  `healthy`. A unit that stopped for you is `unhealthy (needs the owner; not
  retried)`. Status does not check that Signal K receives NMEA 2000 data.
- **A mismatched template is refused.** If the unit template on disk is not the
  one this release renders (an update that did not finish), the installed unit
  is left as it is and not started. The new unit is written to a temporary file
  and checked before it replaces the old one: no placeholder left, the helper as
  the only start command, no `down` in a start step.
- **Docker and native Signal K.** VesselStack stops its own Signal K first, so
  `stop`, `restart`, backups and turning SocketCAN off still stop the unit and
  take the interface down, as before. Start brings it up again.
- **Leaving existing mode and turning SocketCAN off in one change** disables the
  unit but does not stop it or take the interface down. The Signal K server it
  was set up for may still read it. The installer and `start` print a `NOTE`
  with the command to take it down once nothing reads it.

**Operational impact:**

- **The update from 0.22.1 or older still cycles the interface once.** This is a
  known limitation that this release cannot fix. The installed release runs the
  backup an update takes, so 0.22.1 or older takes the interface down and up
  before this release is installed. The installer's dry run changes nothing, so
  it cannot prevent this. After such an update with an existing Signal K
  server, the installer says so and runs the NMEA 2000 delivery receipt (see
  below). If the receipt is not `PASS`, check the server's NMEA 2000 data with
  the engines or instruments on. If the data has stopped, restart your Signal K
  server yourself, and only when the boat is docked and a pause of its data is
  safe. VesselStack never restarts it. Updates after that leave the interface
  alone.
- **A changed `SOCKETCAN_BITRATE` applies only when VesselStack brings the
  interface up from down**: at the next boot, or when you run
  `sudo ip link set can0 down && sudo systemctl restart vesselstack-socketcan.service`
  once nothing needs the bus. While the interface is up at the old rate, `start`,
  the installer and `status` say so, and your setting is kept.
- **Under an older release the drop-in stays.** After restoring a 0.22.1 backup,
  or rolling back to it, that release starts the interface with the interface
  and bit rate this release last wrote into the drop-in. In docker or native
  mode, 0.22.1 then no longer takes the interface down on stop. Its uninstall
  leaves the drop-in behind. This holds even when the restored backup's
  settings name another `SOCKETCAN_INTERFACE` or `SOCKETCAN_BITRATE`. The
  drop-in overrides them: the unit brings up only the interface the drop-in
  names, at its bit rate, and never configures the restored one. It fails safe.
  An interface that is up is never taken down. One up at another bit rate makes
  the unit stop with exit status 3 and leaves it as it is. Nothing switches over
  on its own. To remove the drop-in:
  `sudo rm /etc/systemd/system/vesselstack-socketcan.service.d/50-vesselstack-keep-can-link.conf && sudo systemctl daemon-reload`.
  Then `sudo vesselstackctl restart` applies the restored settings. Under
  0.22.1 that takes the interface down and up, and every later stop does the
  same. Do both only when the boat is docked and a pause of NMEA 2000 data is
  safe.
- The installer adds `socketcan-link.py` to `/usr/local/libexec/vesselstack`.
  Restore rebuilds it from the restored release, and keeps the installed copy
  when that release has none. Uninstall removes it and the drop-in.
- This fix does not detect a Signal K server that stopped receiving data while
  the bus is active. The NMEA 2000 delivery check below does: `vesselstackctl
  doctor`, `vesselstackctl nmea2000 verify`, and the installer's receipt.

**Verify:** `sudo vesselstackctl status` should show `SocketCAN healthy`.
`systemctl status vesselstack-socketcan` should show `active (exited)` and,
when the interface was already up, "already up at 250000 bit/s". With
`SIGNALK_MODE=existing`, `systemctl cat vesselstack-socketcan` should end with
the `50-vesselstack-keep-can-link.conf` drop-in. After `sudo vesselstackctl
restart` or a backup, `ip -details link show can0` should show the interface
still `UP`. Your Signal K server should show NMEA 2000 data without a restart
while instruments are on. With the engines and instruments off, no data is
expected, and that proves nothing either way. Automated checks (synthetic `ip`
and `systemctl`, no real bus or service): `python3 -m unittest
tests.test_can_configure tests.test_socketcan_link tests.test_can_lifecycle
tests.test_mode_reconciliation tests.test_restore_helpers`, and
`tests/test-socketcan.sh`. Not yet tried on a Raspberry Pi with a CAN adapter or
on a boat.

**Rollback:** restore the verified pre-update backup. While the drop-in is in
place, the older release also leaves the interface up. Remove the drop-in as
above to get the older behaviour back completely, including its stops that
take the interface down.

### NMEA 2000 delivery check

Signal K could answer its API for days while its SocketCAN connection
delivered nothing. Other sources kept writing to InfluxDB, so neither the
endpoint check nor the stale-data alert noticed that engine and tank readings
had stopped.

- `vesselstackctl doctor` now listens to `SOCKETCAN_INTERFACE` for 5 s with a
  receive-only socket. It compares the message types on the bus with the Signal K
  values they should update. A `WARN` gives the frame count, the message
  categories and the age of Signal K's newest value from that interface. This
  applies with `SOCKETCAN_ENABLE=true` in every Signal K mode, including your
  own Signal K (`SIGNALK_MODE=existing`), where the reported outage happened.
- Only a Signal K on this computer is judged: `SIGNALK_URL` must be `localhost`,
  a loopback address or an IP address of this computer. A host name or another
  computer is reported as not checked, and the read token is not sent there.
- With your own Signal K, the check recognises its connection from source
  references such as `can0.43` (any letter case), or by PGN and source address.
  It never reads that Signal K's settings.
- A warning needs frames from devices that Signal K showed through the
  connection before. Devices it has never shown give "not verified", never a
  pass and never a warning.
- New `vesselstackctl nmea2000 verify` prints a receipt for installations and
  updates: `PASS` (exit 0), `DEGRADED` (4) or `NOT VERIFIED` (3). It runs up to 3
  passive checks 10 s apart. A quiet bus, no source evidence or a check that
  could not run is never a pass. `nmea2000 check` runs one check. Both take
  the lifecycle lock.
- **The installer runs the receipt once.** `install.sh --start`, and so
  `vesselstackctl update` and Control Panel updates, run `nmea2000 verify` after
  the services have started and the installation is recorded as finished, under
  the lifecycle lock the installer already holds. It prints `PASS`, `DEGRADED`,
  `NOT VERIFIED` or `NOT APPLICABLE`. It never changes the installer's result:
  a finished update stays finished, and nothing is rolled back, restored or
  restarted. A `DEGRADED` receipt ends with a `WARNING` that says not to roll
  back for it, because an older release takes the CAN interface down and up
  again. During a restore, or when the installation did not finish, it reports
  `NOT VERIFIED` without checking. It stops after 180 s
  (`VESSELSTACK_N2K_RECEIPT_TIMEOUT`, 1 to 600) and then reports `NOT
  VERIFIED`. After an update from 0.22.1 or older with your own Signal K, a
  `NOTE` says that the old release's backup took the interface down and up. A
  receipt that is not `PASS` then adds recovery steps for when the boat is
  docked.
- The helper runs as the service user and no longer inherits the lifecycle
  lock's descriptor from `vesselstackctl`. The lock stays held by
  `vesselstackctl`.
- The advice after a warning depends on the mode. With your own Signal K it
  says that restarting VesselStack does not restart it, and to restart it
  yourself only when the boat is docked.
- With alerts on, a new `n2k` alert runs the same check every minute. It is sent
  after 3 bad runs in a row and a 5-minute hold. Alerts stay off by default.
- A quiet bus, housekeeping-only traffic, another Signal K connection carrying
  the same devices, a stopped or starting Signal K, a backup, restart or
  unfinished update, and a wrong system clock are reported as what they are,
  never as a fault.
- Nothing is transmitted or restarted, and no setting is changed. Output holds
  categories and counts only.
- The helper is `/usr/local/libexec/vesselstack/vesselstack-can-delivery.py`.
  The alerts unit now also allows `AF_CAN` sockets, and `boat-chat.env` carries
  `SOCKETCAN_INTERFACE`.
- Automated checks use a synthetic Signal K, sysfs and `vesselstackctl`, and
  no CAN socket: `python3 -m unittest tests.test_can_delivery
  tests.test_can_delivery_doctor tests.test_alerts_can_delivery
  tests.test_installer_n2k_receipt`.
- Not yet validated on a Raspberry Pi with a real adapter. See
  [docs/REFERENCE.md](docs/REFERENCE.md#nmea-2000-delivery-check) for limits,
  lab testing and rollback.

## 0.22.1 - 2026-12-31

A privacy fix for Boat Chat. **Update if you use an online AI service.**

### What 0.22.0 and earlier could send

You are affected if Boat Chat uses an online AI service, or a model on another
computer. A model that runs on the boat computer keeps the text on board.
**Turning Boat lookups off did not prevent it.** Every release tag from 0.4.1 to
0.22.0 was probed with a made-up boat and documents, capturing one OpenAI request
without lookups before it left. 0.22.0 was also captured with the other services
and with lookups.

- **A position, in part or whole.** 0.4.1 to 0.22.0 sent one from your documents
  with a hemisphere letter on one half only (`N48.12345, -123.45678`) or in NMEA
  text (`ddmm.mmmm`). 0.4.1 to 0.13.0 also sent comma decimals
  (`37,123 N, 122,345 W`). 0.22.0 sent comma decimals in lookup results; assume
  0.14.0 to 0.21.2 did too.
  0.22.0 also sent the half-marked longitude over the Telegram bridge, and a
  position with a degree sign from your boat facts, with lookups off or on.
  Assume earlier releases did too.
- **IP addresses** in your documents: 0.4.1 to 0.22.0.
- **Your boat's name.** 0.4.1 to 0.21.0 sent an accented name (such as `É`) from
  your documents or boat facts. 0.22.0 sent an accented name from your boat facts, with lookups
  off or on. Assume 0.21.1 and 0.21.2 did too.
- **MAC addresses** in your documents: 0.22.0. Assume earlier releases sent them.
- Earlier checks, not repeated for this release, also found signed decimal
  degrees, the `º` sign, `latitude`/`longitude` keys, `#map=` map links, labelled
  grid squares and, in older releases, the MMSI and call sign written in your
  documents. Assume your release sent them.
- 0.22.0's filters also passed these forms (checked by calling the filters, not by
  capturing requests): two decimals with a hemisphere letter
  (`48.12 N, 123.46 W`), degrees joined by hyphens (`48-07.4N 123-27.4W`), map
  links with `centerx:`/`centery:` or `cp=`, XML `<latitude>` elements,
  `latitude is 48.12345`, `*.ts.net` names, a MAC address written as twelve hex
  digits or with `_`, and a local IP address written with `_`. Assume the value of
  a Home Assistant hotspot entity could be sent too.

Assume earlier releases are affected by everything here. Releases before 0.4.1
were not tested.

### What to do

1. Update to 0.22.1. [Upgrade guide](docs/UPDATING.md#upgrading-to-0221).
2. Assume anything listed above that you had in documents, boat facts or chats
   may have been sent. **Data already sent cannot be recalled**; the service's own retention
   rules apply to it.
3. Nothing else is needed. The document index rebuilds itself once.

### What changes

- A hosted service's document search removes hidden details before it matches,
  ranks and counts passages. The boat facts file is no longer searched; the boat
  overview lookup still gives the permitted fields. Ranking uses words only, so
  results can come in a different order, or be empty for a boat fact. If the
  search fails, the answer is given without documents. A model on the boat
  computer searches as before. The document index is rebuilt once after the
  update; if that fails, the old index stays.
- Text that holds a written-out escape or a character that does not show is
  checked again with it decoded. If a private value can be read there, the whole
  excerpt, chat turn or reading is replaced with `[withheld]`; in your Boat Chat
  instructions only the lines that hold it (up to three together) are. In that check a version number counts too, so text that only describes such an
  example can be withheld. The selectors and joiners inside emoji
  are not treated as hidden characters. Other text is redacted word by word.
- Boat names (yours, AIS targets and places) are also found with accents, `ß` or
  ligatures spelt out. Your name, AIS names, call signs, MMSIs and the boat's
  known position are found with a line break or tab inside them.
- Positions are withheld in many more formats, usually both halves (see
  [Limits](#limits) for exceptions); see [what is sent](docs/BOAT_CHAT.md). A
  number beside a withheld position is withheld with it.
- Short lists such as `[1,2.5]` or `1,2,3` are withheld, as 0.22.0 did. In free
  text `12,345 W` is withheld as a possible longitude. A reading such as
  `1,200 W` in ordinary text is withheld as in 0.22.0 where 0.22.0 withheld it
  (your question, earlier turns, other text in an answer without lookups,
  Telegram), and only the reading goes; a number merely beside a no-break or thin
  space does not withhold the whole text, but the whole text is still withheld if
  a private value or position can be read across the space. A
  reading looked up in its own field is not affected, including one that carries
  its unit in a field of its own; a lookup of a document passage can be.
- Where a string holds a hidden character or written-out escape (`&amp;`, `%20`,
  a byte-order mark) and also a reading such as `1,200 W`, only the reading goes,
  unless something private is found too.
- A no-break or thin space is not counted as a hidden character by itself; one
  beside `v` or `version` can still withhold or redact a version number.
  Decimals before `W` are no longer exempt as power, so a reading such as
  `1,150.5 W` can be withheld as a position. Another vessel's MMSI written after
  a sign such as `nº`, and degrees, minutes and seconds separated by spaces, are
  withheld.
- IP and MAC addresses and `*.ts.net` names are removed from all text a hosted
  service gets. Twelve hex digits with both a letter and a digit count as a MAC
  address, so a commit ID or serial number of that shape is removed too. Four
  numbers are kept as a version number only right after `version` or `v`, and
  never when they are a private or other local address, so `firmware 2.14.3.1`
  or a section number can be removed.
- An entity whose ID holds a hidden detail is read and used only by a stand-in
  ID. A hosted service that asks for an entity it may not read gets the same
  reply as for one that does not exist, in history and in automation proposals;
  refused proposals count toward the three allowed in an answer. Asking for one
  domain no longer shows whether it holds place data.
- Home Assistant entities whose name mentions a Wi-Fi network, hotspot, MAC or
  local or public IP address, or whose state is such an address, are withheld.
- The Control Panel no longer waits forever if the Boat Chat settings override
  file has been replaced by a pipe (a FIFO); it refuses it, as it does a link.

### Limits

- No filter catches everything. A value deliberately disguised with hidden
  characters, glued to letters, spelled out, in another encoding or in a format
  not recognised can pass. So can a position in forms other than those listed
  (such as `4807N 12327W`, `x:`/`y:` keys, UTM or words), a bare number column in
  a table (unless it equals the boat's known position), an IPv6 address or
  `*.ts.net` name broken by a line break, and a position other than the boat's own
  broken inside a number by a line break.
- Degrees, minutes and seconds separated by spaces with the longitude first are
  not recognised. A position joined by hyphens directly after a word or dash keeps
  its first half. A longitude alone written as `75-12.5 W` or `7512.50 W` is not
  withheld.
- In ordinary text a figure such as `1,200 W` may be withheld as a possible
  longitude, as in 0.22.0. A reading looked up in its own field is not affected; a
  lookup of a document passage can be. In your Boat Chat instructions and in
  lookup results such a figure is otherwise kept as power, as in 0.22.0 (a
  looked-up document passage that holds a hidden character or written-out mark can
  lose it), so a west
  longitude under 10 degrees written alone that way passes unless it is the boat's
  known position.
- Everyday marks can get a whole passage or message withheld when it also holds
  something that looks private, such as a four-part version number: `&amp;`,
  `&nbsp;`, `%20`, a Windows path, or a file saved with a byte-order mark. Such a
  passage may also not be found by search. A reading written straight after a
  written-out break such as `\n` can get a whole passage withheld by itself.
- Numbers that look like addresses are removed.
- A name hidden by two different invisible characters used differently before and
  inside it is not found.
- A comparison with 0.22.0 on generated text found that 0.22.1 can send a few
  unusual spellings of numbers and positions that 0.22.0 withheld.
- A position with a written-out or hidden mark between its two halves can lose
  only one of them.
- With very large document folders, answers can be slower.
- No real AI service was contacted in testing.
- No install on a physical Raspberry Pi, offline upgrade or lifecycle check on a
  real boat computer has been done.
- **Roll back:** [restore the verified pre-update backup](docs/UPDATING.md#rollback).
  **Rolling back brings the problem back:** the older release sends these details
  again.

## 0.22.0 - 2026-12-30

> **Network warning:** Easy sign-in is the default only for boats with no
> recorded sign-in mode. A Control Panel limited to the boat computer moves to
> the boat network over unencrypted HTTP on every network the boat computer
> joins, including marina Wi-Fi and a Tailscale tailnet. An explicit non-loopback
> address is preserved; Secure app access stays strict. Use `sudo vesselstackctl access strict`
> and `sudo vesselstackctl panel-access local` before using an untrusted network.

**Not done before this release, accepted by the owner:**

- No install on a physical Raspberry Pi.
- No offline upgrade.
- No lifecycle checks (start, stop, update, restore, uninstall) on a real boat
  computer.

The automated checks ran in Linux containers or against fake services. They are
separate from those checks and do not replace them. See
[VALIDATION.md](VALIDATION.md).

> **Heater warning:** heater control has never been tried with a real heater,
> switch or installed Home Assistant. Every heater stays blocked until you allow
> it under [Allowed heaters](docs/BOAT_CHAT.md#allowed-heaters). After the
> update, existing heater automations get no permit until you allow their
> heaters. Check every heater that has one. Do not rely on VesselStack for frost
> protection.

**Before you update from 0.21.1 or earlier, check that every heater is off.** The
panel that performs that update has no heater hold, and the command line only
warns. Check any switch that a temperature rule drives too.

To stay on strict sign-in from the start, follow the
[opt-out](docs/UPDATING.md#stay-strict-when-you-update) before you update. After
any restore to 0.21.1, add its line again before the next update.

0.21.2 was tagged but never published, so 0.22.0 follows 0.21.1 and includes its
changes.

### Highlights

- Easy sign-in is the default for new boats and existing boats with no recorded
  mode. The Control Panel uses one boat code, remembers signed-in devices and
  opens Boat Chat already signed in. Existing explicit modes and non-loopback addresses are
  preserved; Secure app access remains strict. In easy mode the Control Panel
  opens over unencrypted HTTP on the boat network.
- Boat Chat can propose a heater automation only for an electric heater you have
  allowed. None is allowed by default. See [Allowed heaters](#allowed-heaters).
- **Backups:** new backups **permanently delete** older ones. VesselStack keeps
  the newest 2 of each kind (scheduled, manual and before-update) made by this
  computer. See [Backup retention](#backup-retention).
- Added `sudo vesselstackctl access status|easy|strict`. Strict mode restores
  long passphrases and signs every device out. If strict sign-out fails, the
  marker is retained: rerun the same installer after an installer failure, or
  rerun `sudo vesselstackctl access strict` after a CLI failure. Do not delete
  the marker by hand.
- The Control Panel and, in easy mode, Boat Chat answer 503, not 401, when they
  cannot read their sign-in records, so a browser keeps its sign-in.
- Boat Chat sign-in links, crew invites and passphrase changes now follow the
  selected access mode without exposing the boat code.
- Added an optional inline Home Assistant Boat Chat custom component: a sidebar
  panel for the existing service, with the same retention, approval and
  data-sharing rules as ordinary Boat Chat. In easy mode it exchanges the boat
  code or crew passphrase for a browser device token over plain HTTP; strict mode
  uses `BOAT_CHAT_ACCESS_TOKEN` through HTTPS or loopback. The panel never exposes
  the service token. It cannot sign in or ask while a strict sign-out is pending.
  It has not been tried on an installed Home Assistant, a Pi or a phone.
- With approved changes on, Control Panel **Stop all**, **Restart all**, updates
  and Home Assistant **Stop** and **Restart** wait until heaters are confirmed
  off, unless you tick that you checked them.
- Security: commands now read and change the write service's live proposal store
  as the account that owns its folder, not as root.
- With approved changes on, a rule on a newly recognised temperature sensor that
  was not filed as a heater is removed after the upgrade, once its switch reads
  off. One you edited in Home Assistant is kept, and VesselStack tries to switch
  its switch off while its write service can reach Home Assistant.

### Interrupted sign-in changes and restores

- A strict switch that stopped part way now signs every device out before its
  pending marker is cleared, also when the boat stays on easy sign-in (the next
  install or update, or `sudo vesselstackctl access easy`). If that fails, the
  marker stays.
- If recording strict mode fails, the command says that the passphrase did
  change. It clears its own marker only when every settings file still says easy.
- `sudo vesselstackctl access status` reports settings files that disagree, for
  example after a power cut during `access easy`. A switch to strict then signs
  everyone out if any file says easy.
- While a strict sign-out is pending, Boat Chat `/health` gives only the
  anonymous detail.
- Ctrl-C, a termination signal or a closed terminal stops `access easy` or
  `access strict` while it stores the passphrase or boat code (Boat Chat is kept
  as the recorded mode says) or writes the settings files (they are put back). A
  termination signal sent only to the `vesselstackctl` shell during that write is
  held, and the switch completes. A failed `access strict` on a strict boat no
  longer suggests `access easy`.
- A reinstall keeps the Boat Chat tokens, and their devices, when another line of
  `boat-chat.env` cannot be parsed or the token line starts with `export`. It writes
  the Boat Chat address, port and provider back as plain lines (the service ignores
  `export` lines, which could open a loopback-only Boat Chat to the network). An
  unusable address becomes `127.0.0.1`, with a message, and so does a file whose
  `export` and plain addresses differ when one is loopback; otherwise the address
  the service used is kept. `lan dashboards` shares Boat Chat again but limits
  MQTT, InfluxDB and Prometheus to this computer: preview with `--dry-run`.
  Windows line endings no longer reset these settings or replace tokens. A
  sign-in mode line spelled with `export` or spaces no longer signs devices out at
  every install. It stops with the file's name if a Boat Chat settings file is not
  UTF-8, and no longer removes owner copies such as `.vesselstack.env.original`.
  A configuration without `VESSELSTACK_DATA` is now named as such.
- A damaged sign-in file is named, with the recovery: delete it, then run
  `sudo vesselstackctl access strict` on a strict boat, or
  `sudo vesselstackctl access easy` on an easy one.
- `access status`, `easy` and `strict` name a settings file that is not UTF-8
  instead of failing part way.
- A line in a settings file that the parser refuses no longer signs a strict boat
  out, unless it sets the sign-in mode.
- `vesselstackctl restore` and the Control Panel warn when a restore will or may
  change the sign-in mode.
- `access easy` also updates the home page tiles.

**Operational impact:** a boat with an unfinished strict switch signs everyone
out at the next install or update. **Verify:**
`sudo vesselstackctl access status`. **Rollback:** restore the verified
pre-update backup; see [Rollback](docs/UPDATING.md#rollback).

### Backup retention

> **Upgrade warning: older manual and pre-update backups are permanently
> deleted.** 0.21.1 and earlier never deleted them. Manual and pre-update copies
> made by those releases share one name (`vesselstack-<date>.tar.gz`), so
> 0.22.0 treats them all as manual. The first manual backup after upgrading keeps
> itself and the newest older copy this computer made in that folder and deletes
> its other older ones, old pre-update copies included. To keep them, first copy
> each archive and its `.sha256` to a folder you never back up to, or raise
> **Backups to keep of each kind** (`VESSELSTACK_BACKUP_KEEP`) before you back
> up. Copies with no record on this computer (made by releases before 0.16.0, on
> another computer or before a reinstall) are not counted or deleted; remove them
> by hand.

- `VESSELSTACK_BACKUP_KEEP` (default `2`, 1 to 365) now applies to each kind:
  scheduled, manual and pre-update. It was scheduled backups only. A value you
  already set now applies to all three.
- A kind is pruned only after a new backup of that kind is written and verified,
  and only in the folder that backup was written to, including a folder you name
  or the system disk "this once". Each removal is printed.
- Before-update backups are now named `vesselstack-pre-update-<date>.tar.gz`.
  Component version updates and adding or removing Node-RED use the same kind.
- The upgrade to 0.22.0 is backed up by the 0.21.1 controller, which uses the old
  name and deletes nothing. Pruning first happens at the first backup that 0.22.0
  makes. Your upgrade backup counts as manual: it usually survives the first
  manual backup and is deleted by the second. Copy it elsewhere if you may roll
  back.
- The backup made by the Control Panel **Restore** steps deletes nothing. From a
  terminal, use `sudo vesselstackctl backup --no-prune` before restoring an older
  copy.
- A backup that an unfinished restore or installation names is kept. If such a
  record cannot be read, nothing is deleted. A copy without a valid `.sha256`,
  without this computer's matching record, or that fails its check, is neither
  counted nor deleted.
- Over a connection that may not delete saved copies, **Back up now** deletes
  nothing and lowering the number is refused. Updates and scheduled backups still
  delete.
- Adding or removing Node-RED now tells the installer which backup it just made,
  so recovery guidance names it.
- **Operational impact:** a backup folder needs room for up to 3 x `KEEP` + 1
  of this computer's archives, plus any other copies you have not removed. Checking the older copy takes extra time after the services have
  restarted. A pruning error is a warning and never fails the backup or update.
- **Verify:** `sudo vesselstackctl backup` prints `Removed old manual backup ...`
  for each deleted copy and how many copies without a record it left; **Backups**
  shows what remains.
- **Rollback:** a deleted archive cannot be recovered. Restoring the pre-update
  backup returns to 0.21.1, which prunes only scheduled archives.

### Security: the proposal store is no longer opened as root

`vesselstackctl agent-write`, restore, rollback and the installer read and
changed the write service's proposal store as root, in a folder that the write
service's own account can write. Someone who already had control of that account
could make root delete or change a file outside the folder. 0.21.1 has this too,
through `agent-write forget`. Those commands now read and change the live store
as the account that owns the folder, and do not follow a link there. A restore
or rollback still copies and renames the store as root, and handles the copy
from the backup after checking it. None of this makes the store trustworthy if
that account is taken over. Exit codes are unchanged.

**Operational impact:**

- A store that is a link, or that the write service's own account cannot read,
  now counts as unreadable.
- If `/var/lib/vesselstack-agent-write` is its own mount or bind mount, restore
  says so and changes nothing. Keep that folder on the `/var/lib` filesystem.
- A restore stops, with nothing moved, when the store is a folder or another
  thing that is not a file.
- A backed-up store that holds anything VesselStack did not create, or in which
  a heater does not stay latched, is set aside as damaged.

**Verify:** run `tests/test-agent-write-linux.sh` as root in a disposable Linux
container; it checks the account and the link handling. `tests/test-lifecycle.sh`,
also as root in a disposable one that may mount, checks the refusal for a mount.
`sudo vesselstackctl doctor` only checks that the service runs.
**Rollback:** restore the verified pre-update backup. The older release has the
problem again.

### Allowed heaters

- **Operational impact:** after the update, every existing heater automation
  gets no permit until you allow its heater. While its write service can reach
  Home Assistant, VesselStack tries to switch off such a heater, even one you
  switched on by hand. **Do not rely on it for frost protection.** More fuel
  words are now refused, among them petroleum, ethanol, wood, coal and pellet.
  Fuel names written as one word or spaced out (also beside another single
  letter), and common fuel-heater makes,
  are refused too. A name list cannot be complete. An existing automation on a
  switch with such a name cannot be allowed. A refused switch that is not a
  heater, such as "Wood shop light", can be renamed (its name and entity id).
- No heater is allowed by default. Allow one in the Control Panel under **Connect
  your AI**, **Changes**, **Allowed heaters**, with three statements about the
  heater. You still approve each automation. Fuel-burning heaters are always
  refused. Names are screened, which cannot prove what a switch powers.
- Allowing needs Secure app access or a browser on the boat computer, plus your
  passphrase (the boat code in easy mode). Stopping needs no passphrase.
- A permit needs a recent check that Home Assistant reports the same device for
  the switch.
- `AGENT_WRITE_LIMITED_LOADS` is retired. It is accepted and has no effect, and
  the installer prints a notice when it is `on`.
- The list is not in backups.

**Verify:** the [owner checklist](VALIDATION.md#approved-changes-owner-checklist),
with a lamp. Not tried on a real heater, switch, Pi or installed Home Assistant.
**Rollback:** the installer refuses downgrades, so restore the verified
pre-update backup; see [Rollback](docs/UPDATING.md#rollback). 0.21.1 uses the old
setting again. The list is kept and applies again after a later update.

### Heater safety

Heater safety for approved changes (no heater is allowed by default). Not
tested on a real heater, Home Assistant installation or Pi.

- A temperature rule that was not filed as a heater is deleted only after its
  switch reads off. Until then it alarms and holds, and tries to switch it off
  while its write service can reach Home Assistant.
- Where changes were never turned on, Stop, Restart and updates check nothing.
  A write service that is turned off is never started.
- Alarms repeated because Home Assistant returned are sent at most every 5
  minutes. A lost heater shows the `forget` command in the Control Panel.
- **Reset run limit** is refused unless the switch reads exactly `off`, and no
  longer clears a "cannot see this heater" or "did not switch off" alarm.
- In the Control Panel, **Stop** and **Restart** for Home Assistant, **Stop
  all**, **Restart all** and every update wait until every heater is confirmed
  off. Otherwise the action does not run, the write service runs again and you
  can continue after ticking that you checked the heater or switched it off at
  the breaker. After a passed check the write service stays stopped until the
  action is over. **Backup**, **Apply**, **Reinstall & start** and the command
  line only warn. New: `sudo vesselstackctl agent-write confirm-off` (exit 40
  when not confirmed).
- Both heater alarms are sent again after Home Assistant comes back and every
  15 minutes while they hold.
- `forget --damaged-store` lists every VesselStack automation it keeps,
  including ones it does not recognise.
- Restore and rollback no longer let an old SQLite journal change the proposal
  store. A store that only needs its journal replayed, or one busy read, is not
  treated as damaged.
- More sensor names and the spelling `celcius` count as temperature. A rule on
  such a sensor that was not filed as a heater is now **removed** after the
  upgrade. To file it as a heater, allow its switch first.

**Operational impact:** those actions can be held. With approved changes on,
heaters get no permit and Boat Chat cannot propose a change while one of them
runs. A
folder or component update stops the write service before its own checks and
downloads.
**Verify:** the [owner checklist](VALIDATION.md#approved-changes-owner-checklist),
steps 18 to 21, with a lamp.
**Rollback:** the installer refuses downgrades, so restore the verified
pre-update backup; see [Rollback](docs/UPDATING.md#rollback). The older release
has none of these checks. The restore can put back a misfiled rule that was
removed after the update, with changes turned off, so nothing from VesselStack
watches it. If it switches a heater, cut the power at the breaker before you
restore, then delete that automation in Home Assistant.

### Documentation

- **0.21.1 documentation.** Released features are no longer called unreleased,
  and rollback steps restore the pre-update backup.
  - **Operational impact:** none. Documentation only.
  - **Verify:** follow the changed links, including
    [Rollback](docs/UPDATING.md#rollback).
  - **Rollback:** revert this documentation change.

### CI

- The `test` job limit is 75 minutes instead of 50. No test changed for this.

### Validation and recovery

Raspberry Pi, offline upgrade, lifecycle, installed Home Assistant, heater,
phone and boat acceptance remain pending. Rebuild and checksum offline bundles for this release. Keep a verified
pre-update backup and follow the [rollback guide](docs/UPDATING.md#rollback) if
needed.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

## 0.21.1 - 2026-12-29

### Fixed

- **Maintenance schedules in Trips & jobs.** A merge had dropped parts of this
  page. **Edit** opens a task again. You can set a schedule when you add a task,
  enter engine hours and see what a recorded service saved. The page is one
  column again.
  - **Operational impact:** none. No setting or stored data changes.
  - **Verify:** with fictional data, open **Trips & jobs**, edit a task and add
    one with a service interval.
  - **Rollback:** the installer refuses downgrades. Follow
    [Rollback](docs/UPDATING.md#rollback). On the older release, ticking a
    task you had set to repeat closes it for good.
- **Large replies.** The error for an oversized reply names the server again
  in every case.

### Highlights

- See running and stopped containers in **More → Containers**.
- Review service conflicts during setup or an update without changing settings.
- Schedule maintenance by engine hours or date. Boat Chat adds meters and
  repeat intervals to your existing owner data file when it opens the file.
- Boat lookups and approved Home Assistant changes are off by default.
  Codex remains available for answers only.

### Boat Chat and approved changes

Nothing in this block was tested with a real AI service, a Claude CLI, a
Raspberry Pi or real boat data. See
[VALIDATION.md](VALIDATION.md#0211-ai-services-and-boat-lookups).

- **Breaking: `claude_cli` needs an API key or a cloud account.** Boat Chat now
  always runs `claude --bare -p`, which does not use claude.ai or Console logins
  or `CLAUDE_CODE_OAUTH_TOKEN`.
  - **Upgrade:** a subscription login stops working. Set `ANTHROPIC_API_KEY`
    (billed per token), use Claude Code set up for Amazon Bedrock or Google
    Cloud in the service environment, or choose another provider. The steps are
    in [Claude CLI](boat-chat/README.md#claude-cli).
  - **Operational impact:** with no key and no cloud setup, Boat Chat does not
    start the CLI and says what is missing. If a backup service answers, its
    provider note says so.
  - **Verify:** ask a question with `claude_cli` selected. Both Settings pages
    show the Anthropic key field when it is the primary or backup provider.
  - **Rollback:** restore the verified pre-update backup. Turning lookups off does not
    undo this change.
- **Connect your AI and new providers.** A Control Panel page to choose a
  service, test a key and save it. Adds `anthropic`, `xai` and `openrouter`.
  - **Operational impact:** nothing changes until you save a service. A hand
    install with no `BOAT_CHAT_PROVIDER` and one of the three new keys set now
    uses that service.
  - **Verify:** test the connection, save, then ask a question.
  - **Rollback:** choose **Local**, or a provider the older release knows, then
    restore the verified pre-update backup.
- **Boat lookups, off by default.** The AI service can ask Boat Chat for
  readings, read only. Lookups apply only to the service you agreed to.
  - **Operational impact:** more data leaves the boat and each question can use
    more tokens. One answer has 120 seconds in total, and the output limit is at
    least 4096 tokens. Read
    [what leaves the boat](docs/BOAT_CHAT.md#what-leaves-the-boat-with-lookups)
    and [answers without lookups](docs/BOAT_CHAT.md#answers-without-lookups).
  - **Verify:** turn lookups on, ask a question and check **Sources and reading
    times**.
  - **Rollback:** turn lookups off.
- **Privacy: hosted answers without lookups are filtered like lookups.** With
  lookups off or paused, an unagreed backup, or a model that cannot use lookups,
  a hosted service no longer receives nearby vessels' names, distances or
  bearings, position, place or sun-time items, or your boat's name, MMSI and
  call sign (unless shared). With or without lookups, Boat Chat also looks for
  other vessels' MMSI numbers, network names and public IP addresses, parts of
  your home port, and coordinates in degrees and minutes. Local and on-board
  Ollama receive what they did before. No filter catches everything: a boat named with an ordinary word is
  not removed, and names inside notes or documents can slip through.
  - **Operational impact:** hosted answers about nearby vessels, places or
    weather are less specific. If Home Assistant or Signal K cannot be read,
    readings, documents and earlier messages are not sent, and **Sources and
    reading times** says so. The check reads them at the same time, waits at most
    8 seconds and does not ask a source that timed out again for 60 seconds.
  - **Upgrade:** if Signal K asks for a login and Boat Chat has no read token,
    hosted answers carry no readings. Run
    `sudo vesselstackctl signalk-token request` and approve the request in
    Signal K.
  - **Verify:** with a hosted service and lookups off, ask “explain which AIS
    vessels are nearby” and check **Sources and reading times**.
  - **Rollback:** restore the verified pre-update backup, which sends that detail again.
    To stay private instead, choose **Local**. See
    [answers without lookups](docs/BOAT_CHAT.md#answers-without-lookups).
- **Approved Home Assistant changes, off by default.** Boat Chat can propose one
  automation; you approve it in the Control Panel. A new service,
  `vesselstack-agent-write.service`, writes it and guards heaters. **Heater
  approvals are off** (`AGENT_WRITE_LIMITED_LOADS`) until you check them on your
  own Home Assistant. Never tested on a real heater, Home Assistant installation
  or Pi. See [the description and limits](docs/BOAT_CHAT.md#approved-home-assistant-changes).
  - **Upgrade:** creates the `vesselstack-write` user and unit. Nothing is turned
    on.
  - **Operational impact:** none until turned on. Then `automations.yaml` is
    rewritten by Home Assistant (a copy is kept), and a stopped service means a
    guarded heater stays off. The Control Panel's Home Assistant **Start**,
    **Stop** and **Restart** stop the write service first.
  - **Verify:** `sudo vesselstackctl agent-write status`, then the
    [owner checklist](VALIDATION.md#approved-changes-owner-checklist).
  - **Rollback:** remove each change, then
    `sudo vesselstackctl agent-write disable`. A release without the write
    service is refused while a heater change exists.
  - **Safety rules:** a rule on a temperature sensor is always a heater, with
    bounded thresholds. Temperature sensors are recognised by unit, class or
    name. A heater that cannot be seen is reported, and the notification is
    taken back when it is seen again. Restored heaters are latched and say why.
    `agent-write forget` gives up on an automation after the power is cut at the
    breaker, and deletes a heater automation only if its switch reads off. A
    damaged record, or a damaged proposal list in a backup, is set aside.
- **Plainer problems.** Trips & jobs says "Boat Chat could not read Signal K."
  instead of the technical error for AIS. On **Connect your AI**, turning lookups
  on is unavailable, with the reason, while the saved service is missing its API
  key.
  - **Operational impact:** the technical detail is in the Boat Chat log, without
    credentials.
  - **Verify:** stop Signal K, wait for the next telemetry refresh, then open
    **Trips & jobs**.
  - **Rollback:** restore the verified pre-update backup.
- **Maintenance by engine hours.** Tasks can have an engine, intervals and due
  hours. Trips & jobs takes hour-meter readings, repeating services stay open, and
  maintenance questions are answered from your schedule without an AI service.
  - **Operational impact:** new database columns and one table. A lower Signal K
    reading (more than 1 h) is not used until your meter settles it.
  - **Verify:** add a fictional task and ask when your next maintenance is.
  - **Rollback:** restore the verified pre-update backup. Engines, intervals and
    hour-meter readings added after it are not in the restored data. On the older
    release, ticking a task you had set to repeat closes it for good.
- **Fix: fuel periods.** “This past month” is the last 30 days, and “last month”
  and “this month” fuel economy use the calendar month, not 365 days.
  - **Operational impact:** those answers change.
  - **Verify:** ask for fuel economy for last month and check the dates.
  - **Rollback:** restore the verified pre-update backup.
- **Changes to existing AI providers, with or without lookups.** Ollama models
  whose tag ends in `cloud` are treated as hosted. An OpenAI-compatible request
  refused with HTTP 400 is retried once without `temperature`. Provider replies
  over 4 MiB are refused. A reply that reports zero tokens is estimated for the
  daily budget. Anthropic answers have an output limit of at least 4096 tokens,
  with or without lookups.
  - **Operational impact:** a `cloud` Ollama model no longer receives your
    position.
  - **Verify:** ask a known, non-sensitive question with your provider.
  - **Rollback:** restore the verified pre-update backup.

### Containers and updates

- **Containers** shows running and stopped Docker services, local resource
  usage and image versions. Use existing service controls for managed apps.
  Custom projects stay read-only. See the [Control Panel guide](docs/CONTROL_PANEL.md#containers).
- **Service conflicts.** Review settings for a second copy of AIS-catcher,
  Node-RED or Signal K, or open Apps for a core service. Opening the review
  leaves services untouched. Save your choices and retry.
- **Maintainer tools.** The optional replacement command accepts only the
  pinned 0.15.0 candidate and its signed 0.15.0 release. Normal updates still
  reject equal versions and downgrades.

### Validation and recovery

Fresh Raspberry Pi installs, offline upgrades, component rehearsals and
physical instrument, heater and boat checks remain pending. Rebuild offline
bundles for this release. Keep a verified pre-update backup and follow the
[rollback guide](docs/UPDATING.md#rollback) if needed.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

## 0.21.0 - 2026-12-28

### Highlights

- Home makes the next owner action and the difference between an old reading,
  a disconnected source and no reading easier to see.
- Setup explains the intended outcome before asking for connection details.
- Phones have clearer navigation, and Ask opens a focused Boat Chat question.
- Pinned instrument readings keep their source, unit and observation time visible.

### Owner experience

- **Home attention items.** Home can expand the available checks inline, keeps
  each severity and actionable reason, remembers the choice in the browser and
  remains useful offline. Last computer contact and observation age are shown
  separately. A failed refresh keeps cached pins last known, never live, and
  does not collect another history sample.
  - **Verify:** with fictional data, open Home, choose **Show all checks**,
    refresh, disconnect the source and confirm the reading is last known or
    unavailable, not current.
- **Setup outcomes.** The data step starts with the intended outcome, including
  checking a first reading, using an existing Signal K or Home Assistant source,
  preparing NMEA 2000, or connecting instruments later. Access choices are
  explicit and technical values retain their existing setting names.
  - **Verify:** run `node tests/test_owner_setup_integrations.cjs` and complete
    the fictional setup flow without a source.
- **Ask and navigation.** Ask uses an allowlisted topic, keeps the question
  editable until **Ask** is pressed, and falls back to **Apps → Installed** when
  Boat Chat is unavailable. Phone navigation groups system and boat tasks under
  **More**; the composer stays clear of the phone dock.
  - **Verify:** at 480 px wide, open and close **More**, then confirm focus
    returns to the **More** button; open Ask from Home and cancel before sending.
- **Pinned instruments.** Home shows the featured reading and active Equipment
  pins only when the source reports the exact binding. Stale, disconnected or
  failed sources remain visibly last known or unavailable. Signing in again
  clears cached pins, trends and baselines before checking again. History stays
  under the primary **History** navigation item.
  - **Verify:** compare the displayed source, unit and observation time with
  fictional instrument data and inspect the in-session history view.

**Operational impact:** no settings migration or new required service is
introduced for an installation already on 0.20.0. The changes cover the
Control Panel, setup flow, Boat Chat launch, and pinned-data projection. Boat
Chat prompts contain an instrument name, not raw readings. If you are on an
older release, follow each intervening upgrade note first.

**Rollback:** restore a verified pre-update backup using the [rollback
guide](docs/UPDATING.md#rollback). Do not treat a stale or unavailable card as
live boat data.

### Validation

Automated Python, Control Panel UI and owner-setup integration checks are part
of the release candidate. Physical Raspberry Pi, phone, Home Assistant,
instrument and boat rehearsals remain pending. This is not end-to-end acceptance;
keep independent marine instruments and alarms available.

## 0.20.0 - 2026-12-24

### Highlights

- Both apps open with one clear status and what needs attention.
- They say so when the boat cannot be reached or a reading is old.
- Answers show from the top, and phones have simpler navigation.
- Alerts keep working when the data disk fails, and say when they cannot work.
- Your own records have their own file, with daily snapshots and recovery.
- Restoring and installing are safer.

### Control Panel

- **One status on Home.** The headline says whether nothing needs attention,
  what does, or that checks are not reporting. When the boat cannot be reached,
  Home says so, marks values **Last known**, offers **Retry now** and turns off
  controls, including **Back up now** and the other backup buttons.
  - **Operational impact:** none to set up. Only a current all-clear is green.
  - **Verify:** open **Home**, then disconnect the device from the boat network.
  - **Limits:** a summary, not an alarm. The large boat reading on Home refreshes
    every 5 minutes and the checks every minute.
- **Services and navigation.** The service cards moved from Home to **Apps**,
  under **Other services** when they have no app entry. Home has one line about
  services. On phones the bar is **Home**, **Boat data**, **Apps** and **More**.
  **Add a phone** is its own task under **More**.
  - **Verify:** open **Apps**, then **More → Add a phone**.
- **Repair and one Restore flow.** The **Maintenance** page is now **Repair**;
  `?tab=maintenance` still works, and its backup jobs are now under **Backups**.
  **Restore** on a saved copy checks it, makes a fresh backup, asks you to type
  `RESTORE` and then starts.
  - **Operational impact:** restoring from the browser needs the protected
    connection. Backups pause services for several minutes.
  - **Verify:** open **Backups**, choose **Restore…** on a copy and then
    **Cancel**.
- **Control Panel.** One Secure app access visitor's wrong passphrases no longer
  make everyone wait; the shared limits remain. The panel serves at most 128
  connections, and a request has 30 s to arrive. Status checks are reused for up
  to 2.5 s. The installer rebuilds the secure gateway.
- **Boat status endpoint.** A new signed-in `GET /api/boat-status` returns a
  state, short reasons, a count and an age. It is a summary, not an alarm.
- **Equipment units.** The Equipment tab accepts the same metric unit names as
  Boat Chat and displays.

### Boat Chat

- **Attention list and clearer answers.** Overview has one status headline with
  the list of what needs attention above the readings, and says when the boat
  cannot be reached. A new answer is shown from its beginning. **Boat Hub** is
  now **Trips & jobs**, browser alerts are under **Settings**, answers have
  **Helpful** and **Not right**, and **Answer style** and **Clear** are under
  **Options**.
  - **Operational impact:** none to set up. Browser alerts work only while the
    page is open and are not an alarm.
  - **Verify:** ask a question, then open **Trips & jobs**.
- **Your own position.** **Trips & jobs** shows your position with its age.
  Positions that Signal K sends as one object are now shown.
  - **Verify:** compare **Your position** with your plotter.
- **Boat Chat status.** Boat Chat no longer says all is well during a Signal K
  `warn`, `alarm` or `emergency`, while the configured bilge check is on, when a
  source cannot be read, or when nothing reports. Overdue jobs appear in status.
  A notification in the `alert` state shows as a notice in both apps, and a
  notification with its own value no longer hides the ones under it.
- **Battery, clock and browser alerts.** A low primary bank stays a warning when
  another reading is missing. A reading a bank never had is not reported as
  missing, and without a primary bank, or a charge sensor on it, the battery
  card is not judged. Readings dated ahead of the boat computer's clock are
  never shown as current. Browser alerts notify for a new or worse item, not for
  a changing number.
  - **Verify:** compare the **Battery** card with your monitor.
- **Boat Chat history.** Shore power history reports real changes only. Fuel
  answers give the date of the first engine data when it is more than a day into
  the period, and say when a request is capped at 365 days. "Last N hours" is
  correct across clock changes. AIS ages include the age of the snapshot.
- **Your boat only in Boat Chat history.** Boat Chat and
  `scripts/cruise-efficiency.py` now ignore readings in InfluxDB that the Signal
  K plugin did not mark as your own boat (`self` = `true`). Pitch, roll and yaw
  are kept by name, because the plugin never marks them.
  - **Operational impact:** no migration. Answers do not change where only your
    boat is recorded. Installs that also record other vessels, such as AIS
    targets, stop mixing them in. Home Assistant history is not affected.
  - **Verify:** ask Boat Chat for your speed over ground for yesterday and
    compare it with your instruments or log.
  - **Warning:** history written by your own Signal K plugin that does not mark
    readings with `self` = `true` no longer appears in Boat Chat answers. The
    data stays in InfluxDB.
- **History indexer.** It does the cheap items first, keeps partial results and
  may run for up to 10 minutes.
- **Boat Chat limits.** A new access or admin code needs at least 16
  characters; codes you already have keep working. Responses over 16 MiB from
  services Boat Chat reads are not used.

### Alerts

- **Alerts keep working when the data disk fails.** A full or read-only data
  disk no longer stops alerts. You are told once when alert storage fails and
  once when it works again. A new low disk space alert starts under 1 GiB free
  and clears at 1.5 GiB.
- **Calmer and more honest alerts.** Bilge "off again" and "Shore power is back"
  wait for 5 unbroken minutes, or 30 when the alarm keeps returning. A renewed
  alarm is not held back. You are told when an alert cannot work: a battery limit
  with no reading, an unreadable bilge or shore sensor, or a battery monitor that
  stops. Setting the clock at start-up no longer fires alerts early. This also
  covers a Home Assistant on another computer that cannot be reached, and a
  battery alert after InfluxDB is turned off.
  - **Operational impact:** with a broken sensor or a nearly full disk you will
    start getting messages.
  - **Verify:** `sudo vesselstackctl alerts test`,
    `sudo vesselstackctl alerts status` and `sudo vesselstackctl doctor`.
  - **Limits:** if both the data disk and `/run` cannot be written, a bilge
    message repeats every minute. A battery monitor that stops while the boat
    computer is off for more than 30 days is not reported. VesselStack alerts are
    not a sole alarm system.
- **Alerts bucket name.** When `INFLUXDB_RAW_BUCKET` is missing, the alerts job
  now uses the same older-install name as Boat Chat.

### Owner data

- **Owner data has its own file.** Chats, feedback, maintenance tasks and
  equipment reporting history move from `boat_memory.sqlite` to
  `boat_owner.sqlite` (`BOAT_CHAT_OWNER_DB`). The cache database can still be
  renamed and recreated when damaged; the owner file never is. Clearing a chat
  and the 180-day prune apply to both files. `/health` reports `owner_store`.
  - **Operational impact:** a one-time copy during the upgrade, needing free
    space of at least twice the size of `boat_memory.sqlite`. The older rows
    stay for now. While the owner file is unavailable, chat answers without
    history and maintenance cannot be saved. Take a backup before upgrading and
    do not skip the update backup.
  - **Verify:** `curl -s http://127.0.0.1:8765/health | jq .owner_store` shows
    `"state": "ok"`, and your tasks are listed.
  - **Rollback:** see **Upgrade and rollback** below.
- **Owner data snapshots and recovery.** The history indexer keeps daily
  snapshots of `boat_owner.sqlite` on the same disk; they do not replace
  backups. New: `vesselstackctl owner-data status` and
  `vesselstackctl owner-data recover`. `doctor` checks the file, and backups
  warn when it is damaged or missing.
  - **Operational impact:** disk space of about 8 times the owner file.
    Snapshots can hold cleared chats while they are kept. `doctor` fails on a
    damaged or missing owner file, and may warn until the first snapshot exists.
  - **Verify:** `sudo vesselstackctl owner-data status` shows `State: ok` and a
    snapshot.
- **Undated maintenance tasks.** A task without a due date can be ticked off and
  edited again instead of being rejected.
- **Owner data copy.** Boat Chat and Telegram pause while the installer copies
  owner data, and start again even after a failure.
- **Missing records are named.** `/health` says `missing` when the owner file is
  gone, `vesselstackctl status` adds an **Owner records** line, and Boat Chat
  names the command to run. `owner-data recover` promises a `damaged-*` folder
  only when there is a file to keep.

### Install and restore

- **InfluxDB failure.** If InfluxDB fails, `install.sh --start` and
  `vesselstackctl start` still start everything that does not need it, then exit
  with an error. The installation stays unfinished until a run succeeds.
- **Restore checks.** Restore from the command line refuses an archive that
  differs from this computer's record of it. `--ignore-backup-record` overrides
  that, and an archive with no record gives a warning. Restore checks the bytes
  it unpacks.
- **Reading index after restore.** A successful restore refreshes the reading
  index at once; `doctor` may report it as old for a few minutes.
- **Interrupted reading jobs.** From 0.20.0 on, a backup or update that
  interrupts a reading job no longer leaves it marked as failed. During the
  update from 0.19.x, the old version takes the backup, so an interrupted job may
  show as failed until its next run, usually within 5 minutes (sampler) or
  30 minutes (index).
- **Home page refresh after a restore.** A restore that succeeded could leave
  `vesselstack-homepage-refresh.service` failed with "A restore did not finish".
  The check now looks again, and the restore queues the refresh once more.
- **Restore helpers.** Restore rebuilds the settings loader, its parser and the
  restore journal helper from the restored release.
- **Owner accounts.** A first installation at a terminal ends by waiting for the
  Home Assistant and Signal K owner accounts (`continue` skips). Updates and
  unattended runs only warn.
- **Port check.** Once VesselStack runs its own copy of a service, a second copy
  on another port is a warning.
- **NMEA 2000 start fix.** `vesselstack-socketcan.service` no longer fails when
  the CAN interface is already up. CAN traffic pauses briefly when the unit
  starts.
- **AIS-catcher service name.** The component version list
  (`component_versions.py --json`) now names the compose service `ais-catcher`
  instead of `ais`.
- **Status service list.** `sudo vesselstackctl status` takes its core service
  list from the shared registry, with no change in output today.
- **Upgrade and rollback.** The upgrade copies your records once, as described
  above. The other changes need no action. The installer refuses downgrades, so
  you cannot reinstall 0.19.x over 0.20.0. To go back, restore the backup taken
  before the upgrade. The restored system does not have anything added or
  changed after that backup, and chats are not moved between releases. The
  restore keeps the replaced folders as `*.pre-restore-STAMP` and does not merge
  them back. See the
  [upgrade guide](docs/UPDATING.md#upgrading-to-0200).

### For developers

- **Ontology.** `docs/ONTOLOGY.md` documents the concepts, stores, units and
  open design decisions.
- **Drift tests.** New tests stop duplicated definitions drifting apart.
- **Packages built on a Mac.** They no longer carry extended-attribute headers,
  which printed many `LIBARCHIVE.xattr` warnings when unpacked on a Pi. Published
  packages are built on Linux and were not affected.
- **Documentation pictures.** Retaken with fictional data after small fixes to
  App Store headings, the phone bars, dialog field spacing and the next backup
  time; the setup wizard pictures are unchanged.
- **Worktree rule.** `AGENTS.md` now asks contributors and coding agents to work
  in a separate Git worktree and keep the main checkout clean. This has no effect
  on installed boat computers.

### Validation

- **Validation status.** Automated checks, plus the new
  layout of both apps with fictional data in one desktop browser engine. It has
  not been tried on real phones. An upgrade from 0.19.0, an owner records recovery
  and a rollback by restore were rehearsed twice on a Raspberry Pi 4 test
  computer. The home page refresh fix came after the second rehearsal and is
  covered only by tests. See [validation](VALIDATION.md#0200-release-validation).

## 0.19.1 - 2026-12-23

- **Port preflight.** Installs, release updates, component updates and app
  activation inspect Docker publications and Linux TCP listeners before making
  changes. A running service from the current installation is allowed to keep
  its port during an update.
- **Control Panel recovery.** When an unrelated configurable port is occupied,
  the panel can save a suggested available port after explicit confirmation and
  asks the owner to retry. Unknown listeners and possible duplicate services do
  not receive an automatic replacement.
- **Duplicate protection.** The check recognizes common managed containers and
  VesselStack services on host networking. It does not stop, remove or adopt a
  service, and custom or renamed programs may still require owner review.
- **Validation status.** Automated port, Control Panel, component-update and
  clean-install checks pass. Physical lab, Home Assistant hardware and boat
  validation remain pending.

## 0.19.0 - 2026-12-22

- **Control Panel.** Home, Apps and Equipment stay in the bottom bar on phones.
  Wider screens use a grouped sidebar. Home highlights the next setup step,
  Apps shows problems first and Settings groups fields by topic.
- **Boat data.** Readings on an open page age out after 15 minutes. Use
  **Check again** on Home to request a new reading. Selecting a source shows
  guidance without saving it.
- **Optional Home Assistant dashboard.** Preview revision 3 with
  `sudo vesselstackctl ha-setup plan`. Boat shows battery voltage when charge
  is missing, reports unknown engine state when RPM is inconclusive and hides
  the map when position is stale. Open System to see which readings are
  missing. See the [upgrade guide](docs/UPDATING.md#upgrading-to-0190) before
  regenerating managed files.
- **Earlier documentation note.** The 0.18.0 lab Raspberry Pi upgrade record
  is preserved in [VALIDATION.md](VALIDATION.md#0180-release-validation).
  Browser, phone, Home Assistant entity picker, AIS serial device, fresh
  install, offline upgrade and boat checks remain separate validation work.
- **Validation status.** This version records no physical lab or boat
  acceptance. Synthetic Chromium and WebKit flows cover expiry, retry and the
  narrow phone source picker. The 207 Home Assistant tests and three JavaScript
  suites passed on the feature branches. Physical lab, Home Assistant hardware
  and boat checks remain pending. See
  [validation](VALIDATION.md#0190-release-validation).

## 0.18.0 - 2026-12-20

- **Upgrade notes and known limits.** No stored setting names, values or
  settings-file format change, and there is no data migration. Rollback is the
  normal one: reinstall the previous release. On an installed system the
  **Backups** tab now shows the last scheduled backup result, which it never
  showed before. Asking Signal K for read access still needs one terminal
  command (`sudo vesselstackctl signalk-token request`). The setup wizard and
  Settings screenshots in the documentation predate the choice lists. Verified
  so far: the Python suite and Control Panel page scripts on macOS, and GitHub
  CI (test, service-integration, displays-esphome-config, readme-policy) with
  the Linux steps repeated on a local ARM64 Ubuntu machine. Nothing in this
  release has been run on a Raspberry Pi, phone or boat yet; see
  [validation](VALIDATION.md#0180-release-validation). Rebuild offline bundles
  for this version.
- **Settings offer choices instead of blank boxes.** Boat type, Boat Chat
  models (by provider), Ollama address, AWS region, low-battery voltage, alert
  repeat and stale-data times, Signal K and AIS-catcher versions, CAN speed,
  data retention, the system log limit and the Home Assistant address are now
  pickers with an **Other…** entry that reveals the original text box. Listening
  addresses for data services, Home Assistant, Boat Chat and Node-RED use the
  **This computer only** or **Devices on the boat network** choice; changing the
  data services or Node-RED from this computer only to anything else (including a
  typed address) asks for confirmation on Save and on Save and apply. The
  Control Panel's own address stays a plain text box with its original help. Watchdog, scheduled backup and remote access pickers use plain words.
  Saved values and the settings file format are unchanged, and an unlisted saved
  value shows as **Other** and survives a save untouched. Shortening how long raw
  readings are kept now asks for confirmation. Help text no longer says
  settings apply "when you reinstall"; choose **Save and apply**. The new
  `common/setting_choices.py` is added to the installer and release package.
  Rollback: reinstall the previous release; stored settings are unaffected.
- **Settings list what the boat computer finds.** Timezone is a searchable list.
  Untrusted network interface, CAN interface and AIS receiver device list the
  connections and USB devices found (AIS keeps **Any USB receiver** as the
  default). Bilge and shore power alert entities list Home Assistant sensors and
  switches when a Home Assistant address and token are saved and it answers.
  Settings never waits for Home Assistant: the text box and a short note show
  first, the panel asks in the background and the list fills in shortly after
  without touching unsaved edits. Blank values that mean "use the default"
  (alert repeat, stale-data time, system log size, Prometheus history) now show
  the default as chosen; the Signal K and Home Assistant addresses show Not set
  until chosen, because a blank address means not configured. Boat type is
  one list in the setup wizard and Settings. Stored settings are unchanged. The
  new `control-panel/discovery.py` is added to the installer and release
  package. Rollback: reinstall the previous release.
- **Control Panel: fewer terminal dead ends.** Home shows a **Finish setup**
  card (passphrase, Signal K and Home Assistant owner accounts, Signal K read
  access, first backup, first reading) as Done, To do, Checking or Couldn't
  check, each with one link or instruction, hidden when all are done. It
  reports and sets nothing up. It appears at once; the slower checks show
  Checking and the page asks again (every 1.5 s, at most 12 times). Opening Home
  sends `GET /api/first-run`, which reads the sign-in settings and backup
  status. The panel sends Signal K requests with the saved read token (the battery
  branch and, only when it is empty, `propulsion`, `environment/wind/speedApparent`,
  `environment/depth/belowTransducer` and `navigation/speedThroughWater`; never a
  position or identity path) and no Home Assistant request. It also runs
  `vesselstackctl claim` (15 s limit), which asks each service's public sign-in
  status with no token (Signal K `/skServer/loginStatus`, Home Assistant
  `/api/onboarding`). Only a real To do or a transient failure keeps the card
  open: an expired result is answered from the old one while it refreshes, a
  Signal K run separately (native or existing) is reported as not checked and no
  longer holds the card open, and a Signal K with no readings yet leaves the
  reading step out and says so. The owner
  account step names only what was checked and is left out when there is nothing
  to claim. `claim` creates nothing but is not strictly read-only: while
  `VESSELSTACK_DISABLED_COMPONENTS` still lists the retired `heimdall` it tidies
  that line in `vesselstack.env`, so the panel skips it then and shows Couldn't
  check. A waiting Signal K access request is now found on an installed system.
  Asking Signal K for access still needs `sudo vesselstackctl signalk-token request`
  in a terminal; the card says so and shows it. Boat data shows the Bluetooth
  steps inline and its docs link now points at a real heading. After a failed
  update the notice leads with **Backup & recovery**. The backup folder,
  schedule, time, copies to keep and the system-disk allowance are edited only
  on **Backups** (Settings links there; stored values unchanged). The Backups
  card showed no last scheduled backup on installed systems because the panel
  looked for it relative to its working folder; it now reads the real system
  path. `/api/status` and `/api/operation`
  answer an unsafe install folder with a plain JSON message that says what to
  do next, instead of closing the connection; other failures are logged by
  exception type and no longer shown as that message, and the raw refusal text
  no longer reaches the page from other actions (the check itself is unchanged). New files `control-panel/first_run.py`
  and `control-panel/static/first-run.js`, added to the release package; new
  endpoint `GET /api/first-run`. Rollback: reinstall the previous release.
- Setup wizard: boat type, time zone, NMEA 2000 adapter and firewall connection are now choice lists with an "Other…" option instead of blank text boxes. Saved values outside a list appear under Other. Falls back to the text box when no connections are found or the browser cannot list time zones. The saved configuration file is unchanged.
- Boat Chat: Settings uses choice lists with a recommended value (and an Other option) for answer length, background information limit, command wait time and AWS or Google Cloud region, and moves command paths and the Claude spending limit under Advanced. Stored settings and the settings API are unchanged.

## 0.17.0 - 2026-12-18

- **Offline installation and recovery.** Verify Docker 29’s untagged image
  indexes against the release pins and target platform. On Debian 12 the
  gateway now checks HTTPS from its own credential context before reporting
  readiness. Rollback restores Boat Chat’s prior network address.

- **Guided secure app access for existing installs.** Settings now offers a
  reviewable 30-minute preview with a QR setup link before activation. The
  temporary HTTP page never accepts passwords; verify the CA fingerprint out
  of band with `sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout
  -sha256 -fingerprint`, then enable from the HTTPS Settings link with the
  current Control Panel passphrase. Activation applies saved settings and
  restarts services. Managed Signal K clients using TCP 3000 may lose access;
  external Signal K servers are unaffected, and Home Assistant direct LAN
  access is blocked while host/container access remains. Offline boats need a
  bundle prepared with `--with-gateway` (and `--with-apps` for optional apps),
  Docker Engine 28+, `avahi-daemon`, `avahi-utils` and `nftables`. See
  [secure app access](docs/APPS.md#secure-app-access) and the [Control Panel
  guide](docs/CONTROL_PANEL.md#enable-secure-app-access-from-an-existing-installation)
  for rollback and recovery.

- **Boat Chat AI provider settings.** Control Panel and Boat Chat now present a
  friendly primary/fallback provider choice, including **Local (offline)**.
  Keys remain write-only, Save does not contact a provider, and Save and apply
  may restart affected services. Hosted providers can incur fees and send the
  allowed context off the boat. Vercel is pinned to
  `https://ai-gateway.vercel.sh/v1`. Any legacy `BOAT_CHAT_BASE_URL` override
  is ignored. OpenAI-compatible services require an HTTPS base address (or
  exact loopback HTTP), an exact model ID and a replacement key when the
  destination changes. Redirects and ambiguous destinations are refused.
  Verify with a known non-sensitive question and roll back by selecting Local
  or restoring the previous provider settings.

- **Guided Dockge installation.** When secure app access is enabled and a panel
  passphrase is set, **Apps → App Store → Advanced → Dockge → Install** asks for
  explicit whole-computer access consent, installs the verified app and keeps
  the one-time setup handoff in memory only. **Set up Dockge** opens Dockge's
  native first-administrator screen; use a separate unique password. If the
  handoff is interrupted, **Installed → Open** remains available. Custom
  projects require separate backups and restores. Existing SSH/CLI fallback
  remains documented for 0.16.0.

## 0.16.0 - 2026-12-18

This release makes Backup & Recovery easier to manage from a phone and keeps
recovery safe when the installer replaces system files. Scheduled backups remain
off until an owner turns them on.

### Backup & Recovery

- **Phone-first backup view.** The Control Panel stacks backup actions on narrow
  screens, keeps the schedule and retention choices together, and shows where
  each copy lives with the copy count.
- **Safer recovery.** A verified restore reinstates the archived controller
  automatically and preserves the configured cooling-limit service during the
  recovery window. Recovery still replaces newer settings and readings.
- **Verified exports.** Downloaded backups include the archive and its checksum
  in one ZIP. Browser recovery also requires the installation's local receipt,
  so an exported copy is for safekeeping or manual recovery on another system.
- **Owner controls.** The backup view shows the next run, the selected location,
  retained-copy limit and whether scheduling is off. The default is 2 automatic
  copies. Existing scheduled backup settings are preserved by an upgrade. Fresh
  installations leave scheduling off until an owner enables it. Manual and
  update copies are kept separately.

### Validation status

The installed 0.15.0 lab build upgraded to 0.16.0, after which the retention
revision was reapplied. Fourteen units and seven containers returned healthy,
scheduled backups stayed off, the telemetry indexer passed after a manual retry
following the first update, and same-disk backup and restore passed. Mobile Chromium checks passed
at 320px and 390px, including dark mode at 390px. Physical-phone setup,
recovery from an independently stored drive, fresh-media installation and live
instrument readings remain follow-up checks.

## 0.15.0 - 2026-12-17

The Control Panel now includes Apps, an App Store and optional local HTTPS access.
See [upgrade guidance](docs/UPDATING.md#upgrading-to-0150) before changing access settings.

### Alerts, watchdog and recovery qualification

- **Alerts status.** Home → Systems now shows **Disabled** when `ALERTS_ENABLE` is
  off, and **Stopped** when alerts are enabled but their timer is inactive. The
  Control Panel still warns when the timer runs while alerts are disabled. Boat
  alerts in **Settings → Boat Chat** remain separate from the Telegram chat bot.
- **Watchdog diagnostic.** `vesselstackctl doctor` recognizes an active kernel
  watchdog and reports its current timeout when available, even when the kernel
  reports a maximum of zero. When the maximum is zero, the installer leaves the
  VesselStack timeout unset; when the field is unreadable, it follows its
  documented fallback. Do not change a working operating-system watchdog without
  checking the [watchdog guidance](docs/REFERENCE.md#unattended-operation-and-power).
- **Restore fixture.** The regression fixture isolates host service discovery so
  additional host units do not create a false fixed-unit failure. This is test
  evidence only. A live restore is still pending.

**Validation.** The lab Pi recovered its services after reboot. A separate
empty-cache test verified image loading and offline startup preflight. The owner
approved stable publication with the remaining physical and live checks listed
in [VALIDATION.md](VALIDATION.md#0150-changes).

### Apps and private access

- **Offline setup.** Check every imported image before reporting success.
  Homepage, the secure gateway builder, Dockge and Uptime Kuma can use
  release-verified platform image IDs when an import loses the registry name.
  Existing version pins and explicit app consent still apply.

- **Apps.** The Control Panel now has a phone-first **Apps → Installed** and
  **App Store** view for managed web apps. Uptime Kuma is optional. Dockge is
  a private add-on that requires explicit administrator consent because it can
  control the boat computer.
- **Secure app access.** Opt in during setup or set `SECURE_APP_ACCESS=true`
  with a Control Panel passphrase. The installer creates a local HTTPS panel
  on `9443`, with setup and QR flow on `9442`. Verify the certificate
  fingerprint and test with the boat's internet disconnected. For managed
  Signal K, direct network access to TCP port `3000` is blocked; external
  Signal K servers are unaffected. Docker Engine 28 or later is required.
- **Operational impact.** Managed dashboard ports move behind loopback and
  the private HTTPS panel. Existing direct dashboard URLs, Homepage shortcuts
  and affected LAN integrations may need updating. App changes make a
  verified backup and can pause managed services. Each app keeps its own
  sign-in and credentials.
- **Verify.** Run `sudo vesselstackctl apps list --json`, open an app from
  **Apps → Installed**, check a fresh dashboard reading, then run
  `sudo vesselstackctl doctor`.
- **Rollback.** Disable an app to keep its data. To remove secure access, set
  `SECURE_APP_ACCESS=false`, rerun the installer and remove the trusted
  certificate from client devices. Restore the verified pre-update backup for
  a failed release update. Dockge and custom projects need their own backups.

## 0.14.2 - 2026-12-17

VesselStack 0.14.2 contains merged changes from #89–#92. See [GitHub Latest](https://github.com/jclima/VesselStack/releases/latest)
for the current stable release. Physical Raspberry Pi, live instrument and live
Signal K delivery checks are pending.

### Open and modular

- The README leads with why VesselStack is open source and modular, and documents
  the component model, owner responsibilities and recovery boundaries.

### Delivery tooling

- `scripts/deliver.py` builds the tracked release package and pinned installer from
  one clean checkout, verifies signed tags and GitHub assets, and previews or
  explicitly applies a guarded update to an existing Pi. Drafts and pre-releases
  are refused for deployment. It does not publish a release or imply permission to
  deploy.

### Signal K and units

- Setup and the Control Panel recognize a locally running existing Signal K server
  as an external, read-only component. Discovery is bounded, sends no credentials,
  and does not override a saved or explicit choice.
- The Control Panel and terminal wizard display boat length and beam in the selected
  units while storing `BOAT_LOA_M` and `BOAT_BEAM_M` in metres. Boat Chat presents
  supported Home Assistant readings and history comparisons in the selected or
  explicitly requested units without changing stored source values.

**Operational impact.** Existing Signal K mode remains owner-managed. Unit conversion
is presentation-only. Delivery application makes a verified backup and can pause
services; review the named backup before proceeding.

**Verify.** Run `sudo vesselstackctl doctor`, check **Home → Systems** for an existing
Signal K status, switch units and compare dimensions and a Boat Chat reading with the
instrument, then use `./scripts/deliver.py build` and `./scripts/deliver.py verify v0.14.2`
from the trusted release checkout. Physical and live checks remain outstanding.

**Rollback.** Restore the verified pre-update backup with `sudo vesselstackctl verify-backup FILE` followed by `sudo vesselstackctl restore FILE --yes`. For a
presentation-only unit issue, restore the previous unit selection. Revert delivery
tooling changes in source; do not manually overwrite a live installation.

## 0.14.1 - 2026-12-16

0.14.1 was the current release (GitHub Latest) at publication. The clean-install and offline-update
checks on physical Raspberry Pi media have not been run. Live-data qualification is pending.

### Update one component (experimental)

Wait for the next VesselStack release when you can. If you need to [update one component](docs/UPDATING.md#update-one-component-experimental) sooner, VesselStack now checks your backup folder before downloading the image. By default, an unmounted drive stops the update. Mount it at the path shown and try again, or change the backup folder in **Settings**.

- **Operational impact.** Both `--yes` and **Update version…** check the drive again after the download. By default, if it disappeared, the running stack and settings stay unchanged. A verified backup still pauses the whole stack. You cannot skip it.
- `vesselstackctl component update` honors `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true`, but it never offers the one-time system-disk choice or accepts `--allow-unmounted`.
- **Verify.** Run `sudo vesselstackctl component update ID VERSION --plan`. You should see a preview or a reason and a fix for an unmounted drive. Neither downloads an image.
- **Rollback.** [Restore the verified pre-update backup](docs/UPDATING.md#rollback). You lose readings and changes made since that backup.

## 0.14.0 - 2026-12-16

0.14.0 was the current release (GitHub Latest) at publication. The clean-install and offline-update
checks on physical Raspberry Pi media have not been run. Live-data qualification is pending.

The setup wizard now has four screens. Control Panel Home shows your latest
boat reading. In Settings, you can save changes and apply them later.
Boat Chat shows the readings behind an answer and when they were taken.
Telegram answers are less detailed. Ask about location and trips in Boat Chat on the boat.

Nothing in this change set widens default network access.
The Control Panel, Boat Chat and the setup wizard start without waiting for a reverse DNS lookup.

- The setup wizard uses four screens and separates the three installation commands. Wrapped lines are indented, and each command remains on its own line when copied.
- The Control Panel and Boat Chat check host names without DNS. Both the Control Panel and `sudo vesselstackctl panel-link` now create pairing links for either app without DNS.
- By default, both apps now reject addresses found only by the name resolver. These addresses no longer appear in pairing links. One example is an `/etc/hosts` entry for an IP address the boat computer does not have. For a custom name, add it to `CONTROL_PANEL_ALLOWED_HOSTS` or `BOAT_CHAT_ALLOWED_HOSTS` in the matching settings file. These settings allow requests under that name without adding it to pairing links.
- Fixed a problem that prevented Control Panel Boat Chat pairing links on systemd 256 or later systems, such as Debian 13 and Raspberry Pi OS trixie, in every release from 0.6.3 through 0.13.0, including stable 0.12.0. Explicit `User=root` combined with a seccomp-backed directive dropped `CAP_SETUID`; `NoNewPrivileges=true` keeps it dropped. Debian 12 (bookworm) and systemd 252 were unaffected. On older releases, `sudo vesselstackctl panel-link --for chat` remained a workaround.
- Refreshed documentation screenshots now identify fictional sample data.
- On Control Panel Home, system cards that show Restart, Stop and **Update version…** now wrap the buttons onto a second row instead of running past the card edge or widening the page.
- `tests/test-displays-bridge.sh` waits for the test Signal K container name to resolve before timing checks, keeps it alive for 60 s instead of 32 s, derives reconnect waits from the bridge's maximum backoff, and prints the bridge log, container state, and name-resolution probe on failure.

### Update one component (experimental)

Wait for the next VesselStack release to get the version tested with the rest of the stack.
If you need a newer version sooner, you can [update one running container](docs/UPDATING.md#update-one-component-experimental)
from the Control Panel or with `sudo vesselstackctl component update ID VERSION --plan`
followed by `sudo vesselstackctl component update ID VERSION --yes`.

- **Operational impact.** A verified backup pauses the whole stack. The new version stays pinned across VesselStack releases. The dialog labels this option **Experimental**, recommends waiting and shows an example for the selected component.
- Home Assistant 2026.8 moves web settings into its own interface. After that, VesselStack refuses `sudo vesselstackctl lan local`, the Control Panel **Settings** field is read-only and `sudo vesselstackctl doctor` reports the change as information.
- The updater rejects version numbers with leading zeros. If a check or download fails before the update, you see what went wrong and that nothing changed. If the running image differs from your settings, you see the command to run.
- **Verify.** The startup check waits up to 300 s for Home Assistant. It tells you whether the new image is still running or the container stopped. If it is still starting, wait a few minutes and open Home Assistant before restoring.
- **Rollback.** You see why an update failed, including settings file problems. After the version is pinned, you also get the restore command if the update fails or is interrupted. `sudo vesselstackctl component versions` explains how to return to the release default for components without one-way data changes. For components marked `*`, restore a verified backup to go back to an older version.

### Boat Chat

On the boat, **Overview** shows the readings you set up. Equipment that stops
sending readings stays visible as **Not reporting**. Open **Sources and reading
times** under an answer to check its readings in your boat's local time.

[Telegram](boat-chat/README.md#telegram-bot) is off by default (`TELEGRAM_ENABLE`).
Answers are less detailed. Boat Chat gives the model a fixed list of readings
that excludes position, with standard labels and UTC times, a notification
count and whether the boat watch is OK.
The bot relays only answers marked for Telegram. Telegram receives
your question as typed and can receive your boat's name. Use Boat Chat on the
boat for location, nearby vessels, trip summaries and watch details.
The About dialog keeps the VesselStack safety statement word for word, even when the page
title is rendered with your boat name.

- **Operational impact.** The web chat endpoint `POST /api/chat` returns HTTP `503` when the answer model is unavailable. You can still inspect the readings. Boat Chat asks you to confirm a hosted provider before saving. Browser alerts work only while the page is open.
- **Verify.** Ask about a known reading and open **Sources and reading times**. Check the time against your instrument.
- **Rollback.** To keep answers on the boat, choose an on-boat provider and remove any hosted fallback. See [Boat Chat](docs/BOAT_CHAT.md).

### Control Panel

Home shows **Latest boat reading** in your `BOAT_UNITS`. **Check your systems**
opens when something needs attention. Cards explain problems in plain words.
Choose a source in **Boat data** for instructions. In **Equipment**, choose
**Find readings**. **Sign out** forgets this device.

- **Operational impact.** **Save and apply** can restart affected services. To wait, choose **Save only**, then **Apply saved settings** when ready. For display access, change only `MQTT_BIND_ADDRESS` and rerun the installer.
- **Verify.** Check the source and time of your first reading on Home. After applying settings, check the affected service.
- **Rollback.** Restore your previous values and choose **Save and apply**. For a manual MQTT change, restore the previous address and rerun the installer.

### Setup wizard

Complete four screens, **Your boat**, **Where your data comes from**, **Who can open it** and **Review**. Open **Advanced** for optional settings.

- **Operational impact.** **This computer only** remains the Control Panel default. To share it during interactive setup, confirm a passphrase of at least 12 characters. Plain HTTP sends it unencrypted. Use only a network you trust.
- **Verify.** Check dashboard and Control Panel access separately on **Review**.
- **Rollback.** Go back before saving or run `sudo vesselstackctl panel-access local` on the boat computer after installation.

### Installer and commands

The guided installer shows six steps and asks about 25 questions on a new
installation. Command help puts everyday tasks first. `sudo vesselstackctl urls`
explains which services stay on the boat computer.

- **Operational impact.** If missing owner accounts are the only failed check, the installer exits with status `0`. It says "Installed. One step left." or, if Signal K approval is also pending, "Installed. Two steps left." Standalone `sudo vesselstackctl doctor` still flags missing accounts.
- **Verify.** Run `sudo vesselstackctl claim` and create your accounts from a trusted device immediately. The first visitor becomes the owner. Approve any pending Signal K request within one hour, then run `sudo vesselstackctl doctor`.
- **Rollback.** For an upgrade, follow the [backup and restore instructions](docs/UPDATING.md).

### Instrument displays

`sudo vesselstackctl display add ID` chooses the board when only one is supported.
The generic first page shows speed over ground, depth, battery voltage and course.
The catalogue uses plain names and recognises both engine temperature paths.

- **Operational impact.** Existing pages stay in place. New pages prefer a saved battery voltage, then a live one, then battery `0`.
- **Verify.** Check the battery and depth units in **Displays**. After sending the page, check the readings on the screen.
- **Rollback.** Restore the previous layout and send it again using the [display guide](docs/DISPLAYS.md).

### Dashboards and alerts

Homepage names tasks such as **Ask your boat** and **See charts and history**.
Grafana opens Boat Overview with collapsed rows and plain series names.

- **Operational impact.** First readings and Boat Overview follow `BOAT_UNITS`. The installer sets the Grafana units. The Home Assistant low-battery blueprint keeps its 12.0 V default and now asks you to set your own value.
- **Verify.** Expand a row and compare the units with [the reference](docs/REFERENCE.md#grafana). Check your threshold against the battery manufacturer's guidance for your system voltage and chemistry. Alerts stay in Home Assistant until you add a notification action.
- **Rollback.** Restore your previous threshold in the automation. To restore dashboard units, restore the previous `BOAT_UNITS` and rerun the installer.

### Documentation and brand

The guides take you from preparing a Raspberry Pi to checking your first
reading. The banner and guides explain how VesselStack and VesselTwin work
independently.

- **Operational impact.** You need no VesselTwin account to use VesselStack.
- **Verify.** Follow [Getting started](docs/GETTING_STARTED.md) and check the [validation limits](VALIDATION.md#0140-changes).
- **Rollback.** If you use an older release, follow the guides that came with it. You do not need to change any settings.

### Upgrade notes

See the [0.14.0 upgrade notes](docs/UPDATING.md#upgrading-to-0140) before updating.

## 0.13.0 - 2026-12-10

Pre-release. Physical Raspberry Pi acceptance and the lab soak remain pending.

### Changed

- The Control Panel, setup wizard and Boat Chat use the VesselStack v5 marks and teal actions in light mode.
- Boat Chat shows the readings behind an answer and their observation times when available. Onboard models can use the boat's location. Hosted answers explain when location context is missing.
- Fresh managed Signal K installs can preload the verified VesselTwin for Signal K 0.3.0 package. Existing plugin installations keep their version.

## 0.12.0 - 2026-12-09

Stable release, promoted to GitHub Latest on 2026-12-09 after explicit owner approval while the 48-hour health soak was still running.

### Added

- Bluetooth discovery for Home Assistant and VesselStack-managed Docker Signal K uses scoped BlueZ D-Bus proxy sockets by default. `auto` detects a local adapter and host prerequisites, while explicit `true` requires them and `false` preserves an opt-out, including earlier saved `false` settings.
- Govee Bluetooth and Govee lights local are available through Home Assistant's built-in integrations and the Control Panel integration picker. Online installs preload the pinned Wyze 0.1.41 integration without replacing an existing Home Assistant configuration. Offline installs skip that optional download. Wyze setup still requires the owner's account and API credentials.

### Changed

- Signal K Bluetooth access applies only to the managed Docker mode. Native and existing Signal K installations retain their own integration and plugin setup. A BLE plugin remains required for Signal K device readings.

### Release validation

- The signed-tag workflow built the release assets. A lab Pi 4 upgraded from 0.10.0 with a verified backup. The wizard resumed after refresh, Display Preview showed an unsaved draft, and Boat Chat opened Home Assistant at its first-owner setup screen.
- Live telemetry replay, the Home Assistant dashboard after sign-in, and on-device display behavior remain unverified. See the [physical Raspberry Pi acceptance checks](VALIDATION.md#needs-a-raspberry-pi).
- See the [0.12.0 upgrade notes](docs/UPDATING.md#upgrading-to-0120) for opt-outs and how to restore a verified pre-update backup.

### Owner experience

- The setup wizard resumes after a refresh in the same tab. It restores the current step, checklist and non-secret answers. Vessel and Storage errors appear beside the affected field, including when the server rejects a save.
- **Check boat data** shows the reading, its source, its observation time and whether it was fresh at the last check. The selected route offers settings shortcuts or setup instructions for NMEA, Wi-Fi, Ethernet and Bluetooth.
- On phones, **More** opens Displays, Updates and Maintenance. Status refresh preserves focus in Control Panel and Boat Chat. The selected component filter has stronger dark-mode contrast.
- **View preview** shows the draft display layout before saving. If the layout holds fewer values, the preview shows what fits and keeps the full draft.
- Boat Chat browser alerts work with passphrase, paired-device and access-code sign-in. Overview uses the configured Home Assistant address for dashboard links and shows network or SSH guidance when it cannot infer the address.
- Settings distinguishes a saved edit from the result of **Apply**. The confirmation explains that the existing installer start path can restart or recreate affected services.

### Verification

- The legacy Compose test reads the full image list before it checks the Grafana override. This avoids a broken-pipe failure while preserving the version assertion and Docker’s exit status.
- Browser checks used local fixtures. Live Home Assistant, the boat computer and physical displays still need release validation.

## 0.11.1 - 2026-12-08

A patch release on 0.11.0. It carries the changes from [#71](https://github.com/jclima/VesselStack/pull/71) that were held back from
0.11.0: the `signalk-vesseltwin` 0.2.4 pin, the optional (warn-and-continue) preload, wider SocketCAN provider detection and the
Homepage VesselTwin guide tile. None of them is in 0.11.0. It is a pre-release on top of 0.10.0, which is the stable release
(Latest since 2026-12-06).

### Added

- **Homepage: VesselTwin connection guide link.** A plain `href`-only tile to `https://www.vesseltwin.io/connected-boat`, listed
  last, shown while `SIGNALK_VESSELTWIN_PRELOAD` is `true` (the default) and hidden when it is `false`; Homepage loads never call the
  external site.

### Changed

- **`signalk-vesseltwin` is pinned to 0.2.4** (was 0.2.3; the archive hash and package identity checks in
  `scripts/preload-signalk-vesseltwin.py` are updated, 0.2.4 contains the short-trip runtime fix). Fresh managed Docker/native installs
  preload 0.2.4 when the optional archive is available; an installed copy is never overwritten, so a boat that already has the plugin
  keeps its version and updates it from the Signal K Appstore. The wizard text, `vesselstack.example.env`, THIRD_PARTY_NOTICES and
  the VesselTwin guide say so.
- **The optional VesselTwin archive no longer stops a local install.** When the pinned archive cannot be fetched (no network, a
  timeout or an offline install), the preloader exits 12 and `install.sh` prints a WARN, continues locally and keeps
  `SIGNALK_VESSELTWIN_PRELOAD` for a later retry. An integrity or identity failure still stops the installation (exit status
  unchanged). A truncated or dropped download (including `IncompleteRead`) counts as unavailable too; an unreadable
  `VESSELSTACK_VESSELTWIN_ARCHIVE` override file stays fatal. The offline WARN is printed once. Previously an offline or
  temporarily unreachable archive was a hard error.
- **`configure-signalk-datapath.py` detects both SocketCAN provider shapes.** Signal K has stored the CAN interface both in the
  provider options and in nested `subOptions`; either is now recognised as the owner's existing connection, so a rerun does not add
  a duplicate provider and keeps the owner's configuration. Rollback: revert this change.

### Documentation

- **VesselTwin preload docs corrected for warn-and-continue.** `docs/VESSELTWIN.md`, `docs/DEPLOYMENT.md` and
  `docs/GETTING_STARTED.md` no longer say a missing plugin makes a fresh offline install fail (that is 0.11.0 and earlier; from
  0.11.1 it warns and continues, and `SIGNALK_VESSELTWIN_PRELOAD=false` avoids the warning). The README now says the Homepage
  VesselTwin tile also shows with `SIGNALK_MODE=existing` and when the plugin is not installed, and is hidden by
  `SIGNALK_VESSELTWIN_PRELOAD=false`. An `install.sh` comment was corrected (no behaviour change).

### Upgrade notes

- **`signalk-vesseltwin` 0.2.4 is preloaded only on a fresh managed install** (or when the plugin is absent); an installed plugin is
  left as it is. An unreachable optional archive is now a warning, not an installer failure.
- **Update from 0.11.0, 0.10.0 or 0.10.1** with the pinned installer, `sudo vesselstackctl update <release dir>` (see
  [Updating](docs/UPDATING.md#upgrading-to-0111)) or the Control Panel (tick **Include early test releases**). There is no new
  token approval and no new required setting. From 0.9.x, read the 0.10.0 upgrade notes below as well.

### Rollback

Downgrades are refused: the 0.11.0 installer stops at preflight with "Downgrade from 0.11.1 to 0.11.0 is not
supported" and changes nothing. The way back is restoring the verified pre-update backup that `sudo vesselstackctl update` and
the Control Panel make before installing (unless you chose to install without one):

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

To undo only a new behaviour while staying on 0.11.1, use the rollback given in its entry above.

### Release status

Pre-release. Checked by the unit and shell test suites and CI. The update path has not yet been exercised on a physical Raspberry
Pi; that is to be done on the maintainer's boat Pi. It is not marked Latest until the [DEPLOYMENT.md](docs/DEPLOYMENT.md)
section 7 checks and the 48-hour soak pass; boats stay on 0.10.0, the stable release.

## 0.11.0 - 2026-12-07

A minor release on 0.10.1. It adds two opt-in Home Assistant helpers (`vesselstackctl ha-setup`, a starter configuration, and
`vesselstackctl ha-influx`, Home Assistant history in InfluxDB), `vesselstackctl doctor --wait`, opt-in Bluetooth adapter
recovery for Home Assistant, and keeps the InfluxDB read token across updates on InfluxDB 2.9. Everything new is off unless you
turn it on or run the command. It also adds two owner-facing Control Panel additions (an **Equipment** tab that pins an observed
reading to the onboard Homepage and a **Set up boat data** guide), and points the first-install instructions at the GitHub Latest
(boat-stable) release instead of a pinned pre-release. It is a pre-release on top of 0.10.0, which is the stable release (Latest since 2026-12-06).

### Added

- **Equipment tab: pin an observed reading to the onboard Homepage.** The Homepage has an **Equipment** tile (a plain link to the
  Control Panel's Equipment tab, `/?tab=equipment`, or the SSH-tunnel guidance on a loopback-only panel). After the usual sign-in
  the owner picks a battery bank or generator-hours reading from Signal K or Home Assistant, checks its source, unit and observation
  time, names it and chooses **Pin to dashboard**; a pinned reading becomes a Homepage tile that shows the saved value and its
  time (in `BOAT_TIMEZONE`) until a fresh one is pinned. **Save for later** keeps a draft, **Replace equipment** retires a record and
  keeps its last observation and the replacement time. Signal K is read with its configured read access (including the read token);
  Equipment only checks local network or loopback addresses. Mappings, pins and the draft live in `config/equipment.json` under the
  installation root (the normal backup includes it). New files: `common/equipment.py` (installed into `$VESSELSTACK_ROOT/common`;
  `build-package.sh` and `tests/test-build-package.sh` require it in the release archive) and `control-panel/equipment.py`; new Control Panel endpoints `/api/equipment`,
  `/api/equipment/discover`, `/api/equipment/draft`, `/api/equipment/pin` and `/api/equipment/unpin`; `vesselstackctl homepage sync --strict-cache` (used by the
  Control Panel, not a documented option) fails when the Homepage cache could not be refreshed, so a pin that was saved but not
  shown is reported and can be retried; the plain `homepage sync` is unchanged). Pins are visible to anyone who can open the local Homepage; nothing is sent to VesselTwin.
  Rollback: revert this change; an existing `config/equipment.json` is ignored.
- **Set up boat data: a resumable guide in the Control Panel.** The Homepage has a **Set up boat data** link. The guide asks how data
  reaches the boat computer (NMEA, gateway, Bluetooth, Signal K, mixed or dock-later), records the choice in
  `config/owner-setup.json`, reports the configured data path and filesystem capacity without formatting anything, and labels
  adapter discovery, traffic, fresh readings and saved history as separate evidence. It does not add sources or equipment or change
  settings; integrations stay in Settings and the documented local guides. **Add features** lists requirements and recovery for
  displays, Bluetooth, scheduled backups and history. New files: `control-panel/owner_setup.py` and
  `control-panel/static/owner-setup.js`; new endpoints `/api/owner-setup`, `/api/owner-setup/draft` and `/api/owner-setup/clear`.
  Rollback: revert this change; `config/owner-setup.json` is ignored.
- **Owner-field qualification protocol** ([docs/OWNER-FIELD-QUALIFICATION.md](docs/OWNER-FIELD-QUALIFICATION.md)). A test protocol for one
  proposed dry-bench owner kit and a separate run for alternate hardware, with an evidence matrix that is empty. Documentation only;
  it claims no field evidence.
- **Setup wizard asks about Home Assistant history in InfluxDB.** New yes/no question "Record Home Assistant history in
  InfluxDB?" (`HOMEASSISTANT_INFLUXDB`, default no), asked only while Home Assistant and InfluxDB are both enabled. Yes only
  sets the setting; run `sudo vesselstackctl ha-influx enable` afterwards. The bootstrap test scripts one more answer.
  Rollback: revert this change; the setting stays settable in `vesselstack.env`.
- **`ha-influx`: `HOME_ASSISTANT_URL` is validated and connected to as one canonical URL.** The check used to drop a `%zone`,
  a `/prefix` and brackets before testing the host, while the connection used the original text (`127.0.0.1%x` passed the
  check but could connect elsewhere). The host is now parsed exactly (no stripping), a `%zone` is accepted only on a
  bracketed IPv6 link-local address on a matching interface of this machine, `/` or `%` elsewhere and non-canonical
  forms (`0x7f.1`, IPv4-mapped IPv6) are refused, and every Home Assistant request uses the URL rebuilt from the parsed address.
  Rollback: revert this change; a URL written as a plain IP or `localhost` behaves as before.
- **`sudo vesselstackctl ha-influx status|plan|enable|disable|rotate|check`: Home Assistant history in InfluxDB (opt-in).**
  Makes Home Assistant record its entity states in the `homeassistant` bucket (30 days) that Boat Chat already reads,
  one measurement per `entity_id`, field `value`. Home Assistant's InfluxDB integration is a UI config entry, so `enable`
  creates it through Home Assistant's REST API with an administrator's long-lived token that you paste once (hidden
  prompt, or `--ha-token-stdin`; never stored, never in a command line, env file, log or state). The InfluxDB token is
  write-only for that one bucket (`vesselstack-homeassistant-writer`, minted by the new `common/influx_tokens.py` that
  `configure-nodered.py` now shares) and lives only in Home Assistant's own entry
  (`.storage/core.config_entries`, inside the existing Home Assistant backup); no restart is needed. The naming and
  filters are a filters-only package `vesselstack/packages/influxdb.yaml` on the same managed `packages:` block as
  `ha-setup` (`ha-setup remove` and `ha-influx disable` take the block out only when no VesselStack package remains); it is
  never left in place without the entry and connection keys are never written to YAML. An `influxdb:` section of your own
  or an entry for another bucket is left alone (exit 3, values printed); an entry already pointing at the bucket is adopted.
  New setting `HOMEASSISTANT_INFLUXDB` (default `false`, off while Home Assistant or InfluxDB is disabled); the installer
  only checks it and prints `run: sudo vesselstackctl ha-influx enable`; `doctor` warns about a package without its entry,
  a missing entry, a pending token revoke, write errors and 15 minutes without points. Undo: `ha-influx disable`; before
  downgrading below this release run it first. See the README section "Home Assistant history in InfluxDB".
  A disabled InfluxDB entry is refused with exit 3 before anything is made; a failed `enable` removes the filters package only when
  it did not exist before and no matching entry exists; the write token is replaced create-first, delete-last.
  `ha-influx` only talks to Home Assistant at a loopback or local IP address or the name `localhost` (`HOME_ASSISTANT_URL`, no user info; other host names are refused so a rebinding DNS answer cannot redirect the tokens, and `localhost` is connected as 127.0.0.1), prints text from Home Assistant
  without control characters, and adopts a lost-answer entry only when it is verifiably VesselStack's.
  "An address of this machine" means an address in the interface list (`ip -o addr`), not one that `bind()` accepts (that is
  fail-open with `net.ipv4.ip_nonlocal_bind=1`); a host name must resolve only to such addresses; anything unparsable is refused.
  Home Assistant saves `.storage/core.config_entries` seconds after an entry changes, so `enable`, `disable`, `rotate` and `plan --ha-token-stdin`
  take existence, entry id, state and disabled-by from its REST list and wait up to 15 s for the file to agree (otherwise "Home Assistant has not
  saved its configuration yet; run again in a minute", nothing changed); `enable` now asks for the token before its plan. Every restart or
  recreate VesselStack performs stops Home Assistant first when the package exists, then runs the guard on the flushed file, then starts it
  (the installer calls `ha-influx guard --stop`); `doctor` reads the Home Assistant log only since its current container start.
  `ha-influx guard` (run before every Home Assistant restart or recreate that VesselStack performs, and at the start of `enable`,
  `disable` and `rotate`) moves the filters package aside when Home Assistant has no enabled entry for the bucket (for example the
  owner deleted it in the UI), so a restart cannot raise a failing-YAML-import repair; `enable` now mints the token and checks the
  configuration before it writes the package, validates the token once, waits for the entry to be saved, and unwinds on SIGTERM/SIGHUP.
  `plan`/`enable` treat "already set up" as true only while the packages block is in place (otherwise `repair-block`, and `doctor`
  warns); an entry recorded by `enable` is still VesselStack's after its URL or organisation changed (`reconfigure`); a failed
  `rotate` puts the old token back before it deletes the new authorization.
  Smaller fixes: your own `influxdb:` is also found nested under a package key and in plain relative files/directories that
  `configuration.yaml` includes; ids are percent-encoded as one path segment; a broken connection or a non-object answer from Home Assistant is
  a clean failure; the bucket name is validated before any Flux query; the `doctor` log capture is capped (`--tail 2000`); an edited package keeps
  a 0600 copy (newest 5) before it is overwritten; `disable` works while Home Assistant is disabled (manual steps printed); `ha-setup apply`
  carries the `influx` state section as it is at commit time.
- **`sudo vesselstackctl ha-setup plan|apply|status|remove`: a Home Assistant starter (opt-in).** Generates Signal K
  sensors (navigation, engines, batteries, tanks, tide, position, Pi CPU temperature) and a dashboard named after
  `BOAT_NAME`, in the units of `BOAT_UNITS`, under `<data>/homeassistant/vesselstack/` plus a Jinja helper in
  `custom_templates/`. The equipment comes from saved answers, a live Signal K read, a non-default boat profile, or
  questions. The only `configuration.yaml` change is one managed block (`packages: !include_dir_named`); an existing
  top-level `homeassistant:` section is left byte-identical and the line to add is printed. `apply` runs Home
  Assistant's `check_config` first, restores everything on rejection and asks before restarting. Edited files are
  never overwritten without `--force` (which backs them up root-only); rolling back an unfinished `apply` only reverts
  files that still have the bytes it wrote (anything you edited meanwhile is kept and copied to `edited-<time>/`, newest
  five kept), the result is recorded before the restart, and Ctrl-C/`kill` restores the previous configuration. `remove`
  asks first (`--yes`), keeps your saved labels unless `--purge`, strips our block even next to your own `homeassistant:`
  section, and rolls a pending apply back first; `status`/`doctor` WARN about a pending apply. A changed Signal K token
  restarts Home Assistant when it is running. Labels and `BOAT_NAME` are reduced to ASCII and 32 characters; changing
  `BOAT_UNITS` changes the unit of existing statistics (fuel volume and flow have no device class to convert); stale
  detection needs the Pi clock to agree with Signal K; sensors stay in Home Assistant's entity registry after `remove`
  (delete them in Settings, Devices & services, Entities). Quoted `"homeassistant":` keys count as yours, and a line that
  mentions `vesselstack/packages` (for example under your own `packages:`) counts as wired by hand (`ha-setup status` then
  shows `configuration.yaml: manual`). CI installs
  hash-pinned `tests/requirements.txt` (PyYAML, Jinja2) so the round-trip tests fail instead of skipping. `status` and `vesselstackctl doctor` warn when
  `BOAT_UNITS`, `BOAT_NAME`, `SIGNALK_URL` or the Signal K token changed since generation; `signalk-token request|clear`
  keeps the generated secrets file in step. Never run by the installer. Rollback: `sudo vesselstackctl ha-setup remove`
  (deletes the block and unedited generated files, lists edited ones). Not yet verified on a real Home Assistant; see
  VALIDATION.md. `ha-setup status` and `plan` do not take the lifecycle lock. Home Assistant's unit system (read
  from `.storage/core.config`, metric assumed before onboarding) is honoured: sensors Home Assistant would re-convert
  lose their `device_class` when it differs from `BOAT_UNITS` (units kept, noted in `plan`/`apply`, recorded in
  `config/ha-setup.json`, WARN in `status`/`doctor` when it changes); the Pi CPU temperature command always exits 0 and
  the sensor is `unavailable` instead of logging an error when the zone is unreadable. Verified on Home Assistant
  2026.6.4 in a container, see VALIDATION.md. Rollback: `ha-setup remove`, delete the entities, rerun `apply`.
  The managed block markers are feature-neutral (`# BEGIN VESSELSTACK MANAGED packages (generated by vesselstackctl; do
  not edit)` / `# END VESSELSTACK MANAGED packages`) so a later VesselStack command can share the block; matched
  verbatim, nothing earlier wrote other text, so no old wording is recognised. A user-owned `packages:
  !include_dir_named DIR` (or `!include_dir_merge_named DIR`) line gets its own manual recipe (convert to an explicit
  mapping with `vesselstack_boat: !include vesselstack/packages/boat.yaml`); the tool stays read only there. `plan` and
  `apply` read `.storage/core.entity_registry` and WARN when a planned entity id already belongs to another platform or
  unique id (Home Assistant would suffix it `_2`); warn only. Text read from files Home Assistant or the user owns
  (registry platform names and ids, the `packages:` include line) is validated before it is printed, else a generic
  message is shown. Rollback: remove the block with `ha-setup remove`; the
  rest is read only.
  `check_config` output is never printed as Home Assistant writes it (it echoes resolved `!secret` values): `apply` and
  `remove` show at most 20 error-header lines with every value from the secrets files, `token:`/`password:`/`api_key:`/
  `Authorization:` values and `Bearer` tokens masked as `***` and control characters removed, and an exit-0 "Successful
  config (partial)" or "Setup of package" error now counts as a rejection; problems Home Assistant already reported
  before the change (compared by a baseline run before staging) do not block it.
- **The example Lovelace file is retired.** The installer no longer writes
  `homeassistant/vesselstack-dashboard.example.yaml` (its placeholder entities never existed); a copy from an earlier
  version is left in place and can be deleted. It also installs `ha-setup/` next to `displays/` (code only; nothing is
  generated until you run `vesselstackctl ha-setup apply`). Release packages refuse to build without it.
- The displays catalog's live probe reports whether `navigation.position` has a value (`has_position`, a yes/no flag; the
  position itself is never read).
- **`vesselstackctl doctor --wait [SECONDS]`.** Right after `update` or `start`, Home Assistant and some
  containers are still starting, so `doctor` could exit non-zero for a stack that becomes healthy a minute
  later. With `--wait` (default 180 s when given bare, 1 to 3600) `doctor` first re-checks only the service
  health (the same probes `status` uses) every 5 s, prints one progress line, then runs the full `doctor`
  once and returns its result. Plain `doctor` is unchanged. A bad value exits 2. Nothing in VesselStack runs
  `doctor` itself after an update, so no automatic caller changed. Operational impact: none unless the option
  is used. Rollback: drop the option.
- **Opt-in Bluetooth adapter recovery for Home Assistant.** New setting `HOMEASSISTANT_BLUETOOTH_RECOVERY` (default
  `false`; the setup wizard asks it only after you answer yes to Bluetooth). It is effective only while
  `HOMEASSISTANT_BLUETOOTH` is effectively `true` (Home Assistant not disabled). When effective, the installer renders the
  Compose override `compose.homeassistant-bluetooth-recovery.yml`, which adds `cap_add: [NET_ADMIN, NET_RAW]` to the
  Home Assistant container so Home Assistant 2026.6 can reset a stuck Bluetooth adapter itself; otherwise it removes the
  file. `vesselstackctl`, the Control Panel and the lifecycle reconciler include it while it exists, and release packages
  refuse to build without the template. `vesselstackctl doctor` prints an `INFO` line when recovery is off (the Home
  Assistant log line `Missing required permissions for Bluetooth management` is then expected, never a warning) and,
  with recovery on, checks that the container really has `NET_ADMIN` and `NET_RAW`. Trade-off: on a host-networked
  container `NET_ADMIN` lets Home Assistant change the host's network interfaces, routes and firewall; together with the
  D-Bus mount it is root-equivalent already, and it is off by default. Recreate the container with `install.sh --start`
  or `vesselstackctl start`. Rollback: set it to `false`, run the installer, recreate the container.
- **Documentation: Equipment and Set up boat data in the Control Panel guide, with screenshots.** [docs/CONTROL_PANEL.md](docs/CONTROL_PANEL.md)
  has an Equipment section and a Set up boat data section (what they do, IP-address-or-`localhost` feed URLs, pin, Remove from
  dashboard, Replace equipment, Save for later, the NMEA 2000 source-address caveat and Start again). New screenshots
  `docs/images/control-panel-equipment.png`, `control-panel-setup.png` and `control-panel-setup-phone-dark.png`, and the Home and phone
  screenshots now show the new tabs and version 0.11.0. All screenshots come from a local demo with fictional data (an "Example Boat",
  documentation-range addresses, no real position, identifier or hostname). Documentation only; rollback: revert this change.

### Changed

- **First installation stays on the stable channel.** The first-install one-liner in the README, Getting started, Installation and
  Updating guides is `https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh`, which installs the release
  GitHub marks Latest (0.10.0 until 0.11.0 is promoted). Pinned examples, the update step, offline install, the lab-Pi path in
  DEPLOYMENT.md and `get-vesselstack.sh --version` still name the release explicitly (`v0.11.0`), and a pre-release is installed
  only by pinning it. `get-vesselstack.sh` itself is unchanged apart from its header comment.
- Docs: mark 0.10.0 as the stable release. It was published directly as the Latest release on
  2026-12-06, so the status notes in the README and the guides no longer call it a pre-release or
  tell boats to stay on 0.9.1. The 0.10.1 status text is corrected the same way: 0.10.1 is a pre-release
  on top of 0.10.0, and boats use 0.10.0 (the Latest one-liner) until 0.10.1 is promoted.

### Security

- **Equipment: token-bearing feed requests never resolve a name.** The Equipment tab sent the Home Assistant and Signal K Bearer
  tokens to whatever a host name resolved to (DNS or mDNS) and accepted non-canonical address forms (`127.1`, `2130706433`,
  `0x7f.0.0.1`, `localhost.`, `::ffff:7f00:1`). `SIGNALK_URL` and `HOME_ASSISTANT_URL` must now be an IP address written in
  canonical form or exactly `localhost` (connected as `127.0.0.1`); the socket connects to that literal, the loopback/private-network
  check stays as a second gate, `getaddrinfo` is gone, and the canonical address is part of the reading's binding. A host name shows
  the feed state "Use an IP address (host names are not used for token-bearing requests)" instead of a request. Same rule as
  `ha-influx`. Rollback: revert this change (and use the earlier address form).
- **Equipment and Set up boat data: invisible and direction-changing characters are refused.** Names, Signal K labels and source
  paths may not contain control, format (for example U+202E), surrogate, private-use, unassigned or line/paragraph separator
  (U+2028, U+2029) characters, in new input and in a stored `config/equipment.json`.
- **Equipment: Signal K is no longer read as a whole.** Discovery asks only for `electrical/batteries`, `propulsion` and three
  instrument leaves (wind, depth, speed through water), so a position or MMSI never reaches the Control Panel; a missing subtree
  (404) counts as no reading.
- **Equipment: a feed read has a 5 s total deadline and a size cap** (512 KiB for Signal K, 2 MiB for Home Assistant, down from
  4 MiB), so a slow or oversized feed cannot hold the panel.

### Fixed

- **Equipment: the network read no longer holds the lifecycle slot.** Pinning reads the feed first and takes the slot only to load,
  pin, write and refresh the Homepage; a busy VesselStack answers 409 for Set up boat data saves too. The Homepage refresh runs in
  its own process group and is killed with its children at 12 s, so it cannot keep the lifecycle lock.
- **Equipment: remove a pin.** New `POST /api/equipment/unpin` and a **Remove from dashboard** button keep the record but hide the tile;
  pinning the same reading again restores it. Only active rows count against the 256-record cap; the oldest retired rows are pruned.
  A stored registry's replay table and draft are validated on load.
- **Homepage: a pinned-tile failure no longer fails `homepage sync`.** Any error while building pinned tiles drops them with a
  warning; an unknown `BOAT_TIMEZONE` falls back to UTC without `zoneinfo`; values print as whole numbers or one decimal.
- **Set up boat data: error handling and recovery.** HTTP protocol errors from the history check are caught; `GET /api/owner-setup`
  answers 503 or a generic 500 without exception text; `findmnt` runs with the Control Panel's minimal child environment;
  `config/` is created `0700`; **Start again** clears the saved choice even when the state file is corrupt; the guide link opens with
  `rel="noopener noreferrer"` and a 401 returns to sign-in.
- **Release archive requires the Equipment and Set up boat data files.** `build-package.sh` and `tests/test-build-package.sh` now
  refuse an archive without `control-panel/equipment.py`, `control-panel/owner_setup.py` and `control-panel/static/owner-setup.js`.
- **`ha-influx enable` no longer fails, or leaves a half-applied state, when it runs just after Home Assistant's delayed save of
  `.storage/core.config_entries`.** Home Assistant writes that file atomically a minute or two after an entry is removed, and for a
  moment it can show a second link or a swapped inode; `enable` then refused it ("not a plain single-link regular file", exit 11)
  after the filters package was written and the entry made, removed the entry again, and reported that the package "was left in
  place because Home Assistant has an InfluxDB entry" (judged from the stale file), which `doctor` then flagged as an orphan
  package. Reads of `.storage/` files in `hainflux.py`, `hasetup.py` and the `vesselstackctl` file helper now retry such a transient
  refusal up to 5 times, 1 s apart (the size cap and the symlink and not-a-regular-file refusals stay immediate; the final message
  says it retried); a refusal after the entry exists is only the "has not saved yet" warning; and the rollback decision uses Home
  Assistant's live entry list when it can be asked (falling back to the file, and saying so). Rollback: revert this change; a
  retry of `enable` heals the old behaviour.
- **The InfluxDB read token is kept across updates.** InfluxDB 2.9 returns authorizations without token values, so
  the installer never recognised the stored `vesselstack-stack-reader` token, and every installer run (so every
  `vesselstackctl update`) deleted and re-created it. Each run therefore issued a new token, rewrote
  `INFLUXDB_READ_TOKEN` in `vesselstack.env` and the token in `boat-chat.env`, and recreated Grafana to pick it up.
  When the listing has no token value, the installer now checks the stored token instead: it can read a VesselStack
  bucket, cannot write to it and cannot list authorizations. Only then is it kept, and nothing is rewritten or
  recreated. A token that fails a check (rejected, can write, can list) is replaced as before; a server error during
  a check deletes nothing and the installer warns. When the token cannot be created or verified (InfluxDB down,
  server error, rate limit, network error) the installer no longer hands the admin token to Grafana, Boat Chat and the
  alerts: a stored read token is kept and nothing is rewritten, a first install leaves the read token empty (those
  services cannot read InfluxDB until a later run succeeds), and an admin token stored by an earlier fallback is left
  as it is and replaced by the next good run. In every case the installer warns and writes
  `config/.influx-read-token-fallback`, and `doctor` warns until you rerun the installer or `sudo vesselstackctl update`
  once InfluxDB is healthy.
- **Documentation:** the 0.10.1 notes told users to set `HOMEASSISTANT_BLUETOOTH=true` after updating and run
  `sudo vesselstackctl start`, which does not render the Bluetooth override (only the installer does). They now say to set
  it before `vesselstackctl update`, or to rerun the installer with `--start`.
- **First telemetry run after Home Assistant is recreated.** The installer (`--start`) and
  `vesselstackctl start` now wait up to 150 s for Home Assistant's history API
  (`GET /api/history/period`, unauthenticated, no token) before starting the telemetry timers. A
  restarted Home Assistant answers `/api/` before its history integration is loaded, so the first
  indexer run logged a 404 for shore-power history. A timeout only prints a warning and the timers
  start anyway. `VESSELSTACK_HA_READY_TIMEOUT=0` skips the wait.
- **`ha-influx plan` and `enable` agreed on nothing when `configuration.yaml` has your own packages mapping without the
  filters package.** `plan` said "no change needed" while `enable` asked for the line and had already prompted for the Home
  Assistant token. `plan` now prints the exact line to add (`vesselstack_influxdb: !include vesselstack/packages/influxdb.yaml`),
  says to add it right before `enable`, and that `enable` refuses until it is there; `enable` makes the same offline check
  before it reads or asks for any token and exits 3 with nothing changed. Your mapping is still never edited by VesselStack.
- **`ha-influx disable` could never succeed with your own packages mapping that still includes the filters package.** It
  removed the package, failed `check_config` and rolled back, and printed "remove the line by hand" even when the line was
  gone. It now refuses up front (exit 3, nothing changed, no token asked): "remove this line from configuration.yaml: LINE,
  then run disable again". Once the line is gone `disable` runs normally and prints no stale message. The managed-block path is unchanged.
- **`ha-setup apply` printed the dashboard address with port 8123 whatever Home Assistant serves on.** The address now uses
  the port of `HOME_ASSISTANT_URL` (8123 when unset) and, for a non-loopback address, its host; for a loopback address it keeps this machine's host name.
- **`ha-influx enable`: the message when the points check cannot run now says what happened.** Without a readable
  `INFLUXDB_READ_TOKEN` it prints "Skipped the check for new points: no readable InfluxDB read token (INFLUXDB_READ_TOKEN)"
  instead of "Could not check for points", and the README says the same.
- **Documentation:** the `ha-influx` and `ha-setup` sections now say that an existing `influxdb:` YAML section blocks
  `ha-influx` until removed (its entry is then adopted and the old hand-made token is not revoked), that
  `packages: !include_dir_named packages` must be turned into an explicit mapping by hand, and that with your own mapping you
  add the `vesselstack_influxdb` line before `enable` and remove it before `disable`. New subsection "Moving an existing hand-made setup".

### Upgrade notes

- **Update from 0.10.0 or 0.10.1** with the pinned installer, `sudo vesselstackctl update <release dir>` (see
  [Updating](docs/UPDATING.md#upgrading-to-0110)) or the Control Panel (tick **Include early test releases**). There is
  no new token approval and no new required setting. From 0.9.x, read the 0.10.0 upgrade notes below as well.
- **First install now defaults to the stable channel.** The README and guides give the `releases/latest` one-liner for a first
  install, including the `--yes`/`--defaults` and download-and-read variants; to install this pre-release on a lab Pi, pin it (`.../releases/download/v0.11.0/get-vesselstack.sh` or `--version 0.11.0`).
  Updating an installed boat does not change: use the pinned installer, `vesselstackctl update` or the Control Panel as above.
- **New files in the installed tree:** `common/equipment.py`, `control-panel/equipment.py`, `control-panel/owner_setup.py` and
  `control-panel/static/owner-setup.js`; `config/equipment.json` and `config/owner-setup.json` appear only when you use those tabs.
- **Nothing new is on after the update.** `ha-setup`, `ha-influx` and `HOMEASSISTANT_BLUETOOTH_RECOVERY` do nothing until you run
  the command or set the option (see the entries above). `HOMEASSISTANT_BLUETOOTH` stays as you set it.

### Rollback

Downgrades are refused: the 0.10.1 installer stops at preflight with "Downgrade from 0.11.0 to 0.10.1 is not
supported" and changes nothing. The way back is restoring the verified pre-update backup that
`sudo vesselstackctl update` and the Control Panel make before installing (unless you chose to install without one):

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

If you enabled `ha-influx`, run `sudo vesselstackctl ha-influx disable` first. To undo only a new option while staying on
0.11.0, use the rollback given in its entry above.

### Release status

Pre-release. Checked by the unit and shell test suites and CI. `ha-setup` and `ha-influx` were exercised on a Raspberry Pi
in a scratch Home Assistant and InfluxDB (see [VALIDATION.md](VALIDATION.md)); the installer wiring, a whole-stack restart,
the Bluetooth recovery on a real adapter and the `.storage` save-race fix were not run on hardware. The Equipment tab, the
Set up boat data guide were checked by unit and shell tests and the Node Control Panel UI regression script only; they were not
run against a real boat, gateway or adapter, and the owner-field protocol has no recorded runs. The update path from
0.10.0 and 0.10.1 has not yet been exercised on a physical Raspberry Pi; that is to be done on the maintainer's boat Pi. It is
not marked Latest until the [DEPLOYMENT.md](docs/DEPLOYMENT.md) section 7 checks and the 48-hour soak pass; boats stay on
0.10.0, the stable release.

## 0.10.1 - 2026-12-07

A patch release on 0.10.0. It fixes opt-in timers that a plain installer rerun left stopped, and adds an opt-in
Bluetooth setting for Home Assistant (off by default). It is a pre-release on top of 0.10.0, which is the stable release (Latest since 2026-12-06); 0.9.1 is the previous stable release.

### Added

- **Bluetooth for Home Assistant (opt-in).** New setting `HOMEASSISTANT_BLUETOOTH` (default `false`, also a
  question in the setup wizard). When `true` the installer renders the Compose override
  `compose.homeassistant-bluetooth.yml`, which mounts the host system D-Bus socket `/run/dbus` into the Home Assistant
  container so its Bluetooth integration (Govee, Victron BLE, ...) can use the host adapter. The installer fails
  when `/run/dbus/system_bus_socket` is missing and warns when `bluetooth.service` is not active; `vesselstackctl
  doctor` reports the same while the override exists. Every installer run renders the override, but the container
  is recreated only by `install.sh --start` or `vesselstackctl update` (which runs the installer with `--start`); a
  plain installer rerun does not recreate the container, and `vesselstackctl start` alone does not render the
  override. Rollback: set it to `false` and recreate the container. Release
  packages refuse to build without `templates/compose.homeassistant-bluetooth.yml`. Trade-off: Home Assistant runs as
  root and root on the host system bus can call systemd, so enabling this gives Home Assistant root-equivalent control
  of the host (the `:ro` flag does not limit a socket); enable it only if you need Bluetooth devices.

### Fixed

- **Timers toggled by an installer rerun now start at once.** A plain rerun (no `--start`) on a running
  system enabled `vesselstack-backup.timer`, `vesselstack-alerts.timer` and the telemetry timers but
  left them inactive until the next reboot, so scheduled backups and alerts silently never ran. The
  installer now starts or restarts them (and stops the alerts and telemetry timers when switched off)
  when the control panel is running; the telemetry timers are started when the installer finishes; a changed backup schedule also takes effect without a reboot. A
  failure to start warns and does not abort the install. Workaround on 0.10.0:
  `sudo systemctl start vesselstack-backup.timer`.
- **Documentation:** the Signal K `existing` mode now states the InfluxDB token permissions an
  existing `signalk-to-influxdb2` plugin needs (a write-only token makes it write nothing).

### Upgrade notes

- **Update from 0.10.0** with the pinned installer, `sudo vesselstackctl update <release dir>` (see
  [Updating](docs/UPDATING.md#upgrading-to-0101)) or the Control Panel (tick **Include early test releases**). There
  is no new token approval and no new required setting. From 0.9.x, read the 0.10.0 upgrade notes below as well.
- **Timers.** After the update a plain rerun of the installer starts or stops the timers it configures. If you set a
  backup schedule or enabled alerts on 0.10.0, rerun the installer from this release or run
  `sudo systemctl start vesselstack-backup.timer` once.
- **Bluetooth for Home Assistant is off.** To use it after updating, set `HOMEASSISTANT_BLUETOOTH=true` in
  `config/vesselstack.env` before `sudo vesselstackctl update <release dir>` (the update renders the override and
  recreates Home Assistant), or, after updating, run `sudo ./install.sh --config /opt/vesselstack/config/vesselstack.env
  --start` from the release directory. `vesselstackctl start` alone does not render the override.
  Home Assistant then has root-equivalent control of the host; read [Bluetooth for Home
  Assistant](docs/REFERENCE.md#bluetooth-for-home-assistant) first.

### Rollback

Downgrades are refused: the 0.10.0 installer stops at preflight with "Downgrade from 0.10.1 to 0.10.0 is not
supported" and changes nothing. The way back to 0.10.0 is restoring the verified pre-update backup that
`sudo vesselstackctl update` and the Control Panel make before installing (unless you chose to install without one):

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

To undo only Bluetooth while staying on 0.10.1, set `HOMEASSISTANT_BLUETOOTH=false`, run the installer, then
`sudo vesselstackctl start`.

### Release status

Pre-release. Checked by the unit and shell test suites and CI. The update path from 0.10.0 has not yet been
exercised on a physical Raspberry Pi; that is to be done on the maintainer's boat Pi. The Bluetooth override, applied
by hand, was used on a physical Raspberry Pi; the installer and `doctor` checks are covered by unit tests only.
It is not marked Latest until the [DEPLOYMENT.md](docs/DEPLOYMENT.md) section 7 checks and the 48-hour soak pass;
boats use 0.10.0, the stable release (the Latest one-liner), until 0.10.1 is promoted. 0.10.0 itself was marked
Latest without the soak or the section 7 acceptance.

## 0.10.0 - 2026-12-06

A review of the whole stack. It tightens how the settings file is read and checked, makes an
interrupted backup or restart recoverable without a visit to the boat, and closes a number of
smaller gaps in the firewall, the Control Panel, Boat Chat, the displays bridge and the alerts. It
adds settings and commands, so it is a minor release. It was published directly as the Latest
(stable) release on 2026-12-06, without a pre-release period; the previous stable release is 0.9.1.

**Verification status.**

- About 2,950 Python unit tests pass.
- All shell suites (`test-lifecycle`, `test-clean-install`, `test-offline-install`,
  `test-get-vesselstack`, `test-update-launcher`, `test-displays-mosquitto`, `test-distribution`,
  `test-build-package`, `test-migrations`, `test-old-compose`) were run as root in Debian containers
  and in an Ubuntu 26.04 container that matches CI.
- GitHub CI is green (`test`, `service-integration`, `displays-esphome-config`, `readme-policy`).
- On a Debian 13 arm64 virtual machine with real systemd and Docker: a fresh install; owner setup
  (Signal K token approval, Home Assistant claim and token); five reboots, with the firewall on and
  off; a reboot during a backup, which resumed; backup and restore; an MQTT broker reload; telemetry
  retry and give-up; and a real InfluxDB.
- On a Raspberry Pi running Debian 13: install, restore, a reboot in the middle of a restore,
  uninstall, the MQTT suite as root and a broker reboot.

What is still open is under Known limits below. See [VALIDATION.md](VALIDATION.md) for the checks to
run on the boat.

### Security

- **Settings file.** `install.sh`, its preflight and `scripts/migrate.sh` read your settings file
  with a strict `KEY=value` parser (`common/env_file.py`) without running it; a grammar error stops
  the install before anything is changed. The wizard, the boat profile, the component-version code,
  the configuration registry and `vesselstackctl doctor` use the same parser. The Control Panel,
  Boat Chat, the Telegram bot, the alerts and the Node-RED and Signal K data-path helpers read it
  with simple line readers of their own. `scripts/configure-hardware.sh`,
  `scripts/install-signalk-native.sh`, `vesselstackctl`, `vesselstack-firewall`, `vesselstack-update`
  and the other helper scripts read it through the strict loader `scripts/lib/env-load.sh` (installed
  with `env_file.py` in `/usr/local/libexec/vesselstack/`) and never `source` it. Keep it writable by
  root only.
- **Read-only InfluxDB token.** The installer creates `INFLUXDB_READ_TOKEN` (`vesselstack-stack-reader`,
  read on orgs, DBRP and each VesselStack bucket only); Grafana, Boat Chat and the alerts use it instead
  of the admin token. If it cannot be created the installer warns and writes
  `config/.influx-read-token-fallback`; `doctor` warns until the installer is rerun (see 0.11.0: the admin
  token is no longer handed out as a fallback).
- **MQTT bind address.** New `MQTT_BIND_ADDRESS` (empty = `VESSELSTACK_DATA_BIND_ADDRESS`, loopback by
  default) lets displays reach MQTT without exposing InfluxDB or Prometheus. The installer warns when
  Docker Engine is older than 28, which lets devices on the same segment reach ports published on
  `127.0.0.1`.
- **MQTT over TLS (opt-in).** `MQTT_TLS_ENABLE=true` adds a TLS listener on `MQTT_TLS_PORT` (8883) with
  a per-install CA in `config/mqtt-ca/` (`MQTT_TLS_BIND_ADDRESS`, `MQTT_TLS_EXTRA_NAMES`), added through
  `compose.mqtt-tls.yml`. Displays opt in per display with `"mqtt_tls": true` and a rebuild and reflash.
- **First-run owner accounts.** After `install.sh --start` the installer warns when Signal K (Docker
  mode) or Home Assistant has no owner yet, or Signal K security is off. `doctor` FAILs until they are
  claimed, and the new `vesselstackctl claim [--wait [SECONDS]]` shows the address to open. Nothing
  creates accounts.
- **Release signatures.** New `scripts/verify-release.sh` checks a maintainer-published detached SSH
  signature (`vesselstack-X.tar.gz.sig`, namespace `vesselstack-release`; exit 0 valid, 2 no signature,
  1 failed, 64 usage). The installer preflight prints a reminder. The release key's
  `.github/allowed_signers` entry allows `namespaces="git,vesselstack-release"`.
- **Boat Chat budget.** Optional `BOAT_CHAT_DAILY_TOKEN_BUDGET` caps answer-model tokens per boat-local
  day across all providers and channels; local-telemetry answers keep working when it is reached.
- **Firewall.** The default mode now drops new connections on the untrusted interface to
  Grafana, InfluxDB, Prometheus, MQTT, Node-RED, the NMEA 0183 server `10110`, Signal K `3000`, Home Assistant `8123`, Boat Chat and the Control Panel ports. Before, Signal K, Home
  Assistant, Boat Chat and the Control Panel were left open. SSH stays open; strict mode still drops
  everything except the allow-listed ports. Only new connections are matched, so one that was
  already open when the rules were applied (for example a Signal K or Home Assistant websocket) is
  not cut until it reconnects.
- **Control Panel child processes.** Commands the panel runs (Compose, the installer,
  `vesselstackctl`) start from a minimal environment, so the panel's own tokens no longer reach them.
- **Compose.** All ten services keep their logs to 10 MB in 3 files and run with
  `no-new-privileges`. AIS-catcher's ports follow `VESSELSTACK_WEB_BIND_ADDRESS`, including the
  data port `5011`.
- **Mosquitto.** `max_connections 200`, `max_keepalive 3600` and `persistent_client_expiration 14d`.
  Plain MQTT is still cleartext; TLS is opt-in (see above).
- **Sign-in.** The sign-in store is always mode `0600`. The throttle uses a monotonic clock, and
  passphrase and pairing failures have separate global budgets (20 and 200 per window).
- **Root helpers.** Root Python helpers run in isolated mode (`-I`).
- **Telegram bot.** The allow-list is checked before every command. A chat that is not allowed gets
  at most one reply an hour; `/id`, `/start` and `/help` answer once.
- **Boat Chat.** The Claude CLI prompt goes in on stdin from a temporary directory.
- **Repository checks.** CI jobs have time limits (the `test` job 50 minutes, its Python step 30) and the checkout is pinned to a commit. The
  privacy check also flags MMSI-like numbers, coordinates and carrier-grade NAT (Tailscale-range) addresses.
  It and `.gitignore` also reject or ignore SQLite sidecars (`*.db-wal`, `*.db-shm`, `*.sqlite-wal`,
  `*.sqlite-shm`) and settings backups (`vesselstack.env.*`, `*.env.bak`, `*.env.orig`, `*.env~`);
  `vesselstack.example.env` stays allowed. A line that carries `public-tree: allow` is exempt from the
  identifier rules. The check reads tracked files only (`git ls-files`), so add a new file before
  relying on it.

### Fixed

- **`vesselstack-signalk-token.service` stayed failed after a reboot while approval was pending.** Signal K
  forgets access requests when it restarts, so the timer's `signalk-token status --quiet` exited 6, removed
  `pending.json` and left the unit failed for good while `status`/`doctor` only said "needs token". The timer
  now files one new request when the lost request was younger than one hour (Signal K restarted), and exits 0
  with the manual instruction when it expired or a new one cannot be filed. Interactive `status` still exits 6.
- **The token timer contradicted itself in the journal when it filed a new request.** Before logging "filing a
  new access request", `signalk-token status --quiet` also logged "The access request expired or Signal K
  restarted; run: sudo vesselstackctl signalk-token request". The quiet poll no longer prints that line; the timer
  prints the manual instruction only when it does not file a new request (expired, denied or not filed), and
  `signalk-token request --wait` and interactive `status` still print it.
  The installer runs `systemctl reset-failed` on the unit. No change to what is requested (read only) or to
  how the token is handled.
- **The telemetry indexer could report `refresh_failed` (`ha_auth_required`) during an upgrade with no Home
  Assistant token set.** The installer stopped the telemetry timers only after the multi-minute virtualenv
  build, so a run of the previous release could fire mid-install. The timers are now stopped before the
  build (and restarted on failure, as before). Separately, Home Assistant credentials that cannot be read
  (a malformed `.mcp.json`) are now `ha_config_invalid`, a failure of their own, instead of being counted as
  a rejected token.
- **`vesselstackctl claim` and `doctor` lost track of the Home Assistant owner after every Home Assistant
  restart.** Once onboarding is finished, Home Assistant answers 404 on `/api/onboarding` after a restart, so
  `claim` exited 2 ("could not read the claim status") and `doctor` WARNed on every claimed boat after a reboot.
  `claim`, `doctor` and the installer now read `<VESSELSTACK_DATA>/homeassistant/.storage/onboarding` first
  (claimed when `done` holds `user`) and otherwise count a 404 from a Home Assistant that is up (`/api/` 401 or
  `/manifest.json` 200) as claimed. Unreachable and indeterminate answers stay distinct.
- **The history indexer failed every run when the optional `HOME_ASSISTANT_TOKEN` was empty.** Home Assistant's
  401 was recorded as `ha_auth_required` and the unit exited 1. With no token set it is now a logged skip
  (`telemetry index skipped N items: Home Assistant token not set ...`, `ha_token_missing`, exit 0), like the
  Signal K read-token skip. A token that is set but rejected still fails the run.
- **`vesselstackctl status` showed `Boat Chat unavailable or not ready` on a healthy system.** Boat Chat's
  readiness required the telemetry index to be at most 15 minutes old, but the indexer runs every 30 minutes,
  so readiness failed for about half of each cycle. The limit is now 45 minutes (`limit_seconds` in `/health`),
  and `status` says `unreachable (URL)` or `not ready: ...` naming each failing readiness layer.
- **Wording: the telemetry sample gives up after about 2-3 minutes, not 2.** Each failed attempt can spend about
  15 s on Signal K timeouts before the 30 s `RestartSec`. When an automatic restart hits the start limit, systemd
  keeps `Result=exit-code` with `ActiveState=failed` (not `start-limit-hit`); `status` already reports that as
  `attention`, and its test now uses that combination.
- **On Ubuntu 26.04 an install to a root whose parent did not exist left Boat Chat without its memory
  index.** uutils `install -d` (the default coreutils there) creates missing parents with the installer's `umask 077`,
  so the new parent was root-only and the service user could not run `boat-chat/.venv/bin/python` ("Permission
  denied", then "memory index: 'ensure' failed"). The installer now creates `VESSELSTACK_ROOT` and `VESSELSTACK_DATA`
  under a local `umask 022`, so new parents are 0755 as with GNU `install`; existing directories are not changed.
  `tests/test-clean-install.sh` checks the parent mode and now names the line of any silent `set -e` exit.
- **A firewall switched off could come back at every boot.** The installer disabled the firewall units and
  removed the rules only with `--start`, `vesselstackctl start` only ever enabled them, and
  `vesselstack-firewall apply` never read `VESSELSTACK_FIREWALL_ENABLE`. So after an install without `--start`,
  `vesselstack-firewall-early` stayed enabled and re-applied the rules on every boot. Now every install and every
  `vesselstackctl start` with the firewall off disables both units and runs `vesselstack-firewall remove`, and
  `apply` prints "firewall disabled in config; not applying" and exits 0 unless the settings file enables the
  firewall.

- **Release-archive signatures could never verify.** `.github/allowed_signers` limited the release
  key to `namespaces="git"`, while `scripts/verify-release.sh` checks archive signatures in the
  `vesselstack-release` namespace, so every signed archive failed with exit 1. The release
  principal's entry now reads `namespaces="git,vesselstack-release"` (same key, principal and
  comment; tag verification is unchanged), and the allowed-signers examples in
  `docs/DEPLOYMENT.md` write the same option. A test checks that every key line in the file allows
  both namespaces. Rollback: revert the option to `namespaces="git"`; archive checks then fail again.

- `get-vesselstack.sh`: after you set a Boat Chat or Control Panel passphrase during the install, the
  closing summary sometimes still said to set one. `signin_is_set` piped `vesselstackctl passphrase status`
  into `grep -q`; under `set -o pipefail` the controller's next output line could die of SIGPIPE once `grep`
  had stopped reading, so a set passphrase intermittently read as not set (and the installer could also offer
  to set it again on a later run). The status is now captured before it is searched. Only the summary text
  and the "set a passphrase now?" offer were affected; nothing was stored wrongly. `tests/test-get-vesselstack.sh`
  checks the function with a controller that keeps writing after the "set" line. Rollback: revert this change
  to `scripts/get-vesselstack.sh`; no data to undo.

- The same `| grep -q` under `set -o pipefail` pattern is gone from `install.sh`, `build-package.sh`,
  `scripts/vesselstackctl`, `scripts/prepare-offline-bundle.sh`, `scripts/verify-release-tag.sh` and
  `scripts/lib/restore-boot`; each now pipes into `grep … >/dev/null`, which reads all of its input. Effects
  that could occur, rarely and intermittently, before this fix: `vesselstackctl` could wrongly report Node-RED,
  Home Assistant or the stack as not running, or a Tailscale Serve port as not served, and act on that; the
  installer could misjudge whether a unit exists or whether an account is in the `sudo`/`docker` groups; the
  restore boot check could miss a mounted backup disk; release-tag verification could miss a "no signature"
  message; and the offline bundle's path-traversal check (`--verify`/`--load`) could let a `../` or absolute
  entry through when `MANIFEST.sha256` was very large. `tests/test-offline-install.sh` now refuses a >128 KiB
  manifest with an early `../` entry, and `tests/test-distribution.sh` fails if any `| grep -q`, `--quiet` or
  `--silent` pipeline returns to `install.sh`, `build-package.sh` or `scripts/`. Rollback: revert these
  lines; no data or configuration to undo.

- **A failed telemetry sample after every reboot.** The sample timer fires 30 s after boot, often while
  Signal K is still loading, so the run failed and `vesselstackctl status` showed a WARN until the next run
  five minutes later. `vesselstack-telemetry-sample.service` now retries every 30 s
  (`Restart=on-failure`, `RestartSec=30s`) and gives up after 4 starts in 5 minutes
  (`StartLimitBurst=4`, `StartLimitIntervalSec=300`), so a Signal K that never comes up still leaves the
  unit failed. `status` no longer reports a timer service as failed while it waits to retry
  (`activating`).
- **MQTT broker down after a reboot.** An MQTT access sync (Control Panel **Apply**, `displayctl sync-mqtt`,
  display commands, `vesselstackctl start`, the installer, the lifecycle reconciler) reloaded Mosquitto with
  `docker kill -s HUP`. Docker records any kill call as a manual stop although the broker keeps running, so with
  `restart: unless-stopped` the broker did not start after the next reboot and displays, Home Assistant MQTT and
  the bridge lost the broker until someone started it. The reload is now `docker exec vesselstack-mosquitto kill
  -HUP 1` (a failure is reported, with no fallback to `docker kill`). Repair for boats that already carry the
  mark: `install.sh --start`, `vesselstackctl start` and `resume` restart once each running `vesselstack-*`
  container that Docker marked as manually stopped (read from its `config.v2.json`, root only; a brief
  interruption, logged as a `NOTE:`), and `vesselstackctl doctor` warns about such a container with the fix
  `sudo vesselstackctl start`. No other `docker kill` was used on a long-running container.
- Boot recovery: every VesselStack service that reads the application or data tree or its env files
  (Boat Chat, the Telegram bot, the Control Panel, the displays bridge, alerts, the telemetry sampler and
  indexer, `vesselstack-firewall`, native Signal K) is now ordered `After=boot-vesselstack-restore.service`,
  so a timer or service no longer fails (`203/EXEC`, "Failed to load environment files") mid-rollback.
  `vesselstack-firewall-early` and `vesselstack-socketcan` stay unordered (they run before Docker; ordering
  them would be a cycle). A test checks every unit and that the boot ordering has no cycle.
- `install.sh --start` now clears a `rolled-back-not-started` boot recovery record (when no restore is
  pending), as `vesselstackctl start` does, so `status` and `doctor` stop asking for a start; other
  records are kept.
- **An orderly reboot during a restore left the stack stopped** (found on a Raspberry Pi). The
  background restore kept running through `systemctl reboot`; once its first folder had moved, a failed
  step rolled it back during the shutdown, where systemd refuses every `systemctl start` ("Transaction
  ... is destructive"). The rollback then recorded `rolled-back` and archived the journal, so at the
  next boot neither `boot-vesselstack-restore.service` nor `vesselstack-resume.service` started the
  stack. Now, when a stop was requested and `systemctl is-system-running` says `stopping`, the restore
  stops at the next phase boundary (or when a step fails) without a rollback: the journal keeps its
  phase, `last_error` says the system is shutting down, and the next boot rolls it back (or holds it with
  `VESSELSTACK_RESTORE_AT_BOOT=hold`). A rollback whose start is refused by a shutdown stays
  `rolling-back` and is not archived, so the boot recovery finishes it. A restore still `prepared` is
  cancelled as before, and a stop request without a shutdown keeps the previous behaviour. The
  background unit also gets `RequiresMountsFor=` for the folders it works on, so their filesystems stay
  mounted until it has stopped. `systemctl soft-reboot` keeps the boot id: run `recover rollback` by hand.
- **Rollback at boot ended `rolled-back-not-started`** (found on a Raspberry Pi under real systemd,
  Debian 13). `vesselstack-homepage-refresh.service` started in parallel with the boot recovery and
  was refused ("A restore did not finish"); when the rollback then started it again, its
  `vesselstackctl homepage refresh` exited 75 ("lifecycle lock is busy") because the recovery holds
  that lock while it starts units, and the blocking `systemctl start` failed. The units that run
  `vesselstackctl` (homepage refresh, backup, Signal K token, resume) are now ordered
  `After=boot-vesselstack-restore.service`; a restore or rollback queues a paused oneshot with
  `systemctl start --no-block` (a queued start counts as started), and the homepage refresh waits for
  the lifecycle lock (`VESSELSTACK_LIFECYCLE_LOCK_WAIT=240`, honoured by `vesselstackctl`) instead of
  failing. Re-run the installer so the updated unit files are in place.
- **Stale "stack was not started" after a boot rollback.** A successful `vesselstackctl start` (and
  `restart`, and `resume` when it starts the whole stack) now deletes a `rolled-back-not-started` record in
  `/var/lib/vesselstack/restore/boot-recovery` when no restore is pending, and queues again a failed
  `vesselstack-homepage-refresh.service`; `vesselstackctl uninstall` deletes the record and its log, so
  `status` and `doctor` no longer repeat it after a start, an uninstall or a reinstall.
- **`vesselstackctl uninstall` noise.** It disables only units whose unit files exist (no more "Failed
  to disable unit ... does not exist" for the backup timer, native Signal K or SocketCAN when they were
  never installed), and runs `systemctl reset-failed` for the removed units, so no `not-found failed`
  entries stay in `systemctl --failed`.
- A restore no longer leaves `vesselstack-homepage-refresh.service` failed. The units it paused for the
  swap were started again while the journal still said `starting`, so a unit that runs `vesselstackctl`
  was refused ("A restore did not finish"). They now start only after the restore is recorded as
  `committed`, and a rollback starts them only after it is recorded as `rolled-back`. Before starting
  them the restore also clears the `failed (signal)` mark left on a oneshot it stopped (such as
  `vesselstack-telemetry-sample.service`), only for units it stopped itself.
  Once they are started the journal records `resumed=1`. A restore whose worker ended in the gap after
  `committed` or `rolled-back` was recorded but before those starts no longer leaves the paused units and
  the paused containers outside the stack stopped: `recover rollback`, the boot recovery and the next
  `vesselstackctl restore` start them (inactive units only, `--no-block`) when `resumed=1` is missing,
  then archive the journal. In `MODE=hold` the boot recovery holds such a journal. `vesselstackctl doctor`
  now says that finishing a pending cleanup also starts what the restore left paused.
  The quiesced-restart regression tests (`tests/test_ctl_lowfixes.py`) now load the shared
  `restore_unit_start` helper that both the rollback and the commit path call.
- Backups keep symbolic link targets as they are. Backups made by 0.9.1 and earlier stored every symbolic
  link target with `vesselstack-backup/` in front (GNU tar's `--transform` also rewrote link targets), so
  `node_modules/.bin/js-yaml -> ../js-yaml/bin/js-yaml.js` was stored as
  `-> vesselstack-backup/../js-yaml/bin/js-yaml.js`. A restore with 0.9.1 or earlier left those links
  broken. The backup now prefixes only member names and hard link targets (`--transform ...,S`).
  `verify-backup` strips that one old prefix from a link target before its link checks (an absolute target,
  an escape from the tree and a loop are still refused), and `restore` strips it on extraction
  (`--transform 's,^vesselstack-backup/,,RHs'`), so old archives still verify and restore with working
  links; the archive and its `.sha256` are never rewritten. Affected paths are typically the
  `node_modules/.bin` links of Signal K (`$VESSELSTACK_DATA/signalk/node_modules`, and
  `$VESSELSTACK_ROOT/signalk-server` in native mode) and Node-RED (`$VESSELSTACK_DATA/node-red/node_modules`).
  If you restored an old backup with an older version, restore it again with this version to repair the
  links. Rerunning the installer repairs only the native Signal K server (it reruns `npm install` there),
  not the Signal K plugins or the Node-RED nodes. Limitation: the old prefix also hid absolute symbolic links
  (`/path` was stored as `vesselstack-backup//path` and passed the checks). They are now refused like any
  other absolute link: an old archive with one no longer verifies, and a backup fails if the application or
  data folder holds one (`find "$VESSELSTACK_ROOT" "$VESSELSTACK_DATA" -lname '/*'` lists them).
- The telemetry history indexer no longer fails its systemd unit (and turns `status` to "attention")
  only because the Signal K read token is missing or pending: when every failed item is
  `signalk_auth_required` it logs one "skipped N items" line with the `signalk-token request` command and
  exits 0; other failures still exit 1. A Home Assistant 401/403 (the shore-power history) is now
  recorded as `ha_auth_required` instead of a raw "HTTP Error 401: Unauthorized".
- `doctor`, `vesselstackctl claim` and the installer's first-run note now report Signal K as claimed when
  `/skServer/loginStatus` answers `authenticationRequired: true` without a `noUsers` key, which is how
  Signal K 2.x reports that users exist (it only sends `noUsers: true` while there are none). A reachable
  server with an unrecognized answer is no longer called "unreachable".
- `doctor` no longer tells the owner to rerun the installer when the installer left the hardware watchdog
  off because the board reports a maximum timeout below 6 seconds; it explains that the watchdog is not
  usable on this board/kernel and what to check.
- **Firewall removal with a custom root.** With the firewall disabled, `install.sh` now runs
  `vesselstack-firewall remove` with its own `VESSELSTACK_ENV`, `VESSELSTACK_ROOT` and
  `VESSELSTACK_SYSTEM_ROOT`, and `vesselstack-firewall` looks for the settings loader and parser under
  `$VESSELSTACK_SYSTEM_ROOT/usr/local/libexec/vesselstack/` first. An install to a custom root (or a
  root test run on a host with a real install) no longer reads the host's `/opt/vesselstack` settings.
  Unchanged when no system root is set. `tests/test-offline-install.sh` now uses iptables stubs too.
- **Signal K security no longer silently blocks VesselStack's readers.** With Signal K security on,
  anonymous reads are off and Boat Chat, the displays bridge, Node-RED and the alerts got HTTP 401 while
  `/signalk` still answered 200. New optional secret `SIGNALK_READ_TOKEN` (a Signal K device token, set
  only by `sudo vesselstackctl signalk-token request|status|clear`; collected by
  `vesselstack-signalk-token.timer`) is rendered into `boat-chat.env`, `nodered.env` (only when set; the
  example flow sends it as `Authorization: Bearer`) and the displays bridge (fallback after
  `DISPLAYS_SIGNALK_TOKEN`). The installer starts one request when Signal K requires sign-in. `status` and
  `doctor` show a WARN-only "Signal K data" line, the alerts report refusal and recovery once, the
  telemetry sample skips with exit 0 (`signalk_auth_required`) and the displays bridge logs 401 and a
  120 s no-data warning. See README "Signal K read token".
- **Control Panel auth module.** The Control Panel loads its shared auth module
  (`vesselstack_auth.py`) from its own install first.
- **Offline bundle and `vesselstackctl status`.** `scripts/prepare-offline-bundle.sh` no longer deletes the bundle it
  has just written when it exits (its cleanup now names only its temporary build directory). `status`
  shows `attention` and a WARN for a timer component (telemetry indexer, telemetry sample, alerts) whose
  service failed its last run, instead of `healthy` from the active timer; the exit status is unchanged.
- **Boot recovery waits for a late-mounting disk.** A restore interrupted by a reboot records which
  filesystem (UUID, else device) each folder lives on. If that filesystem is not mounted when boot
  recovery runs (for example a `nofail` USB SSD that mounts late), recovery holds with "waiting for …
  to be mounted at …", changes nothing, does not count an attempt, and retries at the next boot; once
  the disk is mounted you can also run `sudo /var/lib/vesselstack/restore/current/recover rollback`.
  Journals from older releases are unaffected.
- **`vesselstackctl claim` details.** It exits `3` when it could not read the settings (run it with
  `sudo`). An `https://` address without a port defaults to 443, and a bracketed IPv6 address such as
  `http://[::1]:3000` is understood.
- **An interrupted backup could leave the stack stopped.** Before anything stops the stack, a record
  is written to `/var/lib/vesselstack/resume-pending`. It is cleared only after the stack is started
  again. `sudo vesselstackctl resume` starts what the record lists. `vesselstackctl stop` clears the
  record, so a deliberate stop stays stopped. A leftover record is merged with a new one, never
  replaced by an emptier one. The scheduled backup unit runs `vesselstackctl resume` when it ends,
  also when it was killed. The restore and uninstall paths know the record; uninstall removes it.
- **Backup.** It checks free space first, flushes the archive to disk, removes partial scheduled
  archives left by an interrupted run, and records restarting as well as running containers so both
  are started again.
- **Alerts.** Checks pause only while the backup unit is really active, not on a stale marker. A
  malformed HTTP reply counts as a failure, each check is guarded so one fault does not stop the
  others, and a faulted run reports `last_run_ok` false. New held alert `influx-query`. New alert
  `resume-pending`: it fires when a resume record is older than 15 minutes, fails the heartbeat,
  stays quiet while a backup runs and sends a recovery message when the record is gone.
- **Displays.** A malformed notification no longer clears a latched alarm. A notification nobody has
  reported stays `unknown` until a delta arrives. Emergency ordering is fixed. A repeat means the
  same timestamp and the same value. The notification subscription uses the instant policy. The
  MQTT client ID is `vesselstack-displays-bridge-<8 hex>`. Notification states are matched after
  trimming spaces and lower-casing.
- **Secrets with symbols.** Passwords containing characters such as `/`, `+`, `:` or spaces survive
  an update. The installer refuses to generate new InfluxDB or Grafana passwords when their data
  folders already hold data.
- **Boat Chat history.** History is read in 31-day chunks with a cap of 100 000 rows. A question
  that needs more gets a message asking for a shorter period. Indexed summaries are cached for 45
  minutes. Names of measurements, buckets and paths are escaped in queries, and names with control
  characters are skipped.
- **Boat Chat directions.** Heading, course, bearing and wind direction are averaged as vectors
  (wind angles and yaw in -180 to 180). Directions have no min or max. Below a steadiness of 0.3
  Boat Chat says there is no steady direction.
- **Boat Chat min and max.** They come from a separate query over the stored points, with the time
  of each. The stored history holds one-minute averages, so the text says "min and max are from
  one-minute averages"; a dip shorter than a minute is not visible. If that query fails, Boat Chat
  falls back to window averages and says so (for example "15-minute averages"). Battery voltage
  min and max work the same way. None of this Flux has run against a real InfluxDB.
- **Control Panel and Boat Chat timeouts.** Both close a connection that stalls on a read for 15 s.
  Boat Chat reads the request body before it takes the chat slot.
- **Installer.** `vesselstack-chat.service` is installed with mode `0644`.
- **Firewall ports.** The firewall dropped a hard-coded Boat Chat port `8765` even when the owner had
  changed it, and ignored Signal K and Home Assistant on non-default local ports. It now resolves the
  Boat Chat port the way the installer does (`config/boat-chat.env`, then the Settings-page override
  under `<VESSELSTACK_DATA>/boat-chat/boat-chat.env`); if that cannot be read it warns and uses `8765`.
  The ports of `SIGNALK_URL` and `HOME_ASSISTANT_URL` are dropped too when those URLs point at this
  host (loopback, `localhost` or no host); `3000` and `8123` are always dropped. An invalid explicit
  `BOAT_CHAT_PORT` or `CONTROL_PANEL_PORT` stops the firewall with exit status 1.
- **Firewall apply.** The steps run in the order IPv4 `INPUT`, Docker `DOCKER-USER`, IPv6 `INPUT`. A
  failing step no longer skips the later ones: the script lists the failed steps and exits non-zero,
  so `systemctl status vesselstack-firewall` shows the failure.
- **Boat Chat shore-power cache.** The telemetry indexer built the keep-set of the shore-power cache
  from keys without the profile suffix the cache uses, so they never matched; it now builds them with
  the same function as the cache.
- **Installer.** Ports of disabled components no longer count as collisions; the wizard's UID/GID
  fields are labelled as ignored; scrubbing the sign-in hash handles `export KEY=` lines; during a
  restore the installer does not rewrite recovery files.
- **Boat Chat.** State of charge with Signal K units `ratio` is converted per the specification (1.0 =
  100 %); without metadata a value above 1.2 is read as percent. Over-full tanks and batteries show
  `100% (sensor reads N%)` instead of Unavailable. `/api/maintenance` returns 400 for malformed input
  and 503 when the store cannot be written, with no partial save.
- **Backup and restore.** Hard-link backups verify again (they were wrongly refused); link chains,
  including link-through-link chains under `node_modules`, are resolved and refused only when they
  leave the install, loop, exceed 40 steps or climb above the archive root. Restore flushes system
  files to disk around each rename, also stops loaded `vesselstack-*` units the release does not know
  (never the firewall or socketcan units), and afterwards starts exactly the units it recorded as
  stopped.
- **Uninstall.** Continues with a warning when the stack cannot be stopped; removes
  `/etc/vesselstack/update.env`, the watchdog and journald drop-ins and the settings loader in
  `/usr/local/libexec/vesselstack/`; `--purge-data --yes` also removes `/var/lib/vesselstack` and
  refuses when a removed path is a symlink or mount point. Docker images and `*.pre-restore-*` /
  `*.failed-restore-*` folders are kept and listed.
- **Displays README.** The placeholder Wi-Fi note in the generated `README.txt` appears only with the
  placeholder warning.

### Changed

- **Restore time limit (`VESSELSTACK_RESTORE_TIMEOUT`).** `VESSELSTACK_RESTORE_TIMEOUT` (whole
  seconds, default 2700 = 45 minutes) limits how long a restore may take from stopping the running
  stack to starting the restored one. Extraction and verification of the backup are not timed. 0
  turns the limit off; any other value must be 600 to 86400, and the restore refuses an invalid
  value before reading the backup. If the limit has already passed before anything is stopped, the
  restore ends and nothing is changed. A bounded step killed for another reason before the limit
  (for example out of memory) is reported as killed, not as "time limit reached". If less than a
  quarter of the limit (at most 10 minutes) is left before the first folder would be moved, the restore rolls back and nothing is moved. Only the
  stack controller and the restored installer are bounded. Folder renames are never interrupted, and
  once the restored stack has started the restore commits whatever the time. A restore that runs out
  of time rolls back with its own budget of the limit, at most 30 minutes. If the previous stack
  cannot be started within it, the previous folders are back but not running (exit 3): run `sudo
  vesselstackctl start`, then `sudo vesselstackctl doctor`. As a last resort systemd stops the
  detached restore worker after the limit plus the rollback budget plus 5 minutes (`RuntimeMaxSec`).
  That does not roll back: run `sudo /var/lib/vesselstack/restore/current/recover rollback`, or
  reboot and boot recovery handles it. `recover rollback` and boot-time recovery have no time limit.
  Without a `timeout` command on the system the limit is not enforced and a warning is printed. In
  `--foreground` restores, Ctrl-C does not reach a running stack controller or installer step while
  it is bounded; the journal still recovers. The limit and its deadline are shown by `restore
  --status`, `recover status`, `status`, `doctor` and the follower. Not verified on a Pi.
- **New unit `vesselstack-resume.service`.** A oneshot that runs `vesselstackctl resume --boot` at
  boot, only while a resume record exists. `install.sh` installs and enables it and never starts
  it. An existing install gets it the next time `install.sh` runs, which `vesselstackctl update`
  does. Only `resume --boot` runs count as attempts: after 3 failed boot attempts the next boot skips
  the retry and logs how to run `sudo vesselstackctl resume`. Manual resumes and the resume after a
  backup neither count nor are capped. A record from an earlier version keeps its count, read as boot
  attempts. `resume --boot` waits up to 120 s for Docker.
- **Boat Chat limits.** A message may be at most 4,000 characters. `/api/models` needs access and
  caches the Ollama list for 60 s; `/health` gives limited detail without access. The host-name
  check covers `/api/auth/*`, device-credential requests and, in open mode, all `/api/*`.
- **Sign-in host list.** A request with no port in `Host` is accepted when the extra host list
  names `name:443` or `name:80` (a reverse proxy).
- **Settings added or tightened.** `VESSELSTACK_USER` must exist and not be root (a warning if it is
  in the `sudo` or `docker` group); the browser wizard refuses `root` as the service account name. `VESSELSTACK_ROOT` and
  `VESSELSTACK_DATA` must be absolute paths of letters, digits, `.`, `_`, `-` and `/`, with no `..`
  and no trailing slash, not under `/home` or `/root`. When absent, `INFLUXDB_URL`,
  `HOME_ASSISTANT_URL` and `VESSELSTACK_UNTRUSTED_INTERFACE` default to
  `http://127.0.0.1:8086`, `http://127.0.0.1:8123` and `wlan0`.
- **`vesselstackctl doctor`** checks the installed settings file against the grammar (FAIL with the
  line and an error code; WARN on an older install without `env_file.py`) and reports a pending
  resume record.
- **Tests.** New tests cover `common/env_file.py`, the resume record and unit, the install-time
  settings load, history min and max, and that the three settings readers agree. Run one module
  from the repo root as `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.<module>`.
  Run as root, the install suites now install for a non-root `vsstest` account (removed afterwards
  only if they created it); `tests/test-clean-install.sh` checks that the resume unit is enabled and
  never started, and `tests/test-lifecycle.sh` gained resume and interrupted-backup blocks. These
  shell additions have not been run yet and must pass on Linux CI before release.
  Further new tests: `test_mqtt_tls`, `test_downsample_v3`, `test_history_field_filters`,
  `test_compose_override_callers`, `test_ctl_lowfixes`, `test_display_mqtt_tls`,
  `test_firstrun_warning`, `test_verify_release`, `test_chat_budget` and `test_claim`. Stale
  resume-unit anchor and MQTT bind checks in the shell suites were updated, and shellcheck exemptions
  were added in `scripts/lib/env-load.sh`, `tests/test-socketcan.sh` and `scripts/vesselstack-update`.
- **Downsample task version 3.** Each one-minute window now stores `value` plus `min` and `max` for
  linear fields, and `sin`/`cos` means with a vector-mean `value` for directions and signed angles
  (no min or max). `bootstrap-influx.sh` replaces the version 2 task in place. Boat Chat uses the
  stored min, max, sine and cosine and falls back for older history.
- **Settings documented.** `INFLUXDB_READY_TIMEOUT` (120 s), `VESSELSTACK_DISK_WARN_PERCENT` (80),
  `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED` (empty/true/false) and `BOAT_CHAT_SHARE_IDENTITY` (false) are
  now in the README settings table.
- **Scheduled-backup retention** goes by file modification time (name as tie-break). A manual backup
  to a mounted drive under `/media` or `/mnt` must be root-owned with no group or world write and no
  symlinks; a missing backup folder is created `0700`.

### Upgrade notes

- **Signal K read token.** A boat with Signal K security has no token after updating: approve
  **VesselStack read access** as **Read Only**, expiration **NEVER**, under Signal K **Security > Access
  Requests** within one hour (the installer starts the request; otherwise run
  `sudo vesselstackctl signalk-token request`). Rollback: `sudo vesselstackctl signalk-token clear`, then
  revoke the device under **Security > Devices**; reads fall back to anonymous (401 as before).
- **Node-RED example flow.** An example flow imported earlier lacks the Signal K header: re-import it or add
  `Authorization` (env, `Bearer ${SIGNALK_READ_TOKEN}`) to its WebSocket client; the `?token=` hint is retired.
- **Stricter settings file.** The installer parses `vesselstack.env` and stops at preflight, with
  "Nothing was changed", if a line breaks the grammar. The message names the line and an error
  code, never the value. Inside double quotes, `$` and backticks are refused: use single quotes.
  An unquoted `#` inside a value and an allowed key with two unquoted words are refused. If a key
  appears twice, the last assignment wins (the boat-profile reader of `VESSELSTACK_GID` used to take
  the first). Run `sudo vesselstackctl doctor` before an
  update to see the same result.
- **Stricter values.** `SOCKETCAN_INTERFACE` must match `can0` style names (`^v?can[0-9]{1,3}$`).
  `VESSELSTACK_UNTRUSTED_INTERFACE` is 1 to 15 characters of `A-Za-z0-9_.:-` and does not start with
  `-`. `AIS_DEVICE` must be under `/dev/bus/usb` or `/dev/serial/by-id/`. A trailing `@` in `AIS_IMAGE` is
  refused wherever the value is checked; a value saved from the Control Panel must also use the
  default repository.
- **Data folder deny-list.** `VESSELSTACK_DATA` is refused if it is `/`, `/var/lib`, `/srv`, `/opt`,
  `/usr`, `/etc`, `/var`, `/mnt`, `/media`, `/tmp`, `/boot` or `/dev`, or an existing non-empty
  folder that holds none of `influxdb`, `grafana`, `signalk` or `boat-chat`.
- **Resume unit on by default.** After an update `vesselstack-resume.service` is enabled. To opt out
  run `sudo systemctl disable vesselstack-resume.service`; the next install or update enables it
  again. Without it a pending record still raises the `resume-pending` alert and
  `sudo vesselstackctl resume` still works.
- **Firewall.** With `VESSELSTACK_FIREWALL_ENABLE=true`, devices on the untrusted interface can no
  longer open Signal K, Home Assistant, Boat Chat or the Control Panel. If you reached them over
  that interface, use another network, a VPN or an SSH tunnel. `VESSELSTACK_FIREWALL_ALLOW_TCP` is
  read in strict mode only: in default mode there is currently no setting that reopens one of those
  ports. If the wrong interface is marked untrusted, set `VESSELSTACK_UNTRUSTED_INTERFACE` correctly,
  or set `VESSELSTACK_FIREWALL_ENABLE=false`, and rerun the installer.
- **Firewall ports are read when it is applied.** After changing the Boat Chat port, the Control
  Panel port, `SIGNALK_URL` or `HOME_ASSISTANT_URL`, run `sudo systemctl restart vesselstack-firewall`.
  At boot the rules are applied after Docker has started, which leaves a short window; changing that
  order needs testing on a Pi.
- **AIS ports.** They now follow `VESSELSTACK_WEB_BIND_ADDRESS`. If that is `127.0.0.1`, AIS
  viewers on the boat network no longer connect.
- **Control Panel children.** A setting you save in the panel takes effect in the next command the
  panel runs, without restarting the panel. A variable you set only in the panel's own environment
  no longer reaches `docker` or the installer, except `PATH`, `HOME`, `LANG`, `LC_*`, `TERM`, proxy
  variables, `DOCKER_HOST`, `DOCKER_CONFIG`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `TZ`,
  `VESSELSTACK_SYSTEM_ROOT`, the panel's own `VESSELSTACK_ROOT` and `VESSELSTACK_ENV` paths and the
  hand-off variables the panel names for that command. Put such a setting in
  `vesselstack.env`.
- **Boat Chat.** Messages longer than 4,000 characters are refused. A history question over 100 000
  rows asks you to narrow the period. Logs of the ten services are capped at 3 files of 10 MB.
- **History bucket fields.** The history bucket now holds `min`, `max`, `sin` and `cos` next to
  `value`, about three times the points per linear field. Custom Flux, Grafana or Node-RED queries on
  it must filter `r._field == "value"`; in InfluxQL, select `value` explicitly. Grafana's InfluxDB
  data source defaults to the history bucket; the bundled dashboards read the raw bucket.
- **Manual Compose on TLS installs.** Pass `-f $VESSELSTACK_ROOT/compose.mqtt-tls.yml` after
  `compose.yml`. Release packages refuse to build without `templates/compose.mqtt-tls.yml`.
- **Displays and MQTT.** To reach MQTT from displays, set `MQTT_BIND_ADDRESS` to the Pi's LAN address
  and rerun the installer instead of changing `VESSELSTACK_DATA_BIND_ADDRESS`.
- **Fresh installs report `attention required`** until the Signal K and Home Assistant owner accounts
  exist; run `sudo vesselstackctl claim`.
- **Backups to FAT/exFAT drives** auto-mounted for a non-root user are refused until remounted
  root-owned with mode 755. Archives copied without preserving times count as the newest.

### Rollback

Downgrades are refused: the 0.9.1 installer stops at preflight with "Downgrade from 0.10.0 to 0.9.1 is not
supported" and changes nothing. The way back to 0.9.1 is restoring the verified pre-update backup that
`sudo vesselstackctl update` and the Control Panel make before installing (unless you chose to install without
one). The backup holds the 0.9.1 installer, `vesselstackctl`, units, settings and data, so the restore brings
0.9.1 back:

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

Then clean up what the restore leaves behind. 0.9.1 has no `resume` command and does not remove the resume
unit: run `sudo systemctl disable vesselstack-resume.service`, remove
`/etc/systemd/system/vesselstack-resume.service` and `/var/lib/vesselstack/resume-pending`, then run
`sudo systemctl daemon-reload`. In the InfluxDB UI delete the `vesselstack-stack-reader` token if it is still
listed (0.9.1 does not use it), and in Signal K revoke the **VesselStack read access** device under
**Security > Devices**.

To undo one 0.10.0 change while staying on 0.10.0 (no restore), use the steps below. The default firewall mode
cannot be relaxed port by port; to undo it, set `VESSELSTACK_FIREWALL_ENABLE=false` and rerun the installer. The
read-only InfluxDB token cannot be turned off on 0.10.0 (the installer recreates it); only the restore above
takes it out of use.

- **MQTT TLS:** set `MQTT_TLS_ENABLE=false` and rerun the installer (`config/mqtt-ca/` is kept); for a
  display, set `"mqtt_tls": false`, rebuild and reflash.
- **Downsample v3:** restore the version 2 Flux and `TASK_VERSION=2` in `scripts/bootstrap-influx.sh`
  and rerun it; the extra fields age out with the retention.
- **Daily token budget:** unset it or set `0`; deleting `chat-budget.json` resets today's count.
- **First-run check:** remove the first-run check block from `install.sh` in a local copy.
- **Restore time limit:** set `VESSELSTACK_RESTORE_TIMEOUT=0` in the settings file; restores are then not
  timed and the detached worker gets no `RuntimeMaxSec`.

### Known limits

- Signal K and Home Assistant first-run accounts are not created for you: whoever reaches them
  first on a trusted network can claim them. The installer, `doctor` and `vesselstackctl claim` only
  warn.
- Display firmware has no signature check. The installer checks no release signature itself;
  `scripts/verify-release.sh` and `scripts/verify-release-tag.sh` are manual checks. `vesselstack-update`
  verifies the commit or tag signature of the source it fetches against a root-controlled
  allowed-signers file or keyring, unless `ALLOW_UNSIGNED_SOURCE=true` is set.
- Plain MQTT is cleartext; TLS is opt-in and needs displays rebuilt and reflashed.
- Not yet verified: the downsample version 3 Flux task; display TLS firmware was not compiled; a
  real MQTT TLS handshake was not tested.
- No 48-hour soak has been run yet.
- In the default firewall mode, the dropping of Signal K and Home Assistant on the untrusted
  interface has not been tested against real untrusted traffic.
- The scheduled-backup unit was not tested across a reboot.
- The firewall rules are applied after Docker starts at boot, leaving a short window in which the
  published ports are not yet filtered.
- Whether a Pi on Wi-Fi reconnects after the access point drops out is an operating-system setting,
  not a VesselStack one: with NetworkManager, check the connection's `autoconnect-retries` (see
  [Unattended operation and power](docs/REFERENCE.md#unattended-operation-and-power)).

### Release status

Published directly as the Latest (stable) release on 2026-12-06, without a pre-release soak period.
The 48-hour soak and the [DEPLOYMENT.md](docs/DEPLOYMENT.md) section 7 acceptance were not done
before it was marked Latest. What was verified is what is listed under Verification status above:
automated CI passes and the checks were run on a virtual machine and a Raspberry Pi. A boat should
take the pre-update backup and try a restore in harbour before relying on the new recovery paths.

## 0.9.1 - 2026-11-16

Fixes an install or update that stopped at the installer's check with no reason shown on Docker
Compose older than 2.35. It was published as a pre-release and promoted to the stable release on
2026-11-17.

- **What was wrong.** 0.9.0 failed to install or update on Docker Compose older than 2.35, which
  includes Debian's packaged Compose 2.26. The installer's check stopped with "Compose template
  validation failed for this configuration:" and nothing after it. 0.9.0 used `docker compose
  config --no-env-resolution`, an option Compose gained in 2.35, and then hid Compose's error
  message. Nothing was changed on those systems. The option was added so that the check does not
  need `config/nodered.env`, which does not exist yet when Node-RED is first enabled.
- **What changed.**
  - The installer asks Compose whether it has that option and uses it only then. On older Compose
    it checks the same template and settings with an empty temporary `nodered.env`. Nothing is
    created in the installed tree, also with `--dry-run`, and the temporary files are removed. The
    offline image list and `scripts/prepare-offline-bundle.sh` do the same.
  - If a check fails, the installer prints Compose's own message and no longer runs a different
    command to find it. A failing image list no longer turns into an empty list.
  - The Node-RED env file in `templates/compose.yml` uses the short `env_file` form, so Compose 2.10.2
    and newer can read the template. The file is still required: with the Node-RED profile on and
    the file missing, Compose refuses to start.
  - The installer prints the Docker Compose version it found, for example `Docker Compose 2.26.1
    found`. A Compose older than 2.10.2, the oldest version this release is checked with, only
    gets a warning; the check that follows prints the reason if that Compose cannot read the
    template.
  - Continuous integration now checks the template with real Docker Compose 2.10.2 and 2.26.1
    (Docker's official CLI images, pinned by digest). It was also run by hand on 2.14.0, 2.16.0,
    2.17.3, 2.21.0, 2.22.0, 2.23.0, 2.24.2, 2.29.0 and 5.7.1.
- **Upgrade notes.** From 0.8.0, everything in the 0.9.0 upgrade notes applies; 0.9.1 is the release
  to install. From 0.9.0, nothing extra: update with the pinned installer or the Control Panel.
- **Operational impact.** None at runtime and no state change. Systems with Compose older than 2.35
  that failed at the check can now install or update.
- **Verify.** Run `docker compose version`, then run the update (or `sudo ./install.sh --config
  vesselstack.env --dry-run`) and look for the `Docker Compose ... found` line and `Preflight
  passed`. After the update, `cat /opt/vesselstack/config/installed-version` prints `0.9.1`.
- **Rollback.** The failed 0.9.0 check changed nothing. To go back after a 0.9.1 update, restore the
  verified pre-update backup (downgrades are refused); the fix itself changes no setting or data.
- **Release status.** Published as a pre-release on 2026-11-16 and promoted to the stable release
  (GitHub Latest) on 2026-11-17, after an install and an update (0.8.0 to 0.9.1) on a physical
  Raspberry Pi with Debian's Docker Compose 2.26.1. Still not exercised on hardware: the background
  restore, the recovery at boot after a power loss and the new display firmware. They have automated
  tests only. Take the pre-update backup and try a restore in harbour before you rely on them.

## 0.9.0 - 2026-11-15

Superseded by 0.9.1: 0.9.0 cannot be installed with Docker Compose older than 2.35.

This release makes restore recoverable, lets a boat run unattended, and adds Telegram alerts,
Tailscale remote access, Node-RED and a marine essentials bundle. It also makes the alarm banner
on instrument displays keep working when data or the bridge is lost. It is published as a
pre-release.

### Highlights

- Restore keeps a durable journal and runs in the background. It continues if your terminal
  closes, and it is rolled back automatically at the next boot after a power loss (see Safer
  restore).
- Unattended operation: a hardware watchdog, a cap on the journal size, and optional scheduled
  backups with retention. `vesselstackctl doctor` reports them, Raspberry Pi under-voltage and
  throttling, a configured GPIO shutdown overlay and whether the previous boot ended cleanly.
- Telegram alerts, off by default: low battery, stale Signal K data, bilge and shore power,
  components down, boat computer restarts and failed or stale backups, with an optional heartbeat.
- Tailscale remote access, off by default: `vesselstackctl remote` publishes the Control Panel to
  your tailnet only, and opens no inbound port.
- Node-RED, off by default, with a protected editor and example flows.
- A marine essentials bundle, off by default: NMEA 0183 on TCP 10110, KIP, Freeboard-SK, an
  anchor alarm, a logbook and automatic boat state.
- Signal K data reaches InfluxDB without manual setup, and a new Grafana dashboard, **VesselStack
  Boat Overview**, shows batteries, tanks, engine, navigation (no position) and environment.
- Instrument displays (preview): the alarm banner comes back for every new alarm and says `NO DATA`
  instead of disappearing when an alarm's data or the bridge is lost (see Displays and alarms).
- You can set the version of each component in your settings file. `sudo vesselstackctl component
  versions` shows what is running against the release (see Component versions).
- An install or update that stopped part-way is now reported and can be finished: by
  `vesselstackctl`, the Control Panel and a rerun of `get-vesselstack.sh`.

### Safer restore

- `vesselstackctl restore` writes a journal to `/var/lib/vesselstack/restore/current` (mode 0700)
  before each step. After a power cut the boat computer rolls the restore back at the next boot
  (see below). To do it yourself, run `sudo /var/lib/vesselstack/restore/current/recover status` to
  see how far it got, then `recover rollback` to put the previous folders and system files back
  and start the previous stack. `sudo vesselstackctl restore-recover status|rollback` and `sudo vesselstackctl restore
  --status` do the same through the installed controller. After an interrupted restore that
  controller may belong to the restored, older release; the `recover` script does not.
- Restore refuses up front, with nothing changed, when the application or data folder is not a
  clean absolute path, is `/`, or is inside the other. It also refuses when the application
  folder, the data folder and the staging area are not on one filesystem, or when it cannot
  rename an empty probe folder into and out of each parent (for example a bind mount of the same
  disk). Before the first change it flushes the backup and the journal to disk; on an SD card
  this can take several minutes. Do not interrupt it.
- Restore stops the units and containers that use the two folders, and starts them again after a
  rollback, an abandon or a completed restore. This includes Docker containers outside the
  `vesselstack` compose project that mount either folder, or a parent such as `/` or `/opt`,
  read-write. A parent mounted read-only is left alone. Containers that fail to start are named.
  The firewall and SocketCAN units keep running. Restore tells you when the firewall was running
  before and is not now.
- A rollback that puts everything back but cannot start the stack closes the journal and exits
  with status 3. Run `sudo vesselstackctl start`, then `sudo vesselstackctl doctor`.
- `recover abandon --yes` closes the journal without rolling back. It is allowed only when both
  original folders are in place. It starts the stopped units again, warns if system files may
  already be the restored release's, and lists what it leaves behind.
- Restoring an older backup now turns off the managed features that version does not have, for
  example scheduled backups and Telegram alerts when a 0.8.0 archive is restored. Restore
  lists them after "Restore completed". It also reinstalls `vesselstack-update` and the helpers
  from the restored release. Your own units are not touched.
- When the journal itself cannot be used, the commands print a by-hand procedure. It first stops
  every `vesselstack-*` unit (except the firewall and SocketCAN) and the stack's containers, and
  checks for other containers that mount the folders. It names this restore's own
  `<folder>.pre-restore-<stamp>` and `<folder>.failed-restore-<stamp>`, moves the journal aside
  with `sudo mv -T`, and always ends by starting the stack with the installer of the application
  folder. Refusals that a retry can fix end with the one command to run again instead.
- If the previous folder cannot be put back (missing, a different folder, or a symbolic link), the
  rollback stops and names two ways out. Move the real folder back and run the rollback again. Or
  stop the stack by hand, move the journal aside and restore again from a backup with
  `vesselstackctl restore /path/to/vesselstack-<time>.tar.gz --yes`.
- `vesselstackctl restore ARCHIVE --yes` hands the swap to a background unit
  (`run-vesselstack-restore`) when systemd is running. Your terminal only follows it and prints the
  same lines and exit status as a restore in the terminal. A dropped SSH session or a closed
  terminal no longer interrupts the restore, and you do not need `screen` or `tmux`.
- Ctrl-C or closing the terminal only stops following. `sudo vesselstackctl restore --status
  --follow` re-attaches to a running restore, or shows the last result. `--foreground` runs the
  restore in your terminal, and without systemd it always does. There is no abort: wait for it to
  end, or undo it afterwards with `recover rollback`.
- `status`, `doctor`, `restore --status` and `recover status` report a restore that is running.
  They call it running only while its worker is alive in this boot, so after a power loss they
  show an unfinished restore and the rollback steps.
- A shutdown request before the restore has moved the first folder stops it and rolls it back at
  once. A request before anything was stopped ends it without stopping the stack. Once folders
  are moving, the restore stops at the next step without a rollback during a shutdown (the
  shutdown may wait up to 10 minutes for a running step), and the recovery at boot rolls it back, as
  after a power loss.
- The Control Panel, a browser-started update and the boat profile command report that
  VesselStack is busy while a restore is unfinished, as `vesselstackctl` commands already did.
  `recover rollback` and `recover abandon` are not affected.
- Recovery at boot: `boot-vesselstack-restore.service` runs once per boot, only while a restore
  journal exists. When the journal was written in an earlier boot, it runs the journal's own
  `recover rollback`: the previous folders come back and the stack is started. A journal of the
  running boot is left alone, because that restore may still be going. A restore that finished or
  was rolled back is only cleaned up. Cleaning up an abandoned restore starts the units and
  containers it had stopped, so it runs only in `rollback` mode.
- When the service is not sure, it holds: it changes nothing and writes down why. It holds when
  the journal cannot be read, when a rollback failed in a way a retry cannot fix, and when
  another VesselStack operation keeps the lock for about 5 minutes (ten tries, 30 s apart).
- The service runs `recover rollback` at most 3 times per journal (2 after a failed rollback).
  Every run counts, also one that hung or was cut off by a power loss. After that it holds at
  every boot and the system stays as it is, possibly with the folders half swapped and the
  services stopped, until you run `recover status` and decide.
- `VESSELSTACK_RESTORE_AT_BOOT` is `rollback` (the default) or `hold`, which only records what it
  found. The installer writes it to `/etc/vesselstack-recovery.conf`. A bad value, a second
  `MODE=` line or a file that is not regular means `hold`. A restore from a backup made without
  the setting writes `rollback` again: check the file after a restore.
- The outcome is in `/var/lib/vesselstack/restore/boot-recovery` and `boot-recovery.log` (root
  only), and in `sudo vesselstackctl status` and `doctor`. The journal now also records which boot
  wrote it (`boot_id`) and whether trying a failed rollback again can help (`last_error_kind`).
- Leftover `*.pre-restore-*`, `*.failed-restore-*` and stage directories are never pruned. They
  hold a copy of your data, including secrets. `doctor` warns about them. Delete them yourself
  when you no longer need them. Finished, rolled-back and abandoned restores leave a small record
  under `/var/lib/vesselstack/restore` (the newest three of each are kept).
- A restore or rollback now checks that the list of services it must stop is complete before it
  moves any folder. If the list cannot be built in full, it stops with "the list of units to stop
  could not be built; nothing was moved". Run it again.

### Component versions

- Each container's version is a setting: `SIGNALK_VERSION`, `AIS_IMAGE` (a full image reference),
  `NODERED_VERSION`, `HOMEASSISTANT_VERSION`, `INFLUXDB_VERSION`, `GRAFANA_VERSION`,
  `PROMETHEUS_VERSION`, `NODE_EXPORTER_VERSION`, `MOSQUITTO_VERSION` and `HOMEPAGE_VERSION`. Empty
  follows the release default. A value is kept across updates. `SIGNALK_VERSION` and `AIS_IMAGE`
  are empty by default in `vesselstack.example.env`.
- The installer, the setup wizard and the settings file checks accept only a numbered version of
  the same major line the release uses for the eight newer settings. They refuse floating tags such
  as `latest`, and a setting cannot name another registry. `SIGNALK_VERSION` and `AIS_IMAGE` keep
  the forms earlier releases accepted: a 2.x Signal K tag with or without `v` (used as written) and
  any plain image reference, a moving tag or no tag included; `doctor` warns about a moving tag
  and about an image that is not the release's. The check runs before anything is changed.
- `sudo vesselstackctl start`, `restart` and `component add` refuse a version setting that cannot
  be used (`Nothing was started. Fix or empty <SETTING> in <settings file>, then run the command
  again.`), before anything is stopped. `status`, `doctor`, `component versions` and `stop` still
  work and show the value as written.
- The settings file is the only source of the ten settings. The Control Panel and
  `vesselstackctl` drop an exported value, because Docker Compose would prefer it over the file;
  without this, a Control Panel started before a change could put a container back on the old
  image.
- `doctor` advises rerunning the installer (not `restart`) for a container on another image than
  configured, says when an overridden version is not on this computer yet, and warns more strongly
  about an older override of a component that holds data.
- A version other than the release default is not tested with this release.
- Components that hold data can upgrade it one way, so make a backup first. Going back to an older
  version of such a component may need a restore of a backup made before the change.
- `sudo vesselstackctl component versions [--json]` (read-only) shows the release default, your
  chosen version, the running image and the state of every component. `doctor` warns about each
  override and fails on a running container that does not match its setting. `status` adds one line
  when any component is not at the release default.
- No command or Control Panel dialog changes a version yet. Set it in the settings file and rerun the
  installer.

### Displays and alarms

- The full-screen alarm banner is now on by default for any display that has alarm sources. An
  explicit `"alarm_takeover": false` for the display in `displays.json` keeps it off.
- An alarm no longer clears because its data stopped. An item in alarm whose data goes stale,
  invalid or missing, or whose source disconnects, is reported as lost and stays lost until a
  fresh reading that is not an alarm, an explicit clear, or removal from `displays.json`.
- The banner comes back for every new alarm, also when one alarm clears and another raises in
  the same update. The display follows the `seq` counter that the bridge publishes. A Wi-Fi or
  MQTT blip does not bring a dismissed banner back.
- When the data of every alarm has stopped, the banner says `NO DATA` (or `2 NO DATA`) instead of
  `ALARM`. With one live alarm it says `ALARM` or `ALARMS`.
- An alarm a display has seen does not disappear when the data or the bridge is lost. The banner
  stays up as `NO DATA` with the name of the last known alarm, and a tap dismisses it. Losing the
  link does not switch the page or undo a tap.
- A display that starts while the bridge is down gets the alarm summary the broker holds. If it
  is an alarm, the display switches to the alarm page and shows `NO DATA` with the first alarm's
  name until you tap it, again after every reboot while the broker holds that summary. It shows
  nothing only when the broker holds no summary. Start the bridge to replace a stale summary.
- A display treats the bridge as lost when it has not heard `online` for
  `max(3 × heartbeat_s, heartbeat_s + 15)` seconds (20 s with the example `heartbeat_s` of 5), not
  only when the bridge says `offline`. Tiles then show `--` and the bridge dot turns red. The
  15 s margin covers a bridge that is blocked for about 13 s in a connection attempt. The alarm
  summary, the clock, the notification and Home Assistant tiles and `vesselstackctl display
  status` use the same limit.
- A display compares the unit tag (`cu`) in each reading with the one it was built for. If you
  change a unit, conversion or precision on the Pi, that tile shows `--` and the display logs one
  warning, until you reflash.
- A display takes the night flag from the bridge clock only while the bridge is live, so a
  display that reboots in daytime with the bridge down does not dim. Clock and night mode appear
  with the first clock message after the first `online`: up to about two heartbeats after start.
- The bridge saves the alarms that are live, as well as the lost ones, in
  `<data>/displays-bridge/state.json` (new optional key `live`, with `latched` and `seq`
  unchanged). If the bridge is killed or the Pi loses power during an alarm, it restarts with that
  alarm as lost, so displays show `NO DATA`. When the data returns in alarm, `seq` does not
  change, a dismissed banner stays dismissed and the page does not switch. Without an alarm it
  clears.
- The bridge writes `state.json` at once for a new alarm or a `seq` change. A change that only
  removes alarm ids is written at most once every 5 s, and a clean stop writes what is pending.
  A bridge killed within 5 s of an alarm clearing restarts with that alarm as lost, and it
  clears with its first non-alarm reading. Set `hysteresis` on thresholds of noisy values:
  without it, a value that hovers at the threshold re-arms the banner on every rising crossing.
- A missing, null or invalid value shows `--` at once. Losing the Signal K connection marks
  numeric instruments stale at once. A value that repeats the last source timestamp is no longer
  treated as fresh, so a dead sensor goes stale on schedule.
- Severity is judged on the converted value before rounding, so a tile can turn amber or red one
  rounding step earlier.
- Fire and Flooding in the catalog show `--` until a source reports. `vesselstackctl display
  validate` warns about a fire or flooding notification set to read OK when nothing is reported.
- `vesselstack/v1/bridge/status` is no longer retained. The bridge publishes `online` on connect
  and every `heartbeat_s`, and `offline` on a clean stop or through its last will. A retained
  `vesselstack/v1/bridge/service` is for tools; judge it by its `ts`. `vesselstackctl display
  status` reads it. After connecting, displays show `--` for up to one `heartbeat_s` (5 s by
  default). Numeric payloads also carry a `cu` unit tag.
- Rebuild and reflash each display for the firmware part of this: `sudo vesselstackctl display
  build ID`, then `display flash ID`. Displays you do not reflash keep the old behaviour and
  keep working with the new bridge. The checks are in the hardware bring-up checklist in
  `docs/DISPLAYS.md`.

### Boat Chat

- Answers now say how old their data is. A reading older than 10 minutes is given as stale, with
  its age and local time, and is never presented as current. Engines that are not reporting are
  described that way, not as 0 RPM. The request time and a boat-clock status are included.
- One table (`boat-chat/signalk_units.py`) converts each Signal K value and labels its unit, so a
  number and its unit cannot disagree. For example, an oil temperature of 358.15 K was shown as
  "358.15 F" and is now 185.0 F (85.0 C in metric mode). Headings in radians show as degrees and
  fuel tank capacity is no longer labelled "%". Unknown units are shown unconverted with no
  unit. `navigation.attitude` arrives as three labelled degree values.
- Battery history and fuel answers state when there is no recent data or when logging gaps make
  a total a minimum. Voltage guidance is given only for banks reading 9 to 16 V.
- Telegram chat uses the same data-age rules.

### Fixes

- Alerts: a missing or rejected Home Assistant or InfluxDB token no longer makes alerting go
  silent. You get a message after 5 minutes, and the heartbeat reports a failure.
- An offline bilge or shore sensor is never an all-clear. Alerts also handle clock changes and
  reboots, and the heartbeat reports a failure only for a real problem.
- The Control Panel switch `TELEGRAM_ENABLE` is now labelled "Ask Boat Chat from Telegram". It
  runs the chat bot. Boat alerts are "Boat alerts to Telegram" (`ALERTS_ENABLE`).
- Control Panel: **Back up now** asks for confirmation and lists what goes dark. After losing
  contact the page keeps retrying and reconnects when the phone wakes.
- The Home Assistant blueprints default `notification_actions` to a persistent notification.
- The installer warns, with the package, path and error, when it cannot read a Signal K plugin's
  `package.json`.
- The installer's "settings cannot be written safely" message now points to the README section that
  explains the value rules ("4. Configure the vessel").

### Security

- Node-RED: the editor is protected by a bcrypt passphrase (user `admin`, generated). The
  dashboards use a separate generated passphrase (user `crew`). `settings.js` is root-owned,
  mounted read-only, and a missing file stops the container. `NODERED_BIND_ADDRESS` defaults to
  `127.0.0.1`. The firewall drops the port on the untrusted interface. `doctor` requires 401 from
  `/flows`.
- The Dashboard 2.0 live channel requires the `crew` sign-in. Browsers keep working if they resend
  the cached sign-in.
- Tailscale: no auth key is stored or logged. The Control Panel's Origin check stays strict.
- Recovery at boot runs as root: a systemd unit that runs the restore journal's own `recover`
  command. `/etc/vesselstack-recovery.conf` is read as text and never run.
- The Signal K writer token (`vesselstack-signalk-writer`) can read the raw bucket, including
  position data. It is stored in the plugin configuration with mode 0600.

### Upgrade notes

- Run the full installer to get the new settings and units. An application-only update is not
  enough.
- On a Raspberry Pi the hardware watchdog is armed by default (`VESSELSTACK_WATCHDOG=auto`). Set
  `VESSELSTACK_WATCHDOG="false"` and rerun the installer to opt out. The journal cap defaults to
  `200M`.
- `vesselstackctl status` exits non-zero while an installation or restore is unfinished. A script
  of your own that checks it will see a failure in that state. While a restore is unfinished,
  commands that change the system and the installer refuse to run, and the Control Panel, a
  browser-started update and the boat profile command report that VesselStack is busy.
- The installer adds the script `/usr/local/lib/vesselstack-recovery/restore-boot`, the unit
  `boot-vesselstack-restore.service` (enabled, not started) and `/etc/vesselstack-recovery.conf`
  for the recovery at boot. Nothing changes while no restore is pending. To opt out, set
  `VESSELSTACK_RESTORE_AT_BOOT="hold"` and rerun the installer. Restoring an older backup leaves
  these files in place, and uninstall removes them.
- Restores run in the background unit `run-vesselstack-restore` when systemd is running. Use
  `--foreground` for the old behaviour.
- New alert messages and `/fail` heartbeats appear if `ALERT_BILGE_ENTITY` or
  `ALERT_SHORE_POWER_ENTITY` is set without a valid `HOME_ASSISTANT_TOKEN`. Set the token in
  Control Panel settings.
- If you turned on the old "Send alerts to Telegram" switch expecting boat alerts, you were not
  receiving any. Turn on "Boat alerts to Telegram".
- On the first update to 0.9.0, a Signal K or AIS-catcher version that an older installer had
  written into your settings file (`v2.27.0`, `ghcr.io/jvde-github/ais-catcher:v0.70`) is cleared
  once, with one line telling you, so those components follow the release. They may move to this
  release's version at that update. A value you chose yourself is kept. The decision is made from
  the settings file, not from the environment. Earlier forms still work (`SIGNALK_VERSION` without
  `v`, any plain `AIS_IMAGE`); only a value that cannot work is refused before anything changes:
  a Signal K version that is not 2.x, spaces, quotes, `$` or uppercase in an image name, or a
  name that starts with `-`.
- A scheduled backup stops the whole stack while it runs. The backup drive needs room for
  `VESSELSTACK_BACKUP_KEEP` plus one archives.
- Anything outside VesselStack that reads the retained `bridge/status` (for example a Node-RED
  flow) must read `bridge/service` or listen for the heartbeat.
- Displays need a rebuild and reflash to get the alarm banner and the other firmware changes:
  `vesselstackctl display build ID`, then `display flash ID`, or **Apply to screen** in the Control
  Panel. The new firmware needs this release's bridge: an older bridge sends no heartbeat, so the
  display shows `--` after the link limit. The bridge changes take effect when the update restarts
  the bridge. The first restart reads the existing `state.json`; there is no change to
  `displays.json`.
- Boat Chat answers use new wording and units. Cached summaries keep the old text until they
  refresh.
- The first update into 0.9.0 is run by the old Control Panel, so the unfinished-update notice and
  **Finish this update** button apply from the next update on.
- After restoring a pre-0.9.0 backup, the features listed under "Turned off because the restored
  version does not have them" stay off until you update again.
- The marine bundle downloads about 64 MB of npm packages and needs internet. `--offline` installs
  skip the Signal K data path step. Tailscale is installed from Tailscale's apt repository and is
  not in the offline bundle.
- If you ran an unreleased `main` build, delete `config/node-red/settings.js` as root and rerun the
  installer to pick up the dashboard sign-in.

### Rollback

The installer refuses downgrades. To go back to the previous release, restore the verified
pre-update backup with `sudo vesselstackctl restore <backup-file> --yes`.

To turn off a feature without restoring, change its setting and rerun the installer:

- `ALERTS_ENABLE=false` (or `systemctl disable --now vesselstack-alerts.timer`).
- `NODERED_ENABLE=false` (data in `${VESSELSTACK_DATA}/node-red` is kept).
- `SIGNALK_MARINE_BUNDLE=false`.
- `VESSELSTACK_WATCHDOG=false`, `VESSELSTACK_JOURNAL_MAX_USE=off` and
  `VESSELSTACK_BACKUP_SCHEDULE=off`.
- `SIGNALK_DATAPATH_AUTOCONFIG=false`, then follow README "Signal K and InfluxDB" to remove the
  plugin configuration and the `vesselstack-signalk-writer` token.
- `sudo vesselstackctl remote disable --purge` for Tailscale.
- `"ui": {"alarm_takeover": false}` for a display in `displays.json`, then rebuild and reflash it.
- `VESSELSTACK_RESTORE_AT_BOOT="hold"` for the recovery at boot, or `sudo systemctl disable
  boot-vesselstack-restore.service`. Recovery by hand with `recover rollback` is unchanged.
- `sudo vesselstackctl restore ARCHIVE --yes --foreground` runs a restore in your terminal.
- Component versions: empty the setting and rerun the installer to follow the release again. Going
  back to an older version of a component that holds data may need a restore.
- `sudo vesselstackctl display flash ID --previous` puts the previous display firmware back.
  Do this on every display when you roll the Pi back to an older release, because the new
  firmware needs this release's bridge. An older bridge ignores the `live` key in `state.json`.

### Known limits

- Services still start at boot before the recovery stops them. Holding them back is not in this
  release. Containers that Docker restarts itself are stopped by the rollback, not prevented from
  starting.
- A restore that was interrupted without a reboot is not recovered by the boot unit when it ran
  with `--foreground` or without systemd. A background restore that was killed (for example with
  `kill -9`) needs `sudo /var/lib/vesselstack/restore/current/recover rollback`.
- A restore that had finished all but its last step when power was lost is rolled back at boot.
  The restored folders are kept as `*.failed-restore-<stamp>`. A failed automatic rollback
  leaves the services stopped.
- After the attempt limit the system is held as it is until you run `recover status`.
- The background restore, the recovery at boot and the new display firmware have not been run on
  a real boat computer or display. Tests use stand-ins. CI starts the background unit on a real
  systemd, but with a stand-in payload, not a restore.
- The by-hand recovery commands printed when the journal cannot be used are checked by tests as
  text. They have not yet been run on a boat computer with running services.
- The first value after a bridge restart is accepted once. An alarm whose source never reports
  again after a crash or power cut stays `NO DATA` with no time limit until you forget it (see
  [Alarm summary and takeover](docs/DISPLAYS.md#alarm-summary-and-takeover)).
- Tailscale: every tailnet device can reach services bound to `0.0.0.0` (use Tailscale ACLs), and
  tailnet sign-in failures share the panel's lockout bucket. `--auth-key-stdin` works only when
  the installed Tailscale reads keys from a file. HTTPS publishes the host name in Certificate
  Transparency logs.
- Node-RED can run code: keep it on a trusted LAN or Tailscale.
- Changing a component version is for experts for now. There is no command or dialog for it, no
  automatic backup before the change and no automatic return to the previous version. A version you
  choose is outside what this release was tested with.

### Release status

Published as a pre-release. Automated CI passes; physical Raspberry Pi and display acceptance
are pending. It is not marked Latest until the documented lab checks pass.

### For contributors

- The service tests (Mosquitto ACL, upgrade and bridge tests, Node-RED dashboard auth test) take each
  component's image from `common/component_versions.py` instead of reading `templates/compose.yml`
  as text, which now holds `${X_VERSION:-default}` references; `tests/test-distribution.sh` fails
  if one goes back to a `sed` on the compose `image:` line.
- Restore: `restore_writer_units` used to print its list from a loop reading a process substitution,
  and its callers read it through another one. Under bash 3.2 (macOS `/bin/bash`, which the Python
  tests use) the child's exit sometimes interrupted the write, the loop saw an early end of file and
  some units were neither stopped nor checked, silently. The list is now captured first and printed
  afterwards. `restore_load_writer_units` accepts it only when it is non-empty and equals the known
  units minus the firewall and SocketCAN, so `restore_stop_writers` and `restore_verify_stopped` fail
  before anything is moved. The same capture-and-check is used for the other lists the restore, the
  backup path check and `install.sh` rely on. Tests: 300 calls under load, and refusal for an empty,
  short and half-printed list in the forward restore and the rollback.
- Tests and CI: the background-restore test clean-up signalled the pids it read from `worker-*.pid`
  files, which tests fill with unrelated pids on purpose (`1`, the test runner); on Linux
  `killpg(1, ...)` is `kill(-1, ...)`, which killed every process of the user, the CI runner agent
  included, so the Python step hung. The clean-up now signals only processes the test started: its own
  `Popen` objects (each in a session of its own) and the workers its stub launcher recorded in a file
  only the launcher writes, never pid or group 0 or 1, the test runner, its parent or their groups; a
  regression test proves it. The shell tests guard their `kill` of a parent or process group the same
  way. The "Run all Python regressions" step now has a 20 minute time limit.
  The restore hand-off tests wait the production 30 s launch wait (not 3 s) for a worker, wait for the
  previous worker to release the lock between repeated runs, and print diagnostics when a wait fails.
- Tests and CI: the optional Compose profiles check passes `--no-env-resolution`, the scripted
  wizard answers cover the alerts prompt, the fake npm container runs under `umask 022`, and
  `tests/test-nodered-dashboard-auth.sh` runs in the `service-integration` job (needs internet).
- New tests: `tests/test-restore-detach-systemd.sh` (opt-in, runs the background unit's launcher on
  a real systemd in CI), `tests/test_restore_boot.py`, `tests/test_restore_journal.py` and
  `tests/test_restore_transaction.py` for the journal, the background worker and the recovery at
  boot. The display alarm logic is a header (`displays/esphome/app/vesselstack_logic.h`) that
  `tests/test_displays_logic.py` builds and runs on the host. The lifecycle lock helper
  `common/lifecycle_lock.py` refuses a new lock while a restore is unfinished and gained
  `run --wait SECONDS`.
- Documentation: reference text moved out of the README into the guides that cover it, leaving
  short summaries with links (Control Panel sign-in, Grafana and Homepage first run, Boat Chat
  notes, boat profile, configuration contract). No behaviour changed.
- Component versions: the rules live in `common/component_versions.py`. A parity test checks that
  its release defaults equal the `${SETTING:-default}` values in `templates/compose.yml`. The
  Mosquitto password hashing and the Node-RED helper use the validated effective image, so an
  override applies to them too.
- ShellCheck findings in `scripts/vesselstackctl` are fixed for ShellCheck 0.9.0 and 0.11.0. No
  behaviour change.


## 0.8.0 - 2026-11-12

- Configure the VesselStack Homepage from Control Panel Settings. Choose its palette, heading,
  tile columns and clock. Applying settings refreshes the running Homepage cache, and the Displays
  tile opens the Displays tab directly when the panel is reachable over the boat network.
- Fix display saves and history restores by sharing the Control Panel's existing lifecycle lock
  with the display command.
- Use validated source choices and predefined gauge ranges in the display editor. Configured
  sources stay available offline, and a late refresh can no longer replace a newer revision.
- Tell browser wizard users to return to the installer terminal after saving.

Automated and browser checks cover the main workflows. Physical Raspberry Pi and display
acceptance remains pending.

## 0.7.1 - 2026-11-11

### Highlights

- Made the Control Panel Displays editor easier to use: the active page and its
  layout/capacity stay visible while choosing data, the catalog gains an in-editor
  searchable value picker, and Done/Cancel exits are available even when a draft
  is unchanged.
- Draft previews now use authoritative server geometry when available for an
  unsaved layout and item count, while retaining the older saved-geometry fallback.
- Draft saves retain the revision captured when editing began, so a refresh cannot
  silently replace newer settings; conflicts remain explicit and recoverable.

### Upgrade and rollback

This is a focused Control Panel Displays release. Saved display settings and
backups remain compatible with 0.7.0. If the editor is not suitable for a boat,
restore the verified pre-update backup or reinstall the previous release; do not
rely on an application-only update for shared modules or service changes.

## 0.7.0 - 2026-11-10

### Highlights

- Added schema-v1 boat profiles for engines, battery banks, fuel tanks, and safe Signal K
  paths, including a selected primary house battery bank and combustion/electric engine
  capabilities. Profiles do not generate Home Assistant, Grafana, or display mappings.
- Added a shared configuration registry used separately by the installer, wizard, and
  Control Panel for validation and effective endpoint resolution; it does not read secrets
  or contact services.
- Added telemetry correctness and cache/index improvements: fuel totals distinguish unknown,
  stale, and missing sampled minutes, while historical samples without verified source
  timestamps are excluded from inferred-energy calculations. Added transactional restore
  handling with an external recovery journal, shared lifecycle locking, and mode
  reconciliation across installer, Control Panel, Boat Chat, and profile operations.
- Added lifecycle reconciliation and reliability checks across update, restore, and
  component callers. Existing backups remain the rollback path; use the full installer
  for common-module and configuration changes rather than an application-only update.
- Upgrade from 0.6.4 with the verified backup workflow. Database changes add columns
  only; historical samples without verified source timestamps remain excluded from
  inferred-energy calculations.

This is a pre-release. Physical Raspberry Pi acceptance is still pending, so it is not
the release marked Latest. Do not deploy it to a boat until the documented Pi and
lifecycle acceptance checks pass.

## 0.6.4 - 2026-11-08

### Highlights

- Bug fix: the installer now replaces `/usr/local/sbin/vesselstackctl` atomically (temporary file in the
  same directory, then rename) instead of rewriting it in place. Before, updating with an older
  `vesselstackctl update` could end with `line N: syntax error near unexpected token` after the installer
  finished, because the running old script kept reading the new file. Updating to 0.6.4 no longer shows
  that message, even from older versions, because the 0.6.4 installer replaces the command. Releases up
  to 0.6.3 are unchanged: updating to one of them can still show it once (the install has completed;
  verify with `vesselstackctl doctor` and `status`). Operational impact: none at runtime and no state change. Rollback:
  restore the pre-update backup (downgrades are refused).

## 0.6.3 - 2026-11-08

### Highlights

- Sign-in review fixes: rotating `CONTROL_PANEL_TOKEN`, `BOAT_CHAT_ACCESS_TOKEN` or
  `BOAT_CHAT_SETTINGS_TOKEN` (installer, Boat Chat Settings, panel Settings) now signs out the devices
  issued under the old value (`sudo vesselstackctl devices revoke-all [chat]` for a manual sweep). A sign-in
  store with wrong types is treated as corrupt (fail closed, never overwritten, no 500). In Boat Chat, crew
  can sign out only their own device; others, "all", and the first passphrase need the admin code or an admin
  device. The Control Panel authenticates once per request. Admin bindings are HMAC-SHA256 under a random key
  in the store and are computed from the admin code Boat Chat actually uses (Settings override, then env);
  admin devices from earlier builds must be paired again. A correct sign-in no longer clears an address's
  backoff (global lockout trade-off documented). `vesselstackctl` runs the helper with `python3 -B -I`;
  Boat Chat sends `frame-ancestors 'none'` and `X-Frame-Options: DENY`.

- Homepage (gethomepage.dev, `ghcr.io/gethomepage/homepage:v2.7.0` pinned by multi-arch digest) replaces
  Heimdall as the front door on port 80 (`HOMEPAGE_PORT`). Tiles follow the enabled components and are
  rendered by `vesselstackctl homepage sync` without secrets; custom tiles live in
  `config/homepage-custom/`. `HOMEPAGE_ALLOWED_HOSTS` is managed and regenerated at each start. The
  firewall has an explicit rule for Homepage (trusted interfaces only). Port 443 is no longer published.
- Heimdall is removed. Install/update and `vesselstackctl start` stop and remove an existing Heimdall
  container and image and print a notice; `$VESSELSTACK_DATA/heimdall` is left on disk untouched.
  The `heimdall` component name is replaced by `homepage`. A container named `vesselstack-heimdall` is
  removed only when its Compose project label is `vesselstack`.
- Homepage follow-ups: the `config/homepage*` folders are `0755` and files `0644` even under the
  installer's `umask 077` (the container's service user could not read them before). A retired
  `heimdall` entry in `VESSELSTACK_DISABLED_COMPONENTS` no longer aborts install, update or
  `vesselstackctl` (it is dropped and the cleaned value saved; not converted to `homepage`).
  `HEIMDALL_PORT` becomes `HOMEPAGE_PORT` when that is unset; `HEIMDALL_PORT` and `HEIMDALL_HTTPS_PORT`
  are not written back. The Signal K tile links an existing non-local `SIGNALK_URL`. The container
  runs with `cap_drop: ALL` plus `CHOWN`, `SETUID`, `SETGID`. A new
  `vesselstack-homepage-refresh.service` runs `vesselstackctl homepage refresh` at boot so
  `HOMEPAGE_ALLOWED_HOSTS` follows new DHCP addresses (IPv4 only). Rollback: reinstall the previous release.
- Firewall: the extra `-m conntrack --ctorigdstport PORT -j DROP` rule for Homepage is removed. On the
  untrusted interface port 80 is now blocked exactly as before for inbound Homepage requests (the
  container-port-3000 drop already covered it), but replies to the Pi's own outbound HTTP on port 80 are
  no longer dropped. Strict mode is unchanged.
- Security: the installer imports each wizard passphrase hash only when no passphrase is stored yet
  (`vesselstackctl passphrase set-hash --if-unset`, exit status 3 when one exists) and removes each key
  as soon as its own import is settled, so a failed import of one no longer leaves both keys behind and a
  re-install can never overwrite a passphrase changed since.
- Security: setting or changing a sign-in passphrase now also cancels waiting pairing links, and Boat Chat admin devices are bound to the admin code they were paired under (they lose admin rights when `BOAT_CHAT_SETTINGS_TOKEN` is changed or removed; `--admin` pairing needs a configured admin code).
- Control Panel sign-in is easier: choose a passphrase (`sudo vesselstackctl passphrase set panel`, or
  Settings, Sign-in) and unlock with it, optionally with **Remember this device (30 days)**. Settings lists
  signed-in devices with Revoke and Revoke all; `vesselstackctl devices list|revoke|revoke-all` and
  `passphrase status|clear` manage them from the boat computer. The long `CONTROL_PANEL_TOKEN`
  (`X-VesselStack-Token`) works unchanged for scripts and existing sessions.
- Security: scrypt passphrase hash and SHA-256-only device tokens in root-only
  `config/control-panel-auth.json`; device tokens travel in an `X-VesselStack-Device` header (no cookies,
  no CORS) and device POSTs require a matching `Origin`; per-address backoff plus a global 15-minute pause
  after 20 failures (the token still works). New root-owned shared module `common/vesselstack_auth.py`
  and helper `common/vesselstack_authctl.py`.
- Boat Chat adopts the same sign-in: a separate crew passphrase (8+ characters) with remembered devices
  (`vesselstackctl passphrase set|clear|status chat`, `devices list|revoke|revoke-all chat`, Settings,
  Sign-in). Passphrase sign-in grants access only; the Access code and admin code work unchanged. Device
  tokens use `X-Boat-Chat-Device`; sign-in and device requests need a `Host` naming the machine
  (`BOAT_CHAT_ALLOWED_HOSTS` adds names) and login/passphrase/device POSTs need an `Origin`.
- Security review fixes: passphrase attempts are counted atomically (`LoginThrottle.begin`) so concurrent
  guesses cannot outrun the limit; the Control Panel rejects requests whose `Host` is not this machine
  (DNS-rebinding guard, `421`; extra names via `CONTROL_PANEL_ALLOWED_HOSTS`); `/api/auth/login` and
  `/api/auth/passphrase` always require a matching `Origin`. Documented: the global pause lets anyone on
  the network trigger a 15-minute passphrase lockout (the token still works).
- Pairing links and QR codes: `sudo vesselstackctl panel-link [--for panel|chat] [--admin] [--label TEXT]`
  and Control Panel Settings, Sign-in, **Pair a phone** make a single-use, 10-minute link, typed code
  (`XXXXX-XXXXX`) and QR code that sign a phone in as a remembered device (`POST /api/auth/pairing`,
  `POST /api/auth/pair`). Only the code's SHA-256 is stored; at most three can wait; `--admin` pairs a Boat
  Chat device with admin-code rights. Vendors Nayuki's MIT-licensed `common/qrcodegen.py`.
- Sign-in store hardening: a correct login now withdraws only its own attempt from the throttle's global
  window (`LoginThrottle.begin` returns an attempt handle), so interleaved correct logins cannot erase
  other recorded failures; root no longer chowns files in the Boat Chat data directory. When root edits
  that service-user-owned store (`passphrase ... chat`, `devices ... chat`) it forks a child that drops to
  the directory owner first, and all store files are opened relative to a no-follow directory descriptor,
  refused unless regular with one link, with exclusive temp files.

- Sign-in hardening: root no longer forks the multithreaded Control Panel to change Boat Chat's store; it
  runs `vesselstack_authctl.py` (JSON on stdin and stdout) as a separate process with the service user's
  uid/gid. `AuthStore.transaction()` as root on a foreign-owned directory now raises. Setting the
  Control Panel or Boat Chat passphrase is an atomic compare-and-set: a concurrent change returns 409
  "passphrase changed, try again" instead of overwriting.

- The installer asks for sign-in: `get-vesselstack.sh` offers to set a Control Panel passphrase, a Boat Chat
  crew passphrase and a pairing link (skipped with `--yes`/`--defaults`, which print the commands instead).
  Both wizards gain optional passphrase fields; they write only scrypt hashes (`CONTROL_PANEL_PASSPHRASE_HASH`,
  `BOAT_CHAT_PASSPHRASE_HASH`) that `install.sh` imports and then removes from the env file. New
  `vesselstackctl passphrase set-hash`. The first-sign-in docs now lead with the passphrase or pairing link.

### Security

- Sign-in secrets are stored as scrypt passphrase hashes and SHA-256-only device tokens in root-only
  `config/control-panel-auth.json`; the store fails closed when corrupt and is never overwritten.
  Rotating `CONTROL_PANEL_TOKEN`, `BOAT_CHAT_ACCESS_TOKEN` or `BOAT_CHAT_SETTINGS_TOKEN` signs out the
  devices issued under the old value. Passphrase attempts are throttled per address with a global pause
  (anyone on the network can trigger a 15-minute passphrase lockout; the long token still works). The
  Control Panel rejects requests whose `Host` is not this machine (`421`), and sign-in POSTs need a
  matching `Origin`.
- Homepage runs with `cap_drop: ALL` plus `CHOWN`, `SETUID`, `SETGID`; its image is pinned by digest.

### Upgrade notes

- **Heimdall is removed.** Install and update stop and remove an existing `vesselstack-heimdall`
  container and image (only when its Compose project label is `vesselstack`) and print a notice.
  `$VESSELSTACK_DATA/heimdall` is left on disk untouched; delete it yourself when you no longer need it.
  `HEIMDALL_PORT` migrates to `HOMEPAGE_PORT` when that is unset. The `heimdall` component is now
  `homepage`. Port 443 is no longer published; the firewall has an explicit rule for port 80 on trusted
  interfaces only, so review a hand-managed firewall.
- **Existing sign-in keeps working.** Long tokens (`CONTROL_PANEL_TOKEN`, `BOAT_CHAT_ACCESS_TOKEN`) and
  the access and admin codes work unchanged. Passphrase sign-in stays off until a passphrase is set
  (`sudo vesselstackctl passphrase set panel|chat`, Settings, or the installer questions). Reaching the
  panel through a name other than localhost or the boat's own names needs `CONTROL_PANEL_ALLOWED_HOSTS`;
  scripts calling `/api/auth/login` or `/api/auth/passphrase` must send an `Origin` header. Boat Chat
  admin devices from earlier builds must be paired again.
- **Plain HTTP on the LAN.** The panel, Boat Chat and Homepage use unencrypted HTTP. Passphrases, pairing
  links and device tokens can be read by anyone able to watch that network. Use a trusted LAN only.
- **Rollback.** Downgrades are refused by the installer. Reinstall 0.6.2 with its pinned installer
  (`.../releases/download/v0.6.2/get-vesselstack.sh`); Homepage is replaced by Heimdall again only by that
  reinstall of 0.6.2. Older versions ignore the sign-in store files (`control-panel-auth.json` and Boat
  Chat's store). The display downgrade note still applies: run
  `sudo vesselstackctl display set-theme ID classic` for every themed display before going below 0.6.2.

### Release status

`v0.6.3` is an SSH-signed tag verified by the release workflow against `.github/allowed_signers`.
It is published first as a pre-release and marked Latest after the maintainer's physical Raspberry Pi
install passes. (`v0.6.2` was marked Latest directly rather than staying a pre-release first; that is
the process 0.6.3 returns to.)

## 0.6.2 - 2026-11-07

### Highlights

- The Control Panel's **Back up & install** and **update from folder** no longer fail when the backup
  drive is not mounted. A dialog lets you, for that one request, mount the drive from `/etc/fstab`,
  mount a connected USB drive (ext4 recommended, exFAT allowed; chosen by UUID from a list built as
  root), back up to the system disk once, use a different backup folder, or install without a backup
  (needs an explicit acknowledgement). Nothing is remembered, and neither `/etc/fstab` nor
  `vesselstack.env` is written; `backup_mode` / `backup_skipped` appear in the operation record for
  display only. `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false` (in `vesselstack.env` or the process
  environment, re-checked by the worker) turns off the system-disk and no-backup choices. A drive
  mounted by UUID is verified after mounting; the `/etc/fstab` mount uses `nodev,nosuid,noexec`;
  `--system-disk-once` is refused when the data size cannot be measured. `backup` is accepted only for
  update actions. Without a choice the upgrade still requires a mounted backup.
- New controller commands: `vesselstackctl backup --system-disk-once`, `vesselstackctl backup-drive list
  --json` and `vesselstackctl backup-drive mount --fstab | --uuid UUID`; `vesselstackctl update DIR
  --backup-choice=system-disk-once|skip` is accepted for the Control Panel and the pinned installer.
- New read-only `GET /api/backup-preflight` for the dialog.

### Fixes

- `tests/test-lifecycle.sh` no longer fails intermittently on "Backup is missing the Prometheus data directory": the archive listing is read into a variable instead of `tar -t | grep -q` under `pipefail` (SIGPIPE when the match came early). Test-only; product behaviour is unchanged.
- "Back up to the system disk this once" (terminal menu, pinned installer with a current controller)
  now writes to `/var/backups/vesselstack` and leaves the unmounted `/media` or `/mnt` folder empty,
  so the drive can still be mounted there later. An older installed controller still writes into that
  folder.
- Tests: the VesselTwin preload listing assertion no longer depends on filesystem directory order.

### Displays (preview)

- The Control Panel Displays tab can now edit and apply: pick a colour theme, edit page titles, layouts and items (add from the data list with the reasons shown when something does not fit, optional "Count in alarm banner"), **Save** (with a conflict check against changes made elsewhere), then **Apply to screen** over USB or Wi-Fi with a progress stepper and `To fix:` hints, and **History** with **Restore** and **Put previous firmware back on screen**. New Control Panel endpoints `POST /api/displays/save|deploy|restore|rollback` and `GET /api/displays/history` (token, Origin and JSON-only checks, payloads on stdin). Deploys and rollbacks hold the lifecycle slot, so backups, updates and settings changes wait. Wi-Fi (OTA) updates are not yet verified on hardware; the first flash must be USB. Downgrading: run `set-theme ID classic` first. Hardening: a Wi-Fi upload to an address other than the last successful one needs an explicit confirmation (the firmware holds the Wi-Fi password; `confirm_new_target` on `/api/displays/deploy` and `/rollback`, otherwise 400); **Put previous firmware back** is offered only when the previous image matches the current settings and credentials (restore the matching saved copy first); `--ota` and the panel reject `%` scope ids and the ESPHome names `ota` and `serial` (any case); redaction covers the `secrets.yaml` spelling of non-ASCII Wi-Fi names; `firmware.prev/` is never deleted without a `firmware/` to replace it and a failed `last-flash.json` write removes the stale record; a new notification never counts in the alarm banner unless chosen. Apply is not blocked by a missing builder image (a to-do, with a `To fix:` hint if the deploy fails offline).
- New `vesselstackctl display deploy ID (--ota HOST | --serial DEVICE) [--progress]`: builds only when the stored firmware is out of date and uploads it, all under one build lock, so a retry after a failed upload does not recompile. `--progress` prints `STAGE: render|compile|upload|done`; known failures end with `To fix:` lines; Wi-Fi and MQTT/OTA/API secrets are replaced with `[redacted]` in everything the command prints. `flash` and `deploy` now record each successful upload in the root-only `build/displays/ID/last-flash.json` (when, how, target, image and version; no secret), `display show --json` reports it (`readiness.last_flash`, `readiness.firmware.rollback_possible`), and a deploy never moves a firmware that was never uploaded into `firmware.prev/`. Wi-Fi (OTA) updates are not yet verified on hardware. Rollback: `display restore-config STAMP`, then `display flash ID --previous`; an older VesselStack ignores `last-flash.json`.
- The Control Panel has a **Displays** tab. For each display it shows the name, board, colour theme and whether the latest changes are on the screen (On screen, Changes not on screen, Never flashed, Not built, Unknown), a readiness checklist with the exact command for anything missing, its pages, and an approximate preview of every page in the display's theme with a Day/Night switch and a severity switch. A searchable list of the Signal K values a page can show is marked Live, No live data, Uncatalogued or Used on a display, with the live value when there is one. It reads `GET /api/displays`, `/api/displays/themes`, `/api/displays/catalog[?live=1]` (cached for 30 s) and `/api/displays/serial-ports`, each of which runs one fixed `vesselstackctl display ... --json` command with a 12 s limit, needs the Control Panel token and never returns a stored password, Wi-Fi detail or token. Editing and applying from the tab are described in the entry above; a newer panel can be undone by reinstalling the previous release. New `vesselstackctl display list --json` prints only each display's id, name, board and page count.

- Display data catalog and page-editing commands used by the Control Panel Displays tab: `vesselstackctl display catalog [--live] --json` (about forty common Signal K values with the right units for `BOAT_UNITS`, merged with what is configured and, with `--live`, with what your Signal K server really publishes; positions, MMSI, names and destinations are never read or stored), `show ID --json`, `set-pages ID --if-revision SHA --stdin`, `history --json`, `restore-config STAMP` and `serial-ports --json`. Every change is validated, backed up to `config/displays-backups/` (newest 20, root-only) and restarts the displays bridge only when it reads something that changed. Suggested alarm limits are listed but never applied unless you choose them. Rollback: `display restore-config STAMP`, which refuses a backup whose set of displays differs from the current one (use `display add` / `display remove`, then restore again). `catalog --live` is now bounded to 10 s in total even against a server that answers very slowly. The `ocean` theme uses darker severity tiles with white text so its labels stay legible; rebuild and reflash an `ocean` display.
- The `high-contrast` display theme's warning tile is now dark amber with white text, so its label is readable on it (it was unreadable on the old bright amber). Rebuild and reflash a display that uses `high-contrast` to get it. Theme validation now also requires every theme except `classic` to keep its label legible on severity tiles.
- Instrument displays can use a colour theme per display: `classic` (the default, unchanged), `high-contrast`, `daylight` and `ocean`. List them with `vesselstackctl display themes [--json]` and choose one with `sudo vesselstackctl display set-theme ID THEME` (`ui.theme` in `displays.json`), then rebuild and reflash that display. Night mode keeps the red palette on every theme and the alarm banner is not themed. A display on `classic` (or without `ui.theme`) generates byte-identical firmware, so nothing needs reflashing. **Before downgrading VesselStack, run `set-theme ID classic` on every themed display:** older versions reject the `theme` key and the displays bridge exits.
- Display colours and tile shape come from `displays/themes.json`.

### Upgrade notes

- **Backup choices cannot help the upgrade that delivers them.** The Control Panel worker uses the
  controller and panel that are already installed. For the upgrade to 0.6.2, mount the drive by hand
  or run the update from a terminal with `get-vesselstack.sh`. Rollback: unmount with `umount`; there
  is nothing to undo in `/etc/fstab` or `vesselstack.env`.
- **Displays are a preview and optional.** Installs that do not enable displays (`DISPLAYS_ENABLE`
  unset or `false`) are unaffected. Wi-Fi (OTA) display updates are not yet verified on hardware; flash
  each display over USB first and treat OTA as a lab test (see the Wi-Fi update rehearsal in
  `docs/DEPLOYMENT.md`).
- **Before downgrading below 0.6.2**, run `sudo vesselstackctl display set-theme ID classic` for every
  themed display (a display on `classic` or without `ui.theme` needs nothing). Older versions reject the
  `theme` key and the displays bridge exits with status 2. Downgrades are otherwise refused by the
  installer; restore the verified pre-update backup. A newer panel's display editing is undone by
  reinstalling the previous release; `display restore-config STAMP` and `display flash ID --previous`
  roll back display settings and firmware.

### Release status

`v0.6.2` is an SSH-signed tag verified by the release workflow against `.github/allowed_signers`.
It is published first as a pre-release and marked Latest after the maintainer's physical
Raspberry Pi install passes.

## 0.6.1 - 2026-11-02

### Highlights

- Upgrades and installs now offer to fix an unsupported units setting or an unsafe saved value at the prompt, instead of stopping; unattended runs still stop safely and print the exact fix. Each fix keeps a root-only `*.before-fix-*` copy of the previous settings file, which you can delete once the install works.
- The Control Panel shows the exact fix when an update or backup stops for something you can fix (for example an unmounted backup drive).
- When the backup drive isn't mounted, updates and backups offer to mount it, pick a connected USB drive, check again, or back up to the system disk once, instead of stopping.

### Fixes

- The backup-drive menu now lists a USB drive that has no label (its columns were shifted, so the wrong value reached `mount`), accepts only exactly one listed answer (`1 2` is asked again, never guessed), and is not offered drives that `/etc/fstab` assigns to another mount point. An empty list says how to unmount a drive your desktop already mounted.
- Fresh installs started with `--yes`, `--defaults` or scripted answers no longer let the installer ask questions.
- A drive mounted from the menu is checked before anything is written: its top folder must be owned by root and not writable by others, and no folder on the way to the backup folder may be a symbolic link or belong to another user.
- The prompt library, its parent folders and the folder of a settings file being fixed must be root-controlled; the scripted-answers test hook (`VESSELSTACK_PROMPT_ANSWERS`) is read only from a private file you own. `vesselstackctl uninstall` also removes the prompt library.

- Upgrading a boat whose settings say `BOAT_UNITS=nautical` (offered by older setup wizards) no
  longer stops the update; it is read as metric, and knots and nautical miles are kept.
- A clearer message, naming the file and the fix, for any other unsupported `BOAT_UNITS` value.

### Release status

`v0.6.1` is an SSH-signed tag verified by the release workflow against `.github/allowed_signers`.
It is published first as a pre-release and marked Latest after the maintainer's physical
Raspberry Pi install passes.

## 0.6.0 - 2026-11-02

### Highlights

- Setup wizard: the "Nautical" units option is gone. It produced a configuration the installer
  refused; the choices are now US customary (the default, matching the installer) and metric,
  and knots and nautical miles are always kept. The web wizard asks for the Signal K address
  when you choose "use existing" and has an untrusted-interface field when the firewall is on.
  Back keeps your selections, Continue is blocked until the page has its address token, and
  after saving it shows the next commands to run. It also gains dark mode and screen-reader
  support.
- Control Panel: redesigned around four tabs (Home, Settings, Updates, Maintenance). Home shows
  whether everything is running, the last backup and the backup drive, and whether an update is
  known, with one **Back up now** button and the components with their real names. The result of
  the latest operation stays in a dismissible banner with its log under Details, and every
  stopping or interrupting action asks in an in-page dialog that lists what is affected. Settings
  has a jump list, plain-language help for every field, Advanced sections that start collapsed,
  inline field errors (timezone and numeric ranges are now validated), and one Save and Apply bar.
  The Apply dialog now states what Apply does: it writes the saved settings into the service files,
  running services keep running until their next restart, and only the displays bridge restarts.
  The Maintenance restore hint now shows `sudo vesselstackctl restore <backup-file> --yes`.
  The login accepts a pasted `CONTROL_PANEL_TOKEN=...` line and explains how to reach the panel.
  Updates are checked only when you press **Check for updates**. Dark mode, "Signal K" naming and
  accessibility improvements remain. Stored keys and values are unchanged, and no action's
  behaviour or command changed (the old Install & start and Run preflight buttons are now
  **Reinstall & start** and **Check setup** under Maintenance).
- Boat Chat: the credentials are now called "Access code" and "Admin code" in the interface
  (the environment variable names are unchanged). Phones get a "More" menu, and the header and
  overview status agree. Chat requests time out after 3 minutes, Clear is a two-step action,
  notes and feedback use inline forms, and the trip report downloads as
  `vesselstack-trip-<date>.txt`. A unified brand palette, dark mode and screen-reader
  announcements complete the update.
- Installer: every value written to the env files is checked first, before anything changes and
  also under `--dry-run`, and the env files are written atomically.
- The README is a short landing page with a table of contents, a "What you need" hardware
  list and a table that points each task to the right guide. Deep reference lives in `docs/`
  (`DISPLAYS.md`, `BOAT_CHAT.md`, `CONTROL_PANEL.md`, `MQTT.md`, `NETWORK.md`, `UPDATING.md`;
  developer validation, wizard internals and historical notes in `DEVELOPMENT.md`). Install,
  backup, removal and troubleshooting stay in the README. The README sections that moved to
  `docs/` are listed under "Moved sections" at its end, with links.
- Every quick start now uses the pinned release URL. GitHub's "Latest" release is still
  `v0.4.4` (every 0.5.x release was a prerelease), so `releases/latest/download/` installs 0.4.4;
  it is documented only as a secondary form. The documented default for reaching the Control
  Panel is an SSH tunnel, with direct network access as an opt-in choice.
- The README gains an "Upgrading to 0.6.0" section: what changes for an existing boat, how the
  installer's env-value check behaves, verification, and rollback.
- Hardware guide: the NMEA 2000 section recommends the Copperhill/SK Pang PiCAN-M as a
  field-proven HAT, with power guidance per Pi model and USB and ESP32 alternatives.
  Galvanically isolated interfaces are listed first as preferred (safest); the non-isolated
  PiCAN-M is documented with explicit grounding caveats. The terminal and browser wizards say
  the same, and the installation guide adds a PiCAN-M `config.txt` example. The optional
  Waveshare ESP32-S3-Touch-LCD-2.8C display is listed in the bill of materials as a preview item.

### Fixes

- Control Panel no longer blanks a non-numeric saved boat length or beam on save.
- Boat Chat: a Settings save could blank the server configuration when settings had failed to
  load. Settings no longer opens without loading, and it saves only the fields you changed.
  Saves that blank `BOAT_CHAT_PROVIDER`, `BOAT_CHAT_MODEL`, `BOAT_CHAT_MAX_TOKENS`,
  `BOAT_CHAT_CONTEXT_CHARS`, `BOAT_CHAT_HOST` or `BOAT_CHAT_PORT`, or give invalid numbers, are
  rejected with a 400 (an explicit `null` resets the setting to its default).
- Boat Chat: the access code can no longer be cleared (blank or `null` for
  `BOAT_CHAT_ACCESS_TOKEN` is rejected with a 400) unless `BOAT_CHAT_ALLOW_OPEN=true`, so an
  API-only save cannot lock every client out. Set a new code instead.
- Control Panel: saving settings accepted any text for the timezone. The server now rejects a
  timezone that is not in the system's timezone list (`Europe/Lisbon` is accepted, `Lisbon` is
  not) with a 400 that names the field, and writes nothing.
- Control Panel: numeric settings accepted any number. The server now rejects a value that is
  not a plain number (no units, signs or exponents), a decimal where a whole number is needed,
  or a value outside the allowed range for that setting, with a 400 that names each offending
  field. The page shows these messages beside the fields.
- Installer: an unsafe env value used to be refused only during `--start`, after services were
  stopped and files replaced, and the installed `vesselstack.env` had already been truncated.
  The check now runs first (see Security), and each env file is written to a temporary file in
  the same directory (mode 0600) and renamed into place only when complete, so a failure leaves
  the previous file intact. Ownership and permissions are unchanged. The installer also removes
  stale `.vesselstack.env.*`, `.boat-chat.env.*` and `.control-panel.env.*` temp files (exact
  `mktemp` names only) from `config/` left by a killed run, and the preflight now also checks
  the preserved or generated secrets.
- Displays: Home Assistant numeric items round like instruments (half away from zero, no
  `-0.0`, an integer payload at precision 0, out-of-range values count as missing). A heading
  that rounds up to 360 shows 0.
- Installer env files (`vesselstack.env`, `boat-chat.env`, `control-panel.env`) are written with
  quoting that bash, systemd, Python and Docker Compose read identically, so values with spaces,
  `$` or `!` no longer split or expand.
- The installed `vesselstackctl` defaults to the configured `VESSELSTACK_ROOT`, and `uninstall`
  also removes `vesselstack-update` and `deploy-chat.py`.
- Power tracking splits intervals that cross zero and floors peak inferred charge at 0 W.
- VesselTwin preload: the installer pins `signalk-vesseltwin` 0.2.3 (0.2.2 was never
  published) and also lists it in `signalk/package.json` dependencies so Signal K App Store
  installs do not prune it. An existing preloaded copy is never overwritten; existing boats update
  through the Signal K App Store. `docs/VESSELTWIN.md` lists plugin enablement as its own step
  for preloaded and App Store installs, explains how to reach the admin page, and matches the
  plugin's status messages.
- Documentation corrections: README structure, version references, VesselTwin wording, the
  historical 1.0 scope and validation labels, the screenshot captions (they show the optional
  browser wizard), and the "signed release" wording, which is now "pinned release".

### Security

- `GET`, `HEAD` and `POST /api/settings` require the Boat Chat access code, and `POST` also
  requires the admin code where one is configured. The new optional `X-Boat-Chat-Access-Token`
  header carries the access code when it differs from the admin code, on `GET`, `HEAD` and
  `POST`.
- Unauthenticated loopback settings writes require a local `Host` name (DNS-rebinding defense).
- Boat Chat and Control Panel token comparison handles non-ASCII header text.
- Env-file values that contain an apostrophe together with a backslash, double quote, `$` or
  backtick, and multi-line values, are refused by the installer instead of being written in a
  form some readers would misparse. A preflight checks every value for `vesselstack.env`,
  `boat-chat.env` and `control-panel.env` before anything changes, including under
  `--dry-run`, and names only the offending keys, never the values.
- Release tags must now be annotated tags SSH-signed by the release key in
  `.github/allowed_signers`. The release workflow fetches the real tag object, runs
  `scripts/verify-release-tag.sh` and fails on an unsigned, lightweight or wrongly signed tag
  before anything is built. Changing the allowed key needs a reviewed pull request to `main`.
- Release tag verification also binds the tag's own name and the exact commit CI builds.

### Upgrade notes

- `install.sh --dry-run`, and so `vesselstackctl update` and the Control Panel updater, refuses
  the unsafe env values above before the backup is taken or anything is changed, naming the key.
  The fix is in the README under "Upgrading to 0.6.0".
- Docker Signal K may restart once: a re-run that newly preloads the VesselTwin plugin restarts
  the running `signalk` container (the helper exits with status 10 when it installed something).
- Anything that read `/api/settings` without the access code now needs it, and scripts that call
  `POST /api/settings` need the access code (plus the admin code where configured). Send the
  access code in `X-Boat-Chat-Access-Token` when it differs from the admin code.
- Owners on 0.4.x: update once from the CLI with the pinned installer. The 0.5.0 Mosquitto access
  list cuts off MQTT users that were added by hand to the old password file.
- Owners on 0.5.5 to 0.5.7 can use the Control Panel updater; while 0.6.0 is still a
  pre-release, turn on the switch that lists prereleases (called "Include lab prereleases" in
  the 0.5.x panel and "Include early test releases" in 0.6.0).

### Rollback

Downgrades are refused. Restore the verified pre-update backup that the update takes:
`sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes`. See the README sections
"Updating" and "Backups".

### Release status

`v0.6.0` is an SSH-signed tag (Ed25519 release key, verified by the release workflow against `.github/allowed_signers`). It is published first as a pre-release and marked Latest after the maintainer's physical Raspberry Pi install passes.

### For contributors

- ShellCheck-clean at every severity on the CI runner's ShellCheck 0.9: `install.sh` stale-temp
  cleanup and `scripts/verify-release-tag.sh` argument and signer checks use explicit `if` blocks
  instead of `A && B || C` (no behavior change).
- `tests/test-distribution.sh` checks the pinned ESPHome digest and version in `README.md` or
  `docs/DISPLAYS.md`.
- The board registry validator rejects a board that lists a layout the firmware generator cannot
  render (`list-6` stays defined but unoffered); `displays/README.md` lists `preflight` and
  documents adding a board versus adding a layout.
- In Docker mode the VesselTwin preload helper exits with status 10 when it installed something;
  the installer uses that to restart the `signalk` container.
- Wizard internals moved from the README to `docs/DEVELOPMENT.md` ("Wizard internals").
- Version bump: `VERSION` and `DEFAULT_VERSION` in `scripts/get-vesselstack.sh` are 0.6.0.
- `scripts/verify-release-tag.sh TAG [ALLOWED_SIGNERS_FILE [EXPECTED_COMMIT]]` verifies a release tag (annotated,
  SSH-signed by an allowed principal) and prints the signer and key fingerprint;
  `tests/test-verify-release-tag.sh` covers it with throwaway keys and runs in CI.

## 0.5.7 - 2026-11-01

- Boat Chat supports selectable display units, source-unit-aware metric
  history, and prompts that honor the effective timezone and units without
  guessing unknown source units.
- Telemetry sampling runs every five minutes separately from historical
  indexing every 30 minutes; sampling diagnostics report counts and error
  classes without vessel readings or credentials.
- Optional host metrics add Node Exporter and Grafana health panels; installer
  and Control Panel hardening improve configuration and component lifecycle
  handling.
- Installation, update, offline operation, and Boat Chat documentation now
  match supported behavior.
- Release status: publication is authorized as an unsigned lab prerelease and
  is not a stable or latest release. Physical Raspberry Pi acceptance remains
  pending; verify CI-built assets and test the pinned release before any stable
  promotion.

## 0.5.6 - 2026-11-01

- Lab prerelease: managed Docker/native SignalK installations preload the pinned
  `signalk-vesseltwin` 0.2.1 plugin by default. Existing SignalK mode and any
  existing plugin are preserved; offline Docker installs reuse an existing
  plugin or fail before mutation when preload is enabled and missing. Plugin
  enablement, pairing, and master/category reading switches remain explicit.
- Release status: public lab prerelease only, using the authorized unsigned-tag
  exception; physical Raspberry Pi acceptance remains pending before any stable
  promotion. This is not a signed or latest release.

## 0.5.5 - 2026-10-31

- Lab prerelease: the authenticated Control Panel can check the public
  `jclima/VesselStack` releases API, choose a stable release (or explicitly
  include lab prereleases), and perform a guarded update. The flow downloads
  the release assets and SHA-256 manifest, safely extracts them, runs preflight,
  creates and verifies a mounted external backup, installs only after the
  backup succeeds, then uses a detached updater to restart the Control Panel
  and verifies the new version and boot before reporting success. Progress is
  durable across refresh and reconnect and the log is bounded.
- Maintenance has a standalone **Restart Control Panel** action. Common
  configuration changes no longer require a shell; a changed listen address
  opens the new panel URL. The manual reviewed-path update remains available as
  an advanced option.
- Lab prerelease: align the VesselStack application and repository surfaces with
  the VesselTwin owner-first brand, including the selected Rising Decks identity
  and offline-safe assets. The headless Control Panel access improvements and
  retained MQTT state fixes from 0.5.3 and 0.5.2 remain included.
- Release status: annotated unsigned tag `v0.5.5`, authorized for lab use and
  not latest. CI asset checksums must be verified before publishing; physical
  Raspberry Pi testing remains pending. This is not a stable promotion or a
  cryptographically signed release.

## 0.5.4 - 2026-10-31

- Lab prerelease: align the VesselStack application and repository surfaces with
  the VesselTwin owner-first brand, including the selected Rising Decks identity
  and offline-safe assets. The headless Control Panel access improvements and
  retained MQTT state fixes from 0.5.3 and 0.5.2 remain included.
- Release status: annotated unsigned tag `v0.5.4`, authorized for lab use and
  not latest. CI-generated asset checksums must be verified before publishing;
  physical Raspberry Pi testing remains pending. This is not a stable promotion
  or a cryptographically signed release.

## 0.5.3 - 2026-10-31

- Lab prerelease: make headless Raspberry Pi setup and Control Panel access
  friendlier with an independent, optional trusted-LAN panel mode. The
  `panel-access lan|local` commands require the existing panel token, preserve
  the configured token and port, restart only the Control Panel, and do not
  change dashboard or other service listeners. The panel remains ordinary
  unencrypted HTTP for a trusted network; no firewall rules are changed.
- Release status: annotated unsigned tag `v0.5.3`, authorized for lab use and
  not latest. CI-generated asset checksums must be verified before publishing;
  physical Raspberry Pi tests remain pending. This is not a stable promotion
  or a cryptographically signed release.

## 0.5.2 - 2026-10-31

- Lab prerelease: fix the real bridge's retained MQTT connection state for
  SignalK, preserving the state across broker reconnects and clean shutdown;
  component status topics now become known during startup and the full
  component lifecycle feature set is available in the lab release.
- Release status: annotated unsigned tag `v0.5.2`, authorized for lab use and
  not latest. CI-generated asset checksums must be verified before publishing;
  physical Raspberry Pi tests remain pending. This is not a stable promotion
  or a cryptographically signed release.

## 0.5.1 - 2026-10-31

- Lab prerelease: add a persistent six-component catalog for Home Assistant,
  InfluxDB, Grafana, Prometheus, Mosquitto, and Heimdall. Control Panel and
  `vesselstackctl` can add or remove components; membership is retained across
  restart, reinstall, and update, and user data is retained when a component is
  removed. Adding a component provisions applicable InfluxDB/MQTT integration;
  removing one may leave integrations degraded until it is added again. Hardware
  and systemd services remain configuration-driven.
- The CSV component membership is read-only in the interface and persisted in
  installation state; do not edit state files by hand. Removing Grafana does
  not delete its data, and adding Grafana again restores its component
  membership.
- Release status: annotated unsigned tag `v0.5.1` exists but was not published;
  its release pipeline was blocked by the bridge startup-status race. CI asset
  checksums were not a release-publish claim, and physical Raspberry Pi testing
  remained pending. This is not a stable promotion or a cryptographically
  signed release.

## 0.5.0 - 2026-10-26

- Upgrade notes (behaviour changes for existing installs): (1) Mosquitto now always enforces an ACL, so the first `vesselstackctl update`/`install.sh --start` recreates the broker once (a brief MQTT interruption); MQTT users you added by hand to the old password file lose access unless they are added through VesselStack, and an administrator `MQTT_PASSWORD` containing `:` or leading/trailing whitespace is refused by the installer's dry run before anything changes. (2) The broker configuration and credentials moved to `config/mosquitto/` and `config/mosquitto-auth/`; the installer redoes this on every run, so no data migration is needed (the legacy files are left untouched and safe to delete once the new broker runs). (3) Displays are opt-in: `DISPLAYS_ENABLE=false` is the default, so nothing displays-related runs unless you enable it. Rollback: reinstall 0.4.4 and `vesselstackctl restore` the pre-update backup.

- Harden the displays Home Assistant source after a security review: updates collapse to the last value per configured entity inside a frame and in a bounded latest-state mailbox (a hostile or flapping feed can no longer grow the queue or the work per pass), the bridge applies them once per 0.25 s pass and re-evaluates the alarm summary once per pass, the HA websocket message cap drops from 32 MiB to 2 MiB (the `get_states` fallback on a very large installation needs `subscribe_entities`), the bridge unit gains `MemoryHigh=96M`/`MemoryMax=128M`, HTTP redirects are refused on the HA and SignalK websocket upgrades (websockets 17.3 follows cross-origin ones), the handshake deadline is checked on every frame, `connected` is announced again after a client thread crash, and logs carry the exception class and numeric close code only (never the peer's close reason). The preflight warns about `http://`/`ws://` to a non-loopback Home Assistant. Docs: the token is not entity-scoped (a leaked token can operate every device; a non-admin user only prevents configuration changes) in the README, example env, Control Panel and wizard help, and informational items should use `"alarm": false`. Rollback: revert the commit; no data or configuration changes.
- Add item icons for displays (display dashboard slice S8): an optional `"icon": "<name>"` on instruments, notifications and Home Assistant items, validated against `displays/esphome/fonts/icons.json` (29 bundled Material Symbols names such as `anchor`, `water_drop`, `local_gas_station`, `battery_full`, `solar_power`, `warning`; the error lists a few valid names). The font is a 7 kB static subset (FILL 1, wght 500, opsz 48) of Google's Material Symbols Outlined (Apache License 2.0; licence text, upstream commit and modifications in `THIRD_PARTY_NOTICES.md` and `displays/esphome/fonts/LICENSE-MaterialSymbols.txt`), rebuilt with `scripts/build-icon-font.py` (fontTools in a throw-away venv, not run in CI). Generated firmware adds `font_icons` (28 px) and `font_icons_lg` (40 px) only for the sizes and glyphs actually used, and draws the icon as a static glyph label next to the item's label (above it in tank bars and in 2 x 2 or 3 x 2 status grids, left of it elsewhere) in the label's colour, repainted by the night palette. Configurations without icons render byte-identically (all existing golden files unchanged); new golden `helm-icons.yaml`, schema and render tests, a cmap check that every bundled code point is in the font, and an `esphome config` variant. `displays.dashboard.example.json` gains icons on most items. `displays.dashboard.example.json` compiles with ESPHome 2026.10.0; flash grows from 1212499 to 1221991 bytes (+9492) and RAM from 127227 to 127459 bytes (+232) against the same file without icons. Hardware appearance is not verified. Firmware must be rebuilt and reflashed. Rollback: remove the `icon` keys, reflash, or flash the previous firmware.
- Add Home Assistant items for displays (display dashboard slice S5): an optional top-level `ha` object in `displays.json` (`entity_id`, `label`, `kind` `binary`|`state`|`numeric`, `states` with `match` or `prefix`, `sev` and a 1-10 character `text`, `default`, `alarm`; numeric items take `unit`, `precision`, `thresholds`, `min`, `max`; validated, ids unique across instruments, notifications and `ha`). The bridge gains a Home Assistant websocket client thread (`subscribe_entities`, falling back to `get_states` plus `state_changed`; jittered reconnect; `auth_invalid` disables it and retries every 5 minutes; failures never touch the SignalK side) and an engine that publishes retained `vesselstack/v1/ha/<id>` (`{"v","k","u","st","sev","ts","age"}`, never the state text; `unknown`/`unavailable`/empty are missing and show `--`, an unmatched state takes `default`) and `vesselstack/v1/bridge/homeassistant` (`connected`/`disconnected`/`disabled`); items count in the alarm summary unless `alarm` is false. New `DISPLAYS_HA_TOKEN` (a long-lived token of a dedicated non-admin Home Assistant user; installer, `vesselstackctl`, Control Panel, wizard and example env; stored only in the 0600 `displays-bridge.env`, never logged; the installer preflight warns when `ha` items exist without it) with `HOME_ASSISTANT_URL`. The Mosquitto ACL lets the bridge write and displays read `vesselstack/v1/ha/#`: the next installer run or `vesselstackctl display sync-mqtt` applies it on existing installs. Generated firmware shows binary and state items on `status-grid` (and binary items in the `electrical` shore pill) as a static label plus a compile-time text chosen by the index `k`, coloured by severity through the existing guarded day/night mechanism, numeric items like instruments on every layout that accepts them, and a Home Assistant dot in the header (only when `ha` items exist). Without `ha` items the firmware and all existing golden files are unchanged; new golden `helm-ha.yaml`. `displays.dashboard.example.json` gains seven `ha` items and a reworked Status page (flash 1199131 to 1212499 bytes, RAM 123835 to 127227 bytes). Verified against a fake Home Assistant server (`tests/fixtures/fake_homeassistant.py`), not yet a real Home Assistant; hardware appearance not verified. Firmware must be rebuilt and reflashed. Rollback: remove the `ha` items and `DISPLAYS_HA_TOKEN`, re-run the installer, reflash, or flash the previous firmware.
- Add the `electrical` layout (display dashboard slice S7): one round-board page for the house battery with the state of charge as the 440 px outer ring (the `gauge-arc` ring, with severity colours, neutral blue without thresholds and the header gap orientation), the voltage in 56 px digits in the middle, small SoC and current lines, a fixed `CHG` (above +0.05 A) or `DSG` (below -0.05 A) word, an optional shore pill (a notification shows the severity words `OK`/`WARN`/`ALARM`/`--`; an instrument shows `ON` above 0.5, `OFF` or grey `--`) and an optional solar line. Items map by position to slots (the registry layouts may now declare `slots` with role, types, needs and optional; the validator names the role, for example `items[1] (soc): instrument 'x' needs min and max on layout 'electrical'`). New instrument conversion `negate` for a reversed current shunt (SignalK current is positive while charging); thresholds and the alarm summary use the negated value. Stale, offline or unknown readings blank every number, empty the word and grey the ring and pill, never green. Existing layouts, payloads and the existing golden files are unchanged; new golden `helm-electrical.yaml`. The registry lists the layout for the Waveshare 2.8C after `gauge-arc`, so `display add` still picks `grid-2x2`. `displays.dashboard.example.json` gains `batt_soc`, `batt_a`, `solar_a`, a placeholder `shore_power` notification and an Electrical page (about 15.2 kB more flash and 2.1 kB more RAM). Hardware appearance is not verified. Firmware must be rebuilt and reflashed. Rollback: remove the page, reflash, or flash the previous firmware.
- Add the `tank-bars` and `gauge-arc` layouts (display dashboard slice S6): `tank-bars` draws 1-4 vertical LVGL bars side by side in the content area (60 px wide, 210 px high, label above, value and unit below in a 36 px bold font) and `gauge-arc` one 270 degree arc (440 px, 24 px wide) with a 96 px value, label and unit in the middle and optional static amber/red zone arcs computed from `thresholds`, `min` and `max`; the arc is round-boards only (`gauge-arc needs a round board; use single` on a rect board) and with `ui.header` its gap moves to the top (315 to 225 degrees instead of 135 to 45) so it clears the header. Every instrument on these layouts needs `min` and `max` (the error names the item and the layout). Bars scale to 0..100 and the arc to 0..1000 with `lroundf`, clamped; the firmware reads the number from the payload and builds no text from MQTT data. The indicator follows the severity colours through the same freshness gate and guarded repaint, the night palette repaints tracks, zones and text, and an instrument without `thresholds` is drawn neutral blue, never green. A stale, offline or unknown item shows an empty grey bar or arc and `--`. The registry lists both layouts for the Waveshare 2.8C (after `grid-2x2`, so `display add` still picks `grid-2x2`); payloads, existing layouts and the existing golden files are unchanged, new golden `helm-gauges.yaml`. `displays.dashboard.example.json` gains a `waste` instrument, a Tanks page with `tank-bars` (fuel, water, waste) and a Fuel page with `gauge-arc` (about 35.8 kB more flash and 1.1 kB more RAM than the previous example). Hardware appearance is not verified. Firmware must be rebuilt and reflashed. Rollback: change the pages back to another layout, reflash, or flash the previous firmware.
- Add swipe paging, a header, a night palette and idle dimming (display dashboard slice S4): new per-display `ui` keys `swipe`, `header`, `night` (`off`|`manual`|`schedule`), `day_brightness`, `night_brightness` (5-100) and `dim_after_s` (0-3600), a top-level `night_schedule` (`{"start","end"}` as `HH:MM`, may cross midnight; required by `night: schedule`) and an optional board `ring` in the registry (the Waveshare 2.8C has one); all validated, unknown `ui` keys still rejected. The bridge publishes a retained `vesselstack/v1/bridge/clock` (`{"hm","night","ts"}`) from the Pi's wall clock (`BOAT_TIMEZONE` when set, which the installer now writes to `displays-bridge.env`, else the system zone) on minute or flag change and every heartbeat, only when a display uses `header` or `night: schedule`; the displays already read `bridge/#`. Generated firmware: swipe left/right and a short-tap fallback page with explicit ids, a long press toggles night, and a flag keeps a waking touch or a gesture that already acted from also turning the page (with these keys `on_click` becomes `on_short_click`); the header shows the clock (digits the firmware formats itself from two checked integers, `--:--` when stale), SignalK/bridge/MQTT dots (never green on a dead bridge), the `!literal` page title (glyph-checked) and page dots; night recolours tiles, labels, header and severity colours through guarded lambdas; a single backlight controller applies banner 100 %, idle dim, night, day. Without the keys the firmware and all existing golden files are unchanged. New golden `helm-ui.yaml`; `displays.dashboard.example.json` enables everything (about 16.7 kB more flash and 2.1 kB more RAM). Hardware behaviour (swipe versus click on the GT911, night legibility, PWM at low duty) is not verified. Firmware must be rebuilt and reflashed. Rollback: remove the keys and `night_schedule`, reflash, or flash the previous firmware.
- Add the alarm summary and alarm takeover (display dashboard slice S3): the bridge publishes a retained `vesselstack/v1/alarms/summary` (`{"max","na","nw","nu","ids","ts"}`, ids only, at most 16, alarm ids before warn ids) on change and every `heartbeat_s`, counting only items with `alarm: true` (instruments with thresholds and notifications by default); stale or missing items are `unknown`, and `max` ranks alarm > warn > unknown > ok so a dead feed is never "ok". Nothing is published when no item counts, and a clean stop publishes all-unknown. The Mosquitto ACL lets the bridge write and displays read `vesselstack/v1/alarms/#`: the next installer run or `vesselstackctl display sync-mqtt` applies it on existing installs. New optional per-display `ui` object (`alarm_takeover`, `alarm_page`; validated, unknown keys rejected). With `alarm_takeover` the generated firmware adds a flashing red banner on the LVGL top layer (count, fixed word ALARM/ALARMS, first alarm's `!literal` label), switches to `alarm_page` and sets the backlight to 100 % on a rising alarm, hides it when the summary is stale, the bridge offline or MQTT disconnected, and lets a tap hide it locally; there is no acknowledgement and displays stay read-only. Without the option the firmware and the existing golden files are unchanged. `displays.dashboard.example.json` enables it. Firmware must be rebuilt and reflashed. Rollback: remove `ui`, reflash, or flash the previous firmware.
- Add SignalK notifications and the `status-grid` layout (display dashboard slice S2): optional top-level `notifications` in `displays.json` (`path` under `notifications.`, `label`, `absent` `ok`|`unknown`, `alarm`; ids unique across instruments and notifications) mapped to ok/warn/alarm/unknown severities (`normal`/`nominal`, `alert`/`warn`, `alarm`/`emergency`; the message text is never used). A new `EventEngine` in the bridge publishes them retained to `vesselstack/v1/notifications/<id>` (`{"v":null,"u":"","st","sev","ts","age"}`; `ok` while SignalK is connected, `stale` when it disconnects, republished every `heartbeat_s`) and the bridge subscribes to the notification paths (period 1000 ms); instrument payloads are unchanged. The Mosquitto ACL now lets the bridge write and the displays read `vesselstack/v1/notifications/#`: the next installer run or `vesselstackctl display sync-mqtt` rewrites it on existing installs. The board registry is schema 2 (layouts are `{capacity, min_items, shapes, types}`; schema 1 still accepted) and a board may only list layouts that support its shape. New layout `status-grid` (1-9 items in 2x2, 3x2 or 3x3 cells) with fixed OK/WARN/ALARM/-- words for notifications and severity-coloured cells; existing layouts and the existing golden firmware files are unchanged. `displays.dashboard.example.json` gains notifications and a Status page. Firmware must be rebuilt and reflashed to show the new layout. Rollback: remove the `status-grid` pages and `notifications`, reflash, or flash the previous firmware.
- Add display thresholds and severity colours (display dashboard slice S1): optional instrument fields `thresholds` (`alarm_below`, `warn_below`, `warn_above`, `alarm_above`, `hysteresis`, in display units), `min`, `max` and `alarm` in `displays.json` (validated; `min`, `max` and `alarm` are stored for later widgets). The bridge adds a `sev` field (`ok`/`warn`/`alarm`/`unknown`, after `st`) to the payload of instruments with thresholds only, computed on the rounded value with hysteresis when severity decreases; a severity change publishes like a value change. Generated firmware colours the tile (green/amber/red, grey when the tile shows `--`) for those instruments only; configurations without `thresholds` render and publish exactly as before (golden files unchanged). Existing firmware ignores `sev`; to see colours run `display build` and `display flash`. New `displays/severity.py`, `displays/displays.dashboard.example.json`, `DISPLAYS_COMPILE_CONFIG` for `tests/compile-display-firmware.sh`. Rollback: remove `thresholds` and reflash, or flash the previous firmware.
- Docs: the Waveshare ESP32-S3-Touch-LCD-2.8C is now verified on real hardware (colours, orientation, round safe area and touch coordinates correct with no knob changes; SignalK, bridge, MQTT and screen end to end with a Pi build and serial flash). OTA, long-term stability and `.local` resolution are not yet verified. The bring-up checklist stays for other units. Documentation and a comment only; no behaviour change.
- Add instrument displays preview: configuration schema and validation (`displays/displayctl.py validate`), unit conversions, MQTT topic/freshness logic, and a board registry seeded with the Waveshare ESP32-S3-Touch-LCD-2.8C. Nothing is installed or wired into the stack yet.
- Always enforce a Mosquitto ACL: the administrator account keeps full access, unlisted accounts get none, and `DISPLAYS_ENABLE=true` adds a scoped bridge account and generated per-display read-only accounts (`displayctl.py sync-mqtt`). Passwords are hashed in the pinned Mosquitto image with no secrets on a command line, and the temporary plaintext list is `root:root` 0600 so the broker can never read it. `acl` and `passwords` live in `config/mosquitto-auth/` (directory `root:1883` 0750, mounted read-only into the broker; files `1883:1883` 0600) instead of the broker-writable data directory, and the root-run sync uses no-follow file operations, refuses symlinks, runs its hashing container with no network and only `CHOWN`, and holds the shared `config/.displays.lock`. The Mosquitto configuration moved to the directory mount `config/mosquitto/` (`root:root` 0755; the legacy `config/mosquitto.conf` is left untouched so an old container survives reboots until it is recreated); the first `install.sh --start`/`vesselstackctl start` recreates the broker once, and a render-only run prints a notice while the old container is still running. `install.sh --dry-run` (also run by `vesselstackctl update` before its backup) now rejects an unusable `MQTT_PASSWORD`, colliding names, an invalid `displays.json` and an unavailable Mosquitto image before anything changes, and a real run syncs before it installs the new `compose.yml`/Mosquitto configuration. `displays-bridge.env` is `root:root` 0600 and Apply try-restarts a running bridge. Old `$VESSELSTACK_DATA/mosquitto/{passwords,acl}` files are left unused and safe to delete. Manually added MQTT users lose access unless added through VesselStack.
- Add the opt-in `vesselstack-displays-bridge` service (`DISPLAYS_ENABLE=true`): it subscribes to SignalK `vessels.self`, publishes the configured instruments to the `vesselstack/v1` MQTT topics with freshness (`ok`/`stale`/`missing`), heartbeat, retained `bridge/status` with a last will, and SignalK reconnect with backoff. The installer seeds an instruments-only `config/displays.json` when missing (never overwriting it), creates `displays/.venv` with pinned `paho-mqtt` and `websockets` only when enabled, and renders a 0600 `config/displays-bridge.env` (bridge MQTT password and optional `DISPLAYS_SIGNALK_TOKEN`). `vesselstackctl` and the Control Panel manage the unit; `vesselstackctl logs displays` is new. Rollback: `DISPLAYS_ENABLE=false` and re-run the installer with `--start`. Its dependencies are installed with `pip --require-hashes` (hashes generated by `scripts/pin-displays-requirements.py`) before anything is rendered, into a root-owned but service-user-readable environment (the installer runs under `umask 077`); an offline first install aborts untouched and a satisfied re-run needs no network. A bad SignalK message is logged (rate limited) and dropped instead of reconnecting, the MQTT client queue is bounded, and exit statuses 2 and 3 stay stopped (`RestartPreventExitStatus=2 3`). The Control Panel validates the bridge MQTT username (and its difference from `MQTT_USERNAME` when displays are enabled) and rejects control characters in the SignalK token, like the installer.
- Add display lifecycle commands: `vesselstackctl display list|add|remove|rotate|wifi|status` (also `python3 displays/displayctl.py ...`). `add` creates a default page from the board's largest layout, `remove` deletes the display and its stored credentials, `rotate` regenerates its generated secrets (reflash required), `wifi` stores shared Wi-Fi credentials read from the terminal (never argv) in `displays.secrets.json`, and `status` reads the retained bridge/display topics through the Mosquitto container with the broker credentials streamed over stdin. Changes take an exclusive lock, use no-follow atomic writes that keep modes 0644/0600, and sync MQTT access. Rollback: restore `displays.json` and `displays.secrets.json` from a backup and run `sync-mqtt`.
- Add the display ESPHome project generator: `vesselstackctl display render ID` writes a validated, self-contained project (device file, `secrets.yaml`, board and app packages, bundled Roboto Condensed fonts) to the root-owned `$VESSELSTACK_ROOT/build/displays/ID/project/` (0700/0600, no-follow, previous project kept as `project.prev`, excluded from backups), and `display export ID --output FILE|--stdout` streams it as a deterministic tar.gz for building on a laptop. Pinned to ESPHome 2026.10.0 (`displays/esphome/IMAGE`, digest-pinned image), no fallback AP or captive portal, per-display generated OTA password and Home Assistant API key (`rotate` now regenerates them too), labels/units/secrets emitted as `!literal` so ESPHome substitution and Jinja cannot run on user text, and glyph coverage checks against the bundled font (also in `displayctl.py validate`). Boards in `registry.json` now require `esphome_package`. The generated config validates and compiles (CI: `tests/test-displays-esphome-config.sh`); the Waveshare 2.8C is hardware-unverified. Rollback: delete `$VESSELSTACK_ROOT/build/` and reflash a previous firmware; no running service changes.
- Add optional on-Pi display firmware build and flashing: `vesselstackctl display build ID` renders and compiles in a one-shot `docker run --rm` container of the digest-pinned ESPHome image (toolchain cache in the named volume `vesselstack-esphome-cache`; never a Compose service) and stores `firmware.factory.bin`, `firmware.ota.bin` and a `manifest.json` (image digest, VesselStack version, source hash, sha256s, UTC time) in `build/displays/ID/firmware/`, beside `project/` and never mounted into a container (one previous build kept as `firmware.prev/`); `display flash ID (--serial DEVICE | --ota HOST) [--previous] [--force]` refuses firmware whose compiled-in credentials are no longer current (`secrets_sha256` in the manifest, e.g. after `rotate` or `wifi`) unless `--force`, verifies the recorded sha256 and uploads exactly those bytes (a verified copy in a private temp dir, mounted read-only next to a project freshly re-rendered from the configuration into that private dir, never the compile-writable `project/`; refused when the configuration changed since the build unless `--force`; USB uploads run with `--network none`) with `esphome upload --file` (factory image at 0x0 over USB, OTA image over the air), never compiling or pulling. Build refuses to start without 3 GB free (1 GB with a warm cache). `render`, `export`, `build` and `flash` of one display now serialise on a per-display lock (`build/displays/.ID.lock`, waits up to 30 s and says "another build/flash for ID is running"), and `display remove` deletes the display's whole build tree (project and firmware with the old credentials), `display wifi --clear` always (even with no stored credentials) deletes `secrets.yaml` from every rendered tree of every display (`project*`, old-layout and `ID.new`/`ID.prev`, no symlink followed, under each display's lock) and `display wifi` warns that earlier projects and firmware keep the old Wi-Fi credentials, `export --output` creates the file relative to its no-follow-opened directory (symlinked directory refused) and under sudo hands the 0600 file to `SUDO_UID`/`SUDO_GID` only when that directory is owned by that user and not group/world-writable (otherwise it stays root-owned with a `sudo chown` hint), the documented `--stdout` redirect now runs under `umask 077`, `render` replaces only `project/` and never touches the stored firmware (an old-layout build directory is migrated on the next render; its superseded plaintext project is deleted), `uninstall --purge-data` also removes the cache volume, and `tests/test-image-manifests.sh` checks the ESPHome image for linux/arm64. Laptop export stays the primary path. Rollback: stop calling the commands; delete `$VESSELSTACK_ROOT/build/` and `docker volume rm vesselstack-esphome-cache`.
- Reject display ids that end in a hyphen (they could not form a valid MQTT username/hostname) and make `write_atomic` refuse a symlinked destination and open its temporary file with `O_NOFOLLOW`.
- Changed: the single code path that writes Mosquitto credentials is now `displays/displayctl.py sync-mqtt` (hashed with `mosquitto_passwd -U` in the pinned image; no password on a command line). It replaces `scripts/mosquitto-credentials.sh` (`mosquitto_passwd -b`, fingerprint file), which is removed together with its helper image lookup; the offline bundle takes the Mosquitto image from `templates/compose.yml`. Broker account files live in the root-owned `config/mosquitto-auth/` directory and the broker configuration in `config/mosquitto/`; the legacy `$VESSELSTACK_DATA/mosquitto/passwords` and `config/mosquitto.conf` are left untouched. Any extra accounts added by hand to the old password file are not carried over.
- Fixed: the setup wizard (and `vesselstack-wizard.py --validate`, used by the bootstrap) knows `DISPLAYS_ENABLE`, `DISPLAYS_BRIDGE_MQTT_USERNAME` and `DISPLAYS_SIGNALK_TOKEN`, so the shipped example environment validates.
- Added: offline installs refuse `DISPLAYS_ENABLE=true` before changing anything unless the displays virtual environment already exists; the displays bridge dependencies (`displays/requirements.txt`) are not part of the offline bundle yet.
- Changed: the terminal wizard (0.4.2) also asks the `DISPLAYS_*` settings as advanced questions (the token as an optional hidden secret), and `--set DISPLAYS_ENABLE=true` (and the other two) is accepted by the headless installs.
- Docs: displays on the boat LAN need MQTT published beyond loopback; the README now points to `vesselstackctl lan all --yes` (which also publishes InfluxDB and Prometheus; there is no MQTT-only preset yet) and warns that `lan dashboards`/`local` reset `VESSELSTACK_DATA_BIND_ADDRESS` to `127.0.0.1`. Merged 0.4.3 (`lan`, `urls`, memory index, SignalK data directory repair) with the displays commands; `vesselstackctl` offers both `lan` and `display`, and `start` still renders the broker ACL.

## Version renumbering (2026-10-25)

The project is not ready for 1.0, so the version history was renumbered from 1.x to 0.x on 2026-10-25. Only the version numbers changed: the code, dates and behaviour of each release are as described in its entry. Former `v1.x` tags and GitHub releases were removed; use the `v0.x` ones. Mapping:

| Former version | New version | Date |
| --- | --- | --- |
| 1.4.1 | 0.4.1 | 2026-10-25 |
| 1.4.0 | 0.4.0 | 2026-10-24 |
| 1.3.0 | 0.3.0 | 2026-08-28 |
| 1.2.0 | 0.2.0 | 2026-08-25 |
| 1.1.0 | 0.1.0 | 2026-08-25 |
| 1.0.1 | 0.0.2 | 2026-08-21 |
| 1.0.0 | 0.0.1 | 2026-08-21 |

Note that the number 0.1.0 now means the former 1.1.0; an older, pre-release "0.1" configuration layout (migrated by the former 1.0.0 release) is a different thing.

Upgrading a machine that installed a former 1.x release: its `config/installed-version` still says `1.x.y`, which is numerically newer than `0.4.1`. `migrate.sh` and `get-vesselstack.sh` contain a one-time renumbering shim that treats an installed 1.0.0/1.0.1 as 0.0.1/0.0.2 and any other installed `1.M.P` as `0.M.P` when the target is a 0.x release, so `get-vesselstack.sh` or `vesselstackctl update` upgrade such machines normally (a 1.4.1 install is the same release as 0.4.1 and the marker is simply rewritten). Without the shim (an old `migrate.sh` from an earlier release) the upgrade is refused as a downgrade; the manual path is `sudo vesselstackctl backup`, then write the matching new number into `/opt/vesselstack/config/installed-version` (for example `echo 0.4.1 | sudo tee ...` for a 1.4.1 install; the configuration format of each release is unchanged by the renumbering), or reinstall 0.4.1 and `vesselstackctl restore` the backup.

## 0.4.4 - 2026-10-26

- Fixed: **Prometheus metrics were not persisted or backed up.** The container kept its TSDB in an anonymous Docker volume, lost whenever the container was re-created and not covered by `vesselstackctl backup` (which archives `VESSELSTACK_ROOT` and `VESSELSTACK_DATA`). `templates/compose.yml` now bind-mounts `${VESSELSTACK_DATA}/prometheus` at `/prometheus` (the image's `--storage.tsdb.path`; the config mount stays read-only). The image runs as `nobody` (uid/gid 65534, verified against `prom/prometheus:v2.55.0`), so `install.sh` creates the directory `65534:65534` mode 0750 before `compose up` through `safe_data_path` (never a symlink) and repairs an existing empty wrongly-owned directory, or a populated `root:root` one, under the same conservative rules as the SignalK directory (now one shared helper, `ensure_container_data_dir`).
- Added: `PROMETHEUS_RETENTION` (default `30d`, `^[1-9][0-9]{0,4}[hdw]$`, validated by the installer, the wizard and the control panel; an advanced wizard prompt and a control-panel field) sets `--storage.tsdb.retention.time` so the disk cannot fill. The command line repeats the image defaults because overriding `command` replaces them. `vesselstackctl doctor` checks that the Prometheus data directory is writable by uid 65534.
- Migration: existing installs keep their old history in the orphaned anonymous volume, which is left untouched (no copy, no deletion). Prometheus starts with an empty bind-mounted store after the update; old metrics stay in the orphaned volume (`docker volume ls`) until you run `docker volume prune` (only after `docker ps -a` shows no stopped container you still need). Rollback: reinstall 0.4.3; it uses the old volume again.
- Added: the browser wizard now asks "Who should be able to reach the dashboards?" (`local`, `dashboards` default, `all`) with the terminal wizard's text, including the `all` warning (Prometheus has no login; use the firewall). The server expands the preset with the shared `LAN_PRESETS` mapping (`expand_lan_access`), rejects unknown names with HTTP 400, never stores `LAN_ACCESS` and never touches the control panel address. Tests cover expansion through the save API, invalid presets, precedence over explicit binds and the warning in the page.
- Added: **`local` now really limits Home Assistant.** New `HOMEASSISTANT_BIND_ADDRESS` (default `0.0.0.0`; IPv4, validated by the installer, wizard and control panel) is set by the LAN presets (`local` -> `127.0.0.1`, `dashboards`/`all` -> `0.0.0.0`). For a non-default value the installer and `vesselstackctl lan` manage one delimited `http:` / `server_host:` block in `${VESSELSTACK_DATA}/homeassistant/configuration.yaml` (verified against `home-assistant:2026.6.4`: it listens on `127.0.0.1:8123` only; a second `http:` key is a duplicate-key error). A user-owned `http:` is never edited (manual instructions are printed, doctor warns); a running Home Assistant gets `check_config` first (file restored on failure) and is the only container restarted. New `vesselstackctl ha-http sync|status`; `lan --dry-run` prints the file action; `doctor` and `urls` report it. Rollback: `lan dashboards`, or delete the marked block and set the variable to `0.0.0.0`.
- Docs: SignalK remains unrestricted by every preset: signalk-server v2.27.0 binds `server.listen(port)` (all interfaces) with no environment variable, `settings.json` key or CLI option for the address. Only the firewall's strict mode can limit port 3000 (on the untrusted interface); the former blanket statement that neither service is covered was replaced by this exact split.
- Tests: clean-install ownership and mode, repair of an empty root-owned directory, retention validation, compose static checks, and the lifecycle backup containing the Prometheus directory.

## 0.4.3 - 2026-10-26

- Fixed: `SIGNALK_MODE=docker` first installs failed with `EACCES: permission denied, open '/home/node/.signalk/package.json'` and the SignalK container restarting. `VESSELSTACK_DATA` is root-owned since the data-root hardening and no release created `<data>/signalk` in docker mode, so Docker created the bind-mount source as `root:root`, which the image's `node` user (uid/gid 1000, config directory `/home/node/.signalk`, verified against `cr.signalk.io/signalk/signalk-server:v2.27.0`) could not write. `install.sh` now creates it as `1000:1000` mode 0750 before `compose up`, through the same symlink and ownership checks as the other managed mount roots. Native mode is unchanged (service-user-owned, created by `scripts/install-signalk-native.sh`); existing mode creates nothing.
- Fixed: upgrades repair an existing root-owned (or otherwise wrongly owned) `<data>/signalk`: chowned to 1000:1000 non-recursively when empty, recursively (never through symlinks, same filesystem only) otherwise, and the installer prints what it changed. A symlink at the directory or anywhere inside it is refused without changing anything.
- Added: `vesselstackctl doctor` checks the SignalK data directory in docker mode; when the container is not running and the directory is not writable by uid 1000 it fails with the symptom and the one-line fix (`sudo chown -R 1000:1000 <data>/signalk && docker restart vesselstack-signalk`), and only warns when the container runs.
- Audit: the other bind mounts need no change. Home Assistant and Heimdall write `/config` as root-started containers (Heimdall's linuxserver init chowns it to `PUID:PGID`; image behaviour read from the image documentation, not re-verified here, and both were healthy on a real 0.4.2 install); Mosquitto's entrypoint chowns `/mosquitto/data` to uid 1883 when started as root; InfluxDB (1000:1000) and Grafana (472:0) roots are created by the installer; Prometheus and the Grafana provisioning and dashboards mounts are read-only, world-readable root-owned files; AIS-catcher has no data bind mount.
- Docs and tests: README and `docs/INSTALLATION.md` troubleshooting entry; `docs/DEPLOYMENT.md` renumbered to 0.4.3. Tests cover creation before `compose up`, repair of a root-owned directory (empty and populated), refusal of symlinks, and the doctor hint.
- Fixed: **Boat Chat never became ready on a fresh install.** `/health` showed `readiness.layers.memory = {ready: false, chunks: 0}` because the memory index was only ever built by hand (`memory_index.py rebuild`); neither the installer, the telemetry-indexer timer nor `vesselstackctl` ran it. New `scripts/memory-index.sh` runs `memory_index.py` as the service user (`runuser`, or `setpriv`) with the units' minimal environment (`env -i`, `BOAT_CHAT_STATE_DIR`, `BOAT_CHAT_ENV`; `BOAT_CHAT_EMBEDDING_MODEL` and `BOAT_CHAT_MEMORY_DB` only when set in `config/boat-chat.env`, validated and never sourced) and checks that everything it created is owned by the service user. `memory_index.py` gains `ensure` (rebuild only when the index is missing, empty or the stored hash of the source documents, or the embedding backend, changed; fails when no document could be indexed) and `rebuild` now records that hash. `install.sh` runs `ensure` after the code, facts file and virtualenv are in place, on every run (so upgrades of existing installs get an index); a failure prints a `WARN` with `sudo vesselstackctl reindex` and does not abort. `vesselstackctl start` runs it before starting Boat Chat; `telemetry_indexer.py run` runs it first on every timer run (failures are recorded, never stop the telemetry refresh), so changed knowledge files refresh the index within five minutes.
- Added: `vesselstackctl reindex` (forced rebuild as the service user) and a `vesselstackctl doctor` memory-index check: FAIL with the one-line fix when the index has no chunks (read from the running service's `/health` readiness; if that does not answer, from the helper as the service user, because root must never open the SQLite file), WARN when it cannot be determined.
- Fixed: `vesselstackctl urls` was misleading. It printed SignalK and Home Assistant as `http://127.0.0.1:3000` / `:8123` (the client URLs) although those host-networked containers listen on all interfaces. It now reports the real bind of every service from `ss -ltn` (falling back to configuration, and saying so, when `ss` is missing or a published port is not visible to it, e.g. Docker without userland proxy), lists this machine's reachable addresses (`HOSTNAME.local` and each non-loopback, non-Docker/veth/bridge IPv4 address) as URLs for the services other devices can reach, and marks loopback-only services "this device only" with how to change that. MQTT is listed too.
- Fixed: a re-render of an installed system from `config/vesselstack.env` (`vesselstackctl update`, restore) reset `BOAT_CHAT_HOST` in `config/boat-chat.env` to `0.0.0.0`, silently undoing a loopback setting. The installed `vesselstack.env` has never carried that key, so the installer now keeps the installed value unless the input configuration really sets it.
- Tests: `tests/test_memory_index.py` (idempotent `ensure`, hash-driven refresh, empty index, missing documents, the readiness layer, the indexer survives a failing memory refresh); `tests/test-clean-install.sh` (index built on a fresh install, runs via `runuser -u USER -- env -i ...`, owned by a real unprivileged service user without root-owned side files, idempotent re-run, upgrade case, failure path with the WARN and a successful install); `tests/test-lifecycle.sh` (`reindex`, doctor FAIL/OK/WARN cases, `urls` with stubbed `ss`, `ip` and `hostname`: all-interface, loopback and address-specific listeners, host-networked services, ignored bridges, fallback to configuration).
- Added: **LAN access presets.** The terminal wizard asks "Who should be able to reach the dashboards?" (`local`, `dashboards` (default) or `all`) and `--set LAN_ACCESS=...` works unattended; the answer expands into `VESSELSTACK_WEB_BIND_ADDRESS`, `VESSELSTACK_DATA_BIND_ADDRESS` and `BOAT_CHAT_HOST` and is never stored. `CONTROL_PANEL_HOST` stays `127.0.0.1` in every preset. `all` warns that Prometheus has no login and recommends the firewall; an enabled firewall with an untrusted interface (default `wlan0`) is reported as blocking LAN access. Host-networked SignalK and Home Assistant cannot be restricted by these settings and the wizard and docs say so.
- Added: `vesselstackctl lan [local|dashboards|all] [--dry-run] [--yes] [--allow-firewall-conflict]`: shows the current preset (or `custom`), rewrites the keys atomically (same directory, owner and mode kept, symlinks refused, restored on failure), re-applies with `compose up -d` and a Boat Chat restart, refuses `all` without `--yes` and refuses to open the network when the firewall would block it, and warns about a Boat Chat Settings-page `BOAT_CHAT_HOST` override.
- Security: the SignalK data directory repair no longer runs a blind recursive `chown` as root. Empty directory: `chown -h` of the directory only. Populated `root:root` (the known Docker state): locked to 0700 during the change, refused if it contains symlinks, files with several hard links or special files, then chowned with a non-following same-filesystem walk and the original mode restored. Populated and owned by anyone else: no change, manual instructions printed.
- Docs and tests: README and `docs/INSTALLATION.md` section "Reaching VesselStack from other devices" (presets, `wlan0`/firewall caveat, laptop `curl` test); tests cover the preset mappings, that the Control Panel is never exposed, dry run, refusals, the firewall interplay and each repair branch (empty, populated root-owned, hard link, symlink, FIFO, foreign-owned).
- Rollback: `sudo vesselstackctl lan dashboards` restores the previous default; the repair change needs no rollback.

## 0.4.2 - 2026-10-26

- Added: headless-first installation. `scripts/get-vesselstack.sh` now asks its configuration questions **in the terminal**, so the whole install works over plain SSH (`ssh -t USER@PI`, paste the one-liner, answer the prompts) with no browser, no URL and no tunnel. The terminal wizard is `vesselstack-wizard.py --cli`. It reuses `DEFAULTS`, `validate()`, `render()` and `ALLOWED` (one source of truth with the browser wizard) and adds a prompt table with short plain-language help and defaults in `[brackets]`, grouped in sections: boat (name, type, units, timezone detected from `/etc/timezone` or `/etc/localtime`, optional and private MMSI, call sign, length and beam), Signal K, NMEA 2000 / CAN (`SOCKETCAN_ENABLE`, interface, bit rate, the home-lab `VESSELSTACK_CAN_CREATE_VCAN` option), AIS, Home Assistant (URL and optional hidden token), Boat Chat provider (default `local`) and Telegram, firewall, raw-data retention (`INFLUXDB_RAW_RETENTION`; Enter keeps the empty value: 30d on new installs, no change to existing buckets) and bind addresses; every other setting (service account, folders, ports, container and bucket names, generated secrets) sits behind "Advanced settings? [y/N]". Enter takes the default, `?` explains, `b` goes back, `-` clears an optional value; answers are validated immediately and re-asked on error (stricter checks only where `install.sh` enforces the same limits, such as the boat name characters); a review screen lists every choice (secrets and the MMSI and call sign are shown only as "set (hidden)") with save, edit a section and quit. System facts (architecture, memory, Docker and Compose, `can0`, interface names) inform defaults and hints but never enable hardware.
- Added: non-interactive installs. `--yes` (ask nothing, answer yes; settings from `--config`, then `--set`, else the defaults), `--defaults` (every question gets its own default; never upgrades an installed system or removes Docker conflicts), and the repeatable `--set KEY=VALUE` (checked for shape at once and fully by the wizard before `install.sh` runs; applied on top of the defaults, `--config` or a reused saved configuration, which is kept as `vesselstack.env.previous`; refused when an upgrade would keep the installed configuration; the value is never echoed). `--cli` / `--terminal` name the default mode explicitly. Without `--yes`, `--defaults` or a terminal the script now stops before changing anything and lists these options (over SSH without `-t` there is no terminal to read from). The Docker consent and the final confirmation work without a terminal under `--yes`.
- Changed: **the browser wizard is no longer the default.** It is opt-in with `--web-wizard` and otherwise unchanged (loopback only, `#token=` fragment, unprivileged user or temporary `vesselstack-wizard` account, `--wizard-port` which now requires `--web-wizard`). `--web-wizard` cannot be combined with `--config`, `--no-wizard`, `--set` or `--defaults`. Previously `--yes` without `--config` started the browser wizard; it now uses the defaults. The terminal wizard has no network surface, so it runs as root directly in a private root-only directory; its output goes through the same staging, lint, `vesselstack-wizard.py --validate` and root-only 0600 installation as the browser wizard's. A release older than 0.4.2 (no `--cli`) is refused for the terminal flow with advice (use `--web-wizard` or `--config`).
- Changed: headless output. The end of the installer prints plain-text service addresses (Grafana, Heimdall, Home Assistant, Boat Chat, from the configured bind addresses and ports and the host name or first IP), the command that shows the Boat Chat access token and the control panel SSH tunnel hint with the command for its token. Information only: no step requires opening anything; the "next steps" no longer say to open addresses. The plan no longer mentions a web page.
- Added: `vesselstack-wizard.py` options `--cli`, `--defaults` (`--non-interactive`), `--set KEY=VALUE`, `--base FILE` and `--input-fd N`; the env file is written by one helper (mode 0600 from the start, never through a symlink) for both wizards. Answers are read one byte at a time from the descriptor the installer hands over, so the installer's own later questions keep their input; secrets are typed with terminal echo disabled before the prompt is shown.
- Docs: README (quick start with a transcript, options, no-prompt installs), `docs/INSTALLATION.md`, `docs/DEPLOYMENT.md` (whose release number was still 0.4.0) and `docs/DEVELOPMENT.md` (real-Pi gate) describe the headless flow, `--yes`, `--defaults`, `--set`, `--config` and `--web-wizard`.
- Tests: `tests/test-get-vesselstack.sh` drives the terminal wizard through `VESSELSTACK_BOOTSTRAP_ANSWERS` (full default walk, edits, invalid input, `?`, `b`, review, quit, early end of input, edit a section), checks that secrets never reach the output or the calls log, `--yes`, `--defaults`, `--set` (valid; unknown key; invalid value; on `--config`; on a saved configuration; on an upgrade), the no-terminal message, option conflicts, `--web-wizard`, an old release without `--cli`, and that a tampered terminal-wizard output is refused by the staged validation. `tests/test_wizard.py` covers the prompt logic as functions driven by an input iterator, coverage of every setting, `--set` rules, timezone detection, the unbuffered reader and the wizard on a real pseudo-terminal (the typed secret is not echoed).
- Rollback: install the previous release (`get-vesselstack.sh` of 0.4.1 starts the browser wizard); nothing about an installed system's data or configuration format changed.

## 0.4.1 - 2026-10-25

- Changed: `VERSION`, `DEFAULT_VERSION` in `scripts/get-vesselstack.sh`, pinned URLs and examples, docs and test fixtures use the new numbers; `MIN_UPGRADE_FROM` in `scripts/migrate.sh` is now `0.0.1`. The release workflow already accepts `v0.4.1` (`v[0-9]+.[0-9]+.[0-9]+`, tag must equal `v$(cat VERSION)`).
- Tests: `tests/test-migrations.sh` covers every new-scheme version, the shim mapping (also refusing a 1.x target and an installed version above the mapped range) and `tests/test-get-vesselstack.sh` covers renumbered installs in the bootstrap.
- Fixed: `get-vesselstack.sh` could not install Docker on Raspberry Pi OS (Debian 12 bookworm), where the distribution only packages Compose v1. The Docker step is replaced by Docker's official apt-repository installation (https://docs.docker.com/engine/install/debian/): the script checks the platform (64-bit Raspberry Pi OS / Debian 12 or 13 on arm64 or amd64, or Ubuntu; judged by `dpkg --print-architecture`, not `uname -m`), asks, downloads Docker's key over HTTPS, requires exactly one key with fingerprint `9DC858229FC7DD38854AE2D88D81803C0EBFCD88` before writing anything, installs it as `/etc/apt/keyrings/docker.asc`, writes `/etc/apt/sources.list.d/docker.sources`, runs `apt-get update` and installs `docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin`, enables and starts the service and verifies `docker --version`, `docker compose version` (v2 or newer; the plugin is currently 5.x) and `docker info`. Docker with Compose v2 already present is left alone; Docker without the plugin gets only `docker-compose-plugin`.
- Changed: conflicting unofficial packages (`docker.io`, `docker-cli`, `docker-compose`, `docker-compose-v2`, `docker-doc`, `docker-buildx`, `podman-docker`, `containerd`, `runc`) are listed, together with dependent packages apt would remove with them (from `apt-get -s remove`), and removed with `apt-get remove` only after confirmation (`--yes` accepts); when a Docker daemon already holds containers or volumes, `--yes` is refused and an interactive confirmation is required. A leftover `docker.list` (the manual steps of 0.4.0) or another source for `download.docker.com` is renamed to `*.vesselstack-saved` after asking. No `docker` group change is made. Failures name the failing command and what was left behind. The previous `docker.io` / `docker-compose-v2` / `docker-compose` package-juggling is gone.
- Changed: 32-bit Raspberry Pi OS (armhf, also on a 64-bit kernel) is refused with a message to reflash 64-bit Raspberry Pi OS (Docker Engine v28 was the last release for armhf); preflight warns about a 32-bit userland. `--offline` still cannot install Docker.
- Docs: README, `docs/INSTALLATION.md` and the real-Pi gate in `docs/DEVELOPMENT.md` drop the "bookworm stops at the Docker step" notice and manual Docker steps, describe what the script now changes and how to undo it.
- Tests: `tests/test-get-vesselstack.sh` covers fresh bookworm arm64, trixie, amd64, Ubuntu and a derivative, fingerprint mismatch (also two keys in one file), key download and gpg failures, armhf and other unsupported systems, conflicting packages (declined, accepted, `--yes`, with containers or volumes), plugin-only installs, an already satisfied system, `apt-get update` and `install` failures, Compose older than v2, a leftover `docker.list`, dependents named in the removal question and offline mode, with stubs for apt-get, apt-cache, dpkg, gpg, curl and docker and isolated apt locations, independent of Docker on the host.

## 0.4.0 - 2026-10-24

- Added: one-command guided installation. `scripts/get-vesselstack.sh` is published with each GitHub release (`curl -fsSL https://github.com/jclima/VesselStack/releases/latest/download/get-vesselstack.sh | sudo bash`, pinned form `.../releases/download/v0.4.0/get-vesselstack.sh`, `VESSELSTACK_VERSION` or `--version`). It checks OS/arch/disk/memory/network, installs the Debian packages the installer needs (asks before installing Docker and Compose v2; picks `docker-compose-v2`, `docker-compose-plugin` or a 2.x `docker-compose`, and on Debian 12 points to Docker's repository because only Compose v1 is packaged), downloads `vesselstack-<version>.tar.gz` and its `.sha256`, verifies the checksum, refuses unsafe archives (absolute or `..` paths, links, devices, setuid, wrong top-level directory) and unpacks root-owned under `/opt/vesselstack-release/<version>`, runs the loopback wizard (prints the browser URL and the exact `ssh -L` command), shows a secret-free summary, asks for confirmation, runs `install.sh --dry-run`, `install.sh --start` and `vesselstackctl doctor`/`urls`, and lists what it changed. An existing installation is detected and offered `vesselstackctl update` instead of being overwritten. Options: `--yes`, `--no-wizard --config FILE`, `--offline --bundle DIR [--tarball FILE]`, `--sha256 HASH`, `--dir`, `--wizard-port`, `--help`. Wrapped in functions with a single `main "$@"` last line (a truncated download cannot half-run); never evaluates downloaded content and never runs anything from `/tmp`. Covered by `tests/test-get-vesselstack.sh` and a CI step.
- Fixed: `get-vesselstack.sh` upgrades through an already installed `vesselstackctl` of any version. It now runs `vesselstackctl update DIR` (directory first) with `VESSELSTACK_OFFLINE=true` and `VESSELSTACK_WHEELHOUSE` in the environment instead of `update --offline DIR`, which v0.2.0/v0.3.0 controllers read as the directory and refused. Docs use the same form. `tests/test-get-vesselstack.sh` uses a stub controller with the old first-argument-only behaviour.
- Changed: Docker packages never mix sources. With Docker's repository configured and Docker absent the bootstrap installs `docker-ce docker-ce-cli containerd.io docker-compose-plugin` (never `docker.io` beside `docker-compose-plugin`); README and INSTALLATION state up front that stock Raspberry Pi OS bookworm stops at the Docker step and give Docker's official apt-repository commands. Package selection is covered by tests.
- Security: a reused saved configuration is copied to the root-only staging directory and linted and validated like fresh input; downloads use `--proto-redir '=https'`; re-run hints print the full `curl ... | sudo bash -s --` form when the script was piped; `VESSELSTACK_BOOTSTRAP_DOCTOR_WAIT` must be numeric.
- Changed: release workflow least privilege and parity. `ci.yml` is callable and `release.yml` runs it first, then a read-only build job (no persisted credentials) and a separate publish job with `contents: write` that creates a draft with `--verify-tag --latest=false` (skipped if the release exists) and both sha256 values in the notes. Tags not on `main` are refused. Actions are pinned to commit SHAs. `build-package.sh` produces a reproducible tarball with GNU tar (sorted names, fixed owner and mtime; bsdtar keeps the old behaviour). `docs/DEVELOPMENT.md` makes the CI-built draft authoritative, adds the pre-release/`--latest` sequence and a manual real-Pi gate; README explains that the `latest` one-liner works only once a release is marked latest.
- Security: the bootstrap wizard no longer runs as root and no longer serves its token. It runs as `$SUDO_USER` (or, when there is none or it is root, a temporary dedicated system account `vesselstack-wizard`, created with `useradd --system --no-create-home --shell /usr/sbin/nologin` and removed on exit even after a failure; never the shared `nobody`) via `runuser` with a minimal environment, writing into a private 0700 directory owned by that user; the bootstrap copies the output once into a root-only staging directory, lints that copy and installs only it. The per-run token is delivered in the URL fragment (`http://127.0.0.1:PORT/#token=...`, never sent to the server); `wizard/app.js` reads and clears it and sends `X-Wizard-Token`; `GET /` and static files do not contain it. The wizard port is random by default (`--wizard-port` overrides). All other wizard protections (loopback, Host/Origin, token, content type) are unchanged.
- Security: the staged wizard output and the staged `--config FILE` are re-validated as root with the wizard's own rules before installation (new `vesselstack-wizard.py --validate FILE`: known keys only, allowed character set, enum/boolean/port/retention checks); any failure refuses the install. `VESSELSTACK_CAN_CREATE_VCAN` is now a known wizard setting (default `false`) so the shipped example env validates. Tests cover temp-account creation/removal (also on failure and for a stale account), unknown key, bad characters, enum and boolean violations for both inputs, and make the SUDO_USER cases deterministic (CI under sudo sets `SUDO_USER`).
- Security: `get-vesselstack.sh --config FILE` is opened once without following symlinks (regular file, at most 64 KiB), copied into the root-only staging directory, and only that copy is linted and installed (closes a check-then-use race on a user-controlled path). Tests cover symlink, FIFO, directory, missing, oversized and injection content.
- Added: wizard flags `--output FILE` and `--exit-after-save`; the wizard prints the port it actually bound, creates the env file mode 600 from the start (`O_EXCL|O_NOFOLLOW` temp file, never through a symlink) and, with `--exit-after-save`, stops after the first successful save. All security properties (loopback only, Host/Origin checks, per-run token) are unchanged.
- Added: `build-package.sh` also emits `generated/get-vesselstack.sh` (default version baked from `VERSION`) and `generated/get-vesselstack.sh.sha256`; new release checklist in `docs/DEVELOPMENT.md`; `.github/workflows/release.yml` (tag-triggered only, creates a draft release with the four files). Docs: README, `docs/INSTALLATION.md` and `docs/DEPLOYMENT.md` now lead with the one-line install; the manual flow is kept as the advanced path.
- Docs: added `docs/DEPLOYMENT.md`, an operator runbook for deploying 0.4.0 to a home-lab Pi 4B and an offline boat Pi 5 (signing, build, soak, rehearsals, offline carry, rollback, acceptance checklist, known gaps). Documentation only.
- Security: the data directory is no longer service-writable. `VESSELSTACK_DATA` is `root:<service group>` 0750 and only leaf mount roots (`influxdb` 1000, `grafana` 472, `boat-chat`/`signalk` service user) are owned by their writers, so the service user cannot swap a path component for a symlink between the installer's check and its `install -d`/`chown` (TOCTOU). The installer refuses symlinks at managed entries and non-root-owned managed intermediate directories (`homeassistant/...`), and migrates legacy runtime state through a root-only staging directory published with `rename(2)`. Upgrades take ownership of the data root on the first run (not recursive).
- Security: the legacy quarantine moved out of the data tree to `/var/lib/vesselstack/quarantine` (root 0700, lstat-verified not a symlink); quarantine directories from earlier 0.4.0 builds are relocated there.
- Security: root no longer executes `scripts/deploy-chat.py` from the unprivileged-owned checkout. `install.sh` installs `vesselstack-update` and the helper root-owned (0755) under `/usr/local/libexec/vesselstack`; as root the launcher runs only that copy and refuses an `update.env` or helper whose path chain is not root-owned and free of group/world write access (and an `update.env` inside `SOURCE_DIRECTORY`). The helper also refuses to run as root from an unprivileged-controlled location. The first copy requires running the installer once; non-root home-lab runs still use the checkout helper.
- Added: `vesselstackctl update --offline` (or `VESSELSTACK_OFFLINE=true`) passes offline mode to the release's preflight and install. New `tests/test-update-launcher.sh` and CI step.
- Security: `scripts/deploy-chat.py` no longer runs `git archive` or `git verify-*` inside the unprivileged-owned checkout. Root fetches the pinned remote (or imports the checkout's refs over file transport) into its own root-owned bare mirror (`UPDATE_MIRROR_DIR`, default `/var/lib/vesselstack/update-mirror`, mode 0700, fsck on fetch), verifies the signature there with the fixed git configuration (attributes file, hooks, fsmonitor disabled; system/global config and inherited `GIT_*` variables ignored) and exports the tree as raw blobs (`git ls-tree -r -z` + `git cat-file blob`), refusing symlinks, submodules, unsafe paths and modes other than 100644/100755. Tests still run on the exported tree and the HEAD/clean/tree re-check before apply is kept. New `vesselstack-update` setting `UPDATE_MIRROR_DIR`.
- Changed: `install.sh` is transactional. The Python environment is built first in a staging virtualenv; env files, units, code and `installed-version` are only rewritten after it succeeds, and the version marker is written last. A failed or offline run no longer leaves a half-applied install. The venv is now readable (not writable) by the service user.
- Security: offline and online Python installs are supply-chain checked. `install.sh` installs from the release's hash-pinned `boat-chat/requirements.lock` with `pip --only-binary=:all: --require-hashes` (no sdists, no `setup.py` as root; online and offline). `prepare-offline-bundle.sh` builds the wheelhouse from the lock (`pip download -r lock --require-hashes`) and records `lock_sha256` in `BUNDLE_INFO`. Before installing or loading, the bundle must match its manifest exactly (no unlisted files or symlinks), name this release and this release's lock hash, contain only wheels whose sha256 the lock lists, and, as root, be root-owned and not group/world-writable (wheelhouse and image tarballs). A missing lock is refused before anything changes. New `scripts/update-requirements-lock.sh` (Linux aarch64/x86_64, Python 3.11-3.13), `tests/test_requirements_lock.py`, and `tests/test-offline-install.sh` cases for tampered/extra wheels, sdists, missing lock, manifest mismatch and non-root-owned bundles. `scripts/deploy-chat.py` treats a changed lock as a dependency change.
- Added: offline installs. `install.sh --offline` / `VESSELSTACK_OFFLINE=true` uses `pip install --no-index --find-links $VESSELSTACK_WHEELHOUSE`, requires images to be loaded already (clear error listing missing images and the `docker load` hint) and starts with `docker compose up -d --pull never`. `scripts/prepare-offline-bundle.sh` builds (wheelhouse with configurable platform/Python, `docker save` of every Compose and Mosquitto image, `BUNDLE_INFO`, `MANIFEST.sha256`), verifies (`--verify`) and loads (`--load`) the bundle.
- Changed: the migration-path check runs in preflight (`install.sh --dry-run` reports it) before any file is overwritten. `scripts/migrate.sh` is data-driven: any upgrade from 0.1.0 or newer is accepted, optional `scripts/migrations/<version>.sh` steps run in version order, and the marker is only written on success. Downgrades are refused with an explicit "not supported" message (restore a backup instead).
- Changed: `build-package.sh` packages `git archive HEAD` only (untracked/ignored files such as `.venv` or `boat-chat/boat_facts.json` cannot leak), embeds `COMMIT` and `BUILD_INFO`, prints the sha256 and commit, warns about uncommitted tracked edits (`VESSELSTACK_BUILD_REQUIRE_CLEAN=true` fails) and refuses to run outside a git checkout. Covered by `tests/test-build-package.sh`.
- Fixed: SocketCAN on virtual CAN. `vcan*` interfaces get `ip link set <if> up` only (no `type can`, bitrate or restart-ms), and with `VESSELSTACK_CAN_CREATE_VCAN=true` the unit loads the `vcan` module and creates the interface. Home-lab `canplayer` replay flow documented. Physical `can*` behaviour is unchanged. Covered by `tests/test-socketcan.sh`.

- Security: the control panel no longer follows symlinks or predictable temp names when clearing Settings overrides in the service-writable state directory (`O_NOFOLLOW`, `mkstemp`, fd-based chmod/chown); the installer refuses symlinked managed entries under the data directory before root creates, chowns or writes there.
- Security: `vesselstackctl restore` stages and verifies the archive, rejects setuid/setgid/sticky members, swaps trees by rename and keeps `*.pre-restore-STAMP` copies instead of extracting over the live tree, then runs the restored bundled installer. Backups also include unit files, `vesselstackctl`, `vesselstack-firewall` and `update.env`, refuse unmounted `/media` and `/mnt` destinations (`--allow-unmounted`), and warn on same-filesystem destinations.
- Security: firewall rules load atomically (`iptables-restore --noflush`), the service waits for/creates `DOCKER-USER`, a missing interface no longer skips the policy, `vesselstack-firewall print` renders rules, and opt-in `VESSELSTACK_FIREWALL_STRICT` with `VESSELSTACK_FIREWALL_ALLOW_TCP/UDP` blocks everything else on the untrusted interface.
- Security: the setup wizard requires `application/json`, a loopback `Host`/`Origin` and a per-run `X-Wizard-Token` (CSRF and DNS-rebinding defence).
- Fixed: Boat Chat settings reject newline/CR/NUL values; README SQLite paths corrected; `vesselstackctl urls` shows effective bind addresses; CI no longer runs the control-panel and wizard suites twice.

- Security: install.sh quarantines legacy Boat Chat state it cannot migrate into a root-only `boat-chat-legacy-<timestamp>` directory instead of leaving it in the code tree (never deletes data).
- Security: `scripts/deploy-chat.py` verifies signatures with a fixed git config (hooks off, no repo-local overrides, system/global config ignored) against a root-controlled `VERIFY_GNUPGHOME` / `VERIFY_ALLOWED_SIGNERS`; checker, tests and deployed bytes come from the verified commit object exported to a private tree, with HEAD/clean-tree/tree re-checks after tests and before apply.
- Fixed: every generated secret (InfluxDB, Grafana, MQTT, tokens) is preserved from the installed config when the input says GENERATE; Mosquitto credentials are updated in place only when changed instead of `-c` resetting the file; init-only secrets are read-only in the control panel.
- Fixed: InfluxDB bootstrap waits (bounded) for `/health`, treats `bucket list` errors as errors (retry, then fail) instead of creating buckets, passes the token via `INFLUX_TOKEN` not argv, and the downsample task averages numeric fields only (existing task updated).
- Added: `INFLUXDB_RAW_RETENTION` (default 30d on new installs; existing buckets only change when set explicitly) and a `vesselstackctl doctor` data-disk usage warning above 80%.
- Changed: scoped read-only Influx token deferred (see README).

- Security: update helper verifies source signatures, pins origin and runs tests/checker as the checkout owner instead of root; home-lab opt-in `ALLOW_UNSIGNED_SOURCE`.
- Security: control-panel release apply validates ownership/permissions/symlinks over the whole release tree.
- Security: application code, virtualenv and facts are root-owned; runtime state moves to `$VESSELSTACK_DATA/boat-chat` (`BOAT_CHAT_STATE_DIR`); chat/Telegram/indexer units gain `ProtectSystem=strict`, `ProtectHome=true` and `ReadWritePaths`; CLI binary paths are no longer web-settable.

- Security: Boat Chat fails closed without `BOAT_CHAT_ACCESS_TOKEN` (installer now generates and preserves it; `BOAT_CHAT_ALLOW_OPEN=true` is the explicit opt-out; `BOAT_CHAT_REQUIRE_ACCESS_TOKEN` retired); settings writes no longer trust private-LAN addresses; `TELEGRAM_ALLOWED_CHAT_IDS` is a secret setting.
- Security: Compose publishes InfluxDB, Prometheus and MQTT on `127.0.0.1` by default (`VESSELSTACK_DATA_BIND_ADDRESS`); Grafana/Heimdall bind is configurable (`VESSELSTACK_WEB_BIND_ADDRESS`, default unchanged).
- Changed: one `BOAT_CHAT_ENV` settings-override file shared by Boat Chat and Telegram, with documented precedence over `config/boat-chat.env`; control-panel saves clear stale overrides.
- Add a configured one-command application update/preview/rollback launcher.
- Restart an active Telegram worker when its code changes and retain the restart plan for rollback.

### Added

- Trustworthy owner overview, observation timestamps and connection recovery.
- Per-answer evidence, safe text rendering, conversation restoration and Telegram follow-ups.
- Speed-band fuel/RPM report with matched sample support and configurable history bucket.
- Public-tree privacy checks, ignored runtime facts and a separate-checkout development runbook.
- Optional application-only deployment preview, backup, readiness verification and guarded rollback.

### Fixed

- Match fuel, RPM and SOG minutes; reject invalid inputs, disclose coverage and bypass old cached calculations.
- Enforce both-engine filtering without an RPM band and preserve integration settings during provider-settings saves.
- Honor lifecycle readiness flags while retaining configured service URLs, schemas, timezone and default access protection.
- Keep computed evidence for complex explanations and distinguish missing/stale status from normal state.

## 0.3.0 - 2026-08-28

### Added

- Added deterministic query planning for exact time windows, signal selection,
  extrema, event counts, and port/starboard RPM-band comparisons.
- Added durable per-client chat sessions, request audit metadata, answer
  feedback, and a local maintenance-task tracker in the existing private Boat
  Chat SQLite database.
- Added authenticated status and insights surfaces with vessel cards, relative
  AIS bearing, overdue maintenance, recent-trip context, chart-ready evidence,
  follow-up actions, and selectable concise/explain/diagnose/checklist modes.
- Added optional OpenAI Responses web search and regression coverage for the
  query planner, session store, and HTTP API flow.

### Improved

- Redesigned Boat Chat for responsive dashboard use with navigation tabs,
  proactive browser alerts, trip-report export, richer evidence display, and
  session-aware Telegram follow-ups.
- Added per-client request throttling and a two-request concurrency bound.
- Made Boat Chat time-window planning honor the configured vessel timezone.

## 0.2.0 - 2026-08-25

### Added

- Added a loopback-only, dependency-free first-run wizard that inventories the
  host and writes a complete mode-600 installer configuration.
- Added an end-to-end Raspberry Pi 5 installation and commissioning runbook,
  illustrated wizard walkthrough, and marine power/NMEA 2000 bill of materials.

### Safety

- Documented galvanic isolation, single-source Pi power, GPIO HAT stacking,
  backbone termination, powered-down connection, and CAN error-counter checks.

## 0.1.0 - 2026-08-25

### Added

- Added a loopback-first, token-authenticated Control Panel for component
  status and lifecycle, redacted configuration, installer preflight/apply,
  history provisioning, backups, and reviewed release updates.
- Added a bundled installer snapshot so panel operations do not depend on a
  persistent Git checkout.

### Security

- Control Panel commands use fixed argument allowlists and serialized
  operations; arbitrary shell execution is not exposed.
- Secret settings are write-only through the API, configuration writes are
  atomic and mode 600, and privileged installation paths remain read-only in
  the browser UI.

### Improved

- Added intuitive `doctor`, `urls`, `version`, and scoped `logs` commands.
- Made status checks honor configured service URLs and ports and report a
  concise component summary.
- Made every Docker-published port configurable and isolated service tests from
  existing VesselStack installations.
- Hardened backup verification against traversal, escaping links, device nodes,
  and FIFOs before restore.
- Made Control Panel tokens tab-scoped with an explicit Lock action, added
  rollback copies and all published-port settings to its configuration UI, and
  restricted web-triggered updates to root-controlled staged releases.
- Added packaged, hardened Telegram and telemetry-indexer units with explicit
  enable settings and complete lifecycle/status/log handling.
- Made Control Panel component state/actions honor the optional-worker toggles
  and corrected installed Boat Chat service guidance.
- Added installer preflight validation for Boat Chat/Control Panel listeners
  and duplicate host ports across enabled services.
- Limited the Boat Chat settings credential to browser session storage so it is
  cleared when the tab closes.
- Bounded Boat Chat request bodies, returned client errors for malformed JSON,
  and added no-store/nosniff/CSP response headers without breaking dashboard embedding.
- Rejected nested or symlink-aliased backup destinations that could make an
  archive recursively include itself.
- Replaced the aggregate container status with per-service state for every
  required and enabled Compose component.
- Made `vesselstackctl start` perform all first-start prerequisites, including
  hardware/firewall setup, MQTT credentials, and InfluxDB history provisioning.
- Updated CI checkout to the Node.js 24-based v6 action and its safer external
  credential storage.
- Made uninstall validate purge confirmation and safe paths before any mutation,
  reject surplus lifecycle arguments, and added preserve-data regression coverage.
- Added explicit migration edges from the legacy pre-release 0.1 layout and both former 1.0 patch releases (now 0.0.1 and 0.0.2) to
  the 0.1.0 (formerly 1.1.0) configuration schema.
- Added bounded retries to external registry manifest checks so transient resets
  do not mask actual Linux ARM64 compatibility results.

## 0.0.2 - 2026-08-21

### Privacy

- Replaced reference-vessel names, identifiers, network addresses, paths,
  hardware facts, engine details, AIS examples, and local entity prefixes with
  neutral placeholders.
- Added distribution checks and publishing guidance to reduce the chance of
  committing vessel identity, credentials, or private key material.

## 0.0.1 - 2026-08-21

### Added

- Reproducible Raspberry Pi OS and Debian-family installer with generated
  credentials, pinned multi-architecture images, and systemd confinement.
- Existing, Docker, and native SignalK modes.
- Opt-in, hardware-probed SocketCAN and AIS-catcher modules.
- Configurable InfluxDB schema with idempotent bucket and downsample-task
  provisioning.
- Grafana datasource and system-health dashboard provisioning.
- Generic Home Assistant battery, bilge/high-water, and shore-power alert
  blueprints plus a Lovelace starter view.
- `vesselstackctl` status, start, stop, restart, backup, verified restore,
  guarded update, and uninstall workflows.
- Optional untrusted-interface firewall and explicit legacy-0.1-to-0.0.1 configuration
  migration.
- Clean-install, migration, recovery, ARM64 manifest, application, packaging,
  and disposable service-integration test gates.

### Safety

- Hardware and firewall modules remain disabled by default.
- Safety automations require explicit entity, threshold, duration, and action
  selection.
- VesselStack remains advisory software and is not certified navigation,
  collision-avoidance, alarm, engine-control, or life-safety equipment.
- Security: the Home Assistant `http:` block editing (`ha_http_*`, `vesselstackctl ha-http sync|status`, `lan`, installer) no longer touches `configuration.yaml` by path. The Home Assistant container runs as root and can write that directory, so a symlink swapped in between steps could make root overwrite (`cp`/`rm -f` on restore) or read (`cat` on sync) an arbitrary host file. All access now goes through an inline `python3 -I` helper that opens the directory with `O_NOFOLLOW`, rejects symlinked or group/world-writable directories, opens the file with `O_NOFOLLOW` and requires a single-link regular file, and writes via a random temporary file in the same directory fd plus `rename(2)`. The backup moved out of the container-writable tree to root-only `/var/lib/vesselstack/ha-http-backup` (0700); restore uses the same helper (a file that did not exist is unlinked by name relative to the directory fd) and is refused, with the backup kept, if the file or directory was swapped. Symlinks, hard links, non-regular files and damaged markers change nothing and print the manual instructions. Tests cover each case. Rollback: reinstall 0.4.3.
