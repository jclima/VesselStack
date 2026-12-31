# Validation

## Unreleased: connected AI apps

Measured on 31 December 2026 on an arm64 development Mac (Python 3.15.2, Node 26.8.1), with fictional data. Container
tests ran in a local arm64 Linux image with no network, using a stand-in systemd and Tailscale where they need them.

At commit `e0ef756`, which has the code and tests of `cbb9ca0`, the last commit that changes them:

- `tests/run-python.sh`, the full Python suite: 5802 tests run, none failed, 45 of them skipped.
- All five `tests/*.cjs` files passed.
- `tests/test-distribution.sh` passed with ShellCheck 0.11.0, as did the errors-only ShellCheck step from CI, the
  public-tree check and `git diff --check` against `main`.
- In containers, `test-agent-mcp-ctl.sh`, `test-agent-mcp-linux.sh`, `test-build-package.sh`, `test-lifecycle.sh` and
  `test-clean-install.sh` passed.

At commit `10f2e95`, and not run again afterwards: `test-apps-controller.sh` and `test-remote.sh` passed. Since then
the code changes are to how a removal of every app treats a running passphrase change, the message after a failed
removal of one app, the age of a change-service answer that Boat Chat still uses, and the Control Panel's time limit
for the status command.

At commit `8b52988`, and not run again afterwards: `test-migrations.sh`, `test-offline-install.sh` and
`test-get-vesselstack.sh` passed. Since then the code also changed one message of the sign-in helper and one comment in
`vesselstackctl`.

Boat Chat's privacy filter: `boat-chat/memory_index.py` is the same as on `main`, and no function of the filter itself
differs in `boat-chat/app.py`. The function that reads what the filter must recognise now keeps its timeout memory for
connected apps apart from Boat Chat's own.

Not tested: a real Raspberry Pi, a real tailnet, a real heater, a real tool call from Claude Code or Codex, and
`tests/test-agent-mcp-systemd.sh` on a real systemd. CI's own image for the controller test has not been built.

## 0.20.0 release validation

**Rehearsal on a test Pi.** Run at commit `fb8bffa` on a Raspberry Pi 4 (Debian
13, 64-bit) with a replayed CAN source:

- The update from 0.19.0 to 0.20.0 took 311 s.
- After a reboot the records, the snapshot and the services were intact.
- Owner records were recovered after the file was moved away.
- An altered backup was refused with nothing stopped.
- The older version was refused over the newer one.
- The pre-update backup was restored in 345 s, back to 0.19.0 with its records.

Not covered: the panel's update button, the published download and its signature,
an offline install, a real CAN interface, a boat, a "nothing needs attention"
status on the Pi (no checks were reporting there) and a position. The second
rehearsal below ran after the restore, backup and owner records changes that
followed `fb8bffa`.

**Second rehearsal on a test Pi.** Run at commit `ce57cbc` on the same type of
test Pi:

- The upgrade took 288 s.
- The installed files were compared with the commit.
- A backup taken while the index job was held running left no failed unit. A
  stand-in delay held it, not the real indexer.
- With InfluxDB made unable to start, `start` ended with an error and everything
  else ran.
- SocketCAN started with a virtual interface already up.
- The Pi was rebooted.
- Missing owner records were reported and recovered.
- The restore to 0.19.0 took 319 s, and `doctor` passed without a manual step.
- The restore left the home page refresh failed, although the restore had
  succeeded. This race was fixed after `ce57cbc`. So far only tests cover the
  fix.

Not covered: a real CAN interface, a boat, a position, a "nothing needs
attention" status, the panel's update button, the published download and its
signature, an offline install, alerts and Telegram, a mounted backup drive, and
restoring a 0.20.0 backup onto 0.20.0.

**Owner data snapshots and recovery.** Python tests on macOS cover snapshot
content during a write, the daily limit and clock jumps, retention, a damaged
source, low disk space, failures at each step, every recovery refusal,
interruption at each recovery step followed by a second run, the restart of
services, the `doctor` and backup results, and undated tasks. The shell functions
run there with stand-ins for `systemctl`. `tests/test-lifecycle.sh`, which runs
`owner-data recover`, a backup and a restore of the owner files, passed in a
local Ubuntu 24.04 container with stand-ins for Docker and `systemctl`.

**Owner data file.** Python tests on macOS cover the one-time copy, failures at
each step, two processes copying at once, low disk space, damaged and missing
files, rows written by an older release, and the degraded service. The recovery
commands in `docs/BOAT_CHAT.md` were checked against the code and a test. The
recovery of records after the file was moved away was rehearsed on a test Pi at
`fb8bffa`, and recovery of missing records again at `ce57cbc`; the other
recovery paths were only checked against code and tests.

**GitHub CI.** The `test`, `service-integration`, `displays-esphome-config` and
`readme-policy` jobs passed on the last feature pull request (#113). CI results
for the release change itself are on its pull request.

**Alerts, Boat Chat status and Control Panel.** Python tests on macOS cover the
alert storage, low disk space and hold rules, Boat Chat status and fuel period
wording, the history indexer order, the Control Panel limits and caches, and the
boat status answer built from Boat Chat's real status output. These changes have
not been tested on a Raspberry Pi as such: neither rehearsal above checked
them.

**Install, start and restore.** Run on the merged release branch. Python tests
on macOS cover the port check, the restore helpers and the Boat Chat pause; the
scripted owner account prompts are skipped there. In a local Ubuntu 24.04
container without network access, with stand-ins for Docker and `systemctl`,
those prompt tests passed, as did `tests/test-clean-install.sh` (an InfluxDB
failure during install), `tests/test-lifecycle.sh` (an InfluxDB failure during
start and restore, and the backup record refusal) and `tests/test-socketcan.sh`.
At `ce57cbc` the test Pi also ran the InfluxDB failure at `start` and the
SocketCAN start with a virtual interface. The port check, the owner account
prompts, an InfluxDB failure during install or restore and a real CAN interface
have not been tested on a Raspberry Pi.

**Home page refresh race.** Python tests archive or replace the restore journal
between the reads of the check, and run the restore recovery with stand-ins for
`systemctl`. The fix has not been run on a Raspberry Pi.

**Release preparation.** Run before the alert, Boat Chat status and Control Panel
changes were merged. In a local Ubuntu 24.04 container without network
access: `scripts/check-public-tree.py`, `tests/test-distribution.sh`,
`tests/test-build-package.sh`, `tests/test-get-vesselstack.sh`, a local
`scripts/deliver.py build` with checksum verification, and 217 version,
packaging, update and documentation-related Python tests (3 skipped). The
container's ShellCheck 0.9.0 reports informational `SC2015` notes that the
0.11.0 used by CI and on macOS does not, so `test-distribution.sh` ran there
with that one code excluded. The build output was not published.

**Downgrade.** `scripts/migrate.sh --check` refuses 0.19.0 over a recorded 0.20.0,
so going back means restoring the pre-update backup.

**Redesign of both apps.** Page behaviour has Node checks. The layout has been
tried with fictional data in one desktop browser engine, not on real phones or a
Raspberry Pi.

**Not run.** A fresh install, an offline upgrade, real power loss, Home
Assistant hardware and any boat.

### 0.20.0 test Pi checklist

The rehearsals above ran several of these at `fb8bffa` and `ce57cbc`. A ticked
box names the commit that met it. A box stays open unless every part of it was
checked. Use a test Pi, never first the boat.

Build and install the candidate as in
[DEPLOYMENT.md](docs/DEPLOYMENT.md#2-cut-and-build) sections 2 and 3. That
recipe covers tags only, and `v0.20.0` does not exist yet: check out the
`release/0.20.0` branch (or the merged `main` commit) instead of a tag, use the
0.20.0 names, and unpack to `/var/lib/vesselstack/releases/vesselstack-0.20.0`.

- [ ] Start on 0.19.x. Add a few maintenance tasks. Record the number of tasks in
  **Trips & maintenance**, including completed ones.
- [ ] `sudo vesselstackctl backup`, then `sudo vesselstackctl verify-backup ARCHIVE`.
  Keep this archive.
- [x] Install the candidate with `sudo vesselstackctl update /var/lib/vesselstack/releases/vesselstack-0.20.0`.
  Met at `ce57cbc`.
- [ ] The task count and contents match.
- [ ] `curl -s http://127.0.0.1:8765/health | jq .owner_store` shows `"state": "ok"`.
- [ ] `sudo vesselstackctl owner-data status` shows `State: ok`.
- [ ] `sudo vesselstackctl doctor` passes. Note any snapshot warning.
- [ ] Add a task without a due date, tick it off, untick it and change it with
  **Notes**.
- [ ] After the history indexer runs
  (`sudo systemctl start vesselstack-telemetry-indexer.service` asks for a run),
  `owner-data status` lists a snapshot and `doctor` no longer warns about it.
- [ ] `sudo systemctl restart vesselstack-chat.service`, then `sudo reboot`. Tasks
  remain, and `owner-data status` still shows `State: ok`.
- [ ] Optional, recovery rehearsal (test Pi only):
  1. Do steps 1 and 2 of
     [Recover by hand or from a backup](docs/BOAT_CHAT.md#recover-by-hand-or-from-a-backup)
     to stop the writers and move `boat_owner.sqlite` and its side files aside.
     Leave `boat_owner.created`.
  2. Start the services again (step 4 there, and Telegram if you use it).
     `recover` restarts only what was running when it began.
  3. `sudo vesselstackctl doctor` reports the owner data file as missing.
  4. Run `sudo vesselstackctl owner-data recover`, then
     `sudo vesselstackctl owner-data recover --yes`.
  5. The services are running again, the tasks in the snapshot are listed and
     `doctor` passes.
- [ ] Optional, rollback rehearsal (test Pi only): `sudo vesselstackctl restore
  ARCHIVE --yes` with the pre-update archive. Expect 0.19.x, without anything
  added after the backup.

Before testing the draft release assets on the same Pi, restore the pre-update
backup. A Pi that already runs a 0.20.0 candidate is told there is nothing to do
by the 0.20.0 installer.

## 0.22.1: what Boat Chat sends to a hosted AI service

**What was checked**, on a development Mac with fictional data (2026-12-30 and
2026-12-31). `4f42dde` is the last commit that changed code or tests. The commits
after it change documentation only.

At `4f42dde`:

- `tests/run-python.sh`, run once from its own worktree with Python 3.15.2 and
  the default `TMPDIR`: 5546 tests, 43 skipped, none failed.
- The five `tests/*.cjs` checks; `tests/test-distribution.sh` with ShellCheck
  0.11.0, no severity override and no exclusions; the `shellcheck -S error` step
  from `ci.yml`; the public tree check; and `git diff --check` against 0.22.0.
- In throwaway `vs-review-shell` containers (`--pull=never --network none`):
  `test-build-package.sh`, `test-clean-install.sh`, `test-migrations.sh`,
  `test-offline-install.sh`, `test-get-vesselstack.sh`,
  `test-apps-controller.sh`, and `test-lifecycle.sh` with `--cap-add SYS_ADMIN
  --security-opt apparmor=unconfined`.
- Requests captured before they left, with sockets blocked, by three harnesses
  covering the hosted providers, Ollama on another computer, lookups off and on,
  web search, the Telegram bridge, and boat facts written as the installer does,
  escaped and raw. No request from 0.22.1 held one of the made-up values they
  look for (48, 18 and 47 cases). With 0.22.0 the same harnesses found such
  values in 16, 18 and 47.
- Every release tag from 0.4.1 to 0.22.0 probed with one made-up boat, OpenAI,
  lookups off, for an accented name, a half-marked position, a comma-decimal
  longitude, NMEA text and an IP address. The release notes give ranges only for
  what this and the captures show.
- Against 0.22.0, by calling the filters directly:
  - 249,350 generated rows: none showed a value that 0.22.0 withheld.
  - 118,716 rows with no-break and thin spaces typed inside values: 8 value shapes through two filters
    (192 rows) left the decimals of a coordinate's minutes, such as
    `.259W`. 1511
    combinations of shape and filter (33,999 rows) were withheld whole where 0.22.0 did not.
  - 657,024 rows through the request builder, made of readings beside
    coordinate-like numbers: 1231 sent a number that 0.22.0 withheld (not
    counting the digits of an escape typed in the input). In 776 the number is
    glued to an accented letter, in 435 unlabelled decimal-comma numbers sit
    beside line breaks, and in 20 they are joined by `+`. 324 of the glued rows
    show the made-up boat's own position. This is not a claim that nothing 0.22.0
    withheld can pass.
- The last filter change (reading a text once more with a power figure as a
  position), compared with the commit before it on the same sets: nothing that
  commit and 0.22.0 both withheld is now sent. The only 21 rows flagged were the
  digits of a written-out `\u200b` in the input itself.
- Over-hiding, over 2116 passages from the repository's Markdown files and
  bundled knowledge as collected for an earlier commit, with one made-up boat,
  each of 40 short names as the boat or an AIS target, and all 40 as AIS targets:
  no passage was withheld whole. With the ordinary boat 216 passages changed
  against 42 in 0.22.0, and with 40 AIS targets 258 against 89.
- Time: texts of 100,000 characters of repeated readings, separators, spaces,
  digits and line breaks took up to 2.3 s each. Reading a text a second time made
  the slowest of those cases about three times longer (0.4 s to 1.4 s). Very
  large document folders were not timed.

**Not checked:** no real AI service was contacted. No install on a physical
Raspberry Pi, offline upgrade or lifecycle check on a real boat computer has been
done. CI had not run when this was written. The tests not run by the commands above,
such as the real systemd and Home Assistant container tests, were not run.

## 0.22.0: easy sign-in, the boat address and allowed heaters

**What was checked**, on a development Mac with fictional data, at `99b7d70`
(2026-12-30), the merge of the sign-in and allowed-heaters work:

- `tests/run-python.sh`: 5448 tests, 43 skipped, none failed.
- The five `tests/*.cjs` checks, the public tree check, `shellcheck -S error` on
  the CI file set and `git diff --check`. Relative links and anchors in the
  changed Markdown files.
- In throwaway Ubuntu 24.04 containers with no network, some allowed to mount:
  `test-agent-write-linux.sh` (75 checks), `test-clean-install.sh`,
  `test-lifecycle.sh`, `test-build-package.sh`, `test-get-vesselstack.sh`,
  `test-migrations.sh`, `test-offline-install.sh`, `test-offline-addons.sh`,
  `test-apps-controller.sh`, `test-update-launcher.sh`, `test-remote.sh`,
  `test-socketcan.sh`, `test-verify-release-tag.sh`,
  `test-secure-app-gateway.sh` and `test-secure-signalk.sh`.

**Static distribution check, corrected.** The earlier run of
`test-distribution.sh` on `99b7d70` set ShellCheck to `--severity=warning`. That
hid an `SC2015` note in `test-clean-install.sh`. CI on `6fb92ba` (run
52749876671) failed on it and skipped the rest of the `test` job. In the same run
`readme-policy`, `displays-esphome-config` and `service-integration` passed,
including `test-ha-chat-integration.sh` and the agent-write Linux test.

The line was then rewritten. With that change, `test-distribution.sh` passed on
this Mac with ShellCheck 0.11.0, with no severity override and no exclusions.
`test-clean-install.sh` passed as root in a throwaway Linux container with no
network. `test_apps_addons.sh` passed the same way. The two `docker compose
config --quiet` steps of CI passed on this Mac with Docker Compose 5.5.0. CI has
not passed on the changed line in this record.

These are container and simulated checks. Docker, `systemctl`, Home Assistant and
other services are stand-ins in most of them. They are not an install, an upgrade
or a lifecycle check on a boat computer.

**Not done before this release, accepted by the owner:** an install on a physical
Raspberry Pi, an offline upgrade, and lifecycle checks on a real boat computer.

**Not run on this Mac:** `test-ha-chat-integration.sh` (the Home Assistant Boat Chat
panel in a disposable Home Assistant container; its pinned image was not on
this Mac and was not downloaded), so only
`tests/test-ha-chat-panel.cjs` and the unit tests cover that panel in this
record of local runs. Also not run on this Mac: the service, Mosquitto,
displays, Node-RED, real systemd, old Compose release, image manifest and Go
gateway tests. CI on `6fb92ba` passed the Home Assistant, service, Mosquitto,
displays, Node-RED and real systemd tests. It skipped the old Compose release,
image manifest and Go gateway steps.

The easy sign-in screen and the boat address card (light and dark) were viewed
earlier, before the merge, at 375 px in a desktop browser engine against a local
panel with fictional addresses.

Not verified:

- [ ] An install and an update on a real Raspberry Pi, under real systemd.
- [ ] A real `avahi-daemon` install, an offline install and an offline upgrade.
- [ ] Start, stop, update, restore and uninstall on a real boat computer.
- [ ] Heater control with a real heater, switch or installed Home Assistant.
- [ ] The inline Boat Chat panel on an installed Home Assistant or a phone.
- [ ] The `.local` address from an iPhone, an Android phone and a computer on boat Wi-Fi.
- [ ] Add to Home Screen, and whether the icon keeps the sign-in.
- [ ] Scanning the address QR code with a phone camera.
- [ ] Signing in once and still being signed in days later on a phone.
- [ ] `access strict` and `access easy` on a real boat computer.
- [ ] A Secure app access activation and rollback on a real boat computer (the Boat Chat
      code copy is tested only through the sign-in steps).
- [ ] The older-backup warning against a real backup from an earlier release.

Stale pictures (they show the earlier sign-in and Home):
`docs/images/control-panel-login.png`, `control-panel-home.png`,
`control-panel-home-attention-phone.png` and the setup wizard pictures.

## 0.21.1: AI services and boat lookups

**What was checked.** Unit tests with fictional data and fake services for the
lookups, the tool loop, the adapters, consent, the privacy filter, maintenance,
fuel periods, the `claude_cli` command line and the Control Panel page. The
Connect your AI page and the Boat Hub maintenance form were viewed in a desktop
browser engine with fictional data.

**Not checked.**

- No real Anthropic, OpenAI, xAI, OpenRouter, Vercel or Ollama account or
  server. Model IDs, prices, request shapes and tool use, including GPT-6, are
  unconfirmed.
- No live call to xAI. The address `https://api.grok.com/v1` is from xAI's own
  documentation: [its index](https://docs.grok.com/llms.txt) (docs.x.ai
  redirects to docs.grok.com) says "The API is served at https://api.grok.com",
  the quickstart uses `/v1`, and the host's TLS certificate is for `api.grok.com`
  (checked 2026-12-23).
- No real Claude CLI. It is not confirmed that each flag works with `--bare`, or
  that `--tools ""` keeps Bash and file tools off. No Bedrock or Google Cloud
  setup.
- No Raspberry Pi, real Signal K, Home Assistant or InfluxDB, and no real boat
  data. Engine hours and run time were never read from a real engine.
- No phone or physical browser.

`tests/live_agent_check.py` runs the three question scenarios against a real
service, with fictional data. It costs money, so CI does not run it. Start with
`--dry-run`, which sends nothing and reads no key.

## 0.21.1: approved Home Assistant changes

**What was checked.** Unit tests with fictional data and a fake Home Assistant,
including an end-to-end run with the write service as its own process. The
Control Panel and chat card were viewed with fictional data. A Linux socket test
ran once in a container. The automation design was tried on a disposable Home
Assistant with fictional devices before the product was built.

**Not checked.** No real heater, Home Assistant installation, Raspberry Pi or
phone. No real AI model has passed the changes check. The systemd unit
(`LoadCredential`, `StateDirectory`, sandbox settings), stop order at shutdown,
memory use and clock behaviour after a cold boot are unproven. Do not allow a
real heater until the checklist below passes.

**Allowed heaters (new in 0.22.0).** Automated tests use a simulated Home
Assistant and fictional data. They cover the list, the rules at each step, the
Control Panel routes and the interface script. `tests/test-agent-write-linux.sh`
ran in a disposable Linux container: only root can use the new socket operations,
and the list survives a service restart. Nothing was tried on a real heater,
switch, Raspberry Pi or installed Home Assistant. In particular, what Home
Assistant reports as a switch's device is unproven.

### Approved changes owner checklist

Do this on your own boat, while you are aboard and can reach the breaker. Use a
**lamp** and a sensor that does not measure temperature (humidity, for example)
for steps 4 to 7. From step 8 to step 28 the lamp **stands in for the heater**: it is
filed as a heater with a temperature sensor, and it heats nothing. Record the
date, Home Assistant version and results. Step 8 and every later step need
version 0.22.0 or later; step 28 starts on a test Pi with 0.21.1.

Do not allow a real heater until every step has passed. The one exception to
"electric heater" is these lamp tests: from step 8 the lamp stands in for the
heater when you tick the statements. Do not allow the lamp before step 8,
because an allowed switch cannot have another kind of rule.

1. Check the relay. It must report its real state (not "assumed"), show
   `unavailable` when unplugged, and have its power-on state set to **off**.
2. Check how often the temperature sensor reports. It must report at least every
   30 minutes, even when the value does not change.
3. Turn changes on. Run `sudo vesselstackctl agent-write status` and
   `sudo vesselstackctl doctor`. Confirm
   `/opt/vesselstack-data/homeassistant/automations.yaml.before-vesselstack`
   exists (when `automations.yaml` did).
4. Ask Boat Chat for a lamp automation on the sensor that is not a temperature
   (kind "other"). Approve it. Change the reading, or choose thresholds around
   it, and confirm the lamp follows. Then ask for the same on a temperature
   sensor and confirm it is refused unless filed as a heater.
5. Unplug the sensor. Confirm the lamp does what the card said.
6. Remove the change. Confirm the automation is gone in Home Assistant.
7. If you can create a read-only Home Assistant user, give Boat Chat its token
   and confirm Boat Chat still answers questions about your readings.
8. With the rule from step 4 removed, open the Control Panel with Secure app
   access or on the boat computer. Under **Changes**, **Allowed heaters**,
   allow the **lamp's** switch. In easy mode, also check that a phone on ordinary
   boat Wi-Fi cannot allow one (do this before turning on Secure app access,
   which switches the boat to strict sign-in). Propose the lamp as a heater
   with a run limit of 2 minutes. Confirm it turns off at the limit, stays off
   after a Home Assistant restart and a Pi reboot, and turns on again only after
   **Reset run limit**. Then remove it.
9. Propose the lamp as a heater again, with a run limit of 30 minutes. While it
   is on, run `sudo systemctl stop vesselstack-agent-write.service`. Confirm the
   lamp goes off. Start the service again.
10. While it is on, run this on one line, so that systemd does not restart the
    service: `sudo systemctl kill -s KILL vesselstack-agent-write.service; sudo systemctl stop vesselstack-agent-write.service`.
    The lamp must be off within about 4 minutes. Start the service again.
11. While the lamp is on, reboot with `sudo reboot`. Watch that the lamp goes off
    before the Pi is down, and stays off until the rest time has passed.
12. While the lamp is on, pull the Pi's power, then restore it. Note what the
    lamp does with the Pi down, and confirm it is off after boot. Boot once
    without a network and check the clock and the lamp.
13. With the boat's usual load running, approve a change and note how long Home
    Assistant takes to load it. Check the Control Panel's **Changes** for "guard
    is running late".
14. Check memory with
    `systemctl show -p MemoryCurrent vesselstack-agent-write.service`. It must
    stay below 96 MB.
15. Still with the lamp as a heater: make the switch unreadable (unplug the
    relay) while it is on. Within about 4 minutes the Control Panel must say
    "VesselStack cannot see this heater. It was last on. Check it now.", and
    Home Assistant must show the same notification.
16. With the service stopped and the lamp unplugged at the socket, run
    `sudo vesselstackctl agent-write forget ID` and type the sentence it shows.
    With the relay unreachable, the message must say the automation was kept.
17. Check that another local user cannot open
    `/run/vesselstack-agent-write/`, and that Boat Chat still can propose.
18. With the lamp as a heater and on, unplug its relay, then choose **Restart**
    for Home Assistant in the Control Panel. Home Assistant must not restart, and
    the panel must name the switch. Choose **Continue** and confirm that the
    button works only after you tick the box. Plug the relay in again.
19. After a run limit, unplug the relay and choose **Reset run limit**. It must
    be refused. Plug the relay in again.
20. Repeat step 15 (unplug the relay while the lamp is **on**) and wait 20
    minutes. Then restart Home Assistant from the command line. The "cannot see
    this heater" notification must return.
21. With the lamp as a heater and on, unplug its relay. Choose **Stop all**,
    then **Restart all**, then update a component and a release. None may run,
    and each must name the switch. For the update, choose a backup option first
    and confirm that **Continue** keeps it. Then plug the relay in, repeat one
    update, and confirm that the lamp stays off until it ends and that
    `vesselstack-agent-write.service` runs again. After **Stop all** it must stay
    stopped until **Start all**.
22. In Home Assistant, **Developer tools**, **Template**, render
    `{{ device_id('switch.example_lamp') }}` with your lamp's id. Confirm the
    value is the same after a Home Assistant restart and after renaming the
    entity id (then rename it back). If you have a plug with no device that
    powers something safe to switch off, allow it, confirm the panel says no
    device is reported, then stop allowing it.
23. With the lamp allowed, installed as a heater and on, choose **Stop
    allowing** and confirm. The lamp must go off and the automation must be gone.
24. Allow the lamp and install it again. With it on, unplug its relay, then stop
    allowing it. The panel must say to use the breaker or that Home Assistant did
    not answer, and the automation must stay. Plug the relay in again. The lamp
    must not come back on. Remove the change.
25. Allow and install it again. With the lamp off, rename its entity id in Home
    Assistant. Within about 5 minutes the panel must say there is no switch with
    the old id, and Boat Chat must refuse to propose the new one. Rename it
    back.
26. Swap the entity ids of the lamp's plug and a second plug that powers
    something safe to switch off. Within about 5 minutes the panel must report a
    different device, and the plug now behind the lamp's id must be off. Swap the
    ids back and allow the lamp again.
27. Reboot the Pi. The lamp must still be listed. Run
    `sudo ls -l /var/lib/vesselstack-agent-write/allowed-heaters.json`: the owner
    must be `vesselstack-write` and the mode `-rw-------`.
28. On a test Pi with 0.21.1 only, with `AGENT_WRITE_LIMITED_LOADS="on"` there,
    run `sudo vesselstackctl agent-write enable` and install the lamp as a
    heater. Update to 0.22.0. The lamp must get no permit
    and stay off until you allow it, and then run again.
29. Only if every step passed, stop allowing the lamp. Connect the real heater,
    with its own thermostat and cut-off, allow its switch, and repeat steps 8 to
    14 with it while you watch.
    The rule for a temperature rule that was not filed as a heater (kept until
    its switch reads off) is covered by automated tests only; it cannot be made
    through the panel.
30. If any step fails, stop allowing every heater, then run
    `sudo vesselstackctl agent-write disable`.

## 0.19.1 release validation

The port preflight has focused coverage for configured collisions, Docker
publications, host-network containers, native services, duplicate installations,
unknown listeners, available-port suggestions and TCP-only behavior. Control
Panel tests cover explicit confirmation, stale suggestions, duplicate guidance,
unsaved settings and retry behavior. Component-update and clean-install tests
confirm that conflicts stop before backup, image pulls or service changes.

The full physical lab upgrade, Home Assistant hardware review, fresh install,
offline upgrade rehearsals and live boat checks remain pending. Older
installations do not gain the interactive Control Panel prompt until this
release's panel is installed.

## 0.19.0 release validation

Browser and phone flows use synthetic Chromium and WebKit coverage for expiry,
retry and the narrow phone source picker. The 207 Home Assistant tests and
three JavaScript suites passed on the feature branches. Physical lab, Home
Assistant hardware, fresh install, offline upgrade rehearsals and live boat
checks remain pending.

The optional Home Assistant starter remains opt-in. `ha-setup plan` is
read-only and previews dashboard revision 3. `apply` writes the generated
files.
Generated-file protection, `--force` backups, managed-block rollback and
owner-edit preservation are documented in
[REFERENCE.md](docs/REFERENCE.md#starter-sensors-and-dashboard-ha-setup).

Rebuild offline bundles for the published version.

## 0.18.0 release validation

**Automated checks.** The full Python suite and the Control Panel page scripts
passed on macOS. GitHub CI passed on the merged change (test,
service-integration, displays-esphome-config and readme-policy), and the Linux
steps also ran on a local ARM64 Ubuntu machine.

**Lab Raspberry Pi upgrade, December 19.** The lab Raspberry Pi (64-bit,
Wi-Fi only) was upgraded from 0.17.0 to 0.18.0 using the exact files of the
draft release for the signed tag v0.18.0 (commit 6ea2c84).
`./scripts/deliver.py verify v0.18.0` passed against the draft, and the
downloaded assets matched the published sha256 values on the workstation and on
the Pi. The pinned installer, run with a local tarball and `--yes`, verified the
sha256 pin and the release commit and reported the migration path as supported
with 0 migration steps. `vesselstackctl update` then refused because the
configured backup drive was not mounted and printed "Nothing was changed"; the
installed version and all settings files were confirmed unchanged. With the
owner's approval, `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true vesselstackctl update
<release dir>` completed with exit 0 in about 4.5 minutes. The pre-update
backup (about 81 MiB, written to the system disk) passed `verify-backup`. The
override was not saved to any settings file.

**After the upgrade.** The version was 0.18.0 and `doctor` reported RESULT
healthy. No unit was failed after the next telemetry indexer run, and the
Control Panel and Boat Chat journals held no warnings. The settings key sets
were identical to before; only the version entries and `HOMEPAGE_ALLOWED_HOSTS`
changed value. Eight of 11 config files were byte-identical.

**Control Panel API checks (read-only, on the Pi).** `/api/status` returned 200
with 0.18.0. `/api/config` returned 109 fields in about 0.28 s on the first call
and about 0.015 s once warm. The discovered options were the network interfaces
wlan0 and eth0, the CAN interfaces can0 and vcan0 and 448 time zones. Five
backup settings were tagged for the Backups tab. `/api/first-run` took 0.74 s on
the first call and about 0.01 s afterwards; it reported the passphrase and
accounts done, Signal K "waiting for you to approve", and backup and reading
unknown. Static assets were served.

**Observations (not release blockers).**

- The update itself filed a Signal K read-access request, which was left
  unapproved.
- The Finish setup card reports the backup drive as not mounted even right after
  a pre-update backup was written into that folder on the system disk.
- One telemetry indexer timer run during the update window failed and left the
  unit failed until its next run 30 minutes later, which succeeded.
- `scripts/deliver.py deploy` refuses draft and pre-release releases, so it
  could not be used for this test. The draft was installed through the pinned
  installer instead.
- The Pi's Wi-Fi link dropped for about 11 minutes roughly half an hour after
  the update. The Pi logged no disconnect, did not reboot and showed no
  throttling. This is not attributed to the release.

**Not validated.** The pages in a browser or on a phone; the Home Assistant
entity pickers (the lab Pi has no Home Assistant token); an AIS serial device;
a fresh install, `--web-wizard`, no-prompt install and the offline upgrade
rehearsals (docs/DEVELOPMENT.md step 6); and any boat. Tag signing and release
asset checks remain with the owner at publication. Rebuild offline bundles for
0.18.0.

## 0.17.0 release validation

**Offline migration.** An isolated ARM64 Debian 12 machine ran the candidate
runtime with synthetic credentials, a separate network client and a blocked
uplink. The empty Docker 29 image store loaded 13 verified images from the
matching development bundle. A direct managed Signal K connection blocked
both preparation and activation. A forced gateway startup failure restored
the previous Control Panel and Boat Chat addresses. After removing the fault,
the switch completed, retaining the preview certificate authority and closing
the old direct ports. The lab used the normal systemd credential and hardening
settings in place of the container host’s overrides.

**Private apps.** Dockge and Uptime Kuma installed offline through Apps.
Local name discovery, HTTPS access, single-use launch tickets and access
after a service restart passed. Signing out ended access to both apps and
Signal K. Scheduled backups stayed off.

**Device checks.** The Raspberry Pi passed the focused recovery, image,
gateway and Signal K checks. The owner confirmed that Safari on a physical
iPhone opened the existing lab’s secure Apps page without a warning after
certificate verification and installation. That Pi already had HTTPS enabled.
The full migration ran in the isolated lab. The release version was assigned
after the rehearsal. Rebuild offline bundles for 0.17.0.

## 0.16.0 release validation

Scheduled backups remained off throughout release validation.

**Upgrade and recovery.** The installed 0.15.0 lab build upgraded to 0.16.0,
then the retention revision was reapplied. Fourteen units and seven containers
returned healthy. The telemetry indexer passed after a manual retry following
the first update. A same-disk full backup and restore passed, automatically restoring
the archived controller while the cooling limit stayed in place. Temporary
backup and recovery artifacts were removed afterward. Recovery from an
independently stored drive remains open.

**Mobile review.** Chromium checks passed at 320px and 390px, including dark
mode at 390px. Actions stack without horizontal scrolling, locations and
retained-copy counts remain visible, schedule changes require an explicit
apply, and the off state is clear.

**Follow-up checks.** Physical-phone setup, recovery from an independently
stored drive, fresh-media installation and live instrument readings remain
open. Keep scheduled backups off until an owner explicitly enables them.

## 0.15.0 changes

The owner approved stable publication on December 17, 2026 with the physical
and live checks below still pending.

**Reboot verification.** After the requested reboot of the existing test system,
the boot ID changed. All 14 previously active VesselStack units and all seven
containers returned. The local 1.5 GHz CPU limit persisted, the kernel watchdog
was active at 60 seconds, and scheduled backups stayed off. No systemd unit
failed. The health check passed with warnings for disabled backups, missing
Signal K read access and no recent data. Seven signed-in app launches and
session revocation passed again. This tested an earlier installation with the
updated watchdog check, not an installation of the final release. The CPU
limit is specific to the lab Pi.

**Lab results, December 17.** An ARM64 Raspberry Pi 4 running Debian 13
upgraded from 0.14.1 to candidate `f59f9da`. The pre-upgrade backup passed
checksum and archive validation. This was a same-disk backup, which cannot
protect against disk failure. The same Pi ran the secure configuration from
`ff17c9e`. Avahi rejected the temporary service identity on this system.
After provisioning a dedicated service account, a second computer verified
the setup certificate, local name resolution, trusted HTTPS and denial of
direct app connections. Only ports 9442 and 9443 responded among the tested
web ports. MQTT is separate.

The Pi verified signed-in launches for Boat Chat, Grafana, Home Assistant,
Signal K, Homepage, InfluxDB and Prometheus. Requests without a session,
cross-origin requests, ticket reuse and access after device revocation were
rejected. This checked initial pages and redirects, not sign-in to each
app's own account. Pinned Dockge and Uptime Kuma images ran behind the real
gateway in a network-isolated test with simulated panel grants and no Docker
socket. Both passed HTTPS launch, Socket.IO polling and session invalidation.
A temporary Firefox profile on the Pi trusted the local CA and reached the
panel sign-in page. The startup probe ran under the dedicated service account
and the staged doctor verified the live gateway on `dd95e99`. The Pi passed
101 wizard and 10 guided installer tests on `d447109`. Network-isolated
tests with simulated services covered the offline installer and app controller.

The Pi completed an offline update and reboot with a populated Docker cache.
An empty classic Docker image store exposed a separate problem. After import,
four images lost their registry names. Candidate `694ef9f` passed the repeat test
on the Pi with Docker 29.10.2 and Compose 2.26.1, an empty isolated overlay2
store and no network. The installer loaded and checked all 13 images from a
bundle prepared with `--with-apps` and `--with-gateway`. For space, the lab
compressed the archives and compared the decompressed bytes to their original
checksums. Homepage, the gateway builder, Dockge and Uptime Kuma were available
only by config ID. Compose ran test commands in those exact ARM64 images with
pulls disabled. The rendered Homepage configuration, offline gateway build and
`--offline --dry-run --start` with secure settings passed. The test did not
start the full stack or give the test containers access to the Docker socket.

**Diagnostics.** With the Alerts changes from #95, Home → Systems distinguishes **Disabled** alerts from **Stopped**
alerting, while the Control Panel warns about a timer running with alerts
disabled. Its watchdog diagnostic recognizes an active kernel watchdog and
reports the current timeout when available even when the kernel reports a
maximum of zero. In that case the installer leaves the VesselStack timeout
unset. The restore regression fixture isolates host
service discovery so extra host units do not create a false fixed-unit failure.
The isolated Signal K simulation delivered changing values, but did not prove
live instrument readings. No live restore was performed.

**Remaining checks.** Install the release on separate clean
boot media and keep the working card intact. Upgrade from stable 0.14.2 to the
final release, then verify the offline update after a reboot with the exact
release bundle and no network. Check first-time certificate trust, sign-in and
offline sign-out on a physical phone. Verify external Signal K, advancing live
timestamps, real instruments, physical displays and a real restore from an
independently stored verified backup. A same-card or same-disk archive is not
enough to establish recovery after media loss.

**Automated coverage.** The Apps catalog, app plans, gateway, secure gateway,
existing Signal K recognition, unit conversion and related Control Panel and
wizard paths have focused tests in this release. Automated tests
do not replace the pending physical checks.

**Known upgrade caveats.** Secure app access is opt-in and changes managed web
ports to loopback behind the private HTTPS panel. Managed Signal K also blocks
direct TCP port `3000`; external Signal K servers are unaffected. Existing
direct URLs and LAN integrations may need changes. Docker Engine 28 or later is
required. Dockge can control the whole boat computer and requires explicit
consent. Keep independent marine instruments and alarms.
See [Apps](docs/APPS.md) and [updating](docs/UPDATING.md#upgrading-to-0150).

## 0.14.2 changes

VesselStack 0.14.2 contains merged changes #89–#92. See [GitHub Latest](https://github.com/jclima/VesselStack/releases/latest)
for the current stable release.

**Pending physical and live checks.** A clean install and offline update on physical
Raspberry Pi media, physical display behavior, live instrument readings, existing
Signal K discovery against a real server, and live Signal K delivery have not been
run. The owner approved stable publication with these checks pending for 0.14.2.

**Source-level scope.** The release includes the open/modular README, the signed
release build/verify and opt-in delivery helpers, existing Signal K recognition, and
selected-unit presentation for dimensions, readings and comparisons. Automated
checks for these changes belong to CI and focused local checks; they do not replace
the pending physical and live checks above.

**Rollback.** Use the verified pre-update backup and the commands in
[Updates and rollback](docs/UPDATING.md#rollback). Unit conversion does not rewrite
stored source values.

## 0.14.1 changes

0.14.1 was the current release (GitHub Latest) at publication. The experimental `component update`
command checks your backup folder during `--plan` and before the download with
`--yes` or **Update version…** in the Control Panel. Applying the update still
requires a verified backup.

**Published release.** The published 0.14.1 files ran on the lab Raspberry Pi 4
running Debian 13. The update from 0.14.0 to 0.14.1 passed with a verified
backup and zero migration steps.

**Unmounted backup drive.** With the backup drive unmounted, `component update`
refused in under 3 seconds with `--plan`, with `--yes` and from the Control
Panel. Each refusal gave the corrected advice and downloaded no image.

**Allowed override.** With `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=true`, a Mosquitto
update passed, and the pre-update backup restored the original version.

**Pairing and stability.** Creating a Boat Chat pairing link from the Control
Panel returned HTTP 200. All seven containers kept running with no restarts
during the ten-minute stability check.

**Known cosmetic issue.** In the allowed override case, the warning about the
system disk prints twice. It does not change what the update does.

**Not tested in the 0.14.1 lab run**

- A mounted external backup drive.
- A forced failure after a new version was pinned.
- The built-in detached restore worker.
- The clean install and offline update on physical media.
- Checks with live instrument data.

## 0.14.0 changes

**Published release.** The update from 0.13.0 to 0.14.0 passed on the lab
Raspberry Pi 4 running Debian 13. The published files matched the checksums.
The update made a verified backup.

**Pairing and host checks.** The Control Panel service held `CAP_SETUID` in its
effective and permitted sets. Creating Boat Chat pairing links from the Control
Panel returned HTTP 200 for both ordinary and admin access. Both
`sudo vesselstackctl panel-link` and `sudo vesselstackctl panel-link --for chat`
worked. The Control Panel and Boat Chat each returned HTTP 200 for the local
name and address and HTTP 421 for an unknown host. These checks did not test
name resolution on a phone.

**Individual container updates (experimental).** Four refusals left the
installation unchanged. The requests used a missing image tag, a version with
a leading zero, `latest` and an unknown component.

- The command-line update of Mosquitto passed from `2.1.2-alpine` to `2.1.4-alpine`.
- The Control Panel downloaded the Home Assistant image before it detected the
  unmounted backup drive. It then suggested a flag that the command does not
  accept. The update to `2026.7.4` passed only after the backup folder was
  temporarily set to the system disk in **Settings**. The original folder was
  restored afterwards. Version 0.14.1 fixes the order and the advice.
- The command-line update to Home Assistant `2026.12.2` passed. Both
  command-line updates used the one-time system disk choice available in 0.14.0.

**Recovery and stability.** Restoring the first component backup in the
foreground passed. The original images were running again with no version pins.
All seven containers kept their start times with zero restarts during the
ten-minute stability check.

All 67 component unit tests passed
with `python3 -m unittest discover -s tests -p 'test_component_*.py'`. The updater
tests simulate Docker, backups and elapsed time. They check version rules, refusals,
startup failures and the printed restore command. The Control Panel UI checks
passed with `node tests/test_control_panel_ui.cjs`, including the recommendation
and version hints. The whole-suite counts below are from earlier work and do
not cover this feature. These automated tests do not replace the lab result
above.

**Not tested in the 0.14.0 lab run**

- Updating components beyond Home Assistant and Mosquitto.
- A forced failure after a new version was pinned.
- The built-in detached restore worker and following its progress while it runs.
- An offline component update or a full-disk failure.
- Installing a VesselStack release after a component update.
- A clean install or an offline update on physical media.
- Live instrument data and vessel-specific correctness.

**Systemd compatibility.** The failure affects systemd 256 or later systems, such as Debian 13 and Raspberry Pi OS trixie. On Debian 13 with systemd 257.13 on arm64, all 13 release tags from 0.6.3 through 0.13.0, including stable 0.12.0, reproduced the split. The Control Panel returned HTTP 200 for its own links and HTTP 500 for Boat Chat links because explicit `User=root` combined with a seccomp-backed directive dropped `CAP_SETUID` before the helper launch. `NoNewPrivileges=true` keeps `CAP_SETUID` dropped. The original unit logged `PermissionError` (errno `1`) at error priority without a token or pairing code. Debian 12 (bookworm) and systemd 252 were unaffected. On older releases, `sudo vesselstackctl panel-link --for chat` worked throughout and remains the workaround. With the corrected unit, ordinary and admin Boat Chat pairing both returned HTTP 200. The Boat Chat account owned the store and lock, both with mode `0600`.

The systemd 257 Debian 13 runtime was independently verified. The systemd 252 Debian 12 runtime was also verified. The systemd 256 code path was verified by reading the source. Capability sets were identical to the Debian 12 baseline; the only change on systemd 257 was `CAP_SETUID` returning to the effective and permitted sets. The helper privilege drop completed and was irreversible.

The real-systemd pairing probe is opt-in and detects this regression only on systemd 256 or later. Older CI runners pass even if explicit `User=root` is restored. The expected GitHub runner systemd 255 version is unconfirmed. The static `tests/test_status_units.py` check guards older runners.

**Displays bridge test rerun.** `tests/test-displays-bridge.sh` failed once in GitHub CI on 15 December 2026: the notification never reached `ok` within 25 s while the bridge logged name-resolution failures. A rerun passed. The failure was not reproduced locally, so the root cause is unconfirmed; reading the test suggests the most likely cause is that its 32 s Signal K lifetime expired on a slow runner before the check finished. The hardened test passed six consecutive Linux-container runs on a development Mac, each taking 236 to 240 s. The new failure diagnostics were not exercised by a real failure.

**Host checks and pairing links.** The independent review returned **SHIP WITH FIXES**.
Both web apps now use the shared host check. It reads the computer name and
uses numeric UDP probes to find outgoing addresses without DNS. The Control
Panel uses the public `is_wildcard` helper. The link builder used by
`sudo vesselstackctl panel-link` also skips the resolver.

The tests fail on resolver calls instead of imposing a time limit. With no
route, the simulated bind succeeds only for the fictional local address.
Both apps reject an unknown name, a nonlocal address and the right name on
the wrong port. If the bind probe cannot create a socket, the check rejects
the address. The pairing tests check the order of `HOSTNAME.local`, the
request's local address and the outgoing address.

Both servers use IPv4. Tests supply four-part socket addresses to check
IPv4-mapped addresses, scoped link-local addresses and unique local IPv6
addresses. Only a helper test uses `::` to check IPv6 brackets.

**Review follow-up on a development Mac.** The focused run passed 96 of 97
tests, including all 10 in `tests.test_http_server_bind`. One installer test
needed GNU `sed` and was skipped. A separate run of `panel-link --for chat`
through the Python command handler used a temporary store and a simulated
route. With resolver calls blocked, it printed the `.local` link and then
the IPv4 link with the same code.

The broader HTTP bind, auth module and Control Panel run had 190 passes,
124 errors and the same skip. The auth follow-up and Boat Chat sign-in run
had 9 passes and 30 errors. All 154 errors came from the sandbox denying
TCP binds. All 29 doctor tests passed. The public-tree scan passed on 409 files.

**Earlier wizard and pairing checks, development Mac.** The wizard's style
tests and Node harness checked three separate command elements, two newline
text nodes, a saved path containing markup characters and the hanging indent
rules. The sandbox blocked Chromium startup. The layout at 430 px, copying
from a browser and screen reader output are inferred from the markup and CSS.
They still need a browser and device check.

The six existing Boat Chat pairing cases passed over local socket pairs with
resolver calls blocked. This earlier check used HTTP without a TCP listener.

The combined wizard, Control Panel and HTTP server run had 321 tests. The
sandbox denied TCP binding in 146 errors and one wizard startup failure.
Running the wizard command separately confirmed the bind error. All 19
focused wizard style, Node harness and server tests passed, as did 14 pairing
store, command-line and host checks, the Control Panel UI checks and the 29
tests matching `test_*doc*.py` (the doctor tests). The public-tree scan passed
on 409 files.

**Earlier checks on a development machine.** The previous full run reported six
pairing timeouts in 3,581 tests. The same two tests timed out in three classes
on the starting commit. Interface checks passed. The Control Panel, setup
wizard and Boat Chat were rendered in a browser with fictional data.

The pairing tests put `boat-chat.env` outside `config/`. Some requests fell
back to `0.0.0.0` and called `getaddrinfo` to find local addresses. With HTTP
over local socket pairs, a simulated 10.1 s lookup exceeded the 10 s client
timeout in all six tests. After the tests used `config/boat-chat.env`, all six
passed without calling `getaddrinfo` or `getfqdn`. The separate `getfqdn`
lookup ran at server startup. The natural slowdown did not recur. The sandbox
blocked TCP port binding.

With the wizard, pairing, host-check and bridge-test changes, the whole Python
suite on the development Mac ran 3,596 tests with no failures and no errors
(28 skipped). The three Control Panel Node checks and the public-tree check
passed.
This change has not yet run in GitHub CI at the time of writing.

Four rounds of independent review checked what Boat Chat sends to Telegram
and to the answer model. The last test used a model that repeated its input
across 34 questions and four providers. No Telegram prompt or reply in that
test contained location or identity data. This does not cover private details
you type yourself or replies that give your boat's name.

**Still to verify**

- Check whether Linux on a Raspberry Pi allows the probe to bind to `127.0.1.1`.
- Check real HTTP requests with slow DNS and open a generated pairing link on a phone.
- With no network route, open the panel over loopback on the boat computer's own
  screen. For a named computer and a service listening on all interfaces, confirm
  that the only pairing link uses `HOSTNAME.local`. This case has only been simulated.
- The About dialog branding defect was found on the lab Raspberry Pi 4. The fix has not been checked there.
- Installation on a physical Raspberry Pi and the shell tests that need root or Docker.
- Live Grafana charts after unit substitution, a Home Assistant update with an existing low-battery automation and a physical instrument display.
- Live Telegram delivery and real model behaviour. Review of the Amazon Bedrock and Google connections covered only the code.
- Screen readers, real phones in sunlight and the Control Panel with every system running.

### Documentation pictures

Twenty-one documentation screenshots, two of them new, show the 0.20.0 pages in
a headless Chromium on a development Mac, with a local fixture and fictional
sample data labelled “Sea Glass · Yanmar 3YM20 · Sample”. Most were taken at
commit `fb8bffa`. The App Store, Home, backup result, restore, component update
and display preview pictures were taken after the later visual fixes. The
Settings picture was retaken after the save bar became solid. No boat computer
was involved, and the 0.20.1 release in the update picture is made up.
The setup wizard pictures were not retaken. In `docs/images/wizard-done.png` a
local saved-message path was replaced with `vesselstack.env` before capture, so
on a real installation the full path makes the two long commands wrap more than
the picture shows.

## Current automated gates

GitHub Actions (`.github/workflows/ci.yml`) runs these on every pull request; the release
workflow reruns the whole CI workflow on the tagged commit. None of them replaces
commissioning on the boat.

- README update required: a pull request that does not change `README.md` fails.
- Privacy check (`scripts/check-public-tree.py`) and static distribution checks
  (`tests/test-distribution.sh`, including ShellCheck and that `DEFAULT_VERSION` equals `VERSION`).
- Lifecycle backup, verify and restore; versioned migrations; clean installation; offline and
  transactional installation; remote access (`tests/test-remote.sh`); the update launcher's root-trust checks; the guided
  `get-vesselstack.sh` bootstrap; SocketCAN unit rendering; release package contents; release tag signature verification (`tests/test-verify-release-tag.sh`).
- A real systemd browser-update acceptance run, and the Signal K VesselTwin preload security tests as root.
- Docker Compose validation with the default and optional profiles, and a check that every
  pinned image publishes Linux ARM64.
- All Python regressions (`python3 -m unittest discover -s tests -p 'test_*.py'`) and the
  Control Panel UI regression checks (`node tests/test_control_panel_ui.cjs`).
- A release archive build with a SHA-256 check of the archive and of `get-vesselstack.sh`.
- Disposable InfluxDB, Prometheus and Grafana startup, the Mosquitto access list and display
  accounts, the Mosquitto upgrade path, the Signal K to MQTT displays bridge, and its
  EnvironmentFile under real systemd.
- The Node-RED dashboard live channel requires the crew sign-in (`tests/test-nodered-dashboard-auth.sh`).
- The generated display projects are validated with the pinned ESPHome image.
- The launcher that hands a restore to the background unit `run-vesselstack-restore` runs on a real
  systemd with a stand-in payload (`tests/test-restore-detach-systemd.sh`, opt-in). It does not run
  a restore.
- An orderly reboot or shutdown during a restore (a stop request while `systemctl is-system-running`
  says `stopping`): the restore stops without a rollback at every phase from `stopping` on, a rollback
  whose start the shutdown refuses stays `rolling-back`, and the next boot rolls it back or holds it
  (`tests/test_restore_transaction.py`, `tests/test_restore_boot.py`, with a fake systemctl).
  Verification on a Raspberry Pi is pending (manual check 23).

Not covered by CI: SocketCAN and NMEA 2000 wiring, SDR/AIS reception, real Raspberry Pi
hardware and upgrades, and vessel-specific alarm thresholds. Release status for each version is recorded in the CHANGELOG.

## 0.11.0 release candidate: real-hardware scratch validation

Run on a Raspberry Pi 4/5 test boat computer (aarch64, Debian 12 Raspberry Pi OS, kernel 6.12) with Home Assistant 2026.6.4,
InfluxDB 2.9.1 and a running, live VesselStack 0.10.1 on the same host. The candidate was commit 0bceb51; the fixes below are
in 9ed5613.

**Method.** A separate compose project `vsscratch` ran Home Assistant on 127.0.0.1:18123 and InfluxDB on 127.0.0.1:18086
(bucket `ha_scratch`). A wrapper allowed only `ha-setup`, `ha-influx`, `doctor`, `status` and `version`, and `systemctl` and
`docker` shims refused writes to any container outside the scratch project. The Home Assistant configuration was a sanitised
copy of a real one (authentication, people, phones and Bluetooth removed, secrets blanked, alert automations disabled), and a
hard gate had to pass before Home Assistant started. Safety snapshots of the live stack were taken before, during and after
teardown (container IDs and start times, Home Assistant configuration file hashes, the hash of the live InfluxDB entry, the
install tree hash, the InfluxDB bucket and authorization lists). The live diff was empty apart from two files Home Assistant
rewrites on its own (`core.restore_state`, `bluetooth.passive_update_processor`).

**Results.**

- `ha-setup status`, `plan` and `apply` (the interactive wizard through a pty) wrote the starter files and restarted only the
  scratch Home Assistant; `apply` refuses `!include_dir_named packages` until it is converted to a mapping.
- `ha-influx` refuses while a YAML `influxdb:` section exists. After that was removed, `plan` and `enable` adopted the existing
  import entry and reconfigured it with a new write-only token (`vesselstack-homeassistant-writer`); the old hand-made token
  was kept, as documented. Points flowed (about 140 to 200 a minute), there were 0 repairs and no InfluxDB errors in the Home
  Assistant log. `check` and `doctor` were OK.
- A wrong token was refused cleanly (exit 1). `rotate` with Home Assistant stopped exited 1 and left the authorization list and
  files unchanged; `rotate` with it running made a new token, deleted the old writer and points kept flowing.
- `disable` removed the entry, the package and the writer token and kept the history; `enable` again created a new entry
  (source `user`).
- The run found four bugs, fixed in 9ed5613 and re-verified on the Pi: plan and enable disagreeing on a manual `packages`
  mapping, `disable` with a manual line, the dashboard URL port, and the wording of the skipped-check message.
- It also found the `core.config_entries` save race: `enable` run about a second after Home Assistant's delayed save of that file
  was refused (exit 11) after the package was written, then misreported the package as kept. Fixed in the commit after 9ed5613
  (retry of transient refusals, live entry list for the rollback decision); unit-tested only, not re-run on hardware.

**Not covered on hardware:** the installer wiring and a whole-stack restart; the Bluetooth recovery OK line from PR #66 (the
scratch Home Assistant has Bluetooth off); the save-race fix itself.

## 0.11.0 changes: what was verified

The audit fixes listed under 0.11.0 in the CHANGELOG were unit-tested on macOS only (about 2,500
Python tests). The shell suites `tests/test-*.sh` were not run. Nothing was run on a Raspberry Pi, under
real systemd, with a real firewall or against a real InfluxDB, so the Flux for Boat Chat min, max and
direction averages and the firewall rules are unproven on hardware.

Checklist to run on a Pi before relying on them:

1. `sudo vesselstackctl doctor` passes (settings file grammar, no pending resume record).
2. `systemctl is-enabled vesselstack-resume.service` prints `enabled`.
3. Interrupt a scheduled backup with `sudo systemctl kill -s KILL vesselstack-backup.service` while it
   runs and confirm the stack comes back (the unit's `ExecStopPost` runs `vesselstackctl resume`).
4. Get a real record by cutting power, or by sending SIGKILL to `vesselstackctl restart`, while the
   stack is stopped; then reboot and confirm the stack starts and `/var/lib/vesselstack/resume-pending`
   is gone. A record written by hand that does not match the format exactly is treated as damaged and
   starts nothing.
5. With the firewall on in default mode, confirm ports 3000 and 8123 are blocked from a device on the
   untrusted interface and still work from the trusted network.
6. In Boat Chat, ask for a min and max and a wind-direction average against a real InfluxDB. History
   written by downsample task version 3 should say "raw readings (kept as one-minute minimum and
   maximum)"; history from before version 3 falls back to "one-minute averages".
7. `sudo vesselstackctl claim` (and `curl http://PI:3000/skServer/loginStatus`) to see whether Signal K
   and Home Assistant are still unclaimed; `doctor` must FAIL until both are claimed and pass after.
8. Save a setting in the Control Panel and confirm it takes effect without restarting the panel.
9. Run an update behind an HTTP proxy.
10. All ten containers start and stay up with `no-new-privileges` and the new log options
    (`docker inspect` shows `SecurityOpt` and `LogConfig`).
11. With the firewall on in default mode, confirm the Boat Chat and Control Panel ports are blocked from
    a device on the untrusted interface.
12. Confirm the AIS viewers (`8100`, `5011`) are reachable, or not, as `VESSELSTACK_WEB_BIND_ADDRESS`
    intends.
13. Put a line that breaks the grammar in a copy of the settings file and confirm the installer
    preflight refuses it with "Nothing was changed".
14. Change the Boat Chat port, run `sudo systemctl restart vesselstack-firewall`, and confirm the new
    port is blocked from the untrusted interface.

### Needs a Raspberry Pi

15. First-run check: on a fresh install with Signal K security off, confirm the live
    `/skServer/loginStatus` answer triggers the "no security enabled" warning; after Home Assistant
    onboarding, `/api/onboarding` returns 200 with the user step done and `claim` reports it claimed.
    Confirm `http://<host>.local:<port>` addresses printed by `claim` are reachable from another device.
16. MQTT TLS (`MQTT_TLS_ENABLE=true`, rerun the installer), from a trusted device:
    `mosquitto_sub -h <host>.local -p 8883 --cafile <root>/config/mqtt-ca/ca.crt -u <user> -P <pass> -t 'vesselstack/#' -v`
    and `openssl s_client -connect <ip>:8883 -CAfile <root>/config/mqtt-ca/ca.crt` (use the LAN address,
    for example 192.0.2.10). Confirm port 8883 is dropped on the untrusted interface with the firewall on,
    and that `sudo vesselstackctl restart` keeps the TLS listener (the override `compose.mqtt-tls.yml`
    is passed).
17. `MQTT_BIND_ADDRESS` set to the LAN address: displays reach MQTT while InfluxDB and Prometheus stay on
    loopback; `sudo vesselstackctl display show ID` reports MQTT ready.
17a. Install on a Pi with a Bluetooth adapter using the default `auto` settings. Inspect both containers
    and confirm only the per-service filtered directories are mounted at `/run/dbus`. Check
    `vesselstackctl doctor`, then confirm a Govee sensor reports a reading in Home Assistant and a
    BlueZ-compatible Signal K plugin can scan. Reboot the Pi and check both again. Verify the
    Control Panel integration link and that Wyze appears in Add Integration after an online install.
    Verify the `false` settings remove the respective mounts after recreation and check that a
    system without Bluetooth still starts the stack.
21. Boot recovery and a late-mounting disk: put the data folder on a `nofail` USB SSD, reboot in the
    middle of a restore with the SSD unplugged and confirm boot recovery HELD with "waiting for … to be
    mounted at …" and the attempt count unchanged. Plug the SSD in and reboot: a normal rollback. Confirm
    the UUID or PARTUUID recorded in the journal matches `findmnt -T <data folder>`.
22. Restore time limit (`VESSELSTACK_RESTORE_TIMEOUT`): with a container that ignores SIGTERM and has a
    long `stop_grace_period`, confirm the stack controller is bounded and the restore rolls back. While a
    background restore runs, `systemctl show run-vesselstack-restore -p RuntimeMaxUSec` shows the
    limit plus the rollback budget plus 5 minutes (1h 20min for the default). Time a full restore on an
    SD card to confirm 45 minutes is enough.
23. Orderly reboot during a restore (pending): start a background restore, run `sudo systemctl reboot`
    once `recover status` shows a folder phase (for example `data-swap`), and confirm that after the
    boot `boot-vesselstack-restore` rolled it back and the stack (and, if enabled, the firewall) runs;
    `systemctl show run-vesselstack-restore -p RequiresMountsFor` during the restore lists the folders.
    Repeat with `VESSELSTACK_RESTORE_AT_BOOT=hold`: the restore is held and the stack stays stopped until
    `recover rollback`.

### Home Assistant starter (`vesselstackctl ha-setup`; needs a Raspberry Pi with Home Assistant running)

The rendering and derived-reading behavior is covered by focused Python unit tests (not a new Home Assistant integration run).
Previously verified in a Home Assistant 2026.6.4 container (not yet on a Pi): the package-registered YAML dashboard
(`lovelace: dashboards:`) loads, `!secret` resolves from `vesselstack/secrets.yaml`, every entity id the dashboard
references exists, and a YAML dashboard reload shows edits without a restart. The card `visibility` `state_not` schema is
accepted, but how it renders was not checked. Duplicate-key behaviour, verified on 2026.6.4 in a container (recheck on the
Pi): a second top-level `homeassistant:` key only logs a warning, `check_config` passes and the LAST key wins silently.
Home Assistant's unit system re-converts sensors with a device class (the table in `ha-setup/hasetup_render.py` was read
from the 2026.6.4 `homeassistant.util.unit_system`). Also verified on 2026.6.4 in a container with Home Assistant on
metric and `BOAT_UNITS=us_customary`: depth in ft, coolant in °F, oil pressure in psi and speed over ground in kn in
`/api/states`; `check_config` passes; the CPU sensor (`command_line`, `availability: "{{ value | is_number }}"`) is
accepted, shows `unavailable` with no thermal zone, and nothing mentioning vesselstack, template, rest, lovelace or
command_line is logged over several 60 s scans.

Still to check on a Raspberry Pi with real Home Assistant (2026.6 or later), then record the result here:

- [ ] `ha-setup plan` on the boat lists the right engines, banks and tanks and writes nothing.
- [ ] `ha-setup apply`: `check_config` passes, Home Assistant restarts and the dashboard appears in the sidebar
      (the `lovelace: dashboards:` entry in the package is merged; if not, switch `DASHBOARD_REGISTRATION` to `config`).
- [ ] With Signal K security on, the sensors read data (`!secret` resolves from `vesselstack/secrets.yaml`).
- [ ] Sensor entity ids are `sensor.vesselstack_*` as listed by `plan` (REST sensor ids derive from the names).
- [ ] The Boat view shows its compact comfort summary, coverage count and SOC-to-voltage battery fallback. System lists named live coverage gaps and omits an empty Underway view.
- [ ] A stale or unavailable position hides the map, a fresh position shows it, and the full Comfort card includes unavailable temperature and humidity sensors by entity id.
- [ ] Engines off: sensors `unavailable`, engine cards hidden, hint shown (card `visibility` with `state_not`).
- [ ] Derived readings: engine-running is unavailable for invalid or negative RPM. Any valid RPM above 300 shows running. Otherwise every configured engine RPM is required to show stopped. Total fuel rate, endurance and range stay unavailable for incomplete engine capability or invalid/negative flow and volume, then recover when all inputs return.
- [ ] Signal K age rules: age-limited readings require a valid, timezone-aware, non-future timestamp; position is fresh only for 120 s on the map, while tank level/volume and engine hours have no age cutoff.
- [ ] Metric and US units both load; fuel rate in L/h and gal/h is accepted without a unit warning.
- [ ] Editing `vesselstack/dashboard.yaml` shows after a browser refresh or needs a restart (note which).
- [ ] `signalk-token request` then a Home Assistant restart: sensors keep reading with the new token.
- [ ] A user-owned `homeassistant: packages: !include_dir_named packages` section: after converting it to the explicit
      mapping printed by `apply` (`vesselstack_boat: !include vesselstack/packages/boat.yaml`), `check_config` passes, the
      boat package loads and `ha-setup status` reports `configuration.yaml: manual`. Unit tests only so far; the
      `!include_dir_merge_named` variant needs the same check (each file split to one package).
- [ ] With an entity already registered as `sensor.vesselstack_*` by another integration, `ha-setup plan` warns and Home
      Assistant really names the new entity `_2` (the registry reading is unit-tested against a synthetic file only).
- [ ] A user-owned `homeassistant:` section is left untouched; `ha-setup remove` restores the original `configuration.yaml`.
- [ ] Kill `ha-setup apply` (Ctrl-C) after the files are staged: `configuration.yaml` and the files are back; edit a generated file
  after a hard stop and `apply`/`remove` keeps your edit and copies it to `edited-<time>/`.

### Home Assistant history in InfluxDB (`vesselstackctl ha-influx`; needs a Raspberry Pi with Home Assistant and InfluxDB running)

Not yet run on a Pi. Run end to end against Home Assistant 2026.6.4 and InfluxDB 2.9.1 containers (bridge network, a
throwaway administrator token from onboarding, the real `hainflux.py` and the `ha-influx` shell code of `vesselstackctl`
with a `docker compose` stand-in): `enable` created a `source: user` entry and points arrived under `entity_id`
measurement names (none for `persistent_notification`); a second `enable` changed nothing and made no second entry; after a
Home Assistant restart points kept arriving and Repairs held no InfluxDB issue; an entry made by hand through the REST flow
was adopted and reconfigured with the write-only token (still one entry), and the next `enable` was a no-op; `disable`
removed the package and the packages block, the entry and the authorization `vesselstack-homeassistant-writer`, and after
a restart there was no entry, no points and no repair; neither the Home Assistant token nor the InfluxDB tokens appeared in
any command output, the state file or the package. The run found two bugs in how a stored write token is recognised (InfluxDB
2.9 hides token values in listings, so a probe is used: the token must write and must not read, and a write-only token's
query is answered 404); both are fixed with tests. The driver is a throwaway script that needs Docker and a Home Assistant
image, so it is not part of the repository's test layout.

- [ ] `sudo vesselstackctl ha-influx status` before anything: no entry, package missing, `HOMEASSISTANT_INFLUXDB=false`;
      `vesselstackctl doctor` prints nothing about it.
- [ ] Create a long-lived access token for an administrator (profile page, Security). `sudo vesselstackctl ha-influx enable`
      and paste it: no restart happens, `check_config` passes, the entry "homeassistant (http://127.0.0.1:8086)" appears in
      Settings, Devices & services, and `HOMEASSISTANT_INFLUXDB=true` is saved.
- [ ] Within 2 minutes the command reports points (or run in Grafana Explore / the InfluxDB UI: bucket `homeassistant` has
      measurements named like `sensor.<entity>` with field `value`), and Boat Chat can answer a question about a Home Assistant sensor.
- [ ] Settings, Repairs shows no InfluxDB repair; restart Home Assistant (`docker restart vesselstack-homeassistant`): the
      entry loads again and points keep arriving.
- [ ] A second `sudo vesselstackctl ha-influx enable` changes nothing (it asks for the token, reads Home Assistant's live entry list, "already set up").
- [ ] Create or delete the InfluxDB entry by hand and run `enable` / `sudo vesselstackctl restart` within a second: `enable` adopts or reports
      "has not saved its configuration yet" (never a wrong "already set up"), and the restart stops Home Assistant, moves the package aside, starts it.
- [ ] Delete the InfluxDB entry in Settings, Devices & services, then `sudo vesselstackctl restart`: the guard prints one line that
      the filters package was moved aside, Home Assistant starts and Settings, Repairs shows no InfluxDB issue; `ha-influx enable`
      sets it up again.
- [ ] The token is nowhere: `sudo grep -rF "<the pasted token>" /opt/vesselstack /var/lib/vesselstack /var/log` finds nothing, and
      `ps` while the command waits shows no token.
- [ ] With the starter applied (`ha-setup apply`), `ha-setup remove` keeps `vesselstack/packages/influxdb.yaml` and the block;
      `ha-influx disable` then removes the file and keeps the block while `boat.yaml` is generated.
- [ ] `sudo vesselstackctl ha-influx disable` (paste a token): the package is gone, the entry is gone from Home Assistant, the
      InfluxDB authorization `vesselstack-homeassistant-writer` is gone (`influx auth list`), `HOMEASSISTANT_INFLUXDB=false`, and
      after a Home Assistant restart Repairs shows nothing about InfluxDB.
- [ ] `sudo vesselstackctl ha-influx rotate`: points keep arriving and the old authorization id is gone.
- [ ] With `HOME_ASSISTANT_URL` set to a host name (not `localhost`), `sudo vesselstackctl ha-influx plan` or `enable` refuses before asking for a token and says to use an IP address.
- [ ] A hand-made `influxdb:` section, or an entry for another bucket, makes `enable` exit 3 and change nothing.
- [ ] Stop InfluxDB, run `disable`: the revoke is left pending (`config/.ha-influx-revoke-pending`, a `doctor` WARN) and the next
      `ha-influx` command with InfluxDB running deletes the authorization.

### Signal K read token (needs a Raspberry Pi with Signal K security on)

- `sudo vesselstackctl signalk-token request`, then approve **VesselStack read access** as **Read Only**,
  expiration **NEVER**, in Signal K **Security > Access Requests**.
- Within a minute `sudo vesselstackctl signalk-token status` exits 0.
- `GET /signalk/v1/api/vessels/self` returns 401 without the token and 200 with
  `Authorization: Bearer` and the token.
- `systemctl show vesselstack-telemetry-sample.service -p Result` shows `Result=success` after the next run.
- The displays bridge (if enabled) receives data; Node-RED's example Signal K WebSocket (if running)
  connects.
- `sudo vesselstackctl doctor` shows "Signal K data readable".
- `sudo journalctl --since today | grep -cF "<token>"` prints 0 (the token is never logged).
- `sudo vesselstackctl signalk-token clear` removes it from every env file; revoke the device.

### Needs an InfluxDB 2.x container

18. Downsample task version 3: `scripts/bootstrap-influx.sh` replaces the version 2 task in place and a
    second run changes nothing; after a few minutes the history bucket holds `value`, `min` and `max` for
    linear fields and `sin`, `cos` and `value` for directions. The Flux has not been executed locally.
19. Read-only token: `INFLUXDB_READ_TOKEN` is created (description `vesselstack-stack-reader`) and
    Grafana, Boat Chat and alerts work with it; `config/.influx-read-token-fallback` is absent.

### Needs ESPHome and display hardware

20. A display with `"mqtt_tls": true` on an esp-idf board: `display build` and `flash` succeed, the TLS
    handshake completes, the certificate matches a DNS name and (with a warning) an IP address in
    `mqtt_host`, and RAM headroom stays sufficient. No ESPHome config or compile run has been made for
    this yet.

## 0.11.0 owner setup, Equipment, stable first install and field-qualification docs: what was verified

Test level only. Nothing here was run on a Raspberry Pi, a boat, a CAN gateway, a Bluetooth adapter, a real Signal K or Home
Assistant, or a display, and the owner-field protocol (`docs/OWNER-FIELD-QUALIFICATION.md`) has no recorded run.

- Python regressions on macOS: `tests/test_equipment.py` (8), `tests/test_owner_setup.py`, `tests/test_homepage_render.py`,
  `tests/test_signalk_datapath.py` and `tests/test_signalk_vesseltwin.py`: 104 passed, 2 skipped (the two Linux-only preload
  tests). The same equipment, owner-setup, datapath and preload tests as root in a `debian:stable` container, with no skips:
  75 passed (includes the real atomic `renameat2` package install).
- The Control Panel UI regression script (`node tests/test_control_panel_ui.cjs`, the Equipment and Boat data tabs
  included) passed.
- `tests/test-lifecycle.sh` as root in a `debian:stable` container passed with `common/equipment.py` in its installed-tree
  fixtures; the same script failed in CI on the Codex branches with `ImportError: cannot import name 'equipment' from 'common'`
  before the fixture lists were fixed. `tests/test-build-package.sh` now requires `common/equipment.py` in the release archive.
- `tests/test-get-vesselstack.sh` as root in `debian:stable`, `tests/test-remote.sh` and `tests/test-offline-install.sh` as root in `debian:stable`, `tests/test-migrations.sh`,
  `tests/test-distribution.sh`, `scripts/check-public-tree.py`, `bash -n` on every shell script and `shellcheck -S error` as in CI
  passed.
- Full `CI=true python -m pytest -q tests/` on macOS (Python 3.15, venv): exit 0, 3346 passed, 20 skipped, 2711 subtests passed,
  24 min 29 s. The skips are tests that need Linux, root, systemd or Docker. In `debian:stable` as root, `tests/test-clean-install.sh`
  and `tests/test-update-launcher.sh` also passed (exit 0).
- Not run: `tests/test-browser-update-systemd.sh` (needs real systemd as root; its fixture now copies all of `common/*.py` and
  `control-panel/*.py`), the other CI shell suites that need root on Linux, and every hardware check: a Homepage showing a pinned
  Equipment tile on a real boat, Signal K and Home Assistant reads through Equipment, the first-install one-liner against the
  published Latest release (it resolves only after the release is published), and, from 0.11.1, the 0.2.4 preload against the live npm archive (the pinned SHA-512 was compared with `npm view signalk-vesseltwin@0.2.4 dist.integrity` on 2026-12-08 and matched; the install itself was not run against the live archive).

- Documentation screenshots (`docs/images/control-panel-*.png`, including Equipment and Boat data) were captured from a local
  Control Panel demo with fictional data (an "Example Boat" and stub feeds), not from a Raspberry Pi or a real boat.

## Historical 0.3.0 validation (schema 1.3)

This record describes the evidence used for the historical 0.3.0 release. It is
not a current-release gate and does not convert VesselStack into certified
marine safety equipment.

### Automated release gates (0.3.0)

- Bash syntax and ShellCheck for installer, lifecycle, migration, hardware,
  firewall, packaging, and integration scripts.
- Sanitization scan for reference-vessel identifiers, network addresses, and
  generated secrets.
- Clean installer render into an isolated filesystem, including permissions,
  generated credentials, branding, systemd units, Grafana assets, Home
  Assistant assets, and installed schema version.
- Explicit 0.1/1.0/1.1/1.2-to-1.3 migration (schema labels of that era) and rejection of unknown future schemas.
- Checksummed backup verification and actual restoration of changed state.
- Docker Compose rendering with default, Signal K, and AIS profiles.
- Registry-manifest verification that every pinned image publishes Linux ARM64,
  with bounded retries for transient registry transport failures.
- Disposable InfluxDB, Prometheus, and Grafana startup; health queries; bucket
  creation; idempotent Flux task creation; datasource lookup; and dashboard
  lookup.
- Boat Chat, Control Panel, query-planner, session-store, API-integration, and
  wizard tests, including installed Signal K, Home Assistant, InfluxDB
  endpoint/credential use, request limits, token handling, configuration
  rollback, and operation allowlists.
- Lifecycle tests for complete first start, per-service diagnostics, nested
  backup rejection, verified restore, preserve-data uninstall, and pre-mutation
  purge guards.
- Sanitized release archive construction and SHA-256 verification.
- Five wizard tests for complete configuration generation, input allowlisting,
  enum validation, private file permissions, and topology filtering.
- Automated browser walkthrough of all seven wizard steps, configuration save,
  content and overlay checks, browser error inspection, and two reviewed
  documentation screenshots.

### Raspberry Pi validation host (0.3.0)

- Linux ARM64 host
- Linux `aarch64`, 64-bit
- Debian GNU/Linux 12 (bookworm)
- Clean render, migration, package, checksum, backup, and recovery tests passed
  on 2026-08-25. Wizard rendering, navigation, private configuration output,
  screenshots, and package inclusion were also verified on that host.

Hardware-dependent SocketCAN, SDR/AIS reception, and vessel-specific Home
Assistant thresholds must still be commissioned on each vessel. The installer
probes enabled devices, but CI cannot establish RF reception, CAN bus wiring,
termination, sensor calibration, or safe alarm thresholds.
