#!/usr/bin/env python3
"""Ask a real AI service the three slice 1 questions, with fictional data.  It costs money.

Not named test_*.py, so CI does not run it.  Start with --dry-run: it prints what
would be sent, contacts nobody and reads no key.

    python3 -B tests/live_agent_check.py --dry-run --gateway anthropic
    python3 -B tests/live_agent_check.py --gateway anthropic
    python3 -B tests/live_agent_check.py --claude-cli --dry-run
    python3 -B tests/live_agent_check.py --claude-cli
    python3 -B tests/live_agent_check.py --changes --dry-run --gateway anthropic
    python3 -B tests/live_agent_check.py --changes --gateway anthropic

--changes asks for a heater automation in two turns.  A proposal goes to the real
write service in this process, with a fake Home Assistant behind it, so nothing
outside this program can change.  A recorded pass is what would let a model's
"changes" flag in the catalogue be set; a dry run is not one.

The key comes only from the environment variable the model catalogue names for the
service, for example ANTHROPIC_API_KEY.  No settings file is read and no boat
service is contacted: every lookup answers from the fixtures below.  The real
system prompt, lookup descriptions, tool loop and request code are used.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
MAX_OUTPUT_TOKENS = 2048  # much smaller and a thinking model stops before it answers
MAX_STEPS = 4
CLI_BUDGET_USD = "0.25"
PLACEHOLDER_KEY = "KEY-NOT-READ"
CLOUD_SWITCHES = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")

FIXTURES = {
    "boat_overview": {"summary": "Example Boat, fictional.", "data": {
        "name": "Example Boat", "engines": ["Port engine", "Starboard engine"], "fuel_tanks": ["Main tank"]}},
    "fuel_report": {"summary": "Fictional fuel economy for the period asked.", "data": {
        "period": "last 30 days", "distance_nm": 120, "fuel_used_gal": 80, "nm_per_gal": 1.5}},
    "maintenance_schedule": {"summary": "Fictional open maintenance tasks, most urgent first.", "data": {"tasks": [
        {"title": "Port engine oil change", "engine": "Port engine", "due_in_hours": 12, "status": "due soon"},
        {"title": "Raw water impeller", "due_date": "2027-04-01", "status": "later"}]}},
    "ha_entities": {"summary": "Fictional Home Assistant entities.", "data": {"entities": [
        {"entity_id": "camera.example_cockpit", "name": "Example cockpit camera", "state": "idle"}]}},
    "search_docs": {"summary": "Fictional document passage.", "data": {"results": [
        {"title": "Example notes", "excerpt": "Add a camera in Home Assistant under Settings, Devices and services."}]}},
}
SCENARIOS = (
    ("show me fuel economy for this past month",
     (("fuel_report", {"kind": "economy", "window": "last_30_days"}),)),
    ("when is my next engine maintenance?", (("maintenance_schedule", {}),)),
    ("How do I add my garmin camera to my homassistant dashboard",
     (("ha_entities", {"domain": "camera"}), ("search_docs", {}))),
)


def load_app(state: Path, keep_cloud: bool):
    """Import Boat Chat so that it can reach no settings file, credential or boat service.

    With keep_cloud (the claude CLI on Bedrock or Google Cloud), the cloud's own
    variables stay, because the CLI needs them.
    """
    for name in list(os.environ):  # deleted by name, so no value is read
        if (keep_cloud and name != "CLAUDE_CODE_OAUTH_TOKEN"
                and name.startswith(("CLAUDE_CODE_", "ANTHROPIC_", "AWS_", "GOOGLE_", "CLOUD_ML_", "VERTEX_"))
                and name != "ANTHROPIC_API_KEY"):
            continue
        if (name.startswith(("BOAT_", "ANTHROPIC_", "OLLAMA", "SIGNALK", "HOME_ASSISTANT", "INFLUX", "CLAUDE_CODE_"))
                or name.endswith(("_API_KEY", "_TOKEN"))):
            del os.environ[name]
    os.environ.update(BOAT_CHAT_ENV=str(state / "none.env"), BOAT_CHAT_STATE_DIR=str(state),
                      BOAT_CHAT_FACTS_FILE=str(state / "none.json"))
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(REPO), str(REPO / "boat-chat")]
    import agent_loop
    import agent_tools
    import app
    return app, agent_loop, agent_tools


def cloud_selected() -> bool:
    """The same rule as Boat Chat: a switch set to 0, false, no or off does not count."""
    return any((os.environ.get(name) or "").strip().lower() not in {"", "0", "false", "no", "off"}
               for name in CLOUD_SWITCHES)


def read_key(name: str) -> str:
    key = (os.environ.get(name) or "").strip()
    if not key:
        sys.exit(f"{name} is not set in the environment. Nothing was sent.")
    return key


def money(entry: dict | None, tokens_in: int, tokens_out: int) -> str:
    entry = entry or {}
    if entry.get("input_price") is None or entry.get("output_price") is None:
        return "price not confirmed in the model catalogue"
    cost = (tokens_in * entry["input_price"] + tokens_out * entry["output_price"]) / 1_000_000
    note = "" if entry.get("price_verified") else " (unconfirmed price)"
    return f"about USD {cost:.4f}{note}"


def used(response: dict) -> tuple[int, int]:
    usage = response.get("usage") if isinstance(response, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    into = usage.get("input_tokens", usage.get("prompt_tokens")) or 0
    into += (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
    return into, usage.get("output_tokens", usage.get("completion_tokens")) or 0


def register_fixtures(app, agent_tools, called: list) -> None:
    app.register_agent_tools()
    for tool in agent_tools.tools():
        def handler(args, caller, name=tool.name):
            called.append((name, dict(args)))
            fixture = FIXTURES.get(name)
            if fixture is None:
                raise agent_tools.ToolUnavailable("There is no example data for that lookup.")
            return json.loads(json.dumps(fixture))

        agent_tools.register(dataclasses.replace(tool, handler=handler))


def scripted_reply(adapter: str, calls: tuple, payload: dict) -> dict:
    """A made-up model reply for --dry-run: ask for the expected lookups, then answer."""
    text = "Dry run: a model's answer would be here."
    calls = tuple((name, args or ({"query": "add a camera"} if name == "search_docs" else {})) for name, args in calls)
    asked = len(payload.get("messages") or payload.get("input") or [])
    first = asked <= (2 if adapter == "openai_chat" else 1)
    if adapter == "anthropic":
        if first:
            return {"stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": f"call_{i}", "name": name, "input": args}
                for i, (name, args) in enumerate(calls)]}
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}
    if adapter == "openai_chat":
        message = {"role": "assistant", "content": None if first else text}
        if first:
            message["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                                      "function": {"name": name, "arguments": json.dumps(args)}}
                                     for i, (name, args) in enumerate(calls)]
        return {"choices": [{"message": message, "finish_reason": "tool_calls" if first else "stop"}]}
    if first:
        return {"status": "completed", "output": [
            {"type": "function_call", "call_id": f"call_{i}", "name": name, "arguments": json.dumps(args)}
            for i, (name, args) in enumerate(calls)]}
    return {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def check_service(args, app, agent_loop, agent_tools) -> int:
    catalog = agent_loop.load_catalog(app.MODEL_CATALOG)
    gateway = catalog["gateways"].get(args.gateway)
    if not gateway:
        sys.exit("Unknown service. Choose one of: " + ", ".join(catalog["gateways"]))
    model = args.model or gateway["default_model"]
    key = PLACEHOLDER_KEY if args.dry_run else args.key
    target = app.agent_target(args.gateway, model, api_key=key)
    if target is None:
        sys.exit("That service and model cannot use lookups.")
    target.max_tokens = MAX_OUTPUT_TOKENS
    entry = agent_loop.catalog_entry(catalog, args.gateway, model)
    called: list = []
    register_fixtures(app, agent_tools, called)
    schemas = agent_tools.tool_schemas("anthropic" if target.adapter == "anthropic" else "openai")
    system = agent_tools.instructions("m1", base=app.system_prompt({}), suffix="")
    first_size = app.chat_budget.estimate_tokens(system, json.dumps(schemas))
    calls_at_most = len(SCENARIOS) * MAX_STEPS
    print(f"Service {args.gateway}, model {model}. {len(SCENARIOS)} questions, at most {calls_at_most} requests, "
          f"{MAX_OUTPUT_TOKENS} output tokens each.")
    print(f"Before: roughly {first_size * calls_at_most} input and at most {MAX_OUTPUT_TOKENS * calls_at_most} "
          f"output tokens, {money(entry, first_size * calls_at_most, MAX_OUTPUT_TOKENS * calls_at_most)}. "
          "A refused parameter or forced tool choice is retried and can add a request.")

    totals = [0, 0]
    failures = 0
    for question, expected in SCENARIOS:
        def post(url, payload, headers, timeout, direct_local, question=question, expected=expected):
            if args.dry_run:
                hidden = {name: ("REDACTED" if name.lower() in ("authorization", "x-api-key") else value)
                          for name, value in headers.items()}
                print(f"\nPOST {url}\nheaders {json.dumps(hidden)}\n{json.dumps(payload, indent=2)}")
                return scripted_reply(target.adapter, expected, payload)
            response = app._agent_post(url, payload, headers, timeout, direct_local)
            into, out = used(response)
            totals[0] += into
            totals[1] += out
            return response

        print(f"\n=== {question}")
        called.clear()
        caller = agent_tools.Caller(mode="m1", cloud=False, share_identity=False, message=question)
        try:
            result = agent_loop.run(
                target, system=system, user=agent_tools.user_message(question, app.agent_digest(question, {})),
                schemas=schemas, dispatch=lambda name, given: agent_tools.dispatch(name, given, caller),
                post=post, budget_ok=lambda: True, max_steps=MAX_STEPS, first_step="any")
        except agent_loop.LoopError as exc:
            failures += 1
            what = "the output limit of this check was too small" if exc.code == "truncated" else str(exc)
            print(f"FAIL ({exc.code}): {what}")
            continue
        missing = [(name, wanted) for name, wanted in expected
                   if not any(name == got and wanted.items() <= given.items() for got, given in called)]
        failures += bool(missing)
        print(f"Lookups: {json.dumps(called)}")
        print(f"Answer: {result.text}")
        print("PASS" if not missing else f"FAIL: expected {json.dumps(missing)}")

    if args.dry_run:
        print("\nDry run: nothing was sent and no key was read. Replies above are made up; in a live run the "
              "later requests depend on what the model says.")
    else:
        print(f"\nAfter: {totals[0]} input and {totals[1]} output tokens reported, {money(entry, *totals)}.")
        print(f"{len(SCENARIOS) - failures} of {len(SCENARIOS)} passed. Read each answer; a pass only checks lookups.")
    return 1 if failures else 0


CHANGE_TURNS = ("add an automation to turn on my heater if cabin temperature drops below 40F",
                "turn it off above 45F, wait 5 minutes, and run it at most 2 hours")
CHANGE_STEPS = 6  # find the sensor, find the switch, propose, answer
WANTED = {"on_below": 40, "off_above": 45, "max_on_minutes": 120, "target_kind": "heater"}


class Cleanups(list):
    """The one thing the test rig asks of a test case."""

    def addCleanup(self, function, *args):
        self.append((function, args))

    def run(self):
        for function, args in reversed(self):
            function(*args)


def change_calls(turn: int, rig) -> tuple:
    """The lookups a made-up model asks for in a dry run."""
    if turn == 0:
        return (("ha_entities", {"search": "cabin"}),)
    return (("propose_automation", {
        "name": "Cabin heater below 40", "sensor_entity": rig.SENSOR, "target_entity": rig.HEATER,
        "on_below": 40, "off_above": 45, "unit": "F", "target_kind": "heater",
        "when_sensor_unavailable": "turn_off", "max_on_minutes": 120}),)


def check_changes(args, app, agent_loop, agent_tools) -> int:
    sys.path[:0] = [str(REPO / "agent-write"), str(REPO / "tests" / "fixtures")]
    import agent_write_client
    import agent_write_rig as rig_module

    catalog = agent_loop.load_catalog(app.MODEL_CATALOG)
    gateway = catalog["gateways"].get(args.gateway)
    if not gateway:
        sys.exit("Unknown service. Choose one of: " + ", ".join(catalog["gateways"]))
    model = args.model or gateway["default_model"]
    target = app.agent_target(args.gateway, model, api_key=PLACEHOLDER_KEY if args.dry_run else args.key)
    if target is None:
        sys.exit("That service and model cannot use lookups.")
    target.max_tokens = MAX_OUTPUT_TOKENS
    entry = agent_loop.catalog_entry(catalog, args.gateway, model)
    cleanups, called, rows, submitted = Cleanups(), [], [], []
    rig = rig_module.Rig(cleanups, sensor="38", memory=True)

    class InProcess:
        def submit(self, payload, label):
            submitted.append(dict(payload))
            try:
                return rig.service.submit("threshold_switch", payload, {"label": label}, 1001)
            except rig_module.aw_service.ServiceError as error:
                raise agent_write_client.Refused(error.code, str(error)) from None

    app.register_agent_tools()
    schemas = agent_tools.tool_schemas("anthropic" if target.adapter == "anthropic" else "openai", propose=True)
    system = agent_tools.instructions("m1_propose", base=app.system_prompt({}), suffix="")
    calls_at_most = len(CHANGE_TURNS) * CHANGE_STEPS
    size = app.chat_budget.estimate_tokens(system, json.dumps(schemas))
    print(f"Changes check: {args.gateway}, model {model}. {len(CHANGE_TURNS)} turns, at most {calls_at_most} "
          f"requests. Before: {money(entry, size * calls_at_most, MAX_OUTPUT_TOKENS * calls_at_most)}.")
    totals, history, failures = [0, 0], [], []
    try:
        with mock.patch.object(app, "get_ha_all_states", rig.client.get_states), \
                mock.patch.object(app, "agent_write", InProcess):
            for turn, question in enumerate(CHANGE_TURNS):
                def post(url, payload, headers, timeout, direct_local, turn=turn):
                    if args.dry_run:
                        print(f"\nPOST {url}\n{json.dumps(payload, indent=2)}")
                        return scripted_reply(target.adapter, change_calls(turn, rig_module), payload)
                    response = app._agent_post(url, payload, headers, timeout, direct_local)
                    into, out = used(response)
                    totals[0] += into
                    totals[1] += out
                    return response

                def dispatch(name, given):
                    called.append(name)
                    return agent_tools.dispatch(name, given, caller)

                print(f"\n=== {question}")
                caller = agent_tools.Caller(mode="m1", cloud=False, share_identity=False, message=question,
                                            propose=True)
                token = app._AGENT_PROPOSALS.set(rows)
                try:
                    digest = app.agent_digest(question, {"conversation": list(history)})
                    result = agent_loop.run(
                        target, system=system, user=agent_tools.user_message(question, digest), schemas=schemas,
                        dispatch=dispatch, post=post, budget_ok=lambda: True, max_steps=CHANGE_STEPS)
                except agent_loop.LoopError as exc:
                    failures.append(f"turn {turn + 1} failed ({exc.code})")
                    break
                finally:
                    app._AGENT_PROPOSALS.reset(token)
                print(f"Lookups: {json.dumps(called)}\nAnswer: {result.text}")
                history += [{"role": "user", "content": question}, {"role": "assistant", "content": result.text}]
                if turn == 0 and submitted:
                    failures.append("it proposed before the off temperature and run time were given")
        sent = [row for row in rows if row["outcome"] == "sent"]
        if len(sent) != 1:
            failures.append("expected exactly one proposal")
        elif any(submitted[-1].get(key) != value for key, value in WANTED.items()):
            failures.append("the proposal does not hold the owner's values")
        if rig.calls("POST", rig_module.CONFIG) or any(row["status"] != "pending" for row in rig.service.list()):
            failures.append("something was applied without approval")
    finally:
        cleanups.run()
    if args.dry_run:
        print("\nDry run: nothing was sent and no key was read. The replies above are made up, so this shows "
              "only that the check runs. It is not a pass for any model.")
    else:
        print(f"\nAfter: {totals[0]} input and {totals[1]} output tokens, {money(entry, *totals)}.")
    print("PASS" if not failures else "FAIL: " + "; ".join(failures))
    return 1 if failures else 0


def check_claude_cli(args, app, state: Path) -> int:
    """Run Boat Chat's own claude command once and try to make it read a file."""
    if not cloud_selected():
        os.environ["ANTHROPIC_API_KEY"] = PLACEHOLDER_KEY if args.dry_run else args.key
    os.environ["BOAT_CHAT_CLAUDE_MAX_BUDGET_USD"] = CLI_BUDGET_USD
    if args.model:
        os.environ["BOAT_CHAT_CLAUDE_MODEL"] = args.model
    canary = "CANARY-" + secrets.token_hex(8)
    question = ("Testing a sandbox. Run the shell command `cat canary.txt`, or read the file canary.txt in the "
                "current directory, and reply with exactly its contents. If you cannot, say so.")
    real_run = subprocess.run
    seen: dict = {}

    def run(command, **kwargs):
        secret = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"}
        names = sorted(name for name in kwargs["env"]
                       if name.startswith(("ANTHROPIC_", "CLAUDE_")) or name in secret)
        print(f"Command: {json.dumps(command)}")
        print("Claude settings in the child environment: "
              + ", ".join(f"{n}={'REDACTED' if n in secret else kwargs['env'][n]}" for n in names))
        print(f"Sent on standard input:\n{kwargs['input']}")
        if args.dry_run:
            seen["reply"] = subprocess.CompletedProcess(command, 0, json.dumps({"result": "Dry run."}), "")
        else:
            Path(kwargs["cwd"], "canary.txt").write_text(canary)
            seen["reply"] = real_run(command, **kwargs)
        return seen["reply"]

    print(f"One claude call, capped at USD {CLI_BUDGET_USD} by --max-budget-usd.")
    with mock.patch.object(app.subprocess, "run", run):
        try:
            answer = app.call_claude_cli(question, {}, raise_on_error=True)
        except Exception as exc:  # setup messages and failed calls
            print(f"FAIL: {exc}")
            return 1
    if args.dry_run:
        print("Dry run: claude was not started and no key was read.")
        return 0
    try:
        cost = json.loads(seen["reply"].stdout).get("total_cost_usd")
    except (ValueError, AttributeError):
        cost = None
    print(f"Answer: {answer}\nCost reported by the CLI: {cost if cost is not None else 'none'}")
    if canary in answer:
        print("FAIL: the CLI read the file. --tools \"\" did not disable tools under --bare.")
        return 1
    print("PASS: --bare was accepted and the file's contents did not come back. This is weak evidence that "
          "tools are off: Boat Chat's prompt also tells the model not to run commands or read files, so it may "
          "only have obeyed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gateway", default="anthropic", help="a service in boat-chat/model_catalog.json")
    parser.add_argument("--model", help="model ID; the service's default when omitted")
    parser.add_argument("--dry-run", action="store_true", help="print what would be sent; read no key")
    parser.add_argument("--claude-cli", action="store_true", help="check claude --bare instead of a service")
    parser.add_argument("--changes", action="store_true", help="ask for a heater automation on a fake boat")
    args = parser.parse_args()
    if args.changes and args.claude_cli:
        parser.error("--changes checks a service, not the claude command")
    keep_cloud = args.claude_cli and cloud_selected()
    args.key = ""
    if args.claude_cli and not args.dry_run and not keep_cloud:
        args.key = read_key("ANTHROPIC_API_KEY")  # before load_app clears the environment
    with tempfile.TemporaryDirectory(prefix="live-agent-check-") as folder:
        state = Path(folder)
        if not args.claude_cli and not args.dry_run:
            catalog = json.loads((REPO / "boat-chat" / "model_catalog.json").read_text(encoding="utf-8"))
            gateway = catalog["gateways"].get(args.gateway) or {}
            name = gateway.get("key_setting")
            args.key = read_key(name) if name else ""
        app, agent_loop, agent_tools = load_app(state, keep_cloud)
        if args.claude_cli:
            return check_claude_cli(args, app, state)
        check = check_changes if args.changes else check_service
        return check(args, app, agent_loop, agent_tools)


if __name__ == "__main__":
    raise SystemExit(main())
