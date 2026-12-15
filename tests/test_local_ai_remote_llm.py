"""LOCAL_LLM_BACKEND=openai_compatible: Local AI Server uses an external LLM server."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import time

import pytest

LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


def _load(name: str):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    return importlib.import_module(name)


class _FakeOpenAIServer:
    """Minimal OpenAI-compatible server that records each request."""

    def __init__(self, model_ids=("shared-llm",)):
        self.model_ids = list(model_ids)
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append(("GET", self.path, None, self.headers.get("Authorization")))
                self._json({"object": "list", "data": [{"id": m} for m in outer.model_ids]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(("POST", self.path, body, self.headers.get("Authorization")))
                if self.path == "/v1/completions":
                    self._json({"choices": [{"text": "NONE"}]})
                elif body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for piece in ("Hello", " there."):
                        chunk = {"choices": [{"delta": {"content": piece}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    self._json({"choices": [{"message": {"role": "assistant", "content": "Hi."}}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_server():
    server = _FakeOpenAIServer()
    yield server
    server.close()


def test_chat_request_maps_llama_params_and_auth(fake_server):
    client = _load("remote_llm").OpenAICompatibleLLM(fake_server.url + "/v1/", "shared-llm", "k-test")
    out = client.create_chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=32, stop=["<|end|>"], temperature=0.2, top_p=0.9, repeat_penalty=1.1,
    )
    assert out["choices"][0]["message"]["content"] == "Hi."
    method, path, body, auth = fake_server.requests[-1]
    assert (method, path, auth) == ("POST", "/v1/chat/completions", "Bearer k-test")
    assert body == {
        "model": "shared-llm", "max_tokens": 32, "stop": ["<|end|>"], "temperature": 0.2,
        "top_p": 0.9, "repeat_penalty": 1.1, "messages": [{"role": "user", "content": "hi"}], "stream": False,
    }


def test_stream_yields_llama_style_chunks(fake_server):
    client = _load("remote_llm").OpenAICompatibleLLM(fake_server.url, "shared-llm")
    chunks = list(client.create_chat_completion(messages=[{"role": "user", "content": "hi"}], stream=True))
    assert [c["choices"][0]["delta"]["content"] for c in chunks] == ["Hello", " there."]


def test_raw_prompt_call_uses_completions_without_echo(fake_server):
    client = _load("remote_llm").OpenAICompatibleLLM(fake_server.url, "shared-llm")
    out = client("prompt text", max_tokens=8, echo=False, temperature=0.0)
    assert out["choices"][0]["text"] == "NONE"
    _, path, body, auth = fake_server.requests[-1]
    assert path == "/v1/completions" and auth is None
    assert body == {"model": "shared-llm", "max_tokens": 8, "temperature": 0.0, "prompt": "prompt text"}


def test_health_reports_missing_model_and_unreachable_server(fake_server):
    remote = _load("remote_llm")
    assert remote.OpenAICompatibleLLM(fake_server.url, "shared-llm").check_health()["ok"] is True
    missing = remote.OpenAICompatibleLLM(fake_server.url, "other").check_health()
    assert missing["ok"] is False and "shared-llm" in missing["error"]
    picked = remote.OpenAICompatibleLLM(fake_server.url, "")
    assert picked.check_health()["ok"] is True and picked.model == "shared-llm"
    down = remote.OpenAICompatibleLLM("http://127.0.0.1:9", "shared-llm").check_health()
    assert down["ok"] is False and down["error"]


def test_config_defaults_unchanged_and_remote_uses_chat_path(monkeypatch):
    for key in ("LOCAL_LLM_BACKEND", "LOCAL_LLM_CHAT_FORMAT", "LOCAL_LLM_CONTEXT", "LOCAL_LLM_BASE_URL", "LOCAL_LLM_MODEL", "LOCAL_LLM_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    config = _load("config")
    cfg = config.LocalAIConfig.from_env()
    assert (cfg.llm_backend, cfg.llm_chat_format, cfg.llm_base_url) == ("llama_cpp", "", "")

    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai_compatible")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8081")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "shared-llm")
    cfg = config.LocalAIConfig.from_env()
    assert (cfg.llm_backend, cfg.llm_chat_format, cfg.llm_remote_model) == ("openai_compatible", "auto", "shared-llm")
    assert cfg.llm_context == 8192
    monkeypatch.setenv("LOCAL_LLM_CONTEXT", "4096")
    assert config.LocalAIConfig.from_env().llm_context == 4096
    monkeypatch.setenv("LOCAL_LLM_CHAT_FORMAT", "chatml")
    assert config.LocalAIConfig.from_env().llm_chat_format == "chatml"


def _remote_server(url: str, *, runtime_mode: str = "minimal", api_key: str = "", **extra):
    config = _load("config")
    server_mod = _load("server")
    cfg = config.LocalAIConfig(
        runtime_mode=runtime_mode, llm_backend="openai_compatible", llm_base_url=url,
        llm_remote_model="shared-llm", llm_chat_format="auto", llm_api_key=api_key, **extra,
    )
    return server_mod.LocalAIServer(cfg)


def test_remote_llm_serves_minimal_mode_and_shows_loaded(fake_server, monkeypatch):
    status_builder = _load("status_builder")
    server = _remote_server(fake_server.url, api_key="k-secret")
    monkeypatch.setattr(server, "_load_stt_model", lambda: asyncio.sleep(0))
    monkeypatch.setattr(server, "_load_tts_model", lambda: asyncio.sleep(0))

    async def run():
        await server.initialize_models()
        return [token async for token in server.process_llm_chat_streaming([{"role": "user", "content": "hi"}])]

    assert asyncio.run(run()) == ["Hello", " there."]
    llm = status_builder.build_status_response(server)["models"]["llm"]
    assert llm["loaded"] is True
    assert (llm["backend"], llm["path"], llm["display"]) == ("openai_compatible", "shared-llm", "shared-llm (remote)")
    assert llm["base_url"] == fake_server.url and llm["error"] is None
    assert server._llm_tool_capability_meta["source"] == "startup_probe"
    assert "k-secret" not in json.dumps(status_builder.build_status_response(server))


def test_remote_llm_down_shows_not_loaded_with_error():
    status_builder = _load("status_builder")
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    asyncio.run(server._load_llm_model())
    assert server.llm_model is not None  # kept so calls recover when the server returns
    llm = status_builder.build_status_response(server)["models"]["llm"]
    assert llm["loaded"] is False and llm["error"]
    assert server._llm_tool_capability_meta["source"] == "remote_unreachable"


def test_remote_llm_reprobes_tools_once_the_server_comes_up(fake_server):
    server = _remote_server(fake_server.url, runtime_mode="full")
    good_url = server.llm_base_url
    server.llm_base_url = "http://127.0.0.1:9"
    asyncio.run(server._load_llm_model())
    assert server._llm_tool_capability_meta["source"] == "remote_unreachable"
    server.llm_model.base_url = good_url  # the server is up now
    assert server.llm_model.check_health()["ok"] is True
    assert server.llm_model.on_recover is None
    # The re-probe runs in a background thread so it never delays a caller's turn.
    deadline = time.monotonic() + 5
    while server._llm_tool_capability_meta["source"] != "startup_probe" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server._llm_tool_capability_meta["source"] == "startup_probe"


def test_remote_prompt_tokens_are_not_undercounted():
    server = _remote_server("http://127.0.0.1:9")
    schema = '{"type":"function","function":{"name":"transfer_call","parameters":{}}}'
    assert server._count_prompt_tokens(schema) >= len(schema) // 3
    assert server._count_prompt_tokens("one two three") == 4  # max(words=3, 13 chars // 3)


class _OneShotServer:
    """Serves one fixed handler for every request (redirects, keep-alive streams)."""

    def __init__(self, handle):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                handle(self)

            do_POST = do_GET

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_redirects_are_refused_so_the_key_is_not_forwarded(fake_server):
    def redirect(h):
        h.send_response(302)
        h.send_header("Location", fake_server.url + "/v1/models")
        h.send_header("Content-Length", "0")
        h.end_headers()

    srv = _OneShotServer(redirect)
    try:
        health = _load("remote_llm").OpenAICompatibleLLM(srv.url, "shared-llm", "k-secret").check_health()
    finally:
        srv.close()
    assert health["ok"] is False and "302" in health["error"]
    assert not fake_server.requests  # the redirect target never saw the request or its Bearer token


def test_errors_never_carry_raw_exception_text():
    remote = _load("remote_llm")
    # A newline in the key makes http.client raise with the full header value in its message.
    client = remote.OpenAICompatibleLLM("http://127.0.0.1:9", "shared-llm", "k-sec\nret")
    client.api_key = "k-sec\nret"  # __init__ strips only the ends
    health = client.check_health()
    assert health["ok"] is False and "k-sec" not in health["error"]
    with pytest.raises(remote.RemoteLLMError) as info:
        client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert "k-sec" not in str(info.value) and info.value.__cause__ is None and info.value.__suppress_context__


def test_stream_cancel_is_seen_while_the_server_sends_only_comments():
    stop = threading.Event()

    def comments_forever(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.end_headers()
        try:
            while not stop.is_set():
                h.wfile.write(b": keep-alive\n\n")
                h.wfile.flush()
                stop.wait(0.05)
        except OSError:
            pass

    srv = _OneShotServer(comments_forever)
    cancel = threading.Event()
    try:
        client = _load("remote_llm").OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=30.0)
        gen = client.create_chat_completion(messages=[], stream=True, cancel_event=cancel)
        threading.Timer(0.3, cancel.set).start()
        done = threading.Event()
        threading.Thread(target=lambda: (list(gen), done.set()), daemon=True).start()
        assert done.wait(5), "the stream ignored cancel_event while only comments arrived"
    finally:
        stop.set()
        srv.close()


def test_a_late_recovery_probe_does_not_overwrite_a_replaced_client(fake_server):
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    asyncio.run(server._load_llm_model())
    old_client = server.llm_model
    asyncio.run(server._load_llm_model())  # reload replaces the client
    current_meta = server._llm_tool_capability_meta
    old_client.base_url = fake_server.url
    assert old_client.check_health()["ok"] is True  # fires the old client's recovery hook
    assert server._llm_tool_capability_meta is current_meta


def test_llm_request_keeps_conversation_history_with_a_remote_llm(fake_server):
    server = _remote_server(fake_server.url, runtime_mode="full")
    server_mod = _load("server")

    class _WS:
        async def send(self, *_):
            pass

    async def run():
        await server._load_llm_model()
        session = server_mod.SessionContext(call_id="c1")
        for text in ("My name is Ada.", "What is my name?"):
            await server._handle_llm_request(_WS(), session, {"text": text})

    asyncio.run(run())
    chats = [body for method, path, body, _ in fake_server.requests if path == "/v1/chat/completions" and not body.get("stream")]
    sent = [m["content"] for m in chats[-1]["messages"] if m["role"] != "system"]
    assert sent == ["My name is Ada.", "Hi.", "What is my name?"]


def test_startup_check_stops_its_heartbeat_when_the_remote_is_down():
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")

    async def run():
        await server._load_llm_model()
        before = {t for t in asyncio.all_tasks()}
        await server.run_startup_latency_check()
        await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t not in before and not t.done()]

    assert asyncio.run(run()) == []


def test_an_unset_model_is_discovered_before_inference_after_recovery(fake_server):
    client = _load("remote_llm").OpenAICompatibleLLM("http://127.0.0.1:9", "")
    assert client.check_health()["ok"] is False and client.model == ""
    client.base_url = fake_server.url  # the server is up now; no status poll has run
    client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert fake_server.requests[-1][2]["model"] == "shared-llm"

    configured = _load("remote_llm").OpenAICompatibleLLM(fake_server.url, "shared-llm")
    fake_server.requests.clear()
    configured.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert [r[0] for r in fake_server.requests] == ["POST"]  # a configured model needs no /models call


def test_streaming_turn_speaks_a_fallback_when_the_remote_is_down(monkeypatch):
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    server_mod = _load("server")
    sent, spoken, emitted = [], [], []

    class _WS:
        async def send(self, payload):
            sent.append(json.loads(payload))

    async def fake_tts(text, session):
        spoken.append(text)
        return b"audio"

    async def fake_emit(websocket, audio, session, request_id, **kwargs):
        emitted.append(audio)

    monkeypatch.setattr(server, "_process_session_tts", fake_tts)
    monkeypatch.setattr(server, "_emit_tts_audio", fake_emit)

    async def run():
        await server._load_llm_model()
        session = server_mod.SessionContext(call_id="c1")
        generation = server._start_output_generation(session)
        await server._process_full_pipeline_streaming(
            _WS(), session, None, [{"role": "user", "content": "hi"}], "hi", generation,
        )

    asyncio.run(run())
    fallback = "I'm here to help you. Could you please repeat that?"
    assert [m["text"] for m in sent if m.get("type") == "llm_response"] == [fallback]
    assert spoken == [fallback] and emitted == [b"audio"]


def test_fail_fast_aborts_startup_when_the_remote_is_down():
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full", fail_fast=True)
    with pytest.raises(RuntimeError, match="Remote LLM not ready"):
        asyncio.run(server._load_llm_model())


def test_prompt_trimming_keeps_the_newest_user_turn():
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    server_mod = _load("server")
    server.llm_context, server.llm_max_tokens = 512, 64
    server.llm_system_prompt = "word " * 240  # 1200 chars, over the 384-token history budget alone
    server.llm_voice_preamble = ""
    session = server_mod.SessionContext(call_id="c1")
    session.llm_messages = [{"role": "user", "content": "Earlier question."}, {"role": "assistant", "content": "Earlier answer."}]
    _, _, truncated, _, chat = server._prepare_llm_prompt(session, "My name is Ada.")
    assert truncated is True
    assert [m["content"] for m in chat if m["role"] != "system"] == ["My name is Ada."]
    assert session.llm_messages == [{"role": "user", "content": "My name is Ada."}]


def test_stale_streaming_turn_adds_no_fallback_to_history(monkeypatch):
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    server_mod = _load("server")

    class _Socket:
        async def send(self, payload):
            pass

    async def _tts(text, session):
        return b"x"

    monkeypatch.setattr(server, "_process_session_tts", _tts)

    async def _run():
        await server._load_llm_model()
        session = server_mod.SessionContext(call_id="c1")
        generation = server._start_output_generation(session)
        session.llm_messages = [{"role": "user", "content": "old"}]
        server._start_output_generation(session)  # the caller barged in: a newer turn exists
        session.llm_messages.append({"role": "user", "content": "new"})
        await server._process_full_pipeline_streaming(
            _Socket(), session, None, [{"role": "user", "content": "old"}], "old", generation
        )
        return session

    session = asyncio.run(_run())
    assert session.llm_messages[-1] == {"role": "user", "content": "new"}


def test_unknown_llm_backend_fails_config_instead_of_falling_back(monkeypatch):
    config = _load("config")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8081")
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai-compatible")  # typo: hyphen
    with pytest.raises(ValueError, match="LOCAL_LLM_BACKEND"):
        config.LocalAIConfig.from_env()
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "")
    assert config.LocalAIConfig.from_env().llm_backend == "llama_cpp"
    monkeypatch.setenv("LOCAL_LLM_BACKEND", " OpenAI_Compatible ")
    assert config.LocalAIConfig.from_env().llm_backend == "openai_compatible"


def test_oversized_remote_responses_are_refused(fake_server, monkeypatch):
    remote = _load("remote_llm")
    client = remote.OpenAICompatibleLLM(fake_server.url, "shared-llm")
    monkeypatch.setattr(remote, "MAX_JSON_BODY_BYTES", 16)
    with pytest.raises(remote.RemoteLLMError, match="too large"):
        client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert client.check_health() == {"ok": False, "error": "remote LLM /models failed: response too large"}
    monkeypatch.setattr(remote, "MAX_STREAM_LINE_BYTES", 16)
    with pytest.raises(remote.RemoteLLMError, match="line too long"):
        list(client.create_chat_completion(messages=[{"role": "user", "content": "hi"}], stream=True))


def test_an_overlong_newest_turn_keeps_its_tail_and_room_for_the_reply():
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full")
    server_mod = _load("server")
    server.llm_context, server.llm_max_tokens = 512, 64
    server.llm_system_prompt, server.llm_voice_preamble = "Be brief.", ""
    turn = " ".join(f"w{i}" for i in range(600)) + " so what is my balance"
    session = server_mod.SessionContext(call_id="c1")
    prompt, tokens, truncated, _, chat = server._prepare_llm_prompt(session, turn)
    assert truncated is True
    assert tokens + server.llm_max_tokens <= server.llm_context
    assert chat[0] == {"role": "system", "content": "Be brief."}
    assert chat[-1]["role"] == "user" and chat[-1]["content"].endswith("so what is my balance")
    assert turn.endswith(chat[-1]["content"]) and len(chat[-1]["content"]) < len(turn)

    # Even when the system prompt alone fills the budget, the reply keeps its room.
    server.llm_system_prompt = "rule " * 400
    session = server_mod.SessionContext(call_id="c2")
    _, tokens, _, _, chat = server._prepare_llm_prompt(session, turn)
    assert tokens + server.llm_max_tokens <= server.llm_context
    assert chat[-1]["content"].endswith("so what is my balance")


def test_local_prompt_that_fits_the_context_keeps_the_whole_turn():
    # llama.cpp shrinks max_tokens itself, so a prompt under n_ctx must not lose the caller's words.
    config_mod, server_mod = _load("config"), _load("server")
    server = server_mod.LocalAIServer(config_mod.LocalAIConfig(runtime_mode="full"))
    server.llm_context, server.llm_max_tokens = 768, 256
    server.llm_system_prompt = "word " * 440
    server.llm_voice_preamble = ""
    turn = "Hi, I would like to book a table for four people tomorrow at seven please"
    _, _, _, _, chat = server._prepare_llm_prompt(server_mod.SessionContext(call_id="c1"), turn)
    assert [m["content"] for m in chat if m["role"] == "user"] == [turn]


@pytest.mark.parametrize("ctx, ok", [("128", False), ("511", False), ("512", True)])
def test_remote_backend_needs_a_context_of_at_least_512(monkeypatch, ctx, ok):
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai_compatible")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8081")
    monkeypatch.setenv("LOCAL_LLM_CONTEXT", ctx)
    config = _load("config").LocalAIConfig
    if ok:
        assert config.from_env().llm_context == 512
    else:
        with pytest.raises(ValueError, match="at least 512"):
            config.from_env()


def test_local_backend_keeps_accepting_small_contexts(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_BACKEND", raising=False)
    monkeypatch.setenv("LOCAL_LLM_CONTEXT", "128")
    assert _load("config").LocalAIConfig.from_env().llm_context == 128


def test_whitespace_backend_means_llama_cpp(monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "   ")
    assert _load("config").LocalAIConfig.from_env().llm_backend == "llama_cpp"


_TRICKLE_CLOSED = threading.Event()


def _trickle(h, *, stream: bool):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream" if stream else "application/json")
    if not stream:
        h.send_header("Content-Length", "100000")
    h.end_headers()
    try:
        for _ in range(200):
            h.wfile.write(b": keep-alive\n" if stream else b" ")
            h.wfile.flush()
            time.sleep(0.05)
    except OSError:
        _TRICKLE_CLOSED.set()  # the client closed the response


def test_a_trickling_json_response_hits_the_total_deadline():
    remote = _load("remote_llm")
    srv = _OneShotServer(lambda h: _trickle(h, stream=False))
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=0.3)
        started = time.monotonic()
        with pytest.raises(remote.RemoteLLMError, match="timed out"):
            client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        assert client.check_health() == {"ok": False, "error": "remote LLM /models failed: timed out"}
        assert time.monotonic() - started < 1.0
        # The read itself stopped and closed the connection, so no worker keeps reading.
        assert _TRICKLE_CLOSED.wait(2)

        # Startup path: _connect_remote_llm returns within the deadline too.
        server = _remote_server(srv.url, runtime_mode="full", llm_infer_timeout_sec=0.3)
        started = time.monotonic()
        asyncio.run(server._load_llm_model())
        assert time.monotonic() - started < 1.0
        assert server.llm_model.health()["error"].endswith("timed out")
    finally:
        srv.close()


def _trickle_raw(h, head: bytes, drip: bytes):
    """Send `head` raw, then one byte of `drip` every 50 ms, never finishing the line."""
    try:
        h.wfile.write(head)
        h.wfile.flush()
        for _ in range(200):
            h.wfile.write(drip)
            h.wfile.flush()
            time.sleep(0.05)
    except OSError:
        pass
    h.close_connection = True


@pytest.mark.parametrize(
    "head, drip",
    [
        # chunked body: the chunk-size line never ends, so read1() blocks inside http.client
        (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n", b"0"),
        # headers never end
        (b"HTTP/1.1 200 OK\r\nX-Slow: ", b"a"),
    ],
    ids=["chunk-header", "headers"],
)
def test_reads_blocked_inside_http_client_still_hit_the_deadline(head, drip):
    remote = _load("remote_llm")
    srv = _OneShotServer(lambda h: _trickle_raw(h, head, drip))
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=0.3)
        started = time.monotonic()
        with pytest.raises(remote.RemoteLLMError, match="timed out"):
            client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        assert client.check_health()["error"] == "remote LLM /models failed: timed out"
        assert time.monotonic() - started < 1.0
    finally:
        srv.close()


def test_a_stream_line_that_never_ends_hits_the_idle_deadline():
    remote = _load("remote_llm")
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\ndata: "
    srv = _OneShotServer(lambda h: _trickle_raw(h, head, b"x"))
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=0.3)
        started = time.monotonic()
        with pytest.raises(remote.RemoteLLMError, match="timed out"):
            list(client.create_chat_completion(messages=[], stream=True))
        assert time.monotonic() - started < 1.0
    finally:
        srv.close()


def test_a_cancel_ends_a_stream_blocked_on_an_unfinished_line():
    remote = _load("remote_llm")
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\ndata: "
    srv = _OneShotServer(lambda h: _trickle_raw(h, head, b"x"))
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=5.0)
        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        started = time.monotonic()
        assert list(client.create_chat_completion(messages=[], stream=True, cancel_event=cancel)) == []
        assert time.monotonic() - started < 1.0
    finally:
        srv.close()


def test_a_cancel_before_the_response_headers_ends_quietly():
    remote = _load("remote_llm")
    srv = _OneShotServer(lambda h: _trickle_raw(h, b"", b"H"))  # status line never completes
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=5.0)
        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        started = time.monotonic()
        assert list(client.create_chat_completion(messages=[], stream=True, cancel_event=cancel)) == []
        assert time.monotonic() - started < 1.0
    finally:
        srv.close()


def test_a_model_switch_cannot_drop_a_remote_context_below_512(monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai_compatible")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8081")
    cfg = _load("config").LocalAIConfig.from_env()
    cp = _load("control_plane")
    with pytest.raises(ValueError, match="at least 512"):
        cp.apply_switch_model_request(cfg, {"llm_config": {"context": 256}})
    updated, _ = cp.apply_switch_model_request(cfg, {"llm_config": {"context": 4096}})
    assert updated.llm_context == 4096


def test_a_slow_stream_that_keeps_sending_data_is_not_cut():
    remote = _load("remote_llm")

    def respond(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.end_headers()
        for word in ["a", "b", "c", "d"]:
            h.wfile.write(b'data: {"choices": [{"delta": {"content": "' + word.encode() + b'"}}]}\n\n')
            h.wfile.flush()
            time.sleep(0.2)
        h.wfile.write(b"data: [DONE]\n\n")

    srv = _OneShotServer(respond)
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=0.3)
        chunks = list(client.create_chat_completion(messages=[], stream=True))
        assert "".join(c["choices"][0]["delta"]["content"] for c in chunks) == "abcd"
    finally:
        srv.close()


def test_a_stream_of_only_comments_ends_without_a_cancel():
    remote = _load("remote_llm")
    srv = _OneShotServer(lambda h: _trickle(h, stream=True))
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm", timeout_sec=0.3)
        started = time.monotonic()
        with pytest.raises(remote.RemoteLLMError, match="timed out"):
            list(client.create_chat_completion(messages=[], stream=True))
        assert time.monotonic() - started < 1.0
    finally:
        srv.close()


@pytest.mark.parametrize("payload", [b'{"error": {"message": "slot unavailable"}}', b'["not", "a", "chunk"]'])
def test_stream_error_or_non_object_chunks_raise(payload):
    remote = _load("remote_llm")

    def respond(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.end_headers()
        h.wfile.write(b"data: " + payload + b"\n\n")

    srv = _OneShotServer(respond)
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm")
        with pytest.raises(remote.RemoteLLMError, match="server error|invalid response"):
            list(client.create_chat_completion(messages=[], stream=True))
    finally:
        srv.close()


def test_stream_chunk_with_null_error_is_a_normal_chunk():
    remote = _load("remote_llm")

    def respond(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.end_headers()
        h.wfile.write(b'data: {"error": null, "choices": [{"delta": {"content": "Hi"}}]}\n\ndata: [DONE]\n\n')

    srv = _OneShotServer(respond)
    try:
        client = remote.OpenAICompatibleLLM(srv.url, "shared-llm")
        chunks = list(client.create_chat_completion(messages=[], stream=True))
        assert [c["choices"][0]["delta"]["content"] for c in chunks] == ["Hi"]
    finally:
        srv.close()


@pytest.mark.parametrize(
    "url",
    ["", "127.0.0.1:8081", "file:///etc/passwd", "http://user:pw-x@127.0.0.1:8081", "http://127.0.0.1:8081/?a=1", "http://:8081"],
)
def test_a_bad_remote_base_url_stops_startup_without_echoing_it(monkeypatch, url):
    config = _load("config")
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai_compatible")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", url)
    with pytest.raises(ValueError, match="LOCAL_LLM_BASE_URL") as info:
        config.LocalAIConfig.from_env()
    assert not url or url not in str(info.value)
    assert "pw-x" not in str(info.value)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8081", "https://llm.example.test/v1", "http://[::1]:8081/"])
def test_good_remote_base_urls_pass(monkeypatch, url):
    monkeypatch.setenv("LOCAL_LLM_BACKEND", "openai_compatible")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", url)
    assert _load("config").LocalAIConfig.from_env().llm_base_url == url


def test_a_malformed_url_keeps_the_remote_error_contract():
    remote = _load("remote_llm")
    client = remote.OpenAICompatibleLLM("no-scheme-host", "shared-llm")
    with pytest.raises(remote.RemoteLLMError) as info:
        client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert "no-scheme-host" not in str(info.value)


def test_an_http_error_response_is_closed(monkeypatch):
    import io
    import urllib.error

    remote = _load("remote_llm")
    fp = io.BytesIO(b"busy")

    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, fp)

    monkeypatch.setattr(remote._OPENER, "open", fail)
    client = remote.OpenAICompatibleLLM("http://127.0.0.1:9", "shared-llm")
    # Keep the error alive: its __context__ holds the HTTPError, so GC would not close it yet.
    with pytest.raises(remote.RemoteLLMError, match="HTTP 503") as info:
        client.create_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert info.value.__context__ is not None and fp.closed


def test_startup_skips_the_warmup_when_the_remote_is_down(monkeypatch, caplog):
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full", llm_context=1024)
    monkeypatch.setattr(server, "_load_stt_model", lambda: asyncio.sleep(0))
    monkeypatch.setattr(server, "_load_tts_model", lambda: asyncio.sleep(0))
    monkeypatch.setattr(server, "_presynthesize_fillers", lambda: asyncio.sleep(0))
    warmups = []

    async def warmup():
        warmups.append(1)

    monkeypatch.setattr(server, "run_startup_latency_check", warmup)
    with caplog.at_level("WARNING"):
        asyncio.run(server.initialize_models())
    assert warmups == []
    assert any("LOCAL_LLM_CONTEXT=1024" in r.getMessage() for r in caplog.records)


def test_a_large_output_limit_is_clamped_so_prompt_and_reply_fit():
    server = _remote_server("http://127.0.0.1:9", runtime_mode="full", llm_context=512, llm_max_tokens=448)
    server_mod = _load("server")
    asyncio.run(server._load_llm_model())
    server.llm_system_prompt, server.llm_voice_preamble = "Be brief.", ""
    turn = " ".join(f"w{i}" for i in range(100))
    _, tokens, _, _, chat = server._prepare_llm_prompt(server_mod.SessionContext(call_id="c1"), turn)
    assert server.llm_max_tokens < 448
    assert tokens + server.llm_max_tokens <= server.llm_context
    assert chat[-1]["role"] == "user" and turn.endswith(chat[-1]["content"]) and chat[-1]["content"].endswith("w99")
