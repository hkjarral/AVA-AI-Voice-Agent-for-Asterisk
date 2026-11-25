"""Actual adapter calls and structlog events, with only synthetic transports."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
import pytest
from structlog.testing import capture_logs

PRIVATE = "SYNTHETIC PRIVATE ANSWER: example reference passage."


class Reply:
    status = 200

    async def text(self):
        return json.dumps(self.body)

    async def json(self):
        return self.body

    def raise_for_status(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class Session:
    closed = False

    def __init__(self, body):
        self.reply = Reply()
        self.reply.body = body

    def post(self, *args, **kwargs):
        return self.reply

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,tools",
    [
        ("minimax", True),
        ("minimax", False),
        ("ollama", False),
        ("telnyx", False),
        ("telnyx", True),
        ("openai", False),
        ("openai", True),
        ("realtime", False),
        ("google", False),
        ("google_empty", False),
        ("local", False),
    ],
)
async def test_response_metadata_at_info_content_only_at_debug(
    kind, tools, monkeypatch
):
    from tests.test_pipeline_openai_adapters import _build_app_config
    from src.config import OpenAIProviderConfig, TelnyxLLMProviderConfig

    body = {"choices": [{"message": {"content": PRIVATE}}]}
    if tools:
        body["choices"][0]["message"]["tool_calls"] = [
            {
                "id": "fixture-tool",
                "type": "function",
                "function": {"name": "hangup_call", "arguments": "{}"},
            }
        ]
    if kind == "minimax":
        from tests.test_pipeline_minimax_adapter import (
            _build_app_config as minimax_config,
            _FakeSession,
        )
        from src.config import MiniMaxLLMProviderConfig
        from src.pipelines.minimax import MiniMaxLLMAdapter

        config = minimax_config()
        session = _FakeSession(json.dumps(body).encode())
        adapter = MiniMaxLLMAdapter(
            "minimax_llm",
            config,
            MiniMaxLLMProviderConfig(**config.providers["minimax_llm"]),
            {},
            session_factory=lambda: session,
        )
        await adapter.start()
    elif kind == "ollama":
        from src.pipelines.ollama import OllamaLLMAdapter

        adapter = OllamaLLMAdapter(Obj())
        adapter._session = Session({"message": {"content": PRIVATE}})
    elif kind in {"openai", "realtime"}:
        from src.pipelines.openai import OpenAILLMAdapter

        adapter = OpenAILLMAdapter(
            "fixture",
            _build_app_config(),
            OpenAIProviderConfig(api_key="synthetic"),
            {},
        )
        adapter._session = Session(body)
    elif kind == "telnyx":
        from src.pipelines.telnyx import TelnyxLLMAdapter

        adapter = TelnyxLLMAdapter(
            "fixture",
            _build_app_config(),
            TelnyxLLMProviderConfig(api_key="synthetic"),
            {},
        )
        adapter._session = Session(body)
        adapter._maybe_resolve_model_id = AsyncMock(return_value="fixture-model")
    elif kind in {"google", "google_empty"}:
        from src.pipelines.google import GoogleLLMAdapter

        adapter = GoogleLLMAdapter.__new__(GoogleLLMAdapter)
        adapter._session = Session(
            {
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": PRIVATE}]}}
                ]
            }
        )
        if kind == "google_empty":
            adapter._session.reply.body["candidates"][0]["finishReason"] = "SAFETY"
        adapter._ensure_session = AsyncMock()
        adapter._compose_options = lambda _: {
            "model": "fixture-model",
            "timeout_sec": 1,
        }
        adapter._credential_manager = Obj(build_auth=AsyncMock(return_value=({}, {})))
        adapter._auth_scopes = []
        adapter._build_payload = lambda *a: {"generationConfig": {}}
        adapter._normalize_generation_config = lambda *a: None
        adapter._provider_defaults = Obj(llm_base_url="http://fixture.invalid")
    else:
        from src.pipelines.local import LocalLLMAdapter

        adapter = LocalLLMAdapter.__new__(LocalLLMAdapter)
        adapter.component_key = "fixture"
        adapter._sessions = {"fixture-call": Obj()}
        adapter._ensure_session = AsyncMock(return_value=Obj())
        adapter._compose_options = lambda _: {"response_timeout_sec": 1}
        adapter._send_json_with_retry = AsyncMock()
        adapter._recv_any = AsyncMock(
            return_value=("json", {"type": "llm_response", "text": PRIVATE})
        )
    with capture_logs() as events:
        if kind == "realtime":
            from src.pipelines import openai

            ws = Obj(
                send=AsyncMock(),
                recv=AsyncMock(
                    side_effect=[
                        json.dumps(
                            {"type": "response.output_text.delta", "delta": PRIVATE}
                        ),
                        json.dumps({"type": "response.output_text.done"}),
                    ]
                ),
                close=AsyncMock(),
            )
            monkeypatch.setattr(
                openai.websockets, "connect", AsyncMock(return_value=ws)
            )
            result = await adapter._generate_realtime(
                "fixture-call", "Synthetic question", {}, adapter._compose_options({})
            )
        else:
            result = await adapter.generate(
                "fixture-call", "Synthetic question", {}, {}
            )
    expected = "" if kind == "google_empty" else PRIVATE
    assert (result if isinstance(result, str) else result.text) == expected
    info = [e for e in events if e["log_level"] not in {"debug"}]
    assert "SYNTHETIC PRIVATE" not in json.dumps(info)
    assert any(
        e.get("response_length") == len(expected) and e.get("call_id") == "fixture-call"
        for e in info
    )
    assert PRIVATE in json.dumps([e for e in events if e["log_level"] == "debug"])


def test_pipeline_tts_previews_are_only_emitted_at_debug():
    pipelines = Path(__file__).resolve().parents[1] / "src" / "pipelines"
    violations = []
    for file in sorted(pipelines.glob("*.py")):
        for node in ast.walk(ast.parse(file.read_text())):
            if not isinstance(node, ast.Call) or not isinstance(
                node.func, ast.Attribute
            ):
                continue
            if node.func.attr in {"info", "warning", "error", "critical", "exception"}:
                if any(field.arg == "text_preview" for field in node.keywords):
                    violations.append(f"{file.name}:{node.lineno}")
    assert not violations, violations


def test_speech_and_prompt_previews_stay_out_of_routine_and_warning_logs():
    fields = {"preview", "transcript_preview", "dropped_preview", "user_preview", "prompt_preview",
              "text_preview", "greeting_preview", "farewell_preview", "buffer_preview", "message_preview"}
    source = Path(__file__).resolve().parents[1] / "src"
    violations = []
    for file in sorted(source.rglob("*.py")):
        code = file.read_text()
        if "preview" not in code:
            continue
        for node in ast.walk(ast.parse(code)):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr in {"info", "warning", "error", "critical", "exception"}:
                if any(field.arg in fields for field in node.keywords):
                    violations.append(f"{file.relative_to(source)}:{node.lineno}")
    assert not violations, violations
