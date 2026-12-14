from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.ari_client import ARIClient
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.engine import Engine


def test_connection_audio_uri_normalization():
    """Only supported Asterisk-local connection media URIs are accepted."""
    assert Engine._normalize_connection_audio_uri("tone:ring") == "tone:ring"
    assert Engine._normalize_connection_audio_uri("tone:ring;tonezone=fr") == "tone:ring;tonezone=fr"
    assert Engine._normalize_connection_audio_uri("custom/please-wait") == "sound:custom/please-wait"
    assert Engine._normalize_connection_audio_uri("file:/tmp/not-allowed.wav") is None
    assert Engine._normalize_connection_audio_uri("sound:https://example.test/ring.wav") is None
    assert Engine._normalize_connection_audio_uri("") is None


@pytest.mark.asyncio
async def test_connection_audio_starts_on_caller_channel_and_stops_idempotently():
    """Connection audio targets only the caller and duplicate stops are harmless."""
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(
        play_media_on_channel_with_id=AsyncMock(return_value=True),
        stop_playback=AsyncMock(return_value=True),
    )
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-527", caller_channel_id="caller-527")

    await engine._start_connection_audio(session, "tone:ring")

    assert session.connection_audio_playback_id
    assert session.connection_audio_media_uri == "tone:ring"
    assert session.connection_audio_started_ts > 0
    engine.ari_client.play_media_on_channel_with_id.assert_awaited_once_with(
        "caller-527", "tone:ring", session.connection_audio_playback_id
    )

    playback_id = session.connection_audio_playback_id
    await engine._stop_connection_audio(session, reason="first-provider-audio")
    await engine._stop_connection_audio(session, reason="duplicate-first-audio")

    engine.ari_client.stop_playback.assert_awaited_once_with(playback_id)
    assert session.connection_audio_playback_id is None
    assert session.connection_audio_media_uri is None


@pytest.mark.asyncio
async def test_connection_audio_stop_failure_retains_state_for_cleanup_retry():
    """An unconfirmed ARI stop retains playback state until a retry succeeds."""
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(
        stop_playback=AsyncMock(side_effect=[False, True])
    )
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-stop-failed", caller_channel_id="caller-stop-failed")
    session.connection_audio_playback_id = "connection-audio-stop-failed"
    session.connection_audio_media_uri = "tone:ring"
    session.connection_audio_started_ts = 123.0

    with patch("src.engine.logger.warning") as warning:
        await engine._stop_connection_audio(session, reason="test-stop-failure")

    warning.assert_called_once()
    assert warning.call_args.args[0] == "Connection audio stop was not confirmed"
    assert session.connection_audio_playback_id == "connection-audio-stop-failed"
    assert session.connection_audio_media_uri == "tone:ring"
    assert session.connection_audio_started_ts == 123.0
    engine._save_session.assert_not_awaited()

    await engine._stop_connection_audio(session, reason="call-cleanup-retry")

    assert engine.ari_client.stop_playback.await_count == 2
    assert session.connection_audio_playback_id is None
    assert session.connection_audio_media_uri is None
    assert session.connection_audio_started_ts == 0.0
    engine._save_session.assert_awaited_once_with(session, require_current=True)


@pytest.mark.asyncio
async def test_ari_stop_playback_treats_missing_playback_as_success():
    """ARI 404 is a benign idempotent stop while other statuses remain failures."""
    client = ARIClient.__new__(ARIClient)
    client.send_command = AsyncMock(return_value={"status": 404, "reason": "not found"})

    assert await client.stop_playback("already-gone") is True
    client.send_command.assert_awaited_once_with(
        "DELETE", "playbacks/already-gone", tolerate_statuses=[404]
    )

    client.send_command.reset_mock()
    client.send_command.return_value = {"status": 503, "reason": "backend unavailable"}
    assert await client.stop_playback("still-running") is False


@pytest.mark.asyncio
async def test_pipeline_context_starts_connection_audio_before_provider_lookup_returns():
    """Pipeline calls start ringback before monolithic provider lookup can return."""
    context = SimpleNamespace(
        provider="local_hybrid",
        connection_audio="tone:ring",
        no_input=None,
        email_recipient=None,
        email_from=None,
        email_enabled=None,
    )

    class Orchestrator:
        agent_store = SimpleNamespace(default_slug=lambda: None)

        def get_context_config(self, name, routing_method=None):
            """Resolve the one agent context used by this isolated lifecycle test."""
            return context if name == "sales" else None

    class ARI:
        play_media_on_channel_with_id = AsyncMock(return_value=True)

        async def send_command(self, method, path, params=None, tolerate_statuses=None):
            """Return the dialplan agent selector without requiring a live ARI server."""
            if params and params.get("variable") == "AI_AGENT":
                return {"value": "sales"}
            return {"value": ""}

    engine = Engine.__new__(Engine)
    engine.ari_client = ARI()
    engine.transport_orchestrator = Orchestrator()
    engine.providers = {}  # Pipeline components are not monolithic providers.
    engine.config = SimpleNamespace(default_provider="local_hybrid")
    engine.no_input_watchdog = None
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-pipeline-527", caller_channel_id="caller-pipeline-527")

    await Engine._resolve_audio_profile(engine, session, session.caller_channel_id)

    engine.ari_client.play_media_on_channel_with_id.assert_awaited_once()
    assert session.connection_audio_media_uri == "tone:ring"
    assert session.connection_audio_playback_id


@pytest.mark.asyncio
async def test_pipeline_agent_resolves_audio_profile_without_monolithic_provider():
    """A pipeline-only Agent still applies its selected per-Agent audio profile."""
    context = SimpleNamespace(
        provider="",
        pipeline="local_hybrid",
        profile="telephony_ulaw_8k",
        connection_audio=None,
        no_input=None,
        email_recipient=None,
        email_from=None,
        email_enabled=None,
        greeting=None,
        prompt=None,
        background_music=None,
    )
    transport = SimpleNamespace(
        profile_name="telephony_ulaw_8k",
        wire_encoding="ulaw",
        wire_sample_rate=8000,
        chunk_ms=20,
        idle_cutoff_ms=1200,
        context="sales",
    )

    class Orchestrator:
        agent_store = SimpleNamespace(default_slug=lambda: None)

        def __init__(self):
            self.resolve_transport = MagicMock(return_value=transport)

        def get_context_config(self, name, routing_method=None):
            return context if name == "sales" else None

    class ARI:
        async def send_command(self, method, path, params=None, tolerate_statuses=None):
            if params and params.get("variable") == "AI_AGENT":
                return {"value": "sales"}
            return {"value": ""}

    engine = Engine.__new__(Engine)
    engine.ari_client = ARI()
    engine.transport_orchestrator = Orchestrator()
    engine.providers = {}
    engine.config = SimpleNamespace(default_provider="local_hybrid")
    engine.streaming_playback_manager = SimpleNamespace()
    engine.no_input_watchdog = None
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-pipeline-profile", caller_channel_id="caller")

    await Engine._resolve_audio_profile(engine, session, session.caller_channel_id)

    assert session.transport_profile is transport
    engine.transport_orchestrator.resolve_transport.assert_called_once_with(
        provider_name="local_hybrid",
        provider_caps=None,
        channel_vars={"AI_AGENT": "sales"},
        provider_config=None,
        resolved_context="sales",
        routing_method="ai_agent",
    )
    assert session.provider_overrides["target_encoding"] == "ulaw"
    assert session.provider_overrides["target_sample_rate_hz"] == 8000


@pytest.mark.asyncio
async def test_dialplan_pipeline_override_keeps_agent_audio_profile():
    """AI_PROVIDER=<pipeline> must not bypass the selected Agent profile."""
    context = SimpleNamespace(
        provider="local",
        pipeline=None,
        profile="wideband_pcm_16k",
        connection_audio=None,
        no_input=None,
        email_recipient=None,
        email_from=None,
        email_enabled=None,
        greeting=None,
        prompt=None,
        background_music=None,
    )
    transport = SimpleNamespace(
        profile_name="wideband_pcm_16k",
        wire_encoding="slin16",
        wire_sample_rate=16000,
        chunk_ms=20,
        idle_cutoff_ms=1200,
        context="sales",
    )

    class Orchestrator:
        agent_store = SimpleNamespace(default_slug=lambda: None)

        def __init__(self):
            self.resolve_transport = MagicMock(return_value=transport)

        def get_context_config(self, name, routing_method=None):
            return context if name == "sales" else None

    class ARI:
        asterisk_version = "20.17.0"

        async def send_command(self, method, path, params=None, tolerate_statuses=None):
            variable = (params or {}).get("variable")
            if variable == "AI_AGENT":
                return {"value": "sales"}
            if variable == "AI_PROVIDER":
                return {"value": "hybrid_elevenlabs"}
            return {"value": ""}

    engine = Engine.__new__(Engine)
    engine.ari_client = ARI()
    engine.transport_orchestrator = Orchestrator()
    engine.providers = {"local": object()}
    engine.config = SimpleNamespace(
        default_provider="local",
        pipelines={"hybrid_elevenlabs": object()},
        audio_transport="audiosocket",
    )
    engine.streaming_playback_manager = SimpleNamespace()
    engine.no_input_watchdog = None
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-pipeline-override", caller_channel_id="caller")

    await Engine._resolve_audio_profile(engine, session, session.caller_channel_id)

    assert session.transport_profile is transport
    engine.transport_orchestrator.resolve_transport.assert_called_once_with(
        provider_name="hybrid_elevenlabs",
        provider_caps=None,
        channel_vars={
            "AI_PROVIDER": "hybrid_elevenlabs",
            "AI_AGENT": "sales",
        },
        provider_config=None,
        resolved_context="sales",
        routing_method="ai_agent",
    )
    assert session.provider_overrides["target_encoding"] == "slin16"
    assert session.provider_overrides["target_sample_rate_hz"] == 16000


@pytest.mark.asyncio
async def test_explicit_provider_wins_over_pipeline_only_agent_context():
    """AI_PROVIDER=<provider> must not be replaced by the Agent's pipeline."""
    context = SimpleNamespace(
        provider="",
        pipeline="hybrid_elevenlabs",
        profile="telephony_ulaw_8k",
        connection_audio=None,
        no_input=None,
        email_recipient=None,
        email_from=None,
        email_enabled=None,
        greeting=None,
        prompt=None,
        background_music=None,
    )
    transport = SimpleNamespace(
        profile_name="telephony_ulaw_8k",
        wire_encoding="ulaw",
        wire_sample_rate=8000,
        provider_input_encoding="ulaw",
        provider_input_sample_rate=8000,
        provider_output_encoding="ulaw",
        provider_output_sample_rate=8000,
        chunk_ms=20,
        idle_cutoff_ms=1200,
        context="sales",
    )
    capabilities = object()
    provider_config = SimpleNamespace(name="google-live-config")
    provider = SimpleNamespace(
        config=provider_config,
        get_capabilities=MagicMock(return_value=capabilities),
    )

    class Orchestrator:
        agent_store = SimpleNamespace(default_slug=lambda: None)

        def __init__(self):
            self.resolve_transport = MagicMock(return_value=transport)

        def get_context_config(self, name, routing_method=None):
            return context if name == "sales" else None

    class ARI:
        async def send_command(self, method, path, params=None, tolerate_statuses=None):
            variable = (params or {}).get("variable")
            if variable == "AI_AGENT":
                return {"value": "sales"}
            if variable == "AI_PROVIDER":
                return {"value": "google_live"}
            return {"value": ""}

    engine = Engine.__new__(Engine)
    engine.ari_client = ARI()
    engine.transport_orchestrator = Orchestrator()
    engine.providers = {"google_live": provider}
    engine.config = SimpleNamespace(
        default_provider="local",
        pipelines={"hybrid_elevenlabs": object()},
        audio_transport="audiosocket",
    )
    engine.streaming_playback_manager = SimpleNamespace()
    engine.no_input_watchdog = None
    engine._save_session = AsyncMock()
    session = CallSession(call_id="call-explicit-provider", caller_channel_id="caller")

    await Engine._resolve_audio_profile(engine, session, session.caller_channel_id)

    assert session.provider_name == "google_live"
    engine.transport_orchestrator.resolve_transport.assert_called_once_with(
        provider_name="google_live",
        provider_caps=capabilities,
        channel_vars={
            "AI_PROVIDER": "google_live",
            "AI_AGENT": "sales",
        },
        provider_config=provider_config,
        resolved_context="sales",
        routing_method="ai_agent",
    )


@pytest.mark.asyncio
async def test_first_provider_audio_stops_connection_audio_before_playback_work():
    """The first accepted provider chunk stops ringback before playback begins."""
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._stop_connection_audio = AsyncMock()
    session = CallSession(call_id="call-first-audio", caller_channel_id="caller-first-audio")
    await engine.session_store.upsert_call(session)

    # The remainder of the large provider event handler may need initialized
    # runtime collaborators; its outer safety guard intentionally contains that
    # failure. This assertion isolates the #527 handoff hook itself.
    await engine.on_provider_event(
        {"type": "AgentAudio", "call_id": session.call_id, "data": b"\x00\x01"}
    )

    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="first-provider-audio"
    )


@pytest.mark.asyncio
async def test_external_media_attach_failure_stops_connection_audio():
    """A failed ExternalMedia bridge attachment cannot leave ringback running."""
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="call-external", caller_channel_id="caller-external")
    session.bridge_id = "bridge-external"
    engine._attended_transfer_helper_external_media_to_agent_channel = {}
    engine.session_store = SimpleNamespace(
        get_by_channel_id=AsyncMock(return_value=session),
    )
    engine.ari_client = SimpleNamespace(
        add_channel_to_bridge=AsyncMock(side_effect=RuntimeError("ARI unavailable")),
    )
    engine._stop_connection_audio = AsyncMock()

    await engine._handle_external_media_stasis_start(
        "external-media-failed",
        {"id": "external-media-failed"},
    )

    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="external-media-attach-failed"
    )


@pytest.mark.asyncio
async def test_local_media_attach_failure_stops_connection_audio():
    """A failed Local media-leg attachment cannot leave ringback running."""
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="call-local", caller_channel_id="caller-local")
    session.bridge_id = "bridge-local"
    engine._find_caller_for_local = AsyncMock(return_value=session.call_id)
    engine.session_store = SimpleNamespace(
        get_by_call_id=AsyncMock(return_value=session),
    )
    engine.ari_client = SimpleNamespace(
        add_channel_to_bridge=AsyncMock(return_value=False),
        hangup_channel=AsyncMock(),
    )
    engine._stop_connection_audio = AsyncMock()

    await engine._handle_local_stasis_start_hybrid(
        "local-media-failed",
        {"id": "local-media-failed"},
    )

    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="local-media-attach-failed"
    )


@pytest.mark.asyncio
async def test_audiosocket_attach_failure_stops_connection_audio():
    """A failed AudioSocket bridge attachment cannot leave ringback running."""
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="call-as", caller_channel_id="caller-as")
    session.bridge_id = "bridge-as"
    engine.pending_audiosocket_channels = {"audiosocket-failed": session.call_id}
    engine.session_store = SimpleNamespace(
        get_by_call_id=AsyncMock(return_value=session),
    )
    engine.ari_client = SimpleNamespace(
        add_channel_to_bridge=AsyncMock(return_value=False),
        hangup_channel=AsyncMock(),
    )
    engine._stop_connection_audio = AsyncMock()

    await engine._handle_audiosocket_channel_stasis_start(
        "audiosocket-failed",
        {"id": "audiosocket-failed", "name": "AudioSocket/test"},
    )

    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="audiosocket-attach-failed"
    )


@pytest.mark.asyncio
async def test_pending_audiosocket_destroyed_stops_connection_audio():
    """A media leg that dies before Stasis cannot strand setup ringback."""
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="call-as", caller_channel_id="caller-as")
    session.audiosocket_uuid = "uuid-as"
    engine._pre_stasis_channels = {"audiosocket-pending"}
    engine.pending_audiosocket_channels = {
        "audiosocket-pending": session.call_id,
    }
    engine.uuidext_to_channel = {session.audiosocket_uuid: session.call_id}
    engine.session_store = SimpleNamespace(
        get_by_call_id=AsyncMock(return_value=session),
    )
    engine._stop_connection_audio = AsyncMock()
    engine._handle_outbound_channel_destroyed = AsyncMock()
    engine._cleanup_call = AsyncMock()

    event = {"channel": {"id": "audiosocket-pending"}}
    await engine._handle_channel_destroyed(event)

    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="audiosocket-destroyed-before-stasis"
    )
    assert "audiosocket-pending" not in engine.pending_audiosocket_channels
    assert session.audiosocket_uuid not in engine.uuidext_to_channel
    engine._cleanup_call.assert_awaited_once_with("audiosocket-pending")


@pytest.mark.asyncio
async def test_pre_call_hold_audio_stops_connection_audio_first(monkeypatch):
    """A pre-call hold prompt must replace ringback, not overlap with it."""
    import asyncio

    from src.tools.registry import tool_registry

    events = []
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="call-hold", caller_channel_id="caller-hold")
    session.context_name = "support"
    engine.config = SimpleNamespace()
    engine.transport_orchestrator = SimpleNamespace(
        get_context_config=lambda *_args: SimpleNamespace(
            pre_call_tools=["slow-lookup"],
            disable_global_pre_call_tools=[],
        )
    )

    async def execute_tool(_context):
        await asyncio.sleep(0.03)
        return {"customer": "ready"}

    tool = SimpleNamespace(
        definition=SimpleNamespace(
            name="slow-lookup",
            timeout_ms=1000,
            hold_audio_file="custom/please-wait",
            hold_audio_threshold_ms=1,
            output_variables=["customer"],
        ),
        execute=execute_tool,
    )
    monkeypatch.setattr(
        tool_registry,
        "get_tools_for_context",
        lambda **_kwargs: [tool],
    )

    async def stop_connection_audio(*_args, **_kwargs):
        events.append("stop-ringback")

    async def play_sound(*_args, **_kwargs):
        events.append("play-hold")
        return {"id": _kwargs["playback_id"]}

    engine._stop_connection_audio = AsyncMock(side_effect=stop_connection_audio)
    engine.ari_client = SimpleNamespace(
        play_sound=AsyncMock(side_effect=play_sound),
        stop_playback=AsyncMock(return_value=True),
    )
    engine._save_session = AsyncMock()

    results = await engine._execute_pre_call_tools(session.call_id, session)

    assert results == {"customer": "ready"}
    assert events == ["stop-ringback", "play-hold"]
    engine._stop_connection_audio.assert_awaited_once_with(
        session, reason="pre-call-hold-audio"
    )
    engine.ari_client.play_sound.assert_awaited_once_with(
        session.caller_channel_id, "custom/please-wait",
        playback_id=engine.ari_client.play_sound.await_args.kwargs["playback_id"],
    )
    engine.ari_client.stop_playback.assert_awaited_once_with(
        engine.ari_client.play_sound.await_args.kwargs["playback_id"],
    )
