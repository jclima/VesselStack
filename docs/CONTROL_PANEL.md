# Control Panel

Purpose: how to reach, secure, and use the Control Panel, tab by tab, and what to do when it will not connect. Lab acceptance steps are in [Control Panel lab testing](CONTROL_PANEL_TESTING.md).

[Back to README](../README.md) · [Documentation index](README.md)

The Control Panel is the browser page for looking after VesselStack. It shows
whether the stack is running, makes backups, edits settings, checks for and
installs updates, and runs the occasional repair. It stays available when the
rest of the stack is stopped, so you can start it again from the same page. The
`vesselstackctl` command remains the recovery path if the panel itself is
unavailable.

![Control Panel Home for the fictional boat Sea Glass: Nothing needs attention, all services running, a fresh battery voltage reading, and backup and software status](images/control-panel-home.png)

*Home says whether anything needs attention, then shows your latest boat reading, last backup and version. Fictional sample data.*

## Daily use and sign-in modes

Every boat uses **easy** sign-in unless you choose **strict**, or turn on Secure app
access. Easy sign-in ships in VesselStack 0.22.0. It has not been tried on a
Raspberry Pi or a phone yet.

### Every day (easy mode)

1. Join the boat's Wi-Fi.
2. Open your bookmark, usually `http://raspberrypi.local:8780/` (your boat computer's
   name may differ).
3. The first time on each phone or computer, type the boat code. After that you are
   signed in until 180 days pass without use.

**Your boat's address** on Home shows the address to bookmark, a QR code for another
phone, and the IP address to try if the `.local` name does not open. The QR code holds
only the address, never the code or a sign-in link. On a phone, open the address and
choose **Add to Home Screen** from the browser menu. The browser keeps a sign-in for
each address separately, so always use the same one. A Home Screen icon may ask for the
code once more. The IP address can change when your router restarts.

The installer tries to install `avahi-daemon`, which makes the `.local` name work. It
skips this on an offline install, and a failure does not stop the installation. Install
it later with `sudo apt-get install avahi-daemon`, or use the IP address. If you turned on
the VesselStack firewall, it can still block port 8780 on the untrusted interface.

- **New phone:** open the address and type the boat code, or choose **Add a phone**
  (under **More**) on a signed-in device and scan the code.
- **Crew:** choose **Add a phone**, then **Invite crew to Boat Chat**. Crew get Boat
  Chat only, not the Control Panel and not admin rights. Do not share the boat code
  with them.
- **Forgot the code:** on the boat computer run
  `sudo vesselstackctl passphrase set boat`. It signs every Control Panel device out.
- **Lost phone:** open **Settings → Sign-in** and revoke it, or run
  `sudo vesselstackctl devices revoke-all` and
  `sudo vesselstackctl devices revoke-all chat`.
- **Ask** on Home opens Boat Chat already signed in.

A 21st device replaces the least recently used one.

### What easy mode risks

> [!WARNING]
> Easy mode uses plain HTTP. The boat code, the sign-in and everything you do cross
> the boat network unencrypted. Use it only on a network you trust.

- The panel listens on **every** network the boat computer joins, not only your boat's
  Wi-Fi. That includes marina Wi-Fi and a Tailscale tailnet.
- Tailscale addresses count as private. A signed-in device that connects
  directly over your tailnet can use backups, AI keys and approvals.
- Anyone on that network who learns the code gets the Control Panel and Boat Chat.
- A signed-in device can download and restore backups (the code is asked again), change
  AI keys and approve changes. Downloads contain passwords and private data.
- A phone stays signed in for a long time. Revoke it if you lose it.
- Anyone on the network can pause code sign-in for 15 minutes with repeated wrong
  guesses.
- Public internet addresses are refused. Do not forward a port to the boat.

### Strict mode

Strict mode is the earlier behaviour: passphrases of at least 12 characters, sign-ins of
30 days at most, pairing links for phones, and the protected actions only on the boat
computer or through Secure app access.

```bash
sudo vesselstackctl access status
sudo vesselstackctl access strict         # asks for a new passphrase and signs every device out
sudo vesselstackctl panel-access local    # optional: answer only on the boat computer
sudo vesselstackctl access easy           # back again; --dry-run shows the change first
```

`access strict` does not change the address the panel listens on. `access easy` is
refused while Secure app access is on. Turning Secure app access on switches an easy
boat to strict mode, and the screen says so first. It also signs every device of the
Control Panel and Boat Chat out and cancels waiting pairing links.

Strict sign-out is a completion gate. The CLI records a pending marker before changing
the mode, then revokes Control Panel and Boat Chat devices and pairing links. If any
revocation or the Boat Chat passphrase sync fails, the command fails and the marker is
retained: the boat does not claim successful strict activation. Rerun
`sudo vesselstackctl access strict`; `sudo vesselstackctl devices revoke-all panel`
and `sudo vesselstackctl devices revoke-all chat` can help clean up devices, but
they do not clear the marker. The Control Panel and Boat Chat APIs report HTTP
503 until the pending sign-out is completed, and Boat Chat `/health` gives only
the anonymous detail. Do not delete the marker by hand.

If the switch stopped before the mode was recorded, the boat is still easy. The
next install or update, or `sudo vesselstackctl access easy`, then signs every
device out, cancels waiting pairing links and clears the marker. If the settings
cannot be written, the command says that the passphrase did change. It clears its
own marker only when every settings file still says easy.

If a sign-in file (`config/control-panel-auth.json` or Boat Chat's `auth.json`) is
damaged, retrying cannot finish and both apps keep refusing sign-ins while the
marker is there. The installer, `access easy` and `access strict` name the file.
Delete that file (this removes its passphrase and signed-in devices). Then:

- on a boat on strict sign-in, run `sudo vesselstackctl access strict`, which takes a
  new passphrase, signs every device out and clears the marker. The Control Panel
  address does not change;
- on an easy boat, run `sudo vesselstackctl access easy`. It asks at a hidden
  prompt for a new boat code when the Control Panel has none (an existing one is
  kept), signs every device out and clears the marker.

`access easy` on a strict boat turns easy sign-in on and opens the Control Panel to
the boat network over plain HTTP. It is refused with Secure app access on.

Ctrl-C, a termination signal or a closed terminal stops `access easy` or `access
strict` while it stores the passphrase or boat code, and the command says that it
may have changed and how to finish. During the settings write it puts the files
back. A termination signal sent only to the `vesselstackctl` shell during that
write is held until the write ends, and the switch then completes.
A kill or power cut during `access easy` can leave the settings files saying
different things. `sudo vesselstackctl access status` names them. Run
`sudo vesselstackctl access strict` or `sudo vesselstackctl access easy` to make
them agree.

### Updating an existing boat

An update makes a boat with no recorded mode **easy**, without asking:

- A panel that answered only on the boat computer now answers on the boat network over
  plain HTTP. A specific address you had set is kept.
- Existing passphrases and signed-in devices are kept. The Control Panel passphrase also
  becomes your boat code for Boat Chat.
- A boat with Secure app access stays strict and keeps its address.
- A mode already recorded is never changed by a later update.

The step is `scripts/migrations/0.22.0.sh`. It belongs to release 0.22.0, and the
installer also runs it directly. To stay private, run the strict commands above after
updating.

**Verify:** `sudo vesselstackctl access status`, then open the printed address on a
phone, type the code, close the page and open the bookmark again.

**Rollback** has two paths:

- **Stay on this release but go private:** run `sudo vesselstackctl access strict`, then
  `sudo vesselstackctl panel-access local`.
- **Return to the older release:** [restore the pre-update backup](UPDATING.md#rollback).
  The installer refuses downgrades. Then check the panel address with
  `sudo vesselstackctl panel-access` and check that you can sign in.

## Open the panel

If you chose **Secure app access**, join the boat’s Wi-Fi and use the installer’s QR code on each new device. Follow [the one-time certificate check](APPS.md#secure-app-access), then bookmark the HTTPS address. Use **Apps → Installed** to open local web apps. No tunnel is needed. The instructions below cover the default setup and recovery.

### Open Boat Chat from Home

Home can offer a fixed-topic **Ask** action when a boat check needs attention.
It sends only the allowlisted topic code, such as `wind`, `depth` or `generator`.
Boat Chat opens with that question editable; it is not sent until you choose
**Ask**. Direct launch is available only when Boat Chat is installed and
running. Otherwise the panel closes the temporary tab and opens **Apps →
Installed** so you can inspect availability. Use **Apps → Installed → Open**
when you want to open an app without a Home topic.

The panel opens a blank tab immediately from your click, then checks the app
metadata. If the browser blocks that tab, allow pop-ups for the Control Panel
and try again. Secure app access submits a one-time launch ticket only to the
validated HTTPS gateway; the panel never forwards a typed question or a boat
reading.

In easy mode, open the [boat's address](#daily-use-and-sign-in-modes). In strict mode, or
when the panel is set to **This computer only**, it answers only on the boat computer. From
your laptop, open a secure tunnel (SSH), leave that window open, and browse to the local
address:

```bash
ssh -L 8780:127.0.0.1:8780 YOUR_USER@YOUR_PI.local
```

Then open `http://127.0.0.1:8780`. If you changed the panel port in Settings,
use that number instead of 8780. The tunnel keeps the sign-in off the boat
network.

To open a local-only panel from a laptop or phone on a trusted boat network,
preview and then apply only the panel listener:

```bash
sudo vesselstackctl panel-access lan --dry-run
sudo vesselstackctl panel-access lan
```

Open the address printed by the command (normally `http://PI_ADDRESS:8780`).
This is plain HTTP, so the token crosses that network unencrypted; use it only
on a network you trust. It exposes the panel listener only, not the rest of the
stack. With `VESSELSTACK_FIREWALL_ENABLE=true` the firewall drops the panel port on the
untrusted interface (default mode always; strict mode unless the port is in
`VESSELSTACK_FIREWALL_ALLOW_TCP`). `sudo vesselstackctl
panel-access local` limits it to the boat computer again.

### Enable secure app access from an existing installation

On an already-installed boat computer, sign in and open **Apps → Set up secure app access** or
**Settings → Secure app access**. Set a Control Panel passphrase first. Select the
private Wi-Fi address and choose **Prepare secure access**. The preview is
temporary (30 minutes), creates a QR code and setup link on port `9442`, and
does not activate the gateway. The setup page is for certificate download only:
never enter a password over HTTP.

Direct connections to managed Signal K on TCP 3000 block preparation and activation. Check for offline devices before switching.

Before trusting the certificate, compare its SHA-256 fingerprint with a trusted
console on the boat computer:

```bash
sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout -sha256 -fingerprint
```

Scan the QR code or open the `:9442/` setup link from the private boat Wi-Fi,
then return to the HTTPS Settings link. Enter the current panel passphrase and,
for managed Signal K (`docker` or `native`), acknowledge that direct clients on
TCP `3000` may lose access. **Enable secure app access** applies the saved
settings and restarts the stack. Use Apps for Home Assistant and other managed
web pages after the switch. Reopen the secure `.local:9443` URL after the restart.

Activation is not a transparent network toggle. Existing managed Signal K
clients may be disconnected or fail when idle clients reconnect, while an
external Signal K server is unaffected. Home Assistant remains available to
the host and container network but its direct LAN page is blocked. Do not
activate while an uninterrupted dashboard or instrument connection is needed.

If the preview is wrong, choose **Cancel preparation**. If activation fails,
reconnect after the restart and check **Updates**, `sudo vesselstackctl doctor`,
and the last verified backup. For recovery or rollback, set `SECURE_APP_ACCESS=false`
in the installation settings and rerun the normal installer with
`--start`; remove the trusted certificate profile from each device and verify
that ports `9442` and `9443` are closed.

If both activation and automatic rollback fail, or power is lost during
activation, the panel blocks another attempt. A trusted administrator can
recover from the root-only `/etc/vesselstack-gateway/pre-activation.env` using
the same installed release:

```bash
sudo env VESSELSTACK_ACCESS_ROLLBACK=1 /opt/vesselstack/installer/install.sh \
  --config /etc/vesselstack-gateway/pre-activation.env --start
```

`VESSELSTACK_ACCESS_ROLLBACK=1` puts back the sign-in mode from that file; without
it a boat already recorded strict stays strict. For offline recovery, also pass
`--offline` and add `VESSELSTACK_WHEELHOUSE=/var/lib/vesselstack/offline-bundle/wheelhouse`
after `sudo env`.
Keep this file private. After verifying the recovered settings and
access, remove only that recovery file to clear the block.

When Boat Chat keeps its bind address in `config/boat-chat.env`, the recovery
file also contains only its `BOAT_CHAT_HOST` line. Chat passwords, tokens and
other credentials are never copied. If that host changes during the dry run,
activation stops and leaves the existing installation untouched.

Guided activation may otherwise download missing components. For an offline
boat, place the matching root-owned [offline bundle](UPDATING.md#offline-install-no-internet-on-the-boat)
at `/var/lib/vesselstack/offline-bundle` and verify and load it with
`sudo /opt/vesselstack/installer/scripts/prepare-offline-bundle.sh --load /var/lib/vesselstack/offline-bundle`.
Its presence selects offline mode for preparation, activation and rollback.
The installer verifies the wheelhouse and images. An incomplete or outdated
bundle can prevent activation. Update the bundle with each release or move
it away to return to normal installation. Existing offline installer
limitations still apply, including native Signal K. Prepare the bundle with
`--with-gateway` before leaving coverage. Include `--with-apps` for Dockge or
Uptime Kuma, use Docker Engine 28 or later, and preinstall `avahi-daemon`,
`avahi-utils` and `nftables`. The gateway itself needs no cloud service, but
third-party applications may still require internet access.

## Sign in

![Control Panel sign-in page with the choices Have a pairing code?, Use the long token instead and On the boat computer](images/control-panel-login.png)

In easy mode, type the **Boat code** and choose **Unlock**. Pairing codes and the long token are
under **Other ways to sign in**.

In strict mode: if you have a code, open **Pair an additional phone or computer**, enter it and
choose **Pair this device**. If you set a passphrase, enter it and choose **Unlock**.
For the long token, open **Use the long token instead** and choose **Unlock with token**.
The picture above shows an earlier release.

Open **On the boat computer** for commands to make a pairing code, set a
passphrase or boat code, find the token or connect from your laptop. Plain HTTP sends
what you type and the device token unencrypted.

### Boat code or passphrase

The rules in this subsection are for **strict** mode. In easy mode the code needs at least
6 characters (8 if it is only digits), all devices share one limit for typing it again
(for a backup download or a code change), every device stays signed in until 180 days pass without use, and you set it with
`sudo vesselstackctl passphrase set boat`.

Set one once, on the boat computer, or after unlocking with the token (see
**Settings, Sign-in** below):

```bash
sudo vesselstackctl passphrase set panel
```

It asks twice with hidden input and needs at least 12 characters; a few random
words work well. Then on the unlock screen type the passphrase and press
**Unlock**.

- **Remember this device (30 days)** keeps you signed in on this browser for
  30 days from sign-in (fixed, not extended by use). Without it you stay signed
  in for 12 hours or until the tab closes, whichever comes first.
- **Name for this device** defaults to something like "Safari on Mac" and is
  what you will see in the device list.
- **Sign out** signs this device out on the boat and forgets it in the browser.

The browser keeps a random 256-bit device token (in local storage when you
remember the device, in session storage otherwise) and sends it in the
`X-VesselStack-Device` header. The boat stores only a SHA-256 of it, never the
token or your passphrase. No cookies are used. After 5 wrong passphrases from one
address, further tries wait longer each time (up to 15 minutes); the 21st wrong
passphrase within 15 minutes, from any addresses, pauses passphrase sign-in for
everyone for 15 minutes (or until the panel restarts).
The long token still works during a pause. Each attempt is counted the moment
it arrives, so a burst of simultaneous guesses cannot slip past the limit.

> **Anyone on the network can pause passphrase sign-in.** Because the pause is
> global (so a shared tunnel address cannot be used to guess slowly), anyone who
> can reach the panel can pause passphrase sign-in: the 21st wrong passphrase within
> 15 minutes, from any addresses, pauses it for everyone for 15 minutes (or until the
> panel restarts). The long token keeps working during it. This is an accepted trade-off; strict mode with the SSH tunnel avoids it.
> A correct sign-in does not clear an address's growing wait (it only withdraws its own attempt); an hour of
> quiet does.

### Pair a phone (link or QR code)

Skip typing entirely: make a **pairing link** and scan it.

```bash
sudo vesselstackctl panel-link                        # sign a device in to the Control Panel
sudo vesselstackctl panel-link --for chat             # sign a phone in to Boat Chat
sudo vesselstackctl panel-link --for chat --admin --label Skipper   # Boat Chat with admin rights
```

It prints the link (for example, `http://raspberrypi.local:PORT/#pair=CODE`), the
code to type as `XXXXX-XXXXX`, the expiry time and a QR code you can scan with the phone camera. When the
panel only listens on this computer it prints the tunnel form
`http://127.0.0.1:8780/#pair=CODE` with an `ssh -L` hint; pairing a phone directly needs
`sudo vesselstackctl panel-access lan` first. In an unlocked panel choose **Add a phone** (under **More**, or in
**Settings**), then **Add to the Control Panel** or **Add to Boat Chat** (optionally with admin rights). It shows
the QR code, link, code and a 10-minute countdown. When the service only answers on the boat computer, no QR
code or link is shown, because the address would not work on a phone. The card says so and offers **Set up
secure access** (Control Panel) or **Change the Boat Chat address**. On the unlock screen, **Have a pairing code?** accepts the
typed code (case, dashes and spaces are ignored; I and L read as 1, O as 0).

The Control Panel and `sudo vesselstackctl panel-link` create pairing links for either app
without DNS. When the service listens on all interfaces, the Control Panel puts `HOSTNAME.local`
first if your boat computer has a name. It then adds the local IP address that received your
request, unless you connected over loopback. It adds the IPv4 address for outgoing traffic if
available and different. The command uses only the name and the outgoing address.

The Control Panel shows the first link and its QR code. The command prints every link. If your
phone cannot open the name, open the app at the boat computer’s IP address and enter the pairing
code. A service bound to one boat-network address keeps that address in its link.

On systemd 256 or later systems, including Debian 13 and Raspberry Pi OS trixie, every release from 0.6.3 through 0.13.0, including stable 0.12.0, failed to create a Boat Chat link from the Control Panel. Explicit `User=root` combined with a seccomp-backed directive dropped `CAP_SETUID` before the helper launch. `NoNewPrivileges=true` keeps it dropped. VesselStack 0.14.0 fixes this by keeping the service's implicit root identity. Debian 12 (bookworm) and systemd 252 are unaffected. On an older release, run `sudo vesselstackctl panel-link --for chat` on the boat computer.

A pairing is single use, expires after 10 minutes, and at most three can be waiting at once. Opening the link
signs that browser in as a remembered device (30 days in strict mode; in easy mode until 180 days pass without use) and removes the code from the address bar. Wrong codes
count against the same throttle as passphrases. **Treat the QR code as a password for 10 minutes**: whoever
scans it first gets in. The link is plain HTTP on your boat network; the code sits in the URL fragment, which
browsers never send to the server, so it is not logged.

**Host names.** The panel answers only requests whose `Host` names this
machine (`127.0.0.1`, `localhost`, `[::1]`, and with `panel-access lan` also the
boat's hostname, `hostname.local` and its current addresses, each with the panel
port). Both the Control Panel and Boat Chat check local names and addresses without a DNS lookup.
Other names get `421 Misdirected request`; this blocks DNS-rebinding
attacks from web pages. If you reach the panel through another name (a reverse
proxy or a custom DNS name), add it to `CONTROL_PANEL_ALLOWED_HOSTS` in
`config/control-panel.env` (comma separated, `name` or `name:port`; names
without a port get the panel port), then restart the panel. `sudo vesselstackctl
remote enable` adds `<name>.<tailnet>.ts.net:8780` here for you (optional Tailscale
remote access, README "Remote access with Tailscale"); `tailscale serve` passes the original `Host`, which the panel's strict same-origin check on
sign-in requires (it never trusts `X-Forwarded-Host`; a rewritten `Host` makes writes fail with 403).
`GET /api/status` includes a read-only `remote` object (`enabled`, `online`, `name`,
`panel_url`; `null` when Tailscale is not installed) that the Home tab shows. Component and
backup states in it can be up to 2.5 s old; starting or finishing an operation in the panel
refreshes them at once.

### Boat status for the home screen

`GET /api/boat-status` (signed in) is a short summary of Boat Chat's status. It is not an
alarm. The answer is kept for 5 s. Example, with fictional data:

```json
{"state": "attention",
 "items": [{"label": "Bilge", "reason": "The bilge pump has been running.", "severity": "warning"}],
 "reporting_count": 6, "age_seconds": 42, "checked_at": "2026-01-02T03:04:05Z",
 "unavailable_reason": null}
```

| `state` | Meaning |
|---|---|
| `clear` | Boat Chat reports no issues, its readings are at most 10 minutes old and at least one item is reporting |
| `attention` | At least one warning, or Boat Chat reports that something needs attention, such as an overdue maintenance job or a Signal K `alert` notification |
| `incomplete` | Something is missing, unknown or old. This includes a Boat Chat that does not send `reporting_count` |
| `not_set_up` | No status checks are set up |
| `unavailable` | No usable answer. See `unavailable_reason` |

`items` holds at most 10: warnings first, then unknowns, then notices. `severity` is `warning`,
`unknown` or `notice` (overdue maintenance, or a Signal K `alert` notification). `age_seconds` is `null`
when the age is unknown, for example when the stored readings are dated ahead of the clock; the state
is then never `clear`.
`unavailable_reason` is `disabled` (the Boat Chat service is turned off), `unreachable`,
`refused` (Boat Chat did not accept the access token), `timeout` (no answer in 3 s) or
`invalid`. The panel reaches Boat Chat on loopback only, so a `BOAT_CHAT_HOST` set to one
network address shows `unreachable`. Text that looks like a position, vessel identity,
token or raw error is replaced with "Open Boat Chat for details."

By default, both apps now reject addresses found only by the name resolver. These addresses
no longer appear in pairing links. One example is an `/etc/hosts` entry for an IP address the
boat computer does not have. For a custom name, add it to `CONTROL_PANEL_ALLOWED_HOSTS` or
`BOAT_CHAT_ALLOWED_HOSTS` in the matching settings file. These settings allow requests under
that name without adding it to pairing links.

> **Plain HTTP on the boat network.** In easy mode, or after `panel-access lan`, the
> code or passphrase and the device token cross the network unencrypted, exactly as the
> token does. For privacy use strict mode with the SSH tunnel or Secure app access.

### Token

Open **Use the long token instead**. Read the generated token on the Pi:

```bash
sudo grep '^CONTROL_PANEL_TOKEN=' /opt/vesselstack/config/control-panel.env
```

Paste the result into **Control Panel token** and press **Unlock with token**.
Either form works: the whole `CONTROL_PANEL_TOKEN=…` line or just the value after
the equals sign. **Show token** reveals what you pasted. The token is kept in
this browser tab's session storage, cleared by **Sign out** or when the tab closes,
and sent only in the `X-VesselStack-Token` request header. Scripts keep using it
exactly as before.

If you have no passphrase, open **On the boat computer** for the commands. If you press **Sign out** with unsaved Settings edits, the panel asks first,
because signing out discards them.

### Sign-in reference

Operator and reviewer details for sign-in on the Control Panel and Boat Chat: storage, limits, operational impact, rollback and verification. The steps to sign in are above.

**Passphrase sign-in details (strict mode; see [Daily use and sign-in modes](#daily-use-and-sign-in-modes) for what easy mode changes):** choose a passphrase once with `sudo vesselstackctl passphrase set panel`
(hidden prompt, at least 12 characters; `--stdin` reads one line for scripts and never takes it as an
argument), or set it in the panel under Settings, Sign-in after unlocking with the token. The unlock
screen then takes the passphrase, with **Remember this device (30 days)** (otherwise 12 hours). Settings
lists signed-in devices with Revoke and Revoke all; `sudo vesselstackctl devices list|revoke ID|revoke-all`
does the same on the boat, `passphrase status` shows the state and `passphrase clear panel` turns it
off. Details: the browser holds a random 256-bit device token (local storage when remembered, session
storage otherwise; no cookies) sent as `X-VesselStack-Device`; the boat keeps only its SHA-256 and a
scrypt hash of the passphrase in `config/control-panel-auth.json` (root, 0600, written atomically; never
commit it). The `X-VesselStack-Token` header keeps working unchanged for scripts and existing
sessions, including while passphrase sign-in is paused by the brute-force limits (5 failures per
address start a growing wait up to 15 minutes; over 20 failures in 15 minutes pause passphrase sign-in
for 15 minutes). **Operational impact:** a new root-owned module `common/vesselstack_auth.py` is
installed with the panel, nothing is migrated and passphrase sign-in stays off until you set one.
Attempts are counted atomically when they arrive, and the panel now refuses any request whose `Host`
header is not this machine (`127.0.0.1`, `localhost`, `[::1]`; with `panel-access lan` also the
hostname, `hostname.local` and the current interface addresses, refreshed every 60 s), each with the
panel port, answering `421`; add other names with `CONTROL_PANEL_ALLOWED_HOSTS` (comma separated,
`name` or `name:port`) in `config/control-panel.env`. `/api/auth/login` and `/api/auth/passphrase`
require an `Origin` matching `Host` whatever the credential. **Known trade-off:** the global pause means
anyone on the network can pause passphrase sign-in for 15 minutes (or until the panel restarts) with 21 wrong
passphrases within 15 minutes; the token keeps working during it.
**Limitation:** on plain HTTP (`panel-access lan`) the passphrase and device token cross the network
unencrypted, so use strict mode with the SSH tunnel on a network you do not trust. **Lost passphrase or locked out:** unlock with the token or run
`passphrase set panel` / `passphrase clear panel` on the boat. **Rollback:** restore a backup made
before the update; the installer refuses downgrades. Older versions ignore `control-panel-auth.json`
and only the token works. **Verify:**
`sudo vesselstackctl passphrase status` and a sign-in from a fresh browser.
The Control Panel loads this shared auth module from its own install first.

**Sign-in hardening:** setting or changing a passphrase (panel or Boat Chat) also clears waiting pairing links. A Boat Chat admin device (`panel-link --for chat --admin`, or the panel pairing option) records a keyed marker of the admin code (`BOAT_CHAT_SETTINGS_TOKEN`; HMAC-SHA256 under a random key kept in the Boat Chat store, see the review follow-ups below) at pairing time and counts as admin only while that marker matches the current code; rotating or removing the code ends its admin rights (stale admin devices are pruned when the code is changed in Boat Chat settings), and without an admin code a device never overrides the loopback-only settings rule. Admin pairing is refused with a clear error while no admin code is set. Rollback: `sudo vesselstackctl devices revoke-all` and pair again.

**Sign-in review follow-ups:**
- **Rotating a token signs out every device.** Changing `CONTROL_PANEL_TOKEN` (installer re-run with a new
  value) revokes all Control Panel devices and pairing links; changing `BOAT_CHAT_ACCESS_TOKEN` (installer,
  Boat Chat Settings, or the panel's Boat Chat settings) revokes all Boat Chat devices and pairing links;
  changing `BOAT_CHAT_SETTINGS_TOKEN` (installer or Boat Chat Settings) ends every admin device (the
  installer signs out all Boat Chat devices in that case). The installer prints what it did; the root
  paths use the privilege-dropping helper for Boat Chat's store. If a revocation fails the rotation still
  stands and a warning gives the manual command: `sudo vesselstackctl devices revoke-all [panel|chat]`.
  Operational impact: after a rotation everyone signs in again (passphrase or pairing link).
- **Unreadable sign-in stores fail closed.** Wrong types anywhere in `auth.json` / `control-panel-auth.json`
  (for example `"devices": 5`) count as corruption: no passphrase, no devices, access code and token still
  work, nothing is rewritten, and the panel/Boat Chat answer normally instead of a 500. Repair or delete the
  file (`passphrase clear` cannot rewrite what it cannot read), then set the passphrase again.
- **Boat Chat revoke rules.** Crew (access code or passphrase sign-in) can sign out only their own device;
  signing out another device or everyone, and setting the very first passphrase, need the admin code or an
  admin device (`vesselstackctl passphrase set chat` on the boat always works). The Sign-in page hides what
  does not apply.
- **Admin binding** is now HMAC-SHA256 of the admin code under a random 32-byte `binding_key` created on
  first need in the Boat Chat store; the panel and `panel-link --admin` resolve the admin code exactly as
  Boat Chat does (Settings-page override file first, then `config/boat-chat.env`). Admin devices paired
  before this change carry the old format and read as non-admin: pair them again. Rollback: restore a
  backup made before the update; the installer refuses downgrades. Older versions ignore
  `binding_key`, and old-format admin devices must be paired again.
- **Throttle.** A successful sign-in no longer clears the address's backoff; it withdraws only its own
  attempt, and an hour of quiet forgives old failures. Boat Chat listens on the LAN, so the global lockout
  is a known trade-off: the 21st wrong passphrase within 15 minutes, from any addresses, pauses passphrase
  sign-in for everyone for 15 minutes (or until the service restarts); the access code and admin code keep
  working. Pairing codes have a separate budget: the 201st wrong code within 15 minutes pauses pairing for 15
  minutes, so guessing pairing codes cannot lock out passphrase sign-in. The per-address backoff is shared, and the throttle uses a monotonic clock.
  Behind Secure app access, the Control Panel's per-address backoff follows each client's own address
  (IPv6 grouped by /64), which the gateway passes on; an address sent by anyone else is ignored. It takes
  effect once the gateway has been rebuilt by the installer. An older gateway or panel keeps the shared
  behaviour. The secure setup preview also keeps one shared address.
- Hardening: `vesselstackctl` runs the sign-in helper with `python3 -B -I`; Boat Chat pages send
  `frame-ancestors 'none'` and `X-Frame-Options: DENY` (the panel already did; it now sends the header too).
  Verify: `python3 -B -m unittest discover -s tests`, then rotate a token on a test boat and check
  `sudo vesselstackctl devices list [chat]` is empty.

**Passphrases at install time:** `get-vesselstack.sh` asks, after a successful install or update
and only on a real terminal without `--yes`/`--defaults`, "Set a Control Panel passphrase now? (recommended)",
the same for a Boat Chat crew passphrase (hidden, typed twice, up to 3 tries, policy errors shown, Enter skips) and
"Pair this phone/laptop with Boat Chat now?" (default no; prints `vesselstackctl panel-link --for chat`). Passphrases
reach `vesselstackctl passphrase set SCOPE --stdin` on standard input only. With `--yes` or `--defaults` nothing is
asked and the commands for later are printed; the final summary says how to sign in (passphrase if set, else
`sudo vesselstackctl passphrase set panel` / `panel-link`) and keeps the token commands as a secondary fallback.
The terminal wizard and browser wizard have optional passphrase fields; they hash with `common/vesselstack_auth.py`
(scrypt) and write only `CONTROL_PANEL_PASSPHRASE_HASH` / `BOAT_CHAT_PASSPHRASE_HASH`. `install.sh` strictly validates
the hash format before changing anything (refusing otherwise), imports each into its sign-in store (panel store as
root; Boat Chat store through the privilege-dropping helper), then deletes the key from the env file; the hashes are
never kept in `vesselstack.env` and are never printed. `vesselstackctl passphrase set-hash panel|chat` (hash on
standard input) is the underlying command. The installer uses `set-hash ... --if-unset` and removes each key as soon as
its own import is settled: it never overwrites a passphrase that is already stored (exit status 3, an "already set"
notice, the key is scrubbed), and a failed import keeps only its own key for the next run. Rollback: `sudo vesselstackctl passphrase clear panel|chat`.

**Pairing links and QR codes:** `sudo vesselstackctl panel-link [--for panel|chat] [--admin]
[--label TEXT]` prints single-use links (`http://HOST:PORT/#pair=CODE`) without DNS, the code as
`XXXXX-XXXXX`, its expiry and a terminal QR code. When the service listens on all interfaces,
it uses the computer name and the IPv4 address the boat computer would use for outgoing traffic
when available. A loopback-only listener uses the SSH tunnel form.
The Control Panel offers pairing under **Add a phone**
(`POST /api/auth/pairing`, authenticated, `Origin` required, returns the link, code, expiry and QR module
matrix; the root panel changes the Boat Chat store only by running `common/vesselstack_authctl.py` as a fresh process with the Boat Chat service user's uid/gid and no supplementary groups, never by forking itself or writing in that directory; `/api/auth/passphrase` on both services is a compare-and-set and answers 409 "passphrase changed, try again" if the passphrase changed between the check and the write). Redemption is
`POST /api/auth/pair` on both services (same `Origin`/`Host` rules and throttle as login). Codes are 10
Crockford base32 characters, only their SHA-256 is stored, they are single use, last 10 minutes, at most 3 may
wait per store, and a redeemed link always remembers the device for 30 days. `--admin` (Boat Chat only) makes
an admin device that passes the admin-code checks. **Security notes:** the QR code is a credential for 10
minutes, so show it only to the person pairing; the code travels in the URL fragment (never sent to the
server or logged) and the page removes it from the address bar before doing anything else; the link is plain
HTTP on the boat network. Requires the vendored `common/qrcodegen.py` (Nayuki, MIT; see
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)). **Rollback:** restore a backup made before the
update; the installer refuses downgrades. Older versions ignore the `pairings` list and the extra file. **Verify:** `sudo vesselstackctl panel-link`, then scan
it from a phone; `sudo vesselstackctl devices list [chat]` shows the new device.

<a id="the-seven-tabs"></a>
## The tabs

On wide screens the header shows **VesselStack Control Panel** and the installed
version. On narrow screens it shows **VesselStack** and hides the version.
The connection state is **Connected**, **Disconnected** or **Locked**.
On wide screens the tabs use a grouped sidebar: **Home**, **Boat data** and
**Apps** are the main group, followed by **Equipment**, **Displays**,
**Settings**, **Backups**, **Updates**, **Repair** and **Add a phone**. On a
phone the bottom bar keeps Home, Boat data and Apps visible and puts the rest in
**More**. **Repair** is the section earlier releases called **Maintenance**; its
link (`?tab=maintenance`) is unchanged. **Updates** shows a number when an update is available. Cards stack in
one column and the page follows your device's light or dark setting.

<img src="images/control-panel-phone-dark.png" width="390" alt="Control Panel Home for the fictional boat Sea Glass at phone width in dark mode, with Home, Boat data, Apps and More in the bottom bar">

*The Control Panel at phone width in dark mode. Fictional sample data.*

### Home

The headline at the top answers whether the boat needs attention, from `GET /api/boat-status`. It is not an alarm.

| Headline | Meaning and next step |
|---|---|
| **Nothing needs attention** | The only green state. It says how many checks it is based on and when it was updated |
| **N things need attention** | Up to three items with their reasons, then an accessible **Show all checks** control. The server returns at most ten, so ten reads "10 or more". The expanded choice is remembered in the browser, including offline. **Open Boat Chat** goes to Boat Chat under Apps. The colour follows the most serious item, so an overdue job or a Signal K `alert` does not look like a boat fault |
| **Some checks are not reporting** | Readings are missing or older than 10 minutes |
| **Nothing is being checked yet** | **Set up boat data** |
| **Checking your boat…** | The first answer has not arrived |
| **Boat checks are unavailable** | A reason and a next step. Never green |
| **Can't reach your boat** | The browser lost the panel. Earlier values are marked **Last known**, nothing is green, and **Retry now** tries again |

<img src="images/control-panel-home-attention-phone.png" width="390" alt="Control Panel Home on a phone: 2 things need attention, listing Battery and Fuel with their reasons, an Open Boat Chat button and an 11.90 V battery reading">

*Two things need attention, shown on a phone with fictional sample data.*

A separate line appears only for software problems on the boat computer: stopped or unknown services, an unfinished
installation, a needed restart or a failed automatic backup, each with a link. Routine service counts,
software version and backup summaries stay on their respective tabs. While Home is visible the headline refreshes every 60 s. The
boat reading is read again when you open Home, come back to the page, press **Retry now** and every 5 minutes,
because that check is much heavier. Nothing is read while the page is hidden.

**Finish setup** highlights the next action after installation and keeps **Other steps** visible for context, so you do not need the installer's terminal output. It shows up to five steps, each as **Done**, **To do**, **Checking…** or **Couldn't check**. The card appears at once: the passphrase and backup steps are answered immediately and the slower checks show **Checking…** until they finish (the page asks again every 1.5 s, at most 12 times). Opening Home sends `GET /api/first-run` for the card, which reads the sign-in settings and backup status. The panel itself sends Signal K requests with the saved read token, to the configured local address only: the battery branch (`electrical/batteries`) and, only when that answers with nothing, `propulsion`, `environment/wind/speedApparent`, `environment/depth/belowTransducer` and `navigation/speedThroughWater`, stopping after about 8 s. It never reads a position, name or MMSI, and sends no Home Assistant request. It also runs `vesselstackctl claim`, which additionally asks each service's public sign-in status with no token (Signal K `/skServer/loginStatus`, Home Assistant `/api/onboarding`). It does not repeat the **Boat data** reading check. Only a real **To do** or a failure that may pass keeps the card open: once the slow checks have settled, later visits use that result while a refresh runs, so a finished setup does not bring the card back, and a hidden card is not shown again while every step is **Done** or **Checking…**. Saving settings forgets the result.

| Step | How the panel decides | If it is not done |
|---|---|---|
| Set a Control Panel passphrase | Whether a passphrase is saved (the panel already knows) | A link that scrolls to the **Sign in** card in **Settings** |
| Create your Signal K and Home Assistant owner accounts | Runs `vesselstackctl claim`, which reports and never creates an account. **Done** only when it printed `claimed:` for every service it named (the text says which, for example "Owner account found for Home Assistant" when Signal K is an existing server and is not checked). Exit 1 with an unclaimed service is **To do**. "Nothing to claim" means there was nothing to check, so the step is left out. A service `claim` prints as "not checked" (a Signal K you run separately, native) is outside what VesselStack manages: it never holds the card open, and the text says Signal K is run separately and its owner account was not checked; when nothing at all was checked the step is left out. Anything else (an unknown answer, a timeout after 15 s, or a missing tool) is **Couldn't check**. `claim` is not strictly read-only: while `VESSELSTACK_DISABLED_COMPONENTS` still lists the retired `heimdall` (spaces inside an item are ignored, as the tool does) it tidies that line in `vesselstack.env`, so the panel does not run it then and shows **Couldn't check** | A link to **Apps**. Open Signal K and Home Assistant from there and create the owner account. The first person to open each becomes the owner |
| Approve VesselStack's read access in Signal K | One read-only request to the configured Signal K address for the battery branch, using the saved read token if there is one. It does not use `vesselstackctl signalk-token status`, which can save a token and restart services. A reply means **Done**. A refusal is **To do**, or says a request is waiting for you when one is pending. No answer is **Couldn't check** | Waiting: approve it in Signal K under **Security**, **Access Requests**, choose **Read Only** and expiry **NEVER**. Otherwise the only way is a terminal on the boat computer: `sudo vesselstackctl signalk-token request` is shown to copy |
| Make your first backup | The backup folder already holds a verified copy | A link to **Backups** |
| Receive your first boat reading | Decided from the Signal K requests above, so it claims only what was checked. Battery data, or when there is none at least one engine, wind, depth or boat-speed reading, is **Done**. Signal K answering with none of those leaves the step out (nothing to wait for is claimed) and the Signal K step says "No readings were seen yet. Open Boat data to check."; no answer is **Couldn't check** | A link to **Boat data**, which checks every kind of reading |

On installed systems the Backups card now shows the last scheduled backup result (the panel looked for it under its working folder before). The card disappears when every step is **Done**. It reports only: no button on it runs a command, and its answer carries no token, passphrase or address. The slow checks run together in one background job, give up after about 16 s and are reused for 20 s, so reopening Home does not start new probes each time. Verify with `python3 -B -m unittest tests.test_first_run`. Rollback: revert `control-panel/first_run.py`, `control-panel/static/first-run.js` and the card in `index.html`.

**Latest boat reading** shows the value and unit, with a short description of
what was measured, where it came from and when it was observed. If the source
has no name or label, you see **Unknown source**.

- **Fresh at last check** means the reading is under 10 minutes old, the limit Boat Chat and the headline use. The browser re-evaluates the server-provided `observed_at` timestamp at 10 minutes and downgrades it to **Over 10 minutes old**; it never upgrades a server-reported stale result. Home offers a compact **Check again** action for an expired, last-known or failed check. This is a one-shot expiry timer plus visibility re-check, not an additional polling loop.
- **Last known reading** means “This is the last reading received. Nothing newer has arrived.”
- **Check failed** is distinct from **No observation**: the former means the check could not complete, while the latter means no sample was available. A small clock-skew allowance prevents a future-dated observation from being called live.
- **Time unverified** means the sample had no usable observation time (or was implausibly future-dated), so the panel does not call it live.

Service controls are under **Apps**. Services that have no app entry, or whose status is unknown, are
listed there under **Other services**. If a check fails, the card shows
a plain message in place of the technical error.

- “VesselStack could not check this system. Try again, or restart the boat computer if it keeps happening.”
- “This system is not installed.”
- “This system has a problem. Open Repair for the details.”

Backup and software management stay on their respective tabs. Equipment list freshness still uses its own 15-minute limit.

- **Backup** shows when the last backup was made and whether the backup drive is
  mounted (read-only; "unknown" when they cannot be read). It warns when there is no backup yet, when the drive is not mounted,
  when the folder is not writable, or when backups sit on the computer's own
  disk instead of an external drive. When scheduled backups are on
  (`VESSELSTACK_BACKUP_SCHEDULE`) it also shows the schedule, whether the last scheduled run
  succeeded, failed or was skipped because another operation was running, and when the timer runs
  next. This is read-only; open **Backups** to change the schedule and apply the plan. A scheduled backup stops the whole stack while it runs.
- **Software** shows the installed version, or the newer version found by the
  last update check, with a link to the Updates tab. It never checks by itself.
- **Back up now** asks for confirmation first, because a backup stops every
  service until it finishes. It runs `sudo vesselstackctl backup`. After the new
  copy is verified, older manual copies made by this computer beyond **Backups to
  keep of each kind** (default 2) are [permanently deleted](REFERENCE.md#backup-retention).
  The dialog says so. Over a connection that may not delete saved copies, nothing
  is deleted.

In the expanded list, each component has a card with its plain name, a status
word (Running, Stopped, Disabled or Unknown) and what it does. Running
components offer **Restart** and **Stop**; stopped ones offer **Start**.
**Configure** jumps to that component's section in Settings. A **⋯** menu on a
core component holds **Disable**, which stops it, removes its container and
keeps it off, including after a restart or **Start all**. **Enable** brings it
back. Optional workers that are not core show **Turn on in Settings** instead.
Stopping, restarting and disabling a component ask in a dialog first.

### Containers

Open **Containers** (under **More** on a phone) to check the software running in Docker on this computer.
For example, if a dashboard stops updating, check both Grafana and InfluxDB.
Select a row for the image, time running, restarts, CPU and memory use.
Search by app or container name. On some Raspberry Pi systems Docker cannot measure memory.
An ≈ marks an estimate from the running processes. Shared pages may count
more than once. If neither method has data, the value is unavailable. CPU can exceed 100% when several cores are busy.

- **VesselStack** manages the core services. Use the controls offered for
  each one. Recent events summarize recognized log messages for managed
  apps. Raw logs may contain passwords or boat data and stay on the computer.
- **Optional apps** include Dockge and Uptime Kuma. Manage these from **Apps**.
  Dockge can see the VesselStack projects even though it does not manage them.
- Other projects are read-only here. Use the tool that created them, such as
  Dockge, to change them. Back up custom projects separately.

Running means the process is up. Check the actual app for fresh readings.
A health check only appears where the image supplies one. The version
comparison uses this VesselStack release’s image choices and works offline.
It does not check online registries for the latest upstream release.
Boat Chat and other services running outside Docker remain on **Home**.

**Operational impact.** Opening this view starts local checks. It changes
no settings. Stop or restart only when docked and after checking which
readings or automations depend on the service. Changing a supported image
version requires internet and a verified backup, and pauses the stack.

**Verify.** Refresh, reopen the app and check that its data is current.
An administrator can compare the list with `sudo docker ps -a`.

**Rollback.** Choose **Start** to bring back a stopped service. For an image
change, restore the verified backup as described in [Updating](UPDATING.md).
Restoring replaces the whole installation and loses newer data.

### Apps

Open **Installed** to check an app, or **App Store** to see what you can add.
[Manage apps](APPS.md) explains what changes, which services pause and how
to undo an action. Installed apps appear in one compact list, with apps needing
attention first. Each row keeps the app icon, name, short description, status,
**Details** and **Open** or the available action together. The App Store keeps
its categories so you can scan what is available. On a phone, the actions form
a full-width row. Find **Settings** under **More**.
For Dockge, choose **App Store → Advanced → Dockge → Details → Install**. The
guided install asks for the existing panel passphrase and explicit consent to
whole-computer Docker access. Keep a fresh Dockge administrator password
separate from the Control Panel password; Dockge can change or delete any
container on the computer. After the operation succeeds, **Set up Dockge**
opens its native administrator screen through secure app access. If that handoff
is interrupted, use **Installed → Dockge → Open** and enter the panel passphrase
again. The Dockge install action is shown only when secure app access is ready;
otherwise follow the secure app access guidance and set the passphrase under
**Settings → Sign-in**. Custom projects are outside VesselStack's managed
backup and restore set and need their own copies.

### Equipment

*New in 0.11.0.* Equipment pins a reading you have checked (a battery bank voltage or a generator-hours
counter) to Home, with an optional mirror to the onboard Homepage. If Homepage is installed, VesselStack syncs that mirror automatically.

![Control Panel Equipment tab for fictional Sea Glass sample data: a reading kind, configured feeds, candidate readings, an equipment name field and the Pin to Homepage and Save for later buttons](images/control-panel-equipment.png)

*Equipment, with fictional Sea Glass sample data (Sea Glass · Yanmar 3YM20 · Sample; no real vessel, address or reading).*

1. Choose the reading kind and select **Find readings**. The panel reads `SIGNALK_URL` and
   `HOME_ASSISTANT_URL` and lists each feed's state and the candidate readings it found, each with its
   source, unit and observation time.
2. When two feeds report the same reading, choose **Use this reading** on the candidate that belongs to your equipment.
3. Type a name and select **Pin to Home**. Home updates the named tile only when the exact source
   binding reports a reading. If that source is stale, disconnected or unavailable, the tile says so and
   keeps the last observation time. Pins are visible to anyone who can open the local Homepage; nothing
   is sent to VesselTwin or any cloud service.

Use **Settings** to change a feed address or your Home Assistant token.
If Signal K asks you to sign in, VesselStack needs permission to read it.
Open **On the boat computer**. The instruction says “Run this command, then approve the request in Signal K.”

```bash
sudo vesselstackctl signalk-token request
```

Things to know:

- **Feed URLs must be IP addresses or `localhost`.** Set `SIGNALK_URL` and `HOME_ASSISTANT_URL` (Settings) as
  an IP address in its usual form (for example `127.0.0.1` or an address on your boat network) or as `localhost`.
  A host name such as `boat.local`, a short or numeric form (`127.1`, `2130706433`), `localhost.` and an
  IPv4-mapped IPv6 address are refused with the feed state "Use an IP address", because the Signal K read
  token and the Home Assistant token are sent only to the literal address, never to whatever a name
  resolves to. Only local network and loopback addresses are checked. A secured Signal K server needs a read
  token: run `sudo vesselstackctl signalk-token request` on the boat computer and approve it in Signal K.
- **Save for later** keeps a draft (not a pin) that Equipment restores the next time you open it.
- **Remove from Home** hides a pinned reading's tile and keeps the record; choosing the same reading again
  pins it back.
- **Replace equipment** is for new hardware: the old record keeps its last observation and the replacement time.
- **NMEA 2000 source addresses.** A pin is tied to the reading it was made from, including the Signal K source
  label (for example `can0.43`). If the NMEA 2000 source address behind that label changes (a device re-addresses
  after a power cycle or is replaced), the reading no longer matches: pin it again, or use Replace equipment to
  keep the history.
- If an optional Homepage mirror was saved but could not refresh, retry **Pin to Home** or run
  `sudo vesselstackctl homepage sync`. Saving answers "VesselStack is busy" (409) only while another operation runs.
- Mappings, pins and the draft live in `config/equipment.json` (included in the normal backup). At most 256
  active records; names and labels may not contain control, direction-changing or invisible characters.

Details and rollback: [README: Add equipment from the dashboard](REFERENCE.md#add-equipment-from-the-dashboard).

<a id="set-up-boat-data"></a>
### Boat data

*New in 0.11.0.* A guide for connecting a data source and checking, as separate pieces of
evidence, what the boat computer can actually see. It does not add sources or equipment and does not change
settings.

![Boat data page for fictional Sea Glass sample data: a fresh battery voltage reading, Check for a reading, Add equipment, the Data source choice and Technical checks](images/control-panel-setup.png)

*Boat data, with fictional Sea Glass sample data (Sea Glass · Yanmar 3YM20 · Sample; no real vessel, path or reading).*

- **Latest boat reading** shows the value and unit, with **Fresh at last check**, **Last known reading**,
  **No observation** or **Check failed**, plus an instrument heading, source and observation time. Speed stays in knots. Depth follows `BOAT_UNITS`
  in feet or metres. The panel rounds voltage to two decimal places and other values
  to one. Stored precision stays the same. Choose **Check for a reading** to try again or **Add equipment** to open Equipment.
- **How does your boat data arrive?** Select **Data source** to see the next steps immediately. This does not save a new choice. **Start again** appears only after you select a route or when an older choice is saved, and clears that choice.
  NMEA 2000 and Existing Signal K offer a shortcut to the relevant field in Settings.
  Use the setup instructions beside the selected route for NMEA 0183, Wi-Fi,
  Ethernet or Bluetooth, then return to **Check for a reading**.
- In **Apps → Home Assistant → Details**, look for **Boat dashboard** to find an existing dashboard. To preview one, run `sudo vesselstackctl ha-setup plan` on the boat computer. Follow the [Starter sensors and dashboard (Home Assistant)](REFERENCE.md#starter-sensors-and-dashboard-ha-setup) setup guide; the Control Panel does not install or open a dashboard for you.
- **Technical checks** shows adapter discovery, traffic, saved history, local storage and the history destination.
- **Optional features** links to settings and guides for displays, Home Assistant Bluetooth, scheduled backups and local history.
- **Start again** clears the saved choice, including when its file is damaged.

<img src="images/control-panel-setup-phone-dark.png" width="430" alt="Boat data page for fictional Sea Glass sample data on a phone in dark mode, with the More button in the bottom bar">

*The same page at phone width in dark mode (fictional Sea Glass sample data).*

Details and rollback: [README: Boat data](REFERENCE.md#set-up-boat-data).

#### Update a single component (experimental)

![Home Assistant details under Apps with the Update Home Assistant dialog open: an Experimental label, the recommendation to wait for the VesselStack release, warnings and an empty version field with an example](images/control-panel-component-update.png)

*The Update version… dialog for Home Assistant, shown with fictional Sea Glass sample data.*

Wait for the next VesselStack release to get the version tested with the rest of the stack.
If you need a newer version sooner, read the [limits, update steps and recovery instructions](UPDATING.md#update-one-component-experimental).
Under **Apps**, choose **Update version…** for the running service (under **Other services** if it has no app entry).
The dialog shows your configured version. After you confirm, VesselStack checks the backup folder before downloading the image and again before making the mandatory verified backup. By default, an unmounted drive stops the update. Mount it at the shown path and run again, or change the backup folder in Settings. By default, if the drive disappears during the download, the running stack and settings remain unchanged. If the update fails, check the operation details for the recovery command.

### Settings

![Control Panel Settings with the Vessel topic open, one edited field and the save bar](images/control-panel-settings.png)

*Settings: grouped topic disclosures and a save bar after a field edit; **Apply saved settings** is at the top.*

**Secure app access** appears above the topic list. Open it when you need to
prepare or enable private-network app links.

The backup folder, schedule, time, number of copies and the "allow scheduled backups on the system disk" switch are not in Settings. **Settings → Storage & history** links to the **Backups** tab, where they are edited. They are still saved in the same settings file and checked by the same rules, so nothing stored changes and a save from either place leaves the other values alone.

Choose **Save and apply** to put edits into effect now. Affected services may
restart. Settings topics are expandable rows in one divided list. Open a
topic to edit it; longer guidance appears inside the open topic. On a wide
screen, fields within a topic use two columns. They stack into one column on a
phone. **Save only** writes your changes to disk. To use them later, open the
**Apply saved settings** explanation and choose its action with no unsaved edits,
even on another device. The
save bar appears after you change a field or when a saved-settings reminder is pending in this tab.
A reminder can survive a refresh, but it cannot tell you what another device applied.

Topics are grouped by the task they support: **Your boat** contains vessel identity
and Homepage choices, **Connections** contains network, Signal K, Home Assistant,
Boat Chat, AI provider and Displays, and **Advanced** contains rarely needed
service, receiver, storage and installation settings. The groups only change the
layout; section names, field focus, deep links and saved values stay the same.

- Ordinary topics start closed. The **Advanced** heading is always visible and
  each advanced topic starts closed. Deep links, setup
  shortcuts and validation errors open the relevant topic automatically, and
  the page keeps your disclosure choices while it refreshes saved settings.
- **VesselTwin** and **Sign-in** are secondary disclosures below the settings
  list. Open **Sign-in** to change the passphrase, pair a phone or revoke
  devices. Security warnings and restart consequences remain beside the action
  that causes them.
- The **Boat Chat** section includes provider choices and provider-specific
  fields. **Advanced** contains less common ports, firewall lists and custom
  web addresses.
- **In 0.17.0.** The **AI provider** section keeps the primary
  and fallback choices together. **Local (offline)** keeps answers on the boat.
  Hosted providers can incur fees and send the allowed prompt context off the
  boat. Provider keys remain write-only and the panel shows only whether a key
  is set. Saving settings does not send a provider request. **Save and apply**
  writes configuration and can pause or restart affected services.
- **Vercel AI Gateway** is pinned to `https://ai-gateway.vercel.sh/v1`.
  `BOAT_CHAT_BASE_URL` is not used for it; remove any legacy override after
  migrating. For **OpenAI-compatible**, enter an HTTPS base address ending in
  a path such as `/v1`, the exact model ID, and a new API key whenever the
  destination changes. HTTP is accepted only for an exact loopback local
  service. The service rejects credentials, queries, fragments and redirects
  on keyed requests.
- The read-only **VesselTwin** card shows installation settings. Choose
  **Open Signal K admin to pair** when available to check installation.
  You need no VesselTwin account for VesselStack. Nothing is sent until you
  [pair the plugin and turn sending on](VESSELTWIN.md).

- **Choices instead of blank boxes.** Settings with a short list of sensible answers
  now show a picker, and its last entry (for example **Other…** or **Custom…**) reveals
  the original text box. This covers boat type, Boat Chat models (the list follows the
  chosen provider; **Provider default** lets the provider decide), the Ollama address,
  AWS region, low-battery voltage (**Off**, or 12 V, 24 V and 48 V bank presets), alert
  repeat and stale-data times, Signal K and AIS-catcher versions (**Follow the release
  (recommended)** or **Keep a specific version…**), CAN speed (**NMEA 2000 (250000)**),
  how long raw readings and health numbers are kept, the system log size limit and the
  Home Assistant address. Stored values are exactly the same strings as before, so the
  settings file format is unchanged. A saved value that is not in a list shows as
  **Other** with the value filled in, and saving without touching it keeps it as it was.
  The address settings for data services, Home Assistant, Boat Chat
  and Node-RED use the same **This computer only** or **Devices on the boat network**
  choice as web pages; a specific address is still available under **Advanced**.
  Changing the data services or Node-RED from this computer only to anything else
  (a radio or a typed address) asks you to confirm when you choose **Save only** or
  **Save and apply**; Cancel sends nothing. The Control Panel's own address is not one
  of these choices: it stays a plain text box with its original help. The
  watchdog, scheduled backups and remote access pickers use plain words (for example
  **Every Sunday**) in place of `weekly`.
- Some lists come from the boat computer itself. **Timezone** is a searchable box
  of system time zone names. **Untrusted network interface**, **CAN interface** and
  **AIS receiver device** list the connections and USB devices found (AIS keeps **Any USB
  receiver (recommended)**). **Bilge alert entity** and **Shore power alert entity** list
  Home Assistant sensors, switches and binary sensors when the Home Assistant address and
  token are saved and Home Assistant answers. Settings never waits for it: the first load
  shows the text box and a note, the panel asks in the background (one request at a time,
  remembered for 30 s) and the list fills in shortly after, without touching unsaved edits.
  The read uses the same
  restricted reader as the equipment pages: it sends the token only to an IP address on
  the boat's own network, and the token is never shown or logged. If nothing is found, or
  the list is not available (Home Assistant did not answer, the address is a host name or
  the token was refused), you see the original text box (with "Connect Home
  Assistant to choose from a list." when no token is saved). A saved value that is not in
  a list is kept. A blank saved value that means "use the default" shows that default as
  chosen (alert repeat 60 minutes, stale data 15 minutes, system log 200 MB, Prometheus
  30 days) and writes nothing until you change it; picking that default again keeps it
  blank. The Signal K and Home Assistant addresses show **Not set** until chosen, because
  a blank address means not configured.
- Choosing a shorter window for **Keep raw data for** than the saved one asks you to
  confirm first, because raw readings older than the new window are permanently
  deleted the next time settings are applied. Cancelling keeps the saved setting.
- Settings that used to say they apply "when you reinstall" or "when you rerun the
  installer" take effect when you choose **Save and apply**; both run the same install.
- Every field has plain help text, with setting names and commands shown clearly
  where needed. For example, **Publish this panel on the tailnet** explains
  that Tailscale shares the panel over HTTPS on “your private Tailscale network (your tailnet)”
  while the panel itself stays on this computer. Mistakes show inline, next to
  the field. The server checks the timezone against the system's timezone list (a valid IANA
  name such as `Europe/Lisbon`; some legacy aliases like `US/Eastern` may be
  rejected on systems that moved them to `tzdata-legacy`), boat length (above 0,
  up to 500 m), beam (above 0, up to 100 m) and CAN speed (whole number, 10000
  to 1000000). Only fields you edit are checked, and a save with any problem
  is rejected with a message per field, so nothing is half-saved.
- Secrets are write-only. The panel reports only whether one is set; leave a
  secret blank to keep its value, or use the explicit **Clear stored value**
  checkbox. Clearing an optional integration token disables that credential;
  clearing a required installer-managed password or token makes the installer
  generate a replacement the next time settings are applied, and dependent
  clients must then be updated.
- The save bar at the bottom shows how many changes are waiting. **Discard**
  resets the form to the saved values. **Save only** writes the configuration
  atomically with mode 600 and keeps a rollback copy under
  `/opt/vesselstack-data/control-panel/config-backups/`; it does not restart
  anything. **Save and apply** renders and installs the saved settings (see
  [Backup, update, apply and reinstall](#backup-update-apply-and-reinstall)).
- The Telegram and telemetry-indexer switches take effect when settings are
  applied. Configure the Telegram bot token and allowed chat IDs before enabling
  the worker. Disabled workers cannot be started from the component cards.
- The opt-in alert settings (**Boat alerts to Telegram** and the `ALERT_*` fields in the Boat Chat section) also apply
  when settings are applied. Blank thresholds and entities leave those alerts off; the chat ids and heartbeat URL are
  write-only. See the [technical reference section Alerts](REFERENCE.md#alerts).
- Changing the panel's own listener or port takes effect when the panel
  restarts: use **Repair → Restart Control Panel**.

### Sign-in

At the bottom of Settings, **Add a phone** is described above and **Sign-in** lets you set or change the passphrase (the current one is
asked for unless you unlocked with the token), and see **Signed-in devices** with
name, when it signed in, last seen, when it expires and **this device**.
**Revoke** signs one device out immediately; **Revoke all devices** signs out
every device including this one. Changing the passphrase signs out every other
device. These changes take effect immediately.

On the boat computer, run `sudo vesselstackctl devices list`,
`sudo vesselstackctl devices revoke ID`, `sudo vesselstackctl devices revoke-all`,
`sudo vesselstackctl passphrase status` or `sudo vesselstackctl passphrase clear panel`.

**Rotating a token signs out every device.** A new `CONTROL_PANEL_TOKEN` (re-running the installer with a
different value) revokes all Control Panel devices and waiting pairing links; a new Boat Chat access code
saved under Settings revokes all Boat Chat devices and links (the save reports how many were signed out, or
the command to run if that failed). To do it by hand: `sudo vesselstackctl devices revoke-all` (panel) or
`sudo vesselstackctl devices revoke-all chat`. Admin pairing for Boat Chat uses the admin code Boat Chat
actually enforces (its Settings-page value first, then `config/boat-chat.env`).

In **Settings → Homepage**, select a VesselStack palette, heading, tile layout, and clock. Choose
**Save and apply**, or **Save only** and later **Apply saved settings**, then reload Homepage.

### Displays

The Displays tab shows your ESP32 instrument displays and the data they can show, and lets you change
a display's colour theme and pages and send the result to the screen. Looking is read-only; changes
happen when you press **Save**, **Start** or **Save and upload**. The tab opens when
you pick it (it does not poll), and **Refresh** reads it again. The Settings tab's Displays section
links to it.

- **One card per display** with its name, id, board, colour theme and a firmware chip:
  **Firmware sent** (the last successful upload matches your saved settings), **Changes not on screen** (the settings changed after the firmware was built, or
  a newer build exists than the one flashed), **Not on the screen yet**, **Sending failed** or
  **Unknown**.
- **A preview of every page**, drawn from the same geometry the firmware generator uses (the panel
  does not repeat layout maths) with the display's theme colours: the round screen, the safe area, the
  header and page dots, tiles, status cells, tank bars and gauges. **Day / Night** switches the
  palette and **Normal / OK / Warning / Alarm / No data** shows how each severity looks. Values are
  live numbers from Signal K when the data list has them, otherwise a dash. It is labelled
  **Approximate preview**; the display is the final word on spacing and fonts.
- **Colour theme** swatches for `classic`, `high-contrast`, `daylight` and `ocean` with the current one
  marked. Press **Edit theme and pages**, pick a swatch and the preview changes at once; nothing is
  stored until **Save**. (Going back to an older VesselStack: run `set-theme ID classic` first.)
- **Editing**: **Edit theme and pages** opens a private draft. Choose a page by name or select
  **Add page**. Set its name and layout, then use **Add values** to search within that page. You can
  reorder pages or values, remove them, and preview layout and item changes before saving. The editor
  shows capacity, required items, and fixed slot roles. Values from a detected or configured source can be added directly. When no source
  is detected for a catalog value, select the suggested source from the dropdown. Gauges and tank
  bars show the range defined for the value. **Count in alarm banner** is optional. **Done** closes an
  unchanged draft. **Cancel** asks before discarding edits. **Save** keeps the settings on the boat
  computer. If the saved settings changed elsewhere, the panel keeps your draft and offers a reload.
- **Apply to screen** opens the upload dialog. Choose **By USB cable** (the first upload) or
  **Over Wi-Fi**. The USB picker prefers stable device names and also checks for USB serial ports
  without one. **Refresh** rescans after you plug in the screen. Wi-Fi uses the last successful
  address or `vs-ID.local`; an IP address is more reliable. A new Wi-Fi address requires explicit
  confirmation. For an edited draft, **Save and upload** saves before starting the upload. Cancelling
  the dialog keeps the draft. Wi-Fi updates remain unverified on hardware. The first build can take
  10–15 minutes and needs about 3 GB free. Backups, updates and settings changes wait while the
  upload runs. The
  progress panel shows a stepper from the `STAGE:` lines (Preparing, Building, Sending, Done), a
  **Details** tail of the output and, on failure, a **To fix:** banner. Apply is disabled, with the
  reason and the command to run, when readiness blocks it (no Wi-Fi stored, no data password, no
  Docker). Disk space is checked when compilation is needed.
- **History** lists the settings backups (`display history`) with **Restore**. When the previous
  firmware is still what the stored `firmware.prev` is, **Put previous firmware back** runs
  `display flash ID --previous` (never `--force`) after you restore the matching settings.
- **Pages** with their layout and the items on each (labels from your instruments, notifications and
  Home Assistant items). Clicking a page previews it.
- **Upload and live data checks** show whether the display bridge is enabled, the required credentials
  are stored, and MQTT is configured to listen on the network. The checks also show missing build tools
  and low disk space. After upload, check the physical screen for live readings.
  If MQTT is not reachable, set only `MQTT_BIND_ADDRESS` in
  `/opt/vesselstack/config/vesselstack.env` to the boat computer's trusted LAN
  IPv4 address and rerun the installer. Use the settings path shown in the checklist
  if yours differs. Check whether your firewall allows the display to connect.
- **Available data**: a searchable, grouped list of the Signal K values a page can show, with badges
  **Live**, **No live data**, **Uncatalogued** and **Used on** a display, and the current value when it
  is live. Opening the tab asks your Signal K server once (at most every 30 s) which values have data;
  if it cannot be reached the list still shows, without live values.

Endpoints (all POSTs need the unlock token and the panel's Origin, JSON only, at most 1 MiB; payloads
go to the tool on stdin, never on a command line): `POST /api/displays/save` (`set-pages ID --if-revision
REV --stdin`; 409 when an operation is running or the revision changed, 400 for invalid pages),
`POST /api/displays/deploy` `{id, method: "ota"|"serial", target, confirm_new_target?}` (`display deploy ID --ota|--serial
TARGET --progress`, an operation holding the lifecycle slot; the OTA target must be an IP address or a
plain host name without a `%` scope id and not a name ESPHome reserves (`bootsel`, `mqtt`, `mqttip`, `ota`, `serial`, `COM*`), the USB target one of the listed serial ports), `GET /api/displays/history`,
`POST /api/displays/restore` `{stamp, revision}` and `POST /api/displays/rollback` `{id, method, target, confirm_new_target?}`
(`display flash ID --previous ...`; 409 while another operation runs).

**What was last sent (`last-flash.json`).** After every successful upload the tool records, in the root-only
`build/displays/ID/last-flash.json`, when and how (USB or Wi-Fi), the target, the image and VesselStack version
(hashes only, no password). The panel uses it to prefill the Wi-Fi address and the method of the Apply dialog, to say
**Credentials changed since this was sent** when the Wi-Fi or data password was rotated afterwards, and to decide whether
the previous firmware can be put back.

**Wi-Fi address confirmation.** The firmware image contains this boat's Wi-Fi password. The Apply and Put-previous-firmware
dialogs prefill the address that worked last time; entering any other address (or any address when none worked yet) shows a
checkbox, "Send firmware, which contains this boat's Wi-Fi password, to ADDRESS", and the button stays disabled until it is
ticked. The server enforces the same rule: a Wi-Fi request whose target differs from the last successful one is refused with
400 unless it carries `confirm_new_target: true`. USB uploads need no confirmation.

**Putting the previous firmware back.** The button appears only when the previous image was built from exactly the current
settings and credentials (otherwise the upload would be refused). The usual route is **History → Restore** of the saved copy
that was current when that older firmware was built; once the settings match, **Put previous firmware back** appears on the card.

**Builder image.** A missing ESPHome builder image does not block Apply: the checklist shows it as a to-do (about 250 MB, needs internet),
and when the computer is offline the deploy fails with a `To fix:` hint. This is accepted behaviour.

Adding a display and entering Wi-Fi stay on the boat computer, so passwords never pass through this
page. In **Displays → Add your first display**, choose the supported board and enter a display ID
and name. The handoff accepts the same display IDs as `displays/schema.py`, allows one-character IDs,
and limits names to 32 printable characters. It renders a POSIX single-quoted
`sudo vesselstackctl display add ID --board BOARD --name='NAME'` command, including safe escaping for
apostrophes, and refuses an unknown board before showing a command. Then run
`sudo vesselstackctl display wifi` on the boat computer. Nothing from the secrets file reaches the
browser: the panel shows only yes/no for stored passwords. Verify by running
`node tests/test_control_panel_ui.cjs`, `node tests/test_control_panel_layout.cjs` and
`node tests/test_owner_setup_integrations.cjs`. Rollback: nothing is changed by this tab, so there
is nothing to roll back.

### Updates

![Control Panel Updates page showing installed version 0.20.0 and a Check for updates button](images/control-panel-updates.png)

*Updates: nothing is contacted until you press Check for updates.*

The tab shows the installed version and, if the running panel differs from it,
a note to restart the Control Panel. **Check for updates** is the only thing
that contacts `github.com`; nothing about your boat is sent. The result is
either "You're up to date" or the newer release with a link to its release
notes on GitHub and a **Back up & install** button.

**Include early test releases** adds GitHub pre-releases to the check. They are
for testing; leave it off on a boat in regular use. The 0.5.x panels called the
same switch "Include lab prereleases"; an owner updating from 0.5.x uses that older name.

**Back up & install** asks in a dialog (when the backup drive is not mounted, a longer one, see
[When the backup drive is not mounted](#when-the-backup-drive-is-not-mounted)), then runs the update in a detached
worker so it survives the panel restarting. It:

1. downloads the release archive and its checksum file from GitHub and checks
   the size, the SHA-256 checksum and the digest GitHub reports;
2. unpacks it and runs the installer's checks (`--dry-run`);
3. takes a backup with `vesselstackctl backup --require-mounted`, so the update
   stops here if the backup drive is not mounted (unless you chose another way in the dialog
   described below, in which case it mounts the drive or backs up to the system disk first;
   with **Install without a backup** it makes no backup at all);
4. runs the new installer with `--config … --start`;
5. restarts the Control Panel and waits for it to report the new version.

The panel and the services may be interrupted for a few minutes. The page
reconnects by itself, and the banner confirms the new version. The panel checks
the archive against its published checksum; verifying the signed release tag is
a separate step you can run yourself (see
[Updating](UPDATING.md#verify-a-release-tag)).

**Advanced: install a reviewed release folder** is for a release you already
downloaded, checked and unpacked on the Pi under `/var/lib/vesselstack/releases`.
**Back up & update from folder** runs `vesselstackctl update FOLDER`, which
takes its own backup first. It shows the same dialog when the backup drive is not mounted.

### When the backup drive is not mounted

Before **Back up & install** or **Back up & update from folder** the panel checks the backup folder.
If it is on a mounted drive, the usual confirmation appears. If the folder is under `/media` or
`/mnt` and that drive is not mounted (or the folder is not on an external drive at all), a dialog
lets you choose, for this one request only. Nothing you pick here is remembered, and
`vesselstack.env` and `/etc/fstab` are not changed:

| Choice | What happens |
|---|---|
| Mount the backup drive now | Only when `/etc/fstab` has an entry for the folder. |
| Mount a listed drive | Connected USB drives (ext4 recommended, exFAT allowed) that are not part of the system disk; refused and already-mounted drives are listed with the reason. The panel only sends the drive's UUID; the root side lists again and mounts nothing else. Mounted with `nodev,nosuid,noexec`; the mount folder must be empty. |
| I plugged the drive in; check again | Reads the list again. |
| Back up to the system disk this once | Saves to `/var/backups/vesselstack` on the SD card, not into the unmounted folder. Refused when the data would not fit. Not recommended. |
| Use a different backup folder | Saves the folder as the **Backup folder** setting, then checks again. Unavailable while Settings has unsaved edits. |
| Install without a backup | Needs the box **I understand there is no backup to restore if this update fails**. No backup is made; the result banner says so. |

The system-disk and no-backup choices are not offered, and the server refuses them, when
`vesselstack.env` or the panel's own environment contains `VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false`;
the update worker checks again right before it skips or redirects the backup. The `backup` field is
accepted only for the `update` and `update-release` actions (other actions get a 400). The choice is
recorded in the operation record as `backup_mode` / `backup_skipped` for display only; it is never
written to `vesselstack.env` or reused. A drive mounted by UUID is checked after the mount
(its filesystem UUID must match) and unmounted again if not. The mount runs as root
outside the panel's own sandbox (in the update worker, or a transient `systemd-run` unit limited to 300 seconds
for the folder update). This cannot help the upgrade that delivers it: the Control Panel worker uses the controller and panel that are already installed, so for the upgrade to 0.6.2 itself mount the drive by hand or run the update from a terminal. Rollback: `sudo umount` the drive.

![Control Panel Updates page with a fictional newer release 0.20.1 listed and a Back up and install button](images/control-panel-update-available.png)

*After a check, a newer release appears with its notes and a Back up & install button. The 0.20.1 release shown is fictional.*

**An update that did not finish.** The installer records `config/install-in-progress` at its first change and removes it only after the services have started. While it exists, every page shows a notice ("The update to X did not finish...") instead of the "newer Control Panel installed" notice, and `/api/status` carries it as `install_incomplete` (version, previous version, start time, backup path). Updates then lists that same release with a **Finish this update** button, even though its version is already recorded as installed. It uses the normal update flow, including the backup choice. When a pre-update backup was made, the notice names it, leads with a **Backup & recovery** link where you can restore it in the browser, and keeps the terminal command (`sudo vesselstackctl restore <backup> --yes`) as the fallback for when Restore is not offered (it needs the secure Control Panel connection or the boat computer itself). Only the marker file enables this; a release older than the marker's version stays refused. Rollback: restore the named backup.

### Repair

![Control Panel Repair page with the Start and stop, Setup and repair and History storage groups](images/control-panel-maintenance.png)

*Repair: jobs that fix the software, each described before you run it. The Panel group is further down the page.*

| Group | Button | What it does | Command behind it |
|---|---|---|---|
| Start & stop | **Start all** | Starts every enabled service that is stopped. | `vesselstackctl start` |
| | **Restart all** | Stops and starts every service; live data pauses for under a minute. | `vesselstackctl restart` |
| | **Stop all** | Turns off every service. The Control Panel stays available. | `vesselstackctl stop` |
| Setup & repair | **Check setup** | Checks saved settings and this Pi; changes nothing. | `install.sh --config … --dry-run` |
| | **Reinstall & start** | Re-applies saved settings and restarts every service; live data pauses for about a minute. Unsaved Settings edits are not included. | `install.sh --config … --start` |
| | **Go to Settings** | Applying a change is done with **Apply saved settings** on the Settings tab. | none |
| History storage | **Provision history** | Creates the places where history is kept and the small job that builds one-minute averages. Safe to run again. | `installer/scripts/bootstrap-influx.sh` |
| Panel | **Restart Control Panel** | Restarts only the panel. Boat services keep running and the page reconnects in a few seconds. | detached `systemctl restart` of the panel service |

From version 0.22.0, with approved changes on, **Stop all** and **Restart all** wait until every heater is confirmed off. See [Changes](#changes).

Backup settings, **Back up now**, saved copies and the restore commands are under **Backups**.

## Connect your AI

Available in version 0.21.1. Choose **Connect your AI** to pick an AI service for Boat Chat, test a key, save it and turn boat lookups on or off. In easy mode, a device signed in on a private network can enter keys, over unencrypted HTTP. In strict mode, as in 0.21.1, keys are taken only on the boat computer itself or through the trusted secure Control Panel. Saving restarts Boat Chat. **Boat lookups** is changed here and does not appear in **Settings**.

- **Operational impact, verify and rollback:** see [Connect your AI](BOAT_CHAT.md#connect-your-ai) and [Boat lookups](BOAT_CHAT.md#boat-lookups).

### Changes

The **Changes** section of **Connect your AI** is where you approve, reject and remove automations that Boat Chat proposed, reset a heater's run limit, enter the Home Assistant administrator token and turn changes on or off. It is off by default. **No heater is allowed** until you choose it under **Allowed heaters**.

- In easy mode, a device signed in on a private network can approve, remove, reset and enter the token, over unencrypted HTTP. In strict mode these need the secure panel or the boat computer itself. A heater approval and a run limit reset also need your passphrase (the boat code in easy mode). Any paired panel device is an administrator.
- **Allowed heaters** (new in 0.22.0). You allow each electric heater here before Boat Chat can propose an automation for it. Allowing is stricter than approving: it needs [Secure app access](APPS.md) or a browser on the boat computer, plus your passphrase, so ordinary boat Wi-Fi is refused even in easy mode. **Stop allowing** needs no passphrase and follows the connection rule above. If it is refused or unconfirmed, use the breaker. See [Allowed heaters](BOAT_CHAT.md#allowed-heaters) for the statements, outcomes and limits.
- **Start**, **Stop** and **Restart** for Home Assistant stop the write service first and start it again, so it can tell its heaters to switch off while Home Assistant still answers. A heater can turn off when you use these buttons.
- From version 0.22.0, **Stop** and **Restart** then check that every heater is off. So do **Stop all**, **Restart all** and every update, including **Update version…** for any component. If one is not, the action does not run, the write service runs again (unless it is turned off) and a red message names the switches. Check the heater, or switch it off at the breaker. To go on anyway, choose **Continue** and tick **I have checked this heater, or switched it off at the breaker.** It counts for that one request and keeps your backup choice. With no heater installed nothing is held, and if you never turned changes on nothing is checked. Heaters get no permit until a held action ends; for a component update that includes the download. A rule being removed because it acts on a temperature sensor is held in the same way until its switch reads `off`. **Backup**, **Apply saved settings** and **Reinstall & start** are not held. See [Stop, backup, restore, update and uninstall](BOAT_CHAT.md#stop-backup-restore-update-and-uninstall).
- From version 0.22.0, **Reset run limit** is refused unless the switch reads `off` at that moment.
- Each change shows the switch's own name beside the title that Boat Chat chose. Values Boat Chat reports you did not give are named in the card.
- A heater that cannot be seen is shown in red: **VesselStack cannot see this heater. It was last on. Check it now.** It appears and clears without a reload. The card also gives the `forget` command, for a relay that has no power because you switched it off at the breaker. The card also says when a heater came back from a backup, or its automation was edited.
- There is no button to give up on an automation. See [When an automation cannot be removed](BOAT_CHAT.md#when-an-automation-cannot-be-removed).
- The list shows the most recent history only, and says so.
- **Operational impact, verify and rollback:** see [Approved Home Assistant changes](BOAT_CHAT.md#approved-home-assistant-changes).

### Your own AI app

Not usable yet: the `vesselstackctl agent-mcp` and `agent client` commands this section runs are not in VesselStack, so it reports that it cannot check or change anything. It is off by default. **Claude Code** and **Codex** are the supported apps. Claude Desktop, ChatGPT and websites are not.

- What the app looks up leaves the boat for the AI company it uses. The section lists what that is before you turn it on. Boat lookups caps it: off gives no boat data, read only allows no proposals. When it is too low, an unticked box, **Also turn on Boat lookups**, raises it with the choice you make; no AI service needs to be saved, and none is agreed for Boat Chat by it.
- **Turn on, widen or add an app:** sign in, use Secure app access or a browser on the boat computer, and type your passphrase (boat code). **Turn off** and **Remove** need no passphrase and follow the approval connection rule under [Changes](#changes).
- A new key is shown once. Its commands read it from `VESSELSTACK_MCP_TOKEN`, so it stays out of your shell history. Keep the app's permission prompts on.
- A proposal expires after 15 minutes and is approved under **Changes** on the boat.
- Changing the Control Panel passphrase removes every connected app. If that fails you are told, and the new passphrase stands.
- **Verify:** **Last used** changes after the app reads something. **Roll back:** **Turn off**, or **Remove all apps**.

## Backup & recovery

Open **Backups** from Home or the **More** menu on your phone. The page works without internet. In easy mode, any device signed in on the boat network can use saved copies, over unencrypted HTTP. In strict mode, use the [secure Control Panel](APPS.md) on boat Wi-Fi or open the panel on the computer itself. A sign-in and a same-origin browser request are required. On a connection that may not delete saved copies, **Back up now** also deletes nothing, and saving a smaller number to keep, or replacing an invalid one, is refused.

1. **Check storage.** Connect a trusted external drive and mount it under `/media` or `/mnt`. Select its backup folder or enter a folder. Changing the folder leaves existing files in place. Switch back to see those copies again. A copy on the boot disk cannot protect you from disk failure. Backups on a missing drive remain unavailable until you reconnect it.
2. **Choose a plan.** Scheduling starts off. Choose every day or every Sunday, the boat computer’s local time and how many backups of each kind to keep. The default is 2 and the range is 1–365. The number applies to scheduled, manual and before-update copies. Save and apply when services can restart. Applying also puts other previously saved settings into effect. Check the next run. The timer can start up to 15 minutes late. A missed run while the computer is off is skipped.
3. **Make a copy.** Choose **Back up now** when you can pause services. If the drive is missing, reconnect it and check again. You can mount a listed drive or explicitly choose a one-time copy on the boot disk when permitted. This does not change scheduling. Each backup stops dashboards and logging for several minutes. After a new copy verifies, older copies of the same kind made by this computer beyond that number are [permanently deleted](REFERENCE.md#backup-retention); remove other copies yourself with **Delete**. The backup made during **Restore…** deletes nothing. Leave room for three times that number, plus one.
4. **Check saved copies.** History lists up to 500 recent archive and checksum pairs in the chosen folder and the default local backup folder. Manual copies and pre-update copies from 0.21.1 or earlier share a filename format. Only private folders and files owned by the system are eligible. Verification reads the archive and runs the same checks as the recovery command. It cannot prove the hardware will boot. **Download** creates a ZIP with the original archive and its checksum. The ZIP is unencrypted and contains credentials and private data. Store it securely. **Delete** permanently removes the selected archive and checksum. Keep a separate verified copy.

### Recover a saved copy

Choose **Restore…** on the copy you want to recover (for a copy recorded locally by this version). The panel
takes you through four steps: it checks the copy, you make a fresh backup, you type `RESTORE`, and the restore
starts. The restore stays unavailable until the check passes and the fresh backup finishes. **Verify**,
**Download** and **Delete** are under **More**. In strict mode, on an unprotected connection **Restore…** explains why it is
unavailable and offers **Set up secure access**. The server checks the copy again against a separate local
record, stages it privately on the system disk and starts the existing transactional restore. You need room for
both the compressed copy and the restored installation. Services restart. Reconnect using the restored settings
and sign-in details. Check your apps and readings. If recovery fails, follow [recovery and rollback](UPDATING.md#rollback) before trying again.

![Control Panel Restore backup dialog over the Backups page, naming the copy to restore and asking you to type RESTORE to continue](images/control-panel-restore-confirm.png)

*After **Restore this copy**, type `RESTORE` to continue. Fictional sample data.*

If the fresh backup cannot be made, the panel does not offer a way to skip it. Fix the backup drive, or use the
commands below on the boat computer.

For an older backup, a replacement computer or a missing local record, use the boat computer. Unzip a download first and keep the two files together. Use only a backup you trust. A matching checksum alone cannot prove its origin.

```bash
sudo vesselstackctl verify-backup BACKUP_FILE
sudo vesselstackctl restore BACKUP_FILE --yes
```

Operation commands are fixed allowlisted argument arrays; the panel does not
expose an arbitrary shell. While one operation runs, the other buttons are
disabled so lifecycle changes cannot overlap.

## Results and confirmations

The result of the latest operation stays in a banner under the tabs until you
dismiss it. Success shows the time and, for a backup, where the file was saved;
failure shows the reason and what to try next. When an update or backup stops
for something you can fix (for example an unmounted backup drive, an unsupported
`BOAT_UNITS` value, or a saved value that cannot be written safely), the banner
adds a **To fix:** line with the exact step, and any command to run over SSH is
shown in monospace. The Control Panel never asks questions or changes your
settings itself; run the fix, then start the operation again. **Details** opens
the command output.

![Control Panel Home with a green banner reporting that a backup finished and where it was saved](images/control-panel-backup-result.png)

*The result banner after Back up now.*

Anything that stops or interrupts something asks first, in a dialog that lists
what is affected and has a plain **Cancel**.

![Control Panel Repair page with the Stop all services confirmation dialog listing what will go dark](images/control-panel-stop-dialog.png)

*The Stop all dialog lists what will go dark and says the panel stays available.*

## Backup, update, apply and reinstall

| Action | Takes a backup | Changes software | Applies saved settings | Interrupts |
|---|---|---|---|---|
| **Back up now** | It is the backup | No | No | Services pause during the copy |
| **Save and apply** or **Apply saved settings** (Settings) | No | No | Renders the service files and brings enabled services up; affected services may restart or be recreated | Depends on the affected services; check Home for their current status |
| **Reinstall & start** | No | No | Yes | Every service restarts, about a minute |
| **Back up & install** (Updates) | Yes, first, drive must be mounted (or you choose otherwise in the dialog) | Yes, to the chosen release | Yes | Panel and services, a few minutes |

**Save and apply** and **Apply saved settings** run the installer with `--start`.
It renders the service files and brings enabled services up; an affected service
may restart or be recreated. The panel reports completion of that operation, not
that every service is active—check Home for current service status. Hardware
probes and the Signal K connectivity check still gate installer actions.

## When the panel cannot connect

- **Disconnected.** The header says Disconnected and the page shows "Can't reach
  the boat computer". Controls are paused, including **Back up now** and the other
  backup buttons that need the boat computer. The panel keeps retrying by itself
  (after 2, 4, 6 and 8 seconds, then every 15 seconds) and retries at once when
  the page wakes or the network returns. **Retry now** tries immediately. Check that the SSH tunnel window is still open and
  that the Pi is powered, then press **Retry now**. If the Pi was updating or
  restarting, it reconnects by itself and reloads when the panel has restarted.
  Unsaved Settings edits are kept and you are asked to save or discard them
  first.
- **"Cannot read its update status".** The panel reads its update state only from folders that nobody but root can change. If the install folder or one above it is writable by other users, **Status** and operation checks answer with a plain message (HTTP 503, `untrusted_state_path`) that says what to do next, instead of dropping the connection, and an action refused for the same reason shows the same words. Any other failure reading the update state answers `update_state_unreadable` and is logged by exception type only. The check is as strict as before. Make those folders owned by root and not writable by others, then reload.
- **Your session ended.** After a restart or a token change the panel returns
  to the unlock screen and says so. Paste the token again; unsaved edits are
  kept.
- **Locked out of passphrase sign-in.** "Too many attempts" means several wrong
  passphrases were entered; wait the time shown (at most 15 minutes) or unlock
  with the long token. To start over from the boat computer run
  `sudo vesselstackctl passphrase set panel` (this signs every device out) or
  `sudo vesselstackctl passphrase clear panel` to turn passphrase sign-in off.
  Forgot the passphrase? Use the token or the commands above. The pause is
  global, so anyone on the network can trigger it by guessing; the token still
  works while it lasts.
- **421 Misdirected request.** The address in the browser is not one the panel
  recognises. Use `localhost` through the SSH tunnel, or add the name to
  `CONTROL_PANEL_ALLOWED_HOSTS` (see Host names above).
- **This device is no longer signed in.** The 12-hour or 30-day period ended, or
  the device was revoked. In easy mode the period is 180 days without use. Enter the
  boat code or passphrase again.
- **That token wasn't accepted.** Re-read the token on the Pi. A leftover space
  or an old token from before a reinstall is the usual cause.
- **Can't reach the boat computer.** For `127.0.0.1` or `localhost`, check
  your SSH tunnel. For a boat-network address, check your connection to that
  network. Check access with `sudo vesselstackctl panel-access`. If the
  service has stopped, restart it on the boat computer and check the logs.

  ```bash
  sudo systemctl restart vesselstack-control-panel.service
  sudo vesselstackctl logs control
  ```
- **"A newer Control Panel is installed than the one running."** Press
  **Restart Control Panel** on the Repair page.

The panel does not restart itself while an operation is running. After applying
a release that changes Control Panel code, restart it the same way.

Rollback: restore the previous release from a backup as described under [Updating](REFERENCE.md#updating); stored settings keys are unchanged.

## Telegram, indexer and host service

Inspect the optional workers with:

```bash
sudo vesselstackctl logs telegram
sudo vesselstackctl logs indexer
systemctl list-timers vesselstack-telemetry-indexer.timer
```

The service runs as root because Docker, systemd, installation, backup and
hardware operations require host privileges. Keep the token private, keep
loopback binding unless a trusted authenticated access layer is in place, and
never expose port `8780` to the internet. To disable the panel without
affecting telemetry services:

```bash
sudo systemctl disable --now vesselstack-control-panel.service
```

Re-enable it with `sudo systemctl enable --now vesselstack-control-panel.service`.
CLI configuration and lifecycle commands continue to work while it is disabled.
Optional workers and schedules follow the same guard: a start or restart from the
panel is rejected until the worker's enable flag is set. Offline setup checks
require the node-exporter image only when `NODE_EXPORTER_ENABLE=true`.

## Request limits and the environment of commands

- **Timeout.** The panel closes a connection that stalls on any socket read for 15 s, including a
  half-sent body, and logs one line, "Request timed out". This frees the thread of the root service.
  A whole request must also arrive within 30 s, however steadily it trickles in. Downloads and other
  replies are not bound by that 30 s.
- **Connections.** The panel serves at most 128 connections at once. Further ones get `503` with
  `Retry-After: 2`.
- **Boat Chat access token.** A new token saved in the Control Panel needs at least 16 characters. A
  shorter one already in use keeps working and does not stop you saving other settings. Boat Chat's own
  Settings page does not apply this minimum.
- **Host names.** Behind a reverse proxy that sends no port in `Host`, add `name:443` or `name:80` to
  the extra host list; a portless `Host` is accepted only for those entries.
- **Commands start from a minimal environment.** What the panel runs (Compose, the installer,
  `vesselstackctl`) gets only `PATH`, `HOME`, `LANG`, `LC_*`, `TERM`, the proxy variables, `DOCKER_HOST`,
  `DOCKER_CONFIG`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `TZ`, `VESSELSTACK_SYSTEM_ROOT`, the panel's own `VESSELSTACK_ROOT` and
  `VESSELSTACK_ENV`, and its own flags. Everything else comes from `vesselstack.env`, so a setting you
  save in the panel takes effect in the next command without restarting the panel, and the panel's
  tokens no longer reach child processes. A variable you set only in the panel's unit is not passed on.
- **MQTT TLS override.** When `$VESSELSTACK_ROOT/compose.mqtt-tls.yml` exists, the panel adds
  `-f compose.mqtt-tls.yml` to the Compose file list it uses; the file's presence is the switch, and the
  installer keeps it only while `MQTT_TLS_ENABLE=true`. See [MQTT over TLS](MQTT.md#mqtt-over-tls-optional).
- **Bluetooth overrides.** The panel includes each rendered Bluetooth override when recreating Home
  Assistant or Signal K. Change the Bluetooth setting in `config/vesselstack.env` and rerun the installer.
  The **Boat data** tab links to Home Assistant's integration picker for Govee, Wyze, and other devices.
  **Boat data** also shows the main steps inline, so they work with no internet; the link opens the longer
  [Bluetooth setup and recovery](REFERENCE.md#bluetooth-for-home-assistant) guide and needs internet.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Back up now fails with a mount message | The backup drive is not mounted. Mount it, then try again; the Home tab shows the drive state. (**Back up & install** offers to mount it for you; see [above](#when-the-backup-drive-is-not-mounted).) |
| Home says backups are on the computer's own disk | The backup folder is not on an external drive. Set **Backup folder** under Settings → Advanced → Storage & history to a path under `/media` or `/mnt`. |
| Save is rejected with field messages | Fix the marked fields (unknown timezone, number out of range) and save again. |
| Check for updates fails | The Pi has no route to `github.com`. Check its internet connection; offline boats use [the offline path](UPDATING.md). |
| A component shows Stopped with extra detail | The detail is the raw state, for example restarting. Open its log with `sudo vesselstackctl logs COMPONENT`. |
| A disabled component says it is still running | Press **Retry disabling**. |


## Port conflicts

The installer checks configured TCP listeners during the dry run used by both release update paths, before backup, and checks again on installation. Apps and individual container updates check the requested app before making changes. The panel asks before saving a replacement. It saves a settings snapshot, changes only the selected setting and waits for you to retry. A port that was taken while the prompt was open cannot be accepted as the original suggestion.

For a possible duplicate, choose **Review settings** for an optional service or Signal K, or **Review Apps** for a managed app. For an unidentified listener, use `sudo ss -ltnp` on the boat computer to see what is listening. Review the result before changing any settings.

For AIS-catcher, the web page and data feed are separate. Changing **AIS web page port** changes the port on the Pi. Leave the port inside **AIS-catcher options** alone. After retrying, verify the new web address and confirm the data feed still works.

VesselStack checks Docker publications, Linux TCP listeners and the installation identity of running services. It can recognize common container images and process names on other ports. This cannot identify every renamed program or custom image. An unknown listener, a possible duplicate, or a port with separate client configuration may require manual review. No process is killed, adopted or uninstalled by this check. A port can still be taken between the last check and startup.
