"""Conversation ownership under interleaved calls, delayed stop and Stasis re-entry."""

import asyncio
import audioop
import struct
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.engine as engine_module
from src.audio.audiosocket_protocol import AudioSocketAudioFrame
from src.audio.resampler import resample_audio
from src.config import LocalProviderConfig
from src.core.models import CallSession
from src.providers.local import LocalProvider
from tests.test_attended_transfer_streaming import _build_engine


@pytest.fixture
def engine(monkeypatch):
    """Real engine and SessionStore with no PBX, network or persistence."""
    engine = _build_engine({"enabled": True})
    monkeypatch.setattr("src.engine._cleanup_lock", asyncio.Lock())
    monkeypatch.setattr(engine_module, "_cleanup_completed_at", {})
    for method in ("hangup_channel", "send_command", "destroy_bridge"):
        monkeypatch.setattr(engine.ari_client, method, AsyncMock(return_value=True))
    for method in ("_persist_call_history", "_persist_abandoned_call_history", "_execute_post_call_tools"):
        monkeypatch.setattr(engine, method, AsyncMock())
    return engine


async def register(engine, key):
    session = CallSession(key, key, audiosocket_conn_id="conn-" + key, audio_capture_enabled=True)
    if await engine.session_store.get_by_call_id(key) is None:
        assert await engine._save_session(session, new=True)
    else:
        # Exercise explicit store replacement separately from caller registration.
        assert await engine.session_store.upsert_call(session)
    engine.conn_to_channel[session.audiosocket_conn_id] = key
    return session


def pcm(value, rate=8000):
    return struct.pack("<h", value) * (rate // 50)


def encode(engine, session, data, rate, gain=0):
    remote = SimpleNamespace(config=SimpleNamespace(
        provider_input_encoding="linear16", provider_input_sample_rate_hz=rate,
        input_gain_target_rms=gain, input_gain_max_db=24,
    ))
    return engine._encode_for_provider(session, "voice", remote, data, 8000)[0]


async def test_interleaved_calls_match_independent_pcm_streams(engine):
    frames = {}

    async def observe(key, frame):
        frames[key] = frame
        return SimpleNamespace(is_speech=False, confidence=0, energy_level=0)

    engine.vad_manager = SimpleNamespace(process_frame=observe)

    async def stream(key, level, rate):
        session = await register(engine, key)
        engine._pipeline_forced[key] = True
        queue = engine._pipeline_queues[key] = asyncio.Queue()
        incoming = outgoing = pipeline = vad = None
        for value in (level, -level, level // 2):
            raw = pcm(value)
            expected, incoming = resample_audio(raw, 8000, rate, state=incoming)
            assert encode(engine, session, raw, rate) == expected
            expected, pipeline = resample_audio(raw, 8000, 16000, state=pipeline)
            await engine._audiosocket_handle_audio(
                session.audiosocket_conn_id, AudioSocketAudioFrame(raw, 0x10, "slin", 8000)
            )
            assert queue.get_nowait() == expected
            reply = pcm(value, rate)
            expected, outgoing = resample_audio(reply, rate, 8000, state=outgoing)
            assert engine._resample_full_agent_output(
                session=session, call_id=key, chunk=reply, encoding="linear16",
                source_rate=rate, target_rate=8000,
            ) == (expected, 8000)
            expected, vad = resample_audio(reply, rate, 8000, state=vad)
            await engine._run_enhanced_vad_pcm16(session, reply, rate)
            assert frames.pop(key) == expected
            await asyncio.sleep(0)
        return session

    a, b = await asyncio.gather(stream("pcm-a", 3100, 16000), stream("pcm-b", -820, 24000))
    assert a.resamplers is not b.resamplers
    for session in (a, b):
        ref = weakref.ref(session.resamplers)
        await engine._cleanup_call(session.call_id)
        assert session.resamplers is None and ref() is None
    assert await engine.session_store.list_active_calls() == []


async def test_websocket_history_follows_conversation_even_with_identical_binding(engine):
    binding = SimpleNamespace(codec="slin", sample_rate=8000, channel_id="media")
    engine.websocket_server = SimpleNamespace(get_binding=lambda key: binding)
    engine.websocket_media_channels["media"] = "ws"
    engine._on_transport_pcm = AsyncMock()
    for value in (3000, 0):
        session = await register(engine, "ws")
        session.media_channel_id = "media"
        session.media_connection_state = "ready"
        state = None
        for raw in (pcm(value), pcm(-value)):
            expected, state = audioop.ratecv(raw, 2, 1, 8000, 16000, state)
            await engine._websocket_handle_audio("ws", raw)
            engine._on_transport_pcm.assert_awaited_once_with("ws", expected, 16000, source="websocket")
            engine._on_transport_pcm.reset_mock()
        await engine.session_store.remove_call("ws")
        assert session.resamplers is None


async def test_late_predial_stop_does_not_reset_reentered_gain(engine):
    old = await register(engine, "predial-reentry")
    started = asyncio.Event()
    resume = asyncio.Event()

    async def stop():
        started.set()
        await resume.wait()

    encode(engine, old, pcm(500), 16000, gain=2500)
    pending = asyncio.create_task(engine._stop_provider_after_predial_bridge(
        old, SimpleNamespace(stop_session=stop), "voice"
    ))
    try:
        await asyncio.wait_for(started.wait(), 2)
        await engine._cleanup_call(old.call_id)
        assert old.resamplers is None
        new = await register(engine, old.call_id)
        assert new.conversation_id != old.conversation_id
        fresh = encode(engine, new, pcm(0), 16000, gain=2500)
        assert fresh == pcm(0, 16000)
        encode(engine, new, pcm(400), 16000, gain=2500)
        gain = new.resamplers.provider_input["gain:voice"]
    finally:
        resume.set()
        await pending
    assert engine.session_store.is_current_call(new)
    assert new.resamplers.provider_input["gain:voice"] is gain
    assert encode(engine, old, pcm(-2000), 16000) == b""
    await engine._cleanup_call(old.call_id, expected_session=old)
    assert engine.session_store.is_current_call(new)
    await engine._cleanup_call(new.call_id)
    assert new.resamplers is None


@pytest.mark.parametrize("remove", [True, False])
async def test_buffered_provider_audio_cannot_follow_reused_channel(engine, remove):
    old = await register(engine, "late-provider")
    callback = AsyncMock()
    remote = LocalProvider(LocalProviderConfig(), on_event=callback)
    remote._tool_owner_session = old
    event = {"type": "AgentAudio", "call_id": old.call_id, "data": pcm(1200)}
    await remote.on_event(event)
    callback.assert_awaited_once()
    callback.reset_mock()
    if remove:
        await engine.session_store.remove_call(old.call_id)
    current = await register(engine, old.call_id)
    assert old.resamplers is None
    assert not await engine.session_store.upsert_call(old)
    assert engine.session_store.is_current_call(current)
    for kind in ("AgentAudio", "AgentAudioDone", "AgentAudioFailed", "GoogleAudioGenerationComplete"):
        await remote.on_event({**event, "type": kind})
    callback.assert_not_awaited()
    assert current.resamplers.provider_output is None
    await engine.session_store.remove_call(current.call_id)


async def test_cancellation_before_registration_leaves_no_history(engine):
    key = "cancel-entry"
    engine.ari_client.send_command.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await engine._handle_caller_stasis_start_hybrid(key, {"id": key})
    assert await engine.session_store.list_active_calls() == []
    session = await register(engine, key)
    assert encode(engine, session, pcm(0), 16000) == pcm(0, 16000)
    await engine.session_store.remove_call(key)


@pytest.mark.parametrize("source", ["audiosocket", "websocket"])
async def test_pre_registration_and_inflight_audio_cannot_seed_reentry(engine, monkeypatch, source):
    key = "pipeline-reentry"
    frame = AudioSocketAudioFrame(pcm(1700), 0x10, "slin", 8000)
    engine.conn_to_channel["conn-" + key] = key
    await engine._audiosocket_handle_audio("conn-" + key, frame)
    assert await engine.session_store.list_active_calls() == []
    old = await register(engine, key)
    engine._pipeline_forced[key] = True

    async def replace(*args, **kwargs):
        await engine.session_store.remove_call(key)
        await register(engine, key)
        engine._pipeline_queues[key] = asyncio.Queue()

    monkeypatch.setattr(engine, "_observe_no_input_audio", replace)
    if source == "audiosocket":
        await engine._audiosocket_handle_audio(old.audiosocket_conn_id, frame)
    else:
        await engine._on_transport_pcm(key, pcm(1700, 16000), 16000, source=source)
    current = await engine.session_store.get_by_call_id(key)
    assert current is not old and old.resamplers is None
    assert engine._pipeline_queues[key].empty()
    assert current.resamplers.pipeline_16k is None
    await engine.session_store.remove_call(key)


async def test_cancelled_cleanup_releases_audio_before_first_await(engine, monkeypatch):
    session = await register(engine, "cancel-cleanup")
    encode(engine, session, pcm(1200), 16000, gain=2500)
    stop = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr("src.core.pre_call_hold.stop_pre_call_holds", stop)
    with pytest.raises(asyncio.CancelledError):
        await engine._cleanup_call(session.call_id)
    assert session.resamplers is None
    assert encode(engine, session, pcm(-1000), 16000) == b""
    await engine.session_store.remove_call(session.call_id)


@pytest.mark.parametrize("stage", ["detach", "bridge", "failed_bridge", "cancelled_bridge"])
async def test_reentry_during_predial_bridge_preserves_new_call(engine, stage):
    old = await register(engine, "bridge-reentry")
    old.bridge_id = "old-bridge"
    old.current_action = {"type": "predial_transfer", "predial_channel_id": "old-leg"}
    stopped = asyncio.Event()
    engine._call_providers[old.call_id] = SimpleNamespace(stop_session=AsyncMock(side_effect=stopped.set))
    replacement = SimpleNamespace(stop_session=AsyncMock())
    expected = {"type": "predial_transfer", "predial_channel_id": "new-leg"}

    async def replace(*args, **kwargs):
        current = await register(engine, old.call_id)
        current.current_action = expected.copy()
        engine._call_providers[current.call_id] = replacement
        encode(engine, current, pcm(900), 16000, gain=2200)
        if stage == "cancelled_bridge":
            raise asyncio.CancelledError
        return stage != "failed_bridge"

    engine._remove_primary_media_from_bridge = AsyncMock(side_effect=replace if stage == "detach" else None)
    engine.ari_client.add_channel_to_bridge = AsyncMock(side_effect=replace)
    if stage == "cancelled_bridge":
        with pytest.raises(asyncio.CancelledError):
            await engine._finalize_predial_transfer_bridge(old, "old-leg")
    else:
        assert not await engine._finalize_predial_transfer_bridge(old, "old-leg")
    assert old.call_id not in engine._predial_bridge_in_progress
    if stage == "detach":
        engine.ari_client.add_channel_to_bridge.assert_not_awaited()
    else:
        await asyncio.wait_for(stopped.wait(), 2)
    current = await engine.session_store.get_by_call_id(old.call_id)
    assert current.current_action == expected
    assert "gain:voice" in current.resamplers.provider_input
    assert engine._call_providers[old.call_id] is replacement
    replacement.stop_session.assert_not_awaited()
    await engine.session_store.remove_call(old.call_id)


async def test_predial_wait_cannot_adopt_replacement_action(engine):
    old = await register(engine, "wait-reentry")
    old.current_action = {"type": "predial_transfer"}
    context = SimpleNamespace(call_id=old.call_id, expected_session=old)
    expected = {"type": "predial_transfer", "answered": True, "predial_channel_id": "new-leg"}

    async def replace(**kwargs):
        current = await register(engine, old.call_id)
        current.current_action = expected.copy()

    engine.ari_client.send_command.side_effect = replace
    engine.ari_client.add_channel_to_bridge = AsyncMock(return_value=True)
    for _ in range(2):  # Re-entry while waiting, then retry from the old tool context.
        result = await engine.finalize_predial_transfer(context, {})
        assert result["status"] == "failed"
    engine.ari_client.add_channel_to_bridge.assert_not_awaited()
    current = await engine.session_store.get_by_call_id(old.call_id)
    assert current.current_action == expected
    await engine.session_store.remove_call(old.call_id)


@pytest.mark.parametrize("at", ["create", "add", "add_failed"])
async def test_late_stasis_setup_releases_only_its_own_bridge(engine, at):
    key = "late-registration"
    winner = CallSession(key, key, bridge_id="winner")
    history = winner.resamplers
    engine.bridges[key] = winner.bridge_id
    engine.ari_client.answer_channel = AsyncMock(return_value=True)
    engine._originate_audiosocket_channel_hybrid = AsyncMock()
    engine._cleanup_call = AsyncMock()

    async def create():
        if at == "create":
            assert await engine._save_session(winner, new=True)
        return "loser"

    async def add(*args):
        assert await engine._save_session(winner, new=True)
        return at != "add_failed"

    engine.ari_client.create_bridge = AsyncMock(side_effect=create)
    engine.ari_client.add_channel_to_bridge = AsyncMock(side_effect=add)
    await engine._handle_caller_stasis_start_hybrid(key, {"id": key})
    assert engine.session_store.is_current_call(winner)
    assert winner.resamplers is history
    assert engine.bridges[key] == winner.bridge_id
    if at == "create":
        engine.ari_client.add_channel_to_bridge.assert_not_awaited()
    engine.ari_client.destroy_bridge.assert_awaited_once_with("loser")
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine._cleanup_call.assert_not_awaited()
    engine._originate_audiosocket_channel_hybrid.assert_not_awaited()


async def test_expiry_revalidates_identity_and_counts_only_removed_calls(engine, monkeypatch):
    store = engine.session_store
    original = await register(engine, "expires")
    other = await register(engine, "also-expires")
    original.created_at = other.created_at = 1
    replacement = CallSession("expires", "expires")
    remove = store.remove_call

    async def race(key, **kwargs):
        if key == original.call_id:
            assert await store.upsert_call(replacement)
        return await remove(key, **kwargs)

    monkeypatch.setattr(store, "remove_call", race)
    assert await store.cleanup_expired_sessions() == 1
    assert store.is_current_call(replacement)
    assert await store.get_by_channel_id("expires") is replacement
    assert replacement.resamplers is not None
    assert original.resamplers is other.resamplers is None
    assert await store.list_active_calls() == ["expires"]


async def test_concurrent_stasis_attachment_serializes_only_the_same_caller(engine, monkeypatch):
    # Pause the first attach before registration. A second attach would actually
    # move the caller in Asterisk, even if its later store write is rejected.
    first, other = "simultaneous", "independent"
    attaching, release = asyncio.Event(), asyncio.Event()
    engine.ari_client.answer_channel = AsyncMock(return_value=True)
    engine.ari_client.create_bridge = AsyncMock(side_effect=["primary", "independent", "duplicate"])
    attached = {}

    async def attach(bridge, channel):
        if bridge == "primary":
            attaching.set()
            await release.wait()
        attached[channel] = bridge
        return True

    engine.ari_client.add_channel_to_bridge = AsyncMock(side_effect=attach)
    engine._cleanup_call = AsyncMock()
    engine._originate_audiosocket_channel_hybrid = AsyncMock()
    engine._called_number_cache = {first: "test", other: "test"}
    engine._select_stasis_destination = AsyncMock(return_value=True)
    for method in ("_setup_selected_call_media", "_hydrate_transport_from_dialplan",
                   "_detect_caller_codec", "_hydrate_vicidial_session", "_resolve_audio_profile"):
        monkeypatch.setattr(engine, method, AsyncMock(), raising=False)
    monkeypatch.setattr(engine_module, "_call_start_times", {})

    async def start(key):
        await engine._handle_caller_stasis_start_hybrid(key, {"id": key})

    task = asyncio.create_task(start(first))
    await asyncio.wait_for(attaching.wait(), 2)
    duplicate = asyncio.create_task(start(first))
    try:
        await asyncio.wait_for(start(other), 2)
        assert other in attached
        assert first not in attached
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, duplicate), 2)
    assert engine.ari_client.add_channel_to_bridge.await_count == 2
    for key in (first, other):
        session = await engine.session_store.get_by_call_id(key)
        assert session.bridge_id == attached[key] == engine.bridges[key]
    assert not engine._caller_admission_locks
    engine._cleanup_call.assert_not_awaited()


async def test_cancelled_caller_attachment_releases_private_bridge_and_lock(engine):
    engine.ari_client.answer_channel = AsyncMock(return_value=True)
    engine.ari_client.create_bridge = AsyncMock(return_value="private")
    engine.ari_client.add_channel_to_bridge = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await engine._handle_caller_stasis_start_hybrid("cancel-attach", {"id": "cancel-attach"})
    engine.ari_client.destroy_bridge.assert_awaited_once_with("private")
    assert not engine._caller_admission_locks
    assert "cancel-attach" not in engine.bridges
    assert await engine.session_store.list_active_calls() == []


@pytest.mark.parametrize("rate", [8000, 16000])
async def test_externalmedia_stt_queue_has_continuous_16k_pcm_per_call(engine, rate):
    engine.rtp_server = SimpleNamespace(sample_rate=rate, owns_media_source=lambda *_: True)
    for key in ("first", "second"):
        await register(engine, key)
        engine._pipeline_forced[key] = True
        engine._pipeline_queues[key] = asyncio.Queue()
    for value in (1000, -2000):
        for key, sign in (("first", 1), ("second", -1)):
            await engine._on_rtp_audio(key, 123, pcm(sign * value, rate))
    for key, sign in (("first", 1), ("second", -1)):
        q = engine._pipeline_queues[key]
        source = pcm(sign * 1000, rate) + pcm(sign * -2000, rate)
        expected = source
        if rate == 8000:
            first, state = resample_audio(source[:320], rate, 16000)
            expected = first + resample_audio(source[320:], rate, 16000, state=state)[0]
        assert q.get_nowait() + q.get_nowait() == expected
        await engine.session_store.remove_call(key)
