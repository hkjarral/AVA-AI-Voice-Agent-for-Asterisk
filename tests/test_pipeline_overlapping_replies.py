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
from src.engine import Engine
from src.pipelines.base import LLMComponent, LLMResponse
from src.tools.registry import ToolRegistry
from src.tools.telephony import deferred_transfer
from tests.test_pipeline_runner_lifecycle import _ResultStreamingStubSTT, _StubResolution
from tests.test_pipeline_tool_continuation import _call, _isolate_cleanup_dedupe, _Tool  # noqa: F401

CALL = "call-overlap"
LEVELS = {"Dinner is at seven.": 3000, "Sam is coming.": 9000, "Saved.": 20000, "Putting you through.": 14000}
FIRST, SECOND, SAVED = 1, 2, 3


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
    """Tone per reply, each at its own level. The first lasts four and a half seconds, the rest half a second."""

    async def synthesize(self, call_id, text, options):
        level = LEVELS[text]
        yield audioop.lin2ulaw(struct.pack("<hh", level, -level) * (18000 if level == 3000 else 2000), 2)


class _Call:
    def __init__(self, engine, session, stt):
        self.engine, self.session, self.stt, self.levels = engine, session, stt, []

    def say(self, text):
        self.stt.results.put_nowait(text)

    def heard(self):
        """Reply numbers in the order heard, with how many 20 ms frames of each."""
        order = []
        for level in self.levels:
            number = next((n for n, x in enumerate(LEVELS.values(), 1) if abs(level - x) < x * 0.1), None)
            if number and (not order or order[-1][0] != number):
                order.append([number, 0])
            if number:
                order[-1][1] += 1
        return order

    def in_history(self, text):
        return any(text in str(m.get("content")) for m in self.session.conversation_history)

    async def start_first_reply(self):
        self.say("what time is dinner tonight please")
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
        prompt="P", greeting=None, tools=["take_message", "blind_transfer"], in_call_http_tools={}, disable_global_in_call_tools=[],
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

    async def write(frame):
        pcm = audioop.ulaw2lin(frame.payload, 2) if len(frame.payload) == 160 else frame.payload
        live.levels.append(audioop.rms(pcm, 2))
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
    assert first_frames >= 40  # the first reply was not cut short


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
    await call.start_first_reply()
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
    await call.until(lambda: done)
    await asyncio.sleep(1.5)
    assert len(done) == 1
    assert [number for number, _ in call.heard()] == [FIRST]
