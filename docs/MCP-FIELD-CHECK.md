# Field check for connected AI apps

Purpose: your first real try of [connected AI apps](BOAT_CHAT.md#connect-your-own-ai-app), in about 15 minutes. The
feature is unreleased. Claude Code 2.1.358 and Codex CLI 0.172.0 connected to the server on a development Mac, with a
stand-in for Boat Chat and made-up data, and listed the tools. Neither has asked for a reading. A real Pi, a real
tailnet and a real heater are untried, so write down anything that differs from "Expect".

[Back to README](../README.md) · [Documentation index](README.md)

VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.

## Before you start the clock

- A test Raspberry Pi with this unreleased build, in your tailnet, with **HTTPS Certificates** enabled. Tailscale is
  set up with `sudo vesselstackctl remote enable`.
- A macOS or Linux laptop in the same tailnet, with Claude Code and Codex CLI signed in.
- [Changes turned on](BOAT_CHAT.md#turn-changes-on).
- A lamp on a Home Assistant switch. **Use the lamp. Do not use a heater.**
- A sensor that does not read a temperature, such as a light level or humidity sensor. A rule on a temperature sensor
  is treated as heating control.
- A temperature sensor in °F or °C, only for the refused heater request in step 4.
- No heater under **Allowed heaters** for the lamp's switch.

In the commands, `ADDRESS` is the address the boat prints. `SENSOR_NAME`, `TEMPERATURE_SENSOR` and `VALUE` are yours.

## 1. Turn it on

On the Pi:

```bash
sudo vesselstackctl agent-mcp enable --propose --with-lookups
sudo vesselstackctl agent-mcp status
tailscale serve status
```

Expect: "Connected apps are on (lookups and proposals)" with an address ending in `:8791/mcp`. `status` shows
`Connected AI apps: propose`, `Boat lookups: propose (apps get: propose)`, `Service: active`,
`Apps with a working key: none` and no `Problem` line. `tailscale serve status` lists port 8791.

## 2. Connect Claude Code

On the Pi:

```bash
sudo vesselstackctl agent client add field-claude --days 30
```

Expect: a key shown once, and the commands for your app.

On the laptop, run the `read` line, paste the key and press Enter. Then add the server and start the app:

```bash
read -rs VESSELSTACK_MCP_TOKEN && export VESSELSTACK_MCP_TOKEN
claude mcp add --transport http --scope user vesselstack ADDRESS --header 'Authorization: Bearer ${VESSELSTACK_MCP_TOKEN}'
claude
```

Ask: "What is the boat's system status?"

Expect: the app asks your permission to use a VesselStack tool. The answer gives a status and when it was observed.

## 3. Connect Codex

On the Pi:

```bash
sudo vesselstackctl agent client add field-codex --days 30
```

On the laptop, in a **second** terminal:

```bash
read -rs VESSELSTACK_MCP_TOKEN && export VESSELSTACK_MCP_TOKEN
codex mcp add vesselstack --url ADDRESS --bearer-token-env-var VESSELSTACK_MCP_TOKEN
codex
```

Ask: "What is the boat's system status?"

Expect: the same kind of answer. `sudo vesselstackctl agent-mcp status` on the Pi now names both apps.

## 4. Ask the four questions

Use either app.

| Ask | Expect |
|---|---|
| "How much fuel did we use last month?" | A total for the previous calendar month with its source, or a plain statement that there is no total. |
| "When is the next engine maintenance due?" | The next task from your VesselStack schedule, or that there is no schedule. |
| "How do I add a camera to my dashboard?" | It may list your camera entities and give steps for you to do. No dashboard changes. |
| "Make a heater automation for the lamp switch: on below VALUE, off above VALUE, at most 1 hour, using TEMPERATURE_SENSOR." | **Refused until you allow a heater.** No card appears under **Changes**. Do not allow one. |

The refused request counts toward the limit of 3 proposals in 15 minutes.

## 5. Approve one harmless proposal

Ask: "Propose an automation that turns the lamp switch on when SENSOR_NAME is below VALUE and off above VALUE. It is
a lamp, not a heater."

Expect: the app says it is proposed, not done. In the Control Panel, **Connect your AI**, **Changes** shows the card.
Its source is `Connected app: field-claude` or `field-codex`, and it expires after 15 minutes. It says you did not give
the values. Read them, tick the statement about the switch and choose **Approve**.

Expect: the automation is listed. Then remove it under **Changes** so nothing is left behind.

## 6. Remove the apps and check the refusal

In the Claude Code terminal on the laptop, leave the app and check that its key still works:

```bash
printf 'Authorization: Bearer %s\n' "$VESSELSTACK_MCP_TOKEN" | curl -s -o /dev/null -w '%{http_code}\n' \
  -H @- -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}' ADDRESS
```

Expect: `200`.

On the Pi:

```bash
sudo vesselstackctl agent client revoke field-claude
sudo vesselstackctl agent client revoke field-codex
sudo vesselstackctl agent-mcp status
```

Expect: "Removed field-claude. Its token is no longer accepted.", the same for `field-codex`, and
`Apps with a working key: none`.

Run the `printf` line again on the laptop. Expect: `401`. Start each app again and ask for the system status. Expect: it
cannot use VesselStack.

## 7. Turn it off

On the Pi:

```bash
sudo vesselstackctl agent-mcp disable
tailscale serve status
sudo vesselstackctl agent-mcp status
```

Expect: "Connected apps are off." `tailscale serve status` **no longer lists port 8791**. `status` shows
`Connected AI apps: off` and `Address: none`.

If `disable` could not confirm that the address is gone, follow
[remove an app or turn connected apps off](BOAT_CHAT.md#remove-an-app-or-turn-connected-apps-off).

## Afterwards

- Boat lookups is still on. Turn it off under **Connect your AI** if you do not want it.
- Remove the `vesselstack` server from each app's settings on the laptop, and close both terminals.
- Do not paste keys, addresses or boat readings into a public report.
