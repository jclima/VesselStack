# Boat Chat setup and operations

Purpose: first-run access, settings, telemetry refresh, host metrics, and unit and timezone behavior for Boat Chat. Provider-specific configuration lives in the [Boat Chat provider guide](../boat-chat/README.md).

[Back to README](../README.md) · [Documentation index](README.md)

Open `http://HOST:8765`. Chat requires the access code
(`BOAT_CHAT_ACCESS_TOKEN` in `config/boat-chat.env`) and refuses requests without
it unless `BOAT_CHAT_ALLOW_OPEN=true` is set. The `local` provider returns gathered context without
sending it to an external model. Configure an optional provider in Settings.
Retrieve the admin code (the settings token) locally when needed:

```bash
sudo grep '^BOAT_CHAT_SETTINGS_TOKEN=' \
  /opt/vesselstack/config/boat-chat.env
```

Boat Chat retains the access code and admin code only for the current browser tab;
closing the tab clears them. The web app labels them **Access code** and **Admin code**;
the environment variable names (`BOAT_CHAT_ACCESS_TOKEN`, `BOAT_CHAT_SETTINGS_TOKEN`) are unchanged.

### Easy sign-in (the default)

In easy mode, type the **boat code** or the crew passphrase in the one field. The device
is remembered. Both give crew access only; settings still need the admin code or an admin
device. To change the crew passphrase here, type the current crew passphrase (not the boat
code), or use the admin code. The easiest way to add crew is **Invite crew to Boat Chat** in the Control Panel.
Traffic is plain HTTP and unencrypted. Public addresses are refused. Opening a sign-in link
on a device that is already signed in adds nothing, including admin links: type an admin
code under **Have a pairing code?** instead. Full description, strict mode and rollback:
[Daily use and sign-in modes](CONTROL_PANEL.md#daily-use-and-sign-in-modes).

The other sign-in subsections in this section describe strict mode unless they say otherwise.

### Sign in with a crew passphrase

Instead of typing the access code on every phone, the skipper can choose a **crew passphrase**
(at least 8 characters; separate from the Control Panel passphrase, and the two may not be equal):

```bash
sudo vesselstackctl passphrase set chat      # hidden prompt; --stdin reads one line for scripts
sudo vesselstackctl passphrase status chat
sudo vesselstackctl devices list chat
sudo vesselstackctl devices revoke ID chat   # or: devices revoke-all chat
sudo vesselstackctl passphrase clear chat    # passphrase sign-in off; the access code still works
```

To sign a phone in without typing, make a single-use pairing link and QR code (valid 10 minutes, then it is gone):

```bash
sudo vesselstackctl panel-link --for chat               # access rights
sudo vesselstackctl panel-link --for chat --admin       # also the admin-code rights (settings changes)
```

or use **Pair a phone to Boat Chat** in the Control Panel (Settings, Sign-in). The phone opens the link (or
types the `XXXXX-XXXXX` code under **Have a pairing code?** in Connect) and stays signed in for 30 days. An
admin device passes the admin-code checks, so it can change settings and the passphrase without the code. An admin device is bound to the admin code (`BOAT_CHAT_SETTINGS_TOKEN`) it was paired under (an HMAC-SHA256 under a random key in `auth.json`, not the code itself): it stops being an admin as soon as that code is changed or removed, and `--admin` pairing is refused while no admin code is set. The code used is the one Boat Chat enforces: the Settings-page value first, then `config/boat-chat.env`. Admin devices paired by an earlier release carry the old marker and read as non-admin: pair them again.
Boat Chat only redeems pairings (`POST /api/auth/pair`); it never creates them. Treat the QR code as a
password while it is valid: whoever scans it first gets the device.

You can also set it in Boat Chat under **Settings, Sign-in** (after connecting with the access code).
**Connect** then asks for the passphrase with **Remember this device (30 days)** (otherwise 12 hours);
the access code sits under **Use the access code instead**. Settings, Sign-in lists signed-in devices
with **Sign out**, **Sign out all devices** and a change-passphrase form: changing it needs the current
passphrase, or the admin code, and signs out every other device.

Who may do what: crew (access code or passphrase sign-in) can sign out **only their own device**. Signing out
another device or **all devices**, and setting the **very first** passphrase, need the admin code or an
admin device; the page hides those controls otherwise (`GET /api/auth/devices` reports `admin`). On the
boat, `sudo vesselstackctl passphrase set chat` and `devices revoke-all chat` always work.

**Rotating a token signs out all devices.** Saving a new **Access code** in Settings (or re-running the
installer, or saving it in the Control Panel) revokes every Boat Chat device and waiting pairing link; a
new **Admin code** ends every admin device. Settings reports how many devices were signed out, or the
command to run when that failed. Manually: `sudo vesselstackctl devices revoke-all chat`.

**A note on the lockout.** Boat Chat is reachable from the boat network, so the global brute-force limit is
shared: the 21st wrong passphrase within 15 minutes, from any addresses, pauses passphrase sign-in for
everyone for 15 minutes (or until the service restarts). Pairing codes have a separate budget: the 201st wrong
code within 15 minutes pauses pairing for 15 minutes, so neither can lock out the other. The access code and
admin code are not throttled and keep working. A correct sign-in does not erase an address's own wait.

- The passphrase grants **access only** (what the access code grants). Settings changes still need the
  admin code exactly as before; the access code and admin code keep working unchanged.
- The browser keeps a random device token (local storage when remembered, session storage otherwise; no
  cookies) and sends it as `X-Boat-Chat-Device`. The boat stores only a scrypt hash of the passphrase and
  the SHA-256 of each token in `auth.json` inside Boat Chat's state directory (owned by the service
  user, 0600, written atomically). Each device carries a `role` (`access`).
- Wrong passphrases are limited like the Control Panel's: growing waits after 5 failures from one address
  and a 15-minute pause after 20 failures anywhere (**anyone on the network can trigger this pause**; the
  access code keeps working during it). Attempts are counted atomically when they arrive.
- Passphrase sign-in, and any request carrying a device token, is refused (`421`) unless the `Host` names
  this machine (`localhost`, `127.0.0.1`, `[::1]`, the hostname, `hostname.local`, current interface
  addresses, each with the Boat Chat port). If you use another name (for example a VPN or Tailscale name)
  add it to `BOAT_CHAT_ALLOWED_HOSTS` (comma separated) in `config/boat-chat.env`. Behind a reverse proxy that
  sends no port, list `name:443` or `name:80`. The check covers `/api/auth/*`, requests carrying device
  credentials and, in open mode (no access code), every `/api/*` request; access-code users on other names
  are not affected. Login, passphrase changes and device-authenticated POSTs need a matching `Origin`.
- The Control Panel cannot be checked from Boat Chat's own Settings, so only `vesselstackctl` and the
  Control Panel enforce "different from the other passphrase"; choose different ones. Boat Chat does not
  compare a new crew passphrase with the owner's boat code, because a refusal would reveal the code.
- Plain HTTP on the boat network: the passphrase and device token cross it unencrypted, like the access code.

| Request | What it needs |
|---|---|
| `GET /api/auth/status` | Nothing (reports whether a passphrase is set) |
| `POST /api/auth/login` | Passphrase in the JSON body, plus `Origin` |
| `POST /api/auth/logout`, `GET /api/auth/devices` | Access code or device token |
| `POST /api/auth/devices/revoke` | Your own device id: access code or device token. Any other id, or `all`: the admin code or an admin device (403 otherwise) |
| `POST /api/auth/passphrase` | Current passphrase, or the admin code / an admin device; the very first passphrase needs the admin code or an admin device (403 for access alone). Needs `Origin` |
| Chat, status, insights, maintenance, `GET /api/settings` | Access code **or** `X-Boat-Chat-Device` |

**Install, storage and rollback details:** Boat Chat accepts a separate crew passphrase (at least 8 characters) with
remembered devices: `sudo vesselstackctl passphrase set chat` (or Boat Chat, Settings, Sign-in), `passphrase
status|clear chat`, `devices list|revoke ID|revoke-all chat`. It stores `auth.json` (service user, 0600) in
Boat Chat's state directory and loads the root-owned `common/vesselstack_auth.py` by path (readable by the
service user; if it is missing, passphrase sign-in is simply off). The device token travels in
`X-Boat-Chat-Device`; the passphrase grants access only, so settings still need the admin code, and the
Access code and admin code are unchanged. Passphrase sign-in and device requests require a `Host` naming
this machine (extra names via `BOAT_CHAT_ALLOWED_HOSTS`) and, for login, passphrase changes and device
POSTs, a matching `Origin`. Panel and chat passphrases may not be equal (checked by the CLI and the panel).
When root edits the chat store (CLI or Control Panel), the work runs in a child process that has dropped to the
directory owner's uid/gid, so root never opens or chowns files in the service user's directory; store files
must be regular, single-link files (symlinks and hard links are refused). Rollback: restore a backup made
before the update; the installer refuses downgrades. The store format is unchanged.
Same brute-force limits as the panel, including the global pause anyone on the network can trigger (the
access code still works). **Rollback:** restore a backup made before
the update; the installer refuses downgrades. Older versions ignore `auth.json`.
**Verify:** `sudo vesselstackctl passphrase status chat` and a sign-in from a phone.

Pairing links, rotation, throttle and the other sign-in details that apply to both services are in the
[Control Panel guide: Sign-in reference](CONTROL_PANEL.md#sign-in-reference).

## A tour of the interface

### Open a focused question from the Control Panel

The Control Panel can open Boat Chat directly from a status issue. It translates the issue label to a fixed topic code such as `battery`, `fuel`, `engine`, `wind`, `depth`, `generator`, `water` or `speed`; no telemetry, secret, or owner-entered text is placed in the URL. Boat Chat uses that code to prefill an editable question. Review it and press **Ask** when ready.

On a phone, use the **Home**, **Ask** and **More** navigation at the bottom. **Overview**, trips and settings remain available. Common follow-ups include **What changed overnight?**, **Why did it drop?** and **When was the last full charge?**.

**Operational impact:** direct launch still requires the existing Boat Chat access and secure-network checks. A missing or unavailable app leaves you in the Control Panel so you can repair or start it.

**Verify:** open a status issue from Home, confirm Boat Chat shows an editable question, and verify that no request is sent until **Ask** is pressed.

**Rollback:** restore the prior `control-panel/static/app.js`, `boat-chat/static/app.js`, `boat-chat/static/index.html` and `boat-chat/static/styles.css` files.

Every web answer shows the answer time, reading count and age of the oldest
timed reading. Open **Sources and reading times** for up to eight readings,
their sources and when each was taken. A missing time says **time not reported**.
If the answer used none, you see **No boat readings were used.** A **Latest**
value has a reading time. An **Average** covers a period.

Here is a fictional example. “Answered 12:45. 3 readings, oldest under 1 min ago.”
Open **Sources and reading times** to see plain labels and times in your boat's
time zone. One row might say “House battery charge: 82 % · Signal K · today 12:45”.
Point to a row for the exact source and time.

![Boat Chat Overview with fictional data: 2 things need attention, reading cards with their ages and suggested actions](images/boat-chat-overview.png)

*Overview: the boat's condition, how recent the observations are, what needs attention, and
what you might want to do next. Fictional sample data.*

The header shows **Checking…** while Boat Chat checks the connection.

- **Connected** means Boat Chat can reach the service.
- **Limited data** means some readings are unavailable or out of date.
- **Status outdated** means the last status is over 10 minutes old or its age is unknown.
- **Offline** means Boat Chat cannot reach the service.
- **Unavailable** means the service answered the status check with an error.

On a phone the header leaves out the description line. Controls are at least 44 px to touch and
labels at least 13 px.

**Overview** opens first. It shows only readings you have set up. Expand
“N more readings can be set up.” to see their names. Open **Boat data** in
the Control Panel to set them up.

While the page is visible, Overview checks the boat again every 60 seconds, and when you return
to it. It stops while the page is hidden. Choose **Refresh** to check now. A slow old reply never
replaces a newer one.

If the boat cannot be reached, Overview says **Can't reach your boat**, shows what it knew and
when, marks readings **Last known** and offers **Retry now**. Nothing is shown in green. A reading
set older than 10 minutes is also marked **Last known**.

Overview has one headline, with the list of what needs attention above the reading cards.

| Headline | Meaning |
|---|---|
| **Nothing needs attention** | The only green state: the server reports `all_clear` and the data is no older than 10 minutes. For example, with fictional data, “Based on 8 checks. Updated just now.” |
| **2 things need attention** | Every item in the list is counted, as the Control Panel counts them |
| **Some checks are not reporting** | Something could not be read, readings are old, or no check is reporting |
| **Nothing is being checked yet** | Set up checks first. The server says how |
| **Checking your boat…** | The first check is still running |
| **Boat checks are unavailable** | The server answered with an error |
| **Can't reach your boat** | No answer from the server |

Each row shows what it is and why. **Explain** asks about it when the server supplies a question.
An overdue-job row has **Open jobs**. The colour follows the most severe item: a boat fault
(`warning`) is amber, a notice such as an overdue job is not, and unconfirmed items are neutral.
A warn, alarm or emergency Signal K notification, or a configured bilge check that is `on`, always
needs attention. A notification in the `alert` state, Signal K's mildest, is a notice: it needs
attention, listed after faults and unconfirmed items. **Not reporting** means equipment sent readings
before and has gone quiet. Screen readers hear the headline when it changes, not at every refresh.

The **Battery** card follows these rules, each reading judged by its own time:

- A current charge below 20 % on the primary bank is always a warning, whatever else is missing.
- A charge or voltage that a bank has never reported is left out, as long as that bank has another
  current reading. One that reported before and is now missing or old is unconfirmed.
- If no primary bank is chosen, or the primary bank has never reported a charge, nothing is judged:
  the card shows the values, says neither **Normal** nor anything else, and is not counted as a
  check. On a boat with nothing else to check, the headline is **Nothing is being checked yet**.

If the stored readings are dated ahead of the boat computer's clock, their age is unknown and
nothing is shown as current.

Browser alerts (under **Settings**, only while the page is open) notify when a warning or
unconfirmed item appears or gets worse, not each time a number in it changes.

#### Status fields (`GET /api/status`)

| Field | Meaning |
|---|---|
| `all_clear` | True only when the data is current, `reporting_count` is above 0 and `attention` is empty. Show a clear headline only when this is true |
| `condition` | Fixed headline text: `No reported issues`, `Needs attention`, `Status incomplete` or `Nothing is being checked yet` |
| `attention` | Items, most urgent first, each with `label`, `value`, `reason`, `severity` and often `prompt`. `severity` is `warning` (boat fault), `unknown` (could not be read, or old) or `notice` (overdue maintenance, or a Signal K `alert` notification). Signal K rows also list each notification in `alarms` |
| `reporting_count` | Checks reporting current data: `ok` or `warning` alerts, plus cards whose `tone` is `ok`, `normal` or `warning` other than **Boat** (already an alert) and **Watch mode** (a setting, not a check). 0 when the data is not current. Readable notifications with nothing active are not counted |
| `warning_count`, `unavailable_count`, `notice_count` | Number of `attention` items of each severity |
| `age_seconds`, `observed_at`, `freshness` | Age in seconds and Unix time of the snapshot; `current`, `outdated` or `unavailable`. Both are `null` if there is none; the age is also `null` when the snapshot is dated ahead of the clock |

`reason` can quote a Signal K notification message, so treat it as text, not markup. The Telegram
answer carries only the headline and never the reasons. An alarm or bilge `on` from an outdated
snapshot stays `warning`, and its reason says it was so at the last update.

Open **System status** for details. The checks include **Boat health**,
**Boat watch**, **Engine alarms** and **Weather risk**. Under **What would you like to do?**
you can choose **Prepare for an outing**, **Review my last trip** or **Trips & jobs**.

- **Chat** is the question box. Example questions sit above it. **Answer style** offers Concise,
  Explain, Diagnose and Checklist. **Ask** sends and **Cancel** stops a running request (requests
  time out after 3 minutes). **Options**, beside **Ask**, holds **Answer style** and **Clear**. To
  clear a conversation, press **Clear**, then press **Confirm clear** within 5 seconds. Closing
  the menu cancels. An empty conversation clears at once. When an answer arrives, the page shows its beginning,
  unless you have scrolled elsewhere while waiting.

- **More** holds **Connect** or **Manage connection**, **Trips & jobs**, **Questions**, **About** and
  **Settings**. **Trips & jobs** lists maintenance jobs (overdue first), the
  last trip, nearby vessels and your own position. Each vessel shows the age of its position, with
  **Old** on a stale one. **Your position** shows the age of your own position fix, from the older of
  its latitude and longitude times, with **Old** when it is more than 10 minutes old. It says
  **Position age not reported** when a time is missing, unreadable or in the future. It also shows
  the age of the saved readings. If maintenance records cannot be read, it says so
  instead of showing an empty list. The trip report downloads as `vesselstack-trip-<date>.txt`.
  In version 0.21.1, if Boat Chat cannot read Signal K for AIS, **Trips & jobs** says so in
  one sentence. The technical detail goes to the Boat Chat log
  (`sudo journalctl -u vesselstack-chat.service`), without credentials.
  **Questions** lists what Boat Chat can
  do. Under each answer, **Helpful** records feedback. **Not right** asks
  whether something is missing or wrong, with an optional note.
- **About** keeps the VesselStack safety statement word for word, even when the page title is rendered with
  your boat name.
- **Connect** lets you sign in. If you enter an **Access code**, it stays in
  this browser tab. Choose **Manage connection**, then **Disconnect** to forget it.
- **Settings** (opens only once the current values have loaded) shows Models, Budgets, and the
  settings for each provider. Under **Advanced** are Telegram and the Server section, which has
  the **Access code**, the **Admin code** and a field for a new admin code. If Settings reports
  that an access code is needed, choose **Connect** from the message. Saving sends only the
  fields you changed; blank secret fields keep their saved value.

The route notice says **Answers are written on the boat.** for local providers.
For a hosted provider it says **Answers are written by PROVIDER. Readings leave
the boat. Position is withheld.** Saving a hosted provider asks you to confirm.
Hosted fallback providers are disclosed too. If the answer model is unavailable,
`POST /api/chat` returns HTTP `503`. You can still check the readings and
choose **Retry question**. The failed answer stays out of conversation history.

<img src="images/boat-chat-phone-dark.png" width="430" alt="Boat Chat Overview on a phone in dark mode with fictional readings and the More button">

*On a phone the header collapses to the More button, which opens the menu; the page follows the device's dark mode.*

### Access code, admin code and the API

The **Access code** (`BOAT_CHAT_ACCESS_TOKEN`) gets you in. The **Admin code**
(`BOAT_CHAT_SETTINGS_TOKEN`) is needed to change Settings. Scripts follow the same rules as the
page, exactly:

| Request | What it needs |
|---|---|
| `POST /api/chat`, `/api/feedback`, `/api/session/clear` | Access code in `X-Boat-Chat-Token` |
| `GET /api/status`, `/api/insights`, `POST /api/maintenance`, `/api/maintenance/meter` | Access code in `X-Boat-Chat-Token` |
| `GET /api/agent/proposals/ID` (status of a proposed change; read only) | Access code in `X-Boat-Chat-Token` |
| `POST /api/agent/test` (connection test) | As `POST /api/settings`, and only from the boat computer itself |
| `GET` / `HEAD /api/settings` | Access code in `X-Boat-Chat-Token` or `X-Boat-Chat-Access-Token` |
| `POST /api/settings` | The same access code check, then the admin code: with `BOAT_CHAT_SETTINGS_TOKEN` set, `X-Boat-Chat-Token` must carry it from every address; with none set, only loopback (a `localhost` or `127.0.0.1` Host name) may write |

When the two codes differ, send the access code in `X-Boat-Chat-Access-Token` and the admin code
in `X-Boat-Chat-Token` on the same request. Without the right header the server returns 401
(access) or 403 (admin).

## Setup and operations

Boat Chat rejects oversized or malformed API requests and sends defensive
browser headers. The optional Home Assistant panel is a custom component that
opens Boat Chat; it is not an iframe or a general embedded-dashboard feature.
It also provides deterministic time-window and signal planning, durable local
sessions, answer feedback, selectable response modes, chart-ready evidence,
relative AIS context, recent-trip insights, and a local maintenance tracker.
Telemetry remains in canonical API/cache units; Boat Chat converts the
model-facing context, computed answers, metric cards, and chart labels at the
presentation boundary. Set `BOAT_UNITS=metric` for L/L/h, °C, kPa, hPa, and m;
knots and nautical miles remain unchanged. Switching the preference does not
rewrite stored telemetry or cached summaries. Metric fuel answers prefer stored
litres when available. The cache retains both source and converted values.
Fuel-balance comparisons follow the same preference, including signed rate and
volume differences. Home Assistant history uses the selected entity's reported
source unit for chart values, metric cards, computed answers, and model context;
known source units convert in both directions as needed. Missing or unsupported
source units are left unchanged rather than assumed to be Fahrenheit or feet. This metadata comes
from the current entity state, so historical ranges spanning a change in the
entity's reporting unit need separate review.
History threshold analysis uses the same source-unit metadata as the charts:
for example, 20 °C and 30 °C contain one sample above 25 °C. Explicit query units
are converted to the measurement's source unit; omitted query units follow
`BOAT_UNITS`. Missing, unsupported, or incompatible units omit the threshold
count rather than guessing a conversion. Raw samples and cached values are
unchanged.
Percentage thresholds keep `%` as an explicit unit, including `50%`, `50 %`,
and `50 percent`, so a mixed SOC/voltage question compares only percentage
signals. Implicit barometer thresholds use inHg in US customary mode and hPa
in metric mode; engine-pressure defaults remain psi and kPa. An explicit unit
in the question always overrides these defaults. Mixed-side comparisons use the
port measurement's source unit first, then convert the starboard reading before
they are evaluated.
The interface rate-limits each client and runs at most two chat requests at a
time so slow model calls cannot exhaust the Raspberry Pi.

The installer generates `BOAT_CHAT_ACCESS_TOKEN` (random, preserved on
re-install) and writes it to `config/boat-chat.env`. Chat, feedback, session,
live status, insights, and maintenance endpoints all require it in the
`X-Boat-Chat-Token` header; the web UI asks for the access code through **Connect** and keeps
it only in session storage, and the Telegram bridge sends it automatically. Find
it with:

```bash
sudo grep '^BOAT_CHAT_ACCESS_TOKEN=' /opt/vesselstack/config/boat-chat.env
```

An empty token **fails closed**: all of those endpoints return 401. A reviewed,
trusted installation can opt out by adding `BOAT_CHAT_ALLOW_OPEN=true` to
`config/boat-chat.env`; this key is deliberately not editable from the Settings
page. `BOAT_CHAT_REQUIRE_ACCESS_TOKEN` is retired and does not disable
protection.

### Inline Home Assistant Boat Chat

Version 0.22.1 includes an optional Home Assistant custom component. It adds a
**Boat Chat** item to the Home Assistant sidebar. It is an ask-only panel, not
the full Boat Chat: it asks a question and shows the answer with the readings
used. It has no Settings, maintenance, approvals or device list. It does not
create a second chat service, change ordinary Boat Chat retention, add
approvals, or change what data Boat Chat shares. It requires a Home Assistant
sign-in as well as the boat's own secret. Keep the default
`BOAT_CHAT_ALLOW_OPEN=false`, and do not install this panel in an untrusted Home
Assistant instance.

The panel cannot sign in or ask while a strict sign-out is pending.

**Anyone with access to your Home Assistant who knows the code can use it,
including over remote access to Home Assistant.** Boat Chat sees every request
as coming from the boat computer itself, so its refusal of public addresses in
easy mode does not apply to the panel.

What you enter depends on the boat's [sign-in mode](CONTROL_PANEL.md#daily-use-and-sign-in-modes).
The easy-mode behavior below is included in VesselStack 0.22.0.

**Easy mode.** The panel has one field, **Boat code**, which also accepts the
crew passphrase. The panel sends it once, through Home Assistant, to Boat Chat's
sign-in on the boat computer. Boat Chat returns a sign-in token for an ordinary
(never admin) device, listed in Boat Chat as `Home Assistant: <user name>`. The
browser stores only that token, for that Home Assistant user. The code is not
stored. Other scripts running in Home Assistant in that browser, such as custom
cards, can read the token, as can anyone who can open the browser's storage.

- **Sign out** removes the token from the browser and asks Boat Chat to revoke
  it. If Boat Chat or Home Assistant cannot be reached at that moment, revoke
  the device in Boat Chat or with `sudo vesselstackctl devices list`.
- A revoked or expired token is removed and the panel asks for the code again.
  An outage does not remove it.
- You can use the panel over plain HTTP. The panel then says: easy sign-in is
  not encrypted, and what you type travels in the clear over boat Wi-Fi. That
  also covers the stored token and your Home Assistant sign-in, and any network
  between you and a remote Home Assistant address. Use HTTPS for remote access.
- Each Home Assistant user gets 3 wrong codes. After that, the panel refuses
  that user until nobody has tried to sign in through it for an hour, or Home
  Assistant restarts. This keeps one user below Boat Chat's own backoff, which
  starts at the fifth wrong try from the boat computer and is shared by everyone
  there. Several users guessing wrong together can still reach it, and so can
  wrong tries made directly on the boat computer. Boat Chat's limits are
  unchanged.
- Do not enter the long access code. The panel refuses the installer's
  64-character code; it cannot recognise a custom one.

**Strict mode.** Enter the Boat Chat access code, never the admin code. The
panel keeps it only while it is open. **Lock** clears it, and so does leaving
the panel. The panel sends it only over HTTPS, or over HTTP on the boat computer
itself, so you need HTTPS from any other device.

**Clear** empties the panel and starts a new conversation. It is local only: it
does not delete the chat Boat Chat has already stored.

Boat Chat must stay reachable only from the boat computer or through a setup you
chose for Boat Chat itself. The panel does not need port `8765` opened: the
component always proxies to `127.0.0.1`, port `8765` by default. Never expose
that port to the internet. In strict mode, do not expose it on the boat LAN
either; use the secure HTTPS gateway. The host-network requirement means that
`127.0.0.1` is the boat computer where Home Assistant runs, not a separate
container network namespace.

#### Install the component

Copy the whole `ha-setup/custom_components/vesselstack_boat_chat` folder from
the matching VesselStack release. On the standard Pi installation the source
is `/opt/vesselstack/ha-setup/custom_components/vesselstack_boat_chat` and the
Home Assistant data directory is `/opt/vesselstack-data/homeassistant`, mounted
as `/config` in the Home Assistant container. Do not copy individual files into
an existing component, clobber a folder owned by another package, or run a broad
root copy from an unknown working directory. Refuse the copy if the destination
already exists:

```bash
COMPONENT_DIR=/opt/vesselstack/ha-setup/custom_components/vesselstack_boat_chat
test -f "$COMPONENT_DIR/manifest.json" && test -f "$COMPONENT_DIR/panel.js" && \
sudo docker exec vesselstack-homeassistant mkdir -p /config/custom_components && \
sudo docker exec vesselstack-homeassistant test ! -e /config/custom_components/vesselstack_boat_chat && \
sudo docker exec vesselstack-homeassistant mkdir /config/custom_components/vesselstack_boat_chat && \
sudo docker cp "$COMPONENT_DIR/." vesselstack-homeassistant:/config/custom_components/vesselstack_boat_chat/
```

If the destination exists, stop and compare the two complete folders. This
release's component must not be merged over a different custom component. A
known pilot package may already register the sidebar as `boat-chat`; disable
and remove that old package first, then confirm its folder is gone before
installing `vesselstack_boat_chat`.

Add this top-level block to Home Assistant's `configuration.yaml` without
editing a VesselStack-managed block:

```yaml
vesselstack_boat_chat:
  port: 8765
```

Use Home Assistant's **Check configuration** action before restarting. Confirm
every heater is off, or switch it off at the breaker, before a Home Assistant
restart. Then use the normal Home Assistant **Restart** action. Do not use an
unattended restart while a heater's state is unknown.

After Home Assistant returns, sign in to Home Assistant, open the **Boat Chat**
sidebar item and enter the boat code (easy mode) or the Boat Chat access code
(strict mode) with your first question. The panel does not grant admin access,
and ordinary Boat Chat retention and access rules apply.

**Verify:** ask a read-only question and check the automatically shown
**Readings used** details and observation times. In easy mode, reload the page:
the panel should not ask for the code again. Choose **Sign out**, ask again, and
check that it does. In strict mode, confirm Home Assistant uses HTTPS, or that
you are on the boat computer, and that `ss -ltn` does not show port `8765` on a
public or boat-LAN address. Check Home Assistant logs for a successful custom
component load.

**Update:** this is a manual refresh. Before copying a new release, move the
original complete folder out of `custom_components` to a dated location under
`/opt/vesselstack-data/homeassistant` and confirm the destination is absent. For
example, choose a name that does not already exist, then run:

```bash
OLD=/opt/vesselstack-data/homeassistant/custom_components/vesselstack_boat_chat
NEW=/opt/vesselstack-data/homeassistant/vesselstack_boat_chat.previous-YYYYMMDD
test -d "$OLD" && test ! -e "$NEW" && sudo mv -- "$OLD" "$NEW"
```
Then copy the complete folder from the new release using the conflict check
above, run **Check configuration**, confirm heaters are off, and restart Home
Assistant. Do not overwrite a changed file in place or mix files from two
releases.

**Rollback:** choose **Sign out** in the panel on each browser, or revoke the
`Home Assistant:` devices in Boat Chat. To go back to an earlier copy of the
panel, follow the **Update** steps with its folder. To remove the panel, remove the `vesselstack_boat_chat:` block
and the complete `/config/custom_components/vesselstack_boat_chat` folder, then
run **Check configuration** and restart Home Assistant after confirming heaters
are off. Reinstall the previously verified complete folder only if its release
is still supported. Removing the panel does not delete Boat Chat sessions or
ordinary Boat Chat data.

### Signal K security

When Signal K anonymous reads are off, Boat Chat, the Telegram bot, the telemetry sample and indexer read
with `SIGNALK_READ_TOKEN` from `boat-chat.env`. Without it Boat Chat answers "Signal K requires a read token
(owner: sudo vesselstackctl signalk-token request)" and the telemetry sample skips with exit 0
(`signalk_auth_required`). See [Signal K read token](REFERENCE.md#signal-k-read-token).

## Settings and configuration precedence

The optional alert dispatcher (README, Alerts) reuses the Telegram bot token saved here, sends with `sendMessage` only and never polls, so it does not conflict with the Telegram bridge.

Boat Chat reads two files; both Boat Chat and the Telegram bridge resolve them
the same way (`boat-chat/env_config.py`):

1. **Settings-page overrides** (highest): `$VESSELSTACK_DATA/boat-chat/boat-chat.env`,
   selected by `BOAT_CHAT_ENV`. This is the only settings file the service user
   can write.
2. **Base configuration**: `config/boat-chat.env`, written by the installer and
   Control Panel and loaded by systemd into the environment.

Saving a value on the Settings page that equals the base value stores no
override. Saving a Boat Chat field in the Control Panel removes that key from
the override file so the new value takes effect, and the panel marks any field
that is currently overridden. `GET` and `POST /api/settings` require the access code.
Settings writes also require the admin code (`BOAT_CHAT_SETTINGS_TOKEN`) from any
address; with no admin code they are accepted from loopback only (private-LAN
addresses are not trusted). The access code goes in `X-Boat-Chat-Token`, or, when it
differs from the admin code, in the optional `X-Boat-Chat-Access-Token` header while
`X-Boat-Chat-Token` carries the admin code; `GET`, `HEAD` and `POST` all accept that header.
The access code cannot be cleared through the API (blank or `null` returns 400) unless
`BOAT_CHAT_ALLOW_OPEN=true`; set a new one instead. A new access code or admin code saved
through Settings or the API must have at least 16 characters; a shorter code that is already
saved keeps working, and saving other settings is unaffected. A save that blanks
`BOAT_CHAT_PROVIDER`, `BOAT_CHAT_MODEL`, `BOAT_CHAT_MAX_TOKENS`, `BOAT_CHAT_CONTEXT_CHARS`,
`BOAT_CHAT_HOST` or `BOAT_CHAT_PORT`, or gives an invalid number, returns 400. The
Settings page only opens once the current values have loaded and saves only the fields
you changed. In the Boat Chat Settings dialog, answer length, background information
limit, command wait time and the AWS and Google Cloud regions are choice lists with a
recommended value (1200 tokens, 12000 characters, 120 s) and an **Other…**
choice that reveals the exact number or region; a saved value that is not in the list
shows as **Other…** with the value visible. The settings keys and saved values are
unchanged. The Codex and Claude command paths and the Claude per-answer spending
limit sit under **Advanced**. `TELEGRAM_ALLOWED_CHAT_IDS` is a
secret setting and is never returned by `GET /api/settings`.

Settings updates are serialized and written atomically. Blank secret fields
keep the saved value; an explicit JSON `null` stores an empty override so an
inherited credential cannot reappear. Use the current admin code to
authenticate a save and the separate replacement field to rotate it. The codes
remain in this browser tab's session storage. JSON write requests require
`Content-Type: application/json`; supplied browser origins must match the
request authority.

### Daily token budget

`BOAT_CHAT_DAILY_TOKEN_BUDGET` is optional (whole tokens; empty or `0` turns it off). It caps the tokens
the answer model uses per boat-local day (`BOAT_TIMEZONE`, UTC when unset) across the browser,
Telegram, web search, lookup steps, connection tests and both the primary and fallback provider. Once it is reached no provider is
called until midnight; answers built from local telemetry still work. Usage is what the provider
reports, or an estimate of about 4 characters per token when it reports none. With lookups it is
checked before every step. The last call can overshoot, and two questions answered at the same time
can together pass the budget, because each is recorded when it finishes. The running total is kept in `$BOAT_CHAT_STATE_DIR/memory/chat-budget.json`; a corrupt file
is renamed to `*.corrupt-<time>` and the day restarts at 0. It is a token cap, not a money limit (there
is no price table), and not a security control. Rollback: unset it or set `0`; deleting the file resets
today's count.

### Boat Chat on Telegram

Boat Chat on Telegram is off by default (`TELEGRAM_ENABLE=true` turns it on).
**Telegram answers are less detailed than answers on the boat.** Telegram
receives anything you type in a question as you typed it. Boat Chat sends
your boat's name when you ask which boat it is. Keep private details out of
your questions.

For boat data, the answer model gets only readings from a fixed list that
excludes position. It gets standard labels such as “Battery 1 voltage”, UTC
times, a count of active notifications and whether the boat watch is OK.
Boat Chat keeps position, routes, anchor and watch details, nearby vessels,
MMSI, call sign, document text, conversation history and your own sensor
names out of the model's boat data and Telegram replies. For a follow-up,
Boat Chat can pass along a topic such as battery without the earlier messages.

The bot does not offer `/nearby`. If you type it, you get the location reply.

| What you ask about | What you see |
|---|---|
| Location | “Boat location is available in Boat Chat on the boat.” |
| Trip summary | “Trip summaries are available in Boat Chat on the boat.” |
| Other details that need to stay on the boat | “That is available in Boat Chat on the boat.” |

Replies show the answer time and up to five readings with their times.
If readings are withheld, you see “Some readings are shown only in Boat Chat on the boat.”
If a backup service answers, you see only “A backup answer service was used.”
The bot relays only answers the server has marked for Telegram. If the request
fails or the reply is invalid or unmarked, you see “Boat Chat could not answer your question. Try again shortly.”

See [Telegram setup and commands](../boat-chat/README.md#telegram-bot).

### Sharing boat identity with cloud providers

Boat Chat withholds boat coordinates from hosted models, including a hosted
fallback or Ollama running at an off-boat address. Onboard answers and Ollama
on the same boat computer can use local position readings. A hosted answer
says when Boat Chat withheld location context. Use Boat Chat on the boat for location questions.

In the web app, `BOAT_CHAT_SHARE_IDENTITY` (off by default in Boat Chat Settings) controls
whether hosted models may receive MMSI and call sign. It cannot enable
coordinate sharing. Web search continues to withhold those identifiers.
Boat Chat removes position fields and recognizable coordinates from hosted
requests. Avoid putting private coordinates in questions or notes intended
for hosted models.

## AI services and boat lookups

> [!NOTE]
> This section describes version 0.21.1. It has not been run
> against a real AI service, a Claude CLI, a Raspberry Pi or real boat data. See
> [VALIDATION.md](../VALIDATION.md#0211-ai-services-and-boat-lookups).

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

Boat Chat answers many questions on the boat without an AI service. It works out
fuel, history and maintenance answers itself. Connect an AI service for fuller
answers.

### Connect your AI

Open the Control Panel and choose **Connect your AI**.

1. Choose a service: Claude (Anthropic), ChatGPT models (OpenAI), Grok (xAI),
   OpenRouter, Vercel AI Gateway, Ollama or another compatible service.
2. Choose a model. The list comes from the
   [model catalogue](../boat-chat/model_catalog.json). You can type another ID.
3. Paste an API key. API use is billed separately from a Claude, ChatGPT or Grok
   subscription. Ollama needs no key.
4. Choose **Test connection**. The test sends made-up boat data, never yours. It
   saves nothing. It uses a few tokens, which count against your daily budget.
5. Choose **Save and restart Boat Chat**. The service becomes your main one.
   An answer in progress is interrupted.
6. After a passed test and the restart, the page offers **Turn on boat lookups**.
   Choose **Not now** to leave them off.

In easy sign-in mode the page takes keys from a device signed in on a private network, unencrypted.
In strict mode it takes keys only on the boat computer itself or through the trusted
[secure Control Panel](APPS.md). Boat Chat runs the test. If Boat Chat listens on
a network address, set an admin code first or it refuses the test.

The catalogue records prices and the date they were listed. Some prices are not
confirmed. No model is marked as recommended yet, because none has been tested
with a real account.

- **Operational impact:** your questions and boat data go to the service you
  save. It may charge you. With Anthropic, the output limit is at least 4096
  tokens even with lookups off, so an answer can cost more than **Answer length**
  suggests. Saving restarts Boat Chat. If lookups are on and you
  save a different service or address here, they are turned off.
- **Verify:** ask a question you can check against your instruments, then open
  **Sources and reading times**.
- **Rollback:** in **Settings**, choose **Local** as the primary provider, then
  **Save and apply**.

### Boat lookups

Boat lookups are off by default. They let the AI service ask Boat Chat for
readings while it answers. All 11 lookups are read only. They cover the boat
profile, current readings, history, fuel, engine runs, maintenance, Home
Assistant states and history, nearby vessels, system status and your documents.

Turn them on in one of these places:

- **Connect your AI** in the Control Panel: **Turn on boat lookups**.
- Boat Chat **Settings**, **Boat lookups**: **On, read only**.

The setting is `BOAT_CHAT_AGENT_TOOLS=read`. `propose` adds one thing: the model
can propose an automation that you approve, only while
[approved changes](#approved-home-assistant-changes) are turned on. Otherwise it
only reads. Nothing can change your boat through a lookup.

Lookups work with Anthropic, OpenAI, xAI, OpenRouter, Vercel AI Gateway, Ollama
and compatible services, if the model can use tools. Codex CLI, Claude CLI,
Amazon Bedrock, Google and Local answer without them. Telegram never uses them.

**Agreed service.** Turning lookups on records the service and address of your
main provider in `BOAT_CHAT_AGENT_DESTINATION`. Boat Chat writes it. Do not edit
it. Lookups are **paused** when the service in use is not that one:

- you changed the provider or its address outside **Connect your AI**;
- a backup service is answering;
- an Ollama model changed between local and `cloud`;
- the settings file has lookups on but no agreed service.

A paused question is answered [without lookups](#answers-without-lookups), and
**Sources and reading times** says so. To agree again, choose **Turn on for this
service** on **Connect your AI**. In Boat Chat **Settings**, choose **Off** and
save, then **On, read only** and save. Changing only the model keeps lookups on.

**Turn on for this service** is unavailable while the saved service needs an API
key and none is saved. The page says which key is missing. Paste it and save.
Ollama and other compatible services can be turned on without a key.

**Limits.**

- `BOAT_CHAT_AGENT_MAX_STEPS` is 2 to 6 steps for each question; the default is 6. The last step
  must answer. A step runs at most four lookups.
- While lookups are on, the AI part of one answer has 120 seconds, including a
  backup service and the check of the text described under
  [answers without lookups](#answers-without-lookups). Boat Chat collects the data
  for your question first, outside that time. A single model call has 45 seconds.
  A lookup already running is not cut off, so a service that replies very slowly
  can take an answer past the total.
- The output limit is at least 4096 tokens, even if **Answer length** is lower.
- Each step sends the instructions and earlier results again. One question can
  use several times the tokens of an answer without lookups.
- Answers that use lookups do not search the web.

- **Operational impact:** more data leaves the boat and each question can cost
  more. Set a [daily token budget](#daily-token-budget).
- **Verify:** with a hosted service, ask “what Home Assistant cameras do I
  have?”. **Sources and reading times** lists what was looked up.
- **Rollback:** choose **Turn off boat lookups** on **Connect your AI**, or
  choose **Off** in Settings. This also clears the agreed service.

### What leaves the boat with lookups

A hosted service is any service that is not on the boat computer. An Ollama model
whose tag ends in `cloud` is hosted too. It can receive:

- your question, earlier messages, any answer Boat Chat worked out itself, and
  your time zone and local times;
- your boat's make, model, size and equipment list;
- instrument readings and history, and maintenance tasks;
- Home Assistant names, values and history;
- counts of AIS vessels, how many are out of date, and how many are under 1,
  1 to 5 and over 5 nautical miles away;
- system status and passages from your documents.

Boat Chat adds nearby vessels' names and distances on the boat, under **Sources
and reading times**. They are not sent with lookups.

Before sending, Boat Chat withholds:

- positions and coordinates it recognises, including degrees and minutes such as
  `12 20.7 N 45 40.7 W`;
- Home Assistant `device_tracker`, `person`, `zone`, `sun` and `weather` items,
  and anything with a latitude;
- items whose name or ID mentions sun, sunrise, sunset, dawn, dusk, moonrise,
  moonset, moon times, geocoded, address, nearest, time zone, tide or destination;
- items whose name or ID mentions SSID, BSSID, a Wi-Fi or network name, a Wi-Fi
  connection, a hotspot, an access point, a MAC address, or a local, private,
  LAN, public, external or WAN IP address, and entities whose state is an IP or
  MAC address;
- IP and MAC addresses and `*.ts.net` names in any text, including your question,
  earlier turns and names. A MAC address is also found as twelve hex digits
  (with a letter and a digit, or after a label such as “MAC”) or joined by `_`,
  and a local IP address joined by `_` or `-`. An entity whose ID holds one is
  given a stand-in ID. Four numbers right after `version` or `v` are kept
  unless they are a local, loopback, link-local or shared carrier-grade NAT
  address (as Tailscale uses). Other
  four-part numbers are withheld, even when they are a version or a section
  number;
- Home Assistant IDs that contain `closest`, `nearby`, `mmsi`, `cpa` or `ais`;
- your boat's name, MMSI and call sign, unless you chose to
  [share them](#sharing-boat-identity-with-cloud-providers). A name of two or
  more words and at least 10 letters is also found with its words joined and a
  plural or short ending, such as `ExampleLantern5G`. Shorter and one-word names
  joined to other text are not;
- the MMSI numbers of other vessels that AIS reports now, whatever you share;
- the names of your Home Assistant zones and places, and your home port and
  registration, where they appear in text. Each part set off by a comma, slash or
  bracket counts too;
- in text such as notes, task titles and Home Assistant states: distances and
  bearings in lines about other vessels, clock times in lines about sunrise,
  sunset, dawn, dusk or moon times, and time zone names;
- earlier exchanges that look like they are about other vessels.

The last filter is broad. A word such as “vessel”, “target” or “bearing” can
withhold an exchange that had nothing to do with another boat.

Filtering has two steps. First, the whole text is matched as it stands and only
what is found is replaced. Second, text that holds a written-out escape (`\u00e9`,
`\n`, `\x41`, `&#65;`, `&Eacute;`, `&deg;`, `%41`) or a character that does not
show (a zero-width space, a control character, a no-break space) is decoded and
read again, with those characters gone and with them as spaces. With them gone, a
match counts only where each end is a word boundary or a place where one was
taken out, so a boat called “Sol” does not hide “Solar”. If either reading shows
a private value, the whole string is replaced with `[withheld]`: that excerpt,
that chat turn or that reading. In your Boat Chat instructions only the lines
that hold it are replaced, up to three together. The same happens when escapes
are nested too deeply to read. The selectors, joiners and keycap marks of emoji
are not treated as hidden. Nor does a number merely beside a no-break or thin
space withhold the string, but the string is still withheld if a private value or
position can be read across the space. Where an escape or another hidden
character is present, no exception applies in the second step: a public
four-part number after `version` withholds the string, and a power reading such
as `1,200 W` is read once more as a position, so only the reading is removed
unless something private is found too. A reading written directly after a
written-out break such as `\n` can still withhold the string.

Boat names (yours, AIS targets and places) are also found with accents, `ß` or
ligatures spelt out. Your name, AIS names, call signs, MMSIs and the boat's known
position are found with a line break or tab inside them, and IP and MAC addresses
with one after a dot, colon, underscore or hyphen.

Positions are recognised in these forms, in either order, on one line or the next:

- signed decimal degrees, with a point or a comma;
- degrees with a hemisphere letter before or after; with two decimals or fewer and
  a comma between, or the letter first, the letters must be capitals;
- degrees and minutes, with or without seconds or a degree mark, and joined by
  hyphens (`48-07.4N`, `48-07-24N`);
- NMEA `ddmm.m` with a paired N/S and E/W value; a lone half needs `ddmm.mm` N or
  S, or `dddmm.mm` E or W, in capitals;
- latitude and longitude labels, keys and XML elements, a label above its value,
  and “latitude is”, “of”, “at” or “(” before the number;
- `geo:` addresses and common map links, including `!1d` to `!4d`, `#map=`,
  `centerx:`/`centery:` and `cp=a~b`;
- plus codes, and Maidenhead squares that are labelled as such.

A half with a label or a hemisphere letter takes a bare signed partner with it,
across at most two line breaks. A number equal to the boat's known position is
withheld on its own.

Everyday marks (`&amp;`, `&nbsp;`, `%20`, a Windows path, a byte-order mark at the
start of a file) can get a whole passage or message withheld when it also holds
something that looks private, such as a four-part version number, and such a
passage may not be found by search. A power figure such as `1,200 W` may be
withheld from ordinary text or a looked-up document passage; a reading looked up
in its own field is not affected. Numbers that look like addresses are removed.
With very large document folders, answers can be slower.

Some limits: a value disguised in another way (hidden characters used to break it
up, letters glued to it, look-alike letters, spelling it out, other encodings such
as Base64) can pass, and so can a name
hidden by two different invisible characters used differently before and inside
it. Positions are not recognised as whole degrees without a mark, `4807N`,
`x:`/`y:` keys, halves split by `|`, bare number columns in tables (unless they
equal the known position), unlabelled grid squares, UTM and other grids, or
words. Degrees, minutes and seconds separated by spaces with the longitude first,
and a lone longitude such as `75-12.5 W` or `7512.50 W`, are not recognised. A
hyphenated position directly after a word or dash keeps its first half. A position other than the boat's own broken inside a number by a line
break, and an IPv6 address or `*.ts.net` name broken by one, can pass. So can an
address broken twice or broken before its separator.

A figure such as `1,200 W` reads like a west longitude. It is kept as power only
where 0.22.0 kept it: in your Boat Chat instructions and in lookup results, with
an ordinary space or none, unless it equals the boat's known position or a
latitude is beside it. So a west longitude under 10 degrees written that way can
pass there, although a looked-up document passage that holds a hidden character or
written-out mark can lose it. In a question, an earlier turn, other text in an answer without
lookups and in Telegram, the figure is withheld, and only the figure. A looked-up
reading with its unit in a field of its own is not affected.
Some over-hiding remains: short lists such as `[1,2.5]` or `1,2,3`, two numbers
such as `3.5/1`, a commit ID of twelve hex digits, and from 10,000 up a power
figure written with a comma, such as `12,345 W`, are withheld from free text. A
reading with its unit in a field of its own stays.

An entity that may not be sent cannot be read or used in a proposal by guessing
its ID: the reply is the same as for an ID that does not exist.

A search of Home Assistant names matches only the text that could be sent. So does
a search of your documents: passages are filtered first, then matched and ranked
by their words. The boat facts file is not searched for a hosted service; the
boat overview lookup gives the fields that may be sent.

Sun times or distances that you type in your question or in `BOAT_CHAT_AGENT.md`
are sent. Solar output with its times can hint at sunrise and sunset, and so at
a rough position.

**No filter catches everything.** Names, messages and document text can still
hold places, vessel names and personal details. A boat named with an ordinary
word, such as Port, is not removed. If Boat Chat cannot read the sources it needs
to check text, most lookups refuse. If Signal K asks for a login, run
`sudo vesselstackctl signalk-token request` and approve the request in Signal K.

Ollama on the boat computer keeps everything on board and is not filtered.

### Answers without lookups

<!-- The full description of the answer-only path. Other pages link here. The consent text in
control-panel/static/index.html (#ai-lookups-explain) also states it: change both together. -->

With lookups off, lookups paused, a backup service you have not agreed to, or a
model that cannot use lookups, Boat Chat sends a summary of the data it
collected for your question. When the service is hosted, the summary is filtered
with the [rules for lookups](#what-leaves-the-boat-with-lookups). That covers
every hosted service, including an Ollama service on another computer and an
Ollama model whose tag ends in `cloud`.

It can receive:

- your question, earlier messages, any answer Boat Chat worked out itself, and
  your time zone and local times;
- your boat's facts, type, size and equipment list;
- instrument readings and history, maintenance tasks, Home Assistant readings and
  passages from your documents;
- forecast values from Home Assistant for an outing question;
- counts of AIS vessels, how many are out of date, and how many are under 1,
  1 to 5 and over 5 nautical miles away.

Boat Chat also removes your boat's home port and registration fields.

Nearby vessels' names and distances are added on the boat, under **Sources and
reading times**, which lists only readings that passed the filter. Questions that
Boat Chat answers itself, without an AI service, are unchanged.

If Home Assistant or Signal K cannot be read, Boat Chat cannot check the text. It
then sends your question, the kind of question and your equipment list, with no
readings, documents or earlier messages, and **Sources and reading times** says
that some boat data was not sent. If Signal K asks for a login, run
`sudo vesselstackctl signalk-token request` and approve the request in Signal K.

**No filter catches everything.** A boat named with an ordinary word, such as
Port, is not removed. Names, places and details written inside notes, documents
or messages can slip through, especially a place that Home Assistant does not
know. To keep everything on board, choose **Local**, or Ollama on the boat
computer with a model whose tag does not end in `cloud`. Those are not filtered.

An OpenAI answer without lookups still searches the web if
`BOAT_CHAT_WEB_SEARCH=true`, including while lookups are paused. Your boat's
name, MMSI and call sign are then withheld even if you chose to share them.

- **Operational impact:** hosted answers about nearby vessels, places and weather
  are less specific. Each question to a hosted service also reads Home Assistant
  and Signal K to check the text. It reads them at the same time and waits at most
  8 seconds, after it has collected the data for your question. A source that
  timed out is not asked again for 60 seconds and counts as unreadable until
  then. Nothing read for the check is kept for a later question.
- **Verify:** with a hosted service and lookups off, ask “explain which AIS
  vessels are nearby”. The model is given counts, and **Sources and reading times** lists the vessels as not
  sent.
- **Rollback:** [restore the verified pre-update backup](UPDATING.md#rollback);
  the installer refuses downgrades. The older release sends vessel names and more
  detail to hosted services again. To stay private, choose **Local** instead.

### Maintenance schedule and engine hours

Add tasks in Boat Chat under **Trips & jobs**. Open **Engine hours and service
interval (optional)** to add an engine, an interval in engine hours or days, when
it was last done, or the hours it is due at. **Edit** changes a saved task. For an
engine whose hours do not come live from Signal K, the same page asks for its hour
meter reading.

Ask “when is my next engine maintenance?” Boat Chat answers from your tasks
without an AI service. A task is **due soon** within 25 engine hours or 14 days.

Engine hours come from the first of these that exists:

1. Signal K `runTime` for the engine.
2. The last value Boat Chat saw from Signal K.
3. Your own hour-meter reading, entered in **Trips & jobs**, plus recorded running after
   that day. The answer calls this an estimate.

If Signal K reports more than 1 h less than before, Boat Chat keeps the last good
value and shows both. Enter your meter reading to settle which is right. A
reading dated on or after the drop settles it.

Ticking a task that has an interval records the service and keeps it open. Boat
Chat asks for the engine hours if it has no current reading. Ticking a one-off
task closes it, as before.

- **Operational impact:** the first start adds columns and a table to the chat
  database. A maintenance question now reads your schedule, not service health.
- **Verify:** add a fictional task, then ask when your next maintenance is.
- **Rollback:** [restore the verified pre-update backup](UPDATING.md#rollback);
  the installer refuses downgrades. Engines, intervals and hour-meter readings
  added after the backup are not in the restored data. On the older release,
  ticking a task you had set to repeat closes it for good.

### Fuel periods

| You ask for | Boat Chat uses |
|---|---|
| “past week”, “this past week” | the last 7 days |
| “past month”, “this past month” | the last 30 days |
| “past year”, “this past year” | the last 365 days |
| “last month” | the previous calendar month |
| “this month” | the calendar month so far |

- **Operational impact:** “this month” and “last month” fuel economy used to
  cover 365 days. Those answers change.
- **Verify:** ask for fuel economy for last month and check the dates shown.
- **Rollback:** [restore the verified pre-update backup](UPDATING.md#rollback);
  the installer refuses downgrades.

## Approved Home Assistant changes

> [!WARNING]
> **No heater is allowed until you choose it** under
> [Allowed heaters](#allowed-heaters). None of this was tested on a real heater
> or switch, a Raspberry Pi or an installed Home Assistant. Do the
> [owner checklist](../VALIDATION.md#approved-changes-owner-checklist) with a
> lamp first.
>
> - After the update to 0.22.0, an existing heater automation gets no permit
>   until you allow its heater. **Do not rely on it for frost protection.**
> - If VesselStack's write service stops, a heater it runs should turn off within
>   about 4 minutes, if Home Assistant is running. Check that it has. **You get
>   no heat.**
> - If Home Assistant or the Pi is down, nothing here can switch a heater off.
> - A heater needs its own thermostat and over-temperature cut-off.
> - Set the relay's power-on state to **off**. Otherwise a power cut can leave
>   the heater on when power returns.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

Boat Chat can propose one Home Assistant automation in an answer. You read it in
the Control Panel and approve it there. Off by default, and available in version 0.21.1. Allowed heaters, the heater holds, `confirm-off` and the removal of misfiled temperature rules described below are new in 0.22.0.

### What it can and cannot change

It can add one kind of automation: a switch turns on when one sensor reading
stays below a value, and off above a higher value. VesselStack writes the
automation itself from checked values. No model text goes into it except the
short name.

It cannot:

- approve, reject, remove, reset or allow anything from Boat Chat, Telegram or a model;
- turn anything on itself. The write service's only switching call is
  `switch.turn_off`;
- edit or delete your own automations, dashboards or settings;
- use pumps, engine, fuel, gas, navigation, radio, alarm, lock, charger,
  inverter, battery, medical and other listed loads. Names are how these are
  recognised, so a badly named switch can get through. You confirm what the
  switch powers when you approve.

### What leaves the boat

A proposal uses boat lookups. See
[what leaves the boat with lookups](#what-leaves-the-boat-with-lookups). The
model is told a proposal's id, status and expiry. The card goes to your screen.

### Turn changes on

1. In Home Assistant, make a long-lived access token for an **administrator**.
2. Give Boat Chat a token from a user who is **not** an administrator.
3. In the Control Panel, on the secure page or the boat computer, open
   **Connect your AI**, then **Changes**. Paste the token and choose **Save
   token**. Or run `sudo vesselstackctl agent-write token`.
4. Choose **Turn on changes**, or run `sudo vesselstackctl agent-write enable`.
5. Set boat lookups to **Propose changes** (`BOAT_CHAT_AGENT_TOOLS=propose`).
   The Control Panel does this when you turn changes on there and lookups are
   already on.

The administrator token is read only by the write service. It is kept in
`/var/lib/vesselstack/agent-write/ha-token`, readable by root only. It is not
shown again, not written to a settings file or log, and not in backups.

Turning on is refused when there is no token, Home Assistant is not on the boat
computer, Boat Chat holds an administrator token, or the Boat Chat user is in the
`docker`, `lxd`, `incus` or `disk` group. A user in `sudo` gets a warning.

Home Assistant rewrites `automations.yaml` when it saves and can drop your
comments and layout. Turning changes on keeps one copy first:
`/opt/vesselstack-data/homeassistant/automations.yaml.before-vesselstack`. It is
never overwritten. To restore it, turn changes off, copy it over
`automations.yaml` with `sudo cp -p`, and restart Home Assistant. You lose every
automation change made since the copy.

Home Assistant must be 2024.10 or newer and `configuration.yaml` must include
`automations.yaml`.

### Allowed heaters

New in 0.22.0. **No heater is allowed by default**, on a new install or an
upgrade. Boat Chat can propose a heater automation only for a switch you have
allowed, and you still approve each automation. Fuel-burning heaters are always
refused. An allowed switch cannot have another kind of rule.

VesselStack screens the switch's id and name when you allow it, when Boat Chat
proposes and when you approve. Fuel names written as one word or spaced out
(also beside another single letter), and common fuel-heater makes, are refused
too. A name list cannot be complete, and
screening cannot prove what a switch powers. A refused switch that is not a
heater, such as "Wood shop light", can be renamed (its name and entity id). A
rename made later is not screened while the automation runs.

**Allow a heater.** Do the lamp checks first.

1. Use [Secure app access](APPS.md), or open the Control Panel in a browser on
   the boat computer. In easy mode, a device on ordinary boat Wi-Fi is refused.
   Turning on Secure app access switches the boat to strict sign-in. An SSH
   tunnel or a program on the boat computer counts as local, but still needs
   sign-in and the code.
2. Open **Connect your AI**, then **Changes**. Under **Allowed heaters**, choose
   **Allow a heater** and pick the switch. It must read `on` or `off`.
3. Tick all three statements:
   - This switch powers only an electric heater. Nothing on it burns diesel,
     propane, gas, paraffin or any other fuel.
   - The heater has its own thermostat and its own over-temperature cut-off.
     Both work without VesselStack.
   - The heater is safe to lose power at any moment, and the relay's power-on
     state is set to off.
4. Enter your Control Panel passphrase (the boat code in easy mode). Choose
   **Allow this heater**.

You can allow 12 heaters. VesselStack still guards at most 3 heater automations.
There is no command for this.

If the panel gets no reply, check the list. A late allow can still take effect.
Stop allowing the switch if you do not want it.

**Allowing again resumes an existing automation** for that switch, even one you
edited in Home Assistant, which VesselStack has not checked. Check it there
first. A run limit or restore hold still needs **Reset run limit**, which is
refused until the heater is allowed.

**Stop allowing.** Choose **Stop allowing** and confirm. It needs no passphrase,
but follows the same connection rule as other changes: in easy mode a signed-in
device on a private network, in strict mode the secure panel or the boat
computer. If it is refused or unconfirmed, use the breaker. Changes must be on
to see the list. It can take up to a minute. A proposal waiting for that heater
is rejected. If the panel gets no reply, check the list and check the heater.

| What the panel says | What it means | What to do |
|---|---|---|
| "is no longer allowed." | No automation was removed. **The heater was not switched off and may be on.** | Check the heater. |
| "The heater is off and its automation was removed." | The switch was read `off`. | Nothing. |
| "the heater did not confirm off" | The automation stays. While its write service can reach Home Assistant, VesselStack tries to switch it off. | Switch it off at the breaker. Then remove the change. If the relay then has no power, use [`forget ID`](#when-an-automation-cannot-be-removed). |
| "Its automation was changed in Home Assistant" | VesselStack left it there and gives it no permit. | Check the heater. Delete the automation in Home Assistant, then remove it in **Changes**. |
| "Home Assistant did not answer" | The automation may still be there, with no permit. While its write service can reach Home Assistant, VesselStack tries to switch the heater off. | Check the heater now. Look at **Changes** again later. |
| "Its automation is being worked on" | It was not removed. It gets no permit. | Check the heater. Remove the automation in **Changes**. |
| "could not check its automation" | The heater is not allowed, and nothing more is known. | Check the heater now. |
| "that could not be saved" | It is not allowed for now, but may be allowed again after the write service restarts. | Check the disk, then stop allowing it again. |

**Heaters that wait, are held or have changed.** A permit is what lets a heater
automation run. VesselStack compares the switch's Home Assistant device with the
one recorded when you allowed it. It does this after each start of the write
service and about every 5 minutes. With no good check in the last 15 minutes,
the heater gets no permit.

- **Waiting** ("Allowed, but not confirmed yet"): no permit until Home Assistant
  confirms the device.
- **Held** ("Home Assistant did not confirm this is the same device"): not
  allowed until the recorded device is reported again. While its write service
  can reach Home Assistant, VesselStack tries to switch off a heater that has an
  automation.
- **Changed** (a different device): no longer allowed until you check what it
  powers and allow it again. While an automation exists for that switch id,
  VesselStack tries to switch off the **new** device while its write service can
  reach Home Assistant.
- **Not found**: you renamed or removed the switch. Stop allowing the old id and
  allow the new one. An automation that names the old id cannot switch the
  renamed switch, so check the heater yourself.

A plug moved to another appliance cannot be detected. For a switch with no device
in Home Assistant, a move of its id to another switch with no device cannot be
detected either.

**The list and backups.** The list is not in backups. It survives a restore on
the same computer, turning changes off and on, a rollback, and uninstall without
`--purge-data`. A restore on another computer starts with an empty list. After a
rollback and a later update, heaters you allowed before are allowed again. A list
that cannot be read allows nothing: check every heater and allow each again.

- **Operational impact:** existing heater automations get no permit until you
  allow their heaters. The old `AGENT_WRITE_LIMITED_LOADS` setting has no effect.
- **Verify:** the [owner checklist](../VALIDATION.md#approved-changes-owner-checklist),
  with a lamp.
- **Rollback:** restore the verified pre-update backup, as in
  [Rollback](UPDATING.md#rollback). 0.21.1 uses the old setting again and ignores
  the list.

### Propose and approve

Ask in Boat Chat, for example "turn on the cabin heater below 40 F, off above
45 F, at most 2 hours". The card in the chat shows the change. A value that none
of your recent messages gives is named in the card itself, in the chat and in the
Control Panel: **Boat Chat reports that you did not give: ... Check it before you
approve.** It is part of what you approve. The comparison is simple and can miss
or wrongly mark a value, so read every number.

In **Changes**, read the card, tick the statement about the switch and approve.
A heater's switch must be under [Allowed heaters](#allowed-heaters), and approving it also needs
your Control Panel passphrase (the boat code in easy mode). In easy mode a
device signed in on a private network can approve over unencrypted HTTP; in strict mode approval
needs the secure panel or the boat computer. Any device paired to the
Control Panel is an administrator and can approve.

A proposal expires after 15 minutes. If the sensor, switch or their names change,
or the reading crosses a threshold, you must read and approve again. At most 5
proposals can wait, 20 can be made in an hour, one switch can have one change and
3 heaters can be guarded.

### How the automation behaves

- It waits 5 minutes below the value by default (0 to 120).
- A switch that is not a heater starts only when the reading **crosses** the
  value. If it is already below when you approve, it waits until the reading has
  risen and dropped again. After a Home Assistant restart or a sensor dropout it
  can switch on once the reading has been below for the wait, without rising
  first.
- **Any rule on a temperature sensor is a heater**, whatever the switch is
  called. A temperature sensor is one whose unit is a spelling of °F, °C or K,
  whose class is temperature, or whose entity id or name has a word that ends in
  `temp` or `temps` (such as `cabintemp`) or contains `temperature`,
  `thermometer` or `thermostat`. The spelling `celcius` counts as a unit of
  temperature. A heater is accepted only with a sensor that
  reports °F or °C. A heater must turn off at 86 °F (30 °C) or below, turn on at
  32 °F (0 °C) or above, and leave a gap of 2 °F (1 °C) or more. Sensors named
  for a fridge, freezer, outdoors, engine, coolant, exhaust, water or battery are
  refused.
- A heater runs at most N minutes at a time (1 to 1440). **After 5 minutes off,
  the count starts again**, so this is not a daily limit. A run that reaches N
  gets no permit until you choose **Reset run limit** and give your passphrase.
  While its write service can reach Home Assistant, VesselStack tries to switch
  it off. Switching it on by hand counts too. The reset reads the switch first
  and is refused unless it reads `off`. If it reads anything else, or Home
  Assistant does not answer, check the heater or use the breaker, then try again
  when the switch reads off. A reset never clears a heater alarm.
- After a heater turns off, its automation does not turn it on again for at least
  7 minutes (longer if the wait
  before turning on is longer). **If you switch it off by hand it can come back
  on after that.** To keep it off, remove the automation or use the breaker.
- If the sensor's unit changes, or it stops being a temperature sensor, the
  heater gets no permit and VesselStack sends it off. Remove the change and propose
  it again.
- **A heater that cannot be seen.** If it was on when last read and then reads
  neither on nor off for 3 minutes (renamed, removed, unplugged or Home Assistant
  not answering), VesselStack says "VesselStack cannot see this heater. It was
  last on. Check it now." in the Control Panel, the chat card and, when Home
  Assistant takes it, a notification. While its write service can reach Home
  Assistant, it tries to switch the heater off. An open panel shows and
  clears this without a reload. When the heater is seen again, the service takes
  the notification back.
- **If you cut its power at the breaker and the relay has none**, it cannot read
  `off` and this stays. To end it, run `sudo vesselstackctl agent-write forget ID`.
  The Control Panel shows that command with the ID.
- While a heater cannot be seen, or did not switch off, the notification is sent
  again every 15 minutes, and after Home Assistant comes back (at most once every
  5 minutes for that).
- The service notes when you edit its automation in Home Assistant.
- A heater is told to turn off when the reading is above the value, the sensor is
  unavailable or has not reported for 30 minutes, the run limit is used up, its
  automation is off, it is not allowed, or the write service stops. After a
  service crash this can take about 4 minutes. Check the switch or the heater if
  it matters.
- If Home Assistant rejects the token, the service stops asking. Heaters should
  turn off within about 4 minutes. Check them, and enter a new token.

### Remove a change and turn changes off

- A rule on a temperature sensor that was not filed as a heater is removed. Its
  switch is turned off first, and nothing is deleted until the switch reads
  `off`. Until then the automation and the change stay, VesselStack tries to
  switch it off while its write service can reach Home Assistant, a Home
  Assistant notification names the switch (again every 15 minutes), the card shows it in red, and Stop, Restart and updates are held as
  for a heater. Switch it off at the breaker. The removal finishes by itself
  once the switch reads `off`. If the relay then has no power, or you turned
  changes off, use `forget ID`. The tick covers one action only. Turning changes
  off and uninstalling do not wait for this switch, and nothing sends off
  afterwards. So before you uninstall, cut the power at the breaker and use
  `forget ID`, or delete the automation in Home Assistant yourself afterwards.
  One you edited in Home Assistant is kept, and VesselStack tries to switch its
  switch off while its write service can reach Home Assistant. It tells you.
  Delete it in Home Assistant, then remove it in **Changes**.
- When a release change, removing Home Assistant, turning changes off or
  uninstalling is refused because of a heater, the message lists each ID and
  switch.
- **Remove** one change in **Changes**. A heater is switched off and confirmed off
  first. If it does not confirm off, the automation stays: switch it off at the
  breaker. An automation you edited in Home Assistant is left alone. Removing a
  change does not stop allowing its heater.
- **Turn off changes**, or `sudo vesselstackctl agent-write disable`, removes
  every heater automation, then turns the service off. Automations for other
  switches stay in Home Assistant and are listed. The list of allowed heaters is
  kept.
- Setting boat lookups to **On, read only** or **Off** only stops new proposals.
  Applied automations keep running.

### When an automation cannot be removed

For a switch that is gone, a heater that never confirms off, a damaged proposal
list or a Home Assistant that will not come back. **First cut the power at the
breaker.** Then, on the boat computer:

```bash
sudo vesselstackctl agent-write forget ID
```

It asks you to type one sentence exactly and records it. For a heater it then
tells the switch to turn off and reads it. The automation is deleted only if the
switch reads `off`. Otherwise it is **kept**, and the message says so. Without a
permit, a kept automation tells the switch to turn off whenever it reads on,
while Home Assistant is running and the automation is enabled and unchanged.
Delete it only after the heater is removed or confirmed off. The change is
released from VesselStack either way. Without a terminal it does nothing unless
you pass `--statement "..."` with the same sentence. The ID is in the warning or
refusal you were given. There is no button for this in the Control Panel and
Boat Chat cannot ask for it.

If the proposal list itself is damaged, run
`sudo vesselstackctl agent-write forget --damaged-store`. One altered or
unreadable record is enough. The list is moved aside, not deleted. Each heater
automation is deleted only if the switch named in it reads `off`. Any other
automation with a VesselStack ID is kept and listed, including one whose
description you changed. Check each one in Home Assistant. A list that only has
an unfinished journal, or is briefly busy, is not treated as damaged. Run limits
and history start again from nothing.

**Verify:** `sudo vesselstackctl agent-write status`, and check Home Assistant's
automation list. **Roll back:** there is none; propose the change again.

### Stop, backup, restore, update and uninstall

- Stopping the write service says when a heater did not confirm off: an error in
  its log, a notification, exit status 3, and a warning from `vesselstackctl`
  with the switch to turn off at the breaker. Backup, update and stop go on after
  the warning. `component remove homeassistant` is refused while a heater change
  exists.
- After a restore, every heater gets no permit until you reset it, because a
  backup cannot know how long it had run. The card says "This came back from a
  backup. VesselStack gives it no permit and, while its write service can reach
  Home Assistant, tries to switch it off until you reset it. Check the heater."
  Its switch must also be under [Allowed heaters](#allowed-heaters); that list
  is not in backups.
- If the proposal list inside a backup is damaged, the restore sets it aside,
  warns and goes on with an empty list. Heater automations found in Home
  Assistant get no permit. Review them there and check those heaters.
- After turning changes off or uninstalling, **revoke the administrator token in
  Home Assistant** (your profile, Security). Uninstall deletes the token file.
- Only root and the Boat Chat user's group can reach the service's socket.
- From version 0.22.0, these Control Panel actions first stop the write
  service and check every heater:
  - **Stop** and **Restart** for Home Assistant, also from **Containers**;
  - **Stop all** and **Restart all**;
  - every update: **Back up & install**, update from a folder, and **Update
    version…** for any component, because its backup stops Home Assistant too.
- If you never turned changes on (the write service does not run and it has no
  proposal list), nothing is checked.
- If a heater is not confirmed off, or that cannot be told, the action does not
  run. The write service runs again (one that is turned off, for example after a
  restore, stays off) and the panel names the switches. A backup drive that was
  mounted for an update stays mounted. Check the heater or switch it off at the
  breaker. Then choose **Continue**, tick "I have checked this heater, or
  switched it off at the breaker." and confirm. The tick counts for that one
  request, and your backup choice is sent again.
- After a passed check the write service stays stopped until the action is over,
  so it gives no heater a permit until the action ends. For a
  component update that includes the download. The service then runs again if it
  ran before and is still turned on. A service that is turned off is never
  started. After a successful **Stop all** it stays stopped. If the Control
  Panel or the Pi stops midway, the service starts at the next boot.
- **Backup**, **Apply saved settings**, **Reinstall & start**, **Start all**,
  **Start** for Home Assistant, adding or removing a component, turning secure
  app access on, **Restore** on the Backups page and the command line are not
  held. They can stop or recreate Home Assistant and only warn.
- `vesselstackctl` and the Control Panel's Home Assistant buttons stop the write
  service before they stop or recreate Home Assistant. Stopping the container any
  other way, for example with `docker stop`, skips this: a heater that is on
  stays on until Home Assistant is back.
- Backups include the proposal list, never the token. **After a restore changes
  are off.** Enter the token again if it is missing and turn changes on again.
  Waiting proposals expire. Applied ones are looked up again.
- While a heater change exists, `vesselstackctl update` and restore refuse a
  release that has no write service. Turn changes off first. Running an older
  `install.sh` yourself is not blocked.
- Uninstall removes heater automations first and stops if a heater does not
  confirm off. Other automations stay. `--purge-data` also removes the proposal
  list, the list of allowed heaters, the token and the service user.

### Commands and exit codes

| Command | Exit codes |
|---|---|
| `sudo vesselstackctl agent-write status [--json]` | 0, or 2 for wrong usage |
| `sudo vesselstackctl agent-write token [--stdin]` | 3 not an administrator token, 4 Home Assistant unreachable, 5 bad format |
| `sudo vesselstackctl agent-write enable` | 10 no token or token refused, 11 Home Assistant not on this computer, 12 Boat Chat holds an administrator token, 13 Boat Chat user in a root-level group, 14 Home Assistant unreachable |
| `sudo vesselstackctl agent-write confirm-off` | 40 a heater is not confirmed off, or that cannot be told; the write service is then started again, unless it is turned off |
| `sudo vesselstackctl agent-write disable` | 20 a heater did not confirm off, 21 Home Assistant or the service unreachable |

For all of them: 0 done, 1 failed, 2 wrong usage. All but `status` can also
exit 75: another VesselStack operation is running.

### Limits

- An ordinary (non-administrator) Home Assistant user token can still switch
  devices and turn automations off. No model tool can.
- Automations without an `id` are not checked for use of the same switch, and
  automations that use a device, area, label, scene or script are not checked.
- **Names are not proof of what a switch powers or what a sensor measures.**
- A welded relay, or a sensor that reads wrong, is not detected.
- The run count restarts after 5 minutes off.
- A relay's power-on state must be off.
- If the Pi or Home Assistant is down, nothing runs and nothing can switch off.
- With Home Assistant down, approval and removal are refused.
- A sensor that reports only when its value changes can look stale after 30
  minutes and get a heater told to turn off.
- **Operational impact:** one more service (`vesselstack-agent-write.service`,
  at most 96 MB) and writes to `automations.yaml` when you approve or remove.
- **Verify:** `sudo vesselstackctl agent-write status` and `sudo vesselstackctl
  doctor`, then the [owner checklist](../VALIDATION.md#approved-changes-owner-checklist),
  with a lamp before any heater.
- **Rollback:** set lookups to **On, read only**, remove each change, then turn
  changes off.

## Connect your own AI app

> [!NOTE]
> Unreleased. Claude Code 2.1.358 and Codex CLI 0.172.0 connected to the server
> on a development Mac, with a stand-in for Boat Chat and made-up data, and
> listed the tools. Neither has asked for a reading. A real Pi, a real tailnet
> and a real heater are untried.

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

### What it does and what it does not do

You can ask about your boat from **Claude Code** or **Codex CLI** on your own
computer. It is off by default. The app asks the boat for readings, history,
maintenance and passages from your documents. If you allow it, the app can also
propose one kind of automation, which changes nothing until you approve it.

Claude Desktop, ChatGPT and websites are not supported. The app cannot switch
anything, approve anything or edit your dashboards. This is separate from the
Claude CLI and Codex CLI providers that answer inside Boat Chat: those do not
use [boat lookups](#boat-lookups).

### What a connected app receives

What the app looks up leaves the boat. It goes to the app, and from there to the
AI company it uses, under your account: Anthropic for Claude Code, OpenAI for
Codex CLI. That company's terms and data retention apply. Nothing sent can be
taken back.

A connected app is treated as a hosted AI service. The 0.22.1 privacy filter
applies: Boat Chat removes the positions and other details it recognises. Read
[what leaves the boat with lookups](#what-leaves-the-boat-with-lookups). No
filter catches everything: disguised values and unrecognised formats can pass
(see the [limits](../CHANGELOG.md#limits)). Nearby vessels are sent as counts
only. What you type into the app goes straight to its company and is not
filtered.

Turning connected apps on is its own agreement. It does not wait for the service
you agreed for Boat Chat's own lookups.

### Before you start

- **Boat lookups must be on.** Read only is enough to ask questions. Proposals
  need **Propose changes**, and [Changes](#turn-changes-on) turned on. You do not need an AI service saved in Boat Chat.
  You can turn lookups on while you turn connected apps on.
- **Tailscale.** The boat and your computer must be in the same tailnet, with
  **HTTPS Certificates** enabled in the Tailscale admin console. On the boat run
  `sudo vesselstackctl remote enable`.
- **Without Tailscale**, use `--local` on the command line. The address then
  works only on the boat computer itself, so the AI app has to run there.
- **For the Control Panel**, set a Control Panel passphrase (the boat code in
  easy sign-in mode). Turning on and adding an app need
  [Secure app access](APPS.md) or a browser on the boat computer. Ordinary boat
  Wi-Fi is refused, also in easy mode. Turning on Secure app access switches the
  boat to strict sign-in.

### Turn on connected apps

In the Control Panel:

1. Open **Connect your AI** and find **Your own AI app**.
2. If it is shown, tick **Also turn on Boat lookups (needed for connected apps)**.
3. Type your passphrase in **Control Panel passphrase, to turn on or change
   access**. In easy mode the label says **Boat code**.
4. Choose **Read only**. Choose **Let apps propose changes** only if you need
   proposals.
5. Wait for **On, read only.** and the **Address**. This can take a few minutes.

The Control Panel publishes the address on your tailnet. Only the command line
can start it with `--local`.

Or on the boat computer:

```bash
sudo vesselstackctl agent-mcp enable --with-lookups
sudo vesselstackctl agent-mcp status
```

Add `--propose` to allow proposals, and `--local` to keep it on the boat
computer. Without `--with-lookups`, your Boat lookups setting stays as it is.

Turning lookups on this way agrees to nothing for Boat Chat's own AI service. It
stays paused for lookups until you agree there. Going from read only to propose
keeps an agreement you already gave.

The address is published with Tailscale on port 8791, to your tailnet only. It
is never published to the internet.

- **Operational impact:** one more small service runs, port 8791 is used on the
  boat computer, and data leaves the boat when an app asks.
- **Verify:** `sudo vesselstackctl agent-mcp status` shows the mode, the lookups,
  the address and the apps with a working key.
- **Rollback:** choose **Turn off**, or run
  `sudo vesselstackctl agent-mcp disable`. Before you go back to an older
  release, run `sudo vesselstackctl agent-mcp disable` and then
  `sudo vesselstackctl agent client revoke --all`. See
  [going back](#go-back-to-an-older-release).

### Add an app

Give each computer and app its own key. You can have eight working keys.

1. In **Your own AI app**, under **Add an app**, type a **Name, such as laptop**.
2. Choose how long **Its key lasts**: 90 days (default), 30 days or 365 days.
3. Type your passphrase and choose **Add app**.
4. The key is shown **once**. Use **Copy the key** and keep it in your password
   manager.

Or on the boat computer:

```bash
sudo vesselstackctl agent client add NAME --days 90
```

Then, in a macOS or Linux terminal on the computer that runs the AI app, run this
line. Paste the key and press Enter. Nothing shows, and the key stays out of your
shell history.

```bash
read -rs VESSELSTACK_MCP_TOKEN && export VESSELSTACK_MCP_TOKEN
```

In the same terminal, run the command for your app. Use the commands the product
shows, which already hold your boat's address. They look like this, with
`ADDRESS` standing for that address:

```bash
claude mcp add --transport http --scope user vesselstack ADDRESS --header 'Authorization: Bearer ${VESSELSTACK_MCP_TOKEN}'
codex mcp add vesselstack --url ADDRESS --bearer-token-env-var VESSELSTACK_MCP_TOKEN
```

Keep the single quotes in the Claude Code command. They keep the variable's name,
not the key, in the command and the app's settings. Start the app from that
terminal. It reads the key from `VESSELSTACK_MCP_TOKEN` each time it starts, so
run the `read` line again in a new terminal. Then ask "What is the boat's system
status?". Choose **Hide the key** when you are done.

### Four questions to try

Check each answer against your instruments and records. An answer should say when
its readings were taken. The app writes the answer, so it can be wrong.

**"How much fuel did we use last month?"** The fuel lookup works from recorded
history. "Last month" means the previous calendar month; "this past month" means
the last 30 days. With no recorded data for the period, there is no total.

**"When is the next engine maintenance due?"** The lookup reads the
[maintenance schedule](#maintenance-schedule-and-engine-hours) you entered in
VesselStack. With no schedule it says so. Without engine hours, or a recent
running rate, it may give one answer by hours and another by date.

**"How do I add a camera to my dashboard?"** The app can list your Home Assistant
camera entities and search your documents. It gets no pictures, and no lookup can
change a dashboard. The steps come from the AI's general knowledge. Check them
against the Home Assistant documentation and do them yourself.

**"Make a heater automation: on below 40 °F, off above 45 °F, at most 2 hours."**
At most this makes a proposal. It is refused unless all of these are true:

- apps may propose changes, Boat lookups is **Propose changes**, and
  [Changes is turned on](#turn-changes-on);
- the switch is under [Allowed heaters](#allowed-heaters). **No heater is allowed
  by default**, and fuel-burning heaters are always refused;
- the sensor's own unit is used, because nothing is converted;
- you give the off value and the longest run time.

> [!WARNING]
> **Never rely on this for frost protection.** Read
> [approved changes](#approved-home-assistant-changes) before you allow a heater.

### Approving what an app proposes

A proposal changes nothing until you approve it. Open **Connect your AI**, then
**Changes**, read the card, tick the statement about the switch and choose
**Approve**. In strict mode, use the secure Control Panel or the boat computer.
In easy mode you can also use a signed-in device on the boat network. A heater
also needs your passphrase.

The card names its source as `Connected app: NAME`. Boat Chat does not see what
you typed into the app. So the card says **Boat Chat reports that you did not
give** the values, even when you did. Read every number.

A proposal expires after 15 minutes. One made while you are away will usually
expire before you can approve it. Ask again when you are back.

### Stay safe

- Keep the app's own permission prompts on. The app may be able to run commands
  on your computer.
- Commands the AI app runs can probably read the key, which is one more reason
  to keep permission prompts on.
- Sensor names, messages and document text from your boat are sent to the AI.
  Text in them can mislead it.
- Use **Read only** unless you need proposals.
- If a laptop or a key is lost, **remove the app** at once. Turning off is not
  enough, because keys are kept and work again when you turn it on. Also remove a
  lost computer from your Tailscale admin console.

### Remove an app or turn connected apps off

**Remove.** In **Your own AI app**, choose **Remove** beside the app, or
**Remove all apps** and **Yes, remove all**. Its next request is refused. On the
boat computer:

```bash
sudo vesselstackctl agent client list
sudo vesselstackctl agent client revoke NAME
sudo vesselstackctl agent client revoke --all
```

Removing does not wait for another VesselStack task, in the Control Panel or with
these commands. If the list of apps cannot be saved, for example on a full disk,
the message says whether the keys still work and what to do. **Remove all apps**
may then block every key without rewriting the list: no key works and none can be
added. Free some space, then run `sudo vesselstackctl agent client revoke --all`.

**Turn off.** Choose **Turn off**, or run
`sudo vesselstackctl agent-mcp disable`. The address is removed. Keys are kept.
Boat lookups stays on; change it under **Connect your AI** if you do not want it.

These also remove every key: switching to strict sign-in (also when the installer
switches), changing or clearing the Control Panel passphrase or boat code, a
restore (which also leaves connected apps off) and uninstall. Changing only Boat Chat's own crew passphrase removes
nothing. Backups never hold keys. `sudo vesselstackctl remote disable` removes
the tailnet address.

**Before you move the boat to another Tailscale account,** turn connected apps
off first.

**If the address cannot be confirmed gone,** access is off and port 8791 stays
held, so no other program can take the address. Connect Tailscale first with
`sudo tailscale up`, because the command below fails offline. While the boat is
offline, access stays off and the port stays held, and turning off finishes once
Tailscale is connected. Then finish with:

```bash
sudo tailscale serve --https=8791 off
sudo vesselstackctl agent-mcp disable
```

If the command names another step, follow what it prints.

**Uninstall stops in that case.** The keys are already deleted and nothing else
is removed. Finish with the two commands above and run
`sudo vesselstackctl uninstall` again, with the same options. Or remove Tailscale
completely with `sudo apt-get purge tailscale`, including its saved state in
`/var/lib/tailscale`, and run uninstall again.

### Fix problems with a connected app

Start on the boat computer:

```bash
sudo vesselstackctl agent-mcp status
sudo vesselstackctl doctor
sudo vesselstackctl logs mcp
```

`status` prints a **Problem** line with the command to run when it finds one.

| What you see | What to do |
|---|---|
| "That token is not accepted." | The key was removed or has expired, or the app was started without `VESSELSTACK_MCP_TOKEN`. Run the `read` line again, or add the app again. |
| "Too many requests. Try again in a minute." | Wait a minute. |
| "This app has used its 600 requests in 24 hours. Try again later." | Wait. Requests free up again 24 hours after they were made. |
| Codex: "Environment variable VESSELSTACK_MCP_TOKEN ... is not set" | Codex was started in a terminal without the key. Run the `read` line there, then start Codex from that terminal. |
| "The boat's clock looks wrong." when you add an app, or keys refused because of the boat's clock | Choose **Remove all apps**, then add each app again. |
| "Too many proposals. Try again later." | Wait. All apps share this limit, and refused proposals count. |
| "The boat is busy with other lookups." | Ask again shortly, or ask one thing at a time. |
| "Boat lookups are turned off on this boat." | Turn lookups on. An app that is starting may only report that it cannot connect. |
| "Boat Chat is not running" or "Boat Chat did not answer." | Check Boat Chat in the Control Panel. |
| "Changes are not turned on on this boat." | [Turn changes on](#turn-changes-on), or keep to questions. |
| "The proposal may have been sent." | Look in **Changes** before you ask again. |
| "Sign-in is being reset on the boat." | Try again shortly. |
| "This address is not allowed." | The boat's tailnet name may have changed. See below. |
| "Connected apps are off." | Turn connected apps on before you add one. |

**Limits.** Each app can make 30 requests a minute and 600 a day, counting the
requests it makes to connect. All apps together can make 60 lookups a minute, two
at a time. A lookup has 30 seconds. All apps together can make 3 proposals in 15
minutes and 6 in an hour. A time-out or `busy` on two lookups at once can mean the
Pi is slow.

**A renamed tailnet name.** Run `sudo vesselstackctl agent-mcp enable` again,
with `--propose` if you use proposals. It removes the old address and publishes
the new one. Then point each app at the new address. If Tailscale will not remove
the old one, rename the machine back in the Tailscale admin console, run
`sudo vesselstackctl agent-mcp disable`, then rename it again.

The boat keeps a short access log of times, app ids, lookup names and whether
they worked. It holds no questions, results or keys.

### Go back to an older release

**Before** you install or restore an older release, run these two commands, in
this order:

```bash
sudo vesselstackctl agent-mcp disable
sudo vesselstackctl agent client revoke --all
```

An older release does not know about connected apps or their keys. It cannot
remove the tailnet address or stop the service that holds port 8791. Changing
the passphrase or uninstalling there would not remove the keys, and they would
work again after a later upgrade until they expire.

If you have already gone back, connect Tailscale (`sudo tailscale up`), because
the next command fails offline. Then run `sudo tailscale serve --https=8791 off`,
and then
`sudo systemctl disable --now vesselstack-agent-mcp.socket vesselstack-agent-mcp.service`.
After you upgrade again, run `sudo vesselstackctl agent client revoke --all`.

### Not tested yet

Claude Code 2.1.358 and Codex CLI 0.172.0 connected to the server on a
development Mac, with a stand-in for Boat Chat and made-up data, and listed the
tools. Neither has asked for a reading. A real Pi, a real tailnet and a real
heater are untried. The tests use stand-ins and fictional data.
For your first real try, follow the
[field check](MCP-FIELD-CHECK.md).

## Automatic telemetry refresh

`TELEMETRY_INDEXER_ENABLE=true` controls two schedules. The sample timer gathers
current telemetry and power observations five minutes after the previous run
finishes. The history timer refreshes retained summaries every thirty minutes.
The jobs have independent overlap locks, preserve the existing AIS and memory
index context, and use the installed service account and private state paths.
Their journal output contains counts and error classifications rather than
vessel readings or credentials.
The history run refreshes battery voltage, the current status and recent fuel use first and the
year-long summaries last. It stores each summary as it goes and records progress as
`indexer/progress`; `indexer/last_run`, which readiness reads, is written only when a run
finishes. The history unit is stopped after 10 minutes, and what it finished stays stored.
Both installed services explicitly request quiet output, including history
refresh failures; manual indexer commands without `--quiet` still show detailed
results and should be treated as private telemetry.

With `TELEMETRY_INDEXER_ENABLE=false` in the installed vessel configuration,
`vesselstackctl start` stops both telemetry timers before stopping their running
jobs. A real stop failure makes the command fail instead of reporting a
successful configuration change; missing legacy units are tolerated. Setting
the option back to `true` and starting again starts both timers.
Threshold regressions run with `python3 -m unittest tests.test_metric_presentation`;
the mocked CLI lifecycle regressions run with `sudo tests/test-lifecycle.sh` on
Linux and do not control host services.

The installer enables the schedules for boot; **Reinstall & start** (Control Panel → Repair → Setup & repair) or
`vesselstackctl start` starts them immediately. Render-only installation keeps
previously active schedules active. Backup, restore, and installation stop the
timers and running jobs before touching their state. Inspect or run them with:

```bash
systemctl list-timers 'vesselstack-telemetry-*'
sudo systemctl start vesselstack-telemetry-sample.service
sudo systemctl start vesselstack-telemetry-indexer.service
```

To disable automatic refresh, turn off the telemetry indexer in the Control
Panel and apply/start the configuration. For temporary maintenance, stop both
timers, then both services. Unknown Home Assistant distance units are excluded
from spatial power inference; configured integration outages fail the sample,
while missing optional entities remain unknown.

## Optional host metrics

Enable **Host metrics** in the Control Panel's Prometheus settings (Settings → Advanced), **Save only**, and
use **Reinstall & start** under **Repair**. Equivalently, set `NODE_EXPORTER_ENABLE=true` in the
installed vessel configuration and apply it with the reviewed installer.
The pinned exporter runs on the private Compose network without publishing
port 9100. Its read-only host mounts support CPU, memory, disk, filesystem,
load, and thermal collectors; host network-interface metrics are intentionally
excluded. Grafana's system-health dashboard includes optional host panels.
The CPU, memory, root-filesystem, and load panels select the provisioned
Prometheus datasource explicitly, even when InfluxDB is the Grafana default.

Set the option back to `false` and apply/start to remove the exporter and its
scrape target. Existing Prometheus data, retention, and listener settings are
preserved. Offline bundles must be rebuilt with this release so the exporter
image is available before enabling it offline.

**Apply saved settings** in **Settings** also applies exporter scrape
changes to a running Prometheus instance. The controller records the last
successfully applied configuration hash in `config/.prometheus-conf.sha256`;
running the installer without `--start` does not advance it. Missing or changed hashes cause only
Prometheus to be recreated, and a failed recreation leaves the previous stamp
intact for retry. Unchanged starts do not force another recreation. The first
start after upgrading an installation without this stamp recreates Prometheus
once. A disabled Prometheus component is neither started nor marked applied.
This preserves its data volume, retention, and listener configuration and adds
no reload endpoint or published port.
The tests for rendering and then starting services run with
`sudo tests/test-offline-install.sh` on Linux using fake external commands.

After updating an existing installation, rerun the reviewed installer to apply
the service and dashboard templates, then start the telemetry services. These
changes do not remove existing journal entries or rewrite retained telemetry.
The installer refuses downgrades. To roll back, restore the backup taken before
the update ([Rollback](UPDATING.md#rollback)); it brings back the earlier
presentation, CLI behavior and templates. Records added after that backup are not
in the restored version; they stay in `*.pre-restore-STAMP` and are not merged.

Focused regressions can be run from the repository root with:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_display_units tests.test_metric_presentation tests.test_node_exporter tests.test_telemetry_indexer
```

`BOAT_CHAT_WEB_SEARCH=true` enables the OpenAI Responses API web-search tool
when the OpenAI provider is selected. This can send the question and grounded
context to an external service and may incur provider charges; it is disabled
by default. Boat Chat sessions, audits, feedback, and maintenance tasks stay in
the private owner data file
(`$VESSELSTACK_DATA/boat-chat/data/boat_owner.sqlite`, power observations in
`$VESSELSTACK_DATA/boat-chat/data/power_tracking.sqlite`) and are excluded from
release packages. See [Owner data](#owner-data). Settings values containing a newline, carriage return or NUL
byte are rejected (HTTP 400, nothing written), matching the Control Panel.

`vesselstackctl urls` reports the **real** bind state of each service from the
listening sockets (`ss -ltn`), so the host-networked Signal K (always) and Home Assistant
(unless limited by `HOMEASSISTANT_BIND_ADDRESS`) show up as listening on every interface
although their client URLs say `127.0.0.1`. It prints this machine's reachable addresses (`HOSTNAME.local`
and every non-loopback IPv4 address, ignoring Docker bridges and veth links) as
copy-pasteable URLs for the services that other devices can reach, marks
loopback-only services "this device only" with a one-line hint on how to change
that, and falls back to the configuration (read from `config/boat-chat.env`,
`config/control-panel.env` and the Compose bind variables, never by sourcing
service-writable files) when `ss` is unavailable or a published port is not
visible to it, saying so on the line.

**Memory index.** Boat Chat answers from a private SQLite index of its bundled
knowledge files (`boat-chat/knowledge/*.md`, the facts file and the boat-chat
documentation). Until that index has content `/health` reports
`readiness.layers.memory = {ready: false, chunks: 0}` and Boat Chat is "not
ready". The installer builds it (`scripts/memory-index.sh`, `memory_index.py
ensure`) as the **service user** with the unit's minimal environment
(`BOAT_CHAT_STATE_DIR`, `BOAT_CHAT_ENV`, plus `BOAT_CHAT_EMBEDDING_MODEL` and
`BOAT_CHAT_MEMORY_DB` only if set in `config/boat-chat.env`, validated and never
sourced), so the database is service-user-owned and root never creates SQLite
side files in the state directory. `ensure` is idempotent: it rebuilds only when
the index is missing, empty or the hash of the source documents changed. It runs
on every installer run (including upgrades), on `vesselstackctl start`, and at
the start of every telemetry-indexer run (so a release that changes the
knowledge files refreshes the index on the next history run). A failed build prints
a `WARN` with the exact manual command, never aborts the install, and
`vesselstackctl doctor` fails until it is fixed. `sudo vesselstackctl reindex`
rebuilds it on demand.

Hardening of service-writable paths: the Control Panel clears stale Settings
overrides without following symlinks (it refuses a symlinked override file,
writes through a random `O_EXCL` temporary file and sets mode/owner on the open
descriptor).

**Data-directory ownership (no check-then-use race).** `VESSELSTACK_DATA` is
`root:<service group>` mode 0750: the service user can traverse it but cannot
create, rename, replace or symlink anything directly in it. Only the leaf mount
roots belong to the accounts that must write them: `influxdb` (uid/gid 1000),
`grafana` (uid 472, gid 0) and `boat-chat` (service user; native Signal K state
`signalk` likewise; with `SIGNALK_MODE=docker` `signalk` is uid/gid 1000, the
`node` user of the signalk-server image, created before `compose up`; a
root-owned one left by Docker is chowned to 1000:1000 on rerun, non-recursively
when empty, otherwise recursively but never through symlinks, and the change is
printed; a symlink inside it makes the installer refuse). Intermediate directories the installer writes through
(`homeassistant`, `homeassistant/blueprints/...`) must be root-owned and not
group/world-writable. Before touching anything the installer refuses, with a
message naming the path, a symlink at any managed entry (`influxdb`, `grafana`,
`boat-chat`, `signalk`, `mosquitto`, `homeassistant/...`) or a managed
intermediate directory that is not root-owned; fix it as the message says and
rerun. Because the service user cannot alter the parent, a symlink cannot be
swapped in between the check and the `install -d`/`chown`. Legacy runtime
state is copied and chowned in a root-only staging directory and published with
`rename(2)` (which never follows a symlink at the destination); a destination
that already exists or is a symlink sends the legacy copy to quarantine instead.
Upgrade: installs from earlier 0.4.0 builds had a service-owned data root; the
first run of this installer takes ownership of the data root (not recursive:
existing database files keep their owners) and moves old quarantine directories
out of it. Rollback: `chown -R` is not needed; restore a backup made
before the update; the installer refuses downgrades. Restoring a backup keeps
recorded owners.

Security layout (0.3.x hardening): the installed application code, its Python
virtualenv and the generated `boat_facts.json` are owned by `root` and are not
writable by the service account (`boat_facts.json` is `root:SERVICE 0640`).
Everything Boat Chat writes at runtime (memory/session database, power database,
Telegram state and the Settings-page `boat-chat.env`) lives under
`$VESSELSTACK_DATA/boat-chat` (default `/opt/vesselstack-data/boat-chat`,
selected by `BOAT_CHAT_STATE_DIR`). The chat, Telegram and telemetry-indexer
units run with `ProtectSystem=strict`, `ProtectHome=true`, `NoNewPrivileges=true`,
`PrivateTmp=true` and `ReadWritePaths=$VESSELSTACK_DATA/boat-chat`. Consequences:
`VESSELSTACK_ROOT`/`VESSELSTACK_DATA` may not be under `/home` or `/root`, and the
`codex_cli`/`claude_cli` providers cannot use binaries or credentials kept in a
home directory (install them system-wide and set `BOAT_CHAT_CODEX_BIN` /
`BOAT_CHAT_CLAUDE_BIN` in the root-owned `config/boat-chat.env`; these two
settings are no longer accepted from the web Settings page or the Settings
`boat-chat.env`). On the first install/upgrade the installer stops the chat
workers, moves any legacy `boat-chat/memory`, `boat-chat/data` and
`boat-chat/boat-chat.env` into the new state directory (refusing symlinks),
recreates the virtualenv as root and restarts the services only with `--start`.
Rollback: restore the pre-update backup (`vesselstackctl restore`); the installer
refuses downgrades. The legacy files are moved, not copied, so keep the backup
taken by `vesselstackctl update`. `systemd-analyze verify` was not run in the
development environment; run it on the Pi after upgrading
(`systemd-analyze verify /etc/systemd/system/vesselstack-chat*.service`).


## Owner data

Chats, feedback, maintenance tasks and equipment reporting history are kept in
`boat_owner.sqlite`, apart from the rebuildable `boat_memory.sqlite`. Only you
can bring back a damaged or missing owner file: Boat Chat never renames,
recreates or empties it.

The upgrade copies the older records once. It needs free
space of at least twice the size of `boat_memory.sqlite`. Damaged tables in the
older file are not copied; the log names them. `.corrupt-*` files are never
imported. Keep them: they may hold earlier records.

`BOAT_CHAT_OWNER_DB` in `config/boat-chat.env` moves the file. Use a plain path
without spaces that the service user can write. Set it before you upgrade,
because the upgrade makes the copy. Once the file exists, move it,
`boat_owner.created` and any `-wal` and `-shm` files yourself with the services
stopped.

`/health` reports `owner_store.state`: `ok`, `not_imported` (the copy has not
finished; see the service log), `damaged`, `missing` (the file is gone) or
`unavailable` (locked, unreadable or written by a newer release). It does not
change `ready`. For `damaged` and `missing`, `vesselstackctl status` adds an
**Owner records** line, and Boat Chat names `owner-data status` when a task cannot
be read or saved. With access, it also
shows the import result: `fresh`, `imported`, `partial` (some tables could not
be read) or `possible_earlier_loss` (a quarantined file exists and no records
were found).

Chat tables in `boat_memory.sqlite` stay for now. **Clear** and the 180-day
prune remove chats from both files. They do not reach snapshots, `.corrupt-*`
copies or backups.

### Daily snapshots

The history indexer copies the owner data file into `snapshots/` beside it, at
most once a day. Only the service user can read them.

- VesselStack keeps the newest 7, and also the one with the most maintenance
  tasks. A copy is added and old ones are removed only while the owner file
  passes its check. A snapshot that fails a check is left alone.
- **Snapshots are on the same disk. They do not replace backups.** A lost or
  failed disk takes them with it.
- A snapshot holds the chats and feedback of its day. A chat you cleared, or one
  older than 180 days, stays in snapshots for as long as they are kept. That is
  usually about a week. The one with the most tasks can stay much longer.
- No snapshots are taken while `TELEMETRY_INDEXER_ENABLE=false`.
- With `BOAT_CHAT_OWNER_DB` outside `VESSELSTACK_DATA`, `vesselstackctl backup`
  includes neither the file nor its snapshots.

Check them at any time. This shows the state, the import result, and each
snapshot with its task count. It shows no records.

```bash
sudo vesselstackctl owner-data status
```

`sudo vesselstackctl doctor` fails when the owner file is damaged or missing. It
warns when the file cannot be checked or the newest snapshot is more than
48 hours old. A backup still runs when the file is damaged or missing, and warns
you. Keep your older backups then.

### Recover a damaged owner data file

Nothing is recovered automatically.

1. See what would happen. This changes nothing:

   ```bash
   sudo vesselstackctl owner-data recover
   ```

2. Read the snapshot's age. Everything added or changed after it will be
   missing, and chats cleared since then return. If it warns that another
   snapshot holds more tasks, choose that one with `--snapshot NAME`.

3. Recover:

   ```bash
   sudo vesselstackctl owner-data recover --yes
   ```

The command stops Boat Chat, the Telegram worker and the history indexer. It
moves the damaged file and its `-wal`, `-shm` and `-journal` files into a new
`damaged-*` folder, which is kept. It puts a checked copy of the snapshot in
place and starts what was running. It works only on a damaged or missing file.

If it is interrupted, run it again. If it then says there is nothing to recover
and Boat Chat is still stopped, run `sudo vesselstackctl resume`.

**Verify:** `sudo vesselstackctl owner-data status` shows `State: ok`, and your
tasks are listed.

**Rollback:** stop the services as in the manual steps below, move the restored
file aside, and move the files in `damaged-*` back.

### Recover by hand or from a backup

Use these steps when there is no usable snapshot, or when you want the copy from
a backup. These commands use the default paths.

1. Stop everything that writes owner data:

   ```bash
   sudo systemctl stop vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer \
     vesselstack-telemetry-sample.service vesselstack-telemetry-indexer.service \
     vesselstack-chat.service
   ```

2. Move the file with its `-wal`, `-shm` and `-journal` files together. Keep them. Leave
   `boat_owner.created` where it is.

   ```bash
   sudo sh -c 'cd /opt/vesselstack-data/boat-chat/data && mkdir owner-damaged &&
     for f in boat_owner.sqlite boat_owner.sqlite-wal boat_owner.sqlite-shm boat_owner.sqlite-journal; do
       if [ -e "$f" ]; then mv -- "$f" owner-damaged/; fi; done'
   ```

3. Copy `boat_owner.sqlite` from a backup to
   `/opt/vesselstack-data/boat-chat/data/`. If the backup has `-wal` and `-shm`
   files beside it, copy them too. Give them to the service user:

   ```bash
   sudo sh -c 'cd /opt/vesselstack-data/boat-chat/data &&
     chown VESSELSTACK_USER:VESSELSTACK_USER boat_owner.sqlite* && chmod 600 boat_owner.sqlite*'
   ```

4. Start the services:

   ```bash
   sudo systemctl start vesselstack-chat.service \
     vesselstack-telemetry-sample.timer vesselstack-telemetry-indexer.timer
   ```

**Verify:** `/health` shows `"state": "ok"` and your tasks are listed.

**Without a backup:** after step 2, also move `boat_owner.created` into
`owner-damaged`, then start the services. Boat Chat then copies the older
records from `boat_memory.sqlite` again. That copy stops at the upgrade (or at
the last rollback): everything added later is missing. Without moving
`boat_owner.created`, no new file is created.

**Rollback:** stop the services again and move the files back.

## Timezone and units

By default, Boat Chat uses the configured `BOAT_TIMEZONE` for query windows and
displayed timestamps and `BOAT_UNITS` for presentation. A user may request a
grounded display timezone or unit conversion; that changes presentation only,
not the application's resolved query window. Source instants, authoritative
unit labels, and canonical cache values are preserved. Choose **Save and apply** in the Control Panel
and restart the service after changing the timezone. Updated local knowledge is
picked up by the existing telemetry index refresh path.

### Signal K units and data age

`boat-chat/signalk_units.py` is the single table Boat Chat uses to convert Signal K SI values to its stored units and to label them, so a value and its unit always come from the same lookup (tests in `tests/test_signalk_units.py`). Live telemetry snapshots carry a unit for every numeric value (empty means unknown and is never guessed), and values whose reported unit disagrees with the expected one are left unconverted and listed under `unit_conflicts`. Boat Chat tells the model how old each live reading is and what time the question was asked: readings older than 10 minutes are presented as last known, with their age and local time, never as current, and a boat-clock check (against GPS time when available) warns when ages may be inaccurate. The freshness rule lives in `boat-chat/data_age.py`. Answers Boat Chat builds directly from telemetry (briefing, battery-voltage history, fuel usage, generic history) state the age or sample time of the values they print, say "no recent data" with the last known value and its age rather than "unavailable" for stale readings, distinguish "no data recorded" from "engines not running" for fuel use, and show 12 V voltage guidance only for banks whose readings fall between 9 and 16 V.

### Fuel totals and power integration

Boat Chat fuel totals require finite, non-negative values and complete channel coverage within the returned running observation minutes; missing RPM or rates are never treated as zero. Gaps or unreturned minutes in the requested window are not known zero. Incomplete windows report labeled observed partial consumption instead of an authoritative total. Power/solar integration retains source-timestamp provenance, excludes legacy or unverified observations, rejects stale/future/repeated/out-of-order samples, and does not bridge rejected gaps. Status cards and briefings use a 600-second source-age limit with 60 seconds of future tolerance. Legacy power history remains visible but cannot be retroactively verified without source timestamps.

Fuel use and fuel economy add **first engine data in this period: DATE** when the first engine or fuel
sample in the period is more than a day after its start. Before that date the engines may have been off
or not recorded, and Boat Chat claims neither. A request longer than 365 days is
answered for 365 days and says so. "Last N hours"
means N elapsed hours, including across clock changes. Shore-power history reports only changes
between on and off; restarts and unavailable readings are not changes.

## Limits, history and min and max

History from the Signal K buckets counts only your own boat: points marked `self` = `true`, plus pitch, roll and yaw, which the Signal K plugin never marks. Home Assistant history has no such mark and is read as it is.

- **Limits.** A JSON response from Signal K, Home Assistant or Ollama over 16 MiB is not used. A chat message may be 4,000 characters at most. The server closes a socket that stalls for
  15 s and reads the request body before it takes the chat slot. `/api/models` needs access and caches the
  Ollama list for 60 s; `/health` gives only limited detail without access. The Claude CLI gets its prompt
  on stdin from a temporary directory. Conversation turns are capped at 4,000 characters each and the
  stored web and Telegram histories retain at most eight turns. The bot can filter coordinates before
  forwarding your question to Boat Chat. Telegram has already received what you typed.
- **History.** Long windows are read in 31-day chunks and stop at 100 000 rows. A question that needs more
  gets a message asking you to narrow the period. Indexed summaries are considered ready for up to 45 minutes,
  while live cache-backed summaries use a 15-minute freshness window; a new reading may therefore wait for
  the relevant refresh. Measurement, bucket and path names are escaped in queries,
  and a name with control characters is skipped.
- **Direction averages.** Heading, course, bearing and wind direction are vector means built from the
  sine and cosine means of each window; wind angles and yaw are reported in -180 to 180. Directions have no
  min or max. When the direction is not steady (steadiness below 0.3) Boat Chat says "no steady
  direction" instead of a number.
- **Min and max.** They come from a separate query over the stored points, with the time of each. The
  downsample task (version 3) keeps a one-minute `min` and `max` next to the mean for each linear value,
  so Boat Chat reports "raw readings (kept as one-minute minimum and maximum)". History written before
  version 3 has only means; for it Boat Chat says "one-minute averages", and a dip shorter than a minute
  is not visible. If that query fails, it falls back to the window averages and says so, for example
  "15-minute averages". Battery voltage min and max follow the same rule. Direction averages use the
  stored `sin`/`cos` means. None of this Flux has run against a real InfluxDB; see
  [VALIDATION.md](../VALIDATION.md).
- **State of charge and tanks.** A state of charge with Signal K units `ratio` is converted per the
  specification (1.0 is 100 %); without unit metadata, a value above 1.2 is read as a percentage. An
  over-full tank or battery shows `100 % (sensor reads N %)` instead of Unavailable.
- **Embedding model.** After you change `BOAT_CHAT_EMBEDDING_MODEL`, memory search uses full-text only
  until the index is rebuilt.
- **Maintenance API.** `POST /api/maintenance` returns 400 for a malformed request and 503 when the store
  cannot be written; nothing is partly saved. `GET /api/insights` sets `maintenance_available` to `false`
  when tasks cannot be read.
  It returns 409 with `needs_hours` when a repeating task needs
  the engine hours. An update keeps any field you leave out.
- **Telegram.** The allow-list is checked before every command. A chat that is not allowed gets at most one
  reply an hour; `/id`, `/start` and `/help` answer once.
- **Browser alerts.** Turn them on under **Settings**. Alerts work only while the page is open. They are not an alarm.
