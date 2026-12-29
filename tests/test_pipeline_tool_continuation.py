"""Modular pipeline tool continuation (#1004), run with transfer and message recovery disabled.

After an in-call tool result the continuation request must carry the call's own Agent prompt and tool
allowlist, and every follow-up tool the continuation executes must be spoken (its ``speak``) or returned
to the model, up to a fixed follow-up budget.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import AppConfig
from src.core.models import CallSession
from src.engine import PIPELINE_TOOL_FOLLOWUP_LIMIT, Engine
from src.pipelines.base import LLMComponent, LLMResponse
from src.tools.base import Tool, ToolCategory, ToolDefinition
from src.tools.registry import ToolRegistry

from tests.test_pipeline_runner_lifecycle import _ResultStreamingStubSTT, _StubResolution

CALL = "call-continuation"
AGENT_PROMPT = "AGENT PROMPT: after check_pin passes, call read_messages."
ALLOWED = ["check_pin", "read_messages"]


@pytest.fixture(autouse=True)
def _isolate_cleanup_dedupe(monkeypatch):
    monkeypatch.setattr("src.engine._cleanup_completed_at", {})


class _Tool(Tool):
    def __init__(self, name, result):
        self.name, self.result, self.calls = name, result, []

    @property
    def definition(self):
        return ToolDefinition(name=self.name, description=self.name, category=ToolCategory.BUSINESS)

    async def execute(self, parameters, context):
        self.calls.append(dict(parameters))
        result = self.result(context) if callable(self.result) else self.result
        if isinstance(result, Exception):
            raise result
        return dict(result)


def _call(name, call_id):
    return {"id": call_id, "name": name, "parameters": {}}


class _ScriptedLLM(LLMComponent):
    """Returns the scripted responses in order, then empty replies; records every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    async def generate(self, call_id, transcript, context, options):
        self.requests.append({"transcript": transcript, "context": context, "options": dict(options or {})})
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(text="", tool_calls=[])


class _ByteTTS:
    async def synthesize(self, call_id, text, options):
        yield b"\x7f" * 160


class _TextTTS(_ByteTTS):
    """Records the text sent to TTS."""

    def __init__(self):
        self.texts = []

    async def synthesize(self, call_id, text, options):
        self.texts.append(text)
        yield b"\x7f" * 160


async def _run(
    monkeypatch, llm, tools, *, streaming=True, context_tools=ALLOWED, settle=0.3, verified=True,
    tts=None, tts_options=None, tools_cfg=None, transcript="My PIN is ready", play_result=None,
    real_stream=False, stream_completed=True, drain_hook=None, filler=False, watchdog=None, legacy_transcript=False, guardrail=None,
):
    engine = Engine(
        AppConfig(
            default_provider="local",
            providers={"local": {"enabled": True}},
            asterisk={"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "a"},
            llm={"initial_greeting": "", "prompt": "GLOBAL PROMPT", "model": "gpt-4o"},
            pipelines={"p": {}},
            active_pipeline="p",
            audio_transport="audiosocket",
        )
    )
    if watchdog is not None:
        engine.no_input_watchdog = watchdog
    engine.config.streaming.pipeline_filler_enabled = filler
    engine.config.streaming.pipeline_filler_phrases = ["Please wait."]
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    resolution = _StubResolution(
        stt_adapter=stt, stt_options={"streaming": True, "chunk_ms": 80}, llm_adapter=llm, tts_adapter=tts or _ByteTTS()
    )
    resolution.tts_options = dict(tts_options or {})
    # Pipeline defaults that differ from the Agent: a continuation must never fall back to these.
    resolution.llm_options = {"system_prompt": "PIPELINE PROMPT", "tools": ["unlisted_tool"]}
    if guardrail is not None:
        resolution.llm_options["hangup_call_guardrail"] = guardrail
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *a, **k: resolution)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *a, **k: SimpleNamespace(
            prompt=AGENT_PROMPT, greeting=None, tools=list(context_tools),
            in_call_http_tools={}, disable_global_in_call_tools=[],
        ),
    )
    monkeypatch.setattr(engine, "_pipeline_tts_uses_streaming", lambda pipeline: streaming)
    spoken = []

    async def stream_text(call_id, session, pipeline, text, *, owner_check=None, on_first_chunk=None, require_complete=False):
        if owner_check is not None:
            assert owner_check()
        spoken.append(text)
        if on_first_chunk:
            await on_first_chunk()

    played = []

    async def play_audio(call_id, audio, tag, owner_check=None, **kwargs):
        played.append((tag, bytes(audio)))
        if owner_check is not None and not owner_check():
            return None
        if play_result is not None and tag in play_result:
            return play_result[tag]
        spoken.append(tag)
        return f"pb-{len(spoken)}"

    if real_stream:
        manager = engine.streaming_playback_manager

        def completion(call_id, stream_id):
            status = asyncio.get_running_loop().create_future()
            status.set_result(stream_completed)
            return status

        monkeypatch.setattr(manager, "stream_completion", completion)
        manager.test_reuse = []
        manager.test_queue = None

        async def start_stream(call_id, queue, **kwargs):
            reuse = kwargs.get("reuse_existing", True)
            manager.test_reuse.append(reuse)
            # An active stream keeps its original queue until it drains.
            if reuse and getattr(manager, "test_queue", None) is not None:
                return "owned-stream"
            manager.test_queue = queue
            return "owned-stream"

        async def stop_stream(call_id, **kwargs):
            if drain_hook is not None and kwargs.get("drain"):
                result = await drain_hook(engine, session)
                if result is not None:
                    manager.test_queue = None
                    return result
            if manager.test_queue is None:
                return
            while not manager.test_queue.empty():
                chunk = manager.test_queue.get_nowait()
                if chunk:
                    spoken.append(chunk)
            manager.test_queue = None
            return True

        monkeypatch.setattr(manager, "start_streaming_playback", start_stream)
        monkeypatch.setattr(manager, "stop_streaming_playback", stop_stream)
        monkeypatch.setattr(manager, "is_stream_active", lambda *_: manager.test_queue is not None)
    else:
        monkeypatch.setattr(engine, "_stream_pipeline_tts_text", stream_text)
    monkeypatch.setattr(engine.playback_manager, "play_audio", play_audio)
    wait_end = AsyncMock(return_value=True)
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", wait_end)
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)

    session = CallSession(call_id=CALL, caller_channel_id=CALL)
    session.pipeline_name = "p"
    session.context_name = "agent"
    # Recovery disabled: no transfer.structured_recovery and no message_recovery.
    session.tool_runtime_config = {"tools": dict(tools_cfg or {})}
    registry = ToolRegistry.isolated()
    for tool in tools:
        registry.register_instance(tool)
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)
    engine.spoken, engine.played, engine.wait_end = spoken, played, wait_end
    if tts is not None:
        tts.session = session
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    # A plain streaming STT final carries no speech generation (verified=False).
    if legacy_transcript:
        engine._pipeline_transcript_queues[CALL].put_nowait(transcript)
    else:
        engine._queue_pipeline_transcript(
            session, transcript, session.pipeline_speech_generation if verified else None
        )
    # Let the turn and all continuations finish (the scripted LLM answers immediately).
    for _ in range(int(settle / 0.02)):
        await asyncio.sleep(0.02)
    return engine, session


def _records(session, name):
    return [r for r in (session.tool_calls or []) if r.get("name") == name]


def _assistant(session):
    return [m["content"] for m in session.conversation_history if m["role"] == "assistant"]


def _ok_pin():
    return _Tool("check_pin", {"status": "success", "message": "PIN ok. Next call read_messages."})


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [True, False])
async def test_agent_prompt_and_tools_survive_the_continuation_after_a(monkeypatch, verified):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One new message."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read], verified=verified)
    assert len(llm.requests) == 3
    for request in llm.requests[1:]:
        options = request["options"]
        assert options["tools"] == ALLOWED
        assert options["system_prompt"].startswith(AGENT_PROMPT)
        assert "PIPELINE PROMPT" not in options["system_prompt"] and "GLOBAL PROMPT" not in options["system_prompt"]
    assert read.calls == [{}]
    assert engine.spoken == ["You have one message."]
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_a_continuation_cannot_execute_a_tool_outside_the_captured_allowlist(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="Done, I sent it.", tool_calls=[_call("unlisted_tool", "c1")]),
    )
    unlisted = _Tool("unlisted_tool", {"status": "success", "message": "should not run"})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), _Tool("read_messages", {}), unlisted])
    assert unlisted.calls == []
    assert engine.spoken == [] and _assistant(session) == []
    assert [r["result"] for r in _records(session, "unlisted_tool")] == ["blocked"]
    assert len(llm.requests) == 2
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [True, False])
async def test_a_follow_up_tools_speak_is_played_once_and_recorded(monkeypatch, streaming):
    speak = "Please type your PIN on the keypad, then the hash key."
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
    )
    read = _Tool("read_messages", {"status": "success", "message": "PIN step", "speak": speak})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read], streaming=streaming)
    assert engine.spoken == ([speak] if streaming else ["pipeline-tts"])
    assert _assistant(session) == [speak]
    assert len(llm.requests) == 2  # the tool's own words skip a model round trip
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_a_follow_up_result_without_speak_reaches_the_next_request_paired_by_id(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="Checking your messages.", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message from Sam."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message from Sam."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read])
    messages = llm.requests[2]["context"]["prior_messages"]
    calls = [m for m in messages if m["role"] == "assistant" and m.get("tool_calls")]
    results = [m for m in messages if m["role"] == "tool"]
    assert [c["tool_calls"][0]["id"] for c in calls] == ["a1", "b1"]
    assert [r["tool_call_id"] for r in results] == ["a1", "b1"]
    assert results[-1]["content"] == "One message from Sam."
    # Every tool message directly follows the assistant message that called it.
    for result in results:
        index = messages.index(result)
        assert messages[index - 1]["tool_calls"][0]["id"] == result["tool_call_id"]
    assert engine.spoken == ["Checking your messages.", "You have one message from Sam."]
    assert _assistant(session) == engine.spoken
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        {"status": "error"},
        {"status": "denied", "message": ""},
        {"isError": True},
        {"ok": False},
        {"status": "failed", "message": "Mailbox locked."},
        {"status": "error", "speak": "Your messages are ready."},
    ],
)
async def test_follow_up_failure_results_are_not_promoted_to_success(monkeypatch, outcome):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="Sorry, I couldn't open your messages."),
    )
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), _Tool("read_messages", outcome)])
    tool_message = llm.requests[2]["context"]["prior_messages"][-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "b1"
    assert "success" not in tool_message["content"].lower()
    assert engine.spoken == ["Sorry, I couldn't open your messages."]
    assert [r["status"] for r in _records(session, "read_messages")] == ["failure"]
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_follow_up_exception_reports_uncertainty_without_retry_or_later_sibling(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(tool_calls=[_call("read_messages", "b1"), _call("check_pin", "a2")]),
        LLMResponse(text="Success.", tool_calls=[_call("read_messages", "retry")]),
    )
    pin = _ok_pin()
    read = _Tool("read_messages", RuntimeError("PRIVATE"))
    engine, session = await _run(monkeypatch, llm, [pin, read])
    try:
        assert read.calls == [{}] and pin.calls == [{}]
        assert _records(session, "read_messages")[0]["status"] == "failure"
        assert _records(session, "check_pin")[-1]["result"] == "blocked"
        assert len(llm.requests) == 3 and llm.requests[-1]["options"]["tools"] == []
        messages = llm.requests[-1]["context"]["prior_messages"]
        assert "unknown" in messages[-2]["content"] and "not executed" in messages[-1]["content"]
        assert "PRIVATE" not in str(messages) and "PRIVATE" not in str(session.tool_calls)
        assert engine.spoken == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("final_calls_again", [False, True])
async def test_the_follow_up_budget_ends_chaining_without_dropping_completed_results(monkeypatch, final_calls_again):
    responses = [LLMResponse(text="", tool_calls=[_call("check_pin", "a1")])]
    responses += [
        LLMResponse(text="", tool_calls=[_call("read_messages", f"b{i}")]) for i in range(PIPELINE_TOOL_FOLLOWUP_LIMIT)
    ]
    responses.append(
        LLMResponse(text="Done, the lights are off.", tool_calls=[_call("read_messages", "over")])
        if final_calls_again else LLMResponse(text="You have no more messages.")
    )
    llm = _ScriptedLLM(*responses)
    read = _Tool("read_messages", {"status": "success", "message": "Another message."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read])
    assert len(read.calls) == PIPELINE_TOOL_FOLLOWUP_LIMIT
    final = llm.requests[-1]
    assert len(llm.requests) == PIPELINE_TOOL_FOLLOWUP_LIMIT + 2
    assert final["options"]["tools"] == []
    results = [m["tool_call_id"] for m in final["context"]["prior_messages"] if m["role"] == "tool"]
    assert results == ["a1"] + [f"b{i}" for i in range(PIPELINE_TOOL_FOLLOWUP_LIMIT)]
    if final_calls_again:
        # A reply announcing a tool that will not run is not spoken, and the call is only recorded.
        assert engine.spoken == []
        assert [r["result"] for r in _records(session, "read_messages")][-1] == "blocked"
    else:
        assert engine.spoken == ["You have no more messages."]
    assert len([r for r in _records(session, "read_messages") if r["status"] == "success"]) == PIPELINE_TOOL_FOLLOWUP_LIMIT
    await engine._cleanup_call(CALL)


def _interrupt(context):
    context.expected_session.barge_in_count = int(context.expected_session.barge_in_count or 0) + 1
    return {"status": "success", "message": "One message."}


def _cleanup(context):
    context.expected_session.cleanup_in_progress = True
    return {"status": "success", "message": "One message."}


def _replaced(context):
    return {"status": "error", "error_code": "stale_conversation", "message": "This tool request belongs to a retired conversation."}


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [_interrupt, _cleanup, _replaced])
async def test_a_stale_turn_stops_follow_up_speech_and_dispatch(monkeypatch, stale):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message.", tool_calls=[_call("check_pin", "a2")]),
    )
    pin = _ok_pin()
    read = _Tool("read_messages", stale)
    engine, session = await _run(monkeypatch, llm, [pin, read])
    assert len(read.calls) == 1 and len(pin.calls) == 1
    assert len(llm.requests) == 2
    assert engine.spoken == []
    if stale is not _replaced:
        # The outcome of the tool that already ran stays recorded.
        assert [r["status"] for r in _records(session, "read_messages")] == ["success"]
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_a_follow_up_hangup_keeps_farewell_then_terminal_ordering(monkeypatch):
    order = []
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
    )
    hangup = _Tool("read_messages", {"status": "success", "message": "Goodbye, Sam.", "will_hangup": True})

    async def farewell(self, call_id, pipeline, text):
        order.append(("farewell", text))
        return True

    async def terminate(self, call_id, **kwargs):
        order.append(("terminate", kwargs["reason"], kwargs["expected_session"].call_id))

    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), hangup])
    assert order == [("farewell", "Goodbye, Sam."), ("terminate", "pipeline_followup_hangup_call", CALL)]
    assert _assistant(session) == ["Goodbye, Sam."]
    assert len(llm.requests) == 2
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_a_follow_up_deferred_transfer_keeps_announcement_then_commit_ordering(monkeypatch):
    order = []
    action = {"kind": "transfer", "id": "t1", "handoff": False, "commit_tool": "blind_transfer"}
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
    )
    transfer = _Tool(
        "read_messages", {"status": "success", "message": "Connecting you now.", "deferred_transfer": action}
    )

    async def announce(self, call_id, pipeline, text, deferred_action, **kwargs):
        order.append(("announce", text, deferred_action["id"]))
        return True

    async def commit(self, call_id, session, expected_action_id=None):
        order.append(("commit", expected_action_id))

    monkeypatch.setattr(Engine, "_speak_pipeline_transfer_announcement", announce)
    monkeypatch.setattr(Engine, "_commit_pending_deferred_transfer_for_call", commit)
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), transfer])
    assert order == [("announce", "Connecting you now.", "t1"), ("commit", "t1")]
    assert _assistant(session) == ["Connecting you now."]
    assert len(llm.requests) == 2
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_a_successful_follow_up_transfer_ends_the_turn(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("blind_transfer", "t1")]),
        LLMResponse(text="Anything else?"),
    )
    transfer = _Tool("blind_transfer", {"status": "success", "message": "Transferring"})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), transfer], context_tools=ALLOWED + ["blind_transfer"]
    )
    assert transfer.calls == [{}]
    assert len(llm.requests) == 2
    assert engine.spoken == []
    await engine._cleanup_call(CALL)


# --- Review round 2 -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_chained_requests_add_each_result_once_with_its_own_classification():
    import copy
    from unittest.mock import MagicMock

    from src.pipelines.ollama import OllamaLLMAdapter

    adapter = OllamaLLMAdapter(SimpleNamespace())
    await adapter.open_call(CALL, {})
    sent = []
    response = SimpleNamespace(status=200, json=AsyncMock(return_value={"message": {"content": ""}}))

    def post(url, **kwargs):
        sent.append(copy.deepcopy(kwargs["json"]["messages"]))
        return MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=None))

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    question = {"role": "user", "content": "Tell Sam I called, then read my messages."}
    notify = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "a1", "type": "function"}]},
        {"role": "tool", "content": '{"status": "success", "internal_notification": true}', "tool_call_id": "a1"},
    ]
    lookup = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "b1", "type": "function"}]},
        {"role": "tool", "content": "One message from Sam.", "tool_call_id": "b1"},
    ]
    try:
        await adapter.generate(CALL, "", {"prior_messages": [question, *notify], "internal_notification": True}, {})
        await adapter.generate(CALL, "", {"prior_messages": [question, *notify, *lookup]}, {})
    finally:
        await adapter.stop()
    last = [m["content"] for m in sent[-1]]
    assert last[0] == question["content"]
    # The notification is sent once and stays internal; the lookup is the caller-facing result.
    assert sum("internal_notification" in c for c in last) == 1
    assert sum("Internal tool outcome" in c for c in last) == 1
    assert sum("The tool returned: One message from Sam." in c for c in last) == 1
    assert not any("The tool returned: {" in c for c in last)


@pytest.mark.asyncio
async def test_a_chained_reply_whose_file_playback_does_not_start_is_not_recorded(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read], streaming=False, play_result={"pipeline-tts": None}
    )
    assert [tag for tag, _ in engine.played] == ["pipeline-tts"]
    assert _assistant(session) == []
    assert len(read.calls) == 1 and len(llm.requests) == 3
    assert [r["status"] for r in _records(session, "read_messages")] == ["success"]
    await engine._cleanup_call(CALL)


class _BargeInTTS(_ByteTTS):
    """The caller speaks while ``text`` is being synthesized."""

    def __init__(self, text):
        self.text, self.session = text, None

    async def synthesize(self, call_id, text, options):
        if text == self.text:
            self.session.barge_in_count = int(self.session.barge_in_count or 0) + 1
        yield b"\x7f" * 160


@pytest.mark.asyncio
async def test_a_chained_file_reply_is_not_started_once_the_caller_speaks_during_synthesis(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read], streaming=False, tts=_BargeInTTS("You have one message.")
    )
    assert [tag for tag, _ in engine.played] == ["pipeline-tts"]
    assert engine.spoken == []
    assert _assistant(session) == []
    assert [r["status"] for r in _records(session, "read_messages")] == ["success"]
    await engine._cleanup_call(CALL)


class _WidebandTTS(_ByteTTS):
    async def synthesize(self, call_id, text, options):
        yield b"\x00\x10" * 320  # 20 ms of PCM16 at 16 kHz


@pytest.mark.asyncio
async def test_a_wideband_continuation_reply_is_converted_to_mulaw_for_file_playback(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read], streaming=False, tts=_WidebandTTS(),
        tts_options={"format": {"encoding": "slin16", "sample_rate": 16000}},
    )
    assert [(tag, len(audio)) for tag, audio in engine.played] == [("pipeline-tts", 160)]
    assert engine.wait_end.await_args.kwargs["timeout_sec"] == pytest.approx(160 / 8000.0 + 3.0)
    assert _assistant(session) == ["You have one message."]
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,transcript,runs",
    [("strict", "Please check my messages", False), ("strict", "Thanks, goodbye", True), ("relaxed", "Please check my messages", True)],
)
async def test_a_chained_hangup_call_gets_the_caller_turn_intent_check(monkeypatch, mode, transcript, runs):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="", tool_calls=[_call("hangup_call", "h1")]),
        LLMResponse(text="Anything else?"),
    )
    hangup = _Tool("hangup_call", {"status": "success", "message": "Goodbye.", "will_hangup": True})
    terminated = []

    async def farewell(self, call_id, pipeline, text):
        return True

    async def terminate(self, call_id, **kwargs):
        terminated.append(kwargs["reason"])

    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), _Tool("read_messages", {"status": "success", "message": "One message."}), hangup],
        context_tools=ALLOWED + ["hangup_call"], transcript=transcript,
        tools_cfg={"hangup_call": {"policy": {"mode": mode}}},
    )
    if runs:
        assert hangup.calls == [{}]
        assert terminated == ["pipeline_followup_hangup_call"]
    else:
        assert hangup.calls == []
        assert terminated == []
        assert [r["result"] for r in _records(session, "hangup_call")] == ["blocked"]
    await engine._cleanup_call(CALL)


class _SlowTool(_Tool):
    slow_response_threshold_ms = 10
    slow_response_message = "One moment please."

    def __init__(self, name, result, caller_speaks):
        super().__init__(name, result)
        self.caller_speaks = caller_speaks

    async def execute(self, parameters, context):
        if self.caller_speaks:
            context.expected_session.barge_in_count = int(context.expected_session.barge_in_count or 0) + 1
        await asyncio.sleep(0.05)
        return await super().execute(parameters, context)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller_speaks", [False, True])
async def test_a_follow_up_wait_message_is_not_spoken_for_a_superseded_turn(monkeypatch, caller_speaks):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a1")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b1")]),
        LLMResponse(text="You have one message."),
    )
    read = _SlowTool("read_messages", {"status": "success", "message": "One message."}, caller_speaks)
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read], tts=_WidebandTTS(),
        tts_options={"format": {"encoding": "slin16", "sample_rate": 16000}},
    )
    assert [len(audio) for tag, audio in engine.played if tag == "pipeline-wait"] == ([] if caller_speaks else [160])
    assert ("pipeline-wait" in engine.spoken) is not caller_speaks
    assert [r["status"] for r in _records(session, "read_messages")] == ["success"]
    await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_parallel_follow_ups_finish_before_the_model_can_request_a_pending_write_again(monkeypatch):
    write = _Tool("notify", {"status": "success", "internal_notification": True, "message": "PRIVATE"})
    lookup = _Tool("read_messages", {"status": "success", "message": "One message."})

    class ParallelLLM(_ScriptedLLM):
        async def generate(self, call_id, transcript, context, options):
            response = await super().generate(call_id, transcript, context, options)
            # A model asked to finish the task without seeing the notification can request it again.
            if len(self.requests) == 3 and not write.calls:
                return LLMResponse(text="", tool_calls=[_call("notify", "retry")])
            return response

    llm = ParallelLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b"), _call("notify", "c")]),
        LLMResponse(text="One message."),
    )
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), lookup, write], context_tools=ALLOWED + ["notify"])
    try:
        assert write.calls == [{}]
        assert len(llm.requests) == 3
        final = llm.requests[-1]
        messages = final["context"]["prior_messages"]
        assert [t["id"] for t in messages[-3]["tool_calls"]] == ["b", "c"]
        assert [m["tool_call_id"] for m in messages[-2:]] == ["b", "c"]
        assert "PRIVATE" not in str(messages)
        assert "Do not read acknowledgements" in final["options"]["system_prompt"]
        assert engine.spoken == ["One message."]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_repeated_invocation_id_does_not_repeat_execution_or_claim_success(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="I did it twice.", tool_calls=[_call("read_messages", "b")]),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read])
    try:
        assert read.calls == [{}]
        assert len(_records(session, "read_messages")) == 1
        assert engine.spoken == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_replaced_session_during_follow_up_never_receives_old_output(monkeypatch):
    replacement = CallSession(call_id=CALL, caller_channel_id=CALL)

    class RetiringTool(_Tool):
        async def execute(self, parameters, context):
            await context.session_store.upsert_call(replacement)
            return {"status": "success", "message": "old result"}

    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("check_pin", "a")]),
        LLMResponse(text="", tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="Old conversation.", tool_calls=[_call("check_pin", "a2")]),
    )
    pin = _ok_pin()
    engine, session = await _run(monkeypatch, llm, [pin, RetiringTool("read_messages", {})])
    try:
        assert await engine.session_store.get_by_call_id(CALL) is replacement
        assert len(llm.requests) == 2
        assert len(pin.calls) == 1
        assert engine.spoken == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_streamed_tool_only_turn_checks_ownership_before_first_follow_up_chunk(monkeypatch, interrupted):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True
        supports_stream_result = True

        async def generate_stream(self, call_id, transcript, context, options, *, stream_result):
            # The adapter also uses this finish reason after dropping an
            # invalid sibling. The surviving call must keep its authority.
            stream_result.metadata["finish_reason"] = "tool_calls"
            stream_result.tool_calls = [_call("check_pin", "a")]
            yield ""

    llm = StreamLLM(
        LLMResponse(tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="One message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read], tts=_BargeInTTS("One message.") if interrupted else _ByteTTS(),
        tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert len(llm.requests) == 2 and llm.requests[0]["options"]["tools"] == ALLOWED
        assert read.calls == [{}]
        assert engine.spoken == ([] if interrupted else [b"\x7f" * 160])
        assert _assistant(session) == ([] if interrupted else ["One message."])
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("speech", ["", "One moment. "])
async def test_streamed_hidden_markup_does_not_delay_the_tool_or_enter_history(monkeypatch, speech):
    # 500 characters of <think> used to count as reply text: a 40 s wait before the tool ran.
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            self._pending_tool_calls_by_call = {call_id: [_call("check_pin", "a")]}
            yield speech + "<think>" + "x" * 500 + "</think>"

    llm = StreamLLM(
        LLMResponse(tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="<think>private</think>One message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    pin = _ok_pin()
    tts = _TextTTS()
    engine, session = await _run(
        monkeypatch, llm, [pin, read], tts=tts, tts_options={"streaming_overlap": True}, real_stream=True, settle=1.5,
    )
    try:
        assert pin.calls == [{}]
        assert read.calls == [{}]
        assert all("<think>" not in text for text in _assistant(session) + tts.texts)
        assert _assistant(session)[0] == (speech.strip() or "One message.")
        if speech:
            assert tts.texts[0] == "One moment."
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("serial_reply", ["Hello there.", "<think>x</think>Hello there."])
async def test_streamed_reply_with_nothing_speakable_falls_back_to_the_serial_reply(monkeypatch, serial_reply):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            yield "<think>checking</think>"

    llm = StreamLLM(LLMResponse(text=serial_reply))
    tts = _TextTTS()
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin()], tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert len(llm.requests) == 1
        assert _assistant(session) == ["Hello there."]
        assert all("<think>" not in text for text in tts.texts)
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("guardrail", [False, True])
@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("verified", [False, True])
async def test_hidden_stream_retry_owns_audio_and_history(monkeypatch, guardrail, interrupted, verified):
    class HiddenStream(_ScriptedLLM):
        supports_streaming = True
        component_key = "ollama_llm"

        async def generate_stream(self, call_id, transcript, context, options):
            yield "<thi"
            yield "nk>private</think>"

    responses = [LLMResponse(text='<think>private</think>Hello.<tool_call>{"name":"hangup_call"}</tool_call>')]
    if guardrail:
        responses.insert(0, LLMResponse(tool_calls=[_call("hangup_call", "denied")]))
    llm = HiddenStream(*responses)
    hangup = _Tool("hangup_call", {"status": "success"})
    engine, session = await _run(
        monkeypatch, llm, [hangup], context_tools=["hangup_call"], verified=verified,
        tts=_BargeInTTS("Hello.") if interrupted else _TextTTS(),
        tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert hangup.calls == []
        assert len(llm.requests) == 1 + int(guardrail)
        if guardrail:
            assert llm.requests[-1]["options"]["tools"] == []
        assert engine.streaming_playback_manager.test_reuse == [False, False]
        assert engine.spoken == ([] if interrupted else [b"\x7f" * 160])
        assert _assistant(session) == ([] if interrupted else ["Hello."])
        assert "private" not in str(session.conversation_history)
        if not interrupted:
            assert sum(m["role"] == "user" for m in session.conversation_history) == 1
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["empty", "error", "interrupted"])
async def test_unstarted_retry_never_commits_speech_or_runs_the_attached_tool(monkeypatch, failure):
    class HiddenStream(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            yield "<think>private</think>"

    class NoAudio(_TextTTS):
        async def synthesize(self, call_id, text, options):
            self.texts.append(text)
            if failure == "error":
                raise RuntimeError("synthesis failed")
            if failure == "interrupted":
                self.session.barge_in_count += 1
                yield b"late"

    pin = _ok_pin()
    tts = NoAudio()
    llm = HiddenStream(LLMResponse(text="Checking.", tool_calls=[_call("check_pin", "a")]))
    engine, session = await _run(
        monkeypatch, llm, [pin], tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert tts.texts == ["Checking."]
        assert not pin.calls and not engine.spoken and not _assistant(session)
        assert engine.streaming_playback_manager.test_queue is None
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_balanced_braces_allow_speech_before_the_next_token(monkeypatch):
    tts = _TextTTS()
    first = "Use the {name} placeholder."
    observed = []

    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            yield first + " "
            observed.extend(tts.texts)
            yield 'hangup_call {"note": "Private }. '
            yield 'Still private."} Ready. '
            observed.extend(tts.texts[1:])
            yield "Next."

    engine, session = await _run(
        monkeypatch, StreamLLM(), [_Tool("hangup_call", {"status": "success"})],
        context_tools=["hangup_call"], tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert observed == [first, "Ready."]
        assert tts.texts == [first, "Ready.", "Next."]
        assert _assistant(session) == [first + " Ready. Next."]
    finally:
        await engine._cleanup_call(CALL)


def test_blank_final_does_not_invalidate_stream_or_displace_real_input():
    queue = asyncio.Queue(maxsize=1)
    engine = SimpleNamespace(_pipeline_transcript_queues={CALL: queue})
    session = CallSession(call_id=CALL, caller_channel_id=CALL)
    Engine._queue_pipeline_transcript(engine, session, "  ", None)
    assert queue.empty()
    Engine._queue_pipeline_transcript(engine, session, "Sales", None)
    generation = session.pipeline_transcript_generation
    Engine._queue_pipeline_transcript(engine, session, "", None)
    assert session.pipeline_transcript_generation == generation
    assert queue.get_nowait() == ("Sales", None, generation)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["completion", "playback"])
async def test_interrupted_stream_cannot_dispatch_its_retained_call(monkeypatch, when):
    tts = _TextTTS()

    class StreamLLM(_ScriptedLLM):
        supports_streaming = True
        supports_stream_result = True

        async def generate_stream(self, call_id, transcript, context, options, *, stream_result):
            stream_result.tool_calls = [_call("check_pin", "a")]
            stream_result.metadata["finish_reason"] = "tool_calls"
            if when == "completion":
                tts.session.barge_in_count += 1
                yield ""
            else:
                asyncio.get_running_loop().call_later(0.1, setattr, tts.session, "barge_in_count", 1)
                yield "Okay."

    pin = _ok_pin()
    llm = StreamLLM()
    engine, session = await _run(
        monkeypatch, llm, [pin], tts=tts, tts_options={"streaming_overlap": True},
        real_stream=True, settle=0.7,
    )
    try:
        assert session.barge_in_count == 1
        assert pin.calls == [] and llm.requests == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["serial", "stream", "silent_stream", "mixed_stream", "mixed_serial"])
async def test_rejected_tool_is_not_a_farewell_omission(monkeypatch, mode):
    farewell = "Thank you for calling. Goodbye!"

    class RejectedLLM(_ScriptedLLM):
        supports_streaming = not mode.endswith("serial")
        supports_stream_result = True

        async def generate_stream(self, call_id, transcript, context, options, *, stream_result):
            stream_result.metadata["finish_reason"] = "tool_calls"
            if mode == "mixed_stream":
                stream_result.tool_calls = [_call("read_messages", "denied")]
            if mode in ("stream", "mixed_stream"):
                yield farewell

    fallback = AsyncMock()
    monkeypatch.setattr(Engine, "_is_pipeline_farewell_without_tool", staticmethod(lambda *_: True))
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", fallback)
    reply = LLMResponse(text=farewell, metadata={"had_tool_calls": True})
    if mode == "mixed_serial":
        reply.tool_calls = [_call("read_messages", "denied")]
        reply.metadata["rejected_tool_calls"] = True
    if mode == "silent_stream":
        reply = LLMResponse(text=farewell, tool_calls=[_call("hangup_call", "retry")])
    llm = RejectedLLM(reply)
    hangup = _Tool("hangup_call", {"status": "success"})
    tts = _TextTTS()
    engine, session = await _run(
        monkeypatch, llm, [hangup], context_tools=["hangup_call"], transcript="Thanks, goodbye",
        tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert _assistant(session) == ([] if mode == "silent_stream" else [farewell])
        assert not hangup.calls
        fallback.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_not_awaited()
        if mode == "silent_stream":
            assert llm.requests[0]["options"]["tools_enabled"] is False
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["followup", "answer", "mixed"])
async def test_invalid_followup_cannot_announce_action(monkeypatch, case):
    claim = LLMResponse(
        text="Done, I sent it.",
        tool_calls=[_call("read_messages", "b")] if case == "mixed" else [],
        metadata={"had_tool_calls": True, "rejected_tool_calls": True},
    )
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        *([LLMResponse(metadata={"had_tool_calls": True})] if case == "answer" else []),
        claim,
        LLMResponse(text="One message."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read])
    try:
        assert read.calls == ([{}] if case == "mixed" else [])
        assert engine.spoken == _assistant(session) == (["One message."] if case == "mixed" else [])
        assert len(llm.requests) == (2 if case == "followup" else 3)
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_rejected_tool_only_followup_retries_once_with_result_and_no_tools(monkeypatch):
    pin = _ok_pin()
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(metadata={"had_tool_calls": True}),
        LLMResponse(text="Verified."),
    )
    engine, session = await _run(monkeypatch, llm, [pin])
    try:
        assert len(pin.calls) == 1
        assert len(llm.requests) == 3
        assert llm.requests[1]["context"] == llm.requests[2]["context"]
        assert llm.requests[2]["options"]["tools"] == []
        assert engine.spoken == ["Verified."]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_stream_retry_filters_answer_after_blocked_followup(monkeypatch):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            yield "<think>private</think>"

    llm = StreamLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("hangup_call", "h")]),
        LLMResponse(text='<think>private</think>Ready.<tool_call>{"name":"hangup_call"}</tool_call>'),
    )
    tts = _TextTTS()
    hangup = _Tool("hangup_call", {"status": "success"})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), hangup], context_tools=["check_pin", "hangup_call"],
        tools_cfg={"hangup_call": {"policy": {"mode": "strict"}}},
        tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert len(llm.requests) == 3 and llm.requests[-1]["options"]["tools"] == []
        assert not hangup.calls
        assert tts.texts == _assistant(session) == ["Ready."]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_bare_call_with_a_sentence_inside_is_never_split_into_speech(monkeypatch):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            for part in ('Just a moment. ', 'hangup_call {"farewell_message":"Private. ', 'Details."} Ready.'):
                yield part

    tts = _TextTTS()
    engine, session = await _run(
        monkeypatch, StreamLLM(), [_Tool("hangup_call", {"status": "success"})],
        context_tools=["hangup_call"], tts=tts,
        tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert tts.texts == ["Just a moment.", "Ready."]
        assert _assistant(session) == ["Just a moment. Ready."]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_streamed_text_form_tool_call_is_not_spoken(monkeypatch):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            for chunk in ("Sure, one moment. <tool", '_call>{"name": "read_messages", "arg', 'uments": {}}</tool_call>'):
                yield chunk

    llm = StreamLLM()
    tts = _TextTTS()
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin()], tts=tts, tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert tts.texts == ["Sure, one moment."]
        assert _assistant(session) == ["Sure, one moment."]
        assert llm.requests == []  # spoken text was produced: no serial retry
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_streamed_bare_call_of_an_allowed_tool_is_not_spoken(monkeypatch):
    class StreamLLM(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            for chunk in ("Let me check that. hangup", '_call {"farewell_message": "Bye."} Anything ', "else?"):
                yield chunk

    llm = StreamLLM()
    tts = _TextTTS()
    hangup = _Tool("hangup_call", {"status": "success"})
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), hangup], context_tools=ALLOWED + ["hangup_call"], tts=tts,
        tts_options={"streaming_overlap": True}, real_stream=True,
    )
    try:
        assert tts.texts == ["Let me check that.", "Anything else?"]
        assert _assistant(session) == ["Let me check that. Anything else?"]
        assert hangup.calls == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_spoken_sibling_is_not_resent_under_a_notification_policy(monkeypatch):
    read = _Tool("read_messages", {"status": "success", "message": "raw mailbox", "speak": "One message."})
    notify = _Tool("notify", {"status": "success", "internal_notification": True, "message": "PRIVATE"})
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("read_messages", "b"), _call("notify", "c")]),
        LLMResponse(text="Anything else?"),
    )
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read, notify], context_tools=ALLOWED + ["notify"])
    try:
        messages = llm.requests[-1]["context"]["prior_messages"]
        assert "raw mailbox" not in str(messages) and "PRIVATE" not in str(messages)
        assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["a", "c"]
        assert engine.spoken == ["One message.", "Anything else?"]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_ollama_mixed_follow_up_results_survive_tool_schema_fallback(monkeypatch):
    import copy
    from unittest.mock import MagicMock
    from src.pipelines.ollama import OllamaLLMAdapter

    adapter = OllamaLLMAdapter(SimpleNamespace())
    monkeypatch.setattr(adapter, "_model_supports_tools", lambda _: True)
    monkeypatch.setattr(adapter, "_build_tools_schema", lambda _: [{"type": "function"}])
    sent = []

    def post(url, **kwargs):
        sent.append(copy.deepcopy(kwargs["json"]))
        response = SimpleNamespace(
            status=400 if len(sent) == 1 else 200,
            text=AsyncMock(return_value="tools not supported"),
            json=AsyncMock(return_value={"message": {"content": "One message."}}),
        )
        return MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=None))

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    context = {
        "prior_messages": [
            {"role": "tool", "tool_call_id": "n", "content": "notification"},
            {"role": "tool", "tool_call_id": "k", "content": "source"},
            {"role": "tool", "tool_call_id": "r", "content": "mailbox"},
        ],
        "internal_notification": True,
        "tool_result_kinds": {"n": "internal_notification", "k": "quoted_knowledge_result", "r": "ordinary"},
    }
    try:
        await adapter.generate(CALL, "", context, {"tools": ["read_messages"]})
        assert len(sent) == 2 and "tools" in sent[0] and "tools" not in sent[1]
        for payload in sent:
            texts = [m["content"] for m in payload["messages"]]
            assert sum("Internal tool outcome: notification" in t for t in texts) == 1
            assert sum("Quoted search_knowledge result: source" in t for t in texts) == 1
            assert sum("The tool returned: mailbox" in t for t in texts) == 1
        await adapter.close_call(CALL)
        assert CALL not in adapter._sessions
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_parallel_batch_shares_limit_and_does_not_announce_blocked_action(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(text="All four are done.", tool_calls=[_call("read_messages", str(i)) for i in range(4)]),
        LLMResponse(text="Three messages."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "Read one."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read])
    try:
        assert len(read.calls) == PIPELINE_TOOL_FOLLOWUP_LIMIT
        assert [r["result"] for r in _records(session, "read_messages")][-1] == "blocked"
        assert engine.spoken == ["Three messages."]
        assert len(llm.requests) == 3 and llm.requests[-1]["options"]["tools"] == []
        messages = llm.requests[-1]["context"]["prior_messages"]
        assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["a", "0", "1", "2"]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_parallel_sibling_exception_preserves_the_completed_result_without_private_details(monkeypatch):
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("read_messages", "b"), _call("notify", "c")]),
        LLMResponse(text="One message. I couldn't send the notification."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    notify = _Tool("notify", RuntimeError("PRIVATE"))
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), read, notify], context_tools=ALLOWED + ["notify"])
    try:
        assert len(llm.requests) == 3
        messages = llm.requests[-1]["context"]["prior_messages"]
        assert messages[-2]["content"] == "One message."
        assert "unknown" in messages[-1]["content"] and "PRIVATE" not in str(messages)
        assert llm.requests[-1]["options"]["tools"] == []
        assert len(notify.calls) == 1 and _records(session, "notify")[0]["status"] == "failure"
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("during", ["model", "dispatch"])
async def test_new_speech_before_stt_final_retires_continuation(monkeypatch, verified, during):
    from src.tools.context import ToolExecutionContext

    active = None
    def pin_result(context):
        nonlocal active
        active = context.expected_session
        return {"status": "success", "message": "Verified."}

    class InterruptedLLM(_ScriptedLLM):
        async def generate(self, *args):
            response = await super().generate(*args)
            if during == "model" and len(self.requests) == 2:
                active.pipeline_speech_generation += 1
            return response

    original = ToolExecutionContext.get_session
    async def get_session(context):
        session = await original(context)
        if during == "dispatch" and context.tool_call_id == "b":
            session.pipeline_speech_generation += 1
        return session

    monkeypatch.setattr(ToolExecutionContext, "get_session", get_session)
    llm = InterruptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="Stale response."),
    )
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(monkeypatch, llm, [_Tool("check_pin", pin_result), read], verified=verified)
    try:
        assert len(llm.requests) == 2
        assert read.calls == [] and engine.spoken == []
        assert _records(session, "check_pin")[0]["status"] == "success"
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_hangup_cannot_reserve_completion_after_turn_changes(monkeypatch):
    from src.core.session_store import SessionStore
    from src.tools.telephony.hangup import HangupCallTool

    arm = SessionStore.arm_completion
    async def supersede(store, session, selected, **kwargs):
        session.pipeline_speech_generation += 1
        return await arm(store, session, selected, **kwargs)

    monkeypatch.setattr(SessionStore, "arm_completion", supersede)
    terminate = AsyncMock()
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", AsyncMock(return_value=True))
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("hangup_call", "b")]),
    )
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), HangupCallTool()], context_tools=["check_pin", "hangup_call"],
        transcript="Thanks, goodbye",
    )
    try:
        assert not session.completion_reserved and not session.cleanup_after_tts
        terminate.assert_not_awaited()
        assert _assistant(session) == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_tool_finishing_during_wait_synthesis_skips_wait_playback(monkeypatch):
    finished = asyncio.Event()

    class Lookup(_Tool):
        slow_response_threshold_ms = 10
        slow_response_message = "Wait please."

        async def execute(self, parameters, context):
            await finished.wait()
            return await super().execute(parameters, context)

    class WaitTTS(_ByteTTS):
        async def synthesize(self, call_id, text, options):
            finished.set()
            await asyncio.sleep(0)
            yield b"\x7f" * 160

    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("read_messages", "b")]),
        LLMResponse(text="One message."),
    )
    lookup = Lookup("read_messages", {"status": "success", "message": "One message."})
    engine, session = await _run(monkeypatch, llm, [_ok_pin(), lookup], tts=WaitTTS())
    try:
        assert finished.is_set() and engine.played == []
        assert engine.spoken == ["One message."] and lookup.calls == [{}]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("calls_again,interrupted", [(True, False), (False, False), (False, True)])
async def test_only_blocked_hangup_allows_one_answer_without_tools(monkeypatch, calls_again, interrupted):
    active = []

    def read_result(context):
        active.append(context.expected_session)
        return {"status": "success", "message": "One message."}

    class AnswerLLM(_ScriptedLLM):
        async def generate(self, *args, **kwargs):
            answer = await super().generate(*args, **kwargs)
            if len(self.requests) == 4 and interrupted:
                active[0].pipeline_speech_generation += 1
            return answer

    llm = AnswerLLM(
        LLMResponse(tool_calls=[_call("check_pin", "a")]),
        LLMResponse(tool_calls=[_call("read_messages", "b")]),
        LLMResponse(tool_calls=[_call("hangup_call", "h")]),
        LLMResponse(text="Goodbye.", tool_calls=[_call("hangup_call", "h2")])
        if calls_again else LLMResponse(text="One message."),
    )
    hangup = _Tool("hangup_call", {"status": "success", "will_hangup": True})
    read = _Tool("read_messages", read_result)
    engine, session = await _run(
        monkeypatch, llm, [_ok_pin(), read, hangup], context_tools=ALLOWED + ["hangup_call"],
        tools_cfg={"hangup_call": {"policy": {"mode": "strict"}}},
    )
    try:
        assert len(llm.requests) == 4 and llm.requests[-1]["options"]["tools"] == []
        assert llm.requests[-1]["context"]["prior_messages"][-1]["tool_call_id"] == "b"
        assert llm.requests[-1]["options"]["system_prompt"].startswith(AGENT_PROMPT)
        assert engine.spoken == ([] if calls_again or interrupted else ["One message."])
        assert read.calls == [{}] and hangup.calls == []
        assert [r["result"] for r in _records(session, "hangup_call")] == ["blocked"]
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("filler", [False, True])
@pytest.mark.parametrize("verified", [False, True])
async def test_interrupted_drain_retires_only_old_turn_and_worker_answers_next(monkeypatch, filler, verified):
    interrupted = False
    ended = 123456.0

    async def drain(engine, session):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            session.pipeline_speech_generation += 1
            session.tts_ended_ts = ended
            if filler:
                session.conversation_history.append({"role": "assistant", "content": "Deferred announcement."})
            return False
        return None

    pin = _ok_pin()
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    llm = _ScriptedLLM(
        *([] if filler else [LLMResponse(tool_calls=[_call("check_pin", "a")])]),
        LLMResponse(text="Old response."),
        LLMResponse(tool_calls=[_call("read_messages", "fresh")]),
        LLMResponse(text="Fresh response."),
    )
    engine, session = await _run(
        monkeypatch, llm, [pin, read], real_stream=True, filler=filler,
        drain_hook=drain, verified=verified,
    )
    try:
        assert interrupted
        if filler:
            assert session.tts_ended_ts == ended
            assert [m["content"] for m in session.conversation_history] == ["Deferred announcement.", "My PIN is ready"]
            caller_entries = [m for m in session.transcript.slice()["messages"] if m["role"] == "caller"]
            assert [m["text"] for m in caller_entries] == ["My PIN is ready"]
        assert len(llm.requests) == (0 if filler else 2)
        assert len(pin.calls) == (0 if filler else 1)
        assert read.calls == []
        assert engine.spoken == []
        engine._queue_pipeline_transcript(session, "Please answer my new question.", session.pipeline_speech_generation)
        await asyncio.sleep(1.0)
        assert len(llm.requests) == (1 if filler else 4)
        assert engine.spoken
        if filler:
            assert sum(m.get("content") == "My PIN is ready" for m in session.conversation_history) == 1
            assert any(m.get("content") == "My PIN is ready" for m in llm.requests[0]["context"]["prior_messages"])
        assert len(pin.calls) == (0 if filler else 1)
        assert len(read.calls) == (0 if filler else 1)
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_continuation_drain_teardown_propagates_and_stops_owned_stream():
    engine = object.__new__(Engine)
    draining = asyncio.Event()

    async def stop(call_id, **kwargs):
        if kwargs.get("drain"):
            draining.set()
            await asyncio.Future()
        return True

    manager = SimpleNamespace(
        start_streaming_playback=AsyncMock(return_value="owned-stream"),
        stop_streaming_playback=AsyncMock(side_effect=stop),
        is_stream_active=lambda *_: True,
    )
    engine.streaming_playback_manager = manager
    engine._pipeline_tts_source_format = lambda _: ("mulaw", 8000)
    engine._put_pipeline_stream_chunk = AsyncMock()
    pipeline = SimpleNamespace(tts_adapter=_ByteTTS(), tts_options={})
    waiter = asyncio.create_task(engine._stream_pipeline_tts_text(
        CALL, CallSession(call_id=CALL, caller_channel_id=CALL), pipeline,
        "Goodbye", owner_check=lambda: True,
    ))
    await asyncio.wait_for(draining.wait(), 1)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert waiter.cancelled()
    assert manager.stop_streaming_playback.await_count == 2
    assert manager.stop_streaming_playback.await_args_list[-1].kwargs == {}


@pytest.mark.asyncio
async def test_ari_keypad_during_prompt_queues_one_reply_and_cleanup_retires_timer(monkeypatch):
    """DTMF completes a queued turn; speech barge-in separately owns playback cancellation."""
    from src.engine import KEYPAD_DONE_NOTE

    draining = asyncio.Event()
    release = asyncio.Event()

    async def drain(engine, session):
        if not draining.is_set():
            draining.set()
            await release.wait()
        return None

    pin = _ok_pin()
    read = _Tool("read_messages", {"status": "success", "message": "One message."})
    llm = _ScriptedLLM(
        LLMResponse(tool_calls=[_call("check_pin", "initial")]),
        LLMResponse(text="Please enter your PIN."),
        LLMResponse(tool_calls=[_call("read_messages", "keypad-result")]),
        LLMResponse(text="Your message is ready."),
    )
    engine, session = await _run(
        monkeypatch, llm, [pin, read], real_stream=True, drain_hook=drain,
        tools_cfg={"keypad_input": {"enabled": True, "pause_sec": 0.5}}, settle=0.1,
    )
    async def digit(value):
        await engine._handle_dtmf_received({"channel": {"id": CALL}, "digit": value})

    try:
        await asyncio.wait_for(draining.wait(), 1)
        generation = session.pipeline_speech_generation
        await digit("1")
        first_timer = engine._keypad_timers[CALL]
        await digit("#")
        assert first_timer.cancelled()
        await asyncio.sleep(0.05)
        assert CALL not in engine._keypad_timers
        assert session.pipeline_speech_generation == generation
        assert len(llm.requests) == 2  # Current prompt still owns the worker.
        assert read.calls == []
        release.set()
        for _ in range(100):
            if len(llm.requests) == 4:
                break
            await asyncio.sleep(0.02)
        assert len(llm.requests) == 4
        assert llm.requests[2]["transcript"] == KEYPAD_DONE_NOTE
        assert len(pin.calls) == len(read.calls) == 1
        await asyncio.sleep(0.6)  # Replaced digit timer cannot inject a second turn.
        assert len(llm.requests) == 4
        await digit("2")
        pending = engine._keypad_timers[CALL]
        await engine._cleanup_call(CALL)
        assert pending.cancelled() and CALL not in engine._keypad_timers
        assert await engine.session_store.get_by_call_id(CALL) is None
        assert CALL not in engine._pipeline_transcript_queues
        await asyncio.sleep(0.6)
        assert len(llm.requests) == 4
    finally:
        release.set()
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", ["cleanup", "replaced"])
async def test_interrupted_filler_does_not_write_retired_call_history_or_guard(monkeypatch, retired):
    async def drain(engine, session):
        session.tts_ended_ts = 123456.0
        session.pipeline_speech_generation += 1
        if retired == "cleanup":
            session.cleanup_in_progress = True
        else:
            replacement = CallSession(call_id=CALL, caller_channel_id=CALL)
            await engine.session_store.upsert_call(replacement)
        return False

    llm = _ScriptedLLM(LLMResponse(text="Must not run."))
    engine, session = await _run(monkeypatch, llm, [], real_stream=True, filler=True, drain_hook=drain)
    try:
        assert llm.requests == []
        assert session.tts_ended_ts == 123456.0
        assert session.conversation_history == []
        current = await engine.session_store.get_by_call_id(CALL)
        assert current.conversation_history == []
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("coordinated", [False, True])
@pytest.mark.parametrize("replacement", [False, True])
async def test_pipeline_barge_cleanup_preserves_new_output_and_reused_token(monkeypatch, coordinated, replacement):
    from src.core.models import PlaybackRef

    engine, session = await _run(monkeypatch, _ScriptedLLM(), [], settle=0.1)
    session.media_rx_confirmed = True
    if not coordinated:
        engine.conversation_coordinator = None
    store = engine.session_store
    for token in ("old-only", "reused"):
        await store.set_gating_token(CALL, token)
    def ref(pid):
        return PlaybackRef(pid, CALL, CALL, None, "sound:test", "/tmp/fake-media")
    await store.add_playback(ref("old-file"))
    await store.add_playback(ref("old-kept"))
    stopped = asyncio.Event()
    resume = asyncio.Event()

    async def stop(*args, **kwargs):
        stopped.set()
        await resume.wait()
        return True

    monkeypatch.setattr(engine.streaming_playback_manager, "stop_streaming_playback", stop)
    engine.ari_client.stop_playback = AsyncMock()
    action = asyncio.create_task(engine._apply_barge_in_action(CALL, source="talkdetect", reason="test"))
    try:
        await asyncio.wait_for(stopped.wait(), 1)
        if replacement:
            current = CallSession(call_id=CALL, caller_channel_id=CALL)
            await store.upsert_call(current)
        else:
            current = session
            await store.clear_gating_token(CALL, "reused")
        await store.set_gating_token(CALL, "reused")
        await store.set_gating_token(CALL, "next-turn")
        await store.pop_playback("old-file")
        await store.add_playback(ref("old-file"))
        await store.add_playback(ref("new-file"))
        fresh_stream = {"stream_id": "next-stream"}
        engine.streaming_playback_manager.active_streams[CALL] = fresh_stream
        resume.set()
        await asyncio.wait_for(action, 1)
        assert current.tts_tokens == {"reused", "next-turn"}
        assert current.tts_active_count == 2
        assert current.tts_playing and not current.audio_capture_enabled
        assert engine.streaming_playback_manager.active_streams[CALL] is fresh_stream
        if replacement:
            engine.ari_client.stop_playback.assert_not_awaited()
        else:
            engine.ari_client.stop_playback.assert_awaited_once_with("old-kept")
    finally:
        resume.set()
        await action
        engine.streaming_playback_manager.active_streams.pop(CALL, None)
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("old_output,queued_final", [
    (True, None), (True, "   "), (False, None), (True, "Here is my correction"),
])
async def test_silent_or_failed_pipeline_turn_releases_only_protected_processing(monkeypatch, failed, legacy, old_output, queued_final):
    from src.core.no_input_watchdog import NoInputPolicy, NoInputWatchdog

    watchdog = NoInputWatchdog(AsyncMock(return_value=True), AsyncMock())
    await watchdog.register(CALL, NoInputPolicy(initial_timeout_sec=30), is_outbound=False)
    await watchdog.mark_ready(CALL)
    if old_output:
        await watchdog.note_agent_output_start(CALL)

    started, resume = asyncio.Event(), asyncio.Event()
    observed = []

    class EndOldOutput(_ScriptedLLM):
        async def generate(self, *args):
            started.set()
            await resume.wait()
            if old_output and not observed:
                await watchdog.note_agent_output_end(CALL)
            observed.append((watchdog.snapshot(CALL)["processing"], watchdog._states[CALL].deadline))
            if failed:
                raise RuntimeError("synthetic generation failure")
            return await super().generate(*args)

    engine, session = await _run(monkeypatch, EndOldOutput(LLMResponse(text="")), [],
                                 settle=0.02, watchdog=watchdog, legacy_transcript=legacy)
    try:
        await asyncio.wait_for(started.wait(), 2)
        expected = 2 if (queued_final or "").strip() else 1
        if queued_final is not None:
            engine._queue_pipeline_transcript(session, queued_final, None)
        resume.set()
        for _ in range(100):
            if len(observed) == expected and not watchdog.snapshot(CALL)["processing"]:
                break
            await asyncio.sleep(0.01)
        assert observed == [(True, None)] * expected
        assert not watchdog.snapshot(CALL)["processing"]
        assert watchdog._states[CALL].deadline is not None
    finally:
        resume.set()
        await engine._cleanup_call(CALL)
        await watchdog.stop(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("transcript", [
    "What can you help me with", "Can you tell me the opening hours",
    "هل يمكنك مساعدتي؟", "営業時間 は 何時 ですか？", "What services do you offer?",
])
async def test_normal_pipeline_question_retries_premature_hangup(monkeypatch, transcript):
    hangup = _Tool("hangup_call", {"status": "success", "will_hangup": True})
    llm = _ScriptedLLM(
        LLMResponse(text="", tool_calls=[_call("hangup_call", "premature")]),
        LLMResponse(text="I can help with that.", tool_calls=[]),
    )
    engine, session = await _run(
        monkeypatch, llm, [hangup], context_tools=["hangup_call"], transcript=transcript,
    )
    assert hangup.calls == []
    assert len(llm.requests) == 2
    assert llm.requests[1]["options"]["tools_enabled"] is False
    assert "I can help with that." in _assistant(session)


@pytest.mark.asyncio
@pytest.mark.parametrize("transcript,mode", [
    ("Can you end the call please?", "normal"),
    ("Can you help me?", "relaxed"),
])
async def test_question_guard_preserves_closing_request_and_relaxed_policy(monkeypatch, transcript, mode):
    hangup = _Tool("hangup_call", {"status": "success"})
    llm = _ScriptedLLM(LLMResponse(text="", tool_calls=[_call("hangup_call", "allowed")]))
    await _run(monkeypatch, llm, [hangup], context_tools=["hangup_call"],
               transcript=transcript, tools_cfg={"hangup_call": {"policy": {"mode": mode}}})
    assert len(hangup.calls) == 1


@pytest.mark.asyncio
async def test_question_guard_respects_explicit_operator_opt_out(monkeypatch):
    hangup = _Tool("hangup_call", {"status": "success"})
    llm = _ScriptedLLM(LLMResponse(text="", tool_calls=[_call("hangup_call", "allowed")]))
    await _run(monkeypatch, llm, [hangup], context_tools=["hangup_call"],
               transcript="Can you help me?", guardrail=False)
    assert len(hangup.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("new_input", ["speech", "transcript"])
async def test_new_caller_input_retires_tools_disabled_hangup_retry(monkeypatch, streaming, verified, new_input):
    started, resume = asyncio.Event(), asyncio.Event()

    class DelayedRetry(_ScriptedLLM):
        async def generate(self, *args):
            response = await super().generate(*args)
            if len(self.requests) == 2:
                started.set()
                await resume.wait()
            return response

    hangup = _Tool("hangup_call", {"status": "success", "will_hangup": True})
    llm = DelayedRetry(
        LLMResponse(tool_calls=[_call("hangup_call", "premature")]),
        LLMResponse(text="Obsolete retry answer."),
        LLMResponse(text="The current answer."),
    )
    engine, session = await _run(
        monkeypatch, llm, [hangup], context_tools=["hangup_call"],
        transcript="What can you help me with", streaming=streaming,
        verified=verified, settle=0.02,
    )
    try:
        await asyncio.wait_for(started.wait(), 2)
        if new_input == "speech":
            session.pipeline_speech_generation += 1
        else:
            engine._queue_pipeline_transcript(session, "Tell me your business hours", None)
        resume.set()
        for _ in range(100):
            if new_input == "speech" or "The current answer." in _assistant(session):
                await asyncio.sleep(0.04)
                break
            await asyncio.sleep(0.01)
        assert hangup.calls == []
        assert "Obsolete retry answer." not in _assistant(session)
        assert "Obsolete retry answer." not in engine.spoken
        if new_input == "speech":
            assert engine.played == []
            assert engine.spoken == []
        if new_input == "transcript":
            assert "The current answer." in _assistant(session)
    finally:
        resume.set()
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("followup", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
async def test_one_spoken_closing_per_plain_hangup(monkeypatch, followup, streaming):
    spoken = "Thanks for calling. Have a lovely evening!" if followup else "Bye."
    second = "Thanks for calling. Goodbye!"
    response = LLMResponse(text=spoken, tool_calls=[_call("hangup_call", "end")])
    first = [LLMResponse(tool_calls=[_call("check_pin", "pin")])] if followup else []
    hangup = _Tool("hangup_call", {
        "status": "success", "message": second, "will_hangup": True, "next_step": "hangup",
    })
    farewell = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    tts = _TextTTS()
    tts.downstream_mode_override = "stream" if streaming else "file"
    engine, session = await _run(
        monkeypatch, _ScriptedLLM(*first, response), [_ok_pin(), hangup], streaming=streaming,
        transcript="Thank you for your help. Goodbye.", context_tools=["check_pin", "hangup_call"], tts=tts,
        real_stream=streaming, settle=0.8,
    )
    try:
        assert hangup.calls == [{}]
        assert tts.texts == [spoken]
        assert _assistant(session) == [spoken]
        farewell.assert_not_awaited()
        terminate.assert_awaited_once()
        assert terminate.await_args.kwargs["expected_session"] is session
        assert not terminate.await_args.kwargs.get("audio_already_drained")
        assert terminate.await_args.kwargs["audio_drain_confirmed"] is False
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, destination, playback", [
    ("Bye.", "survey", True),
    ("Bye.", "hangup", False),
    ("Done.", "hangup", True),
    ("", "hangup", True),
])
async def test_tool_farewell_still_requires_confirmation(monkeypatch, reply, destination, playback):
    # A failed file admission must not qualify merely because the text is in history.
    hangup = _Tool("hangup_call", {
        "status": "success", "message": "Stay on the line." if destination == "survey" else "Goodbye.",
        "will_hangup": True, "next_step": destination,
    })
    farewell = AsyncMock(return_value=False)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    tts = _TextTTS()
    tts.downstream_mode_override = "file"
    engine, session = await _run(
        monkeypatch, _ScriptedLLM(LLMResponse(text=reply, tool_calls=[_call("hangup_call", "end")])),
        [hangup], transcript="Please end the call now.", context_tools=["hangup_call"], tts=tts,
        play_result=None if playback else {"pipeline-tts": None}, settle=0.8,
    )
    try:
        farewell.assert_awaited_once()
        assert farewell.await_args.args[-1] == hangup.result["message"]
        terminate.assert_awaited_once()
        assert terminate.await_args.kwargs["audio_drain_confirmed"] is False
        assert terminate.await_args.kwargs["audio_already_drained"] is True
    finally:
        await engine._cleanup_call(CALL)


def test_farewell_match_respects_operator_markers_and_complete_words():
    from src.tools.telephony.hangup_policy import is_spoken_farewell, normalize_hangup_policy

    policy = normalize_hangup_policy({"markers": {"assistant_farewell": ["Hasta luego", "Bye"]}})
    assert is_spoken_farewell("Hasta luego, gracias.", "Adiós.", policy)
    assert is_spoken_farewell("  ADIÓS. ", "Adiós.", policy)
    assert not is_spoken_farewell("Thanks for calling.", "Adiós.", policy)
    assert not is_spoken_farewell("Byelaws apply.", "Adiós.", policy)
    assert not is_spoken_farewell("I heard you say bye.", "Adiós.", policy)
    assert not is_spoken_farewell("Bye for now?", "Adiós.", policy)
    default = normalize_hangup_policy({})
    assert is_spoken_farewell("Take care.", "Bye.", default)
    assert is_spoken_farewell("Thanks for calling our office.", "Bye.", default)
    assert not is_spoken_farewell("Take care of the invoice.", "Bye.", default)


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", [True, False])
@pytest.mark.parametrize("admitted", [True, False])
async def test_hangup_tool_uses_its_own_farewell_when_stream_admitted_no_audio(monkeypatch, overlap, admitted):
    from src.tools.telephony.hangup import HangupCallTool

    class TTS(_TextTTS):
        downstream_mode_override = "stream"

        async def synthesize(self, call_id, text, options):
            self.texts.append(text)
            if admitted:
                yield b"\x7f" * 160

    class Overlap(_ScriptedLLM):
        supports_streaming = True

        async def generate_stream(self, call_id, transcript, context, options):
            self._pending_tool_calls_by_call = {call_id: [_call("hangup_call", "end")]}
            yield "Bye."

    tts = TTS()
    farewell = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    llm = Overlap() if overlap else _ScriptedLLM(
        LLMResponse(text="Bye.", tool_calls=[_call("hangup_call", "end")])
    )
    engine, session = await _run(
        monkeypatch, llm, [HangupCallTool()], transcript="Thank you for your help. Goodbye.",
        context_tools=["hangup_call"], tts=tts, tts_options={"streaming_overlap": overlap},
        real_stream=True, settle=0.8,
    )
    try:
        assert session.completion_action["next_step"] == "hangup"
        assert len(_records(session, "hangup_call")) == 1
        assert farewell.await_count == int(not admitted)
        terminate.assert_awaited_once()
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
async def test_partial_file_synthesis_does_not_replace_the_tool_farewell(monkeypatch):
    class BrokenTTS(_TextTTS):
        downstream_mode_override = "file"

        async def synthesize(self, call_id, text, options):
            yield b"\x7f" * 160
            raise RuntimeError("decoder stopped")

    hangup = _Tool("hangup_call", {
        "status": "success", "message": "Goodbye.", "will_hangup": True, "next_step": "hangup",
    })
    farewell = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    engine, session = await _run(
        monkeypatch, _ScriptedLLM(LLMResponse(text="Bye.", tool_calls=[_call("hangup_call", "end")])),
        [hangup], transcript="Please end the call now.", context_tools=["hangup_call"],
        tts=BrokenTTS(), settle=0.8,
    )
    try:
        farewell.assert_awaited_once()
        assert farewell.await_args.args[-1] == "Goodbye."
        assert not engine.played
        assert terminate.await_args.kwargs["audio_drain_confirmed"] is True
    finally:
        await engine._cleanup_call(CALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("followup", [False, True])
async def test_incomplete_stream_cannot_replace_tool_farewell(monkeypatch, followup):
    response = LLMResponse(text="Bye.", tool_calls=[_call("hangup_call", "end")])
    first = [LLMResponse(tool_calls=[_call("check_pin", "pin")])] if followup else []
    hangup = _Tool("hangup_call", {
        "status": "success", "message": "Goodbye.", "will_hangup": True, "next_step": "hangup",
    })
    farewell = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(Engine, "_play_pipeline_completion_farewell", farewell)
    monkeypatch.setattr(Engine, "_terminate_call_after_audio", terminate)
    engine, session = await _run(
        monkeypatch, _ScriptedLLM(*first, response), [_ok_pin(), hangup], real_stream=True,
        context_tools=["check_pin", "hangup_call"], transcript="Please end the call now.",
        stream_completed=False, settle=0.8,
    )
    try:
        farewell.assert_awaited_once()
        assert farewell.await_args.args[-1] == "Goodbye."
        terminate.assert_awaited_once()
        assert terminate.await_args.kwargs["audio_drain_confirmed"] is True
    finally:
        await engine._cleanup_call(CALL)
