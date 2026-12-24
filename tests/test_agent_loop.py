#!/usr/bin/env python3
"""Boat Chat tool loop and provider adapters. Keys, models and data are made up."""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "boat-chat"))
sys.path.insert(0, str(ROOT / "common"))
import agent_loop as al
import chat_budget

KEY = "test-key-not-real"
ADAPTERS = ("anthropic", "openai_chat", "openai_responses")


def target(adapter="openai_chat", **extra):
    values = dict(provider="example", adapter=adapter, base_url="https://example.invalid/v1",
                  api_key=KEY, model="example-model", max_tokens=500)
    values.update(extra)
    return al.Target(**values)


def reply(adapter, calls=(), text="", stop=None, usage=True, refusal=None):
    """One provider response. calls is [(id, name, arguments)]."""
    if adapter == "anthropic":
        content = [{"type": "thinking", "thinking": "", "signature": "sig"},
                   {"type": "redacted_thinking", "data": "opaque"}]
        if text:
            content.append({"type": "text", "text": text})
        content += [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in calls]
        out = {"content": content, "stop_reason": stop or ("tool_use" if calls else "end_turn")}
        if refusal:
            out = {"content": [], "stop_reason": "refusal"}
        if usage:
            out["usage"] = {"input_tokens": 10, "output_tokens": 5}
        return out
    args = lambda a: a if isinstance(a, str) else json.dumps(a)
    if adapter == "openai_responses":
        output = [{"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque", "summary": []}]
        if text or refusal:
            part = {"type": "refusal", "refusal": refusal} if refusal else {"type": "output_text", "text": text}
            output.append({"type": "message", "role": "assistant", "phase": "final_answer", "content": [part]})
        output += [{"type": "function_call", "call_id": i, "name": n, "arguments": args(a)} for i, n, a in calls]
        out = {"status": "completed", "output": output}
        if stop == "length":
            out.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    else:
        message = {"role": "assistant", "content": text or None,
                   "reasoning_details": [{"type": "reasoning.encrypted", "data": "opaque"}], "extra_field": 7}
        if refusal:
            message["refusal"] = refusal
        if calls:
            message["tool_calls"] = [{"id": i, "type": "function", "function": {"name": n, "arguments": args(a)}}
                                     for i, n, a in calls]
        out = {"choices": [{"message": message, "finish_reason": stop or ("tool_calls" if calls else "stop")}]}
    if usage:
        out["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    return out


class Script:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.posts = []

    def __call__(self, url, payload, headers, timeout, direct_local):
        self.posts.append({"url": url, "payload": json.loads(json.dumps(payload)), "headers": headers,
                           "timeout": timeout, "direct_local": direct_local})
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def http_error(status, body=""):
    return urllib.error.HTTPError("https://example.invalid", status, "x", {}, io.BytesIO(body.encode()))


SCHEMAS = {"anthropic": [{"name": "boat_overview", "description": "d", "input_schema": {"type": "object"}}]}
NESTED = [{"type": "function", "function": {"name": "boat_overview", "description": "d",
                                            "parameters": {"type": "object"}}}]


def ok_dispatch(name, arguments):
    return {"ok": name == "boat_overview", "summary": "Example.", "data": {}, "withheld": [], "untrusted": [],
            "readings": [{"label": "Depth", "value": 3, "unit": "m", "time": "t", "source": "s"}]}


def run(post, adapter="openai_chat", **extra):
    values = dict(system="SYS", user="USER", schemas=SCHEMAS.get(adapter, NESTED),
                  dispatch=ok_dispatch, post=post, budget_ok=lambda: True)
    t = extra.pop("target", None) or target(adapter)
    values.update(extra)
    return al.run(t, **values)


class AgentLoopTests(unittest.TestCase):
    def test_anthropic_round_trip_shapes(self):
        first = reply("anthropic", [("tu_1", "boat_overview", {})])
        post = Script(first, reply("anthropic", text="All good."))
        result = run(post, "anthropic")
        self.assertEqual(("All good.", 2, "answer"), (result.text, result.steps, result.stopped))
        sent = post.posts[0]
        self.assertEqual("https://example.invalid/v1/messages", sent["url"])
        self.assertEqual(KEY, sent["headers"]["x-api-key"])
        self.assertEqual("2023-06-01", sent["headers"]["anthropic-version"])
        self.assertEqual("SYS", sent["payload"]["system"])
        self.assertEqual({"type": "auto"}, sent["payload"]["tool_choice"])
        self.assertNotIn("temperature", sent["payload"])
        messages = post.posts[1]["payload"]["messages"]
        self.assertEqual({"role": "assistant", "content": first["content"]}, messages[1])
        self.assertEqual(["thinking", "redacted_thinking", "tool_use"], [b["type"] for b in messages[1]["content"]])
        block = messages[2]["content"][0]
        self.assertEqual(("user", "tool_result", "tu_1", False),
                         (messages[2]["role"], block["type"], block["tool_use_id"], block["is_error"]))
        self.assertEqual("Depth", result.evidence[0]["label"])
        self.assertEqual([{"name": "boat_overview", "ok": True}], result.tool_calls)

    def test_openai_chat_round_trip_shapes(self):
        first = reply("openai_chat", [("c1", "boat_overview", {})])
        post = Script(first, reply("openai_chat", text="All good."))
        self.assertEqual("All good.", run(post).text)
        sent = post.posts[0]
        self.assertEqual("https://example.invalid/v1/chat/completions", sent["url"])
        self.assertEqual("Bearer " + KEY, sent["headers"]["Authorization"])
        self.assertEqual(500, sent["payload"]["max_tokens"])
        self.assertNotIn("temperature", sent["payload"])
        self.assertEqual(NESTED, sent["payload"]["tools"])
        messages = post.posts[1]["payload"]["messages"]
        self.assertEqual(first["choices"][0]["message"], messages[2])
        self.assertIn("reasoning_details", messages[2])
        self.assertEqual(("tool", "c1"), (messages[3]["role"], messages[3]["tool_call_id"]))

    def test_openai_responses_round_trip_shapes(self):
        first = reply("openai_responses", [("c1", "boat_overview", {})])
        post = Script(first, reply("openai_responses", text="All good."))
        self.assertEqual("All good.", run(post, "openai_responses").text)
        payload = post.posts[0]["payload"]
        self.assertEqual("https://example.invalid/v1/responses", post.posts[0]["url"])
        self.assertEqual(("SYS", False, 500), (payload["instructions"], payload["store"], payload["max_output_tokens"]))
        self.assertEqual([{"type": "function", "name": "boat_overview", "description": "d",
                           "parameters": {"type": "object"}, "strict": False}], payload["tools"])
        self.assertNotIn("temperature", payload)
        items = post.posts[1]["payload"]["input"]
        self.assertEqual(first["output"], items[1:3])
        self.assertEqual(("function_call_output", "c1"), (items[3]["type"], items[3]["call_id"]))

    def test_temperature_and_token_param_come_from_the_target(self):
        post = Script(reply("openai_chat", text="ok"))
        run(post, target=target(send_temperature=True, token_param="max_completion_tokens"))
        self.assertEqual(0.2, post.posts[0]["payload"]["temperature"])
        self.assertEqual(500, post.posts[0]["payload"]["max_completion_tokens"])

    def test_first_step_forcing_for_both_adapters(self):
        wanted = {
            "anthropic": ({"type": "any"}, {"type": "tool", "name": "boat_overview"}, {"type": "auto"}),
            "openai_chat": ("required", {"type": "function", "function": {"name": "boat_overview"}}, "auto"),
            "openai_responses": ("required", {"type": "function", "name": "boat_overview"}, "auto"),
        }
        for adapter, (any_, named, auto) in wanted.items():
            for first, expected in (("any", any_), ("boat_overview", named)):
                post = Script(reply(adapter, [("c", "boat_overview", {})]), reply(adapter, text="ok"))
                run(post, adapter, first_step=first)
                self.assertEqual(expected, post.posts[0]["payload"]["tool_choice"], adapter)
                self.assertEqual(auto, post.posts[1]["payload"]["tool_choice"], adapter)

    def test_refused_forced_choice_falls_back_to_auto_once(self):
        body = 'tool_choice: type "tool" and "any" are not supported for this model.'
        for adapter in ADAPTERS:
            post = Script(http_error(400, body), reply(adapter, text="ok"))
            self.assertEqual("ok", run(post, adapter, first_step="boat_overview").text)
            self.assertIn(post.posts[1]["payload"]["tool_choice"], ("auto", {"type": "auto"}))
        post = Script(http_error(400, body), http_error(400, body), http_error(400, body))
        with self.assertRaises(al.LoopError) as caught:
            run(post, "anthropic", first_step="any")
        self.assertEqual("bad_request", caught.exception.code)
        self.assertLessEqual(len(post.posts), 3)

    def test_forced_choice_refused_with_another_status_falls_back(self):
        body = "No endpoints found that support the provided 'tool_choice' value."
        for status in (404, 422):
            post = Script(http_error(status, body), reply("openai_chat", text="ok"))
            self.assertEqual("ok", run(post, first_step="any").text)
            self.assertEqual("auto", post.posts[1]["payload"]["tool_choice"])

    def test_responses_commentary_is_not_part_of_the_answer(self):
        def message(phase, text):
            return {"type": "message", "role": "assistant", "phase": phase,
                    "content": [{"type": "output_text", "text": text}]}
        response = {"status": "completed", "output": [message("commentary", "Checking. "),
                                                      message("final_answer", "All good.")]}
        self.assertEqual("All good.", run(Script(response), "openai_responses").text)

    def test_model_and_max_tokens_are_required(self):
        with self.assertRaises(TypeError):
            al.Target("p", "openai_chat", "https://example.invalid/v1", KEY)

    def test_final_step_forbids_tools_and_step_cap_holds(self):
        for adapter in ADAPTERS:
            post = Script(reply(adapter, [("a", "boat_overview", {})]), reply(adapter, text="Done."))
            result = run(post, adapter, max_steps=2)
            self.assertEqual(("step_cap", 2, 2), (result.stopped, result.steps, len(post.posts)))
            last = post.posts[1]["payload"]
            self.assertIn(last["tool_choice"], ("none", {"type": "none"}))
            self.assertEqual(post.posts[0]["payload"]["tools"], last["tools"])
        seen = []
        post = Script(reply("openai_chat", [("a", "boat_overview", {})]), reply("openai_chat", [("b", "boat_overview", {})]))
        with self.assertRaises(al.LoopError) as caught:
            run(post, max_steps=2, dispatch=lambda n, a: seen.append(n) or ok_dispatch(n, a))
        self.assertEqual(("empty", 1, 2), (caught.exception.code, len(seen), len(post.posts)))

    def test_truncated_reply_never_dispatches(self):
        cases = [("anthropic", "max_tokens"), ("openai_chat", "length"), ("openai_responses", "length")]
        for adapter, stop in cases:
            seen = []
            post = Script(reply(adapter, [("a", "boat_overview", {})], stop=stop))
            with self.assertRaises(al.LoopError) as caught:
                run(post, adapter, dispatch=lambda n, a: seen.append(n))
            self.assertEqual(("truncated", []), (caught.exception.code, seen), adapter)

    def test_refusal_and_empty_replies_raise(self):
        for adapter in ADAPTERS:
            for item, code in ((reply(adapter, refusal="no"), "refused"), (reply(adapter), "empty")):
                with self.assertRaises(al.LoopError) as caught:
                    run(Script(item), adapter)
                self.assertEqual(code, caught.exception.code, adapter)
        for item, code in (({}, "server"), ({"error": {"message": "secret"}}, "server"), ([], "server")):
            with self.assertRaises(al.LoopError) as caught:
                run(Script(item))
            self.assertEqual(code, caught.exception.code)

    def test_deadline_and_per_call_timeout(self):
        now = [1000.0]

        def clock():
            return now[0]

        def dispatch(name, arguments):
            now[0] += 100
            return ok_dispatch(name, arguments)
        post = Script(reply("openai_chat", [("a", "boat_overview", {})]), reply("openai_chat", text="ok"))
        run(post, clock=clock, dispatch=dispatch)
        self.assertEqual([45, 20], [p["timeout"] for p in post.posts])
        post = Script(reply("openai_chat", [("a", "boat_overview", {})]))
        with self.assertRaises(al.LoopError) as caught:
            run(post, clock=clock, dispatch=dispatch, deadline_seconds=100)
        self.assertEqual("deadline", caught.exception.code)

    def test_budget_is_checked_before_every_step(self):
        post = Script()
        result = run(post, budget_ok=lambda: False)
        self.assertEqual(("budget", 0, []), (result.stopped, result.steps, post.posts))
        self.assertTrue(result.text)
        answers = iter([True, False])
        post = Script(reply("openai_chat", [("a", "boat_overview", {})]))
        result = run(post, budget_ok=lambda: next(answers))
        self.assertEqual(("budget", 1, 1), (result.stopped, result.steps, len(post.posts)))
        self.assertEqual("Depth", result.evidence[0]["label"])

    def test_step_without_usage_is_estimated(self):
        self.assertFalse(chat_budget.metering())
        self.assertEqual(0, chat_budget.in_flight())
        chat_budget.note_estimate(50)
        self.assertEqual(0, chat_budget.in_flight())
        chat_budget.begin_call()
        try:
            run(Script(reply("openai_chat", text="ok", usage=False)))
            self.assertTrue(chat_budget.metering())
            self.assertGreater(chat_budget.in_flight(), 0)
        finally:
            total = chat_budget.end_call()
        self.assertGreater(total, 0)
        self.assertFalse(chat_budget.metering())

    def test_parameter_retry_happens_once(self):
        cases = [
            (dict(send_temperature=True), "Unsupported parameter: 'temperature'", lambda p: "temperature" not in p),
            (dict(), "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.",
             lambda p: "max_tokens" not in p and p["max_completion_tokens"] == 500),
            (dict(token_param="max_completion_tokens"), "unknown field max_completion_tokens",
             lambda p: p["max_tokens"] == 500),
        ]
        for extra, body, check in cases:
            post = Script(http_error(400, body), reply("openai_chat", text="ok"))
            self.assertEqual("ok", run(post, target=target(**extra)).text)
            self.assertTrue(check(post.posts[1]["payload"]), body)
        post = Script(http_error(400, "temperature"), http_error(400, "max_tokens"))
        with self.assertRaises(al.LoopError) as caught:
            run(post, target=target(send_temperature=True))
        self.assertEqual(("bad_request", 2), (caught.exception.code, len(post.posts)))

    def test_parallel_and_unknown_tool_calls(self):
        calls = [("c%d" % i, "boat_overview" if i != 1 else "nope", {}) for i in range(6)]
        for adapter in ADAPTERS:
            seen = []
            post = Script(reply(adapter, calls), reply(adapter, text="ok"))
            result = run(post, adapter, dispatch=lambda n, a: seen.append(n) or ok_dispatch(n, a))
            self.assertEqual((4, 2, 6), (len(seen), result.steps, len(result.tool_calls)), adapter)
            payload = post.posts[1]["payload"]
            if adapter == "anthropic":
                outs = [b["content"] for b in payload["messages"][-1]["content"]]
                self.assertEqual(3, len(payload["messages"]))
            elif adapter == "openai_chat":
                outs = [m["content"] for m in payload["messages"] if m["role"] == "tool"]
            else:
                outs = [i["output"] for i in payload["input"] if i.get("type") == "function_call_output"]
            self.assertEqual(6, len(outs), adapter)
            self.assertFalse(json.loads(outs[1])["ok"])
            self.assertEqual("Too many lookups in one step.", json.loads(outs[5])["summary"])

    def test_malformed_argument_json(self):
        for adapter in ("openai_chat", "openai_responses"):
            seen = []
            post = Script(reply(adapter, [("c", "boat_overview", "{not json")]), reply(adapter, text="ok"))
            result = run(post, adapter, dispatch=lambda n, a: seen.append(n))
            self.assertEqual(("ok", [], False), (result.text, seen, result.tool_calls[0]["ok"]))

    def test_errors_carry_no_key_or_body(self):
        cases = [(http_error(401, "bad key " + KEY), "auth"), (http_error(403), "auth"), (http_error(404), "model"),
                 (http_error(429, KEY), "rate_limit"), (http_error(500, KEY), "server"), (http_error(408), "timeout"),
                 (http_error(400, "SECRETBODY"), "bad_request"), (http_error(400, "does not support tools"), "tools_unsupported"),
                 (http_error(404, "No endpoints found that support tool use"), "tools_unsupported"),
                 (urllib.error.URLError("refused " + KEY), "network"), (urllib.error.URLError(socket.timeout()), "timeout"),
                 (socket.timeout(), "timeout"), (ValueError(KEY), "server")]
        for error, code in cases:
            with self.assertRaises(al.LoopError) as caught:
                run(Script(error))
            exc = caught.exception
            self.assertEqual(code, exc.code, repr(error))
            self.assertIsNone(exc.__cause__)
            self.assertTrue(exc.__suppress_context__)
            for text in (str(exc), repr(exc)):
                self.assertNotIn(KEY, text)
                self.assertNotIn("SECRETBODY", text)
        self.assertNotIn(KEY, repr(target()))
        self.assertNotIn(KEY, str(target()))

    def test_loop_stays_on_the_calling_thread(self):
        threads = []

        def dispatch(name, arguments):
            threads.append(threading.get_ident())
            return ok_dispatch(name, arguments)
        post = Script(reply("openai_chat", [("a", "boat_overview", {}), ("b", "boat_overview", {})]),
                      reply("openai_chat", text="ok"))
        run(post, dispatch=dispatch)
        self.assertEqual({threading.get_ident()}, set(threads))

    def test_connection_test_codes(self):
        for adapter in ADAPTERS:
            post = Script(reply(adapter, [("c", "boat_overview", {})]), reply(adapter, text="Example Boat."))
            self.assertEqual({"ok": True, "tools_worked": True, "answered": True, "code": ""},
                             al.connection_test(target(adapter), post=post))
            self.assertEqual(30, post.posts[0]["timeout"])
            self.assertIn("boat_overview", json.dumps(post.posts[0]["payload"]))
            self.assertIn("Example data, fictional.", json.dumps(post.posts[1]["payload"]))
        for error, code in ((http_error(401), "auth"), (http_error(404), "model"),
                            (http_error(400, "model does not support tools"), "tools_unsupported")):
            result = al.connection_test(target(), post=Script(error))
            self.assertEqual((False, False, False, code),
                             (result["ok"], result["tools_worked"], result["answered"], result["code"]))
        post = Script(http_error(400, "tool_choice is not supported"), reply("openai_chat", text="Hello."))
        result = al.connection_test(target(), post=post)
        self.assertEqual((False, False, True, "no_tool_call"),
                         (result["ok"], result["tools_worked"], result["answered"], result["code"]))
        post = Script(reply("openai_chat", [("c", "boat_overview", {})]), http_error(500))
        result = al.connection_test(target(), post=post)
        self.assertEqual((False, True, False, "server"),
                         (result["ok"], result["tools_worked"], result["answered"], result["code"]))

    def test_module_opens_no_sockets(self):
        source = (ROOT / "boat-chat" / "agent_loop.py").read_text()
        for word in ("urlopen", "build_opener", "http.client", "import socket\nsocket."):
            self.assertNotIn(word, source)

    def test_fixed_base_urls(self):
        self.assertEqual({"anthropic", "openai", "xai", "openrouter", "vercel"}, set(al.FIXED_BASE_URLS))
        self.assertTrue(all(u.startswith("https://") for u in al.FIXED_BASE_URLS.values()))


class AgentLoopHttpTests(unittest.TestCase):
    """The same adapters through app.http_post_json against a loopback fake."""

    def serve(self, replies):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                status, body, headers = replies.pop(0)
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d/v1" % server.server_address[1], seen

    def post(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BOAT_CHAT_STATE_DIR": tmp}):
            import app
        return lambda url, payload, headers, timeout, direct: app.http_post_json(
            url, payload, headers=headers, timeout=timeout, direct_local=direct, refuse_redirects=True)

    def test_adapters_over_http(self):
        post = self.post()
        for adapter in ADAPTERS:
            base, seen = self.serve([(200, reply(adapter, [("c", "boat_overview", {})]), {}),
                                     (200, reply(adapter, text="ok"), {})])
            chat_budget.begin_call()
            try:
                result = run(post, adapter, target=target(adapter, base_url=base, direct_local=True))
            finally:
                total = chat_budget.end_call()
            self.assertEqual(("ok", 30), (result.text, total), adapter)
            self.assertEqual(2, len(seen))

    def test_http_error_body_is_read_for_retry(self):
        base, seen = self.serve([(400, b'{"error":"temperature"}', {}), (200, reply("openai_chat", text="ok"), {})])
        result = run(self.post(), target=target(base_url=base, direct_local=True, send_temperature=True))
        self.assertEqual(("ok", 2), (result.text, len(seen)))

    def test_redirect_is_refused(self):
        base, seen = self.serve([(302, {}, {"Location": "http://127.0.0.1:9/elsewhere"})])
        with self.assertRaises(al.LoopError) as caught:
            run(self.post(), target=target(base_url=base, direct_local=True))
        self.assertEqual(("network", 1), (caught.exception.code, len(seen)))


class AgentLoopCatalogTests(unittest.TestCase):
    def test_load_catalog_fails_closed(self):
        empty = {"schema_version": 1, "gateways": {}, "models": []}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            self.assertEqual(empty, al.load_catalog(path))
            for bad in ("{", "[]", '{"schema_version": 2}', '{"schema_version":1,"gateways":{},"models":[1]}',
                        json.dumps(empty) + " " * (256 * 1024)):
                path.write_text(bad)
                self.assertEqual(empty, al.load_catalog(path), bad[:40])
            self.assertIsNone(al.catalog_entry(empty, "openai", "x"))


if __name__ == "__main__":
    unittest.main()
