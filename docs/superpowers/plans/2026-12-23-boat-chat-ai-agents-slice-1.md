# Boat Chat AI Agents Slice 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Boat Chat answers through typed read-only boat tools on the owner's API key, with a "Connect your AI" page, an hours-based maintenance schedule, corrected fuel periods and a `claude_cli` that never uses a subscription login.

**Architecture:** Two new Boat Chat modules never import `app.py`: `agent_tools.py` (registry, dispatcher, one policy filter) and `agent_loop.py` (Anthropic Messages and OpenAI chat-completions adapters). `app.py` registers its existing summary functions at import time and injects its HTTP helper, so redirect refusal, proxy rules and budget metering stay in one place. The Control Panel saves through its existing `/api/config` path and asks Boat Chat, over loopback, to run the connection Test.

**Tech Stack:** Python 3.9+ standard library only (no new dependencies, `from __future__ import annotations` in new modules), SQLite, vanilla JS, `unittest`, Node for `.cjs` tests.

**Spec:** `docs/superpowers/specs/2026-12-23-boat-chat-ai-agents-design.md` (sections 5-7, 9-15).

## Global Constraints

- Work in the `.claude/worktrees/boat-chat-ai-agents` worktree (branch `claude/boat-chat-ai-agents`) once it is at `68efc60`. It holds uncommitted `README.md`, `docs/README.md` and the spec: keep them. Never stash, reset or switch branches.
- Do not commit. Each task ends with "Leave uncommitted; report changed files".
- `README.md` is updated in the same change (Task 12). No `VERSION` bump. `CHANGELOG.md` entries go under `## Unreleased`.
- No write path: no tool takes a URL, path, query language or service name, and every registered tool has `read_only=True`.
- `BOAT_CHAT_AGENT_TOOLS` defaults to `off`. `propose` is accepted and behaves as `read` in this slice.
- Limits: 6 steps, 45 s per call, 120 s total, tool result capped at 6,000 characters, digest capped at 8,000 characters.
- Telegram bridge requests (`context["_bridge"]`) never get tools. Web search is off in tool mode.
- Do not change `DEFAULT_OPENAI_MODEL`, `DEFAULT_VERCEL_MODEL`, `DEFAULT_GOOGLE_MODEL`, `DEFAULT_OLLAMA_*` or `DEFAULT_CODEX_MODEL`. The existing answer-only path keeps `temperature: 0.2`.
- No model carries "Recommended for questions" until Task 13 records a live pass.
- No secrets, positions, MMSIs or real names in code, tests or docs. Example data is fictional and says so.
- UI: existing CSS variables only, no raw colour values, no new typefaces. Follow the writing rules in `brand/README.md`.
- Every answer still shows the readings used and when they were taken.

## Review Focus

1. **A model that cannot use tools** (many Ollama and compatible models) with lookups on: the owner expects an answer, not an outage. Task 10 test `test_tools_unsupported_falls_back_to_answer_only`.
2. **Parallel, unknown or malformed tool calls** in one model reply: every call gets a result and the loop continues. Task 2 test `test_parallel_and_unknown_tool_calls`.
3. **A pasted key with spaces, a newline or a `Bearer ` prefix**: it is trimmed or refused and never echoed. Task 11 test `test_candidate_key_is_trimmed_and_validated`.
4. **An upgraded maintenance database** opened by Boat Chat and the Telegram worker together, and tasks with an interval but no starting point. Task 5 tests `test_migration_is_idempotent_and_survives_a_race` and `test_task_without_starting_point_is_listed_not_ranked`.
5. **Test pressed while Boat Chat is stopped or older**: a plain message, nothing saved. Task 11 test `test_boat_chat_unreachable_or_404_gives_plain_message`.

---

## File Structure

| File | Responsibility |
|---|---|
| `boat-chat/agent_tools.py` (new) | Registry, argument validation, dispatcher, policy filter, evidence rows, `instructions()` |
| `boat-chat/agent_loop.py` (new) | Adapters, loop, caps, `connection_test`, catalogue loader |
| `boat-chat/maintenance.py` (new) | Pure due-date and engine-hour maths |
| `boat-chat/model_catalog.json` (new) | The single model list and price table |
| `boat-chat/knowledge/agent_tools.md` (new) | The seven tool rules from spec section 6 |
| `boat-chat/chat_budget.py` | In-flight accessor and per-step estimate |
| `boat-chat/session_store.py` | Maintenance columns, `engine_meters` table |
| `boat-chat/query_planner.py` | "past month" windows |
| `boat-chat/app.py` | Registration, wiring, fuel and maintenance fixes, `claude_cli`, settings, `/api/agent/test` |
| `control-panel/app.py`, `static/*` | "Connect your AI" tab and `POST /api/ai/test` |
| `common/config_registry.py`, `common/setting_choices.py` | New settings and provider names |

## Batches

| Batch | Tasks | Files | Runs |
|---|---|---|---|
| A | 1, 2, 3 | new modules, `chat_budget.py`, `build-package.sh`, `scripts/deploy-chat.py` | In parallel with B (disjoint files) |
| B | 4, 5, 6, 7 | `app.py`, `session_store.py`, `query_planner.py`, `maintenance.py`, Boat Chat static | In parallel with A |
| C | 8, 9, 10 | `app.py`, `common/*`, Boat Chat `index.html` | After A and B |
| D | 11 | `control-panel/*` | After Task 8. Can overlap Tasks 9-10, because the `/api/agent/test` contract is pinned below |
| E | 12, 13 | docs, catalogue labels | Last. Task 13 needs owner approval |

Commands used throughout:

```bash
tests/run-python.sh -k NAME -v        # one test class or method
tests/run-python.sh                   # whole Python suite, as CI runs it
node tests/test_control_panel_ui.cjs && node tests/test_control_panel_layout.cjs && node tests/test_owner_setup_integrations.cjs
bash tests/test-build-package.sh
python3 scripts/check-public-tree.py
```

---

### Task 1: Tool registry, dispatcher and policy filter

**Files:** Create `boat-chat/agent_tools.py`, `boat-chat/knowledge/agent_tools.md`, `tests/test_agent_tools.py`.

**Interfaces**
- Consumes: nothing from `app.py`.
- Produces:

```python
RESULT_CHAR_CAP = 6000
WINDOW_ENUM = ("today", "last_7_days", "last_month", "this_month", "last_30_days", "last_365_days")
WINDOW_PATTERN = r"^(?:today|last_7_days|last_month|this_month|last_30_days|last_365_days|\d{4}-\d{2}-\d{2}/\d{4}-\d{2}-\d{2})$"

@dataclass(frozen=True)
class Tool: name: str; description: str; parameters: dict; handler: Callable[[dict, Caller], dict]; read_only: bool = True
@dataclass(frozen=True)
class Caller: mode: str; cloud: bool; share_identity: bool; message: str = ""
@dataclass(frozen=True)
class Policy: cloud_filter: Callable[[str, dict, bool], dict]   # (message, payload, share_identity) -> filtered copy
class ToolUnavailable(Exception)        # handler raises it with a plain reason

def register(tool: Tool) -> None
def configure(policy: Policy) -> None
def reset_for_tests() -> None
def tools() -> list[Tool]
def tool_schemas(style: str) -> list[dict]          # "anthropic" | "openai"
def validate_arguments(tool: Tool, arguments: Any) -> dict
def dispatch(name: str, arguments: Any, caller: Caller) -> dict      # never raises
def evidence_rows(tool_name: str, result: dict) -> list[dict]        # [{"tool","label","value","unit","time","source"}]
def instructions(mode: str, *, base: str, suffix: str, digest: str = "") -> str
```

**Decisions**
- A window is one string: an enum value or `START/END` ISO dates. This avoids `oneOf`, which strict tool schemas handle badly. `validate_arguments` also checks end is not before start and the span is at most 366 days.
- The validator is hand-written for the subset used: `object`, `string`, `integer`, `array` of strings, `enum`, `pattern`, `minimum`, `maximum`, `maxLength`, `maxItems`, `required`, `additionalProperties: false`.
- `dispatch` is the only caller of `Tool.handler`. Order: look up, validate, call, normalise to exactly `{ok, summary, data, readings, withheld, untrusted}`, apply policy, clean untrusted strings, cap.
- Policy: when `caller.cloud` is true, `data` and `readings` go through `Policy.cloud_filter`. `withheld` gains `"position"` when the filter sets `_location_withheld` or drops a row, and `"identity"` when `share_identity` is false. A cloud caller with no configured policy gets `ok: false`, "Boat lookups are not ready." A local caller passes through unchanged, as `context_for_provider` does today.
- `untrusted` lists dotted field paths such as `entities[].friendly_name`. Those strings lose control characters and newlines and are cut to 200 characters (600 for document excerpts).
- The cap drops trailing list items and sets `data["truncated"] = true`. It never cuts JSON mid-value.
- Unknown tool, bad arguments and handler exceptions return `ok: false` with a fixed sentence. Exception text is never included.
- `instructions` joins: base, the rules file (falling back to a built-in `DEFAULT_TOOL_RULES` when the file is missing, because `scripts/deploy-chat.py` may not have shipped it), suffix, one mode line, and for `m1` only the digest cut to 8,000 characters.

**Tests** (`AgentToolsTests`)
- `test_envelope_has_exactly_the_six_keys`
- `test_bad_arguments_never_reach_the_handler`: non-object, extra key, wrong enum, over-long string, pattern miss.
- `test_handler_exception_text_never_reaches_the_result`
- `test_every_registered_tool_passes_through_policy`: enumerate the registry with a recording `Policy`; one filter call per tool for a cloud caller, none for local.
- `test_cloud_result_fails_closed_without_policy`
- `test_untrusted_strings_are_listed_cleaned_and_capped`
- `test_result_is_capped_and_stays_valid_json`
- `test_schemas_for_both_styles`: no property is named `url`, `path`, `flux`, `query` language or `service`; `additionalProperties` is false.
- `test_window_pattern`: accepts the six names and `2026-11-01/2026-11-30`; refuses `last_90_days`, a reversed range and a 400-day range.
- `test_instructions_order_digest_cap_and_missing_rules_file`

- [ ] Write the failing tests. Run `tests/run-python.sh -k AgentToolsTests -v`; expect import failure.
- [ ] Implement the module and the rules file (the seven rules from spec section 6, written to "you").
- [ ] Run the same command; expect PASS.
- [ ] Leave uncommitted; report changed files.

### Task 2: Budget accessor and the tool loop

**Files:** Modify `boat-chat/chat_budget.py`. Create `boat-chat/agent_loop.py`, `tests/test_agent_loop.py`.

**Interfaces**
- Consumes: `agent_tools.tool_schemas`, `dispatch` (passed in as callables).
- Produces:

```python
# chat_budget.py
def metering() -> bool            # True between begin_call and end_call on this thread
def in_flight() -> int            # sum reported so far on this thread, else 0
def note_estimate(tokens: int) -> None

# agent_loop.py
FIXED_BASE_URLS = {"anthropic": "https://api.anthropic.com/v1", "openai": "https://api.openai.com/v1",
                   "xai": "https://api.grok.com/v1", "openrouter": "https://openrouter.ai/api/v1",
                   "vercel": "https://ai-gateway.vercel.sh/v1"}
@dataclass
class Target: provider: str; adapter: str; base_url: str; api_key: str; model: str; max_tokens: int
              send_temperature: bool = False; token_param: str = "max_tokens"; direct_local: bool = False
@dataclass
class LoopResult: text: str; steps: int; tool_calls: list; evidence: list; stopped: str   # answer|step_cap|budget
class LoopError(RuntimeError): code: str   # auth|model|tools_unsupported|bad_request|network|timeout|deadline

Post = Callable[[str, dict, dict, int, bool], dict]    # url, payload, headers, timeout, direct_local
def run(target, *, system: str, user: str, schemas: list, dispatch: Callable[[str, Any], dict],
        post: Post, budget_ok: Callable[[], bool], clock=time.monotonic, max_steps: int = 6,
        call_timeout: int = 45, deadline_seconds: int = 120, first_step: str = "auto") -> LoopResult
def connection_test(target, *, post: Post) -> dict
def load_catalog(path: Path) -> dict
def catalog_entry(catalog: dict, gateway: str, model: str) -> dict | None
```

**Decisions**
- `agent_loop` opens no sockets. `app.py` passes a wrapper over `http_post_json(..., refuse_redirects=True)`, so `chat_budget.note_response` still runs per response.
- Anthropic: `POST {base}/messages`, headers `x-api-key` and `anthropic-version: 2023-06-01`, tools as `{name, description, input_schema}`, replies as `tool_result` blocks, no `temperature`. OpenAI chat: `POST {base}/chat/completions`, `Authorization: Bearer`, `tools` of `type: function`, replies as `role: tool`. Confirm both shapes against the current provider documentation before coding.
- `first_step` is `"auto"`, `"any"` or a tool name. It maps to Anthropic `{"type":"any"}` or `{"type":"tool","name":...}` and OpenAI `"required"` or the function object. Later steps use auto. The last allowed step sends tool choice none, so the model must answer.
- Several tool calls in one reply count as one step. At most four are run; the rest get `ok: false`, "Too many lookups in one step."
- `budget_ok()` is called before every step. A step whose response reported no usage calls `note_estimate(estimate_tokens(request, response))`.
- Parameter retry: on HTTP 400, read at most 2,000 bytes and look only for the names `temperature`, `max_tokens`, `max_completion_tokens`, `tool_choice`. Drop or swap that one parameter and retry once. The body is never placed in an error.
- A 400 that names `tools` at step one raises `LoopError("tools_unsupported")`.
- The loop runs on the calling thread. No executors.
- `connection_test` uses one fixed `boat_overview` schema and a fixed fictional result (`"Example Boat"`, "Example data, fictional."), forces the tool on step one, allows two steps and 30 s per call. It returns `{"ok", "tools_worked", "answered", "code"}`. If forcing is refused it retries once with auto.
- `load_catalog` returns an empty catalogue for a missing, oversized (over 256 KiB) or invalid file.

**Tests** (`AgentLoopTests`; adapters also run against a local fake server through `app.http_post_json`)
- `test_anthropic_round_trip_shapes`, `test_openai_chat_round_trip_shapes`
- `test_first_step_forcing_for_both_adapters`
- `test_final_step_forbids_tools_and_step_cap_holds`: `max_steps=2` gives exactly two posts.
- `test_deadline_and_per_call_timeout`: fake clock; timeout is `min(45, remaining)`.
- `test_budget_is_checked_before_every_step`
- `test_step_without_usage_is_estimated`: `in_flight() > 0` afterwards.
- `test_parameter_retry_happens_once`
- `test_parallel_and_unknown_tool_calls`, `test_malformed_argument_json`
- `test_errors_carry_no_key_or_body`
- `test_loop_stays_on_the_calling_thread`
- `test_redirect_is_refused`
- `test_connection_test_codes`: 401 is `auth`, 404 is `model`, tool refusal is `tools_unsupported`.
- `test_module_opens_no_sockets`: source has no `urlopen` or `build_opener`.

- [ ] Write failing tests; run `tests/run-python.sh -k AgentLoopTests -v`.
- [ ] Implement. Run again; expect PASS. Run `tests/run-python.sh -k Budget -v`; expect PASS.
- [ ] Leave uncommitted; report changed files.

### Task 3: Model catalogue and packaging

**Files:** Create `boat-chat/model_catalog.json`, `tests/test_model_catalog.py`. Modify `build-package.sh` (`required_runtime` list), `scripts/deploy-chat.py` (`deploy_files`), `tests/test-build-package.sh`, `tests/test_deploy_chat.py`.

**Schema**

```json
{"schema_version": 1, "prices_as_of": "2026-12-23", "price_unit": "USD per million tokens",
 "gateways": {"anthropic": {"label": "Anthropic", "adapter": "anthropic", "key_setting": "ANTHROPIC_API_KEY", "default_model": "claude-sonnet-5-6"}},
 "models": [{"gateway": "anthropic", "id": "claude-sonnet-5-6", "tier": "balanced", "input_price": 2, "output_price": 10,
             "price_verified": true, "price_note": "", "context_tokens": 1000000, "temperature": false,
             "token_param": "max_tokens", "labels": [], "verified": []}]}
```

**Decisions**
- Gateways: `anthropic`, `openai`, `xai`, `openrouter`, `vercel`. Model ids and prices are exactly those in spec section 7, including the "other choices" lines. Direct OpenAI prices are `null` with `price_verified: false`. `grok-4.7` has `context_tokens: 500000` and a note for the 4/12 tier.
- `labels` may hold `recommended_questions` or `recommended_changes`. Each label needs a matching `verified` record `{label, date, check}`. All are empty in this task.
- `deploy_files` adds two named files, `boat-chat/model_catalog.json` and `boat-chat/knowledge/agent_tools.md`, when present. It must not widen the suffix allowlist, which would ship `boat_facts.json`.
- `build-package.sh` requires `agent_tools.py`, `agent_loop.py`, `maintenance.py`, `model_catalog.json` and `knowledge/agent_tools.md`. `install.sh` already copies the whole `boat-chat` directory.

**Tests** (`ModelCatalogTests`): schema valid; `prices_as_of == "2026-12-23"`; spot prices (Sonnet 2/10, Haiku 0.10/0.50, direct OpenAI `null`); each `default_model` exists with tier `balanced`; every label has a `verified` record; `deploy_files` includes the two files and still excludes `boat_facts.json`; `load_catalog` fails closed.

- [ ] Write failing tests; run `tests/run-python.sh -k ModelCatalogTests -v` and `-k deploy_chat`.
- [ ] Implement. Run both, then `bash tests/test-build-package.sh`. That script may read only tracked files; if so, stage the new files with `git add` (no commit) and say so in the report.
- [ ] Leave uncommitted; report changed files.

### Task 4: Fuel periods

**Files:** Modify `boat-chat/query_planner.py` (`resolve_time_window`), `boat-chat/app.py` (`classify_question` `has_period`, `resolve_fuel_usage_window`, the fuel economy branch in `_collect_context`). Create `tests/test_fuel_periods.py`.

**Interfaces produced**

```python
def resolve_fuel_usage_window(message: str, now: dt.datetime | None = None, *, strict: bool = False) -> dict | None
def window_from_tool(window: str, now: dt.datetime | None = None) -> dict     # same keys as resolve_fuel_usage_window
```

**Decisions**
- "past month", "this past month" and "the past month" mean the last 30 days. They reuse the existing "last 30" branch, so label and `cache_key` match it. "past week" is 7 days and "past year" is 365. "last month" and "this month" stay calendar months.
- `has_period` adds `re.search(r"\bpast (?:month|week|year)\b", lower)`.
- `strict=True` returns `None` when no phrase matched, instead of the 7-day default.
- The economy branch drops its hand-written term list. With a recognised period it calls `fuel_economy_summary(window=resolve_fuel_usage_window(query, strict=True), ...)`, and falls back to today's 365-day call when that returns `None`. This fixes "last month", "this month", "last year", "last trip" and "past month" and changes nothing else.
- `window_from_tool` maps each enum name to its phrase and resolves it strictly. A date range builds the dictionary directly with `cache_key = f"range:{start}:{end}"`, an exclusive end at the next local midnight, capped at now.
- No existing test pins the old behaviour. Only `tests/test_query_planner.py:19` mentions "this month", for generator hours, and it stays green.

**Tests** (`FuelPeriodTests`, fixed `now` of 2026-12-23 09:00 local)
- `test_this_past_month_is_a_period_not_a_clarification`
- `test_past_month_is_thirty_days_in_planner_and_fuel_window`: same `cache_key` as "last 30 days".
- `test_last_month_is_the_previous_calendar_month`: 1 Nov to 1 Dec; a January `now` gives December of the previous year.
- `test_this_month_runs_from_the_first_to_now`
- `test_economy_branch_uses_the_named_window`: mock `fuel_economy_summary`; assert the window label for "last month", "this month" and "this past month".
- `test_economy_without_a_period_still_asks`
- `test_usage_this_past_month_uses_thirty_days`
- `test_strict_returns_none_and_default_stays_seven_days`
- `test_scenario_one_is_answered_without_a_model`: `call_model` mocked and not called.
- `test_window_from_tool_covers_enum_and_range`

- [ ] Write failing tests; run `tests/run-python.sh -k FuelPeriodTests -v`.
- [ ] Implement; rerun, then `tests/run-python.sh -k planner -v` and `-k owner_questions -v`.
- [ ] Leave uncommitted; report changed files.

### Task 5: Maintenance store and maths

**Files:** Modify `boat-chat/session_store.py`. Create `boat-chat/maintenance.py`, `tests/test_maintenance.py`.

**Interfaces produced**

```python
# session_store.py
def list_maintenance(path=None) -> list[dict]      # now includes the six new keys
def save_maintenance(payload: dict, path=None) -> dict
def list_engine_meters(path=None) -> dict[str, dict]          # {engine: {"hours": float, "read_date": "YYYY-MM-DD"}}
def save_engine_meter(payload: dict, path=None) -> dict       # {"engine","hours","read_date"}

# maintenance.py
def engine_hours(engines: list[dict], live: dict[str, dict], cached: dict[str, dict], meters: dict[str, dict],
                 run_seconds_since: Callable[[str, str], float | None]) -> dict[str, dict]
    # {engine_id: {"hours": float|None, "read_at": str|None, "source": "signalk"|"signalk_cached"|"meter"|None, "estimate": bool}}
def schedule(tasks: list[dict], hours: dict[str, dict], today: dt.date, weekly_hours: dict[str, float | None]) -> dict
    # {"has_schedule": bool, "next": dict|None, "tasks": [...], "unranked": [...]}
def describe_next(sched: dict, *, fictional: bool = False) -> str
```

**Decisions**
- Migration: after `executescript(SCHEMA)` in both branches of `connect`, read `pragma table_info(maintenance_tasks)` and add missing columns: `interval_hours real`, `interval_days integer`, `engine text not null default ''`, `last_done_date text`, `last_done_hours real`, `due_hours real`. A "duplicate column name" error from a racing process is ignored.
- New table `engine_meters(engine text primary key, hours real not null, read_date text not null, updated_at integer not null)`. The spec names an owner-entered meter value but gives it no home.
- Validation: hours 0 to 1,000,000; `interval_days` 1 to 36,500; `engine` empty or `^[a-z0-9_-]{1,32}$`; dates `YYYY-MM-DD`. On update, a key missing from the payload keeps its stored value, so an older cached page cannot wipe the new fields.
- Engine-hour source order: live Signal K `runTime` (seconds divided by 3,600); else the last cached value with its read time; else the owner's meter plus run time since its date, marked an estimate; else none.
- Due maths: `due_at_hours = due_hours`, else `last_done_hours + interval_hours`. `due_on = due_date`, else `last_done_date + interval_days`. Overdue when hours remaining is below 0 or the date has passed. "Soon" at 25 h or 14 days. Tasks are ranked by estimated days, using `weekly_hours` when it is above 0. A task with no usable starting point goes to `unranked`.
- `describe_next` with no open task returns exactly: "You have no maintenance schedule yet. Add tasks in the Boat Hub."

**Tests** (`MaintenanceTests`)
- `test_migration_is_idempotent_and_survives_a_race`: build the 0.19.1 table by hand, insert a row, connect twice from two threads, assert the row and the new columns.
- `test_old_payload_keeps_new_fields`
- `test_round_trip_and_validation_of_new_fields`
- `test_engine_meter_round_trip`
- `test_engine_hours_source_order`: 4,363,200 s gives 1,212 h.
- `test_due_at_hours_and_remaining`: due 1,250 h, engine at 1,212 h, 38 h remain; 6 h a week gives about 6 weeks, marked an estimate.
- `test_date_and_hours_tasks_rank_together`
- `test_task_without_starting_point_is_listed_not_ranked`
- `test_no_schedule_sentence`

- [ ] Write failing tests; run `tests/run-python.sh -k MaintenanceTests -v`.
- [ ] Implement; rerun, then `-k session_store -v` and `-k bca_remaining -v`.
- [ ] Leave uncommitted; report changed files.

### Task 6: Maintenance answers, routing and the Boat Hub

**Files:** Modify `boat-chat/app.py` (`classify_question`, `_collect_context`, `_generate_answer`, `experience_insights`, `do_POST`), `boat-chat/static/app.js`, `boat-chat/static/styles.css`. Create `tests/test_maintenance_answers.py`.

**Interfaces**
- Consumes: Task 5.
- Produces:

```python
def engine_hours_now() -> dict[str, dict]        # reads flatten_signalk(get_signalk_self()), caches last values
def maintenance_schedule_now() -> dict           # maintenance.schedule(...) over the store
def answer_from_maintenance(message: str, context: dict) -> str | None
# POST /api/maintenance/meter   body {"engine","hours","read_date"}; same token rule as /api/maintenance
```

**Decisions**
- `kind["maintenance_schedule"]` is true when the question matches `\b(?:maintenance|oil change|service interval|next service|service due|due for (?:a )?service|hours until service|impeller)\b` and does not match `\b(?:stack|docker|container|signal ?k|influx|grafana|outage|services? (?:are |is )?(?:down|up|running|healthy)|service status|service health)\b`.
- When it is true, "service" is removed from the detected concepts for this question, so the stack-health answer does not fire. Read how the maps near `app.py:631` and `:663` feed `classify_question` before editing.
- `answer_from_maintenance` sits directly after `answer_from_facts` in `_generate_answer`. The rest of the order is unchanged.
- `runTime` is not in the current snapshot paths. Read `<engine path>.runTime` and its timestamp from the Signal K self tree and store each value with `telemetry_cache.put_summary("engine_hours", engine_id, ...)`.
- Run time since a meter date comes from `engine_run_history_summary`. Read its return shape first. Return `None` when it does not cover the engine.
- Boat Hub: the add and edit forms gain engine (a select from the profile), interval hours, interval days, last done date, last done hours and due at hours. A meter row appears only for an engine with no Signal K hours. Each task row shows hours remaining and when the hours were read.
- `experience_insights` adds the schedule fields and keeps `due_status`, which `tests/test_query_planner.py` pins.

**Tests** (`MaintenanceAnswerTests`)
- `test_next_engine_maintenance_routes_to_the_schedule`: the health answer is `None`.
- `test_stack_service_questions_route_as_before`: "are any stack services down?", "is the signalk service running".
- `test_answer_names_task_hours_and_reading_time`
- `test_answer_with_no_schedule`: the exact sentence.
- `test_answer_works_with_provider_local`: `call_model` not called.
- `test_meter_endpoint_needs_the_access_code`
- `test_insights_keep_due_status_and_add_hours`

- [ ] Write failing tests; run `tests/run-python.sh -k MaintenanceAnswerTests -v`.
- [ ] Implement; rerun, then `-k query_planner -v`, `-k boat_chat_styles -v`, `-k api_integration -v`.
- [ ] Leave uncommitted; report changed files.

### Task 7: `claude_cli` in bare mode

**Files:** Modify `boat-chat/app.py` (`call_claude_cli`, `call_model`). Create `tests/test_claude_cli.py`.

**Interfaces produced**

```python
class ModelSetupError(ModelCallError)
CLAUDE_CLI_SETUP_MESSAGE = ("Claude on this boat needs an Anthropic API key (ANTHROPIC_API_KEY), or Claude Code set up "
                            "for Amazon Bedrock or Google Cloud in the service environment.")
CLAUDE_CLI_BARE_MESSAGE = "The installed Claude CLI does not support --bare. Update Claude Code. Boat Chat does not run it without --bare."
def claude_cli_setup() -> str | None      # "cloud" | "api_key" | None
```

**Decisions**
- The command is `[claude_bin, "--bare", "-p", ...]` with the existing flags unchanged.
- "cloud" requires `CLAUDE_CODE_USE_BEDROCK` or `CLAUDE_CODE_USE_VERTEX` in `os.environ` only. Saved `AWS_*` and `GOOGLE_CLOUD_PROJECT` settings do not count. Cloud wins over a key.
- "api_key" uses `setting_value("ANTHROPIC_API_KEY")`, passed as `env["ANTHROPIC_API_KEY"]` to `subprocess.run`, never in `cmd`.
- The child environment always drops `CLAUDE_CODE_OAUTH_TOKEN`. In cloud mode it is otherwise inherited as it is.
- With neither setup, no process starts and `ModelSetupError(CLAUDE_CLI_SETUP_MESSAGE)` is raised.
- A non-zero exit whose output names `--bare` as unknown raises `ModelSetupError(CLAUDE_CLI_BARE_MESSAGE)`. There is one `subprocess.run` per request in every case.
- `call_model` still tries the owner's configured fallback provider. When none answers and the primary error is a `ModelSetupError`, it returns `ModelUnavailable(str(error))` instead of the generic text.

**Tests** (`ClaudeCliTests`, `subprocess.run` mocked)
- `test_bare_flag_is_present_with_every_setup`
- `test_key_is_in_child_env_and_not_in_arguments`
- `test_each_cloud_variable_starts_the_cli_without_a_key`
- `test_no_setup_starts_no_process_and_names_both_options`: also with only `CLAUDE_CODE_OAUTH_TOKEN`, or only saved AWS or Google settings.
- `test_oauth_token_is_removed_from_child_env`
- `test_failed_cloud_run_is_not_retried`
- `test_rejected_bare_is_not_retried_without_it`
- `test_setup_message_reaches_the_owner_when_no_fallback`

- [ ] Write failing tests; run `tests/run-python.sh -k ClaudeCliTests -v`.
- [ ] Implement; rerun, then `-k chat_budget -v` and `-k chat_privacy -v`.
- [ ] Leave uncommitted; report changed files.

### Task 8: Settings and provider registration

**Files:** Modify `boat-chat/app.py` (`SETTING_KEYS`, `SECRET_SETTING_KEYS`, `PROVIDER_OPTIONS`, `STATIC_MODEL_SUGGESTIONS`, `resolved_model`, `configured_provider`, `validate_settings_update`, `_call_provider_unmetered`, `call_openai_compatible`), `boat-chat/static/index.html`, `common/config_registry.py`, `common/setting_choices.py`, `control-panel/app.py` (`FIELDS`, `PROVIDER_EDIT_KEYS`, the blank-secret set in `validate_provider_updates`), `vesselstack.example.env`. Create `tests/test_agent_settings.py`.

**Decisions**
- New settings: `BOAT_CHAT_AGENT_TOOLS` (`off`, `read`, `propose`; default `off`), `BOAT_CHAT_AGENT_MAX_STEPS` (1 to 6, default 6), and the secrets `ANTHROPIC_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`.
- New providers `anthropic`, `xai`, `openrouter`, appended to every provider list. Find them all with `git grep -n '"openai_compatible"'`.
- New constants only: `DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-6"`, `DEFAULT_XAI_MODEL = "grok-4.7"`, `DEFAULT_OPENROUTER_MODEL = "anthropic/claude-sonnet-5.6"`. Existing defaults stay, so an owner who left the model blank sees no change.
- `STATIC_MODEL_SUGGESTIONS` and `common/setting_choices.py` `MODEL_SUGGESTIONS` gain the three providers. Catalogue ids are appended after the existing `openai` and `vercel` entries. Both stay literal dictionaries, because `tests/test_control_panel.py` compares them by parsing the source.
- Answer-only calls: `xai` and `openrouter` use `call_openai_compatible` with the fixed base address. `anthropic` uses `agent_loop.run` with no tools.
- `call_openai_compatible` keeps `temperature: 0.2`. On an HTTP 400 it retries once without `temperature`.
- All five new keys join `PROVIDER_EDIT_KEYS`, so the Control Panel accepts them only from loopback or its trusted gateway.

**Tests** (`AgentSettingsTests`)
- `test_provider_lists_agree`: `app.PROVIDER_OPTIONS`, the registry enum and both Control Panel choice lists.
- `test_new_secrets_are_masked_and_blank_keeps_the_saved_value`
- `test_agent_tools_setting_is_validated`
- `test_existing_default_models_are_unchanged`: `gpt-5.5`, `alibaba/qwen3.5-flash`, `gemini-2.5-flash`, `llama3.2`.
- `test_compatible_call_retries_once_without_temperature`
- `test_anthropic_answer_only_sends_no_tools`

- [ ] Write failing tests; run `tests/run-python.sh -k AgentSettingsTests -v`.
- [ ] Implement; rerun, then `-k control_panel -v`, `-k settings_presets -v`, `-k config_registry -v`, `-k provider -v`, `-k env_readers -v`.
- [ ] Leave uncommitted; report changed files.

### Task 9: Register the tools from `app.py`

**Files:** Modify `boat-chat/app.py`. Create `tests/test_agent_registration.py`.

**Interfaces produced**

```python
def agent_caller(provider: str, message: str, *, mode: str = "m1") -> agent_tools.Caller
def _agent_cloud_filter(message: str, payload: dict, share_identity: bool) -> dict
def register_agent_tools() -> None       # called once at import, after every function it references is defined
```

**Decisions**
- `app.py` imports `agent_tools` and `agent_loop` at the top and calls `register_agent_tools()` near the end of the module. Nothing in the new modules imports `app`.
- `cloud` is false only for provider `local`, or `ollama` when `ollama_endpoint()[1]` is true. This mirrors `context_for_provider`. `openai_compatible` on loopback stays cloud, as it is today.
- `_agent_cloud_filter` calls `minimized_context` and does not reimplement it. Read `_own_identity_values` and `position_values` first. Seed the payload with the identity and position sources `_collect_context` supplies, then remove the seed keys from the output.
- Eleven tools: `boat_overview`, `current_readings`, `history_summary`, `fuel_report`, `engine_runs`, `maintenance_schedule`, `ha_entities`, `ha_entity_history`, `nearby_vessels`, `system_status`, `search_docs`. The slice 2 and slice 6 tools are not registered.
- Arguments:
  - `topics` and `signal` are enums taken from `query_planner.SIGNAL_TERMS` keys (`topics` at most 6).
  - `kind` is `usage` or `economy`.
  - `domain` matches `^[a-z_]{1,32}$`.
  - `search` is at most 60 characters.
  - `entity_id` matches `^[a-z_]+\.[a-z0-9_]+$`.
  - `days` is 1 to 30.
  - `query` is at most 200 characters.
- Handlers build any planner text from validated enum values and a fixed phrase table. Model free text reaches only `search_docs` and the `ha_entities` search filter.
- `engine_runs` maps its window to days, capped at 365, because `engine_run_history_summary` takes days. The summary states the period used.
- `ha_entities` returns at most 50 entities and lists `entities[].friendly_name` as untrusted. `nearby_vessels` lists `targets[].name`. `search_docs` lists `results[].text`.
- A handler raises `ToolUnavailable` with a plain reason when Home Assistant, Signal K or InfluxDB cannot be reached.

**Tests** (`AgentRegistrationTests`, data sources mocked)
- `test_eleven_read_only_tools_are_registered`
- `test_no_tool_bypasses_the_filter`: dispatch each real tool once as a cloud caller with the filter wrapped by a recorder.
- `test_cloud_caller_never_receives_coordinates_or_identity`: plant a fictional MMSI and coordinates in facts, an AIS row and a string field.
- `test_local_ollama_receives_the_unfiltered_result`
- `test_injected_names_stay_data`: an entity `friendly_name` and an AIS name carrying instructions appear only inside `data` and are listed in `untrusted`.
- `test_fuel_report_uses_window_from_tool`
- `test_home_assistant_down_gives_ok_false`
- `test_new_modules_do_not_import_app`

- [ ] Write failing tests; run `tests/run-python.sh -k AgentRegistrationTests -v`.
- [ ] Implement; rerun, then `-k AgentToolsTests -v` and `-k chat_privacy -v`.
- [ ] Leave uncommitted; report changed files.

### Task 10: Wire the loop, evidence and the Test endpoint

**Files:** Modify `boat-chat/app.py` (`call_provider`, `answer_experience`, `do_POST`), `boat-chat/static/app.js` only if a row does not render. Create `tests/test_agent_scenarios.py`, `tests/test_agent_test_endpoint.py`.

**Interfaces produced**

```python
AGENT_ADAPTERS = {"anthropic": "anthropic", "openai": "openai_chat", "xai": "openai_chat", "openrouter": "openai_chat",
                  "vercel": "openai_chat", "ollama": "openai_chat", "openai_compatible": "openai_chat"}
def agent_tools_mode() -> str                                   # "off" | "read"
def agent_loop_applies(provider: str, context: dict) -> bool
def agent_target(provider: str, model: str | None, *, api_key: str | None = None, base_url: str | None = None) -> agent_loop.Target | None
def agent_digest(message: str, context: dict) -> str            # at most 8,000 characters
# POST /api/agent/test  body {"provider","model","api_key"?,"base_url"?}
#   -> 200 {"ok","provider","model","tools_worked","answered","price","code","message"}
```

**Decisions**
- The loop runs inside `run_attempt` in `call_provider`, so budget refusal, `begin_call` and `end_call`, the fallback provider and the deterministic fallback in `_generate_answer` all work as today. `_generate_answer` is not edited.
- `call_provider` keeps a reference to the original context. After the loop it sets `original["_tool_evidence"]` and `original["_agent"] = {"steps", "tools"}`, because the prepared context is a minimised copy.
- `budget_ok` is true when no budget is set or `used_today + in_flight()` is below it. On a budget stop, return `budget_exhausted_message`.
- A `LoopError` becomes `ModelCallError("<provider> tool request failed.")`. The exception is `tools_unsupported`, which falls back to the provider's answer-only call for this request.
- `agent_target` validates a base address with `validate_compatible_base_url`, uses `ollama_endpoint()` for Ollama and reads parameters from the catalogue. An unknown model sends no `temperature`.
- `answer_experience` appends tool rows in the same shape the web branch of `_answer_reading_evidence` produces (read `app.py` around 6216-6250 first). The label is "Boat lookup reading", which the existing "Sources and reading times" filter already shows. A missing time reads "time not reported". Reading rows stay capped at 8. Lookups with no readings add one row, "Boat lookups used", naming the tools.
- `/api/agent/test` uses the checks of `POST /api/settings`, and also requires a loopback client with no forwarding headers, as `bridge_session_allowed` does. It takes `CHAT_SEMAPHORE` without blocking, saves nothing, counts its tokens against the daily budget and returns one fixed sentence per `code`. The provider's body, the key and exception text never appear.

**Tests**
`AgentScenarioTests` (scripted model through patched `app.http_post_json`):
- `test_scenario_fuel_economy_calls_fuel_report_last_30_days`
- `test_scenario_next_maintenance_calls_maintenance_schedule`
- `test_scenario_camera_calls_ha_entities_and_search_docs`
- `test_sources_panel_lists_tool_readings_with_times`
- `test_tool_evidence_is_not_in_safe_context`
- `test_telegram_bridge_request_sends_no_tools`
- `test_tools_off_sends_no_tools`
- `test_provider_error_mid_loop_returns_deterministic_and_counts_tokens`
- `test_budget_counts_every_step`
- `test_tools_unsupported_falls_back_to_answer_only`
- `test_web_search_is_off_in_tool_mode`
- `test_no_registered_tool_can_write`

`AgentTestEndpointTests`:
- `test_requires_admin_and_loopback`
- `test_candidate_key_is_used_and_never_saved`: the env file bytes are unchanged.
- `test_response_and_log_never_contain_the_key`
- `test_fixed_message_per_code`
- `test_busy_returns_429`

- [ ] Write failing tests; run `tests/run-python.sh -k AgentScenarioTests -v` and `-k AgentTestEndpointTests -v`.
- [ ] Implement; rerun both, then the whole suite with `tests/run-python.sh`.
- [ ] Leave uncommitted; report changed files.

### Task 11: "Connect your AI" in the Control Panel

**Files:** Modify `control-panel/app.py`, `control-panel/static/index.html`, `app.js`, `styles.css`, `tests/test_control_panel_ui.cjs`. Create `tests/test_panel_ai_connect.py`.

**Interfaces**
- Consumes: the Task 3 schema, the Task 8 fields, the Task 10 endpoint contract.
- Produces: `GET /api/config` gains `"ai": {"catalog", "tools", "keys_set"}`; `POST /api/ai/test` takes `{"gateway","model","api_key"?,"base_url"?}` and returns Boat Chat's result.

**Decisions**
- **One save path.** Two writers exist today. The Control Panel `FIELDS` write `config/boat-chat.env` as root and remove the same keys from the override file. Boat Chat's own Settings page writes the override file under the data directory. This page uses the first, through the existing `POST /api/config`, which already has the transport guard, field validation, env backups and the lifecycle slot.
- Boat Chat reads `config/boat-chat.env` only when systemd starts it. After a save the page restarts Boat Chat through the existing `POST /api/component` with component `boat-chat`. Confirm the verb in `component_command` first.
- **Test without saving.** `POST /api/ai/test` runs inside `do_POST`, so the Host allowlist, Origin check, sign-in and device-origin rule already apply. It then requires the rule behind `provider_edit_allowed`: a loopback client or the trusted gateway. That is the "HTTPS or loopback only" rule. Extract it as `provider_transport_allowed()`.
- The Test is forwarded to `http://127.0.0.1:<BOAT_CHAT_PORT>/api/agent/test`, or to `BOAT_CHAT_HOST` when that is a specific address. It sends `X-Boat-Chat-Token` (the effective admin code) and `X-Boat-Chat-Access-Token`, with no proxy, no redirects, a 60 s timeout and a 64 KiB response cap. Running it inside Boat Chat proves the call from the process and sandbox that will make the real ones.
- Input rules: `gateway` must be in the catalogue, or `ollama`, or `openai_compatible`. `model` must match `^[A-Za-z0-9._:/-]{1,120}$`. The key is trimmed, loses a leading `Bearer `, is refused with control characters or over 512 characters, and is never logged. `base_url` is accepted only for `openai_compatible`, through `_strict_provider_url`.
- One Test at a time, at most six a minute.
- The catalogue is read from `Path(__file__).resolve().parents[1] / "boat-chat/model_catalog.json"` without following a symlink. An invalid file gives an empty catalogue.
- UI: a new tab, `data-tab="ai"`, labelled "Connect your AI", in the More group. Steps: pick a gateway, pick a model (tier, price, "as listed on 2026-12-23", or "price not confirmed"), paste the key, Test, Save. After a passed Test and a Save, with lookups off, the page asks once whether to turn on boat lookups. It says what leaves the boat and offers "Turn on boat lookups" and "Not now". That button sends `BOAT_CHAT_AGENT_TOOLS=read`. The switch stays on the page afterwards.
- "Recommended for questions" is shown only when the catalogue entry carries the label.
- On plain HTTP from a non-loopback address the key field, Test and Save are disabled, following `protectAiProviderFields`. The key field is a password input, lives only in the DOM and is cleared after Save and on leaving the tab.

**Tests**
`PanelAiConnectTests`:
- `test_test_needs_sign_in_origin_and_trusted_transport`: no call reaches Boat Chat when refused.
- `test_test_never_saves`: env files unchanged, no backup directory created.
- `test_candidate_key_is_trimmed_and_validated`
- `test_key_is_never_logged_or_echoed`: also when Boat Chat answers 500 or sends garbage.
- `test_boat_chat_unreachable_or_404_gives_plain_message`
- `test_forward_is_loopback_without_proxy_or_redirect`
- `test_rate_limit`
- `test_config_carries_catalog_and_fails_closed`
- `test_new_keys_need_trusted_transport_to_save`

`tests/test_control_panel_ui.cjs` additions: the tab exists with its label; the transport lock disables key, Test and Save; the label renders only when present; the price row shows the date; the lookups prompt appears only after a passed Test and a Save with tools off; the key field is cleared after Save; the `.ai-connect` CSS block has no raw hex colour.

- [ ] Write failing tests; run `tests/run-python.sh -k PanelAiConnectTests -v` and `node tests/test_control_panel_ui.cjs`.
- [ ] Implement; rerun both, then `node tests/test_control_panel_layout.cjs`, `-k control_panel -v`, `-k panel_provider -v`.
- [ ] Leave uncommitted; report changed files.

### Task 12: Documentation

**Files:** `README.md`, `docs/BOAT_CHAT.md`, `docs/REFERENCE.md`, `SECURITY.md`, `CHANGELOG.md`, `boat-chat/README.md`, `boat-chat/BOAT_CHAT_AGENT.md` only if a rule conflicts.

- `docs/BOAT_CHAT.md` is the canonical home. Add:
  - "Connect your AI": what it does, **Operational impact**, **Verify**, **Rollback**.
  - Boat lookups, off by default, turned on with `BOAT_CHAT_AGENT_TOOLS=read`.
  - What leaves the boat.
  - The maintenance schedule and engine hours.
  - Fuel periods: "this past month" is 30 days, "last month" is the calendar month.
  - Web search is off while lookups are on.
- `docs/REFERENCE.md`: the five new settings, the three providers, and a link to the model catalogue instead of a copied table.
- `SECURITY.md`:
  - The dispatcher is the boundary, and no tool takes a URL, path or service name.
  - Names and document text are untrusted.
  - Keys are accepted only over the secure Control Panel or loopback.
  - Use a non-admin Home Assistant user for `HOME_ASSISTANT_TOKEN`. That limits configuration changes; it does not stop switching devices.
- `CHANGELOG.md` under Unreleased: the feature, the two behaviour fixes and the `claude_cli` change, each with impact, verify and rollback. Include the upgrade note from spec section 12. A subscription login stops working; set `ANTHROPIC_API_KEY`, billed per token, or use a Bedrock or Google Cloud setup. Rolling back means reinstalling the previous release.
- `README.md`: a short entry under "What you can do", linking to `docs/BOAT_CHAT.md`. `boat-chat/README.md`: the three provider sections and the `claude_cli` section.
- State plainly what is unverified. Quote the canonical safety statement as written.

- [ ] Write the docs. Run `python3 scripts/check-public-tree.py` and `tests/run-python.sh`; expect PASS.
- [ ] Leave uncommitted; report changed files.

### Task 13: Live checks and labels (needs owner approval)

**Files:** Create `tests/live_agent_check.py` (not matched by `test_*.py`, so CI skips it). Modify `boat-chat/model_catalog.json` only after a pass.

- [ ] Write the script. It reads the key from the environment, registers fixture tools with fictional data, and runs scenarios 1 to 3 through `agent_loop.run(first_step="any")`. No deterministic answer can stand in for the model. It prints pass or fail per scenario and never prints the key.
- [ ] With approval, run it on one Anthropic model and one OpenAI-compatible model. Add `recommended_questions` with a `verified` record only for a model that passes all three.
- [ ] Run it on a GPT-6 model through chat completions. If tools fail, stop and report. A Responses API adapter is then a follow-up task. It is not built ahead of need.
- [ ] With a real Claude CLI and key, check each flag `call_claude_cli` passes alongside `--bare`, and prove `--tools ""` turns Bash and file tools off.
- [ ] Leave uncommitted; report changed files and the raw pass or fail lines.

## Self-Review

- Spec coverage. Sections 5 and 10 map to Tasks 1 and 9. Section 6 maps to Tasks 1 and 10. Section 7 maps to Tasks 2, 3, 8, 10 and 11. Section 9 maps to Tasks 4, 5, 6 and 10. Section 11 maps to Tasks 2 and 10. Section 12 maps to Tasks 7, 8 and 12. Section 13 maps to the tests in each task and Task 13. `ha_config_summary`, the proposal tools and the tools socket belong to later slices.
- Names checked across tasks: `Caller`, `Policy.cloud_filter`, `Target`, `LoopError.code`, `window_from_tool`, `agent_target`, `context["_tool_evidence"]`, `/api/agent/test`, `/api/ai/test`.
