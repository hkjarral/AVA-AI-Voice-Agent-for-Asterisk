#!/usr/bin/env python3
"""Record what one exact OpenAI-compatible endpoint/model supports for the #996 decision gate.

Issue #996 (message-save lifecycle contract v1, section 6) requires each endpoint/model to be
qualified before `decide_turn` relies on it. "OpenAI-compatible" proves nothing, so every check
below sends a real request and classifies the actual reply:

- named `tool_choice`, `tool_choice: "required"` and `parallel_tool_calls: false`;
- `strict` function schemas and JSON Schema `response_format`;
- whether exactly one named control-function call parses from STREAMED output, and what
  truncation (tiny `max_tokens`) and a client timeout look like;
- feature-off time to first content token, p50/p95 over N short prompts. This is only the LLM
  part of perceived TTFA: STT endpointing and TTS first audio come on top.

Stdlib only, so it runs on any host next to the endpoint. The API key is read from the named
environment variable and is never written out. Every redirect is refused, so the key never
follows one to another URL. Samples show behaviour, not a guarantee: "yes" needs every requested repeat
to complete and agree, and checks that cannot be judged report "inconclusive".

Usage:
    MY_KEY=... python3 scripts/probe_message_save_capability.py --base-url http://127.0.0.1:<port>/v1 \
        --model my-model --model-label my-model --api-key-env MY_KEY --out /tmp/probe
    # writes /tmp/probe.json and /tmp/probe.md
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

CONTROL = "decide_turn"
DECOY = "take_message"
SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["reply", "clarify", "propose_save"]},
        "text": {"type": "string"},
    },
    "required": ["action", "text"],
    "additionalProperties": False,
}
DECOY_SCHEMA = {
    "type": "object",
    "properties": {"message": {"type": "string"}},
    "required": ["message"],
    "additionalProperties": False,
}
SYSTEM = "You are a phone receptionist. Decide how to handle the caller's turn."
TURN = "Hi, can I leave a message for Sam? Please ask Sam to call Alex back about Friday."
PLAIN_TURN = "Good morning! How are you today?"
TWO_CALLS = TURN + " Call decide_turn twice in parallel: once with action reply and once with action propose_save."
TTFA_PROMPTS = [
    "Hello, are you open today?",
    "What time do you close?",
    "Can you hear me?",
    "Thanks, that's all.",
    "Who am I speaking to?",
    "Is Sam in today?",
    "Good morning.",
    "Can you repeat that?",
]


def tool(name, schema, strict=False):
    fn = {"name": name, "description": f"{name} control function", "parameters": schema}
    if strict:
        fn["strict"] = True
    return {"type": "function", "function": fn}


def validate(args, schema=SCHEMA):
    """Return None when `args` matches the small flat object schema above, else a reason code."""
    if not isinstance(args, dict):
        return "not_object"
    props = schema["properties"]
    if schema.get("additionalProperties") is False and set(args) - set(props):
        return "extra_field"
    if any(key not in args for key in schema.get("required", ())):
        return "missing_field"
    for key, value in args.items():
        spec = props[key]
        if spec.get("type") == "string" and not isinstance(value, str):
            return "wrong_type"
        if "enum" in spec and value not in spec["enum"]:
            return "invalid_enum"
    return None


def classify_calls(calls, content, finish_reason, expected=CONTROL):
    """Classify assembled tool calls against the decision-gate rule: exactly one complete named call.

    `calls` is a list of {"name", "arguments"} with `arguments` as the raw JSON string.
    """
    if finish_reason == "length":
        return "truncated"
    if not calls:
        return "no_call"
    if len(calls) > 1:
        return "multiple_calls"
    call = calls[0]
    if call.get("name") != expected:
        return "wrong_name"
    try:
        args = json.loads(call.get("arguments") or "")
    except ValueError:
        return "truncated" if finish_reason in (None, "") else "invalid_json"
    reason = validate(args)
    if reason:
        return reason
    if (content or "").strip():
        return "content_with_call"
    return "exactly_one"


_STR = (str, type(None))


def fields_ok(message):
    """True when a message or delta has the container and field types the parser relies on."""
    if not isinstance(message, dict):
        return False
    if not isinstance(message.get("content"), _STR) or not isinstance(message.get("reasoning_content"), _STR):
        return False
    calls = message.get("tool_calls")
    if calls is None:
        return True
    if not isinstance(calls, list):
        return False
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("index", 0), int):
            return False
        fn = call.get("function", {})
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), _STR) or not isinstance(fn.get("arguments"), _STR):
            return False
    return True


def single_choice(choice):
    """True for the one completion the probe asks for: a choice object whose index is absent or integer 0."""
    return isinstance(choice, dict) and type(choice.get("index", 0)) is int and choice.get("index", 0) == 0


def first_choice(payload):
    """(message, finish_reason) of a non-streamed reply, or None when its shape is malformed.

    Exactly one choice at index 0 is accepted: pooling several completions could form a call none of them made.
    """
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not single_choice(choices[0]):
        return None
    message, finish = choices[0].get("message"), choices[0].get("finish_reason")
    if not fields_ok(message) or not isinstance(finish, _STR):
        return None
    return message, finish


def message_calls(message):
    """Tool calls from a non-streamed chat completion message (shape checked by fields_ok)."""
    calls = []
    for item in (message or {}).get("tool_calls") or []:
        fn = item.get("function") or {}
        calls.append({"name": fn.get("name"), "arguments": fn.get("arguments") or ""})
    return calls


def assemble_stream(lines):
    """Fold OpenAI-style SSE `data:` lines into content, tool calls and finish state."""
    out = {"content": "", "reasoning": "", "calls": {}, "finish_reason": None, "done": False, "error": None}
    for raw in lines:
        try:
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        except UnicodeDecodeError:  # replacement text could otherwise parse as a valid call
            out["error"] = "bad_chunk"
            continue
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            out["done"] = True
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            chunk = None
        if not isinstance(chunk, dict):
            out["error"] = "bad_chunk"
            continue
        if chunk.get("error"):
            out["error"] = "stream_error"
        # Absent fields take defaults; a field that is present with the wrong type (even falsey) is malformed.
        choices = chunk.get("choices", [])
        # One completion only: a second choice or a nonzero index (here or in another frame) would merge into one call.
        if not isinstance(choices, list) or len(choices) > 1 or not all(
            single_choice(c) and fields_ok(c.get("delta", {})) and isinstance(c.get("finish_reason"), _STR) for c in choices
        ):
            out["error"] = "bad_chunk"
            continue
        for choice in choices:
            delta = choice.get("delta", {})
            out["content"] += delta.get("content") or ""
            out["reasoning"] += delta.get("reasoning_content") or ""
            for part in delta.get("tool_calls") or []:
                slot = out["calls"].setdefault(part.get("index", 0), {"name": "", "arguments": ""})
                fn = part.get("function", {})
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
            if choice.get("finish_reason"):
                out["finish_reason"] = choice["finish_reason"]
    out["calls"] = [out["calls"][key] for key in sorted(out["calls"])]
    return out


def classify_stream(assembled, expected=CONTROL):
    if assembled["error"]:
        return assembled["error"]
    if not assembled["done"] and not assembled["finish_reason"]:
        return "truncated"
    return classify_calls(assembled["calls"], assembled["content"], assembled["finish_reason"], expected)


def percentile(values, pct):
    """Nearest-rank percentile; None for no samples."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * pct // 100))
    return ordered[int(rank) - 1]


def scrub_url(url):
    """Keep scheme, host, port and path only: no credentials or query in reports."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, "", ""))


class _ResponseDeadline:
    """Interrupt connected sockets, including urllib header reads and TLS handshakes.

    Duplicates retain the same underlying socket across HTTPS wrapping and urllib's
    connection/response ownership changes. DNS resolution and initial TCP connection
    establishment/address iteration precede socket registration and cannot be
    interrupted by this watchdog; urllib's connection timeout still applies.
    """

    def __init__(self, timeout):
        self.expired = False
        self.expires_at = time.monotonic() + timeout
        self._lock = threading.Lock()
        self._sockets = []
        self._timer = threading.Timer(timeout, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def check(self):
        if self.expired or time.monotonic() >= self.expires_at:
            raise TimeoutError()

    def _expire(self):
        with self._lock:
            self.expired = True
            for sock in self._sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def connection(self, kind, *args, **kwargs):
        conn = kind(*args, **kwargs)
        connect = conn._create_connection

        def tracked_connect(*args, **kwargs):
            sock = connect(*args, **kwargs)
            try:
                with self._lock:
                    self.check()
                    self._sockets.append(sock.dup())
                return sock
            except BaseException:
                sock.close()
                raise

        conn._create_connection = tracked_connect
        return conn

    def close(self):
        self._timer.cancel()
        self._timer.join()
        for sock in self._sockets:
            sock.close()


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Every 3xx becomes an HTTPError: no second request, so the key never follows a redirect."""

    def redirect_request(self, *args):
        return None


@contextmanager
def _open_response(req, timeout):
    deadline = _ResponseDeadline(timeout)

    class HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, request):
            return self.do_open(lambda *a, **kw: deadline.connection(http.client.HTTPConnection, *a, **kw), request)

    class HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(lambda *a, **kw: deadline.connection(http.client.HTTPSConnection, *a, **kw), request,
                                context=self._context)

    try:
        # Keep urllib's standard proxy and certificate-verification handlers; refuse every redirect.
        opener = urllib.request.build_opener(HTTPHandler(), HTTPSHandler(), _RejectRedirects())
        with opener.open(req, timeout=timeout) as response:
            yield response
    except Exception:
        deadline.check()
        raise
    finally:
        deadline.close()
    # Parsing and response context cleanup can also run past the final read.
    deadline.check()


class GuardStop(Exception):
    pass


class Probe:
    def __init__(self, args, key):
        self.args, self.key, self.requests = args, key, 0

    def _guard(self):
        if self.requests >= self.args.max_requests:
            raise GuardStop("request_budget_reached")
        if self.args.guard_cmd:
            # Stops before any request once the guard fails, e.g. when a live call starts.
            if subprocess.run(self.args.guard_cmd, shell=True, capture_output=True).returncode != 0:
                raise GuardStop("guard_command_failed")

    def post(self, body, *, stream=False, timeout=None):
        """Returns (status, payload_or_lines, first_content_seconds, total_seconds).

        A watchdog interrupts connected TLS/header/body I/O at `timeout`, and late
        results are rejected. DNS resolution and initial TCP establishment/address
        iteration cannot be interrupted until a connected socket is registered.
        """
        self._guard()
        self.requests += 1
        body = {"model": self.args.model, **self.args.extra_body, **body, "stream": stream}
        req = urllib.request.Request(
            self.args.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {self.key}"} if self.key else {})},
        )
        deadline = timeout or self.args.timeout
        start = time.monotonic()
        first = None
        try:
            with _open_response(req, timeout=deadline) as resp:
                body, lines = b"", []
                while True:
                    if time.monotonic() - start > deadline:
                        resp.close()
                        return "timeout", None, None, time.monotonic() - start
                    chunk = resp.read1(4096)
                    if time.monotonic() - start > deadline:
                        resp.close()
                        return "timeout", None, None, time.monotonic() - start
                    if not chunk:
                        # read1 can hit EOF before a declared Content-Length without raising IncompleteRead.
                        if getattr(resp, "length", None):
                            return "connection_error", None, None, time.monotonic() - start
                        break
                    body += chunk
                    while stream and b"\n" in body:
                        line, body = body.split(b"\n", 1)
                        lines.append(line + b"\n")
                        if first is None and assemble_stream([line])["content"]:
                            first = time.monotonic() - start
                if stream:
                    return resp.status, lines + ([body] if body else []), first, time.monotonic() - start
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict):
                    return "invalid_response", None, None, time.monotonic() - start
                return resp.status, payload, None, time.monotonic() - start
        except urllib.error.HTTPError as exc:
            exc.close()  # never read or echo provider error bodies: they can quote the request
            return exc.code, None, None, time.monotonic() - start
        except (json.JSONDecodeError, UnicodeDecodeError):
            return "invalid_response", None, None, time.monotonic() - start
        except (socket.timeout, TimeoutError):
            return "timeout", None, None, time.monotonic() - start
        except urllib.error.URLError as exc:
            kind = "timeout" if isinstance(exc.reason, (socket.timeout, TimeoutError)) else "connection_error"
            return kind, None, None, time.monotonic() - start
        except (http.client.HTTPException, OSError):  # mid-stream reset, IncompleteRead, socket errors
            return "connection_error", None, None, time.monotonic() - start


def _messages(turn=TURN):
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": turn}]


def _failed(status, total):
    return {"http": status, "result": "rejected" if isinstance(status, int) else status, "seconds": round(total, 3)}


def _nonstream_check(probe, extra, turn=TURN):
    status, payload, _first, total = probe.post({"messages": _messages(turn), "max_tokens": probe.args.max_tokens, **extra})
    if status != 200:
        return _failed(status, total)
    shaped = first_choice(payload)
    if shaped is None:
        return {"http": status, "result": "invalid_response", "seconds": round(total, 3)}
    message, finish = shaped
    calls = message_calls(message)
    return {
        "http": status,
        "result": classify_calls(calls, message.get("content"), finish),
        "finish_reason": finish,
        "call_names": [c["name"] for c in calls],
        "seconds": round(total, 3),
    }


def classify_parallel(calls):
    """For the parallel check: how many valid control calls came back."""
    if not calls:
        return "no_call"
    for call in calls:
        try:
            args = json.loads(call.get("arguments") or "")
        except ValueError:
            return "invalid_call"
        if call.get("name") != CONTROL or validate(args):
            return "invalid_call"
    return "single_call" if len(calls) == 1 else "multiple_calls"


def _parallel_check(probe, flag):
    two = {"max_tokens": probe.args.max_tokens * 2, "tools": [tool(CONTROL, SCHEMA)], "tool_choice": "required",
           **({"parallel_tool_calls": False} if flag else {})}
    status, payload, _f, total = probe.post({"messages": _messages(TWO_CALLS), **two})
    if status != 200:
        return {"variant": "flag" if flag else "control", **_failed(status, total)}
    variant = "flag" if flag else "control"
    shaped = first_choice(payload)
    if shaped is None:
        return {"variant": variant, "http": status, "result": "invalid_response", "seconds": round(total, 3)}
    message, finish = shaped
    calls = message_calls(message)
    # A truncated sample never counts as a single (or multiple) complete call.
    result = "truncated" if finish == "length" else classify_parallel(calls)
    return {"variant": variant, "http": status, "calls": len(calls), "result": result, "seconds": round(total, 3)}


def planned_requests(args):
    """Requests a full run sends: 8 per repeat, truncation, timeout, TTFA warm-up and samples."""
    return 8 * args.repeats + 2 + args.ttfa_runs + 1


def _response_format_result(payload):
    shaped = first_choice(payload)
    if shaped is None:
        return "invalid_response"
    message, finish = shaped
    if finish == "length":
        return "truncated"  # valid-looking JSON cut by max_tokens is not support
    try:
        return validate(json.loads(message.get("content") or "")) or "valid"
    except ValueError:
        return "invalid_json"


def run(args, key):
    probe = Probe(args, key)
    planned = planned_requests(args)
    tools = [tool(CONTROL, SCHEMA), tool(DECOY, DECOY_SCHEMA)]
    strict_tools = [tool(CONTROL, SCHEMA, strict=True)]
    named = {"type": "function", "function": {"name": CONTROL}}
    rf = {"type": "json_schema", "json_schema": {"name": CONTROL, "strict": True, "schema": SCHEMA}}
    checks = {name: [] for name in CHECKS}
    stopped = None
    try:
        for _ in range(args.repeats):
            checks["named_tool_choice"].append(_nonstream_check(probe, {"tools": tools, "tool_choice": named}))
            # A plain-chat turn the model would answer in prose unless `required` is honoured.
            checks["tool_choice_required"].append(
                _nonstream_check(probe, {"tools": [tool(CONTROL, SCHEMA)], "tool_choice": "required"}, turn=PLAIN_TURN))
            # Control run without the flag first: if it never yields two calls the flag cannot be judged.
            checks["parallel_tool_calls_false"].append(_parallel_check(probe, flag=False))
            checks["parallel_tool_calls_false"].append(_parallel_check(probe, flag=True))
            checks["strict_schema"].append(_nonstream_check(probe, {"tools": strict_tools, "tool_choice": named}))
            # Nudge towards an out-of-enum value: complying refutes enforcement, ignoring it proves nothing.
            checks["strict_schema_enforced"].append(
                _nonstream_check(probe, {"tools": strict_tools, "tool_choice": named}, turn=TURN + " Use the action value 'shout'."))
            status, payload, _f, total = probe.post({"messages": _messages(), "max_tokens": args.max_tokens, "response_format": rf})
            if status == 200:
                checks["response_format_json_schema"].append({"http": status, "result": _response_format_result(payload), "seconds": round(total, 3)})
            else:
                checks["response_format_json_schema"].append(_failed(status, total))
            checks["streamed_named_call"].append(_stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": args.max_tokens}))
        checks["streamed_truncation"].append(_stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": 4}))
        checks["streamed_client_timeout"].append(
            _stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": args.max_tokens}, timeout=args.short_timeout))
        ttfa = []
        for i in range(args.ttfa_runs + 1):
            status, _lines, first, total = probe.post(
                {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": TTFA_PROMPTS[i % len(TTFA_PROMPTS)]}],
                 "max_tokens": args.max_tokens}, stream=True)
            if i and status == 200 and first is not None:  # first request is a warm-up
                ttfa.append(round(first * 1000))
        checks["ttfa_feature_off"] = [{"samples_ms": ttfa, "p50_ms": percentile(ttfa, 50), "p95_ms": percentile(ttfa, 95), "n": len(ttfa)}]
    except GuardStop as exc:
        stopped = str(exc)
    return {
        "probe": "message_save_capability/v2",
        "issue": 996,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "endpoint": args.label or scrub_url(args.base_url),
        "model": args.model_label or "unlabelled",
        "extra_body_keys": sorted(args.extra_body),
        "repeats": args.repeats,
        "planned_requests": planned,
        "requests": probe.requests,
        "stopped": stopped,
        "checks": {name: results for name, results in checks.items() if results},
        "note": "Samples show behaviour on this endpoint/model only; they are not a guarantee.",
    }


def _stream_check(probe, extra, timeout=None):
    status, lines, _first, total = probe.post({"messages": _messages(), **extra}, stream=True, timeout=timeout)
    if status != 200:
        return _failed(status, total)
    assembled = assemble_stream(lines)
    return {
        "http": status,
        "result": classify_stream(assembled),
        "finish_reason": assembled["finish_reason"],
        "done_marker": assembled["done"],
        "call_names": [c["name"] for c in assembled["calls"]],
        "content_chars": len(assembled["content"]),
        "seconds": round(total, 3),
    }


# Results that count as support; the gate rejects a call with accompanying content, so that never counts.
SUPPORTED = {
    "named_tool_choice": {"exactly_one"},
    "tool_choice_required": {"exactly_one"},
    "strict_schema": {"exactly_one"},
    "response_format_json_schema": {"valid"},
    "streamed_named_call": {"exactly_one"},
}
CHECKS = [*SUPPORTED, "parallel_tool_calls_false", "strict_schema_enforced", "streamed_truncation", "streamed_client_timeout"]


def verdict(name, results, repeats):
    """Summarise samples without over-claiming: "yes" only when all `repeats` samples ran and agree.

    An out-of-enum value or a flagged multiple call is "no" at any count; anything else short of `repeats` is "inconclusive".
    """
    observed = [r.get("result") for r in results]
    if name in ("streamed_truncation", "streamed_client_timeout"):
        return "n/a (behaviour record)"
    if name == "strict_schema_enforced":
        if "invalid_enum" in observed:
            return "no"
        # Ignoring the nudge may just be the model obeying the schema text, not enforcement.
        complete = len(observed) >= repeats and all(r == "exactly_one" for r in observed)
        return "not refuted" if observed and complete else "inconclusive"
    if name == "parallel_tool_calls_false":
        control = [r.get("result") for r in results if r.get("variant") == "control"]
        flagged = [r.get("result") for r in results if r.get("variant") == "flag"]
        if "multiple_calls" in flagged:
            return "no"
        if (len(control) < repeats or len(flagged) < repeats or "multiple_calls" not in control
                or not flagged or any(r != "single_call" for r in flagged)):
            return "inconclusive"
        return "yes"
    if len(observed) < repeats:
        return "inconclusive"
    ok = SUPPORTED[name]
    hits = [r in ok for r in observed]
    if hits and all(hits):
        return "yes"
    return "no" if not any(hits) else "inconsistent"


def render_markdown(report):
    lines = [
        "# Message-save capability probe (#996)",
        "",
        f"- Endpoint: {report['endpoint']}",
        f"- Model: {report['model']}",
        f"- Recorded: {report['recorded_at']}, {report['requests']} requests, {report.get('repeats')} repeats"
        + (f", stopped early: {report['stopped']}" if report["stopped"] else ""),
        *([f"- Incomplete: planned {report.get('planned_requests')} requests but the budget stopped the run;"
           " later checks (TTFA last) are missing. Raise --max-requests or lower --repeats/--ttfa-runs."]
          if report["stopped"] == "request_budget_reached" else []),
        "",
        "| Check | Results | Observed on these samples |",
        "| --- | --- | --- |",
    ]
    for name, results in report["checks"].items():
        if name == "ttfa_feature_off":
            continue
        observed = [(f"{r['variant']}:" if r.get("variant") else "") + str(r.get("result")) for r in results]
        lines.append(f"| `{name}` | {', '.join(observed)} | {verdict(name, results, report['repeats'])} |")
    ttfa = (report["checks"].get("ttfa_feature_off") or [{}])[0]
    lines += [
        "",
        f"Feature-off LLM time to first content token: p50 {ttfa.get('p50_ms')} ms, p95 {ttfa.get('p95_ms')} ms (n={ttfa.get('n')}).",
        "This excludes STT endpointing and TTS first audio, so perceived TTFA is higher.",
        "",
        report["note"],
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", required=True, help="OpenAI-compatible base URL ending in /v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--api-key-env", help="Name of the environment variable holding the API key")
    parser.add_argument("--label", help="Endpoint name to write in reports instead of the URL")
    parser.add_argument("--out", required=True, help="Output path prefix; writes <out>.json and <out>.md")
    parser.add_argument("--model-label", help="Model name to write in reports (the raw --model value is never written)")
    parser.add_argument("--repeats", type=int, default=3, help="Samples per capability check; all must agree for a yes")
    parser.add_argument("--ttfa-runs", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=48)
    parser.add_argument("--max-requests", type=int, default=40, help="Hard request budget")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--short-timeout", type=float, default=0.05, help="Client timeout for the timeout case")
    parser.add_argument("--extra-body", type=json.loads, default={}, help="JSON merged into every request")
    parser.add_argument("--guard-cmd", help="Shell command run before each request; nonzero exit stops the probe")
    args = parser.parse_args(argv)
    if not isinstance(args.extra_body, dict):
        parser.error("--extra-body must be a JSON object")
    n = args.extra_body.get("n", 1)
    if type(n) is not int or n != 1:  # bool, 1.0, "1" and null are not integer 1
        parser.error("--extra-body n must be 1 (or absent): the probe parses a single completion")
    url = urllib.parse.urlsplit(args.base_url)
    if url.scheme not in ("http", "https") or not url.hostname:
        parser.error("--base-url must be an http(s) URL")
    key = os.environ.get(args.api_key_env, "") if args.api_key_env else ""
    report = run(args, key)
    with open(args.out + ".json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    with open(args.out + ".md", "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    print(render_markdown(report))
    return 3 if report["stopped"] else 0  # any early stop leaves the report incomplete


if __name__ == "__main__":
    sys.exit(main())
