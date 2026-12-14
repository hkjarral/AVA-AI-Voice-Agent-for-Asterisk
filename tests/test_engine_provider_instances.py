import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core.models import CallSession
from src.engine import Engine
from src.config import BargeInConfig, LLMConfig, LocalProviderConfig
from src.providers.local import LocalProvider


@pytest.mark.asyncio
async def test_deepgram_managed_reasoning_loads_without_global_openai_key():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(
        providers={"deepgram": {"enabled": True}},
        llm=LLMConfig(api_key=""),
        tools=None,
    )
    engine.providers = {}
    engine.provider_factories = {}
    engine.provider_kinds = {}
    engine.provider_alignment_issues = {}
    engine.session_store = SimpleNamespace()
    engine._audit_provider_config = lambda *_args: []
    engine._describe_provider_alignment = lambda *_args: []
    engine._build_deepgram_config = lambda *_args: {
        "api_key": "deepgram-secret",
    }

    await engine._load_providers()

    assert "deepgram" in engine.providers
    assert "deepgram" in engine.provider_factories
    assert engine.provider_kinds["deepgram"] == "deepgram"


@pytest.mark.asyncio
async def test_call_history_persists_provider_instance_key(monkeypatch):
    captured = {}

    class FakeCallHistoryStore:
        _enabled = True

        async def save(self, record, turns=None):
            captured["record"] = record
            return True

        async def get_by_call_id(self, call_id):
            return captured["record"]

    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store",
        lambda: FakeCallHistoryStore(),
    )

    engine = Engine.__new__(Engine)
    session = CallSession(
        call_id="call-1",
        caller_channel_id="call-1",
        provider_name="acme_google_live",
        provider_kind="google_live",
        start_time=datetime.now(timezone.utc),
        conversation_history=[{"role": "user", "content": "hello"}],
    )

    await engine._persist_call_history(session, "call-1")

    assert captured["record"].provider_name == "acme_google_live"


def test_provider_fallback_allowlist_matches_named_instance_by_kind():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"grok3": "grok"}

    assert engine._provider_fallback_is_allowed("grok3", {"grok"}) is True
    assert engine._provider_fallback_is_allowed("grok3", {"deepgram"}) is False
    assert engine._provider_fallback_is_allowed("grok3", set()) is True


def test_provider_event_barge_in_does_not_suppress_next_provider_response():
    cfg = SimpleNamespace(provider_output_suppress_ms=1200)

    assert (
        Engine._resolve_provider_output_suppress_ms(
            cfg,
            source="provider_event",
            provider_kind="elevenlabs_agent",
        )
        == 0
    )
    assert (
        Engine._resolve_provider_output_suppress_ms(
            cfg,
            source="local_vad_fallback",
            provider_kind="elevenlabs_agent",
        )
        == 1200
    )
    assert (
        Engine._resolve_provider_output_suppress_ms(
            cfg,
            source="local_vad_fallback",
            provider_kind="grok",
        )
        == 0
    )


@pytest.mark.asyncio
async def test_call_owned_local_provider_uses_terminal_close():
    engine = Engine.__new__(Engine)
    provider = LocalProvider(LocalProviderConfig(), on_event=None)
    provider.close = AsyncMock()
    provider.stop_session = AsyncMock()

    await engine._stop_call_provider_instance(CallSession("call-local", "call-local"), provider, "local")

    provider.close.assert_awaited_once_with()
    provider.stop_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_audiosocket_barge_in_is_caller_isolated_during_ava_playback():
    engine = Engine.__new__(Engine)
    engine.session_store = SimpleNamespace(
        list_playbacks_for_call=lambda _call_id: _async_result(["stream-1"])
    )
    session = SimpleNamespace(
        call_id="call-local",
        music_snoop_channel_id=None,
        vad_state={},
    )

    assert await engine._is_inbound_isolated_for_barge_in_fallback(
        session, source="audiosocket"
    )


@pytest.mark.asyncio
async def test_audiosocket_barge_in_isolation_fails_closed_with_bridge_moh():
    engine = Engine.__new__(Engine)
    engine.session_store = SimpleNamespace(
        list_playbacks_for_call=lambda _call_id: _async_result(["stream-1"])
    )
    session = SimpleNamespace(
        call_id="call-local",
        music_snoop_channel_id="bridge-moh:call-local",
        vad_state={},
    )

    assert not await engine._is_inbound_isolated_for_barge_in_fallback(
        session, source="audiosocket"
    )


async def _async_result(value):
    return value


@pytest.mark.asyncio
async def test_named_grok_instance_triggers_local_vad_fallback():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"grok3": "grok"}
    engine.config = SimpleNamespace(
        default_provider="grok",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=["grok"],
            energy_threshold=1000,
            min_ms=20,
            cooldown_ms=500,
        ),
    )
    engine.streaming_playback_manager = SimpleNamespace(is_stream_active=lambda call_id: True)
    engine.vad_manager = None
    applied = []

    async def apply(call_id, *, source, reason):
        applied.append((call_id, source, reason))

    engine._apply_barge_in_action = apply
    session = SimpleNamespace(
        call_id="call-grok3",
        provider_name="grok3",
        media_rx_confirmed=True,
        vad_state={},
        barge_in_candidate_ms=0,
        barge_start_ts=0.0,
        last_barge_in_ts=0.0,
    )

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="externalmedia",
    )

    assert applied == [("call-grok3", "local_vad_fallback", "grok3:externalmedia")]


@pytest.mark.asyncio
async def test_named_grok_instance_uses_scoped_short_fallback_threshold():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"grok3": "grok"}
    engine.config = SimpleNamespace(
        default_provider="grok",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=["grok"],
            provider_fallback_min_ms_by_provider={"grok": 120},
            energy_threshold=1000,
            min_ms=250,
            cooldown_ms=500,
        ),
    )
    engine.streaming_playback_manager = SimpleNamespace(
        is_stream_active=lambda _call_id: True
    )
    engine.vad_manager = None
    applied = []

    async def apply(call_id, *, source, reason):
        applied.append((call_id, source, reason))

    engine._apply_barge_in_action = apply
    session = SimpleNamespace(
        call_id="call-grok3-scoped-threshold",
        provider_name="grok3",
        media_rx_confirmed=True,
        vad_state={},
        barge_in_candidate_ms=0,
        barge_start_ts=0.0,
        last_barge_in_ts=0.0,
    )

    for _ in range(5):
        await engine._maybe_provider_barge_in_fallback(
            session,
            pcm16=b"\xff\x7f" * 160,
            pcm_rate_hz=16000,
            audiosocket_wire=None,
            source="externalmedia",
        )
    assert applied == []

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="externalmedia",
    )

    assert applied == [
        (
            "call-grok3-scoped-threshold",
            "local_vad_fallback",
            "grok3:externalmedia",
        )
    ]


@pytest.mark.parametrize("duration_ms", [39, 5001])
def test_provider_fallback_minimum_override_is_bounded(duration_ms):
    with pytest.raises(ValueError, match="between 40 and 5000 ms"):
        BargeInConfig(
            provider_fallback_min_ms_by_provider={"grok": duration_ms}
        )


@pytest.mark.asyncio
async def test_elevenlabs_audiosocket_uses_default_local_barge_in_fallback():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"elevenlabs_agent": "elevenlabs_agent"}
    defaults = BargeInConfig()
    assert "elevenlabs_agent" in defaults.provider_fallback_providers
    assert defaults.provider_fallback_min_ms_by_provider == {"grok": 120}
    engine.config = SimpleNamespace(
        default_provider="elevenlabs_agent",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=defaults.provider_fallback_providers,
            energy_threshold=1000,
            min_ms=20,
            cooldown_ms=500,
            initial_protection_ms=0,
            greeting_protection_ms=0,
        ),
    )
    engine.streaming_playback_manager = SimpleNamespace(
        is_stream_active=lambda _call_id: True
    )
    engine.session_store = SimpleNamespace(
        list_playbacks_for_call=lambda _call_id: _async_result(["stream-1"])
    )
    engine._call_providers = {}
    engine.vad_manager = None
    applied = []

    async def apply(call_id, *, source, reason):
        applied.append((call_id, source, reason))

    engine._apply_barge_in_action = apply
    session = SimpleNamespace(
        call_id="call-elevenlabs",
        provider_name="elevenlabs_agent",
        media_rx_confirmed=True,
        music_snoop_channel_id=None,
        conversation_state="active",
        tts_started_ts=0.0,
        vad_state={},
        barge_in_candidate_ms=0,
        barge_start_ts=0.0,
        last_barge_in_ts=0.0,
    )

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=8000,
        audiosocket_wire=b"\xff\x7f" * 160,
        source="audiosocket",
    )

    assert applied == [
        (
            "call-elevenlabs",
            "local_vad_fallback",
            "elevenlabs_agent:audiosocket",
        )
    ]


@pytest.mark.asyncio
async def test_provider_fallback_honors_greeting_protection_window():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"deepgram": "deepgram"}
    engine.config = SimpleNamespace(
        default_provider="deepgram",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=["deepgram"],
            energy_threshold=1000,
            min_ms=20,
            cooldown_ms=500,
            initial_protection_ms=200,
            greeting_protection_ms=5000,
        ),
    )
    engine.streaming_playback_manager = SimpleNamespace(
        is_stream_active=lambda _call_id: True
    )
    engine.vad_manager = None
    applied = []

    async def apply(call_id, *, source, reason):
        applied.append((call_id, source, reason))

    engine._apply_barge_in_action = apply
    session = SimpleNamespace(
        call_id="call-deepgram-greeting",
        provider_name="deepgram",
        media_rx_confirmed=True,
        conversation_state="greeting",
        tts_started_ts=time.time() - 0.5,
        vad_state={},
        barge_in_candidate_ms=80,
        barge_start_ts=time.time() - 0.1,
        last_barge_in_ts=0.0,
    )

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="externalmedia",
    )

    assert applied == []
    assert session.barge_in_candidate_ms == 0
    assert session.barge_start_ts == 0.0

    session.tts_started_ts = time.time() - 6.0
    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="externalmedia",
    )

    assert applied == [
        (
            "call-deepgram-greeting",
            "local_vad_fallback",
            "deepgram:externalmedia",
        )
    ]


@pytest.mark.asyncio
async def test_provider_fallback_does_not_interrupt_terminal_farewell():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"deepgram": "deepgram"}
    engine.config = SimpleNamespace(
        default_provider="deepgram",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=["deepgram"],
            energy_threshold=1000,
            min_ms=20,
            cooldown_ms=500,
        ),
    )
    engine._call_providers = {
        "call-deepgram-farewell": SimpleNamespace(terminal_output_protected=True)
    }
    engine.streaming_playback_manager = SimpleNamespace(
        is_stream_active=lambda _call_id: True
    )
    engine.vad_manager = None
    engine._apply_barge_in_action = AsyncMock()
    session = SimpleNamespace(
        call_id="call-deepgram-farewell",
        provider_name="deepgram",
        media_rx_confirmed=True,
        vad_state={},
        barge_in_candidate_ms=80,
        barge_start_ts=time.time() - 0.1,
        last_barge_in_ts=0.0,
    )

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="audiosocket",
    )

    engine._apply_barge_in_action.assert_not_awaited()
    assert session.barge_in_candidate_ms == 0
    assert session.barge_start_ts == 0.0
    assert (
        session.vad_state["provider_barge_in_protection"]["terminal_last_log_ts"]
        > 0.0
    )


@pytest.mark.asyncio
async def test_local_fallback_uses_normalized_energy_when_enhanced_vad_disagrees():
    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"local": "local"}
    engine.config = SimpleNamespace(
        default_provider="local",
        barge_in=SimpleNamespace(
            enabled=True,
            provider_fallback_enabled=True,
            provider_fallback_providers=["local"],
            energy_threshold=1000,
            min_ms=250,
            pipeline_min_ms=120,
            cooldown_ms=500,
        ),
    )
    engine.streaming_playback_manager = SimpleNamespace(is_stream_active=lambda _call_id: True)
    engine.vad_manager = object()
    engine._run_enhanced_vad_pcm16 = lambda *_args, **_kwargs: _async_result(
        SimpleNamespace(
            energy_level=0,
            is_speech=False,
            confidence=0.0,
            webrtc_result=False,
            frame_duration_ms=20,
        )
    )
    applied = []

    async def apply(call_id, *, source, reason):
        applied.append((call_id, source, reason))

    engine._apply_barge_in_action = apply
    session = SimpleNamespace(
        call_id="call-local-energy",
        provider_name="local",
        media_rx_confirmed=True,
        vad_state={},
        barge_in_candidate_ms=0,
        barge_start_ts=0.0,
        last_barge_in_ts=0.0,
    )

    for _ in range(5):
        await engine._maybe_provider_barge_in_fallback(
            session,
            pcm16=b"\xff\x7f" * 160,
            pcm_rate_hz=16000,
            audiosocket_wire=None,
            source="externalmedia",
        )
    assert applied == []

    await engine._maybe_provider_barge_in_fallback(
        session,
        pcm16=b"\xff\x7f" * 160,
        pcm_rate_hz=16000,
        audiosocket_wire=None,
        source="externalmedia",
    )

    assert applied == [
        ("call-local-energy", "local_vad_fallback", "local:externalmedia")
    ]


def test_named_grok_instance_inherits_base_runtime_config():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(
        providers={
            "grok": {
                "api_key": "base-key",
                "speed": 1.25,
                "language_hint": "ja",
                "voice": "ara",
                "turn_detection": {
                    "type": "server_vad",
                    "silence_duration_ms": 1000,
                    "prefix_padding_ms": 300,
                    "threshold": 0.5,
                },
            }
        },
        llm=SimpleNamespace(prompt="fallback prompt", initial_greeting="fallback greeting"),
    )

    cfg = engine._build_grok_config(
        {
            "type": "grok",
            "api_key": "instance-key",
            "display_name": "Grok Three",
            "language_hint": "es-MX",
        },
        "grok3",
    )

    assert cfg is not None
    assert cfg.api_key == "instance-key"
    assert cfg.voice == "ara"
    assert cfg.turn_detection is not None
    assert cfg.turn_detection.silence_duration_ms == 1000
    assert cfg.turn_detection.prefix_padding_ms == 300
    assert cfg.display_name == "Grok Three"
    assert cfg.speed == 1.25
    assert cfg.language_hint == "es-MX"


@pytest.mark.parametrize("base_instance,expected", [(True, 1.15), (False, None)])
def test_named_grok_speed_null_in_local_override(base_instance, expected):
    from src.config.loaders import deep_merge_dicts

    base = {"grok": {"speed": 1.15}}
    if base_instance:
        base["sales"] = {"type": "grok", "speed": 1.3}
    providers = deep_merge_dicts(base, {"sales": {"type": "grok", "speed": None}})
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(providers=providers, llm=LLMConfig())
    cfg = engine._build_grok_config(providers["sales"], "sales")
    assert cfg is not None
    assert cfg.speed == expected
