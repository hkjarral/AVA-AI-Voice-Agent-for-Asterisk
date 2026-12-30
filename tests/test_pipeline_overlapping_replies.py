"""A reply that starts while the previous one is still playing must reach the caller.

Runs the real pipeline runner and playback manager. Only the socket, STT, LLM and TTS are fakes.
"""
import asyncio
import audioop
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import AppConfig
from src.core.models import CallSession
from src.engine import Engine, _PipelineReplyStream
from src.pipelines.base import LLMComponent, LLMResponse
from src.tools.registry import ToolRegistry
from src.tools.telephony import deferred_transfer
from tests.test_pipeline_runner_lifecycle import _ResultStreamingStubSTT, _StubResolution
from tests.test_pipeline_tool_continuation import _call, _isolate_cleanup_dedupe, _Tool  # noqa: F401

CALL = "call-overlap"
LEVELS = {"Dinner is at seven.": 3000, "Sam is coming.": 9000, "Saved.": 20000, "Putting you through.": 14000,
          "Goodbye.": 5500, "Soup, then fish, then cake.": 3000}
SECONDS = {"Dinner is at seven.": 1, "Soup, then fish, then cake.": 4.5, "Goodbye.": 4}  # the rest last half a second
FIRST, SECOND, SAVED, GOODBYE = 1, 2, 3, 5
FIRST_FRAMES = 48  # of 50: the whole first reply


class _LLM(LLMComponent):
    """Answers by what the caller said, so overlapping turns cannot take each other's reply."""

    supports_streaming = True
    supports_stream_result = True

    def __init__(self, tool):
        self.tool = tool

    async def generate(self, call_id, transcript, context, options):
        if "time is dinner" in transcript:
            return LLMResponse(text="Dinner is at seven.")
        if transcript == "yes":
            await asyncio.sleep(0.1)
        if transcript == "yes" or "who is coming" in transcript:
            return LLMResponse(text="Sam is coming.")
        if "whole menu" in transcript:
            return LLMResponse(text="Soup, then fish, then cake.")
        if transcript == "goodbye":
            return LLMResponse(text="Goodbye.")
        if "all for today" in transcript:
            return LLMResponse(text="Goodbye.", tool_calls=[_call("hangup_call", "hangup")])
        if "put me through" in transcript:
            return LLMResponse(text="Sam is coming.", tool_calls=[_call("blind_transfer", "transfer")])
        wanted = 2 if "another" in transcript else 1
        if len(self.tool.calls) >= wanted or not transcript:
            return LLMResponse(text="Saved.")
        words = "Sam is coming." if transcript.endswith("too") else ""
        return LLMResponse(text=words, tool_calls=[_call("take_message", f"save-{wanted}")])

    async def generate_stream(self, call_id, transcript, context, options, *, stream_result):
        response = await self.generate(call_id, transcript, context, options)
        stream_result.tool_calls = list(response.tool_calls or [])
        stream_result.metadata = {"finish_reason": "tool_calls" if response.tool_calls else "stop"}
        if response.text:
            yield response.text


class _TTS:
    """Tone per reply, each at its own level."""

    async def synthesize(self, call_id, text, options):
        level = LEVELS[text]
        yield audioop.lin2ulaw(struct.pack("<hh", level, -level) * int(4000 * SECONDS.get(text, 0.5)), 2)


class _Call:
    def __init__(self, engine, session, stt):
        self.engine, self.session, self.stt, self.levels = engine, session, stt, []

    def say(self, text):
        self.stt.results.put_nowait(text)

    def heard(self):
        """Reply numbers in the order heard, with how many 20 ms frames of each."""
        order = []
        for level, frames in self.levels:
            number = next((n for n, x in enumerate(LEVELS.values(), 1) if abs(level - x) < x * 0.1), None)
            if number and (not order or order[-1][0] != number):
                order.append([number, 0])
            if number:
                order[-1][1] += frames
        return order

    def in_history(self, text):
        return any(text in str(m.get("content")) for m in self.session.conversation_history)

    async def start_first_reply(self, words="what time is dinner tonight please"):
        self.say(words)
        await self.until(self.heard)

    async def until(self, condition):
        for _ in range(900):
            if condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"condition not met, heard {self.heard()}")


@pytest.fixture(params=[True, False], ids=["streamed-llm", "serial-llm"])
async def call(monkeypatch, request):
    engine = Engine(AppConfig(
        default_provider="local", providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "a"},
        llm={"initial_greeting": "", "prompt": "P", "model": "m"}, pipelines={"p": {}}, active_pipeline="p",
        audio_transport="audiosocket", downstream_mode="stream",
        streaming={"pipeline_streaming_overlap": request.param},
    ))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    tool = _Tool("take_message", {"status": "success", "message": "saved"})
    resolution = _StubResolution(
        stt_adapter=stt, stt_options={"streaming": True, "chunk_ms": 80}, llm_adapter=_LLM(tool), tts_adapter=_TTS(),
    )
    resolution.llm_options = {"aggregation_timeout_sec": 0.05}
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *_a, **_k: resolution)
    monkeypatch.setattr(engine.transport_orchestrator, "get_context_config", lambda *_a, **_k: SimpleNamespace(
        prompt="P", greeting=None, tools=["take_message", "blind_transfer", "hangup_call"], in_call_http_tools={},
        disable_global_in_call_tools=[],
    ))
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    session = CallSession(call_id=CALL, caller_channel_id=CALL)
    session.pipeline_name, session.context_name, session.audiosocket_conn_id = "p", "agent", "conn"
    session.audio_capture_enabled, session.tool_runtime_config = True, {"tools": {}}
    session.media_rx_confirmed = True  # a barge-in is ignored without it
    session.tool_runtime_registry = ToolRegistry.isolated()
    live = _Call(engine, session, stt)
    live.tool, live.transfer = tool, _Tool("blind_transfer", {"status": "success"})
    session.tool_runtime_registry.register_instance(tool)
    session.tool_runtime_registry.register_instance(live.transfer)
    session.tool_runtime_registry.register_instance(
        _Tool("hangup_call", {"status": "success", "next_step": "hangup", "will_hangup": True, "message": "Goodbye."}))

    async def write(frame):
        pcm = audioop.ulaw2lin(frame.payload, 2) if len(frame.payload) == 160 else frame.payload
        # A busy machine can pad a frame with silence, so count its loud samples rather than whole frames.
        loud = sum(1 for (sample,) in struct.iter_unpack("<h", pcm) if abs(sample) > 500)
        live.levels.append((audioop.max(pcm, 2), loud / 160))
        return True

    playback = engine.streaming_playback_manager
    playback.audiosocket_server, playback.audio_transport = object(), "audiosocket"
    monkeypatch.setattr(playback, "_selected_output_transport", lambda: SimpleNamespace(write=write))
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), 2)
    yield live
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_reply_to_words_said_during_a_reply_is_heard_after_it(call):
    await call.start_first_reply()
    call.say("and who is coming to dinner tonight")
    await call.until(lambda: len(call.heard()) == 2 and call.heard()[1][1] >= 20)
    (first, first_frames), (second, _) = call.heard()
    assert (first, second) == (FIRST, SECOND)
    assert first_frames >= FIRST_FRAMES


@pytest.mark.asyncio
async def test_waiting_reply_does_not_hold_up_the_turns_tool(call):
    await call.start_first_reply()
    call.say("please save a message for Sam")
    await call.until(lambda: call.tool.calls)
    assert call.heard()[0][1] < 40  # the first reply is still playing
    call.say("and who is coming to dinner tonight")
    await call.until(lambda: call.heard()[-1][0] == SECOND and call.heard()[-1][1] >= 20)
    assert len(call.tool.calls) == 1
    assert call.in_history("save a message for Sam")


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["", " too"], ids=["tool-only", "with-words"])
async def test_two_saves_and_a_question_during_a_reply_all_get_done(call, ending):
    await call.start_first_reply("what is the whole menu tonight please")
    call.say("please save a message for Sam" + ending)
    await call.until(lambda: len(call.tool.calls) == 1)
    call.say("please save another message for Sam" + ending)
    await call.until(lambda: len(call.tool.calls) == 2)
    # It does not wait for the first save's own answer, which is out of date by now.
    assert [number for number, _ in call.heard()] == [FIRST] and call.heard()[0][1] < 200  # still playing
    call.say("and who is coming to dinner tonight")
    await call.until(lambda: call.heard()[-1][0] == SECOND and call.heard()[-1][1] >= 20)
    assert len(call.tool.calls) == 2
    assert call.in_history("another message for Sam")


@pytest.mark.asyncio
async def test_waiting_reply_and_tool_answer_are_both_heard(call):
    await call.start_first_reply()
    call.say("yes")  # too short to answer at once: its timer runs this turn beside the next one
    await asyncio.sleep(0.1)
    call.say("please save a message for Sam")
    await call.until(lambda: len(call.heard()) == 3 and call.heard()[2][1] >= 20)
    assert sorted(number for number, _ in call.heard()) == [FIRST, SECOND, SAVED]
    assert all(frames >= 20 for _, frames in call.heard())


@pytest.mark.asyncio
async def test_barge_in_retires_a_waiting_reply_but_keeps_the_callers_words(call):
    await call.start_first_reply()
    call.say("and who is coming to dinner tonight")
    await call.until(lambda: call.in_history("Sam is coming."))
    await call.engine._apply_barge_in_action(CALL, source="test", reason="test")
    await asyncio.sleep(0.6)
    assert [number for number, _ in call.heard()] == [FIRST]
    assert call.heard()[0][1] < 40
    assert call.in_history("who is coming")
    call.say("please save a message for Sam")
    await call.until(lambda: call.heard()[-1][0] == SAVED and call.heard()[-1][1] >= 20)


@pytest.mark.asyncio
@pytest.mark.parametrize("deferred", [False, True], ids=["direct", "deferred"])
async def test_transfer_withdraws_the_replies_still_waiting(call, monkeypatch, deferred):
    engine, session, done = call.engine, call.session, []

    async def execute(_params, context):
        if not deferred:
            done.append("direct")
            return {"status": "success"}
        await deferred_transfer.store_pending_deferred_transfer(context, deferred_transfer.build_deferred_transfer_action(
            source_tool="blind_transfer", commit_tool="blind_transfer", transfer_type="extension", target="600",
            description="Sam",
        ))
        return {"status": "success", "message": "Putting you through.",
                deferred_transfer.DEFERRED_TRANSFER_RESULT_KEY: session.pending_deferred_transfer}

    async def commit(_context):
        done.append([number for number, _ in call.heard()])
        session.pending_deferred_transfer = None
        return {"status": "success"}

    monkeypatch.setattr(call.transfer, "execute", execute)
    monkeypatch.setattr(deferred_transfer, "commit_pending_deferred_transfer", commit)
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="playback"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))
    await call.start_first_reply()
    call.say("yes")  # its turn runs beside the next one, so two replies are waiting
    await asyncio.sleep(0.1)
    call.say("please put me through to Sam")
    await call.until(lambda: done and call.heard()[0][1] >= FIRST_FRAMES)
    await asyncio.sleep(1.5)  # long enough for a waiting reply to start
    assert len(done) == 1
    assert [number for number, _ in call.heard()] == [FIRST]


@pytest.mark.asyncio
@pytest.mark.parametrize("ended_by", ["barge-in", "withdrawal"])
async def test_reply_retired_while_its_stream_starts_leaves_nothing_behind(call, monkeypatch, ended_by):
    engine, coordinator = call.engine, call.engine.streaming_playback_manager.conversation_coordinator
    muted, release, on_tts_start = asyncio.Event(), asyncio.Event(), coordinator.on_tts_start

    async def slow_start(*args):
        result = await on_tts_start(*args)
        muted.set()
        await release.wait()
        return result

    monkeypatch.setattr(coordinator, "on_tts_start", slow_start)
    queue = asyncio.Queue(maxsize=256)
    reply = _PipelineReplyStream(engine, CALL, call.session, queue, "mulaw", 8000)
    await reply.put(await _TTS().synthesize(CALL, "Sam is coming.", {}).__anext__())
    await asyncio.wait_for(muted.wait(), 2)
    if ended_by == "barge-in":
        await engine._apply_barge_in_action(CALL, source="test", reason="test")
    else:
        await reply.stop()
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait([reply.opening], timeout=5)
    await asyncio.sleep(0.3)
    assert reply.opening.done() and not call.heard()
    assert not engine.streaming_playback_manager.is_stream_active(CALL)
    session = await engine.session_store.get_by_call_id(CALL)
    assert not session.tts_tokens and session.audio_capture_enabled  # the caller is not left muted


@pytest.mark.asyncio
@pytest.mark.parametrize("ticks", range(4))
@pytest.mark.parametrize("ended_by", ["barge-in", "withdrawal"])
async def test_reply_retired_during_startup_does_not_cut_off_the_next_one(call, ended_by, ticks):
    engine, manager = call.engine, call.engine.streaming_playback_manager
    gated, release = asyncio.Event(), asyncio.Event()
    on_tts_start = manager.conversation_coordinator.on_tts_start

    async def slow_start(*args):
        result = await on_tts_start(*args)
        gated.set()
        await release.wait()
        return result

    async def reply(text):
        stream = _PipelineReplyStream(engine, CALL, call.session, asyncio.Queue(maxsize=256), "mulaw", 8000)
        await stream.put(await _TTS().synthesize(CALL, text, {}).__anext__())
        return stream

    manager.conversation_coordinator.on_tts_start = slow_start
    retired = await reply("Sam is coming.")
    await asyncio.wait_for(gated.wait(), 2)
    release.set()
    for _ in range(ticks):
        await asyncio.sleep(0)
    if ended_by == "barge-in":
        await engine._apply_barge_in_action(CALL, source="test", reason="test")
    else:
        await retired.stop()
    following = await reply("Dinner is at seven.")
    done = following.completion()
    await following.put(None)
    await following.opened()
    # A producer left over from the retired reply would end this one when it times out.
    producers = [task for task in asyncio.all_tasks() if task.get_coro().__name__ == "_stream_audio_loop"]
    assert len(producers) == 1
    assert await asyncio.wait_for(done, 6)
    assert call.heard()[-1][0] == FIRST and call.heard()[-1][1] >= FIRST_FRAMES


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [True, False])
async def test_implicit_goodbye_requires_current_turn_after_queue_wait(call, monkeypatch, interrupt):
    ended = AsyncMock(return_value=True)
    monkeypatch.setattr(call.engine, "_terminate_call_after_audio", ended)
    waiting = asyncio.Event()
    original = _PipelineReplyStream.started

    async def observe_wait(reply):
        if reply.waits:
            waiting.set()
        await original(reply)

    monkeypatch.setattr(_PipelineReplyStream, "started", observe_wait)
    await call.start_first_reply("please tell me the whole menu")
    call.say("goodbye")
    await asyncio.wait_for(waiting.wait(), 3)
    if interrupt:
        await call.engine._apply_barge_in_action(CALL, source="test", reason="test")
        call.say("who is coming to dinner tonight please")
        await call.until(lambda: call.heard()[-1][0] == SECOND)
        ended.assert_not_awaited()
        assert GOODBYE not in [number for number, _ in call.heard()]
    else:
        await call.until(lambda: ended.await_count)
        ended.assert_awaited_once()
        assert ended.await_args.kwargs["reason"] == "pipeline_farewell_without_tool"


@pytest.mark.asyncio
async def test_goodbye_that_waited_is_played_once_and_in_full(call, monkeypatch):
    again, ended = AsyncMock(return_value=True), AsyncMock(return_value=True)
    monkeypatch.setattr(call.engine, "_play_pipeline_completion_farewell", again)
    monkeypatch.setattr(call.engine, "_terminate_call_after_audio", ended)
    await call.start_first_reply()
    call.say("no thank you that is all for today")
    await call.until(lambda: call.heard()[-1][0] == GOODBYE)
    await call.until(lambda: ended.await_count)
    assert call.heard()[0][1] >= FIRST_FRAMES and call.heard()[1][1] >= 190
    again.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["cancel", "reject", "error"])
async def test_rtp_startup_rollback_before_registration(call, monkeypatch, end):
    engine = call.engine
    manager = engine.streaming_playback_manager
    manager.audio_transport = "externalmedia"
    coordinator = manager.conversation_coordinator
    original = coordinator.on_tts_start
    gated = asyncio.Event()

    async def blocked(*args):
        assert await original(*args)
        gated.set()
        if end == "cancel":
            await asyncio.Event().wait()
        if end == "error":
            raise RuntimeError("setup failed")
        return False

    monkeypatch.setattr(coordinator, "on_tts_start", blocked)
    reply = _PipelineReplyStream(engine, CALL, call.session, asyncio.Queue(), "mulaw", 8000)
    await asyncio.wait_for(gated.wait(), 2)
    if end == "cancel":
        await reply.stop()
    await asyncio.wait([reply.opening], timeout=6)
    assert reply.opening.done()
    assert not call.session.tts_tokens and call.session.audio_capture_enabled
    assert not call.session.streaming_started and call.session.current_stream_id is None
    for resources in (manager.active_streams, manager.keepalive_tasks, manager.jitter_buffers,
                      getattr(manager, "adaptive_controllers", {}), getattr(manager, "stream_characterizers", {})):
        assert CALL not in resources
    assert not call.heard()


@pytest.mark.asyncio
async def test_slow_goodbye_still_playing_is_never_replayed(call, monkeypatch):
    again, ended = AsyncMock(return_value=True), AsyncMock(return_value=True)
    monkeypatch.setattr(call.engine, "_play_pipeline_completion_farewell", again)
    monkeypatch.setattr(call.engine, "_terminate_call_after_audio", ended)
    # Accelerate the deadline independently of the pacer.
    monkeypatch.setattr(_PipelineReplyStream, "farewell_timeout", lambda self: 0.15)
    await call.start_first_reply()
    call.say("no thank you that is all for today")
    await call.until(lambda: ended.await_count)
    assert call.engine.streaming_playback_manager.is_stream_active(CALL)
    again.assert_not_awaited()
    assert ended.await_args.kwargs["audio_drain_confirmed"] is False
    assert not ended.await_args.kwargs.get("audio_already_drained")


@pytest.mark.asyncio
async def test_long_queued_farewell_budget_uses_audio_and_is_bounded(call):
    await call.start_first_reply()
    reply = _PipelineReplyStream(call.engine, CALL, call.session, asyncio.Queue(), "mulaw", 8000)
    try:
        await reply.put(bytes(8000 * 35))
        assert 35 < reply.farewell_timeout() < 45
        await reply.put(bytes(8000 * 120))
        assert reply.farewell_timeout() == 120
    finally:
        await reply.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [True], indirect=True)
async def test_barge_in_during_queued_synthesis_keeps_only_caller_words(call, monkeypatch):
    original = _TTS.synthesize
    pending, release = asyncio.Event(), asyncio.Event()

    async def hold_second(self, call_id, text, options):
        if text == "Sam is coming.":
            pending.set()
            await release.wait()
        async for chunk in original(self, call_id, text, options):
            yield chunk

    monkeypatch.setattr(_TTS, "synthesize", hold_second)
    await call.start_first_reply()
    words = "please save a message for Sam too"
    call.say(words)
    await asyncio.wait_for(pending.wait(), 2)
    call.session.conversation_history.append({"role": "assistant", "content": "Concurrent announcement"})
    await call.engine._apply_barge_in_action(CALL, source="test", reason="test")
    release.set()
    await call.until(lambda: call.in_history(words))
    assert sum(m.get("content") == words for m in call.session.conversation_history) == 1
    assert call.in_history("Concurrent announcement")
    assert not call.in_history("Sam is coming.")
    assert not call.tool.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [True], indirect=True)
async def test_simultaneous_openings_wait_even_before_lock_acquisition(call):
    pending = set()
    first, second = [
        _PipelineReplyStream(call.engine, CALL, call.session, asyncio.Queue(), "mulaw", 8000,
                             openings=pending)
        for _ in range(2)
    ]
    try:
        assert not first.waits and second.waits
        assert pending == {first.opening, second.opening}
    finally:
        await first.stop()
        await second.stop()
        await asyncio.gather(first.opening, second.opening, return_exceptions=True)
    assert not pending


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [False], indirect=True)
@pytest.mark.parametrize("interrupt", [False, True])
async def test_serial_retry_queues_recovered_audio_behind_the_first_reply(call, monkeypatch, interrupt):
    original = _TTS.synthesize
    retry, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts = []

    async def fail_once(self, call_id, text, options):
        if text == "Sam is coming.":
            attempts.append(text)
            if len(attempts) == 1:
                raise RuntimeError("synthetic TTS failure")
            retry.set()
            await release.wait()
        async for chunk in original(self, call_id, text, options):
            yield chunk
        if text == "Sam is coming.":
            finished.set()

    files = AsyncMock(return_value="unexpected")
    monkeypatch.setattr(call.engine.playback_manager, "play_audio", files)
    monkeypatch.setattr(_TTS, "synthesize", fail_once)
    await call.start_first_reply()
    call.say("and who is coming to dinner tonight")
    await asyncio.wait_for(retry.wait(), 2)
    assert call.engine.streaming_playback_manager.is_stream_active(CALL)
    if interrupt:
        await call.engine._apply_barge_in_action(CALL, source="test", reason="test")
    release.set()
    await asyncio.wait_for(finished.wait(), 2)
    if not interrupt:
        await call.until(lambda: call.heard()[-1][0] == SECOND and call.heard()[-1][1] >= 20)
        assert call.heard()[0][1] >= FIRST_FRAMES
        assert [number for number, _ in call.heard()] == [FIRST, SECOND]
    else:
        call.say("please save a message for Sam")
        await call.until(lambda: call.heard()[-1][0] == SAVED)
        assert [number for number, _ in call.heard()] == [FIRST, SAVED]
    assert len(attempts) == 2
    files.assert_not_awaited()
