# Owner-field qualification protocol

Status: proposed milestone-5 protocol. No kit, boat, participant, LAN, or
release evidence is claimed by this document. Fill the evidence matrix only
from an observed run with the exact hardware and software recorded.

This protocol qualifies whether a first-time owner can get one genuine reading
from a carefully prepared VesselStack field kit, and whether the kit can be
recovered and updated at the dock. It does not certify navigation, collision
avoidance, engine control, alarms, electrical installation, or marine safety.

## Boundaries and gates

Keep three gates separate:

1. **Dry bench gate:** image/setup, software startup, replay, backup/restore,
   update/rollback, and owner observation on a deliberately simulated source.
2. **Onboard electrical/mechanical gate:** power source, fuse, grounding,
   isolation, enclosure, cable glands, heat, vibration, moisture, and physical
   mounting. This needs the boat owner and a competent installer; passing the
   bench gate is not evidence for it.
3. **Dock/offline gate:** an existing Signal K installation and an offline
   update path, with the exact mode recorded. A dock test is not a sea trial.

Do not touch a boat, boat LAN, release publication, or participant until the
owner approves the run sheet and the exact kit is available. Do not purchase a
candidate part merely because it appears below.

## Proposed dry-bench kit

The following is one concrete proposal to make the test repeatable. These are
named candidates, not an order list and not a compatibility claim. Record the
actual manufacturer, model, revision, serial or asset label, and firmware where
present. If the artifact does not match, stop and replace the row with the
actual part; do not silently substitute it.

| Role | Proposed candidate | Qualification note |
|---|---|---|
| Computer | Raspberry Pi 5, 8 GB | Confirm the board revision and asset label. |
| Boot media | SanDisk MAX Endurance 64 GB microSDXC | Nomination only; verify current manufacturer part number and authenticity. |
| Data disk | Samsung T7 Shield 1 TB USB SSD | Nomination only; record the exact capacity and USB cable. |
| Bench power | Raspberry Pi 27 W USB-C Power Supply | Dry-land supply only; do not use it as an onboard power design. |
| Bench enclosure | [Official Raspberry Pi 5 Case](https://www.raspberrypi.com/products/raspberry-pi-5-case/) with its supplied fan and heatsink | Record fan operation and clearance. Use only on the dry bench. |
| CAN/NMEA gateway | [PEAK PCAN-USB IPEH-002022](https://www.peak-system.com/products/hardware/external-pc-interfaces/pcan-usb/?L=1), opto-decoupled | Verify the received SKU, connector adapter and Linux driver on this exact Pi. |
| CAN stimulus | Private, consented `candump` log replayed to `vcan0` | Keep the log outside the repository and redact/share nothing. A replay is not live-bus evidence. |

The BOM remains the source for alternatives and cautions: [hardware bill of
materials](BOM.md). In particular, do not infer NMEA 2000 certification,
galvanic isolation, connector fit, or Pi 5 support from this proposal. Keep the
PEAK manufacturer page and the received label with the private evidence pack.

### Bench assembly record

Before powering on, record (privately) board and accessory labels, microSD and
SSD labels/capacity, power-supply model, gateway model, cable/adapter family,
cooler fit, enclosure fit, and a photo of the complete dry setup. Record the
Pi input voltage/current shown by the supply if available, CPU temperature under
load, storage mount and free space, and any under-voltage or USB resets. A
photo or measurement is valid only when the exact physical artifact can be
matched to the row above. Otherwise write “needed—artifact not matched”, never
“pass”.

Keep these timers separate:

- **Imaging timer:** start at media preparation and stop at a bootable OS.
- **Setup timer:** start at the first VesselStack command and stop at a healthy
  local stack with the planned data path.
- **Fitting timer:** start at handling the gateway/cables/enclosure and stop at
  the documented physical arrangement. Do not combine this with setup time.

## Software and data qualification

Use the existing procedures; do not invent a second update or recovery path.
The operator must copy the command, release, mode, host architecture, and
result into the private evidence pack while keeping tokens, identifiers,
positions, CAN logs, backups, and logs out of git and shared channels.

### Existing Signal K variants

Run the same observation with the source variant stated explicitly:

- **Managed Docker Signal K:** use the normal managed configuration and the
  documented `SIGNALK_MODE="docker"`/CAN setup. Confirm the Signal K read token
  and data path without exposing the token.
- **Existing Signal K:** use the existing instance and record only its mode,
  version, connection type, and whether the read path was already provisioned.
  Do not change another installation as part of this protocol.
- **Native Signal K:** record that native mode has its own install and package
  lifecycle. A native setup must not be described as an offline first install;
  the installation guide says native Signal K is unsupported offline.

For every variant, the source and path of the first genuine reading must be
visible in private evidence, while the value itself is minimized or redacted in
shared notes. A synthetic placeholder, a stale retained value, a replay label,
or a dashboard fixture does not count as genuine.

### Offline dock variants

Use [Deployment: the offline path](DEPLOYMENT.md#simple-path-one-command) and
its detailed sections. Test only a dock or lab machine with internet blocked:

| Variant | Required treatment |
|---|---|
| Existing managed Docker Signal K | Carry the release tarball, checksum, and verified offline bundle; verify the bundle, load images, start with `VESSELSTACK_OFFLINE=true` and the matching wheelhouse, then check the local reading. |
| Fresh managed Docker Signal K | Record the candidate version and its optional plugin behavior. From 0.11.1, a local-only build must start without the VesselTwin package (the unreachable optional archive is a warning). 0.11.0 and the stable baseline are fail-closed offline: they require the preload to be disabled (`SIGNALK_VESSELTWIN_PRELOAD=false`) or the plugin already installed. Verify the local telemetry path separately from plugin availability. |
| Existing native Signal K | Test only the already-installed native instance with its documented package state. Do not call a first native offline installation supported; the runbook explicitly says it is not. |
| Displays bridge enabled | Only test when its virtualenv was provisioned online and carried as directed. Otherwise mark the display path not qualified, not failed. |

Record whether the first reading survived startup with no WAN, and whether the
owner could tell that the source was offline/replayed. Do not connect the bench
to a boat LAN.

## Run sheet

Mark each item with an evidence ID, exact release and mode, start/end time,
operator, and result. The detailed runbook is authoritative for prerequisites,
mutating warnings, and cleanup.

1. **Image and preflight.** Record the imaging timer separately. Run the
   read-only architecture, storage, port, and service checks in
   [Deployment §0](DEPLOYMENT.md#0-prerequisites-and-read-only-pre-flight),
   then the installation dry-run. Keep the bench data and backup paths on
   separate media where possible.
2. **Offline startup.** Follow the offline-install rehearsal in [Deployment §3.5](DEPLOYMENT.md#35-rehearsals-do-all-of-these-before-the-boat)
   and [§4](DEPLOYMENT.md#4-the-carry-bundle). Verify the checksum and bundle
   before loading anything. Record the setup timer, not the imaging timer.
3. **Private replay soak.** Create `vcan0`, replay a private log with the
   documented `canplayer` command in [Deployment §3.2](DEPLOYMENT.md#32-replay-a-private-can-log),
   and use [§3.4](DEPLOYMENT.md#34-soak-48-h-or-more) for at least 48 hours.
   Record daily `doctor`, recent logs, disk space, and whether replay data is
   visible. Delete private replay copies after evidence capture.
4. **Backup and restore.** Use the verified backup and restore commands in
   the backup rehearsal in [Deployment §3.5](DEPLOYMENT.md#35-rehearsals-do-all-of-these-before-the-boat), including the background
   restore with the SSH client killed and `restore --status --follow`. Keep the
   restore archive off the Pi and remove secret-bearing temporary trees only
   after verification.
5. **Older-version update.** Rehearse the documented update from the previous
   release in §3.5.1, recording the old and new versions and the pre-update
   backup. This is an update rehearsal, not permission to publish a release.
6. **Failed update and rollback.** Exercise the failure boundary described in
   [Deployment §6](DEPLOYMENT.md#6-rollback-and-failed-updates). Confirm that a
   pre-swap failure leaves the old install running, and use the verified
   pre-update backup for rollback; do not attempt a downgrade with the installer.
7. **Power-loss recovery.** On a scratch lab Pi only, follow the exact
   recovery-at-boot steps in [Deployment §7](DEPLOYMENT.md#7-acceptance-checklist).
   Record the journal result, boot reachability, `status`, and `doctor`; never
   use a boat computer or a system containing irreplaceable data.

## First-time owner observation

This is a private usability observation, not a customer study or a release
claim. Obtain informed consent before recording anything. Do not collect names,
faces, voices, contact details, vessel identifiers, positions, or private
telemetry unless separately approved and minimized. A facilitator may explain
the safety boundary and hand over the prepared kit, but may not point at the
answer, operate the UI, or repair the participant's mistake during the timed
attempt. Stop immediately if the participant is about to touch live boat power,
the LAN, or an unsafe connector.

Run five first-time owners independently, with the same prepared state and
script. Use a fresh or reset account/session as appropriate. The internal target
is **at least 4 of 5 owners find the first genuine reading unaided**. This is a
decision threshold for this milestone, not evidence of general usability.

### Observation script

Give each owner only: “The kit is prepared. Show me the first genuine reading
and tell me what you think it means.” Ask them to narrate uncertainty, but do
not lead them. Record task completion, first action, wrong turns, requests for
help, unsafe actions, time to first genuine reading, and whether they can state
the source and freshness. Mark a replay or stale value as a miss even if the
screen looks plausible.

The blank scorecard below is intentional. Duplicate it privately for each owner
and fill it after consent; do not put participant evidence in the repository.

| Owner | Consent ID (private) | Unaided first genuine reading (Y/N) | Time to reading | Wrong turns/help | Safety issue | Source/freshness understood (Y/N) | Notes/evidence ID |
|---|---|---|---|---|---|---|---|
| 1 |  |  |  |  |  |  |  |
| 2 |  |  |  |  |  |  |  |
| 3 |  |  |  |  |  |  |  |
| 4 |  |  |  |  |  |  |  |
| 5 |  |  |  |  |  |  |  |

### Six-task owner protocol

Run the same six tasks with each of five first-time owners, in this order, on
the same prepared kit. The facilitator may repeat the task wording but may not
teach, point, or operate the panel. Record completion, first action, wrong
turns, help requests, time, and whether the owner can name the source and
freshness. A retained, replayed, missing, or stale value is a mistake even if
it looks plausible. The target is at least 4/5 owners with zero stale-value
mistakes across the six tasks.

1. Open the Control Panel and unlock it.
2. Find the first genuine reading and explain its source and time.
3. Open Boat data, choose the prepared source, and check again.
4. Open Displays, preview a page, and identify where Apply to screen stops and
   starts changing the physical display.
5. Open More → System → Repair, run the non-destructive Check setup, and say
   which actions are intentionally behind Advanced repair.
6. Open More → System → Updates, explain the backup warning, then cancel
   without installing anything.

Repeat tasks 1–6 in each of these observation conditions: default text size,
large text or browser zoom, phone glare or bright reflected light, dark theme,
and offline WAN with the prepared local source. Record the condition, browser
and viewport, and any accessibility setting privately. Do not count a helper
changing zoom, theme, network, or page state as an unaided pass. Stop if an
owner is about to touch live power, a boat LAN, or an unsafe connector.

Summary: `__ / 5` unaided first genuine readings; target met: `Y / N / not run`.
Do not convert “not run” or a substituted artifact into a pass.

## Empty evidence matrix

This matrix is the qualification record template. It is deliberately empty in
the repository because no actual kit artifacts or runs are supplied by this
milestone. Add private evidence IDs and dates only after the corresponding
run.

| Gate / check | Exact kit or mode | Procedure reference | Evidence needed | Result | Evidence ID / date |
|---|---|---|---|---|---|
| Bench identity and labels |  | Proposed kit above | Matched photos, labels, serials, revision | Not run |  |
| Imaging timer |  | Run sheet 1 | Start/end and media record | Not run |  |
| Setup timer and healthy local stack |  | Installation + Deployment §0 | Commands and redacted health result | Not run |  |
| Fitting timer and dry physical arrangement |  | Bench assembly record | Matched photo and clearance notes | Not run |  |
| Existing managed Docker Signal K |  | Existing Signal K variant | Redacted source/path and genuine reading evidence | Not run |  |
| Existing/native Signal K boundary |  | Existing Signal K variant | Mode/version and offline limitation noted | Not run |  |
| Offline managed Docker startup |  | Deployment §§3.5.3, 4, 5 | Checksum, bundle verify, no-WAN startup evidence | Not run |  |
| 48-hour private replay soak |  | Deployment §3.4 | Daily doctor, disk, replay visibility | Not run |  |
| Backup and verify |  | Deployment §3.5.2 | Separate-media archive and verification result | Not run |  |
| Restore, dropped SSH, follow-up |  | Deployment §3.5.2 | Restore result and post-restore health | Not run |  |
| Older-version update |  | Deployment §3.5.1 | Old/new versions and pre-update backup | Not run |  |
| Failed update boundary |  | Deployment §6 | Failure output and unchanged-old-install check | Not run |  |
| Rollback from verified backup |  | Deployment §6 | Restore result and health checks | Not run |  |
| Power-loss recovery |  | Deployment §7 | Journal, boot result, status/doctor | Not run |  |
| Owner observations, 1–5 |  | Observation script | Consent IDs and private scorecards | Not run |  |
| Onboard electrical/mechanical qualification | Not in dry bench scope | Separate installer/owner gate | Actual supply, fuse, isolation, enclosure, heat, vibration, moisture evidence | Not run |  |

## Decision and closeout

The milestone can be called qualified only when the evidence matrix has matched
artifacts, the required software checks pass, the 48-hour replay and recovery
records are complete, and at least 4/5 first-time owners meet the unaided
first-genuine-reading target. Any missing artifact, substituted part, private
evidence gap, unsafe action, or mode mismatch is an open qualification gap.

Close out by retaining a redacted decision record and links to the runbooks;
keep consent forms, photos, measurements, logs, CAN captures, backups, tokens,
vessel identifiers, and device identifiers in the approved private store only.
No publication, deployment, boat installation, or purchase follows from this
document alone.
