# VesselStack ontology

This page names the concepts in VesselStack and says where each one is defined. Use it to make design decisions. It is written for developers and coding agents.

It does not replace the task guides. When code and this page disagree, the code is what runs. Fix whichever is wrong in the same change.

## 1. How to use this page

Every section or row has one mark.

| Mark | Meaning |
| --- | --- |
| **Fact** | True in the code now |
| **Rule** | Applies to new work |
| **Open** | Needs an owner decision |

Code is cited as file and symbol, never as a line number. Performance figures are estimates derived from code. They are not measurements.

## 2. The core chain

**Fact** (the concepts). The names "Channel", "Reading", "Judgement" and "Projection" are vocabulary from this page, not classes in the code.

```mermaid
flowchart LR
  V[Vessel] --> E[Equipment]
  E --> C[Channel]
  C --> R[Reading]
  R --> J[Judgement]
  J --> P[Projection]
```

| Concept | Definition | Mark |
| --- | --- | --- |
| Vessel | Exactly one per installation. It is not a stored record, only settings such as `BOAT_NAME`, `BOAT_UNITS` and `BOAT_TIMEZONE` (`common/config_registry.py` `SETTINGS`). Other vessels seen on AIS never own Equipment. | Fact |
| Equipment | A physical thing on the boat. Two record types exist today (section 3). | Fact |
| Channel | One Signal K path, or one Home Assistant entity, that carries one quantity. | Fact |
| Reading | A value, its quantity and unit, the time it was observed, and its source. Signal K readings are in SI units; Home Assistant readings use the unit Home Assistant reports. | Fact |
| Judgement | Freshness and severity. A consumer computes it. It is not part of the reading. | Fact |
| Projection | A chat answer, status card, display tile, Home Assistant sensor, Homepage tile or alert. Always derived. | Fact |
| Projections are never a source of truth | Do not write a projection back as a reading. | Rule |

## 3. Equipment

### 3.1 The two models

**Fact.**

| | Boat profile | Equipment registry |
| --- | --- | --- |
| Code | `common/boat_profile.py` `normalize_profile` | `common/equipment.py` `load`, `pin` |
| File | `config/boat-profile.json` | `config/equipment.json` |
| Version key | `schema_version` (1) | `version` (1), plus a `revision` counter |
| Kinds | Engines (max 8, `combustion` or `electric`, `fuel_rate_supported`), battery banks (max 16, role `house`, `starter` or `other`), fuel tanks (max 16) | `battery` (V) and `generator-hours` (h) |
| Id | Chosen by the owner, unique across all three kinds | Random 32-character hex (`uuid4`) |
| Source binding | `path`, the Signal K prefix, unique | SHA-256 of endpoint, source, path and label (`control-panel/equipment.py` `observation`) |
| Extra rules | `primary_battery_bank` is null or a `house` bank | Keeps replacement history (`replaces`, `replaced_at`) |
| Identity of the whole | Content fingerprint (`profile_fingerprint`) | None |
| Read by | Boat Chat (`boat-chat/profile_runtime.py`), the telemetry indexer, `scripts/cruise-efficiency.py`, and `ha-setup/inventory.py` as a suggestion | Control Panel and Homepage |
| Written by | Profile CLI (`common/boat_profile_cli.py`) | Control Panel |

If the profile file is absent, `legacy_default` applies: port and starboard engines, one `house` bank with id `shunt`, and fuel tanks `0` and `1`. A malformed file is an error and never falls back. See the [boat profile guide](BOAT_PROFILE.md).

### 3.2 How they relate

| Statement | Mark |
| --- | --- |
| The two models share no id and do not refer to each other. | Fact |
| One physical battery can be in both under different names. The only common key is the Signal K instance in the path. A registry record from Home Assistant has no Signal K path at all. | Fact |
| Whether to link them ([section 17](#17-open-decisions-and-backlog), a). | Open |

### 3.3 What is not modelled

**Fact.** Code reads these channels, but no equipment record describes them: other tank fluids (`freshWater`, `wasteWater`, `blackWater`), solar, shore power, bilge and generator.

Generator-hours candidates come from every `propulsion.*.runTime` (`control-panel/equipment.py` `signalk_candidates`), so a main engine is also offered. The profile has no generator concept.

### 3.4 Lists still fixed to two engines

**Fact.** Boat Chat still holds some names for port, starboard, the `shunt` bank and tanks 0 and 1.

| Where (`boat-chat/`) | Effect today |
| --- | --- |
| `app.py` `PROPULSION_PATHS` | Used only by `propulsion_summary`, which only a test calls. No answer depends on it. |
| `app.py` `TRIP_CORE_PATHS` | For trip questions, adds these paths to the history query when they exist. A boat with other instance names gets no extra paths from this list. |
| `app.py` `analyze_history_rows` | Looks for minutes where port and starboard RPM are close. Other engine names are not compared. |
| `app.py` `fuel_balance_summary` | Reads port and starboard only. It returns unsupported unless `profile_runtime.legacy_pair` matches. |
| `telemetry_cache.py` `power_observations` columns `port_rpm`, `starboard_rpm` | Kept for old rows. The indexer writes them as null and uses `engine_rpm_state_json`, which holds any engine. `classify_power_observation` falls back to the old columns. |

### 3.5 Rules

| Rule | Mark |
| --- | --- |
| New features take equipment from the profile, never from a literal path. | Rule |
| A new equipment kind extends the profile. Do not add a third model. | Rule |

## 4. Channels and identity

### 4.1 Path grammars

**Fact.** These accept different strings.

| Grammar | What it checks | Accepts |
| --- | --- | --- |
| `common/boat_profile.py` `_PATH` | Whole path | Dot-separated segments, each starting with a letter or digit, then letters, digits, `_` or `-` |
| `displays/schema.py` `SK_PATH` | Whole path, at least two segments | First segment a letter then letters or digits; later segments may start with `_` or `-` |
| `control-panel/equipment.py` `INSTANCE` | One instance segment | Letters, digits, `_`, `-`, up to 80 characters |
| `ha-setup/inventory.py` `SEGMENT` | One instance segment | Starts with a letter or digit, up to 32 characters |
| `displays/catalog.py` `SEGMENT_RE` | One instance segment | Letters, digits, `_`, `-`, no length limit |

Examples that split them:

- `electrical.batteries._house.voltage` passes `SK_PATH` and fails `_PATH`.
- An instance of 40 `x` characters passes `INSTANCE` and `SEGMENT_RE` and fails `SEGMENT`.

### 4.2 Home Assistant entity id grammars

**Fact.**

| Grammar | `sensor.House_V` | `sensor2.house_v` |
| --- | --- | --- |
| `displays/schema.py` `HA_ENTITY_ID` | Refused | Refused |
| `control-panel/discovery.py` `ENTITY_ID` | Accepted | Refused |
| `ha-setup/hasetup.py` `_ENTITY_ID_RE` | Refused | Accepted |
| `scripts/vesselstack-alerts.py` `ENTITY_RE` | Accepted | Refused |

These patterns differ in upper case and in digits before the dot. Home Assistant itself uses lower case ids.

`control-panel/equipment.py` `HA_ENTITY` is narrower again: `sensor.` entities only, lower case, up to 120 characters.

### 4.3 Rules

| Rule | Mark |
| --- | --- |
| The Signal K instance is the join key between systems, including VesselTwin. Keep it stable. | Rule |
| Do not derive identity from a label. Labels change. | Rule |

## 5. Readings and units

### 5.1 Where values are stored

| Statement | Mark |
| --- | --- |
| Signal K and both boat InfluxDB buckets hold SI values. | Fact |
| The `homeassistant` bucket holds whatever unit Home Assistant shows. | Fact |
| Boat Chat converts from path to quantity (`boat-chat/signalk_units.py` `PATTERNS`), then applies your unit system (`boat-chat/display_units.py`). | Fact |
| Displays convert from quantity to unit (`displays/catalog.py` `QUANTITIES`, `displays/conversions.py` `CONVERSIONS`). `ha-setup` reuses these (`hasetup_render.py` `_quantity`). | Fact |

### 5.2 Real differences today

**Fact.**

| Case | Boat Chat | Displays |
| --- | --- | --- |
| Barometric pressure, `us_customary` | inHg | hPa |
| Engine pressure, `metric` | kPa | bar |
| State of charge with no unit metadata and a value above 1.2 | Taken as already a percentage (`_state_of_charge`) | Always multiplied by 100 (`ratio->%`), so a non-compliant source reads wrong |

### 5.3 Rules

| Rule | Mark |
| --- | --- |
| Store SI. Convert only at the projection. The `homeassistant` bucket is the exception: it keeps the unit Home Assistant shows. | Rule |
| Carry the unit with the value. | Rule |
| Never guess a unit. Use the unit the source gives, or the SI unit the Signal K specification defines for that path. | Rule |

## 6. Freshness

**Fact.** Each consumer has its own limit, so the same reading can be current on one screen and old on another.

| Limit | Value | Defined in | What it is about |
| --- | --- | --- | --- |
| Boat Chat own-boat readings and status | 600 s | `boat-chat/data_age.py` `FRESH_SECONDS` | Sensor |
| Equipment tab candidates | 900 s | `control-panel/equipment.py` `FRESH_SECONDS` | Sensor |
| Boat Chat cached summaries | 900 s | `boat-chat/app.py` `TELEMETRY_CACHE_FRESH_SECONDS` | Cache |
| Displays, per item | `stale_after_s`, 1 to 3600 s allowed; the catalog uses 10 to 3600 | `displays/catalog.json` | Sensor |
| Home Assistant starter sensors | `max_age` per reading; 0 means never stale | `ha-setup/readings.json`, `ha-setup/signalk.jinja` | Sensor |
| Alerts stale data | 15 min by default | `ALERT_STALE_DATA_MINUTES` | Sensor data arriving |

| Rule | Mark |
| --- | --- |
| Name whether a limit is about a sensor, a cache or a job. | Rule |
| A missing or old value is unknown. It is never zero and never ok. | Rule |
| One shared policy ([section 17](#17-open-decisions-and-backlog), e). | Open |

## 7. Severity

### 7.1 Vocabularies

**Fact.**

| Consumer | Values | Defined in |
| --- | --- | --- |
| Displays | `ok`, `warn`, `alarm`, `unknown` | `displays/severity.py` `numeric_sev`, `notification_sev` |
| Boat Chat status alerts (`severity`) | `ok`, `warning`, `unknown`, `neutral` | `boat-chat/status_model.py` |
| Boat Chat attention items (`severity`) | `warning`, `unknown`, `notice` (overdue maintenance only) | `boat-chat/status_model.py` |
| Boat Chat status cards (`tone`) | `normal`, `warning`, `unknown`, `neutral` | `boat-chat/status_model.py` |

In the display summary, `unknown` outranks `ok` (`displays/topics.py` `SUMMARY_RANK`). The firmware numbers differ (`displays/render.py` `SEV_NUMBERS`: 0 unknown, 1 ok, 2 warn, 3 alarm). Do not compare those numbers as a rank.

### 7.2 Low battery

**Fact.** Three rules exist.

| Where | Rule |
| --- | --- |
| Boat Chat status | Warns below 20 % state of charge on the primary bank |
| Alerts (`scripts/vesselstack-alerts.py`) | Compares the voltage of every bank with the one `ALERT_BATTERY_LOW_V` |
| Displays | Thresholds set per item |

Signal K `warn`, `alarm` and `emergency` notifications, and the configured bilge entity `on`, are Boat Chat `warning`.

One voltage limit cannot fit banks of different nominal voltage.

| Rule | Mark |
| --- | --- |
| Severity is a function of a reading and a threshold you set. | Rule |
| New consumers use the display vocabulary (`ok`, `warn`, `alarm`, `unknown`). | Rule |

## 8. Stores

### 8.1 What each store holds

**Fact.**

| Store | Holds | Written by | Read by | Kept for | Can it be rebuilt? |
| --- | --- | --- | --- | --- | --- |
| Raw bucket (`INFLUXDB_RAW_BUCKET`) | Own-boat points, at most one per second per path (`onlySelf`, `resolution` 1000 ms) | Signal K InfluxDB plugin (`scripts/configure-signalk-datapath.py`) | Downsample task, Grafana, alerts, Control Panel, `vesselstackctl` data checks and optional Node-RED flows. In Boat Chat only `propulsion_summary`, which only a test calls | 30 days on a fresh install; existing installs keep what they had | No |
| History bucket (`INFLUXDB_HISTORY_BUCKET`) | One-minute means; `min` and `max` for linear `value`; circular values as `sin`, `cos` and a vector mean; text and boolean fields dropped | Downsample task (`scripts/bootstrap-influx.sh`) | Boat Chat, `scripts/cruise-efficiency.py` and optional Node-RED flows. The Grafana data source defaults to this bucket, but the supplied boat panels query raw | Created with 8760h | Only while raw still holds the period. After that it is the **only** copy: treat it as a record, not a cache |
| `homeassistant` bucket | Home Assistant history | Home Assistant, only when `ha-influx` is enabled | Boat Chat, when history is asked for | 720h | No |
| `ais` bucket | Nothing found | No writer found in this repository | Name is configured, never queried | 168h | Not applicable |
| `boat_memory.sqlite`: documents | Document index | `boat-chat/memory_index.py` | Boat Chat | Until rebuilt | Yes |
| `boat_memory.sqlite`: `telemetry_summaries` | Prepared summaries and status snapshot | Indexer (`boat-chat/telemetry_cache.py`) | Boat Chat | Replaced in place | Yes |
| `boat_memory.sqlite`: older owner rows | The chat tables, `maintenance_tasks` and the `status_history` category from before the move; left for a later release to remove | Only clear and prune (chat tables), and the import marker | The import (`boat-chat/owner_store.py`) | Chat rows pruned at 180 days | No |
| `boat_owner.sqlite` | `chat_sessions`, `chat_requests`, `chat_feedback`, `maintenance_tasks`, `status_history` | `boat-chat/owner_store.py`, used by `session_store.py` and `telemetry_cache.py` | Boat Chat, indexer | Chats pruned at 180 days; maintenance tasks and status history never | **No** |
| `snapshots/owner-*.sqlite` beside it | Daily copies of `boat_owner.sqlite`: the newest 7 and the one with the most tasks; same disk, not a backup | `boat-chat/owner_store.py`, run by the indexer | `vesselstackctl owner-data`, `doctor` | Pruned after each new copy; can hold cleared chats while kept | No |
| `power_tracking.sqlite` | `power_observations` | Indexer | Boat Chat | 400 days | **No**, it is a source of truth |
| Config JSON, `displays.json` | Owner choices | Their CLIs and the Control Panel | Many | Until changed | No |
| Auth stores | Hashes and signed-in devices | `common/vesselstack_auth.py` `AuthStore` | Control Panel, Boat Chat | Until expiry or revoke | No |
| Alerts `state.json` | Alert state and queue | `scripts/vesselstack-alerts.py` | Same, `vesselstackctl` | Current state | No, a lost file may repeat alerts |
| Prometheus | Metrics. The default config scrapes only Prometheus; host metrics need node-exporter | Prometheus | Grafana | 30 days by default | No |
| Mosquitto retained messages | Last value per topic | Bridge and displays | Displays, bridge | Until replaced | Bridge topics yes |

A damaged `boat_memory.sqlite` is renamed as a whole (`memory_index.quarantine_corrupt`) and an empty one is created. `boat_owner.sqlite` is not affected. A damaged or missing owner file is never renamed or recreated automatically; you recover it with `vesselstackctl owner-data recover` or by hand ([BOAT_CHAT.md](BOAT_CHAT.md#recover-a-damaged-owner-data-file)). A full backup archives both `VESSELSTACK_ROOT` and `VESSELSTACK_DATA` (`scripts/vesselstackctl`).

**Fact.** Boat Chat and `scripts/cruise-efficiency.py` read only your own boat from the raw and history buckets (`boat-chat/app.py` `flux_own_boat_filter`). A point is kept when it has the tag `self` = `true`, which the Signal K InfluxDB plugin adds to own-vessel points, or when its measurement is `navigation.attitude.pitch`, `.roll` or `.yaw`, which the plugin never tags. The limit of that exception: if another vessel's attitude were recorded, it would pass. AIS does not normally send attitude. The `homeassistant` bucket has no `self` tag and is not filtered.

**Fact.** Boat Chat fuel summaries report `recorded_from` only when the first engine sample in the period is more than a day after its start and the history bucket holds no sample of a configured engine's `revolutions` or `fuel.rate` before the period (`boat-chat/app.py` `records_start`). Engines that send only with the ignition on are otherwise not treated as missing records. A failed check sets `records_note` and no date. Samples older than the bucket's retention are gone, so they cannot count.

### 8.2 Flow and cadence

**Fact.** Timers marked "after" count from the end of the previous run, so they are not fixed rates.

| Step | Cadence | Defined in |
| --- | --- | --- |
| Signal K plugin flush to raw | 10 s | `scripts/configure-signalk-datapath.py` |
| Downsample task | Every 1 m, offset 10 s | `scripts/bootstrap-influx.sh` |
| Telemetry sample | 5 min after | `systemd/vesselstack-telemetry-sample.timer.in` |
| Telemetry indexer | 30 min after | `systemd/vesselstack-telemetry-indexer.timer` |
| Alerts | 60 s after | `systemd/vesselstack-alerts.timer.in` |
| Home Assistant starter sensors poll Signal K | 10 s | `ha-setup/readings.json` `scan_interval_s` |
| Grafana dashboard refresh | 30 s | `templates/grafana/dashboards/boat-overview.json` |

The downsample script notes that its Flux was not executed when written. Verify it on InfluxDB 2.x.

### 8.3 Rules

| Rule | Mark |
| --- | --- |
| Every store declares its owner, retention and whether it can be rebuilt. | Rule |
| Rebuildable data and owner data do not share a file. `boat_memory.sqlite` still holds the older copy of owner rows until a later release removes it. | Rule |
| A derived cache key includes the profile fingerprint and, where the calculation can change, a calculation version. | Rule |
| Deltas of counters use `max` and `min`, not `mean`. | Rule |
| Never average angles arithmetically. | Rule |
| Every query on a Signal K bucket uses the shared own-boat rule. In Python that is `boat-chat/app.py` `flux_own_boat_filter`. | Rule |
| A missing bucket setting means the `LEGACY_DEFAULTS` name (`common/config_registry.py`: `vesselstack_raw`, `vesselstack_1m`), not the fresh-install default (`signalk`, `signalk_1m`). Old installs depend on it. | Rule |

## 9. Scale and performance

**Fact** (the budget): one Pi, one boat.

**Estimates**, derived from code and not measured:

| Quantity | Estimate |
| --- | --- |
| Raw points per path per day | Up to 86,400 |
| Raw points per day at 50 paths | About 4.3 million |
| History fields per linear path | 3 (`value`, `min`, `max`) |
| History points per year at 50 linear paths | About 79 million |

| What is already good | Mark |
| --- | --- |
| History queries batch many paths in one filter and cap the rows (`boat-chat/app.py` `HISTORY_MAX_ROWS`, `flux_measurement_filter`). | Fact |
| Status pages read a prepared snapshot (`telemetry_indexer.py` `refresh_latest_context`). | Fact |
| The indexer records `elapsed_ms` per item. | Fact |

| What grows with data age or size | Mark |
| --- | --- |
| The 30-minute indexer recomputes year-long engine and fuel summaries from scratch (`boat-chat/telemetry_indexer.py` `refresh_all`, `use_cache=False`). | Fact |
| The indexer unit has `TimeoutStartSec=600s`, against `1500s` for the lighter sample job. It runs the year-long items last and stores each result as it goes. | Fact |
| Grafana boat panels read raw, so they show nothing older than raw retention. | Fact |
| Boat Chat status and indexer checks read Home Assistant one entity per request (`get_ha_states`). Entity searches fetch all states at once (`get_ha_all_states`). | Fact |

| Rule | Mark |
| --- | --- |
| Long ranges read history, not raw. | Rule |
| Past days do not change, so summarise them once. | Rule |
| One bounded query for many paths, never one per path. | Rule |
| Never put a changing value (time, session, message text) in an InfluxDB measurement or tag. | Rule |
| Every list has a stated maximum. | Rule |
| Measure `indexer.last_run` on a real Pi before optimising. | Rule |

## 10. Platform

### 10.1 Terms

**Fact.**

| Term | Meaning | Defined in |
| --- | --- | --- |
| Component | A managed part of the installation, by id | `common/config_registry.py` `CORE_COMPONENTS`, `COMPOSE_COMPONENTS`, `SYSTEMD_COMPONENTS` |
| App | A view you open | `common/apps_catalog.py` `APPS` |
| Add-on | Its own compose project: `dockge`, `uptime-kuma` | `common/apps_catalog.py`, `scripts/vesselstackctl` |
| Feature | A setting group that is not a managed component: `gateway`, `remote` | `SETTINGS` `component` |
| Compose service | A container definition | `templates/compose.yml` |
| Compose profile | Switch for optional services. `ais` and `metrics` differ from component ids `ais-catcher` and `node-exporter` | `templates/compose.yml` |
| Unit | A systemd service or timer | `systemd/` |
| Setting | A named value with an owner | `SETTINGS`, `Setting.owner` |
| Port | Host port per app, checked before changes | `apps_catalog.PORTS`, `common/port_plan.py` |
| Version pin | An image version override; empty means the release default | `common/component_versions.py` |
| Release | A tagged, verifiable version | [Updating](UPDATING.md) |
| Backup, restore | Archive of the installation and its data, and its return | `scripts/vesselstackctl` |
| Lifecycle lock | One mutating operation at a time | `common/lifecycle_lock.py` |

### 10.2 Exceptions and rules

| Statement | Mark |
| --- | --- |
| Boat Chat and the Control Panel also define settings or choices outside the registry (`common/setting_choices.py`, `control-panel/app.py` `FIELDS`). | Fact |
| The Signal K port is fixed at 3000 in `common/port_plan.py` and `common/gateway.py`, but taken from `SIGNALK_URL` in `common/apps_catalog.py`. | Fact |
| Which Signal K port rule to keep (section 17, f). | Open |
| Tests fail when these deliberate duplicates drift: older-install bucket names, metric unit names, port defaults, MQTT user name pattern, MQTT topic root, instrument id pattern, compose service names, setting component ids, Home Assistant "no value" states, the Home Assistant version fallback in `install.sh`. | Fact |
| Add a new component to the registry first. Every other table refers to its id. | Rule |
| If a definition must be duplicated, add a test that compares the copies. | Rule |

## 11. Displays and messaging

**Fact.** The model is:

- `display` names a `board`, and the board lists the `layouts` it can draw.
- `display` has `pages`, and each page has `items`.
- An item is an instrument, a notification or a Home Assistant item. All three share one id namespace.
- A `theme` sets the colours.

| MQTT topic under `vesselstack/v1` | Holds |
| --- | --- |
| `instruments/<id>`, `notifications/<id>`, `ha/<id>` | Values |
| `alarms/summary` | Current alarm summary |
| `bridge/...` | Bridge state and clock |
| `displays/<mqtt user>/status` | Display `online` or `offline` |

| Statement | Mark |
| --- | --- |
| Accounts are generated per role with least privilege (`displays/mqtt_auth.py` `render_acl`). | Fact |
| Bridge liveness (`bridge/status`) is deliberately not retained (`displays/bridge.py` `on_mqtt_connected`). A retained `bridge/service` record keeps the last known state with a time, for tools. | Fact |
| Display status **is** retained (`displays/esphome/app/vesselstack.yaml` `birth_message`, `will_message`). By the same reasoning it could show a stale `online` after a power cut. Inferred, not reproduced. | Open |
| Retain values, not liveness. | Rule |

## 12. Access

**Fact.** These are the terms. This page holds no values.

| Term | Meaning |
| --- | --- |
| Credential | Any secret that grants access |
| Passphrase | What you type to sign in. Stored only as a scrypt hash (`*_PASSPHRASE_HASH`) |
| Access code, admin code | Boat Chat codes. Their setting names end in `_TOKEN` |
| Signed-in device | A device that holds its own token. Only its digest is stored |
| Pairing code | Short-lived code that signs in a new device |
| Role | `access` or `admin` (`common/vesselstack_auth.py` `ROLES`) |

| Rule | Mark |
| --- | --- |
| Never put a secret value in a document, an example or a log. | Rule |

## 13. VesselTwin boundary

**Fact.**

| Side | Does |
| --- | --- |
| VesselStack | Preloads the plugin (`SIGNALK_VESSELTWIN_PRELOAD`), links to it and shows a read-only card |
| VesselTwin for Signal K | Holds the credential and sends |
| VesselTwin | Owns the long-term record |

| Rule | Mark |
| --- | --- |
| The join key is the Signal K instance. | Rule |
| VesselStack must work with no VesselTwin account and stores no connection state. | Rule |

See [the VesselTwin connection guide](VESSELTWIN.md).

## 14. Saved documents

**Fact.**

| Document | Version key | Unknown version | Unknown field |
| --- | --- | --- | --- |
| `displays.json` | `schema` | Refused | Refused (`displays/schema.py` `_unknown`) |
| Boards registry, themes | `schema` | Refused | Refused |
| Display catalog | `schema` | Refused | Refused inside an entry, accepted at the top level (`validate_catalog`) |
| `displays.secrets.json` | `schema` | Refused, never overwritten | Not checked at the top level |
| Auth stores | `schema` | Refused, never repaired or overwritten | Kept at the top level; dropped from device and pairing records (`common/vesselstack_auth.py` `_normalize`) |
| Boat profile | `schema_version` | Refused | Refused |
| `equipment.json` | `version` | Refused | Accepted, except inside `draft` (`valid_draft`) |
| Owner setup | `version` | Refused | Dropped on read |
| Alerts `state.json` | `version` is written but **never checked** | Accepted | Kept. An unreadable file is renamed `.corrupt` |
| Bridge state | `format` | Treated as no saved state | Ignored |
| `ha-setup` state | `schema` (`ha-setup/hasetup.py` `STATE_SCHEMA`) | Refused | Accepted on read; a starter rewrite keeps only the `influx` section of the old file (`_carry_influx`) |

| Rule for new documents | Mark |
| --- | --- |
| Use the key `schema`. Reject unknown versions. | Rule |
| Say what happens to unknown fields. | Rule |
| Write atomically. Never silently reset owner data. | Rule |
| Do not rename existing keys. | Rule |

## 15. Glossary of overloaded words

**Rule.** Use the preferred term in new names and text.

| Word | Means several things | Preferred |
| --- | --- | --- |
| Device | Signed-in browser, ESP32 screen, NMEA hardware | "signed-in device", "display", "instrument" or "sensor" |
| Display, screen, board | A configured unit, its glass, its hardware type | "display" for the configured unit, "board" for the hardware type |
| Token, code, passphrase | API secret, Boat Chat code, typed secret | "token" for machine secrets, "access code" or "admin code", "passphrase" |
| Status, state, health, severity | Service up, a value, a check, a judgement | "severity" for ok/warn/alarm, "health" for services, "state" for stored values |
| Service, component, app | systemd or compose unit, registry id, a view | As in section 10 |
| Role | Access role, battery bank role, MQTT account role | Qualify it: "access role", "bank role", "account role" |
| Bridge | Display bridge process, network bridge | "display bridge" |
| Pairing | Sign-in pairing, VesselTwin pairing, Bluetooth | Qualify it |
| Managed | VesselStack runs it, or only configures it | "managed" only for what VesselStack runs |
| Owner | You (the boat owner), or the writer of a setting | "you" or "boat owner"; "setting owner" for `Setting.owner` |
| Mode | Signal K mode, watch mode, unit system | Qualify it |
| Equipment, instrument, sensor, reading | Physical thing, display item or sensor, measuring part, one value | "equipment", "display instrument", "sensor", "reading" |
| Source | Signal K source label, data provider, source code | "source label", "data source" |

## 16. Checklist for new work

**Rule.** Answer each before you add an entity, store, setting or unit.

- [ ] Is the concept already on this page?
- [ ] Which file owns it, and who writes it?
- [ ] What is its id, and is it stable?
- [ ] What is the join key to other concepts?
- [ ] What is the quantity and its SI unit?
- [ ] What is the freshness limit, and is it about a sensor, a cache or a job?
- [ ] Where does severity come from?
- [ ] Which store, what retention, and can it be rebuilt?
- [ ] What bounds the count and growth?
- [ ] What is the `schema` key and the failure policy?
- [ ] Who may read it?
- [ ] What happens when the source is missing?

## 17. Open decisions and backlog

**Open.**

| | Decision | Recommendation | Trigger |
| --- | --- | --- | --- |
| a | Link the two equipment models | The profile is the list of equipment. An `equipment.json` record gains an optional reference to a profile id | Before adding a new equipment kind |
| c | Incremental daily summaries for the indexer | Read `indexer.last_run` on a Pi first. Raising the 240 s limit is a smaller first step. Skipping the refresh of the "first engine run" summary is not a safe shortcut, because a cached "no run found" could then last up to 24 hours | Indexer time near the limit |
| e | One freshness and severity policy for all consumers | Per-quantity limits, starting from the display catalog | Before adding another consumer |
| f | One Signal K port rule | Use the configured port everywhere | A report of a non-default port |

Backlog:

| Item | Note | Mark |
| --- | --- | --- |
| Unused `ais` bucket | Created and configurable, no writer or query found | Open |
| Pressure units differ | Section 5.2 | Open |
| Retained display status | Inferred, not reproduced | Open |
| Generator identity | No profile concept; engines are offered as generators | Open |
| Per-bank low-voltage limits | One limit covers all banks | Open |
| Alerts state version unchecked | Section 14 | Open |
| Late points | The plugin flush interval and the task offset are both 10 s, so a late point may miss its downsample window. Inferred, not reproduced | Open |
| Unused `propulsion_summary` | Only a test calls it | Open |
