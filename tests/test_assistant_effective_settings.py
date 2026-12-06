from types import SimpleNamespace

import pytest
from src.core.assistant_settings import effective_section


def test_runtime_projection_allows_actual_voice_settings_and_omits_secret_or_path():
    config = SimpleNamespace(vad=SimpleNamespace(webrtc_aggressiveness=2, unused_key="private"),
                             llm=SimpleNamespace(initial_greeting="hello", prompt="private", api_key="private"),
                             audio_transport="audiosocket")
    assert effective_section(config,"vad") == {"webrtc_aggressiveness":2}
    assert effective_section(config,"audio_transport") == {"mode":"audiosocket"}
    assert effective_section(config,"llm") == {"greeting_configured":True,"prompt_configured":True}
    with pytest.raises(ValueError):
        effective_section(config,"providers")


@pytest.mark.asyncio
async def test_section_requires_engine_auth_and_reports_the_running_state():
    from src.engine import Engine
    import json
    engine = SimpleNamespace(config=SimpleNamespace(audio_transport="audiosocket"),
                             _is_request_authorized=lambda request: request.headers.get("allow") == "ok",
                             _compute_config_state=lambda: {"disk_config_valid":True})
    request = SimpleNamespace(headers={}, query={"section":"audio_transport"})
    result = await Engine._config_state_handler(engine, request)
    assert result.status == 403
    request.headers = {"allow":"ok"}
    result = await Engine._config_state_handler(engine, request)
    assert json.loads(result.body) == {"section":"audio_transport","settings":{"mode":"audiosocket"}}
    request.query = {"section":"secret"}
    assert (await Engine._config_state_handler(engine, request)).status == 400
    request.query = {}
    assert json.loads((await Engine._config_state_handler(engine, request)).body) == {"disk_config_valid":True}


@pytest.mark.asyncio
@pytest.mark.parametrize(("section", "key", "expected"), [
    ("vad", "vad_mode", "provider"), ("barge_in", "min_ms", 325),
    ("streaming", "chunk_size_ms", 35), ("llm", "prompt_configured", True),
    ("audio_transport", "mode", "websocket"),
])
async def test_all_public_sections_roundtrip_real_running_config(section, key, expected):
    import json
    from src.config import BargeInConfig, LLMConfig, StreamingConfig, VADConfig
    from src.core.assistant_settings import public_settings
    from src.engine import Engine
    config = SimpleNamespace(vad=VADConfig(vad_mode="provider"), barge_in=BargeInConfig(min_ms=325),
                             streaming=StreamingConfig(chunk_size_ms=35),
                             llm=LLMConfig(prompt="private prompt"), audio_transport="websocket")
    engine = SimpleNamespace(config=config, _is_request_authorized=lambda request: True)
    request = SimpleNamespace(query={"section": section})
    response = await Engine._config_state_handler(engine, request)
    assert response.status == 200
    body = json.loads(response.body)
    assert body["settings"][key] == expected
    assert public_settings(section, body["settings"]) == body["settings"]
    assert "private prompt" not in str(body)
