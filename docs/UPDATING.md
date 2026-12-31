# Updating and offline install

Purpose: update a running VesselStack with a reviewed release, roll back, and install on a boat with no internet using an offline bundle. Back up first: see [Backups](REFERENCE.md#backups).

[Back to README](../README.md) · [Documentation index](README.md)

Back up first (see [Backups](REFERENCE.md#backups)); updating and rolling back are summarised
in the technical reference under [Updating](REFERENCE.md#updating). If you are on 0.6.x or older, read
[Upgrading from 0.6.x or older](#upgrading-from-06x-or-older) first.

## From the Control Panel

Open the **Updates** tab and press **Check for updates**. This is the only thing that
contacts `github.com`; nothing about your boat is sent. A newer release is listed with a
link to its notes and a **Back up & install** button. Releases that GitHub publishes as
pre-releases appear only after you turn on **Include early test releases** (0.5.x panels
call the same switch "Include lab prereleases"). **Back up & install** downloads the
archive, checks its size and SHA-256 checksum, runs the installer's `--dry-run` check,
takes a backup with `--require-mounted` (so the update stops if the external backup drive
under `/media` or `/mnt` is not mounted, unless you choose in the dialog to mount it, back up to the
system disk once or install without a backup), installs, restarts the Control Panel and waits
for it to report the new version. The page reconnects by itself. See
[Control Panel](CONTROL_PANEL.md#updates).

New in 0.22.0: with approved changes on, **Back up & install**, update from a folder
and **Update version…** wait until every heater is confirmed off. If one is not, nothing is updated
and the panel names the switches. You can continue after you tick that you checked it. See
[Changes](CONTROL_PANEL.md#changes). The command line only warns. A 0.21.1 panel does not have this
hold, including for its update to 0.22.0.

**If you are updating from 0.21.1 or earlier, check that every heater is off before you update.**

If the Control Panel is unavailable, use the [pinned installer](#from-the-pinned-installer).

## Rollback

Downgrades are refused. Rolling back a completed or half-finished upgrade is a restore of
the pre-update backup that `vesselstackctl update` takes automatically. Records added after
that backup are not in the restored version. They stay in the `*.pre-restore-STAMP` folders
and are not merged back.

Keep a copy of that backup, with its `.sha256`, in a folder you never back up to:
later backups made on this computer [delete its older copies](REFERENCE.md#backup-retention). If you back up
again before restoring an older copy, use `sudo vesselstackctl backup --no-prune`.

```bash
sudo vesselstackctl verify-backup /path/to/vesselstack-TIMESTAMP.tar.gz
sudo vesselstackctl restore /path/to/vesselstack-TIMESTAMP.tar.gz --yes
```

After a rollback:

- **Uptime Kuma and Dockge** are not started again. Their containers are removed
  before the data is replaced. Check the restored data, then enable each one again
  in **Apps**. See [Optional applications](APPS.md).
- **Sign-in mode, passwords and signed-in devices** are those of the backup. The restore warns
  when it will or may change the sign-in mode. Check with `sudo vesselstackctl access status`.
- **Signal K access** may need approving again.
- **The reading index** needs a few minutes. Until then `doctor` may report it as
  old.

## Choose a release

The Control Panel offers the current stable release by default. Pre-releases are for a test Pi; choose **Include early test releases** only there. See the [main README](../README.md) for the current release links and the [changelog](../CHANGELOG.md) for release history and version-specific upgrade warnings.

Before updating an older installation, read [upgrade notes by release](#upgrade-notes-by-release) and, for 0.6.x or earlier, [the recovery steps below](#upgrading-from-06x-or-older). Keep a verified pre-update backup: downgrades are refused. After updating, run `sudo vesselstackctl doctor`, check the Control Panel and Boat Chat, and compare your connected readings with your instruments. See the [0.22.1 checks](#upgrading-to-0221), the [0.22.0 checks](#upgrading-to-0220), the [0.21.1 checks](#upgrading-to-0211), the [0.21.0 checks](#upgrading-to-0210), the [0.20.0 checks](#upgrading-to-0200), the [0.19.1 checks](#upgrading-to-0191), the [0.19.0 checks](#upgrading-to-0190), the [0.18.0 checks](#upgrading-to-0180), the [0.17.0 checks](#upgrading-to-0170), the [0.16.0 checks](#upgrading-to-0160), the [0.15.0 checks](#upgrading-to-0150) or the [0.14.2 checks](#upgrading-to-0142).

## From the pinned installer

The example below pins the 0.22.1 release. To pin another version, replace `v0.22.1` in the download URL with its published tag. Use pre-releases only on a test Pi.

Download and run the pinned release installer over `ssh -t`.
It finds the installed system and offers `vesselstackctl update RELEASE_DIR`,
which runs preflight, makes a verified backup and then installs and starts the
release:

```bash
curl -fsSL https://github.com/jclima/VesselStack/releases/download/v0.22.1/get-vesselstack.sh | sudo bash
```

Running it again for the version that is already installed reports "nothing to do". If the
previous run did not finish (for example the network dropped while images were downloading),
the same command continues it with the saved settings instead: the questions are not asked
again and no new backup is made. After a failed update the message names the backup to restore
(`sudo vesselstackctl restore FILE --yes`).

The command itself needs the unpacked release directory, so plain `vesselstackctl update`
with no argument fails. To run it by hand once a release is unpacked (the installer unpacks to
`/opt/vesselstack-release/VERSION`):

```bash
sudo vesselstackctl update /opt/vesselstack-release/0.22.1
```

If the installer fails part-way, `vesselstackctl update` stops with three lines: that the update
to the new version did not finish and your data is kept, the command to try again (for example
once the network is back), and the exact `sudo vesselstackctl restore ARCHIVE --yes` command for
the backup it just made. If no backup was made (a skipped backup), it says to restore the newest
`vesselstack-*.tar.gz` in your backup folder instead.

From a terminal (`ssh -t`) the installer now offers to fix an unsupported `BOAT_UNITS` value or
a setting that cannot be written safely at a prompt instead of stopping (choose, or `c` to
cancel with nothing changed). A root-only copy of the previous settings file is kept as
`vesselstack.env.before-fix-TIMESTAMP` next to it; delete these copies once the update works. Runs
without a terminal (the Control Panel, `--yes`, `VESSELSTACK_NONINTERACTIVE=true`) still stop
before changing anything and print the exact fix. Details: [Upgrading from 0.6.x or older](#upgrading-from-06x-or-older).

Updating to 0.6.3 from an older version can end with a shell error after the install has
completed. See [The 0.6.3 shell error](#updating-to-063-can-end-with-a-shell-error-known-issue).

## When the backup drive is not mounted

The pinned installer and (from an installed 0.6.1) `vesselstackctl update` and
`vesselstackctl backup` ask, before anything is stopped, whether to mount the drive from
`/etc/fstab`, pick a connected USB drive (ext4 recommended, exFAT allowed, vfat refused), check
again, or back up to the system disk once. Cancelling in the pinned installer prints
`Cancelled. The update was not started; your installed VesselStack was not changed.` (the packages
and the release folder may already be in place). A drive mounted from the menu must have a
root-owned top folder that others cannot write to, with no symbolic link or foreign-owned
folder on the way to the backup folder; otherwise the backup is refused. Without a terminal, with `--yes`, or in the Control
Panel they stop and print a `To fix:` line instead. A direct `sudo vesselstackctl update RELEASE_DIR` from
an installed 0.6.0 or earlier controller has no menu: use the pinned installer, mount the drive
first, or run `sudo env VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update RELEASE_DIR`.
See [Backups](REFERENCE.md#backups).

From 0.6.2 the Control Panel's **Back up & install** and **update from folder** show a dialog for an
unmounted backup drive (mount from `/etc/fstab`, mount a listed USB drive, back up to the system disk
once, use a different folder, or install without a backup). This cannot help the upgrade that delivers it: the Control Panel worker uses the controller and panel that are already installed, so for the upgrade to 0.6.2 itself mount the drive by hand or run the update from a terminal. Setting
`VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false` (in `vesselstack.env` or the environment) turns off the system-disk and no-backup choices; the choice is never saved. In the terminal
menu, "back up to the system disk this once" also now writes to `/var/backups/vesselstack`, leaving the
unmounted mount folder empty.

## Upgrade notes by release

### Unreleased

[Connected AI apps](BOAT_CHAT.md#connect-your-own-ai-app) are off after the
update. If you turn them on, run `sudo vesselstackctl agent-mcp disable` and then
`sudo vesselstackctl agent client revoke --all` before you go back to an older
release. An older release does not know these keys: changing the passphrase or
uninstalling there would not remove them, and they would work again after a later
upgrade until they expire.

### Upgrading to 0.22.1

0.22.1 fixes what Boat Chat could send to an online AI service. Read the
[release notes](../CHANGELOG.md#0221---2026-12-31), which say what 0.22.0 and
earlier could send. It changes no setting. Upgrades are from 0.22.0 or 0.21.1.
**From 0.21.1 or earlier, also read [Upgrading to 0.22.0](#upgrading-to-0220):
its heater, backup and sign-in warnings apply to you.**

The document index rebuilds itself once. Verify with `sudo vesselstackctl doctor`
and ask Boat Chat about a document you know. `sudo vesselstackctl reindex` builds
the index again if a search finds nothing. Excerpts, earlier turns or readings can
now show as withheld, and document results can come in a different order. See the
[limits](../CHANGELOG.md#limits) for the everyday marks that can cause this. Data
an earlier release already sent cannot be recalled.

To roll back, [restore the pre-update backup](#rollback). **The older release
sends the hidden details again.**

No install on a physical Raspberry Pi, offline upgrade or lifecycle check on a
real boat computer has been done for this release.

### Upgrading to 0.22.0

> **Backup warning: older backups are permanently deleted.** 0.22.0 keeps the
> newest 2 of each kind (scheduled, manual, before-update) made by this computer.
> Manual and pre-update copies from 0.21.1 and earlier share one name and count as
> manual. The first manual backup after upgrading deletes all but itself and the
> newest older copy this computer made in that folder, old pre-update copies
> included. Copies with no record on this computer (made by releases before 0.16.0,
> on another computer or before a reinstall) are not deleted; remove them by hand. To keep them, first copy each
> archive and its `.sha256` to a folder you never back up to, or raise **Backups to
> keep of each kind** (`VESSELSTACK_BACKUP_KEEP`, saved under **Backups**) before
> backing up. The upgrade itself is backed up by 0.21.1 and deletes nothing; that
> copy counts as manual and is usually deleted by your second manual backup, so
> copy it elsewhere if you may roll back. See [Backup
> retention](REFERENCE.md#backup-retention).

Upgrades are from 0.21.1. The changes made for 0.21.2 are included below.

> **Heater warning:** after this update, every existing heater automation gets
> no permit until you allow its heater in the Control Panel, under **Connect
> your AI**, **Changes**, **Allowed heaters**. No heater is allowed by default.
> While its write service can reach Home Assistant, VesselStack tries to switch
> such a heater off. Check every heater that has one. **Do not rely on
> VesselStack for frost protection.** A switch whose name now counts as fuel
> (petroleum, ethanol, wood, coal, pellet and others) cannot be allowed.
> `AGENT_WRITE_LIMITED_LOADS` no longer has any effect. See [Allowed
> heaters](BOAT_CHAT.md#allowed-heaters).

> **Network warning:** 0.22.0 makes **easy** sign-in the default, including on existing boats.
> The Control Panel listens over unencrypted HTTP on every network the boat computer
> joins, including marina Wi-Fi and a Tailscale tailnet. Secure app access stays strict.
> Before using an untrusted network, run `sudo vesselstackctl access strict` and
> `sudo vesselstackctl panel-access local`.

This applies only to a boat with no recorded sign-in mode. A boat with an explicit
mode keeps it, and a Control Panel with an explicit non-loopback address keeps
that address. A loopback-only address follows the easy-mode migration described
below.

The upgrade step
is `scripts/migrations/0.22.0.sh`; it must ship in release 0.22.0 or later.

#### Before you update

- Run `sudo vesselstackctl backup`, then
  `sudo vesselstackctl verify-backup ARCHIVE`. Keep the archive for rollback.
- **From 0.21.1 or earlier, check that every heater is off.** Check any switch
  that a temperature rule drives too. The running panel has no heater hold, and
  the command line only warns. Do not rely on this release as certified
  navigation, collision-avoidance, engine-control, alarm or life-safety equipment.

#### Stay strict when you update

A boat with no recorded sign-in mode (0.21.1 or earlier) becomes easy. To keep
strict sign-in, add this line to `/opt/vesselstack/config/vesselstack.env` with
`sudoedit`, immediately before you update:

```bash
VESSELSTACK_ACCESS_MODE="strict"
```

Then update. In between, do not apply settings or rerun the installed release's
installer: it rewrites the file without the line. A 0.21.1 component update keeps
it. Afterwards `sudo vesselstackctl access status` must say `strict`. **After any
restore to 0.21.1, add the line again before the next update:** the restore runs
the 0.21.1 installer, which rewrites the settings without it. This was checked
against the new installer's sign-in step with a fictional settings file, not on an
installed system.

#### What changes

- **Operational impact.** A boat with no recorded mode becomes easy. A Control Panel that
  answered only on the boat computer now answers over unencrypted HTTP on every network
  the boat computer joins, including marina Wi-Fi and a Tailscale tailnet. A signed-in
  device connecting directly over the tailnet can use backups, AI keys and approvals. A specific non-loopback address is kept. Existing passphrases and signed-in devices are kept,
  and the Control Panel passphrase also opens Boat Chat. Boats with Secure app access
  stay strict. The installer tries to add `avahi-daemon`, except offline.
- **Older backups.** A backup of 0.21.1 or earlier records no sign-in mode, unless you had
  added the opt-out line above. Restoring it brings back the older release, possibly with the
  Control Panel on this computer only; a later update switches it to easy and opens it on the
  boat network. For a backup that records no mode, the Control Panel says so before you
  confirm, and `vesselstackctl restore` prints a warning before it changes anything. Both also
  warn when a backup uses the other sign-in mode or its mode cannot be read. A backup that
  records `strict` on a strict boat gives no warning, so remember to add the line again after
  restoring 0.21.1.
- **To stay private,** after updating run `sudo vesselstackctl access strict`, then
  `sudo vesselstackctl panel-access local`.
- If strict sign-out is interrupted, `sudo vesselstackctl access status` reports
  the pending recovery. Retry `sudo vesselstackctl access strict`; the marker is
  cleared only after both services have been signed out. If the installer itself
  failed, rerun the same installer command. A boat still recorded easy signs every
  device out before the marker is cleared. Do not delete the marker by hand.
- **If a sign-in file is damaged,** retrying cannot finish. The installer,
  `access easy` and `access strict` name the file. Delete that file (this removes
  its passphrase and signed-in devices). Then, on a boat on strict sign-in, run
  `sudo vesselstackctl access strict`; on an easy boat, run
  `sudo vesselstackctl access easy`. `access easy` on a strict boat turns
  easy sign-in on and opens the Control Panel to the boat network.
- **Verify.** Run `sudo vesselstackctl access status` and sign in from a phone. See
  [Daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes).
- **Inline Home Assistant Boat Chat.** The optional panel is not installed or
  refreshed by the updater. Follow the [manual component install, verification
  and rollback guide](BOAT_CHAT.md#inline-home-assistant-boat-chat). It requires
  `BOAT_CHAT_ACCESS_TOKEN` behind its proxy and must use HTTPS or loopback in
  strict mode. In easy mode it accepts the boat code or
  crew passphrase once, keeps only a browser device token and uses unencrypted
  HTTP. Sign out revokes that token. Do not expose port `8765` on the boat LAN
  or internet.
- **Temperature rules.** More sensor names and the spelling `celcius` count as
  temperature. With approved changes on, a rule on a newly recognised sensor
  that was not filed as a heater is removed. VesselStack turns its switch off
  and deletes the rule only after the switch reads off. If you edited the
  automation in Home Assistant, it stays: VesselStack tries to switch its switch
  off while its write service can reach Home Assistant, and asks you to delete
  it. To keep the rule, wait until its removal finishes, allow the switch under
  [Allowed heaters](BOAT_CHAT.md#allowed-heaters), then propose it again as a
  heater.
- **Held actions.** With approved changes on, these Control Panel actions wait
  until every heater is confirmed off: Home Assistant **Stop** and **Restart**
  (also from **Containers**), **Stop all**, **Restart all** and every update
  (**Back up & install**, update from a folder and **Update version…**). If a
  heater is not confirmed off, or that cannot be told, the action does not run
  and the panel names the switches. Check the heater or switch it off at the
  breaker. Then choose **Continue** and tick **I have checked this heater, or
  switched it off at the breaker.** The tick counts for that one request.
- **Not held.** **Back up now**, scheduled backups, **Apply saved settings**,
  **Reinstall & start**, **Start**, **Start all**, **Restore**, adding or
  removing a component, turning secure app access on and terminal commands do
  not wait. See [Stop, backup, restore, update and
  uninstall](BOAT_CHAT.md#stop-backup-restore-update-and-uninstall).
- **Security.** `vesselstackctl agent-write`, restore, rollback and the
  installer now read and change the live proposal store as the account that
  owns its folder, and do not follow a link there. A restore or rollback still
  copies and renames the store as root. 0.21.1 is affected through
  `agent-write forget`. Using the problem needs prior control of the write
  service's own account.
- **Restore.** If `/var/lib/vesselstack-agent-write` is its own mount or bind
  mount, restore says so and changes nothing. Keep that folder on the
  `/var/lib` filesystem.
- **Heater safety and security, verify.** Run `sudo vesselstackctl doctor` and
  `sudo vesselstackctl agent-write status`. `doctor` only checks that the write
  service runs. No heater is allowed by default. Before you allow a real heater,
  follow the [owner checklist](../VALIDATION.md#approved-changes-owner-checklist)
  in order, with a lamp. Steps 8, 18 to 21 and 22 to 28 cover the new behaviour.
- **Rollback.** The installer refuses downgrades. Restore the verified
  pre-update backup with the [rollback guide](#rollback). The restore can bring
  back a misfiled rule that was removed after the update, with changes turned
  off, so nothing from VesselStack watches it. If it switches a heater, cut the
  power at the breaker before you restore, then delete that automation in Home
  Assistant. The older release has the proposal-store security problem again. It
  uses `AGENT_WRITE_LIMITED_LOADS` again and ignores the list of allowed heaters,
  which is kept for a later update.

A real Raspberry Pi, installed Home Assistant, heater, phone and boat acceptance
remain pending. Rebuild and checksum offline bundles for this version.

### Upgrading to 0.21.1

0.21.1 adds optional AI services, read-only boat lookups, approved Home
Assistant changes, container inventory, service conflict guidance,
and owner-data maintenance extensions. Keep every opt-in off until you have
read the linked safety checklist and verified the service on fictional data.

- **Before.** Run `sudo vesselstackctl backup`, then verify the archive with
  `sudo vesselstackctl verify-backup ARCHIVE`. Keep the archive available for
  rollback. Do not rely on this release as certified navigation,
  collision-avoidance, engine-control, alarm or life-safety equipment.
- **AI providers.** `claude_cli` no longer accepts a claude.ai or Console
  subscription login. Set an API key or cloud setup, or choose another
  provider. Codex answers questions only. It cannot write. Boat lookups and
  approved changes are off by default. Hosted lookups send only the readings
  and context allowed by the privacy filter. Verify **Sources and reading
  times** after an opt-in question.
- **Approved changes.** Heater approvals remain off. (From 0.22.0 the setting
  below has no effect; see [Allowed heaters](BOAT_CHAT.md#allowed-heaters).) Read the [owner
  checklist](../VALIDATION.md#approved-changes-owner-checklist) before setting
  `AGENT_WRITE_LIMITED_LOADS=on`. Run
  `sudo vesselstackctl agent-write status` and verify the service on a test
  Home Assistant. A real heater, Home Assistant and Pi have not been tested.
- **Owner data.** The upgrade adds engine-hour meter storage and repeating
  maintenance fields to an existing owner database. It preserves tasks,
  readings, imports, backups and restores. Run
  `sudo vesselstackctl owner-data status` and confirm the existing tasks in
  **Trips & jobs**. The upgrade does not merge records from a backup.
- **Service conflicts.** Use **Review settings** or **Review Apps** to
  inspect the affected service. Review alone leaves the service running.
  Save your choices and retry the update. The 0.15.0 candidate replacement
  command is only for the pinned 0.15.0 build.
- **Rollback.** If the update fails, use the verified pre-update archive with
  the [rollback guide](#rollback). Restoring returns owner data and settings to
  that backup. It does not merge newer records back into the restored database.

Physical Raspberry Pi, phone, Home Assistant, instrument, heater and boat
acceptance remain pending. Rebuild and checksum offline bundles for this
version.

### Upgrading to 0.21.0

0.21.0 changes the Control Panel, setup flow, Boat Chat launch and pinned-data
projection. There is no settings migration or new required service for an
installation already on 0.20.0. If you are on an older release, follow each
intervening upgrade note first. Verify the intended setup outcome, then compare
each pinned reading's source, unit and observation time with the instrument. A
stale, disconnected or failed source is not live data.

Run `node tests/test_owner_setup_integrations.cjs` in the source checkout for
the fictional owner flow. Physical Raspberry Pi, phone, Home Assistant,
instrument and boat rehearsals remain pending. Roll back by restoring the
verified pre-update backup; see [Rollback](#rollback).

### Upgrading to 0.20.0

0.20.0 moves chats, feedback, maintenance tasks and equipment reporting history
from `boat_memory.sqlite` to their own file, `boat_owner.sqlite`. The installer
copies them once and leaves the older copy in place. An update from 0.19.0 or
earlier also brings the [0.19.1 port checks](#upgrading-to-0191).

- **Before.** Run `sudo vesselstackctl backup`, then
  `sudo vesselstackctl verify-backup ARCHIVE` with the archive it names. If your
  backup drive is not mounted, plain `backup` does not write to it: it asks what
  to do at a terminal and is refused otherwise. You can run
  `sudo vesselstackctl backup --system-disk-once` instead, unless
  `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false` is set. A copy on the same disk does
  not survive a failed disk. Do not
  skip the backup that the update takes. The copy needs free space of at least
  twice the size of `boat_memory.sqlite`. Snapshots later use about 8 times the
  size of the owner file. Note your tasks in **Trips & maintenance**.
- **Verify.** `sudo vesselstackctl owner-data status` shows `State: ok`.
  `curl -s http://127.0.0.1:8765/health | jq .owner_store` shows `"state": "ok"`.
  Run `sudo vesselstackctl doctor` and compare your tasks.
- **First snapshot.** The history indexer takes it. To ask for a run now, use
  `sudo systemctl start vesselstack-telemetry-indexer.service`. Until a snapshot
  exists, `doctor` warns. None are taken while `TELEMETRY_INDEXER_ENABLE=false`.
  Snapshots are on the same disk and do not replace backups.
- **If the copy does not finish.** `/health` shows `not_imported`, Boat Chat
  answers without history, and maintenance is shown as unavailable. Check the
  Boat Chat log and free space. Boat Chat tries again at its next start.
- **Rollback.** The installer refuses downgrades. [Restore the pre-update
  backup](#rollback). The restored system does not show anything added or changed
  after that backup, and chats are not moved between releases. The replaced
  folders are kept as `*.pre-restore-STAMP`; nothing merges them back. A later
  upgrade copies the restored records again. See [Rollback](#rollback) for what to
  switch back on afterwards.
- **A job shown as failed.** The old version takes the backup during the update
  from 0.19.x, so an interrupted reading job may show as failed until its next
  run, usually within 5 minutes (sampler) or 30 minutes (index). From 0.20.0 on,
  a backup no longer leaves it marked as failed.
- **Time it takes.** On our test Pi 4, the upgrade took about 5 minutes, with
  Boat Chat away for about 1.5 minutes. Restoring a 0.19.0 backup took about
  6 minutes, with Boat Chat and the Control Panel away for 2 to 3 minutes. Your
  times depend on your computer, disk and data.
- **Validation status.** An upgrade, an owner records recovery and a rollback were
  rehearsed twice on a test Pi 4. The home page refresh fix came after the second
  rehearsal and is covered only by tests. Much has not been covered. See the
  [validation record](../VALIDATION.md#0200-release-validation).

See [Owner data](BOAT_CHAT.md#owner-data) for the states and recovery steps.

**Install, start and restore**

- **InfluxDB failure.** If InfluxDB fails, `install.sh --start` and
  `vesselstackctl start` still start everything that does not need it, then exit
  with an error. The installation stays unfinished until a run succeeds. Restore
  rolls back as before.
- **Port check.** Once VesselStack's own container for a service exists, a second
  copy on another port is a warning. The same port is still refused, and so is a
  second copy before that container exists. A restore removes the containers
  before it runs the installer, so it keeps the refusal. Containers of this
  installation that were created but never started are ignored.
- **Boat Chat pauses** while the installer copies owner data. It and Telegram
  start again, even after a failure.
- **Restore checks the backup record.** A command-line restore refuses an archive
  that differs from this computer's record of it. `--ignore-backup-record`
  overrides that. An archive with no record gives a warning. Restore also checks
  the bytes it unpacks. See [Restore](REFERENCE.md#backups).
- **Restore rebuilds** the settings loader, its parser and the restore journal
  helper from the restored release, and keeps the installed ones when that
  release has none.
- **Owner accounts.** On a first installation at a terminal, the installer ends
  by waiting for the Home Assistant and Signal K owner accounts. Type `continue`
  to skip. Updates and unattended runs only warn.
- **NMEA 2000 start fix.** `vesselstack-socketcan.service` no longer fails when
  the CAN interface is already up. CAN traffic pauses briefly when the unit
  starts.
- **Home page refresh.** A restore that succeeded can no longer leave
  `vesselstack-homepage-refresh.service` failed with "A restore did not finish".
  The restore queues the refresh once more when it had paused it. Check with
  `systemctl status vesselstack-homepage-refresh.service`.

### Upgrading to 0.19.1

0.19.1 checks host TCP ports before an install, update, component update or app
activation. The Control Panel can save an explicitly accepted available port,
then asks the owner to retry. Possible duplicate services and unidentified
listeners pause without stopping or removing anything. Older installations
receive this interactive behavior after the 0.19.1 panel is installed.

Physical lab and boat acceptance remain pending.

### Upgrading to 0.19.0

0.19.0 redesigns the Control Panel and updates the optional Home Assistant dashboard.
It does not change stored setting names or
require a data migration. `sudo vesselstackctl ha-setup plan` is read-only and
previews dashboard revision 3. `apply` writes the generated files. It uses
reporting equipment and saved answers to shape sensors and views, then checks
Home Assistant before restarting it. The installer does not run it.

- **What you will notice.** Fresh readings age out after 15 minutes on an open
  page, missing or implausibly future timestamps show **Time unverified**, and a focused
  **Check again** action appears when needed. Boat data source selection is an
  unsaved preview. **Start again** is available for a selected route or saved
  draft and remains reachable while an older draft exists. The installed Home
  Assistant app points owners to an existing Boat dashboard.
- **Control Panel redesign.** Phones use a bottom bar and wide screens use a
  grouped desktop sidebar. The first setup action points to the next step.
  Settings are grouped by topic and Apps put attention items first. Missing
  readings stay visible. The Home Assistant dashboard falls back to battery
  voltage, marks an engine unknown when its state cannot be established and
  hides stale map positions.
- **Managed files and rollback.** Existing owner configuration is not rewritten.
  Edited generated files are kept unless `ha-setup apply --force` is chosen,
  which first makes a root-only backup. `ha-setup remove` removes only managed
  content that is still unchanged, preserves owner edits and saved labels, and
  does not remove Home Assistant entity-registry entries. Follow the detailed
  [starter guide](REFERENCE.md#starter-sensors-and-dashboard-ha-setup) for
  manual package wiring and cleanup.
- **Validation status.** This version has no recorded physical lab or boat
  acceptance. Browser, phone, Home Assistant-on-hardware, fresh-install and
  offline-upgrade checks remain pending. See the
  [validation record](../VALIDATION.md#0190-release-validation). Keep a
  verified backup and independent instruments available.
- **Rollback.** The installer refuses downgrades. [Restore the pre-update
  backup](#rollback). For the optional starter, use `sudo vesselstackctl ha-setup remove`
  for managed content. Owner-edited files and Home Assistant entities require
  the documented manual cleanup.

### Upgrading to 0.18.0

0.18.0 replaces blank fields with choices in Control Panel Settings, the
browser setup wizard and Boat Chat Settings, and adds a status-only **Finish
setup** card on Home. No stored setting names, values or settings-file format
change, and there is no data migration. Offline bundles for 0.17.0 are not
promoted to this release; rebuild and checksum them for 0.18.0.

- **What you will notice.** Settings that had a blank box now show a list with
  an **Other…** entry; a saved value that is not in a list still shows and is
  kept. Shortening **Keep raw data for**, or changing the data services or
  Node-RED listening address from **This computer only** to anything else,
  asks you to confirm first. The backup folder, schedule, time, copies to keep
  and system-disk allowance are edited only on **Backups**. The **Backups** tab
  and the Finish setup card now show the last scheduled backup result on an
  installed system, which was never shown before.
- **Known limits.** Asking Signal K for read access still needs
  `sudo vesselstackctl signalk-token request` in a terminal. The setup wizard
  and Settings screenshots in the documentation predate the choice lists.
- **Validation status.** The automated checks passed, and the upgrade from
  0.17.0 has been run on the lab Raspberry Pi. Browser and phone checks, a fresh
  install and boat validation are still pending; see the
  [validation record](../VALIDATION.md#0180-release-validation). Take a
  verified backup first and compare readings with your instruments afterwards.
- **Rollback.** The installer refuses downgrades. [Restore the pre-update
  backup](#rollback). Stored settings keep the same format.

### Upgrading to 0.17.0

0.17.0 adds guided secure app access, Dockge installation, owner-configurable
AI providers and stricter offline bundle verification. Secure app access remains
opt-in; existing installations keep their current access mode until an owner
reviews and enables it in the Control Panel. Prepare offline bundles again for
0.17.0 with the gateway and any optional apps required on the boat; older
bundles are not silently promoted to this release.

- **Secure app access.** In **Settings → Secure app access**, review the
  certificate fingerprint and activate HTTPS only after checking for managed
  Signal K use of TCP 3000. Open Dockge and Uptime Kuma from **Apps →
  Installed** after activation; no SSH tunnel is needed.
- **AI and Dockge.** Configure an AI provider from **Settings → AI provider**.
  Keys are write-only and local mode keeps prompts on the boat. Dockge requires
  explicit consent because it can control the Docker host.
- **Offline and recovery.** Rebuild and checksum the 0.17.0 offline bundle,
  including `--with-gateway` and `--with-apps` when needed. Keep the verified
  pre-update backup until the Control Panel, Boat Chat, readings and app links
  pass your checks. If activation fails, first check whether automatic recovery
  restored your previous access. Follow the [recovery steps](CONTROL_PANEL.md#enable-secure-app-access-from-an-existing-installation) before considering a full restore.

### Upgrading to 0.16.0

An upgrade to 0.16.0 preserves the
existing backup schedule. Fresh installations leave scheduling off by default.
Keep scheduled backups off while testing unless you explicitly choose a schedule
in **Backups** and apply it. Before and after updating, check that the displayed
schedule matches your intended setting. Keep independent marine instruments and
alarms available.

- **Backup view.** On a phone, the Backups view stacks its actions, shows copy
  locations and retained-copy counts, and keeps the schedule off until you save
  and apply it. An upgrade preserves an existing schedule, while a fresh install
  starts off. A system-disk copy is useful for a rehearsal but cannot protect
  against loss of the Pi's storage.
- **Recovery.** A verified restore can replace newer settings, credentials and
  readings. It reinstates the archived controller when that file is present and
  keeps the configured cooling-limit service running. Let recovery finish before
  restarting services or removing its backup.
- **Verify.** Run `sudo vesselstackctl doctor`, open **Control Panel → Backups**,
  confirm the schedule matches the setting you intended, and check that your
  retained copies and locations are listed. Download a backup ZIP and confirm it
  contains the archive and checksum. Browser recovery still requires the local
  receipt recorded by the installation. Compare a fresh reading with the
  instrument.
- **Rollback.** Restore the verified pre-update backup using the [rollback
  procedure](#rollback). Keep the previous release and its backup until you
  have completed your own checks.

### Upgrading to 0.15.0

Review the [lab results and remaining checks](../VALIDATION.md#0150-changes).
Before updating, make a verified backup and keep independent marine instruments and alarms
available.

- **Apps and secure access.** Open **Apps → Installed** to inspect managed apps
  and **App Store** to enable optional apps. Secure app access is off by
  default. If you enable `SECURE_APP_ACCESS=true`, verify the certificate
  fingerprint, trust it only on intended devices, and test with the boat's
  internet disconnected. Managed web ports move behind loopback and the local
  HTTPS panel; direct dashboard URLs, Homepage shortcuts and affected LAN
  integrations may stop working. For managed Signal K, direct network access
  to TCP port `3000` is blocked; external Signal K servers are unaffected.
  Docker Engine 28 or later is required. Dockge requires explicit consent and
  a separate backup because it can control the boat computer.
- **Existing Signal K and units.** The Control Panel can show an existing local
  Signal K server as external and read-only. It sends no credentials and does
  not prove that instruments are producing readings. Length and beam can be
  entered in feet or metres; environment values `BOAT_LOA_M` and
  `BOAT_BEAM_M` remain metres. Presentation conversions follow `BOAT_UNITS`
  and do not rewrite stored source readings.
- **Verify.** Run `sudo vesselstackctl doctor` and
  `sudo vesselstackctl apps list --json`. Open an installed app, compare a
  fresh reading and unit with the instrument, then repeat with internet
  disconnected. Check **Home → Systems** for existing Signal K status.
  Physical and live-reading checks remain pending; see [validation](../VALIDATION.md#0150-changes).
- **Rollback.** Disable an app to retain its data. To remove the gateway, set
  `SECURE_APP_ACCESS=false`, rerun the installer and remove the trusted
  certificate from devices. For a failed release update, verify and restore
  the pre-update backup using the [rollback procedure](#rollback). Custom
  projects and Dockge data require their own backups.

### Upgrading to 0.14.2

VesselStack 0.14.2 adds existing Signal K detection and selected-unit presentation.
See [GitHub Latest](https://github.com/jclima/VesselStack/releases/latest) for the
stable release channel. Back up before updating. There is no migration step.
Physical Raspberry Pi,
live instrument and live Signal K delivery checks are pending; see the
[validation notes](../VALIDATION.md#0142-changes).

- **Operational impact.** Existing local Signal K is recognized as external and
  read-only. Length and beam use the selected display units while their settings
  remain metres. Boat Chat converts supported readings for presentation only.
  `scripts/deliver.py deploy` is opt-in, makes a verified backup and pauses
  services when applied; its preview does not connect to the Pi.
- **Verify.** Run `sudo vesselstackctl doctor`, check the existing Signal K status,
  compare a dimension and reading in the selected units with the instrument, and
  The owner approved stable publication with the physical/live checks pending for 0.14.2.
- **Rollback.** Restore the verified pre-update backup using [Rollback](#rollback).
  Downgrades are refused. Unit presentation can be changed back without changing
  stored source values.

### Upgrading to 0.14.1

0.14.1 was the current release (GitHub Latest) at publication. There is no migration step. Back up before updating. In the
Control Panel, choose **Updates → Check for updates** or use the
[pinned release files](https://github.com/jclima/VesselStack/releases/tag/v0.14.1).
The clean-install and offline-update checks on physical Raspberry Pi media have not been run for 0.14.1.
Live-data qualification is pending. See the [validation notes](../VALIDATION.md#0141-changes).

- **Operational impact.** The experimental single-component updater recommends waiting for the next VesselStack release. The `--plan` command checks your backup folder without changing anything. `--yes` and **Update version…** check the folder before downloading the image and again before making the verified backup. By default, an unmounted drive stops the update. Mount it at the path shown and run again, or change the backup folder in Settings. There is no skip or one-time system-disk option. By default, if the drive disappears during the download, the running stack and settings remain unchanged.
- **Verify.** Run `sudo vesselstackctl doctor`. If you plan a component update, run `sudo vesselstackctl component update ID VERSION --plan`. By default, expect a preview or, if the drive is unmounted, the mount path and a fix. Neither result downloads an image.
- **Rollback.** See [Rollback](#rollback). Restore the verified pre-update backup named by the operation with `sudo vesselstackctl verify-backup FILE` followed by `sudo vesselstackctl restore FILE --yes`. Downgrades are refused.

### Upgrading to 0.14.0

0.14.0 was the current release (GitHub Latest) at publication. Back up before updating. In the
Control Panel, choose **Updates → Check for updates** or use the
[pinned release files](https://github.com/jclima/VesselStack/releases/tag/v0.14.0).
The clean-install and offline-update checks on physical media have not been run
for 0.14.0. See the [validation notes](../VALIDATION.md#0140-changes).

- **Operational impact.** The setup wizard has four screens, **Your boat**, **Where your data comes from**, **Who can open it** and **Review**. Control Panel access defaults to **This computer only**. To open it to the boat network through the wizard, confirm a passphrase of at least 12 characters. Plain HTTP sends it unencrypted. Use only a network you trust.

  Control Panel Home shows **Latest boat reading**. **Check your systems** opens when something needs attention. In Settings, choose **Save and apply** now or **Save only** followed by **Apply saved settings** later. Applying changes can restart affected services.

  In Boat Chat, open **Sources and reading times** under an answer to see the readings it used and when they were taken. Telegram is off by default (`TELEGRAM_ENABLE=true` turns it on). Its answers are less detailed. Ask about location and trips in Boat Chat on the boat.

  Both apps now reject addresses known only to the name resolver by default. For a custom name, add it to `CONTROL_PANEL_ALLOWED_HOSTS` in `config/control-panel.env` or `BOAT_CHAT_ALLOWED_HOSTS` in `config/boat-chat.env`. This allows requests under that name without adding it to pairing links.

  A normal update fixes Boat Chat pairing without manual edits. On systemd 256 or later systems, such as Debian 13 and Raspberry Pi OS trixie, every release from 0.6.3 through 0.13.0, including stable 0.12.0, failed to create a Boat Chat link from the Control Panel because explicit `User=root` combined with a seccomp-backed directive dropped `CAP_SETUID` before the helper launch. `NoNewPrivileges=true` keeps it dropped. Debian 12 (bookworm) and systemd 252 were unaffected. On an older release, `sudo vesselstackctl panel-link --for chat` is the workaround.

  The Home Assistant low-battery blueprint keeps its 12.0 V default. Grafana’s Boat Overview follows `BOAT_UNITS`. With one supported board, run `sudo vesselstackctl display add ID` without specifying a board. With several boards, add `--board BOARD`.

- **Verify.** Run `sudo vesselstackctl doctor`. Use **Pair a phone to Boat Chat** as described in the [Control Panel guide](CONTROL_PANEL.md#pair-a-phone-link-or-qr-code), then check that the phone opens Boat Chat. Compare a reading and its time on Home and in Boat Chat with your instrument. Check the units in Boat Overview against `BOAT_UNITS`. Check your low-battery threshold against the battery manufacturer's guidance for your system voltage and chemistry.
- **Rollback.** [Restore the verified pre-update backup](#rollback). The installer refuses downgrades.

### Upgrading to 0.13.0

0.13.0 is a pre-release. In the Control Panel, select **Include early test releases**,
or use the [pinned release files](https://github.com/jclima/VesselStack/releases/tag/v0.13.0).
Back up before updating. Check the Control Panel, Boat Chat, and connected readings
after the update. Restore the verified pre-update backup to roll back.

A fresh managed Signal K install can preload VesselTwin for Signal K 0.3.0.
Update a plugin that is already installed from the Signal K Appstore.
Physical Raspberry Pi acceptance and the lab soak remain pending.

### Upgrading to 0.12.0

0.12.0 was marked Latest on 2026-12-09. To install that version, use the
[pinned release files](https://github.com/jclima/VesselStack/releases/tag/v0.12.0)
or run `sudo vesselstackctl update RELEASE_DIR` with the reviewed release.

Bluetooth settings are retained across updates. `auto` enables the scoped proxy when the host has BlueZ, D-Bus, and a local adapter.
If the installed settings contain `HOMEASSISTANT_BLUETOOTH=false` and you want discovery, change it to `auto` before applying
the update. Managed Docker Signal K still needs a BlueZ-compatible BLE plugin. Home Assistant includes Govee Bluetooth and
Govee lights local in its integration picker. Online installs preload Wyze when its component directory is absent.
Add your Wyze account and API credentials in Home Assistant. An offline install can add Wyze on a later online installer run.

After the update, check `sudo vesselstackctl doctor` and verify a nearby sensor in each configured integration. Restore the
verified pre-update backup to roll back. The installer refuses downgrades.

### Upgrading to 0.11.1

0.11.1 is a patch release on 0.11.0 and was published as a pre-release. From
0.11.0, 0.10.0 or 0.10.1, update with the pinned installer below, `sudo vesselstackctl update RELEASE_DIR` or the Control Panel
(tick **Include early test releases**); there are no new steps and no new token approval. From 0.9.x, read
[Upgrading to 0.10.0](#upgrading-to-0100) as well. A fresh managed install preloads `signalk-vesseltwin` 0.2.4 and continues
locally when that optional archive cannot be fetched (an installed plugin is never replaced), the Homepage gains a VesselTwin
guide tile while `SIGNALK_VESSELTWIN_PRELOAD` is `true`, and `configure-signalk-datapath.py` recognises both SocketCAN provider
shapes. The update path is still to be exercised on the maintainer's boat Pi. To go back, restore the pre-update backup
(downgrades are refused); see the [changelog](../CHANGELOG.md#0111---2026-12-08).

### Upgrading to 0.11.0

0.11.0 is a minor release on 0.10.1 and was published as a pre-release. From
0.10.0 or 0.10.1, update with the pinned installer below, `sudo vesselstackctl update RELEASE_DIR` or the Control Panel
(tick **Include early test releases**); there are no new steps and no new token approval. From 0.9.x, read
[Upgrading to 0.10.0](#upgrading-to-0100) as well. Everything new is opt-in and off after the update: `ha-setup`,
`ha-influx` (run `sudo vesselstackctl ha-influx disable` before any downgrade if you enabled it) and
`HOMEASSISTANT_BLUETOOTH_RECOVERY`. The Control Panel also gains an **Equipment** tab and a guide now called **Boat data**
(they write `config/equipment.json` and `config/owner-setup.json` only when you use them). From 0.11.1 a fresh managed install
preloads `signalk-vesseltwin` 0.2.4 and continues locally when that optional archive cannot be fetched (an installed plugin is
never replaced; 0.11.0 preloads 0.2.3 and stops instead). A first install of a new Pi uses the `releases/latest`
URL for the current stable release. To install 0.11.0 explicitly, use its pinned installer. The update path is still to be exercised on the maintainer's boat Pi. To go back,
restore the pre-update backup (downgrades are refused); see the [changelog](../CHANGELOG.md#0110---2026-12-07).

### Upgrading to 0.10.1

0.10.1 is a patch release on 0.10.0 and was published as a pre-release. From 0.10.0,
update with the pinned installer below, `sudo vesselstackctl update RELEASE_DIR` or the Control Panel
(tick **Include early test releases**); there are no new steps and no new token approval. From 0.9.x, read
[Upgrading to 0.10.0](#upgrading-to-0100) as well. A plain installer rerun now starts or stops the opt-in timers
(weekly backup, alerts, telemetry) it configured; the update path is still to be exercised on the maintainer's
boat Pi. To use the new opt-in Bluetooth for Home Assistant, set `HOMEASSISTANT_BLUETOOTH=true` in
`/opt/vesselstack/config/vesselstack.env` before `sudo vesselstackctl update RELEASE_DIR` (the update then renders the
override and recreates Home Assistant), or, after updating, set it and run `sudo ./install.sh --config
/opt/vesselstack/config/vesselstack.env --start` from the release directory (`vesselstackctl start` alone does not
render the override, only the installer does); it gives Home Assistant root-equivalent control of the host (see the
[README](REFERENCE.md#bluetooth-for-home-assistant)). To go back, restore the pre-update backup (downgrades are refused); see the
[changelog](../CHANGELOG.md#0101---2026-12-07).

### Upgrading to 0.10.0

0.10.0 was marked Latest on 2026-12-06, following 0.9.1. It was published directly
as Latest before completing the 48-hour soak. From 0.9.0 or 0.9.1, update with the pinned
installer below, `sudo vesselstackctl update RELEASE_DIR` or the Control Panel; from 0.8.0 or older, read [Upgrading to 0.9.0](#upgrading-to-090) first. Read the
upgrade notes and rollback steps in the [changelog](../CHANGELOG.md#0100---2026-12-06): a boat with
Signal K security has to approve a new read token after the update. The sections marked (0.10.0) below
describe the new checks.

### Upgrading to 0.9.0

0.9.1 was the stable release from 2026-11-17 until 0.10.0 was published as Latest on 2026-12-06. It was installed and updated on a physical
Raspberry Pi. The background restore, the recovery at boot after a power loss and the new display
firmware have not yet been run on a real boat computer or display: keep the pre-update backup and try a
restore in harbour before you rely on it.

0.9.0 was published as a pre-release on 2026-11-16
and cannot be installed with Docker Compose older than 2.35.

- 0.9.0 itself fails the installer's Compose check on Docker Compose older than 2.35, including
  Debian's packaged 2.26.1, with no reason shown. Nothing is changed. Use 0.9.1. Run
  `docker compose version` to see what you have. 0.9.1 is checked with real Compose from 2.10.2
  through the current release; with an older one it prints a warning and continues, and the template
  check prints the reason if that Compose cannot read the template. From 0.9.0 there is nothing
  extra to do.
- Run the full installer (the pinned installer below) or `sudo vesselstackctl update RELEASE_DIR`.
  An application-only update is not enough, because 0.9.0 and 0.9.1 add settings and units.
- On a Raspberry Pi the hardware watchdog is armed by default (`VESSELSTACK_WATCHDOG=auto`). Set
  `VESSELSTACK_WATCHDOG="false"` and rerun the installer to opt out.
- While a restore is unfinished (a pending restore journal), commands that change the system and
  the installer refuse to run. Run `sudo /var/lib/vesselstack/restore/current/recover status`, then
  `recover rollback` if you need to go back. See
  [If a restore is interrupted](REFERENCE.md#if-a-restore-is-interrupted).
- `vesselstackctl status` exits non-zero while an installation or restore is unfinished. The Control
  Panel, a browser-started update and the boat profile command also report that VesselStack is busy
  then.
- A restore now runs in the background unit `run-vesselstack-restore`: a closed terminal does not
  interrupt it, and `sudo vesselstackctl restore --status --follow` re-attaches. After a power loss
  during a restore, the next boot rolls it back (`boot-vesselstack-restore.service`, installed and
  enabled by the installer). Set `VESSELSTACK_RESTORE_AT_BOOT="hold"` to opt out, or use
  `--foreground`. Services still start before that recovery stops them. See
  [Recovery at boot](REFERENCE.md#recovery-at-boot).
- A restore now has a time limit, `VESSELSTACK_RESTORE_TIMEOUT` (default 2700 seconds = 45 minutes,
  from stopping the running stack to starting the restored one; extraction and verification are not
  timed). A restore that runs out of time rolls back. systemd stops a background worker that is still
  there after the limit, the rollback budget (at most 30 minutes) and 5 minutes; that does not roll
  back, so run `sudo /var/lib/vesselstack/restore/current/recover rollback` or reboot. Set
  `VESSELSTACK_RESTORE_TIMEOUT=0` to turn it off. See
  [Restore time limit](REFERENCE.md#restore-time-limit).
- Signal K and AIS-catcher may move to this release's versions at the first update. An older
  installer wrote their versions into your settings file. The first update to 0.9.0 clears a
  `SIGNALK_VERSION` or `AIS_IMAGE` that it wrote, so both follow the release from now on. A value
  you chose is kept. To keep a specific version, set it in the settings file and rerun the
  installer. See [Component versions](REFERENCE.md#component-versions).
- Displays need a rebuild and reflash (`sudo vesselstackctl display build ID`, then `display flash
  ID`) to get the new alarm banner. The new firmware needs this release's bridge. To go back, reflash
  with `sudo vesselstackctl display flash ID --previous`. See
  [Instrument displays (preview)](REFERENCE.md#instrument-displays-preview).

All upgrade notes, the list of settings to turn each new feature off, and rollback are in
[Upgrading to 0.9.0](REFERENCE.md#upgrading-to-090) and in the `0.9.0` section of
[CHANGELOG.md](../CHANGELOG.md).

## Upgrading from 0.6.x or older

Use this section if you installed 0.6.4 or any older release, and you are updating to 0.7.0 or
later. Find the line that matches your case. Update with a backup on a mounted external drive, not
while underway. The pinned installer and `vesselstackctl update` make a verified backup first
(see [From the pinned installer](#from-the-pinned-installer)).

- Your `vesselstack.env` says `BOAT_UNITS=nautical`: see [Settings that say `BOAT_UNITS=nautical`](#settings-that-say-boat_unitsnautical).
- The installer stopped on a setting it will not write: see [A value the installer refuses to write](#a-value-the-installer-refuses-to-write).
- The backup drive is not mounted: see [When the backup drive is not mounted](#when-the-backup-drive-is-not-mounted), and [Backup drive notes from 0.6.1 and 0.6.2](#backup-drive-notes-from-061-and-062).
- You use instrument displays and may go below 0.6.2: see [Instrument displays (0.6.2)](#instrument-displays-062).
- You are on 0.6.2 or older and have Heimdall: see [Heimdall to Homepage (0.6.3)](#heimdall-to-homepage-063).
- An update to 0.6.3 ended with a shell error: see [The 0.6.3 shell error](#updating-to-063-can-end-with-a-shell-error-known-issue).
- You want the list of changes for an existing boat: see [What changes for an existing boat](#what-changes-for-an-existing-boat).
- You are on 0.4.x: see [Coming from 0.4.x](#coming-from-04x).

### Settings that say `BOAT_UNITS=nautical`

Older setup wizards offered "nautical" as a units choice, and installers before 0.5.7 did not check
it, so such a `vesselstack.env` may exist. 0.6.0 refused it with
`BOAT_UNITS must be us_customary or metric` and stopped the update before changing anything.

From 0.6.1 the installer reads `nautical` as `metric` (metres for depth; knots and nautical miles
are kept in both systems) and prints one `Note:` line. A real install or update rewrites
`vesselstack.env` with `BOAT_UNITS=metric`; a dry run only prints the note. The setup wizard and the
Control Panel also show it as Metric without changing it. Any other unsupported value is still
refused before anything is changed, now with a message that names the file and the fix.

If you are stuck on 0.6.0, change the value by hand and run the update again:

```bash
sudo sed -i 's/^BOAT_UNITS=.*/BOAT_UNITS=metric/' /opt/vesselstack/config/vesselstack.env
```

Rollback: set `BOAT_UNITS` back to `us_customary` (or `metric`) in the same file. 0.6.1 needs no
other manual step.

### A value the installer refuses to write

**Fix it at the prompt (0.6.1).** When you run the installer, an update or the pinned
`get-vesselstack.sh` from a terminal (for example over `ssh -t`), an unsupported `BOAT_UNITS` value,
or a setting in `vesselstack.env` that cannot be written safely, no longer just stops the run. The
installer asks what to do before changing anything else:

```text
BOAT_UNITS in /opt/vesselstack/config/vesselstack.env is "imperial", which is not supported.
  [1] US customary (feet, °F, psi, US gallons)
  [2] Metric (metres, °C, kPa, litres)
  [c] Cancel (nothing is changed)
Choice:
```

An unsafe value (a token or other setting with an apostrophe plus a backslash, double quote, dollar
sign or backtick, a line break, or a control character) is offered as `[1] Enter a new value for <KEY>`.
What you type for a token, password or key is hidden and is never printed or logged, and a
replacement that is still unsafe is refused. Your answer is saved in the settings file, the installer
prints `Changed <KEY> in FILE (previous copy: FILE.before-fix-TIMESTAMP)` and starts over with the
same options. The previous copy is root-only; delete the `*.before-fix-*` copies once the install
works. `c`, an empty answer at the end of input, or five minutes without an answer prints
`Cancelled. Nothing was changed.` and leaves the file as it was.

Limits:

- Only settings written in the file you pass with `--config` are offered. A value that comes from
  the environment is not.
- Generated or preserved passwords and tokens (InfluxDB, Grafana, MQTT, Boat Chat, Control Panel)
  are never offered, because the running services still hold the old value. Change it in the
  service first, then edit the file.
- A symbolic link, a file not owned by root, a file in a folder (or under a parent folder) that
  other users can change, or a file whose edit cannot be verified is left untouched.
- For an unsupported units value the manual `sed` command above is printed. For an unsafe value you
  are told to edit the setting by hand.
- Runs without a terminal (cron, a service, the Control Panel, `--yes`,
  `VESSELSTACK_NONINTERACTIVE=true`) never ask. They stop before changing anything and print the
  exact fix, as in 0.6.0.
- A dry run that you answer does save the fix you chose.

**Env-file values are checked before anything changes.** `sudo ./install.sh --config FILE --dry-run`,
and therefore `vesselstackctl update` and the Control Panel updater (both run a dry run first),
refuse an unsafe value before the backup is taken, services are stopped or any file is touched. The
installer lists each offending setting by key name only (never the value), says why, and exits with
an error:

```text
  BOAT_TYPE: a single quote combined with a backslash, double quote, dollar sign or backtick
Refusing to continue: the settings above cannot be written safely to the environment files.
```

Edit that value (for example `BOAT_TYPE` in the Control Panel or `vesselstack.env`) so it no longer
combines an apostrophe with one of those characters or spans lines, then run the dry run or the
update again. A vessel type such as `Example's "Placeholderhull"` (`BOAT_TYPE`) is refused; `Example's Placeholderhull` is not. `BOAT_NAME` is stricter and is rejected earlier (letters, numbers, spaces, dot, underscore, hyphen only). The installer
also deletes stale `.vesselstack.env.*`, `.boat-chat.env.*` and `.control-panel.env.*` temp files from
`config/` (left by a killed run) before writing; no other file is touched. If an older release left an update stopped on this problem, restore the pre-update
backup with the commands under [Rollback](#rollback), fix the value, and update again. The env files
are written atomically (see [From a source checkout](#from-a-source-checkout)).

### Backup drive notes from 0.6.1 and 0.6.2

The menu for an unmounted backup drive and its limits are described in
[When the backup drive is not mounted](#when-the-backup-drive-is-not-mounted), including the
`VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true` workaround for a direct `vesselstackctl update RELEASE_DIR` run
from an installed 0.6.0 or earlier controller. Two points are only recorded here:

- The Control Panel dialog (0.6.2) applies to that one request only. Rollback: unmount with
  `umount`. Nothing is written to `/etc/fstab` or `vesselstack.env`.
- The dialog cannot help the upgrade that delivers it, because the worker uses the controller that
  is already installed. For the upgrade to 0.6.2, mount the drive by hand or run the update from a
  terminal.

### Instrument displays (0.6.2)

The Control Panel **Displays** tab can edit pages and themes and apply them to a screen over USB or
Wi-Fi (see [Displays](DISPLAYS.md)). Displays are a preview and optional; an install that does not
enable them is unaffected. Wi-Fi (OTA) updates are not yet verified on hardware: flash each display
over USB first.

**Before downgrading below 0.6.2**, run this for every themed display, otherwise the displays bridge
exits with status 2 on the older version (it rejects the `theme` key):

```bash
sudo vesselstackctl display set-theme ID classic
```

Rollback of display settings: `sudo vesselstackctl display restore-config STAMP`, then
`sudo vesselstackctl display flash ID --previous`.

### Heimdall to Homepage (0.6.3)

Homepage replaces Heimdall on port 80 (`HOMEPAGE_PORT`; `HEIMDALL_PORT` is migrated when
`HOMEPAGE_PORT` is unset). An update (`install.sh` or `vesselstackctl update`) stops and removes an
existing `vesselstack-heimdall` container (only if it carries this stack's Compose project label)
and its image, and prints a notice. Port 443 is no longer published.

- A leftover `heimdall` entry in `VESSELSTACK_DISABLED_COMPONENTS` is dropped (it is not turned into
  `homepage`). `HEIMDALL_PORT` and `HEIMDALL_HTTPS_PORT` are no longer kept.
- `/opt/vesselstack-data/heimdall` (`$VESSELSTACK_DATA/heimdall`) is left on disk, with a one-line
  notice. Delete it yourself when you no longer need it. Homepage uses no data directory.
- Heimdall tiles are not migrated. Tiles follow the enabled components; add your own in
  `config/homepage-custom/`.
- If you restrict the firewall by hand, allow port 80 from trusted interfaces only.

Easier sign-in arrived in the same release. The Control Panel and Boat Chat can be unlocked with a
passphrase, optionally remembered on a device for 30 days, or by a pairing link or QR code
(`sudo vesselstackctl panel-link [--for panel|chat]`). Existing long tokens and access/admin codes
keep working. Passphrase sign-in is off until a passphrase is set. Rotating a token signs out the
devices issued under the old value. The Control Panel and Boat Chat use plain HTTP on the LAN, so a
passphrase or pairing link can be seen by anyone who can watch that network: use a trusted LAN only.
Older versions ignore the sign-in store files.

Rollback: downgrades are refused, so [restore the pre-update backup](#rollback). Before going back
below 0.6.2, run `sudo vesselstackctl display set-theme ID classic` for every themed display.

### Updating to 0.6.3 can end with a shell error (known issue)

Releases up to 0.6.3 rewrote `/usr/local/sbin/vesselstackctl` in place while the older
`vesselstackctl update` (or the pinned installer, which starts it) was still running, and that older
script is read from disk as it runs. When the installer finished, the old command carried on reading
the new file from its old position and could print
`/usr/local/sbin/vesselstackctl: line N: syntax error near unexpected token ...` after the
installer's final `Control panel:` line.

**The install has completed.** The message comes from the old command after the work is done. Do not
restore a backup because of it. To verify:

```bash
cat /opt/vesselstack/config/installed-version     # 0.6.3
sudo vesselstackctl doctor
sudo vesselstackctl status
```

Restore only if one of these fails. The 0.6.4 installer writes the new file beside the old one and
renames it into place, so a running older command keeps its own copy and the message cannot happen on
later updates. Operational impact: none at runtime; only the final message of the update is affected,
and the installed command is the correct 0.6.3 one. Rollback: this note changes nothing to roll back.
If you need to leave 0.6.3, downgrades are refused, so restore the verified pre-update backup as
described under [Rollback](#rollback).

### What changes for an existing boat

The 0.6.0 section of [CHANGELOG.md](../CHANGELOG.md) records the changes for an existing boat: the
stricter env-file checks, the Boat Chat settings API codes and the `X-Boat-Chat-Access-Token`
header, the local `Host` requirement, the four-tab Control Panel, the **Reinstall & start** and
**Check setup** labels, and the one-time Signal K restart for the VesselTwin preload. One detail is
recorded only here.

- **Limits the Control Panel checks when you save.** The timezone must be a valid IANA name such as
  `Europe/Lisbon` (some legacy aliases such as `US/Eastern` may be rejected on newer systems where
  they moved to the `tzdata-legacy` package). Boat length must be more than 0 and at most 500, beam
  more than 0 and at most 100 (plain numbers in metres, no units), and CAN speed a whole number from
  10000 to 1000000. The checks apply only to fields you edit, so an existing saved value you do not
  touch is never rejected or cleared. Errors appear next to the field.

### Coming from 0.4.x

Update once from the command line with the pinned installer. Since 0.5.0 Mosquitto always enforces an
access list, so the first update recreates the broker once, and MQTT users you added by hand to the
old password file lose access unless you add them through VesselStack (see
[MQTT access control](MQTT.md)).

### Verify after updating

```bash
cat /opt/vesselstack/config/installed-version     # the version you installed
sudo vesselstackctl doctor --wait                 # RESULT healthy
sudo vesselstackctl status
```

Home Assistant and other containers can still be starting right after the update, and a plain `doctor` then
fails on their health probe. `doctor --wait [SECONDS]` (default 180, allowed 1 to 3600) re-checks only the
service health every 5 seconds, then runs the full `doctor` once and returns its result. A bad value exits 2.
Plain `doctor` is unchanged.

Open Boat Chat and the Control Panel, and confirm the dashboards show live values. To go back,
restore the verified pre-update backup (see [Rollback](#rollback)); downgrades are refused.

## From a source checkout

Use a reviewed tag from a git clone, with the dry run first:

```bash
cd VesselStack
git fetch --tags
git checkout REVIEWED_RELEASE_TAG

sudo ./install.sh \
  --config /opt/vesselstack/config/vesselstack.env \
  --dry-run

sudo ./install.sh \
  --config /opt/vesselstack/config/vesselstack.env
```

Review Compose and release notes before applying container changes. Prefer the
installed configuration as input. If you do re-run with a file that still says
`GENERATE` (for example a fresh copy of the example), the installer keeps
the already-installed InfluxDB, Grafana, MQTT, Boat Chat and control-panel
secrets instead of generating new ones. A non-`GENERATE` value you set
explicitly still wins.

Once a reviewed release directory is downloaded, the lifecycle command performs
preflight, a verified pre-update backup, installation, and startup:

```bash
sudo vesselstackctl update /path/to/reviewed-release
```

Before it rewrites the installation the installer checks every value it will write to
`vesselstack.env`, `boat-chat.env` and `control-panel.env`, then builds the Python
environment in a staging directory and checks the upgrade path. A failed or
offline-without-bundle run stops with "Nothing was changed" and leaves the previous
installation, `vesselstack.env`, units and version marker as they were. A value the
installer refuses to write (an apostrophe combined with a backslash, double quote, dollar
sign or backtick, or a multi-line value) is caught by `--dry-run` itself, so `vesselstackctl
update` and the Control Panel updater stop before the backup, naming only the setting's key;
see [Upgrading from 0.6.x or older](#upgrading-from-06x-or-older). The env files are then written
atomically (temporary file, then rename), so a failed run never leaves one truncated. When
the code, units and `compose.yml` have been replaced, the staged virtualenv is swapped
in and `installed-version` records the configuration version once everything is rendered.
Starting the services comes after that. `config/install-in-progress` exists from the first
change until the start phase has succeeded; its presence means an installation or update did
not finish.
`sudo vesselstackctl doctor` reports it as `FAIL installation of VERSION did not finish`, with the
command to continue and, when a backup was recorded, the command to go back; `sudo vesselstackctl
status` shows an `Installation INCOMPLETE` line (and exits non-zero) and `vesselstackctl version`
adds a note.

## Update one component (experimental)

Wait for the next VesselStack release if you can. That gives you a version tested
with the rest of the stack. If you need a newer version sooner, you can update one
running container that VesselStack manages. You choose the version yourself.
VesselStack does not look for new component versions or install security updates automatically.

Read the component’s official release notes first. For Home Assistant, choose a [Home
Assistant Core release](https://github.com/home-assistant/core/releases) and check the
breaking changes since your current version. In **Control Panel → Apps**, choose **Update
version…** on the running component’s card (under **Other services** if it has no app
entry). Check the configured version, enter the exact newer stable version and choose
**Back up & update**.

Over SSH, run `sudo vesselstackctl component versions` first. Replace `VERSION` with
the version you chose. Preview the change with `--plan`, then use `--yes` to apply it.

```bash
sudo vesselstackctl component update homeassistant VERSION --plan
sudo vesselstackctl component update homeassistant VERSION --yes
```

**Operational impact**

Do this dockside with reliable power and your backup drive connected. You need
internet access to download the image. The `--plan` command checks your backup
folder without changing anything. `--yes` and **Update version…**
check the folder before downloading the image and again immediately before the
mandatory verified backup. By default, an unmounted drive stops the update. Mount it at the path shown and run
again, or change the backup folder in Settings. You cannot skip the backup. By default, if the drive disappears during the download, the running stack
and settings remain unchanged. The whole stack pauses for a verified backup,
including live readings. If the backup fails, the new version does not start.
After the backup, only the selected container is recreated.
`vesselstackctl component update` honors `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true`, but it never offers the one-time system-disk choice or accepts `--allow-unmounted`.
For Home Assistant, VesselStack waits up to 300 s for a local response.
The version you chose stays pinned across VesselStack releases.

Home Assistant must answer on local plain HTTP port `8123` before the update.
If you use direct HTTPS or a different port and it cannot answer there, use a
separate maintenance procedure. For 2026.8 and later, the updater also refuses
a nondefault VesselStack bind address or web settings in `configuration.yaml`
that you customised or that VesselStack cannot read. Do not loosen an existing
access restriction to get past this check.

[Home Assistant 2026.8 moves web settings into its own interface](https://www.home-assistant.io/blog/2026/08/05/release-20268/#what-this-means-for-yaml).
After this change, VesselStack refuses `sudo vesselstackctl lan local`. The
`HOMEASSISTANT_BIND_ADDRESS` field in Control Panel **Settings** is read-only.
`sudo vesselstackctl doctor` reports this as information. Change and verify
[network access](NETWORK.md) in Home Assistant’s own **Settings**.

**Known limits**

- VesselStack does not check free space for the image first. Check space on the
  Docker disk and the backup drive before you start.
- **Update version…** sits beside **Restart** and **Stop** on the running
  component’s card. Check which action you chose before confirming.
- Native or external Signal K, system services and plugins are outside this
  updater. Update Signal K plugins in the Signal K Appstore. The updater refuses
  moving tags, pre-releases, other image repositories, downgrades and version
  numbers with leading zeros.

**Verify**

VesselStack checks the running image. If the new Home Assistant image is
running but has not answered, wait a few minutes and open Home Assistant
before deciding whether to restore. For other
components, VesselStack watches for stops or restarts for 20 s. That check cannot
tell you whether the application works. Open the component and check your
integrations before relying on it.

**Rollback**

Use the recovery command in the operation details. To find the same file yourself,
look in your backup folder for the newest `vesselstack-*.tar.gz` made just before
this update. Check the time and replace `FILE` with the full path to that verified
archive. **A restore returns the whole VesselStack installation to that backup. You lose every
reading and every change made since then.**

```bash
sudo vesselstackctl restore FILE --yes
```

For components marked `*`, keep the version pinned until the release default
catches up. Never install an older image over data the new version may have
converted. See [Component versions and updates](#component-versions-and-updates)
to return to a safe release default.

## Component versions and updates

A stack update moves every component that follows the release default to the new release's
version. A component whose version you set yourself (`GRAFANA_VERSION`, `SIGNALK_VERSION` and the
other component settings in `config/vesselstack.env`) stays at that version, which is not tested
with the new release. Check with `sudo vesselstackctl component versions`. For any component marked
`*`, keep the pin until you confirm that the release default is at least as new as the installed
version. To go back to an older version, restore a verified backup made before the upgrade rather
than running an older image over the current data. When the default is safe to use, make a verified
backup, empty the setting and run the installer. The first update to a release that has these
settings clears a
Signal K or AIS-catcher version that an older installer wrote down, so they follow the release from
then on; a value you chose yourself is kept. The old forms still work: a `SIGNALK_VERSION` such as
`2.27.0` or `v2.28.0-beta.1`, and any plain `AIS_IMAGE` reference (a moving tag or no tag too, which
`doctor` warns about). The update is refused before anything changes only for a value that
cannot work: a `SIGNALK_VERSION` that is not a 2.x version, an `AIS_IMAGE` or component version
with spaces, quotes, `$` or other unusual characters, an image name with uppercase letters or one
that starts with `-`, and any of the eight newer settings set to a floating name such as `latest`.
Each message names the setting; fix or empty it and run the installer again.
The Control Panel and `vesselstackctl` read these settings from the file only, so a value left over
in the environment of a running Control Panel cannot put a container back on an older image.
See "Component versions" in the README.

## Settings file checks and the resume unit (0.10.0)

- The installer parses `vesselstack.env` with a strict grammar and stops at preflight, changing nothing,
  when a line breaks it; the message names the line and an error code, never the value. Use single quotes
  for a value containing `$` or a backtick, and no unquoted `#` inside a value. `sudo vesselstackctl doctor`
  runs the same check on the installed file (FAIL with line and code; WARN on an older install without
  `env_file.py`).
- Before the stack is stopped for a backup, restore or update, a record is written to
  `/var/lib/vesselstack/resume-pending` and cleared only once the stack is started again. If a backup is
  interrupted, `sudo vesselstackctl resume` starts what the record lists. `sudo vesselstackctl stop` clears
  the record. `doctor` reports a pending record, and the `resume-pending` alert fires after 15 minutes.
- `vesselstack-resume.service` runs `vesselstackctl resume --boot` at boot while a record exists. The
  installer enables it, and an update on an existing boat does too. Opt out with
  `sudo systemctl disable vesselstack-resume.service`; the next install or update enables it again. Check
  with `systemctl is-enabled vesselstack-resume.service`. Only `resume --boot` runs count as attempts:
  after 3 failed boot attempts the next boot skips the retry and logs how to run
  `sudo vesselstackctl resume`. Manual resumes and the resume after a backup neither count nor are
  capped; a record from an earlier version keeps its count, read as boot attempts. `resume --boot`
  waits up to 120 s for Docker.
- Migration scripts receive the settings file path as `$1` and must read it with
  `python3 -I common/env_file.py get "$1" KEY` (path relative to the tree), never `source` it.
- Not tested on a Raspberry Pi yet; see [VALIDATION.md](../VALIDATION.md).

## New doctor checks (0.10.0)

`sudo vesselstackctl doctor` now also reports:

- **Read-only InfluxDB token fallback.** WARN when the installer could not create or verify the read-only token
  (marker `config/.influx-read-token-fallback`): the stored token was kept, or on a first install none exists yet
  and the admin token is not used. Fix: rerun the installer or `sudo vesselstackctl update` once InfluxDB is healthy. Skipped when InfluxDB is disabled.
- **First-run owner accounts.** FAIL while Signal K (Docker mode) or Home Assistant has no owner account, or
  Signal K security is off; OK once claimed; WARN when the service cannot be reached (one 5 s try). Native
  Signal K gets an INFO reminder; existing Signal K mode and a disabled Home Assistant are skipped. Run
  `sudo vesselstackctl claim` and create the accounts from a trusted device. A fresh install therefore
  reports "attention required" until then.
- **Docker Engine older than 28.** WARN, because older engines let devices on the same network segment
  reach ports published only on `127.0.0.1`. Update Docker Engine or enable the firewall.
- **Signal K data.** WARN when Signal K refuses VesselStack's reads (needs token, approval pending, token
  rejected); never changes the exit code. See the section above.

## Signal K read token (0.10.0)

When Signal K security is on (it is once the owner account exists), anonymous reads are off and Boat Chat,
the displays bridge, Node-RED and the alerts got HTTP 401 while health looked fine. An existing boat has no
token after updating: the installer asks Signal K for one when sign-in is required; approve **VesselStack
read access** as **Read Only**, expiration **NEVER**, under Signal K **Security > Access Requests** within one
hour, or run `sudo vesselstackctl signalk-token request` later. `status` and `doctor` show a WARN-only
**Signal K data** line. Rollback: `sudo vesselstackctl signalk-token clear`, then revoke the device under
**Security > Devices**. See [Signal K read token](REFERENCE.md#signal-k-read-token).

## History downsample task version 3 (0.10.0)

`scripts/bootstrap-influx.sh` replaces the version 2 downsample task in place; running it again changes
nothing. Per one-minute window, version 3 writes `value` (mean) plus `min` and `max` for linear Signal K
values. For directions (heading, COG, wind direction, current set, bearings) and signed angles (AWA, TWA,
yaw) it writes `sin` and `cos` means and `value` as the vector-mean angle in radians (`[0, 2π)` for
directions, `(−π, π]` for signed angles), with no min or max. Other fields such as latitude and longitude
keep the mean only. The history bucket grows to about three times the points per linear value field.

**Custom queries must filter the field.** The history bucket now holds `min`, `max`, `sin` and `cos`
next to `value`. Your own Flux, Grafana panels or Node-RED queries on it must filter
`r._field == "value"` (the Grafana datasource's default bucket is history; the bundled dashboards read the
raw bucket). With InfluxQL through DBRP, select `value` explicitly. Averaging the direction `value` over
longer windows needs `sin` and `cos`, not the mean of `value`.

Rollback: restore the version 2 Flux with `TASK_VERSION=2` and rerun the bootstrap; the extra fields age
out with the bucket's retention. The version 3 Flux has not been run against a real InfluxDB yet (see
[VALIDATION.md](../VALIDATION.md)).

## Offline install (no internet on the boat)

Prepare a bundle on the home lab or any connected machine, carry it to the
boat, then install without any network access. The guided installer does the
checks, `--verify`, `--load` and install for you:
`sudo bash get-vesselstack.sh --offline --bundle /path/to/offline-bundle --tarball /path/to/vesselstack-0.12.0.tar.gz`
(copy `get-vesselstack.sh`, the tarball with its `.sha256` and the bundle on the
carry media; the bundle must be root-owned and not group/world-writable, and
packages and Docker must already be installed). The manual steps follow:

```bash
# Connected machine (needs docker and python3 with pip). Defaults target
# Raspberry Pi OS 64-bit with Python 3.11 and linux/arm64 images.
scripts/prepare-offline-bundle.sh --output ./offline-bundle --with-gateway --with-apps
# Omit --with-gateway or --with-apps if you do not need those features.
#   other targets: --python-version 3.13  --platform manylinux_2_39_aarch64
#   same architecture as this machine:     --native
#   see the image list without downloading: --list

# Copy ./offline-bundle (wheelhouse/, images/, MANIFEST.sha256, BUNDLE_INFO) and
# a copy of this release to the boat. As root the bundle must be root-owned and
# not group/world-writable along its whole path, so make it so first:
sudo chown -R root:root /path/to/offline-bundle && sudo chmod -R go-w /path/to/offline-bundle
sudo scripts/prepare-offline-bundle.sh --load /path/to/offline-bundle   # verifies the bundle, docker load
sudo VESSELSTACK_WHEELHOUSE=/path/to/offline-bundle/wheelhouse \
  ./install.sh --config /opt/vesselstack/config/vesselstack.env --offline --dry-run
sudo VESSELSTACK_WHEELHOUSE=/path/to/offline-bundle/wheelhouse \
  ./install.sh --config /opt/vesselstack/config/vesselstack.env --offline --start
```

The bundle contains a wheelhouse (`pip download --require-hashes
--only-binary=:all:` of the release's hash-pinned `boat-chat/requirements.lock`
for the chosen platform, so only wheels whose sha256 the lock lists are fetched
and no source distribution is ever built), a `docker save` tarball for every
image in `templates/compose.yml` (all profiles; this includes the Mosquitto image that also hashes the broker passwords),
`BUNDLE_INFO` (release, platform, image list, `lock_sha256`) and
`MANIFEST.sha256`. It holds no configuration, credentials or vessel data.
The all-profile image list includes the optional pinned node-exporter image;
offline installation requires it only when `NODE_EXPORTER_ENABLE=true`.

Before installing or loading anything, `--verify DIR`, `--load DIR` and
`install.sh --offline` refuse the bundle unless: the manifest lists exactly the
files present (no extra, unlisted or missing files, no symlinks) and every
checksum matches; `BUNDLE_INFO` names this release and the sha256 of **this
release's** `requirements.lock` (the manifest is anchored to the release content,
not only to itself); every wheelhouse file is a `.whl` whose sha256 is in the
lock; and, when running as root, the bundle path chain and every file in it are
root-owned and not group/world-writable. `install.sh --offline` also requires
`VESSELSTACK_WHEELHOUSE` to be the `wheelhouse/` directory of such a bundle, then
runs `pip install --no-index --find-links $VESSELSTACK_WHEELHOUSE
--only-binary=:all: --require-hashes -r boat-chat/requirements.lock`, so even a
bundle forged consistently cannot install a wheel the pinned release did not
pin. Containers start with `docker compose up -d --pull never`. If an image is
missing the installer lists it with the `docker load` hint: `--start` fails
before changing anything, while a plain render only warns. Offline mode never
contacts a registry or PyPI; Signal K/InfluxDB version bumps still need a new
bundle.

**After import.** The loader checks the local Docker store before announcing
success. For the default Homepage, the Go gateway builder, Dockge and Uptime
Kuma, some Docker versions import the correct image without its registry name.
The release includes exact Linux ARM64 and AMD64 image configuration hashes in
`scripts/lib/offline-pins.json`. The installer can use the full immutable ID
only for a matching release reference and platform. Custom versions still need
their configured references. Other images retain their existing tag checks.
Use a trusted bundle source. The manifest alone cannot authenticate a bundle.

If loading stops, existing imported images can remain in Docker. Correct the
bundle or target platform, then repeat `--load`. Do not relax the pin or
retag an unknown image. To return to the normal registry reference for
Homepage, rerun the same release installer online with the saved settings.
For system recovery, use the verified pre-update backup.

**Maintainers.** When a release pin changes, run
`python3 scripts/refresh-offline-pins.py` on a connected machine with Docker
Buildx. Review the lock diff and run `python3 scripts/refresh-offline-pins.py --check`.
The generator verifies the raw registry index against the release digest and
the selected platform manifest against its index entry before recording the
configuration digest. No registry lookup is needed during offline resolution.

Online installs use the same lock (`--only-binary=:all: --require-hashes`), so
the Python environment is the same hash-verified set either way. The lock lists
Linux aarch64 and x86_64 wheels for Python 3.11-3.13; on another platform or
architecture the install fails with a clear message instead of building from
source. A release without `boat-chat/requirements.lock`, or a lock missing for
an offline bundle build, is refused before anything changes.

Maintainers: when `boat-chat/requirements.txt` changes, run
`scripts/update-requirements-lock.sh` (needs network; `--python-version` and
`--platform` select targets) and commit the regenerated lock. It is generated
trust-on-first-use from PyPI: review the diff and compare the hashes with the
digests PyPI publishes. `tests/test_requirements_lock.py` fails when the lock is
stale. `scripts/deploy-chat.py` treats a changed `requirements.lock` like a
changed `requirements.txt` and refuses the code-only deploy.

`sudo VESSELSTACK_OFFLINE=true VESSELSTACK_WHEELHOUSE=/path/to/bundle/wheelhouse vesselstackctl update /path/to/release`
(the directory is always the first argument; the `--offline` flag form is also
accepted by this release's `vesselstackctl`, but older installed `vesselstackctl`
versions would read it as the directory, so the guided installer and the docs use the
variable) passes
`--offline` to both the preflight and the install of that release; any value other
than `true`/`false` in `VESSELSTACK_OFFLINE` is rejected. Without the flag or
variable the install runs online, with the hash-pinned lock. Rollback: restore the
pre-update backup (the lock file is inert for older releases).

## Verify a release tag

A checksum shows a download is intact; it is not signed provenance. Release tags are
SSH-signed annotated tags, and `scripts/verify-release-tag.sh` checks one against the
release key listed in `.github/allowed_signers`. It needs a clone that contains the tag
and `ssh-keygen` (part of OpenSSH):

```bash
git fetch --tags
scripts/verify-release-tag.sh v0.12.0
```

The script takes `TAG [ALLOWED_SIGNERS_FILE [EXPECTED_COMMIT]]`. It checks that the tag is
annotated, that its own name equals `TAG`, that it points directly at a commit, that the
signature is Good from an allowed key and that the signer is the release principal. Pass a
full 40 or 64 character commit SHA as the third argument to also bind the tag to the commit
you recorded when the release was built (use `""` as the second argument to keep the default
signers file). It exits non-zero, with an error on stderr, for an unsigned, lightweight or
wrongly signed tag. Older `v0.5.x` tags are unsigned and fail by design. The Control Panel
updater and `vesselstackctl update` check the archive checksum only; they do not run this
script. How maintainers sign a release with a key held in 1Password is in
[Deployment: release signing](DEPLOYMENT.md#1-release-signing-with-an-ssh-signing-key).

## Verify a release archive

A release may also include a detached SSH signature, `vesselstack-X.tar.gz.sig`. Check it before you
install or update, with the script and `.github/allowed_signers` from a trusted clone:

```bash
scripts/verify-release.sh vesselstack-X.tar.gz
```

Exit 0: valid. Exit 2: no signature, so the `.sha256` file proves integrity only. Exit 1: verification
failed; do not install. Exit 64: usage error. The maintainer signs locally with
`ssh-keygen -Y sign -f KEY -n vesselstack-release vesselstack-X.tar.gz`; CI never signs. The release key's
`.github/allowed_signers` entry allows `namespaces="git,vesselstack-release"`; a signers file with `git`
only fails every signed archive (exit 1). The installer does not run this check; its preflight prints a reminder.
