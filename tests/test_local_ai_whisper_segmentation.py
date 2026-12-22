from __future__ import annotations

import asyncio
import importlib
import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from httpx import ProxyError
import pytest


LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


def _load(name: str):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    return importlib.import_module(name)


@pytest.mark.parametrize("cache_available", [True, False])
def test_faster_whisper_retries_with_local_cache_after_proxy_failure(monkeypatch, cache_available):
    stt = _load("stt_backends")
    cached_model = object()
    cached_result = cached_model if cache_available else RuntimeError("no cached model")
    whisper_model = Mock(side_effect=[ProxyError("proxy unavailable"), cached_result])
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=whisper_model))
    monkeypatch.setattr(stt, "os", SimpleNamespace(path=stt.os.path, makedirs=Mock(), getenv=stt.os.getenv))

    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en")

    assert backend.initialize() is cache_available
    assert backend.model is (cached_model if cache_available else None)
    initial, retry = whisper_model.call_args_list
    assert initial.args == retry.args == ("tiny.en",)
    assert "local_files_only" not in initial.kwargs
    assert retry.kwargs == {**initial.kwargs, "local_files_only": True}


@pytest.mark.parametrize("legacy_installed", [False, True])
def test_whisper_hub2_proxy_retry_with_or_without_legacy_httpx(monkeypatch, tmp_path, legacy_installed):
    stt = _load("stt_backends")

    class Hub2ProxyError(Exception):
        pass

    monkeypatch.setitem(sys.modules, "httpx2", SimpleNamespace(ProxyError=Hub2ProxyError))
    if not legacy_installed:
        monkeypatch.setitem(sys.modules, "httpx", None)
    model = object()
    load = Mock(side_effect=[Hub2ProxyError(), model])
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=load))
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cpu")
    backend._cache_dir = str(tmp_path)
    assert backend.initialize() and backend.model is model
    first, retry = load.call_args_list
    assert retry.args == first.args == ("tiny.en",)
    assert retry.kwargs == {**first.kwargs, "local_files_only": True}


def test_whisper_does_not_retry_an_unrelated_model_failure(monkeypatch, tmp_path):
    stt = _load("stt_backends")
    load = Mock(side_effect=RuntimeError("model could not initialize"))
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=load))
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cpu")
    backend._cache_dir = str(tmp_path)
    assert not backend.initialize()
    load.assert_called_once()


def test_faster_whisper_passes_vocabulary_hints_from_env(monkeypatch):
    stt = _load("stt_backends")
    monkeypatch.setenv("FASTER_WHISPER_INITIAL_PROMPT", " Jordan Lee, Priya, the billing team. ")
    monkeypatch.setenv("FASTER_WHISPER_HOTWORDS", "")
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en")
    backend.model = Mock()
    backend.model.transcribe.return_value = ([SimpleNamespace(text=" Put me through to Priya")], None)
    backend._initialized = True

    backend.transcribe_pcm16(b"\x00\x00" * 16000)
    backend.process_audio(b"\x00\x00" * 32000)  # partial, once enough audio is buffered
    backend.finalize()
    assert backend.model.transcribe.call_count == 3
    for call in backend.model.transcribe.call_args_list:
        assert call.kwargs["initial_prompt"] == "Jordan Lee, Priya, the billing team."
        assert "hotwords" not in call.kwargs  # unset or blank hints aren't passed


def test_faster_whisper_passes_no_hints_by_default(monkeypatch):
    stt = _load("stt_backends")
    monkeypatch.delenv("FASTER_WHISPER_INITIAL_PROMPT", raising=False)
    monkeypatch.setenv("FASTER_WHISPER_HOTWORDS", "Priya")
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en")
    backend.model = Mock()
    backend.model.transcribe.return_value = ([], None)
    backend._initialized = True

    backend.transcribe_pcm16(b"\x00\x00" * 16000)
    kwargs = backend.model.transcribe.call_args.kwargs
    assert "initial_prompt" not in kwargs and kwargs["hotwords"] == "Priya"


class _Backend:
    def __init__(self):
        self.segments: list[bytes] = []

    def transcribe_pcm16(self, audio: bytes) -> str:
        self.segments.append(audio)
        return "complete utterance"


class _HeldBackend(_Backend):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def transcribe_pcm16(self, audio: bytes) -> str:
        self.started.set()
        assert self.release.wait(timeout=2)
        self.segments.append(audio)
        amplitude = abs(struct.unpack_from("<h", audio)[0])
        return f"complete utterance {amplitude}"


def _frame(amplitude: int) -> bytes:
    return struct.pack("<h", amplitude) * 2560  # 160 ms at PCM16/16 kHz


def _server_and_session(server_mod, session_mod):
    instance = object.__new__(server_mod.LocalAIServer)
    instance.stt_backend = "faster_whisper"
    instance.llm_context = 2048
    instance.llm_max_tokens = 128
    instance._count_prompt_tokens = lambda text: len(text.split())
    instance._get_effective_system_prompt = lambda session: ""
    backend = _Backend()
    instance.faster_whisper_backend = backend
    instance._faster_whisper_lock = asyncio.Lock()
    instance.config = SimpleNamespace(
        stt_segment_preroll_ms=200,
        stt_segment_energy_threshold=1200,
        stt_segment_min_ms=250,
        stt_segment_silence_ms=500,
        stt_segment_max_ms=12000,
    )
    return instance, session_mod.SessionContext(call_id="call-segment"), backend


@pytest.mark.asyncio
async def test_whisper_segmenter_does_not_duplicate_first_voice_frame(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 0.0

    def clock():
        return now

    monkeypatch.setattr(server_mod, "monotonic", clock)

    events = []
    for amplitude in [0, 0, 2000, 2000, 0, 0, 0, 0]:
        now += 0.16
        events = await instance._process_stt_stream_whisper_segmented(
            session,
            _frame(amplitude),
            16000,
            backend_name="faster_whisper",
        )

    assert events[0]["text"] == "complete utterance"
    assert len(backend.segments) == 1
    # 200 ms preroll + 320 ms voice + 640 ms trailing silence. The former
    # implementation duplicated the first 160 ms voice frame (1320 ms total).
    assert len(backend.segments[0]) == int(1.16 * 16000 * 2)


@pytest.mark.asyncio
async def test_whisper_segmenter_uses_per_session_silence_override(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    instance.config.stt_segment_energy_threshold = 3000
    session.stt_segment_energy_threshold = 1000
    session.stt_segment_silence_ms = 900
    now = 0.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    for amplitude in [0, 0, 2000, 2000, 0, 0, 0, 0, 0]:
        now += 0.16
        events = await instance._process_stt_stream_whisper_segmented(
            session,
            _frame(amplitude),
            16000,
            backend_name="faster_whisper",
        )
    assert events == []
    assert backend.segments == []

    now += 0.16
    events = await instance._process_stt_stream_whisper_segmented(
        session,
        _frame(0),
        16000,
        backend_name="faster_whisper",
    )
    assert events[0]["text"] == "complete utterance"
    assert len(backend.segments) == 1


@pytest.mark.asyncio
async def test_whisper_segmenter_finalizes_speech_burst_without_followup_frames(monkeypatch):
    """A complete caller burst must not require the transport to send silence."""
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 0.0
    original_sleep = asyncio.sleep

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    instance.stt_backend = "faster_whisper"
    instance.mock_models = False
    instance._ingress_rms_count = 0
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)

    async def advance_clock(delay: float):
        nonlocal now
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", advance_clock)

    # Two PCM16/16 kHz frames are 320 ms, above the configured 250 ms minimum;
    # amplitude 2000 is above the configured RMS threshold of 1200.
    for _ in range(2):
        now += 0.16
        await instance._handle_audio_payload(
            object(),
            session,
            {"mode": "stt", "rate": 16000},
            incoming_bytes=_frame(2000),
        )

    # Model the observed transport lifecycle: time passes, but no more audio
    # payload arrives. The per-session idle task must finish the buffered burst.
    idle_task = session.idle_task
    assert idle_task is not None
    await original_sleep(0)
    await idle_task

    assert len(backend.segments) == 1
    assert session.stt_segment_in_speech is False
    assert session.stt_segment_buffer == b""
    instance._send_json.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend_name", ["faster_whisper", "whisper_cpp"])
async def test_distinct_identical_whisper_idle_finals_are_both_emitted(
    monkeypatch, backend_name
):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 1.0
    original_sleep = asyncio.sleep

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    instance.stt_backend = backend_name
    instance.whisper_cpp_backend = backend
    instance._whisper_cpp_lock = asyncio.Lock()
    instance.mock_models = False
    instance._ingress_rms_count = 0
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)

    async def advance_clock(delay: float):
        nonlocal now
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", advance_clock)

    for _ in range(2):
        for _ in range(2):
            now += 0.16
            await instance._handle_audio_payload(
                object(), session, {"mode": "stt", "rate": 16000},
                incoming_bytes=_frame(2000),
            )
        idle_task = session.idle_task
        assert idle_task is not None
        await original_sleep(0)
        await idle_task

    assert len(backend.segments) == 2
    assert instance._send_json.await_count == 2
    assert session.last_final_segment_generation == 2


@pytest.mark.asyncio
async def test_duplicate_idle_final_from_one_whisper_segment_is_suppressed(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    monkeypatch.setattr(server_mod, "monotonic", lambda: 1.0)
    instance.stt_backend = "faster_whisper"
    instance._send_json = AsyncMock(return_value=True)
    session.stt_segment_generation = 1

    for _ in range(2):
        await instance._handle_final_transcript(
            object(), session, None, mode="stt", text="complete utterance",
            confidence=None, idle_promoted=True, segment_generation=1,
        )

    instance._send_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_repeated_words_from_new_whisper_segment_reach_llm(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    monkeypatch.setattr(server_mod, "monotonic", lambda: 1.0)
    instance.stt_backend = "faster_whisper"
    instance._send_json = AsyncMock(return_value=True)
    instance._text_has_end_call_intent = lambda *_args: False
    instance._start_output_generation = lambda _session: 1
    session.stt_segment_generation = 2
    session.last_final_text = "complete utterance"
    session.last_final_norm = "complete utterance"
    session.last_final_segment_generation = 1
    session.llm_messages = [{"role": "user", "content": "complete utterance"}]

    class ReachedLLM(Exception):
        pass

    def stop_at_prompt(*_args):
        raise ReachedLLM

    instance._prepare_llm_prompt = stop_at_prompt

    with pytest.raises(ReachedLLM):
        await instance._handle_final_transcript(
            object(), session, None, mode="llm", text="complete utterance",
            confidence=None, idle_promoted=True, segment_generation=2,
        )

    instance._send_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_whisper_segmenter_finalizes_when_transport_continues_silence(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 0.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    events = []
    for amplitude in [2000, 2000, 0, 0, 0, 0]:
        now += 0.16
        events = await instance._process_stt_stream_whisper_segmented(
            session,
            _frame(amplitude),
            16000,
            backend_name="faster_whisper",
        )

    assert events[0]["text"] == "complete utterance"
    assert len(backend.segments) == 1
    assert session.stt_segment_in_speech is False


@pytest.mark.asyncio
async def test_whisper_suppression_discards_speech_instead_of_queueing_it(monkeypatch):
    """Keep explicit TTS echo suppression distinct from missing idle finalization."""
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    instance.stt_backend = "faster_whisper"
    instance.mock_models = False
    instance._ingress_rms_count = 0
    session.stt_suppress_until = 2.0

    # Both above-threshold speech frames arrive while TTS echo suppression is
    # active. _handle_audio_payload returns before the segmenter sees them.
    for _ in range(2):
        await instance._handle_audio_payload(
            None,
            session,
            {"mode": "stt", "rate": 16000},
            incoming_bytes=_frame(2000),
        )

    assert session.stt_segment_in_speech is False
    assert session.stt_segment_buffer == b""

    # Silence after suppression expiry cannot reconstruct discarded speech.
    now = 2.1
    for _ in range(4):
        now += 0.16
        await instance._handle_audio_payload(
            None,
            session,
            {"mode": "stt", "rate": 16000},
            incoming_bytes=_frame(0),
        )

    assert backend.segments == []


@pytest.mark.asyncio
async def test_whisper_idle_finalizer_is_per_session_and_idempotent(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, first, backend = _server_and_session(server_mod, session_mod)
    second = session_mod.SessionContext(call_id="call-other")
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    await instance._process_stt_stream_whisper_segmented(
        first, _frame(2000) + _frame(2000), 16000, backend_name="faster_whisper"
    )
    now += 0.5

    events = await instance._finalize_whisper_segment_if_due(
        first, backend_name="faster_whisper"
    )
    repeated = await instance._finalize_whisper_segment_if_due(
        first, backend_name="faster_whisper"
    )

    assert events[0]["text"] == "complete utterance"
    assert repeated == []
    assert len(backend.segments) == 1
    assert second.stt_segment_buffer == b""
    assert second.stt_segment_in_speech is False


@pytest.mark.asyncio
async def test_whisper_idle_finalizer_does_not_emit_after_teardown(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    instance.stt_backend = "faster_whisper"
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)

    async def close_during_wait(delay: float):
        nonlocal now
        now += delay
        session.closed = True

    monkeypatch.setattr(server_mod.asyncio, "sleep", close_during_wait)
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) + _frame(2000), 16000, backend_name="faster_whisper"
    )
    instance._schedule_idle_finalizer(object(), session, None, "stt")
    idle_task = session.idle_task
    assert idle_task is not None
    await idle_task
    instance._reset_stt_session(session)

    assert backend.segments == []
    instance._send_json.assert_not_awaited()
    assert session.stt_segment_buffer == b""


@pytest.mark.asyncio
async def test_cancelled_whisper_idle_task_cannot_clear_its_replacement(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    original_sleep = asyncio.sleep

    instance.stt_backend = "faster_whisper"
    instance.buffer_timeout_ms = 500
    session.stt_segment_in_speech = True

    async def remain_pending(_delay: float):
        await original_sleep(3600)

    monkeypatch.setattr(server_mod.asyncio, "sleep", remain_pending)

    instance._schedule_idle_finalizer(object(), session, None, "stt")
    replaced = session.idle_task
    assert replaced is not None
    await original_sleep(0)

    # A new voice payload follows this same cancel-and-rearm path.
    instance._schedule_idle_finalizer(object(), session, None, "stt")
    replacement = session.idle_task
    assert replacement is not None and replacement is not replaced
    await original_sleep(0)
    await asyncio.gather(replaced, return_exceptions=True)

    assert session.idle_task is replacement
    assert not replacement.done()

    # TTS suppression and teardown both use this reset owner.
    instance._reset_stt_session(session)
    await asyncio.gather(replacement, return_exceptions=True)
    assert session.idle_task is None


@pytest.mark.asyncio
async def test_new_voice_during_idle_decode_preserves_and_finalizes_both_segments(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    backend = _HeldBackend()
    instance.faster_whisper_backend = backend
    instance.stt_backend = "faster_whisper"
    instance.mock_models = False
    instance._ingress_rms_count = 0
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)
    original_sleep = asyncio.sleep
    second_timer = asyncio.Event()
    sleeps = 0
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    async def controlled_sleep(delay: float):
        nonlocal now, sleeps
        sleeps += 1
        if sleeps > 1:
            await second_timer.wait()
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", controlled_sleep)

    await instance._handle_audio_payload(
        object(), session, {"mode": "stt", "rate": 16000},
        incoming_bytes=_frame(2000) + _frame(2000),
    )
    first_idle = session.idle_task
    assert first_idle is not None
    await original_sleep(0)
    assert await asyncio.to_thread(backend.started.wait, 2)

    # The first buffer has been claimed while its decoder is held. New voice
    # starts a distinct segment and owns a replacement idle timer.
    await instance._handle_audio_payload(
        object(), session, {"mode": "stt", "rate": 16000},
        incoming_bytes=_frame(3000) + _frame(3000),
    )
    replacement = session.idle_task
    assert replacement is not None and replacement is not first_idle
    backend.release.set()
    await first_idle

    assert len(backend.segments) == 1
    assert session.stt_segment_in_speech is True
    assert session.stt_segment_buffer == _frame(3000) + _frame(3000)

    second_timer.set()
    await replacement
    assert len(backend.segments) == 2
    assert instance._send_json.await_count == 2
    assert session.stt_segment_in_speech is False


@pytest.mark.asyncio
async def test_tts_suppression_quarantines_claimed_idle_decode(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    backend = _HeldBackend()
    instance.faster_whisper_backend = backend
    instance.stt_backend = "faster_whisper"
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)
    original_sleep = asyncio.sleep
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    async def advance_clock(delay: float):
        nonlocal now
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", advance_clock)
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) + _frame(2000), 16000, backend_name="faster_whisper"
    )
    instance._schedule_idle_finalizer(object(), session, None, "stt")
    idle_task = session.idle_task
    assert idle_task is not None
    await original_sleep(0)
    assert await asyncio.to_thread(backend.started.wait, 2)

    instance._arm_whisper_stt_suppression(
        session, b"\x00" * 8000, source="tts"
    )
    backend.release.set()
    await idle_task

    assert len(backend.segments) == 1
    instance._send_json.assert_not_awaited()
    assert session.stt_segment_buffer == b""
    assert session.stt_suppress_until > now


@pytest.mark.asyncio
async def test_new_voice_while_idle_waits_for_cold_backend_lock_preserves_both_segments(
    monkeypatch,
):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    backend = _HeldBackend()
    backend.release.set()
    instance.faster_whisper_backend = backend
    instance.stt_backend = "faster_whisper"
    instance.mock_models = False
    instance._ingress_rms_count = 0
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)
    original_sleep = asyncio.sleep
    second_timer = asyncio.Event()
    sleeps = 0
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    async def controlled_sleep(delay: float):
        nonlocal now, sleeps
        sleeps += 1
        if sleeps > 1:
            await second_timer.wait()
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", controlled_sleep)
    await instance._faster_whisper_lock.acquire()

    await instance._handle_audio_payload(
        object(), session, {"mode": "stt", "rate": 16000},
        incoming_bytes=_frame(2000) + _frame(2000),
    )
    first_idle = session.idle_task
    assert first_idle is not None
    await original_sleep(0)
    assert session.idle_task is None
    assert session.stt_segment_in_speech is False
    assert not backend.started.is_set()

    await instance._handle_audio_payload(
        object(), session, {"mode": "stt", "rate": 16000},
        incoming_bytes=_frame(3000) + _frame(3000),
    )
    replacement = session.idle_task
    assert replacement is not None and replacement is not first_idle

    instance._faster_whisper_lock.release()
    await first_idle
    assert len(backend.segments) == 1
    assert session.stt_segment_buffer == _frame(3000) + _frame(3000)

    second_timer.set()
    await replacement
    assert len(backend.segments) == 2
    assert instance._send_json.await_count == 2
    assert session.stt_segment_in_speech is False


@pytest.mark.asyncio
async def test_teardown_quarantines_claimed_idle_decode_and_lets_decoder_finish(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    backend = _HeldBackend()
    instance.faster_whisper_backend = backend
    instance.stt_backend = "faster_whisper"
    instance.buffer_timeout_ms = 500
    instance._send_json = AsyncMock(return_value=True)
    original_sleep = asyncio.sleep
    now = 1.0

    monkeypatch.setattr(server_mod, "monotonic", lambda: now)

    async def advance_clock(delay: float):
        nonlocal now
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", advance_clock)
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) + _frame(2000), 16000, backend_name="faster_whisper"
    )
    instance._schedule_idle_finalizer(object(), session, None, "stt")
    idle_task = session.idle_task
    assert idle_task is not None
    await original_sleep(0)
    assert await asyncio.to_thread(backend.started.wait, 2)

    session.closed = True
    instance._reset_stt_session(session)
    backend.release.set()
    await idle_task

    assert len(backend.segments) == 1
    instance._send_json.assert_not_awaited()
    assert session.stt_segment_buffer == b""
    assert session.idle_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("frames,expected_final", [(1, False), (2, True)])
async def test_elapsed_idle_timer_resolves_short_or_ready_whisper_buffer(
    monkeypatch, frames, expected_final
):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, backend = _server_and_session(server_mod, session_mod)
    monkeypatch.setattr(server_mod, "monotonic", lambda: 1.0)
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) * frames, 16000, backend_name="faster_whisper"
    )

    assert session.stt_segment_in_speech
    assert await instance._finalize_whisper_segment_if_due(
        session, backend_name="faster_whisper"
    ) == []
    events = await instance._finalize_whisper_segment_if_due(
        session, backend_name="faster_whisper", idle_elapsed=True
    )

    assert bool(events) is expected_final
    assert len(backend.segments) == int(expected_final)
    assert session.stt_segment_in_speech is False
    assert session.stt_segment_buffer == b""


@pytest.mark.asyncio
async def test_idle_promoted_llm_turn_replaces_and_registers_response_task(monkeypatch):
    server_mod = _load("server")
    session_mod = _load("session")
    instance, session, _backend = _server_and_session(server_mod, session_mod)
    now = 1.0
    original_sleep = asyncio.sleep
    monkeypatch.setattr(server_mod, "monotonic", lambda: now)
    instance.stt_backend = "faster_whisper"
    instance.buffer_timeout_ms = 500
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) * 2, 16000, backend_name="faster_whisper"
    )
    previous = asyncio.create_task(asyncio.Event().wait())
    session.response_tasks.add(previous)
    release = asyncio.Event()
    started = asyncio.Event()

    async def handle_final(*_args, **_kwargs):
        started.set()
        await release.wait()

    instance._handle_final_transcript = handle_final

    async def advance_clock(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(server_mod.asyncio, "sleep", advance_clock)
    instance._schedule_idle_finalizer(object(), session, None, "llm")
    idle = session.idle_task
    await original_sleep(0)
    await idle
    await started.wait()

    assert previous.cancelled()
    active = [task for task in session.response_tasks if task is not previous]
    assert len(active) == 1
    assert not active[0].done()
    release.set()
    await active[0]
    await original_sleep(0)
    assert active[0] not in session.response_tasks


@pytest.mark.parametrize("words, warns", [(140, False), (160, True)])
def test_faster_whisper_warns_once_when_a_hint_is_long_enough_to_be_trimmed(monkeypatch, caplog, words, warns):
    import logging

    stt = _load("stt_backends")
    monkeypatch.setenv("FASTER_WHISPER_INITIAL_PROMPT", " ".join(["Priya"] * words))
    monkeypatch.delenv("FASTER_WHISPER_HOTWORDS", raising=False)
    caplog.set_level(logging.WARNING)
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en")
    backend.model = Mock()
    backend.model.transcribe.return_value = ([], None)
    backend._initialized = True
    backend.transcribe_pcm16(b"\x00\x00" * 16000)
    backend.transcribe_pcm16(b"\x00\x00" * 16000)
    trimmed = [r for r in caplog.records if "FASTER_WHISPER_INITIAL_PROMPT" in r.getMessage()]
    assert len(trimmed) == (1 if warns else 0)



def _fake_whisper(monkeypatch, stt, *models):
    whisper_model = Mock(side_effect=list(models))
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=whisper_model))
    monkeypatch.setattr(stt.os, "makedirs", Mock())
    return whisper_model


def _cuda_backend(stt, cpu_fallback="lazy"):
    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cuda", cpu_fallback=cpu_fallback)
    backend.model = Mock()
    backend._initialized, backend._device = True, "cuda"
    return backend


@pytest.mark.parametrize("fallback, loads", [("preload", 2), ("lazy", 1), ("off", 1)])
def test_faster_whisper_warms_up_cuda_and_preloads_cpu_copy_only_when_asked(monkeypatch, fallback, loads):
    stt = _load("stt_backends")
    gpu_model, cpu_model = Mock(), Mock()
    consumed = []

    def warmup():
        consumed.append(True)
        yield SimpleNamespace(text="")

    gpu_model.transcribe.return_value = (warmup(), None)
    whisper_model = _fake_whisper(monkeypatch, stt, gpu_model, cpu_model)

    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cuda", cpu_fallback=fallback)

    assert backend.initialize() is True
    (audio,), kwargs = gpu_model.transcribe.call_args
    assert consumed == [True]
    assert len(audio) == 16000 and not audio.any() and kwargs["temperature"] == 0
    assert whisper_model.call_count == loads
    if fallback == "preload":
        cpu_kwargs = whisper_model.call_args.kwargs
        assert (cpu_kwargs["device"], cpu_kwargs["compute_type"], cpu_kwargs["local_files_only"]) == ("cpu", "int8", True)
        assert backend._cpu_model is cpu_model
    else:
        assert backend._cpu_model is None


def test_faster_whisper_failed_warm_up_still_initializes(monkeypatch):
    stt = _load("stt_backends")
    gpu_model = Mock()
    gpu_model.transcribe.side_effect = RuntimeError("CUDA failed with error out of memory")
    _fake_whisper(monkeypatch, stt, gpu_model)

    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cuda")

    assert backend.initialize() is True and backend.model is gpu_model


def test_faster_whisper_cpu_init_skips_warm_up(monkeypatch):
    stt = _load("stt_backends")
    whisper_model = _fake_whisper(monkeypatch, stt, Mock())

    backend = stt.FasterWhisperSTTBackend(model_size="tiny.en", device="cpu", cpu_fallback="preload")

    assert backend.initialize() is True
    assert whisper_model.call_count == 1
    backend.model.transcribe.assert_not_called()


def test_faster_whisper_cpu_fallback_comes_from_env(monkeypatch, caplog):
    stt = _load("stt_backends")
    monkeypatch.setenv("FASTER_WHISPER_CPU_FALLBACK", " Preload ")
    assert stt.FasterWhisperSTTBackend(device="cuda")._cpu_fallback == "preload"
    monkeypatch.setenv("FASTER_WHISPER_CPU_FALLBACK", "sometimes")
    assert stt.FasterWhisperSTTBackend(device="cuda")._cpu_fallback == "lazy"
    assert "FASTER_WHISPER_CPU_FALLBACK" in caplog.text


@pytest.mark.parametrize("error", [
    "CUDA failed with error out of memory",
    "cuDNN failed with status CUDNN_STATUS_ALLOC_FAILED",
])
def test_faster_whisper_retries_an_utterance_on_cpu_after_cuda_oom(error):
    stt = _load("stt_backends")
    backend = _cuda_backend(stt)
    backend.model.transcribe.side_effect = RuntimeError(error)
    backend._cpu_model = Mock()
    backend._cpu_model.transcribe.return_value = (iter([SimpleNamespace(text=" Put me through to Priya")]), None)

    assert backend.transcribe_pcm16(b"\x00\x00" * 16000) == "Put me through to Priya"
    assert backend._cpu_model.transcribe.call_args.kwargs == backend.model.transcribe.call_args.kwargs


def test_faster_whisper_oom_while_reading_segments_falls_back_in_every_path():
    stt = _load("stt_backends")

    def failing_segments():
        raise RuntimeError("CUDA failed with error out of memory")
        yield  # pragma: no cover

    backend = _cuda_backend(stt)
    backend.model.transcribe.side_effect = lambda *a, **k: (failing_segments(), None)
    backend._cpu_model = Mock()
    backend._cpu_model.transcribe.side_effect = lambda *a, **k: ([SimpleNamespace(text="hello")], None)

    assert backend.transcribe_pcm16(b"\x00\x00" * 16000) == "hello"
    assert backend.process_audio(b"\x00\x00" * 32000) == {"type": "partial", "text": "hello"}
    assert backend.finalize()["text"] == "hello"
    assert backend._cpu_model.transcribe.call_count == 3


def test_faster_whisper_lazy_fallback_loads_cpu_copy_on_first_oom(monkeypatch):
    stt = _load("stt_backends")
    cpu_model = Mock()
    cpu_model.transcribe.return_value = ([SimpleNamespace(text="hello")], None)
    whisper_model = _fake_whisper(monkeypatch, stt, cpu_model)
    backend = _cuda_backend(stt)
    backend.model.transcribe.side_effect = RuntimeError("CUDA failed with error out of memory")

    assert backend.transcribe_pcm16(b"\x00\x00" * 16000) == "hello"
    assert whisper_model.call_args.kwargs["device"] == "cpu"
    assert whisper_model.call_args.kwargs["local_files_only"] is True
    backend.shutdown()
    assert backend._cpu_model is None


def test_faster_whisper_keeps_the_cuda_error_when_the_cpu_copy_fails_to_load(monkeypatch):
    stt = _load("stt_backends")
    backend = _cuda_backend(stt)
    cuda_error = RuntimeError("CUDA failed with error out of memory")
    backend.model.transcribe.side_effect = cuda_error
    monkeypatch.setattr(backend, "_load_cpu_model", Mock(side_effect=OSError("cache unreadable")))

    with pytest.raises(RuntimeError) as raised:
        backend._transcribe(b"")
    assert raised.value is cuda_error
    assert backend._cpu_model is None


@pytest.mark.parametrize("device, fallback, error", [
    ("cuda", "lazy", "some other CUDA failure"),
    ("cpu", "lazy", "out of memory"),
    ("cuda", "off", "CUDA failed with error out of memory"),
])
def test_faster_whisper_other_errors_do_not_fall_back(device, fallback, error):
    stt = _load("stt_backends")
    backend = _cuda_backend(stt, fallback)
    backend._device = device
    backend.model.transcribe.side_effect = RuntimeError(error)
    backend._cpu_model = Mock()

    assert backend.transcribe_pcm16(b"\x00\x00" * 16000) == ""
    backend._cpu_model.transcribe.assert_not_called()


def test_batch_worker_turns_off_the_cpu_fallback(monkeypatch):
    stt = _load("stt_backends")
    worker = _load("batch_stt_worker")
    backend_cls = Mock()
    backend_cls.return_value.transcribe_pcm16.return_value = "hello"
    monkeypatch.setattr(stt, "FasterWhisperSTTBackend", backend_cls)
    args = SimpleNamespace(backend="faster_whisper", model="tiny.en", device="cuda", compute_type="int8",
                           configured_language="en", language="")

    assert worker._transcribe(args, b"\x00\x00" * 16000) == "hello"
    assert backend_cls.call_args.kwargs["cpu_fallback"] == "off"


def test_faster_whisper_concurrent_oom_shares_one_cpu_copy(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    stt = _load("stt_backends")
    backend = _cuda_backend(stt)
    barrier = threading.Barrier(2)
    def fail_gpu(*args, **kwargs):
        barrier.wait(timeout=2)
        raise RuntimeError("CUDA out of memory")
    backend.model.transcribe.side_effect = fail_gpu
    cpu = Mock()
    cpu.transcribe.side_effect = lambda *a, **k: (iter([SimpleNamespace(text="hello")]), None)
    loader = Mock(return_value=cpu)
    monkeypatch.setattr(backend, "_load_cpu_model", loader)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: backend.transcribe_pcm16(b"\x00\x00" * 16000), range(2)))
    assert results == ["hello", "hello"]
    loader.assert_called_once()
    assert cpu.transcribe.call_count == 2


@pytest.mark.asyncio
async def test_live_cpu_retry_does_not_block_another_gpu_call():
    stt = _load("stt_backends")
    server, session_mod = _load("server"), _load("session")
    instance, first, _ = _server_and_session(server, session_mod)
    second = session_mod.SessionContext(call_id="other")
    backend = instance.faster_whisper_backend = _cuda_backend(stt)
    for session in (first, second):
        session.stt_segment_in_speech = True
        session.stt_segment_buffer = _frame(2000) * 2
        session.last_request_meta = {"mode": "stt"}
    entered, release = threading.Event(), threading.Event()

    def slow_cpu(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return iter([SimpleNamespace(text="first on cpu")]), None

    def oom():
        raise RuntimeError("CUDA out of memory")
        yield

    backend.model.transcribe.side_effect = [(oom(), None), ([SimpleNamespace(text="next on gpu")], None)]
    backend._cpu_model = Mock()
    backend._cpu_model.transcribe.side_effect = slow_cpu

    async def decode(session):
        result = await instance._finalize_whisper_segment_if_due(session, backend_name="faster_whisper", idle_elapsed=True)
        return result[0]["text"]

    pending = asyncio.create_task(decode(first))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert await asyncio.wait_for(decode(second), timeout=2) == "next on gpu"
        assert not pending.done()
    finally:
        release.set()
    assert await pending == "first on cpu"
    assert backend.model.transcribe.call_count == 2
    assert backend._cpu_model.transcribe.call_count == 1


@pytest.mark.asyncio
async def test_cancelled_live_decode_keeps_native_slot_until_worker_exits():
    stt = _load("stt_backends")
    backend = _cuda_backend(stt)
    slot = asyncio.Lock()
    entered, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        raise RuntimeError("CUDA out of memory")

    backend.model.transcribe.side_effect = blocked
    backend._cpu_model = Mock()
    pending = asyncio.create_task(backend.transcribe_live_pcm16(_frame(2000), slot))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert slot.locked()
    finally:
        release.set()
    await asyncio.wait_for(slot.acquire(), timeout=2)
    slot.release()
    backend._cpu_model.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["stt", "full"])
async def test_recovery_orders_same_session_finals_and_skips_superseded_reply(monkeypatch, mode):
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    backend = instance.faster_whisper_backend = _cuda_backend(_load("stt_backends"))
    instance.stt_backend = "faster_whisper"
    instance._send_json = AsyncMock(return_value=True)
    instance.buffer_timeout_ms = 500
    entered, release = threading.Event(), threading.Event()
    original_sleep = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", AsyncMock())

    def slow_cpu(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return [SimpleNamespace(text="first on cpu")], None

    backend.model.transcribe.side_effect = [
        RuntimeError("CUDA out of memory"), ([SimpleNamespace(text="second on gpu")], None),
    ]
    backend._cpu_model = Mock()
    backend._cpu_model.transcribe.side_effect = slow_cpu
    if mode == "full":
        instance._handle_final_transcript = AsyncMock()
        instance._start_session_response_task = lambda session, coro, **kw: asyncio.create_task(coro)

    async def speak(value):
        await instance._process_stt_stream_whisper_segmented(
            session, _frame(value) * 2, 16000, backend_name="faster_whisper"
        )
        instance._schedule_idle_finalizer(object(), session, str(value), mode)
        timer = session.idle_task
        await original_sleep(0)
        return timer

    first = await speak(2000)
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        second = await speak(3000)
        assert not session.stt_segment_in_speech
        assert not first.done() and not second.done()
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 3)
    await original_sleep(0)
    assert session.stt_final_done is None
    if mode == "stt":
        assert [call.args[1]["text"] for call in instance._send_json.await_args_list] == [
            "first on cpu", "second on gpu",
        ]
    else:
        instance._handle_final_transcript.assert_awaited_once()
        assert instance._send_json.await_args.args[1]["text"] == "first on cpu"
        assert session.llm_messages == [{"role": "user", "content": "first on cpu"}]
        assert instance._handle_final_transcript.await_args.kwargs["text"] == "second on gpu"


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", ["disconnect", "reset", "reload", "switch"])
async def test_stale_queued_cpu_retry_skips_model_admission(retire):
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    backend = instance.faster_whisper_backend = _cuda_backend(_load("stt_backends"))
    session.stt_segment_in_speech = True
    session.stt_segment_buffer = _frame(2000) * 2
    session.last_request_meta = {"mode": "stt"}
    backend.model.transcribe.side_effect = RuntimeError("CUDA out of memory")
    backend._cpu_model = Mock()
    queued = asyncio.Event()
    slot = backend._live_cpu_slot
    acquire = slot.acquire

    async def arriving():
        queued.set()
        return await acquire()

    async with slot:
        slot.acquire = arriving
        pending = asyncio.create_task(instance._finalize_whisper_segment_if_due(
            session, backend_name="faster_whisper", idle_elapsed=True
        ))
        await asyncio.wait_for(queued.wait(), 2)
        if retire == "disconnect":
            session.closed = True
        elif retire == "reset":
            instance._reset_stt_session(session)
        elif retire == "switch":
            instance.stt_backend = "vosk"
        else:
            instance.faster_whisper_backend = None
    assert await asyncio.wait_for(pending, 2) == []
    assert not slot.locked()
    backend._cpu_model.transcribe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("replace", [False, True])
async def test_overtaken_idle_final_only_retires_preexisting_reply(monkeypatch, replace):
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    backend = instance.faster_whisper_backend = _HeldBackend()
    instance._handle_final_transcript = AsyncMock()
    instance._send_json = AsyncMock(return_value=True)
    instance.buffer_timeout_ms = 500
    original_sleep = asyncio.sleep
    monkeypatch.setattr(server.asyncio, "sleep", AsyncMock())
    old = instance._start_session_response_task(session, asyncio.Event().wait(), reason="old")
    await original_sleep(0)
    replacement = None
    try:
        await instance._process_stt_stream_whisper_segmented(
            session, _frame(2000) * 2, 16000, backend_name="faster_whisper"
        )
        instance._schedule_idle_finalizer(object(), session, "second", "full")
        pending = session.idle_task
        assert await asyncio.to_thread(backend.started.wait, 2)
        if replace:
            replacement = instance._start_session_response_task(session, asyncio.Event().wait(), reason="new")
            await original_sleep(0)
        await instance._process_stt_stream_whisper_segmented(
            session, _frame(3000) * 2, 16000, backend_name="faster_whisper"
        )
        await original_sleep(0)
        assert old.cancelled()
        if replace:
            assert not replacement.done()
        backend.release.set()
        await asyncio.wait_for(pending, 2)
        await original_sleep(0)
        assert old.cancelled()
        if replace:
            assert not replacement.done()
        instance._handle_final_transcript.assert_not_called()
        assert session.stt_segment_buffer == _frame(3000) * 2
    finally:
        backend.release.set()
        tasks = list(session.response_tasks)
        instance._cancel_session_response_tasks(session, reason="teardown")
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_empty_full_idle_final_leaves_earlier_reply_running(monkeypatch):
    server, session_mod = _load("server"), _load("session")
    instance, session, backend = _server_and_session(server, session_mod)
    monkeypatch.setattr(server.asyncio, "sleep", AsyncMock())
    backend.transcribe_pcm16 = Mock(return_value="")
    old = instance._start_session_response_task(session, asyncio.Event().wait(), reason="old")
    try:
        await instance._process_stt_stream_whisper_segmented(
            session, _frame(2000) * 2, 16000, backend_name="faster_whisper"
        )
        instance._schedule_idle_finalizer(object(), session, None, "full")
        await session.idle_task
        backend.transcribe_pcm16.assert_called_once()
        assert not session.stt_prior_responses
        assert not old.done()
    finally:
        old.cancel()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_deferred_full_idle_publish_rechecks_backend(monkeypatch):
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    monkeypatch.setattr(server.asyncio, "sleep", AsyncMock())
    instance._send_json = AsyncMock(return_value=True)
    deferred = []
    instance._start_session_response_task = lambda session, coro, **kw: deferred.append(coro)
    await instance._process_stt_stream_whisper_segmented(
        session, _frame(2000) * 2, 16000, backend_name="faster_whisper"
    )
    instance._schedule_idle_finalizer(object(), session, None, "full")
    await session.idle_task
    instance.stt_backend = "vosk"
    await deferred.pop()
    instance._send_json.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["stop", "same_id", "rebind", "barge"])
async def test_cuda_inline_endpoint_accepts_controls_before_retry_returns(action):
    import json

    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    instance._live_session_ids = {id(session)}
    instance._batch_reserved = False
    instance.mock_models = False
    instance.ws_auth_token = None
    instance._ingress_rms_count = 0
    instance.config.stt_segment_max_ms = 300
    backend = instance.faster_whisper_backend = _cuda_backend(_load("stt_backends"))
    instance._send_json = AsyncMock(return_value=True)
    instance._handle_final_transcript = AsyncMock()
    protocol = _load("ws_protocol").WebSocketProtocol(instance)
    backend.model.transcribe.side_effect = RuntimeError("CUDA out of memory")
    entered, release = threading.Event(), threading.Event()

    def hold(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return [SimpleNamespace(text="first caller")], None

    backend._cpu_model = Mock()
    backend._cpu_model.transcribe.side_effect = hold
    try:
        await asyncio.wait_for(instance._handle_audio_payload(
            object(), session, {"call_id": "first", "mode": "full", "rate": 16000},
            incoming_bytes=_frame(2000) * 2,
        ), 2)
        assert await asyncio.to_thread(entered.wait, 2)
        tasks = list(session.stt_final_tasks)
        assert tasks and not session.stt_segment_in_speech
        if action != "rebind":
            await protocol.handle_json_message(None, session, json.dumps({
                "type": "barge_in", "call_id": "first",
                "reason": "interrupt" if action == "barge" else "stop_session",
            }))
            assert instance._send_json.await_args.args[1]["type"] == "barge_in_ack"
        if action != "barge":
            await protocol.handle_json_message(None, session, json.dumps({
                "type": "set_mode", "mode": "full", "call_id": "first" if action == "same_id" else "next",
            }))
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    instance._handle_final_transcript.assert_not_called()
    finals = [c.args[1] for c in instance._send_json.await_args_list if c.args[1]["type"] == "stt_result"]
    assert [f["call_id"] for f in finals] == (["first"] if action == "barge" else [])


@pytest.mark.asyncio
async def test_reused_cuda_session_ignores_prior_backlog_and_sends_empty_frame_final():
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    instance.mock_models = False
    instance._ingress_rms_count = 0
    instance._send_json = AsyncMock(return_value=True)
    instance.config.stt_segment_max_ms = 300
    backend = instance.faster_whisper_backend = _cuda_backend(_load("stt_backends"))
    backend.model.transcribe.return_value = (iter([]), None)
    held = asyncio.Event()
    old = [asyncio.create_task(held.wait()) for _ in range(4)]
    session.stt_final_tasks.update(dict.fromkeys(old, session.stt_segment_cancel_generation))
    instance._reset_stt_session(session)
    session.stt_audio_owner = session.call_id
    try:
        await asyncio.wait_for(instance._handle_audio_payload(
            object(), session, {"mode": "stt", "rate": 16000},
            incoming_bytes=_frame(2000) * 2,
        ), 2)
        await asyncio.wait_for(asyncio.gather(*(set(session.stt_final_tasks) - set(old))), 2)
        instance._send_json.assert_awaited_once()
        result = instance._send_json.await_args.args[1]
        assert result["text"] == "" and result["is_final"]
    finally:
        held.set()
        await asyncio.gather(*old)


@pytest.mark.asyncio
async def test_speech_after_dispatch_preserves_both_histories_without_reply():
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    instance._send_json = AsyncMock(return_value=True)
    session.stt_segment_generation = 2
    session.stt_segment_buffer = _frame(3000)
    await instance._handle_final_transcript(
        object(), session, None, mode="full", text="order number seven",
        confidence=None, segment_generation=1, is_current=lambda: True,
    )
    assert instance._send_json.await_args.args[1]["text"] == "order number seven"
    assert session.llm_user_turns == ["order number seven"]
    assert session.stt_segment_buffer == _frame(3000)
    assert session.output_generation == 0


@pytest.mark.asyncio
async def test_tool_prompt_is_private_and_cannot_restore_over_later_caller_words():
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    instance.llm_chat_format = ""
    instance.config.llm_infer_timeout_sec = 2
    started, release = asyncio.Event(), asyncio.Event()

    async def infer(prompt):
        assert "fixture-value" in prompt
        started.set()
        await release.wait()
        return "processed"

    instance.process_llm = infer
    instance._emit_llm_response = AsyncMock(return_value=False)
    task = asyncio.create_task(instance._handle_tool_result(object(), session, {
        "call_id": session.call_id, "tool_name": "lookup", "result": {"data": "fixture-value"},
    }))
    await asyncio.wait_for(started.wait(), 1)
    assert not session.llm_messages
    instance._prepare_llm_prompt(session, "additional words")
    release.set()
    await task
    assert session.llm_user_turns == ["additional words"]
    assert "fixture-value" not in str(session.llm_messages)


@pytest.mark.asyncio
async def test_native_cpu_recovery_blocks_batch_even_after_call_stops():
    server, session_mod = _load("server"), _load("session")
    instance, session, _ = _server_and_session(server, session_mod)
    backend = instance.faster_whisper_backend = _cuda_backend(_load("stt_backends"))
    instance._live_session_ids = set()
    instance._batch_reserved = False
    instance._send_json = AsyncMock(return_value=True)
    async with backend._live_cpu_slot:
        await instance._handle_transcribe_request(object(), {
            "request_id": "fixture", "data": "AAA=", "encoding": "pcm_s16le", "sample_rate_hz": 16000,
        })
        assert instance._send_json.await_args.args[1]["error"] == "live_call_active"
    assert not backend.live_retry_active
