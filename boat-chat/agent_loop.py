"""Bounded tool loop with Anthropic Messages, OpenAI chat and OpenAI Responses adapters.

This module opens no sockets. The caller passes post(), which keeps redirect refusal,
proxy rules and token metering in one place. Each model turn is replayed exactly as it
arrived, because providers reject or lose reasoning from an edited turn.
"""
from __future__ import annotations

import json
import time
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import agent_destination
import agent_tools
import chat_budget

FIXED_BASE_URLS = agent_destination.FIXED_BASE_URLS
ADAPTERS = ("anthropic", "openai_chat", "openai_responses")
MAX_CALLS_PER_STEP = 4
CATALOG_MAX_BYTES = 256 * 1024
_ERROR_BODY_BYTES = 2000
_BUDGET_TEXT = "Today's model token budget is used up, so I stopped before finishing the answer."

_MESSAGES = {
    "auth": "The AI provider refused the key.",
    "model": "The AI provider does not offer that model to this key.",
    "tools_unsupported": "That model cannot use boat lookups.",
    "bad_request": "The AI provider refused the request.",
    "rate_limit": "The AI provider is limiting requests. Try again shortly.",
    "server": "The AI provider returned an error or an unreadable reply.",
    "network": "The AI provider could not be reached.",
    "timeout": "The AI provider took too long.",
    "deadline": "The answer took too long.",
    "truncated": "The model ran out of room before it finished.",
    "refused": "The model declined to answer.",
    "empty": "The model returned no answer.",
}

Post = Callable[[str, dict, dict, int, bool], dict]


@dataclass
class Target:
    provider: str
    adapter: str
    base_url: str
    api_key: str = field(repr=False)
    model: str
    max_tokens: int
    send_temperature: bool = False
    token_param: str = "max_tokens"
    direct_local: bool = False


@dataclass
class LoopResult:
    text: str
    steps: int
    tool_calls: list
    evidence: list
    stopped: str  # answer | step_cap | budget


class LoopError(RuntimeError):
    """A failure with a code and a fixed sentence. It never carries a key or a response body."""

    def __init__(self, code: str):
        super().__init__(_MESSAGES[code])
        self.code = code


@dataclass
class _Turn:
    calls: list  # [(call id, name, arguments, arguments_ok)]
    text: str
    replay: list  # messages or input items, verbatim


def _arguments(raw: Any) -> tuple[Any, bool]:
    if not isinstance(raw, str):
        return raw, True
    try:
        return (json.loads(raw) if raw.strip() else {}), True
    except ValueError:
        return None, False


class _Anthropic:
    path = "/messages"
    params = ("temperature", "tool_choice")

    def __init__(self, target: Target, system: str, user: str, schemas: list):
        self.target, self.system, self.schemas = target, system, schemas
        self.history: list = [{"role": "user", "content": user}]

    def headers(self) -> dict:
        return {"x-api-key": self.target.api_key, "anthropic-version": "2023-06-01"}

    def payload(self, choice: str) -> dict:
        named = {"auto": {"type": "auto"}, "none": {"type": "none"}, "any": {"type": "any"}}
        payload = {"model": self.target.model, "max_tokens": self.target.max_tokens, "system": self.system,
                   "messages": list(self.history)}
        if self.schemas:  # the API refuses tool_choice without tools
            payload.update(tools=self.schemas, tool_choice=named.get(choice) or {"type": "tool", "name": choice})
        return payload

    def parse(self, response: dict) -> _Turn:
        stop = response.get("stop_reason")
        if stop == "refusal":
            raise LoopError("refused")
        if stop in ("max_tokens", "model_context_window_exceeded"):
            raise LoopError("truncated")
        content = response.get("content")
        if not isinstance(content, list) or stop == "schema_enforcement_failed":
            raise LoopError("server")
        blocks = [block for block in content if isinstance(block, dict)]
        calls = [(block.get("id"), block.get("name"), block.get("input"), True)
                 for block in blocks if stop == "tool_use" and block.get("type") == "tool_use"]
        text = "".join(str(block.get("text") or "") for block in blocks if block.get("type") == "text")
        return _Turn(calls, text, [{"role": "assistant", "content": content}])

    def add_results(self, turn: _Turn, outcomes: list) -> None:
        self.history += turn.replay
        self.history.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": agent_tools.to_json(result),
             "is_error": not result.get("ok")} for call_id, result in outcomes]})


class _OpenAIChat:
    path = "/chat/completions"
    params = ("temperature", "max_tokens", "max_completion_tokens", "tool_choice")

    def __init__(self, target: Target, system: str, user: str, schemas: list):
        self.target, self.schemas = target, schemas
        self.history: list = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def headers(self) -> dict:
        return {"Authorization": "Bearer " + self.target.api_key}

    def payload(self, choice: str) -> dict:
        if choice == "any":
            tool_choice: Any = "required"
        elif choice in ("auto", "none"):
            tool_choice = choice
        else:
            tool_choice = {"type": "function", "function": {"name": choice}}
        payload = {"model": self.target.model, "messages": list(self.history), "tools": self.schemas,
                   "tool_choice": tool_choice, self.target.token_param: self.target.max_tokens}
        if self.target.send_temperature:
            payload["temperature"] = 0.2
        return payload

    def parse(self, response: dict) -> _Turn:
        choices = response.get("choices")
        if response.get("error") or not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LoopError("server")
        message, finish = choices[0].get("message"), choices[0].get("finish_reason")
        if finish == "length":
            raise LoopError("truncated")
        if finish == "error" or not isinstance(message, dict):
            raise LoopError("server")
        if finish == "content_filter" or message.get("refusal"):
            raise LoopError("refused")
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        calls, raw_calls = [], []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") if isinstance(raw, dict) else None
            if not isinstance(function, dict):
                raise LoopError("server")
            if not raw.get("id"):  # some compatible servers omit it
                raw = dict(raw, id="call_%d_%d" % (len(self.history), index))
            raw_calls.append(raw)
            arguments, valid = _arguments(function.get("arguments"))
            calls.append((raw["id"], function.get("name"), arguments, valid))
        if raw_calls and raw_calls != message["tool_calls"]:
            message = dict(message, tool_calls=raw_calls)
        return _Turn(calls, str(content or ""), [message])

    def add_results(self, turn: _Turn, outcomes: list) -> None:
        self.history += turn.replay
        self.history += [{"role": "tool", "tool_call_id": call_id, "content": agent_tools.to_json(result)}
                         for call_id, result in outcomes]


class _OpenAIResponses:
    """Direct OpenAI: its current models do not take function tools with reasoning on chat completions."""

    path = "/responses"
    params = ("temperature", "tool_choice")

    def __init__(self, target: Target, system: str, user: str, schemas: list):
        self.target, self.system = target, system
        # Non-strict: strict mode would demand every optional argument.
        self.schemas = [dict(schema["function"], type="function", strict=False) for schema in schemas]
        self.history: list = [{"role": "user", "content": user}]

    def headers(self) -> dict:
        return {"Authorization": "Bearer " + self.target.api_key}

    def payload(self, choice: str) -> dict:
        if choice == "any":
            tool_choice: Any = "required"
        elif choice in ("auto", "none"):
            tool_choice = choice
        else:
            tool_choice = {"type": "function", "name": choice}
        # store=false keeps boat data out of OpenAI's stored responses; reasoning comes back encrypted.
        return {"model": self.target.model, "instructions": self.system, "input": list(self.history),
                "tools": self.schemas, "tool_choice": tool_choice,
                "max_output_tokens": self.target.max_tokens, "store": False}

    def parse(self, response: dict) -> _Turn:
        status = response.get("status")
        if status == "incomplete":
            reason = (response.get("incomplete_details") or {}).get("reason")
            raise LoopError("refused" if reason == "content_filter" else "truncated")
        output = response.get("output")
        if response.get("error") or status == "failed" or not isinstance(output, list):
            raise LoopError("server")
        calls, texts, final = [], [], []
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "function_call":
                arguments, valid = _arguments(item.get("arguments"))
                calls.append((item.get("call_id"), item.get("name"), arguments, valid))
            elif item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "refusal":
                        raise LoopError("refused")
                    if part.get("type") == "output_text":
                        texts.append(str(part.get("text") or ""))
                        if item.get("phase") == "final_answer":
                            final.append(texts[-1])
        # Commentary before a tool call is not the answer.
        return _Turn(calls, "".join(final or texts), output)

    def add_results(self, turn: _Turn, outcomes: list) -> None:
        self.history += turn.replay
        self.history += [{"type": "function_call_output", "call_id": call_id, "output": agent_tools.to_json(result)}
                         for call_id, result in outcomes]


_ADAPTER_CLASSES = {"anthropic": _Anthropic, "openai_chat": _OpenAIChat, "openai_responses": _OpenAIResponses}


def _error_body(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read(_ERROR_BODY_BYTES).decode("utf-8", "replace").lower()
    except Exception:
        return ""
    finally:
        exc.close()


def _status_code(status: int) -> str:
    if status in (401, 403):
        return "auth"
    if status == 404:
        return "model"
    if status in (408, 504):
        return "timeout"
    if status == 429:
        return "rate_limit"
    return "server" if status >= 500 else "bad_request"


def _names_tools(body: str) -> bool:
    return any(mark in body for mark in ("support tools", "support tool use", "tool use", "tool calling",
                                          "function calling", "'tools'", '"tools"', "`tools`", " tools ", "tools."))


class _Session:
    def __init__(self, target: Target, adapter: Any, post: Post, clock: Callable[[], float],
                 call_timeout: int, deadline_seconds: int, deadline: float | None = None):
        self.target, self.adapter, self.post, self.clock = target, adapter, post, clock
        self.call_timeout = call_timeout
        self.deadline = clock() + deadline_seconds if deadline is None else deadline
        self.forced_refused = False
        self.swapped: str | None = None

    def _adjust(self, payload: dict) -> dict:
        name = self.swapped
        if name and name in payload:
            value = payload.pop(name)
            if name == "max_tokens":
                payload["max_completion_tokens"] = value
            elif name == "max_completion_tokens":
                payload["max_tokens"] = value
        return payload

    def send(self, choice: str, first: bool) -> dict:
        while True:
            if self.forced_refused and choice != "none":
                choice = "auto"
            remaining = self.deadline - self.clock()
            if remaining < 1:
                raise LoopError("deadline")
            payload = self._adjust(self.adapter.payload(choice))
            url = self.target.base_url.rstrip("/") + self.adapter.path
            try:
                response = self.post(url, payload, self.adapter.headers(),
                                     int(min(self.call_timeout, remaining)), self.target.direct_local)
            except urllib.error.HTTPError as exc:
                status, body = exc.code, _error_body(exc)
                # tool_choice first: that error also mentions tools. Gateways do not all answer 400.
                if (status in (400, 404, 422) and "tool_choice" in body
                        and choice not in ("auto", "none") and not self.forced_refused):
                    self.forced_refused = True
                    continue
                if status == 400:
                    name = next((item for item in self.adapter.params if item in payload and item in body), None)
                    if name and self.swapped is None:
                        self.swapped = name
                        continue
                if first and status in (400, 404) and _names_tools(body):
                    raise LoopError("tools_unsupported") from None
                raise LoopError(_status_code(status)) from None
            except urllib.error.URLError as exc:
                # socket.timeout is not TimeoutError before Python 3.10; both are OSError subclasses.
                slow = "timeout" in type(exc.reason).__name__.lower()
                raise LoopError("timeout" if slow else "network") from None
            except Exception as exc:
                if "timeout" in type(exc).__name__.lower():
                    raise LoopError("timeout") from None
                raise LoopError("network" if isinstance(exc, OSError) else "server") from None
            if not isinstance(response, dict):
                raise LoopError("server")
            if not chat_budget.usage_from_response(response):  # none reported, or zero
                chat_budget.note_estimate(chat_budget.estimate_tokens(
                    json.dumps(payload, default=str), json.dumps(response, default=str)))
            return response


def run(target: Target, *, system: str, user: str, schemas: list, dispatch: Callable[[str, Any], dict],
        post: Post, budget_ok: Callable[[], bool], clock: Callable[[], float] = time.monotonic,
        max_steps: int = 6, call_timeout: int = 45, deadline_seconds: int = 120,
        first_step: str = "auto", deadline: float | None = None) -> LoopResult:
    """Run the loop on the calling thread. Returns a non-empty answer or raises LoopError."""
    adapter = _ADAPTER_CLASSES[target.adapter](target, system, user, schemas)
    session = _Session(target, adapter, post, clock, call_timeout, deadline_seconds, deadline)
    tool_calls: list = []
    evidence: list = []
    for step in range(1, max_steps + 1):
        if not budget_ok():
            return LoopResult(_BUDGET_TEXT, step - 1, tool_calls, evidence, "budget")
        last = step == max_steps
        choice = "none" if last else (first_step if step == 1 else "auto")
        response = session.send(choice, step == 1)
        try:
            turn = adapter.parse(response)
        except LoopError:
            raise
        except Exception:
            raise LoopError("server") from None
        if not turn.calls or last:
            text = turn.text.strip()
            if not text:
                raise LoopError("empty")
            return LoopResult(text, step, tool_calls, evidence, "step_cap" if last else "answer")
        outcomes = []
        for index, (call_id, name, arguments, valid) in enumerate(turn.calls):
            if index >= MAX_CALLS_PER_STEP:
                result = agent_tools.refusal("Too many lookups in one step.")
            elif not valid:
                result = agent_tools.refusal("The arguments were not valid JSON.")
            else:
                if clock() >= session.deadline:
                    raise LoopError("deadline")
                try:
                    result = dispatch(str(name or ""), arguments)
                except Exception:
                    result = agent_tools.refusal("The lookup failed.")
            tool_calls.append({"name": str(name or ""), "ok": bool(result.get("ok"))})
            evidence += agent_tools.evidence_rows(str(name or ""), result)
            outcomes.append((call_id, result))
        adapter.add_results(turn, outcomes)
    raise LoopError("empty")  # only reachable when max_steps is below 1


def connection_test(target: Target, *, post: Post) -> dict:
    """One forced round trip against a fictional boat_overview. No boat data is sent."""
    name = "boat_overview"
    description = "Example overview of the boat. It takes no arguments."
    parameters = {"type": "object", "properties": {}, "additionalProperties": False}
    if target.adapter == "anthropic":
        schemas = [{"name": name, "description": description, "input_schema": parameters}]
    else:
        schemas = [{"type": "function",
                    "function": {"name": name, "description": description, "parameters": parameters}}]
    called: list = []

    def fixed(tool: str, arguments: Any) -> dict:
        if tool != name:
            return agent_tools.refusal("That lookup does not exist.")
        called.append(tool)
        return {"ok": True, "summary": "Example data, fictional.", "data": {"name": "Example Boat"},
                "readings": [], "withheld": [], "untrusted": []}

    answered, code = False, ""
    try:
        run(target, system="This is a connection test. All data is fictional.",
            user="Call the boat_overview tool, then give the boat's name in one sentence.",
            schemas=schemas, dispatch=fixed, post=post, budget_ok=lambda: True, max_steps=2,
            call_timeout=30, deadline_seconds=60, first_step=name)
        answered = True
        if not called:
            code = "no_tool_call"
    except LoopError as exc:
        code = exc.code
    return {"ok": bool(called) and answered, "tools_worked": bool(called), "answered": answered, "code": code}


def _empty_catalog() -> dict:
    return {"schema_version": 1, "gateways": {}, "models": []}


def load_catalog(path: Path) -> dict:
    """The model list, or an empty one when the file is missing, oversized or invalid."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(CATALOG_MAX_BYTES + 1)
        if len(raw) > CATALOG_MAX_BYTES:
            return _empty_catalog()
        data = json.loads(raw.decode("utf-8"))
        valid = (data["schema_version"] == 1
                 and isinstance(data["gateways"], dict)
                 and all(isinstance(item, dict) for item in data["gateways"].values())
                 and isinstance(data["models"], list)
                 and all(isinstance(item, dict) and isinstance(item.get("gateway"), str)
                         and isinstance(item.get("id"), str) for item in data["models"]))
    except Exception:
        return _empty_catalog()
    return data if valid else _empty_catalog()


def catalog_entry(catalog: dict, gateway: str, model: str) -> dict | None:
    return next((item for item in catalog.get("models", [])
                 if item.get("gateway") == gateway and item.get("id") == model), None)
