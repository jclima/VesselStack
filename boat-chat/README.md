# VesselStack Boat Chat

First-run access, settings, telemetry refresh, units and timezone are in [Boat Chat setup](../docs/BOAT_CHAT.md); this page covers providers and development. [Back to README](../README.md)

Local read-only diagnostic chatbot for VesselStack.

This guide follows current `main`. Selectable unit presentation and separate telemetry sampling and indexing
timers are available since 0.6.0; 0.9.0 adds data-age labels and a single Signal K unit table.

## Run

Boat Chat is installed as a systemd service:

```bash
sudo systemctl status vesselstack-chat.service
sudo systemctl restart vesselstack-chat.service
```

It starts on boot. The installer/Control Panel keep base settings in
`/opt/vesselstack/config/boat-chat.env`; the service-user Settings page writes
overrides to `$VESSELSTACK_DATA/boat-chat/boat-chat.env` (the default
`BOAT_CHAT_ENV` path).

For a foreground development run, use a separate source checkout rather than
the installed application:

```bash
cd /path/to/VesselStack
python3 -m venv boat-chat/.venv
boat-chat/.venv/bin/python -m pip install -r boat-chat/requirements.txt
boat-chat/.venv/bin/python boat-chat/app.py
```

Open the Pi URL printed by the installer or `vesselstackctl` from a trusted boat-LAN device. On the Pi itself, use `http://127.0.0.1:8765`; from another device, use the Pi's LAN address and configured port. If the service remains loopback-only, use an explicit SSH tunnel instead of assuming a VPN or ZeroTier route. In Home Assistant, use the `Boat Chat` view in the `VesselStack` Lovelace dashboard at `/lovelace/boat-chat` and configure the embedded iframe with a URL reachable from that Home Assistant client.

Without a configured model provider, the app still gathers and returns local context so telemetry plumbing can be tested.

Every web answer shows an answer summary with the answer time, reading count and
age of the oldest timed reading. Open **Sources and reading times** to check up
to eight labelled readings, their local sources and their observation times. A
missing source time says **time not reported**, and an answer without readings says **No boat
readings were used.** The route notice says **Answers are written on the boat.**
for local providers. Hosted providers say **Answers are written by PROVIDER.
Readings leave the boat. Position is withheld.** and require confirmation when
you save them as primary or fallback. In version 0.21.1, other vessels,
places and identity are filtered from every hosted request; see
[answers without lookups](../docs/BOAT_CHAT.md#answers-without-lookups). No
filter catches everything. A model outage returns HTTP `503` from
`POST /api/chat`. You can inspect the gathered readings and choose **Retry question**.
The failed answer stays out of conversation history.

For example, a fictional answer might say “Answered 12:45. 3 readings, oldest under 1 min ago.”
A row in **Sources and reading times** might say “House battery charge: 82 % · Signal K · today 12:45”.
Times use your boat's time zone.

**Overview** shows only readings you set up. Expand “N more readings can be set up.”
to see what you can add. Equipment that goes quiet after reporting shows
**Not reporting**. With no checks, you see **Nothing is being checked yet**.
When checks are clear, you see **Nothing needs attention** and a count, for
example “Based on 3 readings. Boat Chat only knows about what is set up.”
The [interface guide](../docs/BOAT_CHAT.md#a-tour-of-the-interface) explains
**Connected**, **Limited data**, **Status outdated** and **Offline**.

Browser alerts work only while the page is open and are not an alarm.

## Context strategy

Boat Chat keeps context in tiers so common questions stay fast and small local models do not have to infer stable facts from long runbooks:

- Tier 0: stable boat facts from `boat-chat/boat_facts.json` such as vessel name, model, MMSI, call sign, host, telemetry stack, and engine layout.
- Tier 1: live Signal K and Home Assistant state, fetched only when relevant.
- Tier 2: InfluxDB historical summaries, fetched only for questions that need history such as engine runtime or fuel usage.
- Tier 3: local docs and runbooks from the SQLite memory index, limited to the top matches.

The same SQLite database also stores materialized telemetry summaries in `telemetry_summaries`. These are derived facts such as latest engine run, common fuel-usage windows, shore-power timing, inferred solar contribution, and a latest boat-status context snapshot. The `0.5.7` lab pre-release uses `vesselstack-telemetry-sample.timer` for latest samples every five minutes and the indexer for historical summaries every 30 minutes. InfluxDB and Home Assistant remain the source of truth; the cache is only a fast summary layer.

Forward-looking power observations are stored separately in `$VESSELSTACK_DATA/boat-chat/data/power_tracking.sqlite`. Boat Chat integrates positive SmartShunt power only across adjacent samples where the boat is underway, beyond the dock radius, or not charging, and both engines are below 200 RPM. It reports that result as inferred net solar-to-battery energy, not gross panel output. The Home Assistant shore-power entity is only a charging proxy, so dockside source attribution remains ambiguous until a physical AC-input meter is installed. Observations are retained for 400 days; gaps longer than 15 minutes are excluded. See `POWER_MONITORING.md` for instrumentation and interpretation.

### Telemetry correctness

Fuel summaries require finite, non-negative, non-boolean rates and RPM. Missing RPM is unknown rather than engine-off; authoritative totals and running averages are withheld when any running channel lacks complete one-minute fuel coverage, while valid observed partial consumption is labeled separately. Cached fuel summaries use calculation version 3, so older summaries are recomputed. Solar/power integration records source-timestamp quality additively: verified, advancing Signal K source times are required for integration, repeated or stale source times do not add energy, and legacy observations remain visible but are excluded from energy totals. Current status and briefings apply a 600-second source-age limit with 60 seconds of future tolerance; unavailable or stale RPM and battery values are shown as unavailable. Signal K and Home Assistant errors remain surfaced in the materialized context. Legacy power history cannot be retroactively verified without source timestamps.

Runtime behavior is governed by `boat-chat/BOAT_CHAT_AGENT.md`. It is optimized for mobile chat: concise answers first, no internal implementation details, and one short clarification question instead of guessing when a time window or required boat data is ambiguous.

Complex questions use semantic signal groups instead of requiring every query word to appear in one measurement name. Boat Chat can gather multiple requested signals, exact local windows (including the recorded last trip), min/max timestamps, aligned values at notable times, port/starboard comparisons, RPM-matched comparisons, threshold durations, and correlations. Engine diagnostics include a separate engine-running view so normal engine-off zero readings do not become false low-pressure or fuel-flow findings.

Current Signal K values are converted to the configured `BOAT_UNITS` display units before model reasoning, and timestamps use the effective `BOAT_TIMEZONE` configured at service startup. Source instants, offsets, and unit labels remain authoritative; unknown units are not guessed. Nearby-vessel/AIS questions use the Signal K `/vessels` feed and include target distance, speed, course, position timestamp, and staleness. Home Assistant contributes current states, unavailable/stale review lists, and relevant retained state transitions for complex alert, shore-power, trip, bilge, and service questions.

The web client sends up to eight conversation turns with each request. A short
clarification, such as `last 30 days`, is combined with the prior user question
to understand the follow-up. The Telegram bot also keeps up to eight turns per
chat and thread on the boat computer. It can use these to identify the topic
without giving earlier messages to the answer model.
Telegram `/clear` and the web **Clear** button reset that context.

Basic identity questions such as the boat name, MMSI, call sign, LOA, or beam are answered directly from Tier 0 without calling the LLM. Simple health/status questions such as "is the boat OK?" are answered directly from Home Assistant health entities before falling back to the LLM.

Purpose-built telemetry questions are also answered deterministically before any LLM call:

- "When was the first time motors were running?" queries `INFLUXDB_HISTORY_BUCKET` for the earliest retained RPM sample above 200 RPM.
- "When were the motors last running?" queries `INFLUXDB_HISTORY_BUCKET` for the latest retained RPM sample above 200 RPM.
- "How much fuel did I use this weekend?" integrates 1-minute port/starboard fuel-rate samples during engine-running minutes for the resolved local time window.
- "What is my average fuel economy this year?" integrates fuel burn and speed-over-ground during engine-running minutes to estimate NM/gal.
- "Fuel economy with both engines between 1800 and 2200 RPM" applies the requested RPM band after resolving the time window.
- "When did shore power turn off?" checks Home Assistant's `binary_sensor.shore_power_connected` current state and retained history.
- "How much did solar contribute while shore power was off last week?" uses the durable inferred solar tracker and states its coverage and confidence.
- "Check fuel usage and see if one motor uses more than the other" compares port/starboard fuel only during 1-minute samples where an engine is actually running.
- "Battery voltage over the past 2 weeks" summarizes configured SmartShunt voltage/SOC history and includes a bundled AGM resting-voltage reference. Confirm that reference applies to the installed battery; it is unsuitable for other chemistries.

## Settings UI

Open **More** then **Settings** in the web app (it opens only after the current values have loaded). The interface is described in [Boat Chat setup](../docs/BOAT_CHAT.md#a-tour-of-the-interface). The page shows Models, Budgets and the provider sections; **Advanced** holds Telegram and the Server section with the **Access code** and **Admin code**. Settings configures:

- Primary and fallback providers and models, all via dropdowns. Model dropdowns are provider-aware: Ollama lists the models actually installed (live from `/api/tags`), other providers show curated suggestions, and a `Custom...` entry accepts any exact model ID. Suggestions come from `GET /api/models`.
- **In 0.17.0.** The **AI provider** section keeps a friendly
  primary and fallback choice together. Choose **Local (offline)** to keep
  answer generation on the boat. Hosted providers may charge fees and send the
  allowed prompt context off the boat. The save screen explains that impact.
  Saving never calls a provider. **Save and apply** persists configuration and
  can pause or restart affected services.
- The primary model is stored in the right env key automatically: `BOAT_CHAT_CODEX_MODEL` for `codex_cli`, `BOAT_CHAT_CLAUDE_MODEL` for `claude_cli`, `BOAT_CHAT_MODEL` for everything else (and the generic key is cleared when a CLI provider is chosen, so a stale value cannot shadow it). Fallback models always use `BOAT_CHAT_FALLBACK_MODEL`.
- Context budget, output budget, and CLI timeout.
- Codex CLI, Claude CLI, Ollama, OpenAI, Vercel AI Gateway, AWS Bedrock, Google, and OpenAI-compatible provider settings.
- Telegram bot token and allowed chat IDs.
- Server host/port and an optional admin code (`BOAT_CHAT_SETTINGS_TOKEN`) that protects settings changes.

Base settings are stored in `/opt/vesselstack/config/boat-chat.env`; Settings-page changes are written to the service-user override file at `$VESSELSTACK_DATA/boat-chat/boat-chat.env`. Provider, model, token, and credential changes are read dynamically by the next chat request. Host/port changes require:

```bash
sudo systemctl restart vesselstack-chat.service
```

Secrets are not shown back in the browser; blank password fields keep the existing saved value.

Use the HTTPS Control Panel or the local loopback Boat Chat page to edit provider credentials.

For **Vercel AI Gateway**, Boat Chat always uses
`https://ai-gateway.vercel.sh/v1`. A legacy `BOAT_CHAT_BASE_URL` override is
ignored and can be removed during migration. For **OpenAI-compatible**, use an
HTTPS base address ending in a provider path such as `/v1`. Enter the exact
model ID and a new key when changing to a new destination. Loopback HTTP is
allowed for a local service only. Credentials, query strings, fragments and
redirects are rejected. Verify by asking a known, non-sensitive question and
checking the answer provider. Roll back by selecting **Local (offline)** or
restoring the prior provider, model and key, then applying settings. No
physical-device validation is implied by this configuration check.

Settings requests (`GET` and `POST /api/settings`) require the access code (`BOAT_CHAT_ACCESS_TOKEN`). `POST` also needs the admin code where one is configured: without `BOAT_CHAT_SETTINGS_TOKEN` it is accepted from loopback only, and with it the matching `X-Boat-Chat-Token` header is required from every address, including loopback and private LAN addresses. The access code normally travels in `X-Boat-Chat-Token`; when it differs from the admin code, send the access code in the optional `X-Boat-Chat-Access-Token` header and the admin code in `X-Boat-Chat-Token`; `GET`, `HEAD` and `POST` all accept that header. The access code cannot be cleared (blank or `null` returns 400 with "The access code cannot be cleared; set a new one instead.") unless `BOAT_CHAT_ALLOW_OPEN=true`. A save that blanks provider, model, max tokens, context characters, host or port, or gives an invalid number, is rejected with a 400. The web app calls these the **Access code** and **Admin code** and keeps them only in browser session storage; closing the tab clears them. Settings does not open until the current values have loaded, and it saves only the fields you changed. Keep the app off the public internet.

## Telemetry cache

Refresh manually:

```bash
boat-chat/.venv/bin/python boat-chat/telemetry_indexer.py run
```

Inspect cached summaries separately (this is a local CLI operation, not the public health endpoint):

```bash
boat-chat/.venv/bin/python boat-chat/telemetry_indexer.py status
```

The unauthenticated health endpoint reports limited public availability/readiness
only; it does not expose cached summaries:

```bash
curl -s http://127.0.0.1:8765/health | jq .
```

Installed scheduler:

```bash
systemctl status vesselstack-telemetry-indexer.timer
journalctl -u vesselstack-telemetry-indexer.service --since "1 hour ago"
```

## Environment

- `BOAT_CHAT_PROVIDER` — optional; auto-detected when unset. Supported values: `codex_cli`, `claude_cli`, `openai`, `vercel`, `bedrock`, `google`, `ollama`, `openai_compatible`, `local`, and in version 0.21.1 `anthropic`, `xai`, `openrouter`. Auto-detection tries the last three after all others.
- `BOAT_CHAT_MODEL` — provider model name. Defaults are provider-specific where a safe default exists.
- `BOAT_CHAT_FALLBACK_PROVIDER` — optional secondary provider used when the primary LLM call fails. Uses the same provider names.
- `BOAT_CHAT_FALLBACK_MODEL` — optional model name for the secondary provider. For Ollama fallback, defaults to `qwen2.5:3b`.
- `BOAT_CHAT_MAX_TOKENS` — optional, defaults to `1200`.
- `BOAT_CHAT_CONTEXT_CHARS` — optional local-context budget for the prompt. Lower values such as `4000` keep simple small-model requests compact; complex historical questions automatically receive up to at least 18,000 characters so aligned evidence is not discarded.
- `BOAT_CHAT_OLLAMA_NUM_CTX` — optional Ollama context window in tokens; defaults to `8192` so a larger context budget can never be silently truncated. Ollama calls also pass `keep_alive: -1` to keep the model resident in RAM (~2 GB for a 3B Q4 model), and the prompt places stable context before the question so Ollama can reuse its KV prefix cache — warm repeat calls drop from ~85 s to a few seconds.
- `BOAT_CHAT_SETTINGS_TOKEN` — optional admin code for `POST /api/settings` (sent as `X-Boat-Chat-Token`); the access code `BOAT_CHAT_ACCESS_TOKEN` is also required and, when different, is sent as `X-Boat-Chat-Access-Token`.
- `BOAT_CHAT_CODEX_MODEL` — optional model for `codex_cli`; defaults to `gpt-5.4-mini` for lighter subscription usage.
- `BOAT_CHAT_CODEX_EFFORT` — optional Codex reasoning effort; defaults to `low`.
- `BOAT_CHAT_CODEX_BIN` — optional Codex binary path; defaults to `codex`.
- `ANTHROPIC_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY` — secret keys for `anthropic` (and `claude_cli`), `xai` and `openrouter`. Available in version 0.21.1.
- `BOAT_CHAT_AGENT_TOOLS` — boat lookups: `off` (default), `read`, or `propose` (reads, and can propose one Home Assistant automation that you approve in the Control Panel, only while [approved changes](../docs/BOAT_CHAT.md#approved-home-assistant-changes) are turned on). From 0.22.0 it can propose a heater automation only for a [heater you allow](../docs/BOAT_CHAT.md#allowed-heaters); none is allowed by default. See [Boat lookups](../docs/BOAT_CHAT.md#boat-lookups). Available in version 0.21.1.
- `BOAT_CHAT_AGENT_MAX_STEPS` — 2 to 6, default 6. Available in version 0.21.1.
- `BOAT_CHAT_AGENT_DESTINATION` — written by Boat Chat or the Control Panel when you agree to lookups. Do not edit it. Available in version 0.21.1.
- `BOAT_CHAT_CLAUDE_MODEL` — optional model for `claude_cli`; leave blank to use the Claude CLI default.
- `BOAT_CHAT_CLAUDE_EFFORT` — optional Claude effort; defaults to `low`.
- `BOAT_CHAT_CLAUDE_BIN` — optional Claude binary path; defaults to `claude`.
- `BOAT_CHAT_CLAUDE_MAX_BUDGET_USD` — optional per-call budget cap passed to `claude -p`.
- `BOAT_CHAT_CLI_TIMEOUT` — optional timeout in seconds for CLI-backed providers; defaults to `120`.
- `BOAT_CHAT_HOST` — optional, defaults to `0.0.0.0` so trusted LAN devices can reach it.
- `BOAT_CHAT_PORT` — optional, defaults to `8765`.
- `BOAT_TIMEZONE` — IANA timezone used for query windows and displayed timestamps; restart Boat Chat after changing it.
- `BOAT_UNITS` — `us_customary` (default) or `metric` for presentation; canonical telemetry and cache values are not rewritten.
- `BOAT_CHAT_URL` — optional internal URL used by the Telegram worker. Defaults to `http://127.0.0.1:<BOAT_CHAT_PORT>`.
- `TELEGRAM_BOT_TOKEN` — optional BotFather token for the Telegram worker.
- `TELEGRAM_ALLOWED_CHAT_IDS` — comma-separated Telegram chat IDs allowed to ask boat questions.
- `TELEGRAM_POLL_TIMEOUT` — optional Telegram long-poll timeout in seconds. Defaults to `25`.

## Model providers

### Codex CLI

Uses the locally installed `codex exec` CLI with the signed-in ChatGPT/Codex account. This avoids Vercel AI Gateway per-token billing for LLM fallback answers, but it still consumes Codex subscription quota and has agent startup overhead. Boat Chat uses `gpt-5.4-mini`, low reasoning effort, read-only sandboxing, disabled shell tools, disabled web search, and ephemeral sessions by default.

This is the recommended subscription-backed path for this app because Codex documents non-interactive trusted local workflows. Keep it on the trusted boat host only.

```bash
BOAT_CHAT_PROVIDER=codex_cli \
BOAT_CHAT_CODEX_MODEL=gpt-5.4-mini \
BOAT_CHAT_CODEX_EFFORT=low \
BOAT_CHAT_FALLBACK_PROVIDER=ollama \
BOAT_CHAT_FALLBACK_MODEL=qwen2.5:3b \
python3 boat-chat/app.py
```

### Claude CLI

Uses the locally installed `claude` CLI. Boat Chat runs it in non-interactive print mode with JSON output, disabled tools, no session persistence, and the same supplied local context used by other providers. It does not use [boat lookups](../docs/BOAT_CHAT.md#boat-lookups).

In version 0.21.1 it always runs `claude --bare -p`. Bare mode does not read claude.ai logins, Console logins or `CLAUDE_CODE_OAUTH_TOKEN`. It needs one of these:

- `ANTHROPIC_API_KEY`, billed per token to your API account. Boat Chat passes it in the child process environment, never as an argument, and gives the CLI an empty configuration directory.
- Claude Code set up for Amazon Bedrock (`CLAUDE_CODE_USE_BEDROCK`) or Google Cloud (`CLAUDE_CODE_USE_VERTEX`) in the service environment, with your own cloud credentials. No Anthropic key is needed. Saved `AWS_*` and Google settings for the other providers do not count. If a cloud variable and a key are both present, Claude Code uses the cloud.

With neither, Boat Chat does not start the CLI and says what is missing. It never falls back to another login, and never runs without `--bare`.

**Upgrade note.** If you use `claude_cli` with a subscription login, it stops working. Do one of these:

1. Save an Anthropic API key in Boat Chat **Settings**, or in the Control Panel with **Save and apply**. Both show the key field when `claude_cli` is the primary or backup provider.
2. Use Amazon Bedrock or Google Cloud as above.
3. Choose another provider.

Turning boat lookups off does not undo this change. To roll back, [restore the verified pre-update backup](../docs/UPDATING.md#rollback); the installer refuses downgrades.

The service runs with `ProtectHome=true`, so it cannot read cloud credential files under a home directory. Unverified: no real Claude CLI was run with these flags, including that `--tools ""` keeps Bash and file tools off under `--bare`. Also unverified: the values the cloud variables need and their region, project and credential settings. Check with `tests/live_agent_check.py --claude-cli` (it uses your account).

```bash
BOAT_CHAT_PROVIDER=claude_cli \
BOAT_CHAT_CLAUDE_MODEL=sonnet \
BOAT_CHAT_CLAUDE_EFFORT=low \
BOAT_CHAT_CLAUDE_MAX_BUDGET_USD=0.25 \
BOAT_CHAT_FALLBACK_PROVIDER=ollama \
BOAT_CHAT_FALLBACK_MODEL=qwen2.5:3b \
python3 boat-chat/app.py
```

Verify by asking a question and checking that the answer is not a setup message. It is not an OpenAI-compatible API proxy and should stay behind the trusted LAN.

### OpenAI

Uses the OpenAI Responses API. Web search is used only with `BOAT_CHAT_WEB_SEARCH=true`, and never in an answer that uses boat lookups. With lookups on, requests set `store` to `false`.

```bash
BOAT_CHAT_PROVIDER=openai \
OPENAI_API_KEY=... \
BOAT_CHAT_MODEL=gpt-5.5 \
python3 boat-chat/app.py
```

### Vercel AI Gateway

Uses Vercel's OpenAI-compatible gateway endpoint. Set `BOAT_CHAT_MODEL` to a Gateway model slug such as `alibaba/qwen3.5-flash` or another model listed by your Gateway account.

```bash
BOAT_CHAT_PROVIDER=vercel \
AI_GATEWAY_API_KEY=... \
BOAT_CHAT_MODEL=alibaba/qwen3.5-flash \
python3 boat-chat/app.py
```

`VERCEL_OIDC_TOKEN` is also accepted for environments where Vercel provides it.

To use Vercel as the primary provider and local Ollama as a fallback:

```bash
BOAT_CHAT_PROVIDER=vercel \
AI_GATEWAY_API_KEY=... \
BOAT_CHAT_MODEL=alibaba/qwen3.5-flash \
BOAT_CHAT_FALLBACK_PROVIDER=ollama \
BOAT_CHAT_FALLBACK_MODEL=qwen2.5:3b \
OLLAMA_HOST=http://127.0.0.1:11434 \
python3 boat-chat/app.py
```

### Anthropic, xAI and OpenRouter

Available in version 0.21.1, and not tested with real accounts. Set the key in Settings, or use [Connect your AI](../docs/BOAT_CHAT.md#connect-your-ai) in the Control Panel.

| Provider value | Key | Default model | Address |
|---|---|---|---|
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-6` | `https://api.anthropic.com/v1` |
| `xai` | `XAI_API_KEY` | `grok-4.7` | `https://api.grok.com/v1` |
| `openrouter` | `OPENROUTER_API_KEY` | `anthropic/claude-sonnet-5.6` | `https://openrouter.ai/api/v1` |

```bash
BOAT_CHAT_PROVIDER=anthropic \
ANTHROPIC_API_KEY=YOUR_API_KEY \
python3 boat-chat/app.py
```

The addresses are fixed. The xAI address is the one in [xAI's documentation index](https://docs.grok.com/llms.txt), which says "The API is served at https://api.grok.com" (checked 2026-12-23). No live call has been made to it. The models and prices are in the [model catalogue](model_catalog.json).

**Operational impact:** questions and boat data go to the service, which may charge you. **Verify:** ask a known, non-sensitive question. **Rollback:** select **Local (offline)**. To return to an older release, [restore the verified pre-update backup](../docs/UPDATING.md#rollback), which also returns your earlier settings; the installer refuses downgrades.

### AWS Bedrock

Uses the Bedrock Runtime Converse API and signs requests directly with AWS Signature Version 4. `BOAT_CHAT_MODEL` must be a Bedrock model ID, inference profile ID, or ARN available in the selected region.

```bash
BOAT_CHAT_PROVIDER=bedrock \
AWS_REGION=us-west-2 \
AWS_ACCESS_KEY_ID=... \
AWS_SECRET_ACCESS_KEY=... \
AWS_SESSION_TOKEN=... \
BOAT_CHAT_MODEL=<bedrock-model-id-or-inference-profile-id> \
python3 boat-chat/app.py
```

`AWS_SESSION_TOKEN` is only needed for temporary credentials.

### Google

API-key mode uses the Gemini Developer API:

```bash
BOAT_CHAT_PROVIDER=google \
GEMINI_API_KEY=... \
BOAT_CHAT_MODEL=gemini-2.5-flash \
python3 boat-chat/app.py
```

Google Cloud / Vertex AI mode uses a Google Cloud project and OAuth bearer token:

```bash
BOAT_CHAT_PROVIDER=google \
GOOGLE_CLOUD_PROJECT=your-project-id \
GOOGLE_CLOUD_LOCATION=us-central1 \
GOOGLE_CLOUD_ACCESS_TOKEN="$(gcloud auth print-access-token)" \
BOAT_CHAT_MODEL=gemini-2.5-flash \
python3 boat-chat/app.py
```

If `GOOGLE_CLOUD_ACCESS_TOKEN` is not set, the app tries `gcloud auth print-access-token`.

### Ollama

Uses a local or LAN Ollama HTTP API. In version 0.21.1, a model whose tag ends in `cloud` counts as hosted: position is withheld from it even when Ollama runs on the boat computer. Default endpoint is `http://127.0.0.1:11434`; default model is `llama3.2`.
`OLLAMA_HOST` can be set as a full URL or as `host:port`; Boat Chat normalizes a missing scheme to `http://`.

First pull a model on the host running Ollama:

```bash
ollama pull llama3.2
```

Then start Boat Chat:

```bash
BOAT_CHAT_PROVIDER=ollama \
BOAT_CHAT_MODEL=llama3.2 \
boat-chat/.venv/bin/python boat-chat/app.py
```

For an Ollama server on another trusted host:

```bash
BOAT_CHAT_PROVIDER=ollama \
OLLAMA_HOST=http://ollama-host.example:11434 \
BOAT_CHAT_MODEL=llama3.2 \
boat-chat/.venv/bin/python boat-chat/app.py
```

For small local models such as `qwen2.5:1.5b`, keep the retrieved context compact:

```bash
BOAT_CHAT_PROVIDER=ollama \
BOAT_CHAT_MODEL=qwen2.5:1.5b \
BOAT_CHAT_CONTEXT_CHARS=4000 \
boat-chat/.venv/bin/python boat-chat/app.py
```

### Generic OpenAI-compatible

For any provider exposing `/chat/completions`. In version 0.21.1, a request refused with HTTP 400 is sent once more without `temperature`.


```bash
BOAT_CHAT_PROVIDER=openai_compatible \
BOAT_CHAT_BASE_URL=https://provider.example/v1 \
BOAT_CHAT_API_KEY=... \
BOAT_CHAT_MODEL=provider-model-name \
python3 boat-chat/app.py
```

The base address must be HTTPS (or exact loopback HTTP for a local service),
must not contain credentials, a query or fragment, and should include the
provider's API prefix such as `/v1`. Use the provider's exact model ID. When
changing destinations, replace or explicitly clear the saved key; a blank key
field means “keep the existing key.”

## Telegram bot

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

The bot runs as a separate service and uses the web app's provider settings.
It checks for `bridge: telegram` and a valid answer. If the model is unavailable,
the server can still return a marked HTTP `200` response with an `error` field.
The bot shows **Tried at** and leaves that exchange out of the conversation history.

1. Create a bot with Telegram BotFather and copy the token.
2. In Boat Chat Settings, open **Advanced** and set **Telegram bot token**.
3. Start a chat with the bot and send `/id`.
4. Copy the returned chat ID into **Telegram chat IDs**.
5. Set `TELEGRAM_ENABLE=true` through the installer or Control Panel, then install/start the worker. The installer renders and enables `vesselstack-chat-telegram.service`:

```bash
sudo systemctl enable --now vesselstack-chat-telegram.service
```

Useful commands in Telegram:

- `/status` checks Boat Chat and its memory.
- `/brief` summarises boat status. `/alerts` checks warnings.
- `/battery` checks the battery and charging. `/engines` compares engines.
- `/clear` clears the conversation for this chat and thread.
- `/id` shows the chat ID. `/help` lists commands.

Without `TELEGRAM_BOT_TOKEN`, the service waits for you to configure it.
Only chats in `TELEGRAM_ALLOWED_CHAT_IDS` can ask questions or use `/status`.
Other chats get at most one reply an hour, including replies to `/id`, `/start`
and `/help`.

## Read-only data sources

- Signal K self telemetry: `http://127.0.0.1:3000/signalk/v1/api/vessels/self`
- Signal K nearby AIS traffic: `http://127.0.0.1:3000/signalk/v1/api/vessels`
- Home Assistant: local REST API using the installed environment's configured bearer token (with `.mcp.json` retained as a compatibility fallback where supported).
- InfluxDB: Flux queries using the installed environment's configured credentials (with `.mcp.json` retained as a compatibility fallback where supported).
- Curated local docs: `boat-chat/BOAT_CHAT_AGENT.md`, `boat-chat/boat_facts.json`, `boat-chat/README.md`, and `boat-chat/knowledge/*.md`.

Operator/runbook files such as root `BOAT_AGENT.md`, `STACK_OVERVIEW.md`, `AGENTS.md`, and Codex memory are intentionally excluded from normal Boat Chat retrieval so the user-facing bot does not repeat implementation instructions.

## Owner data file

Chats, feedback, maintenance tasks and status history are in
`$VESSELSTACK_DATA/boat-chat/data/boat_owner.sqlite` (or `BOAT_CHAT_OWNER_DB`).
Only `owner_store.py` opens it. See
[Owner data](../docs/BOAT_CHAT.md#owner-data) for the import, the daily
snapshots and recovery.

## Local memory index

Boat Chat uses a local SQLite memory index when present:

- Default path: `$VESSELSTACK_DATA/boat-chat/memory/boat_memory.sqlite` (default `/opt/vesselstack-data/boat-chat/memory/boat_memory.sqlite`; `$BOAT_CHAT_STATE_DIR/memory/` when that is set)
- `FTS5` keyword retrieval works with the Python standard library.
- `sqlite-vec` vector retrieval turns on automatically when the Python package is installed.
- Embeddings are deterministic hashed text vectors, so indexing does not require a local transformer model or cloud API call.
- The runtime `memory/` directory lives in the state directory (not the code tree) and is never part of the release.

Build or refresh the index after changing docs/runbooks:

```bash
boat-chat/.venv/bin/python boat-chat/memory_index.py rebuild
```

Inspect status:

```bash
boat-chat/.venv/bin/python boat-chat/memory_index.py status
```

Test retrieval:

```bash
boat-chat/.venv/bin/python boat-chat/memory_index.py search "battery charging behavior"
```

## Verification

Run the focused regression suite with:

```bash
boat-chat/.venv/bin/python -m unittest discover -s tests -p 'test_boat_chat.py' -v
```

The suite covers question routing, multi-signal matching, engine-running filtering, extrema timestamps, aligned side comparisons, display-unit conversions, arbitrary numeric windows, RPM bands, and conversational follow-ups.

## Development updates

See ../docs/DEVELOPMENT.md for separate source/installation paths and tested code-only
updates. Runtime facts are generated by the installer and ignored in Git; copy
boat_facts.example.json only for local development. Access enforcement remains on
by default for owner status; configure a private access code to connect.
Fuel answers now disclose matched sample coverage. The root scripts/cruise-efficiency.py
uses the configured history bucket and reports combined US fuel units and support.
