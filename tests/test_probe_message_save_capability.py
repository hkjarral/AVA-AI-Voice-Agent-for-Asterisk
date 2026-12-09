"""Offline tests for the #996 capability probe's parsing and classification (recorded fake responses)."""

import http.client
import json
import time
from types import SimpleNamespace

import pytest

from scripts.probe_message_save_capability import (
    SUPPORTED,
    classify_parallel,
    assemble_stream,
    classify_calls,
    classify_stream,
    main,
    message_calls,
    percentile,
    render_markdown,
    scrub_url,
    validate,
    verdict,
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


def _r(*results, variant=None):
    return [{"result": r, **({"variant": variant} if variant else {})} for r in results]


@pytest.mark.parametrize(
    "name, results, repeats, expected",
    [
        ("named_tool_choice", _r("exactly_one", "exactly_one", "exactly_one"), 3, "yes"),
        ("named_tool_choice", _r("exactly_one", "truncated", "exactly_one"), 3, "inconsistent"),
        ("named_tool_choice", _r("rejected", "rejected"), 2, "no"),
        # Fewer samples than requested (budget or guard stop) never gives a verdict either way.
        ("named_tool_choice", _r("exactly_one"), 3, "inconclusive"),
        ("named_tool_choice", _r("rejected"), 3, "inconclusive"),
        # The gate rejects a control call with accompanying prose, so it never counts as support.
        ("tool_choice_required", _r("content_with_call"), 1, "no"),
        ("strict_schema_enforced", _r("exactly_one", "exactly_one"), 2, "not refuted"),
        ("strict_schema_enforced", _r("exactly_one"), 2, "inconclusive"),
        ("strict_schema_enforced", _r("exactly_one", "invalid_enum"), 3, "no"),
        ("strict_schema_enforced", _r("truncated"), 1, "inconclusive"),
        # Without a control run that produces two calls the flag cannot be judged.
        ("parallel_tool_calls_false", _r("single_call", variant="control") + _r("single_call", variant="flag"), 1, "inconclusive"),
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("single_call", variant="flag"), 1, "yes"),
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("multiple_calls", variant="flag"), 1, "no"),
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("invalid_call", variant="flag"), 1, "inconclusive"),
        # Either cohort short of the requested repeats is inconclusive; a flagged multiple call is still a "no".
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("single_call", variant="flag"), 2, "inconclusive"),
        ("parallel_tool_calls_false", _r("multiple_calls", "multiple_calls", variant="control") + _r("single_call", variant="flag"), 2, "inconclusive"),
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("single_call", "single_call", variant="flag"), 2, "inconclusive"),
        ("parallel_tool_calls_false", _r("multiple_calls", "multiple_calls", variant="control") + _r("single_call", "single_call", variant="flag"), 2, "yes"),
        ("parallel_tool_calls_false", _r("multiple_calls", variant="control") + _r("multiple_calls", variant="flag"), 3, "no"),
        ("streamed_truncation", _r("truncated"), 1, "n/a (behaviour record)"),
    ],
)
def test_verdict_never_over_claims(name, results, repeats, expected):
    assert verdict(name, results, repeats) == expected


def test_parallel_calls_are_validated():
    good = {"name": "decide_turn", "arguments": GOOD}
    assert classify_parallel([good]) == "single_call"
    assert classify_parallel([good, good]) == "multiple_calls"
    assert classify_parallel([good, {"name": "decide_turn", "arguments": '{"action": "shout", "text": ""}'}]) == "invalid_call"
    assert classify_parallel([]) == "no_call"


def test_markdown_marks_unsupported_checks():
    report = {
        "endpoint": "local llama.cpp endpoint", "model": "m", "recorded_at": "t", "requests": 3, "repeats": 1, "stopped": None,
        "note": "n",
        "checks": {
            "named_tool_choice": _r("exactly_one"),
            "response_format_json_schema": _r("rejected"),
            "parallel_tool_calls_false": _r("multiple_calls", variant="control") + _r("single_call", variant="flag"),
            "streamed_truncation": _r("truncated"),
            "ttfa_feature_off": [{"p50_ms": 300, "p95_ms": 500, "n": 2}],
        },
    }
    md = render_markdown(report)
    assert "| `named_tool_choice` | exactly_one | yes |" in md
    assert "| `response_format_json_schema` | rejected | no |" in md
    assert "| `parallel_tool_calls_false` | control:multiple_calls, flag:single_call | yes |" in md
    assert "behaviour record" in md and "p50 300 ms, p95 500 ms" in md
    assert "content_with_call" not in SUPPORTED["tool_choice_required"]


def test_budget_stops_before_any_request_and_no_key_or_model_in_output(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_TEST_KEY", "sk-test-not-real")
    out = tmp_path / "r"
    code = main(["--base-url", "http://192.0.2.1:9/v1", "--model", "/models/raw-path.gguf", "--api-key-env", "PROBE_TEST_KEY",
                 "--out", str(out), "--max-requests", "0"])
    report = json.loads((tmp_path / "r.json").read_text())
    assert code == 3 and report["requests"] == 0 and report["stopped"] == "request_budget_reached"
    assert report["model"] == "unlabelled"
    for suffix in (".json", ".md"):
        text = (tmp_path / f"r{suffix}").read_text()
        assert "sk-test-not-real" not in text and "raw-path" not in text


def test_failing_guard_stops_the_probe(tmp_path):
    code = main(["--base-url", "http://192.0.2.1:9/v1", "--model", "m", "--out", str(tmp_path / "r"), "--guard-cmd", "exit 1"])
    assert code == 3
    assert json.loads((tmp_path / "r.json").read_text())["stopped"] == "guard_command_failed"


def test_a_bad_base_url_is_a_usage_error_not_a_probe_result(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--base-url", "127.0.0.1:9/v1", "--model", "m", "--out", str(tmp_path / "r")])
    assert exc.value.code == 2 and not (tmp_path / "r.json").exists()


class _Resp:
    """Recorded reply standing in for urlopen: a JSON body, SSE lines, or raw bytes, served in small pieces."""

    def __init__(self, body=None, raw=None):
        if raw is None:
            raw = b"".join(body) if isinstance(body, list) else json.dumps(body).encode()
        self.status, self.closed = 200, False
        self._pieces = [raw[i:i + 7] for i in range(0, len(raw), 7)]  # splits lines across reads

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read1(self, n):
        return self._pieces.pop(0) if self._pieces else b""

    def close(self):
        self.closed = True


class _Trickle(_Resp):
    """Sends a byte every few milliseconds and never finishes, so no socket timeout ever fires."""

    def read1(self, n):
        time.sleep(0.005)
        return b"x"


def _two_calls_unless_flagged(body):
    call = {"function": {"name": "decide_turn", "arguments": GOOD}}
    calls = [call] if body.get("parallel_tool_calls") is False else [call, call]
    return {"choices": [{"message": {"content": None, "tool_calls": calls}, "finish_reason": "tool_calls"}]}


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
        if "twice" in body["messages"][-1]["content"]:
            return _Resp(_two_calls_unless_flagged(body))
        call = {"function": {"name": "decide_turn", "arguments": GOOD}}
        return _Resp({"choices": [{"message": {"content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}]})

    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", fake_urlopen)
    assert main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--model-label", "test model",
                 "--out", str(tmp_path / "r"), "--ttfa-runs", "2", "--repeats", "2"]) == 0
    report = json.loads((tmp_path / "r.json").read_text())
    checks = report["checks"]
    assert report["requests"] == len(sent) == 2 * 8 + 2 + 3 and report["stopped"] is None
    assert report["model"] == "test model"
    for name in ("named_tool_choice", "tool_choice_required", "strict_schema", "response_format_json_schema", "streamed_named_call", "parallel_tool_calls_false"):
        assert verdict(name, checks[name], 2) == "yes", name
    assert verdict("strict_schema_enforced", checks["strict_schema_enforced"], 2) == "not refuted"
    assert checks["streamed_truncation"][0]["result"] == "truncated"
    assert checks["ttfa_feature_off"][0]["n"] == 2
    assert all(b["model"] == "m" for b in sent)
    required = [b for b in sent if b.get("tool_choice") == "required" and "twice" not in b["messages"][-1]["content"]]
    assert required and all("message" not in b["messages"][-1]["content"] for b in required)  # plain chat turn


def _run_one(tmp_path, monkeypatch, urlopen, *extra):
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", urlopen)
    main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--max-requests", "1", *extra])
    return json.loads((tmp_path / "r.json").read_text())["checks"]


def test_a_non_json_reply_is_recorded_not_raised(tmp_path, monkeypatch):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp(raw=b"<html>proxy error</html>"))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"


def test_invalid_utf8_is_recorded_and_the_report_is_written(tmp_path, monkeypatch):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp(raw=b"\xff"))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"


@pytest.mark.parametrize(
    "error",
    [http.client.IncompleteRead(b"partial"), ConnectionResetError(), http.client.RemoteDisconnected(), OSError("net down")],
)
def test_mid_stream_errors_are_recorded_and_the_report_is_written(tmp_path, monkeypatch, error):
    class _Breaks(_Resp):
        def read1(self, n):
            raise error

    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Breaks(None))
    assert checks["named_tool_choice"][0]["result"] == "connection_error"


def test_streaming_has_a_total_deadline_not_just_a_per_read_timeout(monkeypatch):
    from scripts import probe_message_save_capability as probe_mod

    clock = iter(range(100))
    monkeypatch.setattr(probe_mod.time, "monotonic", lambda: next(clock))
    slow = _sse(*[{"choices": [{"delta": {"content": "x"}}]} for _ in range(20)])
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", lambda req, timeout: _Resp(slow))
    args = SimpleNamespace(model="m", extra_body={}, base_url="http://192.0.2.1/v1", timeout=5, max_requests=1, guard_cmd=None)
    status, lines, _first, _total = probe_mod.Probe(args, "").post({"messages": []}, stream=True)
    assert status == "timeout" and lines is None


def test_a_non_object_json_reply_is_invalid_response(tmp_path, monkeypatch):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp(raw=b"[1, 2]"))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"
    assert assemble_stream([b"data: [1, 2]\n"])["error"] == "bad_chunk"


def test_a_budget_too_small_for_the_repeats_is_reported_and_fails(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", lambda req, timeout: _Resp(_two_calls_unless_flagged({})))
    code = main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--repeats", "5"])
    report = json.loads((tmp_path / "r.json").read_text())
    assert code == 3 and report["stopped"] == "request_budget_reached"
    assert report["planned_requests"] == 8 * 5 + 2 + 8 + 1 and report["requests"] == 40
    assert "ttfa_feature_off" not in report["checks"]
    assert "Incomplete: planned 51 requests" in (tmp_path / "r.md").read_text()


@pytest.mark.parametrize("stream", [True, False])
def test_a_trickling_reply_hits_the_absolute_deadline(stream, monkeypatch):
    from scripts import probe_message_save_capability as probe_mod

    resp = _Trickle(raw=b"")
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", lambda req, timeout: resp)
    args = SimpleNamespace(model="m", extra_body={}, base_url="http://192.0.2.1/v1", timeout=0.2, max_requests=1, guard_cmd=None)
    started = time.monotonic()
    status, payload, _first, _total = probe_mod.Probe(args, "").post({"messages": []}, stream=stream)
    assert status == "timeout" and payload is None and resp.closed
    assert time.monotonic() - started < 2


def _reply(message, finish="stop"):
    return {"choices": [{"message": message, "finish_reason": finish}]}


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": [None]},
        {"choices": "x"},
        {"choices": []},
        _reply(None),
        _reply({"content": 3}),
        _reply({"content": None, "tool_calls": {"function": {}}}),
        _reply({"content": None, "tool_calls": [None]}),
        _reply({"content": None, "tool_calls": [{"function": "decide_turn"}]}),
        _reply({"content": None, "tool_calls": [{"function": {"name": "decide_turn", "arguments": {"action": "reply"}}}]}),
        _reply({"content": None}, finish=7),
    ],
)
def test_malformed_nested_replies_are_invalid_response(tmp_path, monkeypatch, payload):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp(payload))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"


@pytest.mark.parametrize(
    "chunk",
    [
        {"choices": [None]},
        {"choices": [{"delta": "x"}]},
        {"choices": [{"delta": {"tool_calls": [None]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": "0", "function": {}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": {"action": "reply"}}}]}}]},
    ],
)
def test_malformed_stream_chunks_are_bad_chunk(chunk):
    assert classify_stream(assemble_stream(_sse(chunk, _finish("tool_calls")))) == "bad_chunk"


def test_truncated_samples_never_count_as_support(tmp_path, monkeypatch):
    def fake_urlopen(req, timeout):
        body = json.loads(req.data)
        if "response_format" in body:
            return _Resp(_reply({"content": GOOD}, finish="length"))
        if "twice" in body["messages"][-1]["content"]:
            reply = _two_calls_unless_flagged(body)
            if body.get("parallel_tool_calls") is False:
                reply["choices"][0]["finish_reason"] = "length"
            return _Resp(reply)
        return _Resp(_reply({"content": "Hi"}))

    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", fake_urlopen)
    main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--repeats", "1", "--max-requests", "8"])
    checks = json.loads((tmp_path / "r.json").read_text())["checks"]
    assert checks["response_format_json_schema"][0]["result"] == "truncated"
    assert verdict("response_format_json_schema", checks["response_format_json_schema"], 1) == "no"
    flagged = [r for r in checks["parallel_tool_calls_false"] if r["variant"] == "flag"]
    assert flagged[0]["result"] == "truncated"
    assert verdict("parallel_tool_calls_false", checks["parallel_tool_calls_false"], 1) == "inconclusive"


@pytest.mark.parametrize("chunk", [{"choices": {}}, {"choices": [{"delta": []}]}, {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": []}]}}]}])
def test_falsey_wrong_types_are_bad_chunks_even_beside_a_valid_call(chunk):
    alone = assemble_stream(_sse(chunk, _finish("tool_calls")))
    mixed = assemble_stream(_sse(chunk, _tool_delta(name="decide_turn", args=GOOD), _finish("tool_calls")))
    assert classify_stream(alone) == classify_stream(mixed) == "bad_chunk"


@pytest.mark.parametrize("message", [{"content": None, "tool_calls": {}}, {"content": None, "tool_calls": [{"function": []}]}, {"content": []}])
def test_falsey_wrong_types_are_invalid_in_nonstreamed_replies(tmp_path, monkeypatch, message):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp(_reply(message, finish="tool_calls")))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"


@pytest.mark.parametrize("declared_extra", [0, 50])
def test_premature_eof_before_content_length_is_a_connection_error(tmp_path, declared_extra):
    import socket
    import threading

    body = json.dumps(_reply({"content": None, "tool_calls": [{"function": {"name": "decide_turn", "arguments": GOOD}}]}, "tool_calls")).encode()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def serve():
        conn, _ = listener.accept()
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(65536)
            head, _, rest = data.partition(b"\r\n\r\n")
            length = int([h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")][0].split(b":")[1])
            while len(rest) < length:
                rest += conn.recv(65536)
            header = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body) + declared_extra}\r\n\r\n"
            conn.sendall(header.encode() + body)  # then close, short of the declared length when extra > 0

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        port = listener.getsockname()[1]
        main(["--base-url", f"http://127.0.0.1:{port}/v1", "--model", "m", "--out", str(tmp_path / "r"), "--max-requests", "1"])
    finally:
        thread.join(5)
        listener.close()
    result = json.loads((tmp_path / "r.json").read_text())["checks"]["named_tool_choice"][0]["result"]
    assert result == ("connection_error" if declared_extra else "exactly_one")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("scenario", ["trickled_headers", "trickled_body", "late_eof", "timely"])
def test_real_response_deadline_covers_headers_body_and_eof(stream, scenario):
    import socket
    import threading
    from scripts import probe_message_save_capability as probe_mod

    raw = (b"".join(_sse(_tool_delta(name="decide_turn", args=GOOD), _finish("tool_calls")))
           if stream else json.dumps(_reply({"content": None, "tool_calls": [
               {"function": {"name": "decide_turn", "arguments": GOOD}}]}, "tool_calls")).encode())
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    disconnected = threading.Event()
    errors = []

    def serve():
        try:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(2)
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(65536)
                head, _, rest = data.partition(b"\r\n\r\n")
                length = int(next(h for h in head.split(b"\r\n")
                                  if h.lower().startswith(b"content-length")).split(b":")[1])
                while len(rest) < length:
                    rest += conn.recv(65536)
                if scenario == "trickled_headers":
                    conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                    # Continuous header activity defeats an inactivity-only timeout.
                    for _ in range(40):
                        conn.sendall(b"x")
                        time.sleep(0.02)
                elif scenario == "trickled_body":
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
                    for byte in raw:
                        conn.sendall(bytes([byte]))
                        time.sleep(0.02)
                elif scenario == "late_eof":
                    time.sleep(0.08)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + raw)
                    # A read starts before the deadline; remote EOF would arrive after it.
                    assert conn.recv(1) == b""
                    disconnected.set()
                else:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw)
        except (BrokenPipeError, ConnectionResetError):
            disconnected.set()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    before = {t.ident for t in threading.enumerate()}
    args = SimpleNamespace(model="m", extra_body={}, base_url=f"http://127.0.0.1:{listener.getsockname()[1]}/v1",
                           timeout=0.3, max_requests=1, guard_cmd=None)
    started = time.monotonic()
    try:
        status, payload, _first, elapsed = probe_mod.Probe(args, "").post({"messages": []}, stream=stream)
        assert time.monotonic() - started < 0.65
        if scenario == "timely":
            assert status == 200 and payload
        else:
            assert status == "timeout" and payload is None
            assert elapsed < 0.65
    finally:
        thread.join(2)
        listener.close()
    assert not thread.is_alive() and not errors
    if scenario != "timely":
        assert disconnected.is_set()
    assert not [t for t in threading.enumerate() if t.ident not in before]


@pytest.mark.parametrize("late_phase", ["parse", "context_exit"])
def test_result_finishing_after_final_read_is_timeout(monkeypatch, late_phase):
    from scripts import probe_message_save_capability as probe_mod

    clock = [0.0]
    monkeypatch.setattr(probe_mod.time, "monotonic", lambda: clock[0])
    loads = json.loads

    def delayed_parse(value):
        if late_phase == "parse":
            clock[0] = 1.0
        return loads(value)

    class Response(_Resp):
        def __exit__(self, *exc):
            if late_phase == "context_exit":
                clock[0] = 1.0
            return False

    response = Response({"choices": []})
    monkeypatch.setattr(probe_mod.json, "loads", delayed_parse)
    monkeypatch.setattr(probe_mod.urllib.request, "build_opener", lambda *handlers:
                        SimpleNamespace(open=lambda req, timeout: response))
    args = SimpleNamespace(model="m", extra_body={}, base_url="http://127.0.0.1/v1",
                           timeout=0.5, max_requests=1, guard_cmd=None)
    status, payload, _first, elapsed = probe_mod.Probe(args, "").post({"messages": []})
    assert status == "timeout" and payload is None and elapsed == 1.0


def _good_replies(req, timeout):
    body = json.loads(req.data)
    if "twice" in body["messages"][-1]["content"]:
        return _Resp(_two_calls_unless_flagged(body))
    return _Resp(_reply({"content": None, "tool_calls": [{"function": {"name": "decide_turn", "arguments": GOOD}}]}, "tool_calls"))


@pytest.mark.parametrize("budget, check, row", [
    (1, "named_tool_choice", "| `named_tool_choice` | exactly_one | inconclusive |"),
    # named, required, then one control/flag pair: one pair out of two repeats is not a "yes".
    (4, "parallel_tool_calls_false", "| `parallel_tool_calls_false` | control:multiple_calls, flag:single_call | inconclusive |"),
])
def test_a_budget_cut_check_is_inconclusive_not_yes(tmp_path, monkeypatch, budget, check, row):
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", _good_replies)
    code = main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"),
                 "--repeats", "3" if budget == 1 else "2", "--max-requests", str(budget)])
    report = json.loads((tmp_path / "r.json").read_text())
    assert code == 3 and report["requests"] == budget and check in report["checks"]
    md = (tmp_path / "r.md").read_text()
    assert row in md and "| yes |" not in md


def _sse_bytes(args_bytes):
    head = b'data: {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "decide_turn", "arguments": "'
    return [head + args_bytes + b'"}}]}, "finish_reason": null}]}\n', *_sse(_finish("tool_calls"))]


def test_an_invalid_utf8_byte_inside_call_arguments_is_bad_chunk():
    args = b'{\\"action\\": \\"propose_save\\", \\"text\\": \\"Message for S\xffm\\"}'
    assert classify_stream(assemble_stream(_sse_bytes(args))) == "bad_chunk"


def test_a_correctly_encoded_replacement_character_is_valid_text():
    args = '{\\"action\\": \\"propose_save\\", \\"text\\": \\"Message for S�m\\"}'.encode()
    assembled = assemble_stream(_sse_bytes(args))
    assert classify_stream(assembled) == "exactly_one"
    assert json.loads(assembled["calls"][0]["arguments"])["text"] == "Message for S�m"


def _http_server(respond):
    """Loopback HTTP server recording each request's path and headers; `respond(port)` gives (code, headers, body)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            hits.append((self.path, dict(self.headers)))
            code, headers, body = respond(self.server.server_address[1])
            self.send_response(code)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    return server, hits


_OK_BODY = json.dumps(_reply({"content": None, "tool_calls": [{"function": {"name": "decide_turn", "arguments": GOOD}}]}, "tool_calls")).encode()


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("target", ["other_origin", "same_origin"])
def test_no_redirect_is_followed_and_no_target_is_contacted(code, target):
    from scripts import probe_message_save_capability as probe_mod

    other, other_hits = _http_server(lambda port: (200, {}, _OK_BODY))
    other_port = other.server_address[1]

    def redirect(port):
        dest = other_port if target == "other_origin" else port
        return code, {"Location": f"http://127.0.0.1:{dest}/v1/elsewhere"}, b""

    origin, origin_hits = _http_server(redirect)
    args = SimpleNamespace(model="m", extra_body={}, base_url=f"http://127.0.0.1:{origin.server_address[1]}/v1",
                           timeout=5, max_requests=2, guard_cmd=None)
    try:
        probe = probe_mod.Probe(args, "sk-fixture-not-real")
        status, payload, _first, _total = probe.post({"messages": []})
    finally:
        origin.shutdown(), other.shutdown()
        origin.server_close(), other.server_close()
    assert status == code and payload is None and probe.requests == 1
    assert [path for path, _ in origin_hits] == ["/v1/chat/completions"] and other_hits == []


def test_direct_requests_and_environment_proxies_still_work(monkeypatch):
    from scripts import probe_message_save_capability as probe_mod

    server, hits = _http_server(lambda port: (200, {}, _OK_BODY))
    port = server.server_address[1]
    args = SimpleNamespace(model="m", extra_body={}, timeout=5, max_requests=2, guard_cmd=None)
    for name in ("no_proxy", "NO_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    try:
        args.base_url = f"http://127.0.0.1:{port}/v1"
        direct = probe_mod.Probe(args, "").post({"messages": []})
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
        args.base_url = "http://192.0.2.1/v1"  # unreachable: only the proxy can answer
        proxied = probe_mod.Probe(args, "").post({"messages": []})
    finally:
        server.shutdown()
        server.server_close()
    assert direct[0] == proxied[0] == 200
    assert [path for path, _ in hits] == ["/v1/chat/completions", "http://192.0.2.1/v1/chat/completions"]


def test_https_keeps_default_certificate_verification(monkeypatch):
    import ssl
    from scripts import probe_message_save_capability as probe_mod

    seen = []

    def no_connect(*args, **kwargs):
        seen.append(kwargs.get("context"))
        raise OSError("not connecting in tests")

    monkeypatch.setattr(probe_mod.http.client, "HTTPSConnection", no_connect)
    args = SimpleNamespace(model="m", extra_body={}, base_url="https://192.0.2.1/v1", timeout=5, max_requests=1, guard_cmd=None)
    status = probe_mod.Probe(args, "").post({"messages": []})[0]
    assert status == "connection_error" and len(seen) == 1
    # None lets http.client build its default verifying context; newer Pythons pass that context in.
    assert seen[0] is None or (seen[0].verify_mode == ssl.CERT_REQUIRED and seen[0].check_hostname)


def _choice(index, name=None, args="", finish=None):
    fn = {"arguments": args, **({"name": name} if name else {})}
    return {"index": index, "delta": {"tool_calls": [{"index": 0, "function": fn}]}, "finish_reason": finish}


@pytest.mark.parametrize("extra_body", ['{"n": 2}', '{"n": 0}', '{"n": true}', '{"n": 1.0}', '{"n": "1"}', '{"n": null}', "[]"])
def test_a_completion_count_other_than_one_sends_no_request(tmp_path, monkeypatch, extra_body):
    sent = []
    monkeypatch.setattr("scripts.probe_message_save_capability._open_response", lambda req, timeout: sent.append(req))
    with pytest.raises(SystemExit) as exc:
        main(["--base-url", "http://192.0.2.1/v1", "--model", "m", "--out", str(tmp_path / "r"), "--extra-body", extra_body])
    assert exc.value.code == 2 and sent == [] and not (tmp_path / "r.json").exists()


@pytest.mark.parametrize("extra_body", ['{"n": 1}', '{"temperature": 0}'])
def test_a_completion_count_of_one_or_absent_still_runs(tmp_path, monkeypatch, extra_body):
    checks = _run_one(tmp_path, monkeypatch, _good_replies, "--extra-body", extra_body)
    assert checks["named_tool_choice"][0]["result"] == "exactly_one"


_HALF = len(GOOD) // 2
_reply_call = {"index": 0, "message": {"content": None, "tool_calls": [{"function": {"name": "decide_turn", "arguments": GOOD}}]},
               "finish_reason": "tool_calls"}


@pytest.mark.parametrize(
    "choices",
    [
        [_reply_call, {**_reply_call, "index": 1}],
        [{**_reply_call, "index": 1}],
        [{**_reply_call, "index": True}],
        [{**_reply_call, "index": "0"}],
    ],
)
def test_nonstreamed_extra_or_nonzero_choices_are_invalid_response(tmp_path, monkeypatch, choices):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp({"choices": choices}))
    assert checks["named_tool_choice"][0]["result"] == "invalid_response"


@pytest.mark.parametrize("choice", [{k: v for k, v in _reply_call.items() if k != "index"}, _reply_call])
def test_nonstreamed_single_choice_at_index_zero_still_counts(tmp_path, monkeypatch, choice):
    checks = _run_one(tmp_path, monkeypatch, lambda req, timeout: _Resp({"choices": [choice]}))
    assert checks["named_tool_choice"][0]["result"] == "exactly_one"


@pytest.mark.parametrize(
    "chunks",
    [
        # Two complete calls in two choices, both at tool index 0: pooled they read `decide_turndecide_turn`.
        [{"choices": [_choice(0, "decide_turn", GOOD), _choice(1, "decide_turn", GOOD)]}],
        # Name and arguments split across choices in one frame, then across frames: neither choice is valid alone.
        [{"choices": [_choice(0, "decide_turn", GOOD[:_HALF]), _choice(1, None, GOOD[_HALF:])]}],
        [{"choices": [_choice(0, "decide_turn", GOOD[:_HALF])]}, {"choices": [_choice(1, None, GOOD[_HALF:])]}],
        [{"choices": [_choice(1, "decide_turn", GOOD)]}],
        [{"choices": [_choice(False, "decide_turn", GOOD)]}],
    ],
)
def test_streamed_extra_or_nonzero_choices_are_bad_chunk(chunks):
    assert classify_stream(assemble_stream(_sse(*chunks, _finish("tool_calls")))) == "bad_chunk"


def test_streamed_single_choice_and_empty_usage_frames_still_count():
    usage = {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 5}}
    explicit = _sse({"choices": [_choice(0, "decide_turn", GOOD[:_HALF])]}, {"choices": [_choice(0, None, GOOD[_HALF:])]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}, usage)
    omitted = _sse(_tool_delta(name="decide_turn", args=GOOD), _finish("tool_calls"), usage)
    assert classify_stream(assemble_stream(explicit)) == classify_stream(assemble_stream(omitted)) == "exactly_one"
