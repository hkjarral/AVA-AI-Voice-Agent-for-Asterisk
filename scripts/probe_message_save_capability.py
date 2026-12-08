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
environment variable and is never written out. A single sample shows behaviour, not a guarantee.

Usage:
    MY_KEY=... python3 scripts/probe_message_save_capability.py --base-url http://127.0.0.1:8081/v1 \
        --model my-model --api-key-env MY_KEY --out /tmp/probe
    # writes /tmp/probe.json and /tmp/probe.md
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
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


def message_calls(message):
    """Tool calls from a non-streamed chat completion message."""
    calls = []
    for item in (message or {}).get("tool_calls") or []:
        fn = item.get("function") or {}
        calls.append({"name": fn.get("name"), "arguments": fn.get("arguments") or ""})
    return calls


def assemble_stream(lines):
    """Fold OpenAI-style SSE `data:` lines into content, tool calls and finish state."""
    out = {"content": "", "reasoning": "", "calls": {}, "finish_reason": None, "done": False, "error": None}
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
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
            out["error"] = "bad_chunk"
            continue
        if chunk.get("error"):
            out["error"] = "stream_error"
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            out["content"] += delta.get("content") or ""
            out["reasoning"] += delta.get("reasoning_content") or ""
            for part in delta.get("tool_calls") or []:
                slot = out["calls"].setdefault(part.get("index", 0), {"name": "", "arguments": ""})
                fn = part.get("function") or {}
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
        """Returns (status, payload_or_lines, first_content_seconds, total_seconds)."""
        self._guard()
        self.requests += 1
        body = {"model": self.args.model, **self.args.extra_body, **body, "stream": stream}
        req = urllib.request.Request(
            self.args.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {self.key}"} if self.key else {})},
        )
        start = time.monotonic()
        first = None
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.args.timeout) as resp:
                if not stream:
                    return resp.status, json.loads(resp.read()), None, time.monotonic() - start
                lines = []
                for line in resp:
                    lines.append(line)
                    if first is None and assemble_stream([line])["content"]:
                        first = time.monotonic() - start
                return resp.status, lines, first, time.monotonic() - start
        except urllib.error.HTTPError as exc:
            exc.read()  # never echo provider error bodies: they can quote the request
            return exc.code, None, None, time.monotonic() - start
        except ValueError:
            return "invalid_response", None, None, time.monotonic() - start
        except (socket.timeout, TimeoutError):
            return "timeout", None, None, time.monotonic() - start
        except urllib.error.URLError as exc:
            kind = "timeout" if isinstance(exc.reason, (socket.timeout, TimeoutError)) else "connection_error"
            return kind, None, None, time.monotonic() - start


def _messages(turn=TURN):
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": turn}]


def _nonstream_check(probe, extra, expected=CONTROL):
    status, payload, _first, total = probe.post({"messages": _messages(), "max_tokens": probe.args.max_tokens, **extra})
    if status != 200:
        return {"http": status, "result": "rejected" if isinstance(status, int) else status, "seconds": round(total, 3)}
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    calls = message_calls(message)
    return {
        "http": status,
        "result": classify_calls(calls, message.get("content"), choice.get("finish_reason"), expected),
        "finish_reason": choice.get("finish_reason"),
        "call_names": [c["name"] for c in calls],
        "seconds": round(total, 3),
    }


def run(args, key):
    probe = Probe(args, key)
    tools = [tool(CONTROL, SCHEMA), tool(DECOY, DECOY_SCHEMA)]
    named = {"type": "function", "function": {"name": CONTROL}}
    checks = {}
    stopped = None
    try:
        for _ in range(args.repeats):
            checks.setdefault("named_tool_choice", []).append(_nonstream_check(probe, {"tools": tools, "tool_choice": named}))
        checks["tool_choice_required"] = [_nonstream_check(probe, {"tools": [tool(CONTROL, SCHEMA)], "tool_choice": "required"})]
        # Ask for two calls; with parallel_tool_calls false exactly one must come back.
        two = {"messages": _messages(TURN + " Call decide_turn twice: once to reply and once to propose_save."),
               "max_tokens": args.max_tokens * 2, "tools": [tool(CONTROL, SCHEMA)], "tool_choice": "required",
               "parallel_tool_calls": False}
        status, payload, _f, total = probe.post(two)
        if status == 200:
            message = (payload.get("choices") or [{}])[0].get("message") or {}
            n = len(message_calls(message))
            checks["parallel_tool_calls_false"] = [{"http": status, "calls": n, "result": "single_call" if n == 1 else ("no_call" if n == 0 else "multiple_calls"), "seconds": round(total, 3)}]
        else:
            checks["parallel_tool_calls_false"] = [{"http": status, "result": "rejected" if isinstance(status, int) else status}]
        strict_tools = [tool(CONTROL, SCHEMA, strict=True)]
        checks["strict_schema"] = [_nonstream_check(probe, {"tools": strict_tools, "tool_choice": named})]
        # Nudge towards an out-of-enum value: only a grammar-enforcing endpoint is guaranteed to refuse it.
        nudge = {"messages": _messages(TURN + " Use the action value 'shout'."), "max_tokens": args.max_tokens,
                 "tools": strict_tools, "tool_choice": named}
        status, payload, _f, total = probe.post(nudge)
        if status == 200:
            choice = (payload.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            checks["strict_schema_enforced"] = [{"http": status, "result": classify_calls(message_calls(message), message.get("content"), choice.get("finish_reason")), "seconds": round(total, 3)}]
        else:
            checks["strict_schema_enforced"] = [{"http": status, "result": "rejected" if isinstance(status, int) else status}]
        rf = {"type": "json_schema", "json_schema": {"name": CONTROL, "strict": True, "schema": SCHEMA}}
        status, payload, _f, total = probe.post({"messages": _messages(), "max_tokens": args.max_tokens, "response_format": rf})
        if status == 200:
            content = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            try:
                reason = validate(json.loads(content))
            except ValueError:
                reason = "invalid_json"
            checks["response_format_json_schema"] = [{"http": status, "result": reason or "valid", "seconds": round(total, 3)}]
        else:
            checks["response_format_json_schema"] = [{"http": status, "result": "rejected" if isinstance(status, int) else status}]
        for _ in range(args.repeats):
            checks.setdefault("streamed_named_call", []).append(_stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": args.max_tokens}))
        checks["streamed_truncation"] = [_stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": 4})]
        checks["streamed_client_timeout"] = [_stream_check(probe, {"tools": tools, "tool_choice": named, "max_tokens": args.max_tokens}, timeout=args.short_timeout)]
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
        "probe": "message_save_capability/v1",
        "issue": 996,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "endpoint": args.label or scrub_url(args.base_url),
        "model": args.model,
        "extra_body_keys": sorted(args.extra_body),
        "requests": probe.requests,
        "stopped": stopped,
        "checks": checks,
        "note": "One sample shows behaviour on this endpoint/model only; it is not a guarantee.",
    }


def _stream_check(probe, extra, timeout=None):
    status, lines, _first, total = probe.post({"messages": _messages(), **extra}, stream=True, timeout=timeout)
    if status != 200:
        return {"http": status, "result": "rejected" if isinstance(status, int) else status, "seconds": round(total, 3)}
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


SUPPORTED = {
    "named_tool_choice": {"exactly_one"},
    "tool_choice_required": {"exactly_one", "content_with_call"},
    "parallel_tool_calls_false": {"single_call"},
    "strict_schema": {"exactly_one"},
    "strict_schema_enforced": {"exactly_one"},
    "response_format_json_schema": {"valid"},
    "streamed_named_call": {"exactly_one"},
}


def render_markdown(report):
    lines = [
        "# Message-save capability probe (#996)",
        "",
        f"- Endpoint: {report['endpoint']}",
        f"- Model: {report['model']}",
        f"- Recorded: {report['recorded_at']}, {report['requests']} requests"
        + (f", stopped early: {report['stopped']}" if report["stopped"] else ""),
        "",
        "| Check | Results | Observed on this sample |",
        "| --- | --- | --- |",
    ]
    for name, results in report["checks"].items():
        if name == "ttfa_feature_off":
            continue
        observed = [r.get("result") for r in results]
        ok = SUPPORTED.get(name)
        verdict = "n/a (behaviour record)" if ok is None else ("yes" if all(r in ok for r in observed) else "no")
        lines.append(f"| `{name}` | {', '.join(map(str, observed))} | {verdict} |")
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
    parser.add_argument("--repeats", type=int, default=1, help="Samples for the named and streamed checks")
    parser.add_argument("--ttfa-runs", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=48)
    parser.add_argument("--max-requests", type=int, default=40, help="Hard request budget")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--short-timeout", type=float, default=0.05, help="Client timeout for the timeout case")
    parser.add_argument("--extra-body", type=json.loads, default={}, help="JSON merged into every request")
    parser.add_argument("--guard-cmd", help="Shell command run before each request; nonzero exit stops the probe")
    args = parser.parse_args(argv)
    key = os.environ.get(args.api_key_env, "") if args.api_key_env else ""
    report = run(args, key)
    with open(args.out + ".json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    with open(args.out + ".md", "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    print(render_markdown(report))
    return 0 if not report["stopped"] or report["stopped"] == "request_budget_reached" else 3


if __name__ == "__main__":
    sys.exit(main())
