"""Offline tests for the #996 capability probe's parsing and classification (recorded fake responses)."""

import json

import pytest

from scripts.probe_message_save_capability import (
    SUPPORTED,
    assemble_stream,
    classify_calls,
    classify_stream,
    main,
    message_calls,
    percentile,
    render_markdown,
    scrub_url,
    validate,
)

GOOD = json.dumps({"action": "propose_save", "text": "Message for Sam"})


def _sse(*chunks, done=True):
    lines = [f"data: {json.dumps(c)}\n".encode() for c in chunks]
    return lines + ([b"data: [DONE]\n"] if done else [])


def _tool_delta(index=0, name=None, args=""):
    fn = {"arguments": args, **({"name": name} if name else {})}
    return {"choices": [{"delta": {"tool_calls": [{"index": index, "function": fn}]}, "finish_reason": None}]}


def _finish(reason):
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


def test_one_named_call_split_across_chunks_is_exactly_one():
    lines = _sse(
        {"choices": [{"delta": {"role": "assistant", "content": None}}]},
        _tool_delta(name="decide_turn", args=GOOD[:10]),
        _tool_delta(args=GOOD[10:]),
        _finish("tool_calls"),
    )
    assembled = assemble_stream(lines)
    assert assembled["calls"] == [{"name": "decide_turn", "arguments": GOOD}]
    assert classify_stream(assembled) == "exactly_one"


@pytest.mark.parametrize(
    "lines, expected",
    [
        # Truncated by max_tokens: llama.cpp and OpenAI both report finish_reason "length".
        (_sse(_tool_delta(name="decide_turn", args='{"action": "pro'), _finish("length")), "truncated"),
        # Stream cut before any finish marker or [DONE].
        (_sse(_tool_delta(name="decide_turn", args=GOOD), done=False), "truncated"),
        (_sse(_tool_delta(name="decide_turn", args=GOOD), _tool_delta(1, "decide_turn", GOOD), _finish("tool_calls")), "multiple_calls"),
        (_sse(_tool_delta(name="take_message", args='{"message": "x"}'), _finish("tool_calls")), "wrong_name"),
        (_sse({"choices": [{"delta": {"content": "Sure, saved!"}}]}, _finish("stop")), "no_call"),
        (_sse({"choices": [{"delta": {"content": "Saved."}}]}, _tool_delta(name="decide_turn", args=GOOD), _finish("tool_calls")), "content_with_call"),
        (_sse(_tool_delta(name="decide_turn", args='{"action": "shout", "text": ""}'), _finish("tool_calls")), "invalid_enum"),
        (_sse(_tool_delta(name="decide_turn", args='{"action": "reply"'), _finish("tool_calls")), "invalid_json"),
        ([b"data: {not json\n", b"data: [DONE]\n"], "bad_chunk"),
        (_sse({"error": {"message": "boom"}}), "stream_error"),
    ],
)
def test_stream_classification(lines, expected):
    assert classify_stream(assemble_stream(lines)) == expected


def test_reasoning_deltas_are_kept_apart_from_spoken_content():
    assembled = assemble_stream(_sse({"choices": [{"delta": {"reasoning_content": "thinking"}}]}, _tool_delta(name="decide_turn", args=GOOD), _finish("tool_calls")))
    assert assembled["reasoning"] == "thinking" and assembled["content"] == ""
    assert classify_stream(assembled) == "exactly_one"


def test_nonstreamed_message_classification():
    message = {"content": None, "tool_calls": [{"type": "function", "function": {"name": "decide_turn", "arguments": GOOD}}]}
    assert classify_calls(message_calls(message), message["content"], "tool_calls") == "exactly_one"
    assert classify_calls(message_calls({"content": "Hello"}), "Hello", "stop") == "no_call"


@pytest.mark.parametrize(
    "args, reason",
    [
        ({"action": "reply", "text": "hi"}, None),
        ({"action": "reply"}, "missing_field"),
        ({"action": "reply", "text": "hi", "operation_id": "op-1"}, "extra_field"),
        ({"action": "reply", "text": 3}, "wrong_type"),
        ([], "not_object"),
    ],
)
def test_validate(args, reason):
    assert validate(args) == reason


def test_percentile_and_scrub():
    assert percentile([], 50) is None
    assert percentile([300, 100, 200], 50) == 200
    assert percentile(list(range(1, 21)), 95) == 19
    assert scrub_url("https://user:pw@192.0.2.10:8443/v1?key=abc") == "https://192.0.2.10:8443/v1"


def test_markdown_marks_unsupported_checks():
    report = {
        "endpoint": "local llama.cpp endpoint", "model": "m", "recorded_at": "t", "requests": 3, "stopped": None,
        "note": "n",
        "checks": {
            "named_tool_choice": [{"result": "exactly_one"}],
            "response_format_json_schema": [{"result": "rejected"}],
            "streamed_truncation": [{"result": "truncated"}],
            "ttfa_feature_off": [{"p50_ms": 300, "p95_ms": 500, "n": 2}],
        },
    }
    md = render_markdown(report)
    assert "| `named_tool_choice` | exactly_one | yes |" in md
    assert "| `response_format_json_schema` | rejected | no |" in md
    assert "behaviour record" in md and "p50 300 ms, p95 500 ms" in md
    assert "streamed_truncation" not in SUPPORTED


def test_budget_stops_before_any_request_and_no_key_in_output(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_TEST_KEY", "sk-test-not-real")
    out = tmp_path / "r"
    code = main(["--base-url", "http://192.0.2.1:9/v1", "--model", "m", "--api-key-env", "PROBE_TEST_KEY",
                 "--out", str(out), "--max-requests", "0"])
    report = json.loads((tmp_path / "r.json").read_text())
    assert code == 0 and report["requests"] == 0 and report["stopped"] == "request_budget_reached"
    for suffix in (".json", ".md"):
        assert "sk-test-not-real" not in (tmp_path / f"r{suffix}").read_text()


def test_failing_guard_stops_the_probe(tmp_path):
    code = main(["--base-url", "http://192.0.2.1:9/v1", "--model", "m", "--out", str(tmp_path / "r"), "--guard-cmd", "exit 1"])
    assert code == 3
    assert json.loads((tmp_path / "r.json").read_text())["stopped"] == "guard_command_failed"


class _Resp:
    """Recorded reply standing in for urlopen: JSON body, or SSE lines when the request streamed."""

    def __init__(self, body):
        self.status, self._body = 200, body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps(self._body).encode()

    def __iter__(self):
        return iter(self._body)


def test_full_run_against_recorded_replies(tmp_path, monkeypatch):
    sent = []

    def fake_urlopen(req, timeout):
        body = json.loads(req.data)
        sent.append(body)
        if body["stream"]:
            if "tools" not in body:
                return _Resp(_sse({"choices": [{"delta": {"content": "Hello"}}]}, _finish("stop")))
            finish = "length" if body["max_tokens"] == 4 else "tool_calls"
            return _Resp(_sse(_tool_delta(name="decide_turn", args=GOOD), _finish(finish)))
        if "response_format" in body:
            return _Resp({"choices": [{"message": {"content": GOOD}, "finish_reason": "stop"}]})
        call = {"function": {"name": "decide_turn", "arguments": GOOD}}
        return _Resp({"choices": [{"message": {"content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}]})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--ttfa-runs", "2"]) == 0
    report = json.loads((tmp_path / "r.json").read_text())
    checks = report["checks"]
    assert report["requests"] == len(sent) == 12 and report["stopped"] is None
    assert checks["named_tool_choice"][0]["result"] == "exactly_one"
    assert checks["parallel_tool_calls_false"][0]["result"] == "single_call"
    assert checks["response_format_json_schema"][0]["result"] == "valid"
    assert checks["streamed_named_call"][0]["result"] == "exactly_one"
    assert checks["streamed_truncation"][0]["result"] == "truncated"
    assert checks["ttfa_feature_off"][0]["n"] == 2
    assert all(b["model"] == "m" for b in sent)


def test_a_non_json_reply_is_recorded_not_raised(tmp_path, monkeypatch):
    class _Html(_Resp):
        def read(self):
            return b"<html>proxy error</html>"

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout: _Html(None))
    main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--max-requests", "1"])
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["checks"]["named_tool_choice"][0]["result"] == "invalid_response"
