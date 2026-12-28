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
  Control Panel enforce "different from the other passphrase"; choose different ones.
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

On a phone, use the **Home**, **Ask** and **More** navigation at the bottom. **Overview**, trips, settings and Home Assistant embedded support remain available. Common follow-ups include **What changed overnight?**, **Why did it drop?** and **When was the last full charge?**.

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
| `GET /api/status`, `/api/insights`, `POST /api/maintenance` | Access code in `X-Boat-Chat-Token` |
| `GET` / `HEAD /api/settings` | Access code in `X-Boat-Chat-Token` or `X-Boat-Chat-Access-Token` |
| `POST /api/settings` | The same access code check, then the admin code: with `BOAT_CHAT_SETTINGS_TOKEN` set, `X-Boat-Chat-Token` must carry it from every address; with none set, only loopback (a `localhost` or `127.0.0.1` Host name) may write |

When the two codes differ, send the access code in `X-Boat-Chat-Access-Token` and the admin code
in `X-Boat-Chat-Token` on the same request. Without the right header the server returns 401
(access) or 403 (admin).

## Setup and operations

Boat Chat rejects oversized or malformed API requests and sends defensive
browser headers while remaining embeddable in the Home Assistant dashboard.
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
Telegram, web search and both the primary and fallback provider. Once it is reached no provider is
called until midnight; answers built from local telemetry still work. Usage is what the provider
reports, or an estimate of about 4 characters per token for CLI providers, and the last call can
overshoot. The running total is kept in `$BOAT_CHAT_STATE_DIR/memory/chat-budget.json`; a corrupt file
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
- **Telegram.** The allow-list is checked before every command. A chat that is not allowed gets at most one
  reply an hour; `/id`, `/start` and `/help` answer once.
- **Browser alerts.** Turn them on under **Settings**. Alerts work only while the page is open. They are not an alarm.
