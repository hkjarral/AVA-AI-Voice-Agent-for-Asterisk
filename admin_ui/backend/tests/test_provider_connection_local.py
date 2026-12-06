import json
import sys
from pathlib import Path

import pytest
import websockets

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from api import config  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_unsaved_local_provider_forms(tmp_path, monkeypatch):
    # These tests verify unsaved Local AI forms. A shipped provider with the
    # same name may bind its credential to a different environment-backed URL.
    base = tmp_path / "base.yaml"
    base.write_text("providers: {}\n")
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))


class _FakeLocalAIWebSocket:
    def __init__(self, sent_messages, status_payload, auth_status="ok"):
        self._sent_messages = sent_messages
        self._status_payload = status_payload
        self._auth_status = auth_status
        self._last_message_type = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send(self, raw):
        message = json.loads(raw)
        self._sent_messages.append(message)
        self._last_message_type = message.get("type")

    async def recv(self):
        if self._last_message_type == "auth":
            return json.dumps({"type": "auth_response", "status": self._auth_status})
        return json.dumps(self._status_payload)


def _status_payload(*, stt_loaded=True, llm_loaded=False, tts_loaded=True):
    return {
        "type": "status_response",
        "status": "ok",
        "stt_backend": "vosk",
        "tts_backend": "kokoro",
        "models": {
            "stt": {"loaded": stt_loaded},
            "llm": {"loaded": llm_loaded, "path": None},
            "tts": {"loaded": tts_loaded},
        },
    }


def _connect_factory(sent_messages, status_payload, auth_status="ok"):
    class _connect(_FakeLocalAIWebSocket):
        def __init__(self,*_args,**_kwargs):
            super().__init__(sent_messages,status_payload,auth_status)

    return _connect


@pytest.mark.asyncio
async def test_local_validation_refuses_redirect_before_sending_auth(monkeypatch,tmp_path):
    sent=[]
    class Redirect(_FakeLocalAIWebSocket):
        def __init__(self,*args,**kwargs): super().__init__(sent,_status_payload())
        async def __aenter__(self):
            error=RuntimeError('Synthetic redirect')
            assert self.process_redirect(error) is error
            raise error
    monkeypatch.setattr(websockets,'connect',Redirect)
    monkeypatch.setattr(config.settings,'ENV_PATH',str(tmp_path/'.env'))
    result=await config.test_provider_connection(config.ProviderTestRequest(name='local',config={
        'type':'local','ws_url':'ws://127.0.0.1:8765','auth_token':'synthetic-private'}))
    assert not result['success'] and not sent


@pytest.mark.asyncio
async def test_local_provider_authenticates_before_status(monkeypatch, tmp_path):
    sent_messages = []
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setenv("LOCAL_WS_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(
        websockets,
        "connect",
        _connect_factory(sent_messages, _status_payload()),
    )

    result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local_stt",
            config={
                "type": "local",
                "capabilities": ["stt"],
                "auth_token": "${LOCAL_WS_AUTH_TOKEN:-}",
                "ws_url": "ws://127.0.0.1:8765",
            },
        )
    )

    assert result["success"] is True
    assert sent_messages == [
        {"type": "auth", "auth_token": "test-secret"},
        {"type": "status"},
    ]


@pytest.mark.asyncio
async def test_local_provider_uses_process_env_when_auth_token_omitted(monkeypatch, tmp_path):
    sent_messages = []
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setenv("LOCAL_WS_AUTH_TOKEN", "process-secret")
    monkeypatch.setattr(
        websockets,
        "connect",
        _connect_factory(sent_messages, _status_payload()),
    )

    result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local_stt",
            config={
                "type": "local",
                "capabilities": ["stt"],
                "ws_url": "ws://127.0.0.1:8765",
            },
        )
    )

    assert result["success"] is True
    assert sent_messages == [
        {"type": "auth", "auth_token": "process-secret"},
        {"type": "status"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "auth_reference",
    ["${LOCAL_WS_AUTH_TOKEN:-}", "${LOCAL_WS_AUTH_TOKEN:=}"],
)
async def test_local_provider_unset_empty_default_skips_auth(
    monkeypatch, tmp_path, auth_reference
):
    sent_messages = []
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.delenv("LOCAL_WS_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(
        websockets,
        "connect",
        _connect_factory(sent_messages, _status_payload()),
    )

    result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local_stt",
            config={
                "type": "local",
                "capabilities": ["stt"],
                "auth_token": auth_reference,
                "ws_url": "ws://127.0.0.1:8765",
            },
        )
    )

    assert result["success"] is True
    assert sent_messages == [{"type": "status"}]


@pytest.mark.asyncio
async def test_local_provider_requires_only_declared_capabilities(monkeypatch, tmp_path):
    sent_messages = []
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.delenv("LOCAL_WS_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(
        websockets,
        "connect",
        _connect_factory(sent_messages, _status_payload()),
    )

    modular_result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local_tts",
            config={
                "type": "local",
                "capabilities": ["tts"],
                "ws_url": "ws://127.0.0.1:8765",
            },
        )
    )
    full_result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local",
            config={
                "type": "full",
                "capabilities": ["stt", "llm", "tts"],
                "ws_url": "ws://127.0.0.1:8765",
            },
        )
    )

    assert modular_result["success"] is True
    assert full_result["success"] is False
    assert sent_messages == [{"type": "status"}, {"type": "status"}]


@pytest.mark.asyncio
async def test_local_provider_stops_after_failed_auth_without_host_fallback(
    monkeypatch, tmp_path
):
    sent_messages = []
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setenv("LOCAL_WS_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(
        websockets,
        "connect",
        _connect_factory(sent_messages, _status_payload(), auth_status="error"),
    )

    result = await config.test_provider_connection(
        config.ProviderTestRequest(
            name="local_stt",
            config={
                "type": "local",
                "capabilities": ["stt"],
                "auth_token": "${LOCAL_WS_AUTH_TOKEN:-}",
                "ws_url": "ws://local_ai_server:8765",
            },
        )
    )

    assert result["success"] is False
    assert "test-secret" not in result["message"]
    assert sent_messages == [{"type": "auth", "auth_token": "test-secret"}]


@pytest.mark.parametrize("field,fallback", [("base_url", False), ("ws_url", True)])
def test_saved_websocket_probe_reports_only_readiness(monkeypatch, field, fallback):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from secrets import token_hex
    import yaml

    private = "local_ai_server-" + token_hex()
    url = f"ws://fixture:{private}@local_ai_server:8765/runtime?tenant={private}"
    saved = {"type": "local", field: url, "capabilities": ["stt"]}
    Path(config.settings.CONFIG_PATH).write_text(yaml.safe_dump({"providers": {"local_stt": saved}}))
    monkeypatch.setattr(config.settings, "ENV_PATH", str(Path(config.settings.CONFIG_PATH).with_suffix(".env")))
    monkeypatch.delenv("LOCAL_WS_AUTH_TOKEN", raising=False)
    payload = {**_status_payload(), "stt_backend": private}
    attempts = []

    class connect(_FakeLocalAIWebSocket):
        def __init__(self,target,**_kwargs):
            attempts.append(target)
            if fallback and len(attempts)==1:
                raise OSError("unavailable")
            super().__init__([],payload)

    monkeypatch.setattr(websockets, "connect", connect)
    app = FastAPI()
    app.include_router(config.router, prefix="/config")
    client = TestClient(app)
    read = client.get("/config")
    assert read.status_code == 200 and private not in read.text
    response = client.post("/config/providers/test", json={"name": "local_stt", "config": read.json()["providers"]["local_stt"]})
    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "Local AI Server connected. STT: loaded | LLM: not loaded | TTS: loaded"}
    assert attempts == ([url, url.replace("@local_ai_server:", "@127.0.0.1:")] if fallback else [url])
