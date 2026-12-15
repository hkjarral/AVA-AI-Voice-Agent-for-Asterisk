"""LOCAL_LLM_BACKEND=openai_compatible: Local AI Server uses an external LLM server."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def _remote_server(url: str, *, runtime_mode: str = "minimal", api_key: str = ""):
    config = _load("config")
    server_mod = _load("server")
    cfg = config.LocalAIConfig(
        runtime_mode=runtime_mode, llm_backend="openai_compatible", llm_base_url=url,
        llm_remote_model="shared-llm", llm_chat_format="auto", llm_api_key=api_key,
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
    assert server._llm_tool_capability_meta["source"] == "startup_probe"
    assert server.llm_model.on_recover is None


def test_remote_prompt_tokens_are_not_undercounted():
    server = _remote_server("http://127.0.0.1:9")
    schema = '{"type":"function","function":{"name":"transfer_call","parameters":{}}}'
    assert server._count_prompt_tokens(schema) >= len(schema) // 3
    assert server._count_prompt_tokens("one two three") == 4  # max(words=3, 13 chars // 3)
